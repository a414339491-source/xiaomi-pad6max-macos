/* SPDX-License-Identifier: MIT */
/* Adreno 730 (SM8475 / Xiaomi Pad 6 Max 14) hardware adapter for TurnipMetal GpuDevice.
 *
 * Bridges TurnipMetal's portable kernel core (GpuDevice, GpuSpace, GpuScheduler, GpuUserClient,
 * GpuSurfaceCache, GpuWindows) onto yudi's proven SM8475 GPU bring-up (GMU + SMMU CB0 + Ring 0),
 * keeping NativeAdrenoMetal 100% intact behind the `gpu-turnip=1` boot-arg toggle.
 */
#include "GpuHardware.h"
#include <string.h>

#ifdef GPU_HOST_TEST
#include <stdio.h>
static inline bool yudiPm4Type7(uint32_t opcode, uint32_t count, uint32_t *hdr) {
    if (opcode > 0x7fu || count > 0x3fffu) return false;
    const uint32_t opPar = (~__builtin_popcount(opcode)) & 1u;
    const uint32_t cntPar = (~__builtin_popcount(count)) & 1u;
    *hdr = (7u << 28) | (opPar << 23) | (opcode << 16) | (cntPar << 15) | count;
    return true;
}
#else
#include "YudiTurnipA730.h"
#include "GpuDevice.h"
#include "GpuSpace.h"
#include "GpuUserClient.h"
#include "AdrenoPM4.h"
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <kern/thread.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>

extern "C" {
extern volatile uint32_t sheng_system_sleeping __attribute__((weak_import));
extern volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
}
#define YUDI_STANDBY_WITH_BOOTARG 1
#include "YudiStandbyPolicy.h"

static inline bool yudiPm4Type7(uint32_t opcode, uint32_t count, uint32_t *hdr) {
    return AdrenoPM4Type7(opcode, count, hdr) == AdrenoPM4Success;
}
#endif

/* ---- YudiA730Rings: 4 logical GpuRings multiplexed cleanly onto SM8475 Ring 0 ---- */

class YudiA730Rings final : public GpuRings {
public:
    using SubmitFn = IOReturn (*)(void *ctx, uint32_t context, bool hasIbs, const uint32_t *words, size_t count, uint32_t *hwFence);
    using CompletedFn = uint32_t (*)(void *ctx);

    static constexpr unsigned kQueueCap = 256u;
    static constexpr uint32_t kPm4Nop = 0x10u;
    static constexpr uint32_t kPm4ThreadControl = 0x17u;
    static constexpr uint32_t kPm4IndirectBuffer = 0x3fu;
    static constexpr uint32_t kThreadSyncBr = (1u << 31) | 1u;
    static constexpr uint32_t kThreadBoth = 3u;

    bool init(void *ctx, SubmitFn submitFn, CompletedFn completedFn) {
        if (!submitFn || !completedFn) return false;
        if (!spin_.init()) return false;
        ctx_ = ctx;
        submitFn_ = submitFn;
        completedFn_ = completedFn;
        stopped_ = false;
        lastRing_ = Desktop;
        submits_ = 0u;
        traceCount_ = 0u;
        for (unsigned i = 0; i < 4u; ++i) trace_[i] = {};
        for (unsigned r = 0; r < Count; ++r) {
            rings_[r] = {};
            __atomic_store_n(&completedSeq_[r], 0u, __ATOMIC_RELEASE);
            __atomic_store_n(&used_[r], 0ull, __ATOMIC_RELEASE);
        }
        return true;
    }

    IOReturn submit(unsigned ring, uint32_t context, const GpuIb *ibs, unsigned count, uint32_t *seq) override {
        if (ring >= Count || !seq || count > GpuMaxIbs || (count && !ibs)) return kIOReturnBadArgument;
        if (__atomic_load_n(&stopped_, __ATOMIC_ACQUIRE)) return kIOReturnNotReady;

        syncCompleted();
        {
            GpuHeld held(spin_);
            if (rings_[ring].tail - rings_[ring].head >= kQueueCap) return kIOReturnBusy;
        }

        size_t n = 0;
        if (count == 0) {
            if (!yudiPm4Type7(kPm4Nop, 1u, &words_[n++])) return kIOReturnInternalError;
            words_[n++] = 0u;
        } else {
            for (unsigned i = 0; i < count; ++i) {
                /* Between consecutive command buffers in one GpuSubmit, synchronize BR & BV on the ring
                 * (matching A830Rings::submit / NativeAdrenoRing::between) so BV never deadlocks inside an IB. */
                if (i && (ibs[i].flags & GpuIbBegins)) {
                    if (!yudiPm4Type7(kPm4ThreadControl, 1u, &words_[n++])) return kIOReturnInternalError;
                    words_[n++] = kThreadSyncBr;
                    if (!yudiPm4Type7(kPm4ThreadControl, 1u, &words_[n++])) return kIOReturnInternalError;
                    words_[n++] = kThreadBoth;
                }
                if (!yudiPm4Type7(kPm4IndirectBuffer, 3u, &words_[n++])) return kIOReturnInternalError;
                words_[n++] = uint32_t(ibs[i].iova);
                words_[n++] = uint32_t(ibs[i].iova >> 32);
                words_[n++] = ibs[i].dwords;
            }
        }

        uint32_t hwFence = 0;
        const IOReturn st = submitFn_(ctx_, context, count != 0, words_, n, &hwFence);
        if (st != kIOReturnSuccess) return st;

        const uint64_t now = GpuNow();
        uint32_t logicalSeq = 0;
        {
            GpuHeld held(spin_);
            RingState &rs = rings_[ring];
            logicalSeq = ++rs.nextSeq;
            const unsigned idx = rs.tail & (kQueueCap - 1u);
            rs.entries[idx] = {hwFence, logicalSeq, now};
            ++rs.tail;
            lastRing_ = ring;
            TraceEntry &tr = trace_[traceCount_ & 3u];
            tr.ring = ring;
            tr.context = context;
            tr.hwFence = hwFence;
            tr.ibCount = count;
            tr.ib0Iova = count ? ibs[0].iova : 0ull;
            tr.ib0Dwords = count ? ibs[0].dwords : 0u;
            tr.ib0Flags = count ? ibs[0].flags : 0u;
            ++traceCount_;
        }
        __atomic_fetch_add(&submits_, 1u, __ATOMIC_RELAXED);
        *seq = logicalSeq;
        return kIOReturnSuccess;
    }

