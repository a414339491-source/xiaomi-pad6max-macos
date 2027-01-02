"""Board-level (yudi / SM8475) Xiaomi MiPPS 40W-67W fast charging & UCSI battery patches.

Upgrades yudi from read-only YudiBattery to full SharkyWoA-aligned ShengBattmgr + ShengChargeAuth
(dual-gauge HMAC-SHA256 auth + Xiaomi SVID 0x2717 MiPPS VDM auth over UCSI 1.2/2.0 DR_Swap with
3x retries, 3x PDO2 exponential backoff re-probes, 15s late FG1 retry, 500ms VDM5 digest settle,
and ICL PD/PPS guard) + ShengChargeThermal (official Xiaomi [MONITOR-BAT] + [SIC-BAT] incremental
PID FCC up to 22000 mA + pack JEITA safety backstop) + ShengBattery, with SM8475 refinements:
1. observeCable() accepts EITHER UCSI PD sink OR Xiaomi RealType 6..8 (PD / PD_DRP / PD_PPS).
2. Adaptive refresh cadence: 10 s while externally powered, 60 s on battery.
3. IOPMrootDomain AC state sync on first reading & AC edges so macOS engages battery power-saving
   policies immediately when unplugged instead of staying stuck in AC mode from boot.
4. Live IORegistry "XiaomiChargeStats" telemetry dictionary (UsbMv, UsbMa, AdapterWatts,
   ChargeCurrentMa, InputLimitMa, RealType, ThermalLevel, FccMa, AuthState, GaugeVerified,
   AdapterVerified, PdVerified, PowerMaxW, FastMode, QuickType, Cp1/Cp2, BatteryPowerMw) for
   cable-free Wi-Fi SSH monitoring of 40W-67W wall charging and 1.4W idle battery draw.
"""
from __future__ import annotations

from pathlib import Path

from . import apply_replacements

