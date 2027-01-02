#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Contract-first tests for SM8475 AppleVendor HID sensors (#541) & real panel refresh rate (fd97bfcd)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from yudi_patches import apply_replacements  # noqa: E402
from yudi_patches.battery_fastcharge import SHENG_BATTERY_YUDI_REPLS  # noqa: E402
from yudi_patches.cpufreq_thermal import TH_REPLS  # noqa: E402


class TestYudiHidSensorsAndPanelRefresh(unittest.TestCase):
    def test_host_asan_ubsan_hid_sensors_and_panel_refresh(self) -> None:
        cxx = shutil.which("clang++")
        if not cxx:
            self.skipTest("clang++ not available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "yudi_hid_sensors_host_test"
            subprocess.run(
                [
                    cxx,
                    "-std=c++17",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "tests"),
                    str(REPO / "tests/yudi_hid_sensors_host_test.cpp"),
                    "-o", str(exe),
                ],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PASS: yudi_hid_sensors_host_test", out)

    def test_hid_event_service_abi_json_and_build_wiring(self) -> None:
        abi_path = REPO / "scripts/hid-event-service-26C5035r.json"
        self.assertTrue(abi_path.is_file(), "missing scripts/hid-event-service-26C5035r.json")
        abi = json.loads(abi_path.read_text(encoding="utf-8"))
        self.assertEqual(abi["kernelcache_sha256"], "d1003b5143ffd88439b4d45b6017f587171cfe6855660bed05370a2ea5db9fe9")
        self.assertEqual(int(abi["instance_size"], 16), 0xC8)
        self.assertEqual(len(abi["slots"]), 326)

        # Anti-spaghetti invariant: never vendor duplicate upstream probe files
        for forbidden in (
            "package/ShengBattery.cpp",
            "package/ThermalProbe.cpp",
            "package/HidInputProbe.cpp",
            "package/DisplayTimingProbe.cpp",
        ):
            self.assertFalse((REPO / forbidden).exists(), f"must not vendor {forbidden}")

        build_py = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        for needle in (
            "hid-event-service-{BUILD}.json",
            "__ZN10IOHIDEvent16temperatureEventEyij",
            "__ZN10IOHIDEvent10powerEventEyxjjj",
            "0xfffffe000ab65318",
            "0xfffffe000ab65c50",
            "yudi_hid_sensors_publish(resource)",
            "native_hid_class_sizes[2] == 200u",
            "YudiHidSensors.late.o",
            "yudi-dpu-refresh-mhz",
            "native_legacy_panel_refresh_mhz",
            "yudi_dpu_timing_refresh_mhz",
        ):
            self.assertIn(needle, build_py, f"missing build-yudi-legacy-display-27.py contract: {needle}")

        stage_py = (REPO / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        for needle in (
            "hid-event-service-26C5035r.json",
            "panel_mhz=%u",
            "hid_sensors pub=%u temp_ev=%u pwr_ev=%u null_ev=%u",
            "yudi_resolve_panel_refresh_mhz",
        ):
            self.assertIn(needle, stage_py, f"missing stage_yudi_device.py contract: {needle}")

    def test_patch_anchors_apply_against_pinned_upstream_if_present(self) -> None:
        upstream_root = Path(os.environ.get("YUDI_UPSTREAM_DIR", str(REPO.parent / "upstream")))
        sheng = upstream_root / "UniXNU-sheng"
        if not (sheng / ".git").exists():
            self.skipTest("local upstream/UniXNU-sheng checkout not present")
        pin = "632d260efe314b07a481d260367b4d4984a2c4b2"
        th_src = subprocess.check_output(["git", "-C", str(sheng), "show", f"{pin}:package/ThermalProbe.cpp"], text=True)
        th_patched = apply_replacements(th_src, TH_REPLS, "ThermalProbe.cpp")
        self.assertIn("yudi_thermal_read_hid_mc", th_patched)

        batt_src = subprocess.check_output(["git", "-C", str(sheng), "show", f"{pin}:package/ShengBattery.cpp"], text=True)
        batt_patched = apply_replacements(batt_src, SHENG_BATTERY_YUDI_REPLS, "ShengBattery.cpp")
        self.assertIn("yudi_battery_read_hid", batt_patched)
        self.assertIn("yudi_battery_hid_clear();", batt_patched)

        hid_src = subprocess.check_output(["git", "-C", str(sheng), "show", f"{pin}:package/HidInputProbe.cpp"], text=True)
        self.assertIn('extern "C" IOService *native_hid_touch_allocate(void);', hid_src)
        self.assertIn("        OSSafeReleaseNULL(resource);OSSafeReleaseNULL(match);", hid_src)

        dpu_src = subprocess.check_output(["git", "-C", str(sheng), "show", f"{pin}:package/DisplayTimingProbe.cpp"], text=True)
        self.assertIn('extern "C" {volatile uint32_t native_dpu_stats[20];}', dpu_src)
        self.assertIn(
            "        const uint32_t counted = us ? uint32_t(uint64_t(frames) * 1000000000ull / us) : 0, timed = period ? 1000000000u / period : 0;",
            dpu_src,
        )

        gop_repo = upstream_root / "UniXNU" / "drivers" / "GopFramebuffer"
        if (gop_repo / ".git").exists():
            chk = subprocess.run(["git", "-C", str(gop_repo), "cat-file", "-e", "526b52c^{commit}"])
            if chk.returncode == 0:
                nld_src = subprocess.check_output(
                    ["git", "-C", str(gop_repo), "show", "526b52c:NativeLegacyDisplay.cpp"],
                    text=True,
                )
                self.assertIn('extern "C" {volatile uint32_t native_legacy_panel_off=0;}', nld_src)
                self.assertIn(
                    "                if(periodEst.observe(latchNow,lastConfirmedLatchAbs,vsyncInterval)) {\n"
                    "                    measuredPeriod=periodEst.measured;\n"
                    "                }",
                    nld_src,
                )


if __name__ == "__main__":
    unittest.main()