    uint32_t completed(unsigned ring) const override {
        if (ring >= Count) return 0u;
        const_cast<YudiA730Rings *>(this)->syncCompleted();
        return __atomic_load_n(&completedSeq_[ring], __ATOMIC_ACQUIRE);
    }

    void look() override { syncCompleted(); }

    unsigned current() const override {
        const_cast<YudiA730Rings *>(this)->syncCompleted();
        GpuHeld held(const_cast<GpuSpin &>(spin_));
        bool have = false;
        unsigned oldestRing = lastRing_;
        uint32_t oldestHw = 0u;
        for (unsigned r = 0; r < Count; ++r) {
            const RingState &rs = rings_[r];
            if (rs.head == rs.tail) continue;
            const uint32_t hw = rs.entries[rs.head & (kQueueCap - 1u)].hwFence;
            if (!have || int32_t(hw - oldestHw) < 0) {
                have = true;
                oldestHw = hw;
                oldestRing = r;
            }
        }
        return oldestRing;
    }

    void enter(unsigned ring, uint64_t used) override {
        if (ring < Count) __atomic_store_n(&used_[ring], used, __ATOMIC_RELAXED);
    }

    uint64_t used(unsigned ring) const override {
        return ring < Count ? __atomic_load_n(&used_[ring], __ATOMIC_RELAXED) : 0ull;
    }

    void stop() override {
        GpuHeld held(spin_);
        __atomic_store_n(&stopped_, true, __ATOMIC_RELEASE);
    }

    void resumeAfterRestart() {
        {
            GpuHeld held(spin_);
            for (unsigned r = 0; r < Count; ++r) {
                rings_[r].head = 0u;
                rings_[r].tail = 0u;
                __atomic_store_n(&completedSeq_[r], rings_[r].nextSeq, __ATOMIC_RELEASE);
            }
        }
        __atomic_store_n(&stopped_, false, __ATOMIC_RELEASE);
    }

    GpuTimes &switches() override { return switches_; }

    uint32_t submitCount() const { return __atomic_load_n(&submits_, __ATOMIC_RELAXED); }

    size_t describeRecent(char *out, size_t cap) {
        if (!out || cap < 2u) return 0u;
        TraceEntry snap[4]{};
        uint32_t count = 0u;
        {
            GpuHeld held(spin_);
            count = traceCount_;
            const unsigned show = count < 4u ? count : 4u;
            for (unsigned i = 0; i < show; ++i) snap[i] = trace_[(count - show + i) & 3u];
        }
        const unsigned show = count < 4u ? count : 4u;
        size_t used = 0u;
        for (unsigned i = 0; i < show && used + 1u < cap; ++i) {
            const int n = snprintf(out + used, cap - used,
                                   "sub[%u] r=%u ctx=%u hw=%u n=%u ib0=0x%llx:%u f=0x%x\n",
                                   count - show + i, snap[i].ring, snap[i].context, snap[i].hwFence,
                                   snap[i].ibCount, (unsigned long long)snap[i].ib0Iova,
                                   snap[i].ib0Dwords, snap[i].ib0Flags);
            if (n > 0) used += size_t(n) < cap - used ? size_t(n) : cap - used - 1u;
        }
        return used;
    }

private:
    struct Entry {
        uint32_t hwFence;
        uint32_t logicalSeq;
        uint64_t submittedAt;
    };
    struct TraceEntry {
        uint32_t ring;
        uint32_t context;
        uint32_t hwFence;
        uint32_t ibCount;
        uint64_t ib0Iova;
        uint32_t ib0Dwords;
        uint32_t ib0Flags;
    };
    struct RingState {
        Entry entries[kQueueCap];
        uint32_t head;
        uint32_t tail;
        uint32_t nextSeq;
    };

    void syncCompleted() {
        if (!completedFn_ || __atomic_load_n(&stopped_, __ATOMIC_ACQUIRE)) return;
        const uint32_t hwDone = completedFn_(ctx_);
        const uint64_t now = GpuNow();
        GpuHeld held(spin_);
        if (__atomic_load_n(&stopped_, __ATOMIC_ACQUIRE)) return;
        for (unsigned r = 0; r < Count; ++r) {
            RingState &rs = rings_[r];
            uint32_t newest = __atomic_load_n(&completedSeq_[r], __ATOMIC_RELAXED);
            bool advanced = false;
            while (rs.head != rs.tail) {
                const Entry &e = rs.entries[rs.head & (kQueueCap - 1u)];
                if (int32_t(hwDone - e.hwFence) < 0) break;
                newest = e.logicalSeq;
                if (now > e.submittedAt) {
                    const uint64_t delta = now - e.submittedAt;
                    __atomic_fetch_add(&used_[r], delta, __ATOMIC_RELAXED);
                }
                ++rs.head;
                advanced = true;
            }
            if (advanced) __atomic_store_n(&completedSeq_[r], newest, __ATOMIC_RELEASE);
        }
    }

