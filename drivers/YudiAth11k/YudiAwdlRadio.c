/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* WCN6855 / QCA6490 software AWDL radio bridge for yudi (Linux v7.0 ath11k).
 *
 * Production path (#if defined(CONFIG_ATH11K_PCI) || defined(YUDI_AWDL_FULL_PROTO)):
 *   - Drives upstream pure-C11 nw_awdl_proto.{c,h} + nw_p2p_awdl.{c,h} over a
 *     lazily-created NL80211_IFTYPE_P2P_DEVICE vif (awdl0 LAA MAC) alongside en0.
 *   - All runtime state (protocol engine, 32-slot mgmt RX ring, 2048 B service
 *     TLVs, 1476 B action TX queue, 64-slot data TX/RX queues, dedup tables) is
 *     heap-allocated via lx_plat->alloc so static (__DATA, __data + __bss) stays
 *     well under 256 bytes (16K XNU __DATA ceiling protection).
 *   - All mac80211 / ath11k ops and 3-mode HTT RXDMA filter updates execute
 *     strictly on wifiWorker inside yudi_awdl_step() — NEVER inside WMI/SRNG
 *     spinlocks or XNU caller threads.
 *   - Compact #else mock path is preserved solely for host unit test
 *     tests/test_appleid_airdrop.py (T2). */
#include "lx_pci.h"
#include "lx_plat.h"
#include "nw_abi.h"
#include "nw_mac80211.h"
#include <net/mac80211.h>
#include <linux/ieee80211.h>
#include "YudiAwdlAbi.h"
#include "YudiAwdlFrame.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>

struct ieee80211_vif *nw_wifi_sta_vif(void);
int nw_sta_coex_busy(void);
int nw_sta_tx_pending(void);
void yudi_awdl_roc_ready(void);
void yudi_awdl_roc_expired(void);
void yudi_awdl_step(void);
int yudi_awdl_tx_pending(void);
int yudi_awdl_rx_frame(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz);

#if defined(CONFIG_ATH11K_PCI) || defined(YUDI_AWDL_FULL_PROTO)

#include "nw_p2p_awdl.h"
#include "nw_awdl_proto.h"

/* Internal ath11k hooks defined in patched ath11k/mac.c and ath11k/dp_rx.c */
int yudi_ath11k_vdev_id_for_vif(struct ieee80211_vif *vif);
int yudi_ath11k_reg_alpha2(char out[3]);
int yudi_ath11k_set_awdl_rx_filter(int mode, int rxcfg);

enum {
    YUDI_AWDL_ACT_QUEUE_CAP = 8,
    YUDI_AWDL_DATA_TX_CAP = 2048,
    YUDI_AWDL_DATA_RX_CAP = 2048,
    YUDI_AWDL_DATA_DEDUP_SLOTS = 16,
    YUDI_AWDL_ACT_BODY_MAX = NW_AWDL_MAX_FRAME_LEN - NW_IEEE80211_HDR_LEN, /* 1476 B */
    YUDI_AWDL_WMI_INFLIGHT_NORM = 6,
    YUDI_AWDL_WMI_INFLIGHT_LONG = 12,
    YUDI_AWDL_LONG_DWELL_MS = 68,
    YUDI_AWDL_WMI_STALE_MS = 200,
    YUDI_AWDL_ROC_WATCHDOG_MS = 250,
    YUDI_AWDL_DISC_DWELL_MS = 48,
    YUDI_AWDL_STA_BUSY_DWELL_MS = 36,
    YUDI_AWDL_MAX_BURST_DWELL_MS = 96,
    YUDI_AWDL_GAP_SINGLE_MS = 32,
    YUDI_AWDL_GAP_BURST_MS = 48,
    YUDI_AWDL_GAP_PEER_IDLE_MS = 56,
    YUDI_AWDL_GAP_STA_BUSY_XFER_MS = 80,
    YUDI_AWDL_GAP_IDLE_ASSOC_MS = 640,
    YUDI_AWDL_GAP_STA_BUSY_IDLE_MS = 960,
    YUDI_AWDL_DISC_BOOST_MS = 3000,
    YUDI_AWDL_DISC_COOLDOWN_MS = 1500,
    YUDI_AWDL_STA_BUSY_HOLD_MS = 1100,
    YUDI_AWDL_DWELL_TAIL_GUARD_MS = 6,
    YUDI_AWDL_STA_SEEN_SLOTS = 64,
    YUDI_AWDL_SELF_METRIC = 50,
    YUDI_AWDL_HWDP_MAX_PEERS = 8,
    YUDI_AWDL_BA_RX_Q_SLOTS = 8,
    YUDI_AWDL_HWDP_XFER_HOLD_MS = 8000,
    YUDI_AWDL_HWDP_STA_XFER_HOLD_MS = 2500,
    YUDI_AWDL_HWDP_TX_INFLIGHT_CAP = 512,
    YUDI_AWDL_HWDP_TX_BATCH_MAX = 512,
    YUDI_AWDL_HWDP_INFLIGHT_STALE_MS = 1500,
    YUDI_AWDL_TX_STALE_MS = 2500,
    YUDI_AWDL_BA_WIN_DUR_MS = 500,
    YUDI_AWDL_BA_WIN_RETRY_MS = 1500,
    YUDI_AWDL_BA_WIN_MAX_TRIES = 6,
    YUDI_AWDL_BA_CATCH_DUR_MS = 300,
    YUDI_AWDL_BA_CATCH_COOLDOWN_MS = 1500,
    YUDI_AWDL_BA_CATCH_MAX = 4,
    YUDI_AWDL_BA_SINGLETON_REARM_MS = 5000,
    YUDI_AWDL_BA_SINGLETON_REARM_PKTS = 64,
    YUDI_AWDL_BA_SINGLETON_REARM_MAX = 4,
    YUDI_AWDL_TX_DEDUP_TAIL = 64,
    YUDI_AWDL_HWDP_FAIL_MAX = 3,
    YUDI_AWDL_HWDP_SWEEP_PERIOD_MS = 30000,
    YUDI_AWDL_HWDP_SWEEP_DUR_MS = 180,
    YUDI_AWDL_RXCFG_NO_TDLS_WMI = 0x0004,
    YUDI_AWDL_RXCFG_TDLS_ACTIVE = 0x0008,
    YUDI_AWDL_RXCFG_NO_HWDP = 0x0010,
    YUDI_AWDL_RXCFG_HWDP_RAW = 0x0020,
    YUDI_AWDL_RXCFG_WMI_ADDBA = 0x0040,
    YUDI_AWDL_RXCFG_NO_SW_ADDBA = 0x0080,
    YUDI_AWDL_RXCFG_WMI_AMPDU_FORCE = 0x0400,
    YUDI_AWDL_RXCFG_TCL_ADDRY = 0x0800,
    YUDI_AWDL_RXCFG_LEGACY_WMM = 0x8000,
    YUDI_AWDL_RXCFG_NO_FP_ACT = 0x10000,
    YUDI_AWDL_RXCFG_MDMO_ACT = 0x20000,
    YUDI_AWDL_RXCFG_AP_VDEV = 0x40000,
    YUDI_AWDL_RXCFG_AP_AWDL_BSSID = 0x80000,
    YUDI_AWDL_RXCFG_PEER_AMPDU = 0x100000,
    YUDI_AWDL_RXCFG_SW_ADDBA = 0x200000,
    YUDI_AWDL_RXCFG_NO_BA_RXF_WIN = 0x400000,
    YUDI_AWDL_RXCFG_NO_RX_CSUM = 0x800000,
    YUDI_AWDL_RXCFG_NO_WMI_ADDBA = 0x1000000,
    YUDI_AWDL_RXCFG_FORCE_BCN_30K = 0x2000000,
    YUDI_AWDL_RXCFG_FORCE_BCN_100 = 0x4000000,
    YUDI_AWDL_RXCFG_EN0_SUSPEND_STOP = 0x10000000,
    YUDI_AWDL_RXCFG_COEX_MODE_MASK = 0x18000000,
    YUDI_AWDL_RXCFG_EN0_PS_COEX = 0x20000000,
    YUDI_AWDL_RXCFG_P2P_CLIENT_VDEV = 0x40000000,
    YUDI_AWDL_RX_PATH_CSUM_OK = 0x100,
    YUDI_AWDL_RXCFG_HWDP_SIG_MASK = (0x0004 | 0x0008 | 0x0040 | 0x0400 | 0x0800 | 0x8000 | 0x40000 | 0x80000 | 0x100000 | 0x2000000 | 0x4000000 | 0x18000000 | 0x20000000 | 0x40000000),
};

struct yudi_awdl_hwdp_peer {
    uint8_t used;
    uint8_t peer_ready;
    uint8_t kickout_pending;
    uint8_t is_vht80;
    uint8_t nss;
    uint8_t ba_tx_ok;
    uint8_t any_resp_ok;
    uint8_t ba_rx_ok;
    uint8_t ba_attempts;
    uint8_t ba_tx_token;
    uint8_t ba_rx_tid;
    uint8_t ba_rx_token;
    uint16_t ba_rx_win;
    uint16_t ba_rx_ssn;
    uint8_t mac[6];
    uint64_t ba_attempt_ms;
    uint64_t ba_rx_ms;
    uint64_t first_tx_ms;
    uint32_t tx_pkts;
};

struct yudi_awdl_ba_rx_event {
    uint8_t action;
    uint8_t token;
    uint8_t tid;
    uint8_t immediate;
    uint8_t amsdu;
    int8_t path_tag;
    uint16_t status;
    uint16_t win_sz;
    uint16_t ssn;
    uint64_t received_ms;
    uint8_t sa[6];
    uint8_t bssid[6];
};

struct yudi_awdl_sta_seen {
    uint64_t when_ns;
    uint16_t peer_id;
    uint16_t seq;
    uint8_t tid;
};

struct yudi_awdl_act_slot {
    uint8_t dst_mac[6];
    uint16_t len;
    uint32_t freq_mhz;
    uint8_t body[YUDI_AWDL_ACT_BODY_MAX];
};

struct yudi_awdl_eth_slot {
    uint64_t queued_ms;
    uint16_t len;
    uint8_t eth[NW_AWDL_MAX_ETH_FRAME];
};

struct yudi_awdl_rx_dedup {
    uint8_t sa[6];
    uint16_t sc;
    uint8_t tid;
    uint8_t valid;
};

struct yudi_awdl_runtime {
    struct nw_awdl_proto proto;
    struct nw_awdl_rx_ring mgmt_rx;
    struct nw_vdev_table vdevs;
    struct nw_roc_engine roc;

    struct ieee80211_vif *p2p_vif;
    int p2p_vdev_id;
    int p2p_added;

    int rx_filter_mode;
    int rx_filter_act_cfg;
    int roc_active;
    int roc_ready;
    int cancel_req;
    int have_roc_end;
    uint32_t roc_freq;
    uint32_t roc_dwell_ms;
    uint64_t roc_start_ms;
    uint64_t last_roc_end_ms;
    uint32_t last_roc_dwell_ms;

    /* Lock-free scan event latches set from WMI under ar->data_lock */
    volatile int scan_ev_foreign;
    volatile uint32_t scan_ev_foreign_freq;
    volatile int scan_ev_complete;
    volatile int scan_ev_error;

    /* WMI off-channel TX in-flight window & completion telemetry */
    volatile uint32_t wmi_tx_inflight;
    uint64_t wmi_tx_last_submit_ms;
    uint32_t wmi_tx_submit_ok;
    uint32_t wmi_tx_submit_err;
    volatile uint32_t wmi_tx_compl_ok;
    volatile uint32_t wmi_tx_compl_err;
    volatile uint32_t wmi_tx_compl_last_status;

    /* Cached notification & country state */
    int bt_coex_ch6;
    char last_cc[2];
    uint8_t last_enabled;
    uint8_t last_is_master;
    uint8_t last_peer_count;
    uint32_t last_peer_events;
    uint64_t last_mif_ms;

    /* Diagnostics counters */
    uint32_t roc_starts;
    uint32_t roc_ready_cnt;
    uint32_t roc_errs;
    uint32_t rx_wmi_cnt;
    uint32_t rx_rxdma_cnt;
    uint32_t rx_wbm_cnt;
    uint32_t rx_dp_cnt;
    uint32_t rx_mon_ppdu;
    uint32_t rx_mon_mpdu;
    uint32_t data_dedup_drops;
    uint32_t sta_reinj_cnt;

    /* STA-priority adaptive off-channel pacing & discovery boost */
    uint32_t sta_last_frames;
    int sta_frames_init;
    uint64_t sta_busy_until_ms;
    uint64_t discovery_boost_until_ms;
    uint64_t discovery_boost_cooldown_until_ms;
    uint32_t disc_sweep_idx;

    /* Heap-backed 64-entry STA reinject dedup table (zero static .bss!) */
    struct yudi_awdl_sta_seen sta_seen[YUDI_AWDL_STA_SEEN_SLOTS];
    uint32_t sta_seen_next;

    /* Queues & scratch buffers (2048-slot TX/RX rings are heap-allocated) */
    struct yudi_awdl_act_slot act_q[YUDI_AWDL_ACT_QUEUE_CAP];
    unsigned act_head;
    unsigned act_tail;
    unsigned act_count;

    struct yudi_awdl_eth_slot *tx_q;
    unsigned tx_head;
    unsigned tx_tail;
    unsigned tx_count;

    struct yudi_awdl_eth_slot *rx_q;
    unsigned rx_head;
    unsigned rx_tail;
    unsigned rx_count;

    /* HWDP VHT80 + ADDBA state & telemetry */
    int hwdp_active;
    uint32_t hwdp_freq;
    uint8_t hwdp_bw;
    uint8_t hwdp_raw_encap;
    uint8_t hwdp_sta_up;
    uint8_t last_sta_up;
    uint16_t rx_bulk_pkts;
    uint64_t rx_bulk_win_ms;
    uint8_t hwdp_mac[6];
    uint32_t hwdp_cfg_sig;
    uint32_t hwdp_fail_streak;
    uint64_t hwdp_xfer_hold_until_ms;
    uint64_t hwdp_last_sweep_ms;
    uint64_t hwdp_sweep_until_ms;
    uint64_t last_data_ms;
    volatile uint32_t hwdp_bmiss_cnt;
    volatile uint32_t tx_dp_inflight;
    uint64_t tx_dp_last_submit_ms;
    volatile uint64_t tx_dp_last_progress_ms;
    uint32_t hwdp_tx_ok;
    uint32_t hwdp_tx_err;
    volatile uint32_t hwdp_compl_ok;
    volatile uint32_t hwdp_compl_fail;
    volatile int hwdp_compl_last_status;
    /* Hardware TX rate / A-MPDU / Peer-ID telemetry (heap-only, 0 B static .bss) */
    volatile uint32_t txr_last_ppdu_id;
    volatile uint32_t txr_cur_ppdu_msdus;
    volatile uint32_t txr_msdus;
    volatile uint32_t txr_ppdus;
    volatile uint8_t txr_ampdu_seen;
    volatile uint8_t txr_pkt_type;
    volatile uint8_t txr_mcs;
    volatile uint8_t txr_bw;
    volatile uint8_t txr_sgi;
    volatile uint16_t txr_peer_id;
    volatile uint8_t txr_try_cnt;
    uint32_t ba_req_rx;
    uint32_t ba_resp_tx;
    uint32_t ba_req_tx;
    uint32_t ba_resp_rx;
    uint32_t tx_stale_drop;
    uint32_t tx_retrans_dedup;
    uint32_t rx_hw_csum_ok;
    uint64_t rx_last_touch_ms;
    uint8_t rx_last_touch_sa[6];
    volatile int rx_pending_flush;
    uint64_t hwdp_ba_win_until_ms;
    uint64_t hwdp_ba_next_open_ms;
    uint64_t hwdp_ba_catch_until_ms;
    uint64_t hwdp_ba_catch_next_ms;
    uint32_t hwdp_ba_snap_msdus;
    uint32_t hwdp_ba_snap_ppdus;
    uint8_t hwdp_ba_catch_tries;
    uint8_t hwdp_ba_singleton_rearms;
    volatile uint8_t hwdp_ba_win_tries;
    uint16_t ba_last_resp_status;
    uint16_t ba_last_resp_win;
    uint8_t ba_log_cnt;
    uint8_t ba_next_token;
    struct yudi_awdl_hwdp_peer hwdp_peers[YUDI_AWDL_HWDP_MAX_PEERS];
    struct yudi_awdl_ba_rx_event ba_rx_q[YUDI_AWDL_BA_RX_Q_SLOTS];
    unsigned ba_rx_head;
    unsigned ba_rx_tail;
    unsigned ba_rx_count;

    struct yudi_awdl_rx_dedup rx_dedup[YUDI_AWDL_DATA_DEDUP_SLOTS];
    uint8_t rx_dedup_next;

    uint8_t tx_dot11[NW_AWDL_MAX_DOT11_DATA_FRAME + 32];
    uint8_t act_frame[NW_AWDL_MAX_FRAME_LEN];
    uint8_t rx_eth[1536];
};

/* Minimal static footprint (< 128 bytes total) to protect 16K XNU __DATA ceiling. */
static volatile uint32_t g_awdl_lock;
static struct yudi_awdl_runtime *g_awdl;
static struct nw_wifi_awdl_events g_ev;
static volatile int g_awdl_rxcfg;
static volatile int g_awdl_active;
static volatile int g_awdl_p2p_vdev_id = -1;
static volatile int g_awdl_hwdp_vdev_id = -1;
static volatile uint32_t g_awdl_active_roc_freq;
static const struct yudi_awdl_hw_dp_ops *g_hwdp_ops;
static void *g_hwdp_ctx;
static int (*g_hwdp_addba_fn)(void *hw_ctx, const uint8_t peer_mac[6]);
static void (*g_rx_flush_fn)(void);
static nw_wifi_awdl_rx_csum_fn g_rx_csum_fn;

static inline void awdl_lock(void)
{
    while (__atomic_exchange_n(&g_awdl_lock, 1u, __ATOMIC_ACQUIRE)) {
    }
}

static inline void awdl_unlock(void)
{
    __atomic_store_n(&g_awdl_lock, 0u, __ATOMIC_RELEASE);
}

static uint64_t awdl_now_ms(void)
{
    return (lx_plat && lx_plat->now_ms) ? lx_plat->now_ms() : 0ULL;
}

static uint64_t awdl_now_us(void)
{
    if (lx_plat && lx_plat->now_ns) {
        return lx_plat->now_ns() / 1000ULL;
    }
    return awdl_now_ms() * 1000ULL;
}

static struct yudi_awdl_runtime *yudi_awdl_rt_ensure(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (rt) {
        return rt;
    }
    if (!lx_plat || !lx_plat->alloc) {
        return 0;
    }
    rt = (struct yudi_awdl_runtime *)lx_plat->alloc(sizeof(*rt));
    if (!rt) {
        return 0;
    }
    memset(rt, 0, sizeof(*rt));
    rt->tx_q = (struct yudi_awdl_eth_slot *)lx_plat->alloc(sizeof(*rt->tx_q) * YUDI_AWDL_DATA_TX_CAP);
    rt->rx_q = (struct yudi_awdl_eth_slot *)lx_plat->alloc(sizeof(*rt->rx_q) * YUDI_AWDL_DATA_RX_CAP);
    if (!rt->tx_q || !rt->rx_q) {
        if (lx_plat->free) {
            if (rt->tx_q) lx_plat->free(rt->tx_q);
            if (rt->rx_q) lx_plat->free(rt->rx_q);
            lx_plat->free(rt);
        }
        return 0;
    }
    memset(rt->tx_q, 0, sizeof(*rt->tx_q) * YUDI_AWDL_DATA_TX_CAP);
    memset(rt->rx_q, 0, sizeof(*rt->rx_q) * YUDI_AWDL_DATA_RX_CAP);
    rt->p2p_vdev_id = -1;
    rt->last_cc[0] = 'X';
    rt->last_cc[1] = 'X';
    uint8_t default_mac[6] = { 0x02u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u };
    struct ieee80211_vif *sta_vif = nw_wifi_sta_vif();
    if (sta_vif && nw_p2p_mac_is_valid_unicast(sta_vif->addr)) {
        yudi_awdl_derive_mac(sta_vif->addr, default_mac);
        (void)nw_vdev_table_init(&rt->vdevs, sta_vif->addr, 0u);
    } else {
        (void)nw_vdev_table_init(&rt->vdevs, default_mac, 0u);
    }
    (void)nw_awdl_proto_init(&rt->proto, default_mac, awdl_now_ms());
    rt->proto.election.self_metric = YUDI_AWDL_SELF_METRIC;
    rt->proto.election.master_metric = YUDI_AWDL_SELF_METRIC;
    nw_awdl_rx_ring_init(&rt->mgmt_rx, 0, 0);
    nw_roc_init(&rt->roc, 0, 0);

    struct yudi_awdl_runtime *expected = 0;
    if (!__atomic_compare_exchange_n(&g_awdl, &expected, rt, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
        if (lx_plat->free) {
            lx_plat->free(rt->tx_q);
            lx_plat->free(rt->rx_q);
            lx_plat->free(rt);
        }
        return expected;
    }
    return rt;
}

static struct ieee80211_channel *find_chan(struct ieee80211_hw *hw, uint32_t mhz)
{
    if (!hw || !hw->wiphy) {
        return 0;
    }
    for (enum nl80211_band band = 0; band < NUM_NL80211_BANDS; band++) {
        struct ieee80211_supported_band *sb = hw->wiphy->bands[band];
        if (!sb) {
            continue;
        }
        for (int i = 0; i < sb->n_channels; i++) {
            if ((uint32_t)sb->channels[i].center_freq == mhz) {
                return &sb->channels[i];
            }
        }
    }
    return 0;
}

static void cancel_roc_worker(struct yudi_awdl_runtime *rt);

static void teardown_p2p_vif_worker(struct yudi_awdl_runtime *rt)
{
    if (!rt || !rt->p2p_vif || !rt->p2p_added) {
        return;
    }
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    int had_roc = 0;
    int bt_off = 0;
    void (*bt_cb)(int) = 0;

    awdl_lock();
    rt->cancel_req = 0;
    if (rt->roc_active) {
        had_roc = 1;
        rt->roc_active = 0;
        rt->roc_ready = 0;
        rt->have_roc_end = 1;
        rt->last_roc_end_ms = awdl_now_ms();
        rt->last_roc_dwell_ms = rt->roc_dwell_ms;
    }
    __atomic_store_n(&rt->scan_ev_foreign, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&rt->scan_ev_complete, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&rt->scan_ev_error, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&g_awdl_active_roc_freq, 0u, __ATOMIC_RELEASE);
    if (rt->bt_coex_ch6) {
        rt->bt_coex_ch6 = 0;
        bt_off = 1;
        bt_cb = g_ev.bt_coex_changed;
    }
    awdl_unlock();

    if (had_roc) {
        cancel_roc_worker(rt);
    }
    if (bt_off && bt_cb) {
        bt_cb(0);
    }

    nw_wifi_vif_del(rt->p2p_vif);
    if (hw && ops && ops->remove_interface) {
        ops->remove_interface(hw, rt->p2p_vif);
    }
    rt->p2p_added = 0;
    rt->p2p_vdev_id = -1;
    __atomic_store_n(&g_awdl_p2p_vdev_id, -1, __ATOMIC_RELEASE);
    __atomic_store_n(&rt->wmi_tx_inflight, 0u, __ATOMIC_RELEASE);
}

/* Lazily create and reuse one NL80211_IFTYPE_P2P_DEVICE vif on wifiWorker. */
static struct ieee80211_vif *ensure_p2p_vif_worker(struct yudi_awdl_runtime *rt)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    if (!hw || !ops) {
        return 0;
    }
    if (rt->p2p_vif && rt->p2p_added) {
        if (memcmp(rt->p2p_vif->addr, rt->proto.self_mac, 6) == 0) {
            return rt->p2p_vif;
        }
        /* MAC changed via mac_override: tear down P2P_DEVICE vif cleanly before re-adding. */
        teardown_p2p_vif_worker(rt);
    }
    if (!ops->add_interface || !lx_plat || !lx_plat->alloc) {
        return nw_wifi_sta_vif();
    }
    size_t sz = sizeof(struct ieee80211_vif) + (size_t)hw->vif_data_size;
    if (!rt->p2p_vif) {
        struct ieee80211_vif *vif = (struct ieee80211_vif *)lx_plat->alloc(sz);
        if (!vif) {
            return 0;
        }
        rt->p2p_vif = vif;
    }
    memset(rt->p2p_vif, 0, sz);
    rt->p2p_vif->type = NL80211_IFTYPE_P2P_DEVICE;
    memcpy(rt->p2p_vif->addr, rt->proto.self_mac, 6);
    int rc = ops->add_interface(hw, rt->p2p_vif);
    if (rc != 0) {
        return 0;
    }
    nw_wifi_vif_add(rt->p2p_vif);
    rt->p2p_added = 1;
    rt->p2p_vdev_id = yudi_ath11k_vdev_id_for_vif(rt->p2p_vif);
    __atomic_store_n(&g_awdl_p2p_vdev_id, rt->p2p_vdev_id, __ATOMIC_RELEASE);
    return rt->p2p_vif;
}

static int set_rx_filter_worker(struct yudi_awdl_runtime *rt, int want_mode)
{
    int rxcfg = __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED);
    int act_cfg = (rxcfg >> 16) & 3;
    if (rt->rx_filter_mode == want_mode && (want_mode < 3 || rt->rx_filter_act_cfg == act_cfg)) {
        return 0;
    }
    int rc = yudi_ath11k_set_awdl_rx_filter(want_mode, rxcfg);
    if (rc == 0) {
        rt->rx_filter_mode = want_mode;
        rt->rx_filter_act_cfg = act_cfg;
    } else if (want_mode == 0 && rc == -ENODEV) {
        rt->rx_filter_mode = 0;
        rt->rx_filter_act_cfg = act_cfg;
    }
    return rc;
}

