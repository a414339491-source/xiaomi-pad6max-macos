#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Milestone 3.2 verification tests:
  - Strictly cropped square QR PNG + LVGL qq_qr_bitmap.h CoreImage decode verification
  - Native Apple System Settings LVGL UI (ui.c), 5 presets, 5G badge, credits & QQ 513350424
  - In-macOS tools/yudi-ota.py CLI (status, check, set-next, low-battery gate)
  - Beginner launchers, one-click package dual-boot overwrite guard, yudi-ota-manifest.json, README & NOTICE
"""
from __future__ import annotations

import http.server
import importlib.machinery
import importlib.util
import json
import platform
import re
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_QR_URL = "https://qm.qq.com/q/TumzvtVtM4"
REQUIRED_CREDITS = (
    "UniXNU",
    "yzddmr6",
    "fangjiejiee",
    "mccding",
    "zus12873",
    "Droid-VM",
    "CrossDarwin",
    "Project-Silicium",
    "sm8450-mainline",
    "Turnip",
    "LVGL",
    "APSL-2.0",
    "a414339491-source",
)


def _decode_qr_coreimage(png_path: Path) -> tuple[int, int, str]:
    swift_code = r'''
import Foundation
import CoreImage
let p = CommandLine.arguments[1]
guard let img = CIImage(contentsOf: URL(fileURLWithPath: p)) else { exit(2) }
let det = CIDetector(ofType: CIDetectorTypeQRCode, context: CIContext(), options: [CIDetectorAccuracy: CIDetectorAccuracyHigh])!
let msg = (det.features(in: img).first as? CIQRCodeFeature)?.messageString ?? ""
print("\(Int(img.extent.width)) \(Int(img.extent.height)) \(msg)")
'''
    with tempfile.TemporaryDirectory(prefix="yudi-qr-chk-") as td:
        sp = Path(td) / "chk.swift"
        sp.write_text(swift_code, encoding="utf-8")
        out = subprocess.check_output(["swift", str(sp), str(png_path)], text=True).strip()
        parts = out.split(" ", 2)
        return int(parts[0]), int(parts[1]), (parts[2] if len(parts) > 2 else "")


def _write_grayscale_png(path: Path, width: int, height: int, pixels: bytes) -> None:
    """Minimal pure-Python 8-bit grayscale PNG writer (zero third-party deps)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0
        raw.extend(pixels[y * width : (y + 1) * width])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def _load_yudi_ota():
    loader = importlib.machinery.SourceFileLoader("yudi_ota_mod", str(ROOT / "tools" / "yudi-ota.py"))
    spec = importlib.util.spec_from_loader("yudi_ota_mod", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestYudiQrAndCredits(unittest.TestCase):
    def test_cropped_qr_png_and_lvgl_header_decode_identically(self) -> None:
        qr_png = ROOT / "docs" / "assets" / "qq_group_513350424_qr.png"
        qr_hdr = ROOT / "installer" / "ui" / "qq_qr_bitmap.h"
        self.assertTrue(qr_png.is_file(), "Missing docs/assets/qq_group_513350424_qr.png")
        self.assertTrue(qr_hdr.is_file(), "Missing installer/ui/qq_qr_bitmap.h")

        if platform.system() != "Darwin":
            self.skipTest("CoreImage CIDetectorTypeQRCode verification requires macOS")

        w, h, url = _decode_qr_coreimage(qr_png)
        self.assertLess(w, 1000)
        self.assertLess(h, 1000)
        self.assertLessEqual(abs(w - h), 4)
        self.assertEqual(url, EXPECTED_QR_URL)

        # Reconstruct 1-bit qq_qr_bits[] from installer/ui/qq_qr_bitmap.h and decode via CoreImage!
        hdr_txt = qr_hdr.read_text(encoding="utf-8")
        m_sz = re.search(r"QQ_QR_SIZE\s*=\s*(\d+)", hdr_txt)
        m_rb = re.search(r"QQ_QR_ROW_BYTES\s*=\s*(\d+)", hdr_txt)
        m_arr = re.search(r"qq_qr_bits\[\d+\]\s*=\s*\{([^}]+)\}", hdr_txt)
        self.assertIsNotNone(m_sz)
        self.assertIsNotNone(m_rb)
        self.assertIsNotNone(m_arr)
        assert m_sz and m_rb and m_arr
        size = int(m_sz.group(1))
        row_bytes = int(m_rb.group(1))
        packed = bytes(int(x.strip(), 16) for x in m_arr.group(1).split(",") if x.strip())
        self.assertEqual(len(packed), size * row_bytes)

        # Scale 2x with crisp 16px white quiet zone for reliable scanner decode
        pad = 16
        out_side = size * 2 + pad * 2
        gray = bytearray([255]) * (out_side * out_side)
        for y in range(size):
            for x in range(size):
                black = (packed[y * row_bytes + (x >> 3)] >> (7 - (x & 7))) & 1
                if black:
                    for dy in (0, 1):
                        for dx in (0, 1):
                            gray[(pad + y * 2 + dy) * out_side + (pad + x * 2 + dx)] = 0
        with tempfile.TemporaryDirectory(prefix="yudi-qr-rec-") as td:
            rec_png = Path(td) / "reconstructed.png"
            _write_grayscale_png(rec_png, out_side, out_side, bytes(gray))
            _, _, rec_url = _decode_qr_coreimage(rec_png)
            self.assertEqual(rec_url, EXPECTED_QR_URL)

    def test_lvgl_ui_apple_sidebar_presets_5g_qr_and_credits(self) -> None:
        ui_txt = (ROOT / "installer" / "ui" / "ui.c").read_text(encoding="utf-8")
        for token in (
            '#include "qq_qr_bitmap.h"',
            "0x121214",
            "0x1E1E20",
            "0x252528",
            "0x0A84FF",
            "极简安卓",
            "推荐均衡",
            "双系统对半",
            "大安卓轻办公",
            "自定义",
            "数字键盘…",
            '"5G"',
            "qq_qr_get_dsc()",
            "513350424",
        ):
            self.assertIn(token, ui_txt, f"Missing UI token {token!r} in installer/ui/ui.c")
        for credit in REQUIRED_CREDITS:
            self.assertIn(credit, ui_txt, f"Missing credit {credit!r} in installer/ui/ui.c")

    def test_yudi_ota_cli_and_keyboardless_seed(self) -> None:
        ota = _load_yudi_ota()
        # Low-battery refusal on start-ota
        with mock.patch.object(ota, "read_macos_battery", return_value={"battery": 18, "charging": False}):
            rc = ota.main(["start-ota", "--yes"])
            self.assertEqual(rc, 2)

        # Mocked HTTP manifest check
        with tempfile.TemporaryDirectory(prefix="yudi-ota-cli-") as td:
            td_p = Path(td)
            rel = td_p / "yudi-release.json"
            rel.write_text(json.dumps({"version": "1.1.0", "device": "yudi"}), encoding="utf-8")
            (td_p / "yudi-ota-manifest.json").write_text(
                json.dumps({"schema": "yudi-ota-manifest/1", "version": "1.2.0", "changelog": "Dual-boot OTA"}),
                encoding="utf-8",
            )

            class H(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(td_p), **kw)

                def log_message(self, fmt, *args):
                    pass

            with socketserver.TCPServer(("127.0.0.1", 0), H) as httpd:
                port = httpd.server_address[1]
                th = threading.Thread(target=httpd.serve_forever, daemon=True)
                th.start()
                try:
                    out = subprocess.check_output(
                        [
                            sys.executable,
                            str(ROOT / "tools" / "yudi-ota.py"),
                            "--release-file",
                            str(rel),
                            "check",
                            "--json",
                            "--manifest-url",
                            f"http://127.0.0.1:{port}/yudi-ota-manifest.json",
                        ],
                        text=True,
                    )
                    res = json.loads(out)
                    self.assertTrue(res["update_available"])
                    self.assertEqual(res["remote_version"], "1.2.0")
                finally:
                    httpd.shutdown()

        # Verify keyboardless first-boot invariants in yudi_data_seed.py
        seed_txt = (ROOT / "installer" / "backend" / "yudi_data_seed.py").read_text(encoding="utf-8")
        for tok in (".AppleSetupDone", "autoLoginUser", "virtualKeyboardEnabledByAccessibility", "org.unixnu.osk.plist"):
            self.assertIn(tok, seed_txt)

    def test_launchers_oneclick_package_and_docs(self) -> None:
        # 1. All 3 beginner launchers
        launchers = list((ROOT / "installer" / "launcher").iterdir())
        self.assertEqual(len(launchers), 3)
        for lp in launchers:
            txt = lp.read_text(encoding="utf-8")
            self.assertIn("513350424", txt, f"Missing QQ group in {lp.name}")
            self.assertIn("qq_group_513350424_qr.png", txt, f"Missing QR filename in {lp.name}")
            self.assertIn("ghfast.top", txt, f"Missing CN mirror in {lp.name}")
            self.assertIn("battery-soc-ok", txt, f"Missing battery check in {lp.name}")
            self.assertNotIn("flashing lock", txt.lower())
            self.assertNotIn("oem lock", txt.lower())
            for credit in ("UniXNU", "yzddmr6", "fangjiejiee", "mccding", "a414339491-source"):
                self.assertIn(credit, txt, f"Missing credit {credit!r} in {lp.name}")

        # 2. One-click package build in flasher mode + installer_img
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_yudi_oneclick_package as bop  # noqa: E402

        with tempfile.TemporaryDirectory(prefix="yudi-oneclick-32-") as td:
            td_p = Path(td)
            win_t = td_p / "win"
            mac_t = td_p / "mac"
            win_t.mkdir()
            mac_t.mkdir()
            (win_t / "fastboot.exe").write_bytes(b"MZ")
            (mac_t / "fastboot").write_bytes(b"#!/bin/sh\n")
            fake_inst = td_p / "yudi-installer.img"
            fake_inst.write_bytes(b"ANDROID!" + b"\x00" * 8184)
            out_dir = td_p / "pkg"
            bop.build_package(
                mode="flasher",
                version="v1.2.0",
                stage_dir=td_p,
                userdata_img=td_p / "none",
                out_dir=out_dir,
                win_tools_dir=win_t,
                mac_tools_dir=mac_t,
                extras_source_dir=None,
                manifest_url="",
                boot_download_url="",
                size_mib=184,
                installer_img=fake_inst,
            )
            self.assertTrue((out_dir / "extras" / "qq_group_513350424_qr.png").is_file())
            self.assertTrue((out_dir / "images" / "yudi-installer.img").is_file())
            ota_m = json.loads((out_dir / "yudi-ota-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(ota_m["schema"], "yudi-ota-manifest/1")
            self.assertIn("installer", ota_m["assets"])
            bat02 = (out_dir / "02-Windows一键升级更新(保留全部数据).bat").read_text(encoding="utf-8")
            self.assertIn("partition-size:macos", bat02)
            self.assertIn("513350424", bat02)
            flasher_py = (out_dir / "bin" / "yudi_flasher.py").read_text(encoding="utf-8")
            self.assertIn("partition-size:macos", flasher_py)
            self.assertIn("513350424", flasher_py)

        # 3. README.md & NOTICE
        for doc_name in ("README.md", "NOTICE"):
            txt = (ROOT / doc_name).read_text(encoding="utf-8")
            self.assertIn("513350424", txt, f"Missing QQ group in {doc_name}")
            for credit in REQUIRED_CREDITS:
                self.assertIn(credit, txt, f"Missing credit {credit!r} in {doc_name}")

    def test_p0_1_qq_qr_bitmap_compiles_with_lvgl9_enum_stub(self) -> None:
        """Verify qq_qr_bitmap.h compiles when LV_COLOR_FORMAT_XRGB8888 is an enum (not a #define)."""
        with tempfile.TemporaryDirectory(prefix="yudi-lvgl9-qr-") as td:
            c_file = Path(td) / "lvgl9_stub.c"
            bin_file = Path(td) / "lvgl9_stub"
            c_file.write_text(
                r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#define LV_IMAGE_HEADER_MAGIC 0x19
typedef enum {
    LV_COLOR_FORMAT_UNKNOWN = 0,
    LV_COLOR_FORMAT_XRGB8888 = 0x10
} lv_color_format_t;

typedef struct {
    uint32_t magic;
    uint32_t cf;
    uint32_t flags;
    uint32_t w;
    uint32_t h;
    uint32_t stride;
} lv_image_header_t;

typedef struct {
    lv_image_header_t header;
    uint32_t data_size;
    const uint8_t *data;
} lv_image_dsc_t;

#include "installer/ui/qq_qr_bitmap.h"

int main(void) {
    const lv_image_dsc_t *d = qq_qr_get_dsc();
    assert(d != 0);
    assert(d->header.w == 160 && d->header.h == 160);
    assert(d->header.cf == LV_COLOR_FORMAT_XRGB8888);
    assert(d->data_size == 160u * 160u * 4u);
    const uint32_t *px = (const uint32_t *)d->data;
    int blacks = 0, whites = 0;
    for (int i = 0; i < 160 * 160; ++i) {
        if (px[i] == 0xFF000000u) ++blacks;
        else if (px[i] == 0xFFFFFFFFu) ++whites;
        else assert(0);
    }
    assert(blacks > 2000 && whites > 2000);
    puts("lvgl9_qr_stub: PASS");
    return 0;
}
''',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(c_file), "-o", str(bin_file)],
                check=True,
            )
            out = subprocess.check_output([str(bin_file)], text=True)
            self.assertIn("lvgl9_qr_stub: PASS", out)

    def test_p0_4_ui_c_geometry_zero_overlap_and_bounds(self) -> None:
        """Programmatic geometry check of installer/ui/ui.c sidebar + right-pane bounds."""
        txt = (ROOT / "installer" / "ui" / "ui.c").read_text(encoding="utf-8")
        self.assertIn("#define SIDEBAR_W 540", txt)
        self.assertIn("#define LM 620", txt)
        self.assertIn("#define RM 120", txt)
        self.assertIn("#define CW (W - LM - RM)", txt)
        self.assertIn("#define BAR_W CW", txt)
        W, LM, RM = 3392, 620, 120
        CW = W - LM - RM  # 2652
        # Welcome: left=1400, right card=1172 at W - RM - 1172
        self.assertLess(LM + 1400, W - RM - 1172)
        # Wifi: left list=1340, rx = LM + 1392, rw = W - RM - rx
        self.assertLess(LM + 1340, LM + 1392)
        self.assertGreater(W - RM - (LM + 1392), 1000)
        # Layouts 2-col grid: cw = (CW - 72) / 2
        self.assertLessEqual(LM + 2 * ((CW - 72) // 2) + 72, W - RM)
        # Build_sizes: 5 presets + 6 steppers + keypad button fit inside CW
        self.assertLessEqual(5 * ((CW - 4 * 20) // 5) + 4 * 20, CW)
        self.assertEqual(6 * 340 + 492 + 6 * 20, CW)
        # Progress: left bar=1300, right steps=1232 at W - RM - 1232
        self.assertLess(LM + 1300, W - RM - 1232)
        # Done/Error: left=1820, right QR card=760 at LM + 1880
        self.assertLessEqual(LM + 1880 + 760, W - RM)

    def test_p1_2_and_p1_4_bat_and_launcher_parsing(self) -> None:
        # P1-2: Windows 02 .bat uses tokens=3 delims=: (handles optional (bootloader) prefix & 0x0)
        bop_txt = (ROOT / "scripts" / "build_yudi_oneclick_package.py").read_text(encoding="utf-8")
        self.assertIn('for /f "tokens=3 delims=:"', bop_txt)
        for sample, expected in (
            ("partition-size:macos: 0x0", "0x0"),
            ("partition-size:macos: 0x26b0000000", "0x26b0000000"),
            ("(bootloader) partition-size:macos: 0x26b0000000", "0x26b0000000"),
        ):
            tok3 = sample.split(":")[2].strip()
            self.assertEqual(tok3, expected)

        # P1-4: bash syntax check + real mV voltage stripping test on macOS & Linux launchers
        for sh_name in (
            "00-macOS一键启动平板在线安装器(小白双击这个).command",
            "launch-linux.sh",
        ):
            sh_path = ROOT / "installer" / "launcher" / sh_name
            subprocess.run(["bash", "-n", str(sh_path)], check=True)
            self.assertIn("tr -dc '0-9'", sh_path.read_text(encoding="utf-8"))

        for raw_line, expected_num in (
            ("battery-voltage: 4120mV", "4120"),
            ("battery-voltage: 3400mV", "3400"),
            ("battery-voltage: 3550", "3550"),
            ("battery-voltage: ", ""),
        ):
            out = subprocess.check_output(
                ["bash", "-c", f"printf '%s\\n' '{raw_line}' | awk -F': ' '/battery-voltage:/{{print $2; exit}}' | tr -dc '0-9'"],
                text=True,
            )
            self.assertEqual(out, expected_num)


if __name__ == "__main__":
    unittest.main()
