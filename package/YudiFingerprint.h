/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Xiaomi Pad 6 Max 14 (yudi, SM8475) side-mounted Goodix fingerprint board facts
 * and a host-testable REE bring-up state machine.
 *
 * Hardware parameters extracted from the stock runtime DTB dump
 * (sm8450-mainline/fdt yudi.dts, firmware fingerprint yudi:12/V816.0.8.0.UMHCNXM):
 *   fingerprint_goodix {
 *     compatible = "goodix,fingerprint";
 *     l9c_vdd-supply = <&L9C>;          // rpmh-regulator-ldoc9 / pm8350c_l9
 *     goodix,gpio-reset = <&tlmm 41 0>;
 *     goodix,gpio-irq   = <&tlmm 40 0>;
 *   }
 *   L9C: regulator-min/max/init = 3300000 uV
 *   QUP SE8 SPI @ 0xa80000 (GPIO 28-31) status = "disabled"
 *   QUP SE10 SPI @ 0xa88000 (GPIO 36-39) status = "disabled"
 *   installer DTS: gpio-reserved-ranges = <28 4>, <36 4>  // TrustZone-owned SE/FP
 *
 * Xiaomi SM8475 kernel driver drivers/input/fingerprint/goodix_tee/gf_spi.c
 * (compatible "goodix,fingerprint") owns only REE power/reset/IRQ. Image
 * capture and matching run inside a signed QSEE TA. This header never
 * implements SPI transfers, never loads sheng fpcsheng.mbn, and never
 * reports a biometric match unless a verified Goodix TA identify succeeded.
 *
 * Host-tested by tests/yudi_fingerprint_host.c. */
#ifndef YUDI_FINGERPRINT_H
#define YUDI_FINGERPRINT_H

#include <stddef.h>
#include <stdint.h>
#ifdef KERNEL
#include <libkern/libkern.h>
#else
#include <stdio.h>
#endif
#include <string.h>

#define YUDI_FP_SENSOR_NAME     "goodix"
#define YUDI_FP_COMPATIBLE      "goodix,fingerprint"
#define YUDI_FP_SUPPLY_NAME     "ldoc9"
#define YUDI_FP_SUPPLY_DT       "L9C"
#define YUDI_FP_SUPPLY_MV       3300u
#define YUDI_FP_SUPPLY_MODE     7u      /* RPMh LDO HPM, same vote encoding as yudi rail bring-up */
#define YUDI_FP_GPIO_IRQ        40u
#define YUDI_FP_GPIO_RESET      41u
#define YUDI_FP_POWER_SETTLE_MS 3u
#define YUDI_FP_RESET_LOW_MS    3u      /* gf_spi ioctl GF_IOC_RESET uses gf_hw_reset(..., 3) */
#define YUDI_FP_RESET_HIGH_MS   3u
#define YUDI_FP_IRQ_DEBOUNCE_MS 20u
#define YUDI_FP_TLMM_BASE       0x0f100000ULL
#define YUDI_FP_CMD_DB_BASE     0x80860000ULL
#define YUDI_FP_RSC_BASE        0x17a20000ULL
#define YUDI_FP_SE8_SPI_BASE    0x00a80000ULL
#define YUDI_FP_SE10_SPI_BASE   0x00a88000ULL
#define YUDI_FP_TZ_GPIO_FIRST_A 28u
#define YUDI_FP_TZ_GPIO_COUNT_A 4u
#define YUDI_FP_TZ_GPIO_FIRST_B 36u
#define YUDI_FP_TZ_GPIO_COUNT_B 4u

/* Control ABI is intentionally compatible with UniXNU/NativeTouchID so the
 * Mesa BiometricKit daemon can query status. TA payloads stay fail-closed
 * until a yudi Goodix QSEE protocol is verified on hardware. */
#define YUDI_FP_CTL_NAME           "org.unixnu.fingerprint"
#define YUDI_FP_CTL_VERSION        1u
#define YUDI_FP_CTL_GET_STATUS     1
#define YUDI_FP_CTL_RESET          2
#define YUDI_FP_CTL_LOAD_KM        3
#define YUDI_FP_CTL_SELECT_TA      4
#define YUDI_FP_CTL_BIO_UNLOCKED   5
#define YUDI_FP_CTL_ACM_MATCH      6
#define YUDI_FP_TA_SEL_GOODIX      0u
#define YUDI_FP_CTL_MIN_CMD_BYTES  4u
#define YUDI_FP_CTL_MAX_CMD_BYTES  (256u * 1024u)
#define YUDI_FP_CTL_REQ_HDR_BYTES  4u
#define YUDI_FP_CTL_RSP_HDR_BYTES  8u
#define YUDI_FP_TA_STATUS_BLOCKED  (-19) /* ENODEV: Goodix TA path not verified */

