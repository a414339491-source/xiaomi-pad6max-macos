// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8475 (Xiaomi Pad 6 Max 14 / yudi) DPU 8.1 (0x80050000) 4-Layer + Video + Motion + UBWC 4.0 Backend.
//
// Registers with GopFramebuffer's NativeDpuBackend.h (ABI v2) to provide:
//   - Dual-LM split-pipe 2880x1800 @ 120 Hz across SM8475's 8 SSPP pipes (VIG0..3 + DMA0..3 ONLY)
//   - 4-layer hardware DPU composition + dedicated Slot 3 CursorPlane=3 + underlay z-order promotion
//   - QSEED4 v3.0 (+0x0a00) + SW_PIX_EXT (+0x0100..0x0128) split scaling across x=1440 seam
//   - NV12 / P010 linear & UBWC 4.0 video on VIG0..3 with full CSC_10 (+0x1a00..0x1a44) BT.601/709/2020
//   - 10-bit RGB (l10r / AR30 / AB30) and FP16 (RGhA, +0x0200)
//   - Single-flush cursor+desktop drag fast-path + x=1440 split-crop + stable video route reuse
//   - Dual-DSI (INTF_1 + INTF_2) frame-counter latch verification + unlatched overwrite refusal
//   - Lock-free RAII DpuMmioGuard paired with YudiPanelEsd DISP_CC clock-gating drain
//   - Bounded <= 50 ms stop() with deferred stop continuation kicked on wake
//   - Heap-allocated BackendState (IOMallocData) keeping Track B .data+.bss well under budget
//
// Strict SM8475 DPU 8.1 hardware boundaries (NEVER violated):
//   - MDSS/MDP aperture 0x0ae00000, size 0x00084000 (MDP span 0x83000)
//   - Pipes VIG0..3 (0x04000..0x0a000) & DMA0..3 (0x24000..0x2a000) only; NO DMA4/DMA5
//   - CTL_0 (0x15000) EXT0..3 only; NO CTL_LAYER_EXT4 (+0x00b8)
//   - SSPP sub-block <= 0x32c (plus VIG QSEED4 +0x0a00 & CSC_10 +0x1a00);
//     NO SSPP_CLK_CTRL (+0x0330), NO +0x007c, NO +0x012c; MULTIRECT_OPMODE = +0x0170

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#include "NativeDpuBackend.h"
#include "ShengDpu9Motion.h"
#include "YudiDpuPcc.h"

#ifndef YUDI_DPU81_HOST_TEST
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <kern/clock.h>
#include <kern/thread_call.h>
#include <mach/mach_time.h>
#include <mach/vm_param.h>
#include <pexpert/pexpert.h>
extern "C" volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
#else
static volatile uint32_t gHostPanelOff = 0u;
static bool gHostStandbyMmioReady = true;
#endif

extern "C" {
bool sheng_display_standby_mmio_ready(void) __attribute__((weak_import));
bool sheng_display_standby_clocks_gated(void) __attribute__((weak_import));
bool sheng_display_standby_mmio_enter(void) __attribute__((weak_import));
bool sheng_display_standby_clocks_enter(void) __attribute__((weak_import));
void sheng_display_standby_mmio_exit(void) __attribute__((weak_import));
}

namespace {

// SM8475 (yudi) panel and DPU 8.1 hardware constants (Linux mainline dpu_8_1_sm8450.h + ubwc_config.c).
constexpr uint32_t kYudiPanelWidth        = 2880u;
constexpr uint32_t kYudiPanelHeight       = 1800u;
constexpr uint32_t kYudiDefaultHz         = 120u;
constexpr uint32_t kMaxSsppLineWidth      = 4096u;

constexpr uint64_t kMdpMapPhysBase        = 0x0ae00000ULL; // 16 KiB aligned; MDSS at +0, MDP at +0x1000
constexpr uint64_t kMdpMapSize            = 0x00084000ULL; // 0xae00000..0xae84000 (MDP span 0x83000)
constexpr uint32_t kMdpOffsetInMap        = 0x00001000u;
constexpr uint32_t kMdpSpanLimit          = 0x00083000u;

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

constexpr bool isVigPipe(unsigned pipe) { return pipe < kVigCount; }

// SourceSplit priority: DMA0..3 -> 1..4, VIG0..3 -> 5..8.
constexpr unsigned pipePriority(unsigned pipe) {
    return pipe < kVigCount ? (5u + pipe) : (pipe < kPipeCount ? (1u + (pipe - kVigCount)) : 0u);
}

// CTL0 (MDP-relative, DPU 8.1: EXT0..EXT3 only, NEVER EXT4 +0x00b8)
constexpr uint32_t kCtl0Base              = 0x15000u;
constexpr uint32_t kCtlLayer0             = 0x0000u;
constexpr uint32_t kCtlFlush              = 0x0018u;
constexpr uint32_t kCtlLayerExt0          = 0x0040u;
constexpr uint32_t kCtlLayerExt1          = 0x0070u;
constexpr uint32_t kCtlLayerExt2          = 0x00a0u;
constexpr uint32_t kCtlFetchPipeActive    = 0x00fcu;
constexpr uint32_t kCtlMixerBorderOut     = 1u << 24;
constexpr uint32_t kCtlFlushLm01          = (1u << 6) | (1u << 7);
constexpr uint32_t kCtlFlushCtl           = 1u << 17;

// LM0 & LM1 (MDP-relative, sdm845_lm_sblk)
constexpr uint32_t kLmBases[2]            = {0x44000u, 0x45000u};
constexpr uint32_t kLmOpMode              = 0x0000u;
constexpr uint32_t kLmBorderColor0        = 0x0008u;
constexpr uint32_t kLmBorderColor1        = 0x0010u;
constexpr uint32_t kLmBlendBase           = 0x0020u;
constexpr uint32_t kLmBlendStride         = 0x0018u;
constexpr uint32_t kLmStageOffsets[4]     = {0x0068u, 0x0080u, 0x0098u, 0x00b0u};
constexpr uint32_t kLmBlendOp             = 0x0000u;
constexpr uint32_t kLmBlendConstAlpha     = 0x0004u;
constexpr uint32_t kLmBlendOpOpaque       = 0x00000400u;
constexpr uint32_t kLmBlendOpPremulti     = 0x00000600u;
constexpr uint32_t kLmConstAlphaFgFull    = 0x00ff0000u;

// INTF_1 (DSI0) & INTF_2 (DSI1) video-mode registers for dual-DSI frame-counter latch gate.
constexpr uint32_t kIntf1Base             = 0x35000u;
constexpr uint32_t kIntf2Base             = 0x36000u;
constexpr uint32_t kIntfTimingEn          = 0x0000u;
constexpr uint32_t kIntfFrameCount        = 0x00acu;

// SSPP register offsets (pipe-relative, strictly within sm8450_sspp[].len = 0x32c)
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
constexpr uint32_t kSsppMultirectOp       = 0x0170u; // SSPP_MULTIRECT_OPMODE (fixed from 0x0158u)
constexpr uint32_t kSsppFp16Rec0Offset    = 0x0200u;

// VIG QSEED4 (ver 0x3001 on DPU 8.1) sub-block offsets (pipe-relative)
constexpr uint32_t kSsppQseed4OpMode      = 0x0a04u;
constexpr uint32_t kQseed4PhaseStepX      = 0x0a10u;
constexpr uint32_t kQseed4PhaseStepY      = 0x0a14u;
constexpr uint32_t kQseed4PhaseStepUVX    = 0x0a18u;
constexpr uint32_t kQseed4PhaseStepUVY    = 0x0a1cu;
constexpr uint32_t kQseed4Preload         = 0x0a20u;
constexpr uint32_t kQseed4SrcSizeY        = 0x0a40u;
constexpr uint32_t kQseed4SrcSizeUV       = 0x0a44u;
constexpr uint32_t kQseed4OutSize         = 0x0a48u;
constexpr uint32_t kQseed4InitPhaseX      = 0x0a90u;
constexpr uint32_t kQseed4InitPhaseY      = 0x0a94u;
constexpr uint32_t kQseed4InitPhaseUVX    = 0x0a98u;
constexpr uint32_t kQseed4InitPhaseUVY    = 0x0a9cu;

// VIG CSC_10 sub-block offsets (pipe-relative)
constexpr uint32_t kSsppCsc10OpMode       = 0x1a00u;
constexpr uint32_t kSsppCsc10CoeffBase    = 0x1a04u;
constexpr uint32_t kSsppCsc10PreClamp     = 0x1a18u;
constexpr uint32_t kSsppCsc10PostClamp    = 0x1a24u;
constexpr uint32_t kSsppCsc10PreBias      = 0x1a30u;
constexpr uint32_t kSsppCsc10PostBias     = 0x1a3cu;

// Additional FourCCs supported by macOS WindowServer
constexpr uint32_t kFmtBgraAlias          = 0x26424741u; // '&BGA'
constexpr uint32_t kFmtAr30               = 0x41523330u; // 'AR30'
constexpr uint32_t kFmtAb30               = 0x41423330u; // 'AB30'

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

constexpr uint32_t kDefaultLinearBgraFmt  = 0x000237ffu;
constexpr uint32_t kDefaultLinearBgraPat  = 0x03020001u;
constexpr uint32_t kSsppVideoUnpackPat    = 0x00000201u;

constexpr uint64_t kStopBudgetNs          = 50ull * 1000000ull;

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

// Mainline dpu_hw_ctl.c ctl_blend_config[] for REC0 on VIG0..3 & DMA0..3 (EXT0..EXT3 only).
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

inline void packBorderColor(uint32_t argb, uint32_t &c0, uint32_t &c1) {
    if ((argb & 0x00ffffffu) == 0u) { c0 = 0u; c1 = 0u; return; }
    auto e12 = [](uint32_t c) -> uint32_t { return ((c & 0xffu) << 4) | ((c & 0xffu) >> 4); };
    const uint32_t a = e12(argb >> 24), r = e12(argb >> 16), g = e12(argb >> 8), b = e12(argb);
    c0 = g | (b << 16);
    c1 = r | (a << 16);
}

struct RgbFormatInfo {
    uint32_t srcFormat;
    uint32_t unpackPattern;
    uint32_t bpp;
    bool is10Bit;
    bool isFp16;
};

inline bool decodeRgbFormat(uint32_t fourcc, uint32_t defaultBgraFmt, uint32_t defaultBgraPat,
                            RgbFormatInfo &out) {
    switch (fourcc) {
    case native_dpu::kFmtBgra8:
    case kFmtBgraAlias:
        out = {defaultBgraFmt, defaultBgraPat, 4u, false, false};
        return true;
    case native_dpu::kFmtL10r:
    case kFmtAr30:
        // Linux mdp_format.c ARGB2101010: UNPACK_TIGHT|IS_DX|UNPACK_COUNT=3|BPP-1=3|ALPHA_EN|BPC8A=3 -> 0x000277ff
        out = {0x000277ffu, 0x03020001u, 4u, true, false};
        return true;
    case kFmtAb30:
        out = {0x000277ffu, 0x03010002u, 4u, true, false};
        return true;
    case native_dpu::kFmtRgba16f:
        // Fail-closed: SM8475 DPU 8.1 FP16 sub-block bits are unverified; fall back to NativeLegacyDisplay convertHalfRows.
        return false;
    default:
        return false;
    }
}

inline uint32_t encodeVideoSrcFormat(const native_dpu::VideoInfo &v) {
    // Linux mainline dpu_hw_sspp.c + mdp_format.c (linear 2-plane YUV only):
    //   NV12 linear (PSEUDO_YUV_FMT):        CHROMA_420(3<<23) | PSEUDO_PLANAR(2<<19) | UNPACK_TIGHT(1<<17) | IS_YUV(1<<15) | UC-1(1<<12) | BPP-1(1<<9) | 0x3f = 0x0192923f
    //   P010 linear (PSEUDO_YUV_FMT_LOOSE):  CHROMA_420(3<<23) | PSEUDO_PLANAR(2<<19) | ALIGN_MSB(1<<18)    | IS_YUV(1<<15) | IS_DX(1<<14) | UC-1(1<<12) | BPP-1(1<<9) | 0x3f = 0x0194d23f
    uint32_t fmt = (3u << 23) | (2u << 19) | (1u << 15) | (1u << 12) | (1u << 9) | 0x3fu;
    if (v.tenBit) {
        fmt |= (1u << 14) | (1u << 18); // IS_DX | UNPACK_ALIGN_MSB
    } else {
        fmt |= (1u << 17); // NV12 uses UNPACK_TIGHT
    }
    return fmt;
}

struct Csc10Regs {
    uint32_t opMode;
    uint32_t coeff[5];
    uint32_t preClamp[3];
    uint32_t postClamp[3];
    uint32_t preBias[3];
    uint32_t postBias[3];
};

// Standard Qualcomm DPU 10-bit YUV->RGB CSC matrices (Linux mainline dpu_hw_util.c).
inline Csc10Regs encodeCsc10Regs(const native_dpu::VideoInfo &v) {
    Csc10Regs r{};
    r.opMode = 3u; // CSC_EN | CSC_SRC_YUV2RGB
    auto pack = [](uint16_t lo, uint16_t hi) -> uint32_t {
        return uint32_t(lo) | (uint32_t(hi) << 16);
    };
    // Linux dpu_hw_util.c:400: 13-bit signed S4.9 CSC_10 matrix coefficients MUST be masked with 0x1fff.
    auto packCoeff = [](uint16_t lo, uint16_t hi) -> uint32_t {
        return (uint32_t(lo) & 0x1fffu) | ((uint32_t(hi) & 0x1fffu) << 16);
    };
    const uint16_t yBias = v.fullRange ? 0u : 0xffc0u; // -64 in 10-bit
    const uint16_t cBias = 0xfe00u;                    // -512 in 10-bit
    r.preBias[0] = yBias;
    r.preBias[1] = cBias;
    r.preBias[2] = cBias;
    r.postBias[0] = r.postBias[1] = r.postBias[2] = 0u;
    if (v.fullRange) {
        r.preClamp[0] = pack(0x03ffu, 0x0000u);
        r.preClamp[1] = pack(0x03ffu, 0x0000u);
        r.preClamp[2] = pack(0x03ffu, 0x0000u);
    } else {
        r.preClamp[0] = pack(0x03acu, 0x0040u); // 64..940
        r.preClamp[1] = pack(0x03c0u, 0x0040u); // 64..960
        r.preClamp[2] = pack(0x03c0u, 0x0040u);
    }
    r.postClamp[0] = r.postClamp[1] = r.postClamp[2] = pack(0x03ffu, 0x0000u);

    // 3x3 row-major matrix in S4.9 fixed point (13-bit masked pairs, bits [15:13] & [31:29] == 0)
    if (v.matrix == 2020u) {
        if (v.fullRange) {
            r.coeff[0] = packCoeff(0x0200u, 0x0000u);
            r.coeff[1] = packCoeff(0x02f3u, 0x0200u);
            r.coeff[2] = packCoeff(0xffaau, 0xfedbu);
            r.coeff[3] = packCoeff(0x0200u, 0x03c3u);
            r.coeff[4] = packCoeff(0x0000u, 0x0000u);
        } else {
            r.coeff[0] = packCoeff(0x0254u, 0x0000u);
            r.coeff[1] = packCoeff(0x035bu, 0x0254u);
            r.coeff[2] = packCoeff(0xffa0u, 0xfeb3u);
            r.coeff[3] = packCoeff(0x0254u, 0x0449u);
            r.coeff[4] = packCoeff(0x0000u, 0x0000u);
        }
    } else if (v.matrix == 601u) {
        if (v.fullRange) {
            r.coeff[0] = packCoeff(0x0200u, 0x0000u);
            r.coeff[1] = packCoeff(0x02ceu, 0x0200u);
            r.coeff[2] = packCoeff(0xff50u, 0xfe92u);
            r.coeff[3] = packCoeff(0x0200u, 0x038bu);
            r.coeff[4] = packCoeff(0x0000u, 0x0000u);
        } else {
            r.coeff[0] = packCoeff(0x0254u, 0x0000u);
            r.coeff[1] = packCoeff(0x0331u, 0x0254u);
            r.coeff[2] = packCoeff(0xff37u, 0xfe60u);
            r.coeff[3] = packCoeff(0x0254u, 0x0409u);
            r.coeff[4] = packCoeff(0x0000u, 0x0000u);
        }
    } else { // BT.709
        if (v.fullRange) {
            r.coeff[0] = packCoeff(0x0200u, 0x0000u);
            r.coeff[1] = packCoeff(0x0326u, 0x0200u);
            r.coeff[2] = packCoeff(0xffa1u, 0xff11u);
            r.coeff[3] = packCoeff(0x0200u, 0x03b6u);
            r.coeff[4] = packCoeff(0x0000u, 0x0000u);
        } else {
            r.coeff[0] = packCoeff(0x0254u, 0x0000u);
            r.coeff[1] = packCoeff(0x0396u, 0x0254u);
            r.coeff[2] = packCoeff(0xff93u, 0xfeeeu);
            r.coeff[3] = packCoeff(0x0254u, 0x043au);
            r.coeff[4] = packCoeff(0x0000u, 0x0000u);
        }
    }
    return r;
}

inline int32_t qseedLeftExt(int64_t initPhase, int32_t tap) {
    const int64_t clean = initPhase & ~0x7fffLL;
    const int64_t need = clean - (int64_t(tap) << 21);
    if (need < 0) return static_cast<int32_t>((-need + 0x1fffffLL) >> 21);
    return -static_cast<int32_t>(need >> 21);
}

inline int32_t qseedRightExt(int64_t initPhase, uint32_t outLen, uint32_t step,
                             uint32_t srcLen, int32_t tap) {
    const int64_t endDiff = initPhase + int64_t(outLen - 1u) * int64_t(step) -
                            (int64_t(srcLen - 1u) << 21);
    const int64_t clean = (endDiff & ~0x7fffLL) + (int64_t(tap) << 21) +
                          ((endDiff & 0x1f8000LL) == 0 ? (1LL << 21) : 0LL);
    if (clean > 0) return static_cast<int32_t>((clean + 0x1fffffLL) >> 21);
    return -static_cast<int32_t>((-clean) >> 21);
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
    uint8_t activeMask = 0u;
    uint32_t pipeMask = 0u;
    bool opaqueRgbBase = false;
    bool baseOpaque = false;
    bool underlay = false;
};

struct QseedHorizontal {
    uint32_t step;
    uint32_t srcX;
    uint32_t srcW;
    uint32_t reqW;
    uint32_t peLr;
    int64_t pipeInit;
    int32_t availLeft;
    int32_t availRight;
    int32_t preload;
};

inline QseedHorizontal qseedHorizontal(const PipeAssign &a, const native_dpu::LayerDesc &L) {
    const bool yuv = L.video.enabled();
    const uint32_t outW = uint32_t(a.ox1 - a.ox0);
    const uint32_t stepX = static_cast<uint32_t>((uint64_t(L.geom.sw) << 21) / L.geom.dw);
    const int64_t gInitX = ((int64_t(stepX) - (1LL << 21)) >> 1) + 0x4000LL;

    const uint32_t m0 = uint32_t(a.ox0) - L.geom.dx;
    const uint32_t m1 = uint32_t(a.ox1) - L.geom.dx;
    const int64_t p0 = gInitX + int64_t(m0) * int64_t(stepX);
    int64_t relX0s = p0 >> 21;
    if (relX0s < 0) relX0s = 0;
    if (relX0s >= int64_t(L.geom.sw)) relX0s = int64_t(L.geom.sw) - 1;
    if (yuv) relX0s &= ~1LL;
    const uint32_t relX0 = static_cast<uint32_t>(relX0s);

    const int64_t pEnd = gInitX + int64_t(m1 - 1u) * int64_t(stepX);
    int64_t relX1s = (pEnd >> 21) + 1;
    if (relX1s <= relX0s) relX1s = relX0s + 1;
    if (yuv) relX1s = (relX1s + 1) & ~1LL;
    if (relX1s > int64_t(L.geom.sw)) relX1s = int64_t(L.geom.sw);
    const uint32_t relX1 = static_cast<uint32_t>(relX1s);

    const uint32_t srcX = L.geom.sx + relX0;
    const uint32_t srcW = relX1 - relX0;
    const int64_t pipeInitX = p0 - (int64_t(relX0) << 21);

    const int32_t leftExt = qseedLeftExt(pipeInitX, 5);
    const int32_t rightExt = qseedRightExt(pipeInitX, outW, stepX, srcW, 5);
    const int32_t availLeft = static_cast<int32_t>(relX0);
    const int32_t availRight = static_cast<int32_t>(L.geom.sw - relX1);
    int32_t leftFtch = (leftExt > 0) ? (leftExt < availLeft ? leftExt : availLeft) : leftExt;
    int32_t rightFtch = (rightExt > 0) ? (rightExt < availRight ? rightExt : availRight) : rightExt;
    if (leftFtch < -int32_t(srcW - 1u)) leftFtch = -int32_t(srcW - 1u);
    if (rightFtch < -int32_t(srcW - 1u)) rightFtch = -int32_t(srcW - 1u);
    if (int32_t(srcW) + leftFtch + rightFtch < 1) { leftFtch = 0; rightFtch = 0; }
    const uint32_t reqW = static_cast<uint32_t>(int32_t(srcW) + leftFtch + rightFtch);
    const uint32_t peLr = ((static_cast<uint32_t>(rightFtch) & 0xffu) << 24) |
                          ((static_cast<uint32_t>(leftFtch) & 0xffu) << 8);
    return {stepX, srcX, srcW, reqW, peLr, pipeInitX, availLeft, availRight, leftFtch - leftExt + 12};
}

struct MmioOps {
    void *cookie;
    uint32_t (*rdMdss)(void *cookie, uint32_t off);
    void     (*wrMdss)(void *cookie, uint32_t off, uint32_t val);
    uint32_t (*rdMdp)(void *cookie, uint32_t off);
    void     (*wrMdp)(void *cookie, uint32_t off, uint32_t val);
    uint64_t (*nowAbs)(void *cookie);
    void     (*barrier)(void *cookie);
    uint64_t (*nsToAbs)(void *cookie, uint64_t ns) = nullptr;
    void     (*sleepMs)(void *cookie, uint32_t ms) = nullptr;
    void     (*scheduleDeferredStop)(void *cookie, uint64_t epoch, uint32_t delayMs) = nullptr;
    void     (*cancelDeferredStop)(void *cookie) = nullptr;
};

#ifndef YUDI_DPU81_HOST_TEST
struct KernelMmio {
    IOMemoryMap *map = nullptr;
    volatile uint8_t *base = nullptr;

