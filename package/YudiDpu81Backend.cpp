// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8475 (Xiaomi Pad 6 Max 14 / yudi) DPU 8.1 (0x80050000) Multi-Layer & UBWC 4.0 Hardware Scanout Backend.
//
// Registers with GopFramebuffer's NativeDpuBackend.h (ABI v2) to provide:
//   - Dual-LM split-pipe 2880x1800 @ 120 Hz across all 8 SM8450/SM8475 SSPP pipes (VIG0..3 + DMA0..3)
//   - 4-layer hardware DPU composition + macOS CursorPlane=1 (independent hardware cursor plane)
//     with exact LM0/LM1 blendstage programming (opaque base layer 0, premultiplied alpha layers 1..3)
//   - Mainline SM8450/SM8475 MDSS UBWC 4.0 decoder setup (MDSS+0x58 readback, MDSS+0x144/0x150/0x154
//     with readback verification and automatic rollback on mismatch; ubwc_4_0_hbb16 matching Adreno 730v3)
//   - Per-pipe SSPP UBWC 4.0 BGRA8 (WZYX unpack 0x03010002, FETCH_MODE=2, UBWC_STATIC_CTRL=1<<30,
//     FETCH_CONFIG HBB, SW_PIX_EXT, BWC_EN|PE_OVERRIDE) + W1C SSPP_UBWC_ERROR_STATUS (0x138) telemetry
//   - SM8475 120 Hz real-time urgent QoS LUTs on all 8 pipes (VIG0..3, DMA0..3)
//   - Zero-overhead same-layout fast-flip (SRC0_ADDR / SRC2_ADDR + CTL_FLUSH pipe bits only)
//   - Fixed-size UBWC companion/direct registry + DPUQ live scanout slot lookup + UBW0 anchor unpair
//
// All MMIO mappings align down to PAGE_SIZE so this driver works identically on 16 KiB and 4 KiB kernels.

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#include "NativeDpuBackend.h"
#include "YudiDpuPcc.h"

#ifndef YUDI_DPU81_HOST_TEST
#include <IOKit/IOLib.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSSharedPtr.h>
#include <mach/mach_time.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
extern "C" volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
extern "C" bool sheng_display_standby_mmio_ready(void) __attribute__((weak_import));
#else
static volatile uint32_t gHostPanelOff = 0u;
static bool gHostStandbyMmioReady = true;
#endif

