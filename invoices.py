"""GST invoices by voice: "Invoice Sharma Traders 12 units at 450, 18% GST" becomes a numbered PDF with a UPI QR.

Everything is local: customers, items and invoices live in SQLite (~/.config/nimbus/invoices.db), the seller's own
details in invoice.json beside it (chmod 600), and the PDF and QR are drawn here with no third-party package, so it
works offline on Linux and Windows. Money is kept as integer paise; tax is worked out per line with half-up rounding.

The `invoices` table is also what the payment chaser reads: see overdue() and mark_paid().
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import sys
import urllib.parse
from decimal import ROUND_HALF_UP, Decimal

HOME = os.path.expanduser("~")
if sys.platform.startswith("win"):
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

STATES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh",
    "23": "Madhya Pradesh", "24": "Gujarat", "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra",
    "29": "Karnataka", "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
}
GST_SLABS = (0, 0.25, 3, 5, 12, 18, 28)


# ================================================================ money and tax

def paise(x) -> int:
    """Rupees (str/int/Decimal) to whole paise, half up."""
    return int((Decimal(str(x)) * 100).quantize(Decimal(1), ROUND_HALF_UP))


def _q(d: Decimal) -> int:
    return int(d.quantize(Decimal(1), ROUND_HALF_UP))


def inr(p: int) -> str:
    """Indian digit grouping: 637200 paise -> '6,372.00'."""
    sign = "-" if p < 0 else ""
    r, f = divmod(abs(p), 100)
    s = str(r)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return f"{sign}{s}.{f:02d}"


_ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen "
         "Seventeen Eighteen Nineteen").split()
_TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_100(n: int) -> str:
    return _ONES[n] if n < 20 else _TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")


def _below_1000(n: int) -> str:
    out = []
    if n >= 100:
        out.append(_ONES[n // 100] + " Hundred")
        n %= 100
    if n:
        out.append(_below_100(n))
    return " ".join(out)


def words(p: int) -> str:
    """637200 -> 'Rupees Six Thousand Three Hundred Seventy Two Only' (lakh/crore system)."""
    rupees, ps = divmod(abs(p), 100)
    if rupees == 0:
        parts = ["Zero"]
    else:
        parts = []
        for unit, name in ((10**7, "Crore"), (10**5, "Lakh"), (1000, "Thousand")):
            if rupees >= unit:
                parts.append(_below_100(rupees // unit) + " " + name)
                rupees %= unit
        if rupees:
            parts.append(_below_1000(rupees))
    s = "Rupees " + " ".join(parts)
    if ps:
        s += " and " + _below_100(ps) + " Paise"
    return s + " Only"


def compute(lines: list[dict], seller_state: str, supply_state: str) -> dict:
    """Tax maths. lines: {desc, hsn, qty, rate (rupees), gst (percent)}. Intra-state splits GST into equal CGST and
    SGST; inter-state charges IGST. Each line is rounded to paise on its own; the total is rounded to a whole rupee
    and the difference shown as round-off."""
    inter = seller_state != supply_state
    out, taxable, cgst, sgst, igst = [], 0, 0, 0, 0
    for ln in lines:
        qty, rate, gst = Decimal(str(ln["qty"])), Decimal(str(ln["rate"])), Decimal(str(ln.get("gst", 0)))
        if qty <= 0 or rate < 0 or gst < 0:
            raise ValueError("quantity must be above zero and rate and GST cannot be negative")
        base = _q(qty * rate * 100)
        if inter:
            c = s = 0
            i = _q(Decimal(base) * gst / 100)
        else:
            c = s = _q(Decimal(base) * gst / 200)
            i = 0
        taxable, cgst, sgst, igst = taxable + base, cgst + c, sgst + s, igst + i
        out.append({**ln, "qty": str(qty.normalize() if qty == qty.to_integral() else qty), "taxable": base,
                    "cgst": c, "sgst": s, "igst": i, "amount": base + c + s + i})
    raw = taxable + cgst + sgst + igst
    total = _q(Decimal(raw) / 100) * 100
    return {"lines": out, "inter": inter, "taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": igst,
            "tax": cgst + sgst + igst, "round_off": total - raw, "total": total}


# ================================================================ GSTIN

_GSTIN_RX = re.compile(r"^(\d{2})[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        v = _CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return _CHARS[(36 - total % 36) % 36]


def valid_gstin(g: str) -> bool:
    g = (g or "").strip().upper()
    return bool(_GSTIN_RX.match(g)) and g[:2] in STATES and gstin_check_char(g[:14]) == g[14]


def state_of(gstin: str) -> str:
    return gstin[:2] if gstin else ""


# ================================================================ UPI

def upi_uri(vpa: str, name: str, amount_paise: int, note: str) -> str:
    q = urllib.parse.quote
    return (f"upi://pay?pa={q(vpa, safe='@.-_')}&pn={q(name, safe='')}&am={amount_paise // 100}.{amount_paise % 100:02d}"
            f"&cu=INR&tn={q(note, safe='-_.')}")


# ================================================================ QR code (byte mode, error correction M, versions 1-10)

# version: (total codewords, EC codewords per block, [(blocks, data codewords per block), ...])
_QR_M = {1: (26, 10, [(1, 16)]), 2: (44, 16, [(1, 28)]), 3: (70, 26, [(1, 44)]), 4: (100, 18, [(2, 32)]),
         5: (134, 24, [(2, 43)]), 6: (172, 16, [(4, 27)]), 7: (196, 18, [(4, 31)]), 8: (242, 22, [(2, 38), (2, 39)]),
         9: (292, 22, [(3, 36), (2, 37)]), 10: (346, 26, [(4, 43), (1, 44), ])}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
             9: [6, 26, 46], 10: [6, 28, 50]}
_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i], _LOG[_x] = _x, _i
    _x <<= 1
    if _x & 256:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _rs(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, c in enumerate(gen):
            nxt[j] ^= c
            if c:
                nxt[j + 1] ^= _EXP[_LOG[c] + i]
        gen = nxt
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for j in range(n):
                if gen[j + 1]:
                    rem[j] ^= _EXP[_LOG[gen[j + 1]] + _LOG[f]]
    return rem


def _bch(value: int, gen: int, bits: int) -> int:
    v = value << bits
    glen = gen.bit_length()
    while v.bit_length() >= glen:
        v ^= gen << (v.bit_length() - glen)
    return (value << bits) | v


def qr_matrix(text: str) -> list[list[bool]]:
    """Dark modules of a QR code for text (UTF-8). Raises ValueError when it won't fit in version 10."""
    raw = text.encode("utf-8")
    ver = next((v for v in range(1, 11)
                if 4 + (8 if v < 10 else 16) + 8 * len(raw) <= 8 * sum(b * d for b, d in _QR_M[v][2])), None)
    if ver is None:
        raise ValueError("text too long for the QR code")
    total, ecn, groups = _QR_M[ver]
    cap = sum(b * d for b, d in groups)
    bits = "0100" + format(len(raw), "08b" if ver < 10 else "016b") + "".join(format(b, "08b") for b in raw)
    bits += "0" * min(4, cap * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    while len(data) < cap:
        data.append(pad[(len(data) - len(bits) // 8) % 2])
    blocks, pos = [], 0
    for nb, dl in groups:
        for _ in range(nb):
            blocks.append(data[pos:pos + dl])
            pos += dl
    ecs = [_rs(b, ecn) for b in blocks]
    stream = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    stream += [e[i] for i in range(ecn) for e in ecs]
    assert len(stream) == total
    n = 17 + 4 * ver
    m = [[False] * n for _ in range(n)]
    fn = [[False] * n for _ in range(n)]

    def put(r, c, v):
        m[r][c], fn[r][c] = v, True

    def finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < n and 0 <= c < n:
                    inside = 0 <= dr <= 6 and 0 <= dc <= 6
                    put(r, c, inside and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)))

    finder(0, 0), finder(0, n - 7), finder(n - 7, 0)
    for i in range(8, n - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    ap = _QR_ALIGN[ver]
    for r in ap:
        for c in ap:
            if (r, c) in ((6, 6), (6, ap[-1]), (ap[-1], 6)) and len(ap) > 1:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    put(n - 8, 8, True)  # dark module
    for i in range(9):  # reserve format areas
        for r, c in ((8, i), (i, 8)) + (((8, n - 1 - i), (n - 1 - i, 8)) if i < 8 else ()):
            if not fn[r][c]:
                put(r, c, False)
    if ver >= 7:
        vi = _bch(ver, 0x1F25, 12)
        for i in range(18):
            bit = bool(vi >> i & 1)
            put(i // 3, n - 11 + i % 3, bit)
            put(n - 11 + i % 3, i // 3, bit)
    seq = [(stream[i // 8] >> (7 - i % 8)) & 1 for i in range(len(stream) * 8)]
    cells, idx, up = [], 0, True
    for col in [c - 1 if c <= 6 else c for c in range(n - 1, 0, -2)]:  # column 6 is the timing pattern: skip it
        for r in (range(n - 1, -1, -1) if up else range(n)):
            for c in (col, col - 1):
                if not fn[r][c]:
                    cells.append((r, c))
        up = not up
    masks = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
             lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
             lambda r, c: r * c % 2 + r * c % 3 == 0, lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
             lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0]
    best = None
    for mk in range(8):
        g = [row[:] for row in m]
        for i, (r, c) in enumerate(cells):
            bit = seq[i] if i < len(seq) else 0
            g[r][c] = bool(bit) ^ masks[mk](r, c)
        fmt = _bch((0b00 << 3) | mk, 0x537, 10) ^ 0x5412
        for i in range(15):
            bit = bool(fmt >> i & 1)
            r1, c1 = (i, 8) if i < 6 else (i + 1, 8) if i < 8 else (8, 14 - i + 1) if i < 9 else (8, 14 - i)
            g[r1][c1] = bit
            r2, c2 = (8, n - 1 - i) if i < 8 else (n - 15 + i, 8)
            g[r2][c2] = bit
        g[n - 8][8] = True
        pen = _penalty(g)
        if best is None or pen < best[0]:
            best = (pen, g)
    return best[1]


def _penalty(g: list[list[bool]]) -> int:
    n, pen = len(g), 0
    for grid in (g, [list(col) for col in zip(*g)]):
        for row in grid:
            run = 1
            for i in range(1, n):
                if row[i] == row[i - 1]:
                    run += 1
                else:
                    pen += run - 2 if run >= 5 else 0
                    run = 1
            pen += run - 2 if run >= 5 else 0
            s = "".join("1" if v else "0" for v in row)
            pen += 40 * (s.count("10111010000") + s.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            if g[r][c] == g[r + 1][c] == g[r][c + 1] == g[r + 1][c + 1]:
                pen += 3
    dark = sum(map(sum, g))
    return pen + 10 * int(abs(dark * 100 / (n * n) - 50) / 5)


# ================================================================ PDF (A4, standard fonts, no dependencies)

_HELV = {32: 278, 33: 278, 34: 355, 35: 556, 36: 556, 37: 889, 38: 667, 39: 191, 40: 333, 41: 333, 42: 389, 43: 584,
         44: 278, 45: 333, 46: 278, 47: 278, 58: 278, 59: 278, 60: 584, 61: 584, 62: 584, 63: 556, 64: 1015,
         91: 278, 92: 278, 93: 278, 94: 469, 95: 556, 96: 333, 123: 334, 124: 260, 125: 334, 126: 584}
for _c in range(48, 58):
    _HELV[_c] = 556
for _c, _w in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722,
                                                   778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611)):
    _HELV[ord(_c)] = _w
for _c, _w in zip("abcdefghijklmnopqrstuvwxyz", (556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556,
                                                   556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500)):
    _HELV[ord(_c)] = _w


def text_width(s: str, size: float, bold: bool = False) -> float:
    return sum(_HELV.get(ord(ch), 556) for ch in s) * size / 1000 * (1.06 if bold else 1)


def _esc(s: str) -> bytes:
    b = s.encode("cp1252", "replace")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class Page:
    def __init__(self) -> None:
        self.ops: list[bytes] = []

    def text(self, x, y, s, size=9, bold=False, align="l", color=(0, 0, 0)):
        w = text_width(s, size, bold)
        x = x - w if align == "r" else x - w / 2 if align == "c" else x
        self.ops.append(b"BT %.3f %.3f %.3f rg /F%d %.1f Tf %.2f %.2f Td (" % (*color, 2 if bold else 1, size, x, y)
                        + _esc(s) + b") Tj ET")

    def rect(self, x, y, w, h, fill=None, stroke=None, lw=0.5):
        op = b"%.3f w " % lw
        if fill:
            op += b"%.3f %.3f %.3f rg " % fill
        if stroke:
            op += b"%.3f %.3f %.3f RG " % stroke
        op += b"%.2f %.2f %.2f %.2f re %s" % (x, y, w, h, b"B" if fill and stroke else b"f" if fill else b"S")
        self.ops.append(op)

    def line(self, x1, y1, x2, y2, lw=0.5, color=(0.6, 0.6, 0.6)):
        self.ops.append(b"%.3f w %.3f %.3f %.3f RG %.2f %.2f m %.2f %.2f l S" % (lw, *color, x1, y1, x2, y2))

    def qr(self, x, y, size, text, quiet=4):
        g = qr_matrix(text)
        n = len(g)
        cell = size / (n + 2 * quiet)
        self.rect(x, y, size, size, fill=(1, 1, 1))
        parts = [b"0 0 0 rg"]
        for r in range(n):
            c = 0
            while c < n:  # merge horizontal runs into one rectangle
                if g[r][c]:
                    c0 = c
                    while c < n and g[r][c]:
                        c += 1
                    parts.append(b"%.3f %.3f %.3f %.3f re f" % (x + (quiet + c0) * cell, y + size - (quiet + r + 1) * cell,
                                                              (c - c0) * cell, cell))
                else:
                    c += 1
        self.ops.append(b" ".join(parts))


def pdf_bytes(pages: list[Page], title: str = "Invoice") -> bytes:
    objs: list[bytes] = []
    n = len(pages)
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{5 + 2 * i} 0 R" for i in range(n))
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    for i, pg in enumerate(pages):
        body = b"\n".join(pg.ops)
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R "
                    b"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>" % (6 + 2 * i))
        objs.append(b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    info = b"<< /Title (" + _esc(title) + b") /Producer (Nimbus) >>"
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    return bytes(out)


# ================================================================ storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, gstin TEXT DEFAULT '', state_code TEXT DEFAULT '',
  address TEXT DEFAULT '', phone TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, hsn TEXT DEFAULT '', rate_paise INTEGER DEFAULT 0,
  gst REAL DEFAULT 18, unit TEXT DEFAULT 'Nos');
CREATE TABLE IF NOT EXISTS counters(fy TEXT PRIMARY KEY, last INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE, fy TEXT NOT NULL, seq INTEGER NOT NULL,
  customer TEXT NOT NULL, customer_phone TEXT DEFAULT '', customer_gstin TEXT DEFAULT '',
  issue_date TEXT NOT NULL, due_date TEXT NOT NULL, taxable_paise INTEGER, tax_paise INTEGER, total_paise INTEGER NOT NULL,
  paid_paise INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'unpaid', pdf_path TEXT DEFAULT '',
  lines_json TEXT DEFAULT '[]', UNIQUE(fy, seq));
"""


def db_path() -> str:
    return os.path.join(CONFIG_DIR, "invoices.db")


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)  # explicit BEGIN/COMMIT below
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return con


def financial_year(d: dt.date) -> str:
    y = d.year if d.month >= 4 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def fy_label(fy: str) -> str:
    return f"20{fy[:2]}-{fy[2:]}"


SELLER_TEMPLATE = {"name": "", "gstin": "", "address": "", "phone": "", "upi_id": "", "bank": "",
                   "due_days": 15, "output_dir": "", "terms": "Payment due within the days stated. Subject to local jurisdiction."}


def seller_path() -> str:
    return os.path.join(CONFIG_DIR, "invoice.json")


def load_seller(path: str | None = None) -> dict:
    path = path or seller_path()
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(SELLER_TEMPLATE, f, indent=2)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        raise ValueError(f"Fill in your business details in {path} first (name, GSTIN, UPI id)")
    with open(path, encoding="utf-8") as f:
        s = {**SELLER_TEMPLATE, **json.load(f)}
    s["gstin"] = s["gstin"].strip().upper()
    if not s["name"].strip():
        raise ValueError(f"Your business name is empty in {path}")
    if s["gstin"] and not valid_gstin(s["gstin"]):
        raise ValueError(f"Your GSTIN in {path} is not valid")
    return s


def upsert_customer(con, name: str, gstin: str = "", state_code: str = "", address: str = "", phone: str = "") -> dict:
    gstin = gstin.strip().upper()
    if gstin and not valid_gstin(gstin):
        raise ValueError(f"{gstin} is not a valid GSTIN")
    if gstin:
        state_code = gstin[:2]
    if state_code and state_code not in STATES:
        raise ValueError(f"{state_code} is not a state code")
    row = con.execute("SELECT * FROM customers WHERE name=?", (name,)).fetchone()
    if row:
        vals = {k: (v or row[k]) for k, v in dict(gstin=gstin, state_code=state_code, address=address, phone=phone).items()}
        con.execute("UPDATE customers SET gstin=?,state_code=?,address=?,phone=? WHERE id=?",
                    (vals["gstin"], vals["state_code"], vals["address"], vals["phone"], row["id"]))
    else:
        con.execute("INSERT INTO customers(name,gstin,state_code,address,phone) VALUES(?,?,?,?,?)",
                    (name, gstin, state_code, address, phone))
    return dict(con.execute("SELECT * FROM customers WHERE name=?", (name,)).fetchone())


def find_customer(con, name: str) -> dict | None:
    row = con.execute("SELECT * FROM customers WHERE name=?", (name,)).fetchone()
    if not row:  # "Sharma" finds "Sharma Traders" when it is the only match
        rows = con.execute("SELECT * FROM customers WHERE name LIKE ?", (f"%{name}%",)).fetchall()
        row = rows[0] if len(rows) == 1 else None
    return dict(row) if row else None


# ================================================================ the spoken request

_NUM = r"\d[\d,]*(?:\.\d+)?"
_ITEM_RX = re.compile(
    rf"(?P<qty>{_NUM})\s*(?P<unit>units?|pcs|pieces?|nos|kgs?|kg|litres?|ltrs?|boxes|box|hours?|hrs?|days?|sets?)?\s*"
    rf"(?:of\s+(?P<desc>[A-Za-z][\w &/.\-]*?)\s+)?(?:at|@|for|each at)\s*(?:rs\.?|rupees|inr|₹)?\s*(?P<rate>{_NUM})(?!\s*%)", re.I)


def parse_request(text: str) -> dict | None:
    """'Invoice Sharma Traders 12 units at 450, 18% GST' -> customer, items, gst. None when it isn't an invoice request."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!"))
    m = re.match(r"^(?:(?:create|make|generate|raise|new|send)\s+)?(?:a\s+|an\s+)?(?:gst\s+|tax\s+)?invoice\s+(?:for\s+|to\s+)?(.+)$", t, re.I)
    if not m:
        return None
    rest = m.group(1)
    gst = None
    g = re.search(rf"(?:,?\s*(?:with\s+)?({_NUM})\s*(?:%|percent|per cent)\s*(?:gst|tax)?|,?\s*gst\s*(?:at\s*|of\s*)?({_NUM})\s*(?:%|percent)?)\s*$", rest, re.I)
    if g:
        gst = float((g.group(1) or g.group(2)).replace(",", ""))
        rest = rest[:g.start()]
    gstin = None
    gm = re.search(r"\bgstin\s+([0-9A-Za-z]{15})\b", rest, re.I)
    if gm:
        gstin = gm.group(1).upper()
        rest = rest[:gm.start()] + rest[gm.end():]
    hsn = None
    hm = re.search(r"\b(?:hsn|sac)\s*(?:code\s*)?(\d{4,8})\b", rest, re.I)
    if hm:
        hsn = hm.group(1)
        rest = rest[:hm.start()] + rest[hm.end():]
    first = _ITEM_RX.search(rest)
    if not first:
        return None
    customer = rest[:first.start()].strip(" ,")
    customer = re.sub(r"\s+(?:for|of)$", "", customer, flags=re.I).strip()
    if not customer:
        return None
    items = []
    for im in _ITEM_RX.finditer(rest, first.start()):
        desc = (im.group("desc") or "").strip()
        items.append({"qty": im.group("qty").replace(",", ""), "rate": im.group("rate").replace(",", ""),
                      "desc": desc, "unit": (im.group("unit") or "").lower()})
    return {"customer": customer, "items": items, "gst": gst, "gstin": gstin, "hsn": hsn}


# ================================================================ making the invoice

def _lines_from_request(con, req: dict) -> list[dict]:
    lines = []
    for it in req["items"]:
        cat = None
        if it["desc"]:
            r = con.execute("SELECT * FROM items WHERE name=?", (it["desc"],)).fetchone()
            cat = dict(r) if r else None
        gst = req["gst"] if req["gst"] is not None else (cat["gst"] if cat else 18.0)
        lines.append({"desc": it["desc"] or (cat and cat["name"]) or "Goods / services", "hsn": req["hsn"] or (cat["hsn"] if cat else ""),
                      "qty": it["qty"], "unit": it["unit"], "rate": it["rate"], "gst": gst})
    return lines


def _fmt_gst(g) -> str:
    return f"{Decimal(str(g)).normalize():f}"


def render(inv: dict, seller: dict, cust: dict, calc: dict, upi: str) -> bytes:
    pages, pg = [], Page()
    ink, grey, line = (0.1, 0.1, 0.12), (0.4, 0.4, 0.45), (0.8, 0.8, 0.82)
    L, R = 40, 555
    pg.rect(0, 800, 595, 42, fill=(0.12, 0.13, 0.17))
    pg.text(L, 815, "TAX INVOICE", 15, True, color=(1, 1, 1))
    pg.text(R, 815, inv["number"], 11, True, "r", color=(1, 1, 1))
    y = 780
    pg.text(L, y, seller["name"], 12, True, color=ink)
    for ln in [x for x in (seller["address"], f"GSTIN: {seller['gstin']}" if seller["gstin"] else "",
                           f"Phone: {seller['phone']}" if seller["phone"] else "") if x]:
        y -= 13
        pg.text(L, y, ln[:80], 9, color=grey)
    pg.text(R, 780, f"Date: {inv['issue_date']}", 9, False, "r", ink)
    pg.text(R, 767, f"Due: {inv['due_date']}", 9, False, "r", ink)
    pos = cust["state_code"] or ""
    y = min(y, 740) - 22
    pg.text(L, y, "BILL TO", 8, True, color=grey)
    pg.text(L, y - 13, cust["name"], 11, True, color=ink)
    sub = y - 13
    for ln in [x for x in (cust.get("address", ""), f"GSTIN: {cust['gstin']}" if cust.get("gstin") else "") if x]:
        sub -= 12
        pg.text(L, sub, ln[:80], 9, color=grey)
    pg.text(R, y, "PLACE OF SUPPLY", 8, True, "r", grey)
    pg.text(R, y - 13, f"{STATES.get(inv['supply_state'], '')} ({inv['supply_state']})", 9, False, "r", ink)
    pg.text(R, y - 25, "Inter-state (IGST)" if calc["inter"] else "Intra-state (CGST + SGST)", 8, False, "r", grey)
    y = min(sub, y - 30) - 22
    cols = [("#", 40, "l"), ("Description", 62, "l"), ("HSN/SAC", 250, "l"), ("Qty", 318, "r"), ("Rate", 372, "r"),
            ("Taxable", 432, "r"), ("GST %", 466, "r"), ("Amount", R, "r")]

    def header(page, yy):
        page.rect(L, yy - 4, R - L, 16, fill=(0.93, 0.93, 0.95))
        for name, x, al in cols:
            page.text(x, yy, name, 8, True, al, ink)
        return yy - 18

    y = header(pg, y)
    for i, ln in enumerate(calc["lines"], 1):
        if y < 120:
            pages.append(pg)
            pg = Page()
            y = header(pg, 800)
        pg.text(40, y, str(i), 9, color=ink)
        pg.text(62, y, ln["desc"][:42], 9, color=ink)
        pg.text(250, y, ln["hsn"] or "-", 9, color=ink)
        pg.text(318, y, f"{ln['qty']} {ln.get('unit', '')}".strip()[:10], 9, False, "r", ink)
        pg.text(372, y, inr(paise(ln["rate"])), 9, False, "r", ink)
        pg.text(432, y, inr(ln["taxable"]), 9, False, "r", ink)
        pg.text(466, y, _fmt_gst(ln["gst"]), 9, False, "r", ink)
        pg.text(R, y, inr(ln["amount"]), 9, False, "r", ink)
        y -= 6
        pg.line(L, y, R, y, 0.4, line)
        y -= 12
    if y < 250:
        pages.append(pg)
        pg = Page()
        y = 780
    y -= 6
    rows = [("Taxable value", calc["taxable"])]
    if calc["inter"]:
        rows.append(("IGST", calc["igst"]))
    else:
        rows += [("CGST", calc["cgst"]), ("SGST", calc["sgst"])]
    if calc["round_off"]:
        rows.append(("Round off", calc["round_off"]))
    for label, v in rows:
        pg.text(430, y, label, 9, False, "r", grey)
        pg.text(R, y, inr(v), 9, False, "r", ink)
        y -= 14
    pg.line(380, y + 8, R, y + 8, 0.8, ink)
    pg.text(430, y - 6, "TOTAL (Rs.)", 11, True, "r", ink)
    pg.text(R, y - 6, inr(calc["total"]), 11, True, "r", ink)
    pg.text(L, y - 6, words(calc["total"])[:70], 9, True, color=ink)
    y -= 40
    qy = y - 110
    if upi:
        pg.qr(L, qy, 110, upi)
        pg.text(L + 120, qy + 85, "Scan to pay by UPI", 10, True, color=ink)
        pg.text(L + 120, qy + 70, f"Amount Rs. {inr(calc['total'])}", 9, color=grey)
        pg.text(L + 120, qy + 57, f"Pay to: {seller['upi_id']}", 9, color=grey)
        pg.text(L + 120, qy + 44, f"Ref: {inv['number']}", 9, color=grey)
    if seller["bank"]:
        pg.text(R, qy + 85, "Bank details", 9, True, "r", ink)
        for k, ln in enumerate(str(seller["bank"]).split("\n")[:4]):
            pg.text(R, qy + 71 - 12 * k, ln[:50], 9, False, "r", grey)
    pg.text(L, 50, seller["terms"][:110], 8, color=grey)
    pg.text(L, 38, "This is a computer generated invoice.", 8, color=grey)
    pages.append(pg)
    return pdf_bytes(pages, inv["number"])


def default_output_dir(seller: dict) -> str:
    return os.path.expanduser(seller.get("output_dir") or os.path.join(HOME, "Documents", "Invoices"))


def create_invoice(request: str | dict, today: dt.date | None = None, con=None, seller: dict | None = None,
                   out_dir: str | None = None) -> dict:
    """Voice (or parsed) request to a saved invoice and PDF. The invoice number is taken, the PDF written and the row
    saved in one transaction, so a failure anywhere leaves no gap in the numbering."""
    req = parse_request(request) if isinstance(request, str) else request
    if not req:
        raise ValueError("I need a customer, a quantity and a price, like: invoice Sharma Traders 12 units at 450, 18% GST")
    today = today or dt.date.today()
    con = con or connect()
    seller = seller or load_seller()
    out_dir = out_dir or default_output_dir(seller)
    os.makedirs(out_dir, exist_ok=True)
    cust = find_customer(con, req["customer"]) or {"name": req["customer"], "gstin": "", "state_code": "", "address": "", "phone": ""}
    if req.get("gstin"):
        cust = upsert_customer(con, cust["name"], gstin=req["gstin"])
    supply = cust["state_code"] or state_of(cust["gstin"]) or state_of(seller["gstin"]) or ""
    seller_state = state_of(seller["gstin"]) or supply
    if not seller_state:
        raise ValueError("Add your GSTIN to invoice.json so I know your state")
    calc = compute(_lines_from_request(con, req), seller_state, supply or seller_state)
    fy = financial_year(today)
    path = None
    con.execute("BEGIN IMMEDIATE")
    try:
        row = con.execute("SELECT last FROM counters WHERE fy=?", (fy,)).fetchone()
        seq = (row["last"] if row else 0) + 1
        con.execute("INSERT OR REPLACE INTO counters(fy,last) VALUES(?,?)", (fy, seq))
        number = f"INV-{fy}-{seq:04d}"
        due = today + dt.timedelta(days=int(seller.get("due_days") or 15))
        inv = {"number": number, "issue_date": today.strftime("%d %b %Y"), "due_date": due.strftime("%d %b %Y"),
               "supply_state": supply or seller_state}
        upi = upi_uri(seller["upi_id"], seller["name"], calc["total"], number) if seller.get("upi_id") else ""
        pdf = render(inv, seller, cust, calc, upi)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", cust["name"]).strip("-")[:40] or "customer"
        path = os.path.join(out_dir, f"{number}-{slug}.pdf")
        with open(path, "wb") as f:
            f.write(pdf)
        con.execute("INSERT INTO invoices(number,fy,seq,customer,customer_phone,customer_gstin,issue_date,due_date,"
                    "taxable_paise,tax_paise,total_paise,pdf_path,lines_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (number, fy, seq, cust["name"], cust.get("phone", ""), cust.get("gstin", ""), today.isoformat(),
                     due.isoformat(), calc["taxable"], calc["tax"], calc["total"], path, json.dumps(calc["lines"])))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        if path and os.path.exists(path):
            os.remove(path)
        raise
    return {"number": number, "path": path, "total_paise": calc["total"], "calc": calc, "customer": cust["name"],
            "upi": upi, "due": due.isoformat()}


# ================================================================ for the payment chaser

def overdue(con=None, today: dt.date | None = None) -> list[dict]:
    con = con or connect()
    today = today or dt.date.today()
    rows = con.execute("SELECT * FROM invoices WHERE status!='paid' AND due_date<? ORDER BY due_date", (today.isoformat(),))
    return [dict(r, balance_paise=r["total_paise"] - r["paid_paise"]) for r in rows]


def mark_paid(number: str, amount_paise: int | None = None, con=None) -> dict:
    con = con or connect()
    row = con.execute("SELECT * FROM invoices WHERE number=?", (number,)).fetchone()
    if not row:
        raise ValueError(f"No invoice {number}")
    paid = min(row["total_paise"], row["paid_paise"] + (row["total_paise"] - row["paid_paise"] if amount_paise is None else amount_paise))
    status = "paid" if paid >= row["total_paise"] else "partial"
    con.execute("UPDATE invoices SET paid_paise=?, status=? WHERE number=?", (paid, status, number))
    return {"number": number, "paid_paise": paid, "status": status}
