/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host-testable AWDL frame classification for WCN6855 / ath11k.
 * Apple AWDL uses the vendor-specific action OUI 00:17:F2. */
#ifndef YUDI_AWDL_FRAME_H
#define YUDI_AWDL_FRAME_H
#include <stddef.h>
#include <stdint.h>
#include <string.h>

enum {
    YUDI_AWDL_SOCIAL_CH6 = 2437,
    YUDI_AWDL_SOCIAL_CH44 = 5220,
    YUDI_AWDL_SOCIAL_CH149 = 5745,
};

static const uint8_t yudi_awdl_bssid[6] = {0x00, 0x25, 0x00, 0xff, 0x94, 0x73};
static const uint8_t yudi_awdl_oui[3] = {0x00, 0x17, 0xf2};

static inline int yudi_awdl_is_social_freq(uint32_t mhz)
{
    return mhz == 2437u || mhz == 5220u || mhz == 5745u;
}

static inline void yudi_awdl_derive_mac(const uint8_t primary[6], uint8_t out[6])
{
    memcpy(out, primary, 6);
    out[0] = (uint8_t)(((primary[0] ^ 0x04u) & 0xfcu) | 0x02u);
}

/* 802.11 management action with Apple OUI. Returns 1 when the frame is AWDL. */
static inline int yudi_awdl_is_action(const uint8_t *dot11, size_t len)
{
    if (!dot11 || len < 24u + 4u) {
        return 0;
    }
    const uint16_t fc = (uint16_t)(dot11[0] | ((uint16_t)dot11[1] << 8));
    if ((fc & 0x00fcu) != 0x00d0u) { /* management action */
        return 0;
    }
    const uint8_t *body = dot11 + 24;
    /* category 127 = vendor specific */
    if (body[0] != 127u) {
        return 0;
    }
    return body[1] == yudi_awdl_oui[0] && body[2] == yudi_awdl_oui[1] && body[3] == yudi_awdl_oui[2];
}

/* Software TX window used while a remain-on-channel dwell is active.
 * 32 frames * 1500 B is a queue depth, not a measured AirDrop rate. */
enum { YUDI_AWDL_TX_INFLIGHT = 32 };

#endif