namespace {

// SM8475 (yudi) panel and DPU 8.1 hardware constants (Linux mainline dpu_8_1_sm8450.h + ubwc_config.c).
constexpr uint32_t kYudiPanelWidth        = 2880u;
constexpr uint32_t kYudiPanelHeight       = 1800u;
constexpr uint32_t kYudiDefaultHz         = 120u;

constexpr uint64_t kMdpMapPhysBase        = 0x0ae00000ULL; // 16 KiB aligned; MDSS at +0, MDP at +0x1000
constexpr uint64_t kMdpMapSize            = 0x00084000ULL; // 0xae00000..0xae84000 (covers MDSS+MDP)
constexpr uint32_t kMdpOffsetInMap        = 0x00001000u;

// MDSS_TOP UBWC 4.0 register offsets (MDSS-relative, 0x0ae00000)
constexpr uint32_t kMdssUbwcDecHwVer      = 0x0058u;
constexpr uint32_t kMdssUbwcStaticReg     = 0x0144u;
constexpr uint32_t kMdssUbwcCtrl2Reg      = 0x0150u;
constexpr uint32_t kMdssUbwcPredModeReg   = 0x0154u;

// SM8450/SM8475 DPU 8.1 8 SSPP pipes: VIG0..3 (0..3), DMA0..3 (4..7). No DMA4/DMA5 on SM8450.
constexpr unsigned kVigCount              = 4u;
constexpr unsigned kDmaCount              = 4u;
constexpr unsigned kPipeCount             = kVigCount + kDmaCount; // 8 pipes
constexpr uint32_t kPipeBases[kPipeCount] = {
    0x04000u, 0x06000u, 0x08000u, 0x0a000u, // VIG0..VIG3
    0x24000u, 0x26000u, 0x28000u, 0x2a000u, // DMA0..DMA3
};

// CTL0 (MDP-relative, DPU 8.1: EXT0..EXT3 only, no EXT4)
constexpr uint32_t kCtl0Base              = 0x15000u;
constexpr uint32_t kCtlLayer0             = 0x0000u;
constexpr uint32_t kCtlFlush              = 0x0018u;
constexpr uint32_t kCtlLayerExt0          = 0x0040u;
constexpr uint32_t kCtlLayerExt1          = 0x0070u;
constexpr uint32_t kCtlLayerExt2          = 0x00a0u;
constexpr uint32_t kCtlFetchPipeActive    = 0x00fcu;
constexpr uint32_t kCtlMixerBorderOut     = 1u << 24;
constexpr uint32_t kCtlFlushLm01          = (1u << 6) | (1u << 7);

// LM0 & LM1 (MDP-relative, sdm845_lm_sblk)
constexpr uint32_t kLmBases[2]            = {0x44000u, 0x45000u};
constexpr uint32_t kLmOpMode              = 0x0000u;
constexpr uint32_t kLmBorderColor0        = 0x0008u;
constexpr uint32_t kLmBorderColor1        = 0x0010u;
// Blend stage offsets for LM_BLEND0..6 (CTL stages 2..8):
//   LM_BLEND0..2 (0x0020..0x0050): initialized opaque once so reset-zero stages never poison the mixer chain.
//   LM_BLEND3..6 (0x0068..0x00b0): active layers 0..3 (CTL stages 5..8).
constexpr uint32_t kLmBlendBase           = 0x0020u;
constexpr uint32_t kLmBlendStride         = 0x0018u;
constexpr uint32_t kLmStageOffsets[4]     = {0x0068u, 0x0080u, 0x0098u, 0x00b0u};
constexpr uint32_t kLmBlendOp             = 0x0000u;
constexpr uint32_t kLmBlendConstAlpha     = 0x0004u;
// Combined alpha mode (DPU 5.x..11.x, matching PadDpuBringup.h:42-47 & ShengDpu9Backend.cpp):
//   Opaque:        FG_ALPHA = FG_CONST (0xff), BG_ALPHA = BG_CONST (0x00) | INV_BG -> 0x00000400
//   Premultiplied: FG_ALPHA = FG_CONST (0xff), BG_ALPHA = FG_PIXEL | INV_BG        -> 0x00000600
constexpr uint32_t kLmBlendOpOpaque       = 0x00000400u;
constexpr uint32_t kLmBlendOpPremulti     = 0x00000600u;
constexpr uint32_t kLmConstAlphaFgFull    = 0x00ff0000u;

// INTF_1 (DSI0) & INTF_2 (DSI1) video-mode registers for hardware frameCounter latch gate.
constexpr uint32_t kIntf1Base             = 0x35000u;
constexpr uint32_t kIntf2Base             = 0x36000u;
constexpr uint32_t kIntfTimingEn          = 0x0000u;
constexpr uint32_t kIntfFrameCount        = 0x00acu;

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
constexpr uint32_t kSsppMultirectOp       = 0x0158u;
constexpr uint32_t kSsppQseed4OpMode      = 0x0a04u;

// Mainline dpu_hw_sspp.c / msm_mdss.c UBWC 4.0 bitfields
constexpr uint32_t kUbwcDefaultHbb        = 16u; // SM8450/SM8475 ubwc_4_0_hbb16
constexpr uint32_t kUbwcDefaultSwizzle    = 6u;  // UBWC_SWIZZLE_ENABLE_LVL2 | LVL3
constexpr uint32_t kDpuFetchCfgReset      = 0x00000087u;
constexpr uint32_t kMdpOpBwcEn            = 1u << 0;
constexpr uint32_t kMdpOpFlipLr           = 1u << 13;
constexpr uint32_t kMdpOpFlipUd           = 1u << 14;
constexpr uint32_t kMdpOpSolidFill        = 1u << 22;
constexpr uint32_t kMdpOpPeOverride       = 1u << 31;
constexpr uint32_t kUbwcFetchMode         = 2u << 30;
constexpr uint32_t kUbwcBgraUnpackWzyx    = 0x03010002u;
constexpr uint32_t kUbwcStaticCtrlRgb40   = 1u << 30;
constexpr uint32_t kUbwcErrClearBit       = 1u << 31;

// Linear BGRA with alpha enabled (VIG0 boot format 0x000237ff has ALPHA_ENABLE=1<<8, 8-8-8-8).
constexpr uint32_t kDefaultLinearBgraFmt  = 0x000237ffu;
constexpr uint32_t kDefaultLinearBgraPat  = 0x03020001u;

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

constexpr uint8_t kPipeCtlFlushBits[kPipeCount] = {0, 1, 2, 18, 11, 12, 24, 25};

constexpr uint32_t pipeCtlFlushBit(unsigned pipe) {
    return pipe < kPipeCount ? (1u << kPipeCtlFlushBits[pipe]) : 0u;
}

constexpr uint32_t pipeFetchActiveBit(unsigned pipe) {
    return pipe < kVigCount ? (1u << (16u + pipe))
                            : (pipe < kPipeCount ? (1u << (pipe - kVigCount)) : 0u);
}

// Mainline dpu_hw_ctl.c ctl_blend_config[] for REC0 on VIG0..3 & DMA0..3.
inline void encodeCtlStage(unsigned pipe, unsigned stage, uint32_t ext[4]) {
    if (pipe >= kPipeCount || stage == 0u || stage > 11u) return;
    struct Map { uint8_t reg, start, bits; uint32_t secMask; };
    static constexpr Map kTbl[kPipeCount] = {
        {0,  0, 3, 1u <<  0}, // VIG0
        {0,  3, 3, 1u <<  2}, // VIG1
        {0,  6, 3, 1u <<  4}, // VIG2
        {0, 26, 3, 1u <<  6}, // VIG3
        {0, 18, 3, 1u << 16}, // DMA0
        {0, 21, 3, 1u << 18}, // DMA1
        {2,  0, 4, 0u},       // DMA2
        {2,  4, 4, 0u},       // DMA3
    };
    const Map &m = kTbl[pipe];
    const uint32_t mask = (1u << m.bits) - 1u;
    ext[m.reg] &= ~(mask << m.start);
    ext[m.reg] |= (stage & mask) << m.start;
    if (m.secMask) {
        if (stage & (1u << m.bits)) ext[1] |= m.secMask;
        else ext[1] &= ~m.secMask;
    }
}

// Dedicated (LM0, LM1) pipe pair per active z-order slot (0..3):
//   slot 0 -> VIG0 (LM0), VIG1 (LM1)  [Desktop / Base layer, stage 5]
//   slot 1 -> DMA0 (LM0), DMA1 (LM1)  [CursorPlane / Overlay 1, stage 6]
//   slot 2 -> VIG2 (LM0), VIG3 (LM1)  [Overlay 2, stage 7]
//   slot 3 -> DMA2 (LM0), DMA3 (LM1)  [Overlay 3, stage 8]
// Strictly preserves ascending SourceSplit pipe priority (left < right) on every pair.
constexpr uint8_t kSlotSlicePipeMap[4][2] = {
    {0u, 1u}, // VIG0, VIG1
    {4u, 5u}, // DMA0, DMA1
    {2u, 3u}, // VIG2, VIG3
    {6u, 7u}, // DMA2, DMA3
};

constexpr unsigned pipeForSlotSlice(unsigned orderIdx, unsigned slice) {
    return (orderIdx < 4u && slice < 2u) ? kSlotSlicePipeMap[orderIdx][slice] : 0u;
}

constexpr void packBorderColor(uint32_t argb, uint32_t &c0, uint32_t &c1) {
    const uint32_t a = ((argb >> 24) & 0xffu) * 0x10u;
    const uint32_t r = ((argb >> 16) & 0xffu) * 0x10u;
    const uint32_t g = ((argb >>  8) & 0xffu) * 0x10u;
    const uint32_t b = ((argb >>  0) & 0xffu) * 0x10u;
    // Qualcomm LM_BORDER_COLOR_0 = [C1(B):27:16 | C0(G):11:0], _1 = [C3(A):27:16 | C2(R):11:0]
    c0 = (g & 0xfffu) | ((b & 0xfffu) << 16);
    c1 = (r & 0xfffu) | ((a & 0xfffu) << 16);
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

struct PipeAssign {
    uint8_t pipe;
    uint8_t layer;
    uint8_t orderIdx;
    uint8_t slice;
    uint8_t stage;
    uint16_t ox0, ox1;
    uint16_t oy0, oy1;
};

struct FramePlan {
    PipeAssign items[kPipeCount];
    uint8_t count = 0u;
    uint8_t activeLayerCount = 0u;
    bool baseFullScreen = false;
};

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

// Seqlock-protected 3-stage preparing -> armed -> shown scanout-busy tracker.
// Matches caihong v404 & ShengDpu9Backend: tracks ONLY scaled or UBWC-companion surfaces
// (both first PA and anchor PA) so GPU never overwrites a live UBWC companion while never
// stalling WindowServer's in-place linear desktop or cursor surfaces.
struct ScanoutBusyTracker {
    static constexpr unsigned kCap = native_dpu::kMaxLayers * 2u;
    volatile uint32_t seq = 0u;
    volatile uint64_t prep[kCap] = {};
    volatile uint64_t armed[kCap] = {};
    volatile uint64_t shown[kCap] = {};
    volatile uint32_t prepCount = 0u;
    volatile uint32_t armedCount = 0u;
    volatile uint32_t shownCount = 0u;
    native_dpu::SurfaceKey shownKeys[native_dpu::kMaxLayers] = {};
    native_dpu::SurfaceKey armedKeys[native_dpu::kMaxLayers] = {};
    uint32_t shownKeyCount = 0u;
    uint32_t armedKeyCount = 0u;

    uint32_t writeBegin() {
        const uint32_t s = __atomic_load_n(&seq, __ATOMIC_RELAXED) + 1u;
        __atomic_store_n(&seq, s, __ATOMIC_RELEASE);
        __atomic_thread_fence(__ATOMIC_ACQ_REL);
        return s;
    }
    void writeEnd(uint32_t s) {
        __atomic_store_n(&seq, s + 1u, __ATOMIC_RELEASE);
    }

    static uint32_t packPAs(const native_dpu::SurfaceKey *keys, uint32_t count, uint64_t out[kCap]) {
        uint32_t n = 0u;
        for (uint32_t i = 0; i < count && i < native_dpu::kMaxLayers; ++i) {
            if (keys[i].first && n < kCap) out[n++] = keys[i].first;
            if (keys[i].anchorPa && keys[i].anchorPa != keys[i].first && n < kCap) out[n++] = keys[i].anchorPa;
        }
        return n;
    }

    static void storeSet(volatile uint64_t *dst, volatile uint32_t &dstCount,
                         const uint64_t *src, uint32_t n) {
        for (uint32_t i = 0; i < n && i < kCap; ++i) {
            __atomic_store_n(&dst[i], src[i], __ATOMIC_RELAXED);
        }
        __atomic_store_n(&dstCount, n, __ATOMIC_RELEASE);
    }

    void setPreparing(const native_dpu::SurfaceKey *keys, uint32_t count) {
        uint64_t tmp[kCap] = {};
        const uint32_t n = (keys && count) ? packPAs(keys, count, tmp) : 0u;
        const uint32_t s = writeBegin();
        storeSet(prep, prepCount, tmp, n);
        writeEnd(s);
    }

    void arm(const native_dpu::SurfaceKey *keys, uint32_t count) {
        uint64_t tmp[kCap] = {};
        const uint32_t n = (keys && count) ? packPAs(keys, count, tmp) : 0u;
        const uint32_t s = writeBegin();
        armedKeyCount = count < native_dpu::kMaxLayers ? count : native_dpu::kMaxLayers;
        for (uint32_t i = 0; i < armedKeyCount; ++i) armedKeys[i] = keys[i];
        storeSet(armed, armedCount, tmp, n);
        storeSet(prep, prepCount, tmp, 0u);
        writeEnd(s);
    }

    bool promoteArmedToShown() {
        const bool hadShown = __atomic_load_n(&shownCount, __ATOMIC_ACQUIRE) != 0u;
        uint64_t tmp[kCap] = {};
        const uint32_t ac = __atomic_load_n(&armedCount, __ATOMIC_ACQUIRE);
        for (uint32_t i = 0; i < ac && i < kCap; ++i) {
            tmp[i] = __atomic_load_n(&armed[i], __ATOMIC_RELAXED);
        }
        const uint32_t s = writeBegin();
        shownKeyCount = armedKeyCount;
        for (uint32_t i = 0; i < shownKeyCount; ++i) shownKeys[i] = armedKeys[i];
        armedKeyCount = 0u;
        storeSet(shown, shownCount, tmp, ac);
        storeSet(armed, armedCount, tmp, 0u);
        writeEnd(s);
        return hadShown;
    }

    bool clearAll() {
        const bool had = (__atomic_load_n(&prepCount, __ATOMIC_ACQUIRE) |
                          __atomic_load_n(&armedCount, __ATOMIC_ACQUIRE) |
                          __atomic_load_n(&shownCount, __ATOMIC_ACQUIRE)) != 0u;
        uint64_t z[kCap] = {};
        const uint32_t s = writeBegin();
        shownKeyCount = 0u;
        armedKeyCount = 0u;
        storeSet(prep, prepCount, z, 0u);
        storeSet(armed, armedCount, z, 0u);
        storeSet(shown, shownCount, z, 0u);
        writeEnd(s);
        return had;
    }

    bool isBusy(uint64_t pa) const {
        if (!pa) return false;
        auto scan = [pa](const volatile uint64_t *arr, const volatile uint32_t &cnt) -> bool {
            const uint32_t n = __atomic_load_n(&cnt, __ATOMIC_ACQUIRE);
            for (uint32_t i = 0; i < n && i < kCap; ++i) {
                if (__atomic_load_n(&arr[i], __ATOMIC_RELAXED) == pa) return true;
            }
            return false;
        };
        for (unsigned attempt = 0; attempt < 64u; ++attempt) {
            const uint32_t s0 = __atomic_load_n(&seq, __ATOMIC_ACQUIRE);
            if (s0 & 1u) {
#if defined(__aarch64__)
                __asm__ volatile("yield" ::: "memory");
#endif
                continue;
            }
            const bool hit = scan(prep, prepCount) || scan(armed, armedCount) || scan(shown, shownCount);
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
            if (__atomic_load_n(&seq, __ATOMIC_ACQUIRE) == s0) return hit;
#if defined(__aarch64__)
            __asm__ volatile("yield" ::: "memory");
#endif
        }
        return scan(prep, prepCount) || scan(armed, armedCount) || scan(shown, shownCount);
    }

    uint32_t copyActive(native_dpu::SurfaceKey *out, uint32_t maxKeys) const {
        if (!out || !maxKeys) return 0u;
        const uint32_t n = shownKeyCount < maxKeys ? shownKeyCount : maxKeys;
        for (uint32_t i = 0; i < n; ++i) out[i] = shownKeys[i];
        return n;
    }
};

struct Dpu81State {
    MmioOps io{};
    uint32_t width = kYudiPanelWidth;
    uint32_t height = kYudiPanelHeight;
    uint32_t refreshHz = kYudiDefaultHz;

    bool started = false;
    bool blanked = false;
    bool hasLayout = false;
    bool ubwcReady = false;
    bool externalPipesReserved = false;
    uint32_t ubwcPipeMask = 0u;

    uint32_t hbb = kUbwcDefaultHbb;
    uint32_t ubwcDecVer = 0u;
    uint32_t ubwcMdss144 = 0u;
    uint32_t ubwcCtrl2 = 0u;
    uint32_t ubwcPred = 0u;

    // Saved bootloader linear VIG0 & LM register state.
    uint32_t bootBgraFmt = kDefaultLinearBgraFmt;
    uint32_t bootBgraPat = kDefaultLinearBgraPat;
    uint32_t bootOpModeBase = 0u;
    uint32_t bootFetchCfg = kDpuFetchCfgReset;
    uint32_t bootLmOpMode[2] = {};

    native_dpu::FetchLayout lastLayout{};
    FramePlan lastPlan{};

    uint32_t pendingFlushMask = 0u;
    ScanoutBusyTracker busy{};

    // Telemetry counters.
    uint32_t presents = 0u;
    uint32_t fastFlips = 0u;
    uint32_t fullPrograms = 0u;
    uint32_t latches = 0u;
    uint32_t ubwcFlips = 0u;
    uint32_t multiLayerFlips = 0u;
    uint32_t ubwcErrorEvents = 0u;
    uint32_t ubwcLastErrMask = 0u;

    // DPU 8.1 DSPP_0/DSPP_1 PCC color calibration state (True Tone / Night Shift / Color Filters).
    uint32_t pccMode = 1u;
    bool pccEncode = true;
    bool pccNegative = true;
    bool pccBaseCaptured = false;
    bool pccDirty = false;
    bool pccBroken = false;
    uint32_t pccFailCount = 0u;
    uint32_t pccApplies = 0u;
    yudi_pcc::NightShift nightShift{};
    yudi_pcc::State pccState{};
    yudi_pcc::PanelPcc basePcc{};
    yudi_pcc::PanelPcc lastPcc{};
    uint32_t pccReadback[9] = {};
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
IOLock *gHwLock   = nullptr;
void ubwcLock()   { if (gUbwcLock) IOLockLock(gUbwcLock); }
void ubwcUnlock() { if (gUbwcLock) IOLockUnlock(gUbwcLock); }
void hwLock()     { if (gHwLock) IOLockLock(gHwLock); }
void hwUnlock()   { if (gHwLock) IOLockUnlock(gHwLock); }
#else
void ubwcLock()   {}
void ubwcUnlock() {}
void hwLock()     {}
void hwUnlock()   {}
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
    // Retain BEFORE publishing into gUbwcEntries so a concurrent clear_ubwc_by_companion()
    // cannot release compDesc before our retain runs (eliminates post-unlock UAF race).
    if (compDesc) static_cast<IOMemoryDescriptor *>(compDesc)->retain();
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
    if (compDesc && !addedComp) static_cast<IOMemoryDescriptor *>(compDesc)->release();
#endif
    (void)addedComp;
    return ok;
}

void applySm8475AllPipesQos(Dpu81State &st) {
    const unsigned limit = __atomic_load_n(&st.externalPipesReserved, __ATOMIC_ACQUIRE) ? 6u : kPipeCount;
    for (unsigned p = 0; p < limit; ++p) {
        const uint32_t base = kPipeBases[p];
        st.io.wrMdp(st.io.cookie, base + kSsppDangerLut, 0x03ffffffu);
        st.io.wrMdp(st.io.cookie, base + kSsppSafeLut,   0x0000e000u);
        st.io.wrMdp(st.io.cookie, base + kSsppCreqLut0,  0x77777777u);
        st.io.wrMdp(st.io.cookie, base + kSsppCreqLut1,  0x02366677u);
        const uint32_t qos = st.io.rdMdp(st.io.cookie, base + kSsppQosCtrl);
        st.io.wrMdp(st.io.cookie, base + kSsppQosCtrl, qos | 0x1u);
    }
}

bool planLayers(const Dpu81State &st, const native_dpu::LayerDesc *layers, uint32_t count,
                FramePlan &plan) {
    plan = {};
    if (!layers || count > native_dpu::kMaxLayers || (st.width & 1u) != 0u) return false;
    const bool extReserved = __atomic_load_n(&st.externalPipesReserved, __ATOMIC_ACQUIRE);
    const uint32_t maxLayers = extReserved ? 3u : native_dpu::kMaxLayers;
    const uint32_t sliceW = st.width / 2u;

    uint8_t orderIdx = 0u;
    for (uint32_t l = 0; l < count; ++l) {
        const auto &L = layers[l];
        if (!L.active) continue;
        if (orderIdx >= maxLayers) return false;
        // Require unscaled BGRA8 (linear or UBWC 4.0) within panel bounds.
        if (!L.iova || L.video.enabled() || L.format != native_dpu::kFmtBgra8) return false;
        if (L.geom.scaled()) return false;
        if (!L.geom.sw || !L.geom.sh || !L.geom.dw || !L.geom.dh) return false;
        if (L.geom.sx > 16384u || L.geom.sw > 16384u - L.geom.sx ||
            L.geom.sy > 16384u || L.geom.sh > 16384u - L.geom.sy) return false;
        if (L.geom.dx >= st.width || L.geom.dw > st.width - L.geom.dx ||
            L.geom.dy >= st.height || L.geom.dh > st.height - L.geom.dy) return false;

        if (L.ubwc.active) {
            if (!st.ubwcReady) return false;
            if (!ubwcCovers(L.ubwc.totalBytes, L.ubwc.pixelOffset, L.ubwc.pixelPitch,
                            L.ubwc.flagPitch, uint64_t(L.geom.sx) + L.geom.sw,
                            uint64_t(L.geom.sy) + L.geom.sh)) return false;
        } else {
            if (!L.stride || L.stride < (uint64_t(L.geom.sx) + L.geom.sw) * 4u || L.stride > 0xffffu)
                return false;
        }

        if (orderIdx == 0u) {
            plan.baseFullScreen = (L.geom.dx == 0u && L.geom.dy == 0u &&
                                   L.geom.dw == st.width && L.geom.dh == st.height);
        }

        const unsigned s0 = L.geom.dx / sliceW;
        const unsigned s1 = (L.geom.dx + L.geom.dw - 1u) / sliceW;
        for (unsigned s = s0; s <= s1; ++s) {
            if (plan.count >= kPipeCount || s >= 2u) return false;
            const unsigned pipe = pipeForSlotSlice(orderIdx, s);
            if (extReserved && pipe >= 6u) return false;
            const uint32_t lx0 = s * sliceW;
            const uint32_t lx1 = lx0 + sliceW;
            const uint16_t ox0 = uint16_t(L.geom.dx > lx0 ? L.geom.dx : lx0);
            const uint16_t ox1 = uint16_t((L.geom.dx + L.geom.dw) < lx1 ? (L.geom.dx + L.geom.dw) : lx1);
            const uint16_t oy0 = uint16_t(L.geom.dy);
            const uint16_t oy1 = uint16_t(L.geom.dy + L.geom.dh);
            plan.items[plan.count++] = {
                uint8_t(pipe),
                uint8_t(l),
                orderIdx,
                uint8_t(s),
                uint8_t(5u + orderIdx),
                ox0, ox1, oy0, oy1,
            };
        }
        ++orderIdx;
    }
    plan.activeLayerCount = orderIdx;
    return true;
}

void programPipeAddressOnly(Dpu81State &st, const PipeAssign &a, const native_dpu::LayerDesc &L) {
    const uint32_t base = kPipeBases[a.pipe];
    if (L.ubwc.active) {
        st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr, L.iova + L.ubwc.pixelOffset);
        st.io.wrMdp(st.io.cookie, base + kSsppSrc2Addr, L.iova);
    } else {
        st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr, L.iova);
    }
}

