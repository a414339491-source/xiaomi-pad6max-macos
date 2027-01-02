/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "YudiSpeakerRoute.h"

static const YudiSpkAmp kAmps[YUDI_SPK_AMPS] = {
    {"TLH", 0, 0x40, YudiSpkLeft,  8, 1},
    {"TLL", 0, 0x41, YudiSpkLeft,  8, 3},
    {"TRL", 0, 0x42, YudiSpkRight, 8, 103},
    {"TRH", 0, 0x43, YudiSpkRight, 8, 106},
    {"BLH", 1, 0x40, YudiSpkLeft,  7, 87},
    {"BLL", 1, 0x41, YudiSpkLeft,  7, 108},
    {"BRL", 1, 0x42, YudiSpkRight, 7, 92},
    {"BRH", 1, 0x43, YudiSpkRight, 7, 128},
};

const YudiSpkAmp *yudi_spk_amp(unsigned amp)
{
    return amp < YUDI_SPK_AMPS ? &kAmps[amp] : 0;
}

unsigned yudi_spk_slot(unsigned amp)
{
    const YudiSpkAmp *a = yudi_spk_amp(amp);
    return a ? a->slot : YudiSpkLeft;
}

int yudi_spk_rotation_valid(int32_t degrees)
{
    return degrees == 0 || degrees == 90 || degrees == 180 || degrees == 270;
}

unsigned yudi_spk_normalize_rotation(int32_t degrees)
{
    return yudi_spk_rotation_valid(degrees) ? (unsigned)degrees : 0u;
}

uint32_t yudi_spk_left_mask_for(unsigned degrees)
{
    switch (degrees) {
    case 90u:  return YUDI_SPK_BL_MASK | YUDI_SPK_BR_MASK; /* 0xF0 */
    case 180u: return YUDI_SPK_TR_MASK | YUDI_SPK_BR_MASK; /* 0xCC */
    case 270u: return YUDI_SPK_TL_MASK | YUDI_SPK_TR_MASK; /* 0x0F */
    default:   return YUDI_SPK_LEFT_MASK;                  /* 0x33 */
    }
}

uint32_t yudi_spk_right_mask_for(unsigned degrees)
{
    switch (degrees) {
    case 90u:  return YUDI_SPK_TL_MASK | YUDI_SPK_TR_MASK; /* 0x0F */
    case 180u: return YUDI_SPK_TL_MASK | YUDI_SPK_BL_MASK; /* 0x33 */
    case 270u: return YUDI_SPK_BL_MASK | YUDI_SPK_BR_MASK; /* 0xF0 */
    default:   return YUDI_SPK_RIGHT_MASK;                 /* 0xCC */
    }
}

unsigned yudi_spk_slot_for_rotation(unsigned amp, unsigned degrees)
{
    if (amp >= YUDI_SPK_AMPS) return YudiSpkLeft;
    return ((1u << amp) & yudi_spk_left_mask_for(degrees)) ? YudiSpkLeft : YudiSpkRight;
}

unsigned yudi_spk_vpbr_thld(unsigned amp)
{
    const YudiSpkAmp *a = yudi_spk_amp(amp);
    return a ? a->vpbr_thld : 0;
}

unsigned yudi_spk_clamp_gain(unsigned gain_db)
{
    return gain_db > YUDI_SPK_MAX_GAIN_DB ? YUDI_SPK_MAX_GAIN_DB : gain_db;
}

uint32_t yudi_spk_vpbr_config(unsigned amp)
{
    const unsigned thld = yudi_spk_vpbr_thld(amp);
    if (!thld) return 0;
    return (YUDI_SPK_VPBR_ATK_VOL << 12) | (YUDI_SPK_VPBR_MAX_ATT << 8) | thld;
}

int yudi_spk_id_ok(uint32_t devid, uint32_t revid)
{
    return devid == YUDI_SPK_DEVID && (revid & 0xffu) == YUDI_SPK_REVID;
}

int yudi_spk_stereo_ready_for(uint32_t found_mask, unsigned degrees)
{
    return (found_mask & yudi_spk_left_mask_for(degrees)) != 0 &&
           (found_mask & yudi_spk_right_mask_for(degrees)) != 0;
}

int yudi_spk_stereo_ready(uint32_t found_mask)
{
    return yudi_spk_stereo_ready_for(found_mask, 0u);
}

int yudi_spk_playback_format_ok(uint32_t rate, uint16_t bits, uint16_t channels)
{
    return rate == YUDI_SPK_RATE && bits == YUDI_SPK_BITS && channels == YUDI_SPK_CHANNELS;
}

static int32_t abs16(int16_t s)
{
    return s < 0 ? -(int32_t)s : (int32_t)s;
}

void yudi_spk_channel_peaks(const int16_t *pcm, uint32_t frames, int32_t *left, int32_t *right)
{
    int32_t lp = 0, rp = 0;
    if (pcm) {
        for (uint32_t i = 0; i < frames; ++i) {
            const int32_t l = abs16(pcm[2u * i]);
            const int32_t r = abs16(pcm[2u * i + 1u]);
            if (l > lp) lp = l;
            if (r > rp) rp = r;
        }
    }
    if (left) *left = lp;
    if (right) *right = rp;
}

void yudi_spk_fill_tone(int16_t *pcm, uint32_t frames, const int16_t *sine, unsigned sine_len,
                        unsigned shift, unsigned lr_mode)
{
    if (!pcm || !sine || !sine_len) return;
    if (shift > 15u) shift = 15u;
    if (lr_mode > YudiSpkToneRight) lr_mode = YudiSpkToneBoth;
    for (uint32_t i = 0; i < frames; ++i) {
        const int16_t s = (int16_t)(sine[i % sine_len] >> shift);
        pcm[2u * i] = (lr_mode == YudiSpkToneRight) ? 0 : s;
        pcm[2u * i + 1u] = (lr_mode == YudiSpkToneLeft) ? 0 : s;
    }
}
