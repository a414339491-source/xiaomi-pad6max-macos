/* SPDX-License-Identifier: GPL-2.0-only */
/* ASan+UBSan host test for SM8475 VPU 2.0 suspend/resume register sequencing (AT-3):
 * - IrisCore power_on() calls qcom_iris_vpu2_unhalt (0xc0014) strictly after controller+hw on and before WRAPPER_PRESET (0xb0088).
 * - qcom_iris_vpu_power_off_controller() pulses DEBUG_BRIDGE_LPI_CONTROL 7 -> 0, never writes NEO-only 0xc0018,
 *   and completes the full sequence even when intermediate LPI status polls time out.
 * - IrisCore power_off() never writes VPU3-only 0x1f000 AON NOC reset.
 * - Optional Sm8550VideoCc dual-reset check (-DWITH_SM8550_VIDEO_CC=1): reset_ahb2axi_bridge on both on & off.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "QcomIrisCore.h"
#include "QcomIrisVpu.h"
#ifdef WITH_SM8550_VIDEO_CC
#include "Sm8550VideoCc.h"
#endif

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "vpu2_pm: FAILED %s:%d: %s\n", __FILE__, __LINE__, #x); abort(); } } while (0)

enum { MaxLog = 256 };

struct VpuWrite {
    uint32_t offset;
    uint32_t value;
};

struct FakeVpu {
    uint32_t ctlAxiClkCfg;
    uint32_t intrMask;
    bool lpiTimeout;
    bool ctrlOn;
    bool hwOn;
    unsigned ctrlOnCount;
    unsigned hwOnCount;
    unsigned hwOffCount;
    unsigned ctrlOffCount;
    unsigned unhaltAfterHwOnCount;
    unsigned presetAfterUnhaltCount;
    unsigned totalDelayUs;
    struct VpuWrite writes[MaxLog];
    unsigned writeCount;
};

static uint32_t fake_vpu_read(void *ctx, uint32_t off)
{
    struct FakeVpu *v = (struct FakeVpu *)ctx;
    if (off == 0xc0014u) return v->ctlAxiClkCfg;
    if (off == 0xb0010u) return v->intrMask;
    if (off == 0xe0004u || off == 0xb0060u) return v->lpiTimeout ? 0u : 1u;
    if (off == 0xb0058u) return v->lpiTimeout ? 0xffffffffu : 0u;
    return 0u;
}

static void fake_vpu_write(void *ctx, uint32_t off, uint32_t val)
{
    struct FakeVpu *v = (struct FakeVpu *)ctx;
    /* Never write NEO-only WRAPPER_TZ_QNS4PDXFIFO_RESET (0xc0018) or VPU3-only AON_MVP_NOC_RESET (0x1f000) */
    CHECK(off != 0xc0018u);
    CHECK(off != 0x1f000u);
    if (v->writeCount < MaxLog) {
        v->writes[v->writeCount].offset = off;
        v->writes[v->writeCount].value = val;
        ++v->writeCount;
    }
    if (off == 0xc0014u) {
        v->ctlAxiClkCfg = val;
        if (v->ctrlOn && v->hwOn && (val & 3u) == 0u) ++v->unhaltAfterHwOnCount;
    } else if (off == 0xb0088u) {
        if (v->unhaltAfterHwOnCount > v->presetAfterUnhaltCount) ++v->presetAfterUnhaltCount;
    } else if (off == 0xb0010u) {
        v->intrMask = val;
    }
}

static void fake_vpu_delay(void *ctx, unsigned us)
{
    struct FakeVpu *v = (struct FakeVpu *)ctx;
    v->totalDelayUs += us;
}