void programPipeFull(Dpu81State &st, const PipeAssign &a, const native_dpu::LayerDesc &L) {
    const uint32_t base = kPipeBases[a.pipe];
    const uint32_t sliceW = st.width / 2u;
    const uint32_t outW = uint32_t(a.ox1 - a.ox0);
    const uint32_t outH = uint32_t(a.oy1 - a.oy0);
    const uint32_t lmX = uint32_t(a.ox0) - uint32_t(a.slice) * sliceW;
    const uint32_t lmY = uint32_t(a.oy0);

    const uint32_t srcX = L.geom.sx + (uint32_t(a.ox0) - L.geom.dx);
    const uint32_t srcY = L.geom.sy;
    const uint32_t srcW = outW;
    const uint32_t srcH = outH;
    const uint32_t reqSize = (srcH << 16) | srcW;
    const uint32_t imgW = L.geom.sx + L.geom.sw;
    const uint32_t imgH = L.geom.sy + L.geom.sh;
    const uint32_t pBit = 1u << a.pipe;

    const bool isVig = (a.pipe < kVigCount);
    const uint32_t baseOp = (isVig ? st.bootOpModeBase : 0u) | kMdpOpPeOverride;

    st.io.wrMdp(st.io.cookie, base + kSsppSrcSize,    reqSize);
    st.io.wrMdp(st.io.cookie, base + kSsppSrcImgSize, (imgH << 16) | imgW);
    st.io.wrMdp(st.io.cookie, base + kSsppSrcXy,      (srcY << 16) | srcX);
    st.io.wrMdp(st.io.cookie, base + kSsppOutSize,    (outH << 16) | outW);
    st.io.wrMdp(st.io.cookie, base + kSsppOutXy,      (lmY << 16) | lmX);

    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Lr,  0u);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Tb,  0u);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Req, reqSize);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Lr,  0u);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Tb,  0u);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Req, reqSize);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Lr,  0u);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Tb,  0u);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Req, reqSize);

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
        st.io.wrMdp(st.io.cookie, base + kSsppSrcOpMode,      baseOp | kMdpOpBwcEn);
        st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
        st.ubwcPipeMask |= pBit;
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
        st.io.wrMdp(st.io.cookie, base + kSsppSrcOpMode,      baseOp);
        if (st.ubwcPipeMask & pBit) {
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
            st.ubwcPipeMask &= ~pBit;
        }
    }
    if (isVig) {
        // Keep QSEED4 disabled for 1:1 unscaled pipes.
        st.io.wrMdp(st.io.cookie, base + kSsppQseed4OpMode, 0u);
    }
    st.io.wrMdp(st.io.cookie, base + kSsppMultirectOp, 0u);
}