    void *ctx_ = nullptr;
    SubmitFn submitFn_ = nullptr;
    CompletedFn completedFn_ = nullptr;
    GpuSpin spin_;
    RingState rings_[Count]{};
    uint32_t completedSeq_[Count]{};
    uint64_t used_[Count]{};
    uint32_t words_[GpuMaxIbs * 8]{};
    TraceEntry trace_[4]{};
    uint32_t traceCount_ = 0u;
    GpuTimes switches_{};
    unsigned lastRing_ = Desktop;
    uint32_t submits_ = 0u;
    bool stopped_ = false;
};

#ifndef GPU_HOST_TEST

namespace {

enum : uint32_t {
    kA7xxCpAlwaysOnCounterLo = 0x0980u,
    kA7xxCpAlwaysOnCounterHi = 0x0981u,
    kPm4MemWrite = 0x3du,
    kSmmuCbTlbiasid = 0x610u,
    kSmmuCbTlbival = 0x620u,
    kSmmuCbTlbsync = 0x7f0u,
    kSmmuCbTlbstatus = 0x7f4u,
    kSmmuTlbSyncBudget = 262144u,
    kKernelBufCount = 5u,
    kNullBytes = 0x10000u,
    kGmemBase = 0x1000000u,
    kGmemBytes = 2u << 20,
};

struct TurnipState {
    YudiTurnipHw hw{};
    GpuSpace *space = nullptr;
    GpuDevice *device = nullptr;
    YudiA730Rings *rings = nullptr;
    GpuMemory zeros;
    GpuRange nullRange;
    GpuRange gmemRange;
    GpuMemory kmem[kKernelBufCount];
    GpuRange krange[kKernelBufCount];
    GpuCall *retireCall = nullptr;
    GpuCall *recoverCall = nullptr;
    uint64_t rootPa = 0u;
    uint32_t active = 0u;
    uint32_t faulted = 0u;
    uint32_t recovering = 0u;
    uint32_t recoveries = 0u;
    uint32_t displayWakes = 0u;
    void (*displayWakeCb)(void *) = nullptr;
    void *displayWakeCtx = nullptr;
    uint32_t displayWakeArmed = 0u;
};

TurnipState gTurnip;

/* ---- SMMU CB0 TLB invalidation (GpuWalker) ---- */

IOReturn smmuSyncTlb(uint64_t iova, uint64_t bytes) {
    if (!gTurnip.hw.smmuBase || gTurnip.hw.cb0Offset + 0x7f8u > gTurnip.hw.smmuBytes) return kIOReturnNotReady;
    volatile uint8_t *cb = gTurnip.hw.smmuBase + gTurnip.hw.cb0Offset;
    const uint32_t asid = gTurnip.hw.asid;
    __asm__ volatile("dsb sy" ::: "memory");
    if (bytes && bytes <= uint64_t(ArmSmmu4KPagedTlbPageLimit) * GpuPageSize && ((iova | bytes) & (GpuPageSize - 1u)) == 0u) {
        volatile uint64_t *tlbival = reinterpret_cast<volatile uint64_t *>(cb + kSmmuCbTlbival);
        for (uint64_t at = iova; at < iova + bytes; at += GpuPageSize) {
            *tlbival = ((at >> 12) & ((UINT64_C(1) << 44) - 1u)) | (uint64_t(asid) << 48);
        }
    } else {
        *reinterpret_cast<volatile uint32_t *>(cb + kSmmuCbTlbiasid) = asid;
    }
    *reinterpret_cast<volatile uint32_t *>(cb + kSmmuCbTlbsync) = ~0u;
    __asm__ volatile("dsb sy" ::: "memory");
    const volatile uint32_t *status = reinterpret_cast<const volatile uint32_t *>(cb + kSmmuCbTlbstatus);
    for (unsigned i = 0; i < kSmmuTlbSyncBudget; ++i) {
        if (((*status) & 1u) == 0u) {
            __asm__ volatile("dsb sy" ::: "memory");
            return kIOReturnSuccess;
        }
    }
    IOLog("[YUDI-TURNIP] SMMU CB0 TLBSYNC timeout (iova=0x%llx bytes=0x%llx)\n",
          (unsigned long long)iova, (unsigned long long)bytes);
    return kIOReturnTimeout;
}

IOReturn walkerFlush(void *, uint64_t iova, uint64_t bytes) { return smmuSyncTlb(iova, bytes); }
bool walkerStill(void *) { return true; }
IOReturn walkerSettle(void *) { return smmuSyncTlb(0u, 0u); }
void walkerFault(void *) {
    __atomic_store_n(&gTurnip.faulted, 1u, __ATOMIC_RELEASE);
    IOLog("[YUDI-TURNIP] GpuSpace faulted; losing device\n");
    if (gTurnip.device) gTurnip.device->lose();
}

/* ---- Ring 0 hardware callbacks for YudiA730Rings ---- */

IOReturn hwRingSubmit(void *, uint32_t context, bool hasIbs, const uint32_t *words, size_t count, uint32_t *hwFence) {
    if (!gTurnip.hw.ringSubmitFramed || !hwFence) return kIOReturnNotReady;
    return gTurnip.hw.ringSubmitFramed(context, hasIbs, words, count, hwFence);
}

uint32_t hwRingCompleted(void *) {
    const volatile uint32_t *m = gTurnip.hw.memptrsCpu;
    if (!m) return 0u;
    return __atomic_load_n(&m[1], __ATOMIC_ACQUIRE);
}

/* ---- GpuPower callbacks ---- */

IOReturn smokeTestSpace(IOReturn (*submitRaw)(const uint32_t *, size_t, uint32_t *), uint64_t scratchIova,
                        volatile uint32_t *scratchCpu, volatile uint32_t *memptrsCpu);
bool readClockPair(uint64_t *gpuTicks, uint64_t *cpuAbs);

void turnipRecoverCall(void *, void *) {
    if (!gTurnip.device || !gTurnip.rings) {
        __atomic_store_n(&gTurnip.recovering, 0u, __ATOMIC_RELEASE);
        return;
    }
    IOLog("[YUDI-TURNIP] starting GPU hang recovery #%u\n", gTurnip.recoveries + 1u);
    /* Snapshot any jobs that already finished on hardware BEFORE halt(true) calls stop(),
     * then halt(true) + stop() freeze syncCompleted() so smokeTestSpace()'s post-reset fence
     * advance (hwDone + 1) can NEVER collide with or falsely retire the hung job before rewind(). */
    gTurnip.rings->look();
    gTurnip.device->halt(true);
    gTurnip.rings->stop();
    const uint32_t hwDone = hwRingCompleted(nullptr);
    IOReturn st = gTurnip.hw.restartGpu ? gTurnip.hw.restartGpu(hwDone) : kIOReturnUnsupported;
    if (!st) {
        const uint64_t ttbr0 = gTurnip.rootPa | (uint64_t(gTurnip.hw.asid) << 48);
        st = gTurnip.hw.installTtbr0(ttbr0);
        if (!st) st = smmuSyncTlb(0u, 0u);
    }
    if (!st) {
        st = smokeTestSpace(gTurnip.hw.ringSubmitRaw, gTurnip.hw.buffers[4].iova,
                            gTurnip.hw.scratchCpu, gTurnip.hw.memptrsCpu);
    }
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] GPU recovery failed (0x%x); marking device lost\n", unsigned(st));
        __atomic_store_n(&gTurnip.faulted, 1u, __ATOMIC_RELEASE);
        gTurnip.device->lose();
        __atomic_store_n(&gTurnip.recovering, 0u, __ATOMIC_RELEASE);
        return;
    }
    uint32_t replayed = 0u;
    const uint32_t culprit = gTurnip.device->rewind(true, &replayed);
    gTurnip.rings->resumeAfterRestart();
    uint64_t gpuTicks = 0u, cpuAbs = 0u;
    if (readClockPair(&gpuTicks, &cpuAbs)) gTurnip.device->setClock(gpuTicks, cpuAbs);
    __atomic_fetch_add(&gTurnip.recoveries, 1u, __ATOMIC_RELAXED);
    __atomic_store_n(&gTurnip.recovering, 0u, __ATOMIC_RELEASE);
    gTurnip.device->halt(false);
    gTurnip.device->retired();
    IOLog("[YUDI-TURNIP] GPU hang recovery #%u OK (culprit=%u replayed=%u)\n",
          gTurnip.recoveries, culprit, replayed);
}