static int start_roc_worker(struct yudi_awdl_runtime *rt, uint32_t mhz, uint32_t dwell_ms)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    struct ieee80211_vif *vif = ensure_p2p_vif_worker(rt);
    struct ieee80211_channel *chan;
    if (!hw || !ops || !vif || !ops->remain_on_channel) {
        return -ENODEV;
    }
    chan = find_chan(hw, mhz);
    if (!chan) {
        return -EINVAL;
    }
    return ops->remain_on_channel(hw, vif, chan, (int)dwell_ms, IEEE80211_ROC_TYPE_NORMAL);
}

static void cancel_roc_worker(struct yudi_awdl_runtime *rt)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    struct ieee80211_vif *vif = (rt->p2p_vif && rt->p2p_added) ? rt->p2p_vif : nw_wifi_sta_vif();
    if (hw && ops && vif && ops->cancel_remain_on_channel) {
        (void)ops->cancel_remain_on_channel(hw, vif);
    }
}

static uint32_t wmi_inflight_cap(const struct yudi_awdl_runtime *rt)
{
    return (rt->roc_dwell_ms >= YUDI_AWDL_LONG_DWELL_MS)
        ? (uint32_t)YUDI_AWDL_WMI_INFLIGHT_LONG
        : (uint32_t)YUDI_AWDL_WMI_INFLIGHT_NORM;
}

static int tx_dot11_worker(struct yudi_awdl_runtime *rt, const uint8_t *frame, size_t len, int no_ack)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    struct ieee80211_vif *vif = (rt->p2p_vif && rt->p2p_added) ? rt->p2p_vif : nw_wifi_sta_vif();
    struct sk_buff *skb;
    struct ieee80211_tx_info *info;
    struct ieee80211_tx_control ctl;
    uint64_t now_ms = awdl_now_ms();
    uint32_t inflight = __atomic_load_n(&rt->wmi_tx_inflight, __ATOMIC_ACQUIRE);

    if (!hw || !ops || !ops->tx || !vif) {
        return -ENODEV;
    }
    if (inflight > 0u && rt->wmi_tx_last_submit_ms &&
        now_ms >= rt->wmi_tx_last_submit_ms &&
        (now_ms - rt->wmi_tx_last_submit_ms) >= YUDI_AWDL_WMI_STALE_MS) {
        __atomic_store_n(&rt->wmi_tx_inflight, 0u, __ATOMIC_RELEASE);
        inflight = 0u;
    }
    if (inflight >= wmi_inflight_cap(rt)) {
        return -EBUSY;
    }
    skb = alloc_skb((unsigned)len + 64u, 0);
    if (!skb) {
        rt->wmi_tx_submit_err++;
        return -ENOMEM;
    }
    skb_reserve(skb, 32);
    memcpy(skb_put(skb, (unsigned)len), frame, len);
    info = IEEE80211_SKB_CB(skb);
    memset(info, 0, sizeof *info);
    info->control.vif = vif;
    info->flags = IEEE80211_TX_CTL_TX_OFFCHAN;
    if (no_ack) {
        info->flags |= IEEE80211_TX_CTL_NO_ACK;
    }
    memset(&ctl, 0, sizeof ctl);
    __atomic_fetch_add(&rt->wmi_tx_inflight, 1u, __ATOMIC_ACQ_REL);
    rt->wmi_tx_last_submit_ms = now_ms ? now_ms : 1ULL;
    ops->tx(hw, &ctl, skb);
    rt->wmi_tx_submit_ok++;
    return 0;
}

static void fill_status_locked(const struct yudi_awdl_runtime *rt, struct nw_wifi_awdl_status *out, uint64_t now_ms)
{
    memset(out, 0, sizeof *out);
    out->enabled = rt->proto.enabled ? 1u : 0u;
    out->sync_enabled = rt->proto.sync_enabled ? 1u : 0u;
    out->is_master = nw_awdl_proto_is_master(&rt->proto) ? 1u : 0u;
    out->ch6_active = rt->bt_coex_ch6 ? 1u : 0u;
    out->oper_mode = rt->proto.oper_mode;
    out->current_freq_mhz = rt->roc_active ? rt->roc_freq : nw_awdl_proto_current_freq_mhz(&rt->proto, now_ms);
    memcpy(out->self_mac, rt->proto.self_mac, 6);
    memcpy(out->master_mac, rt->proto.election.master_addr, 6);
    memcpy(out->sync_mac, rt->proto.election.sync_addr, 6);
    out->dist_to_master = rt->proto.election.dist_to_master;
    out->self_metric = rt->proto.election.self_metric;
    out->master_metric = rt->proto.election.master_metric;
    out->master_counter = rt->proto.election.master_counter;
    out->escalated = nw_awdl_proto_is_escalated(&rt->proto, now_ms) ? 1u : 0u;
    out->tx_psf = rt->proto.stats.tx_psf;
    out->tx_mif = rt->proto.stats.tx_mif;
    out->rx_psf = rt->proto.stats.rx_psf;
    out->rx_mif = rt->proto.stats.rx_mif;
    out->tx_data = rt->proto.stats.tx_data;
    out->rx_data = rt->proto.stats.rx_data;
    out->rx_dropped = rt->proto.stats.rx_data_dropped;
    if (rt->proto.hwdp_5g_lock) {
        for (uint8_t i = 0; i < NW_AWDL_CHANSEQ_LEN; i++) {
            out->chanseq[i] = nw_awdl_freq_to_chan(nw_awdl_proto_slot_freq_mhz(&rt->proto, i, now_ms));
        }
    } else {
        const uint8_t *seq = out->escalated ? rt->proto.active_chanseq : rt->proto.idle_chanseq;
        memcpy(out->chanseq, seq, NW_AWDL_CHANSEQ_LEN);
    }

    uint8_t count = 0;
    for (uint8_t i = 0; i < NW_AWDL_MAX_PEERS && count < NW_WIFI_AWDL_MAX_PEERS; i++) {
        const struct nw_awdl_peer *p = &rt->proto.peers[i];
        if (!p->in_use) {
            continue;
        }
        struct nw_wifi_awdl_peer_info *dst = &out->peers[count++];
        memcpy(dst->mac, p->mac, 6);
        dst->rssi_dbm = p->rssi_dbm;
        dst->version = p->version;
        dst->devclass = p->devclass;
        dst->aw_seq = p->aw_seq;
        dst->last_freq_mhz = p->last_freq_mhz;
        dst->age_ms = (now_ms >= p->last_seen_ms) ? (uint32_t)(now_ms - p->last_seen_ms) : 0u;
        dst->metric = p->election.self_metric;
    }
    out->peer_count = count;
}

static int data_rx_is_dup_locked(struct yudi_awdl_runtime *rt, const uint8_t *dot11, size_t len, int path_tag)
{
    if (len < 24u || path_tag == 4) {
        /* path_tag == 4 is a 2nd+ subframe of a REO hardware-split A-MSDU sharing seq_ctrl. */
        return 0;
    }
    uint16_t fc = (uint16_t)(dot11[0] | ((uint16_t)dot11[1] << 8));
    uint16_t sc = (uint16_t)(dot11[22] | ((uint16_t)dot11[23] << 8));
    uint8_t tid = 0u;
    if ((fc & 0x0080u) != 0u && len >= 26u) {
        size_t qos_off = ((fc & 0x0300u) == 0x0300u) ? 30u : 24u;
        if (len >= qos_off + 2u) {
            tid = (uint8_t)(dot11[qos_off] & 0x0fu);
        }
    }
    const uint8_t *sa = dot11 + 10;
    int slot_idx = -1;
    for (uint8_t i = 0; i < YUDI_AWDL_DATA_DEDUP_SLOTS; i++) {
        struct yudi_awdl_rx_dedup *e = &rt->rx_dedup[i];
        if (e->valid && e->tid == tid && memcmp(e->sa, sa, 6) == 0) {
            slot_idx = (int)i;
            break;
        }
    }
    if (slot_idx >= 0) {
        if (rt->rx_dedup[slot_idx].sc == sc) {
            rt->data_dedup_drops++;
            return 1;
        }
        rt->rx_dedup[slot_idx].sc = sc;
        return 0;
    }
    struct yudi_awdl_rx_dedup *slot = &rt->rx_dedup[rt->rx_dedup_next % YUDI_AWDL_DATA_DEDUP_SLOTS];
    rt->rx_dedup_next = (uint8_t)((rt->rx_dedup_next + 1u) % YUDI_AWDL_DATA_DEDUP_SLOTS);
    memcpy(slot->sa, sa, 6);
    slot->sc = sc;
    slot->tid = tid;
    slot->valid = 1u;
    return 0;
}

static void enqueue_rx_eth_locked(struct yudi_awdl_runtime *rt, const uint8_t *eth, size_t len, uint64_t now_ms)
{
    if (len < 14u || len > NW_AWDL_MAX_ETH_FRAME) {
        rt->proto.stats.rx_data_dropped++;
        return;
    }
    if (rt->rx_count >= YUDI_AWDL_DATA_RX_CAP) {
        rt->proto.stats.rx_data_dropped++;
        return;
    }
    struct yudi_awdl_eth_slot *s = &rt->rx_q[rt->rx_tail];
    s->queued_ms = now_ms;
    s->len = (uint16_t)len;
    memcpy(s->eth, eth, len);
    rt->rx_tail = (rt->rx_tail + 1u) % YUDI_AWDL_DATA_RX_CAP;
    rt->rx_count++;
}

static int yudi_awdl_eth_is_non_xfer_ctrl(const uint8_t *eth, size_t len, int *is_icmp_echo_out)
{
    if (is_icmp_echo_out) {
        *is_icmp_echo_out = 0;
    }
    if (!eth || len < 14u || (eth[0] & 1u) != 0u) {
        return 1;
    }
    if (eth[12] == 0x86u && eth[13] == 0xddu && len >= 54u) {
        uint8_t nh = eth[20];
        if (nh == 6u) {
            if (len < 74u) {
                return 1; /* Truncated TCP header */
            }
            uint8_t doff = (uint8_t)((eth[66] >> 4) * 4u);
            size_t tcp_hlen = (doff >= 20u) ? (size_t)doff : 20u;
            uint8_t flags = eth[67];
            if ((flags & 0x04u) != 0u) {
                return 1; /* TCP RST */
            }
            if ((flags & 0x02u) == 0u && len <= 54u + tcp_hlen) {
                return 1; /* 0-payload TCP ACK / FIN (not SYN) */
            }
        } else if (nh == 17u) {
            if (len < 62u) {
                return 1; /* Truncated UDP header */
            }
            uint16_t sport = (uint16_t)(((uint16_t)eth[54] << 8) | eth[55]);
            uint16_t dport = (uint16_t)(((uint16_t)eth[56] << 8) | eth[57]);
            if (sport == 5353u || dport == 5353u || len <= 62u) {
                return 1; /* mDNS or 0-byte UDP */
            }
        } else if (nh == 58u) {
            if (len < 58u) {
                return 1; /* Truncated ICMPv6 header */
            }
            uint8_t type = eth[54];
            if (type >= 133u && type <= 137u) {
                return 1; /* NDP RS/RA/NS/NA/Redirect */
            }
            if (type == 128u || type == 129u) {
                if (is_icmp_echo_out) {
                    *is_icmp_echo_out = 1;
                }
                return 0;
            }
        }
    }
    return 0;
}

static void note_rx_eth_fast_locked(struct yudi_awdl_runtime *rt, const uint8_t *eth, size_t len,
                                    int csum_ok, uint64_t now_ms)
{
    rt->proto.stats.rx_data++;
    if (csum_ok) {
        rt->rx_hw_csum_ok++;
    }
    rt->last_data_ms = now_ms ? now_ms : 1ULL;
    int is_echo = 0;
    int non_ctrl = yudi_awdl_eth_is_non_xfer_ctrl(eth, len, &is_echo);
    uint8_t sta_up_snap = __atomic_load_n(&rt->last_sta_up, __ATOMIC_RELAXED);
    uint64_t hold_ms = sta_up_snap ? YUDI_AWDL_HWDP_STA_XFER_HOLD_MS : YUDI_AWDL_HWDP_XFER_HOLD_MS;
    if (rt->proto.peer_count > 0u && !non_ctrl) {
        uint64_t cur_hold = __atomic_load_n(&rt->hwdp_xfer_hold_until_ms, __ATOMIC_RELAXED);
        if (is_echo) {
            if (rt->proto.escalate_until_ms < now_ms + YUDI_AWDL_HWDP_STA_XFER_HOLD_MS) {
                rt->proto.escalate_until_ms = now_ms + YUDI_AWDL_HWDP_STA_XFER_HOLD_MS;
            }
            if ((__atomic_load_n(&rt->hwdp_active, __ATOMIC_RELAXED) || !sta_up_snap) &&
                cur_hold < now_ms + hold_ms) {
                __atomic_store_n(&rt->hwdp_xfer_hold_until_ms, now_ms + hold_ms, __ATOMIC_RELAXED);
            }
        } else if (!sta_up_snap || __atomic_load_n(&rt->hwdp_active, __ATOMIC_RELAXED) || len > 512u) {
            if (cur_hold < now_ms + hold_ms) {
                __atomic_store_n(&rt->hwdp_xfer_hold_until_ms, now_ms + hold_ms, __ATOMIC_RELAXED);
            }
        } else {
            if (!rt->rx_bulk_win_ms || now_ms < rt->rx_bulk_win_ms ||
                (now_ms - rt->rx_bulk_win_ms) > 250ULL) {
                rt->rx_bulk_win_ms = now_ms ? now_ms : 1ULL;
                rt->rx_bulk_pkts = 1u;
            } else if (rt->rx_bulk_pkts < 65535u) {
                rt->rx_bulk_pkts++;
            }
            if (rt->rx_bulk_pkts >= 8u && cur_hold < now_ms + hold_ms) {
                __atomic_store_n(&rt->hwdp_xfer_hold_until_ms, now_ms + hold_ms, __ATOMIC_RELAXED);
            }
        }
    }
    /* Coalesce redundant peer-table scans on large unicast frames within the same millisecond,
     * ONLY once escalation is already active so a same-ms SYN after an ACK is never skipped. */
    int skip_note = ((eth[0] & 1u) == 0u && len > 90u &&
                     now_ms == rt->rx_last_touch_ms &&
                     memcmp(eth + 6, rt->rx_last_touch_sa, 6) == 0 &&
                     nw_awdl_proto_is_escalated(&rt->proto, now_ms));
    if (!skip_note) {
        if (nw_awdl_proto_note_rx_eth(&rt->proto, eth, len, now_ms) ||
            nw_awdl_proto_is_escalated(&rt->proto, now_ms)) {
            rt->rx_last_touch_ms = now_ms;
            memcpy(rt->rx_last_touch_sa, eth + 6, 6);
        }
    }
}

static void deliver_rx_eth_direct(struct yudi_awdl_runtime *rt, const uint8_t *eth, size_t len,
                                  int csum_ok, uint64_t now_ms)
{
    nw_wifi_awdl_rx_csum_fn csum_cb = 0;
    void (*rx_cb)(const uint8_t *, size_t) = 0;

    awdl_lock();
    if (!rt->proto.enabled || len < 14u || len > NW_AWDL_MAX_ETH_FRAME) {
        if (rt->proto.enabled) {
            rt->proto.stats.rx_data_dropped++;
        }
        awdl_unlock();
        return;
    }
    note_rx_eth_fast_locked(rt, eth, len, csum_ok, now_ms);
    csum_cb = __atomic_load_n(&g_rx_csum_fn, __ATOMIC_ACQUIRE);
    rx_cb = g_ev.rx;
    if (!csum_cb && !rx_cb) {
        enqueue_rx_eth_locked(rt, eth, len, now_ms);
    }
    awdl_unlock();

    if (csum_cb) {
        csum_cb(eth, len, csum_ok);
        __atomic_store_n(&rt->rx_pending_flush, 1, __ATOMIC_RELEASE);
    } else if (rx_cb) {
        rx_cb(eth, len);
        __atomic_store_n(&rt->rx_pending_flush, 1, __ATOMIC_RELEASE);
    }
}

static int ba_rx_try_ingest(struct yudi_awdl_runtime *rt, const uint8_t *frame, size_t len, int path_tag)
{
    if (!rt || !frame || len < 27u) {
        return 0;
    }
    uint16_t fc = (uint16_t)(frame[0] | ((uint16_t)frame[1] << 8));
    if ((fc & 0x00fcu) != 0x00d0u || frame[24] != 3u) {
        return 0; /* Not WLAN_CATEGORY_BACK Action */
    }
    uint64_t now_ms = awdl_now_ms();
    awdl_lock();
    if (!rt->proto.enabled || memcmp(frame + 4, rt->proto.self_mac, 6) != 0) {
        awdl_unlock();
        return 0;
    }
    uint8_t act = frame[25];
    if ((act == 0u || act == 1u) && len >= 33u && rt->ba_rx_count < YUDI_AWDL_BA_RX_Q_SLOTS) {
        struct yudi_awdl_ba_rx_event *ev = &rt->ba_rx_q[rt->ba_rx_tail];
        memset(ev, 0, sizeof *ev);
        ev->action = act;
        ev->token = frame[26];
        ev->received_ms = now_ms;
        ev->path_tag = (int8_t)path_tag;
        unsigned bap_off = (act == 0u) ? 27u : 29u;
        uint16_t bap = (uint16_t)(frame[bap_off] | ((uint16_t)frame[bap_off + 1u] << 8));
        ev->amsdu = (bap & 1u) ? 1u : 0u;
        ev->immediate = (bap & 2u) ? 1u : 0u;
        if (act == 1u) {
            ev->status = (uint16_t)(frame[27] | ((uint16_t)frame[28] << 8));
        }
        ev->tid = (uint8_t)((bap >> 2) & 0x0fu);
        ev->win_sz = (uint16_t)((bap >> 6) & 0x3ffu);
        if (act == 1u) {
            rt->ba_last_resp_status = ev->status;
            rt->ba_last_resp_win = ev->win_sz;
        }
        if (act == 0u) {
            uint16_t ssc = (uint16_t)(frame[31] | ((uint16_t)frame[32] << 8));
            ev->ssn = (uint16_t)(ssc >> 4);
            rt->ba_req_rx++;
            if (__atomic_load_n(&rt->hwdp_xfer_hold_until_ms, __ATOMIC_RELAXED) < now_ms + 1000ULL) {
                __atomic_store_n(&rt->hwdp_xfer_hold_until_ms, now_ms + 1000ULL, __ATOMIC_RELAXED);
            }
        }
        memcpy(ev->sa, frame + 10, 6);
        memcpy(ev->bssid, frame + 16, 6);
        rt->ba_rx_tail = (rt->ba_rx_tail + 1u) % YUDI_AWDL_BA_RX_Q_SLOTS;
        rt->ba_rx_count++;
    }
    awdl_unlock();
    return 1;
}

static int awdl_is_llc_snap_hdr(const uint8_t *llc, size_t avail)
{
    if (avail < NW_AWDL_LLC_LEN || llc[0] != 0xaau || llc[1] != 0xaau || llc[2] != 0x03u) {
        return 0;
    }
    if (llc[3] == 0x00u && llc[4] == 0x17u && llc[5] == 0xf2u && llc[6] == 0x08u && llc[7] == 0x00u) {
        return 1;
    }
    return (llc[3] == 0x00u && llc[4] == 0x00u && (llc[5] == 0x00u || llc[5] == 0xf8u)) ? 1 : 0;
}

/* ---- HWDP Registration & Lock-Free Hooks ---- */

void yudi_awdl_register_hw_dp(const struct yudi_awdl_hw_dp_ops *ops, void *hw_ctx)
{
    __atomic_store_n(&g_hwdp_ctx, hw_ctx, __ATOMIC_RELEASE);
    __atomic_store_n(&g_hwdp_ops, ops, __ATOMIC_RELEASE);
}

void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]))
{
    __atomic_store_n(&g_hwdp_addba_fn, fn, __ATOMIC_RELEASE);
}

void yudi_awdl_set_hwdp_vdev_id(int vdev_id)
{
    __atomic_store_n(&g_awdl_hwdp_vdev_id, vdev_id, __ATOMIC_RELEASE);
}

int yudi_awdl_is_hwdp_vdev(uint32_t vdev_id)
{
    int vid = __atomic_load_n(&g_awdl_hwdp_vdev_id, __ATOMIC_ACQUIRE);
    return (vid >= 0 && (uint32_t)vid == vdev_id) ? 1 : 0;
}

void yudi_awdl_hw_dp_tx_compl_hook(int status_code)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    uint32_t cur = __atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_ACQUIRE);
    while (cur > 0u) {
        if (__atomic_compare_exchange_n(&rt->tx_dp_inflight, &cur, cur - 1u, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            break;
        }
    }
    uint64_t now_ms = awdl_now_ms();
    __atomic_store_n(&rt->tx_dp_last_progress_ms, now_ms ? now_ms : 1ULL, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->hwdp_compl_last_status, status_code, __ATOMIC_RELAXED);
    if (status_code == 0) {
        __atomic_fetch_add(&rt->hwdp_compl_ok, 1u, __ATOMIC_RELAXED);
    } else {
        __atomic_fetch_add(&rt->hwdp_compl_fail, 1u, __ATOMIC_RELAXED);
    }
}

void yudi_awdl_hw_dp_tx_compl_ext_hook(int status_code, uint32_t ppdu_id,
                                       uint16_t peer_id, uint8_t try_cnt,
                                       int rate_valid, uint8_t pkt_type,
                                       uint8_t mcs, uint8_t bw, uint8_t sgi)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    yudi_awdl_hw_dp_tx_compl_hook(status_code);
    if (status_code == 0) {
        __atomic_store_n(&rt->txr_peer_id, peer_id, __ATOMIC_RELAXED);
        __atomic_store_n(&rt->txr_try_cnt, try_cnt, __ATOMIC_RELAXED);
        if (rate_valid) {
            __atomic_store_n(&rt->txr_pkt_type, pkt_type, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_mcs, mcs, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_bw, bw, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_sgi, sgi, __ATOMIC_RELAXED);
        }
        __atomic_fetch_add(&rt->txr_msdus, 1u, __ATOMIC_RELAXED);
        uint32_t prev = __atomic_exchange_n(&rt->txr_last_ppdu_id, ppdu_id, __ATOMIC_RELAXED);
        if (ppdu_id == 0u || ppdu_id != prev) {
            __atomic_fetch_add(&rt->txr_ppdus, 1u, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_cur_ppdu_msdus, 1u, __ATOMIC_RELAXED);
        } else {
            int rxcfg = __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED);
            int sw_ba = ((rxcfg & YUDI_AWDL_RXCFG_SW_ADDBA) && !(rxcfg & YUDI_AWDL_RXCFG_NO_SW_ADDBA)) ? 1 : 0;
            uint32_t run = __atomic_add_fetch(&rt->txr_cur_ppdu_msdus, 1u, __ATOMIC_RELAXED);
            uint32_t need_run = sw_ba ? 2u : 8u;
            if (run >= need_run) {
                __atomic_store_n(&rt->txr_ampdu_seen, 1u, __ATOMIC_RELAXED);
            }
        }
    }
}

int yudi_awdl_hw_dp_peer_kickout_hook(const uint8_t peer_mac[6])
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !peer_mac || !__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
        return 0;
    }
    int matched = 0;
    awdl_lock();
    if (__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
        int is_bss = (memcmp(peer_mac, yudi_awdl_bssid, 6) == 0);
        for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
            if (!rt->hwdp_peers[i].used) {
                continue;
            }
            if (is_bss || memcmp(rt->hwdp_peers[i].mac, peer_mac, 6) == 0) {
                rt->hwdp_peers[i].kickout_pending = 1u;
                rt->hwdp_peers[i].peer_ready = 0u;
                matched = 1;
            }
        }
    }
    awdl_unlock();
    return matched;
}

