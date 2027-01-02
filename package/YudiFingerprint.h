/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Xiaomi Pad 6 Max 14 (yudi, SM8475) side-mounted Goodix fingerprint board facts,
 * REE bring-up state machine, and disassembly-verified gfyudi QSEE TA wire codec.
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
 * Goodix QSEE TA (gfyudi.mbn, V00.04.06.26, g_spi_device_id=10 QUP SE10,
 * g_file_system_type=2 FTS) is loaded live from the device's own UFS modem_a
 * FAT partition (image/gfyudi.mdt + b00..b08). Zero vendor binaries are embedded
 * in this repository. Never accepts a biometric match without a verified TA
 * identify response.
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

/* Control ABI compatible with UniXNU/NativeTouchID so the Mesa BiometricKit
 * daemon can drive Touch ID over org.unixnu.fingerprint. */
#define YUDI_FP_CTL_NAME           "org.unixnu.fingerprint"
#define YUDI_FP_CTL_VERSION        1u
#define YUDI_FP_CTL_GET_STATUS     1
#define YUDI_FP_CTL_RESET          2
#define YUDI_FP_CTL_LOAD_KM        3
#define YUDI_FP_CTL_SELECT_TA      4
#define YUDI_FP_CTL_BIO_UNLOCKED   5
#define YUDI_FP_CTL_ACM_MATCH      6
#define YUDI_FP_CTL_WAIT_IRQ       7
#define YUDI_FP_CTL_FTS_SYNC       8
#define YUDI_FP_CTL_SET_CMD        9
#define YUDI_FP_CTL_FTS_LIST       10
#define YUDI_FP_TA_SEL_GOODIX      0u
#define YUDI_FP_CTL_MIN_CMD_BYTES  4u
#define YUDI_FP_CTL_MAX_CMD_BYTES  (384u * 1024u) /* 0x60000: covers 0x50000 GF_CMD_IRQ */
#define YUDI_FP_CTL_REQ_HDR_BYTES  4u
#define YUDI_FP_CTL_RSP_HDR_BYTES  8u
#define YUDI_FP_TA_STATUS_BLOCKED  (-19) /* ENODEV: Goodix TA not loaded/ready */

/* ACM match one-shot token lifetime (milliseconds). */
#define YUDI_FP_ACM_TTL_MS         15000u

/* QTEE clientEnv registration, CAppLoader lookup, and IIO credential callback constants. */
#define YUDI_FP_CLIENT_ENV_OP_REG_LEGACY    1u
#define YUDI_FP_CLIENT_ENV_OP_REG_CLIENT    2u
#define YUDI_FP_CLIENT_ENV_OP_REG_WITH_CRED 5u
#define YUDI_FP_LOADER_OP_LOOKUP_TA         2u
#define YUDI_FP_LOADER_ERR_ALREADY_LOADED   16u
#define YUDI_FP_QTEE_ERR_DEFUNCT            0xffffffa6u /* -90 */
#define YUDI_FP_IIO_OP_GET_LENGTH           0u
#define YUDI_FP_IIO_OP_READ_AT_OFFSET       1u
#define YUDI_FP_CRED_CBOR_BYTES             13u
#define YUDI_FP_LEGACY_CRED_BYTES           32u

/* SM8475 TZ diagnostic log ring (tz-log@146AA720, failure-only read-only dumper). */
#define YUDI_FP_TZ_LOG_PA                   0x146aa720ULL
#define YUDI_FP_TZ_LOG_BYTES                0x3000u
#define YUDI_FP_TZ_LOG_MAP_BASE_16K         0x146a8000ULL
#define YUDI_FP_TZ_LOG_MAP_BYTES_16K        0x8000u
#define YUDI_FP_TZ_LOG_MAP_OFF              0x2720u
#define YUDI_FP_TZ_DIAG_MAGIC               0x747a6461u /* "adzt" LE */
#define YUDI_FP_TZ_DIAG_VER_V9_2            0x00060002u
#define YUDI_FP_TZ_DIAG_OFF_RING_OFF        0x1cu
#define YUDI_FP_TZ_DIAG_OFF_RING_LEN        0x20u
#define YUDI_FP_TZ_LOG_TAIL_MAX             1024u

/* Bounded kernel FTS cache limits for QTEE GPFILE (0x7000) & FILE_SERVICE (0x000A).
 * Sized from gfyudi.mbn disassembly (g_fts_template_buf = 307,200 B = 300 KiB; ~48 files). */
#define YUDI_FP_GPFILE_SERVICE_ID    0x7000u
#define YUDI_FP_FILE_SERVICE_ID      0x000Au
#define YUDI_FP_FTS_SERVICE_ID       YUDI_FP_GPFILE_SERVICE_ID
#define YUDI_FP_FTS_MAX_FILES        64u
#define YUDI_FP_FTS_MAX_FILE_BYTES   (384u * 1024u)       /* 393,216 B */
#define YUDI_FP_FTS_MAX_TOTAL_BYTES  (4u * 1024u * 1024u) /* 4 MiB on-demand heap cap */
#define YUDI_FP_FTS_SYNC_CHUNK_BYTES (32u * 1024u)        /* 32 KiB chunked FTS sync */
#define YUDI_FP_FTS_NAME_MAX         96u
#define YUDI_FP_FTS_OP_PUT           1u
#define YUDI_FP_FTS_OP_REMOVE        2u
#define YUDI_FP_FTS_OP_LIST          3u
#define YUDI_FP_FTS_OP_GET           4u

/* QTEE GPFILE_SERVICE (0x7000) opcodes (disassembly-verified from SM8475 cmnlib64). */
#define YUDI_FP_GPFILE_VERSION           2u
#define YUDI_FP_GPFILE_CMD_READ_0        0u
#define YUDI_FP_GPFILE_CMD_WRITE_1       1u
#define YUDI_FP_GPFILE_CMD_REMOVE_2      2u
#define YUDI_FP_GPFILE_CMD_RENAME_3      3u
#define YUDI_FP_GPFILE_CMD_READ_4        4u
#define YUDI_FP_GPFILE_CMD_WRITE_5       5u
#define YUDI_FP_GPFILE_CMD_REMOVE_6      6u
#define YUDI_FP_GPFILE_CMD_RENAME_7      7u
#define YUDI_FP_GPFILE_CMD_READ_8        8u
#define YUDI_FP_GPFILE_CMD_WRITE_9       9u
#define YUDI_FP_GPFILE_CMD_REMOVE_10     10u
#define YUDI_FP_GPFILE_CMD_RENAME_11     11u
#define YUDI_FP_GPFILE_CMD_CHECK_VERSION 12u

/* QTEE FILE_SERVICE (0x000A) opcodes & QSEE POSIX flags (disassembly-verified). */
#define YUDI_FP_FS_MAX_FDS          8u
#define YUDI_FP_FS_MAX_IO_CHUNK     20000u
#define YUDI_FP_FS_CMD_OPEN         0x0202u
#define YUDI_FP_FS_CMD_CREAT        0x0206u
#define YUDI_FP_FS_CMD_READ         0x0207u
#define YUDI_FP_FS_CMD_WRITE        0x0208u
#define YUDI_FP_FS_CMD_CLOSE        0x0209u
#define YUDI_FP_FS_CMD_LSEEK        0x020Au
#define YUDI_FP_FS_CMD_UNLINK       0x020Cu
#define YUDI_FP_FS_CMD_RMDIR        0x020Du
#define YUDI_FP_FS_CMD_MKDIR        0x0210u
#define YUDI_FP_FS_CMD_TESTDIR      0x0211u
#define YUDI_FP_FS_CMD_REMOVE       0x0213u
#define YUDI_FP_FS_CMD_FSYNC        0x0216u
#define YUDI_FP_FS_CMD_FRENAME      0x0217u
#define YUDI_FP_FS_CMD_FREE_SIZE    0x0218u
#define YUDI_FP_FS_CMD_GET_ERRNO    0x021Cu

#define YUDI_FP_FS_O_CREAT          0x40u
#define YUDI_FP_FS_O_TRUNC          0x200u
#define YUDI_FP_FS_O_APPEND         0x400u
#define YUDI_FP_FS_SEEK_SET         0
#define YUDI_FP_FS_SEEK_CUR         1
#define YUDI_FP_FS_SEEK_END         2
#define YUDI_FP_FS_ENOENT           2
#define YUDI_FP_FS_EBADF            9
#define YUDI_FP_FS_ENOMEM           12
#define YUDI_FP_FS_EINVAL           22
#define YUDI_FP_FS_EMFILE           24
#define YUDI_FP_FS_ENOSPC           28

/* QTEE / Goodix gfyudi DMA & wire constants (disassembly-verified). */
#define YUDI_GF_QSEE_REQ_BYTES       128u
#define YUDI_GF_QSEE_RSP_BYTES       64u
#define YUDI_GF_QSEE_DMA_MAX_PA      0x100000000ULL       /* strict < 4 GiB (32-bit buf_paddr) */
#define YUDI_GF_QSEE_CMD_DMA_BYTES   (384u * 1024u)       /* 0x60000 permanent <4GiB command buf */
#define YUDI_GF_QSEE_LOAD_DMA_BYTES  (6400u * 1024u)      /* 0x640000 transient 6.25 MiB LOAD_BUF */
#define YUDI_GF_TA_MAX_FW_BYTES      (6u * 1024u * 1024u) /* 6 MiB upper bound on gfyudi.mbn */
#define YUDI_GF_CMD_HDR_BYTES        96u

/* < 4 GiB UEFI DXE Heap carveout slot for Goodix qseeCmd (avoids XNU zone_gc() on 4-16 GiB RAM).
 * Disjoint from sibling low-DRAM slots (CDSP 0xFA000000..0xFB000000, Audio/ADSP, etc.). */
