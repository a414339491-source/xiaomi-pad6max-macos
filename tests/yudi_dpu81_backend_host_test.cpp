// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test for package/YudiDpu81Backend.cpp (SM8475 DPU 8.1 UBWC 4.0).
#define YUDI_DPU81_HOST_TEST 1

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "../package/YudiDpu81Backend.cpp"

namespace {

struct MockMmio {
    uint32_t mdss[0x400 / 4] = {};
    uint32_t mdp[0x40000 / 4] = {};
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
    if ((off == kVigBases[0] + kSsppUbwcErrorStatus || off == kVigBases[1] + kSsppUbwcErrorStatus) &&
        (v & kUbwcErrClearBit)) {
        m->mdp[off / 4u] = 0u;
        return;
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
    assert(strcmp(ops->name, "sm8475-dpu81-yudi") == 0);

    // 1. MDSS UBWC 4.0 start + QoS + 2880x1800 UBWC 4.0 full + fast-flip + linear fallback
    MockMmio mmio;
    mmio.mdss[kMdssUbwcDecHwVer / 4u] = 0x40010000u; // SM8475 UBWC 4.x decoder
    mmio.mdss[kMdssUbwcStaticReg / 4u] = 0x00000000u;
    mmio.mdp[(kVigBases[0] + kSsppSrcFormat) / 4u] = 0x000237ffu;
    mmio.mdp[(kVigBases[0] + kSsppSrcUnpackPat) / 4u] = 0x03020001u;
    mmio.mdp[(kVigBases[0] + kSsppFetchConfig) / 4u] = 0x00000087u;
    resetGlobal(mmio);

    assert(ops->start(ops->context, 2880u, 1800u, 120u));
    assert(native_dpu_ubwc_ready());
    assert(native_adreno_dpu_ubwc_ready());
    // MDSS UBWC 4.0 HBB16 swizzle=6 bankSpread=1 macrotile=1 -> 0x103e
    assert(mmio.mdss[kMdssUbwcStaticReg / 4u] == 0x103eu);
    assert(mmio.mdss[kMdssUbwcCtrl2Reg / 4u] == 2u);
    assert(mmio.mdss[kMdssUbwcPredModeReg / 4u] == 1u);
    // SM8475 120 Hz RT QoS LUTs on VIG0 & VIG1
    for (uint32_t vig : kVigBases) {
        assert(mmio.mdp[(vig + kSsppDangerLut) / 4u] == 0x03ffffffu);
        assert(mmio.mdp[(vig + kSsppSafeLut) / 4u] == 0x0000e000u);
        assert(mmio.mdp[(vig + kSsppCreqLut0) / 4u] == 0x77777777u);
        assert(mmio.mdp[(vig + kSsppCreqLut1) / 4u] == 0x02366677u);
        assert((mmio.mdp[(vig + kSsppQosCtrl) / 4u] & 1u) == 1u);
    }

    // 2. Present 2880x1800 BGRA8 UBWC 4.0 surface
    native_dpu::LayerDesc L{};
    L.active = true;
    L.format = native_dpu::kFmtBgra8;
    L.stride = 0x2d00u;
    L.iova = 0x14000000u;
    L.geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
    L.ubwc = {true, 0x16000u, 0x2d00u, 0xc0u, 20918272u};
    L.surface = {0x90000000ULL, 0x90800000ULL, 0x91000000ULL, 0x14000000u, 5107u, 1u};

    assert(ops->canScanout(ops->context, &L, 1u));
    uint64_t hint = 0;
    assert(ops->present(ops->context, &L, 1u, false, &hint));
    assert(hint > 0);
    assert(yudi_dpu81_stats[1] == 1 && yudi_dpu81_stats[2] == 0 && yudi_dpu81_stats[3] == 1);
    assert(yudi_dpu81_ubwc_diag[5] == 1u);

    for (unsigned p = 0; p < 2u; ++p) {
        const uint32_t b = kVigBases[p];
        assert(mmio.mdp[(b + kSsppSrcSize) / 4u] == ((1800u << 16) | 1440u));
        assert(mmio.mdp[(b + kSsppSrcImgSize) / 4u] == ((1800u << 16) | 2880u));
        assert(mmio.mdp[(b + kSsppSrcXy) / 4u] == (p * 1440u));
        assert(mmio.mdp[(b + kSsppSrc0Addr) / 4u] == 0x14016000u);
        assert(mmio.mdp[(b + kSsppSrc2Addr) / 4u] == 0x14000000u);
        assert(mmio.mdp[(b + kSsppSrcYstride0) / 4u] == 0x2d00u);
        assert(mmio.mdp[(b + kSsppSrcYstride1) / 4u] == 0xc0u);
        assert(mmio.mdp[(b + kSsppSrcFormat) / 4u] == (0x000237ffu | (2u << 30)));
        assert(mmio.mdp[(b + kSsppSrcUnpackPat) / 4u] == 0x03010002u);
        assert(mmio.mdp[(b + kSsppUbwcStaticCtrl) / 4u] == (1u << 30));
        assert(mmio.mdp[(b + kSsppFetchConfig) / 4u] == 0x000c0087u);
        assert(mmio.mdp[(b + kSsppSrcOpMode) / 4u] == 0x80000001u);
    }
    assert(mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] == (kCtlFlushVig01 | kCtlFlushLm01));