IOReturn powerAcquire(void *) {
    if (__atomic_load_n(&gTurnip.faulted, __ATOMIC_ACQUIRE)) return kIOReturnNotResponding;
    if (__atomic_load_n(&gTurnip.recovering, __ATOMIC_ACQUIRE)) return kIOReturnNotReady;
    if (&sheng_system_sleeping && __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE)) return kIOReturnNotReady;
    return kIOReturnSuccess;
}
void powerRelease(void *) {}
bool powerAwake(void *) {
    if (__atomic_load_n(&gTurnip.faulted, __ATOMIC_ACQUIRE)) return false;
    if (__atomic_load_n(&gTurnip.recovering, __ATOMIC_ACQUIRE)) return false;
    if (&sheng_system_sleeping && __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE)) return false;
    return true;
}
void powerPlaced(void *) {
    if (gTurnip.hw.onPlaced) gTurnip.hw.onPlaced();
}
bool powerPolled(void *) { return !gTurnip.hw.irqAttached; }
void powerRingFailed(void *) {
    if (__atomic_load_n(&gTurnip.faulted, __ATOMIC_ACQUIRE)) return;
    if (gTurnip.hw.restartGpu && gTurnip.recoverCall) {
        if (__atomic_exchange_n(&gTurnip.recovering, 1u, __ATOMIC_ACQ_REL) == 0u) {
            IOLog("[YUDI-TURNIP] ring failure / GPU hang detected; scheduling recovery\n");
            GpuCallEnter(gTurnip.recoverCall);
        }
        return;
    }
    IOLog("[YUDI-TURNIP] ring failure / GPU hang detected (no restart hook); marking device lost\n");
    __atomic_store_n(&gTurnip.faulted, 1u, __ATOMIC_RELEASE);
    if (gTurnip.device) gTurnip.device->lose();
}
void powerLog(const char *line) {
    if (line) IOLog("[YUDI-TURNIP] %s\n", line);
}

/* ---- Clock pairing (19.2 MHz A7XX CP_ALWAYS_ON_COUNTER vs mach_absolute_time) ---- */