void programMixersAndCtl0(Dpu81State &st, const FramePlan &plan, uint32_t backgroundArgb, bool blank) {
    uint32_t c0 = 0u, c1 = 0u;
    packBorderColor(blank ? 0xff000000u : (backgroundArgb ? backgroundArgb : 0xff000000u), c0, c1);

    uint32_t fetchActive = 0u;
    uint32_t flushMask = kCtlFlushLm01;

    for (unsigned s = 0; s < 2u; ++s) {
        const uint32_t lm = kLmBases[s];
        st.io.wrMdp(st.io.cookie, lm + kLmBorderColor0, c0);
        st.io.wrMdp(st.io.cookie, lm + kLmBorderColor1, c1);

        // Configure blend stages 0..3 (CTL stages 5..8 -> LM_BLEND3..6):
        //   Base layer 0: opaque if full-screen (protects BGRX alpha=0x00), premultiplied if partial.
        //   Overlay layers 1..3 (including CursorPlane): macOS premultiplied alpha over background.
        uint32_t lmOp = st.bootLmOpMode[s];
        if (!blank) {
            for (unsigned oi = 0; oi < 4u; ++oi) {
                const uint32_t stOff = kLmStageOffsets[oi];
                const uint32_t blendOp = (oi == 0u && plan.baseFullScreen) ? kLmBlendOpOpaque : kLmBlendOpPremulti;
                st.io.wrMdp(st.io.cookie, lm + stOff + kLmBlendConstAlpha, kLmConstAlphaFgFull);
                st.io.wrMdp(st.io.cookie, lm + stOff + kLmBlendOp, blendOp);
            }
            for (unsigned i = 0; i < plan.count; ++i) {
                if (plan.items[i].slice == s) {
                    lmOp |= (1u << (plan.items[i].stage - 1u));
                }
            }
        }
        st.io.wrMdp(st.io.cookie, lm + kLmOpMode, lmOp);

        uint32_t ext[4] = {kCtlMixerBorderOut, 0u, 0u, 0u};
        if (!blank) {
            for (unsigned i = 0; i < plan.count; ++i) {
                const auto &a = plan.items[i];
                if (a.slice != s) continue;
                encodeCtlStage(a.pipe, a.stage, ext);
                fetchActive |= pipeFetchActiveBit(a.pipe);
                flushMask |= pipeCtlFlushBit(a.pipe);
            }
        }
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayer0    + s * 4u, ext[0]);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayerExt0 + s * 4u, ext[1]);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayerExt1 + s * 4u, ext[2]);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayerExt2 + s * 4u, ext[3]);
    }

    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFetchPipeActive, fetchActive);
    st.io.barrier(st.io.cookie);
    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFlush, flushMask);
    st.io.barrier(st.io.cookie);
    st.pendingFlushMask |= flushMask;
}

bool dpu81PccHwAwake(const Dpu81State &st) {
#ifndef YUDI_DPU81_HOST_TEST
    if (&native_legacy_panel_off &&
        __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0u) {
        return false;
    }
    if (&sheng_display_standby_mmio_ready && !sheng_display_standby_mmio_ready()) {
        return false;
    }
#else
    if (__atomic_load_n(&gHostPanelOff, __ATOMIC_ACQUIRE) != 0u) return false;
    if (!gHostStandbyMmioReady) return false;
#endif
    const uint32_t en1 = st.io.rdMdp(st.io.cookie, kIntf1Base + kIntfTimingEn);
    const uint32_t en2 = st.io.rdMdp(st.io.cookie, kIntf2Base + kIntfTimingEn);
    return ((en1 & 1u) != 0u) && ((en2 & 1u) != 0u);
}

