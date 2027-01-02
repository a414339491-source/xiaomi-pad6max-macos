// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8450/SM8475 (yudi) DPU 8.1 DSPP_0/DSPP_1 PCC v4 color calibration math (True Tone,
// Night Shift, Color Filters, GammaTable fit). Portable C++17, zero floating-point
// operations (-mgeneral-regs-only safe for XNU kernel and host ASan/UBSan tests).
//
// Ported from onepluspad-2pro-macos Sm8750Dpu/{DpuPcc.h,DpuNightShift.h} (#797/#821 80c0c3d9)
// and NativeGopDisplay/GopColorLog.h, adapted to SM8450/SM8475 DPU 8.1 dual-DSPP layout.
#pragma once

#include <stdint.h>
#include <string.h>

namespace yudi_pcc {

// SM8450/SM8475 DPU 8.1 hardware register offsets (MDP-relative, Linux mainline dpu_8_1_sm8450.h).
constexpr unsigned kDsppCount = 2u;
constexpr uint32_t kDsppBases[kDsppCount] = {0x54000u, 0x56000u};
constexpr uint32_t kDsppPccOffset = 0x1700u;

constexpr uint32_t kPccOpMode = 0x00u;
constexpr uint32_t kPccEn = 1u;
constexpr uint32_t kPccConstOffset[3] = {0x04u, 0x08u, 0x0cu};
// [output][input], S3.15 in 18-bit two's complement (0x8000 = 1.0):
//   input R -> outputs R, G, B at +0x10, +0x14, +0x18
//   input G -> outputs R, G, B at +0x1c, +0x20, +0x24
//   input B -> outputs R, G, B at +0x28, +0x2c, +0x30
constexpr uint32_t kPccCoef[3][3] = {
    {0x10u, 0x1cu, 0x28u},
    {0x14u, 0x20u, 0x2cu},
    {0x18u, 0x24u, 0x30u},
};
constexpr uint32_t kPccWordMask = 0x3ffffu;

// CTL_0 (0x15000) flush registers for DSPP_0/DSPP_1 PCC.
constexpr uint32_t kCtlDspp0Flush = 0x013cu;  // + 4 * d for d in 0..1
constexpr uint32_t kDsppFlushPcc = 1u << 4;
constexpr uint32_t kCtlFlushDspp = 1u << 29;

constexpr uint32_t pccReg(unsigned dspp, uint32_t off) {
    return kDsppBases[dspp] + kDsppPccOffset + off;
}

inline int32_t pccSignedQ15(uint32_t word) {
    word &= kPccWordMask;
    return (word & 0x20000u) ? int32_t(word | ~kPccWordMask) : int32_t(word);
}

// ----------------------------------------------------------------------------- Q16.16 Matrix Math

constexpr int32_t kOne = 1 << 16;  // Q16.16

struct Matrix {
    int32_t m[3][3];  // [output][input], Q16.16
};

constexpr Matrix identity() {
    return Matrix{{{kOne, 0, 0}, {0, kOne, 0}, {0, 0, kOne}}};
}

inline bool same(const Matrix &a, const Matrix &b) {
    for (unsigned o = 0; o < 3; ++o)
        for (unsigned i = 0; i < 3; ++i)
            if (a.m[o][i] != b.m[o][i]) return false;
    return true;
}

inline bool isDiagonal(const Matrix &a, int32_t slack = kOne / 256) {
    if (slack < 0) return false;
    for (unsigned o = 0; o < 3; ++o)
        for (unsigned i = 0; i < 3; ++i)
            if (o != i && (a.m[o][i] > slack || a.m[o][i] < -slack)) return false;
    return true;
}

inline bool isIdentity(const Matrix &a) { return same(a, identity()); }

inline Matrix diagonal(int32_t r, int32_t g, int32_t b) {
    return Matrix{{{r, 0, 0}, {0, g, 0}, {0, 0, b}}};
}

inline int32_t milli(int32_t q16) {
    return int32_t((int64_t(q16) * 1000 + (q16 >= 0 ? kOne / 2 : -kOne / 2)) / kOne);
}

inline int32_t fromMilli(int32_t m) {
    return int32_t((int64_t(m) * kOne + (m >= 0 ? 500 : -500)) / 1000);
}

// ----------------------------------------------------------------------------- S31.32 Decoding

constexpr uint64_t kS3132Limit = 4ull << 32;  // +-4.0, the PCC's range

struct Decoded {
    bool ok = false;
    const char *why = "";
    Matrix m{};
    unsigned negativeTwos = 0;
    unsigned negativeSignMagnitude = 0;
};

inline Decoded decodeS3132(const uint64_t raw[9], bool acceptSignMagnitude = true) {
    Decoded d;
    if (!raw) {
        d.why = "null matrix";
        return d;
    }
    for (unsigned k = 0; k < 9; ++k) {
        const uint64_t v = raw[k];
        uint64_t magnitude = 0;
        bool negative = false;
        if (!(v >> 63)) {
            magnitude = v;
        } else if ((~v + 1u) <= kS3132Limit) {  // two's complement
            magnitude = ~v + 1u;
            negative = true;
            ++d.negativeTwos;
        } else if (acceptSignMagnitude && (v & ~(1ull << 63)) <= kS3132Limit) {  // sign-magnitude
            magnitude = v & ~(1ull << 63);
            negative = true;
            ++d.negativeSignMagnitude;
        } else {
            d.why = "a negative coefficient is outside +-4.0";
            return d;
        }
        if (magnitude > kS3132Limit) {
            d.why = "a coefficient is larger than 4.0";
            return d;
        }
        const int32_t q16 = int32_t((magnitude + 0x8000u) >> 16);
        d.m.m[k / 3][k % 3] = negative ? -q16 : q16;
    }
    d.ok = true;
    d.why = "ok";
    return d;
}

// a * b (b applied first), Q16.16, overflow-free, rounded away from zero at exact half steps, clamped.
inline Matrix multiply(const Matrix &a, const Matrix &b, int32_t limit = 8 * kOne) {
    Matrix r{};
    if (limit <= 0) return r;
    for (unsigned o = 0; o < 3; ++o) {
        for (unsigned i = 0; i < 3; ++i) {
            int64_t whole = 0, fraction = 0;
            for (unsigned k = 0; k < 3; ++k) {
                const int64_t product = int64_t(a.m[o][k]) * b.m[k][i];
                const int64_t remainder = product % kOne;
                whole += product / kOne - (remainder < 0);
                fraction += remainder < 0 ? remainder + kOne : remainder;
            }
            whole += fraction / kOne;
            int64_t s = whole + (fraction % kOne + kOne / 2 - (whole < 0)) / kOne;
            if (s > limit) s = limit;
            if (s < -limit) s = -limit;
            r.m[o][i] = int32_t(s);
        }
    }
    return r;
}

// x^(1/2.2) for x = i/256, Q16.16 (round((i / 256) ** (1 / 2.2) * 65536), i = 0..256).
constexpr uint32_t kEncode[257] = {
    0, 5270, 7222, 8684, 9897, 10953, 11900, 12763, 13562, 14308, 15010, 15674,
    16307, 16911, 17490, 18047, 18585, 19104, 19607, 20094, 20569, 21030, 21479, 21918,
    22346, 22764, 23174, 23575, 23968, 24353, 24731, 25103, 25467, 25826, 26179, 26526,
    26868, 27205, 27537, 27864, 28186, 28504, 28818, 29128, 29434, 29736, 30035, 30330,
    30621, 30910, 31195, 31477, 31756, 32032, 32306, 32576, 32844, 33109, 33372, 33632,
    33890, 34146, 34399, 34650, 34899, 35146, 35391, 35634, 35874, 36113, 36350, 36585,
    36819, 37050, 37280, 37508, 37735, 37960, 38183, 38405, 38625, 38844, 39061, 39277,
    39491, 39704, 39916, 40126, 40335, 40543, 40749, 40954, 41158, 41361, 41563, 41763,
    41962, 42160, 42357, 42553, 42748, 42942, 43135, 43326, 43517, 43707, 43895, 44083,
    44270, 44456, 44641, 44825, 45008, 45190, 45371, 45552, 45731, 45910, 46088, 46265,
    46442, 46617, 46792, 46966, 47139, 47311, 47483, 47654, 47824, 47994, 48162, 48331,
    48498, 48665, 48831, 48996, 49160, 49324, 49488, 49650, 49812, 49974, 50135, 50295,
    50454, 50613, 50772, 50930, 51087, 51243, 51399, 51555, 51710, 51864, 52018, 52171,
    52324, 52476, 52628, 52779, 52930, 53080, 53229, 53378, 53527, 53675, 53823, 53970,
    54116, 54263, 54408, 54554, 54698, 54843, 54987, 55130, 55273, 55416, 55558, 55699,
    55840, 55981, 56122, 56262, 56401, 56540, 56679, 56817, 56955, 57093, 57230, 57367,
    57503, 57639, 57774, 57910, 58044, 58179, 58313, 58447, 58580, 58713, 58845, 58978,
    59110, 59241, 59372, 59503, 59634, 59764, 59893, 60023, 60152, 60281, 60409, 60538,
    60665, 60793, 60920, 61047, 61173, 61300, 61426, 61551, 61677, 61802, 61926, 62051,
    62175, 62299, 62422, 62545, 62668, 62791, 62913, 63035, 63157, 63279, 63400, 63521,
    63641, 63762, 63882, 64002, 64121, 64241, 64360, 64478, 64597, 64715, 64833, 64951,
    65069, 65186, 65303, 65420, 65536,
};

inline int32_t encodeGain(int32_t d) {
    if (d <= 0) return 0;
    if (d >= kOne) return d;
    const uint32_t i = uint32_t(d) >> 8, f = uint32_t(d) & 0xffu;
    return int32_t(kEncode[i] + ((kEncode[i + 1] - kEncode[i]) * f + 128u) / 256u);
}

// #821 exact row-sum gamma-2.2 encoding: each row scaled by encodeGain(w) / w.
// Exact for every grey and for every colour on a diagonal matrix; first-order accurate around grey.
inline Matrix encode(const Matrix &linear) {
    Matrix r = linear;
    for (auto &row : r.m) {
        const int64_t w = int64_t(row[0]) + row[1] + row[2];
        if (w <= 0) continue;
        const int64_t gain = encodeGain(int32_t(w));
        for (int32_t &q : row) {
            const int64_t scaled = q * gain;
            q = int32_t((scaled + (scaled < 0 ? -w : w) / 2) / w);
        }
    }
    return r;
}

// ----------------------------------------------------------------------------- Gamma Table Fit

constexpr unsigned kGammaEntries = 256u;
constexpr unsigned kGammaChannelWords = 257u;
constexpr unsigned kGammaWords = 3u * kGammaChannelWords;  // 0xc0c bytes

struct GammaFit {
    bool ok = false;
    const char *why = "";
    Matrix m = identity();
    unsigned reference = 0;
    uint32_t worstMilli = 0;
};

inline GammaFit fitGamma(const uint32_t *w, unsigned words) {
    GammaFit g;
    if (!w || words < kGammaWords) {
        g.why = "no 0xc0c-byte table";
        return g;
    }
    const uint32_t *ch[3] = {w + 1, w + 1 + kGammaChannelWords, w + 1 + 2 * kGammaChannelWords};
    for (unsigned c = 1; c < 3; ++c)
        if (ch[c][kGammaEntries - 1] > ch[g.reference][kGammaEntries - 1]) g.reference = c;
    const uint32_t *ref = ch[g.reference];
    const uint64_t top = ref[kGammaEntries - 1];
    if (!top) {
        g.why = "every ramp ends at 0";
        return g;
    }
    for (unsigned c = 0; c < 3; ++c)
        for (unsigned k = 1; k < kGammaEntries; ++k)
            if (ch[c][k] < ch[c][k - 1]) {
                g.why = "a ramp is not monotonic";
                return g;
            }
    int32_t gain[3];
    for (unsigned c = 0; c < 3; ++c) {
        uint64_t sc = 0, sr = 0;
        for (unsigned k = 0; k < kGammaEntries; ++k) {
            sc += ch[c][k];
            sr += ref[k];
        }
        gain[c] = sr ? int32_t((sc * kOne + sr / 2) / sr) : 0;
        for (unsigned k = 0; k < kGammaEntries; ++k) {
            const int64_t want = (int64_t(ref[k]) * gain[c] + kOne / 2) / kOne;
            const int64_t dev = int64_t(ch[c][k]) - want;
            const uint64_t magnitude = uint64_t(dev < 0 ? -dev : dev);
            const uint32_t mdev = uint32_t((magnitude * 1000 + top / 2) / top);
            if (mdev > g.worstMilli) g.worstMilli = mdev;
        }
    }
    if (g.worstMilli > 20u) {
        g.why = "the ramps are not scaled copies of each other";
        return g;
    }
    g.m = diagonal(gain[0], gain[1], gain[2]);
    g.ok = true;
    g.why = "ok";
    return g;
}

// ----------------------------------------------------------------------------- PCC Words & Programs

struct Words {
    uint32_t w[3][3] = {};
    unsigned clampedNegative = 0;
    unsigned saturated = 0;
};

inline Words pccWords(const Matrix &m, bool allowNegative = true) {
    Words r;
    for (unsigned o = 0; o < 3; ++o) {
        for (unsigned i = 0; i < 3; ++i) {
            int64_t q = m.m[o][i];
            if (q < 0 && !allowNegative) {
                q = 0;
                ++r.clampedNegative;
            }
            int64_t v = q >= 0 ? (q + 1) / 2 : -((-q + 1) / 2);
            if (v > 0x1ffff) {
                v = 0x1ffff;
                ++r.saturated;
            }
            if (v < -0x20000) {
                v = -0x20000;
                ++r.saturated;
            }
            r.w[o][i] = uint32_t(v) & kPccWordMask;
        }
    }
    return r;
}

struct Program {
    Words words{};
    bool enabled = false;
};

struct PanelPcc {
    unsigned dspps = 0;
    Program dspp[kDsppCount]{};
};

inline bool same(const PanelPcc &a, const PanelPcc &b) {
    if (a.dspps != b.dspps) return false;
    for (unsigned d = 0; d < kDsppCount; ++d) {
        if (!((a.dspps >> d) & 1u)) continue;
        if (a.dspp[d].enabled != b.dspp[d].enabled) return false;
        for (unsigned o = 0; o < 3; ++o)
            for (unsigned i = 0; i < 3; ++i)
                if (a.dspp[d].words.w[o][i] != b.dspp[d].words.w[o][i]) return false;
    }
    return true;
}

// ----------------------------------------------------------------------------- NightShift & State

class NightShift {
  public:
    enum class Input { invalid, blank, accepted };