    bool mapAll() {
        unmapAll();
        const uint64_t pageMask = uint64_t(PAGE_SIZE) - 1u;
        const uint64_t alignedPhys = kMdpMapPhysBase & ~pageMask;
        const uint64_t offset = kMdpMapPhysBase - alignedPhys;
        const uint64_t span = (kMdpMapSize + offset + pageMask) & ~pageMask;
        IODeviceMemory *mem = IODeviceMemory::withRange(alignedPhys, span);
        if (!mem) return false;
        map = mem->map(kIOMapAnywhere | kIOMapInhibitCache);
        mem->release();
        const uint64_t va = map ? map->getVirtualAddress() : 0u;
        base = va ? reinterpret_cast<volatile uint8_t *>(va + offset) : nullptr;
        if (!base && map) {
            map->release();
            map = nullptr;
        }
        return base != nullptr;
    }

    void unmapAll() {
        if (map) {
            map->release();
            map = nullptr;
        }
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
        return (base && off + 4u <= kMdpSpanLimit)
            ? *reinterpret_cast<const volatile uint32_t *>(base + kMdpOffsetInMap + off) : 0u;
    }
    void wrMdp(uint32_t off, uint32_t val) const {
        if (base && off + 4u <= kMdpSpanLimit)
            *reinterpret_cast<volatile uint32_t *>(base + kMdpOffsetInMap + off) = val;
    }
};

uint32_t kRdMdss(void *c, uint32_t off) { return static_cast<KernelMmio *>(c)->rdMdss(off); }
void     kWrMdss(void *c, uint32_t off, uint32_t v) { static_cast<KernelMmio *>(c)->wrMdss(off, v); }
uint32_t kRdMdp(void *c, uint32_t off) { return static_cast<KernelMmio *>(c)->rdMdp(off); }
void     kWrMdp(void *c, uint32_t off, uint32_t v) { static_cast<KernelMmio *>(c)->wrMdp(off, v); }
uint64_t kNowAbs(void *) { return mach_absolute_time(); }
void     kBarrier(void *) {
#if defined(__aarch64__)
    __asm__ volatile("dsb sy" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
#endif
}
uint64_t kNsToAbs(void *, uint64_t ns) {
    uint64_t abs = 0;
    nanoseconds_to_absolutetime(ns, &abs);
    return abs;
}
void kSleepMs(void *, uint32_t ms) { IOSleep(ms); }
#endif

// Lock-free DISP_CC physical MMIO guard paired with YudiPanelEsd gateDispCcClocks().
// Never hold across sleep/delay loops or notifyGpuScanoutReleased().
struct DpuMmioGuard {
    bool active = false;
    bool paired = false;

    DpuMmioGuard() {
        if (&sheng_display_standby_mmio_enter != nullptr &&
            &sheng_display_standby_mmio_exit != nullptr) {
            active = sheng_display_standby_mmio_enter();
            paired = active;
        } else if (&sheng_display_standby_clocks_gated != nullptr) {
            active = !sheng_display_standby_clocks_gated();
            paired = false;
        } else {
            active = true;
            paired = false;
        }
    }

    ~DpuMmioGuard() { release(); }

    bool entered() const { return active; }

    void release() {
        if (paired) {
            paired = false;
            if (&sheng_display_standby_mmio_exit != nullptr) {
                sheng_display_standby_mmio_exit();
            }
        }
        active = false;
    }

    DpuMmioGuard(const DpuMmioGuard &) = delete;
    DpuMmioGuard &operator=(const DpuMmioGuard &) = delete;
};

// Clocks-only RAII MMIO guard for clamshell external DP pipe handover (CTL_0 DMA2/3 detach):
// permits MMIO whenever DISP_CC clocks are live even if internal panel mmioReady == 0.
struct DpuClocksMmioGuard {
    bool active = false;
    bool paired = false;

    DpuClocksMmioGuard() {
        if (&sheng_display_standby_clocks_enter != nullptr &&
            &sheng_display_standby_mmio_exit != nullptr) {
            active = sheng_display_standby_clocks_enter();
            paired = active;
        } else if (&sheng_display_standby_clocks_gated != nullptr) {
            active = !sheng_display_standby_clocks_gated();
            paired = false;
        } else {
            active = true;
            paired = false;
        }
    }

    ~DpuClocksMmioGuard() { release(); }

    bool entered() const { return active; }

    void release() {
        if (paired) {
            paired = false;
            if (&sheng_display_standby_mmio_exit != nullptr) {
                sheng_display_standby_mmio_exit();
            }
        }
        active = false;
    }

    DpuClocksMmioGuard(const DpuClocksMmioGuard &) = delete;
    DpuClocksMmioGuard &operator=(const DpuClocksMmioGuard &) = delete;
};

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

    bool dropsReservation(const uint64_t *next, uint32_t n) const {
        const uint32_t count = __atomic_load_n(&prepCount, __ATOMIC_RELAXED);
        for (uint32_t i = 0; i < count && i < kCap; ++i) {
            const uint64_t pa = __atomic_load_n(&prep[i], __ATOMIC_RELAXED);
            if (!pa) continue;
            uint32_t j = 0u;
            while (j < n && next[j] != pa) ++j;
            if (j == n) return true;
        }
        return false;
    }

    bool isEmpty() const {
        return (__atomic_load_n(&prepCount, __ATOMIC_ACQUIRE) |
                __atomic_load_n(&armedCount, __ATOMIC_ACQUIRE) |
                __atomic_load_n(&shownCount, __ATOMIC_ACQUIRE)) == 0u;
    }

    bool setPreparing(const native_dpu::SurfaceKey *keys, uint32_t count) {
        uint64_t tmp[kCap] = {};
        const uint32_t n = (keys && count) ? packPAs(keys, count, tmp) : 0u;
        const bool dropped = dropsReservation(tmp, n);
        const uint32_t s = writeBegin();
        storeSet(prep, prepCount, tmp, n);
        writeEnd(s);
        return dropped;
    }

    bool arm(const native_dpu::SurfaceKey *keys, uint32_t count) {
        uint64_t tmp[kCap] = {};
        const uint32_t n = (keys && count) ? packPAs(keys, count, tmp) : 0u;
        const bool dropped = dropsReservation(tmp, n);
        const uint32_t s = writeBegin();
        armedKeyCount = count < native_dpu::kMaxLayers ? count : native_dpu::kMaxLayers;
        for (uint32_t i = 0; i < armedKeyCount; ++i) armedKeys[i] = keys[i];
        storeSet(armed, armedCount, tmp, n);
        storeSet(prep, prepCount, tmp, 0u);
        writeEnd(s);
        return dropped;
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

struct VideoLatchState {
    uint64_t start = 0u;
    bool active = false;
    bool pending = false;
};

// Heap-allocated backend state (keeps Track B static .data+.bss tiny).
struct BackendState {
    MmioOps io{};
#ifndef YUDI_DPU81_HOST_TEST
    KernelMmio kmmio{};
    thread_call_t deferredStopCall = nullptr;
#endif
    uint32_t width = kYudiPanelWidth;
    uint32_t height = kYudiPanelHeight;
    uint32_t refreshHz = kYudiDefaultHz;

    bool started = false;
    bool blanked = false;
    bool hasLayout = false;
    bool ubwcReady = false;
    bool externalPipesReserved = false;
    bool bootCaptured = false;
    bool bootSrcSplit = false;
    bool srcSplit = false;
    bool stopPendingClear = false;
    bool stopNeedsBlank = false;
    bool blankPendingClear = false;
    uint32_t usedPipeMask = 0u;
    uint32_t ubwcPipeMask = 0u;
    uint32_t cscPipeMask = 0u;
    uint32_t cpPipeMask = 0u;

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
    uint32_t appliedBg = 0xff000000u;
    bool hasAppliedBg = false;

    native_dpu::FetchLayout lastLayout{};
    native_dpu::SurfaceKey lastSurface[native_dpu::kMaxLayers]{};
    bool lastMrEligible[native_dpu::kMaxLayers]{};
    FramePlan lastPlan{};

    uint32_t pendingFlushMask = 0u;
    uint64_t lifecycleEpoch = 0u;
    VideoLatchState video{};
    ScanoutBusyTracker busy{};

    // UBWC surface/companion registry & DPUQ scanout slot table.
    UbwcRegistryEntry ubwcEntries[kUbwcMaxEntries]{};
    uint64_t scanoutSlotPa[kScanoutMaxSlots]{};
    uint32_t ubwcEntryCount = 0u;

    // Telemetry counters.
    uint32_t presents = 0u;
    uint32_t fastFlips = 0u;
    uint32_t fullPrograms = 0u;
    uint32_t latches = 0u;
    uint32_t ubwcFlips = 0u;
    uint32_t multiLayerFlips = 0u;
    uint32_t ubwcErrorEvents = 0u;
    uint32_t ubwcLastErrMask = 0u;
    uint32_t cursorFast = 0u;
    uint32_t sharedCursorDesktop = 0u;
    uint32_t videoFrames = 0u;
    uint32_t videoMotionReuse = 0u;
    uint32_t wakeFrames = 0u;
    uint32_t mmioGuardDrops = 0u;
    uint32_t underlayFrames = 0u;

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
static_assert(__is_trivially_destructible(BackendState), "BackendState must be trivially destructible");

BackendState *gState = nullptr;
volatile uint64_t gDeferredStopEpochAtom = 0u;
volatile uint32_t gDeferredStopKickSeq = 0u;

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

void initBackendStateDefaults(BackendState &st) {
    st.width = kYudiPanelWidth;
    st.height = kYudiPanelHeight;
    st.refreshHz = kYudiDefaultHz;
    st.hbb = kUbwcDefaultHbb;
    st.bootBgraFmt = kDefaultLinearBgraFmt;
    st.bootBgraPat = kDefaultLinearBgraPat;
    st.bootFetchCfg = kDpuFetchCfgReset;
    st.appliedBg = 0xff000000u;
    st.externalPipesReserved = false;
    st.pccMode = 1u;
    st.pccEncode = true;
    st.pccNegative = true;
    st.nightShift = yudi_pcc::NightShift{};
    st.pccState = yudi_pcc::State{};
    st.basePcc = yudi_pcc::PanelPcc{};
    st.lastPcc = yudi_pcc::PanelPcc{};
}

BackendState *ensureState() {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (st) return st;
#ifndef YUDI_DPU81_HOST_TEST
    void *raw = IOMallocData(sizeof(BackendState));
    if (!raw) return nullptr;
    memset(raw, 0, sizeof(BackendState));
    auto *fresh = static_cast<BackendState *>(raw);
#else
    auto *fresh = new BackendState{};
    if (!fresh) return nullptr;
#endif
    initBackendStateDefaults(*fresh);
    BackendState *expected = nullptr;
    if (!__atomic_compare_exchange_n(&gState, &expected, fresh, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
#ifndef YUDI_DPU81_HOST_TEST
        IOFreeData(fresh, sizeof(BackendState));
#else
        delete fresh;
#endif
        return expected;
    }
    return fresh;
}

#ifdef YUDI_DPU81_HOST_TEST
void (*gHostScanoutReleasedHook)(void) = nullptr;
#endif

inline void notifyGpuScanoutReleased() {
#ifndef YUDI_DPU81_HOST_TEST
    if (&native_dpu_scanout_released) native_dpu_scanout_released();
#else
    if (gHostScanoutReleasedHook) gHostScanoutReleasedHook();
#endif
}

inline uint32_t pairX0(const BackendState &st, unsigned slice) {
    return st.srcSplit ? 0u : (slice * (st.width / 2u));
}

bool ubwcStoreEntry(uint64_t physical, void *compDesc, uint32_t totalBytes,
                    uint32_t pixelOffset, uint32_t pixelPitch, uint32_t flagPitch) {
    auto *st = ensureState();
    if (!st || !physical || (physical & 4095u) ||
        !ubwcCovers(totalBytes, pixelOffset, pixelPitch, flagPitch, pixelPitch / 4u, 1u)) {
        return false;
    }
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return false;
    if (compDesc) static_cast<IOMemoryDescriptor *>(compDesc)->retain();
#endif
    bool ok = false;
    bool addedComp = false;
    ubwcLock();
    int emptyIdx = -1;
    bool matched = false;
    for (unsigned i = 0; i < kUbwcMaxEntries; ++i) {
        auto &e = st->ubwcEntries[i];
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
        auto &e = st->ubwcEntries[emptyIdx];
        e = {physical, compDesc, totalBytes, pixelOffset, pixelPitch, flagPitch, 1u};
        ++st->ubwcEntryCount;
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

void applySm8475AllPipesQos(BackendState &st) {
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

uint64_t readFramePairLocked(const BackendState &st) {
    if (!st.io.rdMdp) return 0u;
    auto readOne = [&](uint32_t base) -> uint32_t {
        if ((st.io.rdMdp(st.io.cookie, base + kIntfTimingEn) & 1u) == 0u) return 0u;
        return st.io.rdMdp(st.io.cookie, base + kIntfFrameCount);
    };
    const uint32_t left = readOne(kIntf1Base);
    if (!left) return 0u;
    const uint32_t right = readOne(kIntf2Base);
    return right ? ((uint64_t(right) << 32) | left) : 0u;
}

void armVideoLocked(BackendState &st, bool nextVideo) {
    auto &v = st.video;
    if (!nextVideo && !v.active && !v.pending) return;
    v.start = readFramePairLocked(st);
    v.pending = true;
    v.active = nextVideo;
}

bool videoLatchedLocked(BackendState &st) {
    auto &v = st.video;
    if (!v.pending) return true;
    const uint64_t now = readFramePairLocked(st);
    const int32_t dl = int32_t(uint32_t(now) - uint32_t(v.start));
    const int32_t dr = int32_t(uint32_t(now >> 32) - uint32_t(v.start >> 32));
    if (!now || !v.start || dl < 0 || dr < 0) {
        v.start = now;
        return false;
    }
    if (dl <= 0 || dr <= 0) return false;
    v.pending = false;
    return true;
}

bool flushLatchedLocked(BackendState &st) {
    if (st.pendingFlushMask) {
        if (!st.io.rdMdp) return false;
        const uint32_t pending = st.io.rdMdp(st.io.cookie, kCtl0Base + kCtlFlush);
        if ((pending & st.pendingFlushMask) != 0u) return false;
    }
    return videoLatchedLocked(st);
}

void completeLatchedCommitLocked(BackendState &st, bool &wake) {
    const bool hadPending = (st.pendingFlushMask != 0u) || st.stopPendingClear || st.blankPendingClear;
    st.pendingFlushMask = 0u;
    const bool wasBlankOrStop = st.stopPendingClear || st.blankPendingClear;
    st.blankPendingClear = false;
    if (st.stopPendingClear) {
        st.stopPendingClear = false;
        __atomic_store_n(&gDeferredStopEpochAtom, 0u, __ATOMIC_RELEASE);
    }
    if (hadPending) {
        ++st.latches;
        if (wasBlankOrStop) {
            if (st.busy.clearAll()) wake = true;
        } else {
            if (st.busy.promoteArmedToShown()) wake = true;
        }
    }
}

bool isDedicatedCursorLayer(unsigned layerIdx, const native_dpu::LayerDesc &L) {
    return layerIdx == 3u && L.active && !L.video.enabled() && !L.ubwc.active && !L.geom.scaled() &&
           L.geom.dw > 0u && L.geom.dh > 0u && L.geom.dw <= 256u && L.geom.dh <= 256u &&
           (L.format == native_dpu::kFmtBgra8 || L.format == kFmtBgraAlias);
}

bool validateLayer(const BackendState &st, const native_dpu::LayerDesc &L) {
    if (!L.iova) return false;
    const auto &g = L.geom;
    if (!g.sw || !g.sh || !g.dw || !g.dh) return false;
    if (g.sx > 16384u || g.sw > 16384u - g.sx || g.sy > 16384u || g.sh > 16384u - g.sy) return false;
    if (g.dx >= st.width || g.dw > st.width - g.dx || g.dy >= st.height || g.dh > st.height - g.dy) return false;
    // Scale ratio bounds: [1/4x .. 16x] on both axes
    if (uint64_t(g.dw) * 4ull < uint64_t(g.sw) || uint64_t(g.dw) > uint64_t(g.sw) * 16ull) return false;
    if (uint64_t(g.dh) * 4ull < uint64_t(g.sh) || uint64_t(g.dh) > uint64_t(g.sh) * 16ull) return false;

    const uint64_t right = uint64_t(g.sx) + g.sw;
    const uint64_t bottom = uint64_t(g.sy) + g.sh;

    if (L.video.enabled()) {
        // S5-02: NativeDpuBackend.h ABI v2 UbwcInfo carries 2-plane RGB UBWC metadata only;
        // fail-closed on UBWC YUV (linear 2-plane NV12/P010 only, matching ShengDpu9Backend.cpp:1187).
        if (L.ubwc.active || !native_dpu::isVideoFormat(L.format)) return false;
        const auto &v = L.video;
        const bool ten = (L.format == native_dpu::kFmtP010Video || L.format == native_dpu::kFmtP010Full);
        if (v.tenBit != ten) return false;
        if (v.matrix != 601u && v.matrix != 709u && v.matrix != 2020u) return false;
        if (((g.sx | g.sy | g.sw | g.sh) & 1u) != 0u) return false;
        if (!v.yPitch || !v.uvPitch || v.yPitch > 0xffffu || v.uvPitch > 0xffffu) return false;
        if (((v.yBase | v.uvBase) & 63u) != 0u || ((v.yPitch | v.uvPitch) & 15u) != 0u) return false;
        if (!v.bytes || uint64_t(L.iova) + v.bytes > 0xffffffffULL) return false;
        const uint64_t row = right * (ten ? 2u : 1u);
        if (row > v.yPitch || row > v.uvPitch) return false;
        if (uint64_t(v.yBase) + bottom * v.yPitch > v.uvBase) return false;
        if (uint64_t(v.uvBase) + (bottom / 2u) * v.uvPitch > v.bytes) return false;
        return true;
    }

    RgbFormatInfo pf{};
    if (!decodeRgbFormat(L.format, st.bootBgraFmt, st.bootBgraPat, pf)) return false;
    if (L.ubwc.active) {
        if (!st.ubwcReady || pf.isFp16 || pf.is10Bit) return false;
        if (uint64_t(L.iova) + L.ubwc.totalBytes > 0xffffffffULL) return false;
        if (!ubwcCovers(L.ubwc.totalBytes, L.ubwc.pixelOffset, L.ubwc.pixelPitch,
                        L.ubwc.flagPitch, right, bottom)) return false;
    } else {
        if (!L.stride || L.stride > 0xffffu || (L.stride & 3u) != 0u) return false;
        if (right * pf.bpp > L.stride) return false;
        const uint64_t fetchBytes = bottom * uint64_t(L.stride);
        if (!fetchBytes || uint64_t(L.iova) + fetchBytes > 0xffffffffULL) return false;
    }
    return true;
}

bool pickFreePipe(uint32_t &usedMask, bool needVig, bool preferDma, unsigned &outPipe) {
    if (needVig) {
        for (unsigned p = 0; p < kVigCount; ++p) {
            if ((usedMask & (1u << p)) == 0u) { usedMask |= (1u << p); outPipe = p; return true; }
        }
        return false;
    }
    if (preferDma) {
        for (unsigned p = kVigCount; p < kPipeCount; ++p) {
            if ((usedMask & (1u << p)) == 0u) { usedMask |= (1u << p); outPipe = p; return true; }
        }
        for (unsigned p = 0; p < kVigCount; ++p) {
            if ((usedMask & (1u << p)) == 0u) { usedMask |= (1u << p); outPipe = p; return true; }
        }
        return false;
    }
    for (unsigned p = 0; p < kPipeCount; ++p) {
        if ((usedMask & (1u << p)) == 0u) { usedMask |= (1u << p); outPipe = p; return true; }
    }
    return false;
}

// Allocate a pair (pL, pR) with strict ascending priority pipePriority(pL) < pipePriority(pR).
bool pickFreePair(uint32_t &usedMask, bool needVig, bool preferDma, unsigned &outL, unsigned &outR) {
    auto findPairInRange = [&](unsigned lo, unsigned hi) -> bool {
        for (unsigned a = lo; a < hi; ++a) {
            if (usedMask & (1u << a)) continue;
            for (unsigned b = a + 1u; b < hi; ++b) {
                if (usedMask & (1u << b)) continue;
                if (pipePriority(a) < pipePriority(b)) {
                    usedMask |= (1u << a) | (1u << b);
                    outL = a; outR = b;
                    return true;
                }
            }
        }
        return false;
    };
    if (needVig) {
        return findPairInRange(0u, kVigCount);
    }
    if (preferDma) {
        if (findPairInRange(kVigCount, kPipeCount)) return true;
        if (findPairInRange(0u, kVigCount)) return true;
    } else {
        if (findPairInRange(0u, kVigCount)) return true;
        if (findPairInRange(kVigCount, kPipeCount)) return true;
    }
    // Cross-class fallback: DMA (prio 1..4) on left, VIG (prio 5..8) on right -> prio(L) < prio(R).
    for (unsigned d = kVigCount; d < kPipeCount; ++d) {
        if (usedMask & (1u << d)) continue;
        for (unsigned v = 0u; v < kVigCount; ++v) {
            if (usedMask & (1u << v)) continue;
            usedMask |= (1u << d) | (1u << v);
            outL = d; outR = v;
            return true;
        }
    }
    return false;
}

bool planLayers(const BackendState &st, const native_dpu::LayerDesc *layers, uint32_t count,
                FramePlan &plan) {
    plan = {};
    if (count > native_dpu::kMaxLayers || (st.width & 1u) != 0u) return false;
    // S5-03: 0-layer solid-background wake swaps (count == 0 or all layers inactive) are valid empty plans.
    if (count == 0u) return true;
    if (!layers) return false;
    const uint32_t sliceW = st.width / 2u;

    uint8_t activeMask = 0u;
    for (uint32_t l = 0; l < count; ++l) {
        if (!layers[l].active) continue;
        if (!validateLayer(st, layers[l])) return false;
        activeMask |= uint8_t(1u << l);
    }
    if (!activeMask) return true;
    const bool extReserved = __atomic_load_n(&st.externalPipesReserved, __ATOMIC_ACQUIRE);

    // Underlay z-order promotion: !active[0] && active[1] && active[2] && video[2] && !video[1]
    // places video layer 2 at stage 5 below desktop layer 1 at stage 6.
    const bool underlay = ((activeMask & 1u) == 0u) &&
                          ((activeMask & 2u) != 0u) &&
                          ((activeMask & 4u) != 0u) &&
                          layers[2].video.enabled() &&
                          !layers[1].video.enabled();
    plan.underlay = underlay;

    uint8_t zOrder[native_dpu::kMaxLayers]{};
    uint8_t zCount = 0u;
    if (underlay) {
        zOrder[zCount++] = 2u;
        zOrder[zCount++] = 1u;
        if (activeMask & 8u) zOrder[zCount++] = 3u;
    } else {
        for (uint8_t l = 0; l < count; ++l) {
            if (activeMask & (1u << l)) zOrder[zCount++] = l;
        }
    }
    if (extReserved && zCount > 3u) return false;

    // Check opaqueRgbBase (unscaled full-screen RGB base) and baseOpaque
    // (full-screen RGB including HiDPI scaled desktop, or YUV video base -> LM_BLEND3 = 0x400 opaque).
    {
        const auto &L0 = layers[zOrder[0]];
        const bool fullPanel = (L0.geom.dx == 0u && L0.geom.dy == 0u &&
                                L0.geom.dw == st.width && L0.geom.dh == st.height);
        plan.opaqueRgbBase = !L0.video.enabled() && !L0.geom.scaled() && fullPanel;
        plan.baseOpaque = L0.video.enabled() || fullPanel;
    }

    // Per-layer slice spans and dynamic 8-pipe allocation.
    struct LayerAlloc {
        uint8_t s0, s1;
        uint8_t pipe[2];
        bool allocated;
    } allocs[native_dpu::kMaxLayers]{};

    uint32_t usedPipes = extReserved ? ((1u << 6) | (1u << 7)) : 0u;
    auto allocLayer = [&](uint8_t l, bool needVig, bool preferDma) -> bool {
        const auto &L = layers[l];
        const unsigned s0 = L.geom.dx / sliceW;
        const unsigned s1 = (L.geom.dx + L.geom.dw - 1u) / sliceW;
        if (s0 >= 2u || s1 >= 2u) return false;
        allocs[l].s0 = uint8_t(s0);
        allocs[l].s1 = uint8_t(s1);
        if (s0 == s1) {
            unsigned p = 0u;
            if (!pickFreePipe(usedPipes, needVig, preferDma, p)) return false;
            allocs[l].pipe[s0] = uint8_t(p);
        } else {
            unsigned pL = 0u, pR = 0u;
            if (!pickFreePair(usedPipes, needVig, preferDma, pL, pR)) return false;
            allocs[l].pipe[0] = uint8_t(pL);
            allocs[l].pipe[1] = uint8_t(pR);
        }
        allocs[l].allocated = true;
        return true;
    };

    // Pass 1: VIG-required layers (video or scaled)
    for (uint8_t oi = 0; oi < zCount; ++oi) {
        const uint8_t l = zOrder[oi];
        if (layers[l].video.enabled() || layers[l].geom.scaled()) {
            if (!allocLayer(l, true, false)) return false;
        }
    }
    // Pass 2: Dedicated Slot 3 cursor (always DMA, preferably DMA2..3)
    if ((activeMask & 8u) && !allocs[3].allocated && isDedicatedCursorLayer(3u, layers[3])) {
        // Prefer DMA2/DMA3 first so DMA0/DMA1 stay free for overlay layers
        const auto &L = layers[3];
        const unsigned s0 = L.geom.dx / sliceW;
        const unsigned s1 = (L.geom.dx + L.geom.dw - 1u) / sliceW;
        if (s0 == s1 && (usedPipes & (1u << 6u)) == 0u) {
            usedPipes |= (1u << 6u);
            allocs[3] = {uint8_t(s0), uint8_t(s1), {6u, 6u}, true};
        } else if (s0 != s1 && (usedPipes & ((1u << 6u) | (1u << 7u))) == 0u) {
            usedPipes |= (1u << 6u) | (1u << 7u);
            allocs[3] = {0u, 1u, {6u, 7u}, true};
        } else if (!allocLayer(3u, false, true)) {
            return false;
        }
        // Cursor must be on DMA pipe(s) for cursorPositionUpdate
        for (unsigned s = allocs[3].s0; s <= allocs[3].s1; ++s) {
            if (isVigPipe(allocs[3].pipe[s])) return false;
        }
    }
    // Pass 3: Remaining unscaled RGB layers (prefer VIG if free, else DMA)
    for (uint8_t oi = 0; oi < zCount; ++oi) {
        const uint8_t l = zOrder[oi];
        if (allocs[l].allocated) continue;
        // Prefer DMA for Slot 1 cursor in 2-layer mode so cursorPositionUpdate works cleanly
        const bool isSlot1Cursor = (l == 1u && count <= 2u && !layers[l].ubwc.active &&
                                    layers[l].geom.dw <= 256u && layers[l].geom.dh <= 256u);
        if (!allocLayer(l, false, isSlot1Cursor)) return false;
    }

    // Emit sorted assignments and enforce QSEED4 line width + SourceSplit priority invariants.
    for (uint8_t oi = 0; oi < zCount; ++oi) {
        const uint8_t l = zOrder[oi];
        const auto &L = layers[l];
        const auto &al = allocs[l];
        if (st.srcSplit && al.s0 != al.s1) {
            if (pipePriority(al.pipe[0]) >= pipePriority(al.pipe[1])) return false;
        }
        for (unsigned s = al.s0; s <= al.s1; ++s) {
            if (plan.count >= kPipeCount) return false;
            const uint32_t lx0 = s * sliceW;
            const uint32_t lx1 = lx0 + sliceW;
            const uint16_t ox0 = uint16_t(L.geom.dx > lx0 ? L.geom.dx : lx0);
            const uint16_t ox1 = uint16_t((L.geom.dx + L.geom.dw) < lx1 ? (L.geom.dx + L.geom.dw) : lx1);
            const uint16_t oy0 = uint16_t(L.geom.dy);
            const uint16_t oy1 = uint16_t(L.geom.dy + L.geom.dh);
            if (ox0 >= ox1 || uint32_t(ox1 - ox0) > kMaxSsppLineWidth) return false;
            PipeAssign item{al.pipe[s], l, oi, uint8_t(s), uint8_t(5u + oi), ox0, ox1, oy0, oy1};
            if (L.geom.scaled() || L.video.enabled()) {
                const auto h = qseedHorizontal(item, L);
                if (h.srcW > kMaxSsppLineWidth || h.reqW > kMaxSsppLineWidth) return false;
            }
            plan.items[plan.count++] = item;
            plan.pipeMask |= (1u << al.pipe[s]);
        }
    }
    plan.activeLayerCount = zCount;
    plan.activeMask = activeMask;
    return true;
}

bool sameBacking(const native_dpu::SurfaceKey &a, const native_dpu::SurfaceKey &b) {
    return a.iova == b.iova && a.pages == b.pages && a.mappingSerial == b.mappingSerial &&
           a.anchorPa == b.anchorPa && a.first == b.first && a.middle == b.middle && a.last == b.last;
}

bool sameMotionRoute(const BackendState &st, const native_dpu::FetchLayout &fl, const FramePlan &plan) {
    const auto &prev = st.lastPlan;
    return st.hasAppliedBg && st.appliedBg == fl.background &&
           plan.count == prev.count && plan.activeMask == prev.activeMask &&
           plan.pipeMask == prev.pipeMask && plan.pipeMask == st.usedPipeMask &&
           plan.opaqueRgbBase == prev.opaqueRgbBase && plan.underlay == prev.underlay;
}

bool sameAssignment(const BackendState &st, const native_dpu::FetchLayout &fl,
                    const PipeAssign &a, const PipeAssign &b) {
    return a.pipe == b.pipe && a.slice == b.slice && a.layer == b.layer && a.stage == b.stage &&
           bool(st.ubwcPipeMask & (1u << a.pipe)) == fl.ubwc[a.layer].active;
}

struct CursorMotion {
    unsigned layer = native_dpu::kMaxLayers;
    bool desktopFlip = false;
    bool splitCrop = false;
    bool valid() const { return layer < native_dpu::kMaxLayers; }
};

CursorMotion cursorPositionUpdate(const BackendState &st, const native_dpu::LayerDesc *layers,
                                  const native_dpu::FetchLayout &fl, const FramePlan &plan) {
    const auto &prev = st.lastPlan;
    const unsigned idx = fl.cursorMovedFrom(st.lastLayout, 3u) ? 3u : 1u;
    if (idx == 1u && !fl.cursorMovedFrom(st.lastLayout)) return {};
    if (fl.geom[idx].sx || fl.geom[idx].sy ||
        fl.geom[idx].dw > 256u || fl.geom[idx].dh > 256u ||
        (fl.format[idx] != native_dpu::kFmtBgra8 && fl.format[idx] != kFmtBgraAlias) ||
        !sameMotionRoute(st, fl, plan)) return {};

    const bool dedicated = (idx == 3u && plan.activeMask == 0x9u &&
                            fl.geom[idx].dw <= 256u && fl.geom[idx].dh <= 256u);
    bool rotate = false;
    for (unsigned l = 0; l < native_dpu::kMaxLayers; ++l) {
        if (!fl.active[l]) continue;
        const auto &key = layers[l].surface, &old = st.lastSurface[l];
        if (!key.first || !key.mappingSerial || layers[l].mrEligible != st.lastMrEligible[l]) return {};
        if (sameBacking(key, old)) continue;
        const auto &g = fl.geom[l];
        if (dedicated && l == 0u && old.first && old.mappingSerial && old.iova && key.iova != old.iova &&
            !fl.video[l].enabled() && !g.scaled() && !g.sx && !g.sy && !g.dx && !g.dy &&
            g.dw == st.width && g.dh == st.height) {
            rotate = true;
            continue;
        }
        return {};
    }

    const auto &g = fl.geom[idx];
    uint32_t slices = 0u, covered = 0u;
    for (unsigned i = 0; i < plan.count; ++i) {
        const auto &a = plan.items[i], &b = prev.items[i];
        if (!sameAssignment(st, fl, a, b)) return {};
        if (a.layer == idx) {
            if (isVigPipe(a.pipe) || a.slice >= 2u || (slices & (1u << a.slice)) ||
                a.ox0 < g.dx || a.ox1 - g.dx > g.dw ||
                a.oy0 != g.dy || uint32_t(a.oy1 - a.oy0) != g.dh ||
                a.oy1 - a.oy0 != b.oy1 - b.oy0) return {};
            slices |= 1u << a.slice;
            covered += uint32_t(a.ox1 - a.ox0);
        } else if (a.ox0 != b.ox0 || a.ox1 != b.ox1 || a.oy0 != b.oy0 || a.oy1 != b.oy1) {
            return {};
        }
    }
    if (!slices || covered != g.dw) return {};
    const bool split = (slices & (slices - 1u)) != 0u;
    if (split && (!dedicated || slices != 3u)) return {};
    return {idx, rotate, split && g.dx != st.lastLayout.geom[idx].dx};
}

uint32_t videoPositionUpdate(const BackendState &st, const native_dpu::LayerDesc *layers,
                             const native_dpu::FetchLayout &fl, const FramePlan &plan,
                             uint32_t &cropMask) {
    cropMask = 0u;
    const uint32_t changed = shengVideoMotionMask(fl, st.lastLayout);
    if (!changed || !sameMotionRoute(st, fl, plan)) return 0u;
    for (unsigned l = 0; l < native_dpu::kMaxLayers; ++l) {
        if (!fl.active[l]) continue;
        const auto &next = layers[l].surface, &old = st.lastSurface[l];
        if (!next.first || !old.first || !next.mappingSerial || !old.mappingSerial ||
            layers[l].mrEligible != st.lastMrEligible[l]) return 0u;
        if ((l == 3u || next.iova == old.iova) && !sameBacking(next, old)) return 0u;
    }
    uint32_t routed = 0u, left = 0u, right = 0u;
    const uint32_t split = st.width / 2u;
    auto spans = [split](const PipeAssign &a, const native_dpu::Geometry &g) {
        return g.dx < split && g.dw > split - g.dx && a.oy0 == g.dy && a.oy1 - g.dy == g.dh &&
               (a.slice ? (a.ox0 == split && a.ox1 - g.dx == g.dw) : (a.ox0 == g.dx && a.ox1 == split));
    };
    for (unsigned i = 0; i < plan.count; ++i) {
        const auto &a = plan.items[i], &b = st.lastPlan.items[i];
        if (!sameAssignment(st, fl, a, b)) return 0u;
        const auto &g = fl.geom[a.layer], &old = st.lastLayout.geom[a.layer];
        if (a.ox0 < g.dx || a.oy0 < g.dy || b.ox0 < old.dx || b.oy0 < old.dy ||
            a.oy0 - g.dy != b.oy0 - old.dy || a.oy1 - g.dy != b.oy1 - old.dy) return 0u;
        const uint32_t bit = 1u << a.layer;
        if (a.ox0 - g.dx != b.ox0 - old.dx || a.ox1 - g.dx != b.ox1 - old.dx) {
            if (!(changed & bit) || a.slice > 1u || !spans(a, g) || !spans(b, old)) return 0u;
            if (fl.video[a.layer].enabled()) {
                const uint32_t pBit = 1u << a.pipe;
                if (!isVigPipe(a.pipe) || !(st.cscPipeMask & pBit) ||
                    ((st.ubwcPipeMask | st.cpPipeMask) & pBit)) return 0u;
            } else if (a.layer != 3u || isVigPipe(a.pipe)) {
                return 0u;
            }
            auto &half = a.slice ? right : left;
            if (half & bit) return 0u;
            half |= bit;
        }
        routed |= bit;
    }
    if ((changed & ~routed) || left != right) return 0u;
    cropMask = left;
    return changed;
}

void writeSwPixExt(BackendState &st, uint32_t base, uint32_t lr0, uint32_t tb0, uint32_t req0,
                   uint32_t lr1, uint32_t req1) {
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Lr,  lr0);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Tb,  tb0);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Req, req0);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Lr,  lr1);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Tb,  tb0);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Req, req1);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Lr,  lr0);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Tb,  tb0);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Req, req0);
}