void yudi_awdl_hw_dp_bmiss_hook(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    /* Cycle 8B: Count-only — NEVER bounce HWDP vdev on BMISS (synthetic 00:25:00:ff:94:73 has no AP beacons). */
    __atomic_fetch_add(&rt->hwdp_bmiss_cnt, 1u, __ATOMIC_RELAXED);
}

int yudi_awdl_hwdp_busy(void)
{
    if (!__atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE)) {
        return 0;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
        return 0;
    }
    if (__atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_RELAXED) > 0u ||
        __atomic_load_n(&rt->tx_count, __ATOMIC_RELAXED) > 0u ||
        __atomic_load_n(&rt->rx_count, __ATOMIC_RELAXED) > 0u) {
        return 1;
    }
    uint64_t now_ms = awdl_now_ms();
    uint64_t last_d = __atomic_load_n(&rt->last_data_ms, __ATOMIC_RELAXED);
    return (last_d && now_ms >= last_d && (now_ms - last_d) <= 250ULL) ? 1 : 0;
}

int yudi_awdl_hwdp_scan_defer(void)
{
    if (!__atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE)) {
        return 0;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
        return 0;
    }
    if (__atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_RELAXED) > 0u ||
        __atomic_load_n(&rt->tx_count, __ATOMIC_RELAXED) > 0u ||
        __atomic_load_n(&rt->rx_count, __ATOMIC_RELAXED) > 0u) {
        return 1;
    }
    uint64_t now_ms = awdl_now_ms();
    uint64_t hold_until = __atomic_load_n(&rt->hwdp_xfer_hold_until_ms, __ATOMIC_RELAXED);
    if (hold_until && now_ms < hold_until) {
        return 1;
    }
    uint64_t last_d = __atomic_load_n(&rt->last_data_ms, __ATOMIC_RELAXED);
    return (last_d && now_ms >= last_d && (now_ms - last_d) <= 250ULL) ? 1 : 0;
}

void nw_wifi_awdl_set_rx_flush(void (*flush_fn)(void))
{
    __atomic_store_n(&g_rx_flush_fn, flush_fn, __ATOMIC_RELEASE);
}

void nw_wifi_awdl_set_rx_csum_hook(nw_wifi_awdl_rx_csum_fn fn)
{
    __atomic_store_n(&g_rx_csum_fn, fn, __ATOMIC_RELEASE);
}

/* ---- Hooks called from patched ath11k wmi.c / mac.c / dp_rx.c ---- */

int yudi_awdl_is_active(void)
{
    return __atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE);
}

int yudi_awdl_reinject_allowed(void)
{
    return (__atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED) & 0x4000) == 0 ? 1 : 0;
}

int yudi_awdl_sta_reinject_seen(uint16_t peer_id, uint8_t tid, uint16_t seq, uint64_t now_ns)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return 0;
    }
    awdl_lock();
    for (unsigned i = 0; i < YUDI_AWDL_STA_SEEN_SLOTS; i++) {
        struct yudi_awdl_sta_seen *e = &rt->sta_seen[i];
        if (e->when_ns && e->peer_id == peer_id && e->tid == tid && e->seq == seq &&
            now_ns >= e->when_ns && (now_ns - e->when_ns) < 250000000ULL) {
            awdl_unlock();
            return 1;
        }
    }
    struct yudi_awdl_sta_seen *slot = &rt->sta_seen[rt->sta_seen_next++ % YUDI_AWDL_STA_SEEN_SLOTS];
    slot->when_ns = now_ns ? now_ns : 1ULL;
    slot->peer_id = peer_id;
    slot->tid = tid;
    slot->seq = seq;
    awdl_unlock();
    return 0;
}

void yudi_awdl_note_sta_reinject(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (rt) {
        __atomic_fetch_add(&rt->sta_reinj_cnt, 1u, __ATOMIC_RELAXED);
    }
}

int yudi_awdl_roc_flags(void)
{
    return (__atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED) >> 8) & 3;
}

int yudi_awdl_hwdp_raw_encap(void)
{
    return (__atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED) & YUDI_AWDL_RXCFG_HWDP_RAW) ? 1 : 0;
}

int yudi_awdl_hwdp_wmi_addba(void)
{
    return (__atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED) & YUDI_AWDL_RXCFG_WMI_ADDBA) ? 1 : 0;
}

int yudi_awdl_hwdp_rxcfg(void)
{
    return __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED);
}

void yudi_awdl_get_peer_phy_caps(const uint8_t mac[6], uint16_t *ht_cap_out,
                                 uint8_t *mpdu_density_out, uint32_t *vht_cap_out)
{
    static const uint8_t k_dens_us[8] = { 0u, 1u, 1u, 1u, 2u, 4u, 8u, 16u };
    uint16_t ht_cap = 0x006fu;
    uint8_t mpdu_dens = 4u;
    uint32_t vht_cap = 0x03800030u;
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);

    if (rt && mac) {
        awdl_lock();
        for (unsigned i = 0; i < NW_AWDL_MAX_PEERS; i++) {
            const struct nw_awdl_peer *p = &rt->proto.peers[i];
            if (!p->in_use || memcmp(p->mac, mac, 6) != 0) {
                continue;
            }
            if (p->has_ht_caps) {
                uint16_t adv_ht = (uint16_t)((uint16_t)p->ht_caps[2] | ((uint16_t)p->ht_caps[3] << 8));
                uint8_t raw_dens = (uint8_t)((p->ht_caps[4] >> 2) & 0x7u);
                uint8_t dens_us = k_dens_us[raw_dens];
                mpdu_dens = (dens_us < 4u) ? 4u : dens_us;
                ht_cap = (uint16_t)(0x006fu | (adv_ht & 0x0800u) | (adv_ht & 0x0380u));
            }
            if (p->has_vht_caps) {
                uint32_t adv_vht = (uint32_t)p->vht_caps[2] |
                                   ((uint32_t)p->vht_caps[3] << 8) |
                                   ((uint32_t)p->vht_caps[4] << 16) |
                                   ((uint32_t)p->vht_caps[5] << 24);
                uint32_t max_mpdu = adv_vht & 0x3u;
                if (max_mpdu > 2u) {
                    max_mpdu = 2u;
                }
                vht_cap = 0x03800030u | max_mpdu | (adv_vht & 0x00000180u);
            }
            break;
        }
        awdl_unlock();
    }
    if (ht_cap_out) *ht_cap_out = ht_cap;
    if (mpdu_density_out) *mpdu_density_out = mpdu_dens;
    if (vht_cap_out) *vht_cap_out = vht_cap;
}

int yudi_awdl_is_dot11_data(const uint8_t *frame, size_t len)
{
    if (!frame || len < 24u) {
        return 0;
    }
    uint16_t fc = (uint16_t)(frame[0] | ((uint16_t)frame[1] << 8));
    return ((fc & 0x000cu) == 0x0008u && memcmp(frame + 16, yudi_awdl_bssid, 6) == 0) ? 1 : 0;
}

int yudi_awdl_is_p2p_vdev(uint32_t vdev_id)
{
    int p2p = __atomic_load_n(&g_awdl_p2p_vdev_id, __ATOMIC_ACQUIRE);
    return (p2p >= 0 && (uint32_t)p2p == vdev_id) ? 1 : 0;
}

uint32_t yudi_awdl_active_roc_freq(void)
{
    return __atomic_load_n(&g_awdl_active_roc_freq, __ATOMIC_ACQUIRE);
}

/* Called under ar->data_lock in wmi.c/mac.c: MUST be strictly lock-free & non-blocking!
 * event_kind: 1 = FOREIGN_CHAN, 2 = COMPLETE, 3 = ERROR. */
void yudi_awdl_scan_event_hook(int event_kind, uint32_t freq_mhz)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    if (event_kind == 1) {
        __atomic_store_n(&rt->scan_ev_foreign_freq, freq_mhz, __ATOMIC_RELAXED);
        __atomic_store_n(&rt->scan_ev_foreign, 1, __ATOMIC_RELEASE);
    } else if (event_kind == 2) {
        __atomic_store_n(&rt->scan_ev_complete, 1, __ATOMIC_RELEASE);
    } else if (event_kind == 3) {
        __atomic_store_n(&rt->scan_ev_error, 1, __ATOMIC_RELEASE);
        __atomic_store_n(&rt->scan_ev_complete, 1, __ATOMIC_RELEASE);
    }
}

void yudi_awdl_wmi_tx_compl_hook(uint32_t status, int offchan)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !offchan) {
        return;
    }
    uint32_t cur = __atomic_load_n(&rt->wmi_tx_inflight, __ATOMIC_ACQUIRE);
    while (cur > 0u) {
        if (__atomic_compare_exchange_n(&rt->wmi_tx_inflight, &cur, cur - 1u, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            break;
        }
    }
    __atomic_store_n(&rt->wmi_tx_compl_last_status, status, __ATOMIC_RELAXED);
    if (status == 0u) {
        __atomic_fetch_add(&rt->wmi_tx_compl_ok, 1u, __ATOMIC_RELAXED);
    } else {
        __atomic_fetch_add(&rt->wmi_tx_compl_err, 1u, __ATOMIC_RELAXED);
    }
}

int yudi_awdl_wmi_mgmt_rx_hook(const uint8_t *frame, size_t len, uint32_t freq_mhz, int8_t rssi_dbm)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !__atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE)) {
        return 0;
    }
    if (ba_rx_try_ingest(rt, frame, len, 0)) {
        return 1;
    }
    if (!nw_awdl_is_action_frame(frame, len)) {
        return 0;
    }
    uint64_t ts_us = awdl_now_us();
    awdl_lock();
    if (!rt->proto.enabled) {
        awdl_unlock();
        return 0;
    }
    uint32_t f = freq_mhz ? freq_mhz : rt->roc_freq;
    enum nw_mgmt_rx_class cls = nw_awdl_rx_ring_ingest(&rt->mgmt_rx, frame, len, f, rssi_dbm, ts_us);
    rt->rx_wmi_cnt++;
    awdl_unlock();
    return (cls != NW_MGMT_RX_OTHER) ? 1 : 0;
}

int yudi_awdl_dp_rx_dot11_hook(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !__atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE) || !dot11 || len < 24u) {
        return 0;
    }
    int base_path = path_tag & 0xff;
    int csum_ok = ((path_tag & YUDI_AWDL_RX_PATH_CSUM_OK) != 0) &&
                  !(__atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED) & YUDI_AWDL_RXCFG_NO_RX_CSUM);

    if (ba_rx_try_ingest(rt, dot11, len, base_path)) {
        return 1;
    }
    if (nw_awdl_is_action_frame(dot11, len)) {
        uint64_t ts_us = awdl_now_us();
        awdl_lock();
        if (!rt->proto.enabled) {
            awdl_unlock();
            return 0;
        }
        uint32_t f = freq_mhz ? freq_mhz : rt->roc_freq;
        enum nw_mgmt_rx_class cls = nw_awdl_rx_ring_ingest(&rt->mgmt_rx, dot11, len, f, rssi, ts_us);
        if (base_path == 1) rt->rx_rxdma_cnt++;
        else if (base_path == 2) rt->rx_wbm_cnt++;
        else rt->rx_dp_cnt++;
        awdl_unlock();
        return (cls != NW_MGMT_RX_OTHER) ? 1 : 0;
    }
    uint16_t fc = (uint16_t)(dot11[0] | ((uint16_t)dot11[1] << 8));
    if ((fc & 0x000cu) == 0x0008u && memcmp(dot11 + 16, yudi_awdl_bssid, 6) == 0) {
        uint64_t now_ms = awdl_now_ms();
        uint8_t eth_buf[1520];
        /* Single-copy direct decap into stack buffer via nw_awdl_llc_payload_to_eth() so
         * macOS double-RFC1042, 1500 B + trailing DMA/FCS pad, and WCN6855 QoS-stripped
         * NATIVE_WIFI frames all decap cleanly while Protected frames are rejected. */
        size_t eth_len = 0u;
        if ((fc & 0x4000u) == 0u && (fc & 0x0300u) == 0u && (fc & 0x0040u) == 0u) {
            size_t hdr_len = 24u;
            if ((fc & 0x0080u) != 0u) {
                if ((fc & 0x8000u) == 0u && len >= 32u &&
                    dot11[24] == 0xaau && dot11[25] == 0xaau && dot11[26] == 0x03u &&
                    !(len >= 34u && dot11[26] == 0xaau && dot11[27] == 0xaau && dot11[28] == 0x03u)) {
                    hdr_len = 24u;
                } else {
                    hdr_len += 2u;
                    if ((fc & 0x8000u) != 0u) {
                        hdr_len += 4u;
                    }
                }
            }
            if (len > hdr_len) {
                if (nw_awdl_llc_payload_to_eth(dot11 + 4, dot11 + 10, dot11 + hdr_len,
                                               len - hdr_len, eth_buf, NW_AWDL_MAX_ETH_FRAME, &eth_len) != 0) {
                    eth_len = yudi_awdl_data_to_eth(dot11, len, eth_buf, NW_AWDL_MAX_ETH_FRAME);
                }
            }
        }
        nw_wifi_awdl_rx_csum_fn csum_cb = 0;
        void (*rx_cb)(const uint8_t *, size_t) = 0;

        awdl_lock();
        if (!rt->proto.enabled) {
            awdl_unlock();
            return 0;
        }
        if (base_path == 1) rt->rx_rxdma_cnt++;
        else if (base_path == 2) rt->rx_wbm_cnt++;
        else rt->rx_dp_cnt++;
        if (data_rx_is_dup_locked(rt, dot11, len, base_path)) {
            awdl_unlock();
            return 1;
        }
        if (eth_len >= 14u && eth_len <= NW_AWDL_MAX_ETH_FRAME) {
            note_rx_eth_fast_locked(rt, eth_buf, eth_len, csum_ok, now_ms);
            csum_cb = __atomic_load_n(&g_rx_csum_fn, __ATOMIC_ACQUIRE);
            rx_cb = g_ev.rx;
            if (!csum_cb && !rx_cb) {
                enqueue_rx_eth_locked(rt, eth_buf, eth_len, now_ms);
            }
            awdl_unlock();
            if (csum_cb) {
                csum_cb(eth_buf, eth_len, csum_ok);
                __atomic_store_n(&rt->rx_pending_flush, 1, __ATOMIC_RELEASE);
            } else if (rx_cb) {
                rx_cb(eth_buf, eth_len);
                __atomic_store_n(&rt->rx_pending_flush, 1, __ATOMIC_RELEASE);
            }
            return 1;
        }
        awdl_unlock();

        /* Software QoS A-MSDU multi-subframe extraction (QoS bit 7 set, non-protected, csum_ok=0). */
        int amsdu_ok = 0;
        size_t hdr_len = 24u + ((fc & 0x0080u) ? 2u : 0u) + ((fc & 0x8000u) ? 4u : 0u);
        if ((fc & 0x4000u) == 0u && (fc & 0x0080u) != 0u && (fc & 0x0300u) == 0u &&
            len >= hdr_len && (dot11[24] & 0x80u) != 0u &&
            !awdl_is_llc_snap_hdr(dot11 + hdr_len, len - hdr_len)) {
            size_t pos = hdr_len;
            while (pos + 14u + NW_AWDL_LLC_LEN <= len) {
                const uint8_t *sub_da = dot11 + pos;
                const uint8_t *sub_sa = dot11 + pos + 6u;
                size_t sub_len = (size_t)(((uint16_t)dot11[pos + 12u] << 8) | dot11[pos + 13u]);
                if (sub_len < NW_AWDL_LLC_LEN || pos + 14u + sub_len > len) {
                    break;
                }
                size_t sub_eth_len = 0u;
                if (nw_awdl_llc_payload_to_eth(sub_da, sub_sa, dot11 + pos + 14u, sub_len,
                                               eth_buf, NW_AWDL_MAX_ETH_FRAME, &sub_eth_len) == 0) {
                    deliver_rx_eth_direct(rt, eth_buf, sub_eth_len, 0, now_ms);
                    amsdu_ok = 1;
                }
                size_t step = (14u + sub_len + 3u) & ~((size_t)3u);
                if (step == 0u || step > len - pos) {
                    break;
                }
                pos += step;
            }
        }
        if (!amsdu_ok) {
            awdl_lock();
            rt->proto.stats.rx_data_dropped++;
            awdl_unlock();
        }
        return 1;
    }
    return 0;
}

int yudi_awdl_dp_rx_eth_hook(const uint8_t *eth, size_t len, int8_t rssi, uint32_t freq_mhz, int path_tag)
{
    (void)rssi;
    (void)freq_mhz;
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !__atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE) || !eth || len < 14u || len > NW_AWDL_MAX_ETH_FRAME) {
        return 0;
    }
    int base_path = path_tag & 0xff;
    int csum_ok = ((path_tag & YUDI_AWDL_RX_PATH_CSUM_OK) != 0) &&
                  !(__atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED) & YUDI_AWDL_RXCFG_NO_RX_CSUM);
    uint64_t now_ms = awdl_now_ms();
    nw_wifi_awdl_rx_csum_fn csum_cb = 0;
    void (*rx_cb)(const uint8_t *, size_t) = 0;

    awdl_lock();
    if (!rt->proto.enabled) {
        awdl_unlock();
        return 0;
    }
    if (base_path == 1) rt->rx_rxdma_cnt++;
    else if (base_path == 2) rt->rx_wbm_cnt++;
    else rt->rx_dp_cnt++;
    note_rx_eth_fast_locked(rt, eth, len, csum_ok, now_ms);
    csum_cb = __atomic_load_n(&g_rx_csum_fn, __ATOMIC_ACQUIRE);
    rx_cb = g_ev.rx;
    if (!csum_cb && !rx_cb) {
        enqueue_rx_eth_locked(rt, eth, len, now_ms);
    }
    awdl_unlock();

    if (csum_cb) {
        csum_cb(eth, len, csum_ok);
        __atomic_store_n(&rt->rx_pending_flush, 1, __ATOMIC_RELEASE);
    } else if (rx_cb) {
        rx_cb(eth, len);
        __atomic_store_n(&rt->rx_pending_flush, 1, __ATOMIC_RELEASE);
    }
    return 1;
}

void yudi_awdl_mon_status_hook(uint8_t rssi_comb, uint32_t num_mpdu_fcs_ok)
{
    (void)rssi_comb;
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    rt->rx_mon_ppdu++;
    rt->rx_mon_mpdu += num_mpdu_fcs_ok;
}

/* ---- Public nw_wifi_awdl_* ABI (survives _pong11_ symbol prefixing) ---- */

void nw_wifi_awdl_set_events(const struct nw_wifi_awdl_events *ev)
{
    awdl_lock();
    if (ev) {
        g_ev = *ev;
    } else {
        memset(&g_ev, 0, sizeof g_ev);
    }
    awdl_unlock();
}

int nw_wifi_awdl_configure(int enable, uint32_t oper_mode, const uint8_t *mac_override)
{
    struct nw_wifi_awdl_status st_snap;
    struct nw_wifi_awdl_events ev_snap;
    int notify_bt_off = 0;
    uint64_t now_ms = awdl_now_ms();
    struct yudi_awdl_runtime *rt = 0;

    int sta_up_init = 0;
    if (enable) {
        struct nw_wifi_status sta_st;
        memset(&sta_st, 0, sizeof sta_st);
        nw_wifi_status_get(&sta_st);
        sta_up_init = (sta_st.state == NW_STA_UP) ? 1 : 0;
        rt = yudi_awdl_rt_ensure();
        if (!rt) {
            return -ENOMEM;
        }
    } else {
        rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    }

    awdl_lock();
    if (!rt) {
        memset(&st_snap, 0, sizeof st_snap);
        ev_snap = g_ev;
        __atomic_store_n(&g_awdl_active, 0, __ATOMIC_RELEASE);
        awdl_unlock();
        if (ev_snap.state_changed) {
            ev_snap.state_changed(&st_snap);
        }
        return 0;
    }
    if (enable) {
        int mac_changed = 0;
        if (mac_override && nw_p2p_mac_is_valid_unicast(mac_override)) {
            mac_changed = (memcmp(rt->proto.self_mac, mac_override, 6) != 0);
            memcpy(rt->proto.self_mac, mac_override, 6);
            nw_awdl_mac_to_ipv6_ll(mac_override, rt->proto.self_ipv6_ll);
            if (mac_changed) {
                nw_awdl_proto_set_enabled(&rt->proto, false, 0u, now_ms);
            }
        }
        rt->proto.election.self_metric = YUDI_AWDL_SELF_METRIC;
        if (rt->proto.peer_count == 0u) {
            memcpy(rt->proto.election.master_addr, rt->proto.self_mac, 6);
            memcpy(rt->proto.election.sync_addr, rt->proto.self_mac, 6);
            rt->proto.election.dist_to_master = 0u;
            rt->proto.election.master_metric = YUDI_AWDL_SELF_METRIC;
        }
        nw_awdl_proto_set_enabled(&rt->proto, true, oper_mode ? oper_mode : NW_AWDL_OPER_MODE_AUTO, now_ms);
        nw_awdl_rx_ring_set_enabled(&rt->mgmt_rx, true);
        __atomic_store_n(&rt->last_sta_up, (uint8_t)sta_up_init, __ATOMIC_RELAXED);
        rt->disc_sweep_idx = 0u;
        rt->cancel_req = (mac_changed && rt->roc_active) ? 1 : 0;
        if (now_ms >= rt->discovery_boost_cooldown_until_ms) {
            rt->discovery_boost_until_ms = now_ms + YUDI_AWDL_DISC_BOOST_MS;
            rt->discovery_boost_cooldown_until_ms = rt->discovery_boost_until_ms + YUDI_AWDL_DISC_COOLDOWN_MS;
        }
        __atomic_store_n(&g_awdl_active, 1, __ATOMIC_RELEASE);
    } else {
        if (mac_override && nw_p2p_mac_is_valid_unicast(mac_override)) {
            memcpy(rt->proto.self_mac, mac_override, 6);
            nw_awdl_mac_to_ipv6_ll(mac_override, rt->proto.self_ipv6_ll);
            if (rt->proto.peer_count == 0u) {
                memcpy(rt->proto.election.master_addr, rt->proto.self_mac, 6);
                memcpy(rt->proto.election.sync_addr, rt->proto.self_mac, 6);
            }
        }
        nw_awdl_proto_set_enabled(&rt->proto, false, oper_mode, now_ms);
        rt->proto.election.self_metric = YUDI_AWDL_SELF_METRIC;
        rt->proto.election.master_metric = YUDI_AWDL_SELF_METRIC;
        nw_awdl_rx_ring_set_enabled(&rt->mgmt_rx, false);
        nw_awdl_rx_ring_flush(&rt->mgmt_rx);
        __atomic_store_n(&g_awdl_active, 0, __ATOMIC_RELEASE);
        __atomic_store_n(&g_awdl_active_roc_freq, 0u, __ATOMIC_RELEASE);
        if (rt->roc_active || rt->hwdp_active) {
            rt->cancel_req = 1;
        }
        rt->roc_ready = 0;
        rt->disc_sweep_idx = 0u;
        __atomic_store_n(&rt->hwdp_xfer_hold_until_ms, 0ULL, __ATOMIC_RELAXED);
        rt->rx_bulk_pkts = 0u;
        rt->rx_bulk_win_ms = 0ULL;
        rt->act_head = rt->act_tail = rt->act_count = 0;
        rt->tx_head = rt->tx_tail = rt->tx_count = 0;
        rt->rx_head = rt->rx_tail = rt->rx_count = 0;
        rt->ba_rx_head = rt->ba_rx_tail = rt->ba_rx_count = 0;
        if (rt->bt_coex_ch6) {
            rt->bt_coex_ch6 = 0;
            notify_bt_off = 1;
        }
    }
    fill_status_locked(rt, &st_snap, now_ms);
    rt->last_enabled = st_snap.enabled;
    rt->last_is_master = st_snap.is_master;
    rt->last_peer_count = st_snap.peer_count;
    rt->last_peer_events = rt->proto.stats.peers_added + rt->proto.stats.peers_expired;
    ev_snap = g_ev;
    awdl_unlock();

    if (ev_snap.state_changed) {
        ev_snap.state_changed(&st_snap);
    }
    if (notify_bt_off && ev_snap.bt_coex_changed) {
        ev_snap.bt_coex_changed(0);
    }
    return 0;
}

