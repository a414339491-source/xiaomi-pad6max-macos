#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Dual-boot GPT partition table manager for Xiaomi Pad 6 Max 14 (yudi, SM8475, 4 KiB UFS).

Only two entries ever change on LUN 0:
  - userdata's last_lba (preserving exact index, first_lba, Type GUID, Unique GUID, flags, name)
  - appended 'macos' partition (Apple APFS Type GUID 7C3457EF-0000-11AA-AA11-00306543ECAC)

All 34 factory partitions preceding userdata (switch .. rescue) remain byte-for-byte untouched.
Writes backup GPT first -> fsync -> readback -> primary GPT -> fsync -> readback -> automatic
rollback on mismatch, raising boot_slot.Damaged if rollback itself fails.
"""
from __future__ import annotations

import fcntl
import os
import struct
import time
import uuid
import zlib
from pathlib import Path

try:
    import boot_slot
except ImportError:
    from installer.backend import boot_slot  # type: ignore[no-redef]

SECTOR = 4096
GIB = 1 << 30
MIB = 1 << 20
ALIGN = 4 * MIB // SECTOR          # 1024 sectors = 4 MiB alignment
HEADER = struct.Struct("<8sIIIIQQQQ16sQIII")
ENTRY = struct.Struct("<16s16sQQQ72s")
APFS_TYPE_GUID = uuid.UUID("7C3457EF-0000-11AA-AA11-00306543ECAC").bytes_le

LEAST_ANDROID_GIB = 24
LEAST_MACOS_GIB = 48
WIPE_BYTES = 16 * MIB
BLKRRPART = 0x125F

# Reference 34-partition factory prefix on HyperOS 1–2 Xiaomi Pad 6 Max 14 (yudi) LUN 0.
# Storage() dynamically anchors on 'userdata' so HyperOS 3–4 / custom ROMs with added/reordered
# factory partitions before userdata work seamlessly while keeping all prefix partitions immutable.
BEFORE = (
    "switch ssd dbg bk01 bk02 bk03 bk04 keystore frp countrycode misc bk05 logfs ffu oops "
    "devinfo metadata bk06 bk07 bk08 persist persistbak mtdblk crash_history minidump rawdump "
    "cust super vbmeta_system_a vbmeta_system_b bk010 mem mbnconfig rescue"
).split()

REQUIRED_BEFORE_USERDATA = frozenset({"persist", "metadata", "super", "misc", "devinfo", "frp"})

_FORBIDDEN_AFTER_EXACT = frozenset({
    "switch", "ssd", "dbg", "keystore", "frp", "countrycode", "misc", "logfs", "ffu", "oops",
    "devinfo", "metadata", "persist", "persistbak", "mtdblk", "crash_history", "minidump",
    "rawdump", "cust", "super", "mem", "mbnconfig", "rescue", "fsc", "fsg", "modemst1", "modemst2",
})
_FORBIDDEN_AFTER_PREFIXES = (
    "vbmeta", "xbl", "abl", "tz", "hyp", "aop", "devcfg", "qupfw", "uefisecapp",
    "shrm", "cpucp", "boot", "vendor_boot", "init_boot", "vendor_kernel_boot",
    "recovery", "pvmfw", "keymaster", "dtbo", "modem", "bluetooth", "dsp",
)


def _is_forbidden_after_userdata(name: str) -> bool:
    low = name.lower()
    if low in _FORBIDDEN_AFTER_EXACT:
        return True
    return any(low.startswith(pfx) for pfx in _FORBIDDEN_AFTER_PREFIXES)


class Refused(Exception):
    """Partition table did not match expected yudi invariants; nothing was written."""


def need(condition: bool, message: str) -> None:
    if not condition:
        raise Refused(message)


class Partition:
    def __init__(self, index: int, data: bytes) -> None:
        self.index = index
        self.data = bytes(data)
        self.kind, self.guid, self.first, self.last, self.flags, name = ENTRY.unpack(self.data)
        self.name = name.decode("utf-16-le", "replace").split("\0", 1)[0]

    @property
    def number(self) -> int:
        return self.index + 1

    @property
    def bytes(self) -> int:
        return (self.last - self.first + 1) * SECTOR


def header_crc(header: bytes, size: int) -> int:
    return zlib.crc32(header[:16] + bytes(4) + header[20:size]) & 0xFFFFFFFF


class Table:
    """Both primary and backup copies of a 4 KiB-sector GPT, verified on read."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = str(path)
        with open(self.path, "rb") as disk:
            self.header, self.entries = self._copy(disk, 1)
            self.backup, backup_entries = self._copy(disk, self.fields[6])
        need(backup_entries == self.entries, "primary and backup GPT entry arrays differ")
        self.count = self.fields[11]
        self.first_usable = self.fields[7]
        self.last_usable = self.fields[8]
        self.parts = [
            Partition(i, self.entries[128 * i : 128 * i + 128])
            for i in range(self.count)
            if any(self.entries[128 * i : 128 * i + 16])
        ]
        self.parts.sort(key=lambda p: p.first)
        end = self.first_usable - 1
        for part in self.parts:
            need(
                end < part.first <= part.last <= self.last_usable,
                f"partition {part.name} overlaps or exceeds usable LBA range",
            )
            end = part.last

    @property
    def fields(self):
        return HEADER.unpack_from(self.header)

    @staticmethod
    def _copy(disk, lba: int) -> tuple[bytes, bytes]:
        disk.seek(lba * SECTOR)
        header = disk.read(SECTOR)
        need(len(header) == SECTOR, f"missing 4 KiB GPT header at LBA {lba}")
        f = HEADER.unpack_from(header)
        need(
            f[0] == b"EFI PART"
            and 92 <= f[2] <= SECTOR
            and f[3] == header_crc(header, f[2])
            and f[5] == lba
            and f[12] == 128
            and 1 <= f[11] <= 128,
            f"GPT header at LBA {lba} failed validation",
        )
        disk.seek(f[10] * SECTOR)
        entries_bytes = -(-f[11] * 128 // SECTOR) * SECTOR
        entries = disk.read(entries_bytes)
        need(len(entries) == entries_bytes, f"truncated GPT entries at LBA {f[10]}")
        need((zlib.crc32(entries[: f[11] * 128]) & 0xFFFFFFFF) == f[13], f"GPT entries CRC mismatch at LBA {lba}")
        return header, entries

    def part(self, name: str) -> Partition | None:
        found = [p for p in self.parts if p.name == name]
        need(len(found) < 2, f"duplicate partition named {name!r}")
        return found[0] if found else None

    def write(self, entries: bytes, *, _fault_hook=None) -> Table:
        """Atomically write backup GPT first, verify readback, then primary GPT, verify readback.

        Rolls back both copies on any write/readback error; raises boot_slot.Damaged if rollback fails.
        """
        need(len(entries) == len(self.entries), "GPT entries length mismatch")
        crc = zlib.crc32(entries[: self.count * 128]) & 0xFFFFFFFF

        def renewed(header: bytes) -> bytes:
            buf = bytearray(header)
            struct.pack_into("<I", buf, 88, crc)
            struct.pack_into("<I", buf, 16, header_crc(bytes(buf), HEADER.unpack_from(buf)[2]))
            return bytes(buf)

        def write_copy(disk, hdr: bytes, ent: bytes, stage: str) -> None:
            f = HEADER.unpack_from(hdr)
            disk.seek(f[10] * SECTOR)
            disk.write(ent)
            disk.flush()
            os.fsync(disk.fileno())
            disk.seek(f[5] * SECTOR)
            disk.write(hdr)
            disk.flush()
            os.fsync(disk.fileno())
            if _fault_hook is not None:
                _fault_hook(stage)

        def verify_copy(disk, lba: int, expected_entries: bytes, stage: str) -> None:
            _hdr, got_entries = self._copy(disk, lba)
            need(got_entries == expected_entries, f"GPT readback mismatch after {stage}")

        new_backup = renewed(self.backup)
        new_primary = renewed(self.header)
        backup_lba = self.fields[6]

        try:
            with open(self.path, "r+b") as disk:
                write_copy(disk, new_backup, entries, "backup_write")
                verify_copy(disk, backup_lba, entries, "backup_verify")
                write_copy(disk, new_primary, entries, "primary_write")
                verify_copy(disk, 1, entries, "primary_verify")
            again = Table(self.path)
            need(again.entries == entries, "final GPT table readback mismatch")
            return again
        except Exception as err:
            try:
                with open(self.path, "r+b") as disk:
                    write_copy(disk, self.backup, self.entries, "rollback_backup")
                    write_copy(disk, self.header, self.entries, "rollback_primary")
                restored = Table(self.path)
                if restored.entries != self.entries:
                    raise RuntimeError("GPT rollback readback did not match original")
            except Exception as rb_err:
                raise boot_slot.Damaged(
                    f"GPT write failed ({err}) and rollback failed ({rb_err})"
                ) from rb_err
            raise


def partition_presets(total_gib: int) -> list[dict]:
    """Return 5 auto-scaled dual-boot partition preset tiers for the tablet's usable GiB."""
    total = int(total_gib)
    if total < LEAST_ANDROID_GIB + LEAST_MACOS_GIB:
        raise Refused(
            f"usable storage ({total} GiB) is below dual-boot minimum ({LEAST_ANDROID_GIB + LEAST_MACOS_GIB} GiB)"
        )
    max_android = total - LEAST_MACOS_GIB

    def clamp(val: int) -> int:
        return max(LEAST_ANDROID_GIB, min(max_android, int(val)))

    if total >= 700:
        balanced_a = clamp(256)
    elif total >= 350:
        balanced_a = clamp(128)
    else:
        balanced_a = clamp(64)

    equal_a = clamp(total // 2)
    large_min_macos = 64 if total >= 200 else LEAST_MACOS_GIB
    large_a = max(LEAST_ANDROID_GIB, min(total - large_min_macos, int(round(total * 0.65))))

    return [
        {
            "id": "minimal_android",
            "label": "极简安卓",
            "android_gib": LEAST_ANDROID_GIB,
            "macos_gib": total - LEAST_ANDROID_GIB,
            "min_android_gib": LEAST_ANDROID_GIB,
            "max_android_gib": max_android,
        },
        {
            "id": "balanced",
            "label": "推荐均衡",
            "android_gib": balanced_a,
            "macos_gib": total - balanced_a,
            "min_android_gib": LEAST_ANDROID_GIB,
            "max_android_gib": max_android,
        },
        {
            "id": "equal",
            "label": "双系统对半",
            "android_gib": equal_a,
            "macos_gib": total - equal_a,
            "min_android_gib": LEAST_ANDROID_GIB,
            "max_android_gib": max_android,
        },
        {
            "id": "large_android",
            "label": "大安卓轻办公",
            "android_gib": large_a,
            "macos_gib": total - large_a,
            "min_android_gib": LEAST_ANDROID_GIB,
            "max_android_gib": max_android,
        },
        {
            "id": "custom",
            "label": "自定义",
            "android_gib": balanced_a,
            "macos_gib": total - balanced_a,
            "min_android_gib": LEAST_ANDROID_GIB,
            "max_android_gib": max_android,
        },
    ]


class Storage:
    """LUN 0 GPT storage controller anchored dynamically on 'userdata' (HyperOS 1-4 / custom / multi-boot)."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = str(path)
        self.table = Table(path)
        usable_bytes = (self.table.last_usable - self.table.first_usable + 1) * SECTOR
        need(usable_bytes >= 96 * GIB, f"LUN 0 usable capacity ({usable_bytes // GIB} GiB) is below 96 GiB")

        self.userdata = self.table.part("userdata")
        need(self.userdata is not None, "missing userdata partition on LUN 0")
        assert self.userdata is not None

        self.prefix_parts = [p for p in self.table.parts if p.last < self.userdata.first]
        self.after_parts = [p for p in self.table.parts if p.first > self.userdata.last]

        need(
            len(self.prefix_parts) >= 16,
            f"expected >= 16 factory partitions before userdata, found {len(self.prefix_parts)}",
        )
        prefix_names = {p.name for p in self.prefix_parts}
        missing_req = sorted(REQUIRED_BEFORE_USERDATA - prefix_names)
        need(
            not missing_req,
            f"LUN 0 prefix before userdata is missing mandatory partitions: {missing_req}",
        )

        for part in self.after_parts:
            need(
                not _is_forbidden_after_userdata(part.name),
                f"protected factory/bootloader partition {part.name!r} appears after userdata; refusing GPT edits",
            )

        self.macos = self.table.part("macos")
        if self.macos is not None:
            need(self.macos.first > self.userdata.last, "'macos' partition must reside after 'userdata'")
        self.foreign_parts = [p for p in self.after_parts if p.name != "macos"]
        self.tail = [self.userdata.name] + [p.name for p in self.after_parts]

        highest_lba = max(p.last for p in self.table.parts)
        tail_free_bytes = max(0, (self.table.last_usable - highest_lba) * SECTOR)
        self.has_unallocated_tail = tail_free_bytes >= 4 * MIB
        self.reclaimable_gib = (sum(p.bytes for p in self.after_parts) + tail_free_bytes) // GIB

    def _assert_prefix_immutable(self, entries: bytes) -> None:
        for p in self.prefix_parts:
            lo = 128 * p.index
            hi = lo + 128
            need(
                entries[lo:hi] == self.table.entries[lo:hi],
                f"immutable prefix partition {p.name!r} (slot {p.index}) was unexpectedly modified",
            )

    def _assert_foreign_immutable(self, entries: bytes) -> None:
        for p in self.foreign_parts:
            lo = 128 * p.index
            hi = lo + 128
            need(
                entries[lo:hi] == self.table.entries[lo:hi],
                f"coexist foreign partition {p.name!r} (slot {p.index}) was unexpectedly modified",
            )

    @property
    def room_gib(self) -> int:
        """Whole GiB available from userdata.first to last_usable (for clean dual-boot or reclaim)."""
        assert self.userdata is not None
        return (self.table.last_usable + 1 - self.userdata.first) * SECTOR // GIB

    def presets(self) -> list[dict]:
        return partition_presets(self.room_gib)

    def coexist_plan(self) -> dict:
        """Compute non-destructive multi-boot coexistence plan preserving all foreign_parts."""
        assert self.userdata is not None
        foreign_names = [p.name for p in self.foreign_parts]
        ud_gib = self.userdata.bytes // GIB

        # Strategy 1: reuse existing 'macos' partition >= 48 GiB
        if self.macos is not None and self.macos.bytes >= LEAST_MACOS_GIB * GIB:
            return {
                "possible": True,
                "strategy": "existing_macos",
                "macos_gib": self.macos.bytes // GIB,
                "android_gib": ud_gib,
                "foreign_names": foreign_names,
            }

        # Strategy 2: allocate 'macos' inside largest contiguous unallocated gap after userdata.last
        occupied = sorted(self.after_parts, key=lambda p: p.first)
        cursor = self.userdata.last + 1
        best_gap: tuple[int, int, int] | None = None  # (bytes, first_lba, last_lba)
        for p in occupied:
            if p.first > cursor:
                g_first = -(-cursor // ALIGN) * ALIGN
                g_last = p.first - 1
                if g_last >= g_first:
                    g_bytes = (g_last - g_first + 1) * SECTOR
                    if g_bytes >= LEAST_MACOS_GIB * GIB and (best_gap is None or g_bytes > best_gap[0]):
                        best_gap = (g_bytes, g_first, g_last)
            cursor = max(cursor, p.last + 1)
        if self.table.last_usable >= cursor:
            g_first = -(-cursor // ALIGN) * ALIGN
            g_last = self.table.last_usable
            if g_last >= g_first:
                g_bytes = (g_last - g_first + 1) * SECTOR
                if g_bytes >= LEAST_MACOS_GIB * GIB and (best_gap is None or g_bytes > best_gap[0]):
                    best_gap = (g_bytes, g_first, g_last)
        if best_gap is not None:
            return {
                "possible": True,
                "strategy": "tail_free",
                "macos_gib": best_gap[0] // GIB,
                "android_gib": ud_gib,
                "foreign_names": foreign_names,
                "gap_first": best_gap[1],
                "gap_last": best_gap[2],
            }

        # Strategy 3: shrink userdata while keeping every foreign_parts untouched
        ceil_lba = (min(p.first for p in self.foreign_parts) - 1) if self.foreign_parts else self.table.last_usable
        avail_bytes = (ceil_lba - self.userdata.first + 1) * SECTOR
        avail_gib = avail_bytes // GIB
        if avail_gib >= LEAST_ANDROID_GIB + LEAST_MACOS_GIB:
            min_a = LEAST_ANDROID_GIB
            max_a = avail_gib - LEAST_MACOS_GIB
            def_a = max(min_a, min(max_a, avail_gib // 2))
            return {
                "possible": True,
                "strategy": "shrink_userdata",
                "macos_gib": avail_gib - def_a,
                "android_gib": def_a,
                "min_android_gib": min_a,
                "max_android_gib": max_a,
                "room_gib": avail_gib,
                "foreign_names": foreign_names,
                "ceil_lba": ceil_lba,
            }

        return {
            "possible": False,
            "strategy": "insufficient_space",
            "macos_gib": 0,
            "android_gib": ud_gib,
            "foreign_names": foreign_names,
        }

    def coexist_macos(self, android_gib: int | None = None) -> tuple[bytes, bool]:
        """Build GPT entries adding/reusing 'macos' while preserving ALL foreign_parts byte-for-byte.

        Returns `(new_entries, userdata_resized)`. Callers must ONLY wipe Android metadata when
        `userdata_resized` is True.
        """
        assert self.userdata is not None
        plan = self.coexist_plan()
        need(bool(plan["possible"]), "insufficient free/shrinkable space to coexist alongside foreign partitions")

        strategy = plan["strategy"]
        if strategy == "existing_macos":
            entries = bytes(self.table.entries)
            self._assert_prefix_immutable(entries)
            self._assert_foreign_immutable(entries)
            return entries, False

        entries = bytearray(self.table.entries)
        if strategy == "tail_free":
            used = {p.index for p in self.table.parts}
            if self.macos is not None:
                index = self.macos.index
                macos_guid = self.macos.guid
                entries[128 * index : 128 * index + 128] = bytes(128)
            else:
                index = next((i for i in range(self.table.count) if i not in used), None)
                need(index is not None, "no free GPT entry slot available for macos")
                macos_guid = uuid.uuid4().bytes_le
            ENTRY.pack_into(
                entries,
                128 * index,
                APFS_TYPE_GUID,
                macos_guid,
                int(plan["gap_first"]),
                int(plan["gap_last"]),
                0,
                "macos".encode("utf-16-le"),
            )
            out = bytes(entries)
            self._assert_prefix_immutable(out)
            self._assert_foreign_immutable(out)
            return out, False

        # strategy == "shrink_userdata"
        data = self.userdata
        ceil_lba = int(plan["ceil_lba"])
        target_a = int(plan["android_gib"]) if android_gib is None else int(android_gib)
        need(target_a >= LEAST_ANDROID_GIB, f"Android size {target_a} GiB is below minimum {LEAST_ANDROID_GIB} GiB")
        start = -(-(data.first + target_a * GIB // SECTOR) // ALIGN) * ALIGN
        need(start > data.first and start <= ceil_lba, "Android size exceeds shrinkable region before foreign partitions")
        macos_bytes = (ceil_lba - start + 1) * SECTOR
        need(
            macos_bytes >= LEAST_MACOS_GIB * GIB,
            f"macOS partition ({macos_bytes // GIB} GiB) is below minimum {LEAST_MACOS_GIB} GiB",
        )
        ENTRY.pack_into(
            entries,
            128 * data.index,
            data.kind,
            data.guid,
            data.first,
            start - 1,
            data.flags,
            "userdata".encode("utf-16-le"),
        )
        if self.macos is not None:
            index = self.macos.index
            macos_guid = self.macos.guid
        else:
            used = {p.index for p in self.table.parts}
            index = next((i for i in range(self.table.count) if i not in used), None)
            need(index is not None, "no free GPT entry slot available for macos")
            macos_guid = uuid.uuid4().bytes_le
        ENTRY.pack_into(
            entries,
            128 * index,
            APFS_TYPE_GUID,
            macos_guid,
            start,
            ceil_lba,
            0,
            "macos".encode("utf-16-le"),
        )
        out = bytes(entries)
        self._assert_prefix_immutable(out)
        self._assert_foreign_immutable(out)
        return out, True

    def shared(self, android_gib: int, *, reclaim_foreign: bool = True) -> bytes:
        """Build GPT entries giving android_gib to userdata and the 4 MiB-aligned remainder to macos."""
        assert self.userdata is not None
        if self.foreign_parts and not reclaim_foreign:
            names = [p.name for p in self.foreign_parts]
            raise Refused(f"foreign partitions present after userdata ({names}); pass reclaim_foreign=True to reclaim")
        data = self.userdata
        need(android_gib >= LEAST_ANDROID_GIB, f"Android size {android_gib} GiB is below minimum {LEAST_ANDROID_GIB} GiB")
        start = -(-(data.first + android_gib * GIB // SECTOR) // ALIGN) * ALIGN
        need(start > data.first and start <= self.table.last_usable, "Android size exceeds disk capacity")
        macos_bytes = (self.table.last_usable - start + 1) * SECTOR
        need(
            macos_bytes >= LEAST_MACOS_GIB * GIB,
            f"macOS partition ({macos_bytes // GIB} GiB) is below minimum {LEAST_MACOS_GIB} GiB",
        )
        entries = bytearray(self.table.entries)
        # Clear all after_parts (foreign_parts and any old macos entry)
        for part in self.after_parts:
            entries[128 * part.index : 128 * part.index + 128] = bytes(128)
        # Preserve userdata's exact index, first_lba, Type GUID, Unique GUID, flags, and UTF-16LE name
        ENTRY.pack_into(
            entries,
            128 * data.index,
            data.kind,
            data.guid,
            data.first,
            start - 1,
            data.flags,
            "userdata".encode("utf-16-le"),
        )
        if self.macos is not None:
            index = self.macos.index
            macos_guid = self.macos.guid
        else:
            used = {p.index for p in self.prefix_parts} | {data.index}
            index = next((i for i in range(self.table.count) if i not in used), None)
            need(index is not None, "no free GPT entry slot available for macos")
            macos_guid = uuid.uuid4().bytes_le
        ENTRY.pack_into(
            entries,
            128 * index,
            APFS_TYPE_GUID,
            macos_guid,
            start,
            self.table.last_usable,
            0,
            "macos".encode("utf-16-le"),
        )
        out = bytes(entries)
        self._assert_prefix_immutable(out)
        return out

    def whole(self, *, reclaim_foreign: bool = True) -> bytes:
        """Build GPT entries removing 'macos' (and foreign_parts when allowed) and restoring 'userdata' to full disk."""
        assert self.userdata is not None
        if self.foreign_parts and not reclaim_foreign:
            names = [p.name for p in self.foreign_parts]
            raise Refused(f"foreign partitions present after userdata ({names}); pass reclaim_foreign=True to reclaim")
        data = self.userdata
        entries = bytearray(self.table.entries)
        for part in self.after_parts:
            entries[128 * part.index : 128 * part.index + 128] = bytes(128)
        ENTRY.pack_into(
            entries,
            128 * data.index,
            data.kind,
            data.guid,
            data.first,
            self.table.last_usable,
            data.flags,
            "userdata".encode("utf-16-le"),
        )
        out = bytes(entries)
        self._assert_prefix_immutable(out)
        return out

    def apply(self, entries: bytes, *, _fault_hook=None) -> None:
        self._assert_prefix_immutable(entries)
        self.table.write(entries, _fault_hook=_fault_hook)
        reread(self.path)
        refresh_partlabels()
        self.__init__(self.path)


def reread(path: str | os.PathLike[str]) -> None:
    """Trigger kernel GPT re-read on block devices (no-op on regular test files)."""
    if not str(path).startswith("/dev/"):
        return
    for _ in range(20):
        with open(path, "rb") as disk:
            try:
                fcntl.ioctl(disk, BLKRRPART)
                return
            except OSError:
                time.sleep(0.5)
    raise OSError("kernel refused BLKRRPART; reboot and retry")


def refresh_partlabels(sysfs: str | os.PathLike[str] = "/sys/class/block", part_dir: str | os.PathLike[str] = "/dev/disk/by-partlabel") -> dict[str, str]:
    """Refresh /dev/disk/by-partlabel symlinks from /sys/class/block/*/uevent after GPT reload."""
    sys_p = Path(sysfs)
    dst_p = Path(part_dir)
    if not sys_p.is_dir() or not dst_p.is_dir():
        return {}
    found: dict[str, str] = {}
    for entry in sorted(sys_p.iterdir()):
        uevent = entry / "uevent"
        if not uevent.is_file():
            continue
        try:
            facts = dict(line.split("=", 1) for line in uevent.read_text().splitlines() if "=" in line)
        except OSError:
            continue
        pname = facts.get("PARTNAME")
        dname = facts.get("DEVNAME")
        if pname and dname:
            found[pname] = f"/dev/{dname}"
            link = dst_p / pname
            try:
                if link.is_symlink() or link.exists():
                    link.unlink()
                link.symlink_to(f"/dev/{dname}")
            except OSError:
                pass
    # Remove stale symlinks (e.g. 'macos' after restore-android)
    for existing in list(dst_p.iterdir()):
        if existing.name not in found and existing.is_symlink():
            try:
                existing.unlink()
            except OSError:
                pass
    return found


def resolve_macos_partition(part_dir: str | os.PathLike[str] = "/dev/disk/by-partlabel") -> Path:
    """Return 'macos' partition path if present (dual-boot), else 'userdata' (single-OS)."""
    pdir = Path(part_dir)
    macos_p = pdir / "macos"
    if macos_p.exists():
        return macos_p
    return pdir / "userdata"


def wipe_android_metadata(part_dir: str | os.PathLike[str] = "/dev/disk/by-partlabel", wipe_bytes: int = WIPE_BYTES) -> list[str]:
    """Zero the first 16 MiB of Android userdata & metadata (ONLY for initial split or restore-android)."""
    pdir = Path(part_dir)
    wiped: list[str] = []
    chunk = bytes(MIB)
    for name in ("userdata", "metadata"):
        target = pdir / name
        if not target.exists():
            continue
        fd = os.open(str(target), os.O_RDWR)
        try:
            size = os.lseek(fd, 0, os.SEEK_END)
            limit = min(wipe_bytes, size) if size > 0 else wipe_bytes
            pos = 0
            while pos < limit:
                n = min(len(chunk), limit - pos)
                written = os.pwrite(fd, chunk[:n], pos)
                if written <= 0:
                    raise OSError(f"short wipe write on {target} at {pos}")
                pos += written
            os.fsync(fd)
            wiped.append(name)
        finally:
            os.close(fd)
    return wiped
