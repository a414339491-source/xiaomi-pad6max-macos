// SPDX-License-Identifier: BSD-2-Clause-Patent
// Xiaomi Pad 6 Max 14 (yudi, SM8475) DPU 8.1 (0x80050000) hardware INTF_1 VBlank IRQ.
//
// Hardware register map verified against stock yudi-capep-0x213.dtb (qcom,mdss_mdp@ae00000:
// interrupts = <0 0x53 4> -> GIC_SPI 83 / INTID 115, qcom,sde-off = 0x1000) and Linux
// mainline drivers/gpu/drm/msm/disp/dpu1/catalog/dpu_8_1_sm8450.h:
//   - MDSS_BASE = 0x0ae00000, MDSS_HW_INTR_STATUS = +0x010 (MDP = bit 0)
//   - MDP_BASE  = 0x0ae01000, MDP_INTR_EN/STATUS/CLEAR = +0x010/+0x014/+0x018
//   - INTF_1 (DSI_0 master) VSYNC = MDP_SSPP_TOP0_INTR bit 27 (1u << 27)
//   - DSI0/DSI1 INTR_CTRL = 0x0ae94110 / 0x0ae96110 (mask bits cleared before SPI attach)
//
// Safety:
//   - All MMIO regions align down to PAGE_SIZE so this works identically on 4K and 16K kernels.
//   - On >256 spurious or unhandled level-triggered IRQs, masks INTF_1 VSYNC AND calls
//     armcpu_spi_mask(115, true) so an IRQ storm cannot occur.

#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <kern/clock.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include "YudiPanelRefresh.h"

extern "C" {
int armcpu_spi_attach(uint32_t intid, bool edge, void (*fn)(void *), void *ctx,
                      uint32_t *outCpu, uint64_t *outAffinity) __attribute__((weak_import));
int armcpu_spi_mask(uint32_t intid, bool masked) __attribute__((weak_import));
bool sheng_display_standby_mmio_enter(void) __attribute__((weak_import));
bool sheng_display_standby_clocks_enter(void) __attribute__((weak_import));
void sheng_display_standby_mmio_exit(void) __attribute__((weak_import));
bool sheng_display_standby_clocks_gated(void) __attribute__((weak_import));
uint64_t mach_continuous_time(void);

typedef void (*ShengExtVblankCb)(uint64_t absTime, uint64_t contTime, void *ctx);

// Live telemetry exported to Port 0 `dpu` command:
// [0]=enabled, [1]=armed, [2]=faulted, [3]=spurious, [4]=attached, [5]=suspended,
// [6]=lastHwIntrStatus, [7]=lastMdpIntrEn, [8]=lastMdpIntrStatus
volatile uint64_t yudi_dpu_vblank_irqs = 0;
volatile uint32_t yudi_dpu_vblank_stats[9] = {0, 0, 0, 0, 0, 0, 0, 0, 0};
volatile uint32_t yudi_dpu_vblank_refresh_mhz = 0;
}

