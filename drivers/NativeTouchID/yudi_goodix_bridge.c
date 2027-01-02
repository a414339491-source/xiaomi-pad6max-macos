/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Real Goodix gfyudi QSEE TA userspace bridge for Xiaomi Pad 6 Max 14 (yudi).
 * Speaks the NativeTouchID sheng_fpc_* API over the privileged
 * org.unixnu.fingerprint kernel control socket.
 *
 * Security invariants:
 *   - IRQ edges alone never become a match; every match requires a verified
 *     GF_CMD_IRQ / GF_CMD_AUTHENTICATE response passing yudi_fp_match_accepted().
 *   - Zero vendor firmware binaries are embedded here; the kernel loads
 *     modem:gfyudi live from UFS modem_a.
 *   - Encrypted FTS templates are synced to /private/var/db/unixnu_goodix_fts/. */
#include "sheng_fpc_bridge.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/kern_control.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sys_domain.h>
#include <time.h>
#include <unistd.h>

#include "FingerprintPolicy.h"
#include "YudiFingerprint.h"

#ifndef YUDI_GF_FTS_DIR
#define YUDI_GF_FTS_DIR       "/private/var/db/unixnu_goodix_fts"
#endif
#define YUDI_GF_GROUP_ID      1u
#define YUDI_GF_IRQ_MAX_STEPS 16u

#ifdef YUDI_GF_BRIDGE_MOCK_IO
/* Host test mock hooks for end-to-end protocol verification without kernel socket. */
extern int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len);
extern int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len);
extern ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags);
extern ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags);
#define GF_GETSOCKOPT yudi_gf_mock_getsockopt
#define GF_SETSOCKOPT yudi_gf_mock_setsockopt
#define GF_SEND       yudi_gf_mock_send
#define GF_RECV       yudi_gf_mock_recv
#else
#define GF_GETSOCKOPT getsockopt
#define GF_SETSOCKOPT setsockopt
#define GF_SEND       send
#define GF_RECV       recv
#endif

typedef struct {
    int initialized;
    uint32_t single_pass_irq;
    uint16_t enroll_min_templates;
    uint8_t auth_token_verify_flag;
    uint32_t active_op; /* 0=idle, 1=enroll, 2=auth */
    uint32_t op_gen;
    uint32_t pending_enroll_fid;
    uint16_t pending_enroll_rem;
    int has_enroll_irq;
    int32_t last_enroll_ta_res;
    uint8_t last_enroll_too_fast;
    uint8_t last_enroll_mistake;
    int has_auth_irq;
    uint32_t last_auth_fid;
    int32_t last_auth_ta_res;
    uint8_t last_auth_stitch;
    uint8_t auth_needs_rearm;
    uint8_t auth_rearm_cancel;
    uint8_t finger_down;
    uint64_t finger_down_ms;
    uint32_t last_seen_edges;
    uint32_t boot_reset_count;
    uint32_t token_seq;
    uint8_t *irq_buf;
} yudi_gf_ctx;

#ifdef YUDI_GF_BRIDGE_MOCK_IO
#define BLOG(fmt, ...) ((void)0)
#else
#include <os/log.h>
static os_log_t g_gf_oslog;
static pthread_once_t g_gf_oslog_once = PTHREAD_ONCE_INIT;
static void yudi_gf_oslog_init(void)
{
    g_gf_oslog = os_log_create("org.unixnu.sheng.touchid", "bridge");
}
static os_log_t yudi_gf_log(void)
{
    pthread_once(&g_gf_oslog_once, yudi_gf_oslog_init);
    return g_gf_oslog;
}
#define BLOG(fmt, ...) os_log(yudi_gf_log(), fmt, ##__VA_ARGS__)
#endif

static yudi_gf_ctx g_gf;
static pthread_mutex_t g_gf_cmd_mu = PTHREAD_MUTEX_INITIALIZER;

#ifdef YUDI_GF_BRIDGE_MOCK_CLOCK
extern uint64_t yudi_gf_mock_now_ms(void);
static uint64_t yudi_gf_now_ms(void) { return yudi_gf_mock_now_ms(); }
#else
static uint64_t yudi_gf_now_ms(void)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000u + (uint64_t)now.tv_nsec / 1000000u;
}
#endif

static uint64_t yudi_fp_monotonic_ms(void)
{
    return yudi_gf_now_ms();
}

static int yudi_fp_get_status(int fd, YudiFpCtlStatus *st)
{
    if (fd < 0 || !st) return -1;
    socklen_t len = sizeof(*st);
    memset(st, 0, sizeof(*st));
    return GF_GETSOCKOPT(fd, SYSPROTO_CONTROL, YUDI_FP_CTL_GET_STATUS, st, &len);
}

static int yudi_gf_ensure_irq_buf(void)
{
    if (!g_gf.irq_buf) {
        g_gf.irq_buf = (uint8_t *)calloc(1u, YUDI_GF_LEN_IRQ);
        if (!g_gf.irq_buf) return -1;
    }
    return 0;
}

static int yudi_gf_send_cmd(sheng_fpc_client *c, uint32_t target_id, uint32_t cmd_id,
                            uint8_t *payload, uint32_t payload_len, int32_t *ta_res_out)
{
    if (ta_res_out) *ta_res_out = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0 || !payload || payload_len < YUDI_FP_CTL_MIN_CMD_BYTES ||
        payload_len > YUDI_FP_CTL_MAX_CMD_BYTES)
        return -1;

    const size_t req_len = YUDI_FP_CTL_REQ_HDR_BYTES + (size_t)payload_len;
    const size_t rsp_len = YUDI_FP_CTL_RSP_HDR_BYTES + (size_t)payload_len;
    uint8_t *frame = (uint8_t *)malloc(rsp_len);
    if (!frame) return -1;
    yudi_fp_put_le32(frame, payload_len);
    memcpy(frame + YUDI_FP_CTL_REQ_HDR_BYTES, payload, payload_len);

    /* Serialize SET_CMD + send + recv on shared c->fd (prevents concurrent
     * sheng_fpc_cancel() on XPC thread from interleaving with _hwQueue). */
    pthread_mutex_lock(&g_gf_cmd_mu);
    YudiFpCtlCmdMeta meta;
    memset(&meta, 0, sizeof(meta));
    meta.cmd_id = cmd_id;
    meta.target_id = target_id;
    meta.token = ++g_gf.token_seq;
    if (GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_SET_CMD, &meta, sizeof(meta)) != 0) {
        g_gf.initialized = 0;
        c->ready = 0;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        free(frame);
        return -1;
    }

    const ssize_t sent = GF_SEND(c->fd, frame, req_len, 0);
    if (sent != (ssize_t)req_len) {
        g_gf.initialized = 0;
        c->ready = 0;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        free(frame);
        return -1;
    }
    const ssize_t got = GF_RECV(c->fd, frame, rsp_len, 0);
    if (got < (ssize_t)YUDI_FP_CTL_RSP_HDR_BYTES ||
        (size_t)got != rsp_len) {
        g_gf.initialized = 0;
        c->ready = 0;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        free(frame);
        return -1;
    }
    const int32_t ta_status = (int32_t)yudi_fp_get_le32(frame + 0);
    const uint32_t out_len = yudi_fp_get_le32(frame + 4);
    if (out_len != payload_len) {
        g_gf.initialized = 0;
        c->ready = 0;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        free(frame);
        return -1;
    }
    memcpy(payload, frame + YUDI_FP_CTL_RSP_HDR_BYTES, payload_len);
    free(frame);

    if (ta_res_out) *ta_res_out = ta_status;

    /* Honor Goodix TA reset_flag (buf[0] == 1) by issuing GPIO 41 reset & forcing re-init. */
    if (target_id == YUDI_GF_TARGET_MAIN && yudi_gf_hdr_reset_flag(payload, payload_len) == 1u) {
        BLOG("goodix reset_flag=1 on cmd=%u active_op=%u", cmd_id, g_gf.active_op);
        (void)GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_RESET, NULL, 0);
        g_gf.initialized = 0;
        g_gf.finger_down = 0u;
        g_gf.finger_down_ms = 0u;
        g_gf.has_enroll_irq = 0;
        g_gf.has_auth_irq = 0;
        g_gf.last_enroll_ta_res = 0;
        g_gf.last_enroll_too_fast = 0u;
        g_gf.last_enroll_mistake = 0u;
        if (g_gf.active_op == 2u) {
            /* Keep active_op == 2u so ongoing match re-bootstraps & re-arms 1010. */
            g_gf.auth_needs_rearm = 1u;
            g_gf.auth_rearm_cancel = 0u;
        } else {
            g_gf.active_op = 0u;
            g_gf.auth_needs_rearm = 0u;
            g_gf.auth_rearm_cancel = 0u;
            g_gf.op_gen++;
        }
        c->ready = 0;
    }
    pthread_mutex_unlock(&g_gf_cmd_mu);
    return 0;
}

