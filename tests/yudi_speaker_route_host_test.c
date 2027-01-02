/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host tests: yudi 8-speaker stereo route, CS35L43 slot/VPBR/gain, AudioReach L/R layout. */
#include <assert.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "YudiSpeakerRoute.h"
#include "YudiCs35l43.h"
#include "YudiAudioReach.h"
#include "ShengGpr.h"

static uint32_t gpr_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
int gpr_decode(const uint8_t *in, uint32_t length, GprPacket *p) {
    if (!in || !p || length < GPR_HEADER_BYTES) return -1;
    const uint32_t h0 = gpr_le32(in);
    const uint32_t hdr_bytes = ((h0 >> 4) & 0xfu) * 4u;
    const uint32_t pkt_bytes = (h0 >> 8) & 0xfffu;
    if ((h0 & 0xfu) != GPR_VERSION || hdr_bytes != GPR_HEADER_BYTES || pkt_bytes > length || pkt_bytes < hdr_bytes) {
        return -1;
    }
    const uint32_t dom = gpr_le32(in + 4);
    p->dst_domain = (uint8_t)(dom & 0xffu);
    p->src_domain = (uint8_t)((dom >> 8) & 0xffu);
    p->src_port = gpr_le32(in + 8);
    p->dst_port = gpr_le32(in + 12);
    p->token = gpr_le32(in + 16);
    p->opcode = gpr_le32(in + 20);
    p->payload = in + hdr_bytes;
    p->payload_bytes = pkt_bytes - hdr_bytes;
    return GprOk;
}

static int step_value(const YCs35Step *s, unsigned n, uint32_t reg, uint32_t *out)
{
    for (unsigned i = 0; i < n; ++i) {
        if ((s[i].op == YCs35Update || s[i].op == YCs35Write) && s[i].reg == reg) {
            *out = s[i].value;
            return 1;
        }
    }
    return 0;
}

static void test_topology_and_slots(void)
{
    static const char *const names[8] = {"TLH", "TLL", "TRL", "TRH", "BLH", "BLL", "BRL", "BRH"};
    static const uint8_t rst[8] = {1, 3, 103, 106, 87, 108, 92, 128};
    unsigned left = 0, right = 0;
    for (unsigned amp = 0; amp < YUDI_SPK_AMPS; ++amp) {
        const YudiSpkAmp *a = yudi_spk_amp(amp);
        assert(a);
        assert(strcmp(a->name, names[amp]) == 0);
        assert(a->bus == (amp >> 2));
        assert(a->addr == (uint8_t)(0x40u + (amp & 3u)));
        assert(a->reset_gpio == rst[amp]);
        assert(a->slot == yudi_spk_slot(amp));
        assert(a->slot == ycs35_slot(amp));
        assert(a->vpbr_thld == ((amp < 4u) ? 8u : 7u));
        assert(yudi_spk_vpbr_config(amp) == ((5u << 12) | (3u << 8) | a->vpbr_thld));
        if (a->slot == YudiSpkLeft) left |= 1u << amp;
        else right |= 1u << amp;
        assert(ycs35_bus(amp) == a->bus);
        assert(ycs35_addr(amp) == a->addr);
    }
    assert(yudi_spk_amp(8) == 0);
    assert(left == YUDI_SPK_LEFT_MASK);
    assert(right == YUDI_SPK_RIGHT_MASK);
    assert((left | right) == YUDI_SPK_ALL_MASK);
    assert((left & right) == 0);
}

static void test_id_gain_and_fail_closed(void)
{
    assert(yudi_spk_id_ok(0x35a42u, 0xa1u));
    assert(yudi_spk_id_ok(0x35a42u, 0x1a1u));
    assert(!yudi_spk_id_ok(0x35a40u, 0xa1u));
    assert(!yudi_spk_id_ok(0x35a42u, 0xa0u));
    assert(yudi_spk_clamp_gain(16) == 16);
    assert(yudi_spk_clamp_gain(18) == 18);
    assert(yudi_spk_clamp_gain(19) == 18);
    assert(yudi_spk_clamp_gain(255) == 18);
    assert(!yudi_spk_stereo_ready(0));
    assert(!yudi_spk_stereo_ready(YUDI_SPK_LEFT_MASK));
    assert(!yudi_spk_stereo_ready(YUDI_SPK_RIGHT_MASK));
    assert(!yudi_spk_stereo_ready(0x01u));
    assert(yudi_spk_stereo_ready(0x05u)); /* TLH + TRL */
    assert(yudi_spk_stereo_ready(YUDI_SPK_ALL_MASK));
    assert(yudi_spk_playback_format_ok(48000, 16, 2));
    assert(!yudi_spk_playback_format_ok(48000, 16, 1));
    assert(!yudi_spk_playback_format_ok(48000, 24, 2));
    assert(!yudi_spk_playback_format_ok(44100, 16, 2));
}