static int op_ctrl_on(void *ctx) { struct FakeVpu *v = (struct FakeVpu *)ctx; v->ctrlOn = true; ++v->ctrlOnCount; return 0; }
static int op_hw_on(void *ctx) { struct FakeVpu *v = (struct FakeVpu *)ctx; CHECK(v->ctrlOn); v->hwOn = true; ++v->hwOnCount; return 0; }
static int op_hw_mode(void *ctx) { (void)ctx; return 0; }
static void op_hw_off(void *ctx) { struct FakeVpu *v = (struct FakeVpu *)ctx; v->hwOn = false; ++v->hwOffCount; }
static void op_ctrl_off(void *ctx) { struct FakeVpu *v = (struct FakeVpu *)ctx; v->ctrlOn = false; ++v->ctrlOffCount; }
static int op_load_fw(void *ctx) { (void)ctx; return 0; }
static void op_unload_fw(void *ctx) { (void)ctx; }
static int op_remote_state(void *ctx, bool resume) { (void)ctx; (void)resume; return 0; }
static void op_irq(void *ctx) { (void)ctx; }
static bool op_wait_init(void *ctx, unsigned ms) { (void)ctx; (void)ms; return false; }
static void op_signal_init(void *ctx) { (void)ctx; }
static void op_sched(void *ctx, unsigned ms) { (void)ctx; (void)ms; }
static uint64_t op_now_ms(void *ctx) { (void)ctx; return 1000u; }
static void op_log(void *ctx, const char *msg) { (void)ctx; (void)msg; }

static void test_vpu2_controller_power_off(bool lpiTimeout)
{
    struct FakeVpu v;
    memset(&v, 0, sizeof v);
    v.lpiTimeout = lpiTimeout;
    const struct qcom_iris_vpu_io io = {&v, fake_vpu_read, fake_vpu_write, fake_vpu_delay};

    qcom_iris_vpu_power_off_controller(&io);

    /* Verify exact register sequence: X2RPMH -> AON_LPI(1) -> CPU_NOC_LPI(1) -> DBG_BRIDGE(7) -> DBG_BRIDGE(0) -> CTL_AXI(3) -> CTL_AXI(0) */
    int idxX2 = -1, idxAon = -1, idxCpu = -1, idxDbg7 = -1, idxDbg0 = -1, idxHalt = -1, idxUnhalt = -1;
    for (unsigned i = 0; i < v.writeCount; ++i) {
        const uint32_t o = v.writes[i].offset, val = v.writes[i].value;
        CHECK(o != 0xc0018u);
        if (o == 0xa0168u && val == 3u && idxX2 < 0) idxX2 = (int)i;
        if (o == 0xe0000u && val == 1u && idxAon < 0) idxAon = (int)i;
        if (o == 0xb005cu && val == 1u && idxCpu < 0) idxCpu = (int)i;
        if (o == 0xb0054u && val == 7u && idxDbg7 < 0) idxDbg7 = (int)i;
        if (o == 0xb0054u && val == 0u && idxDbg7 >= 0 && idxDbg0 < 0) idxDbg0 = (int)i;
        if (o == 0xc0014u && val == 3u && idxHalt < 0) idxHalt = (int)i;
        if (o == 0xc0014u && val == 0u && idxHalt >= 0 && idxUnhalt < 0) idxUnhalt = (int)i;
    }
    CHECK(idxX2 >= 0 && idxAon > idxX2 && idxCpu > idxAon);
    CHECK(idxDbg7 > idxCpu && idxDbg0 > idxDbg7);
    CHECK(idxHalt > idxDbg0 && idxUnhalt > idxHalt);
}

