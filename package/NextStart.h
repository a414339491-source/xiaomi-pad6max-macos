// SPDX-License-Identifier: BSD-2-Clause-Patent
// One-shot cross-OS boot handoff mailbox for Xiaomi Pad 6 Max 14 (yudi, SM8475):
// Two bytes in PMK8350 SDAM peripheral 0x071 (SID 0, same peripheral as reboot reason at 0x48):
//   cell 0x50: target value (NS_MACOS..NS_MENU)
//   cell 0x51: bitwise complement (~value)
//
// Invariants:
//   - Foreign/unrecognized bytes in 0x50..0x51 return -1 and are NEVER overwritten.
//   - Writes clear cell 0x50 first, then write cell 0x51, then write cell 0x50 last,
//     so no half-written intermediate state looks like a valid request.
//   - ns_take() clears 0x50..0x51 and verifies readback == 0x00, 0x00 BEFORE returning
//     the target. If clear or readback fails, ns_take() returns NS_NONE (and sets *stuck=1)
//     to guarantee zero infinite reboot loops.
#ifndef NEXT_START_H
#define NEXT_START_H

enum {
  NS_CELL = 0x50,
  NS_NONE = 0,
  NS_MACOS = 1,
  NS_ANDROID = 2,
  NS_SETUP = 3,
  NS_MENU = 4,
  NS_FASTBOOT = 5,
  NS_MOST_CELL = NS_MENU,   // values stored in SDAM 0x50..0x51
  NS_MOST = NS_FASTBOOT     // total targets including SDAM 0x48 fastboot
};

struct ns_cells {
  int (*read)(void *context, unsigned char cell, unsigned char *value);
  int (*write)(void *context, unsigned char cell, unsigned char value);
  void *context;
};

static inline int ns_known_cell(unsigned value) {
  return value >= NS_MACOS && value <= NS_MOST_CELL;
}

static inline int ns_known_target(unsigned value) {
  return value <= NS_MOST;
}

// Returns NS_NONE (0) when empty/half-cleared, NS_MACOS..NS_MENU when valid,
// -1 when cells hold unrecognized foreign bytes, or -2 on read I/O error.
static inline int ns_get(const struct ns_cells *c) {
  unsigned char value = 0, inverse = 0;
  if (!c || !c->read) return -2;
  if (c->read(c->context, NS_CELL, &value) || c->read(c->context, NS_CELL + 1, &inverse)) return -2;
  if (!value && (!inverse || ns_known_cell((unsigned char)~inverse))) return NS_NONE;
  return ns_known_cell(value) && inverse == (unsigned char)~value ? (int)value : -1;
}

// Writes VALUE (NS_NONE or NS_MACOS..NS_MENU) and verifies readback.
// Returns 0 on success, -1 on invalid value or foreign bytes in cells, -2 on I/O or readback mismatch.
static inline int ns_set(const struct ns_cells *c, int value) {
  if (!c || !c->read || !c->write) return -2;
  if (value != NS_NONE && !ns_known_cell((unsigned)value)) return -1;
  const int before = ns_get(c);
  if (before < 0) return before;
  // Clear value cell first, write complement, then write value last.
  if (c->write(c->context, NS_CELL, 0) ||
      c->write(c->context, NS_CELL + 1, value ? (unsigned char)~(unsigned char)value : 0) ||
      (value && c->write(c->context, NS_CELL, (unsigned char)value))) {
    return -2;
  }
  unsigned char rb0 = 0xff, rb1 = 0xff;
  if (c->read(c->context, NS_CELL, &rb0) || c->read(c->context, NS_CELL + 1, &rb1)) return -2;
  const unsigned char expect0 = (unsigned char)value;
  const unsigned char expect1 = value ? (unsigned char)~(unsigned char)value : 0;
  return (rb0 == expect0 && rb1 == expect1) ? 0 : -2;
}

// Consumes a one-shot request with strict anti-bootloop readback verification.
// If clearing 0x50..0x51 fails or does not read back 0x00, 0x00, returns NS_NONE and sets *stuck = 1.
static inline int ns_take_checked(const struct ns_cells *c, int *stuck) {
  if (stuck) *stuck = 0;
  const int value = ns_get(c);
  if (value <= NS_NONE) return NS_NONE;
  if (ns_set(c, NS_NONE) != 0) {
    if (stuck) *stuck = 1;
    return NS_NONE;
  }
  return value;
}

static inline int ns_take(const struct ns_cells *c) {
  return ns_take_checked(c, (int *)0);
}

#endif
