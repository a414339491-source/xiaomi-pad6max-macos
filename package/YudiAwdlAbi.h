/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* AWDL ABI used by WifiAwdl.cpp. The pinned UniXNU-sheng Ath12kWifi 61c3fac
 * nw_abi.h has no AWDL section; this header supplies the same plain-C types
 * published by later Ath12kWifi / UniXNU-sheng software AWDL. */
#ifndef YUDI_AWDL_ABI_H
#define YUDI_AWDL_ABI_H
#include <stddef.h>
#include <stdint.h>

#ifndef NW_PHY_11AC
enum { NW_PHY_NONE = 0, NW_PHY_11A = 1, NW_PHY_11B = 2, NW_PHY_11G = 3, NW_PHY_11N = 4, NW_PHY_11AC = 5, NW_PHY_11AX = 6, NW_PHY_11BE = 7 };
#endif
#ifndef NW_BW_20
enum { NW_BW_UNKNOWN = 0, NW_BW_20 = 1, NW_BW_40 = 2, NW_BW_80 = 3, NW_BW_160 = 4, NW_BW_320 = 5 };
#endif

#ifndef YUDI_NW_WIFI_COUNTRY_GET
#define YUDI_NW_WIFI_COUNTRY_GET
/* Pin Ath12kWifi 61c3fac has no firmware country getter. Scan IEs still supply
 * the alpha2 when a beacon carries one; otherwise callers see XX. */
#ifdef __cplusplus
extern "C"
#endif
void nw_wifi_country_get(char cc[3]);
#endif

#ifndef NW_WIFI_AWDL_MAX_PEERS
#define NW_WIFI_AWDL_MAX_PEERS 16
struct nw_wifi_awdl_peer_info {
    uint8_t mac[6];
    int8_t rssi_dbm;
    uint8_t version;
    uint8_t devclass;
    uint8_t pad;
    uint16_t aw_seq;
    uint32_t last_freq_mhz;
    uint32_t age_ms;
    uint32_t metric;
};
struct nw_wifi_awdl_status {
    uint8_t enabled;
    uint8_t sync_enabled;
    uint8_t is_master;
    uint8_t ch6_active;
    uint32_t oper_mode;
    uint32_t current_freq_mhz;
    uint8_t self_mac[6];
    uint8_t master_mac[6];
    uint8_t sync_mac[6];
    uint8_t peer_count;
    uint8_t escalated;
    uint16_t dist_to_master;
    uint32_t self_metric;
    uint32_t master_metric;
    uint32_t master_counter;
    uint32_t tx_psf, tx_mif, rx_psf, rx_mif;
    uint32_t tx_data, rx_data, rx_dropped;
    uint8_t chanseq[16];
    struct nw_wifi_awdl_peer_info peers[NW_WIFI_AWDL_MAX_PEERS];
};
struct nw_wifi_awdl_action_meta {
    uint8_t src_mac[6];
    uint8_t dst_mac[6];
    uint8_t bssid[6];
    int8_t rssi_dbm;
    uint8_t subtype;
    uint32_t freq_mhz;
    uint64_t rx_ts_us;
};
struct nw_wifi_awdl_events {
    void (*rx)(const uint8_t *eth, size_t len);
    void (*state_changed)(const struct nw_wifi_awdl_status *status);
    void (*bt_coex_changed)(int ch6_active);
    void (*action_rx)(const struct nw_wifi_awdl_action_meta *meta, const uint8_t *action_body, size_t len);
};
#ifdef __cplusplus
extern "C" {
#endif
void nw_wifi_awdl_set_events(const struct nw_wifi_awdl_events *ev);
int nw_wifi_awdl_configure(int enable, uint32_t oper_mode, const uint8_t *mac_override);
int nw_wifi_awdl_tx(const uint8_t *eth, size_t len);
void nw_wifi_awdl_status_get(struct nw_wifi_awdl_status *out);
int nw_wifi_awdl_set_chanseq(const uint16_t *freqs_mhz, size_t count);
void nw_wifi_awdl_sleep_quiesce(void);
int nw_wifi_awdl_tx_action(const uint8_t *dst_mac, uint32_t freq_mhz, const uint8_t *action_body, size_t len);
int nw_wifi_awdl_set_service_tlvs(const uint8_t *tlvs, size_t len);
#ifdef __cplusplus
}
#endif
#endif /* NW_WIFI_AWDL_MAX_PEERS */

#endif