bool readClockPair(uint64_t *gpuTicks, uint64_t *cpuAbs) {
    if (!gTurnip.hw.gpuRd || !gpuTicks || !cpuAbs) return false;
    const uint64_t t0 = mach_absolute_time();
    uint32_t hi = gTurnip.hw.gpuRd(kA7xxCpAlwaysOnCounterHi);
    uint32_t lo = gTurnip.hw.gpuRd(kA7xxCpAlwaysOnCounterLo);
    const uint32_t hi2 = gTurnip.hw.gpuRd(kA7xxCpAlwaysOnCounterHi);
    if (hi2 != hi) {
        hi = hi2;
        lo = gTurnip.hw.gpuRd(kA7xxCpAlwaysOnCounterLo);
    }
    const uint64_t t1 = mach_absolute_time();
    *gpuTicks = (uint64_t(hi) << 32) | lo;
    *cpuAbs = t0 + ((t1 - t0) >> 1);
    return true;
}

void turnipRetireCall(void *, void *) {
    if (gTurnip.device) gTurnip.device->retired();
}

void turnipTickThread(void *, wait_result_t) {
    thread_set_thread_name(current_thread(), "yudi-turnip-tick");
    unsigned sec = 0u;
    for (;;) {
        const bool panelOff = (&native_legacy_panel_off &&
            __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0u);
        IOSleep(panelOff ? yudi_standby_pick_u32(yudi_standby_optimized(),
            YUDI_SB_LEGACY_TURNIP_MS, YUDI_SB_OPT_TURNIP_MS) : 1000u);
        if (!__atomic_load_n(&gTurnip.active, __ATOMIC_ACQUIRE) || !gTurnip.device) continue;
        if (&sheng_system_sleeping && __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE)) continue;
        if (panelOff && yudi_standby_optimized()) continue;
        if (gTurnip.device->lost()) continue;
        gTurnip.device->tick();
        if (++sec >= 10u) {
            sec = 0u;
            uint64_t gpu = 0u, cpu = 0u;
            if (readClockPair(&gpu, &cpu)) gTurnip.device->setClock(gpu, cpu);
        }
    }
}

/* Smoke-test that the GPU walks our newly installed GpuSpace TTBR0 by issuing a CP_MEM_WRITE to scratch+8. */
IOReturn smokeTestSpace(IOReturn (*submitRaw)(const uint32_t *, size_t, uint32_t *), uint64_t scratchIova,
                        volatile uint32_t *scratchCpu, volatile uint32_t *memptrsCpu) {
    if (!submitRaw || !scratchCpu || !memptrsCpu) return kIOReturnBadArgument;
    constexpr uint32_t kMagic = 0x7031900du;
    scratchCpu[2] = 0u;
    __asm__ volatile("dsb sy" ::: "memory");
    uint32_t words[4] = {};
    if (!yudiPm4Type7(kPm4MemWrite, 3u, &words[0])) return kIOReturnInternalError;
    const uint64_t dst = scratchIova + 8u;
    words[1] = uint32_t(dst);
    words[2] = uint32_t(dst >> 32);
    words[3] = kMagic;
    uint32_t fence = 0u;
    const IOReturn st = submitRaw(words, 4u, &fence);
    if (st != kIOReturnSuccess) return st;
    for (unsigned i = 0; i < 2000u; ++i) {
        if (int32_t(__atomic_load_n(&memptrsCpu[1], __ATOMIC_ACQUIRE) - fence) >= 0) break;
        IODelay(100);
    }
    if (int32_t(__atomic_load_n(&memptrsCpu[1], __ATOMIC_ACQUIRE) - fence) < 0) return kIOReturnTimeout;
    __asm__ volatile("dsb sy" ::: "memory");
    return (scratchCpu[2] == kMagic) ? kIOReturnSuccess : kIOReturnIOError;
}

}  // namespace

extern "C" bool yudi_turnip_wanted(void) {
    static int cached = -1;
    if (cached < 0) {
        uint32_t v = 0u;
        cached = (PE_parse_boot_argn("gpu-turnip", &v, sizeof(v)) && v != 0u) ? 1 : 0;
    }
    return cached != 0;
}

extern "C" bool yudi_turnip_active(void) {
    return __atomic_load_n(&gTurnip.active, __ATOMIC_ACQUIRE) != 0u;
}

extern "C" uint32_t yudi_turnip_submit_count(void) {
    return (gTurnip.rings && yudi_turnip_active()) ? gTurnip.rings->submitCount() : 0u;
}

extern "C" bool yudi_turnip_surface_ready(const void *surface) {
    if (!yudi_turnip_active() || !gTurnip.device || !surface) return true;
    GpuRun run{};
    return gTurnip.device->waitSurface(surface, 0u, &run) == kIOReturnSuccess;
}

extern "C" void yudi_turnip_register_display_wake(void (*cb)(void *), void *ctx) {
    __atomic_store_n(&gTurnip.displayWakeArmed, 0u, __ATOMIC_RELEASE);
    gTurnip.displayWakeCtx = ctx;
    __atomic_store_n(&gTurnip.displayWakeCb, cb, __ATOMIC_RELEASE);
}

extern "C" void yudi_turnip_arm_display_wake(void) {
    __atomic_store_n(&gTurnip.displayWakeArmed, 1u, __ATOMIC_RELEASE);
}

extern "C" void yudi_turnip_disarm_display_wake(void) {
    __atomic_store_n(&gTurnip.displayWakeArmed, 0u, __ATOMIC_RELEASE);
}

