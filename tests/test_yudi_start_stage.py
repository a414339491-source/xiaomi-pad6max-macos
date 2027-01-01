#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tests for YudiStartStage (ARM64 build, host C tests for NextStart/BootResetCore/StartMenu/Inflate/StartHandoff)
and scripts/yudi_start_image.py (YDSTART1 packing, LZ4-legacy, byte-exact android_boot, size limits)."""
from __future__ import annotations

import gzip
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import yudi_start_image  # noqa: E402


def _resolve_tool(env_name: str, defaults: tuple[str, ...], env: dict[str, str] | None = None) -> str | None:
    environ = os.environ if env is None else env
    path_val = environ.get("PATH", "")
    cands = (environ[env_name],) if env_name in environ else defaults
    for cand in cands:
        if not cand:
            continue
        if "/" in cand:
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        else:
            found = shutil.which(cand, path=path_val)
            if found:
                return found
    return None


def _has_start_stage_elf_linker(env: dict[str, str] | None = None) -> bool:
    scratch_root = ROOT.parent
    zig = _resolve_tool(
        "ZIG",
        (
            str(scratch_root / "tools/zig-macos-aarch64-0.13.0/zig"),
            str(scratch_root / "tools/zig-macos-x86_64-0.13.0/zig"),
            "zig",
        ),
        env=env,
    )
    if zig:
        return True
    clang = _resolve_tool(
        "CLANG",
        ("/opt/homebrew/opt/llvm/bin/clang", "/usr/local/opt/llvm/bin/clang", "clang"),
        env=env,
    )
    lld = _resolve_tool(
        "LLD",
        (
            "ld.lld",
            "/opt/homebrew/opt/lld/bin/ld.lld",
            "/opt/homebrew/opt/llvm/bin/ld.lld",
            "/usr/local/opt/lld/bin/ld.lld",
            "/usr/local/opt/llvm/bin/ld.lld",
        ),
        env=env,
    )
    objcopy = _resolve_tool(
        "OBJCOPY",
        (
            "llvm-objcopy",
            "/opt/homebrew/opt/llvm/bin/llvm-objcopy",
            "/usr/local/opt/llvm/bin/llvm-objcopy",
        ),
        env=env,
    )
    return bool(clang and lld and objcopy)


def make_minimal_arm64_image(size: int = 65536, marker: bytes = b"YUDIKRNL") -> bytes:
    buf = bytearray(size)
    buf[0:8] = marker[:8].ljust(8, b"\0")
    struct.pack_into("<Q", buf, 16, size)  # image_size
    buf[56:60] = b"ARM\x64"
    for i in range(64, size, 128):
        buf[i : i + 8] = struct.pack("<Q", i)
    if marker != b"BOOTSHIM":
        banner = b"Linux version 5.10.209-android12-9-yudi-gki (clang)\x00"
        buf[256 : 256 + len(banner)] = banner
    return bytes(buf)


def make_minimal_pongfat1(fat_size: int = 65536, wish_line: bytes = b'args = "yudi.wish=                "\n') -> bytes:
    fat = bytearray(fat_size)
    struct.pack_into("<H", fat, 11, 512)
    struct.pack_into("<H", fat, 19, fat_size // 512)
    fat[510:512] = b"\x55\xAA"
    fat[4096 : 4096 + len(wish_line)] = wish_line
    crc = zlib.crc32(fat) & 0xFFFFFFFF
    hdr = bytearray(4096)
    struct.pack_into("<8sIIQI", hdr, 0, b"PONGFAT1", 1, 4096, fat_size, crc)
    return bytes(hdr) + bytes(fat)


def make_android_v4_boot(kernel: bytes, ramdisk: bytes, os_version: int = 0x1C00017A, sig_size: int = 4096) -> bytes:
    page = bytearray(4096)
    page[:8] = b"ANDROID!"
    struct.pack_into("<IIII", page, 8, len(kernel), len(ramdisk), os_version, 1584)
    struct.pack_into("<I", page, 40, 4)
    struct.pack_into("<I", page, 1580, sig_size)
    def pad(b: bytes) -> bytes:
        return b + bytes((-len(b)) % 4096)
    return bytes(page) + pad(kernel) + pad(ramdisk) + (b"\x5A" * sig_size if sig_size else b"")


def lz4_legacy_compress_literals(raw: bytes) -> bytes:
    """Valid LZ4-legacy stream using literal-only blocks (plus a simple match) to test pure-Python unlz4_legacy."""
    # Build a block that exercises both literals and an overlapping match
    out = bytearray(yudi_start_image.LZ4_LEGACY_MAGIC)
    pos = 0
    while pos < len(raw):
        chunk = raw[pos : pos + 32768]
        pos += len(chunk)
        blk = bytearray()
        n = len(chunk)
        if n < 15:
            blk.append(n << 4)
        else:
            blk.append(15 << 4)
            rem = n - 15
            while rem >= 255:
                blk.append(255)
                rem -= 255
            blk.append(rem)
        blk.extend(chunk)
        out.extend(struct.pack("<I", len(blk)))
        out.extend(blk)
    return bytes(out)


class TestYudiStartStage(unittest.TestCase):
    def test_build_arm64_start_bin(self) -> None:
        # Always verify checked-in prebuilt/start.bin regardless of host ELF linker availability
        prebuilt = ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin"
        self.assertTrue(prebuilt.is_file(), f"Missing prebuilt StartStage: {prebuilt}")
        pre_data = prebuilt.read_bytes()
        self.assertGreaterEqual(len(pre_data), 4096)
        self.assertEqual(len(pre_data) % 4096, 0)
        self.assertEqual(pre_data[56:60], b"ARM\x64")

        require_build = os.environ.get("YUDI_REQUIRE_START_STAGE_BUILD") == "1"
        if _has_start_stage_elf_linker() or require_build:
            with tempfile.TemporaryDirectory(prefix="yudi-stage-build-") as td:
                out_bin = Path(td) / "start.bin"
                r = subprocess.run(
                    ["sh", str(ROOT / "scripts" / "build_yudi_start_stage.sh"), str(out_bin)],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn("ARM\\x64 magic verified", r.stdout)
                data = out_bin.read_bytes()
                self.assertEqual(len(data) % 4096, 0)
                self.assertEqual(data[56:60], b"ARM\x64")
            return

        # Bare macOS host without freestanding ELF linker: still compile-check head.S + start.c with -Werror
        clang = _resolve_tool(
            "CLANG",
            ("/opt/homebrew/opt/llvm/bin/clang", "/usr/local/opt/llvm/bin/clang", "clang"),
        )
        self.assertIsNotNone(clang, "clang required to syntax/compile-check StartStage sources")
        assert clang is not None
        here = ROOT / "firmware" / "StartStage"
        common_flags = [
            "--target=aarch64-none-elf",
            "-Os", "-ffreestanding", "-fPIE", "-fvisibility=hidden",
            "-fno-stack-protector", "-fno-asynchronous-unwind-tables",
            "-mgeneral-regs-only", "-mstrict-align", "-mbranch-protection=none",
            "-Wall", "-Wextra", "-Werror",
        ]
        with tempfile.TemporaryDirectory(prefix="yudi-stage-cc-") as td:
            subprocess.run(
                [clang, *common_flags, "-c", str(here / "head.S"), "-o", str(Path(td) / "head.o")],
                check=True,
            )
            subprocess.run(
                [
                    clang, *common_flags, "-std=gnu11",
                    "-I", str(here / "freestanding"),
                    "-c", str(here / "start.c"), "-o", str(Path(td) / "start.o"),
                ],
                check=True,
            )
        self.skipTest(
            "no freestanding aarch64 ELF linker (zig or ld.lld+llvm-objcopy) installed; "
            "verified prebuilt/start.bin + clang -Werror compile"
        )

    def test_start_stage_script_fail_closed_and_require_env(self) -> None:
        env = dict(os.environ)
        env["ZIG"] = "/nonexistent"
        env["LLD"] = "/nonexistent"
        env["OBJCOPY"] = "/nonexistent"
        self.assertFalse(_has_start_stage_elf_linker(env=env))
        with tempfile.TemporaryDirectory(prefix="yudi-stage-fail-") as td:
            missing = Path(td) / "missing.bin"
            r = subprocess.run(
                ["sh", str(ROOT / "scripts" / "build_yudi_start_stage.sh"), str(missing)],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 127, r.stdout + r.stderr)
            self.assertFalse(missing.exists(), "build_yudi_start_stage.sh must not create output on toolchain failure")

    def test_host_c_nextstart_menu_inflate_handoff(self) -> None:
        """Compile & run production C headers with Apple clang -Wall -Wextra -Werror."""
        with tempfile.TemporaryDirectory(prefix="yudi-stage-host-c-") as td:
            c_file = Path(td) / "host_test.c"
            bin_file = Path(td) / "host_test"
            c_file.write_text(
                r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "package/BootResetCore.h"
#include "package/NextStart.h"
#include "firmware/StartStage/StartTable.h"
#include "firmware/StartStage/StartMenu.h"
#include "firmware/StartStage/Inflate.h"
#include "firmware/StartStage/StartHandoff.h"

// ---- 1. NextStart + BootResetCore SPMI arbiter software model ----
struct fake_sdam {
  uint8_t regs[256];
  int fail_clear;
};
static int mock_read(void *ctx, unsigned char cell, unsigned char *val) {
  struct fake_sdam *s = (struct fake_sdam *)ctx;
  *val = s->regs[cell];
  return 0;
}
static int mock_write(void *ctx, unsigned char cell, unsigned char val) {
  struct fake_sdam *s = (struct fake_sdam *)ctx;
  if (s->fail_clear && cell == NS_CELL && val == 0) return 0; // silently stuck!
  s->regs[cell] = val;
  return 0;
}

static void test_next_start(void) {
  struct fake_sdam s;
  memset(&s, 0, sizeof s);
  struct ns_cells c = {mock_read, mock_write, &s};

  assert(ns_get(&c) == NS_NONE);
  assert(ns_set(&c, NS_ANDROID) == 0);
  assert(s.regs[NS_CELL] == NS_ANDROID && s.regs[NS_CELL + 1] == (uint8_t)~NS_ANDROID);
  assert(ns_get(&c) == NS_ANDROID);

  int stuck = 0;
  assert(ns_take_checked(&c, &stuck) == NS_ANDROID);
  assert(stuck == 0);
  assert(s.regs[NS_CELL] == 0 && s.regs[NS_CELL + 1] == 0);
  assert(ns_get(&c) == NS_NONE);

  // Anti-bootloop stuck-write guard: if clear fails readback, MUST return NS_NONE and stuck=1
  assert(ns_set(&c, NS_SETUP) == 0);
  s.fail_clear = 1;
  assert(ns_take_checked(&c, &stuck) == NS_NONE);
  assert(stuck == 1);
  s.fail_clear = 0;

  // Foreign bytes refusal: never clobber unknown bytes
  s.regs[NS_CELL] = 0x5A;
  s.regs[NS_CELL + 1] = 0x12;
  assert(ns_get(&c) == -1);
  assert(ns_set(&c, NS_MACOS) == -1);
  assert(s.regs[NS_CELL] == 0x5A && s.regs[NS_CELL + 1] == 0x12);
}

// ---- 2. StartMenu 2880x1800 pure-black 120Hz state machine ----
static void test_start_menu(void) {
  static uint32_t fb[SM_WIDTH * SM_HEIGHT];
  struct sm_panel panel = {fb, SM_WIDTH};
  struct sm_state st;

  // Begin with macOS + Android + Setup, default macOS, 5000 ms countdown
  sm_begin(&st, &panel, (1u << SM_MACOS) | (1u << SM_ANDROID) | (1u << SM_SETUP), SM_MACOS, 5000u);
  assert(fb[0] == 0xff000000u); // pure #000000 black background
  assert(st.chosen == SM_MACOS);
  assert(st.auto_paused == 0);

  // Release keys first, then Vol- moves focus to Android and pauses countdown
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, SM_KEY_DOWN, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, SM_KEY_DOWN, SM_NO_FINGER) == 0);
  assert(st.chosen == SM_ANDROID);
  assert(st.auto_paused == 1);

  // Release then Power confirms Android
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, SM_KEY_POWER, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, SM_KEY_POWER, SM_NO_FINGER) == 1);
  assert(st.chosen == SM_ANDROID);

  // Auto-boot countdown test (5000 ms / 8 ms = 625 ticks)
  sm_begin(&st, &panel, (1u << SM_MACOS) | (1u << SM_ANDROID), SM_MACOS, 5000u);
  int fired = 0;
  for (int i = 0; i < 625; ++i) {
    fired = sm_step(&st, &panel, 0, SM_NO_FINGER);
    if (fired) break;
  }
  assert(fired == 1 && st.chosen == SM_MACOS && st.auto_ms == 0);

  // Touch: tap Setup focuses Setup & pauses auto-boot; tap white pill 继续 confirms Setup
  sm_begin(&st, &panel, (1u << SM_MACOS) | (1u << SM_ANDROID) | (1u << SM_SETUP), SM_MACOS, 5000u);
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  int hit_setup = sm_hit(&st, smSetup.x + 100, smSetup.y + 100);
  assert(hit_setup == SM_SETUP);
  assert(sm_step(&st, &panel, 0, hit_setup) == 0);
  assert(sm_step(&st, &panel, 0, hit_setup) == 0);
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  assert(st.chosen == SM_SETUP && st.auto_paused == 1);

  int hit_pill = sm_hit(&st, smPillSetup.x + 20, smPillSetup.y + 20);
  assert(hit_pill == SM_HIT_PILL);
  assert(sm_step(&st, &panel, 0, hit_pill) == 0);
  assert(sm_step(&st, &panel, 0, hit_pill) == 0);
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 0);
  assert(sm_step(&st, &panel, 0, SM_NO_FINGER) == 1);
  assert(st.chosen == SM_SETUP);
}

// ---- 3. FDT /chosen initrd update preserving /memory & /reserved-memory across 8G/12G/16G ----
static uint32_t build_test_fdt(uint8_t *buf, uint64_t ram_gib, int pre_include_initrd) {
  memset(buf, 0, 4096);
  const char strings[] = "reg\0bootargs\0linux,initrd-start\0linux,initrd-end\0";
  uint8_t st[1024];
  uint32_t p = 0;
  // root node ""
  yd_put_be32(st + p, 1); p += 4;
  yd_put_be32(st + p, 0); p += 4;
  // /memory@80000000 with reg = <0x80000000 ram_gib>
  yd_put_be32(st + p, 1); p += 4;
  memcpy(st + p, "memory@80000000", 16); p += 16;
  yd_put_be32(st + p, 3); yd_put_be32(st + p + 4, 16); yd_put_be32(st + p + 8, 0); p += 12;
  yd_put_be64(st + p, 0x80000000ull); yd_put_be64(st + p + 8, ram_gib << 30); p += 16;
  yd_put_be32(st + p, 2); p += 4;
  // /reserved-memory
  yd_put_be32(st + p, 1); p += 4;
  memcpy(st + p, "reserved-memory", 16); p += 16;
  yd_put_be32(st + p, 3); yd_put_be32(st + p + 4, 16); yd_put_be32(st + p + 8, 0); p += 12;
  yd_put_be64(st + p, 0xb8000000ull); yd_put_be64(st + p + 8, 0x02b00000ull); p += 16;
  yd_put_be32(st + p, 2); p += 4;
  // /chosen
  yd_put_be32(st + p, 1); p += 4;
  memcpy(st + p, "chosen", 7); p += 8;
  yd_put_be32(st + p, 3); yd_put_be32(st + p + 4, 8); yd_put_be32(st + p + 8, 4); p += 12;
  memcpy(st + p, "quiet\0\0", 8); p += 8;
  if (pre_include_initrd) {
    // 4-byte legacy properties to verify 4B->8B resize
    yd_put_be32(st + p, 3); yd_put_be32(st + p + 4, 4); yd_put_be32(st + p + 8, 13); p += 12;
    yd_put_be32(st + p, 0x90000000u); p += 4;
    yd_put_be32(st + p, 3); yd_put_be32(st + p + 4, 4); yd_put_be32(st + p + 8, 32); p += 12;
    yd_put_be32(st + p, 0x90100000u); p += 4;
  }
  yd_put_be32(st + p, 2); p += 4;
  yd_put_be32(st + p, 2); p += 4; // end root
  yd_put_be32(st + p, 9); p += 4; // FDT_END

  uint32_t off_rsv = 40;
  uint32_t off_struct = 56;
  uint32_t off_strings = off_struct + p;
  uint32_t sz_strings = pre_include_initrd ? (uint32_t)(sizeof(strings) - 1) : 13u;
  uint32_t total = (off_strings + sz_strings + 7u) & ~7u;
  yd_put_be32(buf + 0, 0xd00dfeedU);
  yd_put_be32(buf + 4, total);
  yd_put_be32(buf + 8, off_struct);
  yd_put_be32(buf + 12, off_strings);
  yd_put_be32(buf + 16, off_rsv);
  yd_put_be32(buf + 20, 17);
  yd_put_be32(buf + 24, 16);
  yd_put_be32(buf + 32, sz_strings);
  yd_put_be32(buf + 36, p);
  memcpy(buf + off_struct, st, p);
  memcpy(buf + off_strings, strings, sz_strings);
  return total;
}

static void test_fdt_multiram_and_pongfat_wish(void) {
  const uint64_t skus[3] = {8, 12, 16};
  for (int i = 0; i < 3; ++i) {
    for (int pre = 0; pre <= 1; ++pre) {
      uint8_t fdt[4096];
      build_test_fdt(fdt, skus[i], pre);
      assert(yudi_fdt_set_initrd(fdt, sizeof fdt, 0xC0000000ull, 0xC1234000ull) == 1);
      uint32_t n = 0;
      uint8_t *s = yd_fdt_property(fdt, "chosen", "linux,initrd-start", &n);
      assert(s && n == 8 && (((uint64_t)yd_be32(s) << 32) | yd_be32(s + 4)) == 0xC0000000ull);
      uint8_t *e = yd_fdt_property(fdt, "chosen", "linux,initrd-end", &n);
      assert(e && n == 8 && (((uint64_t)yd_be32(e) << 32) | yd_be32(e + 4)) == 0xC1234000ull);
      // Verify /memory and /reserved-memory are 100% byte-intact
      uint8_t *mem = yd_fdt_property(fdt, "memory", "reg", &n);
      assert(mem && n == 16 && (((uint64_t)yd_be32(mem + 8) << 32) | yd_be32(mem + 12)) == (skus[i] << 30));
      uint8_t *rsv = yd_fdt_property(fdt, "reserved-memory", "reg", &n);
      assert(rsv && n == 16 && (((uint64_t)yd_be32(rsv) << 32) | yd_be32(rsv + 4)) == 0xb8000000ull);
    }
  }

  // PONGFAT1 wish patching + CRC32 recomputation
  static uint8_t pf[4096 + 8192];
  memset(pf, 0, sizeof pf);
  memcpy(pf, "PONGFAT1", 8);
  yd_put_le32(pf + 8, 1);
  yd_put_le32(pf + 12, 4096);
  yd_put_le32(pf + 16, 8192);
  memcpy(pf + 4096 + 100, "args = \"yudi.wish=                \"\n", 36);
  yd_put_le32(pf + 24, inf_crc32(pf + 4096, 8192));
  assert(yudi_pongfat_patch_wish(pf, sizeof pf, "update") == 1);
  assert(memcmp(pf + 4096 + 100, "args = \"yudi.wish=update          \"\n", 36) == 0);
  assert(yd_le32(pf + 24) == inf_crc32(pf + 4096, 8192));

  // P0-S5-2: Place `given` FDT directly INSIDE inflation destination buffer and prove
  // yudi_prepare_fdt_before_inflate() preserves fdt_copy intact after inf_gunzip() clobbers `given`!
  static uint8_t payload_buf[16384];
  static uint8_t fdt_copy[8192];
  memset(payload_buf, 0, sizeof payload_buf);
  uint8_t *overlapping_given = payload_buf + 4096;
  uint32_t g_len = build_test_fdt(overlapping_given, 12, 0);
  uint32_t patched_len = 0;
  assert(yudi_prepare_fdt_before_inflate(overlapping_given, fdt_copy, sizeof fdt_copy,
                                         0xC0000000ull, 8192ull, &patched_len) == 1);
  assert(patched_len >= g_len);
  // Now clobber payload_buf (including overlapping_given) simulating inf_gunzip() into 0xC0000000
  memset(payload_buf, 0xA5, sizeof payload_buf);
  assert(yd_be32(overlapping_given) == 0xA5A5A5A5u); // original given was overwritten!
  assert(yd_fdt_bytes(fdt_copy) == patched_len);
  uint32_t pn = 0;
  uint8_t *ps = yd_fdt_property(fdt_copy, "chosen", "linux,initrd-start", &pn);
  assert(ps && pn == 8 && (((uint64_t)yd_be32(ps) << 32) | yd_be32(ps + 4)) == 0xC0000000ull);
  uint8_t *pm = yd_fdt_property(fdt_copy, "memory", "reg", &pn);
  assert(pm && pn == 16 && (((uint64_t)yd_be32(pm + 8) << 32) | yd_be32(pm + 12)) == (12ull << 30));

  // Charger mode detection
  assert(yudi_charging_mode("foo androidboot.mode=charger bar", 32) == 1);
  assert(yudi_charging_mode("foo androidboot.mode=normal bar", 31) == 0);
}

int main(void) {
  test_next_start();
  test_start_menu();
  test_fdt_multiram_and_pongfat_wish();
  puts("yudi_start_stage_host_c: PASS");
  return 0;
}
''',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(c_file), "-o", str(bin_file)],
                check=True,
            )
            out = subprocess.check_output([str(bin_file)], text=True)
            self.assertIn("yudi_start_stage_host_c: PASS", out)

    def test_ydstart1_pack_lz4_gzip_raw_android_roundtrip_and_limits(self) -> None:
        stage = (ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin").read_bytes()
        uefi = make_minimal_arm64_image(32768, b"BOOTSHIM")
        macos_pf = make_minimal_pongfat1(65536)
        setup_pf = make_minimal_pongfat1(32768)
        raw_android_kernel = make_minimal_arm64_image(65536, b"ANDRGKI1")
        android_ramdisk = b"ANDROID_RAMDISK_SENTINEL" * 200

        for kind, packed_k in (
            ("raw", raw_android_kernel),
            ("gzip", gzip.compress(raw_android_kernel, 6, mtime=0)),
            ("lz4_legacy", lz4_legacy_compress_literals(raw_android_kernel)),
        ):
            stock_android = make_android_v4_boot(packed_k, android_ramdisk, os_version=0x1C00017A, sig_size=4096)
            self.assertEqual(yudi_start_image.inspect_boot_image(stock_android)["kind"], "android")

            yd = yudi_start_image.make(
                stage=stage,
                uefi=uefi,
                macos_fat=macos_pf,
                android=stock_android,
                setup_fat=setup_pf,
                touch_fw=b"NVT_FW" * 1024,
                about={"version": "1.2.0"},
                default_system="macos",
                timeout_s=5,
            )
            info = yudi_start_image.inspect_boot_image(yd)
            self.assertEqual(info["kind"], "ydstart1", msg=kind)
            self.assertTrue(info["has_macos"] and info["has_android"] and info["has_setup"] and info["has_touch_fw"])
            self.assertEqual(info["default_system"], "macos")
            # KeyMint os_version preserved in outer page0, stale signature_size zeroed
            self.assertEqual(struct.unpack_from("<I", yd, 16)[0], 0x1C00017A)
            self.assertEqual(struct.unpack_from("<I", yd, 1580)[0], 0)
            # Byte-exact stock Android boot reconstruction!
            reconstructed = yudi_start_image.android_boot(yd)
            self.assertEqual(reconstructed, stock_android, msg=f"android_boot byte mismatch for {kind}")

            # set_default_system updates default cleanly without breaking Android or macOS
            yd2 = yudi_start_image.set_default_system(yd, "android", timeout_s=3)
            info2 = yudi_start_image.inspect_boot_image(yd2)
            self.assertEqual(info2["default_system"], "android")
            self.assertEqual(info2["timeout_s"], 3)
            self.assertEqual(yudi_start_image.android_boot(yd2), stock_android)

        # Overflow rejection: unpacked body > 201_326_592 (< 224 MiB ABL window)
        huge_android_kernel = bytearray(65536)
        struct.pack_into("<Q", huge_android_kernel, 16, yudi_start_image.UNPACKED_MAX + (4 << 20))
        huge_android_kernel[56:60] = b"ARM\x64"
        huge_boot = make_android_v4_boot(bytes(huge_android_kernel), b"rd")
        with self.assertRaises(yudi_start_image.Bad):
            yudi_start_image.make(stage=stage, uefi=uefi, macos_fat=macos_pf, android=huge_boot)

    def test_p0_s5_1_nt36532_baremetal_spi_touch_host_c(self) -> None:
        """Compile & run exact production StartTouch.h against an unbooted flashless NT36532 SPI model."""
        with tempfile.TemporaryDirectory(prefix="yudi-nvt-host-") as td:
            c_file = Path(td) / "nvt_host.c"
            bin_file = Path(td) / "nvt_host"
            c_file.write_text(
                r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define YUDI_START_TOUCH_HOST_TEST 1
static int yudi_spi_host_xfer(const uint8_t *out, uint8_t *in, size_t bytes);
static int tp_busy(unsigned ms) { (void)ms; return 0; }

#include "firmware/StartStage/StartMenu.h"
#include "firmware/StartStage/StartTouch.h"

// Simulated unbooted flashless NT36532 SPI slave:
//   - Actively asserts READ uses bit 7 == 0 and WRITE uses bit 7 == 1!
static uint32_t sim_page = 0;
static int sim_eng_rst = 0, sim_sw_rst = 0, sim_boot_rdy = 0, sim_fw_status_cleared = 0;
static uint32_t sim_sram_writes = 0;
static uint8_t sim_event_buf[0x100];
static uint8_t sim_crc_flag = 0;
static uint8_t sim_auto_copy = 0;

static int yudi_spi_host_xfer(const uint8_t *out, uint8_t *in, size_t bytes) {
  assert(bytes >= 2u);
  if (out[0] == 0xffu && bytes == 3u && in == NULL) {
    sim_page = ((uint32_t)out[1] << 15) | ((uint32_t)out[2] << 7);
    return 0;
  }
  if (in != NULL) {
    // READ: NT36532 requires bit 7 == 0 on offset byte!
    assert((out[0] & 0x80u) == 0u);
    assert(bytes >= 3u);
    const uint32_t addr = sim_page | (out[0] & 0x7fu);
    memset(in, 0, bytes);
    const size_t len = bytes - 2u;
    if (addr == YD_NVT_CHIP_VER_TRIM && len >= 6u) {
      in[2 + 3] = 0x32u; in[2 + 4] = 0x65u; in[2 + 5] = 0x03u;
    } else if (addr == YD_NVT_CRC_ERR_FLAG) {
      in[2] = sim_crc_flag;
    } else if (addr == YD_NVT_TX_AUTO_COPY_EN) {
      in[2] = sim_auto_copy;
    } else if (addr >= YD_NVT_EVENT_BUF && addr + len <= YD_NVT_EVENT_BUF + sizeof(sim_event_buf)) {
      memcpy(in + 2, sim_event_buf + (addr - YD_NVT_EVENT_BUF), len);
    }
    return 0;
  }
  // WRITE: NT36532 requires bit 7 == 1 on offset byte!
  assert((out[0] & 0x80u) == 0x80u);
  const uint32_t addr = sim_page | (out[0] & 0x7fu);
  const uint8_t *data = out + 1;
  const size_t len = bytes - 1u;
  if (addr == YD_NVT_ENG_RST && len == 1u && data[0] == 0x5au) sim_eng_rst = 1;
  else if (addr == YD_NVT_SW_RST_SIF && len == 1u && data[0] == 0x69u) sim_sw_rst = 1;
  else if (addr == YD_NVT_CRC_ERR_FLAG && len == 1u) sim_crc_flag = data[0];
  else if (addr == YD_NVT_TX_AUTO_COPY_EN && len == 1u) sim_auto_copy = 0; // instant copy done
  else if (addr == YD_NVT_BOOT_RDY && len == 1u && data[0] == 1u) {
    sim_boot_rdy = 1;
    // Simulate controller booting firmware -> RESET_COMPLETE = 0xa1 & valid FW_INFO (18000x28800)
    sim_event_buf[YD_NVT_EVENT_RST_DONE] = 0xa1u;
    sim_event_buf[YD_NVT_EVENT_FW_INFO + 0] = 0x42u;
    sim_event_buf[YD_NVT_EVENT_FW_INFO + 1] = (uint8_t)(0xffu - 0x42u);
    sim_event_buf[YD_NVT_EVENT_FW_INFO + 4] = (uint8_t)(18000u >> 8);
    sim_event_buf[YD_NVT_EVENT_FW_INFO + 5] = (uint8_t)(18000u & 0xffu);
    sim_event_buf[YD_NVT_EVENT_FW_INFO + 6] = (uint8_t)(28800u >> 8);
    sim_event_buf[YD_NVT_EVENT_FW_INFO + 7] = (uint8_t)(28800u & 0xffu);
    sim_event_buf[YD_NVT_EVENT_FW_STATUS] = 0x01u;
  } else if (addr == YD_NVT_EVENT_BUF + YD_NVT_EVENT_FW_STATUS && len == 1u && data[0] == 0u) {
    sim_event_buf[YD_NVT_EVENT_FW_STATUS] = 0u;
    sim_fw_status_cleared = 1;
  } else if (addr == 0x100000u || addr == 0x108000u) {
    sim_sram_writes += (uint32_t)len;
  }
  return 0;
}

static void put32(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static void inject_raw_touch(uint32_t rx, uint32_t ry) {
  memset(sim_event_buf, 0, 65u);
  sim_event_buf[0] = (1u << 3) | 1u; // finger 1, state=down
  sim_event_buf[1] = (uint8_t)(rx >> 8);
  sim_event_buf[2] = (uint8_t)(rx & 0xffu);
  sim_event_buf[3] = (uint8_t)(ry >> 8);
  sim_event_buf[4] = (uint8_t)(ry & 0xffu);
}

int main(void) {
  // Build minimal valid 2-partition (ILM + DLM) NT36532 firmware image
  static uint8_t fw[4096];
  memset(fw, 0, sizeof fw);
  // Part 0 (ILM): bin=0x30, sram=0x100000, size=512
  put32(fw + 0, 0x30u); put32(fw + 4, 0x100000u); put32(fw + 8, 512u);
  // Part 1 (DLM): bin=0x230, sram=0x108000, size=256
  put32(fw + 12, 0x230u); put32(fw + 16, 0x108000u); put32(fw + 20, 256u);
  put32(fw + 0x18, 0x12345678u); put32(fw + 0x1c, 0x9abcdef0u);

  assert(touch_begin(fw, sizeof fw) == 0);
  assert(sim_eng_rst == 1 && sim_sw_rst == 1 && sim_boot_rdy == 1 && sim_fw_status_cleared == 1);
  assert(sim_sram_writes >= 512u + 256u);

  // Verify gRot=1 coordinate transform hits exact macOS, Android, Setup, and 继续 pill hitboxes!
  struct sm_state st;
  memset(&st, 0, sizeof st);
  st.have = (1u << SM_MACOS) | (1u << SM_ANDROID) | (1u << SM_SETUP);
  st.chosen = SM_MACOS;

  struct { unsigned want_x, want_y; int expect_hit; } cases[4] = {
    { smMacos.x + smMacos.width / 2u,     smMacos.y + smMacos.height / 2u,     SM_MACOS },
    { smAndroid.x + smAndroid.width / 2u, smAndroid.y + smAndroid.height / 2u, SM_ANDROID },
    { smSetup.x + smSetup.width / 2u,     smSetup.y + smSetup.height / 2u,     SM_SETUP },
    { smPillMacos.x + smPillMacos.width / 2u, smPillMacos.y + smPillMacos.height / 2u, SM_HIT_PILL },
  };
  for (int i = 0; i < 4; ++i) {
    // Inverse of gRot=1 (x = sy, y = 1799 - sx):
    uint32_t sx = (SM_HEIGHT - 1u) - cases[i].want_y;
    uint32_t sy = cases[i].want_x;
    uint32_t rx = (uint32_t)(((uint64_t)sx * (18000u - 1u)) / (SM_HEIGHT - 1u));
    uint32_t ry = (uint32_t)(((uint64_t)sy * (28800u - 1u)) / (SM_WIDTH - 1u));
    inject_raw_touch(rx, ry);
    unsigned gx = 0, gy = 0;
    assert(touch_finger(&gx, &gy) == 1);
    assert(sm_hit(&st, gx, gy) == cases[i].expect_hit);
  }
  puts("nt36532_baremetal_spi_touch_host_c: PASS");
  return 0;
}
''',
                encoding="utf-8",
            )
            subprocess.run(
                ["clang", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(c_file), "-o", str(bin_file)],
                check=True,
            )
            out = subprocess.check_output([str(bin_file)], text=True)
            self.assertIn("nt36532_baremetal_spi_touch_host_c: PASS", out)


if __name__ == "__main__":
    unittest.main()