static void yudi_gf_fts_load_dir(sheng_fpc_client *c)
{
#if !defined(YUDI_GF_BRIDGE_MOCK_IO) || defined(YUDI_GF_BRIDGE_FTS_REAL_FS)
    if (!c || c->fd < 0) return;
    DIR *dir = opendir(YUDI_GF_FTS_DIR);
    if (!dir) return;
    const size_t chunk_cap = sizeof(YudiFpFtsSyncHdr) + (size_t)YUDI_FP_FTS_SYNC_CHUNK_BYTES;
    uint8_t *buf = (uint8_t *)malloc(chunk_cap);
    if (!buf) {
        closedir(dir);
        return;
    }
    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        if (!yudi_fp_fts_valid_name(de->d_name)) continue;
        char full[512];
        int n = snprintf(full, sizeof(full), "%s/%s", YUDI_GF_FTS_DIR, de->d_name);
        if (n <= 0 || (size_t)n >= sizeof(full)) continue;
        int fd = open(full, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
        if (fd < 0) continue;
        struct stat st;
        if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 0 ||
            (uint64_t)st.st_size > YUDI_FP_FTS_MAX_FILE_BYTES) {
            close(fd);
            continue;
        }
        const uint32_t sz = (uint32_t)st.st_size;
        uint32_t off = 0u;
        int ok = 1;
        do {
            uint32_t chunk = sz - off;
            if (chunk > YUDI_FP_FTS_SYNC_CHUNK_BYTES) chunk = YUDI_FP_FTS_SYNC_CHUNK_BYTES;
            uint32_t got = 0u;
            while (got < chunk) {
                ssize_t r = read(fd, buf + sizeof(YudiFpFtsSyncHdr) + got, chunk - got);
                if (r <= 0) { ok = 0; break; }
                got += (uint32_t)r;
            }
            if (!ok) break;
            YudiFpFtsSyncHdr *hdr = (YudiFpFtsSyncHdr *)buf;
            memset(hdr, 0, sizeof(*hdr));
            hdr->op = YUDI_FP_FTS_OP_PUT;
            hdr->index = off;
            hdr->data_len = chunk;
            strlcpy(hdr->name, de->d_name, sizeof(hdr->name));
            if (GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_FTS_SYNC,
                              buf, (socklen_t)(sizeof(YudiFpFtsSyncHdr) + chunk)) != 0) {
                ok = 0;
                break;
            }
            off += chunk;
        } while (off < sz);
        close(fd);
        if (!ok && off > 0u) {
            YudiFpFtsSyncHdr rm;
            memset(&rm, 0, sizeof(rm));
            rm.op = YUDI_FP_FTS_OP_REMOVE;
            strlcpy(rm.name, de->d_name, sizeof(rm.name));
            (void)GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_FTS_SYNC, &rm, sizeof(rm));
        }
    }
    free(buf);
    closedir(dir);
#else
    (void)c;
#endif
}

static int yudi_gf_fts_flush_dir(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    YudiFpFtsListRsp *list = (YudiFpFtsListRsp *)calloc(1u, sizeof(YudiFpFtsListRsp));
    if (!list) return -1;
    socklen_t llen = (socklen_t)sizeof(*list);
    if (GF_GETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_FTS_LIST, list, &llen) != 0 ||
        llen < (socklen_t)sizeof(*list)) {
        free(list);
        return -1;
    }
    const uint32_t count = (list->count < YUDI_FP_FTS_MAX_FILES) ? list->count : YUDI_FP_FTS_MAX_FILES;
    uint8_t *chunk_buf = (uint8_t *)malloc(YUDI_FP_FTS_SYNC_CHUNK_BYTES);
    if (!chunk_buf) {
        free(list);
        return -1;
    }
#if !defined(YUDI_GF_BRIDGE_MOCK_IO) || defined(YUDI_GF_BRIDGE_FTS_REAL_FS)
    (void)mkdir(YUDI_GF_FTS_DIR, 0700);
#endif
    for (uint32_t i = 0; i < count; ++i) {
        if (!list->entries[i].dirty || list->entries[i].size > YUDI_FP_FTS_MAX_FILE_BYTES) continue;
        if (!yudi_fp_fts_valid_name(list->entries[i].name)) continue;
        const uint32_t sz = list->entries[i].size;
#if !defined(YUDI_GF_BRIDGE_MOCK_IO) || defined(YUDI_GF_BRIDGE_FTS_REAL_FS)
        char dst[512], tmp[528];
        int dn = snprintf(dst, sizeof(dst), "%s/%s", YUDI_GF_FTS_DIR, list->entries[i].name);
        int tn = snprintf(tmp, sizeof(tmp), "%s/.%s.tmp", YUDI_GF_FTS_DIR, list->entries[i].name);
        if (dn <= 0 || (size_t)dn >= sizeof(dst) || tn <= 0 || (size_t)tn >= sizeof(tmp)) continue;
        int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (fd < 0) continue;
#endif
        uint32_t off = 0u;
        int ok = 1;
        do {
            uint32_t expect = sz - off;
            if (expect > YUDI_FP_FTS_SYNC_CHUNK_BYTES) expect = YUDI_FP_FTS_SYNC_CHUNK_BYTES;
            YudiFpFtsSyncHdr sel;
            memset(&sel, 0, sizeof(sel));
            sel.op = YUDI_FP_FTS_OP_GET;
            sel.index = off;
            strlcpy(sel.name, list->entries[i].name, sizeof(sel.name));
            if (GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_FTS_SYNC, &sel, sizeof(sel)) != 0) {
                ok = 0;
                break;
            }
            socklen_t dlen = expect ? expect : 1u;
            const int grc = GF_GETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_FTS_SYNC, chunk_buf, &dlen);
            if (grc != 0 || dlen != expect) {
                ok = 0;
                break;
            }
#if !defined(YUDI_GF_BRIDGE_MOCK_IO) || defined(YUDI_GF_BRIDGE_FTS_REAL_FS)
            uint32_t written = 0u;
            while (written < expect) {
                ssize_t w = write(fd, chunk_buf + written, expect - written);
                if (w <= 0) { ok = 0; break; }
                written += (uint32_t)w;
            }
            if (!ok) break;
#endif
            off += expect;
        } while (off < sz);
#if !defined(YUDI_GF_BRIDGE_MOCK_IO) || defined(YUDI_GF_BRIDGE_FTS_REAL_FS)
        close(fd);
        if (ok) (void)rename(tmp, dst);
        else (void)unlink(tmp);
#else
        if (!ok) {
            free(chunk_buf);
            free(list);
            return -1;
        }
#endif
    }

#if !defined(YUDI_GF_BRIDGE_MOCK_IO) || defined(YUDI_GF_BRIDGE_FTS_REAL_FS)
    /* Reconcile deletions: remove orphaned regular FTS files no longer in kernel store. */
    DIR *dir = opendir(YUDI_GF_FTS_DIR);
    if (dir) {
        struct dirent *de;
        while ((de = readdir(dir)) != NULL) {
            if (!yudi_fp_fts_valid_name(de->d_name)) continue;
            int present = 0;
            for (uint32_t i = 0; i < count; ++i) {
                if (strncmp(list->entries[i].name, de->d_name, YUDI_FP_FTS_NAME_MAX) == 0) {
                    present = 1;
                    break;
                }
            }
            if (!present) {
                char full[512];
                int n = snprintf(full, sizeof(full), "%s/%s", YUDI_GF_FTS_DIR, de->d_name);
                if (n > 0 && (size_t)n < sizeof(full)) {
                    struct stat st;
                    if (lstat(full, &st) == 0 && S_ISREG(st.st_mode)) {
                        (void)unlink(full);
                    }
                }
            }
        }
        closedir(dir);
    }
#endif
    free(chunk_buf);
    free(list);
    return 0;
}

#ifdef YUDI_GF_BRIDGE_FTS_REAL_FS
void yudi_gf_test_fts_load_dir(sheng_fpc_client *c) { yudi_gf_fts_load_dir(c); }
int yudi_gf_test_fts_flush_dir(sheng_fpc_client *c) { return yudi_gf_fts_flush_dir(c); }
#endif