int nw_wifi_awdl_set_chanseq(const uint16_t *freqs_mhz, size_t count)
{
    if (count > NW_AWDL_CHANSEQ_LEN || (count && !freqs_mhz)) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = yudi_awdl_rt_ensure();
    if (!rt) {
        return -ENOMEM;
    }
    awdl_lock();
    int rc = nw_awdl_proto_set_chanseq_mhz(&rt->proto, freqs_mhz, count);
    if (rc == 0) {
        rt->disc_sweep_idx = 0u;
    }
    awdl_unlock();
    return rc == 0 ? 0 : -EINVAL;
}

void nw_wifi_awdl_status_get(struct nw_wifi_awdl_status *out)
{
    if (!out) {
        return;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        memset(out, 0, sizeof *out);
        return;
    }
    uint64_t now_ms = awdl_now_ms();
    awdl_lock();
    fill_status_locked(rt, out, now_ms);
    awdl_unlock();
}

void nw_wifi_awdl_sleep_quiesce(void)
{
    (void)nw_wifi_awdl_configure(0, 0, 0);
}

int nw_wifi_awdl_set_service_tlvs(const uint8_t *tlvs, size_t len)
{
    if (len > NW_AWDL_MAX_SERVICE_TLVS || (len && !tlvs)) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = yudi_awdl_rt_ensure();
    if (!rt) {
        return -ENOMEM;
    }
    awdl_lock();
    int rc = nw_awdl_proto_set_service_tlvs(&rt->proto, tlvs, len);
    if (rc == 0) {
        uint64_t now_ms = awdl_now_ms();
        if (now_ms >= rt->discovery_boost_cooldown_until_ms) {
            rt->discovery_boost_until_ms = now_ms + YUDI_AWDL_DISC_BOOST_MS;
            rt->discovery_boost_cooldown_until_ms = rt->discovery_boost_until_ms + YUDI_AWDL_DISC_COOLDOWN_MS;
        }
    }
    awdl_unlock();
    return rc == 0 ? 0 : -EINVAL;
}

int nw_wifi_awdl_tx_action(const uint8_t *dst_mac, uint32_t freq_mhz, const uint8_t *action_body, size_t len)
{
    if (!dst_mac || !action_body || len == 0u || len > YUDI_AWDL_ACT_BODY_MAX) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    awdl_lock();
    if (!rt || !rt->proto.enabled) {
        awdl_unlock();
        return -ENETDOWN;
    }
    if (rt->act_count >= YUDI_AWDL_ACT_QUEUE_CAP) {
        awdl_unlock();
        return -ENOBUFS;
    }
    struct yudi_awdl_act_slot *slot = &rt->act_q[rt->act_tail];
    memcpy(slot->dst_mac, dst_mac, 6);
    slot->freq_mhz = freq_mhz;
    slot->len = (uint16_t)len;
    memcpy(slot->body, action_body, len);
    rt->act_tail = (rt->act_tail + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
    rt->act_count++;
    awdl_unlock();
    return 0;
}

static void tx_prune_stale_locked(struct yudi_awdl_runtime *rt, uint64_t now_ms)
{
    while (rt->tx_count > 0u) {
        struct yudi_awdl_eth_slot *head = &rt->tx_q[rt->tx_head];
        if (head->queued_ms && now_ms >= head->queued_ms &&
            (now_ms - head->queued_ms) > YUDI_AWDL_TX_STALE_MS) {
            rt->tx_head = (rt->tx_head + 1u) % YUDI_AWDL_DATA_TX_CAP;
            rt->tx_count--;
            rt->tx_stale_drop++;
        } else {
            break;
        }
    }
}

static uint32_t yudi_be32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static int yudi_parse_ipv6_tcp(const uint8_t *eth, size_t len,
                               uint32_t *seq_out, uint32_t *ack_out,
                               uint8_t *flags_out, uint16_t *plen_out,
                               int *has_special_opts_out)
{
    if ((eth[0] & 1u) != 0u || len < 74u) {
        return 0;
    }
    if (eth[12] != 0x86u || eth[13] != 0xddu || (eth[14] >> 4) != 6u || eth[20] != 6u) {
        return 0;
    }
    uint16_t ip6_plen = (uint16_t)(((uint16_t)eth[18] << 8) | eth[19]);
    if (54u + (size_t)ip6_plen > len) {
        return 0;
    }
    size_t tcp_hlen = (size_t)((eth[66] >> 4) & 0x0fu) * 4u;
    if (tcp_hlen < 20u || tcp_hlen > (size_t)ip6_plen) {
        return 0;
    }
    int special = 0;
    size_t pos = 74u;
    size_t end = 54u + tcp_hlen;
    while (pos < end) {
        uint8_t kind = eth[pos];
        if (kind == 0u) {
            break; /* EOL */
        }
        if (kind == 1u) {
            pos++; /* NOP */
            continue;
        }
        if (pos + 1u >= end) {
            special = 1; /* Truncated option TLV */
            break;
        }
        uint8_t olen = eth[pos + 1u];
        if (olen < 2u || pos + (size_t)olen > end) {
            special = 1; /* Malformed option length */
            break;
        }
        /* Allow ONLY TCP Timestamp (kind=8, len=10); preserve SACK (kind=5) & all others! */
        if (!(kind == 8u && olen == 10u)) {
            special = 1;
        }
        pos += (size_t)olen;
    }
    *seq_out = yudi_be32(eth + 58);
    *ack_out = yudi_be32(eth + 62);
    *flags_out = eth[67];
    *plen_out = (uint16_t)((size_t)ip6_plen - tcp_hlen);
    *has_special_opts_out = special;
    return 1;
}

static int tx_dedup_ipv6_tcp_locked(struct yudi_awdl_runtime *rt, const uint8_t *eth, size_t len, uint64_t now_ms)
{
    if (rt->tx_count == 0u) {
        return 0;
    }
    uint32_t new_seq = 0u, new_ack = 0u;
    uint8_t new_flags = 0u;
    uint16_t new_plen = 0u;
    int new_special = 0;
    if (!yudi_parse_ipv6_tcp(eth, len, &new_seq, &new_ack, &new_flags, &new_plen, &new_special)) {
        return 0;
    }
    int new_is_pure_ack = (new_plen == 0u && (new_flags & 0x07u) == 0u && (new_flags & 0x10u) != 0u);
    int ampdu_live = __atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) ? 1 : 0;
    if (ampdu_live && !new_is_pure_ack) {
        return 0;
    }
    unsigned cap_scan = ampdu_live ? 4u : (unsigned)YUDI_AWDL_TX_DEDUP_TAIL;
    unsigned scan = rt->tx_count < cap_scan ? rt->tx_count : cap_scan;
    for (unsigned k = 0; k < scan; k++) {
        unsigned idx = (rt->tx_tail + YUDI_AWDL_DATA_TX_CAP - 1u - k) % YUDI_AWDL_DATA_TX_CAP;
        struct yudi_awdl_eth_slot *s = &rt->tx_q[idx];
        if (s->len < 74u ||
            memcmp(s->eth, eth, 6) != 0 ||
            memcmp(s->eth + 22, eth + 22, 36) != 0) {
            continue;
        }
        uint32_t old_seq = 0u, old_ack = 0u;
        uint8_t old_flags = 0u;
        uint16_t old_plen = 0u;
        int old_special = 0;
        if (!yudi_parse_ipv6_tcp(s->eth, s->len, &old_seq, &old_ack, &old_flags, &old_plen, &old_special)) {
            continue;
        }
        if (!new_is_pure_ack) {
            /* Data / SYN / FIN / RST: deduplicate ONLY identical retransmits. */
            if (s->len == (uint16_t)len && old_seq == new_seq &&
                old_plen == new_plen && old_flags == new_flags) {
                memcpy(s->eth, eth, len);
                s->queued_ms = now_ms ? now_ms : 1ULL;
                rt->tx_retrans_dedup++;
                return 1;
            }
        } else {
            /* Pure ACK: coalesce ONLY strictly advancing non-SACK ACKs; NEVER collapse Dup-ACKs or SACKs! */
            int old_is_pure_ack = (old_plen == 0u && (old_flags & 0x07u) == 0u && (old_flags & 0x10u) != 0u);
            if (old_is_pure_ack && old_seq == new_seq && old_flags == new_flags &&
                !old_special && !new_special && ((int32_t)(new_ack - old_ack) > 0)) {
                s->len = (uint16_t)len;
                memcpy(s->eth, eth, len);
                s->queued_ms = now_ms ? now_ms : 1ULL;
                rt->tx_retrans_dedup++;
                return 1;
            }
        }
    }
    return 0;
}

static void tx_note_enqueued_locked(struct yudi_awdl_runtime *rt, const uint8_t *eth, size_t len, uint64_t now_ms)
{
    rt->last_data_ms = now_ms ? now_ms : 1ULL;
    int is_echo = 0;
    int non_ctrl = yudi_awdl_eth_is_non_xfer_ctrl(eth, len, &is_echo);
    uint64_t hold_ms = __atomic_load_n(&rt->last_sta_up, __ATOMIC_RELAXED)
        ? YUDI_AWDL_HWDP_STA_XFER_HOLD_MS : YUDI_AWDL_HWDP_XFER_HOLD_MS;
    if (rt->proto.peer_count > 0u && !non_ctrl) {
        if (__atomic_load_n(&rt->hwdp_xfer_hold_until_ms, __ATOMIC_RELAXED) < now_ms + hold_ms) {
            __atomic_store_n(&rt->hwdp_xfer_hold_until_ms, now_ms + hold_ms, __ATOMIC_RELAXED);
        }
    }
    if (is_echo && rt->proto.escalate_until_ms < now_ms + YUDI_AWDL_HWDP_STA_XFER_HOLD_MS) {
        rt->proto.escalate_until_ms = now_ms + YUDI_AWDL_HWDP_STA_XFER_HOLD_MS;
    }
    (void)nw_awdl_proto_note_tx_eth(&rt->proto, eth, len, now_ms);
}

int nw_wifi_awdl_tx(const uint8_t *eth, size_t len)
{
    if (!eth || len < 14u || len > NW_AWDL_MAX_ETH_FRAME) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    uint64_t now_ms = awdl_now_ms();
    awdl_lock();
    if (!rt || !rt->proto.enabled) {
        awdl_unlock();
        return -ENETDOWN;
    }
    tx_prune_stale_locked(rt, now_ms);
    if (tx_dedup_ipv6_tcp_locked(rt, eth, len, now_ms)) {
        tx_note_enqueued_locked(rt, eth, len, now_ms);
        awdl_unlock();
        return 0;
    }
    if (rt->tx_count >= YUDI_AWDL_DATA_TX_CAP) {
        awdl_unlock();
        return -ENOBUFS;
    }
    struct yudi_awdl_eth_slot *slot = &rt->tx_q[rt->tx_tail];
    slot->queued_ms = now_ms ? now_ms : 1ULL;
    slot->len = (uint16_t)len;
    memcpy(slot->eth, eth, len);
    rt->tx_tail = (rt->tx_tail + 1u) % YUDI_AWDL_DATA_TX_CAP;
    rt->tx_count++;
    tx_note_enqueued_locked(rt, slot->eth, len, now_ms);
    awdl_unlock();
    return 0;
}

int nw_wifi_awdl_tx_iov(const struct yudi_awdl_iov *iov, size_t iov_cnt, size_t total_len)
{
    if (!iov || iov_cnt == 0u || total_len < 14u || total_len > NW_AWDL_MAX_ETH_FRAME) {
        return -EINVAL;
    }
    size_t sum = 0u;
    for (size_t i = 0; i < iov_cnt; i++) {
        if (iov[i].len > 0u && !iov[i].base) {
            return -EINVAL;
        }
        if (iov[i].len > total_len - sum) {
            return -EINVAL;
        }
        sum += iov[i].len;
    }
    if (sum != total_len) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    uint64_t now_ms = awdl_now_ms();
    awdl_lock();
    if (!rt || !rt->proto.enabled) {
        awdl_unlock();
        return -ENETDOWN;
    }
    tx_prune_stale_locked(rt, now_ms);
    if (rt->tx_count >= YUDI_AWDL_DATA_TX_CAP) {
        awdl_unlock();
        return -ENOBUFS;
    }
    /* Gather directly into the next ring slot with zero heap allocation. */
    struct yudi_awdl_eth_slot *slot = &rt->tx_q[rt->tx_tail];
    size_t off = 0u;
    for (size_t i = 0; i < iov_cnt; i++) {
        if (iov[i].len > 0u) {
            memcpy(slot->eth + off, iov[i].base, iov[i].len);
            off += iov[i].len;
        }
    }
    if (tx_dedup_ipv6_tcp_locked(rt, slot->eth, total_len, now_ms)) {
        tx_note_enqueued_locked(rt, slot->eth, total_len, now_ms);
        awdl_unlock();
        return 0;
    }
    slot->queued_ms = now_ms ? now_ms : 1ULL;
    slot->len = (uint16_t)total_len;
    rt->tx_tail = (rt->tx_tail + 1u) % YUDI_AWDL_DATA_TX_CAP;
    rt->tx_count++;
    tx_note_enqueued_locked(rt, slot->eth, total_len, now_ms);
    awdl_unlock();
    return 0;
}

void yudi_awdl_roc_ready(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    awdl_lock();
    if (rt->roc_active && !rt->roc_ready) {
        rt->roc_ready = 1;
        rt->roc_ready_cnt++;
    }
    awdl_unlock();
}

void yudi_awdl_roc_expired(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }
    void (*bt_cb)(int) = 0;
    int notify_bt_off = 0;
    uint64_t now_ms = awdl_now_ms();

    awdl_lock();
    rt->roc_ready = 0;
    rt->roc_active = 0;
    rt->have_roc_end = 1;
    rt->last_roc_end_ms = now_ms;
    rt->last_roc_dwell_ms = rt->roc_dwell_ms;
    __atomic_store_n(&g_awdl_active_roc_freq, 0u, __ATOMIC_RELEASE);
    if (rt->bt_coex_ch6) {
        rt->bt_coex_ch6 = 0;
        notify_bt_off = 1;
        bt_cb = g_ev.bt_coex_changed;
    }
    awdl_unlock();

    if (notify_bt_off && bt_cb) {
        bt_cb(0);
    }
}

int yudi_awdl_tx_pending(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return 0;
    }
    int pending = 0;
    awdl_lock();
    if (rt->cancel_req || rt->rx_count > 0u || nw_awdl_rx_ring_count(&rt->mgmt_rx) > 0u ||
        rt->ba_rx_count > 0u || __atomic_load_n(&rt->rx_pending_flush, __ATOMIC_ACQUIRE)) {
        pending = 1;
    } else if (rt->proto.enabled && (rt->roc_ready || rt->hwdp_active) &&
               (rt->act_count > 0u || rt->tx_count > 0u)) {
        pending = 1;
    } else if (rt->proto.enabled && rt->hwdp_active) {
        for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
            if (rt->hwdp_peers[i].used && rt->hwdp_peers[i].kickout_pending) {
                pending = 1;
                break;
            }
        }
    }
    awdl_unlock();
    return pending;
}

int yudi_awdl_rx_frame(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz)
{
    return yudi_awdl_dp_rx_dot11_hook(dot11, len, rssi, freq_mhz, 3);
}

uint32_t nw_wifi_awdl_next_wait_us(uint32_t default_us)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt || !__atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE)) {
        return default_us;
    }
    uint32_t cap = default_us;
    uint64_t now_ms = awdl_now_ms();
    awdl_lock();
    if (rt->proto.enabled) {
        uint32_t dp_inf = __atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_RELAXED);
        int recent_burst = (rt->last_data_ms && now_ms >= rt->last_data_ms && (now_ms - rt->last_data_ms) <= 30ULL);
        int recent_tail = (rt->last_data_ms && now_ms >= rt->last_data_ms && (now_ms - rt->last_data_ms) <= 250ULL);
        if (recent_burst || rt->tx_count > 0u || rt->rx_count > 0u || dp_inf > 0u || rt->ba_rx_count > 0u) {
            uint32_t burst_cap = rt->hwdp_active ? 50u : 250u;
            if (cap > burst_cap) cap = burst_cap;
        } else if (recent_tail) {
            if (cap > 1000u) cap = 1000u;
        } else if ((rt->roc_active && rt->roc_ready) || rt->hwdp_active) {
            if (cap > 2000u) cap = 2000u;
        } else if (rt->roc_active || rt->act_count > 0u || nw_awdl_rx_ring_count(&rt->mgmt_rx) > 0u) {
            if (cap > 4000u) cap = 4000u;
        } else if (cap > 8000u) {
            cap = 8000u;
        }
    }
    awdl_unlock();
    return cap;
}

int nw_wifi_awdl_rxcfg(int set, int val)
{
    if (set) {
        __atomic_store_n(&g_awdl_rxcfg, val, __ATOMIC_RELEASE);
    }
    return __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_ACQUIRE);
}

int nw_awdl_diag_rxcfg(void)
{
    return __atomic_load_n(&g_awdl_active, __ATOMIC_ACQUIRE) ? 1 : 0;
}

void nw_wifi_country_get(char cc[3])
{
    if (!cc) {
        return;
    }
    if (yudi_ath11k_reg_alpha2(cc) == 0) {
        return;
    }
    /* Fallback before 11d converges: inspect cached AP beacons' Country IE (id 7)
     * so CN social channels ({6, 149}) activate immediately on boot scan #1. */
    int best_sig = -200;
    char best_cc[2] = { 'X', 'X' };
    int n = nw_wifi_bss_count();
    for (int i = 0; i < n; i++) {
        struct nw_bss_info b;
        memset(&b, 0, sizeof b);
        if (nw_wifi_bss_get(i, &b) != 0 || b.signal_dbm <= best_sig) {
            continue;
        }
        for (unsigned o = 0; o + 2u <= b.ie_len && o + 2u + b.ie[o + 1] <= b.ie_len; o += 2u + b.ie[o + 1]) {
            if (b.ie[o] == 7u && b.ie[o + 1] >= 2u) {
                uint8_t c0 = b.ie[o + 2];
                uint8_t c1 = b.ie[o + 3];
                if (c0 >= 'A' && c0 <= 'Z' && c1 >= 'A' && c1 <= 'Z' &&
                    !(c0 == 'X' && c1 == 'X')) {
                    best_cc[0] = (char)c0;
                    best_cc[1] = (char)c1;
                    best_sig = b.signal_dbm;
                    break;
                }
            }
        }
    }
    cc[0] = best_cc[0];
    cc[1] = best_cc[1];
    cc[2] = '\0';
}

int nw_wifi_awdl_diag_text(char *out, size_t cap)
{
    if (!out || cap == 0u) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    char cc[3] = { 'X', 'X', '\0' };
    nw_wifi_country_get(cc);
    if (!rt) {
        snprintf(out, cap, "en=0 cc=%s rxcfg=%d (uninitialized)", cc,
                 __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED));
        return 0;
    }
    awdl_lock();
    uint64_t diag_now_ms = awdl_now_ms();
    snprintf(out, cap,
             "en=%u master=%u cc=%c%c freq=%u vdev=%d rxf=%d rxcfg=%d peers=%u "
             "roc=(s=%u r=%u e=%u) psf=(t=%u r=%u) mif=(t=%u r=%u) "
             "data=(t=%u r=%u d=%u dedup=%u) wmi=(inf=%u ok=%u err=%u st=%u) "
             "rxpath=(wmi=%u rxdma=%u wbm=%u dp=%u mon=%u/%u) reinj=%u sta_busy=%u "
             "hwdp=(on=%u f=%u bw=%u tx=%u/%u c=%u/%u ba=%u/%u/%u/%u stale=%u rdedup=%u bmiss=%u) "
             "txr=(pt=%u mcs=%u bw=%u sgi=%u amp=%u/%u pid=%u try=%u) bast=%u/%u cs=%u",
             rt->proto.enabled ? 1u : 0u,
             nw_awdl_proto_is_master(&rt->proto) ? 1u : 0u,
             rt->proto.country_code[0] ? rt->proto.country_code[0] : cc[0],
             rt->proto.country_code[1] ? rt->proto.country_code[1] : cc[1],
             rt->hwdp_active ? rt->hwdp_freq : (rt->roc_active ? rt->roc_freq : rt->proto.current_slot_freq_mhz),
             rt->hwdp_active ? __atomic_load_n(&g_awdl_hwdp_vdev_id, __ATOMIC_RELAXED) : rt->p2p_vdev_id,
             rt->rx_filter_mode,
             __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED),
             (unsigned)rt->proto.peer_count,
             rt->roc_starts, rt->roc_ready_cnt, rt->roc_errs,
             rt->proto.stats.tx_psf, rt->proto.stats.rx_psf,
             rt->proto.stats.tx_mif, rt->proto.stats.rx_mif,
             rt->proto.stats.tx_data, rt->proto.stats.rx_data,
             rt->proto.stats.rx_data_dropped, rt->data_dedup_drops,
             __atomic_load_n(&rt->wmi_tx_inflight, __ATOMIC_RELAXED),
             __atomic_load_n(&rt->wmi_tx_compl_ok, __ATOMIC_RELAXED),
             __atomic_load_n(&rt->wmi_tx_compl_err, __ATOMIC_RELAXED),
             __atomic_load_n(&rt->wmi_tx_compl_last_status, __ATOMIC_RELAXED),
             rt->rx_wmi_cnt, rt->rx_rxdma_cnt, rt->rx_wbm_cnt, rt->rx_dp_cnt,
             rt->rx_mon_ppdu, rt->rx_mon_mpdu,
             __atomic_load_n(&rt->sta_reinj_cnt, __ATOMIC_RELAXED),
             (diag_now_ms < rt->sta_busy_until_ms) ? 1u : 0u,
             rt->hwdp_active ? 1u : 0u,
             rt->hwdp_freq, (unsigned)rt->hwdp_bw,
             rt->hwdp_tx_ok, rt->hwdp_tx_err,
             __atomic_load_n(&rt->hwdp_compl_ok, __ATOMIC_RELAXED),
             __atomic_load_n(&rt->hwdp_compl_fail, __ATOMIC_RELAXED),
             rt->ba_req_rx, rt->ba_resp_tx, rt->ba_req_tx, rt->ba_resp_rx,
             rt->tx_stale_drop, rt->tx_retrans_dedup,
             __atomic_load_n(&rt->hwdp_bmiss_cnt, __ATOMIC_RELAXED),
             (unsigned)__atomic_load_n(&rt->txr_pkt_type, __ATOMIC_RELAXED),
             (unsigned)__atomic_load_n(&rt->txr_mcs, __ATOMIC_RELAXED),
             (unsigned)__atomic_load_n(&rt->txr_bw, __ATOMIC_RELAXED),
             (unsigned)__atomic_load_n(&rt->txr_sgi, __ATOMIC_RELAXED),
             __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED),
             __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED),
             (unsigned)__atomic_load_n(&rt->txr_peer_id, __ATOMIC_RELAXED),
             (unsigned)__atomic_load_n(&rt->txr_try_cnt, __ATOMIC_RELAXED),
             (unsigned)rt->ba_last_resp_status,
             (unsigned)rt->ba_last_resp_win,
             rt->rx_hw_csum_ok);
    awdl_unlock();
    return 0;
}

static int hwdp_enabled_now(const struct yudi_awdl_runtime *rt)
{
    const struct yudi_awdl_hw_dp_ops *ops = __atomic_load_n(&g_hwdp_ops, __ATOMIC_ACQUIRE);
    int rxcfg = __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED);
    return (ops && ops->sync_vdev && ops->tx_data &&
            (rxcfg & YUDI_AWDL_RXCFG_NO_HWDP) == 0 &&
            rt->hwdp_fail_streak < YUDI_AWDL_HWDP_FAIL_MAX) ? 1 : 0;
}

static void hwdp_reset_txr_state_locked(struct yudi_awdl_runtime *rt)
{
    __atomic_store_n(&rt->txr_last_ppdu_id, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_cur_ppdu_msdus, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_msdus, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_ppdus, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_ampdu_seen, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_pkt_type, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_mcs, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_bw, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_sgi, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_peer_id, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->txr_try_cnt, 0u, __ATOMIC_RELAXED);
    __atomic_store_n(&rt->tx_dp_last_progress_ms, 0ULL, __ATOMIC_RELAXED);
    rt->ba_log_cnt = 0u;
    rt->hwdp_ba_win_until_ms = 0ULL;
    rt->hwdp_ba_next_open_ms = 0ULL;
    rt->hwdp_ba_catch_until_ms = 0ULL;
    rt->hwdp_ba_catch_next_ms = 0ULL;
    rt->hwdp_ba_snap_msdus = 0u;
    rt->hwdp_ba_snap_ppdus = 0u;
    rt->hwdp_ba_catch_tries = 0u;
    rt->hwdp_ba_singleton_rearms = 0u;
    __atomic_store_n(&rt->hwdp_ba_win_tries, 0u, __ATOMIC_RELAXED);
}

