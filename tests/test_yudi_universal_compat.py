#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Universal HyperOS 1-4, custom/rooted ROM, and pre-existing multi-boot compatibility tests."""
from __future__ import annotations

import gzip
import lzma
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "installer" / "backend"))

import patch_unixnu_sm8475  # noqa: E402
import pure_zstd  # noqa: E402
import yudi_assemble  # noqa: E402
import yudi_disk  # noqa: E402
import yudi_setup  # noqa: E402
import yudi_start_image  # noqa: E402
import yudi_super_lp  # noqa: E402
from tests.test_yudi_start_stage import (  # noqa: E402
    make_android_v4_boot,
    make_minimal_arm64_image,
    make_minimal_pongfat1,
)

SECTOR = 4096
GIB_S = (1 << 30) // SECTOR


def _build_gpt(
    path: Path,
    parts_spec: list[tuple[str, int, int]],
    total_sectors: int,
) -> dict[str, tuple[int, bytes, bytes]]:
    """Build a sparse 4 KiB-sector GPT disk image with arbitrary partition list."""
    last_usable = total_sectors - 34
    entries = bytearray(128 * 128)
    meta: dict[str, tuple[int, bytes, bytes]] = {}
    for idx, (name, first, last) in enumerate(parts_spec):
        if name == "macos":
            tguid = yudi_disk.APFS_TYPE_GUID
        else:
            tguid = uuid.uuid5(uuid.NAMESPACE_DNS, f"yudi.type.{name}").bytes_le
        uguid = uuid.uuid5(uuid.NAMESPACE_DNS, f"yudi.guid.{name}.{idx}").bytes_le
        yudi_disk.ENTRY.pack_into(entries, 128 * idx, tguid, uguid, first, last, 0, name.encode("utf-16-le"))
        meta[name] = (idx, tguid, uguid)

    entries_crc = zlib.crc32(entries) & 0xFFFFFFFF

    def make_hdr(my_lba: int, alt_lba: int, ent_lba: int) -> bytes:
        hdr = bytearray(SECTOR)
        yudi_disk.HEADER.pack_into(
            hdr, 0, b"EFI PART", 0x00010000, 92, 0, 0,
            my_lba, alt_lba, 34, last_usable,
            uuid.uuid5(uuid.NAMESPACE_DNS, "yudi.disk.univ").bytes_le,
            ent_lba, 128, 128, entries_crc,
        )
        struct.pack_into("<I", hdr, 16, yudi_disk.header_crc(bytes(hdr), 92))
        return bytes(hdr)

    with open(path, "wb") as f:
        f.truncate(total_sectors * SECTOR)
        f.seek(1 * SECTOR)
        f.write(make_hdr(1, total_sectors - 1, 2))
        f.seek(2 * SECTOR)
        f.write(entries)
        f.seek((total_sectors - 5) * SECTOR)
        f.write(entries)
        f.seek((total_sectors - 1) * SECTOR)
        f.write(make_hdr(total_sectors - 1, 1, total_sectors - 5))
    return meta


def _make_lz4_block_literals(data: bytes) -> bytes:
    """Encode raw bytes as a valid LZ4 literals-only block."""
    n = len(data)
    out = bytearray()
    if n < 15:
        out.append(n << 4)
    else:
        out.append(0xF0)
        rem = n - 15
        while rem >= 255:
            out.append(255)
            rem -= 255
        out.append(rem)
    out.extend(data)
    return bytes(out)


def _make_lz4_frame_linked_two_blocks(blk1: bytes, match_off: int, match_len: int, tail_lit: bytes) -> tuple[bytes, bytes]:
    """Create an LZ4-Frame (B.Indep=0 linked blocks) where block 2 references bytes inside block 1!"""
    # Block 1: uncompressed literals block (size = len(blk1))
    b1_raw = _make_lz4_block_literals(blk1)
    # Block 2: 4-byte literal prefix + match back into blk1 (crossing block boundary!) + tail_lit
    lit_prefix = b"LINK"
    b2 = bytearray()
    ml_code = min(15, match_len - 4)
    b2.append((len(lit_prefix) << 4) | ml_code)
    b2.extend(lit_prefix)
    b2.extend(struct.pack("<H", match_off))
    if ml_code == 15:
        rem = (match_len - 4) - 15
        while rem >= 255:
            b2.append(255)
            rem -= 255
        b2.append(rem)
    if tail_lit:
        b2.extend(_make_lz4_block_literals(tail_lit))

    # Reconstruct expected output
    expected = bytearray(blk1)
    expected.extend(lit_prefix)
    start = len(expected) - match_off
    for k in range(match_len):
        expected.append(expected[start + k])
    expected.extend(tail_lit)

    # Frame header: magic + FLG (ver=01, B.Indep=0, B.Checksum=0, C.Size=1, C.Checksum=1) + BD (4MB=0x70) + C.Size + HC
    flg = 0x40 | 0x08 | 0x04
    bd = 0x70
    frame = bytearray(yudi_start_image.LZ4_FRAME_MAGIC)
    frame.extend(bytes([flg, bd]))
    frame.extend(struct.pack("<Q", len(expected)))
    frame.append(0x00)  # HC placeholder (skipped by decoder)
    frame.extend(struct.pack("<I", len(b1_raw)) + b1_raw)
    frame.extend(struct.pack("<I", len(b2)) + bytes(b2))
    frame.extend(struct.pack("<I", 0))  # EndMark
    frame.extend(struct.pack("<I", 0x12345678))  # Content checksum
    return bytes(frame), bytes(expected)


def _make_zstd_raw_and_rle_frame(raw_part: bytes, rle_byte: int, rle_len: int) -> bytes:
    """Construct a valid RFC 8878 Zstandard frame with a Raw block + RLE block + content checksum."""
    total = len(raw_part) + rle_len
    out = bytearray(pure_zstd.ZSTD_MAGIC)
    # FHD: FCS_flag=2 (4-byte FCS), Single_Segment=1, Checksum=1 -> (2<<6)|(1<<5)|(1<<2) = 0xA4
    out.append(0xA4)
    out.extend(struct.pack("<I", total))
    # Block 1: Raw (type=0), last=0
    bh1 = (len(raw_part) << 3) | (0 << 1) | 0
    out.extend(bytes([bh1 & 0xFF, (bh1 >> 8) & 0xFF, (bh1 >> 16) & 0xFF]))
    out.extend(raw_part)
    # Block 2: RLE (type=1), last=1
    bh2 = (rle_len << 3) | (1 << 1) | 1
    out.extend(bytes([bh2 & 0xFF, (bh2 >> 8) & 0xFF, (bh2 >> 16) & 0xFF]))
    out.append(rle_byte)
    # 4-byte content checksum
    out.extend(b"\x11\x22\x33\x44")
    return bytes(out)


