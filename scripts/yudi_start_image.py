#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-Python 3.9+ YDSTART1 dual-boot image packer, reader, inspector, and updater.

Packs YudiStartStage (ARM64 start.bin) + BootShim/UEFI + macOS PONGFAT1 (gzip) +
optional yudi-installer PONGFAT1 (gzip) + optional stock Android GKI kernel/ramdisk/keep +
optional NT36532 touch firmware + JSON metadata into a single 192 MiB Android boot v4 image.
"""
from __future__ import annotations

import argparse
import gzip
import json
import lzma
import struct
import zlib
from pathlib import Path

try:
    import pure_zstd
except ImportError:
    from scripts import pure_zstd  # type: ignore[no-redef]

PARTITION_MAX = 201_326_592   # 192 MiB boot_a / boot_b ceiling on yudi
UNPACKED_MAX = 201_326_592    # < 224 MiB ABL kernel decompression window
KERNEL_UNPACK_MAX = 256 << 20 # 256 MiB decompressor safety cap
MIB2 = 1 << 21
MAGIC = b"YDSTART1"
LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
LZ4_FRAME_MAGIC = b"\x04\x22\x4d\x18"
XZ_MAGIC = b"\xfd\x37\x7a\x58\x5a\x00"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# Exact layout of firmware/StartStage/StartTable.h at offset 0x40 (1176 bytes):
#   magic(8), bytes(8), uefi(at,bytes), macos(at,bytes), macosBytes(8),
#   setup(at,bytes), setupBytes(8), android(at,bytes), keep(at,bytes),
#   touch_fw(at,bytes), about(at,bytes), default_system(4), timeout_ms(4), cmdline(1024)
TABLE = struct.Struct("<8sQ" + "QQ" + "QQQ" + "QQQ" + "QQ" * 4 + "II" + "1024s")


class Bad(Exception):
    """Invalid or out-of-bounds boot image."""


def up(value: int, to: int) -> int:
    return -(-value // to) * to


def is_arm64_image(data: bytes) -> bool:
    return len(data) >= 64 and data[56:60] == b"ARM\x64"


def is_uefi_firmware_image(raw: bytes) -> bool:
    """Return True if raw ARM64 image embeds an EDK2 Firmware Volume Header (_FVH)."""
    if not is_arm64_image(raw):
        return False
    return b"_FVH" in raw[:524288]


def is_linux_arm64_kernel(raw: bytes) -> bool:
    """Strict Linux/Android ARM64 kernel check (rejects bare EDK2/WOA/Silicium UEFI)."""
    if not is_arm64_image(raw):
        return False
    if b"_FVH" in raw[:524288]:
        return False
    return b"Linux version " in raw


def boot_parts(image: bytes) -> tuple[bytes, bytes, bytes, bytes, str]:
    """Return (page0, kernel, ramdisk, dtb, cmdline) of an Android boot image (v0..v4)."""
    if len(image) < 4096 or image[:8] != b"ANDROID!":
        raise Bad("not an Android boot image")
    version = struct.unpack_from("<I", image, 40)[0]
    if version >= 3:
        kernel_sz, ramdisk_sz = struct.unpack_from("<II", image, 8)
        page = 4096
        line = image[44 : 44 + 1536]
        dtb_sz = 0
    else:
        kernel_sz, _, ramdisk_sz, _, second_sz, _, _, page = struct.unpack_from("<8I", image, 8)
        line = image[64:576].split(b"\0", 1)[0] + image[608:1632]
        dtb_sz = struct.unpack_from("<I", image, 1648)[0] if version == 2 else 0
        if second_sz or page not in (2048, 4096, 8192, 16384):
            raise Bad("unsupported legacy Android boot image format")
    at = page
    out = []
    for sz in (kernel_sz, ramdisk_sz, dtb_sz):
        chunk = bytes(image[at : at + sz])
        if len(chunk) != sz:
            raise Bad("truncated Android boot image")
        out.append(chunk)
        at += up(sz, page)
    return bytes(image[:page]), out[0], out[1], out[2], line.split(b"\0", 1)[0].decode("utf-8", "replace")


def gunzip_with_tail(data: bytes) -> tuple[bytes, bytes]:
    """Decompress a single gzip member and return (unpacked, trailing_bytes)."""
    dec = zlib.decompressobj(31)
    try:
        raw = dec.decompress(data)
    except zlib.error as err:
        raise Bad(f"corrupt gzip stream: {err}") from err
    if not dec.eof:
        raise Bad("truncated gzip stream")
    return raw, dec.unused_data


def lz4_decompress_block(src: bytes, max_out: int = 8 << 20, history: bytes = b"") -> bytes:
    """Pure-Python RFC/spec-compliant LZ4 raw block decompressor with optional 64 KiB history."""
    n = len(src)
    i = 0
    hist_len = len(history)
    out = bytearray(history)
    limit = hist_len + max_out
    while i < n:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while True:
                if i >= n:
                    raise Bad("truncated LZ4 literal length")
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        if i + lit_len > n:
            raise Bad("truncated LZ4 literals")
        if len(out) + lit_len > limit:
            raise Bad("LZ4 block exceeds max_out limit")
        out.extend(src[i : i + lit_len])
        i += lit_len
        if i >= n:
            break
        if i + 2 > n:
            raise Bad("truncated LZ4 match offset")
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset == 0 or offset > len(out):
            raise Bad("invalid LZ4 match offset")
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while True:
                if i >= n:
                    raise Bad("truncated LZ4 match length")
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        if len(out) + match_len > limit:
            raise Bad("LZ4 match exceeds max_out limit")
        start = len(out) - offset
        if offset >= match_len:
            out.extend(out[start : start + match_len])
        else:
            # Overlapping copy (RLE pattern)
            for k in range(match_len):
                out.append(out[start + k])
    return bytes(out[hist_len:])


def unlz4_legacy(data: bytes, max_size: int = KERNEL_UNPACK_MAX) -> bytes:
    """Pure-Python Linux LZ4-legacy frame decompressor (magic 0x184C2102 + 8 MiB blocks)."""
    if len(data) < 8 or data[:4] != LZ4_LEGACY_MAGIC:
        raise Bad("not an LZ4-legacy stream")
    out = bytearray()
    at = 4
    while at + 4 <= len(data):
        blk_sz = struct.unpack_from("<I", data, at)[0]
        if blk_sz == 0:
            break
        at += 4
        if blk_sz > len(data) - at:
            raise Bad("truncated LZ4-legacy block")
        chunk = lz4_decompress_block(data[at : at + blk_sz])
        if len(out) + len(chunk) > max_size:
            raise Bad("LZ4-legacy output exceeds max_size")
        out.extend(chunk)
        at += blk_sz
        # Linux kernel LZ4-legacy may have trailing FDT or zeros after stream
        if at + 4 <= len(data) and data[at : at + 4] == b"\xd0\x0d\xfe\xed":
            break
    return bytes(out)


def unlz4_frame(data: bytes, max_size: int = KERNEL_UNPACK_MAX) -> bytes:
    """Pure-Python LZ4 Frame Format decompressor (magic 0x184D2204, indep & linked 64 KiB blocks)."""
    if len(data) < 7 or data[:4] != LZ4_FRAME_MAGIC:
        raise Bad("not an LZ4-frame stream")
    flg = data[4]
    bd = data[5]
    if (flg >> 6) != 1:
        raise Bad("unsupported LZ4-frame version")
    if flg & 0x02:
        raise Bad("reserved bit set in LZ4-frame FLG")
    b_indep = bool(flg & 0x20)
    b_checksum = bool(flg & 0x10)
    has_c_size = bool(flg & 0x08)
    c_checksum = bool(flg & 0x04)
    has_dict_id = bool(flg & 0x01)

    if bd & 0x8F:
        raise Bad("reserved bits set in LZ4-frame BD")
    blk_max_id = (bd >> 4) & 0x07
    blk_max_map = {4: 64 << 10, 5: 256 << 10, 6: 1 << 20, 7: 4 << 20}
    if blk_max_id not in blk_max_map:
        raise Bad(f"invalid LZ4-frame block max size id {blk_max_id}")
    blk_max = blk_max_map[blk_max_id]

    at = 6
    c_size = None
    if has_c_size:
        if at + 8 > len(data):
            raise Bad("truncated LZ4-frame content size")
        c_size = struct.unpack_from("<Q", data, at)[0]
        if c_size > max_size:
            raise Bad("LZ4-frame content size exceeds max_size")
        at += 8
    if has_dict_id:
        if at + 4 > len(data):
            raise Bad("truncated LZ4-frame dict ID")
        if struct.unpack_from("<I", data, at)[0] != 0:
            raise Bad("LZ4-frame external dictionary unsupported")
        at += 4
    if at >= len(data):
        raise Bad("truncated LZ4-frame header checksum")
    at += 1  # HC byte

    out = bytearray()
    hist = b""
    saw_endmark = False
    while at + 4 <= len(data):
        blk_hdr = struct.unpack_from("<I", data, at)[0]
        at += 4
        if blk_hdr == 0:
            saw_endmark = True
            break
        uncompressed = bool(blk_hdr & 0x80000000)
        sz = blk_hdr & 0x7FFFFFFF
        if sz > len(data) - at:
            raise Bad("truncated LZ4-frame block")
        raw_blk = data[at : at + sz]
        at += sz
        if b_checksum:
            if at + 4 > len(data):
                raise Bad("truncated LZ4-frame block checksum")
            at += 4
        if uncompressed:
            if sz > blk_max:
                raise Bad("LZ4-frame uncompressed block exceeds max block size")
            chunk = raw_blk
        else:
            chunk = lz4_decompress_block(raw_blk, max_out=blk_max, history=hist)
        if len(out) + len(chunk) > max_size:
            raise Bad("LZ4-frame output exceeds max_size")
        out.extend(chunk)
        if not b_indep:
            hist = bytes(out[-65536:])

    if not saw_endmark:
        raise Bad("truncated LZ4-frame (missing EndMark)")
    if c_checksum:
        if at + 4 > len(data):
            raise Bad("truncated LZ4-frame content checksum")
        at += 4
    if c_size is not None and len(out) != c_size:
        raise Bad(f"LZ4-frame output length {len(out)} != declared {c_size}")
    return bytes(out)


def unxz_or_lzma(data: bytes, max_size: int = KERNEL_UNPACK_MAX) -> bytes:
    """Decompress an XZ or raw LZMA-alone Linux kernel stream (tolerates trailing DTB)."""
    dec = lzma.LZMADecompressor(lzma.FORMAT_AUTO)
    try:
        raw = dec.decompress(data, max_length=max_size + 1)
    except lzma.LZMAError as err:
        raise Bad(f"corrupt XZ/LZMA stream: {err}") from err
    if len(raw) > max_size:
        raise Bad("XZ/LZMA output exceeds max_size")
    if not dec.eof:
        raise Bad("truncated XZ/LZMA stream")
    return raw


def unzstd(data: bytes, max_size: int = KERNEL_UNPACK_MAX) -> bytes:
    """Decompress a Zstandard-compressed Linux kernel stream (CLI fast-path or pure Python)."""
    try:
        return pure_zstd.decompress(data, max_size=max_size)
    except pure_zstd.ZstdError as err:
        raise Bad(f"corrupt Zstandard stream: {err}") from err


def _is_raw_lzma_header(data: bytes) -> bool:
    """Heuristic for raw LZMA-alone header (props byte 0x5D, dict size power-of-2)."""
    if len(data) < 13 or data[0] != 0x5D:
        return False
    dict_sz = struct.unpack_from("<I", data, 1)[0]
    return dict_sz >= 4096 and (dict_sz & (dict_sz - 1)) == 0 and dict_sz <= (128 << 20)


def unpacked_kernel(kernel: bytes) -> bytes:
    """Unpack raw ARM64, gzip, LZ4-legacy, LZ4-frame, XZ/LZMA, or Zstandard kernel Image."""
    if kernel[:2] == b"\x1f\x8b":
        raw = gunzip_with_tail(kernel)[0]
    elif kernel[:4] == LZ4_LEGACY_MAGIC:
        raw = unlz4_legacy(kernel)
    elif kernel[:4] == LZ4_FRAME_MAGIC:
        raw = unlz4_frame(kernel)
    elif kernel[:6] == XZ_MAGIC or _is_raw_lzma_header(kernel):
        raw = unxz_or_lzma(kernel)
    elif kernel[:4] == ZSTD_MAGIC:
        raw = unzstd(kernel)
    else:
        raw = kernel
    if not is_arm64_image(raw):
        raise Bad("kernel is not a valid ARM64 Image")
    return raw


def android_parts(image: bytes) -> dict:
    """Extract Android GKI/custom kernel (v2/v3/v4), ramdisk, page0, and lossless reconstruction metadata."""
    page, kernel, ramdisk, *_ = boot_parts(image)
    ver = struct.unpack_from("<I", image, 40)[0]
    if ver not in (2, 3, 4):
        raise Bad(f"Android boot image header version {ver} is unsupported (expected 2, 3, or 4)")
    raw = unpacked_kernel(kernel)
    if not is_linux_arm64_kernel(raw):
        raise Bad("boot image kernel is not a Linux/Android ARM64 kernel (possible foreign UEFI/WOA)")
    blank = bytearray(image)
    if raw is kernel:
        blank[len(page) : len(page) + len(kernel)] = bytes(len(kernel))
    at = len(page) + up(len(kernel), len(page))
    blank[at : at + len(ramdisk)] = bytes(len(ramdisk))
    return {
        "android": raw,
        "ramdisk": ramdisk,
        "page": page,
        "keep": gzip.compress(bytes(blank), 6, mtime=0),
    }


def _extract_uefi_and_pongfat(blob: bytes) -> tuple[bytes, bytes, bytes, bytes]:
    """From a single-OS macOS boot.img or YDSTART1 image, return (uefi_raw, tail_dtb, page0, pongfat_raw)."""
    if blob[:8] != b"ANDROID!":
        raise Bad("expected Android boot image")
    parts = read(blob)
    if parts is not None:
        return parts["uefi"], parts["tail"], parts["page"], gzip.decompress(parts["macos"])
    page, kernel, ramdisk, *_ = boot_parts(blob)
    raw, tail = gunzip_with_tail(kernel) if kernel[:2] == b"\x1f\x8b" else (kernel, b"")
    if not is_arm64_image(raw):
        raise Bad("UEFI kernel image missing ARM64 magic")
    if ramdisk[:8] != b"PONGFAT1":
        raise Bad("boot image ramdisk missing PONGFAT1 header")
    return raw, tail, page, ramdisk


def _extract_pongfat(blob: bytes) -> bytes:
    if blob[:8] == b"PONGFAT1":
        return blob
    if blob[:8] == b"ANDROID!":
        _, _, ramdisk, *_ = boot_parts(blob)
        if ramdisk[:8] == b"PONGFAT1":
            return ramdisk
    raise Bad("payload is neither raw PONGFAT1 nor an Android boot image carrying PONGFAT1")


def _default_page0() -> bytes:
    page = bytearray(4096)
    page[:8] = b"ANDROID!"
    struct.pack_into("<I", page, 20, 1584)  # header_size
    struct.pack_into("<I", page, 40, 4)     # header_version = 4
    return bytes(page)


def make(
    stage: bytes,
    uefi: bytes,
    macos_fat: bytes,
    android: bytes | dict | None = None,
    setup_fat: bytes | None = None,
    touch_fw: bytes | None = None,
    about: dict | None = None,
    default_system: str = "macos",
    timeout_s: int = 5,
    cmdline: str = "",
    page: bytes | None = None,
    tail: bytes = b"",
    level: int = 6,
) -> bytes:
    """Assemble a YDSTART1 dual-boot Android boot v4 image with strict size & round-trip checks."""
    if not is_arm64_image(stage) or (len(stage) % 4096) != 0:
        raise Bad("stage must be a 4 KiB-aligned ARM64 Image")

    if uefi[:8] == b"ANDROID!":
        uefi_raw, extracted_tail, extracted_page, _ = _extract_uefi_and_pongfat(uefi)
        if not tail:
            tail = extracted_tail
        if page is None:
            page = extracted_page
    else:
        uefi_raw = uefi
        if not is_arm64_image(uefi_raw):
            raise Bad("uefi payload missing ARM64 magic")

    macos_raw = _extract_pongfat(macos_fat)
    setup_raw = _extract_pongfat(setup_fat) if setup_fat is not None else None
    if len(cmdline.encode("utf-8")) > 1000:
        raise Bad("cmdline exceeds 1000 bytes")

    def_idx = 1 if default_system == "android" else 0
    timeout_ms = max(0, int(timeout_s) * 1000)

    body = bytearray(stage)
    table: dict[str, tuple[int, int]] = {}

    def add(name: str, data: bytes, align: int = 4096) -> None:
        pad = (-len(body)) % align
        if pad:
            body.extend(bytes(pad))
        table[name] = (len(body), len(data))
        body.extend(data)

    add("uefi", uefi_raw, 4096)
    macos_gz = gzip.compress(macos_raw, level, mtime=0)
    add("macos", macos_gz, 4096)

    setup_bytes = 0
    if setup_raw is not None:
        setup_bytes = len(setup_raw)
        add("setup", gzip.compress(setup_raw, level, mtime=0), 4096)

    if touch_fw:
        add("touch_fw", touch_fw, 4096)

    android_kernel = None
    ramdisk = b""
    if android is not None:
        aparts = android if isinstance(android, dict) else android_parts(android)
        android_kernel = aparts["android"]
        ramdisk = aparts["ramdisk"]
        page = aparts["page"]
        add("keep", aparts["keep"], 4096)

    meta = dict(about or {})
    meta.setdefault("version", "1.2.0")
    meta["default_system"] = "android" if def_idx == 1 else "macos"
    meta["timeout_s"] = timeout_ms // 1000
    meta.setdefault("layout", "android-macos" if android_kernel is not None else "macos")
    add("about", json.dumps(meta, sort_keys=True, ensure_ascii=False).encode("utf-8"), 4096)

    whole = up(len(body), 4096)
    if android_kernel is not None:
        add("android", android_kernel, MIB2)
        needs = max(struct.unpack_from("<Q", android_kernel, 16)[0], len(android_kernel))
        table["android"] = (table["android"][0], up(needs, 4096))
        whole = table["android"][0] + table["android"][1] + MIB2

    if whole > UNPACKED_MAX:
        raise Bad(f"unpacked YDSTART1 body ({whole} B) exceeds ABL safe ceiling ({UNPACKED_MAX} B)")

    body.extend(bytes((-len(body)) % 4096))
    struct.pack_into("<Q", body, 16, whole)
    TABLE.pack_into(
        body,
        0x40,
        MAGIC,
        whole,
        *table.get("uefi", (0, 0)),
        *table.get("macos", (0, 0)),
        len(macos_raw),
        *table.get("setup", (0, 0)),
        setup_bytes,
        *table.get("android", (0, 0)),
        *table.get("keep", (0, 0)),
        *table.get("touch_fw", (0, 0)),
        *table.get("about", (0, 0)),
        def_idx,
        timeout_ms,
        cmdline.encode("utf-8"),
    )

    packed = gzip.compress(bytes(body), level, mtime=0) + tail
    if page is not None and struct.unpack_from("<I", page, 40)[0] >= 3:
        first = bytearray(page)
    else:
        # Promote v2 Android page0 into valid outer boot v4 header while keeping exact v2 inside 'keep'
        first = bytearray(_default_page0())
        if page is not None and len(page) >= 48 and struct.unpack_from("<I", page, 40)[0] == 2:
            first[16:20] = page[44:48]  # preserve os_version for KeyMint FBE
            v2_cmd = (page[64:576].split(b"\0", 1)[0] + page[608:1632].split(b"\0", 1)[0])[:1535]
            first[44 : 44 + len(v2_cmd)] = v2_cmd
    struct.pack_into("<II", first, 8, len(packed), len(ramdisk))
    if struct.unpack_from("<I", first, 40)[0] >= 4:
        struct.pack_into("<I", first, 1580, 0)  # clear stale AVB signature_size
    out = b"".join(p + bytes((-len(p)) % 4096) for p in (bytes(first), packed, ramdisk))
    if len(out) > PARTITION_MAX:
        raise Bad(f"YDSTART1 image ({len(out)} B) exceeds 192 MiB boot partition ({PARTITION_MAX} B)")

    check = read(out)
    if not check or check["uefi"] != uefi_raw or check.get("android", b"") != (android_kernel or b""):
        raise Bad("YDSTART1 round-trip verification failed")
    return out


def read(image: bytes) -> dict | None:
    """Parse a YDSTART1 boot image and return its component dictionary, or None."""
    try:
        page, kernel, ramdisk, *_ = boot_parts(image)
        raw, tail = gunzip_with_tail(kernel)
    except Bad:
        return None
    if len(raw) < 0x40 + TABLE.size or raw[0x40 : 0x48] != MAGIC:
        return None
    fields = TABLE.unpack_from(raw, 0x40)
    (
        _magic,
        whole,
        uefi_at, uefi_sz,
        macos_at, macos_sz, macos_raw_sz,
        setup_at, setup_sz, setup_raw_sz,
        and_at, and_sz,
        keep_at, keep_sz,
        tfw_at, tfw_sz,
        about_at, about_sz,
        def_sys,
        timeout_ms,
        cmdline_raw,
    ) = fields
    out: dict = {
        "whole": whole,
        "stage": raw[:uefi_at],
        "uefi": raw[uefi_at : uefi_at + uefi_sz],
        "macosBytes": macos_raw_sz,
        "setupBytes": setup_raw_sz,
        "default_system": "android" if def_sys == 1 else "macos",
        "timeout_ms": timeout_ms,
        "cmdline": cmdline_raw.split(b"\0", 1)[0].decode("utf-8", "replace"),
        "page": page,
        "ramdisk": ramdisk,
        "tail": tail,
    }
    for name, at, sz in (
        ("macos", macos_at, macos_sz),
        ("setup", setup_at, setup_sz),
        ("android", and_at, and_sz),
        ("keep", keep_at, keep_sz),
        ("touch_fw", tfw_at, tfw_sz),
        ("about", about_at, about_sz),
    ):
        if sz:
            out[name] = raw[at : at + sz]
    if "keep" in out and "android" in out:
        kept_kernel = boot_parts(gzip.decompress(out["keep"]))[1]
        klen = len(kept_kernel) if not any(kept_kernel[:64]) else len(unpacked_kernel(kept_kernel))
        out["android"] = out["android"][:klen]
    if "about" in out:
        out["about"] = json.loads(out["about"].decode("utf-8"))
    return out


def is_start_image(image: bytes) -> bool:
    return read(image) is not None


def inspect_boot_image(image: bytes) -> dict:
    """Classify boot image as ydstart1, pongfat1, android, or unknown."""
    if len(image) < 4096 or image[:8] != b"ANDROID!":
        return {"kind": "unknown"}
    parts = read(image)
    if parts is not None:
        about = parts.get("about") or {}
        return {
            "kind": "ydstart1",
            "version": about.get("version", "1.2.0"),
            "default_system": parts["default_system"],
            "timeout_s": parts["timeout_ms"] // 1000,
            "layout": about.get("layout", "android-macos" if "android" in parts else "macos"),
            "has_macos": "macos" in parts,
            "has_android": "android" in parts and "keep" in parts,
            "has_setup": "setup" in parts,
            "has_touch_fw": "touch_fw" in parts,
        }
    try:
        _, kernel, ramdisk, *_ = boot_parts(image)
    except Bad:
        return {"kind": "unknown"}
    if ramdisk[:8] == b"PONGFAT1":
        return {
            "kind": "pongfat1",
            "version": "1.1.0",
            "layout": "macos",
            "has_macos": True,
            "has_android": False,
            "has_setup": False,
        }
    try:
        raw_k = unpacked_kernel(kernel)
    except Bad:
        return {"kind": "unknown"}
    if is_linux_arm64_kernel(raw_k):
        return {
            "kind": "android",
            "layout": "android",
            "has_macos": False,
            "has_android": True,
            "has_setup": False,
        }
    return {
        "kind": "uefi_foreign",
        "layout": "unknown",
        "has_macos": False,
        "has_android": False,
        "has_setup": False,
    }


def android_boot(image: bytes) -> bytes:
    """Reconstruct the exact original stock Android boot.img byte-for-byte from a YDSTART1 image."""
    parts = read(image)
    if not parts or "keep" not in parts or "android" not in parts:
        raise Bad("no stock Android boot image stored inside YDSTART1")
    original = bytearray(gzip.decompress(parts["keep"]))
    page, kept_kernel, ramdisk, *_ = boot_parts(bytes(original))
    if not any(kept_kernel[:64]):
        original[len(page) : len(page) + len(kept_kernel)] = parts["android"]
    at = len(page) + up(len(kept_kernel), len(page))
    original[at : at + len(ramdisk)] = parts["ramdisk"]
    return bytes(original)


def set_default_system(image: bytes, system: str, timeout_s: int = 5) -> bytes:
    """Update default_system ('macos' or 'android') and timeout_s cleanly inside a YDSTART1 image."""
    if system not in ("macos", "android"):
        raise Bad(f"unsupported default_system {system!r}")
    parts = read(image)
    if not parts:
        raise Bad("image is not a YDSTART1 boot image")
    if system == "android" and "android" not in parts:
        raise Bad("cannot set default_system='android' when Android payload is absent")
    macos_raw = gzip.decompress(parts["macos"])
    setup_raw = gzip.decompress(parts["setup"]) if "setup" in parts else None
    android_arg = None
    if "keep" in parts and "android" in parts:
        android_arg = {
            "android": parts["android"],
            "ramdisk": parts["ramdisk"],
            "page": parts["page"],
            "keep": parts["keep"],
        }
    return make(
        stage=parts["stage"],
        uefi=parts["uefi"],
        macos_fat=macos_raw,
        android=android_arg,
        setup_fat=setup_raw,
        touch_fw=parts.get("touch_fw"),
        about=parts.get("about"),
        default_system=system,
        timeout_s=timeout_s,
        cmdline=parts.get("cmdline", ""),
        page=parts["page"],
        tail=parts["tail"],
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make")
    m.add_argument("output", type=Path)
    m.add_argument("--stage", type=Path, required=True)
    m.add_argument("--uefi", type=Path, required=True)
    m.add_argument("--macos", type=Path, required=True)
    m.add_argument("--android", type=Path, default=None)
    m.add_argument("--setup", type=Path, default=None)
    m.add_argument("--touch-fw", type=Path, default=None)
    m.add_argument("--default-system", choices=("macos", "android"), default="macos")
    m.add_argument("--timeout", type=int, default=5)
    m.add_argument("--about", type=Path, default=None)

    s = sub.add_parser("show")
    s.add_argument("image", type=Path)

    a = sub.add_parser("android")
    a.add_argument("image", type=Path)
    a.add_argument("output", type=Path)

    d = sub.add_parser("set-default")
    d.add_argument("image", type=Path)
    d.add_argument("system", choices=("macos", "android"))
    d.add_argument("--timeout", type=int, default=5)
    d.add_argument("-o", "--output", type=Path, default=None)

    args = ap.parse_args()
    if args.cmd == "make":
        about = json.loads(args.about.read_text(encoding="utf-8")) if args.about else None
        out = make(
            stage=args.stage.read_bytes(),
            uefi=args.uefi.read_bytes(),
            macos_fat=args.macos.read_bytes(),
            android=args.android.read_bytes() if args.android else None,
            setup_fat=args.setup.read_bytes() if args.setup else None,
            touch_fw=args.touch_fw.read_bytes() if args.touch_fw else None,
            about=about,
            default_system=args.default_system,
            timeout_s=args.timeout,
        )
        args.output.write_bytes(out)
        print(json.dumps(inspect_boot_image(out), indent=2, ensure_ascii=False))
    elif args.cmd == "show":
        print(json.dumps(inspect_boot_image(args.image.read_bytes()), indent=2, ensure_ascii=False))
    elif args.cmd == "android":
        args.output.write_bytes(android_boot(args.image.read_bytes()))
    elif args.cmd == "set-default":
        updated = set_default_system(args.image.read_bytes(), args.system, timeout_s=args.timeout)
        (args.output or args.image).write_bytes(updated)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
