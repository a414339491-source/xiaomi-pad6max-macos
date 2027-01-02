/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * YudiCamIsp.c - High-speed freestanding 10-bit Color ISP for SM8475 Titan 680
 * (Sony IMX596 Front 2592x1472 RAW10 + Samsung S5KJN1 Rear 4080x2296 RAW10).
 *
 * Pipeline:
 *   1. Full 10-bit MIPI CSI-2 packed RAW10 unpack (4 pixels / 5 bytes, 0..1023)
 *   2. 10-bit black-level subtraction (blk = 64 -> 0..959 linear range)
 *   3. Temporal EMA auto-exposure & gray-world AWB (7/8 history + 1/8 new, flicker-free)
 *   4. 3x3 fixed-point sRGB Color Correction Matrix (unit row sums -> neutral white, vivid color)
 *   5. 1024-entry piecewise sRGB 2.2 gamma LUT + gentle Q8 tone contrast curve
 *   6. Fast 2-pixel paired ITU-R BT.709 limited-range YUY2 (YUYV 4:2:2) & NV12 output
 *      with shadow-attenuated ~1.28x chroma saturation boost + AE telemetry export
 */
#include "QcomCamIsp.h"

/* Telemetry exported to QcomCameraDarwin.cpp for live sensor AE & diagnostics */
typedef struct {
    uint32_t avg_r;
    uint32_t avg_g;
    uint32_t avg_b;
    uint32_t gain_r;
    uint32_t gain_g;
    uint32_t gain_b;
    uint16_t raw_quad[4];   /* center 2x2 raw10 samples (p00, p01, p10, p11) */
    uint16_t raw_row4[8];   /* center 4x2 raw10 samples for Bayer vs QBC verification */
    uint32_t chroma_dev;    /* average |U-128| + |V-128| scaled x16 */
} YudiCamIspStats;

volatile YudiCamIspStats yudi_cam_isp_stats;

static const uint8_t kGammaLut[256] QCOM_CAM_RO_DATA = {
      0, 13, 22, 28, 34, 38, 42, 46, 50, 53, 56, 59, 61, 64, 66, 69,
     71, 73, 75, 77, 79, 81, 83, 85, 86, 88, 90, 92, 93, 95, 96, 98,
     99,101,102,104,105,106,108,109,110,112,113,114,115,117,118,119,
    120,121,122,124,125,126,127,128,129,130,131,132,133,134,135,136,
    137,138,139,140,141,142,143,144,145,146,147,148,148,149,150,151,
    152,153,154,155,155,156,157,158,159,159,160,161,162,163,163,164,
    165,166,167,167,168,169,170,170,171,172,173,173,174,175,175,176,
    177,178,178,179,180,180,181,182,182,183,184,184,185,186,186,187,
    188,188,189,190,190,191,192,192,193,193,194,195,195,196,197,197,
    198,198,199,200,200,201,201,202,203,203,204,204,205,206,206,207,
    207,208,208,209,210,210,211,211,212,212,213,213,214,215,215,216,
    216,217,217,218,218,219,219,220,220,221,222,222,223,223,224,224,
    225,225,226,226,227,227,228,228,229,229,230,230,231,231,232,232,
    233,233,234,234,235,235,236,236,237,237,238,238,238,239,239,240,
    240,241,241,242,242,243,243,244,244,245,245,246,246,246,247,247,
    248,248,249,249,250,250,251,251,251,252,252,253,253,254,254,255
};

