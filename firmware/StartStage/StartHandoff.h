// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host-testable dual-OS handoff helpers for YudiStartStage:
//   - yudi_pongfat_patch_wish(): patches fixed-width yudi.wish slot inside inflated PONGFAT1
//     and recomputes IEEE CRC32 at header[24..27] (exact match with PongBootMemoryDxe.c:283).
//   - yudi_fdt_set_initrd(): updates or inserts /chosen/linux,initrd-start..end in ABL FDT
//     while keeping /memory and /reserved-memory byte-for-byte intact across 8G/12G/16G SKUs.
//   - yudi_charging_mode(): detects androidboot.mode=charger in bootargs or bootconfig.
#ifndef YUDI_START_HANDOFF_H
#define YUDI_START_HANDOFF_H
#include <stdint.h>
#include <stddef.h>
#include "Inflate.h"

static inline uint32_t yd_be32(const void *at) {
  const uint8_t *p = (const uint8_t *)at;
  return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static inline void yd_put_be32(void *at, uint32_t v) {
  uint8_t *p = (uint8_t *)at;
  p[0] = (uint8_t)(v >> 24);
  p[1] = (uint8_t)(v >> 16);
  p[2] = (uint8_t)(v >> 8);
  p[3] = (uint8_t)v;
}

static inline void yd_put_be64(void *at, uint64_t v) {
  uint8_t *p = (uint8_t *)at;
  for (unsigned i = 0; i < 8; ++i) p[i] = (uint8_t)(v >> (56u - 8u * i));
}

static inline uint32_t yd_le32(const void *at) {
  const uint8_t *p = (const uint8_t *)at;
  return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline uint64_t yd_le64(const void *at) {
  return (uint64_t)yd_le32(at) | ((uint64_t)yd_le32((const uint8_t *)at + 4) << 32);
}

static inline void yd_put_le32(void *at, uint32_t v) {
  uint8_t *p = (uint8_t *)at;
  p[0] = (uint8_t)v;
  p[1] = (uint8_t)(v >> 8);
  p[2] = (uint8_t)(v >> 16);
  p[3] = (uint8_t)(v >> 24);
}

static inline int yd_streq(const char *a, const char *b) {
  while (*a && *a == *b) { ++a; ++b; }
  return *a == *b;
}

static inline int yd_begins(const char *text, const char *prefix) {
  while (*prefix && *text == *prefix) { ++text; ++prefix; }
  return !*prefix;
}

static inline uint32_t yd_strlen(const char *s) {
  uint32_t n = 0;
  while (s[n]) ++n;
  return n;
}

static inline void yd_memmove(uint8_t *dst, const uint8_t *src, uint32_t n) {
  if (dst < src) {
    for (uint32_t i = 0; i < n; ++i) dst[i] = src[i];
  } else if (dst > src) {
    for (uint32_t i = n; i > 0; --i) dst[i - 1] = src[i - 1];
  }
}

static inline uint32_t yd_fdt_bytes(const uint8_t *fdt) {
  if (!fdt || ((uintptr_t)fdt & 3u) || yd_be32(fdt) != 0xd00dfeedU) return 0;
  const uint32_t total = yd_be32(fdt + 4);
  return (total >= 40u && total <= 0x200000u) ? total : 0;
}

// Finds property NAME directly inside top-level node NODE (e.g. "chosen", "memory").
static inline uint8_t *yd_fdt_property(const uint8_t *fdt, const char *node, const char *name, uint32_t *out_len) {
  const uint32_t total = yd_fdt_bytes(fdt);
  if (!total) return (uint8_t *)0;
  const uint32_t off_struct = yd_be32(fdt + 8);
  const uint32_t off_strings = yd_be32(fdt + 12);
  const uint32_t size_struct = yd_be32(fdt + 36);
  if (off_struct + size_struct > total || off_strings >= total) return (uint8_t *)0;
  const uint8_t *p = fdt + off_struct;
  const uint8_t *const end = p + size_struct;
  const char *const strings = (const char *)(fdt + off_strings);
  const uint32_t node_len = yd_strlen(node);
  int depth = 0, inside = 0;
  while (p + 4 <= end) {
    const uint32_t token = yd_be32(p);
    p += 4;
    if (token == 1u) {
      if (++depth == 2) inside = yd_begins((const char *)p, node) && (!p[node_len] || p[node_len] == '@');
      p += (yd_strlen((const char *)p) + 4u) & ~3u;
    } else if (token == 2u) {
      if (--depth == 1) inside = 0;
    } else if (token == 3u) {
      if (p + 8 > end) return (uint8_t *)0;
      const uint32_t len = yd_be32(p);
      const uint32_t nameoff = yd_be32(p + 4);
      if (len > (uint32_t)(end - (p + 8)) || off_strings + nameoff >= total) return (uint8_t *)0;
      if (inside && depth == 2 && yd_streq(strings + nameoff, name)) {
        if (out_len) *out_len = len;
        return (uint8_t *)(uintptr_t)(p + 8);
      }
      p += 8u + ((len + 3u) & ~3u);
    } else if (token == 9u) {
      break;
    } else if (token != 4u) {
      return (uint8_t *)0;
    }
  }
  return (uint8_t *)0;
}

static inline int yd_fdt_find_or_add_string(uint8_t *fdt, uint32_t capacity, const char *name, uint32_t *out_off) {
  const uint32_t total = yd_be32(fdt + 4);
  const uint32_t off_strings = yd_be32(fdt + 12);
  const uint32_t size_strings = yd_be32(fdt + 32);
  if (off_strings + size_strings > total) return 0;
  const char *strings = (const char *)(fdt + off_strings);
  const uint32_t nlen = yd_strlen(name);
  for (uint32_t pos = 0; pos < size_strings; ) {
    const uint32_t cur_len = yd_strlen(strings + pos);
    if (cur_len == nlen && yd_streq(strings + pos, name)) {
      *out_off = pos;
      return 1;
    }
    pos += cur_len + 1u;
  }
  const uint32_t add = nlen + 1u;
  if (off_strings + size_strings + add > capacity) return 0;
  for (uint32_t i = 0; i < add; ++i) fdt[off_strings + size_strings + i] = (uint8_t)name[i];
  const uint32_t new_strings_size = size_strings + add;
  yd_put_be32(fdt + 32, new_strings_size);
  const uint32_t new_total = (off_strings + new_strings_size + 7u) & ~7u;
  if (new_total > capacity) return 0;
  if (new_total > total) yd_put_be32(fdt + 4, new_total);
  *out_off = size_strings;
  return 1;
}

// Sets a single 64-bit property inside /chosen (updating in-place, resizing 4B->8B, or inserting).
// Preserves /memory and /reserved-memory byte-for-byte.
static inline int yd_fdt_set_chosen_u64(uint8_t *fdt, uint32_t capacity, const char *prop_name, uint64_t value) {
  const uint32_t total = yd_fdt_bytes(fdt);
  if (!total || total > capacity) return 0;
  uint32_t existing_len = 0;
  uint8_t *existing = yd_fdt_property(fdt, "chosen", prop_name, &existing_len);
  if (existing && existing_len == 8u) {
    yd_put_be64(existing, value);
    return 1;
  }
  uint32_t off_struct = yd_be32(fdt + 8);
  uint32_t off_strings = yd_be32(fdt + 12);
  uint32_t size_strings = yd_be32(fdt + 32);
  uint32_t size_struct = yd_be32(fdt + 36);
  if (off_struct + size_struct > off_strings || off_strings + size_strings > total) return 0;

  if (existing) {
    // Resize existing property (e.g. 4-byte -> 8-byte) inside /chosen.
    const uint32_t old_padded = (existing_len + 3u) & ~3u;
    const uint32_t new_padded = 8u;
    const uint32_t prop_val_off = (uint32_t)(existing - fdt);
    const uint32_t tail_off = prop_val_off + old_padded;
    if (new_padded > old_padded) {
      const uint32_t grow = new_padded - old_padded;
      if (total + grow > capacity) return 0;
      yd_memmove(fdt + tail_off + grow, fdt + tail_off, total - tail_off);
      yd_put_be32(fdt + prop_val_off - 8u, 8u);
      yd_put_be64(fdt + prop_val_off, value);
      yd_put_be32(fdt + 4, total + grow);
      yd_put_be32(fdt + 12, off_strings + grow);
      yd_put_be32(fdt + 36, size_struct + grow);
      return 1;
    } else {
      const uint32_t shrink = old_padded - new_padded;
      yd_put_be32(fdt + prop_val_off - 8u, 8u);
      yd_put_be64(fdt + prop_val_off, value);
      if (shrink) {
        yd_memmove(fdt + prop_val_off + new_padded, fdt + tail_off, total - tail_off);
        yd_put_be32(fdt + 4, total - shrink);
        yd_put_be32(fdt + 12, off_strings - shrink);
        yd_put_be32(fdt + 36, size_struct - shrink);
      }
      return 1;
    }
  }

  // Insert new 8-byte property right after /chosen's FDT_BEGIN_NODE header.
  uint32_t nameoff = 0;
  if (!yd_fdt_find_or_add_string(fdt, capacity, prop_name, &nameoff)) return 0;
  const uint32_t cur_total = yd_be32(fdt + 4);
  off_strings = yd_be32(fdt + 12);
  size_struct = yd_be32(fdt + 36);

  const uint8_t *p = fdt + off_struct;
  const uint8_t *const end = p + size_struct;
  int depth = 0;
  uint32_t insert_off = 0;
  while (p + 4 <= end) {
    const uint32_t token = yd_be32(p);
    p += 4;
    if (token == 1u) {
      const char *nname = (const char *)p;
      p += (yd_strlen(nname) + 4u) & ~3u;
      if (++depth == 2 && yd_begins(nname, "chosen") && (!nname[6] || nname[6] == '@')) {
        insert_off = (uint32_t)(p - fdt);
        break;
      }
    } else if (token == 2u) {
      --depth;
    } else if (token == 3u) {
      if (p + 8 > end) return 0;
      const uint32_t len = yd_be32(p);
      p += 8u + ((len + 3u) & ~3u);
    } else if (token == 9u) {
      break;
    } else if (token != 4u) {
      return 0;
    }
  }
  if (!insert_off) return 0;

  const uint32_t prop_bytes = 20u;   // token(4) + len(4) + nameoff(4) + u64(8)
  if (cur_total + prop_bytes > capacity) return 0;
  yd_memmove(fdt + insert_off + prop_bytes, fdt + insert_off, cur_total - insert_off);
  yd_put_be32(fdt + insert_off + 0u, 3u);
  yd_put_be32(fdt + insert_off + 4u, 8u);
  yd_put_be32(fdt + insert_off + 8u, nameoff);
  yd_put_be64(fdt + insert_off + 12u, value);
  yd_put_be32(fdt + 4, cur_total + prop_bytes);
  yd_put_be32(fdt + 12, off_strings + prop_bytes);
  yd_put_be32(fdt + 36, size_struct + prop_bytes);
  return 1;
}

static inline int yudi_fdt_set_initrd(uint8_t *fdt, uint32_t capacity, uint64_t initrd_start, uint64_t initrd_end) {
  if (initrd_end <= initrd_start) return 0;
  return yd_fdt_set_chosen_u64(fdt, capacity, "linux,initrd-start", initrd_start) &&
         yd_fdt_set_chosen_u64(fdt, capacity, "linux,initrd-end", initrd_end);
}

// Copies `given` FDT to a safe non-overlapping staging buffer and updates /chosen/linux,initrd-start..end
// BEFORE inflating a large payload into PAYLOAD_BASE (prevents clobbering ABL FDT if ABL placed it inside
// [0xC0000000, 0xCBC00000)).
static inline int yudi_prepare_fdt_before_inflate(const uint8_t *given, uint8_t *fdt_dst, uint32_t dst_capacity,
                                                  uint64_t payload_base, uint64_t payload_bytes,
                                                  uint32_t *out_fdt_len) {
  const uint32_t fdt_len = yd_fdt_bytes(given);
  if (!fdt_len || !fdt_dst || fdt_len + 4096u > dst_capacity) return 0;
  yd_memmove(fdt_dst, given, fdt_len);
  if (!yudi_fdt_set_initrd(fdt_dst, dst_capacity, payload_base, payload_base + payload_bytes)) return 0;
  if (out_fdt_len) *out_fdt_len = yd_fdt_bytes(fdt_dst);
  return 1;
}

// Patches a fixed-width "yudi.wish=<spaces>" slot inside an inflated PONGFAT1 image
// and recomputes PONGFAT1 IEEE CRC32 at header[24..27] (exact match with PongBootMemoryDxe.c:283).
static inline int yudi_pongfat_patch_wish(uint8_t *buf, uint64_t len, const char *wish) {
  if (!buf || !wish || len < 4096u + 512u) return 0;
  static const char magic[8] = {'P','O','N','G','F','A','T','1'};
  for (unsigned i = 0; i < 8; ++i) {
    if (buf[i] != (uint8_t)magic[i]) return 0;
  }
  const uint32_t ver = yd_le32(buf + 8);
  const uint32_t hdr_len = yd_le32(buf + 12);
  const uint64_t fat_len = yd_le64(buf + 16);
  if (ver != 1u || hdr_len != 4096u || fat_len < 512u || (fat_len & 511u) || (uint64_t)hdr_len + fat_len > len) {
    return 0;
  }
  uint8_t *fat = buf + hdr_len;
  static const char needle[] = "yudi.wish=";
  const uint32_t nlen = 10u;
  const uint32_t wlen = yd_strlen(wish);
  int patched = 0;
  for (uint64_t i = 0; i + nlen < fat_len; ++i) {
    uint32_t k = 0;
    while (k < nlen && fat[i + k] == (uint8_t)needle[k]) ++k;
    if (k != nlen) continue;
    uint64_t slot_start = i + nlen;
    uint64_t slot_end = slot_start;
    while (slot_end < fat_len && fat[slot_end] != '\n' && fat[slot_end] != '\r' &&
           fat[slot_end] != '"' && fat[slot_end] != '\'' && fat[slot_end] != 0) {
      ++slot_end;
    }
    const uint64_t slot_len = slot_end - slot_start;
    if (wlen > slot_len) return 0;
    for (uint64_t j = 0; j < slot_len; ++j) {
      fat[slot_start + j] = (j < wlen) ? (uint8_t)wish[j] : (uint8_t)' ';
    }
    patched = 1;
    break;
  }
  if (!patched) return 0;
  const uint32_t crc = inf_crc32(fat, fat_len);
  yd_put_le32(buf + 24, crc);
  return 1;
}

static inline int yudi_charging_mode(const char *text, uint32_t bytes) {
  static const char mode[] = "androidboot.mode";
  static const char value[] = "charger";
  if (!text) return 0;
  for (uint32_t i = 0; i + (sizeof(mode) - 1u) + (sizeof(value) - 1u) <= bytes; ++i) {
    if (!yd_begins(text + i, mode)) continue;
    uint32_t j = i + (uint32_t)(sizeof(mode) - 1u);
    while (j < bytes && (text[j] == ' ' || text[j] == '=' || text[j] == '"')) ++j;
    if (j + (sizeof(value) - 1u) <= bytes && yd_begins(text + j, value)) return 1;
  }
  return 0;
}

#endif