void programPipePosition(BackendState &st, const PipeAssign &a) {
    const uint32_t x = uint32_t(a.ox0) - pairX0(st, a.slice);
    st.io.wrMdp(st.io.cookie, kPipeBases[a.pipe] + kSsppOutXy, (uint32_t(a.oy0) << 16) | x);
}

void programCursorCrop(BackendState &st, const PipeAssign &a, const native_dpu::Geometry &g) {
    const uint32_t base = kPipeBases[a.pipe];
    const uint32_t size = (g.dh << 16) | uint32_t(a.ox1 - a.ox0);
    st.io.wrMdp(st.io.cookie, base + kSsppSrcSize, size);
    st.io.wrMdp(st.io.cookie, base + kSsppSrcXy, uint32_t(a.ox0) - g.dx);
    st.io.wrMdp(st.io.cookie, base + kSsppOutSize, size);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC0Req, size);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC1Req, size);
    st.io.wrMdp(st.io.cookie, base + kSsppSwPixExtC3Req, size);
}

void programPipeAddressOnly(BackendState &st, const PipeAssign &a, const native_dpu::LayerDesc &L) {
    const uint32_t base = kPipeBases[a.pipe];
    if (L.video.enabled()) {
        st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr, L.iova + L.video.yBase);
        st.io.wrMdp(st.io.cookie, base + kSsppSrc1Addr, L.iova + L.video.uvBase);
    } else if (L.ubwc.active) {
        st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr, L.iova + L.ubwc.pixelOffset);
        st.io.wrMdp(st.io.cookie, base + kSsppSrc2Addr, L.iova);
    } else {
        st.io.wrMdp(st.io.cookie, base + kSsppSrc0Addr, L.iova);
    }
}