static const uint8_t kGamma10Lut[1024] QCOM_CAM_RO_DATA = {
      0,  3,  6, 10, 13, 15, 18, 20, 22, 23, 25, 27, 28, 30, 31, 32,
     34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49,
     49, 50, 51, 52, 53, 53, 54, 55, 56, 56, 57, 58, 58, 59, 60, 61,
     61, 62, 62, 63, 64, 64, 65, 66, 66, 67, 67, 68, 68, 69, 70, 70,
     71, 71, 72, 72, 73, 73, 74, 74, 75, 76, 76, 77, 77, 78, 78, 79,
     79, 79, 80, 80, 81, 81, 82, 82, 83, 83, 84, 84, 85, 85, 85, 86,
     86, 87, 87, 88, 88, 88, 89, 89, 90, 90, 91, 91, 91, 92, 92, 93,
     93, 93, 94, 94, 95, 95, 95, 96, 96, 97, 97, 97, 98, 98, 98, 99,
     99, 99,100,100,101,101,101,102,102,102,103,103,103,104,104,104,
    105,105,106,106,106,107,107,107,108,108,108,109,109,109,110,110,
    110,110,111,111,111,112,112,112,113,113,113,114,114,114,115,115,
    115,115,116,116,116,117,117,117,118,118,118,118,119,119,119,120,
    120,120,121,121,121,121,122,122,122,123,123,123,123,124,124,124,
    125,125,125,125,126,126,126,126,127,127,127,128,128,128,128,129,
    129,129,129,130,130,130,130,131,131,131,131,132,132,132,133,133,
    133,133,134,134,134,134,135,135,135,135,136,136,136,136,137,137,
    137,137,138,138,138,138,138,139,139,139,139,140,140,140,140,141,
    141,141,141,142,142,142,142,143,143,143,143,143,144,144,144,144,
    145,145,145,145,146,146,146,146,146,147,147,147,147,148,148,148,
    148,148,149,149,149,149,150,150,150,150,150,151,151,151,151,152,
    152,152,152,152,153,153,153,153,153,154,154,154,154,155,155,155,
    155,155,156,156,156,156,156,157,157,157,157,157,158,158,158,158,
    158,159,159,159,159,159,160,160,160,160,160,161,161,161,161,161,
    162,162,162,162,162,163,163,163,163,163,164,164,164,164,164,165,
    165,165,165,165,166,166,166,166,166,167,167,167,167,167,168,168,
    168,168,168,168,169,169,169,169,169,170,170,170,170,170,171,171,
    171,171,171,171,172,172,172,172,172,173,173,173,173,173,173,174,
    174,174,174,174,175,175,175,175,175,175,176,176,176,176,176,177,
    177,177,177,177,177,178,178,178,178,178,178,179,179,179,179,179,
    179,180,180,180,180,180,181,181,181,181,181,181,182,182,182,182,
    182,182,183,183,183,183,183,183,184,184,184,184,184,184,185,185,
    185,185,185,185,186,186,186,186,186,186,187,187,187,187,187,187,
    188,188,188,188,188,188,189,189,189,189,189,189,190,190,190,190,
    190,190,191,191,191,191,191,191,191,192,192,192,192,192,192,193,
    193,193,193,193,193,194,194,194,194,194,194,194,195,195,195,195,
    195,195,196,196,196,196,196,196,197,197,197,197,197,197,197,198,
    198,198,198,198,198,199,199,199,199,199,199,199,200,200,200,200,
    200,200,200,201,201,201,201,201,201,202,202,202,202,202,202,202,
    203,203,203,203,203,203,203,204,204,204,204,204,204,204,205,205,
    205,205,205,205,206,206,206,206,206,206,206,207,207,207,207,207,
    207,207,208,208,208,208,208,208,208,209,209,209,209,209,209,209,
    210,210,210,210,210,210,210,211,211,211,211,211,211,211,212,212,
    212,212,212,212,212,212,213,213,213,213,213,213,213,214,214,214,
    214,214,214,214,215,215,215,215,215,215,215,216,216,216,216,216,
    216,216,216,217,217,217,217,217,217,217,218,218,218,218,218,218,
    218,219,219,219,219,219,219,219,219,220,220,220,220,220,220,220,
    221,221,221,221,221,221,221,221,222,222,222,222,222,222,222,222,
    223,223,223,223,223,223,223,224,224,224,224,224,224,224,224,225,
    225,225,225,225,225,225,225,226,226,226,226,226,226,226,227,227,
    227,227,227,227,227,227,228,228,228,228,228,228,228,228,229,229,
    229,229,229,229,229,229,230,230,230,230,230,230,230,230,231,231,
    231,231,231,231,231,231,232,232,232,232,232,232,232,232,233,233,
    233,233,233,233,233,233,234,234,234,234,234,234,234,234,235,235,
    235,235,235,235,235,235,236,236,236,236,236,236,236,236,236,237,
    237,237,237,237,237,237,237,238,238,238,238,238,238,238,238,239,
    239,239,239,239,239,239,239,239,240,240,240,240,240,240,240,240,
    241,241,241,241,241,241,241,241,241,242,242,242,242,242,242,242,
    242,243,243,243,243,243,243,243,243,243,244,244,244,244,244,244,
    244,244,245,245,245,245,245,245,245,245,245,246,246,246,246,246,
    246,246,246,246,247,247,247,247,247,247,247,247,248,248,248,248,
    248,248,248,248,248,249,249,249,249,249,249,249,249,249,250,250,
    250,250,250,250,250,250,250,251,251,251,251,251,251,251,251,251,
    252,252,252,252,252,252,252,252,252,253,253,253,253,253,253,253,
    253,253,254,254,254,254,254,254,254,254,254,255,255,255,255,255,
};

