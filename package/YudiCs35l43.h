/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* 8x Cirrus Logic CS35L43 SmartPA speaker amplifiers on Xiaomi Pad 6 Max 14 (yudi, SM8475):
 *   Bus 0 (qupv3_se15_i2c @ 0x00880000, GPIO 56/57): 0x40 TLH, 0x41 TLL, 0x42 TRL, 0x43 TRH
 *   Bus 1 (qupv3_se17_i2c @ 0x00888000, GPIO 64/65): 0x40 BLH, 0x41 BLL, 0x42 BRL, 0x43 BRH
 * All 8/8 verified live on hardware (DEVID=0x35a42, REVID=0xa1).
 * DSP bypassed (plays ASP RX1 directly from Tertiary MI2S 48 kHz 16-bit stereo, 1.536 MHz BCLK).
 * Left speakers (TLH/TLL/BLH/BLL = indices 0,1,4,5) -> slot 0; Right (TRL/TRH/BRL/BRH = 2,3,6,7) -> slot 1.
 */
#ifndef YUDI_CS35L43_H
#define YUDI_CS35L43_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define YCS35_DEVID             0x0000000u
#define YCS35_REVID             0x0000004u
#define YCS35_TEST_KEY          0x0000040u
#define YCS35_GLOBAL_ENABLES    0x0002014u
#define YCS35_BLOCK_ENABLES     0x0002018u
#define YCS35_BLOCK_ENABLES2    0x000201Cu
#define YCS35_GPIO_PAD_CONTROL  0x000242Cu
#define YCS35_REFCLK_INPUT      0x0002C04u
#define YCS35_GLOBAL_SAMPLE_RATE 0x0002C0Cu
#define YCS35_FS_MON_0          0x0002D10u
#define YCS35_BST_IPK_CTL       0x0003808u
#define YCS35_BST_RSVD_1        0x0003850u
#define YCS35_ASP_ENABLES1      0x0004800u
#define YCS35_ASP_CONTROL2      0x0004808u
#define YCS35_ASP_CONTROL3      0x000480Cu
#define YCS35_ASP_FRAME_CONTROL5 0x0004820u
#define YCS35_ASP_DATA_CONTROL5 0x0004840u
#define YCS35_DACPCM1_INPUT     0x0004C00u
#define YCS35_AMP_CTRL          0x0006000u
#define YCS35_VPBR_CONFIG       0x0006404u
#define YCS35_AMP_GAIN          0x0006C04u
#define YCS35_TST_DAC_MSM_CONFIG 0x0007404u
#define YCS35_ALIVE_DCIN_WD     0x0007424u
#define YCS35_IRQ1_EINT_1       0x0010010u
#define YCS35_IRQ1_EINT_2       0x0010014u
#define YCS35_IRQ1_MASK_1       0x0010110u
#define YCS35_IRQ1_MASK_2       0x0010114u
#define YCS35_IRQ1_MASK_3       0x0010118u

#define YCS35_EINT2_PLL_LOCK    0x00000001u
#define YCS35_EINT2_PLL_UNLOCK  0x00000008u
#define YCS35_EINT1_ERRORS      0x1c400000u

#define YUDI_CS35_AMPS          8u
#define YUDI_CS35_DEFAULT_GAIN  12u /* conservative 12 dB default (0..18 dB) */
#define YUDI_CS35_MAX_STEPS     40u

enum { YCs35Write = 1, YCs35Update = 2, YCs35Read = 3, YCs35DelayMs = 4 };
typedef struct { uint8_t op; uint32_t reg, mask, value; } YCs35Step;

unsigned ycs35_init_program_rot(YCs35Step *out, unsigned amp, unsigned gain_db, unsigned degrees);
unsigned ycs35_init_program(YCs35Step *out, unsigned amp, unsigned gain_db);
unsigned ycs35_slot_program(YCs35Step *out, unsigned slot);
unsigned ycs35_power_up_program(YCs35Step *out);
unsigned ycs35_power_down_program(YCs35Step *out);
unsigned ycs35_status_program(YCs35Step *out);

/* amp 0..3 on bus 0 (0x40..0x43), amp 4..7 on bus 1 (0x40..0x43). */
static inline unsigned ycs35_bus(unsigned amp) { return amp >> 2; }
static inline uint8_t ycs35_addr(unsigned amp) { return (uint8_t)(0x40u + (amp & 3u)); }
/* Left = TLH(0), TLL(1), BLH(4), BLL(5) -> slot 0; Right = TRL(2), TRH(3), BRL(6), BRH(7) -> slot 1. */
static inline unsigned ycs35_slot(unsigned amp) { return (amp & 2u) ? 1u : 0u; }

typedef struct {
    const YCs35Step *steps;
    unsigned count, index;
    uint8_t phase;
    uint32_t pending;
    uint32_t reads[4];
    unsigned read_count;
} YCs35Run;

enum { YCs35Transfer = 1, YCs35Wait = 2, YCs35Finished = 3 };
typedef struct {
    uint8_t bytes[8];
    uint32_t length;
    uint32_t read_length;
    uint32_t delay_ms;
} YCs35Action;

void ycs35_run_start(YCs35Run *r, const YCs35Step *steps, unsigned count);
int ycs35_run_next(YCs35Run *r, YCs35Action *a);
void ycs35_run_result(YCs35Run *r, uint32_t value);

static inline uint32_t ycs35_wire_value(uint32_t rx) {
    return (rx >> 24) | ((rx >> 8) & 0xff00u) | ((rx << 8) & 0xff0000u) | (rx << 24);
}

#ifdef __cplusplus
}
#endif

#endif /* YUDI_CS35L43_H */