#define YUDI_FP_QSEE_IDLE          0
#define YUDI_FP_QSEE_BLOCKED       4  /* TA firmware / protocol not available */

enum {
    YudiFpStageOff = 0,
    YudiFpStageRailReady = 1,
    YudiFpStagePinsReady = 2,
    YudiFpStageResetDone = 3,
    YudiFpStageReady = 4,
};

enum {
    YudiFpOpRailOn = 1,
    YudiFpOpRailOff = 2,
    YudiFpOpResetLow = 3,
    YudiFpOpResetHigh = 4,
    YudiFpOpDelayMs = 5,
    YudiFpOpReadIrq = 6,
};

typedef struct {
    uint8_t op;
    uint32_t arg;
} YudiFpStep;

typedef struct {
    int32_t stage;
    uint32_t powered;
    uint32_t reset_count;
    uint32_t irq_level;
    uint32_t irq_edges;
    uint32_t last_error;
    uint64_t last_irq_ms;
    int32_t qsee_stage;
    int32_t qsee_err;
    uint32_t ta_ready;
} YudiFpState;

/* Layout matches UniXNU-sheng ShengFpCtlStatus so NativeTouchID can poll IRQ
 * edges through GET_STATUS. qsee_ta_obj stays 0 and ta_ver stays empty until a
 * verified Goodix TA is loaded. */
typedef struct {
    uint32_t version;
    int32_t stage;
    int32_t qsee_stage;
    uint32_t powered;
    uint32_t reset_count;
    uint32_t irq_level;
    uint32_t irq_edges;
    uint32_t last_error;
    int32_t qsee_err;
    uint32_t qsee_res;
    uint32_t qsee_ta_obj;
    uint32_t qsee_fw_bytes;
    int32_t ta_ver_rc;
    int32_t ta_sensor_rc;
    uint32_t cmd_buf_bytes;
    uint32_t reserved;
    char ta_ver[48];
} YudiFpCtlStatus;

typedef struct {
    void *ctx;
    int (*rail_set)(void *ctx, uint32_t mv, uint32_t enable);
    int (*reset_set)(void *ctx, uint32_t high);
    int (*irq_read)(void *ctx, uint32_t *level);
    void (*delay_ms)(void *ctx, uint32_t ms);
} YudiFpIo;

static inline int yudi_fp_gpio_is_tz_reserved(uint32_t gpio)
{
    if (gpio >= YUDI_FP_TZ_GPIO_FIRST_A &&
        gpio < YUDI_FP_TZ_GPIO_FIRST_A + YUDI_FP_TZ_GPIO_COUNT_A)
        return 1;
    if (gpio >= YUDI_FP_TZ_GPIO_FIRST_B &&
        gpio < YUDI_FP_TZ_GPIO_FIRST_B + YUDI_FP_TZ_GPIO_COUNT_B)
        return 1;
    return 0;
}

static inline int yudi_fp_spi_owned_by_tz(void)
{
    /* Stock DTB leaves both candidate fingerprint SPI engines disabled for
     * the REE, and the yudi installer DTS reserves their pin groups. */
    return 1;
}

static inline void yudi_fp_put_le32(uint8_t *dst, uint32_t v)
{
    dst[0] = (uint8_t)(v & 0xffu);
    dst[1] = (uint8_t)((v >> 8) & 0xffu);
    dst[2] = (uint8_t)((v >> 16) & 0xffu);
    dst[3] = (uint8_t)((v >> 24) & 0xffu);
}

static inline uint32_t yudi_fp_get_le32(const uint8_t *src)
{
    return (uint32_t)src[0] | ((uint32_t)src[1] << 8) |
           ((uint32_t)src[2] << 16) | ((uint32_t)src[3] << 24);
}

static inline int yudi_fp_ctl_parse_req(const uint8_t *hdr, size_t frame_len,
                                        uint32_t max_cmd_bytes, uint32_t *payload_len_out)
{
    if (!hdr || !payload_len_out || frame_len < YUDI_FP_CTL_REQ_HDR_BYTES) return -1;
    const uint32_t payload_len = yudi_fp_get_le32(hdr);
    if (payload_len < YUDI_FP_CTL_MIN_CMD_BYTES || payload_len > max_cmd_bytes) return -1;
    if (frame_len != (size_t)YUDI_FP_CTL_REQ_HDR_BYTES + (size_t)payload_len) return -1;
    *payload_len_out = payload_len;
    return 0;
}

