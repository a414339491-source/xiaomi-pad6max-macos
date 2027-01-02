/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Self-contained WPA3-SAE (IEEE 802.11-2020 §12.4, Group 19 NIST P-256)
 * with H&P + H2E, SHA-256, HMAC-SHA256, KDF-SHA256, HKDF-SHA256 and
 * AES-CMAC-128 for YudiAth11k / nw_sta.c. Zero static .bss/.data state. */
#ifndef YUDI_WPA3_SAE_H
#define YUDI_WPA3_SAE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define YUDI_SAE_GROUP_P256 19u
#define YUDI_SAE_STATUS_OK 0u
#define YUDI_SAE_STATUS_ANTI_CLOGGING 76u
#define YUDI_SAE_STATUS_H2E 126u

#define YUDI_SAE_TOKEN_MAX 64u
#define YUDI_SAE_COMMIT_MAX (2u + YUDI_SAE_TOKEN_MAX + 32u + 64u)
#define YUDI_SAE_CONFIRM_MAX (2u + 32u)

struct yudi_sae_ctx {
    uint8_t own_mac[6];
    uint8_t peer_mac[6];
    uint8_t h2e;
    uint8_t state; /* 0=init, 1=committed, 2=confirmed, 3=accepted */
    uint16_t send_confirm;
    uint8_t token_len;
    uint8_t token[YUDI_SAE_TOKEN_MAX];

    uint8_t pwe_x[32], pwe_y[32];
    uint8_t rand_s[32];
    uint8_t own_scalar[32], own_elem_x[32], own_elem_y[32];
    uint8_t peer_scalar[32], peer_elem_x[32], peer_elem_y[32];
    uint8_t kck[32];
    uint8_t pmk[32];
    uint8_t pmkid[16];
};

/* Core crypto primitives (reused by nw_sta.c for key descriptor version 3). */
void yudi_sha256(const uint8_t *data, size_t len, uint8_t out[32]);
void yudi_hmac_sha256(const uint8_t *key, size_t klen,
                      const uint8_t *data, size_t len, uint8_t out[32]);
void yudi_kdf_sha256(const uint8_t *key, size_t klen,
                     const char *label,
                     const uint8_t *ctx, size_t ctx_len,
                     uint8_t *out, size_t out_bits);
void yudi_hkdf_expand_sha256(const uint8_t prk[32],
                             const uint8_t *info, size_t info_len,
                             uint8_t *out, size_t out_len);
void yudi_aes_cmac_128(const uint8_t key[16],
                       const uint8_t *data, size_t len,
                       uint8_t out[16]);

/* Constant-time byte compare: returns 0 if equal, nonzero otherwise. */
int yudi_ct_memcmp(const void *a, const void *b, size_t len);
void yudi_memzero(void *ptr, size_t len);

/* SAE Group 19 (NIST P-256) handshake API. */
int yudi_sae_prepare(struct yudi_sae_ctx *ctx,
                     const uint8_t own_mac[6], const uint8_t peer_mac[6],
                     const uint8_t *ssid, size_t ssid_len,
                     const uint8_t *pass, size_t pass_len,
                     int h2e,
                     void (*rng)(void *buf, size_t len));

/* Write Auth frame body after the 6-byte {alg, seq, status} header. */
int yudi_sae_write_commit(struct yudi_sae_ctx *ctx, uint8_t *out, size_t cap,
                          size_t *out_len, uint16_t *out_status);
int yudi_sae_write_confirm(struct yudi_sae_ctx *ctx, uint8_t *out, size_t cap,
                           size_t *out_len);

/* Process peer Commit (alg=3, seq=1). Returns:
 *   0  -> OK, ready to call yudi_sae_write_confirm()
 *   1  -> Anti-clogging token saved, caller should resend Commit
 *   2  -> AP requested H2E (status=126), caller should re-prepare with h2e=1
 *  <0  -> Rejected / invalid frame */
int yudi_sae_process_commit(struct yudi_sae_ctx *ctx, uint16_t status,
                            const uint8_t *body, size_t body_len);

/* Process peer Confirm (alg=3, seq=2). Returns 0 on accept, <0 on reject. */
int yudi_sae_process_confirm(struct yudi_sae_ctx *ctx, uint16_t status,
                             const uint8_t *body, size_t body_len);

/* Test/diagnostic hook: expose P-256 SSWU mapping for RFC 9380 verification. */
int yudi_p256_sswu(const uint8_t u_be[32], uint8_t x_be[32], uint8_t y_be[32]);

#ifdef __cplusplus
}
#endif

#endif /* YUDI_WPA3_SAE_H */
