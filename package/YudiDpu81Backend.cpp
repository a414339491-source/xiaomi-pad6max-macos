// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8475 (Xiaomi Pad 6 Max 14 / yudi) DPU 8.1 (0x80050000) UBWC 4.0 Hardware Scanout Backend.
//
// Registers with GopFramebuffer's NativeDpuBackend.h interface to provide:
//   - Dual-LM split-pipe 2880x1800 @ 120 Hz scanout on VIG0 (0x4000, x=0..1439) + VIG1 (0x6000, x=1440..2879)
//   - Mainline SM8450/SM8475 MDSS UBWC 4.0 decoder setup (MDSS+0x58 readback, MDSS+0x144/0x150/0x154
//     with readback verification and automatic rollback on mismatch; ubwc_4_0_hbb16 matching Adreno 730v3)
//   - Per-pipe SSPP UBWC 4.0 BGRA8 (WZYX unpack 0x03010002, FETCH_MODE=2, UBWC_STATIC_CTRL=1<<30,
//     FETCH_CONFIG HBB, SW_PIX_EXT, BWC_EN|PE_OVERRIDE) + W1C SSPP_UBWC_ERROR_STATUS (0x138) telemetry
//   - Preserves SM8475 120 Hz real-time urgent QoS LUTs on VIG0/VIG1 so Metal bursts never starve dual-DSI
//   - Zero-overhead same-layout fast-flip (SRC0_ADDR / SRC2_ADDR + CTL_FLUSH=0x3 only)
//   - Seamless LINEAR <-> UBWC 4.0 transitions (restores exact UEFI/ABL VIG0/VIG1 registers on LINEAR)
//   - Fixed-size UBWC companion/direct registry + DPUQ live scanout slot lookup for NativeMetal V2
//
// All MMIO mappings align down to PAGE_SIZE so this driver works identically on 16 KiB and 4 KiB kernels.

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#include "NativeDpuBackend.h"

#ifndef YUDI_DPU81_HOST_TEST
#include <IOKit/IOLib.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSSharedPtr.h>
#include <mach/mach_time.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
#endif