extern "C" void yudi_turnip_irq(uint32_t rbbmStatus) {
    if (!yudi_turnip_active() || !gTurnip.device) return;
    gTurnip.device->completed();
    if (gTurnip.retireCall) GpuCallEnter(gTurnip.retireCall);
    if ((rbbmStatus & (1u << 20)) && __atomic_exchange_n(&gTurnip.displayWakeArmed, 0u, __ATOMIC_ACQ_REL)) {
        void (*cb)(void *) = __atomic_load_n(&gTurnip.displayWakeCb, __ATOMIC_ACQUIRE);
        if (cb) {
            __atomic_fetch_add(&gTurnip.displayWakes, 1u, __ATOMIC_RELAXED);
            cb(gTurnip.displayWakeCtx);
        }
    }
}

extern "C" IOReturn yudi_turnip_new_user_client(IOService *provider, task_t task, void *security, uint32_t type,
                                                OSDictionary *properties, IOUserClient **handler) {
    return GpuNewUserClient(provider, task, security, type, properties, handler);
}

extern "C" IOReturn yudi_turnip_start(const YudiTurnipHw *hw, IOService *accelerator) {
    if (!hw || !accelerator || !hw->smmuBase || !hw->memptrsCpu || !hw->scratchCpu ||
        !hw->installTtbr0 || !hw->ringSubmitRaw || !hw->ringSubmitFramed) {
        IOLog("[YUDI-TURNIP] invalid hw args\n");
        return kIOReturnBadArgument;
    }
    if (yudi_turnip_active()) return kIOReturnSuccess;
    if (!GpuCpuPagesFit()) {
        IOLog("[YUDI-TURNIP] GpuCpuPagesFit() failed\n");
        return kIOReturnUnsupported;
    }
    const unsigned ias = hw->ias;
    if (ias < 36u || ias > 48u) {
        IOLog("[YUDI-TURNIP] bad GPU context (ias=%u)\n", ias);
        return kIOReturnNotReady;
    }

    gTurnip.hw = *hw;
    bool ttbrSwitched = false;
    auto cleanupPartial = [&]() {
        if (gTurnip.recoverCall) { thread_call_free(gTurnip.recoverCall); gTurnip.recoverCall = nullptr; }
        if (gTurnip.retireCall) { thread_call_free(gTurnip.retireCall); gTurnip.retireCall = nullptr; }
        if (!ttbrSwitched) {
            for (unsigned i = 0; i < kKernelBufCount; ++i) {
                if (gTurnip.space && gTurnip.krange[i].mapped) gTurnip.space->unmap(&gTurnip.krange[i]);
                if (gTurnip.space && gTurnip.krange[i].bytes) gTurnip.space->release(&gTurnip.krange[i]);
                gTurnip.krange[i] = {};
                gTurnip.kmem[i].release();
            }
            if (gTurnip.space && gTurnip.gmemRange.bytes) gTurnip.space->release(&gTurnip.gmemRange);
            gTurnip.gmemRange = {};
            if (gTurnip.space && gTurnip.nullRange.mapped) gTurnip.space->unmap(&gTurnip.nullRange);
            if (gTurnip.space && gTurnip.nullRange.bytes) gTurnip.space->release(&gTurnip.nullRange);
            gTurnip.nullRange = {};
            gTurnip.zeros.release();
            delete gTurnip.space;
            gTurnip.space = nullptr;
        }
        delete gTurnip.device;
        gTurnip.device = nullptr;
        delete gTurnip.rings;
        gTurnip.rings = nullptr;
        gTurnip.rootPa = 0u;
    };

    gTurnip.space = new GpuSpace;
    gTurnip.device = new GpuDevice;
    gTurnip.rings = new YudiA730Rings;
    if (!gTurnip.space || !gTurnip.device || !gTurnip.rings) { cleanupPartial(); return kIOReturnNoMemory; }
    if (!gTurnip.rings->init(nullptr, hwRingSubmit, hwRingCompleted)) { cleanupPartial(); return kIOReturnNoMemory; }

    const uint64_t spaceBytes = UINT64_C(1) << ias;
    const uint64_t poolStart = UINT64_C(0x100000000);   /* 4 GiB, matching NativeAdrenoGpuContext GpuClientVaStart */
    const uint64_t maxPoolEnd = poolStart + (UINT64_C(512) << 30);
    const uint64_t poolEnd = spaceBytes < maxPoolEnd ? spaceBytes : maxPoolEnd;
    const GpuSpaceConfig spaceCfg = {ias, 40u, spaceBytes, poolStart, poolEnd};
    uint64_t rootPa = 0u;
    IOReturn st = gTurnip.space->prepare(spaceCfg, &rootPa);
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] GpuSpace::prepare failed: 0x%x\n", unsigned(st));
        cleanupPartial();
        return st;
    }
    gTurnip.rootPa = rootPa;
    const GpuWalker walker = {nullptr, rootPa, walkerFlush, walkerStill, walkerSettle, walkerFault, nullptr};
    st = gTurnip.space->attach(walker);
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] GpuSpace::attach failed: 0x%x\n", unsigned(st));
        cleanupPartial();
        return st;
    }

    /* SMMU safety guards (matching LiuqinGpuHandOver.cpp):
     * 1. Map IOVA 0..64 KiB read-only to a zeroed page so NULL GPU pointers never fault SMMU CB0.
     * 2. Reserve GMEM IOVA aperture (0x1000000..0x1200000) out of client allocations.
     * 3. Mark ring0/memptrs0/pwrup/scratch ArmSmmu4KPrivileged (hw_apriv) so unprivileged user IBs
     *    cannot corrupt CP kernel buffers while CP itself accesses them via CP_APRIV_CNTL. */
    st = gTurnip.zeros.allocate(GpuPageSize, 40u, true);
    if (!st) st = gTurnip.space->reserveAt(&gTurnip.nullRange, 0u, kNullBytes);
    if (!st) st = gTurnip.space->fill(&gTurnip.nullRange, gTurnip.zeros, {ArmSmmu4KRead, false});
    if (!st) st = gTurnip.space->reserveAt(&gTurnip.gmemRange, kGmemBase, kGmemBytes);
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] null/gmem guard map failed: 0x%x\n", unsigned(st));
        cleanupPartial();
        return st;
    }

    /* Map the 5 fixed kernel GPU buffers (sqe R+X, ring0 R+Priv, memptrs0/pwrup/scratch R+W+Priv, NC). */
    for (unsigned i = 0; i < kKernelBufCount; ++i) {
        const YudiTurnipKbuf &b = hw->buffers[i];
        IODeviceMemory *dm = IODeviceMemory::withRange(b.physical, b.bytes);
        if (!dm) {
            IOLog("[YUDI-TURNIP] kbuf[%u] withRange failed (pa=0x%llx len=0x%llx)\n",
                  i, (unsigned long long)b.physical, (unsigned long long)b.bytes);
            cleanupPartial();
            return kIOReturnNoMemory;
        }
        st = gTurnip.kmem[i].import(dm, 0u, size_t(b.bytes), 40u);
        dm->release();
        if (!st) st = gTurnip.kmem[i].wire();
        if (!st) st = gTurnip.space->reserveAt(&gTurnip.krange[i], b.iova, b.bytes);
        const unsigned perms = (i == 0u) ? unsigned(ArmSmmu4KRead | ArmSmmu4KExecute)
                             : (i == 1u) ? unsigned(ArmSmmu4KRead | ArmSmmu4KPrivileged)
                                         : unsigned(ArmSmmu4KRead | ArmSmmu4KWrite | ArmSmmu4KPrivileged);
        const GpuAccess acc = {perms, false};
        if (!st) st = gTurnip.space->map(&gTurnip.krange[i], gTurnip.kmem[i], acc);
        if (st != kIOReturnSuccess) {
            IOLog("[YUDI-TURNIP] kbuf[%u] map failed: 0x%x (iova=0x%llx len=0x%llx)\n",
                  i, unsigned(st), (unsigned long long)b.iova, (unsigned long long)b.bytes);
            cleanupPartial();
            return st;
        }
    }

    /* Switch SMMU CB0 TTBR0 from NativeAdrenoVm's boot table to GpuSpace's dynamic page table. */
    const uint64_t ttbr0 = rootPa | (uint64_t(hw->asid) << 48);
    st = hw->installTtbr0(ttbr0);
    if (!st) {
        ttbrSwitched = true;
        st = smmuSyncTlb(0u, 0u);
    }
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] TTBR0 switch failed: 0x%x (ttbr0=0x%llx)\n", unsigned(st), (unsigned long long)ttbr0);
        cleanupPartial();
        return st;
    }

    st = smokeTestSpace(hw->ringSubmitRaw, hw->buffers[4].iova, hw->scratchCpu, hw->memptrsCpu);
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] GpuSpace smoke test FAILED: 0x%x\n", unsigned(st));
        cleanupPartial();
        return st;
    }

    /* Compute GPU working-set budget & WindowServer reserve dynamically across 8/12/16 GiB RAM SKUs. */
    uint32_t budgetMib = 0u;
    PE_parse_boot_argn("gpu-turnip-mem-mib", &budgetMib, sizeof(budgetMib));
    if (!budgetMib) {
        const uint64_t memMib = max_mem >> 20;
        uint64_t autoMib = (memMib > 2048u) ? ((memMib * 3u) / 4u) : 1024u;
        if (autoMib < 2048u) autoMib = 2048u;
        if (autoMib > 8192u) autoMib = 8192u;
        budgetMib = uint32_t(autoMib);
    }
    const uint64_t reserveMib = (budgetMib >= 4096u) ? 1024u : (budgetMib / 4u);

    GpuInfo info{};
    info.chip_id = hw->chipId ? hw->chipId : 0x07030002u;
    info.flags = hw->ioCoherent ? uint32_t(GpuInfoCached) : 0u;
    info.gmem_base = 0x1000000ull;
    info.gmem_bytes = 2u << 20;          /* Adreno 730: 2 MiB GMEM */
    info.uche_trap_base = 0x1fffffffff000ull;
    info.highest_bank_bit = hw->hbb ? hw->hbb : 16u;
    info.ubwc_swizzle = 6u;              /* levels 2 + 3 */
    info.ubwc_version = 4u;              /* UBWC 4.0 */
    info.macrotile_mode = 1u;            /* 8-channel */
    info.cores = 4u;                     /* Adreno 730: 4 SPs */
    info.max_bo_bytes = GpuMemoryMaxBytes;
    info.budget_bytes = uint64_t(budgetMib) << 20;

    gTurnip.retireCall = GpuCallAllocate(turnipRetireCall, nullptr);
    gTurnip.recoverCall = GpuCallAllocate(turnipRecoverCall, nullptr);
    if (!gTurnip.retireCall || !gTurnip.recoverCall) {
        cleanupPartial();
        return kIOReturnNoMemory;
    }

    GpuDeviceConfig cfg{};
    cfg.rings = gTurnip.rings;
    cfg.space = gTurnip.space;
    cfg.power = {nullptr, powerAcquire, powerRelease, powerAwake, powerPlaced, powerPolled, powerRingFailed, powerLog};
    cfg.info = info;
    cfg.output_bits = 40u;
    cfg.render_reserve = reserveMib << 20;

    st = GpuStart(gTurnip.device, accelerator, cfg);
    if (st != kIOReturnSuccess) {
        IOLog("[YUDI-TURNIP] GpuStart failed: 0x%x\n", unsigned(st));
        cleanupPartial();
        return st;
    }

    uint64_t gpuTicks = 0u, cpuAbs = 0u;
    if (readClockPair(&gpuTicks, &cpuAbs)) gTurnip.device->setClock(gpuTicks, cpuAbs);

    __atomic_store_n(&gTurnip.active, 1u, __ATOMIC_RELEASE);
    thread_t tickThread = nullptr;
    if (kernel_thread_start(turnipTickThread, nullptr, &tickThread) == KERN_SUCCESS) thread_deallocate(tickThread);

    IOLog("[YUDI-TURNIP] READY chip=0x%x ias=%u root=0x%llx budget=%uMiB reserve=%lluMiB coh=%u irq=%u\n",
          info.chip_id, ias, (unsigned long long)rootPa, budgetMib, (unsigned long long)reserveMib,
          hw->ioCoherent ? 1u : 0u, hw->irqAttached ? 1u : 0u);
    return kIOReturnSuccess;
}