static void test_cs35_slot_vpbr_gain_program(void)
{
    YCs35Step steps[YUDI_CS35_MAX_STEPS];
    for (unsigned amp = 0; amp < YUDI_SPK_AMPS; ++amp) {
        const unsigned n = ycs35_init_program(steps, amp, 16);
        assert(n > 0 && n <= YUDI_CS35_MAX_STEPS);
        uint32_t slot = 0xff, vpbr = 0, gain = 0;
        assert(step_value(steps, n, YCS35_ASP_FRAME_CONTROL5, &slot));
        assert(step_value(steps, n, YCS35_VPBR_CONFIG, &vpbr));
        assert(step_value(steps, n, YCS35_AMP_GAIN, &gain));
        assert(slot == yudi_spk_slot(amp));
        assert(vpbr == yudi_spk_vpbr_config(amp));
        assert(gain == (16u << 5));
    }
    const unsigned n = ycs35_init_program(steps, 0, 99);
    uint32_t gain = 0;
    assert(n > 0);
    assert(step_value(steps, n, YCS35_AMP_GAIN, &gain));
    assert(gain == (18u << 5));
    assert(ycs35_init_program(steps, 8, 12) == 0);
}

static void test_stereo_tone_and_peaks(void)
{
    static const int16_t sine[4] = {1000, 2000, -3000, 400};
    int16_t pcm[8];
    int32_t lp = 0, rp = 0;

    yudi_spk_fill_tone(pcm, 4, sine, 4, 0, YudiSpkToneBoth);
    assert(pcm[0] == 1000 && pcm[1] == 1000);
    assert(pcm[2] == 2000 && pcm[3] == 2000);
    yudi_spk_channel_peaks(pcm, 4, &lp, &rp);
    assert(lp == 3000 && rp == 3000);

    yudi_spk_fill_tone(pcm, 4, sine, 4, 0, YudiSpkToneLeft);
    yudi_spk_channel_peaks(pcm, 4, &lp, &rp);
    assert(lp == 3000 && rp == 0);
    assert(pcm[1] == 0 && pcm[3] == 0);

    yudi_spk_fill_tone(pcm, 4, sine, 4, 0, YudiSpkToneRight);
    yudi_spk_channel_peaks(pcm, 4, &lp, &rp);
    assert(lp == 0 && rp == 3000);
    assert(pcm[0] == 0 && pcm[2] == 0);

    /* Interleaved CoreAudio frames must keep independent L/R, never collapse. */
    pcm[0] = 111; pcm[1] = -222; pcm[2] = 333; pcm[3] = -444;
    yudi_spk_channel_peaks(pcm, 2, &lp, &rp);
    assert(lp == 333 && rp == 444);
}

static int find_bytes(const uint8_t *p, uint32_t n, const uint8_t *needle, uint32_t m)
{
    if (m > n) return 0;
    for (uint32_t i = 0; i + m <= n; ++i) {
        if (memcmp(p + i, needle, m) == 0) return 1;
    }
    return 0;
}

static void test_audioreach_stereo_layout(void)
{
    uint8_t pkt[GPR_MAX_PACKET];
    const YArFormat stereo = {48000, 16, 2};
    const YArFormat mono = {48000, 16, 1};
    const uint8_t map_lr[2] = {YAR_PCM_CHANNEL_L, YAR_PCM_CHANNEL_R};

    assert(yar_playback_format_ok(&stereo));
    assert(!yar_playback_format_ok(&mono));
    assert(!yar_playback_format_ok(0));

    uint32_t n = yar_config_playback_shmem(pkt, sizeof pkt, 0x2001, 1, &stereo);
    assert(n > 0);
    assert(find_bytes(pkt, n, map_lr, 2));

    n = yar_config_playback_stream(pkt, sizeof pkt, 0x2001, 2, &stereo);
    assert(n > 0);
    assert(find_bytes(pkt, n, map_lr, 2));

    n = yar_config_speaker_device(pkt, sizeof pkt, 0x2001, 3, &stereo, 2);
    assert(n > 0);
    assert(yar_config_speaker_device(pkt, sizeof pkt, 0x2001, 4, &stereo, 0) == 0);
    assert(yar_config_speaker_device(pkt, sizeof pkt, 0x2001, 5, &mono, 2) == 0);
    assert(yar_config_playback_stream(pkt, sizeof pkt, 0x2001, 6, &mono) == 0);
    assert(yar_config_playback_shmem(pkt, sizeof pkt, 0x2001, 7, &mono) == 0);
}

