#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for YudiOutputVolume.h, kernel -mgeneral-regs-only safety, and build_yudi_audio_hal.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import build_yudi_audio_hal  # noqa: E402

_FIXTURE_632D260 = (
    '#include "ShengAudioAbi.h"\r\n'
    "static const Float32 kMinDb = -36.0f;\r\n"
    "static Float32 toDb(Float32 scalar) {const Float32 r = 1.0f - (scalar < 0 ? 0 : scalar > 1 ? 1 : scalar); return kMinDb * r * r;}\r\n"
    "static Float32 toScalar(Float32 db) {return db <= kMinDb ? 0.0f : db >= 0 ? 1.0f : 1.0f - sqrtf(db / kMinDb);}\r\n"
    "static Float32 gain(void) {return gVolume <= 0.0f ? 0.0f : powf(10.0f, toDb(gVolume) / 20.0f);}\r\n"
    "        const Float32 g = gain();\r\n"
    "        for (UInt32 i = 0; i < frames; ++i, ++t) {\r\n"
    "            int16_t *dst = gOut + 2 * (t % SHENG_AUDIO_RING_FRAMES);\r\n"
    "            dst[0] = toS16(dst[0] / 32767.0f + src[2 * i] * g);\r\n"
    "            dst[1] = toS16(dst[1] / 32767.0f + src[2 * i + 1] * g);\r\n"
    "        }\r\n"
)


class TestYudiOutputVolume(unittest.TestCase):
    def test_host_c_volume_and_rounding_proof(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bin_path = Path(td) / "yudi_output_volume_host_test"
            cmd = [
                "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined",
                f"-I{REPO / 'package'}",
                str(REPO / "tests/yudi_output_volume_host_test.c"),
                "-lm",
                "-o", str(bin_path),
            ]
            built = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, f"Host C build failed:\n{built.stderr}")
            ran = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(ran.returncode, 0, f"Host C test failed:\n{ran.stdout}\n{ran.stderr}")
            self.assertIn("ALL 3 SUITES PASS", ran.stdout)

    def test_kernel_general_regs_only_compile_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            src = td_path / "kernel_gate.c"
            obj = td_path / "kernel_gate.o"
            src.write_text(
                '#include "YudiOutputVolume.h"\n'
                '#include "YudiSpeakerRoute.h"\n'
                '#include "YudiCs35l43.h"\n'
                "int kernel_gate(int pct, int16_t a, int16_t b, unsigned amp, unsigned deg) {\n"
                "    int32_t g = yudi_output_volume_percent_q15(pct);\n"
                "    int16_t s = yudi_output_scale_sample(a, g);\n"
                "    int16_t m = yudi_output_saturate_add_s16(s, b);\n"
                "    YCs35Step st[YUDI_CS35_MAX_STEPS];\n"
                "    unsigned n = ycs35_init_program_rot(st, amp, 12u, deg);\n"
                "    unsigned k = ycs35_slot_program(st, yudi_spk_slot_for_rotation(amp, deg));\n"
                "    return (int)m + (int)n + (int)k;\n"
                "}\n",
                encoding="utf-8",
            )
            cmd = [
                "clang", "-std=c11", "-DKERNEL=1", "-mgeneral-regs-only",
                "-Wall", "-Wextra", "-Werror",
                f"-I{REPO / 'package'}",
                "-c", str(src), "-o", str(obj),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Kernel -mgeneral-regs-only compile failed:\n{res.stderr}")
            self.assertTrue(obj.is_file())

    def test_transform_632d260_fixture_and_fail_fast(self) -> None:
        patched = build_yudi_audio_hal.transform_sheng_audio_plugin_source(_FIXTURE_632D260)
        self.assertIn('#include "YudiOutputVolume.h"', patched)
        self.assertIn("YUDI_OUTPUT_VOLUME_MIN_DB", patched)
        self.assertIn("yudi_output_volume_to_db(scalar)", patched)
        self.assertIn("yudi_output_db_to_scalar(db)", patched)
        self.assertIn("yudi_output_volume_gain(gVolume)", patched)
        self.assertIn("previousGain = frames >= 480u", patched)
        self.assertIn("yudi_output_mix_float_s16(dst[0], src[2 * i], g)", patched)
        self.assertIn("yudi_output_mix_float_s16(dst[1], src[2 * i + 1], g)", patched)
        self.assertNotIn("toS16(dst[0]", patched)

        with self.assertRaises(AssertionError):
            build_yudi_audio_hal.transform_sheng_audio_plugin_source("int unrelated = 1;\n")

    def test_build_real_16k_hal_against_upstream_head_and_632d260(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("xcrun clang and codesign require macOS")
        upstream = REPO.parent / "upstream" / "UniXNU-sheng"
        if not (upstream / "hal" / "ShengAudioPlugIn.c").is_file():
            self.skipTest(f"Optional sibling repo absent: {upstream}")

        # 1. Build against upstream HEAD (read-only!)
        with tempfile.TemporaryDirectory() as td:
            out_head = Path(td) / "out-head"
            trust = build_yudi_audio_hal.build_yudi_audio_hal(
                upstream, out_head, target="arm64e-apple-macos27.0", pagesize=16384
            )
            self.assertEqual(trust["pagesize"], 16384)
            self.assertEqual(len(str(trust["cdhash"])), 40)
            self.assertEqual(json.loads((out_head / "trust.json").read_text())["pagesize"], 16384)
            self.assertTrue((out_head / "ShengAudio.driver/Contents/MacOS/ShengAudio").is_file())
            subprocess.run(["codesign", "--verify", "--strict", str(out_head / "ShengAudio.driver")], check=True)

        # 2. Extract pinned 632d260 into a temporary directory and build 16K HAL against it
        chk = subprocess.run(
            ["git", "-C", str(upstream), "cat-file", "-e", "632d260:hal/ShengAudioPlugIn.c"],
            capture_output=True,
        )
        if chk.returncode == 0:
            with tempfile.TemporaryDirectory() as td:
                staged_632 = Path(td) / "sheng-632d260"
                (staged_632 / "hal").mkdir(parents=True)
                (staged_632 / "package").mkdir(parents=True)
                for rel in ("hal/ShengAudioPlugIn.c", "hal/Info.plist", "package/ShengAudioAbi.h"):
                    raw = subprocess.check_output(["git", "-C", str(upstream), "show", f"632d260:{rel}"])
                    (staged_632 / rel).write_bytes(raw)
                out_632 = Path(td) / "out-632"
                trust = build_yudi_audio_hal.build_yudi_audio_hal(
                    staged_632, out_632, target="arm64e-apple-macos27.0", pagesize=16384
                )
                self.assertEqual(trust["pagesize"], 16384)
                self.assertEqual(len(str(trust["cdhash"])), 40)
                subprocess.run(["codesign", "--verify", "--strict", str(out_632 / "ShengAudio.driver")], check=True)


if __name__ == "__main__":
    unittest.main()