static inline uint8_t gamma10_to_srgb8(int32_t v10)
{
    if (v10 <= 0) return 0U;
    if (v10 >= 1023) return 255U;
    return kGamma10Lut[v10];
}

const uint8_t *qcom_cam_gamma_lut(void)
{
    return kGammaLut;
}

size_t qcom_cam_nv12_bytes(uint32_t width, uint32_t height)
{
    if (width == 0U || height == 0U || (width & 1U) || (height & 1U)) return 0U;
    return (size_t)width * (size_t)height + ((size_t)width * (size_t)height) / 2U;
}

size_t qcom_cam_yuy2_bytes(uint32_t width, uint32_t height)
{
    if (width == 0U || height == 0U || (width & 1U)) return 0U;
    return (size_t)width * (size_t)height * 2U;
}

uint8_t qcom_cam_raw10_px8(const uint8_t *row, uint32_t x)
{
    return row[(x >> 2) * 5U + (x & 3U)];
}

uint16_t qcom_cam_raw10_px10(const uint8_t *row, uint32_t x)
{
    const size_t base = (size_t)(x >> 2) * 5U;
    const uint32_t lane = x & 3U;
    return (uint16_t)(((uint32_t)row[base + lane] << 2) |
                      ((uint32_t)(row[base + 4U] >> (lane * 2U)) & 0x03U));
}

void qcom_cam_raw10_pack4(uint8_t out[5], uint16_t p0, uint16_t p1, uint16_t p2, uint16_t p3)
{
    out[0] = (uint8_t)((p0 >> 2) & 0xFFU);
    out[1] = (uint8_t)((p1 >> 2) & 0xFFU);
    out[2] = (uint8_t)((p2 >> 2) & 0xFFU);
    out[3] = (uint8_t)((p3 >> 2) & 0xFFU);
    out[4] = (uint8_t)((p0 & 3U) | ((p1 & 3U) << 2) | ((p2 & 3U) << 4) | ((p3 & 3U) << 6));
}

static inline uint8_t clamp_u8(int32_t v)
{
    if (v < 0) return 0U;
    if (v > 255) return 255U;
    return (uint8_t)v;
}

static inline uint8_t clamp_range_u8(int32_t v, int32_t lo, int32_t hi)
{
    if (v < lo) return (uint8_t)lo;
    if (v > hi) return (uint8_t)hi;
    return (uint8_t)v;
}

/* Signed division by 65536 with round-to-nearest-zero-symmetric (UBSan-clean, no negative right-shift). */
static inline int32_t div_round_65536(int32_t x)
{
    if (x >= 0) return (x + 32768) / 65536;
    return -((-x + 32768) / 65536);
}

/* Gentle Q8 S-curve tone contrast (monotonic, 0->0, 128->128, 255->255, neutral gray preserved). */
static inline uint8_t apply_tone_contrast(uint8_t x)
{
    const int32_t ix = (int32_t)x;
    const int32_t d  = ix - 128;
    const int32_t w  = ix * (255 - ix);
    const int32_t num = d * w;
    const int32_t delta = (num >= 0) ? ((num + 65536) / 131072) : -((-num + 65536) / 131072);
    return clamp_u8(ix + delta);
}

