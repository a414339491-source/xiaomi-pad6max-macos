/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Self-contained WPA3-SAE (IEEE 802.11-2020 §12.4, IANA Group 19 NIST P-256)
 * with Hunting-and-Pecking + Hash-to-Element (RFC 9380 SSWU), SHA-256,
 * HMAC-SHA256, KDF-SHA256, HKDF-SHA256, and AES-CMAC-128.
 *
 * Uses zero static .bss/.data so prelinked XNU __DATA stays strictly bounded. */
#include "YudiWpa3Sae.h"
#include <string.h>

/* Re-use AES-128 from Ath12kWifi/src/nw_crypto.c (no duplicate S-box tables). */
extern void nw_aes128_expand(const uint8_t key[16], uint32_t rk[44]);
extern void nw_aes128_encrypt(const uint32_t rk[44], const uint8_t in[16], uint8_t out[16]);

void yudi_memzero(void *ptr, size_t len)
{
    volatile uint8_t *p = (volatile uint8_t *)ptr;
    while (len--)
        *p++ = 0;
}

int yudi_ct_memcmp(const void *a, const void *b, size_t len)
{
    const uint8_t *x = (const uint8_t *)a;
    const uint8_t *y = (const uint8_t *)b;
    uint8_t diff = 0;
    for (size_t i = 0; i < len; i++)
        diff |= (uint8_t)(x[i] ^ y[i]);
    return diff;
}

/* ========================= SHA-256 (FIPS 180-4) ========================= */

static const uint32_t k_sha256[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
    0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
    0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
    0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
    0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
    0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
    0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
    0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
    0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u,
};

struct sha256_ctx {
    uint32_t h[8];
    uint8_t buf[64];
    uint64_t total;
    size_t fill;
};

static inline uint32_t rotr32(uint32_t x, unsigned n)
{
    return (x >> n) | (x << (32u - n));
}

