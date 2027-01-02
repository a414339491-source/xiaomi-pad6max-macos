#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build yudi ShengAudio.driver HAL bundle from a read-only UniXNU-sheng tree.

Stages hal/ShengAudioPlugIn.c into a TemporaryDirectory (never modifying --sheng),
injects package/YudiOutputVolume.h (-60..0 dB linear perceived loudness curve +
#793 symmetric round-half-away-from-zero S16 ring mixing + 480-frame gain ramp),
compiles with -Wall -Wextra -Werror, signs with --pagesize (16384 or 4096), and
verifies both strict codesign and Mach-O AMFI CodeDirectory page size.
"""
from __future__ import annotations

import argparse
import json
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
YUDI_OUTPUT_VOLUME_H = REPO / "package" / "YudiOutputVolume.h"

_OLD_CURVE_632D260 = (
    "static const Float32 kMinDb = -36.0f;\n"
    "static Float32 toDb(Float32 scalar) {const Float32 r = 1.0f - (scalar < 0 ? 0 : scalar > 1 ? 1 : scalar); return kMinDb * r * r;}\n"
    "static Float32 toScalar(Float32 db) {return db <= kMinDb ? 0.0f : db >= 0 ? 1.0f : 1.0f - sqrtf(db / kMinDb);}\n"
    "static Float32 gain(void) {return gVolume <= 0.0f ? 0.0f : powf(10.0f, toDb(gVolume) / 20.0f);}"
)

_NEW_CURVE_632D260 = (
    "static const Float32 kMinDb = YUDI_OUTPUT_VOLUME_MIN_DB;\n"
    "static Float32 toDb(Float32 scalar) {return yudi_output_volume_to_db(scalar);}\n"
    "static Float32 toScalar(Float32 db) {return yudi_output_db_to_scalar(db);}\n"
    "static Float32 gain(void) {return yudi_output_volume_gain(gVolume);}"
)

_OLD_CURVE_HEAD = (
    "static const Float32 kMinDb = SHENG_VOLUME_MIN_DB;\n"
    "static Float32 toDb(Float32 scalar) { return sheng_volume_to_db(scalar); }\n"
    "static Float32 toScalar(Float32 db) { return sheng_volume_to_scalar(db); }\n"
    "static Float32 gain(void) {\n"
    "    if (atomic_load_explicit(&gMuted, memory_order_acquire)) return 0.0f;\n"
    "    Float32 v = atomic_load(&gVolume);\n"
    "    return v <= 0 ? 0 : powf(10.0f, toDb(v) / 20.0f);\n"
    "}"
)

_NEW_CURVE_HEAD = (
    "static const Float32 kMinDb = YUDI_OUTPUT_VOLUME_MIN_DB;\n"
    "static Float32 toDb(Float32 scalar) { return yudi_output_volume_to_db(scalar); }\n"
    "static Float32 toScalar(Float32 db) { return yudi_output_db_to_scalar(db); }\n"
    "static Float32 gain(void) {\n"
    "    if (atomic_load_explicit(&gMuted, memory_order_acquire)) return 0.0f;\n"
    "    return yudi_output_volume_gain(atomic_load(&gVolume));\n"
    "}"
)

_OLD_TOS16_632D260 = (
    "static inline int16_t toS16(Float32 v) {v *= 32767.0f; return (int16_t)(v > 32767.0f ? 32767 : v < -32768.0f ? -32768 : v);}\n"
)

_OLD_GAIN_632D260 = "        const Float32 g = gain();"
_NEW_GAIN_632D260 = (
    "        const Float32 targetGain = gain();\n"
    "        static _Thread_local Float32 previousGain = -1.0f;\n"
    "        if (previousGain < 0.0f) previousGain = targetGain;\n"
    "        const Float32 startGain = previousGain;\n"
    "        previousGain = frames >= 480u ? targetGain : startGain + (targetGain - startGain) * (Float32)frames / 480.0f;"
)

_OLD_MIX_632D260 = (
    "        for (UInt32 i = 0; i < frames; ++i, ++t) {\n"
    "            int16_t *dst = gOut + 2 * (t % SHENG_AUDIO_RING_FRAMES);\n"
    "            dst[0] = toS16(dst[0] / 32767.0f + src[2 * i] * g);\n"
    "            dst[1] = toS16(dst[1] / 32767.0f + src[2 * i + 1] * g);\n"
    "        }"
)

_NEW_MIX_632D260 = (
    "        for (UInt32 i = 0; i < frames; ++i, ++t) {\n"
    "            int16_t *dst = gOut + 2 * (t % SHENG_AUDIO_RING_FRAMES);\n"
    "            const Float32 ramp = (Float32)(i + 1u) / 480.0f;\n"
    "            const Float32 g = ramp >= 1.0f ? targetGain : startGain + (targetGain - startGain) * ramp;\n"
    "            dst[0] = yudi_output_mix_float_s16(dst[0], src[2 * i], g);\n"
    "            dst[1] = yudi_output_mix_float_s16(dst[1], src[2 * i + 1], g);\n"
    "        }"
)

_OLD_MIX_HEAD = (
    "            const uint32_t seed=sheng_audio_hash((uint32_t)t ^ (uint32_t)(t>>32) ^ client);\n"
    "            dst[0]=sheng_audio_quantize(dst[0]/32767.0f+src[2*i]*g,seed,src[2*i]!=0 && g>0);\n"
    "            dst[1]=sheng_audio_quantize(dst[1]/32767.0f+src[2*i+1]*g,seed^0x9e3779b9u,src[2*i+1]!=0 && g>0);"
)

_NEW_MIX_HEAD = (
    "            dst[0] = yudi_output_mix_float_s16(dst[0], src[2 * i], g);\n"
    "            dst[1] = yudi_output_mix_float_s16(dst[1], src[2 * i + 1], g);"
)


def extract_macho_pagesize(body: bytes) -> int | None:
    """Return AMFI CodeDirectory page size (e.g. 16384 or 4096) for an arm64 Mach-O, or None."""
    if len(body) < 64 or body[:4] != b"\xcf\xfa\xed\xfe":
        return None
    ncmds = struct.unpack_from("<I", body, 16)[0]
    off = 32
    for _ in range(ncmds):
        if off + 8 > len(body):
            break
        cmd, cmdsize = struct.unpack_from("<II", body, off)
        if cmd == 0x1D and off + 16 <= len(body):
            doff, dsz = struct.unpack_from("<II", body, off + 8)
            sb = body[doff : doff + dsz]
            if len(sb) >= 12 and sb[:4] == b"\xfa\xde\x0c\xc0":
                nb = struct.unpack_from(">I", sb, 8)[0]
                for bi in range(nb):
                    btype, boff = struct.unpack_from(">II", sb, 12 + bi * 8)
                    if btype == 0 and boff + 40 <= len(sb):
                        return 1 << sb[boff + 39]
        off += cmdsize
    return 0


def transform_sheng_audio_plugin_source(src: str) -> str:
    """Patch ShengAudioPlugIn.c source in memory for yudi linear loudness & symmetric S16 mixing."""
    text = src.replace("\r\n", "\n")

    if '#include "ShengAudioVolume.h"' in text:
        text = text.replace('#include "ShengAudioVolume.h"', '#include "YudiOutputVolume.h"', 1)
    elif '#include "ShengAudioAbi.h"' in text:
        text = text.replace(
            '#include "ShengAudioAbi.h"',
            '#include "ShengAudioAbi.h"\n#include "YudiOutputVolume.h"',
            1,
        )
    else:
        raise AssertionError('ShengAudioPlugIn.c missing #include "ShengAudioAbi.h" anchor')

    if _OLD_CURVE_632D260 in text:
        text = text.replace(_OLD_CURVE_632D260, _NEW_CURVE_632D260, 1)
    elif _OLD_CURVE_HEAD in text:
        text = text.replace(_OLD_CURVE_HEAD, _NEW_CURVE_HEAD, 1)
    else:
        raise AssertionError("ShengAudioPlugIn.c missing expected volume curve anchor")

    if _OLD_GAIN_632D260 in text and _OLD_MIX_632D260 in text:
        text = text.replace(_OLD_TOS16_632D260, "", 1)
        text = text.replace(_OLD_GAIN_632D260, _NEW_GAIN_632D260, 1)
        text = text.replace(_OLD_MIX_632D260, _NEW_MIX_632D260, 1)
    elif _OLD_MIX_HEAD in text:
        text = text.replace(_OLD_MIX_HEAD, _NEW_MIX_HEAD, 1)
    else:
        raise AssertionError("ShengAudioPlugIn.c missing expected DoIOOperation mix anchor")

    return text


def build_yudi_audio_hal(
    sheng_dir: Path,
    out_dir: Path,
    target: str = "arm64e-apple-macos27.0",
    pagesize: int = 16384,
) -> dict[str, object]:
    if pagesize not in (4096, 16384):
        raise ValueError(f"pagesize must be 4096 or 16384, got {pagesize!r}")
    sheng_dir = sheng_dir.resolve()
    out_dir = out_dir.resolve()
    hal_dir = sheng_dir / "hal"
    plugin_src = hal_dir / "ShengAudioPlugIn.c"
    plist_src = hal_dir / "Info.plist"
    package_dir = sheng_dir / "kits" / "sheng" if (sheng_dir / "kits" / "sheng").is_dir() else sheng_dir / "package"

    if not plugin_src.is_file():
        raise FileNotFoundError(f"Missing {plugin_src}")
    if not plist_src.is_file():
        raise FileNotFoundError(f"Missing {plist_src}")
    if not (package_dir / "ShengAudioAbi.h").is_file():
        raise FileNotFoundError(f"Missing {package_dir / 'ShengAudioAbi.h'}")
    if not YUDI_OUTPUT_VOLUME_H.is_file():
        raise FileNotFoundError(f"Missing {YUDI_OUTPUT_VOLUME_H}")

    macos = "-apple-macos" in target
    mac_sdk = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
    sdk = mac_sdk if macos else subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()

    bundle = out_dir / "ShengAudio.driver"
    shutil.rmtree(bundle, ignore_errors=True)
    contents = bundle / "Contents" if macos else bundle
    (contents / "MacOS" if macos else bundle).mkdir(parents=True, exist_ok=True)
    executable = contents / "MacOS" / "ShengAudio" if macos else bundle / "ShengAudio"

    patched_src = transform_sheng_audio_plugin_source(plugin_src.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ca_headers = tmp_path / "CoreAudio"
        ca_headers.mkdir()
        for name in ("AudioServerPlugIn.h", "AudioHardwareBase.h", "AudioHardware.h"):
            (ca_headers / name).symlink_to(
                Path(mac_sdk) / "System/Library/Frameworks/CoreAudio.framework/Headers" / name
            )
        staged_hal = tmp_path / "hal"
        staged_hal.mkdir()
        for hdr in hal_dir.glob("*.h"):
            shutil.copy2(hdr, staged_hal / hdr.name)
        shutil.copy2(YUDI_OUTPUT_VOLUME_H, staged_hal / "YudiOutputVolume.h")
        staged_c = staged_hal / "ShengAudioPlugIn.c"
        staged_c.write_text(patched_src, encoding="utf-8")

        subprocess.run(
            [
                "xcrun", "clang",
                "-target", target,
                "-isysroot", sdk,
                "-I", str(tmp_path),
                "-I", str(staged_hal),
                "-I", str(package_dir),
                "-O2", "-g0",
                "-Wall", "-Wextra", "-Werror",
                "-bundle", "-fvisibility=hidden",
                "-framework", "CoreFoundation",
                "-framework", "IOKit",
                str(staged_c),
                "-o", str(executable),
            ],
            check=True,
        )

    if macos:
        info = plistlib.loads(plist_src.read_bytes())
        info["CFBundleSupportedPlatforms"] = ["MacOSX"]
        info.pop("MinimumOSVersion", None)
        m = re.search(r"macos([0-9.]+)", target)
        if m is None:
            raise ValueError(f"Cannot parse macOS version from target {target!r}")
        info["LSMinimumSystemVersion"] = m.group(1)
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    else:
        shutil.copy2(plist_src, bundle / "Info.plist")

    subprocess.run(
        [
            "codesign", "--force", "--sign", "-",
            "--pagesize", str(pagesize),
            "--identifier", "org.unixnu.sheng.audio",
            str(bundle),
        ],
        check=True,
    )
    subprocess.run(["codesign", "--verify", "--strict", str(bundle)], check=True)

    actual_pagesize = extract_macho_pagesize(executable.read_bytes())
    if actual_pagesize != pagesize:
        raise RuntimeError(
            f"ShengAudio.driver CodeDirectory pagesize={actual_pagesize}, expected {pagesize}"
        )

    detail = subprocess.run(
        ["codesign", "--display", "--verbose=4", str(bundle)],
        capture_output=True,
        text=True,
        check=True,
    ).stderr
    m = re.search(r"^CDHash=([0-9a-f]{40})$", detail, re.M)
    if m is None:
        raise RuntimeError(f"Unable to extract CDHash from codesign output:\n{detail}")
    cdhash = m.group(1)

    trust = {"cdhash": cdhash, "pagesize": pagesize}
    (out_dir / "trust.json").write_text(json.dumps(trust, indent=2) + "\n", encoding="utf-8")
    (out_dir / "extra-bundles.json").write_text("[]\n", encoding="utf-8")
    print(f"{bundle} CDHash {cdhash} pagesize={pagesize}")
    return trust


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sheng", type=Path, required=True, help="Read-only UniXNU-sheng repository root")
    ap.add_argument("--out", type=Path, required=True, help="Output directory for ShengAudio.driver and trust.json")
    ap.add_argument("--target", default="arm64e-apple-macos27.0", help="Clang target triple")
    ap.add_argument("--pagesize", type=int, choices=(4096, 16384), default=16384, help="AMFI CodeDirectory page size")
    args = ap.parse_args()
    build_yudi_audio_hal(args.sheng, args.out, target=args.target, pagesize=args.pagesize)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
