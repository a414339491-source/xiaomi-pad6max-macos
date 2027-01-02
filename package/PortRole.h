/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * Which role the USB-C port's controller has and when it changes, without hardware.
 * Pure C11/C++17 header-only UCSI cable-to-role (250 ms debounce) and DP Alt-Mode
 * fast-pair tracker (600 ms settle + restart when DP claims/frees lanes).
 */
#ifndef QCOM_DWC3_PORT_ROLE_H
#define QCOM_DWC3_PORT_ROLE_H

#include <stdbool.h>
#include <stdint.h>

enum Role {
    kRoleNone = 0,
    kRoleDevice = 1,
    kRoleHost = 2,
};

struct QcomPortCable {
    bool vbus;          /* charger firmware online value; fallback until UCSI answers */
    bool known;         /* UCSI port manager answered */
    uint32_t status;    /* upper 32 bits of UCSI connector status:
                         *   bit 19: connected
                         *   bit 20: powered (this side sources power)
                         *   bit 21: partner speaks USB
                         *   bit 22: alternate mode
                         *   bits 31:29: partner type (1=DFP, 2=UFP, 4=cable UFP) */
};

static inline int qcom_port_role(const struct QcomPortCable *c) {
    if (!c) return kRoleNone;
    if (!c->known) return c->vbus ? kRoleDevice : kRoleNone;
    const uint32_t partner = c->status >> 29;
    const bool usb = ((c->status >> 21) & 1u) != 0;
    const bool mode = ((c->status >> 22) & 1u) != 0;
    const bool powered = ((c->status >> 20) & 1u) != 0;
    if (!((c->status >> 19) & 1u)) return kRoleNone;
    if (partner == 2u || partner == 4u) return (usb || mode || powered) ? kRoleHost : kRoleNone;
    return (partner == 1u && usb) ? kRoleDevice : kRoleNone;
}

#ifdef __cplusplus
static inline int qcom_port_role(const QcomPortCable &c) {
    return qcom_port_role(&c);
}

struct QcomPortRoles {
    static constexpr uint64_t kSettleMs = 250;    /* debounce transient UCSI partner flips */
    int rest = kRoleNone;                         /* role when nothing is on the cable */
    int wanted = kRoleNone;
    int applied = kRoleNone;
    uint64_t due = 0;                             /* earliest timestamp when kRoleHost may begin */
    bool barred = false;                          /* host start failed: bar until peripheral leaves */

    void want(int role, uint64_t now) {
        if (role == kRoleNone) role = rest;
        if (role != kRoleHost) barred = false;
        else if (wanted != kRoleHost) due = now + kSettleMs;
        wanted = role;
    }

    /* Role to apply now. *wait: ms to re-check (0 = wait for next want()). */
    int next(uint64_t now, uint64_t *wait) const {
        if (wait) *wait = 0;
        if (wanted != kRoleHost || applied == kRoleHost) return wanted;
        if (barred) return rest;
        if (now >= due) return kRoleHost;
        if (wait) *wait = due - now;
        return applied;
    }
};

/* USB 3 in the host role: whether the Type-C cable's SuperSpeed pairs are free
 * and which way the plug is oriented. DP Alt-Mode notifications report both:
 *   kTaken / kNone (-1): DP owns all 4 high-speed lanes (USB2 only)
 *   kUnknown (0):        no Alt-Mode report; host probes both orientations
 *   kFree (1):           2 lanes free for USB 3.0 with known orientation
 */
struct QcomFastPairs {
    static constexpr uint64_t kSettleMs = 600;
    static constexpr uint64_t kGainMs = 5000;
    enum Pairs {
        kTaken = -1,
        kNone = -1,
        kUnknown = 0,
        kFree = 1,
    };

    int pairs = kUnknown;
    bool reverse = false;
    uint64_t changedAt = 0;
    bool used = false;
    bool usedReverse = false;
    uint64_t startedAt = 0;
    bool claimed = false;   /* DP side is actively waiting for lanes to be freed */
    bool failed = false;    /* QMP PHY failed to start: stay USB2 until unplug */

    bool say(int word, bool isReverse, uint64_t now) {
        if (pairs == word && (word != kFree || reverse == isReverse)) return false;
        pairs = word;
        reverse = isReverse;
        changedAt = now;
        return true;
    }

    bool usable() const {
        return pairs != kTaken && !failed && !claimed;
    }

    /* Whether the host role must restart to apply a lane/orientation change. */
    bool restart(uint64_t now, uint64_t *wait) const {
        if (wait) *wait = 0;
        if (used && claimed) return true;
        const bool lost = used && (pairs == kTaken || (pairs == kFree && reverse != usedReverse));
        const bool gain = !used && pairs == kFree && usable();
        if (!lost && !gain) return false;
        if (gain && changedAt > startedAt + kGainMs) return false;
        if (now < changedAt + kSettleMs) {
            if (wait) *wait = changedAt + kSettleMs - now;
            return false;
        }
        return true;
    }
};
#endif /* __cplusplus */

#endif /* QCOM_DWC3_PORT_ROLE_H */
