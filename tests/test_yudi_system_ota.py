#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""End-to-end Milestone 3.1 tests for dual-boot OTA, reinstall-macos, restore-android,
CN mirror failover, stale LOCAL_PREBUILTS bypass, battery/haptics/RAM detection, 5 GHz Wi-Fi,
and 48 GiB SHNGROOT/scratch_off/SHNGDATA non-overlap."""
from __future__ import annotations

import hashlib
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socketserver
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer" / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import yudi_assemble  # noqa: E402
import yudi_data_seed  # noqa: E402
import yudi_disk  # noqa: E402
import yudi_ota_common  # noqa: E402
import yudi_setup  # noqa: E402
import yudi_start_image  # noqa: E402
from tests.test_yudi_dualboot_disk import build_synthetic_yudi_gpt  # noqa: E402
from tests.test_yudi_start_stage import make_android_v4_boot, make_minimal_arm64_image, make_minimal_pongfat1  # noqa: E402


def _load_yudi_net():
    loader = importlib.machinery.SourceFileLoader("yudi_net_mod", str(ROOT / "installer" / "backend" / "yudi-net"))
    spec = importlib.util.spec_from_loader("yudi_net_mod", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestYudiSystemOta(unittest.TestCase):
    def test_48gib_boundary_shngroot_scratch_shngdata_non_overlap(self) -> None:
        part_bytes = 48 * (1 << 30)
        scratch_off = part_bytes - (16 << 30)
        self.assertGreaterEqual(scratch_off, 32 << 30)
        self.assertGreater(scratch_off, yudi_assemble.SHNGROOT_TOTAL_BYTES)

        data_gib = yudi_data_seed.compute_data_gib(part_bytes)
        self.assertGreaterEqual(data_gib, 8)
        block = 4096
        pages = (data_gib * (1 << 30)) // block
        bitmap_blocks = (pages + 8 * block - 1) // (8 * block)
        reserve_blocks = (yudi_assemble.SHNGDATA_RESERVE_MIB * 1024 * 1024) // block
        first = (part_bytes // block) - reserve_blocks - (1 + bitmap_blocks + pages)
        min_first = ((yudi_assemble.SHNGROOT_TOTAL_BYTES + block - 1) // block) + yudi_assemble.SHNGDATA_GUARD_BLOCKS
        self.assertGreaterEqual(first, min_first)

    def test_detect_ram_gib_8_12_16(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-ram-") as td:
            m = Path(td) / "meminfo"
            for kb, expected in (
                (7_500_000, 8),     # 8 GB SKU (~7.15 GiB Linux MemTotal)
                (11_800_000, 12),   # 12 GB SKU (~11.25 GiB Linux MemTotal)
                (15_900_000, 16),   # 16 GB SKU (~15.16 GiB Linux MemTotal)
            ):
                m.write_text(f"MemTotal:       {kb} kB\n", encoding="utf-8")
                self.assertEqual(yudi_setup.detect_ram_gib(m), expected)

    def test_battery_gate_and_haptics_and_wish(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-batt-") as td:
            ps = Path(td) / "power_supply"
            bat = ps / "battery"
            bat.mkdir(parents=True)
            (bat / "type").write_text("Battery\n")
            (bat / "capacity").write_text("22\n")
            (bat / "status").write_text("Discharging\n")
            info = yudi_setup.read_battery_status(ps_dir=ps, udc_dir=Path(td) / "no_udc")
            self.assertEqual(info, {"battery": 22, "charging": False})
            ok, msg = yudi_setup.check_battery_gate(info)
            self.assertFalse(ok)
            self.assertIn("22%", msg)

            # Plugging charger overrides low-battery block
            (bat / "status").write_text("Charging\n")
            info2 = yudi_setup.read_battery_status(ps_dir=ps, udc_dir=Path(td) / "no_udc")
            self.assertTrue(yudi_setup.check_battery_gate(info2)[0])

            # Safe haptics no-op when absent, writes duration/activate when present
            self.assertFalse(yudi_setup.haptics_pulse(35, leds_dir=Path(td) / "no_leds"))
            vib = Path(td) / "leds" / "vibrator"
            vib.mkdir(parents=True)
            (vib / "duration").write_text("0\n")
            (vib / "activate").write_text("0\n")
            self.assertTrue(yudi_setup.haptics_pulse(40, leds_dir=Path(td) / "leds"))
            self.assertEqual((vib / "duration").read_text().strip(), "40")
            self.assertEqual((vib / "activate").read_text().strip(), "1")

            # yudi.wish=update detection
            cmd = Path(td) / "cmdline"
            cmd.write_text("console=tty0 yudi.wish=update quiet\n")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("INSTALLER_WISH", None)
                self.assertEqual(yudi_setup.detect_installer_wish(cmd), "update")

    def test_ota_manifest_cn_mirror_failover_and_stale_local_bypass(self) -> None:
        self.assertTrue(yudi_ota_common.is_newer_version("1.2.0", "1.1.0"))
        self.assertFalse(yudi_ota_common.is_newer_version("1.1.0", "1.2.0"))
        self.assertFalse(yudi_ota_common.is_newer_version("v1.2.0", "1.2.0"))

        with tempfile.TemporaryDirectory(prefix="yudi-ota-http-") as td:
            td_p = Path(td)
            srv_dir = td_p / "srv"
            srv_dir.mkdir()

            # Build tiny valid tar.gz / tar.zst-mocked prebuilts
            k_tar = srv_dir / "yudi-prebuilt-kernel-v1.2.0.tar.zst"
            b_tar = srv_dir / "yudi-prebuilt-boot-v1.2.0.tar.gz"
            u_tar = srv_dir / "yudi-prebuilt-userland-v1.2.0.tar.gz"

            # Create real gzipped tars for boot & userland, and a marker payload for kernel
            with tarfile.open(b_tar, "w:gz") as tf:
                for fname in ("SILICIUM_UEFI_yudi_darwinboot_multiram_16k.fd", "BootShim.bin", "yudi-base.adt"):
                    p = td_p / fname
                    p.write_bytes(b"ONLINE_NEW_" + fname.encode())
                    tf.add(p, arcname=fname)
            with tarfile.open(u_tar, "w:gz") as tf:
                p = td_p / "marker.txt"
                p.write_bytes(b"ONLINE_USERLAND_120")
                tf.add(p, arcname="marker.txt")
            k_tar.write_bytes(b"ONLINE_KERNEL_ZST_120")

            def sha_sz(p: Path) -> dict:
                raw = p.read_bytes()
                return {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}

            class Handler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(srv_dir), **kw)

                def log_message(self, fmt, *args):
                    pass

            with socketserver.TCPServer(("127.0.0.1", 0), Handler) as httpd:
                port = httpd.server_address[1]
                th = threading.Thread(target=httpd.serve_forever, daemon=True)
                th.start()
                try:
                    base_url = f"http://127.0.0.1:{port}"
                    manifest = {
                        "schema": yudi_ota_common.MANIFEST_SCHEMA,
                        "version": "1.2.0",
                        "assets": {
                            "prebuilt_kernel": {"url": f"{base_url}/{k_tar.name}", **sha_sz(k_tar)},
                            "prebuilt_boot": {"url": f"{base_url}/{b_tar.name}", **sha_sz(b_tar)},
                            "prebuilt_userland": {"url": f"{base_url}/{u_tar.name}", **sha_sz(u_tar)},
                        },
                    }
                    # Verify CN mirror expansion includes ghfast.top -> gh-proxy.org -> direct GitHub
                    cands = yudi_ota_common.iter_mirror_urls("https://github.com/a/b/releases/download/v1.2.0/x.bin")
                    self.assertTrue(cands[0].startswith("https://ghfast.top/"))
                    self.assertTrue(cands[1].startswith("https://gh-proxy.org/"))
                    self.assertEqual(cands[2], "https://github.com/a/b/releases/download/v1.2.0/x.bin")

                    # Create older stale LOCAL_PREBUILTS (v1.1.0) and verify fetch_github_prebuilts bypasses it!
                    stale_dir = td_p / "stale_prebuilts"
                    stale_dir.mkdir()
                    (stale_dir / "VERSION").write_text("1.1.0\n")
                    (stale_dir / "PREBUILT-SHA256SUMS").write_text("deadbeef  yudi-prebuilt-boot-v1.1.0.tar.gz\n")
                    work = td_p / "work"
                    work.mkdir()

                    def fake_zstd_run(argv, **kw):
                        # Extract kernel stub into prebuilt-kernel/
                        (work / "prebuilt-kernel" / "mach.development.bcm2837.unstripped.noctf").write_bytes(b"ONLINE_MACH_120")
                        return subprocess.CompletedProcess(argv, 0)

                    with mock.patch.object(yudi_assemble, "LOCAL_PREBUILTS", stale_dir), mock.patch.object(
                        yudi_assemble.subprocess, "run", side_effect=fake_zstd_run
                    ):
                        res = yudi_assemble.fetch_github_prebuilts(work, need_userland=True, manifest=manifest)
                    self.assertEqual(res["bootshim"].read_bytes(), b"ONLINE_NEW_BootShim.bin")
                    self.assertEqual((res["userland_dir"] / "marker.txt").read_bytes(), b"ONLINE_USERLAND_120")
                finally:
                    httpd.shutdown()

    def test_dualboot_restore_android_and_sentinel_preservation(self) -> None:
        """End-to-end file-backed dual-boot test: YDSTART1 flash -> restore-android preserves byte-exact stock boot."""
        stage = (ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin").read_bytes()
        uefi = make_minimal_arm64_image(32768, b"BOOTSHIM")
        macos_pf = make_minimal_pongfat1(65536)
        stock_android = make_android_v4_boot(make_minimal_arm64_image(65536, b"ANDRGKI1"), b"STOCK_RD" * 200)

        with tempfile.TemporaryDirectory(prefix="yudi-e2e-dual-") as td:
            td_p = Path(td)
            pdir = td_p / "partlabel"
            pdir.mkdir()
            work = td_p / "work"
            work.mkdir()

            # Create sparse dual-boot GPT disk + file-backed partitions with Android sentinels
            disk_img = td_p / "sda.img"
            build_synthetic_yudi_gpt(disk_img, userdata_first=0x341600, userdata_last=0x3ADF3FA)
            st = yudi_disk.Storage(disk_img)
            st.apply(st.shared(64))
            self.assertIsNotNone(st.macos)

            android_ud_sentinel = b"ANDROID_USERDATA_SENTINEL_KEEP_ME" * 64
            android_md_sentinel = b"ANDROID_METADATA_SENTINEL_KEEP_ME" * 64
            (pdir / "userdata").write_bytes(android_ud_sentinel)
            (pdir / "metadata").write_bytes(android_md_sentinel)
            (pdir / "macos").write_bytes(b"SHNGROOT" + b"\x00" * 4088)

            # Pack initial dual-boot YDSTART1 into boot_a
            yd_img = yudi_start_image.make(
                stage=stage,
                uefi=uefi,
                macos_fat=macos_pf,
                android=stock_android,
                about={"version": "1.2.0", "layout": "android-macos"},
            )
            boot_a = pdir / "boot_a"
            boot_a.write_bytes(yd_img + bytes(4096))

            # 1. Verify write_boot_partition + pack_dualboot_image preserves Android boot & sentinels
            new_macos_pf = make_minimal_pongfat1(65536, wish_line=b'args = "yudi.wish=                "\n#v2')
            single_macos_boot = make_android_v4_boot(uefi, new_macos_pf, sig_size=4096)
            single_path = work / "single-macos.img"
            single_path.write_bytes(single_macos_boot)

            with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                yudi_assemble, "WORK", work
            ):
                repacked = yudi_assemble.pack_dualboot_image(
                    single_path, "a", work, default_system="macos", version="1.2.1",
                    stage_bin=ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin",
                )
                yudi_assemble.write_boot_partition(repacked, "a")

            # After OTA boot repack & flash: Android boot inside YDSTART1 AND userdata/metadata are 100% untouched!
            boot_after_ota = boot_a.read_bytes()[: len(repacked.read_bytes())]
            self.assertEqual(yudi_start_image.android_boot(boot_after_ota), stock_android)
            self.assertEqual((pdir / "userdata").read_bytes(), android_ud_sentinel)
            self.assertEqual((pdir / "metadata").read_bytes(), android_md_sentinel)

            # 2. Verify run_restore_android restores byte-exact stock Android boot, merges GPT, and wipes userdata/metadata
            with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                yudi_assemble, "WORK", work
            ), mock.patch.object(yudi_assemble, "current_slot", return_value="a"), mock.patch.object(
                yudi_assemble.boot_slot, "mark_boot_slot", return_value=(True, "ok")
            ):
                unmarked = yudi_assemble.run_restore_android(lambda *a, **k: None, threading.Event(), disk_path=disk_img)
            self.assertFalse(unmarked)
            self.assertEqual(boot_a.read_bytes()[: len(stock_android)], stock_android)
            st2 = yudi_disk.Storage(disk_img)
            self.assertIsNone(st2.macos)
            assert st2.userdata is not None
            self.assertEqual(st2.userdata.last, 0x3ADF3FA)
            self.assertEqual((pdir / "userdata").read_bytes(), bytes(len(android_ud_sentinel)))
            self.assertEqual((pdir / "metadata").read_bytes(), bytes(len(android_md_sentinel)))

    def test_yudi_net_5ghz_band_sorting(self) -> None:
        net = _load_yudi_net()
        entries = [
            {"id": "0", "ssid": "HomeWiFi_24", "level": "-55", "freq": "2437", "flags": "[WPA2-PSK-CCMP]"},
            {"id": "1", "ssid": "HomeWiFi_5G", "level": "-62", "freq": "5745", "flags": "[WPA2-PSK-CCMP]"},
            {"id": "2", "ssid": "Weak_5G", "level": "-86", "freq": "5180", "flags": "[WPA2-PSK-CCMP]"},
        ]
        res = net.format_scan_entries(entries)
        self.assertEqual(res[0]["ssid"], "HomeWiFi_5G")
        self.assertEqual(res[0]["band"], "5G")
        self.assertEqual(res[1]["ssid"], "HomeWiFi_24")
        self.assertEqual(res[1]["band"], "2.4G")
        self.assertEqual(res[2]["ssid"], "Weak_5G")
        self.assertEqual(res[2]["band"], "5G")

    def test_p0_2_setup_pongfat1_and_workflow_wish_slot(self) -> None:
        wf = (ROOT / ".github" / "workflows" / "build-yudi-installer.yml").read_text(encoding="utf-8")
        self.assertIn("yudi.wish=                ", wf)
        self.assertIn("/opt/yudi/setup.pongfat1", wf)
        self.assertIn("yudi-ota.py", wf)

        stage = (ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin").read_bytes()
        uefi = make_minimal_arm64_image(32768, b"BOOTSHIM")
        macos_pf = make_minimal_pongfat1(65536)
        single_macos = make_android_v4_boot(uefi, macos_pf, sig_size=4096)
        stock_android = make_android_v4_boot(make_minimal_arm64_image(65536, b"ANDRGKI1"), b"RD" * 200)
        good_setup_pf = make_minimal_pongfat1(32768, wish_line=b'args = "quiet yudi.wish=                "\n')
        bad_setup_pf = make_minimal_pongfat1(32768, wish_line=b'args = "quiet"\n')

        with tempfile.TemporaryDirectory(prefix="yudi-p02-") as td:
            td_p = Path(td)
            pdir = td_p / "parts"
            pdir.mkdir()
            (pdir / "boot_a").write_bytes(stock_android)
            single_path = td_p / "single.img"
            single_path.write_bytes(single_macos)
            setup_pf_path = td_p / "setup.pongfat1"
            setup_pf_path.write_bytes(good_setup_pf)

            with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                yudi_assemble, "SETUP_PONGFAT_PATH", setup_pf_path
            ):
                out_yd = yudi_assemble.pack_dualboot_image(
                    single_path, "a", td_p / "work",
                    stage_bin=ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin",
                )
            info = yudi_start_image.inspect_boot_image(out_yd.read_bytes())
            self.assertEqual(info["kind"], "ydstart1")
            self.assertTrue(info["has_setup"], "YDSTART1 must embed setup.pongfat1 on fresh dual-boot install")
            self.assertTrue(info["has_android"])

            # Fail-closed when setup.pongfat1 lacks yudi.wish= placeholder
            setup_pf_path.write_bytes(bad_setup_pf)
            with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                yudi_assemble, "SETUP_PONGFAT_PATH", setup_pf_path
            ):
                with self.assertRaises(RuntimeError):
                    yudi_assemble.pack_dualboot_image(
                        single_path, "a", td_p / "work2",
                        stage_bin=ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin",
                    )

    def test_p0_3_setup_state_machine_layouts_presets_and_default_system(self) -> None:
        stage = (ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin").read_bytes()
        uefi = make_minimal_arm64_image(32768, b"BOOTSHIM")
        macos_pf = make_minimal_pongfat1(65536)
        stock_android = make_android_v4_boot(make_minimal_arm64_image(65536, b"ANDRGKI1"), b"RD" * 200)
        yd = yudi_start_image.make(stage=stage, uefi=uefi, macos_fat=macos_pf, android=stock_android, default_system="macos")

        with tempfile.TemporaryDirectory(prefix="yudi-p03-") as td:
            td_p = Path(td)
            pdir = td_p / "parts"
            pdir.mkdir()
            (pdir / "boot_a").write_bytes(yd)
            (pdir / "macos").write_bytes(b"SHNGROOT" + b"\x00" * 4088)
            work = td_p / "work"

            with mock.patch.object(yudi_setup.boot_slot, "active_slot", return_value="a"):
                info = yudi_setup.read_device_info(part_dir=pdir)
            self.assertIsNotNone(info["installed"])
            self.assertEqual(info["installed"]["boot"]["default"], "macos")
            self.assertEqual(info["installed"]["boot"]["systems"], ["macos", "android"])

            sent: list[dict] = []
            app = yudi_setup.InstallerApp(info=info, spawn_ui=False, send_cb=sent.append)
            # 1. Start install -> MUST emit 'layouts' screen with 5 presets + options
            app.handle_message({"action": "mode", "value": "install"}, async_scan=False)
            self.assertEqual(sent[-1]["screen"], "layouts")
            self.assertEqual(len(sent[-1]["presets"]), 5)
            # 2. Test exact ui.c:727 wire format ('id' key) for single-OS 'macos' and dual-boot 'android-macos'
            app.handle_message({"action": "layout", "id": "macos", "region": "zh-CN"}, async_scan=False)
            self.assertEqual(app.layout, "macos")
            self.assertEqual(sent[-1]["screen"], "wifi")
            app.handle_message({"action": "back"}, async_scan=False)
            self.assertEqual(sent[-1]["screen"], "layouts")
            app.handle_message({"action": "set_partition", "layout": "android-macos", "android_gib": 96}, async_scan=False)
            self.assertEqual(app.android_gib, 96)
            app.handle_message({"action": "layout", "id": "android-macos", "region": "zh-CN", "sizes": {"android": 80}}, async_scan=False)
            self.assertEqual(app.layout, "android-macos")
            self.assertEqual(app.android_gib, 80)
            self.assertEqual(sent[-1]["screen"], "wifi")
            # 3. Back from wifi during install -> returns to layouts
            app.handle_message({"action": "back"}, async_scan=False)
            self.assertEqual(sent[-1]["screen"], "layouts")
            # 4. Toggle default_system -> updates real YDSTART1 on boot_a & marks installed.boot.saved=True
            with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                yudi_assemble, "WORK", work
            ), mock.patch.object(yudi_setup.boot_slot, "mark_boot_slot", return_value=(True, "ok")):
                app.handle_message({"action": "default_system", "value": "android"}, async_scan=False)
            self.assertEqual(sent[-1]["screen"], "welcome")
            self.assertTrue(sent[-1]["installed"]["boot"]["saved"])
            self.assertEqual(sent[-1]["installed"]["boot"]["default"], "android")
            self.assertEqual(yudi_start_image.inspect_boot_image((pdir / "boot_a").read_bytes())["default_system"], "android")

    def test_p1_1_collect_userland_keeps_etc_and_ota_cli(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-p11-") as td:
            u_dir = Path(td) / "userland"
            (u_dir / "etc").mkdir(parents=True)
            (u_dir / "etc" / "yudi-release.json").write_text('{"version":"1.2.0"}\n', encoding="utf-8")
            entries, _ = yudi_assemble.collect_userland_addon_entries(
                u_dir, include_modem_bt=False, release_version="1.2.5"
            )
            by_name = {e[0]: e[2] for e in entries}
            self.assertIn("etc/yudi-release.json", by_name)
            self.assertIn("sbin/yudi-ota", by_name)
            self.assertEqual(json.loads(by_name["etc/yudi-release.json"].decode("utf-8"))["version"], "1.2.5")

    def test_p1_s5_1_battery_modules_preserved_in_ci_and_init(self) -> None:
        wf = (ROOT / ".github" / "workflows" / "build-yudi-installer.yml").read_text(encoding="utf-8")
        for mod in ("qcom_q6v5_pas", "qcom_sysmon", "qcom_battmgr", "ucsi_glink"):
            self.assertIn(f'"{mod}"', wf)
            self.assertIn(f"--show-depends {mod}", wf)
        init_txt = (ROOT / "installer" / "backend" / "init").read_text(encoding="utf-8")
        self.assertIn("modprobe ucsi_glink", init_txt)

    def test_p1_s5_2_single_os_ydstart1_and_persistent_update_installer(self) -> None:
        stage = (ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin").read_bytes()
        uefi = make_minimal_arm64_image(32768, b"BOOTSHIM")
        macos_pf = make_minimal_pongfat1(65536)
        single_macos = make_android_v4_boot(uefi, macos_pf, sig_size=4096)
        setup_v1 = make_minimal_pongfat1(32768, wish_line=b'args = "v1 yudi.wish=                "\n')
        setup_v2 = make_minimal_pongfat1(32768, wish_line=b'args = "v2 yudi.wish=                "\n')
        stock_android = make_android_v4_boot(make_minimal_arm64_image(65536, b"ANDRGKI1"), b"RD" * 200)

        with tempfile.TemporaryDirectory(prefix="yudi-p1s52-") as td:
            td_p = Path(td)
            pdir = td_p / "parts"
            pdir.mkdir()
            work = td_p / "work"
            single_path = td_p / "single.img"
            single_path.write_bytes(single_macos)
            setup_v1_path = td_p / "setup.pongfat1"
            setup_v1_path.write_bytes(setup_v1)

            # 1. Single-OS layout='macos' over stock Android boot_a wraps into YDSTART1 with
            #    setup.pongfat1 and MUST NOT embed a dead Android tile (P1-S5-2b)
            (pdir / "boot_a").write_bytes(stock_android)
            with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                yudi_assemble, "SETUP_PONGFAT_PATH", setup_v1_path
            ):
                yd_single = yudi_assemble.pack_dualboot_image(
                    single_path, "a", work, layout="macos", version="1.2.0",
                    stage_bin=ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin",
                    android_boot_bytes=stock_android,
                )
            info_s = yudi_start_image.inspect_boot_image(yd_single.read_bytes())
            self.assertEqual(info_s["kind"], "ydstart1")
            self.assertTrue(info_s["has_setup"])
            self.assertFalse(info_s["has_android"])
            self.assertEqual(info_s["layout"], "macos")

            # 2. Persistent run_update_installer updates ONLY setup slot inside dual-boot boot_a
            yd_dual = yudi_start_image.make(
                stage=stage, uefi=uefi, macos_fat=macos_pf, android=stock_android, setup_fat=setup_v1,
                about={"version": "1.2.0", "layout": "android-macos"},
            )
            (pdir / "boot_a").write_bytes(yd_dual + bytes(4096))

            srv_dir = td_p / "srv"
            srv_dir.mkdir()
            new_inst = srv_dir / "setup-v2.pongfat1"
            new_inst.write_bytes(setup_v2)

            class H(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(srv_dir), **kw)

                def log_message(self, fmt, *args):
                    pass

            with socketserver.TCPServer(("127.0.0.1", 0), H) as httpd:
                port = httpd.server_address[1]
                th = threading.Thread(target=httpd.serve_forever, daemon=True)
                th.start()
                try:
                    manifest = {
                        "schema": yudi_ota_common.MANIFEST_SCHEMA,
                        "version": "1.2.1",
                        "assets": {
                            "setup_pongfat1": {
                                "url": f"http://127.0.0.1:{port}/{new_inst.name}",
                                "sha256": hashlib.sha256(setup_v2).hexdigest(),
                                "size": len(setup_v2),
                            }
                        },
                    }
                    with mock.patch.object(yudi_assemble, "PART_DIR", pdir), mock.patch.object(
                        yudi_assemble, "WORK", work
                    ), mock.patch.object(yudi_assemble, "current_slot", return_value="a"), mock.patch.object(
                        yudi_assemble.boot_slot, "mark_boot_slot", return_value=(True, "ok")
                    ):
                        unmarked = yudi_assemble.run_update_installer(
                            lambda *a, **k: None, threading.Event(), manifest=manifest
                        )
                    self.assertFalse(unmarked)
                finally:
                    httpd.shutdown()

            after_parts = yudi_start_image.read((pdir / "boot_a").read_bytes())
            self.assertIsNotNone(after_parts)
            assert after_parts is not None
            import gzip
            self.assertEqual(gzip.decompress(after_parts["setup"]), setup_v2)
            self.assertEqual(gzip.decompress(after_parts["macos"]), macos_pf)
            self.assertEqual(yudi_start_image.android_boot((pdir / "boot_a").read_bytes()), stock_android)
            self.assertEqual(after_parts["about"]["installer_version"], "1.2.1")

    def test_p1_s5_3_manifest_missing_prebuilts_falls_back_cleanly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-p1s53-") as td:
            td_p = Path(td)
            pb_dir = td_p / "prebuilts"
            pb_dir.mkdir()
            b_tar = pb_dir / "yudi-prebuilt-boot-v1.1.0.tar.gz"
            k_tar = pb_dir / "yudi-prebuilt-kernel-v1.1.0.tar.zst"
            with tarfile.open(b_tar, "w:gz") as tf:
                for fn in ("SILICIUM_UEFI_yudi_darwinboot_multiram_16k.fd", "BootShim.bin", "yudi-base.adt"):
                    p = td_p / fn
                    p.write_bytes(b"LOCAL_" + fn.encode())
                    tf.add(p, arcname=fn)
            k_tar.write_bytes(b"LOCAL_K")
            (pb_dir / "PREBUILT-SHA256SUMS").write_text(
                f"{hashlib.sha256(k_tar.read_bytes()).hexdigest()}  {k_tar.name}\n"
                f"{hashlib.sha256(b_tar.read_bytes()).hexdigest()}  {b_tar.name}\n",
                encoding="utf-8",
            )
            # One-click manifest has ONLY 'boot' asset (no prebuilt_kernel/prebuilt_boot)
            oneclick_manifest = {
                "schema": yudi_ota_common.MANIFEST_SCHEMA,
                "version": "1.2.0",
                "assets": {
                    "boot": {"url": "https://example.com/boot.img", "sha256": "a" * 64, "size": 4096}
                },
            }
            work = td_p / "work"
            work.mkdir()

            def fake_zstd(argv, **kw):
                (work / "prebuilt-kernel" / "mach.development.bcm2837.unstripped.noctf").write_bytes(b"MACH")
                return subprocess.CompletedProcess(argv, 0)

            with mock.patch.object(yudi_assemble, "LOCAL_PREBUILTS", pb_dir), mock.patch.object(
                yudi_assemble.subprocess, "run", side_effect=fake_zstd
            ):
                res = yudi_assemble.fetch_github_prebuilts(work, need_userland=False, manifest=oneclick_manifest)
            self.assertEqual(res["bootshim"].read_bytes(), b"LOCAL_BootShim.bin")

    def test_p1_s5_4_wish_update_auto_entry_and_ui_available(self) -> None:
        info = {
            "model": "yudi", "ram_gb": 12, "disk_gb": 256, "usable_gib": 222, "slot": "a",
            "layout": "android-macos", "battery": 80, "charging": True, "systems": ["android", "macos"],
            "installed": {"version": "1.2.0", "layout": "android-macos", "finished": True, "boot": {"default": "macos", "systems": ["macos", "android"], "saved": False}},
            "boot_kind": "ydstart1", "default_system": "macos",
            "presets": yudi_disk.partition_presets(222), "wish": "update",
        }
        sent: list[dict] = []
        app = yudi_setup.InstallerApp(info=info, spawn_ui=False, send_cb=sent.append)
        app.start_initial_screen(async_scan=False)
        self.assertEqual(app.mode, "update")
        self.assertEqual(sent[-1]["screen"], "wifi")

        ui_txt = (ROOT / "installer" / "ui" / "ui.c").read_text(encoding="utf-8")
        self.assertIn('!strcmp(st, "available")', ui_txt)
        self.assertIn("发现新版本 %s", ui_txt)
        swift_txt = (ROOT / "tools" / "YudiStatsV3.swift").read_text(encoding="utf-8")
        self.assertIn("/private/var/ngpu/etc/yudi-release.json", swift_txt)
        self.assertNotIn("/usr/bin/python3", swift_txt)

    def test_zero_python_yudi_ota_sh_contract_and_hostile_path(self) -> None:
        ota_sh = ROOT / "tools" / "yudi-ota.sh"
        self.assertTrue(ota_sh.is_file())
        self.assertTrue(os.access(ota_sh, os.X_OK))
        ota_txt = ota_sh.read_text(encoding="utf-8")
        self.assertTrue(ota_txt.startswith("#!/bin/sh\n"))
        self.assertNotIn("python3", ota_txt)
        self.assertNotIn("python ", ota_txt)

        with tempfile.TemporaryDirectory(prefix="yudi-ota-sh-") as td:
            td_p = Path(td)
            # Hostile fake python3 CLT-stub prepended to PATH: if yudi-ota.sh ever invokes python3, it fails!
            fake_bin = td_p / "fake_bin"
            fake_bin.mkdir()
            for pname in ("python", "python3"):
                p = fake_bin / pname
                p.write_text("#!/bin/sh\necho CLT_STUB_TRIGGERED >&2\nexit 99\n", encoding="utf-8")
                os.chmod(p, 0o755)
            hostile_env = dict(os.environ)
            hostile_env["PATH"] = f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin:/usr/sbin:/sbin')}"
            hostile_env["YUDI_OTA_DRY_RUN"] = "1"

            rel_file = td_p / "yudi-release.json"
            rel_file.write_text(
                json.dumps({"version": "1.2.0", "device": "yudi", "channel": "stable", "commit": "abc1234"}) + "\n",
                encoding="utf-8",
            )

            # 1. status --json
            env_st = dict(hostile_env, YUDI_OTA_PMSET_OUT="Now drawing from 'AC Power'\n -InternalBattery-0\t88%; charging; 0:30 remaining\n")
            r_st = subprocess.run(
                [str(ota_sh), "--release-file", str(rel_file), "status", "--json"],
                env=env_st, capture_output=True, text=True, check=True,
            )
            st_obj = json.loads(r_st.stdout)
            self.assertEqual(st_obj["version"], "1.2.0")
            self.assertEqual(st_obj["battery"], 88)
            self.assertTrue(st_obj["charging"])
            self.assertIsInstance(st_obj["dualboot"], bool)

            # 2. check --json with dead HTML mirror failover + CJK/quote/backslash/newline escaping + 1.10.0 > 1.2.0
            class OtaHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path == "/dead":
                        body = b"<html><body>502 Bad Gateway</body></html>"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.end_headers()
                        self.wfile.write(body)
                    elif self.path == "/badschema":
                        body = json.dumps({"schema": "wrong/0", "version": "9.9.9"}).encode("utf-8")
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(body)
                    elif self.path == "/truncated":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"schema":"yudi-ota-manifest/1","version":"1.10.0"')
                    elif self.path == "/trailing_comma":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"schema":"yudi-ota-manifest/1","version":"1.10.0",}')
                    elif self.path == "/bad_nest":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"schema":"yudi-ota-manifest/1","version":"1.10.0","x":[{]}')
                    elif self.path == "/trailing_bareword":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"schema":"yudi-ota-manifest/1","version":"1.10.0"} BOGUS')
                    elif self.path == "/good_u_escape":
                        body = json.dumps(
                            {
                                "schema": "yudi-ota-manifest/1",
                                "version": "1.10.0",
                                "changelog": '修复 "触控" \\ 路径\n支持中文 OTA',
                            },
                            ensure_ascii=True,
                        ).encode("ascii")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(body)
                    elif self.path == "/good":
                        body = json.dumps(
                            {
                                "schema": "yudi-ota-manifest/1",
                                "version": "1.10.0",
                                "changelog": '修复 "触控" \\ 路径\n支持中文 OTA',
                                "min_version": "1.0.0",
                                "release_url": "https://example.com/v1.10.0",
                            },
                            ensure_ascii=False,
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, fmt, *args):
                    pass

            with socketserver.TCPServer(("127.0.0.1", 0), OtaHandler) as httpd:
                port = httpd.server_address[1]
                th = threading.Thread(target=httpd.serve_forever, daemon=True)
                th.start()
                try:
                    before_tmp = set(Path("/tmp").glob("yudi-ota.*"))
                    env_ck = dict(
                        hostile_env,
                        YUDI_OTA_MIRRORS=f"http://127.0.0.1:{port}/dead http://127.0.0.1:{port}/good",
                    )
                    r_ck = subprocess.run(
                        [str(ota_sh), "--release-file", str(rel_file), "check", "--json"],
                        env=env_ck, capture_output=True, text=True, check=True,
                    )
                    ck_obj = json.loads(r_ck.stdout)
                    self.assertEqual(ck_obj["current_version"], "1.2.0")
                    self.assertEqual(ck_obj["remote_version"], "1.10.0")
                    self.assertTrue(ck_obj["update_available"])
                    self.assertEqual(ck_obj["changelog"], '修复 "触控" \\ 路径\n支持中文 OTA')
                    self.assertTrue(ck_obj["mirror"].endswith("/good"))
                    self.assertEqual(set(Path("/tmp").glob("yudi-ota.*")) - before_tmp, set())

                    # P2-1: RFC 8259 \uXXXX BMP CJK escape decoding round-trip (ensure_ascii=True)
                    r_uesc = subprocess.run(
                        [str(ota_sh), "--release-file", str(rel_file), "check", "--json",
                         "--manifest-url", f"http://127.0.0.1:{port}/good_u_escape"],
                        env=hostile_env, capture_output=True, text=True, check=True,
                    )
                    uesc_obj = json.loads(r_uesc.stdout)
                    self.assertEqual(uesc_obj["changelog"], '修复 "触控" \\ 路径\n支持中文 OTA')

                    # Malformed schema, truncated JSON, trailing comma, mismatched brackets, trailing bareword must fail
                    for bad_ep in ("/badschema", "/truncated", "/dead", "/trailing_comma", "/bad_nest", "/trailing_bareword"):
                        r_bad = subprocess.run(
                            [str(ota_sh), "--release-file", str(rel_file), "check", "--json",
                             "--manifest-url", f"http://127.0.0.1:{port}{bad_ep}"],
                            env=hostile_env, capture_output=True, text=True,
                        )
                        self.assertNotEqual(r_bad.returncode, 0, f"{bad_ep} should fail")
                    # P1-1: Zero /tmp/yudi-ota.* leaks after both success and failure runs
                    self.assertEqual(set(Path("/tmp").glob("yudi-ota.*")) - before_tmp, set())
                finally:
                    httpd.shutdown()

            # 3. start-ota battery gate & --yes enforcement
            env_low_batt = dict(hostile_env, YUDI_OTA_PMSET_OUT="Now drawing from 'Battery Power'\n -InternalBattery-0\t18%; discharging;\n")
            r_low = subprocess.run([str(ota_sh), "start-ota", "--yes"], env=env_low_batt, capture_output=True, text=True)
            self.assertEqual(r_low.returncode, 2)

            env_low_chg = dict(hostile_env, YUDI_OTA_PMSET_OUT="Now drawing from 'AC Power'\n -InternalBattery-0\t18%; charging;\n")
            r_chg = subprocess.run([str(ota_sh), "start-ota", "--yes"], env=env_low_chg, capture_output=True, text=True)
            self.assertEqual(r_chg.returncode, 0)

            r_noyes = subprocess.run([str(ota_sh), "start-ota"], env=env_low_chg, capture_output=True, text=True)
            self.assertEqual(r_noyes.returncode, 1)

            # 4. set-next injection rejection + valid target
            r_inj = subprocess.run([str(ota_sh), "set-next", "macos;reboot"], env=hostile_env, capture_output=True, text=True)
            self.assertNotEqual(r_inj.returncode, 0)
            r_ok = subprocess.run([str(ota_sh), "set-next", "macos"], env=hostile_env, capture_output=True, text=True)
            self.assertEqual(r_ok.returncode, 0)

            # 5. Packaging check (P1-2): collect_userland_addon_entries replaces stale Python sbin/yudi-ota
            #    and stale bin/yudi-init from older prebuilt tarballs without leaving duplicate entries.
            u_dir = td_p / "u"
            (u_dir / "sbin").mkdir(parents=True)
            (u_dir / "bin").mkdir(parents=True)
            (u_dir / "sbin" / "yudi-ota").write_text("#!/usr/bin/env python3\n# STALE\n", encoding="utf-8")
            (u_dir / "bin" / "yudi-init").write_text("#!/bin/sh\n# STALE PREWARM\n", encoding="utf-8")
            entries, _ = yudi_assemble.collect_userland_addon_entries(u_dir, include_modem_bt=False)
            names = [e[0] for e in entries]
            self.assertEqual(len(names), len(set(names)), "collect_userland_addon_entries produced duplicate entries")
            by_name = {e[0]: e[2] for e in entries}
            self.assertTrue(by_name["sbin/yudi-ota"].startswith(b"#!/bin/sh\n"))
            self.assertNotIn(b"# STALE", by_name["sbin/yudi-ota"])
            self.assertNotIn(b"# STALE PREWARM", by_name["bin/yudi-init"])
            self.assertIn(b".yudi-sensors", by_name["bin/yudi-init"])
            self.assertIn("bin/yudi-prewarm.sh", by_name)
            self.assertIn("Library/LaunchDaemons/com.yudi.prewarm.plist", by_name)

    def test_slpi_sensor_harvest_and_seed_config_list_and_filtering(self) -> None:
        import yudi_super_lp  # noqa: E402
        with tempfile.TemporaryDirectory(prefix="yudi-slpi-sns-") as td:
            td_p = Path(td)
            vendor_root = td_p / "vendor"
            (vendor_root / "etc/sensors/config").mkdir(parents=True)
            (vendor_root / "etc/sensors/sns_reg_config").write_text("reg=1\n", encoding="utf-8")
            (vendor_root / "etc/sensors/config/b_gyro.json").write_text('{"b":2}\n', encoding="utf-8")
            (vendor_root / "etc/sensors/config/a_accel.json").write_text('{"a":1}\n', encoding="utf-8")
            (vendor_root / "etc/sensors/config/.hidden.json").write_text("skip", encoding="utf-8")
            (vendor_root / "etc/sensors/config/nested_dir").mkdir()
            (vendor_root / "etc/sensors/config/nested_dir/c.json").write_text("skip", encoding="utf-8")
            os.symlink("/etc/passwd", vendor_root / "etc/sensors/config/evil_link.json")

            fw_dir = td_p / "fw"
            sensors_dst = fw_dir / "sensors"
            n = yudi_super_lp.harvest_sensors_from_root(vendor_root, sensors_dst)
            self.assertEqual(n, 3)  # sns_reg_config + a_accel.json + b_gyro.json
            cfg_list_raw = (sensors_dst / "config.list").read_bytes()
            self.assertEqual(cfg_list_raw, b"a_accel.json\nb_gyro.json\n")
            self.assertFalse((sensors_dst / "config/.hidden.json").exists())
            self.assertFalse((sensors_dst / "config/evil_link.json").exists())
            self.assertFalse((sensors_dst / "config/nested_dir").exists())

            # Empty config dir must NOT emit config.list
            empty_vendor = td_p / "empty_vendor"
            (empty_vendor / "etc/sensors/config").mkdir(parents=True)
            (empty_vendor / "etc/sensors/sns_reg_config").write_text("reg=1\n", encoding="utf-8")
            empty_dst = td_p / "empty_sensors"
            self.assertEqual(yudi_super_lp.harvest_sensors_from_root(empty_vendor, empty_dst), 1)
            self.assertFalse((empty_dst / "config.list").exists())

            # Seed into Data volume /Users/yudi/.yudi-sensors/
            data_root = td_p / "data_root"
            seeded = yudi_data_seed.install_slpi_sensor_configs(data_root, sensors_dir=sensors_dst)
            self.assertEqual(seeded, 4)  # sns_reg_config + config.list + a_accel.json + b_gyro.json
            self.assertEqual((data_root / "Users/yudi/.yudi-sensors/config.list").read_bytes(), b"a_accel.json\nb_gyro.json\n")
            self.assertTrue((data_root / "Users/yudi/.yudi-sensors/sns_reg_config").is_file())

            # Addon packing includes firmware/sensors/*
            u_dir = td_p / "u"
            u_dir.mkdir()
            entries, _ = yudi_assemble.collect_userland_addon_entries(u_dir, include_modem_bt=False, fw_dir=fw_dir)
            by_name = {e[0]: e[2] for e in entries}
            self.assertEqual(by_name["firmware/sensors/config.list"], b"a_accel.json\nb_gyro.json\n")
            self.assertIn("firmware/sensors/sns_reg_config", by_name)
            self.assertIn("firmware/sensors/config/a_accel.json", by_name)
            self.assertIn("firmware/sensors/config/b_gyro.json", by_name)


if __name__ == "__main__":
    unittest.main()
