#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tests for yudi_disk.py (256G/512G/1T GPT split, presets, rollback) and ShengUfs RootLayout.h dual-boot discovery."""
from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer" / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import boot_slot  # noqa: E402
import patch_unixnu_sm8475  # noqa: E402
import yudi_disk  # noqa: E402


def build_synthetic_yudi_gpt(
    path: Path,
    *,
    userdata_first: int = 0x341600,
    userdata_last: int = 0x3ADF3FA,
    extra_tail: list[tuple[str, int, int]] | None = None,
) -> tuple[bytes, bytes]:
    """Create a sparse 4 KiB-sector GPT disk image with yudi's exact 34 BEFORE partitions + userdata."""
    sector = yudi_disk.SECTOR
    count = 128
    entries_sectors = (count * 128 + sector - 1) // sector  # 4 sectors
    first_usable = 2 + entries_sectors  # 6
    last_usable = userdata_last
    backup_entries_lba = last_usable + 1
    backup_header_lba = backup_entries_lba + entries_sectors
    total_bytes = (backup_header_lba + 1) * sector

    entries = bytearray(entries_sectors * sector)
    cursor = first_usable
    for idx, name in enumerate(yudi_disk.BEFORE):
        p_first = cursor
        p_last = cursor + 7
        cursor = p_last + 1
        yudi_disk.ENTRY.pack_into(
            entries,
            idx * 128,
            uuid.uuid5(uuid.NAMESPACE_DNS, f"type.{name}").bytes_le,
            uuid.uuid5(uuid.NAMESPACE_DNS, f"guid.{name}").bytes_le,
            p_first,
            p_last,
            0,
            name.encode("utf-16-le"),
        )
    assert cursor <= userdata_first

    ud_type = uuid.UUID("1B81E7E6-F50D-419B-A739-2AEEF8DA3335").bytes_le
    ud_guid = uuid.UUID("DEADBEEF-1111-2222-3333-444455556666").bytes_le
    ud_idx = len(yudi_disk.BEFORE)
    yudi_disk.ENTRY.pack_into(
        entries,
        ud_idx * 128,
        ud_type,
        ud_guid,
        userdata_first,
        userdata_last if not extra_tail else extra_tail[0][1] - 1,
        0x1000000000000001,
        "userdata".encode("utf-16-le"),
    )
    if extra_tail:
        for off_i, (ename, ef, el) in enumerate(extra_tail):
            yudi_disk.ENTRY.pack_into(
                entries,
                (ud_idx + 1 + off_i) * 128,
                yudi_disk.APFS_TYPE_GUID,
                uuid.uuid4().bytes_le,
                ef,
                el,
                0,
                ename.encode("utf-16-le"),
            )

    entries_crc = zlib.crc32(entries[: count * 128]) & 0xFFFFFFFF
    disk_guid = uuid.UUID("01234567-89AB-CDEF-0123-456789ABCDEF").bytes_le

    def make_hdr(my_lba: int, alt_lba: int, ent_lba: int) -> bytes:
        hdr = bytearray(sector)
        yudi_disk.HEADER.pack_into(
            hdr,
            0,
            b"EFI PART",
            0x00010000,
            92,
            0,
            0,
            my_lba,
            alt_lba,
            first_usable,
            last_usable,
            disk_guid,
            ent_lba,
            count,
            128,
            entries_crc,
        )
        struct.pack_into("<I", hdr, 16, yudi_disk.header_crc(bytes(hdr), 92))
        return bytes(hdr)

    primary_hdr = make_hdr(1, backup_header_lba, 2)
    backup_hdr = make_hdr(backup_header_lba, 1, backup_entries_lba)

    with path.open("wb") as f:
        f.truncate(total_bytes)
        f.seek(1 * sector)
        f.write(primary_hdr)
        f.seek(2 * sector)
        f.write(entries)
        f.seek(backup_entries_lba * sector)
        f.write(entries)
        f.seek(backup_header_lba * sector)
        f.write(backup_hdr)
    return ud_type, ud_guid