void programPipeFull(BackendState &st, const PipeAssign &a, const native_dpu::LayerDesc &L,
                     bool videoCrop = false) {
    const uint32_t base = kPipeBases[a.pipe];
    const uint32_t pBit = 1u << a.pipe;
    const bool isVig = isVigPipe(a.pipe);
    const bool yuv = L.video.enabled();
    const bool scaled = isVig && (L.geom.scaled() || yuv);

    const uint32_t outW = uint32_t(a.ox1 - a.ox0);
    const uint32_t outH = uint32_t(a.oy1 - a.oy0);
    uint32_t srcX = L.geom.sx + (uint32_t(a.ox0) - L.geom.dx);
    const uint32_t srcY = L.geom.sy;
    uint32_t srcW = outW;
    const uint32_t srcH = L.geom.sh;

    uint32_t stepX = 1u << 21, stepY = 1u << 21;
    uint32_t initX = 0u, initY = 0u;
    uint32_t peLr = 0u, peTb = 0u, reqW = srcW, reqH = srcH;
    uint32_t preloadX = 4u, preloadY = 2u;
    uint32_t uvPhaseX = 0u, uvPhaseY = 0u, uvPeLr = 0u, uvSize = 0u, uvLoadX = 0u, uvLoadY = 0u;

    if (scaled) {
        const auto h = qseedHorizontal(a, L);
        stepX = h.step;
        srcX = h.srcX;
        srcW = h.srcW;
        reqW = h.reqW;
        peLr = h.peLr;
        const int64_t pipeInitX = h.pipeInit;
        stepY = static_cast<uint32_t>((uint64_t(L.geom.sh) << 21) / L.geom.dh);
        const int64_t gInitY = ((int64_t(stepY) - (1LL << 21)) >> 1) + 0x4000LL;
        initX = static_cast<uint32_t>(pipeInitX & 0x1fffffLL);
        initY = static_cast<uint32_t>(gInitY & 0x1fffffLL);
        const int32_t topExt = qseedLeftExt(gInitY, 1);
        peTb = 0u;
        reqH = srcH;

        int32_t plX = h.preload;
        int32_t plY = -topExt + 4;
        if (plX < 1) plX = 1;
        if (plX > 127) plX = 127;
        if (plY < 1) plY = 1;
        if (plY > 127) plY = 127;
        preloadX = static_cast<uint32_t>(plX);
        preloadY = static_cast<uint32_t>(plY);

        if (yuv) {
            const int64_t ux = (pipeInitX >> 1) - (1LL << 19);
            const int64_t uy = (gInitY >> 1) - (1LL << 19);
            uvPhaseX = static_cast<uint32_t>(ux) & 0x1fffffu;
            uvPhaseY = static_cast<uint32_t>(uy) & 0x1fffffu;
            const int32_t le = qseedLeftExt(ux, 5);
            const int32_t re = qseedRightExt(ux, outW, stepX / 2u, srcW / 2u, 5);
            const int32_t qLeft = le < 0 ? 0 : (le < h.availLeft / 2 ? le : h.availLeft / 2);
            const int32_t qRight = re < 0 ? 0 : (re < h.availRight / 2 ? re : h.availRight / 2);
            uvPeLr = (static_cast<uint32_t>(qLeft) << 8) | (static_cast<uint32_t>(qRight) << 24);
            uvSize = ((srcH / 2u) << 16) | (srcW / 2u + static_cast<uint32_t>(qLeft + qRight));
            int32_t ulX = 12 + qLeft - le;
            int32_t ulY = 4 - qseedLeftExt(uy, 1);
            if (ulX < 1) ulX = 1;
            if (ulX > 127) ulX = 127;
            if (ulY < 1) ulY = 1;
            if (ulY > 127) ulY = 127;
            uvLoadX = static_cast<uint32_t>(ulX);
            uvLoadY = static_cast<uint32_t>(ulY);
        }
    }

    const uint32_t srcPacked = (srcH << 16) | srcW;
    const uint32_t dstPacked = (outH << 16) | outW;
    const uint32_t reqPacked = (reqH << 16) | reqW;
    const uint32_t imgW = L.geom.sx + L.geom.sw;
    const uint32_t imgH = L.geom.sy + L.geom.sh;

    st.io.wrMdp(st.io.cookie, base + kSsppSrcSize,    srcPacked);
    st.io.wrMdp(st.io.cookie, base + kSsppSrcImgSize, (imgH << 16) | imgW);
    st.io.wrMdp(st.io.cookie, base + kSsppSrcXy,      (srcY << 16) | srcX);
    st.io.wrMdp(st.io.cookie, base + kSsppOutSize,    dstPacked);
    programPipePosition(st, a);

    uint32_t opMode = (isVig ? st.bootOpModeBase : 0u) | kMdpOpPeOverride;
    bool isDx = false;

    if (videoCrop && yuv) {
        isDx = L.video.tenBit;
    } else if (yuv) {
        isDx = L.video.tenBit;
        st.io.wrMdp(st.io.cookie, base + kSsppSrcFormat, encodeVideoSrcFormat(L.video));
        st.io.wrMdp(st.io.cookie, base + kSsppSrcUnpackPat, kSsppVideoUnpackPat);
        st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride0, (L.video.uvPitch << 16) | (L.video.yPitch & 0xffffu));
        st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride1, 0u);
        st.io.wrMdp(st.io.cookie, base + kSsppUbwcStaticCtrl, 0u);
        st.io.wrMdp(st.io.cookie, base + kSsppFetchConfig, st.bootFetchCfg);
        if (st.ubwcPipeMask & pBit) {
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
            st.ubwcPipeMask &= ~pBit;
        }
        const auto csc = encodeCsc10Regs(L.video);
        for (unsigned j = 0; j < 5u; ++j)
            st.io.wrMdp(st.io.cookie, base + kSsppCsc10CoeffBase + j * 4u, csc.coeff[j]);
        for (unsigned j = 0; j < 3u; ++j) {
            st.io.wrMdp(st.io.cookie, base + kSsppCsc10PreClamp  + j * 4u, csc.preClamp[j]);
            st.io.wrMdp(st.io.cookie, base + kSsppCsc10PostClamp + j * 4u, csc.postClamp[j]);
            st.io.wrMdp(st.io.cookie, base + kSsppCsc10PreBias   + j * 4u, csc.preBias[j]);
            st.io.wrMdp(st.io.cookie, base + kSsppCsc10PostBias  + j * 4u, csc.postBias[j]);
        }
        st.io.wrMdp(st.io.cookie, base + kSsppCsc10OpMode, csc.opMode);
        st.cscPipeMask |= pBit;
        if (st.cpPipeMask & pBit) {
            st.io.wrMdp(st.io.cookie, base + kSsppFp16Rec0Offset, 0u);
            st.cpPipeMask &= ~pBit;
        }
    } else {
        if (isVig && (st.cscPipeMask & pBit)) {
            st.io.wrMdp(st.io.cookie, base + kSsppCsc10OpMode, 0u);
            st.cscPipeMask &= ~pBit;
        }
        RgbFormatInfo pf{};
        (void)decodeRgbFormat(L.format, st.bootBgraFmt, st.bootBgraPat, pf);
        isDx = pf.is10Bit || pf.isFp16;
        if (L.ubwc.active) {
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride0,    L.ubwc.pixelPitch);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride1,    L.ubwc.flagPitch);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcFormat,      (pf.srcFormat & ~(3u << 30)) | kUbwcFetchMode);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcUnpackPat,   kUbwcBgraUnpackWzyx);
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcStaticCtrl, kUbwcStaticCtrlRgb40);
            st.io.wrMdp(st.io.cookie, base + kSsppFetchConfig,    encodeMainlineFetchConfig(st.hbb));
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
            opMode |= kMdpOpBwcEn;
            st.ubwcPipeMask |= pBit;
            if (st.cpPipeMask & pBit) {
                st.io.wrMdp(st.io.cookie, base + kSsppFp16Rec0Offset, 0u);
                st.cpPipeMask &= ~pBit;
            }
        } else {
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride0,    L.stride & 0xffffu);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcYstride1,    0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcFormat,      pf.srcFormat);
            st.io.wrMdp(st.io.cookie, base + kSsppSrcUnpackPat,   pf.unpackPattern);
            st.io.wrMdp(st.io.cookie, base + kSsppUbwcStaticCtrl, 0u);
            st.io.wrMdp(st.io.cookie, base + kSsppFetchConfig,    st.bootFetchCfg);
            if (st.ubwcPipeMask & pBit) {
                st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
                st.ubwcPipeMask &= ~pBit;
            }
            const uint32_t fpOp = pf.isFp16 ? (L.transfer ? 0x11u : 0x10u) : 0u;
            if (fpOp || (st.cpPipeMask & pBit)) {
                st.io.wrMdp(st.io.cookie, base + kSsppFp16Rec0Offset, fpOp);
                if (fpOp) st.cpPipeMask |= pBit;
                else st.cpPipeMask &= ~pBit;
            }
        }
    }

    if (isVig) {
        if (scaled) {
            writeSwPixExt(st, base, peLr, peTb, reqPacked, yuv ? uvPeLr : peLr, yuv ? uvSize : reqPacked);
            const uint32_t preloadReg = ((yuv ? uvLoadY : preloadY) << 24) |
                                        ((yuv ? uvLoadX : preloadX) << 16) |
                                        (preloadY << 8) | preloadX;
            st.io.wrMdp(st.io.cookie, base + kQseed4InitPhaseX,   initX & 0x1fffffu);
            st.io.wrMdp(st.io.cookie, base + kQseed4InitPhaseY,   initY & 0x1fffffu);
            st.io.wrMdp(st.io.cookie, base + kQseed4InitPhaseUVX, yuv ? uvPhaseX : (initX & 0x1fffffu));
            st.io.wrMdp(st.io.cookie, base + kQseed4InitPhaseUVY, yuv ? uvPhaseY : (initY & 0x1fffffu));
            st.io.wrMdp(st.io.cookie, base + kQseed4PhaseStepX,   stepX & 0xffffffu);
            st.io.wrMdp(st.io.cookie, base + kQseed4PhaseStepY,   stepY & 0xffffffu);
            st.io.wrMdp(st.io.cookie, base + kQseed4PhaseStepUVX, yuv ? (stepX / 2u) : (stepX & 0xffffffu));
            st.io.wrMdp(st.io.cookie, base + kQseed4PhaseStepUVY, yuv ? (stepY / 2u) : (stepY & 0xffffffu));
            st.io.wrMdp(st.io.cookie, base + kQseed4Preload,      preloadReg);
            st.io.wrMdp(st.io.cookie, base + kQseed4SrcSizeY,     reqPacked);
            st.io.wrMdp(st.io.cookie, base + kQseed4SrcSizeUV,    yuv ? uvSize : reqPacked);
            st.io.wrMdp(st.io.cookie, base + kQseed4OutSize,      dstPacked);
            const uint32_t qOp = 1u | (3u << 16) | (isDx ? 0u : (1u << 14)) |
                                 (yuv ? ((1u << 12) | (3u << 24)) : ((1u << 10) | (1u << 29)));
            st.io.wrMdp(st.io.cookie, base + kSsppQseed4OpMode, qOp);
        } else {
            writeSwPixExt(st, base, 0u, 0u, srcPacked, 0u, srcPacked);
            st.io.wrMdp(st.io.cookie, base + kSsppQseed4OpMode, 0u);
        }
    } else {
        writeSwPixExt(st, base, 0u, 0u, srcPacked, 0u, srcPacked);
    }

    st.io.wrMdp(st.io.cookie, base + kSsppSrcOpMode, opMode);
    st.io.wrMdp(st.io.cookie, base + kSsppMultirectOp, 0u);
    programPipeAddressOnly(st, a, L);
    if (!videoCrop) {
        if (!yuv && !L.ubwc.active) {
            st.io.wrMdp(st.io.cookie, base + kSsppSrc1Addr, 0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc2Addr, 0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc3Addr, 0u);
        } else if (!yuv && L.ubwc.active) {
            st.io.wrMdp(st.io.cookie, base + kSsppSrc1Addr, 0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc3Addr, 0u);
        } else if (yuv && !L.ubwc.active) {
            st.io.wrMdp(st.io.cookie, base + kSsppSrc2Addr, 0u);
            st.io.wrMdp(st.io.cookie, base + kSsppSrc3Addr, 0u);
        }
    }
}

