// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test for YudiHidSensorCore.h, YudiHidSensors.cpp, and YudiPanelRefresh.h.
#define YUDI_HID_SENSOR_HOST_TEST 1
#include "yudi_hid_sensor_host_stubs.h"
#include "YudiHidSensorCore.h"
#include "YudiPanelRefresh.h"

#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>

// Host stub globals
kmod_info_t g_kernel_kmod_info = {"com.yudi.test"};
std::atomic<int> gHostLiveObjects{0};
uint64_t gHostMachTime = 0x12345678ull;
static OSBoolean gBoolTrue(true);
OSBoolean *kOSBooleanTrue = &gBoolTrue;
int OSMetaClass::preModCalls = 0;
int OSMetaClass::postModCalls = 0;

// Simulated ThermalProbe + ShengBattery owners matching our exact kernel patch semantics
static volatile uint32_t gSimThermalStage = 0u;
static volatile int32_t gSimThermalNow[8] = {
    INT32_MIN, INT32_MIN, INT32_MIN, INT32_MIN, INT32_MIN, INT32_MIN, INT32_MIN, INT32_MIN
};

struct SimBattSnap {
    volatile uint32_t seq;
    volatile uint32_t valid_mask;
    volatile int32_t values[3];
};
static SimBattSnap gSimBattSnap = {};

static void sim_batt_clear(void) {
    const uint32_t s = __atomic_load_n(&gSimBattSnap.seq, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.seq, s + 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&gSimBattSnap.valid_mask, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.values[0], 0, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.values[1], 0, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.values[2], 0, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.seq, s + 2u, __ATOMIC_RELEASE);
}

static void sim_batt_update(uint32_t mask, int32_t temp_c100, int32_t curr_ma, int32_t volt_mv) {
    const uint32_t s = __atomic_load_n(&gSimBattSnap.seq, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.seq, s + 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&gSimBattSnap.values[0], temp_c100, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.values[1], curr_ma, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.values[2], volt_mv, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.valid_mask, mask, __ATOMIC_RELAXED);
    __atomic_store_n(&gSimBattSnap.seq, s + 2u, __ATOMIC_RELEASE);
}

// Include the REAL kernel service implementation directly (before defining weak_import hooks)!
#include "YudiHidSensors.cpp"

extern "C" {
bool yudi_thermal_read_hid_mc(unsigned group, int32_t *out_mc) {
    if (!out_mc || group >= 8u) return false;
    if (__atomic_load_n(&gSimThermalStage, __ATOMIC_ACQUIRE) != 2u) return false;
    const int32_t mc = __atomic_load_n(&gSimThermalNow[group], __ATOMIC_RELAXED);
    if (mc == INT32_MIN || mc <= -55000 || mc >= 150000) return false;
    *out_mc = mc;
    return true;
}

bool yudi_battery_read_hid(unsigned kind, int32_t *out_raw) {
    if (!out_raw || kind >= 3u) return false;
    const uint32_t s1 = __atomic_load_n(&gSimBattSnap.seq, __ATOMIC_ACQUIRE);
    if (s1 & 1u) return false;
    const uint32_t mask = __atomic_load_n(&gSimBattSnap.valid_mask, __ATOMIC_RELAXED);
    const int32_t val = __atomic_load_n(&gSimBattSnap.values[kind], __ATOMIC_RELAXED);
    if (((mask >> kind) & 1u) == 0u) return false;
    *out_raw = val;
    return true;
}

void yudi_hid_sensors_static_init(void) {}
}

static void test_fixed16_rounding(void) {
    // 41.250 C (41250 mC) -> 41.25 * 65536 = 2703360
    assert(yudi_hid_fixed16(41250, 1000) == 2703360);
    // Negative sub-zero temperature: -12.50 C (-1250 in 0.01 C) -> -12.5 * 65536 = -819200
    assert(yudi_hid_fixed16(-1250, 100) == -819200);
    // 32-bit signed discharge current: -1423 mA -> -1.423 A * 65536 = -93257.728 -> -93258
    const int32_t cur = yudi_hid_fixed16(-1423, 1000);
    assert(cur == -93258);
    assert(std::fabs((double)cur / 65536.0 - (-1.423)) < 0.0001);
    // Positive voltage: 8425 mV -> 8.425 V * 65536 = 552140.8 -> 552141
    const int32_t v = yudi_hid_fixed16(8425, 1000);
    assert(v == 552141);
    // Symmetric rounding: +0.5 -> +1, -0.5 -> -1
    assert(yudi_hid_fixed16(1, 2) == 32768);
    assert(yudi_hid_fixed16(-1, 2) == -32768);
    // Zero/invalid per_unit guard
    assert(yudi_hid_fixed16(100, 0) == 0);
    assert(yudi_hid_fixed16(100, -10) == 0);
}