class TestYudiDualBootDisk(unittest.TestCase):
    def test_presets_256g_512g_1t(self) -> None:
        for total_gib, exp_balanced in ((222, 64), (460, 128), (930, 256)):
            presets = yudi_disk.partition_presets(total_gib)
            ids = [p["id"] for p in presets]
            self.assertEqual(ids, ["minimal_android", "balanced", "equal", "large_android", "custom"])
            by_id = {p["id"]: p for p in presets}
            self.assertEqual(by_id["minimal_android"]["android_gib"], 24)
            self.assertEqual(by_id["balanced"]["android_gib"], exp_balanced)
            self.assertEqual(by_id["equal"]["android_gib"], total_gib // 2)
            for p in presets:
                self.assertGreaterEqual(p["android_gib"], yudi_disk.LEAST_ANDROID_GIB)
                self.assertGreaterEqual(p["macos_gib"], yudi_disk.LEAST_MACOS_GIB)
                self.assertEqual(p["android_gib"] + p["macos_gib"], total_gib)

    def test_256g_exact_post_unlock_geometry_split_and_restore(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-gpt-256g-") as td:
            img = Path(td) / "sda.img"
            ud_type, ud_guid = build_synthetic_yudi_gpt(img, userdata_first=0x341600, userdata_last=0x3ADF3FA)
            st = yudi_disk.Storage(img)
            self.assertEqual(st.room_gib, 222)
            self.assertIsNone(st.macos)
            orig_ud = st.userdata
            assert orig_ud is not None

            # Reject < 24 GiB Android and < 48 GiB macOS
            with self.assertRaises(yudi_disk.Refused):
                st.shared(23)
            with self.assertRaises(yudi_disk.Refused):
                st.shared(st.room_gib - 47)

            # Split 64 GiB Android / remainder macOS
            new_entries = st.shared(64)
            st.apply(new_entries)
            self.assertIsNotNone(st.macos)
            assert st.userdata is not None and st.macos is not None
            self.assertEqual(st.userdata.index, orig_ud.index)
            self.assertEqual(st.userdata.first, 0x341600)
            self.assertEqual(st.userdata.kind, ud_type)
            self.assertEqual(st.userdata.guid, ud_guid)
            self.assertEqual(st.userdata.flags, orig_ud.flags)
            self.assertEqual(st.userdata.name, "userdata")
            self.assertEqual(st.macos.kind, yudi_disk.APFS_TYPE_GUID)
            self.assertEqual(st.macos.first % yudi_disk.ALIGN, 0)
            self.assertEqual(st.macos.first, st.userdata.last + 1)
            self.assertEqual(st.macos.last, 0x3ADF3FA)
            self.assertGreaterEqual(st.macos.bytes, 48 * yudi_disk.GIB)

            # Restore whole userdata
            st.apply(st.whole())
            self.assertIsNone(st.macos)
            assert st.userdata is not None
            self.assertEqual(st.userdata.first, 0x341600)
            self.assertEqual(st.userdata.last, 0x3ADF3FA)
            self.assertEqual(st.userdata.guid, ud_guid)

    def test_512g_and_1t_split(self) -> None:
        for extra_gib in (470, 940):
            with tempfile.TemporaryDirectory(prefix=f"yudi-gpt-{extra_gib}-") as td:
                img = Path(td) / "sda.img"
                first = 0x341600
                last = first + (extra_gib * yudi_disk.GIB // yudi_disk.SECTOR) - 1
                build_synthetic_yudi_gpt(img, userdata_first=first, userdata_last=last)
                st = yudi_disk.Storage(img)
                self.assertEqual(st.room_gib, extra_gib)
                bal = next(p for p in st.presets() if p["id"] == "balanced")
                st.apply(st.shared(bal["android_gib"]))
                assert st.macos is not None
                self.assertEqual(st.macos.last, last)
                self.assertEqual(st.macos.first % yudi_disk.ALIGN, 0)

    def test_mid_write_rollback_and_double_fault_damaged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-gpt-rb-") as td:
            img = Path(td) / "sda.img"
            build_synthetic_yudi_gpt(img, userdata_first=0x341600, userdata_last=0x3ADF3FA)
            st = yudi_disk.Storage(img)
            orig_entries = st.table.entries
            split_entries = st.shared(64)

            # Single mid-write fault on primary_write -> clean automatic rollback
            def fail_primary(stage: str) -> None:
                if stage == "primary_write":
                    raise OSError("simulated power glitch on primary GPT")

            with self.assertRaises(OSError):
                st.table.write(split_entries, _fault_hook=fail_primary)
            after = yudi_disk.Table(img)
            self.assertEqual(after.entries, orig_entries)

            # Double fault (primary + rollback) -> raises boot_slot.Damaged
            def fail_double(stage: str) -> None:
                if stage in ("primary_write", "rollback_primary"):
                    raise OSError(f"simulated double fault at {stage}")

            with self.assertRaises(boot_slot.Damaged):
                st.table.write(split_entries, _fault_hook=fail_double)

    def test_resolve_macos_partition_and_wipe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="yudi-part-") as td:
            pdir = Path(td)
            ud = pdir / "userdata"
            md = pdir / "metadata"
            ud.write_bytes(b"\xAA" * (2 * 1024 * 1024))
            md.write_bytes(b"\xBB" * (1 * 1024 * 1024))
            self.assertEqual(yudi_disk.resolve_macos_partition(pdir), ud)

            mc = pdir / "macos"
            mc.write_bytes(b"\xCC" * (1 * 1024 * 1024))
            self.assertEqual(yudi_disk.resolve_macos_partition(pdir), mc)

            wiped = yudi_disk.wipe_android_metadata(pdir, wipe_bytes=1 * 1024 * 1024)
            self.assertEqual(wiped, ["userdata", "metadata"])
            self.assertEqual(ud.read_bytes()[: 1024 * 1024], bytes(1024 * 1024))
            self.assertEqual(ud.read_bytes()[1024 * 1024 :], b"\xAA" * (1024 * 1024))
            self.assertEqual(md.read_bytes(), bytes(1024 * 1024))
            # macos partition must never be touched by wipe_android_metadata
            self.assertEqual(mc.read_bytes(), b"\xCC" * (1024 * 1024))

    def test_sheng_ufs_dualboot_root_layout_host_cpp(self) -> None:
        """Compile & execute patched RootLayout.h via Apple clang++ to verify dual-boot & fail-closed invariants."""
        upstream_rl = Path("/Users/apple/.gemini/antigravity/scratch/UniXNU-yudi/drivers/NativeUfs/RootLayout.h")
        if not upstream_rl.is_file():
            self.skipTest("UniXNU-yudi/drivers/NativeUfs/RootLayout.h not present locally")
        with tempfile.TemporaryDirectory(prefix="yudi-rl-cpp-") as td:
            td_p = Path(td)
            fake_unixnu = td_p / "UniXNU" / "drivers" / "NativeUfs"
            fake_unixnu.mkdir(parents=True)
            rl_copy = fake_unixnu / "RootLayout.h"
            shutil.copy2(upstream_rl, rl_copy)

            # Patch once and verify idempotency on second run
            self.assertTrue(patch_unixnu_sm8475.patch_sheng_ufs_dualboot_root_layout(td_p / "UniXNU"))
            self.assertFalse(patch_unixnu_sm8475.patch_sheng_ufs_dualboot_root_layout(td_p / "UniXNU"))

            harness = td_p / "test_rl.cpp"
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

struct PartSpec { const char *name; uint64_t first, last; };

static void make_gpt(const std::vector<PartSpec> &parts) {
  gDisk.assign(256 * 4096, 0);
  uint8_t *ent = gDisk.data() + 2 * 4096;
  for (size_t i = 0; i < parts.size(); ++i) {
    uint8_t *e = ent + i * 128;
    e[0] = 0x11; e[16] = uint8_t(i + 1);
    put64(e + 32, parts[i].first);
    put64(e + 40, parts[i].last);
    for (size_t c = 0; parts[i].name[c]; ++c) e[56 + 2 * c] = uint8_t(parts[i].name[c]);
  }
  uint8_t *hdr = gDisk.data() + 4096;
  memcpy(hdr, "EFI PART", 8);
  put32(hdr + 8, 0x00010000);
  put32(hdr + 12, 92);
  put64(hdr + 24, 1);
  put64(hdr + 32, 250);
  put64(hdr + 40, 6);
  put64(hdr + 48, 240);
  put64(hdr + 72, 2);
  put32(hdr + 80, 128);
  put32(hdr + 84, 128);
  put32(hdr + 88, rootCrc32(ent, 128 * 128));
  put32(hdr + 16, rootCrc32(hdr, 92, true));
}

int main() {
  RootLayout rl;
  const char *why = nullptr;

  // 1. Dual-boot: both userdata and macos -> MUST select macos and set yudi_ufs_boot_layout == 2
  make_gpt({{"userdata", 20, 99}, {"macos", 100, 200}});
  assert(findRootLayout(&rl, &why));
  assert(rl.userdataFirst == 100 && rl.userdataLast == 200);
  assert(yudi_ufs_boot_layout == 2u);

  // 2. Dual-boot reversed order: macos before userdata -> MUST still select macos
  make_gpt({{"macos", 100, 200}, {"userdata", 20, 99}});
  assert(findRootLayout(&rl, &why));
  assert(rl.userdataFirst == 100 && rl.userdataLast == 200);
  assert(yudi_ufs_boot_layout == 2u);

  // 3. Single-OS: only userdata -> falls back to userdata and sets yudi_ufs_boot_layout == 1
  make_gpt({{"userdata", 20, 200}});
  assert(findRootLayout(&rl, &why));
  assert(rl.userdataFirst == 20 && rl.userdataLast == 200);
  assert(yudi_ufs_boot_layout == 1u);

  // 4. Duplicate macos -> fail-closed
  make_gpt({{"userdata", 20, 50}, {"macos", 60, 100}, {"macos", 110, 150}});
  assert(!findRootLayout(&rl, &why));
  assert(std::string(why) == "duplicate macos partition");

  // 5. Duplicate userdata -> fail-closed
  make_gpt({{"userdata", 20, 50}, {"userdata", 60, 100}});
  assert(!findRootLayout(&rl, &why));
  assert(std::string(why) == "duplicate userdata partition");

  // 6. Overlapping partitions -> fail-closed
  make_gpt({{"userdata", 20, 100}, {"macos", 90, 200}});
  assert(!findRootLayout(&rl, &why));
  assert(std::string(why) == "GPT partition overlap");

  puts("sheng_ufs_dualboot_root_layout_host_cpp: PASS");
  return 0;
}
''',
                encoding="utf-8",
            )
            bin_p = td_p / "test_rl"
            subprocess.run(
                ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(td_p), str(harness), "-o", str(bin_p)],
                check=True,
            )
            out = subprocess.check_output([str(bin_p)], text=True)
            self.assertIn("sheng_ufs_dualboot_root_layout_host_cpp: PASS", out)


if __name__ == "__main__":
    unittest.main()