void cleanupRemovedPipes(BackendState &st, uint32_t newPipeMask, uint32_t &extraFlush) {
    const bool extReserved = __atomic_load_n(&st.externalPipesReserved, __ATOMIC_ACQUIRE);
    constexpr uint32_t kExtPipeBits = (1u << 6) | (1u << 7);
    if (extReserved) {
        // P1-2: External DP owns DMA2/3 (pipes 6..7); clear software masks without touching their MMIO.
        st.usedPipeMask &= ~kExtPipeBits;
        st.ubwcPipeMask &= ~kExtPipeBits;
        st.cpPipeMask &= ~kExtPipeBits;
    }
    const unsigned pipeLimit = extReserved ? 6u : kPipeCount;
    for (unsigned p = 0; p < pipeLimit; ++p) {
        const uint32_t bit = 1u << p;
        if ((st.usedPipeMask & bit) && !(newPipeMask & bit)) {
            const uint32_t base = kPipeBases[p];
            if (isVigPipe(p)) {
                st.io.wrMdp(st.io.cookie, base + kSsppQseed4OpMode, 0u);
                if (st.cscPipeMask & bit) {
                    st.io.wrMdp(st.io.cookie, base + kSsppCsc10OpMode, 0u);
                    st.cscPipeMask &= ~bit;
                }
            }
            if (st.cpPipeMask & bit) {
                st.io.wrMdp(st.io.cookie, base + kSsppFp16Rec0Offset, 0u);
                st.cpPipeMask &= ~bit;
            }
            if (st.ubwcPipeMask & bit) {
                st.io.wrMdp(st.io.cookie, base + kSsppUbwcStaticCtrl, 0u);
                st.io.wrMdp(st.io.cookie, base + kSsppFetchConfig, st.bootFetchCfg);
                st.io.wrMdp(st.io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
                st.ubwcPipeMask &= ~bit;
            }
            st.io.wrMdp(st.io.cookie, base + kSsppMultirectOp, 0u);
            extraFlush |= pipeCtlFlushBit(p);
        }
    }
}

void programMixersAndCtl0(BackendState &st, const FramePlan &plan, uint32_t backgroundArgb,
                          bool blank, uint32_t extraFlush, bool nextVideo) {
    const uint32_t bg = blank ? 0xff000000u : (backgroundArgb ? backgroundArgb : 0xff000000u);
    uint32_t c0 = 0u, c1 = 0u;
    packBorderColor(bg, c0, c1);
    st.appliedBg = backgroundArgb;
    st.hasAppliedBg = true;

    uint32_t fetchActive = 0u;
    uint32_t flushMask = kCtlFlushCtl | kCtlFlushLm01 | extraFlush;
    uint32_t ext[2][4] = {{kCtlMixerBorderOut, 0u, 0u, 0u}, {kCtlMixerBorderOut, 0u, 0u, 0u}};

    for (unsigned s = 0; s < 2u; ++s) {
        const uint32_t lm = kLmBases[s];
        st.io.wrMdp(st.io.cookie, lm + kLmBorderColor0, c0);
        st.io.wrMdp(st.io.cookie, lm + kLmBorderColor1, c1);

        uint32_t lmOp = st.bootLmOpMode[s];
        if (!blank) {
            for (unsigned oi = 0; oi < 4u; ++oi) {
                const uint32_t stOff = kLmStageOffsets[oi];
                const uint32_t blendOp = (oi == 0u && plan.baseOpaque) ? kLmBlendOpOpaque : kLmBlendOpPremulti;
                st.io.wrMdp(st.io.cookie, lm + stOff + kLmBlendConstAlpha, kLmConstAlphaFgFull);
                st.io.wrMdp(st.io.cookie, lm + stOff + kLmBlendOp, blendOp);
            }
            for (unsigned i = 0; i < plan.count; ++i) {
                if (st.srcSplit || plan.items[i].slice == s) {
                    lmOp |= (1u << (plan.items[i].stage - 1u));
                }
            }
        }
        st.io.wrMdp(st.io.cookie, lm + kLmOpMode, lmOp);
    }

    if (!blank) {
        for (unsigned i = 0; i < plan.count; ++i) {
            const auto &a = plan.items[i];
            if (st.srcSplit) {
                encodeCtlStage(a.pipe, a.stage, ext[0]);
                encodeCtlStage(a.pipe, a.stage, ext[1]);
            } else {
                encodeCtlStage(a.pipe, a.stage, ext[a.slice]);
            }
            fetchActive |= pipeFetchActiveBit(a.pipe);
            flushMask |= pipeCtlFlushBit(a.pipe);
        }
    }

    // DPU 8.1 CTL_0: EXT0..EXT3 only (NEVER CTL_LAYER_EXT4 +0x00b8).
    for (unsigned s = 0; s < 2u; ++s) {
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayer0    + s * 4u, ext[s][0]);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayerExt0 + s * 4u, ext[s][1]);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayerExt1 + s * 4u, ext[s][2]);
        st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlLayerExt2 + s * 4u, ext[s][3]);
    }
    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFetchPipeActive, fetchActive);
    st.io.barrier(st.io.cookie);
    st.io.wrMdp(st.io.cookie, kCtl0Base + kCtlFlush, flushMask);
    st.io.barrier(st.io.cookie);
    st.pendingFlushMask |= flushMask;
    armVideoLocked(st, nextVideo);
}

