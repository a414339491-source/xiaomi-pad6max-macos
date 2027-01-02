/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host tests for package/YudiFingerprint.h: stock yudi Goodix constants,
 * TZ SPI reservation, bring-up/rollback, IRQ debounce, fail-closed match,
 * T2 QSEECOM 128B/64B codec + <4 GiB enforcement, T3 payload struct offsets,
 * and T4 negative/malformed control & ACM TTL validation. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../package/YudiFingerprint.h"

struct MockHw {
    uint32_t rail_on;
    uint32_t rail_mv;
    uint32_t rst_high;
    uint32_t irq_level;
    uint32_t total_delay_ms;
    int fail_rail;
    int fail_reset_high;
};

static int mock_rail(void *ctx, uint32_t mv, uint32_t enable) {
    struct MockHw *m = (struct MockHw *)ctx;
    if (enable && m->fail_rail) return -5;
    m->rail_on = enable ? 1u : 0u;
    m->rail_mv = enable ? mv : 0u;
    return 0;
}
static int mock_reset(void *ctx, uint32_t high) {
    struct MockHw *m = (struct MockHw *)ctx;
    if (high && m->fail_reset_high) return -6;
    m->rst_high = high ? 1u : 0u;
    return 0;
}
static int mock_irq(void *ctx, uint32_t *level) {
    struct MockHw *m = (struct MockHw *)ctx;
    *level = m->irq_level;
    return 0;
}
static void mock_delay(void *ctx, uint32_t ms) {
    ((struct MockHw *)ctx)->total_delay_ms += ms;
}

static void test_t2_qseecom_wire_and_below_4g(void) {
    uint8_t req[YUDI_GF_QSEE_REQ_BYTES];
    /* Valid 32-bit 4K-aligned physical address */
    assert(yudi_gf_pack_qsee_req(req, 0x90001000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 0x12345678u, YUDI_GF_TARGET_MAIN,
                                 0x1122334455667788ULL, YUDI_GF_CMD_DETECT_SENSOR,
                                 YUDI_GF_LEN_DETECT_SENSOR) == 1);
    assert(yudi_fp_get_le32(req + 0) == 0x90001000u);
    assert(yudi_fp_get_le32(req + 4) == 0u);
    assert(yudi_fp_get_le32(req + 8) == 0x12345678u);
    assert(yudi_fp_get_le32(req + 12) == YUDI_GF_TARGET_MAIN);
    assert(yudi_fp_get_le64(req + 16) == 0x1122334455667788ULL);
    assert(yudi_fp_get_le32(req + 24) == 0u);
    assert(yudi_fp_get_le32(req + 28) == 0u);
    assert(yudi_fp_get_le32(req + 32) == YUDI_GF_CMD_DETECT_SENSOR);
    assert(yudi_fp_get_le32(req + 36) == YUDI_GF_LEN_DETECT_SENSOR);
    for (unsigned i = 40; i < YUDI_GF_QSEE_REQ_BYTES; ++i) assert(req[i] == 0u);

    /* SHM registered length formula: ((payload_len + 111) & ~63u) */
    assert(yudi_gf_shm_reg_len(544u) == ((544u + 111u) & ~63u));
    assert(yudi_gf_shm_reg_len(YUDI_GF_LEN_IRQ) == ((0x50000u + 111u) & ~63u));
    assert(yudi_gf_shm_reg_len(YUDI_GF_LEN_IRQ) <= YUDI_GF_QSEE_CMD_DMA_BYTES);

    /* Fail closed on >= 4 GiB physical address OR [pa, pa + dma_cap) crossing 4 GiB (P1-3) */
    assert(yudi_gf_pack_qsee_req(req, 0x100000000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_INIT,
                                 YUDI_GF_LEN_INIT) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0x180001000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_INIT,
                                 YUDI_GF_LEN_INIT) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0xfffff000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_IRQ,
                                 YUDI_GF_LEN_IRQ) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0xfffa1000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_IRQ,
                                 YUDI_GF_LEN_IRQ) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0xfffa0000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_IRQ,
                                 YUDI_GF_LEN_IRQ) == 1);
    /* Fail closed on 0 or unaligned physical address */
    assert(yudi_gf_pack_qsee_req(req, 0ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_INIT,
                                 YUDI_GF_LEN_INIT) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0x90001004ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_INIT,
                                 YUDI_GF_LEN_INIT) == 0);
    /* Fail closed on payload_len < 96 for target 1 / 3 */
    assert(yudi_gf_pack_qsee_req(req, 0x90001000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_INIT, 95u) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0x90001000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_TEST, 100u, YUDI_GF_CMD_TEST_SET_CONFIG, 95u) == 0);
    /* Fail closed when ((payload_len + 111) & ~63u) > dma_cap */
    assert(yudi_gf_pack_qsee_req(req, 0x90001000ULL, 0x50000u,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_IRQ,
                                 YUDI_GF_LEN_IRQ) == 0);
    assert(yudi_gf_pack_qsee_req(req, 0x90001000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES,
                                 1u, YUDI_GF_TARGET_MAIN, 100u, YUDI_GF_CMD_IRQ,
                                 YUDI_GF_LEN_IRQ) == 1);

    /* Unpack response: transport_status != 0 MUST fail closed even if ta_result == 0 */
    uint8_t rsp[YUDI_GF_QSEE_RSP_BYTES];
    memset(rsp, 0, sizeof(rsp));
    int32_t ta_res = -99, tstat = -99;
    assert(yudi_gf_unpack_qsee_rsp(rsp, &ta_res, &tstat) == 0);
    assert(ta_res == 0 && tstat == 0);

    yudi_fp_put_le32(rsp + 0, 0u);
    yudi_fp_put_le32(rsp + 4, (uint32_t)-1);
    assert(yudi_gf_unpack_qsee_rsp(rsp, &ta_res, &tstat) == -1);
    assert(ta_res == 0 && tstat == -1);

    yudi_fp_put_le32(rsp + 0, 1005u);
    yudi_fp_put_le32(rsp + 4, 0u);
    assert(yudi_gf_unpack_qsee_rsp(rsp, &ta_res, &tstat) == 0);
    assert(ta_res == 1005 && tstat == 0);
}