void dpu81WritePanelPccAndFlush(Dpu81State &st, const yudi_pcc::PanelPcc &prog) {
    for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
        if (!((prog.dspps >> d) & 1u)) continue;
        for (unsigned o = 0; o < 3u; ++o)
            for (unsigned i = 0; i < 3u; ++i)
                st.io.wrMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccCoef[o][i]), prog.dspp[d].words.w[o][i]);
        st.io.wrMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccOpMode), prog.dspp[d].enabled ? yudi_pcc::kPccEn : 0u);
    }
    st.io.barrier(st.io.cookie);
    for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
        if ((prog.dspps >> d) & 1u)
            st.io.wrMdp(st.io.cookie, kCtl0Base + yudi_pcc::kCtlDspp0Flush + 4u * d, yudi_pcc::kDsppFlushPcc);
    }
    st.io.barrier(st.io.cookie);
    // Never mutate st.pendingFlushMask with kCtlFlushDspp so frame-latch polling stays isolated.
    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFlush, st.pendingFlushMask | yudi_pcc::kCtlFlushDspp);
    st.io.barrier(st.io.cookie);
}

bool dpu81ApplyPccLocked(Dpu81State &st, bool forceReplay) {
    if (st.pccMode == 0u || st.pccBroken) return false;
    if (!st.started || st.blanked || !st.io.rdMdp || !st.io.wrMdp || !dpu81PccHwAwake(st)) {
        st.pccDirty = true;
        return false;
    }

    if (!st.pccBaseCaptured) {
        yudi_pcc::PanelPcc cap{};
        cap.dspps = (1u << yudi_pcc::kDsppCount) - 1u;
        for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
            const bool en = (st.io.rdMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccOpMode)) & yudi_pcc::kPccEn) != 0u;
            for (unsigned c = 0; c < 3u; ++c) {
                if (st.io.rdMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccConstOffset[c])) != 0u) {
                    st.pccBroken = true;
                    st.pccDirty = false;
                    yudiDpu81SyncDiag();
                    return false;
                }
            }
            cap.dspp[d].enabled = en;
            for (unsigned o = 0; o < 3u; ++o)
                for (unsigned i = 0; i < 3u; ++i)
                    cap.dspp[d].words.w[o][i] =
                        st.io.rdMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccCoef[o][i])) & yudi_pcc::kPccWordMask;
        }
        st.basePcc = cap;
        st.lastPcc = cap;
        st.pccBaseCaptured = true;
    }

    const yudi_pcc::PanelPcc wanted = yudi_pcc::buildPanelPcc(
        st.basePcc, st.nightShift, st.pccState, st.pccEncode, st.pccNegative);
    if (!forceReplay && yudi_pcc::same(wanted, st.lastPcc)) {
        st.pccDirty = false;
        return true;
    }

    for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
        if (!((wanted.dspps >> d) & 1u)) continue;
        for (unsigned o = 0; o < 3u; ++o)
            for (unsigned i = 0; i < 3u; ++i)
                st.io.wrMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccCoef[o][i]), wanted.dspp[d].words.w[o][i]);
        st.io.wrMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccOpMode), wanted.dspp[d].enabled ? yudi_pcc::kPccEn : 0u);
    }
    st.io.barrier(st.io.cookie);

    bool ok = true;
    uint32_t rb0[9] = {};
    for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
        if (!((wanted.dspps >> d) & 1u)) continue;
        const uint32_t enRb = st.io.rdMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccOpMode));
        if (((enRb & yudi_pcc::kPccEn) != 0u) != wanted.dspp[d].enabled) ok = false;
        for (unsigned i = 0; i < 3u; ++i) {
            for (unsigned o = 0; o < 3u; ++o) {
                const uint32_t w = st.io.rdMdp(st.io.cookie, yudi_pcc::pccReg(d, yudi_pcc::kPccCoef[o][i])) & yudi_pcc::kPccWordMask;
                if (d == 0u) rb0[i * 3u + o] = w;
                if (w != wanted.dspp[d].words.w[o][i]) ok = false;
            }
        }
    }

    if (ok) {
        for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
            if ((wanted.dspps >> d) & 1u)
                st.io.wrMdp(st.io.cookie, kCtl0Base + yudi_pcc::kCtlDspp0Flush + 4u * d, yudi_pcc::kDsppFlushPcc);
        }
        st.io.barrier(st.io.cookie);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFlush, st.pendingFlushMask | yudi_pcc::kCtlFlushDspp);
        st.io.barrier(st.io.cookie);
        st.lastPcc = wanted;
        st.pccDirty = false;
        ++st.pccApplies;
        for (unsigned k = 0; k < 9u; ++k) st.pccReadback[k] = rb0[k];
        yudiDpu81SyncDiag();
        return true;
    }

    ++st.pccFailCount;
    dpu81WritePanelPccAndFlush(st, st.lastPcc);
    if (st.pccFailCount >= 3u) {
        st.pccBroken = true;
        st.pccDirty = false;
    }
    yudiDpu81SyncDiag();
    return false;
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
        __atomic_store_n(&st->hbb, hbbArg, __ATOMIC_RELEASE);
    } else {
        __atomic_store_n(&st->hbb, kUbwcDefaultHbb, __ATOMIC_RELEASE);
    }
#else
    if (!st->io.rdMdp) return false;
#endif

    hwLock();
    st->width = width;
    st->height = height;
    st->refreshHz = (hz == 60u || hz == 90u || hz == 120u) ? hz : kYudiDefaultHz;

    // Save bootloader linear VIG0 & LM0/LM1 configuration before any mutation.
    // Enforce BGRA8888 with ALPHA_ENABLE (BIT 8, 0x000237ff) even if UEFI VIG0 started in BGRX.
    const uint32_t liveFmt = st->io.rdMdp(st->io.cookie, kPipeBases[0] + kSsppSrcFormat) & ~(3u << 30);
    const uint32_t livePat = st->io.rdMdp(st->io.cookie, kPipeBases[0] + kSsppSrcUnpackPat);
    const uint32_t liveOp  = st->io.rdMdp(st->io.cookie, kPipeBases[0] + kSsppSrcOpMode);
    const uint32_t liveCfg = st->io.rdMdp(st->io.cookie, kPipeBases[0] + kSsppFetchConfig) & ~(7u << 18);
    st->bootBgraFmt = (liveFmt && ((liveFmt & 0x3ffffu) == 0x237ffu)) ? liveFmt : kDefaultLinearBgraFmt;
    st->bootBgraPat = livePat ? livePat : kDefaultLinearBgraPat;
    st->bootOpModeBase = liveOp & ~(kMdpOpBwcEn | kMdpOpFlipLr | kMdpOpFlipUd | kMdpOpSolidFill | kMdpOpPeOverride);
    st->bootFetchCfg = liveCfg ? liveCfg : kDpuFetchCfgReset;
    st->bootLmOpMode[0] = st->io.rdMdp(st->io.cookie, kLmBases[0] + kLmOpMode);
    st->bootLmOpMode[1] = st->io.rdMdp(st->io.cookie, kLmBases[1] + kLmOpMode);

    // Initialize LM_BLEND0..2 (CTL stages 2..4) opaque once so no reset-zero stage poisons the mixer chain.
    for (unsigned s = 0; s < 2u; ++s) {
        const uint32_t lm = kLmBases[s];
        for (unsigned stage = 0; stage < 3u; ++stage) {
            const uint32_t off = lm + kLmBlendBase + stage * kLmBlendStride;
            st->io.wrMdp(st->io.cookie, off + kLmBlendConstAlpha, kLmConstAlphaFgFull);
            st->io.wrMdp(st->io.cookie, off + kLmBlendOp, kLmBlendOpOpaque);
        }
    }

    // Apply verified SM8475 120 Hz RT QoS LUTs on all 8 pipes (VIG0..3 + DMA0..3).
    applySm8475AllPipesQos(*st);

    // Configure global MDSS UBWC 4.0 decoder registers with readback verification & rollback.
    const uint32_t decVer  = st->io.rdMdss(st->io.cookie, kMdssUbwcDecHwVer);
    const uint32_t boot144 = st->io.rdMdss(st->io.cookie, kMdssUbwcStaticReg);
    const uint32_t boot150 = st->io.rdMdss(st->io.cookie, kMdssUbwcCtrl2Reg);
    const uint32_t boot154 = st->io.rdMdss(st->io.cookie, kMdssUbwcPredModeReg);

    st->ubwcReady = false;
    st->ubwcPipeMask = 0u;
    st->ubwcDecVer = decVer;
    st->ubwcMdss144 = boot144;
    st->ubwcCtrl2 = boot150;
    st->ubwcPred = boot154;

    if ((decVer >> 24) == 0x40u) {
        const uint32_t target144 = encodeMainlineMdssUbwcStatic(kUbwcDefaultSwizzle, st->hbb, true, true);
        const uint32_t target150 = 2u; // UBWC 4.0 tag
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
    st->blanked = false;
    st->hasLayout = false;
    st->pendingFlushMask = 0u;
    (void)st->busy.clearAll();
    (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/true);
    yudiDpu81SyncDiag();
    hwUnlock();

#ifndef YUDI_DPU81_HOST_TEST
    IOLog("[YUDI-DPU81] start %ux%u@%uHz dec=0x%x m144=0x%x->0x%x c2=%u->%u pr=%u->%u hbb=%u ubwc_rdy=%u lm_op=(0x%x,0x%x)\n",
          st->width, st->height, st->refreshHz, decVer,
          boot144, st->ubwcMdss144, boot150, st->ubwcCtrl2, boot154, st->ubwcPred,
          st->hbb, st->ubwcReady ? 1u : 0u, st->bootLmOpMode[0], st->bootLmOpMode[1]);
#endif
    return true;
}

