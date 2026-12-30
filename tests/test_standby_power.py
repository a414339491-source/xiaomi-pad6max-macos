#!/usr/bin/env python3
"""Standby / screen-off power policy tests for Xiaomi Pad 6 Max 14 (yudi / SM8475)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestStandbyPower(unittest.TestCase):
    def test_policy_header_and_redlines(self) -> None:
        hdr = (REPO / "package/YudiStandbyPolicy.h").read_text(encoding="utf-8")
        self.assertIn("yudi-standby=1", hdr)
        self.assertIn("platform-sleep", hdr)
        self.assertNotIn("0x0C3F0000", hdr)
        self.assertNotIn("0x16520000", hdr)
        self.assertNotIn("0x0B220000", hdr)
        deploy = (REPO / "scripts/deploy_yudi_kernel.py").read_text(encoding="utf-8")
        assemble = (REPO / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8")
        self.assertIn("platform-sleep=0", deploy)
        self.assertIn("platform-sleep=0", assemble)
        self.assertNotIn("wifi-standby-ps=1", deploy)
        self.assertNotIn("CONFIG_XNU_NATIVE_AES", hdr)

    def test_drivers_consume_shared_policy(self) -> None:
        files = {
            "package/YudiWifiPlatform.cpp": "YudiStandbyPolicy.h",
            "package/YudiPanelEsd.cpp": "YUDI_SB_OPT_ESD_ASLEEP_MS",
            "package/YudiTouchProbe.cpp": "YUDI_SB_OPT_TOUCH_MS",
            "package/YudiUsbCdc.cpp": "YUDI_SB_OPT_CDC_MS",
            "package/YudiTurnipA730.cpp": "YUDI_SB_OPT_TURNIP_MS",
            "package/YudiSlpi.h": "slpiFrpcTick()",
            "scripts/yudi_patches/cpufreq_thermal.py": "YUDI_SB_OPT_CPUFREQ_MS",
            "scripts/yudi_patches/adsp.py": "YUDI_SB_OPT_ADSP_IDLE_TICK_NS",
            "scripts/yudi_patches/bluetooth.py": "YUDI_SB_OPT_BT_NS",
            "scripts/yudi_patches/keyboard.py": "YUDI_SB_OPT_KEYBOARD_MS",
            "scripts/stage_yudi_device.py": "YUDI_SB_OPT_GPU_DCVS_MS",
        }
        for rel, needle in files.items():
            text = (REPO / rel).read_text(encoding="utf-8")
            self.assertIn(needle, text, rel)
        slpi = (REPO / "package/YudiSlpi.h").read_text(encoding="utf-8")
        self.assertIn("stop ALS/accel QMI ticks", slpi)
        wifi = (REPO / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("unsigned wifiStandbyPs = 0u;", wifi)
        self.assertIn("freezes SM8475 PCIe NOC", wifi)

    def test_wakeup_frequency_before_after_host(self) -> None:
        src = REPO / "tests/yudi_standby_wakeup_host_test.c"
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "standby_wakeup"
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
        self.assertIn("before=105.0 Hz", out)
        self.assertIn("after=42.2 Hz", out)
        self.assertIn("reduction=59.8%", out)

    def test_wake_latency_guards_unchanged(self) -> None:
        btn = (REPO / "scripts/yudi_patches/buttons.py").read_text(encoding="utf-8")
        self.assertIn("pOff ? 100ull : 50ull", btn)
        wifi = (REPO / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("YUDI_SB_LEGACY_WIFI_BURST_US", (REPO / "package/YudiStandbyPolicy.h").read_text())
        self.assertIn("trafficMoved ? 100u", wifi)
        esd = (REPO / "package/YudiPanelEsd.cpp").read_text(encoding="utf-8")
        self.assertIn("sheng_display_standby_notify", esd)
        self.assertIn("wait_awake", esd)


if __name__ == "__main__":
    unittest.main()
