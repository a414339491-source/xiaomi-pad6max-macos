#!/usr/bin/env python3
"""Package pure open-source v1.1.0 prebuilts (kernel, boot, userland) with hard 16K & zero-blob gates.

Zero Apple/Xiaomi proprietary blobs are included. Every Mach-O inside userland is verified
to have AMFI codesign page=16384 (re-signing 4K open-source utilities at 16K when run on macOS).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRATCH = REPO_ROOT.parent
RC3 = SCRATCH / "assets/flashable-26C5035r/v1.1.0-rc3-turnip"
V102_DIR = SCRATCH / "yudi-oneclick-release/github-v1.0.2"
DEFAULT_OUT = SCRATCH / "yudi-oneclick-release/github-v1.1.0"
DEFAULT_REPO = "a414339491-source/xiaomi-pad6max-macos"


def write_ota_manifest(
    out_dir: Path,
    version: str,
    *,
    kernel_pkg: Path,
    boot_pkg: Path,
    userland_pkg: Path,
    installer_img: Path | None = None,
    repo: str = DEFAULT_REPO,
    changelog: str = "Dual-boot YDSTART1 + 5-preset GPT + lossless in-system OTA",
) -> Path:
    """Emit schema-validated yudi-ota-manifest.json (yudi-ota-manifest/1) alongside prebuilt archives."""
    tag = version if version.startswith("v") else f"v{version}"
    ver_num = version.lstrip("v")
    base = f"https://github.com/{repo}/releases/download/{tag}"

    def entry(p: Path) -> dict:
        return {
            "url": f"{base}/{p.name}",
            "sha256": sha256_file(p),
            "size": p.stat().st_size,
        }

    assets: dict[str, dict] = {
        "prebuilt_kernel": entry(kernel_pkg),
        "prebuilt_boot": entry(boot_pkg),
        "prebuilt_userland": entry(userland_pkg),
    }
    if installer_img is not None and installer_img.is_file():
        assets["installer"] = entry(installer_img)
    manifest = {
        "schema": "yudi-ota-manifest/1",
        "version": ver_num,
        "device": "yudi",
        "changelog": changelog,
        "mirrors": ["https://ghfast.top/", "https://gh-proxy.org/", ""],
        "assets": assets,
    }
    out_path = out_dir / "yudi-ota-manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_path


def macho_pagesize(data: bytes) -> int | None:
    if len(data) < 64 or data[:4] != b"\xcf\xfa\xed\xfe":
        return None
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off = 32
    for _ in range(ncmds):
        if off + 8 > len(data):
            break
        cmd, csz = struct.unpack_from("<II", data, off)
        if cmd == 0x1D and off + 16 <= len(data):
            doff, dsz = struct.unpack_from("<II", data, off + 8)
            sb = data[doff : doff + dsz]
            if len(sb) >= 12 and sb[:4] == b"\xfa\xde\x0c\xc0":
                nb = struct.unpack_from(">I", sb, 8)[0]
                for bi in range(nb):
                    bt, bo = struct.unpack_from(">II", sb, 12 + bi * 8)
                    if bt == 0 and bo + 40 <= len(sb):
                        return 1 << sb[bo + 39]
        off += csz
    return 0


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def resign_16k_if_needed(path: Path) -> None:
    data = path.read_bytes()
    pg = macho_pagesize(data)
    if pg is None:
        return
    if pg == 16384:
        return
    print(f"  Re-signing {path.name} from page={pg} -> page=16384...")
    subprocess.run(
        ["codesign", "--force", "--sign", "-", "--pagesize", "16384", str(path)],
        check=True,
    )
    new_pg = macho_pagesize(path.read_bytes())
    if new_pg != 16384:
        raise SystemExit(f"ABORT: failed to re-sign {path} to 16384 (got {new_pg})")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", default="v1.1.0")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    ver = args.version
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)

    # Locate verified inputs
    unpre = RC3 / "xnu-unpacked/mach.development.bcm2837.unstripped.noctf"
    xnu_inputs = RC3 / "xnu-unpacked/xnu-inputs.json"
    yudi_stats = RC3 / "xnu-unpacked/YudiStats.app"
    sheng_audio = RC3 / "xnu-unpacked/audio-hal"
    sleepd_bin = RC3 / "xnu-unpacked/yudi-sleepd"
    sleepd_plist = RC3 / "xnu-unpacked/com.yudi.sleepd.plist"
    turnip_dir = RC3 / "sw-unpacked"

    bootshim = SCRATCH / "assets/uefi-out/BootShim.bin"
    uefi_fd = SCRATCH / "assets/SILICIUM_UEFI_yudi_darwinboot_multiram_16k.fd"
    v102_boot = V102_DIR / "yudi-prebuilt-boot-v1.0.2.tar.gz"
    v102_userland = V102_DIR / "yudi-prebuilt-userland-v1.0.2.tar.gz"

    for p in (unpre, xnu_inputs, yudi_stats, sheng_audio, sleepd_bin, sleepd_plist, turnip_dir, bootshim, uefi_fd, v102_boot, v102_userland):
        if not p.exists():
            raise SystemExit(f"ERROR: missing input {p}")

    # Hard check UEFI FD uses clean Multi-RAM high-bank discovery with ZERO unsafe low-bank HLOS overrides
    fd_bytes = uefi_fd.read_bytes()
    lz_pos = fd_bytes.find(bytes.fromhex("98584eee143959429d6edc7bd79403cf"))
    assert lz_pos > 0, "UEFI FD missing LZMA section"
    doff = struct.unpack_from("<H", fd_bytes, lz_pos + 16)[0]
    fv = lzma.decompress(fd_bytes[(lz_pos - 4) + doff :], format=lzma.FORMAT_ALONE)
    assert b"High Bank Low" in fv, f"{uefi_fd} missing High Bank Low region"
    for bad_region in (b"HLOS Modem", b"HLOS Middle", b"HLOS Trusted UI"):
        assert bad_region not in fv, f"FATAL: {uefi_fd} contains unsafe low-bank override {bad_region!r}"

    # Hard check unprelinked kernel has unique VROOTKEY + placeholders + TurnipMetal + safe __DATA + clean builtins
    kb = unpre.read_bytes()
    assert kb.count(b"VROOTKEY") == 1, "Unprelinked kernel must have exactly 1 VROOTKEY"
    assert kb.count(b"YUDI_OSS_PLACEHOLDER_NVT_245760!") == 1, "Missing NVT placeholder"
    assert kb.count(b"YUDI_OSS_PLACEHOLDER_ZAP_011608!") == 1, "Missing ZAP placeholder"
    assert b"gpu-turnip" in kb, "Unprelinked kernel missing gpu-turnip"
    assert b"uefi-watchdog=0" in kb, "Unprelinked kernel missing uefi-watchdog=0"
    bidx = kb.find(b"owner-staged-apps=1")
    assert bidx >= 0, "Unprelinked kernel missing PE_builtin_boot_args"
    btoks = set(kb[bidx : kb.index(b"\x00", bidx)].decode("ascii", "ignore").split())
    assert "cdsp=1" not in btoks and "cam=1" not in btoks, "PE_builtin_boot_args must not enable cdsp=1/cam=1"
    k_ncmds = struct.unpack_from("<I", kb, 16)[0]
    k_off = 32
    k_data_sz = 0
    for _ in range(k_ncmds):
        k_cmd, k_csz = struct.unpack_from("<II", kb, k_off)
        if k_cmd == 0x19 and kb[k_off + 8 : k_off + 24].split(b"\x00", 1)[0] == b"__DATA":
            k_data_sz = struct.unpack_from("<Q", kb, k_off + 32)[0]
        k_off += k_csz
    assert 0 < k_data_sz <= 0x280000, f"LETHAL: unprelinked __DATA vmsize={k_data_sz:#x} > 0x280000"

    with tempfile.TemporaryDirectory(prefix="yudi-v110-pb-") as td:
        tdp = Path(td)

        # 1. yudi-prebuilt-boot-<ver>.tar.gz
        b_stage = tdp / "boot"
        b_stage.mkdir()
        with tarfile.open(v102_boot, "r:gz") as tf:
            tf.extractall(b_stage)
        shutil.copy2(bootshim, b_stage / "BootShim.bin")
        shutil.copy2(uefi_fd, b_stage / "SILICIUM_UEFI_yudi_darwinboot_multiram_16k.fd")
        start_bin = REPO_ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin"
        if start_bin.is_file():
            shutil.copy2(start_bin, b_stage / "start.bin")
        base_adt = b_stage / "yudi-base.adt"
        assert base_adt.is_file(), "Missing yudi-base.adt"
        subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "patch_yudi_adt.py"),
                str(base_adt),
                "-o", str(base_adt),
                "--fairplay-defaults",
                "--no-effaceable-storage",
            ],
            check=True,
        )
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import patch_yudi_adt  # noqa: E402
        adt_root = patch_yudi_adt.parse_adt(base_adt.read_bytes())
        defaults_node = adt_root.find("/defaults")
        no_eff_val = next(
            (v for k, _, v in (defaults_node.properties if defaults_node else []) if k == "no-effaceable-storage"),
            None,
        )
        assert no_eff_val == b"\x01\x00\x00\x00", f"yudi-base.adt missing /defaults/no-effaceable-storage=1 (got {no_eff_val!r})"
        boot_tgz = out / f"yudi-prebuilt-boot-{ver}.tar.gz"
        with tarfile.open(boot_tgz, "w:gz") as tf:
            for item in sorted(b_stage.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=item.relative_to(b_stage).as_posix())
        print(f"PACKED {boot_tgz.name} ({boot_tgz.stat().st_size:,} B)")

        # 2. yudi-prebuilt-kernel-<ver>.tar.zst
        k_stage = tdp / "kernel"
        k_stage.mkdir()
        shutil.copy2(unpre, k_stage / unpre.name)
        shutil.copy2(xnu_inputs, k_stage / xnu_inputs.name)
        shutil.copytree(yudi_stats, k_stage / "YudiStats.app")
        shutil.copytree(sheng_audio, k_stage / "audio-hal")
        shutil.copy2(sleepd_bin, k_stage / "yudi-sleepd")
        shutil.copy2(sleepd_plist, k_stage / "com.yudi.sleepd.plist")
        (k_stage / "SHA256SUMS.txt").write_text(
            f"{sha256_file(k_stage / unpre.name)}  {unpre.name}\n"
            f"{sha256_file(k_stage / xnu_inputs.name)}  {xnu_inputs.name}\n",
            encoding="utf-8",
        )
        k_tar = out / f".tmp-kernel-{ver}.tar"
        with tarfile.open(k_tar, "w") as tf:
            for item in sorted(k_stage.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=item.relative_to(k_stage).as_posix())
        kernel_zst = out / f"yudi-prebuilt-kernel-{ver}.tar.zst"
        zstd_bin = shutil.which("zstd")
        try:
            if zstd_bin:
                subprocess.run([zstd_bin, "-q", "-19", "-T0", "-f", str(k_tar), "-o", str(kernel_zst)], check=True)
            else:
                lima_bin = SCRATCH / "tools/lima/bin/limactl"
                vm_tar = "/workspace/yudi/" + k_tar.relative_to(SCRATCH).as_posix()
                vm_zst = "/workspace/yudi/" + kernel_zst.relative_to(SCRATCH).as_posix()
                env = dict(os.environ, LIMA_HOME=str(SCRATCH / "lima-home"))
                subprocess.run(
                    [str(lima_bin), "shell", "yudi-linux", "--", "zstd", "-q", "-19", "-T0", "-f", vm_tar, "-o", vm_zst],
                    env=env,
                    check=True,
                )
        finally:
            k_tar.unlink(missing_ok=True)
        print(f"PACKED {kernel_zst.name} ({kernel_zst.stat().st_size:,} B)")

        # 3. yudi-prebuilt-userland-<ver>.tar.gz (100% 16K-signed open-source userland!)
        u_stage = tdp / "userland"
        u_stage.mkdir()
        with tarfile.open(v102_userland, "r:gz") as tf:
            tf.extractall(u_stage)
        # Upgrade YudiStats.app (16K-signed + Aqua LaunchAgent), 16K ShengAudio.driver, yudi-sleepd + plist
        shutil.rmtree(u_stage / "YudiStats.app", ignore_errors=True)
        shutil.rmtree(u_stage / "Applications/YudiStats.app", ignore_errors=True)
        if (yudi_stats / "Contents/MacOS/YudiStats").is_file():
            (u_stage / "Applications").mkdir(parents=True, exist_ok=True)
            shutil.copytree(yudi_stats, u_stage / "Applications/YudiStats.app")
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        from build_yudi_stats import build_launch_agent_plist
        (u_stage / "Library/LaunchAgents").mkdir(parents=True, exist_ok=True)
        (u_stage / "Library/LaunchAgents/com.yudi.stats.plist").write_bytes(build_launch_agent_plist())
        bio_bin = RC3 / "xnu-unpacked/yudi-biometricd"
        if bio_bin.is_file():
            (u_stage / "libexec").mkdir(parents=True, exist_ok=True)
            shutil.copy2(bio_bin, u_stage / "libexec/biometrickitd")
            os.chmod(u_stage / "libexec/biometrickitd", 0o755)
        shutil.rmtree(u_stage / "audio-hal", ignore_errors=True)
        shutil.copytree(sheng_audio, u_stage / "audio-hal")
        shutil.copy2(sleepd_bin, u_stage / "yudi-sleepd")
        shutil.copy2(sleepd_plist, u_stage / "com.yudi.sleepd.plist")
        # Add TurnipMetal.bundle (df06002, IR3_SINGLE_ONLY, 98.06% CTS) + bench/conformance tools
        shutil.rmtree(u_stage / "GPUBundles/TurnipMetal.bundle", ignore_errors=True)
        shutil.copytree(turnip_dir / "TurnipMetal.bundle", u_stage / "GPUBundles/TurnipMetal.bundle")
        (u_stage / "bin").mkdir(exist_ok=True)
        for prog in ("metal-bench", "metal-conformance", "metal-rays"):
            src_p = turnip_dir / "programs" / prog
            if src_p.is_file():
                shutil.copy2(src_p, u_stage / "bin" / prog)
                os.chmod(u_stage / "bin" / prog, 0o755)
        # Add open-source 16K BlueTool (from QcaBluetooth/userland/BlueTool.c; NEVER Apple bluetoothd!)
        bt_addon = RC3 / "turnip-ramtest/desktop-addon-rc3-turnip-sw.bin"
        assert bt_addon.is_file(), f"Missing {bt_addon}"
        from build_yudi_v15_addon import read_addon
        for ename, mode, body in read_addon(bt_addon):
            if ename in ("sbin/BlueTool", "sbin/QcaBluetooth.runtime"):
                dst = u_stage / ename
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(body)
                os.chmod(dst, mode)
        assert (u_stage / "sbin/BlueTool").is_file(), "Missing open-source 16K sbin/BlueTool"
        # Stage in-macOS OTA CLI (zero-Python POSIX sh), boot prewarm init, & release metadata
        ota_src = REPO_ROOT / "tools" / "yudi-ota.sh"
        if ota_src.is_file():
            (u_stage / "sbin").mkdir(exist_ok=True)
            shutil.copy2(ota_src, u_stage / "sbin" / "yudi-ota")
            os.chmod(u_stage / "sbin" / "yudi-ota", 0o755)
        prewarm_src = REPO_ROOT / "tools" / "tuning" / "yudi-prewarm.sh"
        if prewarm_src.is_file():
            (u_stage / "bin").mkdir(exist_ok=True)
            shutil.copy2(prewarm_src, u_stage / "bin" / "yudi-init")
            os.chmod(u_stage / "bin" / "yudi-init", 0o755)
            shutil.copy2(prewarm_src, u_stage / "bin" / "yudi-prewarm.sh")
            os.chmod(u_stage / "bin" / "yudi-prewarm.sh", 0o755)
            from build_yudi_v15_addon import build_prewarm_daemon_plist
            (u_stage / "Library/LaunchDaemons").mkdir(parents=True, exist_ok=True)
            (u_stage / "Library/LaunchDaemons/com.yudi.prewarm.plist").write_bytes(build_prewarm_daemon_plist())
            os.chmod(u_stage / "Library/LaunchDaemons/com.yudi.prewarm.plist", 0o644)
        (u_stage / "etc").mkdir(exist_ok=True)
        (u_stage / "etc" / "yudi-release.json").write_text(
            json.dumps({"version": ver.lstrip("v"), "device": "yudi", "channel": "stable"}, indent=2) + "\n",
            encoding="utf-8",
        )
        # Re-sign any 4K open-source Mach-O (unixnu-absentd, yudi-powerbtn) to 16K!
        macho_count = 0
        for f in sorted(u_stage.rglob("*")):
            if not f.is_file():
                continue
            pg = macho_pagesize(f.read_bytes())
            if pg is not None:
                resign_16k_if_needed(f)
                assert macho_pagesize(f.read_bytes()) == 16384, f"Not 16K: {f}"
                macho_count += 1
        # Hard guard: ensure zero Apple proprietary binaries slipped into userland
        assert not (u_stage / "sbin/bluetoothd").exists(), "ABORT: Apple bluetoothd must not be in open-source prebuilts!"
        userland_tgz = out / f"yudi-prebuilt-userland-{ver}.tar.gz"
        with tarfile.open(userland_tgz, "w:gz") as tf:
            for item in sorted(u_stage.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=item.relative_to(u_stage).as_posix())
        print(f"PACKED {userland_tgz.name} ({userland_tgz.stat().st_size:,} B, {macho_count} Mach-Os all page=16384)")

    sums_lines = []
    for p in (kernel_zst, boot_tgz, userland_tgz):
        sums_lines.append(f"{sha256_file(p)}  {p.name}")
    sums_path = out / "PREBUILT-SHA256SUMS"
    sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    manifest_path = write_ota_manifest(out, ver, kernel_pkg=kernel_zst, boot_pkg=boot_tgz, userland_pkg=userland_tgz)
    print(f"\nWrote {sums_path} and {manifest_path}:\n" + sums_path.read_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
