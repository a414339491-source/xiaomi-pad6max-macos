#!/usr/bin/env python3
"""Contract-first tests for AppleKeyStoreState@25b0619f, Software SecureToken,
off-stack slot I/O (<1024 B frames & <2048 B __DATA), Touch ID 03/04, and ADT Error-92 guard.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import patch_unixnu_sm8475 as PATCH  # noqa: E402
import patch_yudi_adt as ADT  # noqa: E402
from yudi_lab import macos_preflight  # noqa: E402


def _find_upstream_aks() -> Path:
    env_dir = os.environ.get("AKS_UPSTREAM_DIR", "").strip()
    if env_dir:
        candidates = [Path(env_dir).resolve()]
    else:
        candidates = [
            (REPO.parent / "UniXNU" / "drivers" / "AppleKeyStoreState").resolve(),
            (REPO.parent / "AppleKeyStoreState").resolve(),
            (REPO.parent / "upstream" / "UniXNU" / "drivers" / "AppleKeyStoreState").resolve(),
            (REPO.parent / "upstream" / "AppleKeyStoreState").resolve(),
            Path("/tmp/aks-25b0619f-verify/drivers/AppleKeyStoreState").resolve(),
            Path("/tmp/aks-25b0619f-verify").resolve(),
        ]
    for c in candidates:
        if not ((c / "NativeKeyStoreEvents.cpp").is_file() and (c / "NativeKeyStoreKeybag.h").is_file()):
            continue
        if (c / ".git").exists():
            probe = subprocess.run(
                ["git", "-C", str(c), "cat-file", "-e", f"{PATCH.AKS_PINNED_SHA}^{{commit}}"],
                capture_output=True,
                check=False,
            )
            if probe.returncode == 0:
                return c
        elif (c / "NativeKeyStorePasscodePolicy.h").is_file() and (c / "NativeKeyStoreRefKey.h").is_file():
            return c
    if env_dir:
        raise unittest.SkipTest(
            f"AppleKeyStoreState@25b0619f not found at AKS_UPSTREAM_DIR={candidates[0]}"
        )
    raise unittest.SkipTest(
        "AppleKeyStoreState@25b0619f source directory not found (set AKS_UPSTREAM_DIR)."
    )


IOKIT_STUB_HEADER = r"""#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>
using IOReturn = int32_t;
using UInt32 = uint32_t;
using task_t = void *;
constexpr IOReturn kIOReturnSuccess = 0;
constexpr IOReturn kIOReturnError = (IOReturn)0xe00002bc;
constexpr IOReturn kIOReturnNoMemory = (IOReturn)0xe00002bd;
constexpr IOReturn kIOReturnNoSpace = (IOReturn)0xe00002bf;
constexpr IOReturn kIOReturnVMError = (IOReturn)0xe00002c0;
constexpr IOReturn kIOReturnNotPrivileged = (IOReturn)0xe00002c1;
constexpr IOReturn kIOReturnBadArgument = (IOReturn)0xe00002c2;
constexpr IOReturn kIOReturnNotReady = (IOReturn)0xe00002d8;
constexpr IOReturn kIOReturnNotPermitted = (IOReturn)0xe00002e2;
struct OSObject { void retain() {} void release() {} virtual ~OSObject() = default; };
struct OSDictionary : OSObject {};
struct IOMemoryDescriptor : OSObject {
    uint8_t *buf = nullptr;
    size_t len = 0;
    size_t getLength() const { return len; }
    IOReturn prepare() { return 0; }
    void complete() {}
    size_t readBytes(size_t off, void *dst, size_t n) {
        if (!buf || off + n > len) return 0;
        memcpy(dst, buf + off, n);
        return n;
    }
    size_t writeBytes(size_t off, const void *src, size_t n) {
        if (!buf || off + n > len) return 0;
        memcpy(buf + off, src, n);
        return n;
    }
};
struct IOExternalMethodArguments {
    const uint64_t *scalarInput = nullptr; uint32_t scalarInputCount = 0;
    uint64_t *scalarOutput = nullptr; uint32_t scalarOutputCount = 0;
    const void *structureInput = nullptr; uint32_t structureInputSize = 0;
    IOMemoryDescriptor *structureInputDescriptor = nullptr;
    void *structureOutput = nullptr; uint32_t structureOutputSize = 0;
    IOMemoryDescriptor *structureOutputDescriptor = nullptr; uint32_t structureOutputDescriptorSize = 0;
};
struct IOExternalMethodDispatch {};
#define OSDeclareDefaultStructors(cls)
#define OSDefineMetaClassAndStructors(cls, super)
struct IOService : OSObject {
    virtual bool start(IOService *) { return true; }
    virtual void stop(IOService *) {}
    void setName(const char *) {}
    bool setProperty(const char *, bool) { return true; }
    void registerService() {}
    virtual IOReturn newUserClient(task_t, void *, UInt32, OSDictionary *, class IOUserClient **) { return 0; }
    virtual IOReturn newUserClient(task_t, void *, UInt32, class IOUserClient **) { return 0; }
};
"""

IOUSERCLIENT_STUB_HEADER = r"""#pragma once
#include <IOKit/IOService.h>
class IOUserClient : public IOService {
public:
    bool initWithTask(task_t, void *, UInt32, OSDictionary *) { return true; }
    bool attach(IOService *) { return true; }
    void detach(IOService *) {}
    void terminate() {}
    virtual IOReturn clientClose() { return 0; }
    virtual IOReturn externalMethod(uint32_t, IOExternalMethodArguments *, IOExternalMethodDispatch *, OSObject *, void *) { return 0; }
};
"""

HARNESS_CPP = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
#include <vector>

#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include "NativeKeyStoreKeybag.h"

constexpr uint32_t kCapFileVault = 1u << 0;
constexpr uint32_t kCapDomainSelect = 1u << 1;

extern "C" IOService *native_keyevents_allocate(void);
extern "C" int32_t native_aks_keybag_load_slots(const uint8_t *slot0, const uint8_t *slot1);
extern "C" int32_t native_aks_set_passcode_kernel(const uint8_t *oldPass, size_t oldLen,
                                                  const uint8_t *newPass, size_t newLen,
                                                  uint32_t kdfId);
extern "C" int32_t native_aks_user_passcode_kernel(uint32_t op, uint32_t authUid,
                                                   const uint8_t *auth, size_t authLen,
                                                   uint32_t uid, const uint8_t *next, size_t nextLen);
extern "C" size_t native_aks_list_passcode_users_kernel(uint32_t *uids, size_t capacity,
                                                        uint32_t *pendingMask, bool *keepsVersion1);
extern "C" void native_aks_query_keybag_state(bool *hasPasscodeOut, bool *lockedOut,
                                              uint32_t *failedOut, uint32_t *blockedSecOut);
extern "C" int native_aks_bio_unlocked(void);

// ---- Host mocks (strong definitions overriding weak defaults in NativeKeyStoreEvents.cpp) ----
static int gKeybagEnabled = 1;
static int gPerUserNotFound = 1;
static int gPerUserEnabled = 1;
static int gRefKeyEnabled = 0;
static int gCallerIsLastatus = 0;
static uint32_t gCallerUid = 501;
static uint32_t gTestCaps = 0;
static uint64_t gNowSec = 1000;
static uint8_t gDiskSlots[2][4096] = {};
static std::vector<uint8_t> gDeviceId(32, 0x42);

static int gAllocFailCountdown = -1;
static int gLiveAllocs = 0;

static std::vector<uint8_t> gArmedAcmToken;
static int gAcmConsumeHits = 0;
static IOReturn gAcmAddCredRc = kIOReturnSuccess;
static int gAcmAddCredCalls = 0;

extern "C" {
void native_keyevents_open_refused(void) {}
bool native_aks_state_enabled(void) { return true; }
uint32_t native_aks_lock_state(void) { return 0; }
int native_aks_per_user_not_found(void) { return gPerUserNotFound; }
int native_aks_per_user_enabled(void) { return gPerUserEnabled; }
int native_aks_soft_screen_lock(void) { return 1; }
int native_aks_ref_key_enabled(void) { return gRefKeyEnabled; }
int native_aks_keybag_enabled(void) { return gKeybagEnabled; }
int native_aks_passcode_reset(void) { return 0; }
uint64_t native_aks_keybag_now_seconds(void) { return gNowSec; }
uint32_t native_aks_caller_uid(void) { return gCallerUid; }
int native_aks_caller_is_lastatus(void) { return gCallerIsLastatus; }
uint32_t native_aks_test_securetoken_caps(void) { return gTestCaps; }
void native_aks_call(uint32_t, int32_t) {}
void native_aks_call_detail(uint32_t, uint32_t, uint64_t, int32_t) {}
void native_aks_opened(void) {}
size_t native_aks_device_id(uint8_t *out, size_t cap) {
    if (gDeviceId.empty() || gDeviceId.size() > cap) return 0;
    memcpy(out, gDeviceId.data(), gDeviceId.size());
    return gDeviceId.size();
}
bool native_aks_keybag_write_slot(uint32_t slotIndex, const uint8_t slotData[4096]) {
    if (slotIndex > 1u || !slotData) return false;
    memcpy(gDiskSlots[slotIndex], slotData, 4096);
    return true;
}
void *native_aks_keybag_alloc_scratch(size_t bytes) {
    if (gAllocFailCountdown == 0) {
        gAllocFailCountdown = -1;
        return nullptr;
    }
    if (gAllocFailCountdown > 0) --gAllocFailCountdown;
    void *p = calloc(1u, bytes);
    if (p) ++gLiveAllocs;
    return p;
}
void native_aks_keybag_free_scratch(void *ptr, size_t) {
    if (!ptr) return;
    --gLiveAllocs;
    free(ptr);
}
void native_aks_keybag_lock(void) {}
void native_aks_keybag_unlock(void) {}
int native_aks_keybag_copyin(uint64_t uaddr, void *dst, size_t len) {
    if (!uaddr) return 14;
    memcpy(dst, reinterpret_cast<const void *>(static_cast<uintptr_t>(uaddr)), len);
    return 0;
}
int yudi_fp_consume_acm_match(const uint8_t *acm_ctx, size_t acm_len, uint32_t *) {
    if (!gArmedAcmToken.empty() && acm_len == gArmedAcmToken.size() &&
        memcmp(acm_ctx, gArmedAcmToken.data(), acm_len) == 0) {
        gArmedAcmToken.clear();
        ++gAcmConsumeHits;
        return 1;
    }
    return 0;
}
IOReturn native_aks_test_acm_add_cred(const uint8_t[16], const uint8_t[16], const uint8_t[16],
                                      const uint8_t *, size_t) {
    ++gAcmAddCredCalls;
    return gAcmAddCredRc;
}
}

using Bytes = std::vector<uint8_t>;
static void tlv(Bytes &to, uint8_t tag, const Bytes &v) {
    to.push_back(tag);
    if (v.size() >= 0x100) { to.push_back(0x82); to.push_back(uint8_t(v.size() >> 8)); }
    else if (v.size() >= 0x80) to.push_back(0x81);
    to.push_back(uint8_t(v.size()));
    to.insert(to.end(), v.begin(), v.end());
}
static Bytes seq(std::initializer_list<Bytes> items) {
    Bytes b, s;
    for (const auto &i : items) tlv(b, 4, i);
    tlv(s, 0x30, b);
    return s;
}
static Bytes text(const char *s) { return Bytes(s, s + strlen(s)); }
static Bytes packVerify(std::initializer_list<Bytes> items) {
    Bytes out;
    auto pushU32 = [&](uint32_t v) {
        out.push_back(uint8_t(v)); out.push_back(uint8_t(v >> 8));
        out.push_back(uint8_t(v >> 16)); out.push_back(uint8_t(v >> 24));
    };
    pushU32(static_cast<uint32_t>(items.size()));
    for (const auto &it : items) {
        pushU32(static_cast<uint32_t>(it.size()));
        out.insert(out.end(), it.begin(), it.end());
        while (out.size() % 4u != 0u) out.push_back(0);
    }
    return out;
}

static IOUserClient *openClient(IOService *svc, uint32_t caps) {
    gTestCaps = caps;
    IOUserClient *uc = nullptr;
    assert(svc->newUserClient(nullptr, nullptr, 0, nullptr, &uc) == kIOReturnSuccess && uc != nullptr);
    return uc;
}

static IOReturn fvCall(IOUserClient &uc, uint32_t sel, std::vector<uint64_t> before,
                       const Bytes &der, std::vector<uint64_t> after, Bytes *blobOut) {
    before.push_back(reinterpret_cast<uintptr_t>(der.data()));
    before.push_back(der.size());
    before.insert(before.end(), after.begin(), after.end());
    uint8_t out[512] = {};
    IOExternalMethodArguments a{};
    a.scalarInput = before.data();
    a.scalarInputCount = static_cast<uint32_t>(before.size());
    a.structureOutput = out;
    a.structureOutputSize = sizeof out;
    IOReturn rc = uc.externalMethod(sel, &a, nullptr, nullptr, nullptr);
    if (rc == kIOReturnSuccess && blobOut) {
        // Parse SEQUENCE { OCTET_STRING }
        assert(a.structureOutputSize >= 6 && out[0] == 0x30);
        size_t at = 1;
        size_t seqLen = out[at++];
        if (seqLen == 0x81) seqLen = out[at++];
        else if (seqLen == 0x82) { seqLen = (size_t(out[at]) << 8) | out[at + 1]; at += 2; }
        assert(at + seqLen == a.structureOutputSize && out[at++] == 0x04);
        size_t itemLen = out[at++];
        if (itemLen == 0x81) itemLen = out[at++];
        else if (itemLen == 0x82) { itemLen = (size_t(out[at]) << 8) | out[at + 1]; at += 2; }
        assert(at + itemLen == a.structureOutputSize);
        blobOut->assign(out + at, out + at + itemLen);
    }
    return rc;
}

static IOReturn callUnlock(IOUserClient &uc, int32_t bag, const Bytes &pw, uint64_t isAcm = 0) {
    uint64_t in[4] = {
        static_cast<uint64_t>(static_cast<uint32_t>(bag)),
        reinterpret_cast<uintptr_t>(pw.data()),
        pw.size(),
        isAcm,
    };
    IOExternalMethodArguments a{};
    a.scalarInput = in;
    a.scalarInputCount = 4;
    return uc.externalMethod(9, &a, nullptr, nullptr, nullptr);
}

static IOReturn callLock(IOUserClient &uc, int32_t bag) {
    uint64_t in[1] = {static_cast<uint64_t>(static_cast<uint32_t>(bag))};
    IOExternalMethodArguments a{};
    a.scalarInput = in;
    a.scalarInputCount = 1;
    return uc.externalMethod(8, &a, nullptr, nullptr, nullptr);
}

static IOReturn callVerify(IOUserClient &uc, int32_t bag, const Bytes &packed, uint64_t withAcm) {
    uint64_t in[5] = {
        static_cast<uint64_t>(static_cast<uint32_t>(bag)),
        0,
        reinterpret_cast<uintptr_t>(packed.data()),
        packed.size(),
        withAcm,
    };
    IOExternalMethodArguments a{};
    a.scalarInput = in;
    a.scalarInputCount = 5;
    return uc.externalMethod(42, &a, nullptr, nullptr, nullptr);
}

static uint32_t readStateField(IOUserClient &uc, uint32_t sel, int32_t bag, const char *key) {
    uint64_t in[1] = {static_cast<uint64_t>(static_cast<uint32_t>(bag))};
    uint8_t out[384] = {};
    IOExternalMethodArguments a{};
    a.scalarInput = in;
    a.scalarInputCount = 1;
    a.structureOutput = out;
    a.structureOutputSize = sizeof out;
    IOReturn rc = uc.externalMethod(sel, &a, nullptr, nullptr, nullptr);
    if (rc != kIOReturnSuccess) return ~0u;
    size_t klen = strlen(key);
    for (uint32_t i = 0; i + 4 + klen < a.structureOutputSize; ++i) {
        if (out[i] == 0x0c && out[i + 1] == klen && memcmp(out + i + 2, key, klen) == 0 &&
            out[i + 2 + klen] == 0x02) {
            uint8_t vlen = out[i + 3 + klen];
            uint32_t v = 0;
            for (uint8_t j = 0; j < vlen; ++j) v = (v << 8) | out[i + 4 + klen + j];
            return v;
        }
    }
    return ~0u;
}

static bool probeDeviceKey(void *, uint8_t out[32]) {
    static const char dom[] = "UniXNU AppleKeyStore v1";
    unixnu::aks_crypto::Sha256 h;
    h.update(dom, sizeof(dom) - 1);
    h.update(gDeviceId.data(), gDeviceId.size());
    h.final(out);
    return true;
}

int main() {
    const uint32_t kAllCaps = kCapFileVault | kCapDomainSelect;
    const IOReturn kWrong = static_cast<IOReturn>(0xe00002ce);
    const IOReturn kErr = static_cast<IOReturn>(0xe00002bc);
    const IOReturn kUnsup = static_cast<IOReturn>(0xe00002c7);
    const IOReturn kOwnUnsup = static_cast<IOReturn>(0xe00002e6);
    const Bytes none, params(24, 0), userUuid{1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16}, tokUuid(16, 0xaa);

    IOService *svc = native_keyevents_allocate();
    assert(svc != nullptr);
    IOUserClient *ucNoCap = openClient(svc, 0);
    IOUserClient *ucFvOnly = openClient(svc, kCapFileVault);
    IOUserClient *ucPtr = openClient(svc, kAllCaps);
    IOUserClient &uc = *ucPtr;

    // ---- Group 2: Software SecureToken lifecycle & negative checks ----
    for (uint32_t sel : {74u, 75u, 76u, 77u, 78u, 84u, 85u}) {
        IOExternalMethodArguments a{};
        assert(ucNoCap->externalMethod(sel, &a, nullptr, nullptr, nullptr) == kIOReturnNotPermitted);
    }

    // sel 78 size
    {
        Bytes in = seq({params});
        uint64_t type = 2, sz = 0;
        IOExternalMethodArguments a{};
        a.scalarInput = &type; a.scalarInputCount = 1;
        a.scalarOutput = &sz; a.scalarOutputCount = 1;
        a.structureInput = in.data(); a.structureInputSize = static_cast<uint32_t>(in.size());
        assert(uc.externalMethod(78, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && sz == 128);
        type = 1; sz = 0;
        assert(uc.externalMethod(78, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && sz == 128);
        type = 3;
        assert(uc.externalMethod(78, &a, nullptr, nullptr, nullptr) == kIOReturnBadArgument);
    }

    // sel 76 verifier, sel 74 bound token, sel 75 verify + ACM
    Bytes v1, t1, unbound, bound, v2;
    assert(fvCall(uc, 76, {0}, seq({params, text("pw1"), userUuid}), {}, &v1) == kIOReturnSuccess);
    assert(v1.size() == 128 && memcmp(v1.data(), "EFV1", 4) == 0);
    assert(fvCall(uc, 74, {}, seq({params, text("wrong"), v1, tokUuid}), {}, &t1) == kWrong);
    assert(fvCall(uc, 74, {}, seq({params, text("pw1"), v1, tokUuid}), {}, &t1) == kIOReturnSuccess);
    assert(t1.size() == 128 && memcmp(t1.data(), "EFT1", 4) == 0);

    // Console domain requires kCapDomainSelect
    assert(fvCall(*ucFvOnly, 75, {}, seq({params, text("pw1"), v1, t1, none}), {2}, nullptr) == kIOReturnNotPermitted);
    assert(fvCall(*ucFvOnly, 75, {}, seq({params, text("pw1"), v1, t1, none}), {0}, nullptr) == kIOReturnSuccess);

    // ACM injection on sel 75
    const Bytes acmH(16, 0x31);
    gAcmAddCredCalls = 0;
    assert(fvCall(uc, 75, {}, seq({params, text("bad"), v1, t1, acmH}), {2}, nullptr) == kWrong);
    assert(gAcmAddCredCalls == 0);
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, acmH}), {2}, nullptr) == kIOReturnSuccess);
    assert(gAcmAddCredCalls == 1);
    gAcmAddCredRc = kErr;
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, acmH}), {2}, nullptr) == kErr);
    gAcmAddCredRc = kIOReturnSuccess;

    // Unbound token + sel 84 op=3 bind + op=11/16/17/26/unknown
    assert(fvCall(uc, 74, {}, seq({params, none, none, tokUuid}), {}, &unbound) == kIOReturnSuccess);
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, unbound, none}), {0}, nullptr) == kWrong);
    assert(fvCall(uc, 84, {3, 0}, seq({none, text("pw1"), v1, unbound}), {}, &bound) == kIOReturnSuccess);
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, bound, none}), {0}, nullptr) == kIOReturnSuccess);
    assert(fvCall(uc, 84, {11, 0}, seq({params, none, none, none}), {}, nullptr) == kIOReturnSuccess);
    assert(fvCall(uc, 84, {16, 0}, seq({params, none, none, none}), {}, nullptr) == kOwnUnsup);
    assert(fvCall(uc, 84, {17, 0}, seq({params, none, none, none}), {}, nullptr) == kOwnUnsup);
    assert(fvCall(uc, 84, {99, 0}, seq({params, none, none, none}), {}, nullptr) == kIOReturnNotPermitted);
    {
        uint64_t in[4] = {26, 0, 0, 0};
        uint8_t out[16] = {};
        IOExternalMethodArguments a{};
        a.scalarInput = in; a.scalarInputCount = 4;
        a.structureOutput = out; a.structureOutputSize = sizeof out;
        assert(uc.externalMethod(84, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess);
        const uint8_t expect[9] = {0x30, 0x07, 0x04, 0x05, 0x30, 0x03, 0x04, 0x01, 0x00};
        assert(a.structureOutputSize == 9 && memcmp(out, expect, 9) == 0);
    }

    // sel 85 blob state
    {
        Bytes in = seq({params, v1});
        uint8_t out[256] = {};
        IOExternalMethodArguments a{};
        a.structureInput = in.data(); a.structureInputSize = static_cast<uint32_t>(in.size());
        a.structureOutput = out; a.structureOutputSize = sizeof out;
        assert(uc.externalMethod(85, &a, nullptr, nullptr, nullptr) == kIOReturnSuccess && a.structureOutputSize > 32);
    }

    // Single-bit tamper & device-ID checks
    for (size_t i = 0; i < v1.size(); ++i) {
        Bytes x = v1; x[i] ^= 1;
        assert(fvCall(uc, 75, {}, seq({params, text("pw1"), x, t1, none}), {0}, nullptr) != kIOReturnSuccess);
    }
    gDeviceId.assign(7, 0x42);  // < 8 B must fail closed
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, none}), {0}, nullptr) == kErr);
    gDeviceId.assign(32, 0x00); // all-zero must fail closed
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, none}), {0}, nullptr) == kErr);
    gDeviceId.assign(32, 0x42);
    assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, none}), {0}, nullptr) == kIOReturnSuccess);

    // Print hex blobs for independent Python hashlib PBKDF2-SHA512 (100000 iters) cross-verification
    auto printHex = [](const char *label, const Bytes &b) {
        printf("%s=", label);
        for (uint8_t c : b) printf("%02x", c);
        printf("\n");
    };
    printHex("EFV1_HEX", v1);
    printHex("EFT1_BOUND_HEX", t1);
    printHex("EFT1_UNBOUND_HEX", unbound);

    // Real fail-closed OOM fault injection (no host calloc swallowing!) across N=0..16
    {
        gAllocFailCountdown = 0;
        Bytes tmp;
        assert(fvCall(uc, 76, {0}, seq({params, text("pw1"), userUuid}), {}, &tmp) == kIOReturnNoMemory);
        gAllocFailCountdown = 1;
        assert(fvCall(uc, 76, {0}, seq({params, text("pw1"), userUuid}), {}, &tmp) == kIOReturnNoMemory);
        gAllocFailCountdown = 0;
        assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, none}), {0}, nullptr) == kIOReturnNoMemory);
        gAllocFailCountdown = 1;
        assert(fvCall(uc, 75, {}, seq({params, text("pw1"), v1, t1, none}), {0}, nullptr) == kIOReturnNoMemory);
        gAllocFailCountdown = 0;
        assert(fvCall(uc, 77, {}, seq({params, text("pw1"), v1, userUuid, text("pw2")}), {}, &tmp) == kIOReturnNoMemory);
        gAllocFailCountdown = 1;
        assert(fvCall(uc, 77, {}, seq({params, text("pw1"), v1, userUuid, text("pw2")}), {}, &tmp) == kIOReturnNoMemory);
        // refKeyCall OOM
        gRefKeyEnabled = 1;
        gAllocFailCountdown = 0;
        uint64_t rkIn[1] = {0};
        uint8_t rkBuf[4] = {0x31, 0x00, 0, 0};
        IOExternalMethodArguments rka{};
        rka.scalarInput = rkIn; rka.scalarInputCount = 1;
        rka.structureInput = rkBuf; rka.structureInputSize = 2;
        assert(uc.externalMethod(43, &rka, nullptr, nullptr, nullptr) == kIOReturnNoMemory);
        gRefKeyEnabled = 0;
        // Sweep N=0..16 on fvNewKek: fail closed on early N, succeed on higher N, never leak
        bool sawOom = false;
        for (int n = 0; n <= 16; ++n) {
            gAllocFailCountdown = n;
            IOReturn r = fvCall(uc, 76, {0}, seq({params, text("pw1"), userUuid}), {}, &tmp);
            gAllocFailCountdown = -1;
            if (r == kIOReturnNoMemory) sawOom = true;
            else assert(r == kIOReturnSuccess);
        }
        assert(sawOom && gLiveAllocs == 0);
    }

    // ---- Group 3: End-to-end uid=0 sel 77 -> uid=501 keepsVersion1_=true gKeybag sync ----
    memset(gDiskSlots, 0, sizeof gDiskSlots);
    assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
    // Passwordless sel 77 must be a no-op on keybag
    assert(fvCall(uc, 77, {}, seq({params, text("pw1"), v1, userUuid, text("pw1_a")}), {}, &v2) == kIOReturnSuccess);
    bool hasPw = false, locked = false; uint32_t failed = 0, blocked = 0;
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(!hasPw);
    assert(fvCall(uc, 76, {0}, seq({params, text("pw1"), userUuid}), {}, &v1) == kIOReturnSuccess);

    // Set v1 device passcode "pw1"
    assert(native_aks_set_passcode_kernel(nullptr, 0, reinterpret_cast<const uint8_t *>("pw1"), 3,
                                          unixnu::aks_keybag::kKdfArgon2id) == 0);
    // Cold reboot and unlock as uid=501 -> creates per-user entry with keepsVersion1_=true
    assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(hasPw && locked);
    gCallerUid = 501;
    assert(callUnlock(uc, -3, text("pw1")) == kIOReturnSuccess);
    uint32_t uids[12] = {}; uint32_t pmask = 0; bool keepsV1 = false;
    assert(native_aks_list_passcode_users_kernel(uids, 12, &pmask, &keepsV1) >= 2 && keepsV1);

    // Add second user uid=502 with "otherpw"
    assert(native_aks_user_passcode_kernel(1, 501, reinterpret_cast<const uint8_t *>("pw1"), 3,
                                           502, reinterpret_cast<const uint8_t *>("otherpw"), 7) == 0);

    // Now uid=0 (opendirectoryd) calls sel 77 to change pw1 -> pw2!
    gCallerUid = 0;
    assert(fvCall(uc, 77, {}, seq({params, text("pw1"), v1, userUuid, text("pw2")}), {}, &v2) == kIOReturnSuccess);
    native_aks_list_passcode_users_kernel(uids, 12, &pmask, &keepsV1);
    assert(!keepsV1);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(failed == 0 && blocked == 0);

    // Both disk slots must hold v2 (simulate torn/single-slot boot from slot 0 alone AND slot 1 alone)
    uint8_t zeroSlot[4096] = {};
    unixnu::aks_keybag::KeybagCallbacks probeCb;
    probeCb.deviceKey = probeDeviceKey;
    probeCb.allocScratch = [](void *, size_t n) { return native_aks_keybag_alloc_scratch(n); };
    probeCb.freeScratch = [](void *, void *p, size_t n) { native_aks_keybag_free_scratch(p, n); };
    for (int s = 0; s < 2; ++s) {
        unixnu::aks_keybag::KeybagEngine probe;
        assert(probe.loadFromSlots(s == 0 ? gDiskSlots[0] : zeroSlot,
                                   s == 1 ? gDiskSlots[1] : zeroSlot, probeCb) == 0);
        assert(probe.hasUsers() && !probe.keepsVersion1());
    }

    // Mid-session: both pw1 and pw2 verify cleanly for uid=501
    gCallerUid = 501;
    assert(callVerify(uc, -3, packVerify({text("pw1")}), 0) == kIOReturnSuccess);
    assert(callVerify(uc, -3, packVerify({text("pw2")}), 0) == kIOReturnSuccess);

    // Sequential pw2 -> pw3 BEFORE reboot (pw2 is pending, pw1 is active)
    Bytes v3;
    gCallerUid = 0;
    assert(fvCall(uc, 77, {}, seq({params, text("pw2"), v2, userUuid, text("pw3")}), {}, &v3) == kIOReturnSuccess);
    // Cold reboot and unlock with pw3 -> retires pw2
    assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(locked);
    gCallerUid = 501;
    assert(callUnlock(uc, -3, text("pw3")) == kIOReturnSuccess);
    assert(callVerify(uc, -3, packVerify({text("pw2")}), 0) == kWrong);
    // uid=502 still unlocks with "otherpw"
    gCallerUid = 502;
    assert(callUnlock(uc, -3, text("otherpw")) == kIOReturnSuccess);

    // Mismatched password in sel 77 must not increment failedAttempts or backoff
    Bytes vMism, vMism2;
    assert(fvCall(uc, 76, {0}, seq({params, text("unrelated"), userUuid}), {}, &vMism) == kIOReturnSuccess);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    uint32_t faBefore = failed;
    assert(fvCall(uc, 77, {}, seq({params, text("unrelated"), vMism, userUuid, text("unrelated2")}), {}, &vMism2) == kIOReturnSuccess);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(failed == faBefore);

    // sel 84 op=25 locks keybag
    assert(fvCall(uc, 84, {25, 0}, seq({params, none, none, none}), {}, nullptr) == kIOReturnSuccess);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(locked);

    // ---- D3 regression: Multi-user shared initial passcode ("pw1" for BOTH uid=501 and uid=502) ----
    // Sequential pw1 -> pw2 -> pw3 for uid=501 via uid=0 sel 77 BEFORE reboot MUST NOT destroy uid=502's active pw1!
    {
        memset(gDiskSlots, 0, sizeof gDiskSlots);
        assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
        assert(native_aks_set_passcode_kernel(nullptr, 0, reinterpret_cast<const uint8_t *>("pw1"), 3,
                                              unixnu::aks_keybag::kKdfArgon2id) == 0);
        assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
        gCallerUid = 501;
        assert(callUnlock(uc, -3, text("pw1")) == kIOReturnSuccess);
        // Add uid=502 also with initial passcode "pw1"
        assert(native_aks_user_passcode_kernel(1, 501, reinterpret_cast<const uint8_t *>("pw1"), 3,
                                               502, reinterpret_cast<const uint8_t *>("pw1"), 3) == 0);
        Bytes mv1, mv2, mv3;
        assert(fvCall(uc, 76, {0}, seq({params, text("pw1"), userUuid}), {}, &mv1) == kIOReturnSuccess);
        gCallerUid = 0;
        assert(fvCall(uc, 77, {}, seq({params, text("pw1"), mv1, userUuid, text("pw2")}), {}, &mv2) == kIOReturnSuccess);
        assert(fvCall(uc, 77, {}, seq({params, text("pw2"), mv2, userUuid, text("pw3")}), {}, &mv3) == kIOReturnSuccess);
        // Cold reboot: uid=502 MUST still unlock with unchanged "pw1", and uid=501 MUST unlock with "pw3"!
        assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
        gCallerUid = 502;
        assert(callUnlock(uc, -3, text("pw1")) == kIOReturnSuccess);
        gCallerUid = 501;
        assert(callUnlock(uc, -3, text("pw3")) == kIOReturnSuccess);
        // After uid=501 settled pw3, uid=501 rejects pw1 while uid=502 still verifies pw1!
        assert(callVerify(uc, -3, packVerify({text("pw1")}), 0) == kWrong);
        gCallerUid = 502;
        assert(callVerify(uc, -3, packVerify({text("pw1")}), 0) == kIOReturnSuccess);
    }

    // ---- D4 regression: ScopedSlotImage / verifyPasswordCall / recordFailureLocked OOM ----
    {
        // loadFromSlots OOM fails closed with kStatusNoMemory
        gAllocFailCountdown = 0;
        assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == unixnu::aks_keybag::kStatusNoMemory);
        gAllocFailCountdown = -1;
        // Restore loaded keybag
        assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
        gCallerUid = 501;
        // verifyPasswordCall OOM fails closed with kIOReturnNoMemory
        gAllocFailCountdown = 0;
        assert(callVerify(uc, -3, packVerify({text("pw3")}), 0) == kIOReturnNoMemory);
        gAllocFailCountdown = -1;
        // recordFailureLocked OOM: RAM failedAttempts + backoff MUST still increment on wrong passcode!
        // Derive succeeds first (alloc #0 for packed, alloc #1 for Argon2id scratch), then ScopedSlotImage (alloc #2) OOMs!
        native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
        uint32_t faPre = failed;
        gAllocFailCountdown = 2;
        assert(callVerify(uc, -3, packVerify({text("badpass")}), 0) == kWrong);
        gAllocFailCountdown = -1;
        native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
        assert(failed == faPre + 1u);
    }

    // ---- Group 4: Touch ID (03 + 04) on 25b0619f ----
    // Cold-boot locked: bio_unlocked MUST fail (no bioMasterValid_), ACM match MUST fail & not consume token
    assert(native_aks_keybag_load_slots(gDiskSlots[0], gDiskSlots[1]) == 0);
    assert(native_aks_bio_unlocked() == static_cast<int>(kIOReturnNotPermitted));
    const Bytes tok(16, 0x77);
    gArmedAcmToken = tok;
    gCallerUid = 501;
    assert(callUnlock(uc, -3, tok, 1) == kUnsup);
    assert(callVerify(uc, -3, packVerify({text("wrong"), tok}), 1) == kUnsup);
    assert(!gArmedAcmToken.empty()); // not consumed while locked!

    // Unlock with pw3 -> bioMasterValid_ armed
    assert(callUnlock(uc, -3, text("pw3")) == kIOReturnSuccess);

    // sel 42 withAcm=1 valid passcode succeeds WITHOUT consuming Touch ID token
    gAcmConsumeHits = 0;
    assert(callVerify(uc, -3, packVerify({text("pw3"), tok}), 1) == kIOReturnSuccess);
    assert(gAcmConsumeHits == 0 && !gArmedAcmToken.empty());

    // sel 42 withAcm=1 wrong passcode + matching item 1 consumes token without incrementing failedAttempts
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    uint32_t fa0 = failed;
    assert(callVerify(uc, -3, packVerify({text("wrong"), tok}), 1) == kIOReturnSuccess);
    assert(gAcmConsumeHits == 1 && gArmedAcmToken.empty());
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(failed == fa0);

    // sel 42 withAcm=1 NUL-prefixed binary ACM handle (passLenEff == 0)
    Bytes nulTok = {0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77};
    assert(callVerify(uc, -3, packVerify({nulTok}), 1) == kUnsup); // NOT BadArgument!
    gArmedAcmToken = nulTok;
    assert(callVerify(uc, -3, packVerify({nulTok}), 1) == kIOReturnSuccess);
    assert(gAcmConsumeHits == 2);

    // Lock then bio_unlock -> succeeds and exposes sls=7 ONLY to lastatus on per-user bag
    assert(callLock(uc, 0) == kIOReturnSuccess);
    assert(native_aks_bio_unlocked() == kIOReturnSuccess);
    native_aks_query_keybag_state(&hasPw, &locked, &failed, &blocked);
    assert(!locked);
    gPerUserNotFound = 1;
    gCallerIsLastatus = 0;
    assert(readStateField(uc, 35, -501, "sls") == ~0u); // NotFound for non-lastatus
    gCallerIsLastatus = 1;
    assert(readStateField(uc, 35, -501, "sls") == 7u);
    assert(readStateField(uc, 142, -501, "sls") == 7u);

    // aks-keybag=0: native_aks_bio_unlocked still succeeds and arms sls=7
    gKeybagEnabled = 0;
    assert(native_aks_bio_unlocked() == kIOReturnSuccess);

    // ---- Group 5: RFC 3394 in-place AES-256 Key Wrap/Unwrap KAT, max-64B, aliasing & tamper ----
    {
        using unixnu::aks_crypto::aes256KeyWrap;
        using unixnu::aks_crypto::aes256KeyUnwrap;
        // RFC 3394 Section 4.6: 256-bit KEK + 256-bit Key Data -> 40-byte ciphertext
        const uint8_t rfcKek[32] = {
            0x00,0x01,0x02,0x03,0x04,0x05,0x06,0x07,0x08,0x09,0x0a,0x0b,0x0c,0x0d,0x0e,0x0f,
            0x10,0x11,0x12,0x13,0x14,0x15,0x16,0x17,0x18,0x19,0x1a,0x1b,0x1c,0x1d,0x1e,0x1f,
        };
        const uint8_t rfcPlain[32] = {
            0x00,0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff,
            0x00,0x01,0x02,0x03,0x04,0x05,0x06,0x07,0x08,0x09,0x0a,0x0b,0x0c,0x0d,0x0e,0x0f,
        };
        const uint8_t rfcExpect[40] = {
            0x28,0xc9,0xf4,0x04,0xc4,0xb8,0x10,0xf4,0xcb,0xcc,0xb3,0x5c,0xfb,0x87,0xf8,0x26,
            0x3f,0x57,0x86,0xe2,0xd8,0x0e,0xd3,0x26,0xcb,0xc7,0xf0,0xe7,0x1a,0x99,0xf4,0x3b,
            0xfb,0x98,0x8b,0x9b,0x7a,0x02,0xdd,0x21,
        };
        uint8_t wrapped[40] = {}, unwrapped[32] = {};
        assert(aes256KeyWrap(rfcKek, rfcPlain, sizeof rfcPlain, wrapped));
        assert(memcmp(wrapped, rfcExpect, sizeof rfcExpect) == 0);
        assert(aes256KeyUnwrap(rfcKek, wrapped, sizeof wrapped, unwrapped));
        assert(memcmp(unwrapped, rfcPlain, sizeof rfcPlain) == 0);

        // Max 64-block (512 B) roundtrip + rejection of 520 B & non-8B multiples
        uint8_t bigPlain[512], bigWrap[520], bigUnwrap[512];
        for (size_t i = 0; i < sizeof bigPlain; ++i) bigPlain[i] = static_cast<uint8_t>((i * 37u + 11u) & 0xffu);
        assert(aes256KeyWrap(rfcKek, bigPlain, 512, bigWrap));
        assert(aes256KeyUnwrap(rfcKek, bigWrap, 520, bigUnwrap));
        assert(memcmp(bigUnwrap, bigPlain, 512) == 0);
        uint8_t dummy528[528] = {};
        assert(!aes256KeyWrap(rfcKek, bigWrap, 520, dummy528));
        assert(!aes256KeyUnwrap(rfcKek, dummy528, 528, bigWrap));
        assert(!aes256KeyWrap(rfcKek, rfcPlain, 15, wrapped));
        assert(!aes256KeyWrap(rfcKek, rfcPlain, 8, wrapped));
        assert(!aes256KeyUnwrap(rfcKek, wrapped, 23, unwrapped));
        assert(!aes256KeyUnwrap(rfcKek, wrapped, 16, unwrapped));

        // Aliasing matrix: plain==out, plain==out+8, kek==out, kek==plain==out, wrapped==out, wrapped+8==out
        uint8_t buf[40];
        memcpy(buf, rfcPlain, 32);
        assert(aes256KeyWrap(rfcKek, buf, 32, buf) && memcmp(buf, rfcExpect, 40) == 0);
        memcpy(buf + 8, rfcPlain, 32);
        assert(aes256KeyWrap(rfcKek, buf + 8, 32, buf) && memcmp(buf, rfcExpect, 40) == 0);
        memcpy(buf, rfcKek, 32);
        assert(aes256KeyWrap(buf, rfcPlain, 32, buf) && memcmp(buf, rfcExpect, 40) == 0);
        uint8_t kekPlainExpect[40] = {};
        assert(aes256KeyWrap(rfcKek, rfcKek, 32, kekPlainExpect));
        memcpy(buf, rfcKek, 32);
        assert(aes256KeyWrap(buf, buf, 32, buf) && memcmp(buf, kekPlainExpect, 40) == 0);
        memcpy(buf, rfcExpect, 40);
        assert(aes256KeyUnwrap(rfcKek, buf, 40, buf) && memcmp(buf, rfcPlain, 32) == 0);
        memcpy(buf, rfcExpect, 40);
        assert(aes256KeyUnwrap(rfcKek, buf, 40, buf + 8) && memcmp(buf + 8, rfcPlain, 32) == 0);

        // Wrong-KEK and single-bit tampered-ciphertext unwrap must fail AND wipe out to all-zero
        uint8_t badKek[32];
        memcpy(badKek, rfcKek, 32);
        badKek[0] ^= 0x80u;
        memset(unwrapped, 0x5au, sizeof unwrapped);
        assert(!aes256KeyUnwrap(badKek, rfcExpect, 40, unwrapped));
        for (uint8_t b : unwrapped) assert(b == 0u);
        for (size_t pos = 0; pos < 40; ++pos) {
            uint8_t tam[40];
            memcpy(tam, rfcExpect, 40);
            tam[pos] ^= 1u;
            memset(unwrapped, 0xa5u, sizeof unwrapped);
            assert(!aes256KeyUnwrap(rfcKek, tam, 40, unwrapped));
            for (uint8_t b : unwrapped) assert(b == 0u);
        }
    }

    delete ucNoCap;
    delete ucFvOnly;
    delete ucPtr;
    delete svc;
    assert(gLiveAllocs == 0);
    printf("PASS_ALL_SECURETOKEN_AND_KEYBAG_25B0619F\n");
    return 0;
}
"""