static int yudi_gf_bootstrap(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    YudiFpCtlStatus st;
    if (yudi_fp_get_status(c->fd, &st) != 0) return -1;
    if (st.stage < YudiFpStageReady || !st.powered || st.reserved == 0u) return -1;
    pthread_mutex_lock(&g_gf_cmd_mu);
    const int already_init = g_gf.initialized;
    const uint32_t boot_rc = g_gf.boot_reset_count;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (already_init && c->ready && st.reset_count == boot_rc) return 0;

    uint8_t *buf = (uint8_t *)calloc(1u, YUDI_GF_LEN_INIT);
    if (!buf) return -1;
    int32_t ta_res = -1;

    /* 0. Reset Goodix sensor via GPIO 41 before DETECT_SENSOR (avoids TA status=1062
     *    on repeated DETECT_SENSOR after kernel boot probe). */
    (void)GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_RESET, NULL, 0);

    /* 1. GF_CMD_DETECT_SENSOR (1000, 544 B) -> read 440B g_config */
    yudi_gf_pack_detect_sensor(buf, YUDI_GF_LEN_INIT, 0u);
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_DETECT_SENSOR,
                         buf, YUDI_GF_LEN_DETECT_SENSOR, &ta_res) != 0 || ta_res != 0) {
        free(buf);
        return -1;
    }
    uint8_t cfg[YUDI_GF_CFG_BYTES];
    memcpy(cfg, buf + YUDI_GF_CFG_OFFSET, YUDI_GF_CFG_BYTES);
    const uint16_t min_tmpl = yudi_fp_get_le16(cfg + YUDI_GF_CFG_ENROLL_MIN_TMPL);
    uint8_t hat_flag = cfg[YUDI_GF_CFG_AUTH_TOKEN_FLAG];
    const uint32_t sp_irq = yudi_fp_get_le32(cfg + YUDI_GF_CFG_SINGLE_PASS_IRQ);

    /* Clear g_config[88] (auth_token_verify_flag) via GF_CMD_TEST_SET_CONFIG (target=3, cmd=1058)
     * when Gatekeeper TA is absent; do not issue a second DETECT_SENSOR afterward. */
    if (hat_flag != 0u) {
        cfg[YUDI_GF_CFG_AUTH_TOKEN_FLAG] = 0u;
        yudi_gf_pack_test_set_config(buf, YUDI_GF_LEN_INIT, cfg);
        int32_t set_res = -1;
        if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_TEST, YUDI_GF_CMD_TEST_SET_CONFIG,
                             buf, YUDI_GF_LEN_TEST_SET_CONFIG, &set_res) != 0 || set_res != 0) {
            free(buf);
            return -1;
        }
        hat_flag = 0u;
    }

    /* 2. GF_CMD_INIT (1001, 4096 B) */
    memset(buf, 0, YUDI_GF_LEN_INIT);
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_INIT,
                         buf, YUDI_GF_LEN_INIT, &ta_res) != 0 || ta_res != 0) {
        free(buf);
        return -1;
    }

    /* 3. GF_CMD_INIT_FINISHED (1005, 1024 B) */
    memset(buf, 0, YUDI_GF_LEN_INIT_FINISHED);
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_INIT_FINISHED,
                         buf, YUDI_GF_LEN_INIT_FINISHED, &ta_res) != 0 || ta_res != 0) {
        free(buf);
        return -1;
    }

    /* 4. Preload encrypted FTS templates and GF_CMD_SET_ACTIVE_GROUP (1014, 368 B) */
    yudi_gf_fts_load_dir(c);
    yudi_gf_pack_set_active_group(buf, YUDI_GF_LEN_INIT, YUDI_GF_GROUP_ID, YUDI_GF_STORE_PATH_DEFAULT);
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_SET_ACTIVE_GROUP,
                         buf, YUDI_GF_LEN_SET_ACTIVE_GROUP, &ta_res) != 0 || ta_res != 0) {
        free(buf);
        return -1;
    }
    (void)yudi_gf_fts_flush_dir(c);

    free(buf);
    YudiFpCtlStatus st_post;
    uint32_t init_edges = 0u;
    uint32_t post_reset_count = st.reset_count;
    if (yudi_fp_get_status(c->fd, &st_post) == 0) {
        init_edges = st_post.irq_edges;
        post_reset_count = st_post.reset_count;
    }
    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.enroll_min_templates = min_tmpl;
    g_gf.auth_token_verify_flag = hat_flag;
    g_gf.single_pass_irq = sp_irq;
    g_gf.initialized = 1;
    g_gf.finger_down = 0u;
    g_gf.finger_down_ms = 0u;
    g_gf.last_seen_edges = init_edges;
    g_gf.boot_reset_count = post_reset_count;
    g_gf.has_enroll_irq = 0;
    g_gf.has_auth_irq = 0;
    g_gf.last_enroll_ta_res = 0;
    g_gf.last_enroll_too_fast = 0u;
    g_gf.last_enroll_mistake = 0u;
    if (!(g_gf.active_op == 2u && g_gf.auth_needs_rearm)) {
        g_gf.active_op = 0u;
        g_gf.auth_needs_rearm = 0u;
        g_gf.auth_rearm_cancel = 0u;
        g_gf.op_gen++;
    }
    pthread_mutex_unlock(&g_gf_cmd_mu);
    c->ready = 1;
    BLOG("goodix bootstrap ready min_tmpl=%u sp_irq=%u edges=%u", min_tmpl, sp_irq, init_edges);
    return 0;
}

/* Execute Goodix multi-step GF_CMD_IRQ (0x50000 B) loop starting from initial_step (1=GET_TYPE, 2=POLLING). */
static int yudi_gf_run_irq_loop_ex(sheng_fpc_client *c, uint32_t initial_step,
                                   YudiGfIrqView *view_out, int32_t *ta_res_out)
{
    if (ta_res_out) *ta_res_out = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0 || !view_out) return -1;
    if (yudi_gf_ensure_irq_buf() != 0) return -1;

    yudi_gf_pack_irq_init(g_gf.irq_buf, YUDI_GF_LEN_IRQ, initial_step);
    int32_t ta_res = -1;
    YudiGfIrqView view;
    memset(&view, 0, sizeof(view));

    int finished = 0;
    for (unsigned iter = 0; iter < YUDI_GF_IRQ_MAX_STEPS; ++iter) {
        if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_IRQ,
                             g_gf.irq_buf, YUDI_GF_LEN_IRQ, &ta_res) != 0) {
            if (ta_res_out) *ta_res_out = ta_res;
            return -1;
        }
        (void)yudi_gf_parse_irq(g_gf.irq_buf, YUDI_GF_LEN_IRQ, &view);
        if (ta_res != 0 ||
            view.irq_step < YUDI_GF_IRQ_STEP_POLLING || view.irq_step > YUDI_GF_IRQ_STEP_CLEAR_IRQ) {
            finished = 1;
            break;
        }
#ifndef YUDI_GF_BRIDGE_MOCK_IO
        if (view.irq_step == YUDI_GF_IRQ_STEP_POLLING) {
            usleep(2000);
        }
#endif
    }
    *view_out = view;
    if (ta_res_out) *ta_res_out = ta_res;
    return finished ? 0 : -1;
}

/* Re-arm GF_CMD_AUTHENTICATE (1010) after an accepted match once finger lifts.
 * Serializes op_gen with sheng_fpc_cancel() so a concurrent cancel never leaves
 * a zombie armed AUTHENTICATE in the TA and never deadlocks g_gf_cmd_mu.
 * Also re-bootstraps if a prior reset_flag==1 cleared g_gf.initialized. */