SHENG_BATTERY_YUDI_REPLS = [
    (
        '#include <IOKit/pwr_mgt/IOPMPowerSource.h>\n',
        '#include <IOKit/pwr_mgt/IOPMPowerSource.h>\n'
        '#include <libkern/c++/OSString.h>\n'
        '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
        '#include <IOKit/pwr_mgt/RootDomain.h>\n'
        '#endif\n'
        '#ifndef YUDI_STANDBY_WITH_BOOTARG\n'
        '#define YUDI_STANDBY_WITH_BOOTARG 1\n'
        '#endif\n'
        '#include "YudiStandbyPolicy.h"\n',
    ),
    (
        '#include "ShengChargeAuth.h"\n'
        '}',
        '#include "ShengChargeAuth.h"\n'
        '#include "ShengChargeThermal.h"\n'
        '#include "YudiBatteryReserve.h"\n'
        '}\n'
        'extern "C" volatile uint32_t native_legacy_panel_off __attribute__((weak_import));\n'
        'extern "C" {\n'
        'volatile int32_t yudi_charge_limit_pct_cfg = 100;\n'
        'volatile int32_t yudi_charge_bypass_cfg = 0;\n'
        'static volatile int32_t gYudiChargeCtrlDirty = 0;\n'
        'static volatile int32_t gYudiChargeLimitWanted = 0;\n'
        'static volatile int32_t gYudiChargeBypassWanted = 0;\n'
        'static volatile uint32_t gYudiPanReenableReq = 0;\n'
        'static IOInterruptEventSource *volatile gYudiChargeInbox = nullptr;\n'
        'uint32_t sheng_dp_altmode_start(uint8_t *) __attribute__((weak_import));\n'
        'uint32_t sheng_dp_altmode_receive(const uint8_t *, uint32_t, uint8_t *) __attribute__((weak_import));\n'
        'bool sheng_dp_altmode_is_acked(void) __attribute__((weak_import));\n'
        'void sheng_dp_altmode_note_sent(uint32_t) __attribute__((weak_import));\n'
        'void sheng_dp_altmode_reset_link(void) __attribute__((weak_import));\n'
        'bool sheng_dp_is_active(void) __attribute__((weak_import));\n'
        'void sheng_battery_pan_reenable(void) {\n'
        '    __atomic_store_n(&gYudiPanReenableReq, 1u, __ATOMIC_RELEASE);\n'
        '    IOInterruptEventSource *ev = __atomic_load_n(&gYudiChargeInbox, __ATOMIC_ACQUIRE);\n'
        '    if (ev) ev->interruptOccurred(nullptr, nullptr, 0);\n'
        '}\n'
        'void sheng_battery_set_charge_control(int limit_pct, int bypass) {\n'
        '    int lim = (limit_pct >= 60 && limit_pct <= 95) ? limit_pct : 0;\n'
        '    int bp = bypass ? 1 : 0;\n'
        '    __atomic_store_n(&gYudiChargeLimitWanted, lim, __ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gYudiChargeBypassWanted, bp, __ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&yudi_charge_limit_pct_cfg, lim ? lim : 100, __ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&yudi_charge_bypass_cfg, bp, __ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gYudiChargeCtrlDirty, 1, __ATOMIC_RELEASE);\n'
        '    IOInterruptEventSource *ev = __atomic_load_n(&gYudiChargeInbox, __ATOMIC_ACQUIRE);\n'
        '    if (ev) ev->interruptOccurred(nullptr, nullptr, 0);\n'
        '}\n'
        'struct YudiBattHidSnap {\n'
        '    volatile uint32_t seq;\n'
        '    volatile uint32_t valid_mask;\n'
        '    volatile int32_t values[3];\n'
        '};\n'
        'static YudiBattHidSnap gYudiBattHidSnap = {};\n'
        'static inline void yudi_battery_hid_clear(void) {\n'
        '    const uint32_t s = __atomic_load_n(&gYudiBattHidSnap.seq, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.seq, s + 1u, __ATOMIC_RELEASE);\n'
        '    __atomic_thread_fence(__ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.valid_mask, 0u, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.values[0], 0, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.values[1], 0, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.values[2], 0, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.seq, s + 2u, __ATOMIC_RELEASE);\n'
        '}\n'
        'static inline void yudi_battery_hid_update(uint32_t valid_mask, int32_t temp_c100, int32_t curr_ma, int32_t volt_mv) {\n'
        '    const uint32_t s = __atomic_load_n(&gYudiBattHidSnap.seq, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.seq, s + 1u, __ATOMIC_RELEASE);\n'
        '    __atomic_thread_fence(__ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.values[0], temp_c100, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.values[1], curr_ma, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.values[2], volt_mv, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.valid_mask, valid_mask, __ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gYudiBattHidSnap.seq, s + 2u, __ATOMIC_RELEASE);\n'
        '}\n'
        'bool yudi_battery_read_hid(unsigned kind, int32_t *out_raw) {\n'
        '    if (!out_raw || kind >= 3u) return false;\n'
        '    for (unsigned tries = 0; tries < 8u; ++tries) {\n'
        '        const uint32_t s1 = __atomic_load_n(&gYudiBattHidSnap.seq, __ATOMIC_ACQUIRE);\n'
        '        if (s1 & 1u) continue;\n'
        '        const uint32_t mask = __atomic_load_n(&gYudiBattHidSnap.valid_mask, __ATOMIC_RELAXED);\n'
        '        const int32_t val = __atomic_load_n(&gYudiBattHidSnap.values[kind], __ATOMIC_RELAXED);\n'
        '        __atomic_thread_fence(__ATOMIC_ACQUIRE);\n'
        '        const uint32_t s2 = __atomic_load_n(&gYudiBattHidSnap.seq, __ATOMIC_RELAXED);\n'
        '        if (s1 == s2) {\n'
        '            if (((mask >> kind) & 1u) == 0u) return false;\n'
        '            *out_raw = val;\n'
        '            return true;\n'
        '        }\n'
        '    }\n'
        '    return false;\n'
        '}\n'
        '}',
    ),
    (
        'constexpr uint32_t kRequestMs = 2000, kRefreshMs = 60000, kSlowEvery = 10, kRing = 16, kMessage = 560;',
        'constexpr uint32_t kRequestMs = 2000, kRefreshMs = 60000, kRefreshChgMs = 10000, kSlowEvery = 10, kRing = 16, kMessage = 560;',
    ),
    (
        '    bool ucsiPending = false;',
        '    bool ucsiPending = false;\n'
        '    yudi_battery_reserve_t reserve = {};\n'
        '    bool toldExternal = true, toldCritical = false;\n'
        '    ShengChargeThermal chargeThermal = {};\n'
        '    uint64_t ctLastMs = 0;\n'
        '    int lastKnownPct = 80;\n'
        '    int chargeLimitPct = 0;\n'
        '    bool chargeBypass = false;\n'
        '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
        '    int rootAcSent = -1;\n'
        '    IONotifier *sleepNotifier = nullptr;\n'
        '    volatile uint32_t wakePending = 0;\n'
        '    static IOReturn sleepWake(void *target, void *, natural_t message, IOService *, void *, vm_size_t) {\n'
        '        ShengBattery *self = static_cast<ShengBattery *>(target);\n'
        '        if (self && self->inbox && message == kIOMessageSystemHasPoweredOn) {\n'
        '            __atomic_store_n(&self->wakePending, 1u, __ATOMIC_RELEASE);\n'
        '            self->inbox->interruptOccurred(nullptr, nullptr, 0);\n'
        '        }\n'
        '        return kIOReturnSuccess;\n'
        '    }\n'
        '    void ensureSleepInterest() {\n'
        '        if (!sleepNotifier && IOService::getPMRootDomain())\n'
        '            sleepNotifier = registerSleepWakeInterest(&ShengBattery::sleepWake, this, nullptr);\n'
        '    }\n'
        '#endif\n'
        '    void syncChargeLimitControl() {\n'
        '        uint32_t eff = 0u;\n'
        '        if (chargeBypass && lastKnownPct >= 20) {\n'
        '            int p = lastKnownPct;\n'
        '            if (p < (int)SHENG_BATTMGR_CHARGE_LIMIT_MIN) p = (int)SHENG_BATTMGR_CHARGE_LIMIT_MIN;\n'
        '            if (p > (int)SHENG_BATTMGR_CHARGE_LIMIT_MAX) p = (int)SHENG_BATTMGR_CHARGE_LIMIT_MAX;\n'
        '            eff = (uint32_t)p;\n'
        '        } else if (chargeLimitPct >= (int)SHENG_BATTMGR_CHARGE_LIMIT_MIN && chargeLimitPct <= (int)SHENG_BATTMGR_CHARGE_LIMIT_MAX) {\n'
        '            eff = (uint32_t)chargeLimitPct;\n'
        '        }\n'
        '        sheng_battmgr_set_charge_limit(&bm, eff);\n'
        '    }',
    ),
    (
        '        if (auth.pending || bm.in_flight || bm.limit_in_flight || bm.keyboard_in_flight >= 0) return;',
        '        if (auth.pending || sheng_battmgr_busy(&bm)) return;',
    ),
    (
        '        if (s.external_known) {\n'
        '            setExternalConnected(s.external);\n'
        '            setExternalChargeCapable(s.external);\n'
        '            // macOS powerd reads AppleRawExternalConnected to decide whether displayed capacity may rise while charging.\n'
        '            flag("AppleRawExternalConnected", s.external);\n'
        '        }\n'
        '        if (s.external_known && s.status_known) setIsCharging(s.charging);\n'
        '        setAtCriticalLevel(s.critical);\n'
        '        setCurrentCapacity((unsigned)s.percent);\n'
        '        setMaxCapacity(100);\n'
        '        setVoltage((unsigned)(s.voltage_mv > 0 ? s.voltage_mv : 0));\n'
        '        setAmperage(s.current_ma);\n'
        '        if (s.cycles > 0) setCycleCount((unsigned)s.cycles);\n'
        '        setTimeRemaining(s.charging ? (s.time_to_full_min >= 0 ? s.time_to_full_min : 0xffff)\n'
        '                                    : (s.time_to_empty_min >= 0 ? s.time_to_empty_min : 0xffff));',
        '        const yudi_battery_state_t bstate = {\n'
        '            s.external != 0, s.charging != 0, s.fully_charged != 0,\n'
        '            s.percent, s.voltage_mv, s.current_ma, s.time_to_empty_min, s.time_to_full_min\n'
        '        };\n'
        '        const bool bknown = s.present && s.charge_known && s.external_known && s.status_known;\n'
        '        yudi_battery_view_t bview = {s.external != 0, s.charging != 0, false, false, YUDI_BATTERY_UNKNOWN_MIN};\n'
        '        if (bknown) bview = yudi_battery_reserve_next(&reserve, &bstate, chargeNowMs());\n'
        '        if (s.charge_known) {\n'
        '            lastKnownPct = s.percent;\n'
        '            if (chargeBypass && s.percent < 20) {\n'
        '                chargeBypass = false;\n'
        '                __atomic_store_n(&yudi_charge_bypass_cfg, 0, __ATOMIC_RELEASE);\n'
        '                syncChargeLimitControl();\n'
        '            }\n'
        '        }\n'
        '        if (s.external_known) {\n'
        '            setExternalConnected(bview.external);\n'
        '            setExternalChargeCapable(s.external);\n'
        '            flag("AppleRawExternalConnected", bview.external);\n'
        '        }\n'
        '        if (s.external_known && s.status_known) setIsCharging(bview.charging);\n'
        '        setAtWarnLevel(bview.warn);\n'
        '        setAtCriticalLevel(bview.critical);\n'
        '        setCurrentCapacity((unsigned)s.percent);\n'
        '        setMaxCapacity(100);\n'
        '        setVoltage((unsigned)(s.voltage_mv > 0 ? s.voltage_mv : 0));\n'
        '        setAmperage(s.current_ma);\n'
        '        if (s.cycles > 0) setCycleCount((unsigned)s.cycles);\n'
        '        setTimeRemaining(bview.remaining_min);\n'
        '        if (OSDictionary *cd = OSDictionary::withCapacity(1)) {\n'
        '            if (OSNumber *z = OSNumber::withNumber(0ull, 64)) {\n'
        '                cd->setObject("NotChargingReason", z); z->release();\n'
        '            }\n'
        '            if (const OSSymbol *ck = OSSymbol::withCString("ChargerData")) { setPSProperty(ck, cd); ck->release(); }\n'
        '            cd->release();\n'
        '        }\n'
        '        if (bview.external != toldExternal || bview.critical != toldCritical) {\n'
        '            IOLog("[YUDI-BATT] %d%% %dmA %dmV: %s%s\\n", s.percent, s.current_ma, s.voltage_mv,\n'
        '                  bview.external ? "external" : (s.external ? "weak-source-draining" : "battery"),\n'
        '                  bview.critical ? " CRITICAL-EMERGENCY" : "");\n'
        '            toldExternal = bview.external;\n'
        '            toldCritical = bview.critical;\n'
        '        }\n'
        '        if (bview.critical) {\n'
        '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
        '            if (IOPMrootDomain *root = IOService::getPMRootDomain()) root->receivePowerNotification(kIOPMPowerEmergency);\n'
        '#endif\n'
        '        }',
    ),
    (
        '        const int connected = ((status >> 19) & 1) && !usbDisconnected;\n'
        '        const int pd_sink = ((status >> 16) & 7) == 3 && !((status >> 20) & 1);\n'
        '        sheng_charge_auth_observe(&auth, connected, pd_sink ? 6 : 5, now);',
        '        const int connected = ((status >> 19) & 1) && !usbDisconnected;\n'
        '        const int pd_sink = ((status >> 16) & 7) == 3 && !((status >> 20) & 1);\n'
        '        const int real_type = ((bm.valid >> BmRealType) & 1ull) ? bm.value[BmRealType] : 0;\n'
        '        const int xm_pd = ((bm.valid >> BmUsbOnline) & 1ull) && bm.value[BmUsbOnline] != 0 &&\n'
        '                          real_type >= 6 && real_type <= 8;\n'
        '        sheng_charge_auth_observe(&auth, connected, (pd_sink || xm_pd) ? 6 : 5, now);',
    ),
    (
        '        recordRaw();\n'
        '        if (!published && !s.charge_known) return;',
        '        recordRaw();\n'
        '        if (wasUp && s.present) {\n'
        '            uint32_t hidMask = 0u;\n'
        '            if (s.temperature_valid != 0) hidMask |= (1u << 0);\n'
        '            if (((bm.valid >> BmCurrent) & 1ull) != 0) hidMask |= (1u << 1);\n'
        '            if (((bm.valid >> BmVoltage) & 1ull) != 0 && s.voltage_mv > 0) hidMask |= (1u << 2);\n'
        '            yudi_battery_hid_update(hidMask, (int32_t)s.temperature, (int32_t)s.current_ma, (int32_t)s.voltage_mv);\n'
        '        } else {\n'
        '            yudi_battery_hid_clear();\n'
        '        }\n'
        '        if (OSDictionary *xm = OSDictionary::withCapacity(24)) {\n'
        '            auto putI32 = [&](const char *k, int64_t v) {\n'
        '                if (OSNumber *n = OSNumber::withNumber((unsigned long long)v, 64)) {\n'
        '                    xm->setObject(k, n); n->release();\n'
        '                }\n'
        '            };\n'
        '            putI32("UsbOnline", native_charger_stats[0]);\n'
        '            putI32("UsbType", native_charger_stats[1]);\n'
        '            putI32("RealType", native_charger_stats[3]);\n'
        '            putI32("InputLimitMa", native_charger_stats[4]);\n'
        '            putI32("UsbMaxMa", native_charger_stats[5]);\n'
        '            putI32("UsbMv", native_charger_stats[6]);\n'
        '            putI32("UsbMa", native_charger_stats[7]);\n'
        '            putI32("ThermalLevel", native_charger_stats[10]);\n'
        '            putI32("ThermalLevelMax", ((bm.valid >> BmThermalLevelMax) & 1ull) ? bm.value[BmThermalLevelMax] : -1);\n'
        '            putI32("ChargeCurrentMa", native_charger_stats[11]);\n'
        '            putI32("AdapterWatts", s.external ? s.adapter_watts : 0);\n'
        '            putI32("AuthFlags", native_charger_stats[13]);\n'
        '            putI32("AuthState", (int64_t)auth.state);\n'
        '            putI32("AuthResult", (int64_t)auth.result);\n'
        '            putI32("GaugeVerified", (int64_t)auth.gauge_verified);\n'
        '            putI32("AdapterVerified", (int64_t)auth.adapter_verified);\n'
        '            putI32("PdVerified", ((bm.valid >> BmPdVerified) & 1ull) ? bm.value[BmPdVerified] : -1);\n'
        '            putI32("FccMa", (int64_t)(chargeThermal.applied_fcc_ua / 1000u));\n'
        '            putI32("BatteryPowerMw", ((int64_t)s.voltage_mv * (int64_t)s.current_ma) / 1000);\n'
        '            auto diagAt = [&](unsigned idx) -> int64_t {\n'
        '                return ((auth.diagnostic_valid >> idx) & 1u) ? (int64_t)auth.diagnostic[idx] : -1;\n'
        '            };\n'
        '            putI32("PowerMaxW", diagAt(ChargePowerMax));\n'
        '            putI32("FastMode", diagAt(ChargeFastMode));\n'
        '            putI32("QuickType", diagAt(ChargeQuickType));\n'
        '            putI32("Cp1Ok", diagAt(ChargePump1Ok));\n'
        '            putI32("Cp2Ok", diagAt(ChargePump2Ok));\n'
        '            putI32("Cp1Ma", diagAt(ChargePump1Current));\n'
        '            putI32("Cp2Ma", diagAt(ChargePump2Current));\n'
        '            putI32("ChargeLimitPct", chargeLimitPct ? chargeLimitPct : 100);\n'
        '            putI32("ChargeBypass", chargeBypass ? 1 : 0);\n'
        '            putI32("SmartChgActive", bm.charge_suspended_by_us ? 1 : 0);\n'
        '            putI32("SmartChgFaulted", bm.charge_limit_faulted ? 1 : 0);\n'
        '            putI32("SmartChgSupported", SHENG_BATTMGR_SMART_CHG ? 1 : 0);\n'
        '            const char *protoStr = "USB";\n'
        '            if (!s.external) protoStr = "Battery";\n'
        '            else if (auth.adapter_verified) protoStr = "MiPPS";\n'
        '            else if (native_charger_stats[3] == 8) protoStr = "USB-PD PPS";\n'
        '            else if (native_charger_stats[3] == 6 || native_charger_stats[3] == 7) protoStr = "USB-PD";\n'
        '            else if (native_charger_stats[3] == 2) protoStr = "DCP";\n'
        '            if (OSString *ps = OSString::withCString(protoStr)) { xm->setObject("Protocol", ps); ps->release(); }\n'
        '            const OSSymbol *xmKey = OSSymbol::withCString("XiaomiChargeStats");\n'
        '            if (xmKey) { setPSProperty(xmKey, xm); xmKey->release(); }\n'
        '            xm->release();\n'
        '        }\n'
        '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
        '        if (IOPMrootDomain *root = IOService::getPMRootDomain()) {\n'
        '            if (sheng_battmgr_root_ac_sync(&rootAcSent, s.external_known, s.external, 1)) {\n'
        '                constexpr UInt32 kAcNotify = kIOPMSetACAdaptorConnected;\n'
        '                constexpr UInt32 kSetValue = kIOPMSetValue;\n'
        '                root->receivePowerNotification(s.external ? (kAcNotify | kSetValue) : kAcNotify);\n'
        '            }\n'
        '        }\n'
        '#endif\n'
        '        if (wasUp && s.external_known) {\n'
        '            const uint64_t nowMs = chargeNowMs();\n'
        '            const uint32_t dtMs = (ctLastMs && nowMs >= ctLastMs) ? (uint32_t)(nowMs - ctLastMs) : SHENG_CT_POLL_MS;\n'
        '            ctLastMs = nowMs;\n'
        '            ShengCtInput ctIn = {};\n'
        '            /* ShengBattmgr.c reports s.temperature in 0.01 C (e.g. 3050 == 30.50 C), NOT centi-Kelvin! */\n'
        '            ctIn.battery_mc = s.temperature_valid ? (int32_t)s.temperature * 10 : SHENG_CT_TEMP_NONE;\n'
        '            ctIn.board_valid = 0;\n'
        '            ctIn.usb_valid = 0;\n'
        '            ctIn.external = s.external ? 1u : 0u;\n'
        '            ctIn.panel_off = (&native_legacy_panel_off && __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0) ? 1u : 0u;\n'
        '            ctIn.dt_ms = dtMs > 60000u ? 60000u : dtMs;\n'
        '            ctIn.max_level = sheng_battmgr_thermal_level_max(&bm);\n'
        '            ShengCtOutput ctOut = {};\n'
        '            sheng_ct_step(&chargeThermal, &ctIn, &ctOut);\n'
        '            if (ctOut.write_due) {\n'
        '                /* SM8475 yudi: BATT_CHG_CTRL_LIM (prop 10) SET takes thermal level INDEX 0..15;\n'
        '                 * BATT_CONSTANT_CURRENT (prop 12) takes FCC in uA clamped to 10 A (0 on disconnect). */\n'
        '                uint32_t fccUa = s.external ? ctOut.fcc_ua : 0u;\n'
        '                if (fccUa > SHENG_BATTMGR_FCC_DEFAULT_UA) fccUa = SHENG_BATTMGR_FCC_DEFAULT_UA;\n'
        '                sheng_battmgr_set_thermal_level(&bm, ctOut.thermal_level);\n'
        '                sheng_battmgr_set_fcc_ua(&bm, fccUa);\n'
        '            }\n'
        '        }\n'
        '        if (!published && !s.charge_known) return;',
    ),
    (
        '        self->handle(BmAnswer);\n'
        '        sender->setTimeoutMS(kRefreshMs);',
        '        self->handle(BmAnswer);\n'
        '        const bool ext = ((self->bm.valid >> BmUsbOnline) & 1ull) && self->bm.value[BmUsbOnline] != 0;\n'
        '        const bool panelOff = (&native_legacy_panel_off && __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0);\n'
        '        uint32_t refreshMs = ext ? kRefreshChgMs : kRefreshMs;\n'
        '        if (panelOff && ext) refreshMs = yudi_standby_pick_u32(yudi_standby_optimized(), YUDI_SB_LEGACY_CHARGE_THERMAL_MS, YUDI_SB_OPT_CHARGE_THERMAL_MS);\n'
        '        sender->setTimeoutMS(refreshMs);',
    ),
    (
        '        const int attached = __atomic_load_n(&gKeyboardAttached, __ATOMIC_ACQUIRE);\n'
        '        if (self->wasUp && attached >= 0) {',
        '        if (self->wasUp && __atomic_exchange_n(&gYudiChargeCtrlDirty, 0, __ATOMIC_ACQ_REL)) {\n'
        '            self->chargeLimitPct = __atomic_load_n(&gYudiChargeLimitWanted, __ATOMIC_ACQUIRE);\n'
        '            self->chargeBypass = __atomic_load_n(&gYudiChargeBypassWanted, __ATOMIC_ACQUIRE) != 0;\n'
        '            self->syncChargeLimitControl();\n'
        '            self->pump();\n'
        '        }\n'
        '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
        '        if (__atomic_exchange_n(&self->wakePending, 0u, __ATOMIC_ACQ_REL)) {\n'
        '            yudi_battery_reserve_reset(&self->reserve);\n'
        '            if (self->wasUp) {\n'
        '                if (&sheng_dp_altmode_start && self->channel) {\n'
        '                    const uint32_t dpN = sheng_dp_altmode_start(self->ucsiOut);\n'
        '                    if (dpN && dpN <= kMessage) {\n'
        '                        sheng_adsp_send(self->channel, self->ucsiOut, dpN);\n'
        '                        if (&sheng_dp_altmode_note_sent) sheng_dp_altmode_note_sent(0u);\n'
        '                    }\n'
        '                }\n'
        '                sheng_battmgr_refresh(&self->bm, 1); self->pump();\n'
        '            }\n'
        '        }\n'
        '#endif\n'
        '        if (self->wasUp && self->channel) {\n'
        '            if (__atomic_exchange_n(&gYudiPanReenableReq, 0u, __ATOMIC_ACQ_REL) != 0u &&\n'
        '                &sheng_dp_altmode_start) {\n'
        '                const uint32_t dpN = sheng_dp_altmode_start(self->ucsiOut);\n'
        '                if (dpN && dpN <= kMessage) {\n'
        '                    sheng_adsp_send(self->channel, self->ucsiOut, dpN);\n'
        '                    if (&sheng_dp_altmode_note_sent) sheng_dp_altmode_note_sent(1u);\n'
        '                }\n'
        '            } else if (&sheng_dp_altmode_start && &sheng_dp_altmode_is_acked &&\n'
        '                       !sheng_dp_altmode_is_acked()) {\n'
        '                static uint32_t panRetries = 0;\n'
        '                static uint64_t panRetryAtMs = 0;\n'
        '                const uint64_t nowMs = chargeNowMs();\n'
        '                if (panRetries < 8u && nowMs >= panRetryAtMs) {\n'
        '                    ++panRetries;\n'
        '                    panRetryAtMs = nowMs + 500ull;\n'
        '                    const uint32_t dpN = sheng_dp_altmode_start(self->ucsiOut);\n'
        '                    if (dpN && dpN <= kMessage) {\n'
        '                        sheng_adsp_send(self->channel, self->ucsiOut, dpN);\n'
        '                        if (&sheng_dp_altmode_note_sent) sheng_dp_altmode_note_sent(panRetries);\n'
        '                    }\n'
        '                }\n'
        '            }\n'
        '        }\n'
        '        const int attached = __atomic_load_n(&gKeyboardAttached, __ATOMIC_ACQUIRE);\n'
        '        if (self->wasUp && attached >= 0) {',
    ),
    (
        '        __atomic_store_n(&gKeyboardInbox, inbox, __ATOMIC_RELEASE);',
        '        uint32_t bootLimit = 0;\n'
        '        if (PE_parse_boot_argn("charge-limit", &bootLimit, sizeof bootLimit) && bootLimit >= 60u && bootLimit <= 95u) {\n'
        '            chargeLimitPct = (int)bootLimit;\n'
        '            __atomic_store_n(&yudi_charge_limit_pct_cfg, chargeLimitPct, __ATOMIC_RELEASE);\n'
        '            syncChargeLimitControl();\n'
        '        }\n'
        '        __atomic_store_n(&gYudiChargeInbox, inbox, __ATOMIC_RELEASE);\n'
        '        __atomic_store_n(&gKeyboardInbox, inbox, __ATOMIC_RELEASE);',
    ),
    (
        'public:\n'
        '    bool startBattery() {',
        'public:\n'
        '    IOReturn setProperties(OSObject *properties) override {\n'
        '        OSDictionary *dict = OSDynamicCast(OSDictionary, properties);\n'
        '        if (!dict) return IOPMPowerSource::setProperties(properties);\n'
        '        bool handled = false;\n'
        '        int lim = __atomic_load_n(&gYudiChargeLimitWanted, __ATOMIC_ACQUIRE);\n'
        '        int bp = __atomic_load_n(&gYudiChargeBypassWanted, __ATOMIC_ACQUIRE);\n'
        '        if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("ChargeLimit"))) { lim = (int)n->unsigned32BitValue(); handled = true; }\n'
        '        if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("CHLS"))) { lim = (int)n->unsigned32BitValue(); handled = true; }\n'
        '        if (OSNumber *n = OSDynamicCast(OSNumber, dict->getObject("ChargeBypass"))) { bp = n->unsigned32BitValue() ? 1 : 0; handled = true; }\n'
        '        else if (OSBoolean *b = OSDynamicCast(OSBoolean, dict->getObject("ChargeBypass"))) { bp = b->isTrue() ? 1 : 0; handled = true; }\n'
        '        if (handled) { sheng_battery_set_charge_control(lim, bp); return kIOReturnSuccess; }\n'
        '        return IOPMPowerSource::setProperties(properties);\n'
        '    }\n'
        '    bool startBattery() {',
    ),
    (
        '                self->cableKnown = self->usbDisconnected = false;\n'
        '                self->bm.sdp_limit_ua = self->sdpLimit;',
        '                self->cableKnown = self->usbDisconnected = false;\n'
        '                yudi_battery_hid_clear();\n'
        '                yudi_battery_reserve_reset(&self->reserve);\n'
        '                self->bm.sdp_limit_ua = self->sdpLimit;',
    ),
    (
        '            if (auth.state == ChargeHostRole) {\n'
        '                auth.host_ready = qcom_ucsi_data_host ? qcom_ucsi_data_host() : -95;\n'
        '                if (!auth.host_ready && qcom_ucsi_request_data_host) ucsiSend(qcom_ucsi_request_data_host(ucsiOut));\n'
        '            }',
        '            if (auth.state == ChargeHostRole) {\n'
        '                if (&sheng_dp_is_active && sheng_dp_is_active()) {\n'
        '                    auth.host_ready = -16;\n'
        '                } else {\n'
        '                    auth.host_ready = qcom_ucsi_data_host ? qcom_ucsi_data_host() : -95;\n'
        '                    if (!auth.host_ready && qcom_ucsi_request_data_host) ucsiSend(qcom_ucsi_request_data_host(ucsiOut));\n'
        '                }\n'
        '            }',
    ),
    (
        '                if (qcom_ucsi_start && self->ucsiDelayMs) {self->ucsiPending = true; self->ucsiTimer->setTimeoutMS(self->ucsiDelayMs);}\n'
        '                else if (qcom_ucsi_start) self->ucsiSend(qcom_ucsi_start(self->ucsiOut));',
        '                if (qcom_ucsi_start && self->ucsiDelayMs) {self->ucsiPending = true; self->ucsiTimer->setTimeoutMS(self->ucsiDelayMs);}\n'
        '                else if (qcom_ucsi_start) self->ucsiSend(qcom_ucsi_start(self->ucsiOut));\n'
        '                if (&sheng_dp_altmode_start && self->channel) {\n'
        '                    const uint32_t dpN = sheng_dp_altmode_start(self->ucsiOut);\n'
        '                    if (dpN && dpN <= kMessage) {\n'
        '                        sheng_adsp_send(self->channel, self->ucsiOut, dpN);\n'
        '                        if (&sheng_dp_altmode_note_sent) sheng_dp_altmode_note_sent(0u);\n'
        '                    }\n'
        '                }',
    ),
    (
        '                sheng_charge_auth_init(&self->auth, self->chargeAuthEnabled ? &kChargeCrypto : nullptr);\n'
        '                self->cableKnown = self->usbDisconnected = false;\n'
        '            }',
        '                sheng_charge_auth_init(&self->auth, self->chargeAuthEnabled ? &kChargeCrypto : nullptr);\n'
        '                self->cableKnown = self->usbDisconnected = false;\n'
        '                yudi_battery_hid_clear();\n'
        '                yudi_battery_reserve_reset(&self->reserve);\n'
        '                if (&sheng_dp_altmode_reset_link) sheng_dp_altmode_reset_link();\n'
        '            }',
    ),
    (
        '            if (qcom_ucsi_receive && length >= 4 && (data[0] | data[1] << 8 | data[2] << 16 | (uint32_t)data[3] << 24) == 32779u) {\n'
        '                self->ucsiSend(qcom_ucsi_receive(data, length, self->ucsiOut));\n'
        '                self->observeCable();\n'
        '                self->pump();\n'
        '                continue;\n'
        '            }',
        '            if (qcom_ucsi_receive && length >= 4 && (data[0] | data[1] << 8 | data[2] << 16 | (uint32_t)data[3] << 24) == 32779u) {\n'
        '                self->ucsiSend(qcom_ucsi_receive(data, length, self->ucsiOut));\n'
        '                self->observeCable();\n'
        '                self->pump();\n'
        '                continue;\n'
        '            }\n'
        '            if (&sheng_dp_altmode_receive && length >= 4 &&\n'
        '                ((uint32_t)data[0] | ((uint32_t)data[1] << 8) | ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24)) == 32780u) {\n'
        '                const uint32_t reply = sheng_dp_altmode_receive(data, length, self->ucsiOut);\n'
        '                if (reply && reply <= kMessage && self->channel)\n'
        '                    sheng_adsp_send(self->channel, self->ucsiOut, reply);\n'
        '                continue;\n'
        '            }',
    ),
    (
        '                self->pump();\n'
        '                self->refresh->setTimeoutMS(kRefreshMs);',
        '#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX\n'
        '                self->ensureSleepInterest();\n'
        '#endif\n'
        '                sheng_ct_init(&self->chargeThermal);\n'
        '                self->ctLastMs = 0;\n'
        '                yudi_battery_reserve_reset(&self->reserve);\n'
        '                self->syncChargeLimitControl();\n'
        '                self->pump();\n'
        '                self->refresh->setTimeoutMS(kRefreshChgMs);',
    ),
]


