/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Xiaomi Pad 6 Max 14 (yudi / SM8475) WCN6855 Bluetooth policy.
 * Host-tested by tests/test_yudi_bluetooth_full.py. Shared by the kernel
 * QcaBluetooth bring-up path and the firmware loader. No fake HCI replies.
 */
#ifndef YUDI_BLUETOOTH_POLICY_H
#define YUDI_BLUETOOTH_POLICY_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define YUDI_BT_UART_BASE 0x00894000ULL
#define YUDI_BT_UART_SIZE 0x4000u
#define YUDI_BT_UART_SPI 587u
#define YUDI_BT_UART_INTID 619u
#define YUDI_BT_TLMM_INTID 240u
#define YUDI_BT_QUP2_SID 0x483u
#define YUDI_BT_GPIO_CTS 76u
#define YUDI_BT_GPIO_RTS 77u
#define YUDI_BT_GPIO_TX 78u
#define YUDI_BT_GPIO_RX 79u
#define YUDI_BT_GPIO_WLAN_EN 80u
#define YUDI_BT_GPIO_BT_EN 81u
#define YUDI_BT_GPIO_SW_CTRL 82u
#define YUDI_BT_GPIO_XO 204u
#define YUDI_BT_GCC_QUP2_VOTE 0x62010u
#define YUDI_BT_GCC_GPLL0 0x62018u
#define YUDI_BT_GCC_SE5_HALT 0x2e610u
#define YUDI_BT_GCC_SE5_RCG 0x2e618u
#define YUDI_BT_OPER_BAUD 3200000u
#define YUDI_BT_INIT_BAUD 115200u
#define YUDI_BT_QCA_OUI0 0x00u
#define YUDI_BT_QCA_OUI1 0x03u
#define YUDI_BT_QCA_OUI2 0x7fu
#define YUDI_BT_HSP_GF_SOC_ID 0x1200u
#define YUDI_BT_HSP_GF_SOC_MASK 0x0000ff00u

#define YUDI_BT_H4_CMD 1u
#define YUDI_BT_H4_ACL 2u
#define YUDI_BT_H4_SCO 3u
#define YUDI_BT_H4_EVT 4u
#define YUDI_BT_H4_ISO 5u
#define YUDI_BT_IBS_SLEEP 0xfeu
#define YUDI_BT_IBS_WAKE 0xfdu
#define YUDI_BT_IBS_WAKE_ACK 0xfcu

#define YUDI_BT_TLV_TYPE_PATCH 1u
#define YUDI_BT_TLV_TYPE_NVM 2u

enum yudi_bt_ibs_state {
    YUDI_BT_IBS_ASLEEP = 0,
    YUDI_BT_IBS_WAKING = 1,
    YUDI_BT_IBS_AWAKE = 2
};

struct yudi_bt_h4_parser {
    uint8_t type;
    uint8_t header[4];
    unsigned have;
    unsigned need;
    unsigned body;
    unsigned malformed;
    unsigned packets;
};

struct yudi_bt_ibs {
    unsigned tx_state;
    bool rx_awake;
    bool clock_on;
    unsigned wake_ind;
    unsigned wake_ack;
    unsigned sleep_ind;
    unsigned wake_retries;
};

struct yudi_bt_acl_credits {
    uint16_t acl_mtu;
    uint16_t sco_mtu;
    uint16_t acl_total;
    uint16_t sco_total;
    uint16_t acl_avail;
    uint16_t sco_avail;
    uint32_t acl_tx;
    uint32_t acl_completed;
    uint32_t rejected;
};

static inline bool yudi_bt_hex_digit(char c)
{
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
}

static inline bool yudi_bt_firmware_name(const char *name)
{
    if (!name || strncmp(name, "qca/", 4))
        return false;
    name += 4;
    size_t nlen = strlen(name);
    if (nlen == 12 && !strncmp(name, "hpbtfw", 6) && yudi_bt_hex_digit(name[6]) &&
        yudi_bt_hex_digit(name[7]) && !strcmp(name + 8, ".tlv"))
        return true;
    if (nlen == 15 && !strncmp(name, "wcnhpbtfw", 9) && yudi_bt_hex_digit(name[9]) &&
        yudi_bt_hex_digit(name[10]) && !strcmp(name + 11, ".tlv"))
        return true;
    const char *nv = NULL;
    if (!strncmp(name, "wcnhpnv", 7) && nlen >= 13 && yudi_bt_hex_digit(name[7]) &&
        yudi_bt_hex_digit(name[8]))
        nv = name + 9;
    else if (!strncmp(name, "hpnv", 4) && nlen >= 10 && yudi_bt_hex_digit(name[4]) &&
             yudi_bt_hex_digit(name[5]))
        nv = name + 6;
    if (!nv)
        return false;
    if (nv[0] == 'g')
        nv++;
    if (!strcmp(nv, ".bin"))
        return true;
    if (nv[0] != '.')
        return false;
    if (nv[1] == 'b') {
        size_t elen = strlen(nv + 2);
        if (elen < 2 || elen > 4)
            return false;
        for (size_t i = 2; nv[i]; i++)
            if (!yudi_bt_hex_digit(nv[i]))
                return false;
        return true;
    }
    size_t elen = strlen(nv + 1);
    if (elen < 2 || elen > 4)
        return false;
    for (size_t i = 1; nv[i]; i++)
        if (!yudi_bt_hex_digit(nv[i]))
            return false;
    return true;
}