static void test_panel_refresh_math(void) {
    // 8314 us period -> 120279 mHz (~120.28 Hz)
    assert(yudi_period_ns_to_mhz(8314000ull) == 120279u);
    assert(yudi_period_ns_to_mhz(8333333ull) == 120000u);
    assert(yudi_period_ns_to_mhz(16666667ull) == 60000u);
    // Out of bounds rejected
    assert(yudi_period_ns_to_mhz(0ull) == 0u);
    assert(yudi_period_ns_to_mhz(100000ull) == 0u);      // 10000 Hz > 240 Hz
    assert(yudi_period_ns_to_mhz(100000000ull) == 0u);   // 10 Hz < 24 Hz

    // Frames / elapsed_us
    assert(yudi_frames_us_to_mhz(120u, 1000000u) == 120000u);
    assert(yudi_frames_us_to_mhz(121u, 1005986u) == 120280u);
    assert(yudi_frames_us_to_mhz(0u, 1000000u) == 0u);
    assert(yudi_frames_us_to_mhz(10u, 1000000u) == 0u);  // 10 Hz < 24 Hz

    // Precedence: vblank -> legacy -> timing
    assert(yudi_resolve_panel_refresh_mhz(120280u, 120100u, 119950u) == 120280u);
    assert(yudi_resolve_panel_refresh_mhz(0u, 120100u, 119950u) == 120100u);
    assert(yudi_resolve_panel_refresh_mhz(0u, 0u, 119950u) == 119950u);
    assert(yudi_resolve_panel_refresh_mhz(5000u, 500000u, 0u) == 0u);

    // Hysteresis publish gate (prev==0 or |delta| >= 5 mHz)
    assert(yudi_panel_mhz_should_publish(0u, 120280u));
    assert(!yudi_panel_mhz_should_publish(120280u, 120284u));
    assert(!yudi_panel_mhz_should_publish(120280u, 120276u));
    assert(yudi_panel_mhz_should_publish(120280u, 120285u));
    assert(yudi_panel_mhz_should_publish(120280u, 120275u));
    assert(!yudi_panel_mhz_should_publish(120280u, 0u));

    // D4 regression: 64-IRQ VBlank span tracker must reject mid-span disarm pauses and epoch bumps
    const uint64_t frameNs = 8313934ull; // ~120.280 Hz
    YudiVblankSpan sp = {};
    uint64_t t = 1000000000ull;
    uint32_t ep = 1u;
    assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    for (unsigned i = 1; i < 64u; ++i) {
        t += frameNs;
        assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    }
    t += frameNs;
    assert(yudi_vblank_span_sample(&sp, t, ep) == 120280u);

    // Mid-span 60 ms disarm pause (without epoch bump) must restart span, never publish bogus ~110 Hz
    for (unsigned i = 0; i < 32u; ++i) {
        t += frameNs;
        assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    }
    t += 60000000ull; // 60 ms pause (> 50 ms frame max)
    assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    for (unsigned i = 1; i < 64u; ++i) {
        t += frameNs;
        assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    }
    t += frameNs;
    assert(yudi_vblank_span_sample(&sp, t, ep) == 120280u);

    // Mid-span 200 ms pause + epoch bump (vblankApplyHw(false) / suspend) must restart span cleanly
    for (unsigned i = 0; i < 30u; ++i) {
        t += frameNs;
        assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    }
    ++ep;
    t += 200000000ull;
    assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    for (unsigned i = 1; i < 64u; ++i) {
        t += frameNs;
        assert(yudi_vblank_span_sample(&sp, t, ep) == 0u);
    }
    t += frameNs;
    assert(yudi_vblank_span_sample(&sp, t, ep) == 120280u);
}

static void test_failed_start_stops_before_detach_no_leak(void) {
    const int liveBefore = gHostLiveObjects.load();
    IOService *provider = new IOService;
    provider->failNextStart = true;

    YudiHidSensorService *svc = new YudiHidSensorService;
    assert(svc->init());
    assert(svc->configure(kYudiHidSensors[0]));
    assert(!svc->publish(provider));
    assert(svc->startCalls == 1);
    assert(svc->stopCalls == 1);
    assert(svc->detachCalls == 1);
    assert(svc->lifecycleLog.size() == 4);
    assert(svc->lifecycleLog[0] == "attach");
    assert(svc->lifecycleLog[1] == "start");
    assert(svc->lifecycleLog[2] == "stop");
    assert(svc->lifecycleLog[3] == "detach");
    assert(provider->children.empty());

    svc->release();
    provider->release();
    assert(gHostLiveObjects.load() == liveBefore);
}

