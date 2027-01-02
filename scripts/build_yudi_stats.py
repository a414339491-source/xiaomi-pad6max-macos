#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build 16K-signed arm64 YudiStats.app + every-boot Aqua LaunchAgent plist.

Compiles tools/YudiStatsV3.swift with xcrun swiftc targeting arm64-apple-macos13.0
(compatible with both Swift 5.8.1 / macOS 13 SDK and Xcode 26 / Swift 6 on macos-26),
signs with ad-hoc 16 KiB code-signature pages (--pagesize 16384) required by 16K XNU AMFI,
verifies codesign --verify --strict and Mach-O CD page size, and writes
Library/LaunchAgents/com.yudi.stats.plist for automatic launch on every graphical boot.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SWIFT_SRC = REPO_ROOT / "tools" / "YudiStatsV3.swift"
BUNDLE_ID = "com.yudi.stats"
DEFAULT_VERSION = "4.2.0"


def build_info_plist(version: str = DEFAULT_VERSION) -> bytes:
    return plistlib.dumps(
        {
            "CFBundleDevelopmentRegion": "zh_CN",
            "CFBundleExecutable": "YudiStats",
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": "YudiStats",
            "CFBundleDisplayName": "YudiStats",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "LSMinimumSystemVersion": "13.0",
            "LSUIElement": True,
            "NSHighResolutionCapable": True,
        },
        fmt=plistlib.FMT_XML,
    )


def build_launch_agent_plist(
    executable_path: str = "/Applications/YudiStats.app/Contents/MacOS/YudiStats",
) -> bytes:
    return plistlib.dumps(
        {
            "Label": BUNDLE_ID,
            "ProgramArguments": [executable_path],
            "RunAtLoad": True,
            "LimitLoadToSessionType": "Aqua",
            "KeepAlive": {"SuccessfulExit": False},
            "ProcessType": "Interactive",
            "ThrottleInterval": 5,
        },
        fmt=plistlib.FMT_XML,
    )


def build_yudi_stats(
    out_dir: Path,
    *,
    page_size: int = 16384,
    version: str = DEFAULT_VERSION,
    target: str = "arm64-apple-macos13.0",
) -> tuple[Path, Path]:
    if page_size not in (4096, 16384):
        raise ValueError(f"page_size must be 4096 or 16384, got {page_size}")
    if not SWIFT_SRC.is_file():
        raise FileNotFoundError(f"Missing Swift source: {SWIFT_SRC}")

    out_dir = out_dir.resolve()
    app_dir = out_dir / "YudiStats.app"
    macos_dir = app_dir / "Contents" / "MacOS"
    res_dir = app_dir / "Contents" / "Resources"
    if app_dir.exists():
        shutil.rmtree(app_dir)
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    exe_path = macos_dir / "YudiStats"
    info_plist = app_dir / "Contents" / "Info.plist"
    info_plist.write_bytes(build_info_plist(version))

    cmd = [
        "xcrun", "swiftc", "-O",
        "-target", target,
        "-framework", "SwiftUI",
        "-framework", "AppKit",
        "-framework", "CoreWLAN",
        "-framework", "IOKit",
        "-framework", "CoreGraphics",
        "-framework", "SystemConfiguration",
        str(SWIFT_SRC),
        "-o", str(exe_path),
    ]
    subprocess.run(cmd, check=True)
    exe_path.chmod(0o755)

    subprocess.run(
        [
            "codesign", "--force", "--sign", "-",
            "--pagesize", str(page_size),
            "--identifier", BUNDLE_ID,
            str(exe_path),
        ],
        check=True,
    )
    subprocess.run(
        [
            "codesign", "--force", "--sign", "-",
            "--pagesize", str(page_size),
            "--identifier", BUNDLE_ID,
            str(app_dir),
        ],
        check=True,
    )
    subprocess.run(["codesign", "--verify", "--strict", str(exe_path)], check=True)
    subprocess.run(["codesign", "--verify", "--strict", str(app_dir)], check=True)

    # Verify embedded CodeDirectory page size matches requested page_size (AMFI 16K gate)
    sys.path.insert(0, str(REPO_ROOT / "installer" / "backend"))
    from yudi_assemble import extract_macho_pagesize  # noqa: E402

    actual_pg = extract_macho_pagesize(exe_path.read_bytes())
    if actual_pg != page_size:
        raise RuntimeError(f"YudiStats Mach-O codesign pagesize={actual_pg}, expected {page_size}")

    agent_path = out_dir / "Library" / "LaunchAgents" / "com.yudi.stats.plist"
    agent_path.parent.mkdir(parents=True, exist_ok=True)
    agent_path.write_bytes(build_launch_agent_plist())
    agent_path.chmod(0o644)
    return app_dir, agent_path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory for YudiStats.app and LaunchAgent plist")
    ap.add_argument("--page-size", type=int, default=int(os.environ.get("UNIXNU_PAGE_SIZE", "16384")))
    ap.add_argument("--version", default=DEFAULT_VERSION)
    ap.add_argument("--target", default="arm64-apple-macos13.0")
    args = ap.parse_args()
    app_dir, agent_path = build_yudi_stats(
        args.out_dir, page_size=args.page_size, version=args.version, target=args.target
    )
    print(f"Built 16K YudiStats.app: {app_dir} + {agent_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