static void hwdp_teardown_worker(struct yudi_awdl_runtime *rt)
{
    const struct yudi_awdl_hw_dp_ops *ops = __atomic_load_n(&g_hwdp_ops, __ATOMIC_ACQUIRE);
    void *ctx = __atomic_load_n(&g_hwdp_ctx, __ATOMIC_ACQUIRE);
    int was_active = __atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE);
    if (was_active) {
        __atomic_store_n(&rt->hwdp_active, 0, __ATOMIC_RELEASE);
        if (ops && ops->teardown) {
            ops->teardown(ctx);
        }
    }
    awdl_lock();
    rt->hwdp_freq = 0u;
    rt->hwdp_bw = 0u;
    rt->hwdp_raw_encap = 0u;
    rt->hwdp_sta_up = 0u;
    rt->rx_bulk_pkts = 0u;
    rt->rx_bulk_win_ms = 0ULL;
    memset(rt->hwdp_mac, 0, sizeof rt->hwdp_mac);
    rt->proto.suppress_ch6_in_xfer = false;
    rt->proto.hwdp_5g_lock = false;
    memset(rt->hwdp_peers, 0, sizeof rt->hwdp_peers);
    rt->ba_rx_head = rt->ba_rx_tail = rt->ba_rx_count = 0u;
    __atomic_store_n(&rt->tx_dp_inflight, 0u, __ATOMIC_RELEASE);
    hwdp_reset_txr_state_locked(rt);
    awdl_unlock();
}

static void hwdp_lookup_peer_caps_locked(const struct yudi_awdl_runtime *rt, const uint8_t mac[6],
                                         uint8_t *want_vht_out, uint8_t *want_nss_out)
{
    uint8_t want_vht = 1u;
    uint8_t want_nss = 2u;
    for (unsigned i = 0; i < NW_AWDL_MAX_PEERS; i++) {
        if (rt->proto.peers[i].in_use && memcmp(rt->proto.peers[i].mac, mac, 6) == 0) {
            if (rt->proto.peers[i].last_freq_mhz >= 5180u) {
                want_vht = (rt->proto.peers[i].has_ht_caps &&
                            !rt->proto.peers[i].has_vht_caps &&
                            rt->proto.peers[i].chan_width_mhz < 80u) ? 0u : 1u;
                want_nss = rt->proto.peers[i].max_nss >= 1u ? rt->proto.peers[i].max_nss : 2u;
            }
            break;
        }
    }
    *want_vht_out = want_vht;
    *want_nss_out = want_nss;
}

static struct yudi_awdl_hwdp_peer *hwdp_find_or_alloc_peer(struct yudi_awdl_runtime *rt, const uint8_t mac[6])
{
    struct yudi_awdl_hwdp_peer *hp = 0;
    awdl_lock();
    int free_idx = -1;
    for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
        if (rt->hwdp_peers[i].used && memcmp(rt->hwdp_peers[i].mac, mac, 6) == 0) {
            hp = &rt->hwdp_peers[i];
            break;
        }
        if (!rt->hwdp_peers[i].used && free_idx < 0) {
            free_idx = (int)i;
        }
    }
    if (!hp && free_idx >= 0) {
        hp = &rt->hwdp_peers[free_idx];
        memset(hp, 0, sizeof *hp);
        memcpy(hp->mac, mac, 6);
        hwdp_lookup_peer_caps_locked(rt, mac, &hp->is_vht80, &hp->nss);
        hp->used = 1u;
        if (!__atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED)) {
            __atomic_store_n(&rt->hwdp_ba_win_tries, 0u, __ATOMIC_RELAXED);
            rt->hwdp_ba_next_open_ms = 0ULL;
            rt->hwdp_ba_catch_until_ms = 0ULL;
            rt->hwdp_ba_catch_next_ms = 0ULL;
            rt->hwdp_ba_snap_msdus = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
            rt->hwdp_ba_snap_ppdus = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
            rt->hwdp_ba_catch_tries = 0u;
            rt->hwdp_ba_singleton_rearms = 0u;
        }
    }
    awdl_unlock();
    return hp;
}

static int hwdp_ensure_peer_worker(struct yudi_awdl_runtime *rt, const struct yudi_awdl_hw_dp_ops *ops,
                                   void *ctx, const uint8_t peer_mac[6], struct yudi_awdl_hwdp_peer **out_hp)
{
    struct yudi_awdl_hwdp_peer *hp = hwdp_find_or_alloc_peer(rt, peer_mac);
    if (!hp) {
        return -ENOSPC;
    }
    if (out_hp) {
        *out_hp = hp;
    }
    uint8_t want_vht = 1u, want_nss = 2u;
    int kick_pend = 0;
    int fast_ok = 0;
    int was_ready = 0;
    int restore_rx_ba = 0;
    uint8_t r_tid = 0u;
    uint16_t r_win = 64u;
    awdl_lock();
    hwdp_lookup_peer_caps_locked(rt, peer_mac, &want_vht, &want_nss);
    kick_pend = hp->kickout_pending ? 1 : 0;
    if (kick_pend) {
        hp->kickout_pending = 0u;
        hp->peer_ready = 0u;
        hp->ba_tx_ok = 0u;
        hp->any_resp_ok = 0u;
        hp->ba_rx_ok = 0u;
        hp->ba_attempts = 0u;
        hp->ba_attempt_ms = 0ULL;
        hp->ba_rx_ms = 0ULL;
        hp->first_tx_ms = 0ULL;
        hp->tx_pkts = 0u;
        __atomic_store_n(&rt->txr_ampdu_seen, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&rt->txr_last_ppdu_id, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&rt->txr_cur_ppdu_msdus, 0u, __ATOMIC_RELAXED);
        rt->hwdp_ba_win_until_ms = 0ULL;
        rt->hwdp_ba_next_open_ms = 0ULL;
        rt->hwdp_ba_catch_until_ms = 0ULL;
        rt->hwdp_ba_catch_next_ms = 0ULL;
        rt->hwdp_ba_snap_msdus = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
        rt->hwdp_ba_snap_ppdus = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
        rt->hwdp_ba_catch_tries = 0u;
        rt->hwdp_ba_singleton_rearms = 0u;
        __atomic_store_n(&rt->hwdp_ba_win_tries, 0u, __ATOMIC_RELAXED);
    } else if (hp->peer_ready && hp->is_vht80 == want_vht && hp->nss >= want_nss) {
        fast_ok = 1;
    } else if (hp->peer_ready) {
        was_ready = 1;
        if (hp->ba_rx_ok) {
            restore_rx_ba = 1;
            r_tid = hp->ba_rx_tid;
            r_win = hp->ba_rx_win ? hp->ba_rx_win : 64u;
        }
    }
    awdl_unlock();

    if (fast_ok) {
        return 0;
    }
    if (kick_pend && ops && ops->reset_peer) {
        (void)ops->reset_peer(ctx, peer_mac);
    }
    int rc = (ops && ops->ensure_peer) ? ops->ensure_peer(ctx, peer_mac, want_vht ? 1 : 0, want_nss) : 0;
    int brc = 0;
    if (rc == 0 && was_ready && restore_rx_ba) {
        brc = (ops && ops->setup_rx_ba) ? ops->setup_rx_ba(ctx, peer_mac, r_tid, r_win, 0u) : -1;
    }
    awdl_lock();
    if (rc == 0 && hp->used && memcmp(hp->mac, peer_mac, 6) == 0 && !hp->kickout_pending) {
        hp->is_vht80 = want_vht;
        hp->nss = want_nss;
        hp->peer_ready = 1u;
        if (was_ready) {
            if (restore_rx_ba && brc != 0) {
                hp->ba_rx_ok = 0u;
                hp->ba_rx_ms = 0ULL;
            }
            hp->ba_tx_ok = 0u;
            hp->any_resp_ok = 0u;
            hp->ba_attempts = 0u;
            hp->ba_attempt_ms = 0ULL;
            __atomic_store_n(&rt->txr_ampdu_seen, 0u, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_last_ppdu_id, 0u, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_cur_ppdu_msdus, 0u, __ATOMIC_RELAXED);
            rt->hwdp_ba_win_until_ms = 0ULL;
            rt->hwdp_ba_next_open_ms = 0ULL;
            rt->hwdp_ba_catch_until_ms = 0ULL;
            rt->hwdp_ba_catch_next_ms = 0ULL;
            rt->hwdp_ba_snap_msdus = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
            rt->hwdp_ba_snap_ppdus = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
            rt->hwdp_ba_catch_tries = 0u;
            rt->hwdp_ba_singleton_rearms = 0u;
            __atomic_store_n(&rt->hwdp_ba_win_tries, 0u, __ATOMIC_RELAXED);
        }
    } else if (hp->used && memcmp(hp->mac, peer_mac, 6) == 0) {
        hp->peer_ready = 0u;
    }
    awdl_unlock();
    return rc;
}

static void hwdp_send_addba_req(struct yudi_awdl_runtime *rt, const struct yudi_awdl_hw_dp_ops *ops,
                                void *ctx, struct yudi_awdl_hwdp_peer *hp, uint64_t now_ms)
{
    if (!ops || !ops->tx_mgmt) {
        return;
    }
    uint8_t frame[33];
    uint8_t self_mac[6];
    uint16_t seq_raw;
    memset(frame, 0, sizeof frame);
    awdl_lock();
    memcpy(self_mac, rt->proto.self_mac, 6);
    seq_raw = rt->proto.action_seq++;
    awdl_unlock();
    frame[0] = 0xd0u;
    memcpy(frame + 4, hp->mac, 6);
    memcpy(frame + 10, self_mac, 6);
    memcpy(frame + 16, yudi_awdl_bssid, 6);
    uint16_t seq = (uint16_t)((seq_raw & 0x0fffu) << 4);
    frame[22] = (uint8_t)(seq & 0xffu);
    frame[23] = (uint8_t)(seq >> 8);
    uint8_t token = ++rt->ba_next_token;
    if (token == 0u) token = ++rt->ba_next_token;
    /* Category=3 (BACK), Action=0 (ADDBA_REQ), dialog token, BAP(amsdu=0, imm=1, tid=0, win=64), timeout=0, ssn=0 */
    uint16_t bap = (uint16_t)((1u << 1) | (0u << 2) | (64u << 6));
    frame[24] = 3u;
    frame[25] = 0u;
    frame[26] = token;
    frame[27] = (uint8_t)(bap & 0xffu);
    frame[28] = (uint8_t)(bap >> 8);
    frame[29] = 0u;
    frame[30] = 0u;
    frame[31] = 0u;
    frame[32] = 0u;
    if (ops->tx_mgmt(ctx, frame, sizeof frame, 0) == 0) {
        hp->ba_tx_token = token;
        hp->ba_attempts++;
        hp->ba_attempt_ms = now_ms ? now_ms : 1ULL;
        awdl_lock();
        rt->ba_req_tx++;
        awdl_unlock();
    }
}

static void hwdp_process_ba_worker(struct yudi_awdl_runtime *rt, const struct yudi_awdl_hw_dp_ops *ops,
                                   void *ctx, uint64_t now_ms)
{
    int rxcfg = __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED);
    int sw_addba_en = ((rxcfg & YUDI_AWDL_RXCFG_SW_ADDBA) && !(rxcfg & YUDI_AWDL_RXCFG_NO_SW_ADDBA)) ? 1 : 0;
    for (unsigned n = 0; n < YUDI_AWDL_BA_RX_Q_SLOTS; n++) {
        struct yudi_awdl_ba_rx_event ev;
        int have = 0;
        awdl_lock();
        if (rt->ba_rx_count > 0u) {
            ev = rt->ba_rx_q[rt->ba_rx_head];
            rt->ba_rx_head = (rt->ba_rx_head + 1u) % YUDI_AWDL_BA_RX_Q_SLOTS;
            rt->ba_rx_count--;
            have = 1;
        }
        awdl_unlock();
        if (!have) {
            break;
        }
        if (now_ms < ev.received_ms || (now_ms - ev.received_ms) > 400ULL) {
            continue;
        }
#if defined(CONFIG_ATH11K_PCI)
        if (rt->ba_log_cnt < 8u) {
            rt->ba_log_cnt++;
            lx_log(6, "awdl_ba: rx act=%u path=%d tok=%u st=%u tid=%u win=%u imm=%u amsdu=%u ssn=%u sa=%02x:%02x:%02x:%02x:%02x:%02x",
                   (unsigned)ev.action, (int)ev.path_tag, (unsigned)ev.token, (unsigned)ev.status,
                   (unsigned)ev.tid, (unsigned)ev.win_sz, (unsigned)ev.immediate, (unsigned)ev.amsdu,
                   (unsigned)ev.ssn, ev.sa[0], ev.sa[1], ev.sa[2], ev.sa[3], ev.sa[4], ev.sa[5]);
        }
#endif
        struct yudi_awdl_hwdp_peer *hp = 0;
        if (ev.action == 0u) {
            /* ADDBA_REQ: require immediate BA, unicast SA, and AWDL BSSID. */
            if (!ev.immediate || (ev.sa[0] & 1u) != 0u ||
                memcmp(ev.bssid, yudi_awdl_bssid, 6) != 0) {
                continue;
            }
            int rc = hwdp_ensure_peer_worker(rt, ops, ctx, ev.sa, &hp);
            uint16_t win = (ev.win_sz == 0u || ev.win_sz > 64u) ? 64u : ev.win_sz;
            uint8_t tid = (uint8_t)(ev.tid & 0x0fu);
            int dup_rx_ba = (hp && hp->ba_rx_ok &&
                             hp->ba_rx_tid == tid &&
                             hp->ba_rx_token == ev.token &&
                             hp->ba_rx_ssn == ev.ssn &&
                             hp->ba_rx_win == win &&
                             now_ms >= hp->ba_rx_ms &&
                             (now_ms - hp->ba_rx_ms) < 1000ULL);
            if (rc == 0 && !dup_rx_ba && ops && ops->setup_rx_ba) {
                rc = ops->setup_rx_ba(ctx, ev.sa, tid, win, ev.ssn);
            }
            if (ops && ops->tx_mgmt) {
                uint8_t resp[33];
                uint8_t self_mac[6];
                uint16_t seq_raw;
                memset(resp, 0, sizeof resp);
                awdl_lock();
                memcpy(self_mac, rt->proto.self_mac, 6);
                seq_raw = rt->proto.action_seq++;
                awdl_unlock();
                resp[0] = 0xd0u;
                memcpy(resp + 4, ev.sa, 6);
                memcpy(resp + 10, self_mac, 6);
                memcpy(resp + 16, yudi_awdl_bssid, 6);
                uint16_t seq = (uint16_t)((seq_raw & 0x0fffu) << 4);
                resp[22] = (uint8_t)(seq & 0xffu);
                resp[23] = (uint8_t)(seq >> 8);
                uint16_t status = (rc == 0) ? 0u : 37u;
                /* amsdu=0, immediate=1 */
                uint16_t bap = (uint16_t)((ev.immediate ? 2u : 0u) | ((uint16_t)tid << 2) | ((win & 0x3ffu) << 6));
                resp[24] = 3u;
                resp[25] = 1u;
                resp[26] = ev.token;
                resp[27] = (uint8_t)(status & 0xffu);
                resp[28] = (uint8_t)(status >> 8);
                resp[29] = (uint8_t)(bap & 0xffu);
                resp[30] = (uint8_t)(bap >> 8);
                resp[31] = 0u;
                resp[32] = 0u;
                if (ops->tx_mgmt(ctx, resp, sizeof resp, 0) == 0 && rc == 0) {
                    awdl_lock();
                    rt->ba_resp_tx++;
                    awdl_unlock();
                    if (hp) {
                        hp->ba_rx_ok = 1u;
                        hp->ba_rx_tid = tid;
                        hp->ba_rx_token = ev.token;
                        hp->ba_rx_win = win;
                        hp->ba_rx_ssn = ev.ssn;
                        hp->ba_rx_ms = now_ms ? now_ms : 1ULL;
                    }
                }
            }
        } else if (ev.action == 1u) {
            /* ADDBA_RESP: always count for diag visibility, validate strictly before latching ba_tx_ok. */
            awdl_lock();
            rt->ba_resp_rx++;
            awdl_unlock();
            if (memcmp(ev.bssid, yudi_awdl_bssid, 6) == 0 && (ev.sa[0] & 1u) == 0u) {
                hp = hwdp_find_or_alloc_peer(rt, ev.sa);
                if (hp && ev.status == 0u && ev.tid == 0u && ev.immediate && ev.win_sz >= 1u) {
                    /* Stop mid-stream SW ADDBA_REQ(ssn=0) retries once any valid ADDBA_RESP(status=0) is seen. */
                    hp->any_resp_ok = 1u;
                    /* Cycle 12B: Passive rxf=0 catch window (300 ms, 1500 ms cooldown, max 4, zero WMI_ADDBA_SEND)
                     * when firmware ADDBA_RESP was intercepted under rxf != 0 while txr_ampdu_seen == 0 and !aggr_live. */
                    {
                        int rxf_ovr_ba = (rxcfg >> 12) & 3;
                        if (!sw_addba_en &&
                            !__atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) &&
                            rt->rx_filter_mode != 0 &&
                            !(rxcfg & YUDI_AWDL_RXCFG_NO_BA_RXF_WIN) &&
                            rxf_ovr_ba == 0) {
                            uint32_t cur_m = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
                            uint32_t cur_p = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
                            uint32_t dm = cur_m - rt->hwdp_ba_snap_msdus;
                            uint32_t dp = cur_p - rt->hwdp_ba_snap_ppdus;
                            int aggr_live = (dm >= 32u && dp > 0u && (uint64_t)dm * 2ULL >= (uint64_t)dp * 5ULL);
                            if (!aggr_live &&
                                rt->hwdp_ba_catch_tries < YUDI_AWDL_BA_CATCH_MAX &&
                                now_ms >= rt->hwdp_ba_catch_next_ms) {
                                rt->hwdp_ba_catch_until_ms = now_ms + (uint64_t)YUDI_AWDL_BA_CATCH_DUR_MS;
                                rt->hwdp_ba_catch_next_ms = now_ms + (uint64_t)YUDI_AWDL_BA_CATCH_COOLDOWN_MS;
                                rt->hwdp_ba_catch_tries++;
                            }
                        }
                    }
                    if (ev.win_sz <= 64u &&
                        hp->ba_attempts > 0u && ev.token == hp->ba_tx_token &&
                        ev.received_ms >= hp->ba_attempt_ms &&
                        (ev.received_ms - hp->ba_attempt_ms) <= 400ULL) {
                        hp->ba_tx_ok = 1u;
                    }
                }
            }
        }
    }

    int ampdu_seen = __atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) ? 1 : 0;
    int both_ba_live = (!sw_addba_en && rt->hwdp_freq >= 5180u) ? 1 : 0;
    for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
        struct yudi_awdl_hwdp_peer *hp = &rt->hwdp_peers[i];
        if (!hp->used) {
            continue;
        }
        if (ampdu_seen) {
            hp->ba_tx_ok = 1u;
        }
        if (sw_addba_en && !hp->ba_tx_ok && !hp->any_resp_ok && hp->ba_attempts < 5u &&
            (hp->ba_attempt_ms == 0ULL || (now_ms >= hp->ba_attempt_ms && (now_ms - hp->ba_attempt_ms) >= 400ULL))) {
            hwdp_send_addba_req(rt, ops, ctx, hp, now_ms);
        }
        if (hp->ba_rx_ok && (hp->ba_tx_ok || !sw_addba_en || ampdu_seen)) {
            both_ba_live = 1;
        }
    }
    awdl_lock();
    rt->proto.hwdp_5g_lock = both_ba_live ? true : false;
    awdl_unlock();
}

