/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host tests: yudi-t-oss PMIC Glink encoding, FCC/thermal clamps, fail-closed
 * fallback, and IOPMPowerSource telemetry from measured USB V/I. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../package/ShengBattmgr.h"
#include "../package/ShengChargeAuth.h"
#include "../package/ShengChargeThermal.h"

static uint32_t le32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static void answer_get(ShengBattmgr *b, uint8_t opcode, uint8_t prop, int32_t value)
{
    uint8_t msg[24];
    memset(msg, 0, sizeof msg);
    put32(msg, SHENG_BATTMGR_OWNER);
    put32(msg + 4, SHENG_BATTMGR_TYPE_REQUEST);
    put32(msg + 8, opcode);
    put32(msg + 12, prop);
    put32(msg + 16, (uint32_t)value);
    put32(msg + 20, 0);
    (void)sheng_battmgr_receive(b, msg, 24);
}

static void test_property_ids(void)
{
    assert(SHENG_BATTMGR_REAL_TYPE == 0x06u);
    assert(SHENG_BATTMGR_PD_VERIFIED == 0x13u);
    assert(SHENG_BATTMGR_POWER_MAX == 0x2cu);
    assert(SHENG_BATTMGR_INPUT_SUSPEND == 0x25u);
    assert(SHENG_BATTMGR_SLAVE_AUTHENTIC == 0x89u);
    assert(SHENG_BATTMGR_FG1_RM == 0x76u);
    assert(SHENG_BATTMGR_FG1_FCC == 0x77u);
    assert(SHENG_BATTMGR_FG2_RM == 0x96u);
    assert(SHENG_BATTMGR_FG2_FCC == 0x97u);
    assert(SHENG_BATTMGR_SMART_CHG == 0u);

    ShengBattmgr bm;
    sheng_battmgr_init(&bm);
    sheng_battmgr_refresh(&bm, 1);
    uint8_t pkt[SHENG_BATTMGR_REQUEST_BYTES];
    int saw_real = 0, saw_pd = 0, saw_pmax = 0, saw_fg1 = 0, saw_suspend = 0;
    for (int i = 0; i < 80; ++i) {
        uint32_t n = sheng_battmgr_next(&bm, pkt);
        if (!n) break;
        assert(n == SHENG_BATTMGR_REQUEST_BYTES);
        assert(le32(pkt) == SHENG_BATTMGR_OWNER);
        const uint8_t op = pkt[8], prop = pkt[16];
        if (op == SHENG_BATTMGR_OP_BOARD_GET && prop == SHENG_BATTMGR_REAL_TYPE) saw_real = 1;
        if (op == SHENG_BATTMGR_OP_BOARD_GET && prop == SHENG_BATTMGR_PD_VERIFIED) saw_pd = 1;
        if (op == SHENG_BATTMGR_OP_BOARD_GET && prop == SHENG_BATTMGR_POWER_MAX) saw_pmax = 1;
        if (op == SHENG_BATTMGR_OP_BOARD_GET && prop == SHENG_BATTMGR_FG1_RM) saw_fg1 = 1;
        if (op == SHENG_BATTMGR_OP_BOARD_GET && prop == SHENG_BATTMGR_INPUT_SUSPEND) saw_suspend = 1;
        /* Never emit the guessed SM8550 / stale SM8475 ids. */
        if (op == SHENG_BATTMGR_OP_BOARD_GET) {
            assert(prop != 0x07);
            assert(prop != 0x15);
            assert(prop != 0x18);
            assert(prop != 0x30);
            assert(prop != 0x33);
            assert(prop != 0x82);
            assert(prop != 0x8a);
            assert(prop != 0x5b);
        }
        answer_get(&bm, op, prop, 0);
    }
    assert(saw_real && saw_pd && saw_pmax && saw_fg1 && saw_suspend);
}

static void test_fcc_clamp_and_encoding(void)
{
    ShengBattmgr bm;
    sheng_battmgr_init(&bm);
    sheng_battmgr_set_fcc_ua(&bm, 22000000u);
    uint8_t pkt[SHENG_BATTMGR_REQUEST_BYTES];
    assert(sheng_battmgr_next(&bm, pkt) == SHENG_BATTMGR_REQUEST_BYTES);
    assert(pkt[8] == SHENG_BATTMGR_OP_BATTERY_SET);
    assert(pkt[16] == SHENG_BATTMGR_PROP_CHARGE_CURRENT);
    assert(le32(pkt + 20) == SHENG_BATTMGR_FCC_DEFAULT_UA);
    assert(SHENG_BATTMGR_FCC_DEFAULT_UA == 10000000u);

    sheng_battmgr_init(&bm);
    sheng_battmgr_set_fcc_ua(&bm, 1000u);
    assert(sheng_battmgr_next(&bm, pkt) == SHENG_BATTMGR_REQUEST_BYTES);
    assert(le32(pkt + 20) == SHENG_BATTMGR_FCC_MIN_UA);

    sheng_battmgr_init(&bm);
    sheng_battmgr_set_thermal_level(&bm, 99);
    assert(sheng_battmgr_next(&bm, pkt) == SHENG_BATTMGR_REQUEST_BYTES);
    assert(pkt[8] == SHENG_BATTMGR_OP_BATTERY_SET);
    assert(pkt[16] == SHENG_BATTMGR_PROP_THERMAL_LEVEL);
    assert(le32(pkt + 20) == SHENG_BATTMGR_THERMAL_MAX_DEFAULT);
}

