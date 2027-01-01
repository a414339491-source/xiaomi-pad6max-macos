// SPDX-License-Identifier: BSD-2-Clause-Patent
// Xiaomi Pad 6 Max 14 (yudi, SM8475) Goodix Touch ID probe (REE + QTEE/gfyudi TA).
// Enabled only with boot argument fingerprint=1 (off by default).
//
// Owns:
//   - PM8350C L9C / ldoc9 3.3 V (RPMh Active TCS 4 with bounded SMMU retry),
//   - TLMM GPIO 41 reset (clear-before-OE) and GPIO 40 IRQ (16K-aligned MMIO),
//   - Qualcomm QTEE SMCInvoke + SHMBridge + CAppLoader (UID 122) live-loading
//     stock signed modem:gfyudi (5,799,544 B) from UFS modem_a FAT with a
//     transient 6.25 MiB LOAD_BUF DMA buffer (immediately SHM_DELETE'd + freed)
//     and a permanent strict-<4 GiB 384 KiB qseeCmd DMA buffer,
//   - UFS RPMB (0x2000), GPFILE (0x7000) & FILE_SERVICE (0x000A) CBO listeners,
//   - /arm-io/mesa publication (opt-out via fingerprint-mesa=0),
//   - privileged org.unixnu.fingerprint kern_ctl and one-shot ACM_MATCH / BIO_UNLOCKED.
//
// Zero embedded vendor blobs; never maps QUP SE8/SE10 SPI in EL1.
// Lock hierarchy: gFp.cmdLock (outer) -> AdspFirmware lock -> sheng_scm_lock() (innermost).
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOService.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSSharedPtr.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
#include <sys/kern_control.h>
#include <sys/kern_control_private.h>
#include <sys/kpi_mbuf.h>
#include <sys/errno.h>
#include <libkern/OSKextLibPrivate.h>
#if __has_feature(ptrauth_calls)
#include <ptrauth.h>
#endif
#include <string.h>
#include "AppsSmmuLock.h"
#define YUDI_STANDBY_WITH_BOOTARG 1
#include "YudiStandbyPolicy.h"
extern "C" {
#include "QcomRpmh.h"
#include "QcomTeeWire.h"
#include "ShengScm.h"
#include "YudiFingerprint.h"
int sheng_fw_open(const char *path, void **handle, uint64_t *size) __attribute__((weak_import));
int sheng_fw_read(void *handle, uint64_t offset, void *to, size_t length) __attribute__((weak_import));
void sheng_fw_close(void *handle) __attribute__((weak_import));
int native_ufs_query_desc(uint8_t idn, uint8_t index, void *dst, uint32_t max_bytes, uint32_t *actual_bytes) __attribute__((weak_import));
int native_ufs_rpmb_scsi(const uint8_t *cdb, uint32_t cdb_len, int direction, void *buf, uint32_t bytes, uint32_t *scsi_status) __attribute__((weak_import));
}

extern "C" {
volatile int32_t native_fp_stats[8];
extern volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
extern volatile uint32_t yudi_aks_screen_locked __attribute__((weak_import));
int native_aks_bio_unlocked(void) __attribute__((weak_import));
}

