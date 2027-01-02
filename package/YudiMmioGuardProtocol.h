// SPDX-License-Identifier: BSD-2-Clause-Patent
// Lock-free SEQ_CST Dekker/refcount MMIO reader-gate & DISP_CC clock-gating drain protocol.
// Shared between package/YudiPanelEsd.cpp (kernel) and host multi-threaded ASan/UBSan tests.
#pragma once
#include <stdbool.h>
#include <stdint.h>

struct YudiMmioGateState {
    volatile uint32_t mmioReady;
    volatile uint32_t clocksGating;
    volatile uint32_t clocksGated;
    volatile uint32_t mmioUsers;
};

static inline bool yudi_mmio_gate_clocks_gated(const YudiMmioGateState *g) {
    return __atomic_load_n(&g->clocksGating, __ATOMIC_ACQUIRE) != 0u ||
           __atomic_load_n(&g->clocksGated, __ATOMIC_ACQUIRE) != 0u;
}

static inline bool yudi_mmio_gate_ready(const YudiMmioGateState *g) {
    return __atomic_load_n(&g->mmioReady, __ATOMIC_ACQUIRE) != 0u &&
           !yudi_mmio_gate_clocks_gated(g);
}

static inline bool yudi_mmio_gate_enter(YudiMmioGateState *g) {
    if (__atomic_load_n(&g->mmioReady, __ATOMIC_ACQUIRE) == 0u ||
        __atomic_load_n(&g->clocksGating, __ATOMIC_ACQUIRE) != 0u ||
        __atomic_load_n(&g->clocksGated, __ATOMIC_ACQUIRE) != 0u) {
        return false;
    }
    __atomic_fetch_add(&g->mmioUsers, 1u, __ATOMIC_SEQ_CST);
    if (__atomic_load_n(&g->mmioReady, __ATOMIC_SEQ_CST) == 0u ||
        __atomic_load_n(&g->clocksGating, __ATOMIC_SEQ_CST) != 0u ||
        __atomic_load_n(&g->clocksGated, __ATOMIC_SEQ_CST) != 0u) {
        __atomic_fetch_sub(&g->mmioUsers, 1u, __ATOMIC_SEQ_CST);
        return false;
    }
    return true;
}

// Clocks-only reader-gate for clamshell external DP (CTL_1 / INTF_0 / CTL_0 DMA2/3 detach):
// succeeds whenever DISP_CC clocks are live (clocksGating == 0 && clocksGated == 0), even if
// internal panel mmioReady == 0, while still participating in the exact same SEQ_CST Dekker
// mmioUsers drain before CBCR gating.
static inline bool yudi_mmio_gate_enter_clocks_only(YudiMmioGateState *g) {
    if (__atomic_load_n(&g->clocksGating, __ATOMIC_ACQUIRE) != 0u ||
        __atomic_load_n(&g->clocksGated, __ATOMIC_ACQUIRE) != 0u) {
        return false;
    }
    __atomic_fetch_add(&g->mmioUsers, 1u, __ATOMIC_SEQ_CST);
    if (__atomic_load_n(&g->clocksGating, __ATOMIC_SEQ_CST) != 0u ||
        __atomic_load_n(&g->clocksGated, __ATOMIC_SEQ_CST) != 0u) {
        __atomic_fetch_sub(&g->mmioUsers, 1u, __ATOMIC_SEQ_CST);
        return false;
    }
    return true;
}

static inline void yudi_mmio_gate_exit(YudiMmioGateState *g) {
    __atomic_fetch_sub(&g->mmioUsers, 1u, __ATOMIC_SEQ_CST);
}

// Writer side: assert clocksGating=1 with SEQ_CST and spin-drain active mmioUsers.
// Returns true if mmioUsers drained to 0 within maxPolls * delayUs (caller may gate CBCRs);
// returns false on timeout after rolling back clocksGating=0 (caller MUST abort CBCR gating).
template <typename DelayFn>
static inline bool yudi_mmio_gate_begin_clock_gate(YudiMmioGateState *g,
                                                   unsigned maxPolls,
                                                   unsigned delayUs,
                                                   DelayFn &&delayFn) {
    __atomic_store_n(&g->clocksGating, 1u, __ATOMIC_SEQ_CST);
    for (unsigned poll = 0; poll < maxPolls; ++poll) {
        if (__atomic_load_n(&g->mmioUsers, __ATOMIC_SEQ_CST) == 0u) {
            return true;
        }
        delayFn(delayUs);
    }
    if (__atomic_load_n(&g->mmioUsers, __ATOMIC_SEQ_CST) == 0u) {
        return true;
    }
    __atomic_store_n(&g->clocksGating, 0u, __ATOMIC_SEQ_CST);
    return false;
}

static inline void yudi_mmio_gate_end_clock_gate(YudiMmioGateState *g) {
    __atomic_store_n(&g->clocksGated, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&g->clocksGating, 0u, __ATOMIC_SEQ_CST);
}