static void hwdp_tx_step_worker(struct yudi_awdl_runtime *rt, const struct yudi_awdl_hw_dp_ops *ops,
                                void *ctx, int sta_up, uint64_t now_ms, uint64_t now_us)
{
    /* Drain any firmware peer kickout events and process BlockAck state BEFORE RXDMA filter evaluation
     * so passive ADDBA_RESP catch windows open on the exact same step. */
    for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
        uint8_t kmac[6];
        int do_reset = 0;
        awdl_lock();
        if (rt->hwdp_peers[i].used && rt->hwdp_peers[i].kickout_pending) {
            memcpy(kmac, rt->hwdp_peers[i].mac, 6);
            memset(&rt->hwdp_peers[i], 0, sizeof rt->hwdp_peers[i]);
            __atomic_store_n(&rt->txr_ampdu_seen, 0u, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_last_ppdu_id, 0u, __ATOMIC_RELAXED);
            __atomic_store_n(&rt->txr_cur_ppdu_msdus, 0u, __ATOMIC_RELAXED);
            rt->hwdp_ba_win_until_ms = 0ULL;
            rt->hwdp_ba_next_open_ms = 0ULL;
            rt->hwdp_ba_catch_until_ms = 0ULL;
            rt->hwdp_ba_catch_next_ms = 0ULL;
            rt->hwdp_ba_snap_msdus = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
            rt->hwdp_ba_snap_ppdus = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
            rt->hwdp_ba_catch_tries = 0u;
            rt->hwdp_ba_singleton_rearms = 0u;
            __atomic_store_n(&rt->hwdp_ba_win_tries, 0u, __ATOMIC_RELAXED);
            do_reset = 1;
        }
        awdl_unlock();
        if (do_reset && ops && ops->reset_peer) {
            (void)ops->reset_peer(ctx, kmac);
        }
    }

    /* Process incoming/outgoing BlockAck state machine. */
    hwdp_process_ba_worker(rt, ops, ctx, now_ms);

    /* Select HWDP RXDMA filter: auto = sta_up ? 4 : 0, with synchronized 500 ms rxf=0 -> WMI_ADDBA_SEND
     * TX-BA handshake window when TX is active & A-MPDU not yet seen (deferred on sta_up && coex_busy),
     * passive 300 ms ADDBA_RESP catch window, and rxcfg bits 12..13 override: 1->force 0, 2->force 3, 3->force 2. */
    int rxcfg_now = __atomic_load_n(&g_awdl_rxcfg, __ATOMIC_RELAXED);
    int rxf_ovr = (rxcfg_now >> 12) & 3;
    int ampdu_seen_now = __atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) ? 1 : 0;
    int coex_defer = (sta_up && nw_sta_coex_busy()) ? 1 : 0;
    int wmi_addba_en = !(rxcfg_now & YUDI_AWDL_RXCFG_NO_WMI_ADDBA);
    int base_rxf = sta_up ? 4 : 0;
    uint8_t addba_macs[YUDI_AWDL_HWDP_MAX_PEERS][6];
    unsigned addba_cnt = 0u;
    int want_open_ba_win = 0;
    uint8_t tries_now = __atomic_load_n(&rt->hwdp_ba_win_tries, __ATOMIC_RELAXED);

    if (ampdu_seen_now || (rxcfg_now & YUDI_AWDL_RXCFG_NO_BA_RXF_WIN) || coex_defer || rxf_ovr >= 2) {
        rt->hwdp_ba_win_until_ms = 0ULL;
        rt->hwdp_ba_catch_until_ms = 0ULL;
    } else {
        uint32_t cur_m = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
        uint32_t cur_p = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
        uint32_t dm = cur_m - rt->hwdp_ba_snap_msdus;
        uint32_t dp = cur_p - rt->hwdp_ba_snap_ppdus;
        int aggr_already_live = (tries_now >= 1u && dm >= 32u && dp > 0u &&
                                 (uint64_t)dm * 2ULL >= (uint64_t)dp * 5ULL);
        if (aggr_already_live) {
            rt->hwdp_ba_catch_until_ms = 0ULL;
        } else {
            uint8_t cand_macs[YUDI_AWDL_HWDP_MAX_PEERS][6];
            unsigned cand_cnt = 0u;
            uint32_t min_tx_pkts = sta_up ? 16u : 1u;
            awdl_lock();
            for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
                struct yudi_awdl_hwdp_peer *hp = &rt->hwdp_peers[i];
                if (!hp->used) {
                    continue;
                }
                if (hp->peer_ready && hp->tx_pkts >= min_tx_pkts &&
                    (!sta_up || (hp->first_tx_ms && now_ms >= hp->first_tx_ms + 50ULL))) {
                    memcpy(cand_macs[cand_cnt], hp->mac, 6);
                    cand_cnt++;
                }
            }
            awdl_unlock();
            int can_singleton_rearm = (tries_now >= YUDI_AWDL_BA_WIN_MAX_TRIES &&
                                       rt->hwdp_ba_singleton_rearms < YUDI_AWDL_BA_SINGLETON_REARM_MAX &&
                                       dm >= YUDI_AWDL_BA_SINGLETON_REARM_PKTS &&
                                       dp > 0u && (uint64_t)dm * 4ULL <= (uint64_t)dp * 5ULL);
            if (cand_cnt > 0u && now_ms >= rt->hwdp_ba_win_until_ms &&
                now_ms >= rt->hwdp_ba_next_open_ms &&
                (tries_now < YUDI_AWDL_BA_WIN_MAX_TRIES || can_singleton_rearm)) {
                want_open_ba_win = 1;
                for (unsigned k = 0; k < cand_cnt; k++) {
                    memcpy(addba_macs[k], cand_macs[k], 6);
                }
                addba_cnt = cand_cnt;
            }
        }
    }

    int want_rxf;
    if (rxf_ovr == 1) {
        want_rxf = 0;
    } else if (rxf_ovr == 2) {
        want_rxf = 3;
    } else if (rxf_ovr == 3) {
        want_rxf = 2;
    } else {
        want_rxf = ((want_open_ba_win || now_ms < rt->hwdp_ba_win_until_ms ||
                     now_ms < rt->hwdp_ba_catch_until_ms) &&
                    !ampdu_seen_now && !coex_defer) ? 0 : base_rxf;
    }
    int rxf_rc = set_rx_filter_worker(rt, want_rxf);

    /* Strictly AFTER set_rx_filter_worker(rt, 0) SUCCEEDS: commit retry/window state and trigger WMI_ADDBA_SEND. */
    if (want_open_ba_win && want_rxf == 0 && rxf_rc == 0 && rt->rx_filter_mode == 0 && !coex_defer) {
        if (tries_now < YUDI_AWDL_BA_WIN_MAX_TRIES) {
            tries_now++;
            __atomic_store_n(&rt->hwdp_ba_win_tries, tries_now, __ATOMIC_RELAXED);
        } else {
            rt->hwdp_ba_singleton_rearms++;
        }
        rt->hwdp_ba_snap_msdus = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
        rt->hwdp_ba_snap_ppdus = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
        rt->hwdp_ba_win_until_ms = now_ms + (uint64_t)YUDI_AWDL_BA_WIN_DUR_MS;
        rt->hwdp_ba_next_open_ms = now_ms + (uint64_t)((tries_now >= YUDI_AWDL_BA_WIN_MAX_TRIES)
                                                        ? YUDI_AWDL_BA_SINGLETON_REARM_MS
                                                        : YUDI_AWDL_BA_WIN_RETRY_MS);
        if (addba_cnt > 0u && wmi_addba_en) {
            int (*addba_fn)(void *, const uint8_t[6]) = __atomic_load_n(&g_hwdp_addba_fn, __ATOMIC_ACQUIRE);
            if (addba_fn) {
                for (unsigned k = 0; k < addba_cnt; k++) {
                    (void)addba_fn(ctx, addba_macs[k]);
                }
            }
        }
    }

    /* QoS Data fast-path FIRST (ahead of PSF/MIF/Action): drain up to 512 frames/step,
     * tx_dp_inflight cap 512, 1500 ms progress watchdog. */
    uint32_t dp_inf = __atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_ACQUIRE);
    uint64_t last_prog = __atomic_load_n(&rt->tx_dp_last_progress_ms, __ATOMIC_RELAXED);
    if (rt->tx_dp_last_submit_ms > last_prog) {
        last_prog = rt->tx_dp_last_submit_ms;
    }
    if (dp_inf > 0u && last_prog && now_ms >= last_prog &&
        (now_ms - last_prog) >= YUDI_AWDL_HWDP_INFLIGHT_STALE_MS) {
        __atomic_store_n(&rt->tx_dp_inflight, 0u, __ATOMIC_RELEASE);
        dp_inf = 0u;
    }

    int sw_addba_en = ((rxcfg_now & YUDI_AWDL_RXCFG_SW_ADDBA) && !(rxcfg_now & YUDI_AWDL_RXCFG_NO_SW_ADDBA)) ? 1 : 0;
    unsigned sent = 0u;
    uint32_t batch_ok = 0u;
    uint32_t batch_err = 0u;
    int cached_peer_valid = 0;
    uint8_t cached_peer_mac[6];
    struct yudi_awdl_hwdp_peer *cached_hp = 0;

    awdl_lock();
    tx_prune_stale_locked(rt, now_ms);
    awdl_unlock();

    while (sent < YUDI_AWDL_HWDP_TX_BATCH_MAX) {
        if (__atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_ACQUIRE) >= YUDI_AWDL_HWDP_TX_INFLIGHT_CAP) {
            break;
        }
        size_t dlen = 0u;
        int is_mcast = 0;
        uint8_t dst_mac[6];
        awdl_lock();
        if (rt->tx_count > 0u) {
            struct yudi_awdl_eth_slot *s = &rt->tx_q[rt->tx_head];
            is_mcast = (s->eth[0] & 1u) ? 1 : 0;
            memcpy(dst_mac, s->eth, 6);
            int enc_rc = is_mcast
                ? nw_awdl_data_encap(&rt->proto, s->eth, s->len, rt->tx_dot11, sizeof rt->tx_dot11, &dlen)
                : nw_awdl_data_encap_qos(&rt->proto, s->eth, s->len, 0u, rt->tx_dot11, sizeof rt->tx_dot11, &dlen);
            rt->tx_head = (rt->tx_head + 1u) % YUDI_AWDL_DATA_TX_CAP;
            rt->tx_count--;
            if (enc_rc != 0) {
                dlen = 0u;
            }
        }
        awdl_unlock();
        if (dlen == 0u) {
            break;
        }
        if (is_mcast) {
            if (ops->tx_mgmt) {
                (void)ops->tx_mgmt(ctx, rt->tx_dot11, dlen, 1);
            }
        } else {
            struct yudi_awdl_hwdp_peer *hp = 0;
            int prc = 0;
            if (cached_peer_valid && cached_hp && memcmp(cached_peer_mac, dst_mac, 6) == 0 &&
                cached_hp->used && cached_hp->peer_ready && !cached_hp->kickout_pending) {
                hp = cached_hp;
            } else {
                prc = hwdp_ensure_peer_worker(rt, ops, ctx, dst_mac, &hp);
                if (prc == 0 && hp && hp->peer_ready && !hp->kickout_pending) {
                    cached_peer_valid = 1;
                    memcpy(cached_peer_mac, dst_mac, 6);
                    cached_hp = hp;
                } else {
                    cached_peer_valid = 0;
                    cached_hp = 0;
                }
            }
            if (prc == 0) {
                if (sw_addba_en && !__atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) &&
                    hp && !hp->ba_tx_ok && hp->ba_attempts == 0u) {
                    hwdp_send_addba_req(rt, ops, ctx, hp, now_ms);
                }
                __atomic_fetch_add(&rt->tx_dp_inflight, 1u, __ATOMIC_ACQ_REL);
                rt->tx_dp_last_submit_ms = now_ms ? now_ms : 1ULL;
                int raw_encap = (int)rt->hwdp_raw_encap;
                int trc = ops->tx_data(ctx, rt->tx_dot11, dlen, 0u, raw_encap);
                if (trc == 0) {
                    batch_ok++;
                    if (hp) {
                        if (!hp->first_tx_ms) {
                            hp->first_tx_ms = now_ms ? now_ms : 1ULL;
                        }
                        hp->tx_pkts++;
                    }
                } else {
                    uint32_t c = __atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_ACQUIRE);
                    while (c > 0u) {
                        if (__atomic_compare_exchange_n(&rt->tx_dp_inflight, &c, c - 1u, 0,
                                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                            break;
                        }
                    }
                    batch_err++;
                }
            } else {
                batch_err++;
            }
        }
        sent++;
        unsigned poll_mask = __atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) ? 63u : 31u;
        if ((sent & poll_mask) == 0u && lx_plat && lx_plat->poll) {
            lx_plat->poll();
            /* Re-validate peer cache after poll() so mid-batch kickout events are never bypassed. */
            cached_peer_valid = 0;
        }
    }
    if (batch_ok || batch_err) {
        awdl_lock();
        rt->hwdp_tx_ok += batch_ok;
        rt->hwdp_tx_err += batch_err;
        awdl_unlock();
    }
    /* Zero-delay burst #1 WMI_ADDBA_SEND trigger when standalone / forced rxf=0 already active. */
    if (batch_ok > 0u && (!sta_up || rxf_ovr == 1) && rxf_rc == 0 && rxf_ovr < 2 && rt->rx_filter_mode == 0 &&
        wmi_addba_en && !coex_defer &&
        !__atomic_load_n(&rt->txr_ampdu_seen, __ATOMIC_RELAXED) &&
        __atomic_load_n(&rt->hwdp_ba_win_tries, __ATOMIC_RELAXED) == 0u &&
        !(rxcfg_now & YUDI_AWDL_RXCFG_NO_BA_RXF_WIN)) {
        int (*addba_fn)(void *, const uint8_t[6]) = __atomic_load_n(&g_hwdp_addba_fn, __ATOMIC_ACQUIRE);
        if (addba_fn) {
            uint8_t burst_macs[YUDI_AWDL_HWDP_MAX_PEERS][6];
            unsigned burst_cnt = 0u;
            awdl_lock();
            for (unsigned i = 0; i < YUDI_AWDL_HWDP_MAX_PEERS; i++) {
                struct yudi_awdl_hwdp_peer *hp = &rt->hwdp_peers[i];
                if (!hp->used) {
                    continue;
                }
                if (hp->peer_ready && hp->tx_pkts >= 1u) {
                    memcpy(burst_macs[burst_cnt], hp->mac, 6);
                    burst_cnt++;
                }
            }
            awdl_unlock();
            if (burst_cnt > 0u) {
                rt->hwdp_ba_snap_msdus = __atomic_load_n(&rt->txr_msdus, __ATOMIC_RELAXED);
                rt->hwdp_ba_snap_ppdus = __atomic_load_n(&rt->txr_ppdus, __ATOMIC_RELAXED);
                rt->hwdp_ba_win_until_ms = now_ms + (uint64_t)YUDI_AWDL_BA_WIN_DUR_MS;
                rt->hwdp_ba_next_open_ms = now_ms + (uint64_t)YUDI_AWDL_BA_WIN_RETRY_MS;
                __atomic_store_n(&rt->hwdp_ba_win_tries, 1u, __ATOMIC_RELAXED);
                for (unsigned k = 0; k < burst_cnt; k++) {
                    (void)addba_fn(ctx, burst_macs[k]);
                }
            }
        }
    }

    /* Periodic Sync Frame (PSF) via HWDP tx_mgmt */
    size_t psf_len = 0u;
    awdl_lock();
    if (rt->proto.sync_enabled &&
        (rt->proto.last_psf_ms == 0ULL || now_ms >= rt->proto.last_psf_ms + NW_AWDL_PSF_PERIOD_MS)) {
        if (nw_awdl_proto_build_psf(&rt->proto, now_us, rt->act_frame, sizeof rt->act_frame, &psf_len) == 0) {
            rt->proto.last_psf_ms = now_ms ? now_ms : 1ULL;
        } else {
            psf_len = 0u;
        }
    }
    awdl_unlock();
    if (psf_len > 0u && ops->tx_mgmt) {
        (void)ops->tx_mgmt(ctx, rt->act_frame, psf_len, 1);
    }

    /* Master Indication Frame (MIF) via HWDP tx_mgmt (paced to 220 ms during active data bursts). */
    size_t mif_len = 0u;
    int burst_active = (sent > 0u || __atomic_load_n(&rt->tx_dp_inflight, __ATOMIC_RELAXED) > 0u) ? 1 : 0;
    awdl_lock();
    uint64_t mif_period = burst_active ? 220ULL :
        (nw_awdl_proto_is_master(&rt->proto) ? NW_AWDL_MIF_PERIOD_MS : 48ULL);
    if (rt->proto.sync_enabled &&
        (rt->last_mif_ms == 0ULL || now_ms >= rt->last_mif_ms + mif_period)) {
        if (nw_awdl_proto_build_mif(&rt->proto, now_us, rt->act_frame, sizeof rt->act_frame, &mif_len) == 0) {
            rt->last_mif_ms = now_ms ? now_ms : 1ULL;
        } else {
            mif_len = 0u;
        }
    }
    awdl_unlock();
    if (mif_len > 0u && ops->tx_mgmt) {
        (void)ops->tx_mgmt(ctx, rt->act_frame, mif_len, 1);
    }

    /* Queued userspace Action frames via HWDP tx_mgmt */
    for (unsigned n = 0; n < YUDI_AWDL_ACT_QUEUE_CAP; n++) {
        size_t flen = 0u;
        int no_ack = 0;
        awdl_lock();
        if (rt->act_count > 0u) {
            struct yudi_awdl_act_slot *s = &rt->act_q[rt->act_head];
            uint16_t seq = rt->proto.action_seq++;
            no_ack = nw_p2p_mac_is_broadcast(s->dst_mac) ? 1 : 0;
            if (nw_awdl_wrap_raw_action_frame(s->dst_mac, rt->proto.self_mac, yudi_awdl_bssid,
                                              seq, s->body, s->len,
                                              rt->act_frame, sizeof rt->act_frame, &flen) == 0) {
                rt->act_head = (rt->act_head + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
                rt->act_count--;
            } else {
                rt->act_head = (rt->act_head + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
                rt->act_count--;
                flen = 0u;
            }
        }
        awdl_unlock();
        if (flen == 0u) {
            break;
        }
        if (ops->tx_mgmt) {
            (void)ops->tx_mgmt(ctx, rt->act_frame, flen, no_ack);
        }
    }
}

static void yudi_awdl_append_unique_freq(uint32_t *arr, unsigned *cnt, unsigned cap, uint32_t freq_mhz)
{
    if (freq_mhz == 0u || *cnt >= cap) {
        return;
    }
    for (unsigned i = 0u; i < *cnt; i++) {
        if (arr[i] == freq_mhz) {
            return;
        }
    }
    arr[(*cnt)++] = freq_mhz;
}

static int yudi_awdl_freq_in_list(const uint32_t *arr, unsigned cnt, uint32_t freq_mhz)
{
    if (freq_mhz == 0u) {
        return 0;
    }
    for (unsigned i = 0u; i < cnt; i++) {
        if (arr[i] == freq_mhz) {
            return 1;
        }
    }
    return 0;
}

static uint32_t yudi_awdl_pick_discovery_freq_locked(const struct yudi_awdl_runtime *rt,
                                                     uint32_t sta_home_freq,
                                                     unsigned *out_cnt)
{
    uint32_t pool[NW_AWDL_CHANSEQ_LEN];
    unsigned pool_n = 0u;

    for (unsigned i = 0u; i < NW_AWDL_CHANSEQ_LEN; i++) {
        uint8_t ch = rt->proto.idle_chanseq[i];
        if (ch != 0u) {
            yudi_awdl_append_unique_freq(pool, &pool_n, NW_AWDL_CHANSEQ_LEN, nw_awdl_chan_to_freq(ch));
        }
    }

    uint32_t master_freq = nw_awdl_chan_to_freq(nw_awdl_proto_master_channel(&rt->proto));
    if (rt->proto.custom_chanseq) {
        if (pool_n == 0u) {
            for (unsigned i = 0u; i < NW_AWDL_CHANSEQ_LEN; i++) {
                uint8_t ch = rt->proto.active_chanseq[i];
                if (ch != 0u) {
                    yudi_awdl_append_unique_freq(pool, &pool_n, NW_AWDL_CHANSEQ_LEN, nw_awdl_chan_to_freq(ch));
                }
            }
        }
    } else {
        yudi_awdl_append_unique_freq(pool, &pool_n, NW_AWDL_CHANSEQ_LEN, master_freq);
        yudi_awdl_append_unique_freq(pool, &pool_n, NW_AWDL_CHANSEQ_LEN,
                                     nw_awdl_chan_to_freq(nw_awdl_proto_secondary_channel(&rt->proto)));
    }
    if (pool_n == 0u) {
        yudi_awdl_append_unique_freq(pool, &pool_n, NW_AWDL_CHANSEQ_LEN,
                                     master_freq ? master_freq : (uint32_t)YUDI_AWDL_SOCIAL_CH149);
    }

    uint32_t cands[NW_AWDL_CHANSEQ_LEN];
    unsigned n = 0u;
    if (yudi_awdl_freq_in_list(pool, pool_n, sta_home_freq)) {
        yudi_awdl_append_unique_freq(cands, &n, NW_AWDL_CHANSEQ_LEN, sta_home_freq);
    }
    if (master_freq >= 5000u && yudi_awdl_freq_in_list(pool, pool_n, master_freq)) {
        yudi_awdl_append_unique_freq(cands, &n, NW_AWDL_CHANSEQ_LEN, master_freq);
    }
    for (unsigned i = 0u; i < pool_n; i++) {
        if (pool[i] >= 5000u) {
            yudi_awdl_append_unique_freq(cands, &n, NW_AWDL_CHANSEQ_LEN, pool[i]);
        }
    }
    for (unsigned i = 0u; i < pool_n; i++) {
        if (pool[i] < 5000u) {
            yudi_awdl_append_unique_freq(cands, &n, NW_AWDL_CHANSEQ_LEN, pool[i]);
        }
    }

    if (out_cnt) {
        *out_cnt = n;
    }
    return cands[rt->disc_sweep_idx % n];
}

void yudi_awdl_step(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_awdl, __ATOMIC_ACQUIRE);
    if (!rt) {
        return;
    }

    uint64_t now_ms = awdl_now_ms();
    uint64_t now_us = awdl_now_us();
    int coex_busy = nw_sta_coex_busy();
    struct nw_wifi_status sta_st;
    memset(&sta_st, 0, sizeof sta_st);
    nw_wifi_status_get(&sta_st);
    int sta_up = (sta_st.state == NW_STA_UP);
    __atomic_store_n(&rt->last_sta_up, (uint8_t)sta_up, __ATOMIC_RELAXED);
    uint32_t sta_data_frames = nw_wifi_stats.frames - nw_wifi_stats.beacons;
    if (!sta_up || !rt->sta_frames_init) {
        rt->sta_last_frames = sta_data_frames;
        rt->sta_frames_init = 1;
    } else if (sta_data_frames != rt->sta_last_frames || nw_sta_tx_pending()) {
        rt->sta_last_frames = sta_data_frames;
        rt->sta_busy_until_ms = now_ms + YUDI_AWDL_STA_BUSY_HOLD_MS;
    }

    /* 0. Consume lock-free WMI scan event latches from ar->data_lock context. */
    if (__atomic_exchange_n(&rt->scan_ev_foreign, 0, __ATOMIC_ACQ_REL)) {
        uint32_t f = __atomic_load_n(&rt->scan_ev_foreign_freq, __ATOMIC_RELAXED);
        awdl_lock();
        if (rt->roc_active && (!f || f == rt->roc_freq)) {
            if (!rt->roc_ready) {
                rt->roc_ready = 1;
                rt->roc_ready_cnt++;
                rt->roc_start_ms = awdl_now_ms();
            }
            /* Force HTT filter re-apply on every FOREIGN_CHAN (FW resets scan filter). */
            rt->rx_filter_mode = -1;
        }
        awdl_unlock();
    }
    if (__atomic_exchange_n(&rt->scan_ev_complete, 0, __ATOMIC_ACQ_REL)) {
        int had_err = __atomic_exchange_n(&rt->scan_ev_error, 0, __ATOMIC_ACQ_REL);
        if (had_err) {
            rt->roc_errs++;
        }
        yudi_awdl_roc_expired();
    }

    /* 1. Sync regulatory country code into nw_awdl_proto ("CN" -> {6,149}, else {6,44}). */
    {
        char cc[3] = { 'X', 'X', '\0' };
        nw_wifi_country_get(cc);
        if (cc[0] >= 'A' && cc[0] <= 'Z' && cc[1] >= 'A' && cc[1] <= 'Z' &&
            !(cc[0] == 'X' && cc[1] == 'X') &&
            (cc[0] != rt->last_cc[0] || cc[1] != rt->last_cc[1])) {
            awdl_lock();
            nw_awdl_proto_set_country(&rt->proto, cc);
            rt->last_cc[0] = cc[0];
            rt->last_cc[1] = cc[1];
            rt->disc_sweep_idx = 0u;
            awdl_unlock();
        }
    }

    /* 2. Drain management RX ring into nw_awdl_proto + action_rx callback. */
    {
        struct nw_wifi_awdl_events ev_snap;
        awdl_lock();
        ev_snap = g_ev;
        awdl_unlock();

        for (unsigned n = 0; n < NW_AWDL_RX_RING_SLOTS; n++) {
            struct nw_awdl_rx_meta meta;
            size_t flen = 0u;
            awdl_lock();
            int got = nw_awdl_rx_ring_pop(&rt->mgmt_rx, &meta, rt->act_frame, sizeof rt->act_frame, &flen);
            if (got == 0 && rt->proto.enabled) {
                (void)nw_awdl_proto_ingest_rx(&rt->proto, &meta, rt->act_frame, flen, now_ms);
            }
            awdl_unlock();
            if (got != 0) {
                break;
            }
            if (ev_snap.action_rx && flen > NW_IEEE80211_HDR_LEN) {
                struct nw_wifi_awdl_action_meta am;
                memset(&am, 0, sizeof am);
                memcpy(am.src_mac, meta.sa, 6);
                memcpy(am.dst_mac, meta.da, 6);
                memcpy(am.bssid, meta.bssid, 6);
                am.rssi_dbm = meta.rssi_dbm;
                am.subtype = meta.awdl_subtype;
                am.freq_mhz = meta.freq_mhz;
                am.rx_ts_us = meta.rx_ts_us;
                ev_snap.action_rx(&am, rt->act_frame + NW_IEEE80211_HDR_LEN, flen - NW_IEEE80211_HDR_LEN);
            }
        }

        /* Drain data RX queue to awdl0 rx callback (strictly outside awdl_lock). */
        unsigned rx_delivered = 0u;
        for (unsigned n = 0; n < YUDI_AWDL_DATA_RX_CAP; n++) {
            uint16_t dlen = 0u;
            awdl_lock();
            if (rt->rx_count > 0u) {
                struct yudi_awdl_eth_slot *s = &rt->rx_q[rt->rx_head];
                dlen = s->len;
                if (dlen >= 14u && dlen <= sizeof rt->rx_eth) {
                    memcpy(rt->rx_eth, s->eth, dlen);
                } else {
                    dlen = 0u;
                }
                rt->rx_head = (rt->rx_head + 1u) % YUDI_AWDL_DATA_RX_CAP;
                rt->rx_count--;
            }
            awdl_unlock();
            if (dlen == 0u) {
                break;
            }
            if (ev_snap.rx) {
                ev_snap.rx(rt->rx_eth, dlen);
                rx_delivered++;
            }
        }
        if (rx_delivered > 0u || __atomic_exchange_n(&rt->rx_pending_flush, 0, __ATOMIC_ACQ_REL) != 0) {
            void (*flush_fn)(void) = __atomic_load_n(&g_rx_flush_fn, __ATOMIC_ACQUIRE);
            if (flush_fn) {
                flush_fn();
            }
        }
    }

    /* 3. Peer expiry, election recompute, and state_changed notification. */
    {
        int notify_state = 0;
        struct nw_wifi_awdl_status st_snap;
        struct nw_wifi_awdl_events ev_snap;
        awdl_lock();
        if (rt->proto.enabled) {
            (void)nw_awdl_proto_expire_peers(&rt->proto, now_ms);
            nw_awdl_proto_recompute_election(&rt->proto, now_ms);
            uint32_t peer_ev = rt->proto.stats.peers_added + rt->proto.stats.peers_expired;
            uint8_t cur_master = nw_awdl_proto_is_master(&rt->proto) ? 1u : 0u;
            if (cur_master != rt->last_is_master ||
                rt->proto.peer_count != rt->last_peer_count ||
                peer_ev != rt->last_peer_events) {
                if (rt->last_peer_count > 0u && rt->proto.peer_count == 0u) {
                    rt->disc_sweep_idx = 0u;
                }
                fill_status_locked(rt, &st_snap, now_ms);
                rt->last_is_master = cur_master;
                rt->last_peer_count = rt->proto.peer_count;
                rt->last_peer_events = peer_ev;
                ev_snap = g_ev;
                notify_state = 1;
            }
        }
        awdl_unlock();
        if (notify_state && ev_snap.state_changed) {
            ev_snap.state_changed(&st_snap);
        }
    }

    /* 4. Preempt / cancel active ROC on disable, sleep quiesce, or STA coex busy; revert HTT filter to mode 0! */
    int do_cancel = 0;
    int notify_bt = 0;
    int bt_val = 0;
    void (*bt_cb)(int) = 0;
    int enabled = 0;
    int roc_active = 0;
    int roc_ready = 0;

    awdl_lock();
    if (rt->cancel_req || (rt->roc_active && (!rt->proto.enabled || coex_busy))) {
        rt->cancel_req = 0;
        if (rt->roc_active) {
            do_cancel = 1;
            rt->roc_active = 0;
            rt->roc_ready = 0;
            rt->have_roc_end = 1;
            rt->last_roc_end_ms = now_ms;
            rt->last_roc_dwell_ms = rt->roc_dwell_ms;
            __atomic_store_n(&g_awdl_active_roc_freq, 0u, __ATOMIC_RELEASE);
        }
        if (rt->bt_coex_ch6) {
            rt->bt_coex_ch6 = 0;
            notify_bt = 1;
            bt_val = 0;
            bt_cb = g_ev.bt_coex_changed;
        }
    } else if (rt->roc_active && now_ms >= rt->roc_start_ms &&
               (now_ms - rt->roc_start_ms) >= (rt->roc_dwell_ms + YUDI_AWDL_ROC_WATCHDOG_MS)) {
        rt->roc_active = 0;
        rt->roc_ready = 0;
        rt->have_roc_end = 1;
        rt->last_roc_end_ms = now_ms;
        rt->last_roc_dwell_ms = rt->roc_dwell_ms;
        rt->roc_errs++;
        __atomic_store_n(&g_awdl_active_roc_freq, 0u, __ATOMIC_RELEASE);
        if (rt->bt_coex_ch6) {
            rt->bt_coex_ch6 = 0;
            notify_bt = 1;
            bt_val = 0;
            bt_cb = g_ev.bt_coex_changed;
        }
    }
    enabled = rt->proto.enabled ? 1 : 0;
    roc_active = rt->roc_active;
    roc_ready = rt->roc_ready;
    awdl_unlock();

    if (do_cancel) {
        set_rx_filter_worker(rt, 0);
        cancel_roc_worker(rt);
    }
    if (notify_bt && bt_cb) {
        bt_cb(bt_val);
    }
    /* Cycle 7: Immediately tear down stale-MAC P2P_DEVICE vif even when !enabled or idle. */
    if (rt->p2p_added && rt->p2p_vif) {
        uint8_t self_mac_snap[6];
        awdl_lock();
        memcpy(self_mac_snap, rt->proto.self_mac, 6);
        awdl_unlock();
        if (memcmp(rt->p2p_vif->addr, self_mac_snap, 6) != 0) {
            teardown_p2p_vif_worker(rt);
            roc_active = 0;
            roc_ready = 0;
        }
    }
    if (!enabled || coex_busy) {
        if (__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
            hwdp_teardown_worker(rt);
        }
        if (rt->rx_filter_mode != 0) {
            set_rx_filter_worker(rt, 0);
        }
        return;
    }

    /* 4b. Sync VHT80 protocol advertisement & evaluate on-demand HWDP lifecycle. */
    {
        int hwdp_ok = hwdp_enabled_now(rt);
        const struct yudi_awdl_hw_dp_ops *dp_ops = __atomic_load_n(&g_hwdp_ops, __ATOMIC_ACQUIRE);
        void *dp_ctx = __atomic_load_n(&g_hwdp_ctx, __ATOMIC_ACQUIRE);
        int want_hwdp = 0;
        uint32_t want_freq = 0u;

        awdl_lock();
        nw_awdl_proto_set_vht80(&rt->proto, hwdp_ok ? true : false,
                                (hwdp_ok && rt->hwdp_active) ? true : false);
        if (hwdp_ok) {
            uint8_t master_ch = nw_awdl_proto_master_channel(&rt->proto);
            want_freq = nw_awdl_chan_to_freq(master_ch);
            if (want_freq < 5000u) {
                want_freq = (rt->proto.country_code[0] == 'C' && rt->proto.country_code[1] == 'N')
                    ? YUDI_AWDL_SOCIAL_CH149 : YUDI_AWDL_SOCIAL_CH44;
            }
            if (sta_up && sta_st.freq_mhz >= 5180u &&
                !rt->proto.has_master_sync && !rt->proto.custom_chanseq) {
                uint8_t sta_ch = nw_awdl_freq_to_chan(sta_st.freq_mhz);
                if (sta_ch != 0u) {
                    for (unsigned ci = 0u; ci < NW_AWDL_CHANSEQ_LEN; ci++) {
                        if (rt->proto.idle_chanseq[ci] == sta_ch) {
                            rt->proto.preferred_5g_freq_mhz = sta_st.freq_mhz;
                            want_freq = sta_st.freq_mhz;
                            break;
                        }
                    }
                }
            }
            int xfer_active = (now_ms < __atomic_load_n(&rt->hwdp_xfer_hold_until_ms, __ATOMIC_RELAXED)) ? 1 : 0;
            if (!sta_up) {
                /* Standalone: keep HWDP up on 5 GHz master social ch (VHT80),
                 * yielding briefly for P2P ROC discovery sweep when peer_count == 0
                 * or periodically every 30 s of idle while peer_count > 0. */
                if (!xfer_active && rt->proto.peer_count == 0u) {
                    want_hwdp = 0;
                } else if (!xfer_active && now_ms < rt->hwdp_sweep_until_ms) {
                    want_hwdp = 0;
                } else if (!xfer_active && rt->hwdp_last_sweep_ms != 0ULL &&
                           now_ms >= rt->hwdp_last_sweep_ms + YUDI_AWDL_HWDP_SWEEP_PERIOD_MS) {
                    rt->hwdp_sweep_until_ms = now_ms + YUDI_AWDL_HWDP_SWEEP_DUR_MS;
                    rt->hwdp_last_sweep_ms = now_ms;
                    want_hwdp = 0;
                } else {
                    if (xfer_active || rt->hwdp_last_sweep_ms == 0ULL) {
                        rt->hwdp_last_sweep_ms = now_ms ? now_ms : 1ULL;
                    }
                    want_hwdp = 1;
                }
            } else {
                /* Concurrent (sta_up): on-demand HWDP during active unicast transfer with peer_count > 0. */
                if (xfer_active && rt->proto.peer_count > 0u) {
                    want_hwdp = 1;
                }
            }
        }
        awdl_unlock();

        if (!want_hwdp) {
            if (__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
                hwdp_teardown_worker(rt);
            }
        } else if (dp_ops && dp_ops->sync_vdev) {
            /* AT-3 invariant: NEVER call sync_vdev() while a P2P ROC is active! Cancel & clear ROC first. */
            if (roc_active) {
                int bt_off = 0;
                void (*roc_bt_cb)(int) = 0;
                awdl_lock();
                rt->roc_active = 0;
                rt->roc_ready = 0;
                rt->have_roc_end = 1;
                rt->last_roc_end_ms = now_ms;
                rt->last_roc_dwell_ms = rt->roc_dwell_ms;
                __atomic_store_n(&g_awdl_active_roc_freq, 0u, __ATOMIC_RELEASE);
                if (rt->bt_coex_ch6) {
                    rt->bt_coex_ch6 = 0;
                    bt_off = 1;
                    roc_bt_cb = g_ev.bt_coex_changed;
                }
                awdl_unlock();
                cancel_roc_worker(rt);
                if (bt_off && roc_bt_cb) {
                    roc_bt_cb(0);
                }
                roc_active = 0;
                roc_ready = 0;
            }
            /* Cycle 5: P2P_DEVICE vdev and HWDP STA vdev are strictly mutually exclusive
             * (never hold two WCN6855 vdevs with the same self_mac simultaneously!). */
            if (rt->p2p_added) {
                teardown_p2p_vif_worker(rt);
            }
            int was_active = __atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE);
            uint32_t cfg_sig = (uint32_t)(yudi_awdl_hwdp_rxcfg() & YUDI_AWDL_RXCFG_HWDP_SIG_MASK);
            if (was_active && (cfg_sig != rt->hwdp_cfg_sig || (uint8_t)sta_up != rt->hwdp_sta_up)) {
                /* Live HWDP control bit or sta_up (1 <-> 0) change:
                 * force a clean LIFO teardown before re-creating vdev & peers. */
                hwdp_teardown_worker(rt);
                was_active = 0;
            }
            uint8_t self_mac_copy[6];
            awdl_lock();
            memcpy(self_mac_copy, rt->proto.self_mac, 6);
            awdl_unlock();
            int want_raw = yudi_awdl_hwdp_raw_encap();
            int mac_restart = was_active && (memcmp(rt->hwdp_mac, self_mac_copy, 6) != 0);
            int chan_or_mac_restart = was_active && (rt->hwdp_freq != want_freq || mac_restart);
            int need_sync = !was_active || rt->hwdp_freq != want_freq ||
                            (uint8_t)want_raw != rt->hwdp_raw_encap ||
                            (uint8_t)sta_up != rt->hwdp_sta_up || mac_restart;
            if (need_sync) {
                int sret = dp_ops->sync_vdev(dp_ctx, self_mac_copy, want_freq, 80u);
                if (sret == 0) {
                    awdl_lock();
                    __atomic_store_n(&rt->hwdp_active, 1, __ATOMIC_RELEASE);
                    rt->hwdp_freq = want_freq;
                    rt->hwdp_bw = 80u;
                    rt->hwdp_raw_encap = (uint8_t)want_raw;
                    rt->hwdp_sta_up = (uint8_t)sta_up;
                    memcpy(rt->hwdp_mac, self_mac_copy, 6);
                    rt->hwdp_cfg_sig = cfg_sig;
                    rt->hwdp_fail_streak = 0u;
                    rt->proto.current_slot_freq_mhz = want_freq;
                    rt->proto.suppress_ch6_in_xfer = true;
                    if (chan_or_mac_restart) {
                        /* Firmware unicast peers were deleted before vdev_down; reset host BA & txr state
                         * so ADDBA re-negotiates cleanly on the restarted vdev. */
                        memset(rt->hwdp_peers, 0, sizeof rt->hwdp_peers);
                        rt->ba_rx_head = rt->ba_rx_tail = rt->ba_rx_count = 0u;
                        rt->proto.hwdp_5g_lock = false;
                        hwdp_reset_txr_state_locked(rt);
                    }
                    {
                        int rxcfg_l = yudi_awdl_hwdp_rxcfg();
                        int sw_ba_l = ((rxcfg_l & YUDI_AWDL_RXCFG_SW_ADDBA) &&
                                       !(rxcfg_l & YUDI_AWDL_RXCFG_NO_SW_ADDBA)) ? 1 : 0;
                        if (!sw_ba_l && want_freq >= 5180u) {
                            rt->proto.hwdp_5g_lock = true;
                        }
                    }
                    awdl_unlock();
                } else {
                    rt->hwdp_fail_streak++;
                    if (chan_or_mac_restart) {
                        /* D-2: sync_vdev() already deleted unicast peers / tore down the vdev;
                         * clear host HWDP & BA state so the next step retries cleanly instead of wedging. */
                        __atomic_store_n(&rt->hwdp_active, 0, __ATOMIC_RELEASE);
                        awdl_lock();
                        rt->hwdp_freq = 0u;
                        rt->hwdp_bw = 0u;
                        rt->hwdp_raw_encap = 0u;
                        rt->hwdp_sta_up = 0u;
                        memset(rt->hwdp_mac, 0, sizeof rt->hwdp_mac);
                        rt->proto.suppress_ch6_in_xfer = false;
                        rt->proto.hwdp_5g_lock = false;
                        memset(rt->hwdp_peers, 0, sizeof rt->hwdp_peers);
                        rt->ba_rx_head = rt->ba_rx_tail = rt->ba_rx_count = 0u;
                        __atomic_store_n(&rt->tx_dp_inflight, 0u, __ATOMIC_RELEASE);
                        hwdp_reset_txr_state_locked(rt);
                        awdl_unlock();
                    }
                    if (rt->hwdp_fail_streak >= YUDI_AWDL_HWDP_FAIL_MAX) {
                        hwdp_teardown_worker(rt);
                        awdl_lock();
                        nw_awdl_proto_set_vht80(&rt->proto, false, false);
                        awdl_unlock();
                    }
                }
            }
            if (__atomic_load_n(&rt->hwdp_active, __ATOMIC_ACQUIRE)) {
                hwdp_tx_step_worker(rt, dp_ops, dp_ctx, sta_up, now_ms, now_us);
                return;
            }
        }
    }

    /* 5. Active on-channel ROC: engage 3-mode HTT filter, send PSF/MIF heartbeat, drain Action & Data TX. */
    if (roc_active && roc_ready) {
        int want_filter = 1;
        awdl_lock();
        if (rt->proto.peer_count > 0u || rt->tx_count > 0u || nw_awdl_proto_is_escalated(&rt->proto, now_ms)) {
            want_filter = 2;
        }
        awdl_unlock();
        set_rx_filter_worker(rt, want_filter);

        /* 6 ms dwell-tail TX guard: avoid firmware TX drops at the end of a ROC dwell. */
        if (rt->roc_dwell_ms > YUDI_AWDL_DWELL_TAIL_GUARD_MS &&
            now_ms >= rt->roc_start_ms &&
            (now_ms - rt->roc_start_ms) + YUDI_AWDL_DWELL_TAIL_GUARD_MS >= rt->roc_dwell_ms) {
            return;
        }

        /* 5a. Periodic Sync Frame (PSF) every NW_AWDL_PSF_PERIOD_MS (110 ms) */
        size_t psf_len = 0u;
        awdl_lock();
        if (rt->proto.sync_enabled &&
            (rt->proto.last_psf_ms == 0ULL || now_ms >= rt->proto.last_psf_ms + NW_AWDL_PSF_PERIOD_MS)) {
            if (nw_awdl_proto_build_psf(&rt->proto, now_us, rt->act_frame, sizeof rt->act_frame, &psf_len) == 0) {
                rt->proto.last_psf_ms = now_ms ? now_ms : 1ULL;
            } else {
                psf_len = 0u;
            }
        }
        awdl_unlock();
        if (psf_len > 0u) {
            (void)tx_dot11_worker(rt, rt->act_frame, psf_len, 1);
        }

        /* 5b. Master Indication Frame (MIF) heartbeat */
        size_t mif_len = 0u;
        awdl_lock();
        uint64_t mif_period = nw_awdl_proto_is_master(&rt->proto) ? NW_AWDL_MIF_PERIOD_MS : 48ULL;
        if (rt->proto.sync_enabled &&
            (rt->last_mif_ms == 0ULL || now_ms >= rt->last_mif_ms + mif_period)) {
            if (nw_awdl_proto_build_mif(&rt->proto, now_us, rt->act_frame, sizeof rt->act_frame, &mif_len) == 0) {
                rt->last_mif_ms = now_ms ? now_ms : 1ULL;
            } else {
                mif_len = 0u;
            }
        }
        awdl_unlock();
        if (mif_len > 0u) {
            (void)tx_dot11_worker(rt, rt->act_frame, mif_len, 1);
        }

        /* 5c. Queued userspace Action frames (up to 1476 B) */
        for (unsigned n = 0; n < YUDI_AWDL_ACT_QUEUE_CAP; n++) {
            if (__atomic_load_n(&rt->wmi_tx_inflight, __ATOMIC_ACQUIRE) >= wmi_inflight_cap(rt)) {
                break;
            }
            size_t flen = 0u;
            int no_ack = 0;
            awdl_lock();
            if (rt->act_count > 0u) {
                struct yudi_awdl_act_slot *s = &rt->act_q[rt->act_head];
                uint16_t seq = rt->proto.action_seq++;
                no_ack = nw_p2p_mac_is_broadcast(s->dst_mac) ? 1 : 0;
                if (nw_awdl_wrap_raw_action_frame(s->dst_mac, rt->proto.self_mac, yudi_awdl_bssid,
                                                  seq, s->body, s->len,
                                                  rt->act_frame, sizeof rt->act_frame, &flen) == 0) {
                    rt->act_head = (rt->act_head + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
                    rt->act_count--;
                } else {
                    rt->act_head = (rt->act_head + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
                    rt->act_count--;
                    flen = 0u;
                }
            }
            awdl_unlock();
            if (flen == 0u) {
                break;
            }
            if (tx_dot11_worker(rt, rt->act_frame, flen, no_ack) == -EBUSY) {
                break;
            }
        }

        /* 5d. Queued Ethernet II Data frames -> Apple AWDL LLC/SNAP + 8B subheader */
        for (unsigned n = 0; n < YUDI_AWDL_DATA_TX_CAP; n++) {
            if (__atomic_load_n(&rt->wmi_tx_inflight, __ATOMIC_ACQUIRE) >= wmi_inflight_cap(rt)) {
                break;
            }
            size_t dlen = 0u;
            int no_ack = 0;
            int hold_for_peer_chan = 0;
            awdl_lock();
            if (rt->tx_count > 0u) {
                struct yudi_awdl_eth_slot *s = &rt->tx_q[rt->tx_head];
                no_ack = (s->eth[0] & 1u) ? 1 : 0;
                if (!no_ack && !nw_awdl_proto_peer_ready_on_chan_ex(&rt->proto, s->eth, rt->roc_freq, now_us, true)) {
                    hold_for_peer_chan = 1;
                } else if (nw_awdl_data_encap(&rt->proto, s->eth, s->len,
                                              rt->tx_dot11, sizeof rt->tx_dot11, &dlen) == 0) {
                    rt->tx_head = (rt->tx_head + 1u) % YUDI_AWDL_DATA_TX_CAP;
                    rt->tx_count--;
                } else {
                    rt->tx_head = (rt->tx_head + 1u) % YUDI_AWDL_DATA_TX_CAP;
                    rt->tx_count--;
                    dlen = 0u;
                }
            }
            awdl_unlock();
            if (hold_for_peer_chan || dlen == 0u) {
                break;
            }
            if (tx_dot11_worker(rt, rt->tx_dot11, dlen, no_ack) == -EBUSY) {
                break;
            }
        }
        return;
    }

    /* 6. Idle between ROCs: keep HTT RX filter at mode 0 and enforce STA-priority adaptive home-channel gap. */
    if (!roc_active) {
        if (rt->rx_filter_mode != 0) {
            set_rx_filter_worker(rt, 0);
        }

        uint32_t next_freq = 0u;
        uint32_t next_dwell = YUDI_AWDL_DISC_DWELL_MS;
        int can_start = 0;
        int from_act_freq = 0;
        int used_disc_sweep = 0;
        unsigned disc_cand_cnt = 0u;

        awdl_lock();
        int tx_queued = (rt->act_count > 0u || rt->tx_count > 0u);
        int escalated = nw_awdl_proto_is_escalated(&rt->proto, now_ms) ? 1 : 0;
        int sta_busy = (sta_up && now_ms < rt->sta_busy_until_ms) ? 1 : 0;
        int in_boost = (now_ms < rt->discovery_boost_until_ms) ? 1 : 0;

        if (rt->act_count > 0u && rt->act_q[rt->act_head].freq_mhz != 0u) {
            next_freq = rt->act_q[rt->act_head].freq_mhz;
            from_act_freq = 1;
        } else if (rt->proto.peer_count == 0u) {
            next_freq = yudi_awdl_pick_discovery_freq_locked(rt, sta_up ? sta_st.freq_mhz : 0u, &disc_cand_cnt);
            used_disc_sweep = 1;
        } else {
            next_freq = nw_awdl_proto_current_freq_mhz(&rt->proto, now_ms);
            if (next_freq == 0u && (tx_queued || !rt->proto.has_master_sync)) {
                next_freq = nw_awdl_chan_to_freq(nw_awdl_proto_master_channel(&rt->proto));
            }
        }

        uint64_t min_gap = 0ULL;
        if (sta_up) {
            if (sta_busy) {
                if (tx_queued || escalated) {
                    min_gap = YUDI_AWDL_GAP_STA_BUSY_XFER_MS; /* 80 ms balanced gap under active STA */
                } else if (in_boost) {
                    min_gap = 192ULL;
                } else {
                    min_gap = YUDI_AWDL_GAP_STA_BUSY_IDLE_MS; /* 960 ms (>95% STA airtime) */
                }
            } else if (rt->last_roc_dwell_ms >= 64u) {
                min_gap = YUDI_AWDL_GAP_BURST_MS; /* >= 48 ms after <= 96 ms burst */
            } else if (tx_queued || escalated || in_boost) {
                min_gap = YUDI_AWDL_GAP_SINGLE_MS; /* >= 32 ms after single discovery dwell */
            } else if (rt->proto.peer_count > 0u) {
                min_gap = YUDI_AWDL_GAP_PEER_IDLE_MS; /* 56 ms settled peer idle */
            } else {
                min_gap = YUDI_AWDL_GAP_IDLE_ASSOC_MS; /* 640 ms quiet idle en0 */
            }
        }
        if (next_freq != 0u && (!rt->have_roc_end ||
            (now_ms >= rt->last_roc_end_ms && (now_ms - rt->last_roc_end_ms) >= min_gap))) {
            can_start = 1;
            if (!used_disc_sweep && (tx_queued || escalated)) {
                uint32_t multi = nw_awdl_proto_multi_slot_dwell_ms(&rt->proto, now_ms, 2u);
                if (multi > YUDI_AWDL_MAX_BURST_DWELL_MS) {
                    multi = YUDI_AWDL_MAX_BURST_DWELL_MS;
                }
                next_dwell = (multi >= YUDI_AWDL_DISC_DWELL_MS) ? multi : YUDI_AWDL_DISC_DWELL_MS;
            } else if (sta_busy && sta_up) {
                next_dwell = YUDI_AWDL_STA_BUSY_DWELL_MS; /* 36 ms brief probe under active STA */
            }
        }
        awdl_unlock();

        if (can_start && next_freq != 0u) {
            int rc = start_roc_worker(rt, next_freq, next_dwell);
            if (rc != 0 && from_act_freq) {
                awdl_lock();
                next_freq = nw_awdl_chan_to_freq(nw_awdl_proto_master_channel(&rt->proto));
                awdl_unlock();
                rc = start_roc_worker(rt, next_freq, next_dwell);
            }
            notify_bt = 0;
            bt_cb = 0;
            awdl_lock();
            if (used_disc_sweep && disc_cand_cnt > 0u) {
                rt->disc_sweep_idx = (rt->disc_sweep_idx + 1u) % disc_cand_cnt;
            }
            if (rc == 0) {
                uint64_t started_ms = awdl_now_ms();
                rt->roc_active = 1;
                rt->roc_ready = 0;
                rt->roc_freq = next_freq;
                rt->roc_dwell_ms = next_dwell;
                rt->roc_start_ms = started_ms;
                rt->roc_starts++;
                rt->proto.current_slot_freq_mhz = next_freq;
                __atomic_store_n(&g_awdl_active_roc_freq, next_freq, __ATOMIC_RELEASE);
                int next_ch6 = (next_freq == YUDI_AWDL_SOCIAL_CH6) ? 1 : 0;
                if (next_ch6 != rt->bt_coex_ch6) {
                    rt->bt_coex_ch6 = next_ch6;
                    notify_bt = 1;
                    bt_val = next_ch6;
                    bt_cb = g_ev.bt_coex_changed;
                }
            } else {
                rt->roc_errs++;
                rt->have_roc_end = 1;
                rt->last_roc_end_ms = now_ms;
            }
            awdl_unlock();
            if (notify_bt && bt_cb) {
                bt_cb(bt_val);
            }
        }
    }
}

#else /* Compact host-test mock path for untouched tests/test_appleid_airdrop.py (T2) */

enum {
    YUDI_AWDL_ACT_QUEUE_CAP = 8,
    YUDI_AWDL_ROC_DWELL_MS = 50,
    YUDI_AWDL_ROC_WATCHDOG_MS = 250,
    YUDI_AWDL_GAP_ASSOC_IDLE_MS = 192,
    YUDI_AWDL_GAP_ACTIVE_MS = 56,
};

struct yudi_awdl_act_slot {
    uint8_t dst_mac[6];
    uint16_t len;
    uint32_t freq_mhz;
    uint8_t body[512];
};

struct yudi_awdl_data_slot {
    uint16_t len;
    uint8_t eth[1514];
};

struct yudi_awdl_runtime {
    struct yudi_awdl_act_slot act_q[YUDI_AWDL_ACT_QUEUE_CAP];
    unsigned act_head;
    unsigned act_tail;
    unsigned act_count;
    struct yudi_awdl_data_slot data_q[YUDI_AWDL_TX_INFLIGHT];
    unsigned data_head;
    unsigned data_tail;
    unsigned data_count;
    uint8_t rx_eth[1536];
    uint8_t tx_frame[32 + 1536];
    uint8_t tlvs[512];
    size_t tlv_len;
};

static volatile uint32_t g_awdl_lock;
static struct nw_wifi_awdl_events g_ev;
static struct nw_wifi_awdl_status g_st;
static uint16_t g_chanseq[16];
static size_t g_chanseq_n;
static size_t g_chanseq_idx;
static struct yudi_awdl_runtime *g_rt;
static int g_roc_active;
static int g_roc_ready;
static int g_cancel_req;
static int g_have_roc_end;
static uint32_t g_roc_freq;
static uint64_t g_roc_start_ms;
static uint64_t g_last_roc_end_ms;
static volatile int g_mock_rxcfg;

static inline void awdl_lock(void)
{
    while (__atomic_exchange_n(&g_awdl_lock, 1u, __ATOMIC_ACQUIRE)) {
    }
}

static inline void awdl_unlock(void)
{
    __atomic_store_n(&g_awdl_lock, 0u, __ATOMIC_RELEASE);
}

static uint64_t awdl_now_ms(void)
{
    return (lx_plat && lx_plat->now_ms) ? lx_plat->now_ms() : 0ULL;
}

static struct yudi_awdl_runtime *yudi_awdl_rt_ensure(void)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);
    if (rt) {
        return rt;
    }
    if (!lx_plat || !lx_plat->alloc) {
        return 0;
    }
    rt = (struct yudi_awdl_runtime *)lx_plat->alloc(sizeof(*rt));
    if (!rt) {
        return 0;
    }
    memset(rt, 0, sizeof(*rt));
    struct yudi_awdl_runtime *expected = 0;
    if (!__atomic_compare_exchange_n(&g_rt, &expected, rt, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
        if (lx_plat->free) {
            lx_plat->free(rt);
        }
        return expected;
    }
    return rt;
}

