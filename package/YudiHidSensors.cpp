// SPDX-License-Identifier: BSD-2-Clause-Patent
// Native macOS AppleVendor IOHIDEventService temperature and battery power sensors for SM8475 (yudi).
// Published ONLY after IOHIDFamily loads and IOHIDEventService class size == 200 (0xc8) in HidInputProbe.
#ifndef YUDI_HID_SENSOR_HOST_TEST
#include <IOKit/hid/IOHIDEventService.h>
#include <IOKit/hid/IOHIDEvent.h>
#include <IOKit/IOLib.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <mach/kmod.h>
#include <mach/mach_time.h>
extern kmod_info_t g_kernel_kmod_info;
#else
#include "yudi_hid_sensor_host_stubs.h"
#endif

#include "YudiHidSensorCore.h"

extern "C" {
bool yudi_thermal_read_hid_mc(unsigned group, int32_t *out_mc) __attribute__((weak_import));
bool yudi_battery_read_hid(unsigned kind, int32_t *out_raw) __attribute__((weak_import));

// [0]=published_count, [1]=temp_events, [2]=power_events, [3]=empty_reads
volatile uint32_t native_hid_sensor_stats[4] = {0u, 0u, 0u, 0u};
}

class YudiHidSensorService : public IOHIDEventService {
    OSDeclareDefaultStructors(YudiHidSensorService)

    const YudiHidSensorDesc *desc = nullptr;
    OSString *productStr = nullptr;

    bool readRaw(int32_t *outRaw) const {
        if (!desc || !outRaw) return false;
        if (desc->source == YudiHidSensorSource::ThermalGroup) {
            if (!&yudi_thermal_read_hid_mc) return false;
            return yudi_thermal_read_hid_mc(desc->index, outRaw);
        }
        if (!&yudi_battery_read_hid) return false;
        return yudi_battery_read_hid(desc->index, outRaw);
    }

public:
    bool configure(const YudiHidSensorDesc &d) {
        desc = &d;
        OSSafeReleaseNULL(productStr);
        productStr = OSString::withCString(d.product);
        if (!productStr) return false;
        setProperty("Product", productStr);
        setProperty("Built-In", kOSBooleanTrue);
        setProperty("HIDServiceSupport", kOSBooleanTrue);
        return true;
    }

    bool publish(IOService *owner) {
        if (!owner || !desc || !productStr) return false;
        if (!attach(owner)) return false;
        if (!start(owner)) {
            // Stop before detach so IOHIDEventService cancels/frees its internal timer (matching ec07de40).
            stop(owner);
            detach(owner);
            return false;
        }
        return true;
    }

    OSString *getProduct() override { return productStr; }
    UInt32 getPrimaryUsagePage() override { return desc ? desc->usage_page : 0u; }
    UInt32 getPrimaryUsage() override { return desc ? desc->usage : 0u; }

    IOHIDEvent *copyEvent(IOHIDEventType type, IOHIDEvent *, IOOptionBits) override {
        if (!desc || type != desc->event_type) return nullptr;
        int32_t raw = 0;
        if (!readRaw(&raw)) {
            __atomic_fetch_add(&native_hid_sensor_stats[3], 1u, __ATOMIC_RELAXED);
            return nullptr;
        }
        const int32_t fixed = yudi_hid_fixed16(raw, desc->per_unit);
        const uint64_t ts = mach_absolute_time();
        if (desc->event_type == kYudiHidEventTypeTemp) {
            IOHIDEvent *ev = IOHIDEvent::temperatureEvent(ts, fixed, 0u);
            if (ev) __atomic_fetch_add(&native_hid_sensor_stats[1], 1u, __ATOMIC_RELAXED);
            return ev;
        }
        if (desc->event_type == kYudiHidEventTypePower) {
            IOHIDEvent *ev = IOHIDEvent::powerEvent(ts, static_cast<int64_t>(fixed), desc->power_type, 0u, 0u);
            if (ev) __atomic_fetch_add(&native_hid_sensor_stats[2], 1u, __ATOMIC_RELAXED);
            return ev;
        }
        return nullptr;
    }

    IOHIDEvent *copyMatchingEvent(OSDictionary *matching) override {
        if (!desc) return nullptr;
        if (matching) {
            if (OSNumber *typeNum = OSDynamicCast(OSNumber, matching->getObject("EventType"))) {
                if (typeNum->unsigned32BitValue() != desc->event_type) return nullptr;
            }
        }
        return copyEvent(desc->event_type, nullptr, 0u);
    }

    void free() override {
        OSSafeReleaseNULL(productStr);
        desc = nullptr;
        IOHIDEventService::free();
    }
};

OSDefineMetaClassAndStructors(YudiHidSensorService, IOHIDEventService)

namespace {
volatile uint32_t gYudiHidSensorsPublished = 0u;
}

#ifndef YUDI_HID_SENSOR_HOST_TEST
extern "C" void yudi_hid_sensors_static_init(void) __asm__("__GLOBAL__sub_I_YudiHidSensors.cpp");
#else
extern "C" void yudi_hid_sensors_static_init(void);
#endif

extern "C" void yudi_hid_sensors_publish(IOService *provider) {
    if (!provider) return;
    if (__atomic_exchange_n(&gYudiHidSensorsPublished, 1u, __ATOMIC_ACQ_REL) != 0u) return;

    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) return;
    yudi_hid_sensors_static_init();
    if (OSMetaClass::postModLoad(handle) != 0) return;

    uint32_t published = 0u;
    for (size_t i = 0; i < kYudiHidSensorCount; ++i) {
        YudiHidSensorService *svc = new YudiHidSensorService;
        if (!svc) continue;
        const bool ok = svc->init() && svc->configure(kYudiHidSensors[i]) && svc->publish(provider);
        svc->release();
        if (ok) ++published;
    }
    __atomic_store_n(&native_hid_sensor_stats[0], published, __ATOMIC_RELEASE);
    IOLog("[YUDI-HID-SENSORS] published %u/%u AppleVendor HID sensors\n",
          published, static_cast<unsigned>(kYudiHidSensorCount));
}
