// SPDX-License-Identifier: BSD-2-Clause-Patent
// Hardware-verified freestanding Novatek NT36532 flashless cascade SPI4 touch driver
// for Xiaomi Pad 6 Max 14 (yudi, SM8475), ported directly from installer/kernel/yudi_nt36532.c:
//   - Correct NT36532 SPI polarity: WRITE sets bit 7 ((addr & 0x7f) | 0x80),
//     READ clears bit 7 (addr & 0x7f) + 1 dummy byte (rx[2..]).
//   - Full flashless cascade firmware upload (chip trim 0x1fb104 == 0x32 0x65 0x03,
//     SW_RST_SIF 0x1fb43e = 0x69, ILM/DLM + cascade SRAM partition writes,
//     TX_AUTO_COPY_EN 0x1fc925, HOST_CMD 0xae, BOOT_RDY 0x1fb50d = 1, RESET_COMPLETE 0xa0..0xaf).
//   - Verified yudi gRot=1 landscape 2880x1800 coordinate transform (x = sy, y = 1799 - sx).
//   - Graceful fallback to Volume/Power keys + auto-boot timer when touch_fw is absent or IC fails.
#ifndef YUDI_START_TOUCH_H
#define YUDI_START_TOUCH_H
#include <stdint.h>
#include <stddef.h>
#include "StartMenuArt.h"

enum tp_pin { TP_MISO = 0, TP_MOSI = 1, TP_CLK = 2, TP_CS = 3, TP_PINS = 4 };

#ifndef YUDI_START_TOUCH_HOST_TEST
static void tp_set(enum tp_pin pin, int high);
static unsigned tp_get(enum tp_pin pin);
static void tp_half(void);
static int tp_busy(unsigned ms);
#else
static int yudi_spi_host_xfer(const uint8_t *out, uint8_t *in, size_t bytes);
static int tp_busy(unsigned ms);
#endif

enum {
  YD_NVT_EVENT_BUF        = 0x125800u,
  YD_NVT_ENG_RST          = 0x7fff80u,
  YD_NVT_CHIP_VER_TRIM    = 0x1fb104u,
  YD_NVT_SW_RST_SIF       = 0x1fb43eu,
  YD_NVT_G_ILM_CRC        = 0x1fb500u,
  YD_NVT_G_DLM_CRC        = 0x1fb504u,
  YD_NVT_BOOT_RDY         = 0x1fb50du,
  YD_NVT_ILM_LEN          = 0x1fb518u,
  YD_NVT_ILM_DES          = 0x1fb528u,
  YD_NVT_DLM_DES          = 0x1fb52cu,
  YD_NVT_DLM_LEN          = 0x1fb530u,
  YD_NVT_CRC_ERR_FLAG     = 0x1fb535u,
  YD_NVT_TX_AUTO_COPY_EN  = 0x1fc925u,
  YD_NVT_EVENT_HOST_CMD   = 0x50u,
  YD_NVT_EVENT_FW_STATUS  = 0x51u,
  YD_NVT_EVENT_RST_DONE   = 0x60u,
  YD_NVT_EVENT_FW_INFO    = 0x78u,
  YD_NVT_RST_INIT         = 0xa0u,
  YD_NVT_RST_REK          = 0xa1u,
  YD_NVT_RST_MAX          = 0xafu,
  YD_NVT_CHUNK            = 1024u,
  YD_NVT_MAX_PARTS        = 64u
};

struct yudi_nvt_part {
  uint32_t bin;
  uint32_t sram;
  uint32_t size;
  uint32_t crc;
};

static struct {
  int ready;
  int cascade_hdr;
  unsigned part_count;
  uint32_t span_x;
  uint32_t span_y;
  struct yudi_nvt_part parts[YD_NVT_MAX_PARTS];
  uint8_t tx[YD_NVT_CHUNK + 8];
  uint8_t rx[YD_NVT_CHUNK + 8];
} yudi_touch;

