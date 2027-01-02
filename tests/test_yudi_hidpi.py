#!/usr/bin/env python3
"""Host tests for yudi 2880x1800 16:10 5-tier 2x HiDPI + true 120 Hz display support."""
from __future__ import annotations

import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "installer/backend"))

import yudi_hidpi as hidpi  # noqa: E402


def _modes():
    return [hidpi.decode_mode(blob) for blob in hidpi.scale_resolutions()]


class TestYudiHiDPI(unittest.TestCase):
    def test_five_hidpi_tiers_are_exact_16_10_2x(self) -> None:
        hidpi_modes = [
            (w, h)
            for w, h, flags, extra in _modes()
            if flags == 9 and extra == 0x00A00000
        ]
        self.assertEqual(
            hidpi_modes,
            [(2048, 1280), (2560, 1600), (2880, 1800), (3360, 2100), (3840, 2400)],
        )
        for logical, backing in zip(hidpi.HIDPI_LOGICAL_SIZES, hidpi_modes):
            self.assertEqual(hidpi.hidpi_backing_size(*logical), backing)
            self.assertTrue(hidpi.is_16_10(*logical))
            self.assertTrue(hidpi.is_16_10(*backing))
            self.assertEqual(backing[0] * hidpi.PANEL_HEIGHT, backing[1] * hidpi.PANEL_WIDTH)

    def test_default_1440x900_is_native_2880x1800(self) -> None:
        self.assertEqual(hidpi.HIDPI_DEFAULT_LOGICAL, (1440, 900))
        self.assertEqual(hidpi.hidpi_backing_size(1440, 900), (hidpi.PANEL_WIDTH, hidpi.PANEL_HEIGHT))
        self.assertEqual(hidpi.PANEL_WIDTH * hidpi.PANEL_HEIGHT * 4, 20_736_000)

    def test_every_override_mode_is_16_10_and_fits_iomfb_bounds(self) -> None:
        max_src = 16384
        max_rect = 8192
        for width, height, _flags, _extra in _modes():
            self.assertTrue(hidpi.is_16_10(width, height), f"{width}x{height} is not 16:10")
            self.assertLessEqual(width, max_src)
            self.assertLessEqual(height, max_src)
            stride = (width * 4 + 127) & ~127
            self.assertGreaterEqual(stride, width * 4)
            self.assertEqual(stride % 128, 0)
            # WindowServer GPU-scales HiDPI backings onto the native 2880x1800 scanout.
            scale_num = max(width, hidpi.PANEL_WIDTH)
            self.assertLessEqual(scale_num, max_src)
            self.assertLessEqual(hidpi.PANEL_WIDTH, max_rect)

    def test_override_plist_matches_kernel_a00e_identity(self) -> None:
        payload = hidpi.build_hidpi_override_xml()
        parsed = plistlib.loads(payload)
        self.assertEqual(parsed["DisplayVendorID"], 0x0610)
        self.assertEqual(parsed["DisplayProductID"], 0xA00E)
        self.assertEqual(parsed["DisplayProductName"], "Built-in Retina Display")
        self.assertEqual(parsed["IOGFlags"], 4)
        self.assertEqual(hidpi.HIDPI_OVERRIDE_REL.endswith("DisplayProductID-a00e"), True)
        self.assertNotIn("756e6b6e", hidpi.HIDPI_OVERRIDE_REL)
        decoded = [hidpi.decode_mode(bytes(x)) for x in parsed["scale-resolutions"]]
        self.assertEqual(decoded, _modes())
        apple = Path(
            "/System/Library/Displays/Contents/Resources/Overrides/"
            "DisplayVendorID-610/DisplayProductID-a00e"
        )
        if apple.is_file():
            stock = plistlib.loads(apple.read_bytes())
            stock_hidpi = []
            for blob in stock["scale-resolutions"]:
                w, h, flags, extra = hidpi.decode_mode(bytes(blob))
                if flags == 9 and extra == 0x00A00000 and hidpi.is_16_10(w, h):
                    stock_hidpi.append((w, h))
            canonical = {(2048, 1280), (2560, 1600), (2880, 1800), (3360, 2100), (3840, 2400)}
            self.assertTrue(canonical.issubset(set(stock_hidpi)))

    def test_no_non_16_10_or_pad8pro_modes(self) -> None:
        forbidden = {
            (1024, 768),
            (800, 600),
            (640, 480),
            (2560, 1440),
            (1920, 1080),
            (1280, 720),
            (3200, 2136),
            (1600, 1068),
            (3600, 2404),
        }
        present = {(w, h) for w, h, _f, _e in _modes()}
        self.assertTrue(present.isdisjoint(forbidden))

    def test_120hz_edid_clock_fits_edid14_cap(self) -> None:
        h_blank = 112
        v_blank = 23
        clock_10khz = (hidpi.PANEL_WIDTH + h_blank) * (hidpi.PANEL_HEIGHT + v_blank) * hidpi.PANEL_HZ // 10000
        self.assertLessEqual(clock_10khz, 0xFFFF)
        unclamped = (hidpi.PANEL_WIDTH + 160) * (hidpi.PANEL_HEIGHT + v_blank) * hidpi.PANEL_HZ // 10000
        self.assertGreater(unclamped, 0xFFFF)
        self.assertEqual(hidpi.PANEL_HZ, 120)

    def test_panel_physical_size_is_14_inch_16_10(self) -> None:
        self.assertEqual((hidpi.PANEL_WIDTH_MM, hidpi.PANEL_HEIGHT_MM), (301, 188))
        self.assertTrue(hidpi.is_16_10(hidpi.PANEL_WIDTH, hidpi.PANEL_HEIGHT))
        diag_mm = (hidpi.PANEL_WIDTH_MM ** 2 + hidpi.PANEL_HEIGHT_MM ** 2) ** 0.5
        self.assertAlmostEqual(diag_mm / 25.4, 14.0, delta=0.15)
        dpi_w = hidpi.PANEL_WIDTH / (hidpi.PANEL_WIDTH_MM / 25.4)
        self.assertAlmostEqual(dpi_w, hidpi.PANEL_DPI, delta=1.1)

    def test_kernel_display_patch_keeps_120hz_hidpi_and_panel_mm(self) -> None:
        src = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("display-hidpi", src)
        self.assertIn("0xa00eu", src)
        self.assertIn("0x0e;edid[11]=0xa0", src)
        self.assertIn("width>=2800 && hz>=120)?112:160", src)
        self.assertIn("widthMm=301;heightMm=188", src)
        self.assertIn("Yudi Retina", src)
        self.assertIn("display-p3", src)
        self.assertIn("display-rgb-scale", src)
        self.assertIn("dotsPerInch=242", src)
        self.assertIn("kBootStride=0x2d00", src)

    def test_installer_addon_and_seed_use_a00e_override(self) -> None:
        assemble = (REPO / "installer/backend/yudi_assemble.py").read_text(encoding="utf-8")
        seed = (REPO / "installer/backend/yudi_data_seed.py").read_text(encoding="utf-8")
        addon = (REPO / "scripts/build_yudi_v15_addon.py").read_text(encoding="utf-8")
        script = (REPO / "tools/tuning/install_yudi_hidpi.sh").read_text(encoding="utf-8")
        for text in (assemble, script):
            self.assertIn("DisplayProductID-a00e", text)
            self.assertNotIn("DisplayProductID-756e6b6e", text)
        self.assertIn("DisplayProductID-a00e", addon)
        self.assertIn("HIDPI_OVERRIDE_REL", addon)
        # Legacy 756e6b6e is only allowed in STRIPPED_LEGACY_PLISTS so old addons are cleaned
        stripped_block = addon.split("STRIPPED_LEGACY_PLISTS = {", 1)[1].split("}", 1)[0]
        self.assertIn("DisplayProductID-756e6b6e", stripped_block)
        self.assertNotIn("DisplayProductID-756e6b6e", addon.split("def assemble(", 1)[1])
        self.assertIn("HIDPI_OVERRIDE_REL", seed)
        self.assertIn("install_hidpi_override", seed)
        self.assertNotIn("DisplayProductID-756e6b6e", seed)
        installer_wf = (REPO / ".github/workflows/build-yudi-installer.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/yudi_hidpi.py", installer_wf)
        self.assertIn("vsync=120", assemble)
        self.assertIn("vsync-fixed=1", assemble)

    def test_data_seed_override_payload_matches_canonical_plist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / hidpi.HIDPI_OVERRIDE_REL
            dest.parent.mkdir(parents=True)
            dest.write_bytes(hidpi.build_hidpi_override_xml())
            parsed = plistlib.loads(dest.read_bytes())
            self.assertEqual(parsed["DisplayProductID"], 0xA00E)
            self.assertEqual(parsed["DisplayVendorID"], 0x0610)
            hidpi_modes = [
                hidpi.decode_mode(bytes(blob))[:2]
                for blob in parsed["scale-resolutions"]
                if hidpi.decode_mode(bytes(blob))[2] == 9
            ]
            self.assertEqual(
                hidpi_modes,
                [(2048, 1280), (2560, 1600), (2880, 1800), (3360, 2100), (3840, 2400)],
            )

    def test_dpu_scanout_stays_native_while_hidpi_changes_backing(self) -> None:
        # Scaled tiers change the WindowServer backing store; DPU/IOMFB still scan 2880x1800.
        for logical_w, logical_h in hidpi.HIDPI_LOGICAL_SIZES:
            backing_w, backing_h = hidpi.hidpi_backing_size(logical_w, logical_h)
            self.assertEqual(backing_w / logical_w, 2)
            self.assertEqual(backing_h / logical_h, 2)
            self.assertLessEqual(backing_w, 16384)
            self.assertLessEqual(backing_h, 16384)
        self.assertEqual(hidpi.PANEL_WIDTH, 2880)
        self.assertEqual(hidpi.PANEL_HEIGHT, 1800)
        boot_stride = hidpi.PANEL_WIDTH * 4
        self.assertEqual(boot_stride, 0x2D00)

    def test_rgb_scale_default_is_1_for_zero_copy_dpu_fast_flip(self) -> None:
        src = (REPO / "scripts/build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("unsigned rgbScale=1u;", src)
        self.assertIn("if(rgbScale<1u || rgbScale>4u)rgbScale=1u;", src)

    def test_stale_display_product_id_cleanup_zero_match_and_string_ban(self) -> None:
        import subprocess
        prewarm = (REPO / "tools/tuning/yudi-prewarm.sh").read_text(encoding="utf-8")
        install_sh = (REPO / "tools/tuning/install_yudi_hidpi.sh").read_text(encoding="utf-8")
        self.assertNotIn("DisplayProductID-756e6b6e", prewarm)
        self.assertNotIn("DisplayProductID-756e6b6e", install_sh)
        self.assertIn('[ -e "$f" ] || [ -L "$f" ] || continue', prewarm)
        self.assertIn('[ -e "$f" ] || [ -L "$f" ] || continue', install_sh)
        self.assertIn("DisplayProductID-a00e", prewarm)
        self.assertIn(".yudi-sensors", prewarm)

        # Exercise the exact cleanup loop under `sh -eu` with zero-match, stale sibling, and broken symlink
        loop_snippet = """set -eu
HIDPI_DIR="$1"
for f in "${HIDPI_DIR}"/DisplayProductID-*; do
  [ -e "$f" ] || [ -L "$f" ] || continue
  [ "${f##*/}" = "DisplayProductID-a00e" ] && continue
  rm -f "$f"
done
"""
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Zero-match glob must succeed with exit 0 under set -eu
            subprocess.run(["/bin/sh", "-c", loop_snippet, "--", str(d)], check=True)
            # Stale sibling + broken symlink removed, a00e preserved
            (d / "DisplayProductID-a00e").write_text("keep")
            (d / "DisplayProductID-deadbeef").write_text("stale")
            (d / "DisplayProductID-broken").symlink_to(d / "nonexistent")
            subprocess.run(["/bin/sh", "-c", loop_snippet, "--", str(d)], check=True)
            self.assertTrue((d / "DisplayProductID-a00e").is_file())
            self.assertFalse((d / "DisplayProductID-deadbeef").exists())
            self.assertFalse((d / "DisplayProductID-broken").is_symlink())


if __name__ == "__main__":
    unittest.main()
