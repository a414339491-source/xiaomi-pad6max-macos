#!/usr/bin/env python3
"""Regression tests for one-click installer bootloop root causes & v1.1.0 prebuilt invariants.

Covers:
  1. SHNGROOT v2 128-byte entry manifest packing & strict NativeUfs-parity verification
     (explicitly rejecting the legacy broken 80-byte layout).
  2. VROOTKEY trust-anchor injection into unprelinked XNU + end-to-end RSA-3072 VROOTB01
     binding verification (both fresh run_install and lossless run_update key preservation).
  3. 16K Mach-O AMFI codesign page-size enforcement (rejecting 4K-signed Mach-Os).
  4. v1.1.0 boot-args invariants (<= 1023 B DarwinBoot limit, gpu-turnip=1, zero AMFI bypass).
  5. Pre-flash Android boot v4 + PONGFAT1 CRC32 verification gate.
"""
from __future__ import annotations

import hashlib
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "installer/backend"))
sys.path.insert(0, str(REPO / "scripts"))

import local_prelink_yudi as prelink_mod  # noqa: E402
import yudi_assemble as ya  # noqa: E402


def _make_rsa3072_keypair(td: Path) -> tuple[Path, Path, Path]:
    priv = td / "owner.pem"
    pub = td / "owner-pub.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(priv)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    mod_line = subprocess.check_output(
        ["openssl", "rsa", "-pubin", "-in", str(pub), "-modulus", "-noout"], text=True
    )
    modulus = bytes.fromhex(mod_line.strip().split("=", 1)[1])
    anchor = b"VROOTKEY" + modulus + b"\x01\x00\x01"
    key_bin = td / "trusted-key.bin"
    key_bin.write_bytes(anchor)
    return priv, pub, key_bin


def _build_signed_vrootb01(td: Path, priv: Path, key_bin: Path) -> Path:
    anchor = key_bin.read_bytes()
    key_sha = hashlib.sha256(anchor).digest()
    items = []
    for idx, (vol_uuid, img_bytes) in enumerate([
        ("84581E99-85BE-4957-AC53-2947E887B3E4", 14493417472),
        ("6678E466-2F88-4C56-9408-DC7361BAA0BA", 2917138432),
        ("F2AEA010-C8EB-4AF8-92A9-4B90781CD668", 54525952),
    ]):
        import uuid
        blocks = (img_bytes + 4095) // 4096
        hdr = struct.pack(
            "<8s4I2Q16s32s32s32sQ",
            b"VROOT01\x00", 1, 160, 4096, 0,
            img_bytes, blocks, uuid.UUID(vol_uuid).bytes,
            bytes([idx + 1] * 32), bytes([idx + 9] * 32), key_sha, 1,
        )
        hp = td / f"h{idx}.bin"
        sp = td / f"s{idx}.bin"
        hp.write_bytes(hdr)
        subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(priv), "-out", str(sp), str(hp)],
            check=True,
        )
        items.append(hdr + sp.read_bytes())
    hdr_bytes = 32 + 16 * len(items)
    cursor = hdr_bytes
    bundle = bytearray(struct.pack("<8sQQQ", b"VROOTB01", 1, len(items), hdr_bytes + sum(len(x) for x in items)))
    for it in items:
        bundle.extend(struct.pack("<QQ", cursor, len(it)))
        cursor += len(it)
    for it in items:
        bundle.extend(it)
    out = td / "root-policies.bin"
    out.write_bytes(bytes(bundle))
    return out


