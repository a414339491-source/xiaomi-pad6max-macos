/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host tests: yudi 8-speaker stereo route, CS35L43 slot/VPBR/gain, AudioReach L/R layout. */
#include <assert.h>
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

int main(void)
{
    test_topology_and_slots();
    test_id_gain_and_fail_closed();
    test_cs35_slot_vpbr_gain_program();
    test_stereo_tone_and_peaks();
    test_audioreach_stereo_layout();
    printf("yudi_speaker_route_host_test: ALL 5 SUITES PASS\n");
    return 0;
}