void dpu81Stop(void *ctx) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st) return;
    hwLock();
    st->started = false;
    st->blanked = false;
    st->hasLayout = false;
    st->ubwcReady = false;
    st->ubwcPipeMask = 0u;
    st->pendingFlushMask = 0u;
    const bool wake = st->busy.clearAll();
#ifndef YUDI_DPU81_HOST_TEST
    if (st->io.cookie == &gKernelMmio) {
        gKernelMmio.unmapAll();
        st->io = {};
    }
#endif
    yudiDpu81SyncDiag();
    hwUnlock();
#ifndef YUDI_DPU81_HOST_TEST
    if (wake && &native_dpu_scanout_released) native_dpu_scanout_released();
#else
    (void)wake;
#endif
}

bool dpu81CanScanout(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    if (!st || !st->started) return false;
    FramePlan plan{};
    return planLayers(*st, layers, layerCount, plan);
}

bool dpu81PresentWithBackground(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount,
                                uint32_t backgroundArgb, bool fastFlip, uint64_t *outLatchHint) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started) return false;

    hwLock();
    const native_dpu::FetchLayout nextLayout = native_dpu::FetchLayout::fromLayers(layers, layerCount, backgroundArgb);
    const bool reusePlan = fastFlip && st->hasLayout && st->lastLayout.matches(nextLayout) && st->lastPlan.count > 0u;

    // Collect active surface keys for armed scanout-busy tracking (v404 scope):
    // ONLY block GPU writes on scaled layers or UBWC companion descriptors (first != anchorPa);
    // never block WindowServer's in-place linear desktop or unscaled cursor surfaces.
    native_dpu::SurfaceKey busyKeys[native_dpu::kMaxLayers]{};
    uint32_t busyKeyCount = 0u;
    bool anyUbwc = false;
    for (uint32_t i = 0; i < layerCount && i < native_dpu::kMaxLayers; ++i) {
        if (!layers || !layers[i].active) continue;
        if (layers[i].ubwc.active) anyUbwc = true;
        const bool hasCompanion = layers[i].surface.anchorPa != 0u &&
                                  layers[i].surface.first != 0u &&
                                  layers[i].surface.first != layers[i].surface.anchorPa;
        if (!layers[i].video.enabled() && (layers[i].geom.scaled() || hasCompanion)) {
            if (layers[i].surface.first || layers[i].surface.anchorPa) {
                busyKeys[busyKeyCount++] = layers[i].surface;
            }
        }
    }

    if (reusePlan) {
        st->busy.arm(busyKeys, busyKeyCount);
        uint32_t flushMask = 0u;
        for (unsigned i = 0; i < st->lastPlan.count; ++i) {
            const auto &a = st->lastPlan.items[i];
            programPipeAddressOnly(*st, a, layers[a.layer]);
            flushMask |= pipeCtlFlushBit(a.pipe);
        }
        st->io.barrier(st->io.cookie);
        st->io.wrMdp(st->io.cookie, kCtl0Base + kCtlFlush, flushMask);
        st->io.barrier(st->io.cookie);
        st->pendingFlushMask |= flushMask;
        st->blanked = false;
        ++st->fastFlips;
    } else {
        FramePlan plan{};
        if (!planLayers(*st, layers, layerCount, plan)) {
            hwUnlock();
            return false;
        }
        st->busy.arm(busyKeys, busyKeyCount);
        for (unsigned i = 0; i < plan.count; ++i) {
            const auto &a = plan.items[i];
            programPipeFull(*st, a, layers[a.layer]);
        }
        programMixersAndCtl0(*st, plan, backgroundArgb, plan.activeLayerCount == 0u);
        st->lastPlan = plan;
        st->lastLayout = nextLayout;
        st->hasLayout = (plan.activeLayerCount > 0u);
        st->blanked = (plan.activeLayerCount == 0u);
        ++st->fullPrograms;
    }

    // Observe & W1C-clear per-pipe UBWC error status on active pipes.
    for (unsigned i = 0; i < st->lastPlan.count; ++i) {
        const uint32_t base = kPipeBases[st->lastPlan.items[i].pipe];
        const uint32_t err = st->io.rdMdp(st->io.cookie, base + kSsppUbwcErrorStatus);
        if (err) {
            ++st->ubwcErrorEvents;
            st->ubwcLastErrMask = err;
            st->io.wrMdp(st->io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
        }
    }

    if (anyUbwc) ++st->ubwcFlips;
    if (st->lastPlan.activeLayerCount >= 2u) ++st->multiLayerFlips;
    ++st->presents;
    if (st->pccDirty && !st->blanked) {
        (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/true);
    }
    if (outLatchHint && st->io.nowAbs) *outLatchHint = st->io.nowAbs(st->io.cookie);
    yudiDpu81SyncDiag();
    hwUnlock();
    return true;
}

bool dpu81Present(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount,
                  bool fastFlip, uint64_t *outLatchHint) {
    return dpu81PresentWithBackground(ctx, layers, layerCount, 0xff000000u, fastFlip, outLatchHint);
}

bool dpu81Blank(void *ctx, bool blankOn) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started) return false;
    hwLock();
    bool wake = false;
    if (blankOn) {
        FramePlan empty{};
        programMixersAndCtl0(*st, empty, 0xff000000u, true);
        st->lastPlan = empty;
        st->hasLayout = false;
        st->blanked = true;
        wake = st->busy.clearAll();
    } else {
        st->hasLayout = false;
        st->blanked = false;
        st->pccDirty = true;
        (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/true);
    }
    yudiDpu81SyncDiag();
    hwUnlock();
#ifndef YUDI_DPU81_HOST_TEST
    if (wake && &native_dpu_scanout_released) native_dpu_scanout_released();
#else
    (void)wake;
#endif
    return true;
}

bool dpu81PollLatched(void *ctx, uint64_t *outConfirmAbs) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st || !st->started) return false;
    hwLock();
    const uint32_t pending = st->io.rdMdp(st->io.cookie, kCtl0Base + kCtlFlush);
    if ((pending & st->pendingFlushMask) != 0u) {
        hwUnlock();
        return false;
    }

    const bool hadPending = (st->pendingFlushMask != 0u);
    if (hadPending) {
        st->pendingFlushMask = 0u;
        ++st->latches;
    }
    const bool wake = hadPending ? st->busy.promoteArmedToShown() : false;
    if (outConfirmAbs && st->io.nowAbs) *outConfirmAbs = st->io.nowAbs(st->io.cookie);
    yudiDpu81SyncDiag();
    hwUnlock();
#ifndef YUDI_DPU81_HOST_TEST
    if (wake && &native_dpu_scanout_released) native_dpu_scanout_released();