/* Exact ITU-R BT.709 limited-range luma [16, 235]. */
static inline uint8_t rgb_to_bt709_y(int32_t r, int32_t g, int32_t b)
{
    return clamp_range_u8(((47 * r + 157 * g + 16 * b + 128) >> 8) + 16, 16, 235);
}

/* Shadow-attenuated chroma saturation Q8 (~1.28x = 328/256 for mid/highlights, rolling off for Y < 56). */
static inline int32_t bt709_sat_q8(int32_t ym)
{
    if (ym >= 56) return 328;
    const int32_t scale = (ym > 16) ? (ym - 16) : 0; /* 0..40 */
    return (328 * scale) / 40;
}

/* Exact ITU-R BT.709 limited-range Cb/Cr [16, 240] with exact 128 for neutral gray (R==G==B). */
static inline void rgb_to_bt709_uv(int32_t r, int32_t g, int32_t b, int32_t sat_q8,
                                   int32_t *out_du, int32_t *out_dv,
                                   uint8_t *out_u, uint8_t *out_v)
{
    const int32_t du = div_round_65536((-26 * r - 86 * g + 112 * b) * sat_q8);
    const int32_t dv = div_round_65536((112 * r - 102 * g - 10 * b) * sat_q8);
    if (out_du) *out_du = du;
    if (out_dv) *out_dv = dv;
    *out_u = clamp_range_u8(du + 128, 16, 240);
    *out_v = clamp_range_u8(dv + 128, 16, 240);
}

static inline int32_t clamp_10(int32_t v)
{
    if (v < 0) return 0;
    if (v > 1023) return 1023;
    return v;
}

/* Read two adjacent 10-bit pixels (sx even -> lane is 0 or 2 within the same 5-byte MIPI group!) */
static inline void read_raw10_pair(const uint8_t *row, uint32_t sx_even, int32_t blk,
                                   int32_t *out0, int32_t *out1)
{
    const uint8_t *g = row + (size_t)(sx_even >> 2) * 5U;
    const uint8_t lsb = g[4];
    int32_t a, b;
    if ((sx_even & 2U) == 0U) {
        a = (int32_t)(((uint32_t)g[0] << 2) | (lsb & 3U)) - blk;
        b = (int32_t)(((uint32_t)g[1] << 2) | ((lsb >> 2) & 3U)) - blk;
    } else {
        a = (int32_t)(((uint32_t)g[2] << 2) | ((lsb >> 4) & 3U)) - blk;
        b = (int32_t)(((uint32_t)g[3] << 2) | ((lsb >> 6) & 3U)) - blk;
    }
    *out0 = (a > 0) ? a : 0;
    *out1 = (b > 0) ? b : 0;
}

static inline void split_bayer(QcomCamBayerFmt fmt, int32_t p00, int32_t p01,
                               int32_t p10, int32_t p11,
                               int32_t *out_r, int32_t *out_g, int32_t *out_b)
{
    switch (fmt) {
    case QCOM_CAM_BAYER_GRBG:
        *out_g = (p00 + p11 + 1) >> 1; *out_r = p01; *out_b = p10;
        break;
    case QCOM_CAM_BAYER_BGGR:
        *out_b = p00; *out_g = (p01 + p10 + 1) >> 1; *out_r = p11;
        break;
    case QCOM_CAM_BAYER_RGGB:
        *out_r = p00; *out_g = (p01 + p10 + 1) >> 1; *out_b = p11;
        break;
    case QCOM_CAM_BAYER_GBRG:
    default:
        *out_g = (p00 + p11 + 1) >> 1; *out_b = p01; *out_r = p10;
        break;
    }
}

/* Smooth EMA state for AWB/AE so brightness and white balance never flicker frame-to-frame */
static uint32_t gEmaGainR = 0U, gEmaGainG = 0U, gEmaGainB = 0U;
static uint32_t gEmaRawW = 0U;
static uint32_t gEmaFmt = 0xFFFFFFFFU;