#define YUDI_FP_DXE_HEAP_BASE_PA       0xF8000000ULL
#define YUDI_FP_DXE_HEAP_END_PA        0xFFC00000ULL
#define YUDI_FP_QSEE_CMD_LOW_PA        0xFB300000ULL
#define YUDI_FP_QSEE_CMD_LOW_MAX_BYTES 0x00100000u /* 1 MiB reserved slot [0xFB300000, 0xFB400000) */
#define YUDI_FP_PAGE_ALIGN_16K         0x4000ULL

#define YUDI_GF_TARGET_MAIN        1u
#define YUDI_GF_TARGET_USER        2u
#define YUDI_GF_TARGET_TEST        3u

#define YUDI_GF_CMD_DETECT_SENSOR    1000u
#define YUDI_GF_CMD_INIT             1001u
#define YUDI_GF_CMD_EXIT             1002u
#define YUDI_GF_CMD_DOWNLOAD_FW      1003u
#define YUDI_GF_CMD_DOWNLOAD_CFG     1004u
#define YUDI_GF_CMD_INIT_FINISHED    1005u
#define YUDI_GF_CMD_PRE_ENROLL       1006u
#define YUDI_GF_CMD_ENROLL           1007u
#define YUDI_GF_CMD_POST_ENROLL      1008u
#define YUDI_GF_CMD_CANCEL           1009u
#define YUDI_GF_CMD_AUTHENTICATE     1010u
#define YUDI_GF_CMD_GET_AUTH_ID      1011u
#define YUDI_GF_CMD_SAVE             1012u
#define YUDI_GF_CMD_REMOVE           1013u
#define YUDI_GF_CMD_SET_ACTIVE_GROUP 1014u
#define YUDI_GF_CMD_ENUMERATE        1015u
#define YUDI_GF_CMD_IRQ              1016u
#define YUDI_GF_CMD_SCREEN_ON        1017u
#define YUDI_GF_CMD_SCREEN_OFF       1018u
#define YUDI_GF_CMD_TEST_SET_CONFIG  1058u /* target=3; 0x1607c memcpy(g_config, buf+96, 440) */
#define YUDI_GF_CMD_AUTHENTICATE_FINISH 1086u
#define YUDI_GF_CMD_GET_FW_VER       YUDI_GF_CMD_AUTHENTICATE_FINISH
#define YUDI_GF_CMD_GET_DEV_INFO     1089u

/* Disassembly-verified payload sizes for gfyudi commands. */
#define YUDI_GF_LEN_DETECT_SENSOR    544u
#define YUDI_GF_LEN_TEST_SET_CONFIG  544u
#define YUDI_GF_LEN_INIT             4096u
#define YUDI_GF_LEN_INIT_FINISHED    1024u
#define YUDI_GF_LEN_GET_DEV_INFO     5504u
#define YUDI_GF_LEN_SET_ACTIVE_GROUP 368u
#define YUDI_GF_LEN_ENUMERATE        256u
#define YUDI_GF_LEN_PRE_ENROLL       112u
#define YUDI_GF_LEN_ENROLL           256u
#define YUDI_GF_LEN_POST_ENROLL      112u
#define YUDI_GF_LEN_CANCEL           128u
#define YUDI_GF_LEN_AUTHENTICATE     128u
#define YUDI_GF_LEN_AUTHENTICATE_FINISH 128u
#define YUDI_GF_LEN_SAVE             128u
#define YUDI_GF_LEN_REMOVE           256u
#define YUDI_GF_LEN_IRQ              0x50000u /* 327,680 B */

/* Disassembly-verified GF_CMD_AUTHENTICATE_FINISH (1086, 128 B) field offsets. */
#define YUDI_GF_AUTH_FIN_OFF_GROUP_ID   108u
#define YUDI_GF_AUTH_FIN_OFF_FINGER_ID  112u
#define YUDI_GF_AUTH_FIN_OFF_SAVE_FLAG  116u
#define YUDI_GF_AUTH_FIN_OFF_STUDY_OUT2 117u

/* Disassembly-verified gfyudi.mbn TA error codes. */
#define YUDI_GF_ERR_NOT_MATCH                 1006
#define YUDI_GF_ERR_ACQUIRED_PARTIAL          1011
#define YUDI_GF_ERR_DUPLICATE_FINGER          1013
#define YUDI_GF_ERR_DUPLICATE_AREA            1045
#define YUDI_GF_ERR_INVALID_FINGER_PRESS      1052
#define YUDI_GF_ERR_SENSOR_IS_BROKEN          1061
#define YUDI_GF_ERR_SENSOR_NOT_AVAILABLE      1062
#define YUDI_GF_ERR_MATCH_FAIL_AND_RETRY      1064
#define YUDI_GF_ERR_TOO_FAST                  1094
#define YUDI_GF_ERR_INVALID_PRESS_TOO_MUCH    1099
#define YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY 1102
#define YUDI_GF_ERR_CRC_FAIL_AND_RETRY        1103
#define YUDI_GF_ERR_ALGO_PALM_DETECT          1110
#define YUDI_GF_ERR_ALGO_FAKE                 1119

/* Disassembly-verified g_config (440 B at buf[96..535]) offsets. */
#define YUDI_GF_CFG_OFFSET           96u
#define YUDI_GF_CFG_BYTES            440u
#define YUDI_GF_CFG_CHIP_TYPE        0u
#define YUDI_GF_CFG_MAX_FINGERS      12u
#define YUDI_GF_CFG_ENROLL_MIN_TMPL  68u  /* u16 */
#define YUDI_GF_CFG_AUTH_TOKEN_FLAG  88u  /* u8 */
#define YUDI_GF_CFG_SWIPE_ENROLL     91u  /* u8 */
#define YUDI_GF_CFG_SINGLE_PASS_IRQ  208u /* u32 */
#define YUDI_GF_CFG_DYNAMIC_ENROLL   424u /* u32 */
#define YUDI_GF_DETECT_FLAG_OFF      536u /* u8 */

/* Disassembly-verified GF_CMD_IRQ (0x50000 B) offsets & constants. */
#define YUDI_GF_IRQ_OFF_TYPE         96u
#define YUDI_GF_IRQ_OFF_OPERATION    100u
#define YUDI_GF_IRQ_OFF_MODE         104u
#define YUDI_GF_IRQ_OFF_TOO_FAST     108u
#define YUDI_GF_IRQ_OFF_MISTAKE      109u
#define YUDI_GF_IRQ_OFF_GROUP_ID     0x4fcc0u
#define YUDI_GF_IRQ_OFF_FINGER_ID    0x4fcc4u
#define YUDI_GF_IRQ_OFF_SAMPLES_REM  0x4fcc8u /* u16 */
#define YUDI_GF_IRQ_OFF_DUP_FID      0x4fcccU
#define YUDI_GF_IRQ_OFF_UPDATE_STITCH 0x4fcd0u /* u8 */
#define YUDI_GF_IRQ_OFF_HAT          0x4fd4cu /* 69 B */
#define YUDI_GF_IRQ_OFF_SPI_SPEED    0x4ff98u /* u32 */
#define YUDI_GF_IRQ_OFF_STEP         0x4ff9cu /* u32 */

#define YUDI_GF_IRQ_STEP_GET_TYPE    1u
#define YUDI_GF_IRQ_STEP_POLLING     2u
#define YUDI_GF_IRQ_STEP_PRE_GET     3u
#define YUDI_GF_IRQ_STEP_GET_IMAGE   4u
#define YUDI_GF_IRQ_STEP_POST_GET    5u
#define YUDI_GF_IRQ_STEP_CLEAR_IRQ   6u
#define YUDI_GF_IRQ_STEP_PROCESS     7u
/* Backward-compatible aliases */
#define YUDI_GF_IRQ_STEP_PRE_PROC    YUDI_GF_IRQ_STEP_GET_IMAGE
#define YUDI_GF_IRQ_STEP_RAW_IMAGE   YUDI_GF_IRQ_STEP_POST_GET

#define YUDI_GF_IRQ_DOWN             0x0002u
#define YUDI_GF_IRQ_UP               0x0004u
#define YUDI_GF_IRQ_IMAGE            0x0080u
#define YUDI_GF_IRQ_RESET            0x0100u
#define YUDI_GF_IRQ_FDT_REVERSE      0x4000u
#define YUDI_GF_IRQ_NAV              0x8000u

#define YUDI_GF_OP_ENROLL            0u
#define YUDI_GF_OP_AUTH_IMAGE        1u
#define YUDI_GF_OP_AUTH_FIDO         2u

#define YUDI_GF_HAT_BYTES            69u
#define YUDI_GF_MAX_ENUM_FINGERS     10u
#define YUDI_GF_STORE_PATH_DEFAULT   "/data/vendor_de/0/fpdata/"

enum {
    YudiFpQseeIdle        = 0,
    YudiFpQseeShmReady    = 1,
    YudiFpQseeClientEnv   = 2,
    YudiFpQseeLoaderReady = 3,
    YudiFpQseeBlocked     = 4,
    YudiFpQseeFwMissing   = 5,
    YudiFpQseeListeners   = 6,
    YudiFpQseeTaLoaded    = 7,
    YudiFpQseeCmdReady    = 8,
    YudiFpQseeSensorInit  = 9,
};

#define YUDI_FP_QSEE_IDLE          YudiFpQseeIdle
#define YUDI_FP_QSEE_BLOCKED       YudiFpQseeBlocked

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
    uint32_t qsee_res;
    uint32_t qsee_ta_obj;
    uint32_t qsee_fw_bytes;
    int32_t ta_ver_rc;
    int32_t ta_sensor_rc;
    uint32_t cmd_buf_bytes;
    char ta_ver[48];
} YudiFpState;

