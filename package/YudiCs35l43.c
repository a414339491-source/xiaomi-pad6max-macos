/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* 8x CS35L43 I2C register program runner for Xiaomi Pad 6 Max 14 (yudi). */
#include "YudiCs35l43.h"
#include "YudiSpeakerRoute.h"

typedef struct { YCs35Step *p; unsigned n; } YP;
static void w(YP *p, uint32_t reg, uint32_t value) {
    if (p->n < YUDI_CS35_MAX_STEPS) p->p[p->n++] = (YCs35Step){YCs35Write, reg, 0, value};
}
static void u(YP *p, uint32_t reg, uint32_t mask, uint32_t value) {
    if (p->n < YUDI_CS35_MAX_STEPS) p->p[p->n++] = (YCs35Step){YCs35Update, reg, mask, value & mask};
}
static void r(YP *p, uint32_t reg) {
    if (p->n < YUDI_CS35_MAX_STEPS) p->p[p->n++] = (YCs35Step){YCs35Read, reg, 0, 0};
}
static void d(YP *p, uint32_t ms) {
    if (p->n < YUDI_CS35_MAX_STEPS) p->p[p->n++] = (YCs35Step){YCs35DelayMs, 0, 0, ms};
}

unsigned ycs35_init_program_rot(YCs35Step *out, unsigned amp, unsigned gain_db, unsigned degrees)
{
    const YudiSpkAmp *info = yudi_spk_amp(amp);
    const uint32_t vpbr = yudi_spk_vpbr_config(amp);
    if (!out || !info || !vpbr) return 0;
    gain_db = yudi_spk_clamp_gain(gain_db);
    YP p = {out, 0};
    r(&p, YCS35_DEVID);
    r(&p, YCS35_REVID);
    /* Cirrus CS35L43 post-reset errata. */
    w(&p, YCS35_TST_DAC_MSM_CONFIG, 0x11330000u);
    w(&p, YCS35_BST_RSVD_1, 0x50000802u);
    /* Mask IRQs; driver polls status registers. */
    w(&p, YCS35_IRQ1_MASK_1, 0xffffffffu);
    w(&p, YCS35_IRQ1_MASK_2, 0xffffffffu);
    w(&p, YCS35_IRQ1_MASK_3, 0xffffffffu);
    /* DC watchdog enabled, threshold 1. */
    u(&p, YCS35_ALIVE_DCIN_WD, 0x7fu, (1u << 1) | 1u);
    /* 4 A boost peak current, SDOUT hi-Z when unused, GPIO2 push-pull active low, VPBR. */
    u(&p, YCS35_BST_IPK_CTL, 0x7fu, (4000u - 1600u) / 50u + 0x10u);
    u(&p, YCS35_ASP_CONTROL3, 0x3u, 0x3u);
    u(&p, YCS35_GPIO_PAD_CONTROL, 0x07000000u, 4u << 24);
    u(&p, YCS35_VPBR_CONFIG, 0x00ffff1fu, vpbr);
    u(&p, YCS35_BLOCK_ENABLES2, 0x1000u, 0x1000u);
    /* I2S slave, 16-bit slots & words, 48 kHz. */
    u(&p, YCS35_ASP_CONTROL2, 0xff000000u | 0x700u | 0x40u | 0x10u | 0x4u | 0x1u, (16u << 24) | (2u << 8));
    u(&p, YCS35_ASP_DATA_CONTROL5, 0x3fu, 16u);
    u(&p, YCS35_GLOBAL_SAMPLE_RATE, 0x1fu, 0x03u);
    /* Lock PLL to 1.536 MHz BCLK (ref select 0, freq code 0x1b, FS mon 71/115). */
    u(&p, YCS35_REFCLK_INPUT, 0x800u, 0x800u);
    u(&p, YCS35_REFCLK_INPUT, 0x7e0u, 0x1bu << 5);
    u(&p, YCS35_REFCLK_INPUT, 0x10u, 0);
    u(&p, YCS35_REFCLK_INPUT, 0x7u, 0);
    u(&p, YCS35_REFCLK_INPUT, 0x800u, 0);
    u(&p, YCS35_REFCLK_INPUT, 0x10u, 0x10u);
    w(&p, YCS35_FS_MON_0, 71u | (115u << 12));
    /* Route ASP RX1 -> DACPCM1 directly; select Left/Right slot; gain; 4 ms soft ramp. */
    u(&p, YCS35_DACPCM1_INPUT, 0x3fu, 0x08u);
    u(&p, YCS35_ASP_FRAME_CONTROL5, 0x3fu, yudi_spk_slot_for_rotation(amp, degrees));
    u(&p, YCS35_AMP_GAIN, 0x3e0u, gain_db << 5);
    u(&p, YCS35_AMP_CTRL, 0x7u, 4u);
    return p.n;
}