    Input setMatrix(const uint64_t raw[9]) {
        const Decoded d = decodeS3132(raw, false);
        if (!d.ok) return Input::invalid;
        bool blank = true, identityInput = true;
        for (unsigned k = 0; k < 9; ++k) {
            blank &= (raw[k] == 0);
            identityInput &= (raw[k] == (k % 4 == 0 ? 1ull << 32 : 0));
        }
        if (blank) return Input::blank;
        matrix_ = identityInput ? identity() : d.m;
        if (identityInput) correction_ = kOne;
        return Input::accepted;
    }

    void setCorrection(uint32_t u16_16) { correction_ = u16_16; }
    uint32_t correction() const { return correction_; }
    const Matrix &matrix() const { return matrix_; }
    bool neutral() const { return isIdentity(matrix_) && correction_ == uint32_t(kOne); }

    Matrix corrected(const Matrix &base = identity(), bool encodeLinear = true) const {
        Matrix m = multiply(base, encodeLinear ? encode(matrix_) : matrix_, 48 * kOne);
        for (auto &row : m.m) {
            for (int32_t &q : row) {
                const int64_t scaled = int64_t(q) * correction_;
                const int64_t rounded = (scaled + (scaled >= 0 ? kOne / 2 : -kOne / 2)) / kOne;
                q = int32_t(rounded > 4 * kOne ? 4 * kOne : rounded < -4 * kOne ? -4 * kOne : rounded);
            }
        }
        return m;
    }

