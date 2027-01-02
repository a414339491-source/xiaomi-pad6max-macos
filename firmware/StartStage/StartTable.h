// SPDX-License-Identifier: BSD-2-Clause-Patent
// YDSTART1 boot-image descriptor placed at offset 0x40 of the StartStage ARM64 Image
// by scripts/yudi_start_image.py. Offsets count from byte 0 of the unpacked image;
// bytes == 0 means the payload is absent.
#ifndef YUDI_START_TABLE_H
#define YUDI_START_TABLE_H

#define START_MAGIC 0x3154524154534459ull   // "YDSTART1" little-endian

struct start_part {
  unsigned long long at;
  unsigned long long bytes;
};

struct start_table {
  unsigned long long magic;
  unsigned long long bytes;         // total unpacked image size (incl. Android runtime tail)
  struct start_part uefi;           // offset +16: BootShim + SILICIUM_UEFI.fd (also fault fallback)
  struct start_part macos;          // gzip-compressed macOS PONGFAT1 payload
  unsigned long long macosBytes;    // uncompressed macOS PONGFAT1 size
  struct start_part setup;          // gzip-compressed yudi-installer PONGFAT1 payload
  unsigned long long setupBytes;    // uncompressed setup PONGFAT1 size
  struct start_part android;        // stock Android GKI ARM\x64 Image (bytes = runtime image_size)
  struct start_part keep;           // stock Android boot metadata for byte-exact android_boot()
  struct start_part touch_fw;       // optional runtime-harvested NT36532 touch firmware
  struct start_part about;          // JSON metadata: version, default_system, timeout_s, layout
  unsigned int default_system;      // 0 = macOS, 1 = Android
  unsigned int timeout_ms;          // auto-boot countdown in ms (default 5000, 0 = disabled)
  char cmdline[1024];               // optional extra bootargs
};

#endif
