// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C/C++ helpers for real hardware panel refresh rate in millihertz (mHz).
#ifndef YUDI_PANEL_REFRESH_H
#define YUDI_PANEL_REFRESH_H

#include <stdbool.h>
#include <stdint.h>

#define YUDI_PANEL_REFRESH_MIN_MHZ 24000u
#define YUDI_PANEL_REFRESH_MAX_MHZ 240000u
#define YUDI_PANEL_REFRESH_PUBLISH_DELTA_MHZ 5u

static inline bool yudi_panel_mhz_valid(uint32_t mhz) {
    return mhz >= YUDI_PANEL_REFRESH_MIN_MHZ && mhz <= YUDI_PANEL_REFRESH_MAX_MHZ;
}

static inline uint32_t yudi_period_ns_to_mhz(uint64_t period_ns) {
    if (period_ns == 0ull) return 0u;
    const uint64_t mhz = (1000000000000ull + (period_ns / 2ull)) / period_ns;
    if (mhz < YUDI_PANEL_REFRESH_MIN_MHZ || mhz > YUDI_PANEL_REFRESH_MAX_MHZ) return 0u;
    return (uint32_t)mhz;
}

static inline uint32_t yudi_frames_us_to_mhz(uint32_t frames, uint32_t elapsed_us) {
    if (frames == 0u || elapsed_us == 0u) return 0u;
    const uint64_t num = (uint64_t)frames * 1000000000ull + ((uint64_t)elapsed_us / 2ull);
    const uint64_t mhz = num / (uint64_t)elapsed_us;
    if (mhz < YUDI_PANEL_REFRESH_MIN_MHZ || mhz > YUDI_PANEL_REFRESH_MAX_MHZ) return 0u;
    return (uint32_t)mhz;
}

static inline uint32_t yudi_resolve_panel_refresh_mhz(uint32_t vblank_mhz, uint32_t legacy_mhz, uint32_t timing_mhz) {
    if (yudi_panel_mhz_valid(vblank_mhz)) return vblank_mhz;
    if (yudi_panel_mhz_valid(legacy_mhz)) return legacy_mhz;
    if (yudi_panel_mhz_valid(timing_mhz)) return timing_mhz;
    return 0u;
}

static inline bool yudi_panel_mhz_should_publish(uint32_t prev_mhz, uint32_t next_mhz) {
    if (!yudi_panel_mhz_valid(next_mhz)) return false;
    if (prev_mhz == 0u) return true;
    const uint32_t diff = next_mhz >= prev_mhz ? (next_mhz - prev_mhz) : (prev_mhz - next_mhz);
    return diff >= YUDI_PANEL_REFRESH_PUBLISH_DELTA_MHZ;
}

#define YUDI_VBLANK_SPAN_FRAMES 64u
#define YUDI_VBLANK_FRAME_MIN_NS 2000000ull   /* 500 Hz upper sanity bound */
#define YUDI_VBLANK_FRAME_MAX_NS 50000000ull  /* 20 Hz lower sanity bound */

typedef struct {
    uint64_t span_start_ns;
    uint64_t last_irq_ns;
    uint32_t span_count;
    uint32_t seen_epoch;
} YudiVblankSpan;

/* Update 64-IRQ VBlank span tracker (IRQ-context only). Restarts cleanly on epoch change
 * (disarm/suspend/fault) or any out-of-window inter-IRQ gap so pauses never poison mHz. */
static inline uint32_t yudi_vblank_span_sample(YudiVblankSpan *st, uint64_t now_ns, uint32_t epoch) {
    if (!st) return 0u;
    if (st->seen_epoch != epoch || st->span_start_ns == 0ull || now_ns <= st->last_irq_ns) {
        st->seen_epoch = epoch;
        st->span_start_ns = now_ns;
        st->last_irq_ns = now_ns;
        st->span_count = 0u;
        return 0u;
    }
    const uint64_t delta_ns = now_ns - st->last_irq_ns;
    st->last_irq_ns = now_ns;
    if (delta_ns < YUDI_VBLANK_FRAME_MIN_NS || delta_ns > YUDI_VBLANK_FRAME_MAX_NS) {
        st->span_start_ns = now_ns;
        st->span_count = 0u;
        return 0u;
    }
    if (++st->span_count >= YUDI_VBLANK_SPAN_FRAMES) {
        const uint64_t span_ns = now_ns - st->span_start_ns;
        const uint32_t mhz = yudi_period_ns_to_mhz(span_ns / YUDI_VBLANK_SPAN_FRAMES);
        st->span_start_ns = now_ns;
        st->span_count = 0u;
        return mhz;
    }
    return 0u;
}

#endif /* YUDI_PANEL_REFRESH_H */