namespace {

constexpr uint64_t kMdssBase = 0x0ae00000ULL;
constexpr uint64_t kMdpBase  = 0x0ae01000ULL;
constexpr uint64_t kRegSpan  = 0x1000ULL;

constexpr uint32_t kMdssGicIntId      = 32u + 83u; // GIC_SPI 83 (0x53)
constexpr uint32_t kMdssHwIntrStatus  = 0x010u;
constexpr uint32_t kMdssIntrMdpBit    = (1u << 0);

constexpr uint32_t kMdpIntrEn           = 0x010u;
constexpr uint32_t kMdpIntrStatus       = 0x014u;
constexpr uint32_t kMdpIntrClear        = 0x018u;
constexpr uint32_t kMdpIrqIntf0Underrun = (1u << 24);
constexpr uint32_t kMdpIrqIntf0Vsync    = (1u << 25);
constexpr uint32_t kMdpIrqIntf1Vsync    = (1u << 27);
constexpr uint32_t kMdpIrqAllManaged    = kMdpIrqIntf1Vsync | kMdpIrqIntf0Vsync | kMdpIrqIntf0Underrun;

constexpr uint32_t kSpuriousLimit       = 256u;
constexpr uint32_t kExtUnderrunMax      = 64u;

struct VblankState {
    IOMemoryMap *mdssMap;
    IOMemoryMap *mdpMap;
    volatile uint32_t *mdssVa;
    volatile uint32_t *mdpVa;
    IOSimpleLock *intrLock;
    void (*volatile cb)(void *);
    void *volatile cbCtx;
    ShengExtVblankCb volatile extCb;
    void *volatile extCbCtx;
    volatile uint64_t lastAbs;
    YudiVblankSpan span; // IRQ-context only; invalidated across CPUs via atomic spanEpoch
    volatile uint32_t spanEpoch;
    volatile uint32_t initState; // 0=uninit, 1=initing, 2=ready, 3=disabled/failed
    volatile uint32_t wanted;
    volatile uint32_t suspended;
    volatile uint32_t faulted;
    volatile uint32_t spurious;
    volatile uint32_t extEnabled;
    volatile uint32_t extVblanks;
    volatile uint32_t extUnderruns;
    volatile uint32_t extUnderrunMasked;
};

VblankState gVb = {};

static inline uint32_t rd32(volatile uint32_t *base, uint32_t off) {
    uint32_t v = base[off >> 2];
    __asm__ volatile("dsb ld" ::: "memory");
    return v;
}

static inline void wr32(volatile uint32_t *base, uint32_t off, uint32_t val) {
    base[off >> 2] = val;
    __asm__ volatile("dsb sy" ::: "memory");
}

static volatile uint32_t *mapPageAligned(uint64_t pa, uint64_t bytes, IOMemoryMap **outMap) {
    const uint64_t mask = static_cast<uint64_t>(PAGE_SIZE) - 1ull;
    const uint64_t off = pa & mask;
    const uint64_t span = (bytes + off + mask) & ~mask;
    IODeviceMemory *mem = IODeviceMemory::withRange(pa - off, span);
    if (!mem) return nullptr;
    IOMemoryMap *map = mem->map(kIOMapAnywhere | kIOMapInhibitCache);
    mem->release();
    if (!map) return nullptr;
    *outMap = map;
    return reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress() + off);
}

// S5-01: lock-free DISP_CC clock-gating MMIO guard preventing EL1 SError when clocks are off.
// Always acquire OUTSIDE IOSimpleLockLockDisableInterrupts(gVb.intrLock).
struct VblankMmioGuard {
    bool active = false;
    bool paired = false;
    VblankMmioGuard() {
        if (&sheng_display_standby_mmio_enter != nullptr &&
            &sheng_display_standby_mmio_exit != nullptr) {
            active = sheng_display_standby_mmio_enter();
            paired = active;
        } else if (&sheng_display_standby_clocks_gated != nullptr) {
            active = !sheng_display_standby_clocks_gated();
        } else {
            active = true;
        }
    }
    ~VblankMmioGuard() {
        if (paired && &sheng_display_standby_mmio_exit != nullptr) {
            sheng_display_standby_mmio_exit();
        }
    }
    bool entered() const { return active; }
};

// Clocks-only MMIO guard for clamshell external DP (INTF_0 VSYNC/UNDERRUN & fault shutoff):
// permits MMIO whenever DISP_CC clocks are live even when internal panel mmioReady == 0.
struct VblankClocksMmioGuard {
    bool active = false;
    bool paired = false;
    VblankClocksMmioGuard() {
        if (&sheng_display_standby_clocks_enter != nullptr &&
            &sheng_display_standby_mmio_exit != nullptr) {
            active = sheng_display_standby_clocks_enter();
            paired = active;
        } else if (&sheng_display_standby_clocks_gated != nullptr) {
            active = !sheng_display_standby_clocks_gated();
        } else {
            active = true;
        }
    }
    ~VblankClocksMmioGuard() {
        if (paired && &sheng_display_standby_mmio_exit != nullptr) {
            sheng_display_standby_mmio_exit();
        }
    }
    bool entered() const { return active; }
};

