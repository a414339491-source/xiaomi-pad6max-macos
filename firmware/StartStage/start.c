// SPDX-License-Identifier: BSD-2-Clause-Patent
// YudiStartStage (YDSTART1): Native landscape 2880x1800 120Hz Apple Silicon Startup Options
// boot switcher for Xiaomi Pad 6 Max 14 (yudi, SM8475).
//
// Targets:
//   - macOS:  inflates macos_fat_gz (PONGFAT1) to 0xC0000000, updates /chosen/linux,initrd-start..end
//             in an FDT copy at 0xDFC00000 (preserving /memory & /reserved-memory for 8/12/16 GB SKUs),
//             jumps to BootShim + SILICIUM_UEFI.fd.
//   - Setup:  inflates setup_fat_gz (yudi-installer PONGFAT1) to 0xC0000000, patches yudi.wish=update
//             + recomputes PONGFAT1 CRC32 when launched via NS_SETUP, jumps to BootShim + SILICIUM_UEFI.fd.
//   - Android: 2 MiB-aligns stock Android GKI ARM\x64 Image, restores SPI4 TLMM 16..19, cleans D-cache,
//             jumps with untouched ABL FDT + outer stock Android ramdisk & #BOOTCONFIG\n.
#include <stdint.h>
#include <stddef.h>
#include "../../package/BootResetCore.h"
#include "../../package/NextStart.h"
#include "StartTable.h"
#include "StartMenu.h"
#include "StartTouch.h"
#include "Inflate.h"
#include "StartHandoff.h"

#ifndef SPMI_CORE
#define SPMI_CORE   0x0c400000ull
#define SPMI_CNFG   0x0c42d000ull
#define SPMI_OBSRVR 0x0c440000ull
#define SPMI_CHNLS  0x0c500000ull
#define SPMI_DEVICE 1
#endif
#ifndef TLMM_BASE
#define TLMM_BASE   0x0f100000ull
#endif

#define PANEL_BASE   0xb8000000ull
#define PANEL_BYTES  0x01600000ull   // 2880 * 1800 * 4 = 0x13c6800, rounded up to 2 MiB
#define PAYLOAD_BASE 0xc0000000ull   // inside 0xC0000000..0xE0000000 low DRAM shared by 8/12/16 GB SKUs
#define FDT_COPY_AT  0xdfc00000ull   // primary 2 MiB FDT staging slot below 0xE0000000
#define FDT_ALT_AT   0xdf800000ull   // fallback 2 MiB slot if ABL placed given FDT in FDT_COPY_AT
#define PAYLOAD_MAX  (FDT_ALT_AT - PAYLOAD_BASE)
#define MIB2         0x200000ull

enum { PON = 0x013, VOLUME_UP_GPIO = 0x18d, RT_STS = 0x10, POWER_BIT = 0x80, DOWN_BIT = 0x40 };
enum { TOUCH_MISO = 16, TOUCH_MOSI = 17, TOUCH_CLK = 18, TOUCH_CS = 19 };
enum { DEVICE = 0, WRITE_BACK = 1, WRITE_COMBINE = 2 };

extern char _head[], stage_end[];
extern struct start_table start_table;
void mmu_off(void);

void *memcpy(void *to, const void *from, size_t n) {
  char *t = (char *)to;
  const char *f = (const char *)from;
  while (n--) *t++ = *f++;
  return to;
}
void *memmove(void *to, const void *from, size_t n) {
  uint8_t *t = (uint8_t *)to;
  const uint8_t *f = (const uint8_t *)from;
  if (t < f) {
    while (n--) *t++ = *f++;
  } else if (t > f) {
    t += n;
    f += n;
    while (n--) *--t = *--f;
  }
  return to;
}
void *memset(void *to, int c, size_t n) {
  char *t = (char *)to;
  while (n--) *t++ = (char)c;
  return to;
}
int memcmp(const void *a, const void *b, size_t n) {
  const uint8_t *p = (const uint8_t *)a;
  const uint8_t *q = (const uint8_t *)b;
  for (; n; --n, ++p, ++q) {
    if (*p != *q) return (int)*p - (int)*q;
  }
  return 0;
}

// ---- 39-bit identity MMU (2 MiB blocks) covering only what StartStage touches
static uint64_t level1[512] __attribute__((aligned(4096)));
static uint64_t level2[4][512] __attribute__((aligned(4096)));

