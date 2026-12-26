// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test for package/YudiDpu81Backend.cpp (SM8475 DPU 8.1 4-Layer + CursorPlane + UBWC 4.0).
#define YUDI_DPU81_HOST_TEST 1

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "../package/YudiDpu81Backend.cpp"

namespace {

struct MockMmio {
    uint32_t mdss[0x400 / 4] = {};
    uint32_t mdp[0x50000 / 4] = {};
    bool rejectMdssWrite = false;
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
    m->mdp[off / 4u] = v;
}
uint64_t mNow(void *c) { return ++static_cast<MockMmio *>(c)->ticks; }
void mBarrier(void *c) { ++static_cast<MockMmio *>(c)->barriers; }

void resetGlobal(MockMmio &mmio) {
    gDpu81 = Dpu81State{};
    gDpu81.io = {&mmio, mRdMdss, mWrMdss, mRdMdp, mWrMdp, mNow, mBarrier};
    memset(gUbwcEntries, 0, sizeof(gUbwcEntries));
    memset(gScanoutSlotPa, 0, sizeof(gScanoutSlotPa));
    gUbwcEntryCount = 0u;
}

} // namespace

int main() {
    const NativeDpuBackendOps *ops = yudi_dpu81_backend_ops();
    assert(nativeDpuBackendOpsValid(ops));
    assert(nativeDpuBackendHasV2(ops));
    assert(nativeDpuBackendDefaultLayers(ops) == 4u);
    assert(nativeDpuBackendSlotMask(ops, true) == native_dpu::kDefaultSlotMaskMultiDpSafe);
    assert(strcmp(ops->name, "sm8475-dpu81-yudi") == 0);

    // 1. MDSS UBWC 4.0 start + QoS on all 8 pipes + LM_OP_MODE preservation
    MockMmio mmio;
    mmio.mdss[kMdssUbwcDecHwVer / 4u] = 0x40000000u;
    mmio.mdp[(kPipeBases[0] + kSsppSrcFormat) / 4u] = 0x000237ffu;
    mmio.mdp[(kPipeBases[0] + kSsppSrcUnpackPat) / 4u] = 0x03020001u;
    mmio.mdp[(kPipeBases[0] + kSsppFetchConfig) / 4u] = 0x00000087u;
    mmio.mdp[(kLmBases[1] + kLmOpMode) / 4u] = (1u << 31); // SPLIT_LEFT_RIGHT
    resetGlobal(mmio);

    assert(ops->start(ops->context, 2880u, 1800u, 120u));
    assert(native_dpu_ubwc_ready());
    assert(mmio.mdss[kMdssUbwcStaticReg / 4u] == 0x103eu);
    assert(mmio.mdss[kMdssUbwcCtrl2Reg / 4u] == 2u);
    assert(mmio.mdss[kMdssUbwcPredModeReg / 4u] == 1u);
    for (unsigned p = 0; p < kPipeCount; ++p) {
        assert(mmio.mdp[(kPipeBases[p] + kSsppDangerLut) / 4u] == 0x03ffffffu);
        assert(mmio.mdp[(kPipeBases[p] + kSsppCreqLut0) / 4u] == 0x77777777u);
    }

    // 2. 2-Layer Present: UBWC 4.0 full-screen desktop (Layer 0 -> VIG0+VIG1 stage 5)
    //    + Split-straddling CursorPlane 64x64 at dx=1420, dy=500 (Layer 1 -> DMA0+DMA1 stage 6)
    native_dpu::LayerDesc layers[4]{};
    layers[0].active = true;
    layers[0].format = native_dpu::kFmtBgra8;
    layers[0].stride = 0x2d00u;
    layers[0].iova = 0x14000000u;
    layers[0].geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
    layers[0].ubwc = {true, 0x16000u, 0x2d00u, 0xc0u, 20918272u};
    layers[0].surface = {0x90000000ULL, 0x90800000ULL, 0x91000000ULL, 0x14000000u, 5107u, 1u};

    layers[1].active = true;
    layers[1].format = native_dpu::kFmtBgra8;
    layers[1].stride = 256u;
    layers[1].iova = 0x16000000u;
    layers[1].geom = {0u, 0u, 64u, 64u, 1420u, 500u, 64u, 64u};
    layers[1].surface = {0x92000000ULL, 0x92001000ULL, 0x92003000ULL, 0x16000000u, 4u, 2u};

    assert(ops->canScanout(ops->context, layers, 2u));
    assert(ops->presentWithBackground(ops->context, layers, 2u, 0xff000000u, false, nullptr));
    assert(yudi_dpu81_stats[1] == 1 && yudi_dpu81_stats[7] == 1); // 1 multi-layer flip
    assert(ops->frameCounter(ops->context) == 1u);

    // Check cursor split across DMA0 (pipe 4, LM0: x=1420..1440, w=20, srcX=0) and DMA1 (pipe 5, LM1: x=0..44, w=44, srcX=20)
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrcSize) / 4u] == ((64u << 16) | 20u));
    assert(mmio.mdp[(kPipeBases[4] + kSsppSrcXy) / 4u] == 0u);
    assert(mmio.mdp[(kPipeBases[4] + kSsppOutXy) / 4u] == ((500u << 16) | 1420u));
    assert(mmio.mdp[(kPipeBases[5] + kSsppSrcSize) / 4u] == ((64u << 16) | 44u));
    assert(mmio.mdp[(kPipeBases[5] + kSsppSrcXy) / 4u] == 20u);
    assert(mmio.mdp[(kPipeBases[5] + kSsppOutXy) / 4u] == ((500u << 16) | 0u));

    // Check LM0/LM1 blend ops: stage 5 (0x68) opaque 0x100, stage 6 (0x80) premultiplied alpha 0x600
    for (unsigned s = 0; s < 2u; ++s) {
        assert(mmio.mdp[(kLmBases[s] + 0x68u + kLmBlendOp) / 4u] == kLmBlendOpOpaque);
        assert(mmio.mdp[(kLmBases[s] + 0x80u + kLmBlendOp) / 4u] == kLmBlendOpPremulti);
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

    printf("YUDI_DPU81_MULTILAYER_HOST_TEST_PASS (4-layer + split-cursor + lm_blend + ubwc4 + ubw0 + v2)\n");
    return 0;
}
