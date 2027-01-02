#!/usr/bin/env python3
"""Assemble the Xiaomi Pad 6 Max 14 (yudi) 16K NativeMetal v15/v16 + 5-tier Retina HiDPI addon.

Layers on top of CI-built `desktop-addon.bin` (NativeMetal + A730 2 MiB GMEM UI blend):
  - Preserves all non-overlapping yudi runtime extras from the base bt-lean addon
    (WCN6855 Bluetooth stack/firmware, Hexagon v69 CDSP NPU CLI/dylib)
  - Installs the yudi 16:10 5-tier 2.0x Retina HiDPI @ 120 Hz override at
    Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/DisplayProductID-a00e
    (1024x640, 1280x800, 1440x900 [Default], 1680x1050, 1920x1200 — all 2x HiDPI @ 120 Hz)
  - Strips legacy clutter LaunchDaemons/LaunchAgents (org.unixnu.ShaderCache.register,
    org.unixnu.spotlight-off, org.unixnu.yudi-display-p3) so macOS Login Items stays spotless
    (Display P3 one-time ICC upgrade is consolidated into /var/ngpu/bin/yudi-init)
"""
from __future__ import annotations

import argparse
import json
import plistlib
import struct
import sys
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
YUDI_OTA_SRC = REPO_ROOT / "tools" / "yudi-ota.sh"
YUDI_PREWARM_SRC = REPO_ROOT / "tools" / "tuning" / "yudi-prewarm.sh"
DEFAULT_RELEASE_VERSION = "1.2.0"


def build_prewarm_daemon_plist() -> bytes:
    return plistlib.dumps(
        {
            "Label": "com.yudi.prewarm",
            "ProgramArguments": ["/var/ngpu/bin/yudi-init"],
            "RunAtLoad": True,
        },
        fmt=plistlib.FMT_XML,
    )

sys.path.insert(0, str(Path(__file__).resolve().parent))
from yudi_hidpi import (  # noqa: E402
    HIDPI_OVERRIDE_REL,
    build_hidpi_override_xml,
    scale_resolutions,
)

# Re-export for installer/backend/yudi_assemble.py and host tests.
SCALE_RESOLUTIONS_HEX = [mode.hex() for mode in scale_resolutions()]


def _pad8(b: bytes) -> bytes:
    return b + bytes(-len(b) % 8)


def read_addon(path: Path) -> list[tuple[str, int, bytes]]:
    data = path.read_bytes()
    if data[:8] != b"NGPUADD2":
        raise SystemExit(f"Not an NGPUADD2 archive: {path}")
    count = struct.unpack_from("<I", data, 8)[0]
    at, files = 24, []
    for _ in range(count):
        plen, mode, size, packed = struct.unpack_from("<IIQQ", data, at)
        at += 24
        name = data[at : at + plen - 1].decode("utf-8")
        at += (plen + 7) & ~7
        body = zlib.decompress(data[at : at + packed])
        if len(body) != size:
            raise SystemExit(f"Corrupt entry {name}: {len(body)} != {size}")
        at += (packed + 7) & ~7
        files.append((name, mode, body))
    return files


def write_addon(path: Path, files: list[tuple[str, int, bytes]]) -> None:
    out = bytearray()
    for name, mode, body in files:
        raw = name.encode("utf-8") + b"\0"
        if len(raw) > 160:
            raise SystemExit(f"NGPUADD2 entry path exceeds 160 bytes ({len(raw)}): {name}")
        packed = zlib.compress(body, 9)
        out += struct.pack("<IIQQ", len(raw), mode, len(body), len(packed))
        out += _pad8(raw)
        out += _pad8(packed)
    blob = b"NGPUADD2" + struct.pack("<IIQ", len(files), 0, 24 + len(out)) + bytes(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)


STRIPPED_LEGACY_PLISTS = {
    "Library/LaunchAgents/org.unixnu.ShaderCache.register.plist",
    "Library/LaunchDaemons/org.unixnu.spotlight-off.plist",
    "Library/LaunchDaemons/org.unixnu.yudi-display-p3.plist",
    "Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/DisplayProductID-756e6b6e",
}


