/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Fail-closed Goodix bridge for Xiaomi Pad 6 Max 14 (yudi).
 * Speaks the NativeTouchID sheng_fpc_* API so sheng-biometricd can drive the
 * stock BiometricKit / loginwindow / System Settings Touch ID UI, but every
 * enroll/identify/template operation returns an error until a yudi Goodix
 * QSEE TA protocol is verified on hardware. IRQ edges may wake the UI; they
 * never become a match. */
#include "sheng_fpc_bridge.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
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

static uint64_t yudi_fp_monotonic_ms(void)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000u + (uint64_t)now.tv_nsec / 1000000u;
}

static int yudi_fp_get_status(int fd, YudiFpCtlStatus *st)
{
    socklen_t len = sizeof(*st);
    memset(st, 0, sizeof(*st));
    return getsockopt(fd, SYSPROTO_CONTROL, YUDI_FP_CTL_GET_STATUS, st, &len);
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
}

int sheng_fpc_lock(sheng_fpc_client *c)
{
    if (!c || c->lock_fd >= 0) return -1;
    c->lock_fd = fp_operation_lock();
    c->ready = 0;
    return c->lock_fd >= 0 ? 0 : -1;
}

void sheng_fpc_unlock(sheng_fpc_client *c)
{
    if (!c) return;
    if (c->lock_fd >= 0) close(c->lock_fd);
    c->lock_fd = -1;
    c->ready = 0;
}

int sheng_fpc_cancel(sheng_fpc_client *c)
{
    (void)c;
    return 0;
}

int sheng_fpc_save_db(sheng_fpc_client *c)
{
    (void)c;
    return -1;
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
    /* Sensor bring-up may succeed; template DB / TA matching is not ready. */
    if (sheng_fpc_prepare_sensor(c) != 0) return -1;
    c->ready = 0;
    return -1;
}

int sheng_fpc_wait_finger_ex(sheng_fpc_client *c, unsigned timeout_ms, unsigned poll_ms,
                             sheng_fpc_cancel_cb cancelled, void *cancel_ctx,
                             int32_t *ta_status)
{
    if (!c || c->fd < 0) return -1;
    YudiFpCtlStatus st0;
    if (yudi_fp_get_status(c->fd, &st0) != 0) return -1;
    const unsigned sleep_ms = poll_ms ? poll_ms : 25u;
    uint64_t started = yudi_fp_monotonic_ms();
    while (yudi_fp_monotonic_ms() - started < timeout_ms) {
        if (cancelled && cancelled(cancel_ctx)) return 1;
        YudiFpCtlStatus cur;
        if (yudi_fp_get_status(c->fd, &cur) == 0 &&
            (cur.irq_level != 0 || cur.irq_edges != st0.irq_edges)) {
            if (ta_status) *ta_status = 0;
            return 0;
        }
        usleep(sleep_ms * 1000u);
    }
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return 1;
}

int sheng_fpc_capture_image(sheng_fpc_client *c, int32_t *ta_status)
{
    (void)c;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_wait_touch_ex(sheng_fpc_client *c, unsigned timeout_ms, unsigned poll_ms,
                            sheng_fpc_cancel_cb cancelled, void *cancel_ctx,
                            int32_t *ta_status)
{
    int frc = sheng_fpc_wait_finger_ex(c, timeout_ms, poll_ms, cancelled, cancel_ctx, ta_status);
    if (frc != 0) return frc;
    /* Finger present is observable from the REE IRQ, but capture/match stay in
     * the Goodix TA. Report capture rejected so BiometricKit shows a mismatch
     * / retry path instead of unlocking. */
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return 2;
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
    if (lost) *lost = st.irq_level ? 0 : 1;
    if (ta_status) *ta_status = 0;
    return 0;
}

int sheng_fpc_wait_release(sheng_fpc_client *c, unsigned max_ms)
{
    if (!c || c->fd < 0) return 1;
    uint64_t started = yudi_fp_monotonic_ms();
    while (yudi_fp_monotonic_ms() - started < max_ms) {
        int lost = 0;
        if (sheng_fpc_check_lost(c, &lost, NULL) == 0 && lost) return 0;
        usleep(50000);
    }
    return 1;
}

int sheng_fpc_prepare_enroll(sheng_fpc_client *c, int32_t *ta_status)
{
    (void)c;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_enroll_step(sheng_fpc_client *c, uint32_t *remaining, int32_t *ta_status)
{
    (void)c;
    if (remaining) *remaining = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_end_enroll(sheng_fpc_client *c, uint32_t *fid, int32_t *ta_status)
{
    (void)c;
    if (fid) *fid = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_begin_identify(sheng_fpc_client *c, uint32_t *enrolled_count, int32_t *ta_status)
{
    (void)c;
    if (enrolled_count) *enrolled_count = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_identify(sheng_fpc_client *c, uint32_t *matched_fid, uint32_t *matched,
                       int32_t *ta_status)
{
    (void)c;
    if (matched_fid) *matched_fid = 0;
    if (matched) *matched = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    /* Fail closed: IRQ edges and missing TA never become a match. */
    (void)yudi_fp_match_accepted(0, -1, 0, 0);
    return -1;
}

int sheng_fpc_identify_update(sheng_fpc_client *c, int *updated)
{
    (void)c;
    if (updated) *updated = 0;
    return -1;
}

int sheng_fpc_list(sheng_fpc_client *c, sheng_fpc_fid *out, uint32_t max, uint32_t *count,
                   int32_t *ta_status)
{
    (void)c;
    (void)out;
    (void)max;
    if (count) *count = 0;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_delete(sheng_fpc_client *c, uint32_t fid, int32_t *ta_status)
{
    (void)c;
    (void)fid;
    if (ta_status) *ta_status = YUDI_FP_TA_STATUS_BLOCKED;
    return -1;
}

int sheng_fpc_arm_bio_unlock(sheng_fpc_client *c)
{
    (void)c;
    return -1;
}

int sheng_fpc_add_acm_match(sheng_fpc_client *c, const sheng_fpc_acm_match *match)
{
    (void)c;
    (void)match;
    return -1;
}