static int yudi_gf_rearm_auth(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    pthread_mutex_lock(&g_gf_cmd_mu);
    if (g_gf.active_op != 2u || !g_gf.auth_needs_rearm || g_gf.finger_down) {
        pthread_mutex_unlock(&g_gf_cmd_mu);
        return 0;
    }
    const uint32_t gen = g_gf.op_gen;
    const int need_boot = !g_gf.initialized;
    const uint8_t need_cancel = g_gf.auth_rearm_cancel;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (need_boot) {
        if (yudi_gf_bootstrap(c) != 0) return -1;
        pthread_mutex_lock(&g_gf_cmd_mu);
        const int cancelled_during_boot = (g_gf.op_gen != gen || g_gf.active_op != 2u);
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (cancelled_during_boot) return 0;
    }

    if (need_cancel && !need_boot) {
        uint8_t cancel_buf[YUDI_GF_LEN_CANCEL];
        memset(cancel_buf, 0, sizeof(cancel_buf));
        int32_t cancel_res = 0;
        (void)yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_CANCEL,
                               cancel_buf, YUDI_GF_LEN_CANCEL, &cancel_res);
        pthread_mutex_lock(&g_gf_cmd_mu);
        const int still_active = (g_gf.op_gen == gen && g_gf.active_op == 2u && g_gf.initialized);
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (!still_active) return 0;
    }

    uint8_t auth_buf[YUDI_GF_LEN_AUTHENTICATE];
    yudi_gf_pack_authenticate(auth_buf, sizeof(auth_buf), YUDI_GF_GROUP_ID, 1u, -1);
    int32_t ta_res = -1;
    int rc = yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_AUTHENTICATE,
                              auth_buf, YUDI_GF_LEN_AUTHENTICATE, &ta_res);

    if (rc == 0 && ta_res != 0 && !need_cancel) {
        pthread_mutex_lock(&g_gf_cmd_mu);
        const int still_active = (g_gf.op_gen == gen && g_gf.active_op == 2u && g_gf.initialized);
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (!still_active) return 0;

        uint8_t cancel_buf[YUDI_GF_LEN_CANCEL];
        memset(cancel_buf, 0, sizeof(cancel_buf));
        int32_t cancel_res = 0;
        (void)yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_CANCEL,
                               cancel_buf, YUDI_GF_LEN_CANCEL, &cancel_res);

        pthread_mutex_lock(&g_gf_cmd_mu);
        const int still_active2 = (g_gf.op_gen == gen && g_gf.active_op == 2u && g_gf.initialized);
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (!still_active2) return 0;

        yudi_gf_pack_authenticate(auth_buf, sizeof(auth_buf), YUDI_GF_GROUP_ID, 1u, -1);
        ta_res = -1;
        rc = yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_AUTHENTICATE,
                              auth_buf, YUDI_GF_LEN_AUTHENTICATE, &ta_res);
    }

    pthread_mutex_lock(&g_gf_cmd_mu);
    if (g_gf.op_gen != gen || g_gf.active_op != 2u) {
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (rc == 0 && ta_res == 0) {
            uint8_t cancel_buf[YUDI_GF_LEN_CANCEL];
            memset(cancel_buf, 0, sizeof(cancel_buf));
            int32_t cancel_res = 0;
            (void)yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_CANCEL,
                                   cancel_buf, YUDI_GF_LEN_CANCEL, &cancel_res);
        }
        return 0;
    }
    if (rc == 0 && ta_res == 0) {
        g_gf.auth_needs_rearm = 0u;
        g_gf.auth_rearm_cancel = 0u;
        g_gf.has_auth_irq = 0;
        g_gf.last_auth_fid = 0u;
        g_gf.last_auth_ta_res = -1;
    }
    pthread_mutex_unlock(&g_gf_cmd_mu);
    return (rc == 0 && ta_res == 0) ? 0 : -1;
}

/* Recover Milan from MODE_IMAGE / stuck g_down_and_up_flag by sending
 * GF_CMD_CANCEL (1009) followed by GF_CMD_AUTHENTICATE (1010), guarded by op_gen
 * so a concurrent sheng_fpc_cancel() never leaves a zombie armed 1010. */
static int yudi_gf_recover_and_rearm_auth(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    pthread_mutex_lock(&g_gf_cmd_mu);
    if (g_gf.active_op != 2u) {
        pthread_mutex_unlock(&g_gf_cmd_mu);
        return 0;
    }
    const uint32_t gen = g_gf.op_gen;
    const int was_init = g_gf.initialized;
    g_gf.finger_down = 0u;
    g_gf.finger_down_ms = 0u;
    g_gf.auth_needs_rearm = 1u;
    g_gf.auth_rearm_cancel = 0u;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (was_init) {
        uint8_t cancel_buf[YUDI_GF_LEN_CANCEL];
        memset(cancel_buf, 0, sizeof(cancel_buf));
        int32_t cancel_res = 0;
        (void)yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_CANCEL,
                               cancel_buf, YUDI_GF_LEN_CANCEL, &cancel_res);
    }

    pthread_mutex_lock(&g_gf_cmd_mu);
    const int still_active = (g_gf.op_gen == gen && g_gf.active_op == 2u);
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (!still_active) return 0;

    BLOG("goodix recover_and_rearm_auth: 1009+1010");
    return yudi_gf_rearm_auth(c);
}

static int yudi_gf_step_irq_from(sheng_fpc_client *c, uint32_t initial_step,
                                 YudiGfIrqView *view, int32_t *ta_res)
{
    if (!c || c->fd < 0 || !view) return -1;
    YudiFpCtlStatus st_pre;
    const int has_pre = (yudi_fp_get_status(c->fd, &st_pre) == 0);
    pthread_mutex_lock(&g_gf_cmd_mu);
    const uint32_t gen = g_gf.op_gen;
    if (has_pre) g_gf.last_seen_edges = st_pre.irq_edges;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (yudi_gf_run_irq_loop_ex(c, initial_step, view, ta_res) != 0) return -1;

    /* Refresh kernel GPIO level via GET_STATUS, but NEVER overwrite last_seen_edges
     * with st_post.irq_edges: any IRQ_UP edge arriving during STEP_PROCESS must stay
     * visible to check_lost / wait_release (fixes 2.50s enroll freezes). */
    YudiFpCtlStatus st_post;
    (void)yudi_fp_get_status(c->fd, &st_post);
    const uint64_t now = yudi_fp_monotonic_ms();
    pthread_mutex_lock(&g_gf_cmd_mu);
    int should_rearm = 0;
    if (g_gf.op_gen == gen && g_gf.initialized) {
        const uint8_t prev_down = g_gf.finger_down;
        if ((view->irq_type & YUDI_GF_IRQ_UP) != 0u) {
            g_gf.finger_down = 0u;
            g_gf.finger_down_ms = 0u;
        } else if ((view->irq_type & (YUDI_GF_IRQ_DOWN | YUDI_GF_IRQ_IMAGE)) != 0u) {
            g_gf.finger_down = 1u;
            g_gf.finger_down_ms = now;
        }
        should_rearm = (prev_down && !g_gf.finger_down &&
                        g_gf.active_op == 2u && g_gf.auth_needs_rearm);
    }
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (should_rearm) {
        (void)yudi_gf_rearm_auth(c);
    }
    return 0;
}

static int yudi_gf_step_irq_once(sheng_fpc_client *c, YudiGfIrqView *view, int32_t *ta_res)
{
    return yudi_gf_step_irq_from(c, YUDI_GF_IRQ_STEP_GET_TYPE, view, ta_res);
}

static int yudi_gf_wait_one_irq_slice(sheng_fpc_client *c, uint32_t min_edges, unsigned slice_ms)
{
    YudiFpCtlWaitIrq wreq;
    memset(&wreq, 0, sizeof(wreq));
    wreq.timeout_ms = slice_ms ? slice_ms : 1u;
    wreq.min_edges = min_edges;
    errno = 0;
    const int wrc = GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_WAIT_IRQ, &wreq, sizeof(wreq));
    const int werr = errno;
    if (wrc == 0) return 0;
    YudiFpCtlStatus cur;
    if (yudi_fp_get_status(c->fd, &cur) == 0 &&
        (cur.irq_level != 0u || cur.irq_edges != min_edges)) {
        return 0;
    }
    if (werr != ETIMEDOUT && slice_ms > 0u) usleep(slice_ms * 1000u);
    return 1;
}

int sheng_fpc_open(sheng_fpc_client *c, const char *db_path)
{
    if (!c) return -1;
    memset(c, 0, sizeof(*c));
    c->fd = -1;
    c->lock_fd = -1;
    const char *path = (db_path && db_path[0]) ? db_path : "/var/db/yudi-fp/db.bin";
    if (strlen(path) >= sizeof(c->db_path)) return -1;
    strlcpy(c->db_path, path, sizeof(c->db_path));

    int fd = socket(PF_SYSTEM, SOCK_DGRAM, SYSPROTO_CONTROL);
    if (fd < 0) return -1;
    struct ctl_info info;
    memset(&info, 0, sizeof(info));
    strlcpy(info.ctl_name, YUDI_FP_CTL_NAME, sizeof(info.ctl_name));
    if (ioctl(fd, CTLIOCGINFO, &info) < 0) {
        close(fd);
        return -1;
    }
    struct sockaddr_ctl addr;
    memset(&addr, 0, sizeof(addr));
    addr.sc_len = sizeof(addr);
    addr.sc_family = AF_SYSTEM;
    addr.ss_sysaddr = AF_SYS_CONTROL;
    addr.sc_id = info.ctl_id;
    addr.sc_unit = 0;
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    c->fd = fd;
    return 0;
}