bool dpu81RunDeferredStop(BackendState *st, uint64_t expectedEpoch);

#ifndef YUDI_DPU81_HOST_TEST
void kDeferredStopEntry(thread_call_param_t p0, thread_call_param_t) {
    auto *st = static_cast<BackendState *>(p0);
    if (!st) return;
    const uint64_t ep = __atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE);
    if (ep) (void)dpu81RunDeferredStop(st, ep);
}

void kScheduleDeferredStop(void *, uint64_t epoch, uint32_t delayMs) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !st->deferredStopCall || epoch == 0u) return;
    if (__atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE) != epoch) return;
    if (delayMs == 0u) {
        (void)thread_call_enter(st->deferredStopCall);
    } else {
        uint64_t dl = 0;
        clock_interval_to_deadline(delayMs, NSEC_PER_MSEC, &dl);
        (void)thread_call_enter_delayed(st->deferredStopCall, dl);
    }
}

void kCancelDeferredStop(void *) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    __atomic_store_n(&gDeferredStopEpochAtom, 0u, __ATOMIC_RELEASE);
    if (st && st->deferredStopCall) (void)thread_call_cancel(st->deferredStopCall);
}
#endif

bool dpu81RunDeferredStop(BackendState *st, uint64_t expectedEpoch) {
    if (!st || !expectedEpoch) return true;
    bool wake = false;
    hwLock();
    if (!st->stopPendingClear || st->lifecycleEpoch != expectedEpoch) {
        hwUnlock();
        return true;
    }
    DpuMmioGuard mmio;
    if (!mmio.entered()) {
        ++st->mmioGuardDrops;
        yudiDpu81SyncDiag();
        hwUnlock();
        return false;
    }
    if (st->stopNeedsBlank) {
        uint32_t extraFlush = 0u;
        cleanupRemovedPipes(*st, 0u, extraFlush);
        FramePlan empty{};
        programMixersAndCtl0(*st, empty, 0xff000000u, true, extraFlush, false);
        st->stopNeedsBlank = false;
    }
    if (!flushLatchedLocked(*st)) {
        mmio.release();
        if (st->io.scheduleDeferredStop) {
            st->io.scheduleDeferredStop(st->io.cookie, expectedEpoch, 16u);
        }
        hwUnlock();
        return false;
    }
    completeLatchedCommitLocked(*st, wake);
    st->usedPipeMask = 0u;
    mmio.release();
    yudiDpu81SyncDiag();
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();
    return true;
}

bool dpu81PccHwAwake(const BackendState &st) {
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

void dpu81WritePanelPccAndFlush(BackendState &st, const yudi_pcc::PanelPcc &prog) {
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

// Requires caller to hold both hwLock() and an active DpuMmioGuard (mmio.entered() == true).
bool dpu81ApplyPccLocked(BackendState &st, bool forceReplay) {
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
    auto *st = ctx ? static_cast<BackendState *>(ctx) : ensureState();
    if (!st) return false;
    if (!width) width = kYudiPanelWidth;
    if (!height) height = kYudiPanelHeight;
    if ((width & 1u) != 0u || width > 4096u || height > 4096u) return false;

#ifndef YUDI_DPU81_HOST_TEST
    if (!st->io.rdMdp) {
        if (!st->kmmio.mapAll()) return false;
        st->io = {&st->kmmio, kRdMdss, kWrMdss, kRdMdp, kWrMdp, kNowAbs, kBarrier,
                  kNsToAbs, kSleepMs, kScheduleDeferredStop, kCancelDeferredStop};
    }
    if (!st->deferredStopCall) {
        st->deferredStopCall = thread_call_allocate(kDeferredStopEntry, st);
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
    DpuMmioGuard mmio;
    if (!mmio.entered()) {
        ++st->mmioGuardDrops;
        yudiDpu81SyncDiag();
        hwUnlock();
        return false;
    }

    st->width = width;
    st->height = height;
    st->refreshHz = (hz == 60u || hz == 90u || hz == 120u) ? hz : kYudiDefaultHz;

    // Latch boot UEFI geometry & VIG0 linear defaults ONCE on first start() so a subsequent
    // stop()->start() after YUV/LM0-only presents never corrupts bootBgraPat or srcSplit.
    if (!st->bootCaptured) {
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
        const uint32_t vig1OutX = st->io.rdMdp(st->io.cookie, kPipeBases[1] + kSsppOutXy) & 0xffffu;
        st->bootSrcSplit = ((st->bootLmOpMode[1] & (1u << 31)) != 0u) || (vig1OutX == width / 2u);
        st->bootCaptured = true;
    }
    st->srcSplit = st->bootSrcSplit || ((st->bootLmOpMode[1] & (1u << 31)) != 0u);

    for (unsigned s = 0; s < 2u; ++s) {
        const uint32_t lm = kLmBases[s];
        for (unsigned stage = 0; stage < 3u; ++stage) {
            const uint32_t off = lm + kLmBlendBase + stage * kLmBlendStride;
            st->io.wrMdp(st->io.cookie, off + kLmBlendConstAlpha, kLmConstAlphaFgFull);
            st->io.wrMdp(st->io.cookie, off + kLmBlendOp, kLmBlendOpOpaque);
        }
    }

    applySm8475AllPipesQos(*st);

    const uint32_t decVer  = st->io.rdMdss(st->io.cookie, kMdssUbwcDecHwVer);
    const uint32_t boot144 = st->io.rdMdss(st->io.cookie, kMdssUbwcStaticReg);
    const uint32_t boot150 = st->io.rdMdss(st->io.cookie, kMdssUbwcCtrl2Reg);
    const uint32_t boot154 = st->io.rdMdss(st->io.cookie, kMdssUbwcPredModeReg);

    st->ubwcReady = false;
    st->ubwcPipeMask = 0u;
    st->cscPipeMask = 0u;
    st->cpPipeMask = 0u;
    st->ubwcDecVer = decVer;
    st->ubwcMdss144 = boot144;
    st->ubwcCtrl2 = boot150;
    st->ubwcPred = boot154;

    if ((decVer >> 24) == 0x40u) {
        const uint32_t target144 = encodeMainlineMdssUbwcStatic(kUbwcDefaultSwizzle, st->hbb, true, true);
        const uint32_t target150 = 2u;
        const uint32_t target154 = 1u;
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

    bool wake = false;
    st->started = true;
    st->hasLayout = false;
    st->hasAppliedBg = false;
    if (st->stopNeedsBlank) {
        // R3-02: Prior stop could not blank mixers while DISP_CC clocks were gated;
        // preserve usedPipeMask and live scanout-busy keys so the first post-wake present()
        // cleans up stale pipes and retires busy buffers cleanly after latch.
        st->stopNeedsBlank = false;
        st->stopPendingClear = false;
        __atomic_store_n(&gDeferredStopEpochAtom, 0u, __ATOMIC_RELEASE);
        if (st->io.cancelDeferredStop) st->io.cancelDeferredStop(st->io.cookie);
    }
    if (st->stopPendingClear || st->pendingFlushMask || st->blankPendingClear) {
        if (flushLatchedLocked(*st)) {
            completeLatchedCommitLocked(*st, wake);
            st->usedPipeMask = 0u;
        }
    } else if (!st->usedPipeMask) {
        st->pendingFlushMask = 0u;
        st->video = {};
    }
    st->blanked = st->blankPendingClear || st->stopPendingClear;
    (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/true);
    mmio.release();
    yudiDpu81SyncDiag();
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();

#ifndef YUDI_DPU81_HOST_TEST
    IOLog("[YUDI-DPU81] start %ux%u@%uHz srcSplit=%u dec=0x%x m144=0x%x->0x%x c2=%u->%u pr=%u->%u hbb=%u ubwc_rdy=%u\n",
          st->width, st->height, st->refreshHz, st->srcSplit ? 1u : 0u, decVer,
          boot144, st->ubwcMdss144, boot150, st->ubwcCtrl2, boot154, st->ubwcPred,
          st->hbb, st->ubwcReady ? 1u : 0u);
#endif
    return true;
}

void dpu81Stop(void *ctx) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st) return;
    bool wake = false;
    hwLock();
    const uint64_t myEpoch = ++st->lifecycleEpoch;
    st->started = false;
    st->blanked = true;
    st->hasLayout = false;
    st->hasAppliedBg = false;
    st->ubwcReady = false;

    bool latched = false;
    bool blankedNow = false;
    {
        DpuMmioGuard mmio;
        if (mmio.entered() && st->io.wrMdp) {
            uint32_t extraFlush = 0u;
            cleanupRemovedPipes(*st, 0u, extraFlush);
            FramePlan empty{};
            programMixersAndCtl0(*st, empty, 0xff000000u, true, extraFlush, false);
            st->stopNeedsBlank = false;
            blankedNow = true;
            latched = flushLatchedLocked(*st);
        } else {
            st->stopNeedsBlank = true;
            ++st->mmioGuardDrops;
        }
    }

    // Bounded <= 50 ms monotonic wait dropping hwLock & DpuMmioGuard across sleeps.
    const uint64_t startAbs = st->io.nowAbs ? st->io.nowAbs(st->io.cookie) : 0u;
    const uint64_t budgetAbs = st->io.nsToAbs ? st->io.nsToAbs(st->io.cookie, kStopBudgetNs) : 50u;
    for (unsigned step = 0; blankedNow && !latched && step < 50u && st->lifecycleEpoch == myEpoch; ++step) {
        if (st->io.nowAbs && (st->io.nowAbs(st->io.cookie) - startAbs) >= budgetAbs) break;
        if (!st->io.sleepMs) break;
        const auto cookie = st->io.cookie;
        const auto sleepFn = st->io.sleepMs;
        hwUnlock();
        sleepFn(cookie, 1u);
        hwLock();
        if (st->lifecycleEpoch != myEpoch) break;
        DpuMmioGuard pollMmio;
        if (!pollMmio.entered()) {
            ++st->mmioGuardDrops;
            break;
        }
        latched = flushLatchedLocked(*st);
    }

    if (latched && st->lifecycleEpoch == myEpoch) {
        completeLatchedCommitLocked(*st, wake);
        st->usedPipeMask = 0u;
        st->stopPendingClear = false;
        st->blankPendingClear = false;
        __atomic_store_n(&gDeferredStopEpochAtom, 0u, __ATOMIC_RELEASE);
        if (st->io.cancelDeferredStop) st->io.cancelDeferredStop(st->io.cookie);
        if (st->busy.clearAll()) wake = true;
    } else if (st->lifecycleEpoch == myEpoch) {
        // S5-03: retain shown scanout-busy protection until hardware latches detach;
        // drop only preparing reservations now.
        if (st->busy.arm(nullptr, 0u)) wake = true;
        st->stopPendingClear = true;
        __atomic_store_n(&gDeferredStopEpochAtom, myEpoch, __ATOMIC_RELEASE);
        if (st->io.scheduleDeferredStop) {
            st->io.scheduleDeferredStop(st->io.cookie, myEpoch, 16u);
        }
    }

    yudiDpu81SyncDiag();
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();
}

bool dpu81CanScanout(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount) {
    auto *st = ctx ? static_cast<const BackendState *>(ctx) : gState;
    if (!st || !st->started) return false;
    FramePlan plan{};
    return planLayers(*st, layers, layerCount, plan);
}

bool dpu81PresentWithBackground(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount,
                                uint32_t backgroundArgb, bool fastFlip, uint64_t *outLatchHint) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st || layerCount > native_dpu::kMaxLayers || (layerCount && !layers)) return false;

    bool wake = false;
    hwLock();
    if (!st->started) { hwUnlock(); return false; }

    DpuMmioGuard mmio;
    if (!mmio.entered()) {
        ++st->mmioGuardDrops;
        yudiDpu81SyncDiag();
        hwUnlock();
        return false;
    }

    // Refuse overwriting an unlatched staged or video flush until hardware latches.
    if (st->pendingFlushMask || st->video.pending || st->stopPendingClear || st->blankPendingClear) {
        if (!flushLatchedLocked(*st)) {
            mmio.release();
            hwUnlock();
            return false;
        }
        completeLatchedCommitLocked(*st, wake);
    }

    const native_dpu::FetchLayout fl = native_dpu::FetchLayout::fromLayers(layers, layerCount, backgroundArgb);
    const bool mayReuse = fastFlip && st->hasLayout && !st->blanked && layerCount > 0u;
    const bool reusePlan = mayReuse && fl.matches(st->lastLayout) && st->lastPlan.count > 0u;

    FramePlan plan{};
    if (reusePlan) {
        // Still revalidate backing geometry/bounds on reused layouts.
        for (uint32_t l = 0; l < layerCount; ++l) {
            if (layers[l].active && !validateLayer(*st, layers[l])) {
                mmio.release();
                hwUnlock();
                if (wake) notifyGpuScanoutReleased();
                return false;
            }
        }
        plan = st->lastPlan;
    } else if (!planLayers(*st, layers, layerCount, plan)) {
        mmio.release();
        hwUnlock();
        if (wake) notifyGpuScanoutReleased();
        return false;
    }

    CursorMotion move{};
    uint32_t videoMoves = 0u, videoCrops = 0u;
    if (mayReuse && !reusePlan && plan.count > 0u) {
        move = cursorPositionUpdate(*st, layers, fl, plan);
        if (!move.valid()) videoMoves = videoPositionUpdate(*st, layers, fl, plan, videoCrops);
    }

    native_dpu::SurfaceKey busyKeys[native_dpu::kMaxLayers]{};
    uint32_t busyKeyCount = 0u;
    bool anyUbwc = false;
    bool nextVideo = false;
    for (uint32_t i = 0; i < layerCount; ++i) {
        if (!layers[i].active) continue;
        st->lastSurface[i] = layers[i].surface;
        st->lastMrEligible[i] = layers[i].mrEligible;
        if (layers[i].ubwc.active) anyUbwc = true;
        if (layers[i].video.enabled()) nextVideo = true;
        const bool hasCompanion = layers[i].surface.anchorPa != 0u &&
                                  layers[i].surface.first != 0u &&
                                  layers[i].surface.first != layers[i].surface.anchorPa;
        if (!layers[i].video.enabled() && (layers[i].geom.scaled() || hasCompanion)) {
            if (layers[i].surface.first || layers[i].surface.anchorPa) {
                busyKeys[busyKeyCount++] = layers[i].surface;
            }
        }
    }

    if (st->busy.arm(busyKeys, busyKeyCount)) wake = true;
    st->blankPendingClear = false;
    st->io.barrier(st->io.cookie);

    if (plan.count > 0u && (reusePlan || move.valid() || videoMoves)) {
        uint32_t flushMask = 0u;
        for (unsigned i = 0; i < plan.count; ++i) {
            const auto &a = plan.items[i];
            const bool addressFlip = reusePlan || videoMoves || (move.desktopFlip && a.layer == 0u);
            const bool recrop = (videoCrops & (1u << a.layer)) != 0u;
            if (recrop && layers[a.layer].video.enabled()) {
                programPipeFull(*st, a, layers[a.layer], true);
                flushMask |= pipeCtlFlushBit(a.pipe);
                continue;
            }
            if (addressFlip) {
                programPipeAddressOnly(*st, a, layers[a.layer]);
            }
            if (move.layer == a.layer || (videoMoves & (1u << a.layer))) {
                if (move.splitCrop || recrop) programCursorCrop(*st, a, layers[a.layer].geom);
                programPipePosition(*st, a);
            }
            if (addressFlip || move.layer == a.layer || (videoMoves & (1u << a.layer))) {
                flushMask |= pipeCtlFlushBit(a.pipe);
            }
        }
        st->io.barrier(st->io.cookie);
        st->io.wrMdp(st->io.cookie, kCtl0Base + kCtlFlush, flushMask);
        st->io.barrier(st->io.cookie);
        st->pendingFlushMask = flushMask;
        armVideoLocked(*st, nextVideo);
        ++st->fastFlips;
        if (move.valid()) {
            ++st->cursorFast;
            if (move.desktopFlip) ++st->sharedCursorDesktop;
        } else if (videoMoves) {
            ++st->videoMotionReuse;
        }
    } else {
        uint32_t extraFlush = 0u;
        cleanupRemovedPipes(*st, plan.pipeMask, extraFlush);
        for (unsigned i = 0; i < plan.count; ++i) {
            const auto &a = plan.items[i];
            programPipeFull(*st, a, layers[a.layer], false);
        }
        programMixersAndCtl0(*st, plan, backgroundArgb, false, extraFlush, nextVideo);
        st->usedPipeMask = plan.pipeMask;
        ++st->fullPrograms;
    }

    if (!reusePlan) {
        st->lastPlan = plan;
        st->lastLayout = fl;
        st->hasLayout = (plan.activeLayerCount > 0u);
    }
    st->blanked = false;

    for (unsigned i = 0; i < plan.count; ++i) {
        const uint32_t base = kPipeBases[plan.items[i].pipe];
        const uint32_t err = st->io.rdMdp(st->io.cookie, base + kSsppUbwcErrorStatus);
        if (err) {
            ++st->ubwcErrorEvents;
            st->ubwcLastErrMask = err;
            st->io.wrMdp(st->io.cookie, base + kSsppUbwcErrorStatus, kUbwcErrClearBit);
        }
    }

    if (anyUbwc) ++st->ubwcFlips;
    if (nextVideo) ++st->videoFrames;
    if (plan.underlay) ++st->underlayFrames;
    if (plan.activeLayerCount >= 2u) ++st->multiLayerFlips;
    ++st->presents;
    if (st->pccDirty && !st->blanked) {
        (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/true);
    }
    if (outLatchHint && st->io.nowAbs) *outLatchHint = st->io.nowAbs(st->io.cookie);
    mmio.release();
    yudiDpu81SyncDiag();
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();
    return true;
}