extern "C" size_t yudi_turnip_describe(char *out, size_t cap) {
    if (!out || !cap) return 0u;
    if (!yudi_turnip_active() || !gTurnip.device) {
        out[0] = 0;
        return 0u;
    }
    size_t used = 0u;
    auto append = [&](int n) {
        if (n > 0) used += size_t(n) < cap - used ? size_t(n) : cap - used - 1u;
    };
    append(snprintf(out, cap, "turnip active=1 submits=%u dwakes=%u fault=%u\n",
                    gTurnip.rings ? gTurnip.rings->submitCount() : 0u,
                    __atomic_load_n(&gTurnip.displayWakes, __ATOMIC_RELAXED),
                    __atomic_load_n(&gTurnip.faulted, __ATOMIC_ACQUIRE)));
    const bool sleeping = (&sheng_system_sleeping && __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) != 0u);
    if (!sleeping && gTurnip.hw.gpuRd && used + 1u < cap) {
        auto rd = gTurnip.hw.gpuRd;
        const uint32_t rbbm = rd(0x0210u), int0 = rd(0x0201u);
        const uint32_t hwf = rd(0x0821u), cpst1 = rd(0x0825u), prot = rd(0x0824u);
        const uint32_t rptr = rd(0x0806u), wptr = rd(0x0807u), bvRptr = rd(0x0a66u);
        const uint64_t ib1 = (uint64_t(rd(0x0929u)) << 32) | rd(0x0928u);
        const uint32_t ib1Rem = rd(0x092au);
        const uint64_t ib2 = (uint64_t(rd(0x092cu)) << 32) | rd(0x092bu);
        const uint32_t ib2Rem = rd(0x092du);
        const uint64_t bvIb1 = (uint64_t(rd(0x0a6eu)) << 32) | rd(0x0a6du);
        const uint32_t bvIb1Rem = rd(0x0a70u);
        const volatile uint32_t *m = gTurnip.hw.memptrsCpu;
        const uint32_t m0 = m ? __atomic_load_n(&m[0], __ATOMIC_ACQUIRE) : 0u;
        const uint32_t m1 = m ? __atomic_load_n(&m[1], __ATOMIC_ACQUIRE) : 0u;
        const uint32_t m2 = m ? __atomic_load_n(&m[2], __ATOMIC_ACQUIRE) : 0u;
        const uint32_t m3 = m ? __atomic_load_n(&m[3], __ATOMIC_ACQUIRE) : 0u;
        append(snprintf(out + used, cap - used,
                        "hw rbbm=0x%x int0=0x%x hwf=0x%x cpst1=0x%x prot=0x%x rb=%u/%u bv_rb=%u mem=%u/%u/%u/%u\n",
                        rbbm, int0, hwf, cpst1, prot, rptr, wptr, bvRptr, m0, m1, m2, m3));
        if (used + 1u < cap) {
            append(snprintf(out + used, cap - used,
                            "ib br1=0x%llx:%u br2=0x%llx:%u bv1=0x%llx:%u\n",
                            (unsigned long long)ib1, ib1Rem,
                            (unsigned long long)ib2, ib2Rem,
                            (unsigned long long)bvIb1, bvIb1Rem));
        }
        if (gTurnip.hw.smmuBase && gTurnip.hw.cb0Offset + 0x70u <= gTurnip.hw.smmuBytes && used + 1u < cap) {
            const volatile uint32_t *cb = reinterpret_cast<const volatile uint32_t *>(gTurnip.hw.smmuBase + gTurnip.hw.cb0Offset);
            const uint32_t fsr = cb[0x58u / 4u], syn0 = cb[0x68u / 4u];
            const uint64_t far = (uint64_t(cb[0x64u / 4u]) << 32) | cb[0x60u / 4u];
            const uint64_t ttbr0 = (uint64_t(cb[0x24u / 4u]) << 32) | cb[0x20u / 4u];
            append(snprintf(out + used, cap - used,
                            "smmu fsr=0x%x far=0x%llx syn0=0x%x ttbr0=0x%llx\n",
                            fsr, (unsigned long long)far, syn0, (unsigned long long)ttbr0));
        }
    }
    if (gTurnip.rings && used + 1u < cap) used += gTurnip.rings->describeRecent(out + used, cap - used);
    if (used + 1u < cap) used += gTurnip.device->describe(out + used, cap - used);
    return used;
}

#endif /* !GPU_HOST_TEST */
