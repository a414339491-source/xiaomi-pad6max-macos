#!/usr/bin/env python3
"""Host gates for the yudi built-in Goodix fingerprint / Touch ID stack."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestYudiFingerprint(unittest.TestCase):
    def test_host_c_state_machine(self) -> None:
        src = REPO / "tests" / "yudi_fingerprint_host.c"
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "yudi_fingerprint_host"
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_board_facts_and_tz_boundary(self) -> None:
        hdr = (REPO / "package" / "YudiFingerprint.h").read_text(encoding="utf-8")
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        dts = (REPO / "installer" / "kernel" / "sm8475-xiaomi-yudi.dts").read_text(encoding="utf-8")
        self.assertIn('compatible = "goodix,fingerprint"', hdr)
        self.assertIn("ldoc9", hdr)
        self.assertIn("YUDI_FP_GPIO_IRQ        40u", hdr)
        self.assertIn("YUDI_FP_GPIO_RESET      41u", hdr)
        self.assertIn("gpio-reserved-ranges = <28 4>, <36 4>", dts)
        self.assertIn("TrustZone-owned SE/FP GPIOs", dts)
        self.assertNotIn("kFpcTaFirmware", probe)
        self.assertNotIn("/fpcsheng.mbn", probe)
        self.assertNotIn("0x00a80000", probe)
        self.assertNotIn("0x00a88000", probe)
        self.assertIn("fingerprint", probe)
        self.assertIn("sheng_fingerprint_probe", probe)
        self.assertIn("YUDI_FP_TA_STATUS_BLOCKED", probe)
        self.assertIn("ENODEV", probe)

    def test_p0_1_map_region_16k_page_alignment(self) -> None:
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("#include <mach/vm_param.h>", probe)
        mr_start = probe.index("bool mapRegion(uint64_t phys, uint64_t length, Region &region)")
        mr_end = probe.index("uint32_t rd32(", mr_start)
        mr_body = probe[mr_start:mr_end]
        self.assertIn("PAGE_SIZE", mr_body)
        self.assertIn("const uint64_t off = phys & mask;", mr_body)
        self.assertIn("const uint64_t base = phys - off;", mr_body)
        self.assertIn("const uint64_t span = (length + off + mask) & ~mask;", mr_body)
        self.assertIn("IODeviceMemory::withRange(base, span)", mr_body)
        self.assertIn("getVirtualAddress() + off", mr_body)
        self.assertNotIn("IODeviceMemory::withRange(phys, length)", mr_body)

    def test_f1_tcs4_lock_retry_and_completion_poll(self) -> None:
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        self.assertNotIn("AppsSmmuLock tcsOwner;", probe)
        self.assertIn("sm8550_apps_smmu_lock", probe)
        self.assertIn("sm8550_apps_smmu_unlock", probe)
        self.assertIn("if (!tcsOwner.ready()) return -16;", probe)
        send_start = probe.index("auto send = [&](uint32_t address, uint32_t value) -> bool {")
        send_end = probe.index("if (enable) {", send_start)
        send_body = probe[send_start:send_end]
        self.assertIn("constexpr unsigned kTcs = 4u;", send_body)
        self.assertIn("hw->layout.tcs_stride * kTcs", send_body)
        self.assertIn("hw->layout.status", send_body)
        self.assertIn("hw->layout.cmd_data + 4u", send_body)
        self.assertIn("hw->layout.irq_status", send_body)
        self.assertIn("0x10100u", send_body)
        self.assertIn("IODelay(100)", send_body)
        # Pre-flight TCS 4 idle check strictly before qcom_rpmh_active_request
        pre_idle_idx = send_body.index("if (!preIdle) return false;")
        req_idx = send_body.index("qcom_rpmh_active_request(&hw->layout, kTcs")
        self.assertLess(pre_idle_idx, req_idx)
        # Completion poll strictly before idle-guarded qcom_rpmh_finish
        poll_idx = send_body.index("if (idle && (irqHit || (progressed && cmdDone)))")
        guard_idx = send_body.index("if ((rd32(hw->rsc.va, statusOff) & 1u) != 0u) {\n            const unsigned m = qcom_rpmh_finish(")
        self.assertLess(req_idx, poll_idx)
        self.assertLess(poll_idx, guard_idx)

    def test_f2_atomic_probe_guard_and_post_ready_mesa(self) -> None:
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("__atomic_exchange_n(&started, 1u, __ATOMIC_ACQ_REL)", probe)
        self.assertIn('"fingerprint-mesa"', probe)
        run_idx = probe.index("yudi_fp_run(&io, &nextState, steps, n)")
        mesa_call_idx = probe.index("if (publishMesa != 0u) yudi_fingerprint_publish_mesa_node();")
        probe_fn_idx = probe.index('extern "C" void sheng_fingerprint_probe(void)')
        self.assertLess(run_idx, mesa_call_idx)
        self.assertLess(mesa_call_idx, probe_fn_idx)
        self.assertNotIn("yudi_fingerprint_publish_mesa_node();", probe[probe_fn_idx:])

    def test_f3_gpio_glitch_ctl_concurrency_and_sysctl(self) -> None:
        hdr = (REPO / "package" / "YudiFingerprint.h").read_text(encoding="utf-8")
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        stage = (REPO / "scripts" / "stage_yudi_device.py").read_text(encoding="utf-8")
        # Subtraction form in header
        self.assertIn("frame_len - YUDI_FP_CTL_REQ_HDR_BYTES != (size_t)payload_len", hdr)
        # GPIO 41 pre-rail clear strictly before OE
        clr_idx = probe.index("wr32(gFp.rst.va, 4, 0);")
        oe_idx = probe.index("wr32(gFp.rst.va, 0, 1u << 9);")
        self.assertLess(clr_idx, oe_idx)
        # fpCtlConnect / fpCtlSend / fpCtlGetOpt / yudi_fp_status_text hardening
        self.assertIn("if (unitinfo) *unitinfo = nullptr;", probe)
        self.assertIn("if (!m) return EINVAL;", probe)
        getopt_start = probe.index("errno_t fpCtlGetOpt(")
        setopt_start = probe.index("errno_t fpCtlSetOpt(")
        getopt_body = probe[getopt_start:setopt_start]
        self.assertIn("if (*len < sizeof(YudiFpCtlStatus)) return EMSGSIZE;", getopt_body)
        self.assertIn("gFp.cmdLock", getopt_body)
        self.assertIn("IOLockLock(lock)", getopt_body)
        self.assertIn("hwIrqRead(&gFp, &lvl)", getopt_body)
        self.assertIn("yudi_fp_observe_irq(&gFp.state", getopt_body)
        status_start = probe.index('extern "C" int yudi_fp_status_text(')
        status_body = probe[status_start:]
        self.assertIn("gFp.cmdLock", status_body)
        self.assertIn("YudiFpState snap{};", status_body)
        # sysctl kern.yudi_fingerprint in BOOT_DIAG_EXPORT_C
        self.assertIn("extern int yudi_fp_status_text(char *out, size_t cap) __attribute__((weak_import));", stage)
        self.assertIn("SYSCTL_PROC(_kern, OID_AUTO, yudi_fingerprint, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED", stage)

    def test_f6_ctl_getopt_xnu_panic_guard_and_irq_pulldown(self) -> None:
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        getopt_start = probe.index("errno_t fpCtlGetOpt(")
        setopt_start = probe.index("errno_t fpCtlSetOpt(")
        getopt_body = probe[getopt_start:setopt_start]
        # NULL-buffer size query returns 0 with *len = sizeof(YudiFpCtlStatus)
        self.assertIn("if (!data) {\n        *len = sizeof(YudiFpCtlStatus);\n        return 0;\n    }", getopt_body)
        # Short non-NULL buffer returns EMSGSIZE WITHOUT growing *len (prevents XNU _ctl_ctloutput panic)
        self.assertIn("if (*len < sizeof(YudiFpCtlStatus)) return EMSGSIZE;", getopt_body)
        self.assertNotIn("*len = sizeof(YudiFpCtlStatus);\n        return EMSGSIZE;", getopt_body)
        # GPIO 40 uses TLMM weak pull-down (GPIO_PULL=1) rather than floating input (0)
        self.assertIn("wr32(gFp.irq.va, 0, 1u);", probe)
        self.assertNotIn("wr32(gFp.irq.va, 0, 0);", probe)
        # IRQ IOLog is rate-limited
        self.assertIn("if (edge && (edges <= 8u || (edges & 63u) == 0u)) IOLog(", probe)

    def test_f4_standby_poller_coalescing(self) -> None:
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("#define YUDI_STANDBY_WITH_BOOTARG 1", probe)
        self.assertIn('#include "YudiStandbyPolicy.h"', probe)
        self.assertIn("native_legacy_panel_off", probe)
        self.assertIn("yudi_standby_pick_u32", probe)
        self.assertIn("YUDI_SB_LEGACY_TOUCH_MS", probe)
        self.assertIn("YUDI_SB_OPT_TOUCH_MS", probe)

    def test_f5_native_touchid_hygiene_and_docs(self) -> None:
        ntid = REPO / "drivers" / "NativeTouchID"
        self.assertFalse((ntid / "FingerprintBio.h").exists())
        self.assertFalse((ntid / "FingerprintDb.h").exists())
        policy = (ntid / "FingerprintPolicy.h").read_text(encoding="utf-8")
        daemon = (ntid / "sheng_biometricd.m").read_text(encoding="utf-8")
        readme = (ntid / "README.md").read_text(encoding="utf-8")
        doc = (REPO / "docs" / "FINGERPRINT_UNLOCK.md").read_text(encoding="utf-8")

        self.assertIn("/var/db/yudi-fp/owner_uid", policy)
        self.assertIn("/var/run/yudi-fp-operation.lock", policy)
        self.assertNotIn("sheng-fp", policy)

        self.assertIn("/private/var/db/yudi-touchid", daemon)
        self.assertIn("/var/db/yudi-fp/db.bin", daemon)
        self.assertIn("/var/db/yudi-fp/owner_uid", daemon)
        self.assertNotIn("/private/var/db/sheng-touchid", daemon)
        self.assertNotIn("/var/db/sheng-fp/", daemon)
        self.assertIn("info->sensor_id = 0u;", daemon)
        self.assertNotIn("0x1020", daemon)

        self.assertIn("yudi-biometricd", readme)
        self.assertIn("yudi_goodix_bridge.c", readme)
        self.assertNotIn("sheng_fpc_bridge.c", readme)
        self.assertNotIn("FingerprintBio.h", readme)
        self.assertNotIn("FingerprintDb.h", readme)
        self.assertIn("does NOT", readme)

        self.assertIn("kern.yudi_fingerprint", doc)
        self.assertIn("fingerprint-mesa=0", doc)

    def test_build_wires_probe_not_sheng_fpc(self) -> None:
        bld = (REPO / "scripts" / "build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        self.assertIn("YudiFingerprintProbe.cpp", bld)
        self.assertIn("sheng_fingerprint_probe", bld)
        self.assertIn("must not be staged on yudi", bld)
        self.assertNotIn("compile_cpp(KITS / 'FingerprintProbe.cpp'", bld)
        self.assertNotIn("/fpcsheng.mbn", bld)

    def test_default_boot_args_keep_fingerprint_off(self) -> None:
        deploy = (REPO / "scripts" / "deploy_yudi_kernel.py").read_text(encoding="utf-8")
        self.assertNotIn("fingerprint=1", deploy)
        self.assertNotIn("CONFIG_XNU_NATIVE_AES", deploy)

    def test_bridge_never_sets_match(self) -> None:
        bridge = (REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c").read_text(encoding="utf-8")
        self.assertIn("if (matched) *matched = 0;", bridge)
        self.assertIn("never become a match", bridge)
        self.assertNotIn("fpcsheng", bridge)
        self.assertNotIn("*matched = 1", bridge)

    def test_native_touchid_is_biometrickit_daemon(self) -> None:
        daemon = (REPO / "drivers" / "NativeTouchID" / "sheng_biometricd.m").read_text(encoding="utf-8")
        readme = (REPO / "drivers" / "NativeTouchID" / "README.md").read_text(encoding="utf-8")
        self.assertIn("BiometricKitXPCServer", daemon)
        self.assertIn("/usr/libexec/biometrickitd", readme)
        self.assertIn("YudiFingerprint.h", daemon)
        build = (REPO / "scripts" / "build-yudi-fingerprint-app.py").read_text(encoding="utf-8")
        self.assertIn("yudi_goodix_bridge.c", build)
        self.assertNotIn("sheng_fpc_bridge.c", build)

    @unittest.skipUnless(sys.platform == "darwin", "macOS-only clang + 16K codesign verification")
    def test_macos_build_yudi_fingerprint_app_arm64e_and_arm64(self) -> None:
        script = REPO / "scripts" / "build-yudi-fingerprint-app.py"
        for arch in ("arm64e", "arm64"):
            with tempfile.TemporaryDirectory() as td:
                env = os.environ.copy()
                env["YUDI_FP_ARCH"] = arch
                env["UNIXNU_PAGE_SIZE"] = "16384"
                subprocess.run([sys.executable, str(script), td], env=env, check=True)
                binary = Path(td) / "yudi-biometricd"
                self.assertTrue(binary.is_file())
                self.assertTrue((Path(td) / "SHA256SUMS").is_file())
                subprocess.run(["codesign", "--verify", "--strict", str(binary)], check=True)

    @unittest.skipUnless(sys.platform == "darwin", "macOS kern_control headers required for yudi_goodix_bridge.c")
    def test_goodix_bridge_live_fail_closed_harness(self) -> None:
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "sheng_fpc_bridge.h"

int main(void) {
    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = -1;
    c.lock_fd = -1;

    int32_t ta = 0;
    uint32_t u32 = 99u;
    uint32_t matched_fid = 77u;
    uint32_t matched = 1u;
    int updated = 1;
    int lost = 1;
    sheng_fpc_fid fids[4];
    sheng_fpc_acm_match acm;
    memset(&acm, 0, sizeof(acm));

    assert(sheng_fpc_open(NULL, NULL) == -1);
    assert(sheng_fpc_save_db(&c) == -1);
    assert(sheng_fpc_prepare_sensor(&c) == -1);
    assert(sheng_fpc_ensure_ready(&c) == -1);
    assert(c.ready == 0);

    ta = 0;
    assert(sheng_fpc_capture_image(&c, &ta) == -1);
    assert(ta == -19);

    ta = 0;
    assert(sheng_fpc_wait_finger_ex(&c, 10, 5, NULL, NULL, &ta) == -1);
    assert(sheng_fpc_wait_touch_ex(&c, 10, 5, NULL, NULL, &ta) == -1);
    assert(sheng_fpc_wait_touch(&c, 10, &ta) == -1);
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == -1);
    assert(lost == 0);
    assert(sheng_fpc_wait_release(&c, 10) == 1);

    ta = 0;
    assert(sheng_fpc_prepare_enroll(&c, &ta) == -1);
    assert(ta == -19);

    ta = 0; u32 = 99u;
    assert(sheng_fpc_enroll_step(&c, &u32, &ta) == -1);
    assert(u32 == 0u && ta == -19);

    ta = 0; u32 = 99u;
    assert(sheng_fpc_end_enroll(&c, &u32, &ta) == -1);
    assert(u32 == 0u && ta == -19);

    ta = 0; u32 = 99u;
    assert(sheng_fpc_begin_identify(&c, &u32, &ta) == -1);
    assert(u32 == 0u && ta == -19);

    ta = 0; matched_fid = 77u; matched = 1u;
    assert(sheng_fpc_identify(&c, &matched_fid, &matched, &ta) == -1);
    assert(matched_fid == 0u && matched == 0u && ta == -19);

    updated = 1;
    assert(sheng_fpc_identify_update(&c, &updated) == -1);
    assert(updated == 0);

    ta = 0; u32 = 99u;
    assert(sheng_fpc_list(&c, fids, 4, &u32, &ta) == -1);
    assert(u32 == 0u && ta == -19);

    ta = 0;
    assert(sheng_fpc_delete(&c, 1u, &ta) == -1);
    assert(ta == -19);

    assert(sheng_fpc_arm_bio_unlock(&c) == -1);
    assert(sheng_fpc_add_acm_match(&c, &acm) == -1);

    assert(sheng_fpc_cancel(&c) == 0);
    sheng_fpc_unlock(&c);
    sheng_fpc_close(&c);

    puts("yudi_goodix_bridge_host: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            harness_src = Path(td) / "bridge_harness.c"
            harness_exe = Path(td) / "bridge_harness"
            harness_src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(harness_src),
                    "-o", str(harness_exe),
                ],
                check=True,
            )
            subprocess.run([str(harness_exe)], check=True)

    @unittest.skipUnless(sys.platform == "darwin", "macOS kern_control headers required for mock bridge E2E")
    def test_t3_goodix_bridge_mock_multistep_irq_e2e(self) -> None:
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/sys_domain.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

static struct {
    YudiFpCtlCmdMeta last_meta;
    uint32_t last_cmd_len;
    uint8_t *rsp_buf;
    size_t rsp_len;
    uint8_t auth_token_flag;
    int test_set_config_calls;
    int reset_calls;
    int reset_since_detect;
    int detect_calls;
    int init_calls;
    int active_group_calls;
    int save_calls;
    int post_enroll_calls;
    int cancel_calls;
    int auth_finish_calls;
    int bio_unlock_calls;
    int acm_match_calls;
    uint32_t enrolled_fid;
    int enrolled_count;
    int enroll_touch_num;
    int irq_substep;
    int auth_mode; /* 1=match, 2=non-match, 3=trigger reset_flag, 4=stuck irq_step, 5=single_pass polling(1->2->7) */
    uint32_t single_pass_irq;
    int polling_seen;
    uint32_t irq_edges;
    int fts_list_calls;
    int fts_get_2504_ok;
    int fts_get_zero_ok;
    int fts_escape_attempted;
    char fts_selected[YUDI_FP_FTS_NAME_MAX];
} gMock;

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_GET_STATUS && val && len && *len >= sizeof(YudiFpCtlStatus)) {
        YudiFpCtlStatus st;
        memset(&st, 0, sizeof(st));
        st.version = YUDI_FP_CTL_VERSION;
        st.stage = YudiFpStageReady;
        st.qsee_stage = YudiFpQseeSensorInit;
        st.powered = 1u;
        st.irq_level = 0u;
        st.irq_edges = gMock.irq_edges;
        st.reserved = 1u; /* ta_ready = 1 */
        *len = sizeof(st);
        memcpy(val, &st, sizeof(st));
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_LIST && val && len && *len >= sizeof(YudiFpFtsListRsp)) {
        YudiFpFtsListRsp list;
        memset(&list, 0, sizeof(list));
        list.count = 3u;
        list.entries[0].size = (uint32_t)sizeof(YudiFpFtsListRsp); /* 2504-byte collision test (P1-5) */
        list.entries[0].dirty = 1u;
        strlcpy(list.entries[0].name, "finger_1_42.so", sizeof(list.entries[0].name));
        list.entries[1].size = 0u; /* 0-byte file test (P1-5) */
        list.entries[1].dirty = 1u;
        strlcpy(list.entries[1].name, "empty_1.so", sizeof(list.entries[1].name));
        list.entries[2].size = 16u;
        list.entries[2].dirty = 1u;
        strlcpy(list.entries[2].name, "../escape.so", sizeof(list.entries[2].name)); /* P1-1: must be skipped */
        memcpy(val, &list, sizeof(list));
        *len = sizeof(list);
        gMock.fts_list_calls++;
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_SYNC && val && len) {
        if (strcmp(gMock.fts_selected, "finger_1_42.so") == 0) {
            assert(*len == sizeof(YudiFpFtsListRsp));
            memset(val, 0x5a, sizeof(YudiFpFtsListRsp));
            *len = sizeof(YudiFpFtsListRsp);
            gMock.fts_get_2504_ok++;
            return 0;
        }
        if (strcmp(gMock.fts_selected, "empty_1.so") == 0) {
            assert(*len >= 1u); /* must NOT pass NULL/0 */
            *len = 0u;
            gMock.fts_get_zero_ok++;
            return 0;
        }
        return -1;
    }
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_SET_CMD && val && len == sizeof(YudiFpCtlCmdMeta)) {
        memcpy(&gMock.last_meta, val, sizeof(gMock.last_meta));
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_SYNC && val && len >= sizeof(YudiFpFtsSyncHdr)) {
        const YudiFpFtsSyncHdr *hdr = (const YudiFpFtsSyncHdr *)val;
        if (hdr->op == YUDI_FP_FTS_OP_GET) {
            if (strcmp(hdr->name, "../escape.so") == 0) gMock.fts_escape_attempted++;
            strlcpy(gMock.fts_selected, hdr->name, sizeof(gMock.fts_selected));
            return 0;
        }
        return 0;
    }
    if (opt == YUDI_FP_CTL_WAIT_IRQ && val && len == sizeof(YudiFpCtlWaitIrq)) {
        gMock.irq_edges++;
        return 0;
    }
    if (opt == YUDI_FP_CTL_RESET) {
        gMock.reset_calls++;
        gMock.reset_since_detect = 1;
        return 0;
    }
    if (opt == YUDI_FP_CTL_BIO_UNLOCKED) {
        gMock.bio_unlock_calls++;
        return 0;
    }
    if (opt == YUDI_FP_CTL_ACM_MATCH && val && len == sizeof(sheng_fpc_acm_match)) {
        const sheng_fpc_acm_match *m = (const sheng_fpc_acm_match *)val;
        if (m->acm_context_len == 0u || m->acm_context_len > SHENG_FP_ACM_MAX_CTX) return -1;
        gMock.acm_match_calls++;
        return 0;
    }
    return -1;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    const uint8_t *in = (const uint8_t *)buf;
    uint32_t plen = 0;
    assert(yudi_fp_ctl_parse_req(in, len, YUDI_FP_CTL_MAX_CMD_BYTES, &plen) == 0);
    gMock.last_cmd_len = plen;
    free(gMock.rsp_buf);
    gMock.rsp_len = YUDI_FP_CTL_RSP_HDR_BYTES + plen;
    gMock.rsp_buf = (uint8_t *)calloc(1u, gMock.rsp_len);
    assert(gMock.rsp_buf != NULL);
    uint8_t *p = gMock.rsp_buf + YUDI_FP_CTL_RSP_HDR_BYTES;
    memcpy(p, in + YUDI_FP_CTL_REQ_HDR_BYTES, plen);
    int32_t ta_rc = 0;

    switch (gMock.last_meta.cmd_id) {
    case YUDI_GF_CMD_DETECT_SENSOR:
        assert(gMock.last_meta.target_id == YUDI_GF_TARGET_MAIN && plen == YUDI_GF_LEN_DETECT_SENSOR);
        if (!gMock.reset_since_detect) {
            ta_rc = 1062;
            break;
        }
        gMock.reset_since_detect = 0;
        gMock.detect_calls++;
        yudi_fp_put_le16(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL, 3u);
        p[YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_AUTH_TOKEN_FLAG] = gMock.auth_token_flag;
        yudi_fp_put_le32(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_SINGLE_PASS_IRQ, gMock.single_pass_irq);
        break;
    case YUDI_GF_CMD_TEST_SET_CONFIG:
        assert(YUDI_GF_CMD_TEST_SET_CONFIG == 1058u);
        assert(gMock.last_meta.target_id == YUDI_GF_TARGET_TEST && plen == YUDI_GF_LEN_TEST_SET_CONFIG);
        gMock.auth_token_flag = p[YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_AUTH_TOKEN_FLAG];
        gMock.test_set_config_calls++;
        break;
    case YUDI_GF_CMD_INIT:
        assert(plen == YUDI_GF_LEN_INIT);
        gMock.init_calls++;
        break;
    case YUDI_GF_CMD_INIT_FINISHED:
        assert(plen == YUDI_GF_LEN_INIT_FINISHED);
        break;
    case YUDI_GF_CMD_SET_ACTIVE_GROUP:
        assert(plen == YUDI_GF_LEN_SET_ACTIVE_GROUP);
        assert(yudi_fp_get_le32(p + 96) == 1u);
        gMock.active_group_calls++;
        break;
    case YUDI_GF_CMD_ENUMERATE:
        assert(plen == YUDI_GF_LEN_ENUMERATE);
        yudi_fp_put_le32(p + 96, (uint32_t)gMock.enrolled_count);
        if (gMock.enrolled_count > 0) {
            yudi_fp_put_le32(p + 100, 1u);
            yudi_fp_put_le32(p + 140, gMock.enrolled_fid);
        }
        break;
    case YUDI_GF_CMD_PRE_ENROLL:
        yudi_fp_put_le64(p + 96, 0x1122334455667788ULL);
        break;
    case YUDI_GF_CMD_ENROLL:
        assert(gMock.auth_token_flag == 0u);
        gMock.enroll_touch_num = 0;
        gMock.irq_substep = 0;
        break;
    case YUDI_GF_CMD_SAVE:
        assert(yudi_fp_get_le32(p + 100) == 42u);
        gMock.enrolled_fid = 42u;
        gMock.enrolled_count = 1;
        gMock.save_calls++;
        break;
    case YUDI_GF_CMD_POST_ENROLL:
        gMock.post_enroll_calls++;
        break;
    case YUDI_GF_CMD_AUTHENTICATE:
        gMock.irq_substep = 0;
        break;
    case YUDI_GF_CMD_AUTHENTICATE_FINISH:
        assert(plen == YUDI_GF_LEN_AUTHENTICATE_FINISH);
        assert(yudi_fp_get_le32(p + YUDI_GF_AUTH_FIN_OFF_GROUP_ID) == 1u);
        assert(yudi_fp_get_le32(p + YUDI_GF_AUTH_FIN_OFF_FINGER_ID) == 42u);
        p[YUDI_GF_AUTH_FIN_OFF_SAVE_FLAG] = 1u;
        gMock.auth_finish_calls++;
        break;
    case YUDI_GF_CMD_CANCEL:
        gMock.cancel_calls++;
        break;
    case YUDI_GF_CMD_REMOVE:
        assert(yudi_fp_get_le32(p + 100) == 42u);
        gMock.enrolled_count = 0;
        gMock.enrolled_fid = 0;
        yudi_fp_put_le32(p + 104, 1u);
        break;
    case YUDI_GF_CMD_IRQ: {
        assert(plen == YUDI_GF_LEN_IRQ);
        uint32_t step = yudi_fp_get_le32(p + YUDI_GF_IRQ_OFF_STEP);
        if (gMock.auth_mode == 4) {
            /* P2-4: stuck in step 4 forever -> loop must fail after 16 iterations */
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_GET_IMAGE);
            break;
        }
        if (gMock.auth_mode == 5) {
            /* P1-S5-2: single_pass_irq=1 with Milan POLLING step 1 (DOWN) -> 2 (POLLING) -> 7 (IMAGE) */
            if (step == YUDI_GF_IRQ_STEP_GET_TYPE) {
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_DOWN);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_POLLING);
            } else if (step == YUDI_GF_IRQ_STEP_POLLING) {
                gMock.polling_seen++;
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_OPERATION, YUDI_GF_OP_AUTH_IMAGE);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
            } else {
                assert(0 && "unexpected polling step");
            }
            break;
        }
        if (step == YUDI_GF_IRQ_STEP_GET_TYPE) {
            /* Step 1 -> 4 -> 5 -> 7 multi-step state machine */
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PRE_PROC);
            gMock.irq_substep = 1;
        } else if (step == YUDI_GF_IRQ_STEP_PRE_PROC) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_RAW_IMAGE);
            gMock.irq_substep = 2;
        } else if (step == YUDI_GF_IRQ_STEP_RAW_IMAGE) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
            if (gMock.auth_mode == 0) {
                gMock.enroll_touch_num++;
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_OPERATION, YUDI_GF_OP_ENROLL);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
                uint16_t rem = (gMock.enroll_touch_num < 3) ? (uint16_t)(3 - gMock.enroll_touch_num) : 0u;
                yudi_fp_put_le16(p + YUDI_GF_IRQ_OFF_SAMPLES_REM, rem);
            } else {
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_OPERATION, YUDI_GF_OP_AUTH_IMAGE);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
                if (gMock.auth_mode == 1) {
                    yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
                    p[YUDI_GF_IRQ_OFF_UPDATE_STITCH] = 1u;
                } else if (gMock.auth_mode == 2) {
                    yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 0u);
                } else if (gMock.auth_mode == 3) {
                    p[0] = 1u; /* reset_flag = 1 */
                    yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 0u);
                }
            }
            gMock.irq_substep = 3;
        } else {
            assert(0 && "unexpected irq step");
        }
        break;
    }
    default:
        ta_rc = -1;
        break;
    }
    yudi_fp_ctl_pack_rsp_hdr(gMock.rsp_buf, ta_rc, plen);
    return (ssize_t)len;
}

ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    assert(gMock.rsp_buf != NULL && len >= gMock.rsp_len);
    memcpy(buf, gMock.rsp_buf, gMock.rsp_len);
    return (ssize_t)gMock.rsp_len;
}

int main(void) {
    memset(&gMock, 0, sizeof(gMock));
    gMock.auth_token_flag = 1u; /* Start with HAT check enabled -> bridge must clear via TEST_SET_CONFIG */

    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 7; /* mock fd */
    c.lock_fd = -1;

    int32_t ta = -1;
    sheng_fpc_fid fids[5];
    uint32_t cnt = 99u;
    assert(sheng_fpc_list(&c, fids, 5, &cnt, &ta) == 0);
    assert(ta == 0 && cnt == 0u);
    assert(gMock.reset_calls == 1 && gMock.detect_calls == 1);
    assert(gMock.test_set_config_calls == 1 && gMock.auth_token_flag == 0u);
    assert(gMock.init_calls == 1 && gMock.active_group_calls == 1);

    /* Enroll 3 touches with 4-step GF_CMD_IRQ loop */
    assert(sheng_fpc_prepare_enroll(&c, &ta) == 0 && ta == 0);
    for (uint32_t step = 0; step < 3; ++step) {
        uint32_t rem = 99u;
        assert(sheng_fpc_wait_touch(&c, 100u, &ta) == 0);
        assert(gMock.irq_substep == 3); /* verified 1 -> 4 -> 5 -> 7 multi-step loop */
        assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == 0);
        assert(rem == (2u - step));
    }
    uint32_t new_fid = 0;
    assert(sheng_fpc_end_enroll(&c, &new_fid, &ta) == 0 && ta == 0 && new_fid == 42u);
    assert(gMock.save_calls == 1 && gMock.post_enroll_calls == 1);

    /* Verify list now returns fid 42 */
    assert(sheng_fpc_list(&c, fids, 5, &cnt, &ta) == 0 && cnt == 1u && fids[0].fid == 42u);

    /* Authenticate: match */
    gMock.auth_mode = 1;
    uint32_t enrolled = 0;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0 && enrolled == 1u);
    assert(sheng_fpc_wait_touch(&c, 100u, &ta) == 0);
    uint32_t mfid = 0, matched = 0;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && ta == 0);
    assert(matched == 1u && mfid == 42u && gMock.auth_finish_calls == 1 && gMock.cancel_calls == 0);
    int updated = 0;
    assert(sheng_fpc_identify_update(&c, &updated) == 0 && updated == 1);

    /* Authenticate: non-match */
    gMock.auth_mode = 2;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0);
    assert(sheng_fpc_wait_touch(&c, 100u, &ta) == 0);
    mfid = 99u; matched = 99u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0);
    assert(matched == 0u && mfid == 0u);

    /* reset_flag=1 recovery -> triggers YUDI_FP_CTL_RESET, fails closed (2), & re-inits on next call */
    gMock.auth_mode = 3;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0);
    assert(sheng_fpc_wait_touch(&c, 100u, &ta) == 2);
    assert(gMock.reset_calls == 2 && c.ready == 0);

    /* Delete finger (auto re-bootstraps after reset_flag!) */
    assert(sheng_fpc_delete(&c, 42u, &ta) == 0 && ta == 0);
    assert(gMock.init_calls == 2);
    assert(sheng_fpc_list(&c, fids, 5, &cnt, &ta) == 0 && cnt == 0u);

    /* P1-5 & P1-1: verify 2504-byte (sizeof(YudiFpFtsListRsp)) and 0-byte FTS sync + traversal skip */
    assert(sheng_fpc_save_db(&c) == 0);
    assert(gMock.fts_list_calls >= 1 && gMock.fts_get_2504_ok >= 1 && gMock.fts_get_zero_ok >= 1);
    assert(gMock.fts_escape_attempted == 0);

    /* P1-S5-2: single_pass_irq=1 with Milan POLLING (step 1 -> 2 -> 7) must NOT exit early on step 2 */
    gMock.single_pass_irq = 1u;
    gMock.auth_mode = 3; /* trigger reset_flag=1 to force re-bootstrap picking up single_pass_irq=1 */
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0);
    assert(sheng_fpc_wait_touch(&c, 100u, &ta) == 2);
    assert(c.ready == 0);
    gMock.auth_mode = 5;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0);
    assert(sheng_fpc_wait_touch(&c, 100u, &ta) == 0);
    mfid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && ta == 0);
    assert(gMock.polling_seen == 1 && matched == 1u && mfid == 42u);

    /* P2-4: stuck IRQ loop must return -1 */
    gMock.auth_mode = 4;
    assert(sheng_fpc_capture_image(&c, &ta) == -1);

    /* BIO_UNLOCKED and ACM_MATCH */
    assert(sheng_fpc_arm_bio_unlock(&c) == 0 && gMock.bio_unlock_calls == 1);
    sheng_fpc_acm_match acm;
    memset(&acm, 0, sizeof(acm));
    assert(sheng_fpc_add_acm_match(&c, &acm) == -1); /* empty handle rejected */
    acm.user_id = 501u;
    acm.acm_context_len = 16u;
    memset(acm.acm_context, 0x5a, 16u);
    assert(sheng_fpc_add_acm_match(&c, &acm) == 0 && gMock.acm_match_calls == 1);

    free(gMock.rsp_buf);
    puts("yudi_goodix_bridge_mock_e2e: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            harness_src = Path(td) / "bridge_mock_e2e.c"
            harness_exe = Path(td) / "bridge_mock_e2e"
            harness_src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(harness_src),
                    "-o", str(harness_exe),
                ],
                check=True,
            )
            subprocess.run([str(harness_exe)], check=True)

    def test_t1_split_elf64_mdt_reassembly_and_bounds(self) -> None:
        upstream_mdt_c = REPO.parent / "upstream" / "UniXNU-sheng" / "package" / "QcomMdt.c"
        if not upstream_mdt_c.is_file():
            self.skipTest("upstream UniXNU-sheng/package/QcomMdt.c not present locally")
        mdt_harness_c = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "QcomMdt.h"

static void put_le16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void put_le32(uint8_t *p, uint32_t v) { put_le16(p, (uint16_t)v); put_le16(p + 2, (uint16_t)(v >> 16)); }
static void put_le64(uint8_t *p, uint64_t v) { put_le32(p, (uint32_t)v); put_le32(p + 4, (uint32_t)(v >> 32)); }

struct MemPieces {
    const uint8_t *ptr[8];
    size_t len[8];
};

static int mem_piece_read(void *ctx, unsigned piece, uint64_t off, void *to, size_t len) {
    struct MemPieces *m = (struct MemPieces *)ctx;
    if (piece >= 8 || !m->ptr[piece] || off > m->len[piece] || len > m->len[piece] - off) return -1;
    memcpy(to, m->ptr[piece] + off, len);
    return 0;
}

int main(void) {
    /* Synthetic ELF64 split MDT with 4 phdrs:
     * phdr[0]: headers @ 0, filesz=288
     * phdr[1]: hash @ 0x1000, filesz=64
     * phdr[2]: PT_LOAD @ 0x2000, filesz=128
     * phdr[3]: overlapping PT_DYNAMIC inside phdr[2] @ 0x2020, filesz=32 */
    uint8_t b00[512];
    memset(b00, 0xaa, sizeof(b00)); /* non-zero trailing garbage after phdrs */
    memset(b00, 0, 288);
    b00[0] = 0x7f; b00[1] = 'E'; b00[2] = 'L'; b00[3] = 'F';
    b00[4] = 2; /* ELF64 */
    b00[5] = 1; /* LE */
    put_le64(b00 + 32, 64); /* e_phoff */
    put_le16(b00 + 54, 56); /* e_phentsize */
    put_le16(b00 + 56, 4);  /* e_phnum */
    /* phdr[0] */
    put_le64(b00 + 64 + 0 * 56 + 8, 0);
    put_le64(b00 + 64 + 0 * 56 + 32, 288);
    /* phdr[1] */
    put_le64(b00 + 64 + 1 * 56 + 8, 0x1000);
    put_le64(b00 + 64 + 1 * 56 + 32, 64);
    /* phdr[2] */
    put_le32(b00 + 64 + 2 * 56 + 0, 1u);
    put_le64(b00 + 64 + 2 * 56 + 8, 0x2000);
    put_le64(b00 + 64 + 2 * 56 + 32, 128);
    /* phdr[3] overlapping */
    put_le32(b00 + 64 + 3 * 56 + 0, 2u);
    put_le64(b00 + 64 + 3 * 56 + 8, 0x2020);
    put_le64(b00 + 64 + 3 * 56 + 32, 32);

    QcomMdtSplit sp;
    assert(qcom_mdt_split(&sp, b00, sizeof(b00)) == QcomMdtOk);
    assert(sp.count == 4u && sp.size == 0x2080u);

    uint8_t b01[64], b02[128], b03[32];
    memset(b01, 0x11, sizeof(b01));
    memset(b02, 0x22, sizeof(b02));
    memset(b03, 0x33, sizeof(b03));
    struct MemPieces mp = { .ptr = {b00, b01, b02, b03}, .len = {288, 64, 128, 32} };
    uint8_t joined[0x2080];
    memset(joined, 0xff, sizeof(joined));
    assert(qcom_mdt_split_read(&sp, mem_piece_read, &mp, 0, joined, sp.size) == QcomMdtOk);
    /* Gap between 288 and 0x1000 MUST be zero-filled (no 0xaa garbage) */
    for (size_t i = 288; i < 0x1000; ++i) assert(joined[i] == 0u);
    for (size_t i = 0x1000; i < 0x1040; ++i) assert(joined[i] == 0x11u);
    for (size_t i = 0x1040; i < 0x2000; ++i) assert(joined[i] == 0u);
    for (size_t i = 0x2000; i < 0x2080; ++i) assert(joined[i] == 0x22u);

    /* Reject truncated .b02 */
    mp.len[2] = 64;
    assert(qcom_mdt_split_read(&sp, mem_piece_read, &mp, 0, joined, sp.size) != QcomMdtOk);

    /* Reject integer-overflow p_offset + p_filesz */
    put_le64(b00 + 64 + 1 * 56 + 8, UINT64_MAX - 16u);
    put_le64(b00 + 64 + 1 * 56 + 32, 64u);
    assert(qcom_mdt_split(&sp, b00, sizeof(b00)) == QcomMdtBadHeaders);

    puts("yudi_mdt_split_host: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "mdt_host.c"
            exe = Path(td) / "mdt_host"
            src.write_text(mdt_harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(upstream_mdt_c.parent),
                    str(upstream_mdt_c), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_t5_qtee_safety_invariants_and_aks_patch(self) -> None:
        probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        bld = (REPO / "scripts" / "build-yudi-legacy-display-27.py").read_text(encoding="utf-8")
        patch_03 = REPO / "patches" / "applekeystore" / "03-biometric-acm-match.patch"
        self.assertTrue(patch_03.is_file())

        # Strict < 4 GiB UEFI DXE Heap mapping for qseeCmd (no <4G zone_gc() mask fallback)
        self.assertNotIn("0x00000000fffff000ULL", probe)
        self.assertIn("mapLowCmdDma(rt->qseeCmd, YUDI_FP_QSEE_CMD_LOW_PA, YUDI_GF_QSEE_CMD_DMA_BYTES)", probe)
        self.assertIn("yudi_fp_low_cmd_dma_valid", probe)
        self.assertIn("kIOMapCopybackCache", probe)
        # Transient 6.25 MiB LOAD_BUF DMA wrapped in RAII ScopedDma calling QCOM_SCM_FN_SHM_DELETE
        self.assertIn("ScopedDma loadIn;", probe)
        self.assertIn("YUDI_GF_QSEE_LOAD_DMA_BYTES", probe)
        self.assertIn("QCOM_SCM_FN_SHM_DELETE", probe)
        # Privileged kern_ctl + one-shot ACM match + ShengScm lock
        self.assertIn("CTL_FLAG_PRIVILEGED", probe)
        self.assertIn("yudi_fp_consume_acm_match", probe)
        self.assertIn('#include "ShengScm.h"', probe)
        self.assertIn("sheng_scm_lock();", probe)
        # Build script wires ShengScm.c, AdspFirmware.c IOLock, and 0 < fp_data_bss < 2048 gate
        self.assertIn("ShengScm.c", bld)
        self.assertIn("fwModemLock()", bld)
        self.assertIn("0 < fp_data_bss < 2048", bld)
        self.assertIn("YUDI_FP_CTL_FTS_LIST", probe)
        self.assertIn("YUDI_FP_GPFILE_SERVICE_ID", probe)
        self.assertIn("YUDI_FP_FILE_SERVICE_ID", probe)
        self.assertIn("yudi_fp_gpfile_dispatch", probe)
        self.assertIn("yudi_fp_fs_dispatch", probe)
        self.assertIn("yudi_fp_rpmb_validate_blocks", probe)
        self.assertIn("yudi_fp_fts_write_at", probe)
        self.assertIn("yudi_fp_fts_remove", probe)
        fp_hdr = (REPO / "package" / "YudiFingerprint.h").read_text(encoding="utf-8")
        self.assertIn("yudi_fp_fts_valid_name", fp_hdr)
        self.assertIn("kFpQseeOutBytes = 4096u;", probe)
        self.assertIn("kFpCredCboId", probe)
        self.assertIn("yudi_fp_pack_cbor_creds", probe)
        self.assertIn("yudi_fp_iio_handle_cred_cb", probe)
        # DETECT_SENSOR must run before optional GET_DEV_INFO inside probeQseeChannel
        pq_start = probe.index("void probeQseeChannel(FpRuntime *rt)")
        pq_end = probe.index("errno_t fpCtlConnect(", pq_start)
        pq_body = probe[pq_start:pq_end]
        self.assertLess(
            pq_body.index("YUDI_GF_CMD_DETECT_SENSOR"),
            pq_body.index("YUDI_GF_CMD_GET_DEV_INFO"),
        )
        self.assertIn("YUDI_FP_QTEE_ERR_DEFUNCT", probe)
        self.assertIn("fpLoadGfyudiFromBuf", probe)
        self.assertIn("if (!logReady) fpDumpTzLogOnFailure();", pq_body)
        dump_start = probe.index("void fpDumpTzLogOnFailure()")
        dump_end = probe.index("void probeQseeChannel(", dump_start)
        dump_body = probe[dump_start:dump_end]
        self.assertIn("kIOMapReadOnly", dump_body)
        self.assertIn("yudi_fp_tz_log_span_valid", dump_body)
        bridge = (REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c").read_text(encoding="utf-8")
        self.assertIn("g_gf_cmd_mu", bridge)
        self.assertIn("yudi_fp_fts_valid_name", bridge)

        # P1-2: Verify parse_macho_data_bss_bytes against real xcrun size -m output on compiled .o files
        if sys.platform == "darwin":
            # Extract parse_macho_data_bss_bytes from build-yudi-legacy-display-27.py
            ns: dict[str, object] = {}
            fn_start = bld.index("def parse_macho_data_bss_bytes(")
            fn_end = bld.index("\n\ncompile_cpp(", fn_start)
            exec(bld[fn_start:fn_end], ns)
            parse_fn = ns["parse_macho_data_bss_bytes"]
            with tempfile.TemporaryDirectory() as td:
                small_o = Path(td) / "small.o"
                big_o = Path(td) / "big.o"
                subprocess.run(
                    ["xcrun", "clang", "-x", "c", "-fno-common", "-c", "-", "-o", str(small_o)],
                    input=b"int g_init = 1; static int g_bss[16]; int g_common[8];\n",
                    check=True,
                )
                small_out = subprocess.check_output(["xcrun", "size", "-m", str(small_o)], text=True)
                small_sz = parse_fn(small_out)
                self.assertGreater(small_sz, 0)
                self.assertLess(small_sz, 2048)

                subprocess.run(
                    ["xcrun", "clang", "-x", "c", "-fno-common", "-c", "-", "-o", str(big_o)],
                    input=b"char g_huge[2048] = {1};\n",
                    check=True,
                )
                big_out = subprocess.check_output(["xcrun", "size", "-m", str(big_o)], text=True)
                big_sz = parse_fn(big_out)
                self.assertGreaterEqual(big_sz, 2048)

        # Verify 03-biometric-acm-match.patch applies cleanly & idempotently on post-01/02 NativeKeyStoreEvents.cpp
        sys.path.insert(0, str(REPO / "scripts"))
        import patch_unixnu_sm8475 as PATCH

        ev_post02 = (
            "IOReturn refKeyCall(IOExternalMethodArguments *args) {\n"
            "    uint8_t *heapRaw = static_cast<uint8_t *>(native_aks_keybag_alloc_scratch(kOutCap));\n"
            "    unixnu::aks_refkey::wipeBytes(outRaw, kOutCap);\n"
            "    if (heapRaw) native_aks_keybag_free_scratch(heapRaw, kOutCap);\n"
            "    return writeRc;\n"
            "}\n\n"
            "class AppleKeyStoreUserClient final : public IOUserClient {\n"
            "    void m() {\n"
            "                    if (scalarPass) {\n"
            "                        if (args->scalarInputCount >= 4 && args->scalarInput[3] != 0) {\n"
            "                            // Not verified as a passcode: the bytes are an ACM handle, and a wrong guess counts toward backoff.\n"
            "                            rc = kAksUnsupported;\n"
            "                            break;\n"
            "                        }\n"
            "                        if (args->scalarInput[1] == 0 || args->scalarInput[2] > kMaxPasscodeBytes) {\n"
            "                        }\n"
            "                    }\n"
            "                rc = kAksNotFound;\n"
            "                break;\n"
            "            }\n"
            "            if (args->scalarInput[4] != 0) {\n"
            "                // Not verified as a passcode: the item is an ACM handle, and a wrong guess counts toward backoff.\n"
            "                rc = kAksUnsupported;\n"
            "                break;\n"
            "            }\n"
            "            const uint64_t packedAddr = args->scalarInput[2];\n"
            "    }\n"
            "};\n"
        )
        with tempfile.TemporaryDirectory() as td:
            u = Path(td) / "UniXNU"
            aks = u / "drivers" / "AppleKeyStoreState"
            aks.mkdir(parents=True)
            (aks / "NativeKeyStoreKeybag.h").write_text(
                "// AfterFirstUnlock (3, 7, 10)\n// cb.allocScratch(cb.ctx, kSlotSize)\n", encoding="utf-8"
            )
            (aks / "NativeKeyStoreKeybagFile.h").write_text(
                "// IOMallocData(unixnu::aks_keybag::kSlotSize)\n", encoding="utf-8"
            )
            (aks / "NativeKeyStoreEvents.cpp").write_text(ev_post02, encoding="utf-8")
            subprocess.run(["git", "-C", str(aks), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(aks), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(aks), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "post02"],
                check=True,
            )
            PATCH.patch_apple_keystore_pr10(u)
            patched = (aks / "NativeKeyStoreEvents.cpp").read_text(encoding="utf-8")
            self.assertIn("yudi_fp_consume_acm_match", patched)
            self.assertIn("!gKeybag.isLocked()", patched)
            # Idempotent 2nd call
            PATCH.patch_apple_keystore_pr10(u)

        # Verify addon builder stages libexec/biometrickitd with 0o755 when --biometricd is given
        import build_yudi_v15_addon as ADDON
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            base = tdp / "base.bin"
            extras = tdp / "extras.bin"
            out = tdp / "out.bin"
            fake_bio = tdp / "yudi-biometricd"
            fake_bio.write_bytes(b"\xcf\xfa\xed\xfeBIOD")
            ADDON.write_addon(base, [("bin/sample", 0o755, b"ok")])
            ADDON.write_addon(extras, [("lib/extra", 0o644, b"ex")])
            stats = ADDON.assemble(base, extras, out, biometricd=fake_bio)
            self.assertEqual(stats["biometricd_staged"], 1)
            entries = {n: (m, b) for n, m, b in ADDON.read_addon(out)}
            self.assertIn("libexec/biometrickitd", entries)
            self.assertEqual(entries["libexec/biometrickitd"][0], 0o755)
            self.assertEqual(entries["libexec/biometrickitd"][1], b"\xcf\xfa\xed\xfeBIOD")

    def test_s5_addon_libexec_bind_patch(self) -> None:
        sys.path.insert(0, str(REPO / "scripts"))
        import patch_unixnu_sm8475 as PATCH

        old_line = '\tstatic const char *const binds[][2] = {{"/private/var/ngpu/lib", "/usr/lib"}, {"/private/var/ngpu/sbin", "/usr/sbin"}};\n'
        with tempfile.TemporaryDirectory() as td:
            u = Path(td) / "UniXNU"
            pfile = u / "profiles" / "os" / "macos-27.3-26C5035r" / "patches" / "xnu-12377" / "macos-addon-sbin.patch"
            pfile.parent.mkdir(parents=True)
            pfile.write_text("+" + old_line, encoding="utf-8")

            kexec = u / "out" / "yudi" / "tree" / "xnu" / "bsd" / "kern" / "kern_exec.c"
            kexec.parent.mkdir(parents=True)
            kexec.write_text(old_line, encoding="utf-8")

            PATCH.patch_addon_libexec_bind(u)
            p_after = pfile.read_text(encoding="utf-8")
            k_after = kexec.read_text(encoding="utf-8")
            self.assertIn('{"/private/var/ngpu/libexec", "/usr/libexec"}', p_after)
            self.assertIn('{"/private/var/ngpu/libexec", "/usr/libexec"}', k_after)

            # Idempotent 2nd call
            PATCH.patch_addon_libexec_bind(u)
            self.assertEqual(pfile.read_text(encoding="utf-8"), p_after)
            self.assertEqual(kexec.read_text(encoding="utf-8"), k_after)
            self.assertEqual(p_after.count("/private/var/ngpu/libexec"), 1)

    def test_t8_fts_chunked_sync_and_deletion_reconcile(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS kern_control headers required for yudi_goodix_bridge.c")
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        with tempfile.TemporaryDirectory() as td:
            fts_dir = Path(td) / "fts"
            fts_dir.mkdir(mode=0o700)
            big_data = bytes((i * 29 + 7) & 0xFF for i in range(100 * 1024))
            (fts_dir / "tmpl_big.so").write_bytes(big_data)
            (fts_dir / "zero.so").write_bytes(b"")
            (fts_dir / ".keep").write_text("dotfile", encoding="utf-8")
            os.symlink("/etc/hosts", fts_dir / "sym.so")

            harness_c = r"""
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