/* Layout matches UniXNU-sheng ShengFpCtlStatus so NativeTouchID can poll IRQ
 * edges and TA status through GET_STATUS. */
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

/* Optional per-command metadata set via YUDI_FP_CTL_SET_CMD before send(). */
typedef struct {
    uint32_t cmd_id;
    uint32_t target_id; /* 0 -> default YUDI_GF_TARGET_MAIN (1); >4 rejected EINVAL */
    uint32_t token;
    uint32_t reserved;
} YudiFpCtlCmdMeta;

/* Bounded GPIO 40 IRQ wait parameters for YUDI_FP_CTL_WAIT_IRQ. */
typedef struct {
    uint32_t timeout_ms; /* capped in kernel at 5000 ms */
    uint32_t min_edges;  /* wait until irq_edges > min_edges or irq_level != 0 */
    uint32_t irq_level;  /* out */
    uint32_t irq_edges;  /* out */
} YudiFpCtlWaitIrq;

/* Kernel <-> userspace FTS sync header for YUDI_FP_CTL_FTS_SYNC. */
typedef struct {
    uint32_t op;       /* YUDI_FP_FTS_OP_* */
    uint32_t data_len; /* <= YUDI_FP_FTS_MAX_FILE_BYTES */
    uint32_t index;
    uint32_t flags;
    char name[YUDI_FP_FTS_NAME_MAX];
} YudiFpFtsSyncHdr;

typedef struct {
    uint32_t size;
    uint32_t dirty;
    char name[YUDI_FP_FTS_NAME_MAX];
} YudiFpFtsListEntry;

typedef struct {
    uint32_t count;
    uint32_t reserved;
    YudiFpFtsListEntry entries[YUDI_FP_FTS_MAX_FILES];
} YudiFpFtsListRsp;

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

static inline void yudi_fp_put_le16(uint8_t *dst, uint16_t v)
{
    dst[0] = (uint8_t)(v & 0xffu);
    dst[1] = (uint8_t)((v >> 8) & 0xffu);
}