static uint8_t freq_to_chan(uint16_t mhz)
{
    if (mhz >= 5000u && mhz <= 5900u) {
        return (uint8_t)((mhz - 5000u) / 5u);
    }
    if (mhz == 2484u) {
        return 14u;
    }
    if (mhz >= 2412u && mhz <= 2472u) {
        return (uint8_t)((mhz - 2407u) / 5u);
    }
    return 0u;
}

static uint32_t next_chanseq_freq_locked(void)
{
    if (g_chanseq_n == 0u) {
        return YUDI_AWDL_SOCIAL_CH149;
    }
    for (size_t tries = 0; tries < g_chanseq_n; tries++) {
        size_t idx = g_chanseq_idx % g_chanseq_n;
        g_chanseq_idx = (idx + 1u) % g_chanseq_n;
        if (g_chanseq[idx] != 0u) {
            return (uint32_t)g_chanseq[idx];
        }
    }
    return YUDI_AWDL_SOCIAL_CH149;
}

static struct ieee80211_channel *find_chan(struct ieee80211_hw *hw, uint32_t mhz)
{
    if (!hw || !hw->wiphy) {
        return 0;
    }
    for (enum nl80211_band band = 0; band < NUM_NL80211_BANDS; band++) {
        struct ieee80211_supported_band *sb = hw->wiphy->bands[band];
        if (!sb) {
            continue;
        }
        for (int i = 0; i < sb->n_channels; i++) {
            if ((uint32_t)sb->channels[i].center_freq == mhz) {
                return &sb->channels[i];
            }
        }
    }
    return 0;
}

