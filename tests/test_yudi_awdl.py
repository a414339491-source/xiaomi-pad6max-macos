#!/usr/bin/env python3
"""Host ASan/UBSan & patch-anchor verification suite for Track A Real AirDrop (yudi ath11k)."""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _has_ath11k_sources(p: Path) -> bool:
    return p.is_dir() and all((p / f).is_file() for f in ("wmi.c", "mac.c", "dp_rx.c"))


def resolve_linux_ath11k_ref() -> tuple[Path | None, str | None]:
    env_val = os.environ.get("YUDI_LINUX_ATH11K_REF", "").strip()
    if env_val:
        cand = Path(env_val)
        if _has_ath11k_sources(cand):
            return cand, None
        return None, f"YUDI_LINUX_ATH11K_REF={env_val!r} missing wmi.c/mac.c/dp_rx.c"

    candidates: list[Path] = [
        ROOT.parent / "linux-ath11k/drivers/net/wireless/ath/ath11k",
    ]
    ws_root = os.environ.get("WS_ROOT", "").strip()
    if ws_root:
        candidates.append(Path(ws_root) / "linux-ath11k/drivers/net/wireless/ath/ath11k")
    candidates.extend([
        ROOT.parent / "linux/drivers/net/wireless/ath/ath11k",
        Path("/Users/apple/.gemini/antigravity/brain/f45193ab-1d6a-4271-abf1-5ec673141e97/scratch/linux-ath11k-ref/drivers/net/wireless/ath/ath11k"),
    ])
    for cand in candidates:
        if _has_ath11k_sources(cand):
            return cand, None
    return None, None

MOCK_HEADERS = {
    "lx_pci.h": "#ifndef LX_PCI_H\n#define LX_PCI_H\n#endif\n",
    "lx_plat.h": """
#ifndef LX_PLAT_H
#define LX_PLAT_H
#include <stddef.h>
#include <stdint.h>
struct lx_platform {
    uint64_t (*now_ms)(void);
    uint64_t (*now_ns)(void);
    void (*poll)(void);
    void *(*alloc)(size_t);
    void (*free)(void *);
};
extern const struct lx_platform *lx_plat;
#endif
""",
    "nw_abi.h": """
#ifndef NW_ABI_H
#define NW_ABI_H
#include <stdint.h>
enum { NW_STA_OFF, NW_STA_IDLE, NW_STA_SCANNING, NW_STA_AUTH, NW_STA_ASSOC, NW_STA_KEYS, NW_STA_UP };
struct nw_bss_info {
    uint8_t bssid[6]; uint8_t ssid_len; uint8_t ssid[32];
    uint32_t freq_mhz; int8_t signal_dbm; uint16_t caps, beacon_int; uint32_t age_ms;
    uint16_t ie_len; uint8_t ie[384];
};
struct nw_wifi_status { uint32_t state; uint32_t freq_mhz; };
struct nw_wifi_stats { uint32_t stage, scans, frames, beacons, bss_seen; int last_err; };
extern struct nw_wifi_stats nw_wifi_stats;
void nw_wifi_status_get(struct nw_wifi_status *st);
int nw_wifi_bss_count(void);
int nw_wifi_bss_get(int i, struct nw_bss_info *out);
#endif
""",
    "nw_mac80211.h": """
#ifndef NW_MAC80211_H
#define NW_MAC80211_H
struct ieee80211_hw;
struct ieee80211_vif;
struct ieee80211_ops;
struct ieee80211_hw *nw_wifi_hw(void);
const struct ieee80211_ops *nw_wifi_ops(void);
void nw_wifi_vif_add(struct ieee80211_vif *v);
void nw_wifi_vif_del(struct ieee80211_vif *v);
#endif
""",
    "linux/ieee80211.h": "#ifndef LINUX_IEEE80211_H\n#define LINUX_IEEE80211_H\n#endif\n",
    "net/mac80211.h": """
#ifndef NET_MAC80211_H
#define NET_MAC80211_H
#include <stddef.h>
#include <stdint.h>
enum nl80211_band { NL80211_BAND_2GHZ = 0, NL80211_BAND_5GHZ = 1, NUM_NL80211_BANDS = 2 };
enum nl80211_iftype { NL80211_IFTYPE_STATION = 2, NL80211_IFTYPE_P2P_DEVICE = 10 };
enum ieee80211_roc_type { IEEE80211_ROC_TYPE_NORMAL = 0 };
#define IEEE80211_TX_CTL_NO_ACK     (1u << 1)
#define IEEE80211_TX_CTL_TX_OFFCHAN (1u << 2)
struct ieee80211_channel { uint16_t center_freq; };
struct ieee80211_supported_band { int n_channels; struct ieee80211_channel *channels; };
struct wiphy { struct ieee80211_supported_band *bands[NUM_NL80211_BANDS]; };
struct ieee80211_hw { struct wiphy *wiphy; int vif_data_size; };
struct ieee80211_vif { enum nl80211_iftype type; uint8_t addr[6]; };
struct ieee80211_tx_control { int dummy; };
struct ieee80211_tx_info { uint32_t flags; struct { struct ieee80211_vif *vif; } control; };
struct sk_buff {
    uint8_t *head;
    uint8_t *data;
    unsigned len;
    _Alignas(8) uint8_t cb[64];
};
#define IEEE80211_SKB_CB(skb) ((struct ieee80211_tx_info *)((skb)->cb))
struct ieee80211_ops {
    int (*add_interface)(struct ieee80211_hw *hw, struct ieee80211_vif *vif);
    void (*remove_interface)(struct ieee80211_hw *hw, struct ieee80211_vif *vif);
    int (*remain_on_channel)(struct ieee80211_hw *hw, struct ieee80211_vif *vif,
                             struct ieee80211_channel *chan, int duration,
                             enum ieee80211_roc_type type);
    int (*cancel_remain_on_channel)(struct ieee80211_hw *hw, struct ieee80211_vif *vif);
    void (*tx)(struct ieee80211_hw *hw, struct ieee80211_tx_control *ctl, struct sk_buff *skb);
};
struct sk_buff *alloc_skb(unsigned size, int gfp);
void skb_reserve(struct sk_buff *skb, unsigned len);
uint8_t *skb_put(struct sk_buff *skb, unsigned len);
#endif
""",
}

HARNESS_PREAMBLE = r"""
#include "lx_plat.h"
#include "nw_abi.h"
#include "nw_mac80211.h"
#include <net/mac80211.h>
#include "YudiAwdlAbi.h"
#include "YudiAwdlFrame.h"
#include "nw_p2p_awdl.h"
#include "nw_awdl_proto.h"
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern void yudi_awdl_roc_ready(void);
extern void yudi_awdl_roc_expired(void);
extern void yudi_awdl_step(void);
extern int yudi_awdl_tx_pending(void);
extern int yudi_awdl_rx_frame(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz);
extern void yudi_awdl_scan_event_hook(int event_kind, uint32_t freq_mhz);
extern void yudi_awdl_wmi_tx_compl_hook(uint32_t status, int offchan);
extern int yudi_awdl_wmi_mgmt_rx_hook(const uint8_t *frame, size_t len, uint32_t freq_mhz, int8_t rssi_dbm);
extern int yudi_awdl_dp_rx_dot11_hook(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag);
extern int yudi_awdl_is_p2p_vdev(uint32_t vdev_id);
extern int yudi_awdl_reinject_allowed(void);
extern int yudi_awdl_sta_reinject_seen(uint16_t peer_id, uint8_t tid, uint16_t seq, uint64_t now_ns);
extern void yudi_awdl_note_sta_reinject(void);
extern int yudi_awdl_roc_flags(void);
extern int yudi_awdl_hwdp_raw_encap(void);
extern int yudi_awdl_hwdp_wmi_addba(void);
extern int yudi_awdl_hwdp_rxcfg(void);
extern void yudi_awdl_set_hwdp_vdev_id(int vdev_id);
extern void yudi_awdl_hw_dp_tx_compl_ext_hook(int status_code, uint32_t ppdu_id,
                                             uint16_t peer_id, uint8_t try_cnt,
                                             int rate_valid, uint8_t pkt_type,
                                             uint8_t mcs, uint8_t bw, uint8_t sgi);
extern int yudi_awdl_hw_dp_peer_kickout_hook(const uint8_t peer_mac[6]);
extern int yudi_awdl_is_dot11_data(const uint8_t *frame, size_t len);

struct nw_wifi_stats nw_wifi_stats;
static uint64_t g_now_ms = 10000;
static int g_coex_busy = 0;
static int g_sta_tx_pend = 0;
static uint32_t g_sta_state = NW_STA_UP;
static uint32_t g_sta_home_freq = 5180u;
static char g_mock_cc[3] = "CN";
static int g_add_if_calls = 0;
static int g_remove_if_calls = 0;
static enum nl80211_iftype g_last_add_iftype = NL80211_IFTYPE_STATION;
static struct nw_bss_info g_mock_bss[2];
static int g_mock_bss_n = 0;
static int g_vif_add_calls = 0;
static int g_roc_calls = 0;
static uint32_t g_last_roc_freq = 0;
static int g_last_roc_dur = 0;
static uint32_t g_mock_roc_fail_once_freq = 0;
static int g_cancel_calls = 0;
static int g_tx_calls = 0;
static uint32_t g_last_tx_flags = 0;
static uint8_t g_last_tx_frame[2048];
static size_t g_last_tx_len = 0;
static int g_rxf_calls = 0;
static int g_last_rxf_mode = -1;
static int g_last_rxf_cfg = -1;
static int g_rxf_fail_once_mode = -1;
static int g_bt_edges[32];
static int g_bt_edge_n = 0;
static int g_state_events = 0;
static struct nw_wifi_awdl_status g_last_state;
static int g_act_rx_calls = 0;
static int g_data_rx_calls = 0;
static uint8_t g_last_rx_eth[1600];
static size_t g_last_rx_eth_len = 0;
static int g_auto_tx_compl = 1;
static int g_poll_calls = 0;

static uint64_t mock_now_ms(void) { return g_now_ms; }
static uint64_t mock_now_ns(void) { return g_now_ms * 1000000ULL; }
static void mock_poll(void) { g_poll_calls++; }
static void *mock_alloc(size_t n) { return malloc(n); }
static void mock_free(void *p) { free(p); }
static const struct lx_platform g_plat = { mock_now_ms, mock_now_ns, mock_poll, mock_alloc, mock_free };
const struct lx_platform *lx_plat = &g_plat;

static struct ieee80211_channel g_ch2[] = { {2437} };
static struct ieee80211_channel g_ch5[] = { {5180}, {5220}, {5745} };
static struct ieee80211_supported_band g_sb2 = { 1, g_ch2 };
static struct ieee80211_supported_band g_sb5 = { 3, g_ch5 };
static struct wiphy g_wiphy = { { &g_sb2, &g_sb5 } };
static struct ieee80211_hw g_hw = { &g_wiphy, 64 };
static struct ieee80211_vif g_sta_vif = { NL80211_IFTYPE_STATION, { 0x02, 0x11, 0x22, 0x33, 0x44, 0x55 } };

static int mock_add_if(struct ieee80211_hw *hw, struct ieee80211_vif *vif) {
    (void)hw;
    g_add_if_calls++;
    g_last_add_iftype = vif->type;
    return 0;
}
static void mock_remove_if(struct ieee80211_hw *hw, struct ieee80211_vif *vif) {
    (void)hw; (void)vif;
    g_remove_if_calls++;
}
static int mock_roc(struct ieee80211_hw *hw, struct ieee80211_vif *vif,
                    struct ieee80211_channel *chan, int duration, enum ieee80211_roc_type type) {
    (void)hw; (void)type;
    assert(vif->type == NL80211_IFTYPE_P2P_DEVICE);
    if (g_mock_roc_fail_once_freq != 0u && chan->center_freq == g_mock_roc_fail_once_freq) {
        g_mock_roc_fail_once_freq = 0u;
        return -EINVAL;
    }
    g_roc_calls++;
    g_last_roc_freq = chan->center_freq;
    g_last_roc_dur = duration;
    return 0;
}
static int mock_cancel(struct ieee80211_hw *hw, struct ieee80211_vif *vif) {
    (void)hw; (void)vif;
    g_cancel_calls++;
    return 0;
}
static void mock_tx(struct ieee80211_hw *hw, struct ieee80211_tx_control *ctl, struct sk_buff *skb) {
    (void)hw; (void)ctl;
    struct ieee80211_tx_info *info = IEEE80211_SKB_CB(skb);
    assert(info->control.vif && info->control.vif->type == NL80211_IFTYPE_P2P_DEVICE);
    g_tx_calls++;
    g_last_tx_flags = info->flags;
    g_last_tx_len = skb->len < sizeof(g_last_tx_frame) ? skb->len : sizeof(g_last_tx_frame);
    memcpy(g_last_tx_frame, skb->data, g_last_tx_len);
    int offchan = !!(info->flags & IEEE80211_TX_CTL_TX_OFFCHAN);
    free(skb->head);
    free(skb);
    if (g_auto_tx_compl) {
        yudi_awdl_wmi_tx_compl_hook(0u, offchan);
    }
}
static const struct ieee80211_ops g_ops = { mock_add_if, mock_remove_if, mock_roc, mock_cancel, mock_tx };

struct ieee80211_hw *nw_wifi_hw(void) { return &g_hw; }
const struct ieee80211_ops *nw_wifi_ops(void) { return &g_ops; }
struct ieee80211_vif *nw_wifi_sta_vif(void) { return &g_sta_vif; }
void nw_wifi_vif_add(struct ieee80211_vif *v) { (void)v; g_vif_add_calls++; }
void nw_wifi_vif_del(struct ieee80211_vif *v) { (void)v; }
int nw_sta_coex_busy(void) { return g_coex_busy; }
int nw_sta_tx_pending(void) { return g_sta_tx_pend; }
void nw_wifi_status_get(struct nw_wifi_status *st) { st->state = g_sta_state; st->freq_mhz = g_sta_home_freq; }
int nw_wifi_bss_count(void) { return g_mock_bss_n; }
int nw_wifi_bss_get(int i, struct nw_bss_info *out) {
    if (i < 0 || i >= g_mock_bss_n || !out) return -1;
    *out = g_mock_bss[i];
    return 0;
}

int yudi_ath11k_vdev_id_for_vif(struct ieee80211_vif *vif) {
    return (vif && vif->type == NL80211_IFTYPE_P2P_DEVICE) ? 1 : 0;
}
int yudi_ath11k_reg_alpha2(char out[3]) {
    out[0] = g_mock_cc[0]; out[1] = g_mock_cc[1]; out[2] = '\0';
    return (g_mock_cc[0] >= 'A' && g_mock_cc[0] <= 'Z' && !(g_mock_cc[0] == 'X' && g_mock_cc[1] == 'X')) ? 0 : -1;
}
int yudi_ath11k_set_awdl_rx_filter(int mode, int rxcfg) {
    g_rxf_calls++;
    if (g_rxf_fail_once_mode == mode) {
        g_rxf_fail_once_mode = -1;
        return -EBUSY;
    }
    g_last_rxf_mode = mode;
    g_last_rxf_cfg = rxcfg;
    return 0;
}

struct sk_buff *alloc_skb(unsigned size, int gfp) {
    (void)gfp;
    struct sk_buff *s = (struct sk_buff *)calloc(1, sizeof *s);
    s->head = (uint8_t *)calloc(1, size);
    s->data = s->head;
    return s;
}
void skb_reserve(struct sk_buff *skb, unsigned len) { skb->data += len; }
uint8_t *skb_put(struct sk_buff *skb, unsigned len) {
    uint8_t *p = skb->data + skb->len;
    skb->len += len;
    return p;
}

static __attribute__((unused)) void on_bt(int active) { if (g_bt_edge_n < 32) g_bt_edges[g_bt_edge_n++] = active; }
static __attribute__((unused)) void on_state(const struct nw_wifi_awdl_status *st) { g_state_events++; g_last_state = *st; }
static __attribute__((unused)) void on_act(const struct nw_wifi_awdl_action_meta *meta, const uint8_t *body, size_t len) {
    (void)meta; (void)body; (void)len; g_act_rx_calls++;
}
static __attribute__((unused)) void on_rx(const uint8_t *eth, size_t len) {
    g_data_rx_calls++;
    g_last_rx_eth_len = len < sizeof(g_last_rx_eth) ? len : sizeof(g_last_rx_eth);
    memcpy(g_last_rx_eth, eth, g_last_rx_eth_len);
}
"""


def run_full_proto_harness(main_body: str, tag: str) -> str:
    with tempfile.TemporaryDirectory() as td:
        inc = Path(td) / "inc"
        for rel, content in MOCK_HEADERS.items():
            p = inc / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        c = Path(td) / f"{tag}.c"
        exe = Path(td) / tag
        c.write_text(HARNESS_PREAMBLE + "\n" + main_body + "\n", encoding="utf-8")
        subprocess.run(
            [
                "clang", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-Wall", "-Wextra", "-Werror",
                "-DYUDI_AWDL_FULL_PROTO=1",
                "-I", str(inc),
                "-I", str(ROOT / "package"),
                "-I", str(ROOT / "drivers/YudiAth11k"),
                str(ROOT / "drivers/YudiAth11k/nw_p2p_awdl.c"),
                str(ROOT / "drivers/YudiAth11k/nw_awdl_proto.c"),
                str(ROOT / "drivers/YudiAth11k/YudiAwdlRadio.c"),
                str(c),
                "-o", str(exe),
            ],
            check=True,
        )
        res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
        return res.stdout


class TestYudiAwdl(unittest.TestCase):
    def test_t_bss_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            inc = Path(td) / "inc"
            for rel, content in MOCK_HEADERS.items():
                p = inc / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            sources = [
                ("nw_p2p_awdl.c", []),
                ("nw_awdl_proto.c", []),
                ("YudiAwdlRadio.c", ["-DYUDI_AWDL_FULL_PROTO=1"]),
            ]
            total_data_bss = 0
            breakdown: dict[str, int] = {}
            for src_name, extra in sources:
                obj = Path(td) / (Path(src_name).stem + ".o")
                subprocess.run(
                    [
                        "clang", "-O2", "-fno-common", "-Wall", "-Wextra", "-Werror",
                        *extra,
                        "-I", str(inc),
                        "-I", str(ROOT / "package"),
                        "-I", str(ROOT / "drivers/YudiAth11k"),
                        "-c", str(ROOT / "drivers/YudiAth11k" / src_name),
                        "-o", str(obj),
                    ],
                    check=True,
                )
                size_out = subprocess.check_output(["size", "-m", str(obj)], text=True)
                sec_bytes = 0
                for m in re.finditer(r"Section (?:\((?:__DATA|__DATA_DIRTY),\s*)?__(?:data|bss|common)\)?:\s*(\d+)", size_out):
                    sec_bytes += int(m.group(1))
                breakdown[src_name] = sec_bytes
                total_data_bss += sec_bytes
            print(f"T_BSS_BUDGET breakdown={breakdown} total={total_data_bss} B")
            self.assertLess(total_data_bss, 2048, f"Combined .data+.bss={total_data_bss} >= 2048: {breakdown}")
            self.assertEqual(breakdown["nw_awdl_proto.c"], 0)
            self.assertLessEqual(breakdown["nw_p2p_awdl.c"], 16)

    def test_t_p2p_vif_and_sync_heartbeat(self) -> None:
        body = r"""
int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    uint8_t mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };

    /* 2048 B service TLVs accepted (> 512 B) */
    uint8_t big_tlv[1200];
    memset(big_tlv, 0, sizeof big_tlv);
    assert(nw_wifi_awdl_set_service_tlvs(big_tlv, sizeof big_tlv) == 0);
    assert(nw_wifi_awdl_set_service_tlvs(big_tlv, 2049) == -EINVAL);

    /* Configure enable=1 -> zero synchronous mac80211 calls */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, mac) == 0);
    assert(g_add_if_calls == 0 && g_roc_calls == 0 && g_tx_calls == 0);

    /* First step lazily creates P2P_DEVICE vif + starts ROC, NOT ready until FOREIGN_CHAN */
    yudi_awdl_step();
    assert(g_add_if_calls == 1 && g_last_add_iftype == NL80211_IFTYPE_P2P_DEVICE);
    assert(g_vif_add_calls == 1);
    assert(yudi_awdl_is_p2p_vdev(1) == 1);
    assert(yudi_awdl_is_p2p_vdev(0) == 0);
    assert(g_roc_calls == 1);
    assert(g_tx_calls == 0); /* No premature TX before FOREIGN_CHAN! */

    /* Another step before FOREIGN_CHAN still sends 0 frames */
    yudi_awdl_step();
    assert(g_tx_calls == 0);

    /* FOREIGN_CHAN event -> step marks roc_ready, sets HTT filter mode 1, emits PSF + MIF */
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 1);
    assert(g_tx_calls >= 2);
    assert((g_last_tx_flags & IEEE80211_TX_CTL_TX_OFFCHAN) != 0u);
    assert((g_last_tx_flags & IEEE80211_TX_CTL_NO_ACK) != 0u);

    /* 1476 B action TX accepted (with valid Apple AWDL header 7f 00 17 f2 08 10) */
    uint8_t dst[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };
    uint8_t act_body[1400];
    memset(act_body, 0, sizeof act_body);
    act_body[0] = 0x7f; act_body[1] = 0x00; act_body[2] = 0x17; act_body[3] = 0xf2;
    act_body[4] = 0x08; act_body[5] = 0x10; act_body[6] = 0x03;
    assert(nw_wifi_awdl_tx_action(dst, g_last_roc_freq, act_body, sizeof act_body) == 0);
    int before_tx = g_tx_calls;
    yudi_awdl_step();
    assert(g_tx_calls == before_tx + 1);

    /* WMI TX in-flight cap <= 6 on normal dwell (< 68 ms) + D5: Action frame not dropped when full */
    g_auto_tx_compl = 0;
    uint8_t eth[128] = {0};
    eth[0] = 0x02; eth[1] = 0xaa; eth[6] = 0x06; eth[12] = 0x86; eth[13] = 0xdd;
    for (int i = 0; i < 10; i++) assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    before_tx = g_tx_calls;
    yudi_awdl_step();
    assert(g_tx_calls - before_tx == 6);
    /* Queue an action frame while in-flight is saturated (6/6): must stay queued, not dropped */
    assert(nw_wifi_awdl_tx_action(dst, g_last_roc_freq, act_body, sizeof act_body) == 0);
    yudi_awdl_step();
    assert(g_tx_calls - before_tx == 6);
    /* Release all 6 in-flight completions -> next step sends the preserved action frame + remaining data */
    for (int i = 0; i < 6; i++) yudi_awdl_wmi_tx_compl_hook(0u, 1);
    g_auto_tx_compl = 1;
    before_tx = g_tx_calls;
    yudi_awdl_step();
    assert(g_tx_calls - before_tx == 5); /* 1 preserved action + 4 remaining data */

    /* Disable + re-enable reuses existing P2P_DEVICE vif (add_interface stays 1!) */
    assert(nw_wifi_awdl_configure(0, 0, NULL) == 0);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0);
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, mac) == 0);
    g_now_ms += 200;
    yudi_awdl_step();
    assert(g_add_if_calls == 1);

    puts("T_P2P_VIF_AND_SYNC_HEARTBEAT_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_p2p_vif")
        self.assertIn("T_P2P_VIF_AND_SYNC_HEARTBEAT_PASS", out)

    def test_t_master_election_and_peer_discovery(self) -> None:
        body = r"""
int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    /* S5-3: Distinct higher MAC (FE:EE:DD:CC:BB:AA > peer 02:AA:BB:CC:DD:EE) configured
     * AFTER nw_wifi_awdl_set_service_tlvs() already allocated g_awdl with default MAC! */
    uint8_t distinct_mac[6] = { 0xfe, 0xee, 0xdd, 0xcc, 0xbb, 0xaa };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    uint8_t tlv_init[8] = { 0x06, 0x05, 0x00, 0, 0, 0, 0, 0 };
    assert(nw_wifi_awdl_set_service_tlvs(tlv_init, sizeof tlv_init) == 0);
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, distinct_mac) == 0);
    yudi_awdl_step();

    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    assert(st.is_master == 1);
    assert(memcmp(st.master_mac, distinct_mac, 6) == 0);
    assert(st.self_metric == 50u);

    /* Build a real Apple peer PSF with standard metric == 60 (beats yudi metric 50 even with lower MAC!) */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(peer != NULL);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    peer->election.self_metric = 60u;
    peer->election.master_metric = 60u;
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500];
    size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(psf_len >= NW_AWDL_MIN_ACTION_FRAME_LEN);

    /* Inject via WMI mgmt RX hook and step -> yudi subordinates to Apple peer */
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    nw_wifi_awdl_status_get(&st);
    assert(st.peer_count == 1);
    assert(st.is_master == 0);
    assert(memcmp(st.master_mac, peer_mac, 6) == 0);
    assert(g_act_rx_calls == 1);

    /* Expire peer after > 5000 ms -> return to self-master with distinct_mac */
    g_now_ms += 6000;
    yudi_awdl_step();
    nw_wifi_awdl_status_get(&st);
    assert(st.peer_count == 0);
    assert(st.is_master == 1);
    assert(memcmp(st.master_mac, distinct_mac, 6) == 0);

    free(peer);
    puts("T_MASTER_ELECTION_AND_PEER_DISCOVERY_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_election")
        self.assertIn("T_MASTER_ELECTION_AND_PEER_DISCOVERY_PASS", out)

    def test_t_data_encap_decap_and_dedup(self) -> None:
        body = r"""
int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    /* 1. Direct YudiAwdlFrame.h Apple AWDL LLC/SNAP + 8B subheader test */
    uint8_t apple_qos[26 + 8 + 8 + 4] = {0};
    apple_qos[0] = 0x88; apple_qos[1] = 0x00;
    memcpy(apple_qos + 4, self_mac, 6);
    memcpy(apple_qos + 10, peer_mac, 6);
    memcpy(apple_qos + 16, yudi_awdl_bssid, 6);
    /* AA AA 03 00 17 F2 08 00 */
    apple_qos[26] = 0xaa; apple_qos[27] = 0xaa; apple_qos[28] = 0x03;
    apple_qos[29] = 0x00; apple_qos[30] = 0x17; apple_qos[31] = 0xf2;
    apple_qos[32] = 0x08; apple_qos[33] = 0x00;
    /* 03 04 <seq> 00 00 86 dd */
    apple_qos[34] = 0x03; apple_qos[35] = 0x04;
    apple_qos[40] = 0x86; apple_qos[41] = 0xdd;
    apple_qos[42] = 0x60; apple_qos[43] = 0x00; apple_qos[44] = 0xbe; apple_qos[45] = 0xef;
    uint8_t eth_out[1600];
    size_t elen = yudi_awdl_data_to_eth(apple_qos, sizeof apple_qos, eth_out, sizeof eth_out);
    assert(elen == 14u + 4u);
    assert(eth_out[12] == 0x86 && eth_out[13] == 0xdd);
    assert(eth_out[14] == 0x60 && eth_out[17] == 0xef);
    /* Truncated Apple subheader -> 0 */
    assert(yudi_awdl_data_to_eth(apple_qos, 26 + 15, eth_out, sizeof eth_out) == 0);

    /* 1b. S5-2: NATIVE_WIFI QoS-stripped Data frame (fc=0x0088, AA AA 03 00 17 F2 08 00 at +24) */
    uint8_t nwifi_qos[24 + 8 + 8 + 40];
    memset(nwifi_qos, 0, sizeof nwifi_qos);
    nwifi_qos[0] = 0x88; nwifi_qos[1] = 0x00;
    memcpy(nwifi_qos + 4, self_mac, 6);
    memcpy(nwifi_qos + 10, peer_mac, 6);
    memcpy(nwifi_qos + 16, yudi_awdl_bssid, 6);
    nwifi_qos[22] = 0x10; nwifi_qos[23] = 0x00;
    nwifi_qos[24] = 0xaa; nwifi_qos[25] = 0xaa; nwifi_qos[26] = 0x03;
    nwifi_qos[27] = 0x00; nwifi_qos[28] = 0x17; nwifi_qos[29] = 0xf2;
    nwifi_qos[30] = 0x08; nwifi_qos[31] = 0x00;
    nwifi_qos[32] = 0x03; nwifi_qos[33] = 0x04;
    nwifi_qos[38] = 0x86; nwifi_qos[39] = 0xdd;
    nwifi_qos[40] = 0x60; /* IPv6 version 6, payload len = 0 */
    elen = yudi_awdl_data_to_eth(nwifi_qos, sizeof nwifi_qos, eth_out, sizeof eth_out);
    assert(elen == 14u + 40u);
    assert(eth_out[12] == 0x86 && eth_out[13] == 0xdd && eth_out[14] == 0x60);

    /* 2. Full TX encap -> DP RX decap -> retry dedup + NATIVE_WIFI QoS-stripped DP RX */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    yudi_awdl_step();
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();

    assert(yudi_awdl_dp_rx_dot11_hook(nwifi_qos, sizeof nwifi_qos, -42, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == 1 && g_last_rx_eth_len == 14u + 40u);

    uint8_t tx_eth[14 + 40];
    memset(tx_eth, 0, sizeof tx_eth);
    memcpy(tx_eth, peer_mac, 6);
    memcpy(tx_eth + 6, self_mac, 6);
    tx_eth[12] = 0x86; tx_eth[13] = 0xdd;
    tx_eth[14] = 0x60; /* IPv6 version 6, payload len = 0 */
    assert(nw_wifi_awdl_tx(tx_eth, sizeof tx_eth) == 0);
    yudi_awdl_step();
    assert(g_last_tx_len >= 40u);
    assert(memcmp(g_last_tx_frame + 16, yudi_awdl_bssid, 6) == 0);

    /* Feed captured 802.11 AWDL Data frame into DP RX hook */
    uint8_t rx_dot11[2048];
    size_t rx_len = g_last_tx_len;
    memcpy(rx_dot11, g_last_tx_frame, rx_len);
    assert(yudi_awdl_dp_rx_dot11_hook(rx_dot11, rx_len, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == 2);
    assert(g_last_rx_eth_len == sizeof tx_eth);
    assert(memcmp(g_last_rx_eth, tx_eth, sizeof tx_eth) == 0);

    /* Exact retry duplicate (same sa + sc + tid) must be dedup-dropped! */
    assert(yudi_awdl_dp_rx_dot11_hook(rx_dot11, rx_len, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == 2);

    /* 3. S5-3: Unicast Data TX held on ch 6 (2437) for peer whose chanseq is all 149 (5745),
     * then transmitted cleanly once ROC switches to 5745! */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(peer != NULL);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    uint16_t all_149[16];
    for (int i = 0; i < 16; i++) all_149[i] = 5745u;
    assert(nw_awdl_proto_set_chanseq_mhz(peer, all_149, 16) == 0);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500];
    size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* Force our next ROC to 2437 (ch 6) by expiring current ROC and setting chanseq to {2437, 5745, ...} */
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();
    uint16_t ch6_only[16];
    for (int i = 0; i < 16; i++) ch6_only[i] = (i == 0) ? 2437u : 5745u;
    assert(nw_wifi_awdl_set_chanseq(ch6_only, 16) == 0);
    g_now_ms += 200;
    /* Align to slot 0 (2437 MHz) by re-configuring with ch6_only */
    uint8_t dummy_act[16] = { 0x7f, 0x00, 0x17, 0xf2, 0x08, 0x10, 0x03 };
    assert(nw_wifi_awdl_tx_action(peer_mac, 2437u, dummy_act, sizeof dummy_act) == 0);
    yudi_awdl_step();
    assert(g_last_roc_freq == 2437u);
    yudi_awdl_scan_event_hook(1, 2437u);
    yudi_awdl_step(); /* drains dummy_act */

    /* Queue unicast Data to peer_mac while on 2437 -> must NOT transmit (held in tx_q!) */
    struct nw_wifi_awdl_status st_before;
    nw_wifi_awdl_status_get(&st_before);
    assert(nw_wifi_awdl_tx(tx_eth, sizeof tx_eth) == 0);
    yudi_awdl_step();
    struct nw_wifi_awdl_status st_on_ch6;
    nw_wifi_awdl_status_get(&st_on_ch6);
    assert(st_on_ch6.tx_data == st_before.tx_data);

    /* Now switch ROC to 5745 (ch 149) -> held unicast Data transmits cleanly! */
    yudi_awdl_scan_event_hook(2, 2437u);
    yudi_awdl_step();
    g_now_ms += 200;
    assert(nw_wifi_awdl_tx_action(peer_mac, 5745u, dummy_act, sizeof dummy_act) == 0);
    yudi_awdl_step();
    assert(g_last_roc_freq == 5745u);
    yudi_awdl_scan_event_hook(1, 5745u);
    yudi_awdl_step();
    struct nw_wifi_awdl_status st_on_149;
    nw_wifi_awdl_status_get(&st_on_149);
    assert(st_on_149.tx_data == st_before.tx_data + 1u);
    free(peer);

    puts("T_DATA_ENCAP_DECAP_AND_DEDUP_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_data_dedup")
        self.assertIn("T_DATA_ENCAP_DECAP_AND_DEDUP_PASS", out)

    def test_t_sta_coex_and_sleep_quiesce(self) -> None:
        body = r"""
int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };

    /* Disabled -> next_wait_us returns default untouched */
    assert(nw_wifi_awdl_next_wait_us(25000u) == 25000u);

    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    yudi_awdl_step();
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();
    assert(g_last_rxf_mode >= 1);
    assert(nw_wifi_awdl_next_wait_us(25000u) == 2000u);

    /* STA coex busy immediately cancels ROC and reverts HTT RX filter to mode 0 */
    g_coex_busy = 1;
    g_now_ms += 10;
    yudi_awdl_step();
    assert(g_cancel_calls == 1);
    assert(g_last_rxf_mode == 0);
    g_coex_busy = 0;

    /* Mandatory home-channel gap while en0 is NW_STA_UP (>= 32 ms even with TX queued) */
    uint8_t eth[64] = {0};
    eth[0] = 0x02; eth[12] = 0x86; eth[13] = 0xdd;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    int rocs_before = g_roc_calls;
    g_now_ms += 31;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before);
    assert(g_last_rxf_mode == 0);
    g_now_ms += 1;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before + 1);

    /* Sleep quiesce: zero synchronous cancel, async cancel + mode 0 on next step */
    int cancels_before = g_cancel_calls;
    nw_wifi_awdl_sleep_quiesce();
    assert(g_cancel_calls == cancels_before);
    assert(yudi_awdl_tx_pending() == 1);
    assert(nw_wifi_awdl_next_wait_us(25000u) == 25000u);
    yudi_awdl_step();
    assert(g_cancel_calls == cancels_before + 1);
    assert(g_last_rxf_mode == 0);

    puts("T_STA_COEX_AND_SLEEP_QUIESCE_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_coex_sleep")
        self.assertIn("T_STA_COEX_AND_SLEEP_QUIESCE_PASS", out)

    def test_t_country_and_diag(self) -> None:
        body = r"""
int main(void) {
    char cc[3] = {0};
    /* S5-3: Cached AP beacon Country IE (id 7) fallback when reg_alpha2 is unavailable ("XX") */
    g_mock_cc[0] = 'X'; g_mock_cc[1] = 'X';
    g_mock_bss_n = 1;
    memset(&g_mock_bss[0], 0, sizeof g_mock_bss[0]);
    g_mock_bss[0].signal_dbm = -48;
    g_mock_bss[0].ie_len = 8;
    g_mock_bss[0].ie[0] = 7u; g_mock_bss[0].ie[1] = 6u;
    g_mock_bss[0].ie[2] = 'C'; g_mock_bss[0].ie[3] = 'N';
    nw_wifi_country_get(cc);
    assert(strcmp(cc, "CN") == 0);
    g_mock_bss_n = 0;

    g_mock_cc[0] = 'C'; g_mock_cc[1] = 'N';
    nw_wifi_country_get(cc);
    assert(strcmp(cc, "CN") == 0);

    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    yudi_awdl_step();

    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    int has_149 = 0, has_44 = 0;
    for (int i = 0; i < 16; i++) {
        if (st.chanseq[i] == 149) has_149 = 1;
        if (st.chanseq[i] == 44) has_44 = 1;
    }
    assert(has_149 == 1 && has_44 == 0);

    /* Switch regulatory alpha2 to US -> chanseq updates to include ch 44 as primary social */
    g_mock_cc[0] = 'U'; g_mock_cc[1] = 'S';
    yudi_awdl_step();
    nw_wifi_awdl_status_get(&st);
    has_44 = 0;
    for (int i = 0; i < 16; i++) {
        if (st.chanseq[i] == 44) has_44 = 1;
    }
    assert(has_44 == 1 && st.chanseq[0] == 44);

    /* rxcfg get/set & diag text */
    assert(nw_wifi_awdl_rxcfg(0, 0) == 0);
    assert(nw_wifi_awdl_rxcfg(1, 3) == 3);
    assert(nw_wifi_awdl_rxcfg(0, 0) == 3);
    char diag[384] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "en=1") != NULL);
    assert(strstr(diag, "cc=US") != NULL);
    assert(strstr(diag, "vdev=1") != NULL);
    assert(strstr(diag, "rxcfg=3") != NULL);
    assert(strstr(diag, "wmi=(") != NULL);
    assert(strstr(diag, "rxpath=(") != NULL);

    puts("T_COUNTRY_AND_DIAG_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_country_diag")
        self.assertIn("T_COUNTRY_AND_DIAG_PASS", out)

    def test_t_ath11k_patch_anchors(self) -> None:
        # 1. Unconditional build-script, BootDiagExport.c, and package/*.cpp wiring checks
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        subprocess.run(["python3", "-m", "py_compile", str(bld_path)], check=True)
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        stage_py = (ROOT / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        subprocess.run(["python3", "-m", "py_compile", str(ROOT / "scripts/stage_yudi_device.py")], check=True)
        stage_tree = ast.parse(stage_py)
        bde_val = None
        for node in stage_tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "BOOT_DIAG_EXPORT_C":
                        bde_val = ast.literal_eval(node.value)
        self.assertIsInstance(bde_val, str)
        self.assertNotIn("\x00", bde_val)
        self.assertIn("SYSCTL_PROC(_kern, OID_AUTO, yudi_awdl,", bde_val)
        self.assertIn("SYSCTL_PROC(_kern, OID_AUTO, yudi_awdl_rxcfg,", bde_val)
        self.assertIn("nw_wifi_awdl_diag_text(", bde_val)
        self.assertIn("nw_wifi_awdl_rxcfg(", bde_val)

        plat = (ROOT / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertIn("nw_wifi_awdl_next_wait_us(waitUs)", plat)
        awdl_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")
        self.assertNotIn("SYSCTL_PROC(", awdl_cpp)
        cdc = (ROOT / "package/YudiUsbCdc.cpp").read_text(encoding="utf-8")
        self.assertIn('!strcmp(cmd, "awdl")', cdc)
        self.assertIn('!strncmp(cmd, "awdl rxcfg", 10)', cdc)

        # 2. Linux v7.0 ath11k patch-anchor verification
        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found in sibling/WS_ROOT/dev-scratch paths")

        wmi_patched = mod.patch_ath11k_wmi((ref_dir / "wmi.c").read_text(encoding="utf-8"))
        self.assertIn("[WMI_TAG_OFFCHAN_DATA_TX_COMPL_EVENT]\n\t\t= { .min_len = 3 * sizeof(u32) },", wmi_patched)
        self.assertIn("WMI_OFFCHAN_DATA_TX_SEND_CMDID", wmi_patched)
        self.assertIn("WMI_TAG_OFFCHAN_DATA_TX_SEND_CMD", wmi_patched)
        self.assertIn("case WMI_OFFCHAN_DATA_TX_COMPLETION_EVENTID:", wmi_patched)
        offchan_compl_fn = wmi_patched.split("static void ath11k_offchan_data_tx_compl_event(")[1].split("static void ath11k_mgmt_tx_compl_event(")[0]
        self.assertIn("tx_compl_param.ack_rssi = 0;", offchan_compl_fn)
        self.assertNotIn("ev->ack_rssi", offchan_compl_fn)
        self.assertIn("yudi_awdl_wmi_mgmt_rx_hook(", wmi_patched)
        foreign_fn = wmi_patched.split("static void ath11k_wmi_event_scan_foreign_chan(")[1].split("static const char *")[0]
        self.assertIn("yudi_awdl_scan_event_hook(1, freq);", foreign_fn)
        self.assertNotIn("ieee80211_ready_on_channel(", foreign_fn)
        self.assertIn("if (!yudi_awdl_is_p2p_vdev(ar->scan.vdev_id))", wmi_patched)

        mac_patched = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))
        self.assertIn("arg->scan_f_promisc_mode = !(y_rf & 1);", mac_patched)
        self.assertIn("arg->scan_f_offchan_mgmt_tx = 1;", mac_patched)
        self.assertIn("arg->scan_f_offchan_data_tx = 1;", mac_patched)
        self.assertIn("arg->adaptive_dwell_time_mode = SCAN_DWELL_MODE_STATIC;", mac_patched)
        self.assertIn("arg->dwell_time_active_2g = stay;", mac_patched)
        self.assertIn("arg->burst_duration = 0;", mac_patched)
        self.assertIn("msecs_to_jiffies(150)", mac_patched)
        self.assertIn("vif->type == NL80211_IFTYPE_P2P_DEVICE", mac_patched)
        self.assertIn("yudi_awdl_is_dot11_data(skb->data, skb->len)", mac_patched)
        self.assertGreaterEqual(mac_patched.count("arvif->vdev_subtype == WMI_VDEV_SUBTYPE_NONE"), 3)
        self.assertIn("yudi_ath11k_reg_alpha2(", mac_patched)
        scan_fin_fn = mac_patched.split("void __ath11k_mac_scan_finish(")[1].split("void ath11k_mac_scan_finish(")[0]
        self.assertIn("if (!yudi_awdl_is_p2p_vdev(ar->scan.vdev_id))\n\t\t\t\tieee80211_remain_on_channel_expired(ar->hw);", scan_fin_fn)

        dp_rx_patched = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        rxf_fn = dp_rx_patched.split("int yudi_ath11k_set_awdl_rx_filter(")[1].split("static u32 yudi_ath11k_rx_freq")[0]
        self.assertNotIn("ATH11K_FLAG_MONITOR_STARTED", rxf_fn)
        self.assertNotIn("mon_reap_timer", rxf_fn)
        self.assertNotIn("WMI_VDEV_TYPE_MONITOR", rxf_fn)
        self.assertIn("yudi_rxf_changed", rxf_fn)
        self.assertIn("DP_RX_BUFFER_SIZE", rxf_fn)
        self.assertIn("HAL_RXDMA_BUF", rxf_fn)
        self.assertIn("HAL_RXDMA_MONITOR_STATUS", rxf_fn)
        # WCN6855 dp_rxdma_ring_sel_cfg_li FP baseline + MD/MO unicast AirDrop filters
        self.assertIn("HTT_RX_FP_DATA_PKT_FILTER_TLV_FLASG3_UCAST", rxf_fn)
        self.assertIn("HTT_RX_MD_MGMT_PKT_FILTER_TLV_FLAGS1_ACTION", rxf_fn)
        self.assertIn("HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3_UCAST", rxf_fn)

        # WCN6855 RSSI, FCS/len/overflow rejection, RAW FCS strip, safe ETHERNET2_DIX reconstruction
        rx_msdu_fn = dp_rx_patched.split("static enum yudi_awdl_verdict yudi_ath11k_rx_msdu(")[1].split("static void yudi_ath11k_reinject_sta(")[0]
        self.assertIn("DP_RX_MPDU_ERR_FCS", rx_msdu_fn)
        self.assertIn("len -= FCS_LEN;", rx_msdu_fn)
        self.assertLess(rx_msdu_fn.index("mpdu_copy = mpdu->u.wcn6855.mpdu_start;"), rx_msdu_fn.index("yudi_ath11k_from_ethernet("))

        deliver_fn = dp_rx_patched.split("static void ath11k_dp_rx_deliver_msdu(")[-1].split("static int ath11k_dp_rx_process_msdu(")[0]
        self.assertLess(deliver_fn.index("struct hal_rx_desc *y_rx_desc ="), deliver_fn.index("*rx_status = *status;"))
        self.assertIn("RX_FLAG_FAILED_FCS_CRC", deliver_fn)
        self.assertIn("(rx_status->flag & RX_FLAG_8023) && y_rx_desc", deliver_fn)
        self.assertIn("u8 awdl_buf[1552];", deliver_fn)
        self.assertIn("msdu->len <= 1536u", deliver_fn)
        self.assertNotIn("rxcb->rx_desc", deliver_fn.split("*rx_status = *status;")[1])

    def test_t_bug1_single_pdev_replenish_anchor(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_b1", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        dp_patched = mod.patch_ath11k_dp((ref_dir / "dp.c").read_text(encoding="utf-8"))
        self.assertIn("yudi_ath11k_process_rxdma(ab, id, napi, budget)", dp_patched)
        self.assertIn("ath11k_dp_rxbufs_replenish(ab, dp->mac_id, rx_ring, 0,", dp_patched)
        self.assertNotIn("ath11k_dp_rxbufs_replenish(ab, id, rx_ring, 0,", dp_patched)

        dp_rx_patched = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        rxdma_err_fn = dp_rx_patched.split("int ath11k_dp_process_rxdma_err(")[1].split("void ath11k_dp_process_reo_status(")[0]
        self.assertIn("ath11k_dp_rxbufs_replenish(ab, ar->dp.mac_id, rx_ring, num_buf_freed,", rxdma_err_fn)
        self.assertNotIn("ath11k_dp_rxbufs_replenish(ab, mac_id, rx_ring, num_buf_freed,", rxdma_err_fn)

        proc_rxdma_fn = dp_rx_patched.split("int yudi_ath11k_process_rxdma(")[1].split("static void ath11k_dp_rx_deliver_msdu(")[0]
        self.assertIn("ath11k_dp_rxbufs_replenish(ab, ar->dp.mac_id, rx_ring, taken,", proc_rxdma_fn)
        self.assertLess(proc_rxdma_fn.index("spin_unlock_bh(&srng->lock);"), proc_rxdma_fn.index("yudi_ath11k_rx_mpdu("))

        from_eth_fn = dp_rx_patched.split("static u8 *yudi_ath11k_from_ethernet(")[1].split("static enum yudi_awdl_verdict yudi_ath11k_rx_msdu(")[0]
        self.assertIn("headroom < grow", from_eth_fn)

    def test_t_bug2_boot_panel_radio_power(self) -> None:
        plat = (ROOT / "package/YudiWifiPlatform.cpp").read_text(encoding="utf-8")
        self.assertLess(plat.index("sheng_wifi_awdl_start(st.mac);"), plat.index("sheng_wifi_net_start(st.mac);"))

        awdl_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")
        m_panel = re.search(r'extern "C" void sheng_wifi_awdl_panel_power\(int on\)\s*\{.*?\n\}', awdl_cpp, re.S)
        self.assertIsNotNone(m_panel)
        assert m_panel is not None
        self.assertIn("gAwdlState->power_on || gAwdlState->power_before_sleep", m_panel.group(0))
        self.assertIn("sheng_awdl_handle_wake(gAwdlState, &kAwdlOps);", m_panel.group(0))
        self.assertIn("SHENG_A80211_EV_POWER_CHANGED", m_panel.group(0))

        # Host ASan/UBSan check of boot panel_power(1) vs explicit Wi-Fi-off preservation
        src = r"""
#include "YudiAwdlAbi.h"
#include "WifiAwdlCore.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_cfg_en = -1, g_cfg_calls = 0;
static int mock_cfg(void *c, int en, uint32_t m, const uint8_t *mac) { (void)c;(void)m;(void)mac; g_cfg_en = en; g_cfg_calls++; return 0; }
static int mock_cs(void *c, const uint16_t *f, size_t n) { (void)c;(void)f;(void)n; return 0; }
static void mock_st(void *c, struct nw_wifi_awdl_status *s) { (void)c; memset(s, 0, sizeof *s); }
static void mock_cc(void *c, char cc[3]) { (void)c; cc[0]='C'; cc[1]='N'; cc[2]=0; }
static void mock_q(void *c) { (void)c; g_cfg_en = 0; }

int main(void) {
    struct sheng_awdl_ioctl_state *st = (struct sheng_awdl_ioctl_state *)calloc(1, sizeof *st);
    uint8_t mac[6] = { 0x02, 0x11, 0x22, 0x33, 0x44, 0x55 };
    sheng_awdl_state_init(st, mac);
    struct sheng_awdl_ops ops;
    memset(&ops, 0, sizeof ops);
    ops.configure = mock_cfg; ops.set_chanseq = mock_cs; ops.status_get = mock_st;
    ops.country_get = mock_cc; ops.sleep_quiesce = mock_q;

    /* 1. Boot state: power_on=1, sleeping=0, sync_requested=1 -> panel_power(1) triggers wake + configure(1) */
    st->sync_requested = 1u;
    assert(st->power_on == 1u && st->sleeping == 0u && st->sync_enabled == 0u);
    if (st->sleeping || st->power_on || st->power_before_sleep) {
        sheng_awdl_handle_wake(st, &ops);
    }
    assert(g_cfg_calls >= 1 && g_cfg_en == 1);

    /* 2. Explicit Wi-Fi off -> panel_power(0) -> panel_power(1) must NOT re-enable AWDL */
    sheng_awdl_handle_radio_power(st, &ops, 0);
    assert(st->power_on == 0u && st->power_before_sleep == 0u);
    sheng_awdl_handle_sleep(st, &ops);
    assert(st->sleeping == 1u);
    if (st->sleeping || st->power_on || st->power_before_sleep) {
        sheng_awdl_handle_wake(st, &ops);
    }
    assert(st->sleeping == 0u && st->power_on == 0u);

    free(st);
    puts("T_BUG2_PASS");
    return 0;
}
"""
        mock_ws = """
#ifndef SHENG_WIFI_SCAN_H
#define SHENG_WIFI_SCAN_H
#include <stdint.h>
#include <string.h>
enum { SHENG_APPLE80211_C_FLAG_ACTIVE = 0x0040u };
struct sheng_wifi_channel { uint32_t version, channel, flags; };
static inline uint32_t sheng_wifi_channel_mhz(uint32_t ch, uint32_t fl) { return (fl & 0x10u) ? 5000u + ch*5u : 2407u + ch*5u; }
static inline void sheng_wifi_caps_fill(uint8_t *o) { memset(o, 0, 12); }
#endif
"""
        with tempfile.TemporaryDirectory() as td:
            inc = Path(td) / "inc"
            inc.mkdir()
            (inc / "nw_abi.h").write_text("#ifndef NW_ABI_H\n#define NW_ABI_H\n#endif\n", encoding="utf-8")
            (inc / "WifiScan.h").write_text(mock_ws, encoding="utf-8")
            (inc / "WifiScanResult.h").write_text("#ifndef SHENG_WIFI_SCAN_RESULT_H\n#define SHENG_WIFI_SCAN_RESULT_H\n#endif\n", encoding="utf-8")
            c = Path(td) / "b2.c"
            exe = Path(td) / "b2"
            c.write_text(src, encoding="utf-8")
            subprocess.run(
                ["clang", "-fsanitize=address,undefined", "-Wall", "-Wextra",
                 "-I", str(inc), "-I", str(ROOT / "package"), str(c), "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("T_BUG2_PASS", res.stdout)

    def test_t_bug3_filter_refresh_sta_reinject_and_adaptive_gap(self) -> None:
        body = r"""
int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };

    /* 1. Filter refresh on every FOREIGN_CHAN */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    yudi_awdl_step();
    int rxf_before = g_rxf_calls;
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();
    assert(g_rxf_calls == rxf_before + 1 && g_last_rxf_mode == 1);
    /* Second FOREIGN_CHAN on same mode=1 MUST re-invoke yudi_ath11k_set_awdl_rx_filter! */
    rxf_before = g_rxf_calls;
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();
    assert(g_rxf_calls == rxf_before + 1 && g_last_rxf_mode == 1);

    /* 2. Heap-backed 64-entry STA reinject dedup + rxcfg bit 14 gate + diag counters */
    assert(yudi_awdl_reinject_allowed() == 1);
    assert(yudi_awdl_sta_reinject_seen(7u, 0u, 42u, 1000000000ULL) == 0);
    assert(yudi_awdl_sta_reinject_seen(7u, 0u, 42u, 1100000000ULL) == 1); /* dup within 250 ms */
    assert(yudi_awdl_sta_reinject_seen(7u, 0u, 42u, 1300000000ULL) == 0); /* allowed after 250 ms */
    yudi_awdl_note_sta_reinject();
    nw_wifi_awdl_rxcfg(1, 0x4000);
    assert(yudi_awdl_reinject_allowed() == 0);
    nw_wifi_awdl_rxcfg(1, 0);

    /* 3. 6 ms dwell-tail TX guard: hold TX when within 6 ms of dwell end */
    int tx_before = g_tx_calls;
    uint8_t eth[64] = {0};
    eth[0] = 0x02; eth[12] = 0x86; eth[13] = 0xdd;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    g_now_ms += (uint64_t)(g_last_roc_dur - 5);
    yudi_awdl_step();
    assert(g_tx_calls == tx_before); /* held by 6 ms tail guard */

    /* End ROC and let discovery boost expire (> 3000 ms) */
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();
    /* Clear queued TX by disabling/re-enabling past cooldown, or draining on next ROC */
    g_now_ms += 4000;
    yudi_awdl_step(); /* starts ROC & drains eth */
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();

    /* 4a. Beacon-only ticks (frames += 1; beacons += 1 every 100 ms) must keep sta_busy == 0
     * and allow the 640 ms idle !sta_busy gap (never pinned to 960 ms by AP beacons!). */
    g_sta_home_freq = 5180u;
    int rocs_before = g_roc_calls;
    for (int i = 0; i < 6; i++) {
        g_now_ms += 100;
        nw_wifi_stats.frames += 1u;
        nw_wifi_stats.beacons += 1u;
        yudi_awdl_step();
    }
    assert(g_roc_calls == rocs_before); /* 600 ms < 640 ms */
    char diag_idle[384] = {0};
    assert(nw_wifi_awdl_diag_text(diag_idle, sizeof diag_idle) == 0);
    assert(strstr(diag_idle, "sta_busy=0") != NULL);
    g_now_ms += 40;
    nw_wifi_stats.frames += 1u;
    nw_wifi_stats.beacons += 1u;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before + 1); /* 640 ms -> ROC starts under beacon-only traffic! */

    /* End that ROC cleanly */
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();

    /* 4b. Real non-beacon STA data ticks (frames += 10 without beacons) set sta_busy == 1
     * and enforce the 960 ms STA-busy quiet gap! */
    nw_wifi_stats.frames += 10u;
    rocs_before = g_roc_calls;
    g_now_ms += 500;
    yudi_awdl_step(); /* refreshes sta_busy */
    assert(g_roc_calls == rocs_before);
    g_now_ms += 459;
    nw_wifi_stats.frames += 10u;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before); /* 959 ms < 960 ms */
    g_now_ms += 1;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before + 1); /* 960 ms -> ROC starts */

    /* Diag text includes reinj=1 and sta_busy=1 */
    char diag[384] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "reinj=1") != NULL);
    assert(strstr(diag, "sta_busy=1") != NULL);

    /* 5. Cycle 6: Same-channel home_freq == next_freq STILL enforces STA-priority 960 ms quiet gap & 36 ms dwell! */
    uint32_t same_freq = g_last_roc_freq;
    yudi_awdl_scan_event_hook(2, same_freq);
    yudi_awdl_step();
    g_sta_home_freq = same_freq;
    rocs_before = g_roc_calls;
    nw_wifi_stats.frames += 10u; /* keep sta_busy=1 */
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before); /* 0 ms < 960 ms -> held! */
    g_now_ms += 959;
    nw_wifi_stats.frames += 10u;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before); /* 959 ms < 960 ms -> still held! */
    g_now_ms += 1;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before + 1 && g_last_roc_dur == 36);
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();

    /* 6. S5-v2-1: 1 Hz en0 ping under synced US Apple Master peer:
     *    - sta_busy=1 holds at +500 ms and +900 ms (1100 ms hold)
     *    - off-channel ROCs use 36 ms dwell, land on social channels only, total <= 250 ms / 5000 ms (>= 95% en0 airtime)
     *    - synced Apple peer stays alive (peer_count == 1) across the entire 5000 ms run! */
    g_mock_cc[0] = 'U'; g_mock_cc[1] = 'S';
    g_sta_home_freq = 5180u;
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(peer != NULL);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "US");
    peer->election.self_metric = 60u;
    peer->election.master_metric = 60u;
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500];
    size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5220u, -45) == 1);
    yudi_awdl_step();

    struct nw_wifi_awdl_status st6;
    nw_wifi_awdl_status_get(&st6);
    assert(st6.peer_count == 1 && st6.is_master == 0);

    /* Ensure discovery boost has expired before starting the 5000 ms 1 Hz ping window */
    g_now_ms += 1000;
    nw_wifi_stats.frames += 2u; /* 1 Hz ping starts */
    yudi_awdl_step();
    if (g_roc_calls > 0) {
        yudi_awdl_scan_event_hook(2, g_last_roc_freq);
        yudi_awdl_step();
    }

    uint64_t total_offchan_ms = 0;
    int active_roc = 0;
    uint64_t active_roc_end_ms = 0;
    int checked_500 = 0, checked_900 = 0;
    for (uint64_t elapsed = 20; elapsed <= 5000; elapsed += 20) {
        g_now_ms += 20;
        if ((elapsed % 1000u) == 0u) {
            nw_wifi_stats.frames += 2u; /* 1 Hz en0 ping */
        }
        int prev_rocs = g_roc_calls;
        if (active_roc && g_now_ms >= active_roc_end_ms) {
            yudi_awdl_scan_event_hook(2, g_last_roc_freq);
            active_roc = 0;
        }
        yudi_awdl_step();
        if (g_roc_calls > prev_rocs) {
            assert(g_last_roc_dur == 36);
            assert(g_last_roc_freq == 2437u || g_last_roc_freq == 5220u || g_last_roc_freq == 5745u);
            total_offchan_ms += (uint64_t)g_last_roc_dur;
            active_roc = 1;
            active_roc_end_ms = g_now_ms + (uint64_t)g_last_roc_dur;
            yudi_awdl_scan_event_hook(1, g_last_roc_freq);
            /* Feed a fresh peer PSF on this active AW social slot */
            psf_len = 0;
            assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
            assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, g_last_roc_freq, -45) == 1);
            yudi_awdl_step();
        }
        if (elapsed == 1500u) {
            char d500[384] = {0};
            assert(nw_wifi_awdl_diag_text(d500, sizeof d500) == 0);
            assert(strstr(d500, "sta_busy=1") != NULL);
            checked_500 = 1;
        }
        if (elapsed == 1900u) {
            char d900[384] = {0};
            assert(nw_wifi_awdl_diag_text(d900, sizeof d900) == 0);
            assert(strstr(d900, "sta_busy=1") != NULL);
            checked_900 = 1;
        }
    }
    assert(checked_500 == 1 && checked_900 == 1);
    assert(total_offchan_ms > 0u && total_offchan_ms <= 250u);
    nw_wifi_awdl_status_get(&st6);
    assert(st6.peer_count == 1);
    free(peer);

    puts("T_BUG3_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_bug3")
        self.assertIn("T_BUG3_PASS", out)

    def test_t_hwdp_vht80_and_addba_lifecycle(self) -> None:
        body = r"""
static int g_dp_sync_calls = 0;
static uint32_t g_dp_last_freq = 0;
static uint8_t g_dp_last_bw = 0;
static int g_dp_ensure_peer_calls = 0;
static int g_dp_setup_rx_ba_calls = 0;
static uint16_t g_dp_last_ba_win = 0;
static int g_dp_tx_data_calls = 0;
static uint8_t g_dp_last_tx_tid = 0xff;
static uint16_t g_dp_last_tx_fc = 0;
static int g_dp_tx_mgmt_calls = 0;
static int g_dp_addba_req_tx = 0;
static int g_dp_addba_resp_tx = 0;
static int g_dp_mcast_mgmt_tx = 0;
static int g_dp_teardown_calls = 0;
static int g_cancel_before_sync = 0;

static int dp_sync_vdev(void *ctx, const uint8_t self_mac[6], uint32_t freq_mhz, uint8_t bw_mhz) {
    (void)ctx; (void)self_mac;
    g_dp_sync_calls++;
    g_dp_last_freq = freq_mhz;
    g_dp_last_bw = bw_mhz;
    if (g_dp_sync_calls == 1 && g_cancel_calls >= 1) g_cancel_before_sync = 1;
    return 0;
}
static int dp_ensure_peer(void *ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)ctx; (void)peer_mac;
    assert(is_vht80 == 1 && max_nss >= 1);
    g_dp_ensure_peer_calls++;
    return 0;
}
static int dp_reset_peer(void *ctx, const uint8_t peer_mac[6]) { (void)ctx; (void)peer_mac; return 0; }
static int dp_setup_rx_ba(void *ctx, const uint8_t peer_mac[6], uint8_t tid, uint16_t win_sz, uint16_t ssn) {
    (void)ctx; (void)peer_mac; (void)tid; (void)ssn;
    g_dp_setup_rx_ba_calls++;
    g_dp_last_ba_win = win_sz;
    return 0;
}
static int dp_tx_data(void *ctx, const uint8_t *frame, size_t len, uint8_t tid, int raw_encap) {
    (void)ctx; (void)raw_encap;
    assert(len >= 26u);
    g_dp_tx_data_calls++;
    g_dp_last_tx_tid = tid;
    g_dp_last_tx_fc = (uint16_t)(frame[0] | ((uint16_t)frame[1] << 8));
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_tx_mgmt(void *ctx, const uint8_t *frame, size_t len, int no_ack) {
    (void)ctx;
    g_dp_tx_mgmt_calls++;
    if (len >= 33u && (frame[0] & 0xfcu) == 0xd0u && frame[24] == 3u) {
        if (frame[25] == 0u) g_dp_addba_req_tx++;
        else if (frame[25] == 1u) g_dp_addba_resp_tx++;
    } else if (len >= 24u && (frame[0] & 0x0cu) == 0x08u && (frame[4] & 1u) && no_ack) {
        g_dp_mcast_mgmt_tx++;
    }
    return 0;
}
static void dp_teardown(void *ctx) { (void)ctx; g_dp_teardown_calls++; }

static const struct yudi_awdl_hw_dp_ops g_dp_ops = {
    dp_sync_vdev, dp_ensure_peer, dp_reset_peer, dp_setup_rx_ba, dp_tx_data, dp_tx_mgmt, dp_teardown
};

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_dp_ops, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    /* Concurrent mode (sta_up == 1): idle starts on Track A P2P ROC, NOT HWDP */
    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    yudi_awdl_step();
    assert(g_roc_calls == 1 && g_dp_sync_calls == 0);

    /* Discover Apple peer via PSF */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(peer != NULL);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500];
    size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* Queue unicast Ethernet frame -> must cancel active ROC FIRST, then sync_vdev(5745, 80) */
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6);
    memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    assert(nw_wifi_awdl_next_wait_us(25000u) == 250u);
    yudi_awdl_step();
    assert(g_dp_sync_calls == 1 && g_dp_last_freq == 5745u && g_dp_last_bw == 80u);
    assert(g_cancel_before_sync == 1);
    assert(g_dp_ensure_peer_calls >= 1);
    assert(g_dp_tx_data_calls == 1 && g_dp_last_tx_tid == 0u);
    assert((g_dp_last_tx_fc & 0x0088u) == 0x0088u); /* QoS Data */
    assert(g_dp_addba_req_tx == 1); /* Proactive ADDBA_REQ sent */
    assert(yudi_awdl_hwdp_busy() == 1);

    /* Multicast data while HWDP active -> tx_mgmt(..., no_ack=1) */
    uint8_t mcast[64] = {0};
    mcast[0] = 0x33; mcast[1] = 0x33; memcpy(mcast + 6, self_mac, 6);
    mcast[12] = 0x86; mcast[13] = 0xdd; mcast[14] = 0x60;
    assert(nw_wifi_awdl_tx(mcast, sizeof mcast) == 0);
    yudi_awdl_step();
    assert(g_dp_mcast_mgmt_tx == 1);

    /* Incoming ADDBA_REQ from peer -> setup_rx_ba(win<=64) + ADDBA_RESP via tx_mgmt */
    uint8_t addba_req[33] = {0};
    addba_req[0] = 0xd0;
    memcpy(addba_req + 4, self_mac, 6);
    memcpy(addba_req + 10, peer_mac, 6);
    memcpy(addba_req + 16, yudi_awdl_bssid, 6);
    addba_req[24] = 3u; addba_req[25] = 0u; addba_req[26] = 7u;
    uint16_t bap = (uint16_t)(1u | 2u | (0u << 2) | (64u << 6));
    addba_req[27] = (uint8_t)(bap & 0xffu); addba_req[28] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_wmi_mgmt_rx_hook(addba_req, sizeof addba_req, 5745u, -45) == 1);
    yudi_awdl_step();
    assert(g_dp_setup_rx_ba_calls == 1 && g_dp_last_ba_win == 64u);
    assert(g_dp_addba_resp_tx == 1);

    /* Incoming ADDBA_RESP(status=0) -> both TX+RX BA live -> hwdp_5g_lock (16/16 ch 149 slots!) */
    uint8_t addba_resp[33] = {0};
    addba_resp[0] = 0xd0;
    memcpy(addba_resp + 4, self_mac, 6);
    memcpy(addba_resp + 10, peer_mac, 6);
    memcpy(addba_resp + 16, yudi_awdl_bssid, 6);
    addba_resp[24] = 3u; addba_resp[25] = 1u; addba_resp[26] = 1u;
    addba_resp[27] = 0u; addba_resp[28] = 0u; /* status = 0 */
    addba_resp[29] = (uint8_t)(bap & 0xffu); addba_resp[30] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_dp_rx_dot11_hook(addba_resp, sizeof addba_resp, -45, 5745u, 3) == 1);
    yudi_awdl_step();
    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    int ch149_slots = 0;
    for (int i = 0; i < 16; i++) if (st.chanseq[i] == 149) ch149_slots++;
    assert(ch149_slots == 16);

    /* Cycle 8B: BMISS hook is count-only (must NOT bounce HWDP vdev!) */
    yudi_awdl_hw_dp_bmiss_hook();
    yudi_awdl_step();
    assert(g_dp_sync_calls == 1);

    /* Diag text includes hwdp=(... bmiss=1) */
    char diag[512] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "hwdp=(on=1") != NULL);
    assert(strstr(diag, "bmiss=1)") != NULL);

    free(peer);
    puts("T_HWDP_VHT80_AND_ADDBA_LIFECYCLE_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_hwdp_lifecycle")
        self.assertIn("T_HWDP_VHT80_AND_ADDBA_LIFECYCLE_PASS", out)

    def test_t_hwdp_fallback_and_coex_quiesce(self) -> None:
        body = r"""
static int g_sync_rc = 0;
static int g_sync_calls = 0;
static int g_teardown_calls = 0;
static int g_dp_tx_calls = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c; (void)m; (void)f; (void)bw; g_sync_calls++; return g_sync_rc;
}
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t t, int r) {
    (void)c; (void)f; (void)l; (void)t; (void)r; g_dp_tx_calls++; yudi_awdl_hw_dp_tx_compl_hook(0); return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c;(void)f;(void)l;(void)na; return 0; }
static void dp_td(void *c) { (void)c; g_teardown_calls++; }
static const struct yudi_awdl_hw_dp_ops g_ops_fb = { dp_sync, NULL, NULL, NULL, dp_tx, dp_mgmt, dp_td };

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_fb, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;

    /* 1. Trigger HWDP -> active, then coex_busy=1 tears down immediately */
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 1 && g_dp_tx_calls == 1);
    g_coex_busy = 1;
    yudi_awdl_step();
    assert(g_teardown_calls == 1 && g_last_rxf_mode <= 0);
    g_coex_busy = 0;

    /* 2. Re-trigger HWDP -> idle hold expiry (> 8000 ms) tears down cleanly */
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 2);
    g_now_ms += 4000;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    g_now_ms += 4001;
    yudi_awdl_step();
    assert(g_teardown_calls == 2);

    /* 3. Re-trigger HWDP -> rxcfg & 0x10 kill-switch tears down and falls back to Track A WMI TX */
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 3);
    nw_wifi_awdl_rxcfg(1, 0x10);
    yudi_awdl_step();
    assert(g_teardown_calls == 3);
    /* Advance past STA home-channel gap so Track A P2P ROC starts, then deliver FOREIGN_CHAN and send via WMI TX */
    g_now_ms += 60;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    int wmi_before = g_tx_calls;
    yudi_awdl_step();
    assert(g_tx_calls > wmi_before);

    /* 4. Re-enable HWDP with failing sync_vdev -> 3 failures permanently fall back cleanly */
    nw_wifi_awdl_rxcfg(1, 0);
    g_sync_rc = -16; /* -EBUSY */
    int sc_before = g_sync_calls;
    for (int i = 0; i < 5; i++) {
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        g_now_ms += 10;
        yudi_awdl_step();
    }
    assert(g_sync_calls == sc_before + 3); /* Capped at 3 failures */

    /* 5. Sleep quiesce tears down cleanly */
    nw_wifi_awdl_sleep_quiesce();
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0);

    free(peer);
    puts("T_HWDP_FALLBACK_AND_COEX_QUIESCE_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_hwdp_fallback")
        self.assertIn("T_HWDP_FALLBACK_AND_COEX_QUIESCE_PASS", out)

    def test_t_hwdp_ring_2048_batch_and_amsdu_dedup(self) -> None:
        body = r"""
static int g_rx_flush_calls = 0;
static void on_rx_flush(void) { g_rx_flush_calls++; }

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    nw_wifi_awdl_set_rx_flush(on_rx_flush);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    /* 1. 2048-slot TX ring accepts > 64 (512) unique frames + scatter-gather tx_iov */
    uint8_t tcp_eth[14 + 40 + 20 + 8];
    memset(tcp_eth, 0, sizeof tcp_eth);
    memcpy(tcp_eth, peer_mac, 6);
    memcpy(tcp_eth + 6, self_mac, 6);
    tcp_eth[12] = 0x86; tcp_eth[13] = 0xdd;
    tcp_eth[14] = 0x60; /* IPv6 */
    tcp_eth[19] = 28;   /* payload len = 28 */
    tcp_eth[20] = 6;    /* Next Header = TCP */
    tcp_eth[54] = 0x22; tcp_eth[55] = 0x42; /* src port */
    tcp_eth[56] = 0x22; tcp_eth[57] = 0x42; /* dst port */
    tcp_eth[66] = 0x50; /* TCP header len = 20 bytes */
    tcp_eth[67] = 0x18; /* PSH+ACK */

    for (uint32_t seq = 1; seq <= 300; seq++) {
        tcp_eth[58] = (uint8_t)(seq >> 24);
        tcp_eth[59] = (uint8_t)(seq >> 16);
        tcp_eth[60] = (uint8_t)(seq >> 8);
        tcp_eth[61] = (uint8_t)(seq & 0xffu);
        assert(nw_wifi_awdl_tx(tcp_eth, sizeof tcp_eth) == 0);
    }

    /* Tail-64 TCP retransmit dedup: re-sending seq=300 must deduplicate */
    assert(nw_wifi_awdl_tx(tcp_eth, sizeof tcp_eth) == 0);

    /* Scatter-gather nw_wifi_awdl_tx_iov (4 fragments) + invalid length rejection */
    tcp_eth[61] = 0xffu; tcp_eth[60] = 0xeeu;
    struct yudi_awdl_iov iov[4] = {
        { tcp_eth, 14 },
        { tcp_eth + 14, 20 },
        { tcp_eth + 34, 20 },
        { tcp_eth + 54, sizeof(tcp_eth) - 54 },
    };
    assert(nw_wifi_awdl_tx_iov(iov, 4, sizeof tcp_eth) == 0);
    assert(nw_wifi_awdl_tx_iov(iov, 4, sizeof tcp_eth - 1) == -EINVAL);

    /* Stale TX pruning (> 2500 ms, Cycle 12) */
    g_now_ms += 2600;
    tcp_eth[59] = 0x55u;
    assert(nw_wifi_awdl_tx(tcp_eth, sizeof tcp_eth) == 0);
    char diag[512] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "stale=301") != NULL);
    assert(strstr(diag, "rdedup=1") != NULL);

    /* 2. REO hardware-split A-MSDU (path_tag=4 shares seq_ctrl with path_tag=3) NOT dedup-dropped,
     *    while true retry (path_tag=3, same seq_ctrl) IS dedup-dropped,
     *    and > 20 sequential seq_ctrl values update in-place without 16-slot wrap false drops! */
    uint8_t qos[26 + 8 + 8 + 40];
    memset(qos, 0, sizeof qos);
    qos[0] = 0x88; qos[1] = 0x00;
    memcpy(qos + 4, self_mac, 6);
    memcpy(qos + 10, peer_mac, 6);
    memcpy(qos + 16, yudi_awdl_bssid, 6);
    qos[26] = 0xaa; qos[27] = 0xaa; qos[28] = 0x03;
    qos[29] = 0x00; qos[30] = 0x17; qos[31] = 0xf2; qos[32] = 0x08; qos[33] = 0x00;
    qos[34] = 0x03; qos[35] = 0x04; qos[40] = 0x86; qos[41] = 0xdd; qos[42] = 0x60;

    /* Single packet + end-of-step flush (AT-3 single-packet stall guard) */
    qos[22] = 0x10; qos[23] = 0x00;
    assert(yudi_awdl_dp_rx_dot11_hook(qos, sizeof qos, -42, 5745u, 3) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == 1 && g_rx_flush_calls == 1);

    /* 2nd subframe of REO-split A-MSDU (path_tag == 4, same seq_ctrl=0x0010) -> MUST be accepted! */
    assert(yudi_awdl_dp_rx_dot11_hook(qos, sizeof qos, -42, 5745u, 4) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == 2 && g_rx_flush_calls == 2);

    /* True retry (path_tag == 3, same seq_ctrl=0x0010) -> MUST be dedup-dropped! */
    assert(yudi_awdl_dp_rx_dot11_hook(qos, sizeof qos, -42, 5745u, 3) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == 2);

    /* 24 sequential frames from same (sa, tid) -> all 24 accepted (in-place update, no wrap!) */
    int before_rx = g_data_rx_calls;
    for (uint16_t s = 2; s <= 25; s++) {
        uint16_t sc = (uint16_t)(s << 4);
        qos[22] = (uint8_t)(sc & 0xffu);
        qos[23] = (uint8_t)(sc >> 8);
        assert(yudi_awdl_dp_rx_dot11_hook(qos, sizeof qos, -42, 5745u, 3) == 1);
    }
    yudi_awdl_step();
    assert(g_data_rx_calls == before_rx + 24);

    /* 3. Software QoS A-MSDU multi-subframe extraction (2 subframes -> 2 Ethernet frames) */
    uint8_t amsdu[26 + 2 * (14 + 8 + 8 + 40 + 4)];
    memset(amsdu, 0, sizeof amsdu);
    amsdu[0] = 0x88; amsdu[1] = 0x00;
    memcpy(amsdu + 4, self_mac, 6);
    memcpy(amsdu + 10, peer_mac, 6);
    memcpy(amsdu + 16, yudi_awdl_bssid, 6);
    uint16_t asc = (uint16_t)(100u << 4);
    amsdu[22] = (uint8_t)(asc & 0xffu); amsdu[23] = (uint8_t)(asc >> 8);
    amsdu[24] = 0x80u; /* A-MSDU Present bit 7 */
    size_t sub_payload = 8u + 8u + 40u; /* LLC(8) + AWDL subhdr(8) + IPv6 hdr(40) = 56 */
    size_t pos = 26u;
    for (int k = 0; k < 2; k++) {
        memcpy(amsdu + pos, self_mac, 6);
        memcpy(amsdu + pos + 6, peer_mac, 6);
        amsdu[pos + 12] = (uint8_t)(sub_payload >> 8);
        amsdu[pos + 13] = (uint8_t)(sub_payload & 0xffu);
        uint8_t *llc = amsdu + pos + 14;
        llc[0] = 0xaa; llc[1] = 0xaa; llc[2] = 0x03;
        llc[3] = 0x00; llc[4] = 0x17; llc[5] = 0xf2; llc[6] = 0x08; llc[7] = 0x00;
        llc[8] = 0x03; llc[9] = 0x04; llc[14] = 0x86; llc[15] = 0xdd;
        llc[16] = 0x60;
        pos += (14u + sub_payload + 3u) & ~((size_t)3u);
    }
    before_rx = g_data_rx_calls;
    assert(yudi_awdl_dp_rx_dot11_hook(amsdu, pos, -40, 5745u, 3) == 1);
    yudi_awdl_step();
    assert(g_data_rx_calls == before_rx + 2);

    puts("T_HWDP_RING_2048_BATCH_AND_AMSDU_DEDUP_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_hwdp_ring_amsdu")
        self.assertIn("T_HWDP_RING_2048_BATCH_AND_AMSDU_DEDUP_PASS", out)

    def test_t_hwdp_rx_scratch_isolation_and_ht20_peer(self) -> None:
        body = r"""
static uint8_t g_self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
static uint8_t g_ht20_peer_mac[6] = { 0x02, 0xbb, 0xcc, 0xdd, 0xee, 0x01 };
static int g_seen_is_vht80 = -1;
static int g_injected_rx_in_ensure = 0;
static int g_tx_verified = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c; (void)m; (void)f; (void)bw; return 0;
}
static int dp_ensure_inject(void *c, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)c; (void)peer_mac; (void)max_nss;
    g_seen_is_vht80 = is_vht80;
    /* D-03 regression: synchronously inject a NATIVE_WIFI QoS-stripped RX frame (fc=0x0088,
     * LLC/SNAP at +24) filled with 0x5a inside ensure_peer() while rt->tx_dot11 holds the
     * outbound QoS frame waiting to be passed to dp_tx_data()! */
    if (!g_injected_rx_in_ensure) {
        g_injected_rx_in_ensure = 1;
        uint8_t nwifi_rx[24 + 8 + 8 + 40];
        memset(nwifi_rx, 0x5a, sizeof nwifi_rx);
        nwifi_rx[0] = 0x88; nwifi_rx[1] = 0x00;
        memcpy(nwifi_rx + 4, g_self_mac, 6);
        memcpy(nwifi_rx + 10, g_ht20_peer_mac, 6);
        memcpy(nwifi_rx + 16, yudi_awdl_bssid, 6);
        nwifi_rx[22] = 0x20; nwifi_rx[23] = 0x00;
        nwifi_rx[24] = 0xaa; nwifi_rx[25] = 0xaa; nwifi_rx[26] = 0x03;
        nwifi_rx[27] = 0x00; nwifi_rx[28] = 0x17; nwifi_rx[29] = 0xf2;
        nwifi_rx[30] = 0x08; nwifi_rx[31] = 0x00;
        nwifi_rx[32] = 0x03; nwifi_rx[33] = 0x04;
        nwifi_rx[38] = 0x86; nwifi_rx[39] = 0xdd;
        nwifi_rx[40] = 0x60; nwifi_rx[44] = 0x00; nwifi_rx[45] = 0x00;
        assert(yudi_awdl_dp_rx_dot11_hook(nwifi_rx, sizeof nwifi_rx, -44, 5745u, 3) == 1);
    }
    return 0;
}
static int dp_tx_verify(void *c, const uint8_t *frame, size_t len, uint8_t tid, int raw_encap) {
    (void)c; (void)tid; (void)raw_encap;
    /* Outbound QoS frame: 26 (QoS hdr) + 8 (LLC/SNAP) + 8 (AWDL subhdr) + 40 (IPv6) = 82 B */
    assert(len == 26u + 8u + 8u + 40u);
    assert(frame[0] == 0x88u);
    assert(frame[42] == 0x60u && frame[46] == 0xdeu && frame[47] == 0xadu &&
           frame[48] == 0xbeu && frame[49] == 0xefu);
    g_tx_verified = 1;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c;(void)f;(void)l;(void)na; return 0; }
static void dp_td(void *c) { (void)c; }
static const struct yudi_awdl_hw_dp_ops g_ops_d3 = { dp_sync, dp_ensure_inject, NULL, NULL, dp_tx_verify, dp_mgmt, dp_td };

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_d3, (void *)0x1);
    g_sta_state = NW_STA_UP;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, g_self_mac) == 0);

    /* HT20-only peer (vht80_enabled = false -> has_ht_caps=true, has_vht_caps=false, chan_width_mhz=20) */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(peer != NULL);
    assert(nw_awdl_proto_init(peer, g_ht20_peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, false, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500];
    size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* Send unicast frame with distinctive marker bytes 0xde 0xad 0xbe 0xef */
    uint8_t eth[14 + 40];
    memset(eth, 0, sizeof eth);
    memcpy(eth, g_ht20_peer_mac, 6);
    memcpy(eth + 6, g_self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd;
    eth[14] = 0x60;
    eth[18] = 0xde; eth[19] = 0xad; eth[20] = 0xbe; eth[21] = 0xef;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();

    assert(g_injected_rx_in_ensure == 1);
    assert(g_tx_verified == 1);     /* D-03: rt->tx_dot11 was NOT clobbered by synchronous RX! */
    assert(g_seen_is_vht80 == 0);   /* D-05(a): HT20-only peer passed is_vht80=0! */

    /* Next step delivers the injected RX frame cleanly */
    yudi_awdl_step();
    assert(g_data_rx_calls == 1);

    free(peer);
    puts("T_HWDP_RX_SCRATCH_ISOLATION_AND_HT20_PEER_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_hwdp_d3_d5")
        self.assertIn("T_HWDP_RX_SCRATCH_ISOLATION_AND_HT20_PEER_PASS", out)

    def test_t_ath11k_hwdp_patch_contracts(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_hwdp", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        core_h = mod.patch_ath11k_core_h((ref_dir / "core.h").read_text(encoding="utf-8"))
        self.assertIn("ATH11K_SKB_AWDL_DP = BIT(6),", core_h)
        self.assertIn("ATH11K_SKB_AWDL_RAW = BIT(7),", core_h)
        self.assertIn("bool awdl_dp;", core_h)

        peer_c = mod.patch_ath11k_peer((ref_dir / "peer.c").read_text(encoding="utf-8"))
        self.assertIn("(!arvif->awdl_dp || ether_addr_equal(param->peer_addr, arvif->bssid))", peer_c)

        dp_c = mod.patch_ath11k_dp((ref_dir / "dp.c").read_text(encoding="utf-8"))
        self.assertIn("if (arvif->awdl_dp)", dp_c)
        self.assertIn("arvif->hal_addr_search_flags = HAL_TX_ADDRX_EN;", dp_c)
        self.assertIn("arvif->search_type = HAL_TX_ADDR_SEARCH_DEFAULT;", dp_c)

        dp_tx = mod.patch_ath11k_dp_tx((ref_dir / "dp_tx.c").read_text(encoding="utf-8"))
        free_txbuf = dp_tx.split("static void ath11k_dp_tx_free_txbuf(")[1].split("ath11k_dp_tx_htt_tx_complete_buf(")[0]
        self.assertIn("yudi_awdl_hw_dp_tx_compl_hook(2);", free_txbuf)
        htt_compl = dp_tx.split("ath11k_dp_tx_htt_tx_complete_buf(")[1].split("ath11k_dp_tx_process_htt_tx_complete(")[0]
        self.assertLess(htt_compl.index("ATH11K_SKB_AWDL_DP"), htt_compl.index("if (!skb_cb->vif)"))
        msdu_compl = dp_tx.split("static void ath11k_dp_tx_complete_msdu(")[1].split("static void ath11k_dp_tx_status_parse(")[0]
        self.assertLess(msdu_compl.index("ATH11K_SKB_AWDL_DP"), msdu_compl.index("if (unlikely(!skb_cb->vif))"))

        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        rx_msdu_fn = dp_rx.split("static enum yudi_awdl_verdict yudi_ath11k_rx_msdu(")[1].split("static void yudi_ath11k_reinject_sta(")[0]
        self.assertIn("const int eff_tag = (in_front ? path_tag : 4) |", rx_msdu_fn)
        self.assertGreaterEqual(rx_msdu_fn.count("eff_tag)"), 2)
        deliver_fn = dp_rx.split("static void ath11k_dp_rx_deliver_msdu(")[-1].split("static int ath11k_dp_rx_process_msdu(")[0]
        self.assertLess(deliver_fn.index("rxcb->is_first_msdu"), deliver_fn.index("*rx_status = *status;"))
        self.assertIn("int y_path_tag = (y_first_msdu ? 3 : 4) |", deliver_fn)

        wmi_c = mod.patch_ath11k_wmi((ref_dir / "wmi.c").read_text(encoding="utf-8"))
        roam_fn = wmi_c.split("static void ath11k_roam_event(")[1].split("static void ath11k_chan_info_event(")[0]
        self.assertLess(roam_fn.index("yudi_awdl_is_hwdp_vdev(roam_ev.vdev_id)"), roam_fn.index("ath11k_mac_handle_beacon_miss("))
        mgmt_comp = wmi_c.split("static int wmi_process_mgmt_tx_comp(")[1].split("static int ath11k_pull_mgmt_tx_compl_param_tlv(")[0]
        self.assertLess(mgmt_comp.index("bool y_awdl_dp = !!(skb_cb->flags & ATH11K_SKB_AWDL_DP);"),
                        mgmt_comp.index("memset(&info->status, 0, sizeof(info->status));"))
        self.assertIn("if (y_awdl_dp)", mgmt_comp)
        self.assertLess(mgmt_comp.index("dev_kfree_skb_any(msdu);"), mgmt_comp.index("atomic_dec_if_positive(&ar->num_pending_mgmt_tx)"))

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))
        # D-02: ath11k_mac_tx_mgmt_free captures ATH11K_SKB_AWDL_DP BEFORE memset(&info->status, 0, ...)
        tx_mgmt_free = mac_c.split("static void ath11k_mac_tx_mgmt_free(")[1].split("int ath11k_mac_tx_mgmt_pending_free(")[0]
        self.assertLess(tx_mgmt_free.index("bool y_awdl_dp = !!(ATH11K_SKB_CB(msdu)->flags & ATH11K_SKB_AWDL_DP);"),
                        tx_mgmt_free.index("memset(&info->status, 0, sizeof(info->status));"))
        self.assertIn("if (!y_awdl_dp)", tx_mgmt_free)
        # AT-1 & D-01: WCN6855 vdev_start_delay=true LIFO ordering + wmi_mgmt_tx_queue drain before kfree(vif)
        create_fn = mac_c.split("static int yudi_ath11k_awdl_dp_create_vdev_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        self.assertIn("yudi_ath11k_awdl_dp_create_peer_locked(ar, arvif, anchor_mac", create_fn)
        td_fn = mac_c.split("static void yudi_ath11k_awdl_dp_teardown_locked(")[1].split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[0]
        self.assertLess(td_fn.index("yudi_ath11k_awdl_dp_delete_unicast_peers_locked("), td_fn.index("ath11k_wmi_vdev_down(ar, vdev_id)"))
        self.assertLess(td_fn.index("ath11k_wmi_vdev_stop(ar, vdev_id)"), td_fn.index("yudi_ath11k_awdl_dp_delete_anchor_peer_locked("))
        self.assertLess(td_fn.index("yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, vif);"), td_fn.index("kfree(vif);"))
        self.assertNotIn("flush_work(", td_fn)
        # AT-1: lock-free RCU fast-path (NEVER mutex_lock(&ar->conf_mutex) in tx_data / tx_mgmt)
        tx_data_fn = mac_c.split("static int yudi_ath11k_awdl_dp_tx_data(")[1].split("static int yudi_ath11k_awdl_dp_tx_mgmt(")[0]
        tx_mgmt_fn = mac_c.split("static int yudi_ath11k_awdl_dp_tx_mgmt(")[1].split("static void yudi_ath11k_awdl_dp_teardown(")[0]
        self.assertIn("rcu_read_lock();", tx_data_fn)
        self.assertNotIn("mutex_lock(", tx_data_fn)
        self.assertIn("rcu_read_lock();", tx_mgmt_fn)
        self.assertNotIn("mutex_lock(", tx_mgmt_fn)

        # Full arm64e object compile + link + symbol & .bss/.data < 2048 B check if Linux headers are present
        linux_root = ref_dir.parents[4]
        shared_dir = ROOT.parent / "upstream/UniXNU-sheng/drivers/Ath12kWifi"
        if (linux_root / "include/linux/mhi.h").is_file() and (shared_dir / "include/nw_abi.h").is_file():
            has_objcopy = False
            try:
                mod.find_llvm_tool("llvm-objcopy")
                has_objcopy = True
            except RuntimeError:
                has_objcopy = False
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "ath11k-out"
                proc = subprocess.run(
                    [
                        "python3", str(bld_path),
                        "--linux", str(linux_root),
                        "--shared", str(shared_dir),
                        "--output-dir", str(out_dir),
                    ],
                    capture_output=True,
                    text=True,
                )
                if has_objcopy:
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                else:
                    # Without Homebrew llvm-objcopy, build-yudi-ath11k.py still compiles all 43
                    # arm64e objects and links ath11k-combined.o before calling find_llvm_tool().
                    self.assertTrue((out_dir / "ath11k-combined.o").is_file(), proc.stderr)
                for obj_name in ("YudiAwdlRadio.o", "ath11k_mac.o"):
                    sz_out = subprocess.check_output(["size", "-m", str(out_dir / obj_name)], text=True)
                    sec_bytes = sum(
                        int(m.group(1))
                        for m in re.finditer(r"Section (?:\((?:__DATA|__DATA_DIRTY),\s*)?__(?:data|bss|common)\)?:\s*(\d+)", sz_out)
                    )
                    self.assertLess(sec_bytes, 2048, f"{obj_name} .data+.bss={sec_bytes} >= 2048")
                if has_objcopy:
                    nm_out = subprocess.check_output([mod.find_llvm_tool("llvm-nm"), "-g", "-j", str(out_dir / "libYudiAth11k.a")], text=True)
                    self.assertIn("_nw_wifi_awdl_tx_iov", nm_out)
                    self.assertIn("_nw_wifi_awdl_set_rx_flush", nm_out)
                    self.assertIn("_pong11_yudi_awdl_register_hw_dp", nm_out)
                else:
                    undef = set(subprocess.check_output(["xcrun", "nm", "-u", "-j", str(out_dir / "ath11k-combined.o")], text=True).splitlines())
                    allowed = {
                        "_PongWifiRandom", "_bzero", "_memcmp", "_memcpy", "_memmove", "_memset",
                        "_snprintf", "_strchr", "_strcmp", "_strlen", "_strncmp", "_strncpy", "_strtoul", "_vsnprintf",
                    }
                    self.assertEqual(undef - allowed, set(), f"Unexpected undefined symbols: {sorted(undef - allowed)}")
                    defined = set(subprocess.check_output(["xcrun", "nm", "-g", "-j", "--defined-only", str(out_dir / "ath11k-combined.o")], text=True).splitlines())
                    for sym in (
                        "_nw_wifi_awdl_tx_iov",
                        "_nw_wifi_awdl_set_rx_flush",
                        "_yudi_awdl_register_hw_dp",
                        "_yudi_awdl_is_hwdp_vdev",
                        "_yudi_awdl_hw_dp_tx_compl_hook",
                        "_yudi_awdl_hw_dp_bmiss_hook",
                        "_yudi_awdl_hwdp_busy",
                    ):
                        self.assertIn(sym, defined)

    def test_t_upper_fastpath_source_contracts(self) -> None:
        abi = (ROOT / "package/YudiAwdlAbi.h").read_text(encoding="utf-8")
        ev_block = abi.split("struct nw_wifi_awdl_events {")[1].split("};")[0]
        self.assertEqual(len(re.findall(r"\(\*[a-z_]+\)\(", ev_block)), 4)
        for sym in ("struct yudi_awdl_iov", "nw_wifi_awdl_tx_iov(", "nw_wifi_awdl_set_rx_flush(", "struct yudi_awdl_hw_dp_ops"):
            self.assertIn(sym, abi)

        pong = (ROOT / "drivers/YudiAth11k/PongAth11k.c").read_text(encoding="utf-8")
        self.assertIn("static uint64_t last_raise_ms;", pong)
        self.assertIn("now_ms != last_raise_ms || yudi_awdl_hwdp_busy()", pong)

        eth_cpp = (ROOT / "package/ShengEthernet.cpp").read_text(encoding="utf-8")
        self.assertIn('extern "C" unsigned sheng_receive_awdl_batch(mbuf_t packets)', eth_cpp)
        self.assertIn("if (isOutput || isAwdl || checksumFamily != kChecksumFamilyTCPIP) return kIOReturnUnsupported;", eth_cpp)

        awdl_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")
        self.assertIn("nw_wifi_awdl_tx_iov(iov, iovCnt, len)", awdl_cpp)
        self.assertIn("mbuf_allocpacket_list(", awdl_cpp)
        self.assertIn("sheng_receive_awdl_batch(", awdl_cpp)
        self.assertIn("nw_wifi_awdl_set_rx_flush(onAwdlRxFlush)", awdl_cpp)
        self.assertGreaterEqual(awdl_cpp.count("onAwdlRxFlush();"), 2)

    def test_t_hwdp_lifo_teardown_order(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_lifo", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))
        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))

        # 1. Strict LIFO teardown order in yudi_ath11k_awdl_dp_teardown_locked
        td_fn = mac_c.split("static void yudi_ath11k_awdl_dp_teardown_locked(")[1].split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[0]
        idx_scrub = td_fn.index("yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, vif);")
        idx_ucast = td_fn.index("yudi_ath11k_awdl_dp_delete_unicast_peers_locked(ar, dp);")
        idx_down = td_fn.index("ath11k_wmi_vdev_down(ar, vdev_id);")
        idx_stop = td_fn.index("ath11k_wmi_vdev_stop(ar, vdev_id)")
        idx_anchor = td_fn.index("yudi_ath11k_awdl_dp_delete_anchor_peer_locked(ar, dp);")
        idx_del = td_fn.index("ath11k_wmi_vdev_delete(ar, vdev_id)")
        idx_kfree = td_fn.index("kfree(vif);")
        self.assertLess(idx_scrub, idx_ucast)
        self.assertLess(idx_ucast, idx_down)
        self.assertLess(idx_down, idx_stop)
        self.assertLess(idx_stop, idx_anchor)
        self.assertLess(idx_anchor, idx_del)
        self.assertLess(idx_del, idx_kfree)

        # 2. Single unicast peer teardown sequence: deauth -> stop RX BA -> dp_peer_cleanup -> flush TIDs -> peer_delete
        del_one = mac_c.split("static int yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(")[1].split("static void yudi_ath11k_awdl_dp_delete_unicast_peers_locked(")[0]
        self.assertLess(del_one.index("WMI_PEER_AUTHORIZE, 0"), del_one.index("yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked("))
        self.assertLess(del_one.index("yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked("), del_one.index("ath11k_dp_peer_cleanup("))
        self.assertLess(del_one.index("ath11k_dp_peer_cleanup("), del_one.index("ath11k_wmi_send_peer_flush_tids_cmd("))
        self.assertIn("0xffffffffu", del_one)
        self.assertLess(del_one.index("ath11k_wmi_send_peer_flush_tids_cmd("), del_one.index("ath11k_peer_delete("))

        # 3. AT-1: yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked releases base_lock strictly BEFORE WMI setup call
        stop_ba = dp_rx.split("void yudi_ath11k_awdl_dp_stop_peer_rx_ba_locked(")[1].split("int ath11k_dp_peer_rx_pn_replay_config(")[0]
        self.assertLess(stop_ba.index("ath11k_peer_rx_tid_reo_update("), stop_ba.index("spin_unlock_bh(&ab->base_lock);"))
        self.assertLess(stop_ba.index("spin_unlock_bh(&ab->base_lock);"), stop_ba.index("ath11k_wmi_peer_rx_reorder_queue_setup("))

        # 4. Every ath11k_wmi_vdev_down in sync_vdev is preceded by scrub_mgmt_queue + delete_unicast_peers
        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        parts = sync_fn.split("ath11k_wmi_vdev_down(ar, dp->vdev_id);")
        self.assertEqual(len(parts), 2, "Expected exactly 1 ath11k_wmi_vdev_down call in sync_vdev (bmiss_recover removed in Cycle 8B)")
        for seg in parts[:-1]:
            self.assertIn("yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, dp->vif);", seg)
            self.assertIn("yudi_ath11k_awdl_dp_delete_unicast_peers_locked(ar, dp);", seg)
            self.assertLess(seg.rindex("yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(ar, dp->vif);"),
                            seg.rindex("yudi_ath11k_awdl_dp_delete_unicast_peers_locked(ar, dp);"))

        # D-1: tx_data gates ATH11K_SKB_AWDL_RAW on synced READ_ONCE(dp->tx_encap_raw)
        tx_data_fn = mac_c.split("static int yudi_ath11k_awdl_dp_tx_data(")[1].split("static int yudi_ath11k_awdl_dp_tx_mgmt(")[0]
        self.assertIn("raw_encap && READ_ONCE(dp->tx_encap_raw)", tx_data_fn)

        # 5. reset_peer delegates to delete_one_unicast_peer_locked
        reset_fn = mac_c.split("static int yudi_ath11k_awdl_dp_reset_peer(")[1].split("static int yudi_ath11k_awdl_dp_setup_rx_ba(")[0]
        self.assertIn("yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(ar, dp, i);", reset_fn)

    def test_t_mcs_1024qam_4096qam_clamp_bounds(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_mcs", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        dp_tx = mod.patch_ath11k_dp_tx((ref_dir / "dp_tx.c").read_text(encoding="utf-8"))

        # Anchor A: ath11k_update_per_peer_tx_stats
        tx_stats = dp_rx.split("ath11k_update_per_peer_tx_stats(struct ath11k *ar,")[1].split("static void ath11k_htt_update_ppdu_stats(")[0]
        self.assertIn("if (mcs > 13)", tx_stats)
        self.assertIn("mcs = ATH11K_HE_MCS_MAX;", tx_stats)
        self.assertIn("if (mcs > 11)", tx_stats)
        self.assertIn("mcs = ATH11K_VHT_MCS_MAX;", tx_stats)

        # Anchor B: ath11k_dp_rx_h_rate (NSS guard, clamp without early break, RX_ENC_HE always set)
        rx_rate = dp_rx.split("static void ath11k_dp_rx_h_rate(")[1].split("static void ath11k_dp_rx_h_ppdu(")[0]
        blk_11n = rx_rate.split("case RX_MSDU_START_PKT_TYPE_11N:")[1].split("case RX_MSDU_START_PKT_TYPE_11AC:")[0]
        blk_11ac = rx_rate.split("case RX_MSDU_START_PKT_TYPE_11AC:")[1].split("case RX_MSDU_START_PKT_TYPE_11AX:")[0]
        blk_11ax = rx_rate.split("case RX_MSDU_START_PKT_TYPE_11AX:")[1]
        self.assertIn("if (!nss || nss > 4)", blk_11n)
        self.assertIn("rate_mcs = ATH11K_HT_MCS_MAX;", blk_11n)
        self.assertEqual(blk_11n.count("break;"), 1)
        self.assertIn("if (!nss || nss > 8)", blk_11ac)
        self.assertIn("if (rate_mcs > 11)", blk_11ac)
        self.assertIn("rate_mcs = ATH11K_VHT_MCS_MAX;", blk_11ac)
        self.assertEqual(blk_11ac.count("break;"), 1)
        self.assertIn("if (!nss || nss > 8)", blk_11ax)
        self.assertIn("if (rate_mcs > 13)", blk_11ax)
        self.assertIn("rate_mcs = ATH11K_HE_MCS_MAX;", blk_11ax)
        self.assertIn("rx_status->encoding = RX_ENC_HE;", blk_11ax)
        self.assertEqual(blk_11ax.count("break;"), 1)

        # Anchor C: ath11k_dp_tx_update_txcompl
        tx_compl = dp_tx.split("ath11k_dp_tx_update_txcompl(struct ath11k *ar,")[1].split("static void ath11k_dp_tx_complete_msdu(")[0]
        self.assertIn("if (mcs > 11)", tx_compl)
        self.assertIn("arsta->txrate.mcs = min_t(u8, mcs, ATH11K_VHT_MCS_MAX);", tx_compl)
        self.assertIn("if (mcs > 13)", tx_compl)
        self.assertIn("arsta->txrate.mcs = min_t(u8, mcs, ATH11K_HE_MCS_MAX);", tx_compl)

    def test_t_hwdp_runtime_raw_toggle_and_roc_flags(self) -> None:
        body = r"""
static int g_sync_calls = 0;
static int g_sync_fail_once = 0;
static uint8_t g_last_bw = 0xff;
static int g_last_raw_encap = -1;
static int g_addba_req_tx = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c; (void)m; (void)f;
    g_sync_calls++;
    g_last_bw = bw;
    if (g_sync_fail_once) {
        g_sync_fail_once = 0;
        return -5; /* -EIO */
    }
    return 0;
}
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c;(void)m;(void)vht;(void)nss; return 0; }
static int dp_setup_ba(void *c, const uint8_t m[6], uint8_t tid, uint16_t win, uint16_t ssn) {
    (void)c;(void)m;(void)tid;(void)win;(void)ssn; return 0;
}
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw_encap) {
    (void)c;(void)f;(void)l;(void)tid;
    g_last_raw_encap = raw_encap;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) {
    (void)c;(void)na;
    if (l >= 33u && (f[0] & 0xfcu) == 0xd0u && f[24] == 3u && f[25] == 0u) g_addba_req_tx++;
    return 0;
}
static void dp_td(void *c) { (void)c; }
static const struct yudi_awdl_hw_dp_ops g_ops_raw = { dp_sync, dp_ensure, NULL, dp_setup_ba, dp_tx, dp_mgmt, dp_td };

int main(void) {
    /* 1. AT-3: rxcfg 0x10 / 0x20 / 0x30 must NOT collide with yudi_awdl_roc_flags() (bits 8..9)! */
    nw_wifi_awdl_rxcfg(1, 0x00);
    assert(yudi_awdl_roc_flags() == 0 && yudi_awdl_hwdp_raw_encap() == 0);
    nw_wifi_awdl_rxcfg(1, 0x10);
    assert(yudi_awdl_roc_flags() == 0 && yudi_awdl_hwdp_raw_encap() == 0);
    nw_wifi_awdl_rxcfg(1, 0x20);
    assert(yudi_awdl_roc_flags() == 0 && yudi_awdl_hwdp_raw_encap() == 1);
    nw_wifi_awdl_rxcfg(1, 0x30);
    assert(yudi_awdl_roc_flags() == 0 && yudi_awdl_hwdp_raw_encap() == 1);
    nw_wifi_awdl_rxcfg(1, 0x100);
    assert(yudi_awdl_roc_flags() == 1 && yudi_awdl_hwdp_raw_encap() == 0);
    nw_wifi_awdl_rxcfg(1, 0x200);
    assert(yudi_awdl_roc_flags() == 2);
    nw_wifi_awdl_rxcfg(1, 0x300);
    assert(yudi_awdl_roc_flags() == 3);
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */

    /* 2. Bring up HWDP + full TX/RX BA lock (16/16 ch 149 slots) */
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_raw, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 1 && g_last_raw_encap == 0);

    /* Establish both RX & TX BA */
    uint16_t bap = (uint16_t)(1u | 2u | (0u << 2) | (64u << 6));
    uint8_t ba[33] = {0};
    ba[0] = 0xd0; memcpy(ba + 4, self_mac, 6); memcpy(ba + 10, peer_mac, 6); memcpy(ba + 16, yudi_awdl_bssid, 6);
    ba[24] = 3u; ba[25] = 0u; ba[26] = 1u; ba[27] = (uint8_t)(bap & 0xffu); ba[28] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_wmi_mgmt_rx_hook(ba, sizeof ba, 5745u, -45) == 1);
    ba[25] = 1u; ba[27] = 0u; ba[28] = 0u; ba[29] = (uint8_t)(bap & 0xffu); ba[30] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_dp_rx_dot11_hook(ba, sizeof ba, -45, 5745u, 3) == 1);
    yudi_awdl_step();

    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    int ch149 = 0;
    for (int i = 0; i < 16; i++) if (st.chanseq[i] == 149) ch149++;
    assert(ch149 == 16);
    int addba_before = g_addba_req_tx;

    /* 3. D-1: If sync_vdev fails on rxcfg = 0x200020, tx_data MUST stay on synced raw_encap=0! */
    g_sync_fail_once = 1;
    nw_wifi_awdl_rxcfg(1, 0x200020);
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 2 && g_last_raw_encap == 0);

    /* Next step retries sync_vdev() -> succeeds, passes raw_encap=1, PRESERVES BA lock! */
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 3 && g_last_bw == 80u && g_last_raw_encap == 1);
    assert(g_addba_req_tx == addba_before); /* BA preserved, no spurious ADDBA_REQ */
    nw_wifi_awdl_status_get(&st);
    ch149 = 0;
    for (int i = 0; i < 16; i++) if (st.chanseq[i] == 149) ch149++;
    assert(ch149 == 16);

    /* Toggle back to rxcfg = 0x200000 -> triggers in-place sync_vdev(), passes raw_encap=0, still preserves BA */
    nw_wifi_awdl_rxcfg(1, 0x200000);
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 4 && g_last_raw_encap == 0);

    /* 4. D-2: A single failed restart sync_vdev() (via live MAC rotation) resets hwdp_active/BA state and retries cleanly next step! */
    uint8_t self_mac2[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x66 };
    g_sync_fail_once = 1;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac2) == 0);
    g_now_ms += 110;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    memcpy(eth + 6, self_mac2, 6);
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 5 && g_last_bw == 80u);
    assert(yudi_awdl_hwdp_busy() == 0); /* Reset to inactive after failed restart */
    /* Next step cleanly retries sync_vdev(80) and re-negotiates ADDBA */
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 6 && g_last_bw == 80u);
    assert(g_addba_req_tx == addba_before + 1);

    free(peer);
    puts("T_HWDP_RUNTIME_RAW_TOGGLE_AND_ROC_FLAGS_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_hwdp_raw_roc")
        self.assertIn("T_HWDP_RUNTIME_RAW_TOGGLE_AND_ROC_FLAGS_PASS", out)

    def test_t_cycle3_ath11k_patch_contracts(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_c3", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))
        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        dp_tx = mod.patch_ath11k_dp_tx((ref_dir / "dp_tx.c").read_text(encoding="utf-8"))
        wmi_c = mod.patch_ath11k_wmi((ref_dir / "wmi.c").read_text(encoding="utf-8"))

        # 1. HWDP-safe RX filter modes 4 (HWDP_ACTION_REO) & 3 (HWDP_ACTION_MCAST_REO): no MD/MO UCAST, no MON_STATUS_RING
        rxf_fn = dp_rx.split("int yudi_ath11k_set_awdl_rx_filter(")[1].split("yudi_rxf_changed = true;")[0]
        self.assertIn("if (eff_mode > 0 && eff_mode < 3 && (rxcfg & 1))", rxf_fn)
        self.assertIn("if (eff_mode == 4) {", rxf_fn)
        self.assertIn("else if (eff_mode == 3) {", rxf_fn)
        mode3_blk = rxf_fn.split("else if (eff_mode == 3) {")[1].split("} else if (eff_mode >= 1) {")[0]
        self.assertIn("hwdp_act", mode3_blk)
        self.assertIn("HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3_MCAST", mode3_blk)
        self.assertIn("HTT_RX_MO_DATA_PKT_FILTER_TLV_FLASG3_MCAST", mode3_blk)
        self.assertNotIn("HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3_UCAST", mode3_blk)
        self.assertNotIn("HTT_RX_MO_DATA_PKT_FILTER_TLV_FLASG3_UCAST", mode3_blk)
        self.assertNotIn("HTT_RX_MON_FILTER_TLV_FLAGS_MON_STATUS_RING", mode3_blk)

        # 2. ath11k_dp_tx_complete_msdu calls yudi_awdl_hw_dp_tx_compl_ext_hook with rate stats & ppdu_id
        compl_fn = dp_tx.split("static void ath11k_dp_tx_complete_msdu(")[1].split("static void ath11k_dp_tx_status_parse(")[0]
        self.assertIn("HAL_TX_RATE_STATS_INFO0_VALID", compl_fn)
        self.assertIn("HAL_TX_RATE_STATS_INFO0_PKT_TYPE", compl_fn)
        self.assertIn("HAL_TX_RATE_STATS_INFO0_MCS", compl_fn)
        self.assertIn("HAL_TX_RATE_STATS_INFO0_BW", compl_fn)
        self.assertIn("HAL_TX_RATE_STATS_INFO0_SGI", compl_fn)
        self.assertIn("yudi_awdl_hw_dp_tx_compl_ext_hook(", compl_fn)
        # Keep simple hook in free_txbuf & htt_tx_complete_buf
        self.assertIn("yudi_awdl_hw_dp_tx_compl_hook(2);", dp_tx)
        self.assertIn("yudi_awdl_hw_dp_tx_compl_hook(ts->acked ? 0 : 2);", dp_tx)

        # 3. ath11k_mac_get_arvif scans ar->arvifs for awdl_dp and NEVER calls nw_wifi_vif_add(dp->vif)
        get_arvif = mac_c.split("struct ath11k_vif *ath11k_mac_get_arvif(")[1].split("struct ath11k_vif *ath11k_mac_get_arvif_by_vdev_id(")[0]
        self.assertIn("y_arvif->vdev_id == vdev_id && y_arvif->awdl_dp", get_arvif)
        self.assertLess(get_arvif.index("y_arvif->awdl_dp"), get_arvif.index("No VIF found for vdev"))
        self.assertNotIn("nw_wifi_vif_add(dp->vif)", mac_c)
        self.assertNotIn("nw_wifi_vif_add(vif)", mac_c)

        # 4. PEER_ASSOC MIMO-PS / STBC / TX-MCS / WMI_PEER_MIMO_PS_STATE / optional WMI ADDBA & no %pM leak
        assoc_fn = mac_c.split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[1].split("static int yudi_ath11k_awdl_dp_create_vdev_locked(")[0]
        self.assertIn("arg->spatial_mux_flag = (nss >= 2);", assoc_fn)
        self.assertIn("arg->static_mimops_flag = (nss < 2);", assoc_fn)
        self.assertIn("arg->stbc_flag = true;", assoc_fn)
        self.assertIn("WMI_HOST_RC_TX_STBC_FLAG", assoc_fn)
        self.assertIn("WMI_HOST_RC_RX_STBC_FLAG_S", assoc_fn)
        self.assertIn("IEEE80211_DISABLE_VHT_MCS_SUPPORT_0_11", assoc_fn)
        self.assertIn("WMI_PEER_MIMO_PS_STATE", assoc_fn)
        self.assertIn("WMI_PEER_SMPS_PS_NONE", assoc_fn)
        self.assertIn("WMI_PEER_SMPS_STATIC", assoc_fn)
        self.assertIn("yudi_awdl_hwdp_wmi_addba()", assoc_fn)
        self.assertIn("ath11k_wmi_addba_send(ar, arvif->vdev_id, peer_mac, 0, 64);", assoc_fn)
        ensure_fn = mac_c.split("static int yudi_ath11k_awdl_dp_ensure_peer(")[1].split("static int yudi_ath11k_awdl_dp_reset_peer(")[0]
        self.assertNotIn("%pM", ensure_fn)
        self.assertIn("%02x:%02x:%02x:%02x:%02x:%02x", ensure_fn)

        # 5. ath11k_peer_sta_kickout_event calls yudi_awdl_hw_dp_peer_kickout_hook before spurious warning
        kick_fn = wmi_c.split("static void ath11k_peer_sta_kickout_event(")[1].split("static void ath11k_roam_event(")[0]
        self.assertIn("if (yudi_awdl_hw_dp_peer_kickout_hook(arg.mac_addr))", kick_fn)
        self.assertLess(kick_fn.index("yudi_awdl_hw_dp_peer_kickout_hook"), kick_fn.index("Spurious quick kickout"))

        # 6. AT-3: Diag buffers widened to 640 bytes (>= 597 B worst-case 8-digit diag_text) in stage_yudi_device.py and YudiUsbCdc.cpp
        stage_py = (ROOT / "scripts/stage_yudi_device.py").read_text(encoding="utf-8")
        cdc_cpp = (ROOT / "package/YudiUsbCdc.cpp").read_text(encoding="utf-8")
        self.assertIn("char buf[640];", stage_py)
        self.assertIn("char abuf[640];", cdc_cpp)

    def test_t_tcp_dedup_dupack_and_sack_preservation(self) -> None:
        body = r"""
static uint8_t g_tx_frames[16][256];
static size_t g_tx_lens[16];
static int g_tx_cnt = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) { (void)c;(void)m;(void)f;(void)bw; return 0; }
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c;(void)m;(void)vht;(void)nss; return 0; }
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c;(void)tid;(void)raw;
    if (g_tx_cnt < 16 && l <= sizeof(g_tx_frames[0])) {
        memcpy(g_tx_frames[g_tx_cnt], f, l);
        g_tx_lens[g_tx_cnt] = l;
    }
    g_tx_cnt++;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c;(void)f;(void)l;(void)na; return 0; }
static void dp_td(void *c) { (void)c; }
static const struct yudi_awdl_hw_dp_ops g_ops_tcp = { dp_sync, dp_ensure, NULL, NULL, dp_tx, dp_mgmt, dp_td };

static void put_be32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);  p[3] = (uint8_t)(v & 0xffu);
}

static size_t build_ipv6_tcp(uint8_t *buf, const uint8_t da[6], const uint8_t sa[6],
                             uint32_t seq, uint32_t ack, uint8_t flags,
                             const uint8_t *opts, size_t opts_len,
                             const uint8_t *payload, size_t payload_len) {
    size_t tcp_hlen = 20u + opts_len;
    size_t ip6_plen = tcp_hlen + payload_len;
    size_t total = 14u + 40u + ip6_plen;
    memset(buf, 0, total);
    memcpy(buf, da, 6);
    memcpy(buf + 6, sa, 6);
    buf[12] = 0x86; buf[13] = 0xdd;
    buf[14] = 0x60;
    buf[18] = (uint8_t)(ip6_plen >> 8);
    buf[19] = (uint8_t)(ip6_plen & 0xffu);
    buf[20] = 6u; /* TCP */
    buf[21] = 64u;
    /* IPv6 Src + Dst */
    buf[22] = 0xfe; buf[23] = 0x80; buf[37] = 0x01;
    buf[38] = 0xfe; buf[39] = 0x80; buf[53] = 0x02;
    /* Ports 50000 -> 8770 */
    buf[54] = 0xc3; buf[55] = 0x50; buf[56] = 0x22; buf[57] = 0x42;
    put_be32(buf + 58, seq);
    put_be32(buf + 62, ack);
    buf[66] = (uint8_t)((tcp_hlen / 4u) << 4);
    buf[67] = flags;
    buf[68] = 0x10; buf[69] = 0x00;
    if (opts_len > 0 && opts) memcpy(buf + 74, opts, opts_len);
    if (payload_len > 0 && payload) memcpy(buf + 54 + tcp_hlen, payload, payload_len);
    return total;
}

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_tcp, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    /* Discover peer */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t f1[256], f2[256];
    uint8_t data[16] = { 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16 };

    /* 1. Identical TCP data retransmit IS deduped (2 queued -> 1 sent) */
    size_t l1 = build_ipv6_tcp(f1, peer_mac, self_mac, 1000u, 500u, 0x18u, NULL, 0, data, sizeof data);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    g_tx_cnt = 0;
    yudi_awdl_step();
    assert(g_tx_cnt == 1);

    /* 2. Pure ACK with strictly advancing ack_seq (incl. 32-bit wraparound) IS coalesced */
    uint8_t ts_opt[12] = { 1, 1, 8, 10, 0, 0, 0, 1, 0, 0, 0, 2 };
    l1 = build_ipv6_tcp(f1, peer_mac, self_mac, 2000u, 0xfffffff0u, 0x10u, ts_opt, sizeof ts_opt, NULL, 0);
    size_t l2 = build_ipv6_tcp(f2, peer_mac, self_mac, 2000u, 0x00000010u, 0x10u, ts_opt, sizeof ts_opt, NULL, 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    assert(nw_wifi_awdl_tx(f2, l2) == 0);
    g_tx_cnt = 0;
    yudi_awdl_step();
    assert(g_tx_cnt == 1);

    /* 3. Dup-ACKs (new_ack == old_ack) are NEVER collapsed (3 queued -> 3 sent) */
    l1 = build_ipv6_tcp(f1, peer_mac, self_mac, 2000u, 0x00000010u, 0x10u, ts_opt, sizeof ts_opt, NULL, 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    g_tx_cnt = 0;
    yudi_awdl_step();
    assert(g_tx_cnt == 3);

    /* 4. AT-1: Timestamp-less 32-byte TCP SACK (tcp_hlen=32, kind=5, len=10) is NEVER collapsed! */
    uint8_t sack_opt[12] = { 1, 1, 5, 10, 0, 0, 1, 0, 0, 0, 2, 0 };
    l1 = build_ipv6_tcp(f1, peer_mac, self_mac, 3000u, 100u, 0x10u, sack_opt, sizeof sack_opt, NULL, 0);
    l2 = build_ipv6_tcp(f2, peer_mac, self_mac, 3000u, 200u, 0x10u, sack_opt, sizeof sack_opt, NULL, 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    assert(nw_wifi_awdl_tx(f2, l2) == 0);
    g_tx_cnt = 0;
    yudi_awdl_step();
    assert(g_tx_cnt == 2);

    /* 5. Malformed TCP option TLVs (len=0, len=1, truncated) do NOT OOB under ASan/UBSan and are preserved */
    uint8_t bad_opt0[4] = { 8, 0, 1, 1 };   /* len=0 -> infinite loop hazard if unchecked */
    uint8_t bad_opt1[4] = { 8, 1, 1, 1 };   /* len=1 -> invalid */
    uint8_t bad_opt2[4] = { 8, 10, 1, 1 };  /* truncated len=10 > remaining 4 */
    l1 = build_ipv6_tcp(f1, peer_mac, self_mac, 4000u, 300u, 0x10u, bad_opt0, sizeof bad_opt0, NULL, 0);
    l2 = build_ipv6_tcp(f2, peer_mac, self_mac, 4000u, 400u, 0x10u, bad_opt1, sizeof bad_opt1, NULL, 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    assert(nw_wifi_awdl_tx(f2, l2) == 0);
    l1 = build_ipv6_tcp(f1, peer_mac, self_mac, 4000u, 500u, 0x10u, bad_opt2, sizeof bad_opt2, NULL, 0);
    assert(nw_wifi_awdl_tx(f1, l1) == 0);
    g_tx_cnt = 0;
    yudi_awdl_step();
    assert(g_tx_cnt == 3);

    free(peer);
    puts("T_TCP_DEDUP_DUPACK_AND_SACK_PRESERVATION_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_tcp_dedup")
        self.assertIn("T_TCP_DEDUP_DUPACK_AND_SACK_PRESERVATION_PASS", out)

    def test_t_hwdp_rxf_ensure_cache_kickout_and_txr_telemetry(self) -> None:
        body = r"""
static int g_sync_calls = 0;
static int g_ensure_calls = 0;
static int g_ensure_last_vht = -1;
static uint8_t g_ensure_last_nss = 0;
static int g_reset_calls = 0;
static int g_setup_ba_calls = 0;
static int g_addba_req_tx = 0;
static uint16_t g_last_addba_req_bap = 0xffffu;
static int g_addba_resp_tx = 0;
static uint16_t g_last_addba_resp_bap = 0xffffu;
static int g_tx_data_calls = 0;
static int g_peer_kicked = 0;
static int g_mid_burst_kick_at = 0;
static uint8_t g_mid_burst_peer[6] = {0};
static int g_reset_before_ensure_ok = 0;
static int g_last_op = 0; /* 1=reset, 2=ensure */

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c;(void)m;(void)f;(void)bw;
    g_sync_calls++;
    return 0;
}
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) {
    (void)c;(void)m;
    if (g_last_op == 1) g_reset_before_ensure_ok++;
    assert(!g_peer_kicked); /* P1-1: ensure_peer must NEVER run before reset_peer clears kickout! */
    g_last_op = 2;
    g_ensure_calls++;
    g_ensure_last_vht = vht;
    g_ensure_last_nss = nss;
    return 0;
}
static int dp_reset(void *c, const uint8_t m[6]) {
    (void)c;(void)m;
    g_reset_calls++;
    g_peer_kicked = 0;
    g_last_op = 1;
    return 0;
}
static int dp_setup_ba(void *c, const uint8_t m[6], uint8_t tid, uint16_t win, uint16_t ssn) {
    (void)c;(void)m;(void)tid;(void)win;(void)ssn;
    g_setup_ba_calls++;
    return 0;
}
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c;(void)f;(void)l;(void)tid;(void)raw;
    assert(!g_peer_kicked); /* P1-1: must NEVER transmit to a kicked-out peer! */
    g_tx_data_calls++;
    if (g_mid_burst_kick_at > 0 && g_tx_data_calls == g_mid_burst_kick_at) {
        g_mid_burst_kick_at = 0;
        g_peer_kicked = 1;
        assert(yudi_awdl_hw_dp_peer_kickout_hook(g_mid_burst_peer) == 1);
    }
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) {
    (void)c;(void)na;
    if (l >= 33u && (f[0] & 0xfcu) == 0xd0u && f[24] == 3u) {
        if (f[25] == 0u) {
            g_addba_req_tx++;
            g_last_addba_req_bap = (uint16_t)(f[27] | ((uint16_t)f[28] << 8));
        } else if (f[25] == 1u) {
            g_addba_resp_tx++;
            g_last_addba_resp_bap = (uint16_t)(f[29] | ((uint16_t)f[30] << 8));
        }
    }
    return 0;
}
static void dp_td(void *c) { (void)c; }
static const struct yudi_awdl_hw_dp_ops g_ops_c3 = {
    dp_sync, dp_ensure, dp_reset, dp_setup_ba, dp_tx, dp_mgmt, dp_td
};

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_c3, (void *)0x1);

    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    /* 1. Verify rxcfg non-colliding controls (0x40 WMI_ADDBA, 0x80 NO_SW_ADDBA, 0x3000 RXF override) */
    nw_wifi_awdl_rxcfg(1, 0x40);
    assert(yudi_awdl_hwdp_wmi_addba() == 1 && yudi_awdl_roc_flags() == 0);
    nw_wifi_awdl_rxcfg(1, 0x00);
    assert(yudi_awdl_hwdp_wmi_addba() == 0);

    /* 2. Concurrent mode (sta_up=1): auto HWDP rxf MUST be 0 (never disrupt en0!) */
    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, false, false); /* initially HT20/1SS */
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;

    /* 3. ensure_peer caching: 5 TX frames -> only 1 ensure_peer() call; sta_up=1 auto rxf=4 */
    for (int i = 0; i < 5; i++) {
        eth[20] = (uint8_t)(i + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
    }
    assert(g_last_rxf_mode == 4);
    assert(g_tx_data_calls == 5);
    assert(g_ensure_calls == 1);
    assert(g_addba_req_tx == 1);
    assert((g_last_addba_req_bap & 1u) == 0u); /* amsdu=0 */

    /* 4. rxcfg bits 12..13 override: 0x2000 -> rxf=3, 0x3000 -> rxf=2, 0x1000 -> rxf=0 */
    nw_wifi_awdl_rxcfg(1, 0x2000);
    eth[20] = 10; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_last_rxf_mode == 3);
    nw_wifi_awdl_rxcfg(1, 0x3000);
    eth[20] = 11; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_last_rxf_mode == 2);
    nw_wifi_awdl_rxcfg(1, 0x1000);
    eth[20] = 12; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_last_rxf_mode == 0);
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: keep SW ADDBA_REQ opt-in active for steps 5..10b */

    /* 5. Standalone mode (sta_up=0): Cycle 8B auto HWDP rxf MUST be 0; Cycle 12B rebuilds HWDP cleanly on sta_up 1 <-> 0 */
    g_sta_state = NW_STA_IDLE;
    eth[20] = 13; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_last_rxf_mode == 0);
    g_sta_state = NW_STA_UP;
    eth[20] = 130; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    int ensure_before_upgrade = g_ensure_calls;

    /* 6. VHT80/NSS upgrade from later PSF re-invokes ensure_peer() once */
    nw_awdl_proto_set_vht80(peer, true, false);
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    eth[20] = 14; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_ensure_calls == ensure_before_upgrade + 1 && g_ensure_last_vht == 1 && g_ensure_last_nss == 2);

    /* 7. ADDBA_REQ duplicate suppression (< 1000 ms) + amsdu=0 in ADDBA_RESP */
    uint16_t bap = (uint16_t)(1u | 2u | (0u << 2) | (64u << 6));
    uint8_t ba[33] = {0};
    ba[0] = 0xd0; memcpy(ba + 4, self_mac, 6); memcpy(ba + 10, peer_mac, 6); memcpy(ba + 16, yudi_awdl_bssid, 6);
    ba[24] = 3u; ba[25] = 0u; ba[26] = 7u; ba[27] = (uint8_t)(bap & 0xffu); ba[28] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_wmi_mgmt_rx_hook(ba, sizeof ba, 5745u, -45) == 1);
    yudi_awdl_step();
    assert(g_setup_ba_calls == 1 && g_addba_resp_tx == 1);
    assert((g_last_addba_resp_bap & 1u) == 0u); /* amsdu=0 */
    g_now_ms += 100;
    assert(yudi_awdl_wmi_mgmt_rx_hook(ba, sizeof ba, 5745u, -45) == 1);
    yudi_awdl_step();
    assert(g_setup_ba_calls == 1 && g_addba_resp_tx == 2); /* suppressed duplicate setup_rx_ba, still replied */

    /* 8. Wrong-token ADDBA_RESP must NOT set ba_tx_ok (no 16/16 lock) */
    ba[25] = 1u; ba[26] = 99u; ba[27] = 0u; ba[28] = 0u; ba[29] = (uint8_t)(bap & 0xffu); ba[30] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_dp_rx_dot11_hook(ba, sizeof ba, -45, 5745u, 3) == 1);
    yudi_awdl_step();
    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    int ch149 = 0;
    for (int i = 0; i < 16; i++) if (st.chanseq[i] == 149) ch149++;
    assert(ch149 < 16);

    /* 9. Hardware TX completion telemetry (txr=...) & A-MPDU detection suppresses mid-stream ADDBA_REQ */
    yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x1234u, 42u, 1u, 1, 2u /* VHT */, 9u, 2u /* 80MHz */, 1u);
    yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x1234u, 42u, 1u, 1, 2u /* VHT */, 9u, 2u /* 80MHz */, 1u);
    int addba_before = g_addba_req_tx;
    g_now_ms += 600;
    eth[20] = 15; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_addba_req_tx == addba_before); /* txr_ampdu_seen stopped mid-stream ADDBA_REQ */
    char diag[512] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strlen(diag) > 0 && strlen(diag) < 512);
    assert(strstr(diag, "txr=(pt=2 mcs=9 bw=2 sgi=1 amp=2/1 pid=42 try=1)") != NULL);

    /* 10. P1-2: Kickout wakes yudi_awdl_tx_pending(), calls reset_peer(), clears peer_ready AND txr_ampdu_seen */
    g_peer_kicked = 1;
    assert(yudi_awdl_hw_dp_peer_kickout_hook(peer_mac) == 1);
    assert(yudi_awdl_tx_pending() == 1);
    yudi_awdl_step();
    assert(g_reset_calls == 1 && !g_peer_kicked);
    /* With SW_ADDBA enabled (0x200000) & NO_SW_ADDBA=0, next TX re-ensures peer AND resumes SW ADDBA_REQ (txr_ampdu_seen was cleared!) */
    nw_wifi_awdl_rxcfg(1, 0x200000);
    addba_before = g_addba_req_tx;
    eth[20] = 16; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_ensure_calls == ensure_before_upgrade + 2);
    assert(g_addba_req_tx == addba_before + 1);

    /* 10b. P1-1: Mid-batch kickout during burst calls reset_peer() strictly BEFORE ensure_peer(), never TXs while kicked */
    memcpy(g_mid_burst_peer, peer_mac, 6);
    g_reset_before_ensure_ok = 0;
    g_mid_burst_kick_at = g_tx_data_calls + 5;
    for (int k = 0; k < 12; k++) {
        eth[20] = (uint8_t)(40 + k);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    assert(g_reset_calls == 2 && g_ensure_calls == ensure_before_upgrade + 3 && g_reset_before_ensure_ok == 1 && !g_peer_kicked);

    /* 10c. NO_SW_ADDBA suppresses SW ADDBA_REQ even when 0x200000 is set, while incoming ADDBA_REQ alone engages 5G lock */
    g_peer_kicked = 1;
    assert(yudi_awdl_hw_dp_peer_kickout_hook(peer_mac) == 1);
    yudi_awdl_step();
    assert(g_reset_calls == 3);
    nw_wifi_awdl_rxcfg(1, 0x200080); /* SW_ADDBA | NO_SW_ADDBA -> NO_SW_ADDBA wins */
    addba_before = g_addba_req_tx;
    eth[20] = 17; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_ensure_calls == ensure_before_upgrade + 4);
    assert(g_addba_req_tx == addba_before); /* NO_SW_ADDBA suppressed ADDBA_REQ */
    ba[25] = 0u; ba[26] = 8u; ba[27] = (uint8_t)(bap & 0xffu); ba[28] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_wmi_mgmt_rx_hook(ba, sizeof ba, 5745u, -45) == 1);
    yudi_awdl_step();
    nw_wifi_awdl_status_get(&st);
    ch149 = 0;
    for (int i = 0; i < 16; i++) if (st.chanseq[i] == 149) ch149++;
    assert(ch149 == 16);

    /* 11. AT-3: Worst-case 8-digit real nw_wifi_awdl_diag_text() format + bast fits safely in < 640 bytes */
    char worst[640];
    int wlen = snprintf(worst, sizeof worst,
        "en=1 master=1 cc=CN freq=5745 vdev=12 rxf=4 rxcfg=12288 peers=8 "
        "roc=(s=12345678 r=12345678 e=12345678) psf=(t=12345678 r=12345678) mif=(t=12345678 r=12345678) "
        "data=(t=12345678 r=12345678 d=12345678 dedup=12345678) wmi=(inf=12345678 ok=12345678 err=12345678 st=12345678) "
        "rxpath=(wmi=12345678 rxdma=12345678 wbm=12345678 dp=12345678 mon=12345678/12345678) reinj=12345678 sta_busy=1 "
        "hwdp=(on=1 f=5745 bw=80 tx=12345678/12345678 c=12345678/12345678 ba=12345678/12345678/12345678/12345678 stale=12345678 rdedup=12345678 bmiss=12345678) "
        "txr=(pt=3 mcs=11 bw=2 sgi=2 amp=12345678/12345678 pid=1023 try=15) bast=65535/1023");
    assert(wlen > 0 && wlen < 640);

    free(peer);
    puts("T_HWDP_RXF_ENSURE_CACHE_KICKOUT_AND_TXR_TELEMETRY_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_hwdp_c3")
        self.assertIn("T_HWDP_RXF_ENSURE_CACHE_KICKOUT_AND_TXR_TELEMETRY_PASS", out)

    def test_t_c4_rxf_split_and_cfg_resync(self) -> None:
        body = r"""
static int g_sync_calls = 0;
static int g_td_calls = 0;
static int g_addba_req_tx = 0;
static int g_last_op = 0; /* 1=teardown, 2=sync */
static int g_td_before_sync = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c;(void)m;(void)f;(void)bw;
    if (g_last_op == 1) g_td_before_sync++;
    g_last_op = 2;
    g_sync_calls++;
    return 0;
}
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c;(void)m;(void)vht;(void)nss; return 0; }
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c;(void)f;(void)l;(void)tid;(void)raw;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) {
    (void)c;(void)na;
    if (l >= 33u && (f[0] & 0xfcu) == 0xd0u && f[24] == 3u && f[25] == 0u) g_addba_req_tx++;
    return 0;
}
static void dp_td(void *c) { (void)c; g_td_calls++; g_last_op = 1; }
static const struct yudi_awdl_hw_dp_ops g_ops_c4 = { dp_sync, dp_ensure, NULL, NULL, dp_tx, dp_mgmt, dp_td };

int main(void) {
    /* 1. Verify non-colliding rxcfg bitmask & yudi_awdl_hwdp_rxcfg() */
    int all_c4 = 0x0004 | 0x0008 | 0x0400 | 0x0800 | 0x8000 | 0x10000;
    nw_wifi_awdl_rxcfg(1, all_c4);
    assert(yudi_awdl_hwdp_rxcfg() == all_c4);
    assert(yudi_awdl_roc_flags() == 0);
    assert(yudi_awdl_hwdp_raw_encap() == 0);
    assert(yudi_awdl_hwdp_wmi_addba() == 0);
    nw_wifi_awdl_rxcfg(1, 0);

    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_c4, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;

    /* 2. Concurrent auto rxf=4; live 0x10000 (NO_FP_ACT) toggle re-applies rxf WITHOUT vdev teardown! */
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 1 && g_td_calls == 0 && g_last_rxf_mode == 4);
    int rxf_before = g_rxf_calls;
    nw_wifi_awdl_rxcfg(1, 0x10000);
    eth[20] = 2; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_rxf_calls == rxf_before + 1 && g_last_rxf_mode == 4 && g_last_rxf_cfg == 0x10000);
    assert(g_td_calls == 0 && g_sync_calls == 1);

    /* 3. Toggling 0x0020 (RAW) syncs in-place WITHOUT tearing down */
    nw_wifi_awdl_rxcfg(1, 0x10020);
    eth[20] = 3; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_td_calls == 0 && g_sync_calls == 2);

    /* 4. Toggling HWDP sig bit (0x0400 TCL_PEER_META, 0x0008 PEER_DEFAULT) forces teardown BEFORE sync_vdev! */
    nw_wifi_awdl_rxcfg(1, 0x0400);
    eth[20] = 4; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_td_calls == 1 && g_sync_calls == 3 && g_td_before_sync == 1);
    nw_wifi_awdl_rxcfg(1, 0x0408);
    eth[20] = 5; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_td_calls == 2 && g_sync_calls == 4 && g_td_before_sync == 2);

    /* 5. Any valid ADDBA_RESP(status=0) stops mid-stream SW ADDBA_REQ(ssn=0) retries & updates bast=0/64 */
    uint16_t bap = (uint16_t)(2u | (0u << 2) | (64u << 6));
    uint8_t ba[33] = {0};
    ba[0] = 0xd0; memcpy(ba + 4, self_mac, 6); memcpy(ba + 10, peer_mac, 6); memcpy(ba + 16, yudi_awdl_bssid, 6);
    ba[24] = 3u; ba[25] = 1u; ba[26] = 77u; /* different token (e.g. FW-initiated ADDBA) */
    ba[27] = 0u; ba[28] = 0u; /* status = 0 */
    ba[29] = (uint8_t)(bap & 0xffu); ba[30] = (uint8_t)(bap >> 8);
    assert(yudi_awdl_dp_rx_dot11_hook(ba, sizeof ba, -44, 5745u, 3) == 1);
    yudi_awdl_step();
    int req_after_resp = g_addba_req_tx;
    g_now_ms += 600;
    eth[20] = 6; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_addba_req_tx == req_after_resp); /* No mid-stream SSN=0 retry! */
    char diag[640] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "bast=0/64") != NULL);

    free(peer);
    puts("T_C4_RXF_SPLIT_AND_CFG_RESYNC_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c4_rxf_cfg")
        self.assertIn("T_C4_RXF_SPLIT_AND_CFG_RESYNC_PASS", out)

    def test_t_c4_ath11k_tdls_wmm_tcl_patch_contract(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_c4", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        core_h = mod.patch_ath11k_core_h((ref_dir / "core.h").read_text(encoding="utf-8"))
        dp_tx = mod.patch_ath11k_dp_tx((ref_dir / "dp_tx.c").read_text(encoding="utf-8"))
        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))

        # 1. core.h & dp_tx.c: Cycle 5 reverted ATH11K_SKB_AWDL_PEER_META (must NOT be present)
        self.assertNotIn("ATH11K_SKB_AWDL_PEER_META", core_h)
        self.assertNotIn("awdl_peer_id", core_h)
        self.assertNotIn("ATH11K_SKB_AWDL_PEER_META", dp_tx)

        # 2. dp_rx.c: mode 4 (HWDP_ACTION_REO) & mode 3 (HWDP_ACTION_MCAST_REO) + NO_FP_ACT (0x10000) / FP_ACT_ONLY (0x20000)
        rxf_fn = dp_rx.split("int yudi_ath11k_set_awdl_rx_filter(")[1].split("yudi_rxf_changed = true;")[0]
        mode4_blk = rxf_fn.split("if (eff_mode == 4) {")[1].split("} else if (eff_mode == 3) {")[0]
        self.assertIn("rxcfg & 0x10000", mode4_blk)
        self.assertIn("rxcfg & 0x20000", mode4_blk)
        self.assertIn("buffers.pkt_filter_flags1 = hwdp_act;", mode4_blk)
        self.assertNotIn("HTT_RX_MD_DATA_PKT_FILTER_TLV_FLASG3", mode4_blk)
        self.assertNotIn("HTT_RX_MON_FILTER_TLV_FLAGS_MON_STATUS_RING", mode4_blk)

        # 3. mac.c: TDLS WMI-TLV helpers, WMM EDCA, anchor capture, strict LIFO teardown
        self.assertIn("WMI_TAG_TDLS_SET_STATE_CMD", mac_c)
        self.assertIn("WMI_TDLS_SET_STATE_CMDID", mac_c)
        self.assertIn("WMI_TAG_TDLS_PEER_UPDATE_CMD", mac_c)
        self.assertIn("WMI_TAG_TDLS_PEER_CAPABILITIES", mac_c)
        self.assertIn("WMI_TAG_ARRAY_STRUCT", mac_c)
        self.assertIn("WMI_TDLS_PEER_UPDATE_CMDID", mac_c)
        # P1-1: both TDLS WMI-TLV helpers free skb on ath11k_wmi_cmd_send() error
        tdls_st_fn = mac_c.split("static int yudi_ath11k_wmi_tdls_set_state(")[1].split("static int yudi_ath11k_wmi_tdls_peer_update(")[0]
        tdls_up_fn = mac_c.split("static int yudi_ath11k_wmi_tdls_peer_update(")[1].split("static void yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(")[0]
        self.assertIn("dev_kfree_skb(skb);", tdls_st_fn)
        self.assertIn("dev_kfree_skb(skb);", tdls_up_fn)
        # P1-2: tdls_peering is latched immediately after PEERING(0) succeeds (before send_peer_assoc_locked)
        ensure_fn = mac_c.split("static int yudi_ath11k_awdl_dp_ensure_peer(")[1].split("static int yudi_ath11k_awdl_dp_reset_peer(")[0]
        self.assertLess(ensure_fn.index("dp->peers[free_idx].tdls_peering = true;"),
                        ensure_fn.index("yudi_ath11k_awdl_dp_send_peer_assoc_locked("))
        self.assertIn("ath11k_wmi_send_wmm_update_cmd_tlv(ar, vdev_id, &wmm, WMI_WMM_PARAM_TYPE_LEGACY);", mac_c)
        self.assertIn("WMI_VDEV_PARAM_RTS_THRESHOLD", mac_c)
        self.assertIn("WMI_VDEV_PARAM_FEATURE_WMM", mac_c)
        self.assertIn("WMI_BA_MODE_BUFFER_SIZE_256", mac_c)
        self.assertIn("HAL_TX_ADDRY_EN : HAL_TX_ADDRX_EN", mac_c)
        self.assertIn("WMI_PEER_AMPDU, 64", mac_c)

        # Strict LIFO teardown: unpublish used + synchronize_rcu + TDLS TEARDOWN before peer_delete; TDLS DISABLE before vdev_down
        del_one = mac_c.split("static int yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(")[1].split("static void yudi_ath11k_awdl_dp_delete_unicast_peers_locked(")[0]
        self.assertLess(del_one.index("WRITE_ONCE(dp->peers[slot].used, false);"), del_one.index("synchronize_rcu();"))
        self.assertLess(del_one.index("yudi_ath11k_wmi_tdls_peer_update(ar, dp->vdev_id, mac, 2"), del_one.index("ath11k_peer_delete("))
        del_all = mac_c.split("static void yudi_ath11k_awdl_dp_delete_unicast_peers_locked(")[1].split("static void yudi_ath11k_awdl_dp_delete_anchor_peer_locked(")[0]
        self.assertIn("yudi_ath11k_wmi_tdls_set_state(ar, dp->vdev_id, 0", del_all)

        # Lock-free RCU tx_data fast path has zero conf_mutex & zero PEER_META
        tx_data = mac_c.split("static int yudi_ath11k_awdl_dp_tx_data(")[1].split("\n}\n")[0]
        self.assertNotIn("ATH11K_SKB_AWDL_PEER_META", tx_data)
        self.assertNotIn("conf_mutex", tx_data)
        self.assertNotIn("mutex_lock", tx_data)

    def test_t_c5_p2p_hwdp_vdev_mutual_exclusion(self) -> None:
        body = r"""
static int g_sync_calls = 0;
static int g_td_calls = 0;
static int g_remove_before_sync = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c;(void)m;(void)f;(void)bw;
    if (g_remove_if_calls >= 1 && g_sync_calls == 0) g_remove_before_sync = 1;
    g_sync_calls++;
    yudi_awdl_set_hwdp_vdev_id(2);
    return 0;
}
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c;(void)m;(void)vht;(void)nss; return 0; }
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c;(void)f;(void)l;(void)tid;(void)raw;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c;(void)f;(void)l;(void)na; return 0; }
static void dp_td(void *c) { (void)c; g_td_calls++; yudi_awdl_set_hwdp_vdev_id(-1); }
static const struct yudi_awdl_hw_dp_ops g_ops_c5 = { dp_sync, dp_ensure, NULL, NULL, dp_tx, dp_mgmt, dp_td };

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_c5, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    g_sta_state = NW_STA_UP;
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    /* 1. Start Track A P2P_DEVICE ROC first (vdev added once, remove_if == 0) */
    g_now_ms += 1000;
    yudi_awdl_step();
    assert(g_add_if_calls == 1 && g_remove_if_calls == 0 && g_roc_calls == 1);

    /* 2. Discover peer & send unicast TX -> MUST tear down P2P_DEVICE vif strictly BEFORE dp_sync()! */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step(); /* Ingest PSF so peer_count == 1 */
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_remove_if_calls == 1 && g_remove_before_sync == 1 && g_sync_calls == 1);

    /* 3. Diag reports active HWDP vdev_id (2), not stale P2P vdev_id */
    char diag[640] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "vdev=2 ") != NULL);

    /* 4. Live 0x20000 (FP_ACT_ONLY) toggle re-applies rxf WITHOUT tearing down HWDP! */
    int rxf_before = g_rxf_calls;
    nw_wifi_awdl_rxcfg(1, 0x20000);
    eth[20] = 2; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_rxf_calls == rxf_before + 1 && g_last_rxf_cfg == 0x20000 && g_td_calls == 0);

    /* 5. Disable HWDP via 0x10 kill-switch -> cleanly tears down HWDP and re-adds P2P_DEVICE vif on Track A ROC */
    nw_wifi_awdl_rxcfg(1, 0x10);
    yudi_awdl_step();
    assert(g_td_calls == 1);
    g_now_ms += 1000;
    eth[20] = 3; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_add_if_calls == 2);

    free(peer);
    puts("T_C5_P2P_HWDP_VDEV_MUTUAL_EXCLUSION_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c5_vdev_excl")
        self.assertIn("T_C5_P2P_HWDP_VDEV_MUTUAL_EXCLUSION_PASS", out)

    def test_t_c5_ath11k_anchor_assoc_no_default_and_wmi_diag_contract(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_c5", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))
        wmi_c = mod.patch_ath11k_wmi((ref_dir / "wmi.c").read_text(encoding="utf-8"))
        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))

        # 1. ath11k_mac_op_remove_interface scrubs wmi_mgmt_tx_queue before vdev_delete AND before txmgmt_idr
        rm_fn = mac_c.split("static void ath11k_mac_op_remove_interface(")[1].split("/* FIXME: Has to be verified. */")[0]
        self.assertEqual(rm_fn.count("yudi_ath11k_scrub_vif_mgmt_queue(ar, vif);"), 2)
        self.assertLess(rm_fn.index("yudi_ath11k_scrub_vif_mgmt_queue(ar, vif);"),
                        rm_fn.index("ath11k_mac_vdev_delete(ar, arvif);"))
        self.assertLess(rm_fn.rindex("yudi_ath11k_scrub_vif_mgmt_queue(ar, vif);"),
                        rm_fn.index("idr_for_each(&ar->txmgmt_idr"))

        # 2. Anchor peer PEER_ASSOC strictly before vdev_up (explicit freq_mhz, eff_bw, associd=1, do_authorize=false)
        #    and post-up helper (including WMI_PEER_AUTHORIZE=1) after vdev_up; de-authorize before vdev_down in teardown_locked
        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        post_up_fn = mac_c.split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        self.assertIn("yudi_ath11k_awdl_dp_send_peer_assoc_locked(ar, arvif, freq_mhz, eff_bw,", sync_fn)
        self.assertLess(sync_fn.index("yudi_awdl_bss_mac, 1,"),
                        sync_fn.rindex("ath11k_wmi_vdev_up(ar, dp->vdev_id, up_aid, up_bssid"))
        self.assertLess(sync_fn.rindex("ath11k_wmi_vdev_up(ar, dp->vdev_id, up_aid, up_bssid"),
                        sync_fn.rindex("yudi_ath11k_awdl_dp_apply_post_up_locked(ar, dp,"))
        self.assertIn("WMI_PEER_AUTHORIZE, 1", post_up_fn)
        td_fn = mac_c.split("static void yudi_ath11k_awdl_dp_teardown_locked(")[1].split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[0]
        self.assertLess(td_fn.index("WMI_PEER_AUTHORIZE, 0"), td_fn.index("ath11k_wmi_vdev_down(ar, vdev_id);"))

        # 3. ensure_peer strictly WMI_PEER_TYPE_TDLS on STA (zero fallback), WMI_PEER_TYPE_DEFAULT on AP, 0x0008 TDLS_ACTIVE, 0x0400 WMI_AMPDU_FORCE
        ensure_fn = mac_c.split("static int yudi_ath11k_awdl_dp_ensure_peer(")[1].split("static int yudi_ath11k_awdl_dp_reset_peer(")[0]
        self.assertIn("u32 peer_type = dp->is_ap ? WMI_PEER_TYPE_DEFAULT : WMI_PEER_TYPE_TDLS;", ensure_fn)
        self.assertEqual(ensure_fn.count("yudi_ath11k_awdl_dp_create_peer_locked("), 1)
        self.assertIn("rxcfg & 0x0008", ensure_fn)
        self.assertIn("3u /* ACTIVE_EXTERNAL_CONTROL */", ensure_fn)
        self.assertIn("rxcfg & 0x0400", ensure_fn)
        self.assertIn("ath11k_wmi_addba_clear_resp(ar, dp->vdev_id, peer_mac);", ensure_fn)
        self.assertIn("ath11k_wmi_addba_send(ar, dp->vdev_id, peer_mac, 0, 64);", ensure_fn)
        tdls_st = mac_c.split("static int yudi_ath11k_wmi_tdls_set_state(")[1].split("struct yudi_wmi_vdev_set_custom_aggr_size_cmd")[0]
        self.assertIn("cmd->vdev_id = vdev_id;", tdls_st)
        self.assertIn("cmd->state = state;", tdls_st)

        # 4. dp_rx.c: 0x20000 FP_ACT_ONLY in both mode 4 and mode 3
        rxf_fn = dp_rx.split("int yudi_ath11k_set_awdl_rx_filter(")[1].split("yudi_rxf_changed = true;")[0]
        self.assertEqual(rxf_fn.count("rxcfg & 0x20000"), 2)

        # 5. wmi.c: bounded zero-alloc WMI_TX_ADDBA_COMPLETE_EVENTID / WMI_TDLS_PEER_EVENTID & mgmt_rx diag
        self.assertIn("case WMI_TX_ADDBA_COMPLETE_EVENTID:", wmi_c)
        self.assertIn("case WMI_TDLS_PEER_EVENTID:", wmi_c)
        self.assertIn("yudi_ath11k_log_awdl_wmi_ev(ab, id, skb);", wmi_c)
        self.assertIn("min_t(size_t, skb->len, sizeof(w))", wmi_c)
        self.assertIn("y_wmi_ev_log_cnt >= 16", wmi_c)
        self.assertIn("awdl_wmi: mgmt_rx len=%u freq=%u cat=%u act=%u", wmi_c)
        self.assertIn("y_mgmt_rx_log_cnt < 8", wmi_c)

    def test_t_c6_same_chan_en0_roc_pacing_and_ap_sig_resync(self) -> None:
        body = r"""
static int g_sync_calls = 0;
static int g_td_calls = 0;
static int g_last_op = 0;
static int g_td_before_sync = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c;(void)m;(void)f;(void)bw;
    if (g_last_op == 1) g_td_before_sync++;
    g_last_op = 2;
    g_sync_calls++;
    return 0;
}
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c;(void)m;(void)vht;(void)nss; return 0; }
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c;(void)f;(void)l;(void)tid;(void)raw;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c;(void)f;(void)l;(void)na; return 0; }
static void dp_td(void *c) { (void)c; g_td_calls++; g_last_op = 1; }
static const struct yudi_awdl_hw_dp_ops g_ops_c6 = { dp_sync, dp_ensure, NULL, NULL, dp_tx, dp_mgmt, dp_td };

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_c6, (void *)0x1);
    uint8_t self_mac[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    g_sta_state = NW_STA_UP;
    g_sta_home_freq = 5745u; /* same channel as CN AWDL social ch 149 */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    /* 1. Same-channel en0 ROC pacing: after discovery boost expires & sta_busy=1, gap=960ms & dwell=36ms */
    yudi_awdl_step(); /* init sta_frames_init & first boost ROC */
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();
    g_now_ms += 4000; /* expire 3000 ms discovery boost */
    int rocs = g_roc_calls;
    nw_wifi_stats.frames += 10u;
    yudi_awdl_step();
    assert(g_roc_calls == rocs + 1 && g_last_roc_dur == 36);
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();
    rocs = g_roc_calls;
    g_now_ms += 500;
    nw_wifi_stats.frames += 10u;
    yudi_awdl_step();
    assert(g_roc_calls == rocs); /* held during 960 ms quiet gap even on same channel! */
    g_now_ms += 460;
    yudi_awdl_step();
    assert(g_roc_calls == rocs + 1 && g_last_roc_dur == 36);

    /* 2. Bring up HWDP -> verify 0x20000 (MDMO_ACT) re-applies rxf WITHOUT teardown,
     *    while 0x40000 (AP_VDEV) and 0x80000 (AP_AWDL_BSSID) force teardown BEFORE sync_vdev! */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 1 && g_td_calls == 0 && g_last_rxf_mode == 4);

    int rxf_before = g_rxf_calls;
    nw_wifi_awdl_rxcfg(1, 0x20000);
    eth[20] = 2; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_rxf_calls == rxf_before + 1 && g_last_rxf_cfg == 0x20000 && g_td_calls == 0);

    nw_wifi_awdl_rxcfg(1, 0x40000);
    eth[20] = 3; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_td_calls == 1 && g_sync_calls == 2 && g_td_before_sync == 1);

    nw_wifi_awdl_rxcfg(1, 0xc0000); /* 0x40000 | 0x80000 */
    eth[20] = 4; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_td_calls == 2 && g_sync_calls == 3 && g_td_before_sync == 2);

    free(peer);
    puts("T_C6_SAME_CHAN_EN0_ROC_PACING_AND_AP_SIG_RESYNC_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c6_pacing_ap")
        self.assertIn("T_C6_SAME_CHAN_EN0_ROC_PACING_AND_AP_SIG_RESYNC_PASS", out)

    def test_t_c6_ath11k_fp_act_default_and_ap_vdev_lifecycle_contract(self) -> None:
        bld_path = ROOT / "scripts/build-yudi-ath11k.py"
        spec = importlib.util.spec_from_file_location("build_yudi_ath11k_c6", bld_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ref_dir, err = resolve_linux_ath11k_ref()
        if err is not None:
            self.fail(err)
        if ref_dir is None:
            self.skipTest("No Linux v7.0 ath11k checkout found")

        wmi_c = mod.patch_ath11k_wmi((ref_dir / "wmi.c").read_text(encoding="utf-8"))
        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))

        # 1. wmi.c: ath11k_bcn_tx_status_event drops awdl_dp cleanly before invalid vdev warning
        bcn_ev = wmi_c.split("static void ath11k_bcn_tx_status_event(")[1].split("static void ath11k_vdev_stopped_event(")[0]
        self.assertIn("if (arvif && arvif->awdl_dp)", bcn_ev)
        self.assertLess(bcn_ev.index("arvif->awdl_dp"), bcn_ev.index("invalid vdev id"))

        # 2. dp_rx.c: eff_mode == 4 defaults to fp_act (0x20000 -> action, 0x10000 -> action & ~fp_act)
        rxf_fn = dp_rx.split("int yudi_ath11k_set_awdl_rx_filter(")[1].split("yudi_rxf_changed = true;")[0]
        mode4_blk = rxf_fn.split("if (eff_mode == 4) {")[1].split("} else if (eff_mode == 3) {")[0]
        self.assertIn("(rxcfg & 0x20000) ? action : fp_act", mode4_blk)
        self.assertNotIn("HTT_RX_MON_FILTER_TLV_FLAGS_MON_STATUS_RING", mode4_blk)

        # 3. mac.c: AP beacon helper (54-byte hidden SSID, tim_offset=48, tim_length=6, no undocumented bcn_offload_control)
        bcn_fn = mac_c.split("static int yudi_ath11k_awdl_dp_install_ap_bcn_locked(")[1].split("static int yudi_ath11k_awdl_dp_create_vdev_locked(")[0]
        self.assertIn("WMI_PDEV_PARAM_BEACON_TX_MODE", bcn_fn)
        self.assertIn("WMI_BEACON_STAGGERED_MODE", bcn_fn)
        self.assertIn("skb_put_zero(bcn, 54)", bcn_fn)
        self.assertIn("offs.tim_offset = 48;", bcn_fn)
        self.assertIn("offs.tim_length = 6;", bcn_fn)
        self.assertIn("ath11k_wmi_bcn_tmpl(ar, vdev_id, &offs, bcn, 0);", bcn_fn)
        self.assertIn("kfree_skb(bcn);", bcn_fn)
        self.assertNotIn("ath11k_wmi_send_bcn_offload_control_cmd", mac_c)

        # 4. mac.c: create_vdev_locked, delete_anchor_peer_locked, sync_vdev, ensure_peer AP mode contracts
        create_fn = mac_c.split("static int yudi_ath11k_awdl_dp_create_vdev_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        self.assertIn("bool want_ap = !!(rxcfg & 0x40000);", create_fn)
        self.assertIn("bool want_ap_awdl_bssid = want_ap && !!(rxcfg & 0x80000);", create_fn)
        self.assertIn("WMI_VDEV_TYPE_AP : WMI_VDEV_TYPE_STA", create_fn)
        self.assertIn("WMI_VDEV_PARAM_AP_KEEPALIVE_MAX_UNRESPONSIVE_TIME_SECS", create_fn)

        del_anchor = mac_c.split("static void yudi_ath11k_awdl_dp_delete_anchor_peer_locked(")[1].split("static void yudi_ath11k_awdl_dp_teardown_locked(")[0]
        self.assertIn("dp->is_ap ? dp->self_mac : yudi_awdl_bss_mac", del_anchor)

        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        self.assertIn("sarg.hidden_ssid = dp->is_ap;", sync_fn)
        ap_up_blk = sync_fn.split("if (dp->is_ap) {")[1].split("} else {")[0]
        self.assertLess(ap_up_blk.index("yudi_ath11k_awdl_dp_install_ap_bcn_locked("),
                        ap_up_blk.index("ath11k_wmi_vdev_up(ar, dp->vdev_id, up_aid, up_bssid"))

        ensure_fn = mac_c.split("static int yudi_ath11k_awdl_dp_ensure_peer(")[1].split("static int yudi_ath11k_awdl_dp_reset_peer(")[0]
        self.assertIn("use_tdls_wmi = !dp->is_ap &&", ensure_fn)
        self.assertIn("dp->is_ap ? (free_idx + 1) : (free_idx + 2)", ensure_fn)

    def test_t_c7_awdl_mac_rotation_and_hwdp_p2p_resync(self) -> None:
        # Part A: WifiAwdlCore.h mac rotation lifecycle (ASan/UBSan)
        core_src = r"""
#include "WifiAwdlCore.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int g_cfg_calls = 0;
static int g_last_en = -1;
static uint8_t g_last_mac[6] = {0};
static int g_tlv_calls = 0;
static int g_wake_calls = 0;

static int m_cfg(void *c, int en, uint32_t mode, const uint8_t *mac) {
    (void)c; (void)mode;
    g_cfg_calls++; g_last_en = en;
    if (mac) memcpy(g_last_mac, mac, 6);
    return 0;
}
static int m_ch(void *c, const uint16_t *f, size_t n) { (void)c;(void)f;(void)n; return 0; }
static void m_st(void *c, struct nw_wifi_awdl_status *o) { (void)c; memset(o, 0, sizeof *o); }
static void m_cc(void *c, char cc[3]) { (void)c; cc[0]='C'; cc[1]='N'; cc[2]=0; }
static void m_sq(void *c) { (void)c; }
static void m_ev(void *c, uint32_t code, const void *p, size_t l) { (void)c;(void)code;(void)p;(void)l; }
static void m_lk(void *c, int up) { (void)c;(void)up; }
static void m_wk(void *c) { (void)c; g_wake_calls++; }
static int m_txa(void *c, const uint8_t *d, uint32_t f, const uint8_t *b, size_t l) { (void)c;(void)d;(void)f;(void)b;(void)l; return 0; }
static int m_tlvs(void *c, const uint8_t *t, size_t l) { (void)c;(void)t;(void)l; g_tlv_calls++; return 0; }

int main(void) {
    struct sheng_awdl_ops ops = { NULL, m_cfg, m_ch, m_st, m_cc, m_sq, m_ev, m_lk, m_wk, m_txa, m_tlvs, NULL };
    struct sheng_awdl_ioctl_state st;
    uint8_t prim[6] = { 0x02, 0x10, 0x20, 0x30, 0x40, 0x50 };
    uint8_t m2[6] = { 0x16, 0x95, 0x18, 0xb9, 0x6f, 0x88 };
    uint8_t m3[6] = { 0xce, 0xd5, 0x0a, 0xe9, 0x6d, 0x58 };
    uint8_t zero[6] = {0};
    uint8_t mcast[6] = { 0x01, 0x11, 0x22, 0x33, 0x44, 0x55 };

    sheng_awdl_state_init(&st, prim);
    /* Negative rejections */
    assert(sheng_awdl_handle_mac_changed(&st, &ops, NULL) == 0);
    assert(sheng_awdl_handle_mac_changed(&st, &ops, zero) == 0);
    assert(sheng_awdl_handle_mac_changed(&st, &ops, mcast) == 0);
    assert(g_cfg_calls == 0);

    /* Sleep -> MAC change while sleeping -> wake -> SYNC_ENABLED=1 */
    sheng_awdl_handle_sleep(&st, &ops);
    assert(sheng_awdl_handle_mac_changed(&st, &ops, m2) == 1);
    assert(memcmp(st.mac, m2, 6) == 0);
    assert(memcmp(g_last_mac, m2, 6) == 0 && g_last_en == 0);
    /* Duplicate same MAC is a no-op */
    int cfg_before = g_cfg_calls;
    assert(sheng_awdl_handle_mac_changed(&st, &ops, m2) == 0);
    assert(g_cfg_calls == cfg_before);

    sheng_awdl_handle_wake(&st, &ops);
    st.sync_enabled = 1u;
    st.service_params_len = 16u;
    int tlv_before = g_tlv_calls, wk_before = g_wake_calls;
    /* Live mid-session MAC rotation while sync_enabled == 1 */
    assert(sheng_awdl_handle_mac_changed(&st, &ops, m3) == 1);
    assert(memcmp(st.mac, m3, 6) == 0);
    assert(memcmp(g_last_mac, m3, 6) == 0 && g_last_en == 1);
    assert(g_tlv_calls == tlv_before + 1);
    assert(g_wake_calls == wk_before + 1);

    /* Part C: IPv6 link-local EUI-64 sync algorithm (with KAME embedded scope ID) */
    const uint8_t want_iid[8] = { (uint8_t)(m2[0] ^ 0x02u), m2[1], m2[2], 0xffu, 0xfeu, m2[3], m2[4], m2[5] };
    uint8_t exact_ll[16] = { 0xfe, 0x80, 0x00, 0x0d, 0,0,0,0, 0x14,0x95,0x18,0xff,0xfe,0xb9,0x6f,0x88 };
    uint8_t stale_ll[16] = { 0xfe, 0x80, 0x00, 0x0d, 0,0,0,0, 0xcc,0xd5,0x0a,0xff,0xfe,0xe9,0x6d,0x58 };
    assert(memcmp(exact_ll + 8, want_iid, 8) == 0);
    assert(memcmp(stale_ll + 8, want_iid, 8) != 0);

    /* Simulate 4 sync cases: (1) exact match -> 0 purges, 0 attach; (2) stale -> 1 purge, 1 attach;
     * (3) exact + dup -> 1 purge, 0 attach; (4) empty + !IFF_UP -> 0 attach; empty + ensure && IFF_UP -> 1 attach */
    struct { const uint8_t *a[2]; int n; int ensure; int if_up; int exp_purge; int exp_attach; } cases[] = {
        { { exact_ll, NULL }, 1, 0, 1, 0, 0 },
        { { stale_ll, NULL }, 1, 0, 1, 1, 1 },
        { { exact_ll, exact_ll }, 2, 0, 1, 1, 0 },
        { { NULL, NULL }, 0, 1, 0, 0, 0 },
        { { NULL, NULL }, 0, 1, 1, 0, 1 },
    };
    for (size_t c = 0; c < sizeof(cases)/sizeof(cases[0]); c++) {
        int had_exact = 0, had_any = 0, purges = 0, attaches = 0;
        for (int i = 0; i < cases[c].n; i++) {
            const uint8_t *b = cases[c].a[i];
            if (b[0] != 0xfeu || (b[1] & 0xc0u) != 0x80u) continue;
            had_any = 1;
            int exact = (b[4]==0 && b[5]==0 && b[6]==0 && b[7]==0 && memcmp(b + 8, want_iid, 8) == 0);
            if (exact && !had_exact) had_exact = 1;
            else purges++;
        }
        if (!had_exact && (had_any || (cases[c].ensure && cases[c].if_up))) attaches++;
        assert(purges == cases[c].exp_purge && attaches == cases[c].exp_attach);
    }

    puts("T_C7_CORE_AND_LL6_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            cpath = Path(td) / "t_c7_core.c"
            epath = Path(td) / "t_c7_core"
            cpath.write_text(core_src, encoding="utf-8")
            upstream_pkg = Path("/Users/apple/.gemini/antigravity/scratch/upstream/UniXNU-sheng/package")
            upstream_inc = Path("/Users/apple/.gemini/antigravity/scratch/upstream/UniXNU-sheng/drivers/Ath12kWifi/include")
            if upstream_pkg.is_dir() and upstream_inc.is_dir():
                subprocess.run([
                    "clang", "-std=c11", "-O1", "-g", "-fsanitize=address,undefined",
                    "-fno-omit-frame-pointer", "-Wall", "-Wextra", "-Werror",
                    f"-I{ROOT / 'package'}", f"-I{upstream_pkg}", f"-I{upstream_inc}",
                    str(cpath), "-o", str(epath),
                ], check=True)
                res = subprocess.run([str(epath)], check=True, capture_output=True, text=True)
                self.assertIn("T_C7_CORE_AND_LL6_PASS", res.stdout)

        # Part B: YudiAwdlRadio.c Track A active ROC + idle p2p_vif + active HWDP live MAC rotation (ASan/UBSan)
        body = r"""
static int g_sync_calls = 0;
static int g_sync_fail_once = 0;
static uint8_t g_last_sync_mac[6] = {0};
static uint8_t g_last_sync_bw = 0;
static int g_td_calls = 0;
static int g_addba_req_tx = 0;

static int dp_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c;(void)f;
    g_sync_calls++;
    memcpy(g_last_sync_mac, m, 6);
    g_last_sync_bw = bw;
    if (g_sync_fail_once) {
        g_sync_fail_once = 0;
        return -5;
    }
    return 0;
}
static int dp_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c;(void)m;(void)vht;(void)nss; return 0; }
static int dp_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c;(void)f;(void)l;(void)tid;(void)raw;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int dp_mgmt(void *c, const uint8_t *f, size_t l, int na) {
    (void)c;(void)na;
    if (l >= 33u && (f[0] & 0xfcu) == 0xd0u && f[24] == 3u && f[25] == 0u) g_addba_req_tx++;
    return 0;
}
static void dp_td(void *c) { (void)c; g_td_calls++; }
static const struct yudi_awdl_hw_dp_ops g_ops_c7 = { dp_sync, dp_ensure, NULL, NULL, dp_tx, dp_mgmt, dp_td };

int main(void) {
    struct nw_wifi_awdl_events ev = { on_rx, on_state, on_bt, on_act };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_ops_c7, (void *)0x1);
    uint8_t m1[6] = { 0x06, 0x11, 0x22, 0x33, 0x44, 0x55 };
    uint8_t m2[6] = { 0x16, 0x95, 0x18, 0xb9, 0x6f, 0x88 };
    uint8_t m3[6] = { 0xce, 0xd5, 0x0a, 0xe9, 0x6d, 0x58 };
    uint8_t m4[6] = { 0x22, 0x33, 0x44, 0x55, 0x66, 0x77 };
    uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };
    g_sta_state = NW_STA_UP;

    /* 1. Active Track A ROC on M1 -> rotate to M2 cancels ROC, tears down & re-adds p2p_vif with M2 */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, m1) == 0);
    g_now_ms += 1000;
    yudi_awdl_step();
    assert(g_add_if_calls == 1 && g_roc_calls == 1);
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, m2) == 0);
    yudi_awdl_step(); /* cancels ROC + tears down stale M1 p2p_vif */
    assert(g_cancel_calls >= 1 && g_remove_if_calls == 1);
    g_now_ms += 1000;
    yudi_awdl_step(); /* re-adds p2p_vif with M2 */
    assert(g_add_if_calls == 2);
    yudi_awdl_scan_event_hook(1, g_last_roc_freq);
    yudi_awdl_step();
    assert(g_tx_calls > 0 && memcmp(g_last_tx_frame + 10, m2, 6) == 0);

    /* 2. Disabled/idle p2p_vif -> configure(0, 0, M3) -> step() tears down stale M2 p2p_vif immediately */
    yudi_awdl_scan_event_hook(2, g_last_roc_freq);
    yudi_awdl_step();
    assert(nw_wifi_awdl_configure(0, 0, m3) == 0);
    yudi_awdl_step();
    assert(g_remove_if_calls == 2);

    /* 3. Active HWDP on M3 -> live MAC rotation to M4 triggers sync_vdev(M4, 5745, 80) + BA reset */
    nw_wifi_awdl_rxcfg(1, 0x200000); /* Cycle 8: opt into SW ADDBA_REQ */
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, m3) == 0);
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, m3, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 1 && memcmp(g_last_sync_mac, m3, 6) == 0 && g_last_sync_bw == 80u);
    int ba_before = g_addba_req_tx;

    /* Live MAC rotation while HWDP is active (D-5: fail once on mac_restart, then cleanly retry with bw=80)! */
    g_sync_fail_once = 1;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, m4) == 0);
    g_now_ms += 110;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    memcpy(eth + 6, m4, 6); eth[20] = 9;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 2 && memcmp(g_last_sync_mac, m4, 6) == 0 && g_last_sync_bw == 80u);
    assert(yudi_awdl_hwdp_busy() == 0); /* Failed mac_restart cleared hwdp_active & hwdp_mac */
    /* Next step retries sync_vdev(M4, 5745, 80) -> succeeds & re-negotiates ADDBA */
    eth[20] = 10;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_sync_calls == 3 && memcmp(g_last_sync_mac, m4, 6) == 0 && g_last_sync_bw == 80u);
    assert(g_addba_req_tx == ba_before + 1); /* BA state reset & re-negotiated on new MAC */

    free(peer);
    puts("T_C7_RADIO_MAC_ROTATION_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c7_radio_mac")
        self.assertIn("T_C7_RADIO_MAC_ROTATION_PASS", out)

    def test_t_c7_sheng_ethernet_vtable_and_immutability_contract(self) -> None:
        eth_cpp = (ROOT / "package/ShengEthernet.cpp").read_text(encoding="utf-8")
        awdl_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")

        # 1. ShengEthernet.cpp source contracts
        self.assertIn("#define SHENG_SIOCSIFFLAGS  0x80206910UL", eth_cpp)
        self.assertIn("#define SHENG_SIOCSIFLLADDR 0x8020693cUL", eth_cpp)
        set_hw = eth_cpp.split("IOReturn setHardwareAddress(const IOEthernetAddress *addr) override {")[1].split("\n    }\n")[0]
        self.assertIn("if (!isAwdl) return kIOReturnUnsupported;", set_hw)
        self.assertIn("if (!addr || !isValidUnicastMac(addr->bytes)) return kIOReturnBadArgument;", set_hw)
        self.assertIn("gAwdlMacChanged", set_hw)

        perf_cmd = eth_cpp.split("SInt32 performCommand(IONetworkController *controller, unsigned long cmd, void *arg0, void *arg1) override {")[1].split("IOReturn newUserClient(")[0]
        self.assertIn("if (isAwdl && cmd == SHENG_SIOCSIFFLAGS)", perf_cmd)
        sioc_flags = perf_cmd.split("if (isAwdl && cmd == SHENG_SIOCSIFFLAGS)")[1].split("if (isAwdl && cmd == SHENG_SIOCSIFLLADDR)")[0]
        self.assertIn("if (rc == 0 && arg1 != nullptr)", sioc_flags)
        self.assertLess(sioc_flags.index("IOEthernetInterface::performCommand(controller, cmd, arg0, arg1);"),
                        sioc_flags.index("sheng_ethernet_awdl_sync_ll6(1);"))
        self.assertIn("if (isAwdl && cmd == SHENG_SIOCSIFLLADDR)", perf_cmd)
        self.assertIn("if (saLen != 6u || !isValidUnicastMac(mac)) return EINVAL;", perf_cmd)
        self.assertIn("sheng_ethernet_awdl_sync_ll6(0);", perf_cmd)

        sync_ll6 = eth_cpp.split("static void runAwdlSyncLl6Once(ShengEthernet *controller, bool ensureIfUp)\n{")[1].split('extern "C" void sheng_ethernet_awdl_post_event')[0]
        self.assertIn("b[1] == 0x80u", sync_ll6)
        self.assertIn("ifnet_get_address_list_family(ifp, &addrs, AF_INET6)", sync_ll6)
        self.assertIn("in6_purgeaddr(addrs[i]);", sync_ll6)
        self.assertIn("ifnet_free_address_list(addrs);", sync_ll6)
        self.assertIn("gAwdlLl6EverAttached", sync_ll6)
        self.assertIn("gAwdlLl6SyncState", sync_ll6)
        self.assertIn("in6_ifattach_aliasreq(ifp, nullptr, nullptr);", sync_ll6)
        self.assertNotIn("IOLock", sync_ll6)
        self.assertNotIn("if (want == cur) return;", sync_ll6)

        # 2. WifiAwdl.cpp source contracts: handler registered, sync_ll6 NEVER called inside onAwdlMacChanged
        #    or sheng_wifi_awdl_radio_power (IOCommandGate re-entrancy guard!), and strictly AFTER unlock on wake/panel/sync
        self.assertIn("sheng_ethernet_awdl_set_mac_handler(onAwdlMacChanged);", awdl_cpp)
        self.assertIn("sheng_ethernet_awdl_set_mac_handler(nullptr);", awdl_cpp)
        on_mac = awdl_cpp.split("void onAwdlMacChanged(const uint8_t mac[6]) {")[1].split("\n}\n")[0]
        self.assertIn("sheng_awdl_handle_mac_changed(gAwdlState, &kAwdlOps, mac);", on_mac)
        self.assertNotIn("sheng_ethernet_awdl_sync_ll6", on_mac)
        radio_pwr = awdl_cpp.split('extern "C" void sheng_wifi_awdl_radio_power(int on)')[1].split("\n}\n")[0]
        self.assertNotIn("sheng_ethernet_awdl_sync_ll6(", radio_pwr)
        panel_pwr = awdl_cpp.split('extern "C" void sheng_wifi_awdl_panel_power(int on)')[1].split("\n}\n")[0]
        self.assertLess(panel_pwr.index("IOLockUnlock(gAwdlLock);"),
                        panel_pwr.index("sheng_ethernet_awdl_sync_ll6(1);"))

        # 3. Verify net-ether-26C5035r.json slot 363 PAC diversity & arm64e IOEthernetController override compilation
        abi_path = Path("/Users/apple/.gemini/antigravity/scratch/upstream/UniXNU-sheng/scripts/net-ether-26C5035r.json")
        if abi_path.is_file():
            import json
            abi = json.loads(abi_path.read_text(encoding="utf-8"))
            self.assertEqual(len(abi["slots"]), 400)
            self.assertEqual(len(abi["interface_slots"]), 346)
            self.assertEqual(abi["slots"][363][1], "0xa34d")

    def test_t_c7c_ll6_reentrancy_boot_plumb_and_coalescing_safety(self) -> None:
        eth_cpp = (ROOT / "package/ShengEthernet.cpp").read_text(encoding="utf-8")
        sync_impl = (
            "static void runAwdlSyncLl6Once(ShengEthernet *controller, bool ensureIfUp)\n{"
            + eth_cpp.split("static void runAwdlSyncLl6Once(ShengEthernet *controller, bool ensureIfUp)\n{")[1]
            .split('extern "C" void sheng_ethernet_awdl_post_event')[0]
        )
        harness = f"""
#include <array>
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <net/if.h>
#include <netinet/in.h>
#include <pthread.h>
#include <sys/socket.h>
#include <thread>
#include <vector>

using errno_t = int;

struct MockIfaddr {{
    uint8_t addr6[16];
    std::atomic<bool> alive{{true}};
}};
struct MockIfnet {{
    std::mutex mu;
    uint16_t flags = IFF_UP;
    uint8_t lladdr[6] = {{0x02, 0x11, 0x22, 0x33, 0x44, 0x55}};
    std::vector<MockIfaddr *> addrs;
}};
using ifnet_t = MockIfnet *;
using ifaddr_t = MockIfaddr *;

struct ShengEthernet {{
    ifnet_t ifp = nullptr;
    volatile uint64_t macPacked = 0;
    ifnet_t bsdIfnet() {{ return ifp; }}
    void copyAddress(uint8_t out[6]) {{
        const uint64_t v = __atomic_load_n(&macPacked, __ATOMIC_ACQUIRE);
        for (int i = 0; i < 6; ++i) out[i] = static_cast<uint8_t>((v >> (i * 8)) & 0xffu);
    }}
    void setMac(const uint8_t m[6]) {{
        uint64_t v = 0;
        for (int i = 0; i < 6; ++i) v |= static_cast<uint64_t>(m[i]) << (i * 8);
        __atomic_store_n(&macPacked, v, __ATOMIC_RELEASE);
    }}
}};

static ShengEthernet *gAwdlController = nullptr;
static volatile uint32_t gAwdlLl6SyncState = 0;
static volatile bool gAwdlLl6EverAttached = false;
static constexpr uint32_t kLl6SyncBusy          = 1u << 0;
static constexpr uint32_t kLl6SyncPending       = 1u << 1;
static constexpr uint32_t kLl6SyncPendingEnsure = 1u << 2;

static bool isValidUnicastMac(const uint8_t m[6]) {{
    if (!m) return false;
    if ((m[0] & 0x01u) != 0u) return false;
    return (m[0] | m[1] | m[2] | m[3] | m[4] | m[5]) != 0u;
}}

/* Non-recursive proto_family_mutex: instant abort on same-thread re-entry (models XNU dlil panic). */
struct NonRecursiveMutex {{
    std::mutex mu;
    std::atomic<bool> held{{false}};
    std::atomic<pthread_t> owner{{nullptr}};
    void lock() {{
        pthread_t self = pthread_self();
        if (held.load(std::memory_order_acquire) && pthread_equal(owner.load(std::memory_order_relaxed), self)) {{
            fprintf(stderr, "FATAL: recursive lock on non-recursive proto_family_mutex!\\n");
            abort();
        }}
        mu.lock();
        owner.store(self, std::memory_order_relaxed);
        held.store(true, std::memory_order_release);
    }}
    void unlock() {{
        held.store(false, std::memory_order_release);
        owner.store(nullptr, std::memory_order_relaxed);
        mu.unlock();
    }}
}};

static NonRecursiveMutex gProtoFamilyMutex;
static std::recursive_mutex gAbbaMutex;
static std::atomic<bool> gUseAbbaMutex{{false}};
static std::atomic<int> gIfattachCalls{{0}};
static std::atomic<int> gPurgeCalls{{0}};
static std::atomic<int> gGetAddrCalls{{0}};
static std::atomic<bool> gInjectReentrantSyncInAttach{{false}};
static std::atomic<bool> gInjectMidFlightRotate{{false}};
static std::atomic<bool> gInjectStorm{{false}};
static std::atomic<bool> gC5ArmPending{{false}};
static std::atomic<int> gC5Signal{{0}};
static uint8_t gRotateTargetMac[6] = {{0}};

extern "C" void sheng_ethernet_awdl_sync_ll6(int ensure_if_up);

static void makeLl6FromMac(const uint8_t mac[6], uint8_t out[16]) {{
    memset(out, 0, 16);
    out[0] = 0xfeu;
    out[1] = 0x80u;
    out[2] = 0x00u;
    out[3] = 0x0eu; /* KAME embedded scope ID */
    out[8] = static_cast<uint8_t>(mac[0] ^ 0x02u);
    out[9] = mac[1];
    out[10] = mac[2];
    out[11] = 0xffu;
    out[12] = 0xfeu;
    out[13] = mac[3];
    out[14] = mac[4];
    out[15] = mac[5];
}}

static uint16_t ifnet_flags(ifnet_t ifp) {{
    std::lock_guard<std::mutex> lk(ifp->mu);
    return ifp->flags;
}}
static errno_t ifnet_lladdr_copy_bytes(ifnet_t ifp, void *lladdr, size_t len) {{
    std::lock_guard<std::mutex> lk(ifp->mu);
    memcpy(lladdr, ifp->lladdr, len < 6 ? len : 6);
    return 0;
}}
static errno_t ifnet_set_lladdr(ifnet_t ifp, const void *lladdr, size_t len) {{
    std::lock_guard<std::mutex> lk(ifp->mu);
    memcpy(ifp->lladdr, lladdr, len < 6 ? len : 6);
    return 0;
}}
static errno_t ifnet_get_address_list_family(ifnet_t ifp, ifaddr_t **addrs, sa_family_t family) {{
    gGetAddrCalls.fetch_add(1, std::memory_order_relaxed);
    if (gInjectStorm.load(std::memory_order_acquire)) {{
        sheng_ethernet_awdl_sync_ll6(1);
    }}
    if (gC5ArmPending.exchange(false, std::memory_order_acq_rel)) {{
        /* Pre-arm kLl6SyncPending while kLl6SyncBusy is active (state = 0b011) and release Thread 2 to race fetch_and. */
        sheng_ethernet_awdl_sync_ll6(0);
        gC5Signal.store(1, std::memory_order_release);
    }}
    if (family != AF_INET6) {{ *addrs = nullptr; return 0; }}
    std::lock_guard<std::mutex> lk(ifp->mu);
    size_t n = 0;
    for (auto *a : ifp->addrs) if (a->alive) ++n;
    auto *arr = static_cast<ifaddr_t *>(calloc(n + 1, sizeof(ifaddr_t)));
    size_t idx = 0;
    for (auto *a : ifp->addrs) if (a->alive) arr[idx++] = a;
    *addrs = arr;
    return 0;
}}
static void ifnet_free_address_list(ifaddr_t *addrs) {{ free(addrs); }}
static errno_t ifaddr_address(ifaddr_t ifa, struct sockaddr *out, uint32_t outlen) {{
    if (outlen < sizeof(struct sockaddr_in6)) return -1;
    auto *s6 = reinterpret_cast<struct sockaddr_in6 *>(out);
    memset(s6, 0, sizeof(*s6));
    s6->sin6_family = AF_INET6;
    memcpy(&s6->sin6_addr, ifa->addr6, 16);
    return 0;
}}
static void in6_purgeaddr(ifaddr_t ifa) {{
    gPurgeCalls.fetch_add(1, std::memory_order_relaxed);
    ifa->alive.store(false, std::memory_order_release);
}}
static errno_t in6_ifattach_aliasreq(ifnet_t ifp, ifnet_t, void *) {{
    gIfattachCalls.fetch_add(1, std::memory_order_relaxed);
    const bool abba = gUseAbbaMutex.load(std::memory_order_acquire);
    if (abba) gAbbaMutex.lock();
    else gProtoFamilyMutex.lock();
    if (gInjectReentrantSyncInAttach.exchange(false, std::memory_order_acq_rel)) {{
        /* Models dlil_handle_proto_attach -> ifnet_ioctl(SIOCSIFFLAGS) re-entering sync_ll6 while proto_family_mutex is held! */
        sheng_ethernet_awdl_sync_ll6(1);
    }}
    uint8_t ll[6];
    {{
        std::lock_guard<std::mutex> lk(ifp->mu);
        memcpy(ll, ifp->lladdr, 6);
        auto *a = new MockIfaddr{{{{0}}, true}};
        makeLl6FromMac(ll, a->addr6);
        ifp->addrs.push_back(a);
    }}
    if (gInjectMidFlightRotate.exchange(false, std::memory_order_acq_rel)) {{
        gAwdlController->setMac(gRotateTargetMac);
        sheng_ethernet_awdl_sync_ll6(0);
    }}
    if (abba) gAbbaMutex.unlock();
    else gProtoFamilyMutex.unlock();
    return 0;
}}

{sync_impl}

static int mockPerformSiocsifflags(ifnet_t ifp, void *arg1) {{
    const int rc = 0;
    if (rc == 0 && arg1 != nullptr) {{
        if (ifp && (ifnet_flags(ifp) & IFF_UP) != 0) {{
            sheng_ethernet_awdl_sync_ll6(1);
        }}
    }}
    return rc;
}}

static std::vector<std::array<uint8_t, 16>> liveLl6(MockIfnet &ifp) {{
    std::lock_guard<std::mutex> lk(ifp.mu);
    std::vector<std::array<uint8_t, 16>> out;
    for (auto *a : ifp.addrs) {{
        if (a->alive) {{
            std::array<uint8_t, 16> v;
            memcpy(v.data(), a->addr6, 16);
            out.push_back(v);
        }}
    }}
    return out;
}}

int main() {{
    MockIfnet ifp;
    ShengEthernet ctrl;
    ctrl.ifp = &ifp;
    gAwdlController = &ctrl;
    const uint8_t m0[6] = {{0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0x00}};
    const uint8_t m1[6] = {{0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0x01}};
    const uint8_t m2[6] = {{0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0x02}};

    /* Case 1 (Boot Panic Regression — Run 53008873046):
     * everAttached == false, 0 IPv6 addrs, IFF_UP == 1 -> SIOCSIFFLAGS(&ifr), panel_power(1), SIOCSIFFLAGS(NULL)
     * MUST perform 0 in6_ifattach_aliasreq calls and NEVER plumb PF_INET6 early. */
    ctrl.setMac(m1);
    ifnet_set_lladdr(&ifp, m1, 6);
    int dummyIfr = 1;
    assert(mockPerformSiocsifflags(&ifp, &dummyIfr) == 0);
    sheng_ethernet_awdl_sync_ll6(1);
    assert(mockPerformSiocsifflags(&ifp, nullptr) == 0);
    assert(gIfattachCalls.load() == 0);
    assert(!__atomic_load_n(&gAwdlLl6EverAttached, __ATOMIC_ACQUIRE));
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);

    /* Case 2 (Same-Thread Recursive proto_plumb -> dlil_handle_proto_attach -> sync_ll6 Re-Entrancy):
     * Seed stale fe80::<EUI64(m0)> so sync_ll6 purges m0 and invokes in6_ifattach_aliasreq,
     * which holds non-recursive proto_family_mutex and recursively calls sync_ll6(1) before installing m1. */
    auto *stale = new MockIfaddr{{{{0}}, true}};
    makeLl6FromMac(m0, stale->addr6);
    ifp.addrs.push_back(stale);
    gGetAddrCalls.store(0);
    gIfattachCalls.store(0);
    gInjectReentrantSyncInAttach.store(true);
    sheng_ethernet_awdl_sync_ll6(1);
    assert(gIfattachCalls.load() == 1);     /* zero recursion into in6_ifattach_aliasreq */
    assert(gGetAddrCalls.load() == 2);      /* pass 1 attached m1; coalesced pass 2 verified m1 */
    assert(__atomic_load_n(&gAwdlLl6EverAttached, __ATOMIC_ACQUIRE));
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);
    auto v2 = liveLl6(ifp);
    assert(v2.size() == 1);
    uint8_t expectM1[16];
    makeLl6FromMac(m1, expectM1);
    assert(memcmp(v2[0].data() + 8, expectM1 + 8, 8) == 0);

    /* Case 3a (Post-Attach Strip Self-Heal): once everAttached == true, stripping all fe80:: and calling sync_ll6(1) restores m1. */
    for (auto *a : ifp.addrs) a->alive = false;
    gIfattachCalls.store(0);
    sheng_ethernet_awdl_sync_ll6(1);
    assert(gIfattachCalls.load() == 1);
    auto v3a = liveLl6(ifp);
    assert(v3a.size() == 1 && memcmp(v3a[0].data() + 8, expectM1 + 8, 8) == 0);

    /* Case 3b (Mid-Flight SIOCSIFLLADDR MAC Rotation Coalescing):
     * Start from stale m0 -> sync m1 -> mid-flight inside attach(m1), rotate MAC to m2 and call sync_ll6(0).
     * Coalesced pass must purge m1 and finish at exact fe80::<EUI64(m2)>. */
    for (auto *a : ifp.addrs) a->alive = false;
    auto *stale3b = new MockIfaddr{{{{0}}, true}};
    makeLl6FromMac(m0, stale3b->addr6);
    ifp.addrs.push_back(stale3b);
    ctrl.setMac(m1);
    memcpy(gRotateTargetMac, m2, 6);
    gInjectMidFlightRotate.store(true);
    sheng_ethernet_awdl_sync_ll6(0);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);
    auto v3b = liveLl6(ifp);
    assert(v3b.size() == 1);
    uint8_t expectM2[16];
    makeLl6FromMac(m2, expectM2);
    assert(memcmp(v3b[0].data() + 8, expectM2 + 8, 8) == 0);

    /* Case 4 (2-Thread AB-BA Stress): 5,000 iterations of Thread A (sync_ll6 -> proto_family_mutex)
     * racing Thread B (proto_family_mutex -> sync_ll6). Must complete with zero deadlocks and syncState == 0. */
    gUseAbbaMutex.store(true, std::memory_order_release);
    std::thread tA([&]() {{
        for (int i = 0; i < 5000; ++i) {{
            if ((i & 3) == 0) {{
                std::lock_guard<std::mutex> lk(ifp.mu);
                for (auto *a : ifp.addrs) a->alive.store(false, std::memory_order_release);
            }}
            sheng_ethernet_awdl_sync_ll6(1);
        }}
    }});
    std::thread tB([&]() {{
        for (int i = 0; i < 5000; ++i) {{
            gAbbaMutex.lock();
            sheng_ethernet_awdl_sync_ll6(1);
            gAbbaMutex.unlock();
        }}
    }});
    tA.join();
    tB.join();
    gUseAbbaMutex.store(false, std::memory_order_release);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);

    /* Case 5 (AT-3 Concurrent Pending-already-set MAC rotation across fetch_and):
     * 10,000 iterations where Thread 1 has kLl6SyncBusy|kLl6SyncPending already set and Thread 2
     * writes macPacked = m2 (release) + calls sync_ll6(0) (casal) racing Thread 1's fetch_and (ldclral).
     * Must record ZERO lost MAC rotations and finish at fe80::<EUI64(m2)> with syncState == 0. */
    std::atomic<bool> c5Stop{{false}};
    std::atomic<int> c5IterDone{{0}};
    std::thread tC5([&]() {{
        int done = 0;
        while (!c5Stop.load(std::memory_order_acquire)) {{
            if (gC5Signal.exchange(0, std::memory_order_acq_rel) == 1) {{
                ctrl.setMac(m2);
                sheng_ethernet_awdl_sync_ll6(0);
                c5IterDone.store(++done, std::memory_order_release);
            }}
        }}
    }});
    for (int it = 1; it <= 10000; ++it) {{
        for (auto *a : ifp.addrs) delete a;
        ifp.addrs.clear();
        auto *a1 = new MockIfaddr{{{{0}}, true}};
        makeLl6FromMac(m1, a1->addr6);
        ifp.addrs.push_back(a1);
        ctrl.setMac(m1);
        ifnet_set_lladdr(&ifp, m1, 6);
        gC5ArmPending.store(true, std::memory_order_release);
        sheng_ethernet_awdl_sync_ll6(0);
        while (c5IterDone.load(std::memory_order_acquire) < it) {{}}
        assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);
        auto v5 = liveLl6(ifp);
        assert(v5.size() == 1);
        assert(memcmp(v5[0].data() + 8, expectM2 + 8, 8) == 0);
    }}
    c5Stop.store(true, std::memory_order_release);
    tC5.join();

    /* Case 6 (AT-1 Early-return & 4-pass storm-cap non-wedge invariants):
     * Verify !ifp, all-zero MAC, multicast MAC, and continuous re-entry storm (> 4 passes)
     * all exit cleanly with syncState == 0u, storm caps at 4 passes, and subsequent valid sync succeeds. */
    ctrl.ifp = nullptr;
    sheng_ethernet_awdl_sync_ll6(1);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);
    ctrl.ifp = &ifp;

    const uint8_t zeroMac[6] = {{0, 0, 0, 0, 0, 0}};
    const uint8_t mcastMac[6] = {{0x01, 0xaa, 0xbb, 0xcc, 0xdd, 0xee}};
    ctrl.setMac(zeroMac);
    sheng_ethernet_awdl_sync_ll6(1);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);
    ctrl.setMac(mcastMac);
    sheng_ethernet_awdl_sync_ll6(1);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);

    ctrl.setMac(m1);
    gGetAddrCalls.store(0, std::memory_order_relaxed);
    gInjectStorm.store(true, std::memory_order_release);
    sheng_ethernet_awdl_sync_ll6(1);
    gInjectStorm.store(false, std::memory_order_release);
    assert(gGetAddrCalls.load(std::memory_order_relaxed) == 4);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);

    /* Post-storm valid sync must still work cleanly (proves non-wedge). */
    ctrl.setMac(m2);
    sheng_ethernet_awdl_sync_ll6(1);
    assert(__atomic_load_n(&gAwdlLl6SyncState, __ATOMIC_ACQUIRE) == 0u);
    auto v6 = liveLl6(ifp);
    assert(v6.size() == 1 && memcmp(v6[0].data() + 8, expectM2 + 8, 8) == 0);

    for (auto *a : ifp.addrs) delete a;
    puts("T_C7C_LL6_SAFETY_PASS");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t_c7c_ll6.cpp"
            exe = Path(td) / "t_c7c_ll6"
            src.write_text(harness, encoding="utf-8")
            comp = subprocess.run(
                [
                    "clang++",
                    "-std=c++17",
                    "-O1",
                    "-g",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fsanitize=address,undefined",
                    "-pthread",
                    str(src),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(comp.returncode, 0, f"compile failed:\n{comp.stderr}")
            res = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"run failed:\n{res.stdout}\n{res.stderr}")
            self.assertIn("T_C7C_LL6_SAFETY_PASS", res.stdout)

    def test_t_c7b_selfhosted_workflow_macos26_dual_runner_contract(self) -> None:
        wf_path = ROOT / ".github/workflows/build-yudi-selfhosted.yml"
        wf = wf_path.read_text(encoding="utf-8")

        # 1. Valid YAML (parse via PyYAML if installed, else Ruby stdlib YAML) + header / runner / concurrency / timeout
        try:
            import yaml  # type: ignore
            doc = yaml.safe_load(wf)
            on_cfg = doc.get("on") if "on" in doc else doc.get(True)
            runner_in = on_cfg["workflow_dispatch"]["inputs"]["runner"]
            self.assertEqual(runner_in["options"], ["self-hosted", "macos-26"])
            self.assertEqual(runner_in["default"], "self-hosted")
            self.assertIn("inputs.runner || 'self-hosted'", doc["concurrency"]["group"])
            job = doc["jobs"]["xnu-build-selfhosted"]
            self.assertIn("inputs.runner || 'self-hosted'", job["runs-on"])
            self.assertGreaterEqual(int(job["timeout-minutes"]), 300)
        except ModuleNotFoundError:
            res = subprocess.run(
                ["ruby", "-ryaml", "-e", "YAML.load_file(ARGV[0])", str(wf_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, f"YAML parse failed: {res.stderr}")
            self.assertIn("options:\n          - self-hosted\n          - macos-26", wf)
            self.assertIn("default: self-hosted", wf)
            self.assertIn("group: yudi-selfhosted-xnu-${{ inputs.runner || 'self-hosted' }}", wf)
            self.assertIn("runs-on: ${{ inputs.runner || 'self-hosted' }}", wf)
            self.assertIn("timeout-minutes: 300", wf)

        # 2. Homebrew keg-only symlinks (NO $BREW_LLVM/bin in PATH, NO clang/clang++ symlink, Apple clang guard)
        brew_sec = wf.split('if command -v brew >/dev/null 2>&1 && [ "$(command -v brew)" != "$TOOLS/bin/brew" ]; then')[1].split("\n          else\n")[0]
        self.assertIn("llvm-objcopy", brew_sec)
        self.assertIn("llvm-nm", brew_sec)
        self.assertIn("ld.lld", brew_sec)
        self.assertIn('"$TOOLS/bin/$t"', brew_sec)
        self.assertNotIn('PATH="$BREW_LLVM/bin', brew_sec)
        self.assertNotIn('"$BREW_LLVM/bin" >> "$GITHUB_PATH"', brew_sec)
        self.assertNotIn("clang++", brew_sec)
        self.assertNotIn("ln -sf \"$BREW_LLVM/bin/clang\"", brew_sec)
        self.assertIn('case "$(command -v clang)" in', wf)
        self.assertIn("FATAL: non-Apple clang shadowed Xcode clang", wf)
        verify_sec = wf.split('echo "=== VERIFIED TOOLCHAIN ==="')[1].split("- name: Sync repositories")[0]
        self.assertIn("hash -r\n          echo \"=== VERIFIED TOOLCHAIN ===\"", wf)
        self.assertIn('if command -v brew >/dev/null 2>&1 && [ "$(command -v brew)" != "$TOOLS/bin/brew" ]; then\n            ld.lld --version | head -n 1\n          elif command -v ld.lld >/dev/null 2>&1; then\n            ld.lld --version | head -n 1\n          fi', verify_sec)
        self.assertNotIn("\n          ld.lld --version | head -n 1\n", verify_sec)

        # 3. Direct-first ordering on RUNNER_MODE != "self-hosted" (no CN insteadOf hijack)
        self.assertIn('if [ "$RUNNER_MODE" = "self-hosted" ]; then', wf)
        self.assertIn("skipping scutil proxy & CN mirror probing; using direct GitHub.", wf)
        git_retry_sec = wf.split("git_retry() {")[1].split("\n          }\n")[0]
        self.assertIn('if [ "$RUNNER_MODE" != "self-hosted" ]; then', git_retry_sec)
        self.assertIn("retrying direct github.com", git_retry_sec)
        linux_sec = wf.split("if [ ! -d linux-ath11k/.git ]; then")[1].split("if [ ! -f linux-ath11k/drivers")[0]
        self.assertLess(
            linux_sec.index('if [ "$RUNNER_MODE" != "self-hosted" ]; then'),
            linux_sec.index("https://github.com/torvalds/linux.git"),
        )
        self.assertIn('ASSET_MIRRORS=("" "https://gh-proxy.org/" "https://ghfast.top/" "https://hk.gh-proxy.com/")', wf)
        fetch_sec = wf.split("FETCH_OK=0")[1].split('for gp in "${FETCH_MIRRORS[@]}"; do')[0]
        self.assertIn('if [ "$RUNNER_MODE" != "self-hosted" ]; then', fetch_sec)
        self.assertLess(fetch_sec.index('"https://github.com/"'), fetch_sec.index('"https://hk.gh-proxy.com/https://github.com/"'))

        # 4. Post-clone actions/cache/restore@v4 & save@v4 gated on macos-26 && !clean_build, ZERO driver archives cached
        sync_idx = wf.index("- name: Sync repositories into persistent NVMe workspace")
        key_idx = wf.index("- name: Compute macos-26 XNU cache key")
        restore_idx = wf.index("- name: Restore feeds and XNU build cache (macos-26)")
        test_idx = wf.index("- name: Run unit tests and preflight red-line audit")
        save_idx = wf.index("- name: Save feeds and XNU build cache (macos-26)")
        self.assertLess(sync_idx, key_idx)
        self.assertLess(key_idx, restore_idx)
        self.assertLess(restore_idx, test_idx)
        self.assertLess(test_idx, save_idx)
        self.assertEqual(wf.count("uses: actions/cache/restore@v4"), 1)
        self.assertEqual(wf.count("uses: actions/cache/save@v4"), 1)
        restore_blk = wf[restore_idx:test_idx]
        save_blk = wf[save_idx:]
        for blk in (restore_blk, save_blk):
            self.assertIn("inputs.runner == 'macos-26' && !inputs.clean_build && inputs.extra_tag != 'turnip-bundle-only'", blk)
            self.assertIn("-${{ github.run_id }}-${{ github.run_attempt }}", blk)
            self.assertIn("~/yudi-ci-ws/UniXNU/out/feeds", blk)
            self.assertIn("tree/build/xnu", blk)
            for forbidden in ("native-legacy-display", "adreno740", "build-ath11k", "armdt-platform"):
                self.assertNotIn(forbidden, blk)

    def test_t_c7d_discovery_sweep_phase_lock_immunity_and_sta_social_priority(self) -> None:
        body = r"""
static void drive_one_roc(uint64_t step_gap_ms, uint32_t *out_freq, int *out_dur, int poll_during_gap) {
    int before = g_roc_calls;
    if (poll_during_gap && step_gap_ms > 960u) {
        /* Poll 50 times strictly inside the 960 ms min_gap wait: MUST NOT advance disc_sweep_idx! */
        uint64_t start = g_now_ms;
        for (int p = 1; p <= 50; p++) {
            g_now_ms = start + (uint64_t)(955u * (uint64_t)p / 50u);
            yudi_awdl_step();
            assert(g_roc_calls == before);
        }
        g_now_ms = start + step_gap_ms;
    } else {
        g_now_ms += step_gap_ms;
    }
    yudi_awdl_step();
    assert(g_roc_calls == before + 1);
    *out_freq = g_last_roc_freq;
    *out_dur = g_last_roc_dur;
    yudi_awdl_roc_ready();
    g_now_ms += (uint64_t)g_last_roc_dur;
    yudi_awdl_roc_expired();
}

int main(void) {
    const uint8_t macA[6] = { 0x02, 0x7d, 0x01, 0x02, 0x03, 0x04 };
    const uint8_t macB[6] = { 0x02, 0x7d, 0x01, 0x02, 0x03, 0x05 };
    const uint8_t peer_mac[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0x7d };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);

    /* Case 1: All 16 AW starting phases under exact 4-slot boost (262 ms) & 16-slot sta_busy (1048 ms) harmonic cadences */
    memcpy(g_mock_cc, "US", 3);
    g_sta_state = NW_STA_UP;
    g_sta_home_freq = 5745u;
    nw_wifi_stats.frames = 100u;
    /* Allocate runtime and latch sta_frames_init baseline before the 16-phase sweep */
    assert(nw_wifi_awdl_configure(1, 1u, macA) == 0);
    assert(nw_wifi_awdl_configure(0, 0u, macA) == 0);
    yudi_awdl_step();

    for (unsigned phase = 0u; phase < 16u; phase++) {
        g_now_ms = 50000ULL + (uint64_t)phase * 66ULL + (uint64_t)phase * 20000ULL;
        assert(nw_wifi_awdl_configure(0, 0u, macA) == 0);
        yudi_awdl_step();
        assert(nw_wifi_awdl_configure(1, 1u, (phase & 1u) ? macB : macA) == 0);
        /* Keep sta_busy active (>40 frames delta) */
        nw_wifi_stats.frames += 60u;

        /* Boost cadence (~4 slots = 262 ms period): ROC #1 = 5745, #2 = 5220, #3 = 2437 */
        uint32_t f1 = 0, f2 = 0, f3 = 0;
        int d1 = 0, d2 = 0, d3 = 0;
        drive_one_roc(0u, &f1, &d1, 0);
        nw_wifi_stats.frames += 60u;
        drive_one_roc(226u, &f2, &d2, 0);
        nw_wifi_stats.frames += 60u;
        drive_one_roc(226u, &f3, &d3, 0);
        assert(f1 == 5745u && f2 == 5220u && f3 == 2437u);
        assert(d1 == 36 && d2 == 36 && d3 == 36);

        /* Post-boost 16-slot sta_busy harmonic cadence (960 ms gap + 36 ms dwell, with 50 polls during min_gap!) */
        g_now_ms += 4000ULL; /* exit 3000 ms discovery boost */
        nw_wifi_stats.frames += 60u;
        drive_one_roc(0u, &f1, &d1, 0);
        nw_wifi_stats.frames += 60u;
        drive_one_roc(1012u, &f2, &d2, 1);
        nw_wifi_stats.frames += 60u;
        drive_one_roc(1012u, &f3, &d3, 1);
        assert(f1 == 5745u && f2 == 5220u && f3 == 2437u);
        assert(d1 == 36 && d2 == 36 && d3 == 36);
    }

    /* Multicast mDNS TX queued (tx_queued=1) while peer_count==0 & sta_busy=1 MUST keep 36 ms discovery dwell & sweep all 3! */
    g_now_ms += 10000ULL;
    assert(nw_wifi_awdl_configure(0, 0u, macA) == 0);
    yudi_awdl_step();
    assert(nw_wifi_awdl_configure(1, 1u, macA) == 0);
    nw_wifi_stats.frames += 60u;
    uint8_t mdns_eth[64];
    memset(mdns_eth, 0, sizeof mdns_eth);
    mdns_eth[0] = 0x33; mdns_eth[1] = 0x33; mdns_eth[2] = 0x00; mdns_eth[3] = 0x00; mdns_eth[4] = 0x00; mdns_eth[5] = 0xfb;
    memcpy(mdns_eth + 6, macA, 6);
    mdns_eth[12] = 0x86; mdns_eth[13] = 0xdd;
    assert(nw_wifi_awdl_tx(mdns_eth, sizeof mdns_eth) == 0);
    uint32_t mf1 = 0, mf2 = 0, mf3 = 0;
    int md1 = 0, md2 = 0, md3 = 0;
    drive_one_roc(0u, &mf1, &md1, 0);
    assert(nw_wifi_awdl_tx(mdns_eth, sizeof mdns_eth) == 0);
    nw_wifi_stats.frames += 60u;
    drive_one_roc(100u, &mf2, &md2, 0);
    assert(nw_wifi_awdl_tx(mdns_eth, sizeof mdns_eth) == 0);
    nw_wifi_stats.frames += 60u;
    drive_one_roc(100u, &mf3, &md3, 0);
    assert(mf1 == 5745u && mf2 == 5220u && mf3 == 2437u);
    assert(md1 == 36 && md2 == 36 && md3 == 36);

    /* Case 2: Regulatory & non-social en0 isolation (negative tests) */
    /* 2a. cc="CN" with en0 on Ch 44 (5220) -> strictly [5745, 2437], NEVER 5220 */
    g_now_ms += 10000ULL;
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_UP;
    g_sta_home_freq = 5220u;
    assert(nw_wifi_awdl_configure(0, 0u, macA) == 0);
    yudi_awdl_step();
    assert(nw_wifi_awdl_configure(1, 1u, macA) == 0);
    uint32_t cf1 = 0, cf2 = 0, cf3 = 0;
    int cd1 = 0, cd2 = 0, cd3 = 0;
    drive_one_roc(0u, &cf1, &cd1, 0);
    drive_one_roc(1000u, &cf2, &cd2, 0);
    drive_one_roc(1000u, &cf3, &cd3, 0);
    assert(cf1 == 5745u && cf2 == 2437u && cf3 == 5745u);

    /* 2b. cc="DE" (EU) with en0 on Ch 149 (5745) -> strictly [5220, 2437], NEVER 5745 */
    g_now_ms += 10000ULL;
    memcpy(g_mock_cc, "DE", 3);
    g_sta_home_freq = 5745u;
    drive_one_roc(1000u, &cf1, &cd1, 0);
    drive_one_roc(1000u, &cf2, &cd2, 0);
    drive_one_roc(1000u, &cf3, &cd3, 0);
    assert(cf1 == 5220u && cf2 == 2437u && cf3 == 5220u);

    /* 2c. cc="US" with non-social en0 on Ch 36 (5180) -> [5220, 5745, 2437], NEVER 5180 */
    g_now_ms += 10000ULL;
    memcpy(g_mock_cc, "US", 3);
    g_sta_home_freq = 5180u;
    drive_one_roc(1000u, &cf1, &cd1, 0);
    drive_one_roc(1000u, &cf2, &cd2, 0);
    drive_one_roc(1000u, &cf3, &cd3, 0);
    assert(cf1 == 5220u && cf2 == 5745u && cf3 == 2437u);

    /* 2d. Standalone (NW_STA_IDLE) on cc="US" -> [5220, 5745, 2437] */
    g_now_ms += 10000ULL;
    g_sta_state = NW_STA_IDLE;
    g_sta_home_freq = 5745u;
    assert(nw_wifi_awdl_configure(0, 0u, macA) == 0);
    yudi_awdl_step();
    assert(nw_wifi_awdl_configure(1, 1u, macA) == 0);
    drive_one_roc(0u, &cf1, &cd1, 0);
    drive_one_roc(100u, &cf2, &cd2, 0);
    drive_one_roc(100u, &cf3, &cd3, 0);
    assert(cf1 == 5220u && cf2 == 5745u && cf3 == 2437u);

    /* 2e. WifiAwdlCore.h COUNTRY_CODE("US") pattern via nw_wifi_awdl_set_chanseq (custom_chanseq=true) + en0=5745 */
    g_now_ms += 10000ULL;
    g_sta_state = NW_STA_UP;
    g_sta_home_freq = 5745u;
    const uint16_t us_core_seq[16] = { 5220, 0, 5745, 0, 0, 0, 0, 0, 2437, 0, 5745, 0, 0, 0, 0, 0 };
    assert(nw_wifi_awdl_set_chanseq(us_core_seq, 16u) == 0);
    drive_one_roc(1000u, &cf1, &cd1, 0);
    drive_one_roc(1000u, &cf2, &cd2, 0);
    drive_one_roc(1000u, &cf3, &cd3, 0);
    assert(cf1 == 5745u && cf2 == 5220u && cf3 == 2437u);

    /* Case 3: Explicit custom_chanseq whitelist, ROC failure non-livelock, and peer-expiry reset */
    /* 3a. 1-channel custom_chanseq (all 2437) with en0=5745 -> strictly [2437] */
    uint16_t only_ch6[16];
    for (int i = 0; i < 16; i++) only_ch6[i] = 2437u;
    assert(nw_wifi_awdl_set_chanseq(only_ch6, 16u) == 0);
    drive_one_roc(1000u, &cf1, &cd1, 0);
    drive_one_roc(1000u, &cf2, &cd2, 0);
    assert(cf1 == 2437u && cf2 == 2437u);

    /* 3b. 2-channel custom_chanseq ({5180, 2437}) with en0=5745 -> strictly [5180, 2437], zero 5745 leak */
    uint16_t two_ch[16] = { 5180, 0, 2437, 0, 5180, 0, 2437, 0, 5180, 0, 2437, 0, 5180, 0, 2437, 0 };
    assert(nw_wifi_awdl_set_chanseq(two_ch, 16u) == 0);
    drive_one_roc(1000u, &cf1, &cd1, 0);
    drive_one_roc(1000u, &cf2, &cd2, 0);
    drive_one_roc(1000u, &cf3, &cd3, 0);
    assert(cf1 == 5180u && cf2 == 2437u && cf3 == 5180u);

    /* 3c. Transient remain_on_channel failure (-EINVAL) on cands[0] (5745) -> next ROC advances to cands[1] (5220) */
    assert(nw_wifi_awdl_set_chanseq(us_core_seq, 16u) == 0);
    g_mock_roc_fail_once_freq = 5745u;
    int rocs_before_err = g_roc_calls;
    g_now_ms += 1000u;
    yudi_awdl_step();
    assert(g_roc_calls == rocs_before_err && g_mock_roc_fail_once_freq == 0u);
    drive_one_roc(1000u, &cf1, &cd1, 0);
    assert(cf1 == 5220u);

    /* 3d. Ingest Ch 149 Apple Master PSF (peer_count 0 -> 1), verify synced AW slot tracking, then expire peer (1 -> 0)
     * while disc_sweep_idx != 0 -> first post-expiry recovery ROC probes 5745u! */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1u, sizeof(*peer));
    assert(peer != NULL);
    nw_awdl_proto_init(peer, peer_mac, g_now_ms);
    nw_awdl_proto_set_country(peer, "US");
    peer->election.self_metric = 120u;
    peer->election.master_metric = 120u;
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[512];
    size_t psf_len = 0u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms, psf, sizeof psf, &psf_len) == 0 && psf_len > 24u);
    /* Inject PSF so mgmt_rx ingests it */
    yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45);
    g_now_ms += 10u;
    yudi_awdl_step();
    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    assert(st.peer_count == 1u);
    /* Cancel any active ROC and expire peer (+5500 ms -> peer_count 1 -> 0) */
    if (g_roc_calls > 0) {
        yudi_awdl_roc_expired();
    }
    g_now_ms += 5500ULL;
    yudi_awdl_step();
    nw_wifi_awdl_status_get(&st);
    assert(st.peer_count == 0u);
    /* First post-expiry recovery ROC MUST start at cands[0] == 5745u (disc_sweep_idx reset to 0) */
    if (g_last_roc_freq != 5745u) {
        /* If step above already started a ROC on expiry, it must have been 5745u */
        assert(g_last_roc_freq == 5745u);
    }
    yudi_awdl_roc_expired();
    drive_one_roc(1000u, &cf2, &cd2, 0);
    assert(cf2 == 5220u);

    free(peer);
    puts("T_C7D_DISCOVERY_SWEEP_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c7d_disc_sweep")
        self.assertIn("T_C7D_DISCOVERY_SWEEP_PASS", out)

    def test_t_c8_ath11k_post_up_ampdu_tdls_open_enc_and_hw_csum_patches(self) -> None:
        ref_dir, err = resolve_linux_ath11k_ref()
        if err:
            self.fail(err)
        if not ref_dir:
            self.skipTest("linux ath11k reference source not present")

        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", ROOT / "scripts/build-yudi-ath11k.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 1. dp_tx.c: explicit HAL_ENCRYPT_TYPE_OPEN on ATH11K_SKB_AWDL_DP (NATIVE_WIFI)
        dp_tx = mod.patch_ath11k_dp_tx((ref_dir / "dp_tx.c").read_text(encoding="utf-8"))
        self.assertIn("} else if (skb_cb->flags & ATH11K_SKB_AWDL_DP) {\n\t\tti.encrypt_type = HAL_ENCRYPT_TYPE_OPEN;\n\t}", dp_tx)

        # 2. mac.c: TDLS clean set_state + responder/qos peer_update + custom aggr + post-up helper + LIFO symmetry
        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))
        tdls_st = mac_c.split("static int yudi_ath11k_wmi_tdls_set_state(")[1].split("struct yudi_wmi_vdev_set_custom_aggr_size_cmd")[0]
        self.assertNotIn("tdls_puapsd_mask", tdls_st)
        self.assertNotIn("tx_teardown_threshold", tdls_st)
        self.assertIn("dev_kfree_skb(skb);", tdls_st)

        aggr_fn = mac_c.split("static int yudi_ath11k_wmi_vdev_set_custom_aggr_size(")[1].split("static int yudi_ath11k_wmi_tdls_peer_update(")[0]
        self.assertIn("WMI_TAG_VDEV_SET_CUSTOM_AGGR_SIZE_CMD", aggr_fn)
        self.assertIn("WMI_VDEV_SET_CUSTOM_AGGR_SIZE_CMDID", aggr_fn)
        self.assertIn("dev_kfree_skb(skb);", aggr_fn)

        tdls_up = mac_c.split("static int yudi_ath11k_wmi_tdls_peer_update(")[1].split("static void yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(")[0]
        self.assertIn("cap->peer_qos = 1u;", tdls_up)
        self.assertIn("cap->is_peer_responder = 1u;", tdls_up)

        assoc_fn = mac_c.split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[1].split("static bool yudi_ath11k_awdl_80mhz_valid(")[0]
        self.assertIn("arg->peer_ht_caps = (band == NL80211_BAND_5GHZ) ? peer_ht : (peer_ht & ~0x0842u);", assoc_fn)
        self.assertIn("if (do_authorize && (yudi_awdl_hwdp_rxcfg() & 0x100000))", assoc_fn)
        self.assertIn("WMI_PEER_AMPDU, 64", assoc_fn)

        post_up = mac_c.split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        for tok in (
            "WMI_PEER_AUTHORIZE, 1",
            "WMI_STA_PS_MODE_DISABLED",
            "WMI_VDEV_PARAM_EARLY_RX_ADJUST_ENABLE, 0",
            "WMI_VDEV_PARAM_STA_QUICKKICKOUT, 0",
            "WMI_VDEV_PARAM_IS_POWER_COLLAPSE_ALLOWED, 0",
            "WMI_VDEV_PARAM_IS_AWAKE_ON_TXRX_ENABLED, 1",
            "WMI_VDEV_PARAM_BMISS_COUNT_MAX, 255",
            "WMI_VDEV_PARAM_BMISS_FIRST_BCNT, 255",
            "WMI_VDEV_PARAM_BMISS_FINAL_BCNT, 255",
            "yudi_ath11k_wmi_tdls_set_state(ar, vdev_id, tdls_state)",
            "WMI_PDEV_PARAM_DYNAMIC_BW, 1",
            "WMI_VDEV_PARAM_BA_MODE",
            "WMI_BA_MODE_BUFFER_SIZE_256",
            "WMI_VDEV_PARAM_AMPDU_PER_AC, 0xFu",
            "yudi_ath11k_wmi_vdev_set_custom_aggr_size(ar, vdev_id, 64u, 64u, 0u)",
        ):
            self.assertIn(tok, post_up)

        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        self.assertEqual(sync_fn.count("yudi_ath11k_awdl_dp_apply_post_up_locked(ar, dp, rxcfg);"), 1)
        del_peers = mac_c.split("static void yudi_ath11k_awdl_dp_delete_unicast_peers_locked(")[1].split("static void yudi_ath11k_awdl_dp_delete_anchor_peer_locked(")[0]
        self.assertIn("if (dp->is_up && dp->tdls_vdev_enabled)", del_peers)
        self.assertIn("yudi_ath11k_wmi_tdls_set_state(ar, dp->vdev_id, 0 /* DISABLE */);", del_peers)

        # 3. dp_rx.c: hardware IPv6 TCP/UDP checksum verifier OR'd into path_tag bit 0x100
        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))
        csum_fn = dp_rx.split("static inline bool yudi_ath11k_rx_ipv6_l4_csum_ok(")[1].split("static enum yudi_awdl_verdict yudi_ath11k_rx_msdu(")[0]
        for tok in (
            "RX_MSDU_START_INFO2_IPV6",
            "RX_MSDU_START_INFO2_IP_FIXED_HDR_VALID",
            "RX_MSDU_START_INFO2_IP_TCP_UDP_HDR_VALID",
            "RX_MSDU_START_INFO2_TCP | RX_MSDU_START_INFO2_UDP",
            "RX_MSDU_START_INFO2_IP_FRAG",
            "RX_ATTENTION_INFO1_IP_CKSUM_FAIL",
            "RX_ATTENTION_INFO1_TCP_UDP_CKSUM_FAIL",
        ):
            self.assertIn(tok, csum_fn)
        self.assertIn("yudi_ath11k_rx_ipv6_l4_csum_ok(ab, first, last) ? 0x100 : 0", dp_rx)
        self.assertIn("yudi_ath11k_rx_ipv6_l4_csum_ok(ar->ab, y_rx_desc, y_rx_desc)) ? 0x100 : 0", dp_rx)

        # 4. WifiAwdl.cpp: direct RX csum hook + lockless gAwdlRxSpare
        awdl_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")
        self.assertIn("nw_wifi_awdl_set_rx_csum_hook(onAwdlRxCsum);", awdl_cpp)
        self.assertIn("nw_wifi_awdl_set_rx_csum_hook(nullptr);", awdl_cpp)
        rx_fn = awdl_cpp.split("void onAwdlRxCsum(const uint8_t *eth, size_t len, int hw_csum_ok) {")[1].split("void onAwdlRx(")[0]
        self.assertIn("const size_t minL4 = (eth[20] == 6u) ? 20u : 8u;", rx_fn)
        self.assertIn("const size_t ip6Plen = (static_cast<size_t>(eth[18]) << 8) | eth[19];", rx_fn)
        self.assertIn("if (ip6Plen >= minL4 && len == 14u + 40u + ip6Plen)", rx_fn)
        self.assertIn("mbuf_set_csum_performed(m, MBUF_CSUM_DID_DATA | MBUF_CSUM_PSEUDO_HDR, 0xffffu);", rx_fn)
        spare_blk = rx_fn.split("mbuf_pkthdr_setlen(m, len);")[0]
        self.assertNotIn("IOLockLock(gAwdlRxLock)", spare_blk)

    def test_t_c8_direct_rx_fastpath_csum_and_ba_rxf_window(self) -> None:
        body = r"""
extern int yudi_awdl_dp_rx_eth_hook(const uint8_t *eth, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag);
static int g_c8_sync = 0, g_c8_ensure = 0, g_c8_tx_data = 0, g_c8_addba_tx = 0;
static int g_c8_rx_cb = 0, g_c8_rx_csum_ok = 0, g_c8_rx_flush = 0;
static size_t g_c8_last_rx_len = 0;
static uint8_t g_c8_last_rx_et0 = 0, g_c8_last_rx_et1 = 0;

static int c8_sync(void *ctx, const uint8_t self_mac[6], uint32_t freq, uint8_t bw) {
    (void)ctx; (void)self_mac; (void)freq; (void)bw;
    g_c8_sync++;
    return 0;
}
static int c8_ensure(void *ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)ctx; (void)peer_mac; (void)is_vht80; (void)max_nss;
    g_c8_ensure++;
    return 0;
}
static int c8_tx_data(void *ctx, const uint8_t *f, size_t len, uint8_t tid, int raw) {
    (void)ctx; (void)f; (void)len; (void)tid; (void)raw;
    g_c8_tx_data++;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int c8_tx_mgmt(void *ctx, const uint8_t *f, size_t len, int no_ack) {
    (void)ctx; (void)no_ack;
    if (len >= 26 && (f[0] & 0xfcu) == 0xd0u && f[24] == 3u && f[25] == 0u) g_c8_addba_tx++;
    return 0;
}
static void c8_teardown(void *ctx) { (void)ctx; }
static const struct yudi_awdl_hw_dp_ops g_c8_ops = {
    c8_sync, c8_ensure, NULL, NULL, c8_tx_data, c8_tx_mgmt, c8_teardown
};

static void c8_on_rx_csum(const uint8_t *eth, size_t len, int hw_csum_ok) {
    g_c8_rx_cb++;
    if (hw_csum_ok) g_c8_rx_csum_ok++;
    g_c8_last_rx_len = len;
    if (eth && len >= 14u) {
        g_c8_last_rx_et0 = eth[12];
        g_c8_last_rx_et1 = eth[13];
    }
}
static void c8_on_rx_flush(void) { g_c8_rx_flush++; }

static size_t build_dot11_qos_ipv6(uint8_t *out, const uint8_t da[6], const uint8_t sa[6], uint16_t seq, uint8_t tag) {
    static const uint8_t llc[8] = { 0xaa, 0xaa, 0x03, 0x00, 0x00, 0x00, 0x86, 0xdd };
    memset(out, 0, 128);
    out[0] = 0x88u; out[1] = 0x00u;
    memcpy(out + 4, da, 6);
    memcpy(out + 10, sa, 6);
    memcpy(out + 16, yudi_awdl_bssid, 6);
    uint16_t sc = (uint16_t)(seq << 4);
    out[22] = (uint8_t)(sc & 0xffu); out[23] = (uint8_t)(sc >> 8);
    memcpy(out + 26, llc, 8);
    out[34] = 0x60u; /* IPv6 */
    out[39] = 26u;   /* ip6_plen = 26 -> 40 + 26 = 66 B IPv6 -> 80 B Ethernet */
    out[40] = 6u;    /* TCP */
    out[41] = tag;
    return 100u;
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0xc8, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0xc8, 0xaa, 0xbb, 0xcc, 0xdd };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    nw_wifi_awdl_set_rx_csum_hook(c8_on_rx_csum);
    nw_wifi_awdl_set_rx_flush(c8_on_rx_flush);
    yudi_awdl_register_hw_dp(&g_c8_ops, (void *)0x1);
    g_sta_state = NW_STA_UP;
    memcpy(g_mock_cc, "CN", 3);
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* 1. Default rxcfg=0: SW ADDBA_REQ is OFF; TX burst caches peer_ensure (1 call for 20 frames) */
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    for (int i = 0; i < 20; i++) {
        eth[20] = (uint8_t)(i + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    assert(g_c8_tx_data == 20 && g_c8_ensure == 1 && g_c8_addba_tx == 0);
    assert(g_last_rxf_mode == 4); /* sta_up=1 -> base_rxf=4 before 80 ms */

    /* 2. Bounded auto rxf=0 TX-BA handshake window opens at +50 ms for 500 ms, then restores rxf=4 */
    g_now_ms += 55u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0);
    g_now_ms += 510u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4);

    /* 2b. A-MPDU seen closes any open BA window immediately (8-MSDU run required when !sw_ba) */
    g_now_ms += 1050u; /* total 1560 ms >= 1500 ms retry cooldown */
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0); /* 2nd window opened */
    for (int m = 0; m < 8; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x5555u, 7u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4);

    /* 3. Direct single-copy RX fast-path with hardware csum flag (0x100) + REO A-MSDU base_path==4 exemption + NO_RX_CSUM */
    uint8_t d11[128];
    size_t dlen = build_dot11_qos_ipv6(d11, self_mac, peer_mac, 10u, 1u);
    assert(yudi_awdl_dp_rx_dot11_hook(d11, dlen, -40, 5745u, 3 | 0x100) == 1);
    assert(g_c8_rx_cb == 1 && g_c8_rx_csum_ok == 1 && g_c8_last_rx_len == 80u); /* Delivered directly before step()! */
    /* REO A-MSDU 2nd subframe shares same seq=10 with path_tag=(4 | 0x100): MUST NOT be dedup-dropped! */
    assert(yudi_awdl_dp_rx_dot11_hook(d11, dlen, -40, 5745u, 4 | 0x100) == 1);
    assert(g_c8_rx_cb == 2 && g_c8_rx_csum_ok == 2);
    /* NO_RX_CSUM (0x800000) forces hw_csum_ok == 0 even when 0x100 is set */
    nw_wifi_awdl_rxcfg(1, 0x800000);
    dlen = build_dot11_qos_ipv6(d11, self_mac, peer_mac, 11u, 2u);
    assert(yudi_awdl_dp_rx_dot11_hook(d11, dlen, -40, 5745u, 3 | 0x100) == 1);
    assert(g_c8_rx_cb == 3 && g_c8_rx_csum_ok == 2);
    assert(yudi_awdl_tx_pending() == 1);
    yudi_awdl_step();
    assert(g_c8_rx_flush >= 1);

    /* 4. Diag text includes cs=2 and worst-case length stays strictly < 640 B */
    char diag[640] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "cs=2") != NULL);
    assert(strlen(diag) < 640u);

    /* 5. P0-1 regression: CX1 (1500 B macOS double-RFC1042), CX2 (1500 B + 4 B trailing pad),
     * CX3 (small double-RFC1042), and Protected (fc & 0x4000) rejection! */
    static uint8_t big_d11[1600];
    nw_wifi_awdl_rxcfg(1, 0x000000);
    /* CX1: 1500 B IPv6 inside macOS double-wrapped RFC1042 (outer_pid = 0x05ec = 1516 B) */
    memset(big_d11, 0, sizeof big_d11);
    big_d11[0] = 0x88u; big_d11[1] = 0x00u;
    memcpy(big_d11 + 4, self_mac, 6);
    memcpy(big_d11 + 10, peer_mac, 6);
    memcpy(big_d11 + 16, yudi_awdl_bssid, 6);
    big_d11[22] = (uint8_t)((20u << 4) & 0xffu); big_d11[23] = (uint8_t)((20u << 4) >> 8);
    /* Outer 8 B RFC 1042 header at +26: AA AA 03 00 00 00 05 EC */
    big_d11[26] = 0xaa; big_d11[27] = 0xaa; big_d11[28] = 0x03;
    big_d11[29] = 0x00; big_d11[30] = 0x00; big_d11[31] = 0x00;
    big_d11[32] = 0x05; big_d11[33] = 0xec;
    /* Inner 8 B Apple AWDL LLC/SNAP at +34: AA AA 03 00 17 F2 08 00 */
    big_d11[34] = 0xaa; big_d11[35] = 0xaa; big_d11[36] = 0x03;
    big_d11[37] = 0x00; big_d11[38] = 0x17; big_d11[39] = 0xf2;
    big_d11[40] = 0x08; big_d11[41] = 0x00;
    /* 8 B AWDL data subheader at +42 (ethertype = 0x86dd at +48..+49) + 1500 B IPv6 at +50 */
    big_d11[48] = 0x86; big_d11[49] = 0xdd;
    big_d11[50] = 0x60; big_d11[54] = 0x05; big_d11[55] = 0xb4; /* ip6_plen = 1460 -> 1500 B IPv6 */
    big_d11[56] = 6u;
    int rx_before = g_c8_rx_cb;
    assert(yudi_awdl_dp_rx_dot11_hook(big_d11, 50u + 1500u, -40, 5745u, 3) == 1);
    assert(g_c8_rx_cb == rx_before + 1 && g_c8_last_rx_len == 1514u &&
           g_c8_last_rx_et0 == 0x86u && g_c8_last_rx_et1 == 0xddu);

    /* CX2: 1500 B IPv6 with 4 B trailing WCN6855 NATIVE_WIFI DMA/FCS pad (payload_len = 1504 B) */
    memset(big_d11, 0, sizeof big_d11);
    big_d11[0] = 0x88u; big_d11[1] = 0x00u;
    memcpy(big_d11 + 4, self_mac, 6);
    memcpy(big_d11 + 10, peer_mac, 6);
    memcpy(big_d11 + 16, yudi_awdl_bssid, 6);
    big_d11[22] = (uint8_t)((21u << 4) & 0xffu); big_d11[23] = (uint8_t)((21u << 4) >> 8);
    /* WCN6855 QoS-stripped: LLC at +24 */
    big_d11[24] = 0xaa; big_d11[25] = 0xaa; big_d11[26] = 0x03;
    big_d11[30] = 0x86; big_d11[31] = 0xdd;
    big_d11[32] = 0x60; big_d11[36] = 0x05; big_d11[37] = 0xb4; /* ip6_plen = 1460 */
    big_d11[38] = 6u;
    rx_before = g_c8_rx_cb;
    assert(yudi_awdl_dp_rx_dot11_hook(big_d11, 32u + 1504u, -40, 5745u, 3) == 1);
    assert(g_c8_rx_cb == rx_before + 1 && g_c8_last_rx_len == 1514u &&
           g_c8_last_rx_et0 == 0x86u && g_c8_last_rx_et1 == 0xddu);

    /* CX3: small double-wrapped RFC1042 (outer_pid = 0x0110 = 272 B) -> stripped to EtherType 0x86dd, eth_len == 270 */
    memset(big_d11, 0, sizeof big_d11);
    big_d11[0] = 0x88u; big_d11[1] = 0x00u;
    memcpy(big_d11 + 4, self_mac, 6);
    memcpy(big_d11 + 10, peer_mac, 6);
    memcpy(big_d11 + 16, yudi_awdl_bssid, 6);
    big_d11[22] = (uint8_t)((22u << 4) & 0xffu); big_d11[23] = (uint8_t)((22u << 4) >> 8);
    big_d11[26] = 0xaa; big_d11[27] = 0xaa; big_d11[28] = 0x03;
    big_d11[29] = 0x00; big_d11[30] = 0x00; big_d11[31] = 0x00;
    big_d11[32] = 0x01; big_d11[33] = 0x10;
    big_d11[34] = 0xaa; big_d11[35] = 0xaa; big_d11[36] = 0x03;
    big_d11[37] = 0x00; big_d11[38] = 0x17; big_d11[39] = 0xf2;
    big_d11[40] = 0x08; big_d11[41] = 0x00;
    big_d11[48] = 0x86; big_d11[49] = 0xdd;
    big_d11[50] = 0x60; big_d11[54] = 0x00; big_d11[55] = 0xd8; /* ip6_plen = 216 -> 256 B IPv6 -> 270 B Eth */
    big_d11[56] = 6u;
    rx_before = g_c8_rx_cb;
    assert(yudi_awdl_dp_rx_dot11_hook(big_d11, 50u + 256u, -40, 5745u, 3) == 1);
    assert(g_c8_rx_cb == rx_before + 1 && g_c8_last_rx_len == 270u &&
           g_c8_last_rx_et0 == 0x86u && g_c8_last_rx_et1 == 0xddu);

    /* Protected frame (fc & 0x4000) MUST be rejected and NOT delivered */
    big_d11[1] = 0x40u;
    big_d11[22] = (uint8_t)((23u << 4) & 0xffu); big_d11[23] = (uint8_t)((23u << 4) >> 8);
    rx_before = g_c8_rx_cb;
    assert(yudi_awdl_dp_rx_dot11_hook(big_d11, 50u + 256u, -40, 5745u, 3) == 1);
    assert(g_c8_rx_cb == rx_before);

    /* 6. P1-2 regression: same-ms 74 B non-escalating TCP ACK followed by 94 B IPv6 TCP SYN MUST escalate! */
    g_now_ms += 20000ULL; /* expire any prior escalation window */
    struct nw_wifi_awdl_status st_esc;
    nw_wifi_awdl_status_get(&st_esc);
    assert(st_esc.escalated == 0u);
    uint8_t ack74[74] = {0};
    memcpy(ack74, self_mac, 6); memcpy(ack74 + 6, peer_mac, 6);
    ack74[12] = 0x86; ack74[13] = 0xdd; ack74[14] = 0x60; ack74[19] = 20u; ack74[20] = 6u;
    ack74[66] = 0x50u; ack74[67] = 0x10u; /* pure ACK */
    assert(yudi_awdl_dp_rx_eth_hook(ack74, sizeof ack74, -40, 5745u, 3) == 1);
    nw_wifi_awdl_status_get(&st_esc);
    assert(st_esc.escalated == 0u);
    uint8_t syn94[94] = {0};
    memcpy(syn94, self_mac, 6); memcpy(syn94 + 6, peer_mac, 6);
    syn94[12] = 0x86; syn94[13] = 0xdd; syn94[14] = 0x60; syn94[19] = 40u; syn94[20] = 6u;
    syn94[66] = 0xa0u; syn94[67] = 0x02u; /* TCP SYN (> 90 B, same now_ms!) */
    assert(yudi_awdl_dp_rx_eth_hook(syn94, sizeof syn94, -40, 5745u, 3) == 1);
    nw_wifi_awdl_status_get(&st_esc);
    assert(st_esc.escalated == 1u);

    free(peer);
    puts("T_C8_DIRECT_RX_AND_BA_WIN_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c8_fastpath")
        self.assertIn("T_C8_DIRECT_RX_AND_BA_WIN_PASS", out)

    def test_t_c8b_ath11k_bmiss_30000_edca_and_trigger_addba_contracts(self) -> None:
        ref_dir, err = resolve_linux_ath11k_ref()
        if err:
            self.fail(err)
        if not ref_dir:
            self.skipTest("linux ath11k reference source not present")

        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", ROOT / "scripts/build-yudi-ath11k.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))

        # 1. create_vdev_locked trimmed 11 redundant pre-start WMI calls
        create_fn = mac_c.split("static int yudi_ath11k_awdl_dp_create_vdev_locked(")[1].split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[0]
        for removed in (
            "WMI_VDEV_PARAM_FEATURE_WMM",
            "ath11k_wmi_send_wmm_update_cmd_tlv",
            "WMI_VDEV_PARAM_BA_MODE",
            "WMI_STA_PS_MODE_DISABLED",
            "WMI_VDEV_PARAM_BMISS_COUNT_MAX",
            "WMI_VDEV_PARAM_ROAM_FW_OFFLOAD",
            "struct wmi_wmm_params_all_arg",
        ):
            self.assertNotIn(removed, create_fn)
        self.assertIn("WMI_VDEV_PARAM_TX_ENCAP_TYPE", create_fn)
        self.assertIn("WMI_VDEV_PARAM_RX_DECAP_TYPE", create_fn)
        self.assertIn("yudi_ath11k_awdl_dp_create_peer_locked(ar, arvif, anchor_mac", create_fn)

        # 2. apply_post_up_locked: dynamic dual-vdev BEACON_INTERVAL (sta_bcn_tu_locked) + fair ac_be EDCA (txop=64, 0x8000 fallback txop=0)
        post_up = mac_c.split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        self.assertIn("yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg)", post_up)
        self.assertIn("WMI_VDEV_PARAM_BEACON_INTERVAL, bcn_tu", post_up)
        self.assertIn("WMI_VDEV_PARAM_DTIM_PERIOD, 1", post_up)
        self.assertIn("wmm.ac_be.aifs = 3; wmm.ac_be.cwmin = 15; wmm.ac_be.cwmax = 1023; wmm.ac_be.txop = 64;", post_up)
        self.assertIn("wmm.ac_be.aifs = 3; wmm.ac_be.cwmin = 15; wmm.ac_be.cwmax = 1023; wmm.ac_be.txop = 0;", post_up)

        # 3. sync_vdev: crashing bmiss_recover raw vdev_down->vdev_up shortcut removed, bcn_intval = want_bcn_tu
        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        self.assertNotIn("bmiss_recover", sync_fn)
        self.assertIn("sarg.bcn_intval = want_bcn_tu;", sync_fn)

        # 4. trigger_tx_addba: conf_mutex + RECOVERY/CRASH_FLUSH + peer match + clear_resp -> addba_send + register/unregister
        trig_fn = mac_c.split("static int yudi_ath11k_awdl_dp_trigger_tx_addba(")[1].split("static const struct yudi_awdl_hw_dp_ops")[0]
        for tok in (
            "ATH11K_FLAG_RECOVERY",
            "ATH11K_FLAG_CRASH_FLUSH",
            "mutex_lock(&ar->conf_mutex);",
            "READ_ONCE(dp->peers[i].used)",
            "ath11k_wmi_addba_clear_resp(ar, dp->vdev_id, peer_mac);",
            "ath11k_wmi_addba_send(ar, dp->vdev_id, peer_mac, 0, 64);",
            "mutex_unlock(&ar->conf_mutex);",
        ):
            self.assertIn(tok, trig_fn)
        self.assertLess(trig_fn.index("ath11k_wmi_addba_clear_resp("), trig_fn.index("ath11k_wmi_addba_send("))
        self.assertIn("yudi_awdl_register_hw_dp_addba(yudi_ath11k_awdl_dp_trigger_tx_addba);", mac_c)
        self.assertIn("yudi_awdl_register_hw_dp_addba(NULL);", mac_c)

    def test_t_c8b_synced_wmi_addba_coex_retry_bmiss_noop_and_50us_wait(self) -> None:
        body = r"""
extern void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]));

static int g_c8b_sync = 0, g_c8b_tx = 0, g_c8b_addba_calls = 0;
static int g_c8b_addba_rxf_at_call = -1;
static uint8_t g_c8b_addba_last_mac[6];

static int c8b_sync(void *ctx, const uint8_t self_mac[6], uint32_t freq, uint8_t bw) {
    (void)ctx; (void)self_mac; (void)freq; (void)bw;
    g_c8b_sync++;
    return 0;
}
static int c8b_ensure(void *ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)ctx; (void)peer_mac; (void)is_vht80; (void)max_nss;
    return 0;
}
static int c8b_tx_data(void *ctx, const uint8_t *f, size_t len, uint8_t tid, int raw) {
    (void)ctx; (void)f; (void)len; (void)tid; (void)raw;
    g_c8b_tx++;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int c8b_tx_mgmt(void *ctx, const uint8_t *f, size_t len, int no_ack) {
    (void)ctx; (void)f; (void)len; (void)no_ack;
    return 0;
}
static void c8b_teardown(void *ctx) { (void)ctx; }
static int c8b_trigger_addba(void *ctx, const uint8_t peer_mac[6]) {
    (void)ctx;
    g_c8b_addba_calls++;
    g_c8b_addba_rxf_at_call = g_last_rxf_mode;
    memcpy(g_c8b_addba_last_mac, peer_mac, 6);
    return 0;
}

static const struct yudi_awdl_hw_dp_ops g_c8b_ops = {
    c8b_sync, c8b_ensure, NULL, NULL, c8b_tx_data, c8b_tx_mgmt, c8b_teardown
};

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0x8b, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0x8b, 0xaa, 0xbb, 0xcc, 0xdd };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_c8b_ops, (void *)0x1);
    yudi_awdl_register_hw_dp_addba(c8b_trigger_addba);
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_UP;
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* 1. Concurrent STA (sta_up=1): 16 unicast TX (GATE-B) -> base_rxf=4; active HWDP burst wait tightens to 50 us! */
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;
    for (int i = 0; i < 16; i++) {
        eth[20] = (uint8_t)(i + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    assert(g_c8b_sync == 1 && g_c8b_tx == 16 && g_last_rxf_mode == 4 && g_c8b_addba_calls == 0);
    assert(nw_wifi_awdl_next_wait_us(25000u) == 50u);

    /* 2. P1-1 negative regression: transient -EBUSY on set_rx_filter(0) must NOT fire addba_fn,
     * must NOT corrupt cached rx_filter_mode (HW stays 4), and must NOT burn retry budget! */
    g_now_ms += 55u;
    g_rxf_fail_once_mode = 0;
    int rxf_calls_before = g_rxf_calls;
    yudi_awdl_step();
    assert(g_rxf_calls == rxf_calls_before + 1 && g_last_rxf_mode == 4 && g_c8b_addba_calls == 0);
    /* Next step retries set_rx_filter(0) (not suppressed by stale cache!) -> succeeds, then fires addba_fn strictly with HW rxf==0! */
    g_now_ms += 5u;
    yudi_awdl_step();
    assert(g_rxf_calls == rxf_calls_before + 2 && g_last_rxf_mode == 0 &&
           g_c8b_addba_calls == 1 && g_c8b_addba_rxf_at_call == 0);
    assert(memcmp(g_c8b_addba_last_mac, peer_mac, 6) == 0);

    /* 3. BMISS hook is strictly count-only (zero sync_vdev bounce, tx_pending stays 0) */
    yudi_awdl_hw_dp_bmiss_hook();
    yudi_awdl_hw_dp_bmiss_hook();
    assert(yudi_awdl_tx_pending() == 0);
    yudi_awdl_step();
    assert(g_c8b_sync == 1);
    char diag[640] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "bmiss=2)") != NULL);

    /* 4. Window stays open for 500 ms, closes at +510 ms back to rxf=4; retries up to 6 tries (1500 ms cadence), then stops */
    g_now_ms += 400u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0 && g_c8b_addba_calls == 1);
    g_now_ms += 110u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4);

    for (int t = 2; t <= 6; t++) {
        g_now_ms += 1550u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        eth[20] = (uint8_t)t;
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
        assert(g_last_rxf_mode == 0 && g_c8b_addba_calls == t && g_c8b_addba_rxf_at_call == 0);
    }
    /* 7th attempt must NOT open window or fire addba (Cycle 12B capped at 6 tries without singleton rearm) */
    g_now_ms += 1550u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4 && g_c8b_addba_calls == 6);

    /* 5. Standalone zero-delay burst #1 trigger + NO_WMI_ADDBA (0x1000000) suppression */
    g_coex_busy = 1; yudi_awdl_step(); /* cleanly tear down HWDP & reset ba_win_tries */
    g_coex_busy = 0;
    g_sta_state = NW_STA_IDLE;
    g_now_ms += 100u;
    eth[20] = 20;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    /* Standalone sets base_rxf=0 and fires trigger_tx_addba immediately on burst #1! */
    assert(g_last_rxf_mode == 0 && g_c8b_addba_calls == 7 && g_c8b_addba_rxf_at_call == 0);

    /* NO_WMI_ADDBA (0x1000000) suppresses trigger_tx_addba completely */
    nw_wifi_awdl_rxcfg(1, 0x1000000);
    g_now_ms += 1550u;
    yudi_awdl_step();
    assert(g_c8b_addba_calls == 7);
    nw_wifi_awdl_rxcfg(1, 0);

    /* 6. P1-2 negative regression: rxcfg = 0x2000 (rxf_ovr=2) for 10s must NOT burn retry budget! */
    g_coex_busy = 1; yudi_awdl_step(); /* reset HWDP & tries=0 */
    g_coex_busy = 0;
    g_sta_state = NW_STA_UP;
    g_now_ms += 100u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    nw_wifi_awdl_rxcfg(1, 0x2000); /* rxf_ovr = 2 (force rxf=3) */
    for (int k = 0; k < 16; k++) {
        eth[20] = (uint8_t)(30 + k);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    assert(g_last_rxf_mode == 3 && g_c8b_addba_calls == 7);
    for (int s = 0; s < 10; s++) {
        g_now_ms += 1000u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        eth[20] = (uint8_t)(50 + s);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
        assert(g_last_rxf_mode == 3 && g_c8b_addba_calls == 7);
    }
    /* Clearing rxcfg = 0 immediately opens rxf=0 BA window and fires addba_fn (retry budget unburned!) */
    nw_wifi_awdl_rxcfg(1, 0);
    g_now_ms += 10u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0 && g_c8b_addba_calls == 8 && g_c8b_addba_rxf_at_call == 0);

    /* 7. A-MPDU seen stops further retries immediately (8-MSDU run required when !sw_ba) */
    for (int m = 0; m < 8; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x7777u, 9u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    g_now_ms += 1550u;
    yudi_awdl_step();
    assert(g_c8b_addba_calls == 8);

    free(peer);
    puts("T_C8B_SYNCED_ADDBA_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c8b_addba")
        self.assertIn("T_C8B_SYNCED_ADDBA_PASS", out)

    def test_t_c8c_ath11k_dual_vdev_100tu_and_fair_txop64_contracts(self) -> None:
        ref_dir, err = resolve_linux_ath11k_ref()
        if err:
            self.fail(err)
        if not ref_dir:
            self.skipTest("linux ath11k reference source not present")

        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", ROOT / "scripts/build-yudi-ath11k.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))

        # 1. struct yudi_ath11k_awdl_dp tracks sta_bcn_tu and clears it in teardown_locked
        dp_struct = mac_c.split("struct yudi_ath11k_awdl_dp {")[1].split("};")[0]
        self.assertIn("u32 sta_bcn_tu;", dp_struct)
        td_fn = mac_c.split("static void yudi_ath11k_awdl_dp_teardown_locked(")[1].split("static int yudi_ath11k_awdl_dp_create_peer_locked(")[0]
        self.assertIn("dp->sta_bcn_tu = 0;", td_fn)

        # 2. yudi_ath11k_awdl_dp_sta_bcn_tu_locked: other_started > 0 -> 100u : 30000u + 0x2000000 / 0x4000000 overrides
        bcn_fn = mac_c.split("static inline u32 yudi_ath11k_awdl_dp_sta_bcn_tu_locked(")[1].split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[0]
        for tok in (
            "int other_started = ar->num_started_vdevs - (dp->is_started ? 1 : 0);",
            "if (rxcfg & 0x2000000)",
            "return 30000u;",
            "if (rxcfg & 0x4000000)",
            "return 100u;",
            "return (other_started > 0) ? 100u : 30000u;",
        ):
            self.assertIn(tok, bcn_fn)

        # 3. apply_post_up_locked + apply_wmm_locked: dynamic BEACON_INTERVAL + DTIM_PERIOD=1 + split ac_be EDCA
        post_up = mac_c.split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        self.assertIn("u32 bcn_tu = yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);", post_up)
        self.assertIn("WMI_VDEV_PARAM_BEACON_INTERVAL, bcn_tu", post_up)
        self.assertIn("WMI_VDEV_PARAM_DTIM_PERIOD, 1", post_up)
        self.assertIn("dp->sta_bcn_tu = bcn_tu;", post_up)
        self.assertIn("wmm.ac_be.aifs = 3; wmm.ac_be.cwmin = 15; wmm.ac_be.cwmax = 1023; wmm.ac_be.txop = 64;", post_up)
        self.assertIn("wmm.ac_be.aifs = 2; wmm.ac_be.cwmin = 7;  wmm.ac_be.cwmax = 15;   wmm.ac_be.txop = 94;", post_up)
        self.assertIn("else if (other_started <= 0 || dp->en0_ps_forced || dp->en0_susp_mode != 0)", post_up)

        # 4. sync_vdev: fast-path live BEACON_INTERVAL update + VDEV_START want_bcn_tu + bcn=%u diag log
        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        self.assertIn("if (dp->sta_bcn_tu != want_bcn_tu)", sync_fn)
        self.assertIn("ret = ath11k_wmi_vdev_set_param_cmd(ar, dp->vdev_id,\n\t\t\t\t\t\t\t\t    WMI_VDEV_PARAM_BEACON_INTERVAL,\n\t\t\t\t\t\t\t\t    want_bcn_tu);", sync_fn)
        self.assertIn("dp->sta_bcn_tu = want_bcn_tu;", sync_fn)
        self.assertIn("want_bcn_tu = dp->is_ap ? 5000u : yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);", sync_fn)
        self.assertIn("sarg.bcn_intval = want_bcn_tu;", sync_fn)
        self.assertIn("yudi_ath11k_awdl_dp_apply_post_up_locked(ar, dp, rxcfg);", sync_fn)
        self.assertIn("bcn=%u", sync_fn)

    def test_t_c8c_gate_b_ping6_non_burn_5s_rearm_amsdu_guard_and_hijack_heal(self) -> None:
        body = r"""
extern void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]));

static int g_c8c_sync = 0, g_c8c_ensure = 0, g_c8c_tx = 0, g_c8c_addba = 0;
static int g_c8c_addba_rxf = -1;

static int c8c_sync(void *ctx, const uint8_t self_mac[6], uint32_t freq, uint8_t bw) {
    (void)ctx; (void)self_mac; (void)freq; (void)bw;
    g_c8c_sync++;
    return 0;
}
static int c8c_ensure(void *ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)ctx; (void)peer_mac; (void)is_vht80; (void)max_nss;
    g_c8c_ensure++;
    return 0;
}
static int c8c_tx_data(void *ctx, const uint8_t *f, size_t len, uint8_t tid, int raw) {
    (void)ctx; (void)f; (void)len; (void)tid; (void)raw;
    g_c8c_tx++;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int c8c_tx_mgmt(void *ctx, const uint8_t *f, size_t len, int no_ack) {
    (void)ctx; (void)f; (void)len; (void)no_ack;
    return 0;
}
static void c8c_teardown(void *ctx) { (void)ctx; }
static int c8c_trigger_addba(void *ctx, const uint8_t peer_mac[6]) {
    (void)ctx; (void)peer_mac;
    g_c8c_addba++;
    g_c8c_addba_rxf = g_last_rxf_mode;
    return 0;
}

static const struct yudi_awdl_hw_dp_ops g_c8c_ops = {
    c8c_sync, c8c_ensure, NULL, NULL, c8c_tx_data, c8c_tx_mgmt, c8c_teardown
};

static size_t build_addba_resp(uint8_t out[33], const uint8_t da[6], const uint8_t sa[6], uint8_t tok) {
    static const uint8_t bssid[6] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };
    memset(out, 0, 33);
    out[0] = 0xd0u;
    memcpy(out + 4, da, 6);
    memcpy(out + 10, sa, 6);
    memcpy(out + 16, bssid, 6);
    out[24] = 3u; /* BACK */
    out[25] = 1u; /* ADDBA_RESP */
    out[26] = tok;
    out[27] = 0u; out[28] = 0u; /* status = 0 */
    uint16_t bap = (uint16_t)(2u | (0u << 2) | (64u << 6)); /* imm=1, tid=0, win=64 */
    out[29] = (uint8_t)(bap & 0xffu);
    out[30] = (uint8_t)(bap >> 8);
    return 33u;
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0x8c, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0x8c, 0xaa, 0xbb, 0xcc, 0xdd };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_c8c_ops, (void *)0x1);
    yudi_awdl_register_hw_dp_addba(c8c_trigger_addba);
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_UP;
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86; eth[13] = 0xdd; eth[14] = 0x60;

    /* 1. GATE-B (Cycle 12B restored min_tx_pkts=16): 5 low-rate ping6 frames under sta_up=1 MUST NOT open rxf=0 */
    for (int i = 0; i < 5; i++) {
        eth[20] = (uint8_t)(i + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
        g_now_ms += 25u;
    }
    yudi_awdl_step();
    assert(g_c8c_sync == 1 && g_c8c_ensure == 1 && g_c8c_tx == 5 &&
           g_last_rxf_mode == 4 && g_c8c_addba == 0);

    /* 2. Pre-attempt-1 A-MSDU guard: 3 MSDUs sharing same ppdu_id when tries==0 MUST NOT latch txr_ampdu_seen */
    for (int m = 0; m < 3; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x1111u, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    /* Send 11 more unicast frames (total 16 >= GATE-B threshold) -> next step opens rxf=0 and fires addba_fn! */
    for (int i = 0; i < 11; i++) {
        eth[20] = (uint8_t)(20 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step(); /* drains 11 frames -> tx_pkts == 16 */
    yudi_awdl_step(); /* top-of-step sees tx_pkts >= 16 -> opens rxf=0 and fires addba_fn */
    assert(g_c8c_tx == 16 && g_last_rxf_mode == 0 && g_c8c_addba == 1 && g_c8c_addba_rxf == 0);

    /* 3. Mid-window (tries==1) 3-MSDU non-BA A-MSDU immunity + Cycle 12/12B trailing ADDBA_RESP immunity:
     * (a) 3 MSDUs sharing ppdu_id=0x2220u while Attempt #1's 500 ms rxf=0 window is open MUST NOT close rxf=0!
     * (b) Genuine 8-MSDU A-MPDU latches txr_ampdu_seen and closes window to rxf=4.
     * (c) Trailing ADDBA_RESP while rx_filter_mode==4 MUST NOT wipe txr_ampdu_seen: stays rxf=4! */
    for (int m = 0; m < 3; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x2220u, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0 && g_c8c_addba == 1); /* Window stayed open! */
    for (int m = 0; m < 8; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x2222u, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4); /* Genuine 8-MSDU A-MPDU latched -> closed BA window */
    uint8_t resp[33];
    size_t rlen = build_addba_resp(resp, self_mac, peer_mac, 7u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, rlen, -40, 5745u, 1) == 1);
    g_now_ms += 1600u; /* past 1500 ms cooldown: txr_ampdu_seen stays latched -> MUST NOT reopen! */
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4 && g_c8c_addba == 1);

    /* 4. Fresh HWDP session: verify 6-try cap (1500 ms cadence) & no re-arm without singleton evidence */
    g_coex_busy = 1; yudi_awdl_step();
    g_coex_busy = 0;
    g_now_ms += 100u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    for (int i = 0; i < 16; i++) {
        eth[20] = (uint8_t)(40 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    g_now_ms += 60u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0 && g_c8c_addba == 2); /* Try #1 */
    for (int t = 2; t <= 6; t++) {
        g_now_ms += 1550u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        eth[20] = (uint8_t)(70 + t);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
        assert(g_last_rxf_mode == 0 && g_c8c_addba == 1 + t);
    }
    /* Close 6th window; without >=64 singleton completions, MUST NOT re-arm! */
    g_now_ms += 550u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4);
    for (int i = 0; i < 10; i++) {
        g_now_ms += 600u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        eth[20] = (uint8_t)(90 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
    }
    assert(g_last_rxf_mode == 4 && g_c8c_addba == 7);

    /* 5. Live sta_up 1 -> 0 transition triggers clean LIFO teardown + rebuild (Cycle 12B) */
    int sync_before = g_c8c_sync;
    int ensure_before = g_c8c_ensure;
    g_sta_state = NW_STA_IDLE;
    eth[20] = 200u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_c8c_sync == sync_before + 1 && g_c8c_ensure == ensure_before + 1 && g_last_rxf_mode == 0);

    /* 6. Pre-attempt-1 8-MSDU genuine A-MPDU DOES latch txr_ampdu_seen even when tries==0 */
    g_coex_busy = 1; yudi_awdl_step(); /* clean teardown -> tries == 0 */
    g_coex_busy = 0;
    g_sta_state = NW_STA_UP;
    g_now_ms += 100u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    for (int i = 0; i < 16; i++) {
        eth[20] = (uint8_t)(210 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    int addba_before_8 = g_c8c_addba;
    for (int m = 0; m < 8; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x3333u, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    g_now_ms += 60u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4 && g_c8c_addba == addba_before_8);

    free(peer);
    puts("T_C8C_GATE_B_REARM_AMSDU_HIJACK_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c8c_gate_b")
        self.assertIn("T_C8C_GATE_B_REARM_AMSDU_HIJACK_PASS", out)

    def test_t_c9_ath11k_ibss_ndi_p2pcli_en0ps_and_split_edca_contracts(self) -> None:
        ref_dir, err = resolve_linux_ath11k_ref()
        if err:
            self.fail(err)
        if not ref_dir:
            self.skipTest("linux ath11k reference source not present")

        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", ROOT / "scripts/build-yudi-ath11k.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))

        # 1. struct yudi_ath11k_awdl_dp fields & teardown reset (Cycle 10 retired IBSS/NDI)
        dp_struct = mac_c.split("struct yudi_ath11k_awdl_dp {")[1].split("};")[0]
        for fld in ("bool is_p2p_client;", "bool en0_ps_forced;", "int en0_ps_vdev_id;"):
            self.assertIn(fld, dp_struct)
        self.assertNotIn("is_ibss", dp_struct)
        self.assertNotIn("is_ndi", dp_struct)

        # 2. yudi_ath11k_awdl_dp_sync_en0_ps_locked: NEVER sleeps under ar->data_lock, restores DISABLED cleanly
        en0_ps_fn = mac_c.split("static void yudi_ath11k_awdl_dp_sync_en0_ps_locked(")[1].split("static int yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(")[0]
        self.assertIn("WMI_STA_PS_PARAM_INACTIVITY_TIME, 25", en0_ps_fn)
        self.assertIn("WMI_STA_PS_MODE_ENABLED", en0_ps_fn)
        self.assertIn("WMI_STA_PS_MODE_DISABLED", en0_ps_fn)
        # Every WMI call in sync_en0_ps_locked must occur strictly AFTER spin_unlock_bh(&ar->data_lock)
        want_true_blk = en0_ps_fn.split("if (want_ps) {")[1].split("} else {")[0]
        self.assertLess(want_true_blk.index("spin_unlock_bh(&ar->data_lock);"),
                        want_true_blk.index("ath11k_wmi_set_sta_ps_param("))
        # D-1: stale en0_ps_forced when !already_live must restore DISABLED via recursive sync_en0_ps_locked(ar, dp, false)
        self.assertIn("if (dp->en0_ps_forced)\n\t\t\tyudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, false);", want_true_blk)
        want_false_blk = en0_ps_fn.split("} else {")[1]
        self.assertLess(want_false_blk.index("spin_unlock_bh(&ar->data_lock);"),
                        want_false_blk.index("ath11k_wmi_pdev_set_ps_mode("))
        # D-1: want_ps == false must NOT gate on iter->is_started (en0 disconnect clears is_started while vdev stays created)
        self.assertNotIn("iter->is_started", want_false_blk)

        # 3. teardown_locked restores en0 PS before vdev_down and clears Cycle 9 fields
        td_fn = mac_c.split("static void yudi_ath11k_awdl_dp_teardown_locked(")[1].split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[0]
        self.assertLess(td_fn.index("yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, false);"),
                        td_fn.index("ath11k_wmi_vdev_down(ar, vdev_id)"))
        for clr in ("dp->is_p2p_client = false;", "dp->en0_ps_forced = false;", "dp->en0_ps_vdev_id = -1;"):
            self.assertIn(clr, td_fn)

        # 4. create_vdev_locked: P2P_CLIENT (0x40000000) retained; firmware-crashing IBSS/NDI retired in Cycle 10
        create_fn = mac_c.split("static int yudi_ath11k_awdl_dp_create_vdev_locked(")[1].split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[0]
        self.assertIn("bool want_p2p_cli = !want_ap && !!(rxcfg & 0x40000000);", create_fn)
        self.assertIn("WMI_VDEV_SUBTYPE_P2P_CLIENT", create_fn)
        self.assertNotIn("WMI_VDEV_TYPE_IBSS", create_fn)
        self.assertNotIn("arvif->vdev_type = 7u;", create_fn)

        # 5. apply_post_up_locked & apply_wmm_locked: STA-only block gated on !is_ap, split EDCA
        post_up = mac_c.split("static void yudi_ath11k_awdl_dp_apply_post_up_locked(")[1].split("static int yudi_ath11k_awdl_dp_sync_vdev(")[0]
        self.assertIn("if (!dp->is_ap)", post_up)
        self.assertLess(post_up.index("yudi_ath11k_awdl_dp_sync_en0_ps_locked(ar, dp, !!(rxcfg & 0x20000000) && dp->en0_susp_mode == 0);"),
                        post_up.index("yudi_ath11k_awdl_dp_apply_wmm_locked(ar, dp, rxcfg);"))
        self.assertIn("else if (other_started <= 0 || dp->en0_ps_forced || dp->en0_susp_mode != 0)", post_up)
        self.assertIn("wmm.ac_be.aifs = 2; wmm.ac_be.cwmin = 7;  wmm.ac_be.cwmax = 15;   wmm.ac_be.txop = 94;", post_up)
        self.assertIn("wmm.ac_be.aifs = 3; wmm.ac_be.cwmin = 15; wmm.ac_be.cwmax = 1023; wmm.ac_be.txop = 64;", post_up)

        # 6. sync_vdev: fast-path unconditional en0_ps/WMM sync + silicon svc_map diagnostics
        sync_fn = mac_c.split("static int yudi_ath11k_awdl_dp_sync_vdev(")[1].split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        for tok in (
            "if (!ret && !dp->is_ap)",
            "if (!ret) {\n\t\t\tyudi_ath11k_awdl_dp_apply_wmm_locked(ar, dp, rxcfg);",
            "want_bcn_tu = dp->is_ap ? 5000u : yudi_ath11k_awdl_dp_sta_bcn_tu_locked(ar, dp, rxcfg);",
            "v0ps=%d",
            "nan=%d/%d ndi=%d/%d",
            "WMI_TLV_SERVICE_NAN",
        ):
            self.assertIn(tok, sync_fn)

        # 7. ensure_peer: peer capability upgrade delete-before-recreate + STA stays strictly TDLS
        ensure_fn = mac_c.split("static int yudi_ath11k_awdl_dp_ensure_peer(")[1].split("static int yudi_ath11k_awdl_dp_reset_peer(")[0]
        self.assertLess(ensure_fn.index("yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(ar, dp, free_idx);"),
                        ensure_fn.index("yudi_ath11k_awdl_dp_create_peer_locked(ar, arvif, peer_mac, peer_type);"))
        self.assertIn("use_tdls_wmi = !dp->is_ap &&", ensure_fn)
        self.assertNotIn("peer_type = 4u;", ensure_fn)

    def test_t_c9_ctrl_xfer_hold_filter_2g_psf_vht_guard_ping6_lock_and_diag_bounds(self) -> None:
        body = r"""
extern int yudi_awdl_dp_rx_eth_hook(const uint8_t *eth, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag);

static int g_c9_sync = 0, g_c9_td = 0, g_c9_ensure = 0, g_c9_last_vht80 = -1, g_c9_last_nss = -1, g_c9_setup_ba = 0;
static uint32_t g_c9_last_freq = 0u;

static int c9_sync(void *ctx, const uint8_t self_mac[6], uint32_t freq, uint8_t bw) {
    (void)ctx; (void)self_mac; (void)bw;
    g_c9_sync++;
    g_c9_last_freq = freq;
    return 0;
}
static int c9_ensure(void *ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)ctx; (void)peer_mac;
    g_c9_ensure++;
    g_c9_last_vht80 = is_vht80;
    g_c9_last_nss = (int)max_nss;
    return 0;
}
static int c9_setup_rx_ba(void *ctx, const uint8_t peer_mac[6], uint8_t tid, uint16_t win_sz, uint16_t ssn) {
    (void)ctx; (void)peer_mac; (void)tid; (void)win_sz; (void)ssn;
    g_c9_setup_ba++;
    return 0;
}
static int c9_tx_data(void *ctx, const uint8_t *f, size_t len, uint8_t tid, int raw) {
    (void)ctx; (void)f; (void)len; (void)tid; (void)raw;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int c9_tx_mgmt(void *ctx, const uint8_t *f, size_t len, int no_ack) {
    (void)ctx; (void)f; (void)len; (void)no_ack;
    return 0;
}
static void c9_teardown(void *ctx) { (void)ctx; g_c9_td++; }

static const struct yudi_awdl_hw_dp_ops g_c9_ops = {
    c9_sync, c9_ensure, NULL, c9_setup_rx_ba, c9_tx_data, c9_tx_mgmt, c9_teardown
};

static void downgrade_psf_ht_1ss(uint8_t *psf, size_t psf_len) {
    /* AWDL TLVs start at 24 (802.11 hdr) + 12 (Action/OUI/AWDL hdr) = 36: [type:1][len:2][val:len] */
    size_t off = 36u;
    while (off + 3u <= psf_len) {
        uint8_t t = psf[off];
        uint16_t l = (uint16_t)(psf[off + 1u] | ((uint16_t)psf[off + 2u] << 8));
        if (off + 3u + l > psf_len) break;
        if (t == 0x07u && l >= 8u) {
            psf[off + 3u + 6u] = 0u; /* 1SS HT20 only */
        }
        off += 3u + l;
    }
}

static size_t build_addba_req(uint8_t out[33], const uint8_t da[6], const uint8_t sa[6], uint8_t tok) {
    static const uint8_t bssid[6] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };
    memset(out, 0, 33);
    out[0] = 0xd0u;
    memcpy(out + 4, da, 6);
    memcpy(out + 10, sa, 6);
    memcpy(out + 16, bssid, 6);
    out[24] = 3u; /* BACK */
    out[25] = 0u; /* ADDBA_REQ */
    out[26] = tok;
    uint16_t bap = (uint16_t)(2u | (0u << 2) | (64u << 6)); /* imm=1, tid=0, win=64 */
    out[27] = (uint8_t)(bap & 0xffu);
    out[28] = (uint8_t)(bap >> 8);
    return 33u;
}

static size_t build_ipv6_tcp(uint8_t *out, const uint8_t da[6], const uint8_t sa[6],
                             uint8_t flags, uint8_t doff_words, size_t payload_len) {
    size_t tcp_hlen = (size_t)doff_words * 4u;
    size_t total = 54u + (tcp_hlen >= 20u ? tcp_hlen : 20u) + payload_len;
    memset(out, 0, total);
    memcpy(out, da, 6); memcpy(out + 6, sa, 6);
    out[12] = 0x86u; out[13] = 0xddu;
    out[14] = 0x60u;
    out[20] = 6u; /* TCP */
    out[66] = (uint8_t)((doff_words & 0x0fu) << 4);
    out[67] = flags;
    return total;
}

static size_t build_ipv6_udp(uint8_t *out, const uint8_t da[6], const uint8_t sa[6],
                             uint16_t sport, uint16_t dport, size_t payload_len) {
    size_t total = 62u + payload_len;
    memset(out, 0, total);
    memcpy(out, da, 6); memcpy(out + 6, sa, 6);
    out[12] = 0x86u; out[13] = 0xddu;
    out[14] = 0x60u;
    out[20] = 17u; /* UDP */
    out[54] = (uint8_t)(sport >> 8); out[55] = (uint8_t)(sport & 0xffu);
    out[56] = (uint8_t)(dport >> 8); out[57] = (uint8_t)(dport & 0xffu);
    return total;
}

static size_t build_ipv6_icmp(uint8_t *out, const uint8_t da[6], const uint8_t sa[6],
                              uint8_t icmp_type, size_t extra) {
    size_t total = 58u + extra;
    memset(out, 0, total);
    memcpy(out, da, 6); memcpy(out + 6, sa, 6);
    out[12] = 0x86u; out[13] = 0xddu;
    out[14] = 0x60u;
    out[20] = 58u; /* ICMPv6 */
    out[54] = icmp_type;
    return total;
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0x99, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0x99, 0xaa, 0xbb, 0xcc, 0xdd };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_c9_ops, (void *)0x1);
    memcpy(g_mock_cc, "US", 3);
    g_sta_state = NW_STA_UP;
    g_sta_home_freq = 5745u; /* Ch 149 is in US idle_chanseq -> same-channel preference! */
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    /* Discover peer via 2.4 GHz (2437 MHz) HT20-only PSF (no VHT caps): MUST NOT downgrade 5 GHz VHT80! */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "US");
    nw_awdl_proto_set_vht80(peer, false, false); /* HT20 only */
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    /* Force peer metric lower so local stays self-master (!has_master_sync) for US Ch 149 check */
    peer->election.self_metric = 10u;
    peer->election.master_metric = 10u;
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    downgrade_psf_ht_1ss(psf, psf_len); /* Genuine 1SS HT20 on 2.4 GHz Ch 6 */
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 2437u, -45) == 1);
    yudi_awdl_step();

    /* 1. F2 control-packet filter under sta_up=1: NDP NS/NA, mDNS UDP 5353, 0-byte UDP, TCP RST,
     *    0-payload TCP ACK/FIN MUST NOT trigger HWDP sync_vdev! */
    static uint8_t pkt[1500];
    size_t len;
    len = build_ipv6_icmp(pkt, peer_mac, self_mac, 135u, 16u); /* NDP NS */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_icmp(pkt, peer_mac, self_mac, 136u, 16u); /* NDP NA */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_udp(pkt, peer_mac, self_mac, 5353u, 5353u, 40u); /* mDNS */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_udp(pkt, peer_mac, self_mac, 40000u, 8770u, 0u); /* 0-byte UDP */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_tcp(pkt, peer_mac, self_mac, 0x04u, 5u, 0u); /* TCP RST */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_tcp(pkt, peer_mac, self_mac, 0x10u, 5u, 0u); /* 0-payload TCP ACK */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_tcp(pkt, peer_mac, self_mac, 0x11u, 5u, 0u); /* 0-payload TCP FIN|ACK */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    /* Bogus TCP data offset (doff=0 -> clamped to 20 B, len=74 -> 0-payload ACK; doff=15 -> 60 B, len=114 -> 0-payload ACK) */
    len = build_ipv6_tcp(pkt, peer_mac, self_mac, 0x10u, 0u, 0u);
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    len = build_ipv6_tcp(pkt, peer_mac, self_mac, 0x10u, 15u, 0u);
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    /* Truncated IPv6 L4 frames (nh=6 len=60, nh=17 len=56, nh=58 len=55) MUST NOT arm HWDP or OOB-read! */
    const uint8_t trunc_nh[3] = { 6u, 17u, 58u };
    const size_t trunc_len[3] = { 60u, 56u, 55u };
    for (int ti = 0; ti < 3; ti++) {
        memset(pkt, 0, trunc_len[ti]);
        memcpy(pkt, peer_mac, 6); memcpy(pkt + 6, self_mac, 6);
        pkt[12] = 0x86u; pkt[13] = 0xddu; pkt[20] = trunc_nh[ti];
        assert(nw_wifi_awdl_tx(pkt, trunc_len[ti]) == 0);
        assert(yudi_awdl_dp_rx_eth_hook(pkt, trunc_len[ti], -40, 5745u, 3) == 1);
    }
    yudi_awdl_step();
    assert(g_c9_sync == 0); /* None of the control or truncated L4 packets armed HWDP under sta_up=1! */

    /* 2. ICMPv6 Echo Request (128, ping6) TX MUST escalate AND arm HWDP;
     *    US self-master with STA on Ch 149 (5745) MUST prefer 5745 MHz over Ch 44 (5220);
     *    2.4 GHz 1SS HT20-only PSF MUST NOT downgrade ensure_peer (stays is_vht80=1 && max_nss=2),
     *    and a subsequent 5 GHz VHT80 2SS PSF MUST cause ZERO duplicate ensure_peer calls!
     *    hwdp_5g_lock MUST be truthful immediately (!sw_addba_en)! */
    len = build_ipv6_icmp(pkt, peer_mac, self_mac, 128u, 32u);
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    struct nw_wifi_awdl_status st;
    nw_wifi_awdl_status_get(&st);
    assert(st.escalated == 1u);
    yudi_awdl_step();
    assert(g_c9_sync == 1 && g_c9_last_freq == 5745u);
    assert(g_c9_ensure == 1 && g_c9_last_vht80 == 1 && g_c9_last_nss == 2); /* P1-1: 2.4 GHz 1SS HT20 PSF did NOT downgrade! */
    /* Subsequent 5 GHz VHT80 2SS PSF + TX must NOT trigger duplicate ensure_peer! */
    nw_awdl_proto_set_vht80(peer, true, false);
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    len = build_ipv6_icmp(pkt, peer_mac, self_mac, 128u, 32u);
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    yudi_awdl_step();
    assert(g_c9_ensure == 1);
    nw_awdl_proto_set_vht80(peer, false, false); /* restore HT20-only for Step 4 */
    /* Verify hwdp_5g_lock is active (slot freq stays 5745 on next step) */
    nw_wifi_awdl_status_get(&st);
    assert(st.current_freq_mhz == 5745u);

    /* 3. Concurrent sta_up=1 hold is 2.5 s (NOT 8.0 s): ongoing mDNS/NDP/RST MUST NOT extend it,
     *    so HWDP tears down cleanly at +2600 ms! */
    for (int k = 0; k < 4; k++) {
        g_now_ms += 650u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 2437u, -45) == 1);
        len = build_ipv6_udp(pkt, self_mac, peer_mac, 5353u, 5353u, 40u); /* mDNS RX */
        assert(yudi_awdl_dp_rx_eth_hook(pkt, len, -40, 5745u, 3) == 1);
        len = build_ipv6_icmp(pkt, peer_mac, self_mac, 135u, 16u); /* NDP NS TX */
        assert(nw_wifi_awdl_tx(pkt, len) == 0);
        len = build_ipv6_tcp(pkt, self_mac, peer_mac, 0x04u, 5u, 0u); /* closed-port RST RX */
        assert(yudi_awdl_dp_rx_eth_hook(pkt, len, -40, 5745u, 3) == 1);
        yudi_awdl_step();
    }
    assert(g_c9_td == 1);

    /* 3b. D-4: sta_up=1 RX bulk gate: 7 small unicast UDP RX pkts (<= 512 B) within 250 ms MUST NOT arm HWDP,
     *     8th small RX pkt within 250 ms DOES arm HWDP; then after teardown, a single 1500 B RX pkt arms immediately! */
    len = build_ipv6_udp(pkt, self_mac, peer_mac, 40001u, 8770u, 64u);
    for (int i = 0; i < 7; i++) {
        assert(yudi_awdl_dp_rx_eth_hook(pkt, len, -40, 5745u, 3) == 1);
    }
    yudi_awdl_step();
    assert(g_c9_sync == 1); /* 7 small RX pkts did NOT arm HWDP */
    assert(yudi_awdl_dp_rx_eth_hook(pkt, len, -40, 5745u, 3) == 1); /* 8th pkt within 250 ms */
    yudi_awdl_step();
    assert(g_c9_sync == 2); /* 8th small RX pkt armed HWDP! */
    g_now_ms += 2600u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 2437u, -45) == 1);
    yudi_awdl_step();
    assert(g_c9_td == 2);
    /* Single 1500 B bulk RX packet arms HWDP immediately */
    len = build_ipv6_udp(pkt, self_mac, peer_mac, 40001u, 8770u, 1438u);
    assert(len == 1500u);
    assert(yudi_awdl_dp_rx_eth_hook(pkt, len, -40, 5745u, 3) == 1);
    yudi_awdl_step();
    assert(g_c9_sync == 3);
    g_now_ms += 2600u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 2437u, -45) == 1);
    yudi_awdl_step();
    assert(g_c9_td == 3);

    /* 4. P1-1: Fresh peer2 discovered via 5 GHz (5745 MHz) HT20/1SS PSF starts at is_vht80=0 && max_nss=1;
     *    then ADDBA_REQ sets up RX BA (+1) and 8-MSDU A-MPDU latches txr_ampdu_seen=1 (rxf=4);
     *    upgrading via 5 GHz VHT80/2SS PSF recreates peer2 at is_vht80=1 && max_nss=2,
     *    automatically re-invokes setup_rx_ba (+1), AND clears txr_ampdu_seen so TX-BA re-arms (rxf=0)! */
    const uint8_t peer2_mac[6] = { 0x02, 0x99, 0xbb, 0xcc, 0xdd, 0xee };
    struct nw_awdl_proto *peer2 = (struct nw_awdl_proto *)calloc(1, sizeof *peer2);
    assert(nw_awdl_proto_init(peer2, peer2_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer2, "US");
    nw_awdl_proto_set_vht80(peer2, false, false);
    nw_awdl_proto_set_enabled(peer2, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    peer2->election.self_metric = 10u;
    peer2->election.master_metric = 10u;
    int ensure_before_4 = g_c9_ensure;
    assert(nw_awdl_proto_build_psf(peer2, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    downgrade_psf_ht_1ss(psf, psf_len);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    len = build_ipv6_tcp(pkt, peer2_mac, self_mac, 0x02u, 5u, 0u); /* TCP SYN -> arms HWDP */
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    yudi_awdl_step();
    assert(g_c9_sync == 4 && g_c9_ensure == ensure_before_4 + 1 && g_c9_last_vht80 == 0 && g_c9_last_nss == 1);
    /* Inject ADDBA_REQ -> setup_rx_ba (+1), plus 16 unicast TX + 8-MSDU A-MPDU -> latches txr_ampdu_seen */
    uint8_t areq[33];
    size_t alen = build_addba_req(areq, self_mac, peer2_mac, 5u);
    assert(yudi_awdl_dp_rx_dot11_hook(areq, alen, -40, 5745u, 1) == 1);
    len = build_ipv6_udp(pkt, peer2_mac, self_mac, 40001u, 8770u, 64u);
    for (int i = 0; i < 16; i++) {
        assert(nw_wifi_awdl_tx(pkt, len) == 0);
    }
    yudi_awdl_step();
    assert(g_c9_setup_ba == 1);
    for (int m = 0; m < 8; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x9999u, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    g_now_ms += 60u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4); /* A-MPDU latched -> rxf stays 4 */
    /* Now peer2 upgrades to 5 GHz VHT80 2SS -> recreate peer2, restore RX BA (+1), clear txr_ampdu_seen -> rxf=0! */
    nw_awdl_proto_set_vht80(peer2, true, false);
    assert(nw_awdl_proto_build_psf(peer2, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    assert(nw_wifi_awdl_tx(pkt, len) == 0);
    yudi_awdl_step();
    assert(g_c9_ensure == ensure_before_4 + 2 && g_c9_last_vht80 == 1 && g_c9_last_nss == 2);
    assert(g_c9_setup_ba == 2); /* RX BA automatically restored on recreated peer2! */
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0); /* txr_ampdu_seen cleared -> BA window cleanly re-armed! */
    free(peer2);

    /* 5. HWDP_SIG_MASK live-toggle teardown for Cycle 9/11 active bits (0x08000000, 0x10000000, 0x20000000, 0x40000000) */
    int td_before = g_c9_td;
    int sync_before = g_c9_sync;
    const int c9_bits[4] = { 0x08000000, 0x10000000, 0x20000000, 0x40000000 };
    for (int b = 0; b < 4; b++) {
        nw_wifi_awdl_rxcfg(1, c9_bits[b]);
        yudi_awdl_step();
        assert(g_c9_td == td_before + b + 1 && g_c9_sync == sync_before + b + 1);
    }

    /* 6. Signed 31-bit worst-case rxcfg=0x7fffffff diag_text strictly < 640 B */
    nw_wifi_awdl_rxcfg(1, 0x7fffffff);
    char diag[640] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "rxcfg=2147483647") != NULL);
    assert(strlen(diag) < 640u);

    free(peer);
    puts("T_C9_CTRL_FILTER_2G_GUARD_DIAG_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c9_runtime")
        self.assertIn("T_C9_CTRL_FILTER_2G_GUARD_DIAG_PASS", out)

    def test_t_c10_dp_rx_amsdu_peer_isolation_and_stale_mpdu_start_harness(self) -> None:
        ref_dir, err = resolve_linux_ath11k_ref()
        if err:
            self.fail(err)
        if not ref_dir:
            self.skipTest("linux ath11k reference source not present")

        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", ROOT / "scripts/build-yudi-ath11k.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        dp_rx = mod.patch_ath11k_dp_rx((ref_dir / "dp_rx.c").read_text(encoding="utf-8"))

        # 1. Static patch contracts on dp_rx.c
        self.assertNotIn("yudi_awdl_dp_rx_eth_hook", dp_rx)
        deliver_fn = dp_rx.split("static void ath11k_dp_rx_deliver_msdu(")[-1].split("\n}\n")[0]
        for tok in (
            "bool y_is_awdl_peer = false;",
            "bool y_forbid_awdl = false;",
            "ath11k_peer_find_by_id(ar->ab, rxcb->peer_id)",
            "if (yudi_awdl_is_active() && !y_forbid_awdl && !pubsta && !(rx_status->flag & RX_FLAG_FAILED_FCS_CRC))",
            "yudi_ath11k_from_ethernet(awdl_buf + grow, msdu->len, grow,",
            "y_first_msdu, y_first_msdu, y_is_awdl_peer, y_seq_no);",
        ):
            self.assertIn(tok, deliver_fn)
        wbm_fn = dp_rx.split("static void ath11k_dp_rx_wbm_err(")[1].split("\n}\n")[0]
        self.assertIn("msdu->data == (u8 *)rxcb->rx_desc", wbm_fn)
        self.assertIn("ath11k_dp_rx_h_msdu_end_first_msdu(ar->ab, (struct hal_rx_desc *)msdu->data)", wbm_fn)

        # 2. Extract exact patched yudi_ath11k_from_ethernet() and compile under ASan/UBSan
        from_eth_fn = "static u8 *yudi_ath11k_from_ethernet(" + dp_rx.split("static u8 *yudi_ath11k_from_ethernet(")[1].split("\n}\n")[0] + "\n}\n"

        harness = (
            r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define ETH_ALEN 6u
#define ETH_HLEN 14u
#define IEEE80211_FTYPE_DATA 0x0008u
#define IEEE80211_FCTL_RETRY 0x0800u
#define RX_FLAG_8023 (1u << 0)
#define RX_FLAG_ONLY_MONITOR (1u << 1)
#define RX_FLAG_FAILED_FCS_CRC (1u << 2)
#define cpu_to_le16(x) ((u16)(x))

struct ieee80211_hdr_3addr {
    u16 frame_control;
    u16 duration_id;
    u8 addr1[ETH_ALEN];
    u8 addr2[ETH_ALEN];
    u8 addr3[ETH_ALEN];
    u16 seq_ctrl;
} __attribute__((packed));

struct rx_mpdu_start_wcn6855 {
    u16 frame_ctrl;
    u16 duration;
    u8 addr1[ETH_ALEN];
    u8 addr2[ETH_ALEN];
    u8 addr3[ETH_ALEN];
    u16 seq_ctrl;
};

static inline bool ether_addr_equal(const u8 *a, const u8 *b) { return memcmp(a, b, ETH_ALEN) == 0; }
static inline void ether_addr_copy(u8 *dst, const u8 *src) { memcpy(dst, src, ETH_ALEN); }

"""
            + from_eth_fn
            + r"""
struct mock_peer {
    u16 peer_id;
    int vdev_id;
    void *sta;
};

static int g_hwdp_vdev = 1;
static int g_p2p_vdev = -1;
static int yudi_awdl_is_hwdp_vdev(u32 v) { return g_hwdp_vdev >= 0 && (int)v == g_hwdp_vdev; }
static int yudi_awdl_is_p2p_vdev(u32 v) { return g_p2p_vdev >= 0 && (int)v == g_p2p_vdev; }

/* Mirrors exact patched ath11k_dp_rx_deliver_msdu peer classification + 802.3 interception gate */
static int sim_deliver_8023(const struct mock_peer *id_peer, const struct mock_peer *addr2_peer,
                            bool is_mcbc, bool is_first_msdu, u16 seq_no, u32 status_flag,
                            const struct rx_mpdu_start_wcn6855 *mpdu_start,
                            const u8 *msdu_data, u32 msdu_len, u8 out_dot11[1552], u32 *out_len)
{
    static const u8 y_awdl_bssid[6] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };
    void *pubsta = (addr2_peer && addr2_peer->sta) ? addr2_peer->sta : NULL;
    bool y_is_awdl_peer = false;
    bool y_forbid_awdl = false;
    if (!(status_flag & RX_FLAG_ONLY_MONITOR)) {
        const struct mock_peer *y_id_peer = (!is_mcbc && id_peer) ? id_peer : NULL;
        if (y_id_peer) {
            if (y_id_peer->sta ||
                (!yudi_awdl_is_hwdp_vdev((u32)y_id_peer->vdev_id) &&
                 !yudi_awdl_is_p2p_vdev((u32)y_id_peer->vdev_id)))
                y_forbid_awdl = true;
            else if (yudi_awdl_is_hwdp_vdev((u32)y_id_peer->vdev_id))
                y_is_awdl_peer = true;
        } else if (is_first_msdu && addr2_peer) {
            if (addr2_peer->sta ||
                (!yudi_awdl_is_hwdp_vdev((u32)addr2_peer->vdev_id) &&
                 !yudi_awdl_is_p2p_vdev((u32)addr2_peer->vdev_id)))
                y_forbid_awdl = true;
            else if (yudi_awdl_is_hwdp_vdev((u32)addr2_peer->vdev_id))
                y_is_awdl_peer = true;
        }
    }
    const struct rx_mpdu_start_wcn6855 *y_mpdu = (!(status_flag & RX_FLAG_ONLY_MONITOR)) ? mpdu_start : NULL;
    bool y_first_msdu = (!(status_flag & RX_FLAG_ONLY_MONITOR)) ? is_first_msdu : true;
    u16 y_seq_no = (!(status_flag & RX_FLAG_ONLY_MONITOR)) ? seq_no : 0u;
    if (!y_forbid_awdl && !pubsta && !(status_flag & RX_FLAG_FAILED_FCS_CRC)) {
        if ((status_flag & RX_FLAG_8023) && y_mpdu) {
            if (msdu_len >= ETH_HLEN + 8u && msdu_len <= 1536u &&
                (y_is_awdl_peer || (y_first_msdu && ether_addr_equal(y_mpdu->addr3, y_awdl_bssid)))) {
                const u32 grow = (u32)(sizeof(struct ieee80211_hdr_3addr) - ETH_HLEN);
                memcpy(out_dot11 + grow, msdu_data, msdu_len);
                u8 *dot11 = yudi_ath11k_from_ethernet(out_dot11 + grow, msdu_len, grow,
                                                      y_mpdu, y_first_msdu, y_first_msdu,
                                                      y_is_awdl_peer, y_seq_no);
                if (dot11) {
                    *out_len = msdu_len + grow;
                    return 1; /* intercepted for AWDL */
                }
            }
        }
    }
    return 0; /* passed cleanly to ieee80211_rx_napi (en0) */
}

int main(void) {
    static const u8 awdl_bssid[6] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };
    static const u8 snap[8] = { 0xaa, 0xaa, 0x03, 0x00, 0x17, 0xf2, 0x08, 0x00 };
    static const u8 da[6] = { 0x06, 0x10, 0x20, 0x30, 0x40, 0x50 };
    static const u8 sa[6] = { 0x02, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    struct mock_peer en0_ap = { .peer_id = 10u, .vdev_id = 0, .sta = (void *)0x1 };
    struct mock_peer awdl_peer = { .peer_id = 20u, .vdev_id = 1, .sta = NULL };
    struct rx_mpdu_start_wcn6855 stale_awdl_mpdu = { 0 };
    memcpy(stale_awdl_mpdu.addr3, awdl_bssid, 6);
    stale_awdl_mpdu.seq_ctrl = 0x1230u;
    struct rx_mpdu_start_wcn6855 garbage_mpdu = { 0 };
    memset(&garbage_mpdu, 0x5a, sizeof garbage_mpdu);

    u8 en0_eth[128] = { 0 };
    memcpy(en0_eth, da, 6); memcpy(en0_eth + 6, sa, 6);
    en0_eth[12] = 0x08u; en0_eth[13] = 0x00u; /* IPv4 */

    u8 awdl_eth[128] = { 0 };
    memcpy(awdl_eth, da, 6); memcpy(awdl_eth + 6, sa, 6);
    awdl_eth[12] = 0x00u; awdl_eth[13] = 0x40u;
    memcpy(awdl_eth + 14, snap, sizeof snap);

    u8 out[1552] = { 0 };
    u32 out_len = 0u;

    /* Attack Case A: en0 2nd+ A-MSDU subframe (addr2_peer==NULL, stale AWDL addr3, rxcb->peer_id=en0_ap) -> MUST NOT hijack! */
    assert(sim_deliver_8023(&en0_ap, NULL, false, false, 42u, RX_FLAG_8023,
                            &stale_awdl_mpdu, en0_eth, sizeof en0_eth, out, &out_len) == 0);
    /* Even if en0 payload somehow began with Apple-SNAP, y_forbid_awdl STILL blocks hijacking! */
    assert(sim_deliver_8023(&en0_ap, NULL, false, false, 42u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);

    /* Attack Case B: en0 1st MSDU with rxcb->peer_id==0 (fallback to addr2_peer on vdev 0) -> MUST NOT hijack! */
    struct mock_peer en0_no_sta = { .peer_id = 0u, .vdev_id = 0, .sta = NULL };
    assert(sim_deliver_8023(NULL, &en0_no_sta, false, true, 43u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);

    /* Attack Case E: null_q_desc 2nd+ en0 subframe (peer_id==0, is_first_msdu==false, stale AWDL addr3) -> MUST NOT hijack! */
    assert(sim_deliver_8023(NULL, NULL, false, false, 44u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);

    /* Attack Case F: RX_FLAG_ONLY_MONITOR with bogus peer_id & NULL mpdu_start -> zero crash/hijack */
    assert(sim_deliver_8023(&awdl_peer, NULL, false, true, 45u, RX_FLAG_8023 | RX_FLAG_ONLY_MONITOR,
                            NULL, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);

    /* Positive Case C: AWDL HWDP 2nd+ A-MSDU subframe (is_first_msdu==false, garbage mpdu_start, peer_id=awdl_peer) -> SUCCEEDS! */
    assert(sim_deliver_8023(&awdl_peer, NULL, false, false, 0x321u, RX_FLAG_8023,
                            &garbage_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 1);
    assert(out_len == sizeof(awdl_eth) + 10u);
    struct ieee80211_hdr_3addr *hdr = (struct ieee80211_hdr_3addr *)out;
    assert(hdr->frame_control == IEEE80211_FTYPE_DATA);
    assert(hdr->duration_id == 0u);
    assert(hdr->seq_ctrl == (u16)(0x321u << 4));
    assert(memcmp(hdr->addr1, da, 6) == 0 && memcmp(hdr->addr2, sa, 6) == 0 && memcmp(hdr->addr3, awdl_bssid, 6) == 0);

    /* Positive Case D: AWDL HWDP 1st MSDU preserves mpdu->seq_ctrl, AND non-Apple-SNAP frame is rejected (no raw-eth fallback!) */
    assert(sim_deliver_8023(&awdl_peer, &awdl_peer, false, true, 0u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 1);
    assert(((struct ieee80211_hdr_3addr *)out)->seq_ctrl == 0x1230u);
    assert(sim_deliver_8023(&awdl_peer, &awdl_peer, false, true, 0u, RX_FLAG_8023,
                            &stale_awdl_mpdu, en0_eth, sizeof en0_eth, out, &out_len) == 0);

    /* P1-2(a) is_mcbc == true matrix cases:
     * 1) AWDL HWDP multicast (1st MSDU, with awdl_peer AND unregistered peer==NULL with Apple SNAP + AWDL BSSID) -> delivered to AWDL.
     * 2) en0 multicast (1st MSDU, peer->sta != NULL) -> rejected by AWDL (y_forbid_awdl), delivered to en0.
     * 3) 2nd+ multicast subframe (is_first_msdu == false) with stale AWDL addr3 -> rejected by AWDL (never hijacked!). */
    assert(sim_deliver_8023(&awdl_peer, &awdl_peer, true, true, 50u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 1);
    assert(sim_deliver_8023(NULL, NULL, true, true, 51u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 1);
    assert(sim_deliver_8023(&en0_ap, &en0_ap, true, true, 52u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);
    assert(sim_deliver_8023(&en0_ap, NULL, true, false, 53u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);
    assert(sim_deliver_8023(NULL, NULL, true, false, 54u, RX_FLAG_8023,
                            &stale_awdl_mpdu, awdl_eth, sizeof awdl_eth, out, &out_len) == 0);

    puts("T_C10_DP_RX_AMSDU_ISOLATION_PASS");
    return 0;
}
"""
        )

        with tempfile.TemporaryDirectory(prefix="yudi_c10_dprx_") as td:
            tdp = Path(td)
            src_c = tdp / "t_c10_dprx.c"
            exe = tdp / "t_c10_dprx"
            src_c.write_text(harness, encoding="utf-8")
            subprocess.run(
                ["clang", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                 "-Wall", "-Wextra", "-Werror", str(src_c), "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("T_C10_DP_RX_AMSDU_ISOLATION_PASS", res.stdout)

    def test_t_c10_standalone_scan_guard_and_ibss_ndi_retirement_contracts(self) -> None:
        # 1. IBSS / NDI completely retired from YudiAwdlRadio.c and scripts/build-yudi-ath11k.py
        #    (0x08000000 / 0x10000000 repurposed in Cycle 11 for EN0_SUSPEND_DOWN / EN0_SUSPEND_STOP)
        radio_c = (ROOT / "drivers/YudiAth11k/YudiAwdlRadio.c").read_text(encoding="utf-8")
        self.assertNotIn("YUDI_AWDL_RXCFG_IBSS_VDEV", radio_c)
        self.assertNotIn("YUDI_AWDL_RXCFG_NDI_VDEV", radio_c)

        build_py = (ROOT / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        self.assertNotIn("WMI_VDEV_TYPE_IBSS", build_py)
        self.assertNotIn("arvif->vdev_type = 7u;", build_py)
        self.assertNotIn("is_ibss", build_py)
        self.assertNotIn("is_ndi", build_py)

        # 2. Standalone active-transfer scan guard contracts in nw_sta.c patch (including P1-1 !g_scan_directed)
        self.assertIn("extern int yudi_awdl_is_active(void);", build_py)
        self.assertIn("extern int yudi_awdl_hwdp_busy(void);", build_py)
        self.assertIn("extern int yudi_awdl_hwdp_scan_defer(void);", build_py)
        self.assertIn("(C.state == NW_STA_UP && len == 0u) || (yudi_awdl_is_active() && len == 0u)", build_py)
        self.assertIn("static inline int yudi_sta_can_defer_bg_scan(int directed)", build_py)
        self.assertIn("} else if (yudi_sta_can_defer_bg_scan(g_scan_directed)) {", build_py)
        self.assertIn("if (yudi_sta_can_defer_bg_scan(g_scan_directed)) {", build_py)
        self.assertIn("deferring bg scan during active AWDL HWDP transfer", build_py)
        self.assertIn("deferring pending bg scan during active AWDL HWDP transfer", build_py)

        # 3. P1-2(b): Executable ASan/UBSan C11 behavioral harness verifying nw_sta_run() scan-guard
        #    and do_scan() passive/DFS skip across all 6 contract cases!
        scan_harness = r"""
#include <assert.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define NW_WIFI_SCAN_FREQUENCIES_MAX 64
#define IEEE80211_CHAN_DISABLED (1u << 0)
#define IEEE80211_CHAN_NO_IR    (1u << 1)
#define IEEE80211_CHAN_RADAR    (1u << 2)
enum { NW_STA_IDLE = 0, NW_STA_AUTH = 2, NW_STA_UP = 4 };
enum { REQ_NONE = 0, REQ_SCAN = 1, REQ_CONNECT = 2, REQ_DISCONNECT = 3 };

static int g_lock_held = 0;
static void lock(void) { assert(!g_lock_held); g_lock_held = 1; }
static void unlock(void) { assert(g_lock_held); g_lock_held = 0; }
static void lx_log(int lvl, const char *fmt, ...) { (void)lvl; (void)fmt; }

static int g_awdl_active = 0;
static int g_awdl_hwdp_busy = 0;
static int yudi_awdl_is_active(void) { return g_awdl_active; }
static int yudi_awdl_hwdp_busy(void) { return g_awdl_hwdp_busy; }

static struct { int state; } C = { NW_STA_IDLE };
static struct { u32 scans; } nw_wifi_stats = { 1u };
static struct { int kind; } g_req = { REQ_NONE };
static int g_nbss = 0;
static int g_scan_running = 0, g_connect_waits = 0, g_scan_directed = 0, g_scan_active_targeted = 0;
static u8 g_scan_ssid[32], g_scan_ssid_len = 0;
static u32 g_scan_freqs[NW_WIFI_SCAN_FREQUENCIES_MAX];
static size_t g_scan_nfreqs = 0;
static int g_scan_pending = 0, g_scan_pend_directed = 0;
static u8 g_scan_pend_ssid[32], g_scan_pend_ssid_len = 0;
static u32 g_scan_pend_freqs[NW_WIFI_SCAN_FREQUENCIES_MAX];
static size_t g_scan_pend_nfreqs = 0;

static int g_do_scan_calls = 0, g_do_scan_last_len = -1, g_connect_calls = 0, g_cancel_calls = 0, g_scan_done_calls = 0;
static void on_scan_done(void) { assert(!g_lock_held); g_scan_done_calls++; }
static struct { void (*scan_done)(void); } nw_events = { on_scan_done };

static void mock_cancel_hw_scan(void *hw, void *vif) { (void)hw; (void)vif; g_cancel_calls++; }
struct mock_ops { void (*cancel_hw_scan)(void *, void *); };
static struct mock_ops g_ops_inst = { mock_cancel_hw_scan };
static struct mock_ops *g_ops = &g_ops_inst;
static void *g_hw = (void *)0x1, *g_vif = (void *)0x1;

static void start_connect(void) { g_connect_calls++; }
static void do_scan(const u8 *ssid, u8 len) {
    (void)ssid;
    g_do_scan_calls++;
    g_do_scan_last_len = (int)len;
    g_scan_running = 1;
    g_scan_active_targeted = (g_scan_nfreqs > 0u || len > 0u);
}

static int do_scan_count_channels(const u32 *chan_flags, int nchan, u8 len, size_t req_nfreqs) {
    int k = 0;
    for (int i = 0; i < nchan; i++) {
        u32 fl = chan_flags[i];
        if (fl & IEEE80211_CHAN_DISABLED) continue;
        if (req_nfreqs == 0u) {
            if ((nw_wifi_stats.scans == 0u || (C.state == NW_STA_UP && len == 0u) || (yudi_awdl_is_active() && len == 0u)) &&
                (fl & (IEEE80211_CHAN_NO_IR | IEEE80211_CHAN_RADAR))) continue;
        }
        k++;
    }
    return k;
}

/* Exact patched nw_sta_run() scan/connect state machine */
static void nw_sta_run_sim(void) {
    int kind; lock(); kind = g_req.kind; g_req.kind = REQ_NONE; unlock();
    if (g_vif) {
        if (kind == REQ_SCAN) {
            if (g_scan_running) {
                int want_preempt = 0;
                lock();
                g_scan_pending = 1;
                g_scan_pend_directed = g_scan_directed;
                g_scan_pend_ssid_len = g_scan_ssid_len;
                if (g_scan_ssid_len) memcpy(g_scan_pend_ssid, g_scan_ssid, g_scan_ssid_len);
                g_scan_pend_nfreqs = g_scan_nfreqs;
                if (g_scan_nfreqs) memcpy(g_scan_pend_freqs, g_scan_freqs, g_scan_nfreqs * sizeof(uint32_t));
                want_preempt = (!g_scan_active_targeted && (g_scan_nfreqs > 0u || g_scan_directed));
                unlock();
                if (want_preempt && g_ops && g_ops->cancel_hw_scan) {
                    lx_log(6, "wifi: preempting wildcard scan for targeted scan (%u ch)", (unsigned)g_scan_pend_nfreqs);
                    g_ops->cancel_hw_scan(g_hw, g_vif);
                }
            } else if (!g_scan_directed && !g_connect_waits && g_req.kind != REQ_CONNECT && g_nbss > 0 && yudi_awdl_hwdp_busy()) {
                g_scan_pending = 0;
                lx_log(6, "wifi: deferring bg scan during active AWDL HWDP transfer (cached %d networks)", g_nbss);
                if (nw_events.scan_done) nw_events.scan_done();
            } else {
                do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);
            }
        }
        else if (kind == REQ_CONNECT && g_scan_running) {
            g_scan_pending = 0;
            if (!g_connect_waits) { g_connect_waits = 1; g_ops->cancel_hw_scan(g_hw, g_vif); }
        }
        else if (kind == REQ_CONNECT) { g_scan_pending = 0; start_connect(); }
        if (g_connect_waits && !g_scan_running) { g_connect_waits = 0; start_connect(); }
        else if (g_scan_pending && !g_scan_running && !g_connect_waits) {
            lock();
            g_scan_pending = 0;
            g_scan_directed = g_scan_pend_directed;
            g_scan_ssid_len = g_scan_pend_ssid_len;
            if (g_scan_ssid_len) memcpy(g_scan_ssid, g_scan_pend_ssid, g_scan_ssid_len);
            g_scan_nfreqs = g_scan_pend_nfreqs;
            if (g_scan_nfreqs) memcpy(g_scan_freqs, g_scan_pend_freqs, g_scan_nfreqs * sizeof(uint32_t));
            unlock();
            if (!g_scan_directed && g_req.kind != REQ_CONNECT && g_nbss > 0 && yudi_awdl_hwdp_busy()) {
                lx_log(6, "wifi: deferring pending bg scan during active AWDL HWDP transfer (cached %d networks)", g_nbss);
                if (nw_events.scan_done) nw_events.scan_done();
            } else {
                do_scan(g_scan_directed ? g_scan_ssid : 0, g_scan_directed ? g_scan_ssid_len : 0);
            }
        }
    }
}

int main(void) {
    /* 1. Wildcard REQ_SCAN during active HWDP with cached BSS -> defers, fires scan_done once outside lock, no loop! */
    g_nbss = 3; g_awdl_hwdp_busy = 1; g_scan_directed = 0; g_scan_ssid_len = 0;
    g_req.kind = REQ_SCAN;
    nw_sta_run_sim();
    assert(g_do_scan_calls == 0 && g_scan_running == 0 && g_scan_done_calls == 1);
    nw_sta_run_sim(); /* second pump MUST NOT loop or fire scan_done again! */
    assert(g_do_scan_calls == 0 && g_scan_done_calls == 1);

    /* 2. Empty cache (g_nbss == 0) with HWDP busy -> runs real hardware do_scan() */
    g_nbss = 0; g_req.kind = REQ_SCAN;
    nw_sta_run_sim();
    assert(g_do_scan_calls == 1 && g_scan_running == 1);
    g_scan_running = 0;

    /* 3. Idle HWDP (yudi_awdl_hwdp_busy == 0) with cached BSS -> runs real hardware do_scan() */
    g_nbss = 3; g_awdl_hwdp_busy = 0; g_req.kind = REQ_SCAN;
    nw_sta_run_sim();
    assert(g_do_scan_calls == 2 && g_scan_running == 1);
    g_scan_running = 0;

    /* 4. P1-1: Directed SSID scan (g_scan_directed == 1) with HWDP busy & cached BSS -> MUST run do_scan()! */
    g_nbss = 3; g_awdl_hwdp_busy = 1; g_scan_directed = 1; g_scan_ssid_len = 10; memcpy(g_scan_ssid, "HiddenCorp", 10);
    g_req.kind = REQ_SCAN;
    nw_sta_run_sim();
    assert(g_do_scan_calls == 3 && g_do_scan_last_len == 10 && g_scan_running == 1);
    /* Also test pending-preemption: wildcard running -> directed arrives -> cancel_hw_scan -> scan finishes -> pending directed MUST run do_scan()! */
    g_scan_active_targeted = 0;
    g_req.kind = REQ_SCAN;
    nw_sta_run_sim();
    assert(g_cancel_calls == 1 && g_scan_pending == 1);
    g_scan_running = 0;
    nw_sta_run_sim();
    assert(g_do_scan_calls == 4 && g_do_scan_last_len == 10 && g_scan_running == 1);
    g_scan_running = 0;

    /* 5. Explicit REQ_CONNECT with HWDP busy -> runs start_connect() immediately */
    g_req.kind = REQ_CONNECT;
    nw_sta_run_sim();
    assert(g_connect_calls == 1);

    /* 6. do_scan() passive/DFS skip: active when yudi_awdl_is_active()==1 && len==0, NOT skipped for directed len>0 */
    const u32 chans[4] = { 0u, IEEE80211_CHAN_NO_IR, IEEE80211_CHAN_RADAR, 0u };
    C.state = NW_STA_IDLE; nw_wifi_stats.scans = 2u; g_awdl_active = 1;
    assert(do_scan_count_channels(chans, 4, 0u, 0u) == 2); /* wildcard skips passive/DFS */
    assert(do_scan_count_channels(chans, 4, 10u, 0u) == 4); /* directed keeps passive/DFS */

    puts("T_C10_NW_STA_SCAN_GUARD_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix="yudi_c10_scan_") as td:
            tdp = Path(td)
            src_c = tdp / "t_c10_scan.c"
            exe = tdp / "t_c10_scan"
            src_c.write_text(scan_harness, encoding="utf-8")
            subprocess.run(
                ["clang", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                 "-Wall", "-Wextra", "-Werror", str(src_c), "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("T_C10_NW_STA_SCAN_GUARD_PASS", res.stdout)

    def test_t_c11_peer_phy_caps_30s_sweep_and_data_first_mif_pacing(self) -> None:
        body = r"""
extern void yudi_awdl_get_peer_phy_caps(const uint8_t mac[6], uint16_t *ht_cap_out,
                                        uint8_t *mpdu_density_out, uint32_t *vht_cap_out);

static int g_c11_sync = 0, g_c11_td = 0, g_c11_tx_data = 0, g_c11_tx_mgmt = 0, g_c11_mif_cnt = 0;
static int g_c11_order_seq = 0, g_c11_first_data_seq = 0, g_c11_first_mgmt_seq = 0;

static int c11_sync(void *ctx, const uint8_t self_mac[6], uint32_t freq, uint8_t bw) {
    (void)ctx; (void)self_mac; (void)freq; (void)bw;
    g_c11_sync++;
    return 0;
}
static int c11_ensure(void *ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss) {
    (void)ctx; (void)peer_mac; (void)is_vht80; (void)max_nss;
    return 0;
}
static int c11_tx_data(void *ctx, const uint8_t *f, size_t len, uint8_t tid, int raw) {
    (void)ctx; (void)f; (void)len; (void)tid; (void)raw;
    g_c11_tx_data++;
    g_c11_order_seq++;
    if (!g_c11_first_data_seq) g_c11_first_data_seq = g_c11_order_seq;
    yudi_awdl_hw_dp_tx_compl_hook(0);
    return 0;
}
static int c11_tx_mgmt(void *ctx, const uint8_t *f, size_t len, int no_ack) {
    (void)ctx; (void)no_ack;
    g_c11_tx_mgmt++;
    g_c11_order_seq++;
    if (!g_c11_first_mgmt_seq) g_c11_first_mgmt_seq = g_c11_order_seq;
    /* AWDL Action subtype is at offset 24 + 6 = 30 (MIF == 3) */
    if (len >= 36u && f[24] == 127u && f[30] == 3u) g_c11_mif_cnt++;
    return 0;
}
static void c11_teardown(void *ctx) { (void)ctx; g_c11_td++; }

static const struct yudi_awdl_hw_dp_ops g_c11_ops = {
    c11_sync, c11_ensure, NULL, NULL, c11_tx_data, c11_tx_mgmt, c11_teardown
};

static void patch_psf_phy_caps(uint8_t *psf, size_t psf_len, uint16_t ht_cap, uint8_t raw_dens, uint32_t vht_cap) {
    size_t off = 40u;
    while (off + 3u <= psf_len) {
        uint8_t t = psf[off];
        uint16_t l = (uint16_t)(psf[off + 1u] | ((uint16_t)psf[off + 2u] << 8));
        if (off + 3u + l > psf_len) break;
        if (t == 0x07u && l >= 8u) {
            psf[off + 3u + 2u] = (uint8_t)(ht_cap & 0xffu);
            psf[off + 3u + 3u] = (uint8_t)(ht_cap >> 8);
            psf[off + 3u + 4u] = (uint8_t)((psf[off + 3u + 4u] & ~0x1cu) | ((raw_dens & 0x7u) << 2));
        } else if (t == 0x11u && l >= 14u) {
            /* NW_AWDL_TLV_IEEE80211_CNTNR: find EID 191 (VHT Caps IE, len 12) */
            size_t sub = 0u;
            while (sub + 2u <= l) {
                uint8_t eid = psf[off + 3u + sub];
                uint8_t elen = psf[off + 3u + sub + 1u];
                if (eid == 191u && elen == 12u && sub + 14u <= l) {
                    psf[off + 3u + sub + 2u] = (uint8_t)(vht_cap & 0xffu);
                    psf[off + 3u + sub + 3u] = (uint8_t)((vht_cap >> 8) & 0xffu);
                    psf[off + 3u + sub + 4u] = (uint8_t)((vht_cap >> 16) & 0xffu);
                    psf[off + 3u + sub + 5u] = (uint8_t)((vht_cap >> 24) & 0xffu);
                    break;
                }
                sub += 2u + elen;
            }
        }
        off += 3u + l;
    }
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0xc1, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0xc1, 0xaa, 0xbb, 0xcc, 0xdd };
    const uint8_t unk_mac[6]  = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_c11_ops, (void *)0x1);
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_IDLE; /* Standalone mode */
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    /* 1. Unknown peer defaults */
    uint16_t ht = 0; uint8_t dens = 0; uint32_t vht = 0;
    yudi_awdl_get_peer_phy_caps(unk_mac, &ht, &dens, &vht);
    assert(ht == 0x006fu && dens == 4u && vht == 0x03800030u);

    /* 2. Peer PHY caps sanitization:
     *    - raw_dens=0 (0 us) -> floored to 4 us; raw_dens=6 -> 8 us; raw_dens=7 -> 16 us
     *    - ht_cap without 0x0800 clears MAX_AMSDU_7935; with 0x0800 sets it; preserves STBC (0x0380)
     *    - vht_cap with MaxMPDU=3 (reserved) + BF/160MHz bits (0x001ff80c) + TX/RXSTBC (0x180)
     *      -> clamped to MaxMPDU=2, stripped BF/160MHz, preserved STBC: 0x038001b2! */
    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN");
    nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    peer->election.self_metric = 10u; peer->election.master_metric = 10u;

    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    patch_psf_phy_caps(psf, psf_len, 0x0180u /* no 0x0800, STBC=0x0180 */, 0u /* dens=0->floor 4 */,
                       0x001ff98fu /* MaxMPDU=3->2, 160MHz+BF stripped, STBC=0x180 preserved */);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    yudi_awdl_get_peer_phy_caps(peer_mac, &ht, &dens, &vht);
    assert(ht == (0x006fu | 0x0180u) && dens == 4u && vht == (0x03800030u | 2u | 0x0180u));

    /* Test dens=6 -> 8 us and ht_cap with 0x0800 + vht_cap with MaxMPDU=1 & no STBC */
    g_now_ms += 100u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    patch_psf_phy_caps(psf, psf_len, 0x0800u, 6u /* 8 us */, 0x001ff80du /* MaxMPDU=1, no STBC, BF/160MHz stripped */);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    yudi_awdl_get_peer_phy_caps(peer_mac, &ht, &dens, &vht);
    assert(ht == (0x006fu | 0x0800u) && dens == 8u && vht == (0x03800030u | 1u));

    /* 3. Data-first ordering + 220 ms burst MIF pacing vs 16 ms idle master MIF pacing */
    g_now_ms += 500u;
    g_c11_order_seq = g_c11_first_data_seq = g_c11_first_mgmt_seq = 0;
    uint8_t eth[128] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86u; eth[13] = 0xddu; eth[14] = 0x60u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_c11_first_data_seq > 0 && g_c11_first_mgmt_seq > 0 && g_c11_first_data_seq < g_c11_first_mgmt_seq);
    /* Active burst MIF pacing: send 1 packet every 50 ms for 150 ms -> MIF MUST NOT fire until >= 220 ms! */
    int mif_base = g_c11_mif_cnt;
    for (int k = 0; k < 3; k++) {
        g_now_ms += 50u;
        eth[20] = (uint8_t)(k + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
    }
    assert(g_c11_mif_cnt == mif_base);
    g_now_ms += 80u; /* total 230 ms >= 220 ms */
    eth[20] = 9u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_c11_mif_cnt == mif_base + 1);
    /* Idle master MIF pacing resumes at 16 ms (NW_AWDL_MIF_PERIOD_MS) when sent==0 && inflight==0 */
    g_now_ms += 20u;
    yudi_awdl_step();
    assert(g_c11_mif_cnt == mif_base + 2);

    /* 4. Standalone 30 s idle sweep + post-transfer refresh + peer_count==0 immediate yield */
    int td_base = g_c11_td;
    /* Advance 29 s idle (refreshing peer PSF every 2 s so peer stays alive): MUST NOT sweep before 30 s! */
    for (int s = 0; s < 14; s++) {
        g_now_ms += 2000u; /* 28,000 ms total */
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        yudi_awdl_step();
    }
    assert(g_c11_td == td_base);
    /* Send 1 data frame -> refreshes hwdp_last_sweep_ms! Even after 8s xfer_hold + 10s idle (18s < 30s), MUST NOT sweep! */
    eth[20] = 42u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    for (int s = 0; s < 9; s++) {
        g_now_ms += 2000u; /* 18,000 ms */
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        yudi_awdl_step();
    }
    assert(g_c11_td == td_base);
    /* Advance another 22 s idle (total 32 s after xfer_hold ended -> >= 30 s): MUST sweep once! */
    for (int s = 0; s < 11; s++) {
        g_now_ms += 2000u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        yudi_awdl_step();
    }
    assert(g_c11_td == td_base + 1);
    /* Let peer expire (> 5000 ms without PSF) -> peer_count==0 yields immediately! */
    g_now_ms += 6000u;
    yudi_awdl_step();
    assert(g_c11_td == td_base + 2);

    free(peer);
    puts("T_C11_PHY_CAPS_30S_SWEEP_DATA_FIRST_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c11_phy_sweep")
        self.assertIn("T_C11_PHY_CAPS_30S_SWEEP_DATA_FIRST_PASS", out)

    def test_t_c11_en0_suspend_resume_rollback_and_mtu_contracts(self) -> None:
        ref_dir, err = resolve_linux_ath11k_ref()
        if err:
            self.fail(err)
        if not ref_dir:
            self.skipTest("linux ath11k reference source not present")

        spec = importlib.util.spec_from_file_location("build_yudi_ath11k", ROOT / "scripts/build-yudi-ath11k.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        mac_c = mod.patch_ath11k_mac((ref_dir / "mac.c").read_text(encoding="utf-8"))

        # 1. Static contracts on sync_en0_suspend_locked, sync_wmi_burst_locked, force_resume_en0, and nw_sta coex hooks
        susp_fn = mac_c.split("static void yudi_ath11k_awdl_dp_sync_en0_suspend_locked(")[1].split("static void yudi_ath11k_awdl_dp_sync_wmi_burst_locked(")[0]
        # Resume path restores bcn=100 strictly BEFORE ath11k_mac_vdev_start(en0_arvif, ...)
        self.assertLess(susp_fn.index("WMI_VDEV_PARAM_BEACON_INTERVAL, 100u"),
                        susp_fn.index("ath11k_mac_vdev_start(en0_arvif, &dp->en0_susp_chanctx)"))
        # Suspend path never calls PEER_DELETE, PEER_ASSOC, or WMI_VDEV_INSTALL_KEY on en0
        for forbidden in ("ath11k_peer_delete", "ath11k_wmi_send_peer_assoc_cmd", "WMI_VDEV_INSTALL_KEY"):
            self.assertNotIn(forbidden, susp_fn)
        # WMI calls occur strictly after spin_unlock_bh(&ar->data_lock)
        self.assertLess(susp_fn.index("spin_unlock_bh(&ar->data_lock);"),
                        susp_fn.index("ath11k_mac_vdev_start("))
        self.assertIn("ath11k_mac_vdev_stop(en0_arvif)", susp_fn)
        self.assertIn("WRITE_ONCE(g_yudi_awdl_en0_suspended, 1);", susp_fn)
        self.assertIn("WRITE_ONCE(g_yudi_awdl_en0_suspended, 0);", susp_fn)

        burst_fn = mac_c.split("static void yudi_ath11k_awdl_dp_sync_wmi_burst_locked(")[1].split("int yudi_ath11k_en0_is_suspended(")[0]
        for tok in ("WMI_PDEV_PARAM_BURST_DUR, 8000", "WMI_PDEV_PARAM_BURST_ENABLE, 1",
                    "WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS, 1", "WMI_PDEV_PARAM_BURST_ENABLE, 0",
                    "WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS, 0"):
            self.assertIn(tok, burst_fn)

        td_fn = mac_c.split("static void yudi_ath11k_awdl_dp_teardown_locked(")[1].split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[0]
        self.assertLess(td_fn.index("yudi_ath11k_awdl_dp_sync_en0_suspend_locked(ar, dp, 0);"),
                        td_fn.index("ath11k_wmi_vdev_down(ar, vdev_id)"))
        self.assertIn("yudi_ath11k_awdl_dp_sync_wmi_burst_locked(ar, dp, false);", td_fn)

        build_py = (ROOT / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        for tok in (
            "extern int yudi_ath11k_en0_is_suspended(void);",
            "extern void yudi_ath11k_awdl_dp_force_resume_en0(void);",
            "if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0();",
            "&& !yudi_ath11k_en0_is_suspended()) send_queued();",
            "if (yudi_ath11k_en0_is_suspended()) { C.bmiss_at = 0; return; }",
        ):
            self.assertIn(tok, build_py)

        # 2. Real nw_sta.c + build-yudi-ath11k.py: do_scan() resumes suspended en0 BEFORE g_ops->hw_scan
        shared_sta = Path("/Users/apple/.gemini/antigravity/scratch/upstream/UniXNU-sheng/drivers/Ath12kWifi/src/nw_sta.c")
        scan_ch_blk = build_py.split("scan_ch_new = (")[1].split("assert scan_ch_old in sta")[0]
        self.assertIn("if (yudi_ath11k_en0_is_suspended()) yudi_ath11k_awdl_dp_force_resume_en0();", scan_ch_blk)
        if shared_sta.exists():
            sta_src = shared_sta.read_text(encoding="utf-8")
            do_scan_src = sta_src.split("static void do_scan(")[1].split("void nw_sta_scan_done(")[0]
            self.assertLess(
                do_scan_src.index("for (int b = 0; b < NUM_NL80211_BANDS; b++)"),
                do_scan_src.index("g_ops->hw_scan("),
            )

        # 3. ShengEthernet.cpp: ifnet_set_mtu(ifp, 1484u) strictly inside if (isAwdl) in attachToDataLinkLayer
        sheng_cpp = (ROOT / "package/ShengEthernet.cpp").read_text(encoding="utf-8")
        attach_fn = sheng_cpp.split("IOReturn attachToDataLinkLayer(")[1].split("OSDefineMetaClassAndStructors(ShengWifiInterface")[0]
        awdl_blk = attach_fn.split("if (isAwdl) {")[1]
        self.assertIn("ifnet_set_mtu(ifp, 1484u);", awdl_blk)
        self.assertNotIn("ifnet_set_mtu", attach_fn.split("if (isAwdl) {")[0])

        # 4. Extract & compile the REAL patched C functions from patch_ath11k_mac() under ASan/UBSan:
        #    - Verifies D1 (en0_susp_mode==2 channel-change restart resumes en0 BEFORE WMI_VDEV_RESTART
        #      and passes sarg.bcn_intval == 100u, NEVER 30000u while en0 is started)
        #    - Verifies D2 (cold bring-up under 0x18000000 sets dp->is_up=true BEFORE apply_post_up_locked
        #      so WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS==1 AND WMI_PDEV_PARAM_BURST_ENABLE==1 are sent,
        #      and teardown restores BURST_ENABLE==0 & DISABLE_DYN_BW_RTS==0)
        #    - Verifies 0 -> DOWN -> STOP -> 0, bcn=100 before ath11k_mac_vdev_start(en0),
        #      vdev_stop failure immediate rollback, and force_resume_en0()
        struct_blk = (
            "struct yudi_ath11k_awdl_dp_peer {"
            + mac_c.split("struct yudi_ath11k_awdl_dp_peer {")[1].split("static const u8 yudi_awdl_bss_mac")[0]
        )
        en0_ps_blk = (
            "static void yudi_ath11k_awdl_dp_sync_en0_ps_locked("
            + mac_c.split("static void yudi_ath11k_awdl_dp_sync_en0_ps_locked(")[1]
                   .split("static int yudi_ath11k_awdl_dp_delete_one_unicast_peer_locked(")[0]
        )
        susp_td_blk = (
            "static void yudi_ath11k_awdl_dp_sync_en0_suspend_locked("
            + mac_c.split("static void yudi_ath11k_awdl_dp_sync_en0_suspend_locked(")[1]
                   .split("static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(")[0]
        )
        post_sync_blk = (
            "static inline u32 yudi_ath11k_awdl_dp_sta_bcn_tu_locked("
            + mac_c.split("static inline u32 yudi_ath11k_awdl_dp_sta_bcn_tu_locked(")[1]
                   .split("static int yudi_ath11k_awdl_dp_ensure_peer(")[0]
        )

        harness_prefix = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define ETH_ALEN 6
#define YUDI_AWDL_HWDP_MAX_PEERS 16
#define GFP_KERNEL 0
#define NL80211_CHAN_WIDTH_20 0
#define NL80211_CHAN_WIDTH_80 1
#define IEEE80211_CHAN_RADAR 1
#define IEEE80211_CHAN_NO_IR 2
#define WMI_VDEV_TYPE_STA 2
#define WMI_VDEV_SUBTYPE_NONE 0
#define WMI_STA_PS_MODE_DISABLED 0
#define WMI_STA_PS_MODE_ENABLED 1
#define WMI_STA_PS_PARAM_INACTIVITY_TIME 1
#define WMI_STA_PS_PARAM_RX_WAKE_POLICY 2
#define WMI_STA_PS_RX_WAKE_POLICY_WAKE 0
#define WMI_STA_PS_PARAM_TX_WAKE_THRESHOLD 3
#define WMI_STA_PS_TX_WAKE_THRESHOLD_ALWAYS 0
#define WMI_STA_PS_PARAM_PSPOLL_COUNT 4
#define WMI_STA_PS_PSPOLL_COUNT_NO_MAX 0
#define WMI_VDEV_PARAM_BEACON_INTERVAL 10
#define WMI_VDEV_PARAM_DTIM_PERIOD 11
#define WMI_VDEV_PARAM_EARLY_RX_ADJUST_ENABLE 12
#define WMI_VDEV_PARAM_STA_QUICKKICKOUT 13
#define WMI_VDEV_PARAM_ROAM_FW_OFFLOAD 14
#define WMI_VDEV_PARAM_IS_POWER_COLLAPSE_ALLOWED 15
#define WMI_VDEV_PARAM_IS_AWAKE_ON_TXRX_ENABLED 16
#define WMI_VDEV_PARAM_BMISS_COUNT_MAX 17
#define WMI_VDEV_PARAM_BMISS_FIRST_BCNT 18
#define WMI_VDEV_PARAM_BMISS_FINAL_BCNT 19
#define WMI_VDEV_PARAM_BA_MODE 20
#define WMI_BA_MODE_BUFFER_SIZE_256 1
#define WMI_VDEV_PARAM_FEATURE_WMM 21
#define WMI_VDEV_PARAM_AMPDU_PER_AC 22
#define WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS 23
#define WMI_VDEV_PARAM_TX_ENCAP_TYPE 24
#define ATH11K_HW_TXRX_RAW 0
#define ATH11K_HW_TXRX_NATIVE_WIFI 1
#define WMI_PDEV_PARAM_DYNAMIC_BW 30
#define WMI_PDEV_PARAM_BURST_DUR 31
#define WMI_PDEV_PARAM_BURST_ENABLE 32
#define WMI_WMM_PARAM_TYPE_LEGACY 0
#define WMI_PEER_AUTHORIZE 1
#define WMI_HOST_VDEV_FLAGS_NON_MBSSID_AP 1
#define WMI_TLV_SERVICE_TDLS 1
#define WMI_TLV_SERVICE_NAN 2
#define WMI_TLV_SERVICE_NAN_DATA 3
#define ATH11K_FLAG_RECOVERY 0
#define ATH11K_FLAG_CRASH_FLUSH 1

#define READ_ONCE(x) (*(volatile typeof(x) *)&(x))
#define WRITE_ONCE(x, v) do { *(volatile typeof(x) *)&(x) = (v); } while (0)
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define rcu_access_pointer(p) (p)

struct list_head { struct list_head *next, *prev; };
static inline void INIT_LIST_HEAD(struct list_head *h) { h->next = h; h->prev = h; }
static inline void list_add_tail(struct list_head *n, struct list_head *h) {
    n->next = h; n->prev = h->prev; h->prev->next = n; h->prev = n;
}
static inline void list_del(struct list_head *e) { e->prev->next = e->next; e->next->prev = e->prev; e->next = e->prev = e; }
#define list_for_each_entry(pos, head, member) \
    for (pos = container_of((head)->next, typeof(*pos), member); \
         &pos->member != (head); \
         pos = container_of(pos->member.next, typeof(*pos), member))

static inline void ether_addr_copy(u8 *dst, const u8 *src) { memcpy(dst, src, ETH_ALEN); }
static inline bool ether_addr_equal(const u8 *a, const u8 *b) { return memcmp(a, b, ETH_ALEN) == 0; }
static inline bool is_valid_ether_addr(const u8 *a) { return (a[0] & 1u) == 0u && (a[0]|a[1]|a[2]|a[3]|a[4]|a[5]) != 0u; }
static inline void *kzalloc(size_t sz, int gfp) { (void)gfp; return calloc(1, sz); }
static inline void kfree(void *p) { free(p); }
static inline int test_bit(int nr, const unsigned long *addr) { return (int)((*addr >> nr) & 1UL); }
static inline void spin_lock_bh(int *l) { (*l)++; }
static inline void spin_unlock_bh(int *l) { (*l)--; }
static inline void mutex_lock(int *l) { (*l)++; }
static inline void mutex_unlock(int *l) { (*l)--; }
static inline void synchronize_rcu(void) {}
static inline void reinit_completion(int *c) { *c = 0; }
static inline void wake_up(int *w) { (void)w; }
#define ATH11K_VDEV_DELETE_TIMEOUT_HZ 1
static inline void idr_for_each(int *idr, void *fn, void *data) { (void)idr; (void)fn; (void)data; }
static inline void ath11k_mac_vif_txmgmt_idr_remove(void) {}
static inline void ath11k_mac_vif_unref(void) {}
static inline int wait_for_completion_timeout(int *c, int t) { (void)c; (void)t; return 1; }
static inline void yudi_awdl_set_hwdp_vdev_id(int id) { (void)id; }
#define ath11k_info(ab, fmt, ...) do { (void)(ab); } while (0)
#define ath11k_warn(ab, fmt, ...) do { (void)(ab); } while (0)

struct ieee80211_channel { int band; u32 center_freq; u32 flags; int max_power, max_reg_power, max_antenna_gain; };
struct cfg80211_chan_def { struct ieee80211_channel *chan; int width; u32 center_freq1, center_freq2; };
struct ieee80211_chanctx_conf { struct cfg80211_chan_def def; };
struct ieee80211_bss_conf { struct ieee80211_chanctx_conf *chanctx_conf; };
struct ieee80211_vif { struct ieee80211_bss_conf bss_conf; u8 drv_priv[256]; };
struct ieee80211_hw { int dummy; };
struct ath11k_pdev { u32 pdev_id; };
struct ath11k_wmi_ab { unsigned long svc_map[1]; };
struct ath11k_base;
struct ath11k {
    struct ath11k_base *ab;
    struct ieee80211_hw *hw;
    struct ath11k_pdev *pdev;
    struct list_head arvifs;
    int conf_mutex, data_lock, vdev_setup_done, vdev_delete_done, txmgmt_empty_waitq, txmgmt_idr;
    int num_started_vdevs, num_created_vdevs, num_tx_chains, num_rx_chains;
    u32 allocated_vdev_map;
};
struct ath11k_pdev_slot { struct ath11k *ar; };
struct ath11k_hal_params { int num_tx_rings; };
struct ath11k_hw_params { const struct ath11k_hal_params *hal_params; };
struct ath11k_dp_tx_ring { int tx_idr_lock, txbuf_idr; };
struct ath11k_dp { struct ath11k_dp_tx_ring tx_ring[1]; };
struct ath11k_base {
    int num_radios;
    struct ath11k_pdev_slot pdevs[1];
    unsigned long dev_flags;
    u64 free_vdev_map;
    struct ath11k_wmi_ab wmi_ab;
    struct ath11k_hw_params hw_params;
    struct ath11k_dp dp;
};
struct ath11k_vif {
    struct list_head list;
    struct ieee80211_vif *vif;
    u32 vdev_id, vdev_type, vdev_subtype, aid;
    u8 bssid[ETH_ALEN];
    bool awdl_dp, is_started, is_up, ps;
    struct ieee80211_chanctx_conf chanctx;
};
static inline struct ath11k_vif *ath11k_vif_to_arvif(struct ieee80211_vif *vif) {
    return (struct ath11k_vif *)vif->drv_priv;
}
struct wmi_wmm_ac { u32 aifs, cwmin, cwmax, txop; };
struct wmi_wmm_params_all_arg { struct wmi_wmm_ac ac_be, ac_bk, ac_vi, ac_vo; };
struct wmi_vdev_start_req_arg {
    u32 vdev_id, dtim_period, bcn_intval, pref_tx_streams, pref_rx_streams, mbssid_flags;
    bool hidden_ssid;
    struct { u32 freq, band_center_freq1, band_center_freq2, mode; bool chan_radar, passive; int min_power, max_power, max_reg_power, max_antenna_gain; } channel;
};

static const u32 ath11k_phymodes[2][2] = { { 1, 2 }, { 3, 4 } };
static const u8 yudi_awdl_bss_mac[ETH_ALEN] = { 0x00, 0x25, 0x00, 0xff, 0x94, 0x73 };
static struct ieee80211_channel g_ch_5745 = { 1, 5745, 0, 20, 20, 0 };
static struct ieee80211_channel g_ch_5220 = { 1, 5220, 0, 20, 20, 0 };

/* Test observability & fault injection */
static struct ath11k *g_primary_ar = NULL;
static int g_mock_rxcfg = 0;
static int g_fail_vdev_stop = 0;
static int g_op_seq = 0, g_bcn100_seq = 0, g_en0_start_seq = 0;
static u32 g_last_restart_bcn = 0;
static int g_restart_cnt = 0;
static int g_burst_dur_val = -1, g_burst_en_val = -1, g_rts_dis_val = -1;
static int g_en0_ps_val = -1;

static struct ath11k *yudi_ath11k_primary_ar(void) { return g_primary_ar; }
static int yudi_awdl_hwdp_rxcfg(void) { return g_mock_rxcfg; }
static int yudi_awdl_hwdp_raw_encap(void) { return (g_mock_rxcfg & 0x20) ? 1 : 0; }
static void yudi_ath11k_awdl_dp_scrub_mgmt_queue_locked(struct ath11k *ar, struct ieee80211_vif *vif) { (void)ar; (void)vif; }
static void yudi_ath11k_awdl_dp_delete_unicast_peers_locked(struct ath11k *ar, void *dp) { (void)ar; (void)dp; }
static void yudi_ath11k_awdl_dp_delete_anchor_peer_locked(struct ath11k *ar, void *dp) { (void)ar; (void)dp; }
static void ath11k_peer_cleanup(struct ath11k *ar, u32 vdev_id) { (void)ar; (void)vdev_id; }
static int ath11k_wmi_vdev_delete(struct ath11k *ar, u32 vdev_id) { (void)ar; (void)vdev_id; return 0; }
static int ath11k_wmi_set_sta_ps_param(struct ath11k *ar, u32 vdev_id, u32 p, u32 v) { (void)ar; (void)vdev_id; (void)p; (void)v; return 0; }
static int ath11k_wmi_set_peer_param(struct ath11k *ar, const u8 *m, u32 vdev_id, u32 p, u32 v) { (void)ar; (void)m; (void)vdev_id; (void)p; (void)v; return 0; }
static int ath11k_wmi_send_wmm_update_cmd_tlv(struct ath11k *ar, u32 vdev_id, struct wmi_wmm_params_all_arg *w, int t) { (void)ar; (void)vdev_id; (void)w; (void)t; return 0; }
static int yudi_ath11k_wmi_tdls_set_state(struct ath11k *ar, u32 vdev_id, u32 s) { (void)ar; (void)vdev_id; (void)s; return 0; }
static int yudi_ath11k_wmi_vdev_set_custom_aggr_size(struct ath11k *ar, u32 vdev_id, u32 t, u32 r, u32 b) { (void)ar; (void)vdev_id; (void)t; (void)r; (void)b; return 0; }
static int yudi_ath11k_awdl_dp_install_ap_bcn_locked(struct ath11k *ar, u32 vdev_id, const u8 *s, const u8 *b) { (void)ar; (void)vdev_id; (void)s; (void)b; return 0; }
static int yudi_ath11k_awdl_dp_send_peer_assoc_locked(struct ath11k *ar, struct ath11k_vif *av, u32 f, u8 bw, const u8 *m, u32 aid, bool n, bool v, u8 nss, bool auth) {
    (void)ar; (void)av; (void)f; (void)bw; (void)m; (void)aid; (void)n; (void)v; (void)nss; (void)auth; return 0;
}
static int ath11k_mac_vdev_setup_sync(struct ath11k *ar) { (void)ar; return 0; }
static int ath11k_wmi_pdev_set_ps_mode(struct ath11k *ar, u32 vdev_id, u32 mode) {
    (void)ar;
    if (vdev_id == 0) g_en0_ps_val = (int)mode;
    return 0;
}
static int ath11k_wmi_pdev_set_param(struct ath11k *ar, u32 param, u32 val, u32 pdev_id) {
    (void)ar; (void)pdev_id;
    if (param == WMI_PDEV_PARAM_BURST_DUR) g_burst_dur_val = (int)val;
    if (param == WMI_PDEV_PARAM_BURST_ENABLE) g_burst_en_val = (int)val;
    return 0;
}
static int ath11k_wmi_vdev_set_param_cmd(struct ath11k *ar, u32 vdev_id, u32 param, u32 val) {
    (void)ar; (void)vdev_id;
    if (param == WMI_VDEV_PARAM_BEACON_INTERVAL && val == 100u) { g_op_seq++; g_bcn100_seq = g_op_seq; }
    if (param == WMI_VDEV_PARAM_DISABLE_DYN_BW_RTS) g_rts_dis_val = (int)val;
    return 0;
}
static int ath11k_wmi_vdev_down(struct ath11k *ar, u32 vdev_id) { (void)ar; (void)vdev_id; return 0; }
static int ath11k_wmi_vdev_up(struct ath11k *ar, u32 vdev_id, u32 aid, const u8 *bssid, void *p1, u32 p2, u32 p3) {
    (void)ar; (void)vdev_id; (void)aid; (void)bssid; (void)p1; (void)p2; (void)p3; return 0;
}
static int ath11k_wmi_vdev_stop(struct ath11k *ar, u32 vdev_id) { (void)ar; (void)vdev_id; return 0; }
static int ath11k_wmi_vdev_start(struct ath11k *ar, struct wmi_vdev_start_req_arg *sarg, bool restart) {
    (void)ar;
    if (restart) {
        g_restart_cnt++;
        g_last_restart_bcn = sarg->bcn_intval;
    }
    return 0;
}
static int ath11k_mac_vdev_start(struct ath11k_vif *arvif, const struct ieee80211_chanctx_conf *ctx) {
    (void)ctx;
    g_op_seq++;
    if (arvif->vdev_id == 0) g_en0_start_seq = g_op_seq;
    g_primary_ar->num_started_vdevs++;
    return 0;
}
static int ath11k_mac_vdev_stop(struct ath11k_vif *arvif) {
    (void)arvif;
    if (g_fail_vdev_stop) return -EIO;
    if (g_primary_ar->num_started_vdevs > 0) g_primary_ar->num_started_vdevs--;
    return 0;
}
static void yudi_ath11k_awdl_dp_build_chandef(struct ieee80211_hw *hw, u32 freq, u8 bw, struct cfg80211_chan_def *def) {
    (void)hw;
    def->chan = (freq == 5220u) ? &g_ch_5220 : &g_ch_5745;
    def->width = (bw >= 80) ? NL80211_CHAN_WIDTH_80 : NL80211_CHAN_WIDTH_20;
    def->center_freq1 = freq;
    def->center_freq2 = 0;
}
"""

        harness_mid = r"""
static int yudi_ath11k_awdl_dp_create_vdev_locked(struct ath11k *ar, struct yudi_ath11k_awdl_dp *dp, const u8 self_mac[6]) {
    struct ieee80211_vif *vif = kzalloc(sizeof(*vif), GFP_KERNEL);
    struct ath11k_vif *arvif = ath11k_vif_to_arvif(vif);
    arvif->vif = vif;
    arvif->vdev_id = 1;
    arvif->vdev_type = WMI_VDEV_TYPE_STA;
    arvif->vdev_subtype = WMI_VDEV_SUBTYPE_NONE;
    arvif->awdl_dp = true;
    list_add_tail(&arvif->list, &ar->arvifs);
    dp->vif = vif;
    dp->vdev_id = 1;
    dp->is_ap = false;
    dp->is_p2p_client = false;
    ether_addr_copy(dp->self_mac, self_mac);
    ar->num_created_vdevs++;
    return 0;
}
static void yudi_ath11k_awdl_dp_apply_wmm_locked(struct ath11k *ar, struct yudi_ath11k_awdl_dp *dp, int rxcfg);
"""

        harness_main = r"""
int main(void) {
    static const struct ath11k_hal_params hal_p = { .num_tx_rings = 0 };
    struct ath11k_base ab = {0};
    ab.hw_params.hal_params = &hal_p;
    struct ath11k_pdev pdev = { .pdev_id = 0 };
    struct ieee80211_hw hw = {0};
    struct ath11k ar = {0};
    ar.ab = &ab; ar.hw = &hw; ar.pdev = &pdev;
    INIT_LIST_HEAD(&ar.arvifs);
    ab.num_radios = 1; ab.pdevs[0].ar = &ar;
    g_primary_ar = &ar;

    /* Create live en0 STA vdev (vdev_id=0) */
    struct ieee80211_vif en0_vif = {0};
    struct ieee80211_chanctx_conf en0_ctx = { .def = { .chan = &g_ch_5745, .width = NL80211_CHAN_WIDTH_80, .center_freq1 = 5745 } };
    en0_vif.bss_conf.chanctx_conf = &en0_ctx;
    struct ath11k_vif *en0 = ath11k_vif_to_arvif(&en0_vif);
    en0->vif = &en0_vif;
    en0->vdev_id = 0; en0->vdev_type = WMI_VDEV_TYPE_STA; en0->vdev_subtype = WMI_VDEV_SUBTYPE_NONE;
    en0->awdl_dp = false; en0->is_started = true; en0->is_up = true; en0->ps = false; en0->aid = 1;
    u8 ap_bssid[6] = { 0x00, 0x11, 0x22, 0x33, 0x44, 0x55 };
    ether_addr_copy(en0->bssid, ap_bssid);
    list_add_tail(&en0->list, &ar.arvifs);
    ar.num_started_vdevs = 1; ar.num_created_vdevs = 1;

    const u8 self_mac[6] = { 0x06, 0xaa, 0xbb, 0xcc, 0xdd, 0xee };

    /* D2 REPRO: Cold bring-up under 0x18000000 (WMI_BURST_PROT):
     * dp->is_up MUST be true BEFORE apply_post_up_locked so BOTH BURST_ENABLE=1 AND DISABLE_DYN_BW_RTS=1 fire! */
    g_mock_rxcfg = 0x18000000;
    assert(yudi_ath11k_awdl_dp_sync_vdev(&ab, self_mac, 5745u, 80u) == 0);
    assert(g_yudi_awdl_dp && g_yudi_awdl_dp->is_up && g_yudi_awdl_dp->wmi_burst_on);
    assert(g_burst_dur_val == 8000 && g_burst_en_val == 1 && g_rts_dis_val == 1);
    assert(yudi_ath11k_en0_is_suspended() == 0 && en0->is_up && en0->is_started);

    /* Teardown restores BURST_ENABLE=0 and DISABLE_DYN_BW_RTS=0 cleanly */
    yudi_ath11k_awdl_dp_teardown_locked(&ar);
    assert(g_burst_en_val == 0 && g_rts_dis_val == 0 && !g_yudi_awdl_dp->wmi_burst_on);

    /* D1 REPRO: Cold bring-up under 0x10000000 (EN0_SUSPEND_STOP):
     * en0 is stopped (num_started_vdevs == 1, AWDL bcn == 30000).
     * Then channel change 5745 -> 5220 via real sync_vdev() MUST resume en0 BEFORE WMI_VDEV_RESTART
     * AND pass sarg.bcn_intval == 100u (NEVER 30000u while en0 is started)! */
    g_mock_rxcfg = 0x10000000;
    g_bcn100_seq = g_en0_start_seq = g_restart_cnt = 0; g_last_restart_bcn = 0;
    assert(yudi_ath11k_awdl_dp_sync_vdev(&ab, self_mac, 5745u, 80u) == 0);
    assert(g_yudi_awdl_dp->en0_susp_mode == 2 && yudi_ath11k_en0_is_suspended() == 1);
    assert(!en0->is_started && !en0->is_up && ar.num_started_vdevs == 1);
    assert(g_yudi_awdl_dp->sta_bcn_tu == 30000u);

    assert(yudi_ath11k_awdl_dp_sync_vdev(&ab, self_mac, 5220u, 80u) == 0);
    assert(g_restart_cnt == 1);
    assert(g_last_restart_bcn == 100u); /* D1: MUST be 100u, NOT 30000u! */
    assert(g_bcn100_seq > 0 && g_en0_start_seq > 0 && g_bcn100_seq < g_en0_start_seq);
    assert(g_yudi_awdl_dp->en0_susp_mode == 2 && yudi_ath11k_en0_is_suspended() == 1);

    /* force_resume_en0() resumes en0 cleanly: bcn=100 strictly BEFORE vdev_start(en0), PS restored */
    g_bcn100_seq = g_en0_start_seq = 0;
    yudi_ath11k_awdl_dp_force_resume_en0();
    assert(yudi_ath11k_en0_is_suspended() == 0 && g_yudi_awdl_dp->en0_susp_mode == 0);
    assert(en0->is_started && en0->is_up && ar.num_started_vdevs == 2 && g_en0_ps_val == WMI_STA_PS_MODE_DISABLED);
    assert(g_bcn100_seq > 0 && g_en0_start_seq > 0 && g_bcn100_seq < g_en0_start_seq);

    /* Cycle 12: Mode 1 (EN0_SUSPEND_DOWN) is retired as strict no-op; Mode 2 vdev_stop error immediate rollback */
    yudi_ath11k_awdl_dp_sync_en0_suspend_locked(&ar, g_yudi_awdl_dp, 1);
    assert(g_yudi_awdl_dp->en0_susp_mode == 0 && en0->is_up && en0->is_started && yudi_ath11k_en0_is_suspended() == 0);
    g_fail_vdev_stop = 1;
    yudi_ath11k_awdl_dp_sync_en0_suspend_locked(&ar, g_yudi_awdl_dp, 2);
    assert(g_yudi_awdl_dp->en0_susp_mode == 0 && yudi_ath11k_en0_is_suspended() == 0);
    assert(en0->is_up && en0->is_started && g_en0_ps_val == WMI_STA_PS_MODE_DISABLED);
    g_fail_vdev_stop = 0;

    yudi_ath11k_awdl_dp_teardown_locked(&ar);
    free(g_yudi_awdl_dp);
    g_yudi_awdl_dp = NULL;
    puts("T_C11_REAL_MAC_SUSPEND_D1_D2_D3_PASS");
    return 0;
}
"""
        real_c = "\n".join([harness_prefix, struct_blk, en0_ps_blk, susp_td_blk, harness_mid, post_sync_blk, harness_main])
        with tempfile.TemporaryDirectory(prefix="yudi_c11_coex_") as td:
            tdp = Path(td)
            src_c = tdp / "t_c11_real_mac.c"
            exe = tdp / "t_c11_real_mac"
            src_c.write_text(real_c, encoding="utf-8")
            subprocess.run(
                ["clang", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                 "-Wall", "-Wextra", "-Wno-unused-function", "-Werror", str(src_c), "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("T_C11_REAL_MAC_SUSPEND_D1_D2_D3_PASS", res.stdout)

    def test_t_c12_hw_wmi_config_and_mode1_retire(self) -> None:
        # 1. Cycle 12B: patch_ath11k_hw() reverted so gen/hw.c stays an untouched upstream symlink (3/3/1 defaults);
        #    read-only offld=%u/%u tdls_v=%u log preserved in awdl_dp: vdev=%d up.
        build_py = (ROOT / "scripts/build-yudi-ath11k.py").read_text(encoding="utf-8")
        self.assertNotIn("def patch_ath11k_hw(", build_py)
        self.assertNotIn("patch_ath11k_hw(", build_py)
        self.assertIn("offld=%u/%u tdls_v=%u", build_py)
        self.assertIn("ab->wmi_ab.wlan_resource_config.num_offload_peers", build_py)
        self.assertIn("ab->wmi_ab.wlan_resource_config.num_offload_reorder_buffs", build_py)
        self.assertIn("ab->wmi_ab.wlan_resource_config.num_tdls_vdevs", build_py)

        # 2. coex_mode == 1 (0x08000000 EN0_SUSPEND_DOWN) retired as strict no-op
        radio_c = (ROOT / "drivers/YudiAth11k/YudiAwdlRadio.c").read_text(encoding="utf-8")
        self.assertNotIn("YUDI_AWDL_RXCFG_EN0_SUSPEND_DOWN", radio_c)
        self.assertIn("YUDI_AWDL_RXCFG_EN0_SUSPEND_STOP = 0x10000000", radio_c)
        self.assertIn("if (want_mode != 0u && want_mode != 2u)\n\t\twant_mode = 0u;", build_py)
        self.assertNotIn("coex_mode == 1u || coex_mode == 2u", build_py)
        self.assertIn("u8 want_susp = (coex_mode == 2u) ? 2u : 0u;", build_py)

        # 3. nw_sta_coex_busy() and nw_sta_run() synchronized via shared yudi_sta_can_defer_bg_scan()
        self.assertIn("return (C.state == NW_STA_UP) ? yudi_awdl_hwdp_scan_defer() : yudi_awdl_hwdp_busy();", build_py)
        coex_blk = build_py.split("int nw_sta_coex_busy(void) {")[1].split("}")[0]
        self.assertIn("yudi_sta_can_defer_bg_scan(g_scan_directed)", coex_blk)

    def test_t_c12_scan_defer_order_ba_immunity_and_stale_2500(self) -> None:
        body = r"""
extern int yudi_awdl_hwdp_scan_defer(void);
extern int yudi_awdl_dp_rx_eth_hook(const uint8_t *eth, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag);
extern void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]));

static int g_c12_sync = 0, g_c12_ensure = 0, g_c12_tx = 0, g_c12_td = 0, g_c12_addba = 0, g_c12_reset = 0;
static int g_c12_sync_fn(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c; (void)m; (void)f; (void)bw; g_c12_sync++; yudi_awdl_set_hwdp_vdev_id(2); return 0;
}
static int g_c12_ensure_fn(void *c, const uint8_t m[6], int vht, uint8_t nss) {
    (void)c; (void)m; (void)vht; (void)nss; g_c12_ensure++; return 0;
}
static int g_c12_reset_fn(void *c, const uint8_t m[6]) { (void)c; (void)m; g_c12_reset++; return 0; }
static int g_c12_tx_data_fn(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c; (void)f; (void)l; (void)tid; (void)raw; g_c12_tx++; yudi_awdl_hw_dp_tx_compl_hook(0); return 0;
}
static int g_c12_tx_mgmt_fn(void *c, const uint8_t *f, size_t l, int na) { (void)c; (void)f; (void)l; (void)na; return 0; }
static void g_c12_td_fn(void *c) { (void)c; g_c12_td++; yudi_awdl_set_hwdp_vdev_id(-1); }
static int g_c12_addba_fn(void *c, const uint8_t m[6]) { (void)c; (void)m; g_c12_addba++; return 0; }

static const struct yudi_awdl_hw_dp_ops g_c12_ops = {
    g_c12_sync_fn, g_c12_ensure_fn, g_c12_reset_fn, NULL, g_c12_tx_data_fn, g_c12_tx_mgmt_fn, g_c12_td_fn
};

/* Mirror of patched nw_sta_coex_busy() from scripts/build-yudi-ath11k.py */
static int sim_nw_sta_coex_busy(int scan_running, int connect_waits, int req_kind, int scan_directed, int nbss, int sta_state) {
    int scan_busy = (req_kind == 1 /* REQ_SCAN */) &&
        !(!scan_directed && !connect_waits && nbss > 0 && yudi_awdl_hwdp_scan_defer());
    return scan_running || connect_waits || scan_busy ||
        req_kind == 2 /* REQ_CONNECT */ || (sta_state >= NW_STA_AUTH && sta_state != NW_STA_UP);
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0xc2, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer1_mac[6] = { 0x02, 0xc2, 0xaa, 0xbb, 0xcc, 0x01 };
    const uint8_t peer2_mac[6] = { 0x02, 0xc2, 0xaa, 0xbb, 0xcc, 0x02 };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_c12_ops, (void *)0x1);
    yudi_awdl_register_hw_dp_addba(g_c12_addba_fn);
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_UP;
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *p1 = (struct nw_awdl_proto *)calloc(1, sizeof *p1);
    struct nw_awdl_proto *p2 = (struct nw_awdl_proto *)calloc(1, sizeof *p2);
    assert(nw_awdl_proto_init(p1, peer1_mac, g_now_ms) == 0);
    assert(nw_awdl_proto_init(p2, peer2_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(p1, "CN"); nw_awdl_proto_set_vht80(p1, true, false);
    nw_awdl_proto_set_enabled(p1, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    nw_awdl_proto_set_country(p2, "CN"); nw_awdl_proto_set_vht80(p2, true, false);
    nw_awdl_proto_set_enabled(p2, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(p1, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* 1. AT-1: Active HWDP transfer + >250ms quiet pause -> hwdp_busy==0 BUT hwdp_scan_defer==1!
     *    Non-directed bg scan yields coex_busy==0; directed / nbss==0 / running / connect_waits / REQ_CONNECT / AUTH yield 1. */
    uint8_t eth[600] = {0};
    memcpy(eth, peer1_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86u; eth[13] = 0xddu; eth[14] = 0x60u; eth[20] = 6u; /* IPv6 TCP payload > 512 B */
    for (int i = 0; i < 16; i++) {
        eth[30] = (uint8_t)(i + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    assert(g_c12_sync == 1 && g_c12_tx == 16);
    g_now_ms += 400u; /* > 250 ms since last_data_ms, still well inside 2500 ms STA xfer hold */
    assert(yudi_awdl_hwdp_busy() == 0);
    assert(yudi_awdl_hwdp_scan_defer() == 1);
    assert(sim_nw_sta_coex_busy(0, 0, 1 /* REQ_SCAN */, 0, 5, NW_STA_UP) == 0); /* Deferrable bg scan! */
    assert(sim_nw_sta_coex_busy(0, 0, 1 /* REQ_SCAN */, 1, 5, NW_STA_UP) == 1); /* Directed scan */
    assert(sim_nw_sta_coex_busy(0, 0, 1 /* REQ_SCAN */, 0, 0, NW_STA_UP) == 1); /* Empty BSS cache */
    assert(sim_nw_sta_coex_busy(1, 0, 0, 0, 5, NW_STA_UP) == 1); /* scan_running */
    assert(sim_nw_sta_coex_busy(0, 1, 0, 0, 5, NW_STA_UP) == 1); /* connect_waits */
    assert(sim_nw_sta_coex_busy(0, 0, 2 /* REQ_CONNECT */, 0, 5, NW_STA_UP) == 1);
    assert(sim_nw_sta_coex_busy(0, 0, 0, 0, 5, NW_STA_AUTH) == 1);
    /* Verify step() does NOT tear down HWDP when coex_busy == 0 */
    g_coex_busy = sim_nw_sta_coex_busy(0, 0, 1, 0, 5, NW_STA_UP);
    yudi_awdl_step();
    assert(g_c12_td == 0 && g_c12_addba == 1); /* Also opened BA try #1 after +50 ms settle! */

    /* 2. Small (<512 B) non-ctrl RX while hwdp_active==1 extends hwdp_xfer_hold_until_ms! */
    g_now_ms += 1800u; /* 2200 ms since TX; 300 ms left in original 2500 ms hold */
    uint8_t small_rx[120] = {0};
    memcpy(small_rx, self_mac, 6); memcpy(small_rx + 6, peer1_mac, 6);
    small_rx[12] = 0x86u; small_rx[13] = 0xddu; small_rx[14] = 0x60u;
    small_rx[20] = 17u; /* UDP non-ctrl */
    small_rx[54] = 0x10; small_rx[55] = 0x00; small_rx[56] = 0x20; small_rx[57] = 0x00;
    assert(yudi_awdl_dp_rx_eth_hook(small_rx, sizeof small_rx, -40, 5745u, 3) == 1);
    g_now_ms += 1000u; /* 3200 ms since TX (> original 2500 ms), only 1000 ms since small RX (< 2500 ms) */
    assert(yudi_awdl_hwdp_scan_defer() == 1);
    assert(sim_nw_sta_coex_busy(0, 0, 1, 0, 5, NW_STA_UP) == 0);

    /* 3. AT-2: Multi-peer BA reset on brand-new 2nd peer allocation while !txr_ampdu_seen */
    /* Exhaust peer1 tries 2..6 (Cycle 12B cap = 6 tries) */
    for (int t = 2; t <= 6; t++) {
        if (t > 2) g_now_ms += 1600u;
        assert(nw_awdl_proto_build_psf(p1, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        eth[30] = (uint8_t)(80 + t);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
        assert(g_c12_addba == t);
    }
    g_now_ms += 1600u;
    assert(nw_awdl_proto_build_psf(p1, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    eth[30] = 99u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_c12_addba == 6); /* Capped at 6 tries for peer1 */
    /* Now peer2 arrives and sends 16 frames -> brand-new slot resets tries=0 & next_open=0! */
    assert(nw_awdl_proto_build_psf(p2, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    memcpy(eth, peer2_mac, 6);
    for (int i = 0; i < 16; i++) {
        eth[30] = (uint8_t)(120 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    g_now_ms += 60u;
    yudi_awdl_step();
    assert(g_c12_addba >= 7); /* New peer2 got fresh BA trigger! */

    /* 4. Post-hold non-starvation: after 2500 ms hold expires, scan_defer drops to 0 -> bg scan runs! */
    g_now_ms += 2600u;
    assert(yudi_awdl_hwdp_scan_defer() == 0);
    assert(sim_nw_sta_coex_busy(0, 0, 1, 0, 5, NW_STA_UP) == 1);

    /* 5. TX stale 2500 ms boundary: queued frame survives at +2400 ms, pruned at +2600 ms */
    g_coex_busy = 1; yudi_awdl_step(); /* pause HWDP so TX stays queued */
    memcpy(eth, peer1_mac, 6);
    eth[30] = 201u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    g_now_ms += 2400u;
    eth[30] = 202u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    char diag[640] = {0};
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "stale=0") != NULL);
    g_now_ms += 2600u;
    eth[30] = 203u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    assert(nw_wifi_awdl_diag_text(diag, sizeof diag) == 0);
    assert(strstr(diag, "stale=2") != NULL);

    free(p1); free(p2);
    puts("T_C12_SCAN_DEFER_BA_IMMUNITY_STALE_2500_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c12_scan_ba")
        self.assertIn("T_C12_SCAN_DEFER_BA_IMMUNITY_STALE_2500_PASS", out)

    def test_t_c12_wifi_awdl_ll6_resync_on_already_sync(self) -> None:
        wifi_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")
        disp = wifi_cpp.split("int dispatchAwdlRequest(")[1].split("int awdlIoctlRequest(")[0]
        # Must call sheng_ethernet_awdl_sync_ll6(1) strictly AFTER IOLockUnlock(gAwdlLock)
        self.assertLess(disp.index("IOLockUnlock(gAwdlLock);"), disp.index("sheng_ethernet_awdl_sync_ll6(1);"))
        for tok in (
            "SHENG_A80211_AWDL_SYNC_ENABLED",
            "SHENG_A80211_AWDL_OPER_MODE",
            "SHENG_A80211_AWDL_ELECTION_PARAMS",
            "SHENG_A80211_AWDL_PEER_TRAFFIC",
        ):
            self.assertIn(tok, disp.split("IOLockUnlock(gAwdlLock);")[1].split("drainAwdlNodes();")[0])

        # ASan/UBSan C++17 behavioral verification of AT-3 gating matrix
        harness = r"""
#include <assert.h>
#include <cstdint>
#include <cstdio>

enum {
    T_SYNC_ENABLED = 200,
    T_OPER_MODE = 201,
    T_ELECTION_PARAMS = 202,
    T_PEER_TRAFFIC = 203,
    T_PEER_PRESENCE = 204,
};

static int g_lock_held = 0;
static int g_sync_calls = 0;
static void mock_sync_ll6(int ensure_up) {
    assert(g_lock_held == 0);
    assert(ensure_up == 1);
    g_sync_calls++;
}

static void dispatch_sim(uint8_t wasSync, uint8_t nowSync, bool isSet, int rc, int req_type) {
    g_lock_held = 1;
    /* ... sheng_awdl_handle_ioctl ... */
    g_lock_held = 0;
    if (nowSync &&
        (!wasSync ||
         (isSet && rc == 0 &&
          (req_type == T_SYNC_ENABLED ||
           req_type == T_OPER_MODE ||
           req_type == T_ELECTION_PARAMS ||
           req_type == T_PEER_TRAFFIC)))) {
        mock_sync_ll6(1);
    }
}

int main() {
    /* 1. Already-sync SET rc==0 on all 4 control types MUST call sync_ll6(1) outside lock */
    dispatch_sim(1, 1, true, 0, T_SYNC_ENABLED);
    dispatch_sim(1, 1, true, 0, T_OPER_MODE);
    dispatch_sim(1, 1, true, 0, T_ELECTION_PARAMS);
    dispatch_sim(1, 1, true, 0, T_PEER_TRAFFIC);
    assert(g_sync_calls == 4);

    /* 2. Negative cases: nowSync==0, GET poll (isSet==false), failed SET (rc!=0), non-matching SET type */
    dispatch_sim(1, 0, true, 0, T_SYNC_ENABLED);
    dispatch_sim(0, 0, true, 0, T_OPER_MODE);
    dispatch_sim(1, 1, false, 0, T_SYNC_ENABLED);
    dispatch_sim(1, 1, false, 0, T_PEER_TRAFFIC);
    dispatch_sim(1, 1, true, -22, T_OPER_MODE);
    dispatch_sim(1, 1, true, 0, T_PEER_PRESENCE);
    assert(g_sync_calls == 4);

    /* 3. Rising edge (!wasSync && nowSync) still triggers */
    dispatch_sim(0, 1, true, 0, T_PEER_PRESENCE);
    assert(g_sync_calls == 5);

    std::puts("T_C12_WIFI_AWDL_LL6_RESYNC_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix="yudi_c12_ll6_") as td:
            tdp = Path(td)
            src = tdp / "t_c12_ll6.cpp"
            exe = tdp / "t_c12_ll6"
            src.write_text(harness, encoding="utf-8")
            subprocess.run(
                ["clang++", "-std=c++17", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                 "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("T_C12_WIFI_AWDL_LL6_RESYNC_PASS", res.stdout)

    def test_t_c12b_passive_addba_catch_ping6_nonburn_and_amsdu_guard(self) -> None:
        body = r"""
extern int yudi_awdl_dp_rx_eth_hook(const uint8_t *eth, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag);
extern void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]));

static int g_b_sync = 0, g_b_tx = 0, g_b_addba = 0;
static int b_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c; (void)m; (void)f; (void)bw; g_b_sync++; yudi_awdl_set_hwdp_vdev_id(2); return 0;
}
static int b_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c; (void)m; (void)vht; (void)nss; return 0; }
static int b_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c; (void)f; (void)l; (void)tid; (void)raw; g_b_tx++; yudi_awdl_hw_dp_tx_compl_hook(0); return 0;
}
static int b_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c; (void)f; (void)l; (void)na; return 0; }
static void b_td(void *c) { (void)c; yudi_awdl_set_hwdp_vdev_id(-1); }
static int b_addba(void *c, const uint8_t m[6]) { (void)c; (void)m; g_b_addba++; return 0; }
static const struct yudi_awdl_hw_dp_ops g_b_ops = { b_sync, b_ensure, NULL, NULL, b_tx, b_mgmt, b_td };

static void make_addba_resp(uint8_t out[33], const uint8_t da[6], const uint8_t sa[6], uint8_t tok) {
    memset(out, 0, 33);
    out[0] = 0xd0u;
    memcpy(out + 4, da, 6); memcpy(out + 10, sa, 6); memcpy(out + 16, yudi_awdl_bssid, 6);
    out[24] = 3u; out[25] = 1u; out[26] = tok;
    uint16_t bap = (uint16_t)((1u << 1) | (0u << 2) | (64u << 6));
    out[29] = (uint8_t)(bap & 0xffu); out[30] = (uint8_t)(bap >> 8);
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0x2b, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0x2b, 0xaa, 0xbb, 0xcc, 0xdd };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_b_ops, (void *)0x1);
    yudi_awdl_register_hw_dp_addba(b_addba);
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_UP;
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN"); nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    uint8_t eth[600] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86u; eth[13] = 0xddu; eth[14] = 0x60u; eth[20] = 6u;

    /* 1. Ping6 non-burn: 10 frames (< 16) over 500 ms -> rxf stays 4, addba == 0 */
    for (int i = 0; i < 10; i++) {
        eth[30] = (uint8_t)(i + 1);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
        g_now_ms += 50u;
    }
    assert(g_last_rxf_mode == 4 && g_b_addba == 0);

    /* 2. AT-1 + D1 regression: Same-step passive ADDBA_RESP catch (300 ms, 0 WMI_ADDBA_SEND).
     *    Sending 1 unicast TX (tx_pkts == 11 < 16) during the open passive catch window MUST NOT trigger
     *    standalone burst #1 WMI_ADDBA_SEND or stretch rxf=0 from 300 ms to 500 ms! */
    uint8_t resp[33];
    make_addba_resp(resp, self_mac, peer_mac, 1u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0 && g_b_addba == 0); /* Opened on exact same step with ZERO WMI_ADDBA_SEND! */
    eth[30] = 11u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    g_now_ms += 290u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0 && g_b_addba == 0); /* Still open at +290 ms, zero WMI_ADDBA_SEND */
    g_now_ms += 20u; /* +310 ms > 300 ms */
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4 && g_b_addba == 0); /* Closed cleanly at +310 ms (NOT stretched to 500 ms!) */

    /* Flood 50 ADDBA_RESP at 50 ms spacing + 50 at 2000 ms spacing while HWDP stays live -> total rxf=0 catches MUST be capped at 4! */
    uint8_t keep_rx[120] = {0};
    memcpy(keep_rx, self_mac, 6); memcpy(keep_rx + 6, peer_mac, 6);
    keep_rx[12] = 0x86u; keep_rx[13] = 0xddu; keep_rx[14] = 0x60u; keep_rx[20] = 17u;
    int catch_opens = 1; /* already opened #1 above */
    int prev_rxf = g_last_rxf_mode;
    for (int i = 0; i < 100; i++) {
        g_now_ms += (i < 50) ? 50u : 1500u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        assert(yudi_awdl_dp_rx_eth_hook(keep_rx, sizeof keep_rx, -40, 5745u, 3) == 1);
        make_addba_resp(resp, self_mac, peer_mac, (uint8_t)(2 + (i & 0x7f)));
        (void)yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1);
        yudi_awdl_step();
        if (prev_rxf != 0 && g_last_rxf_mode == 0) catch_opens++;
        prev_rxf = g_last_rxf_mode;
        if (i >= 50) {
            g_now_ms += 350u;
            yudi_awdl_step();
            prev_rxf = g_last_rxf_mode;
        }
    }
    assert(catch_opens == 4 && g_b_addba == 0);

    /* 3. AT-1 Negative gates: NO_BA_RXF_WIN (0x400000) and rxf_ovr=2 (0x2000) block passive catch */
    g_coex_busy = 1; yudi_awdl_step(); g_coex_busy = 0; /* clean reset */
    g_now_ms += 100u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step(); /* ingest PSF -> peer_count == 1 */
    eth[30] = 55u; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    nw_wifi_awdl_rxcfg(1, 0x400000);
    make_addba_resp(resp, self_mac, peer_mac, 33u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4);
    nw_wifi_awdl_rxcfg(1, 0x2000);
    make_addba_resp(resp, self_mac, peer_mac, 34u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 3);
    nw_wifi_awdl_rxcfg(1, 0);

    /* 4. AT-1 aggr_already_live (amp >= 2.5, dm >= 32, even with < 8 MSDUs/PPDU) suppresses further WMI_ADDBA_SEND & passive catch */
    for (int i = 0; i < 16; i++) {
        eth[30] = (uint8_t)(60 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    g_now_ms += 60u;
    yudi_awdl_step();
    assert(g_b_addba == 1 && g_last_rxf_mode == 0); /* Try #1 */
    g_now_ms += 550u;
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4);
    /* Feed 10 PPDUs x 4 MSDUs = 40 MSDUs (amp=4.0 >= 2.5, < 8/PPDU so txr_ampdu_seen stays 0!) */
    for (uint32_t p = 1u; p <= 10u; p++) {
        for (int m = 0; m < 4; m++) {
            yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0x8000u + p, 5u, 1u, 1, 2u, 9u, 2u, 1u);
        }
    }
    g_now_ms += 1600u;
    make_addba_resp(resp, self_mac, peer_mac, 44u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 4 && g_b_addba == 1); /* Both passive catch & try #2 suppressed by aggr_already_live! */

    /* 5. Singleton re-arm (tries==6, dm>=64, amp<=1.25, 5000 ms cadence, max 4 rearms) */
    g_coex_busy = 1; yudi_awdl_step(); g_coex_busy = 0; /* clean reset */
    g_now_ms += 100u;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    for (int i = 0; i < 16; i++) {
        eth[30] = (uint8_t)(100 + i);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    }
    yudi_awdl_step();
    g_now_ms += 60u;
    yudi_awdl_step();
    int base_ab = g_b_addba; /* Try #1 just fired */
    for (int t = 2; t <= 6; t++) {
        g_now_ms += 1550u;
        assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
        assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
        eth[30] = (uint8_t)(120 + t);
        assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
        yudi_awdl_step();
    }
    assert(g_b_addba == base_ab + 5); /* 6 tries exhausted */
    uint32_t ppdu = 0x9000u;
    for (int r = 1; r <= 5; r++) {
        /* 64 singleton completions (amp = 1.0 <= 1.25) + 5100 ms elapsed */
        for (int k = 0; k < 64; k++) {
            yudi_awdl_hw_dp_tx_compl_ext_hook(0, ++ppdu, 5u, 1u, 1, 2u, 9u, 2u, 1u);
        }
        for (int s = 0; s < 3; s++) {
            g_now_ms += 1700u;
            assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
            assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
            eth[30] = (uint8_t)(150 + r * 4 + s);
            assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
            yudi_awdl_step();
        }
    }
    /* Exactly 4 singleton rearms allowed (5th capped)! */
    assert(g_b_addba == base_ab + 5 + 4);

    /* 6. D2 regression: After amp >= 2.5 (40/10, txr_ampdu_seen==0), passive ADDBA_RESP catch MUST still fire
     *    after ALL 3 non-teardown resets: (a) kickout, (b) HT20->VHT80 upgrade, (c) brand-new Peer 2 alloc! */
    g_coex_busy = 1; yudi_awdl_step(); g_coex_busy = 0; /* clean HWDP reset */
    g_now_ms += 6000u; yudi_awdl_step(); /* expire old VHT80 peer so (b) starts genuinely HT20 */
    nw_awdl_proto_set_vht80(peer, false, false); /* start HT20 so (b) triggers real upgrade */
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    eth[30] = 210u; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step();
    assert(g_last_rxf_mode == 4);
    /* (a) After amp=4.0 burst -> kickout -> passive ADDBA_RESP catch MUST open rxf=0! */
    for (uint32_t p = 0u; p < 10u; p++) {
        ++ppdu;
        for (int m = 0; m < 4; m++) yudi_awdl_hw_dp_tx_compl_ext_hook(0, ppdu, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    assert(yudi_awdl_hw_dp_peer_kickout_hook(peer_mac) == 1);
    yudi_awdl_step();
    eth[30] = 211u; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step(); /* re-ensure HT20 peer */
    make_addba_resp(resp, self_mac, peer_mac, 71u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0);
    g_now_ms += 310u; yudi_awdl_step(); assert(g_last_rxf_mode == 4);

    /* (b) After amp=4.0 burst -> HT20->VHT80 upgrade -> passive ADDBA_RESP catch MUST open rxf=0! */
    for (uint32_t p = 0u; p < 10u; p++) {
        ++ppdu;
        for (int m = 0; m < 4; m++) yudi_awdl_hw_dp_tx_compl_ext_hook(0, ppdu, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    nw_awdl_proto_set_vht80(peer, true, false);
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();
    eth[30] = 212u; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0); yudi_awdl_step(); /* triggers was_ready upgrade reset */
    make_addba_resp(resp, self_mac, peer_mac, 72u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0);
    g_now_ms += 310u; yudi_awdl_step(); assert(g_last_rxf_mode == 4);

    /* (c) After amp=4.0 burst -> brand-new Peer 2 alloc -> passive ADDBA_RESP catch MUST open rxf=0! */
    for (uint32_t p = 0u; p < 10u; p++) {
        ++ppdu;
        for (int m = 0; m < 4; m++) yudi_awdl_hw_dp_tx_compl_ext_hook(0, ppdu, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    const uint8_t peer2_mac[6] = { 0x02, 0x2b, 0xaa, 0xbb, 0xcc, 0xfe };
    make_addba_resp(resp, self_mac, peer2_mac, 73u);
    assert(yudi_awdl_dp_rx_dot11_hook(resp, sizeof resp, -40, 5745u, 1) == 1);
    yudi_awdl_step();
    assert(g_last_rxf_mode == 0);

    free(peer);
    puts("T_C12B_PASSIVE_CATCH_PING6_AMSDU_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c12b_ba_catch")
        self.assertIn("T_C12B_PASSIVE_CATCH_PING6_AMSDU_PASS", out)

    def test_t_c12b_disconnected_en0_rejoin_non_starvation_and_bidir_sta_up_rebuild(self) -> None:
        body = r"""
extern int yudi_awdl_hwdp_busy(void);
extern int yudi_awdl_hwdp_scan_defer(void);
extern void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]));

static int g_r_sync = 0, g_r_td = 0, g_r_ensure = 0, g_r_setup_ba = 0, g_r_addba = 0;
static int g_r_seq = 0, g_r_last_td_seq = 0, g_r_last_sync_seq = 0;
static int r_sync(void *c, const uint8_t m[6], uint32_t f, uint8_t bw) {
    (void)c; (void)m; (void)f; (void)bw; g_r_sync++; g_r_last_sync_seq = ++g_r_seq; yudi_awdl_set_hwdp_vdev_id(2); return 0;
}
static int r_ensure(void *c, const uint8_t m[6], int vht, uint8_t nss) { (void)c; (void)m; (void)vht; (void)nss; g_r_ensure++; return 0; }
static int r_setup_ba(void *c, const uint8_t m[6], uint8_t tid, uint16_t win, uint16_t ssn) {
    (void)c; (void)m; (void)tid; (void)win; (void)ssn; g_r_setup_ba++; return 0;
}
static int r_tx(void *c, const uint8_t *f, size_t l, uint8_t tid, int raw) {
    (void)c; (void)f; (void)l; (void)tid; (void)raw; yudi_awdl_hw_dp_tx_compl_hook(0); return 0;
}
static int r_mgmt(void *c, const uint8_t *f, size_t l, int na) { (void)c; (void)f; (void)l; (void)na; return 0; }
static void r_td(void *c) { (void)c; g_r_td++; g_r_last_td_seq = ++g_r_seq; yudi_awdl_set_hwdp_vdev_id(-1); }
static int r_addba(void *c, const uint8_t m[6]) { (void)c; (void)m; g_r_addba++; return 0; }
static const struct yudi_awdl_hw_dp_ops g_r_ops = { r_sync, r_ensure, NULL, r_setup_ba, r_tx, r_mgmt, r_td };

/* Exact mirror of Cycle 12B yudi_sta_can_defer_bg_scan() + nw_sta_coex_busy() */
static int sim_can_defer(int directed, int connect_waits, int req_kind, int nbss, int sta_state) {
    if (directed || connect_waits || req_kind == 2 /* REQ_CONNECT */ || nbss <= 0) return 0;
    return (sta_state == NW_STA_UP) ? yudi_awdl_hwdp_scan_defer() : yudi_awdl_hwdp_busy();
}
static int sim_coex_busy(int scan_running, int connect_waits, int req_kind, int directed, int nbss, int sta_state) {
    int scan_busy = (req_kind == 1 /* REQ_SCAN */) && !sim_can_defer(directed, connect_waits, req_kind, nbss, sta_state);
    return scan_running || connect_waits || scan_busy ||
        req_kind == 2 /* REQ_CONNECT */ || (sta_state >= NW_STA_AUTH && sta_state != NW_STA_UP);
}

int main(void) {
    const uint8_t self_mac[6] = { 0x06, 0x2c, 0x11, 0x22, 0x33, 0x44 };
    const uint8_t peer_mac[6] = { 0x02, 0x2c, 0xaa, 0xbb, 0xcc, 0xdd };
    struct nw_wifi_awdl_events ev = { 0 };
    nw_wifi_awdl_set_events(&ev);
    yudi_awdl_register_hw_dp(&g_r_ops, (void *)0x1);
    yudi_awdl_register_hw_dp_addba(r_addba);
    memcpy(g_mock_cc, "CN", 3);
    g_sta_state = NW_STA_IDLE; /* Disconnected en0 */
    g_coex_busy = 0;
    assert(nw_wifi_awdl_configure(1, NW_AWDL_OPER_MODE_AUTO, self_mac) == 0);

    struct nw_awdl_proto *peer = (struct nw_awdl_proto *)calloc(1, sizeof *peer);
    assert(nw_awdl_proto_init(peer, peer_mac, g_now_ms) == 0);
    nw_awdl_proto_set_country(peer, "CN"); nw_awdl_proto_set_vht80(peer, true, false);
    nw_awdl_proto_set_enabled(peer, true, NW_AWDL_OPER_MODE_AUTO, g_now_ms);
    uint8_t psf[1500]; size_t psf_len = 0;
    assert(nw_awdl_proto_build_psf(peer, g_now_ms * 1000ULL, psf, sizeof psf, &psf_len) == 0);
    assert(yudi_awdl_wmi_mgmt_rx_hook(psf, psf_len, 5745u, -45) == 1);
    yudi_awdl_step();

    /* 1. AT-2: Disconnected en0 (IDLE) auto-rejoin scan non-starvation even with 500 ms ADDBA_REQ keepalives! */
    uint8_t eth[600] = {0};
    memcpy(eth, peer_mac, 6); memcpy(eth + 6, self_mac, 6);
    eth[12] = 0x86u; eth[13] = 0xddu; eth[14] = 0x60u; eth[20] = 6u;
    eth[30] = 1u;
    assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_r_sync == 1 && yudi_awdl_hwdp_busy() == 1 && yudi_awdl_hwdp_scan_defer() == 1);
    /* Advance 300 ms (> 250 ms busy window, still inside 8000 ms standalone hold) + inject ADDBA_REQ(act=0) keepalives */
    uint8_t addba_req[33] = {0};
    addba_req[0] = 0xd0u;
    memcpy(addba_req + 4, self_mac, 6); memcpy(addba_req + 10, peer_mac, 6); memcpy(addba_req + 16, yudi_awdl_bssid, 6);
    uint16_t bap = (uint16_t)((1u << 1) | (0u << 2) | (64u << 6));
    addba_req[24] = 3u; addba_req[25] = 0u; addba_req[26] = 5u;
    addba_req[27] = (uint8_t)(bap & 0xffu); addba_req[28] = (uint8_t)(bap >> 8);
    g_now_ms += 300u;
    assert(yudi_awdl_wmi_mgmt_rx_hook(addba_req, sizeof addba_req, 5745u, -45) == 1);
    yudi_awdl_step();
    assert(g_r_setup_ba == 1);
    /* ADDBA_REQ(act=0) MUST NOT touch last_data_ms -> hwdp_busy == 0 while IDLE -> bg scan NOT deferred! */
    assert(yudi_awdl_hwdp_busy() == 0);
    assert(yudi_awdl_hwdp_scan_defer() == 1);
    assert(sim_can_defer(0, 0, 1, 5, NW_STA_IDLE) == 0);
    assert(sim_coex_busy(0, 0, 1, 0, 5, NW_STA_IDLE) == 1);
    /* Under NW_STA_UP, same state DOES defer non-directed bg scan! */
    assert(sim_can_defer(0, 0, 1, 5, NW_STA_UP) == 1);
    assert(sim_coex_busy(0, 0, 1, 0, 5, NW_STA_UP) == 0);
    assert(sim_coex_busy(0, 0, 1, 1, 5, NW_STA_UP) == 1); /* directed=1 */
    assert(sim_coex_busy(0, 0, 0, 0, 5, NW_STA_AUTH) == 1);

    /* 2. AT-3: Bidirectional sta_up 0 -> 1 and 1 -> 0 clean LIFO teardown + rebuild + state hygiene */
    int td_before = g_r_td, sync_before = g_r_sync, ens_before = g_r_ensure;
    g_sta_state = NW_STA_UP;
    eth[30] = 2u; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_r_td == td_before + 1 && g_r_sync == sync_before + 1 && g_r_ensure == ens_before + 1);
    assert(g_r_last_td_seq < g_r_last_sync_seq); /* LIFO teardown strictly BEFORE sync_vdev! */
    assert(g_last_rxf_mode == 4);
    /* Fresh ADDBA_REQ re-establishes RX BA cleanly after rebuild */
    addba_req[26] = 6u;
    assert(yudi_awdl_wmi_mgmt_rx_hook(addba_req, sizeof addba_req, 5745u, -45) == 1);
    yudi_awdl_step();
    assert(g_r_setup_ba == 2);

    /* Latch A-MPDU, then flip sta_up 1 -> 0 -> MUST LIFO tear down, reset txr_ampdu_seen, and rebuild cleanly! */
    for (int m = 0; m < 8; m++) {
        yudi_awdl_hw_dp_tx_compl_ext_hook(0, 0xaaaa, 5u, 1u, 1, 2u, 9u, 2u, 1u);
    }
    td_before = g_r_td; sync_before = g_r_sync; ens_before = g_r_ensure;
    int addba_before = g_r_addba;
    g_sta_state = NW_STA_IDLE;
    eth[30] = 3u; assert(nw_wifi_awdl_tx(eth, sizeof eth) == 0);
    yudi_awdl_step();
    assert(g_r_td == td_before + 1 && g_r_sync == sync_before + 1 && g_r_ensure == ens_before + 1);
    assert(g_r_last_td_seq < g_r_last_sync_seq);
    assert(g_last_rxf_mode == 0 && g_r_addba == addba_before + 1); /* txr_ampdu_seen & tries reset -> burst #1 fired! */

    free(peer);
    puts("T_C12B_REJOIN_AND_BIDIR_STA_UP_REBUILD_PASS");
    return 0;
}
"""
        out = run_full_proto_harness(body, "t_c12b_rejoin_rebuild")
        self.assertIn("T_C12B_REJOIN_AND_BIDIR_STA_UP_REBUILD_PASS", out)

    def test_t_c13_awdl_output_errno_oerrs_and_tcp_sendspace_floor(self) -> None:
        # 1. Host ASan + UBSan C++17 behavioral test of sheng_awdl_classify_tx_rc()
        src = r"""
#include "YudiAwdlAbi.h"
#include "WifiAwdlCore.h"
#include <cassert>
#include <cstdio>

int main() {
    constexpr int kDarwinEinval  = 22;
    constexpr int kDarwinEnomem  = 12;
    constexpr int kDarwinEnetdn  = 50;
    constexpr int kDarwinEnobufs = 55;

    struct Case {
        int tx_rc;
        int exp_err;
        int exp_qdrop;
        int exp_oerr;
    };
    const Case cases[] = {
        {    0, 0,              0, 0 },
        { -100, kDarwinEnobufs, 0, 0 }, /* Linux -ENETDOWN -> ENOBUFS, never Darwin ENETDOWN(50) */
        {  -50, kDarwinEnobufs, 0, 0 }, /* Darwin -ENETDOWN -> ENOBUFS, never Darwin ENETDOWN(50) */
        { -105, kDarwinEnobufs, 1, 0 }, /* Linux -ENOBUFS -> transient qdrop, Oerr=0 */
        {  -55, kDarwinEnobufs, 1, 0 }, /* Darwin -ENOBUFS -> transient qdrop, Oerr=0 */
        {  -12, kDarwinEnomem,  1, 1 }, /* -ENOMEM -> qdrop=1, Oerr=1 */
        {  -22, kDarwinEinval,  1, 1 }, /* -EINVAL -> qdrop=1, Oerr=1 */
        {   -5, kDarwinEnobufs, 1, 1 }, /* unexpected -EIO -> ENOBUFS, qdrop=1, Oerr=1 */
    };
    for (const auto &c : cases) {
        int qdrop = -1, oerr = -1;
        int err = sheng_awdl_classify_tx_rc(c.tx_rc, kDarwinEinval, kDarwinEnomem, kDarwinEnobufs, &qdrop, &oerr);
        assert(err == c.exp_err);
        assert(err != kDarwinEnetdn);
        assert(qdrop == c.exp_qdrop);
        assert(oerr == c.exp_oerr);
    }
    /* NULL out_qdrop / out_oerr safety */
    assert(sheng_awdl_classify_tx_rc(0, kDarwinEinval, kDarwinEnomem, kDarwinEnobufs, nullptr, nullptr) == 0);
    assert(sheng_awdl_classify_tx_rc(-100, kDarwinEinval, kDarwinEnomem, kDarwinEnobufs, nullptr, nullptr) == kDarwinEnobufs);
    assert(sheng_awdl_classify_tx_rc(-105, kDarwinEinval, kDarwinEnomem, kDarwinEnobufs, nullptr, nullptr) == kDarwinEnobufs);
    assert(sheng_awdl_classify_tx_rc(-12, kDarwinEinval, kDarwinEnomem, kDarwinEnobufs, nullptr, nullptr) == kDarwinEnomem);
    assert(sheng_awdl_classify_tx_rc(-22, kDarwinEinval, kDarwinEnomem, kDarwinEnobufs, nullptr, nullptr) == kDarwinEinval);

    std::puts("T_C13_AWDL_OUTPUT_CLASSIFY_PASS");
    return 0;
}
"""
        mock_ws = """
#ifndef SHENG_WIFI_SCAN_H
#define SHENG_WIFI_SCAN_H
#include <stdint.h>
#include <string.h>
enum { SHENG_APPLE80211_C_FLAG_ACTIVE = 0x0040u };
struct sheng_wifi_channel { uint32_t version, channel, flags; };
static inline uint32_t sheng_wifi_channel_mhz(uint32_t ch, uint32_t fl) { return (fl & 0x10u) ? 5000u + ch*5u : 2407u + ch*5u; }
static inline void sheng_wifi_caps_fill(uint8_t *o) { memset(o, 0, 12); }
#endif
"""
        with tempfile.TemporaryDirectory() as td:
            inc = Path(td) / "inc"
            inc.mkdir()
            (inc / "nw_abi.h").write_text("#ifndef NW_ABI_H\n#define NW_ABI_H\n#endif\n", encoding="utf-8")
            (inc / "WifiScan.h").write_text(mock_ws, encoding="utf-8")
            (inc / "WifiScanResult.h").write_text("#ifndef SHENG_WIFI_SCAN_RESULT_H\n#define SHENG_WIFI_SCAN_RESULT_H\n#endif\n", encoding="utf-8")
            cpp = Path(td) / "c13_classify.cpp"
            exe = Path(td) / "c13_classify"
            cpp.write_text(src, encoding="utf-8")
            subprocess.run(
                ["clang++", "-std=c++17", "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                 "-Wall", "-Wextra", "-Werror",
                 "-I", str(inc), "-I", str(ROOT / "package"), str(cpp), "-o", str(exe)],
                check=True,
            )
            res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
            self.assertIn("T_C13_AWDL_OUTPUT_CLASSIFY_PASS", res.stdout)

        # 2. Cross-layer tcp_sendspace = 2097152 consistency + WifiAwdl.cpp wiring check
        bwp = (ROOT / "package/BootWatchdogPolicy.c").read_text(encoding="utf-8")
        awdl_cpp = (ROOT / "package/WifiAwdl.cpp").read_text(encoding="utf-8")
        sleepd = (ROOT / "tools/yudi-sleepd.c").read_text(encoding="utf-8")
        prewarm = (ROOT / "tools/tuning/yudi-prewarm.sh").read_text(encoding="utf-8")

        self.assertIn("if (tcp_sendspace < 2097152u) tcp_sendspace = 2097152u;", bwp)
        self.assertIn("if (tcp_recvspace < 524288u) tcp_recvspace = 524288u;", bwp)
        self.assertIn("if (tcp_sendspace < 2097152u) tcp_sendspace = 2097152u;", awdl_cpp)
        self.assertIn("if (tcp_recvspace < 524288u) tcp_recvspace = 524288u;", awdl_cpp)
        self.assertIn("sheng_awdl_classify_tx_rc(txRc, EINVAL, ENOMEM, ENOBUFS, &qdrop, &oerr)", awdl_cpp)
        self.assertIn('ensureTcpBufferFloor("net.inet.tcp.sendspace", 2097152u);', sleepd)
        self.assertIn('ensureTcpBufferFloor("net.inet.tcp.recvspace", 524288u);', sleepd)
        self.assertIn("net.inet.tcp.sendspace=2097152", prewarm)
        self.assertNotIn("net.inet.tcp.sendspace=524288", prewarm)


if __name__ == "__main__":
    unittest.main()