def _make_zstd_compressed_fse_huffman_frame() -> tuple[bytes, bytes]:
    """Construct a valid RFC 8878 Zstandard compressed block exercising:
    - Direct 4-bit Huffman compressed literals (1-stream)
    - FSE RLE sequence tables + repeat-offset execution (LL, OF, ML)
    - Leading skippable frame + trailing DTB bytes!
    """
    # Literals: 2 symbols ('A'=65, 'B'=66), equal weights (weight=1 each, max_bits=1 -> 'A'=0, 'B'=1)
    # Direct Huffman header: hdr = 127 + num_weights. We list weights for 0..65 (66 weights, last='B'=66 auto-inferred!)
    # Weight 0 for 0..64, weight 1 for 65 -> 66 weights -> hdr = 127 + 66 = 193 (0xC1), 33 bytes packed nibbles!
    weights = [0] * 65 + [1]  # 66 weights; leftover = 2 - 1 = 1 -> symbol 66 ('B') gets weight 1
    w_bytes = bytearray()
    for i in range(0, len(weights), 2):
        hi = weights[i]
        lo = weights[i + 1] if i + 1 < len(weights) else 0
        w_bytes.append((hi << 4) | lo)
    # Encode 8 literals: "ABABABAB" -> bits MSB-first: 0,1,0,1,0,1,0,1 -> backward stream with sentinel 1 at bit 8:
    # val = (1 << 8) | 0b01010101 = 0x155 -> 2 bytes LE: 0x55, 0x01
    huff_stream = bytes([0x55, 0x01])
    huff_payload = bytes([127 + len(weights)]) + bytes(w_bytes) + huff_stream
    # Compressed literals header (type=2, sfmt=0 -> 1-stream, 3 bytes): regen=8, comp=len(huff_payload)
    regen = 8
    comp = len(huff_payload)
    lhdr = 2 | (0 << 2) | (regen << 4) | (comp << 14)
    lit_section = bytes([lhdr & 0xFF, (lhdr >> 8) & 0xFF, (lhdr >> 16) & 0xFF]) + huff_payload

    # Sequences: 2 sequences using RLE mode (mode=1) for LL, OF, ML:
    #   LL_sym = 4 (ll = 4, 0 extra bits)
    #   OF_sym = 2 (of_val = (1<<2) + extra(2 bits) = 4 + 1 = 5 -> offset = 5 - 3 = 2! Wait: extra=1 -> of_val=5 -> offset=2)
    #   ML_sym = 3 (ml = 6, 0 extra bits)
    # Sequence bitstream (backward, MSB-first):
    #   No initial state bits (acc_log=0 for RLE!)
    #   Seq 0: OF extra (2 bits = 0b01), ML extra (0), LL extra (0), state updates (0)
    #   Seq 1: OF extra (2 bits = 0b01), ML extra (0), LL extra (0)
    #   Total 4 bits: 01 01 -> with sentinel bit at bit 4: 0b10101 = 0x15
    seq_section = bytes([
        2,              # num_seq = 2
        (1 << 6) | (1 << 4) | (1 << 2),  # LL=RLE, OF=RLE, ML=RLE
        4,              # LL sym = 4 (ll=4)
        2,              # OF sym = 2 (2 extra bits)
        3,              # ML sym = 3 (ml=6)
        0x15,           # backward bitstream: sentinel(1) + 01 + 01
    ])

    block = lit_section + seq_section
    # Expected output:
    # Seq 0: copy 4 lits "ABAB", offset=2, ml=6 -> "ABAB" + "ABABAB" = "ABABABABAB" (10 bytes)
    # Seq 1: copy 4 lits "ABAB", offset=2, ml=6 -> + "ABAB" + "ABABAB" = 20 bytes of "AB" * 10!
    expected = b"AB" * 10

    # Prepend a skippable frame + build Zstd frame
    skip_frame = struct.pack("<II", 0x184D2A55, 4) + b"SKIP"
    zframe = bytearray(skip_frame)
    zframe.extend(pure_zstd.ZSTD_MAGIC)
    zframe.append(0x20)  # Single_Segment=1, FCS_flag=0 (1-byte FCS)
    zframe.append(len(expected))
    bh = (len(block) << 3) | (2 << 1) | 1  # Compressed, last_block=1
    zframe.extend(bytes([bh & 0xFF, (bh >> 8) & 0xFF, (bh >> 16) & 0xFF]))
    zframe.extend(block)
    return bytes(zframe), expected


def _make_android_v2_boot(kernel: bytes, ramdisk: bytes, dtb: bytes, os_version: int = 0x1E000180) -> bytes:
    """Build a valid Android Boot Image header v2 (4096 page size, dtb section, trailing AVB footer)."""
    page = bytearray(4096)
    page[:8] = b"ANDROID!"
    struct.pack_into(
        "<8I", page, 8,
        len(kernel), 0x00008000,
        len(ramdisk), 0x01000000,
        0, 0,
        0x00000100, 4096,
    )
    struct.pack_into("<II", page, 40, 2, os_version)  # header_version=2, os_version at 44
    cmd = b"console=ttyMSM0 androidboot.hardware=qcom"
    page[64 : 64 + len(cmd)] = cmd
    struct.pack_into("<IQ", page, 1648, len(dtb), 0x01F00000)  # dtb_size, dtb_addr
    pad = lambda b: b + bytes((-len(b)) % 4096)
    avb_tail = b"AVB0" + b"\x00" * 4092
    return bytes(page) + pad(kernel) + pad(ramdisk) + pad(dtb) + avb_tail


def _make_vendor_boot_v4_with_capep_dtb() -> bytes:
    """Build a synthetic vendor_boot v4 containing a valid >300 KiB SM8475 CapeP DTB."""
    dtb = bytearray(320 * 1024)
    struct.pack_into(">II", dtb, 0, 0xD00DFEED, len(dtb))
    dtb[128:136] = b"\x00\x00\x02\x13\x00\x01\x00\x00"  # SM8475 CapeP msm-id
    hdr = bytearray(4096)
    hdr[:8] = b"VNDRBOOT"
    struct.pack_into("<4I", hdr, 12, 4096, 0, 0, 4096)  # page_sz=4096, vrd_sz=4096
    struct.pack_into("<I", hdr, 2100, len(dtb))
    return bytes(hdr) + bytes(4096) + bytes(dtb)


def _make_synthetic_super_slot1_multi_extent(path: Path) -> None:
    """Create a synthetic Android super image with metadata in slot 1 (slot 0 empty) and 3-extent odm_b."""
    meta_max = 65536
    slot_count = 2
    geo = bytearray(4096)
    geo[:4] = b"gDla"
    struct.pack_into("<I", geo, 4, 52)
    struct.pack_into("<III", geo, 40, meta_max, slot_count, 4096)

    # 3 extents for odm_b + 1 extent for vendor_dlkm_a
    extents = bytearray()
    for num_sec, ttype, target_sec in (
        (2048, 0, 10000),
        (4096, 0, 20000),
        (1024, 0, 35000),
        (8192, 0, 50000),
    ):
        extents.extend(struct.pack("<QIQI", num_sec, ttype, target_sec, 0))

    partitions = bytearray()
    for name, first_e, num_e in (("odm_b", 0, 3), ("vendor_dlkm_a", 3, 1)):
        rec = bytearray(52)
        nb = name.encode("ascii")
        rec[: len(nb)] = nb
        struct.pack_into("<III", rec, 40, first_e, num_e, 0)
        partitions.extend(rec)

    tables = bytes(partitions) + bytes(extents)
    hdr = bytearray(meta_max)
    hdr[:4] = b"0PLA"
    struct.pack_into("<HHI", hdr, 4, 10, 0, 128)
    struct.pack_into("<I", hdr, 44, len(tables))
    struct.pack_into("<III", hdr, 80, 0, 2, 52)               # partitions
    struct.pack_into("<III", hdr, 92, len(partitions), 4, 24) # extents
    hdr[128 : 128 + len(tables)] = tables

    buf = bytearray(4096 * 3 + meta_max * slot_count * 2)
    buf[4096:8192] = geo
    buf[8192:12288] = geo
    # Leave slot 0 empty; write valid metadata ONLY in slot 1!
    slot1_off = 4096 * 3 + 1 * meta_max
    buf[slot1_off : slot1_off + meta_max] = hdr
    path.write_bytes(bytes(buf))