static inline uint16_t yudi_fp_get_le16(const uint8_t *src)
{
    return (uint16_t)((uint16_t)src[0] | ((uint16_t)src[1] << 8));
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

static inline void yudi_fp_put_le64(uint8_t *dst, uint64_t v)
{
    yudi_fp_put_le32(dst, (uint32_t)(v & 0xffffffffu));
    yudi_fp_put_le32(dst + 4, (uint32_t)(v >> 32));
}

static inline void yudi_fp_put_be64(uint8_t *dst, uint64_t v)
{
    dst[0] = (uint8_t)((v >> 56) & 0xffu);
    dst[1] = (uint8_t)((v >> 48) & 0xffu);
    dst[2] = (uint8_t)((v >> 40) & 0xffu);
    dst[3] = (uint8_t)((v >> 32) & 0xffu);
    dst[4] = (uint8_t)((v >> 24) & 0xffu);
    dst[5] = (uint8_t)((v >> 16) & 0xffu);
    dst[6] = (uint8_t)((v >> 8) & 0xffu);
    dst[7] = (uint8_t)(v & 0xffu);
}

static inline uint64_t yudi_fp_get_le64(const uint8_t *src)
{
    return (uint64_t)yudi_fp_get_le32(src) | ((uint64_t)yudi_fp_get_le32(src + 4) << 32);
}

/* Pack 13-byte CBOR HLOS client credentials: {1: 0, 6: uint64(time_ms)} = [0xa2, 0x01, 0x00, 0x06, 0x1b, be64(time_ms)]. */
static inline uint32_t yudi_fp_pack_cbor_creds(uint8_t out[YUDI_FP_CRED_CBOR_BYTES], uint64_t time_ms)
{
    if (!out) return 0u;
    out[0] = 0xa2u;
    out[1] = 0x01u;
    out[2] = 0x00u;
    out[3] = 0x06u;
    out[4] = 0x1bu;
    yudi_fp_put_be64(out + 5, time_ms);
    return YUDI_FP_CRED_CBOR_BYTES;
}

/* Handle MinkIPC IIO credential callback (GET_LENGTH=0, READ_AT_OFFSET=1). Pure C11, host-tested. */
static inline uint32_t yudi_fp_iio_handle_cred_cb(uint32_t cb_op, unsigned nib, unsigned nob,
                                                  const uint8_t *in_buf, uint32_t in_sz,
                                                  uint8_t *out_buf, uint32_t out_cap,
                                                  uint32_t *out_written,
                                                  const uint8_t *cred, uint32_t cred_len)
{
    if (out_written) *out_written = 0u;
    if (cb_op == YUDI_FP_IIO_OP_GET_LENGTH) {
        if (nob < 1u || !out_buf || out_cap < 8u) return 2u;
        yudi_fp_put_le64(out_buf, (uint64_t)cred_len);
        if (out_written) *out_written = 8u;
        return 0u;
    }
    if (cb_op == YUDI_FP_IIO_OP_READ_AT_OFFSET) {
        if (nib < 1u || nob < 1u || !in_buf || in_sz < 8u || !cred || (out_cap > 0u && !out_buf))
            return 2u;
        const uint64_t offset = yudi_fp_get_le64(in_buf);
        if (offset >= (uint64_t)cred_len) return 2u;
        const uint64_t rem = (uint64_t)cred_len - offset;
        const uint32_t to_copy = (rem < (uint64_t)out_cap) ? (uint32_t)rem : out_cap;
        if (to_copy > 0u) memcpy(out_buf, cred + offset, to_copy);
        if (out_written) *out_written = to_copy;
        return 0u;
    }
    return 0xffffffa3u; /* QTEE_MSG_ERROR_UNAVAIL */
}

static inline int yudi_fp_ctl_validate_target(uint32_t raw_target, uint32_t *out_target)
{
    if (!out_target) return -1;
    if (raw_target == 0u) {
        *out_target = YUDI_GF_TARGET_MAIN;
        return 0;
    }
    if (raw_target > YUDI_GF_TARGET_TEST) return -1;
    *out_target = raw_target;
    return 0;
}

/* Validate RPMB block count strictly BEFORE any multiplication or addition (prevents uint32 wrap). */
static inline int yudi_fp_rpmb_validate_blocks(uint32_t blk_cnt, uint32_t max_data_len, uint32_t blk_size)
{
    if (blk_size == 0u || blk_cnt == 0u) return 0;
    if (blk_cnt > (max_data_len / blk_size)) return 0;
    return 1;
}

/* Strict FTS filename validator: non-empty, < YUDI_FP_FTS_NAME_MAX, no leading '.',
 * no "..", no path separators, strictly [A-Za-z0-9._+-] (cmnlib64 Base64 hashed FTS
 * filenames include '+' and '-'). */
static inline int yudi_fp_fts_valid_name(const char *name)
{
    if (!name || !name[0]) return 0;
    if (name[0] == '.') return 0;
    size_t len = 0;
    for (; len < YUDI_FP_FTS_NAME_MAX; ++len) {
        const unsigned char c = (unsigned char)name[len];
        if (c == '\0') break;
        const int ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                       (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-' || c == '+';
        if (!ok) return 0;
        if (c == '.' && len > 0u && name[len - 1u] == '.') return 0;
    }
    if (len == 0u || len >= YUDI_FP_FTS_NAME_MAX) return 0;
    return 1;
}

/* Bounded path-to-basename key normalizer for 0x7000 GPFILE & 0x000A FILE_SERVICE.
 * Rejects missing NUL, backslashes, control/non-ASCII bytes, trailing '/', or any
 * '.' / '..' path segment, then validates final basename via yudi_fp_fts_valid_name(). */
static inline int yudi_fp_fts_path_to_key(const char *raw_path, size_t raw_cap,
                                          char key_out[YUDI_FP_FTS_NAME_MAX])
{
    if (!raw_path || !key_out || raw_cap == 0u) return 0;
    key_out[0] = '\0';
    size_t len = 0u;
    int nul_found = 0;
    for (; len < raw_cap; ++len) {
        const unsigned char c = (unsigned char)raw_path[len];
        if (c == '\0') { nul_found = 1; break; }
        if (c == '\\' || c < 0x20u || c > 0x7eu) return 0;
    }
    if (!nul_found || len == 0u || raw_path[len - 1u] == '/') return 0;

    size_t seg_start = 0u;
    size_t last_seg_start = 0u;
    size_t last_seg_len = 0u;
    for (size_t i = 0u; i <= len; ++i) {
        if (i == len || raw_path[i] == '/') {
            const size_t seg_len = i - seg_start;
            if (seg_len > 0u) {
                if ((seg_len == 1u && raw_path[seg_start] == '.') ||
                    (seg_len == 2u && raw_path[seg_start] == '.' && raw_path[seg_start + 1u] == '.')) {
                    return 0;
                }
                last_seg_start = seg_start;
                last_seg_len = seg_len;
            }
            seg_start = i + 1u;
        }
    }
    if (last_seg_len == 0u || last_seg_len >= YUDI_FP_FTS_NAME_MAX) return 0;
    memcpy(key_out, raw_path + last_seg_start, last_seg_len);
    key_out[last_seg_len] = '\0';
    if (!yudi_fp_fts_valid_name(key_out)) {
        key_out[0] = '\0';
        return 0;
    }
    return 1;
}

/* Bounded virtual directory path validator for 0x000A mkdir/rmdir/testdir/free_size. */
static inline int yudi_fp_fts_dir_path_valid(const char *raw_path, size_t raw_cap)
{
    if (!raw_path || raw_cap == 0u) return 0;
    size_t len = 0u;
    int nul_found = 0;
    for (; len < raw_cap; ++len) {
        const unsigned char c = (unsigned char)raw_path[len];
        if (c == '\0') { nul_found = 1; break; }
        if (c == '\\' || c < 0x20u || c > 0x7eu) return 0;
    }
    if (!nul_found || len == 0u) return 0;
    size_t seg_start = 0u;
    for (size_t i = 0u; i <= len; ++i) {
        if (i == len || raw_path[i] == '/') {
            const size_t seg_len = i - seg_start;
            if ((seg_len == 1u && raw_path[seg_start] == '.') ||
                (seg_len == 2u && raw_path[seg_start] == '.' && raw_path[seg_start + 1u] == '.')) {
                return 0;
            }
            seg_start = i + 1u;
        }
    }
    return 1;
}

typedef void *(*YudiFpAllocFn)(size_t bytes);
typedef void (*YudiFpFreeFn)(void *ptr, size_t bytes);

typedef struct {
    char name[YUDI_FP_FTS_NAME_MAX];
    uint8_t *data;
    uint32_t size;
    uint8_t used;
    uint8_t dirty;
} YudiFpFtsSlot;

typedef struct {
    uint8_t open;
    uint8_t reserved[3];
    uint32_t flags;
    uint32_t pos;
    char key[YUDI_FP_FTS_NAME_MAX];
} YudiFpFsFd;

typedef struct {
    YudiFpFtsSlot slots[YUDI_FP_FTS_MAX_FILES];
    YudiFpFsFd fds[YUDI_FP_FS_MAX_FDS];
    uint32_t total_bytes;
    uint32_t selected_idx;
    uint32_t selected_off;
    int32_t last_errno;
    YudiFpAllocFn alloc_fn;
    YudiFpFreeFn free_fn;
} YudiFpFtsStore;

static inline int yudi_fp_fts_find(const YudiFpFtsStore *st, const char *key)
{
    if (!st || !key || !key[0]) return -1;
    for (unsigned i = 0u; i < YUDI_FP_FTS_MAX_FILES; ++i) {
        if (st->slots[i].used && strncmp(st->slots[i].name, key, YUDI_FP_FTS_NAME_MAX) == 0)
            return (int)i;
    }
    return -1;
}

static inline int yudi_fp_fts_write_at(YudiFpFtsStore *st, const char *key,
                                       uint32_t offset, const uint8_t *data, uint32_t len,
                                       int truncate_first, uint8_t dirty)
{
    if (!st || !st->alloc_fn || !st->free_fn || !yudi_fp_fts_valid_name(key)) return YUDI_FP_FS_EINVAL;
    if (offset > YUDI_FP_FTS_MAX_FILE_BYTES || len > YUDI_FP_FTS_MAX_FILE_BYTES - offset)
        return YUDI_FP_FS_EINVAL;
    if (len > 0u && !data) return YUDI_FP_FS_EINVAL;

    int idx = yudi_fp_fts_find(st, key);
    uint32_t old_size = 0u;
    if (idx >= 0) {
        old_size = st->slots[idx].size;
    } else {
        for (unsigned i = 0u; i < YUDI_FP_FTS_MAX_FILES; ++i) {
            if (!st->slots[i].used) { idx = (int)i; break; }
        }
        if (idx < 0) return YUDI_FP_FS_ENOSPC;
    }

    const uint32_t end_off = offset + len;
    const uint32_t new_size = truncate_first ? end_off : ((end_off > old_size) ? end_off : old_size);
    if (new_size > YUDI_FP_FTS_MAX_TOTAL_BYTES ||
        st->total_bytes - old_size > YUDI_FP_FTS_MAX_TOTAL_BYTES - new_size) {
        return YUDI_FP_FS_ENOSPC;
    }

    YudiFpFtsSlot *slot = &st->slots[idx];
    if (new_size == 0u) {
        if (slot->data && slot->size > 0u) st->free_fn(slot->data, slot->size);
        slot->data = NULL;
        slot->size = 0u;
    } else if (new_size != old_size || !slot->data || truncate_first) {
        uint8_t *buf = (uint8_t *)st->alloc_fn(new_size);
        if (!buf) return YUDI_FP_FS_ENOMEM;
        memset(buf, 0, new_size);
        if (!truncate_first && slot->data && old_size > 0u) {
            const uint32_t keep = (old_size < new_size) ? old_size : new_size;
            memcpy(buf, slot->data, keep);
        }
        if (len > 0u) memcpy(buf + offset, data, len);
        if (slot->data && slot->size > 0u) st->free_fn(slot->data, slot->size);
        slot->data = buf;
        slot->size = new_size;
    } else if (len > 0u) {
        memcpy(slot->data + offset, data, len);
    }

    memset(slot->name, 0, sizeof(slot->name));
    memcpy(slot->name, key, strlen(key));
    slot->used = 1u;
    slot->dirty = dirty;
    st->total_bytes = st->total_bytes - old_size + new_size;
    return 0;
}

static inline int yudi_fp_fts_remove(YudiFpFtsStore *st, const char *key)
{
    if (!st || !st->free_fn || !yudi_fp_fts_valid_name(key)) return YUDI_FP_FS_EINVAL;
    const int idx = yudi_fp_fts_find(st, key);
    if (idx < 0) return YUDI_FP_FS_ENOENT;
    YudiFpFtsSlot *slot = &st->slots[idx];
    if (slot->data && slot->size > 0u) st->free_fn(slot->data, slot->size);
    st->total_bytes -= slot->size;
    memset(slot, 0, sizeof(*slot));
    return 0;
}

static inline int yudi_fp_fts_rename(YudiFpFtsStore *st, const char *old_key, const char *new_key)
{
    if (!st || !st->free_fn || !yudi_fp_fts_valid_name(old_key) || !yudi_fp_fts_valid_name(new_key))
        return YUDI_FP_FS_EINVAL;
    const int src_idx = yudi_fp_fts_find(st, old_key);
    if (src_idx < 0) return YUDI_FP_FS_ENOENT;
    if (strncmp(old_key, new_key, YUDI_FP_FTS_NAME_MAX) == 0) {
        st->slots[src_idx].dirty = 1u;
        return 0;
    }
    const int dst_idx = yudi_fp_fts_find(st, new_key);
    if (dst_idx >= 0) {
        YudiFpFtsSlot *dst = &st->slots[dst_idx];
        if (dst->data && dst->size > 0u) st->free_fn(dst->data, dst->size);
        st->total_bytes -= dst->size;
        memset(dst, 0, sizeof(*dst));
    }
    YudiFpFtsSlot *src = &st->slots[src_idx];
    memset(src->name, 0, sizeof(src->name));
    memcpy(src->name, new_key, strlen(new_key));
    src->dirty = 1u;
    return 0;
}

static inline void yudi_fp_fts_destroy(YudiFpFtsStore *st)
{
    if (!st || !st->free_fn) return;
    for (unsigned i = 0u; i < YUDI_FP_FTS_MAX_FILES; ++i) {
        if (st->slots[i].used && st->slots[i].data && st->slots[i].size > 0u) {
            st->free_fn(st->slots[i].data, st->slots[i].size);
        }
    }
    memset(st->slots, 0, sizeof(st->slots));
    memset(st->fds, 0, sizeof(st->fds));
    st->total_bytes = 0u;
}

/* QTEE GPFILE_SERVICE (0x7000) in-place DMA request/response dispatcher. */
static inline int yudi_fp_gpfile_dispatch(YudiFpFtsStore *st, uint8_t *buf, uint32_t buf_cap)
{
    if (!st || !buf || buf_cap < 1024u) return -1;
    const uint32_t cmd = yudi_fp_get_le32(buf + 0);

    if (cmd == YUDI_FP_GPFILE_CMD_CHECK_VERSION) {
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, YUDI_FP_GPFILE_VERSION);
        yudi_fp_put_le32(buf + 8, 0u);
        return 0;
    }
    if (cmd == YUDI_FP_GPFILE_CMD_READ_0 || cmd == YUDI_FP_GPFILE_CMD_READ_4 || cmd == YUDI_FP_GPFILE_CMD_READ_8) {
        char key[YUDI_FP_FTS_NAME_MAX];
        const uint32_t off = yudi_fp_get_le32(buf + 260);
        const uint32_t len = yudi_fp_get_le32(buf + 264);
        if (!yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, key)) {
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)YUDI_FP_FS_EINVAL);
            yudi_fp_put_le32(buf + 8, 0u);
            return 0;
        }
        const int idx = yudi_fp_fts_find(st, key);
        if (idx < 0) {
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)YUDI_FP_FS_ENOENT);
            yudi_fp_put_le32(buf + 8, 0u);
            return 0;
        }
        const YudiFpFtsSlot *slot = &st->slots[idx];
        /* CRITICAL: existing file at EOF (off >= slot->size) MUST return err=0, bytes_read=0. */
        uint32_t n = 0u;
        if (off < slot->size) {
            const uint32_t avail = slot->size - off;
            const uint32_t max_chunk = buf_cap - 12u;
            n = len;
            if (n > avail) n = avail;
            if (n > max_chunk) n = max_chunk;
            if (n > 0u && slot->data) memcpy(buf + 12, slot->data + off, n);
        }
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, 0u);
        yudi_fp_put_le32(buf + 8, n);
        return 0;
    }
    if (cmd == YUDI_FP_GPFILE_CMD_WRITE_1 || cmd == YUDI_FP_GPFILE_CMD_WRITE_5 || cmd == YUDI_FP_GPFILE_CMD_WRITE_9) {
        char key[YUDI_FP_FTS_NAME_MAX];
        const uint32_t off = yudi_fp_get_le32(buf + 260);
        const uint32_t len = yudi_fp_get_le32(buf + 264);
        const uint32_t flags = yudi_fp_get_le32(buf + 268);
        (void)flags;
        if (len > buf_cap - 272u || !yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, key)) {
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)YUDI_FP_FS_EINVAL);
            yudi_fp_put_le32(buf + 8, 0u);
            return 0;
        }
        /* cmnlib64 qsee_fts_write_file always passes flags=0 even on chunk 0: truncate on off==0. */
        const int trunc = (off == 0u) ? 1 : 0;
        const int rc = yudi_fp_fts_write_at(st, key, off, buf + 272, len, trunc, 1u);
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (rc == 0) ? 0u : (uint32_t)rc);
        yudi_fp_put_le32(buf + 8, (rc == 0) ? len : 0u);
        return 0;
    }
    if (cmd == YUDI_FP_GPFILE_CMD_REMOVE_2 || cmd == YUDI_FP_GPFILE_CMD_REMOVE_6 || cmd == YUDI_FP_GPFILE_CMD_REMOVE_10) {
        char key[YUDI_FP_FTS_NAME_MAX];
        int rc = YUDI_FP_FS_EINVAL;
        if (yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, key)) {
            rc = yudi_fp_fts_remove(st, key);
        }
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (rc == 0) ? 0u : (uint32_t)rc);
        return 0;
    }
    if (cmd == YUDI_FP_GPFILE_CMD_RENAME_3 || cmd == YUDI_FP_GPFILE_CMD_RENAME_7 || cmd == YUDI_FP_GPFILE_CMD_RENAME_11) {
        char old_key[YUDI_FP_FTS_NAME_MAX], new_key[YUDI_FP_FTS_NAME_MAX];
        int rc = YUDI_FP_FS_EINVAL;
        if (buf_cap >= 516u &&
            yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, old_key) &&
            yudi_fp_fts_path_to_key((const char *)(buf + 260), 256u, new_key)) {
            rc = yudi_fp_fts_rename(st, old_key, new_key);
        }
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (rc == 0) ? 0u : (uint32_t)rc);
        return 0;
    }
    yudi_fp_put_le32(buf + 0, cmd);
    yudi_fp_put_le32(buf + 4, (uint32_t)YUDI_FP_FS_EINVAL);
    return -1;
}