static void compute_ae_awb_gains(const uint8_t *raw, uint32_t raw_w, uint32_t raw_h,
                                 uint32_t raw_stride, QcomCamBayerFmt fmt, int32_t blk,
                                 uint32_t *out_gain_r, uint32_t *out_gain_g, uint32_t *out_gain_b)
{
    if (gEmaRawW != raw_w || gEmaFmt != (uint32_t)fmt) {
        gEmaGainR = 0U;
        gEmaGainG = 0U;
        gEmaGainB = 0U;
        gEmaRawW = raw_w;
        gEmaFmt = (uint32_t)fmt;
    }
    /* Center-weighted 30x16 sampling grid in full 10-bit precision */
    uint64_t sum_r = 0ULL, sum_g = 0ULL, sum_b = 0ULL;
    uint32_t weight_total = 0U;
    uint32_t clipped_total = 0U;

    for (uint32_t gy = 1U; gy < 17U; gy++) {
        uint32_t sy = ((gy * raw_h) / 18U) & ~1U;
        if (sy + 1U >= raw_h) sy = (raw_h - 2U) & ~1U;
        const uint8_t *r0 = raw + (size_t)sy * raw_stride;
        const uint8_t *r1 = r0 + raw_stride;
        const uint32_t wy = (gy >= 5U && gy <= 12U) ? 2U : 1U;
        for (uint32_t gx = 1U; gx < 31U; gx++) {
            uint32_t sx = ((gx * raw_w) / 32U) & ~1U;
            if (sx + 1U >= raw_w) sx = (raw_w - 2U) & ~1U;
            int32_t p00, p01, p10, p11;
            read_raw10_pair(r0, sx, blk, &p00, &p01);
            read_raw10_pair(r1, sx, blk, &p10, &p11);
            if (sx + 5U < raw_w) {
                int32_t q00, q01, q10, q11;
                read_raw10_pair(r0, sx + 4U, blk, &q00, &q01);
                read_raw10_pair(r1, sx + 4U, blk, &q10, &q11);
                p00 = (p00 + q00 + 1) >> 1;
                p01 = (p01 + q01 + 1) >> 1;
                p10 = (p10 + q10 + 1) >> 1;
                p11 = (p11 + q11 + 1) >> 1;
            }
            /* Ignore clipped highlights (> 920) in gray-world AWB so lamps don't skew white balance */
            if (p00 > 920 && p01 > 920 && p10 > 920 && p11 > 920) {
                clipped_total++;
                continue;
            }
            int32_t rr, gg, bb;
            split_bayer(fmt, p00, p01, p10, p11, &rr, &gg, &bb);
            const uint32_t w = (gx >= 9U && gx <= 22U) ? (wy * 2U) : wy;
            sum_r += (uint64_t)rr * w;
            sum_g += (uint64_t)gg * w;
            sum_b += (uint64_t)bb * w;
            weight_total += w;
        }
    }

    uint32_t avg_r, avg_g, avg_b;
    if (weight_total > 0U) {
        avg_r = (uint32_t)(sum_r / weight_total);
        avg_g = (uint32_t)(sum_g / weight_total);
        avg_b = (uint32_t)(sum_b / weight_total);
    } else if (clipped_total > 0U) {
        /* Entire scene is overexposed: report high luma so hardware AE steps exposure down immediately */
        avg_r = 950U;
        avg_g = 950U;
        avg_b = 950U;
    } else {
        avg_r = 1U;
        avg_g = 1U;
        avg_b = 1U;
    }

    /* Target 10-bit linear green = 220 (~22% linear -> crisp ~128-145 sRGB middle gray) */
    uint32_t gain_g = (avg_g >= 8U) ? ((220U * 256U) / avg_g) : (10U * 256U);
    if (gain_g < 192U) gain_g = 192U;
    if (gain_g > 10U * 256U) gain_g = 10U * 256U;

    /* Gray-world AWB with conservative 0.6x..2.4x clamp to preserve real scene hues */
    uint32_t gain_r = (avg_r >= 4U) ? (uint32_t)(((uint64_t)gain_g * avg_g) / avg_r) : gain_g;
    uint32_t gain_b = (avg_b >= 4U) ? (uint32_t)(((uint64_t)gain_g * avg_g) / avg_b) : gain_g;
    const uint32_t min_ch = (gain_g * 154U) >> 8; /* 0.60x */
    const uint32_t max_ch = (gain_g * 614U) >> 8; /* 2.40x */
    if (gain_r < min_ch) gain_r = min_ch;
    if (gain_r > max_ch) gain_r = max_ch;
    if (gain_b < min_ch) gain_b = min_ch;
    if (gain_b > max_ch) gain_b = max_ch;

    /* Temporal EMA smoothing with ~1.5% deadband (reset on first call or large scene jump > 2x) */
    if (gEmaGainG == 0U ||
        gain_g > gEmaGainG * 2U || gEmaGainG > gain_g * 2U) {
        gEmaGainR = gain_r;
        gEmaGainG = gain_g;
        gEmaGainB = gain_b;
    } else {
        const uint32_t db_r = (gEmaGainR >> 6) + 1U;
        const uint32_t db_g = (gEmaGainG >> 6) + 1U;
        const uint32_t db_b = (gEmaGainB >> 6) + 1U;
        const uint32_t dr = (gain_r > gEmaGainR) ? (gain_r - gEmaGainR) : (gEmaGainR - gain_r);
        const uint32_t dg = (gain_g > gEmaGainG) ? (gain_g - gEmaGainG) : (gEmaGainG - gain_g);
        const uint32_t db = (gain_b > gEmaGainB) ? (gain_b - gEmaGainB) : (gEmaGainB - gain_b);
        if (dr > db_r) gEmaGainR = (gEmaGainR * 7U + gain_r + 4U) >> 3;
        if (dg > db_g) gEmaGainG = (gEmaGainG * 7U + gain_g + 4U) >> 3;
        if (db > db_b) gEmaGainB = (gEmaGainB * 7U + gain_b + 4U) >> 3;
    }

    *out_gain_r = gEmaGainR;
    *out_gain_g = gEmaGainG;
    *out_gain_b = gEmaGainB;

    /* Record center 4x2 raw10 patch & stats for telemetry + hardware AE feedback */
    const uint32_t cy = (raw_h >> 1) & ~1U;
    const uint32_t cx = (raw_w >> 1) & ~3U;
    const uint8_t *cr0 = raw + (size_t)cy * raw_stride;
    const uint8_t *cr1 = cr0 + raw_stride;
    yudi_cam_isp_stats.avg_r  = avg_r;
    yudi_cam_isp_stats.avg_g  = avg_g;
    yudi_cam_isp_stats.avg_b  = avg_b;
    yudi_cam_isp_stats.gain_r = gEmaGainR;
    yudi_cam_isp_stats.gain_g = gEmaGainG;
    yudi_cam_isp_stats.gain_b = gEmaGainB;
    yudi_cam_isp_stats.raw_quad[0] = qcom_cam_raw10_px10(cr0, cx);
    yudi_cam_isp_stats.raw_quad[1] = qcom_cam_raw10_px10(cr0, cx + 1U);
    yudi_cam_isp_stats.raw_quad[2] = qcom_cam_raw10_px10(cr1, cx);
    yudi_cam_isp_stats.raw_quad[3] = qcom_cam_raw10_px10(cr1, cx + 1U);
    for (uint32_t k = 0U; k < 4U; k++) {
        yudi_cam_isp_stats.raw_row4[k]      = qcom_cam_raw10_px10(cr0, cx + k);
        yudi_cam_isp_stats.raw_row4[4U + k] = qcom_cam_raw10_px10(cr1, cx + k);
    }
}