void sheng_fpc_close(sheng_fpc_client *c)
{
    if (!c) return;
    if (c->lock_fd >= 0) close(c->lock_fd);
    if (c->fd >= 0) close(c->fd);
    c->lock_fd = -1;
    c->fd = -1;
    c->ready = 0;
    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.initialized = 0;
    g_gf.active_op = 0u;
    g_gf.op_gen++;
    g_gf.auth_needs_rearm = 0u;
    g_gf.auth_rearm_cancel = 0u;
    g_gf.finger_down = 0u;
    g_gf.finger_down_ms = 0u;
    g_gf.has_enroll_irq = 0;
    g_gf.has_auth_irq = 0;
    g_gf.last_enroll_ta_res = 0;
    g_gf.last_enroll_too_fast = 0u;
    g_gf.last_enroll_mistake = 0u;
    pthread_mutex_unlock(&g_gf_cmd_mu);
}

int sheng_fpc_lock(sheng_fpc_client *c)
{
    if (!c || c->lock_fd >= 0) return -1;
    c->lock_fd = fp_operation_lock();
    return c->lock_fd >= 0 ? 0 : -1;
}

void sheng_fpc_unlock(sheng_fpc_client *c)
{
    if (!c) return;
    if (c->lock_fd >= 0) close(c->lock_fd);
    c->lock_fd = -1;
}

int sheng_fpc_cancel(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return 0;
    pthread_mutex_lock(&g_gf_cmd_mu);
    const int was_init = g_gf.initialized;
    g_gf.active_op = 0u;
    g_gf.op_gen++;
    g_gf.auth_needs_rearm = 0u;
    g_gf.auth_rearm_cancel = 0u;
    g_gf.has_enroll_irq = 0;
    g_gf.has_auth_irq = 0;
    g_gf.finger_down = 0u;
    g_gf.finger_down_ms = 0u;
    g_gf.last_enroll_ta_res = 0;
    g_gf.last_enroll_too_fast = 0u;
    g_gf.last_enroll_mistake = 0u;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (was_init) {
        uint8_t buf[YUDI_GF_LEN_CANCEL];
        memset(buf, 0, sizeof(buf));
        int32_t ta_res = 0;
        (void)yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_CANCEL,
                               buf, YUDI_GF_LEN_CANCEL, &ta_res);
    }
    return 0;
}

int sheng_fpc_save_db(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    return yudi_gf_fts_flush_dir(c);
}

int sheng_fpc_prepare_sensor(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    YudiFpCtlStatus st;
    if (yudi_fp_get_status(c->fd, &st) != 0) return -1;
    return (st.stage >= YudiFpStageReady && st.powered) ? 0 : -1;
}

int sheng_fpc_ensure_ready(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    if (yudi_gf_bootstrap(c) != 0) {
        c->ready = 0;
        return -1;
    }
    return 0;
}

int sheng_fpc_wait_finger_ex(sheng_fpc_client *c, unsigned timeout_ms, unsigned poll_ms,
                             sheng_fpc_cancel_cb cancelled, void *cancel_ctx,
                             int32_t *ta_status)
{
    if (!c || c->fd < 0) return -1;
    pthread_mutex_lock(&g_gf_cmd_mu);
    const int need_rearm = (g_gf.active_op == 2u && g_gf.auth_needs_rearm && !g_gf.finger_down);
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (need_rearm) {
        if (yudi_gf_rearm_auth(c) != 0) return -1;
    }
    YudiFpCtlStatus st0;
    if (yudi_fp_get_status(c->fd, &st0) != 0) return -1;
    const unsigned sleep_ms = poll_ms ? poll_ms : 25u;
    uint64_t started = yudi_fp_monotonic_ms();
    while (yudi_fp_monotonic_ms() - started < timeout_ms) {
        if (cancelled && cancelled(cancel_ctx)) return 1;
        if (yudi_gf_wait_one_irq_slice(c, st0.irq_edges, sleep_ms) == 0) {
            if (ta_status) *ta_status = 0;
            return 0;
        }
    }
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return 1;
}

static void yudi_gf_mark_auth_rearm_cancel(sheng_fpc_client *c, uint32_t start_gen)
{
    pthread_mutex_lock(&g_gf_cmd_mu);
    int do_rearm = 0;
    if (g_gf.op_gen == start_gen && g_gf.active_op == 2u) {
        g_gf.auth_needs_rearm = 1u;
        g_gf.auth_rearm_cancel = 1u;
        do_rearm = !g_gf.finger_down;
    }
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (do_rearm) (void)yudi_gf_rearm_auth(c);
}

