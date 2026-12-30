#!/usr/bin/env python3
"""Per-tablet macOS identity helpers for Xiaomi Pad 6 Max 14 (yudi).

Format follows the public 27.3 identity contract used by sibling ports:
10-character serial, 17-character MLB, 6-byte locally administered Wi-Fi MAC
as ROM, and a CRC-checked NVV3 NVRAM bank. Values are generated locally and
are not registered with Apple. This module does not attest hardware or
contact Apple servers.
"""
from __future__ import annotations

import struct
import uuid
import zlib

SERIAL_ALPHABET = "0123456789ABCDEFGHJKLMNPQRSTUVWXYZ"
SERIAL_LEN = 10
MLB_LEN = 17
NVV3_SIGNATURE = 0x4E565633
NVV3_VERSION = 1
NVV3_STORE_HDR = 24
NVV3_VAR_HDR = 36
NVV3_VAR_DATA = 0x55AA
NVV3_VAR_ADDED = 0x7F
NVV3_BANK_SIZE = 0x10000
NVV3_SYSTEM_SIZE = 0x4000
EFI_GLOBAL_GUID = uuid.UUID("4D1EDE05-38C7-4A6A-9CC6-4BCCA8B38C14")


def wifi_mac_from_chip_id(chip: bytes) -> bytes:
    """Same FNV-1a locally administered unicast MAC as FairPlayIdentity.h."""
    if len(chip) < 8:
        raise ValueError("unique-chip-id must be at least 8 bytes")
    h = 0xCBF29CE484222325
    for i in range(8):
        h ^= chip[i]
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    mac = bytearray((h >> (i * 8)) & 0xFF for i in range(6))
    mac[0] = (mac[0] & 0xFE) | 0x02
    return bytes(mac)


def serial_from_entropy(raw: bytes) -> str:
    if len(raw) < SERIAL_LEN:
        raise ValueError("serial entropy too short")
    alphabet = SERIAL_ALPHABET
    return "".join(alphabet[b % len(alphabet)] for b in raw[:SERIAL_LEN])


def mlb_from_entropy(raw: bytes) -> str:
    if len(raw) < MLB_LEN:
        raise ValueError("MLB entropy too short")
    alphabet = SERIAL_ALPHABET
    return "".join(alphabet[b % len(alphabet)] for b in raw[:MLB_LEN])


def pad_serial(serial: str) -> bytes:
    token = serial.encode("ascii")
    if len(token) != SERIAL_LEN:
        raise ValueError("serial must be 10 characters")
    return token + b"\x00" * (32 - SERIAL_LEN)


def pad_mlb(mlb: str) -> bytes:
    token = mlb.encode("ascii")
    if len(token) != MLB_LEN:
        raise ValueError("MLB must be 17 characters")
    return token + b"\x00" * (32 - MLB_LEN)


def _crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def nvv3_build(mlb: str, rom: bytes) -> bytes:
    """64 KiB NVV3 bank with MLB then ROM under the EFI global GUID."""
    if len(mlb) != MLB_LEN or len(rom) != 6:
        raise ValueError("NVV3 identity requires 17-char MLB and 6-byte ROM")
    buf = bytearray(b"\xff" * NVV3_BANK_SIZE)
    struct.pack_into(
        "<IIIBBBBII",
        buf,
        0,
        NVV3_SIGNATURE,
        NVV3_BANK_SIZE,
        1,
        0,
        0,
        NVV3_VERSION,
        0,
        NVV3_SYSTEM_SIZE,
        NVV3_BANK_SIZE - NVV3_SYSTEM_SIZE,
    )
    off = NVV3_STORE_HDR
    for name, value in (("MLB", mlb.encode("ascii")), ("ROM", bytes(rom))):
        name_bytes = name.encode("utf-8") + b"\x00"
        struct.pack_into(
            "<HBBIII16sI",
            buf,
            off,
            NVV3_VAR_DATA,
            NVV3_VAR_ADDED,
            0,
            0,
            len(name_bytes),
            len(value),
            EFI_GLOBAL_GUID.bytes,
            _crc32(value),
        )
        start = off + NVV3_VAR_HDR
        buf[start : start + len(name_bytes)] = name_bytes
        buf[start + len(name_bytes) : start + len(name_bytes) + len(value)] = value
        off = start + len(name_bytes) + len(value)
    return bytes(buf)


def nvv3_names(bank: bytes) -> list[str]:
    if len(bank) != NVV3_BANK_SIZE:
        raise ValueError("NVV3 bank size mismatch")
    sig, size, _gen, _st, _fl, version, _res, system_cap, common = struct.unpack_from(
        "<IIIBBBBII", bank, 0
    )
    if sig != NVV3_SIGNATURE or version != NVV3_VERSION or size != len(bank):
        raise ValueError("NVV3 header mismatch")
    if system_cap + common != size:
        raise ValueError("NVV3 capacity mismatch")
    names: list[str] = []
    off = NVV3_STORE_HDR
    while off < size and bank[off] != 0xFF:
        _sid, state, _a, _b, nsz, dsz, _guid, crc = struct.unpack_from("<HBBIII16sI", bank, off)
        if state != NVV3_VAR_ADDED:
            raise ValueError("NVV3 variable state mismatch")
        start = off + NVV3_VAR_HDR
        name = bank[start : start + nsz].split(b"\x00", 1)[0].decode("ascii")
        value = bank[start + nsz : start + nsz + dsz]
        if _crc32(value) != crc:
            raise ValueError(f"NVV3 CRC mismatch for {name}")
        names.append(name)
        off = start + nsz + dsz
    return names