    // Poll latched: still pending until CTL_FLUSH clears
    uint64_t confirm = 0;
    assert(!ops->pollLatched(ops->context, &confirm));
    mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] = 0u;
    assert(ops->pollLatched(ops->context, &confirm));
    assert(ops->scanoutBusy(ops->context, 0x90000000ULL));
    native_dpu::SurfaceKey liveKeys[2]{};
    assert(ops->activeScanoutKeys(ops->context, liveKeys, 2u) == 1u);
    assert(liveKeys[0].first == 0x90000000ULL);

    // 3. Fast-flip UBWC 4.0 (address + CTL_FLUSH=0x3 only) + UBWC error W1C
    mmio.mdp[(kVigBases[1] + kSsppUbwcErrorStatus) / 4u] = 0x5u;
    L.iova = 0x18000000u;
    assert(ops->present(ops->context, &L, 1u, true, nullptr));
    assert(yudi_dpu81_stats[2] == 1);
    assert(mmio.mdp[(kVigBases[0] + kSsppSrc0Addr) / 4u] == 0x18016000u);
    assert(mmio.mdp[(kVigBases[0] + kSsppSrc2Addr) / 4u] == 0x18000000u);
    assert(mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] == kCtlFlushVig01);
    assert(yudi_dpu81_ubwc_diag[6] == 1u && yudi_dpu81_ubwc_diag[7] == 0x5u);
    assert(mmio.mdp[(kVigBases[1] + kSsppUbwcErrorStatus) / 4u] == 0u);

    // 4. Switch back to LINEAR (exact bootloader register restore)
    L.ubwc = {};
    L.iova = 0xb8000000u;
    assert(ops->present(ops->context, &L, 1u, true, nullptr));
    assert(yudi_dpu81_stats[3] == 2);
    for (uint32_t vig : kVigBases) {
        assert(mmio.mdp[(vig + kSsppSrc0Addr) / 4u] == 0xb8000000u);
        assert(mmio.mdp[(vig + kSsppSrc2Addr) / 4u] == 0u);
        assert(mmio.mdp[(vig + kSsppSrcYstride1) / 4u] == 0u);
        assert(mmio.mdp[(vig + kSsppSrcFormat) / 4u] == 0x000237ffu);
        assert(mmio.mdp[(vig + kSsppSrcUnpackPat) / 4u] == 0x03020001u);
        assert(mmio.mdp[(vig + kSsppUbwcStaticCtrl) / 4u] == 0u);
        assert(mmio.mdp[(vig + kSsppFetchConfig) / 4u] == 0x00000087u);
        assert(mmio.mdp[(vig + kSsppSrcOpMode) / 4u] == 0u);
    }

    // 5. Companion registry & DPUQ scanout slot lookup
    int fakeComp = 42;
    native_dpu_set_scanout_slot(0u, 0x90000000ULL);
    assert(native_adreno_is_dpu_scanout_surface(0x90000000ULL));
    assert(!native_adreno_is_dpu_scanout_surface(0x90001000ULL));
    assert(native_adreno_note_ubwc_companion(0x90000000ULL, &fakeComp, 20918272u, 0x16000u, 0x2d00u, 0xc0u));
    assert(native_dpu_ubwc_companion_matches(0x90000000ULL, &fakeComp, true));
    assert(!native_dpu_ubwc_companion_matches(0x90000000ULL, nullptr, false));
    void *outComp = nullptr;
    uint32_t oTot = 0, oOff = 0, oPitch = 0, oFlag = 0;
    assert(native_dpu_retain_ubwc_companion(0x90000000ULL, &outComp, &oTot, &oOff, &oPitch, &oFlag));
    assert(outComp == &fakeComp && oTot == 20918272u && oOff == 0x16000u && oPitch == 0x2d00u && oFlag == 0xc0u);
    native_adreno_clear_ubwc_by_companion(&fakeComp);
    assert(native_dpu_ubwc_companion_matches(0x90000000ULL, nullptr, false));

    // 6. MDSS readback mismatch rollback keeps ubwcReady=false
    MockMmio mmioBad;
    mmioBad.mdss[kMdssUbwcDecHwVer / 4u] = 0x40010000u;
    mmioBad.mdss[kMdssUbwcStaticReg / 4u] = 0xdeadbeefu;
    mmioBad.rejectMdssWrite = true;
    resetGlobal(mmioBad);
    assert(ops->start(ops->context, 2880u, 1800u, 120u));
    assert(!native_dpu_ubwc_ready());
    L.ubwc = {true, 0x16000u, 0x2d00u, 0xc0u, 20918272u};
    assert(!ops->canScanout(ops->context, &L, 1u));

    printf("YUDI_DPU81_HOST_TEST_PASS (ubwc4 + fastflip + linear_restore + companion + dpuq + rollback)\n");
    return 0;
}