namespace {

// SM8475 (yudi) panel and DPU 8.1 hardware constants (Linux mainline dpu_8_1_sm8450.h + ubwc_config.c).
constexpr uint32_t kYudiPanelWidth        = 2880u;
constexpr uint32_t kYudiPanelHeight       = 1800u;
constexpr uint32_t kYudiDefaultHz         = 120u;

constexpr uint64_t kMdssPhysBase          = 0x0ae00000ULL;
constexpr uint64_t kMdpMapPhysBase        = 0x0ae00000ULL; // 16 KiB aligned; MDP begins at +0x1000
constexpr uint64_t kMdpMapSize            = 0x00084000ULL; // 0xae00000..0xae84000 (covers MDSS+MDP)
constexpr uint32_t kMdpOffsetInMap        = 0x00001000u;

// MDSS_TOP UBWC 4.0 register offsets (MDSS-relative, 0x0ae00000)
constexpr uint32_t kMdssUbwcDecHwVer      = 0x0058u;
constexpr uint32_t kMdssUbwcStaticReg     = 0x0144u;
constexpr uint32_t kMdssUbwcCtrl2Reg      = 0x0150u;
constexpr uint32_t kMdssUbwcPredModeReg   = 0x0154u;

// MDP_TOP SSPP VIG0/VIG1 & CTL0 offsets (MDP-relative, 0x0ae01000)
constexpr uint32_t kVigBases[2]           = {0x04000u, 0x06000u};
constexpr uint32_t kCtl0Base              = 0x15000u;
constexpr uint32_t kCtlFlush              = 0x0018u;
constexpr uint32_t kCtlFlushVig01         = 0x00000003u; // BIT(0)=VIG0 | BIT(1)=VIG1
constexpr uint32_t kCtlFlushLm01          = (1u << 6) | (1u << 7);

// SSPP register offsets (pipe-relative)
constexpr uint32_t kSsppSrcSize           = 0x0000u;
constexpr uint32_t kSsppSrcImgSize        = 0x0004u;
constexpr uint32_t kSsppSrcXy             = 0x0008u;
constexpr uint32_t kSsppOutSize           = 0x000cu;
constexpr uint32_t kSsppOutXy             = 0x0010u;
constexpr uint32_t kSsppSrc0Addr          = 0x0014u;
constexpr uint32_t kSsppSrc1Addr          = 0x0018u;
constexpr uint32_t kSsppSrc2Addr          = 0x001cu;
constexpr uint32_t kSsppSrc3Addr          = 0x0020u;
constexpr uint32_t kSsppSrcYstride0       = 0x0024u;
constexpr uint32_t kSsppSrcYstride1       = 0x0028u;
constexpr uint32_t kSsppSrcFormat         = 0x0030u;
constexpr uint32_t kSsppSrcUnpackPat      = 0x0034u;
constexpr uint32_t kSsppSrcOpMode         = 0x0038u;
constexpr uint32_t kSsppUbwcStaticCtrl    = 0x0044u;
constexpr uint32_t kSsppFetchConfig       = 0x0048u;
constexpr uint32_t kSsppDangerLut         = 0x0060u;
constexpr uint32_t kSsppSafeLut           = 0x0064u;
constexpr uint32_t kSsppQosCtrl           = 0x006cu;
constexpr uint32_t kSsppCreqLut0          = 0x0074u;
constexpr uint32_t kSsppCreqLut1          = 0x0078u;
constexpr uint32_t kSsppSwPixExtC0Lr      = 0x0100u;
constexpr uint32_t kSsppSwPixExtC0Tb      = 0x0104u;
constexpr uint32_t kSsppSwPixExtC0Req     = 0x0108u;
constexpr uint32_t kSsppSwPixExtC1Lr      = 0x0110u;
constexpr uint32_t kSsppSwPixExtC1Tb      = 0x0114u;
constexpr uint32_t kSsppSwPixExtC1Req     = 0x0118u;
constexpr uint32_t kSsppSwPixExtC3Lr      = 0x0120u;
constexpr uint32_t kSsppSwPixExtC3Tb      = 0x0124u;
constexpr uint32_t kSsppSwPixExtC3Req     = 0x0128u;
constexpr uint32_t kSsppUbwcErrorStatus   = 0x0138u;

// Mainline dpu_hw_sspp.c / msm_mdss.c UBWC 4.0 bitfields
constexpr uint32_t kUbwcDefaultHbb        = 16u; // SM8450/SM8475 ubwc_4_0_hbb16
constexpr uint32_t kUbwcDefaultSwizzle    = 6u;  // UBWC_SWIZZLE_ENABLE_LVL2 | LVL3
constexpr uint32_t kDpuFetchCfgReset      = 0x00000087u;
constexpr uint32_t kMdpOpBwcEn            = 1u << 0;
constexpr uint32_t kMdpOpPeOverride       = 1u << 31;
constexpr uint32_t kUbwcFetchMode         = 2u << 30;
constexpr uint32_t kUbwcBgraUnpackWzyx    = 0x03010002u;
constexpr uint32_t kUbwcStaticCtrlRgb40   = 1u << 30;
constexpr uint32_t kUbwcErrClearBit       = 1u << 31;

constexpr uint32_t encodeMainlineMdssUbwcStatic(uint32_t swizzle, uint32_t hbb,
                                                bool bankSpread, bool macrotile) {
    const uint32_t hbbEnc = (hbb >= 13u && hbb <= 20u) ? (hbb - 13u) : 3u;
    return (swizzle & 0x7u) |
           (bankSpread ? (1u << 3) : 0u) |
           ((hbbEnc & 0x7u) << 4) |
           (macrotile ? (1u << 12) : 0u);
}

constexpr uint32_t encodeMainlineFetchConfig(uint32_t hbb) {
    const uint32_t hbbEnc = (hbb >= 13u && hbb <= 20u) ? (hbb - 13u) : 3u;
    return kDpuFetchCfgReset | (hbbEnc << 18);
}

constexpr bool ubwcCovers(uint32_t totalBytes, uint32_t pixelOffset, uint32_t pixelPitch,
                          uint32_t flagPitch, uint64_t w, uint64_t h) {
    if (!totalBytes || totalBytes > (64u << 20)) return false;
    if (pixelOffset < 4096u || pixelOffset >= totalBytes || (pixelOffset & 4095u) != 0u) return false;
    if (!pixelPitch || pixelPitch > 0xffffu || (pixelPitch & 255u) != 0u) return false;
    if (!flagPitch || flagPitch > 0xffffu || (flagPitch & 63u) != 0u) return false;
    if (!w || !h) return false;
    if (w > pixelPitch / 4u) return false;
    if (h > (totalBytes - pixelOffset) / pixelPitch) return false;
    if ((w + 15u) / 16u > flagPitch) return false;
    if ((h + 3u) / 4u > pixelOffset / flagPitch) return false;
    return true;
}

struct MmioOps {
    void *cookie;
    uint32_t (*rdMdss)(void *cookie, uint32_t off);
    void     (*wrMdss)(void *cookie, uint32_t off, uint32_t val);
    uint32_t (*rdMdp)(void *cookie, uint32_t off);
    void     (*wrMdp)(void *cookie, uint32_t off, uint32_t val);
    uint64_t (*nowAbs)(void *cookie);
    void     (*barrier)(void *cookie);
};

#ifndef YUDI_DPU81_HOST_TEST
struct KernelMmio {
    OSSharedPtr<IOMemoryMap> map;
    volatile uint8_t *base = nullptr;