/* QTEE FILE_SERVICE (0x000A) in-place DMA request/response dispatcher. */
static inline int yudi_fp_fs_dispatch(YudiFpFtsStore *st, uint8_t *buf, uint32_t buf_cap)
{
    if (!st || !buf || buf_cap < 20016u) return -1;
    const uint32_t cmd = yudi_fp_get_le32(buf + 0);

    if (cmd == YUDI_FP_FS_CMD_OPEN || cmd == YUDI_FP_FS_CMD_CREAT) {
        char key[YUDI_FP_FTS_NAME_MAX];
        const uint32_t flags = (cmd == YUDI_FP_FS_CMD_CREAT)
            ? (YUDI_FP_FS_O_CREAT | YUDI_FP_FS_O_TRUNC | 1u)
            : yudi_fp_get_le32(buf + 260);
        if (!yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, key)) {
            st->last_errno = YUDI_FP_FS_EINVAL;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        int fd_slot = -1;
        for (unsigned i = 0u; i < YUDI_FP_FS_MAX_FDS; ++i) {
            if (!st->fds[i].open) { fd_slot = (int)i; break; }
        }
        if (fd_slot < 0) {
            st->last_errno = YUDI_FP_FS_EMFILE;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        int idx = yudi_fp_fts_find(st, key);
        if (idx < 0) {
            if ((flags & YUDI_FP_FS_O_CREAT) == 0u) {
                st->last_errno = YUDI_FP_FS_ENOENT;
                yudi_fp_put_le32(buf + 0, cmd);
                yudi_fp_put_le32(buf + 4, (uint32_t)-1);
                return 0;
            }
            const int wrc = yudi_fp_fts_write_at(st, key, 0u, NULL, 0u, 1, 1u);
            if (wrc != 0) {
                st->last_errno = wrc;
                yudi_fp_put_le32(buf + 0, cmd);
                yudi_fp_put_le32(buf + 4, (uint32_t)-1);
                return 0;
            }
        } else if ((flags & YUDI_FP_FS_O_TRUNC) != 0u) {
            const int wrc = yudi_fp_fts_write_at(st, key, 0u, NULL, 0u, 1, 1u);
            if (wrc != 0) {
                st->last_errno = wrc;
                yudi_fp_put_le32(buf + 0, cmd);
                yudi_fp_put_le32(buf + 4, (uint32_t)-1);
                return 0;
            }
        }
        YudiFpFsFd *f = &st->fds[fd_slot];
        memset(f, 0, sizeof(*f));
        f->open = 1u;
        f->flags = flags;
        f->pos = 0u;
        memcpy(f->key, key, strlen(key));
        st->last_errno = 0;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (uint32_t)(fd_slot + 1));
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_READ) {
        const int32_t fd = (int32_t)yudi_fp_get_le32(buf + 4);
        const uint32_t count = yudi_fp_get_le32(buf + 8);
        if (fd < 1 || (uint32_t)fd > YUDI_FP_FS_MAX_FDS || !st->fds[fd - 1].open) {
            st->last_errno = YUDI_FP_FS_EBADF;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 20004, (uint32_t)-1);
            return 0;
        }
        YudiFpFsFd *f = &st->fds[fd - 1];
        const int idx = yudi_fp_fts_find(st, f->key);
        if (idx < 0) {
            st->last_errno = YUDI_FP_FS_ENOENT;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 20004, (uint32_t)-1);
            return 0;
        }
        const YudiFpFtsSlot *slot = &st->slots[idx];
        uint32_t n = 0u;
        if (f->pos < slot->size) {
            const uint32_t avail = slot->size - f->pos;
            n = count;
            if (n > YUDI_FP_FS_MAX_IO_CHUNK) n = YUDI_FP_FS_MAX_IO_CHUNK;
            if (n > avail) n = avail;
            if (n > 0u && slot->data) memcpy(buf + 4, slot->data + f->pos, n);
            f->pos += n;
        }
        st->last_errno = 0;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 20004, n);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_WRITE) {
        const int32_t fd = (int32_t)yudi_fp_get_le32(buf + 4);
        const uint32_t count = yudi_fp_get_le32(buf + 20008);
        if (fd < 1 || (uint32_t)fd > YUDI_FP_FS_MAX_FDS || !st->fds[fd - 1].open) {
            st->last_errno = YUDI_FP_FS_EBADF;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        if (count > YUDI_FP_FS_MAX_IO_CHUNK) {
            st->last_errno = YUDI_FP_FS_EINVAL;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        YudiFpFsFd *f = &st->fds[fd - 1];
        const int idx = yudi_fp_fts_find(st, f->key);
        if (idx < 0) {
            st->last_errno = YUDI_FP_FS_ENOENT;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        uint32_t off = (f->flags & YUDI_FP_FS_O_APPEND) ? st->slots[idx].size : f->pos;
        const int wrc = yudi_fp_fts_write_at(st, f->key, off, buf + 8, count, 0, 1u);
        if (wrc != 0) {
            st->last_errno = wrc;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        f->pos = off + count;
        st->last_errno = 0;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, count);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_CLOSE) {
        const int32_t fd = (int32_t)yudi_fp_get_le32(buf + 4);
        if (fd < 1 || (uint32_t)fd > YUDI_FP_FS_MAX_FDS || !st->fds[fd - 1].open) {
            st->last_errno = YUDI_FP_FS_EBADF;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        memset(&st->fds[fd - 1], 0, sizeof(st->fds[fd - 1]));
        st->last_errno = 0;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, 0u);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_LSEEK) {
        const int32_t fd = (int32_t)yudi_fp_get_le32(buf + 4);
        const int32_t offset = (int32_t)yudi_fp_get_le32(buf + 8);
        const int32_t whence = (int32_t)yudi_fp_get_le32(buf + 12);
        if (fd < 1 || (uint32_t)fd > YUDI_FP_FS_MAX_FDS || !st->fds[fd - 1].open) {
            st->last_errno = YUDI_FP_FS_EBADF;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        YudiFpFsFd *f = &st->fds[fd - 1];
        const int idx = yudi_fp_fts_find(st, f->key);
        if (idx < 0) {
            st->last_errno = YUDI_FP_FS_ENOENT;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        int64_t base = 0;
        if (whence == YUDI_FP_FS_SEEK_SET) base = 0;
        else if (whence == YUDI_FP_FS_SEEK_CUR) base = (int64_t)f->pos;
        else if (whence == YUDI_FP_FS_SEEK_END) base = (int64_t)st->slots[idx].size;
        else {
            st->last_errno = YUDI_FP_FS_EINVAL;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        const int64_t next = base + (int64_t)offset;
        if (next < 0 || next > (int64_t)YUDI_FP_FTS_MAX_FILE_BYTES) {
            st->last_errno = YUDI_FP_FS_EINVAL;
            yudi_fp_put_le32(buf + 0, cmd);
            yudi_fp_put_le32(buf + 4, (uint32_t)-1);
            return 0;
        }
        f->pos = (uint32_t)next;
        st->last_errno = 0;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, f->pos);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_UNLINK || cmd == YUDI_FP_FS_CMD_REMOVE) {
        char key[YUDI_FP_FTS_NAME_MAX];
        int rc = YUDI_FP_FS_EINVAL;
        if (yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, key)) {
            rc = yudi_fp_fts_remove(st, key);
        }
        st->last_errno = rc;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (rc == 0) ? 0u : (uint32_t)-1);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_RMDIR || cmd == YUDI_FP_FS_CMD_MKDIR || cmd == YUDI_FP_FS_CMD_TESTDIR) {
        const int ok = yudi_fp_fts_dir_path_valid((const char *)(buf + 4), 256u);
        st->last_errno = ok ? 0 : YUDI_FP_FS_EINVAL;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, ok ? 0u : (uint32_t)-1);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_FSYNC) {
        const int32_t fd = (int32_t)yudi_fp_get_le32(buf + 4);
        const int ok = (fd >= 1 && (uint32_t)fd <= YUDI_FP_FS_MAX_FDS && st->fds[fd - 1].open);
        st->last_errno = ok ? 0 : YUDI_FP_FS_EBADF;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, ok ? 0u : (uint32_t)-1);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_FRENAME) {
        char old_key[YUDI_FP_FTS_NAME_MAX], new_key[YUDI_FP_FTS_NAME_MAX];
        int rc = YUDI_FP_FS_EINVAL;
        if (yudi_fp_fts_path_to_key((const char *)(buf + 4), 256u, old_key) &&
            yudi_fp_fts_path_to_key((const char *)(buf + 260), 256u, new_key)) {
            rc = yudi_fp_fts_rename(st, old_key, new_key);
        }
        st->last_errno = rc;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (rc == 0) ? 0u : (uint32_t)-1);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_FREE_SIZE) {
        const int ok = yudi_fp_fts_dir_path_valid((const char *)(buf + 4), 256u);
        const uint64_t avail = ok
            ? ((st->total_bytes < YUDI_FP_FTS_MAX_TOTAL_BYTES)
                   ? (uint64_t)(YUDI_FP_FTS_MAX_TOTAL_BYTES - st->total_bytes) : 0ULL)
            : 0ULL;
        st->last_errno = ok ? 0 : YUDI_FP_FS_EINVAL;
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le64(buf + 4, avail);
        yudi_fp_put_le32(buf + 12, ok ? 0u : (uint32_t)-1);
        return 0;
    }
    if (cmd == YUDI_FP_FS_CMD_GET_ERRNO) {
        yudi_fp_put_le32(buf + 0, cmd);
        yudi_fp_put_le32(buf + 4, (uint32_t)st->last_errno);
        return 0;
    }
    st->last_errno = YUDI_FP_FS_EINVAL;
    yudi_fp_put_le32(buf + 0, cmd);
    yudi_fp_put_le32(buf + 4, (uint32_t)-1);
    return -1;
}

