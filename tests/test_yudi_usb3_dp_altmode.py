"""Contract-first verification suite for SM8475 (yudi) USB 3.0 Dual-Orientation Host + DP Alt-Mode."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
PINNED_SHENG_SHA = "632d260efe314b07a481d260367b4d4984a2c4b2"
PINNED_QCOM_DWC3_SHA = "d4e96f322ed9cbf32845d08db6da24e09bb77ca8"

sys.path.insert(0, str(ROOT / "scripts"))


def _resolve_upstream_sheng() -> Path | None:
    env_val = os.environ.get("UNIXNU_SHENG_DIR", "").strip()
    if env_val:
        p = Path(env_val)
        return p if p.is_dir() else None
    for cand in (ROOT.parent / "UniXNU-sheng", ROOT.parent / "upstream" / "UniXNU-sheng"):
        if cand.is_dir():
            return cand
    return None


class TestYudiUsb3DpAltmode(unittest.TestCase):
    def _read_pinned_sheng_file(self, rel_path: str) -> str:
        sheng_dir = _resolve_upstream_sheng()
        if sheng_dir is None:
            self.skipTest("UniXNU-sheng checkout not present on runner")
        if (
            not (sheng_dir / ".git").exists()
            or subprocess.run(
                ["git", "-C", str(sheng_dir), "cat-file", "-e", f"{PINNED_SHENG_SHA}^{{commit}}"],
                capture_output=True,
            ).returncode
            != 0
        ):
            self.skipTest(f"UniXNU-sheng commit {PINNED_SHENG_SHA[:12]} not available in {sheng_dir}")
        return subprocess.check_output(
            ["git", "-C", str(sheng_dir), "show", f"{PINNED_SHENG_SHA}:{rel_path}"],
            text=True,
        )

    def _read_sheng_dwc3_source(self) -> str:
        sheng_dir = _resolve_upstream_sheng()
        if sheng_dir is None:
            self.skipTest("UniXNU-sheng checkout not present on runner")
        dwc_dir = sheng_dir / "drivers" / "QcomDwc3"
        dwc_cpp = dwc_dir / "QcomDwc3.cpp"
        if (
            (dwc_dir / ".git").exists()
            and subprocess.run(
                ["git", "-C", str(dwc_dir), "cat-file", "-e", f"{PINNED_QCOM_DWC3_SHA}^{{commit}}"],
                capture_output=True,
            ).returncode
            == 0
        ):
            return subprocess.check_output(
                ["git", "-C", str(dwc_dir), "show", f"{PINNED_QCOM_DWC3_SHA}:QcomDwc3.cpp"],
                text=True,
            )
        if dwc_cpp.is_file():
            return dwc_cpp.read_text(encoding="utf-8")
        self.skipTest(f"QcomDwc3 submodule not initialized under {sheng_dir}")
    def _compile_and_run_cpp(self, src: Path, tag: str, extra_inc: list[str] | None = None) -> str:
        fd, bin_path = tempfile.mkstemp(prefix=f"yudi_{tag}_", dir="/tmp")
        os.close(fd)
        try:
            cmd = [
                "clang++",
                "-std=c++17",
                "-O1",
                "-g",
                "-fsanitize=address,undefined",
                "-Wall",
                "-Wextra",
                "-Werror",
            ]
            for inc in (extra_inc or []):
                cmd += ["-I", inc]
            cmd += [str(src), "-o", bin_path]
            comp = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(
                comp.returncode,
                0,
                f"clang++ failed for {src.name}:\nSTDOUT:\n{comp.stdout}\nSTDERR:\n{comp.stderr}",
            )
            run = subprocess.run([bin_path], capture_output=True, text=True)
            self.assertEqual(
                run.returncode,
                0,
                f"{src.name} failed (rc={run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}",
            )
            return run.stdout
        finally:
            if os.path.exists(bin_path):
                os.unlink(bin_path)

    def test_host_cpp_usb3_dp_asan_ubsan(self) -> None:
        out = self._compile_and_run_cpp(ROOT / "tests/yudi_usb3_dp_host_test.cpp", "usb3_dp")
        self.assertIn("YUDI_USB3_DP_HOST_TEST_PASS", out)

    def test_host_cpp_dpu81_external_pipe_handover_asan_ubsan(self) -> None:
        fix_dir = ROOT / "tests/fixtures"
        self.assertTrue((fix_dir / "NativeDpuBackend.h").is_file(), "tests/fixtures/NativeDpuBackend.h missing")
        out = self._compile_and_run_cpp(
            ROOT / "tests/yudi_dpu81_backend_host_test.cpp",
            "dpu81_ext",
            extra_inc=[str(fix_dir), str(ROOT / "package/display")],
        )
        self.assertIn("YUDI_DPU81_CONTRACT_HOST_TEST_PASS", out)
        self.assertIn("ext-pipe-handover", out)

    def test_invariant_1_16k_page_size_mmio_alignment(self) -> None:
        dp_cpp = (ROOT / "package/ShengDp.cpp").read_text()
        self.assertIn("static_cast<uint64_t>(PAGE_SIZE) - 1ull", dp_cpp)
        self.assertIn("IODeviceMemory::withRange(pa - off, span)", dp_cpp)
        self.assertIn("getVirtualAddress() + off", dp_cpp)

        dwc_py = (ROOT / "scripts/yudi_patches/usb_dwc3.py").read_text()
        self.assertIn("static_cast<uint64_t>(PAGE_SIZE) - 1ull", dwc_py)
        self.assertIn("IODeviceMemory::withRange(pa - off, span)", dwc_py)
        self.assertNotIn("kQscratch & ~0xfffull", dwc_py.split("DWC_REPLS", 1)[1].split("mapRegion(gScratch, kQscratch, 0x1000)")[-1])

    def test_invariant_2_no_f4000000_carveout_and_slots_4_to_6(self) -> None:
        ext_cpp = (ROOT / "package/ShengExternalDisplay.cpp").read_text()
        self.assertNotIn("0xF4000000", ext_cpp)
        self.assertNotIn("0xf4000000", ext_cpp)
        self.assertNotIn("kExtPlainBase", ext_cpp)
        self.assertNotIn("takePlainBuffers", ext_cpp)
        self.assertNotIn("ExternalFrames.h", ext_cpp)
        self.assertIn("constexpr unsigned kFirstSlot       = 4;", ext_cpp)
        self.assertIn("constexpr unsigned kSlots           = 3;", ext_cpp)
        self.assertIn("yudi_turnip_surface_ready", ext_cpp)
        self.assertNotIn("liuqin_gpu_surface_ready", ext_cpp)
        self.assertNotIn("gExtByGpu", ext_cpp)
        self.assertNotIn("sheng_display_standby_wait_awake", ext_cpp)
        self.assertIn("yudi_panel_ensure_mdss_clocks", ext_cpp)
        self.assertIn("volatile uint32_t native_external_display_active = 0;", ext_cpp)

    def test_invariant_3_4_5_smmu_se5_and_tcs4(self) -> None:
        cdc_cpp = (ROOT / "package/YudiUsbCdc.cpp").read_text()
        for sym in (
            "yudi_usb_cdc_start_async",
            "yudi_usb_cdc_pause",
            "yudi_usb_cdc_resume",
            "yudi_usb_cdc_smmu_slot_bank",
            "qcom_dwc3_format_diag",
            "sheng_dp_format_report",
            "sheng_dp_control",
        ):
            self.assertIn(sym, cdc_cpp)
        # P1-3: YudiUsbCdc pause/resume generation counter
        self.assertIn("gPauseAckGen", cdc_cpp)
        # C-linkage forward prototypes for all 5 YudiUsbCdc APIs must sit inside top-of-file extern "C" { ... }
        idx_extc = cdc_cpp.index('extern "C" {')
        idx_extc_end = cdc_cpp.index("\n}\n", idx_extc)
        idx_ns = cdc_cpp.index("namespace YudiCdc")
        idx_worker = cdc_cpp.index("cdcWorkerThread")
        idx_run_def = cdc_cpp.index('extern "C" void yudi_usb_cdc_run(void)')
        self.assertLess(idx_extc, idx_extc_end)
        self.assertLess(idx_extc_end, idx_ns)
        self.assertLess(idx_ns, idx_worker)
        self.assertLess(idx_worker, idx_run_def)
        for proto in (
            "bool yudi_usb_cdc_smmu_slot_bank(unsigned *slot, unsigned *bank);",
            "int yudi_usb_cdc_pause(void);",
            "int yudi_usb_cdc_resume(void);",
            "void yudi_usb_cdc_start_async(void);",
            "void yudi_usb_cdc_run(void);",
        ):
            idx_proto = cdc_cpp.index(proto)
            self.assertLess(idx_extc, idx_proto, f"{proto} must follow extern \"C\" {{")
            self.assertLess(idx_proto, idx_extc_end, f"{proto} must precede closing }} of extern \"C\" block")

        # No unused preGuctl1 in usb_dwc3.py (-Werror,-Wunused-variable)
        dwc_py = (ROOT / "scripts/yudi_patches/usb_dwc3.py").read_text()
        self.assertNotIn("preGuctl1", dwc_py)

        dp_cpp = (ROOT / "package/ShengDp.cpp").read_text()
        self.assertNotIn("0x994000", dp_cpp)
        self.assertIn("qcom_i2c5_xfer", dp_cpp)
        self.assertIn("yudi_panel_ensure_mdss_clocks", dp_cpp)
        self.assertIn("yudi_dpu81_acquire_external_pipes", dp_cpp)

    def test_upstream_sheng_qcom_dwc3_patch(self) -> None:
        from yudi_patches import apply_replacements
        from yudi_patches.usb_dwc3 import DWC_REPLS

        dwc_src = self._read_sheng_dwc3_source()
        patched = apply_replacements(dwc_src, DWC_REPLS, "QcomDwc3.cpp")
        self.assertIn("kOwnedTcs = 4;", patched)
        self.assertNotIn("kOwnedTcs = 2;", patched)
        self.assertNotIn("0x994000", patched)
        self.assertIn("yudi_se5_i2c_xfer", patched)
        self.assertIn("qcom_i2c5_xfer", patched)
        self.assertIn("qcom_dwc3_smmu_host_activate_locked", patched)
        self.assertIn("yudi_usb_cdc_smmu_slot_bank", patched)
        self.assertIn("0x1f300u", patched)
        self.assertIn("qcom_dwc3_bring_up_beside", patched)
        self.assertIn("qcom_dwc3_publish_beside", patched)
        self.assertIn("qcom_qmp_set_dp_mode", patched)
        self.assertIn("qcom_usb_fast_pairs", patched)
        self.assertIn("kYudiQmpUsb3Init", patched)
        self.assertNotIn("preGuctl1", patched)
        # P1-1: qcom_dp_phy_power must re-vote mmcx.lvl on every hotplug (no static bool voted)
        dp_pwr_body = patched.split('qcom_dp_phy_power(void)', 1)[1].split('static void qmpSet', 1)[0]
        self.assertNotIn("static bool voted", dp_pwr_body)

    def test_invariant_6_clamshell_vblank_esd_cpufreq(self) -> None:
        esd_cpp = (ROOT / "package/YudiPanelEsd.cpp").read_text()
        self.assertIn("yudi_panel_ensure_mdss_clocks", esd_cpp)
        self.assertIn("externalDpActive()", esd_cpp)
        self.assertIn("sheng_dp_dpu_is_active", esd_cpp)
        self.assertIn("sheng_dp_is_active", esd_cpp)
        self.assertIn("dispCcLock", esd_cpp)
        self.assertIn("__atomic_exchange_n(&gPanel.started, 1u, __ATOMIC_ACQ_REL)", esd_cpp)

        vb_cpp = (ROOT / "package/YudiDpuVblank.cpp").read_text()
        self.assertIn("kMdpIrqIntf0Vsync    = (1u << 25)", vb_cpp)
        self.assertIn("kMdpIrqIntf0Underrun = (1u << 24)", vb_cpp)
        self.assertIn("kExtUnderrunMax      = 64u", vb_cpp)
        vb_code = "\n".join(line.split("//", 1)[0] for line in vb_cpp.splitlines())
        self.assertIn("IOSimpleLockLockDisableInterrupt(", vb_code)
        self.assertIn("IOSimpleLockUnlockEnableInterrupt(", vb_code)
        self.assertEqual(vb_code.count("IOSimpleLockLockDisableInterrupt(gVb.intrLock)"), 4)
        self.assertEqual(vb_code.count("IOSimpleLockUnlockEnableInterrupt(gVb.intrLock, ist)"), 4)
        self.assertNotIn("IOSimpleLockLockDisableInterrupts", vb_cpp)
        self.assertNotIn("IOSimpleLockUnlockEnableInterrupts", vb_cpp)
        for sym in (
            "sheng_ext_vblank_register",
            "sheng_ext_vblank_enable",
            "sheng_ext_vblank_count",
            "sheng_ext_underrun_count",
        ):
            self.assertIn(sym, vb_cpp)

    def test_upstream_sheng_cpufreq_patch(self) -> None:
        from yudi_patches import apply_replacements
        from yudi_patches.cpufreq_thermal import CF_REPLS

        cf_src = self._read_pinned_sheng_file("package/CpuFreqProbe.cpp")
        cf_patched = apply_replacements(cf_src, CF_REPLS, "CpuFreqProbe.cpp")
        self.assertIn("sheng_dp_is_active", cf_patched)
        self.assertIn("sheng_ext_display_stats", cf_patched)
        self.assertIn("extDispOn", cf_patched)

    def test_invariant_7_battery_glink_and_boot_args_budget(self) -> None:
        # Boot-args budget <= 990 bytes with yudi-cdc=1 yudi-cdc-smmu=1 intact
        for rel, var_name in (
            ("scripts/deploy_yudi_kernel.py", "DEFAULT_KERNEL_ARGS"),
            ("installer/backend/yudi_assemble.py", "V110_KERNEL_ARGS"),
        ):
            p = ROOT / rel
            if not p.is_file():
                continue
            txt = p.read_text()
            m = re.search(rf"{var_name}\s*=\s*\((.*?)\)", txt, re.S) or re.search(
                rf'{var_name}\s*=\s*"([^"]+)"', txt
            )
            self.assertIsNotNone(m, f"{var_name} not found in {rel}")
            val = "".join(re.findall(r'"([^"]*)"', m.group(0)))
            self.assertLessEqual(len(val), 990, f"{rel} {var_name} exceeds 990 bytes: {len(val)}")
            self.assertIn("yudi-cdc=1", val)
            self.assertIn("yudi-cdc-smmu=1", val)

        bwp = (ROOT / "package/BootWatchdogPolicy.c").read_text()
        self.assertIn("usb=1 dp=3", bwp)

    def test_upstream_sheng_battery_patch(self) -> None:
        from yudi_patches import apply_replacements
        from yudi_patches.battery_fastcharge import SHENG_BATTERY_YUDI_REPLS

        batt_src = self._read_pinned_sheng_file("package/ShengBattery.cpp")
        batt_patched = apply_replacements(batt_src, SHENG_BATTERY_YUDI_REPLS, "ShengBattery.cpp")
        self.assertIn("32780u", batt_patched)
        self.assertIn("auth.host_ready = -16;", batt_patched)
        self.assertIn("sheng_dp_altmode_start", batt_patched)
        self.assertIn("sheng_dp_altmode_receive", batt_patched)
        self.assertIn("sheng_dp_altmode_is_acked", batt_patched)
        self.assertIn("sheng_dp_altmode_reset_link", batt_patched)
        self.assertIn("sheng_battery_pan_reenable", batt_patched)
        # P0-4: gYudiPanReenableReq & panRetries must be in outer drain(), AFTER if (!up && before)
        idx_down = batt_patched.index("if (!up && before)")
        idx_pan_re = batt_patched.index("gYudiPanReenableReq, 0u")
        idx_pan_retry = batt_patched.index("panRetries < 8u")
        self.assertGreater(idx_pan_re, idx_down, "gYudiPanReenableReq must be outside if (up && !before)")
        self.assertGreater(idx_pan_retry, idx_down, "panRetries must be outside if (up && !before)")

    def test_build_and_stage_wiring(self) -> None:
        disp_sup = (ROOT / "scripts/yudi_patches/display_support.py").read_text()
        self.assertNotIn("native_external_display_active = 0", disp_sup)

        bld = (ROOT / "scripts/build-yudi-legacy-display-27.py").read_text()
        for tok in (
            "ShengDp.cpp",
            "ShengExternalDisplay.cpp",
            "__ZTV20ShengExternalDisplay",
            "__GLOBAL__sub_I_ShengExternalDisplay.cpp",
            "sheng_ext_display_register",
            "sheng_ext_display_probe",
            "sheng_dp_probe",
            "yudi_panel_esd_start",
            "sheng_dp_sleep_quiesce",
            "sheng_dp_sleep_wake",
            "yudi_usb_cdc_start_async",
            "qcom_dwc3_bring_up_beside",
            "qcom_dwc3_publish_beside",
            "isochronousFilterInterrupt",
            "isochronousInterrupt",
            "ioInterrupt",
            "ringDoorbell",
            "class IOFilterInterruptEventSource;",
            "class IOInterruptEventSource;",
        ):
            self.assertIn(tok, bld, f"build-yudi-legacy-display-27.py missing {tok}")

        stg = (ROOT / "scripts/stage_yudi_device.py").read_text()
        for fname in ("PortRole.h", "ShengDpCore.h", "ShengDp.h", "ShengDp.cpp", "ShengExternalDisplay.cpp"):
            self.assertIn(f'"{fname}"', stg, f"stage_yudi_device.py missing {fname}")

        # Verify if (yudiCdc) beside-mode XDCI kext load ordering & non-CDC AppleUSBXDCI patch in build script
        self.assertEqual(bld.count('[YUDI-USB] beside AppleUSBXDCI load='), 1)
        self.assertEqual(bld.count('[YUDI-USB] AppleUSBXDCI load='), 1)
        yudi_cdc_block = bld.split("if (yudiCdc) {", 1)[1].split("thread_terminate(current_thread());", 1)[0]
        ordered_tokens = (
            "yudi_usb_cdc_start_async();",
            'OSKextLoadKextWithIdentifier("com.apple.driver.AppleUSBXDCI")',
            "native_usb_stats[21]",
            "kOSReturnSuccess",
            "kOSKextReturnStartStopError",
            "native_usb_stats[0] = (uint32_t)-9;",
            "} else {",
            'OSKextLoadKextWithIdentifier("com.apple.driver.usb.AppleUSBXHCI")',
            "OSMetaClass::preModLoad",
            "native_usb_stats[0] = (uint32_t)-10;",
            "qcom_dwc3_static_init();",
            "OSMetaClass::postModLoad",
            "native_usb_stats[0] = (uint32_t)-11;",
            "qcom_dwc3_publish_beside",
        )
        prev = -1
        for tok in ordered_tokens:
            pos = yudi_cdc_block.find(tok, prev + 1)
            self.assertGreater(pos, prev, f"Missing or out-of-order token in if (yudiCdc): {tok}")
            prev = pos

    def test_upstream_sheng_usb_probe_patch(self) -> None:
        usb_probe_txt = self._read_pinned_sheng_file("package/UsbProbe.cpp")
        bld = (ROOT / "scripts/build-yudi-legacy-display-27.py").read_text()
        start = bld.index("usb_probe_decl_old = ")
        end = bld.index("usb_probe_src.write_text(usb_probe_txt)")
        block = bld[start:end]

        def require(cond: bool, msg: str) -> None:
            self.assertTrue(cond, msg)

        ns: dict[str, object] = {"usb_probe_txt": usb_probe_txt, "require": require}
        exec(block, ns)
        patched = str(ns["usb_probe_txt"])
        self.assertEqual(patched.count('[YUDI-USB] beside AppleUSBXDCI load='), 1)
        self.assertEqual(patched.count('[YUDI-USB] AppleUSBXDCI load='), 1)
        yudi_cdc_block = patched.split("if (yudiCdc) {", 1)[1].split("thread_terminate(current_thread());", 1)[0]
        ordered_tokens = (
            "yudi_usb_cdc_start_async();",
            'OSKextLoadKextWithIdentifier("com.apple.driver.AppleUSBXDCI")',
            "native_usb_stats[21]",
            "kOSReturnSuccess",
            "kOSKextReturnStartStopError",
            "native_usb_stats[0] = (uint32_t)-9;",
            "} else {",
            'OSKextLoadKextWithIdentifier("com.apple.driver.usb.AppleUSBXHCI")',
            "OSMetaClass::preModLoad",
            "native_usb_stats[0] = (uint32_t)-10;",
            "qcom_dwc3_static_init();",
            "OSMetaClass::postModLoad",
            "native_usb_stats[0] = (uint32_t)-11;",
            "qcom_dwc3_publish_beside",
        )
        prev = -1
        for tok in ordered_tokens:
            pos = yudi_cdc_block.find(tok, prev + 1)
            self.assertGreater(pos, prev, f"Missing or out-of-order token in expanded UsbProbe.cpp if (yudiCdc): {tok}")
            prev = pos

    def test_upstream_sheng_resolver_and_no_hardcoded_user_path(self) -> None:
        self_src = Path(__file__).read_text(encoding="utf-8")
        self.assertNotIn("/" + "Users/", self_src)
        with mock.patch.dict(os.environ, {"UNIXNU_SHENG_DIR": "/tmp/nonexistent-sheng-resolver-test"}):
            self.assertIsNone(_resolve_upstream_sheng())
            with self.assertRaises(unittest.SkipTest):
                self._read_sheng_dwc3_source()
            with self.assertRaises(unittest.SkipTest):
                self._read_pinned_sheng_file("package/CpuFreqProbe.cpp")
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"UNIXNU_SHENG_DIR": td}):
                self.assertEqual(_resolve_upstream_sheng(), Path(td))

    def test_yudi_dpu_vblank_kernel_headers_syntax_check(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS Kernel.framework headers only available on darwin")
        sdk_res = subprocess.run(["xcrun", "--show-sdk-path"], capture_output=True, text=True)
        if sdk_res.returncode != 0:
            self.skipTest(f"xcrun --show-sdk-path unavailable: {sdk_res.stderr.strip()}")
        kf_headers = Path(sdk_res.stdout.strip()) / "System/Library/Frameworks/Kernel.framework/Headers"
        if not (kf_headers / "IOKit/IOLocks.h").is_file():
            self.skipTest(f"Kernel.framework IOLocks.h not found at {kf_headers}")
        res_dir = subprocess.check_output(["clang++", "-print-resource-dir"], text=True).strip()
        res_inc = Path(res_dir) / "include"
        vb_path = ROOT / "package/YudiDpuVblank.cpp"
        base_cmd = [
            "clang++",
            "-fsyntax-only",
            "-std=gnu++17",
            "-target",
            "arm64-apple-macos15.0",
            "-mkernel",
            "-nostdinc",
            "-nostdinc++",
            f"-I{kf_headers}",
            f"-I{res_inc}",
            f"-I{ROOT / 'package'}",
            "-mgeneral-regs-only",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wno-unused-parameter",
            "-Wno-unused-function",
        ]
        ok = subprocess.run(base_cmd + [str(vb_path)], capture_output=True, text=True)
        self.assertEqual(
            ok.returncode,
            0,
            f"YudiDpuVblank.cpp kernel-header syntax check failed:\nSTDOUT:\n{ok.stdout}\nSTDERR:\n{ok.stderr}",
        )
        # Negative mutation: plural typo at an executable call site must be rejected by Kernel.framework headers
        orig_src = vb_path.read_text(encoding="utf-8")
        mutated = orig_src.replace(
            "gVb.intrLock ? IOSimpleLockLockDisableInterrupt(",
            "gVb.intrLock ? IOSimpleLockLockDisableInterrupts(",
            1,
        )
        self.assertNotEqual(mutated, orig_src, "Expected executable lock call site to mutate")
        bad = subprocess.run(
            base_cmd + ["-x", "c++", "-"],
            input=mutated,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad.returncode, 0, "Expected plural IOSimpleLockLockDisableInterrupts to fail syntax check")
        self.assertIn("IOSimpleLockLockDisableInterrupts", bad.stderr)

    def test_final_xnu_link_weak_imports_and_ubwc_hbb_coalescing(self) -> None:
        import ast
        import platform

        # 1. C-Linkage Source Contract (portable across gDpu81 and main's gState)
        dpu_path = ROOT / "package/YudiDpu81Backend.cpp"
        dpu_src = dpu_path.read_text(encoding="utf-8")
        idx_fn = dpu_src.index("uint32_t native_dpu_ubwc_hbb(void)")
        idx_extc = dpu_src.rindex('extern "C" {', 0, idx_fn)
        idx_extc_end = dpu_src.index('\n} // extern "C"', idx_extc) if '\n} // extern "C"' in dpu_src[idx_extc:] else dpu_src.rindex("\n}")
        self.assertLess(idx_extc, idx_fn, 'native_dpu_ubwc_hbb must follow extern "C" {')
        self.assertLess(idx_fn, idx_extc_end, 'native_dpu_ubwc_hbb must sit inside extern "C" { ... }')
        self.assertNotIn("\nnamespace {", dpu_src[idx_extc:idx_fn])
        self.assertNotIn('\n} // extern "C"', dpu_src[idx_extc:idx_fn])
        fn_body = dpu_src[idx_fn:dpu_src.index("\n}", idx_fn)]
        self.assertIn("kUbwcDefaultHbb", fn_body)
        self.assertIn("13u", fn_body)
        self.assertIn("20u", fn_body)

        # Extract YudiDiagStubs.c payload directly from stage_yudi_device.DIAG_STUBS_PY via AST
        stg_ast = ast.parse((ROOT / "scripts/stage_yudi_device.py").read_text(encoding="utf-8"))
        diag_stubs_py = None
        for node in stg_ast.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "DIAG_STUBS_PY":
                        diag_stubs_py = ast.literal_eval(node.value)
        self.assertIsNotNone(diag_stubs_py, "DIAG_STUBS_PY not found in stage_yudi_device.py")
        stubs_ast = ast.parse(diag_stubs_py)
        stubs_c = None
        for node in ast.walk(stubs_ast):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "write_text"
                and node.args
            ):
                stubs_c = ast.literal_eval(node.args[0])
                break
        self.assertIsNotNone(stubs_c, "YudiDiagStubs.c write_text payload not found in DIAG_STUBS_PY")
        self.assertIn('__attribute__((weak, visibility("hidden"))) void boot_log_step(const char *stage)', stubs_c)
        self.assertIn('__attribute__((weak, visibility("hidden"))) uint32_t native_dpu_ubwc_hbb(void)', stubs_c)

        with tempfile.TemporaryDirectory(prefix="yudi_xnu_link_", dir="/tmp") as td:
            tmp = Path(td)
            stubs_src = tmp / "YudiDiagStubs.c"
            stubs_src.write_text(stubs_c, encoding="utf-8")

            # 2. DIAG_STUBS_PY compile & weak-symbol verification (unmodified arm64 source on Darwin/arm64)
            if sys.platform == "darwin" or platform.machine() in ("arm64", "aarch64"):
                stubs_arm64_obj = tmp / "YudiDiagStubs_arm64.o"
                stubs_arm64_arc = tmp / "libYudiDiagStubs_arm64.a"
                arm64_cc = [
                    "clang",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-c",
                    str(stubs_src),
                    "-o",
                    str(stubs_arm64_obj),
                ]
                if sys.platform == "darwin":
                    arm64_cc[1:1] = ["-target", "arm64-apple-macos15.0"]
                comp_stubs = subprocess.run(arm64_cc, capture_output=True, text=True)
                self.assertEqual(comp_stubs.returncode, 0, f"YudiDiagStubs.c compile failed:\n{comp_stubs.stderr}")
                subprocess.run(["ar", "rcs", str(stubs_arm64_arc), str(stubs_arm64_obj)], check=True)
                if sys.platform == "darwin":
                    nm_m = subprocess.check_output(["nm", "-m", str(stubs_arm64_arc)], text=True)
                    self.assertRegex(nm_m, r"weak private external.*_boot_log_step")
                    self.assertRegex(nm_m, r"weak private external.*_native_dpu_ubwc_hbb")

            # 3. Darwin Kernel.framework -mkernel -c strong export audit
            if sys.platform == "darwin":
                sdk_res = subprocess.run(["xcrun", "--show-sdk-path"], capture_output=True, text=True)
                kf_headers = Path(sdk_res.stdout.strip()) / "System/Library/Frameworks/Kernel.framework/Headers"
                if sdk_res.returncode == 0 and (kf_headers / "IOKit/IOLocks.h").is_file():
                    res_inc = Path(subprocess.check_output(["clang++", "-print-resource-dir"], text=True).strip()) / "include"
                    dpu_kobj = tmp / "YudiDpu81Backend_kern.o"
                    iolib_h = kf_headers / "IOKit/IOLib.h"
                    extra_compat: list[str] = []
                    if iolib_h.is_file() and "IOMallocData" not in iolib_h.read_text(encoding="utf-8", errors="ignore"):
                        compat_h = tmp / "xnu12377_iokit_compat.h"
                        compat_h.write_text(
                            "#pragma once\n"
                            "#include <IOKit/IOLib.h>\n"
                            "#ifndef IOMallocData\n"
                            'extern "C" void *IOMallocData(vm_size_t size);\n'
                            "#endif\n"
                            "#ifndef IOFreeData\n"
                            'extern "C" void IOFreeData(void *address, vm_size_t size);\n'
                            "#endif\n",
                            encoding="utf-8",
                        )
                        extra_compat = ["-include", str(compat_h)]
                    kcmd = [
                        "clang++",
                        "-std=gnu++17",
                        "-target",
                        "arm64-apple-macos15.0",
                        "-mkernel",
                        "-DXNU_TARGET_OS_OSX=1",
                        "-nostdinc",
                        "-nostdinc++",
                        f"-I{kf_headers}",
                        f"-I{res_inc}",
                        f"-I{ROOT / 'tests/fixtures'}",
                        f"-I{ROOT / 'package'}",
                        f"-I{ROOT / 'package/display'}",
                        *extra_compat,
                        "-mgeneral-regs-only",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-Wno-unused-parameter",
                        "-Wno-unused-function",
                        "-c",
                        str(dpu_path),
                        "-o",
                        str(dpu_kobj),
                    ]
                    kc = subprocess.run(kcmd, capture_output=True, text=True)
                    self.assertEqual(kc.returncode, 0, f"YudiDpu81Backend.cpp -mkernel compile failed:\n{kc.stderr}")
                    nm_g = subprocess.check_output(["nm", "-g", str(dpu_kobj)], text=True)
                    self.assertRegex(nm_g, r"(?m)\bT _native_dpu_ubwc_hbb$")
                    nm_m_k = subprocess.check_output(["nm", "-m", str(dpu_kobj)], text=True)
                    self.assertRegex(nm_m_k, r"external _native_dpu_ubwc_hbb")
                    self.assertNotRegex(nm_m_k, r"weak.*_native_dpu_ubwc_hbb")

            # 4. Host ASan+UBSan ld64 link coalescing + negative unresolved-symbol counterexample
            host_stubs_c = stubs_c
            if platform.machine() not in ("arm64", "aarch64"):
                host_stubs_c = host_stubs_c.replace('__asm__ volatile("dsb sy" ::: "memory");', "__atomic_thread_fence(__ATOMIC_SEQ_CST);")
            host_stubs_src = tmp / "YudiDiagStubs_host.c"
            host_stubs_obj = tmp / "YudiDiagStubs_host.o"
            host_stubs_arc = tmp / "libYudiDiagStubs.a"
            host_stubs_src.write_text(host_stubs_c, encoding="utf-8")
            subprocess.run(
                ["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-c", str(host_stubs_src), "-o", str(host_stubs_obj)],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(["ar", "rcs", str(host_stubs_arc), str(host_stubs_obj)], check=True)

            dpu_host_obj = tmp / "YudiDpu81Backend_host.o"
            late_arc = tmp / "libLate.a"
            comp_dpu = subprocess.run(
                [
                    "clang++",
                    "-DYUDI_DPU81_HOST_TEST=1",
                    "-std=gnu++17",
                    f"-I{ROOT / 'tests/fixtures'}",
                    f"-I{ROOT / 'package'}",
                    f"-I{ROOT / 'package/display'}",
                    "-fsanitize=address,undefined",
                    "-c",
                    str(dpu_path),
                    "-o",
                    str(dpu_host_obj),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(comp_dpu.returncode, 0, f"YudiDpu81Backend host compile failed:\n{comp_dpu.stderr}")
            subprocess.run(["ar", "rcs", str(late_arc), str(dpu_host_obj)], check=True)

            caller_stubs_only = tmp / "caller_stubs.cpp"
            caller_stubs_only.write_text(
                '#include <assert.h>\n'
                '#include <stdint.h>\n'
                'extern "C" {\n'
                'void boot_log_step(const char *) __attribute__((weak_import));\n'
                'uint32_t native_dpu_ubwc_hbb(void) __attribute__((weak_import));\n'
                '}\n'
                'int main() {\n'
                '    boot_log_step("dp");\n'
                '    assert(native_dpu_ubwc_hbb() == 16u);\n'
                '    return 0;\n'
                '}\n',
                encoding="utf-8",
            )
            caller_coalesce = tmp / "caller_coalesce.cpp"
            caller_coalesce.write_text(
                '#include <assert.h>\n'
                '#include <stdint.h>\n'
                'extern "C" {\n'
                'void boot_log_step(const char *) __attribute__((weak_import));\n'
                'uint32_t native_dpu_ubwc_hbb(void) __attribute__((weak_import));\n'
                'const void *yudi_dpu81_backend_ops(void);\n'
                '__attribute__((weak)) bool sheng_display_standby_mmio_ready(void) { return true; }\n'
                '__attribute__((weak)) bool sheng_display_standby_clocks_gated(void) { return false; }\n'
                '__attribute__((weak)) bool sheng_display_standby_mmio_enter(void) { return true; }\n'
                '__attribute__((weak)) bool sheng_display_standby_clocks_enter(void) { return true; }\n'
                '__attribute__((weak)) void sheng_display_standby_mmio_exit(void) {}\n'
                '}\n'
                'int main() {\n'
                '    assert(yudi_dpu81_backend_ops() != nullptr);\n'
                '    boot_log_step("dp");\n'
                '    assert(native_dpu_ubwc_hbb() == 16u);\n'
                '    return 0;\n'
                '}\n',
                encoding="utf-8",
            )
            strong_17_src = tmp / "strong_17.cpp"
            strong_17_obj = tmp / "strong_17.o"
            strong_17_arc = tmp / "libStrong17.a"
            strong_17_src.write_text(
                '#include <stdint.h>\n'
                'extern "C" {\n'
                'uint32_t native_dpu_ubwc_hbb(void) { return 17u; }\n'
                'const void *yudi_dpu81_backend_ops(void) { static const int kTag = 1; return &kTag; }\n'
                '}\n',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang++", "-std=gnu++17", "-fsanitize=address,undefined", "-c", str(strong_17_src), "-o", str(strong_17_obj)],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(["ar", "rcs", str(strong_17_arc), str(strong_17_obj)], check=True)
            caller_strong_17 = tmp / "caller_strong_17.cpp"
            caller_strong_17.write_text(
                '#include <assert.h>\n'
                '#include <stdint.h>\n'
                'extern "C" {\n'
                'void boot_log_step(const char *) __attribute__((weak_import));\n'
                'uint32_t native_dpu_ubwc_hbb(void) __attribute__((weak_import));\n'
                'const void *yudi_dpu81_backend_ops(void);\n'
                '}\n'
                'int main() {\n'
                '    assert(yudi_dpu81_backend_ops() != nullptr);\n'
                '    boot_log_step("dp");\n'
                '    assert(native_dpu_ubwc_hbb() == 17u);\n'
                '    return 0;\n'
                '}\n',
                encoding="utf-8",
            )

            force_flag = f"-Wl,-force_load,{host_stubs_arc}" if sys.platform == "darwin" else f"-Wl,--whole-archive,{host_stubs_arc},--no-whole-archive"

            # 4a. Negative link test: without libYudiDiagStubs.a / libLate.a
            neg_bin = tmp / "neg_bin"
            neg = subprocess.run(
                ["clang++", "-std=gnu++17", "-fsanitize=address,undefined", str(caller_stubs_only), "-o", str(neg_bin)],
                capture_output=True,
                text=True,
            )
            if sys.platform == "darwin":
                self.assertNotEqual(neg.returncode, 0, "Expected unresolved weak_import symbols to fail ld64 link")
                self.assertIn("boot_log_step", neg.stderr)
                self.assertIn("native_dpu_ubwc_hbb", neg.stderr)
            else:
                # On ELF (Linux), __attribute__((weak_import)) lowers to STB_WEAK undefined (resolves to 0x0).
                if neg.returncode == 0:
                    neg_run = subprocess.run([str(neg_bin)], capture_output=True, text=True)
                    self.assertNotEqual(neg_run.returncode, 0, "Expected unresolved ELF STB_WEAK call to crash/fail")
                else:
                    self.assertIn("boot_log_step", neg.stderr)
                    self.assertIn("native_dpu_ubwc_hbb", neg.stderr)
                caller_strong_imp = tmp / "caller_strong_imp.cpp"
                caller_strong_imp.write_text(
                    caller_stubs_only.read_text(encoding="utf-8").replace("__attribute__((weak_import))", ""),
                    encoding="utf-8",
                )
                neg_strong_bin = tmp / "neg_strong_bin"
                neg_strong = subprocess.run(
                    ["clang++", "-std=gnu++17", "-fsanitize=address,undefined", str(caller_strong_imp), "-o", str(neg_strong_bin)],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(neg_strong.returncode, 0, "Expected unresolved strong symbols to fail ELF link")
                self.assertIn("boot_log_step", neg_strong.stderr)
                self.assertIn("native_dpu_ubwc_hbb", neg_strong.stderr)
                ok_strong_bin = tmp / "ok_strong_bin"
                ok_strong = subprocess.run(
                    ["clang++", "-std=gnu++17", "-fsanitize=address,undefined", str(caller_strong_imp), force_flag, "-o", str(ok_strong_bin)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(ok_strong.returncode, 0, f"Strong-import ELF link with stubs failed:\n{ok_strong.stderr}")

            # 4b. Standalone stub link: caller + -Wl,-force_load,libYudiDiagStubs.a
            stub_bin = tmp / "stub_bin"
            st_link = subprocess.run(
                ["clang++", "-std=gnu++17", "-fsanitize=address,undefined", str(caller_stubs_only), force_flag, "-o", str(stub_bin)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(st_link.returncode, 0, f"Standalone stub link failed:\n{st_link.stderr}")
            st_run = subprocess.run([str(stub_bin)], capture_output=True, text=True)
            self.assertEqual(st_run.returncode, 0, f"Standalone stub run failed:\n{st_run.stderr}")

            # 4c. Coalesced link in BOTH archive orders (YudiDpu81Backend + strong-17 override proof)
            for tag, caller_src, link_args in (
                ("late_first", caller_coalesce, [str(late_arc), force_flag]),
                ("stubs_first", caller_coalesce, [force_flag, str(late_arc)]),
                ("strong17_first", caller_strong_17, [str(strong_17_arc), force_flag]),
                ("stubs_before_strong17", caller_strong_17, [force_flag, str(strong_17_arc)]),
            ):
                cbin = tmp / f"coalesce_{tag}"
                cl = subprocess.run(
                    ["clang++", "-std=gnu++17", "-fsanitize=address,undefined", str(caller_src), *link_args, "-o", str(cbin)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(cl.returncode, 0, f"Coalesced link ({tag}) failed:\n{cl.stderr}")
                cr = subprocess.run([str(cbin)], capture_output=True, text=True)
                self.assertEqual(cr.returncode, 0, f"Coalesced run ({tag}) failed:\n{cr.stderr}")


if __name__ == "__main__":
    unittest.main()