static void test_vpu2_unhalt_and_core_resume(void)
{
    struct FakeVpu v;
    memset(&v, 0, sizeof v);
    v.ctlAxiClkCfg = 0x13u; /* CTL_AXI_CLK_HALT | CTL_CLK_HALT + upper bit 0x10 preserved */
    const struct qcom_iris_vpu_io io = {&v, fake_vpu_read, fake_vpu_write, fake_vpu_delay};

    qcom_iris_vpu2_unhalt(&io);
    CHECK(v.ctlAxiClkCfg == 0x10u);
    CHECK(v.totalDelayUs == 20u);

    /* Verify IrisCore power_on -> unhalt before preset -> power_off (via qcom_iris_core_init) */
    memset(&v, 0, sizeof v);
    v.ctlAxiClkCfg = 3u;
    struct qcom_iris_core *core = (struct qcom_iris_core *)calloc(1, sizeof *core);
    CHECK(core != NULL);
    const struct qcom_iris_core_ops ops = {
        .context = &v,
        .power_on_controller = op_ctrl_on,
        .power_on_hardware = op_hw_on,
        .set_hwmode = op_hw_mode,
        .power_off_hardware = op_hw_off,
        .power_off_controller = op_ctrl_off,
        .load_firmware = op_load_fw,
        .unload_firmware = op_unload_fw,
        .set_remote_state = op_remote_state,
        .enable_irq = op_irq,
        .disable_irq = op_irq,
        .wait_init = op_wait_init,
        .signal_init = op_signal_init,
        .schedule_recovery = op_sched,
        .schedule_suspend = op_sched,
        .now_ms = op_now_ms,
        .log = op_log,
    };
    uint8_t *fakeUc = (uint8_t *)calloc(1, QCOM_IRIS_QUEUE_BYTES);
    CHECK(fakeUc != NULL);
    const struct qcom_iris_queues q = {fakeUc, 0x10000000u};
    qcom_iris_queues_init(&q, NULL);
    qcom_iris_core_setup(core, &ops, &io, &q, NULL, 0, 2);

    /* First init: power_on runs ctrl_on -> hw_on -> vpu2_unhalt(0xc0014) -> vpu_preset(0xb0088),
     * then qcom_iris_vpu_boot times out (CTRL_STATUS=0), exercising power_off too! */
    int rc = qcom_iris_core_init(core);
    CHECK(rc != 0);
    CHECK(v.ctrlOnCount == 1u && v.hwOnCount == 1u);
    CHECK(v.unhaltAfterHwOnCount == 1u);
    CHECK(v.presetAfterUnhaltCount == 1u);
    CHECK(v.hwOffCount == 1u && v.ctrlOffCount == 1u);

    /* Second init (resume): ctlAxiClkCfg halted again -> unhalt MUST run again before preset! */
    v.ctlAxiClkCfg = 3u;
    rc = qcom_iris_core_init(core);
    CHECK(rc != 0);
    CHECK(v.ctrlOnCount == 2u && v.hwOnCount == 2u);
    CHECK(v.unhaltAfterHwOnCount == 2u);
    CHECK(v.presetAfterUnhaltCount == 2u);
    free(fakeUc);
    free(core);
}

#ifdef WITH_SM8550_VIDEO_CC
struct FakeCc {
    uint32_t gccRegs[0x20000];
    uint32_t ccRegs[0x10000];
    struct {
        int win;
        uint32_t off;
        uint32_t val;
    } log[MaxLog];
    unsigned logCount;
    unsigned delayUs;
};

static uint32_t cc_rd(void *ctx, enum sm8550_video_cc_window w, uint32_t off)
{
    struct FakeCc *c = (struct FakeCc *)ctx;
    uint32_t v = (w == Sm8550VideoGcc) ? c->gccRegs[off >> 2] : c->ccRegs[off >> 2];
    /* Model GDSC PWR_ON bit 31 following !SW_COLLAPSE (bit 0) */
    if (w == Sm8550VideoCc && (off == 0x804cu || off == 0x809cu)) {
        if ((v & 1u) == 0u) v |= (1u << 31);
        else v &= ~(1u << 31);
    }
    /* Model PLL lock bit 31 when PllOpmode (pll + 0x04) has PLL_RUN (1) */
    if (w == Sm8550VideoCc && (off == 0x0000u || off == 0x1000u)) {
        if (c->ccRegs[(off + 0x04u) >> 2] & 1u) v |= (1u << 31);
    }
    /* Model CBCR CLK_OFF bit 31 following !ENABLE (bit 0) */
    if ((w == Sm8550VideoGcc && (off == 0x42004u || off == 0x42028u || off == 0x42018u)) ||
        (w == Sm8550VideoCc && (off == 0x8064u || off == 0x80b0u || off == 0x80e4u || off == 0x8114u || off == 0x8130u))) {
        if (v & 1u) v &= ~(1u << 31);
        else v |= (1u << 31);
    }
    return v;
}