static inline bool yudi_bt_baud_supported(uint32_t baud)
{
    return baud == 115200u || baud == 3000000u || baud == 3200000u || baud == 4000000u;
}

static inline bool yudi_bt_rcg_mn(uint32_t baud, uint32_t *m, uint32_t *n, uint32_t *hz)
{
    if (!m || !n || !hz)
        return false;
    switch (baud) {
    case 115200:
        *m = 384;
        *n = 15625;
        *hz = 7372800;
        return true;
    case 3000000:
        *m = 4;
        *n = 25;
        *hz = 48000000;
        return true;
    case 3200000:
        *m = 64;
        *n = 375;
        *hz = 51200000;
        return true;
    case 4000000:
        *m = 16;
        *n = 75;
        *hz = 64000000;
        return true;
    default:
        return false;
    }
}

static inline bool yudi_bt_bdaddr_valid(const uint8_t addr[6])
{
    if (!addr)
        return false;
    unsigned sum = 0;
    for (unsigned i = 0; i < 6; i++)
        sum |= addr[i];
    if (!sum)
        return false;
    if (addr[0] == 0xff && addr[1] == 0xff && addr[2] == 0xff &&
        addr[3] == 0xff && addr[4] == 0xff && addr[5] == 0xff)
        return false;
    if (addr[0] & 1u)
        return false;
    if (addr[0] == YUDI_BT_QCA_OUI0 && addr[1] == YUDI_BT_QCA_OUI1 &&
        addr[2] == YUDI_BT_QCA_OUI2)
        return false;
    return true;
}

static inline bool yudi_bt_bdaddr_from_chip_id(const uint8_t *seed, size_t len, uint8_t out[6])
{
    if (!seed || !out || len < 8)
        return false;
    uint64_t hash = 0xcbf29ce484222325ULL;
    static const char domain[] = "unixnu-bluetooth";
    for (unsigned i = 0; i < sizeof(domain) - 1; i++)
        hash = (hash ^ (uint8_t)domain[i]) * 0x100000001b3ULL;
    bool nonzero = false;
    for (size_t i = 0; i < len; i++) {
        nonzero |= seed[i] != 0;
        hash = (hash ^ seed[i]) * 0x100000001b3ULL;
    }
    if (!nonzero)
        return false;
    for (unsigned i = 0; i < 6; i++)
        out[i] = (uint8_t)(hash >> (i * 8));
    out[0] = (uint8_t)((out[0] & 0xfeu) | 0x02u);
    return yudi_bt_bdaddr_valid(out);
}

static inline bool yudi_bt_soc_is_wcn6855(uint32_t product, uint32_t soc, uint16_t rom)
{
    /* Linux btqca rejects a version reply whose soc_id or rom_ver is zero.
     * WCN6855 firmware selection is then driven by rom_ver (hpbtfw%02x /
     * wcnhpbtfw%02x). The HSP GF mask only chooses the "g" NVM variant. */
    return product != 0 && soc != 0 && rom != 0;
}

static inline bool yudi_bt_contains(const char *hay, const char *needle)
{
    size_t nlen, hlen, i;
    if (!hay || !needle)
        return false;
    nlen = strlen(needle);
    hlen = strlen(hay);
    if (!nlen || nlen > hlen)
        return false;
    for (i = 0; i + nlen <= hlen; i++) {
        if (!memcmp(hay + i, needle, nlen))
            return true;
    }
    return false;
}

static inline bool yudi_bt_firmware_matches_rom(const char *firmware, uint16_t rom)
{
    if (!firmware || !rom)
        return false;
    char hp[16], wcn[20];
    unsigned rom8 = rom & 0xffu;
    hp[0] = 'h'; hp[1] = 'p'; hp[2] = 'b'; hp[3] = 't'; hp[4] = 'f'; hp[5] = 'w';
    hp[6] = (char)("0123456789abcdef"[(rom8 >> 4) & 0xf]);
    hp[7] = (char)("0123456789abcdef"[rom8 & 0xf]);
    hp[8] = '.'; hp[9] = 't'; hp[10] = 'l'; hp[11] = 'v'; hp[12] = 0;
    memcpy(wcn, "wcnhpbtfw", 9);
    wcn[9] = hp[6];
    wcn[10] = hp[7];
    memcpy(wcn + 11, ".tlv", 5);
    return yudi_bt_contains(firmware, hp) || yudi_bt_contains(firmware, wcn);
}