static void vblankFaultShutoff(uint32_t hwSt, uint32_t mdpSt) {
    __atomic_store_n(&gVb.faulted, 1u, __ATOMIC_RELEASE);
    __atomic_fetch_add(&gVb.spanEpoch, 1u, __ATOMIC_ACQ_REL);
    __atomic_store_n(&yudi_dpu_vblank_refresh_mhz, 0u, __ATOMIC_RELEASE);
    yudi_dpu_vblank_stats[2] = 1u;
    yudi_dpu_vblank_stats[6] = hwSt;
    yudi_dpu_vblank_stats[8] = mdpSt;
    if (gVb.mdpVa) {
        VblankClocksMmioGuard mmio;
        if (mmio.entered()) {
            IOInterruptState ist = gVb.intrLock ? IOSimpleLockLockDisableInterrupts(gVb.intrLock) : 0;
            const uint32_t cur = rd32(gVb.mdpVa, kMdpIntrEn);
            yudi_dpu_vblank_stats[7] = cur;
            wr32(gVb.mdpVa, kMdpIntrEn, cur & ~kMdpIrqAllManaged);
            wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqAllManaged);
            if (gVb.intrLock) IOSimpleLockUnlockEnableInterrupts(gVb.intrLock, ist);
        }
    }
    if (&armcpu_spi_mask) {
        (void)armcpu_spi_mask(kMdssGicIntId, true);
    }
}

static void extVblankApplyHw(bool enable) {
    if (!gVb.mdpVa || __atomic_load_n(&gVb.faulted, __ATOMIC_ACQUIRE) != 0u) return;
    VblankClocksMmioGuard mmio;
    if (!mmio.entered()) return;
    IOInterruptState ist = gVb.intrLock ? IOSimpleLockLockDisableInterrupts(gVb.intrLock) : 0;
    const uint32_t cur = rd32(gVb.mdpVa, kMdpIntrEn);
    if (enable) {
        __atomic_store_n(&gVb.extUnderrunMasked, 0u, __ATOMIC_RELEASE);
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf0Vsync | kMdpIrqIntf0Underrun);
        wr32(gVb.mdpVa, kMdpIntrEn, cur | kMdpIrqIntf0Vsync | kMdpIrqIntf0Underrun);
    } else {
        wr32(gVb.mdpVa, kMdpIntrEn, cur & ~(kMdpIrqIntf0Vsync | kMdpIrqIntf0Underrun));
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf0Vsync | kMdpIrqIntf0Underrun);
    }
    if (gVb.intrLock) IOSimpleLockUnlockEnableInterrupts(gVb.intrLock, ist);
    if (enable && &armcpu_spi_mask) (void)armcpu_spi_mask(kMdssGicIntId, false);
}

static void vblankApplyHw(bool enable) {
    if (!gVb.mdpVa || __atomic_load_n(&gVb.faulted, __ATOMIC_ACQUIRE) != 0u) return;
    VblankMmioGuard mmio;
    if (!mmio.entered()) {
        if (!enable) yudi_dpu_vblank_stats[1] = 0u;
        return;
    }
    IOInterruptState ist = gVb.intrLock ? IOSimpleLockLockDisableInterrupts(gVb.intrLock) : 0;
    const uint32_t cur = rd32(gVb.mdpVa, kMdpIntrEn);
    if (enable) {
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf1Vsync);
        wr32(gVb.mdpVa, kMdpIntrEn, cur | kMdpIrqIntf1Vsync);
        yudi_dpu_vblank_stats[1] = 1u;
    } else {
        __atomic_fetch_add(&gVb.spanEpoch, 1u, __ATOMIC_ACQ_REL);
        wr32(gVb.mdpVa, kMdpIntrEn, cur & ~kMdpIrqIntf1Vsync);
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf1Vsync);
        yudi_dpu_vblank_stats[1] = 0u;
    }
    if (gVb.intrLock) IOSimpleLockUnlockEnableInterrupts(gVb.intrLock, ist);
}