class TestInstallerV110Regression(unittest.TestCase):
    def test_shngroot_v2_exact_128_byte_layout_and_rejects_broken_80_byte_layout(self) -> None:
        win_entries = [
            ("OS", 1048576, 14493417472, bytes.fromhex("40d8282eb8650da9b4d7437a981764c48d47ee4bdc5b8b362248f25ecbce0e70")),
            ("SystemOS", 14494466048, 2917138432, bytes.fromhex("14330ed990fe7022114b10718f4defe3049d49b6e5d52fd3ac71a487541cd1f3")),
            ("App", 17411604480, 54525952, bytes.fromhex("797bb1e07e354e80e75d3be2658d8f586b343dbdc05cb93cb880e772ab0d23d1")),
        ]
        obj_entries = [
            ("OS.vroot", 17466130432, 113229824, b"\x11" * 32),
            ("SystemOS.vroot", 17579376640, 22790144, b"\x22" * 32),
            ("App.vroot", 17602445312, 425984, b"\x33" * 32),
        ]
        hdr = ya.build_shngroot_v2_header(win_entries, obj_entries)
        self.assertEqual(len(hdr), 4096)
        self.assertEqual(hdr[:8], b"SHNGROOT")
        # Exact 128-byte offsets: 24, 152, 280, 408, 536, 664
        expected_names = ["OS", "SystemOS", "App", "OS.vroot", "SystemOS.vroot", "App.vroot"]
        for i, name in enumerate(expected_names):
            rec = hdr[24 + 128 * i : 24 + 128 * (i + 1)]
            self.assertEqual(rec[:32].split(b"\x00", 1)[0].decode(), name)
            blk, flg = struct.unpack_from("<II", rec, 48)
            self.assertEqual((blk, flg), (512, 1) if i < 3 else (4096, 3))
        parsed = ya.verify_shngroot_v2_header(hdr)
        self.assertEqual([e["name"] for e in parsed], expected_names)

        # Explicitly verify that the legacy broken 80-byte header is rejected!
        broken = bytearray(4096)
        struct.pack_into("<8sIIQ", broken, 0, b"SHNGROOT", 2, 6, ya.SHNGROOT_TOTAL_BYTES)
        pos = 24
        for ename, eoff, esz, esha in win_entries + obj_entries:
            struct.pack_into("<32sQQ32s", broken, pos, ename.encode().ljust(32, b"\x00"), eoff, esz, esha)
            pos += 80
        broken[4064:4096] = hashlib.sha256(broken[:4064]).digest()
        with self.assertRaises(RuntimeError):
            ya.verify_shngroot_v2_header(bytes(broken))

    def test_vrootkey_injection_and_cryptographic_binding_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            priv1, pub1, key1 = _make_rsa3072_keypair(tdp / "k1") if (tdp / "k1").mkdir() or True else (None, None, None)
            priv2, pub2, key2 = _make_rsa3072_keypair(tdp / "k2") if (tdp / "k2").mkdir() or True else (None, None, None)
            rp1 = _build_signed_vrootb01(tdp / "k1", priv1, key1)

            # Simulate an unprelinked XNU binary containing compile-time key2
            kernel_buf = bytearray(b"\x00" * 4096 + key2.read_bytes() + b"\x00" * 4096)
            fake_kernel = tdp / "kernel.macho"
            fake_kernel.write_bytes(bytes(kernel_buf))

            # Before patching VROOTKEY: binding verification MUST FAIL (this was the v1.0.2 bootloop!)
            with self.assertRaises(RuntimeError):
                ya.verify_kernel_vroot_binding(fake_kernel, rp1, key1, pub_pem=pub1)

            # Inject key1 via local_prelink_yudi.inject_vroot_key -> MUST PASS!
            prelink_mod.inject_vroot_key(kernel_buf, key1)
            fake_kernel.write_bytes(bytes(kernel_buf))
            ya.verify_kernel_vroot_binding(fake_kernel, rp1, key1, pub_pem=pub1)

            # Verify run_update key extraction roundtrip recovers exact key1
            extracted = ya.extract_vroot_key_from_kernel(fake_kernel)
            self.assertEqual(extracted, key1.read_bytes())

    def test_v110_kernel_args_and_16k_pagesize_gate(self) -> None:
        for mode_arg in ("aks-data-identity=1", "aks-data-identity=2"):
            full = f"{ya.V110_KERNEL_ARGS} {mode_arg}"
            self.assertLess(len(full.encode("utf-8")), 900, f"V110_KERNEL_ARGS too close to 1000B limit: {len(full)} B")
            toks = set(full.split())
            self.assertIn("uefi-watchdog=0", toks, "SM8475 yudi has no Gunyah EL2 WDT; uefi-watchdog=0 must be set!")
            self.assertIn("cdsp=0", toks, "cdsp=0 must be set explicitly on default v1.1.0 boot")
            self.assertIn("cam=0", toks, "cam=0 must be set explicitly on default v1.1.0 boot")
            self.assertIn("gpu-turnip=1", toks)
            self.assertIn("gpu-metal=1", toks)
            self.assertIn("use_contiguous_hint=0", toks)
            self.assertIn("ir3-debug=noaliastex", toks)
            self.assertIn("ci-mps=0", toks)
            for forbidden in ("cs_enforcement_disable", "amfi_get_out_of_my_way", "allow_unauthenticated_root"):
                self.assertNotIn(forbidden, full)

        # Synthetic arm64 Mach-O with LC_CODE_SIGNATURE pageSize = 12 (4096) vs 14 (16384)
        def synth_macho(page_shift: int) -> bytes:
            cd = bytearray(64)
            struct.pack_into(">II", cd, 0, 0xFADE0C02, len(cd))
            cd[37] = 2  # SHA-256
            cd[39] = page_shift
            sb = struct.pack(">III", 0xFADE0CC0, 20 + len(cd), 1) + struct.pack(">II", 0, 20) + bytes(cd)
            sig_off = 64
            hdr = struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 16, 0, 0)
            lc = struct.pack("<4I", 0x1D, 16, sig_off, len(sb))
            return hdr + lc + bytes(sig_off - len(hdr) - len(lc)) + sb

        self.assertEqual(ya.extract_macho_pagesize(synth_macho(12)), 4096)
        self.assertEqual(ya.extract_macho_pagesize(synth_macho(14)), 16384)
        self.assertIsNone(ya.extract_macho_pagesize(b"#!/bin/sh\necho hi\n"))

    def test_verify_boot_image_before_flash_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            fat = bytearray(4096)
            fat[510] = 0x55
            fat[511] = 0xAA
            crc = zlib.crc32(fat) & 0xFFFFFFFF
            pf = bytearray(4096)
            struct.pack_into("<8sIIQI", pf, 0, b"PONGFAT1", 1, 4096, len(fat), crc)
            rd = bytes(pf) + bytes(fat)
            k = b"FAKEKERNEL" * 100
            kp, rp, out = tdp / "k", tdp / "r", tdp / "boot.img"
            kp.write_bytes(k)
            rp.write_bytes(rd)
            subprocess.run(
                [sys.executable, str(REPO / "installer/backend/mkbootimg_v4.py"),
                 "--header_version", "4", "--kernel", str(kp), "--ramdisk", str(rp), "-o", str(out)],
                check=True,
            )
            ya.verify_boot_image_before_flash(out)

            # Corrupt one byte of FAT -> PONGFAT1 CRC gate MUST fail
            bad = bytearray(out.read_bytes())
            bad[4096 + 4096 + 4096 + 10] ^= 0xFF
            bad_p = tdp / "bad.img"
            bad_p.write_bytes(bytes(bad))
            with self.assertRaises(RuntimeError):
                ya.verify_boot_image_before_flash(bad_p)

    def test_sleepd_plist_path_matches_data_seed_install_path(self) -> None:
        import plistlib
        plist = plistlib.loads((REPO / "tools/com.yudi.sleepd.plist").read_bytes())
        prog = plist["ProgramArguments"][0].lstrip("/")
        seed_src = (REPO / "installer/backend/yudi_data_seed.py").read_text(encoding="utf-8")
        self.assertIn(f'"{prog}"', seed_src)

    def test_data_seed_auto_login_virtual_keyboard_and_no_disabled_securetoken(self) -> None:
        import yudi_data_seed as yds
        seed_src = (REPO / "installer/backend/yudi_data_seed.py").read_text(encoding="utf-8")
        code_only = "\n".join(l for l in seed_src.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("DisabledTags;SecureToken", code_only)
        self.assertIn('"autoLoginUser"', code_only)
        self.assertIn("encode_kcpassword", code_only)
        self.assertIn("virtualKeyboardOnOff", code_only)
        self.assertIn("virtualKeyboardEnabledByAccessibility", code_only)
        # Verify kcpassword encoding round-trips exact 12-byte padded XOR for "1234"
        enc = yds.encode_kcpassword("1234")
        self.assertEqual(len(enc), 12)
        dec = bytes(b ^ yds.KCPASSWORD_KEY[i % len(yds.KCPASSWORD_KEY)] for i, b in enumerate(enc))
        self.assertEqual(dec.split(b"\x00", 1)[0], b"1234")

    def test_shngdata_init_and_dbr_seed_identity_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            # Build a synthetic DBRDISK1 seed (logical 8 MiB, 2 non-zero pages)
            disk_sz = 8 * 1024 * 1024
            p0 = b"\xAA" * 4096
            p3 = b"\x55" * 4096
            dbr = (
                struct.pack("<8sIIQQ", b"DBRDISK1", 1, 4096, disk_sz, 2)
                + struct.pack("<QQ", 0, 4096)
                + struct.pack("<QQ", 3 * 4096, 4096)
                + p0
                + p3
            )
            dbr_path = tdp / "scratch-data.img"
            dbr_path.write_bytes(dbr)
            got_sz, got_id = ya.compute_dbr_seed_identity(dbr_path)
            self.assertEqual(got_sz, disk_sz)
            expected_id = hashlib.sha256(
                b"SHNGSEED2" + struct.pack("<Q", disk_sz)
                + struct.pack("<Q", 0) + p0
                + struct.pack("<Q", 3) + p3
            ).hexdigest()
            self.assertEqual(got_id, expected_id)

            # Simulate a 32 MiB userdata file (tiny reserve_mib=1, root_img_bytes=4 MiB)
            fake_ud = tdp / "userdata.img"
            ud_bytes = 32 * 1024 * 1024
            with fake_ud.open("wb") as f:
                f.truncate(ud_bytes)
            first_lba = ya.init_shngdata_store(
                fake_ud, got_sz, got_id, userdata_bytes=ud_bytes, root_img_bytes=4 * 1024 * 1024, reserve_mib=1
            )
            pages = got_sz // 4096
            bitmap = (pages + 8 * 4096 - 1) // (8 * 4096)
            expected_first = (ud_bytes // 4096) - 256 - (1 + bitmap + pages)
            self.assertEqual(first_lba, expected_first)
            with fake_ud.open("rb") as f:
                f.seek(first_lba * 4096)
                hdr = f.read(64)
            self.assertEqual(hdr[:8], b"SHNGDATA")
            self.assertEqual(struct.unpack_from("<IIQ", hdr, 8), (1, 64, pages))
            self.assertEqual(hdr[24:56].hex(), got_id)
            self.assertEqual(struct.unpack_from("<I", hdr, 56)[0], 1)
            self.assertEqual(struct.unpack_from("<I", hdr, 60)[0], zlib.crc32(hdr[:60]) & 0xFFFFFFFF)

    def test_upstream_audit_ten_fixes_hard_invariants(self) -> None:
        # Fix 1: SM8475 yudi has no Gunyah EL2 WDT -> uefi-watchdog=0 in builtin, deploy & assemble, and BootLog gates on boot_reset_probe
        self.assertIn("uefi-watchdog=0", (REPO / "scripts/deploy_yudi_kernel.py").read_text(encoding="utf-8"))
        self.assertIn("uefi-watchdog=0", (REPO / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8"))
        self.assertIn("uefi-watchdog=0", (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8"))
        stage_txt = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("[YUDI-WDT]", stage_txt)
        self.assertIn("if ((autoreset || inherited) && &boot_reset_probe", stage_txt)
        # Fix 2: UEFI CI gate requires clean Multi-RAM High Bank Low and strictly forbids low-bank HLOS overrides
        wf_txt = (REPO / ".github/workflows/build-yudi-installer.yml").read_text(encoding="utf-8")
        self.assertIn('assert b"High Bank Low" in fv', wf_txt)
        self.assertIn('assert bad_region not in fv', wf_txt)
        # Fix 3: regulatory.db + wireless-regdb + bd_m80.elf + paginated BSS RANGE + literal PSK + MAX_BSS 256
        self.assertIn("wireless-regdb", wf_txt)
        self.assertIn('test -s "$ROOT/lib/firmware/regulatory.db"', wf_txt)
        self.assertIn('b"qcom,spmi-sdam"', wf_txt)
        self.assertIn('b"nvmem-reboot-mode"', wf_txt)
        init_txt = (REPO / "installer/backend/init").read_text(encoding="utf-8")
        self.assertIn("/mnt/bluetooth", init_txt)
        self.assertIn("bd_m80.elf", init_txt)
        self.assertIn("amss20.bin", init_txt)
        net_txt = (REPO / "installer/backend/yudi-net").read_text(encoding="utf-8")
        self.assertIn("BSS RANGE=", net_txt)
        self.assertIn("ensure_mac_address", net_txt)
        self.assertNotIn("json.dumps(psk)", net_txt)
        ath_src = (REPO / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        self.assertIn("#define MAX_BSS 256", ath_src)
        self.assertIn("static struct bss *g_bss;", ath_src)
        self.assertIn("yudi_bss_table_ensure", ath_src)
        self.assertIn("b\"__NATIVE_DATA\\x00\"", (REPO / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8"))
        self.assertIn("0x280000", wf_txt)
        # Fix 4: bluetooth_a + pure-Python bluetoothd patcher
        self.assertTrue((REPO / "installer/backend/yudi_bt_patcher.py").is_file())
        self.assertTrue((REPO / "installer/backend/qca_bt_tools/native_macos27.py").is_file())
        # Fix 5: OSK sources + erhai eb92e70 isRunning + YudiKeyboardCover keyboard-cover-attached
        self.assertIn("_UniversalAccessAssistiveControlIsRunning", (REPO / "tools/osk/unixnu-osk.m").read_text(encoding="utf-8"))
        self.assertIn('"keyboard-cover-attached"', (REPO / "package/YudiKeyboardCover.cpp").read_text(encoding="utf-8"))
        # Fix 6: BootWatchdogPolicy preserves disabled.plist on macOS
        bw_txt = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertIn("sheng launch policy (macos merge)", bw_txt)
        # Fix 7: YudiTurnipA730 nullRange/gmemRange/ArmSmmu4KPrivileged + TurnipMetal v1.3.0
        t_txt = (REPO / "package/YudiTurnipA730.cpp").read_text(encoding="utf-8")
        for sym in ("nullRange", "gmemRange", "ArmSmmu4KPrivileged"):
            self.assertIn(sym, t_txt)
        self.assertIn("0ed185c6b13607e8f5697b3bb485465b33c7b031", (REPO / ".github/workflows/build-yudi-selfhosted.yml").read_text(encoding="utf-8"))
        # Fix 8: YudiBatteryReserve reset
        self.assertIn("yudi_battery_reserve_reset", (REPO / "package/YudiBatteryReserve.h").read_text(encoding="utf-8"))
        # Fix 9: installer kernel CONFIG_NVMEM_SPMI_SDAM & CONFIG_NVMEM_REBOOT_MODE
        kcfg = (REPO / "installer/kernel/yudi_installer.config").read_text(encoding="utf-8")
        self.assertIn("CONFIG_NVMEM_SPMI_SDAM=y", kcfg)
        self.assertIn("CONFIG_NVMEM_REBOOT_MODE=y", kcfg)
        # Guard against UnboundLocalError regression in run_install()
        asm_src = (REPO / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8")
        ri = asm_src.split("def run_install(", 1)[1]
        self.assertLess(ri.index('u_dir = pre["userland_dir"]'), ri.index("build_data_seed_from_os_window("))

    def test_pure_python_16k_macho_codesign_passes_apple_codesign_verify(self) -> None:
        if sys.platform != "darwin" or not Path("/bin/ls").is_file():
            self.skipTest("Apple /usr/bin/codesign verification only runs on macOS hosts")
        import yudi_bt_patcher as bt
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            for src in (Path("/bin/ls"), Path("/usr/sbin/bluetoothd")):
                if not src.is_file():
                    continue
                thin = bt.extract_arm64e_slice(src.read_bytes())
                signed, cdhash = bt.codesign_adhoc_16k_preserve(thin, page_size=16384)
                out = tdp / f"{src.name}.16k"
                out.write_bytes(signed)
                out.chmod(0o755)
                v = subprocess.run(["codesign", "--verify", "--strict", "--verbose=4", str(out)], capture_output=True, text=True)
                self.assertEqual(v.returncode, 0, f"codesign --verify failed for {src.name}: {v.stderr}")
                d = subprocess.run(["codesign", "--display", "--verbose=4", str(out)], capture_output=True, text=True)
                self.assertIn(f"CDHash={cdhash.hex()}", d.stderr)
                self.assertIn("Page size=16384", d.stderr)
                orig_thin = tdp / f"{src.name}.orig_thin"
                orig_thin.write_bytes(thin)
                e1 = subprocess.run(["codesign", "--display", "--entitlements", ":-", str(orig_thin)], capture_output=True)
                e2 = subprocess.run(["codesign", "--display", "--entitlements", ":-", str(out)], capture_output=True)
                self.assertEqual(e1.stdout, e2.stdout, f"Entitlements changed for {src.name}")

    def test_patch_yudi_adt_outside_memory_safe_2gib_dram_and_no_floor(self) -> None:
        import patch_yudi_adt as pa
        chosen = pa.AdtNode(
            properties=[
                ("name", 0, b"chosen\x00"),
                ("dram-base", 0, struct.pack("<Q", 0x800000000)),
                ("dram-size", 0, struct.pack("<Q", 0x280000000)),
                ("darwinboot-memory-size", 0, struct.pack("<Q", 0x280000000)),
                ("darwinboot-memory-floor", 0, struct.pack("<Q", 0x800000000)),
            ]
        )
        root = pa.AdtNode(properties=[("name", 0, b"device-tree\x00")], children=[chosen])
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            inp, outp = tdp / "in.adt", tdp / "out.adt"
            inp.write_bytes(pa.serialize_adt(root))
            subprocess.run(
                [sys.executable, str(REPO / "scripts/patch_yudi_adt.py"), str(inp), "-o", str(outp), "--outside-memory"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            patched = pa.parse_adt(outp.read_bytes())
            ch = patched.find("/chosen")
            self.assertIsNotNone(ch)
            props = {k: v for k, _, v in ch.properties}
            self.assertEqual(struct.unpack("<Q", props["dram-base"])[0], 0x80000000)
            self.assertEqual(struct.unpack("<Q", props["dram-size"])[0], 0x80000000)
            self.assertEqual(struct.unpack("<Q", props["darwinboot-memory-size"])[0], 0x180000000)
            self.assertNotIn("darwinboot-memory-floor", props)
            self.assertEqual(len(props["darwinboot-memory-outside"]), 64 * 16)
            self.assertGreaterEqual(len(props["darwinboot-memory-outside-kept"]), 8 * 16)

    def test_http_range_file_readahead_and_stalled_edge_retry(self) -> None:
        payload = bytes((i * 37) & 0xFF for i in range(512 * 1024))
        calls: list[str] = []

        class FakeResp:
            def __init__(self, data: bytes, *, status: int = 206, headers: dict | None = None) -> None:
                self._data = data
                self._off = 0
                self.status = status
                self.headers = headers if headers is not None else {"Content-Length": str(len(payload))}

            def read(self, n: int = -1) -> bytes:
                if n < 0:
                    out = self._data[self._off :]
                    self._off = len(self._data)
                    return out
                out = self._data[self._off : self._off + n]
                self._off += len(out)
                return out

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_opener(req, timeout=30):
            rng = req.get_header("Range")
            calls.append(rng or "HEAD")
            if not rng:
                return FakeResp(b"", status=200, headers={"Content-Length": str(len(payload))})
            s, e = (int(x) for x in rng.split("=")[1].split("-"))
            return FakeResp(
                payload[s : e + 1],
                status=206,
                headers={"Content-Range": f"bytes {s}-{e}/{len(payload)}"},
            )

        rf = ya.HttpRangeFile(
            "https://updates.cdn-apple.com/test.ipsw",
            opener=fake_opener,
            readahead_bytes=256 * 1024,
            retry_sleep_s=0.0,
        )
        # 64 sequential 4 KiB reads (= 256 KiB) must trigger ONLY 1 Range request (not 64)!
        got = b"".join(rf.read(4096) for _ in range(64))
        self.assertEqual(got, payload[: 256 * 1024])
        range_calls = [c for c in calls if c != "HEAD"]
        self.assertEqual(len(range_calls), 1, f"Expected 1 read-ahead Range request, got {range_calls}")

        # Verify stalled-edge abort resumes from start + len(got) with ZERO double-counting in on_bytes!
        big = bytes((i * 17) & 0xFF for i in range(2 << 20))
        attempts = {"n": 0}
        seen_ranges: list[str] = []
        counted_bytes = {"n": 0}

        class SlowThenFastResp(FakeResp):
            def __init__(self, data: bytes, slow: bool, start_off: int) -> None:
                super().__init__(
                    data,
                    status=206,
                    headers={"Content-Range": f"bytes {start_off}-{start_off + len(data) - 1}/{len(big)}"},
                )
                self._slow = slow

            def read(self, n: int = -1) -> bytes:
                if self._slow:
                    import time
                    time.sleep(0.06)
                    return super().read(min(1024, n if n > 0 else 1024))
                return super().read(n)

        def flaky_opener(req, timeout=30):
            attempts["n"] += 1
            rng = req.get_header("Range")
            seen_ranges.append(rng)
            s, e = (int(x) for x in rng.split("=")[1].split("-"))
            return SlowThenFastResp(big[s : e + 1], slow=(attempts["n"] == 1), start_off=s)

        rf2 = ya.HttpRangeFile(
            "https://updates.cdn-apple.com/test2.ipsw",
            size=len(big),
            opener=flaky_opener,
            stall_check_s=0.05,
            min_rate_bps=500 * 1024,
            retry_sleep_s=0.0,
        )
        self.assertEqual(
            rf2.fetch_range(0, len(big) - 1, on_bytes=lambda n: counted_bytes.__setitem__("n", counted_bytes["n"] + n)),
            big,
        )
        self.assertEqual(attempts["n"], 2, "Stalled CDN edge should abort after stall_check_s and succeed on retry")
        self.assertEqual(seen_ranges[0], f"bytes=0-{len(big) - 1}")
        self.assertTrue(seen_ranges[1].startswith("bytes=1024-"), f"Expected partial resume at 1024, got {seen_ranges}")
        self.assertEqual(counted_bytes["n"], len(big), "on_bytes must NEVER double-count bytes across retries!")

        # Verify HTTP 200 (non-206) is rejected immediately, HTTP 404 fails fast on 1st attempt,
        # and HEAD without Content-Length falls back to Range: bytes=0-0!
        import urllib.error
        rf_bad200 = ya.HttpRangeFile(
            "https://updates.cdn-apple.com/bad200.ipsw",
            size=4096,
            opener=lambda req, timeout=30: FakeResp(b"X" * 4096, status=200),
            max_retries=2,
            retry_sleep_s=0.0,
        )
        with self.assertRaises(RuntimeError):
            rf_bad200.fetch_range(0, 1023)

        # HTTP 206 without Content-Range header must also be rejected
        rf_nocr = ya.HttpRangeFile(
            "https://updates.cdn-apple.com/nocr.ipsw",
            size=4096,
            opener=lambda req, timeout=30: FakeResp(b"X" * 1024, status=206, headers={}),
            max_retries=2,
            retry_sleep_s=0.0,
        )
        with self.assertRaises(RuntimeError):
            rf_nocr.fetch_range(0, 1023)

        c404 = {"n": 0}
        def err404_opener(req, timeout=30):
            c404["n"] += 1
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        rf_404 = ya.HttpRangeFile(
            "https://updates.cdn-apple.com/missing.ipsw",
            size=4096,
            opener=err404_opener,
            max_retries=6,
            retry_sleep_s=0.0,
        )
        with self.assertRaises(urllib.error.HTTPError):
            rf_404.fetch_range(0, 1023)
        self.assertEqual(c404["n"], 1, "HTTP 404 must fail fast on 1st attempt without retrying")

        def head_no_cl_opener(req, timeout=30):
            if req.get_method() == "HEAD":
                return FakeResp(b"", status=200, headers={})
            return FakeResp(b"P", status=206, headers={"Content-Range": "bytes 0-0/123456789"})
        rf_probe = ya.HttpRangeFile(
            "https://updates.cdn-apple.com/probe.ipsw",
            opener=head_no_cl_opener,
            retry_sleep_s=0.0,
        )
        self.assertEqual(rf_probe.size, 123456789)

    def test_write_all_handles_short_writes_and_rc6_audit_invariants(self) -> None:
        # 1. write_all loops until every byte is written
        class ShortWriter:
            def __init__(self) -> None:
                self.buf = bytearray()
            def write(self, view):
                chunk = bytes(view[:7])
                self.buf.extend(chunk)
                return len(chunk)
        sw = ShortWriter()
        ya.write_all(sw, b"0123456789abcdef" * 3)
        self.assertEqual(bytes(sw.buf), b"0123456789abcdef" * 3)

        # 2. --strip-outside-memory removes unsafe darwinboot-memory-outside* and restores high bank
        import patch_yudi_adt as pa
        chosen = pa.AdtNode(
            properties=[
                ("name", 0, b"chosen\x00"),
                ("dram-base", 0, struct.pack("<Q", 0x80000000)),
                ("dram-size", 0, struct.pack("<Q", 0x80000000)),
                ("darwinboot-memory-size", 0, struct.pack("<Q", 0x180000000)),
                ("darwinboot-memory-outside", 0, bytes(64 * 16)),
                ("darwinboot-memory-outside-kept", 0, bytes(8 * 16)),
            ]
        )
        root = pa.AdtNode(properties=[("name", 0, b"device-tree\x00")], children=[chosen])
        with tempfile.TemporaryDirectory() as td:
            inp, outp = Path(td) / "in.adt", Path(td) / "out.adt"
            inp.write_bytes(pa.serialize_adt(root))
            subprocess.run(
                [sys.executable, str(REPO / "scripts/patch_yudi_adt.py"), str(inp), "-o", str(outp), "--strip-outside-memory"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            props = {k: v for k, _, v in pa.parse_adt(outp.read_bytes()).find("/chosen").properties}
            self.assertNotIn("darwinboot-memory-outside", props)
            self.assertNotIn("darwinboot-memory-outside-kept", props)
            self.assertEqual(struct.unpack("<Q", props["dram-base"])[0], 0x800000000)
            self.assertEqual(struct.unpack("<Q", props["dram-size"])[0], 0x280000000)
            self.assertEqual(struct.unpack("<Q", props["darwinboot-memory-size"])[0], 0x280000000)

        # 3. Code-level audit invariants across kernel + installer
        with self.assertRaises(ValueError):
            ya.official_apple_url("https://evil.example/fake.ipsw")
        with self.assertRaises(ValueError):
            ya.AppleRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/fake.ipsw")
        asm_txt = (REPO / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8")
        self.assertNotIn('"--outside-memory"', asm_txt, "LETHAL: must not pass --outside-memory with FD lacking outside-kept")
        self.assertIn('"--strip-outside-memory"', asm_txt)
        self.assertIn("build_opener(AppleRedirect())", asm_txt)
        self.assertIn("write_all(", asm_txt)
        self.assertIn("hpbtfw21.tlv", asm_txt)

        bwp_txt = (REPO / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        self.assertNotIn("cdsp=1", bwp_txt)
        self.assertNotIn("cam=1", bwp_txt)
        self.assertNotIn("cpufreq-boost=1", bwp_txt)

        stage_txt = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        self.assertIn("if (inherited && &boot_reset_watchdog)", stage_txt)
        self.assertIn("thw.restartGpu = restartGpu;", stage_txt)
        self.assertIn("attachParent->detach(origAttachParent)", stage_txt)

        ath_txt = (REPO / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        self.assertIn("__atomic_compare_exchange_n(&g_bss", ath_txt)
        self.assertIn("__atomic_compare_exchange_n(&g_tx_ring", ath_txt)
        self.assertIn("nw_wifi_bss_count(void) { lock();", ath_txt)

        tm_patch_txt = (REPO / "scripts/patch_turnipmetal_a730.py").read_text(encoding="utf-8")
        self.assertIn("spans[i].bytes%PAGE_SIZE", tm_patch_txt)
        self.assertIn("address%GPU_CPU_PAGE_SIZE", tm_patch_txt)

        touch_txt = (REPO / "package/YudiTouchProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("idlePolls >= 64u", touch_txt)

        bat_txt = (REPO / "package/YudiBatteryReserve.h").read_text(encoding="utf-8")
        self.assertIn("if (!r || !b) return v;", bat_txt)

        setup_txt = (REPO / "installer/backend/yudi_setup.py").read_text(encoding="utf-8")
        self.assertIn("self._tx_active", setup_txt)
        self.assertIn("self._tx_ever_wrote", setup_txt)
        self.assertIn("self._want_wifi_after_cancel", setup_txt)
        self.assertIn("boot_slot.Damaged", setup_txt)
        self.assertIn("1024 if gb > 700", setup_txt)

        bs_txt = (REPO / "installer/backend/boot_slot.py").read_text(encoding="utf-8")
        self.assertIn("os.O_RDONLY if readonly else os.O_RDWR", bs_txt)
        self.assertIn("readonly=True", asm_txt)
        self.assertIn("ensure_lba0_invalidated", asm_txt)

        pkg_txt = (REPO / "scripts/package_v110_prebuilts.py").read_text(encoding="utf-8")
        self.assertIn('assert b"High Bank Low" in fv', pkg_txt)
        self.assertIn("assert bad_region not in fv", pkg_txt)
        self.assertIn('"cdsp=1" not in btoks', pkg_txt)

        seed_txt = (REPO / "installer/backend/yudi_data_seed.py").read_text(encoding="utf-8")
        self.assertIn("check=not data_err", seed_txt)
        self.assertIn("for dn in ds:", seed_txt)

    def test_collect_userland_excludes_benchmarks_and_monotonic_progress(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            u = Path(td)
            (u / "bin").mkdir()
            for name in ("unixnu-osk", "yudi-npu-cli", "metal-bench", "metal-conformance", "metal-rays"):
                (u / "bin" / name).write_bytes(b"#!/bin/sh\n")
            entries, _ = ya.collect_userland_addon_entries(u, include_modem_bt=False)
            names = {e[0] for e in entries}
            self.assertIn("bin/unixnu-osk", names)
            self.assertIn("bin/yudi-npu-cli", names)
            for excluded in ("bin/metal-bench", "bin/metal-conformance", "bin/metal-rays"):
                self.assertNotIn(excluded, names)

        seen: list[int] = []
        rep = ya.MonotonicReporter(lambda step, pct, *a: seen.append(pct))
        for raw in (10, 50, 70, 55, 62, 74, 70, 92, 100):
            rep("download", raw)
        self.assertEqual(seen, [10, 50, 70, 70, 70, 74, 74, 92, 100])
        self.assertEqual(seen, sorted(seen))


if __name__ == "__main__":
    unittest.main()