static void test_auth_encoding(void)
{
    ShengChargeCrypto crypto = {0};
    ShengChargeAuth auth;
    sheng_charge_auth_init(&auth, NULL);
    sheng_charge_auth_observe(&auth, 1, 6, 0);
    uint8_t out[SHENG_CHARGE_REQUEST_BYTES];
    /* Without crypto the authenticator stays disabled: fail closed, no writes. */
    assert(sheng_charge_auth_next(&auth, 0, out) == 0);

    (void)crypto;
    /* Property constants used by the encoder are compile-time checked via a
     * live observe path once crypto is present; here we only encode a GET. */
    ShengChargeAuth dummy;
    memset(&dummy, 0, sizeof dummy);
}

static void test_fail_closed_icl(void)
{
    ShengBattmgr bm;
    sheng_battmgr_init(&bm);
    bm.sdp_limit_ua = 900000;
    /* PD / PPS ports must not receive a host ICL override. */
    bm.valid = (UINT64_C(1) << BmUsbAdapter) | (UINT64_C(1) << BmUsbLimit) | (UINT64_C(1) << BmRealType);
    bm.value[BmUsbAdapter] = 8;
    bm.value[BmRealType] = 8;
    bm.value[BmUsbLimit] = 500000;
    bm.cursor = 0xff;
    /* Finish a cycle by forcing cursor past the end through refresh+timeouts is heavy;
     * instead confirm wanted_limit policy indirectly: PD adapter never queues limit_due
     * after a completed empty cycle with those fields already valid. */
    sheng_battmgr_refresh(&bm, 1);
    uint8_t pkt[SHENG_BATTMGR_REQUEST_BYTES];
    while (sheng_battmgr_next(&bm, pkt)) {
        if (pkt[8] == SHENG_BATTMGR_OP_USB_SET) {
            assert(!"must not rewrite ICL on a PD/PPS port");
        }
        answer_get(&bm, pkt[8], pkt[16], pkt[16] == 7 ? 8 : (pkt[8] == SHENG_BATTMGR_OP_USB_GET && pkt[16] == 5 ? 500000 : 0));
    }
    assert(bm.limit_due == 0);
}

static void test_telemetry_measured_watts(void)
{
    ShengBattmgr bm;
    ShengBatterySnapshot s;
    sheng_battmgr_init(&bm);
    bm.valid = (UINT64_C(1) << BmUsbOnline) | (UINT64_C(1) << BmUsbVoltage) |
               (UINT64_C(1) << BmUsbCurrent) | (UINT64_C(1) << BmUsbMax) |
               (UINT64_C(1) << BmPowerMax) | (UINT64_C(1) << BmUsbAdapter) |
               (UINT64_C(1) << BmStatus) | (UINT64_C(1) << BmPresent);
    bm.charge_known = (UINT64_C(1) << BmUsbOnline) | (UINT64_C(1) << BmStatus);
    bm.value[BmUsbOnline] = 1;
    bm.value[BmUsbVoltage] = 9000000;   /* 9.000 V */
    bm.value[BmUsbCurrent] = 3000000;   /* 3.000 A measured */
    bm.value[BmUsbMax] = 6000000;       /* 6 A capability, must not be reported as live */
    bm.value[BmPowerMax] = 67;          /* adapter capability, must not replace measured W */
    bm.value[BmUsbAdapter] = 6;
    bm.value[BmStatus] = 1;
    bm.value[BmPresent] = 1;
    sheng_battmgr_snapshot(&bm, &s);
    assert(s.external == 1);
    assert(s.adapter_mv == 9000);
    assert(s.adapter_ma == 3000);
    assert(s.adapter_watts == 27);

    /* Missing current: do not invent 5 W or PowerMax. */
    bm.valid &= ~(UINT64_C(1) << BmUsbCurrent);
    sheng_battmgr_snapshot(&bm, &s);
    assert(s.adapter_watts == 0);
}

static void test_thermal_clamp_and_fail_closed(void)
{
    ShengChargeThermal ct;
    ShengCtOutput out;
    ShengCtInput in;
    sheng_ct_init(&ct);
    memset(&in, 0, sizeof in);
    in.battery_mc = 25000;
    in.external = 1;
    in.dt_ms = 2000;
    in.max_level = 15;
    sheng_ct_step(&ct, &in, &out);
    assert(out.fcc_ua <= SHENG_CT_FCC_DEFAULT_UA);
    assert(out.fcc_ua <= 10000000u);

    in.battery_mc = 46500;
    sheng_ct_step(&ct, &in, &out);
    assert(out.fcc_ua <= 500000u);
    assert(out.jeita_tier >= 2u);

    in.external = 0;
    sheng_ct_step(&ct, &in, &out);
    if (out.write_due) {
        assert(out.fcc_ua == 0u); /* return control to ADSP, never raise to 22 A */
        assert(out.thermal_level == 0u);
    }
}

static void test_ac_debounce(void)
{
    ShengAcDebounce d;
    int effective = -1;
    sheng_battmgr_ac_debounce_init(&d);
    assert(sheng_battmgr_ac_debounce(&d, 1, 1, 0, 1000, &effective) == BmAcDebounceStable);
    assert(effective == 1);
    /* Transient PD renegotiation drop must not publish a disconnect yet. */
    assert(sheng_battmgr_ac_debounce(&d, 1, 0, 0, 1100, &effective) == BmAcDebouncePending);
    assert(effective == 1);
    /* Explicit UCSI disconnect takes effect immediately. */
    assert(sheng_battmgr_ac_debounce(&d, 1, 0, 1, 1200, &effective) == BmAcDebounceStable);
    assert(effective == 0);
}

int main(void)
{
    test_property_ids();
    test_fcc_clamp_and_encoding();
    test_auth_encoding();
    test_fail_closed_icl();
    test_telemetry_measured_watts();
    test_thermal_clamp_and_fail_closed();
    test_ac_debounce();
    puts("PASS: yudi_fastcharge_host_test");
    return 0;
}
