"""A small QR code encoder with no dependencies: byte mode, error correction level M, versions 1 to 14.

The pairing card needs a QR code on the PC and the PC has no QR library guaranteed. A pairing link is about 100 bytes,
which fits easily. encode(text) returns rows of "0"/"1" strings with no quiet zone (the card adds its own margin).
"""
from __future__ import annotations

# Level M: (EC codewords per block, blocks in group 1, data codewords per block in group 1, blocks in group 2, data per block in group 2)
_M = {
    1: (10, 1, 16, 0, 0), 2: (16, 1, 28, 0, 0), 3: (26, 1, 44, 0, 0), 4: (18, 2, 32, 0, 0), 5: (24, 2, 43, 0, 0),
    6: (16, 4, 27, 0, 0), 7: (18, 4, 31, 0, 0), 8: (22, 2, 38, 2, 39), 9: (22, 3, 36, 2, 37), 10: (26, 4, 43, 1, 44),
    11: (30, 1, 50, 4, 51), 12: (22, 6, 36, 2, 37), 13: (22, 8, 37, 1, 38), 14: (24, 4, 40, 5, 41),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50], 11: [6, 30, 54], 12: [6, 32, 58], 13: [6, 34, 62], 14: [6, 26, 46, 66]}

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    g = [1]
    for i in range(degree):
        nxt = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= c
            nxt[j + 1] ^= _mul(c, _EXP[i])
        g = nxt
    return g


def _rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = _rs_generator(degree)
    rem = list(data) + [0] * degree
    for i in range(len(data)):
        c = rem[i]
        if c:
            for j, g in enumerate(gen):
                rem[i + j] ^= _mul(g, c)
    return rem[len(data):]


def _capacity(version: int) -> int:
    _, n1, d1, n2, d2 = _M[version]
    return n1 * d1 + n2 * d2


def _bits(value: int, n: int) -> list[int]:
    return [(value >> (n - 1 - i)) & 1 for i in range(n)]


def _codewords(data: bytes, version: int) -> list[int]:
    cap = _capacity(version)
    bits = _bits(0b0100, 4) + _bits(len(data), 8 if version < 10 else 16)
    for byte in data:
        bits += _bits(byte, 8)
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < cap:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    ecc, n1, d1, n2, d2 = _M[version]
    blocks, pos = [], 0
    for size in [d1] * n1 + [d2] * n2:
        blocks.append(words[pos:pos + size])
        pos += size
    eccs = [_rs_remainder(b, ecc) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                out.append(b[i])
    for i in range(ecc):
        for e in eccs:
            out.append(e[i])
    return out


def _format_bits(mask: int) -> int:
    data = (0b00 << 3) | mask  # level M is 00
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


def _build(version: int, words: list[int], mask: int) -> list[list[int]]:
    n = version * 4 + 17
    m = [[0] * n for _ in range(n)]
    fn = [[False] * n for _ in range(n)]  # function modules

    def put(r, c, v):
        m[r][c] = 1 if v else 0
        fn[r][c] = True

    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):  # finder patterns with their separators
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < n and 0 <= c < n:
                    ring = max(abs(dr - 3), abs(dc - 3))
                    put(r, c, ring in (0, 1, 3) and 0 <= dr <= 6 and 0 <= dc <= 6)
    for i in range(8, n - 8):  # timing
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    pts = _ALIGN[version]
    for r in pts:
        for c in pts:
            if (r < 9 and c < 9) or (r < 9 and c > n - 10) or (r > n - 10 and c < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    fmt = _format_bits(mask)

    def fbit(i):
        return (fmt >> i) & 1
    for i in range(6):
        put(i, 8, fbit(i))
    put(7, 8, fbit(6))
    put(8, 8, fbit(7))
    put(8, 7, fbit(8))
    for i in range(9, 15):
        put(8, 14 - i, fbit(i))
    for i in range(8):
        put(8, n - 1 - i, fbit(i))
    for i in range(8, 15):
        put(n - 15 + i, 8, fbit(i))
    put(n - 8, 8, True)  # the dark module
    if version >= 7:
        vb = _version_bits(version)
        for i in range(18):
            bit = (vb >> i) & 1
            put(i // 3, n - 11 + i % 3, bit)
            put(n - 11 + i % 3, i // 3, bit)
    bits = [b for w in words for b in _bits(w, 8)]
    i = 0
    col = n - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if up else range(n)
        for r in rows:
            for c in (col, col - 1):
                if fn[r][c]:
                    continue
                bit = bits[i] if i < len(bits) else 0
                i += 1
                if _MASKS[mask](r, c):
                    bit ^= 1
                m[r][c] = bit
        up = not up
        col -= 2
    return m


_MASKS = [
    lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]


def _penalty(m: list[list[int]]) -> int:
    n = len(m)
    score = 0
    for grid in (m, [list(col) for col in zip(*m)]):
        for row in grid:
            run, prev = 1, row[0]
            for v in row[1:]:
                if v == prev:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run, prev = 1, v
            score += run - 2 if run >= 5 else 0
            s = "".join(map(str, row))
            score += 40 * (s.count("10111010000") + s.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, m))
    score += 10 * (abs(dark * 20 - n * n * 10) // (n * n))
    return score


def encode(text: str) -> list[str]:
    """Rows of "0"/"1" (1 is dark) for `text`, or ValueError when it is too long for version 14 (about 400 bytes)."""
    data = text.encode("utf-8")
    version = next((v for v in sorted(_M) if _capacity(v) * 8 >= 4 + (8 if v < 10 else 16) + len(data) * 8), None)
    if version is None:
        raise ValueError("text too long for a QR code")
    words = _codewords(data, version)
    best = min((_build(version, words, k) for k in range(8)), key=_penalty)
    return ["".join(map(str, row)) for row in best]