static inline int yudi_bt_validate_ready(uint32_t baud, uint32_t product, uint32_t soc,
                                         uint16_t rom, const char *firmware,
                                         const uint8_t addr[6])
{
    if (baud != YUDI_BT_OPER_BAUD)
        return -22; /* EINVAL */
    if (!yudi_bt_soc_is_wcn6855(product, soc, rom))
        return -5; /* EIO */
    /* qbt_linux stores the controller build label from EDL_GET_BUILD_INFO, not
     * the rampatch filename. An empty label means firmware bring-up did not finish. */
    if (!firmware || !firmware[0])
        return -2; /* ENOENT */
    if (!yudi_bt_bdaddr_valid(addr))
        return -22;
    return 0;
}

static inline uint32_t yudi_bt_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* Linux btqca tlv_type_hdr: low 8 bits are the type, upper 24 bits are the payload length. */
static inline bool yudi_bt_tlv_header_ok(const uint8_t *data, size_t size, uint8_t expect_type)
{
    uint32_t type_len, length;
    uint8_t type;
    if (!data || size < 4)
        return false;
    type_len = yudi_bt_le32(data);
    type = (uint8_t)(type_len & 0xffu);
    length = type_len >> 8;
    if (expect_type == YUDI_BT_TLV_TYPE_PATCH) {
        if (type != YUDI_BT_TLV_TYPE_PATCH || size < 28)
            return false;
        return true;
    }
    if (expect_type && type != expect_type)
        return false;
    if (length && (size_t)length + 4u > size)
        return false;
    return true;
}

static inline bool yudi_bt_nvm_ok(const uint8_t *data, size_t size)
{
    uint32_t type_len, length;
    uint8_t type;
    if (!data || size < 4)
        return false;
    type_len = yudi_bt_le32(data);
    type = (uint8_t)(type_len & 0xffu);
    length = type_len >> 8;
    /* Multi-set NVM images wrap the first tag set in an enclosing type-4 header. */
    if (type == 4u) {
        if (size < 8)
            return false;
        data += 4;
        size -= 4;
        type_len = yudi_bt_le32(data);
        type = (uint8_t)(type_len & 0xffu);
        length = type_len >> 8;
    }
    if (type != YUDI_BT_TLV_TYPE_NVM)
        return false;
    if (!length || (size_t)length + 4u > size)
        return false;
    return true;
}

static inline void yudi_bt_h4_reset(struct yudi_bt_h4_parser *p)
{
    if (!p)
        return;
    memset(p, 0, sizeof(*p));
}

static inline int yudi_bt_h4_feed(struct yudi_bt_h4_parser *p, const uint8_t *data, size_t n,
                                  unsigned *complete_out)
{
    if (!p || (!data && n) || !complete_out)
        return -22;
    *complete_out = 0;
    size_t i = 0;
    while (i < n) {
        if (!p->type) {
            uint8_t t = data[i++];
            if (t == YUDI_BT_IBS_SLEEP || t == YUDI_BT_IBS_WAKE || t == YUDI_BT_IBS_WAKE_ACK)
                continue;
            if (t != YUDI_BT_H4_CMD && t != YUDI_BT_H4_ACL && t != YUDI_BT_H4_SCO &&
                t != YUDI_BT_H4_EVT && t != YUDI_BT_H4_ISO) {
                p->malformed++;
                return -71; /* EPROTO */
            }
            p->type = t;
            p->have = 0;
            p->need = (t == YUDI_BT_H4_CMD || t == YUDI_BT_H4_SCO) ? 3u :
                      (t == YUDI_BT_H4_EVT ? 2u : 4u);
            continue;
        }
        if (p->need) {
            p->header[p->have++] = data[i++];
            if (--p->need)
                continue;
            if (p->type == YUDI_BT_H4_CMD || p->type == YUDI_BT_H4_SCO)
                p->body = p->header[2];
            else if (p->type == YUDI_BT_H4_EVT)
                p->body = p->header[1];
            else
                p->body = (unsigned)p->header[2] | ((unsigned)p->header[3] << 8);
            if (p->type == YUDI_BT_H4_ISO)
                p->body &= 0x3fffu;
            if (!p->body) {
                p->packets++;
                (*complete_out)++;
                p->type = 0;
            }
            continue;
        }
        size_t take = n - i;
        if (take > p->body)
            take = p->body;
        i += take;
        p->body -= (unsigned)take;
        if (!p->body) {
            p->packets++;
            (*complete_out)++;
            p->type = 0;
        }
    }
    return 0;
}

static inline void yudi_bt_ibs_reset(struct yudi_bt_ibs *s)
{
    if (!s)
        return;
    memset(s, 0, sizeof(*s));
    s->tx_state = YUDI_BT_IBS_ASLEEP;
    s->clock_on = true;
}