#else
    (void)wake;
#endif
    return true;
}

bool dpu81ScanoutBusy(void *ctx, uint64_t surfaceKey) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    return st ? st->busy.isBusy(surfaceKey) : false;
}

void dpu81ScanoutReleased(void *ctx) {
    (void)ctx;
}

uint32_t dpu81ActiveScanoutKeys(void *ctx, native_dpu::SurfaceKey *outKeys, uint32_t maxKeys) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st) return 0u;
    hwLock();
    const uint32_t n = st->busy.copyActive(outKeys, maxKeys);
    hwUnlock();
    return n;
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

uint32_t dpu81FrameCounter(void *ctx) {
    auto *st = static_cast<const Dpu81State *>(ctx);
    if (!st || !st->started || st->blanked || !st->io.rdMdp) return 0u;
    const uint32_t en1 = st->io.rdMdp(st->io.cookie, kIntf1Base + kIntfTimingEn);
    const uint32_t en2 = st->io.rdMdp(st->io.cookie, kIntf2Base + kIntfTimingEn);
    if (((en1 & 1u) == 0u) || ((en2 & 1u) == 0u)) return 0u;
    const uint32_t fc1 = st->io.rdMdp(st->io.cookie, kIntf1Base + kIntfFrameCount);
    const uint32_t fc2 = st->io.rdMdp(st->io.cookie, kIntf2Base + kIntfFrameCount);
    if (!fc1 || !fc2) return 0u;
    return (int32_t(fc2 - fc1) >= 0) ? fc1 : fc2;
}

void dpu81ReserveScanout(void *ctx, const native_dpu::SurfaceKey *keys, uint32_t count) {
    auto *st = static_cast<Dpu81State *>(ctx);
    if (!st) return;
    hwLock();
    st->busy.setPreparing(keys, count);
    hwUnlock();
}

const NativeDpuBackendOps gYudiDpu81Ops = {
    native_dpu::kBackendAbiVersionV2,
    sizeof(NativeDpuBackendOps),
    native_dpu::kCapMultiLayer |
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
    // ABI v2 tail fields
    dpu81PresentWithBackground,
    dpu81FrameCounter,
    dpu81ReserveScanout,
    native_dpu::kDefaultSlotMaskMultiDpSafe, // slots 0..3 & 8..11 (8 slots, DP-safe)
    1u,                                      // default 1 layer on macOS 27.3 (avoids CursorPlane=1 Swap Queue deadlock & unlocks gopDirectPipeline; dpu-layers=4 opts in)
};

} // namespace

extern "C" {

// [0] registered (1=yes, 0=off, <0=fail), [1] presents, [2] fastFlips, [3] fullPrograms,
// [4] latches, [5] hbb, [6] ubwcErrorEvents, [7] multiLayerFlips
volatile int32_t yudi_dpu81_stats[8];
// [0] ready, [1] decVer, [2] mdss144, [3] ctrl2, [4] pred,
// [5] ubwcFlips, [6] uerrEvents, [7] lastErr, [8] regEntries, [9] hbb
volatile uint32_t yudi_dpu81_ubwc_diag[10];
// [0] mode, [1] applies, [2] fails, [3] broken, [4] enMask, [5] correctionQ16,
// [6] fnMask, [7..15] last DSPP0 readback words +0x10..+0x30
volatile uint32_t yudi_dpu81_pcc_diag[16];
// Shared with hw.unixnu_dpu_ubwc_scanout sysctl in BootDiagExport.c (0=off, 1=apps, 2=all)
volatile int32_t native_dpu9_ubwc_mode = 0;

void yudiDpu81SyncDiag(void) {
    yudi_dpu81_stats[1] = int32_t(gDpu81.presents);
    yudi_dpu81_stats[2] = int32_t(gDpu81.fastFlips);
    yudi_dpu81_stats[3] = int32_t(gDpu81.fullPrograms);
    yudi_dpu81_stats[4] = int32_t(gDpu81.latches);
    yudi_dpu81_stats[5] = int32_t(gDpu81.hbb);
    yudi_dpu81_stats[6] = int32_t(gDpu81.ubwcErrorEvents);
    yudi_dpu81_stats[7] = int32_t(gDpu81.multiLayerFlips);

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

    uint32_t enMask = 0u;
    for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
        if (((gDpu81.lastPcc.dspps >> d) & 1u) && gDpu81.lastPcc.dspp[d].enabled) {
            enMask |= (1u << d);
        }
    }
    yudi_dpu81_pcc_diag[0] = gDpu81.pccMode;
    yudi_dpu81_pcc_diag[1] = gDpu81.pccApplies;
    yudi_dpu81_pcc_diag[2] = gDpu81.pccFailCount;
    yudi_dpu81_pcc_diag[3] = gDpu81.pccBroken ? 1u : 0u;
    yudi_dpu81_pcc_diag[4] = enMask;
    yudi_dpu81_pcc_diag[5] = gDpu81.nightShift.correction();
    yudi_dpu81_pcc_diag[6] = gDpu81.pccState.functions();
    for (unsigned k = 0; k < 9u; ++k) yudi_dpu81_pcc_diag[7u + k] = gDpu81.pccReadback[k];
}