/* Full 10-bit Bayer -> AWB -> 3x3 sRGB CCM -> 10-bit Gamma LUT -> sRGB8 */
static inline void debayer_px_srgb(const uint8_t *r0, const uint8_t *r1, uint32_t sx_even,
                                   QcomCamBayerFmt fmt, int32_t blk,
                                   uint32_t gain_r, uint32_t gain_g, uint32_t gain_b,
                                   uint8_t *out_r, uint8_t *out_g, uint8_t *out_b)
{
    int32_t p00, p01, p10, p11;
    read_raw10_pair(r0, sx_even, blk, &p00, &p01);
    read_raw10_pair(r1, sx_even, blk, &p10, &p11);

    int32_t r_lin, g_lin, b_lin;
    split_bayer(fmt, p00, p01, p10, p11, &r_lin, &g_lin, &b_lin);

    const int32_t rw = clamp_10((int32_t)(((uint32_t)r_lin * gain_r) >> 8));
    const int32_t gw = clamp_10((int32_t)(((uint32_t)g_lin * gain_g) >> 8));
    const int32_t bw = clamp_10((int32_t)(((uint32_t)b_lin * gain_b) >> 8));

    /* Natural 3x3 sRGB Color Correction Matrix (Q8, exact row sums = 256 -> white balance preserved,
     * gentle off-diagonals prevent green-channel underflow / magenta cast in dark eyes & shadows). */
    const int32_t rc_num = 333 * rw - 51 * gw -  26 * bw;
    const int32_t gc_num = -38 * rw + 332 * gw - 38 * bw;
    const int32_t bc_num = -26 * rw - 51 * gw + 333 * bw;
    const int32_t rc = (rc_num >= 0) ? ((rc_num + 128) / 256) : -((-rc_num + 128) / 256);
    const int32_t gc = (gc_num >= 0) ? ((gc_num + 128) / 256) : -((-gc_num + 128) / 256);
    const int32_t bc = (bc_num >= 0) ? ((bc_num + 128) / 256) : -((-bc_num + 128) / 256);

    *out_r = apply_tone_contrast(gamma10_to_srgb8(rc));
    *out_g = apply_tone_contrast(gamma10_to_srgb8(gc));
    *out_b = apply_tone_contrast(gamma10_to_srgb8(bc));
}

