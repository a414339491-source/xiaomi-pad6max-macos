/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* SM8475 (yudi) PMIC GLINK battery manager protocol codec (read-only). */
#include "YudiBattmgr.h"

typedef struct {
    uint8_t opcode;
    uint8_t property;
    uint8_t slow;
} YudiBattField;

/* Profile 0: Xiaomi Pad 6 Max 14 (yudi-t-oss) XM_PROP ids + dual gauge. */
static const YudiBattField kFieldsXiaomi[YBmFields] = {
    [YBmStatus] = {YUDI_BATTMGR_OP_BATTERY_GET, 0, 0},
    [YBmPresent] = {YUDI_BATTMGR_OP_BATTERY_GET, 2, 0},
    [YBmCapacity] = {YUDI_BATTMGR_OP_BATTERY_GET, 4, 0},
    [YBmVoltage] = {YUDI_BATTMGR_OP_BATTERY_GET, 7, 0},
    [YBmCurrent] = {YUDI_BATTMGR_OP_BATTERY_GET, 9, 0},
    [YBmTemperature] = {YUDI_BATTMGR_OP_BATTERY_GET, 13, 0},
    [YBmCharge] = {YUDI_BATTMGR_OP_BATTERY_GET, 15, 0},
    [YBmUsbOnline] = {YUDI_BATTMGR_OP_USB_GET, 0, 0},
    [YBmUsbType] = {YUDI_BATTMGR_OP_USB_GET, 6, 0},
    [YBmUsbVoltage] = {YUDI_BATTMGR_OP_USB_GET, 1, 0},
    [YBmUsbCurrent] = {YUDI_BATTMGR_OP_USB_GET, 3, 0},
    [YBmTimeToEmpty] = {YUDI_BATTMGR_OP_BATTERY_GET, 21, 0},
    [YBmTimeToFull] = {YUDI_BATTMGR_OP_BATTERY_GET, 20, 0},
    [YBmGauge1Remaining] = {YUDI_BATTMGR_OP_BOARD_GET, 0x76, 0},
    [YBmGauge1Full] = {YUDI_BATTMGR_OP_BOARD_GET, 0x77, 0},
    [YBmGauge2Remaining] = {YUDI_BATTMGR_OP_BOARD_GET, 0x96, 0},
    [YBmGauge2Full] = {YUDI_BATTMGR_OP_BOARD_GET, 0x97, 0},
    [YBmFull] = {YUDI_BATTMGR_OP_BATTERY_GET, 18, 1},
    [YBmDesign] = {YUDI_BATTMGR_OP_BATTERY_GET, 17, 1},
    [YBmCycles] = {YUDI_BATTMGR_OP_BATTERY_GET, 16, 1},
    [YBmUsbAdapter] = {YUDI_BATTMGR_OP_USB_GET, 7, 0},
    [YBmUsbLimit] = {YUDI_BATTMGR_OP_USB_GET, 5, 0},
    [YBmUsbMax] = {YUDI_BATTMGR_OP_USB_GET, 4, 0},
    [YBmChargeType] = {YUDI_BATTMGR_OP_BATTERY_GET, 3, 0},
    [YBmThermalLevel] = {YUDI_BATTMGR_OP_BATTERY_GET, 10, 0},
    [YBmChargeCurrent] = {YUDI_BATTMGR_OP_BATTERY_GET, 12, 0},
    [YBmRealType] = {YUDI_BATTMGR_OP_BOARD_GET, 0x06, 0},
    [YBmPowerMax] = {YUDI_BATTMGR_OP_BOARD_GET, 0x2c, 0},
};