static void test_t3_gfyudi_payload_offsets(void) {
    /* DETECT_SENSOR: 544 B, g_config at +96, auth_token_verify_flag at +184,
     * enrolling_min_templates at +164, single_pass_irq at +304, flag at +536 */
    assert(YUDI_GF_LEN_DETECT_SENSOR == 544u);
    assert(YUDI_GF_CFG_OFFSET == 96u);
    assert(YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL == 164u);
    assert(YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_AUTH_TOKEN_FLAG == 184u);
    assert(YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_SINGLE_PASS_IRQ == 304u);
    assert(YUDI_GF_DETECT_FLAG_OFF == 536u);

    uint8_t det[YUDI_GF_LEN_DETECT_SENSOR];
    assert(yudi_gf_pack_detect_sensor(det, sizeof(det), 1u) == 544u);
    assert(det[536] == 1u);

    /* ENROLL: gid at +96, system_type at +104, hat at +105..173 */
    uint8_t hat[YUDI_GF_HAT_BYTES];
    for (unsigned i = 0; i < YUDI_GF_HAT_BYTES; ++i) hat[i] = (uint8_t)(i + 1u);
    uint8_t enr[YUDI_GF_LEN_ENROLL];
    assert(yudi_gf_pack_enroll(enr, sizeof(enr), 1u, 0u, hat) == 256u);
    assert(yudi_fp_get_le32(enr + 96) == 1u);
    assert(enr[104] == 0u);
    assert(memcmp(enr + 105, hat, YUDI_GF_HAT_BYTES) == 0);

    /* ENUMERATE: count at +96, gids at +100, fids at +140 */
    uint8_t enb[YUDI_GF_LEN_ENUMERATE];
    memset(enb, 0, sizeof(enb));
    yudi_fp_put_le32(enb + 96, 2u);
    yudi_fp_put_le32(enb + 100, 1u);
    yudi_fp_put_le32(enb + 104, 1u);
    yudi_fp_put_le32(enb + 140, 101u);
    yudi_fp_put_le32(enb + 144, 202u);
    uint32_t gids[YUDI_GF_MAX_ENUM_FINGERS], fids[YUDI_GF_MAX_ENUM_FINGERS], cnt = 0;
    assert(yudi_gf_parse_enumerate(enb, sizeof(enb), gids, fids, &cnt) == 0);
    assert(cnt == 2u && gids[0] == 1u && fids[0] == 101u && fids[1] == 202u);

    /* SAVE & REMOVE offsets */
    uint8_t save[YUDI_GF_LEN_SAVE];
    assert(yudi_gf_pack_save(save, sizeof(save), 1u, 77u) == 128u);
    assert(yudi_fp_get_le32(save + 96) == 1u && yudi_fp_get_le32(save + 100) == 77u);
    uint8_t rem[YUDI_GF_LEN_REMOVE];
    assert(yudi_gf_pack_remove(rem, sizeof(rem), 1u, 77u) == 256u);
    assert(yudi_fp_get_le32(rem + 96) == 1u && yudi_fp_get_le32(rem + 100) == 77u);

    /* IRQ (0x50000 B) exact offsets */
    uint8_t *irq = (uint8_t *)calloc(1u, YUDI_GF_LEN_IRQ);
    assert(irq != NULL);
    assert(yudi_gf_pack_irq_init(irq, YUDI_GF_LEN_IRQ, YUDI_GF_IRQ_STEP_GET_TYPE) == 0x50000u);
    assert(yudi_fp_get_le32(irq + 0x4ff9cu) == 1u);
    yudi_fp_put_le32(irq + 96, YUDI_GF_IRQ_IMAGE);
    yudi_fp_put_le32(irq + 100, YUDI_GF_OP_AUTH_IMAGE);
    yudi_fp_put_le32(irq + 104, 2u);
    irq[108] = 0u;
    irq[109] = 1u;
    yudi_fp_put_le32(irq + 0x4fcc0u, 1u);
    yudi_fp_put_le32(irq + 0x4fcc4u, 42u);
    yudi_fp_put_le16(irq + 0x4fcc8u, 3u);
    yudi_fp_put_le32(irq + 0x4fcccU, 9u);
    irq[0x4fcd0u] = 1u;
    yudi_fp_put_le32(irq + 0x4ff98u, 8000000u);
    yudi_fp_put_le32(irq + 0x4ff9cu, YUDI_GF_IRQ_STEP_PROCESS);
    YudiGfIrqView v;
    assert(yudi_gf_parse_irq(irq, YUDI_GF_LEN_IRQ, &v) == 0);
    assert(v.irq_type == YUDI_GF_IRQ_IMAGE && v.operation == YUDI_GF_OP_AUTH_IMAGE && v.mode == 2);
    assert(v.too_fast == 0u && v.mistake_touch == 1u);
    assert(v.group_id == 1u && v.finger_id == 42u && v.samples_remaining == 3u);
    assert(v.duplicate_fid == 9u && v.update_stitch_flag == 1u);
    assert(v.spi_speed == 8000000u && v.irq_step == YUDI_GF_IRQ_STEP_PROCESS);
    free(irq);

    /* GET_DEV_INFO version extraction */
    uint8_t devinfo[256];
    memset(devinfo, 0, sizeof(devinfo));
    memcpy(devinfo + 32, "V00.04.06.26", 12);
    char ver[48];
    yudi_gf_extract_dev_info_ver(devinfo, sizeof(devinfo), ver, sizeof(ver));
    assert(strcmp(ver, "V00.04.06.26") == 0);
}

static void test_t4_negative_ctl_and_acm_ttl(void) {
    /* target_id validation: 0 -> 1, 1..3 ok, >3 rejected (P2-3) */
    uint32_t target = 0;
    assert(yudi_fp_ctl_validate_target(0u, &target) == 0 && target == 1u);
    assert(yudi_fp_ctl_validate_target(1u, &target) == 0 && target == 1u);
    assert(yudi_fp_ctl_validate_target(3u, &target) == 0 && target == 3u);
    assert(yudi_fp_ctl_validate_target(4u, &target) != 0);
    assert(yudi_fp_ctl_validate_target(5u, &target) != 0);
    assert(yudi_fp_ctl_validate_target(0xffffffffu, &target) != 0);

    /* P0-1: RPMB block count uint32 overflow rejection */
    assert(yudi_fp_rpmb_validate_blocks(0u, 20000u, 512u) == 0);
    assert(yudi_fp_rpmb_validate_blocks(1u, 20000u, 512u) == 1);
    assert(yudi_fp_rpmb_validate_blocks(39u, 20000u, 512u) == 1);
    assert(yudi_fp_rpmb_validate_blocks(40u, 20000u, 512u) == 0);
    assert(yudi_fp_rpmb_validate_blocks(0x00800001u, 20000u, 512u) == 0);
    assert(yudi_fp_rpmb_validate_blocks(0xffffffffu, 20000u, 512u) == 0);
    assert(yudi_fp_rpmb_validate_blocks(1u, 20000u, 0u) == 0);

    /* P1-1: strict FTS filename validation */
    assert(yudi_fp_fts_valid_name("finger_1_42.so") == 1);
    assert(yudi_fp_fts_valid_name("auth_token_1.so") == 1);
    assert(yudi_fp_fts_valid_name("finger-1_2.bak") == 1);
    assert(yudi_fp_fts_valid_name(NULL) == 0);
    assert(yudi_fp_fts_valid_name("") == 0);
    assert(yudi_fp_fts_valid_name(".") == 0);
    assert(yudi_fp_fts_valid_name("..") == 0);
    assert(yudi_fp_fts_valid_name(".hidden") == 0);
    assert(yudi_fp_fts_valid_name("/etc/evil") == 0);
    assert(yudi_fp_fts_valid_name("sub/file") == 0);
    assert(yudi_fp_fts_valid_name("sub\\file") == 0);
    assert(yudi_fp_fts_valid_name("a..b") == 0);
    assert(yudi_fp_fts_valid_name("../x") == 0);
    assert(yudi_fp_fts_valid_name("bad\x01name") == 0);
    assert(yudi_fp_fts_valid_name("bad name") == 0);

    /* ACM match token TTL and constant-time equality */
    const uint8_t h1[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
    const uint8_t h2[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,17};
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 1000u, h1, 16u, h1, 16u) == 1);
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 16000u, h1, 16u, h1, 16u) == 1); /* exact 15s boundary */
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 16001u, h1, 16u, h1, 16u) == 0); /* expired */
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 999u, h1, 16u, h1, 16u) == 0);   /* clock rollback */
    assert(yudi_fp_acm_token_valid(0u, 1u, 1000u, 1000u, h1, 16u, h1, 16u) == 0);  /* TA not ready */
    assert(yudi_fp_acm_token_valid(1u, 0u, 1000u, 1000u, h1, 16u, h1, 16u) == 0);  /* already consumed */
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 1000u, h1, 16u, h2, 16u) == 0);  /* mismatch */
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 1000u, h1, 0u, h1, 0u) == 0);    /* empty handle */
    assert(yudi_fp_acm_token_valid(1u, 1u, 1000u, 1000u, h1, 257u, h1, 257u) == 0);
}