static void test_four_angle_corner_mapping(void)
{
    struct {
        unsigned deg;
        uint32_t left;
        uint32_t right;
        unsigned corners[4]; /* TL, TR, BL, BR */
    } const expected[4] = {
        {0u,   0x33u, 0xCCu, {0u, 1u, 0u, 1u}},
        {90u,  0xF0u, 0x0Fu, {1u, 1u, 0u, 0u}},
        {180u, 0xCCu, 0x33u, {1u, 0u, 1u, 0u}},
        {270u, 0x0Fu, 0xF0u, {0u, 0u, 1u, 1u}},
    };
    /* Tweeter bits: TLH(0), TRH(3), BLH(4), BRH(7) = 0x99; Woofer bits: TLL(1), TRL(2), BLL(5), BRL(6) = 0x66 */
    const uint32_t tweeter_mask = 0x99u;
    const uint32_t woofer_mask = 0x66u;

    for (unsigned i = 0; i < 4u; ++i) {
        const unsigned deg = expected[i].deg;
        assert(yudi_spk_rotation_valid((int32_t)deg) == 1);
        assert(yudi_spk_normalize_rotation((int32_t)deg) == deg);
        const uint32_t lm = yudi_spk_left_mask_for(deg);
        const uint32_t rm = yudi_spk_right_mask_for(deg);
        assert(lm == expected[i].left);
        assert(rm == expected[i].right);
        assert((lm | rm) == YUDI_SPK_ALL_MASK);
        assert((lm & rm) == 0u);
        /* 2 tweeters + 2 woofers per side */
        assert(__builtin_popcount(lm & tweeter_mask) == 2);
        assert(__builtin_popcount(lm & woofer_mask) == 2);
        assert(__builtin_popcount(rm & tweeter_mask) == 2);
        assert(__builtin_popcount(rm & woofer_mask) == 2);

        /* Verify per-corner slots */
        assert(yudi_spk_slot_for_rotation(0, deg) == expected[i].corners[0]);
        assert(yudi_spk_slot_for_rotation(1, deg) == expected[i].corners[0]);
        assert(yudi_spk_slot_for_rotation(2, deg) == expected[i].corners[1]);
        assert(yudi_spk_slot_for_rotation(3, deg) == expected[i].corners[1]);
        assert(yudi_spk_slot_for_rotation(4, deg) == expected[i].corners[2]);
        assert(yudi_spk_slot_for_rotation(5, deg) == expected[i].corners[2]);
        assert(yudi_spk_slot_for_rotation(6, deg) == expected[i].corners[3]);
        assert(yudi_spk_slot_for_rotation(7, deg) == expected[i].corners[3]);
        assert(yudi_spk_slot_for_rotation(8, deg) == YudiSpkLeft);

        /* Fixed 0 deg only matches 0 deg */
        if (deg == 0u) {
            assert(lm == YUDI_SPK_LEFT_MASK && rm == YUDI_SPK_RIGHT_MASK);
        } else {
            assert(lm != YUDI_SPK_LEFT_MASK || rm != YUDI_SPK_RIGHT_MASK);
        }
    }
}

static void test_invalid_rotations_and_partial_amps(void)
{
    const int32_t bad_angles[] = {-1, -90, 1, 45, 89, 91, 271, 360, INT32_MIN, INT32_MAX};
    for (unsigned i = 0; i < sizeof(bad_angles) / sizeof(bad_angles[0]); ++i) {
        assert(yudi_spk_rotation_valid(bad_angles[i]) == 0);
        assert(yudi_spk_normalize_rotation(bad_angles[i]) == 0u);
    }
    assert(yudi_spk_left_mask_for(45u) == YUDI_SPK_LEFT_MASK);
    assert(yudi_spk_right_mask_for(360u) == YUDI_SPK_RIGHT_MASK);

    /* Partial-amp fail-closed: top-only 0x0F passes 0/180, fails 90/270 */
    assert(yudi_spk_stereo_ready_for(0x0Fu, 0u) == 1);
    assert(yudi_spk_stereo_ready_for(0x0Fu, 180u) == 1);
    assert(yudi_spk_stereo_ready_for(0x0Fu, 90u) == 0);
    assert(yudi_spk_stereo_ready_for(0x0Fu, 270u) == 0);

    /* Left-only (in 0 deg) 0x33 passes 90/270, fails 0/180 */
    assert(yudi_spk_stereo_ready_for(0x33u, 0u) == 0);
    assert(yudi_spk_stereo_ready_for(0x33u, 180u) == 0);
    assert(yudi_spk_stereo_ready_for(0x33u, 90u) == 1);
    assert(yudi_spk_stereo_ready_for(0x33u, 270u) == 1);
}

static uint32_t be32_load(const uint8_t *b)
{
    return ((uint32_t)b[0] << 24) | ((uint32_t)b[1] << 16) | ((uint32_t)b[2] << 8) | (uint32_t)b[3];
}