static int yudi_gf_acquire_image_ex(sheng_fpc_client *c, int wait_first_irq,
                                    unsigned timeout_ms, unsigned poll_ms,
                                    sheng_fpc_cancel_cb cancelled, void *cancel_ctx,
                                    int32_t *ta_status)
{
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    pthread_mutex_lock(&g_gf_cmd_mu);
    const int need_rearm = (g_gf.active_op == 2u && g_gf.auth_needs_rearm && !g_gf.finger_down);
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (need_rearm) {
        if (yudi_gf_rearm_auth(c) != 0) return -1;
    }

    pthread_mutex_lock(&g_gf_cmd_mu);
    const uint32_t start_op = g_gf.active_op;
    const uint32_t start_gen = g_gf.op_gen;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    const unsigned slice_ms = poll_ms ? poll_ms : 25u;
    const uint64_t outer_start = yudi_fp_monotonic_ms();

    for (;;) {
        if (cancelled && cancelled(cancel_ctx)) return 1;
        if (wait_first_irq) {
            const uint64_t elapsed = yudi_fp_monotonic_ms() - outer_start;
            if (elapsed >= timeout_ms) {
                if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
                return 1;
            }
            YudiFpCtlStatus st;
            if (yudi_fp_get_status(c->fd, &st) != 0) return -1;
            pthread_mutex_lock(&g_gf_cmd_mu);
            const uint32_t seen = g_gf.last_seen_edges;
            pthread_mutex_unlock(&g_gf_cmd_mu);
            if (st.irq_level == 0u && st.irq_edges == seen) {
                const unsigned rem = (unsigned)(timeout_ms - elapsed);
                const unsigned s = (rem < slice_ms) ? rem : slice_ms;
                if (yudi_gf_wait_one_irq_slice(c, seen, s) != 0) continue;
            }
        }

        YudiGfIrqView view;
        int32_t ta_res = -1;
        if (yudi_gf_step_irq_once(c, &view, &ta_res) != 0) {
            if (ta_status) *ta_status = ta_res;
            return -1;
        }

        /* Check if a TA reset_flag==1 or concurrent cancel invalidated the active op. */
        pthread_mutex_lock(&g_gf_cmd_mu);
        const int cur_init = g_gf.initialized;
        const uint32_t cur_op = g_gf.active_op;
        const uint32_t cur_gen = g_gf.op_gen;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (start_op == 1u && (!cur_init || cur_op != 1u || cur_gen != start_gen)) {
            if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
            return -1;
        }
        if (start_op == 2u && cur_gen != start_gen) return 1;
        if (start_op == 2u && !cur_init) {
            if (ta_status) *ta_status = ta_res;
            return 2;
        }

        if ((view.irq_type & YUDI_GF_IRQ_IMAGE) == 0u) {
            if ((view.irq_type & YUDI_GF_IRQ_DOWN) != 0u) {
                const uint64_t down_start = yudi_fp_monotonic_ms();
                int got_image = 0;
                while (yudi_fp_monotonic_ms() - down_start < 600u) {
                    if (cancelled && cancelled(cancel_ctx)) return 1;
                    YudiFpCtlStatus st;
                    if (yudi_fp_get_status(c->fd, &st) != 0) return -1;
                    pthread_mutex_lock(&g_gf_cmd_mu);
                    const uint32_t seen = g_gf.last_seen_edges;
                    pthread_mutex_unlock(&g_gf_cmd_mu);
                    if (st.irq_level == 0u && st.irq_edges == seen) {
                        if (yudi_gf_wait_one_irq_slice(c, seen, slice_ms) != 0)
                            continue;
                    }
                    if (yudi_gf_step_irq_once(c, &view, &ta_res) != 0) {
                        if (ta_status) *ta_status = ta_res;
                        return -1;
                    }
                    pthread_mutex_lock(&g_gf_cmd_mu);
                    const int d_init = g_gf.initialized;
                    const uint32_t d_gen = g_gf.op_gen;
                    pthread_mutex_unlock(&g_gf_cmd_mu);
                    if (start_op == 1u && (!d_init || d_gen != start_gen)) return -1;
                    if (start_op == 2u && d_gen != start_gen) return 1;
                    if (start_op == 2u && !d_init) return 2;

                    if ((view.irq_type & YUDI_GF_IRQ_IMAGE) != 0u) {
                        got_image = 1;
                        break;
                    }
                    if ((view.irq_type & YUDI_GF_IRQ_UP) != 0u) {
                        if (start_op == 2u) yudi_gf_mark_auth_rearm_cancel(c, start_gen);
                        if (ta_status) *ta_status = YUDI_GF_ERR_TOO_FAST;
                        return 2;
                    }
                }
                if (!got_image) {
                    if (start_op == 2u) (void)yudi_gf_recover_and_rearm_auth(c);
                    if (ta_status) *ta_status = YUDI_GF_ERR_TOO_FAST;
                    return 2;
                }
            } else {
                /* Drain standalone IRQ_UP / IRQ_FDT_REVERSE / IRQ_RESET silently. */
                if (wait_first_irq) continue;
                if (ta_status) *ta_status = 0;
                return 1;
            }
        }

        /* Multi-frame auth retry on 1064 / 1102 / 1103 (up to 4 frames within 450 ms).
         * On 1064/1102/1103, gfyudi leaves Milan in MODE_IMAGE (no GPIO 40 edge) and
         * expects active polling via YUDI_GF_IRQ_STEP_POLLING (2u). Non-IMAGE IRQs
         * (e.g. IRQ_FDT_REVERSE / IRQ_DOWN bounce) are ignored without clobbering
         * view/ta_res. If retries exhaust, recover via 1009 CANCEL + 1010 AUTHENTICATE. */
        if (start_op == 2u && yudi_gf_err_is_retryable(ta_res)) {
            const uint64_t retry_start = yudi_fp_monotonic_ms();
            unsigned retries = 0u;
            while (retries < 4u && yudi_gf_err_is_retryable(ta_res) &&
                   (yudi_fp_monotonic_ms() - retry_start < 450u)) {
                int mid_cancel = (cancelled && cancelled(cancel_ctx)) ? 1 : 0;
#ifndef YUDI_GF_BRIDGE_MOCK_IO
                if (!mid_cancel) {
                    usleep(15000);
                    mid_cancel = (cancelled && cancelled(cancel_ctx)) ? 1 : 0;
                }
#endif
                if (mid_cancel) {
                    pthread_mutex_lock(&g_gf_cmd_mu);
                    const int still_auth = (g_gf.op_gen == start_gen && g_gf.active_op == 2u);
                    pthread_mutex_unlock(&g_gf_cmd_mu);
                    if (still_auth) (void)yudi_gf_recover_and_rearm_auth(c);
                    return 1;
                }
                YudiGfIrqView rview;
                int32_t rta = -1;
                if (yudi_gf_step_irq_from(c, YUDI_GF_IRQ_STEP_POLLING, &rview, &rta) != 0) {
                    if (ta_status) *ta_status = rta;
                    return -1;
                }
                pthread_mutex_lock(&g_gf_cmd_mu);
                const int r_init = g_gf.initialized;
                const uint32_t r_gen = g_gf.op_gen;
                pthread_mutex_unlock(&g_gf_cmd_mu);
                if (r_gen != start_gen) return 1;
                if (!r_init) return 2;

                if ((rview.irq_type & YUDI_GF_IRQ_IMAGE) != 0u) {
                    view = rview;
                    ta_res = rta;
                    retries++;
                    BLOG("goodix 1064 poll retry=%u ta=%d fid=%u", retries, ta_res, view.finger_id);
                } else if ((rview.irq_type & (YUDI_GF_IRQ_UP | YUDI_GF_IRQ_RESET)) != 0u) {
                    (void)yudi_gf_recover_and_rearm_auth(c);
                    if (ta_status) *ta_status = ta_res;
                    return 2;
                }
            }
            if (yudi_gf_err_is_retryable(ta_res)) {
                BLOG("goodix 1064 retries exhausted ta=%d -> recover 1009+1010", ta_res);
                (void)yudi_gf_recover_and_rearm_auth(c);
                if (ta_status) *ta_status = ta_res;
                return 2;
            }
        }

        if ((view.irq_type & YUDI_GF_IRQ_IMAGE) == 0u) {
            if (start_op == 2u) yudi_gf_mark_auth_rearm_cancel(c, start_gen);
            if (ta_status) *ta_status = ta_res;
            return 2;
        }

        if (ta_status) *ta_status = ta_res;
        if (start_op == 1u) {
            if (ta_res == YUDI_GF_ERR_SENSOR_IS_BROKEN) return -1;
            pthread_mutex_lock(&g_gf_cmd_mu);
            if (!g_gf.initialized || g_gf.active_op != 1u || g_gf.op_gen != start_gen) {
                pthread_mutex_unlock(&g_gf_cmd_mu);
                return -1;
            }
            g_gf.last_enroll_ta_res = ta_res;
            g_gf.last_enroll_too_fast = view.too_fast;
            g_gf.last_enroll_mistake = view.mistake_touch;
            g_gf.has_enroll_irq = 1;
            /* Fail-closed against 0x44cc4 zeroed samples_remaining on error frames. */
            if (ta_res == 0 && !view.too_fast && !view.mistake_touch) {
                g_gf.pending_enroll_fid = view.finger_id;
                g_gf.pending_enroll_rem = view.samples_remaining;
            }
            pthread_mutex_unlock(&g_gf_cmd_mu);
            return 0;
        }
        if (start_op == 2u) {
            if (yudi_gf_err_is_auth_capture_noise(ta_res, view.too_fast, view.mistake_touch)) {
                yudi_gf_mark_auth_rearm_cancel(c, start_gen);
                return 2;
            }
            if (ta_res == 0 && view.finger_id != 0u) {
                pthread_mutex_lock(&g_gf_cmd_mu);
                if (g_gf.op_gen != start_gen) {
                    pthread_mutex_unlock(&g_gf_cmd_mu);
                    return 1;
                }
                g_gf.last_auth_fid = view.finger_id;
                g_gf.last_auth_ta_res = 0;
                g_gf.last_auth_stitch = view.update_stitch_flag;
                g_gf.has_auth_irq = 1;
                pthread_mutex_unlock(&g_gf_cmd_mu);
                return 0;
            }
            if (yudi_gf_err_is_auth_miss(ta_res) || (ta_res == 0 && view.finger_id == 0u)) {
                pthread_mutex_lock(&g_gf_cmd_mu);
                if (g_gf.op_gen != start_gen) {
                    pthread_mutex_unlock(&g_gf_cmd_mu);
                    return 1;
                }
                g_gf.last_auth_fid = 0u;
                g_gf.last_auth_ta_res = 0;
                g_gf.last_auth_stitch = 0u;
                g_gf.has_auth_irq = 1;
                pthread_mutex_unlock(&g_gf_cmd_mu);
                if (ta_status) *ta_status = 0;
                return 0;
            }
            yudi_gf_mark_auth_rearm_cancel(c, start_gen);
            return 2;
        }
        return (view.too_fast || view.mistake_touch) ? 2 : 0;
    }
}

int sheng_fpc_capture_image(sheng_fpc_client *c, int32_t *ta_status)
{
    return yudi_gf_acquire_image_ex(c, 0, 0u, 25u, NULL, NULL, ta_status);
}

int sheng_fpc_wait_touch_ex(sheng_fpc_client *c, unsigned timeout_ms, unsigned poll_ms,
                            sheng_fpc_cancel_cb cancelled, void *cancel_ctx,
                            int32_t *ta_status)
{
    return yudi_gf_acquire_image_ex(c, 1, timeout_ms, poll_ms, cancelled, cancel_ctx, ta_status);
}

int sheng_fpc_wait_touch(sheng_fpc_client *c, unsigned timeout_ms, int32_t *ta_status)
{
    return sheng_fpc_wait_touch_ex(c, timeout_ms, 25u, NULL, NULL, ta_status);
}