static void test_t5_cbor_creds_and_iio_callback(void) {
    /* CBOR credentials encoding: [0xa2, 0x01, 0x00, 0x06, 0x1b, be64(time_ms)] */
    assert(yudi_fp_pack_cbor_creds(NULL, 1ULL) == 0u);
    uint8_t cred[YUDI_FP_CRED_CBOR_BYTES];
    const uint64_t ts = 0x0102030405060708ULL;
    assert(yudi_fp_pack_cbor_creds(cred, ts) == YUDI_FP_CRED_CBOR_BYTES);
    const uint8_t expect[13] = {
        0xa2u, 0x01u, 0x00u, 0x06u, 0x1bu,
        0x01u, 0x02u, 0x03u, 0x04u, 0x05u, 0x06u, 0x07u, 0x08u
    };
    assert(memcmp(cred, expect, sizeof(expect)) == 0);

    /* IIO GET_LENGTH (op=0) */
    uint8_t out[32];
    uint32_t written = 99u;
    memset(out, 0, sizeof(out));
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_GET_LENGTH, 0u, 1u,
                                      NULL, 0u, out, 8u, &written, cred, sizeof(cred)) == 0u);
    assert(written == 8u && yudi_fp_get_le64(out) == 13ULL);
    /* GET_LENGTH negative: nob=0, NULL out, short cap */
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_GET_LENGTH, 0u, 0u,
                                      NULL, 0u, out, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_GET_LENGTH, 0u, 1u,
                                      NULL, 0u, NULL, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_GET_LENGTH, 0u, 1u,
                                      NULL, 0u, out, 7u, &written, cred, sizeof(cred)) == 2u && written == 0u);

    /* IIO READ_AT_OFFSET (op=1): full read from offset 0 */
    uint8_t off_in[8];
    yudi_fp_put_le64(off_in, 0ULL);
    memset(out, 0, sizeof(out));
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, out, sizeof(out), &written, cred, sizeof(cred)) == 0u);
    assert(written == 13u && memcmp(out, cred, 13u) == 0);

    /* Chunked read: offset 5, cap 4 -> copies 4 bytes [5..8] */
    yudi_fp_put_le64(off_in, 5ULL);
    memset(out, 0, sizeof(out));
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, out, 4u, &written, cred, sizeof(cred)) == 0u);
    assert(written == 4u && memcmp(out, cred + 5, 4u) == 0);

    /* Tail read: offset 10, cap 16 -> copies remaining 3 bytes */
    yudi_fp_put_le64(off_in, 10ULL);
    memset(out, 0, sizeof(out));
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, out, 16u, &written, cred, sizeof(cred)) == 0u);
    assert(written == 3u && memcmp(out, cred + 10, 3u) == 0);

    /* Zero-cap read at valid offset -> ok, written=0 */
    yudi_fp_put_le64(off_in, 0ULL);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, NULL, 0u, &written, cred, sizeof(cred)) == 0u && written == 0u);

    /* Negative READ_AT_OFFSET: offset >= cred_len, short in_sz, missing nib/nob, NULL cred/out */
    yudi_fp_put_le64(off_in, 13ULL);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, out, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    yudi_fp_put_le64(off_in, UINT64_MAX);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, out, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    yudi_fp_put_le64(off_in, 0ULL);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 7u, out, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 0u, 1u,
                                      off_in, 8u, out, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 0u,
                                      off_in, 8u, out, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, NULL, 8u, &written, cred, sizeof(cred)) == 2u && written == 0u);
    assert(yudi_fp_iio_handle_cred_cb(YUDI_FP_IIO_OP_READ_AT_OFFSET, 1u, 1u,
                                      off_in, 8u, out, 8u, &written, NULL, sizeof(cred)) == 2u && written == 0u);

    /* Unknown IIO op -> QTEE_MSG_ERROR_UNAVAIL (0xffffffa3u) */
    assert(yudi_fp_iio_handle_cred_cb(99u, 1u, 1u, off_in, 8u, out, 8u, &written, cred, sizeof(cred)) == 0xffffffa3u);
    assert(written == 0u);

    /* yudi_fp_format_status: qerr/qres present, default < 192 B, worst-case 31-char ta_ver < 256 B */
    YudiFpState def_st;
    memset(&def_st, 0, sizeof(def_st));
    def_st.stage = YudiFpStageReady;
    def_st.powered = 1u;
    def_st.qsee_stage = -2;
    def_st.qsee_err = -3;
    def_st.qsee_res = 0x10u;
    char small_buf[192];
    int slen = yudi_fp_format_status(&def_st, small_buf, sizeof(small_buf));
    assert(slen > 0 && slen < 192);
    assert(strstr(small_buf, "qsee=-2 qerr=-3 qres=0x10") != NULL);

    YudiFpState max_st;
    memset(&max_st, 0, sizeof(max_st));
    max_st.stage = -11;
    max_st.powered = 1u;
    max_st.reset_count = 999999u;
    max_st.irq_level = 1u;
    max_st.irq_edges = 999999u;
    max_st.last_error = 999u;
    max_st.qsee_stage = -5;
    max_st.qsee_err = INT32_MIN;
    max_st.qsee_res = UINT32_MAX;
    max_st.ta_ready = 0u;
    max_st.qsee_fw_bytes = 6291456u;
    memset(max_st.ta_ver, 'V', 31u);
    max_st.ta_ver[31] = '\0';
    char big_buf[256];
    int blen = yudi_fp_format_status(&max_st, big_buf, sizeof(big_buf));
    assert(blen > 0 && blen < 256);
    assert(strstr(big_buf, "qres=0xffffffff") != NULL);
}

static void test_t6_low_cmd_dma_dxe_carveout(void) {
    /* Positive: 384 KiB (0x60000) and full 1 MiB (0x100000) at 0xFB300000 */
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA, YUDI_GF_QSEE_CMD_DMA_BYTES) == 1);
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA, YUDI_FP_QSEE_CMD_LOW_MAX_BYTES) == 1);
    assert(yudi_fp_low_cmd_dma_valid(0xFB380000ULL, 0x80000ULL) == 1);

    /* Reject sibling carveouts (CDSP 0xFA000000, below 0xFB300000) and past 0xFB400000 */
    assert(yudi_fp_low_cmd_dma_valid(0xFA000000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES) == 0);
    assert(yudi_fp_low_cmd_dma_valid(0xFB2FC000ULL, YUDI_GF_QSEE_CMD_DMA_BYTES) == 0);
    assert(yudi_fp_low_cmd_dma_valid(0xFB400000ULL, 0x4000ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(0xFB3C0000ULL, 0x60000ULL) == 0); /* crosses 0xFB400000 */
    assert(yudi_fp_low_cmd_dma_valid(0xFFC00000ULL, 0x4000ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(0x100000000ULL, 0x4000ULL) == 0);

    /* Reject bad sizes & non-16K alignment */
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA, 0ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA, YUDI_FP_QSEE_CMD_LOW_MAX_BYTES + 0x4000ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA + 0x1000ULL, 0x60000ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA, 0x1000ULL) == 0);

    /* Reject UINT64_MAX overflow attempts */
    assert(yudi_fp_low_cmd_dma_valid(UINT64_MAX, 0x4000ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(UINT64_MAX - 0x3FFFULL, 0x4000ULL) == 0);
    assert(yudi_fp_low_cmd_dma_valid(YUDI_FP_QSEE_CMD_LOW_PA, UINT64_MAX) == 0);
}

