#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Self-contained pure-Python 3.9+ RFC 8878 Zstandard decompressor.

Supports:
  - Zstandard frame magic (0xFD2FB528) and Skippable frames (0x184D2A50..5F)
  - Raw, RLE, and Compressed blocks (max 128 KiB)
  - Raw, RLE, Compressed, and Treeless literals (direct 4-bit and FSE-compressed Huffman weights,
    1-stream and 4-stream Huffman bitstreams)
  - Predefined, RLE, FSE-compressed, and Repeat sequence tables + repeat-offset state machine
  - Clean termination at end of first Zstandard frame (tolerating trailing FDT/DTB bytes)
  - Strict bounds & max_size ceiling (raises ZstdError on corrupt/truncated streams)
"""
from __future__ import annotations

import shutil
import struct
import subprocess

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
SKIPPABLE_MAGIC_MASK = 0xFFFFFFF0
SKIPPABLE_MAGIC_BASE = 0x184D2A50
DEFAULT_MAX_SIZE = 256 << 20  # 256 MiB safety cap


class ZstdError(ValueError):
    """Raised on invalid, truncated, or oversized Zstandard streams."""


# RFC 8878 Section 3.1.1.3.2.1 — Literal Length & Match Length tables
_LL_BASE = (
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
    16, 18, 20, 22, 24, 28, 32, 40, 48, 64, 128, 256, 512, 1024, 2048, 4096,
    8192, 16384, 32768, 65536,
)
_LL_BITS = (
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    1, 1, 1, 1, 2, 2, 3, 3, 4, 6, 7, 8, 9, 10, 11, 12,
    13, 14, 15, 16,
)
_ML_BASE = (
    3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18,
    19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34,
    35, 37, 39, 41, 43, 47, 51, 59, 67, 83, 99, 131, 259, 515, 1027, 2051,
    4099, 8195, 16387, 32771, 65539,
)
_ML_BITS = (
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    1, 1, 1, 1, 2, 2, 3, 3, 4, 4, 5, 7, 8, 9, 10, 11,
    12, 13, 14, 15, 16,
)

# RFC 8878 Section 3.1.1.3.2.2 — Predefined FSE distributions
_PREDEF_LL_NORM = (
    4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1,
    2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 1, 1, 1, 1, 1,
    -1, -1, -1, -1,
)
_PREDEF_ML_NORM = (
    1, 4, 3, 2, 2, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1,
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -1, -1,
    -1, -1, -1, -1, -1,
)
_PREDEF_OF_NORM = (
    1, 1, 1, 1, 1, 1, 2, 2, 2, 1, 1, 1, 1, 1, 1, 1,
    1, 1, 1, 1, 1, 1, 1, 1, -1, -1, -1, -1, -1,
)


class _ForwardBitReader:
    """LSB-first forward bit reader for FSE table headers."""

    __slots__ = ("buf", "pos", "end", "bit_pos")

    def __init__(self, buf: bytes, pos: int, end: int) -> None:
        self.buf = buf
        self.pos = pos
        self.end = end
        self.bit_pos = pos * 8

    def read_bits(self, n: int) -> int:
        if n == 0:
            return 0
        byte_idx = self.bit_pos >> 3
        bit_off = self.bit_pos & 7
        need_bytes = (bit_off + n + 7) >> 3
        if byte_idx + need_bytes > self.end:
            raise ZstdError("truncated FSE header bitstream")
        val = int.from_bytes(self.buf[byte_idx : byte_idx + need_bytes], "little")
        self.bit_pos += n
        return (val >> bit_off) & ((1 << n) - 1)

    def bytes_consumed(self) -> int:
        return ((self.bit_pos + 7) >> 3) - self.pos


class _BackwardBitReader:
    """MSB-first backward bit reader (RFC 8878 Section 4.1.1 / 4.2.2)."""

    __slots__ = ("val", "bits_left")

    def __init__(self, buf: bytes) -> None:
        if not buf:
            raise ZstdError("empty backward bitstream")
        last = buf[-1]
        if last == 0:
            raise ZstdError("invalid backward bitstream sentinel (0x00)")
        sentinel = last.bit_length() - 1
        self.val = int.from_bytes(buf, "little")
        self.bits_left = (len(buf) - 1) * 8 + sentinel

    def read_bits(self, n: int) -> int:
        if n == 0:
            return 0
        if n > self.bits_left:
            raise ZstdError("backward bitstream underflow")
        self.bits_left -= n
        return (self.val >> self.bits_left) & ((1 << n) - 1)

    def peek_bits_padded(self, n: int) -> int:
        """Peek up to n bits (zero-padded on the right if fewer than n bits remain)."""
        if self.bits_left >= n:
            return (self.val >> (self.bits_left - n)) & ((1 << n) - 1)
        rem = self.bits_left
        if rem <= 0:
            return 0
        return (self.val & ((1 << rem) - 1)) << (n - rem)

    def consume(self, n: int) -> None:
        if n > self.bits_left:
            raise ZstdError("backward bitstream consume underflow")
        self.bits_left -= n


class _FseTable:
    __slots__ = ("acc_log", "sym", "nb_bits", "base")

    def __init__(self, acc_log: int, sym: list[int], nb_bits: list[int], base: list[int]) -> None:
        self.acc_log = acc_log
        self.sym = sym
        self.nb_bits = nb_bits
        self.base = base


def _build_fse_table(norm: list[int] | tuple[int, ...], acc_log: int) -> _FseTable:
    if acc_log == 0:
        # RLE single-symbol FSE table
        return _FseTable(0, [norm[0]], [0], [0])
    size = 1 << acc_log
    mask = size - 1
    step = (size >> 1) + (size >> 3) + 3
    high = size - 1
    sym_table = [0] * size
    sym_next = [0] * len(norm)

    for s, p in enumerate(norm):
        if p == -1:
            sym_table[high] = s
            high -= 1
            sym_next[s] = 1
        elif p > 0:
            sym_next[s] = p

    pos = 0
    for s, p in enumerate(norm):
        if p <= 0:
            continue
        for _ in range(p):
            sym_table[pos] = s
            pos = (pos + step) & mask
            while pos > high:
                pos = (pos + step) & mask

    if pos != 0:
        raise ZstdError("FSE table distribution did not sum to table size")

    nb_bits = [0] * size
    base = [0] * size
    for i in range(size):
        s = sym_table[i]
        next_state = sym_next[s]
        sym_next[s] = next_state + 1
        bits = acc_log - (next_state.bit_length() - 1)
        nb_bits[i] = bits
        base[i] = (next_state << bits) - size
    return _FseTable(acc_log, sym_table, nb_bits, base)


def _read_fse_table(buf: bytes, pos: int, end: int, max_sym: int, max_log: int) -> tuple[_FseTable, int]:
    """Read an FSE distribution header from buf[pos:end] (RFC 8878 Section 4.1.1)."""
    br = _ForwardBitReader(buf, pos, end)
    acc_log = br.read_bits(4) + 5
    if acc_log > max_log:
        raise ZstdError(f"FSE accuracy log {acc_log} exceeds max {max_log}")
    remaining = (1 << acc_log) + 1
    threshold = 1 << acc_log
    bit_count = acc_log + 1
    norm: list[int] = []
    prev_zero = False

    while remaining > 1 and len(norm) <= max_sym:
        if prev_zero:
            zeros = 0
            while True:
                r = br.read_bits(2)
                zeros += r
                if r != 3:
                    break
            if len(norm) + zeros > max_sym + 1:
                raise ZstdError("FSE header zero-run overflow")
            norm.extend([0] * zeros)
            prev_zero = False
            if len(norm) > max_sym:
                break

        max_val = (2 * threshold - 1) - remaining
        # Peek low (bit_count - 1) bits
        small_bits = bit_count - 1
        val = br.read_bits(small_bits)
        if val >= max_val:
            extra = br.read_bits(1)
            val += extra << small_bits
            if val >= threshold:
                val -= max_val
        prob = val - 1
        norm.append(prob)
        if prob == -1:
            remaining -= 1
        else:
            remaining -= prob
            if remaining < 1:
                raise ZstdError("FSE probability sum exceeded table size")
        prev_zero = (prob == 0)
        while remaining < threshold:
            bit_count -= 1
            threshold >>= 1

    if remaining != 1:
        raise ZstdError(f"FSE probability table incomplete (remaining={remaining})")
    return _build_fse_table(norm, acc_log), pos + br.bytes_consumed()


_PREDEF_LL_TABLE = _build_fse_table(_PREDEF_LL_NORM, 6)
_PREDEF_ML_TABLE = _build_fse_table(_PREDEF_ML_NORM, 6)
_PREDEF_OF_TABLE = _build_fse_table(_PREDEF_OF_NORM, 5)


def _build_huffman_table(weights: list[int]) -> tuple[int, list[int], list[int]]:
    """Build canonical Huffman lookup table (max_bits, sym_tbl, len_tbl) per RFC 8878 §4.2.1.2."""
    total = 0
    for w in weights:
        if w > 0:
            total += 1 << (w - 1)
    if total == 0:
        raise ZstdError("empty Huffman weight table")
    max_bits = total.bit_length()
    if max_bits > 11:
        raise ZstdError(f"Huffman max_bits {max_bits} > 11")
    left_over = (1 << max_bits) - total
    if left_over == 0 or (left_over & (left_over - 1)) != 0:
        raise ZstdError("invalid Huffman leftover weight (not power of 2)")
    last_weight = left_over.bit_length()
    all_weights = list(weights) + [last_weight]

    rank_count = [0] * (max_bits + 2)
    for w in all_weights:
        if w > max_bits:
            raise ZstdError("Huffman weight exceeds max_bits")
        rank_count[w] += 1

    rank_idx = [0] * (max_bits + 2)
    cur = 0
    for w in range(1, max_bits + 1):
        rank_idx[w] = cur
        cur += rank_count[w] * (1 << (w - 1))
    if cur != (1 << max_bits):
        raise ZstdError("Huffman table fill mismatch")

    tbl_size = 1 << max_bits
    sym_tbl = [0] * tbl_size
    len_tbl = [0] * tbl_size
    for sym, w in enumerate(all_weights):
        if w == 0:
            continue
        code_len = max_bits + 1 - w
        span = 1 << (w - 1)
        start = rank_idx[w]
        rank_idx[w] = start + span
        for k in range(start, start + span):
            sym_tbl[k] = sym
            len_tbl[k] = code_len
    return max_bits, sym_tbl, len_tbl


def _read_huffman_tree(buf: bytes, pos: int, end: int) -> tuple[tuple[int, list[int], list[int]], int]:
    if pos >= end:
        raise ZstdError("truncated Huffman tree header")
    hdr = buf[pos]
    pos += 1
    weights: list[int] = []
    if hdr >= 128:
        num_w = hdr - 127
        need_b = (num_w + 1) // 2
        if pos + need_b > end:
            raise ZstdError("truncated direct Huffman weights")
        for i in range(num_w):
            b = buf[pos + (i >> 1)]
            weights.append((b >> 4) if (i & 1) == 0 else (b & 0x0F))
        pos += need_b
    else:
        comp_sz = hdr
        if pos + comp_sz > end:
            raise ZstdError("truncated FSE-compressed Huffman weights")
        stream_end = pos + comp_sz
        fse_tbl, data_pos = _read_fse_table(buf, pos, stream_end, 12, 6)
        if data_pos >= stream_end:
            raise ZstdError("missing FSE Huffman weight bitstream")
        br = _BackwardBitReader(buf[data_pos:stream_end])
        st1 = br.read_bits(fse_tbl.acc_log)
        st2 = br.read_bits(fse_tbl.acc_log)
        while True:
            weights.append(fse_tbl.sym[st1])
            nb1 = fse_tbl.nb_bits[st1]
            if br.bits_left < nb1:
                weights.append(fse_tbl.sym[st2])
                break
            st1 = fse_tbl.base[st1] + br.read_bits(nb1)

            weights.append(fse_tbl.sym[st2])
            nb2 = fse_tbl.nb_bits[st2]
            if br.bits_left < nb2:
                weights.append(fse_tbl.sym[st1])
                break
            st2 = fse_tbl.base[st2] + br.read_bits(nb2)
            if len(weights) > 255:
                raise ZstdError("too many Huffman weights")
        pos = stream_end
    return _build_huffman_table(weights), pos


def _decode_huffman_stream(
    stream: bytes, huff: tuple[int, list[int], list[int]], expected: int | None
) -> bytes:
    max_bits, sym_tbl, len_tbl = huff
    br = _BackwardBitReader(stream)
    out = bytearray()
    while br.bits_left > 0:
        idx = br.peek_bits_padded(max_bits)
        clen = len_tbl[idx]
        if clen == 0 or clen > br.bits_left:
            raise ZstdError("corrupt Huffman bitstream")
        br.consume(clen)
        out.append(sym_tbl[idx])
        if expected is not None and len(out) > expected:
            raise ZstdError("Huffman stream exceeded regenerated size")
    if expected is not None and len(out) != expected:
        raise ZstdError(f"Huffman stream size mismatch ({len(out)} != {expected})")
    return bytes(out)


def _decode_literals(
    buf: bytes, pos: int, end: int, prev_huff: tuple[int, list[int], list[int]] | None
) -> tuple[bytes, int, tuple[int, list[int], list[int]] | None]:
    if pos >= end:
        raise ZstdError("truncated literals header")
    b0 = buf[pos]
    ltype = b0 & 3
    sfmt = (b0 >> 2) & 3

    if ltype in (0, 1):  # Raw or RLE
        if sfmt in (0, 2):
            regen = b0 >> 3
            pos += 1
        elif sfmt == 1:
            if pos + 2 > end:
                raise ZstdError("truncated 2-byte literals header")
            regen = (b0 >> 4) | (buf[pos + 1] << 4)
            pos += 2
        else:
            if pos + 3 > end:
                raise ZstdError("truncated 3-byte literals header")
            regen = (b0 >> 4) | (buf[pos + 1] << 4) | (buf[pos + 2] << 12)
            pos += 3
        if ltype == 0:
            if pos + regen > end:
                raise ZstdError("truncated raw literals")
            return buf[pos : pos + regen], pos + regen, prev_huff
        if pos >= end:
            raise ZstdError("truncated RLE literal byte")
        return bytes([buf[pos]]) * regen, pos + 1, prev_huff

    # Compressed (2) or Treeless (3)
    if sfmt in (0, 1):
        if pos + 3 > end:
            raise ZstdError("truncated 3-byte compressed literals header")
        v = buf[pos] | (buf[pos + 1] << 8) | (buf[pos + 2] << 16)
        regen = (v >> 4) & 0x3FF
        comp = (v >> 14) & 0x3FF
        streams = 1 if sfmt == 0 else 4
        pos += 3
    elif sfmt == 2:
        if pos + 4 > end:
            raise ZstdError("truncated 4-byte compressed literals header")
        v = int.from_bytes(buf[pos : pos + 4], "little")
        regen = (v >> 4) & 0x3FFF
        comp = (v >> 18) & 0x3FFF
        streams = 4
        pos += 4
    else:
        if pos + 5 > end:
            raise ZstdError("truncated 5-byte compressed literals header")
        v = int.from_bytes(buf[pos : pos + 5], "little")
        regen = (v >> 4) & 0x3FFFF
        comp = (v >> 22) & 0x3FFFF
        streams = 4
        pos += 5

    lit_end = pos + comp
    if lit_end > end:
        raise ZstdError("truncated compressed literals payload")

    if ltype == 2:
        huff, pos = _read_huffman_tree(buf, pos, lit_end)
    else:
        if prev_huff is None:
            raise ZstdError("treeless literals without previous Huffman tree")
        huff = prev_huff

    if streams == 1:
        lits = _decode_huffman_stream(buf[pos:lit_end], huff, regen)
    else:
        if pos + 6 > lit_end:
            raise ZstdError("truncated 4-stream Huffman jump table")
        s1, s2, s3 = struct.unpack_from("<HHH", buf, pos)
        pos += 6
        if pos + s1 + s2 + s3 > lit_end:
            raise ZstdError("4-stream Huffman jump table out of bounds")
        s4 = lit_end - (pos + s1 + s2 + s3)
        q = (regen + 3) // 4
        parts = [
            (buf[pos : pos + s1], q),
            (buf[pos + s1 : pos + s1 + s2], q),
            (buf[pos + s1 + s2 : pos + s1 + s2 + s3], q),
            (buf[pos + s1 + s2 + s3 : pos + s1 + s2 + s3 + s4], regen - 3 * q),
        ]
        if parts[3][1] < 0:
            raise ZstdError("invalid 4-stream regenerated size")
        lits = b"".join(_decode_huffman_stream(chunk, huff, exp) for chunk, exp in parts)
    return lits, lit_end, huff


def _load_seq_table(
    mode: int,
    buf: bytes,
    pos: int,
    end: int,
    predef: _FseTable,
    prev: _FseTable | None,
    max_sym: int,
    max_log: int,
) -> tuple[_FseTable, int]:
    if mode == 0:
        return predef, pos
    if mode == 1:
        if pos >= end:
            raise ZstdError("truncated RLE sequence symbol")
        sym = buf[pos]
        if sym > max_sym:
            raise ZstdError(f"RLE sequence symbol {sym} > {max_sym}")
        return _build_fse_table([sym], 0), pos + 1
    if mode == 2:
        return _read_fse_table(buf, pos, end, max_sym, max_log)
    if prev is None:
        raise ZstdError("repeat sequence table mode without previous table")
    return prev, pos


def decompress_pure(data: bytes, max_size: int = DEFAULT_MAX_SIZE) -> bytes:
    """Decompress the first Zstandard frame in `data` using pure Python (zero C/CLI deps).

    Skips leading skippable frames and stops cleanly at the end of the first Zstandard frame
    (tolerating trailing DTB/FDT bytes after Linux kernels).
    """
    n = len(data)
    pos = 0
    while pos + 4 <= n:
        magic_le = struct.unpack_from("<I", data, pos)[0]
        if (magic_le & SKIPPABLE_MAGIC_MASK) == SKIPPABLE_MAGIC_BASE:
            if pos + 8 > n:
                raise ZstdError("truncated skippable frame header")
            skip_sz = struct.unpack_from("<I", data, pos + 4)[0]
            pos += 8 + skip_sz
            if pos > n:
                raise ZstdError("truncated skippable frame payload")
            continue
        break

    if pos + 5 > n or data[pos : pos + 4] != ZSTD_MAGIC:
        raise ZstdError("not a Zstandard frame")
    pos += 4

    fhd = data[pos]
    pos += 1
    fcs_flag = fhd >> 6
    single_seg = (fhd >> 5) & 1
    if (fhd >> 3) & 1:
        raise ZstdError("reserved bit set in Zstandard frame header")
    has_checksum = (fhd >> 2) & 1
    dict_id_flag = fhd & 3

    window_size = 0
    if not single_seg:
        if pos >= n:
            raise ZstdError("truncated window descriptor")
        wd = data[pos]
        pos += 1
        exp = wd >> 3
        mant = wd & 7
        wbase = 1 << (10 + exp)
        window_size = wbase + (wbase >> 3) * mant

    dict_bytes = (0, 1, 2, 4)[dict_id_flag]
    if pos + dict_bytes > n:
        raise ZstdError("truncated dictionary ID")
    if dict_bytes:
        dict_id = int.from_bytes(data[pos : pos + dict_bytes], "little")
        if dict_id != 0:
            raise ZstdError("Zstandard dictionary frames are not supported")
        pos += dict_bytes

    fcs: int | None = None
    if fcs_flag == 0:
        if single_seg:
            if pos + 1 > n:
                raise ZstdError("truncated 1-byte FCS")
            fcs = data[pos]
            pos += 1
    elif fcs_flag == 1:
        if pos + 2 > n:
            raise ZstdError("truncated 2-byte FCS")
        fcs = struct.unpack_from("<H", data, pos)[0] + 256
        pos += 2
    elif fcs_flag == 2:
        if pos + 4 > n:
            raise ZstdError("truncated 4-byte FCS")
        fcs = struct.unpack_from("<I", data, pos)[0]
        pos += 4
    else:
        if pos + 8 > n:
            raise ZstdError("truncated 8-byte FCS")
        fcs = struct.unpack_from("<Q", data, pos)[0]
        pos += 8

    if fcs is not None and fcs > max_size:
        raise ZstdError(f"Zstandard FCS {fcs} exceeds max_size {max_size}")
    if single_seg:
        window_size = fcs if fcs is not None else 0

    out = bytearray()
    rep = [1, 4, 8]
    prev_huff: tuple[int, list[int], list[int]] | None = None
    prev_ll: _FseTable | None = None
    prev_of: _FseTable | None = None
    prev_ml: _FseTable | None = None

    while True:
        if pos + 3 > n:
            raise ZstdError("truncated block header")
        bhdr = data[pos] | (data[pos + 1] << 8) | (data[pos + 2] << 16)
        pos += 3
        last_block = bhdr & 1
        btype = (bhdr >> 1) & 3
        bsize = bhdr >> 3

        if btype == 0:  # Raw block
            if pos + bsize > n:
                raise ZstdError("truncated raw block")
            if len(out) + bsize > max_size:
                raise ZstdError("Zstandard output exceeds max_size")
            out.extend(data[pos : pos + bsize])
            pos += bsize
        elif btype == 1:  # RLE block
            if pos >= n:
                raise ZstdError("truncated RLE block")
            if len(out) + bsize > max_size:
                raise ZstdError("Zstandard output exceeds max_size")
            out.extend(bytes([data[pos]]) * bsize)
            pos += 1
        elif btype == 2:  # Compressed block
            if bsize > 131072 or pos + bsize > n:
                raise ZstdError("truncated or oversized compressed block")
            bend = pos + bsize
            lits, spos, prev_huff = _decode_literals(data, pos, bend, prev_huff)
            if spos >= bend:
                raise ZstdError("truncated sequences header")
            b0 = data[spos]
            spos += 1
            if b0 == 0:
                num_seq = 0
            elif b0 < 128:
                num_seq = b0
            elif b0 < 255:
                if spos >= bend:
                    raise ZstdError("truncated 2-byte sequence count")
                num_seq = ((b0 - 128) << 8) + data[spos]
                spos += 1
            else:
                if spos + 2 > bend:
                    raise ZstdError("truncated 3-byte sequence count")
                num_seq = data[spos] + (data[spos + 1] << 8) + 0x7F00
                spos += 2

            if num_seq == 0:
                if len(out) + len(lits) > max_size:
                    raise ZstdError("Zstandard output exceeds max_size")
                out.extend(lits)
            else:
                if spos >= bend:
                    raise ZstdError("missing sequence compression modes byte")
                modes = data[spos]
                spos += 1
                if modes & 3:
                    raise ZstdError("reserved bits set in sequence compression modes")
                ll_tbl, spos = _load_seq_table((modes >> 6) & 3, data, spos, bend, _PREDEF_LL_TABLE, prev_ll, 35, 9)
                of_tbl, spos = _load_seq_table((modes >> 4) & 3, data, spos, bend, _PREDEF_OF_TABLE, prev_of, 31, 8)
                ml_tbl, spos = _load_seq_table((modes >> 2) & 3, data, spos, bend, _PREDEF_ML_TABLE, prev_ml, 52, 9)
                prev_ll, prev_of, prev_ml = ll_tbl, of_tbl, ml_tbl

                if spos >= bend:
                    raise ZstdError("missing sequence bitstream")
                br = _BackwardBitReader(data[spos:bend])
                ll_st = br.read_bits(ll_tbl.acc_log)
                of_st = br.read_bits(of_tbl.acc_log)
                ml_st = br.read_bits(ml_tbl.acc_log)

                lit_pos = 0
                lit_len_total = len(lits)
                for seq_idx in range(num_seq):
                    ll_code = ll_tbl.sym[ll_st]
                    of_code = of_tbl.sym[of_st]
                    ml_code = ml_tbl.sym[ml_st]
                    if ll_code >= len(_LL_BASE) or ml_code >= len(_ML_BASE) or of_code > 31:
                        raise ZstdError("sequence symbol out of range")

                    # RFC 8878 §3.1.1.4: extra bits order is OF, ML, LL
                    of_val = (1 << of_code) + br.read_bits(of_code)
                    ml = _ML_BASE[ml_code] + br.read_bits(_ML_BITS[ml_code])
                    ll = _LL_BASE[ll_code] + br.read_bits(_LL_BITS[ll_code])

                    if lit_pos + ll > lit_len_total:
                        raise ZstdError("sequence literal length exceeds literals buffer")
                    if len(out) + ll + ml > max_size:
                        raise ZstdError("Zstandard output exceeds max_size")
                    if ll:
                        out.extend(lits[lit_pos : lit_pos + ll])
                        lit_pos += ll

                    # RFC 8878 §3.1.1.5: repeat offset resolution
                    if of_val > 3:
                        offset = of_val - 3
                        rep[2] = rep[1]
                        rep[1] = rep[0]
                        rep[0] = offset
                    else:
                        idx = (of_val - 1) if ll > 0 else of_val
                        if idx == 0:
                            offset = rep[0]
                        elif idx == 1:
                            offset = rep[1]
                            rep[1] = rep[0]
                            rep[0] = offset
                        elif idx == 2:
                            offset = rep[2]
                            rep[2] = rep[1]
                            rep[1] = rep[0]
                            rep[0] = offset
                        else:
                            offset = rep[0] - 1
                            if offset == 0:
                                raise ZstdError("invalid repeat offset 0")
                            rep[2] = rep[1]
                            rep[1] = rep[0]
                            rep[0] = offset

                    if offset <= 0 or offset > len(out):
                        raise ZstdError(f"invalid match offset {offset} at output len {len(out)}")
                    start = len(out) - offset
                    if offset >= ml:
                        out.extend(out[start : start + ml])
                    else:
                        # Overlapping copy (repeat chunk)
                        for k in range(ml):
                            out.append(out[start + k])

                    if seq_idx + 1 < num_seq:
                        # RFC 8878 §3.1.1.4: state update order is LL, ML, OF
                        ll_st = ll_tbl.base[ll_st] + br.read_bits(ll_tbl.nb_bits[ll_st])
                        ml_st = ml_tbl.base[ml_st] + br.read_bits(ml_tbl.nb_bits[ml_st])
                        of_st = of_tbl.base[of_st] + br.read_bits(of_tbl.nb_bits[of_st])

                if lit_pos < lit_len_total:
                    rem = lit_len_total - lit_pos
                    if len(out) + rem > max_size:
                        raise ZstdError("Zstandard output exceeds max_size")
                    out.extend(lits[lit_pos:])
            pos = bend
        else:
            raise ZstdError("reserved Zstandard block type 3")

        if last_block:
            break

    if has_checksum:
        if pos + 4 > n:
            raise ZstdError("truncated Zstandard content checksum")
        pos += 4

    if fcs is not None and len(out) != fcs:
        raise ZstdError(f"Zstandard output length {len(out)} != declared FCS {fcs}")
    return bytes(out)


def decompress(data: bytes, max_size: int = DEFAULT_MAX_SIZE, *, allow_cli: bool = True) -> bytes:
    """Decompress a Zstandard frame; uses zstd CLI fast-path if available, else pure-Python."""
    if allow_cli:
        zstd_bin = shutil.which("zstd")
        if zstd_bin:
            proc = subprocess.run(
                [zstd_bin, "-dcq", "--no-check"],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if proc.returncode == 0 and len(proc.stdout) <= max_size:
                return proc.stdout
    return decompress_pure(data, max_size=max_size)