static inline uint32_t yudi_nvt_le32(const uint8_t *p) {
  return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int yudi_spi_xfer(const uint8_t *out, uint8_t *in, size_t bytes) {
#ifdef YUDI_START_TOUCH_HOST_TEST
  return yudi_spi_host_xfer(out, in, bytes);
#else
  int gone = tp_busy(0);
  if (gone) return gone;
  tp_set(TP_CS, 0);
  for (unsigned i = 0; i < 16u; ++i) tp_half();
  for (size_t i = 0; i < bytes; ++i) {
    if (!(i & 511u) && (gone = tp_busy(0))) break;
    unsigned got = 0;
    for (unsigned bit = 0x80u; bit; bit >>= 1) {
      tp_set(TP_MOSI, (out[i] & bit) != 0);
      tp_half();
      tp_set(TP_CLK, 1);
      if (in) got = (got << 1) | tp_get(TP_MISO);
      tp_half();
      tp_set(TP_CLK, 0);
    }
    if (in) in[i] = (uint8_t)got;
  }
  tp_half();
  tp_set(TP_CS, 1);
  for (unsigned i = 0; i < 16u; ++i) tp_half();
  return gone;
#endif
}

static int yudi_nvt_set_page(uint32_t addr) {
  uint8_t cmd[3] = {0xffu, (uint8_t)((addr >> 15) & 0xffu), (uint8_t)((addr >> 7) & 0xffu)};
  return yudi_spi_xfer(cmd, (uint8_t *)0, 3u);
}

// NT36532 SPI WRITE: bit 7 SET on offset byte ((addr & 0x7f) | 0x80)
static int yudi_nvt_write(uint32_t addr, const uint8_t *data, size_t len) {
  if (!len || len > YD_NVT_CHUNK) return 1;
  if (yudi_nvt_set_page(addr)) return 1;
  yudi_touch.tx[0] = (uint8_t)((addr & 0x7fu) | 0x80u);
  for (size_t i = 0; i < len; ++i) yudi_touch.tx[1u + i] = data[i];
  return yudi_spi_xfer(yudi_touch.tx, (uint8_t *)0, len + 1u);
}

static int yudi_nvt_write8(uint32_t addr, uint8_t val) {
  return yudi_nvt_write(addr, &val, 1u);
}

static int yudi_nvt_write3(uint32_t addr, uint32_t v) {
  uint8_t b[3] = {(uint8_t)(v & 0xffu), (uint8_t)((v >> 8) & 0xffu), (uint8_t)((v >> 16) & 0xffu)};
  return yudi_nvt_write(addr, b, 3u);
}

static int yudi_nvt_write4(uint32_t addr, uint32_t v) {
  uint8_t b[4] = {(uint8_t)(v & 0xffu), (uint8_t)((v >> 8) & 0xffu),
                  (uint8_t)((v >> 16) & 0xffu), (uint8_t)((v >> 24) & 0xffu)};
  return yudi_nvt_write(addr, b, 4u);
}

// NT36532 SPI READ: bit 7 CLEARED on offset byte (addr & 0x7f) + 1 dummy byte; payload at rx[2..]
static int yudi_nvt_read(uint32_t addr, uint8_t *buf, size_t len) {
  if (!len || len > YD_NVT_CHUNK) return 1;
  if (yudi_nvt_set_page(addr)) return 1;
  yudi_touch.tx[0] = (uint8_t)(addr & 0x7fu);
  for (size_t i = 1u; i < len + 2u; ++i) yudi_touch.tx[i] = 0u;
  if (yudi_spi_xfer(yudi_touch.tx, yudi_touch.rx, len + 2u)) return 1;
  for (size_t i = 0; i < len; ++i) buf[i] = yudi_touch.rx[i + 2u];
  return 0;
}

static void yudi_nvt_stop_crc_reboot(void) {
  uint8_t flag = 0, after = 0, id[4] = {0};
  (void)yudi_nvt_read(YD_NVT_CRC_ERR_FLAG, &flag, 1u);
  (void)yudi_nvt_read(YD_NVT_CHIP_VER_TRIM, id, sizeof(id));
  const int in_loop = (id[0] == 0xfcu) || (id[0] == 0xffu && id[1] == 0xffu && id[2] == 0xffu);
  if (flag == 0xa5u && !in_loop) return;
  for (unsigned tries = 0; tries < 5u; ++tries) {
    (void)yudi_nvt_write8(YD_NVT_SW_RST_SIF, 0xaau);
    (void)yudi_nvt_write8(YD_NVT_SW_RST_SIF, 0xaau);
    if (tp_busy(1u)) return;
    (void)yudi_nvt_write8(YD_NVT_CRC_ERR_FLAG, 0xa5u);
    if (!yudi_nvt_read(YD_NVT_CRC_ERR_FLAG, &after, 1u) && after == 0xa5u) break;
  }
}

static int yudi_nvt_identify(void) {
  uint8_t wr[7] = {(uint8_t)((YD_NVT_CHIP_VER_TRIM & 0x7fu) | 0x80u), 0, 0, 0, 0, 0, 0};
  uint8_t id[6] = {0};
  (void)yudi_nvt_write8(YD_NVT_ENG_RST, 0x5au);
  if (tp_busy(11u)) return 1;
  for (unsigned retry = 0; retry < 5u; ++retry) {
    yudi_nvt_stop_crc_reboot();
    (void)yudi_nvt_write8(YD_NVT_SW_RST_SIF, 0x69u);
    if (tp_busy(5u)) return 1;
    if (yudi_nvt_set_page(YD_NVT_CHIP_VER_TRIM)) continue;
    if (yudi_spi_xfer(wr, (uint8_t *)0, sizeof(wr))) continue;
    if (yudi_nvt_read(YD_NVT_CHIP_VER_TRIM, id, sizeof(id))) continue;
    if (id[3] == 0x32u && id[4] == 0x65u && id[5] == 0x03u) return 0;
    if (tp_busy(10u)) return 1;
  }
  return 1;
}

static int yudi_nvt_parse_image(const uint8_t *fw, size_t size) {
  if (!fw || size < 0x40u) return 1;
  const uint32_t end = yudi_nvt_le32(fw);
  if (end < 0x30u || end > size) return 1;
  yudi_touch.cascade_hdr = (fw[0x20] & 0x02u) != 0;
  unsigned info = 0, overlay = 0;
  if (yudi_touch.cascade_hdr) {
    for (uint32_t pos = 0x30u; pos < end / 2u; pos += 0x10u) ++info;
    ++info;
  } else {
    for (uint32_t pos = 0x30u; pos < end; pos += 0x10u) ++info;
  }
  if (fw[0x28] & 0x10u) overlay = fw[0x28] & 0x0fu;
  yudi_touch.part_count = 2u + info + overlay;
  if (yudi_touch.part_count > YD_NVT_MAX_PARTS) return 1;

  int found_hdr = 0;
  for (unsigned i = 0; i < yudi_touch.part_count; ++i) {
    struct yudi_nvt_part *p = &yudi_touch.parts[i];
    if (i < 2u) {
      p->bin = yudi_nvt_le32(fw + 12u * i);
      p->sram = yudi_nvt_le32(fw + 12u * i + 4u);
      p->size = yudi_nvt_le32(fw + 12u * i + 8u);
      p->crc = yudi_nvt_le32(fw + 0x18u + 4u * i);
    } else {
      uint32_t pos;
      if (i < 2u + info) {
        pos = !found_hdr ? (0x30u + 0x10u * (i - 2u))
                         : (yudi_touch.cascade_hdr ? (end - 0x10u) : (0x30u + 0x10u * (i - 2u)));
      } else {
        pos = yudi_touch.parts[1].bin + 0x10u * (i - 2u - info);
      }
      if ((uint64_t)pos + 16u > size) return 1;
      p->sram = yudi_nvt_le32(fw + pos);
      p->size = yudi_nvt_le32(fw + pos + 4u);
      p->bin = yudi_nvt_le32(fw + pos + 8u);
      p->crc = yudi_nvt_le32(fw + pos + 12u);
      if (i < 2u + info && p->bin < end && p->size != 0u) found_hdr = 1;
    }
    if ((uint64_t)p->bin + p->size > size) return 1;
  }
  return (yudi_touch.parts[0].size != 0u && yudi_touch.parts[1].size != 0u) ? 0 : 1;
}

static int yudi_nvt_wait_reset_state(uint8_t want, unsigned polls) {
  uint8_t b[5] = {0};
  for (unsigned i = 0; i <= polls; ++i) {
    if (!yudi_nvt_read(YD_NVT_EVENT_BUF + YD_NVT_EVENT_RST_DONE, b, sizeof(b)) &&
        b[0] >= want && b[0] <= YD_NVT_RST_MAX) {
      return 0;
    }
    if (tp_busy(10u)) return 1;
  }
  return 1;
}

static int yudi_nvt_download_firmware(const uint8_t *fw, size_t size) {
  static const uint8_t clear_reset[6] = {0};
  static const uint8_t crc_cmd[2] = {0xaeu, 0x00u};

  for (unsigned attempt = 0; attempt < 3u; ++attempt) {
    yudi_nvt_stop_crc_reboot();
    (void)yudi_nvt_write8(YD_NVT_SW_RST_SIF, 0x69u);
    if (tp_busy(5u)) return 1;
    if (yudi_nvt_write3(YD_NVT_ILM_DES, yudi_touch.parts[0].sram) ||
        yudi_nvt_write3(YD_NVT_ILM_LEN, yudi_touch.parts[0].size) ||
        yudi_nvt_write4(YD_NVT_G_ILM_CRC, yudi_touch.parts[0].crc) ||
        yudi_nvt_write3(YD_NVT_DLM_DES, yudi_touch.parts[1].sram) ||
        yudi_nvt_write3(YD_NVT_DLM_LEN, yudi_touch.parts[1].size) ||
        yudi_nvt_write4(YD_NVT_G_DLM_CRC, yudi_touch.parts[1].crc)) {
      continue;
    }
    if (yudi_touch.cascade_hdr && yudi_nvt_write8(YD_NVT_TX_AUTO_COPY_EN, 0x56u)) continue;

    int fail = 0;
    for (unsigned i = 0; i < yudi_touch.part_count && !fail; ++i) {
      uint32_t left = yudi_touch.parts[i].size;
      uint32_t sram = yudi_touch.parts[i].sram;
      uint32_t bin = yudi_touch.parts[i].bin;
      if (!left) continue;
      if ((uint64_t)bin + left + 1u <= size) ++left;
      while (left) {
        const uint32_t n = left < YD_NVT_CHUNK ? left : YD_NVT_CHUNK;
        if (yudi_nvt_write(sram, fw + bin, n)) { fail = 1; break; }
        sram += n;
        bin += n;
        left -= n;
      }
    }
    if (fail) continue;

    if (yudi_touch.cascade_hdr) {
      uint8_t busy = 0xffu;
      for (unsigned wait = 0; wait < 200u && busy; ++wait) {
        if (yudi_nvt_read(YD_NVT_TX_AUTO_COPY_EN, &busy, 1u)) { busy = 0xffu; break; }
        if (busy && tp_busy(1u)) return 1;
      }
      if (busy) continue;
    }

    if (yudi_nvt_write(YD_NVT_EVENT_BUF + YD_NVT_EVENT_RST_DONE, clear_reset, sizeof(clear_reset)) ||
        yudi_nvt_write(YD_NVT_EVENT_BUF + YD_NVT_EVENT_HOST_CMD, crc_cmd, sizeof(crc_cmd)) ||
        yudi_nvt_write8(YD_NVT_BOOT_RDY, 1u)) {
      continue;
    }
    if (tp_busy(5u)) return 1;
    if (!yudi_nvt_wait_reset_state(YD_NVT_RST_INIT, 60u)) return 0;
  }
  return 1;
}

// Initializes flashless NT36532 from start_table.touch_fw. Returns 0 on ready, non-zero to fall back to keys.
static int touch_begin(const uint8_t *firmware, size_t bytes) {
  yudi_touch.ready = 0;
  yudi_touch.span_x = 18000u;
  yudi_touch.span_y = 28800u;
  if (!firmware || bytes < 0x40u) return 1;
  if (yudi_nvt_identify()) return 2;
  if (yudi_nvt_parse_image(firmware, bytes)) return 3;
  if (yudi_nvt_download_firmware(firmware, bytes)) return 4;

  (void)yudi_nvt_wait_reset_state(YD_NVT_RST_REK, 30u);
  uint8_t info[38] = {0};
  for (unsigned i = 0; i < 4u; ++i) {
    if (!yudi_nvt_read(YD_NVT_EVENT_BUF + YD_NVT_EVENT_FW_INFO, info, sizeof(info)) &&
        (uint8_t)(info[0] + info[1]) == 0xffu) {
      uint32_t rx = ((uint32_t)info[4] << 8) | info[5];
      uint32_t ry = ((uint32_t)info[6] << 8) | info[7];
      if ((rx >= 1700u && rx <= 1900u && ry >= 2700u && ry <= 3100u) ||
          (rx >= 2700u && rx <= 3100u && ry >= 1700u && ry <= 1900u)) {
        rx *= 10u;
        ry *= 10u;
      }
      if ((rx >= 17000u && rx <= 19000u && ry >= 27000u && ry <= 31000u) ||
          (rx >= 27000u && rx <= 31000u && ry >= 17000u && ry <= 19000u)) {
        yudi_touch.span_x = rx;
        yudi_touch.span_y = ry;
      }
      break;
    }
    if (tp_busy(10u)) return 5;
  }
  // Clear EVENT_FW_STATUS handshake so NT36532 does not watchdog-reset ~18 s after boot
  uint8_t zero = 0, st = 0xffu;
  for (unsigned i = 0; i < 10u; ++i) {
    if (!yudi_nvt_write(YD_NVT_EVENT_BUF + YD_NVT_EVENT_FW_STATUS, &zero, 1u) &&
        !yudi_nvt_read(YD_NVT_EVENT_BUF + YD_NVT_EVENT_FW_STATUS, &st, 1u) && st == 0u) {
      break;
    }
    if (tp_busy(5u)) return 5;
  }
  yudi_touch.ready = 1;
  return 0;
}

// Reads first active finger with verified yudi gRot=1 landscape 2880x1800 transform:
//   sx = rx * 1799 / (span_x - 1); sy = ry * 2879 / (span_y - 1); *x = sy; *y = 1799 - sx;
static int touch_finger(unsigned *x, unsigned *y) {
  if (!yudi_touch.ready) return 0;
  uint8_t pt[65];
  if (yudi_nvt_read(YD_NVT_EVENT_BUF, pt, sizeof(pt))) return 0;
  const uint32_t span_x = yudi_touch.span_x > 1u ? yudi_touch.span_x : 18000u;
  const uint32_t span_y = yudi_touch.span_y > 1u ? yudi_touch.span_y : 28800u;
  for (unsigned i = 0; i < 10u; ++i) {
    const uint8_t *t = pt + 6u * i;
    const unsigned id = t[0] >> 3;
    const unsigned st = t[0] & 7u;
    if (id == 0u || id > 10u || (st != 1u && st != 2u)) continue;
    uint32_t rx = ((uint32_t)t[1] << 8) | t[2];
    uint32_t ry = ((uint32_t)t[3] << 8) | t[4];
    if (!rx && !ry) continue;
    if (rx >= span_x) rx = span_x - 1u;
    if (ry >= span_y) ry = span_y - 1u;
    const uint32_t sx = (uint32_t)(((uint64_t)rx * (SM_HEIGHT - 1u)) / (span_x - 1u));
    const uint32_t sy = (uint32_t)(((uint64_t)ry * (SM_WIDTH - 1u)) / (span_y - 1u));
    *x = sy;
    *y = (SM_HEIGHT - 1u) - sx;
    return 1;
  }
  return 0;
}

#endif
