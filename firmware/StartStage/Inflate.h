// SPDX-License-Identifier: BSD-2-Clause-Patent
// Freestanding RFC 1951/1952 gzip inflate + IEEE 802.3 CRC32 (matches PongBootMemoryDxe.c).
// Zero heap allocation; all state resides in caller-provided struct inf.
#ifndef YUDI_INFLATE_H
#define YUDI_INFLATE_H

enum { INF_FAST = 10 };

struct inf_code {
  unsigned short fast[1 << INF_FAST];
  unsigned short count[16];
  unsigned short symbol[288];
};

struct inf {
  const unsigned char *in, *end;
  unsigned char *out, *start, *limit;
  unsigned long long bits;
  unsigned have, bad;
  struct inf_code literals, distances;
  unsigned crc[256];
};

static inline void inf_init_crc(unsigned crc[256]) {
  for (unsigned i = 0; i < 256; ++i) {
    unsigned c = i;
    for (unsigned k = 0; k < 8; ++k) c = (c & 1u) ? ((c >> 1) ^ 0xedb88320u) : (c >> 1);
    crc[i] = c;
  }
}

static inline unsigned inf_crc32(const unsigned char *data, unsigned long long len) {
  unsigned table[256];
  inf_init_crc(table);
  unsigned c = ~0u;
  for (unsigned long long i = 0; i < len; ++i) c = table[(c ^ data[i]) & 0xffu] ^ (c >> 8);
  return ~c;
}

static inline void inf_need(struct inf *s, unsigned n) {
  while (s->have < n) {
    if (s->in < s->end) s->bits |= (unsigned long long)*s->in++ << s->have;
    else if (++s->bad > 16) return;
    s->have += 8;
  }
}

static inline unsigned inf_take(struct inf *s, unsigned n) {
  inf_need(s, n);
  const unsigned value = (unsigned)(s->bits & ((1ull << n) - 1u));
  s->bits >>= n;
  s->have -= n;
  return value;
}

static inline unsigned inf_reversed(unsigned code, unsigned length) {
  unsigned value = 0;
  for (; length; --length, code >>= 1) value = (value << 1) | (code & 1u);
  return value;
}

static inline void inf_build(struct inf_code *code, const unsigned char *lengths, unsigned symbols) {
  unsigned short at[16], next = 0, first[16];
  for (unsigned i = 0; i < 16; ++i) code->count[i] = 0;
  for (unsigned i = 0; i < symbols; ++i) ++code->count[lengths[i]];
  code->count[0] = 0;
  at[0] = 0;
  first[0] = 0;
  for (unsigned i = 1; i < 16; ++i) {
    at[i] = (unsigned short)(at[i - 1] + code->count[i - 1]);
    next = (unsigned short)((next + code->count[i - 1]) << 1);
    first[i] = next;
  }
  for (unsigned i = 0; i < (1u << INF_FAST); ++i) code->fast[i] = 0;
  for (unsigned i = 0; i < symbols; ++i) {
    const unsigned length = lengths[i];
    if (!length) continue;
    code->symbol[at[length]++] = (unsigned short)i;
    const unsigned value = first[length]++;
    if (length <= INF_FAST && value < (1u << length)) {
      for (unsigned j = inf_reversed(value, length); j < (1u << INF_FAST); j += (1u << length)) {
        code->fast[j] = (unsigned short)((length << 12) | i);
      }
    }
  }
}

static inline unsigned inf_symbol(struct inf *s, const struct inf_code *code) {
  inf_need(s, 15);
  const unsigned fast = code->fast[s->bits & ((1u << INF_FAST) - 1u)];
  if (fast) {
    s->bits >>= fast >> 12;
    s->have -= fast >> 12;
    return fast & 0xfffu;
  }
  int value = 0, first = 0, index = 0;
  for (unsigned length = 1; length < 16; ++length) {
    value |= (int)((s->bits >> (length - 1)) & 1u);
    const int count = code->count[length];
    if (value - count < first) {
      s->bits >>= length;
      s->have -= length;
      return code->symbol[index + (value - first)];
    }
    index += count;
    first = (first + count) << 1;
    value <<= 1;
  }
  s->bad = 99;
  return 256;
}

