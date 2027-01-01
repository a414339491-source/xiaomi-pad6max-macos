/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* AWDL ABI used by WifiAwdl.cpp. The pinned UniXNU-sheng Ath12kWifi 61c3fac
 * nw_abi.h has no AWDL section; this header supplies the same plain-C types
 * published by later Ath12kWifi / UniXNU-sheng software AWDL. */
#ifndef YUDI_AWDL_ABI_H
#define YUDI_AWDL_ABI_H
#include <stddef.h>
#include <stdint.h>

#ifndef NW_WIFI_AWDL_MAX_PEERS
enum { NW_PHY_NONE = 0, NW_PHY_11A = 1, NW_PHY_11B = 2, NW_PHY_11G = 3, NW_PHY_11N = 4, NW_PHY_11AC = 5, NW_PHY_11AX = 6, NW_PHY_11BE = 7 };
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

#ifndef YUDI_NW_WIFI_AWDL_EXT_ABI
#define YUDI_NW_WIFI_AWDL_EXT_ABI
struct yudi_awdl_iov {
    const void *base;
    size_t len;
};
struct yudi_awdl_hw_dp_ops {
    int (*sync_vdev)(void *hw_ctx, const uint8_t self_mac[6], uint32_t freq_mhz, uint8_t bw_mhz);
    int (*ensure_peer)(void *hw_ctx, const uint8_t peer_mac[6], int is_vht80, uint8_t max_nss);
    int (*reset_peer)(void *hw_ctx, const uint8_t peer_mac[6]);
    int (*setup_rx_ba)(void *hw_ctx, const uint8_t peer_mac[6], uint8_t tid, uint16_t win_sz, uint16_t ssn);
    int (*tx_data)(void *hw_ctx, const uint8_t *dot11_qos_frame, size_t frame_len, uint8_t tid, int raw_encap);
    int (*tx_mgmt)(void *hw_ctx, const uint8_t *dot11_mgmt_frame, size_t frame_len, int no_ack);
    void (*teardown)(void *hw_ctx);
};
#ifdef __cplusplus
extern "C" {
#endif
int nw_wifi_awdl_tx_iov(const struct yudi_awdl_iov *iov, size_t iov_cnt, size_t total_len);
void nw_wifi_awdl_set_rx_flush(void (*flush_fn)(void));
typedef void (*nw_wifi_awdl_rx_csum_fn)(const uint8_t *eth, size_t len, int hw_csum_ok);
void nw_wifi_awdl_set_rx_csum_hook(nw_wifi_awdl_rx_csum_fn fn);
uint32_t nw_wifi_awdl_next_wait_us(uint32_t default_us);
int nw_wifi_awdl_diag_text(char *out, size_t cap);
int nw_wifi_awdl_rxcfg(int set, int val);

/* Internal libYudiAth11k.a HWDP bridge symbols (namespaced by llvm-objcopy). */
void yudi_awdl_register_hw_dp(const struct yudi_awdl_hw_dp_ops *ops, void *hw_ctx);
int yudi_awdl_is_hwdp_vdev(uint32_t vdev_id);
void yudi_awdl_hw_dp_tx_compl_hook(int status_code);
void yudi_awdl_hw_dp_bmiss_hook(void);
int yudi_awdl_hwdp_busy(void);
#ifdef __cplusplus
}
#endif
#endif /* YUDI_NW_WIFI_AWDL_EXT_ABI */

#endif
