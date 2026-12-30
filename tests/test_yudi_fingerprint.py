#!/usr/bin/env python3
"""Host gates for the yudi built-in Goodix fingerprint / Touch ID stack."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestYudiFingerprint(unittest.TestCase):
    def test_host_c_state_machine(self) -> None:
        src = REPO / "tests" / "yudi_fingerprint_host.c"
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "yudi_fingerprint_host"
            subprocess.run(
                ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_board_facts_and_tz_boundary(self) -> None:
        hdr = (REPO / "package" / "YudiFingerprint.h").read_text(encoding="utf-8")
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        dts = (REPO / "installer" / "kernel" / "sm8475-xiaomi-yudi.dts").read_text(encoding="utf-8")
        self.assertIn('compatible = "goodix,fingerprint"', hdr)
        self.assertIn("ldoc9", hdr)
        self.assertIn("YUDI_FP_GPIO_IRQ        40u", hdr)
        self.assertIn("YUDI_FP_GPIO_RESET      41u", hdr)
        self.assertIn("gpio-reserved-ranges = <28 4>, <36 4>", dts)
        self.assertIn("TrustZone-owned SE/FP GPIOs", dts)
        self.assertNotIn("kFpcTaFirmware", probe)
        self.assertNotIn("/fpcsheng.mbn", probe)
        self.assertNotIn("0x00a80000", probe)
        self.assertNotIn("0x00a88000", probe)
        self.assertIn("fingerprint", probe)
        self.assertIn("sheng_fingerprint_probe", probe)
        self.assertIn("YUDI_FP_TA_STATUS_BLOCKED", probe)
        self.assertIn("ENODEV", probe)

    def test_build_wires_probe_not_sheng_fpc(self) -> None:
        bld = (REPO / "scripts" / "build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("YudiFingerprintProbe.cpp", bld)
        self.assertIn("sheng_fingerprint_probe", bld)
        self.assertIn("must not be staged on yudi", bld)
        self.assertNotIn("compile_cpp(KITS / 'FingerprintProbe.cpp'", bld)
        self.assertNotIn("/fpcsheng.mbn", bld)

    def test_default_boot_args_keep_fingerprint_off(self) -> None:
        deploy = (REPO / "scripts" / "deploy_yudi_kernel.py").read_text(encoding="utf-8")
        self.assertNotIn("fingerprint=1", deploy)
        self.assertNotIn("CONFIG_XNU_NATIVE_AES", deploy)

    def test_bridge_never_sets_match(self) -> None:
        bridge = (REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c").read_text(encoding="utf-8")
        self.assertIn("if (matched) *matched = 0;", bridge)
        self.assertIn("never become a match", bridge)
        self.assertNotIn("fpcsheng", bridge)
        self.assertNotIn("*matched = 1", bridge)

    def test_native_touchid_is_biometrickit_daemon(self) -> None:
        daemon = (REPO / "drivers" / "NativeTouchID" / "sheng_biometricd.m").read_text(encoding="utf-8")
        readme = (REPO / "drivers" / "NativeTouchID" / "README.md").read_text(encoding="utf-8")
        self.assertIn("BiometricKitXPCServer", daemon)
        self.assertIn("/usr/libexec/biometrickitd", readme)
        self.assertIn("YudiFingerprint.h", daemon)
        build = (REPO / "scripts" / "build-yudi-fingerprint-app.py").read_text(encoding="utf-8")
        self.assertIn("yudi_goodix_bridge.c", build)
        self.assertNotIn("sheng_fpc_bridge.c", build)


if __name__ == "__main__":
    unittest.main()
