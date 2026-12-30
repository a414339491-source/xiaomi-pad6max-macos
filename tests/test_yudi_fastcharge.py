"""Host coverage for yudi fast-charge protocol, clamps, fail-closed fallback, telemetry."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class YudiFastchargeTests(unittest.TestCase):
    def test_official_yudi_property_ids_in_sources(self) -> None:
        batt = (REPO / "package/ShengBattmgr.h").read_text(encoding="utf-8")
        auth = (REPO / "package/ShengChargeAuth.c").read_text(encoding="utf-8")
        self.assertIn("SHENG_BATTMGR_REAL_TYPE 0x06u", batt)
        self.assertIn("SHENG_BATTMGR_PD_VERIFIED 0x13u", batt)
        self.assertIn("SHENG_BATTMGR_POWER_MAX 0x2cu", batt)
        self.assertIn("SHENG_BATTMGR_FCC_DEFAULT_UA 10000000u", batt)
        self.assertIn("SlaveAuthentic = 0x89", auth)
        self.assertIn("PdVerified = 0x13", auth)
        self.assertIn("Pdo2 = 0x14", auth)
        battery = (REPO / "package/ShengBattery.cpp").read_text(encoding="utf-8")
        self.assertNotIn("MiPPS 67W", battery)
        self.assertIn('putI32("AdapterWatts", s.external ? s.adapter_watts : 0);', battery)
        wake = battery.split("static void inboxAction", 1)[1]
        self.assertLess(wake.find("if (!up && before)"), wake.find("gYudiChargeCtrlDirty"))
        self.assertLess(wake.find("gYudiChargeCtrlDirty"), wake.find("wakePending"))
        yudi = (REPO / "package/YudiBattmgr.c").read_text(encoding="utf-8")
        self.assertNotIn("s->adapter_watts = 5", yudi)
        self.assertNotIn("YBmUsbMax) && b->value[YBmUsbMax]", yudi)
        builder = (REPO / "scripts/yudi_patches/battery_fastcharge.py").read_text(encoding="utf-8")
        self.assertIn("UNIXNU_DEVICE", builder)
        self.assertIn("ShengBattery.cpp", builder)

    def test_fastcharge_host_binary(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        if not cc:
            self.skipTest("no C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "yudi_fastcharge_host_test"
            subprocess.run(
                [
                    cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-I", str(REPO / "package"),
                    str(REPO / "tests/yudi_fastcharge_host_test.c"),
                    str(REPO / "package/ShengBattmgr.c"),
                    str(REPO / "package/ShengChargeAuth.c"),
                    "-o", str(exe),
                ],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PASS: yudi_fastcharge_host_test", out)

    def test_thermal_battery_host_binary(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        if not cc:
            self.skipTest("no C compiler available")
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "yudi_thermal_battery_host_test"
            subprocess.run(
                [
                    cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-I", str(REPO / "package"),
                    str(REPO / "tests/yudi_thermal_battery_host_test.c"),
                    str(REPO / "package/ShengBattmgr.c"),
                    "-o", str(exe),
                ],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PASS: yudi_thermal_battery_host_test", out)


if __name__ == "__main__":
    unittest.main()