static inline void yudi_fp_ctl_pack_rsp_hdr(uint8_t out[YUDI_FP_CTL_RSP_HDR_BYTES],
                                            int32_t ta_status, uint32_t payload_len)
{
    yudi_fp_put_le32(out + 0, (uint32_t)ta_status);
    yudi_fp_put_le32(out + 4, payload_len);
}

static inline void yudi_fp_fill_ctl_status(const YudiFpState *st, YudiFpCtlStatus *out)
{
    if (!out) return;
    memset(out, 0, sizeof(*out));
    out->version = YUDI_FP_CTL_VERSION;
    if (!st) return;
    out->stage = st->stage;
    out->qsee_stage = st->qsee_stage;
    out->powered = st->powered;
    out->reset_count = st->reset_count;
    out->irq_level = st->irq_level;
    out->irq_edges = st->irq_edges;
    out->last_error = st->last_error;
    out->qsee_err = st->qsee_err;
    out->qsee_res = 0;
    out->qsee_ta_obj = 0;
    out->qsee_fw_bytes = 0;
    out->ta_ver_rc = st->ta_ready ? 0 : YUDI_FP_TA_STATUS_BLOCKED;
    out->ta_sensor_rc = st->ta_ready ? 0 : YUDI_FP_TA_STATUS_BLOCKED;
    out->cmd_buf_bytes = YUDI_FP_CTL_MAX_CMD_BYTES;
    out->reserved = st->ta_ready;
    memcpy(out->ta_ver, "goodix-ta-blocked", 18);
}

/* A match is accepted only after a verified TA identify. Missing TA, transport
 * error, or matched==0 all fail closed. Never invent a match from IRQ edges. */
static inline int yudi_fp_match_accepted(uint32_t ta_ready, int identify_rc,
                                         uint32_t matched, uint32_t matched_fid)
{
    if (!ta_ready) return 0;
    if (identify_rc != 0) return 0;
    if (!matched) return 0;
    if (matched_fid == 0) return 0;
    return 1;
}

static inline unsigned yudi_fp_power_on_program(YudiFpStep out[8])
{
    unsigned n = 0;
    out[n++] = (YudiFpStep){YudiFpOpResetLow, 0};
    out[n++] = (YudiFpStep){YudiFpOpRailOn, YUDI_FP_SUPPLY_MV};
    out[n++] = (YudiFpStep){YudiFpOpDelayMs, YUDI_FP_POWER_SETTLE_MS};
    out[n++] = (YudiFpStep){YudiFpOpResetLow, 0};
    out[n++] = (YudiFpStep){YudiFpOpDelayMs, YUDI_FP_RESET_LOW_MS};
    out[n++] = (YudiFpStep){YudiFpOpResetHigh, 0};
    out[n++] = (YudiFpStep){YudiFpOpDelayMs, YUDI_FP_RESET_HIGH_MS};
    out[n++] = (YudiFpStep){YudiFpOpReadIrq, 0};
    return n;
}

static inline unsigned yudi_fp_power_off_program(YudiFpStep out[3])
{
    unsigned n = 0;
    out[n++] = (YudiFpStep){YudiFpOpResetLow, 0};
    out[n++] = (YudiFpStep){YudiFpOpDelayMs, 1};
    out[n++] = (YudiFpStep){YudiFpOpRailOff, 0};
    return n;
}