def _make_minimal_adt(with_no_effaceable: bool) -> bytes:
    root = ADT.AdtNode(properties=[("name", 0, b"device-tree\x00")])
    defaults = ADT.AdtNode(properties=[("name", 0, b"defaults\x00")])
    if with_no_effaceable:
        defaults.set_property("no-effaceable-storage", struct.pack("<I", 1))
    root.children.append(defaults)
    return ADT.serialize_adt(root)


class TestAksSecureTokenAndKeybag25b0619f(unittest.TestCase):
    def _stage_patched_aks(self, td: Path) -> Path:
        src = _find_upstream_aks()
        u = td / "UniXNU"
        aks = u / "drivers" / "AppleKeyStoreState"
        if (src / ".git").exists():
            src_git_dir = subprocess.check_output(
                ["git", "-C", str(src), "rev-parse", "--absolute-git-dir"],
                text=True,
            ).strip()
            aks.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(aks), "init", "-q"], check=True)
            subprocess.run(
                [
                    "git", "-C", str(aks), "-c", "protocol.file.allow=always",
                    "fetch", "--quiet", "--depth=1", src_git_dir, PATCH.AKS_PINNED_SHA,
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(aks), "checkout", "--quiet", "--force", "--detach", PATCH.AKS_PINNED_SHA],
                check=True,
                capture_output=True,
            )
        else:
            shutil.copytree(src, aks)
        PATCH.patch_apple_keystore_pr10(u)
        return u

    def test_1_arm64_frame_guard_data_budget_and_offstack_static(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            u = self._stage_patched_aks(tdp)
            aks = u / "drivers" / "AppleKeyStoreState"

            # Static source verification: zero raw on-stack SlotImage / raw_[kSlotSize] / zeros[kSlotSize] / outRaw[3584]
            # and zero r[kAesKwMaxBlocks][8] / oldBuf[kMaxPasscodeBytes] / newBuf[kMaxPasscodeBytes]
            cr_txt = (aks / "NativeKeyStoreCrypto.h").read_text(encoding="utf-8")
            kb_txt = (aks / "NativeKeyStoreKeybag.h").read_text(encoding="utf-8")
            kbf_txt = (aks / "NativeKeyStoreKeybagFile.h").read_text(encoding="utf-8")
            ev_txt = (aks / "NativeKeyStoreEvents.cpp").read_text(encoding="utf-8")
            self.assertNotIn("r[kAesKwMaxBlocks][8]", cr_txt)
            self.assertNotIn("raw_[kSlotSize]", kb_txt)
            self.assertNotIn("zeros[kSlotSize]", kb_txt)
            self.assertNotIn("zeros[unixnu::aks_keybag::kSlotSize]", kbf_txt)
            self.assertNotIn("outRaw[3584]", ev_txt)
            self.assertNotIn("oldBuf[kMaxPasscodeBytes]", ev_txt)
            self.assertNotIn("newBuf[kMaxPasscodeBytes]", ev_txt)
            self.assertIn("memset(static_cast<void *>(sc), 0, sizeof(*sc));", ev_txt)
            self.assertNotIn("\n    memset(sc, 0, sizeof(*sc));", ev_txt)
            # Only the single member `SlotImage slot_ = {};` is allowed as a raw SlotImage declaration
            raw_slot_decls = re.findall(r"^\s+SlotImage\s+\w+", kb_txt, re.MULTILINE)
            self.assertEqual(raw_slot_decls, ["    SlotImage slot_"], f"unexpected raw SlotImage decls: {raw_slot_decls}")

            # Compile arm64 AND arm64e across -O2, -Os, -Oz with full XNU hardening flags + -Wframe-larger-than=1024 -Werror
            inc = tdp / "inc"
            (inc / "IOKit").mkdir(parents=True)
            (inc / "IOKit" / "IOService.h").write_text(IOKIT_STUB_HEADER, encoding="utf-8")
            (inc / "IOKit" / "IOUserClient.h").write_text(IOUSERCLIENT_STUB_HEADER, encoding="utf-8")
            memcall_guard = tdp / "memcall_guard.h"
            memcall_guard.write_text(
                "#pragma once\n"
                "#include <stddef.h>\n"
                "#include <string.h>\n"
                "#include <type_traits>\n"
                "namespace yudi_memcall_guard {\n"
                "template <typename T>\n"
                "static inline void *checked_memset(T *dst, int c, size_t n) {\n"
                "    static_assert(std::is_void_v<T> || std::is_trivially_copyable_v<T>,\n"
                "                  \"non-trivial type passed to memset (-Wnontrivial-memcall)\");\n"
                "    return __builtin_memset(static_cast<void *>(dst), c, n);\n"
                "}\n"
                "template <typename D, typename S>\n"
                "static inline void *checked_memcpy(D *dst, const S *src, size_t n) {\n"
                "    static_assert((std::is_void_v<D> || std::is_trivially_copyable_v<D>) &&\n"
                "                  (std::is_void_v<S> || std::is_trivially_copyable_v<S>),\n"
                "                  \"non-trivial type passed to memcpy (-Wnontrivial-memcall)\");\n"
                "    return __builtin_memcpy(static_cast<void *>(dst), static_cast<const void *>(src), n);\n"
                "}\n"
                "template <typename D, typename S>\n"
                "static inline void *checked_memmove(D *dst, const S *src, size_t n) {\n"
                "    static_assert((std::is_void_v<D> || std::is_trivially_copyable_v<D>) &&\n"
                "                  (std::is_void_v<S> || std::is_trivially_copyable_v<S>),\n"
                "                  \"non-trivial type passed to memmove (-Wnontrivial-memcall)\");\n"
                "    return __builtin_memmove(static_cast<void *>(dst), static_cast<const void *>(src), n);\n"
                "}\n"
                "}  // namespace yudi_memcall_guard\n"
                "#undef memset\n"
                "#undef memcpy\n"
                "#undef memmove\n"
                "#define memset(dst, c, n) ::yudi_memcall_guard::checked_memset((dst), (c), (n))\n"
                "#define memcpy(dst, src, n) ::yudi_memcall_guard::checked_memcpy((dst), (src), (n))\n"
                "#define memmove(dst, src, n) ::yudi_memcall_guard::checked_memmove((dst), (src), (n))\n",
                encoding="utf-8",
            )
            # Enforce Xcode 26 / Clang 17+ -Werror,-Wnontrivial-memcall across the full patched TU
            subprocess.run(
                [
                    "xcrun", "clang++", "-std=c++17", "-target", "arm64e-apple-macos15",
                    "-O2", "-fno-exceptions", "-fno-rtti", "-mgeneral-regs-only",
                    "-Wall", "-Wextra", "-Werror", "-fsyntax-only",
                    "-DNATIVE_AKS_HOST_TEST=1", "-DNATIVE_AKS_SECURETOKEN=1", "-DXNU_TARGET_OS_OSX=1",
                    "-include", str(memcall_guard),
                    "-I", str(inc), "-I", str(aks),
                    str(aks / "NativeKeyStoreEvents.cpp"),
                ],
                check=True,
            )
            for target in ("arm64-apple-macos15", "arm64e-apple-macos15"):
                for opt in ("-O2", "-Os", "-Oz"):
                    obj = tdp / f"NativeKeyStoreEvents_{target.split('-')[0]}_{opt[1:]}.o"
                    subprocess.run(
                        [
                            "xcrun", "clang++", "-std=c++17", "-target", target,
                            opt, "-fno-exceptions", "-fno-rtti", "-mgeneral-regs-only",
                            "-fno-omit-frame-pointer", "-fstack-protector-strong",
                            "-ftrivial-auto-var-init=zero",
                            "-Wall", "-Wextra", "-Werror", "-Wframe-larger-than=1024",
                            "-DNATIVE_AKS_HOST_TEST=1", "-DNATIVE_AKS_SECURETOKEN=1", "-DXNU_TARGET_OS_OSX=1",
                            "-I", str(inc), "-I", str(aks),
                            "-c", str(aks / "NativeKeyStoreEvents.cpp"), "-o", str(obj),
                        ],
                        check=True,
                    )
                    sz_out = subprocess.check_output(["size", "-m", str(obj)], text=True)
                    m_data = re.search(r"Section \(__DATA, __data\):\s*(\d+)", sz_out)
                    m_bss = re.search(r"Section \(__DATA, __bss\):\s*(\d+)", sz_out)
                    data_sz = int(m_data.group(1)) if m_data else 0
                    bss_sz = int(m_bss.group(1)) if m_bss else 0
                    self.assertLess(
                        data_sz + bss_sz, 2048,
                        f"{target} {opt} __DATA (__data={data_sz}, __bss={bss_sz}) >= 2048 B",
                    )

    def test_2_3_4_asan_ubsan_securetoken_keybag_sync_and_touchid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            u = self._stage_patched_aks(tdp)
            aks = u / "drivers" / "AppleKeyStoreState"
            inc = tdp / "inc"
            (inc / "IOKit").mkdir(parents=True)
            (inc / "IOKit" / "IOService.h").write_text(IOKIT_STUB_HEADER, encoding="utf-8")
            (inc / "IOKit" / "IOUserClient.h").write_text(IOUSERCLIENT_STUB_HEADER, encoding="utf-8")
            harness = tdp / "harness.cpp"
            exe = tdp / "harness"
            harness.write_text(HARNESS_CPP, encoding="utf-8")
            subprocess.run(
                [
                    "xcrun", "clang++", "-std=c++17", "-O2", "-g",
                    "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-DNATIVE_AKS_HOST_TEST=1", "-DNATIVE_AKS_SECURETOKEN=1", "-DXNU_TARGET_OS_OSX=1",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-I", str(inc), "-I", str(aks),
                    str(aks / "NativeKeyStoreEvents.cpp"), str(harness), "-o", str(exe),
                ],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("PASS_ALL_SECURETOKEN_AND_KEYBAG_25B0619F", res.stdout)

            # Independent Python hashlib PBKDF2-HMAC-SHA512 (100000 iters) + HMAC-SHA256 cross-check (bb2f7cf parity)
            blobs = {}
            for line in res.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    if k in ("EFV1_HEX", "EFT1_BOUND_HEX", "EFT1_UNBOUND_HEX"):
                        blobs[k] = bytes.fromhex(v.strip())
            self.assertEqual(set(blobs.keys()), {"EFV1_HEX", "EFT1_BOUND_HEX", "EFT1_UNBOUND_HEX"})
            dev_key = hashlib.sha256(b"UniXNU AppleKeyStore SecureToken v1" + b"\x42" * 32).digest()
            mac = lambda key, *parts: hmac.new(key, b"".join(parts), hashlib.sha256).digest()  # noqa: E731
            v = blobs["EFV1_HEX"]
            t_bound = blobs["EFT1_BOUND_HEX"]
            t_unbound = blobs["EFT1_UNBOUND_HEX"]
            salted = mac(dev_key, b"FV-SALT", v[16:32], v[48:64])
            pw_key = hashlib.pbkdf2_hmac("sha512", b"pw1", salted, 100000, 32)
            self.assertEqual(v[96:112], mac(pw_key, b"FV-VTAG", v[:96])[:16])
            kek = bytes(a ^ b for a, b in zip(v[64:96], mac(pw_key, b"FV-XOR", v[48:64])))
            bind_key = mac(dev_key, b"FV-BIND", kek, t_bound[16:32], t_bound[32:48])
            self.assertEqual(t_bound[96:112], mac(bind_key, b"FV-BTAG", t_bound[:96])[:16])
            unbd_key = mac(dev_key, b"FV-UNBD", t_unbound[16:32], t_unbound[32:48])
            self.assertEqual(t_unbound[96:112], mac(unbd_key, b"FV-UTAG", t_unbound[:96])[:16])
            for blob in (v, t_bound, t_unbound):
                self.assertEqual(blob[112:128], mac(dev_key, b"FV-DMAC", blob[:112])[:16])

    def test_5_patch_idempotency_dirty_tree_and_adt_error92_guard(self) -> None:
        # 5a. Double-apply idempotency on full 25b0619f repo + dirty-tree preservation (if upstream checkout available)
        try:
            _find_upstream_aks()
        except unittest.SkipTest:
            pass
        else:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                u = self._stage_patched_aks(tdp)
                PATCH.patch_apple_keystore_pr10(u)
                aks = u / "drivers" / "AppleKeyStoreState"
                self.assertTrue((aks / "NativeKeyStoreSecureToken.h").is_file())
                if (aks / ".git").exists():
                    subprocess.run(
                        [
                            "git", "-C", str(aks),
                            "-c", "user.name=yudi-test",
                            "-c", "user.email=test@yudi.local",
                            "commit", "--quiet", "--allow-empty", "-m", "non-pinned-head",
                        ],
                        check=True,
                        capture_output=True,
                    )
                    (aks / "NativeKeyStoreEvents.cpp").write_text("// dirty\n", encoding="utf-8")
                    with self.assertRaises(RuntimeError) as cm:
                        PATCH.patch_apple_keystore_pr10(u)
                    self.assertIn("refusing to reset dirty tree", str(cm.exception))

        # 5d. Workflow CI guards: build-yudi-macos-26C5035r.yml pins & patches before fetch; selfhosted sets AKS_UPSTREAM_DIR
        wf_macos = (REPO / ".github" / "workflows" / "build-yudi-macos-26C5035r.yml").read_text(encoding="utf-8")
        pre_idx = wf_macos.find("patch_unixnu_sm8475.py --unixnu \"$PWD\" --mode pre-fetch")
        fetch_idx = wf_macos.find("./unixnu fetch --os macos-27")
        self.assertGreater(pre_idx, 0, "build-yudi-macos-26C5035r.yml must run patch_unixnu_sm8475.py --mode pre-fetch")
        self.assertGreater(fetch_idx, pre_idx, "pre-fetch patch must run before ./unixnu fetch")
        self.assertIn("NativeKeyStoreSecureToken.h", wf_macos)
        wf_sh = (REPO / ".github" / "workflows" / "build-yudi-selfhosted.yml").read_text(encoding="utf-8")
        self.assertIn('AKS_UPSTREAM_DIR="$WS_ROOT/UniXNU/drivers/AppleKeyStoreState"', wf_sh)

        # 5b. build_yudi_boot_image.py fails closed on unpatched ADT missing /defaults/no-effaceable-storage=1
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            bootshim = tdp / "BootShim.bin"
            bootshim.write_bytes(b"\x00" * 64)
            uefi_fd = tdp / "uefi.fd"
            uefi_fd.write_bytes(b"\x00" * 0x300000)
            dtb = tdp / "stock.dtb"
            dtb.write_bytes(b"\xd0\x0d\xfe\xed" + b"\x00" * 60)
            kernel = tdp / "kernel.macho"
            kernel.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 60)
            vroot = tdp / "root-policies.bin"
            vroot.write_bytes(b"VROOT")
            tc = tdp / "trustcache.bin"
            tc.write_bytes(b"TC")
            mkbootimg = tdp / "mkbootimg.py"
            mkbootimg.write_text(
                "import sys, pathlib\n"
                "out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
                "out.write_bytes(b'ANDROID!' + b'\\x00' * 4088)\n",
                encoding="utf-8",
            )
            bad_adt = tdp / "unpatched.adt"
            bad_adt.write_bytes(_make_minimal_adt(with_no_effaceable=False))

            bad_res = subprocess.run(
                [
                    sys.executable, str(REPO / "scripts" / "build_yudi_boot_image.py"),
                    "--bootshim", str(bootshim), "--uefi-fd", str(uefi_fd),
                    "--stock-dtb", str(dtb), "--kernel-macho", str(kernel),
                    "--adt", str(bad_adt), "--root-policies", str(vroot),
                    "--trustcache", str(tc), "--mkbootimg", str(mkbootimg),
                    "--out-dir", str(tdp / "out_bad"),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(bad_res.returncode, 0)
            self.assertIn("no-effaceable-storage", bad_res.stderr + bad_res.stdout)

            # Patch ADT cleanly via patch_yudi_adt.py --no-effaceable-storage
            good_adt = tdp / "patched.adt"
            subprocess.run(
                [
                    sys.executable, str(REPO / "scripts" / "patch_yudi_adt.py"),
                    str(bad_adt), "-o", str(good_adt), "--no-effaceable-storage",
                ],
                check=True, capture_output=True,
            )
            parsed = ADT.parse_adt(good_adt.read_bytes())
            defaults = parsed.find("/defaults")
            self.assertIsNotNone(defaults)
            val = dict((k, v) for k, _, v in defaults.properties).get("no-effaceable-storage")
            self.assertEqual(val, b"\x01\x00\x00\x00")

        # 5c. macos_preflight quoted dotted section & no-effaceable-storage=1 check
        parsed_toml = macos_preflight.parse_toml_subset('["adt"."defaults"."u32"]\n"no-effaceable-storage" = 1\n')
        self.assertEqual(parsed_toml["adt"]["defaults"]["u32"]["no-effaceable-storage"], 1)

        board_txt = (REPO / "configs" / "board-macos-26C5035r.toml").read_text(encoding="utf-8")
        defcfg_txt = (REPO / "configs" / "yudi_macos_26C5035r_defconfig").read_text(encoding="utf-8")
        rep_ok = macos_preflight.audit_macos_board(board_txt, defcfg_txt)
        self.assertFalse(any("no-effaceable-storage" in e for e in rep_ok["errors"]))
        board_bad = board_txt.replace('"no-effaceable-storage" = 1', '"no-effaceable-storage" = 0')
        rep_bad = macos_preflight.audit_macos_board(board_bad, defcfg_txt)
        self.assertTrue(any("no-effaceable-storage" in e for e in rep_bad["errors"]))

    def test_6_shallow_git_submodule_staging_and_offpin_recovery(self) -> None:
        # Nonexistent AKS_UPSTREAM_DIR -> SkipTest
        with mock.patch.dict(os.environ, {"AKS_UPSTREAM_DIR": "/tmp/nonexistent-aks"}, clear=False):
            with self.assertRaises(unittest.SkipTest):
                _find_upstream_aks()

        # Unpinned directory inside a parent git superproject (upward-walk guard) -> SkipTest
        with tempfile.TemporaryDirectory(prefix="yudi-aks-upwalk-", dir="/tmp") as up_td:
            up_root = Path(up_td) / "super"
            unpinned_aks = up_root / "drivers" / "AppleKeyStoreState"
            unpinned_aks.mkdir(parents=True)
            subprocess.run(["git", "-C", str(up_root), "init", "-q", "-b", "main"], check=True)
            (unpinned_aks / "NativeKeyStoreEvents.cpp").write_text("// stub\n", encoding="utf-8")
            (unpinned_aks / "NativeKeyStoreKeybag.h").write_text("// stub\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"AKS_UPSTREAM_DIR": str(unpinned_aks)}, clear=False):
                with self.assertRaises(unittest.SkipTest):
                    _find_upstream_aks()

        src = _find_upstream_aks()
        if not (src / ".git").exists():
            self.skipTest("git checkout required")

        with tempfile.TemporaryDirectory(prefix="yudi-aks-submod-", dir="/tmp") as td:
            tdp = Path(td)
            origin_git = tdp / "origin.git"
            subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin_git)], check=True)
            src_git_dir = subprocess.check_output(
                ["git", "-C", str(src), "rev-parse", "--absolute-git-dir"],
                text=True,
            ).strip()
            subprocess.run(
                [
                    "git", "-C", str(origin_git), "-c", "protocol.file.allow=always",
                    "fetch", "--depth=1", src_git_dir, PATCH.AKS_PINNED_SHA,
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(origin_git), "update-ref", "refs/heads/main", PATCH.AKS_PINNED_SHA],
                check=True,
            )

            ws_unixnu = tdp / "ws" / "UniXNU"
            ws_unixnu.mkdir(parents=True)
            subprocess.run(["git", "-C", str(ws_unixnu), "init", "-q", "-b", "main"], check=True)
            subprocess.run(
                [
                    "git", "-C", str(ws_unixnu), "-c", "protocol.file.allow=always",
                    "submodule", "add", "--depth=1", "-b", "main", f"file://{origin_git}", "drivers/AppleKeyStoreState",
                ],
                check=True,
                capture_output=True,
            )
            sub = ws_unixnu / "drivers" / "AppleKeyStoreState"
            subprocess.run(
                ["git", "-C", str(sub), "checkout", "--force", "--detach", PATCH.AKS_PINNED_SHA],
                check=True,
                capture_output=True,
            )
            self.assertTrue((sub / ".git").is_file(), "expected gitdir: file in submodule checkout")
            depth_count = subprocess.check_output(
                ["git", "-C", str(sub), "rev-list", "--count", "HEAD"],
                text=True,
            ).strip()
            self.assertEqual(depth_count, "1", "expected parentless --depth=1 shallow submodule")
            parent_chk = subprocess.run(
                ["git", "-C", str(sub), "rev-parse", "--verify", "HEAD~1"],
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(parent_chk.returncode, 0, "expected parentless --depth=1 shallow submodule")

            # Pollute submodule with untracked noise + tracked modification
            (sub / "DIRTY_NOISE.txt").write_text("noise\n", encoding="utf-8")
            ev_path = sub / "NativeKeyStoreEvents.cpp"
            ev_path.write_text(ev_path.read_text(encoding="utf-8") + "\n// dirty comment\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"AKS_UPSTREAM_DIR": str(sub)}, clear=False):
                self.assertEqual(_find_upstream_aks(), sub.resolve())
                # 1. Clean isolated staging from dirty shallow gitdir: submodule
                u = self._stage_patched_aks(tdp / "run1")
                staged_aks = u / "drivers" / "AppleKeyStoreState"
                self.assertTrue((staged_aks / ".git").is_dir())
                self.assertFalse((staged_aks / "DIRTY_NOISE.txt").exists())
                self.assertTrue((staged_aks / "NativeKeyStoreSecureToken.h").is_file())
                head = subprocess.check_output(["git", "-C", str(staged_aks), "rev-parse", "HEAD"], text=True).strip()
                self.assertEqual(head, PATCH.AKS_PINNED_SHA)

                # 2. Clean off-pin recovery
                subprocess.run(["git", "-C", str(staged_aks), "checkout", "--", "."], check=True)
                subprocess.run(["git", "-C", str(staged_aks), "clean", "-fdx"], check=True, capture_output=True)
                subprocess.run(
                    [
                        "git", "-C", str(staged_aks),
                        "-c", "user.name=test", "-c", "user.email=test@yudi.local",
                        "commit", "--allow-empty", "-q", "-m", "off-pin-clean",
                    ],
                    check=True,
                )
                PATCH.patch_apple_keystore_pr10(u)
                head2 = subprocess.check_output(["git", "-C", str(staged_aks), "rev-parse", "HEAD"], text=True).strip()
                self.assertEqual(head2, PATCH.AKS_PINNED_SHA)
                self.assertTrue((staged_aks / "NativeKeyStoreSecureToken.h").is_file())

                # 3. Dirty off-pin fail-closed
                subprocess.run(
                    [
                        "git", "-C", str(staged_aks),
                        "-c", "user.name=test", "-c", "user.email=test@yudi.local",
                        "commit", "--allow-empty", "-q", "-m", "off-pin-dirty",
                    ],
                    check=True,
                )
                (staged_aks / "NativeKeyStoreEvents.cpp").write_text("// dirty\n", encoding="utf-8")
                with self.assertRaises(RuntimeError) as cm:
                    PATCH.patch_apple_keystore_pr10(u)
                self.assertIn("refusing to reset dirty tree", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
