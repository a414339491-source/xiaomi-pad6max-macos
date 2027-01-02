// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan+UBSan contract test for package/YudiDpu81Backend.cpp (SM8475 DPU 8.1 4-Layer + Video + Motion + UBWC 4.0).
#define YUDI_DPU81_HOST_TEST 1

#include <assert.h>
#include <cmath>
#include <initializer_list>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../package/YudiDpu81Backend.cpp"

static bool gHostMmioAllow = true;
static bool gHostClocksAllow = true;
static uint32_t gHostMmioEnters = 0u;
static uint32_t gHostMmioExits = 0u;
static uint32_t gHostMmioActive = 0u;
static uint32_t gHostReleaseCalls = 0u;

static void hostOnScanoutReleased(void) { ++gHostReleaseCalls; }

extern "C" {
bool sheng_display_standby_mmio_enter(void) {
    if (!gHostMmioAllow || !gHostClocksAllow) return false;
    ++gHostMmioEnters;
    ++gHostMmioActive;
    return true;
}
bool sheng_display_standby_clocks_enter(void) {
    if (!gHostClocksAllow) return false;
    ++gHostMmioEnters;
    ++gHostMmioActive;
    return true;
}
void sheng_display_standby_mmio_exit(void) {
    assert(gHostMmioActive > 0u);
    --gHostMmioActive;
    ++gHostMmioExits;
}
bool sheng_display_standby_clocks_gated(void) { return !gHostClocksAllow; }
bool sheng_display_standby_mmio_ready(void) { return gHostMmioAllow && gHostClocksAllow; }
}

namespace {

struct MockMmio {
    uint32_t mdss[0x400 / 4] = {};
    uint32_t mdp[kMdpSpanLimit / 4] = {};
    bool rejectMdssWrite = false;
    uint32_t ctlFlushAutoClear = 0u; // if >0, decrements on CTL_0 FLUSH read and clears at 0
    uint32_t ctlFlushReads = 0u;
    bool corruptPccWrite = false;
    uint32_t dsppWrites = 0u;
    uint32_t ctlFlushWrites = 0u;
    uint32_t dma23Writes = 0u;
    uint64_t ticks = 1000u;
    uint32_t barriers = 0u;
    uint32_t mdpAccesses = 0u;
    uint32_t flushWrites = 0u;
    uint32_t sleepCalls = 0u;
    uint32_t deferredSchedCount = 0u;
    uint64_t deferredEpoch = 0u;
    bool sawMultirect170 = false;

    void checkForbiddenMdpOffset(uint32_t off) const {
        assert((off & 3u) == 0u);
        assert(off < kMdpSpanLimit); // NEVER >= 0x83000
        // Valid SM8475 DSPP_0 (0x54000..0x55800), DSPP_1 (0x56000..0x57800), CTL_DSPP_0/1_FLUSH (0x1513c, 0x15140)
        // are allowed; all DPU 9.0 forbidden traps remain armed below.
        // FORBIDDEN: DMA4/DMA5 (0x2c000..0x2ffff)
        assert(!(off >= 0x2c000u && off < 0x30000u));
        // FORBIDDEN: CTL_0 + 0x00b8 (CTL_LAYER_EXT4)
        assert(off != kCtl0Base + 0x00b8u);
        // FORBIDDEN per-pipe offsets: +0x0330 (SSPP_CLK_CTRL), +0x007c (UBWC_STATS), +0x012c (UBWC_META_ERR), +0x0158 (buggy old multirect)
        for (unsigned p = 0; p < kPipeCount; ++p) {
            const uint32_t base = kPipeBases[p];
            if (off >= base && off < base + 0x2000u) {
                const uint32_t rel = off - base;
                assert(rel != 0x0330u);
                assert(rel != 0x007cu);
                assert(rel != 0x012cu);
                assert(rel != 0x0158u);
            }
        }
    }