static inline int yudi_fp_ctl_parse_req(const uint8_t *hdr, size_t frame_len,
                                        uint32_t max_cmd_bytes, uint32_t *payload_len_out)
{
    if (!hdr || !payload_len_out || frame_len < YUDI_FP_CTL_REQ_HDR_BYTES) return -1;
    const uint32_t payload_len = yudi_fp_get_le32(hdr);
    if (payload_len < YUDI_FP_CTL_MIN_CMD_BYTES || payload_len > max_cmd_bytes) return -1;
    if (frame_len - YUDI_FP_CTL_REQ_HDR_BYTES != (size_t)payload_len) return -1;
    *payload_len_out = payload_len;
    return 0;
}

static inline void yudi_fp_ctl_pack_rsp_hdr(uint8_t out[YUDI_FP_CTL_RSP_HDR_BYTES],
                                            int32_t ta_status, uint32_t payload_len)
{
    yudi_fp_put_le32(out + 0, (uint32_t)ta_status);
    yudi_fp_put_le32(out + 4, payload_len);
}

/* Overflow-safe validator for < 4 GiB UEFI DXE Heap Goodix qseeCmd mapping slot. */
static inline int yudi_fp_low_cmd_dma_valid(uint64_t slot_pa, uint64_t map_bytes)
{
    const uint64_t slot_end = YUDI_FP_QSEE_CMD_LOW_PA + (uint64_t)YUDI_FP_QSEE_CMD_LOW_MAX_BYTES;
    if (map_bytes == 0ULL || map_bytes > (uint64_t)YUDI_FP_QSEE_CMD_LOW_MAX_BYTES) return 0;
    if ((slot_pa & (YUDI_FP_PAGE_ALIGN_16K - 1ULL)) != 0ULL) return 0;
    if ((map_bytes & (YUDI_FP_PAGE_ALIGN_16K - 1ULL)) != 0ULL) return 0;
    if (slot_pa < YUDI_FP_QSEE_CMD_LOW_PA) return 0;
    if (slot_pa > YUDI_FP_DXE_HEAP_END_PA || map_bytes > YUDI_FP_DXE_HEAP_END_PA - slot_pa) return 0;
    if (slot_pa > YUDI_GF_QSEE_DMA_MAX_PA || map_bytes > YUDI_GF_QSEE_DMA_MAX_PA - slot_pa) return 0;
    if (slot_pa > slot_end || map_bytes > slot_end - slot_pa) return 0;
    return 1;
}

/* Overflow-safe validator for 16K-aligned TZ diagnostic log MMIO span. */
static inline int yudi_fp_tz_log_span_valid(uint64_t map_base, uint64_t map_bytes,
                                            uint64_t reg_pa, uint64_t reg_bytes)
{
    if (map_bytes == 0ULL || reg_bytes == 0ULL) return 0;
    if ((map_base & (YUDI_FP_PAGE_ALIGN_16K - 1ULL)) != 0ULL) return 0;
    if ((map_bytes & (YUDI_FP_PAGE_ALIGN_16K - 1ULL)) != 0ULL) return 0;
    if (map_bytes > UINT64_MAX - map_base) return 0;
    if (reg_bytes > UINT64_MAX - reg_pa) return 0;
    if (reg_pa < map_base) return 0;
    if (reg_pa - map_base > map_bytes) return 0;
    if (reg_bytes > map_bytes - (reg_pa - map_base)) return 0;
    return 1;
}

/* Extract and sanitize the newest tail from a QCOM TZ diagnostic log ring buffer.
 * Supports V9.2+ (32-bit wrap/offset) and legacy (< V9.2, 16-bit offset/wrap).
 * Pure C11, zero allocation, always NUL-terminates out when out && out_cap > 0. */
static inline size_t yudi_fp_extract_tz_log_tail(const uint8_t *raw, size_t raw_len,
                                                 char *out, size_t out_cap)
{
    if (out && out_cap > 0u) out[0] = '\0';
    if (!raw || !out || out_cap <= 1u || raw_len < 0x30u) return 0u;
    if (yudi_fp_get_le32(raw + 0x00u) != YUDI_FP_TZ_DIAG_MAGIC) return 0u;

    const uint32_t ver = yudi_fp_get_le32(raw + 0x04u);
    const uint32_t ring_off = yudi_fp_get_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_OFF);
    const uint32_t ring_len = yudi_fp_get_le32(raw + YUDI_FP_TZ_DIAG_OFF_RING_LEN);
    uint32_t wrap = 0u, offset = 0u;

    if (ver >= YUDI_FP_TZ_DIAG_VER_V9_2) {
        if (ring_off < 0x28u + 8u || ring_len == 0u ||
            ring_off > raw_len || ring_len > raw_len - ring_off)
            return 0u;
        wrap = yudi_fp_get_le32(raw + ring_off - 8u);
        offset = yudi_fp_get_le32(raw + ring_off - 4u);
    } else {
        if (ring_off < 0x28u + 4u || ring_len == 0u ||
            ring_off > raw_len || ring_len > raw_len - ring_off)
            return 0u;
        offset = yudi_fp_get_le16(raw + ring_off - 4u);
        wrap = yudi_fp_get_le16(raw + ring_off - 2u);
    }
    if (offset > ring_len) return 0u;

    const uint8_t *ring = raw + ring_off;
    const uint32_t total_raw = (wrap != 0u) ? ring_len : offset;
    if (total_raw == 0u) return 0u;

    /* Pass 1: count sanitized bytes up to the last printable ASCII character. */
    size_t san_count = 0u;
    size_t san_trim_end = 0u;
    int last_was_nl = 1;
    for (uint32_t i = 0u; i < total_raw; ++i) {
        const uint32_t pos = (wrap != 0u)
            ? ((i < ring_len - offset) ? (offset + i) : (i - (ring_len - offset)))
            : i;
        const uint8_t c = ring[pos];
        if (c >= 0x20u && c <= 0x7eu) {
            san_count++;
            san_trim_end = san_count;
            last_was_nl = 0;
        } else if (c == '\n' && !last_was_nl) {
            san_count++;
            last_was_nl = 1;
        }
    }
    if (san_trim_end == 0u) return 0u;

    const size_t max_out = out_cap - 1u;
    const size_t skip = (san_trim_end > max_out) ? (san_trim_end - max_out) : 0u;

    /* Pass 2: emit chronological tail [skip .. san_trim_end). */
    size_t idx = 0u;
    size_t written = 0u;
    last_was_nl = 1;
    for (uint32_t i = 0u; i < total_raw && idx < san_trim_end; ++i) {
        const uint32_t pos = (wrap != 0u)
            ? ((i < ring_len - offset) ? (offset + i) : (i - (ring_len - offset)))
            : i;
        const uint8_t c = ring[pos];
        char emit = '\0';
        if (c >= 0x20u && c <= 0x7eu) {
            emit = (char)c;
            last_was_nl = 0;
        } else if (c == '\n' && !last_was_nl) {
            emit = '\n';
            last_was_nl = 1;
        } else {
            continue;
        }
        if (idx >= skip && written < max_out) {
            if (!(written == 0u && emit == '\n')) {
                out[written++] = emit;
            }
        }
        idx++;
    }
    while (written > 0u && out[written - 1u] == '\n') written--;
    out[written] = '\0';
    return written;
}

