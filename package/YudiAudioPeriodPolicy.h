/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * YudiAudioPeriodPolicy.h - Freestanding AudioReach period & 64B Hexagon DMA alignment policy.
 *
 * Matches UniXNU-sheng PR #273:
 *   - macOS (XNU_TARGET_OS_OSX): 1 ms playback-only, 2 ms (96 frames, 192 B mono S16, 192 % 64 == 0)
 *     when mic capture (mode & 4) is enabled; inFlight=2, leadMs=6, inLeadMs=5.
 *   - Non-macOS (iOS/iPadOS): 10 ms period, inFlight=4, leadMs=300, inLeadMs=20.
 *   - Odd ms mic periods (96/288/480/672/864 B) break 64B Hexagon L2 cache-line alignment on
 *     mono S16 capture slots; unless audio-odd-mic-period=1 is explicitly set, round up to the
 *     next even ms (2..10 ms).
 */
#ifndef YUDI_AUDIO_PERIOD_POLICY_H
#define YUDI_AUDIO_PERIOD_POLICY_H

#include <stdbool.h>
#include <stdint.h>

#define YUDI_AUDIO_RATE            48000u
#define YUDI_AUDIO_FRAMES_PER_MS   (YUDI_AUDIO_RATE / 1000u)
#define YUDI_AUDIO_OUT_CHANNELS    2u
#define YUDI_AUDIO_IN_CHANNELS     1u
#define YUDI_AUDIO_SAMPLE_BYTES    2u
#define YUDI_AUDIO_DMA_ALIGN       64u

#define YUDI_AUDIO_MIN_PERIOD_MS   1u
#define YUDI_AUDIO_MAX_PERIOD_MS   10u
#define YUDI_AUDIO_MIN_INFLIGHT    2u
#define YUDI_AUDIO_MAX_INFLIGHT    6u
#define YUDI_AUDIO_MIN_LEAD_MS     2u
#define YUDI_AUDIO_MAX_LEAD_MS     300u
#define YUDI_AUDIO_MIN_IN_LEAD_MS  1u
#define YUDI_AUDIO_MAX_IN_LEAD_MS  100u

typedef struct {
    uint32_t period_ms;
    uint32_t period_frames;
    uint32_t period_bytes;
    uint32_t cap_bytes;
    uint32_t in_flight;
    uint32_t lead_ms;
    uint32_t lead_frames;
    uint32_t in_lead_ms;
    uint32_t in_lead_frames;
    int64_t  drift_limit;
    uint32_t self_test_periods;
    uint32_t odd_mic_rounded;
} YudiAudioTiming;

static inline void yudi_audio_compute_timing(
    bool is_osx,
    uint32_t mode,
    bool has_period_override,
    uint32_t req_period_ms,
    bool has_inflight_override,
    uint32_t req_inflight,
    bool has_lead_override,
    uint32_t req_lead_ms,
    bool has_in_lead_override,
    uint32_t req_in_lead_ms,
    bool allow_odd_mic_period,
    YudiAudioTiming *out)
{
    const bool mic_enabled = (mode & 4u) != 0u;
    uint32_t period_ms = is_osx ? (mic_enabled ? 2u : 1u) : 10u;
    uint32_t in_flight = is_osx ? 2u : 4u;
    uint32_t lead_ms   = is_osx ? 6u : 300u;
    uint32_t in_lead_ms = is_osx ? 5u : 20u;

    if (has_period_override)   period_ms = req_period_ms;
    if (has_inflight_override) in_flight = req_inflight;
    if (has_lead_override)     lead_ms = req_lead_ms;
    if (has_in_lead_override)  in_lead_ms = req_in_lead_ms;

    if (period_ms < YUDI_AUDIO_MIN_PERIOD_MS) period_ms = YUDI_AUDIO_MIN_PERIOD_MS;
    if (period_ms > YUDI_AUDIO_MAX_PERIOD_MS) period_ms = YUDI_AUDIO_MAX_PERIOD_MS;
    if (in_flight < YUDI_AUDIO_MIN_INFLIGHT)  in_flight = YUDI_AUDIO_MIN_INFLIGHT;
    if (in_flight > YUDI_AUDIO_MAX_INFLIGHT)  in_flight = YUDI_AUDIO_MAX_INFLIGHT;
    if (lead_ms < YUDI_AUDIO_MIN_LEAD_MS)     lead_ms = YUDI_AUDIO_MIN_LEAD_MS;
    if (lead_ms > YUDI_AUDIO_MAX_LEAD_MS)     lead_ms = YUDI_AUDIO_MAX_LEAD_MS;
    if (in_lead_ms < YUDI_AUDIO_MIN_IN_LEAD_MS) in_lead_ms = YUDI_AUDIO_MIN_IN_LEAD_MS;
    if (in_lead_ms > YUDI_AUDIO_MAX_IN_LEAD_MS) in_lead_ms = YUDI_AUDIO_MAX_IN_LEAD_MS;

    uint32_t rounded = 0u;
    if (mic_enabled && !allow_odd_mic_period) {
        const uint32_t raw_cap_bytes = period_ms * YUDI_AUDIO_FRAMES_PER_MS * YUDI_AUDIO_IN_CHANNELS * YUDI_AUDIO_SAMPLE_BYTES;
        if ((raw_cap_bytes % YUDI_AUDIO_DMA_ALIGN) != 0u) {
            period_ms = (period_ms < YUDI_AUDIO_MAX_PERIOD_MS) ? (period_ms + 1u) : YUDI_AUDIO_MAX_PERIOD_MS;
            rounded = 1u;
        }
    }

    const uint32_t period_frames = period_ms * YUDI_AUDIO_FRAMES_PER_MS;
    out->period_ms         = period_ms;
    out->period_frames     = period_frames;
    out->period_bytes      = period_frames * YUDI_AUDIO_OUT_CHANNELS * YUDI_AUDIO_SAMPLE_BYTES;
    out->cap_bytes         = period_frames * YUDI_AUDIO_IN_CHANNELS * YUDI_AUDIO_SAMPLE_BYTES;
    out->in_flight         = in_flight;
    out->lead_ms           = lead_ms;
    out->lead_frames       = lead_ms * YUDI_AUDIO_FRAMES_PER_MS;
    out->in_lead_ms        = in_lead_ms;
    out->in_lead_frames    = in_lead_ms * YUDI_AUDIO_FRAMES_PER_MS;
    out->drift_limit       = 3 * (int64_t)period_frames;
    out->self_test_periods = (period_ms < 10u) ? (400u / period_ms) : 60u;
    out->odd_mic_rounded   = rounded;
}

#endif /* YUDI_AUDIO_PERIOD_POLICY_H */