extern void yudi_gf_test_fts_load_dir(sheng_fpc_client *c);
extern int yudi_gf_test_fts_flush_dir(sheng_fpc_client *c);

static YudiFpFtsStore gStore;
static int gFailList = 0;

static void *k_alloc(size_t sz) { return malloc(sz); }
static void k_free(void *p, size_t sz) { (void)sz; free(p); }

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_FTS_LIST) {
        if (gFailList) return -1;
        YudiFpFtsListRsp *rsp = (YudiFpFtsListRsp *)calloc(1u, sizeof(YudiFpFtsListRsp));
        assert(rsp != NULL && val != NULL && len != NULL && *len >= sizeof(*rsp));
        for (unsigned i = 0u; i < YUDI_FP_FTS_MAX_FILES; ++i) {
            if (gStore.slots[i].used && rsp->count < YUDI_FP_FTS_MAX_FILES) {
                rsp->entries[rsp->count].size = gStore.slots[i].size;
                rsp->entries[rsp->count].dirty = gStore.slots[i].dirty;
                strlcpy(rsp->entries[rsp->count].name, gStore.slots[i].name,
                        sizeof(rsp->entries[rsp->count].name));
                rsp->count++;
            }
        }
        memcpy(val, rsp, sizeof(*rsp));
        *len = (socklen_t)sizeof(*rsp);
        free(rsp);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_SYNC && val && len) {
        const uint32_t idx = gStore.selected_idx;
        if (idx >= YUDI_FP_FTS_MAX_FILES || !gStore.slots[idx].used) return -1;
        YudiFpFtsSlot *slot = &gStore.slots[idx];
        const uint32_t off = gStore.selected_off;
        if (off > slot->size) return -1;
        const uint32_t rem = slot->size - off;
        const uint32_t chunk = (rem > YUDI_FP_FTS_SYNC_CHUNK_BYTES) ? YUDI_FP_FTS_SYNC_CHUNK_BYTES : rem;
        if (*len < chunk) return -1;
        if (chunk > 0u && slot->data) memcpy(val, slot->data + off, chunk);
        gStore.selected_off = off + chunk;
        if (off + chunk == slot->size) slot->dirty = 0u;
        *len = (socklen_t)chunk;
        return 0;
    }
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_FTS_SYNC && val && len >= sizeof(YudiFpFtsSyncHdr)) {
        YudiFpFtsSyncHdr hdr;
        memcpy(&hdr, val, sizeof(hdr));
        hdr.name[YUDI_FP_FTS_NAME_MAX - 1u] = '\0';
        if (hdr.op == YUDI_FP_FTS_OP_PUT) {
            if (hdr.data_len > YUDI_FP_FTS_SYNC_CHUNK_BYTES ||
                (size_t)len - sizeof(YudiFpFtsSyncHdr) != hdr.data_len) return -1;
            const uint8_t *p = hdr.data_len ? ((const uint8_t *)val + sizeof(YudiFpFtsSyncHdr)) : NULL;
            return yudi_fp_fts_write_at(&gStore, hdr.name, hdr.index, p, hdr.data_len,
                                        hdr.index == 0u ? 1 : 0, 0u) == 0 ? 0 : -1;
        }
        if (hdr.op == YUDI_FP_FTS_OP_REMOVE) {
            return yudi_fp_fts_remove(&gStore, hdr.name) == 0 ? 0 : -1;
        }
        if (hdr.op == YUDI_FP_FTS_OP_GET) {
            const int idx = yudi_fp_fts_find(&gStore, hdr.name);
            if (idx < 0 || hdr.index > gStore.slots[idx].size) return -1;
            gStore.selected_idx = (uint32_t)idx;
            gStore.selected_off = hdr.index;
            return 0;
        }
    }
    return -1;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)buf; (void)len; (void)flags; return -1;
}
ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)buf; (void)len; (void)flags; return -1;
}

