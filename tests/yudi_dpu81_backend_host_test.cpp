// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test for package/YudiDpu81Backend.cpp (SM8475 DPU 8.1 4-Layer + CursorPlane + UBWC 4.0).
#define YUDI_DPU81_HOST_TEST 1

#include <assert.h>
#include <cmath>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../package/YudiDpu81Backend.cpp"

namespace {

struct MockMmio {
    uint32_t mdss[0x400 / 4] = {};
    uint32_t mdp[0x83000 / 4] = {};
    bool rejectMdssWrite = false;
    uint32_t ctlFlushAutoClear = 0; // if >0, decrements on CTL_0 FLUSH read and clears at 0
    uint32_t ctlFlushReads = 0;
    bool corruptPccWrite = false;
    uint32_t dsppWrites = 0;
    uint32_t ctlFlushWrites = 0;
    uint64_t ticks = 1000;
    uint32_t barriers = 0;
};

uint32_t mRdMdss(void *c, uint32_t off) {
    auto *m = static_cast<MockMmio *>(c);
    assert(off < sizeof(m->mdss) && (off & 3u) == 0u);
    return m->mdss[off / 4u];
}
void mWrMdss(void *c, uint32_t off, uint32_t v) {
    auto *m = static_cast<MockMmio *>(c);
    assert(off < sizeof(m->mdss) && (off & 3u) == 0u);
    if (!m->rejectMdssWrite) m->mdss[off / 4u] = v;
}
uint32_t mRdMdp(void *c, uint32_t off) {
    auto *m = static_cast<MockMmio *>(c);
    assert(off < sizeof(m->mdp) && (off & 3u) == 0u);
    if (off == kCtl0Base + kCtlFlush) {
        ++m->ctlFlushReads;
        if (m->ctlFlushAutoClear > 0u) {
            --m->ctlFlushAutoClear;
            if (m->ctlFlushAutoClear == 0u) m->mdp[off / 4u] = 0u;
        }
    }
    return m->mdp[off / 4u];
}
void mWrMdp(void *c, uint32_t off, uint32_t v) {
    auto *m = static_cast<MockMmio *>(c);
    assert(off < sizeof(m->mdp) && (off & 3u) == 0u);
    for (unsigned p = 0; p < kPipeCount; ++p) {
        if (off == kPipeBases[p] + kSsppUbwcErrorStatus && (v & kUbwcErrClearBit)) {
            m->mdp[off / 4u] = 0u;
            return;
        }
    }
    if (off >= yudi_pcc::kDsppBases[0] && off < yudi_pcc::kDsppBases[1] + 0x2000u) {
        ++m->dsppWrites;
        if (m->corruptPccWrite && off == yudi_pcc::pccReg(0u, 0x10u)) {
            m->mdp[off / 4u] = v ^ 0x1234u;
            return;
        }
    }
    if (off == kCtl0Base + kCtlFlush) ++m->ctlFlushWrites;
    m->mdp[off / 4u] = v;
}
uint64_t mNow(void *c) { return ++static_cast<MockMmio *>(c)->ticks; }
void mBarrier(void *c) { ++static_cast<MockMmio *>(c)->barriers; }

void resetGlobal(MockMmio &mmio) {
    gDpu81 = Dpu81State{};
    gDpu81.io = {&mmio, mRdMdss, mWrMdss, mRdMdp, mWrMdp, mNow, mBarrier};
    gHostPanelOff = 0u;
    gHostStandbyMmioReady = true;
    memset(gUbwcEntries, 0, sizeof(gUbwcEntries));
    memset(gScanoutSlotPa, 0, sizeof(gScanoutSlotPa));
    gUbwcEntryCount = 0u;
}

uint64_t s3132(double v) {
    return uint64_t(int64_t(std::llround(v * double(1ull << 32))));
}

void testDpu81PccCalibration(const NativeDpuBackendOps *ops) {
    using namespace yudi_pcc;

    // A1. Pure math: near-unity Bradford ramp, grayscale + warm white point
    Matrix tinyOff{{{kOne - fromMilli(3) - fromMilli(1), fromMilli(3), fromMilli(1)},
                    {0, fromMilli(992), 0},
                    {0, -fromMilli(1), fromMilli(986)}}};
    const Matrix tinyEnc = encode(tinyOff);
    assert(tinyEnc.m[0][1] == fromMilli(3));
    assert(tinyEnc.m[0][0] + tinyEnc.m[0][1] + tinyEnc.m[0][2] == kOne);

    const Matrix gray{{{fromMilli(213), fromMilli(715), fromMilli(72)},
                       {fromMilli(213), fromMilli(715), fromMilli(72)},
                       {fromMilli(213), fromMilli(715), fromMilli(72)}}};
    assert(same(encode(gray), gray));
    const Matrix warmGray = multiply(diagonal(kOne, fromMilli(700), fromMilli(400)), gray);
    const Matrix warmGrayEnc = encode(warmGray);
    assert(std::abs((warmGrayEnc.m[0][0] + warmGrayEnc.m[0][1] + warmGrayEnc.m[0][2]) - kOne) <= 2);
    assert(std::abs((warmGrayEnc.m[1][0] + warmGrayEnc.m[1][1] + warmGrayEnc.m[1][2]) - encodeGain(fromMilli(700))) <= 2);
    assert(std::abs((warmGrayEnc.m[2][0] + warmGrayEnc.m[2][1] + warmGrayEnc.m[2][2]) - encodeGain(fromMilli(400))) <= 2);
    for (unsigned c = 0; c < 3; ++c) {
        assert(std::abs(milli(warmGrayEnc.m[1][c]) - int32_t(std::lround(milli(gray.m[1][c]) * std::pow(0.7, 1.0 / 2.2)))) <= 1);
        assert(std::abs(milli(warmGrayEnc.m[2][c]) - int32_t(std::lround(milli(gray.m[2][c]) * std::pow(0.4, 1.0 / 2.2)))) <= 1);
    }

    // A2. Boot DPU 8.1 with PCC disabled at boot (PCC_EN=0, clean zero offsets)
    MockMmio mmio;
    mmio.mdss[kMdssUbwcDecHwVer / 4u] = 0x40000000u;
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf2Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf1Base + kIntfFrameCount) / 4u] = 100u;
    mmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] = 100u;
    resetGlobal(mmio);
    assert(ops->start(ops->context, 2880u, 1800u, 120u));
    assert(gDpu81.pccBaseCaptured && !gDpu81.pccBroken);

    // A3. #821 exact register word proofs (firstWords & strongerWords) on both DSPP0 & DSPP1
    const uint64_t first[9] = {
        0x00000000e93fd100ull, 0x00000000135c95a0ull, 0x0000000003639998ull,
        0xffffffffff149e71ull, 0x00000000d906a900ull, 0x0000000000719d4full,
        0xfffffffffe28c2caull, 0xfffffffff94e0000ull, 0x00000000b7520000ull,
    };
    const uint64_t stronger[9] = {
        0x00000000a6920000ull, 0x000000004fb20000ull, 0x0000000009bc0000ull,
        0xfffffffffc2a0000ull, 0x0000000061aa0000ull, 0x0000000000ce0000ull,
        0xfffffffffb600000ull, 0xfffffffff1860000ull, 0x00000000224a0000ull,
    };
    const uint32_t firstWords[9] = {
        0x074a0u, 0x3ff7fu, 0x3fedeu, 0x009afu, 0x076e3u, 0x3fbe0u, 0x001b2u, 0x0003fu, 0x070dfu,
    };
    const uint32_t strongerWords[9] = {
        0x05349u, 0x3fcb3u, 0x3f534u, 0x027d9u, 0x05409u, 0x3de37u, 0x004deu, 0x000b2u, 0x05007u,
    };
    const uint64_t unity[9] = {1ull << 32, 0, 0, 0, 1ull << 32, 0, 0, 0, 1ull << 32};
    const uint64_t blank[9] = {};

    assert(yudi_dpu81_set_night_shift_matrix(first) == 0);
    for (unsigned d = 0; d < kDsppCount; ++d) {
        assert((mmio.mdp[pccReg(d, kPccOpMode) / 4u] & kPccEn) == kPccEn);
        assert(mmio.mdp[(kCtl0Base + kCtlDspp0Flush + 4u * d) / 4u] == kDsppFlushPcc);
        for (unsigned k = 0; k < 9u; ++k) {
            assert((mmio.mdp[pccReg(d, 0x10u + 4u * k) / 4u] & kPccWordMask) == firstWords[k]);
        }
    }
    for (unsigned k = 0; k < 9u; ++k) assert(yudi_dpu81_pcc_diag[7u + k] == firstWords[k]);

    assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
    for (unsigned d = 0; d < kDsppCount; ++d) {
        for (unsigned k = 0; k < 9u; ++k) {
            assert((mmio.mdp[pccReg(d, 0x10u + 4u * k) / 4u] & kPccWordMask) == strongerWords[k]);
        }
    }

    // A4. Out-of-range S31.32 rejected without mutating active state; all-zero blanking preserves state
    const uint64_t outOfRange[9] = {s3132(-4.5), 0, 0, 0, s3132(1.0), 0, 0, 0, s3132(1.0)};
    assert(yudi_dpu81_set_night_shift_matrix(outOfRange) == -536870206);
    assert((mmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);
    assert(yudi_dpu81_set_night_shift_matrix(blank) == 0);
    assert((mmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);

    // A5. setBrightnessCorrection scales active matrix; identity resets correction & restores boot PCC_EN=0
    assert(yudi_dpu81_set_brightness_correction(uint32_t(kOne / 2)) == 0);
    assert(yudi_dpu81_pcc_diag[5] == uint32_t(kOne / 2));
    assert((mmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) != strongerWords[0]);
    assert(yudi_dpu81_set_night_shift_matrix(unity) == 0);
    assert(yudi_dpu81_pcc_diag[5] == uint32_t(kOne));
    assert((mmio.mdp[pccReg(0u, kPccOpMode) / 4u] & kPccEn) == 0u);
    assert((mmio.mdp[pccReg(1u, kPccOpMode) / 4u] & kPccEn) == 0u);

    // A6. 120-byte ABI-2 swapSetColorMatrix offset rejection & valid matrix acceptance
    uint8_t abi2[120] = {};
    memcpy(abi2 + 24, first, sizeof(first));
    abi2[0] = 1u; // non-zero pre_offset -> unsupported
    assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == -536870201);
    abi2[0] = 0u;
    abi2[96] = 1u; // non-zero post_offset -> unsupported
    assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == -536870201);
    abi2[96] = 0u;
    assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == 0);
    assert(yudi_dpu81_pcc_diag[6] == 1u);
    assert((mmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == firstWords[0]);
    // Clear slot 0 back to identity
    memcpy(abi2 + 24, unity, sizeof(unity));
    assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == 0);
    assert(yudi_dpu81_pcc_diag[6] == 0u);
    assert((mmio.mdp[pccReg(0u, kPccOpMode) / 4u] & kPccEn) == 0u);

    // A7. Standby / panel-off & standby_mmio_ready=false zero-MMIO deferral + wake replay
    gHostPanelOff = 1u;
    const uint32_t dsppBefore = mmio.dsppWrites;
    const uint32_t flushBefore = mmio.ctlFlushWrites;
    assert(yudi_dpu81_set_night_shift_matrix(first) == 0);
    assert(mmio.dsppWrites == dsppBefore);
    assert(mmio.ctlFlushWrites == flushBefore);
    assert(gDpu81.pccDirty);
    // Also verify standby_mmio_ready=false with panel_off=0 still defers with zero MMIO writes
    gHostPanelOff = 0u;
    gHostStandbyMmioReady = false;
    assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
    assert(mmio.dsppWrites == dsppBefore);
    assert(mmio.ctlFlushWrites == flushBefore);
    assert(gDpu81.pccDirty);
    // Wake + blank(false) replays deferred PCC
    gHostStandbyMmioReady = true;
    assert(ops->blank(ops->context, false));
    assert(!gDpu81.pccDirty);
    assert((mmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);
    assert((mmio.mdp[pccReg(1u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);

    // A7b. GammaTable fit (dpu-pcc=1 rejects, dpu-pcc=2 fits scaled linear ramps & applies)
    uint32_t gammaTbl[kGammaWords] = {};
    for (unsigned k = 0; k < kGammaEntries; ++k) {
        gammaTbl[1u + k] = k * 256u;                          // R = 1.0
        gammaTbl[1u + kGammaChannelWords + k] = k * 192u;     // G = 0.75
        gammaTbl[1u + 2u * kGammaChannelWords + k] = k * 128u;// B = 0.50
    }
    assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == -536870201);
    gDpu81.pccMode = 2u;
    assert(yudi_dpu81_set_night_shift_matrix(unity) == 0);
    assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == 0);
    assert((mmio.mdp[pccReg(0u, kPccCoef[0][0]) / 4u] & kPccWordMask) == 0x8000u);
    assert((mmio.mdp[pccReg(0u, kPccCoef[1][1]) / 4u] & kPccWordMask) == 0x6000u);
    assert((mmio.mdp[pccReg(0u, kPccCoef[2][2]) / 4u] & kPccWordMask) == 0x4000u);
    // Restore neutral gamma & mode=1
    for (unsigned k = 0; k < kGammaEntries; ++k) {
        gammaTbl[1u + k] = k * 256u;
        gammaTbl[1u + kGammaChannelWords + k] = k * 256u;
        gammaTbl[1u + 2u * kGammaChannelWords + k] = k * 256u;
    }
    assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == 0);
    assert((mmio.mdp[pccReg(0u, kPccOpMode) / 4u] & kPccEn) == 0u);
    gDpu81.pccMode = 1u;

    // A8. Interleaved present + setMatrix + pollLatched: pendingFlushMask MUST NEVER include kCtlFlushDspp
    native_dpu::LayerDesc layer{};
    layer.active = true;
    layer.format = native_dpu::kFmtBgra8;
    layer.stride = 0x2d00u;
    layer.iova = 0x14000000u;
    layer.geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
    assert(ops->presentWithBackground(ops->context, &layer, 1u, 0xff000000u, false, nullptr));
    const uint32_t savedMask = gDpu81.pendingFlushMask;
    assert(savedMask != 0u && (savedMask & kCtlFlushDspp) == 0u);
    assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
    assert(gDpu81.pendingFlushMask == savedMask);
    assert((mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] & kCtlFlushDspp) != 0u);
    // Even if hardware hasn't cleared kCtlFlushDspp yet, clearing pipe/LM bits lets pollLatched succeed!
    mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] = kCtlFlushDspp;
    assert(ops->pollLatched(ops->context, nullptr));
    assert(gDpu81.pendingFlushMask == 0u);

    // A9. Corrupt readback triggers rollback and 3-strike pccBroken lockout
    mmio.corruptPccWrite = true;
    const uint32_t prevApplies = gDpu81.pccApplies;
    for (unsigned strike = 1u; strike <= 3u; ++strike) {
        const uint64_t *m = (strike & 1u) ? first : unity;
        assert(yudi_dpu81_set_night_shift_matrix(m) == 0);
        assert(gDpu81.pccFailCount == strike);
        assert(gDpu81.pccApplies == prevApplies);
    }
    assert(gDpu81.pccBroken && yudi_dpu81_pcc_diag[3] == 1u);
    assert(yudi_dpu81_set_night_shift_matrix(first) == -536870201);
    mmio.corruptPccWrite = false;
}

} // namespace

