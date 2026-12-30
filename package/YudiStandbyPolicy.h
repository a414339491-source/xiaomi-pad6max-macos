/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Xiaomi Pad 6 Max 14 (yudi / SM8475) screen-off standby policy.
 *
 * This header is the single source of truth for idle poll intervals used while
 * native_legacy_panel_off != 0. It does not program SM8750/SM8550 registers and
 * does not enable platform-sleep. Full s2idle remains gated by platform-sleep=0
 * until ShengSleep stage=2 is proven on yudi hardware.
 *
 * Boot-arg:
 *   yudi-standby=1  (default) deeper screen-off poll coalescing
 *   yudi-standby=0  restore the v1.1.0 main intervals
 *
 * Wake safety:
 *   - Power/volume buttons stay at 100 ms so a short press still wakes promptly.
 *   - Wi-Fi keeps a 4 ms burst window after real frames so SSH/ARP stay usable.
 *   - Display standby wake remains event-driven via wait_awake / notify.
 *   - Keyboard hall/IRQ edges still break the idle sleep immediately.
 */
#ifndef YUDI_STANDBY_POLICY_H
#define YUDI_STANDBY_POLICY_H

#include <stdint.h>

#ifdef YUDI_STANDBY_WITH_BOOTARG
#include <pexpert/pexpert.h>
#endif