    bool mapAll() {
        const uint64_t pageMask = uint64_t(PAGE_SIZE) - 1u;
        const uint64_t alignedPhys = kMdpMapPhysBase & ~pageMask;
        const uint64_t offset = kMdpMapPhysBase - alignedPhys;
        const uint64_t span = (kMdpMapSize + offset + pageMask) & ~pageMask;
        IODeviceMemory *mem = IODeviceMemory::withRange(alignedPhys, span);
        if (!mem) return false;
        map = OSSharedPtr<IOMemoryMap>(mem->map(kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
        mem->release();
        base = map ? reinterpret_cast<volatile uint8_t *>(map->getVirtualAddress() + offset) : nullptr;
        return base != nullptr;
    }

    void unmapAll() {
        map.reset();
        base = nullptr;
    }

    uint32_t rdMdss(uint32_t off) const {
        return (base && off + 4u <= kMdpOffsetInMap)
            ? *reinterpret_cast<const volatile uint32_t *>(base + off) : 0u;
    }
    void wrMdss(uint32_t off, uint32_t val) const {
        if (base && off + 4u <= kMdpOffsetInMap)
            *reinterpret_cast<volatile uint32_t *>(base + off) = val;
    }
    uint32_t rdMdp(uint32_t off) const {
        return (base && uint64_t(kMdpOffsetInMap) + off + 4u <= kMdpMapSize)
            ? *reinterpret_cast<const volatile uint32_t *>(base + kMdpOffsetInMap + off) : 0u;
    }
    void wrMdp(uint32_t off, uint32_t val) const {
        if (base && uint64_t(kMdpOffsetInMap) + off + 4u <= kMdpMapSize)
            *reinterpret_cast<volatile uint32_t *>(base + kMdpOffsetInMap + off) = val;
    }
};

KernelMmio gKernelMmio;

uint32_t kRdMdss(void *c, uint32_t off) { return static_cast<KernelMmio *>(c)->rdMdss(off); }
void     kWrMdss(void *c, uint32_t off, uint32_t v) { static_cast<KernelMmio *>(c)->wrMdss(off, v); }
uint32_t kRdMdp(void *c, uint32_t off) { return static_cast<KernelMmio *>(c)->rdMdp(off); }
void     kWrMdp(void *c, uint32_t off, uint32_t v) { static_cast<KernelMmio *>(c)->wrMdp(off, v); }
uint64_t kNowAbs(void *) { return mach_absolute_time(); }
void     kBarrier(void *) { __asm__ volatile("dsb sy" ::: "memory"); }
#endif

struct Dpu81State {
    MmioOps io{};
    uint32_t width = kYudiPanelWidth;
    uint32_t height = kYudiPanelHeight;
    uint32_t refreshHz = kYudiDefaultHz;

    bool started = false;
    bool hasLayout = false;
    bool ubwcReady = false;
    bool lastUbwcActive = false;
    uint32_t lastStride = 0u;
    uint32_t lastPixelPitch = 0u;
    uint32_t lastFlagPitch = 0u;

    uint32_t hbb = kUbwcDefaultHbb;
    uint32_t ubwcDecVer = 0u;
    uint32_t ubwcMdss144 = 0u;
    uint32_t ubwcCtrl2 = 0u;
    uint32_t ubwcPred = 0u;

    // Saved bootloader linear VIG0 register state for clean UBWC -> LINEAR restore.
    uint32_t bootBgraFmt = 0x000237ffu;
    uint32_t bootBgraPat = 0x03020001u;
    uint32_t bootOpMode = 0u;
    uint32_t bootFetchCfg = kDpuFetchCfgReset;

    uint32_t pendingFlushMask = 0u;
    native_dpu::SurfaceKey liveKey{};
    native_dpu::SurfaceKey stagedKey{};
    bool hasLiveKey = false;
    bool hasStagedKey = false;
    uint64_t liveSlotKey = 0u;

    // Telemetry counters.
    uint32_t presents = 0u;
    uint32_t fastFlips = 0u;
    uint32_t fullPrograms = 0u;
    uint32_t latches = 0u;
    uint32_t ubwcFlips = 0u;
    uint32_t ubwcErrorEvents = 0u;
    uint32_t ubwcLastErrMask = 0u;
};

Dpu81State gDpu81;

// Fixed-size UBWC surface/companion registry + DPUQ scanout slot table.
constexpr unsigned kUbwcMaxEntries  = 64u;
constexpr unsigned kScanoutMaxSlots = 12u;

struct UbwcRegistryEntry {
    uint64_t physical = 0u;
    void *compDesc = nullptr;
    uint32_t totalBytes = 0u;
    uint32_t pixelOffset = 0u;
    uint32_t pixelPitch = 0u;
    uint32_t flagPitch = 0u;
    uint32_t users = 0u;
};

UbwcRegistryEntry gUbwcEntries[kUbwcMaxEntries];
uint64_t gScanoutSlotPa[kScanoutMaxSlots];
uint32_t gUbwcEntryCount = 0u;

#ifndef YUDI_DPU81_HOST_TEST
IOLock *gUbwcLock = nullptr;
void ubwcLock()   { if (gUbwcLock) IOLockLock(gUbwcLock); }
void ubwcUnlock() { if (gUbwcLock) IOLockUnlock(gUbwcLock); }
#else
void ubwcLock()   {}
void ubwcUnlock() {}
#endif

extern "C" void yudiDpu81SyncDiag(void);

bool ubwcStoreEntry(uint64_t physical, void *compDesc, uint32_t totalBytes,
                    uint32_t pixelOffset, uint32_t pixelPitch, uint32_t flagPitch) {
    if (!physical || (physical & 4095u) ||
        !ubwcCovers(totalBytes, pixelOffset, pixelPitch, flagPitch, pixelPitch / 4u, 1u)) {
        return false;
    }
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return false;
#endif
    bool ok = false;
    bool addedComp = false;
    ubwcLock();
    int emptyIdx = -1;
    bool matched = false;
    for (unsigned i = 0; i < kUbwcMaxEntries; ++i) {
        auto &e = gUbwcEntries[i];
        if (!e.physical) {
            if (emptyIdx < 0) emptyIdx = int(i);
            continue;
        }
        if (e.physical != physical) {
            if (compDesc && e.compDesc == compDesc) { matched = true; break; }
            continue;
        }
        matched = true;
        if (e.compDesc == compDesc && e.totalBytes == totalBytes &&
            e.pixelOffset == pixelOffset && e.pixelPitch == pixelPitch &&
            e.flagPitch == flagPitch && e.users != UINT32_MAX) {
            if (!e.compDesc) ++e.users;
            ok = true;
        }
        break;
    }
    if (!matched && emptyIdx >= 0) {
        auto &e = gUbwcEntries[emptyIdx];
        e = {physical, compDesc, totalBytes, pixelOffset, pixelPitch, flagPitch, 1u};
        ++gUbwcEntryCount;
        addedComp = (compDesc != nullptr);
        ok = true;
    }
    ubwcUnlock();
#ifndef YUDI_DPU81_HOST_TEST
    if (addedComp && compDesc) static_cast<IOMemoryDescriptor *>(compDesc)->retain();
#endif
    (void)addedComp;
    return ok;
}

void applySm8475VigQos(Dpu81State &st) {
    for (uint32_t vig : kVigBases) {
        st.io.wrMdp(st.io.cookie, vig + kSsppDangerLut, 0x03ffffffu);
        st.io.wrMdp(st.io.cookie, vig + kSsppSafeLut,   0x0000e000u);
        st.io.wrMdp(st.io.cookie, vig + kSsppCreqLut0,  0x77777777u);
        st.io.wrMdp(st.io.cookie, vig + kSsppCreqLut1,  0x02366677u);
        const uint32_t qos = st.io.rdMdp(st.io.cookie, vig + kSsppQosCtrl);
        st.io.wrMdp(st.io.cookie, vig + kSsppQosCtrl, qos | 0x1u);
    }
}

bool layerValidForDpu81(const Dpu81State &st, const native_dpu::LayerDesc *layers, uint32_t count) {
    if (!layers || count != 1u || !layers[0].active) return false;
    const auto &L = layers[0];
    if (!L.iova || L.video.enabled() || L.format != native_dpu::kFmtBgra8) return false;
    if (L.geom.sx != 0u || L.geom.sy != 0u || L.geom.dx != 0u || L.geom.dy != 0u) return false;
    if (L.geom.sw != st.width || L.geom.sh != st.height ||
        L.geom.dw != st.width || L.geom.dh != st.height) return false;
    if ((st.width & 1u) != 0u) return false;
    if (L.ubwc.active) {
        if (!st.ubwcReady) return false;
        if (!ubwcCovers(L.ubwc.totalBytes, L.ubwc.pixelOffset, L.ubwc.pixelPitch,
                        L.ubwc.flagPitch, st.width, st.height)) return false;
    } else {
        if (!L.stride || L.stride < st.width * 4u || L.stride > 0xffffu) return false;
    }
    return true;
}

void programPipesFull(Dpu81State &st, const native_dpu::LayerDesc &L) {
    const uint32_t halfW = st.width / 2u;
    const uint32_t h = st.height;
    const uint32_t reqSize = (h << 16) | halfW;
    const uint32_t imgSize = (h << 16) | st.width;

    for (unsigned p = 0; p < 2u; ++p) {
        const uint32_t base = kVigBases[p];
        const uint32_t srcX = p * halfW;

        st.io.wrMdp(st.io.cookie, base + kSsppSrcSize,    reqSize);
        st.io.wrMdp(st.io.cookie, base + kSsppSrcImgSize, imgSize);
        st.io.wrMdp(st.io.cookie, base + kSsppSrcXy,      srcX);
        st.io.wrMdp(st.io.cookie, base + kSsppOutSize,    reqSize);
        st.io.wrMdp(st.io.cookie, base + kSsppOutXy,      0u);

        if (L.ubwc.active) {
            st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr,       L.iova + L.ubwc.pixelOffset);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc1Addr,       0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc2Addr,       L.iova);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc3Addr,       0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride0,    L.ubwc.pixelPitch);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride1,    L.ubwc.flagPitch);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcFormat,      (st.bootBgraFmt & ~(3u << 30)) | kUbwcFetchMode);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcUnpackPat,   kUbwcBgraUnpackWzyx);
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcStaticCtrl, kUbwcStaticCtrlRgb40);
            st.io.wrMdp(st.io.cookie, base + kSsppFetchConfig,    encodeMainlineFetchConfig(st.hbb));
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Lr,   0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Tb,   0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Req,  reqSize);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Lr,   0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Tb,   0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Req,  reqSize);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Lr,   0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Tb,   0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Req,  reqSize);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcOpMode,      kMdpOpBwcEn | kMdpOpPeOverride);
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
        } else {
            st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr,       L.iova);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc1Addr,       0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc2Addr,       0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc3Addr,       0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride0,    L.stride & 0xffffu);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride1,    0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcFormat,      st.bootBgraFmt);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcUnpackPat,   st.bootBgraPat);
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcStaticCtrl, 0u);
            st.io.wrMdp(st.io.cookie, base + kSsppFetchConfig,    st.bootFetchCfg);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcOpMode,      st.bootOpMode);
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
        }
    }
    const uint32_t flushMask = kCtlFlushVig01 | kCtlFlushLm01;
    st.io.barrier(st.io.cookie);
    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFlush, flushMask);
    st.io.barrier(st.io.cookie);
    st.pendingFlushMask = flushMask;
}

