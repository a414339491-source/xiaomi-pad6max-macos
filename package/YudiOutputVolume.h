/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Xiaomi Pad 6 Max 14 (yudi, SM8475) output volume curve & symmetric S16 scaling.
 *
 * Kernel builds (-mgeneral-regs-only) only see the pure-integer Q15/S16 helpers.
 * Userland / CoreAudio HAL builds additionally get the continuous -60..0 dB
 * linear-perceived-loudness curve (L(s) = g_min + (1 - g_min)*s, G(s) = L(s)^2)
 * and symmetric round-half-away-from-zero S16 ring mixing.
 */
#ifndef YUDI_OUTPUT_VOLUME_H
#define YUDI_OUTPUT_VOLUME_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define YUDI_OUTPUT_VOLUME_FLOOR_DB (-60)
#define YUDI_OUTPUT_VOLUME_STEPS    100
#define YUDI_OUTPUT_VOLUME_Q15_ONE  32767

static inline int32_t yudi_output_volume_percent_q15(int percent)
{
    static const int16_t gain[101] = {
        0, 35, 38, 40, 43, 46, 50, 53, 57, 61,
        65, 70, 75, 80, 86, 92, 99, 106, 114, 122,
        130, 140, 150, 160, 172, 184, 197, 212, 227, 243,
        260, 279, 299, 320, 343, 368, 394, 422, 452, 485,
        519, 556, 596, 639, 685, 734, 786, 842, 902, 967,
        1036, 1110, 1190, 1275, 1366, 1464, 1568, 1680, 1801, 1929,
        2067, 2215, 2374, 2544, 2725, 2920, 3129, 3353, 3593, 3850,
        4125, 4420, 4736, 5075, 5438, 5827, 6244, 6690, 7169, 7681,
        8231, 8819, 9450, 10126, 10850, 11626, 12458, 13349, 14303, 15326,
        16422, 17597, 18855, 20204, 21649, 23197, 24856, 26634, 28539, 30580,
        32767
    };
    if (percent <= 0) return 0;
    if (percent >= YUDI_OUTPUT_VOLUME_STEPS) return YUDI_OUTPUT_VOLUME_Q15_ONE;
    return gain[percent];
}

/* Exact symmetric round-half-away-from-zero Q15 sample scaling. */
static inline int16_t yudi_output_scale_sample(int16_t sample, int32_t gain_q15)
{
    if (gain_q15 <= 0) return 0;
    if (gain_q15 >= YUDI_OUTPUT_VOLUME_Q15_ONE) return sample;
    const int32_t product = (int32_t)sample * gain_q15;
    const int32_t half = YUDI_OUTPUT_VOLUME_Q15_ONE / 2;
    return (int16_t)((product + (product < 0 ? -half : half)) / YUDI_OUTPUT_VOLUME_Q15_ONE);
}

static inline int16_t yudi_output_saturate_add_s16(int16_t a, int16_t b)
{
    const int32_t sum = (int32_t)a + (int32_t)b;
    if (sum > 32767) return 32767;
    if (sum < -32768) return -32768;
    return (int16_t)sum;
}

#if !defined(KERNEL) && !defined(XNU_KERNEL_PRIVATE)
#include <math.h>

#define YUDI_OUTPUT_VOLUME_MIN_DB         (-60.0f)
#define YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR (0.0316227766f) /* 10^(-60/40) */

static inline float yudi_output_volume_to_db(float scalar)
{
    if (!isfinite(scalar) || scalar <= 0.0f) return YUDI_OUTPUT_VOLUME_MIN_DB;
    if (scalar >= 1.0f) return 0.0f;
    const float loudness = YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR +
                           (1.0f - YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR) * scalar;
    return 40.0f * log10f(loudness);
}

static inline float yudi_output_db_to_scalar(float db)
{
    if (!isfinite(db) || db <= YUDI_OUTPUT_VOLUME_MIN_DB) return 0.0f;
    if (db >= 0.0f) return 1.0f;
    const float loudness = powf(10.0f, db / 40.0f);
    const float scalar = (loudness - YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR) /
                         (1.0f - YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR);
    if (scalar <= 0.0f) return 0.0f;
    if (scalar >= 1.0f) return 1.0f;
    return scalar;
}

static inline float yudi_output_volume_gain(float scalar)
{
    if (!isfinite(scalar) || scalar <= 0.0f) return 0.0f;
    if (scalar >= 1.0f) return 1.0f;
    const float loudness = YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR +
                           (1.0f - YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR) * scalar;
    return loudness * loudness;
}

static inline int16_t yudi_output_quantize_s16(float unit_sample)
{
    if (!isfinite(unit_sample)) return 0;
    const float scaled = unit_sample * 32767.0f;
    if (scaled >= 32767.0f) return 32767;
    if (scaled <= -32768.0f) return -32768;
    return scaled >= 0.0f ? (int16_t)(scaled + 0.5f) : (int16_t)(scaled - 0.5f);
}

static inline int16_t yudi_output_mix_float_s16(int16_t prev, float src_sample, float gain)
{
    if (!isfinite(src_sample) || !isfinite(gain) || src_sample == 0.0f || gain <= 0.0f) return prev;
    return yudi_output_saturate_add_s16(prev, yudi_output_quantize_s16(src_sample * gain));
}
#endif /* !defined(KERNEL) && !defined(XNU_KERNEL_PRIVATE) */

#ifdef __cplusplus
}
#endif

#endif /* YUDI_OUTPUT_VOLUME_H */