static void test_tz_log_parser_and_16k_span(void) {
    /* 16K span validator */
    assert(yudi_fp_tz_log_span_valid(0x146a8000ULL, 0x8000ULL, 0x146aa720ULL, 0x3000ULL) == 1);
    assert(yudi_fp_tz_log_span_valid(0x146a8000ULL, 0x4000ULL, 0x146aa720ULL, 0x3000ULL) == 0);
    assert(yudi_fp_tz_log_span_valid(0x146a9000ULL, 0x8000ULL, 0x146aa720ULL, 0x3000ULL) == 0);
    assert(yudi_fp_tz_log_span_valid(0x146a8000ULL, 0x5000ULL, 0x146aa720ULL, 0x3000ULL) == 0);
    assert(yudi_fp_tz_log_span_valid(0x146a8000ULL, 0ULL, 0x146aa720ULL, 0x3000ULL) == 0);
    assert(yudi_fp_tz_log_span_valid(0x146a8000ULL, 0x8000ULL, 0x146aa720ULL, 0ULL) == 0);
    assert(yudi_fp_tz_log_span_valid(UINT64_MAX - 0x3FFFULL, 0x4000ULL, UINT64_MAX, 0x100ULL) == 0);
    assert(yudi_fp_tz_log_span_valid(0x146a8000ULL, UINT64_MAX, 0x146aa720ULL, 0x3000ULL) == 0);

    uint8_t raw[YUDI_FP_TZ_LOG_BYTES];
    char out[256];

    /* 1. V9.2+ non-wrapped ring (wrap=0, offset=120) with embedded NULs & control chars */
    memset(raw, 0, sizeof(raw));
    yudi_fp_put_le32(raw + 0x00u, YUDI_FP_TZ_DIAG_MAGIC);
    yudi_fp_put_le32(raw + 0x04u, YUDI_FP_TZ_DIAG_VER_V9_2);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x100u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 0x200u);
    yudi_fp_put_le32(raw + 0x100u - 8u, 0u);    /* wrap */
    yudi_fp_put_le32(raw + 0x100u - 4u, 120u);  /* offset */
    const char msg1[] = "\r\n\nline1\x01\x02\x80\xff\r\n\n\nline2\0kept";
    memcpy(raw + 0x100u, msg1, sizeof(msg1) - 1u);
    size_t n = yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out));
    assert(n == strlen("line1\nline2kept") && strcmp(out, "line1\nline2kept") == 0);

    /* 2. V9.2+ wrapped ring (wrap=3, offset=40) chronological stitching */
    memset(raw, 0, sizeof(raw));
    yudi_fp_put_le32(raw + 0x00u, YUDI_FP_TZ_DIAG_MAGIC);
    yudi_fp_put_le32(raw + 0x04u, YUDI_FP_TZ_DIAG_VER_V9_2);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x80u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 64u);
    yudi_fp_put_le32(raw + 0x80u - 8u, 3u);   /* wrap */
    yudi_fp_put_le32(raw + 0x80u - 4u, 40u);  /* offset */
    memcpy(raw + 0x80u + 40u, "OLD_TAIL\n", 9u);
    memcpy(raw + 0x80u + 0u, "NEW_HEAD", 8u);
    n = yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out));
    assert(strcmp(out, "OLD_TAIL\nNEW_HEAD") == 0 && n == strlen(out));

    /* Tiny out_cap=16 keeps newest tail; out_cap=1 returns 0 and NUL-terminates */
    char tiny16[16];
    n = yudi_fp_extract_tz_log_tail(raw, sizeof(raw), tiny16, sizeof(tiny16));
    assert(n > 0u && n < sizeof(tiny16) && strstr(tiny16, "NEW_HEAD") != NULL);
    char tiny1[1] = {'X'};
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), tiny1, sizeof(tiny1)) == 0u && tiny1[0] == '\0');

    /* 3. Legacy version (< 0x60002) 16-bit offset/wrap header */
    memset(raw, 0, sizeof(raw));
    yudi_fp_put_le32(raw + 0x00u, YUDI_FP_TZ_DIAG_MAGIC);
    yudi_fp_put_le32(raw + 0x04u, 0x00050001u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x40u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 64u);
    yudi_fp_put_le16(raw + 0x40u - 4u, 11u); /* offset */
    yudi_fp_put_le16(raw + 0x40u - 2u, 0u);  /* wrap */
    memcpy(raw + 0x40u, "LEGACY_OK!\n", 11u);
    n = yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out));
    assert(strcmp(out, "LEGACY_OK!") == 0 && n == 10u);

    /* 4. Negative cases: NULLs, corrupt magic, ring_off < 0x30, OOB ring, offset > ring_len */
    assert(yudi_fp_extract_tz_log_tail(NULL, sizeof(raw), out, sizeof(out)) == 0u);
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), NULL, 16u) == 0u);
    assert(yudi_fp_extract_tz_log_tail(raw, 0x20u, out, sizeof(out)) == 0u);
    yudi_fp_put_le32(raw + 0x00u, 0xdeadbeefu);
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 0u);
    yudi_fp_put_le32(raw + 0x00u, YUDI_FP_TZ_DIAG_MAGIC);
    yudi_fp_put_le32(raw + 0x04u, YUDI_FP_TZ_DIAG_VER_V9_2);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x2cu); /* < 0x30 */
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 0u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x2f00u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 0x200u); /* ring_off + ring_len > 0x3000 */
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 0u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x100u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 0x80u);
    yudi_fp_put_le32(raw + 0x100u - 4u, 0x81u); /* offset > ring_len */
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 0u);

    /* 5. P1-1 & P2-1: newest <= 12 lines selection on 20-line tail, wrap=1 offset=0/ring_len,
     * all-NUL/all-NL, min legacy ring_off=0x2c, and out_cap=2 */
    char twenty[256];
    size_t pos = 0u;
    for (unsigned l = 1u; l <= 20u; ++l) {
        int w = snprintf(twenty + pos, sizeof(twenty) - pos, "%sL%u", l > 1u ? "\n" : "", l);
        assert(w > 0);
        pos += (size_t)w;
    }
    const size_t start12 = yudi_fp_tz_log_tail_last_lines(twenty, pos, 12u);
    assert(strncmp(twenty + start12, "L9\n", 3u) == 0);
    assert(strstr(twenty + start12, "L20") != NULL);
    assert(strstr(twenty + start12, "L8") == NULL);
    assert(yudi_fp_tz_log_tail_last_lines(twenty, pos, 25u) == 0u);
    assert(yudi_fp_tz_log_tail_last_lines(twenty, pos, 0u) == pos);

    /* wrap=1 with offset=0 and offset=ring_len */
    memset(raw, 0, sizeof(raw));
    yudi_fp_put_le32(raw + 0x00u, YUDI_FP_TZ_DIAG_MAGIC);
    yudi_fp_put_le32(raw + 0x04u, YUDI_FP_TZ_DIAG_VER_V9_2);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x80u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 16u);
    yudi_fp_put_le32(raw + 0x80u - 8u, 1u);
    yudi_fp_put_le32(raw + 0x80u - 4u, 0u);
    memcpy(raw + 0x80u, "WRAP_ZERO_OK", 12u);
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 12u && strcmp(out, "WRAP_ZERO_OK") == 0);
    yudi_fp_put_le32(raw + 0x80u - 4u, 16u); /* offset == ring_len */
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 12u && strcmp(out, "WRAP_ZERO_OK") == 0);
    char tiny2[2];
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), tiny2, sizeof(tiny2)) == 1u && strcmp(tiny2, "K") == 0);

    /* wrap=1 with all-NUL and all-newline */
    memset(raw + 0x80u, 0, 16u);
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 0u && out[0] == '\0');
    memset(raw + 0x80u, '\n', 16u);
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 0u && out[0] == '\0');

    /* Minimum valid legacy ring_off=0x2c */
    memset(raw, 0, sizeof(raw));
    yudi_fp_put_le32(raw + 0x00u, YUDI_FP_TZ_DIAG_MAGIC);
    yudi_fp_put_le32(raw + 0x04u, 0x00050001u);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF, 0x2cu);
    yudi_fp_put_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN, 16u);
    yudi_fp_put_le16(raw + 0x2cu - 4u, 5u);
    yudi_fp_put_le16(raw + 0x2cu - 2u, 0u);
    memcpy(raw + 0x2cu, "MINOK", 5u);
    assert(yudi_fp_extract_tz_log_tail(raw, sizeof(raw), out, sizeof(out)) == 5u && strcmp(out, "MINOK") == 0);
}

static void *test_fts_alloc(size_t sz) { return malloc(sz); }
static void test_fts_free(void *p, size_t sz) { (void)sz; free(p); }

