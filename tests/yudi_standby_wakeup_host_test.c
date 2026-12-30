/* Host-side quantitative wakeup model for yudi screen-off standby.
 * Compiles package/YudiStandbyPolicy.h and checks Before vs After milli-Hz totals.
 */
#include <assert.h>
#include <stdio.h>
#include "../package/YudiStandbyPolicy.h"

int main(void)
{
    /* Legacy idle Wi-Fi wait stays 40 ms after the 100 ms burst window. */
    assert(yudi_standby_wifi_idle_wait_us(0, 0) == 4000u);
    assert(yudi_standby_wifi_idle_wait_us(0, 150) == 40000u);
    assert(yudi_standby_wifi_idle_wait_us(0, 5000) == 40000u);

    /* Optimized: 4 ms burst, 100 ms idle, 200 ms after 2 s quiet. */
    assert(yudi_standby_wifi_idle_wait_us(1, 50) == 4000u);
    assert(yudi_standby_wifi_idle_wait_us(1, 150) == 100000u);
    assert(yudi_standby_wifi_idle_wait_us(1, 2000) == 200000u);

    /* Per-subsystem milli-Hz (1000 = 1 Hz). */
    assert(yudi_standby_mhz_from_us(YUDI_SB_LEGACY_WIFI_IDLE_US) == 25000u); /* 25 Hz */
    assert(yudi_standby_mhz_from_us(YUDI_SB_OPT_WIFI_DEEP_US) == 5000u);     /* 5 Hz */
    assert(yudi_standby_mhz_from_ms(YUDI_SB_LEGACY_CPUFREQ_MS) == 10000u);
    assert(yudi_standby_mhz_from_ms(YUDI_SB_OPT_CPUFREQ_MS) == 4000u);
    assert(yudi_standby_mhz_from_ms(YUDI_SB_LEGACY_BUTTONS_MS) ==
           yudi_standby_mhz_from_ms(YUDI_SB_OPT_BUTTONS_MS));

    /* Turnip default path: no NativeAdreno mailbox, charger absent, deep Wi-Fi idle. */
    const uint32_t before = yudi_standby_total_mhz(0, 1, 0, 0);
    const uint32_t after = yudi_standby_total_mhz(1, 1, 0, 0);
    assert(before > after);
    /* Exact modeled totals from the policy table (milli-Hz). */
    assert(before == 105000u); /* 105.0 Hz */
    assert(after == 42200u);   /* 42.2 Hz */

    const uint32_t drop = before - after;
    const uint32_t pct_x10 = (drop * 1000u) / before; /* 598 => 59.8% */
    assert(pct_x10 >= 590u);

    /* NativeAdreno mailbox fallback path still reduces wakeups. */
    const uint32_t before_mb = yudi_standby_total_mhz(0, 1, 1, 0);
    const uint32_t after_mb = yudi_standby_total_mhz(1, 1, 1, 0);
    assert(before_mb == 115000u);
    assert(after_mb == 46200u);

    printf("standby wakeup before=%.1f Hz after=%.1f Hz reduction=%.1f%%\n",
           before / 1000.0, after / 1000.0, (100.0 * drop) / before);
    return 0;
}
