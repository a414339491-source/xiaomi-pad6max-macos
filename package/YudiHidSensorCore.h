// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure host-testable definitions and 16.16 fixed-point conversion for SM8475 (yudi)
// AppleVendor HID temperature and battery power sensors (aligned with UniXNU-sheng #541 / ec07de40).
#ifndef YUDI_HID_SENSOR_CORE_H
#define YUDI_HID_SENSOR_CORE_H

#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

static constexpr uint32_t kYudiHidPageAppleVendor = 0xff00u;
static constexpr uint32_t kYudiHidUsageTemp = 5u;
static constexpr uint32_t kYudiHidPagePower = 0xff08u;
static constexpr uint32_t kYudiHidUsageCurrent = 2u;
static constexpr uint32_t kYudiHidUsageVoltage = 3u;

static constexpr uint32_t kYudiHidEventTypeTemp = 15u;
static constexpr uint32_t kYudiHidEventTypePower = 25u;
static constexpr uint32_t kYudiHidPowerTypeCurrent = 1u;
static constexpr uint32_t kYudiHidPowerTypeVoltage = 2u;

enum class YudiHidSensorSource : uint8_t {
    ThermalGroup = 0,
    BatteryKind = 1,
};

struct YudiHidSensorDesc {
    const char *product;
    uint32_t usage_page;
    uint32_t usage;
    uint32_t event_type;
    uint32_t power_type;
    int32_t per_unit;
    YudiHidSensorSource source;
    uint8_t index;
};

// Symmetric rounded 16.16 fixed-point conversion from integer raw / per_unit.
static inline int32_t yudi_hid_fixed16(int32_t raw, int32_t per_unit) {
    if (per_unit <= 0) return 0;
    const int64_t pu = static_cast<int64_t>(per_unit);
    const int64_t half = raw < 0 ? -(pu / 2) : (pu / 2);
    int64_t scaled = (static_cast<int64_t>(raw) * 65536ll + half) / pu;
    if (scaled > static_cast<int64_t>(INT32_MAX)) scaled = static_cast<int64_t>(INT32_MAX);
    if (scaled < static_cast<int64_t>(INT32_MIN)) scaled = static_cast<int64_t>(INT32_MIN);
    return static_cast<int32_t>(scaled);
}

// 7 real SM8475 (yudi) sensors; page 0xff08 exposes battery gauge readings rather than PMU power rails (matching #541).
static constexpr size_t kYudiHidSensorCount = 7u;
static constexpr YudiHidSensorDesc kYudiHidSensors[kYudiHidSensorCount] = {
    {"eACC MTR Temp Sensor0", kYudiHidPageAppleVendor, kYudiHidUsageTemp,    kYudiHidEventTypeTemp,  0u,                       1000, YudiHidSensorSource::ThermalGroup, 0u},
    {"pACC MTR Temp Sensor0", kYudiHidPageAppleVendor, kYudiHidUsageTemp,    kYudiHidEventTypeTemp,  0u,                       1000, YudiHidSensorSource::ThermalGroup, 1u},
    {"pACC MTR Temp Sensor1", kYudiHidPageAppleVendor, kYudiHidUsageTemp,    kYudiHidEventTypeTemp,  0u,                       1000, YudiHidSensorSource::ThermalGroup, 2u},
    {"GPU MTR Temp Sensor0",  kYudiHidPageAppleVendor, kYudiHidUsageTemp,    kYudiHidEventTypeTemp,  0u,                       1000, YudiHidSensorSource::ThermalGroup, 4u},
    {"gas gauge battery",     kYudiHidPageAppleVendor, kYudiHidUsageTemp,    kYudiHidEventTypeTemp,  0u,                       100,  YudiHidSensorSource::BatteryKind,  0u},
    {"Battery Current",       kYudiHidPagePower,       kYudiHidUsageCurrent, kYudiHidEventTypePower, kYudiHidPowerTypeCurrent, 1000, YudiHidSensorSource::BatteryKind,  1u},
    {"Battery Voltage",       kYudiHidPagePower,       kYudiHidUsageVoltage, kYudiHidEventTypePower, kYudiHidPowerTypeVoltage, 1000, YudiHidSensorSource::BatteryKind,  2u},
};

#endif /* YUDI_HID_SENSOR_CORE_H */
