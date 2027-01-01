/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host unit test for #03 (YudiHeatLimit + YudiBatteryReserve) & #08 (ShengChargeThermal + ShengBattmgr smart-chg). */
#include <assert.h>
#include <stdio.h>
#include "../package/YudiHeatLimit.h"
#include "../package/YudiBatteryReserve.h"
#include "../package/ShengChargeThermal.h"
#include "../package/ShengBattmgr.h"

int main(void) {
    /* 1. YudiHeatLimit: 85 C ramp-down, coupled d1/d2, 105 C alarm, 82 C 4-tick hysteresis ramp-up, LPM caps */
    yudi_heat_limit_t s = {YUDI_HEAT_FULL, 0};
    yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, 84000);
    assert(s.pm == 1000u);
    yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, 85000);
    assert(s.pm == 950u);
    yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, 90000); /* +5 C far -> -150 pm */
    assert(s.pm == 800u);
    for (int i = 0; i < 3; ++i) {
        yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, 81000); /* < 82 C cool tick 1..3 */
        assert(s.pm == 800u);
    }
    yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, 81000); /* 4th cool tick -> +50 pm */
    assert(s.pm == 850u);
    yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, INT32_MIN); /* missing sensor is NOT cool */
    assert(s.pm == 850u && s.cool == 0u);
    yudi_heat_limit_next(&s, YUDI_HEAT_CPU_MC, 105000); /* alarm -> 0 */
    assert(s.pm == 0u);
    const int32_t mc[4] = {60000, 75000, 88000, 70000};
    assert(yudi_heat_limit_by(0, mc) == 60000);
    assert(yudi_heat_limit_by(1, mc) == 88000); /* d1 coupled to hotter d2 */
    assert(yudi_heat_limit_by(2, mc) == 88000);
    assert(yudi_heat_limit_by(3, mc) == 70000);
    assert(yudi_heat_limit_saver(0) == 1000u && yudi_heat_limit_saver(1) == 650u &&
           yudi_heat_limit_saver(2) == 600u && yudi_heat_limit_saver(3) == 450u);
    const uint32_t freqs[5] = {600, 1000, 1500, 2000, 3000};
    assert(yudi_heat_limit_top(freqs, 0, 4, 650u) == 2u); /* 1500 <= 1950 < 2000 */
    assert(yudi_heat_limit_top(freqs, 0, 4, 0u) == 0u);

    /* 2. YudiBatteryReserve: weak USB port net discharge -> settles 30 s -> warns at <=10%, emergency at <=2% & <3800mV */
    yudi_battery_reserve_t r = {0};
    yudi_battery_state_t b = {
        .online = true, .charging = true, .full = false,
        .percent = 10, .millivolts = 3750, .milliamperes = -400,
        .to_empty_min = 45, .to_full_min = -1
    };
    yudi_battery_view_t v = yudi_battery_reserve_next(&r, &b, 1000);
    assert(v.charging == false && v.external == true && v.warn == false && v.critical == false);
    v = yudi_battery_reserve_next(&r, &b, 31000); /* 30 s settled -> drops ExternalConnected & warns */
    assert(v.charging == false && v.external == false && v.warn == true && v.remaining_min == 45);
    b.percent = 2; b.millivolts = 3900; /* voltage still high -> not critical */
    v = yudi_battery_reserve_next(&r, &b, 32000);
    assert(v.critical == false);
    b.millivolts = 3700; /* <=2% and <3800mV -> critical! */
    v = yudi_battery_reserve_next(&r, &b, 33000);
    assert(v.critical == true);
    /* Reset on wake / ADSP stale (erhai 1675322): negotiating charger gets a fresh 30 s window */
    yudi_battery_reserve_reset(&r);
    assert(r.draining == false && r.drawn == false && r.since_ms == 0);
    v = yudi_battery_reserve_next(&r, &b, 40000);
    assert(v.external == true && v.critical == false);
    v = yudi_battery_reserve_next(&r, &b, 69999);
    assert(v.external == true && v.critical == false);
    v = yudi_battery_reserve_next(&r, &b, 70000);
    assert(v.external == false && v.critical == true);
    /* Offline <= 2% stays immediately critical even right after reset */
    yudi_battery_reserve_reset(&r);
    b.online = false;
    v = yudi_battery_reserve_next(&r, &b, 71000);
    assert(v.external == false && v.critical == true);
    b.online = true;
    b.milliamperes = 1500; b.percent = 50; /* real wall charger recovers immediately */
    v = yudi_battery_reserve_next(&r, &b, 72000);
    assert(v.charging == true && v.external == true && v.warn == false && v.critical == false);

    /* 3. ShengChargeThermal: cold (<15C / <10C / <5C) and hot (>=45C) JEITA backstops */
    ShengChargeThermal ct;
    ShengCtOutput out;
    sheng_ct_init(&ct);
    ShengCtInput in = {.battery_mc = 12000, .external = 1, .dt_ms = 2000, .max_level = 15};
    sheng_ct_step(&ct, &in, &out);
    assert(out.fcc_ua <= 3000000u);
    in.battery_mc = 4000;
    sheng_ct_step(&ct, &in, &out);
    assert(out.fcc_ua == 300000u);
    in.battery_mc = 46500;
    sheng_ct_step(&ct, &in, &out);
    assert(out.fcc_ua <= 500000u && out.jeita_tier >= 2u);

    /* 4. yudi-t-oss has no XM_PROP_SMART_CHG: charge-limit writes must fail closed. */
    ShengBattmgr bm;
    sheng_battmgr_init(&bm);
    bm.cycles_done = 1;
    sheng_battmgr_set_charge_limit(&bm, 80u);
    assert(bm.charge_limit_pct == 0);
    uint8_t pkt[SHENG_BATTMGR_REQUEST_BYTES];
    sheng_battmgr_refresh(&bm, 1);
    assert(sheng_battmgr_next(&bm, pkt) == SHENG_BATTMGR_REQUEST_BYTES);
    assert(pkt[8] != SHENG_BATTMGR_OP_BOARD_SET || pkt[16] != 0x5b);

    puts("PASS: yudi_thermal_battery_host_test (all 4 suites verified)");
    return 0;
}