static void test_t7_qtee_gpfile_7000_and_fs_000a(void)
{
    assert(YUDI_GF_CMD_TEST_SET_CONFIG == 1058u);

    /* Path normalization and traversal/non-NUL rejection */
    char key[YUDI_FP_FTS_NAME_MAX];
    assert(yudi_fp_fts_path_to_key("/data/vendor/fpc/1/0.so", 256u, key) == 1);
    assert(strcmp(key, "0.so") == 0);
    assert(yudi_fp_fts_path_to_key("/persist/data/gfs/0.so", 256u, key) == 1);
    assert(strcmp(key, "0.so") == 0);
    assert(yudi_fp_fts_path_to_key("plain_1.bin", 256u, key) == 1);
    assert(strcmp(key, "plain_1.bin") == 0);
    assert(yudi_fp_fts_path_to_key("/data/vendor/../0.so", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("/data/./0.so", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("../evil", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("/data/vendor/fpc/", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("/data\\evil.so", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("/data/\x01.so", 256u, key) == 0);
    assert(yudi_fp_fts_path_to_key("/data/\x80.so", 256u, key) == 0);
    char no_nul[256];
    memset(no_nul, 'a', sizeof(no_nul));
    assert(yudi_fp_fts_path_to_key(no_nul, sizeof(no_nul), key) == 0);

    YudiFpFtsStore *st = (YudiFpFtsStore *)calloc(1u, sizeof(YudiFpFtsStore));
    assert(st != NULL);
    st->alloc_fn = test_fts_alloc;
    st->free_fn = test_fts_free;

    const uint32_t buf_cap = 64u * 1024u;
    uint8_t *buf = (uint8_t *)calloc(1u, buf_cap);
    assert(buf != NULL);

    /* 0x7000 GPFILE_CMD_CHECK_VERSION (0x20) */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_CHECK_VERSION);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 0) == YUDI_FP_GPFILE_CMD_CHECK_VERSION);
    assert(yudi_fp_get_le32(buf + 4) == YUDI_FP_GPFILE_VERSION);
    assert(yudi_fp_get_le32(buf + 8) == 0u);

    /* 0x7000 WRITE 150 KiB in 3 x 50 KiB chunks + READ back + EOF semantics */
    const uint32_t chunk_sz = 50u * 1024u;
    const uint32_t total_sz = 3u * chunk_sz;
    for (uint32_t c = 0u; c < 3u; ++c) {
        memset(buf, 0, buf_cap);
        yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_WRITE_1);
        memcpy(buf + 4, "/data/vendor/fpc/1/big.so", 26u);
        yudi_fp_put_le32(buf + 260, c * chunk_sz);
        yudi_fp_put_le32(buf + 264, chunk_sz);
        yudi_fp_put_le32(buf + 268, c == 0u ? 1u : 0u);
        for (uint32_t i = 0u; i < chunk_sz; ++i) {
            buf[272u + i] = (uint8_t)((c * 37u + i) & 0xffu);
        }
        assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
        assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);
        assert(yudi_fp_get_le32(buf + 8) == chunk_sz);
    }
    assert(st->total_bytes == total_sz);

    /* Verify all 3 chunks via READ_0 */
    for (uint32_t c = 0u; c < 3u; ++c) {
        memset(buf, 0, buf_cap);
        yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_READ_0);
        memcpy(buf + 4, "/persist/data/gfs/big.so", 25u);
        yudi_fp_put_le32(buf + 260, c * chunk_sz);
        yudi_fp_put_le32(buf + 264, chunk_sz);
        assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
        assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);
        assert(yudi_fp_get_le32(buf + 8) == chunk_sz);
        for (uint32_t i = 0u; i < chunk_sz; ++i) {
            assert(buf[12u + i] == (uint8_t)((c * 37u + i) & 0xffu));
        }
    }

    /* CRITICAL: READ at EOF for existing file -> err=0, bytes_read=0 */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_READ_0);
    memcpy(buf + 4, "/data/vendor/fpc/1/big.so", 26u);
    yudi_fp_put_le32(buf + 260, total_sz);
    yudi_fp_put_le32(buf + 264, 4096u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);
    assert(yudi_fp_get_le32(buf + 8) == 0u);

    /* READ on missing file -> positive ENOENT (2), bytes_read=0 (cmnlib64 checks cmp w19, #2) */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_READ_0);
    memcpy(buf + 4, "/data/vendor/fpc/1/missing.so", 30u);
    yudi_fp_put_le32(buf + 260, 0u);
    yudi_fp_put_le32(buf + 264, 64u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == (uint32_t)YUDI_FP_FS_ENOENT);
    assert(yudi_fp_get_le32(buf + 8) == 0u);

    /* WRITE overflow rejection (len > buf_cap - 272 and off + len wrap) -> positive EINVAL (22) */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_WRITE_1);
    memcpy(buf + 4, "/data/vendor/fpc/1/big.so", 26u);
    yudi_fp_put_le32(buf + 260, 0u);
    yudi_fp_put_le32(buf + 264, buf_cap);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == (uint32_t)YUDI_FP_FS_EINVAL);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_WRITE_1);
    memcpy(buf + 4, "/data/vendor/fpc/1/big.so", 26u);
    yudi_fp_put_le32(buf + 260, 0xfffffff0u);
    yudi_fp_put_le32(buf + 264, 32u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == (uint32_t)YUDI_FP_FS_EINVAL);

    /* Unknown 0x7000 cmd -> positive EINVAL (22) */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, 0x9999u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == -1);
    assert(yudi_fp_get_le32(buf + 4) == (uint32_t)YUDI_FP_FS_EINVAL);

    /* P1-S5-1: GPFILE_CMD_WRITE with off=0, flags=0 MUST truncate existing 40 KiB file to 12 KiB */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_WRITE_5);
    memcpy(buf + 4, "/data/vendor/tzstorage/gfyudi/AbCdEf0123+9_bak.bak", 51u);
    yudi_fp_put_le32(buf + 260, 0u);
    yudi_fp_put_le32(buf + 264, 40u * 1024u);
    yudi_fp_put_le32(buf + 268, 0u);
    memset(buf + 272, 0xaa, 40u * 1024u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == 0u && yudi_fp_get_le32(buf + 8) == 40u * 1024u);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_WRITE_5);
    memcpy(buf + 4, "/data/vendor/tzstorage/gfyudi/AbCdEf0123+9_bak.bak", 51u);
    yudi_fp_put_le32(buf + 260, 0u);
    yudi_fp_put_le32(buf + 264, 12u * 1024u);
    yudi_fp_put_le32(buf + 268, 0u);
    memset(buf + 272, 0x55, 12u * 1024u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == 0u && yudi_fp_get_le32(buf + 8) == 12u * 1024u);
    const int plus_idx = yudi_fp_fts_find(st, "AbCdEf0123+9_bak.bak");
    assert(plus_idx >= 0 && st->slots[plus_idx].size == 12u * 1024u);

    /* EOF probe at off=12 KiB on truncated '+' file -> err=0, bytes_read=0 */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_READ_4);
    memcpy(buf + 4, "/data/vendor/tzstorage/gfyudi/AbCdEf0123+9_bak.bak", 51u);
    yudi_fp_put_le32(buf + 260, 12u * 1024u);
    yudi_fp_put_le32(buf + 264, 4096u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == 0u && yudi_fp_get_le32(buf + 8) == 0u);

    /* Verify '+' filename is readable via 0x000A FILE_SERVICE too */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_OPEN);
    memcpy(buf + 4, "/persist/data/gfs/AbCdEf0123+9_bak.bak", 39u);
    yudi_fp_put_le32(buf + 260, 0u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    const uint32_t plus_fd = yudi_fp_get_le32(buf + 4);
    assert(plus_fd == 1u);
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_READ);
    yudi_fp_put_le32(buf + 4, plus_fd);
    yudi_fp_put_le32(buf + 8, 16u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 20004) == 16u && buf[4] == 0x55u && buf[19] == 0x55u);
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_CLOSE);
    yudi_fp_put_le32(buf + 4, plus_fd);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);

    /* Remove '+' file and verify REMOVE/RENAME on missing return positive ENOENT (2) */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_REMOVE_6);
    memcpy(buf + 4, "/data/vendor/tzstorage/gfyudi/AbCdEf0123+9_bak.bak", 51u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == 0u);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_REMOVE_6);
    memcpy(buf + 4, "/data/vendor/tzstorage/gfyudi/AbCdEf0123+9_bak.bak", 51u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == (uint32_t)YUDI_FP_FS_ENOENT);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_RENAME_7);
    memcpy(buf + 4, "/data/vendor/fpc/1/missing.so", 30u);
    memcpy(buf + 260, "/data/vendor/fpc/1/dest.so", 27u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == (uint32_t)YUDI_FP_FS_ENOENT);

    /* 0x7000 RENAME + REMOVE */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_RENAME_3);
    memcpy(buf + 4, "/data/vendor/fpc/1/big.so", 26u);
    memcpy(buf + 260, "/data/vendor/fpc/1/big2.so", 27u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_REMOVE_2);
    memcpy(buf + 4, "/data/vendor/fpc/1/big2.so", 27u);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);
    assert(st->total_bytes == 0u);

    /* 0x000A FILE_SERVICE: OPEN missing -> -1 / ENOENT */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_OPEN);
    memcpy(buf + 4, "/persist/data/gfs/cross.so", 27u);
    yudi_fp_put_le32(buf + 260, 0u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);
    assert(st->last_errno == YUDI_FP_FS_ENOENT);

    /* 0x000A OPEN O_CREAT|O_TRUNC -> fd=1, WRITE 20000 B, LSEEK checks, READ back */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_OPEN);
    memcpy(buf + 4, "/persist/data/gfs/cross.so", 27u);
    yudi_fp_put_le32(buf + 260, YUDI_FP_FS_O_CREAT | YUDI_FP_FS_O_TRUNC | 2u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    const uint32_t fd1 = yudi_fp_get_le32(buf + 4);
    assert(fd1 == 1u);

    /* Reject count > 20000 */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_WRITE);
    yudi_fp_put_le32(buf + 4, fd1);
    yudi_fp_put_le32(buf + 20008, YUDI_FP_FS_MAX_IO_CHUNK + 1u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);

    /* Write exact 20000 B */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_WRITE);
    yudi_fp_put_le32(buf + 4, fd1);
    for (uint32_t i = 0u; i < YUDI_FP_FS_MAX_IO_CHUNK; ++i) buf[8u + i] = (uint8_t)((i * 7u) ^ 0x5au);
    yudi_fp_put_le32(buf + 20008, YUDI_FP_FS_MAX_IO_CHUNK);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == YUDI_FP_FS_MAX_IO_CHUNK);

    /* LSEEK negative & overflow rejected */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_LSEEK);
    yudi_fp_put_le32(buf + 4, fd1);
    yudi_fp_put_le32(buf + 8, (uint32_t)-1);
    yudi_fp_put_le32(buf + 12, YUDI_FP_FS_SEEK_SET);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_LSEEK);
    yudi_fp_put_le32(buf + 4, fd1);
    yudi_fp_put_le32(buf + 8, YUDI_FP_FTS_MAX_FILE_BYTES);
    yudi_fp_put_le32(buf + 12, YUDI_FP_FS_SEEK_END);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);

    /* LSEEK back to 0 and READ 20000 B */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_LSEEK);
    yudi_fp_put_le32(buf + 4, fd1);
    yudi_fp_put_le32(buf + 8, 0u);
    yudi_fp_put_le32(buf + 12, YUDI_FP_FS_SEEK_SET);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 4) == 0u);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_READ);
    yudi_fp_put_le32(buf + 4, fd1);
    yudi_fp_put_le32(buf + 8, YUDI_FP_FS_MAX_IO_CHUNK);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le32(buf + 20004) == YUDI_FP_FS_MAX_IO_CHUNK);
    for (uint32_t i = 0u; i < YUDI_FP_FS_MAX_IO_CHUNK; ++i) {
        assert(buf[4u + i] == (uint8_t)((i * 7u) ^ 0x5au));
    }

    /* Cross-service interop: read 0x000A file via 0x7000 GPFILE under different prefix */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_GPFILE_CMD_READ_0);
    memcpy(buf + 4, "/data/vendor/fpc/1/cross.so", 28u);
    yudi_fp_put_le32(buf + 260, 0u);
    yudi_fp_put_le32(buf + 264, YUDI_FP_FS_MAX_IO_CHUNK);
    assert(yudi_fp_gpfile_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);
    assert(yudi_fp_get_le32(buf + 8) == YUDI_FP_FS_MAX_IO_CHUNK);
    assert(buf[12u + 123u] == (uint8_t)((123u * 7u) ^ 0x5au));

    /* 0x000A FREE_SIZE (0x0218): 16-byte layout {cmd @ 0, u64 avail @ 4, i32 ret @ 12} */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_FREE_SIZE);
    memcpy(buf + 4, "/data/vendor/fpc/1", 19u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert(yudi_fp_get_le64(buf + 4) == (uint64_t)(YUDI_FP_FTS_MAX_TOTAL_BYTES - YUDI_FP_FS_MAX_IO_CHUNK));
    assert((int32_t)yudi_fp_get_le32(buf + 12) == 0);

    /* Open-FD safety after UNLINK: reading unlinked FD returns -1 / ENOENT cleanly */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_UNLINK);
    memcpy(buf + 4, "/persist/data/gfs/cross.so", 27u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_READ);
    yudi_fp_put_le32(buf + 4, fd1);
    yudi_fp_put_le32(buf + 8, 16u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 20004) == -1);
    assert(st->last_errno == YUDI_FP_FS_ENOENT);

    /* CLOSE fd1, then verify EBADF on double-close */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_CLOSE);
    yudi_fp_put_le32(buf + 4, fd1);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == 0);

    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_CLOSE);
    yudi_fp_put_le32(buf + 4, fd1);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);
    assert(st->last_errno == YUDI_FP_FS_EBADF);

    /* EMFILE: open 8 FDs -> succeed, 9th fails with EMFILE WITHOUT truncating existing or creating ghost */
    const uint8_t keep_payload[8] = {0xde, 0xad, 0xbe, 0xef, 0x11, 0x22, 0x33, 0x44};
    assert(yudi_fp_fts_write_at(st, "protected.so", 0u, keep_payload, sizeof(keep_payload), 1, 0u) == 0);
    for (unsigned i = 0u; i < YUDI_FP_FS_MAX_FDS; ++i) {
        memset(buf, 0, buf_cap);
        yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_OPEN);
        memcpy(buf + 4, "/persist/data/gfs/fdtest.so", 28u);
        yudi_fp_put_le32(buf + 260, YUDI_FP_FS_O_CREAT | 2u);
        assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
        assert(yudi_fp_get_le32(buf + 4) == i + 1u);
    }
    /* OPEN(existing, O_CREAT|O_TRUNC) under EMFILE must leave protected.so intact (size=8, dirty=0) */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_OPEN);
    memcpy(buf + 4, "/persist/data/gfs/protected.so", 31u);
    yudi_fp_put_le32(buf + 260, YUDI_FP_FS_O_CREAT | YUDI_FP_FS_O_TRUNC | 2u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);
    assert(st->last_errno == YUDI_FP_FS_EMFILE);
    /* CREAT(existing) under EMFILE must also leave protected.so intact */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_CREAT);
    memcpy(buf + 4, "/persist/data/gfs/protected.so", 31u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);
    assert(st->last_errno == YUDI_FP_FS_EMFILE);
    const int pidx = yudi_fp_fts_find(st, "protected.so");
    assert(pidx >= 0 && st->slots[pidx].size == sizeof(keep_payload) && st->slots[pidx].dirty == 0u);
    assert(memcmp(st->slots[pidx].data, keep_payload, sizeof(keep_payload)) == 0);
    /* OPEN(new_missing, O_CREAT) under EMFILE must NOT create a ghost slot */
    memset(buf, 0, buf_cap);
    yudi_fp_put_le32(buf + 0, YUDI_FP_FS_CMD_OPEN);
    memcpy(buf + 4, "/persist/data/gfs/ghost.so", 27u);
    yudi_fp_put_le32(buf + 260, YUDI_FP_FS_O_CREAT | 2u);
    assert(yudi_fp_fs_dispatch(st, buf, buf_cap) == 0);
    assert((int32_t)yudi_fp_get_le32(buf + 4) == -1);
    assert(st->last_errno == YUDI_FP_FS_EMFILE);
    assert(yudi_fp_fts_find(st, "ghost.so") < 0);

    yudi_fp_fts_destroy(st);
    free(buf);
    free(st);
}