static inline int yudi_fp_run(const YudiFpIo *io, YudiFpState *st,
                              const YudiFpStep *steps, unsigned count)
{
    if (!io || !st || !steps || !io->rail_set || !io->reset_set || !io->irq_read || !io->delay_ms)
        return -1;
    for (unsigned i = 0; i < count; ++i) {
        int rc = 0;
        switch (steps[i].op) {
        case YudiFpOpRailOn:
            rc = io->rail_set(io->ctx, steps[i].arg, 1);
            if (!rc) { st->powered = 1; st->stage = YudiFpStageRailReady; }
            break;
        case YudiFpOpRailOff:
            rc = io->rail_set(io->ctx, 0, 0);
            if (!rc) { st->powered = 0; st->stage = YudiFpStageOff; }
            break;
        case YudiFpOpResetLow:
            rc = io->reset_set(io->ctx, 0);
            break;
        case YudiFpOpResetHigh:
            rc = io->reset_set(io->ctx, 1);
            if (!rc) { st->reset_count++; st->stage = YudiFpStageResetDone; }
            break;
        case YudiFpOpDelayMs:
            io->delay_ms(io->ctx, steps[i].arg);
            break;
        case YudiFpOpReadIrq: {
            uint32_t lvl = 0;
            rc = io->irq_read(io->ctx, &lvl);
            if (!rc) { st->irq_level = lvl ? 1u : 0u; st->stage = YudiFpStageReady; }
            break;
        }
        default:
            return -1;
        }
        if (rc) {
            st->last_error = (uint32_t)(i + 1u);
            if (st->powered) {
                (void)io->reset_set(io->ctx, 0);
                (void)io->rail_set(io->ctx, 0, 0);
                st->powered = 0;
            }
            st->stage = -(int32_t)(i + 1u);
            return rc;
        }
    }
    return 0;
}

static inline int yudi_fp_observe_irq(YudiFpState *st, uint32_t raw_level, uint64_t now_ms)
{
    if (!st || st->stage != YudiFpStageReady) return 0;
    const uint32_t level = raw_level ? 1u : 0u;
    const uint32_t prev = st->irq_level;
    st->irq_level = level;
    if (!prev && level) {
        if (!st->last_irq_ms || now_ms >= st->last_irq_ms + YUDI_FP_IRQ_DEBOUNCE_MS) {
            st->irq_edges++;
            st->last_irq_ms = now_ms;
            return 1;
        }
    }
    return 0;
}

static inline int yudi_fp_format_status(const YudiFpState *st, char *buf, size_t cap)
{
    if (!st || !buf || cap == 0) return -1;
    return snprintf(buf, cap,
                    "sensor=goodix rail=%s(%umV) rst=%u irq=%u stage=%d powered=%u resets=%u irq_lvl=%u edges=%u err=%u qsee=%d ta_ready=%u spi=tz-blocked",
                    YUDI_FP_SUPPLY_NAME, YUDI_FP_SUPPLY_MV, YUDI_FP_GPIO_RESET, YUDI_FP_GPIO_IRQ,
                    st->stage, st->powered, st->reset_count, st->irq_level, st->irq_edges,
                    st->last_error, st->qsee_stage, st->ta_ready);
}

/* NativeTouchID / sheng-biometricd still include ShengFingerprint.h names for
 * the shared control ABI. Keep the numeric values identical. */
#define SHENG_FP_CTL_NAME          YUDI_FP_CTL_NAME
#define SHENG_FP_CTL_VERSION       YUDI_FP_CTL_VERSION
#define SHENG_FP_CTL_GET_STATUS    YUDI_FP_CTL_GET_STATUS
#define SHENG_FP_CTL_RESET         YUDI_FP_CTL_RESET
#define SHENG_FP_CTL_LOAD_KM       YUDI_FP_CTL_LOAD_KM
#define SHENG_FP_CTL_SELECT_TA     YUDI_FP_CTL_SELECT_TA
#define SHENG_FP_CTL_BIO_UNLOCKED  YUDI_FP_CTL_BIO_UNLOCKED
#define SHENG_FP_CTL_ACM_MATCH     YUDI_FP_CTL_ACM_MATCH
#define SHENG_FP_TA_SEL_FPC        YUDI_FP_TA_SEL_GOODIX
#define SHENG_FP_TA_SEL_KM         1u
#define SHENG_FP_CTL_MIN_CMD_BYTES YUDI_FP_CTL_MIN_CMD_BYTES
#define SHENG_FP_CTL_MAX_CMD_BYTES YUDI_FP_CTL_MAX_CMD_BYTES
#define SHENG_FP_CTL_REQ_HDR_BYTES YUDI_FP_CTL_REQ_HDR_BYTES
#define SHENG_FP_CTL_RSP_HDR_BYTES YUDI_FP_CTL_RSP_HDR_BYTES
#define SHENG_FP_KM_MAX_CMD_BYTES  (64u * 1024u)
#define SHENG_FP_ACM_MAX_CTX       256u

typedef YudiFpCtlStatus ShengFpCtlStatus;

static inline void sheng_fp_put_le32(uint8_t *dst, uint32_t v) { yudi_fp_put_le32(dst, v); }
static inline uint32_t sheng_fp_get_le32(const uint8_t *src) { return yudi_fp_get_le32(src); }

#endif /* YUDI_FINGERPRINT_H */