void programPipesFastFlip(Dpu81State &st, const native_dpu::LayerDesc &L) {
    for (uint32_t vig : kVigBases) {
        if (L.ubwc.active) {
            st.io.wrMdp(st.io.cookie, vig + kSsppSrc0Addr, L.iova + L.ubwc.pixelOffset);
            st.io.wrMdp(st.io.cookie, vig + kSsppSrc2Addr, L.iova);
        } else {
            st.io.wrMdp(st.io.cookie, vig + kSsppSrc0Addr, L.iova);
        }
    }
    st.io.barrier(st.io.cookie);
    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFlush, kCtlFlushVig01);
    st.io.barrier(st.io.cookie);
    st.pendingFlushMask = kCtlFlushVig01;
}

bool dpu81Start(void *ctx, uint32_t width, uint32_t height, uint32_t hz) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st) return false;
    if (!width) width = kYudiPanelWidth;
    if (!height) height = kYudiPanelHeight;
    if ((width & 1u) != 0u || width > 4096u || height > 4096u) return false;

#ifndef YUDI_DPU81_HOST_TEST
    if (!st->io.rdMdp) {
        if (!gKernelMmio.mapAll()) return false;
        st->io = {&gKernelMmio, kRdMdss, kWrMdss, kRdMdp, kWrMdp, kNowAbs, kBarrier};
    }
    unsigned hbbArg = kUbwcDefaultHbb;
    if (PE_parse_boot_argn("gpu-hbb", &hbbArg, sizeof(hbbArg)) && hbbArg >= 13u && hbbArg <= 17u) {
        st->hbb = hbbArg;
    } else {
        st->hbb = kUbwcDefaultHbb;
    }
