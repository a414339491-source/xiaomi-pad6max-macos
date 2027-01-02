#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Apply the SM8475 DPU 8.1 4-layer + video + motion frontend overlay to GopFramebuffer@9c23b508."""
from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path

# Verified upstream GopFramebuffer@9c23b508 (9c23b508716d5aef18e2cbc319fcb7c8c1e00444) SHA-256s.
INPUTS: dict[str, str] = {
    "NativeDpuBackend.h": "c21c6e8642d2a8e20922363d818cc26f1e69acc84a5462383347d44b1d0abee8",
    "NativeLegacyDisplay.cpp": "cc5c7439f72b527bc2c69c2be11471dfb9f0b8881352b3b4885e135a39c6d008",
}

# Verified post-GopFramebuffer.patch SHA-256s.
OUTPUTS: dict[str, str] = {
    "NativeDpuBackend.h": "b3aca771a29d7b314e35252cd18886cea7599eb58f38a3ed22f2ffc8520da221",
    "NativeLegacyDisplay.cpp": "91fab05e727b7827c323fde0606534593946916fcde016d83fd6be73a4883554",
}

INCLUDES: tuple[str, ...] = (
    "ShengDpu9Motion.h",
    "ShengDpu9Layers.inc",
    "ShengDpu9Video.inc",
    "ShengDpu9Planes.inc",
)

_PIN_TRAILER_RE = re.compile(rb"(?:\r?\n// yudi: pinned GopFramebuffer [0-9a-fA-F]+\r?\n?)+$")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strip_legacy_pin_trailer(data: bytes) -> bytes:
    return _PIN_TRAILER_RE.sub(b"", data)


def _already_yudi_patched(nld_bytes: bytes) -> bool:
    try:
        txt = nld_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return (
        '#include "ShengDpu9Layers.inc"' in txt
        and '#include "ShengDpu9Video.inc"' in txt
        and '#include "ShengDpu9Planes.inc"' in txt
        and "kBootStride=0x2d00;" in txt
    )


def apply_dpu81_frontend(gop_dir: Path, overlay_dir: Path) -> bool:
    """Apply GopFramebuffer.patch and stage ShengDpu9*.{h,inc} into gop_dir.

    Returns True when GopFramebuffer.patch was freshly applied, False when already applied.
    Raises ValueError on unexpected upstream drift or patch verification failure.
    """
    gop = gop_dir.resolve(strict=True)
    overlay = overlay_dir.resolve(strict=True)
    patch_file = overlay / "GopFramebuffer.patch"
    if not patch_file.is_file():
        raise FileNotFoundError(f"Missing frontend overlay patch: {patch_file}")

    raw_hdr = (gop / "NativeDpuBackend.h").read_bytes()
    clean_hdr = _strip_legacy_pin_trailer(raw_hdr)
    raw_nld = (gop / "NativeLegacyDisplay.cpp").read_bytes()

    hdr_sha = _sha256_bytes(clean_hdr)
    nld_sha = _sha256_bytes(raw_nld)

    if hdr_sha == OUTPUTS["NativeDpuBackend.h"] and (
        nld_sha == OUTPUTS["NativeLegacyDisplay.cpp"] or _already_yudi_patched(raw_nld)
    ):
        if clean_hdr != raw_hdr:
            (gop / "NativeDpuBackend.h").write_bytes(clean_hdr)
        for name in INCLUDES:
            (gop / name).write_bytes((overlay / name).read_bytes())
        return False

    if hdr_sha != INPUTS["NativeDpuBackend.h"]:
        raise ValueError(
            f"NativeDpuBackend.h SHA-256 mismatch ({hdr_sha}); "
            f"expected GopFramebuffer@9c23b508 ({INPUTS['NativeDpuBackend.h']})"
        )
    if nld_sha != INPUTS["NativeLegacyDisplay.cpp"]:
        raise ValueError(
            f"NativeLegacyDisplay.cpp SHA-256 mismatch ({nld_sha}); "
            f"expected GopFramebuffer@9c23b508 ({INPUTS['NativeLegacyDisplay.cpp']})"
        )

    with tempfile.TemporaryDirectory(prefix="yudi-dpu81-fe-") as scratch:
        work = Path(scratch)
        (work / "NativeDpuBackend.h").write_bytes(clean_hdr)
        (work / "NativeLegacyDisplay.cpp").write_bytes(raw_nld)
        subprocess.run(
            ["patch", "-f", "-s", "-F", "0", "-p1", "-i", str(patch_file)],
            cwd=work,
            check=True,
            timeout=30,
        )
        for name, expected in OUTPUTS.items():
            patched_bytes = (work / name).read_bytes()
            actual = _sha256_bytes(patched_bytes)
            if actual != expected:
                raise ValueError(
                    f"Unexpected patched SHA-256 for {name}: got {actual}, expected {expected}"
                )
            (gop / name).write_bytes(patched_bytes)

    for name in INCLUDES:
        (gop / name).write_bytes((overlay / name).read_bytes())
    return True
