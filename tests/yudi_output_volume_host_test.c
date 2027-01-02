/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host tests for YudiOutputVolume.h:
 *   1. Exhaustive 6,619,136-pair #793 symmetric rounding proof (percent 0..100 x int16_t)
 *   2. Linear perceived loudness & exact invertibility across all 16 macOS bars + NaN/Inf/OOB
 *   3. Multi-context silent-stream ring mixing zero-decay proof
 */
#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>

#include "YudiOutputVolume.h"

static int16_t trunc_scale_sample(int16_t sample, int32_t gain_q15)
{
    if (gain_q15 <= 0) return 0;
    if (gain_q15 >= YUDI_OUTPUT_VOLUME_Q15_ONE) return sample;
    return (int16_t)(((int32_t)sample * gain_q15) / YUDI_OUTPUT_VOLUME_Q15_ONE);
}

static void test_q15_table_and_exhaustive_rounding(void)
{
    assert(YUDI_OUTPUT_VOLUME_FLOOR_DB == -60);
    assert(YUDI_OUTPUT_VOLUME_STEPS == 100);
    assert(YUDI_OUTPUT_VOLUME_Q15_ONE == 32767);

    assert(yudi_output_volume_percent_q15(-10) == 0);
    assert(yudi_output_volume_percent_q15(0) == 0);
    assert(yudi_output_volume_percent_q15(1) == 35);
    assert(yudi_output_volume_percent_q15(50) == 1036);
    assert(yudi_output_volume_percent_q15(100) == 32767);
    assert(yudi_output_volume_percent_q15(150) == 32767);

    for (int p = 1; p <= 100; ++p) {
        const int32_t q = yudi_output_volume_percent_q15(p);
        assert(q > yudi_output_volume_percent_q15(p - 1));
        const double db = -60.0 + 0.6 * (double)p;
        const long long expected = llround(32767.0 * pow(10.0, db / 20.0));
        assert(q == expected);
    }

    assert(yudi_output_scale_sample(31, yudi_output_volume_percent_q15(50)) == 1);
    assert(yudi_output_scale_sample(-31, yudi_output_volume_percent_q15(50)) == -1);
    assert(yudi_output_scale_sample(32767, 0) == 0);
    assert(yudi_output_scale_sample(-32768, 0) == 0);
    assert(yudi_output_scale_sample(32767, 32767) == 32767);
    assert(yudi_output_scale_sample(-32768, 32767) == -32768);

    double sq_err_round = 0.0;
    double sq_err_trunc = 0.0;
    uint64_t pairs = 0;

    for (int p = 0; p <= 100; ++p) {
        const int32_t g = yudi_output_volume_percent_q15(p);
        for (int s = -32768; s <= 32767; ++s) {
            const int16_t sample = (int16_t)s;
            const int16_t r = yudi_output_scale_sample(sample, g);
            if (s >= -32767) {
                const int16_t r_neg = yudi_output_scale_sample((int16_t)(-s), g);
                assert(r_neg == (int16_t)(-r));
            }
            if (p > 0 && p < 100) {
                const double exact = ((double)s * (double)g) / 32767.0;
                const double er = (double)r - exact;
                const double et = (double)trunc_scale_sample(sample, g) - exact;
                sq_err_round += er * er;
                sq_err_trunc += et * et;
            }
            ++pairs;
        }
    }
    assert(pairs == 101ULL * 65536ULL); /* 6,619,136 pairs */
    const double n_interior = 99.0 * 65536.0;
    const double rms_round = sqrt(sq_err_round / n_interior);
    const double rms_trunc = sqrt(sq_err_trunc / n_interior);
    assert(rms_trunc > 0.55);
    assert(rms_round < 0.30);
}