bool dpu81Present(void *ctx, const native_dpu::LayerDesc *layers, uint32_t layerCount,
                  bool fastFlip, uint64_t *outLatchHint) {
    return dpu81PresentWithBackground(ctx, layers, layerCount, 0xff000000u, fastFlip, outLatchHint);
}

bool dpu81Blank(void *ctx, bool blankOn) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st || !st->started) return false;
    bool wake = false;
    hwLock();
    if (!st->started) { hwUnlock(); return false; }

    DpuMmioGuard mmio;
    if (!mmio.entered()) {
        ++st->mmioGuardDrops;
        yudiDpu81SyncDiag();
        hwUnlock();
        return false;
    }

    if (blankOn) {
        if (st->pendingFlushMask || st->video.pending || st->blankPendingClear) {
            if (!flushLatchedLocked(*st)) {
                mmio.release();
                hwUnlock();
                return false;
            }
            completeLatchedCommitLocked(*st, wake);
        }
        uint32_t extraFlush = 0u;
        cleanupRemovedPipes(*st, 0u, extraFlush);
        FramePlan empty{};
        programMixersAndCtl0(*st, empty, 0xff000000u, true, extraFlush, false);
        st->usedPipeMask = 0u;
        st->lastPlan = empty;
        st->hasLayout = false;
        st->blanked = true;
        // S5-03: retain shown scanout-busy protection until CTL_FLUSH clears.
        if (st->busy.arm(nullptr, 0u)) wake = true;
        st->blankPendingClear = true;
        if (flushLatchedLocked(*st)) {
            completeLatchedCommitLocked(*st, wake);
        }
    } else {
        st->hasLayout = false;
        st->blanked = false;
        st->pccDirty = true;
        (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/true);
    }
    mmio.release();
    yudiDpu81SyncDiag();
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();
    return true;
}

bool dpu81PollLatched(void *ctx, uint64_t *outConfirmAbs) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st || !st->started) return false;
    bool wake = false;
    hwLock();
    if (!st->started) { hwUnlock(); return false; }
    if (!st->pendingFlushMask && !st->video.pending && !st->stopPendingClear && !st->blankPendingClear) {
        hwUnlock();
        return false;
    }
    DpuMmioGuard mmio;
    if (!mmio.entered()) {
        ++st->mmioGuardDrops;
        yudiDpu81SyncDiag();
        hwUnlock();
        return false;
    }
    if (!flushLatchedLocked(*st)) {
        mmio.release();
        hwUnlock();
        return false;
    }
    completeLatchedCommitLocked(*st, wake);
    if (outConfirmAbs && st->io.nowAbs) *outConfirmAbs = st->io.nowAbs(st->io.cookie);
    mmio.release();
    yudiDpu81SyncDiag();
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();
    return true;
}

bool dpu81ScanoutBusy(void *ctx, uint64_t surfaceKey) {
    auto *st = ctx ? static_cast<const BackendState *>(ctx) : gState;
    return st ? st->busy.isBusy(surfaceKey) : false;
}

void dpu81ScanoutReleased(void *ctx) {
    (void)ctx;
}

uint32_t dpu81ActiveScanoutKeys(void *ctx, native_dpu::SurfaceKey *outKeys, uint32_t maxKeys) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st) return 0u;
    hwLock();
    const uint32_t n = st->busy.copyActive(outKeys, maxKeys);
    hwUnlock();
    return n;
}

bool dpu81SetRefreshRate(void *ctx, uint32_t hz) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st || !st->started) return false;
    if (hz != 60u && hz != 90u && hz != 120u) return false;
    st->refreshHz = hz;
    return true;
}

uint32_t dpu81GetRefreshRate(void *ctx) {
    auto *st = ctx ? static_cast<const BackendState *>(ctx) : gState;
    return st ? st->refreshHz : kYudiDefaultHz;
}

uint64_t dpu81FrameCounters(void *ctx) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st || !st->started || st->blanked || !st->io.rdMdp) return 0u;
    hwLock();
    uint64_t pair = 0u;
    if (st->started && !st->blanked) {
        DpuMmioGuard mmio;
        if (mmio.entered()) {
            pair = readFramePairLocked(*st);
            if (pair) ++st->wakeFrames;
        } else {
            ++st->mmioGuardDrops;
        }
    }
    yudiDpu81SyncDiag();
    hwUnlock();
    return pair;
}

uint32_t dpu81FrameCounter(void *ctx) {
    const uint64_t pair = dpu81FrameCounters(ctx);
    if (!pair) return 0u;
    const uint32_t fc1 = uint32_t(pair);
    const uint32_t fc2 = uint32_t(pair >> 32);
    return (int32_t(fc2 - fc1) >= 0) ? fc1 : fc2;
}

void dpu81ReserveScanout(void *ctx, const native_dpu::SurfaceKey *keys, uint32_t count) {
    auto *st = ctx ? static_cast<BackendState *>(ctx) : gState;
    if (!st) return;
    hwLock();
    const bool wake = st->busy.setPreparing(keys, count);
    hwUnlock();
    if (wake) notifyGpuScanoutReleased();
}

NativeDpuBackendOps gYudiDpu81Ops = {
    native_dpu::kBackendAbiVersionV2,
    sizeof(NativeDpuBackendOps),
    native_dpu::kCapMultiLayer |
        native_dpu::kCapDefaultMultiLayer |
        native_dpu::kCapQseed4 |
        native_dpu::kCapYuvNv12P010 |
        native_dpu::kCap10BitL10r |
        native_dpu::kCapUbwcDirect |
        native_dpu::kCapUbwcCompanion |
        native_dpu::kCapFastFlip |
        native_dpu::kCapDynamicRefresh |
        native_dpu::kCapCursorPosition |
        native_dpu::kCapOpaqueRgbBase |
        native_dpu::kCapWakeCounters |
        native_dpu::kCapDedicatedCursor |
        native_dpu::kCapVideoCpuStore,
    "sm8475-dpu81-yudi",
    nullptr, // bound to heap-allocated BackendState on probe/ops lookup
    dpu81Start,
    dpu81Stop,
    dpu81CanScanout,
    dpu81Present,
    dpu81Blank,
    dpu81PollLatched,
    nullptr,
    dpu81ScanoutBusy,
    dpu81ScanoutReleased,
    dpu81ActiveScanoutKeys,
    dpu81SetRefreshRate,
    dpu81GetRefreshRate,
    nullptr,
    dpu81PresentWithBackground,
    dpu81FrameCounter,
    dpu81ReserveScanout,
    native_dpu::kDefaultSlotMaskMultiDpSafe,
    native_dpu::kMaxLayers,
};

} // namespace

extern "C" {

// [0] registered, [1] presents, [2] fastFlips, [3] fullPrograms, [4] latches,
// [5] hbb, [6] ubwcErrorEvents, [7] multiLayerFlips, [8] reserved,
// [9] cursorFast, [10] sharedCursorDesktop, [11] videoFrames, [12] videoMotionReuse,
// [13] wakeFrames, [14] mmioGuardDrops, [15] underlayFrames
volatile int32_t yudi_dpu81_stats[16];
// [0] ready, [1] decVer, [2] mdss144, [3] ctrl2, [4] pred,
// [5] ubwcFlips, [6] uerrEvents, [7] lastErr, [8] regEntries, [9] hbb
volatile uint32_t yudi_dpu81_ubwc_diag[10];
// [0] mode, [1] applies, [2] fails, [3] broken, [4] enMask, [5] correctionQ16,
// [6] fnMask, [7..15] last DSPP0 readback words +0x10..+0x30
volatile uint32_t yudi_dpu81_pcc_diag[16];
volatile int32_t native_dpu9_ubwc_mode = 0;

void yudiDpu81SyncDiag(void) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st) return;
    yudi_dpu81_stats[1]  = int32_t(st->presents);
    yudi_dpu81_stats[2]  = int32_t(st->fastFlips);
    yudi_dpu81_stats[3]  = int32_t(st->fullPrograms);
    yudi_dpu81_stats[4]  = int32_t(st->latches);
    yudi_dpu81_stats[5]  = int32_t(st->hbb);
    yudi_dpu81_stats[6]  = int32_t(st->ubwcErrorEvents);
    yudi_dpu81_stats[7]  = int32_t(st->multiLayerFlips);
    yudi_dpu81_stats[9]  = int32_t(st->cursorFast);
    yudi_dpu81_stats[10] = int32_t(st->sharedCursorDesktop);
    yudi_dpu81_stats[11] = int32_t(st->videoFrames);
    yudi_dpu81_stats[12] = int32_t(st->videoMotionReuse);
    yudi_dpu81_stats[13] = int32_t(st->wakeFrames);
    yudi_dpu81_stats[14] = int32_t(st->mmioGuardDrops);
    yudi_dpu81_stats[15] = int32_t(st->underlayFrames);

    yudi_dpu81_ubwc_diag[0] = st->ubwcReady ? 1u : 0u;
    yudi_dpu81_ubwc_diag[1] = st->ubwcDecVer;
    yudi_dpu81_ubwc_diag[2] = st->ubwcMdss144;
    yudi_dpu81_ubwc_diag[3] = st->ubwcCtrl2;
    yudi_dpu81_ubwc_diag[4] = st->ubwcPred;
    yudi_dpu81_ubwc_diag[5] = st->ubwcFlips;
    yudi_dpu81_ubwc_diag[6] = st->ubwcErrorEvents;
    yudi_dpu81_ubwc_diag[7] = st->ubwcLastErrMask;
    yudi_dpu81_ubwc_diag[8] = __atomic_load_n(&st->ubwcEntryCount, __ATOMIC_RELAXED);
    yudi_dpu81_ubwc_diag[9] = st->hbb;

    uint32_t enMask = 0u;
    for (unsigned d = 0; d < yudi_pcc::kDsppCount; ++d) {
        if (((st->lastPcc.dspps >> d) & 1u) && st->lastPcc.dspp[d].enabled) {
            enMask |= (1u << d);
        }
    }
    yudi_dpu81_pcc_diag[0] = st->pccMode;
    yudi_dpu81_pcc_diag[1] = st->pccApplies;
    yudi_dpu81_pcc_diag[2] = st->pccFailCount;
    yudi_dpu81_pcc_diag[3] = st->pccBroken ? 1u : 0u;
    yudi_dpu81_pcc_diag[4] = enMask;
    yudi_dpu81_pcc_diag[5] = st->nightShift.correction();
    yudi_dpu81_pcc_diag[6] = st->pccState.functions();
    for (unsigned k = 0; k < 9u; ++k) yudi_dpu81_pcc_diag[7u + k] = st->pccReadback[k];
}

