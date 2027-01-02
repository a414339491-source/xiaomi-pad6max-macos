#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Multi-extent Android Dynamic Partition (super / liblp) parser and firmware harvester.

Supports:
  - Primary & backup LpMetadataGeometry ('gDla' at 4096 / 8192)
  - Primary & backup LpMetadataHeader ('0PLA') across ALL metadata slots (0, 1, ...)
  - Single-extent and multi-extent logical partitions (vendor, odm, vendor_dlkm, mi_ext)
  - Pure-Python dm-linear table generation and Linux /dev/mapper/control ioctl mapping
    (DM_DEV_CREATE / DM_TABLE_LOAD / DM_DEV_SUSPEND / DM_DEV_REMOVE) with losetup fast-path
    for single-extent partitions.
  - Multi-panel NT36532 touch firmware + a730_zap.mbn harvesting across HyperOS 1-4 & custom ROMs.
"""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import os
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

LP_GEOMETRY_MAGIC = b"gDla"
LP_HEADER_MAGIC = b"0PLA"
LP_TARGET_TYPE_LINEAR = 0
LP_TARGET_TYPE_ZERO = 1

# Linux device-mapper ioctls (include/uapi/linux/dm-ioctl.h)
DM_VERSION_MAJOR = 4
DM_VERSION_MINOR = 0
DM_VERSION_PATCHLEVEL = 0
DM_IOCTL_SIZE = 312
DM_TARGET_SPEC_SIZE = 40
DM_READONLY_FLAG = 1 << 0
DM_DEV_CREATE = 0xC138FD03
DM_DEV_REMOVE = 0xC138FD04
DM_DEV_SUSPEND = 0xC138FD06
DM_TABLE_LOAD = 0xC138FD09


@dataclass(frozen=True)
class LpExtent:
    num_sectors: int       # 512-byte sectors
    target_type: int       # 0 = LINEAR, 1 = ZERO
    target_sector: int     # 512-byte sector offset on backing super device
    target_source: int = 0


@dataclass(frozen=True)
class LpPartition:
    name: str
    slot_index: int
    extents: tuple[LpExtent, ...]

    @property
    def total_sectors(self) -> int:
        return sum(e.num_sectors for e in self.extents)

    @property
    def total_bytes(self) -> int:
        return self.total_sectors * 512


def _parse_geometry(f) -> tuple[int, int]:
    """Return (metadata_max_size, metadata_slot_count) from primary or backup LpMetadataGeometry."""
    for geo_off in (4096, 8192):
        f.seek(geo_off)
        geo = f.read(4096)
        if len(geo) < 52 or geo[:4] != LP_GEOMETRY_MAGIC:
            continue
        meta_max, slot_count = struct.unpack_from("<II", geo, 40)
        if 4096 <= meta_max <= (4 << 20) and 1 <= slot_count <= 8:
            return meta_max, slot_count
    raise ValueError("No valid LpMetadataGeometry ('gDla') found in super image")


def _parse_metadata_blob(blob: bytes, slot_index: int) -> dict[str, LpPartition]:
    if len(blob) < 128 or blob[:4] != LP_HEADER_MAGIC:
        return {}
    header_size = struct.unpack_from("<I", blob, 8)[0]
    tables_size = struct.unpack_from("<I", blob, 44)[0]
    if header_size < 128 or header_size + tables_size > len(blob):
        return {}
    p_off, p_num, p_es = struct.unpack_from("<III", blob, 80)
    e_off, e_num, e_es = struct.unpack_from("<III", blob, 92)
    if p_es < 52 or e_es < 24:
        return {}

    tables = blob[header_size : header_size + tables_size]
    out: dict[str, LpPartition] = {}
    for idx in range(p_num):
        po = p_off + idx * p_es
        if po + 52 > len(tables):
            break
        rec = tables[po : po + p_es]
        pname = rec[:36].split(b"\0", 1)[0].decode("latin1", "ignore")
        first_e, num_e = struct.unpack_from("<II", rec, 40)
        if not pname or num_e == 0:
            continue
        exts: list[LpExtent] = []
        for ei in range(first_e, first_e + num_e):
            eo = e_off + ei * e_es
            if eo + 24 > len(tables):
                exts = []
                break
            num_sec, ttype, target_sec, tsrc = struct.unpack_from("<QIQI", tables, eo)
            exts.append(LpExtent(num_sectors=num_sec, target_type=ttype, target_sector=target_sec, target_source=tsrc))
        if exts:
            out[pname] = LpPartition(name=pname, slot_index=slot_index, extents=tuple(exts))
    return out


def parse_super_partitions(super_path: str | os.PathLike[str]) -> dict[str, LpPartition]:
    """Parse ALL metadata slots (0..slot_count-1, primary & backup) and return best partition map."""
    merged: dict[str, LpPartition] = {}
    with open(super_path, "rb") as f:
        meta_max, slot_count = _parse_geometry(f)
        base = 4096 * 3  # 4K reserved + 4K primary geo + 4K backup geo
        for slot_idx in range(slot_count):
            parsed: dict[str, LpPartition] = {}
            for copy_idx in (0, 1):
                off = base + (copy_idx * slot_count + slot_idx) * meta_max
                f.seek(off)
                blob = f.read(meta_max)
                parsed = _parse_metadata_blob(blob, slot_idx)
                if parsed:
                    break
            for name, part in parsed.items():
                prev = merged.get(name)
                if prev is None or part.total_sectors > prev.total_sectors:
                    merged[name] = part
    return merged


def build_dm_linear_table(part: LpPartition, backing_dev: str) -> list[str]:
    """Generate exact Linux dm-linear table lines for a (possibly multi-extent) LpPartition."""
    lines: list[str] = []
    logical_sec = 0
    for ext in part.extents:
        if ext.target_type == LP_TARGET_TYPE_LINEAR:
            lines.append(f"{logical_sec} {ext.num_sectors} linear {backing_dev} {ext.target_sector}")
        elif ext.target_type == LP_TARGET_TYPE_ZERO:
            lines.append(f"{logical_sec} {ext.num_sectors} zero")
        else:
            raise ValueError(f"Unsupported LP extent target_type {ext.target_type} in {part.name}")
        logical_sec += ext.num_sectors
    return lines


def _pack_dm_ioctl(
    name: str,
    data_size: int,
    target_count: int = 0,
    flags: int = DM_READONLY_FLAG,
    *,
    dev: int = 0,
    uuid: str = "",
) -> bytearray:
    """Pack exact Linux UAPI struct dm_ioctl (312 bytes, include/uapi/linux/dm-ioctl.h).

    Offsets:
      @0   version[3]    (3I, 12 B)
      @12  data_size     (I,   4 B)
      @16  data_start    (I,   4 B)
      @20  target_count  (I,   4 B)
      @24  open_count    (i,   4 B)
      @28  flags         (I,   4 B)
      @32  event_nr      (I,   4 B)
      @36  padding       (I,   4 B)
      @40  dev           (Q,   8 B)
      @48  name[128]
      @176 uuid[129]
      @305 data[7]       -> total 312 B
    """
    buf = bytearray(data_size)
    struct.pack_into(
        "<3IIIIiIIIQ",
        buf,
        0,
        DM_VERSION_MAJOR,
        DM_VERSION_MINOR,
        DM_VERSION_PATCHLEVEL,
        data_size,
        DM_IOCTL_SIZE,
        target_count,
        0,      # open_count
        flags,
        0,      # event_nr
        0,      # padding
        dev,
    )
    name_b = name.encode("utf-8")[:127]
    buf[48 : 48 + len(name_b)] = name_b
    if uuid:
        uuid_b = uuid.encode("utf-8")[:128]
        buf[176 : 176 + len(uuid_b)] = uuid_b
    return buf


def create_dm_linear_device(dm_name: str, part: LpPartition, backing_dev: str) -> str:
    """Create a read-only Linux device-mapper linear device via /dev/mapper/control ioctls."""
    ctrl = "/dev/mapper/control"
    if not os.path.exists(ctrl):
        raise OSError("Linux /dev/mapper/control not available")

    # Resolve backing device major:minor for dm-linear param string
    st = os.stat(backing_dev)
    dev_spec = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}" if os.path.exists(backing_dev) else backing_dev

    targets_blob = bytearray()
    logical_sec = 0
    for ext in part.extents:
        if ext.target_type == LP_TARGET_TYPE_LINEAR:
            ttype = b"linear"
            param = f"{dev_spec} {ext.target_sector}\x00".encode("ascii")
        elif ext.target_type == LP_TARGET_TYPE_ZERO:
            ttype = b"zero"
            param = b"\x00"
        else:
            raise ValueError(f"Unsupported extent type {ext.target_type}")
        rec_len = (DM_TARGET_SPEC_SIZE + len(param) + 7) & ~7
        spec = bytearray(rec_len)
        struct.pack_into("<QQiI16s", spec, 0, logical_sec, ext.num_sectors, 0, rec_len, ttype)
        spec[DM_TARGET_SPEC_SIZE : DM_TARGET_SPEC_SIZE + len(param)] = param
        targets_blob.extend(spec)
        logical_sec += ext.num_sectors

    fd = os.open(ctrl, os.O_RDWR)
    try:
        # Remove stale mapping if present
        try:
            rm_buf = _pack_dm_ioctl(dm_name, DM_IOCTL_SIZE, flags=0)
            fcntl.ioctl(fd, DM_DEV_REMOVE, rm_buf, True)
        except OSError:
            pass

        create_buf = _pack_dm_ioctl(dm_name, DM_IOCTL_SIZE, flags=DM_READONLY_FLAG)
        fcntl.ioctl(fd, DM_DEV_CREATE, create_buf, True)

        total_sz = max(16384, DM_IOCTL_SIZE + len(targets_blob))
        load_buf = _pack_dm_ioctl(dm_name, total_sz, target_count=len(part.extents), flags=DM_READONLY_FLAG)
        load_buf[DM_IOCTL_SIZE : DM_IOCTL_SIZE + len(targets_blob)] = targets_blob
        fcntl.ioctl(fd, DM_TABLE_LOAD, load_buf, True)

        # Resume device (DM_DEV_SUSPEND without DM_SUSPEND_FLAG activates loaded table)
        resume_buf = _pack_dm_ioctl(dm_name, DM_IOCTL_SIZE, flags=DM_READONLY_FLAG)
        fcntl.ioctl(fd, DM_DEV_SUSPEND, resume_buf, True)
        dev_num = struct.unpack_from("<Q", resume_buf, 40)[0]
        major = (dev_num >> 8) & 0xFFF | ((dev_num >> 32) & ~0xFFF)
        minor = (dev_num & 0xFF) | ((dev_num >> 12) & ~0xFF)
    finally:
        os.close(fd)

    dm_path = f"/dev/dm-{minor}"
    if not os.path.exists(dm_path):
        dm_path = f"/dev/mapper/{dm_name}"
    if not os.path.exists(dm_path):
        os.makedirs("/dev/mapper", exist_ok=True)
        os.mknod(dm_path, 0o600 | 0o060000, os.makedev(major, minor))
    return dm_path


def remove_dm_device(dm_name: str) -> None:
    ctrl = "/dev/mapper/control"
    if not os.path.exists(ctrl):
        return
    try:
        fd = os.open(ctrl, os.O_RDWR)
        try:
            rm_buf = _pack_dm_ioctl(dm_name, DM_IOCTL_SIZE, flags=0)
            fcntl.ioctl(fd, DM_DEV_REMOVE, rm_buf, True)
        finally:
            os.close(fd)
    except OSError:
        pass


def candidate_partition_names(slots: list[str]) -> list[str]:
    """Search order across vendor, odm, vendor_dlkm, mi_ext (active slot -> inactive -> slotless)."""
    names: list[str] = []
    for base in ("vendor", "odm", "vendor_dlkm", "mi_ext"):
        for s in slots:
            names.append(f"{base}_{s}")
        names.append(base)
    return names


def _mount_ro(dev: str, mp: str) -> bool:
    for argv in (
        ["mount", "-t", "erofs", "-o", "ro", dev, mp],
        ["mount", "-t", "ext4", "-o", "ro", dev, mp],
        ["mount", "-t", "f2fs", "-o", "ro", dev, mp],
        ["mount", "-t", "squashfs", "-o", "ro", dev, mp],
        ["mount", "-o", "ro", dev, mp],
    ):
        if subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return True
    return False


def _harvest_from_root(
    root: Path,
    wanted: dict[str, Path],
    optional: dict[str, Path] | None = None,
) -> bool:
    targets = dict(wanted)
    if optional:
        targets.update(optional)
    for fname, dst in targets.items():
        if dst.is_file() and dst.stat().st_size > 4096:
            continue
        direct = [root / "firmware" / fname, root / "etc/firmware" / fname, root / "image" / fname, root / fname]
        found = next((p for p in direct if p.is_file()), None)
        if found is None:
            for p in root.glob(f"**/{fname}"):
                if p.is_file():
                    found = p
                    break
        if found is None and fname.startswith("novatek_nt36532"):
            search_root = (root / "firmware") if (root / "firmware").is_dir() else root
            for p in search_root.glob("**/novatek_nt36532*.bin"):
                if p.is_file() and p.stat().st_size > 32768:
                    found = p
                    break
        if found is not None:
            dst.write_bytes(found.read_bytes())
            print(f"[super_lp] Extracted {fname} from {found} ({dst.stat().st_size} B)", flush=True)
    return all(dst.is_file() and dst.stat().st_size > 4096 for dst in wanted.values())


def harvest_sensors_from_root(root: Path, sensors_dst: Path) -> int:
    """Harvest SLPI sensor registry configs from a mounted vendor root.

    Copies:
      - root/etc/sensors/sns_reg_config -> sensors_dst/sns_reg_config (regular non-symlink)
      - regular non-symlink, non-dotfile files in root/etc/sensors/config -> sensors_dst/config/<name>
      - sorted LF-terminated sensors_dst/config.list (ONLY when >=1 config file was copied,
        matching YudiSlpiFastrpc.h NUL-splitting requirements).
    """
    copied = 0
    reg_src = root / "etc/sensors/sns_reg_config"
    if not reg_src.is_symlink() and reg_src.is_file():
        sensors_dst.mkdir(parents=True, exist_ok=True)
        (sensors_dst / "sns_reg_config").write_bytes(reg_src.read_bytes())
        copied += 1

    cfg_src_dir = root / "etc/sensors/config"
    if cfg_src_dir.is_dir() and not cfg_src_dir.is_symlink():
        names: list[str] = []
        cfg_dst_dir = sensors_dst / "config"
        for entry in sorted(cfg_src_dir.iterdir(), key=lambda p: p.name):
            name = entry.name
            if not name or name.startswith(".") or "/" in name or "\\" in name or ".." in name:
                continue
            if entry.is_symlink() or not entry.is_file():
                continue
            cfg_dst_dir.mkdir(parents=True, exist_ok=True)
            (cfg_dst_dir / name).write_bytes(entry.read_bytes())
            names.append(name)
            copied += 1
        if names:
            sensors_dst.mkdir(parents=True, exist_ok=True)
            (sensors_dst / "config.list").write_text("\n".join(names) + "\n", encoding="utf-8")
    return copied


def harvest_firmware_from_super(
    super_path: str | os.PathLike[str],
    slots: list[str],
    fw_dir: Path,
    mount_point: str = "/mnt/vendor",
) -> bool:
    """Mount single-extent (losetup) and multi-extent (dm-linear) logical partitions to harvest firmware."""
    fw_dir.mkdir(parents=True, exist_ok=True)
    wanted = {
        "novatek_nt36532_m80_fw_csot.bin": fw_dir / "novatek_nt36532_m80_fw_csot.bin",
        "a730_zap.mbn": fw_dir / "a730_zap.mbn",
    }
    optional = {
        "vpu20_4v.mbn": fw_dir / "vpu20_4v.mbn",
    }
    sensors_dst = fw_dir / "sensors"
    if (
        all(dst.is_file() and dst.stat().st_size > 4096 for dst in (*wanted.values(), *optional.values()))
        and (sensors_dst / "sns_reg_config").is_file()
    ):
        return True

    lp_map = parse_super_partitions(super_path)
    mp = Path(mount_point)
    mp.mkdir(parents=True, exist_ok=True)

    for idx, pname in enumerate(candidate_partition_names(slots)):
        part = lp_map.get(pname)
        if part is None:
            continue
        dev_to_mount: str | None = None
        dm_name: str | None = None
        loop_dev: str | None = None
        try:
            if len(part.extents) == 1 and part.extents[0].target_type == LP_TARGET_TYPE_LINEAR:
                ext = part.extents[0]
                loop_dev = f"/dev/loop{idx % 8}"
                subprocess.run(["umount", "-l", mount_point], stderr=subprocess.DEVNULL)
                subprocess.run(["/bin/losetup", "-d", loop_dev], stderr=subprocess.DEVNULL)
                rc = subprocess.run([
                    "/bin/losetup", "-r",
                    "-o", str(ext.target_sector * 512),
                    "--sizelimit", str(ext.num_sectors * 512),
                    loop_dev, str(super_path),
                ]).returncode
                if rc == 0:
                    dev_to_mount = loop_dev
            else:
                dm_name = f"yudi_lp_{pname}"
                dev_to_mount = create_dm_linear_device(dm_name, part, str(super_path))

            if dev_to_mount and _mount_ro(dev_to_mount, mount_point):
                _harvest_from_root(mp, wanted, optional)
                if pname == "vendor" or pname.startswith("vendor_"):
                    n_sns = harvest_sensors_from_root(mp, sensors_dst)
                    if n_sns:
                        print(f"[super_lp] Harvested {n_sns} SLPI sensor config file(s) from {pname}", flush=True)
                subprocess.run(["umount", "-l", mount_point], stderr=subprocess.DEVNULL)
                if (
                    all(dst.is_file() and dst.stat().st_size > 4096 for dst in (*wanted.values(), *optional.values()))
                    and (sensors_dst / "sns_reg_config").is_file()
                ):
                    return True
        except Exception as err:
            print(f"[super_lp] skip {pname}: {err}", flush=True)
        finally:
            subprocess.run(["umount", "-l", mount_point], stderr=subprocess.DEVNULL)
            if loop_dev:
                subprocess.run(["/bin/losetup", "-d", loop_dev], stderr=subprocess.DEVNULL)
            if dm_name:
                remove_dm_device(dm_name)
    return all(dst.is_file() and dst.stat().st_size > 4096 for dst in wanted.values())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("harvest")
    h.add_argument("--super", dest="super_path", default="/dev/disk/by-partlabel/super")
    h.add_argument("--slots", default=os.environ.get("FW_SLOTS", "a b"))
    h.add_argument("--fw-dir", type=Path, default=Path("/lib/firmware/qcom/sm8475/Xiaomi/yudi"))
    h.add_argument("--mount-point", default="/mnt/vendor")

    t = sub.add_parser("table")
    t.add_argument("super_path")
    t.add_argument("partition")
    t.add_argument("--dev", default="/dev/disk/by-partlabel/super")

    args = ap.parse_args()
    if args.cmd == "harvest":
        harvest_firmware_from_super(args.super_path, args.slots.split(), args.fw_dir, args.mount_point)
    elif args.cmd == "table":
        parts = parse_super_partitions(args.super_path)
        if args.partition not in parts:
            raise SystemExit(f"partition {args.partition!r} not found")
        for line in build_dm_linear_table(parts[args.partition], args.dev):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