static void yudiDpuVblankIrq(void *) {
    if (!gVb.mdssVa || !gVb.mdpVa) return;
    if (__atomic_load_n(&gVb.faulted, __ATOMIC_ACQUIRE) != 0u) {
        if (&armcpu_spi_mask) (void)armcpu_spi_mask(kMdssGicIntId, true);
        return;
    }

    const uint32_t hwSt = rd32(gVb.mdssVa, kMdssHwIntrStatus);
    if ((hwSt & kMdssIntrMdpBit) == 0u) {
        // Never touch DSI_INTR_CTRL from VBlank IRQ (matches upstream ShengDisplayStandby.cpp).
        const uint32_t sp = __atomic_add_fetch(&gVb.spurious, 1u, __ATOMIC_RELAXED);
        yudi_dpu_vblank_stats[3] = sp;
        yudi_dpu_vblank_stats[6] = hwSt;
        if (sp > kSpuriousLimit) {
            vblankFaultShutoff(hwSt, 0u);
        }
        return;
    }

    const uint32_t mdpSt = rd32(gVb.mdpVa, kMdpIntrStatus);
    bool handled = false;
    if ((mdpSt & kMdpIrqIntf1Vsync) != 0u) {
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf1Vsync);
        handled = true;
        if (__atomic_load_n(&gVb.suspended, __ATOMIC_ACQUIRE) == 0u) {
            const uint64_t nowAbs = mach_absolute_time();
            __atomic_store_n(&gVb.lastAbs, nowAbs, __ATOMIC_RELEASE);
            __atomic_fetch_add(&yudi_dpu_vblank_irqs, 1ull, __ATOMIC_RELAXED);
            uint64_t nowNs = 0ull;
            absolutetime_to_nanoseconds(nowAbs, &nowNs);
            const uint32_t ep = __atomic_load_n(&gVb.spanEpoch, __ATOMIC_ACQUIRE);
            const uint32_t mhz = yudi_vblank_span_sample(&gVb.span, nowNs, ep);
            if (mhz) __atomic_store_n(&yudi_dpu_vblank_refresh_mhz, mhz, __ATOMIC_RELEASE);
            void (*cb)(void *) = __atomic_load_n(&gVb.cb, __ATOMIC_ACQUIRE);
            void *ctx = __atomic_load_n(&gVb.cbCtx, __ATOMIC_ACQUIRE);
            if (cb) cb(ctx);
        }
    }
    if ((mdpSt & kMdpIrqIntf0Vsync) != 0u) {
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf0Vsync);
        handled = true;
        __atomic_fetch_add(&gVb.extVblanks, 1u, __ATOMIC_RELAXED);
        if (__atomic_load_n(&gVb.extEnabled, __ATOMIC_ACQUIRE) != 0u) {
            ShengExtVblankCb ecb = __atomic_load_n(&gVb.extCb, __ATOMIC_ACQUIRE);
            void *ectx = __atomic_load_n(&gVb.extCbCtx, __ATOMIC_ACQUIRE);
            if (ecb) ecb(mach_absolute_time(), mach_continuous_time(), ectx);
        }
    }
    if ((mdpSt & kMdpIrqIntf0Underrun) != 0u) {
        wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqIntf0Underrun);
        handled = true;
        const uint32_t ur = __atomic_add_fetch(&gVb.extUnderruns, 1u, __ATOMIC_RELAXED);
        if (ur >= kExtUnderrunMax) {
            IOInterruptState ist = gVb.intrLock ? IOSimpleLockLockDisableInterrupts(gVb.intrLock) : 0;
            if (__atomic_exchange_n(&gVb.extUnderrunMasked, 1u, __ATOMIC_ACQ_REL) == 0u) {
                const uint32_t cur = rd32(gVb.mdpVa, kMdpIntrEn);
                wr32(gVb.mdpVa, kMdpIntrEn, cur & ~kMdpIrqIntf0Underrun);
            }
            if (gVb.intrLock) IOSimpleLockUnlockEnableInterrupts(gVb.intrLock, ist);
        }
    }
    if (handled) return;

    const uint32_t sp = __atomic_add_fetch(&gVb.spurious, 1u, __ATOMIC_RELAXED);
    yudi_dpu_vblank_stats[3] = sp;
    yudi_dpu_vblank_stats[6] = hwSt;
    yudi_dpu_vblank_stats[8] = mdpSt;
    if (sp > kSpuriousLimit) {
        vblankFaultShutoff(hwSt, mdpSt);
    }
}