static int start_roc_worker(uint32_t mhz)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    struct ieee80211_vif *vif = nw_wifi_sta_vif();
    struct ieee80211_channel *chan;
    if (!hw || !ops || !vif || !ops->remain_on_channel) {
        return -ENODEV;
    }
    chan = find_chan(hw, mhz);
    if (!chan) {
        return -EINVAL;
    }
    return ops->remain_on_channel(hw, vif, chan, YUDI_AWDL_ROC_DWELL_MS, IEEE80211_ROC_TYPE_NORMAL);
}

static void cancel_roc_worker(void)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    struct ieee80211_vif *vif = nw_wifi_sta_vif();
    if (hw && ops && vif && ops->cancel_remain_on_channel) {
        (void)ops->cancel_remain_on_channel(hw, vif);
    }
}

static int tx_dot11_worker(const uint8_t *frame, size_t len)
{
    struct ieee80211_hw *hw = nw_wifi_hw();
    const struct ieee80211_ops *ops = nw_wifi_ops();
    struct ieee80211_vif *vif = nw_wifi_sta_vif();
    struct sk_buff *skb;
    struct ieee80211_tx_info *info;
    struct ieee80211_tx_control ctl;
    if (!hw || !ops || !ops->tx || !vif) {
        return -ENODEV;
    }
    skb = alloc_skb((unsigned)len + 64u, 0);
    if (!skb) {
        return -ENOMEM;
    }
    skb_reserve(skb, 32);
    memcpy(skb_put(skb, (unsigned)len), frame, len);
    info = IEEE80211_SKB_CB(skb);
    memset(info, 0, sizeof *info);
    info->control.vif = vif;
    memset(&ctl, 0, sizeof ctl);
    ops->tx(hw, &ctl, skb);
    return 0;
}

void nw_wifi_awdl_set_events(const struct nw_wifi_awdl_events *ev)
{
    awdl_lock();
    if (ev) {
        g_ev = *ev;
    } else {
        memset(&g_ev, 0, sizeof g_ev);
    }
    awdl_unlock();
}

int nw_wifi_awdl_configure(int enable, uint32_t oper_mode, const uint8_t *mac_override)
{
    struct nw_wifi_awdl_status st_snap;
    struct nw_wifi_awdl_events ev_snap;
    int notify_bt_off = 0;
    struct yudi_awdl_runtime *rt = 0;

    if (enable) {
        rt = yudi_awdl_rt_ensure();
        if (!rt) {
            return -ENOMEM;
        }
    } else {
        rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);
    }

    awdl_lock();
    g_st.oper_mode = oper_mode;
    if (mac_override && (mac_override[0] & 1u) == 0u &&
        (uint8_t)(mac_override[0] | mac_override[1] | mac_override[2] |
                  mac_override[3] | mac_override[4] | mac_override[5]) != 0u) {
        memcpy(g_st.self_mac, mac_override, 6);
    }
    if (!enable) {
        g_st.enabled = 0;
        g_st.sync_enabled = 0;
        if (g_roc_active) {
            g_cancel_req = 1;
        }
        g_roc_ready = 0;
        if (rt) {
            rt->act_head = rt->act_tail = rt->act_count = 0;
            rt->data_head = rt->data_tail = rt->data_count = 0;
        }
        if (g_st.ch6_active) {
            g_st.ch6_active = 0;
            notify_bt_off = 1;
        }
    } else {
        g_st.enabled = 1;
        g_st.sync_enabled = 1;
        g_cancel_req = 0;
        if (g_st.current_freq_mhz == 0u) {
            g_st.current_freq_mhz = g_chanseq_n && g_chanseq[0] ? (uint32_t)g_chanseq[0] : YUDI_AWDL_SOCIAL_CH149;
        }
    }
    st_snap = g_st;
    ev_snap = g_ev;
    awdl_unlock();

    if (ev_snap.state_changed) {
        ev_snap.state_changed(&st_snap);
    }
    if (notify_bt_off && ev_snap.bt_coex_changed) {
        ev_snap.bt_coex_changed(0);
    }
    return 0;
}

int nw_wifi_awdl_set_chanseq(const uint16_t *freqs_mhz, size_t count)
{
    if (count > 16u || (count && !freqs_mhz)) {
        return -EINVAL;
    }
    awdl_lock();
    g_chanseq_n = count;
    g_chanseq_idx = 0;
    memset(g_chanseq, 0, sizeof g_chanseq);
    memset(g_st.chanseq, 0, sizeof g_st.chanseq);
    for (size_t i = 0; i < count; i++) {
        g_chanseq[i] = freqs_mhz[i];
        g_st.chanseq[i] = freq_to_chan(freqs_mhz[i]);
    }
    awdl_unlock();
    return 0;
}

void nw_wifi_awdl_status_get(struct nw_wifi_awdl_status *out)
{
    if (!out) {
        return;
    }
    awdl_lock();
    *out = g_st;
    awdl_unlock();
}

void nw_wifi_awdl_sleep_quiesce(void)
{
    (void)nw_wifi_awdl_configure(0, 0, 0);
}

int nw_wifi_awdl_set_service_tlvs(const uint8_t *tlvs, size_t len)
{
    if (len > 512u || (len && !tlvs)) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = yudi_awdl_rt_ensure();
    if (!rt) {
        return -ENOMEM;
    }
    awdl_lock();
    rt->tlv_len = len;
    if (len) {
        memcpy(rt->tlvs, tlvs, len);
    }
    awdl_unlock();
    return 0;
}

int nw_wifi_awdl_tx_action(const uint8_t *dst_mac, uint32_t freq_mhz, const uint8_t *action_body, size_t len)
{
    if (!dst_mac || !action_body || len == 0u || len > 512u) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);
    awdl_lock();
    if (!g_st.enabled || !rt) {
        awdl_unlock();
        return -ENETDOWN;
    }
    if (rt->act_count >= YUDI_AWDL_ACT_QUEUE_CAP) {
        awdl_unlock();
        return -ENOBUFS;
    }
    struct yudi_awdl_act_slot *slot = &rt->act_q[rt->act_tail];
    memcpy(slot->dst_mac, dst_mac, 6);
    slot->freq_mhz = freq_mhz;
    slot->len = (uint16_t)len;
    memcpy(slot->body, action_body, len);
    rt->act_tail = (rt->act_tail + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
    rt->act_count++;
    awdl_unlock();
    return 0;
}

int nw_wifi_awdl_tx(const uint8_t *eth, size_t len)
{
    if (!eth || len < 14u || len > 1514u) {
        return -EINVAL;
    }
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);
    awdl_lock();
    if (!g_st.enabled || !rt) {
        awdl_unlock();
        return -ENETDOWN;
    }
    if (rt->data_count >= YUDI_AWDL_TX_INFLIGHT) {
        awdl_unlock();
        return -ENOBUFS;
    }
    struct yudi_awdl_data_slot *slot = &rt->data_q[rt->data_tail];
    slot->len = (uint16_t)len;
    memcpy(slot->eth, eth, len);
    rt->data_tail = (rt->data_tail + 1u) % YUDI_AWDL_TX_INFLIGHT;
    rt->data_count++;
    awdl_unlock();
    return 0;
}

void yudi_awdl_roc_ready(void)
{
    awdl_lock();
    if (g_roc_active) {
        g_roc_ready = 1;
    }
    awdl_unlock();
}

void yudi_awdl_roc_expired(void)
{
    void (*bt_cb)(int) = 0;
    int notify_bt_off = 0;
    const uint64_t now_ms = awdl_now_ms();

    awdl_lock();
    g_roc_ready = 0;
    g_roc_active = 0;
    g_have_roc_end = 1;
    g_last_roc_end_ms = now_ms;
    if (g_st.ch6_active) {
        g_st.ch6_active = 0;
        notify_bt_off = 1;
        bt_cb = g_ev.bt_coex_changed;
    }
    awdl_unlock();

    if (notify_bt_off && bt_cb) {
        bt_cb(0);
    }
}

int yudi_awdl_tx_pending(void)
{
    int pending = 0;
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);
    awdl_lock();
    if (g_cancel_req) {
        pending = 1;
    } else if (g_st.enabled && g_roc_ready && rt && (rt->act_count > 0u || rt->data_count > 0u)) {
        pending = 1;
    }
    awdl_unlock();
    return pending;
}

void yudi_awdl_step(void)
{
    const uint64_t now_ms = awdl_now_ms();
    const int coex_busy = nw_sta_coex_busy();
    struct nw_wifi_status sta_st;
    memset(&sta_st, 0, sizeof sta_st);
    nw_wifi_status_get(&sta_st);
    const int sta_up = (sta_st.state == NW_STA_UP);
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);

    int do_cancel = 0;
    int notify_bt = 0;
    int bt_val = 0;
    void (*bt_cb)(int) = 0;
    int enabled = 0;
    int roc_active = 0;
    int roc_ready = 0;
    uint8_t self_mac[6];

    awdl_lock();
    if (g_cancel_req || (g_roc_active && (!g_st.enabled || coex_busy))) {
        g_cancel_req = 0;
        if (g_roc_active) {
            do_cancel = 1;
            g_roc_active = 0;
            g_roc_ready = 0;
            g_have_roc_end = 1;
            g_last_roc_end_ms = now_ms;
        }
        if (g_st.ch6_active) {
            g_st.ch6_active = 0;
            notify_bt = 1;
            bt_val = 0;
            bt_cb = g_ev.bt_coex_changed;
        }
    } else if (g_roc_active && now_ms >= g_roc_start_ms && (now_ms - g_roc_start_ms) >= YUDI_AWDL_ROC_WATCHDOG_MS) {
        g_roc_active = 0;
        g_roc_ready = 0;
        g_have_roc_end = 1;
        g_last_roc_end_ms = now_ms;
        if (g_st.ch6_active) {
            g_st.ch6_active = 0;
            notify_bt = 1;
            bt_val = 0;
            bt_cb = g_ev.bt_coex_changed;
        }
    }
    enabled = g_st.enabled;
    roc_active = g_roc_active;
    roc_ready = g_roc_ready;
    memcpy(self_mac, g_st.self_mac, 6);
    awdl_unlock();

    if (do_cancel) {
        cancel_roc_worker();
    }
    if (notify_bt && bt_cb) {
        bt_cb(bt_val);
    }
    if (!enabled || coex_busy || !rt) {
        return;
    }

    if (roc_active && roc_ready) {
        for (unsigned n = 0; n < YUDI_AWDL_ACT_QUEUE_CAP; n++) {
            uint8_t dst[6];
            uint16_t alen = 0;
            awdl_lock();
            if (rt->act_count > 0u) {
                struct yudi_awdl_act_slot *s = &rt->act_q[rt->act_head];
                memcpy(dst, s->dst_mac, 6);
                alen = s->len;
                if (alen <= 512u) {
                    memcpy(rt->tx_frame + 24, s->body, alen);
                } else {
                    alen = 0;
                }
                rt->act_head = (rt->act_head + 1u) % YUDI_AWDL_ACT_QUEUE_CAP;
                rt->act_count--;
            }
            awdl_unlock();
            if (alen == 0u) {
                break;
            }
            memset(rt->tx_frame, 0, 24);
            rt->tx_frame[0] = 0xd0;
            memcpy(rt->tx_frame + 4, dst, 6);
            memcpy(rt->tx_frame + 10, self_mac, 6);
            memcpy(rt->tx_frame + 16, yudi_awdl_bssid, 6);
            if (tx_dot11_worker(rt->tx_frame, 24u + alen) == 0) {
                awdl_lock();
                g_st.tx_mif++;
                awdl_unlock();
            }
        }
        for (unsigned n = 0; n < YUDI_AWDL_TX_INFLIGHT; n++) {
            uint16_t dlen = 0;
            uint8_t dst[6];
            uint8_t et0 = 0, et1 = 0;
            awdl_lock();
            if (rt->data_count > 0u) {
                struct yudi_awdl_data_slot *s = &rt->data_q[rt->data_head];
                dlen = s->len;
                if (dlen >= 14u && dlen <= 1514u) {
                    memcpy(dst, s->eth, 6);
                    et0 = s->eth[12];
                    et1 = s->eth[13];
                    memcpy(rt->tx_frame + 32, s->eth + 14, dlen - 14u);
                } else {
                    dlen = 0;
                }
                rt->data_head = (rt->data_head + 1u) % YUDI_AWDL_TX_INFLIGHT;
                rt->data_count--;
            }
            awdl_unlock();
            if (dlen < 14u) {
                break;
            }
            memset(rt->tx_frame, 0, 24);
            rt->tx_frame[0] = 0x08;
            memcpy(rt->tx_frame + 4, dst, 6);
            memcpy(rt->tx_frame + 10, self_mac, 6);
            memcpy(rt->tx_frame + 16, yudi_awdl_bssid, 6);
            rt->tx_frame[24] = 0xaa;
            rt->tx_frame[25] = 0xaa;
            rt->tx_frame[26] = 0x03;
            rt->tx_frame[27] = 0x00;
            rt->tx_frame[28] = 0x00;
            rt->tx_frame[29] = 0x00;
            rt->tx_frame[30] = et0;
            rt->tx_frame[31] = et1;
            if (tx_dot11_worker(rt->tx_frame, 32u + (dlen - 14u)) == 0) {
                awdl_lock();
                g_st.tx_data++;
                awdl_unlock();
            }
        }
        return;
    }

    if (!roc_active) {
        uint32_t next_freq = 0;
        int can_start = 0;
        int from_act_freq = 0;
        awdl_lock();
        const int tx_queued = (rt->act_count > 0u || rt->data_count > 0u);
        const uint64_t min_gap = (sta_up && !tx_queued) ? YUDI_AWDL_GAP_ASSOC_IDLE_MS : YUDI_AWDL_GAP_ACTIVE_MS;
        if (!g_have_roc_end || (now_ms >= g_last_roc_end_ms && (now_ms - g_last_roc_end_ms) >= min_gap)) {
            can_start = 1;
            if (rt->act_count > 0u && rt->act_q[rt->act_head].freq_mhz != 0u) {
                next_freq = rt->act_q[rt->act_head].freq_mhz;
                from_act_freq = 1;
            } else {
                next_freq = next_chanseq_freq_locked();
            }
        }
        awdl_unlock();

        if (can_start && next_freq != 0u) {
            int rc = start_roc_worker(next_freq);
            if (rc != 0 && from_act_freq) {
                awdl_lock();
                next_freq = next_chanseq_freq_locked();
                awdl_unlock();
                rc = start_roc_worker(next_freq);
            }
            notify_bt = 0;
            bt_cb = 0;
            awdl_lock();
            if (rc == 0) {
                g_roc_active = 1;
                g_roc_ready = 0;
                g_roc_freq = next_freq;
                g_roc_start_ms = now_ms;
                g_st.current_freq_mhz = next_freq;
                const uint8_t next_ch6 = (next_freq == YUDI_AWDL_SOCIAL_CH6) ? 1u : 0u;
                if (next_ch6 != g_st.ch6_active) {
                    g_st.ch6_active = next_ch6;
                    notify_bt = 1;
                    bt_val = next_ch6;
                    bt_cb = g_ev.bt_coex_changed;
                }
            } else {
                g_have_roc_end = 1;
                g_last_roc_end_ms = now_ms;
            }
            awdl_unlock();
            if (notify_bt && bt_cb) {
                bt_cb(bt_val);
            }
        }
    }
}

int yudi_awdl_rx_frame(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz)
{
    struct yudi_awdl_runtime *rt = __atomic_load_n(&g_rt, __ATOMIC_ACQUIRE);
    int enabled = 0;
    uint32_t cur_freq = 0;
    struct nw_wifi_awdl_events ev_snap;

    awdl_lock();
    enabled = g_st.enabled;
    cur_freq = g_st.current_freq_mhz;
    ev_snap = g_ev;
    awdl_unlock();

    if (!enabled || !rt || !dot11 || len < 24u) {
        return 0;
    }
    if (yudi_awdl_is_action(dot11, len)) {
        struct nw_wifi_awdl_action_meta meta;
        memset(&meta, 0, sizeof meta);
        memcpy(meta.dst_mac, dot11 + 4, 6);
        memcpy(meta.src_mac, dot11 + 10, 6);
        memcpy(meta.bssid, dot11 + 16, 6);
        meta.rssi_dbm = rssi;
        meta.freq_mhz = freq_mhz ? freq_mhz : cur_freq;
        meta.rx_ts_us = awdl_now_ms() * 1000ULL;
        awdl_lock();
        g_st.rx_mif++;
        awdl_unlock();
        if (ev_snap.action_rx) {
            ev_snap.action_rx(&meta, dot11 + 24, len - 24u);
        }
        return 1;
    }
    const uint16_t fc = (uint16_t)(dot11[0] | ((uint16_t)dot11[1] << 8));
    if ((fc & 0x000cu) == 0x0008u && memcmp(dot11 + 16, yudi_awdl_bssid, 6) == 0) {
        const size_t eth_len = yudi_awdl_data_to_eth(dot11, len, rt->rx_eth, sizeof rt->rx_eth);
        if (eth_len == 0u) {
            awdl_lock();
            g_st.rx_dropped++;
            awdl_unlock();
            return 1;
        }
        awdl_lock();
        g_st.rx_data++;
        awdl_unlock();
        if (ev_snap.rx) {
            ev_snap.rx(rt->rx_eth, eth_len);
        }
        return 1;
    }
    return 0;
}

uint32_t nw_wifi_awdl_next_wait_us(uint32_t default_us)
{
    return default_us;
}

int nw_wifi_awdl_diag_text(char *out, size_t cap)
{
    if (!out || cap == 0u) {
        return -EINVAL;
    }
    snprintf(out, cap, "en=%u (mock)", (unsigned)g_st.enabled);
    return 0;
}

int nw_wifi_awdl_rxcfg(int set, int val)
{
    if (set) {
        __atomic_store_n(&g_mock_rxcfg, val, __ATOMIC_RELEASE);
    }
    return __atomic_load_n(&g_mock_rxcfg, __ATOMIC_ACQUIRE);
}

int nw_awdl_diag_rxcfg(void)
{
    int enabled;
    awdl_lock();
    enabled = g_st.enabled ? 1 : 0;
    awdl_unlock();
    return enabled;
}

void nw_wifi_country_get(char cc[3])
{
    if (!cc) {
        return;
    }
    cc[0] = 'X';
    cc[1] = 'X';
    cc[2] = '\0';
}

int nw_wifi_awdl_tx_iov(const struct yudi_awdl_iov *iov, size_t iov_cnt, size_t total_len)
{
    if (!iov || iov_cnt == 0u || total_len < 14u || total_len > 1514u) {
        return -EINVAL;
    }
    uint8_t flat[1514];
    size_t off = 0u;
    for (size_t i = 0; i < iov_cnt; i++) {
        if (iov[i].len > 0u && !iov[i].base) {
            return -EINVAL;
        }
        if (iov[i].len > total_len - off) {
            return -EINVAL;
        }
        if (iov[i].len > 0u) {
            memcpy(flat + off, iov[i].base, iov[i].len);
            off += iov[i].len;
        }
    }
    if (off != total_len) {
        return -EINVAL;
    }
    return nw_wifi_awdl_tx(flat, total_len);
}

void nw_wifi_awdl_set_rx_flush(void (*flush_fn)(void))
{
    (void)flush_fn;
}

void nw_wifi_awdl_set_rx_csum_hook(nw_wifi_awdl_rx_csum_fn fn)
{
    (void)fn;
}

void yudi_awdl_register_hw_dp(const struct yudi_awdl_hw_dp_ops *ops, void *hw_ctx)
{
    (void)ops;
    (void)hw_ctx;
}

void yudi_awdl_register_hw_dp_addba(int (*fn)(void *hw_ctx, const uint8_t peer_mac[6]))
{
    (void)fn;
}

void yudi_awdl_set_hwdp_vdev_id(int vdev_id)
{
    (void)vdev_id;
}

int yudi_awdl_is_hwdp_vdev(uint32_t vdev_id)
{
    (void)vdev_id;
    return 0;
}

void yudi_awdl_hw_dp_tx_compl_hook(int status_code)
{
    (void)status_code;
}

void yudi_awdl_hw_dp_bmiss_hook(void)
{
}

int yudi_awdl_hwdp_busy(void)
{
    return 0;
}

int yudi_awdl_hwdp_scan_defer(void)
{
    return 0;
}

int yudi_awdl_hwdp_raw_encap(void)
{
    return 0;
}

int yudi_awdl_hwdp_wmi_addba(void)
{
    return 0;
}

int yudi_awdl_hwdp_rxcfg(void)
{
    return __atomic_load_n(&g_mock_rxcfg, __ATOMIC_RELAXED);
}

void yudi_awdl_get_peer_phy_caps(const uint8_t mac[6], uint16_t *ht_cap_out,
                                 uint8_t *mpdu_density_out, uint32_t *vht_cap_out)
{
    (void)mac;
    if (ht_cap_out) *ht_cap_out = 0x006fu;
    if (mpdu_density_out) *mpdu_density_out = 4u;
    if (vht_cap_out) *vht_cap_out = 0x03800030u;
}

void yudi_awdl_hw_dp_tx_compl_ext_hook(int status_code, uint32_t ppdu_id,
                                       uint16_t peer_id, uint8_t try_cnt,
                                       int rate_valid, uint8_t pkt_type,
                                       uint8_t mcs, uint8_t bw, uint8_t sgi)
{
    (void)status_code; (void)ppdu_id; (void)peer_id; (void)try_cnt;
    (void)rate_valid; (void)pkt_type; (void)mcs; (void)bw; (void)sgi;
}

int yudi_awdl_hw_dp_peer_kickout_hook(const uint8_t peer_mac[6])
{
    (void)peer_mac;
    return 0;
}

#endif /* CONFIG_ATH11K_PCI || YUDI_AWDL_FULL_PROTO */