static void test_t10_auth_finish_and_error_classifiers(void)
{
    assert(YUDI_GF_CMD_AUTHENTICATE_FINISH == 1086u);
    assert(YUDI_GF_CMD_GET_FW_VER == YUDI_GF_CMD_AUTHENTICATE_FINISH);
    assert(YUDI_GF_LEN_AUTHENTICATE_FINISH == 128u);

    uint8_t fin[YUDI_GF_LEN_AUTHENTICATE_FINISH];
    assert(yudi_gf_pack_authenticate_finish(NULL, sizeof(fin), 1u, 42u) == 0u);
    assert(yudi_gf_pack_authenticate_finish(fin, sizeof(fin) - 1u, 1u, 42u) == 0u);
    memset(fin, 0xee, sizeof(fin));
    assert(yudi_gf_pack_authenticate_finish(fin, sizeof(fin), 1u, 42u) == YUDI_GF_LEN_AUTHENTICATE_FINISH);
    assert(yudi_fp_get_le32(fin + YUDI_GF_AUTH_FIN_OFF_GROUP_ID) == 1u);
    assert(yudi_fp_get_le32(fin + YUDI_GF_AUTH_FIN_OFF_FINGER_ID) == 42u);
    assert(fin[0] == 0u && fin[YUDI_GF_AUTH_FIN_OFF_SAVE_FLAG] == 0u);

    assert(yudi_gf_auth_finish_save_flag(NULL, sizeof(fin)) == 0u);
    assert(yudi_gf_auth_finish_save_flag(fin, sizeof(fin) - 1u) == 0u);
    assert(yudi_gf_auth_finish_save_flag(fin, sizeof(fin)) == 0u);
    fin[YUDI_GF_AUTH_FIN_OFF_SAVE_FLAG] = 1u;
    assert(yudi_gf_auth_finish_save_flag(fin, sizeof(fin)) == 1u);

    /* Retryable auth errors */
    assert(yudi_gf_err_is_retryable(YUDI_GF_ERR_MATCH_FAIL_AND_RETRY) == 1);
    assert(yudi_gf_err_is_retryable(YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY) == 1);
    assert(yudi_gf_err_is_retryable(YUDI_GF_ERR_CRC_FAIL_AND_RETRY) == 1);
    assert(yudi_gf_err_is_retryable(0) == 0);
    assert(yudi_gf_err_is_retryable(YUDI_GF_ERR_NOT_MATCH) == 0);
    assert(yudi_gf_err_is_retryable(YUDI_GF_ERR_ACQUIRED_PARTIAL) == 0);
    assert(yudi_gf_err_is_retryable(YUDI_GF_ERR_SENSOR_IS_BROKEN) == 0);

    /* Auth capture noise */
    assert(yudi_gf_err_is_auth_capture_noise(0, 1u, 0u) == 1);
    assert(yudi_gf_err_is_auth_capture_noise(0, 0u, 1u) == 1);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_ACQUIRED_PARTIAL, 0u, 0u) == 1);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_INVALID_FINGER_PRESS, 0u, 0u) == 1);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_TOO_FAST, 0u, 0u) == 1);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_ALGO_PALM_DETECT, 0u, 0u) == 1);
    assert(yudi_gf_err_is_auth_capture_noise(0, 0u, 0u) == 0);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_NOT_MATCH, 0u, 0u) == 0);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, 0u, 0u) == 0);
    assert(yudi_gf_err_is_auth_capture_noise(YUDI_GF_ERR_ALGO_FAKE, 0u, 0u) == 0);

    /* Auth genuine miss */
    assert(yudi_gf_err_is_auth_miss(YUDI_GF_ERR_NOT_MATCH) == 1);
    assert(yudi_gf_err_is_auth_miss(YUDI_GF_ERR_ALGO_FAKE) == 1);
    assert(yudi_gf_err_is_auth_miss(0) == 0);
    assert(yudi_gf_err_is_auth_miss(YUDI_GF_ERR_MATCH_FAIL_AND_RETRY) == 0);
    assert(yudi_gf_err_is_auth_miss(YUDI_GF_ERR_TOO_FAST) == 0);

    /* Enroll error -> BiometricKit coaching status */
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_TOO_FAST, 0u, 0u) == -16);
    assert(yudi_gf_enroll_err_to_bk_status(0, 1u, 0u) == -16);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_INVALID_FINGER_PRESS, 0u, 0u) == -2);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_INVALID_PRESS_TOO_MUCH, 0u, 0u) == -2);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_ALGO_PALM_DETECT, 0u, 0u) == -2);
    assert(yudi_gf_enroll_err_to_bk_status(0, 0u, 1u) == -2);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_ACQUIRED_PARTIAL, 0u, 0u) == -1);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_DUPLICATE_FINGER, 0u, 0u) == -1);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_DUPLICATE_AREA, 0u, 0u) == -1);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY, 0u, 0u) == -1);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_CRC_FAIL_AND_RETRY, 0u, 0u) == -1);
    assert(yudi_gf_enroll_err_to_bk_status(0, 0u, 0u) == 0);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_SENSOR_IS_BROKEN, 0u, 0u) == -99);
    assert(yudi_gf_enroll_err_to_bk_status(YUDI_GF_ERR_SENSOR_NOT_AVAILABLE, 0u, 0u) == -99);
    assert(yudi_gf_enroll_err_to_bk_status(-1, 0u, 0u) == -99);
}

