#!/usr/bin/env python3
"""Canonical 2880x1800 16:10 5-tier 2x HiDPI override for Xiaomi Pad 6 Max 14 (yudi).

The kernel advertises Apple built-in Retina identity DisplayVendorID=0x0610 /
DisplayProductID=0xa00e, so WindowServer loads
Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/DisplayProductID-a00e.
/Library overrides take precedence over the stock SSV DisplayProductID-a00e table,
which also lists 4:3 and 16:9 modes that would distort this 16:10 panel.

Every scaled mode keeps the native 2880x1800 @ 120 Hz timing; HiDPI only changes
the WindowServer backing store. Default 1440x900 @ 2x is a 1:1 2880x1800 match.
"""
from __future__ import annotations

import plistlib
import struct

PANEL_WIDTH = 2880
PANEL_HEIGHT = 1800
PANEL_HZ = 120
PANEL_WIDTH_MM = 301
PANEL_HEIGHT_MM = 188
PANEL_DPI = 242
DISPLAY_VENDOR_ID = 0x0610
DISPLAY_PRODUCT_ID = 0xA00E
HIDPI_OVERRIDE_REL = (
    "Library/Displays/Contents/Resources/Overrides/"
    "DisplayVendorID-610/DisplayProductID-a00e"
)

# Logical points of the five System Settings Retina tiers (Larger Text -> More Space).
HIDPI_LOGICAL_SIZES = (
    (1024, 640),
    (1280, 800),
    (1440, 900),
    (1680, 1050),
    (1920, 1200),
)
HIDPI_DEFAULT_LOGICAL = (1440, 900)

# 1x 16:10 modes kept from Apple's a00e table so "show all resolutions" stays undistorted.
LODPI_16_10_PIXELS = (
    (1280, 800),
    (1440, 900),
    (1680, 1050),
    (2048, 1280),
    (2560, 1600),
    (3360, 2100),
    (3840, 2400),
)

# Apple HiDPI flag used by stock DisplayProductID-a00e 2x entries.
_HIDPI_FLAGS = 9
_HIDPI_EXTRA = 0x00A00000
_LODPI_FLAGS = 1
_HIDPI_BIT = 0x00200000


def hidpi_backing_size(logical_w: int, logical_h: int) -> tuple[int, int]:
    return logical_w * 2, logical_h * 2


def encode_mode(width: int, height: int, flags: int, extra: int | None = None) -> bytes:
    if extra is None:
        return struct.pack(">III", width, height, flags)
    return struct.pack(">IIII", width, height, flags, extra)


def decode_mode(blob: bytes) -> tuple[int, int, int, int | None]:
    if len(blob) == 12:
        width, height, flags = struct.unpack(">III", blob)
        return width, height, flags, None
    if len(blob) == 16:
        width, height, flags, extra = struct.unpack(">IIII", blob)
        return width, height, flags, extra
    raise ValueError(f"unsupported scale-resolutions entry length {len(blob)}")


def scale_resolutions() -> list[bytes]:
    modes: list[bytes] = []
    for width, height in LODPI_16_10_PIXELS:
        modes.append(encode_mode(width, height, _LODPI_FLAGS))
    # 1920x1200 with the HiDPI bit is the 1x "More Space" companion in Apple's table.
    modes.append(encode_mode(1920, 1200, _LODPI_FLAGS, _HIDPI_BIT))
    for logical_w, logical_h in HIDPI_LOGICAL_SIZES:
        backing_w, backing_h = hidpi_backing_size(logical_w, logical_h)
        modes.append(encode_mode(backing_w, backing_h, _HIDPI_FLAGS, _HIDPI_EXTRA))
    return modes


def hidpi_override_dict() -> dict:
    return {
        "DisplayVendorID": DISPLAY_VENDOR_ID,
        "DisplayProductID": DISPLAY_PRODUCT_ID,
        "DisplayProductName": "Built-in Retina Display",
        "IOGFlags": 4,
        "scale-resolutions": scale_resolutions(),
    }


def build_hidpi_override_xml() -> bytes:
    return plistlib.dumps(hidpi_override_dict(), fmt=plistlib.FMT_XML)


def is_16_10(width: int, height: int) -> bool:
    return width * 10 == height * 16
