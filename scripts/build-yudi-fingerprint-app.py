#!/usr/bin/env python3
"""Build the arm64/arm64e yudi Mesa Touch ID daemon. Never deploy or replace
Apple's installed biometrickitd on the build host.

The daemon is the UniXNU/NativeTouchID BiometricKit XPC server, linked against
the fail-closed Goodix bridge. It is intended to be staged as
libexec/biometrickitd in the owner addon, matching sheng's built-in path.
"""
from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
if len(sys.argv) != 2:
    raise SystemExit("usage: build-yudi-fingerprint-app.py OUTPUT")
out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
source = root / "drivers" / "NativeTouchID"


def run(*args):
    subprocess.run(list(map(str, args)), check=True)


arch = os.environ.get("YUDI_FP_ARCH", "arm64e")
if arch not in ("arm64", "arm64e"):
    raise SystemExit(f"YUDI_FP_ARCH must be arm64 or arm64e, got {arch!r}")

run(
    "xcrun", "clang", "-O2", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
    "-arch", arch, "-mmacosx-version-min=13.0",
    "-I" + str(root / "package"),
    "-I" + str(source),
    "-F" + str(source / "stubs"),
    "-framework", "Foundation",
    "-framework", "IOKit",
    "-framework", "BiometricSupport",
    "-framework", "BiometricKit",
    "-framework", "CoreGraphics",
    "-framework", "AppKit",
    source / "sheng_biometricd.m",
    source / "yudi_goodix_bridge.c",
    "-o", out / "yudi-biometricd",
)
shutil.copy2(source / "README.md", out / "README.md")
pagesize = os.environ.get("UNIXNU_PAGE_SIZE", "16384")
if pagesize not in ("4096", "16384"):
    raise SystemExit(f"UNIXNU_PAGE_SIZE must be 4096 or 16384, got {pagesize!r}")
run(
    "codesign", "--force", "--sign", "-", "--pagesize", pagesize,
    "--identifier", "org.unixnu.yudi.fp.yudi-biometricd",
    out / "yudi-biometricd",
)
run("codesign", "--verify", "--strict", out / "yudi-biometricd")
files = sorted(p for p in out.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
(out / "SHA256SUMS").write_text(
    "".join(hashlib.sha256(p.read_bytes()).hexdigest() + "  " + str(p.relative_to(out)) + "\n" for p in files)
)
print(out)