static void test_all_seven_sensors_and_stale_invalidation(void) {
    const int liveBefore = gHostLiveObjects.load();
    IOService *provider = new IOService;

    // Publish all 7 sensors and verify double-init guard
    yudi_hid_sensors_publish(provider);
    yudi_hid_sensors_publish(provider);
    assert(OSMetaClass::preModCalls == 1);
    assert(OSMetaClass::postModCalls == 1);
    assert(native_hid_sensor_stats[0] == 7u);
    assert(provider->children.size() == 7u);

    // Before thermal/battery data arrives, every sensor returns nullptr (empty_reads increments)
    for (size_t i = 0; i < 7u; ++i) {
        auto *svc = static_cast<YudiHidSensorService *>(provider->children[i]);
        assert(strcmp(svc->getProduct()->getCStringNoCopy(), kYudiHidSensors[i].product) == 0);
        assert(svc->getPrimaryUsagePage() == kYudiHidSensors[i].usage_page);
        assert(svc->getPrimaryUsage() == kYudiHidSensors[i].usage);
        assert(svc->copyEvent(kYudiHidSensors[i].event_type, nullptr, 0u) == nullptr);
    }
    assert(native_hid_sensor_stats[3] == 7u);

    // Thermal stage == 1 (mapped, not yet sampled) must still return nullptr
    gSimThermalStage = 1u;
    gSimThermalNow[0] = 40000;
    assert(static_cast<YudiHidSensorService *>(provider->children[0])->copyEvent(kYudiHidEventTypeTemp, nullptr, 0u) == nullptr);

    // Populate live thermal (stage == 2) + battery readings (including negative discharge current -1423 mA)
    gSimThermalStage = 2u;
    gSimThermalNow[0] = 41250; // eACC 41.25 C
    gSimThermalNow[1] = 48500; // pACC0 48.50 C
    gSimThermalNow[2] = 52000; // pACC1 52.00 C
    gSimThermalNow[4] = 44000; // GPU 44.00 C
    sim_batt_update(0x7u, 3050, -1423, 8425); // 30.50 C, -1.423 A, 8.425 V

    // Verify all 7 sensors return exact 16.16 fixed-point events and reject wrong event types
    for (size_t i = 0; i < 7u; ++i) {
        auto *svc = static_cast<YudiHidSensorService *>(provider->children[i]);
        const uint32_t wrongType = (kYudiHidSensors[i].event_type == kYudiHidEventTypeTemp)
            ? kYudiHidEventTypePower : kYudiHidEventTypeTemp;
        assert(svc->copyEvent(wrongType, nullptr, 0u) == nullptr);

        OSDictionary *wrongDict = new OSDictionary;
        OSNumber *wn = OSNumber::withNumber(wrongType, 32);
        wrongDict->setObject("EventType", wn);
        wn->release();
        assert(svc->copyMatchingEvent(wrongDict) == nullptr);
        wrongDict->release();

        OSDictionary *goodDict = new OSDictionary;
        OSNumber *gn = OSNumber::withNumber(kYudiHidSensors[i].event_type, 32);
        goodDict->setObject("EventType", gn);
        gn->release();
        IOHIDEvent *ev = svc->copyMatchingEvent(goodDict);
        goodDict->release();
        assert(ev != nullptr);
        assert(ev->kind == kYudiHidSensors[i].event_type);

        if (i == 0) assert(ev->tempLevel == yudi_hid_fixed16(41250, 1000));
        if (i == 1) assert(ev->tempLevel == yudi_hid_fixed16(48500, 1000));
        if (i == 2) assert(ev->tempLevel == yudi_hid_fixed16(52000, 1000));
        if (i == 3) assert(ev->tempLevel == yudi_hid_fixed16(44000, 1000));
        if (i == 4) assert(ev->tempLevel == yudi_hid_fixed16(3050, 100));
        if (i == 5) {
            assert(ev->powerType == kYudiHidPowerTypeCurrent);
            assert(ev->powerMeasurement == static_cast<int64_t>(yudi_hid_fixed16(-1423, 1000)));
        }
        if (i == 6) {
            assert(ev->powerType == kYudiHidPowerTypeVoltage);
            assert(ev->powerMeasurement == static_cast<int64_t>(yudi_hid_fixed16(8425, 1000)));
        }
        ev->release();
    }
    assert(native_hid_sensor_stats[1] == 5u);
    assert(native_hid_sensor_stats[2] == 2u);

    // Simulate ADSP disconnect: atomically invalidate all 3 battery sensors together
    sim_batt_clear();
    for (size_t i = 4; i < 7u; ++i) {
        auto *svc = static_cast<YudiHidSensorService *>(provider->children[i]);
        assert(svc->copyEvent(kYudiHidSensors[i].event_type, nullptr, 0u) == nullptr);
    }

    // Thermal sensor with THERMAL_NONE returns nullptr
    gSimThermalNow[4] = INT32_MIN;
    assert(static_cast<YudiHidSensorService *>(provider->children[3])->copyEvent(kYudiHidEventTypeTemp, nullptr, 0u) == nullptr);

    // Clean teardown: detach all children and release provider -> zero OSObject leaks!
    while (!provider->children.empty()) {
        IOService *child = provider->children.back();
        child->stop(provider);
        child->detach(provider);
    }
    provider->release();
    assert(gHostLiveObjects.load() == liveBefore);
}

int main(void) {
    test_fixed16_rounding();
    test_panel_refresh_math();
    test_failed_start_stops_before_detach_no_leak();
    test_all_seven_sensors_and_stale_invalidation();
    puts("PASS: yudi_hid_sensors_host_test");
    return 0;
}
