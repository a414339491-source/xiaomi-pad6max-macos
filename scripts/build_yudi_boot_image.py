#!/usr/bin/env python3
"""Assemble yudi macOS 27.3 (26C5035r) payload.img and boot-yudi-macos-26C5035r.img.

Runs inside yudi-linux (or any host with mtools + mkfs.vfat) so the FAT32 volume
and Android boot v4 image are reproducible without mounting.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

PONG_FAT_MAGIC = b"PONGFAT1"
PONG_FAT_HEADER_BYTES = 4096


def build_fat32_payload(
    stage_dir: Path,
    dest: Path,
    size_mib: int,
    volume_label: str = "YUDI26C",
) -> bytes:
    sectors = size_mib * 2048
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1", TZ="UTC")
    if dest.exists():
        dest.unlink()
    subprocess.run(
        ["mformat", "-C", "-F", "-T", str(sectors), "-v", volume_label[:11], "-N", "59554449", "-i", str(dest), "::"],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    for entry in sorted(stage_dir.iterdir()):
        subprocess.run(
            ["mcopy", "-i", str(dest), "-s", "-Q", "-m", str(entry), "::/"],
            env=env,
            check=True,
        )
    return dest.read_bytes()


def wrap_pongfat1(fat: bytes) -> bytes:
    assert len(fat) % 512 == 0, "FAT size not 512B aligned"
    assert fat[510] == 0x55 and fat[511] == 0xAA, "missing FAT boot signature"
    bps = struct.unpack_from("<H", fat, 11)[0]
    assert bps == 512, f"unexpected bytes/sector: {bps}"
    sectors = struct.unpack_from("<H", fat, 19)[0] or struct.unpack_from("<I", fat, 32)[0]
    assert sectors == len(fat) // 512, f"sector count mismatch: {sectors} != {len(fat) // 512}"
    crc = zlib.crc32(fat) & 0xFFFFFFFF
    header = bytearray(PONG_FAT_HEADER_BYTES)
    struct.pack_into("<8sIIQI", header, 0, PONG_FAT_MAGIC, 1, PONG_FAT_HEADER_BYTES, len(fat), crc)
    return bytes(header) + fat


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootshim", required=True, type=Path)
    ap.add_argument("--uefi-fd", required=True, type=Path)
    ap.add_argument("--stock-dtb", required=True, type=Path)
    ap.add_argument("--kernel-macho", required=True, type=Path)
    ap.add_argument("--adt", required=True, type=Path)
    ap.add_argument("--root-policies", required=True, type=Path)
    ap.add_argument("--trustcache", required=True, type=Path)
    ap.add_argument("--data-ramdisk", type=Path, default=None, help="Optional packed Data seed (scratch-data.img)")
    ap.add_argument("--gpu-addon", type=Path, default=None, help="Optional NGPUADD2 addon (boot-shims.bin)")
    ap.add_argument("--mkbootimg", required=True, type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--size-mib", type=int, default=0, help="FAT32 payload size in MiB (0 = auto)")
    ap.add_argument(
        "--kernel-args",
        default="-v debug=0x14e keepsyms=1 serial=3 cpus=1 -no_slto_panic kt_fixed_zones=120 use_contiguous_hint=0",
    )
    ap.add_argument(
        "--allow-unsafe-args",
        action="store_true",
        help="Bypass stability guards for required Metal/VM boot-args (bisection only)",
    )
    args = ap.parse_args()

    for p in (
        args.bootshim,
        args.uefi_fd,
        args.stock_dtb,
        args.kernel_macho,
        args.adt,
        args.root_policies,
        args.trustcache,
        args.mkbootimg,
    ):
        if not p.is_file():
            raise SystemExit(f"ERROR: missing input {p}")

    # Red-line guard: forbid any signature / AMFI bypass in kernel args
    forbidden = ("cs_enforcement_disable", "amfi_get_out_of_my_way", "cs_library_val_enable=0", "allow_unauthenticated_root")
    for bad in forbidden:
        if bad in args.kernel_args:
            raise SystemExit(f"ABORT: forbidden security bypass boot-arg: {bad}")

    # DarwinBoot BOOT_LINE_LENGTH is 1024 bytes (including NUL terminator -> max 1023 bytes).
    # Exceeding 1023 bytes silently hangs at 'DARWINBOOT: inputs validated; exiting boot services'.
    kargs_len = len(args.kernel_args.encode("utf-8"))
    if kargs_len > 1023:
        raise SystemExit(f"ABORT: --kernel-args is {kargs_len} bytes (> 1023 BOOT_LINE_LENGTH limit)")
    if kargs_len > 1000:
        print(f"WARNING: --kernel-args is {kargs_len} bytes (close to 1023-byte DarwinBoot limit)", file=sys.stderr)

    # Stability guards for yudi SM8475 / Adreno 730 desktop boot
    if not args.allow_unsafe_args:
        karg_tokens = set(args.kernel_args.split())
        if "use_contiguous_hint=0" not in karg_tokens:
            raise SystemExit("ABORT: missing use_contiguous_hint=0 (required to avoid arm_vm_init.c:1376 panic)")
        if "gpu-metal=1" in karg_tokens:
            for req in ("ir3-debug=noaliastex", "ci-mps=0"):
                if req not in karg_tokens:
                    raise SystemExit(f"ABORT: missing {req} with gpu-metal=1 (prevents Adreno 730 mosaic/compute artifacts)")

    # Verify the SM8475 MSR 0xd51be228 -> NOP patch has been applied to kernel.macho
    kernel_bytes = args.kernel_macho.read_bytes()
    unpatched_msr = kernel_bytes.count(b"\x28\xe2\x1b\xd5")
    if unpatched_msr:
        raise SystemExit(
            f"ABORT: {args.kernel_macho} still contains {unpatched_msr} unpatched MSR 0xd51be228 instructions "
            "(patch 28 e2 1b d5 -> 1f 20 03 d5 before packing)"
        )

    # Guard against DarwinBoot EFI_COMPROMISED_DATA / EFI_UNSUPPORTED when the ADT declares
    # /chosen/memory-map/PackedRAMDisk or RAMDisk but --data-ramdisk was omitted.
    adt_bytes = args.adt.read_bytes()
    if args.data_ramdisk is None and (b"PackedRAMDisk\x00" in adt_bytes or b"RAMDisk\x00" in adt_bytes):
        raise SystemExit(
            f"ABORT: {args.adt} declares PackedRAMDisk/RAMDisk in /chosen/memory-map, "
            "so --data-ramdisk (scratch-data.img) is required or DarwinBoot will refuse boot!"
        )

    # Guard against APFS Error 92 / SecureToken failure when /defaults/no-effaceable-storage != 1.
    adt_no_effaceable = False
    if not args.allow_unsafe_args:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import patch_yudi_adt  # noqa: E402
        try:
            adt_root = patch_yudi_adt.parse_adt(adt_bytes)
        except Exception as exc:
            raise SystemExit(
                f"ABORT: {args.adt} failed ADT parse while verifying /defaults/no-effaceable-storage=1: {exc}"
            ) from exc
        defaults_node = adt_root.find("/defaults")
        no_eff_val = None
        if defaults_node is not None:
            for pname, _, pval in defaults_node.properties:
                if pname == "no-effaceable-storage":
                    no_eff_val = pval
                    break
        if no_eff_val != b"\x01\x00\x00\x00":
            raise SystemExit(
                f"ABORT: {args.adt} missing /defaults/no-effaceable-storage=1 "
                f"(got {no_eff_val!r}); patch with scripts/patch_yudi_adt.py --no-effaceable-storage "
                "to prevent APFS Error 92 / SecureToken password-change failure!"
            )
        adt_no_effaceable = True

    args.out_dir.mkdir(parents=True, exist_ok=True)
    payload_img = args.out_dir / "payload.img"
    boot_img = args.out_dir / "boot-yudi-macos-26C5035r.img"
    report_json = args.out_dir / "boot-yudi-macos-26C5035r.json"

    with tempfile.TemporaryDirectory(prefix="yudi-boot-") as td:
        tmp = Path(td)
        stage = tmp / "stage"
        payloads = stage / "EFI" / "UniXNU" / "Payloads"
        payloads.mkdir(parents=True)

        (payloads / "kernel.macho").write_bytes(kernel_bytes)
        (payloads / "kernel.macho.adt").write_bytes(args.adt.read_bytes())
        (payloads / "kernel.macho.vroot").write_bytes(args.root_policies.read_bytes())
        (payloads / "kernel.macho.trustcache").write_bytes(args.trustcache.read_bytes())
        if args.gpu_addon is not None:
            if not args.gpu_addon.is_file():
                raise SystemExit(f"ERROR: missing gpu addon {args.gpu_addon}")
            (payloads / "kernel.macho.gpuaddon").write_bytes(args.gpu_addon.read_bytes())
        initrd_line = ""
        if args.data_ramdisk is not None:
            if not args.data_ramdisk.is_file():
                raise SystemExit(f"ERROR: missing data ramdisk {args.data_ramdisk}")
            (payloads / "scratch-data.img").write_bytes(args.data_ramdisk.read_bytes())
            initrd_line = 'initrd = "Payloads/scratch-data.img"\n'

        unixnu_toml = (
            "version = 1\n"
            "[boot]\n"
            "timeout = 0\n"
            'default = "xnu"\n'
            "[kits]\n"
            "autoload = false\n"
            "[[entry]]\n"
            'id = "xnu"\n'
            'title = "macOS 27.3 (26C5035r) - Xiaomi Pad 6 Max 14 (yudi)"\n'
            'type = "xnu"\n'
            'path = "Payloads/kernel.macho"\n'
            f"{initrd_line}"
            f'args = "{args.kernel_args}"\n'
            "[[entry]]\n"
            'id = "reset"\n'
            'title = "Restart"\n'
            'type = "action"\n'
            'action = "reset"\n'
            "[[entry]]\n"
            'id = "shutdown"\n'
            'title = "Power off"\n'
            'type = "action"\n'
            'action = "shutdown"\n'
        )
        (stage / "EFI" / "UniXNU" / "unixnu.toml").write_text(unixnu_toml, encoding="utf-8")

        total_content = sum(p.stat().st_size for p in stage.rglob("*") if p.is_file())
        size_mib = args.size_mib or max(48, ((total_content // (1024 * 1024)) + 24 + 15) // 16 * 16)
        print(f"Packing FAT32 payload ({size_mib} MiB for {total_content / (1024*1024):.1f} MiB content)...")
        fat_bytes = build_fat32_payload(stage, payload_img, size_mib)
        ramdisk_bytes = wrap_pongfat1(fat_bytes)
        ramdisk_path = tmp / "ramdisk.pongfat1"
        ramdisk_path.write_bytes(ramdisk_bytes)

        shim = args.bootshim.read_bytes()
        fd = args.uefi_fd.read_bytes()
        dtb = args.stock_dtb.read_bytes()
        assert len(fd) == 0x300000, f"unexpected FD size: {len(fd):#x}"
        assert dtb[:4] == b"\xd0\x0d\xfe\xed", "invalid DTB magic"

        gz_uefi = gzip.compress(shim + fd, mtime=0)
        kernel_bytes = gz_uefi + dtb
        kernel_path = tmp / "kernel"
        kernel_path.write_bytes(kernel_bytes)

        subprocess.run(
            [
                sys.executable,
                str(args.mkbootimg),
                "--header_version",
                "4",
                "--kernel",
                str(kernel_path),
                "--ramdisk",
                str(ramdisk_path),
                "-o",
                str(boot_img),
            ],
            check=True,
        )

    img_bytes = boot_img.read_bytes()
    assert img_bytes[:8] == b"ANDROID!", "bad ANDROID! magic"
    report = {
        "schema": "yudi-bootimg-v4/1",
        "device": "yudi",
        "os_profile": "macos-27.3-26C5035r",
        "boot_image": str(boot_img),
        "boot_image_bytes": len(img_bytes),
        "boot_image_sha256": hashlib.sha256(img_bytes).hexdigest(),
        "payload_image": str(payload_img),
        "payload_size_mib": size_mib,
        "kernel_macho_sha256": hashlib.sha256(args.kernel_macho.read_bytes()).hexdigest(),
        "adt_sha256": hashlib.sha256(args.adt.read_bytes()).hexdigest(),
        "adt_no_effaceable_storage": adt_no_effaceable,
        "root_policies_sha256": hashlib.sha256(args.root_policies.read_bytes()).hexdigest(),
        "kernel_args": args.kernel_args,
        "ram_test_command": f"fastboot boot {boot_img}",
    }
    report_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"DONE: {boot_img} ({len(img_bytes)/(1024*1024):.2f} MiB, sha256={report['boot_image_sha256']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