static void test_cs35_runtime_slot_program_runner(void)
{
    YCs35Step steps[YUDI_CS35_MAX_STEPS];
    assert(ycs35_slot_program(NULL, 0u) == 0u);
    assert(ycs35_slot_program(steps, 2u) == 0u);
    assert(ycs35_slot_program(steps, 99u) == 0u);

    /* Verify ycs35_init_program_rot selects rotated slot */
    for (unsigned deg = 0u; deg <= 270u; deg += 90u) {
        for (unsigned amp = 0u; amp < YUDI_SPK_AMPS; ++amp) {
            const unsigned n = ycs35_init_program_rot(steps, amp, 12u, deg);
            assert(n > 0u && n <= YUDI_CS35_MAX_STEPS);
            uint32_t slot = 0xffu;
            assert(step_value(steps, n, YCS35_ASP_FRAME_CONTROL5, &slot));
            assert(slot == yudi_spk_slot_for_rotation(amp, deg));
        }
    }

    /* Verify ycs35_slot_program preserves upper bits [31:6] and has zero delays */
    for (unsigned target_slot = 0u; target_slot <= 1u; ++target_slot) {
        const unsigned n = ycs35_slot_program(steps, target_slot);
        assert(n == 1u);
        assert(steps[0].op == YCs35Update);
        assert(steps[0].reg == YCS35_ASP_FRAME_CONTROL5);
        assert(steps[0].mask == 0x3fu);
        assert(steps[0].value == target_slot);

        const uint32_t old_reg = 0xdeadbe00u | (target_slot ^ 1u);
        YCs35Run run;
        ycs35_run_start(&run, steps, n);
        YCs35Action act;
        /* Phase 1: read register */
        assert(ycs35_run_next(&run, &act) == YCs35Transfer);
        assert(act.length == 4u && act.read_length == 4u && act.delay_ms == 0u);
        assert(be32_load(act.bytes) == YCS35_ASP_FRAME_CONTROL5);
        ycs35_run_result(&run, old_reg);

        /* Phase 2: write back preserving [31:6] */
        assert(ycs35_run_next(&run, &act) == YCs35Transfer);
        assert(act.length == 8u && act.read_length == 0u && act.delay_ms == 0u);
        assert(be32_load(act.bytes) == YCS35_ASP_FRAME_CONTROL5);
        assert(be32_load(act.bytes + 4) == (0xdeadbe00u | target_slot));
        ycs35_run_result(&run, 0u);

        /* Finished with zero waits */
        assert(ycs35_run_next(&run, &act) == YCs35Finished);
    }
}

static void test_control_wake_no_busy_spin(void)
{
    /* (a) StartOutput + StartInput with micReady == false / failed startOutput:
     * controlSeq bumps 0 -> 2, serve() latches seen_seq = 2, subsequent 1000 idle
     * iterations MUST all return 0 (zero busy-spin). */
    uint32_t control_seq = 0u;
    uint32_t seen_seq = 0u;
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 0ULL, 1000ULL) == 0);
    control_seq += 2u; /* StartOutput + StartInput */
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 0ULL, 1000ULL) == 1);
    seen_seq = control_seq; /* latched at top of serve(0) before startOutput/startInput */
    for (uint64_t tick = 0; tick < 1000ULL; ++tick) {
        assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 0ULL, 1000ULL + tick) == 0);
    }

    /* (b) Rotation I2C retry backoff (next_retry_ms = 1100) */
    for (uint64_t now = 1000ULL; now < 1100ULL; ++now) {
        assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 1100ULL, now) == 0);
    }
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 1100ULL, 1100ULL) == 1);
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 0ULL, 1100ULL) == 0);
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 1200ULL, 1100ULL) == 0);

    /* (c) uint32_t wrap-around (0xffffffffu -> 0u) */
    seen_seq = 0xffffffffu;
    control_seq = 0u;
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 0ULL, 2000ULL) == 1);
    seen_seq = control_seq;
    assert(yudi_spk_control_wake_pending(control_seq, seen_seq, 0ULL, 2000ULL) == 0);
}

int main(void)
{
    test_topology_and_slots();
    test_id_gain_and_fail_closed();
    test_cs35_slot_vpbr_gain_program();
    test_stereo_tone_and_peaks();
    test_audioreach_stereo_layout();
    test_four_angle_corner_mapping();
    test_invalid_rotations_and_partial_amps();
    test_cs35_runtime_slot_program_runner();
    test_control_wake_no_busy_spin();
    printf("yudi_speaker_route_host_test: ALL 5 SUITES PASS (+4 rotation/wake suites)\n");
    return 0;
}