/* Profile 1: Standard QTI SM8475 qti_battery_charger IDs (no BOARD_GET). */
static const YudiBattField kFieldsQti[YBmFields] = {
    [YBmStatus] = {YUDI_BATTMGR_OP_BATTERY_GET, 0, 0},
    [YBmPresent] = {YUDI_BATTMGR_OP_BATTERY_GET, 2, 0},
    [YBmCapacity] = {YUDI_BATTMGR_OP_BATTERY_GET, 4, 0},
    [YBmVoltage] = {YUDI_BATTMGR_OP_BATTERY_GET, 7, 0},
    [YBmCurrent] = {YUDI_BATTMGR_OP_BATTERY_GET, 9, 0},
    [YBmTemperature] = {YUDI_BATTMGR_OP_BATTERY_GET, 12, 0},
    [YBmCharge] = {YUDI_BATTMGR_OP_BATTERY_GET, 14, 0},
    [YBmUsbOnline] = {YUDI_BATTMGR_OP_USB_GET, 0, 0},
    [YBmUsbType] = {YUDI_BATTMGR_OP_USB_GET, 6, 0},
    [YBmUsbVoltage] = {YUDI_BATTMGR_OP_USB_GET, 1, 0},
    [YBmUsbCurrent] = {YUDI_BATTMGR_OP_USB_GET, 3, 0},
    [YBmTimeToEmpty] = {YUDI_BATTMGR_OP_BATTERY_GET, 20, 0},
    [YBmTimeToFull] = {YUDI_BATTMGR_OP_BATTERY_GET, 19, 0},
    [YBmGauge1Remaining] = {YUDI_BATTMGR_OP_BOARD_GET, 0x8a, 1},
    [YBmGauge1Full] = {YUDI_BATTMGR_OP_BOARD_GET, 0x8b, 1},
    [YBmGauge2Remaining] = {YUDI_BATTMGR_OP_BOARD_GET, 0xa6, 1},
    [YBmGauge2Full] = {YUDI_BATTMGR_OP_BOARD_GET, 0xa7, 1},
    [YBmFull] = {YUDI_BATTMGR_OP_BATTERY_GET, 17, 1},
    [YBmDesign] = {YUDI_BATTMGR_OP_BATTERY_GET, 16, 1},
    [YBmCycles] = {YUDI_BATTMGR_OP_BATTERY_GET, 15, 1},
    [YBmUsbAdapter] = {YUDI_BATTMGR_OP_USB_GET, 7, 0},
    [YBmUsbLimit] = {YUDI_BATTMGR_OP_USB_GET, 5, 0},
    [YBmUsbMax] = {YUDI_BATTMGR_OP_USB_GET, 4, 0},
    [YBmChargeType] = {YUDI_BATTMGR_OP_BATTERY_GET, 3, 0},
    [YBmThermalLevel] = {YUDI_BATTMGR_OP_BATTERY_GET, 10, 0},
    [YBmChargeCurrent] = {YUDI_BATTMGR_OP_BATTERY_GET, 11, 0},
    [YBmRealType] = {YUDI_BATTMGR_OP_BOARD_GET, 0x07, 1},
    [YBmPowerMax] = {YUDI_BATTMGR_OP_BOARD_GET, 0x33, 1},
};

#define YBM_NO_CYCLE 0xffu