int main() {
    const NativeDpuBackendOps *ops = yudi_dpu81_backend_ops();
    assert(nativeDpuBackendOpsValid(ops));
    assert(nativeDpuBackendHasV2(ops));
    assert(nativeDpuBackendDefaultLayers(ops) == 1u);
    assert((ops->capabilities & native_dpu::kCapMultiLayer) != 0u);
    assert((ops->capabilities & native_dpu::kCapDefaultMultiLayer) == 0u);
    assert(nativeDpuBackendSlotMask(ops, true) == native_dpu::kDefaultSlotMaskMultiDpSafe);
    assert(strcmp(ops->name, "sm8475-dpu81-yudi") == 0);

    // 1. MDSS UBWC 4.0 start + QoS on all 8 pipes + LM_OP_MODE preservation
    //    + BGRX bootloader VIG0 (0x236ff) auto-upgraded to ALPHA_ENABLE (0x237ff)
    //    + INTF_1 & INTF_2 timing enable + frame counter
    MockMmio mmio;
    mmio.mdss[kMdssUbwcDecHwVer / 4u] = 0x40000000u;
    mmio.mdp[(kPipeBases[0] + kSsppSrcFormat) / 4u] = 0x000236ffu; // BGRX without ALPHA_ENABLE
    mmio.mdp[(kPipeBases[0] + kSsppSrcUnpackPat) / 4u] = 0x03020001u;
    mmio.mdp[(kPipeBases[0] + kSsppSrcOpMode) / 4u] = (1u << 10) | kMdpOpFlipLr; // VIG-only + flip bit
    mmio.mdp[(kPipeBases[0] + kSsppFetchConfig) / 4u] = 0x000c0087u; // HBB bits set -> must mask off for linear
    mmio.mdp[(kLmBases[1] + kLmOpMode) / 4u] = (1u << 31); // SPLIT_LEFT_RIGHT
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf2Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf1Base + kIntfFrameCount) / 4u] = 420u;
    mmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] = 421u;
    resetGlobal(mmio);

    assert(ops->start(ops->context, 2880u, 1800u, 120u));
    assert(native_dpu_ubwc_ready());
    assert(gDpu81.bootBgraFmt == 0x000237ffu); // ALPHA_ENABLE enforced!
    assert(gDpu81.bootFetchCfg == 0x00000087u); // HBB masked off linear fetchCfg!
    assert(gDpu81.bootOpModeBase == (1u << 10)); // flip masked off!
    assert(mmio.mdss[kMdssUbwcStaticReg / 4u] == 0x103eu);
    assert(mmio.mdss[kMdssUbwcCtrl2Reg / 4u] == 2u);
    assert(mmio.mdss[kMdssUbwcPredModeReg / 4u] == 1u);
    // Hardware INTF_1/2 lagging frameCounter check
    assert(ops->frameCounter(ops->context) == 420u);
    mmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] = 419u;
    assert(ops->frameCounter(ops->context) == 419u);
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 0u;
    assert(ops->frameCounter(ops->context) == 0u);
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] = 421u;
    for (unsigned p = 0; p < kPipeCount; ++p) {
        assert(mmio.mdp[(kPipeBases[p] + kSsppDangerLut) / 4u] == 0x03ffffffu);
        assert(mmio.mdp[(kPipeBases[p] + kSsppCreqLut0) / 4u] == 0x77777777u);
    }
    // LM_BLEND0..2 initialized opaque (0x400)
    for (unsigned s = 0; s < 2u; ++s) {
        for (unsigned stg = 0; stg < 3u; ++stg) {
            assert(mmio.mdp[(kLmBases[s] + kLmBlendBase + stg * kLmBlendStride + kLmBlendOp) / 4u] == 0x00000400u);
        }
    }

    // 2. 2-Layer Present: UBWC 4.0 companion desktop (Layer 0 -> VIG0+VIG1 stage 5, first != anchorPa)
    //    + Split-straddling linear CursorPlane 64x64 at dx=1420, dy=500 (Layer 1 -> DMA0+DMA1 stage 6)
    native_dpu::LayerDesc layers[4]{};
    layers[0].active = true;
    layers[0].format = native_dpu::kFmtBgra8;
    layers[0].stride = 0x2d00u;
    layers[0].iova = 0x14000000u;
    layers[0].geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
    layers[0].ubwc = {true, 0x16000u, 0x2d00u, 0xc0u, 20918272u};
    layers[0].surface = {0x95000000ULL, 0x95800000ULL, 0x96000000ULL, 0x14000000u, 5107u, 1u, 0x90000000ULL};

    layers[1].active = true;
    layers[1].format = native_dpu::kFmtBgra8;
    layers[1].stride = 256u;
    layers[1].iova = 0x16000000u;
    layers[1].geom = {0u, 0u, 64u, 64u, 1420u, 500u, 64u, 64u};
    layers[1].surface = {0x92000000ULL, 0x92001000ULL, 0x92003000ULL, 0x16000000u, 4u, 2u, 0x92000000ULL};

    assert(ops->canScanout(ops->context, layers, 2u));
    assert(ops->presentWithBackground(ops->context, layers, 2u, 0xff000000u, false, nullptr));
    assert(yudi_dpu81_stats[1] == 1 && yudi_dpu81_stats[7] == 1); // 1 multi-layer flip
    assert(ops->frameCounter(ops->context) == 420u);

    // v404 scanoutBusy scope check:
    //   - UBWC companion (first=0x95000000 != anchorPa=0x90000000) MUST be busy (both first & anchorPa)
    //   - Linear unscaled cursor (first == anchorPa == 0x92000000) MUST NOT be busy!
    assert(ops->scanoutBusy(ops->context, 0x95000000ULL));
    assert(ops->scanoutBusy(ops->context, 0x90000000ULL));
    assert(!ops->scanoutBusy(ops->context, 0x92000000ULL));

    // Check cursor split across DMA0 (pipe 4, LM0) and DMA1 (pipe 5, LM1),
    // AND verify DMA0/DMA1 did NOT inherit VIG0 opModeBase (1<<10), and have ALPHA_ENABLE format!
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrcSize) / 4u] == ((64u << 16) | 20u));
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrcXy) / 4u] == 0u);
    assert(mmio.mdp[(kPipeBases[4] + kSsppOutXy) / 4u] == ((500u << 16) | 1420u));
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrcOpMode) / 4u] == kMdpOpPeOverride);
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrcFormat) / 4u] == 0x000237ffu);
    assert(mmio.mdp[(kPipeBases[5] + kSsppSrcSize) / 4u] == ((64u << 16) | 44u));
    assert(mmio.mdp[(kPipeBases[5] + kSsppSrcXy) / 4u] == 20u);
    assert(mmio.mdp[(kPipeBases[5] + kSsppOutXy) / 4u] == ((500u << 16) | 0u));
    assert(mmio.mdp[(kPipeBases[5] + kSsppSrcOpMode) / 4u] == kMdpOpPeOverride);

    // Check LM0/LM1 blend ops: stage 5 (0x68) opaque 0x400, stage 6 (0x80) premultiplied alpha 0x600
    for (unsigned s = 0; s < 2u; ++s) {
        assert(mmio.mdp[(kLmBases[s] + 0x68u + kLmBlendOp) / 4u] == 0x00000400u);
        assert(mmio.mdp[(kLmBases[s] + 0x80u + kLmBlendOp) / 4u] == 0x00000600u);
    }
    // Check LM1 preserved SPLIT_LEFT_RIGHT bit 31
    assert((mmio.mdp[(kLmBases[1] + kLmOpMode) / 4u] & (1u << 31)) != 0u);
    // Check CTL_LAYER0 (BORDER_OUT | VIG0=5 | DMA0=6) & CTL_LAYER1 (BORDER_OUT | VIG1=5 | DMA1=6)
    assert(mmio.mdp[(kCtl0Base + kCtlLayer0) / 4u] == (kCtlMixerBorderOut | 5u | (6u << 18)));
    assert(mmio.mdp[(kCtl0Base + kCtlLayer0 + 4u) / 4u] == (kCtlMixerBorderOut | (5u << 3) | (6u << 21)));
    assert(mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] == ((1u << 16) | (1u << 17) | (1u << 0) | (1u << 1)));

    // 3. Fast-flip 2-layer (same geometry/layout, new cursor buffer address)
    mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] = 0u;
    assert(ops->pollLatched(ops->context, nullptr));
    layers[1].iova = 0x18000000u;
    assert(ops->presentWithBackground(ops->context, layers, 2u, 0xff000000u, true, nullptr));
    assert(yudi_dpu81_stats[2] == 1); // fastFlip
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrc0Addr) / 4u] == 0x18000000u);
    assert(mmio.mdp[(kPipeBases[5] + kSsppSrc0Addr) / 4u] == 0x18000000u);

    // 4. 4-Layer full composition (VIG0..3 + DMA0..3 = all 8 pipes)
    layers[2] = layers[1];
    layers[2].stride = 512u;
    layers[2].geom = {0u, 0u, 100u, 100u, 100u, 100u, 100u, 100u};
    layers[3] = layers[1];
    layers[3].stride = 512u;
    layers[3].geom = {0u, 0u, 100u, 100u, 2000u, 100u, 100u, 100u};
    assert(ops->canScanout(ops->context, layers, 4u));
    assert(ops->presentWithBackground(ops->context, layers, 4u, 0xff000000u, true, nullptr));
    // Layer 2 on left (VIG2=pipe 2, stage 7), Layer 3 on right (DMA3=pipe 7, stage 8 in CTL_LAYER_EXT1)
    assert(((mmio.mdp[(kCtl0Base + kCtlLayer0) / 4u] >> 6) & 7u) == 7u);
    assert(((mmio.mdp[(kCtl0Base + kCtlLayerExt1 + 4u) / 4u] >> 4) & 0xfu) == 8u);

    // 5. reserveScanout + UBW0 clear_ubwc_by_anchor + native_dpu_query_ubwc_surface
    native_dpu::SurfaceKey rk = {0x99000000ULL, 0, 0, 0x20000000u, 16u, 9u};
    ops->reserveScanout(ops->context, &rk, 1u);
    assert(ops->scanoutBusy(ops->context, 0x99000000ULL));
    ops->reserveScanout(ops->context, nullptr, 0u);
    assert(!ops->scanoutBusy(ops->context, 0x99000000ULL));

    int fakeComp = 7;
    assert(native_adreno_note_ubwc_companion(0x90000000ULL, &fakeComp, 20918272u, 0x16000u, 0x2d00u, 0xc0u));
    uint32_t qTot = 0, qOff = 0, qPitch = 0, qFlag = 0;
    assert(native_dpu_query_ubwc_surface(0x90000000ULL, &qTot, &qOff, &qPitch, &qFlag));
    assert(qTot == 20918272u && qOff == 0x16000u && qPitch == 0x2d00u && qFlag == 0xc0u);
    native_adreno_clear_ubwc_by_anchor(0x90000000ULL);
    assert(!native_dpu_query_ubwc_surface(0x90000000ULL, &qTot, &qOff, &qPitch, &qFlag));
    assert(native_dpu_ubwc_companion_matches(0x90000000ULL, nullptr, false));

    // 6. blank(true) clears busy & forces frameCounter==0, blank(false) restores frameCounter
    assert(ops->blank(ops->context, true));
    assert(ops->frameCounter(ops->context) == 0u);
    assert(!ops->scanoutBusy(ops->context, 0x95000000ULL));
    assert(ops->blank(ops->context, false));
    assert(ops->frameCounter(ops->context) == 420u);

    // 7. Live 4-layer CTL_0 -> External DP CTL_1 DMA2/3 pipe handover + QoS skip + 4-layer recovery
    native_dpu::LayerDesc fourLayers[4] = {};
    for (unsigned i = 0; i < 4u; ++i) {
        fourLayers[i].active = true;
        fourLayers[i].iova = 0x10000000u + i * 0x02000000u;
        fourLayers[i].stride = 2880u * 4u;
        fourLayers[i].format = native_dpu::kFmtBgra8;
        fourLayers[i].geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
        fourLayers[i].surface = {0x98000000ULL + i * 0x1000000ULL, 0x98100000ULL, 0x98200000ULL,
                                 fourLayers[i].iova, 5100u, i, 0x98000000ULL + i * 0x1000000ULL};
    }
    assert(ops->canScanout(ops->context, fourLayers, 4u));
    assert(ops->presentWithBackground(ops->context, fourLayers, 4u, 0xff000000u, false, nullptr));
    const uint32_t extFetchBits = pipeFetchActiveBit(6u) | pipeFetchActiveBit(7u);
    assert((mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == extFetchBits);

    // 7a. Fail-closed CTL_FLUSH timeout while INTF_1 active: acquire returns false and restores state cleanly.
    const uint32_t preTimeoutPlanCount = gDpu81.lastPlan.count;
    const uint32_t preTimeoutFlushMask = gDpu81.pendingFlushMask;
    mmio.ctlFlushAutoClear = 0u;
    assert(!yudi_dpu81_acquire_external_pipes(true));
    assert(!gDpu81.externalPipesReserved);
    assert(gDpu81.lastPlan.count == preTimeoutPlanCount);
    assert(gDpu81.pendingFlushMask == preTimeoutFlushMask);
    assert(ops->canScanout(ops->context, fourLayers, 4u));

    // 7a2. Clamshell / internal panel standby (INTF_1 timing engine off): acquire succeeds immediately without VSync wait!
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 0u;
    mmio.ctlFlushAutoClear = 0u;
    assert(yudi_dpu81_acquire_external_pipes(true));
    assert(gDpu81.externalPipesReserved);
    assert((mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == 0u);
    assert(yudi_dpu81_acquire_external_pipes(false));
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;

    // 7b. Successful handover: re-present 4 layers, then acquire external pipes with bounded CTL_FLUSH latch.
    assert(ops->presentWithBackground(ops->context, fourLayers, 4u, 0xff000000u, false, nullptr));
    assert((mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == extFetchBits);
    mmio.ctlFlushAutoClear = 3u;
    assert(yudi_dpu81_acquire_external_pipes(true));
    assert(gDpu81.externalPipesReserved);
    // DMA2/3 must be detached from CTL_0 FETCH_PIPE_ACTIVE!
    assert((mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == 0u);
    // Internal composition is capped at 3 layers (VIG0..3 + DMA0..1); 4-layer must be rejected!
    assert(!ops->canScanout(ops->context, fourLayers, 4u));
    assert(ops->canScanout(ops->context, fourLayers, 3u));
    assert(ops->presentWithBackground(ops->context, fourLayers, 3u, 0xff000000u, false, nullptr));
    assert((mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == 0u);

    // 7c. applySm8475AllPipesQos must NOT touch pipes 6..7 (DMA2/3) while external DP owns them!
    mmio.mdp[(kPipeBases[6] + kSsppDangerLut) / 4u] = 0xdeadbeefu;
    mmio.mdp[(kPipeBases[7] + kSsppDangerLut) / 4u] = 0xcafebabeu;
    applySm8475AllPipesQos(gDpu81);
    assert(mmio.mdp[(kPipeBases[6] + kSsppDangerLut) / 4u] == 0xdeadbeefu);
    assert(mmio.mdp[(kPipeBases[7] + kSsppDangerLut) / 4u] == 0xcafebabeu);

    // 7d. Release external pipes -> 4-layer internal composition and all-8-pipe QoS restored!
    assert(yudi_dpu81_acquire_external_pipes(false));
    assert(!gDpu81.externalPipesReserved);
    assert(ops->canScanout(ops->context, fourLayers, 4u));
    applySm8475AllPipesQos(gDpu81);
    assert(mmio.mdp[(kPipeBases[6] + kSsppDangerLut) / 4u] == 0x03ffffffu);
    assert(mmio.mdp[(kPipeBases[7] + kSsppDangerLut) / 4u] == 0x03ffffffu);

    // 8. DPU 8.1 DSPP_0/DSPP_1 PCC calibration suite (#797 / #821)
    testDpu81PccCalibration(ops);

    printf("YUDI_DPU81_MULTILAYER_HOST_TEST_PASS (4-layer + split-cursor + v404-busy + intf-fc + lm_blend-400 + ubwc4 + ubw0 + v2 + ext-pipe-handover + pcc-821)\n");
    return 0;
}