static inline int yudi_bt_ibs_rx(struct yudi_bt_ibs *s, uint8_t b)
{
    if (!s)
        return -22;
    if (b == YUDI_BT_IBS_WAKE) {
        s->clock_on = true;
        s->rx_awake = true;
        s->wake_ack++;
        return 1;
    }
    if (b == YUDI_BT_IBS_WAKE_ACK) {
        if (s->tx_state == YUDI_BT_IBS_WAKING)
            s->tx_state = YUDI_BT_IBS_AWAKE;
        return 1;
    }
    if (b == YUDI_BT_IBS_SLEEP) {
        s->rx_awake = false;
        s->sleep_ind++;
        return 1;
    }
    return 0;
}

static inline int yudi_bt_ibs_tx_need_wake(struct yudi_bt_ibs *s)
{
    if (!s)
        return -22;
    if (s->tx_state == YUDI_BT_IBS_ASLEEP) {
        s->tx_state = YUDI_BT_IBS_WAKING;
        s->wake_ind++;
        s->clock_on = true;
        return 1;
    }
    return 0;
}

static inline int yudi_bt_ibs_idle_sleep(struct yudi_bt_ibs *s)
{
    if (!s)
        return -22;
    if (s->tx_state == YUDI_BT_IBS_AWAKE && !s->rx_awake) {
        s->tx_state = YUDI_BT_IBS_ASLEEP;
        s->sleep_ind++;
        return 1;
    }
    return 0;
}

static inline int yudi_bt_ibs_clock_off(struct yudi_bt_ibs *s, bool wake_armed)
{
    if (!s)
        return -22;
    if (!wake_armed)
        return -16; /* EBUSY: refuse to gate without a real RX wake source */
    if (s->tx_state != YUDI_BT_IBS_ASLEEP || s->rx_awake)
        return -16;
    s->clock_on = false;
    return 0;
}

static inline void yudi_bt_acl_init(struct yudi_bt_acl_credits *c, uint16_t acl_mtu,
                                    uint16_t acl_total, uint16_t sco_mtu, uint16_t sco_total)
{
    if (!c)
        return;
    memset(c, 0, sizeof(*c));
    c->acl_mtu = acl_mtu;
    c->sco_mtu = sco_mtu;
    c->acl_total = acl_total;
    c->sco_total = sco_total;
    c->acl_avail = acl_total;
    c->sco_avail = sco_total;
}

static inline int yudi_bt_acl_tx(struct yudi_bt_acl_credits *c, uint16_t length)
{
    if (!c || !c->acl_mtu || !c->acl_total)
        return -22;
    if (!length || length > c->acl_mtu) {
        c->rejected++;
        return -90; /* EMSGSIZE */
    }
    if (!c->acl_avail) {
        c->rejected++;
        return -105; /* ENOBUFS */
    }
    c->acl_avail--;
    c->acl_tx++;
    return 0;
}

static inline int yudi_bt_acl_completed(struct yudi_bt_acl_credits *c, uint16_t handles_done)
{
    if (!c)
        return -22;
    if ((uint32_t)c->acl_avail + handles_done > c->acl_total)
        return -71;
    c->acl_avail = (uint16_t)(c->acl_avail + handles_done);
    c->acl_completed += handles_done;
    return 0;
}

static inline int yudi_bt_sco_tx(struct yudi_bt_acl_credits *c, uint8_t length)
{
    if (!c || !c->sco_mtu)
        return -95; /* EOPNOTSUPP: controller reported no SCO buffers */
    if (!length || length > c->sco_mtu) {
        c->rejected++;
        return -90;
    }
    if (!c->sco_avail) {
        c->rejected++;
        return -105;
    }
    c->sco_avail--;
    return 0;
}

/* --- Wideband Speech (HFP mSBC #776) H4 TX/RX compatibility shim --- */
#define YUDI_BT_NO_HANDLE 0xffffu

typedef void (*yudi_bt_emit_fn)(void *ctx, const uint8_t *data, size_t len);
typedef size_t (*yudi_bt_rx_emit_fn)(void *ctx, const uint8_t *data, size_t len);

struct yudi_bt_wbs_shim {
    uint16_t wbs_handle;
    uint8_t  pending_enhanced_setup;
    uint8_t  pending_enhanced_accept;
    uint8_t  tx_type;
    uint8_t  tx_hdr[4];
    uint16_t tx_have;
    uint16_t tx_need;
    uint16_t tx_body;
    uint8_t  tx_cmd[260];
    uint8_t  rx_type;
    uint8_t  rx_hdr[7];
    uint16_t rx_have;
    uint16_t rx_need;
    uint16_t rx_body;
    uint8_t  rx_pending[32];
    uint8_t  rx_pending_off;
    uint8_t  rx_pending_len;
};

static inline void yudi_bt_wbs_reset(struct yudi_bt_wbs_shim *s)
{
    if (!s)
        return;
    memset(s, 0, sizeof(*s));
    s->wbs_handle = YUDI_BT_NO_HANDLE;
}

