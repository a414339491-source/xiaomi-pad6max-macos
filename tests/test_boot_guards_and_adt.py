"""Unit tests for ADT parser/patcher and boot image safety guards."""
from __future__ import annotations

import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import patch_yudi_adt as adt  # noqa: E402


class TestAdtPatcher(unittest.TestCase):
    def _sample_adt(self) -> bytes:
        product = adt.AdtNode(
            properties=[
                ("name", 0, b"product\x00"),
                ("product-name", 0, b"MacBook Pro\x00"),
                ("partially-occluded-display", 0, struct.pack("<I", 1)),
                ("has-round-cornered-mac-display", 0, struct.pack("<I", 1)),
            ]
        )
        root = adt.AdtNode(
            properties=[("name", 0, b"device-tree\x00"), ("model", 0, b"Mac17,11\x00")],
            children=[product],
        )
        return adt.serialize_adt(root)

    def test_roundtrip_identity(self) -> None:
        raw = self._sample_adt()
        parsed = adt.parse_adt(raw)
        self.assertEqual(adt.serialize_adt(parsed), raw)

    def test_remove_notch_deletes_properties_cleanly(self) -> None:
        raw = self._sample_adt()
        root = adt.parse_adt(raw)
        prod = root.find("/product")
        self.assertIsNotNone(prod)
        for prop in adt.NOTCH_PROPERTIES:
            self.assertTrue(prod.delete_property(prop))
        rebuilt = adt.serialize_adt(root)
        # Each deleted 4-byte property removes 32 (name) + 4 (len) + 4 (val) = 40 bytes
        self.assertEqual(len(rebuilt), len(raw) - 80)
        reparsed = adt.parse_adt(rebuilt)
        prop_names = [k for k, _, _ in reparsed.find("/product").properties]
        self.assertNotIn("partially-occluded-display", prop_names)
        self.assertNotIn("has-round-cornered-mac-display", prop_names)
        self.assertIn("product-name", prop_names)

    def test_soc_name_and_fairplay_defaults(self) -> None:
        raw = self._sample_adt()
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "in.adt"
            out = Path(td) / "out.adt"
            inp.write_bytes(raw)
            res = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts/patch_yudi_adt.py"),
                    "--verify-roundtrip", "--soc-name", "Snapdragon 8+ Gen 1",
                    "--fairplay-defaults", str(inp), "-o", str(out),
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("Snapdragon 8+ Gen 1", res.stdout)
            parsed = adt.parse_adt(out.read_bytes())
            prod = dict((k, v) for k, _, v in parsed.find("/product").properties)
            self.assertEqual(prod["product-soc-name"], b"Snapdragon 8+ Gen 1\x00")
            defs = dict((k, v) for k, _, v in parsed.find("/defaults").properties)
            self.assertEqual(defs["insecure_hpr"], struct.pack("<I", 1))
            self.assertEqual(defs["fp-identity-scrambler-version"], struct.pack("<I", 2))
            self.assertEqual(defs["no-effaceable-storage"], struct.pack("<I", 1))

    def test_macos27_text_fixups_adt(self) -> None:
        raw = self._sample_adt()
        with tempfile.TemporaryDirectory() as td:
            inp = Path(td) / "in.adt"
            out = Path(td) / "out.adt"
            inp.write_bytes(raw)
            subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts/patch_yudi_adt.py"),
                    "--verify-roundtrip", "--no-camera-housing", "--macos27-text-fixups",
                    str(inp), "-o", str(out),
                ],
                capture_output=True, text=True, check=True,
            )
            parsed = adt.parse_adt(out.read_bytes())
            chosen = dict((k, v) for k, _, v in parsed.find("/chosen").properties)
            entries = [x for x in chosen["text-fixups"].split(b"\x00") if x]
            self.assertEqual(len(entries), 19)
            joined = b"\n".join(entries).decode()
            self.assertIn("appstoreagent,6d3388", joined)
            self.assertIn("MenuBarAgent,1fba74", joined)
            self.assertIn("MenuBarAgent,1b86e8", joined)
            self.assertIn("loginwindow,7e53c,65050054,1f2003d5", joined)
            self.assertIn("loginwindow,7e5f0,44b1ff54,8afdff17", joined)
            self.assertIn(
                "dyld_shared_cache_arm64e.01,30c2c50,e8fa4139,b9fcff17",
                joined,
            )
            self.assertIn(
                "dyld_shared_cache_arm64e.01,30bb264,a8fa413988cb0737882435b008f944f9,"
                "a84a467908011132a84a06795afeff17",
                joined,
            )
            self.assertIn(
                "dyld_shared_cache_arm64e.01,3120014,48fb4139484300376821359008f944f9,"
                "484b467908011132484b067918020014",
                joined,
            )
            self.assertIn(
                "dyld_shared_cache_arm64e.01,30b7370,48c301b4a8fa4139f57b00f988000037,"
                "680000b5a84ac67908c3f936f57b00f9",
                joined,
            )
            self.assertIn(
                "dyld_shared_cache_arm64e.01,30b7380,a82435d0,03000014",
                joined,
            )

    def test_macos27_http1_final_chunk_text_fixups_bounds_and_disasm(self) -> None:
        import re

        bwp_text = (ROOT / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        adt_text = (ROOT / "scripts/patch_yudi_adt.py").read_text(encoding="utf-8")

        # 1. Security Intact: zero forbidden AMFI / CS weakening tokens
        for tok in (
            "cs_enforcement_disable",
            "amfi_get_out_of_my_way",
            "amfi_allow_any_signature",
        ):
            self.assertNotIn(tok, bwp_text)
            self.assertNotIn(tok, adt_text)

        # 2. Extract text-fixupN=... entries from PE_builtin_boot_args and check contiguity & bounds
        m_args = re.search(r"char\s+PE_builtin_boot_args\[\]\s*=(.*?);", bwp_text, re.S)
        self.assertIsNotNone(m_args)
        boot_arg_fixups = re.findall(r"text-fixup(\d+)=([^\s\"\\]+)", m_args.group(1))
        indices = [int(i) for i, _ in boot_arg_fixups]
        self.assertEqual(indices, [0, 1, 2, 3, 4, 5, 6])
        self.assertLessEqual(max(indices), 7)
        for idx, val in boot_arg_fixups:
            self.assertLess(len(val), 160, f"text-fixup{idx} exceeds TUNABLE_STR(160): {len(val)}")

        adt_entries = [x.decode("ascii") for x in adt.MACOS27_TEXT_FIXUPS.split(b"\x00") if x]
        self.assertEqual(len(adt_entries), 19)
        self.assertEqual(len(adt_entries) + len(boot_arg_fixups), 26)
        self.assertLessEqual(len(adt_entries) + len(boot_arg_fixups), 32)  # CS_TEXT_FIXUP_MAX

        # 3. text-fixup2..6 must match the 5 dyld_shared_cache_arm64e.01 ADT entries byte-for-byte
        boot_map = {int(i): val for i, val in boot_arg_fixups}
        expected_http1 = [
            "dyld_shared_cache_arm64e.01,30c2c50,e8fa4139,b9fcff17",
            "dyld_shared_cache_arm64e.01,30bb264,a8fa413988cb0737882435b008f944f9,"
            "a84a467908011132a84a06795afeff17",
            "dyld_shared_cache_arm64e.01,3120014,48fb4139484300376821359008f944f9,"
            "484b467908011132484b067918020014",
            "dyld_shared_cache_arm64e.01,30b7370,48c301b4a8fa4139f57b00f988000037,"
            "680000b5a84ac67908c3f936f57b00f9",
            "dyld_shared_cache_arm64e.01,30b7380,a82435d0,03000014",
        ]
        self.assertEqual([boot_map[i] for i in (2, 3, 4, 5, 6)], expected_http1)
        self.assertEqual(adt_entries[-5:], expected_http1)

        # 4. Page-boundary, length & pairwise non-overlapping range invariants
        def check_table(entries_list: list[str], label: str) -> None:
            per_target: dict[str, list[tuple[int, int, str]]] = {}
            for entry in entries_list:
                parts = entry.split(",")
                self.assertEqual(len(parts), 4, f"{label} malformed fixup: {entry}")
                target, foff_hex, orig_hex, repl_hex = parts
                foff = int(foff_hex, 16)
                orig = bytes.fromhex(orig_hex)
                repl = bytes.fromhex(repl_hex)
                self.assertEqual(len(orig), len(repl), f"{label} length mismatch: {entry}")
                self.assertGreaterEqual(len(orig), 1)
                self.assertLessEqual(len(orig), 16)
                self.assertLessEqual((foff & 0xFFF) + len(orig), 0x1000, f"{label} 4K page cross: {entry}")
                self.assertLessEqual((foff & 0x3FFF) + len(orig), 0x4000, f"{label} 16K page cross: {entry}")
                per_target.setdefault(target, []).append((foff, foff + len(orig), entry))
            for target, spans in per_target.items():
                spans.sort(key=lambda t: t[0])
                for (s0, e0, ent0), (s1, e1, ent1) in zip(spans, spans[1:]):
                    self.assertLessEqual(
                        e0,
                        s1,
                        f"{label} overlapping ranges in {target}: [{s0:#x},{e0:#x}) ({ent0}) vs [{s1:#x},{e1:#x}) ({ent1})",
                    )

        check_table(adt_entries, "ADT")
        check_table([val for _, val in boot_arg_fixups], "boot-arg")

        # 5. Real ARM64 disassembly gate (xcrun clang + xcrun objdump -d) + exact branch target VA checks
        b_sites = [
            # (foff_hex, base_va, expected_b_target_va, expected_b_delta, expected_disasm_patterns)
            (
                "30c2c50",
                0x1834C2C50,
                0x1834C1F34,
                -0xD1C,
                [r"\bb\s+"],
            ),
            (
                "30bb264",
                0x1834BB264,
                0x1834BABD8,
                -0x698,
                [
                    r"\bldrh\s+w8,\s*\[x21,\s*#0x324\]|\bldrh\s+w8,\s*\[x21,\s*#804\]",
                    r"\borr\s+w8,\s*w8,\s*#0x8000",
                    r"\bstrh\s+w8,\s*\[x21,\s*#0x324\]|\bstrh\s+w8,\s*\[x21,\s*#804\]",
                    r"\bb\s+",
                ],
            ),
            (
                "3120014",
                0x183520014,
                0x183520880,
                +0x860,
                [
                    r"\bldrh\s+w8,\s*\[x26,\s*#0x324\]|\bldrh\s+w8,\s*\[x26,\s*#804\]",
                    r"\borr\s+w8,\s*w8,\s*#0x8000",
                    r"\bstrh\s+w8,\s*\[x26,\s*#0x324\]|\bstrh\s+w8,\s*\[x26,\s*#804\]",
                    r"\bb\s+",
                ],
            ),
            (
                "30b7380",
                0x1834B7380,
                0x1834B738C,
                +0xC,
                [r"\bb\s+"],
            ),
        ]
        by_foff = {e.split(",")[1]: bytes.fromhex(e.split(",")[3]) for e in expected_http1}

        def disasm_words(td: str, foff_hex: str, words: list[int], patterns: list[str]) -> None:
            asm_path = Path(td) / f"site_{foff_hex}.s"
            obj_path = Path(td) / f"site_{foff_hex}.o"
            asm_lines = [".text", ".p2align 2", f"_site_{foff_hex}:"] + [
                f"  .long 0x{w:08x}" for w in words
            ]
            asm_path.write_text("\n".join(asm_lines) + "\n", encoding="utf-8")
            subprocess.run(
                ["xcrun", "clang", "-target", "arm64-apple-macos15.0", "-c", str(asm_path), "-o", str(obj_path)],
                check=True,
            )
            dis = subprocess.check_output(["xcrun", "objdump", "-d", "--arch=arm64", str(obj_path)], text=True)
            insn_lines = [
                ln for ln in dis.splitlines()
                if re.match(r"^\s*[0-9a-f]+:\s+(?:[0-9a-f]{8}|(?:[0-9a-f]{2}\s+){4})\s+\S+", ln)
            ]
            self.assertEqual(len(insn_lines), len(patterns), f"{foff_hex}: unexpected disasm:\n{dis}")
            for ln, pat in zip(insn_lines, patterns):
                self.assertRegex(ln, pat, f"{foff_hex}: line {ln!r} did not match {pat!r}")

        with tempfile.TemporaryDirectory() as td:
            for foff_hex, base_va, exp_target, exp_delta, patterns in b_sites:
                repl = by_foff[foff_hex]
                self.assertEqual(len(repl) % 4, 0)
                words = [struct.unpack_from("<I", repl, off)[0] for off in range(0, len(repl), 4)]
                b_word = words[-1]
                self.assertEqual(b_word & 0xFC000000, 0x14000000, f"last insn not B: 0x{b_word:08x}")
                imm26 = b_word & 0x03FFFFFF
                if imm26 & 0x02000000:
                    imm26 -= 0x04000000
                delta = imm26 * 4
                b_pc = base_va + (len(words) - 1) * 4
                self.assertEqual(delta, exp_delta, f"{foff_hex}: delta {delta:#x} != {exp_delta:#x}")
                self.assertEqual(b_pc + delta, exp_target, f"{foff_hex}: target {b_pc + delta:#x} != {exp_target:#x}")
                disasm_words(td, foff_hex, words, patterns)

            # Site D part 1 (30b7370, VA 0x1834B7370): cbnz x8 +0xC, ldrsh w8 [x21,#804], tbz w8 #31 +0x3860, str x21 [sp,#240]
            repl_d1 = by_foff["30b7370"]
            self.assertEqual(len(repl_d1), 16)
            w_d1 = [struct.unpack_from("<I", repl_d1, off)[0] for off in range(0, 16, 4)]
            # +0: cbnz x8, +0xC -> 0x1834B737C
            self.assertEqual(w_d1[0] & 0xFF00001F, 0xB5000008, f"30b7370+0 not cbnz x8: 0x{w_d1[0]:08x}")
            imm19 = (w_d1[0] >> 5) & 0x7FFFF
            if imm19 & 0x40000:
                imm19 -= 0x80000
            self.assertEqual(imm19 * 4, 0xC)
            self.assertEqual(0x1834B7370 + imm19 * 4, 0x1834B737C)
            # +8: tbz w8, #31, +0x3860 -> 0x1834BABD8
            self.assertEqual(w_d1[2] & 0x7F00001F, 0x36000008, f"30b7370+8 not tbz x8/w8: 0x{w_d1[2]:08x}")
            b5 = (w_d1[2] >> 31) & 1
            b40 = (w_d1[2] >> 19) & 0x1F
            imm14 = (w_d1[2] >> 5) & 0x3FFF
            if imm14 & 0x2000:
                imm14 -= 0x4000
            self.assertEqual((b5, b40, imm14), (0, 31, 0xE18))
            self.assertEqual(imm14 * 4, 0x3860)
            self.assertEqual(0x1834B7378 + imm14 * 4, 0x1834BABD8)
            disasm_words(
                td,
                "30b7370",
                w_d1,
                [
                    r"\bcbnz\s+x8,\s+",
                    r"\bldrsh\s+w8,\s*\[x21,\s*#0x324\]|\bldrsh\s+w8,\s*\[x21,\s*#804\]",
                    r"\btbz\s+w8,\s*#0x1f,\s+|\btbz\s+w8,\s*#31,\s+",
                    r"\bstr\s+x21,\s*\[sp,\s*#0xf0\]|\bstr\s+x21,\s*\[sp,\s*#240\]",
                ],
            )


class TestBootImageGuards(unittest.TestCase):
    def _run_packer(self, kernel_bytes: bytes, kernel_args: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            dummy = d / "dummy.bin"
            dummy.write_bytes(b"X" * 16)
            kernel = d / "kernel.macho"
            kernel.write_bytes(kernel_bytes)
            cmd = [
                sys.executable,
                str(ROOT / "scripts/build_yudi_boot_image.py"),
                "--bootshim", str(dummy),
                "--uefi-fd", str(dummy),
                "--stock-dtb", str(dummy),
                "--kernel-macho", str(kernel),
                "--adt", str(dummy),
                "--root-policies", str(dummy),
                "--trustcache", str(dummy),
                "--mkbootimg", str(dummy),
                "--out-dir", str(d / "out"),
                "--kernel-args", kernel_args,
            ]
            return subprocess.run(cmd, capture_output=True, text=True)

    def test_rejects_overlong_kernel_args(self) -> None:
        args = "use_contiguous_hint=0 " + ("a" * 1020)
        res = self._run_packer(b"\x00" * 64, args)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("BOOT_LINE_LENGTH", res.stderr)

    def test_rejects_missing_ir3_noaliastex_with_metal(self) -> None:
        args = "use_contiguous_hint=0 gpu-metal=1 ci-mps=0"
        res = self._run_packer(b"\x00" * 64, args)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ir3-debug=noaliastex", res.stderr)

    def test_rejects_unpatched_msr_0xd51be228(self) -> None:
        args = "use_contiguous_hint=0 gpu-metal=1 ir3-debug=noaliastex ci-mps=0"
        res = self._run_packer(b"\x00\x00\x00\x00\x28\xe2\x1b\xd5\x00\x00\x00\x00", args)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("MSR 0xd51be228", res.stderr)

    def test_ci_mps_guard_allows_turnip_and_rejects_non_turnip(self) -> None:
        msr_kernel = b"\x00\x00\x00\x00\x28\xe2\x1b\xd5\x00\x00\x00\x00"
        # 1. gpu-metal=1 gpu-turnip=1 ci-mps=1 -> PASSES ci-mps guard (reaches downstream MSR check)
        res_ok = self._run_packer(msr_kernel, "use_contiguous_hint=0 gpu-metal=1 gpu-turnip=1 ir3-debug=noaliastex ci-mps=1")
        self.assertNotIn("ci-mps=0", res_ok.stderr)
        self.assertIn("MSR 0xd51be228", res_ok.stderr)

        # 2. gpu-metal=1 ci-mps=1 (gpu-turnip omitted) -> REJECTS with missing ci-mps=0
        res_omit = self._run_packer(msr_kernel, "use_contiguous_hint=0 gpu-metal=1 ir3-debug=noaliastex ci-mps=1")
        self.assertNotEqual(res_omit.returncode, 0)
        self.assertIn("missing ci-mps=0", res_omit.stderr)

        # 3. gpu-metal=1 gpu-turnip=0 ci-mps=1 -> REJECTS with missing ci-mps=0
        res_off = self._run_packer(msr_kernel, "use_contiguous_hint=0 gpu-metal=1 gpu-turnip=0 ir3-debug=noaliastex ci-mps=1")
        self.assertNotEqual(res_off.returncode, 0)
        self.assertIn("missing ci-mps=0", res_off.stderr)


class TestYudiPatchModules(unittest.TestCase):
    def test_patch_tables_valid_and_unique(self) -> None:
        from yudi_patches import apply_replacements
        from yudi_patches.adsp import ADSP_REPLS
        from yudi_patches.backlight import BL_REPLS
        from yudi_patches.buttons import BTN_REPLS
        from yudi_patches.camera import CAM_DARWIN_CPP_REPLS, CAM_HW_H_REPLS, CAM_VFE_C_REPLS
        from yudi_patches.cpufreq_thermal import CF_REPLS, TH_HREPLS, TH_REPLS
        from yudi_patches.keyboard import KBP_REPLS
        from yudi_patches.usb_dwc3 import DWC_REPLS

        for name, table in (
            ("keyboard", KBP_REPLS),
            ("backlight", BL_REPLS),
            ("buttons", BTN_REPLS),
            ("camera_hw_h", CAM_HW_H_REPLS),
            ("camera_vfe_c", CAM_VFE_C_REPLS),
            ("camera_darwin", CAM_DARWIN_CPP_REPLS),
            ("usb_dwc3", DWC_REPLS),
            ("cpufreq", CF_REPLS),
            ("thermal_h", TH_HREPLS),
            ("thermal", TH_REPLS),
            ("adsp", ADSP_REPLS),
        ):
            self.assertGreater(len(table), 0, f"{name} patch table empty")
            targets = [old for old, _ in table]
            self.assertEqual(len(targets), len(set(targets)), f"{name} has duplicate patch targets")

        # Regression guard: backlight-no-sleep shifts __TEXT.__cstring and broke boot in Stage-4.16b
        bl_joined = "\n".join(new for _, new in BL_REPLS)
        self.assertNotIn("backlight-no-sleep", bl_joined)
        self.assertEqual(apply_replacements("abc", [("b", "B")], "smoke"), "aBc")

    def test_stage5_kernel_safety_regressions(self) -> None:
        import re
        # 1. 4K yudi must never set kernel_stack_pages=2 (8 KiB stack overflow -> early boot hang)
        bwp = (ROOT / "package/BootWatchdogPolicy.c").read_text()
        self.assertNotIn("kernel_stack_pages=2", bwp)
        # 1b. disable-jobs and vmm-hide must fit inside BootWatchdogPolicy / hvg_sysctl fixed buffers
        m_dj = re.search(r"disable-jobs=([^\s\"]+)", bwp)
        m_vh = re.search(r"vmm-hide=([^\s\"]+)", bwp)
        self.assertIsNotNone(m_dj)
        self.assertIsNotNone(m_vh)
        self.assertLess(len(m_dj.group(1)), 500)
        self.assertLess(len(m_vh.group(1)), 1020)
        hvg_patch = (ROOT / "scripts/patch_unixnu_sm8475.py").read_text()
        self.assertIn("static char vmm_hide[1024]", hvg_patch)
        self.assertIn("patch_vmm_hide_1024_and_plus_space", hvg_patch)
        # 2. ath11k nw_sta.c must guard NULL link_info_changed/vif_cfg_changed AND clamp nw_wifi_bss_get IE copy
        ath = (ROOT / "scripts/build-yudi-ath11k.py").read_text()
        self.assertIn("yudi_link_info_changed", ath)
        self.assertIn("yudi_vif_cfg_changed", ath)
        self.assertIn("sizeof(o->ie)", ath)
        # 3. Panel ESD recovery must trigger touch FW reload and skip ESD while display is asleep
        esd = (ROOT / "package/YudiPanelEsd.cpp").read_text()
        touch = (ROOT / "package/YudiTouchProbe.cpp").read_text()
        self.assertIn("yudi_touch_request_reload", esd)
        self.assertIn("yudi_touch_check_alive", esd)
        self.assertIn("curBl == 0", esd)
        self.assertIn("yudi_touch_request_reload", touch)
        self.assertIn("yudi_touch_check_alive", touch)


if __name__ == "__main__":
    unittest.main()