def assemble(
    base_addon: Path,
    extras_addon: Path,
    out_addon: Path,
    biometricd: Path | None = None,
    yudi_stats: Path | None = None,
) -> dict[str, int]:
    base_files = [e for e in read_addon(base_addon) if e[0] not in STRIPPED_LEGACY_PLISTS]
    base_names = {n for n, _, _ in base_files}
    extras = [
        (n, m, b)
        for (n, m, b) in read_addon(extras_addon)
        if n not in base_names and n not in STRIPPED_LEGACY_PLISTS
    ]

    new_entries: list[tuple[str, int, bytes]] = [
        (
            HIDPI_OVERRIDE_REL,
            0o644,
            build_hidpi_override_xml(),
        ),
        (
            "etc/yudi-release.json",
            0o644,
            json.dumps({"version": DEFAULT_RELEASE_VERSION, "device": "yudi", "channel": "stable"}, indent=2).encode("utf-8") + b"\n",
        ),
    ]
    if YUDI_OTA_SRC.is_file():
        new_entries.append(("sbin/yudi-ota", 0o755, YUDI_OTA_SRC.read_bytes()))
    if YUDI_PREWARM_SRC.is_file():
        prewarm_bytes = YUDI_PREWARM_SRC.read_bytes()
        new_entries.append(("bin/yudi-init", 0o755, prewarm_bytes))
        new_entries.append(("bin/yudi-prewarm.sh", 0o755, prewarm_bytes))
        new_entries.append(("Library/LaunchDaemons/com.yudi.prewarm.plist", 0o644, build_prewarm_daemon_plist()))
    if biometricd is not None:
        if not biometricd.is_file():
            raise SystemExit(f"Missing yudi-biometricd binary: {biometricd}")
        new_entries.append(("libexec/biometrickitd", 0o755, biometricd.read_bytes()))
    yudi_stats_staged = 0
    if yudi_stats is not None:
        if not yudi_stats.is_dir():
            raise SystemExit(f"Missing YudiStats.app directory: {yudi_stats}")
        for rel in sorted(yudi_stats.rglob("*")):
            if not rel.is_file():
                continue
            rstr = "Applications/YudiStats.app/" + rel.relative_to(yudi_stats).as_posix()
            new_entries.append((rstr, rel.stat().st_mode & 0o777, rel.read_bytes()))
            yudi_stats_staged += 1
        from build_yudi_stats import build_launch_agent_plist
        new_entries.append(("Library/LaunchAgents/com.yudi.stats.plist", 0o644, build_launch_agent_plist()))
    new_names = {n for n, _, _ in new_entries}
    merged = (
        [e for e in base_files if e[0] not in new_names]
        + [e for e in extras if e[0] not in new_names]
        + new_entries
    )
    write_addon(out_addon, merged)
    return {
        "base_entries": len(base_files),
        "preserved_extras": len(extras),
        "stripped_legacy_plists": len(STRIPPED_LEGACY_PLISTS),
        "biometricd_staged": 1 if biometricd is not None else 0,
        "yudi_stats_files": yudi_stats_staged,
        "total_entries": len(merged),
        "output_bytes": out_addon.stat().st_size,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", type=Path, required=True, help="CI-built NativeMetal desktop-addon.bin")
    ap.add_argument("--extras", type=Path, required=True, help="Previous desktop-addon-bt-lean.bin to preserve BT/NPU extras")
    ap.add_argument("--out", type=Path, required=True, help="Output desktop-addon-bt-lean.bin")
    ap.add_argument("--biometricd", type=Path, default=None, help="Optional yudi-biometricd binary to stage as libexec/biometrickitd")
    ap.add_argument("--yudi-stats", type=Path, default=None, help="Optional 16K-signed YudiStats.app directory to stage under Applications/YudiStats.app")
    args = ap.parse_args()
    stats = assemble(args.base, args.extras, args.out, biometricd=args.biometricd, yudi_stats=args.yudi_stats)
    print(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