static void map(uint64_t at, uint64_t bytes, unsigned kind) {
  for (uint64_t end = at + bytes, block = at & ~(MIB2 - 1u); block < end; block += MIB2) {
    const unsigned i = (unsigned)(block >> 30) & 511u;
    if (i > 3u) return;
    level1[i] = (uint64_t)(uintptr_t)level2[i] | 3u;
    level2[i][(block >> 21) & 511u] =
        block | 1u | ((uint64_t)kind << 2) | (3ull << 8) | (1ull << 10) |
        (kind == WRITE_BACK ? 0ull : (3ull << 53));
  }
  __asm__ volatile("dsb ishst\n\tisb");
}

static void mmu_on(void) {
  uint64_t range, control;
  __asm__("mrs %0, id_aa64mmfr0_el1" : "=r"(range));
  range &= 7u;
  const uint64_t tcr = 25u | (1ull << 8) | (1ull << 10) | (3ull << 12) | (1ull << 23) | (range << 32);
  __asm__ volatile(
      "msr mair_el1, %0\n\tmsr tcr_el1, %1\n\tmsr ttbr0_el1, %2\n\tisb\n\ttlbi vmalle1\n\tdsb sy\n\tisb"
      :: "r"(0x44ff00ull), "r"(tcr), "r"(level1));
  __asm__ volatile("mrs %0, sctlr_el1" : "=r"(control));
  __asm__ volatile("msr sctlr_el1, %0\n\tisb" :: "r"((control & ~(1ull << 19)) | 0x1005ull));
}

static void clean(uint64_t at, uint64_t bytes) {
  uint64_t line;
  __asm__("mrs %0, ctr_el0" : "=r"(line));
  line = 4ull << ((line >> 16) & 15u);
  for (uint64_t p = at & ~(line - 1u); p < at + bytes; p += line) {
    __asm__ volatile("dc civac, %0" :: "r"(p));
  }
  __asm__ volatile("dsb sy");
}

// ---- Time & read-only SPMI_OBSRVR key polling (NEVER unmasks PDC / SPI-481)
static uint64_t ticks(void) {
  uint64_t t;
  __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(t));
  return t;
}

static const struct br_arbiter arbiter = {(volatile uint32_t *)SPMI_CORE, (volatile uint32_t *)SPMI_CNFG, 0};
static int pon = -1, up = -1, memory = -1;

static void find_keys(void) {
  const uint32_t version = arbiter.core[0];
  const uint32_t apids = arbiter.core[BR_FEATURES / 4] & BR_FEATURES_APIDS_MASK;
  if (version < BR_VERSION_V7_MIN || version >= BR_VERSION_V8_MIN || !apids || apids > 1024u) return;
  for (uint32_t i = 0; i < apids; ++i) {
    const uint32_t entry = arbiter.core[(BR_APID_MAP + 4u * i) / 4u];
    const uint32_t ppid = (entry >> 8) & 0xfffu;
    const int mine = !(arbiter.cnfg[i] & 7u);
    if (entry && ppid == PON && (pon < 0 || mine)) pon = (int)i;
    if (entry && ppid == VOLUME_UP_GPIO && (up < 0 || mine)) up = (int)i;
    if (entry && ppid == BR_SDAM_PPID && mine) memory = (int)i;
  }
}

static unsigned keys(void) {
  uint8_t value = 0;
  unsigned down = 0;
  if (pon >= 0 && !br_read8((volatile uint32_t *)SPMI_OBSRVR, &arbiter, pon, RT_STS, &value)) {
    if (value & POWER_BIT) down |= SM_KEY_POWER;
    if (value & DOWN_BIT) down |= SM_KEY_DOWN;
  }
  if (up >= 0 && !br_read8((volatile uint32_t *)SPMI_OBSRVR, &arbiter, up, RT_STS, &value) && !(value & 1u)) {
    down |= SM_KEY_UP;
  }
  return down;
}

// ---- Menu timing & SPI4 TLMM 16..19 GPIO bit-bang touch
static const struct sm_panel panel = {(volatile unsigned *)PANEL_BASE, SM_WIDTH};
static struct sm_state state;
static uint64_t step_ticks, next_tick;
static int finger = SM_NO_FINGER, chosen = 0;

static int step(void) {
  if (!chosen && ticks() >= next_tick) {
    next_tick = ticks() + step_ticks;
    chosen = sm_step(&state, &panel, keys(), finger);
  }
  return chosen;
}