static inline int inf_blocks(struct inf *s) {
  static const unsigned short base[29] = {
    3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258
  };
  static const unsigned char more[29] = {
    0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0
  };
  static const unsigned short far[30] = {
    1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,4097,6145,8193,12289,16385,24577
  };
  static const unsigned char order[19] = {
    16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15
  };
  unsigned char lengths[320];
  for (unsigned last = 0; !last;) {
    last = inf_take(s, 1);
    const unsigned kind = inf_take(s, 2);
    if (s->bad > 16) return 0;
    if (kind == 0) {
      s->bits >>= s->have & 7u;
      s->have -= s->have & 7u;
      unsigned length = inf_take(s, 16);
      if ((inf_take(s, 16) ^ 0xffffu) != length || s->bad || length > (unsigned long long)(s->limit - s->out)) return 0;
      for (; length; --length) *s->out++ = (unsigned char)inf_take(s, 8);
      if (s->bad) return 0;
      continue;
    }
    if (kind == 3) return 0;
    unsigned literals = 288, distances = 30;
    if (kind == 1) {
      for (unsigned i = 0; i < 288; ++i) lengths[i] = i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8;
      for (unsigned i = 0; i < 30; ++i) lengths[288 + i] = 5;
    } else {
      literals = inf_take(s, 5) + 257;
      distances = inf_take(s, 5) + 1;
      const unsigned given = inf_take(s, 4) + 4;
      if (literals > 286 || distances > 30) return 0;
      for (unsigned i = 0; i < 19; ++i) lengths[order[i]] = i < given ? (unsigned char)inf_take(s, 3) : 0;
      inf_build(&s->literals, lengths, 19);
      for (unsigned i = 0; i < literals + distances;) {
        const unsigned symbol = inf_symbol(s, &s->literals);
        if (s->bad) return 0;
        if (symbol < 16) { lengths[i++] = (unsigned char)symbol; continue; }
        unsigned char value = 0;
        if (symbol == 16) { if (!i) return 0; value = lengths[i - 1]; }
        unsigned count = symbol == 16 ? 3 + inf_take(s, 2) : symbol == 17 ? 3 + inf_take(s, 3) : 11 + inf_take(s, 7);
        if (i + count > literals + distances) return 0;
        while (count--) lengths[i++] = value;
      }
    }
    inf_build(&s->literals, lengths, literals);
    inf_build(&s->distances, lengths + literals, distances);
    for (;;) {
      unsigned symbol = inf_symbol(s, &s->literals);
      if (s->bad > 16) return 0;
      if (symbol < 256) {
        if (s->out == s->limit) return 0;
        *s->out++ = (unsigned char)symbol;
        continue;
      }
      if (symbol == 256) break;
      if (symbol > 285) return 0;
      unsigned length = base[symbol - 257] + inf_take(s, more[symbol - 257]);
      symbol = inf_symbol(s, &s->distances);
      if (symbol > 29) return 0;
      const unsigned long long distance = far[symbol] + inf_take(s, symbol < 4 ? 0 : symbol / 2 - 1);
      if (distance > (unsigned long long)(s->out - s->start) || length > (unsigned long long)(s->limit - s->out)) return 0;
      for (const unsigned char *from = s->out - distance; length; --length) *s->out++ = *from++;
    }
  }
  return 1;
}

// Inflates a gzip member into out[0..room-1], checking CRC32 and ISIZE. Returns unpacked bytes, or 0 on error.
static inline unsigned long long inf_gunzip(struct inf *s, const unsigned char *in, unsigned long long bytes,
                                            unsigned char *out, unsigned long long room) {
  if (bytes < 18 || in[0] != 0x1f || in[1] != 0x8b || in[2] != 8) return 0;
  const unsigned char flg = in[3];
  if (flg & 0xe0u) return 0;
  unsigned long long pos = 10;
  if (flg & 0x04u) {
    if (pos + 2 > bytes) return 0;
    const unsigned xlen = (unsigned)in[pos] | ((unsigned)in[pos + 1] << 8);
    pos += 2 + xlen;
  }
  if (flg & 0x08u) { while (pos < bytes && in[pos]) ++pos; ++pos; }
  if (flg & 0x10u) { while (pos < bytes && in[pos]) ++pos; ++pos; }
  if (flg & 0x02u) pos += 2;
  if (pos + 8 > bytes) return 0;

  s->in = in + pos;
  s->end = in + bytes;
  s->out = s->start = out;
  s->limit = out + room;
  s->bits = 0;
  s->have = 0;
  s->bad = 0;
  if (!inf_blocks(s)) return 0;
  s->bits >>= s->have & 7u;
  s->have -= s->have & 7u;
  unsigned crc = inf_take(s, 16);
  crc |= inf_take(s, 16) << 16;
  unsigned length = inf_take(s, 16);
  length |= inf_take(s, 16) << 16;
  if (s->bad || length != (unsigned)(s->out - s->start)) return 0;
  inf_init_crc(s->crc);
  unsigned c = ~0u;
  for (const unsigned char *p = s->start; p < s->out; ++p) c = s->crc[(c ^ *p) & 0xffu] ^ (c >> 8);
  return (~c == crc) ? (unsigned long long)(s->out - s->start) : 0;
}

#endif