/* Return byte offset into `tail` (length `tail_len`) of the newest <= max_lines lines. */
static inline size_t yudi_fp_tz_log_tail_last_lines(const char *tail, size_t tail_len, unsigned max_lines)
{
    if (!tail || tail_len == 0u || max_lines == 0u) return tail_len;
    unsigned lines = 1u;
    for (size_t i = tail_len; i > 0u; --i) {
        if (tail[i - 1u] == '\n') {
            if (lines >= max_lines) return i;
            lines++;
        }
    }
    return 0u;
}

/* Registered TZ SHM length when log_level == 0: ((payload_len + 111) & ~63u). */
static inline uint32_t yudi_gf_shm_reg_len(uint32_t payload_len)
{
    if (payload_len > 0xffff0000u) return 0xffffffffu;
    return (payload_len + 111u) & ~63u;
}

/* Pack outer 128-byte QSEECOM request for gfyudi tz_app_cmd_handler (@ 0x4b0c0).
 * Strictly enforces < 4 GiB 4K-aligned buf_paddr and SHM capacity bounds.
 * Returns 1 on success, 0 on invalid/unsafe input. */
static inline int yudi_gf_pack_qsee_req(uint8_t dst[YUDI_GF_QSEE_REQ_BYTES],
                                        uint64_t buf_paddr, uint32_t dma_cap,
                                        uint32_t token, uint32_t target_id,
                                        uint64_t base_time_ms, uint32_t cmd_id,
                                        uint32_t payload_len)
{
    if (!dst) return 0;
    if (buf_paddr == 0u || buf_paddr >= YUDI_GF_QSEE_DMA_MAX_PA || (buf_paddr & 0xfffULL) != 0u)
        return 0;
    if (dma_cap == 0u || (uint64_t)dma_cap > YUDI_GF_QSEE_DMA_MAX_PA - buf_paddr)
        return 0;
    if (target_id < YUDI_GF_TARGET_MAIN || target_id > YUDI_GF_TARGET_TEST) return 0;
    if ((target_id == YUDI_GF_TARGET_MAIN || target_id == YUDI_GF_TARGET_TEST) &&
        payload_len < YUDI_GF_CMD_HDR_BYTES)
        return 0;
    if (payload_len == 0u || payload_len > YUDI_FP_CTL_MAX_CMD_BYTES) return 0;
    const uint32_t reg_len = yudi_gf_shm_reg_len(payload_len);
    if (reg_len > dma_cap || (uint64_t)reg_len > YUDI_GF_QSEE_DMA_MAX_PA - buf_paddr) return 0;

    memset(dst, 0, YUDI_GF_QSEE_REQ_BYTES);
    yudi_fp_put_le32(dst + 0, (uint32_t)buf_paddr);
    yudi_fp_put_le32(dst + 8, token);
    yudi_fp_put_le32(dst + 12, target_id);
    yudi_fp_put_le64(dst + 16, base_time_ms);
    yudi_fp_put_le32(dst + 24, 0u); /* log_level = 0 */
    yudi_fp_put_le32(dst + 32, cmd_id);
    yudi_fp_put_le32(dst + 36, payload_len);
    return 1;
}

/* Unpack outer 64-byte QSEECOM response from gfyudi tz_app_cmd_handler.
 * Returns 0 ONLY when transport_status == 0; fails closed (-1) otherwise. */
static inline int yudi_gf_unpack_qsee_rsp(const uint8_t src[YUDI_GF_QSEE_RSP_BYTES],
                                          int32_t *ta_result, int32_t *transport_status)
{
    if (!src) return -1;
    const int32_t tres = (int32_t)yudi_fp_get_le32(src + 0);
    const int32_t tstat = (int32_t)yudi_fp_get_le32(src + 4);
    if (ta_result) *ta_result = tres;
    if (transport_status) *transport_status = tstat;
    return (tstat == 0) ? 0 : -1;
}

/* ---- Goodix gfyudi inner payload packers & parsers (all disassembly-verified) ---- */

static inline uint8_t yudi_gf_hdr_reset_flag(const uint8_t *buf, size_t len)
{
    return (buf && len >= YUDI_GF_CMD_HDR_BYTES) ? buf[0] : 0u;
}

static inline int32_t yudi_gf_hdr_result(const uint8_t *buf, size_t len)
{
    return (buf && len >= YUDI_GF_CMD_HDR_BYTES) ? (int32_t)yudi_fp_get_le32(buf + 12) : -1;
}

static inline uint32_t yudi_gf_pack_detect_sensor(uint8_t *buf, size_t cap, uint8_t flag)
{
    if (!buf || cap < YUDI_GF_LEN_DETECT_SENSOR) return 0u;
    memset(buf, 0, YUDI_GF_LEN_DETECT_SENSOR);
    buf[YUDI_GF_DETECT_FLAG_OFF] = flag;
    return YUDI_GF_LEN_DETECT_SENSOR;
}

static inline uint32_t yudi_gf_pack_test_set_config(uint8_t *buf, size_t cap,
                                                    const uint8_t cfg[YUDI_GF_CFG_BYTES])
{
    if (!buf || !cfg || cap < YUDI_GF_LEN_TEST_SET_CONFIG) return 0u;
    memset(buf, 0, YUDI_GF_LEN_TEST_SET_CONFIG);
    memcpy(buf + YUDI_GF_CFG_OFFSET, cfg, YUDI_GF_CFG_BYTES);
    return YUDI_GF_LEN_TEST_SET_CONFIG;
}

static inline uint32_t yudi_gf_pack_set_active_group(uint8_t *buf, size_t cap,
                                                     uint32_t group_id, const char *store_path)
{
    if (!buf || cap < YUDI_GF_LEN_SET_ACTIVE_GROUP) return 0u;
    memset(buf, 0, YUDI_GF_LEN_SET_ACTIVE_GROUP);
    yudi_fp_put_le32(buf + 96, group_id);
    const char *p = (store_path && store_path[0]) ? store_path : YUDI_GF_STORE_PATH_DEFAULT;
    size_t n = strlen(p);
    if (n >= 256u) n = 255u;
    memcpy(buf + 100, p, n);
    buf[100 + n] = '\0';
    return YUDI_GF_LEN_SET_ACTIVE_GROUP;
}

static inline uint32_t yudi_gf_pack_enroll(uint8_t *buf, size_t cap, uint32_t group_id,
                                           uint8_t system_type, const uint8_t *hat69)
{
    if (!buf || cap < YUDI_GF_LEN_ENROLL) return 0u;
    memset(buf, 0, YUDI_GF_LEN_ENROLL);
    yudi_fp_put_le32(buf + 96, group_id);
    buf[104] = system_type;
    if (hat69) memcpy(buf + 105, hat69, YUDI_GF_HAT_BYTES);
    return YUDI_GF_LEN_ENROLL;
}

static inline uint32_t yudi_gf_pack_authenticate(uint8_t *buf, size_t cap, uint32_t group_id,
                                                 uint64_t operation_id, int32_t screen_on_flag)
{
    if (!buf || cap < YUDI_GF_LEN_AUTHENTICATE) return 0u;
    memset(buf, 0, YUDI_GF_LEN_AUTHENTICATE);
    yudi_fp_put_le32(buf + 96, group_id);
    yudi_fp_put_le64(buf + 104, operation_id);
    yudi_fp_put_le32(buf + 112, (uint32_t)screen_on_flag);
    return YUDI_GF_LEN_AUTHENTICATE;
}

static inline uint32_t yudi_gf_pack_authenticate_finish(uint8_t *buf, size_t cap,
                                                        uint32_t group_id, uint32_t finger_id)
{
    if (!buf || cap < YUDI_GF_LEN_AUTHENTICATE_FINISH) return 0u;
    memset(buf, 0, YUDI_GF_LEN_AUTHENTICATE_FINISH);
    yudi_fp_put_le32(buf + YUDI_GF_AUTH_FIN_OFF_GROUP_ID, group_id);
    yudi_fp_put_le32(buf + YUDI_GF_AUTH_FIN_OFF_FINGER_ID, finger_id);
    return YUDI_GF_LEN_AUTHENTICATE_FINISH;
}

static inline uint8_t yudi_gf_auth_finish_save_flag(const uint8_t *buf, size_t len)
{
    return (buf && len >= YUDI_GF_LEN_AUTHENTICATE_FINISH)
        ? buf[YUDI_GF_AUTH_FIN_OFF_SAVE_FLAG] : 0u;
}

static inline int yudi_gf_err_is_retryable(int32_t rc)
{
    return (rc == YUDI_GF_ERR_MATCH_FAIL_AND_RETRY ||
            rc == YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY ||
            rc == YUDI_GF_ERR_CRC_FAIL_AND_RETRY) ? 1 : 0;
}

static inline int yudi_gf_err_is_auth_capture_noise(int32_t rc, uint8_t too_fast, uint8_t mistake)
{
    if (too_fast || mistake) return 1;
    return (rc == YUDI_GF_ERR_ACQUIRED_PARTIAL ||
            rc == YUDI_GF_ERR_INVALID_FINGER_PRESS ||
            rc == YUDI_GF_ERR_TOO_FAST ||
            rc == YUDI_GF_ERR_ALGO_PALM_DETECT) ? 1 : 0;
}

static inline int yudi_gf_err_is_auth_miss(int32_t rc)
{
    return (rc == YUDI_GF_ERR_NOT_MATCH || rc == YUDI_GF_ERR_ALGO_FAKE) ? 1 : 0;
}