class TestYudiUniversalCompat(unittest.TestCase):
    def test_1_hyperos4_dynamic_gpt_woa_linux_coexist_and_fail_closed(self) -> None:
        """Test 38-part HyperOS 4 prefix, tail gap, WOA/Linux reclaim & coexist, and fail-closed guards."""
        with tempfile.TemporaryDirectory(prefix="yudi-univ-gpt-") as td:
            td_p = Path(td)
            total_s = 256 * GIB_S
            last_usable = total_s - 34

            # 1a. 38-partition HyperOS 4 prefix + userdata with 8 MiB unallocated tail gap
            h4_prefix = list(yudi_disk.BEFORE) + ["hyper_ai", "mi_ext_a", "mi_ext_b", "pvmfw"]
            parts = []
            cur = 64
            for name in h4_prefix:
                parts.append((name, cur, cur + 15))
                cur += 16
            ud_first = ((cur + 1023) // 1024) * 1024
            ud_last = last_usable - 2048  # 8 MiB unallocated tail gap
            parts.append(("userdata", ud_first, ud_last))

            img = td_p / "hyperos4.img"
            _build_gpt(img, parts, total_s)
            st = yudi_disk.Storage(img)
            self.assertEqual(len(st.prefix_parts), 38)
            self.assertTrue(st.has_unallocated_tail)
            orig_prefix_bytes = [
                st.table.entries[128 * p.index : 128 * (p.index + 1)] for p in st.prefix_parts
            ]
            st.apply(st.shared(64))
            self.assertIsNotNone(st.macos)
            for p, orig_b in zip(st.prefix_parts, orig_prefix_bytes):
                self.assertEqual(st.table.entries[128 * p.index : 128 * (p.index + 1)], orig_b)

            # 1b. WOA (esp + win) + Linux (linux + swap) multi-boot:
            #     test reclaim_foreign=False refused, coexist shrink_userdata & tail_free, and reclaim_foreign=True
            woa_img = td_p / "woa_coexist.img"
            ud_end = ud_first + 100 * GIB_S - 1
            esp_first = ud_end + 1
            esp_last = esp_first + 1 * GIB_S - 1
            win_first = esp_last + 1
            win_last = win_first + 60 * GIB_S - 1
            # Leaves ~94 GiB free tail after win_last!
            woa_parts = parts[:-1] + [
                ("userdata", ud_first, ud_end),
                ("esp", esp_first, esp_last),
                ("win", win_first, win_last),
            ]
            _build_gpt(woa_img, woa_parts, total_s)
            st_w = yudi_disk.Storage(woa_img)
            self.assertEqual([p.name for p in st_w.foreign_parts], ["esp", "win"])
            with self.assertRaises(yudi_disk.Refused):
                st_w.shared(64, reclaim_foreign=False)

            plan = st_w.coexist_plan()
            self.assertTrue(plan["possible"])
            self.assertEqual(plan["strategy"], "tail_free")
            orig_foreign = [st_w.table.entries[128 * p.index : 128 * (p.index + 1)] for p in st_w.foreign_parts]
            new_e, ud_resized = st_w.coexist_macos()
            self.assertFalse(ud_resized)  # tail_free MUST NOT resize userdata or wipe Android!
            st_w.apply(new_e)
            self.assertIsNotNone(st_w.macos)
            for p, ob in zip(st_w.foreign_parts, orig_foreign):
                self.assertEqual(st_w.table.entries[128 * p.index : 128 * (p.index + 1)], ob)
            # Re-running coexist now hits existing_macos (no-op, ud_resized=False)
            self.assertEqual(st_w.coexist_plan()["strategy"], "existing_macos")
            _, ud_resized2 = st_w.coexist_macos()
            self.assertFalse(ud_resized2)

            # 1c. shrink_userdata coexist strategy (no tail free; win reaches last_usable, userdata=140 GiB)
            sh_img = td_p / "woa_shrink.img"
            ud2_end = ud_first + 140 * GIB_S - 1
            esp2_f = ud2_end + 1
            esp2_l = esp2_f + 1 * GIB_S - 1
            win2_f = esp2_l + 1
            win2_l = last_usable
            _build_gpt(sh_img, parts[:-1] + [("userdata", ud_first, ud2_end), ("esp", esp2_f, esp2_l), ("win", win2_f, win2_l)], total_s)
            st_s = yudi_disk.Storage(sh_img)
            self.assertEqual(st_s.coexist_plan()["strategy"], "shrink_userdata")
            orig_f2 = [st_s.table.entries[128 * p.index : 128 * (p.index + 1)] for p in st_s.foreign_parts]
            new_e2, ud_resized3 = st_s.coexist_macos(android_gib=64)
            self.assertTrue(ud_resized3)
            st_s.apply(new_e2)
            self.assertIsNotNone(st_s.macos)
            assert st_s.macos is not None
            self.assertLess(st_s.macos.last, esp2_f)
            for p, ob in zip(st_s.foreign_parts, orig_f2):
                self.assertEqual(st_s.table.entries[128 * p.index : 128 * (p.index + 1)], ob)

            # Clean reclaim clears foreign_parts and restores full dual-boot
            st_s.apply(st_s.shared(64, reclaim_foreign=True))
            self.assertEqual(st_s.foreign_parts, [])

            # 1d. Fail-closed: missing 'persist' before userdata -> Refused
            bad1 = td_p / "missing_persist.img"
            _build_gpt(bad1, [p for p in parts if p[0] != "persist"], total_s)
            with self.assertRaises(yudi_disk.Refused):
                yudi_disk.Storage(bad1)

            # 1e. Fail-closed: protected 'modemst1' placed after userdata -> Refused
            bad2 = td_p / "modemst_after.img"
            _build_gpt(bad2, parts[:-1] + [("userdata", ud_first, ud_end), ("modemst1", ud_end + 1, ud_end + 1024)], total_s)
            with self.assertRaises(yudi_disk.Refused):
                yudi_disk.Storage(bad2)

    def test_2_sheng_ufs_root_layout_42_partitions_multiboot_cpp(self) -> None:
        """Compile patched RootLayout.h with clang++ and verify 42-partition multi-boot GPT."""
        upstream_rl = Path("/Users/apple/.gemini/antigravity/scratch/UniXNU-yudi/drivers/NativeUfs/RootLayout.h")
        if not upstream_rl.is_file():
            self.skipTest("UniXNU-yudi/drivers/NativeUfs/RootLayout.h not present locally")
        with tempfile.TemporaryDirectory(prefix="yudi-rl42-") as td:
            td_p = Path(td)
            unixnu = td_p / "UniXNU"
            rl_dir = unixnu / "drivers" / "NativeUfs"
            rl_dir.mkdir(parents=True)
            shutil.copy2(upstream_rl, rl_dir / "RootLayout.h")
            self.assertTrue(patch_unixnu_sm8475.patch_sheng_ufs_dualboot_root_layout(unixnu))

            harness = td_p / "harness42.cpp"
            harness.write_text(
                r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

static constexpr size_t kDataMax = 65536;
static constexpr int kIOReturnSuccess = 0;

struct RootDiagnostic {
  const char *stage;
  uint64_t first, last;
  uint32_t magic0, magic1, manifest, windows;
} gRootDiagnostic;

struct SHA256_CTX { uint8_t dummy; };
static void SHA256_Init(SHA256_CTX *) {}
static void SHA256_Update(SHA256_CTX *, const void *, size_t) {}
static void SHA256_Final(uint8_t out[32], SHA256_CTX *) { memset(out, 0, 32); }

static std::vector<uint8_t> gDisk;
static int hostRead4k(uint8_t, uint64_t lba, uint32_t blocks, uint8_t *dst) {
  size_t off = static_cast<size_t>(lba) * 4096;
  size_t len = static_cast<size_t>(blocks) * 4096;
  if (off + len > gDisk.size()) return -1;
  memcpy(dst, gDisk.data() + off, len);
  return kIOReturnSuccess;
}

#include "UniXNU/drivers/NativeUfs/RootLayout.h"

static void put32(uint8_t *p, uint32_t v) {
  p[0] = v & 0xff; p[1] = (v >> 8) & 0xff; p[2] = (v >> 16) & 0xff; p[3] = (v >> 24) & 0xff;
}
static void put64(uint8_t *p, uint64_t v) { put32(p, uint32_t(v)); put32(p + 4, uint32_t(v >> 32)); }

struct PartSpec { std::string name; uint64_t first, last; };

static void make_gpt(const std::vector<PartSpec> &parts) {
  gDisk.assign(2048 * 4096, 0);
  uint8_t *ent = gDisk.data() + 2 * 4096;
  for (size_t i = 0; i < parts.size(); ++i) {
    uint8_t *e = ent + i * 128;
    e[0] = 0x11; e[16] = uint8_t((i % 250) + 1);
    put64(e + 32, parts[i].first);
    put64(e + 40, parts[i].last);
    for (size_t c = 0; c < parts[i].name.size() && c < 35; ++c)
      e[56 + 2 * c] = uint8_t(parts[i].name[c]);
  }
  uint8_t *hdr = gDisk.data() + 4096;
  memcpy(hdr, "EFI PART", 8);
  put32(hdr + 8, 0x00010000);
  put32(hdr + 12, 92);
  put64(hdr + 24, 1);
  put64(hdr + 32, 2040);
  put64(hdr + 40, 6);
  put64(hdr + 48, 2000);
  put64(hdr + 72, 2);
  put32(hdr + 80, 128);
  put32(hdr + 84, 128);
  put32(hdr + 88, rootCrc32(ent, 128 * 128));
  put32(hdr + 16, rootCrc32(hdr, 92, true));
}

int main() {
  RootLayout rl;
  const char *why = nullptr;

  // 37 HyperOS 4 prefix partitions + userdata + esp + win + linux + macos = 42 partitions!
  std::vector<PartSpec> parts;
  uint64_t cur = 10;
  for (int i = 0; i < 37; ++i) {
    parts.push_back({"p" + std::to_string(i), cur, cur + 3});
    cur += 4;
  }
  parts.push_back({"userdata", 200, 599});
  parts.push_back({"esp",      600, 699});
  parts.push_back({"win",      700, 1099});
  parts.push_back({"linux",   1100, 1399});
  parts.push_back({"macos",   1400, 1999});
  assert(parts.size() == 42);

  make_gpt(parts);
  assert(findRootLayout(&rl, &why));
  assert(rl.userdataFirst == 1400 && rl.userdataLast == 1999);
  assert(yudi_ufs_boot_layout == 2u);

  // Duplicate macos -> fail closed
  auto dup = parts;
  dup.push_back({"macos", 1900, 1950});
  make_gpt(dup);
  assert(!findRootLayout(&rl, &why));

  // Overlapping userdata/macos -> fail closed
  auto ov = parts;
  ov.back() = {"macos", 500, 1999};
  make_gpt(ov);
  assert(!findRootLayout(&rl, &why));
  return 0;
}
''',
                encoding="utf-8",
            )
            exe = td_p / "harness42"
            subprocess.run(
                ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{td_p}", str(harness), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_3_all_6_kernel_compressions_boot_v2_v3_v4_and_woa_uefi_guard(self) -> None:
        """Verify all 6 compressions, pure_zstd without CLI, Boot v2/v3/v4 byte-exact roundtrip, and WOA UEFI rejection."""
        stage = (ROOT / "firmware" / "StartStage" / "prebuilt" / "start.bin").read_bytes()
        uefi = make_minimal_arm64_image(32768, b"BOOTSHIM")
        macos_pf = make_minimal_pongfat1(65536)
        raw_k = make_minimal_arm64_image(65536, b"ANDRGKI1")

        # 3a. Pure-Python RFC 8878 Zstandard compressed block (Huffman + FSE + repeat offset + skippable + trailing DTB)
        z_fse, z_fse_exp = _make_zstd_compressed_fse_huffman_frame()
        self.assertEqual(pure_zstd.decompress_pure(z_fse + b"\xd0\x0d\xfe\xedDTB"), z_fse_exp)

        # 3b. LZ4-Frame linked 2-block crossing boundary + trailing DTB
        lz4f_linked, lz4f_exp = _make_lz4_frame_linked_two_blocks(raw_k[:4096], match_off=2048, match_len=512, tail_lit=b"END!")
        self.assertEqual(yudi_start_image.unlz4_frame(lz4f_linked + b"\xd0\x0d\xfe\xedDTB"), lz4f_exp)

        # 3c. Build all-6 compressed kernel variants of raw_k
        lz4f_indep = (
            yudi_start_image.LZ4_FRAME_MAGIC
            + bytes([0x60, 0x70, 0x00])  # ver=01, B.Indep=1, BD=4MB, HC
            + struct.pack("<I", 0x80000000 | len(raw_k)) + raw_k  # uncompressed block
            + struct.pack("<I", 0)
            + b"\xd0\x0d\xfe\xedDTB"
        )
        xz_k = lzma.compress(raw_k, format=lzma.FORMAT_XZ) + b"\xd0\x0d\xfe\xedDTB"
        lzma_k = lzma.compress(raw_k, format=lzma.FORMAT_ALONE)
        zstd_k = _make_zstd_raw_and_rle_frame(raw_k[:-1024], 0x00, 1024) + b"\xd0\x0d\xfe\xedDTB"
        # Ensure pure_zstd runs with PATH="" (no zstd CLI!)
        with mock.patch.dict(os.environ, {"PATH": ""}):
            for label, kbytes in (
                ("raw", raw_k),
                ("gzip", gzip.compress(raw_k, 6, mtime=0)),
                ("lz4_frame", lz4f_indep),
                ("xz", xz_k),
                ("lzma", lzma_k),
                ("zstd_pure", zstd_k),
            ):
                b_v4 = make_android_v4_boot(kbytes, b"MAGISK_RD" * 2048, sig_size=4096)
                self.assertEqual(yudi_start_image.inspect_boot_image(b_v4)["kind"], "android", label)
                yd = yudi_start_image.make(stage=stage, uefi=uefi, macos_fat=macos_pf, android=b_v4)
                self.assertEqual(yudi_start_image.android_boot(yd), b_v4, f"roundtrip failed for {label}")

        # 3d. Boot Header v2 (with DTB + AVB tail) and v3 (0-byte ramdisk) byte-exact round-trip
        b_v2 = _make_android_v2_boot(xz_k, b"V2_RD" * 100, b"\xd0\x0d\xfe\xed" + b"\x00" * 4092)
        self.assertEqual(yudi_start_image.inspect_boot_image(b_v2)["kind"], "android")
        yd_v2 = yudi_start_image.make(stage=stage, uefi=uefi, macos_fat=macos_pf, android=b_v2)
        self.assertEqual(yudi_start_image.android_boot(yd_v2), b_v2)

        # Boot v3 with 0-byte ramdisk (init_boot layout)
        p3 = bytearray(4096)
        p3[:8] = b"ANDROID!"
        struct.pack_into("<IIII", p3, 8, len(zstd_k), 0, 0x1E000180, 1580)
        struct.pack_into("<I", p3, 40, 3)
        b_v3 = bytes(p3) + zstd_k + bytes((-len(zstd_k)) % 4096)
        self.assertEqual(yudi_start_image.inspect_boot_image(b_v3)["kind"], "android")
        yd_v3 = yudi_start_image.make(stage=stage, uefi=uefi, macos_fat=macos_pf, android=b_v3)
        self.assertEqual(yudi_start_image.android_boot(yd_v3), b_v3)

        # 3e. Truncated / corrupt LZ4-Frame & Zstd fail cleanly
        with self.assertRaises(yudi_start_image.Bad):
            yudi_start_image.unlz4_frame(yudi_start_image.LZ4_FRAME_MAGIC + b"\x60\x70\x00\x10\x00\x00\x00\xAA")
        with self.assertRaises(pure_zstd.ZstdError):
            pure_zstd.decompress_pure(pure_zstd.ZSTD_MAGIC + b"\xA4\x10\x00\x00\x00\xFF")

        # 3f. Synthetic WOA BootShim + EDK2 UEFI (_FVH, no 'Linux version ') -> uefi_foreign, rejected by android_parts!
        woa_uefi = bytearray(make_minimal_arm64_image(65536, b"BOOTSHIM"))
        woa_uefi[4096:4100] = b"_FVH"
        woa_boot = make_android_v4_boot(bytes(woa_uefi), b"", sig_size=0)
        self.assertEqual(yudi_start_image.inspect_boot_image(woa_boot)["kind"], "uefi_foreign")
        with self.assertRaises(yudi_start_image.Bad):
            yudi_start_image.android_parts(woa_boot)

    def test_4_cross_slot_android_boot_and_vendor_boot_dtb_rescue(self) -> None:
        """Verify cross-slot boot_b Android rescue, all-UEFI single-OS fallback, and vendor_boot_b DTB rescue."""
        raw_k = make_minimal_arm64_image(65536, b"ANDRGKI1")
        zstd_k = _make_zstd_raw_and_rle_frame(raw_k[:-1024], 0x00, 1024)
        hyperos4_boot = make_android_v4_boot(zstd_k, b"RD" * 128)
        woa_uefi = bytearray(make_minimal_arm64_image(65536, b"BOOTSHIM"))
        woa_uefi[4096:4100] = b"_FVH"
        woa_boot = make_android_v4_boot(bytes(woa_uefi), b"")

        with tempfile.TemporaryDirectory(prefix="yudi-rescue-") as td:
            td_p = Path(td)
            pdir = td_p / "parts"
            pdir.mkdir()
            (pdir / "boot_a").write_bytes(woa_boot)
            (pdir / "boot_b").write_bytes(hyperos4_boot)

            disc = yudi_assemble.discover_android_boot("a", part_dir=pdir)
            self.assertEqual(disc["source"], "inactive_slot:boot_b")
            self.assertEqual(disc["bytes"], hyperos4_boot)
            self.assertEqual(disc["active_kind"], "uefi_foreign")
            self.assertIsNotNone(disc["cross_slot_warning"])

            # Both slots uefi_foreign -> InstallerApp defaults cleanly to Single-OS 'macos'
            (pdir / "boot_b").write_bytes(woa_boot)
            disc_none = yudi_assemble.discover_android_boot("a", part_dir=pdir)
            self.assertEqual(disc_none["source"], "none")
            self.assertIsNone(disc_none["bytes"])

            info = {
                "model": "yudi", "ram_gb": 12, "disk_gb": 256, "usable_gib": 222, "slot": "a",
                "layout": "android", "battery": 85, "charging": True, "systems": ["android"],
                "installed": None, "boot_kind": "uefi_foreign", "default_system": "macos",
                "presets": yudi_disk.partition_presets(222), "wish": None,
                "foreign_parts": [], "coexist_plan": {"possible": False},
                "android_boot_source": "none", "cross_slot_warning": None,
            }
            sent: list[dict] = []
            app = yudi_setup.InstallerApp(info=info, spawn_ui=False, send_cb=sent.append)
            self.assertEqual(app.layout, "macos")
            app.show_layouts()
            self.assertEqual([o["id"] for o in sent[-1]["options"]], ["macos"])
            self.assertIn("hint", sent[-1])

            # Corrupted vendor_boot_a + valid CapeP vendor_boot_b -> rescues vendor_boot_b DTB
            (pdir / "vendor_boot_a").write_bytes(b"CORRUPT!" * 1024)
            (pdir / "vendor_boot_b").write_bytes(_make_vendor_boot_v4_with_capep_dtb())
            out_dtb = td_p / "rescued.dtb"
            with mock.patch.object(yudi_assemble, "PART_DIR", pdir):
                got_p = yudi_assemble.extract_stock_dtb_from_vendor_boot("a", out_dtb)
            self.assertEqual(got_p, out_dtb)
            self.assertEqual(out_dtb.read_bytes()[:4], b"\xd0\x0d\xfe\xed")

    def test_5_super_lp_multi_extent_launcher_shims_and_ui_3card_geometry(self) -> None:
        """Verify slot-1 multi-extent super LP parser, fake adb/fastboot launcher tests, and ui.c 3-card bounds."""
        with tempfile.TemporaryDirectory(prefix="yudi-lp-sh-") as td:
            td_p = Path(td)
            # 5a. Multi-extent super LP parser (metadata in slot 1, 3-extent odm_b)
            sup = td_p / "super.img"
            _make_synthetic_super_slot1_multi_extent(sup)
            parts = yudi_super_lp.parse_super_partitions(sup)
            self.assertIn("odm_b", parts)
            self.assertEqual(parts["odm_b"].slot_index, 1)
            self.assertEqual(len(parts["odm_b"].extents), 3)
            tbl = yudi_super_lp.build_dm_linear_table(parts["odm_b"], "/dev/block/sda26")
            self.assertEqual(tbl, [
                "0 2048 linear /dev/block/sda26 10000",
                "2048 4096 linear /dev/block/sda26 20000",
                "6144 1024 linear /dev/block/sda26 35000",
            ])

            # 5b. Launcher harness tests against fake adb/fastboot shims
            for launcher_name in (
                "launch-linux.sh",
                "00-macOS一键启动平板在线安装器(小白双击这个).command",
            ):
                src = ROOT / "installer" / "launcher" / launcher_name
                work = td_p / f"run_{launcher_name[:6]}"
                work.mkdir()
                dst = work / launcher_name
                dst.write_bytes(src.read_bytes())
                dst.chmod(0o755)
                (work / "yudi-installer.img").write_bytes(b"IMG")
                shim_dir = work / "shims"
                shim_dir.mkdir()
                state_f = work / "state.txt"
                log_f = work / "calls.log"

                (shim_dir / "adb").write_text(
                    f"""#!/usr/bin/env bash
echo "adb $*" >> "{log_f}"
st="$(cat "{state_f}")"
if [ "$1" = "devices" ]; then
  echo "List of devices attached"
  if [ "$st" = "recovery" ]; then
    echo "SER123\trecovery"
  fi
elif [ "$1" = "reboot" ] && [ "$2" = "bootloader" ]; then
  echo "fastbootd" > "{state_f}"
fi
""",
                    encoding="utf-8",
                )
                (shim_dir / "fastboot").write_text(
                    f"""#!/usr/bin/env bash
echo "fastboot $*" >> "{log_f}"
st="$(cat "{state_f}")"
if [ "$1" = "devices" ]; then
  if [ "$st" != "recovery" ]; then
    echo "SER123\tfastboot"
  fi
  exit 0
fi
if [ "$1" = "-s" ]; then shift 2; fi
if [ "$1" = "getvar" ]; then
  case "$2" in
    is-userspace)
      if [ "$st" = "fastbootd" ] || [ "$st" = "stuck_fastbootd" ]; then echo "is-userspace: yes" >&2; else echo "is-userspace: no" >&2; fi ;;
    product)
      if [ "$st" = "pipa" ]; then echo "product: pipa" >&2; else echo "product: yudi_cn" >&2; fi ;;
    unlocked) echo "unlocked: yes" >&2 ;;
    battery-soc-ok) echo "battery-soc-ok: yes" >&2 ;;
    battery-voltage) echo "battery-voltage: 4120mV" >&2 ;;
    current-slot) echo "current-slot: a" >&2 ;;
    slot-unbootable:a) echo "slot-unbootable:a: no" >&2 ;;
    slot-successful:a) echo "slot-successful:a: yes" >&2 ;;
    slot-retry-count:a) echo "slot-retry-count:a: 7" >&2 ;;
  esac
elif [ "$1" = "reboot" ] && [ "$2" = "bootloader" ]; then
  if [ "$st" = "fastbootd" ]; then echo "bootloader" > "{state_f}"; fi
elif [ "$1" = "boot" ]; then
  exit 0
fi
""",
                    encoding="utf-8",
                )
                (shim_dir / "adb").chmod(0o755)
                (shim_dir / "fastboot").chmod(0o755)

                env = dict(os.environ)
                env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
                env["YUDI_POLL_SLEEP"] = "0.05"
                env["YUDI_LAUNCHER_NONINTERACTIVE"] = "1"

                # Scenario A+B: recovery -> adb reboot bootloader -> fastbootd -> reboot bootloader -> yudi_cn -> boot!
                state_f.write_text("recovery", encoding="utf-8")
                log_f.write_text("", encoding="utf-8")
                p_ok = subprocess.run(["bash", str(dst)], env=env, capture_output=True, text=True, errors="replace", timeout=15)
                self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
                calls = log_f.read_text(encoding="utf-8")
                self.assertIn("adb reboot bootloader", calls)
                self.assertIn("fastboot -s SER123 reboot bootloader", calls)
                self.assertIn("fastboot -s SER123 boot ./yudi-installer.img", calls)

                # Scenario C: stuck fastbootd -> bounded retry (3 tries) -> non-zero exit (no infinite loop!)
                state_f.write_text("stuck_fastbootd", encoding="utf-8")
                log_f.write_text("", encoding="utf-8")
                p_stuck = subprocess.run(["bash", str(dst)], env=env, capture_output=True, text=True, errors="replace", timeout=15)
                self.assertNotEqual(p_stuck.returncode, 0)
                self.assertEqual(log_f.read_text(encoding="utf-8").count("reboot bootloader"), 3)

                # Scenario D: non-yudi product 'pipa' -> hard abort exit != 0
                state_f.write_text("pipa", encoding="utf-8")
                p_pipa = subprocess.run(["bash", str(dst)], env=env, capture_output=True, text=True, errors="replace", timeout=15)
                self.assertNotEqual(p_pipa.returncode, 0)

        # 5c. ui.c 3-card layouts geometry & symbol hygiene check (D-1, D-3, D-4)
        ui_txt = (ROOT / "installer" / "ui" / "ui.c").read_text(encoding="utf-8")
        self.assertIn("int cols = (n_opts == 3) ? 3 : 2;", ui_txt)
        self.assertIn("android-macos-coexist", ui_txt)
        self.assertNotIn("lang_zh", ui_txt)
        self.assertNotIn("F38", ui_txt)
        # Verify EVERY F<digits> token in ui.c is declared in the font enum
        enum_m = re.search(r"enum\s*\{\s*(F\d+(?:\s*,\s*F\d+)*)\s*,\s*F_COUNT\s*\}", ui_txt)
        self.assertIsNotNone(enum_m)
        assert enum_m is not None
        declared_fonts = {tok.strip() for tok in enum_m.group(1).split(",")}
        used_fonts = set(re.findall(r"\bF\d+\b", ui_txt))
        self.assertTrue(used_fonts.issubset(declared_fonts), f"undeclared font tokens: {used_fonts - declared_fonts}")
        # apply_android_gib must use sel_layout (not hardcoded "android-macos")
        apply_m = re.search(r"static void apply_android_gib\(.*?\n\}", ui_txt, re.S)
        self.assertIsNotNone(apply_m)
        assert apply_m is not None
        self.assertIn("sel_layout", apply_m.group(0))

        lm, rm, w = 620, 120, 3392
        cw_pane = w - lm - rm
        for n_opts in (2, 3):
            cols = 3 if n_opts == 3 else 2
            gap = 40 if cols == 3 else 72
            cw = (cw_pane - gap * (cols - 1)) // cols
            prev_right = lm - gap
            for i in range(n_opts):
                x0 = lm + i * (cw + gap)
                x1 = x0 + cw
                self.assertGreaterEqual(x0, prev_right + gap)
                self.assertLessEqual(x1, lm + cw_pane)
                prev_right = x1

    def test_6_dm_ioctl_uapi_abi_and_coexist_confirm_and_p2_guards(self) -> None:
        """Verify D-2 Linux UAPI struct dm_ioctl ABI, D-3 coexist confirm/wipe logic, D-5/D-6/D-7."""
        # D-2: Exact Linux ARM64 UAPI struct dm_ioctl (312 B) field offsets
        buf = yudi_super_lp._pack_dm_ioctl(
            "yudi_lp_odm_b",
            yudi_super_lp.DM_IOCTL_SIZE,
            target_count=3,
            flags=yudi_super_lp.DM_READONLY_FLAG,
            dev=0x1122334455667788,
            uuid="YUDI-DM-UUID",
        )
        self.assertEqual(len(buf), 312)
        self.assertEqual(struct.unpack_from("<3I", buf, 0), (4, 0, 0))
        self.assertEqual(struct.unpack_from("<I", buf, 12)[0], 312)
        self.assertEqual(struct.unpack_from("<I", buf, 16)[0], 312)
        self.assertEqual(struct.unpack_from("<I", buf, 20)[0], 3)                 # target_count @ 20
        self.assertEqual(struct.unpack_from("<i", buf, 24)[0], 0)                 # open_count @ 24
        self.assertEqual(struct.unpack_from("<I", buf, 28)[0], 1)                 # flags @ 28
        self.assertEqual(struct.unpack_from("<I", buf, 32)[0], 0)                 # event_nr @ 32
        self.assertEqual(struct.unpack_from("<I", buf, 36)[0], 0)                 # padding @ 36
        self.assertEqual(struct.unpack_from("<Q", buf, 40)[0], 0x1122334455667788)  # dev @ 40
        self.assertTrue(bytes(buf[48:61]) == b"yudi_lp_odm_b")                    # name @ 48
        self.assertTrue(bytes(buf[176:188]) == b"YUDI-DM-UUID")                   # uuid @ 176
        # Verify create_dm_linear_device unpacks dev_num from offset 40 (not 20)
        lp_src = (ROOT / "installer" / "backend" / "yudi_super_lp.py").read_text(encoding="utf-8")
        self.assertIn('struct.unpack_from("<Q", resume_buf, 40)[0]', lp_src)

        # D-3: android-macos-coexist confirm & layout lock (tail_free vs shrink_userdata)
        base_info = {
            "model": "yudi", "ram_gb": 12, "disk_gb": 256, "usable_gib": 222, "slot": "a",
            "layout": "android", "battery": 85, "charging": True, "systems": ["android"],
            "installed": None, "boot_kind": "android", "default_system": "macos",
            "presets": yudi_disk.partition_presets(222), "wish": None,
            "foreign_parts": ["esp", "win"],
            "android_boot_source": "active_slot:boot_a", "cross_slot_warning": None,
        }
        # tail_free: erase MUST be [], resize locked (least == size), Android/macOS/other sizes shown
        info_tf = dict(base_info, coexist_plan={
            "possible": True, "strategy": "tail_free", "android_gib": 100, "macos_gib": 60,
            "foreign_names": ["esp", "win"],
        })
        sent_tf: list[dict] = []
        app_tf = yudi_setup.InstallerApp(info=info_tf, spawn_ui=False, send_cb=sent_tf.append)
        app_tf.show_layouts()
        co_opt = next(o for o in sent_tf[-1]["options"] if o["id"] == "android-macos-coexist")
        self.assertEqual(co_opt["parts"], [["android", 100, 100], ["macos", 60, 60]])
        app_tf.layout = "android-macos-coexist"
        app_tf.show_confirm()
        self.assertEqual(sent_tf[-1]["erase"], [])
        self.assertIn("android_data", sent_tf[-1]["keep"])
        self.assertEqual(sent_tf[-1]["sizes"], [["android", 100], ["macos", 60], ["other", 62]])

        # shrink_userdata: erase MUST be ["android_data"], resize unlocked, sizes reflect android_gib
        info_sh = dict(base_info, coexist_plan={
            "possible": True, "strategy": "shrink_userdata", "android_gib": 70, "macos_gib": 70,
            "room_gib": 140, "foreign_names": ["esp", "win"],
        })
        sent_sh: list[dict] = []
        app_sh = yudi_setup.InstallerApp(info=info_sh, spawn_ui=False, send_cb=sent_sh.append)
        app_sh.layout = "android-macos-coexist"
        app_sh.android_gib = 64
        app_sh.show_confirm()
        self.assertEqual(sent_sh[-1]["erase"], ["android_data"])
        self.assertEqual(sent_sh[-1]["sizes"], [["android", 64], ["macos", 76], ["other", 82]])

        # Verify run_install() skips wipe_android_metadata() when coexist_macos returns userdata_resized=False
        # and calls it ONLY when userdata_resized=True
        for resized_flag in (False, True):
            with tempfile.TemporaryDirectory(prefix="yudi-co-wipe-") as td:
                td_p = Path(td)
                fake_blk = td_p / "sda.img"
                fake_blk.write_bytes(b"0" * 4096)
                pdir = td_p / "parts"
                pdir.mkdir()
                raw_k = make_minimal_arm64_image(65536, b"ANDRGKI1")
                (pdir / "boot_a").write_bytes(make_android_v4_boot(raw_k, b"RD" * 64))
                fake_st = mock.MagicMock()
                fake_st.coexist_macos.return_value = (b"ENTRIES", resized_flag)
                with mock.patch.object(yudi_assemble, "PART_DIR", pdir), \
                     mock.patch.object(yudi_assemble, "WORK", td_p / "work"), \
                     mock.patch.object(yudi_assemble, "current_slot", return_value="a"), \
                     mock.patch.object(yudi_disk, "Storage", return_value=fake_st), \
                     mock.patch.object(yudi_disk, "wipe_android_metadata") as wipe_mock, \
                     mock.patch.object(yudi_assemble, "extract_stock_dtb_from_vendor_boot", side_effect=RuntimeError("stop_after_gpt")):
                    with self.assertRaisesRegex(RuntimeError, "stop_after_gpt"):
                        yudi_assemble.run_install(
                            lambda *a, **k: None, None, layout="android-macos-coexist",
                            android_gib=64 if resized_flag else None, disk_path=str(fake_blk),
                        )
                    self.assertEqual(wipe_mock.call_count, 1 if resized_flag else 0)

        # D-5: LZ4-Frame BD reserved bits rejected
        with self.assertRaises(yudi_start_image.Bad):
            yudi_start_image.unlz4_frame(yudi_start_image.LZ4_FRAME_MAGIC + bytes([0x60, 0x71, 0x00, 0, 0, 0, 0]))
        with self.assertRaises(yudi_start_image.Bad):
            yudi_start_image.unlz4_frame(yudi_start_image.LZ4_FRAME_MAGIC + bytes([0x60, 0xF0, 0x00, 0, 0, 0, 0]))

        # D-6: init_boot / recovery / pvmfw / keymaster forbidden after userdata
        for bad_name in ("init_boot_a", "vendor_kernel_boot_b", "recovery_a", "pvmfw", "keymaster_a"):
            self.assertTrue(yudi_disk._is_forbidden_after_userdata(bad_name), bad_name)

        # D-7: CI presence gate includes yudi_super_lp.py and scripts/pure_zstd.py
        wf = (ROOT / ".github" / "workflows" / "build-yudi-installer.yml").read_text(encoding="utf-8")
        self.assertIn('"yudi_super_lp.py"', wf)
        self.assertIn("opt/yudi/scripts/pure_zstd.py", wf)

    def test_7_ui_c_full_clang_syntax_check(self) -> None:
        """D-8/D-9: Compile the ENTIRE installer/ui/ui.c with clang -std=gnu11 -fsyntax-only."""
        with tempfile.TemporaryDirectory(prefix="yudi-ui-clang-") as td:
            inc = Path(td)
            (inc / "cJSON.h").write_text(
                r"""#pragma once
typedef struct cJSON {
    struct cJSON *next, *prev, *child;
    int type;
    char *valuestring;
    int valueint;
    double valuedouble;
    char *string;
} cJSON;
#define cJSON_ArrayForEach(el, arr) for ((el) = ((arr) ? (arr)->child : NULL); (el) != NULL; (el) = (el)->next)
cJSON *cJSON_CreateObject(void);
cJSON *cJSON_AddObjectToObject(cJSON *, const char *);
cJSON *cJSON_AddStringToObject(cJSON *, const char *, const char *);
cJSON *cJSON_AddNumberToObject(cJSON *, const char *, double);
cJSON *cJSON_GetObjectItemCaseSensitive(const cJSON *, const char *);
cJSON *cJSON_GetArrayItem(const cJSON *, int);
int cJSON_GetArraySize(const cJSON *);
int cJSON_IsString(const cJSON *);
int cJSON_IsNumber(const cJSON *);
int cJSON_IsTrue(const cJSON *);
int cJSON_IsFalse(const cJSON *);
int cJSON_IsBool(const cJSON *);
int cJSON_IsArray(const cJSON *);
int cJSON_IsObject(const cJSON *);
void cJSON_Delete(cJSON *);
""",
                encoding="utf-8",
            )
            (inc / "lvgl.h").write_text(
                r"""#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct _lv_obj_t lv_obj_t;
typedef struct _lv_display_t lv_display_t;
typedef struct _lv_font_t lv_font_t;
typedef struct _lv_event_t lv_event_t;
typedef struct _lv_timer_t lv_timer_t;
typedef struct _lv_indev_t lv_indev_t;
typedef struct { uint32_t v; } lv_color_t;
typedef struct { int32_t x, y; } lv_point_t;
typedef struct { float x, y; } lv_point_precise_t;
typedef struct { int32_t x1, y1, x2, y2; } lv_area_t;
typedef uint32_t lv_buttonmatrix_ctrl_t;
typedef uint32_t lv_style_selector_t;
typedef int lv_flex_flow_t;
typedef int lv_event_code_t;
typedef void (*lv_event_cb_t)(lv_event_t *);
typedef void (*lv_timer_cb_t)(lv_timer_t *);
typedef void (*lv_async_cb_t)(void *);

#define LV_IMAGE_HEADER_MAGIC 0x19
enum { LV_COLOR_FORMAT_XRGB8888 = 0x10 };
typedef struct {
    uint32_t magic : 8;
    uint32_t cf : 8;
    uint32_t flags : 16;
    uint32_t w : 16;
    uint32_t h : 16;
    uint32_t stride : 16;
    uint32_t reserved_2 : 16;
} lv_image_header_t;
typedef struct {
    lv_image_header_t header;
    uint32_t data_size;
    const uint8_t *data;
    const void *reserved;
} lv_image_dsc_t;

#define LV_COORD_MAX 0x3FFF
#define LV_SIZE_CONTENT (LV_COORD_MAX + 1)
#define LV_OPA_TRANSP 0
#define LV_OPA_COVER 255
#define LV_OPA_40 102
#define LV_OPA_50 127
#define LV_OPA_70 178
#define LV_STATE_PRESSED 0x0020
#define LV_STATE_FOCUSED 0x0002
#define LV_STATE_CHECKED 0x0001
#define LV_DIR_VER 0x0C
#define LV_ANIM_OFF 0
#define LV_FONT_KERNING_NORMAL 0
#define LV_PART_MAIN 0
#define LV_PART_INDICATOR 0x020000
#define LV_PART_ITEMS 0x050000
#define LV_PART_CURSOR 0x060000
#define LV_PART_SCROLLBAR 0x010000
#define LV_PART_TEXTAREA_PLACEHOLDER 0x080000
#define LV_BORDER_SIDE_LEFT 0x04
#define LV_FLEX_FLOW_ROW 0
#define LV_FLEX_FLOW_COLUMN 1
#define LV_FLEX_ALIGN_CENTER 2
#define LV_FLEX_ALIGN_START 0
#define LV_FLEX_ALIGN_SPACE_BETWEEN 3
#define LV_ALIGN_CENTER 0
#define LV_ALIGN_LEFT_MID 7
#define LV_ALIGN_RIGHT_MID 8
#define LV_ALIGN_BOTTOM_MID 6
#define LV_ALIGN_TOP_LEFT 1
#define LV_ALIGN_TOP_RIGHT 3
#define LV_ALIGN_TOP_MID 2
#define LV_ALIGN_BOTTOM_LEFT 4
#define LV_ALIGN_BOTTOM_RIGHT 5
#define LV_ALIGN_OUT_LEFT_MID 15
#define LV_TEXT_ALIGN_CENTER 2
#define LV_TEXT_ALIGN_RIGHT 3
#define LV_LABEL_LONG_WRAP 0
#define LV_LABEL_LONG_MODE_WRAP 0
#define LV_LABEL_LONG_DOT 1
#define LV_LABEL_LONG_MODE_DOTS 1
#define LV_EVENT_CLICKED 7
#define LV_EVENT_PRESSED 1
#define LV_EVENT_PRESSING 2
#define LV_EVENT_RELEASED 3
#define LV_EVENT_PRESS_LOST 4
#define LV_EVENT_VALUE_CHANGED 28
#define LV_EVENT_FOCUSED 14
#define LV_EVENT_ALL 0
#define LV_OBJ_FLAG_SCROLLABLE 1
#define LV_OBJ_FLAG_CLICKABLE 2
#define LV_OBJ_FLAG_HIDDEN 4
#define LV_OBJ_FLAG_SCROLL_ELASTIC 8
#define LV_OBJ_FLAG_CLICK_FOCUSABLE 16
#define LV_OBJ_FLAG_EVENT_BUBBLE 32
#define LV_SCROLLBAR_MODE_OFF 0
#define LV_SCROLLBAR_MODE_AUTO 2
#define LV_BUTTONMATRIX_BUTTON_NONE 0xFFFF
#define LV_BUTTONMATRIX_CTRL_NONE 0
#define LV_BUTTONMATRIX_CTRL_HIDDEN 0x10
#define LV_BUTTONMATRIX_CTRL_DISABLED 0x40
#define LV_BUTTONMATRIX_CTRL_CHECKED 0x100
#define LV_BUTTONMATRIX_CTRL_CUSTOM_1 0x4000
#define LV_BUTTONMATRIX_CTRL_WIDTH_1 1
#define LV_BUTTONMATRIX_CTRL_WIDTH_2 2
#define LV_BUTTONMATRIX_CTRL_WIDTH_3 3
#define LV_BUTTONMATRIX_CTRL_WIDTH_4 4
#define LV_BUTTONMATRIX_CTRL_WIDTH_5 5
#define LV_FREETYPE_FONT_RENDER_MODE_BITMAP 0
#define LV_FREETYPE_FONT_STYLE_NORMAL 0

extern const void *lv_label_class;
lv_color_t lv_color_hex(uint32_t);
lv_obj_t *lv_display_get_screen_active(lv_display_t *);
lv_obj_t *lv_obj_create(lv_obj_t *);
lv_obj_t *lv_label_create(lv_obj_t *);
lv_obj_t *lv_line_create(lv_obj_t *);
lv_obj_t *lv_textarea_create(lv_obj_t *);
lv_obj_t *lv_buttonmatrix_create(lv_obj_t *);
lv_obj_t *lv_bar_create(lv_obj_t *);
lv_obj_t *lv_image_create(lv_obj_t *);
void lv_image_set_src(lv_obj_t *, const void *);
void lv_obj_clean(lv_obj_t *);
void lv_obj_remove_style_all(lv_obj_t *);
void lv_obj_set_pos(lv_obj_t *, int32_t, int32_t);
void lv_obj_set_x(lv_obj_t *, int32_t);
void lv_obj_set_y(lv_obj_t *, int32_t);
void lv_obj_set_size(lv_obj_t *, int32_t, int32_t);
void lv_obj_set_width(lv_obj_t *, int32_t);
void lv_obj_set_height(lv_obj_t *, int32_t);
void lv_obj_align(lv_obj_t *, int, int32_t, int32_t);
void lv_obj_align_to(lv_obj_t *, const lv_obj_t *, int, int32_t, int32_t);
void lv_obj_center(lv_obj_t *);
void lv_obj_set_scrollable(lv_obj_t *, bool);
void lv_obj_set_clickable(lv_obj_t *, bool);
void lv_obj_set_ext_click_area(lv_obj_t *, int32_t);
void lv_obj_set_style_border_side(lv_obj_t *, int, lv_style_selector_t);
void lv_obj_set_style_anim_duration(lv_obj_t *, uint32_t, lv_style_selector_t);
int32_t lv_obj_get_width(const lv_obj_t *);
lv_obj_t *lv_obj_get_parent(const lv_obj_t *);
lv_event_code_t lv_event_get_code(lv_event_t *);
void lv_label_set_text_fmt(lv_obj_t *, const char *, ...);
void lv_textarea_set_password_bullet(lv_obj_t *, const char *);
void lv_async_call(lv_async_cb_t, void *);
void lv_async_call_cancel(lv_async_cb_t, void *);
void lv_timer_reset(lv_timer_t *);
lv_font_t *lv_tiny_ttf_create_data_ex(const void *, size_t, int32_t, int, size_t);
void lv_obj_set_flex_flow(lv_obj_t *, int);
void lv_obj_set_flex_align(lv_obj_t *, int, int, int);
void lv_obj_set_flex_grow(lv_obj_t *, uint8_t);
void lv_obj_add_flag(lv_obj_t *, uint32_t);
void lv_obj_remove_flag(lv_obj_t *, uint32_t);
void lv_obj_set_scrollbar_mode(lv_obj_t *, int);
void lv_obj_set_scroll_dir(lv_obj_t *, int);
void lv_obj_set_style_bg_color(lv_obj_t *, lv_color_t, lv_style_selector_t);
void lv_obj_set_style_bg_opa(lv_obj_t *, uint8_t, lv_style_selector_t);
void lv_obj_set_style_border_color(lv_obj_t *, lv_color_t, lv_style_selector_t);
void lv_obj_set_style_border_width(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_border_opa(lv_obj_t *, uint8_t, lv_style_selector_t);
void lv_obj_set_style_radius(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_all(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_hor(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_ver(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_row(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_column(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_left(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_right(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_top(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_pad_bottom(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_text_font(lv_obj_t *, const lv_font_t *, lv_style_selector_t);
void lv_obj_set_style_text_color(lv_obj_t *, lv_color_t, lv_style_selector_t);
void lv_obj_set_style_text_align(lv_obj_t *, int, lv_style_selector_t);
void lv_obj_set_style_text_line_space(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_line_color(lv_obj_t *, lv_color_t, lv_style_selector_t);
void lv_obj_set_style_line_width(lv_obj_t *, int32_t, lv_style_selector_t);
void lv_obj_set_style_line_rounded(lv_obj_t *, bool, lv_style_selector_t);
void lv_obj_set_style_clip_corner(lv_obj_t *, bool, lv_style_selector_t);
void lv_obj_set_style_opa(lv_obj_t *, uint8_t, lv_style_selector_t);
int32_t lv_obj_get_style_width(lv_obj_t *, lv_style_selector_t);
int32_t lv_obj_get_x(const lv_obj_t *);
int32_t lv_obj_get_y(const lv_obj_t *);
void lv_obj_get_coords(const lv_obj_t *, lv_area_t *);
void lv_obj_update_layout(const lv_obj_t *);
uint32_t lv_obj_get_child_count(const lv_obj_t *);
lv_obj_t *lv_obj_get_child(const lv_obj_t *, int32_t);
bool lv_obj_check_type(const lv_obj_t *, const void *);
void lv_obj_add_event_cb(lv_obj_t *, lv_event_cb_t, int, void *);
void lv_obj_add_state(lv_obj_t *, uint32_t);
void lv_obj_remove_state(lv_obj_t *, uint32_t);
void lv_label_set_text(lv_obj_t *, const char *);
const char *lv_label_get_text(const lv_obj_t *);
void lv_label_set_long_mode(lv_obj_t *, int);
void lv_line_set_points(lv_obj_t *, const lv_point_precise_t *, uint32_t);
void lv_textarea_set_text(lv_obj_t *, const char *);
const char *lv_textarea_get_text(const lv_obj_t *);
void lv_textarea_set_placeholder_text(lv_obj_t *, const char *);
void lv_textarea_set_one_line(lv_obj_t *, bool);
void lv_textarea_set_password_mode(lv_obj_t *, bool);
void lv_textarea_set_max_length(lv_obj_t *, uint32_t);
void lv_textarea_add_text(lv_obj_t *, const char *);
void lv_textarea_delete_char(lv_obj_t *);
void lv_buttonmatrix_set_map(lv_obj_t *, const char *const *);
void lv_buttonmatrix_set_ctrl_map(lv_obj_t *, const lv_buttonmatrix_ctrl_t *);
uint32_t lv_buttonmatrix_get_selected_button(const lv_obj_t *);
const char *lv_buttonmatrix_get_button_text(const lv_obj_t *, uint32_t);
void lv_bar_set_range(lv_obj_t *, int32_t, int32_t);
void lv_bar_set_value(lv_obj_t *, int32_t, int);
void *lv_event_get_user_data(lv_event_t *);
lv_obj_t *lv_event_get_target(lv_event_t *);
lv_indev_t *lv_indev_active(void);
void lv_indev_get_point(const lv_indev_t *, lv_point_t *);
uint32_t lv_tick_get(void);
uint32_t lv_tick_elaps(uint32_t);
lv_timer_t *lv_timer_create(lv_timer_cb_t, uint32_t, void *);
void lv_timer_delete(lv_timer_t *);
lv_font_t *lv_freetype_font_create(const char *, int, uint32_t, int);
""",
                encoding="utf-8",
            )
            res = subprocess.run(
                [
                    "clang", "-std=gnu11", "-fsyntax-only",
                    f"-I{inc}", f"-I{ROOT / 'installer' / 'ui'}",
                    str(ROOT / "installer" / "ui" / "ui.c"),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            ui_txt = (ROOT / "installer" / "ui" / "ui.c").read_text(encoding="utf-8")
            self.assertIn("其他多系统分区", ui_txt)
            self.assertIn("已保留其他多系统数据", ui_txt)

    def test_vpu20_optional_harvest_and_libexec_addon_packing(self) -> None:
        # 1. _harvest_from_root harvests optional vpu20_4v.mbn when present,
        #    and stays non-fatal (returns True when required files exist) when absent.
        with tempfile.TemporaryDirectory() as td:
            root_with = Path(td) / "vendor_with"
            (root_with / "firmware").mkdir(parents=True)
            (root_with / "firmware" / "novatek_nt36532_m80_fw_csot.bin").write_bytes(b"N" * 40000)
            (root_with / "firmware" / "a730_zap.mbn").write_bytes(b"Z" * 8192)
            (root_with / "firmware" / "vpu20_4v.mbn").write_bytes(b"V" * 16384)
            fw_out = Path(td) / "fw_with"
            fw_out.mkdir()
            wanted = {
                "novatek_nt36532_m80_fw_csot.bin": fw_out / "novatek_nt36532_m80_fw_csot.bin",
                "a730_zap.mbn": fw_out / "a730_zap.mbn",
            }
            optional = {"vpu20_4v.mbn": fw_out / "vpu20_4v.mbn"}
            self.assertTrue(yudi_super_lp._harvest_from_root(root_with, wanted, optional))
            self.assertTrue((fw_out / "vpu20_4v.mbn").is_file())
            self.assertEqual((fw_out / "vpu20_4v.mbn").stat().st_size, 16384)

            # Absent vpu20_4v.mbn -> still returns True (non-fatal)
            root_no_vpu = Path(td) / "vendor_no_vpu"
            (root_no_vpu / "firmware").mkdir(parents=True)
            (root_no_vpu / "firmware" / "novatek_nt36532_m80_fw_csot.bin").write_bytes(b"N" * 40000)
            (root_no_vpu / "firmware" / "a730_zap.mbn").write_bytes(b"Z" * 8192)
            fw_out2 = Path(td) / "fw_no_vpu"
            fw_out2.mkdir()
            wanted2 = {
                "novatek_nt36532_m80_fw_csot.bin": fw_out2 / "novatek_nt36532_m80_fw_csot.bin",
                "a730_zap.mbn": fw_out2 / "a730_zap.mbn",
            }
            optional2 = {"vpu20_4v.mbn": fw_out2 / "vpu20_4v.mbn"}
            self.assertTrue(yudi_super_lp._harvest_from_root(root_no_vpu, wanted2, optional2))
            self.assertFalse((fw_out2 / "vpu20_4v.mbn").exists())

            # 2. collect_userland_addon_entries includes libexec/biometrickitd and optional vpu20_4v.mbn
            u_dir = Path(td) / "userland"
            (u_dir / "libexec").mkdir(parents=True)
            bio_path = u_dir / "libexec" / "biometrickitd"
            bio_path.write_bytes(b"#!/bin/sh\nexit 0\n")
            bio_path.chmod(0o755)
            entries_with, _ = yudi_assemble.collect_userland_addon_entries(
                u_dir, include_modem_bt=False, fw_dir=fw_out
            )
            names_with = {name: (mode, len(body)) for name, mode, body in entries_with}
            self.assertIn("libexec/biometrickitd", names_with)
            self.assertIn("firmware/qcom/sm8475/yudi/vpu20_4v.mbn", names_with)
            self.assertEqual(names_with["firmware/qcom/sm8475/yudi/vpu20_4v.mbn"], (0o644, 16384))

            # Absent vpu20_4v.mbn in fw_dir -> non-fatal, omits firmware/qcom/sm8475/yudi/vpu20_4v.mbn
            entries_without, _ = yudi_assemble.collect_userland_addon_entries(
                u_dir, include_modem_bt=False, fw_dir=fw_out2
            )
            names_without = {name for name, _, _ in entries_without}
            self.assertIn("libexec/biometrickitd", names_without)
            self.assertNotIn("firmware/qcom/sm8475/yudi/vpu20_4v.mbn", names_without)

        # 3. installer/backend/init also harvests optional vpu20_4v.mbn
        init_txt = (ROOT / "installer" / "backend" / "init").read_text(encoding="utf-8")
        self.assertIn('"vpu20_4v.mbn": fw_dir / "vpu20_4v.mbn"', init_txt)


if __name__ == "__main__":
    unittest.main()