static inline void yudi_bt_wbs_reset_tx_session(struct yudi_bt_wbs_shim *s)
{
    if (!s)
        return;
    s->wbs_handle = YUDI_BT_NO_HANDLE;
    s->pending_enhanced_setup = 0u;
    s->pending_enhanced_accept = 0u;
    s->tx_type = 0u;
    s->tx_have = 0u;
    s->tx_need = 0u;
    s->tx_body = 0u;
    s->rx_pending_off = 0u;
    s->rx_pending_len = 0u;
}

static inline bool yudi_bt_wbs_has_pending_host(const struct yudi_bt_wbs_shim *s)
{
    return s && s->rx_pending_off < s->rx_pending_len;
}

static inline bool yudi_bt_wbs_flush_pending(struct yudi_bt_wbs_shim *s,
                                             yudi_bt_rx_emit_fn rx_emit, void *ctx)
{
    if (!s)
        return true;
    while (s->rx_pending_off < s->rx_pending_len) {
        const size_t rem = (size_t)(s->rx_pending_len - s->rx_pending_off);
        const size_t took = rx_emit ? rx_emit(ctx, s->rx_pending + s->rx_pending_off, rem) : rem;
        if (took == 0u)
            return false;
        const size_t adv = (took < rem) ? took : rem;
        s->rx_pending_off = (uint8_t)(s->rx_pending_off + adv);
        if (s->rx_pending_off == s->rx_pending_len) {
            s->rx_pending_off = 0u;
            s->rx_pending_len = 0u;
            return true;
        }
        if (adv < rem)
            return false;
    }
    return true;
}

static inline void yudi_bt_wbs_emit_host_buffered(struct yudi_bt_wbs_shim *s,
                                                  const uint8_t *buf, size_t n,
                                                  yudi_bt_rx_emit_fn rx_emit, void *ctx)
{
    if (!s || !buf || !n)
        return;
    size_t start = 0u;
    if (yudi_bt_wbs_flush_pending(s, rx_emit, ctx)) {
        const size_t took = rx_emit ? rx_emit(ctx, buf, n) : n;
        start = (took < n) ? took : n;
        if (start == n)
            return;
    }
    const size_t rem = n - start;
    if (s->rx_pending_off > 0u) {
        const size_t keep = (size_t)(s->rx_pending_len - s->rx_pending_off);
        if (keep > 0u)
            memmove(s->rx_pending, s->rx_pending + s->rx_pending_off, keep);
        s->rx_pending_off = 0u;
        s->rx_pending_len = (uint8_t)keep;
    }
    const size_t cap = sizeof(s->rx_pending) - (size_t)s->rx_pending_len;
    const size_t copy = (rem < cap) ? rem : cap;
    if (copy > 0u) {
        memcpy(s->rx_pending + s->rx_pending_len, buf + start, copy);
        s->rx_pending_len = (uint8_t)(s->rx_pending_len + copy);
    }
}

static inline void yudi_bt_wbs_set_wideband(struct yudi_bt_wbs_shim *s, bool enable,
                                            const uint8_t handle_le[2])
{
    if (!s || !handle_le)
        return;
    const uint16_t handle = (uint16_t)handle_le[0] | ((uint16_t)(handle_le[1] & 0x0fu) << 8);
    if (enable)
        s->wbs_handle = handle;
    else if (s->wbs_handle == handle)
        s->wbs_handle = YUDI_BT_NO_HANDLE;
}