namespace {

constexpr int64_t kScmInterrupted = 1;
constexpr int64_t kScmBusy = -12;
constexpr uint32_t kFpQseeInBytes = 64u * 1024u;
constexpr uint32_t kFpQseeOutBytes = 4096u;
constexpr uint32_t kFpFtsBufAlloc = 64u * 1024u;

constexpr uint32_t kFpRpmbMemId = QTEE_OBJ_NS_BIT | 0x201u;
constexpr uint32_t kFpRpmbCboId = QTEE_OBJ_NS_BIT | 0x202u;
constexpr uint32_t kFpRpmbMapId = QTEE_OBJ_NS_BIT | 0x203u;
constexpr uint32_t kFpGpfsMemId = QTEE_OBJ_NS_BIT | 0x204u;
constexpr uint32_t kFpGpfsCboId = QTEE_OBJ_NS_BIT | 0x205u;
constexpr uint32_t kFpGpfsMapId = QTEE_OBJ_NS_BIT | 0x206u;
constexpr uint32_t kFpCredCboId = QTEE_OBJ_NS_BIT | 0x207u;
constexpr uint32_t kFpCmdMemId  = QTEE_OBJ_NS_BIT | 0x208u;
constexpr uint32_t kFpCmdMapId  = QTEE_OBJ_NS_BIT | 0x209u;
constexpr uint32_t kFpFsMemId   = QTEE_OBJ_NS_BIT | 0x20au;
constexpr uint32_t kFpFsCboId   = QTEE_OBJ_NS_BIT | 0x20bu;
constexpr uint32_t kFpFsMapId   = QTEE_OBJ_NS_BIT | 0x20cu;

struct Region { OSSharedPtr<IOMemoryMap> keep; uintptr_t va = 0; };

bool mapRegion(uint64_t phys, uint64_t length, Region &region) {
    const uint64_t mask = static_cast<uint64_t>(PAGE_SIZE) - 1ull;
    const uint64_t off = phys & mask;
    const uint64_t base = phys - off;
    const uint64_t span = (length + off + mask) & ~mask;
    IODeviceMemory *memory = IODeviceMemory::withRange(base, span);
    if (!memory) return false;
    region.keep = OSSharedPtr<IOMemoryMap>(memory->map(kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
    memory->release();
    region.va = region.keep ? static_cast<uintptr_t>(region.keep->getVirtualAddress() + off) : 0;
    return region.va != 0;
}

uint32_t rd32(uintptr_t base, uint32_t reg) { return *reinterpret_cast<volatile uint32_t *>(base + reg); }
void wr32(uintptr_t base, uint32_t reg, uint32_t value) {
    *reinterpret_cast<volatile uint32_t *>(base + reg) = value;
    __asm__ volatile("dsb sy" ::: "memory");
}
uint64_t nowMs() { uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time(), &ns); return ns / 1000000; }

void flushRange(const void *ptr, size_t len) {
    if (!ptr || !len) return;
    uintptr_t addr = reinterpret_cast<uintptr_t>(ptr) & ~uintptr_t(63);
    const uintptr_t end = reinterpret_cast<uintptr_t>(ptr) + len;
    for (; addr < end; addr += 64) {
        __asm__ volatile("dc civac, %0" :: "r"(addr) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

struct ScmRes {
    int64_t x0;
    uint64_t x1;
    uint64_t x2;
    uint64_t x3;
};

ScmRes scmCall(uint32_t fn, uint32_t arginfo, uint64_t a0 = 0, uint64_t a1 = 0, uint64_t a2 = 0, uint64_t a3 = 0) {
    ScmRes res = {-1, 0, 0, 0};
    const bool yielding = sheng_scm_yielding(fn) != 0;
    for (unsigned busy = 0; busy < 20; ++busy) {
        if (yielding) sheng_scm_lock();
        uint64_t curFn = fn;
        uint64_t session = 0;
        for (unsigned resumes = 0;;) {
            register uint64_t x0 __asm__("x0") = curFn;
            register uint64_t x1 __asm__("x1") = arginfo;
            register uint64_t x2 __asm__("x2") = a0;
            register uint64_t x3 __asm__("x3") = a1;
            register uint64_t x4 __asm__("x4") = a2;
            register uint64_t x5 __asm__("x5") = a3;
            register uint64_t x6 __asm__("x6") = session;
            register uint64_t x7 __asm__("x7") = 0;
            __asm__ volatile("smc #0"
                             : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3), "+r"(x4), "+r"(x5), "+r"(x6), "+r"(x7)
                             :: "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
            res = {static_cast<int64_t>(x0), x1, x2, x3};
            if (res.x0 != kScmInterrupted || ++resumes > 200000) break;
            curFn = static_cast<uint64_t>(kScmInterrupted);
            session = x6;
        }
        if (yielding) sheng_scm_unlock();
        if (res.x0 != kScmBusy) break;
        IOSleep(30);
    }
    return res;
}

struct DmaBuf {
    IOBufferMemoryDescriptor *desc = nullptr;
    IOMemoryMap *map = nullptr;
    void *va = nullptr;
    uint64_t pa = 0;
    uint32_t size = 0;
    uint64_t shmHandle = 0;
    bool hasShm = false;
};

bool allocDma(DmaBuf &buf, uint32_t size) {
    IOBufferMemoryDescriptor *d = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
        kernel_task, (IOOptionBits)kIODirectionInOut | (IOOptionBits)kIOMemoryPhysicallyContiguous,
        size, ~UINT64_C(4095));
    if (!d) return false;
    if (d->prepare() != kIOReturnSuccess) { d->release(); return false; }
    IOByteCount segLen = 0;
    const addr64_t pa = d->getPhysicalSegment(0, &segLen, kIOMemoryMapperNone);
    void *va = d->getBytesNoCopy();
    if (pa && !(pa & 4095u) && segLen >= size && va) {
        memset(va, 0, size);
        flushRange(va, size);
        buf.desc = d; buf.map = nullptr; buf.va = va; buf.pa = pa; buf.size = size;
        return true;
    }
    d->complete(); d->release();
    return false;
}

bool mapLowCmdDma(DmaBuf &buf, uint64_t slotPa, uint32_t size) {
    if (!size) return false;
    const uint64_t pmask = static_cast<uint64_t>(PAGE_SIZE) - 1ULL;
    const uint64_t mapBytes = (static_cast<uint64_t>(size) + pmask) & ~pmask;
    if (mapBytes < size || !yudi_fp_low_cmd_dma_valid(slotPa, mapBytes)) return false;
    IODeviceMemory *mem = IODeviceMemory::withRange(slotPa, mapBytes);
    if (!mem) return false;
    IOMemoryMap *m = mem->map(static_cast<IOOptionBits>(kIOMapAnywhere) |
                              static_cast<IOOptionBits>(kIOMapCopybackCache));
    mem->release();
    if (!m) return false;
    void *va = reinterpret_cast<void *>(m->getVirtualAddress());
    if (!va) { m->release(); return false; }
    memset(va, 0, static_cast<size_t>(mapBytes));
    flushRange(va, static_cast<size_t>(mapBytes));
    buf.desc = nullptr;
    buf.map = m;
    buf.va = va;
    buf.pa = slotPa;
    buf.size = size;
    return true;
}

bool registerShm(DmaBuf &buf, int32_t &errOut) {
    const uint32_t arginfo = qcom_scm_args4(4, QCOM_SCM_ARG_VAL, QCOM_SCM_ARG_VAL, QCOM_SCM_ARG_VAL, QCOM_SCM_ARG_VAL);
    const ScmRes r = scmCall(QCOM_SCM_FN_SHM_CREATE, arginfo,
                             buf.pa | QCOM_SCM_PERM_RW,
                             buf.pa | QCOM_SCM_PERM_RW,
                             static_cast<uint64_t>(buf.size) | (1ULL << QCOM_SHM_BRIDGE_VM_SHIFT),
                             QCOM_SCM_VMID_HLOS);
    if (r.x0 != 0 || r.x1 != 0) {
        errOut = static_cast<int32_t>(r.x0 ? r.x0 : r.x1);
        return false;
    }
    buf.shmHandle = r.x2;
    buf.hasShm = true;
    return true;
}

void freeDma(DmaBuf &buf, bool shmEnabled) {
    if (buf.hasShm && shmEnabled) {
        const uint32_t arginfo = qcom_scm_args4(1, QCOM_SCM_ARG_VAL, 0, 0, 0);
        (void)scmCall(QCOM_SCM_FN_SHM_DELETE, arginfo, buf.shmHandle);
        buf.hasShm = false;
        buf.shmHandle = 0;
    }
    if (buf.map) {
        buf.map->release();
        buf.map = nullptr;
    }
    if (buf.desc) {
        buf.desc->complete();
        buf.desc->release();
        buf.desc = nullptr;
    }
    buf.va = nullptr;
    buf.pa = 0;
    buf.size = 0;
}

struct ScopedDma {
    DmaBuf buf{};
    bool *shmFlag = nullptr;
    ~ScopedDma() { freeDma(buf, shmFlag && *shmFlag); }
    ScopedDma() = default;
    ScopedDma(const ScopedDma &) = delete;
    ScopedDma &operator=(const ScopedDma &) = delete;
};

struct ScopedIoData {
    uint8_t *ptr = nullptr;
    size_t size = 0;
    void reset() {
        if (ptr && size) IOFreeData(ptr, size);
        ptr = nullptr;
        size = 0;
    }
    ~ScopedIoData() { reset(); }
    ScopedIoData() = default;
    ScopedIoData(const ScopedIoData &) = delete;
    ScopedIoData &operator=(const ScopedIoData &) = delete;
};

void *fpFtsAlloc(size_t sz) { return IOMallocData(sz); }
void fpFtsFree(void *ptr, size_t sz) { if (ptr && sz) IOFreeData(ptr, sz); }

struct AcmMatchSlot {
    uint32_t valid;
    uint32_t user_id;
    uint64_t timestamp_ms;
    uint32_t acm_context_len;
    uint8_t acm_context[SHENG_FP_ACM_MAX_CTX];
};

struct FpAcmWireReq {
    uint32_t user_id;
    uint8_t identity_uuid[16];
    uint8_t catacomb_uuid[16];
    uint8_t db_hash[32];
    uint8_t keybag_uuid[16];
    uint32_t acm_context_len;
    uint8_t acm_context[SHENG_FP_ACM_MAX_CTX];
};

struct FpAcmApi {
    uintptr_t contextCreateWithExternalForm;
    uintptr_t contextDelete;
    uintptr_t contextAddCredentialWithScope;
    uintptr_t credentialCreate;
    uintptr_t credentialDelete;
    uintptr_t credentialSetProperty;
    uintptr_t processRawCommand;
    uintptr_t envSetVariable;
};

/* Heap-allocated runtime state (keeps static .data + .bss < 512 B). */
struct FpRuntime {
    DmaBuf qseeIn;
    DmaBuf qseeOut;
    DmaBuf qseeCmd;
    DmaBuf rpmbBuf;
    DmaBuf gpfsBuf;
    DmaBuf fsBuf;
    uint8_t *rpmbScratch;
    bool shmEnabled;
    bool rpmbRegistered;
    bool rpmbInited;
    bool gpfsRegistered;
    bool fsRegistered;
    uint32_t rpmbSectors;
    uint32_t rpmbRelWr;
    uint32_t clientEnv;
    uint32_t regCbo;
    uint32_t appLoader;
    uint32_t appController;
    uint32_t cmdToken;
    YudiFpFtsStore fts;
    AcmMatchSlot acm;
    FpAcmApi acmApi;
    uint32_t acmApiReady;
    uint32_t bioUnlocked;
    uint64_t bioUnlockedMs;
    uint8_t credCbor[YUDI_FP_CRED_CBOR_BYTES];
    uint8_t credMode;
    uint32_t cmdMapCalls;
};

struct FpCtlClient {
    uint32_t taSel;
    uint32_t targetId;
    uint32_t cmdId;
    uint32_t token;
};

/* Tiny static root struct (~272 B) so static .data + .bss stays well below 2,048 B. */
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
    FpRuntime *rt = nullptr;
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

class FpSmmuRetryGuard {
    bool held = false;
    bool ok = false;
public:
    FpSmmuRetryGuard() {
        if (&sm8550_apps_smmu_lock == nullptr) {
            ok = true;
            return;
        }
        if (&sm8550_apps_smmu_unlock == nullptr) return;
        for (unsigned attempt = 0; attempt < 200u; ++attempt) {
            if (sm8550_apps_smmu_lock()) {
                held = true;
                ok = true;
                return;
            }
            if (attempt + 1u < 200u) IOSleep(1);
        }
    }
    ~FpSmmuRetryGuard() {
        if (held && &sm8550_apps_smmu_unlock != nullptr) sm8550_apps_smmu_unlock();
    }
    bool ready() const { return ok; }
    FpSmmuRetryGuard(const FpSmmuRetryGuard &) = delete;
    FpSmmuRetryGuard &operator=(const FpSmmuRetryGuard &) = delete;
};

int hwRailSet(void *ctx, uint32_t mv, uint32_t enable) {
    FpHw *hw = static_cast<FpHw *>(ctx);
    if (!hw->railFound || !hw->rsc.va) return -1;
    FpSmmuRetryGuard tcsOwner;
    if (!tcsOwner.ready()) return -16;
    auto send = [&](uint32_t address, uint32_t value) -> bool {
        constexpr unsigned kTcs = 4u;
        const uint32_t tcsBit = 1u << kTcs;
        const uint32_t tcsBase = 0xd00u + hw->layout.tcs_stride * kTcs;
        const uint32_t statusOff = tcsBase + hw->layout.status;
        const uint32_t cmdStatusOff = tcsBase + hw->layout.cmd_data + 4u;
        const uint32_t irqStatusOff = 0xd00u + hw->layout.irq_status;

        bool preIdle = false;
        for (unsigned wait = 0; wait < 40u; ++wait) {
            if ((rd32(hw->rsc.va, statusOff) & 1u) != 0u) {
                preIdle = true;
                break;
            }
            IODelay(100);
        }
        if (!preIdle) return false;

        QcomRpmhWrite writes[16];
        const unsigned n = qcom_rpmh_active_request(&hw->layout, kTcs, &address, &value, 1, writes, 16);
        if (!n) return false;
        for (unsigned i = 0; i < n; ++i) wr32(hw->rsc.va, 0xd00u + writes[i].offset, writes[i].value);
        (void)rd32(hw->rsc.va, tcsBase + hw->layout.control);

        bool progressed = false;
        bool done = false;
        for (unsigned poll = 0; poll < 45u; ++poll) {
            const bool irqHit = (rd32(hw->rsc.va, irqStatusOff) & tcsBit) != 0u;
            const uint32_t st = rd32(hw->rsc.va, statusOff);
            const uint32_t cs = rd32(hw->rsc.va, cmdStatusOff);
            const bool idle = (st & 1u) != 0u;
            const bool cmdDone = (cs & 0x10100u) == 0x10100u;
            if (!idle || !cmdDone) progressed = true;
            if (idle && (irqHit || (progressed && cmdDone))) {
                done = true;
                break;
            }
            if (poll < 40u) IODelay(100);
            else IOSleep(1);
        }
        if ((rd32(hw->rsc.va, statusOff) & 1u) != 0u) {
            const unsigned m = qcom_rpmh_finish(&hw->layout, kTcs, writes, 16);
            for (unsigned i = 0; i < m; ++i) wr32(hw->rsc.va, 0xd00u + writes[i].offset, writes[i].value);
        }
        return done;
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

/* ---- UFS RPMB listener (service 0x2000) ---- */
int fpRpmbInitDevice(FpRuntime *rt) {
    if (rt->rpmbInited) return 0;
    if (!&native_ufs_query_desc || !&native_ufs_rpmb_scsi) return -1;
    uint8_t dev[0x40], geo[0x48], unit[0x23];
    uint32_t devLen = 0, geoLen = 0, unitLen = 0;
    memset(dev, 0, sizeof dev); memset(geo, 0, sizeof geo); memset(unit, 0, sizeof unit);
    if (native_ufs_query_desc(0x00, 0x00, dev, sizeof dev, &devLen) != 0) return -2;
    if (native_ufs_query_desc(0x07, 0x00, geo, sizeof geo, &geoLen) != 0) return -3;
    if (native_ufs_query_desc(0x02, 0xc4, unit, sizeof unit, &unitLen) != 0) return -4;
    uint32_t sectors = 0, relWr = 0;
    if (qtee_ufs_rpmb_params(dev, devLen, geo, geoLen, unit, unitLen, &sectors, &relWr) != 0) return -5;
    uint8_t tur[6] = {};
    for (unsigned tries = 0; tries < 2; ++tries) {
        uint32_t scsi = 0;
        if (native_ufs_rpmb_scsi(tur, sizeof tur, 0, nullptr, 0, &scsi) == 0 && scsi == 0) break;
    }
    rt->rpmbSectors = sectors;
    rt->rpmbRelWr = relWr;
    rt->rpmbInited = true;
    return 0;
}

int fpHandleRpmbDispatch(FpRuntime *rt) {
    if (!rt->rpmbBuf.va || !rt->rpmbScratch) return -1;
    flushRange(rt->rpmbBuf.va, QTEE_RPMB_BUF_ALLOC);
    uint32_t cmd = 0;
    memcpy(&cmd, rt->rpmbBuf.va, sizeof cmd);
    if (cmd == QTEE_RPMB_CMD_INIT) {
        qtee_rpmb_init_req req;
        memcpy(&req, rt->rpmbBuf.va, sizeof req);
        int rc = fpRpmbInitDevice(rt);
        if (req.version <= 1u) {
            qtee_rpmb_init_res_v1 res{};
            res.cmd_id = req.cmd_id; res.version = 1u; res.status = rc;
            res.num_sectors = rc == 0 ? rt->rpmbSectors : 0;
            res.rel_wr_count = rc == 0 ? rt->rpmbRelWr : 0;
            memcpy(rt->rpmbBuf.va, &res, sizeof res);
        } else {
            qtee_rpmb_init_res_v2 res{};
            res.cmd_id = req.cmd_id; res.version = 2u; res.status = rc;
            res.num_sectors = rc == 0 ? rt->rpmbSectors : 0;
            res.rel_wr_count = rc == 0 ? rt->rpmbRelWr : 0;
            res.dev_type = QTEE_RPMB_DEV_UFS;
            memcpy(rt->rpmbBuf.va, &res, sizeof res);
        }
    } else if (cmd == QTEE_RPMB_CMD_READ) {
        qtee_rpmb_rw_req req;
        memcpy(&req, rt->rpmbBuf.va, sizeof req);
        qtee_rpmb_rw_res res{};
        res.cmd_id = req.cmd_id; res.res_buff_offset = sizeof(res); res.version = req.version;
        int rc = fpRpmbInitDevice(rt);
        const uint32_t rel = rt->rpmbRelWr ? rt->rpmbRelWr : 1u;
        const uint32_t blkCnt = req.num_sectors;
        uint32_t numTrans = 0, reqNeed = 0, rspBytes = 0;
        if (rc == 0 && !yudi_fp_rpmb_validate_blocks(blkCnt, QTEE_RPMB_MAX_DATA_LEN, QTEE_RPMB_BLK_SIZE)) {
            rc = -10;
        }
        if (rc == 0) {
            numTrans = (blkCnt + rel - 1u) / rel;
            reqNeed = numTrans * QTEE_RPMB_BLK_SIZE;
            rspBytes = blkCnt * QTEE_RPMB_BLK_SIZE;
            if (rspBytes > QTEE_RPMB_MAX_DATA_LEN || reqNeed > QTEE_RPMB_MAX_DATA_LEN ||
                req.req_buff_offset > QTEE_RPMB_BUF_ALLOC || reqNeed > QTEE_RPMB_BUF_ALLOC - req.req_buff_offset ||
                sizeof(res) + rspBytes > QTEE_RPMB_BUF_ALLOC) rc = -10;
        }
        if (rc == 0) {
            memcpy(rt->rpmbScratch, static_cast<const uint8_t *>(rt->rpmbBuf.va) + req.req_buff_offset, reqNeed);
            uint8_t *dst = static_cast<uint8_t *>(rt->rpmbBuf.va) + sizeof(res);
            uint32_t rem = blkCnt;
            for (uint32_t i = 0; i < numTrans; ++i) {
                const uint32_t chunk = rem > rel ? rel : rem;
                const uint32_t inBytes = chunk * QTEE_RPMB_BLK_SIZE;
                uint8_t cdbOut[12], cdbIn[12];
                uint32_t scsi = 0;
                qtee_build_rpmb_cdb(cdbOut, 0xb5u, QTEE_RPMB_BLK_SIZE);
                if (native_ufs_rpmb_scsi(cdbOut, 12, 1, rt->rpmbScratch + i * QTEE_RPMB_BLK_SIZE, QTEE_RPMB_BLK_SIZE, &scsi) != 0 || scsi != 0) { rc = -11; break; }
                qtee_build_rpmb_cdb(cdbIn, 0xa2u, inBytes);
                if (native_ufs_rpmb_scsi(cdbIn, 12, 2, dst, inBytes, &scsi) != 0 || scsi != 0) { rc = -12; break; }
                dst += inBytes; rem -= chunk;
            }
        }
        res.status = rc; res.res_buff_len = rc == 0 ? rspBytes : 0;
        memcpy(rt->rpmbBuf.va, &res, sizeof res);
    } else if (cmd == QTEE_RPMB_CMD_WRITE) {
        qtee_rpmb_rw_req req;
        memcpy(&req, rt->rpmbBuf.va, sizeof req);
        qtee_rpmb_rw_res res{};
        res.cmd_id = req.cmd_id; res.res_buff_offset = sizeof(res); res.version = req.version;
        int rc = fpRpmbInitDevice(rt);
        const uint32_t maxRel = rt->rpmbRelWr ? rt->rpmbRelWr : 1u;
        const uint32_t blkCnt = req.num_sectors;
        uint32_t reqBytes = 0;
        const uint32_t perTrans = (req.rel_wr_count && req.rel_wr_count <= maxRel) ? req.rel_wr_count : maxRel;
        if (rc == 0 && !yudi_fp_rpmb_validate_blocks(blkCnt, QTEE_RPMB_MAX_DATA_LEN, QTEE_RPMB_BLK_SIZE)) {
            rc = -20;
        }
        if (rc == 0) {
            reqBytes = blkCnt * QTEE_RPMB_BLK_SIZE;
            if (reqBytes > QTEE_RPMB_MAX_DATA_LEN ||
                req.req_buff_offset > QTEE_RPMB_BUF_ALLOC || reqBytes > QTEE_RPMB_BUF_ALLOC - req.req_buff_offset ||
                sizeof(res) + QTEE_RPMB_BLK_SIZE > QTEE_RPMB_BUF_ALLOC) rc = -20;
        }
        if (rc == 0) {
            memcpy(rt->rpmbScratch, static_cast<const uint8_t *>(rt->rpmbBuf.va) + req.req_buff_offset, reqBytes);
            uint8_t *dst = static_cast<uint8_t *>(rt->rpmbBuf.va) + sizeof(res);
            uint8_t resReqFrame[QTEE_RPMB_BLK_SIZE] = {};
            resReqFrame[510] = 0x00u; resReqFrame[511] = 0x05u;
            uint32_t done = 0;
            while (done < blkCnt) {
                const uint32_t chunk = (blkCnt - done) > perTrans ? perTrans : (blkCnt - done);
                const uint32_t outBytes = chunk * QTEE_RPMB_BLK_SIZE;
                uint8_t cdbOut[12], cdbResOut[12], cdbIn[12];
                uint32_t scsi = 0;
                qtee_build_rpmb_cdb(cdbOut, 0xb5u, outBytes);
                if (native_ufs_rpmb_scsi(cdbOut, 12, 1, rt->rpmbScratch + done * QTEE_RPMB_BLK_SIZE, outBytes, &scsi) != 0 || scsi != 0) { rc = -21; break; }
                qtee_build_rpmb_cdb(cdbResOut, 0xb5u, QTEE_RPMB_BLK_SIZE);
                if (native_ufs_rpmb_scsi(cdbResOut, 12, 1, resReqFrame, QTEE_RPMB_BLK_SIZE, &scsi) != 0 || scsi != 0) { rc = -22; break; }
                qtee_build_rpmb_cdb(cdbIn, 0xa2u, QTEE_RPMB_BLK_SIZE);
                if (native_ufs_rpmb_scsi(cdbIn, 12, 2, dst, QTEE_RPMB_BLK_SIZE, &scsi) != 0 || scsi != 0) { rc = -23; break; }
                done += chunk;
            }
        }
        res.status = rc; res.res_buff_len = rc == 0 ? QTEE_RPMB_BLK_SIZE : 0;
        memcpy(rt->rpmbBuf.va, &res, sizeof res);
    } else if (cmd == QTEE_RPMB_CMD_PARTITION) {
        qtee_rpmb_part_req req;
        memcpy(&req, rt->rpmbBuf.va, sizeof req);
        qtee_rpmb_part_res res{};
        res.cmd_id = req.cmd_id; res.status = -1; res.rsp_buff_offset = sizeof(res);
        memcpy(rt->rpmbBuf.va, &res, sizeof res);
    } else {
        flushRange(rt->rpmbBuf.va, QTEE_RPMB_BUF_ALLOC);
        return -1;
    }
    flushRange(rt->rpmbBuf.va, QTEE_RPMB_BUF_ALLOC);
    return 0;
}

/* ---- QTEE storage listeners: GPFILE (0x7000) & FILE_SERVICE (0x000A) ---- */
int fpHandleGpfileDispatch(FpRuntime *rt) {
    if (!rt->gpfsBuf.va) return -1;
    flushRange(rt->gpfsBuf.va, kFpFtsBufAlloc);
    const int rc = yudi_fp_gpfile_dispatch(&rt->fts, static_cast<uint8_t *>(rt->gpfsBuf.va), kFpFtsBufAlloc);
    flushRange(rt->gpfsBuf.va, kFpFtsBufAlloc);
    return rc;
}

int fpHandleFsDispatch(FpRuntime *rt) {
    if (!rt->fsBuf.va) return -1;
    flushRange(rt->fsBuf.va, kFpFtsBufAlloc);
    const int rc = yudi_fp_fs_dispatch(&rt->fts, static_cast<uint8_t *>(rt->fsBuf.va), kFpFtsBufAlloc);
    flushRange(rt->fsBuf.va, kFpFtsBufAlloc);
    return rc;
}

/* ---- QTEE SMCInvoke transport ---- */
int qseeInvokeWithIn(FpRuntime *rt, DmaBuf &inBuf, uint32_t cxt, uint32_t op,
                     const qtee_buf_desc *ib, unsigned nib,
                     const qtee_buf_desc *ob, unsigned nob, uint32_t *obSizes,
                     const uint32_t *io, unsigned nio,
                     uint32_t *oo, unsigned noo) {
    const uint32_t used = qtee_pack_invoke(inBuf.va, inBuf.size, cxt, op, ib, nib, ob, nob, io, nio, noo);
    if (!used) { gFp.state.qsee_err = -1; return -1; }
    const uint32_t inSize = (used + 4095u) & ~4095u;
    if (inSize > inBuf.size) { gFp.state.qsee_err = -1; return -1; }
    memset(rt->qseeOut.va, 0, rt->qseeOut.size);
    flushRange(inBuf.va, inSize);
    flushRange(rt->qseeOut.va, rt->qseeOut.size);

    const uint32_t invArgs = qcom_scm_args4(4, QCOM_SCM_ARG_RW, QCOM_SCM_ARG_VAL, QCOM_SCM_ARG_RW, QCOM_SCM_ARG_VAL);
    const uint32_t cbArgs = qcom_scm_args4(2, QCOM_SCM_ARG_RW, QCOM_SCM_ARG_VAL, 0, 0);
    ScmRes r = scmCall(QCOM_SCM_FN_QTEE_INVOKE, invArgs, inBuf.pa, inSize, rt->qseeOut.pa, rt->qseeOut.size);
    for (unsigned iter = 0; iter < 512; ++iter) {
        flushRange(rt->qseeOut.va, rt->qseeOut.size);
        if (r.x0 != 0) { gFp.state.qsee_err = static_cast<int32_t>(r.x0); return -2; }
        if (r.x1 != QTEE_RES_INBOUND_REQ) {
            flushRange(inBuf.va, inSize);
            gFp.state.qsee_res = static_cast<uint32_t>(r.x2);
            if (r.x2 != QTEE_MSG_OK) { gFp.state.qsee_err = -3; return -3; }
            return qtee_unpack_invoke(inBuf.va, inSize, ob, nob, obSizes, oo, noo) == 0 ? 0 : -4;
        }
        auto *cb = static_cast<qtee_msg_callback *>(rt->qseeOut.va);
        const uint32_t cbOp = cb->op & QTEE_OP_MASK;
        const uint32_t counts = cb->counts;
        const unsigned cNib = qtee_num_ib(counts), cNob = qtee_num_ob(counts);
        const unsigned cNio = qtee_num_io(counts), cNoo = qtee_num_oo(counts);
        uint32_t cbEnd = qtee_align8(static_cast<uint32_t>(sizeof(qtee_msg_callback) + (cNib + cNob + cNio + cNoo) * sizeof(qtee_msg_arg)));
        for (unsigned i = 0; i < cNib + cNob; ++i) {
            const uint32_t off = cb->args[i].b.offset, sz = cb->args[i].b.size;
            if (off <= rt->qseeOut.size && sz <= rt->qseeOut.size - off) {
                const uint32_t end = qtee_align8(off + sz);
                if (end > cbEnd) cbEnd = end;
            }
        }
        uint32_t res = QTEE_MSG_ERROR_UNAVAIL;
        if (cbOp == QTEE_OP_RETAIN || cbOp == QTEE_OP_RELEASE) {
            res = QTEE_MSG_OK;
        } else if (cb->cxt == QTEE_OBJ_PRIMORDIAL && cbOp == QTEE_PRIM_OP_MAP_REGION) {
            if (cNob >= 1 && cNio >= 1 && cNoo >= 1) {
                const uint32_t off = cb->args[cNib].b.offset, sz = cb->args[cNib].b.size;
                const uint32_t memObj = cb->args[cNib + cNob].o;
                if (memObj == kFpRpmbMemId && rt->rpmbBuf.pa && off <= rt->qseeOut.size &&
                    sizeof(qtee_mapping_info) <= sz && sz <= rt->qseeOut.size - off) {
                    qtee_mapping_info info{rt->rpmbBuf.pa, QTEE_RPMB_BUF_ALLOC, QCOM_SCM_PERM_RW};
                    memcpy(static_cast<uint8_t *>(rt->qseeOut.va) + off, &info, sizeof info);
                    cb->args[cNib].b.size = sizeof(info);
                    cb->args[cNib + cNob + cNio].o = kFpRpmbMapId;
                    res = QTEE_MSG_OK;
                } else if (memObj == kFpGpfsMemId && rt->gpfsBuf.pa && off <= rt->qseeOut.size &&
                           sizeof(qtee_mapping_info) <= sz && sz <= rt->qseeOut.size - off) {
                    qtee_mapping_info info{rt->gpfsBuf.pa, kFpFtsBufAlloc, QCOM_SCM_PERM_RW};
                    memcpy(static_cast<uint8_t *>(rt->qseeOut.va) + off, &info, sizeof info);
                    cb->args[cNib].b.size = sizeof(info);
                    cb->args[cNib + cNob + cNio].o = kFpGpfsMapId;
                    res = QTEE_MSG_OK;
                } else if (memObj == kFpFsMemId && rt->fsBuf.pa && off <= rt->qseeOut.size &&
                           sizeof(qtee_mapping_info) <= sz && sz <= rt->qseeOut.size - off) {
                    qtee_mapping_info info{rt->fsBuf.pa, kFpFtsBufAlloc, QCOM_SCM_PERM_RW};
                    memcpy(static_cast<uint8_t *>(rt->qseeOut.va) + off, &info, sizeof info);
                    cb->args[cNib].b.size = sizeof(info);
                    cb->args[cNib + cNob + cNio].o = kFpFsMapId;
                    res = QTEE_MSG_OK;
                } else if (memObj == kFpCmdMemId && rt->qseeCmd.pa && rt->qseeCmd.size &&
                           off <= rt->qseeOut.size &&
                           sizeof(qtee_mapping_info) <= sz && sz <= rt->qseeOut.size - off) {
                    qtee_mapping_info info{rt->qseeCmd.pa, rt->qseeCmd.size, QCOM_SCM_PERM_RW};
                    memcpy(static_cast<uint8_t *>(rt->qseeOut.va) + off, &info, sizeof info);
                    cb->args[cNib].b.size = sizeof(info);
                    cb->args[cNib + cNob + cNio].o = kFpCmdMapId;
                    rt->cmdMapCalls++;
                    res = QTEE_MSG_OK;
                }
            }
        } else if (cb->cxt == QTEE_OBJ_PRIMORDIAL && cbOp == QTEE_PRIM_OP_YIELD) {
            IOSleep(1); res = QTEE_MSG_OK;
        } else if (cb->cxt == QTEE_OBJ_PRIMORDIAL && cbOp == QTEE_PRIM_OP_SLEEP && cNib >= 1) {
            uint32_t ms = 1;
            const uint32_t off = cb->args[0].b.offset;
            if (off <= rt->qseeOut.size - 4u && cb->args[0].b.size >= 4u)
                memcpy(&ms, static_cast<const uint8_t *>(rt->qseeOut.va) + off, 4);
            if (ms > 1000u) ms = 1000u;
            IOSleep(ms); res = QTEE_MSG_OK;
        } else if (cb->cxt == kFpRpmbCboId || cb->cxt == kFpGpfsCboId || cb->cxt == kFpFsCboId) {
            if (cbOp == QTEE_CBO_OP_REQUEST) {
                const int drc = (cb->cxt == kFpRpmbCboId) ? fpHandleRpmbDispatch(rt)
                              : (cb->cxt == kFpGpfsCboId) ? fpHandleGpfileDispatch(rt)
                                                          : fpHandleFsDispatch(rt);
                for (unsigned i = 0; i < cNob; ++i) {
                    const uint32_t off = cb->args[cNib + i].b.offset, sz = cb->args[cNib + i].b.size;
                    if (off <= rt->qseeOut.size && sz <= rt->qseeOut.size - off && sz)
                        memset(static_cast<uint8_t *>(rt->qseeOut.va) + off, 0, sz);
                    cb->args[cNib + i].b.size = (sz == 4u) ? 4u : 0u;
                }
                for (unsigned i = 0; i < cNoo; ++i) cb->args[cNib + cNob + cNio + i].o = QTEE_OBJ_NULL;
                res = (drc == 0) ? QTEE_MSG_OK : QTEE_MSG_ERROR;
            } else if (cbOp == QTEE_CBO_OP_WAIT) {
                res = QTEE_MSG_OK;
            }
        } else if (cb->cxt == kFpCredCboId) {
            bool boundsOk = true;
            const uint8_t *inPtr = nullptr;
            uint32_t inSz = 0u;
            uint8_t *outPtr = nullptr;
            uint32_t outCap = 0u;
            if (cNib >= 1u) {
                const uint32_t off = cb->args[0].b.offset;
                const uint32_t sz = cb->args[0].b.size;
                if (off <= rt->qseeOut.size && sz <= rt->qseeOut.size - off) {
                    inPtr = static_cast<const uint8_t *>(rt->qseeOut.va) + off;
                    inSz = sz;
                } else {
                    boundsOk = false;
                }
            }
            if (boundsOk && cNob >= 1u) {
                const uint32_t off = cb->args[cNib].b.offset;
                const uint32_t sz = cb->args[cNib].b.size;
                if (off <= rt->qseeOut.size && sz <= rt->qseeOut.size - off) {
                    outPtr = static_cast<uint8_t *>(rt->qseeOut.va) + off;
                    outCap = sz;
                } else {
                    boundsOk = false;
                }
            }
            if (!boundsOk) {
                res = QTEE_MSG_ERROR_INVALID;
            } else {
                uint32_t written = 0u;
                res = yudi_fp_iio_handle_cred_cb(cbOp, cNib, cNob, inPtr, inSz, outPtr, outCap,
                                                 &written, rt->credCbor, YUDI_FP_CRED_CBOR_BYTES);
                if (res == QTEE_MSG_OK && cNob >= 1u) {
                    cb->args[cNib].b.size = written;
                }
                for (unsigned i = 0; i < cNoo; ++i) cb->args[cNib + cNob + cNio + i].o = QTEE_OBJ_NULL;
            }
        } else {
            uint32_t ibW0 = 0, ibW1 = 0, ibW2 = 0, ibW3 = 0;
            if (cNib >= 1 && cb->args[0].b.offset <= rt->qseeOut.size) {
                const uint32_t off = cb->args[0].b.offset;
                const uint32_t sz = cb->args[0].b.size;
                const uint8_t *p = static_cast<const uint8_t *>(rt->qseeOut.va) + off;
                if (sz >= 4u && off <= rt->qseeOut.size - 4u) ibW0 = yudi_fp_get_le32(p + 0);
                if (sz >= 8u && off <= rt->qseeOut.size - 8u) ibW1 = yudi_fp_get_le32(p + 4);
                if (sz >= 12u && off <= rt->qseeOut.size - 12u) ibW2 = yudi_fp_get_le32(p + 8);
                if (sz >= 16u && off <= rt->qseeOut.size - 16u) ibW3 = yudi_fp_get_le32(p + 12);
            }
            IOLog("[yudi-fp] unhandled QTEE callback cxt=0x%x op=0x%x counts=0x%x ib0=[0x%x,0x%x,0x%x,0x%x]\n",
                  cb->cxt, cbOp, counts, ibW0, ibW1, ibW2, ibW3);
        }
        cb->result = res;
        if (cbEnd < rt->qseeOut.size)
            memset(static_cast<uint8_t *>(rt->qseeOut.va) + cbEnd, 0, rt->qseeOut.size - cbEnd);
        flushRange(rt->qseeOut.va, rt->qseeOut.size);
        r = scmCall(QCOM_SCM_FN_QTEE_CB_RSP, cbArgs, rt->qseeOut.pa, rt->qseeOut.size);
    }
    gFp.state.qsee_err = -60;
    return -5;
}

int qseeInvoke(FpRuntime *rt, uint32_t cxt, uint32_t op,
               const qtee_buf_desc *ib, unsigned nib,
               const qtee_buf_desc *ob, unsigned nob, uint32_t *obSizes,
               const uint32_t *io, unsigned nio,
               uint32_t *oo, unsigned noo) {
    return qseeInvokeWithIn(rt, rt->qseeIn, cxt, op, ib, nib, ob, nob, obSizes, io, nio, oo, noo);
}

void fpRegisterListeners(FpRuntime *rt) {
    if (!rt->clientEnv) return;
    if (!rt->regCbo) {
        const uint32_t uid = QTEE_UID_REG_LISTENER_CBO;
        const qtee_buf_desc ib = {&uid, nullptr, sizeof uid};
        uint32_t outObj = 0;
        if (qseeInvoke(rt, rt->clientEnv, QTEE_CLIENT_ENV_OP_OPEN, &ib, 1, nullptr, 0, nullptr,
                       nullptr, 0, &outObj, 1) == 0 && outObj) {
            rt->regCbo = outObj;
        }
    }
    if (!rt->regCbo) return;

    /* UFS RPMB listener (0x2000) */
    if (!rt->rpmbRegistered && fpRpmbInitDevice(rt) == 0) {
        if (!rt->rpmbScratch) rt->rpmbScratch = static_cast<uint8_t *>(IOMallocData(QTEE_RPMB_MAX_DATA_LEN));
        if (rt->rpmbScratch && (rt->rpmbBuf.va || allocDma(rt->rpmbBuf, QTEE_RPMB_BUF_ALLOC))) {
            int32_t shmErr = 0;
            if (!rt->shmEnabled || rt->rpmbBuf.hasShm || registerShm(rt->rpmbBuf, shmErr)) {
                const uint32_t svc = QTEE_RPMB_SERVICE_ID;
                const qtee_buf_desc ib = {&svc, nullptr, sizeof svc};
                const uint32_t io[2] = {kFpRpmbCboId, kFpRpmbMemId};
                if (qseeInvoke(rt, rt->regCbo, QTEE_REG_CBO_OP_REGISTER, &ib, 1, nullptr, 0, nullptr,
                               io, 2, nullptr, 0) == 0) {
                    rt->rpmbRegistered = true;
                    IOLog("[yudi-fp] UFS RPMB listener (0x2000) registered sectors=%u relWr=%u\n",
                          rt->rpmbSectors, rt->rpmbRelWr);
                }
            }
        }
    }

    /* GPFILE listener (0x7000) */
    if (!rt->gpfsRegistered) {
        if (rt->gpfsBuf.va || allocDma(rt->gpfsBuf, kFpFtsBufAlloc)) {
            int32_t shmErr = 0;
            if (!rt->shmEnabled || rt->gpfsBuf.hasShm || registerShm(rt->gpfsBuf, shmErr)) {
                const uint32_t svc = YUDI_FP_GPFILE_SERVICE_ID;
                const qtee_buf_desc ib = {&svc, nullptr, sizeof svc};
                const uint32_t io[2] = {kFpGpfsCboId, kFpGpfsMemId};
                if (qseeInvoke(rt, rt->regCbo, QTEE_REG_CBO_OP_REGISTER, &ib, 1, nullptr, 0, nullptr,
                               io, 2, nullptr, 0) == 0) {
                    rt->gpfsRegistered = true;
                    IOLog("[yudi-fp] GPFILE listener (0x7000) registered\n");
                }
            }
        }
    }

    /* FILE_SERVICE listener (0x000A) */
    if (!rt->fsRegistered) {
        if (rt->fsBuf.va || allocDma(rt->fsBuf, kFpFtsBufAlloc)) {
            int32_t shmErr = 0;
            if (!rt->shmEnabled || rt->fsBuf.hasShm || registerShm(rt->fsBuf, shmErr)) {
                const uint32_t svc = YUDI_FP_FILE_SERVICE_ID;
                const qtee_buf_desc ib = {&svc, nullptr, sizeof svc};
                const uint32_t io[2] = {kFpFsCboId, kFpFsMemId};
                if (qseeInvoke(rt, rt->regCbo, QTEE_REG_CBO_OP_REGISTER, &ib, 1, nullptr, 0, nullptr,
                               io, 2, nullptr, 0) == 0) {
                    rt->fsRegistered = true;
                    IOLog("[yudi-fp] FILE_SERVICE listener (0x000A) registered\n");
                }
            }
        }
    }
    if (rt->rpmbRegistered || rt->gpfsRegistered || rt->fsRegistered) {
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (lock) IOLockLock(lock);
        gFp.state.qsee_stage = YudiFpQseeListeners;
        if (lock) IOLockUnlock(lock);
    }
}

int sendTaCmdLocked(FpRuntime *rt, uint32_t targetId, uint32_t cmdId, uint32_t token,
                    uint32_t payloadLen, int32_t &taStatusOut) {
    if (!rt || !rt->appController || !rt->qseeCmd.va) return -19;
    uint8_t req[YUDI_GF_QSEE_REQ_BYTES];
    uint8_t rspIn[YUDI_GF_QSEE_RSP_BYTES];
    uint8_t reqOut[YUDI_GF_QSEE_REQ_BYTES];
    uint8_t rspOut[YUDI_GF_QSEE_RSP_BYTES];
    if (!yudi_gf_pack_qsee_req(req, rt->qseeCmd.pa, rt->qseeCmd.size,
                               token ? token : ++rt->cmdToken,
                               targetId, nowMs(), cmdId, payloadLen)) {
        return -22;
    }
    memset(rspIn, 0, sizeof rspIn);
    memset(reqOut, 0, sizeof reqOut);
    memset(rspOut, 0, sizeof rspOut);
    const uint32_t regLen = yudi_gf_shm_reg_len(payloadLen);
    flushRange(rt->qseeCmd.va, regLen);

    const uint32_t is64 = 1u;
    const uint32_t embOff = 0u;
    const qtee_buf_desc cib[4] = {
        {req, nullptr, sizeof req},
        {rspIn, nullptr, sizeof rspIn},
        {&embOff, nullptr, sizeof embOff},
        {&is64, nullptr, sizeof is64},
    };
    const qtee_buf_desc cob[2] = {
        {nullptr, reqOut, sizeof reqOut},
        {nullptr, rspOut, sizeof rspOut},
    };
    const uint32_t cio[4] = {kFpCmdMemId, QTEE_OBJ_NULL, QTEE_OBJ_NULL, QTEE_OBJ_NULL};
    uint32_t cobSizes[2] = {0, 0};
    const int rc = qseeInvoke(rt, rt->appController, QTEE_COMPAT_OP_SEND_REQ, cib, 4, cob, 2, cobSizes,
                              cio, 4, nullptr, 0);
    flushRange(rt->qseeCmd.va, regLen);
    if (rc != 0 || cobSizes[1] < YUDI_GF_QSEE_RSP_BYTES) return rc ? rc : -6;
    int32_t taRes = -1, transStatus = -1;
    if (yudi_gf_unpack_qsee_rsp(rspOut, &taRes, &transStatus) != 0) {
        taStatusOut = transStatus;
        return -5;
    }
    taStatusOut = taRes;
    return 0;
}

void setQseeStageLocked(int32_t stage, int32_t err, bool setErr = false) {
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (lock) IOLockLock(lock);
    gFp.state.qsee_stage = stage;
    if (setErr) gFp.state.qsee_err = err;
    if (lock) IOLockUnlock(lock);
}

bool fpObtainClientEnv(FpRuntime *rt) {
    const uint64_t ts = nowMs();
    (void)yudi_fp_pack_cbor_creds(rt->credCbor, ts ? ts : 1ULL);
    uint8_t zeroCred[YUDI_FP_LEGACY_CRED_BYTES];
    memset(zeroCred, 0, sizeof zeroCred);

    uint32_t clientEnv = 0;
    uint8_t winMode = 0;
    for (uint8_t mode = 1u; mode <= 5u; ++mode) {
        clientEnv = 0;
        int rc = -1;
        if (mode == 1u) {
            const uint32_t inObj = kFpCredCboId;
            rc = qseeInvoke(rt, QTEE_OBJ_ROOT, YUDI_FP_CLIENT_ENV_OP_REG_CLIENT,
                            nullptr, 0, nullptr, 0, nullptr, &inObj, 1, &clientEnv, 1);
        } else if (mode == 2u) {
            const qtee_buf_desc ib = {rt->credCbor, nullptr, YUDI_FP_CRED_CBOR_BYTES};
            rc = qseeInvoke(rt, QTEE_OBJ_ROOT, YUDI_FP_CLIENT_ENV_OP_REG_LEGACY,
                            &ib, 1, nullptr, 0, nullptr, nullptr, 0, &clientEnv, 1);
        } else if (mode == 3u) {
            const qtee_buf_desc ib = {zeroCred, nullptr, sizeof zeroCred};
            rc = qseeInvoke(rt, QTEE_OBJ_ROOT, YUDI_FP_CLIENT_ENV_OP_REG_LEGACY,
                            &ib, 1, nullptr, 0, nullptr, nullptr, 0, &clientEnv, 1);
        } else if (mode == 4u) {
            const uint32_t inObj = kFpCredCboId;
            rc = qseeInvoke(rt, QTEE_OBJ_ROOT, YUDI_FP_CLIENT_ENV_OP_REG_WITH_CRED,
                            nullptr, 0, nullptr, 0, nullptr, &inObj, 1, &clientEnv, 1);
        } else {
            const uint32_t inObj = QTEE_OBJ_NULL;
            rc = qseeInvoke(rt, QTEE_OBJ_ROOT, YUDI_FP_CLIENT_ENV_OP_REG_WITH_CRED,
                            nullptr, 0, nullptr, 0, nullptr, &inObj, 1, &clientEnv, 1);
        }
        if (rc == 0 && clientEnv != 0) {
            winMode = mode;
            break;
        }
    }
    if (winMode != 0u && clientEnv != 0) {
        rt->clientEnv = clientEnv;
        rt->credMode = winMode;
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (lock) IOLockLock(lock);
        gFp.state.qsee_stage = YudiFpQseeClientEnv;
        gFp.state.qsee_err = 0;
        gFp.state.qsee_res = 0;
        if (lock) IOLockUnlock(lock);
        IOLog("[yudi-fp] QTEE clientEnv=0x%x mode=%u\n", clientEnv, winMode);
        return true;
    }
    IOLog("[yudi-fp] QTEE clientEnv failed qerr=%d qres=0x%x\n", gFp.state.qsee_err, gFp.state.qsee_res);
    setQseeStageLocked(-2, 0);
    return false;
}

int fpLoadGfyudiFromBuf(FpRuntime *rt, const uint8_t *fwBuf, uint64_t fwSize, uint32_t &taObjOut) {
    taObjOut = 0u;
    if (!rt || !rt->appLoader || !fwBuf || !fwSize || fwSize > YUDI_GF_TA_MAX_FW_BYTES) return -22;
    /* Transient 6.25 MiB LOAD_BUF DMA: RAII ScopedDma guarantees immediate SHM_DELETE + free
     * on BOTH success and every error path! */
    ScopedDma loadIn;
    loadIn.shmFlag = &rt->shmEnabled;
    if (!allocDma(loadIn.buf, YUDI_GF_QSEE_LOAD_DMA_BYTES)) {
        setQseeStageLocked(-5, -12, true);
        return -12;
    }
    if (rt->shmEnabled) {
        int32_t shmErr = 0;
        if (!registerShm(loadIn.buf, shmErr)) {
            setQseeStageLocked(-5, shmErr, true);
            return -12;
        }
    }
    static const char kAppName[7] = "gfyudi";
    uint8_t distName[256];
    memset(distName, 0, sizeof distName);
    const qtee_buf_desc ib6[2] = {
        {fwBuf, nullptr, static_cast<uint32_t>(fwSize)},
        {kAppName, nullptr, sizeof(kAppName) - 1u},
    };
    const qtee_buf_desc ob[1] = {{nullptr, distName, sizeof distName}};
    uint32_t obLen = 0u;
    uint32_t taObj = 0u;
    int loadRc = qseeInvokeWithIn(rt, loadIn.buf, rt->appLoader, QTEE_LOADER_OP_LOAD_BUF,
                                  ib6, 2, ob, 1, &obLen, nullptr, 0, &taObj, 1);
    if (loadRc == -3 && gFp.state.qsee_res == YUDI_FP_LOADER_ERR_ALREADY_LOADED) {
        const qtee_buf_desc nameIb6 = {kAppName, nullptr, sizeof(kAppName) - 1u};
        loadRc = qseeInvoke(rt, rt->appLoader, YUDI_FP_LOADER_OP_LOOKUP_TA,
                            &nameIb6, 1, nullptr, 0, nullptr, nullptr, 0, &taObj, 1);
    } else if (loadRc == -3) {
        memset(distName, 0, sizeof distName);
        const qtee_buf_desc ib7[2] = {
            {fwBuf, nullptr, static_cast<uint32_t>(fwSize)},
            {kAppName, nullptr, sizeof(kAppName)},
        };
        obLen = 0u;
        taObj = 0u;
        loadRc = qseeInvokeWithIn(rt, loadIn.buf, rt->appLoader, QTEE_LOADER_OP_LOAD_BUF,
                                  ib7, 2, ob, 1, &obLen, nullptr, 0, &taObj, 1);
    }
    taObjOut = taObj;
    return loadRc;
}

void fpReleaseTaObj(FpRuntime *rt, uint32_t &taObj) {
    if (rt && taObj != 0u) {
        (void)qseeInvoke(rt, taObj, QTEE_OP_RELEASE, nullptr, 0, nullptr, 0, nullptr,
                         nullptr, 0, nullptr, 0);
        taObj = 0u;
    }
}

/* Failure-only read-only dumper for SM8475 TZ diagnostic log ring (tz-log@146AA720).
 * Must be called with gFp.cmdLock UNLOCKED. Zero static globals. */
void fpDumpTzLogOnFailure() {
    if (!yudi_fp_tz_log_span_valid(YUDI_FP_TZ_LOG_MAP_BASE_16K, YUDI_FP_TZ_LOG_MAP_BYTES_16K,
                                   YUDI_FP_TZ_LOG_PA, YUDI_FP_TZ_LOG_BYTES)) {
        return;
    }
    constexpr size_t kScratchBytes = static_cast<size_t>(YUDI_FP_TZ_LOG_BYTES) + YUDI_FP_TZ_LOG_TAIL_MAX;
    uint8_t *scratch = static_cast<uint8_t *>(IOMallocData(kScratchBytes));
    if (!scratch) return;
    memset(scratch, 0, kScratchBytes);
    uint8_t *raw = scratch;
    char *tailBuf = reinterpret_cast<char *>(scratch + YUDI_FP_TZ_LOG_BYTES);

    IODeviceMemory *mem = IODeviceMemory::withRange(YUDI_FP_TZ_LOG_MAP_BASE_16K, YUDI_FP_TZ_LOG_MAP_BYTES_16K);
    if (!mem) {
        IOFreeData(scratch, kScratchBytes);
        return;
    }
    IOMemoryMap *map = mem->map(static_cast<IOOptionBits>(kIOMapAnywhere) |
                                static_cast<IOOptionBits>(kIOMapInhibitCache) |
                                static_cast<IOOptionBits>(kIOMapReadOnly));
    mem->release();
    if (!map) {
        IOFreeData(scratch, kScratchBytes);
        return;
    }
    const uintptr_t va = static_cast<uintptr_t>(map->getVirtualAddress());
    const IOByteCount mapLen = map->getLength();
    if (!va || mapLen < static_cast<IOByteCount>(YUDI_FP_TZ_LOG_MAP_OFF) + YUDI_FP_TZ_LOG_BYTES) {
        map->release();
        IOFreeData(scratch, kScratchBytes);
        return;
    }
    /* Byte-wise volatile copy is safe on Device-nGnRnE MMIO (no unaligned vector loads). */
    volatile const uint8_t *src = reinterpret_cast<volatile const uint8_t *>(va + YUDI_FP_TZ_LOG_MAP_OFF);
    for (uint32_t i = 0u; i < YUDI_FP_TZ_LOG_BYTES; ++i) {
        raw[i] = src[i];
    }
    map->release();

    const uint32_t magic = yudi_fp_get_le32(raw + 0x00u);
    const uint32_t ver = yudi_fp_get_le32(raw + 0x04u);
    const uint32_t ringOff = yudi_fp_get_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF);
    const uint32_t ringLen = yudi_fp_get_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN);
    uint32_t wrap = 0u, off = 0u;
    if (ver >= YUDI_FP_TZ_DIAG_VER_V9_2 && ringOff >= 0x30u && ringOff <= YUDI_FP_TZ_LOG_BYTES) {
        wrap = yudi_fp_get_le32(raw + ringOff - 8u);
        off = yudi_fp_get_le32(raw + ringOff - 4u);
    } else if (ver < YUDI_FP_TZ_DIAG_VER_V9_2 && ringOff >= 0x2cu && ringOff <= YUDI_FP_TZ_LOG_BYTES) {
        off = yudi_fp_get_le16(raw + ringOff - 4u);
        wrap = yudi_fp_get_le16(raw + ringOff - 2u);
    }
    IOLog("[yudi-fp] tz-log hdr magic=0x%x ver=0x%x ring_off=0x%x ring_len=0x%x wrap=%u off=%u\n",
          magic, ver, ringOff, ringLen, wrap, off);

    const size_t tailLen = yudi_fp_extract_tz_log_tail(raw, YUDI_FP_TZ_LOG_BYTES, tailBuf, YUDI_FP_TZ_LOG_TAIL_MAX);
    if (tailLen > 0u) {
        unsigned lines = 0u;
        char *p = tailBuf + yudi_fp_tz_log_tail_last_lines(tailBuf, tailLen, 12u);
        while (*p && lines < 12u) {
            char *nl = p;
            while (*nl && *nl != '\n') ++nl;
            const char saved = *nl;
            *nl = '\0';
            if (*p) {
                IOLog("[yudi-fp] tz-log: %s\n", p);
                lines++;
            }
            if (!saved) break;
            p = nl + 1;
        }
    }
    IOFreeData(scratch, kScratchBytes);
}

void probeQseeChannel(FpRuntime *rt) {
    if (!allocDma(rt->qseeIn, kFpQseeInBytes) || !allocDma(rt->qseeOut, kFpQseeOutBytes)) {
        setQseeStageLocked(-1, -12, true); return;
    }
    const ScmRes en = scmCall(QCOM_SCM_FN_SHM_ENABLE, 0);
    if (en.x0 != 0) {
        /* If already enabled earlier in boot, proceed with shmEnabled=true. */
        rt->shmEnabled = true;
    } else {
        rt->shmEnabled = (en.x1 != QCOM_SHM_BRIDGE_NOTSUPP);
    }
    if (rt->shmEnabled) {
        int32_t shmErr = 0;
        if (!registerShm(rt->qseeIn, shmErr) || !registerShm(rt->qseeOut, shmErr)) {
            setQseeStageLocked(-1, shmErr, true); return;
        }
    }
    setQseeStageLocked(YudiFpQseeShmReady, 0);

    if (!fpObtainClientEnv(rt)) return;

    const uint32_t loaderUid = QTEE_UID_QSEECOM_LOADER;
    const qtee_buf_desc loaderIb = {&loaderUid, nullptr, sizeof loaderUid};
    uint32_t appLoader = 0;
    const int loaderRc = qseeInvoke(rt, rt->clientEnv, QTEE_CLIENT_ENV_OP_OPEN, &loaderIb, 1,
                                    nullptr, 0, nullptr, nullptr, 0, &appLoader, 1);
    IOLog("[yudi-fp] QTEE appLoader=0x%x rc=%d qerr=%d qres=0x%x\n",
          appLoader, loaderRc, gFp.state.qsee_err, gFp.state.qsee_res);
    if (loaderRc != 0 || !appLoader) {
        setQseeStageLocked(-3, 0); return;
    }
    rt->appLoader = appLoader;
    setQseeStageLocked(YudiFpQseeLoaderReady, 0);

    fpRegisterListeners(rt);

    if (!&sheng_fw_open || !&sheng_fw_read || !&sheng_fw_close) {
        setQseeStageLocked(YudiFpQseeFwMissing, 0); return;
    }
    void *file = nullptr;
    uint64_t fwSize = 0;
    int openRc = -1;
    for (unsigned tries = 0; tries < 40 && !file; ++tries) {
        openRc = sheng_fw_open("modem:gfyudi", &file, &fwSize);
        if (openRc == 0 && file) break;
        file = nullptr;
        IOSleep(250);
    }
    if (openRc != 0 || !file || !fwSize || fwSize > YUDI_GF_TA_MAX_FW_BYTES) {
        if (file) sheng_fw_close(file);
        setQseeStageLocked(YudiFpQseeFwMissing, openRc ? -openRc : -22, true);
        return;
    }
    ScopedIoData fwBuf;
    fwBuf.ptr = static_cast<uint8_t *>(IOMallocData(static_cast<size_t>(fwSize)));
    if (!fwBuf.ptr) { sheng_fw_close(file); setQseeStageLocked(-4, -12, true); return; }
    fwBuf.size = static_cast<size_t>(fwSize);
    const int readRc = sheng_fw_read(file, 0, fwBuf.ptr, fwBuf.size);
    sheng_fw_close(file);
    if (readRc != 0) {
        setQseeStageLocked(-4, -readRc, true); return;
    }
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (lock) IOLockLock(lock);
    gFp.state.qsee_fw_bytes = static_cast<uint32_t>(fwSize);
    if (lock) IOLockUnlock(lock);

    uint32_t taObj = 0u;
    const int loadRc = fpLoadGfyudiFromBuf(rt, fwBuf.ptr, fwSize, taObj);
    if (loadRc == 0 && taObj != 0u) {
        if (lock) IOLockLock(lock);
        rt->appController = taObj;
        gFp.state.qsee_ta_obj = taObj;
        gFp.state.qsee_err = 0;
        gFp.state.qsee_res = 0;
        gFp.state.ta_ver_rc = -1;
        gFp.state.ta_sensor_rc = -1;
        gFp.state.qsee_stage = YudiFpQseeTaLoaded;
        if (lock) IOLockUnlock(lock);
    }
    IOLog("[yudi-fp] QTEE gfyudi load rc=%d taObj=0x%x fw=%llu qerr=%d qres=0x%x\n",
          loadRc, taObj, static_cast<unsigned long long>(fwSize), gFp.state.qsee_err, gFp.state.qsee_res);
    if (loadRc != 0 || !taObj) {
        setQseeStageLocked(-5, 0);
        return;
    }

    /* Permanent 384 KiB qseeCmd mapped strictly < 4 GiB in UEFI DXE Heap slot [0xFB300000, 0xFB400000). */
    int32_t cmdShmErr = 0;
    if (!mapLowCmdDma(rt->qseeCmd, YUDI_FP_QSEE_CMD_LOW_PA, YUDI_GF_QSEE_CMD_DMA_BYTES)) {
        cmdShmErr = -12;
        IOLog("[yudi-fp] QTEE qseeCmd pa=0x%llx sz=0x%x shm=0 handle=0x0 err=%d\n",
              static_cast<unsigned long long>(YUDI_FP_QSEE_CMD_LOW_PA),
              YUDI_GF_QSEE_CMD_DMA_BYTES, cmdShmErr);
        setQseeStageLocked(YudiFpQseeTaLoaded, cmdShmErr, true);
        return;
    }
    if (rt->shmEnabled) {
        if (!registerShm(rt->qseeCmd, cmdShmErr)) {
            const uint64_t failPa = rt->qseeCmd.pa;
            const uint32_t failSz = rt->qseeCmd.size;
            freeDma(rt->qseeCmd, rt->shmEnabled);
            IOLog("[yudi-fp] QTEE qseeCmd pa=0x%llx sz=0x%x shm=0 handle=0x0 err=%d\n",
                  static_cast<unsigned long long>(failPa), failSz, cmdShmErr);
            setQseeStageLocked(YudiFpQseeTaLoaded, cmdShmErr, true);
            return;
        }
    }
    IOLog("[yudi-fp] QTEE qseeCmd pa=0x%llx sz=0x%x shm=%u handle=0x%llx err=0\n",
          static_cast<unsigned long long>(rt->qseeCmd.pa), rt->qseeCmd.size,
          rt->qseeCmd.hasShm ? 1u : 0u, static_cast<unsigned long long>(rt->qseeCmd.shmHandle));

    if (lock) IOLockLock(lock);
    gFp.state.cmd_buf_bytes = rt->qseeCmd.size;

    /* 1. GF_CMD_DETECT_SENSOR (1000, 544 B) FIRST (with one GPIO 41 reset retry on non-zero/reset_flag). */
    uint32_t detLen = yudi_gf_pack_detect_sensor(static_cast<uint8_t *>(rt->qseeCmd.va),
                                                 rt->qseeCmd.size, 0u);
    int32_t detStatus = -1;
    int detInvokeRc = detLen ? sendTaCmdLocked(rt, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_DETECT_SENSOR, 0,
                                               detLen, detStatus) : -22;
    if (detInvokeRc == 0 &&
        (detStatus != 0 || yudi_gf_hdr_reset_flag(static_cast<const uint8_t *>(rt->qseeCmd.va), detLen) == 1u)) {
        if (lock) IOLockUnlock(lock);
        hwResetSet(&gFp, 0);
        IOSleep(YUDI_FP_RESET_LOW_MS);
        hwResetSet(&gFp, 1);
        IOSleep(YUDI_FP_RESET_HIGH_MS);
        if (lock) IOLockLock(lock);
        gFp.state.reset_count++;
        syncStats();
        detLen = yudi_gf_pack_detect_sensor(static_cast<uint8_t *>(rt->qseeCmd.va),
                                            rt->qseeCmd.size, 0u);
        detStatus = -1;
        detInvokeRc = detLen ? sendTaCmdLocked(rt, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_DETECT_SENSOR, 0,
                                               detLen, detStatus) : -22;
    }
    uint32_t cmdNz = 0u;
    if (detLen) {
        const auto *cmdBytes = static_cast<const uint8_t *>(rt->qseeCmd.va);
        for (uint32_t i = 0u; i < detLen; ++i) {
            if (cmdBytes[i] != 0u) cmdNz++;
        }
    }
    int32_t detHdrRc = -1;
    uint32_t detRstFlag = 0u, detChip = 0u, detMaxF = 0u, detHat = 0u, detSp = 0u;
    if (detInvokeRc == 0) {
        const auto *cmdBytes = static_cast<const uint8_t *>(rt->qseeCmd.va);
        detHdrRc = yudi_gf_hdr_result(cmdBytes, detLen);
        detRstFlag = yudi_gf_hdr_reset_flag(cmdBytes, detLen);
        detChip = yudi_fp_get_le32(cmdBytes + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_CHIP_TYPE);
        detMaxF = yudi_fp_get_le32(cmdBytes + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_MAX_FINGERS);
        detHat = cmdBytes[YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_AUTH_TOKEN_FLAG];
        detSp = yudi_fp_get_le32(cmdBytes + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_SINGLE_PASS_IRQ);
        gFp.state.ta_sensor_rc = detStatus;
        if (detStatus == 0) {
            gFp.state.qsee_stage = YudiFpQseeSensorInit;
            gFp.state.ta_ready = 1u;
        }
    }

    /* 2. Optional GF_CMD_GET_DEV_INFO (1089, 5504 B) SECOND, only if DETECT_SENSOR succeeded.
     * On QTEE_ERR_DEFUNCT (-90), release dead TA, reload from fwBuf, and re-verify DETECT_SENSOR. */
    int verInvokeRc = -1;
    int32_t verStatus = -1;
    uint32_t reloads = 0u;
    if (gFp.state.ta_ready == 1u) {
        memset(rt->qseeCmd.va, 0, YUDI_GF_LEN_GET_DEV_INFO);
        verInvokeRc = sendTaCmdLocked(rt, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_GET_DEV_INFO, 0,
                                      YUDI_GF_LEN_GET_DEV_INFO, verStatus);
        if (verInvokeRc == 0) {
            gFp.state.ta_ver_rc = verStatus;
            if (verStatus == 0) {
                yudi_gf_extract_dev_info_ver(static_cast<const uint8_t *>(rt->qseeCmd.va),
                                             YUDI_GF_LEN_GET_DEV_INFO,
                                             gFp.state.ta_ver, sizeof(gFp.state.ta_ver));
            }
        } else if (verInvokeRc == -3 && gFp.state.qsee_res == YUDI_FP_QTEE_ERR_DEFUNCT) {
            uint32_t deadTa = rt->appController;
            rt->appController = 0u;
            gFp.state.qsee_ta_obj = 0u;
            gFp.state.ta_ready = 0u;
            gFp.state.ta_sensor_rc = -1;
            gFp.state.qsee_stage = YudiFpQseeTaLoaded;
            if (lock) IOLockUnlock(lock);

            fpReleaseTaObj(rt, deadTa);
            uint32_t newTa = 0u;
            const int reloadRc = fpLoadGfyudiFromBuf(rt, fwBuf.ptr, fwSize, newTa);
            reloads++;

            if (lock) IOLockLock(lock);
            if (reloadRc == 0 && newTa != 0u) {
                rt->appController = newTa;
                gFp.state.qsee_ta_obj = newTa;
                gFp.state.qsee_err = 0;
                gFp.state.qsee_res = 0;
                detLen = yudi_gf_pack_detect_sensor(static_cast<uint8_t *>(rt->qseeCmd.va),
                                                    rt->qseeCmd.size, 0u);
                int32_t reDetStatus = -1;
                const int reDetRc = detLen ? sendTaCmdLocked(rt, YUDI_GF_TARGET_MAIN,
                                                             YUDI_GF_CMD_DETECT_SENSOR, 0,
                                                             detLen, reDetStatus) : -22;
                detInvokeRc = reDetRc;
                gFp.state.ta_sensor_rc = (reDetRc == 0) ? reDetStatus : -1;
                if (reDetRc == 0 && reDetStatus == 0) {
                    gFp.state.qsee_stage = YudiFpQseeSensorInit;
                    gFp.state.ta_ready = 1u;
                }
            } else {
                gFp.state.qsee_stage = -5;
                gFp.state.ta_sensor_rc = -1;
                detInvokeRc = reloadRc ? reloadRc : -5;
            }
        }
    }

    const int32_t logVerRc = gFp.state.ta_ver_rc;
    const int32_t logDetRc = gFp.state.ta_sensor_rc;
    const uint32_t logReady = gFp.state.ta_ready;
    const uint32_t logMaps = rt->cmdMapCalls;
    char logVer[48];
    strlcpy(logVer, gFp.state.ta_ver[0] ? gFp.state.ta_ver : "none", sizeof logVer);
    if (lock) IOLockUnlock(lock);
    fwBuf.reset();

    IOLog("[yudi-fp] QTEE gfyudi init det_irc=%d det_rc=%d hdr=%d rst=%u chip=%u maxf=%u hat=%u sp=%u cmd_nz=%u ver_irc=%d ver_rc=%d ver=%s reloads=%u ta_ready=%u maps=%u\n",
          detInvokeRc, logDetRc, detHdrRc, detRstFlag, detChip, detMaxF, detHat, detSp,
          cmdNz, verInvokeRc, logVerRc, logVer, reloads, logReady, logMaps);
    if (!logReady) fpDumpTzLogOnFailure();
}

/* ---- 26C5035r com.apple.driver.AppleCredentialManager BIOMETRY_MATCHED injection ---- */
constexpr uint64_t kAcmContextCreateWithExternalFormOff = 0x7b340;
constexpr uint64_t kAcmContextDeleteOff = 0x7b420;
constexpr uint64_t kAcmCredentialCreateOff = 0x7bc68;
constexpr uint64_t kAcmCredentialDeleteOff = 0x7bd20;
constexpr uint64_t kAcmCredentialSetPropertyOff = 0x74680;
constexpr uint64_t kAcmLibCallAddCredentialWithScopeOff = 0x73110;
constexpr uint64_t kAcmProcessRawCommandOff = 0xd280;
constexpr uint64_t kAcmEnvSetVariableOff = 0x374f0;

uint64_t yudi_fp_call4(uintptr_t fn, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3) {
    register uint64_t x0 __asm__("x0") = a0;
    register uint64_t x1 __asm__("x1") = a1;
    register uint64_t x2 __asm__("x2") = a2;
    register uint64_t x3 __asm__("x3") = a3;
    register uintptr_t x16 __asm__("x16") = fn;
    __asm__ volatile("blr x16"
                     : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3)
                     : "r"(x16)
                     : "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12",
                       "x13", "x14", "x15", "x17", "x30", "memory", "cc");
    return x0;
}

uint64_t yudi_fp_call5(uintptr_t fn, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3, uint64_t a4) {
    register uint64_t x0 __asm__("x0") = a0;
    register uint64_t x1 __asm__("x1") = a1;
    register uint64_t x2 __asm__("x2") = a2;
    register uint64_t x3 __asm__("x3") = a3;
    register uint64_t x4 __asm__("x4") = a4;
    register uintptr_t x16 __asm__("x16") = fn;
    __asm__ volatile("blr x16"
                     : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3), "+r"(x4)
                     : "r"(x16)
                     : "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12",
                       "x13", "x14", "x15", "x17", "x30", "memory", "cc");
    return x0;
}

typedef int (*YudiFpAcmTransport)(void *transportCtx, uint8_t opcode, void *reserved,
                                  const void *inData, size_t inLen, void *outData, size_t *ioOutLen);

int yudi_fp_acm_transport(void *transportCtx, uint8_t opcode, void *reserved,
                          const void *inData, size_t inLen, void *outData, size_t *ioOutLen) {
    (void)reserved;
    auto *api = static_cast<const FpAcmApi *>(transportCtx);
    if (!api || !api->processRawCommand) return -1;
    if (inLen > 4096u) return -3;
    const size_t total = 8u + inLen;
    uint8_t *cmd = static_cast<uint8_t *>(IOMallocData(total));
    if (!cmd) return -5;
    const uint32_t magic = 0x53435244u;
    memcpy(cmd, &magic, 4u);
    cmd[4] = opcode;
    cmd[5] = 0u;
    cmd[6] = 0u;
    cmd[7] = 0x02u;
    if (inData && inLen > 0u) memcpy(cmd + 8u, inData, inLen);
    uint32_t outLen32 = ioOutLen ? static_cast<uint32_t>(*ioOutLen) : 0u;
    const int rc = static_cast<int>(yudi_fp_call5(api->processRawCommand,
                                                  reinterpret_cast<uintptr_t>(cmd), total,
                                                  reinterpret_cast<uintptr_t>(outData),
                                                  reinterpret_cast<uintptr_t>(&outLen32),
                                                  0xFFFFFFFFFFFFFFFFull));
    if (ioOutLen) *ioOutLen = outLen32;
    IOFreeData(cmd, total);
    return rc;
}

uint64_t yudi_fp_acm_transport_bits(void) {
#if __has_feature(ptrauth_calls)
    void *transport = ptrauth_strip(reinterpret_cast<void *>(&yudi_fp_acm_transport),
                                    ptrauth_key_function_pointer);
    transport = ptrauth_sign_unauthenticated(transport, ptrauth_key_function_pointer, 0xc82);
    uint64_t bits;
    memcpy(&bits, &transport, sizeof(bits));
    return bits;
#else
    YudiFpAcmTransport transport = &yudi_fp_acm_transport;
    uint64_t bits;
    memcpy(&bits, &transport, sizeof(bits));
    return bits;
#endif
}

bool yudi_fp_resolve_acm_api(FpRuntime *rt) {
    if (!rt) return false;
    if (__atomic_load_n(&rt->acmApiReady, __ATOMIC_ACQUIRE) != 0u) return true;
    OSKextLoadedKextSummaryHeader *summaries = gLoadedKextSummaries;
    if (!summaries) {
        IOLog("[yudi-fp] ACM kext summaries unavailable\n");
        return false;
    }
    uintptr_t textExec = 0;
    size_t textExecSize = 0;
    for (uint32_t i = 0; i < summaries->numSummaries; ++i) {
        OSKextLoadedKextSummary *summary = &summaries->summaries[i];
        if (strncmp(summary->name, "com.apple.driver.AppleCredentialManager", sizeof(summary->name)) == 0) {
            textExec = static_cast<uintptr_t>(summary->text_exec_address);
            textExecSize = static_cast<size_t>(summary->text_exec_size);
            break;
        }
    }
    if (!textExec) {
        IOLog("[yudi-fp] AppleCredentialManager kext not found\n");
        return false;
    }
    struct Entry { uintptr_t *slot; uint64_t offset; };
    FpAcmApi api{};
    const Entry entries[] = {
        {&api.contextCreateWithExternalForm, kAcmContextCreateWithExternalFormOff},
        {&api.contextDelete, kAcmContextDeleteOff},
        {&api.contextAddCredentialWithScope, kAcmLibCallAddCredentialWithScopeOff},
        {&api.credentialCreate, kAcmCredentialCreateOff},
        {&api.credentialDelete, kAcmCredentialDeleteOff},
        {&api.credentialSetProperty, kAcmCredentialSetPropertyOff},
        {&api.processRawCommand, kAcmProcessRawCommandOff},
        {&api.envSetVariable, kAcmEnvSetVariableOff},
    };
    for (const Entry &entry : entries) {
        if (entry.offset >= textExecSize) {
            IOLog("[yudi-fp] ACM symbol offset 0x%llx outside kext\n", entry.offset);
            return false;
        }
        const uintptr_t addr = textExec + static_cast<uintptr_t>(entry.offset);
        if (*reinterpret_cast<volatile uint32_t *>(addr) != 0xd503245fu) {
            IOLog("[yudi-fp] ACM symbol offset 0x%llx failed bti c check at %p\n",
                  entry.offset, reinterpret_cast<void *>(addr));
            return false;
        }
        *entry.slot = addr;
    }
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (lock) IOLockLock(lock);
    if (__atomic_load_n(&rt->acmApiReady, __ATOMIC_RELAXED) == 0u) {
        rt->acmApi = api;
        __atomic_store_n(&rt->acmApiReady, 1u, __ATOMIC_RELEASE);
    }
    if (lock) IOLockUnlock(lock);
    return true;
}

int yudi_fp_acm_add_match(FpRuntime *rt, const FpAcmWireReq *in) {
    if (!rt || !in || in->acm_context_len == 0u || in->acm_context_len > sizeof(in->acm_context))
        return EINVAL;
    if (!yudi_fp_resolve_acm_api(rt)) return ENOTSUP;
    const FpAcmApi &api = rt->acmApi;
    void *ctx = reinterpret_cast<void *>(static_cast<uintptr_t>(
        yudi_fp_call4(api.contextCreateWithExternalForm,
                      reinterpret_cast<uintptr_t>(in->acm_context), in->acm_context_len, 0, 0)));
    if (!ctx) {
        IOLog("[yudi-fp] ACM context external form rejected len=%u\n", in->acm_context_len);
        return EINVAL;
    }
    void *cred = nullptr;
    int rc = static_cast<int>(yudi_fp_call4(api.credentialCreate,
                                            YUDI_FP_ACM_CRED_TYPE_BIOMETRY_MATCHED,
                                            reinterpret_cast<uintptr_t>(&cred), 0, 0));
    if (rc != 0 || !cred) {
        if (cred) (void)yudi_fp_call4(api.credentialDelete, reinterpret_cast<uintptr_t>(cred), 0, 0, 0);
        (void)yudi_fp_call4(api.contextDelete, reinterpret_cast<uintptr_t>(ctx), false, 0, 0);
        return rc ? rc : ENOMEM;
    }
    uint32_t bioFlags = YUDI_FP_ACM_BIO_FLAG_TOUCHID;
    uint32_t uid = in->user_id;
    if (rc == 0) rc = static_cast<int>(yudi_fp_call4(api.credentialSetProperty, reinterpret_cast<uintptr_t>(cred),
                                                     YUDI_FP_ACM_PROP_BIO_FLAGS, reinterpret_cast<uintptr_t>(&bioFlags), sizeof(bioFlags)));
    if (rc == 0) rc = static_cast<int>(yudi_fp_call4(api.credentialSetProperty, reinterpret_cast<uintptr_t>(cred),
                                                     YUDI_FP_ACM_PROP_BIO_IDENTITY_UUID, reinterpret_cast<uintptr_t>(in->identity_uuid), 16u));
    if (rc == 0) rc = static_cast<int>(yudi_fp_call4(api.credentialSetProperty, reinterpret_cast<uintptr_t>(cred),
                                                     YUDI_FP_ACM_PROP_BIO_CATACOMB_UUID, reinterpret_cast<uintptr_t>(in->catacomb_uuid), 16u));
    if (rc == 0) rc = static_cast<int>(yudi_fp_call4(api.credentialSetProperty, reinterpret_cast<uintptr_t>(cred),
                                                     YUDI_FP_ACM_PROP_BIO_DB_HASH, reinterpret_cast<uintptr_t>(in->db_hash), 32u));
    if (rc == 0) rc = static_cast<int>(yudi_fp_call4(api.credentialSetProperty, reinterpret_cast<uintptr_t>(cred),
                                                     YUDI_FP_ACM_PROP_BIO_USER_ID, reinterpret_cast<uintptr_t>(&uid), sizeof(uid)));
    if (rc == 0) rc = static_cast<int>(yudi_fp_call4(api.credentialSetProperty, reinterpret_cast<uintptr_t>(cred),
                                                     YUDI_FP_ACM_PROP_KEYBAG_UUID, reinterpret_cast<uintptr_t>(in->keybag_uuid), 16u));
    if (rc == 0) {
        uint8_t biometryMask = 1u;
        const int envRc = static_cast<int>(yudi_fp_call4(api.envSetVariable, 0x10000000000ull, 6u,
                                                         reinterpret_cast<uintptr_t>(&biometryMask), sizeof(biometryMask)));
        if (envRc != 0) IOLog("[yudi-fp] ACM biometry availability set failed rc=%d\n", envRc);
    }
    if (rc == 0) {
        rc = static_cast<int>(yudi_fp_call5(api.contextAddCredentialWithScope,
                                            yudi_fp_acm_transport_bits(),
                                            reinterpret_cast<uintptr_t>(&rt->acmApi),
                                            reinterpret_cast<uintptr_t>(ctx),
                                            reinterpret_cast<uintptr_t>(cred),
                                            YUDI_FP_ACM_SCOPE_CONTEXT));
    }
    (void)yudi_fp_call4(api.credentialDelete, reinterpret_cast<uintptr_t>(cred), 0, 0, 0);
    (void)yudi_fp_call4(api.contextDelete, reinterpret_cast<uintptr_t>(ctx), false, 0, 0);
    if (rc != 0) {
        IOLog("[yudi-fp] ACM biometry credential add failed rc=%d uid=%u len=%u\n",
              rc, uid, in->acm_context_len);
    }
    return rc;
}

errno_t fpCtlConnect(kern_ctl_ref, struct sockaddr_ctl *, void **unitinfo) {
    if (unitinfo) *unitinfo = nullptr;
    auto *c = static_cast<FpCtlClient *>(IOMallocData(sizeof(FpCtlClient)));
    if (!c) return ENOMEM;
    c->taSel = YUDI_FP_TA_SEL_GOODIX;
    c->targetId = YUDI_GF_TARGET_MAIN;
    c->cmdId = 0u;
    c->token = 0u;
    if (unitinfo) *unitinfo = c;
    return 0;
}

errno_t fpCtlDisconnect(kern_ctl_ref, uint32_t, void *unitinfo) {
    if (unitinfo) IOFreeData(unitinfo, sizeof(FpCtlClient));
    return 0;
}

errno_t fpCtlGetOpt(kern_ctl_ref, uint32_t, void *, int opt, void *data, size_t *len) {
    if (!len) return EINVAL;
    if (opt == YUDI_FP_CTL_FTS_LIST) {
        if (!data) {
            *len = sizeof(YudiFpFtsListRsp);
            return 0;
        }
        if (*len < sizeof(YudiFpFtsListRsp)) return EMSGSIZE;
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        auto *rsp = static_cast<YudiFpFtsListRsp *>(IOMallocData(sizeof(YudiFpFtsListRsp)));
        if (!rsp) return ENOMEM;
        memset(rsp, 0, sizeof(YudiFpFtsListRsp));
        IOLockLock(lock);
        FpRuntime *rt = gFp.rt;
        if (!rt) {
            IOLockUnlock(lock);
            IOFreeData(rsp, sizeof(YudiFpFtsListRsp));
            return ENXIO;
        }
        for (unsigned i = 0; i < YUDI_FP_FTS_MAX_FILES; ++i) {
            if (rt->fts.slots[i].used && rsp->count < YUDI_FP_FTS_MAX_FILES) {
                rsp->entries[rsp->count].size = rt->fts.slots[i].size;
                rsp->entries[rsp->count].dirty = rt->fts.slots[i].dirty;
                strlcpy(rsp->entries[rsp->count].name, rt->fts.slots[i].name,
                        sizeof(rsp->entries[rsp->count].name));
                rsp->count++;
            }
        }
        IOLockUnlock(lock);
        memcpy(data, rsp, sizeof(YudiFpFtsListRsp));
        IOFreeData(rsp, sizeof(YudiFpFtsListRsp));
        *len = sizeof(YudiFpFtsListRsp);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_SYNC) {
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        IOLockLock(lock);
        FpRuntime *rt = gFp.rt;
        if (!rt) { IOLockUnlock(lock); return ENXIO; }
        const uint32_t idx = rt->fts.selected_idx;
        if (idx >= YUDI_FP_FTS_MAX_FILES || !rt->fts.slots[idx].used) {
            IOLockUnlock(lock);
            return ENOENT;
        }
        YudiFpFtsSlot *slot = &rt->fts.slots[idx];
        const uint32_t off = rt->fts.selected_off;
        if (off > slot->size) {
            IOLockUnlock(lock);
            return EINVAL;
        }
        const uint32_t rem = slot->size - off;
        const uint32_t chunk = (rem > YUDI_FP_FTS_SYNC_CHUNK_BYTES) ? YUDI_FP_FTS_SYNC_CHUNK_BYTES : rem;
        if (!data) {
            *len = chunk;
            IOLockUnlock(lock);
            return 0;
        }
        if (*len < chunk) {
            IOLockUnlock(lock);
            return EMSGSIZE;
        }
        if (chunk > 0u && slot->data) memcpy(data, slot->data + off, chunk);
        rt->fts.selected_off = off + chunk;
        if (off + chunk == slot->size) slot->dirty = 0u;
        IOLockUnlock(lock);
        *len = chunk;
        return 0;
    }
    if (opt != YUDI_FP_CTL_GET_STATUS) return ENOPROTOOPT;
    if (!data) {
        *len = sizeof(YudiFpCtlStatus);
        return 0;
    }
    if (*len < sizeof(YudiFpCtlStatus)) return EMSGSIZE;
    YudiFpCtlStatus st{};
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (lock != nullptr) {
        IOLockLock(lock);
        uint32_t lvl = 0;
        if (gFp.state.stage == YudiFpStageReady && hwIrqRead(&gFp, &lvl) == 0) {
            (void)yudi_fp_observe_irq(&gFp.state, lvl, nowMs());
            syncStats();
        }
        yudi_fp_fill_ctl_status(&gFp.state, &st);
        IOLockUnlock(lock);
    } else {
        YudiFpState zero{};
        yudi_fp_fill_ctl_status(&zero, &st);
    }
    memcpy(data, &st, sizeof(st));
    *len = sizeof(st);
    return 0;
}

errno_t fpCtlSetOpt(kern_ctl_ref, uint32_t, void *unitinfo, int opt, void *data, size_t len) {
    if (opt == YUDI_FP_CTL_RESET) {
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        IOLockLock(lock);
        if (!gFp.state.powered || !gFp.rst.va) {
            IOLockUnlock(lock);
            return ENXIO;
        }
        hwResetSet(&gFp, 0);
        IOSleep(YUDI_FP_RESET_LOW_MS);
        hwResetSet(&gFp, 1);
        IOSleep(YUDI_FP_RESET_HIGH_MS);
        gFp.state.reset_count++;
        syncStats();
        IOLockUnlock(lock);
        return 0;
    }
    if (opt == YUDI_FP_CTL_SET_CMD) {
        if (!unitinfo || !data || len != sizeof(YudiFpCtlCmdMeta)) return EINVAL;
        YudiFpCtlCmdMeta meta{};
        memcpy(&meta, data, sizeof(meta));
        uint32_t target = 0;
        if (yudi_fp_ctl_validate_target(meta.target_id, &target) != 0) return EINVAL;
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        IOLockLock(lock);
        auto *cli = static_cast<FpCtlClient *>(unitinfo);
        cli->cmdId = meta.cmd_id;
        cli->targetId = target;
        cli->token = meta.token;
        IOLockUnlock(lock);
        return 0;
    }
    if (opt == YUDI_FP_CTL_WAIT_IRQ) {
        if (!data || len != sizeof(YudiFpCtlWaitIrq)) return EINVAL;
        YudiFpCtlWaitIrq req{};
        memcpy(&req, data, sizeof(req));
        const uint32_t capMs = req.timeout_ms > 5000u ? 5000u : req.timeout_ms;
        const uint64_t startMs = nowMs();
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        for (;;) {
            IOLockLock(lock);
            uint32_t lvl = 0;
            if (gFp.state.stage == YudiFpStageReady && hwIrqRead(&gFp, &lvl) == 0) {
                (void)yudi_fp_observe_irq(&gFp.state, lvl, nowMs());
                syncStats();
            }
            const bool hit = (gFp.state.irq_level != 0u) || (gFp.state.irq_edges > req.min_edges);
            IOLockUnlock(lock);
            if (hit) return 0;
            if (nowMs() - startMs >= capMs) return ETIMEDOUT;
            IOSleep(5);
        }
    }
    if (opt == YUDI_FP_CTL_FTS_SYNC) {
        if (!data || len < sizeof(YudiFpFtsSyncHdr)) return EINVAL;
        YudiFpFtsSyncHdr hdr{};
        memcpy(&hdr, data, sizeof(hdr));
        hdr.name[YUDI_FP_FTS_NAME_MAX - 1u] = '\0';
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        IOLockLock(lock);
        FpRuntime *rt = gFp.rt;
        if (!rt) { IOLockUnlock(lock); return ENXIO; }
        errno_t rc = EINVAL;
        if (hdr.op == YUDI_FP_FTS_OP_PUT) {
            if (hdr.data_len <= YUDI_FP_FTS_SYNC_CHUNK_BYTES &&
                len - sizeof(YudiFpFtsSyncHdr) == hdr.data_len) {
                const uint8_t *payload = hdr.data_len
                    ? (static_cast<const uint8_t *>(data) + sizeof(YudiFpFtsSyncHdr))
                    : nullptr;
                rc = yudi_fp_fts_write_at(&rt->fts, hdr.name, hdr.index, payload, hdr.data_len,
                                          hdr.index == 0u ? 1 : 0, 0u);
            }
        } else if (hdr.op == YUDI_FP_FTS_OP_REMOVE) {
            rc = yudi_fp_fts_remove(&rt->fts, hdr.name);
        } else if (hdr.op == YUDI_FP_FTS_OP_GET) {
            const int idx = yudi_fp_fts_find(&rt->fts, hdr.name);
            if (idx >= 0) {
                if (hdr.index <= rt->fts.slots[idx].size) {
                    rt->fts.selected_idx = static_cast<uint32_t>(idx);
                    rt->fts.selected_off = hdr.index;
                    rc = 0;
                } else {
                    rc = EINVAL;
                }
            } else {
                rc = ENOENT;
            }
        }
        IOLockUnlock(lock);
        return rc;
    }
    if (opt == YUDI_FP_CTL_BIO_UNLOCKED) {
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        IOLockLock(lock);
        const bool ready = (gFp.rt != nullptr && gFp.state.ta_ready != 0u);
        IOLockUnlock(lock);
        if (!ready) return ENODEV;
        /* Call AKS BioUnlock outside gFp.cmdLock (prevents lock inversion). */
        if (!&native_aks_bio_unlocked) return ENOTSUP;
        if (native_aks_bio_unlocked() != 0) return EPERM;
        IOLockLock(lock);
        if (gFp.rt) {
            gFp.rt->bioUnlocked = 1u;
            gFp.rt->bioUnlockedMs = nowMs();
        }
        IOLockUnlock(lock);
        if (&yudi_aks_screen_locked) {
            __atomic_store_n(&yudi_aks_screen_locked, 0u, __ATOMIC_RELEASE);
        }
        return 0;
    }
    if (opt == YUDI_FP_CTL_ACM_MATCH) {
        if (!data || len != sizeof(FpAcmWireReq)) return EINVAL;
        FpAcmWireReq req{};
        memcpy(&req, data, sizeof(req));
        if (req.acm_context_len == 0u || req.acm_context_len > SHENG_FP_ACM_MAX_CTX) return EINVAL;
        IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
        if (!lock) return ENXIO;
        IOLockLock(lock);
        FpRuntime *rt = gFp.rt;
        if (!rt || !gFp.state.ta_ready) {
            IOLockUnlock(lock);
            return ENODEV;
        }
        rt->acm.valid = 1u;
        rt->acm.user_id = req.user_id;
        rt->acm.timestamp_ms = nowMs();
        rt->acm.acm_context_len = req.acm_context_len;
        memcpy(rt->acm.acm_context, req.acm_context, req.acm_context_len);
        IOLockUnlock(lock);
        /* Inject BIOMETRY_MATCHED credential into AppleCredentialManager outside gFp.cmdLock. */
        if (yudi_fp_acm_add_match(rt, &req) != 0) {
            IOLockLock(lock);
            rt->acm.valid = 0u;
            rt->acm.acm_context_len = 0u;
            memset(rt->acm.acm_context, 0, sizeof(rt->acm.acm_context));
            IOLockUnlock(lock);
            return EIO;
        }
        return 0;
    }
    if (opt == YUDI_FP_CTL_SELECT_TA) {
        if (!unitinfo || !data || len < sizeof(uint32_t)) return EINVAL;
        uint32_t sel = 0;
        memcpy(&sel, data, sizeof(sel));
        if (sel != YUDI_FP_TA_SEL_GOODIX) return EINVAL;
        static_cast<FpCtlClient *>(unitinfo)->taSel = sel;
        return 0;
    }
    if (opt == YUDI_FP_CTL_LOAD_KM) {
        return ENODEV;
    }
    return ENOPROTOOPT;
}

errno_t fpCtlSend(kern_ctl_ref ctlref, uint32_t unit, void *unitinfo, mbuf_t m, int) {
    if (!m) return EINVAL;
    const size_t totalLen = mbuf_pkthdr_len(m);
    uint8_t hdr[YUDI_FP_CTL_REQ_HDR_BYTES] = {};
    uint32_t payloadLen = 0;
    if (totalLen < YUDI_FP_CTL_REQ_HDR_BYTES ||
        mbuf_copydata(m, 0, YUDI_FP_CTL_REQ_HDR_BYTES, hdr) != 0 ||
        yudi_fp_ctl_parse_req(hdr, totalLen, YUDI_FP_CTL_MAX_CMD_BYTES, &payloadLen) != 0) {
        mbuf_freem(m);
        return EINVAL;
    }
    const size_t rspBytes = YUDI_FP_CTL_RSP_HDR_BYTES + static_cast<size_t>(payloadLen);
    uint8_t *rspBuf = static_cast<uint8_t *>(IOMallocData(rspBytes));
    if (!rspBuf) {
        mbuf_freem(m);
        return ENOMEM;
    }
    memset(rspBuf, 0, rspBytes);
    const errno_t copyRc = mbuf_copydata(m, YUDI_FP_CTL_REQ_HDR_BYTES, payloadLen,
                                         rspBuf + YUDI_FP_CTL_RSP_HDR_BYTES);
    mbuf_freem(m);
    if (copyRc != 0) {
        IOFreeData(rspBuf, rspBytes);
        return copyRc;
    }

    auto *cli = static_cast<FpCtlClient *>(unitinfo);
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    int32_t taStatus = YUDI_FP_TA_STATUS_BLOCKED;
    errno_t err = 0;
    if (!lock) {
        err = ENXIO;
    } else {
        IOLockLock(lock);
        const uint32_t targetId = cli ? cli->targetId : YUDI_GF_TARGET_MAIN;
        const uint32_t cmdId = cli ? cli->cmdId : 0u;
        const uint32_t token = cli ? cli->token : 0u;
        FpRuntime *rt = gFp.rt;
        const uint32_t regLen = yudi_gf_shm_reg_len(payloadLen);
        if (!rt || !rt->appController || !rt->qseeCmd.va) {
            taStatus = YUDI_FP_TA_STATUS_BLOCKED;
        } else if (regLen > rt->qseeCmd.size) {
            err = EMSGSIZE;
        } else {
            memcpy(rt->qseeCmd.va, rspBuf + YUDI_FP_CTL_RSP_HDR_BYTES, payloadLen);
            if (regLen > payloadLen) {
                memset(static_cast<uint8_t *>(rt->qseeCmd.va) + payloadLen, 0, regLen - payloadLen);
            }
            const int rc = sendTaCmdLocked(rt, targetId, cmdId, token, payloadLen, taStatus);
            uint32_t postLvl = 0;
            if (gFp.state.stage == YudiFpStageReady && hwIrqRead(&gFp, &postLvl) == 0) {
                (void)yudi_fp_observe_irq(&gFp.state, postLvl, nowMs());
                syncStats();
            }
            if (rc == 0) {
                memcpy(rspBuf + YUDI_FP_CTL_RSP_HDR_BYTES, rt->qseeCmd.va, payloadLen);
            } else {
                err = (rc == -22) ? EINVAL : EIO;
            }
        }
        IOLockUnlock(lock);
    }
    if (err != 0) {
        IOFreeData(rspBuf, rspBytes);
        return err;
    }
    yudi_fp_ctl_pack_rsp_hdr(rspBuf, taStatus, payloadLen);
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

void fpThread(void *, wait_result_t) {
    thread_set_thread_name(current_thread(), "yudi-fingerprint");
    IOLock *lock = IOLockAlloc();
    __atomic_store_n(&gFp.cmdLock, lock, __ATOMIC_RELEASE);
    const uint64_t t0 = nowMs();

    auto *rt = static_cast<FpRuntime *>(IOMallocData(sizeof(FpRuntime)));
    if (rt) {
        memset(rt, 0, sizeof(FpRuntime));
        rt->fts.alloc_fn = fpFtsAlloc;
        rt->fts.free_fn = fpFtsFree;
    }
    if (lock) IOLockLock(lock);
    gFp.rt = rt;
    gFp.state.qsee_stage = YUDI_FP_QSEE_IDLE;
    gFp.state.qsee_err = YUDI_FP_TA_STATUS_BLOCKED;
    gFp.state.ta_ready = 0;
    if (lock) IOLockUnlock(lock);

    if (!findRail()) {
        if (lock) IOLockLock(lock);
        gFp.state.stage = -10;
        syncStats();
        if (lock) IOLockUnlock(lock);
        return;
    }
    if (!mapRegion(YUDI_FP_TLMM_BASE + (uint64_t)YUDI_FP_GPIO_RESET * 0x1000u, 0x1000, gFp.rst) ||
        !mapRegion(YUDI_FP_TLMM_BASE + (uint64_t)YUDI_FP_GPIO_IRQ * 0x1000u, 0x1000, gFp.irq)) {
        if (lock) IOLockLock(lock);
        gFp.state.stage = -11;
        syncStats();
        if (lock) IOLockUnlock(lock);
        return;
    }
    wr32(gFp.rst.va, 4, 0);
    wr32(gFp.rst.va, 0, 1u << 9);
    wr32(gFp.irq.va, 0, 1u);
    if (lock) IOLockLock(lock);
    gFp.state.stage = YudiFpStagePinsReady;
    if (lock) IOLockUnlock(lock);

    const YudiFpIo io = {&gFp, hwRailSet, hwResetSet, hwIrqRead, hwDelayMs};
    YudiFpStep steps[8];
    const unsigned n = yudi_fp_power_on_program(steps);
    YudiFpState nextState{};
    if (lock) IOLockLock(lock);
    nextState = gFp.state;
    if (lock) IOLockUnlock(lock);
    const int runRc = yudi_fp_run(&io, &nextState, steps, n);
    if (lock) IOLockLock(lock);
    gFp.state = nextState;
    if (runRc != 0) {
        syncStats();
        const int32_t failStage = gFp.state.stage;
        const uint32_t failErr = gFp.state.last_error;
        if (lock) IOLockUnlock(lock);
        IOLog("[yudi-fp] bring-up failed stage=%d err=%u\n", failStage, failErr);
        return;
    }
    if (lock) IOLockUnlock(lock);

    if (rt) {
        probeQseeChannel(rt);
    }

    if (lock) IOLockLock(lock);
    native_fp_stats[7] = (int32_t)(nowMs() - t0);
    syncStats();
    char line[256];
    const int lineLen = yudi_fp_format_status(&gFp.state, line, sizeof line);
    if (lock) IOLockUnlock(lock);

    unsigned publishMesa = 1u;
    (void)PE_parse_boot_argn("fingerprint-mesa", &publishMesa, sizeof publishMesa);
    if (publishMesa != 0u) yudi_fingerprint_publish_mesa_node();

    fpCtlRegister();
    if (lineLen > 0)
        IOLog("[yudi-fp] ready: %s\n", line);

    for (;;) {
        uint32_t lvl = 0;
        bool edge = false;
        uint32_t edges = 0;
        if (lock) IOLockLock(lock);
        if (hwIrqRead(&gFp, &lvl) == 0 && yudi_fp_observe_irq(&gFp.state, lvl, nowMs())) {
            syncStats();
            edge = true;
            edges = gFp.state.irq_edges;
        }
        if (lock) IOLockUnlock(lock);
        if (edge && (edges <= 8u || (edges & 63u) == 0u)) IOLog("[yudi-fp] irq edge=%u\n", edges);
        const bool panelOff = (&native_legacy_panel_off &&
                               __atomic_load_n(&native_legacy_panel_off, __ATOMIC_RELAXED) != 0u);
        IOSleep(panelOff ? yudi_standby_pick_u32(yudi_standby_optimized(),
                                                 YUDI_SB_LEGACY_TOUCH_MS,
                                                 YUDI_SB_OPT_TOUCH_MS)
                         : 50u);
    }
}

}  // namespace

extern "C" int yudi_fp_consume_acm_match(const uint8_t *acm_ctx, size_t acm_len, uint32_t *uid_out) {
    if (!acm_ctx || acm_len == 0u || acm_len > SHENG_FP_ACM_MAX_CTX) return 0;
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (!lock) return 0;
    int matched = 0;
    IOLockLock(lock);
    FpRuntime *rt = gFp.rt;
    if (rt && rt->acm.valid) {
        const uint64_t now = nowMs();
        if (yudi_fp_acm_token_valid(gFp.state.ta_ready, rt->acm.valid,
                                    rt->acm.timestamp_ms, now,
                                    rt->acm.acm_context, rt->acm.acm_context_len,
                                    acm_ctx, acm_len)) {
            if (uid_out) *uid_out = rt->acm.user_id;
            matched = 1;
            /* Strictly one-shot: wipe immediately after consumption. */
            rt->acm.valid = 0u;
            rt->acm.acm_context_len = 0u;
            memset(rt->acm.acm_context, 0, sizeof(rt->acm.acm_context));
        } else if (now < rt->acm.timestamp_ms || (now - rt->acm.timestamp_ms) > YUDI_FP_ACM_TTL_MS) {
            /* Expired token: purge immediately. */
            rt->acm.valid = 0u;
            rt->acm.acm_context_len = 0u;
            memset(rt->acm.acm_context, 0, sizeof(rt->acm.acm_context));
        }
    }
    IOLockUnlock(lock);
    return matched;
}

extern "C" int yudi_fp_consume_bio_unlocked(void) {
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (!lock) return 0;
    int ok = 0;
    IOLockLock(lock);
    FpRuntime *rt = gFp.rt;
    if (rt && gFp.state.ta_ready && rt->bioUnlocked) {
        const uint64_t now = nowMs();
        if (now >= rt->bioUnlockedMs && (now - rt->bioUnlockedMs) <= YUDI_FP_ACM_TTL_MS) {
            ok = 1;
        }
        rt->bioUnlocked = 0u;
        rt->bioUnlockedMs = 0u;
    }
    IOLockUnlock(lock);
    return ok;
}

extern "C" int yudi_fp_status_text(char *out, size_t cap) {
    YudiFpState snap{};
    IOLock *lock = __atomic_load_n(&gFp.cmdLock, __ATOMIC_ACQUIRE);
    if (lock != nullptr) {
        IOLockLock(lock);
        snap = gFp.state;
        IOLockUnlock(lock);
    }
    return yudi_fp_format_status(&snap, out, cap);
}

extern "C" void sheng_fingerprint_probe(void) {
    unsigned enabled = 0;
    if (!PE_parse_boot_argn("fingerprint", &enabled, sizeof enabled) || enabled != 1) return;
    static uint32_t started = 0;
    if (__atomic_exchange_n(&started, 1u, __ATOMIC_ACQ_REL) != 0u) return;
    thread_t thread = nullptr;
    if (kernel_thread_start(fpThread, nullptr, &thread) == KERN_SUCCESS) {
        thread_deallocate(thread);
    } else {
        __atomic_store_n(&started, 0u, __ATOMIC_RELEASE);
    }
}