static bool ensureInit(void) {
    uint32_t st = __atomic_load_n(&gVb.initState, __ATOMIC_ACQUIRE);
    if (st == 2u) return true;
    if (st == 3u) return false;
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&gVb.initState, &expected, 1u, false,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        while ((st = __atomic_load_n(&gVb.initState, __ATOMIC_ACQUIRE)) == 1u) {
            IOSleep(1);
        }
        return st == 2u;
    }

    uint32_t en = 0u, dp = 0u;
    PE_parse_boot_argn("dpu-vblank", &en, sizeof(en));
    PE_parse_boot_argn("dp", &dp, sizeof(dp));
    if ((en == 0u && dp < 3u) || !&armcpu_spi_attach) {
        __atomic_store_n(&gVb.initState, 3u, __ATOMIC_RELEASE);
        return false;
    }

    gVb.intrLock = IOSimpleLockAlloc();
    gVb.mdssVa = mapPageAligned(kMdssBase, kRegSpan, &gVb.mdssMap);
    gVb.mdpVa  = mapPageAligned(kMdpBase, kRegSpan, &gVb.mdpMap);
    if (!gVb.intrLock || !gVb.mdssVa || !gVb.mdpVa) {
        IOLog("[YUDI-VBLANK] map failed mdss=%p mdp=%p\n", gVb.mdssVa, gVb.mdpVa);
        __atomic_store_n(&gVb.initState, 3u, __ATOMIC_RELEASE);
        return false;
    }

    const uint32_t preHw  = rd32(gVb.mdssVa, kMdssHwIntrStatus);
    const uint32_t preEn  = rd32(gVb.mdpVa, kMdpIntrEn);
    const uint32_t preSt  = rd32(gVb.mdpVa, kMdpIntrStatus);
    yudi_dpu_vblank_stats[6] = preHw;
    yudi_dpu_vblank_stats[7] = preEn;
    yudi_dpu_vblank_stats[8] = preSt;

    // Mask & clear only our managed MDP bits (INTF_1 VSYNC, INTF_0 VSYNC/UNDERRUN)
    // before attaching level-triggered GIC SPI 83 (INTID 115); never wipe MDP_INTR_EN or write DSI_INTR_CTRL.
    wr32(gVb.mdpVa, kMdpIntrEn, preEn & ~kMdpIrqAllManaged);
    wr32(gVb.mdpVa, kMdpIntrClear, kMdpIrqAllManaged);

    const int rc = armcpu_spi_attach(kMdssGicIntId, false, yudiDpuVblankIrq, nullptr, nullptr, nullptr);
    if (rc != 0) {
        IOLog("[YUDI-VBLANK] armcpu_spi_attach(intid=%u) failed rc=%d\n", kMdssGicIntId, rc);
        __atomic_store_n(&gVb.initState, 3u, __ATOMIC_RELEASE);
        return false;
    }

    yudi_dpu_vblank_stats[0] = 1u;
    yudi_dpu_vblank_stats[4] = 1u;
    __atomic_store_n(&gVb.initState, 2u, __ATOMIC_RELEASE);
    IOLog("[YUDI-VBLANK] attached SM8475 DPU 8.1 INTF_1 VSYNC (SPI 83/INTID %u pre hw=0x%x en=0x%x st=0x%x)\n",
          kMdssGicIntId, preHw, preEn, preSt);
    return true;
}

} // namespace