static inline void yudi_bt_wbs_handle_tx_cmd(struct yudi_bt_wbs_shim *s,
                                             yudi_bt_emit_fn emit_ctrl,
                                             yudi_bt_rx_emit_fn emit_host, void *ctx)
{
    const uint8_t *cmd = s->tx_cmd;
    const uint16_t op = (uint16_t)cmd[1] | ((uint16_t)cmd[2] << 8);
    const uint8_t plen = cmd[3];
    const uint8_t *p = cmd + 4u;

    if (op == 0x0c03u) {
        s->wbs_handle = YUDI_BT_NO_HANDLE;
        s->pending_enhanced_setup = 0u;
        s->pending_enhanced_accept = 0u;
        if (emit_ctrl)
            emit_ctrl(ctx, cmd, 4u + (size_t)plen);
        return;
    }

    if (op == 0xfdd0u) {
        if (plen == 5u && p[0] == 0x07u && p[1] == 0x04u) {
            yudi_bt_wbs_set_wideband(s, p[2] != 0u, p + 3u);
            const uint8_t ev[9] = {0x04u, 0x0eu, 0x06u, 0x01u, 0xd0u, 0xfdu, 0x00u, 0x07u, 0x04u};
            yudi_bt_wbs_emit_host_buffered(s, ev, sizeof(ev), emit_host, ctx);
        } else {
            const uint8_t ev[9] = {
                0x04u, 0x0eu, 0x06u, 0x01u, 0xd0u, 0xfdu, 0x01u,
                (uint8_t)((plen >= 1u) ? p[0] : 0x00u),
                (uint8_t)((plen >= 2u) ? p[1] : 0x00u),
            };
            yudi_bt_wbs_emit_host_buffered(s, ev, sizeof(ev), emit_host, ctx);
        }
        return;
    }

    if (op == 0xfd02u) {
        if (plen == 5u) {
            yudi_bt_wbs_set_wideband(s, p[0] != 0u, p + 3u);
            const uint8_t ev[7] = {0x04u, 0x0eu, 0x04u, 0x01u, 0x02u, 0xfdu, 0x00u};
            yudi_bt_wbs_emit_host_buffered(s, ev, sizeof(ev), emit_host, ctx);
        } else {
            const uint8_t ev[9] = {
                0x04u, 0x0eu, 0x06u, 0x01u, 0x02u, 0xfdu, 0x01u,
                (uint8_t)((plen >= 1u) ? p[0] : 0x00u),
                (uint8_t)((plen >= 2u) ? p[1] : 0x00u),
            };
            yudi_bt_wbs_emit_host_buffered(s, ev, sizeof(ev), emit_host, ctx);
        }
        return;
    }

    if (op == 0xfc7eu) {
        const uint8_t ev[7] = {
            0x04u, 0x0eu, 0x04u, 0x01u, 0x7eu, 0xfcu,
            (uint8_t)((plen >= 1u) ? 0x00u : 0x12u),
        };
        yudi_bt_wbs_emit_host_buffered(s, ev, sizeof(ev), emit_host, ctx);
        return;
    }

    if (op == 0x0428u || op == 0x0429u) {
        const bool accept = (op == 0x0429u);
        const size_t link = accept ? 6u : 2u;
        if ((size_t)plen == link + 15u) {
            const uint8_t *f = p + link;
            const uint16_t handle = (uint16_t)p[0] | ((uint16_t)(p[1] & 0x0fu) << 8);
            uint8_t air = 0u, host_fmt = 0u;
            uint16_t host_bps = 0u;
            bool translate = true;
            switch (f[10] & 0x03u) {
            case 0x00u:
                if (accept ? (s->wbs_handle != YUDI_BT_NO_HANDLE) : (s->wbs_handle == handle)) {
                    air = 0x05u; host_fmt = 0x04u; host_bps = 32000u;
                } else {
                    air = 0x02u; host_fmt = 0x04u; host_bps = 16000u;
                }
                break;
            case 0x03u:
                if (!accept && s->wbs_handle == handle) {
                    air = 0x05u; host_fmt = 0x04u; host_bps = 32000u;
                } else {
                    air = 0x03u; host_fmt = 0x03u; host_bps = 8000u;
                }
                break;
            default:
                translate = false;
                break;
            }
            if (translate) {
                uint8_t enh[4u + 6u + 57u];
                const size_t enh_plen = link + 57u;
                memset(enh, 0, sizeof(enh));
                enh[0] = 0x01u;
                enh[1] = accept ? 0x3eu : 0x3du;
                enh[2] = 0x04u;
                enh[3] = (uint8_t)enh_plen;
                memcpy(enh + 4u, p, link);
                uint8_t *e = enh + 4u + link;
                memcpy(e, f, 8u);
                e[8]  = air;
                e[13] = air;
                e[18] = 60u;
                e[20] = 60u;
                e[22] = (uint8_t)(host_bps & 0xffu);
                e[23] = (uint8_t)(host_bps >> 8);
                e[26] = (uint8_t)(host_bps & 0xffu);
                e[27] = (uint8_t)(host_bps >> 8);
                e[30] = host_fmt;
                e[35] = host_fmt;
                e[40] = 16u;
                e[42] = 16u;
                e[44] = 2u;
                e[45] = 2u;
                e[52] = f[8];
                e[53] = f[9];
                e[54] = f[13];
                e[55] = f[14];
                e[56] = f[12];
                if (accept) {
                    if (s->pending_enhanced_accept < 255u)
                        s->pending_enhanced_accept++;
                } else {
                    if (s->pending_enhanced_setup < 255u)
                        s->pending_enhanced_setup++;
                }
                if (emit_ctrl)
                    emit_ctrl(ctx, enh, 4u + enh_plen);
                return;
            }
        }
    }

    if (emit_ctrl)
        emit_ctrl(ctx, cmd, 4u + (size_t)plen);
}