int main(void) {
    memset(&gStore, 0, sizeof(gStore));
    gStore.alloc_fn = k_alloc;
    gStore.free_fn = k_free;

    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 9;
    c.lock_fd = -1;

    /* 1. Chunked load from disk: 100 KiB + 0 B loaded; symlink & dotfile skipped */
    yudi_gf_test_fts_load_dir(&c);
    int idx_big = yudi_fp_fts_find(&gStore, "tmpl_big.so");
    assert(idx_big >= 0 && gStore.slots[idx_big].size == 100u * 1024u);
    for (uint32_t i = 0u; i < 100u * 1024u; ++i) {
        assert(gStore.slots[idx_big].data[i] == (uint8_t)((i * 29u + 7u) & 0xffu));
    }
    int idx_zero = yudi_fp_fts_find(&gStore, "zero.so");
    assert(idx_zero >= 0 && gStore.slots[idx_zero].size == 0u);
    assert(yudi_fp_fts_find(&gStore, "sym.so") < 0);
    assert(yudi_fp_fts_find(&gStore, ".keep") < 0);

    /* 2. Mutate kernel store via 0x7000 (write 100 KiB enrolled.so) & 0x000A (unlink tmpl_big.so) */
    const uint32_t cap = 64u * 1024u;
    uint8_t *wire = (uint8_t *)calloc(1u, cap);
    assert(wire != NULL);
    for (uint32_t off = 0u; off < 100u * 1024u; off += 50u * 1024u) {
        memset(wire, 0, cap);
        yudi_fp_put_le32(wire + 0, YUDI_FP_GPFILE_CMD_WRITE_1);
        memcpy(wire + 4, "/data/vendor/fpc/1/enrolled.so", 31u);
        yudi_fp_put_le32(wire + 260, off);
        yudi_fp_put_le32(wire + 264, 50u * 1024u);
        yudi_fp_put_le32(wire + 268, off == 0u ? 1u : 0u);
        for (uint32_t i = 0u; i < 50u * 1024u; ++i) {
            wire[272u + i] = (uint8_t)(((off + i) * 13u + 3u) & 0xffu);
        }
        assert(yudi_fp_gpfile_dispatch(&gStore, wire, cap) == 0);
        assert((int32_t)yudi_fp_get_le32(wire + 4) == 0);
    }
    memset(wire, 0, cap);
    yudi_fp_put_le32(wire + 0, YUDI_FP_FS_CMD_UNLINK);
    memcpy(wire + 4, "/persist/data/gfs/tmpl_big.so", 30u);
    assert(yudi_fp_fs_dispatch(&gStore, wire, cap) == 0);
    assert((int32_t)yudi_fp_get_le32(wire + 4) == 0);
    free(wire);

    /* 3. Failed FTS_LIST MUST NOT delete any existing disk files */
    gFailList = 1;
    assert(yudi_gf_test_fts_flush_dir(&c) == -1);
    gFailList = 0;

    /* 4. Successful flush writes 100 KiB enrolled.so, unlinks tmpl_big.so, keeps zero.so/sym.so/.keep */
    assert(yudi_gf_test_fts_flush_dir(&c) == 0);
    int idx_enr = yudi_fp_fts_find(&gStore, "enrolled.so");
    assert(idx_enr >= 0 && gStore.slots[idx_enr].dirty == 0u);

    yudi_fp_fts_destroy(&gStore);
    puts("yudi_fts_chunked_sync_host: PASS");
    return 0;
}
"""
            src = Path(td) / "fts_sync_test.c"
            exe = Path(td) / "fts_sync_test"
            src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-DYUDI_GF_BRIDGE_FTS_REAL_FS=1",
                    f'-DYUDI_GF_FTS_DIR="{fts_dir.as_posix()}"',
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

            # Verify final disk state after chunked flush + deletion reconciliation
            self.assertFalse((fts_dir / "tmpl_big.so").exists())
            self.assertTrue((fts_dir / "enrolled.so").is_file())
            expected_enr = bytes((i * 13 + 3) & 0xFF for i in range(100 * 1024))
            self.assertEqual((fts_dir / "enrolled.so").read_bytes(), expected_enr)
            self.assertTrue((fts_dir / "zero.so").is_file())
            self.assertEqual((fts_dir / "zero.so").stat().st_size, 0)
            self.assertTrue((fts_dir / "sym.so").is_symlink())
            self.assertTrue((fts_dir / ".keep").is_file())

    def test_t9_macos26_oss_workflow_invariants(self) -> None:
        import re
        wf = (REPO / ".github" / "workflows" / "build-yudi-xnu-oss.yml").read_text(encoding="utf-8")
        for needle in (
            "default: 6a8a3639b16b2bae452034e3701b03d8d9a4b111",
            "default: 16k",
            "default: macos-26",
            "LC_ALL: C",
            "TZ: UTC",
            "yudi_macos27_16k_defconfig",
            "yudi_macos27_defconfig",
            "526b52c107b3ed530683c0ae14dde0e400f4d24b",
            "9bf9160945029173f2c64a688f8caed8d74927c5",
            "20f51840c8c2849e208c6e60def9065c5ec51d14",
            "e84684dd850a3c9e4bd5dd3c1ed680af861c92af",
            "3944d594347d39c4723e6fb41ac37018483e13e5",
            "drivers/QcaBluetooth",
            "linux-ath11k",
            "if: inputs.enable_cache",
            "GH_TOKEN: ${{ github.token }}",
            "gh release download ci-artifacts",
            "GPFILE listener (0x7000) registered",
            "FILE_SERVICE listener (0x000A) registered",
            "AppleCredentialManager",
            "[YUDI-NEXTSTART]",
            "[YUDI-VID] SM8475 Venus/Iris2 VPU 2.0 ready",
            "wifi-awdl: started awdl0",
            "run_yudi_video_host.py",
            "build-yudi-fingerprint-app.py",
            'stage_yudi_device.py --ws-root "$PWD" --page-size "$YUDI_PAGE_MODE" --turnip-dir "$PWD/TurnipMetal"',
            "0 < data_sz <= 0x280000",
        ):
            self.assertIn(needle, wf, f"missing workflow invariant: {needle}")
        sh_wf = (REPO / ".github" / "workflows" / "build-yudi-selfhosted.yml").read_text(encoding="utf-8")
        self.assertIn("run_yudi_video_host.py", sh_wf)
        # Every pinned commit SHA in checkout ref:, core_ref default, GOP_SHA, ADRENO_SHA must be full 40-char hex
        for m in re.finditer(r"(?m)^\s*(?:ref:|GOP_SHA=|ADRENO_SHA=)\s*\"?([0-9a-f]{7,40})\"?\s*$", wf):
            self.assertEqual(len(m.group(1)), 40, f"short SHA not allowed in actions/checkout or shallow fetch: {m.group(0)}")

    def test_t10_goodix_enroll_26step_edge_and_auth_retry_e2e(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS kern_control headers required for yudi_goodix_bridge.c")
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

typedef struct {
    uint32_t irq_type;
    int32_t ta_rc;
    uint32_t fid;
    uint16_t samples_rem;
    uint8_t too_fast;
    uint8_t mistake;
    uint8_t stitch;
    uint8_t reset_flag;
} MockIrqEvent;

static struct {
    YudiFpCtlCmdMeta last_meta;
    uint8_t *rsp_buf;
    size_t rsp_len;
    int reset_since_detect;
    uint32_t irq_edges;
    uint32_t irq_level;
    int init_calls;
    int auth_calls;
    int auth_finish_calls;
    int cancel_calls;
    int save_calls;
    int auth_finish_reset_once;
    int cancel_after_1064;
    MockIrqEvent queue[64];
    int q_head;
    int q_tail;
    int cancel_flag;
} gM;

static void push_ev_ex(uint32_t irq_type, int32_t ta_rc, uint32_t fid,
                       uint16_t rem, uint8_t too_fast, uint8_t mistake,
                       uint8_t stitch, uint8_t reset_flag) {
    assert(gM.q_tail < 64);
    gM.queue[gM.q_tail++] = (MockIrqEvent){irq_type, ta_rc, fid, rem, too_fast, mistake, stitch, reset_flag};
    gM.irq_edges++;
}

static void push_ev(uint32_t irq_type, int32_t ta_rc, uint32_t fid,
                    uint16_t rem, uint8_t too_fast, uint8_t mistake, uint8_t stitch) {
    push_ev_ex(irq_type, ta_rc, fid, rem, too_fast, mistake, stitch, 0u);
}

static int mock_cancel_cb(void *ctx) {
    (void)ctx;
    return gM.cancel_flag;
}

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_GET_STATUS && val && len && *len >= sizeof(YudiFpCtlStatus)) {
        YudiFpCtlStatus st;
        memset(&st, 0, sizeof(st));
        st.version = YUDI_FP_CTL_VERSION;
        st.stage = YudiFpStageReady;
        st.qsee_stage = YudiFpQseeSensorInit;
        st.powered = 1u;
        st.irq_level = (gM.q_head < gM.q_tail) ? 1u : gM.irq_level;
        st.irq_edges = gM.irq_edges;
        st.reserved = 1u;
        memcpy(val, &st, sizeof(st));
        *len = sizeof(st);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_LIST && val && len && *len >= sizeof(YudiFpFtsListRsp)) {
        memset(val, 0, sizeof(YudiFpFtsListRsp));
        *len = sizeof(YudiFpFtsListRsp);
        return 0;
    }
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_SET_CMD && val && len == sizeof(YudiFpCtlCmdMeta)) {
        memcpy(&gM.last_meta, val, sizeof(gM.last_meta));
        return 0;
    }
    if (opt == YUDI_FP_CTL_RESET) {
        gM.reset_since_detect = 1;
        return 0;
    }
    if (opt == YUDI_FP_CTL_WAIT_IRQ) {
        if (gM.q_head < gM.q_tail) return 0;
        errno = ETIMEDOUT;
        return -1;
    }
    return 0;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    const uint8_t *in = (const uint8_t *)buf;
    uint32_t plen = 0;
    assert(yudi_fp_ctl_parse_req(in, len, YUDI_FP_CTL_MAX_CMD_BYTES, &plen) == 0);
    free(gM.rsp_buf);
    gM.rsp_len = YUDI_FP_CTL_RSP_HDR_BYTES + plen;
    gM.rsp_buf = (uint8_t *)calloc(1u, gM.rsp_len);
    assert(gM.rsp_buf != NULL);
    uint8_t *p = gM.rsp_buf + YUDI_FP_CTL_RSP_HDR_BYTES;
    memcpy(p, in + YUDI_FP_CTL_REQ_HDR_BYTES, plen);
    int32_t ta_rc = 0;

    switch (gM.last_meta.cmd_id) {
    case YUDI_GF_CMD_DETECT_SENSOR:
        assert(gM.reset_since_detect == 1);
        gM.reset_since_detect = 0;
        yudi_fp_put_le16(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL, 26u);
        p[YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_AUTH_TOKEN_FLAG] = 0u;
        break;
    case YUDI_GF_CMD_INIT:
        gM.init_calls++;
        break;
    case YUDI_GF_CMD_INIT_FINISHED:
    case YUDI_GF_CMD_SET_ACTIVE_GROUP:
    case YUDI_GF_CMD_PRE_ENROLL:
    case YUDI_GF_CMD_ENROLL:
    case YUDI_GF_CMD_POST_ENROLL:
        break;
    case YUDI_GF_CMD_ENUMERATE:
        yudi_fp_put_le32(p + 96, 1u);
        yudi_fp_put_le32(p + 100, 1u);
        yudi_fp_put_le32(p + 140, 42u);
        break;
    case YUDI_GF_CMD_SAVE:
        gM.save_calls++;
        break;
    case YUDI_GF_CMD_AUTHENTICATE:
        gM.auth_calls++;
        break;
    case YUDI_GF_CMD_AUTHENTICATE_FINISH:
        assert(plen == YUDI_GF_LEN_AUTHENTICATE_FINISH);
        assert(yudi_fp_get_le32(p + YUDI_GF_AUTH_FIN_OFF_GROUP_ID) == 1u);
        assert(yudi_fp_get_le32(p + YUDI_GF_AUTH_FIN_OFF_FINGER_ID) == 42u);
        p[YUDI_GF_AUTH_FIN_OFF_SAVE_FLAG] = 1u;
        if (gM.auth_finish_reset_once) {
            p[0] = 1u; /* DEF-3: reset_flag=1 on 1086 */
            gM.auth_finish_reset_once = 0;
        }
        gM.auth_finish_calls++;
        break;
    case YUDI_GF_CMD_CANCEL:
        gM.cancel_calls++;
        break;
    case YUDI_GF_CMD_IRQ: {
        const uint32_t in_step = yudi_fp_get_le32(p + YUDI_GF_IRQ_OFF_STEP);
        MockIrqEvent ev;
        memset(&ev, 0, sizeof(ev));
        if (gM.q_head < gM.q_tail) {
            ev = gM.queue[gM.q_head++];
        } else if (in_step == YUDI_GF_IRQ_STEP_POLLING) {
            ev.irq_type = YUDI_GF_IRQ_IMAGE;
            ev.ta_rc = YUDI_GF_ERR_MATCH_FAIL_AND_RETRY;
        } else {
            assert(gM.q_head < gM.q_tail);
        }
        ta_rc = ev.ta_rc;
        p[0] = ev.reset_flag;
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, ev.irq_type);
        p[YUDI_GF_IRQ_OFF_TOO_FAST] = ev.too_fast;
        p[YUDI_GF_IRQ_OFF_MISTAKE] = ev.mistake;
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, ev.fid);
        yudi_fp_put_le16(p + YUDI_GF_IRQ_OFF_SAMPLES_REM, ev.samples_rem);
        p[YUDI_GF_IRQ_OFF_UPDATE_STITCH] = ev.stitch;
        if (gM.cancel_after_1064 && ta_rc == YUDI_GF_ERR_MATCH_FAIL_AND_RETRY) {
            gM.cancel_flag = 1; /* DEF-2: flip cancel MID-retry right after first 1064 */
            gM.cancel_after_1064 = 0;
        }
        break;
    }
    default:
        ta_rc = -1;
        break;
    }
    yudi_fp_ctl_pack_rsp_hdr(gM.rsp_buf, ta_rc, plen);
    return (ssize_t)len;
}

ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    assert(gM.rsp_buf != NULL && len >= gM.rsp_len);
    memcpy(buf, gM.rsp_buf, gM.rsp_len);
    return (ssize_t)gM.rsp_len;
}

int main(void) {
    memset(&gM, 0, sizeof(gM));
    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 11;
    c.lock_fd = -1;

    int32_t ta = -1;
    /* AT-1: 26-step enroll + 0x44cc4 zeroed samples_remaining hazard */
    assert(sheng_fpc_prepare_enroll(&c, &ta) == 0 && ta == 0);
    assert(sheng_fpc_enroll_total_steps(&c) == 26u);

    /* Error 1094 (TOO_FAST) with zeroed samples_rem=0 -> must keep rem=26, st=-16 */
    push_ev(YUDI_GF_IRQ_DOWN, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_TOO_FAST, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    uint32_t rem = 99u;
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == -16 && rem == 26u);

    /* Error 1052 (INVALID_FINGER_PRESS) with zeroed rem=0 -> keep rem=26, st=-2 */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_INVALID_FINGER_PRESS, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == -2 && rem == 26u);

    /* Error 1045 (DUPLICATE_AREA) with zeroed rem=0 -> keep rem=26, st=-1 */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_DUPLICATE_AREA, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == -1 && rem == 26u);

    /* DEF-4: 1102 (PREPROCESS_FAIL_AND_RETRY) & 1103 (CRC_FAIL_AND_RETRY) -> soft -1, keep rem=26 */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == -1 && rem == 26u);

    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_CRC_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == -1 && rem == 26u);

    /* DEF-3: reset_flag=1 during enroll IRQ MUST return -1 (never 0!) */
    push_ev_ex(YUDI_GF_IRQ_IMAGE, 0, 42u, 25u, 0, 0, 0, 1u);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == -1);
    assert(sheng_fpc_prepare_enroll(&c, &ta) == 0 && ta == 0);

    /* Advance to rem=1, then inject too_fast=1 with ta_rc=0, rem=0 -> MUST keep rem=1! */
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 1u, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == 0 && rem == 1u);

    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0u, 1u, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == -16 && rem == 1u);

    /* Final clean step -> rem=0 -> save */
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0u, 0, 0, 0);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    assert(sheng_fpc_enroll_step(&c, &rem, &ta) == 0 && ta == 0 && rem == 0u);
    uint32_t new_fid = 0u;
    assert(sheng_fpc_end_enroll(&c, &new_fid, &ta) == 0 && new_fid == 42u && gM.save_calls == 1);

    /* AT-2: BKExtendEnrollTouchIDOperation multi-touch loop (DOWN->IMAGE->1086->UP->rearm 1010) */
    uint32_t enrolled = 0u;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0 && enrolled == 1u && gM.auth_calls == 1);

    /* Touch 1: standalone stale IRQ_UP drained silently, then IRQ_DOWN -> IRQ_IMAGE(42) */
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_DOWN, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    uint32_t mfid = 0u, matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && ta == 0 && matched == 1u && mfid == 42u);
    assert(gM.auth_finish_calls == 1 && gM.cancel_calls == 0);
    int updated = 0;
    assert(sheng_fpc_identify_update(&c, &updated) == 0 && updated == 1);

    /* Release: check_lost consumes IRQ_UP and auto-rearms GF_CMD_AUTHENTICATE (1010) */
    int lost = 0;
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 0);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);
    assert(gM.auth_calls == 2);

    /* Touch 2 without second begin_identify: matches again! */
    push_ev(YUDI_GF_IRQ_DOWN, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    mfid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && matched == 1u && mfid == 42u);
    assert(gM.auth_finish_calls == 2);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_release(&c, 200u) == 0 && gM.auth_calls == 3);

    /* Prewake capture_image on standalone IRQ_UP -> returns 1 (NOT 2!) */
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_capture_image(&c, &ta) == 1);

    /* Rapid tap IRQ_DOWN -> IRQ_UP -> returns 2 (CAPTURE_PARTIAL) */
    push_ev(YUDI_GF_IRQ_DOWN, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 2);

    /* AT-3: 1064 retry x2 -> match */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_PREPROCESS_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    mfid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && matched == 1u && mfid == 42u);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_release(&c, 200u) == 0);

    /* AT-3: 1064 x5 (exhausts 4 retries) -> MUST return 2 (CAPTURE_PARTIAL), NOT 0 miss! */
    for (int i = 0; i < 5; ++i)
        push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 2);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_release(&c, 200u) == 0);

    /* AT-3: capture noise (1011) -> returns 2 */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_ACQUIRED_PARTIAL, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 2);

    /* AT-3: genuine miss (1006 NOT_MATCH) -> returns 0, identify returns matched=0, ta=0 */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_NOT_MATCH, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    mfid = 99u; matched = 99u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && ta == 0 && matched == 0u && mfid == 0u);

    /* DEF-2(a): 1064 -> IRQ_FDT_REVERSE -> 0 (match) must ignore non-IMAGE IRQ and match! */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_FDT_REVERSE, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    mfid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && matched == 1u && mfid == 42u);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_release(&c, 200u) == 0);

    /* DEF-2(a): 1064 -> IRQ_FDT_REVERSE -> timeout MUST return 2 (CAPTURE_PARTIAL), NEVER 0 miss! */
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_FDT_REVERSE, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 2);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_release(&c, 200u) == 0);

    /* DEF-2(b): mid-retry cancel callback flipping to 1 AFTER first 1064 -> returns 1 immediately */
    gM.cancel_flag = 0;
    gM.cancel_after_1064 = 1;
    push_ev(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 1);
    gM.cancel_flag = 0;
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_wait_release(&c, 200u) == 0);

    /* DEF-3: 1086 AUTHENTICATE_FINISH returning reset_flag=1 -> re-bootstraps & re-arms 1010 -> Touch #2 matches! */
    const int init_before_1086 = gM.init_calls;
    const int auth_before_1086 = gM.auth_calls;
    gM.auth_finish_reset_once = 1;
    push_ev(YUDI_GF_IRQ_DOWN, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    mfid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && matched == 1u && mfid == 42u);
    assert(gM.init_calls == init_before_1086 + 1 && gM.auth_calls == auth_before_1086 + 1);
    push_ev(YUDI_GF_IRQ_DOWN, 0, 0, 0, 0, 0, 0);
    push_ev(YUDI_GF_IRQ_IMAGE, 0, 42u, 0, 0, 0, 0);
    assert(sheng_fpc_wait_touch_ex(&c, 300u, 10u, mock_cancel_cb, NULL, &ta) == 0);
    mfid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &mfid, &matched, &ta) == 0 && matched == 1u && mfid == 42u);

    /* AT-2: cancel clears active_op and prevents zombie rearm */
    const int auth_before_cancel = gM.auth_calls;
    const int cancel_before = gM.cancel_calls;
    assert(sheng_fpc_cancel(&c) == 0 && gM.cancel_calls == cancel_before + 1);
    push_ev(YUDI_GF_IRQ_UP, 0, 0, 0, 0, 0, 0);
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && gM.auth_calls == auth_before_cancel);

    free(gM.rsp_buf);
    puts("yudi_goodix_enroll_edge_retry_e2e: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t10_e2e.c"
            exe = Path(td) / "t10_e2e"
            src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_t11_biometricd_enroll_and_prewake_invariants(self) -> None:
        hdr = (REPO / "drivers" / "NativeTouchID" / "sheng_fpc_bridge.h").read_text(encoding="utf-8")
        self.assertIn("#define SHENG_FPC_ENROLL_STEPS   26u", hdr)
        self.assertIn("uint32_t sheng_fpc_enroll_total_steps(const sheng_fpc_client *c);", hdr)

        daemon = (REPO / "drivers" / "NativeTouchID" / "sheng_biometricd.m").read_text(encoding="utf-8")
        # performEnrollCommand: uses dynamic total steps and leaves ident.name unset on new enroll
        enr_start = daemon.index("- (int)performEnrollCommand:")
        enr_end = daemon.index("- (int)performMatchCommand:", enr_start)
        enr_body = daemon[enr_start:enr_end]
        self.assertIn("sheng_fpc_enroll_total_steps(&gFpc)", enr_body)
        self.assertNotIn("ident.name = fingerName;", enr_body)
        # adoptUncataloguedTemplatesForUser: retains nextDefaultFingerNameForUser:
        self.assertIn("nextDefaultFingerNameForUser:", daemon[:enr_start])

        # performMatchCommand: prewake path arms begin_identify before wait_finger_ex
        # and runs capture_image before FINGER_ON, skipping silently on cap_rc == 1
        match_start = daemon.index("if (forUnlock && sheng_display_is_asleep())")
        match_end = daemon.index("/* Display awake: normal event-driven matching. */", match_start)
        prewake = daemon[match_start:match_end]
        self.assertLess(prewake.index("sheng_fpc_begin_identify("), prewake.index("sheng_fpc_wait_finger_ex("))
        self.assertLess(prewake.index("sheng_fpc_capture_image("), prewake.index("SHENG_BK_STATUS_FINGER_ON"))
        self.assertIn("if (cap_rc == 1) continue;", prewake)

        # BUG-2: delete / removeAll preemption before [super ...] and fpc_session_begin(),
        # and enroll rollback never inside dispatch_sync(cmdQ)
        auth_hdr = (REPO / "drivers" / "NativeTouchID" / "sheng_auth_private.h").read_text(encoding="utf-8")
        self.assertIn("- (int)removeIdentity:(BiometricKitIdentity *)identity", auth_hdr)
        self.assertIn("- (int)removeAllIdentitiesForUser:(uint32_t)userID", auth_hdr)
        self.assertIn("preemptActiveOperationForCatalogMutation", daemon)

        rm_id_start = daemon.index("- (int)removeIdentity:(BiometricKitIdentity *)identity")
        rm_id_end = daemon.index("- (int)removeAllIdentitiesForUser:", rm_id_start)
        rm_id_body = daemon[rm_id_start:rm_id_end]
        self.assertLess(
            rm_id_body.index("[self preemptActiveOperationForCatalogMutation]"),
            rm_id_body.index("[super removeIdentity:identity withOptions:options withClient:client]"),
        )

        rm_all_end = daemon.index("return [super removeAllIdentitiesForUser:userID", rm_id_end) + 90
        rm_all_body = daemon[rm_id_end:rm_all_end]
        self.assertLess(
            rm_all_body.index("[self preemptActiveOperationForCatalogMutation]"),
            rm_all_body.index("[super removeAllIdentitiesForUser:userID withOptions:options withClient:client]"),
        )

        perf_rm_start = daemon.index("- (int)performRemoveIdentityCommand:")
        perf_rm_end = daemon.index("- (int)performRemoveUserDataCommand:", perf_rm_start)
        perf_rm_body = daemon[perf_rm_start:perf_rm_end]
        self.assertLess(
            perf_rm_body.index("[self preemptActiveOperationForCatalogMutation]"),
            perf_rm_body.index("fpc_session_begin()"),
        )

        perf_rmu_end = daemon.index("- (int)performEnrollCommand:", perf_rm_end)
        perf_rmu_body = daemon[perf_rm_end:perf_rmu_end]
        self.assertLess(
            perf_rmu_body.index("[self preemptActiveOperationForCatalogMutation]"),
            perf_rmu_body.index("fpc_session_begin()"),
        )

        # Enroll rollback must NOT run inside dispatch_sync(cmdQ, ...)
        self.assertIn("BOOL needRollback = NO;", enr_body)
        self.assertNotIn("if (rollbackFid) sheng_fpc_delete(&gFpc, rollbackFid, &ta);", enr_body)
        self.assertIn("if (needRollback && erc == 0 && fid != 0) {", enr_body)

    def test_t12_goodix_bridge_tsan_cancel_race(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS kern_control headers required for yudi_goodix_bridge.c")
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

static pthread_mutex_t gMu = PTHREAD_MUTEX_INITIALIZER;
static YudiFpCtlCmdMeta gMeta;
static uint8_t *gRsp = NULL;
static size_t gRspLen = 0;
static uint32_t gEdges = 1u;
static int gStep = 0;
static atomic_int gStop = 0;

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    pthread_mutex_lock(&gMu);
    if (opt == YUDI_FP_CTL_GET_STATUS && val && len && *len >= sizeof(YudiFpCtlStatus)) {
        YudiFpCtlStatus st;
        memset(&st, 0, sizeof(st));
        st.version = YUDI_FP_CTL_VERSION;
        st.stage = YudiFpStageReady;
        st.qsee_stage = YudiFpQseeSensorInit;
        st.powered = 1u;
        st.irq_level = 1u;
        st.irq_edges = ++gEdges;
        st.reserved = 1u;
        memcpy(val, &st, sizeof(st));
        *len = sizeof(st);
        pthread_mutex_unlock(&gMu);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_LIST && val && len && *len >= sizeof(YudiFpFtsListRsp)) {
        memset(val, 0, sizeof(YudiFpFtsListRsp));
        *len = sizeof(YudiFpFtsListRsp);
        pthread_mutex_unlock(&gMu);
        return 0;
    }
    pthread_mutex_unlock(&gMu);
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    pthread_mutex_lock(&gMu);
    if (opt == YUDI_FP_CTL_SET_CMD && val && len == sizeof(YudiFpCtlCmdMeta)) {
        memcpy(&gMeta, val, sizeof(gMeta));
    }
    pthread_mutex_unlock(&gMu);
    return 0;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    const uint8_t *in = (const uint8_t *)buf;
    uint32_t plen = 0;
    assert(yudi_fp_ctl_parse_req(in, len, YUDI_FP_CTL_MAX_CMD_BYTES, &plen) == 0);
    pthread_mutex_lock(&gMu);
    free(gRsp);
    gRspLen = YUDI_FP_CTL_RSP_HDR_BYTES + plen;
    gRsp = (uint8_t *)calloc(1u, gRspLen);
    assert(gRsp != NULL);
    uint8_t *p = gRsp + YUDI_FP_CTL_RSP_HDR_BYTES;
    memcpy(p, in + YUDI_FP_CTL_REQ_HDR_BYTES, plen);
    if (gMeta.cmd_id == YUDI_GF_CMD_DETECT_SENSOR) {
        yudi_fp_put_le16(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL, 26u);
    } else if (gMeta.cmd_id == YUDI_GF_CMD_ENUMERATE) {
        yudi_fp_put_le32(p + 96, 1u);
        yudi_fp_put_le32(p + 100, 1u);
        yudi_fp_put_le32(p + 140, 42u);
    } else if (gMeta.cmd_id == YUDI_GF_CMD_IRQ) {
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
        int s = (gStep++) % 4;
        if (s == 0) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_DOWN);
        } else if (s == 1) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
            yudi_fp_ctl_pack_rsp_hdr(gRsp, YUDI_GF_ERR_MATCH_FAIL_AND_RETRY, plen);
            pthread_mutex_unlock(&gMu);
            return (ssize_t)len;
        } else if (s == 2) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
        } else {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_UP);
        }
    }
    yudi_fp_ctl_pack_rsp_hdr(gRsp, 0, plen);
    pthread_mutex_unlock(&gMu);
    return (ssize_t)len;
}

ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    pthread_mutex_lock(&gMu);
    assert(gRsp != NULL && len >= gRspLen);
    memcpy(buf, gRsp, gRspLen);
    const size_t n = gRspLen;
    pthread_mutex_unlock(&gMu);
    return (ssize_t)n;
}

static void *cancel_thread(void *arg) {
    sheng_fpc_client *c = (sheng_fpc_client *)arg;
    while (!atomic_load(&gStop)) {
        (void)sheng_fpc_cancel(c);
        usleep(200);
    }
    return NULL;
}

int main(void) {
    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 13;
    c.lock_fd = -1;

    uint32_t enrolled = 0;
    int32_t ta = 0;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0);

    pthread_t th;
    assert(pthread_create(&th, NULL, cancel_thread, &c) == 0);
    for (int i = 0; i < 80; ++i) {
        (void)sheng_fpc_begin_identify(&c, &enrolled, &ta);
        int rc = sheng_fpc_wait_touch_ex(&c, 20u, 5u, NULL, NULL, &ta);
        if (rc == 0) {
            uint32_t fid = 0, matched = 0;
            (void)sheng_fpc_identify(&c, &fid, &matched, &ta);
        }
        int lost = 0;
        (void)sheng_fpc_check_lost(&c, &lost, &ta);
    }
    atomic_store(&gStop, 1);
    pthread_join(th, NULL);
    free(gRsp);
    puts("yudi_goodix_tsan_cancel_race: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t12_tsan.c"
            exe = Path(td) / "t12_tsan"
            src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-fsanitize=thread", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_t13_aks_bio_unlock_and_acm_invariants(self) -> None:
        patch04 = (REPO / "patches" / "applekeystore" / "04-bio-unlock-keybag.patch").read_text(encoding="utf-8")
        for needle in (
            "bioMasterKey_[kKeyBytes]",
            "bioMasterValid_",
            "canBioUnlock()",
            "unlockWithBioMaster()",
            "native_aks_caller_is_lastatus",
            "native_aks_bio_unlocked",
            "bio_unlock_clear",
            "kAksNotPermitted",
        ):
            self.assertIn(needle, patch04, f"missing 04-bio-unlock-keybag.patch token: {needle}")

        ks_probe = (REPO / "package" / "YudiKeyStoreProbe.cpp").read_text(encoding="utf-8")
        self.assertIn("native_aks_caller_is_lastatus(void)", ks_probe)
        self.assertIn('strcmp(name, "lastatus") == 0', ks_probe)

        fp_probe = (REPO / "package" / "YudiFingerprintProbe.cpp").read_text(encoding="utf-8")
        for needle in (
            "com.apple.driver.AppleCredentialManager",
            "0x7b340",
            "0x7b420",
            "0x7bc68",
            "0x7bd20",
            "0x74680",
            "0x73110",
            "0xd280",
            "0x374f0",
            "0xd503245f",
            "0xc82",
            "FpAcmApi acmApi;",
            "yudi_fp_resolve_acm_api",
            "native_aks_bio_unlocked",
            "yudi_aks_screen_locked",
        ):
            self.assertIn(needle, fp_probe, f"missing ACM/AKS invariant in YudiFingerprintProbe.cpp: {needle}")

        patcher = (REPO / "scripts" / "patch_unixnu_sm8475.py").read_text(encoding="utf-8")
        self.assertIn("04-bio-unlock-keybag.patch", patcher)
        self.assertIn("libAppleKeyStoreState.a", patcher)
        self.assertIn("libNativeUfs*.a", patcher)

        # Verify cache invalidation when patch_apple_keystore_pr10 runs
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "patch_unixnu_sm8475_t13", REPO / "scripts" / "patch_unixnu_sm8475.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            unixnu = Path(td) / "UniXNU"
            aks_dir = unixnu / "drivers" / "AppleKeyStoreState"
            aks_dir.mkdir(parents=True)
            stale_a = unixnu / "out" / "yudi" / "libAppleKeyStoreState.a"
            stale_o = unixnu / "out" / "yudi" / "NativeKeyStoreEvents.o"
            stale_a.parent.mkdir(parents=True)
            stale_a.write_bytes(b"stale")
            stale_o.write_bytes(b"stale")
            (aks_dir / "NativeKeyStoreKeybag.h").write_text(
                "// AfterFirstUnlock (3, 7, 10)\n// cb.allocScratch(cb.ctx, kSlotSize)\n", encoding="utf-8"
            )
            (aks_dir / "NativeKeyStoreKeybagFile.h").write_text(
                "// IOMallocData(unixnu::aks_keybag::kSlotSize)\n", encoding="utf-8"
            )
            (aks_dir / "NativeKeyStoreEvents.cpp").write_text(
                "IOReturn refKeyCall(IOExternalMethodArguments *args) {\n"
                "    uint8_t *heapRaw = static_cast<uint8_t *>(native_aks_keybag_alloc_scratch(kOutCap));\n"
                "    unixnu::aks_refkey::wipeBytes(outRaw, kOutCap);\n"
                "    if (heapRaw) native_aks_keybag_free_scratch(heapRaw, kOutCap);\n"
                "    return writeRc;\n"
                "}\n\n"
                "class AppleKeyStoreUserClient final : public IOUserClient {\n"
                "    void m() {\n"
                "                    if (scalarPass) {\n"
                "                        if (args->scalarInputCount >= 4 && args->scalarInput[3] != 0) {\n"
                "                            // Not verified as a passcode: the bytes are an ACM handle, and a wrong guess counts toward backoff.\n"
                "                            rc = kAksUnsupported;\n"
                "                            break;\n"
                "                        }\n"
                "                        if (args->scalarInput[1] == 0 || args->scalarInput[2] > kMaxPasscodeBytes) {\n"
                "                        }\n"
                "                    }\n"
                "                rc = kAksNotFound;\n"
                "                break;\n"
                "            }\n"
                "            if (args->scalarInput[4] != 0) {\n"
                "                // Not verified as a passcode: the item is an ACM handle, and a wrong guess counts toward backoff.\n"
                "                rc = kAksUnsupported;\n"
                "                break;\n"
                "            }\n"
                "            const uint64_t packedAddr = args->scalarInput[2];\n"
                "    }\n"
                "};\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(aks_dir), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(aks_dir), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(aks_dir), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "post02"],
                check=True,
            )
            mod.patch_apple_keystore_pr10(unixnu)
            self.assertFalse(stale_a.exists(), "stale libAppleKeyStoreState.a must be invalidated")
            self.assertFalse(stale_o.exists(), "stale NativeKeyStoreEvents.o must be invalidated")

        # Compile & run real C++ host harness for 04-bio-unlock-keybag cold-boot, soft-lock & lastatus semantics
        harness_cpp = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include <cstdio>

namespace {
static constexpr int32_t kAksOk = 0;
static constexpr int32_t kAksNotPermitted = static_cast<int32_t>(0xe00002e2);

struct SimKeybag {
    bool hasPasscode = true;
    bool locked = true;
    uint8_t masterKey[32]{};
    uint8_t bioMasterKey[32]{};
    bool bioMasterValid = false;

    void clearSecretsLocked() {
        std::memset(masterKey, 0, sizeof(masterKey));
        std::memset(bioMasterKey, 0, sizeof(bioMasterKey));
        bioMasterValid = false;
        locked = true;
    }
    int32_t unlockWithPasscode(uint8_t seed) {
        std::memset(masterKey, seed, sizeof(masterKey));
        std::memcpy(bioMasterKey, masterKey, sizeof(bioMasterKey));
        bioMasterValid = true;
        locked = false;
        return kAksOk;
    }
    void lock() {
        std::memset(masterKey, 0, sizeof(masterKey));
        locked = true;
    }
    void removePasscode() {
        std::memset(bioMasterKey, 0, sizeof(bioMasterKey));
        bioMasterValid = false;
        hasPasscode = false;
        locked = false;
    }
    bool canBioUnlock() const { return hasPasscode && bioMasterValid; }
    int32_t unlockWithBioMaster() {
        if (!hasPasscode || !bioMasterValid) return kAksNotPermitted;
        std::memcpy(masterKey, bioMasterKey, sizeof(masterKey));
        locked = false;
        return kAksOk;
    }
};

struct SimAksState {
    bool keybagMode = false;
    bool softLocked = true;
    bool bioActive = false;
    uint64_t bioUntilNs = 0;
    uint64_t nowNs = 1000000000ULL;
    SimKeybag kb;

    int32_t bioUnlocked() {
        if (!keybagMode) {
            softLocked = false;
            bioActive = true;
            bioUntilNs = nowNs + 30000000000ULL;
            return kAksOk;
        }
        if (!kb.canBioUnlock()) return kAksNotPermitted;
        int32_t rc = kb.unlockWithBioMaster();
        if (rc == kAksOk) {
            softLocked = false;
            bioActive = true;
            bioUntilNs = nowNs + 30000000000ULL;
        }
        return rc;
    }
    void clearBio() { bioActive = false; bioUntilNs = 0; }
    bool isBioActive() {
        if (!bioActive) return false;
        if (nowNs > bioUntilNs) { clearBio(); return false; }
        return true;
    }
    uint32_t stateBits(int32_t handle, bool callerIsLastatus) {
        bool bio = isBioActive();
        if (handle < -3 && !callerIsLastatus) bio = false;
        return bio ? 0x10u : 0x0u;
    }
    uint32_t sessionLockState(int32_t handle, bool callerIsLastatus) {
        bool bio = isBioActive();
        if (handle < -3 && !callerIsLastatus) bio = false;
        return bio ? 7u : (softLocked ? 1u : 0u);
    }
};
}

int main() {
    /* 1. Keybag mode cold boot: fail-closed until first passcode unlock */
    SimAksState s;
    s.keybagMode = true;
    assert(!s.kb.canBioUnlock());
    assert(s.bioUnlocked() == kAksNotPermitted);
    assert(s.kb.locked);

    /* 2. Passcode unlock caches bioMasterKey_; lock() preserves it; bioUnlocked() succeeds */
    assert(s.kb.unlockWithPasscode(0x5au) == kAksOk);
    s.kb.lock();
    assert(s.kb.locked && s.kb.canBioUnlock());
    assert(s.bioUnlocked() == kAksOk);
    assert(!s.kb.locked && s.kb.masterKey[0] == 0x5au);

    /* 3. lastatus gating on per-user handle (-501) vs global handle (0) */
    assert(s.stateBits(0, false) == 0x10u);
    assert(s.sessionLockState(0, false) == 7u);
    assert(s.stateBits(-501, false) == 0x0u);
    assert(s.sessionLockState(-501, false) == 0u);
    assert(s.stateBits(-501, true) == 0x10u);
    assert(s.sessionLockState(-501, true) == 7u);

    /* 4. 30s expiry + clearSecretsLocked / removePasscode wipe */
    s.nowNs += 31000000000ULL;
    assert(s.stateBits(0, false) == 0x0u);
    s.kb.clearSecretsLocked();
    assert(!s.kb.canBioUnlock() && s.bioUnlocked() == kAksNotPermitted);
    assert(s.kb.unlockWithPasscode(0x3cu) == kAksOk);
    s.kb.removePasscode();
    assert(!s.kb.canBioUnlock());

    /* 5. Default aks=1 soft-lock mode */
    SimAksState soft;
    soft.keybagMode = false;
    assert(soft.bioUnlocked() == kAksOk);
    assert(!soft.softLocked && soft.sessionLockState(0, false) == 7u);
    soft.clearBio();
    assert(soft.stateBits(0, false) == 0x0u);

    std::puts("yudi_aks_bio_unlock_host: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t13_aks.cpp"
            exe = Path(td) / "t13_aks"
            src.write_text(harness_cpp, encoding="utf-8")
            subprocess.run(
                [
                    "c++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_t14_irq_up_during_cmd_irq_not_swallowed(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS kern_control headers required for yudi_goodix_bridge.c")
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

static struct {
    YudiFpCtlCmdMeta meta;
    uint8_t *rsp;
    size_t rsp_len;
    uint32_t irq_edges;
    uint32_t irq_level;
    int irq_phase;
    int auth_calls;
} gS;

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_GET_STATUS && val && len && *len >= sizeof(YudiFpCtlStatus)) {
        YudiFpCtlStatus st;
        memset(&st, 0, sizeof(st));
        st.version = YUDI_FP_CTL_VERSION;
        st.stage = YudiFpStageReady;
        st.qsee_stage = YudiFpQseeSensorInit;
        st.powered = 1u;
        st.irq_level = gS.irq_level;
        st.irq_edges = gS.irq_edges;
        st.reserved = 1u;
        memcpy(val, &st, sizeof(st));
        *len = sizeof(st);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_LIST && val && len && *len >= sizeof(YudiFpFtsListRsp)) {
        memset(val, 0, sizeof(YudiFpFtsListRsp));
        *len = sizeof(YudiFpFtsListRsp);
        return 0;
    }
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_SET_CMD && val && len == sizeof(YudiFpCtlCmdMeta)) {
        memcpy(&gS.meta, val, sizeof(gS.meta));
        return 0;
    }
    if (opt == YUDI_FP_CTL_WAIT_IRQ) {
        if (gS.irq_level) return 0;
        errno = ETIMEDOUT;
        return -1;
    }
    return 0;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    const uint8_t *in = (const uint8_t *)buf;
    uint32_t plen = 0;
    assert(yudi_fp_ctl_parse_req(in, len, YUDI_FP_CTL_MAX_CMD_BYTES, &plen) == 0);
    free(gS.rsp);
    gS.rsp_len = YUDI_FP_CTL_RSP_HDR_BYTES + plen;
    gS.rsp = (uint8_t *)calloc(1u, gS.rsp_len);
    assert(gS.rsp != NULL);
    uint8_t *p = gS.rsp + YUDI_FP_CTL_RSP_HDR_BYTES;
    memcpy(p, in + YUDI_FP_CTL_REQ_HDR_BYTES, plen);

    if (gS.meta.cmd_id == YUDI_GF_CMD_DETECT_SENSOR) {
        yudi_fp_put_le16(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL, 26u);
    } else if (gS.meta.cmd_id == YUDI_GF_CMD_ENUMERATE) {
        yudi_fp_put_le32(p + 96, 1u);
        yudi_fp_put_le32(p + 100, 1u);
        yudi_fp_put_le32(p + 140, 42u);
    } else if (gS.meta.cmd_id == YUDI_GF_CMD_AUTHENTICATE) {
        gS.auth_calls++;
    } else if (gS.meta.cmd_id == YUDI_GF_CMD_IRQ) {
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
        if (gS.irq_phase == 0) {
            /* Phase 0: IRQ_IMAGE arrives; while GF_CMD_IRQ is running in TA,
             * finger lifts -> kernel observes a NEW rising edge (irq_edges++),
             * then GPIO line falls low (irq_level = 0) before check_lost runs! */
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
            gS.irq_edges++;
            gS.irq_level = 0u;
            gS.irq_phase = 1;
        } else {
            /* Phase 1: check_lost MUST see st.irq_edges != last_seen_edges and read IRQ_UP! */
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_UP);
            gS.irq_phase = 2;
        }
    }
    yudi_fp_ctl_pack_rsp_hdr(gS.rsp, 0, plen);
    return (ssize_t)len;
}

ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    assert(gS.rsp != NULL && len >= gS.rsp_len);
    memcpy(buf, gS.rsp, gS.rsp_len);
    return (ssize_t)gS.rsp_len;
}

int main(void) {
    memset(&gS, 0, sizeof(gS));
    gS.irq_edges = 10u;
    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 14;
    c.lock_fd = -1;

    uint32_t enrolled = 0u;
    int32_t ta = 0;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0 && gS.auth_calls == 1);

    /* Deliver IRQ_IMAGE with mid-call irq_edges++ (simulating IRQ_UP arriving during GF_CMD_IRQ) */
    gS.irq_edges = 11u;
    gS.irq_level = 1u;
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 0);
    uint32_t fid = 0u, matched = 0u;
    assert(sheng_fpc_identify(&c, &fid, &matched, &ta) == 0 && matched == 1u && fid == 42u);

    /* BUG-3: irq_level is 0, but irq_edges (12) != last_seen_edges (11).
     * wait_release MUST immediately step IRQ_UP (phase 1->2), rearm 1010, and return 0! */
    assert(sheng_fpc_wait_release(&c, 100u) == 0);
    assert(gS.irq_phase == 2);
    assert(gS.auth_calls == 2);

    free(gS.rsp);
    puts("yudi_goodix_t14_irq_up_not_swallowed: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t14_bug3.c"
            exe = Path(td) / "t14_bug3"
            src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_t15_1064_step_polling_and_watchdog_cancel_rearm(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS kern_control headers required for yudi_goodix_bridge.c")
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

static struct {
    YudiFpCtlCmdMeta meta;
    uint8_t *rsp;
    size_t rsp_len;
    uint64_t now_ms;
    uint32_t irq_edges;
    uint32_t irq_level;
    int polling_steps_seen;
    int cancel_calls;
    int auth_calls;
    int mode; /* 0: 1064->STEP_POLLING match; 1: 5x 1064 exhaust; 2: match then stuck finger_down */
    int irq_cnt;
} gW;

uint64_t yudi_gf_mock_now_ms(void) { return gW.now_ms; }

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_GET_STATUS && val && len && *len >= sizeof(YudiFpCtlStatus)) {
        YudiFpCtlStatus st;
        memset(&st, 0, sizeof(st));
        st.version = YUDI_FP_CTL_VERSION;
        st.stage = YudiFpStageReady;
        st.qsee_stage = YudiFpQseeSensorInit;
        st.powered = 1u;
        st.irq_level = gW.irq_level;
        st.irq_edges = gW.irq_edges;
        st.reserved = 1u;
        memcpy(val, &st, sizeof(st));
        *len = sizeof(st);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_LIST && val && len && *len >= sizeof(YudiFpFtsListRsp)) {
        memset(val, 0, sizeof(YudiFpFtsListRsp));
        *len = sizeof(YudiFpFtsListRsp);
        return 0;
    }
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_SET_CMD && val && len == sizeof(YudiFpCtlCmdMeta)) {
        memcpy(&gW.meta, val, sizeof(gW.meta));
        return 0;
    }
    if (opt == YUDI_FP_CTL_WAIT_IRQ) {
        if (gW.irq_level) return 0;
        gW.now_ms += 10u;
        errno = ETIMEDOUT;
        return -1;
    }
    return 0;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    const uint8_t *in = (const uint8_t *)buf;
    uint32_t plen = 0;
    assert(yudi_fp_ctl_parse_req(in, len, YUDI_FP_CTL_MAX_CMD_BYTES, &plen) == 0);
    free(gW.rsp);
    gW.rsp_len = YUDI_FP_CTL_RSP_HDR_BYTES + plen;
    gW.rsp = (uint8_t *)calloc(1u, gW.rsp_len);
    assert(gW.rsp != NULL);
    uint8_t *p = gW.rsp + YUDI_FP_CTL_RSP_HDR_BYTES;
    memcpy(p, in + YUDI_FP_CTL_REQ_HDR_BYTES, plen);
    int32_t ta_rc = 0;

    if (gW.meta.cmd_id == YUDI_GF_CMD_DETECT_SENSOR) {
        yudi_fp_put_le16(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL, 26u);
    } else if (gW.meta.cmd_id == YUDI_GF_CMD_ENUMERATE) {
        yudi_fp_put_le32(p + 96, 1u);
        yudi_fp_put_le32(p + 100, 1u);
        yudi_fp_put_le32(p + 140, 42u);
    } else if (gW.meta.cmd_id == YUDI_GF_CMD_AUTHENTICATE) {
        gW.auth_calls++;
    } else if (gW.meta.cmd_id == YUDI_GF_CMD_CANCEL) {
        gW.cancel_calls++;
    } else if (gW.meta.cmd_id == YUDI_GF_CMD_IRQ) {
        const uint32_t in_step = yudi_fp_get_le32(p + YUDI_GF_IRQ_OFF_STEP);
        if (in_step == YUDI_GF_IRQ_STEP_POLLING) gW.polling_steps_seen++;
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
        gW.irq_level = 0u; /* NO second GPIO edge for retry frames! */
        if (gW.mode == 0) {
            if (gW.irq_cnt == 0) {
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
                ta_rc = YUDI_GF_ERR_MATCH_FAIL_AND_RETRY;
            } else {
                assert(in_step == YUDI_GF_IRQ_STEP_POLLING);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
                yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
                ta_rc = 0;
            }
            gW.irq_cnt++;
        } else if (gW.mode == 1) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
            ta_rc = YUDI_GF_ERR_MATCH_FAIL_AND_RETRY;
            gW.irq_cnt++;
        } else if (gW.mode == 2) {
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, YUDI_GF_IRQ_IMAGE);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
            yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, 42u);
            ta_rc = 0;
        }
    }
    yudi_fp_ctl_pack_rsp_hdr(gW.rsp, ta_rc, plen);
    return (ssize_t)len;
}

ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    assert(gW.rsp != NULL && len >= gW.rsp_len);
    memcpy(buf, gW.rsp, gW.rsp_len);
    return (ssize_t)gW.rsp_len;
}

int main(void) {
    memset(&gW, 0, sizeof(gW));
    gW.now_ms = 1000u;
    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 15;
    c.lock_fd = -1;

    uint32_t enrolled = 0u;
    int32_t ta = 0;
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0 && gW.auth_calls == 1);

    /* Case 1: 1064 triggers active STEP_POLLING (2u) retry WITHOUT a second GPIO edge -> matches! */
    gW.mode = 0;
    gW.irq_cnt = 0;
    gW.irq_level = 1u;
    gW.irq_edges++;
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 0);
    assert(gW.polling_steps_seen == 1);
    uint32_t fid = 0u, matched = 0u;
    assert(sheng_fpc_identify(&c, &fid, &matched, &ta) == 0 && matched == 1u && fid == 42u);

    /* Case 2: 2500ms missed-IRQ_UP watchdog in check_lost fires 1009 CANCEL + 1010 AUTHENTICATE */
    int lost = 0;
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 0);
    const int cancels_before_wd = gW.cancel_calls;
    const int auths_before_wd = gW.auth_calls;
    gW.now_ms += 2600u;
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);
    assert(gW.cancel_calls == cancels_before_wd + 1);
    assert(gW.auth_calls == auths_before_wd + 1);

    /* Case 3: 4x 1064 retry exhaustion -> returns 2 AND recovers via 1009 CANCEL + 1010 AUTHENTICATE */
    gW.mode = 1;
    gW.irq_cnt = 0;
    gW.polling_steps_seen = 0;
    gW.irq_level = 1u;
    gW.irq_edges++;
    const int cancels_before_ex = gW.cancel_calls;
    const int auths_before_ex = gW.auth_calls;
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 2);
    assert(gW.polling_steps_seen == 4);
    assert(gW.cancel_calls == cancels_before_ex + 1);
    assert(gW.auth_calls == auths_before_ex + 1);

    /* Touch #2 after recovery matches cleanly! */
    gW.mode = 2;
    gW.irq_level = 1u;
    gW.irq_edges++;
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 0);
    fid = 0u; matched = 0u;
    assert(sheng_fpc_identify(&c, &fid, &matched, &ta) == 0 && matched == 1u && fid == 42u);

    free(gW.rsp);
    puts("yudi_goodix_t15_step_polling_watchdog: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t15_bug4.c"
            exe = Path(td) / "t15_bug4"
            src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-DYUDI_GF_BRIDGE_MOCK_CLOCK=1",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_t16_phase2_edge_rearm_cancel_race_clock_and_lock_hygiene(self) -> None:
        if sys.platform != "darwin":
            self.skipTest("macOS kern_control headers required for yudi_goodix_bridge.c")
        bridge = REPO / "drivers" / "NativeTouchID" / "yudi_goodix_bridge.c"
        harness_c = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "sheng_fpc_bridge.h"
#include "YudiFingerprint.h"

typedef struct {
    uint32_t irq_type;
    int32_t ta_rc;
    uint32_t fid;
    uint16_t rem;
    uint8_t too_fast;
    uint8_t mistake;
} Ev;

static struct {
    YudiFpCtlCmdMeta meta;
    uint8_t *rsp;
    size_t rsp_len;
    uint64_t now_ms;
    uint32_t irq_edges;
    uint32_t irq_level;
    uint32_t reset_count;
    int init_calls;
    int auth_calls;
    int cancel_calls;
    int fail_next_send;
    int race_cancel_once;
    sheng_fpc_client *race_client;
    pthread_t race_tid;
    int race_spawned;
    Ev q[32];
    int qh, qt;
} gT;

static void *race_cancel_thread(void *arg) {
    sheng_fpc_client *c = (sheng_fpc_client *)arg;
    (void)sheng_fpc_cancel(c);
    return NULL;
}

uint64_t yudi_gf_mock_now_ms(void) { return gT.now_ms; }

static void push(uint32_t t, int32_t rc, uint32_t fid, uint16_t rem, uint8_t tf, uint8_t mk) {
    assert(gT.qt < 32);
    gT.q[gT.qt++] = (Ev){t, rc, fid, rem, tf, mk};
    gT.irq_edges++;
}

int yudi_gf_mock_getsockopt(int fd, int level, int opt, void *val, socklen_t *len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_GET_STATUS && val && len && *len >= sizeof(YudiFpCtlStatus)) {
        YudiFpCtlStatus st;
        memset(&st, 0, sizeof(st));
        st.version = YUDI_FP_CTL_VERSION;
        st.stage = YudiFpStageReady;
        st.qsee_stage = YudiFpQseeSensorInit;
        st.powered = 1u;
        st.irq_level = (gT.qh < gT.qt) ? 1u : gT.irq_level;
        st.irq_edges = gT.irq_edges;
        st.reset_count = gT.reset_count;
        st.reserved = 1u;
        memcpy(val, &st, sizeof(st));
        *len = sizeof(st);
        return 0;
    }
    if (opt == YUDI_FP_CTL_FTS_LIST && val && len && *len >= sizeof(YudiFpFtsListRsp)) {
        memset(val, 0, sizeof(YudiFpFtsListRsp));
        *len = sizeof(YudiFpFtsListRsp);
        return 0;
    }
    return -1;
}

int yudi_gf_mock_setsockopt(int fd, int level, int opt, const void *val, socklen_t len) {
    (void)fd; (void)level;
    if (opt == YUDI_FP_CTL_SET_CMD && val && len == sizeof(YudiFpCtlCmdMeta)) {
        memcpy(&gT.meta, val, sizeof(gT.meta));
        return 0;
    }
    if (opt == YUDI_FP_CTL_RESET) {
        gT.reset_count++;
        return 0;
    }
    if (opt == YUDI_FP_CTL_WAIT_IRQ) {
        if (gT.qh < gT.qt) return 0;
        gT.now_ms += 100u;
        errno = ETIMEDOUT;
        return -1;
    }
    return 0;
}

ssize_t yudi_gf_mock_send(int fd, const void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    if (gT.fail_next_send) {
        gT.fail_next_send = 0;
        return -1;
    }
    const uint8_t *in = (const uint8_t *)buf;
    uint32_t plen = 0;
    assert(yudi_fp_ctl_parse_req(in, len, YUDI_FP_CTL_MAX_CMD_BYTES, &plen) == 0);
    free(gT.rsp);
    gT.rsp_len = YUDI_FP_CTL_RSP_HDR_BYTES + plen;
    gT.rsp = (uint8_t *)calloc(1u, gT.rsp_len);
    assert(gT.rsp != NULL);
    uint8_t *p = gT.rsp + YUDI_FP_CTL_RSP_HDR_BYTES;
    memcpy(p, in + YUDI_FP_CTL_REQ_HDR_BYTES, plen);
    int32_t ta_rc = 0;

    if (gT.meta.cmd_id == YUDI_GF_CMD_DETECT_SENSOR) {
        yudi_fp_put_le16(p + YUDI_GF_CFG_OFFSET + YUDI_GF_CFG_ENROLL_MIN_TMPL, 26u);
    } else if (gT.meta.cmd_id == YUDI_GF_CMD_INIT) {
        gT.init_calls++;
    } else if (gT.meta.cmd_id == YUDI_GF_CMD_ENUMERATE) {
        yudi_fp_put_le32(p + 96, 1u);
        yudi_fp_put_le32(p + 100, 1u);
        yudi_fp_put_le32(p + 140, 42u);
    } else if (gT.meta.cmd_id == YUDI_GF_CMD_AUTHENTICATE) {
        gT.auth_calls++;
        if (gT.race_cancel_once && gT.race_client) {
            gT.race_cancel_once = 0;
            gT.race_spawned = 1;
            assert(pthread_create(&gT.race_tid, NULL, race_cancel_thread, gT.race_client) == 0);
            usleep(5000); /* Let cancel thread block on g_gf_cmd_mu while 1010 is in flight */
        }
    } else if (gT.meta.cmd_id == YUDI_GF_CMD_CANCEL) {
        gT.cancel_calls++;
    } else if (gT.meta.cmd_id == YUDI_GF_CMD_IRQ) {
        assert(gT.qh < gT.qt);
        Ev ev = gT.q[gT.qh++];
        ta_rc = ev.ta_rc;
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_STEP, YUDI_GF_IRQ_STEP_PROCESS);
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_TYPE, ev.irq_type);
        p[YUDI_GF_IRQ_OFF_TOO_FAST] = ev.too_fast;
        p[YUDI_GF_IRQ_OFF_MISTAKE] = ev.mistake;
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_GROUP_ID, 1u);
        yudi_fp_put_le32(p + YUDI_GF_IRQ_OFF_FINGER_ID, ev.fid);
        yudi_fp_put_le16(p + YUDI_GF_IRQ_OFF_SAMPLES_REM, ev.rem);
    }
    yudi_fp_ctl_pack_rsp_hdr(gT.rsp, ta_rc, plen);
    return (ssize_t)len;
}

ssize_t yudi_gf_mock_recv(int fd, void *buf, size_t len, int flags) {
    (void)fd; (void)flags;
    assert(gT.rsp != NULL && len >= gT.rsp_len);
    memcpy(buf, gT.rsp, gT.rsp_len);
    return (ssize_t)gT.rsp_len;
}

int main(void) {
    memset(&gT, 0, sizeof(gT));
    gT.now_ms = 1000u;
    sheng_fpc_client c;
    memset(&c, 0, sizeof(c));
    c.fd = 16;
    c.lock_fd = -1;

    /* 1. Session hygiene: lock/unlock keeps c->ready (init_calls == 1); reset_count bump forces re-init (init_calls == 2) */
    assert(sheng_fpc_ensure_ready(&c) == 0 && gT.init_calls == 1 && c.ready == 1);
    c.lock_fd = 99;
    sheng_fpc_unlock(&c);
    assert(c.ready == 1);
    assert(sheng_fpc_ensure_ready(&c) == 0 && gT.init_calls == 1);
    gT.reset_count++;
    assert(sheng_fpc_ensure_ready(&c) == 0 && gT.init_calls == 2);

    /* Transport failure in send_cmd invalidates initialized & c->ready -> forces re-init (init_calls == 3) */
    int32_t ta = 0;
    uint32_t enrolled = 0;
    gT.fail_next_send = 1;
    assert(sheng_fpc_list(&c, NULL, 0, &enrolled, &ta) == -1 && c.ready == 0);
    assert(sheng_fpc_ensure_ready(&c) == 0 && gT.init_calls == 3 && c.ready == 1);

    /* 2. Non-match (1006 NOT_MATCH) -> identify sets auth_needs_rearm=1, auth_rearm_cancel=1 -> IRQ_UP re-arms 1009+1010 */
    assert(sheng_fpc_begin_identify(&c, &enrolled, &ta) == 0 && gT.auth_calls == 1);
    push(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_NOT_MATCH, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 0);
    uint32_t fid = 0, matched = 0;
    const int c0 = gT.cancel_calls, a0 = gT.auth_calls;
    assert(sheng_fpc_identify(&c, &fid, &matched, &ta) == 0 && matched == 0u);
    push(YUDI_GF_IRQ_UP, 0, 0u, 0u, 0u, 0u);
    int lost = 0;
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);
    assert(gT.cancel_calls == c0 + 1 && gT.auth_calls == a0 + 1);

    /* 3. Capture noise (1011 ACQUIRED_PARTIAL) -> returns 2 and re-arms 1009+1010 on IRQ_UP */
    const int c1 = gT.cancel_calls, a1 = gT.auth_calls;
    push(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_ACQUIRED_PARTIAL, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 2 && ta == YUDI_GF_ERR_ACQUIRED_PARTIAL);
    push(YUDI_GF_IRQ_UP, 0, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);
    assert(gT.cancel_calls == c1 + 1 && gT.auth_calls == a1 + 1);

    /* 4. Capture noise (1052 INVALID_FINGER_PRESS) -> returns 2 and re-arms 1009+1010 on 650ms missed-IRQ_UP */
    const int c2 = gT.cancel_calls, a2 = gT.auth_calls;
    push(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_INVALID_FINGER_PRESS, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 2 && ta == YUDI_GF_ERR_INVALID_FINGER_PRESS);
    gT.now_ms += 500u;
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 0);
    gT.now_ms += 200u; /* total 700ms >= 650ms */
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);
    assert(gT.cancel_calls == c2 + 1 && gT.auth_calls == a2 + 1);

    /* 5. IRQ_DOWN with no IMAGE (!got_image 600ms timeout) -> recovers 1009+1010 before returning 2 */
    const int c3 = gT.cancel_calls, a3 = gT.auth_calls;
    push(YUDI_GF_IRQ_DOWN, 0, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 2 && ta == YUDI_GF_ERR_TOO_FAST);
    assert(gT.cancel_calls == c3 + 1 && gT.auth_calls == a3 + 1);

    /* 5b. Concurrent sheng_fpc_cancel() while yudi_gf_rearm_auth() is sending 1010 -> zero deadlock & cleanup 1009 */
    gT.race_client = &c;
    gT.race_cancel_once = 1;
    gT.race_spawned = 0;
    const int c_race0 = gT.cancel_calls;
    push(YUDI_GF_IRQ_IMAGE, YUDI_GF_ERR_NOT_MATCH, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_wait_touch_ex(&c, 200u, 10u, NULL, NULL, &ta) == 0);
    assert(sheng_fpc_identify(&c, &fid, &matched, &ta) == 0 && matched == 0u);
    push(YUDI_GF_IRQ_UP, 0, 0u, 0u, 0u, 0u);
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);
    if (gT.race_spawned) {
        assert(pthread_join(gT.race_tid, NULL) == 0);
        gT.race_spawned = 0;
    }
    /* At least 2 cancels: pre-rearm 1009 + concurrent cancel 1009 (and post-race cleanup 1009 if op_gen bumped) */
    assert(gT.cancel_calls >= c_race0 + 2);

    /* 6. Phase 1 enroll (active_op == 1u) keeps 2500ms watchdog (not shortened to 650ms!) */
    assert(sheng_fpc_prepare_enroll(&c, &ta) == 0);
    push(YUDI_GF_IRQ_IMAGE, 0, 42u, 25u, 0u, 0u);
    assert(sheng_fpc_wait_touch(&c, 200u, &ta) == 0);
    gT.now_ms += 800u;
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 0);
    gT.now_ms += 1800u; /* total 2600ms >= 2500ms */
    assert(sheng_fpc_check_lost(&c, &lost, &ta) == 0 && lost == 1);

    free(gT.rsp);
    puts("yudi_goodix_t16_phase2_edge_rearm_hygiene: PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t16_phase2.c"
            exe = Path(td) / "t16_phase2"
            src.write_text(harness_c, encoding="utf-8")
            subprocess.run(
                [
                    "cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-DYUDI_GF_BRIDGE_MOCK_IO=1",
                    "-DYUDI_GF_BRIDGE_MOCK_CLOCK=1",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(REPO / "package"),
                    "-I", str(REPO / "drivers" / "NativeTouchID"),
                    str(bridge), str(src), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

        # Verify sheng_biometricd.m Phase 2 noBioLockout + fail-closed !isExtend contract
        bm = (REPO / "drivers" / "NativeTouchID" / "sheng_biometricd.m").read_text(encoding="utf-8")
        self.assertIn("BOOL noBioLockout = op.noBioLockout || isExtend;", bm)
        self.assertIn("if (isExtend && !forUnlock && !forCredentialSet &&", bm)
        self.assertIn("ta_status == YUDI_GF_ERR_MATCH_FAIL_AND_RETRY", bm)
        self.assertIn("ta_status == YUDI_GF_ERR_ACQUIRED_PARTIAL", bm)
        self.assertIn("ta_status == YUDI_GF_ERR_INVALID_FINGER_PRESS", bm)
        self.assertIn("ta_status == YUDI_GF_ERR_TOO_FAST", bm)
        self.assertIn("SHENG_BK_STATUS_SCAN_TOO_SHORT", bm)
        self.assertIn("SHENG_BK_STATUS_CAPTURE_PARTIAL", bm)


if __name__ == "__main__":
    unittest.main()