    void clearFlush() { mdp[(kCtl0Base + kCtlFlush) / 4u] = 0u; }
};

uint32_t mRdMdss(void *c, uint32_t off) {
    auto *m = static_cast<MockMmio *>(c);
    assert(gHostMmioActive > 0u);
    assert(off < sizeof(m->mdss) && (off & 3u) == 0u);
    ++m->mdpAccesses;
    return m->mdss[off / 4u];
}
void mWrMdss(void *c, uint32_t off, uint32_t v) {
    auto *m = static_cast<MockMmio *>(c);
    assert(gHostMmioActive > 0u);
    assert(off < sizeof(m->mdss) && (off & 3u) == 0u);
    ++m->mdpAccesses;
    if (!m->rejectMdssWrite) m->mdss[off / 4u] = v;
}
uint32_t mRdMdp(void *c, uint32_t off) {
    auto *m = static_cast<MockMmio *>(c);
    assert(gHostMmioActive > 0u);
    m->checkForbiddenMdpOffset(off);
    ++m->mdpAccesses;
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
    assert(gHostMmioActive > 0u);
    m->checkForbiddenMdpOffset(off);
    ++m->mdpAccesses;
    if (off == kCtl0Base + kCtlFlush) {
        ++m->flushWrites;
        ++m->ctlFlushWrites;
    }
    if (off >= 0x28000u && off < 0x2c000u) {
        ++m->dma23Writes;
    }
    if (off >= yudi_pcc::kDsppBases[0] && off < yudi_pcc::kDsppBases[1] + 0x2000u) {
        ++m->dsppWrites;
        if (m->corruptPccWrite && off == yudi_pcc::pccReg(0u, 0x10u)) {
            m->mdp[off / 4u] = v ^ 0x1234u;
            return;
        }
    }
    for (unsigned p = 0; p < kPipeCount; ++p) {
        if (off == kPipeBases[p] + kSsppMultirectOp) m->sawMultirect170 = true;
        if (off == kPipeBases[p] + kSsppUbwcErrorStatus && (v & kUbwcErrClearBit)) {
            m->mdp[off / 4u] = 0u;
            return;
        }
    }
    m->mdp[off / 4u] = v;
}
uint64_t mNow(void *c) { return ++static_cast<MockMmio *>(c)->ticks; }
void mBarrier(void *c) { ++static_cast<MockMmio *>(c)->barriers; }
uint64_t mNsToAbs(void *, uint64_t ns) { return ns / 1000000ull; }
void mSleepMs(void *c, uint32_t ms) {
    assert(gHostMmioActive == 0u); // DpuMmioGuard MUST NOT be held across sleep!
    auto *m = static_cast<MockMmio *>(c);
    m->sleepCalls += ms;
    m->ticks += ms;
}
void mSchedDeferred(void *c, uint64_t epoch, uint32_t) {
    auto *m = static_cast<MockMmio *>(c);
    ++m->deferredSchedCount;
    m->deferredEpoch = epoch;
}
void mCancelDeferred(void *c) {
    static_cast<MockMmio *>(c)->deferredEpoch = 0u;
}

void resetBackend(MockMmio &mmio) {
    if (gState) {
        delete gState;
        gState = nullptr;
    }
    gDeferredStopEpochAtom = 0u;
    gDeferredStopKickSeq = 0u;
    gHostPanelOff = 0u;
    gHostStandbyMmioReady = true;
    gHostMmioAllow = true;
    gHostClocksAllow = true;
    gHostMmioEnters = gHostMmioExits = gHostMmioActive = 0u;
    gHostReleaseCalls = 0u;
    gHostScanoutReleasedHook = hostOnScanoutReleased;
    auto *st = ensureState();
    st->io = {&mmio, mRdMdss, mWrMdss, mRdMdp, mWrMdp, mNow, mBarrier,
              mNsToAbs, mSleepMs, mSchedDeferred, mCancelDeferred};
    gYudiDpu81Ops.context = st;
}

native_dpu::LayerDesc makeDesktop(uint32_t slot, bool ubwc) {
    native_dpu::LayerDesc d{};
    d.active = true;
    d.format = native_dpu::kFmtBgra8;
    d.stride = 0x2d00u;
    d.iova = 0x10000000u + slot * 0x02000000u;
    d.geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
    const uint64_t pa = 0x90000000ULL + uint64_t(slot) * 0x02000000ULL;
    d.surface = {pa, pa + 0x400000ULL, pa + 0x800000ULL, d.iova, 5107u, slot + 1u,
                 ubwc ? (pa + 0x40000000ULL) : pa};
    if (ubwc) d.ubwc = {true, 0x16000u, 0x2d00u, 0xc0u, 20918272u};
    return d;
}

native_dpu::LayerDesc makeCursor(uint32_t x, uint32_t y, uint32_t w = 64u, uint32_t h = 64u) {
    native_dpu::LayerDesc c{};
    c.active = true;
    c.format = native_dpu::kFmtBgra8;
    c.stride = w * 4u;
    c.iova = 0x20000000u;
    c.geom = {0u, 0u, w, h, x, y, w, h};
    c.surface = {0xa0000000ULL, 0xa0001000ULL, 0xa0003000ULL, c.iova, 4u, 9u, 0xa0000000ULL};
    return c;
}

native_dpu::LayerDesc makeVideo(uint32_t slot, bool p010, uint32_t matrix,
                                uint32_t sw, uint32_t sh, uint32_t dx, uint32_t dy, uint32_t dw, uint32_t dh) {
    native_dpu::LayerDesc v{};
    v.active = true;
    v.format = p010 ? native_dpu::kFmtP010Video : native_dpu::kFmtNv12Video;
    const uint32_t pitch = sw * (p010 ? 2u : 1u);
    const uint32_t yBytes = pitch * sh;
    const uint32_t total = yBytes + (sh / 2u) * pitch;
    v.stride = pitch;
    v.iova = 0x30000000u + slot * 0x04000000u;
    v.geom = {0u, 0u, sw, sh, dx, dy, dw, dh};
    v.video = {0u, yBytes, pitch, pitch, total, static_cast<uint16_t>(matrix), p010, false, 0u};
    const uint64_t pa = 0xb0000000ULL + uint64_t(slot) * 0x04000000ULL;
    v.surface = {pa, pa + 0x100000ULL, pa + 0x200000ULL, v.iova, (total + 4095u) / 4096u, 20u + slot, pa};
    return v;
}

void initBootMmio(MockMmio &mmio) {
    mmio.mdss[kMdssUbwcDecHwVer / 4u] = 0x40000000u;
    mmio.mdp[(kPipeBases[0] + kSsppSrcFormat) / 4u] = 0x000236ffu;
    mmio.mdp[(kPipeBases[0] + kSsppSrcUnpackPat) / 4u] = 0x03020001u;
    mmio.mdp[(kPipeBases[0] + kSsppSrcOpMode) / 4u] = (1u << 10) | kMdpOpFlipLr;
    mmio.mdp[(kPipeBases[0] + kSsppFetchConfig) / 4u] = 0x000c0087u;
    mmio.mdp[(kLmBases[1] + kLmOpMode) / 4u] = (1u << 31); // SPLIT_LEFT_RIGHT
    mmio.mdp[(kPipeBases[1] + kSsppOutXy) / 4u] = 1440u;   // SourceSplit boot indicator
    mmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf2Base + kIntfTimingEn) / 4u] = 1u;
    mmio.mdp[(kIntf1Base + kIntfFrameCount) / 4u] = 100u;
    mmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] = 100u;
}

} // namespace