#else
    if (!st->io.rdMdp) return false;
#endif

    st->width = width;
    st->height = height;
    st->refreshHz = (hz == 60u || hz == 90u || hz == 120u) ? hz : kYudiDefaultHz;

    // Save bootloader linear VIG0 configuration before any UBWC mutation.
    const uint32_t liveFmt = st->io.rdMdp(st->io.cookie, kVigBases[0] + kSsppSrcFormat);
    const uint32_t livePat = st->io.rdMdp(st->io.cookie, kVigBases[0] + kSsppSrcUnpackPat);
    const uint32_t liveOp  = st->io.rdMdp(st->io.cookie, kVigBases[0] + kSsppSrcOpMode);
    const uint32_t liveCfg = st->io.rdMdp(st->io.cookie, kVigBases[0] + kSsppFetchConfig);
    if (liveFmt) st->bootBgraFmt = liveFmt;
    if (livePat) st->bootBgraPat = livePat;
    st->bootOpMode = liveOp;
    if (liveCfg) st->bootFetchCfg = liveCfg;

    // Apply verified SM8475 120 Hz RT QoS LUTs on VIG0 & VIG1.
    applySm8475VigQos(*st);

    // Configure global MDSS UBWC 4.0 decoder registers with readback verification & rollback.
    const uint32_t decVer  = st->io.rdMdss(st->io.cookie, kMdssUbwcDecHwVer);
    const uint32_t boot144 = st->io.rdMdss(st->io.cookie, kMdssUbwcStaticReg);
    const uint32_t boot150 = st->io.rdMdss(st->io.cookie, kMdssUbwcCtrl2Reg);
    const uint32_t boot154 = st->io.rdMdss(st->io.cookie, kMdssUbwcPredModeReg);

    st->ubwcReady = false;
    st->ubwcDecVer = decVer;
    st->ubwcMdss144 = boot144;
    st->ubwcCtrl2 = boot150;
    st->ubwcPred = boot154;

    if ((decVer >> 24) == 0x40u) {
        const uint32_t target144 = encodeMainlineMdssUbwcStatic(kUbwcDefaultSwizzle, st->hbb, true, true);
        const uint32_t target150 = 2u; // UBWC 4.0 tag (qcom_ubwc_version_tag)
        const uint32_t target154 = 1u; // UBWC prediction mode enabled
        if (boot144 == target144 && boot150 == target150 && boot154 == target154) {
            st->ubwcReady = true;
        } else {
            st->io.wrMdss(st->io.cookie, kMdssUbwcStaticReg, target144);
            st->io.wrMdss(st->io.cookie, kMdssUbwcCtrl2Reg, target150);
            st->io.wrMdss(st->io.cookie, kMdssUbwcPredModeReg, target154);
            st->io.barrier(st->io.cookie);
            const uint32_t rb144 = st->io.rdMdss(st->io.cookie, kMdssUbwcStaticReg);
            const uint32_t rb150 = st->io.rdMdss(st->io.cookie, kMdssUbwcCtrl2Reg);
            const uint32_t rb154 = st->io.rdMdss(st->io.cookie, kMdssUbwcPredModeReg);
            if (rb144 == target144 && rb150 == target150 && rb154 == target154) {
                st->ubwcMdss144 = rb144;
                st->ubwcCtrl2 = rb150;
                st->ubwcPred = rb154;
                st->ubwcReady = true;
            } else {
                st->io.wrMdss(st->io.cookie, kMdssUbwcStaticReg, boot144);
                st->io.wrMdss(st->io.cookie, kMdssUbwcCtrl2Reg, boot150);
                st->io.wrMdss(st->io.cookie, kMdssUbwcPredModeReg, boot154);
                st->io.barrier(st->io.cookie);
            }
        }
    }

    st->started = true;
    st->hasLayout = false;
    st->lastUbwcActive = false;
    st->pendingFlushMask = 0u;
    yudiDpu81SyncDiag();