int yudi_dpu81_set_night_shift_matrix(const uint64_t raw[9]) {
    constexpr int kOk = 0;
    constexpr int kBadArg = -536870206;
    constexpr int kUnsup = -536870201;
    if (!raw) return kBadArg;
    auto *st = ensureState();
    if (!st) return kUnsup;
    hwLock();
    if (st->pccMode == 0u || st->pccBroken) {
        hwUnlock();
        return kUnsup;
    }
    const auto res = st->nightShift.setMatrix(raw);
    if (res == yudi_pcc::NightShift::Input::invalid) {
        hwUnlock();
        return kBadArg;
    }
    if (res == yudi_pcc::NightShift::Input::blank) {
        hwUnlock();
        return kOk;
    }
    st->pccDirty = true;
    {
        DpuMmioGuard mmio;
        if (mmio.entered()) {
            (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/false);
        } else {
            ++st->mmioGuardDrops;
        }
    }
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

int yudi_dpu81_set_brightness_correction(uint32_t scale_q16) {
    constexpr int kOk = 0;
    constexpr int kUnsup = -536870201;
    auto *st = ensureState();
    if (!st) return kUnsup;
    hwLock();
    if (st->pccMode == 0u || st->pccBroken) {
        hwUnlock();
        return kUnsup;
    }
    st->nightShift.setCorrection(scale_q16);
    st->pccDirty = true;
    {
        DpuMmioGuard mmio;
        if (mmio.entered()) {
            (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/false);
        } else {
            ++st->mmioGuardDrops;
        }
    }
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

int yudi_dpu81_set_swap_color_matrix(const void *matrix_abi2, uint32_t function, uint32_t arg) {
    constexpr int kOk = 0;
    constexpr int kBadArg = -536870206;
    constexpr int kUnsup = -536870201;
    auto *st = ensureState();
    if (!st) return kUnsup;
    hwLock();
    const bool hasPcc = (st->pccMode >= 1u && !st->pccBroken);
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
    st->pccState.setMatrix(function, decoded.m);
    st->pccDirty = true;
    {
        DpuMmioGuard mmio;
        if (mmio.entered()) {
            (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/false);
        } else {
            ++st->mmioGuardDrops;
        }
    }
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

int yudi_dpu81_set_gamma_table(const void *table, uint32_t byte_len) {
    constexpr int kOk = 0;
    constexpr int kBadArg = -536870206;
    constexpr int kUnsup = -536870201;
    auto *st = ensureState();
    if (!st) return kUnsup;
    hwLock();
    if (st->pccMode < 2u || st->pccBroken) {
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
    st->pccState.setGamma(fit.m);
    st->pccDirty = true;
    {
        DpuMmioGuard mmio;
        if (mmio.entered()) {
            (void)dpu81ApplyPccLocked(*st, /*forceReplay=*/false);
        } else {
            ++st->mmioGuardDrops;
        }
    }
    yudiDpu81SyncDiag();
    hwUnlock();
    return kOk;
}

uint64_t native_dpu_wake_counters(const NativeDpuBackendOps *ops) {
    return ops == &gYudiDpu81Ops ? dpu81FrameCounters(ops->context) : 0ull;
}

void sheng_dpu9_kick_deferred_stop(void) {
    const uint64_t ep = __atomic_load_n(&gDeferredStopEpochAtom, __ATOMIC_ACQUIRE);
    if (ep == 0u) return;
    __atomic_add_fetch(&gDeferredStopKickSeq, 1u, __ATOMIC_RELEASE);
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st) return;
    if (st->io.scheduleDeferredStop) {
        st->io.scheduleDeferredStop(st->io.cookie, ep, 0u);
    }
#ifndef YUDI_DPU81_HOST_TEST
    else {
        kScheduleDeferredStop(nullptr, ep, 0u);
    }
#endif
}

bool native_dpu_ubwc_ready(void) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    return st ? __atomic_load_n(&st->ubwcReady, __ATOMIC_ACQUIRE) : false;
}

uint32_t native_dpu_ubwc_hbb(void) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    const uint32_t hbb = st ? __atomic_load_n(&st->hbb, __ATOMIC_ACQUIRE) : 0u;
    return (hbb >= 13u && hbb <= 20u) ? hbb : kUbwcDefaultHbb;
}

bool native_adreno_dpu_ubwc_ready(void) {
    return native_dpu_ubwc_ready();
}

void native_dpu_set_scanout_slot(unsigned slot, uint64_t physical) {
    auto *st = ensureState();
    if (st && slot < kScanoutMaxSlots) {
        __atomic_store_n(&st->scanoutSlotPa[slot], physical, __ATOMIC_RELEASE);
    }
}

bool native_adreno_is_dpu_scanout_surface(uint64_t first_pa) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !first_pa) return false;
    for (unsigned i = 0; i < kScanoutMaxSlots; ++i) {
        if (__atomic_load_n(&st->scanoutSlotPa[i], __ATOMIC_ACQUIRE) == first_pa) return true;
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
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !first_pa) return;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return;
#endif
    ubwcLock();
    for (auto &e : st->ubwcEntries) {
        if (e.physical == first_pa && !e.compDesc && e.users) {
            if (!--e.users) {
                e = {};
                if (st->ubwcEntryCount) --st->ubwcEntryCount;
            }
            break;
        }
    }
    ubwcUnlock();
    yudiDpu81SyncDiag();
}

void native_adreno_clear_ubwc_by_companion(void *companion_desc) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !companion_desc) return;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return;
#endif
    bool found = false;
    ubwcLock();
    for (auto &e : st->ubwcEntries) {
        if (e.compDesc == companion_desc) {
            e = {};
            if (st->ubwcEntryCount) --st->ubwcEntryCount;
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

void native_adreno_clear_ubwc_by_anchor(uint64_t anchor_pa) {
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !anchor_pa) return;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return;
#endif
    void *releasedComp = nullptr;
    ubwcLock();
    for (auto &e : st->ubwcEntries) {
        if (e.physical == anchor_pa) {
            releasedComp = e.compDesc;
            e = {};
            if (st->ubwcEntryCount) --st->ubwcEntryCount;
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
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !anchor_pa) return false;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return false;
#endif
    bool found = false;
    uint32_t total = 0u, off = 0u, pitch = 0u, flag = 0u;
    ubwcLock();
    for (const auto &e : st->ubwcEntries) {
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
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !anchor_pa) return false;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return false;
#endif
    bool found = false;
    void *comp = nullptr;
    uint32_t total = 0u, off = 0u, pitch = 0u, flag = 0u;
    ubwcLock();
    for (const auto &e : st->ubwcEntries) {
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
    auto *st = __atomic_load_n(&gState, __ATOMIC_ACQUIRE);
    if (!st || !anchor_pa) return !cur_active;
#ifndef YUDI_DPU81_HOST_TEST
    if (!gUbwcLock) return !cur_active;
#endif
    bool found = false;
    const void *cur = nullptr;
    ubwcLock();
    for (const auto &e : st->ubwcEntries) {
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
    auto *st = ensureState();
    if (!st) {
        yudi_dpu81_stats[0] = -3;
        return;
    }
    gYudiDpu81Ops.context = st;

    unsigned pccMode = 1u;
    if (PE_parse_boot_argn("dpu-pcc", &pccMode, sizeof(pccMode))) {
        st->pccMode = (pccMode <= 2u) ? pccMode : 1u;
    } else {
        st->pccMode = 1u;
    }
    unsigned pccEncode = 1u;
    if (PE_parse_boot_argn("dpu-pcc-encode", &pccEncode, sizeof(pccEncode))) {
        st->pccEncode = (pccEncode != 0u);
    } else {
        st->pccEncode = true;
    }
    unsigned pccNeg = 1u;
    if (PE_parse_boot_argn("dpu-pcc-negative", &pccNeg, sizeof(pccNeg))) {
        st->pccNegative = (pccNeg != 0u);
    } else {
        st->pccNegative = true;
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
    auto *st = ensureState();
    if (!st) return false;
    hwLock();
    if (!acquire) {
        __atomic_store_n(&st->externalPipesReserved, false, __ATOMIC_RELEASE);
        st->hasLayout = false;
        hwUnlock();
        return true;
    }

    __atomic_store_n(&st->externalPipesReserved, true, __ATOMIC_RELEASE);
    constexpr uint32_t extPipeBits = (1u << 6) | (1u << 7);
    auto buildTrimmed = [](const FramePlan &src) -> FramePlan {
        FramePlan trimmed{};
        trimmed.opaqueRgbBase = src.opaqueRgbBase;
        trimmed.baseOpaque = src.baseOpaque;
        trimmed.underlay = src.underlay;
        uint8_t maxOrder = 0u;
        for (unsigned i = 0; i < src.count; ++i) {
            const auto &it = src.items[i];
            if (it.pipe < 6u) {
                trimmed.items[trimmed.count++] = it;
                trimmed.pipeMask |= (1u << it.pipe);
                if (it.orderIdx + 1u > maxOrder) maxOrder = uint8_t(it.orderIdx + 1u);
            }
        }
        trimmed.activeLayerCount = maxOrder;
        return trimmed;
    };
    if (st->started && st->io.rdMdp && st->io.wrMdp) {
        DpuClocksMmioGuard mmio;
        if (!mmio.entered()) {
            ++st->mmioGuardDrops;
            st->lastPlan = buildTrimmed(st->lastPlan);
            st->usedPipeMask &= ~extPipeBits;
            st->ubwcPipeMask &= ~extPipeBits;
            st->cpPipeMask &= ~extPipeBits;
            st->hasLayout = false;
            yudiDpu81SyncDiag();
            hwUnlock();
            return true;
        }
        const uint32_t extFetchBits = pipeFetchActiveBit(6u) | pipeFetchActiveBit(7u);
        const uint32_t liveFetch = st->io.rdMdp(st->io.cookie, kCtl0Base + kCtlFetchPipeActive);
        bool hadExtInPlan = false;
        for (unsigned i = 0; i < st->lastPlan.count; ++i) {
            if (st->lastPlan.items[i].pipe >= 6u) {
                hadExtInPlan = true;
                break;
            }
        }
        if (hadExtInPlan || (liveFetch & extFetchBits) != 0u || (st->usedPipeMask & extPipeBits) != 0u) {
            const FramePlan prevPlan = st->lastPlan;
            const uint32_t prevPendingFlush = st->pendingFlushMask;
            const uint32_t prevUsedPipeMask = st->usedPipeMask;
            const uint32_t prevUbwcPipeMask = st->ubwcPipeMask;
            const uint32_t prevCpPipeMask = st->cpPipeMask;

            const FramePlan trimmed = buildTrimmed(prevPlan);

            uint32_t extraFlush = 0u;
            cleanupRemovedPipes(*st, trimmed.pipeMask, extraFlush);
            const uint32_t detachFlush = kCtlFlushLm01 | pipeCtlFlushBit(6u) | pipeCtlFlushBit(7u);
            programMixersAndCtl0(*st, trimmed, st->appliedBg, st->blanked, extraFlush | detachFlush, false);

            const bool intf1Active = (st->io.rdMdp(st->io.cookie, kIntf1Base + kIntfTimingEn) & 1u) != 0u;
            mmio.release();
            if (!intf1Active) {
                // Clamshell / internal panel standby: INTF_1 timing engine is off so CTL_0 has no live VSync.
                // DMA2/3 layer/fetch bits are already cleared; succeed immediately without blocking.
                st->lastPlan = trimmed;
                st->hasLayout = false;
                st->usedPipeMask = trimmed.pipeMask & ~extPipeBits;
                st->ubwcPipeMask &= ~extPipeBits;
                st->cpPipeMask &= ~extPipeBits;
                st->pendingFlushMask = prevPendingFlush & ~detachFlush;
                yudiDpu81SyncDiag();
                hwUnlock();
                return true;
            }

            bool latched = false;
            for (unsigned tries = 0; tries < 50u; ++tries) {
                {
                    DpuClocksMmioGuard pollMmio;
                    if (!pollMmio.entered()) {
                        // Clocks gated mid-wait: internal panel entered standby, DMA2/3 detached.
                        latched = true;
                        break;
                    }
                    const uint32_t pending = st->io.rdMdp(st->io.cookie, kCtl0Base + kCtlFlush);
                    if ((pending & detachFlush) == 0u) {
                        latched = true;
                        break;
                    }
                }
                if (tries + 1u < 50u && st->io.sleepMs) {
                    st->io.sleepMs(st->io.cookie, 1u);
                }
            }
            if (!latched) {
                // Fail-closed: restore consistent software state before releasing lock;
                // force full reprogram on next present (hasLayout = false).
                st->lastPlan = prevPlan;
                st->hasLayout = false;
                st->pendingFlushMask = prevPendingFlush;
                st->usedPipeMask = prevUsedPipeMask;
                st->ubwcPipeMask = prevUbwcPipeMask;
                st->cpPipeMask = prevCpPipeMask;
                __atomic_store_n(&st->externalPipesReserved, false, __ATOMIC_RELEASE);
                yudiDpu81SyncDiag();
                hwUnlock();
                return false;
            }
            st->lastPlan = trimmed;
            st->hasLayout = false;
            st->usedPipeMask = trimmed.pipeMask & ~extPipeBits;
            st->ubwcPipeMask &= ~extPipeBits;
            st->cpPipeMask &= ~extPipeBits;
            st->pendingFlushMask = prevPendingFlush & ~detachFlush;
            yudiDpu81SyncDiag();
        } else {
            st->usedPipeMask &= ~extPipeBits;
            st->ubwcPipeMask &= ~extPipeBits;
            st->cpPipeMask &= ~extPipeBits;
        }
    } else {
        st->lastPlan = buildTrimmed(st->lastPlan);
        st->usedPipeMask &= ~extPipeBits;
        st->ubwcPipeMask &= ~extPipeBits;
        st->cpPipeMask &= ~extPipeBits;
        st->hasLayout = false;
    }
    hwUnlock();
    return true;
}

const NativeDpuBackendOps *yudi_dpu81_backend_ops(void) {
    gYudiDpu81Ops.context = ensureState();
    return &gYudiDpu81Ops;
}

} // extern "C"