#ifdef __cplusplus
extern "C" {
#endif

enum {
    /* Legacy v1.1.0 main (origin/main 6d00bfc) screen-off cadences. */
    YUDI_SB_LEGACY_WIFI_IRQ_US        = 50000u,
    YUDI_SB_LEGACY_WIFI_IDLE_US       = 40000u,
    YUDI_SB_LEGACY_WIFI_BURST_US      = 4000u,
    YUDI_SB_LEGACY_CPUFREQ_MS         = 100u,
    YUDI_SB_LEGACY_GPU_DCVS_MS        = 200u,
    YUDI_SB_LEGACY_GPU_MAILBOX_MS     = 100u,
    YUDI_SB_LEGACY_ESD_ASLEEP_MS      = 250u,
    YUDI_SB_LEGACY_ESD_ENTER_MS       = 50u,
    YUDI_SB_LEGACY_TOUCH_MS           = 200u,
    YUDI_SB_LEGACY_KEYBOARD_MS        = 100u,
    YUDI_SB_LEGACY_BUTTONS_MS         = 100u,
    YUDI_SB_LEGACY_ADSP_MS            = 100u,
    YUDI_SB_LEGACY_ADSP_IDLE_TICK_NS  = 250000000u,
    YUDI_SB_LEGACY_BT_NS              = 50000000u,
    YUDI_SB_LEGACY_CDC_MS             = 250u,
    YUDI_SB_LEGACY_THERMAL_MS         = 1000u,
    YUDI_SB_LEGACY_TURNIP_MS          = 1000u,
    YUDI_SB_LEGACY_CHARGE_THERMAL_MS  = 2000u,
    YUDI_SB_LEGACY_SLPI_SENSOR_TICK   = 1u,

    /* Optimized screen-off cadences (yudi-standby=1). */
    YUDI_SB_OPT_WIFI_IRQ_US           = 100000u,
    YUDI_SB_OPT_WIFI_IDLE_US          = 100000u,
    YUDI_SB_OPT_WIFI_DEEP_US          = 200000u,
    YUDI_SB_OPT_WIFI_BURST_US         = 4000u,
    YUDI_SB_OPT_WIFI_DEEP_IDLE_MS     = 2000u,
    YUDI_SB_OPT_CPUFREQ_MS            = 250u,
    YUDI_SB_OPT_GPU_DCVS_MS           = 500u,
    YUDI_SB_OPT_GPU_MAILBOX_MS        = 250u,
    YUDI_SB_OPT_ESD_ASLEEP_MS         = 500u,
    YUDI_SB_OPT_ESD_ENTER_MS          = 50u,
    YUDI_SB_OPT_TOUCH_MS              = 500u,
    YUDI_SB_OPT_KEYBOARD_MS           = 200u,
    YUDI_SB_OPT_BUTTONS_MS            = 100u,
    YUDI_SB_OPT_ADSP_MS               = 250u,
    YUDI_SB_OPT_ADSP_IDLE_TICK_NS     = 1000000000u,
    YUDI_SB_OPT_BT_NS                 = 200000000u,
    YUDI_SB_OPT_CDC_MS                = 500u,
    YUDI_SB_OPT_THERMAL_MS            = 1000u,
    YUDI_SB_OPT_TURNIP_MS             = 5000u,
    YUDI_SB_OPT_CHARGE_THERMAL_MS     = 5000u,
    YUDI_SB_OPT_SLPI_SENSOR_TICK      = 0u
};

static inline uint32_t yudi_standby_pick_u32(int optimized, uint32_t legacy, uint32_t opt)
{
    return optimized ? opt : legacy;
}

#ifdef YUDI_STANDBY_WITH_BOOTARG
static inline int yudi_standby_optimized(void)
{
    static int cached = -1;
    if (cached < 0) {
        unsigned v = 1u;
        (void)PE_parse_boot_argn("yudi-standby", &v, sizeof v);
        cached = (v != 0u) ? 1 : 0;
    }
    return cached;
}
#endif

static inline uint32_t yudi_standby_wifi_idle_wait_us(int optimized, uint64_t idle_ms)
{
    if (idle_ms < 100ULL)
        return YUDI_SB_LEGACY_WIFI_BURST_US;
    if (!optimized)
        return YUDI_SB_LEGACY_WIFI_IDLE_US;
    if (idle_ms >= (uint64_t)YUDI_SB_OPT_WIFI_DEEP_IDLE_MS)
        return YUDI_SB_OPT_WIFI_DEEP_US;
    return YUDI_SB_OPT_WIFI_IDLE_US;
}

/* Convert a poll period to wakeups per second, scaled by 1000 (milli-Hz). */
static inline uint32_t yudi_standby_mhz_from_us(uint32_t period_us)
{
    if (period_us == 0u)
        return 0u;
    return (uint32_t)(1000000000ULL / (uint64_t)period_us);
}

static inline uint32_t yudi_standby_mhz_from_ms(uint32_t period_ms)
{
    if (period_ms == 0u)
        return 0u;
    return (uint32_t)(1000000ULL / (uint64_t)period_ms);
}

static inline uint32_t yudi_standby_mhz_from_ns(uint32_t period_ns)
{
    if (period_ns == 0u)
        return 0u;
    return (uint32_t)(1000000000000ULL / (uint64_t)period_ns);
}

/* Sum of steady-state screen-off kernel pollers, milli-Hz.
 * wifi_deep=1 uses the post-2s Wi-Fi idle cadence.
 * include_mailbox=1 counts the NativeAdreno mailbox poller.
 * include_charge=1 counts the charge-thermal controller (charger present).
 */
static inline uint32_t yudi_standby_total_mhz(int optimized, int wifi_deep,
                                             int include_mailbox, int include_charge)
{
    const uint32_t wifi_us = optimized
        ? (wifi_deep ? YUDI_SB_OPT_WIFI_DEEP_US : YUDI_SB_OPT_WIFI_IDLE_US)
        : YUDI_SB_LEGACY_WIFI_IDLE_US;
    uint32_t mhz = 0u;
    mhz += yudi_standby_mhz_from_us(wifi_us);
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_CPUFREQ_MS, YUDI_SB_OPT_CPUFREQ_MS));
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_GPU_DCVS_MS, YUDI_SB_OPT_GPU_DCVS_MS));
    if (include_mailbox)
        mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_GPU_MAILBOX_MS, YUDI_SB_OPT_GPU_MAILBOX_MS));
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_ESD_ASLEEP_MS, YUDI_SB_OPT_ESD_ASLEEP_MS));
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_TOUCH_MS, YUDI_SB_OPT_TOUCH_MS));
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_KEYBOARD_MS, YUDI_SB_OPT_KEYBOARD_MS));
    mhz += yudi_standby_mhz_from_ms(YUDI_SB_LEGACY_BUTTONS_MS); /* unchanged: wake latency */
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_ADSP_MS, YUDI_SB_OPT_ADSP_MS));
    mhz += yudi_standby_mhz_from_ns(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_BT_NS, YUDI_SB_OPT_BT_NS));
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_CDC_MS, YUDI_SB_OPT_CDC_MS));
    mhz += yudi_standby_mhz_from_ms(YUDI_SB_LEGACY_THERMAL_MS);
    mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_TURNIP_MS, YUDI_SB_OPT_TURNIP_MS));
    if (include_charge)
        mhz += yudi_standby_mhz_from_ms(yudi_standby_pick_u32(optimized, YUDI_SB_LEGACY_CHARGE_THERMAL_MS, YUDI_SB_OPT_CHARGE_THERMAL_MS));
    return mhz;
}

#ifdef __cplusplus
}
#endif

#endif /* YUDI_STANDBY_POLICY_H */