int yudi_dpu81_set_night_shift_matrix(const uint64_t raw[9]) {
    constexpr int kOk = 0;
    constexpr int kBadArg = -536870206;
    constexpr int kUnsup = -536870201;
    if (!raw) return kBadArg;
    hwLock();
    if (gDpu81.pccMode == 0u || gDpu81.pccBroken) {
        hwUnlock();
        return kUnsup;
    }
    const auto res = gDpu81.nightShift.setMatrix(raw);
    if (res == yudi_pcc::NightShift::Input::invalid) {
        hwUnlock();
        return kBadArg;
    }
    if (res == yudi_pcc::NightShift::Input::blank) {
        hwUnlock();
        return kOk;
    }
    gDpu81.pccDirty = true;
    (void)dpu81ApplyPccLocked(gDpu81, /*forceReplay=*/false);
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

int yudi_dpu81_set_brightness_correction(uint32_t scale_q16) {
    constexpr int kOk = 0;
    constexpr int kUnsup = -536870201;
    hwLock();
    if (gDpu81.pccMode == 0u || gDpu81.pccBroken) {
        hwUnlock();
        return kUnsup;
    }
    gDpu81.nightShift.setCorrection(scale_q16);
    gDpu81.pccDirty = true;
    (void)dpu81ApplyPccLocked(gDpu81, /*forceReplay=*/false);
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

int yudi_dpu81_set_swap_color_matrix(const void *matrix_abi2, uint32_t function, uint32_t arg) {
    constexpr int kOk = 0;
    constexpr int kBadArg = -536870206;
    constexpr int kUnsup = -536870201;
    hwLock();
    const bool hasPcc = (gDpu81.pccMode >= 1u && !gDpu81.pccBroken);
    uint64_t raw[9] = {};
    const auto action = yudi_pcc::planSwapColorMatrix(
        matrix_abi2, /*hasOffsets=*/true, hasPcc, function, arg, raw);
    if (action == yudi_pcc::SwapColorMatrixAction::unsupported) {
        hwUnlock();
        return kUnsup;
    }
    if (action == yudi_pcc::SwapColorMatrixAction::noopIdentity) {
        hwUnlock();
        return kOk;
    }
    if (function >= yudi_pcc::State::kFunctions || arg != 0u) {
        hwUnlock();
        return kUnsup;
    }
    const auto decoded = yudi_pcc::decodeS3132(raw, /*acceptSignMagnitude=*/true);
    if (!decoded.ok) {
        hwUnlock();
        return kBadArg;
    }
    gDpu81.pccState.setMatrix(function, decoded.m);
    gDpu81.pccDirty = true;
    (void)dpu81ApplyPccLocked(gDpu81, /*forceReplay=*/false);
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

int yudi_dpu81_set_gamma_table(const void *table, uint32_t byte_len) {
    constexpr int kOk = 0;
    constexpr int kBadArg = -536870206;
    constexpr int kUnsup = -536870201;
    hwLock();
    if (gDpu81.pccMode < 2u || gDpu81.pccBroken) {
        hwUnlock();
        return kUnsup;
    }
    if (!table || byte_len < yudi_pcc::kGammaWords * sizeof(uint32_t)) {
        hwUnlock();
        return kBadArg;
    }
    const auto fit = yudi_pcc::fitGamma(
        static_cast<const uint32_t *>(table), byte_len / uint32_t(sizeof(uint32_t)));
    if (!fit.ok) {
        hwUnlock();
        return kUnsup;
    }
    gDpu81.pccState.setGamma(fit.m);
    gDpu81.pccDirty = true;
    (void)dpu81ApplyPccLocked(gDpu81, /*forceReplay=*/false);
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

bool native_dpu_ubwc_ready(void) {
    return __atomic_load_n(&gDpu81.ubwcReady, __ATOMIC_ACQUIRE);
}

uint32_t native_dpu_ubwc_hbb(void) {
    const uint32_t hbb = __atomic_load_n(&gDpu81.hbb, __ATOMIC_ACQUIRE);
    return (hbb >= 13u && hbb <= 20u) ? hbb : kUbwcDefaultHbb;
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

// Adreno740 PR #44 (UBW0): unpair any UBWC companion or direct entry anchored to anchor_pa.
void native_adreno_clear_ubwc_by_anchor(uint64_t anchor_pa) {
    if (!anchor_pa) return;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return;
#endif
    void *releasedComp = nullptr;
    ubwcLock();
    for (auto &e : gUbwcEntries) {
        if (e.physical == anchor_pa) {
            releasedComp = e.compDesc;
            e = {};
            if (gUbwcEntryCount) --gUbwcEntryCount;
            break;
        }
    }
    ubwcUnlock();
#ifndef YUDI_DPU81_HOST_TEST
    if (releasedComp) static_cast<IOMemoryDescriptor *>(releasedComp)->release();
#endif
    (void)releasedComp;
    yudiDpu81SyncDiag();
}

bool native_dpu_query_ubwc_surface(uint64_t anchor_pa, uint32_t *out_total_bytes,
                                   uint32_t *out_pixel_offset, uint32_t *out_pixel_pitch,
                                   uint32_t *out_flag_pitch) {
    if (!anchor_pa) return false;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return false;
#endif
    bool found = false;
    uint32_t total = 0u, off = 0u, pitch = 0u, flag = 0u;
    ubwcLock();
    for (const auto &e : gUbwcEntries) {
        if (e.physical == anchor_pa) {
            total = e.totalBytes;
            off = e.pixelOffset;
            pitch = e.pixelPitch;
            flag = e.flagPitch;
            found = true;
            break;
        }
    }
    ubwcUnlock();
    if (!found) return false;
    if (out_total_bytes) *out_total_bytes = total;
    if (out_pixel_offset) *out_pixel_offset = off;
    if (out_pixel_pitch) *out_pixel_pitch = pitch;
    if (out_flag_pitch) *out_flag_pitch = flag;
    return true;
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
        if (!out_comp) {
            md->release();
        } else if (md->prepare() != kIOReturnSuccess) {
            md->release();
            return false;
        } else {
            *out_comp = md;
        }
    }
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
    if (!gUbwcLock) gUbwcLock = IOLockAlloc();
    if (!gHwLock) gHwLock = IOLockAlloc();

    unsigned pccMode = 1u;
    if (PE_parse_boot_argn("dpu-pcc", &pccMode, sizeof(pccMode))) {
        gDpu81.pccMode = (pccMode <= 2u) ? pccMode : 1u;
    } else {
        gDpu81.pccMode = 1u;
    }
    unsigned pccEncode = 1u;
    if (PE_parse_boot_argn("dpu-pcc-encode", &pccEncode, sizeof(pccEncode))) {
        gDpu81.pccEncode = (pccEncode != 0u);
    } else {
        gDpu81.pccEncode = true;
    }
    unsigned pccNeg = 1u;
    if (PE_parse_boot_argn("dpu-pcc-negative", &pccNeg, sizeof(pccNeg))) {
        gDpu81.pccNegative = (pccNeg != 0u);
    } else {
        gDpu81.pccNegative = true;
    }
    yudiDpu81SyncDiag();

    unsigned enabled = 1u;
    if (PE_parse_boot_argn("dpu81", &enabled, sizeof(enabled)) && enabled == 0u) return;
    unsigned scanout = 0u;
    if (!PE_parse_boot_argn("dpu-scanout", &scanout, sizeof(scanout)) || scanout < 2u) return;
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

bool yudi_dpu81_acquire_external_pipes(bool acquire) {
    hwLock();
    if (!acquire) {
        __atomic_store_n(&gDpu81.externalPipesReserved, false, __ATOMIC_RELEASE);
        gDpu81.hasLayout = false;
        hwUnlock();
        return true;
    }

    __atomic_store_n(&gDpu81.externalPipesReserved, true, __ATOMIC_RELEASE);
    if (gDpu81.started && gDpu81.io.rdMdp && gDpu81.io.wrMdp) {
        const uint32_t extFetchBits = pipeFetchActiveBit(6u) | pipeFetchActiveBit(7u);
        const uint32_t liveFetch = gDpu81.io.rdMdp(gDpu81.io.cookie, kCtl0Base + kCtlFetchPipeActive);
        bool hadExtInPlan = false;
        for (unsigned i = 0; i < gDpu81.lastPlan.count; ++i) {
            if (gDpu81.lastPlan.items[i].pipe >= 6u) {
                hadExtInPlan = true;
                break;
            }
        }
        if (hadExtInPlan || (liveFetch & extFetchBits) != 0u) {
            const FramePlan prevPlan = gDpu81.lastPlan;
            const bool prevHasLayout = gDpu81.hasLayout;
            const uint32_t prevPendingFlush = gDpu81.pendingFlushMask;

            FramePlan trimmed{};
            trimmed.baseFullScreen = gDpu81.lastPlan.baseFullScreen;
            uint8_t maxOrder = 0u;
            for (unsigned i = 0; i < gDpu81.lastPlan.count; ++i) {
                const auto &it = gDpu81.lastPlan.items[i];
                if (it.pipe < 6u) {
                    trimmed.items[trimmed.count++] = it;
                    if (it.orderIdx + 1u > maxOrder) maxOrder = uint8_t(it.orderIdx + 1u);
                }
            }
            trimmed.activeLayerCount = maxOrder;
            programMixersAndCtl0(gDpu81, trimmed, 0xff000000u, gDpu81.blanked);
            const uint32_t detachFlush = kCtlFlushLm01 | pipeCtlFlushBit(6u) | pipeCtlFlushBit(7u);
            gDpu81.io.wrMdp(gDpu81.io.cookie, kCtl0Base + kCtlFlush, detachFlush);
            if (gDpu81.io.barrier) gDpu81.io.barrier(gDpu81.io.cookie);

            const bool intf1Active = (gDpu81.io.rdMdp(gDpu81.io.cookie, kIntf1Base + kIntfTimingEn) & 1u) != 0u;
            if (!intf1Active) {
                // Clamshell / internal panel standby: INTF_1 timing engine is off so CTL_0 has no live VSync.
                // DMA2/3 layer/fetch bits are already cleared; succeed immediately without blocking.
                gDpu81.lastPlan = trimmed;
                gDpu81.hasLayout = false;
                gDpu81.pendingFlushMask = prevPendingFlush & ~detachFlush;
                hwUnlock();
                return true;
            }

            bool latched = false;
            for (unsigned tries = 0; tries < 50u; ++tries) {
                const uint32_t pending = gDpu81.io.rdMdp(gDpu81.io.cookie, kCtl0Base + kCtlFlush);
                if ((pending & detachFlush) == 0u) {
                    latched = true;
                    break;
                }
#ifndef YUDI_DPU81_HOST_TEST
                IOSleep(1);
#endif
            }
            if (!latched) {
                // Fail-closed: restore consistent software state before releasing lock.
                gDpu81.lastPlan = prevPlan;
                gDpu81.hasLayout = prevHasLayout;
                gDpu81.pendingFlushMask = prevPendingFlush;
                __atomic_store_n(&gDpu81.externalPipesReserved, false, __ATOMIC_RELEASE);
                hwUnlock();
                return false;
            }
            gDpu81.lastPlan = trimmed;
            gDpu81.hasLayout = false;
            gDpu81.pendingFlushMask = prevPendingFlush & ~detachFlush;
        }
    }
    hwUnlock();
    return true;
}

const NativeDpuBackendOps *yudi_dpu81_backend_ops(void) {
    return &gYudiDpu81Ops;
}

} // extern "C"
