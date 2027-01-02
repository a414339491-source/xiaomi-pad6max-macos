#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic Apple Silicon Startup Options art generator for YudiStartStage (2880x1800 landscape).

Produces firmware/StartStage/StartMenuArt.h containing pure-#000000-black native 2880x1800
landscape RLE sprites:
  - Brushed-aluminum macOS startup disk icon + label
  - Brushed-aluminum 小米澎湃 OS startup disk icon + label
  - Silver precision gear 选项 icon + label
  - Subtle dark translucent focus plate ONLY behind the active item
  - White pill 继续 button underneath the active item
  - Status & hint lines

Zero third-party Python dependencies required: uses macOS CoreGraphics/CoreText (PingFang SC)
when available, Pillow when installed on Linux, or deterministic built-in vector/bitmap fallback.
"""
from __future__ import annotations

import argparse
import math
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / "firmware/StartStage/StartMenuArt.h"

WIDTH, HEIGHT = 2880, 1800
# 3 centered items: macOS, 小米澎湃 OS, 选项
ITEM_W, ITEM_H = 520, 560
ITEM_Y = 500
ITEM_XS = (760 - ITEM_W // 2, 1440 - ITEM_W // 2, 2120 - ITEM_W // 2)  # 500, 1180, 1860
# White pill "继续" button centered underneath each item
PILL_W, PILL_H = 220, 68
PILL_Y = ITEM_Y + ITEM_H + 34  # 1094
# Minimalist 10px white auto-boot progress bar at bottom center
BAR_W, BAR_H = 420, 10
BAR_X = (WIDTH - BAR_W) // 2
BAR_Y = 1480
# Status/hint line box
NOTE_X, NOTE_Y, NOTE_W, NOTE_H = 540, 1550, 1800, 80

# Fixed 48-color grayscale + subtle brushed-aluminum cool-silver palette (index 0 = pure #000000)
PALETTE: list[tuple[int, int, int]] = [
    (0, 0, 0),          # 0: pure #000000 black canvas
    (18, 18, 20),       # 1: subtle dark focus plate fill
    (26, 26, 29),       # 2: focus plate inner highlight
    (46, 46, 50),       # 3: focus plate hairline border
    (64, 64, 68),       # 4: dark metal shadow
    (82, 84, 88),       # 5: deep brushed aluminum
    (102, 105, 110),    # 6: mid-dark aluminum
    (124, 127, 132),    # 7: mid aluminum
    (146, 150, 156),    # 8: brushed aluminum body
    (168, 172, 178),    # 9: light aluminum
    (190, 194, 200),    # 10: bright aluminum
    (212, 216, 222),    # 11: top chamfer highlight
    (232, 235, 240),    # 12: specular silver
    (255, 255, 255),    # 13: pure white (pill & active text)
    (152, 152, 157),    # 14: Apple secondary label gray
    (99, 99, 102),      # 15: Apple tertiary/disabled gray
    (220, 220, 224),    # 16: inactive item label
    (36, 36, 40),       # 17: aluminum slot recess
    (52, 54, 58),       # 18: aluminum edge shadow
    (138, 142, 148),    # 19: gear inner ring
    (178, 182, 188),    # 20: gear tooth face
    (204, 208, 214),    # 21: gear highlight
    (242, 244, 247),    # 22: pill anti-alias edge
    (28, 28, 30),       # 23: dark pill text AA
]
# Fill remaining palette slots up to 48 with smooth grayscale ramp for crisp text anti-aliasing
for _i in range(24, 48):
    _v = int(round((_i - 24) * 255 / 23))
    PALETTE.append((_v, _v, _v))


def nearest_palette_index(r: int, g: int, b: int) -> int:
    best_i = 0
    best_d = 1 << 30
    for idx, (pr, pg, pb) in enumerate(PALETTE):
        d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
        if d < best_d:
            best_d = d
            best_i = idx
            if d == 0:
                break
    return best_i


class Canvas:
    """Indexed-color 2D canvas with anti-aliased vector primitives."""

    def __init__(self, w: int, h: int, bg: int = 0) -> None:
        self.w = w
        self.h = h
        self.buf = bytearray([bg]) * (w * h)

    def set_px(self, x: int, y: int, idx: int) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            self.buf[y * self.w + x] = idx

    def blend_px(self, x: int, y: int, rgb: tuple[int, int, int], alpha: float) -> None:
        if alpha <= 0.0 or not (0 <= x < self.w and 0 <= y < self.h):
            return
        if alpha >= 0.99:
            self.buf[y * self.w + x] = nearest_palette_index(*rgb)
            return
        bg = PALETTE[self.buf[y * self.w + x]]
        r = int(round(bg[0] * (1.0 - alpha) + rgb[0] * alpha))
        g = int(round(bg[1] * (1.0 - alpha) + rgb[1] * alpha))
        b = int(round(bg[2] * (1.0 - alpha) + rgb[2] * alpha))
        self.buf[y * self.w + x] = nearest_palette_index(r, g, b)

    def fill_rounded_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        radius: float,
        fill_fn,
        border_rgb: tuple[int, int, int] | None = None,
        border_w: float = 0.0,
    ) -> None:
        r = max(1.0, float(radius))
        for y in range(max(0, y0 - 1), min(self.h, y1 + 1)):
            for x in range(max(0, x0 - 1), min(self.w, x1 + 1)):
                dx = max(x0 + r - x, 0.0, x - (x1 - 1 - r))
                dy = max(y0 + r - y, 0.0, y - (y1 - 1 - r))
                dist = math.hypot(dx, dy) - r
                if dist <= 0.75:
                    cov = min(1.0, max(0.0, 0.5 - dist))
                    if border_rgb is not None and border_w > 0.0 and dist > -border_w:
                        self.blend_px(x, y, border_rgb, cov)
                    else:
                        self.blend_px(x, y, fill_fn(x, y), cov)

    def fill_circle(self, cx: float, cy: float, r: float, rgb: tuple[int, int, int]) -> None:
        x0 = max(0, int(math.floor(cx - r - 1)))
        x1 = min(self.w, int(math.ceil(cx + r + 2)))
        y0 = max(0, int(math.floor(cy - r - 1)))
        y1 = min(self.h, int(math.ceil(cy + r + 2)))
        for y in range(y0, y1):
            for x in range(x0, x1):
                d = math.hypot(x - cx, y - cy) - r
                if d <= 0.75:
                    self.blend_px(x, y, rgb, min(1.0, max(0.0, 0.5 - d)))

    def stroke_ring(self, cx: float, cy: float, r_in: float, r_out: float, rgb: tuple[int, int, int]) -> None:
        x0 = max(0, int(math.floor(cx - r_out - 1)))
        x1 = min(self.w, int(math.ceil(cx + r_out + 2)))
        y0 = max(0, int(math.floor(cy - r_out - 1)))
        y1 = min(self.h, int(math.ceil(cy + r_out + 2)))
        for y in range(y0, y1):
            for x in range(x0, x1):
                d = math.hypot(x - cx, y - cy)
                cov_out = min(1.0, max(0.0, 0.5 - (d - r_out)))
                cov_in = min(1.0, max(0.0, 0.5 - (r_in - d)))
                cov = min(cov_out, cov_in)
                if cov > 0.0:
                    self.blend_px(x, y, rgb, cov)

    def composite_alpha_mask(
        self,
        mask: bytes,
        mw: int,
        mh: int,
        dst_x: int,
        dst_y: int,
        rgb: tuple[int, int, int],
    ) -> None:
        for y in range(mh):
            row = y * mw
            for x in range(mw):
                a = mask[row + x]
                if a:
                    self.blend_px(dst_x + x, dst_y + y, rgb, a / 255.0)


def _render_text_macos_coretext(texts: list[tuple[str, int, bool, int, int]]) -> dict[int, bytes] | None:
    """Render crisp PingFang SC alpha masks on macOS via CoreGraphics/CoreText (zero pip deps)."""
    if platform.system() != "Darwin" or not shutil.which("clang"):
        return None
    src = r"""