static inline void yudi_bt_wbs_tx_feed(struct yudi_bt_wbs_shim *s, const uint8_t *data, size_t len,
                                       yudi_bt_emit_fn emit_ctrl, yudi_bt_rx_emit_fn emit_host, void *ctx)
{
    if (!s || (!data && len))
        return;
    size_t i = 0u;
    while (i < len) {
        if (!s->tx_type) {
            const uint8_t t = data[i++];
            if (t == YUDI_BT_H4_CMD) {
                s->tx_type = t;
                s->tx_cmd[0] = t;
                s->tx_have = 1u;
                s->tx_need = 3u;
                s->tx_body = 0u;
            } else if (t == YUDI_BT_H4_ACL || t == YUDI_BT_H4_SCO ||
                       t == YUDI_BT_H4_EVT || t == YUDI_BT_H4_ISO) {
                s->tx_type = t;
                s->tx_have = 0u;
                s->tx_need = (t == YUDI_BT_H4_SCO) ? 3u : (t == YUDI_BT_H4_EVT ? 2u : 4u);
                s->tx_body = 0u;
                if (emit_ctrl)
                    emit_ctrl(ctx, &t, 1u);
            } else {
                if (emit_ctrl)
                    emit_ctrl(ctx, &t, 1u);
            }
            continue;
        }

        if (s->tx_type == YUDI_BT_H4_CMD) {
            if (s->tx_need) {
                s->tx_cmd[s->tx_have++] = data[i++];
                if (--s->tx_need == 0u) {
                    s->tx_body = s->tx_cmd[3];
                    if (s->tx_body == 0u) {
                        yudi_bt_wbs_handle_tx_cmd(s, emit_ctrl, emit_host, ctx);
                        s->tx_type = 0u;
                        s->tx_have = 0u;
                    }
                }
            } else {
                size_t take = len - i;
                if (take > s->tx_body)
                    take = s->tx_body;
                memcpy(s->tx_cmd + s->tx_have, data + i, take);
                s->tx_have = (uint16_t)(s->tx_have + take);
                s->tx_body = (uint16_t)(s->tx_body - take);
                i += take;
                if (s->tx_body == 0u) {
                    yudi_bt_wbs_handle_tx_cmd(s, emit_ctrl, emit_host, ctx);
                    s->tx_type = 0u;
                    s->tx_have = 0u;
                }
            }
            continue;
        }

        if (s->tx_need) {
            const uint8_t b = data[i++];
            s->tx_hdr[s->tx_have++] = b;
            if (emit_ctrl)
                emit_ctrl(ctx, &b, 1u);
            if (--s->tx_need == 0u) {
                if (s->tx_type == YUDI_BT_H4_SCO)
                    s->tx_body = s->tx_hdr[2];
                else if (s->tx_type == YUDI_BT_H4_EVT)
                    s->tx_body = s->tx_hdr[1];
                else {
                    s->tx_body = (uint16_t)s->tx_hdr[2] | ((uint16_t)s->tx_hdr[3] << 8);
                    if (s->tx_type == YUDI_BT_H4_ISO)
                        s->tx_body &= 0x3fffu;
                }
                if (s->tx_body == 0u) {
                    s->tx_type = 0u;
                    s->tx_have = 0u;
                }
            }
        } else {
            size_t take = len - i;
            if (take > s->tx_body)
                take = s->tx_body;
            if (emit_ctrl && take)
                emit_ctrl(ctx, data + i, take);
            i += take;
            s->tx_body = (uint16_t)(s->tx_body - take);
            if (s->tx_body == 0u) {
                s->tx_type = 0u;
                s->tx_have = 0u;
            }
        }
    }
}

static inline void yudi_bt_wbs_flush_rx_evt_hdr(struct yudi_bt_wbs_shim *s,
                                                yudi_bt_rx_emit_fn emit_host, void *ctx)
{
    const uint8_t evt = s->rx_hdr[1];
    const uint16_t total = (uint16_t)(3u + s->rx_hdr[2]);
    if (evt == 0x0fu && total >= 7u && s->rx_have >= 7u) {
        const uint16_t op = (uint16_t)s->rx_hdr[5] | ((uint16_t)s->rx_hdr[6] << 8);
        if (op == 0x043du && s->pending_enhanced_setup > 0u) {
            s->rx_hdr[5] = 0x28u;
            s->rx_hdr[6] = 0x04u;
            s->pending_enhanced_setup--;
        } else if (op == 0x043eu && s->pending_enhanced_accept > 0u) {
            s->rx_hdr[5] = 0x29u;
            s->rx_hdr[6] = 0x04u;
            s->pending_enhanced_accept--;
        }
    } else if (evt == 0x0eu && total >= 6u && s->rx_have >= 6u) {
        const uint16_t op = (uint16_t)s->rx_hdr[4] | ((uint16_t)s->rx_hdr[5] << 8);
        if (op == 0x043du && s->pending_enhanced_setup > 0u) {
            s->rx_hdr[4] = 0x28u;
            s->rx_hdr[5] = 0x04u;
            s->pending_enhanced_setup--;
        } else if (op == 0x043eu && s->pending_enhanced_accept > 0u) {
            s->rx_hdr[4] = 0x29u;
            s->rx_hdr[5] = 0x04u;
            s->pending_enhanced_accept--;
        }
    } else if (evt == 0x05u && total >= 6u && s->rx_have >= 6u && s->rx_hdr[3] == 0x00u) {
        const uint16_t handle = (uint16_t)s->rx_hdr[4] | ((uint16_t)(s->rx_hdr[5] & 0x0fu) << 8);
        if (s->wbs_handle == handle)
            s->wbs_handle = YUDI_BT_NO_HANDLE;
    }
    if (s->rx_have)
        yudi_bt_wbs_emit_host_buffered(s, s->rx_hdr, s->rx_have, emit_host, ctx);
}

