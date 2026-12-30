/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* WCN6855 / QCA6490 software AWDL radio ABI for yudi.
 *
 * Uses only public Linux ath11k mac80211 ops already compiled into
 * YudiAth11k: remain_on_channel, cancel_remain_on_channel, and .tx.
 * Does not program SM8750/WCN7860 registers and does not claim a measured
 * AirDrop transfer rate. Missing radio state returns an error. */
#include "lx_pci.h"
#include "nw_mac80211.h"
#include <net/mac80211.h>
#include <linux/ieee80211.h>
#include "YudiAwdlAbi.h"
#include "YudiAwdlFrame.h"
#include <errno.h>
#include <string.h>

struct ieee80211_vif *nw_wifi_sta_vif(void);
void yudi_awdl_roc_ready(void);
void yudi_awdl_roc_expired(void);
int yudi_awdl_rx_frame(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz);

static struct nw_wifi_awdl_events g_ev;
static struct nw_wifi_awdl_status g_st;
static uint16_t g_chanseq[16];
static size_t g_chanseq_n;
static uint8_t g_tlvs[512];
static size_t g_tlv_len;
static volatile int g_roc_ready;
static uint32_t g_roc_freq;

static uint32_t chanseq_freq(void)
{
    if (g_chanseq_n) {
        return g_chanseq[0];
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

static int start_roc(uint32_t mhz)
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
    g_roc_ready = 0;
    g_roc_freq = mhz;
    return ops->remain_on_channel(hw, vif, chan, 50, IEEE80211_ROC_TYPE_NORMAL);
}

void nw_wifi_awdl_set_events(const struct nw_wifi_awdl_events *ev)
{
    if (ev) {
        g_ev = *ev;
    } else {
        memset(&g_ev, 0, sizeof g_ev);
    }
}

int nw_wifi_awdl_configure(int enable, uint32_t oper_mode, const uint8_t *mac_override)
{
    g_st.oper_mode = oper_mode;
    if (!enable) {
        struct ieee80211_hw *hw = nw_wifi_hw();
        const struct ieee80211_ops *ops = nw_wifi_ops();
        struct ieee80211_vif *vif = nw_wifi_sta_vif();
        if (hw && ops && vif && ops->cancel_remain_on_channel) {
            (void)ops->cancel_remain_on_channel(hw, vif);
        }
        g_st.enabled = 0;
        g_st.sync_enabled = 0;
        g_roc_ready = 0;
        if (g_ev.state_changed) {
            g_ev.state_changed(&g_st);
        }
        if (g_ev.bt_coex_changed) {
            g_ev.bt_coex_changed(0);
        }
        return 0;
    }
    if (mac_override) {
        memcpy(g_st.self_mac, mac_override, 6);
    }
    g_st.enabled = 1;
    g_st.sync_enabled = 1;
    g_st.current_freq_mhz = chanseq_freq();
    g_st.ch6_active = g_st.current_freq_mhz == YUDI_AWDL_SOCIAL_CH6;
    if (g_ev.state_changed) {
        g_ev.state_changed(&g_st);
    }
    if (g_ev.bt_coex_changed) {
        g_ev.bt_coex_changed(g_st.ch6_active);
    }
    return start_roc(g_st.current_freq_mhz);
}

int nw_wifi_awdl_set_chanseq(const uint16_t *freqs_mhz, size_t count)
{
    if (count > 16u || (count && !freqs_mhz)) {
        return -EINVAL;
    }
    g_chanseq_n = count;
    memset(g_chanseq, 0, sizeof g_chanseq);
    memset(g_st.chanseq, 0, sizeof g_st.chanseq);
    for (size_t i = 0; i < count; i++) {
        g_chanseq[i] = freqs_mhz[i];
        g_st.chanseq[i] = (uint8_t)(freqs_mhz[i] > 5000u ? 36u : 6u);
    }
    return 0;
}

void nw_wifi_awdl_status_get(struct nw_wifi_awdl_status *out)
{
    if (out) {
        *out = g_st;
    }
}

void nw_wifi_awdl_sleep_quiesce(void)
{
    (void)nw_wifi_awdl_configure(0, 0, 0);
}

int nw_wifi_awdl_set_service_tlvs(const uint8_t *tlvs, size_t len)
{
    if (len > sizeof g_tlvs || (len && !tlvs)) {
        return -EINVAL;
    }
    g_tlv_len = len;
    if (len) {
        memcpy(g_tlvs, tlvs, len);
    }
    return 0;
}

static int tx_dot11(const uint8_t *frame, size_t len)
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
    if (!g_st.enabled) {
        return -ENETDOWN;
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

int nw_wifi_awdl_tx_action(const uint8_t *dst_mac, uint32_t freq_mhz, const uint8_t *action_body, size_t len)
{
    uint8_t frame[24 + 512];
    if (!dst_mac || !action_body || len == 0u || len > 512u) {
        return -EINVAL;
    }
    if (!g_st.enabled) {
        return -ENETDOWN;
    }
    if (freq_mhz && freq_mhz != g_roc_freq) {
        int rc = start_roc(freq_mhz);
        if (rc) {
            return rc;
        }
    }
    memset(frame, 0, 24);
    frame[0] = 0xd0; /* action */
    memcpy(frame + 4, dst_mac, 6);
    memcpy(frame + 10, g_st.self_mac, 6);
    memcpy(frame + 16, yudi_awdl_bssid, 6);
    memcpy(frame + 24, action_body, len);
    g_st.tx_mif++;
    return tx_dot11(frame, 24u + len);
}

int nw_wifi_awdl_tx(const uint8_t *eth, size_t len)
{
    uint8_t frame[32 + 1600];
    if (!eth || len < 14u || len > 1514u) {
        return -EINVAL;
    }
    if (!g_st.enabled) {
        return -ENETDOWN;
    }
    /* 802.11 data, ToDS=0 FromDS=0, AWDL BSSID. Payload is the Ethernet payload. */
    memset(frame, 0, 24);
    frame[0] = 0x08;
    memcpy(frame + 4, eth, 6);
    memcpy(frame + 10, g_st.self_mac, 6);
    memcpy(frame + 16, yudi_awdl_bssid, 6);
    frame[24] = 0xaa;
    frame[25] = 0xaa;
    frame[26] = 0x03;
    frame[27] = 0x00;
    frame[28] = 0x00;
    frame[29] = 0x00;
    frame[30] = eth[12];
    frame[31] = eth[13];
    memcpy(frame + 32, eth + 14, len - 14u);
    g_st.tx_data++;
    return tx_dot11(frame, 32u + (len - 14u));
}

void yudi_awdl_roc_ready(void)
{
    g_roc_ready = 1;
}

void yudi_awdl_roc_expired(void)
{
    g_roc_ready = 0;
    if (g_st.enabled) {
        (void)start_roc(chanseq_freq());
    }
}

int yudi_awdl_rx_frame(const uint8_t *dot11, size_t len, int8_t rssi, uint32_t freq_mhz)
{
    if (!g_st.enabled || !dot11 || len < 24u) {
        return 0;
    }
    if (yudi_awdl_is_action(dot11, len)) {
        struct nw_wifi_awdl_action_meta meta;
        memset(&meta, 0, sizeof meta);
        memcpy(meta.dst_mac, dot11 + 4, 6);
        memcpy(meta.src_mac, dot11 + 10, 6);
        memcpy(meta.bssid, dot11 + 16, 6);
        meta.rssi_dbm = rssi;
        meta.freq_mhz = freq_mhz ? freq_mhz : g_st.current_freq_mhz;
        g_st.rx_mif++;
        if (g_ev.action_rx) {
            g_ev.action_rx(&meta, dot11 + 24, len - 24u);
        }
        return 1;
    }
    const uint16_t fc = (uint16_t)(dot11[0] | ((uint16_t)dot11[1] << 8));
    if ((fc & 0x000cu) == 0x0008u && len >= 32u && memcmp(dot11 + 16, yudi_awdl_bssid, 6) == 0) {
        uint8_t eth[1600];
        size_t payload = len - 32u;
        if (payload + 14u > sizeof eth) {
            g_st.rx_dropped++;
            return 1;
        }
        memcpy(eth, dot11 + 4, 6);
        memcpy(eth + 6, dot11 + 10, 6);
        eth[12] = dot11[30];
        eth[13] = dot11[31];
        memcpy(eth + 14, dot11 + 32, payload);
        g_st.rx_data++;
        if (g_ev.rx) {
            g_ev.rx(eth, payload + 14u);
        }
        return 1;
    }
    return 0;
}

int nw_awdl_diag_rxcfg(void)
{
    return g_st.enabled ? 1 : 0;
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