static const YudiBattField *table(const YudiBattmgr *b)
{
    return b->profile == YudiBattProfileQti ? kFieldsQti : kFieldsXiaomi;
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static uint32_t le32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void header(uint8_t *out, uint32_t type, uint32_t opcode)
{
    put32(out + 0, YUDI_BATTMGR_OWNER);
    put32(out + 4, type);
    put32(out + 8, opcode);
}

void yudi_battmgr_init(YudiBattmgr *b, uint8_t profile)
{
    for (unsigned i = 0; i < sizeof(*b); ++i) ((uint8_t *)b)[i] = 0;
    b->profile = (profile == YudiBattProfileQti) ? YudiBattProfileQti : YudiBattProfileXiaomi;
    b->cursor = YBM_NO_CYCLE;
    b->last_timeout = -1;
}

uint32_t yudi_battmgr_enable_request(uint8_t out[YUDI_BATTMGR_ENABLE_BYTES])
{
    header(out, YUDI_BATTMGR_TYPE_NOTIFY, YUDI_BATTMGR_OP_REQUEST_NOTIFICATION);
    put32(out + 12, 0);   /* battery 0 */
    put32(out + 16, 0);   /* power state */
    put32(out + 20, 1);   /* low threshold % */
    put32(out + 24, 100); /* high threshold % */
    return YUDI_BATTMGR_ENABLE_BYTES;
}

static void skip_to_wanted(YudiBattmgr *b)
{
    const YudiBattField *f = table(b);
    while (b->cursor < YBmFields) {
        if (b->profile == YudiBattProfileQti && f[b->cursor].opcode == YUDI_BATTMGR_OP_BOARD_GET) {
            b->cursor++;
            continue;
        }
        if (f[b->cursor].slow && !b->slow_due) {
            b->cursor++;
            continue;
        }
        break;
    }
}

static void advance(YudiBattmgr *b)
{
    b->in_flight = 0;
    b->cursor++;
    skip_to_wanted(b);
}

void yudi_battmgr_refresh(YudiBattmgr *b, int slow)
{
    if (b->cursor != YBM_NO_CYCLE) {
        b->refresh_wanted = 1u + (slow != 0);
        return;
    }
    b->slow_due = (uint8_t)(slow || !(b->valid & (1u << YBmFull)));
    b->cursor = 0;
    b->fresh = 0;
    b->in_flight = 0;
    skip_to_wanted(b);
}

uint32_t yudi_battmgr_next(YudiBattmgr *b, uint8_t out[YUDI_BATTMGR_REQUEST_BYTES])
{
    if (b->in_flight || b->cursor == YBM_NO_CYCLE || b->cursor >= YBmFields) return 0;
    const YudiBattField *f = table(b);
    header(out, YUDI_BATTMGR_TYPE_REQUEST, f[b->cursor].opcode);
    put32(out + 12, 0);
    put32(out + 16, f[b->cursor].property);
    put32(out + 20, 0);
    b->in_flight = 1;
    return YUDI_BATTMGR_REQUEST_BYTES;
}

static int finish(YudiBattmgr *b)
{
    if (b->cursor < YBmFields) return 0;
    b->cursor = YBM_NO_CYCLE;
    b->in_flight = 0;
    b->cycles_done++;
    if (b->refresh_wanted) {
        const int slow = b->refresh_wanted > 1;
        b->refresh_wanted = 0;
        yudi_battmgr_refresh(b, slow);
    }
    return 1;
}

void yudi_battmgr_timeout(YudiBattmgr *b)
{
    if (!b->in_flight || b->cursor >= YBmFields) return;
    b->timeouts++;
    b->last_timeout = (int32_t)b->cursor;
    advance(b);
    finish(b);
}

int yudi_battmgr_receive(YudiBattmgr *b, const uint8_t *data, uint32_t length)
{
    if (!data || length < 12u) {
        b->ignored++;
        return YBmIgnored;
    }
    const uint32_t owner = le32(data + 0);
    const uint32_t opcode = le32(data + 8);
    if (owner != YUDI_BATTMGR_OWNER) {
        b->ignored++;
        return YBmIgnored;
    }
    if (opcode == YUDI_BATTMGR_OP_REQUEST_NOTIFICATION) {
        b->enabled = 1;
        b->responses++;
        return YBmEnabled;
    }
    if (opcode == YUDI_BATTMGR_OP_NOTIFICATION) {
        b->notifications++;
        yudi_battmgr_refresh(b, 0);
        return YBmNotified;
    }
    if (!b->in_flight || b->cursor >= YBmFields || length < 24u) {
        b->ignored++;
        return YBmIgnored;
    }
    const YudiBattField *f = table(b);
    const uint32_t prop = le32(data + 12);
    const int32_t val = (int32_t)le32(data + 16);
    const int32_t res = (int32_t)le32(data + 20);
    if (opcode != f[b->cursor].opcode || prop != f[b->cursor].property) {
        b->ignored++;
        return YBmIgnored;
    }
    b->responses++;
    if (res == 0) {
        b->value[b->cursor] = val;
        b->valid |= (1u << b->cursor);
        b->fresh |= (1u << b->cursor);
        if (b->cursor == YBmStatus || b->cursor == YBmUsbOnline)
            b->charge_known |= (1u << b->cursor);
    } else {
        b->errors++;
    }
    advance(b);
    return finish(b) ? YBmCycleDone : YBmAnswer;
}

static int has(const YudiBattmgr *b, unsigned f)
{
    return (int)((b->valid >> f) & 1u);
}

void yudi_battmgr_snapshot(const YudiBattmgr *b, YudiBatterySnapshot *s)
{
    for (unsigned i = 0; i < sizeof(*s); ++i) ((uint8_t *)s)[i] = 0;
    s->time_to_empty_min = -1;
    s->time_to_full_min = -1;
    s->present = has(b, YBmPresent) ? (b->value[YBmPresent] != 0) : 1;

    /* Capacity: prefer dual fuel-gauge sum when valid; fall back to standard capacity property. */
    if (has(b, YBmGauge1Remaining) && has(b, YBmGauge1Full) &&
        has(b, YBmGauge2Remaining) && has(b, YBmGauge2Full) &&
        b->value[YBmGauge1Full] > 0 && b->value[YBmGauge2Full] > 0) {
        const int64_t rem = (int64_t)b->value[YBmGauge1Remaining] + (int64_t)b->value[YBmGauge2Remaining];
        const int64_t full = (int64_t)b->value[YBmGauge1Full] + (int64_t)b->value[YBmGauge2Full];
        if (rem >= 0 && full > 0) {
            int pct = (int)((rem * 100 + full / 2) / full);
            if (pct < 0) pct = 0;
            if (pct > 100) pct = 100;
            s->percent = pct;
            s->raw_mah = (int)rem;
            s->full_mah = (int)full;
            s->charge_known = 1;
        }
    }
    if (!s->charge_known && has(b, YBmCapacity)) {
        int raw = b->value[YBmCapacity];
        /* Firmware reports hundredths of a percent (e.g. 8500 = 85%) or 0..100. */
        int pct = raw > 100 ? (raw + 50) / 100 : raw;
        if (pct < 0) pct = 0;
        if (pct > 100) pct = 100;
        s->percent = pct;
        s->charge_known = 1;
    }

    if (has(b, YBmVoltage) && b->value[YBmVoltage] > 0) {
        int v = b->value[YBmVoltage];
        s->voltage_mv = v > 100000 ? v / 1000 : v;
    }
    if (has(b, YBmCurrent)) {
        /* Qualcomm PMIC GLINK reports discharge positive (uA); Apple IOPMPowerSource wants charge positive (mA). */
        s->current_ma = -(b->value[YBmCurrent] / 1000);
    }
    if (has(b, YBmTemperature)) {
        int t = b->value[YBmTemperature];
        /* Xiaomi reports hundredths of deg C (e.g. 3120); QTI reports tenths of deg C (e.g. 312). */
        if (b->profile == YudiBattProfileQti && t > -400 && t < 1200) t *= 10;
        if (t > -2000 && t < 9000) {
            /* IOPMPowerSource Temperature is in centi-Kelvin? Wait: Apple uses 0.01 C * 100?
             * Upstream ShengBattery passes raw hundredths of deg C (e.g. 2850) matching ShengBattmgr. */
            s->temperature = t;
            s->temperature_valid = 1;
        }
    }
    if (has(b, YBmCharge) && b->value[YBmCharge] > 0 && !s->raw_mah)
        s->raw_mah = b->value[YBmCharge] / 1000;
    if (has(b, YBmFull) && b->value[YBmFull] > 0 && !s->full_mah)
        s->full_mah = b->value[YBmFull] / 1000;
    if (has(b, YBmDesign) && b->value[YBmDesign] > 0)
        s->design_mah = b->value[YBmDesign] / 1000;
    if (has(b, YBmCycles) && b->value[YBmCycles] >= 0)
        s->cycles = b->value[YBmCycles];
    if (has(b, YBmTimeToEmpty) && b->value[YBmTimeToEmpty] > 0 && b->value[YBmTimeToEmpty] < 86400 * 30)
        s->time_to_empty_min = b->value[YBmTimeToEmpty] / 60;
    if (has(b, YBmTimeToFull) && b->value[YBmTimeToFull] > 0 && b->value[YBmTimeToFull] < 86400 * 7)
        s->time_to_full_min = b->value[YBmTimeToFull] / 60;

    if (has(b, YBmUsbOnline)) {
        s->external = b->value[YBmUsbOnline] != 0;
        s->external_known = 1;
    }
    if (has(b, YBmStatus)) {
        /* Linux POWER_SUPPLY_STATUS: 1=CHARGING, 2=DISCHARGING, 3=NOT_CHARGING, 4=FULL */
        const int st = b->value[YBmStatus];
        s->status_known = 1;
        s->charging = (st == 1);
        s->fully_charged = (st == 4);
    }
    if (!s->external && s->external_known) {
        s->charging = 0;
        s->fully_charged = 0;
    }
    s->critical = (s->charge_known && s->percent <= 5 && !s->external);

    if (s->external) {
        /* kIOPSFamilyCodeUSBHost = 0xE0004001u, kIOPSFamilyCodeAC = 0xE0004002u */
        const int type = has(b, YBmUsbAdapter) ? b->value[YBmUsbAdapter]
                         : (has(b, YBmUsbType) ? b->value[YBmUsbType] : 0);
        s->adapter_family = (type >= 4) ? 0xE0004002u : 0xE0004001u;
        if (has(b, YBmUsbVoltage) && b->value[YBmUsbVoltage] > 0)
            s->adapter_mv = b->value[YBmUsbVoltage] / 1000;
        if (has(b, YBmUsbCurrent) && b->value[YBmUsbCurrent] > 0)
            s->adapter_ma = b->value[YBmUsbCurrent] / 1000;
        else if (has(b, YBmUsbMax) && b->value[YBmUsbMax] > 0)
            s->adapter_ma = b->value[YBmUsbMax] / 1000;
        if (s->adapter_mv > 0 && s->adapter_ma > 0)
            s->adapter_watts = (int)(((int64_t)s->adapter_mv * s->adapter_ma) / 1000000);
    }
}