#ifndef YUDI_DPU81_HOST_TEST
    IOLog("[YUDI-DPU81] start %ux%u@%uHz dec=0x%x m144=0x%x->0x%x c2=%u->%u pr=%u->%u hbb=%u ubwc_rdy=%u fmt=0x%x pat=0x%x\n",
          st->width, st->height, st->refreshHz, decVer,
          boot144, st->ubwcMdss144, boot150, st->ubwcCtrl2, boot154, st->ubwcPred,
          st->hbb, st->ubwcReady ? 1u : 0u, st->bootBgraFmt, st->bootBgraPat);
#endif
    return true;
}

void dpu81Stop(void *ctx) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st) return;
    st->started = false;
    st->hasLayout = false;
    st->ubwcReady = false;
    st->pendingFlushMask = 0u;
    st->hasLiveKey = false;
    st->hasStagedKey = false;
    __atomic_store_n(&st->liveSlotKey, 0ULL, __ATOMIC_RELEASE);
#ifndef YUDI_DPU81_HOST_TEST
    if (st->io.cookie == &gKernelMmio) {
        gKernelMmio.unmapAll();
        st->io = {};
    }
#endif
    yudiDpu81SyncDiag();
}

bool dpu81CanScanout(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    return st && st->started && layerValidForDpu81(*st, layers, layerCount);
}

bool dpu81Present(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount,
                  bool fastFlip, uint64_t *outLatchHint) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started || !layerValidForDpu81(*st, layers, layerCount)) return false;

    const auto &L = layers[0];
    const bool sameLayout = fastFlip && st->hasLayout &&
                            st->lastUbwcActive == L.ubwc.active &&
                            st->lastStride == L.stride &&
                            (!L.ubwc.active || (st->lastPixelPitch == L.ubwc.pixelPitch &&
                                                st->lastFlagPitch == L.ubwc.flagPitch));

    if (sameLayout) {
        programPipesFastFlip(*st, L);
        ++st->fastFlips;
    } else {
        programPipesFull(*st, L);
        st->hasLayout = true;
        st->lastUbwcActive = L.ubwc.active;
        st->lastStride = L.stride;
        st->lastPixelPitch = L.ubwc.pixelPitch;
        st->lastFlagPitch = L.ubwc.flagPitch;
        ++st->fullPrograms;
    }

    st->stagedKey = L.surface;
    st->hasStagedKey = true;
    const uint64_t slotKey = L.surface.first ? L.surface.first : L.iova;
    __atomic_store_n(&st->liveSlotKey, slotKey, __ATOMIC_RELEASE);

    // Observe & W1C-clear per-pipe UBWC error status on VIG0 & VIG1.
    for (uint32_t vig : kVigBases) {
        const uint32_t err = st->io.rdMdp(st->io.cookie, vig + kSsppUbwcErrorStatus);
        if (err) {
            ++st->ubwcErrorEvents;
            st->ubwcLastErrMask = err;
            st->io.wrMdp(st->io.cookie, vig + kSsppUbwcErrorStatus, kUbwcErrClearBit);
        }
    }

    if (L.ubwc.active) ++st->ubwcFlips;
    ++st->presents;
    if (outLatchHint && st->io.nowAbs) *outLatchHint = st->io.nowAbs(st->io.cookie);
    yudiDpu81SyncDiag();
    return true;
}

bool dpu81Blank(void *ctx, bool blankOn) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started) return false;
    if (blankOn) {
        st->hasLiveKey = false;
        st->hasStagedKey = false;
        __atomic_store_n(&st->liveSlotKey, 0ULL, __ATOMIC_RELEASE);
    } else {
        st->hasLayout = false;
    }
    return true;
}

bool dpu81PollLatched(void *ctx, uint64_t *outConfirmAbs) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started) return false;
    const uint32_t pending = st->io.rdMdp(st->io.cookie, kCtl0Base + kCtlFlush);
    if ((pending & st->pendingFlushMask) != 0u) return false;

    st->pendingFlushMask = 0u;
    if (st->hasStagedKey) {
        st->liveKey = st->stagedKey;
        st->hasLiveKey = true;
    }
    ++st->latches;
    if (outConfirmAbs && st->io.nowAbs) *outConfirmAbs = st->io.nowAbs(st->io.cookie);
    yudiDpu81SyncDiag();
#ifndef YUDI_DPU81_HOST_TEST
    if (&native_dpu_scanout_released) native_dpu_scanout_released();
#endif
    return true;
}

bool dpu81ScanoutBusy(void *ctx, uint64_t surfaceKey) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    if (!st || !surfaceKey) return false;
    return __atomic_load_n(&st->liveSlotKey, __ATOMIC_ACQUIRE) == surfaceKey;
}

void dpu81ScanoutReleased(void *ctx) {
    (void)ctx;
}

uint32_t dpu81ActiveScanoutKeys(void *ctx, native_dpu::SurfaceKey *outKeys, uint32_t maxKeys) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    if (!st || !outKeys || !maxKeys || !st->hasLiveKey) return 0u;
    outKeys[0] = st->liveKey;
    return 1u;
}