static inline int32_t yudi_gf_enroll_err_to_bk_status(int32_t rc, uint8_t too_fast, uint8_t mistake)
{
    if (rc == YUDI_GF_ERR_TOO_FAST || too_fast != 0u) return -16;
    if (rc == YUDI_GF_ERR_INVALID_FINGER_PRESS ||
        rc == YUDI_GF_ERR_INVALID_PRESS_TOO_MUCH ||
        rc == YUDI_GF_ERR_ALGO_PALM_DETECT ||
        mistake != 0u) return -2;
    if (rc == YUDI_GF_ERR_ACQUIRED_PARTIAL ||
        rc == YUDI_GF_ERR_DUPLICATE_FINGER ||
        rc == YUDI_GF_ERR_DUPLICATE_AREA ||
        rc == YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY ||
        rc == YUDI_GF_ERR_CRC_FAIL_AND_RETRY) return -1;
    if (rc == 0) return 0;
    return -99;
}

static inline uint32_t yudi_gf_pack_save(uint8_t *buf, size_t cap, uint32_t group_id,
                                         uint32_t finger_id)
{
    if (!buf || cap < YUDI_GF_LEN_SAVE) return 0u;
    memset(buf, 0, YUDI_GF_LEN_SAVE);
    yudi_fp_put_le32(buf + 96, group_id);
    yudi_fp_put_le32(buf + 100, finger_id);
    return YUDI_GF_LEN_SAVE;
}

static inline uint32_t yudi_gf_pack_remove(uint8_t *buf, size_t cap, uint32_t group_id,
                                           uint32_t finger_id)
{
    if (!buf || cap < YUDI_GF_LEN_REMOVE) return 0u;
    memset(buf, 0, YUDI_GF_LEN_REMOVE);
    yudi_fp_put_le32(buf + 96, group_id);
    yudi_fp_put_le32(buf + 100, finger_id);
    return YUDI_GF_LEN_REMOVE;
}

static inline uint32_t yudi_gf_pack_irq_init(uint8_t *buf, size_t cap, uint32_t step)
{
    if (!buf || cap < YUDI_GF_LEN_IRQ) return 0u;
    memset(buf, 0, YUDI_GF_LEN_IRQ);
    yudi_fp_put_le32(buf + YUDI_GF_IRQ_OFF_STEP, step);
    return YUDI_GF_LEN_IRQ;
}

typedef struct {
    uint32_t irq_type;
    uint32_t operation;
    int32_t mode;
    uint8_t too_fast;
    uint8_t mistake_touch;
    uint32_t group_id;
    uint32_t finger_id;
    uint16_t samples_remaining;
    uint32_t duplicate_fid;
    uint8_t update_stitch_flag;
    uint32_t spi_speed;
    uint32_t irq_step;
} YudiGfIrqView;

static inline int yudi_gf_parse_irq(const uint8_t *buf, size_t len, YudiGfIrqView *out)
{
    if (!buf || !out || len < YUDI_GF_LEN_IRQ) return -1;
    out->irq_type = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_TYPE);
    out->operation = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_OPERATION);
    out->mode = (int32_t)yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_MODE);
    out->too_fast = buf[YUDI_GF_IRQ_OFF_TOO_FAST];
    out->mistake_touch = buf[YUDI_GF_IRQ_OFF_MISTAKE];
    out->group_id = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_GROUP_ID);
    out->finger_id = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_FINGER_ID);
    out->samples_remaining = yudi_fp_get_le16(buf + YUDI_GF_IRQ_OFF_SAMPLES_REM);
    out->duplicate_fid = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_DUP_FID);
    out->update_stitch_flag = buf[YUDI_GF_IRQ_OFF_UPDATE_STITCH];
    out->spi_speed = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_SPI_SPEED);
    out->irq_step = yudi_fp_get_le32(buf + YUDI_GF_IRQ_OFF_STEP);
    return 0;
}

static inline int yudi_gf_parse_enumerate(const uint8_t *buf, size_t len,
                                          uint32_t gids[YUDI_GF_MAX_ENUM_FINGERS],
                                          uint32_t fids[YUDI_GF_MAX_ENUM_FINGERS],
                                          uint32_t *count_out)
{
    if (!buf || !count_out || len < YUDI_GF_LEN_ENUMERATE) return -1;
    uint32_t cnt = yudi_fp_get_le32(buf + 96);
    if (cnt > YUDI_GF_MAX_ENUM_FINGERS) cnt = YUDI_GF_MAX_ENUM_FINGERS;
    for (uint32_t i = 0; i < cnt; ++i) {
        if (gids) gids[i] = yudi_fp_get_le32(buf + 100 + i * 4u);
        if (fids) fids[i] = yudi_fp_get_le32(buf + 140 + i * 4u);
    }
    *count_out = cnt;
    return 0;
}

/* Extract printable TA version string (e.g. "V00.04.06.26") from GF_CMD_GET_DEV_INFO output. */
static inline void yudi_gf_extract_dev_info_ver(const uint8_t *buf, size_t len,
                                                char *out, size_t cap)
{
    if (!out || cap == 0) return;
    out[0] = '\0';
    if (!buf || len < 16u) return;
    const size_t scan = len < 5496u ? len : 5496u;
    for (size_t i = 0; i + 6u <= scan; ++i) {
        if (buf[i] == 'V' && buf[i + 1] >= '0' && buf[i + 1] <= '9' &&
            buf[i + 2] >= '0' && buf[i + 2] <= '9' && buf[i + 3] == '.') {
            size_t j = 0;
            while (i + j < scan && j + 1u < cap) {
                const uint8_t c = buf[i + j];
                if (c < 0x20u || c > 0x7eu) break;
                out[j++] = (char)c;
            }
            out[j] = '\0';
            return;
        }
    }
}

/* Constant-time ACM match token verification + strict TTL check (<= YUDI_FP_ACM_TTL_MS). */
static inline int yudi_fp_acm_token_valid(uint32_t ta_ready, uint32_t valid,
                                          uint64_t stored_ms, uint64_t now_ms,
                                          const uint8_t *stored_ctx, uint32_t stored_len,
                                          const uint8_t *req_ctx, size_t req_len)
{
    if (!ta_ready || !valid || !stored_ctx || !req_ctx) return 0;
    if (stored_len == 0u || stored_len > 256u || req_len != (size_t)stored_len) return 0;
    if (now_ms < stored_ms || (now_ms - stored_ms) > YUDI_FP_ACM_TTL_MS) return 0;
    uint8_t diff = 0u;
    for (uint32_t i = 0; i < stored_len; ++i) diff |= (uint8_t)(stored_ctx[i] ^ req_ctx[i]);
    return diff == 0u ? 1 : 0;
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
    out->qsee_res = st->qsee_res;
    out->qsee_ta_obj = st->qsee_ta_obj;
    out->qsee_fw_bytes = st->qsee_fw_bytes;
    out->ta_ver_rc = st->ta_ready ? st->ta_ver_rc : YUDI_FP_TA_STATUS_BLOCKED;
    out->ta_sensor_rc = st->ta_ready ? st->ta_sensor_rc : YUDI_FP_TA_STATUS_BLOCKED;
    out->cmd_buf_bytes = st->cmd_buf_bytes ? st->cmd_buf_bytes : YUDI_FP_CTL_MAX_CMD_BYTES;
    out->reserved = st->ta_ready;
    if (st->ta_ver[0] != '\0') {
        size_t n = strlen(st->ta_ver);
        if (n >= sizeof(out->ta_ver)) n = sizeof(out->ta_ver) - 1u;
        memcpy(out->ta_ver, st->ta_ver, n);
        out->ta_ver[n] = '\0';
    } else {
        memcpy(out->ta_ver, "goodix-ta-blocked", 18);
    }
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
    const char *ver = st->ta_ver[0] ? st->ta_ver : "none";
    const char *spi = st->ta_ready ? "tz-qsee" : "tz-blocked";
    return snprintf(buf, cap,
                    "sensor=goodix rail=%s(%umV) rst=%u irq=%u stage=%d powered=%u resets=%u irq_lvl=%u edges=%u err=%u qsee=%d qerr=%d qres=0x%x ta_ready=%u fw=%u ver=%s spi=%s",
                    YUDI_FP_SUPPLY_NAME, YUDI_FP_SUPPLY_MV, YUDI_FP_GPIO_RESET, YUDI_FP_GPIO_IRQ,
                    st->stage, st->powered, st->reset_count, st->irq_level, st->irq_edges,
                    st->last_error, st->qsee_stage, st->qsee_err, st->qsee_res, st->ta_ready,
                    st->qsee_fw_bytes, ver, spi);
}

/* NativeTouchID / yudi-biometricd still include ShengFingerprint.h names for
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

/* AppleCredentialManager (com.apple.driver.AppleCredentialManager) BIOMETRY_MATCHED constants. */
#define YUDI_FP_ACM_CRED_TYPE_BIOMETRY_MATCHED 3u
#define YUDI_FP_ACM_BIO_FLAG_TOUCHID           0x04u
#define YUDI_FP_ACM_SCOPE_CONTEXT              1u
#define YUDI_FP_ACM_PROP_KEYBAG_UUID           0x0064u
#define YUDI_FP_ACM_PROP_BIO_FLAGS             0x0065u
#define YUDI_FP_ACM_PROP_BIO_IDENTITY_UUID     0x012Cu
#define YUDI_FP_ACM_PROP_BIO_DB_HASH           0x012Du
#define YUDI_FP_ACM_PROP_BIO_CATACOMB_UUID     0x012Eu
#define YUDI_FP_ACM_PROP_BIO_USER_ID           0x0131u

typedef YudiFpCtlStatus ShengFpCtlStatus;

static inline void sheng_fp_put_le32(uint8_t *dst, uint32_t v) { yudi_fp_put_le32(dst, v); }
static inline uint32_t sheng_fp_get_le32(const uint8_t *src) { return yudi_fp_get_le32(src); }

#endif /* YUDI_FINGERPRINT_H */