unsigned ycs35_init_program(YCs35Step *out, unsigned amp, unsigned gain_db)
{
    return ycs35_init_program_rot(out, amp, gain_db, 0u);
}

unsigned ycs35_slot_program(YCs35Step *out, unsigned slot)
{
    if (!out || slot > 1u) return 0;
    YP p = {out, 0};
    u(&p, YCS35_ASP_FRAME_CONTROL5, 0x3fu, slot);
    return p.n;
}

unsigned ycs35_power_up_program(YCs35Step *out)
{
    YP p = {out, 0};
    u(&p, YCS35_ASP_ENABLES1, 1u << 16, 1u << 16);
    w(&p, YCS35_TEST_KEY, 0x55u);
    w(&p, YCS35_TEST_KEY, 0xaau);
    w(&p, 0x2084u, 0x000f1aa0u);
    w(&p, YCS35_TEST_KEY, 0xccu);
    w(&p, YCS35_TEST_KEY, 0x33u);
    w(&p, YCS35_GLOBAL_ENABLES, 1u);
    u(&p, YCS35_BLOCK_ENABLES, 1u, 1u);
    return p.n;
}

unsigned ycs35_power_down_program(YCs35Step *out)
{
    YP p = {out, 0};
    u(&p, YCS35_BLOCK_ENABLES, 1u, 0);
    w(&p, YCS35_TEST_KEY, 0x55u);
    w(&p, YCS35_TEST_KEY, 0xaau);
    w(&p, 0x2084u, 0x000f1aa3u);
    w(&p, YCS35_TEST_KEY, 0xccu);
    w(&p, YCS35_TEST_KEY, 0x33u);
    d(&p, 2);
    w(&p, YCS35_GLOBAL_ENABLES, 0);
    u(&p, YCS35_ASP_ENABLES1, 1u << 16, 0);
    return p.n;
}

unsigned ycs35_status_program(YCs35Step *out)
{
    YP p = {out, 0};
    r(&p, YCS35_IRQ1_EINT_1);
    r(&p, YCS35_IRQ1_EINT_2);
    w(&p, YCS35_IRQ1_EINT_1, 0xffffffffu);
    w(&p, YCS35_IRQ1_EINT_2, 0xffffffffu);
    return p.n;
}

void ycs35_run_start(YCs35Run *r, const YCs35Step *steps, unsigned count)
{
    r->steps = steps;
    r->count = count;
    r->index = 0;
    r->phase = 0;
    r->read_count = 0;
    r->pending = 0;
    for (unsigned i = 0; i < 4; ++i) r->reads[i] = 0;
}

static void be32(uint8_t *b, uint32_t v)
{
    b[0] = (uint8_t)(v >> 24);
    b[1] = (uint8_t)(v >> 16);
    b[2] = (uint8_t)(v >> 8);
    b[3] = (uint8_t)v;
}

int ycs35_run_next(YCs35Run *r, YCs35Action *a)
{
    a->length = a->read_length = a->delay_ms = 0;
    if (r->index >= r->count) return YCs35Finished;
    const YCs35Step *s = &r->steps[r->index];
    if (r->phase == 4) {
        be32(a->bytes, s->reg);
        be32(a->bytes + 4, r->pending);
        a->length = 8;
        r->phase = 2;
        return YCs35Transfer;
    }
    switch (s->op) {
    case YCs35DelayMs:
        a->delay_ms = s->value;
        r->index++;
        return YCs35Wait;
    case YCs35Write:
        be32(a->bytes, s->reg);
        be32(a->bytes + 4, s->value);
        a->length = 8;
        r->phase = 2;
        return YCs35Transfer;
    case YCs35Update:
    case YCs35Read:
        be32(a->bytes, s->reg);
        a->length = 4;
        a->read_length = 4;
        r->phase = (s->op == YCs35Update) ? 1 : 3;
        return YCs35Transfer;
    default:
        r->index++;
        return YCs35Finished;
    }
}

void ycs35_run_result(YCs35Run *r, uint32_t value)
{
    if (r->index >= r->count) return;
    const YCs35Step *s = &r->steps[r->index];
    if (r->phase == 1) {
        r->pending = (value & ~s->mask) | (s->value & s->mask);
        r->phase = 4;
        return;
    }
    if (r->phase == 3 && r->read_count < 4) {
        r->reads[r->read_count++] = value;
    }
    r->phase = 0;
    r->index++;
}