int sheng_fpc_check_lost(sheng_fpc_client *c, int *lost, int32_t *ta_status)
{
    if (lost) *lost = 0;
    if (!c || c->fd < 0) return -1;
    YudiFpCtlStatus st;
    if (yudi_fp_get_status(c->fd, &st) != 0) return -1;

    pthread_mutex_lock(&g_gf_cmd_mu);
    const int need_step = (st.irq_level != 0u || (g_gf.finger_down && st.irq_edges != g_gf.last_seen_edges));
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (need_step) {
        YudiGfIrqView view;
        int32_t irq_res = 0;
        (void)yudi_gf_step_irq_once(c, &view, &irq_res);
        (void)yudi_fp_get_status(c->fd, &st);
    }

    /* Anti-stuck missed-IRQ_UP watchdog (650 ms when auth_needs_rearm is pending,
     * 2500 ms otherwise when GPIO IRQ line is idle low). Whenever active_op == 2u,
     * unconditionally recover via 1009 CANCEL + 1010 AUTHENTICATE so Milan never stays
     * stranded in MODE_IMAGE. */
    const uint64_t now = yudi_fp_monotonic_ms();
    int should_recover = 0;
    pthread_mutex_lock(&g_gf_cmd_mu);
    const uint64_t lost_timeout_ms =
        (g_gf.active_op == 2u && g_gf.auth_needs_rearm != 0u) ? 650u : 2500u;
    if (g_gf.finger_down && st.irq_level == 0u && g_gf.finger_down_ms != 0u &&
        (now - g_gf.finger_down_ms) >= lost_timeout_ms) {
        g_gf.finger_down = 0u;
        g_gf.finger_down_ms = 0u;
        should_recover = (g_gf.active_op == 2u);
    }
    const int is_lost = (!g_gf.finger_down && st.irq_level == 0u) ? 1 : 0;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (should_recover) {
        BLOG("goodix %llums missed-IRQ_UP watchdog -> recover 1009+1010",
             (unsigned long long)lost_timeout_ms);
        (void)yudi_gf_recover_and_rearm_auth(c);
    }
    if (lost) *lost = is_lost;
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_wait_release(sheng_fpc_client *c, unsigned max_ms)
{
    if (!c || c->fd < 0) return 1;
    const uint64_t started = yudi_fp_monotonic_ms();
    for (;;) {
        int lost = 0;
        if (sheng_fpc_check_lost(c, &lost, NULL) == 0 && lost) return 0;
        const uint64_t elapsed = yudi_fp_monotonic_ms() - started;
        if (elapsed >= max_ms) break;
        const unsigned rem = (unsigned)(max_ms - elapsed);
        const unsigned slice = (rem < 50u) ? rem : 50u;
        pthread_mutex_lock(&g_gf_cmd_mu);
        const uint32_t seen = g_gf.last_seen_edges;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        (void)yudi_gf_wait_one_irq_slice(c, seen, slice);
    }
    int lost = 0;
    return (sheng_fpc_check_lost(c, &lost, NULL) == 0 && lost) ? 0 : 1;
}

uint32_t sheng_fpc_enroll_total_steps(const sheng_fpc_client *c)
{
    (void)c;
    pthread_mutex_lock(&g_gf_cmd_mu);
    const uint32_t steps = g_gf.enroll_min_templates ? (uint32_t)g_gf.enroll_min_templates : SHENG_FPC_ENROLL_STEPS;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    return steps;
}

int sheng_fpc_prepare_enroll(sheng_fpc_client *c, int32_t *ta_status)
{
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    uint8_t pre_buf[YUDI_GF_LEN_PRE_ENROLL];
    memset(pre_buf, 0, sizeof(pre_buf));
    int32_t ta_res = -1;
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_PRE_ENROLL,
                         pre_buf, YUDI_GF_LEN_PRE_ENROLL, &ta_res) != 0 || ta_res != 0) {
        if (ta_status) *ta_status = ta_res;
        return -1;
    }

    uint8_t enr_buf[YUDI_GF_LEN_ENROLL];
    yudi_gf_pack_enroll(enr_buf, sizeof(enr_buf), YUDI_GF_GROUP_ID, 0u, NULL);
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_ENROLL,
                         enr_buf, YUDI_GF_LEN_ENROLL, &ta_res) != 0 || ta_res != 0) {
        if (ta_status) *ta_status = ta_res;
        return -1;
    }

    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.active_op = 1u;
    g_gf.op_gen++;
    g_gf.auth_needs_rearm = 0u;
    g_gf.auth_rearm_cancel = 0u;
    g_gf.finger_down = 0u;
    g_gf.finger_down_ms = 0u;
    g_gf.has_enroll_irq = 0;
    g_gf.last_enroll_ta_res = 0;
    g_gf.last_enroll_too_fast = 0u;
    g_gf.last_enroll_mistake = 0u;
    g_gf.pending_enroll_fid = 0u;
    g_gf.pending_enroll_rem = g_gf.enroll_min_templates ? g_gf.enroll_min_templates : (uint16_t)SHENG_FPC_ENROLL_STEPS;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_enroll_step(sheng_fpc_client *c, uint32_t *remaining, int32_t *ta_status)
{
    if (remaining) *remaining = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    pthread_mutex_lock(&g_gf_cmd_mu);
    int has_irq = g_gf.has_enroll_irq;
    const uint32_t start_gen = g_gf.op_gen;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (!has_irq) {
        YudiGfIrqView view;
        int32_t ta_res = -1;
        if (yudi_gf_step_irq_once(c, &view, &ta_res) != 0) {
            if (ta_status) *ta_status = ta_res;
            return -1;
        }
        pthread_mutex_lock(&g_gf_cmd_mu);
        if (!g_gf.initialized || g_gf.active_op != 1u || g_gf.op_gen != start_gen) {
            pthread_mutex_unlock(&g_gf_cmd_mu);
            return -1;
        }
        if ((view.irq_type & YUDI_GF_IRQ_IMAGE) == 0u) {
            const uint32_t keep_rem = (g_gf.pending_enroll_rem > 0u) ? g_gf.pending_enroll_rem : 1u;
            pthread_mutex_unlock(&g_gf_cmd_mu);
            if (remaining) *remaining = keep_rem;
            if (ta_status) *ta_status = -1;
            return 0;
        }
        g_gf.last_enroll_ta_res = ta_res;
        g_gf.last_enroll_too_fast = view.too_fast;
        g_gf.last_enroll_mistake = view.mistake_touch;
        if (ta_res == 0 && !view.too_fast && !view.mistake_touch) {
            g_gf.pending_enroll_fid = view.finger_id;
            g_gf.pending_enroll_rem = view.samples_remaining;
        }
        pthread_mutex_unlock(&g_gf_cmd_mu);
    }

    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.has_enroll_irq = 0;
    const int32_t last_res = g_gf.last_enroll_ta_res;
    const uint8_t last_fast = g_gf.last_enroll_too_fast;
    const uint8_t last_mistake = g_gf.last_enroll_mistake;
    const uint16_t cur_rem = g_gf.pending_enroll_rem;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    const int32_t mapped = yudi_gf_enroll_err_to_bk_status(last_res, last_fast, last_mistake);
    if (mapped == -16 || mapped == -2 || mapped == -1) {
        if (remaining) *remaining = (cur_rem > 0u) ? cur_rem : 1u;
        if (ta_status) *ta_status = mapped;
        return 0;
    }
    if (mapped == -99) {
        if (remaining) *remaining = (cur_rem > 0u) ? cur_rem : 1u;
        if (ta_status) *ta_status = last_res;
        return -1;
    }
    if (remaining) *remaining = cur_rem;
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_end_enroll(sheng_fpc_client *c, uint32_t *fid, int32_t *ta_status)
{
    if (fid) *fid = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    pthread_mutex_lock(&g_gf_cmd_mu);
    const uint32_t save_fid = g_gf.pending_enroll_fid;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    uint8_t save_buf[YUDI_GF_LEN_SAVE];
    yudi_gf_pack_save(save_buf, sizeof(save_buf), YUDI_GF_GROUP_ID, save_fid);
    int32_t ta_res = -1;
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_SAVE,
                         save_buf, YUDI_GF_LEN_SAVE, &ta_res) != 0 || ta_res != 0) {
        if (ta_status) *ta_status = ta_res;
        return -1;
    }

    uint8_t post_buf[YUDI_GF_LEN_POST_ENROLL];
    memset(post_buf, 0, sizeof(post_buf));
    int32_t post_res = 0;
    (void)yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_POST_ENROLL,
                           post_buf, YUDI_GF_LEN_POST_ENROLL, &post_res);

    (void)yudi_gf_fts_flush_dir(c);
    if (fid) *fid = save_fid;
    if (ta_status) *ta_status = 0;
    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.active_op = 0u;
    g_gf.op_gen++;
    g_gf.has_enroll_irq = 0;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    return 0;
}