def build_battery_fastcharge(
    *,
    out_root: Path,
    kits_dir: Path,
    llvm_dir: Path,
    run_fn,
    require_fn,
    compile_c_fn,
    compile_cpp_fn,
) -> list[Path]:
    """Build SM8475 Xiaomi MiPPS fast-charge battery stack (ShengBattmgr + ShengChargeAuth + ShengBattery)."""
    batt_out = out_root / 'yudi-battery'
    batt_out.mkdir(parents=True, exist_ok=True)

    for req in (
        'ShengBattmgr.c', 'ShengBattmgr.h',
        'ShengChargeAuth.c', 'ShengChargeAuth.h',
        'ShengChargeThermal.h',
        'ShengBattery.cpp', 'YudiBatteryProbe.cpp',
    ):
        require_fn((kits_dir / req).is_file(), f'Missing battery source {kits_dir / req}')

    patched_batt = batt_out / 'ShengBattery.cpp'
    batt_txt = apply_replacements((kits_dir / 'ShengBattery.cpp').read_text(), SHENG_BATTERY_YUDI_REPLS, 'ShengBattery.cpp')
    patched_batt.write_text(batt_txt)

    compile_c_fn(kits_dir / 'ShengBattmgr.c', batt_out / 'ShengBattmgr.o', extra=('-I', str(kits_dir)))
    compile_c_fn(kits_dir / 'ShengChargeAuth.c', batt_out / 'ShengChargeAuth.o', extra=('-I', str(kits_dir)))
    cxx_flags = ('-I', str(kits_dir), '-DXNU_TARGET_OS_OSX=1', '-mgeneral-regs-only', '-Wno-unused-function')
    compile_cpp_fn(kits_dir / 'YudiBatteryProbe.cpp', batt_out / 'YudiBatteryProbe.o', cxx_flags)
    compile_cpp_fn(patched_batt, batt_out / 'ShengBattery.o', cxx_flags)

    batt_late = batt_out / 'ShengBattery.late.o'
    run_fn([
        llvm_dir / 'llvm-objcopy',
        '--remove-section=__DATA,__mod_init_func',
        '--globalize-symbol=__GLOBAL__sub_I_ShengBattery.cpp',
        batt_out / 'ShengBattery.o',
        batt_late,
    ])
    print('Battery (SM8475 Xiaomi MiPPS v2 40W-67W + PID ChargeThermal + UCSI 2.0 + SSH Telemetry): 4 objects')
    return [
        batt_out / 'ShengBattmgr.o',
        batt_out / 'ShengChargeAuth.o',
        batt_out / 'YudiBatteryProbe.o',
        batt_late,
    ]
