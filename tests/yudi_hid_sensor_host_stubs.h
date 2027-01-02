// SPDX-License-Identifier: BSD-2-Clause-Patent
// Minimal host-side IOKit stubs for compiling and ASan/UBSan-testing the REAL package/YudiHidSensors.cpp.
#ifndef YUDI_HID_SENSOR_HOST_STUBS_H
#define YUDI_HID_SENSOR_HOST_STUBS_H

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>

using UInt32 = uint32_t;
using IOOptionBits = uint32_t;
using IOHIDEventType = uint32_t;
using IOHIDPowerType = uint32_t;
using IOHIDPowerSubType = uint32_t;

struct kmod_info_t {
    const char *name;
};
extern kmod_info_t g_kernel_kmod_info;

extern std::atomic<int> gHostLiveObjects;
extern uint64_t gHostMachTime;

static inline uint64_t mach_absolute_time(void) { return gHostMachTime; }
#define IOLog(...) ((void)0)

class OSObject {
    int refcount_ = 1;
public:
    OSObject() { gHostLiveObjects.fetch_add(1, std::memory_order_relaxed); }
    virtual ~OSObject() { gHostLiveObjects.fetch_sub(1, std::memory_order_relaxed); }
    virtual void free() { delete this; }
    void retain() { ++refcount_; }
    void release() {
        if (--refcount_ == 0) free();
    }
    int getRetainCount() const { return refcount_; }
};

#define OSSafeReleaseNULL(ptr) do { if (ptr) { (ptr)->release(); (ptr) = nullptr; } } while (0)
#define OSDynamicCast(cls, obj) dynamic_cast<cls *>(obj)
#define OSDeclareDefaultStructors(cls)
#define OSDefineMetaClassAndStructors(cls, base)

class OSBoolean : public OSObject {
    bool val_;
public:
    explicit OSBoolean(bool v) : val_(v) {}
    bool isTrue() const { return val_; }
};
extern OSBoolean *kOSBooleanTrue;

class OSString : public OSObject {
    std::string s_;
public:
    explicit OSString(const char *c) : s_(c ? c : "") {}
    static OSString *withCString(const char *c) { return c ? new OSString(c) : nullptr; }
    const char *getCStringNoCopy() const { return s_.c_str(); }
};

class OSNumber : public OSObject {
    uint32_t v_;
public:
    explicit OSNumber(uint32_t v) : v_(v) {}
    static OSNumber *withNumber(uint64_t v, unsigned) { return new OSNumber(static_cast<uint32_t>(v)); }
    uint32_t unsigned32BitValue() const { return v_; }
};

class OSDictionary : public OSObject {
    std::map<std::string, OSObject *> map_;
public:
    ~OSDictionary() override {
        for (auto &kv : map_) {
            if (kv.second) kv.second->release();
        }
    }
    void setObject(const char *key, OSObject *obj) {
        auto it = map_.find(key);
        if (it != map_.end() && it->second) it->second->release();
        if (obj) obj->retain();
        map_[key] = obj;
    }
    OSObject *getObject(const char *key) const {
        auto it = map_.find(key);
        return it == map_.end() ? nullptr : it->second;
    }
};

class IOHIDEvent : public OSObject {
public:
    uint32_t kind = 0; // 15 = temp, 25 = power
    uint64_t timestamp = 0;
    int32_t tempLevel = 0;
    int64_t powerMeasurement = 0;
    uint32_t powerType = 0;
    uint32_t powerSubType = 0;
    uint32_t options = 0;

    static IOHIDEvent *temperatureEvent(uint64_t ts, int32_t level, IOOptionBits opt = 0) {
        IOHIDEvent *e = new IOHIDEvent;
        e->kind = 15u;
        e->timestamp = ts;
        e->tempLevel = level;
        e->options = opt;
        return e;
    }
    static IOHIDEvent *powerEvent(uint64_t ts, int64_t meas, IOHIDPowerType pt, IOHIDPowerSubType pst, IOOptionBits opt = 0) {
        IOHIDEvent *e = new IOHIDEvent;
        e->kind = 25u;
        e->timestamp = ts;
        e->powerMeasurement = meas;
        e->powerType = pt;
        e->powerSubType = pst;
        e->options = opt;
        return e;
    }
};

class IOService : public OSObject {
    std::map<std::string, OSObject *> props_;
public:
    std::vector<IOService *> children;
    bool failNextStart = false;
    int startCalls = 0;
    int stopCalls = 0;
    int detachCalls = 0;
    std::vector<std::string> lifecycleLog;

    ~IOService() override {
        for (auto &kv : props_) {
            if (kv.second) kv.second->release();
        }
    }
    virtual bool init(OSDictionary * = nullptr) { return true; }
    virtual bool attach(IOService *provider) {
        if (!provider) return false;
        retain();
        provider->children.push_back(this);
        lifecycleLog.push_back("attach");
        return true;
    }
    virtual bool start(IOService *provider) {
        ++startCalls;
        lifecycleLog.push_back("start");
        if (provider && provider->failNextStart) return false;
        return true;
    }
    virtual void stop(IOService *) {
        ++stopCalls;
        lifecycleLog.push_back("stop");
    }
    virtual void detach(IOService *provider) {
        ++detachCalls;
        lifecycleLog.push_back("detach");
        if (provider) {
            for (auto it = provider->children.begin(); it != provider->children.end(); ++it) {
                if (*it == this) {
                    provider->children.erase(it);
                    release();
                    break;
                }
            }
        }
    }
    void setProperty(const char *key, OSObject *val) {
        auto it = props_.find(key);
        if (it != props_.end() && it->second) it->second->release();
        if (val) val->retain();
        props_[key] = val;
    }
    OSObject *getProperty(const char *key) const {
        auto it = props_.find(key);
        return it == props_.end() ? nullptr : it->second;
    }
};

class IOHIDEventService : public IOService {
public:
    virtual OSString *getProduct() { return nullptr; }
    virtual UInt32 getPrimaryUsagePage() { return 0u; }
    virtual UInt32 getPrimaryUsage() { return 0u; }
    virtual IOHIDEvent *copyEvent(IOHIDEventType, IOHIDEvent *, IOOptionBits) { return nullptr; }
    virtual IOHIDEvent *copyMatchingEvent(OSDictionary *) { return nullptr; }
};

class OSMetaClass {
public:
    static int preModCalls;
    static int postModCalls;
    static void *preModLoad(const char *) { ++preModCalls; return reinterpret_cast<void *>(1); }
    static int postModLoad(void *) { ++postModCalls; return 0; }
};

#endif /* YUDI_HID_SENSOR_HOST_STUBS_H */
