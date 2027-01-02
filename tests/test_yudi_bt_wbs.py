#!/usr/bin/env python3
"""ASan+UBSan and boundary tests for Bluetooth Wideband Speech (HFP mSBC #776) + native_macos27.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BT_TOOLS = REPO / "installer/backend/qca_bt_tools"
STOCK_BTD = Path("/Users/apple/.gemini/antigravity/scratch/bt-runtime-26C5035r/bluetoothd.stock")


class TestYudiBtWbs(unittest.TestCase):
    def test_wbs_shim_protocol_matrix_and_headroom_asan_ubsan(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-bt-wbs-") as td:
            tdp = Path(td)
            harness = tdp / "bt_wbs_test.c"
            harness.write_text(
                r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "YudiBluetoothPolicy.h"

typedef struct {
    uint8_t ctrl[4096];
    size_t ctrl_len;
    uint8_t host[4096];
    size_t host_len;
} Sink;

static void emit_ctrl(void *ctx, const uint8_t *p, size_t n) {
    Sink *s = (Sink *)ctx;
    assert(s->ctrl_len + n <= sizeof(s->ctrl));
    memcpy(s->ctrl + s->ctrl_len, p, n);
    s->ctrl_len += n;
}

static size_t emit_host(void *ctx, const uint8_t *p, size_t n) {
    Sink *s = (Sink *)ctx;
    assert(s->host_len + n <= sizeof(s->host));
    memcpy(s->host + s->host_len, p, n);
    s->host_len += n;
    return n;
}

typedef struct {
    uint8_t out[4096];
    size_t out_len;
    size_t budget;
} BoundedSink;

static size_t emit_host_bounded(void *ctx, const uint8_t *p, size_t n) {
    BoundedSink *b = (BoundedSink *)ctx;
    const size_t take = (n < b->budget) ? n : b->budget;
    if (take > 0u) {
        assert(b->out_len + take <= sizeof(b->out));
        memcpy(b->out + b->out_len, p, take);
        b->out_len += take;
        b->budget -= take;
    }
    return take;
}

static void reset_sink(Sink *s) { s->ctrl_len = 0; s->host_len = 0; }

static void feed_tx_1by1(struct yudi_bt_wbs_shim *sh, const uint8_t *p, size_t n, Sink *sk) {
    for (size_t i = 0; i < n; ++i)
        yudi_bt_wbs_tx_feed(sh, p + i, 1, emit_ctrl, emit_host, sk);
}

static void feed_rx_1by1(struct yudi_bt_wbs_shim *sh, const uint8_t *p, size_t n, Sink *sk) {
    for (size_t i = 0; i < n; ++i)
        assert(yudi_bt_wbs_rx_feed(sh, p + i, 1, emit_host, sk) == 1u);
}

static void build_setup_sco(uint8_t out[21], uint16_t handle, uint16_t voice_setting) {
    memset(out, 0, 21);
    out[0] = 0x01; out[1] = 0x28; out[2] = 0x04; out[3] = 17;
    out[4] = (uint8_t)(handle & 0xffu); out[5] = (uint8_t)(handle >> 8);
    out[6] = 0x40; out[7] = 0x1f; /* 8000 B/s */
    out[10] = 0x40; out[11] = 0x1f;
    out[14] = 0x0d; out[15] = 0x00; /* Max_Latency = 13 */
    out[16] = (uint8_t)(voice_setting & 0xffu);
    out[17] = (uint8_t)(voice_setting >> 8);
    out[18] = 0x02; /* Retransmission_Effort */
    out[19] = 0xc0; out[20] = 0x03; /* Packet_Type */
}

static void build_accept_sco(uint8_t out[25], uint16_t voice_setting) {
    memset(out, 0, 25);
    out[0] = 0x01; out[1] = 0x29; out[2] = 0x04; out[3] = 21;
    out[4] = 0x11; out[5] = 0x22; out[6] = 0x33; out[7] = 0x44; out[8] = 0x55; out[9] = 0x66;
    out[10] = 0x40; out[11] = 0x1f;
    out[14] = 0x40; out[15] = 0x1f;
    out[18] = 0x0d; out[19] = 0x00;
    out[20] = (uint8_t)(voice_setting & 0xffu);
    out[21] = (uint8_t)(voice_setting >> 8);
    out[22] = 0x02;
    out[23] = 0xc0; out[24] = 0x03;
}

int main(void) {
    assert(sizeof(struct yudi_bt_wbs_shim) <= 360u);
    assert(YUDI_BT_NO_HANDLE == 0xffffu);

    struct yudi_bt_wbs_shim sh;
    Sink sk;
    yudi_bt_wbs_reset(&sh);
    assert(sh.wbs_handle == YUDI_BT_NO_HANDLE);

    /* 1. 0xfdd0 07 04 enable on handle 0x0000 (valid ACL handle!) -> 9-byte echo */
    reset_sink(&sk);
    const uint8_t fdd0_on[9] = {0x01, 0xd0, 0xfd, 0x05, 0x07, 0x04, 0x01, 0x00, 0x00};
    feed_tx_1by1(&sh, fdd0_on, sizeof(fdd0_on), &sk);
    assert(sk.ctrl_len == 0 && sk.host_len == 9);
    const uint8_t exp_fdd0_ok[9] = {0x04, 0x0e, 0x06, 0x01, 0xd0, 0xfd, 0x00, 0x07, 0x04};
    assert(memcmp(sk.host, exp_fdd0_ok, 9) == 0);
    assert(sh.wbs_handle == 0x0000u);

    /* 2. Malformed 0xfdd0 -> 9-byte unknownVsc status=0x01 */
    reset_sink(&sk);
    const uint8_t fdd0_bad[7] = {0x01, 0xd0, 0xfd, 0x03, 0x07, 0x99, 0x01};
    yudi_bt_wbs_tx_feed(&sh, fdd0_bad, sizeof(fdd0_bad), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 0 && sk.host_len == 9);
    const uint8_t exp_fdd0_bad[9] = {0x04, 0x0e, 0x06, 0x01, 0xd0, 0xfd, 0x01, 0x07, 0x99};
    assert(memcmp(sk.host, exp_fdd0_bad, 9) == 0);

    /* 3. 4-way #776 translation matrix on handle 0x0000 (WBS active) vs 0x000c (non-WBS) */
    uint8_t cmd21[21], cmd25[25];

    /* 3a. 0x0428 0x0060 on WBS handle 0x0000 -> 0x043d mSBC {0x05, 0x04, 32000} */
    reset_sink(&sk);
    build_setup_sco(cmd21, 0x0000u, 0x0060u);
    feed_tx_1by1(&sh, cmd21, sizeof(cmd21), &sk);
    assert(sk.ctrl_len == 63 && sk.ctrl[1] == 0x3d && sk.ctrl[2] == 0x04 && sk.ctrl[3] == 59);
    assert(sk.ctrl[6 + 8] == 0x05 && sk.ctrl[6 + 13] == 0x05); /* mSBC air */
    assert(sk.ctrl[6 + 30] == 0x04 && sk.ctrl[6 + 35] == 0x04); /* Linear PCM host */
    assert((uint16_t)(sk.ctrl[6 + 22] | (sk.ctrl[6 + 23] << 8)) == 32000u);
    assert(sk.ctrl[6 + 18] == 60 && sk.ctrl[6 + 40] == 16 && sk.ctrl[6 + 44] == 2);
    assert(sk.ctrl[6 + 46] == 0 && sk.ctrl[6 + 47] == 0); /* Data_Path=0 HCI */
    assert(sh.pending_enhanced_setup == 1);

    /* 3b. 0x0428 0x0063 (Transparent) on WBS handle 0x0000 -> 0x043d mSBC */
    reset_sink(&sk);
    build_setup_sco(cmd21, 0x0000u, 0x0063u);
    yudi_bt_wbs_tx_feed(&sh, cmd21, sizeof(cmd21), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 63 && sk.ctrl[6 + 8] == 0x05 && sk.ctrl[6 + 30] == 0x04);

    /* 3c. 0x0428 0x0063 (Transparent) on NON-WBS handle 0x000c -> 0x043d Transparent {0x03, 0x03, 8000} (AAC-ELD/LC3 preserved!) */
    reset_sink(&sk);
    build_setup_sco(cmd21, 0x000cu, 0x0063u);
    yudi_bt_wbs_tx_feed(&sh, cmd21, sizeof(cmd21), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 63 && sk.ctrl[6 + 8] == 0x03 && sk.ctrl[6 + 30] == 0x03);
    assert((uint16_t)(sk.ctrl[6 + 22] | (sk.ctrl[6 + 23] << 8)) == 8000u);

    /* 3d. 0x0428 0x0060 (CVSD) on NON-WBS handle 0x000c -> 0x043d CVSD {0x02, 0x04, 16000} */
    reset_sink(&sk);
    build_setup_sco(cmd21, 0x000cu, 0x0060u);
    yudi_bt_wbs_tx_feed(&sh, cmd21, sizeof(cmd21), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 63 && sk.ctrl[6 + 8] == 0x02 && sk.ctrl[6 + 30] == 0x04);
    assert((uint16_t)(sk.ctrl[6 + 22] | (sk.ctrl[6 + 23] << 8)) == 16000u);

    /* 3e. 0x0429 Accept: 0x0060 with WBS -> mSBC; 0x0063 with WBS -> Transparent (!accept guard!) */
    reset_sink(&sk);
    build_accept_sco(cmd25, 0x0060u);
    yudi_bt_wbs_tx_feed(&sh, cmd25, sizeof(cmd25), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 67 && sk.ctrl[1] == 0x3e && sk.ctrl[10 + 8] == 0x05);
    assert(sh.pending_enhanced_accept == 1);

    reset_sink(&sk);
    build_accept_sco(cmd25, 0x0063u);
    yudi_bt_wbs_tx_feed(&sh, cmd25, sizeof(cmd25), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 67 && sk.ctrl[1] == 0x3e && sk.ctrl[10 + 8] == 0x03 && sk.ctrl[10 + 30] == 0x03);

    /* 3f. u-law (0x0061) & A-law (0x0062) forwarded legacy untouched */
    reset_sink(&sk);
    build_setup_sco(cmd21, 0x0000u, 0x0061u);
    yudi_bt_wbs_tx_feed(&sh, cmd21, sizeof(cmd21), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 21 && memcmp(sk.ctrl, cmd21, 21) == 0);

    /* 4. 0xfd02 (7-byte ok / 9-byte malformed) & 0xfc7e (7-byte 00 / 12) */
    reset_sink(&sk);
    const uint8_t fd02_ok[9] = {0x01, 0x02, 0xfd, 0x05, 0x01, 0x00, 0x00, 0x05, 0x00};
    yudi_bt_wbs_tx_feed(&sh, fd02_ok, sizeof(fd02_ok), emit_ctrl, emit_host, &sk);
    assert(sk.ctrl_len == 0 && sk.host_len == 7 && sk.host[6] == 0x00 && sh.wbs_handle == 0x0005u);

    reset_sink(&sk);
    const uint8_t fc7e_ok[5] = {0x01, 0x7e, 0xfc, 0x01, 0x01};
    const uint8_t fc7e_empty[4] = {0x01, 0x7e, 0xfc, 0x00};
    yudi_bt_wbs_tx_feed(&sh, fc7e_ok, sizeof(fc7e_ok), emit_ctrl, emit_host, &sk);
    yudi_bt_wbs_tx_feed(&sh, fc7e_empty, sizeof(fc7e_empty), emit_ctrl, emit_host, &sk);
    assert(sk.host_len == 14 && sk.host[6] == 0x00 && sk.host[13] == 0x12);

    /* 5. RX 0x0f Command Status & 0x0e Command Complete opcode restore (1-byte chunked) + unsolicited guard */
    yudi_bt_wbs_reset(&sh);
    sh.pending_enhanced_setup = 1;
    sh.pending_enhanced_accept = 1;
    reset_sink(&sk);
    const uint8_t rx_cs_setup[7] = {0x04, 0x0f, 0x04, 0x00, 0x01, 0x3d, 0x04};
    const uint8_t rx_cc_accept[7] = {0x04, 0x0e, 0x04, 0x01, 0x3e, 0x04, 0x00};
    const uint8_t rx_cs_unsol[7] = {0x04, 0x0f, 0x04, 0x00, 0x01, 0x3d, 0x04};
    feed_rx_1by1(&sh, rx_cs_setup, sizeof(rx_cs_setup), &sk);
    feed_rx_1by1(&sh, rx_cc_accept, sizeof(rx_cc_accept), &sk);
    feed_rx_1by1(&sh, rx_cs_unsol, sizeof(rx_cs_unsol), &sk);
    assert(sk.host_len == 21);
    assert(sk.host[5] == 0x28 && sk.host[6] == 0x04);      /* restored 0x0428 */
    assert(sk.host[7 + 4] == 0x29 && sk.host[7 + 5] == 0x04); /* restored 0x0429 */
    assert(sk.host[14 + 5] == 0x3d && sk.host[14 + 6] == 0x04); /* unsolicited untouched! */

    /* 6. RX 0x05 Disconnection Complete cleanup + TX 0x0c03 HCI_Reset cleanup */
    yudi_bt_wbs_reset(&sh);
    const uint8_t h0[2] = {0x00, 0x00};
    yudi_bt_wbs_set_wideband(&sh, true, h0);
    assert(sh.wbs_handle == 0x0000u);
    const uint8_t disc_other[7] = {0x04, 0x05, 0x04, 0x00, 0x09, 0x00, 0x13};
    const uint8_t disc_err[7]   = {0x04, 0x05, 0x04, 0x02, 0x00, 0x00, 0x13};
    const uint8_t disc_match[7] = {0x04, 0x05, 0x04, 0x00, 0x00, 0x00, 0x13};
    reset_sink(&sk);
    feed_rx_1by1(&sh, disc_other, 7, &sk);
    assert(sh.wbs_handle == 0x0000u);
    feed_rx_1by1(&sh, disc_err, 7, &sk);
    assert(sh.wbs_handle == 0x0000u);
    feed_rx_1by1(&sh, disc_match, 7, &sk);
    assert(sh.wbs_handle == YUDI_BT_NO_HANDLE);

    yudi_bt_wbs_set_wideband(&sh, true, h0);
    const uint8_t hci_reset[4] = {0x01, 0x03, 0x0c, 0x00};
    reset_sink(&sk);
    yudi_bt_wbs_tx_feed(&sh, hci_reset, sizeof(hci_reset), emit_ctrl, emit_host, &sk);
    assert(sh.wbs_handle == YUDI_BT_NO_HANDLE && sk.ctrl_len == 4);

    /* 7. Worst-case 3.0x TX expansion headroom check (coalesced 0x0428s never exceed room!) */
    yudi_bt_wbs_reset(&sh);
    uint8_t burst[21 * 10];
    for (int k = 0; k < 10; ++k) build_setup_sco(burst + k * 21, 0x0001u, 0x0060u);
    for (size_t room = 67; room <= 512; room += 17) {
        yudi_bt_wbs_reset(&sh);
        size_t pos = 0;
        while (pos < sizeof(burst)) {
            const size_t min_hr = (sh.tx_type == YUDI_BT_H4_CMD) ? 259u : 67u;
            const size_t eff_room = (room < min_hr) ? min_hr : room;
            size_t take = (eff_room - min_hr) / 3u;
            if (take == 0) take = 1;
            if (pos + take > sizeof(burst)) take = sizeof(burst) - pos;
            reset_sink(&sk);
            yudi_bt_wbs_tx_feed(&sh, burst + pos, take, emit_ctrl, emit_host, &sk);
            assert(sk.ctrl_len <= eff_room);
            pos += take;
        }
    }

    /* 8. Partial rx_emit backpressure (1B, 3B, 7B, 10B FIFO capacities):
     *    interleaved ACL + 60B SCO + 0x0f Command Status rewrite + 0x05 Disconnect + local 0xfdd0 9B CC */
    uint8_t rx_stream[128];
    uint8_t expected[128];
    size_t rx_len = 0, exp_len = 0;
    /* ACL packet: 0x02, handle 0x0001, len 6, 6 payload bytes (11B) */
    const uint8_t acl_pkt[11] = {0x02, 0x01, 0x20, 0x06, 0x00, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff};
    memcpy(rx_stream + rx_len, acl_pkt, sizeof(acl_pkt)); rx_len += sizeof(acl_pkt);
    /* 60B SCO packet: 0x03, handle 0x0002, len 60, 60 payload bytes (64B) */
    rx_stream[rx_len++] = 0x03; rx_stream[rx_len++] = 0x02; rx_stream[rx_len++] = 0x00; rx_stream[rx_len++] = 60;
    for (uint8_t k = 0; k < 60; ++k) rx_stream[rx_len++] = (uint8_t)(0x40u + k);
    /* 0x0f Command Status for 0x043d -> must rewrite to 0x0428 (7B) */
    const uint8_t cs_pkt[7] = {0x04, 0x0f, 0x04, 0x00, 0x01, 0x3d, 0x04};
    memcpy(rx_stream + rx_len, cs_pkt, sizeof(cs_pkt)); rx_len += sizeof(cs_pkt);
    /* 0x05 Disconnection Complete for handle 0x0000 (7B) */
    const uint8_t dc_pkt[7] = {0x04, 0x05, 0x04, 0x00, 0x00, 0x00, 0x13};
    memcpy(rx_stream + rx_len, dc_pkt, sizeof(dc_pkt)); rx_len += sizeof(dc_pkt);

    /* Expected host output: 9B local 0xfdd0 CC + ACL + SCO + rewritten CS (0x0428) + DC */
    const uint8_t exp_fdd0[9] = {0x04, 0x0e, 0x06, 0x01, 0xd0, 0xfd, 0x00, 0x07, 0x04};
    memcpy(expected + exp_len, exp_fdd0, 9); exp_len += 9;
    memcpy(expected + exp_len, rx_stream, rx_len);
    expected[exp_len + sizeof(acl_pkt) + 64u + 5u] = 0x28u; /* 0x043d -> 0x0428 */
    exp_len += rx_len;

    const size_t caps[4] = {1u, 3u, 7u, 10u};
    for (size_t ci = 0; ci < 4u; ++ci) {
        yudi_bt_wbs_reset(&sh);
        sh.pending_enhanced_setup = 1;
        BoundedSink bs;
        memset(&bs, 0, sizeof(bs));
        /* Queue local 0xfdd0 9B CC under bounded budget! */
        bs.budget = caps[ci];
        yudi_bt_wbs_tx_feed(&sh, fdd0_on, sizeof(fdd0_on), emit_ctrl, emit_host_bounded, &bs);
        assert(sh.wbs_handle == 0x0000u);
        size_t off = 0;
        unsigned guard = 0;
        while (off < rx_len || yudi_bt_wbs_has_pending_host(&sh)) {
            assert(++guard < 10000u);
            bs.budget = caps[ci];
            if (yudi_bt_wbs_has_pending_host(&sh)) {
                (void)yudi_bt_wbs_flush_pending(&sh, emit_host_bounded, &bs);
            }
            if (off < rx_len && bs.budget > 0u) {
                const size_t took = yudi_bt_wbs_rx_feed(&sh, rx_stream + off, rx_len - off,
                                                        emit_host_bounded, &bs);
                assert(took <= rx_len - off);
                off += took;
            }
        }
        assert(bs.out_len == exp_len);
        assert(memcmp(bs.out, expected, exp_len) == 0);
        assert(sh.wbs_handle == YUDI_BT_NO_HANDLE);
        assert(sh.pending_enhanced_setup == 0u);
    }

    puts("bt_wbs_test: PASS");
    return 0;
}
''',
                encoding="utf-8",
            )
            exe = tdp / "bt_wbs_test"
            subprocess.run(
                [
                    "clang", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{REPO / 'package'}", str(harness), "-o", str(exe),
                ],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

            # Also verify zero narrowing/warnings under C++17 (matching BluetoothProbe.cpp build)
            exe_cxx = tdp / "bt_wbs_test_cxx17"
            subprocess.run(
                [
                    "clang++", "-x", "c++", "-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{REPO / 'package'}", str(harness), "-o", str(exe_cxx),
                ],
                check=True,
            )
            subprocess.run([str(exe_cxx)], check=True)

    def test_native_macos27_wbs_patch_and_fail_closed(self) -> None:
        if not STOCK_BTD.is_file():
            self.skipTest(f"stock bluetoothd not present at {STOCK_BTD}")
        sys.path.insert(0, str(BT_TOOLS))
        import native_macos27 as nm

        with tempfile.TemporaryDirectory(prefix="yudi-btd-wbs-") as td:
            tdp = Path(td)
            thin = tdp / "bluetoothd.arm64e"
            out = tdp / "bluetoothd.patched"
            subprocess.run(["lipo", "-thin", "arm64e", str(STOCK_BTD), "-output", str(thin)], check=True)
            subprocess.run(
                [sys.executable, str(BT_TOOLS / "native_macos27.py"), str(thin), "--output", str(out)],
                check=True,
            )
            subprocess.run(["codesign", "-s", "-", "-f", str(out)], check=True)
            subprocess.run(["codesign", "--verify", "--strict", str(out)], check=True)

            rep = json.loads((tdp / "bluetoothd.patched.json").read_text(encoding="utf-8"))
            self.assertTrue(rep["adapter_ready"])
            self.assertLessEqual(int(rep["cave_end"], 16), nm.CAVE_END)

            # Fail-closed check: tampered SRS_TEMPLATE_WBS_FIXUP must raise ValueError
            img = nm.NativeImage(thin)
            img.fixups[nm.SRS_TEMPLATE_WBS_FIXUP] = 0
            with self.assertRaises(ValueError):
                img.vendor_routing()


if __name__ == "__main__":
    unittest.main()