int sheng_fpc_begin_identify(sheng_fpc_client *c, uint32_t *enrolled_count, int32_t *ta_status)
{
    if (enrolled_count) *enrolled_count = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    sheng_fpc_fid fids[YUDI_GF_MAX_ENUM_FINGERS];
    uint32_t cnt = 0;
    int32_t enum_st = -1;
    if (sheng_fpc_list(c, fids, YUDI_GF_MAX_ENUM_FINGERS, &cnt, &enum_st) != 0) {
        if (ta_status) *ta_status = enum_st;
        return -1;
    }
    if (enrolled_count) *enrolled_count = cnt;

    uint8_t auth_buf[YUDI_GF_LEN_AUTHENTICATE];
    yudi_gf_pack_authenticate(auth_buf, sizeof(auth_buf), YUDI_GF_GROUP_ID, 1u, -1);
    int32_t ta_res = -1;
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_AUTHENTICATE,
                         auth_buf, YUDI_GF_LEN_AUTHENTICATE, &ta_res) != 0 || ta_res != 0) {
        if (ta_status) *ta_status = ta_res;
        return -1;
    }
    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.active_op = 2u;
    g_gf.op_gen++;
    g_gf.auth_needs_rearm = 0u;
    g_gf.auth_rearm_cancel = 0u;
    g_gf.finger_down = 0u;
    g_gf.finger_down_ms = 0u;
    g_gf.has_auth_irq = 0;
    g_gf.last_auth_fid = 0u;
    g_gf.last_auth_ta_res = -1;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_identify(sheng_fpc_client *c, uint32_t *matched_fid, uint32_t *matched,
                       int32_t *ta_status)
{
    if (matched_fid) *matched_fid = 0;
    if (matched) *matched = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) {
        /* Fail closed: IRQ edges and missing TA never become a match. */
        (void)yudi_fp_match_accepted(0, -1, 0, 0);
        return -1;
    }
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    pthread_mutex_lock(&g_gf_cmd_mu);
    const int has_irq = g_gf.has_auth_irq;
    const uint32_t gen = g_gf.op_gen;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    if (!has_irq) {
        YudiGfIrqView view;
        int32_t ta_res = -1;
        if (yudi_gf_step_irq_once(c, &view, &ta_res) != 0) {
            if (ta_status) *ta_status = ta_res;
            return -1;
        }
        pthread_mutex_lock(&g_gf_cmd_mu);
        if (g_gf.op_gen == gen) {
            g_gf.last_auth_fid = (view.irq_type & YUDI_GF_IRQ_IMAGE) ? view.finger_id : 0u;
            g_gf.last_auth_ta_res = yudi_gf_err_is_auth_miss(ta_res) ? 0 : ta_res;
            g_gf.last_auth_stitch = view.update_stitch_flag;
        }
        pthread_mutex_unlock(&g_gf_cmd_mu);
    }

    pthread_mutex_lock(&g_gf_cmd_mu);
    g_gf.has_auth_irq = 0;
    const uint32_t cand_fid = g_gf.last_auth_fid;
    const int32_t cand_res = g_gf.last_auth_ta_res;
    pthread_mutex_unlock(&g_gf_cmd_mu);

    const int accepted = yudi_fp_match_accepted(1u, cand_res,
                                                cand_fid != 0u ? 1u : 0u, cand_fid);
    if (ta_status) *ta_status = cand_res;
    if (accepted) {
        if (matched_fid) *matched_fid = cand_fid;
        if (matched) *matched = (uint32_t)accepted;
        uint8_t fin_buf[YUDI_GF_LEN_AUTHENTICATE_FINISH];
        if (yudi_gf_pack_authenticate_finish(fin_buf, sizeof(fin_buf),
                                             YUDI_GF_GROUP_ID, cand_fid) != 0u) {
            int32_t fin_res = -1;
            if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_AUTHENTICATE_FINISH,
                                 fin_buf, YUDI_GF_LEN_AUTHENTICATE_FINISH, &fin_res) == 0 &&
                fin_res == 0) {
                const uint8_t sf = yudi_gf_auth_finish_save_flag(fin_buf, sizeof(fin_buf));
                pthread_mutex_lock(&g_gf_cmd_mu);
                g_gf.last_auth_stitch |= sf;
                pthread_mutex_unlock(&g_gf_cmd_mu);
            }
        }
        pthread_mutex_lock(&g_gf_cmd_mu);
        if (g_gf.op_gen == gen && g_gf.active_op == 2u) {
            g_gf.auth_needs_rearm = 1u;
            g_gf.auth_rearm_cancel = 0u;
        }
        const int down = g_gf.finger_down;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (!down) (void)yudi_gf_rearm_auth(c);
    } else {
        pthread_mutex_lock(&g_gf_cmd_mu);
        if (g_gf.op_gen == gen && g_gf.active_op == 2u) {
            g_gf.auth_needs_rearm = 1u;
            g_gf.auth_rearm_cancel = 1u;
        }
        const int down = g_gf.finger_down;
        pthread_mutex_unlock(&g_gf_cmd_mu);
        if (!down) (void)yudi_gf_rearm_auth(c);
    }
    return 0;
}

int sheng_fpc_identify_update(sheng_fpc_client *c, int *updated)
{
    if (updated) *updated = 0;
    if (!c || c->fd < 0) return -1;
    pthread_mutex_lock(&g_gf_cmd_mu);
    const uint8_t stitch = g_gf.last_auth_stitch;
    g_gf.last_auth_stitch = 0u;
    pthread_mutex_unlock(&g_gf_cmd_mu);
    if (stitch) {
        if (yudi_gf_fts_flush_dir(c) == 0 && updated) *updated = 1;
    }
    return 0;
}

int sheng_fpc_list(sheng_fpc_client *c, sheng_fpc_fid *out, uint32_t max, uint32_t *count,
                   int32_t *ta_status)
{
    if (count) *count = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    uint8_t buf[YUDI_GF_LEN_ENUMERATE];
    memset(buf, 0, sizeof(buf));
    int32_t ta_res = -1;
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_ENUMERATE,
                         buf, YUDI_GF_LEN_ENUMERATE, &ta_res) != 0 || ta_res != 0) {
        if (ta_status) *ta_status = ta_res;
        return -1;
    }
    uint32_t gids[YUDI_GF_MAX_ENUM_FINGERS] = {0};
    uint32_t fids[YUDI_GF_MAX_ENUM_FINGERS] = {0};
    uint32_t n = 0;
    (void)yudi_gf_parse_enumerate(buf, sizeof(buf), gids, fids, &n);
    const uint32_t emit = (out && max < n) ? max : n;
    for (uint32_t i = 0; i < emit; ++i) {
        if (out) {
            out[i].fid = fids[i];
            out[i].ta_status = 0u;
        }
    }
    if (count) *count = emit;
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_delete(sheng_fpc_client *c, uint32_t fid, int32_t *ta_status)
{
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    if (!c || c->fd < 0) return -1;
    if (sheng_fpc_ensure_ready(c) != 0) return -1;

    uint8_t buf[YUDI_GF_LEN_REMOVE];
    yudi_gf_pack_remove(buf, sizeof(buf), YUDI_GF_GROUP_ID, fid);
    int32_t ta_res = -1;
    if (yudi_gf_send_cmd(c, YUDI_GF_TARGET_MAIN, YUDI_GF_CMD_REMOVE,
                         buf, YUDI_GF_LEN_REMOVE, &ta_res) != 0 || ta_res != 0) {
        if (ta_status) *ta_status = ta_res;
        return -1;
    }
    (void)yudi_gf_fts_flush_dir(c);
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_arm_bio_unlock(sheng_fpc_client *c)
{
    if (!c || c->fd < 0) return -1;
    return GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_BIO_UNLOCKED, NULL, 0) == 0 ? 0 : -1;
}

int sheng_fpc_add_acm_match(sheng_fpc_client *c, const sheng_fpc_acm_match *match)
{
    if (!c || c->fd < 0 || !match || match->acm_context_len == 0u ||
        match->acm_context_len > SHENG_FP_ACM_MAX_CTX)
        return -1;
    return GF_SETSOCKOPT(c->fd, SYSPROTO_CONTROL, YUDI_FP_CTL_ACM_MATCH,
                         match, sizeof(*match)) == 0 ? 0 : -1;
}
