#!/usr/bin/env python3
"""ASan+UBSan and boundary tests for Audio macOS 2 ms mic period & 64B Hexagon DMA alignment."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestYudiAudioPeriodPolicy(unittest.TestCase):
    def test_period_policy_alignment_and_clamping_asan_ubsan(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-audio-policy-") as td:
            tdp = Path(td)
            harness = tdp / "audio_policy_test.c"
            harness.write_text(
                r'''
#include <assert.h>
#include <stdio.h>
#include "YudiAudioPeriodPolicy.h"

int main(void) {
    YudiAudioTiming t;

    /* 1. macOS playback-only (mode=1): 1 ms, 48 frames, 192 B, in_flight=2, lead=6ms, in_lead=5ms */
    yudi_audio_compute_timing(true, 1u, false, 0, false, 0, false, 0, false, 0, false, &t);
    assert(t.period_ms == 1u);
    assert(t.period_frames == 48u);
    assert(t.period_bytes == 192u);
    assert(t.in_flight == 2u);
    assert(t.lead_ms == 6u && t.lead_frames == 288u);
    assert(t.in_lead_ms == 5u && t.in_lead_frames == 240u);
    assert(t.odd_mic_rounded == 0u);
    assert(t.self_test_periods == 400u);

    /* 2. macOS mic-enabled (mode=5): 2 ms, 96 frames, 192 B mono capture (192 % 64 == 0) */
    yudi_audio_compute_timing(true, 5u, false, 0, false, 0, false, 0, false, 0, false, &t);
    assert(t.period_ms == 2u);
    assert(t.period_frames == 96u);
    assert(t.period_bytes == 384u);
    assert(t.cap_bytes == 192u && (t.cap_bytes % 64u) == 0u);
    assert(t.in_flight == 2u);
    assert(t.lead_ms == 6u && t.in_lead_ms == 5u);
    assert(t.self_test_periods == 200u);
    assert(t.odd_mic_rounded == 0u);

    /* 3. Non-macOS (iOS/iPadOS): 10 ms, 480 frames, in_flight=4, lead=300ms, in_lead=20ms */
    yudi_audio_compute_timing(false, 5u, false, 0, false, 0, false, 0, false, 0, false, &t);
    assert(t.period_ms == 10u);
    assert(t.period_frames == 480u);
    assert(t.cap_bytes == 960u && (t.cap_bytes % 64u) == 0u);
    assert(t.in_flight == 4u);
    assert(t.lead_ms == 300u && t.in_lead_ms == 20u);
    assert(t.self_test_periods == 60u);

    /* 4. Odd audio-period-ms (1,3,5,7,9) with mic enabled rounds up to even ms for 64B Hexagon alignment */
    const uint32_t odds[] = {1u, 3u, 5u, 7u, 9u};
    for (size_t i = 0; i < sizeof(odds) / sizeof(odds[0]); ++i) {
        yudi_audio_compute_timing(true, 4u, true, odds[i], false, 0, false, 0, false, 0, false, &t);
        assert(t.period_ms == odds[i] + 1u);
        assert(t.odd_mic_rounded == 1u);
        assert((t.cap_bytes % 64u) == 0u);

        /* Explicit opt-in audio-odd-mic-period=1 preserves odd ms */
        yudi_audio_compute_timing(true, 4u, true, odds[i], false, 0, false, 0, false, 0, true, &t);
        assert(t.period_ms == odds[i]);
        assert(t.odd_mic_rounded == 0u);
    }

    /* 5. Extreme clamping & DMA slot bounds across all combinations */
    yudi_audio_compute_timing(true, 5u, true, 0u, true, 0u, true, 0u, true, 0u, false, &t);
    assert(t.period_ms == 2u && t.in_flight == 2u && t.lead_ms == 2u && t.in_lead_ms == 1u);
    assert(8u * t.period_bytes <= 32768u && 8u * t.cap_bytes <= 32768u);

    yudi_audio_compute_timing(true, 5u, true, 999u, true, 99u, true, 999u, true, 999u, false, &t);
    assert(t.period_ms == 10u && t.in_flight == 6u && t.lead_ms == 300u && t.in_lead_ms == 100u);
    assert(8u * t.period_bytes <= 32768u && 8u * t.cap_bytes <= 32768u);

    puts("audio_policy_test: PASS");
    return 0;
}
''',
                encoding="utf-8",
            )
            exe = tdp / "audio_policy_test"
            subprocess.run(
                [
                    "clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{REPO / 'package'}", str(harness), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_audio_probe_wires_policy_and_preserves_smmu_guard(self) -> None:
        probe = (REPO / "package/YudiAudioProbe.cpp").read_text(encoding="utf-8")
        for sym in (
            '#include "YudiAudioPeriodPolicy.h"',
            "#include <kern/sched.h>",
            "#undef MAXPRI",
            'extern "C" kern_return_t kernel_thread_start_priority(thread_continue_t, void *, integer_t, thread_t *);',
            "c->in_lead_frames = gAudio.timing.in_lead_frames;",
            "BASEPRI_PREEMPT_HIGH",
            'PE_parse_boot_argn("audio-period-ms"',
            'PE_parse_boot_argn("audio-inflight"',
            'PE_parse_boot_argn("audio-lead-ms"',
            'PE_parse_boot_argn("audio-in-lead-ms"',
            'PE_parse_boot_argn("audio-odd-mic-period"',
            "static_assert((kCapOffset % 64u) == 0u",
            "0x1801u",
            "if (!gAudio.smmuApproved)",
        ):
            self.assertIn(sym, probe)


if __name__ == "__main__":
    unittest.main()