  private:
    Matrix matrix_ = identity();
    uint32_t correction_ = uint32_t(kOne);
};

class State {
  public:
    static constexpr unsigned kFunctions = 16u;

    bool setMatrix(unsigned function, const Matrix &m) {
        if (function >= kFunctions) return false;
        set_ &= ~(1u << function);
        if (!isIdentity(m)) {
            slots_[function] = m;
            set_ |= (1u << function);
        }
        return true;
    }

    void setGamma(const Matrix &diag) { gamma_ = diag; }
    const Matrix &gamma() const { return gamma_; }

    Matrix linear() const {
        Matrix r = identity();
        for (unsigned f = 0; f < kFunctions; ++f)
            if ((set_ >> f) & 1u) r = multiply(slots_[f], r);
        return r;
    }

    Matrix pcc(bool encodeLinear, bool *approximate) const {
        const Matrix l = linear();
        if (approximate) *approximate = encodeLinear ? !isDiagonal(l, 0) : !isIdentity(l);
        return multiply(gamma_, encodeLinear ? encode(l) : l);
    }

    unsigned functions() const { return set_; }
    bool neutral() const { return set_ == 0u && isIdentity(gamma_); }

  private:
    Matrix slots_[kFunctions] = {};
    Matrix gamma_ = identity();
    uint32_t set_ = 0u;
};

// ----------------------------------------------------------------------------- ABI-2 swapSetColorMatrix

enum class Shape : uint8_t { zero, identity, diagonal, general };

inline Shape shape(const uint64_t m[9]) {
    bool diag = true, ident = true, zero = true;
    for (unsigned r = 0; r < 3; ++r) {
        for (unsigned c = 0; c < 3; ++c) {
            const uint64_t v = m[3 * r + c];
            zero &= (v == 0);
            if (r != c && v) diag = ident = false;
            if (r == c && v != (1ull << 32)) ident = false;
        }
    }
    return zero ? Shape::zero : ident ? Shape::identity : diag ? Shape::diagonal : Shape::general;
}

enum class SwapColorMatrixAction : uint8_t { unsupported, noopIdentity, forwardToPcc };

// Unpacks a macOS 27.3 ABI-2 120-byte IOMFBColorFixedMatrix (pre_offset[3] at +0, 3x3 S31.32 at +24,
// post_offset[3] at +96) or 72-byte raw 3x3 S31.32 when hasOffsets is false.
inline SwapColorMatrixAction planSwapColorMatrix(const void *matrix, bool hasOffsets, bool hasPcc,
                                                 uint32_t function, unsigned int arg, uint64_t raw[9]) {
    const uint64_t ident[9] = {
        1ull << 32, 0, 0,
        0, 1ull << 32, 0,
        0, 0, 1ull << 32,
    };
    if (!matrix) {
        memcpy(raw, ident, sizeof(ident));
    } else {
        const uint8_t *bytes = static_cast<const uint8_t *>(matrix);
        if (hasOffsets) {
            uint64_t offsets[6];
            memcpy(offsets, bytes, 24);
            memcpy(offsets + 3, bytes + 96, 24);
            for (uint64_t o : offsets)
                if (o) return SwapColorMatrixAction::unsupported;
            memcpy(raw, bytes + 24, sizeof(ident));
        } else {
            memcpy(raw, bytes, sizeof(ident));
        }
    }
    if (!hasPcc) {
        return (function < State::kFunctions && arg == 0 && shape(raw) == Shape::identity)
                   ? SwapColorMatrixAction::noopIdentity
                   : SwapColorMatrixAction::unsupported;
    }
    return SwapColorMatrixAction::forwardToPcc;
}

// ----------------------------------------------------------------------------- Combined PanelPcc Target

inline PanelPcc buildPanelPcc(const PanelPcc &base, const NightShift &ns, const State &st,
                              bool encodeLinear = true, bool allowNegative = true) {
    if (ns.neutral() && st.neutral()) return base;

    Matrix linearCombined = ns.matrix();
    if (st.functions() != 0u) {
        const Matrix stLin = st.linear();
        linearCombined = isIdentity(ns.matrix()) ? stLin : multiply(stLin, ns.matrix(), 48 * kOne);
    }
    Matrix encoded = encodeLinear ? encode(linearCombined) : linearCombined;
    if (!isIdentity(st.gamma())) {
        encoded = multiply(st.gamma(), encoded, 48 * kOne);
    }

    PanelPcc result{};
    result.dspps = base.dspps;
    for (unsigned d = 0; d < kDsppCount; ++d) {
        if (!((base.dspps >> d) & 1u)) continue;
        Matrix baseMatrix = identity();
        if (base.dspp[d].enabled) {
            for (unsigned o = 0; o < 3; ++o)
                for (unsigned i = 0; i < 3; ++i)
                    baseMatrix.m[o][i] = pccSignedQ15(base.dspp[d].words.w[o][i]) * 2;
        }
        Matrix m = multiply(baseMatrix, encoded, 48 * kOne);
        const uint32_t corr = ns.correction();
        if (corr != uint32_t(kOne)) {
            for (auto &row : m.m) {
                for (int32_t &q : row) {
                    const int64_t scaled = int64_t(q) * corr;
                    const int64_t rounded = (scaled + (scaled >= 0 ? kOne / 2 : -kOne / 2)) / kOne;
                    q = int32_t(rounded > 4 * kOne ? 4 * kOne : rounded < -4 * kOne ? -4 * kOne : rounded);
                }
            }
        } else {
            for (auto &row : m.m) {
                for (int32_t &q : row) {
                    if (q > 4 * kOne) q = 4 * kOne;
                    else if (q < -4 * kOne) q = -4 * kOne;
                }
            }
        }
        result.dspp[d] = {pccWords(m, allowNegative), true};
    }
    return result;
}

}  // namespace yudi_pcc
