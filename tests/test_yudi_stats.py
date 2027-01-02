#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Contract-first tests for YudiStats.app (16K Mach-O, PR #20 layout, charging/thermal/display/VPU, addon staging)."""
from __future__ import annotations

import platform
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "installer" / "backend"))

import build_yudi_stats  # noqa: E402
import yudi_assemble  # noqa: E402


class TestYudiStats(unittest.TestCase):
    def test_swift_source_invariants(self) -> None:
        src = (REPO / "tools" / "YudiStatsV3.swift").read_text(encoding="utf-8")
        # PR #20 layout & positioning + 493Arceus attribution + restored CPU header temp pill
        for needle in (
            "493Arceus",
            "enum PopoverLayout",
            "ScrollView(.vertical, showsIndicators: true)",
            "positionPopoverWindow()",
            "visibleFrame",
            ".lineLimit(1)",
            'Text(String(format: "%.1f°C", model.cpuTempC))',
            # Charging: ShengBattery priority + XiaomiChargeStats + SmartChgSupported gate + safe temp unit
            '"ShengBattery", "YudiBattery", "AppleSmartBattery", "IOPMPowerSource"',
            '"XiaomiChargeStats"',
            '"SmartChgSupported"',
            "if model.smartChgSupported && model.chargeControlAvailable",
            "t > 20000 ? (Double(t) - 27315.0) / 100.0 : Double(t) / 100.0",
            '"MaximumCapacityPercent"',
            # Performance & VPU 2.0 & LPM & live kernel telemetry contracts
            '"kern.yudi_video"',
            '"kern.unixnu_power_mode"',
            '"TurnipMetal"',
            'line.hasPrefix("pm ") || line.hasPrefix("display ")',
            'intField("turnip=")',
            'line.hasPrefix("dpu81 ")',
            'intField("ubwc_rdy=")',
            "videoVpuReady = (vpu == 6 && vt == 2)",
            # Display: brightness slider + 5-tier 16:10 HiDPI switcher
            "DisplayServicesSetBrightness",
            "CGDisplaySetDisplayMode",
            "DPU 8.1 UBWC",
            "HiDpiTier(width: 1920, height: 1200",
            # Single unified OTA
            "model.checkOtaManifest()",
            # Diagnostic Center, Redactor, AppleVendor HID sensors & real panel_mhz
            "enum YudiDiagRedactor",
            "enum YudiProblemReport",
            "enum YudiHidSensorReader",
            "yudi-dpu-refresh-mhz",
            'intField("panel_mhz=")',
            "诊断中心 · 一键问题反馈",
            "导出问题诊断包",
            "收集问题诊断包…",
            "--self-test-diag",
            # Screen-authoritative speaker rotation sync (YudiStats -> ShengAudio -> YudiAudioProbe)
            "cachedAudioSvc",
            "lastSyncedSpeakerAngle",
            "currentActiveDisplayAngle()",
            "CGDisplayRotation(CGMainDisplayID())",
            "(now - lastRotateTime) >= 0.8",
            "syncSpeakerRotation(",
            '"ShengAudio"',
            '"YudiSpeakerRotation"',
            "IORegistryEntrySetCFProperty",
        ):
            self.assertIn(needle, src, f"missing YudiStatsV3.swift invariant: {needle}")
        # Legacy hardcoded v1.1.0 updater and mislabeled TrackpadMomentumScroll must be gone
        self.assertNotIn('let currentTag = "v1.1.0"', src)
        self.assertNotIn("TrackpadMomentumScroll", src)

    def test_packaging_scripts_no_unbound_local_and_default_fingerprint_arg(self) -> None:
        import ast
        import dis

        for rel in ("scripts/package_v110_prebuilts.py", "scripts/build_yudi_oneclick_package.py"):
            src = (REPO / rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
            code = compile(tree, rel, "exec")
            # Walk all function code objects and verify no local variable is read via LOAD_FAST
            # before its first STORE_FAST on a straight-line entry (catches shadowed `import sys`)
            stack = [code]
            while stack:
                co = stack.pop()
                for c in co.co_consts:
                    if hasattr(c, "co_code"):
                        stack.append(c)
                if co.co_name == "<module>":
                    continue
                params = set(co.co_varnames[: co.co_argcount + co.co_kwonlyargcount])
                seen_store = set(params)
                for ins in dis.get_instructions(co):
                    if ins.opname in ("STORE_FAST", "DELETE_FAST"):
                        seen_store.add(ins.argval)
                    elif ins.opname == "LOAD_FAST" and ins.argval == "sys":
                        self.assertIn(
                            "sys",
                            seen_store,
                            f"{rel}:{co.co_name} reads local `sys` before binding (UnboundLocalError)",
                        )
        # P1-S5-2: V110_KERNEL_ARGS enables fingerprint=1 by default while staying < 900 B with aks-data-identity=2
        self.assertIn("fingerprint=1", yudi_assemble.V110_KERNEL_ARGS.split())
        self.assertLess(len(f"{yudi_assemble.V110_KERNEL_ARGS} aks-data-identity=2"), 900)

    def test_info_and_launch_agent_plists(self) -> None:
        info = plistlib.loads(build_yudi_stats.build_info_plist())
        self.assertEqual(info["CFBundleIdentifier"], "com.yudi.stats")
        self.assertEqual(info["CFBundleExecutable"], "YudiStats")
        self.assertEqual(info["CFBundleShortVersionString"], "4.2.0")
        self.assertTrue(info["LSUIElement"])

        agent = plistlib.loads(build_yudi_stats.build_launch_agent_plist())
        self.assertEqual(agent["Label"], "com.yudi.stats")
        self.assertEqual(agent["ProgramArguments"], ["/Applications/YudiStats.app/Contents/MacOS/YudiStats"])
        self.assertTrue(agent["RunAtLoad"])
        self.assertEqual(agent["LimitLoadToSessionType"], "Aqua")
        self.assertEqual(agent["KeepAlive"], {"SuccessfulExit": False})

    def test_build_16k_app_codesign_and_addon_trustcache_staging(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("xcrun swiftc and codesign require macOS")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "stats-out"
            app_dir, agent_path = build_yudi_stats.build_yudi_stats(out_dir, page_size=16384)
            exe = app_dir / "Contents" / "MacOS" / "YudiStats"
            self.assertTrue(exe.is_file())
            self.assertTrue(agent_path.is_file())

            # Verify 16K AMFI CodeDirectory page size & strict codesign
            raw = exe.read_bytes()
            self.assertEqual(yudi_assemble.extract_macho_pagesize(raw), 16384)
            cdh = yudi_assemble.extract_macho_cdhash(raw)
            self.assertIsNotNone(cdh)
            assert cdh is not None
            self.assertEqual(len(cdh), 20)
            subprocess.run(["codesign", "--verify", "--strict", str(app_dir)], check=True)

            # Verify collect_userland_addon_entries stages Applications/YudiStats.app + LaunchAgent + CDHash
            entries, cdhashes = yudi_assemble.collect_userland_addon_entries(
                out_dir, include_modem_bt=False, fw_dir=Path(td) / "no-fw"
            )
            names = {n for n, _, _ in entries}
            self.assertIn("Applications/YudiStats.app/Contents/MacOS/YudiStats", names)
            self.assertIn("Applications/YudiStats.app/Contents/Info.plist", names)
            self.assertIn("Library/LaunchAgents/com.yudi.stats.plist", names)
            self.assertIn(cdh, cdhashes)

    def test_host_native_self_test_diag(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("xcrun swiftc requires macOS")
        arch = platform.machine()
        target = f"{arch}-apple-macos13.0"
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "YudiStats-host-selftest"
            subprocess.run(
                [
                    "xcrun", "swiftc", "-O",
                    "-target", target,
                    "-framework", "SwiftUI",
                    "-framework", "AppKit",
                    "-framework", "CoreWLAN",
                    "-framework", "IOKit",
                    "-framework", "CoreGraphics",
                    "-framework", "SystemConfiguration",
                    str(REPO / "tools" / "YudiStatsV3.swift"),
                    "-o", str(exe),
                ],
                check=True,
            )
            out = subprocess.check_output([str(exe), "--self-test-diag"], text=True, timeout=60)
            self.assertIn("YudiStats --self-test-diag: PASS", out)

    def test_issue_template_bug_report_yml(self) -> None:
        tpl = REPO / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"
        self.assertTrue(tpl.is_file(), "missing .github/ISSUE_TEMPLATE/bug_report.yml")
        txt = tpl.read_text(encoding="utf-8")
        self.assertIn("id: diag_report", txt)
        self.assertIn("YudiDiag", txt)
        # Never set `render: text` on the diagnostic attachment textarea or GitHub blocks .txt drag-and-drop
        self.assertNotIn("render: text", txt)


if __name__ == "__main__":
    unittest.main()