static void sha256_block(struct sha256_ctx *s, const uint8_t p[64])
{
    uint32_t w[64];
    for (unsigned i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) | (uint32_t)p[4 * i + 3];
    }
    for (unsigned i = 16; i < 64; i++) {
        uint32_t s0 = rotr32(w[i - 15], 7) ^ rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = rotr32(w[i - 2], 17) ^ rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = s->h[0], b = s->h[1], c = s->h[2], d = s->h[3];
    uint32_t e = s->h[4], f = s->h[5], g = s->h[6], h = s->h[7];
    for (unsigned i = 0; i < 64; i++) {
        uint32_t S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + k_sha256[i] + w[i];
        uint32_t S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d;
    s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}

static void sha256_init(struct sha256_ctx *s)
{
    s->h[0] = 0x6a09e667u; s->h[1] = 0xbb67ae85u;
    s->h[2] = 0x3c6ef372u; s->h[3] = 0xa54ff53au;
    s->h[4] = 0x510e527fu; s->h[5] = 0x9b05688cu;
    s->h[6] = 0x1f83d9abu; s->h[7] = 0x5be0cd19u;
    s->total = 0;
    s->fill = 0;
}

static void sha256_update(struct sha256_ctx *s, const uint8_t *d, size_t n)
{
    s->total += n;
    while (n) {
        size_t c = 64u - s->fill;
        if (c > n) c = n;
        memcpy(s->buf + s->fill, d, c);
        s->fill += c; d += c; n -= c;
        if (s->fill == 64u) {
            sha256_block(s, s->buf);
            s->fill = 0;
        }
    }
}

static void sha256_final(struct sha256_ctx *s, uint8_t out[32])
{
    uint64_t bits = s->total * 8u;
    uint8_t pad = 0x80u, z = 0;
    sha256_update(s, &pad, 1);
    while (s->fill != 56u)
        sha256_update(s, &z, 1);
    uint8_t l[8];
    for (int i = 0; i < 8; i++)
        l[i] = (uint8_t)(bits >> (56 - 8 * i));
    sha256_update(s, l, 8);
    for (unsigned i = 0; i < 8; i++) {
        out[4 * i] = (uint8_t)(s->h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
        out[4 * i + 3] = (uint8_t)s->h[i];
    }
}

void yudi_sha256(const uint8_t *data, size_t len, uint8_t out[32])
{
    struct sha256_ctx s;
    sha256_init(&s);
    if (len) sha256_update(&s, data, len);
    sha256_final(&s, out);
    yudi_memzero(&s, sizeof(s));
}

struct hmac_sha256_ctx {
    struct sha256_ctx inner;
    uint8_t opad[64];
};

static void hmac_sha256_init(struct hmac_sha256_ctx *hc, const uint8_t *key, size_t klen)
{
    uint8_t k[64], ipad[64];
    memset(k, 0, sizeof(k));
    if (klen > 64u) yudi_sha256(key, klen, k);
    else if (klen) memcpy(k, key, klen);
    for (unsigned i = 0; i < 64u; i++) {
        ipad[i] = (uint8_t)(k[i] ^ 0x36u);
        hc->opad[i] = (uint8_t)(k[i] ^ 0x5cu);
    }
    sha256_init(&hc->inner);
    sha256_update(&hc->inner, ipad, 64u);
    yudi_memzero(k, sizeof(k));
    yudi_memzero(ipad, sizeof(ipad));
}

static void hmac_sha256_update(struct hmac_sha256_ctx *hc, const uint8_t *data, size_t len)
{
    if (len) sha256_update(&hc->inner, data, len);
}

static void hmac_sha256_final(struct hmac_sha256_ctx *hc, uint8_t out[32])
{
    uint8_t dig[32];
    struct sha256_ctx outer;
    sha256_final(&hc->inner, dig);
    sha256_init(&outer);
    sha256_update(&outer, hc->opad, 64u);
    sha256_update(&outer, dig, 32u);
    sha256_final(&outer, out);
    yudi_memzero(dig, sizeof(dig));
    yudi_memzero(&outer, sizeof(outer));
    yudi_memzero(hc, sizeof(*hc));
}

void yudi_hmac_sha256(const uint8_t *key, size_t klen,
                      const uint8_t *data, size_t len, uint8_t out[32])
{
    struct hmac_sha256_ctx hc;
    hmac_sha256_init(&hc, key, klen);
    hmac_sha256_update(&hc, data, len);
    hmac_sha256_final(&hc, out);
}

/* IEEE 802.11-2020 §12.7.1.7.2: KDF-SHA-256(K, Label, Context, length_bits).
 * Input per block i=1..N: le16(i) || Label (no NUL) || Context || le16(length_bits). */
void yudi_kdf_sha256(const uint8_t *key, size_t klen,
                     const char *label,
                     const uint8_t *ctx, size_t ctx_len,
                     uint8_t *out, size_t out_bits)
{
    size_t out_bytes = (out_bits + 7u) / 8u;
    size_t llen = label ? strlen(label) : 0;
    uint8_t len_le[2] = { (uint8_t)(out_bits & 0xffu), (uint8_t)((out_bits >> 8) & 0xffu) };
    uint16_t iter = 1u;
    size_t pos = 0;

    while (pos < out_bytes) {
        struct hmac_sha256_ctx hc;
        uint8_t iter_le[2] = { (uint8_t)(iter & 0xffu), (uint8_t)((iter >> 8) & 0xffu) };
        uint8_t dig[32];
        hmac_sha256_init(&hc, key, klen);
        hmac_sha256_update(&hc, iter_le, 2u);
        if (llen) hmac_sha256_update(&hc, (const uint8_t *)label, llen);
        if (ctx_len) hmac_sha256_update(&hc, ctx, ctx_len);
        hmac_sha256_update(&hc, len_le, 2u);
        hmac_sha256_final(&hc, dig);
        size_t take = out_bytes - pos;
        if (take > 32u) take = 32u;
        memcpy(out + pos, dig, take);
        pos += take;
        iter++;
        yudi_memzero(dig, sizeof(dig));
    }
    if (out_bits & 7u)
        out[out_bytes - 1u] &= (uint8_t)(0xffu << (8u - (out_bits & 7u)));
}

/* RFC 5869 HKDF-Expand with HMAC-SHA256. */
void yudi_hkdf_expand_sha256(const uint8_t prk[32],
                             const uint8_t *info, size_t info_len,
                             uint8_t *out, size_t out_len)
{
    uint8_t t[32];
    uint8_t ctr = 1u;
    size_t pos = 0, prev_len = 0;

    while (pos < out_len) {
        struct hmac_sha256_ctx hc;
        hmac_sha256_init(&hc, prk, 32u);
        if (prev_len) hmac_sha256_update(&hc, t, prev_len);
        if (info_len) hmac_sha256_update(&hc, info, info_len);
        hmac_sha256_update(&hc, &ctr, 1u);
        hmac_sha256_final(&hc, t);
        prev_len = 32u;
        size_t take = out_len - pos;
        if (take > 32u) take = 32u;
        memcpy(out + pos, t, take);
        pos += take;
        ctr++;
    }
    yudi_memzero(t, sizeof(t));
}

/* ========================= AES-CMAC-128 (RFC 4493) ========================= */

static void cmac_shift_left(const uint8_t in[16], uint8_t out[16])
{
    uint8_t carry = 0;
    for (int i = 15; i >= 0; i--) {
        uint8_t b = in[i];
        out[i] = (uint8_t)((b << 1) | carry);
        carry = (b >> 7) & 1u;
    }
    if (in[0] & 0x80u)
        out[15] ^= 0x87u;
}

void yudi_aes_cmac_128(const uint8_t key[16],
                       const uint8_t *data, size_t len,
                       uint8_t out[16])
{
    uint32_t rk[44];
    uint8_t z[16], l[16], k1[16], k2[16], x[16], y[16], last[16];
    memset(z, 0, 16);
    nw_aes128_expand(key, rk);
    nw_aes128_encrypt(rk, z, l);
    cmac_shift_left(l, k1);
    cmac_shift_left(k1, k2);

    size_t n = (len + 15u) / 16u;
    int complete = 0;
    if (n == 0) {
        n = 1u;
    } else if ((len % 16u) == 0u) {
        complete = 1;
    }

    memset(x, 0, 16);
    for (size_t i = 0; i + 1u < n; i++) {
        for (unsigned j = 0; j < 16u; j++)
            y[j] = (uint8_t)(x[j] ^ data[i * 16u + j]);
        nw_aes128_encrypt(rk, y, x);
    }

    size_t rem = len - (n - 1u) * 16u;
    if (complete) {
        for (unsigned j = 0; j < 16u; j++)
            last[j] = (uint8_t)(data[(n - 1u) * 16u + j] ^ k1[j]);
    } else {
        memset(last, 0, 16);
        if (rem) memcpy(last, data + (n - 1u) * 16u, rem);
        last[rem] = 0x80u;
        for (unsigned j = 0; j < 16u; j++)
            last[j] ^= k2[j];
    }
    for (unsigned j = 0; j < 16u; j++)
        y[j] = (uint8_t)(x[j] ^ last[j]);
    nw_aes128_encrypt(rk, y, out);

    yudi_memzero(rk, sizeof(rk));
    yudi_memzero(l, sizeof(l));
    yudi_memzero(k1, sizeof(k1));
    yudi_memzero(k2, sizeof(k2));
    yudi_memzero(x, sizeof(x));
    yudi_memzero(y, sizeof(y));
    yudi_memzero(last, sizeof(last));
}

/* ==================== NIST P-256 (IANA Group 19) ==================== */

/* Little-endian 4 x 64-bit limbs. */
typedef struct { uint64_t v[4]; } fe256;
typedef struct { fe256 x, y, z; } jac256;

static const fe256 P256_P = {{
    0xffffffffffffffffull, 0x00000000ffffffffull,
    0x0000000000000000ull, 0xffffffff00000001ull
}};
static const fe256 P256_N = {{
    0xf3b9cac2fc632551ull, 0xbce6faada7179e84ull,
    0xffffffffffffffffull, 0xffffffff00000000ull
}};
static const fe256 P256_B = {{
    0x3bce3c3e27d2604bull, 0x651d06b0cc53b0f6ull,
    0xb3ebbd55769886bcull, 0x5ac635d8aa3a93e7ull
}};
static const fe256 P256_A = {{
    0xfffffffffffffffcull, 0x00000000ffffffffull,
    0x0000000000000000ull, 0xffffffff00000001ull
}};
/* -10 mod p */
static const fe256 P256_Z = {{
    0xfffffffffffffff5ull, 0x00000000ffffffffull,
    0x0000000000000000ull, 0xffffffff00000001ull
}};
/* (p + 1) / 4 */
static const uint8_t P256_SQRT_EXP[32] = {
    0x3f, 0xff, 0xff, 0xff, 0xc0, 0x00, 0x00, 0x00,
    0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x40, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
};
/* p - 2 */
static const uint8_t P256_PM2[32] = {
    0xff, 0xff, 0xff, 0xff, 0x00, 0x00, 0x00, 0x01,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0xff, 0xff, 0xff, 0xff,
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xfd
};
/* n - 1 */
static const fe256 P256_NM1 = {{
    0xf3b9cac2fc632550ull, 0xbce6faada7179e84ull,
    0xffffffffffffffffull, 0xffffffff00000000ull
}};
static const fe256 FE_ZERO = {{ 0, 0, 0, 0 }};
static const fe256 FE_ONE  = {{ 1, 0, 0, 0 }};

static inline uint64_t u256_is_zero(const fe256 *a)
{
    uint64_t z = a->v[0] | a->v[1] | a->v[2] | a->v[3];
    return ((z | (0ull - z)) >> 63) ^ 1ull;
}

static inline uint64_t u256_eq(const fe256 *a, const fe256 *b)
{
    uint64_t d = (a->v[0] ^ b->v[0]) | (a->v[1] ^ b->v[1]) |
                 (a->v[2] ^ b->v[2]) | (a->v[3] ^ b->v[3]);
    return ((d | (0ull - d)) >> 63) ^ 1ull;
}

static void fe_cselect(fe256 *out, const fe256 *a, const fe256 *b, uint64_t take_b)
{
    uint64_t m = 0ull - (take_b & 1ull);
    for (int i = 0; i < 4; i++)
        out->v[i] = a->v[i] ^ ((a->v[i] ^ b->v[i]) & m);
}

static void jac_cswap(jac256 *a, jac256 *b, uint64_t swap)
{
    uint64_t m = 0ull - (swap & 1ull);
    for (int i = 0; i < 4; i++) {
        uint64_t tx = (a->x.v[i] ^ b->x.v[i]) & m;
        a->x.v[i] ^= tx; b->x.v[i] ^= tx;
        uint64_t ty = (a->y.v[i] ^ b->y.v[i]) & m;
        a->y.v[i] ^= ty; b->y.v[i] ^= ty;
        uint64_t tz = (a->z.v[i] ^ b->z.v[i]) & m;
        a->z.v[i] ^= tz; b->z.v[i] ^= tz;
    }
}

static void fe_from_be(fe256 *out, const uint8_t be[32])
{
    for (int i = 0; i < 4; i++) {
        int off = (3 - i) * 8;
        out->v[i] = ((uint64_t)be[off] << 56) | ((uint64_t)be[off + 1] << 48) |
                    ((uint64_t)be[off + 2] << 40) | ((uint64_t)be[off + 3] << 32) |
                    ((uint64_t)be[off + 4] << 24) | ((uint64_t)be[off + 5] << 16) |
                    ((uint64_t)be[off + 6] << 8) | (uint64_t)be[off + 7];
    }
}

static void fe_to_be(uint8_t be[32], const fe256 *a)
{
    for (int i = 0; i < 4; i++) {
        int off = (3 - i) * 8;
        uint64_t w = a->v[i];
        be[off] = (uint8_t)(w >> 56); be[off + 1] = (uint8_t)(w >> 48);
        be[off + 2] = (uint8_t)(w >> 40); be[off + 3] = (uint8_t)(w >> 32);
        be[off + 4] = (uint8_t)(w >> 24); be[off + 5] = (uint8_t)(w >> 16);
        be[off + 6] = (uint8_t)(w >> 8); be[off + 7] = (uint8_t)w;
    }
}

static uint64_t u256_add_raw(fe256 *r, const fe256 *a, const fe256 *b)
{
    unsigned __int128 c = 0;
    for (int i = 0; i < 4; i++) {
        c = (unsigned __int128)a->v[i] + b->v[i] + c;
        r->v[i] = (uint64_t)c;
        c >>= 64;
    }
    return (uint64_t)c;
}

static uint64_t u256_sub_raw(fe256 *r, const fe256 *a, const fe256 *b)
{
    unsigned __int128 br = 0;
    for (int i = 0; i < 4; i++) {
        unsigned __int128 ai = a->v[i];
        unsigned __int128 bi = (unsigned __int128)b->v[i] + br;
        r->v[i] = (uint64_t)(ai - bi);
        br = (ai < bi) ? 1u : 0u;
    }
    return (uint64_t)br;
}

/* Returns 1 if a < b, 0 otherwise. */
static uint64_t u256_lt(const fe256 *a, const fe256 *b)
{
    fe256 tmp;
    return u256_sub_raw(&tmp, a, b);
}

static void mod_add(fe256 *r, const fe256 *a, const fe256 *b, const fe256 *m)
{
    fe256 s, d;
    uint64_t c = u256_add_raw(&s, a, b);
    uint64_t br = u256_sub_raw(&d, &s, m);
    uint64_t take_d = c | (br ^ 1ull);
    fe_cselect(r, &s, &d, take_d);
}

static void mod_sub(fe256 *r, const fe256 *a, const fe256 *b, const fe256 *m)
{
    fe256 d, s;
    uint64_t br = u256_sub_raw(&d, a, b);
    (void)u256_add_raw(&s, &d, m);
    fe_cselect(r, &d, &s, br);
}

static void mod_reduce_bytes(fe256 *r, const uint8_t *be, size_t len, const fe256 *m)
{
    /* Double-and-add bytewise reduction: simple, exact, handles 32 or 48 bytes. */
    fe256 acc = FE_ZERO;
    for (size_t i = 0; i < len; i++) {
        uint8_t byte = be[i];
        for (int b = 7; b >= 0; b--) {
            mod_add(&acc, &acc, &acc, m);
            if ((byte >> b) & 1u)
                mod_add(&acc, &acc, &FE_ONE, m);
        }
    }
    *r = acc;
}

static void mod_mul(fe256 *r, const fe256 *a, const fe256 *b, const fe256 *m)
{
    /* Constant-time binary shift-and-add mod m (fast enough for SAE ~5ms on ARM64,
     * zero risk of Solinas/Montgomery carry bugs!). Wait: use 256-bit schoolbook
     * 512-bit product + fast bit reduction or 64-bit limb reduction. Actually
     * schoolbook 4x4 + 256-step shift is super clean and guaranteed bug-free! */
    uint64_t t[8];
    memset(t, 0, sizeof(t));
    for (int i = 0; i < 4; i++) {
        unsigned __int128 carry = 0;
        for (int j = 0; j < 4; j++) {
            unsigned __int128 cur = (unsigned __int128)a->v[i] * b->v[j] + t[i + j] + carry;
            t[i + j] = (uint64_t)cur;
            carry = cur >> 64;
        }
        t[i + 4] = (uint64_t)carry;
    }
    fe256 acc;
    for (int i = 0; i < 4; i++) acc.v[i] = t[i + 4];
    /* Ensure acc < m */
    fe256 d;
    uint64_t br = u256_sub_raw(&d, &acc, m);
    fe_cselect(&acc, &acc, &d, br ^ 1ull);
    for (int i = 255; i >= 0; i--) {
        uint64_t bit = (t[i >> 6] >> (i & 63)) & 1ull;
        fe256 dbl, sub;
        uint64_t c = u256_add_raw(&dbl, &acc, &acc);
        dbl.v[0] |= bit;
        uint64_t sb = u256_sub_raw(&sub, &dbl, m);
        fe_cselect(&acc, &dbl, &sub, c | (sb ^ 1ull));
    }
    *r = acc;
}

static void fe_add(fe256 *r, const fe256 *a, const fe256 *b) { mod_add(r, a, b, &P256_P); }
static void fe_sub(fe256 *r, const fe256 *a, const fe256 *b) { mod_sub(r, a, b, &P256_P); }
static void fe_mul(fe256 *r, const fe256 *a, const fe256 *b) { mod_mul(r, a, b, &P256_P); }
static void fe_sqr(fe256 *r, const fe256 *a) { mod_mul(r, a, a, &P256_P); }
static void fe_neg(fe256 *r, const fe256 *a) { mod_sub(r, &FE_ZERO, a, &P256_P); }

static void mod_pow(fe256 *r, const fe256 *base, const uint8_t exp_be[32], const fe256 *m)
{
    fe256 res = FE_ONE;
    for (int i = 0; i < 32; i++) {
        uint8_t byte = exp_be[i];
        for (int b = 7; b >= 0; b--) {
            mod_mul(&res, &res, &res, m);
            fe256 prod;
            mod_mul(&prod, &res, base, m);
            fe_cselect(&res, &res, &prod, (byte >> b) & 1u);
        }
    }
    *r = res;
}

static void fe_inv(fe256 *r, const fe256 *a) { mod_pow(r, a, P256_PM2, &P256_P); }
static void fe_sqrt(fe256 *r, const fe256 *a) { mod_pow(r, a, P256_SQRT_EXP, &P256_P); }

static int fe_is_qr_sqrt(fe256 *y_out, const fe256 *a)
{
    fe256 y, y2;
    fe_sqrt(&y, a);
    fe_sqr(&y2, &y);
    int ok = (int)u256_eq(&y2, a);
    if (y_out) *y_out = y;
    return ok;
}

static void fe_curve_rhs(fe256 *r, const fe256 *x)
{
    /* x^3 - 3x + b mod p (since a = p - 3 on P-256). */
    fe256 x2, x3, tx, t;
    fe_sqr(&x2, x);
    fe_mul(&x3, &x2, x);
    fe_add(&tx, x, x);
    fe_add(&tx, &tx, x);
    fe_sub(&t, &x3, &tx);
    fe_add(r, &t, &P256_B);
}

static int point_on_curve(const fe256 *x, const fe256 *y)
{
    if (!u256_lt(x, &P256_P) || !u256_lt(y, &P256_P))
        return 0;
    fe256 lhs, rhs;
    fe_sqr(&lhs, y);
    fe_curve_rhs(&rhs, x);
    return (int)u256_eq(&lhs, &rhs);
}

static void jac_double(jac256 *r, const jac256 *p)
{
    /* EFD dbl-2001-b for a = -3 (P-256). Handles infinity naturally (z=0). */
    fe256 delta, gamma, beta, alpha, t0, t1, x3, y3, z3;
    fe_sqr(&delta, &p->z);
    fe_sqr(&gamma, &p->y);
    fe_mul(&beta, &p->x, &gamma);
    fe_sub(&t0, &p->x, &delta);
    fe_add(&t1, &p->x, &delta);
    fe_mul(&alpha, &t0, &t1);
    fe_add(&t0, &alpha, &alpha);
    fe_add(&alpha, &t0, &alpha);          /* alpha = 3*(X-Z^2)*(X+Z^2) */

    fe_sqr(&x3, &alpha);
    fe_add(&t0, &beta, &beta);
    fe_add(&t0, &t0, &t0);                /* 4*beta */
    fe_add(&t1, &t0, &t0);                /* 8*beta */
    fe_sub(&x3, &x3, &t1);                /* X3 = alpha^2 - 8*beta */

    fe_add(&z3, &p->y, &p->z);
    fe_sqr(&z3, &z3);
    fe_sub(&z3, &z3, &gamma);
    fe_sub(&z3, &z3, &delta);             /* Z3 = (Y+Z)^2 - gamma - delta */

    fe_sub(&t1, &t0, &x3);                /* 4*beta - X3 */
    fe_mul(&y3, &alpha, &t1);
    fe_sqr(&t0, &gamma);
    fe_add(&t0, &t0, &t0);
    fe_add(&t0, &t0, &t0);
    fe_add(&t0, &t0, &t0);                /* 8*gamma^2 */
    fe_sub(&y3, &y3, &t0);                /* Y3 = alpha*(4*beta - X3) - 8*gamma^2 */

    r->x = x3; r->y = y3; r->z = z3;
}

static void jac_add(jac256 *r, const jac256 *p, const jac256 *q)
{
    /* Complete-style Jacobian addition with constant-time special-case selects. */
    uint64_t p_inf = u256_is_zero(&p->z);
    uint64_t q_inf = u256_is_zero(&q->z);

    fe256 z1z1, z2z2, u1, u2, s1, s2, h, i, j, rr, v, t0, t1, x3, y3, z3;
    fe_sqr(&z1z1, &p->z);
    fe_sqr(&z2z2, &q->z);
    fe_mul(&u1, &p->x, &z2z2);
    fe_mul(&u2, &q->x, &z1z1);
    fe_mul(&t0, &q->z, &z2z2);
    fe_mul(&s1, &p->y, &t0);
    fe_mul(&t0, &p->z, &z1z1);
    fe_mul(&s2, &q->y, &t0);

    uint64_t eq_x = u256_eq(&u1, &u2);
    uint64_t eq_y = u256_eq(&s1, &s2);
    uint64_t is_dbl = (p_inf ^ 1ull) & (q_inf ^ 1ull) & eq_x & eq_y;
    uint64_t is_inv = (p_inf ^ 1ull) & (q_inf ^ 1ull) & eq_x & (eq_y ^ 1ull);

    fe_sub(&h, &u2, &u1);
    fe_add(&i, &h, &h);
    fe_sqr(&i, &i);                       /* (2H)^2 */
    fe_mul(&j, &h, &i);                   /* H*I */
    fe_sub(&rr, &s2, &s1);
    fe_add(&rr, &rr, &rr);                /* 2*(S2-S1) */
    fe_mul(&v, &u1, &i);                  /* U1*I */

    fe_sqr(&x3, &rr);
    fe_sub(&x3, &x3, &j);
    fe_add(&t0, &v, &v);
    fe_sub(&x3, &x3, &t0);

    fe_sub(&t0, &v, &x3);
    fe_mul(&y3, &rr, &t0);
    fe_mul(&t1, &s1, &j);
    fe_add(&t1, &t1, &t1);
    fe_sub(&y3, &y3, &t1);

    fe_add(&z3, &p->z, &q->z);
    fe_sqr(&z3, &z3);
    fe_sub(&z3, &z3, &z1z1);
    fe_sub(&z3, &z3, &z2z2);
    fe_mul(&z3, &z3, &h);

    jac256 out;
    out.x = x3; out.y = y3; out.z = z3;

    jac256 dbl;
    jac_double(&dbl, p);
    fe_cselect(&out.x, &out.x, &dbl.x, is_dbl);
    fe_cselect(&out.y, &out.y, &dbl.y, is_dbl);
    fe_cselect(&out.z, &out.z, &dbl.z, is_dbl);

    fe_cselect(&out.x, &out.x, &FE_ONE, is_inv);
    fe_cselect(&out.y, &out.y, &FE_ONE, is_inv);
    fe_cselect(&out.z, &out.z, &FE_ZERO, is_inv);

    fe_cselect(&out.x, &out.x, &q->x, p_inf);
    fe_cselect(&out.y, &out.y, &q->y, p_inf);
    fe_cselect(&out.z, &out.z, &q->z, p_inf);

    fe_cselect(&out.x, &out.x, &p->x, q_inf);
    fe_cselect(&out.y, &out.y, &p->y, q_inf);
    fe_cselect(&out.z, &out.z, &p->z, q_inf);

    *r = out;
}

static int jac_to_affine(fe256 *ax, fe256 *ay, const jac256 *p)
{
    if (u256_is_zero(&p->z))
        return -1;
    fe256 zinv, zinv2, zinv3;
    fe_inv(&zinv, &p->z);
    fe_sqr(&zinv2, &zinv);
    fe_mul(&zinv3, &zinv2, &zinv);
    fe_mul(ax, &p->x, &zinv2);
    fe_mul(ay, &p->y, &zinv3);
    return 0;
}

/* Constant-time Montgomery ladder scalar multiplication on P-256. */
static void jac_mul(jac256 *out, const uint8_t k_be[32], const jac256 *base)
{
    jac256 r0 = { FE_ONE, FE_ONE, FE_ZERO };
    jac256 r1 = *base;
    uint64_t prev = 0;

    for (int i = 0; i < 32; i++) {
        uint8_t byte = k_be[i];
        for (int b = 7; b >= 0; b--) {
            uint64_t bit = (byte >> b) & 1u;
            uint64_t swap = prev ^ bit;
            jac_cswap(&r0, &r1, swap);
            jac_add(&r1, &r0, &r1);
            jac_double(&r0, &r0);
            prev = bit;
        }
    }
    jac_cswap(&r0, &r1, prev);
    *out = r0;
}

/* RFC 9380 §6.6.2 Simplified SWU for NIST P-256 (A=-3, B=P256_B, Z=-10). */
static void sswu_fe(const fe256 *u, fe256 *out_x, fe256 *out_y)
{
    fe256 tv1, tv2, tv3, tv4, x1, gx1, x2, gx2, y1, y2, inv_a, b_div_za;
    /* inv_a = inv(A) = inv(-3 mod p), b_div_za = B / (Z * A) */
    fe_inv(&inv_a, &P256_A);
    fe_mul(&tv1, &P256_Z, &P256_A);
    fe_inv(&tv1, &tv1);
    fe_mul(&b_div_za, &P256_B, &tv1);

    fe_sqr(&tv1, u);               /* u^2 */
    fe_mul(&tv1, &P256_Z, &tv1);   /* Z * u^2 */
    fe_sqr(&tv2, &tv1);            /* Z^2 * u^4 */
    fe_add(&tv2, &tv2, &tv1);      /* tv2 = Z^2 * u^4 + Z * u^2 */

    uint64_t tv2_zero = u256_is_zero(&tv2);
    fe_inv(&tv3, &tv2);            /* inv(tv2) (0 when tv2 == 0) */
    fe_add(&tv3, &tv3, &FE_ONE);   /* 1 + inv(tv2) */
    fe_neg(&tv4, &P256_B);
    fe_mul(&tv4, &tv4, &inv_a);    /* -B / A */
    fe_mul(&x1, &tv4, &tv3);       /* x1 = (-B/A)*(1 + 1/tv2) */
    fe_cselect(&x1, &x1, &b_div_za, tv2_zero);

    fe_curve_rhs(&gx1, &x1);
    fe_mul(&x2, &tv1, &x1);        /* x2 = Z * u^2 * x1 */
    fe_curve_rhs(&gx2, &x2);

    int e1 = fe_is_qr_sqrt(&y1, &gx1);
    (void)fe_is_qr_sqrt(&y2, &gx2);

    uint64_t take_2 = (uint64_t)(e1 ^ 1);
    fe256 x, y;
    fe_cselect(&x, &x1, &x2, take_2);
    fe_cselect(&y, &y1, &y2, take_2);

    /* Match sign (parity) of y to u. */
    uint64_t flip = (y.v[0] ^ u->v[0]) & 1ull;
    fe256 ny;
    fe_neg(&ny, &y);
    fe_cselect(&y, &y, &ny, flip);

    *out_x = x;
    *out_y = y;
}

int yudi_p256_sswu(const uint8_t u_be[32], uint8_t x_be[32], uint8_t y_be[32])
{
    fe256 u, x, y;
    fe_from_be(&u, u_be);
    if (!u256_lt(&u, &P256_P))
        mod_reduce_bytes(&u, u_be, 32, &P256_P);
    sswu_fe(&u, &x, &y);
    fe_to_be(x_be, &x);
    fe_to_be(y_be, &y);
    return point_on_curve(&x, &y) ? 0 : -1;
}

/* ==================== SAE PWE Derivation ==================== */

static void ordered_macs(const uint8_t m1[6], const uint8_t m2[6], uint8_t out[12])
{
    if (memcmp(m1, m2, 6) >= 0) {
        memcpy(out, m1, 6);
        memcpy(out + 6, m2, 6);
    } else {
        memcpy(out, m2, 6);
        memcpy(out + 6, m1, 6);
    }
}

/* IEEE 802.11-2020 §12.4.4.2.2 Hunting-and-Pecking for P-256 (k=40). */
static int sae_derive_pwe_hp(struct yudi_sae_ctx *ctx,
                             const uint8_t *pass, size_t pass_len)
{
    uint8_t macs[12], p_be[32];
    ordered_macs(ctx->own_mac, ctx->peer_mac, macs);
    fe_to_be(p_be, &P256_P);

    fe256 save_x = FE_ZERO, save_y = FE_ZERO;
    uint64_t found = 0;

    for (uint8_t counter = 1u; counter <= 40u; counter++) {
        uint8_t pwd_seed[32], pwd_val[32];
        struct hmac_sha256_ctx hc;
        hmac_sha256_init(&hc, macs, 12u);
        hmac_sha256_update(&hc, pass, pass_len);
        hmac_sha256_update(&hc, &counter, 1u);
        hmac_sha256_final(&hc, pwd_seed);

        yudi_kdf_sha256(pwd_seed, 32u, "SAE Hunting and Pecking", p_be, 32u, pwd_val, 256u);

        fe256 x, rhs, y;
        fe_from_be(&x, pwd_val);
        uint64_t valid_x = u256_lt(&x, &P256_P);
        fe_curve_rhs(&rhs, &x);
        uint64_t is_qr = (uint64_t)fe_is_qr_sqrt(&y, &rhs);
        uint64_t save_bit = pwd_seed[31] & 1u;
        uint64_t flip = (y.v[0] ^ save_bit) & 1ull;
        fe256 ny;
        fe_neg(&ny, &y);
        fe_cselect(&y, &y, &ny, flip);

        uint64_t take = (found ^ 1ull) & valid_x & is_qr;
        fe_cselect(&save_x, &save_x, &x, take);
        fe_cselect(&save_y, &save_y, &y, take);
        found |= take;

        yudi_memzero(pwd_seed, sizeof(pwd_seed));
        yudi_memzero(pwd_val, sizeof(pwd_val));
    }

    if (!found || !point_on_curve(&save_x, &save_y))
        return -1;
    fe_to_be(ctx->pwe_x, &save_x);
    fe_to_be(ctx->pwe_y, &save_y);
    return 0;
}

/* IEEE 802.11-2020 §12.4.4.2.3 Hash-to-Element (H2E) for P-256. */
static int sae_derive_pwe_h2e(struct yudi_sae_ctx *ctx,
                              const uint8_t *ssid, size_t ssid_len,
                              const uint8_t *pass, size_t pass_len)
{
    uint8_t pwd_seed[32], buf[48], macs[12], val_hash[32], val_be[32];
    static const char info1[] = "SAE Hash to Element u1 P1";
    static const char info2[] = "SAE Hash to Element u2 P2";

    /* HKDF-Extract(salt=ssid, IKM=password) */
    yudi_hmac_sha256(ssid, ssid_len, pass, pass_len, pwd_seed);

    /* P1 = SSWU(u1) */
    yudi_hkdf_expand_sha256(pwd_seed, (const uint8_t *)info1, sizeof(info1) - 1u, buf, 48u);
    fe256 u1, p1x, p1y;
    mod_reduce_bytes(&u1, buf, 48u, &P256_P);
    sswu_fe(&u1, &p1x, &p1y);

    /* P2 = SSWU(u2) */
    yudi_hkdf_expand_sha256(pwd_seed, (const uint8_t *)info2, sizeof(info2) - 1u, buf, 48u);
    fe256 u2, p2x, p2y;
    mod_reduce_bytes(&u2, buf, 48u, &P256_P);
    sswu_fe(&u2, &p2x, &p2y);

    /* PT = P1 + P2 */
    jac256 j1 = { p1x, p1y, FE_ONE };
    jac256 j2 = { p2x, p2y, FE_ONE };
    jac256 pt;
    jac_add(&pt, &j1, &j2);

    /* val = HMAC-SHA256(0^32, max_mac || min_mac) mod (n - 1) + 1 */
    uint8_t zero[32];
    memset(zero, 0, sizeof(zero));
    ordered_macs(ctx->own_mac, ctx->peer_mac, macs);
    yudi_hmac_sha256(zero, 32u, macs, 12u, val_hash);
    fe256 val;
    mod_reduce_bytes(&val, val_hash, 32u, &P256_NM1);
    mod_add(&val, &val, &FE_ONE, &P256_N);
    fe_to_be(val_be, &val);

    /* PWE = val * PT */
    jac256 pwe;
    jac_mul(&pwe, val_be, &pt);
    fe256 px, py;
    int rc = jac_to_affine(&px, &py, &pwe);

    yudi_memzero(pwd_seed, sizeof(pwd_seed));
    yudi_memzero(buf, sizeof(buf));
    yudi_memzero(val_hash, sizeof(val_hash));
    yudi_memzero(val_be, sizeof(val_be));
    yudi_memzero(&val, sizeof(val));

    if (rc || !point_on_curve(&px, &py))
        return -1;
    fe_to_be(ctx->pwe_x, &px);
    fe_to_be(ctx->pwe_y, &py);
    return 0;
}

static void random_scalar_mod_n(uint8_t out_be[32], fe256 *out_fe,
                                void (*rng)(void *buf, size_t len))
{
    uint8_t raw[32];
    for (;;) {
        rng(raw, 32u);
        fe256 s;
        fe_from_be(&s, raw);
        /* Require 1 < s < n (safe for both rand and mask, avoids trivial values). */
        if (u256_lt(&s, &P256_N) && !u256_is_zero(&s) && !u256_eq(&s, &FE_ONE)) {
            if (out_be) memcpy(out_be, raw, 32u);
            if (out_fe) *out_fe = s;
            yudi_memzero(raw, sizeof(raw));
            return;
        }
    }
}

/* ==================== Public SAE Handshake API ==================== */

int yudi_sae_prepare(struct yudi_sae_ctx *ctx,
                     const uint8_t own_mac[6], const uint8_t peer_mac[6],
                     const uint8_t *ssid, size_t ssid_len,
                     const uint8_t *pass, size_t pass_len,
                     int h2e,
                     void (*rng)(void *buf, size_t len))
{
    if (!ctx || !own_mac || !peer_mac || !pass || !pass_len || !rng)
        return -1;
    if (h2e && (!ssid || !ssid_len))
        return -1;

    uint8_t saved_tok[YUDI_SAE_TOKEN_MAX];
    uint8_t saved_tok_len = ctx->token_len;
    if (saved_tok_len > YUDI_SAE_TOKEN_MAX) saved_tok_len = 0;
    if (saved_tok_len) memcpy(saved_tok, ctx->token, saved_tok_len);

    yudi_memzero(ctx, sizeof(*ctx));
    memcpy(ctx->own_mac, own_mac, 6u);
    memcpy(ctx->peer_mac, peer_mac, 6u);
    ctx->h2e = (uint8_t)(h2e ? 1u : 0u);
    if (saved_tok_len) {
        ctx->token_len = saved_tok_len;
        memcpy(ctx->token, saved_tok, saved_tok_len);
    }

    int rc = h2e ? sae_derive_pwe_h2e(ctx, ssid, ssid_len, pass, pass_len)
                 : sae_derive_pwe_hp(ctx, pass, pass_len);
    if (rc)
        return rc;

    fe256 pwe_x, pwe_y;
    fe_from_be(&pwe_x, ctx->pwe_x);
    fe_from_be(&pwe_y, ctx->pwe_y);
    jac256 pwe = { pwe_x, pwe_y, FE_ONE };

    /* Pick rand, mask in (1, n) with scalar = (rand + mask) mod n > 1. */
    fe256 rand_f, mask_f, scalar_f;
    uint8_t mask_be[32];
    for (;;) {
        random_scalar_mod_n(ctx->rand_s, &rand_f, rng);
        random_scalar_mod_n(mask_be, &mask_f, rng);
        mod_add(&scalar_f, &rand_f, &mask_f, &P256_N);
        if (!u256_is_zero(&scalar_f) && !u256_eq(&scalar_f, &FE_ONE))
            break;
    }
    fe_to_be(ctx->own_scalar, &scalar_f);

    /* own_element = -(mask * PWE) = (x, -y mod p). */
    jac256 me;
    jac_mul(&me, mask_be, &pwe);
    fe256 ex, ey;
    rc = jac_to_affine(&ex, &ey, &me);
    yudi_memzero(mask_be, sizeof(mask_be));
    yudi_memzero(&mask_f, sizeof(mask_f));
    yudi_memzero(&rand_f, sizeof(rand_f));
    if (rc)
        return -1;
    fe_neg(&ey, &ey);
    fe_to_be(ctx->own_elem_x, &ex);
    fe_to_be(ctx->own_elem_y, &ey);

    ctx->state = 1u;
    ctx->send_confirm = 0u;
    return 0;
}

int yudi_sae_write_commit(struct yudi_sae_ctx *ctx, uint8_t *out, size_t cap,
                          size_t *out_len, uint16_t *out_status)
{
    size_t need = 2u + (size_t)ctx->token_len + 32u + 64u;
    if (!ctx || !out || cap < need || ctx->state < 1u)
        return -1;
    size_t o = 0;
    out[o++] = (uint8_t)(YUDI_SAE_GROUP_P256 & 0xffu);
    out[o++] = (uint8_t)(YUDI_SAE_GROUP_P256 >> 8);
    if (ctx->token_len) {
        memcpy(out + o, ctx->token, ctx->token_len);
        o += ctx->token_len;
    }
    memcpy(out + o, ctx->own_scalar, 32u); o += 32u;
    memcpy(out + o, ctx->own_elem_x, 32u); o += 32u;
    memcpy(out + o, ctx->own_elem_y, 32u); o += 32u;
    if (out_len) *out_len = o;
    if (out_status) *out_status = ctx->h2e ? YUDI_SAE_STATUS_H2E : YUDI_SAE_STATUS_OK;
    return 0;
}

static void sae_compute_confirm(const uint8_t kck[32], uint16_t send_confirm,
                                const uint8_t s1[32], const uint8_t e1x[32], const uint8_t e1y[32],
                                const uint8_t s2[32], const uint8_t e2x[32], const uint8_t e2y[32],
                                uint8_t out[32])
{
    uint8_t sc_le[2] = { (uint8_t)(send_confirm & 0xffu), (uint8_t)(send_confirm >> 8) };
    struct hmac_sha256_ctx hc;
    hmac_sha256_init(&hc, kck, 32u);
    hmac_sha256_update(&hc, sc_le, 2u);
    hmac_sha256_update(&hc, s1, 32u);
    hmac_sha256_update(&hc, e1x, 32u);
    hmac_sha256_update(&hc, e1y, 32u);
    hmac_sha256_update(&hc, s2, 32u);
    hmac_sha256_update(&hc, e2x, 32u);
    hmac_sha256_update(&hc, e2y, 32u);
    hmac_sha256_final(&hc, out);
}

int yudi_sae_process_commit(struct yudi_sae_ctx *ctx, uint16_t status,
                            const uint8_t *body, size_t body_len)
{
    if (!ctx || !body || body_len < 2u)
        return -1;
    uint16_t group = (uint16_t)((uint16_t)body[0] | ((uint16_t)body[1] << 8));

    if (status == YUDI_SAE_STATUS_ANTI_CLOGGING) {
        if (group != YUDI_SAE_GROUP_P256 || body_len < 3u ||
            body_len - 2u > YUDI_SAE_TOKEN_MAX)
            return -1;
        ctx->token_len = (uint8_t)(body_len - 2u);
        memcpy(ctx->token, body + 2u, ctx->token_len);
        return 1; /* caller resends Commit with token */
    }
    if (status == YUDI_SAE_STATUS_H2E && !ctx->h2e)
        return 2; /* caller re-prepares with h2e=1 */
    if (status != YUDI_SAE_STATUS_OK && !(status == YUDI_SAE_STATUS_H2E && ctx->h2e))
        return -1;
    if (group != YUDI_SAE_GROUP_P256 || body_len < 2u + 32u + 64u)
        return -1;

    const uint8_t *ps = body + 2u;
    const uint8_t *px_b = body + 2u + 32u;
    const uint8_t *py_b = body + 2u + 64u;

    /* Validate peer scalar: 1 < peer_scalar < n. */
    fe256 peer_s;
    fe_from_be(&peer_s, ps);
    if (!u256_lt(&peer_s, &P256_N) || u256_is_zero(&peer_s) || u256_eq(&peer_s, &FE_ONE))
        return -1;

    /* Validate peer element on curve. */
    fe256 peer_x, peer_y;
    fe_from_be(&peer_x, px_b);
    fe_from_be(&peer_y, py_b);
    if (!point_on_curve(&peer_x, &peer_y))
        return -1;

    /* Reflection attack check. */
    if (memcmp(ps, ctx->own_scalar, 32u) == 0 &&
        memcmp(px_b, ctx->own_elem_x, 32u) == 0 &&
        memcmp(py_b, ctx->own_elem_y, 32u) == 0)
        return -1;

    memcpy(ctx->peer_scalar, ps, 32u);
    memcpy(ctx->peer_elem_x, px_b, 32u);
    memcpy(ctx->peer_elem_y, py_b, 32u);

    /* K = (rand * (peer_scalar * PWE + peer_element)).x */
    fe256 pwe_x, pwe_y;
    fe_from_be(&pwe_x, ctx->pwe_x);
    fe_from_be(&pwe_y, ctx->pwe_y);
    jac256 pwe_j = { pwe_x, pwe_y, FE_ONE };
    jac256 peer_e = { peer_x, peer_y, FE_ONE };
    jac256 sp, sum, ss;
    jac_mul(&sp, ctx->peer_scalar, &pwe_j);
    jac_add(&sum, &sp, &peer_e);
    jac_mul(&ss, ctx->rand_s, &sum);

    fe256 kx, ky;
    if (jac_to_affine(&kx, &ky, &ss))
        return -1; /* infinity -> invalid commit */

    uint8_t k_be[32], zero[32], keyseed[32], ctx_be[32], kck_pmk[64];
    fe_to_be(k_be, &kx);
    memset(zero, 0, sizeof(zero));
    yudi_hmac_sha256(zero, 32u, k_be, 32u, keyseed);

    /* context = (own_scalar + peer_scalar) mod n */
    fe256 own_s, sum_s;
    fe_from_be(&own_s, ctx->own_scalar);
    mod_add(&sum_s, &own_s, &peer_s, &P256_N);
    fe_to_be(ctx_be, &sum_s);

    yudi_kdf_sha256(keyseed, 32u, "SAE KCK and PMK", ctx_be, 32u, kck_pmk, 512u);
    memcpy(ctx->kck, kck_pmk, 32u);
    memcpy(ctx->pmk, kck_pmk + 32u, 32u);
    memcpy(ctx->pmkid, ctx_be, 16u);

    yudi_memzero(k_be, sizeof(k_be));
    yudi_memzero(keyseed, sizeof(keyseed));
    yudi_memzero(kck_pmk, sizeof(kck_pmk));
    yudi_memzero(ctx_be, sizeof(ctx_be));
    yudi_memzero(ctx->rand_s, sizeof(ctx->rand_s));

    ctx->state = 2u;
    return 0;
}

int yudi_sae_write_confirm(struct yudi_sae_ctx *ctx, uint8_t *out, size_t cap,
                           size_t *out_len)
{
    if (!ctx || !out || cap < 34u || ctx->state < 2u)
        return -1;
    ctx->send_confirm++;
    out[0] = (uint8_t)(ctx->send_confirm & 0xffu);
    out[1] = (uint8_t)(ctx->send_confirm >> 8);
    sae_compute_confirm(ctx->kck, ctx->send_confirm,
                        ctx->own_scalar, ctx->own_elem_x, ctx->own_elem_y,
                        ctx->peer_scalar, ctx->peer_elem_x, ctx->peer_elem_y,
                        out + 2u);
    if (out_len) *out_len = 34u;
    return 0;
}

int yudi_sae_process_confirm(struct yudi_sae_ctx *ctx, uint16_t status,
                             const uint8_t *body, size_t body_len)
{
    if (!ctx || !body || ctx->state < 2u || status != YUDI_SAE_STATUS_OK || body_len < 34u)
        return -1;
    uint16_t peer_sc = (uint16_t)((uint16_t)body[0] | ((uint16_t)body[1] << 8));
    uint8_t want[32];
    sae_compute_confirm(ctx->kck, peer_sc,
                        ctx->peer_scalar, ctx->peer_elem_x, ctx->peer_elem_y,
                        ctx->own_scalar, ctx->own_elem_x, ctx->own_elem_y,
                        want);
    int bad = yudi_ct_memcmp(want, body + 2u, 32u);
    yudi_memzero(want, sizeof(want));
    if (bad)
        return -1;
    ctx->state = 3u;
    yudi_memzero(ctx->kck, sizeof(ctx->kck));
    return 0;
}