static inline size_t yudi_bt_wbs_rx_feed(struct yudi_bt_wbs_shim *s, const uint8_t *data, size_t len,
                                         yudi_bt_rx_emit_fn emit_host, void *ctx)
{
    if (!s || (!data && len))
        return 0u;
    if (!yudi_bt_wbs_flush_pending(s, emit_host, ctx))
        return 0u;
    size_t i = 0u;
    while (i < len) {
        if (!s->rx_type) {
            const uint8_t t = data[i];
            if (t == YUDI_BT_H4_EVT) {
                s->rx_type = t;
                s->rx_hdr[0] = t;
                s->rx_have = 1u;
                s->rx_need = 2u;
                s->rx_body = 0u;
                i++;
            } else if (t == YUDI_BT_H4_ACL || t == YUDI_BT_H4_SCO ||
                       t == YUDI_BT_H4_CMD || t == YUDI_BT_H4_ISO) {
                if (emit_host && emit_host(ctx, &t, 1u) < 1u)
                    return i;
                s->rx_type = t;
                s->rx_have = 0u;
                s->rx_need = (t == YUDI_BT_H4_SCO || t == YUDI_BT_H4_CMD) ? 3u : 4u;
                s->rx_body = 0u;
                i++;
            } else {
                if (emit_host && emit_host(ctx, &t, 1u) < 1u)
                    return i;
                i++;
            }
            continue;
        }

        if (s->rx_type == YUDI_BT_H4_EVT) {
            if (s->rx_need) {
                s->rx_hdr[s->rx_have++] = data[i++];
                if (--s->rx_need == 0u) {
                    const uint16_t plen = s->rx_hdr[2];
                    if (s->rx_have == 3u) {
                        const uint16_t capture = (plen < 4u) ? plen : 4u;
                        s->rx_body = (uint16_t)(plen - capture);
                        if (capture > 0u) {
                            s->rx_need = capture;
                        } else {
                            yudi_bt_wbs_flush_rx_evt_hdr(s, emit_host, ctx);
                            s->rx_type = 0u;
                            s->rx_have = 0u;
                            if (yudi_bt_wbs_has_pending_host(s))
                                return i;
                        }
                    } else {
                        yudi_bt_wbs_flush_rx_evt_hdr(s, emit_host, ctx);
                        if (s->rx_body == 0u) {
                            s->rx_type = 0u;
                            s->rx_have = 0u;
                        }
                        if (yudi_bt_wbs_has_pending_host(s))
                            return i;
                    }
                }
            } else {
                size_t take = len - i;
                if (take > s->rx_body)
                    take = s->rx_body;
                const size_t took = (emit_host && take) ? emit_host(ctx, data + i, take) : take;
                const size_t adv = (took < take) ? took : take;
                i += adv;
                s->rx_body = (uint16_t)(s->rx_body - adv);
                if (s->rx_body == 0u) {
                    s->rx_type = 0u;
                    s->rx_have = 0u;
                }
                if (adv < take)
                    return i;
            }
            continue;
        }

        if (s->rx_need) {
            const uint8_t b = data[i];
            if (emit_host && emit_host(ctx, &b, 1u) < 1u)
                return i;
            s->rx_hdr[s->rx_have++] = b;
            i++;
            if (--s->rx_need == 0u) {
                if (s->rx_type == YUDI_BT_H4_SCO || s->rx_type == YUDI_BT_H4_CMD)
                    s->rx_body = s->rx_hdr[2];
                else {
                    s->rx_body = (uint16_t)s->rx_hdr[2] | ((uint16_t)s->rx_hdr[3] << 8);
                    if (s->rx_type == YUDI_BT_H4_ISO)
                        s->rx_body &= 0x3fffu;
                }
                if (s->rx_body == 0u) {
                    s->rx_type = 0u;
                    s->rx_have = 0u;
                }
            }
        } else {
            size_t take = len - i;
            if (take > s->rx_body)
                take = s->rx_body;
            const size_t took = (emit_host && take) ? emit_host(ctx, data + i, take) : take;
            const size_t adv = (took < take) ? took : take;
            i += adv;
            s->rx_body = (uint16_t)(s->rx_body - adv);
            if (s->rx_body == 0u) {
                s->rx_type = 0u;
                s->rx_have = 0u;
            }
            if (adv < take)
                return i;
        }
    }
    return i;
}

#ifdef __cplusplus
}
#endif
#endif