static volatile uint32_t *const pins = (volatile uint32_t *)TLMM_BASE;
static uint32_t pin_saved[TP_PINS][2];
static volatile uint32_t *pin_words(enum tp_pin pin) { return pins + (TOUCH_MISO + (unsigned)pin) * 0x400u; }
static void tp_set(enum tp_pin pin, int high) { pin_words(pin)[1] = high ? 2u : 0u; }
static unsigned tp_get(enum tp_pin pin) { return pin_words(pin)[1] & 1u; }
static void tp_half(void) { for (const uint64_t from = ticks(); ticks() - from < 2u;) {} }
static int tp_busy(unsigned ms) {
  const uint64_t until = ticks() + (uint64_t)ms * (step_ticks / SM_STEP_MS);
  while (!step() && ticks() < until) {}
  return chosen;
}

static void pins_take(void) {
  static const uint8_t level[TP_PINS] = {0, 0, 0, 1};
  for (unsigned p = 0; p < TP_PINS; ++p) {
    pin_saved[p][0] = pin_words((enum tp_pin)p)[0];
    pin_saved[p][1] = pin_words((enum tp_pin)p)[1] & 2u;
  }
  for (int p = TP_PINS - 1; p >= 0; --p) {
    tp_set((enum tp_pin)p, level[p]);
    pin_words((enum tp_pin)p)[0] =
        (pin_saved[p][0] & ~0x3ffu) | (2u << 6) | (p == TP_MISO ? 0u : (1u << 9));
  }
}

static void pins_give_back(void) {
  for (unsigned p = 0; p < TP_PINS; ++p) {
    pin_words((enum tp_pin)p)[1] = pin_saved[p][1];
    pin_words((enum tp_pin)p)[0] = pin_saved[p][0];
  }
}

// ---- PMK8350 SDAM NextStart anti-bootloop guard
static int cell_read(void *ctx, unsigned char cell, unsigned char *value) {
  (void)ctx;
  return memory < 0 ? 1 : br_read8((volatile uint32_t *)SPMI_OBSRVR, &arbiter, memory, cell, value);
}

static int cell_write(void *ctx, unsigned char cell, unsigned char value) {
  (void)ctx;
  return memory < 0 ? 1 : br_write8((volatile uint32_t *)SPMI_CHNLS, memory, cell, value);
}

static int take_next_start(int *stuck) {
#ifdef SPMI_DEVICE
  if (memory >= 0) map(SPMI_CHNLS + (uint64_t)memory * BR_CHNL_APID_STRIDE, BR_CHNL_APID_STRIDE, DEVICE);
#endif
  const struct ns_cells at = {cell_read, cell_write, NULL};
  return ns_take_checked(&at, stuck);
}

// ---- Android bootconfig charger detection
static uint64_t fdt_u64(const uint8_t *at, uint32_t bytes) {
  return bytes == 8u ? (((uint64_t)yd_be32(at) << 32) | yd_be32(at + 4))
                     : (bytes == 4u ? (uint64_t)yd_be32(at) : 0ull);
}

static const char *boot_config(const uint8_t *fdt, uint32_t *bytes) {
  uint32_t n = 0, m = 0;
  const uint8_t *start = yd_fdt_property(fdt, "chosen", "linux,initrd-start", &n);
  const uint8_t *end = yd_fdt_property(fdt, "chosen", "linux,initrd-end", &m);
  if (!start || !end) return NULL;
  const uint64_t from = fdt_u64(start, n), to = fdt_u64(end, m);
  if (from < 0x80000000ull || to <= from + 20u || to > 0x100000000ull) return NULL;
  map(to - 20u, 20u, WRITE_BACK);
  const char *mark = (const char *)(uintptr_t)(to - 12u);
  static const char want[12] = {'#','B','O','O','T','C','O','N','F','I','G','\n'};
  for (unsigned i = 0; i < 12u; ++i) {
    if (mark[i] != want[i]) return NULL;
  }
  const uint8_t *sz = (const uint8_t *)(uintptr_t)(to - 20u);
  *bytes = (uint32_t)sz[0] | ((uint32_t)sz[1] << 8) | ((uint32_t)sz[2] << 16) | ((uint32_t)sz[3] << 24);
  if (*bytes > 0x8000u || *bytes > to - 20u - from) return NULL;
  map(to - 20u - *bytes, *bytes, WRITE_BACK);
  return (const char *)(uintptr_t)(to - 20u - *bytes);
}

// ---- OS handoffs
static int is_arm64_image(const uint8_t *at) {
  return at[56] == 'A' && at[57] == 'R' && at[58] == 'M' && at[59] == 0x64;
}