int qcom_cam_debayer_raw10_to_nv12(const uint8_t *raw, uint32_t raw_w, uint32_t raw_h,
                                   uint32_t raw_stride, QcomCamBayerFmt fmt,
                                   uint8_t *nv12_dst, uint32_t dst_w, uint32_t dst_h)
{
    if (!raw || !nv12_dst || raw_w < 4U || raw_h < 4U ||
        dst_w < 2U || dst_h < 2U || (dst_w & 1U) || (dst_h & 1U)) {
        return -1;
    }
    const uint32_t min_stride = ((raw_w + 3U) / 4U) * 5U;
    if (raw_stride < min_stride) return -2;

    const int32_t blk = 64; /* 10-bit optical black level */
    uint32_t gain_r = 256U, gain_g = 256U, gain_b = 256U;
    compute_ae_awb_gains(raw, raw_w, raw_h, raw_stride, fmt, blk, &gain_r, &gain_g, &gain_b);

    uint8_t *y_plane  = nv12_dst;
    uint8_t *uv_plane = nv12_dst + (size_t)dst_w * dst_h;
    const uint32_t step_x = ((raw_w - 2U) << 16) / dst_w;
    const uint32_t step_y = ((raw_h - 2U) << 16) / dst_h;
    const uint32_t max_sx = (raw_w - 2U) & ~1U;
    const uint32_t max_sy = (raw_h - 2U) & ~1U;

    for (uint32_t dy = 0U; dy < dst_h; dy++) {
        uint32_t sy = ((dy * step_y) >> 16) & ~1U;
        if (sy > max_sy) sy = max_sy;
        const uint8_t *r0 = raw + (size_t)sy * raw_stride;
        const uint8_t *r1 = r0 + raw_stride;
        uint8_t *y_row  = y_plane + (size_t)dy * dst_w;
        uint8_t *uv_row = ((dy & 1U) == 0U) ? (uv_plane + (size_t)(dy >> 1) * dst_w) : NULL;

        uint32_t fx = 0U;
        for (uint32_t dx = 0U; dx < dst_w; dx++, fx += step_x) {
            uint32_t sx = (fx >> 16) & ~1U;
            if (sx > max_sx) sx = max_sx;
            uint8_t r8, g8, b8;
            debayer_px_srgb(r0, r1, sx, fmt, blk, gain_r, gain_g, gain_b, &r8, &g8, &b8);

            const uint8_t yv = rgb_to_bt709_y(r8, g8, b8);
            y_row[dx] = yv;
            if (uv_row && ((dx & 1U) == 0U)) {
                const int32_t sat_q8 = bt709_sat_q8((int32_t)yv);
                rgb_to_bt709_uv(r8, g8, b8, sat_q8, NULL, NULL, &uv_row[dx], &uv_row[dx + 1U]);
            }
        }
    }
    return 0;
}