static void cc_wr(void *ctx, enum sm8550_video_cc_window w, uint32_t off, uint32_t val)
{
    struct FakeCc *c = (struct FakeCc *)ctx;
    /* RCG_CMD_UPDATE (bit 0) self-clears once latched by hardware */
    const uint32_t stored = (w == Sm8550VideoCc && off == 0x8000u) ? (val & ~1u) : val;
    if (w == Sm8550VideoGcc) c->gccRegs[off >> 2] = stored;
    else c->ccRegs[off >> 2] = stored;
    if (c->logCount < MaxLog) {
        c->log[c->logCount].win = (int)w;
        c->log[c->logCount].off = off;
        c->log[c->logCount].val = val;
        ++c->logCount;
    }
}

static void cc_delay(void *ctx, unsigned us)
{
    struct FakeCc *c = (struct FakeCc *)ctx;
    c->delayUs += us;
}

static void check_dual_ares(const struct FakeCc *c, unsigned startIdx)
{
    int idxAxiAssert = -1, idxMvs0cAssert = -1, idxMvs0cDeassert = -1, idxAxiDeassert = -1;
    for (unsigned i = startIdx; i < c->logCount; ++i) {
        const int w = c->log[i].win;
        const uint32_t o = c->log[i].off, v = c->log[i].val;
        if (w == Sm8550VideoGcc && o == 0x42018u && (v & 4u) && idxAxiAssert < 0) idxAxiAssert = (int)i;
        if (w == Sm8550VideoCc && o == 0x8064u && (v & 4u) && idxAxiAssert >= 0 && idxMvs0cAssert < 0) idxMvs0cAssert = (int)i;
        if (w == Sm8550VideoCc && o == 0x8064u && !(v & 4u) && idxMvs0cAssert >= 0 && idxMvs0cDeassert < 0) idxMvs0cDeassert = (int)i;
        if (w == Sm8550VideoGcc && o == 0x42018u && !(v & 4u) && idxMvs0cDeassert >= 0 && idxAxiDeassert < 0) idxAxiDeassert = (int)i;
    }
    CHECK(idxAxiAssert >= 0 && idxMvs0cAssert > idxAxiAssert);
    CHECK(idxMvs0cDeassert > idxMvs0cAssert && idxAxiDeassert > idxMvs0cDeassert);
}

static void test_sm8550_video_cc_dual_ares(void)
{
    struct FakeCc *c = (struct FakeCc *)calloc(1, sizeof *c);
    CHECK(c != NULL);
    const struct sm8550_video_cc_io io = {c, cc_rd, cc_wr, cc_delay};
    struct sm8550_video_cc_state s;
    memset(&s, 0, sizeof s);

    CHECK(sm8550_video_cc_configure(&io, &s, 720000000u));
    const unsigned onStart = c->logCount;
    CHECK(sm8550_video_cc_controller_on(&io, &s));
    check_dual_ares(c, onStart);

    const unsigned offStart = c->logCount;
    sm8550_video_cc_controller_off(&io, &s);
    check_dual_ares(c, offStart);

    free(c);
}
#endif

int main(void)
{
    test_vpu2_controller_power_off(false);
    test_vpu2_controller_power_off(true);
    test_vpu2_unhalt_and_core_resume();
#ifdef WITH_SM8550_VIDEO_CC
    test_sm8550_video_cc_dual_ares();
    printf("yudi_video_vpu2_pm_host_test: VPU2 unhalt + LPI + Sm8550VideoCc dual ARES PASS\n");
#else
    printf("yudi_video_vpu2_pm_host_test: VPU2 unhalt + LPI PASS\n");
#endif
    return 0;
}