static int part_valid(const struct start_part *part) {
  return part->bytes != 0 && part->at >= 0x1000u && part->at < start_table.bytes &&
         part->bytes <= start_table.bytes - part->at;
}

struct entry { uint64_t at; uint64_t fdt; };
static struct inf inflater;

static int handoff_android(struct entry *entry) {
  uint8_t *from = (uint8_t *)_head + start_table.android.at;
  map((uintptr_t)from, 4096u, WRITE_BACK);
  if (!is_arm64_image(from)) return 0;
  const uint64_t to = ((uintptr_t)from + MIB2 - 1u) & ~(MIB2 - 1u);
  if (to != (uintptr_t)from) {
    map((uintptr_t)from, start_table.android.bytes + MIB2, WRITE_BACK);
    for (uint64_t i = (start_table.android.bytes + 15ull) & ~15ull; i; i -= 16u) {
      *(uint64_t *)(uintptr_t)(to + i - 8u) = *(uint64_t *)(from + i - 8u);
      *(uint64_t *)(uintptr_t)(to + i - 16u) = *(uint64_t *)(from + i - 16u);
    }
    clean((uintptr_t)from, start_table.android.bytes + MIB2);
  } else {
    clean((uintptr_t)from, 4096u);
  }
  entry->at = to;
  return 1;
}

static int handoff_uefi_payload(struct entry *entry, const uint8_t *given,
                                const struct start_part *gz_part, uint64_t raw_bytes,
                                const char *wish) {
  if (!given || !part_valid(&start_table.uefi) || !part_valid(gz_part)) return 0;
  if (raw_bytes < 4096u + 512u || raw_bytes > PAYLOAD_MAX) return 0;
  const uint32_t fdt_len = yd_fdt_bytes(given);
  if (!fdt_len || fdt_len + 4096u > MIB2) return 0;

  // Stage & patch FDT FIRST before inflating 188 MiB PONGFAT1 into PAYLOAD_BASE (0xC0000000),
  // in case Qualcomm ABL allocated `given` inside [0xC0000000, 0xCBC00000).
  const uint64_t g_start = (uint64_t)(uintptr_t)given;
  const uint64_t g_end = g_start + fdt_len;
  const uint64_t fdt_at = (g_start < FDT_COPY_AT + MIB2 && g_end > FDT_COPY_AT) ? FDT_ALT_AT : FDT_COPY_AT;
  map(fdt_at, MIB2, WRITE_BACK);
  uint8_t *fdt_copy = (uint8_t *)(uintptr_t)fdt_at;
  uint32_t patched_fdt_len = 0;
  if (!yudi_prepare_fdt_before_inflate(given, fdt_copy, (uint32_t)MIB2, PAYLOAD_BASE, raw_bytes, &patched_fdt_len)) {
    return 0;
  }

  map((uintptr_t)_head + gz_part->at, gz_part->bytes, WRITE_BACK);
  map(PAYLOAD_BASE, raw_bytes, WRITE_BACK);
  uint8_t *dst = (uint8_t *)(uintptr_t)PAYLOAD_BASE;
  const uint64_t unpacked = inf_gunzip(&inflater, (const uint8_t *)_head + gz_part->at,
                                       gz_part->bytes, dst, raw_bytes);
  if (unpacked != raw_bytes) return 0;
  if (wish && wish[0]) {
    if (!yudi_pongfat_patch_wish(dst, unpacked, wish)) return 0;
  }

  clean(PAYLOAD_BASE, unpacked);
  clean(fdt_at, patched_fdt_len);
  entry->at = (uintptr_t)_head + start_table.uefi.at;
  entry->fdt = fdt_at;
  return 1;
}

struct entry start_main(uint64_t fdt, uint64_t base) {
  struct entry entry = {base + start_table.uefi.at, fdt};
  if (start_table.magic != START_MAGIC) return entry;

  unsigned have = 0;
  if (part_valid(&start_table.uefi) && part_valid(&start_table.macos)) have |= (1u << SM_MACOS);
  if (part_valid(&start_table.android)) have |= (1u << SM_ANDROID);
  if (part_valid(&start_table.uefi) && part_valid(&start_table.setup)) have |= (1u << SM_SETUP);
  if (!have) return entry;