static void test_linear_loudness_curve_and_edge_cases(void)
{
    /* Non-finite and out-of-range inputs */
    const float bad_scalars[] = {NAN, INFINITY, -INFINITY, -0.0f, -1.0f, 0.0f};
    for (unsigned i = 0; i < sizeof(bad_scalars) / sizeof(bad_scalars[0]); ++i) {
        assert(yudi_output_volume_to_db(bad_scalars[i]) == YUDI_OUTPUT_VOLUME_MIN_DB);
        assert(yudi_output_volume_gain(bad_scalars[i]) == 0.0f);
    }
    assert(yudi_output_volume_to_db(1.0f) == 0.0f);
    assert(yudi_output_volume_to_db(2.0f) == 0.0f);
    assert(yudi_output_volume_gain(1.0f) == 1.0f);
    assert(yudi_output_volume_gain(2.0f) == 1.0f);

    assert(yudi_output_db_to_scalar(NAN) == 0.0f);
    assert(yudi_output_db_to_scalar(-INFINITY) == 0.0f);
    assert(yudi_output_db_to_scalar(INFINITY) == 0.0f);
    assert(yudi_output_db_to_scalar(-100.0f) == 0.0f);
    assert(yudi_output_db_to_scalar(-60.0f) == 0.0f);
    assert(yudi_output_db_to_scalar(0.0f) == 1.0f);
    assert(yudi_output_db_to_scalar(6.0f) == 1.0f);

    /* 16 macOS bars: constant perceived-loudness step delta sqrt(G(s)) / delta s and exact round-trip */
    const float expected_slope = 1.0f - YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR;
    float prev_l = YUDI_OUTPUT_VOLUME_LOUDNESS_FLOOR;
    float prev_db = YUDI_OUTPUT_VOLUME_MIN_DB;
    for (int bar = 1; bar <= 16; ++bar) {
        const float s = (float)bar / 16.0f;
        const float db = yudi_output_volume_to_db(s);
        const float rt = yudi_output_db_to_scalar(db);
        const float g = yudi_output_volume_gain(s);
        const float l = sqrtf(g);

        assert(db > prev_db);
        assert(fabsf(rt - s) < 1e-5f);
        assert(fabsf((l - prev_l) * 16.0f - expected_slope) < 1e-5f);
        assert(fabsf(g - powf(10.0f, db / 20.0f)) < 1e-5f);

        prev_l = l;
        prev_db = db;
    }
}

static void test_ring_mix_zero_decay_and_saturation(void)
{
    int16_t pos = 15;
    int16_t neg = -15;
    for (int pass = 0; pass < 100; ++pass) {
        pos = yudi_output_mix_float_s16(pos, 0.0f, 0.5f);
        neg = yudi_output_mix_float_s16(neg, 0.0f, 0.5f);
        pos = yudi_output_mix_float_s16(pos, 0.25f, 0.0f);
        neg = yudi_output_mix_float_s16(neg, -0.25f, 0.0f);
        pos = yudi_output_mix_float_s16(pos, NAN, 0.5f);
        neg = yudi_output_mix_float_s16(neg, INFINITY, 0.5f);
    }
    assert(pos == 15);
    assert(neg == -15);

    /* Symmetric quantization + saturation */
    assert(yudi_output_quantize_s16(NAN) == 0);
    assert(yudi_output_quantize_s16(INFINITY) == 0);
    assert(yudi_output_quantize_s16(1.0f) == 32767);
    assert(yudi_output_quantize_s16(2.0f) == 32767);
    assert(yudi_output_quantize_s16(-2.0f) == -32768);
    assert(yudi_output_quantize_s16(0.5f / 32767.0f) == 1);
    assert(yudi_output_quantize_s16(-0.5f / 32767.0f) == -1);
    assert(yudi_output_saturate_add_s16(30000, 10000) == 32767);
    assert(yudi_output_saturate_add_s16(-30000, -10000) == -32768);
}

int main(void)
{
    test_q15_table_and_exhaustive_rounding();
    test_linear_loudness_curve_and_edge_cases();
    test_ring_mix_zero_decay_and_saturation();
    printf("yudi_output_volume_host_test: ALL 3 SUITES PASS\n");
    return 0;
}
