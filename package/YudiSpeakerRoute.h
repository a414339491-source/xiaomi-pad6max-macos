/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Xiaomi Pad 6 Max 14 (yudi, SM8475) 8-speaker stereo route.
 * Verified against stock yudi DTS (sm8450-mainline/fdt yudi.dts):
 *   i2c@880000: 0x40 TLH, 0x41 TLL, 0x42 TRL, 0x43 TRH  (vpbr-thld=8)
 *   i2c@888000: 0x40 BLH, 0x41 BLL, 0x42 BRL, 0x43 BRH  (vpbr-thld=7)
 *   reset GPIOs: TLH=1 TLL=3 TRL=103 TRH=106 BLH=87 BLL=108 BRL=92 BRH=128
 *   Tertiary TDM/MI2S: GPIO 121 sck, 123 ws, 124 data1 dout, BCLK 1.536 MHz
 *     (tdm-clk-rate 0x177000 = 48 kHz * 16-bit * 2 slots). WSA macros disabled.
 * Left amps take ASP slot 0; right amps take ASP slot 1. No discrete 8-ch map
 * exists in DTS; surround on this board is the 8-speaker stereo array.
 */
#ifndef YUDI_SPEAKER_ROUTE_H
#define YUDI_SPEAKER_ROUTE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define YUDI_SPK_AMPS           8u
#define YUDI_SPK_TL_MASK        0x03u /* TLH TLL */
#define YUDI_SPK_TR_MASK        0x0Cu /* TRL TRH */
#define YUDI_SPK_BL_MASK        0x30u /* BLH BLL */
#define YUDI_SPK_BR_MASK        0xC0u /* BRL BRH */
#define YUDI_SPK_LEFT_MASK      0x33u /* TLH TLL BLH BLL */
#define YUDI_SPK_RIGHT_MASK     0xCCu /* TRL TRH BRL BRH */
#define YUDI_SPK_ALL_MASK       0xFFu
#define YUDI_SPK_DEVID          0x00035a42u
#define YUDI_SPK_REVID          0xa1u
#define YUDI_SPK_MAX_GAIN_DB    18u
#define YUDI_SPK_RATE           48000u
#define YUDI_SPK_BITS           16u
#define YUDI_SPK_CHANNELS       2u
#define YUDI_SPK_SD_LINE        2u /* SD1 = GPIO 124 tert dout */
#define YUDI_SPK_BCLK_HZ        1536000u
#define YUDI_SPK_VPBR_ATK_VOL   5u
#define YUDI_SPK_VPBR_MAX_ATT   3u

enum { YudiSpkLeft = 0, YudiSpkRight = 1 };
enum { YudiSpkToneBoth = 0, YudiSpkToneLeft = 1, YudiSpkToneRight = 2 };

typedef struct {
    const char *name;
    uint8_t bus;
    uint8_t addr;
    uint8_t slot;
    uint8_t vpbr_thld;
    uint8_t reset_gpio;
} YudiSpkAmp;

const YudiSpkAmp *yudi_spk_amp(unsigned amp);
unsigned yudi_spk_slot(unsigned amp);
int yudi_spk_rotation_valid(int32_t degrees);
unsigned yudi_spk_normalize_rotation(int32_t degrees);
uint32_t yudi_spk_left_mask_for(unsigned degrees);
uint32_t yudi_spk_right_mask_for(unsigned degrees);
unsigned yudi_spk_slot_for_rotation(unsigned amp, unsigned degrees);
unsigned yudi_spk_vpbr_thld(unsigned amp);
unsigned yudi_spk_clamp_gain(unsigned gain_db);
uint32_t yudi_spk_vpbr_config(unsigned amp);
int yudi_spk_id_ok(uint32_t devid, uint32_t revid);
int yudi_spk_stereo_ready_for(uint32_t found_mask, unsigned degrees);
int yudi_spk_stereo_ready(uint32_t found_mask);
int yudi_spk_playback_format_ok(uint32_t rate, uint16_t bits, uint16_t channels);
void yudi_spk_channel_peaks(const int16_t *pcm, uint32_t frames, int32_t *left, int32_t *right);
void yudi_spk_fill_tone(int16_t *pcm, uint32_t frames, const int16_t *sine, unsigned sine_len,
                        unsigned shift, unsigned lr_mode);

static inline int yudi_spk_control_wake_pending(uint32_t control_seq, uint32_t seen_seq,
                                                uint64_t next_retry_ms, uint64_t now_ms)
{
    if (control_seq != seen_seq) return 1;
    if (next_retry_ms != 0ULL && now_ms >= next_retry_ms) return 1;
    return 0;
}

#ifdef __cplusplus
}
#endif

#endif /* YUDI_SPEAKER_ROUTE_H */