extern "C" int sheng_dpu_vblank_register(void (*cb)(void *), void *ctx) {
    if (!ensureInit()) return -1;
    __atomic_store_n(&gVb.cbCtx, ctx, __ATOMIC_RELEASE);
    __atomic_store_n(&gVb.cb, cb, __ATOMIC_RELEASE);
    return 0;
}

extern "C" void sheng_dpu_vblank_arm(bool enable) {
    if (__atomic_load_n(&gVb.initState, __ATOMIC_ACQUIRE) != 2u) return;
    const uint32_t want = enable ? 1u : 0u;
    const uint32_t prev = __atomic_exchange_n(&gVb.wanted, want, __ATOMIC_ACQ_REL);
    if (__atomic_load_n(&gVb.suspended, __ATOMIC_ACQUIRE) != 0u) return;
    if (prev == want) {
        // Self-heal (aligned with upstream ShengDisplayStandby 4913bab): if MDP_INTR_EN bit 27
        // was silently cleared by a display mode/ESD reset while wanted==1, re-arm it.
        if (enable && gVb.mdpVa && __atomic_load_n(&gVb.faulted, __ATOMIC_ACQUIRE) == 0u) {
            bool needRearm = false;
            {
                VblankMmioGuard mmio;
                if (mmio.entered()) {
                    needRearm = (rd32(gVb.mdpVa, kMdpIntrEn) & kMdpIrqIntf1Vsync) == 0u;
                }
            }
            if (needRearm) {
                vblankApplyHw(true);
            }
        }
        return;
    }
    vblankApplyHw(enable);
}

extern "C" uint64_t sheng_dpu_vblank_last_abs(void) {
    if (__atomic_load_n(&gVb.initState, __ATOMIC_ACQUIRE) != 2u) return 0ull;
    return __atomic_load_n(&gVb.lastAbs, __ATOMIC_ACQUIRE);
}

extern "C" void yudi_dpu_vblank_suspend(bool suspend) {
    if (__atomic_load_n(&gVb.initState, __ATOMIC_ACQUIRE) != 2u) return;
    const uint32_t val = suspend ? 1u : 0u;
    const uint32_t prev = __atomic_exchange_n(&gVb.suspended, val, __ATOMIC_ACQ_REL);
    yudi_dpu_vblank_stats[5] = val;
    if (prev == val) return;
    if (suspend) {
        // Only mask internal INTF_1 VSYNC (bit 27); NEVER mask SPI 83 while external INTF_0 VSYNC is enabled.
        __atomic_fetch_add(&gVb.spanEpoch, 1u, __ATOMIC_ACQ_REL);
        __atomic_store_n(&yudi_dpu_vblank_refresh_mhz, 0u, __ATOMIC_RELEASE);
        vblankApplyHw(false);
    } else if (__atomic_load_n(&gVb.wanted, __ATOMIC_ACQUIRE) != 0u) {
        vblankApplyHw(true);
    }
}

extern "C" void sheng_ext_vblank_register(ShengExtVblankCb cb, void *ctx) {
    if (cb && !ensureInit()) return;
    __atomic_store_n(&gVb.extCbCtx, ctx, __ATOMIC_RELEASE);
    __atomic_store_n(&gVb.extCb, cb, __ATOMIC_RELEASE);
}

extern "C" void sheng_ext_vblank_frame(uint32_t lines, uint32_t frame_ns) {
    (void)lines;
    (void)frame_ns;
}

extern "C" void sheng_ext_vblank_enable(bool on) {
    if (on && !ensureInit()) return;
    if (__atomic_load_n(&gVb.initState, __ATOMIC_ACQUIRE) != 2u) return;
    __atomic_store_n(&gVb.extEnabled, on ? 1u : 0u, __ATOMIC_RELEASE);
    extVblankApplyHw(on);
}

extern "C" uint32_t sheng_ext_vblank_count(void) {
    return __atomic_load_n(&gVb.extVblanks, __ATOMIC_ACQUIRE);
}

extern "C" uint32_t sheng_ext_underrun_count(void) {
    return __atomic_load_n(&gVb.extUnderruns, __ATOMIC_ACQUIRE);
}