  map(base, (uintptr_t)stage_end - base, WRITE_BACK);
  map(PANEL_BASE, PANEL_BYTES, WRITE_COMBINE);
#ifdef SPMI_DEVICE
  map(SPMI_CORE, SPMI_OBSRVR + 0x8000u - SPMI_CORE, DEVICE);
#endif
  const uint8_t *given = (const uint8_t *)(uintptr_t)fdt;
  if (fdt < 0x80000000ull || fdt >= 0x100000000ull) given = NULL;
  else map(fdt, MIB2, WRITE_BACK);
  mmu_on();
  if (!yd_fdt_bytes(given)) given = NULL;

  // Off-mode charger pass-through directly to Android
  if (given && (have & (1u << SM_ANDROID))) {
    uint32_t bc_len = 0, ba_len = 0;
    const char *bc = boot_config(given, &bc_len);
    const char *ba = (const char *)yd_fdt_property(given, "chosen", "bootargs", &ba_len);
    if ((yudi_charging_mode(bc, bc_len) || yudi_charging_mode(ba, ba_len)) && handoff_android(&entry)) {
      return entry;
    }
  }

  uint64_t hertz;
  __asm__("mrs %0, cntfrq_el0" : "=r"(hertz));
  step_ticks = (hertz / 1000u) * SM_STEP_MS;
  find_keys();

  int ns_stuck = 0;
  const int ns_req = take_next_start(&ns_stuck);
  int direct = -1;
  unsigned timeout_ms = start_table.timeout_ms ? start_table.timeout_ms : 5000u;
  if (!ns_stuck) {
    if (ns_req == NS_MACOS && (have & (1u << SM_MACOS))) direct = SM_MACOS;
    else if (ns_req == NS_ANDROID && (have & (1u << SM_ANDROID))) direct = SM_ANDROID;
    else if (ns_req == NS_SETUP && (have & (1u << SM_SETUP))) direct = SM_SETUP;
    else if (ns_req == NS_MENU) timeout_ms = 0u;   // stay in interactive menu with timer paused
  } else {
    timeout_ms = 0u;   // anti-bootloop guard: stay in interactive menu
  }

  const int def_sys = (start_table.default_system == 1u && (have & (1u << SM_ANDROID))) ? SM_ANDROID : SM_MACOS;
  sm_begin(&state, &panel, have, def_sys, timeout_ms);

  if (direct >= 0) {
    sm_focus(&state, &panel, direct);
  } else if (have != (1u << SM_MACOS)) {
    map(TLMM_BASE + TOUCH_MISO * 0x1000u, TP_PINS * 0x1000u, DEVICE);
    next_tick = ticks();
    int touched = 0;
    if (part_valid(&start_table.touch_fw)) {
      map((uintptr_t)_head + start_table.touch_fw.at, start_table.touch_fw.bytes, WRITE_BACK);
      pins_take();
      touched = !touch_begin((const uint8_t *)_head + start_table.touch_fw.at, (size_t)start_table.touch_fw.bytes);
    }
    while (!step()) {
      unsigned tx = 0, ty = 0;
      if (touched) {
        finger = touch_finger(&tx, &ty) ? sm_hit(&state, tx, ty) : SM_NO_FINGER;
      }
      while (ticks() < next_tick) {}
    }
    if (part_valid(&start_table.touch_fw)) pins_give_back();
  }

  // Native Apple Silicon entering transition: pure #000000 canvas + centered chosen icon + 10px white bar
  sm_draw_entering(&panel, state.chosen, 15u, 1);

  int ok = 0;
  if (state.chosen == SM_ANDROID) {
    sm_draw_entering(&panel, state.chosen, 60u, 0);
    ok = handoff_android(&entry);
  } else if (state.chosen == SM_SETUP) {
    const char *wish = (ns_req == NS_SETUP && !ns_stuck) ? "update" : "";
    sm_draw_entering(&panel, state.chosen, 45u, 0);
    ok = handoff_uefi_payload(&entry, given, &start_table.setup, start_table.setupBytes, wish);
  } else {
    sm_draw_entering(&panel, state.chosen, 45u, 0);
    ok = handoff_uefi_payload(&entry, given, &start_table.macos, start_table.macosBytes, "");
  }

  if (ok) {
    sm_draw_entering(&panel, state.chosen, 100u, 0);
  } else {
    sm_draw(&panel, &smNoteFailed);
    for (uint64_t end_t = ticks() + 2u * hertz; ticks() < end_t;) {}
    if (!handoff_uefi_payload(&entry, given, &start_table.macos, start_table.macosBytes, "")) {
      entry.at = base + start_table.uefi.at;
      entry.fdt = fdt;
    }
  }
  return entry;
}