#include <CoreGraphics/CoreGraphics.h>
#include <CoreText/CoreText.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
  if (argc < 6) return 2;
  const char *text = argv[1];
  double size = atof(argv[2]);
  int bold = atoi(argv[3]);
  int w = atoi(argv[4]);
  int h = atoi(argv[5]);
  const char *out_path = argv[6];

  unsigned char *buf = (unsigned char *)calloc((size_t)w * (size_t)h, 1);
  if (!buf) return 3;
  CGColorSpaceRef cs = CGColorSpaceCreateDeviceGray();
  CGContextRef ctx = CGBitmapContextCreate(buf, (size_t)w, (size_t)h, 8, (size_t)w, cs, kCGImageAlphaNone);
  CGContextSetShouldAntialias(ctx, true);
  CGContextSetShouldSmoothFonts(ctx, true);
  CGContextSetGrayFillColor(ctx, 1.0, 1.0);

  CFStringRef fontName = bold ? CFSTR("PingFangSC-Semibold") : CFSTR("PingFangSC-Regular");
  CTFontRef font = CTFontCreateWithName(fontName, size, NULL);
  if (!font) font = CTFontCreateWithName(CFSTR("HelveticaNeue"), size, NULL);

  CFStringRef str = CFStringCreateWithCString(NULL, text, kCFStringEncodingUTF8);
  CFTypeRef keys[] = { kCTFontAttributeName, kCTForegroundColorFromContextAttributeName };
  CFTypeRef vals[] = { font, kCFBooleanTrue };
  CFDictionaryRef attrs = CFDictionaryCreate(NULL, keys, vals, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
  CFAttributedStringRef astr = CFAttributedStringCreate(NULL, str, attrs);
  CTLineRef line = CTLineCreateWithAttributedString(astr);

  CGFloat ascent = 0, descent = 0, leading = 0;
  double tw = CTLineGetTypographicBounds(line, &ascent, &descent, &leading);
  double tx = ((double)w - tw) * 0.5;
  double ty = ((double)h - (ascent + descent)) * 0.5 + descent;
  CGContextSetTextPosition(ctx, tx, ty);
  CTLineDraw(line, ctx);

  FILE *f = fopen(out_path, "wb");
  if (!f) return 4;
  fwrite(buf, 1, (size_t)w * (size_t)h, f);
  fclose(f);

  CFRelease(line);
  CFRelease(astr);
  CFRelease(attrs);
  CFRelease(str);
  CFRelease(font);
  CGContextRelease(ctx);
  CGColorSpaceRelease(cs);
  free(buf);
  return 0;
}
"""
    results: dict[int, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="yudi-art-ct-") as td:
        c_file = Path(td) / "render.c"
        bin_file = Path(td) / "render"
        c_file.write_text(src, encoding="utf-8")
        r = subprocess.run(
            ["clang", "-O2", str(c_file), "-o", str(bin_file), "-framework", "CoreGraphics", "-framework", "CoreText", "-framework", "CoreFoundation"],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            return None
        for idx, (text, size, bold, w, h) in enumerate(texts):
            out_bin = Path(td) / f"t{idx}.raw"
            r2 = subprocess.run([str(bin_file), text, str(size), "1" if bold else "0", str(w), str(h), str(out_bin)], capture_output=True)
            if r2.returncode != 0 or not out_bin.is_file():
                return None
            results[idx] = out_bin.read_bytes()
    return results


def _render_text_pillow(texts: list[tuple[str, int, bool, int, int]], fonts_dir: Path | None) -> dict[int, bytes] | None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    font_candidates = []
    if fonts_dir:
        font_candidates.extend([fonts_dir / "NotoSansCJK-Bold.ttc", fonts_dir / "NotoSansCJK-Regular.ttc"])
    font_candidates.extend([
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
    ])
    found = next((p for p in font_candidates if p.is_file()), None)
    if not found:
        return None
    out: dict[int, bytes] = {}
    for idx, (text, size, _bold, w, h) in enumerate(texts):
        img = Image.new("L", (w, h), 0)
        font = ImageFont.truetype(str(found), size)
        ImageDraw.Draw(img).text((w // 2, h // 2), text, font=font, fill=255, anchor="mm")
        out[idx] = img.tobytes()
    return out


def _render_text_fallback(texts: list[tuple[str, int, bool, int, int]]) -> dict[int, bytes]:
    """Minimal deterministic pill-bar fallback if neither CoreText nor Pillow is present."""
    out: dict[int, bytes] = {}
    for idx, (text, size, _bold, w, h) in enumerate(texts):
        buf = bytearray(w * h)
        bw = min(w - 20, max(40, len(text) * (size // 2)))
        bh = max(6, size // 5)
        x0, y0 = (w - bw) // 2, (h - bh) // 2
        for y in range(y0, y0 + bh):
            for x in range(x0, x0 + bw):
                buf[y * w + x] = 220
        out[idx] = bytes(buf)
    return out


def draw_aluminum_disk(canvas: Canvas, cx: int, cy: int, emblem: str, dim: bool = False) -> None:
    """Draw a brushed-aluminum Apple Silicon Startup Options external/internal disk icon."""
    scale = 0.55 if dim else 1.0

    def shade(v: float) -> tuple[int, int, int]:
        c = int(round(max(0.0, min(255.0, v * scale))))
        return (c, min(255, int(c * 1.01)), min(255, int(c * 1.03)))

    # Disk body (rounded aluminum block with subtle top bevel & horizontal brushed gradient)
    w, h = 236, 176
    x0, y0 = cx - w // 2, cy - h // 2 + 12
    x1, y1 = x0 + w, y0 + h

    def body_grad(x: int, y: int) -> tuple[int, int, int]:
        nx = (x - x0) / float(w)
        ny = (y - y0) / float(h)
        # Subtle brushed metallic sheen across horizontal axis + top light falloff
        sheen = 188.0 + 36.0 * math.sin(nx * math.pi) - 52.0 * ny
        # Subtle fine horizontal brush grain
        if (y % 3) == 0:
            sheen += 4.0
        # Top chamfer highlight
        if y - y0 < 6:
            sheen += 28.0
        return shade(sheen)

    canvas.fill_rounded_rect(x0, y0, x1, y1, 28, body_grad, border_rgb=shade(225), border_w=2.0)

    # Lower front aluminum bezel lip
    lip_y0 = y1 - 48
    def lip_grad(x: int, y: int) -> tuple[int, int, int]:
        nx = (x - x0) / float(w)
        ny = (y - lip_y0) / 48.0
        base = 128.0 + 26.0 * math.sin(nx * math.pi) - 24.0 * ny
        return shade(base)

    canvas.fill_rounded_rect(x0 + 2, lip_y0, x1 - 2, y1 - 2, 24, lip_grad, border_rgb=shade(96), border_w=1.5)

    # Recessed dark drive slot & subtle white status LED dot
    canvas.fill_rounded_rect(cx - 72, lip_y0 + 18, cx + 44, lip_y0 + 30, 6, lambda _x, _y: shade(42))
    canvas.fill_circle(cx + 68, lip_y0 + 24, 5.5, shade(235))

    # Etched top-plate emblem (subtle machined engraving)
    ey = y0 + 62
    if emblem == "macos":
        # Clean minimalist Apple-style dual-tone concentric ring + machined dot
        canvas.stroke_ring(cx, ey, 26, 33, shade(92))
        canvas.fill_circle(cx, ey, 11, shade(106))
    elif emblem == "hyperos":
        # Clean minimalist HyperOS rounded-square + concentric orbit emblem
        canvas.fill_rounded_rect(cx - 30, ey - 30, cx + 30, ey + 30, 16, lambda _x, _y: shade(96), border_rgb=shade(210), border_w=2.0)
        canvas.fill_circle(cx, ey, 12, shade(188))


def draw_precision_gear(canvas: Canvas, cx: int, cy: int, dim: bool = False) -> None:
    """Draw a silver precision-machined Apple Startup Options gear icon."""
    scale = 0.55 if dim else 1.0

    def shade(v: float) -> tuple[int, int, int]:
        c = int(round(max(0.0, min(255.0, v * scale))))
        return (c, min(255, int(c * 1.01)), min(255, int(c * 1.03)))

    r_outer = 92.0
    r_root = 70.0
    r_inner = 34.0
    teeth = 8
    x0, x1 = max(0, cx - 102), min(canvas.w, cx + 102)
    y0, y1 = max(0, cy - 102), min(canvas.h, cy + 102)
    for y in range(y0, y1):
        for x in range(x0, x1):
            dx, dy = x - cx, y - cy
            dist = math.hypot(dx, dy)
            if dist > r_outer + 2.0 or dist < r_inner - 2.0:
                continue
            ang = math.atan2(dy, dx)
            # Smooth trapezoidal gear tooth profile
            wave = math.cos(ang * teeth)
            tooth_r = r_root + (r_outer - r_root) * max(0.0, min(1.0, (wave + 0.25) / 0.55))
            cov_out = min(1.0, max(0.0, 0.5 - (dist - tooth_r)))
            cov_in = min(1.0, max(0.0, 0.5 - (r_inner - dist)))
            cov = min(cov_out, cov_in)
            if cov > 0.0:
                ny = (dy + r_outer) / (2.0 * r_outer)
                lum = 216.0 - 68.0 * ny + (18.0 if dist > r_root - 6.0 else 0.0)
                canvas.blend_px(x, y, shade(lum), cov)
    # Inner chamfer ring
    canvas.stroke_ring(cx, cy, r_inner - 1.0, r_inner + 4.0, shade(224))


def encode_rle(buf: bytes) -> bytes:
    runs = bytearray()
    n = len(buf)
    at = 0
    while at < n:
        v = buf[at]
        end = at + 1
        while end < n and end - at < 255 and buf[end] == v:
            end += 1
        runs.append(end - at)
        runs.append(v)
        at = end
    return bytes(runs)


def build_tiles(fonts_dir: Path | None = None) -> dict[str, tuple[tuple[int, int, int, int], bytes]]:
    text_specs = [
        ("macOS", 46, True, ITEM_W, 76),                      # 0
        ("小米澎湃 OS", 46, True, ITEM_W, 76),                 # 1
        ("选项", 46, True, ITEM_W, 76),                       # 2
        ("继续", 34, True, PILL_W, PILL_H),                   # 3
        ("点按图标或按音量键选择，电源键确认", 32, False, NOTE_W, NOTE_H),  # 4
        ("正在启动 macOS…", 36, False, NOTE_W, NOTE_H),       # 5
        ("正在启动小米澎湃 OS…", 36, False, NOTE_W, NOTE_H),  # 6
        ("正在进入选项（安装与在线更新）…", 36, False, NOTE_W, NOTE_H),  # 7
        ("启动失败，正在返回 macOS…", 36, False, NOTE_W, NOTE_H),      # 8
        ("安装与在线更新", 28, False, ITEM_W, 48),            # 9
        ("未安装", 28, False, ITEM_W, 48),                    # 10
    ]
    masks = _render_text_macos_coretext(text_specs)
    if masks is None:
        masks = _render_text_pillow(text_specs, fonts_dir)
    if masks is None:
        masks = _render_text_fallback(text_specs)

    tiles: dict[str, tuple[tuple[int, int, int, int], bytes]] = {}
    items = [
        ("Macos", 0, "macos", 0),
        ("Android", 1, "hyperos", 1),
        ("Setup", 2, "gear", 2),
    ]
    for name, idx, kind, label_i in items:
        x0 = ITEM_XS[idx]
        box = (x0, ITEM_Y, x0 + ITEM_W, ITEM_Y + ITEM_H)
        variants = (("", False, True), ("Marked", True, True)) + ((("None", False, False),) if name != "Macos" else ())
        for suffix, chosen, present in variants:
            c = Canvas(ITEM_W, ITEM_H, bg=0)
            if chosen:
                # Subtle dark translucent focus plate ONLY behind active item
                c.fill_rounded_rect(
                    16, 16, ITEM_W - 16, ITEM_H - 16, 44,
                    lambda _x, _y: PALETTE[1],
                    border_rgb=PALETTE[3],
                    border_w=2.0,
                )
            icx, icy = ITEM_W // 2, 224
            if kind == "gear":
                draw_precision_gear(c, icx, icy, dim=not present)
            else:
                draw_aluminum_disk(c, icx, icy, kind, dim=not present)
            lbl_rgb = PALETTE[13] if chosen else (PALETTE[16] if present else PALETTE[15])
            c.composite_alpha_mask(masks[label_i], ITEM_W, 76, 0, 392, lbl_rgb)
            if name == "Setup" and present:
                c.composite_alpha_mask(masks[9], ITEM_W, 48, 0, 470, PALETTE[14])
            elif not present:
                c.composite_alpha_mask(masks[10], ITEM_W, 48, 0, 470, PALETTE[15])
            tiles[name + suffix] = (box, encode_rle(bytes(c.buf)))

        # White pill "继续" button underneath each item (and blank black eraser)
        px0 = x0 + (ITEM_W - PILL_W) // 2
        pbox = (px0, PILL_Y, px0 + PILL_W, PILL_Y + PILL_H)
        pill = Canvas(PILL_W, PILL_H, bg=0)
        pill.fill_rounded_rect(0, 0, PILL_W, PILL_H, PILL_H / 2.0, lambda _x, _y: PALETTE[13])
        pill.composite_alpha_mask(masks[3], PILL_W, PILL_H, 0, 0, PALETTE[0])
        tiles[f"Pill{name}"] = (pbox, encode_rle(bytes(pill.buf)))

    # Notes
    note_map = {
        "NoteHint": 4,
        "NoteMacos": 5,
        "NoteAndroid": 6,
        "NoteSetup": 7,
        "NoteFailed": 8,
    }
    nbox = (NOTE_X, NOTE_Y, NOTE_X + NOTE_W, NOTE_Y + NOTE_H)
    for nname, mi in note_map.items():
        nc = Canvas(NOTE_W, NOTE_H, bg=0)
        nc.composite_alpha_mask(masks[mi], NOTE_W, NOTE_H, 0, 0, PALETTE[14])
        tiles[nname] = (nbox, encode_rle(bytes(nc.buf)))

    return tiles


def render_header(tiles: dict[str, tuple[tuple[int, int, int, int], bytes]]) -> str:
    pal_full = PALETTE + [(0, 0, 0)] * (256 - len(PALETTE))
    lines = [
        "// SPDX-License-Identifier: BSD-2-Clause-Patent",
        "// Generated by scripts/make_yudi_start_menu_art.py — do not edit by hand.",
        "// Native landscape 2880x1800 Apple Silicon Startup Options art for Xiaomi Pad 6 Max 14 (yudi).",
        "#ifndef YUDI_START_MENU_ART_H",
        "#define YUDI_START_MENU_ART_H",
        f"enum {{ SM_WIDTH = {WIDTH}, SM_HEIGHT = {HEIGHT}, SM_BG = 0x000000u }};",
        f"enum {{ SM_PILL_W = {PILL_W}, SM_PILL_H = {PILL_H}, SM_PILL_Y = {PILL_Y} }};",
        f"enum {{ SM_BAR_X = {BAR_X}, SM_BAR_Y = {BAR_Y}, SM_BAR_W = {BAR_W}, SM_BAR_H = {BAR_H} }};",
        "struct sm_picture { unsigned short x, y, width, height; unsigned size; const unsigned char *runs; };",
        "static const unsigned smPalette[256] = {"
        + ",".join(f"0x{r:02x}{g:02x}{b:02x}u" for r, g, b in pal_full)
        + "};",
    ]
    for name, (_, runs) in tiles.items():
        lines.append(f"static const unsigned char sm{name}Runs[] = {{{','.join(str(b) for b in runs)}}};")
    for name, ((x0, y0, x1, y1), runs) in tiles.items():
        lines.append(
            f"static const struct sm_picture sm{name} = {{{x0}u, {y0}u, {x1 - x0}u, {y1 - y0}u, {len(runs)}u, sm{name}Runs}};"
        )
    lines.append("#endif")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fonts", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=HEADER)
    args = ap.parse_args()
    tiles = build_tiles(args.fonts)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_header(tiles), encoding="utf-8")
    total_rle = sum(len(r) for _, r in tiles.values())
    print(f"Generated {args.out}: {len(tiles)} sprites, {total_rle} bytes RLE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