bool dpu81SetRefreshRate(void *ctx, uint32_t hz) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started) return false;
    if (hz != 60u && hz != 90u && hz != 120u) return false;
    st->refreshHz = hz;
    return true;
}

uint32_t dpu81GetRefreshRate(void *ctx) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    return st ? st->refreshHz : kYudiDefaultHz;
}

const NativeDpuBackendOps gYudiDpu81Ops = {
    native_dpu::kBackendAbiVersion,
    sizeof(NativeDpuBackendOps),
    native_dpu::kCapUbwcDirect |
        native_dpu::kCapUbwcCompanion |
        native_dpu::kCapFastFlip |
        native_dpu::kCapDynamicRefresh,
    "sm8475-dpu81-yudi",
    &gDpu81,
    dpu81Start,
    dpu81Stop,
    dpu81CanScanout,
    dpu81Present,
    dpu81Blank,
    dpu81PollLatched,
    nullptr, // delegate per-surface producer fences to NativeLegacyDisplay OPT-E1 path
    dpu81ScanoutBusy,
    dpu81ScanoutReleased,
    dpu81ActiveScanoutKeys,
    dpu81SetRefreshRate,
    dpu81GetRefreshRate,
    nullptr,
};

} // namespace

extern "C" {

// [0] registered (1=yes, 0=off, <0=fail), [1] presents, [2] fastFlips, [3] fullPrograms,
// [4] latches, [5] hbb, [6] ubwcErrorEvents, [7] ubwcFlips
volatile int32_t yudi_dpu81_stats[8];
// [0] ready, [1] decVer, [2] mdss144, [3] ctrl2, [4] pred,
// [5] ubwcFlips, [6] uerrEvents, [7] lastErr, [8] regEntries, [9] hbb
volatile uint32_t yudi_dpu81_ubwc_diag[10];
// Shared with hw.unixnu_dpu_ubwc_scanout sysctl in BootDiagExport.c (0=off, 1=apps, 2=all)
volatile int32_t native_dpu9_ubwc_mode = 0;

void yudiDpu81SyncDiag(void) {
    yudi_dpu81_stats[1] = int32_t(gDpu81.presents);
    yudi_dpu81_stats[2] = int32_t(gDpu81.fastFlips);
    yudi_dpu81_stats[3] = int32_t(gDpu81.fullPrograms);
    yudi_dpu81_stats[4] = int32_t(gDpu81.latches);
    yudi_dpu81_stats[5] = int32_t(gDpu81.hbb);
    yudi_dpu81_stats[6] = int32_t(gDpu81.ubwcErrorEvents);
    yudi_dpu81_stats[7] = int32_t(gDpu81.ubwcFlips);

    yudi_dpu81_ubwc_diag[0] = gDpu81.ubwcReady ? 1u : 0u;
    yudi_dpu81_ubwc_diag[1] = gDpu81.ubwcDecVer;
    yudi_dpu81_ubwc_diag[2] = gDpu81.ubwcMdss144;
    yudi_dpu81_ubwc_diag[3] = gDpu81.ubwcCtrl2;
    yudi_dpu81_ubwc_diag[4] = gDpu81.ubwcPred;
    yudi_dpu81_ubwc_diag[5] = gDpu81.ubwcFlips;
    yudi_dpu81_ubwc_diag[6] = gDpu81.ubwcErrorEvents;
    yudi_dpu81_ubwc_diag[7] = gDpu81.ubwcLastErrMask;
    yudi_dpu81_ubwc_diag[8] = __atomic_load_n(&gUbwcEntryCount, __ATOMIC_RELAXED);
    yudi_dpu81_ubwc_diag[9] = gDpu81.hbb;
}

bool native_dpu_ubwc_ready(void) {
    return __atomic_load_n(&gDpu81.ubwcReady, __ATOMIC_ACQUIRE);
}

bool native_adreno_dpu_ubwc_ready(void) {
    return native_dpu_ubwc_ready();
}

void native_dpu_set_scanout_slot(unsigned slot, uint64_t physical) {
    if (slot < kScanoutMaxSlots) {
        __atomic_store_n(&gScanoutSlotPa[slot], physical, __ATOMIC_RELEASE);
    }
}

bool native_adreno_is_dpu_scanout_surface(uint64_t first_pa) {
    if (!first_pa) return false;
    for (unsigned i = 0; i < kScanoutMaxSlots; ++i) {
        if (__atomic_load_n(&gScanoutSlotPa[i], __ATOMIC_ACQUIRE) == first_pa) return true;
    }
    return false;
}

bool native_adreno_note_ubwc_surface(uint64_t first_pa, uint32_t bytes,
                                     uint32_t m0, uint32_t m1, uint32_t m2) {
    const bool ok = ubwcStoreEntry(first_pa, nullptr, bytes, m0, m1, m2);
    yudiDpu81SyncDiag();
    return ok;
}

bool native_adreno_note_ubwc_companion(uint64_t anchor_pa, void *companion_desc,
                                       uint32_t bytes, uint32_t m0, uint32_t m1, uint32_t m2) {
    const bool ok = companion_desc && ubwcStoreEntry(anchor_pa, companion_desc, bytes, m0, m1, m2);
    yudiDpu81SyncDiag();
    return ok;
}

void native_adreno_clear_ubwc_surface(uint64_t first_pa) {
    if (!first_pa) return;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return;
#endif
    ubwcLock();
    for (auto &e : gUbwcEntries) {
        if (e.physical == first_pa && !e.compDesc && e.users) {
            if (!--e.users) {
                e = {};
                if (gUbwcEntryCount) --gUbwcEntryCount;
            }
            break;
        }
    }
    ubwcUnlock();
    yudiDpu81SyncDiag();
}

void native_adreno_clear_ubwc_by_companion(void *companion_desc) {
    if (!companion_desc) return;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return;
#endif
    bool found = false;
    ubwcLock();
    for (auto &e : gUbwcEntries) {
        if (e.compDesc == companion_desc) {
            e = {};
            if (gUbwcEntryCount) --gUbwcEntryCount;
            found = true;
            break;
        }
    }
    ubwcUnlock();
#ifndef YUDI_DPU81_HOST_TEST
    if (found) static_cast<IOMemoryDescriptor *>(companion_desc)->release();
#endif
    (void)found;
    yudiDpu81SyncDiag();
}

#ifndef YUDI_DPU81_HOST_TEST
bool native_dpu_retain_ubwc_companion(uint64_t anchor_pa, IOMemoryDescriptor **out_comp,
                                      uint32_t *out_total_bytes, uint32_t *out_pixel_offset,
                                      uint32_t *out_pixel_pitch, uint32_t *out_flag_pitch) {
#else
bool native_dpu_retain_ubwc_companion(uint64_t anchor_pa, void **out_comp,
                                      uint32_t *out_total_bytes, uint32_t *out_pixel_offset,
                                      uint32_t *out_pixel_pitch, uint32_t *out_flag_pitch) {
#endif
    if (out_comp) *out_comp = nullptr;
    if (!anchor_pa) return false;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return false;
#endif
    bool found = false;
    void *comp = nullptr;
    uint32_t total = 0u, off = 0u, pitch = 0u, flag = 0u;
    ubwcLock();
    for (const auto &e : gUbwcEntries) {
        if (e.physical == anchor_pa) {
            comp = e.compDesc;
            total = e.totalBytes;
            off = e.pixelOffset;
            pitch = e.pixelPitch;
            flag = e.flagPitch;
#ifndef YUDI_DPU81_HOST_TEST
            if (comp) static_cast<IOMemoryDescriptor *>(comp)->retain();
#endif
            found = true;
            break;
        }
    }
    ubwcUnlock();
    if (!found) return false;
#ifndef YUDI_DPU81_HOST_TEST
    if (comp) {
        auto *md = static_cast<IOMemoryDescriptor *>(comp);
        if (md->prepare() != kIOReturnSuccess) {
            md->release();
            return false;
        }
    }
    if (out_comp) *out_comp = static_cast<IOMemoryDescriptor *>(comp);
#else
    if (out_comp) *out_comp = comp;
#endif
    if (out_total_bytes) *out_total_bytes = total;
    if (out_pixel_offset) *out_pixel_offset = off;
    if (out_pixel_pitch) *out_pixel_pitch = pitch;
    if (out_flag_pitch) *out_flag_pitch = flag;
    yudiDpu81SyncDiag();
    return true;
}

#ifndef YUDI_DPU81_HOST_TEST
bool native_dpu_ubwc_companion_matches(uint64_t anchor_pa, const IOMemoryDescriptor *comp_desc, bool cur_active) {
#else
bool native_dpu_ubwc_companion_matches(uint64_t anchor_pa, const void *comp_desc, bool cur_active) {
#endif
    if (!anchor_pa) return !cur_active;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return !cur_active;
#endif
    bool found = false;
    const void *cur = nullptr;
    ubwcLock();
    for (const auto &e : gUbwcEntries) {
        if (e.physical == anchor_pa) {
            found = true;
            cur = e.compDesc;
            break;
        }
    }
    ubwcUnlock();
    return (found == cur_active) && (!found || cur == comp_desc);
}

void sheng_dpu9_backend_probe(void) {
#ifndef YUDI_DPU81_HOST_TEST
    unsigned enabled = 1u;
    if (PE_parse_boot_argn("dpu81", &enabled, sizeof(enabled)) && enabled == 0u) return;
    unsigned scanout = 0u;
    if (!PE_parse_boot_argn("dpu-scanout", &scanout, sizeof(scanout)) || scanout < 2u) return;
    if (!gUbwcLock) gUbwcLock = IOLockAlloc();
    unsigned ubwcMode = 0u;
    if (PE_parse_boot_argn("dpu-ubwc", &ubwcMode, sizeof(ubwcMode)) && ubwcMode <= 2u) {
        __atomic_store_n(&native_dpu9_ubwc_mode, int32_t(ubwcMode), __ATOMIC_RELEASE);
    }
    if (!native_dpu_register_backend) {
        yudi_dpu81_stats[0] = -1;
        return;
    }
    const int rc = native_dpu_register_backend(&gYudiDpu81Ops);
    yudi_dpu81_stats[0] = (rc == 0) ? 1 : -2;
#endif
}

const NativeDpuBackendOps *yudi_dpu81_backend_ops(void) {
    return &gYudiDpu81Ops;
}

} // extern "C"
