// SPDX-License-Identifier: BSD-2-Clause-Patent
// Xiaomi Pad 6 Max 14 (yudi, SM8475) Goodix fingerprint REE probe.
// Enabled only with boot argument fingerprint=1 (off by default).
//
// Owns: PM8350C L9C / ldoc9 3.3 V, TLMM GPIO 41 reset, TLMM GPIO 40 IRQ,
// /arm-io/mesa publication, and the privileged org.unixnu.fingerprint control.
// Does not: map QUP SE8/SE10 SPI, load sheng fpcsheng.mbn, or accept a match
// without a verified Goodix QSEE TA identify.
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOService.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSSharedPtr.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include <sys/kern_control.h>
#include <sys/kern_control_private.h>
#include <sys/kpi_mbuf.h>
#include <sys/errno.h>
#include <string.h>
#include "AppsSmmuLock.h"
extern "C" {
#include "QcomRpmh.h"
#include "YudiFingerprint.h"
}

extern "C" { volatile int32_t native_fp_stats[8]; }

namespace {

struct Region { OSSharedPtr<IOMemoryMap> keep; uintptr_t va = 0; };

bool mapRegion(uint64_t phys, uint64_t length, Region &region) {
    IODeviceMemory *memory = IODeviceMemory::withRange(phys, length);
    if (!memory) return false;
    region.keep = OSSharedPtr<IOMemoryMap>(memory->map(kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
    memory->release();
    region.va = region.keep ? static_cast<uintptr_t>(region.keep->getVirtualAddress()) : 0;
    return region.va != 0;
}

uint32_t rd32(uintptr_t base, uint32_t reg) { return *reinterpret_cast<volatile uint32_t *>(base + reg); }
void wr32(uintptr_t base, uint32_t reg, uint32_t value) {
    *reinterpret_cast<volatile uint32_t *>(base + reg) = value;
    __asm__ volatile("dsb sy" ::: "memory");
}
uint64_t nowMs() { uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time(), &ns); return ns / 1000000; }

struct FpHw {
    Region rst;
    Region irq;
    Region rsc;
    QcomRpmhResource rail{};
    QcomRscLayout layout{};
    IOLock *cmdLock = nullptr;
    kern_ctl_ref ctlRef = nullptr;
    bool railFound = false;
    YudiFpState state{};
};

FpHw gFp;

void syncStats() {
    native_fp_stats[0] = gFp.state.stage;
    native_fp_stats[1] = (int32_t)gFp.state.powered;
    native_fp_stats[2] = (int32_t)gFp.state.reset_count;
    native_fp_stats[3] = (int32_t)gFp.state.irq_level;
    native_fp_stats[4] = (int32_t)gFp.state.irq_edges;
    native_fp_stats[5] = gFp.railFound ? 1 : 0;
    native_fp_stats[6] = (int32_t)gFp.state.last_error;
}

int hwRailSet(void *ctx, uint32_t mv, uint32_t enable) {
    FpHw *hw = static_cast<FpHw *>(ctx);
    if (!hw->railFound || !hw->rsc.va) return -1;
    AppsSmmuLock tcsOwner;
    auto send = [&](uint32_t address, uint32_t value) -> bool {
        QcomRpmhWrite writes[16];
        const unsigned n = qcom_rpmh_active_request(&hw->layout, 4, &address, &value, 1, writes, 16);
        if (!n) return false;
        for (unsigned i = 0; i < n; ++i) wr32(hw->rsc.va, 0xd00 + writes[i].offset, writes[i].value);
        IOSleep(2);
        const unsigned m = qcom_rpmh_finish(&hw->layout, 4, writes, 16);
        for (unsigned i = 0; i < m; ++i) wr32(hw->rsc.va, 0xd00 + writes[i].offset, writes[i].value);
        return true;
    };
    if (enable) {
        if (!send(hw->rail.address + 8, YUDI_FP_SUPPLY_MODE)) return -2;
        if (!send(hw->rail.address, mv)) return -3;
        if (!send(hw->rail.address + 4, 1)) return -4;
    } else if (!send(hw->rail.address + 4, 0)) {
        return -5;
    }
    return 0;
}

int hwResetSet(void *ctx, uint32_t high) {
    FpHw *hw = static_cast<FpHw *>(ctx);
    if (!hw->rst.va) return -1;
    wr32(hw->rst.va, 4, high ? 2u : 0u);
    return 0;
}

int hwIrqRead(void *ctx, uint32_t *level) {
    FpHw *hw = static_cast<FpHw *>(ctx);
    if (!hw->irq.va || !level) return -1;
    *level = rd32(hw->irq.va, 4) & 1u;
    return 0;
}

void hwDelayMs(void *, uint32_t ms) { IOSleep(ms); }

bool findRail() {
    constexpr size_t kDbSize = 0x20000;
    uint8_t *db = static_cast<uint8_t *>(IOMallocData(kDbSize));
    if (!db) return false;
    Region dbw;
    bool ok = false;
    if (mapRegion(YUDI_FP_CMD_DB_BASE, kDbSize, dbw)) {
        for (size_t i = 0; i < kDbSize; i += 4) {
            const uint32_t w = rd32(dbw.va, (uint32_t)i);
            memcpy(db + i, &w, 4);
        }
        ok = qcom_cmd_db_find(db, kDbSize, YUDI_FP_SUPPLY_NAME, &gFp.rail) == 0;
    }
    IOFreeData(db, kDbSize);
    if (!ok || !mapRegion(YUDI_FP_RSC_BASE, 0x10000, gFp.rsc)) return false;
    gFp.layout = qcom_rsc_layout(rd32(gFp.rsc.va, 0));
    gFp.railFound = true;
    return true;
}

errno_t fpCtlConnect(kern_ctl_ref, struct sockaddr_ctl *, void **unitinfo) {
    *unitinfo = nullptr;
    return 0;
}
errno_t fpCtlDisconnect(kern_ctl_ref, uint32_t, void *) { return 0; }

errno_t fpCtlGetOpt(kern_ctl_ref, uint32_t, void *, int opt, void *data, size_t *len) {
    if (opt != YUDI_FP_CTL_GET_STATUS) return ENOPROTOOPT;
    if (!data || !len || *len < sizeof(YudiFpCtlStatus)) return EINVAL;
    YudiFpCtlStatus st{};
    yudi_fp_fill_ctl_status(&gFp.state, &st);
    memcpy(data, &st, sizeof(st));
    *len = sizeof(st);
    return 0;
}

errno_t fpCtlSetOpt(kern_ctl_ref, uint32_t, void *, int opt, void *, size_t) {
    if (opt == YUDI_FP_CTL_RESET) {
        if (!gFp.cmdLock) return ENXIO;
        IOLockLock(gFp.cmdLock);
        if (!gFp.state.powered || !gFp.rst.va) {
            IOLockUnlock(gFp.cmdLock);
            return ENXIO;
        }
        hwResetSet(&gFp, 0);
        IOSleep(YUDI_FP_RESET_LOW_MS);
        hwResetSet(&gFp, 1);
        IOSleep(YUDI_FP_RESET_HIGH_MS);
        gFp.state.reset_count++;
        syncStats();
        IOLockUnlock(gFp.cmdLock);
        return 0;
    }
    if (opt == YUDI_FP_CTL_LOAD_KM || opt == YUDI_FP_CTL_SELECT_TA ||
        opt == YUDI_FP_CTL_BIO_UNLOCKED || opt == YUDI_FP_CTL_ACM_MATCH) {
        // Fail closed: no verified Goodix TA, so no KeyMint load, no BIO unlock,
        // and no ACM BiometryMatched credential.
        return ENODEV;
    }
    return ENOPROTOOPT;
}

errno_t fpCtlSend(kern_ctl_ref ctlref, uint32_t unit, void *, mbuf_t m, int) {
    const size_t totalLen = mbuf_pkthdr_len(m);
    uint8_t hdr[YUDI_FP_CTL_REQ_HDR_BYTES] = {};
    uint32_t payloadLen = 0;
    if (totalLen < YUDI_FP_CTL_REQ_HDR_BYTES ||
        mbuf_copydata(m, 0, YUDI_FP_CTL_REQ_HDR_BYTES, hdr) != 0 ||
        yudi_fp_ctl_parse_req(hdr, totalLen, YUDI_FP_CTL_MAX_CMD_BYTES, &payloadLen) != 0) {
        mbuf_freem(m);
        return EINVAL;
    }
    mbuf_freem(m);
    const size_t rspBytes = YUDI_FP_CTL_RSP_HDR_BYTES + static_cast<size_t>(payloadLen);
    uint8_t *rspBuf = static_cast<uint8_t *>(IOMallocData(rspBytes));
    if (!rspBuf) return ENOMEM;
    memset(rspBuf, 0, rspBytes);
    yudi_fp_ctl_pack_rsp_hdr(rspBuf, YUDI_FP_TA_STATUS_BLOCKED, payloadLen);
    const errno_t enqRc = ctl_enqueuedata(ctlref, unit, rspBuf, rspBytes, CTL_DATA_EOR);
    IOFreeData(rspBuf, rspBytes);
    return enqRc;
}

void fpCtlRegister() {
    if (gFp.ctlRef) return;
    kern_ctl_reg reg{};
    snprintf(reg.ctl_name, sizeof reg.ctl_name, "%s", YUDI_FP_CTL_NAME);
    reg.ctl_flags = CTL_FLAG_PRIVILEGED | CTL_FLAG_REG_EXTENDED;
    reg.ctl_sendsize = YUDI_FP_CTL_MAX_CMD_BYTES + 4096u;
    reg.ctl_recvsize = YUDI_FP_CTL_MAX_CMD_BYTES + 4096u;
    reg.ctl_connect = fpCtlConnect;
    reg.ctl_disconnect = fpCtlDisconnect;
    reg.ctl_send = fpCtlSend;
    reg.ctl_getopt = fpCtlGetOpt;
    reg.ctl_setopt = fpCtlSetOpt;
    const errno_t rc = ctl_register(&reg, &gFp.ctlRef);
    if (rc != 0) IOLog("[yudi-fp] kern_ctl register failed: %d\n", rc);
}

void fpThread(void *, wait_result_t) {
    thread_set_thread_name(current_thread(), "yudi-fingerprint");
    gFp.cmdLock = IOLockAlloc();
    const uint64_t t0 = nowMs();
    gFp.state.qsee_stage = YUDI_FP_QSEE_BLOCKED;
    gFp.state.qsee_err = YUDI_FP_TA_STATUS_BLOCKED;
    gFp.state.ta_ready = 0;
    if (!findRail()) { gFp.state.stage = -10; syncStats(); return; }
    if (!mapRegion(YUDI_FP_TLMM_BASE + (uint64_t)YUDI_FP_GPIO_RESET * 0x1000u, 0x1000, gFp.rst) ||
        !mapRegion(YUDI_FP_TLMM_BASE + (uint64_t)YUDI_FP_GPIO_IRQ * 0x1000u, 0x1000, gFp.irq)) {
        gFp.state.stage = -11; syncStats(); return;
    }
    wr32(gFp.rst.va, 0, 1u << 9);
    wr32(gFp.irq.va, 0, 0);
    gFp.state.stage = YudiFpStagePinsReady;

    const YudiFpIo io = {&gFp, hwRailSet, hwResetSet, hwIrqRead, hwDelayMs};
    YudiFpStep steps[8];
    const unsigned n = yudi_fp_power_on_program(steps);
    if (yudi_fp_run(&io, &gFp.state, steps, n) != 0) {
        syncStats();
        IOLog("[yudi-fp] bring-up failed stage=%d err=%u\n", gFp.state.stage, gFp.state.last_error);
        return;
    }
    native_fp_stats[7] = (int32_t)(nowMs() - t0);
    syncStats();
    fpCtlRegister();
    char line[256];
    if (yudi_fp_format_status(&gFp.state, line, sizeof line) > 0)
        IOLog("[yudi-fp] ready: %s\n", line);

    for (;;) {
        uint32_t lvl = 0;
        bool edge = false;
        uint32_t edges = 0;
        if (gFp.cmdLock) IOLockLock(gFp.cmdLock);
        if (hwIrqRead(&gFp, &lvl) == 0 && yudi_fp_observe_irq(&gFp.state, lvl, nowMs())) {
            syncStats();
            edge = true;
            edges = gFp.state.irq_edges;
        }
        if (gFp.cmdLock) IOLockUnlock(gFp.cmdLock);
        if (edge) IOLog("[yudi-fp] irq edge=%u\n", edges);
        IOSleep(50);
    }
}

}  // namespace

extern "C" int yudi_fp_status_text(char *out, size_t cap) {
    return yudi_fp_format_status(&gFp.state, out, cap);
}

static IORegistryEntry *gYudiMesaNode;
static void yudi_fingerprint_publish_mesa_node(void)
{
    if (gYudiMesaNode) return;
    IORegistryEntry *armio = IORegistryEntry::fromPath("/arm-io", gIODTPlane);
    if (!armio) {
        IOLog("[yudi-fp] /arm-io missing; cannot publish mesa node\n");
        return;
    }
    IOService *node = new IOService;
    if (node && node->init()) {
        node->setName("mesa");
        node->setName("mesa", gIODTPlane);
        OSData *name = OSData::withBytes("mesa", 5);
        if (name) { node->setProperty("name", name); name->release(); }
        if (node->attachToParent(armio, gIODTPlane)) {
            gYudiMesaNode = node;
            IOLog("[yudi-fp] published /arm-io/mesa\n");
        } else {
            node->release();
        }
    } else if (node) {
        node->release();
    }
    armio->release();
}

extern "C" void sheng_fingerprint_probe(void) {
    unsigned enabled = 0;
    if (!PE_parse_boot_argn("fingerprint", &enabled, sizeof enabled) || enabled != 1 || native_fp_stats[0]) return;
    yudi_fingerprint_publish_mesa_node();
    thread_t thread = nullptr;
    if (kernel_thread_start(fpThread, nullptr, &thread) == KERN_SUCCESS) thread_deallocate(thread);
}