int main(void) {
    assert(strcmp(YUDI_FP_SENSOR_NAME, "goodix") == 0);
    assert(strcmp(YUDI_FP_COMPATIBLE, "goodix,fingerprint") == 0);
    assert(strcmp(YUDI_FP_SUPPLY_NAME, "ldoc9") == 0);
    assert(YUDI_FP_SUPPLY_MV == 3300u);
    assert(YUDI_FP_GPIO_IRQ == 40u);
    assert(YUDI_FP_GPIO_RESET == 41u);
    assert(YUDI_FP_CMD_DB_BASE == 0x80860000ULL);
    assert(YUDI_FP_RSC_BASE == 0x17a20000ULL);
    assert(YUDI_FP_TLMM_BASE == 0x0f100000ULL);
    assert(YUDI_FP_CTL_MAX_CMD_BYTES == 393216u);
    assert(yudi_fp_spi_owned_by_tz() == 1);
    assert(yudi_fp_gpio_is_tz_reserved(28) && yudi_fp_gpio_is_tz_reserved(31));
    assert(yudi_fp_gpio_is_tz_reserved(36) && yudi_fp_gpio_is_tz_reserved(39));
    assert(!yudi_fp_gpio_is_tz_reserved(40) && !yudi_fp_gpio_is_tz_reserved(41));
    assert(!yudi_fp_gpio_is_tz_reserved(21));

    struct MockHw hw = {0};
    YudiFpState st = {0};
    YudiFpIo io = {&hw, mock_rail, mock_reset, mock_irq, mock_delay};
    YudiFpStep up[8];
    unsigned n = yudi_fp_power_on_program(up);
    assert(n == 8);
    assert(yudi_fp_run(&io, &st, up, n) == 0);
    assert(st.stage == YudiFpStageReady);
    assert(st.powered == 1 && hw.rail_on == 1 && hw.rail_mv == 3300u);
    assert(hw.rst_high == 1 && st.reset_count == 1);
    assert(hw.total_delay_ms == YUDI_FP_POWER_SETTLE_MS + YUDI_FP_RESET_LOW_MS + YUDI_FP_RESET_HIGH_MS);

    assert(yudi_fp_observe_irq(&st, 0, 100) == 0);
    assert(yudi_fp_observe_irq(&st, 1, 120) == 1);
    assert(st.irq_edges == 1 && st.irq_level == 1);
    assert(yudi_fp_observe_irq(&st, 1, 125) == 0);
    assert(yudi_fp_observe_irq(&st, 0, 130) == 0);
    assert(yudi_fp_observe_irq(&st, 1, 135) == 0);
    assert(yudi_fp_observe_irq(&st, 0, 138) == 0);
    assert(yudi_fp_observe_irq(&st, 1, 140) == 1);
    assert(st.irq_edges == 2);

    char text[192];
    int len = yudi_fp_format_status(&st, text, sizeof(text));
    assert(len > 0 && strstr(text, "sensor=goodix") != NULL);
    assert(strstr(text, "ldoc9(3300mV)") != NULL);
    assert(strstr(text, "spi=tz-blocked") != NULL);
    assert(strstr(text, "fpc1020") == NULL);
    assert(strstr(text, "fpcsheng") == NULL);

    /* IRQ edges must never become a match: full 2x2x2x2 fail-closed matrix. */
    const uint32_t ta_vals[2] = {0u, 1u};
    const int rc_vals[2] = {-1, 0};
    const uint32_t matched_vals[2] = {0u, 1u};
    const uint32_t fid_vals[2] = {0u, 7u};
    for (unsigned a = 0; a < 2; ++a) {
        for (unsigned b = 0; b < 2; ++b) {
            for (unsigned c = 0; c < 2; ++c) {
                for (unsigned d = 0; d < 2; ++d) {
                    const int expect = (ta_vals[a] == 1u && rc_vals[b] == 0 &&
                                        matched_vals[c] == 1u && fid_vals[d] != 0u) ? 1 : 0;
                    assert(yudi_fp_match_accepted(ta_vals[a], rc_vals[b],
                                                  matched_vals[c], fid_vals[d]) == expect);
                }
            }
        }
    }

    YudiFpCtlStatus ctl;
    st.qsee_stage = YUDI_FP_QSEE_BLOCKED;
    st.ta_ready = 0;
    yudi_fp_fill_ctl_status(&st, &ctl);
    assert(ctl.version == YUDI_FP_CTL_VERSION);
    assert(ctl.irq_edges == 2);
    assert(ctl.qsee_ta_obj == 0);
    assert(ctl.reserved == 0);
    assert(sizeof(YudiFpCtlStatus) == sizeof(ShengFpCtlStatus));

    /* yudi_fp_ctl_parse_req boundary, overflow, and null rejection tests. */
    uint8_t hdr[4];
    uint32_t payload = 0;
    assert(yudi_fp_ctl_parse_req(NULL, 20, YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    assert(yudi_fp_ctl_parse_req(hdr, 20, YUDI_FP_CTL_MAX_CMD_BYTES, NULL) != 0);
    yudi_fp_put_le32(hdr, 16);
    assert(yudi_fp_ctl_parse_req(hdr, 0, YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    assert(yudi_fp_ctl_parse_req(hdr, 3, YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    assert(yudi_fp_ctl_parse_req(hdr, 20, YUDI_FP_CTL_MAX_CMD_BYTES, &payload) == 0);
    assert(payload == 16);
    assert(yudi_fp_ctl_parse_req(hdr, 19, YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    assert(yudi_fp_ctl_parse_req(hdr, 21, YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    /* Min and max valid payload boundaries */
    yudi_fp_put_le32(hdr, YUDI_FP_CTL_MIN_CMD_BYTES - 1u);
    assert(yudi_fp_ctl_parse_req(hdr, YUDI_FP_CTL_REQ_HDR_BYTES + YUDI_FP_CTL_MIN_CMD_BYTES - 1u,
                                 YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    yudi_fp_put_le32(hdr, YUDI_FP_CTL_MIN_CMD_BYTES);
    assert(yudi_fp_ctl_parse_req(hdr, YUDI_FP_CTL_REQ_HDR_BYTES + YUDI_FP_CTL_MIN_CMD_BYTES,
                                 YUDI_FP_CTL_MAX_CMD_BYTES, &payload) == 0);
    assert(payload == YUDI_FP_CTL_MIN_CMD_BYTES);
    yudi_fp_put_le32(hdr, YUDI_FP_CTL_MAX_CMD_BYTES);
    assert(yudi_fp_ctl_parse_req(hdr, YUDI_FP_CTL_REQ_HDR_BYTES + YUDI_FP_CTL_MAX_CMD_BYTES,
                                 YUDI_FP_CTL_MAX_CMD_BYTES, &payload) == 0);
    assert(payload == YUDI_FP_CTL_MAX_CMD_BYTES);
    yudi_fp_put_le32(hdr, YUDI_FP_CTL_MAX_CMD_BYTES + 1u);
    assert(yudi_fp_ctl_parse_req(hdr, YUDI_FP_CTL_REQ_HDR_BYTES + YUDI_FP_CTL_MAX_CMD_BYTES + 1u,
                                 YUDI_FP_CTL_MAX_CMD_BYTES, &payload) != 0);
    /* 32-bit wrap / overflow attempt: payload_len = 0xfffffffcu, frame_len = 0 or 4 */
    yudi_fp_put_le32(hdr, 0xfffffffcu);
    assert(yudi_fp_ctl_parse_req(hdr, 4, 0xffffffffu, &payload) != 0);
    assert(yudi_fp_ctl_parse_req(hdr, (size_t)-1, 0xffffffffu, &payload) != 0);
    yudi_fp_put_le32(hdr, 0xffffffffu);
    assert(yudi_fp_ctl_parse_req(hdr, 3, 0xffffffffu, &payload) != 0);

    YudiFpStep down[3];
    assert(yudi_fp_run(&io, &st, down, yudi_fp_power_off_program(down)) == 0);
    assert(st.stage == YudiFpStageOff && st.powered == 0 && hw.rail_on == 0 && hw.rst_high == 0);

    /* Early failure (rail enable fails) */
    struct MockHw bad = {0};
    bad.fail_rail = 1;
    YudiFpState st2 = {0};
    YudiFpIo io2 = {&bad, mock_rail, mock_reset, mock_irq, mock_delay};
    assert(yudi_fp_run(&io2, &st2, up, n) != 0);
    assert(st2.stage < 0 && st2.powered == 0 && bad.rail_on == 0);

    /* Mid-sequence failure rollback: rail powered on, then reset_high fails -> must roll back rail & reset */
    struct MockHw mid_bad = {0};
    mid_bad.fail_reset_high = 1;
    YudiFpState st3 = {0};
    YudiFpIo io3 = {&mid_bad, mock_rail, mock_reset, mock_irq, mock_delay};
    assert(yudi_fp_run(&io3, &st3, up, n) == -6);
    assert(st3.stage == -6 && st3.last_error == 6u);
    assert(st3.powered == 0 && mid_bad.rail_on == 0 && mid_bad.rail_mv == 0 && mid_bad.rst_high == 0);

    test_t2_qseecom_wire_and_below_4g();
    test_t3_gfyudi_payload_offsets();
    test_t4_negative_ctl_and_acm_ttl();
    test_t5_cbor_creds_and_iio_callback();
    test_t6_low_cmd_dma_dxe_carveout();
    test_tz_log_parser_and_16k_span();
    test_t7_qtee_gpfile_7000_and_fs_000a();
    test_t10_auth_finish_and_error_classifiers();

    puts("yudi_fingerprint_host: PASS");
    return 0;
}