int qcom_cam_debayer_raw10_to_yuy2(const uint8_t *raw, uint32_t raw_w, uint32_t raw_h,
                                   uint32_t raw_stride, QcomCamBayerFmt fmt,
                                   uint8_t *yuy2_dst, uint32_t dst_w, uint32_t dst_h)
{
    if (!raw || !yuy2_dst || raw_w < 4U || raw_h < 4U ||
        dst_w < 2U || dst_h < 1U || (dst_w & 1U)) {
        return -1;
    }
    const uint32_t min_stride = ((raw_w + 3U) / 4U) * 5U;
    if (raw_stride < min_stride) return -2;

    const int32_t blk = 64; /* 10-bit optical black level */
    uint32_t gain_r = 256U, gain_g = 256U, gain_b = 256U;
    compute_ae_awb_gains(raw, raw_w, raw_h, raw_stride, fmt, blk, &gain_r, &gain_g, &gain_b);

    const uint32_t step_x = ((raw_w - 2U) << 16) / dst_w;
    const uint32_t step_y = ((raw_h - 2U) << 16) / dst_h;
    const uint32_t max_sx = (raw_w - 2U) & ~1U;
    const uint32_t max_sy = (raw_h - 2U) & ~1U;

    uint64_t chroma_acc = 0ULL;
    uint32_t chroma_cnt = 0U;

    for (uint32_t dy = 0U; dy < dst_h; dy++) {
        uint32_t sy = ((dy * step_y) >> 16) & ~1U;
        if (sy > max_sy) sy = max_sy;
        const uint8_t *r0 = raw + (size_t)sy * raw_stride;
        const uint8_t *r1 = r0 + raw_stride;
        uint8_t *dst_row = yuy2_dst + (size_t)dy * dst_w * 2U;
        const int sample_row = ((dy & 15U) == 0U);

        uint32_t fx = 0U;
        for (uint32_t dx = 0U; dx < dst_w; dx += 2U) {
            uint32_t sx0 = (fx >> 16) & ~1U;
            fx += step_x;
            uint32_t sx1 = (fx >> 16) & ~1U;
            fx += step_x;
            if (sx0 > max_sx) sx0 = max_sx;
            if (sx1 > max_sx) sx1 = max_sx;

            uint8_t r0p, g0p, b0p, r1p, g1p, b1p;
            debayer_px_srgb(r0, r1, sx0, fmt, blk, gain_r, gain_g, gain_b, &r0p, &g0p, &b0p);
            debayer_px_srgb(r0, r1, sx1, fmt, blk, gain_r, gain_g, gain_b, &r1p, &g1p, &b1p);

            const int32_t rm = ((int32_t)r0p + (int32_t)r1p + 1) >> 1;
            const int32_t gm = ((int32_t)g0p + (int32_t)g1p + 1) >> 1;
            const int32_t bm = ((int32_t)b0p + (int32_t)b1p + 1) >> 1;

            const uint8_t y0 = rgb_to_bt709_y(r0p, g0p, b0p);
            const uint8_t y1 = rgb_to_bt709_y(r1p, g1p, b1p);
            /* Shadow-attenuated BT.709 chroma saturation boost (~1.28x, rolling off below Y=56) */
            const int32_t ym = ((int32_t)y0 + (int32_t)y1) >> 1;
            const int32_t sat_q8 = bt709_sat_q8(ym);
            int32_t du = 0, dv = 0;
            uint8_t u8 = 128U, v8 = 128U;
            rgb_to_bt709_uv(rm, gm, bm, sat_q8, &du, &dv, &u8, &v8);

            dst_row[dx * 2U + 0U] = y0;
            dst_row[dx * 2U + 1U] = u8;
            dst_row[dx * 2U + 2U] = y1;
            dst_row[dx * 2U + 3U] = v8;

            if (sample_row && ((dx & 15U) == 0U)) {
                chroma_acc += (uint64_t)((du < 0 ? -du : du) + (dv < 0 ? -dv : dv));
                chroma_cnt++;
            }
        }
    }
    yudi_cam_isp_stats.chroma_dev = chroma_cnt ? (uint32_t)((chroma_acc * 16ULL) / chroma_cnt) : 0U;
    return 0;
}