int main() {
    MockMmio mmio;
    initBootMmio(mmio);
    resetBackend(mmio);

    const NativeDpuBackendOps *ops = yudi_dpu81_backend_ops();
    assert(nativeDpuBackendOpsValid(ops));
    assert(nativeDpuBackendHasV2(ops));
    assert(nativeDpuBackendDefaultLayers(ops) == 4u);
    assert((ops->capabilities & native_dpu::kCapMultiLayer) != 0u);
    assert((ops->capabilities & native_dpu::kCapDefaultMultiLayer) != 0u);
    assert((ops->capabilities & native_dpu::kCapCursorPosition) != 0u);
    assert((ops->capabilities & native_dpu::kCapDedicatedCursor) != 0u);
    assert((ops->capabilities & native_dpu::kCapVideoCpuStore) != 0u);
    assert((ops->capabilities & native_dpu::kCapOpaqueRgbBase) != 0u);
    assert((ops->capabilities & native_dpu::kCapWakeCounters) != 0u);
    assert((ops->capabilities & native_dpu::kCapQseed4) != 0u);
    assert((ops->capabilities & native_dpu::kCapYuvNv12P010) != 0u);
    assert((ops->capabilities & native_dpu::kCap10BitL10r) != 0u);
    assert((ops->capabilities & native_dpu::kCapFp16Rgha) == 0u); // D-02 fail-closed on unverified FP16
    assert(strcmp(ops->name, "sm8475-dpu81-yudi") == 0);
    assert(kSsppMultirectOp == 0x0170u);

    // D-01 exact silicon bitfield checks (Linux dpu_hw_sspp.c + mdp_format.c + dpu_hw_util.c)
    {
        native_dpu::VideoInfo nv12v{0u, 1024u, 1024u, 1024u, 2048u, 709u, false, false, 0u};
        native_dpu::VideoInfo p010v{0u, 2048u, 2048u, 2048u, 4096u, 2020u, true, false, 0u};
        assert(encodeVideoSrcFormat(nv12v) == 0x0192923fu);
        assert(encodeVideoSrcFormat(p010v) == 0x0194d23fu);
        for (uint16_t mat : {uint16_t(601u), uint16_t(709u), uint16_t(2020u)}) {
            for (bool full : {false, true}) {
                native_dpu::VideoInfo vi{0u, 1024u, 1024u, 1024u, 2048u, mat, false, full, 0u};
                const auto csc = encodeCsc10Regs(vi);
                for (unsigned j = 0; j < 5u; ++j) {
                    assert((csc.coeff[j] & 0xe000e000u) == 0u);
                }
            }
        }
    }

    assert(ops->start(ops->context, 2880u, 1800u, 120u));
    assert(gState->srcSplit);
    assert(native_dpu_ubwc_ready());
    assert(mmio.mdss[kMdssUbwcStaticReg / 4u] == 0x103eu);
    assert(native_dpu_wake_counters(ops) == ((100ULL << 32) | 100ULL));
    assert(yudi_dpu81_stats[13] >= 1);

    auto &fcLeft = mmio.mdp[(kIntf1Base + kIntfFrameCount) / 4u];
    auto &fcRight = mmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u];

    // 1. 4-layer coexistence: UBWC Desktop + ARGB overlay + scaled 3840x2160->2880x1620 NV12 & P010 BT.2020 + Slot 3 64x64 cursor
    for (bool p010 : {false, true}) {
        native_dpu::LayerDesc layers[4]{};
        layers[0] = makeDesktop(0u, true);
        layers[1] = makeDesktop(1u, false);
        layers[1].geom = {0u, 0u, 800u, 400u, 1000u, 100u, 800u, 400u};
        layers[1].stride = 800u * 4u;
        layers[2] = makeVideo(0u, p010, 2020u, 3840u, 2160u, 0u, 90u, 2880u, 1620u);
        layers[3] = makeCursor(1420u, 500u, 64u, 64u);

        assert(ops->canScanout(ops->context, layers, 4u));
        mmio.flushWrites = 0u;
        assert(ops->presentWithBackground(ops->context, layers, 4u, 0xff000000u, false, nullptr));
        assert(mmio.flushWrites == 1u);
        assert(mmio.sawMultirect170);

        // Verify VIG-only video, CSC_10 BT.2020, QSEED4 active, and pipePriority(left) < pipePriority(right)
        unsigned videoVigCount = 0u;
        uint32_t videoInitPhaseLeft = 0u, videoInitPhaseRight = 0u;
        int layerPipes[4][2] = {{-1, -1}, {-1, -1}, {-1, -1}, {-1, -1}};
        for (unsigned i = 0; i < gState->lastPlan.count; ++i) {
            const auto &a = gState->lastPlan.items[i];
            layerPipes[a.layer][a.slice] = a.pipe;
            if (a.layer == 2u) {
                assert(isVigPipe(a.pipe));
                ++videoVigCount;
                const uint32_t base = kPipeBases[a.pipe];
                assert(mmio.mdp[(base + kSsppSrcFormat) / 4u] == (p010 ? 0x0194d23fu : 0x0192923fu));
                assert(mmio.mdp[(base + kSsppCsc10OpMode) / 4u] == 3u);
                for (unsigned cj = 0; cj < 5u; ++cj) {
                    assert((mmio.mdp[(base + kSsppCsc10CoeffBase + cj * 4u) / 4u] & 0xe000e000u) == 0u);
                }
                assert(mmio.mdp[(base + kSsppCsc10CoeffBase + 4u) / 4u] == ((0x0254u << 16) | 0x035bu)); // BT.2020 limited
                assert((mmio.mdp[(base + kSsppQseed4OpMode) / 4u] & 1u) != 0u);
                if (a.slice == 0u) videoInitPhaseLeft = mmio.mdp[(base + kQseed4InitPhaseX) / 4u];
                else videoInitPhaseRight = mmio.mdp[(base + kQseed4InitPhaseX) / 4u];
            }
        }
        assert(videoVigCount == 2u);
        assert(videoInitPhaseLeft != videoInitPhaseRight || videoInitPhaseLeft != 0u);
        for (unsigned l = 0; l < 4u; ++l) {
            if (layerPipes[l][0] >= 0 && layerPipes[l][1] >= 0) {
                assert(pipePriority(unsigned(layerPipes[l][0])) < pipePriority(unsigned(layerPipes[l][1])));
            }
        }

        // Dual-DSI latch verification: neither INTF_1 nor INTF_2 alone may latch video!
        mmio.clearFlush();
        ++fcLeft;
        assert(!ops->pollLatched(ops->context, nullptr));
        // Unlatched overwrite refusal!
        const uint32_t accessesBefore = mmio.mdpAccesses;
        assert(!ops->presentWithBackground(ops->context, layers, 4u, 0xff000000u, true, nullptr));
        assert(!ops->blank(ops->context, true));
        assert(mmio.mdpAccesses >= accessesBefore);
        ++fcRight;
        assert(ops->pollLatched(ops->context, nullptr));
        assert(!ops->pollLatched(ops->context, nullptr));
    }

    // 1b. S5-02: Fail-closed on UBWC YUV (NV12 & P010 with ubwc.active == true MUST be rejected)
    for (bool p010 : {false, true}) {
        native_dpu::LayerDesc uv = makeVideo(0u, p010, 709u, 1920u, 1080u, 0u, 0u, 2880u, 1800u);
        const uint32_t pitch = p010 ? 3840u : 1920u;
        uv.video.yBase = 0x10000u;
        uv.video.uvBase = 0x10000u + pitch * 1080u;
        uv.video.bytes = uv.video.uvBase + pitch * 540u;
        uv.ubwc = {true, 0x10000u, pitch, 0x80u, uv.video.bytes};
        assert(!ops->canScanout(ops->context, &uv, 1u));
        assert(!ops->present(ops->context, &uv, 1u, false, nullptr));
    }

    // 2. D-02: 10-bit RGB (l10r, AR30, AB30) exact 0x000277ffu + FP16 (RGhA) fail-closed rejection
    for (uint32_t fmt : {native_dpu::kFmtL10r, kFmtAr30, kFmtAb30}) {
        native_dpu::LayerDesc l{};
        l.active = true;
        l.format = fmt;
        l.stride = 2880u * 4u;
        l.iova = 0x10000000u;
        l.geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
        l.surface = {0x90000000ULL, 0x90400000ULL, 0x90800000ULL, l.iova, 5107u, 1u, 0x90000000ULL};
        assert(ops->canScanout(ops->context, &l, 1u));
        assert(ops->present(ops->context, &l, 1u, false, nullptr));
        const uint32_t p0Base = kPipeBases[gState->lastPlan.items[0].pipe];
        assert(mmio.mdp[(p0Base + kSsppFp16Rec0Offset) / 4u] == 0u);
        assert(mmio.mdp[(p0Base + kSsppSrcFormat) / 4u] == 0x000277ffu);
        mmio.clearFlush();
        ++fcLeft; ++fcRight;
        assert(ops->pollLatched(ops->context, nullptr));
    }
    {
        native_dpu::LayerDesc fp16{};
        fp16.active = true;
        fp16.format = native_dpu::kFmtRgba16f;
        fp16.stride = 2880u * 8u;
        fp16.iova = 0x10000000u;
        fp16.geom = {0u, 0u, 2880u, 1800u, 0u, 0u, 2880u, 1800u};
        fp16.surface = {0x90000000ULL, 0x90400000ULL, 0x90800000ULL, fp16.iova, 5107u, 1u, 0x90000000ULL};
        assert(!ops->canScanout(ops->context, &fp16, 1u));
        assert(!ops->present(ops->context, &fp16, 1u, false, nullptr));
    }

    // 2b. D-05: Scaled HiDPI desktop (2560x1600 -> 2880x1800) programs LM_BLEND3_OP == 0x400 (opaque)
    {
        native_dpu::LayerDesc hidpi = makeDesktop(0u, false);
        hidpi.geom = {0u, 0u, 2560u, 1600u, 0u, 0u, 2880u, 1800u};
        hidpi.stride = 2560u * 4u;
        assert(ops->present(ops->context, &hidpi, 1u, false, nullptr));
        assert(gState->lastPlan.baseOpaque);
        for (unsigned s = 0; s < 2u; ++s) {
            assert(mmio.mdp[(kLmBases[s] + kLmStageOffsets[0] + kLmBlendOp) / 4u] == kLmBlendOpOpaque);
        }
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
    }

    // 3. Shared cursor+desktop single-flush & x=1440 seam sweep (1380 -> 1408 -> 1439 -> 1440 -> 1450)
    {
        native_dpu::LayerDesc drag[4]{};
        drag[0] = makeDesktop(0u, true);
        drag[3] = makeCursor(1380u, 400u, 64u, 64u); // straddling 1440 (1380..1444)
        assert(ops->presentWithBackground(ops->context, drag, 4u, 0xff000000u, false, nullptr));
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));

        const int32_t dragBefore = yudi_dpu81_stats[10];
        const uint32_t xs[] = {1408u, 1439u}; // still straddling seam -> shared fast-path + split crop
        for (unsigned i = 0; i < 2u; ++i) {
            drag[0] = makeDesktop((i + 1u) % 3u, true);
            drag[3].geom.dx = xs[i];
            mmio.flushWrites = 0u;
            assert(ops->presentWithBackground(ops->context, drag, 4u, 0xff000000u, true, nullptr));
            assert(mmio.flushWrites == 1u); // single CTL_FLUSH write!
            // Verify exact split crops on cursor DMA pipes
            for (unsigned k = 0; k < gState->lastPlan.count; ++k) {
                const auto &a = gState->lastPlan.items[k];
                if (a.layer != 3u) continue;
                const uint32_t base = kPipeBases[a.pipe];
                const uint32_t expectW = a.slice == 0u ? (1440u - xs[i]) : (xs[i] + 64u - 1440u);
                assert(mmio.mdp[(base + kSsppSrcSize) / 4u] == ((64u << 16) | expectW));
                assert(mmio.mdp[(base + kSsppSrcXy) / 4u] == (a.slice == 0u ? 0u : (1440u - xs[i])));
            }
            mmio.clearFlush();
            assert(ops->pollLatched(ops->context, nullptr));
        }
        assert(yudi_dpu81_stats[10] == dragBefore + 2);

        // Leave seam: 1440 -> 1450 (LM1-only -> full program cleans up CTL_FETCH_PIPE_ACTIVE)
        drag[3].geom.dx = 1440u;
        assert(ops->presentWithBackground(ops->context, drag, 4u, 0xff000000u, true, nullptr));
        assert(__builtin_popcount(mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u]) == 3); // 2 desktop + 1 cursor
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));

        drag[3].geom.dx = 1450u;
        mmio.flushWrites = 0u;
        assert(ops->presentWithBackground(ops->context, drag, 4u, 0xff000000u, true, nullptr));
        assert(mmio.flushWrites == 1u);
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
    }

    // 4. 3-layer underlay z-order (!active[0] && active[1] && active[2]) + stable video route reuse
    //    across LM0-only (100), straddling (900), LM1-only (1560)
    {
        const uint32_t regions[3] = {100u, 900u, 1560u};
        const int32_t vmBefore = yudi_dpu81_stats[12];
        for (unsigned r = 0; r < 3u; ++r) {
            native_dpu::LayerDesc ul[4]{};
            ul[1] = makeDesktop(0u, false);
            ul[2] = makeVideo(0u, false, 709u, 1280u, 720u, regions[r], 200u, 960u, 540u);
            ul[3] = makeCursor(200u, 100u, 64u, 64u);
            assert(ops->presentWithBackground(ops->context, ul, 4u, 0xff000000u, false, nullptr));
            assert(gState->lastPlan.underlay);
            // D-05: YUV underlay at stage 5 (LM_BLEND3) MUST be opaque (0x400)
            for (unsigned s = 0; s < 2u; ++s) {
                assert(mmio.mdp[(kLmBases[s] + kLmStageOffsets[0] + kLmBlendOp) / 4u] == kLmBlendOpOpaque);
            }
            // Verify video layer 2 was promoted to stage 5 BELOW desktop layer 1 (stage 6)
            for (unsigned i = 0; i < gState->lastPlan.count; ++i) {
                const auto &a = gState->lastPlan.items[i];
                if (a.layer == 2u) assert(a.stage == 5u);
                if (a.layer == 1u) assert(a.stage == 6u);
                if (a.layer == 3u) assert(a.stage == 7u);
            }
            mmio.clearFlush(); ++fcLeft; ++fcRight;
            assert(ops->pollLatched(ops->context, nullptr));

            // Move video within same region -> stable route reuse!
            ul[1] = makeDesktop(1u, false);
            ul[2] = makeVideo(1u, false, 709u, 1280u, 720u, regions[r] + 16u, 210u, 960u, 540u);
            mmio.flushWrites = 0u;
            assert(ops->presentWithBackground(ops->context, ul, 4u, 0xff000000u, true, nullptr));
            assert(mmio.flushWrites == 1u);
            mmio.clearFlush(); ++fcLeft; ++fcRight;
            assert(ops->pollLatched(ops->context, nullptr));
        }
        assert(yudi_dpu81_stats[12] == vmBefore + 3);
        assert(yudi_dpu81_stats[15] >= 6);
    }

    // 5. DpuMmioGuard zero-MMIO when gated + bounded stop() + sheng_dpu9_kick_deferred_stop()
    {
        native_dpu::LayerDesc d = makeDesktop(0u, false);
        assert(ops->present(ops->context, &d, 1u, false, nullptr));
        mmio.clearFlush(); ++fcLeft; ++fcRight;
        assert(ops->pollLatched(ops->context, nullptr));

        gHostMmioAllow = false;
        const uint32_t acc = mmio.mdpAccesses;
        assert(!ops->present(ops->context, &d, 1u, true, nullptr));
        assert(ops->frameCounter(ops->context) == 0u);
        assert(native_dpu_wake_counters(ops) == 0ull);
        assert(mmio.mdpAccesses == acc); // ZERO MMIO when gated!

        // Stop while gated -> arms deferred stop with stopNeedsBlank, bounded <= 50ms
        mmio.sleepCalls = 0u;
        ops->stop(ops->context);
        assert(mmio.sleepCalls <= 50u);
        assert(gState->stopPendingClear);
        assert(gState->stopNeedsBlank);
        assert(mmio.deferredEpoch != 0u);

        // D-06: Wake kicks deferred stop -> MUST blank CTL_0 (FETCH_PIPE_ACTIVE == 0, CTL_LAYER* == BORDER_OUT)
        gHostMmioAllow = true;
        const uint32_t kicksBefore = gDeferredStopKickSeq;
        sheng_dpu9_kick_deferred_stop();
        assert(gDeferredStopKickSeq == kicksBefore + 1u);
        // First deferred run writes the blank CTL flush (not yet cleared -> returns false)
        assert(!dpu81RunDeferredStop(gState, mmio.deferredEpoch));
        assert(!gState->stopNeedsBlank);
        assert(mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] == 0u);
        assert(mmio.mdp[(kCtl0Base + kCtlLayer0) / 4u] == kCtlMixerBorderOut);
        assert(mmio.mdp[(kCtl0Base + kCtlLayer0 + 4u) / 4u] == kCtlMixerBorderOut);
        assert(mmio.mdp[(kCtl0Base + kCtlLayerExt0) / 4u] == 0u);
        assert(mmio.mdp[(kCtl0Base + kCtlLayerExt1) / 4u] == 0u);
        assert(mmio.mdp[(kCtl0Base + kCtlLayerExt2) / 4u] == 0u);
        mmio.clearFlush();
        assert(dpu81RunDeferredStop(gState, mmio.deferredEpoch));
        assert(!gState->stopPendingClear);
        assert(ops->start(ops->context, 2880u, 1800u, 120u));
    }

    // 5b. D-03 regression: 2x LM0-only NV12 -> stop() -> start() -> full-screen linear BGRA
    //     MUST preserve srcSplit==true, right-half OUT_XY.x==1440, and bootBgraPat==0x03020001u!
    {
        native_dpu::LayerDesc twoNv12[2]{};
        twoNv12[0] = makeVideo(0u, false, 709u, 640u, 360u, 0u, 0u, 640u, 360u);
        twoNv12[1] = makeVideo(1u, false, 709u, 640u, 360u, 740u, 0u, 640u, 360u);
        assert(ops->present(ops->context, twoNv12, 2u, false, nullptr));
        mmio.clearFlush(); ++fcLeft; ++fcRight;
        assert(ops->pollLatched(ops->context, nullptr));
        // Confirm VIG0 unpack is now YUV (0x201) and VIG1 OUT_XY.x is 740 (< 1440)
        assert(mmio.mdp[(kPipeBases[0] + kSsppSrcUnpackPat) / 4u] == kSsppVideoUnpackPat);
        assert((mmio.mdp[(kPipeBases[1] + kSsppOutXy) / 4u] & 0xffffu) == 740u);

        ops->stop(ops->context);
        mmio.clearFlush(); ++fcLeft; ++fcRight;
        assert(dpu81RunDeferredStop(gState, mmio.deferredEpoch));
        assert(ops->start(ops->context, 2880u, 1800u, 120u));
        assert(gState->srcSplit);
        assert(gState->bootBgraPat == kDefaultLinearBgraPat);

        native_dpu::LayerDesc fullRgb = makeDesktop(0u, false);
        assert(ops->present(ops->context, &fullRgb, 1u, false, nullptr));
        assert(gState->lastPlan.count == 2u);
        const uint32_t rightPipe = gState->lastPlan.items[1].pipe;
        assert((mmio.mdp[(kPipeBases[rightPipe] + kSsppOutXy) / 4u] & 0xffffu) == 1440u);
        assert(mmio.mdp[(kPipeBases[rightPipe] + kSsppSrcUnpackPat) / 4u] == kDefaultLinearBgraPat);
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
    }

    // 5c. S5-03 regression: 0-layer solid-background wake swap, reserveScanout release notify,
    //     and deferred busy clear across blank(true) until CTL_FLUSH actually clears!
    {
        // Present UBWC companion desktop so shown busy set is non-empty
        native_dpu::LayerDesc ubwcDesk = makeDesktop(0u, true);
        assert(ops->present(ops->context, &ubwcDesk, 1u, false, nullptr));
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.first));
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.anchorPa));

        // 0-layer solid-background wake swap (both empty array and nullptr with count==0)
        native_dpu::LayerDesc emptyLayers[1]{};
        assert(ops->canScanout(ops->context, emptyLayers, 0u));
        assert(ops->canScanout(ops->context, nullptr, 0u));
        mmio.flushWrites = 0u;
        assert(ops->presentWithBackground(ops->context, emptyLayers, 0u, 0x00243444u, false, nullptr));
        assert(mmio.flushWrites == 1u);
        assert(mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] == 0u);
        assert(mmio.mdp[(kLmBases[0] + kLmBorderColor0) / 4u] != 0u);
        assert(mmio.mdp[(kLmBases[0] + kLmBorderColor1) / 4u] != 0u);
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));

        assert(ops->presentWithBackground(ops->context, nullptr, 0u, 0x00112233u, false, nullptr));
        assert(mmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] == 0u);
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));

        // reserveScanout release notification
        const native_dpu::SurfaceKey rk = {0x99000000ULL, 0u, 0u, 0x22000000u, 16u, 7u, 0x99000000ULL};
        ops->reserveScanout(ops->context, &rk, 1u);
        assert(ops->scanoutBusy(ops->context, rk.first));
        const uint32_t relBefore = gHostReleaseCalls;
        ops->reserveScanout(ops->context, nullptr, 0u);
        assert(!ops->scanoutBusy(ops->context, rk.first));
        assert(gHostReleaseCalls == relBefore + 1u);

        // blank(true) keeps shown busy while CTL_FLUSH != 0, then releases on pollLatched()
        assert(ops->present(ops->context, &ubwcDesk, 1u, false, nullptr));
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.first));
        assert(ops->blank(ops->context, true));
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.first)); // still busy until CTL_FLUSH clears!
        const uint32_t relBeforeBlank = gHostReleaseCalls;
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        assert(!ops->scanoutBusy(ops->context, ubwcDesk.surface.first));
        assert(gHostReleaseCalls == relBeforeBlank + 1u);
        assert(ops->blank(ops->context, false));

        // R3-02a: unlatched stop() -> start() with CTL_FLUSH != 0 MUST retain scanoutBusy until latch!
        assert(ops->present(ops->context, &ubwcDesk, 1u, false, nullptr));
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.first));
        ops->stop(ops->context); // CTL_FLUSH remains != 0 -> stopPendingClear == true
        assert(gState->stopPendingClear);
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.first));
        assert(ops->start(ops->context, 2880u, 1800u, 120u));
        assert(gState->stopPendingClear);
        assert(ops->scanoutBusy(ops->context, ubwcDesk.surface.first)); // STILL busy while CTL_FLUSH != 0!
        const uint32_t relBeforeRestartLatch = gHostReleaseCalls;
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        assert(!gState->stopPendingClear);
        assert(!ops->scanoutBusy(ops->context, ubwcDesk.surface.first));
        assert(gHostReleaseCalls == relBeforeRestartLatch + 1u);

        // R3-02b: gated stop() (stopNeedsBlank) -> start() MUST preserve usedPipeMask so next present cleans up stale pipes!
        native_dpu::LayerDesc twoLayers[4]{};
        twoLayers[0] = makeDesktop(0u, true);
        twoLayers[3] = makeCursor(100u, 100u, 64u, 64u);
        assert(ops->present(ops->context, twoLayers, 4u, false, nullptr));
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        const uint32_t pipesBeforeGatedStop = gState->usedPipeMask;
        assert(__builtin_popcount(pipesBeforeGatedStop) == 3);
        gHostMmioAllow = false;
        ops->stop(ops->context);
        assert(gState->stopNeedsBlank);
        gHostMmioAllow = true;
        assert(ops->start(ops->context, 2880u, 1800u, 120u));
        assert(!gState->stopNeedsBlank);
        assert(gState->usedPipeMask == pipesBeforeGatedStop); // preserved!
        assert(ops->scanoutBusy(ops->context, twoLayers[0].surface.first)); // still busy until replaced!
        // Next present drops cursor -> cleanupRemovedPipes includes the removed cursor pipe in CTL_FLUSH
        native_dpu::LayerDesc deskOnly = makeDesktop(1u, false);
        assert(ops->present(ops->context, &deskOnly, 1u, false, nullptr));
        const uint32_t removedMask = pipesBeforeGatedStop & ~gState->lastPlan.pipeMask;
        assert(removedMask != 0u);
        for (unsigned p = 0; p < kPipeCount; ++p) {
            if (removedMask & (1u << p)) {
                assert((mmio.mdp[(kCtl0Base + kCtlFlush) / 4u] & pipeCtlFlushBit(p)) != 0u);
            }
        }
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        assert(!ops->scanoutBusy(ops->context, twoLayers[0].surface.first));
    }

    // 6. Negative boundaries
    {
        native_dpu::LayerDesc l = makeDesktop(0u, false);
        assert(!ops->canScanout(ops->context, &l, 5u));
        assert(!ops->present(ops->context, &l, 5u, false, nullptr));

        // Odd YUV crop & missing UV plane
        native_dpu::LayerDesc badYuv = makeVideo(0u, false, 709u, 1280u, 720u, 0u, 0u, 1280u, 720u);
        badYuv.geom.sx = 1u;
        assert(!ops->canScanout(ops->context, &badYuv, 1u));
        badYuv.geom.sx = 0u;
        badYuv.video.uvBase = 0u;
        assert(!ops->canScanout(ops->context, &badYuv, 1u));

        // Scale < 1/4x and > 16x
        native_dpu::LayerDesc badScale = makeVideo(0u, false, 709u, 2000u, 1000u, 0u, 0u, 400u, 1000u);
        assert(!ops->canScanout(ops->context, &badScale, 1u)); // 400 < 2000/4
        badScale = makeVideo(0u, false, 709u, 64u, 64u, 0u, 0u, 1088u, 64u);
        assert(!ops->canScanout(ops->context, &badScale, 1u)); // 1088 > 64*16

        // Zero & overflow IOVA
        native_dpu::LayerDesc badIova = makeDesktop(0u, false);
        badIova.iova = 0u;
        assert(!ops->canScanout(ops->context, &badIova, 1u));
        badIova.iova = 0xfffff000u;
        assert(!ops->canScanout(ops->context, &badIova, 1u));

        // Cursor > 256x256 MUST NOT take dedicated cursor fast-path
        native_dpu::LayerDesc bigCur[4]{};
        bigCur[0] = makeDesktop(0u, false);
        bigCur[3] = makeCursor(100u, 100u, 300u, 300u);
        assert(ops->presentWithBackground(ops->context, bigCur, 4u, 0xff000000u, false, nullptr));
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
        const int32_t curFastBefore = yudi_dpu81_stats[9];
        bigCur[3].geom.dx = 120u;
        assert(ops->presentWithBackground(ops->context, bigCur, 4u, 0xff000000u, true, nullptr));
        assert(yudi_dpu81_stats[9] == curFastBefore); // fell back to full program!
        mmio.clearFlush();
        assert(ops->pollLatched(ops->context, nullptr));
    }

    assert(gHostMmioActive == 0u && gHostMmioEnters == gHostMmioExits);

    // 10. DPU 8.1 DSPP_0/DSPP_1 PCC calibration suite (#797 / #821) + IOMallocZero & DpuMmioGuard integration
    {
        using namespace yudi_pcc;
        auto s3132 = [](double v) -> uint64_t {
            return uint64_t(int64_t(std::llround(v * double(1ull << 32))));
        };

        // 10a. Raw zeroed memory (simulating kernel IOMallocZero) -> initBackendStateDefaults() -> identity PCC output
        {
            alignas(BackendState) uint8_t rawBuf[sizeof(BackendState)];
            memset(rawBuf, 0, sizeof(rawBuf));
            auto *rawSt = reinterpret_cast<BackendState *>(rawBuf);
            initBackendStateDefaults(*rawSt);
            assert(rawSt->pccMode == 1u && rawSt->pccEncode && rawSt->pccNegative);
            assert(rawSt->nightShift.neutral());
            assert(rawSt->nightShift.correction() == uint32_t(kOne));
            assert(isIdentity(rawSt->nightShift.matrix()));
            assert(rawSt->pccState.neutral());
            assert(isIdentity(rawSt->pccState.gamma()));
            PanelPcc base{};
            base.dspps = 0x3u;
            const PanelPcc out = buildPanelPcc(base, rawSt->nightShift, rawSt->pccState, rawSt->pccEncode, rawSt->pccNegative);
            assert(same(out, base));
        }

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
        MockMmio pccMmio;
        pccMmio.mdss[kMdssUbwcDecHwVer / 4u] = 0x40000000u;
        pccMmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;
        pccMmio.mdp[(kIntf2Base + kIntfTimingEn) / 4u] = 1u;
        pccMmio.mdp[(kIntf1Base + kIntfFrameCount) / 4u] = 100u;
        pccMmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] = 100u;
        pccMmio.mdp[(kLmBases[1] + kLmOpMode) / 4u] = (1u << 31);
        resetBackend(pccMmio);
        assert(ops->start(ops->context, 2880u, 1800u, 120u));
        assert(gState->pccBaseCaptured && !gState->pccBroken);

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
            assert((pccMmio.mdp[pccReg(d, kPccOpMode) / 4u] & kPccEn) == kPccEn);
            assert(pccMmio.mdp[(kCtl0Base + kCtlDspp0Flush + 4u * d) / 4u] == kDsppFlushPcc);
            for (unsigned k = 0; k < 9u; ++k) {
                assert((pccMmio.mdp[pccReg(d, 0x10u + 4u * k) / 4u] & kPccWordMask) == firstWords[k]);
            }
        }
        for (unsigned k = 0; k < 9u; ++k) assert(yudi_dpu81_pcc_diag[7u + k] == firstWords[k]);

        assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
        for (unsigned d = 0; d < kDsppCount; ++d) {
            for (unsigned k = 0; k < 9u; ++k) {
                assert((pccMmio.mdp[pccReg(d, 0x10u + 4u * k) / 4u] & kPccWordMask) == strongerWords[k]);
            }
        }

        // A4. Out-of-range S31.32 rejected without mutating active state; all-zero blanking preserves state
        const uint64_t outOfRange[9] = {s3132(-4.5), 0, 0, 0, s3132(1.0), 0, 0, 0, s3132(1.0)};
        assert(yudi_dpu81_set_night_shift_matrix(outOfRange) == -536870206);
        assert((pccMmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);
        assert(yudi_dpu81_set_night_shift_matrix(blank) == 0);
        assert((pccMmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);

        // A5. setBrightnessCorrection scales active matrix; identity resets correction & restores boot PCC_EN=0
        assert(yudi_dpu81_set_brightness_correction(uint32_t(kOne / 2)) == 0);
        assert(yudi_dpu81_pcc_diag[5] == uint32_t(kOne / 2));
        assert((pccMmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) != strongerWords[0]);
        assert(yudi_dpu81_set_night_shift_matrix(unity) == 0);
        assert(yudi_dpu81_pcc_diag[5] == uint32_t(kOne));
        assert((pccMmio.mdp[pccReg(0u, kPccOpMode) / 4u] & kPccEn) == 0u);
        assert((pccMmio.mdp[pccReg(1u, kPccOpMode) / 4u] & kPccEn) == 0u);

        // A6. 120-byte ABI-2 swapSetColorMatrix offset rejection & valid matrix acceptance
        uint8_t abi2[120] = {};
        memcpy(abi2 + 24, first, sizeof(first));
        abi2[0] = 1u;
        assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == -536870201);
        abi2[0] = 0u;
        abi2[96] = 1u;
        assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == -536870201);
        abi2[96] = 0u;
        assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == 0);
        assert(yudi_dpu81_pcc_diag[6] == 1u);
        assert((pccMmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == firstWords[0]);
        memcpy(abi2 + 24, unity, sizeof(unity));
        assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == 0);
        assert(yudi_dpu81_pcc_diag[6] == 0u);
        assert((pccMmio.mdp[pccReg(0u, kPccOpMode) / 4u] & kPccEn) == 0u);

        // A7. Standby / panel-off, standby_mmio_ready=false, AND DpuMmioGuard gated (gHostMmioAllow=false)
        //     zero-MMIO deferral for ALL 4 yudi_dpu81_set_* C hooks + post-wake replay!
        gHostPanelOff = 1u;
        const uint32_t dsppBefore = pccMmio.dsppWrites;
        const uint32_t flushBefore = pccMmio.ctlFlushWrites;
        assert(yudi_dpu81_set_night_shift_matrix(first) == 0);
        assert(pccMmio.dsppWrites == dsppBefore && pccMmio.ctlFlushWrites == flushBefore);
        assert(gState->pccDirty);

        gHostPanelOff = 0u;
        gHostStandbyMmioReady = false;
        assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
        assert(pccMmio.dsppWrites == dsppBefore && pccMmio.ctlFlushWrites == flushBefore);
        assert(gState->pccDirty);
        gHostStandbyMmioReady = true;

        // DpuMmioGuard gated (DISP_CC clocks off): ALL 4 hooks MUST perform ZERO MMIO accesses!
        uint32_t gammaTbl[kGammaWords] = {};
        for (unsigned k = 0; k < kGammaEntries; ++k) {
            gammaTbl[1u + k] = k * 256u;
            gammaTbl[1u + kGammaChannelWords + k] = k * 192u;
            gammaTbl[1u + 2u * kGammaChannelWords + k] = k * 128u;
        }
        gState->pccMode = 2u;
        gHostMmioAllow = false;
        const uint32_t accBeforeGate = pccMmio.mdpAccesses;
        const uint32_t dropsBeforeGate = gState->mmioGuardDrops;
        assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
        assert(yudi_dpu81_set_brightness_correction(uint32_t(kOne)) == 0);
        memcpy(abi2 + 24, unity, sizeof(unity));
        assert(yudi_dpu81_set_swap_color_matrix(abi2, 0u, 0u) == 0);
        assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == 0);
        assert(pccMmio.mdpAccesses == accBeforeGate);
        assert(gState->mmioGuardDrops == dropsBeforeGate + 4u);
        assert(gState->pccDirty);
        gHostMmioAllow = true;

        // Restore neutral gamma while gated? No, verify blank(false) replays deferred PCC cleanly
        for (unsigned k = 0; k < kGammaEntries; ++k) {
            gammaTbl[1u + k] = k * 256u;
            gammaTbl[1u + kGammaChannelWords + k] = k * 256u;
            gammaTbl[1u + 2u * kGammaChannelWords + k] = k * 256u;
        }
        gHostMmioAllow = false;
        assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == 0);
        assert(pccMmio.mdpAccesses == accBeforeGate);
        gHostMmioAllow = true;
        gState->pccMode = 1u;

        assert(ops->blank(ops->context, false));
        assert(!gState->pccDirty);
        assert((pccMmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);
        assert((pccMmio.mdp[pccReg(1u, 0x10u) / 4u] & kPccWordMask) == strongerWords[0]);

        // A7b. GammaTable fit (dpu-pcc=1 rejects, dpu-pcc=2 fits scaled linear ramps & applies)
        for (unsigned k = 0; k < kGammaEntries; ++k) {
            gammaTbl[1u + k] = k * 256u;
            gammaTbl[1u + kGammaChannelWords + k] = k * 192u;
            gammaTbl[1u + 2u * kGammaChannelWords + k] = k * 128u;
        }
        assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == -536870201);
        gState->pccMode = 2u;
        assert(yudi_dpu81_set_night_shift_matrix(unity) == 0);
        assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == 0);
        assert((pccMmio.mdp[pccReg(0u, kPccCoef[0][0]) / 4u] & kPccWordMask) == 0x8000u);
        assert((pccMmio.mdp[pccReg(0u, kPccCoef[1][1]) / 4u] & kPccWordMask) == 0x6000u);
        assert((pccMmio.mdp[pccReg(0u, kPccCoef[2][2]) / 4u] & kPccWordMask) == 0x4000u);
        for (unsigned k = 0; k < kGammaEntries; ++k) {
            gammaTbl[1u + k] = k * 256u;
            gammaTbl[1u + kGammaChannelWords + k] = k * 256u;
            gammaTbl[1u + 2u * kGammaChannelWords + k] = k * 256u;
        }
        assert(yudi_dpu81_set_gamma_table(gammaTbl, uint32_t(sizeof(gammaTbl))) == 0);
        assert((pccMmio.mdp[pccReg(0u, kPccOpMode) / 4u] & kPccEn) == 0u);
        gState->pccMode = 1u;

        // A8. Interleaved 4-layer present + deferred PCC wake replay + pollLatched:
        //     pendingFlushMask MUST NEVER include kCtlFlushDspp!
        gHostMmioAllow = false;
        assert(yudi_dpu81_set_night_shift_matrix(first) == 0);
        assert(gState->pccDirty);
        gHostMmioAllow = true;

        native_dpu::LayerDesc fl4[4]{};
        fl4[0] = makeDesktop(0u, true);
        fl4[1] = makeCursor(100u, 100u, 300u, 200u);
        fl4[1].iova = 0x16000000u;
        fl4[2] = makeVideo(0u, false, 709u, 1920u, 1080u, 400u, 300u, 1920u, 1080u);
        fl4[3] = makeCursor(1420u, 500u, 64u, 64u);
        assert(ops->presentWithBackground(ops->context, fl4, 4u, 0xff000000u, false, nullptr));
        assert(!gState->pccDirty);
        assert((pccMmio.mdp[pccReg(0u, 0x10u) / 4u] & kPccWordMask) == firstWords[0]);
        const uint32_t savedMask = gState->pendingFlushMask;
        assert(savedMask != 0u && (savedMask & kCtlFlushDspp) == 0u);
        assert(yudi_dpu81_set_night_shift_matrix(stronger) == 0);
        assert(gState->pendingFlushMask == savedMask);
        assert((pccMmio.mdp[(kCtl0Base + kCtlFlush) / 4u] & kCtlFlushDspp) != 0u);
        // Clearing pipe/LM bits while leaving kCtlFlushDspp set lets pollLatched succeed!
        pccMmio.mdp[(kCtl0Base + kCtlFlush) / 4u] = kCtlFlushDspp;
        pccMmio.mdp[(kIntf1Base + kIntfFrameCount) / 4u] += 2u;
        pccMmio.mdp[(kIntf2Base + kIntfFrameCount) / 4u] += 2u;
        assert(ops->pollLatched(ops->context, nullptr));
        assert(gState->pendingFlushMask == 0u);

        // A9. Corrupt readback triggers rollback and 3-strike pccBroken lockout
        pccMmio.corruptPccWrite = true;
        const uint32_t prevApplies = gState->pccApplies;
        for (unsigned strike = 1u; strike <= 3u; ++strike) {
            const uint64_t *m = (strike & 1u) ? first : unity;
            assert(yudi_dpu81_set_night_shift_matrix(m) == 0);
            assert(gState->pccFailCount == strike);
            assert(gState->pccApplies == prevApplies);
        }
        assert(gState->pccBroken && yudi_dpu81_pcc_diag[3] == 1u);
        assert(yudi_dpu81_set_night_shift_matrix(first) == -536870201);
        pccMmio.corruptPccWrite = false;
    }

    // 11. Live 4-layer CTL_0 -> External DP CTL_1 DMA2/3 pipe handover + QoS skip + 4-layer recovery
    {
        MockMmio dpMmio;
        initBootMmio(dpMmio);
        resetBackend(dpMmio);
        assert(ops->start(ops->context, 2880u, 1800u, 120u));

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
        assert((dpMmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == extFetchBits);

        // 11a. Fail-closed CTL_FLUSH timeout while INTF_1 active: acquire returns false and restores state cleanly.
        const uint32_t preTimeoutPlanCount = gState->lastPlan.count;
        const uint32_t preTimeoutFlushMask = gState->pendingFlushMask;
        const uint32_t preTimeoutUsedPipes = gState->usedPipeMask;
        dpMmio.ctlFlushAutoClear = 0u;
        assert(!yudi_dpu81_acquire_external_pipes(true));
        assert(!gState->externalPipesReserved);
        assert(gState->lastPlan.count == preTimeoutPlanCount);
        assert(gState->pendingFlushMask == preTimeoutFlushMask);
        assert(gState->usedPipeMask == preTimeoutUsedPipes);
        assert(ops->canScanout(ops->context, fourLayers, 4u));

        // 11a2. Real clamshell / internal panel standby (gHostMmioAllow=false, gHostClocksAllow=true, INTF_1==0):
        //       acquire MUST still detach DMA2/3 in CTL_0 hardware registers and trim lastPlan!
        dpMmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 0u;
        dpMmio.ctlFlushAutoClear = 0u;
        gHostMmioAllow = false;
        gHostClocksAllow = true;
        assert(yudi_dpu81_acquire_external_pipes(true));
        assert(gState->externalPipesReserved);
        assert((dpMmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == 0u);
        for (unsigned i = 0; i < gState->lastPlan.count; ++i) {
            assert(gState->lastPlan.items[i].pipe < 6u);
        }
        assert((gState->usedPipeMask & ((1u << 6) | (1u << 7))) == 0u);
        assert(yudi_dpu81_acquire_external_pipes(false));
        gHostMmioAllow = true;
        dpMmio.mdp[(kIntf1Base + kIntfTimingEn) / 4u] = 1u;
        dpMmio.clearFlush();
        (void)ops->pollLatched(ops->context, nullptr);

        // 11b. Successful handover: re-present 4 layers, then acquire external pipes with bounded CTL_FLUSH latch.
        assert(ops->presentWithBackground(ops->context, fourLayers, 4u, 0xff000000u, false, nullptr));
        assert((dpMmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == extFetchBits);
        dpMmio.ctlFlushAutoClear = 3u;
        assert(yudi_dpu81_acquire_external_pipes(true));
        assert(gState->externalPipesReserved);
        assert((dpMmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == 0u);
        assert(!ops->canScanout(ops->context, fourLayers, 4u));
        assert(ops->canScanout(ops->context, fourLayers, 3u));
        dpMmio.clearFlush();
        (void)ops->pollLatched(ops->context, nullptr);
        assert(ops->presentWithBackground(ops->context, fourLayers, 3u, 0xff000000u, false, nullptr));
        assert((dpMmio.mdp[(kCtl0Base + kCtlFetchPipeActive) / 4u] & extFetchBits) == 0u);

        // 11c. applySm8475AllPipesQos must NOT touch pipes 6..7 (DMA2/3) while external DP owns them!
        dpMmio.mdp[(kPipeBases[6] + kSsppDangerLut) / 4u] = 0xdeadbeefu;
        dpMmio.mdp[(kPipeBases[7] + kSsppDangerLut) / 4u] = 0xcafebabeu;
        {
            DpuMmioGuard guard;
            assert(guard.entered());
            applySm8475AllPipesQos(*gState);
        }
        assert(dpMmio.mdp[(kPipeBases[6] + kSsppDangerLut) / 4u] == 0xdeadbeefu);
        assert(dpMmio.mdp[(kPipeBases[7] + kSsppDangerLut) / 4u] == 0xcafebabeu);

        // 11c2. P1-2: Internal present()/blank(true)/stop() while externalPipesReserved==true MUST
        //       perform ZERO writes to DMA2/3 SSPP registers (0x28000..0x2bfff)!
        dpMmio.clearFlush();
        (void)ops->pollLatched(ops->context, nullptr);
        gState->usedPipeMask |= (1u << 6) | (1u << 7); // simulate stale mask bit
        const uint32_t dma23Before = dpMmio.dma23Writes;
        assert(ops->presentWithBackground(ops->context, fourLayers, 2u, 0xff000000u, false, nullptr));
        dpMmio.clearFlush();
        (void)ops->pollLatched(ops->context, nullptr);
        assert(ops->blank(ops->context, true));
        dpMmio.clearFlush();
        (void)ops->pollLatched(ops->context, nullptr);
        ops->stop(ops->context);
        assert(dpMmio.dma23Writes == dma23Before);
        assert(ops->start(ops->context, 2880u, 1800u, 120u));
        assert(dpMmio.dma23Writes == dma23Before);

        // 11d. Release external pipes -> 4-layer internal composition and all-8-pipe QoS restored!
        assert(yudi_dpu81_acquire_external_pipes(false));
        assert(!gState->externalPipesReserved);
        assert(ops->canScanout(ops->context, fourLayers, 4u));
        {
            DpuMmioGuard guard;
            assert(guard.entered());
            applySm8475AllPipesQos(*gState);
        }
        assert(dpMmio.mdp[(kPipeBases[6] + kSsppDangerLut) / 4u] == 0x03ffffffu);
        assert(dpMmio.mdp[(kPipeBases[7] + kSsppDangerLut) / 4u] == 0x03ffffffu);
    }

    assert(gHostMmioActive == 0u && gHostMmioEnters == gHostMmioExits);
    delete gState;
    gState = nullptr;
    printf("YUDI_DPU81_CONTRACT_HOST_TEST_PASS (4-layer + underlay + qseed4 + csc10 + fp16 + l10r + seam-sweep + dual-dsi + mmio-guard + pcc-821 + ext-pipe-handover + negatives)\n");
    return 0;
}
