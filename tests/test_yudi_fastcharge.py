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
        self.assertIn("SHENG_BATTMGR_SMART_CHG 0u", batt)
        self.assertIn("SlaveAuthentic = 0x89", auth)
        self.assertIn("PdVerified = 0x13", auth)
        self.assertIn("Pdo2 = 0x14", auth)
        # Anti-spaghetti invariant: NEVER vendor duplicate package/ShengBattery.cpp
        self.assertFalse(
            (REPO / "package/ShengBattery.cpp").exists(),
            "package/ShengBattery.cpp must NOT exist; scripts/yudi_patches/battery_fastcharge.py is single source of truth",
        )
        builder = (REPO / "scripts/yudi_patches/battery_fastcharge.py").read_text(encoding="utf-8")
        self.assertNotIn("MiPPS 67W", builder)
        self.assertIn('putI32("AdapterWatts", s.external ? s.adapter_watts : 0);', builder)
        self.assertIn('putI32("SmartChgSupported", SHENG_BATTMGR_SMART_CHG ? 1 : 0);', builder)
        self.assertIn("if (fccUa > SHENG_BATTMGR_FCC_DEFAULT_UA) fccUa = SHENG_BATTMGR_FCC_DEFAULT_UA;", builder)
        # Critical Kelvin bug regression: s.temperature is 0.01 C (3050 -> +30500 mC, NOT -242650 mC!)
        self.assertNotIn("27315", builder)
        self.assertIn("(int32_t)s.temperature * 10", builder)
        self.assertLess(builder.find("gYudiChargeCtrlDirty"), builder.find("wakePending"))
        yudi = (REPO / "package/YudiBattmgr.c").read_text(encoding="utf-8")
        self.assertNotIn("s->adapter_watts = 5", yudi)
        self.assertNotIn("YBmUsbMax) && b->value[YBmUsbMax]", yudi)

    def test_temperature_centidegree_to_millidegree_no_kelvin_underflow(self) -> None:
        cc = shutil.which("clang") or shutil.which("cc")
        if not cc:
            self.skipTest("no C compiler available")
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "ShengChargeThermal.h"
int main(void) {
    int32_t s_temp = 3050; /* 30.50 C in 0.01 C from ShengBattmgr.c */
    int32_t battery_mc = s_temp * 10;
    assert(battery_mc == 30500);
    ShengChargeThermal ct = {0};
    ShengCtInput in = {0};
    in.battery_mc = battery_mc;
    in.external = 1u;
    in.dt_ms = SHENG_CT_POLL_MS;
    in.max_level = 15u;
    ShengCtOutput out = {0};
    sheng_ct_step(&ct, &in, &out);
    assert(out.fcc_ua > 0u);
    assert(out.thermal_level <= 15u);
    puts("PASS: temp_unit_regression");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "temp_test.c"
            exe = Path(td) / "temp_test"
            src.write_text(harness, encoding="utf-8")
            subprocess.run(
                [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(REPO / "package"), str(src), "-o", str(exe)],
                check=True,
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PASS: temp_unit_regression", out)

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
