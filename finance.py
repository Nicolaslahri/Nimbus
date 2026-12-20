"""Local statement importer and "ask your money".

Imports bank/card statements (CSV, OFX/QFX, QIF, text-based PDF) into a SQLite file in the Nimbus config folder
and answers spending questions from SQL. Read-only: it never moves money, never gives advice.

Privacy: everything stays on this PC. A model is only used to phrase an answer (or to write a read-only SELECT
for a question the rules do not understand), it defaults to a local/private-network model, and every answer
carries `sent`, the exact text that was (or would be) sent, so the card can show it. A model on the internet is
used only when config.json -> finance.provider names it on purpose.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

EXTS = (".csv", ".ofx", ".qfx", ".qif", ".pdf", ".txt")
SYMBOL = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}
_lock = threading.Lock()


def db_path() -> str:
    return os.environ.get("NIMBUS_FINANCE_DB") or os.path.join(CONFIG_DIR, "finance.db")


def settings() -> dict:
    try:
        with open(os.path.join(CONFIG_DIR, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    return cfg


def fcfg(cfg: dict | None = None) -> dict:
    return (cfg if cfg is not None else settings()).get("finance") or {}


# ================================================================ storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS txns(
  id INTEGER PRIMARY KEY, hash TEXT UNIQUE, account TEXT, date TEXT, amount_cents INTEGER,
  currency TEXT, description TEXT, category TEXT, source TEXT, imported_at TEXT);
CREATE INDEX IF NOT EXISTS txns_date ON txns(date);
CREATE TABLE IF NOT EXISTS imports(
  id INTEGER PRIMARY KEY, file TEXT, sha TEXT UNIQUE, account TEXT, rows INTEGER, new_rows INTEGER, at TEXT);
"""


def connect(path: str | None = None, readonly: bool = False) -> sqlite3.Connection:
    path = path or db_path()
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.execute("PRAGMA query_only=ON")
    else:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fresh = not os.path.exists(path)
        con = sqlite3.connect(path)
        con.executescript(SCHEMA)
        if fresh and not WIN:
            try:
                os.chmod(path, 0o600)  # bank data: readable by you only
            except OSError:
                pass
    con.row_factory = sqlite3.Row
    return con


# ================================================================ categories

CATEGORIES = {
    "food": ["swiggy", "zomato", "restaurant", "cafe", "coffee", "starbucks", "mcdonald", "kfc", "domino", "pizza",
             "burger", "bakery", "dining", "eatery", "dhaba", "biryani", "food", "chai", "uber eats", "doordash"],
    "groceries": ["bigbasket", "blinkit", "zepto", "grocery", "supermarket", "dmart", "d-mart", "instamart",
                  "reliance fresh", "more retail", "walmart", "tesco", "kroger", "whole foods", "vegetable"],
    "transport": ["uber", "ola", "rapido", "metro", "irctc", "railway", "petrol", "fuel", "diesel", "indian oil",
                  "hpcl", "bpcl", "shell", "fastag", "parking", "toll", "lyft", "taxi", "cab"],
    "shopping": ["amazon", "flipkart", "myntra", "ajio", "meesho", "nykaa", "ikea", "mall", "store", "shop", "ebay"],
    "bills": ["electricity", "bescom", "airtel", "jio", "vodafone", "vi ", "broadband", "recharge", "gas bill",
              "water bill", "insurance", "lic ", "rent", "emi", "loan", "tax", "postpaid", "act fibernet", "utility"],
    "entertainment": ["netflix", "spotify", "hotstar", "prime video", "youtube", "bookmyshow", "cinema", "pvr",
                      "inox", "steam", "playstation", "xbox", "disney", "movie", "apple music"],
    "health": ["pharmacy", "apollo", "medplus", "hospital", "clinic", "doctor", "diagnostic", "pharmeasy", "1mg",
               "dental", "gym", "cult.fit", "lab"],
    "travel": ["makemytrip", "goibibo", "airline", "indigo", "air india", "vistara", "hotel", "oyo", "booking.com",
               "airbnb", "cleartrip", "flight", "expedia"],
    "income": ["salary", "payroll", "interest credit", "dividend", "refund", "cashback", "reversal"],
    "transfer": ["upi", "neft", "imps", "rtgs", "atm", "cash withdrawal", "transfer", "self"],
}
# words people say -> category
ALIAS = {"eating": "food", "eating out": "food", "restaurants": "food", "dining": "food", "meals": "food",
         "grocery": "groceries", "bill": "bills", "utilities": "bills", "transportation": "transport",
         "commute": "transport", "taxi": "transport", "cabs": "transport", "fuel": "transport", "petrol": "transport",
         "subscriptions": "entertainment", "movies": "entertainment", "streaming": "entertainment",
         "medical": "health", "medicine": "health", "doctor": "health", "shopping": "shopping", "travel": "travel",
         "trips": "travel", "transfers": "transfer"}


def categorize(desc: str, amount_cents: int = -1) -> str:
    d = " " + desc.lower() + " "
    order = ["income", "groceries", "food", "transport", "shopping", "bills", "entertainment", "health", "travel",
             "transfer"]
    for cat in order:
        if cat == "income" and amount_cents < 0:
            continue
        if any(k in d for k in CATEGORIES[cat]):
            return cat
    return "income" if amount_cents > 0 else "other"


# ================================================================ parsing helpers

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}


def parse_amount(s: str) -> int | None:
    """'1,23,456.78' -> 12345678; '(250.00)' and '250.00 Dr' -> negative; None when it is not a number."""
    s = str(s or "").strip()
    if not s or s in ("-", "--"):
        return None
    neg = s.startswith("(") and s.endswith(")") or bool(re.search(r"(?:\bdr\b|\bdb\b)\.?$", s, re.I))
    s2 = re.sub(r"(?i)\b(?:dr|cr|db)\b\.?", "", s)
    s2 = re.sub(r"[^\d.,\-+]", "", s2)
    if s2.startswith("-"):
        neg = True
    s2 = s2.lstrip("+-")
    if "," in s2 and "." in s2 and s2.rfind(",") > s2.rfind("."):  # 1.234,56 (European)
        s2 = s2.replace(".", "").replace(",", ".")
    else:
        s2 = s2.replace(",", "")
    if s2.count(".") > 1 or not re.fullmatch(r"\d*\.?\d+|\d+\.", s2 or "x"):
        return None
    cents = int((float(s2) * 100).__round__())
    return -cents if neg else cents


def _dparts(s: str) -> tuple | None:
    s = s.strip().strip("'\"")
    s = re.split(r"[ T]\d{1,2}:\d{2}", s)[0].strip()
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return ("ymd", int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{8})(?:\d{0,6})?(?:\[.*\])?", s)
    if m and len(s) >= 8 and s[:4] in [str(y) for y in range(1990, 2100)]:
        return ("ymd", int(s[:4]), int(s[4:6]), int(s[6:8]))
    m = re.fullmatch(r"(\d{1,2})[-/. ]([A-Za-z]{3})[A-Za-z]*[-/. ,]+(\d{2,4})", s)
    if m and m[2].lower() in MONTHS:
        y = int(m[3])
        return ("dmy", int(m[1]), MONTHS[m[2].lower()], y + 2000 if y < 100 else y)
    m = re.fullmatch(r"([A-Za-z]{3})[A-Za-z]*\.? (\d{1,2}),? (\d{4})", s)
    if m and m[1].lower() in MONTHS:
        return ("dmy", int(m[2]), MONTHS[m[1].lower()], int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})['\-/.](\d{2,4})", s)
    if m:
        y = int(m[3])
        return ("ab", int(m[1]), int(m[2]), y + 2000 if y < 100 else y)
    return None


def detect_dayfirst(samples: list[str], default: bool = True) -> bool:
    for s in samples:
        p = _dparts(s)
        if p and p[0] == "ab":
            if p[1] > 12:
                return True
            if p[2] > 12:
                return False
    return default


def parse_date(s: str, dayfirst: bool = True) -> str | None:
    p = _dparts(s or "")
    if not p:
        return None
    kind, a, b, c = p
    try:
        if kind == "ymd":
            d = dt.date(a, b, c)
        elif kind == "dmy":
            d = dt.date(c, b, a)
        else:
            d = dt.date(c, b, a) if dayfirst else dt.date(c, a, b)
    except ValueError:
        return None
    return d.isoformat()


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


# ================================================================ format readers -> [{date, amount_cents, description}]

def read_text(path: str) -> str:
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    return raw.decode("latin-1")


HDR = {
    "date": re.compile(r"^(?:txn|transaction|posting|posted|trans)?\.?\s*date$|^date$|^tran date$|^booking date$", re.I),
    "valuedate": re.compile(r"value\s*d", re.I),
    "desc": re.compile(r"narration|description|details|particulars|memo|payee|remarks|merchant|reference|name", re.I),
    "debit": re.compile(r"withdraw|debit|\bdr\b|paid out|money out|spent", re.I),
    "credit": re.compile(r"deposit|credit|\bcr\b|paid in|money in|received", re.I),
    "amount": re.compile(r"^(?:txn |transaction )?amount|^amt|^value$", re.I),
    "type": re.compile(r"^(?:txn |transaction )?type$|dr\s*/\s*cr|cr\s*/\s*dr|debit/credit", re.I),
    "balance": re.compile(r"balance|closing", re.I),
}


def map_header(row: list[str]) -> dict | None:
    cols: dict[str, int] = {}
    for i, h in enumerate(row):
        h = h.strip()
        if not h:
            continue
        for key in ("date", "debit", "credit", "amount", "type", "balance", "desc", "valuedate"):
            if key not in cols and HDR[key].search(h):
                if key == "desc" and re.search(r"ref|chq|cheque", h, re.I) and "desc" in cols:
                    continue
                cols[key] = i
                break
    if "date" in cols and ("amount" in cols or "debit" in cols or "credit" in cols):
        return cols
    return None


def read_csv(text: str, flip: bool = False, dayfirst: bool | None = None) -> list[dict]:
    lines = text.splitlines()
    sample = "\n".join(lines[:40])
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delim = ";" if sample.count(";") > sample.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    hdr_i, cols = None, None
    for i, r in enumerate(rows[:40]):
        cols = map_header(r)
        if cols:
            hdr_i = i
            break
    if cols is None:  # no header: guess columns from what the cells look like
        body = [r for r in rows if len(r) >= 2]
        if not body:
            return []
        width = max(len(r) for r in body)
        di = next((j for j in range(width) if sum(bool(parse_date(r[j]) if j < len(r) else 0) for r in body[:10]) >= max(1, len(body[:10]) // 2)), None)
        if di is None:
            return []
        nums = [j for j in range(width) if j != di and sum(parse_amount(r[j] if j < len(r) else "") is not None for r in body[:10]) >= max(1, len(body[:10]) // 2)]
        txt = [j for j in range(width) if j != di and j not in nums]
        if not nums:
            return []
        cols = {"date": di, "amount": nums[0], "desc": txt[0] if txt else di}
        hdr_i = -1
    body = rows[hdr_i + 1:]
    if dayfirst is None:
        dayfirst = detect_dayfirst([r[cols["date"]] for r in body if len(r) > cols["date"]])
    out = []
    for r in body:
        def cell(k):
            j = cols.get(k)
            return r[j].strip() if j is not None and j < len(r) else ""
        d = parse_date(cell("date"), dayfirst)
        if not d:
            continue
        deb, cre = parse_amount(cell("debit")) if "debit" in cols else None, parse_amount(cell("credit")) if "credit" in cols else None
        if deb or cre:
            amt = abs(cre) if cre else -abs(deb)
        else:
            amt = parse_amount(cell("amount"))
            if amt is None:
                continue
            t = cell("type").lower()
            if t:
                if re.search(r"\b(dr|debit|withdraw|db|d)\b", t):
                    amt = -abs(amt)
                elif re.search(r"\b(cr|credit|deposit|c)\b", t):
                    amt = abs(amt)
        if amt == 0:
            continue
        out.append({"date": d, "amount_cents": -amt if flip else amt, "description": _clean(cell("desc"))})
    return out


def read_ofx(text: str, flip: bool = False) -> list[dict]:
    out = []
    for blk in re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|$)", text, re.S | re.I):
        def tag(t):
            m = re.search(rf"<{t}>\s*([^<\r\n]*)", blk, re.I)
            return m.group(1).strip() if m else ""
        d = parse_date(tag("DTPOSTED"))
        amt = parse_amount(tag("TRNAMT"))
        if not d or amt is None:
            continue
        desc = _clean(" ".join(x for x in (tag("NAME"), tag("MEMO")) if x))
        out.append({"date": d, "amount_cents": -amt if flip else amt, "description": desc})
    return out


def read_qif(text: str, flip: bool = False) -> list[dict]:
    recs, cur = [], {}
    for line in text.splitlines():
        if not line:
            continue
        c, v = line[0], line[1:].strip()
        if c == "^":
            if cur:
                recs.append(cur)
            cur = {}
        elif c in "DTPML":
            cur[c] = v
    if cur:
        recs.append(cur)
    dates = [r.get("D", "") for r in recs]
    dayfirst = detect_dayfirst([d.replace("'", "/") for d in dates], default=False)  # QIF is US-style by default
    out = []
    for r in recs:
        d = parse_date(r.get("D", "").replace("'", "/"), dayfirst)
        amt = parse_amount(r.get("T", r.get("U", "")))
        if d and amt is not None:
            out.append({"date": d, "amount_cents": -amt if flip else amt,
                        "description": _clean(" ".join(x for x in (r.get("P", ""), r.get("M", "")) if x))})
    return out


PDF_LINE = re.compile(
    r"^\s*(?P<date>\d{1,2}[-/. ](?:\d{1,2}|[A-Za-z]{3})[-/. ,]+\d{2,4}|\d{4}-\d{2}-\d{2})\s+(?P<rest>.+?)\s*$")
AMT = r"\(?-?[\d,]*\d\.\d{2}\)?(?:\s*(?:Cr|Dr|CR|DR))?"


def pdf_text(path: str) -> str:
    if shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, timeout=60)
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace")
    try:
        import pypdf  # type: ignore
        return "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(path).pages)
    except ImportError:
        raise RuntimeError("To read PDF statements install poppler (pdftotext) or the pypdf package")


def read_pdf_text(text: str, flip: bool = False, dayfirst: bool | None = None) -> list[dict]:
    items = []
    for line in text.splitlines():
        m = PDF_LINE.match(line)
        if not m:
            continue
        rest = m["rest"]
        amts = list(re.finditer(AMT, rest))
        amts = [a for a in amts if re.search(r"\.\d{2}", a.group())]
        if not amts:
            continue
        desc = _clean(rest[:amts[0].start()])
        if len(amts) >= 2:
            tx, bal = parse_amount(amts[-2].group()), parse_amount(amts[-1].group())
            tx_raw = amts[-2].group()
        else:
            tx, bal, tx_raw = parse_amount(amts[0].group()), None, amts[0].group()
        if tx is None or not desc:
            continue
        items.append({"raw": m["date"], "desc": desc, "tx": tx, "bal": bal,
                      "signed": bool(re.search(r"(?i)cr|dr|-|\(", tx_raw))})
    if dayfirst is None:
        dayfirst = detect_dayfirst([i["raw"] for i in items])
    out, prev = [], None
    for i in items:
        amt = i["tx"]
        if i["bal"] is not None and prev is not None and not i["signed"]:
            amt = abs(amt) if i["bal"] - prev > 0 else -abs(amt)  # the running balance says which way it went
        elif not i["signed"]:
            amt = abs(amt) if re.search(r"(?i)salary|refund|credit|deposit|interest|cashback|received", i["desc"]) else -abs(amt)
        if i["bal"] is not None:
            prev = i["bal"]
        d = parse_date(i["raw"], dayfirst)
        if d:
            out.append({"date": d, "amount_cents": -amt if flip else amt, "description": i["desc"]})
    return out


def detect_format(path: str, text_head: str = "") -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".ofx", ".qfx") or "<OFX" in text_head.upper()[:2000]:
        return "ofx"
    if ext == ".qif" or text_head.lstrip().startswith("!Type"):
        return "qif"
    if ext == ".pdf":
        return "pdf"
    return "csv"


def parse_file(path: str, flip: bool | None = None, dayfirst: bool | None = None) -> tuple[str, list[dict]]:
    """(format, rows). flip=True for credit-card statements that list purchases as positive numbers."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return "pdf", read_pdf_text(pdf_text(path), bool(flip), dayfirst)
    text = read_text(path)
    fmt = detect_format(path, text[:2000])
    if fmt == "ofx":
        return fmt, read_ofx(text, bool(flip))
    if fmt == "qif":
        return fmt, read_qif(text, bool(flip))
    return fmt, read_csv(text, bool(flip), dayfirst)


# ================================================================ importing

def _account_of(path: str) -> str:
    base = os.path.splitext(os.path.basename(path))[0]
    m = re.search(r"(?i)\b(hdfc|icici|sbi|axis|kotak|yes ?bank|idfc|chase|amex|citi|wells ?fargo|barclays|hsbc|monzo|revolut)\b", base)
    return m.group(1).upper() if m else re.sub(r"[_\-\s]*\d.*$", "", base)[:30] or "account"


def _hash(account: str, row: dict, seq: int) -> str:
    key = f"{account}|{row['date']}|{row['amount_cents']}|{row['description'].lower()}|{seq}"
    return hashlib.sha1(key.encode()).hexdigest()


def import_rows(rows: list[dict], account: str, source: str, currency: str = "INR", con: sqlite3.Connection | None = None) -> int:
    own = con is None
    con = con or connect()
    new, seen = 0, {}
    try:
        with _lock:
            for r in rows:
                k = (r["date"], r["amount_cents"], r["description"].lower())
                seen[k] = seen.get(k, 0) + 1  # two identical rows in one file are two purchases
                cur = con.execute(
                    "INSERT OR IGNORE INTO txns(hash,account,date,amount_cents,currency,description,category,source,imported_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (_hash(account, r, seen[k]), account, r["date"], r["amount_cents"], currency, r["description"],
                     r.get("category") or categorize(r["description"], r["amount_cents"]), source,
                     dt.datetime.now().isoformat(timespec="seconds")))
                new += cur.rowcount
            con.commit()
    finally:
        if own:
            con.close()
    return new


def import_file(path: str, account: str | None = None, flip: bool | None = None, currency: str | None = None) -> dict:
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open(path, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    account = account or _account_of(path)
    con = connect()
    try:
        if con.execute("SELECT 1 FROM imports WHERE sha=?", (sha,)).fetchone():
            return {"file": path, "account": account, "rows": 0, "new": 0, "skipped": True}
        fmt, rows = parse_file(path, flip)
        if not rows:
            raise ValueError(f"I couldn't find any transactions in {os.path.basename(path)}")
        cur = currency or fcfg().get("currency") or "INR"
        new = import_rows(rows, account, os.path.basename(path), cur, con)
        con.execute("INSERT INTO imports(file,sha,account,rows,new_rows,at) VALUES(?,?,?,?,?,?)",
                    (path, sha, account, len(rows), new, dt.datetime.now().isoformat(timespec="seconds")))
        con.commit()
        return {"file": path, "account": account, "format": fmt, "rows": len(rows), "new": new, "skipped": False}
    finally:
        con.close()


def watch_dirs(cfg: dict | None = None) -> list[str]:
    dirs = fcfg(cfg).get("watch") or [os.path.join(HOME, "Downloads"), os.path.join(HOME, "Documents", "Statements")]
    return [os.path.expanduser(d) for d in dirs]


STATEMENT_NAME = re.compile(r"statement|stmt|transactions?|acct|account|passbook|export|ofx|qfx|qif", re.I)


def candidates(bank: str = "", dirs: list[str] | None = None, max_age_days: int | None = None) -> list[str]:
    """Statement-looking files in the watched folders, newest first."""
    out = []
    for d in dirs or watch_dirs():
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            if not n.lower().endswith(EXTS) or not os.path.isfile(p):
                continue
            if bank and bank.lower() not in n.lower():
                continue
            if not bank and not STATEMENT_NAME.search(n) and not n.lower().endswith((".ofx", ".qfx", ".qif")):
                continue
            if max_age_days and time.time() - os.path.getmtime(p) > max_age_days * 86400:
                continue
            out.append(p)
    return sorted(out, key=os.path.getmtime, reverse=True)


def import_watched(bank: str = "", dirs: list[str] | None = None, limit: int = 20, flip: bool | None = None) -> list[dict]:
    """Import every statement-looking file not seen before (a file already imported is skipped by its hash)."""
    res = []
    for p in candidates(bank, dirs)[:limit]:
        try:
            r = import_file(p, flip=flip)
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the rest
            r = {"file": p, "error": str(e), "new": 0, "rows": 0, "skipped": False}
        if r.get("skipped"):
            continue
        res.append(r)
    return res


def add_expense(amount_cents: int, description: str, date: str | None = None, category: str | None = None,
                source: str = "manual", currency: str | None = None) -> dict:
    amount_cents = -abs(int(amount_cents))
    row = {"date": date or dt.date.today().isoformat(), "amount_cents": amount_cents,
           "description": _clean(description) or "Expense", "category": category}
    con = connect()
    try:
        seq = con.execute("SELECT COUNT(*) FROM txns WHERE source=? AND date=? AND amount_cents=?",
                          (source, row["date"], amount_cents)).fetchone()[0] + 1
        cur = currency or fcfg().get("currency") or "INR"
        with _lock:
            con.execute("INSERT OR IGNORE INTO txns(hash,account,date,amount_cents,currency,description,category,source,imported_at)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (_hash("manual", row, seq + int(time.time() * 1000)), "manual", row["date"], amount_cents, cur,
                         row["description"], category or categorize(row["description"], amount_cents), source,
                         dt.datetime.now().isoformat(timespec="seconds")))
            con.commit()
    finally:
        con.close()
    return row


def export_csv(path: str, start: str | None = None, end: str | None = None) -> int:
    con = connect()
    try:
        q, a = "SELECT date,account,description,category,amount_cents,currency FROM txns", []
        if start and end:
            q += " WHERE date BETWEEN ? AND ?"
            a = [start, end]
        rows = con.execute(q + " ORDER BY date, id", a).fetchall()
    finally:
        con.close()
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "account", "description", "category", "amount", "currency"])
        for r in rows:
            w.writerow([r["date"], r["account"], r["description"], r["category"], f"{r['amount_cents'] / 100:.2f}", r["currency"]])
    return len(rows)


# ================================================================ questions

def month_start(d: dt.date) -> dt.date:
    return d.replace(day=1)


def period_of(q: str, today: dt.date | None = None) -> tuple[str, str, str] | None:
    """(start, end, label) inclusive ISO dates for the time words in a question, or None."""
    t = (today or dt.date.today())
    q = q.lower()
    iso = lambda d: d.isoformat()  # noqa: E731
    if re.search(r"\btoday\b", q):
        return iso(t), iso(t), "today"
    if "yesterday" in q:
        y = t - dt.timedelta(days=1)
        return iso(y), iso(y), "yesterday"
    m = re.search(r"(?:last|past)\s+(\d+)\s+(day|week|month)s?", q)
    if m:
        n = int(m[1]) * {"day": 1, "week": 7, "month": 30}[m[2]]
        return iso(t - dt.timedelta(days=n - 1)), iso(t), f"the last {m[1]} {m[2]}s"
    if re.search(r"this week", q):
        s = t - dt.timedelta(days=t.weekday())
        return iso(s), iso(t), "this week"
    if re.search(r"last week", q):
        s = t - dt.timedelta(days=t.weekday() + 7)
        return iso(s), iso(s + dt.timedelta(days=6)), "last week"
    if re.search(r"this month", q):
        return iso(month_start(t)), iso(t), "this month"
    if re.search(r"last month|previous month", q):
        e = month_start(t) - dt.timedelta(days=1)
        return iso(month_start(e)), iso(e), "last month"
    if re.search(r"this year", q):
        return f"{t.year}-01-01", iso(t), "this year"
    if re.search(r"last year", q):
        return f"{t.year - 1}-01-01", f"{t.year - 1}-12-31", "last year"
    m = re.search(r"\b(?:in|during|for|of)\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:\s+(\d{4}))?", q)
    if m:
        mon = MONTHS[m[1]]
        y = int(m[2]) if m[2] else (t.year if mon <= t.month else t.year - 1)
        s = dt.date(y, mon, 1)
        e = (dt.date(y + (mon == 12), mon % 12 + 1, 1) - dt.timedelta(days=1))
        return iso(s), iso(e), s.strftime("%B %Y")
    m = re.search(r"\b(?:in|during|for)\s+(20\d{2})\b", q)
    if m:
        return f"{m[1]}-01-01", f"{m[1]}-12-31", m[1]
    return None


def money(cents: int, cur: str = "INR") -> str:
    sym = SYMBOL.get(cur, cur + " ")
    n = abs(cents) / 100
    return f"{'-' if cents < 0 else ''}{sym}{n:,.0f}" if n >= 100 and n == int(n) else f"{'-' if cents < 0 else ''}{sym}{n:,.2f}"


def _category_in(q: str) -> str | None:
    ql = q.lower()
    for k in sorted(ALIAS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(k)}\b", ql):
            return ALIAS[k]
    for c in CATEGORIES:
        if re.search(rf"\b{c}\b", ql):
            return c
    return None


def understand(q: str, today: dt.date | None = None) -> dict | None:
    """Turn a spending question into a plan the SQL below can run. None when the rules do not get it."""
    ql = q.lower().strip().rstrip("?.! ")
    per = period_of(ql, today)
    plan = {"period": per, "category": _category_in(ql), "merchant": None, "kind": None, "n": 1}
    m = re.search(r"\b(?:top|biggest|largest|highest|most expensive)\s+(\d+)?", ql)
    if m and re.search(r"expense|purchase|spend|payment|transaction|charge|buy|bill", ql):
        plan["kind"], plan["n"] = "biggest", int(m[1]) if m[1] else 1
        if re.search(r"expenses|purchases|payments|transactions|charges", ql) and not m[1]:
            plan["n"] = 5
    elif re.search(r"\b(?:by category|breakdown|per category|categories|where (?:did|does) my money go)\b", ql):
        plan["kind"] = "breakdown"
    elif re.search(r"\bhow many\b.*\b(?:transactions?|payments?|purchases?|times)\b|\bnumber of transactions\b", ql):
        plan["kind"] = "count"
    elif re.search(r"\b(?:earn|earned|income|received|salary|deposit(?:ed)?|came in)\b", ql):
        plan["kind"] = "income"
    elif re.search(r"\baverage|avg\b", ql):
        plan["kind"] = "average"
    elif re.search(r"\b(?:list|show|what were)\b.*\b(?:transactions|expenses|purchases|payments)\b", ql):
        plan["kind"], plan["n"] = "list", 10
    elif re.search(r"\b(?:spend|spent|spending|expense|expenses|cost|paid|pay|total|much)\b", ql):
        plan["kind"] = "total"
    if not plan["kind"]:
        return None
    if not plan["category"]:
        m = re.search(r"\b(?:on|at|to|from)\s+([a-z0-9][a-z0-9 &'.-]*?)(?=\s+(?:last|this|in|during|for|yesterday|today|over|since|so far)\b|$)", ql)
        if m and not re.fullmatch(r"(?:the|my|a|an|me|it|all|everything|stuff|things)(?: .*)?", m[1]) and not period_of(m[1], today):
            plan["merchant"] = m[1].strip()
    return plan


def _where(plan: dict) -> tuple[str, list]:
    w, a = [], []
    if plan.get("period"):
        w.append("date BETWEEN ? AND ?")
        a += [plan["period"][0], plan["period"][1]]
    if plan.get("category"):
        w.append("category = ?")
        a.append(plan["category"])
    if plan.get("merchant"):
        w.append("lower(description) LIKE ?")
        a.append(f"%{plan['merchant'].lower()}%")
    return (" AND " + " AND ".join(w)) if w else "", a


def run_plan(plan: dict, con: sqlite3.Connection) -> dict:
    """Run a plan with SQL. Returns {rows: [...], total_cents, count, kind} (rows are dicts)."""
    wh, a = _where(plan)
    kind = plan["kind"]
    spend = "amount_cents < 0 AND category NOT IN ('transfer') " if kind != "income" else "amount_cents > 0 "
    if plan.get("category") == "transfer":
        spend = spend.replace("AND category NOT IN ('transfer') ", "")
    base = f"FROM txns WHERE {spend}{wh}"
    cur = plan.get("currency") or (con.execute("SELECT currency FROM txns LIMIT 1").fetchone() or ["INR"])[0]
    out: dict = {"kind": kind, "currency": cur}
    r = con.execute(f"SELECT COALESCE(SUM(amount_cents),0), COUNT(*) {base}", a).fetchone()
    out["total_cents"], out["count"] = r[0], r[1]
    if kind in ("biggest", "list"):
        order = "amount_cents ASC" if kind == "biggest" else "date DESC, id DESC"
        out["rows"] = [dict(x) for x in con.execute(
            f"SELECT date, description, category, amount_cents {base} ORDER BY {order} LIMIT ?", a + [plan.get("n", 5)])]
    elif kind == "breakdown":
        out["rows"] = [dict(x) for x in con.execute(
            f"SELECT category, SUM(amount_cents) AS amount_cents, COUNT(*) AS n {base} GROUP BY category ORDER BY amount_cents ASC LIMIT 12", a)]
    else:
        out["rows"] = []
    return out


def _period_label(plan: dict) -> str:
    return plan["period"][2] if plan.get("period") else "all time"


def phrase(plan: dict, res: dict) -> str:
    """Plain local answer, no model."""
    cur, kind, lab = res["currency"], res["kind"], _period_label(plan)
    what = plan.get("category") or plan.get("merchant")
    on = f" on {what}" if what else ""
    if res["count"] == 0:
        return f"I found no matching transactions for {lab}."
    if kind == "total":
        return f"You spent {money(abs(res['total_cents']), cur)}{on} {lab if lab != 'all time' else 'in total'}, across {res['count']} transactions."
    if kind == "income":
        return f"You received {money(res['total_cents'], cur)} {lab if lab != 'all time' else 'in total'}, across {res['count']} deposits."
    if kind == "average":
        return f"Your average{on} transaction {lab} was {money(abs(res['total_cents']) // res['count'], cur)} ({res['count']} transactions)."
    if kind == "count":
        return f"{res['count']} transactions{on} {lab}."
    if kind == "biggest":
        rows = res["rows"]
        if len(rows) == 1:
            r = rows[0]
            return f"Your biggest expense{on} {lab} was {money(abs(r['amount_cents']), cur)} at {r['description'] or 'unknown'} on {r['date']}."
        return f"Your biggest expenses{on} {lab}: " + "; ".join(f"{money(abs(r['amount_cents']), cur)} {r['description'][:30]}" for r in rows)
    if kind == "breakdown":
        return f"Spending {lab}: " + ", ".join(f"{r['category']} {money(abs(r['amount_cents']), cur)}" for r in res["rows"][:5])
    return f"{res['count']} transactions {lab}, {money(abs(res['total_cents']), cur)} in all."


# ================================================================ models (what is sent is always shown)

def _private_host(url: str) -> bool:
    m = re.match(r"^\w+://\[?([^/:\]]+)", url or "")
    h = (m.group(1) if m else "").lower()
    return h in ("localhost", "::1") or h.endswith((".local", ".home", ".lan")) or bool(
        re.match(r"^(127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)", h))


def pick_provider(cfg: dict, vision: bool = False) -> dict | None:
    """The model to use: finance.provider when named (may be remote on purpose), else a local / LAN provider."""
    provs = cfg.get("providers") or []
    want = fcfg(cfg).get("provider")
    if want:
        p = next((p for p in provs if p.get("id") == want), None)
        return p if p and (not vision or p.get("vision")) else None
    for p in provs:
        if _private_host(p.get("url", "")) and (not vision or p.get("vision")):
            return p
    return None


def _key_of(p: dict) -> str:
    if p.get("key_env") and os.environ.get(p["key_env"]):
        return os.environ[p["key_env"]]
    kf = p.get("key_file")
    if kf:
        kf = os.path.expanduser(kf)
        m = re.match(r"^.*[\\/]\.config[\\/]nimbus[\\/](.+)$", kf)
        if m:
            kf = os.path.join(CONFIG_DIR, m.group(1))
        try:
            return open(kf, encoding="utf-8").read().strip()
        except OSError:
            pass
    return ""


def chat(p: dict, messages: list, max_tokens: int = 400, timeout: int = 40) -> str:
    key = _key_of(p)
    body = json.dumps({"model": p.get("model", ""), "max_tokens": max_tokens, "temperature": 0,
                       "chat_template_kwargs": {"enable_thinking": False}, "messages": messages}).encode()
    req = urllib.request.Request(p["url"].rstrip("/") + "/chat/completions", body,
                                 {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["choices"][0]["message"]["content"].strip()


SYS = ("You answer questions about the user's own spending from the data given. Use only that data. Be brief, one or two "
       "sentences. Never give financial advice, never suggest trades or purchases.")


def _facts(plan: dict, res: dict) -> dict:
    return {"period": _period_label(plan), "filter": plan.get("category") or plan.get("merchant") or "none",
            "kind": res["kind"], "currency": res["currency"], "total": res["total_cents"] / 100, "count": res["count"],
            "rows": [{**{k: v for k, v in r.items() if k != "amount_cents"},
                      **({"amount": r["amount_cents"] / 100} if "amount_cents" in r else {})} for r in res["rows"]]}


def validate_select(sql: str) -> str:
    sql = sql.strip().strip("`").strip()
    sql = re.sub(r"^sql\s*", "", sql, flags=re.I).strip().rstrip(";").strip()
    if ";" in sql or not re.match(r"(?is)^select\b", sql):
        raise ValueError("only a single SELECT is allowed")
    if re.search(r"(?i)\b(?:attach|pragma|insert|update|delete|drop|alter|create|replace|vacuum|load_extension)\b", sql):
        raise ValueError("that statement is not read-only")
    return sql


def _readonly_exec(sql: str, path: str | None = None) -> list[dict]:
    con = connect(path, readonly=True)

    def auth(action, a1, a2, db, src):  # SELECT on txns only
        import sqlite3 as s
        if action == s.SQLITE_SELECT or action == s.SQLITE_FUNCTION:
            return s.SQLITE_OK
        if action == s.SQLITE_READ and a1 == "txns":
            return s.SQLITE_OK
        return s.SQLITE_DENY
    con.set_authorizer(auth)
    try:
        return [dict(r) for r in con.execute(sql).fetchmany(50)]
    finally:
        con.close()


def ask(question: str, cfg: dict | None = None, today: dt.date | None = None, use_model: bool | None = None,
        db: str | None = None) -> dict:
    """Answer a spending question. Returns {say, rows, plan, via, sent}: `sent` is the exact text for the model
    (empty when nothing went to a model), `via` is 'local', 'model' or 'model-sql'."""
    cfg = cfg if cfg is not None else settings()
    path = db or db_path()
    if not os.path.exists(path):
        return {"say": "I have no statements yet. Say 'import my statement' once you've downloaded one.", "rows": [],
                "via": "local", "sent": ""}
    prov = pick_provider(cfg) if use_model is not False else None
    plan = understand(question, today)
    con = connect(path, readonly=True)
    try:
        if plan:
            res = run_plan(plan, con)
            say = phrase(plan, res)
            if prov and res["count"] and fcfg(cfg).get("model_phrasing", True):
                sent = json.dumps({"question": question, "data": _facts(plan, res)}, ensure_ascii=False)
                try:
                    say = chat(prov, [{"role": "system", "content": SYS}, {"role": "user", "content": sent}], 200) or say
                    return {"say": say, "rows": res["rows"], "plan": plan, "via": "model", "sent": sent, "model": prov.get("name", prov.get("id"))}
                except Exception:  # noqa: BLE001 - the local answer is already correct
                    pass
            return {"say": say, "rows": res["rows"], "plan": plan, "via": "local", "sent": ""}
    finally:
        con.close()
    if not prov:
        return {"say": "I didn't understand that spending question. Try 'how much did I spend on food last month' "
                       "or 'biggest expense this week'.", "rows": [], "via": "local", "sent": ""}
    schema = ("Table txns(date TEXT iso, amount_cents INTEGER negative=spent, description TEXT, category TEXT "
              "one of food,groceries,transport,shopping,bills,entertainment,health,travel,income,transfer,other, "
              "account TEXT, currency TEXT). Today is " + (today or dt.date.today()).isoformat() +
              ". Reply with ONE sqlite SELECT statement only.")
    sent = schema + "\nQuestion: " + question
    sql = validate_select(chat(prov, [{"role": "user", "content": sent}], 200))
    rows = _readonly_exec(sql, path)
    say = f"{len(rows)} rows." if rows else "No matching transactions."
    if rows and len(rows) == 1 and len(rows[0]) == 1:
        v = next(iter(rows[0].values()))
        say = f"{money(int(v), 'INR') if isinstance(v, int) and 'cents' in sql.lower() else v}"
    return {"say": say, "rows": rows, "sql": sql, "via": "model-sql", "sent": sent}


# ================================================================ receipt screenshots (vision)

RECEIPT_PROMPT = ('Read this receipt or payment screenshot. Reply with JSON only: {"merchant": str, "date": "YYYY-MM-DD" or null, '
                  '"total": number, "currency": "INR"|"USD"|"EUR"|"GBP"|null}. total is the final amount paid.')
_pending: dict = {}
_last_logged: dict = {}


def read_receipt(image_path: str, cfg: dict | None = None) -> dict:
    """Ask a vision model what a receipt shows. Nothing is saved until confirm_pending()."""
    import base64
    cfg = cfg if cfg is not None else settings()
    p = pick_provider(cfg, vision=True)
    if not p:
        raise RuntimeError("No vision model available. Mark a local model with \"vision\": true, or name one in finance.provider")
    ext = os.path.splitext(image_path)[1].lower().lstrip(".") or "png"
    with open(image_path, "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode()
    msg = [{"role": "user", "content": [{"type": "text", "text": RECEIPT_PROMPT},
                                        {"type": "image_url", "image_url": {"url": f"data:image/{'jpeg' if ext == 'jpg' else ext};base64,{b64}"}}]}]
    raw = chat(p, msg, 200, 90)
    return parse_receipt_reply(raw)


def parse_receipt_reply(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("I couldn't read the receipt")
    d = json.loads(m.group())
    total = parse_amount(str(d.get("total", "")))
    if not total:
        raise ValueError("I couldn't find a total on the receipt")
    date = parse_date(str(d.get("date") or "")) or dt.date.today().isoformat()
    return {"merchant": _clean(str(d.get("merchant") or "Receipt")), "date": date, "amount_cents": abs(total),
            "currency": d.get("currency") or fcfg().get("currency") or "INR"}


def stage_receipt(r: dict) -> None:
    _pending.clear()
    _pending.update(r, until=time.time() + 300)


def confirm_pending() -> dict | None:
    if not _pending or time.time() > _pending.get("until", 0):
        _pending.clear()
        return None
    r = dict(_pending)
    _pending.clear()
    add_expense(r["amount_cents"], r["merchant"], r["date"], source="receipt", currency=r.get("currency"))
    return r


def cancel_pending() -> bool:
    had = bool(_pending)
    _pending.clear()
    return had


def undo_last_logged() -> dict | None:
    """Remove the expense a receipt just logged (the undo for 'log this expense'). None: nothing to undo."""
    if not _last_logged:
        return None
    r = dict(_last_logged)
    _last_logged.clear()
    con = connect()
    try:
        with _lock:
            con.execute("DELETE FROM txns WHERE rowid = (SELECT MAX(rowid) FROM txns WHERE source='receipt' AND date=? "
                        "AND amount_cents=?)", (r["row"]["date"], r["row"]["amount_cents"]))
            con.commit()
    finally:
        con.close()
    return r


# ================================================================ quick.py entry

def run_quick(a: dict, emit, shoot=None) -> dict:
    """{say, card} for a quick command. a['what'] in import, ask, receipt, confirm, cancel, export, status."""
    what = a["what"]
    if what == "import":
        try:
            res = import_watched(a.get("bank", ""), flip=True if a.get("card") else None)
        except Exception as e:  # noqa: BLE001
            return {"say": f"Import failed: {e}"}
        if not res:
            where = ", ".join(os.path.basename(d.rstrip("/\\")) for d in watch_dirs())
            return {"say": f"I found no new statements in {where}. Download one (CSV, OFX, QIF or PDF) and ask again."}
        new = sum(r.get("new", 0) for r in res)
        bad = [r for r in res if r.get("error")]
        say = f"Imported {new} new transactions from {len(res) - len(bad)} file" + ("s" if len(res) - len(bad) != 1 else "")
        if bad:
            say += f". {len(bad)} failed: {bad[0]['error'][:80]}"
        return {"say": say, "card": {"type": "info", "icon": "account_balance", "title": f"{new} transactions imported",
                                     "text": "; ".join(f"{os.path.basename(r['file'])} ({r.get('new', 0)})" for r in res)[:160]}}
    if what == "ask":
        r = ask(a["q"])
        text = r["say"]
        if r["via"] != "local":
            text += f"\nSent to {r.get('model') or 'model'}: " + r["sent"][:300]
        return {"say": r["say"], "card": {"type": "info", "icon": "payments", "title": r["say"][:60], "text": text[:400]}}
    if what == "receipt":
        if not shoot:
            return {"say": "I can't take a screenshot here."}
        path = shoot()
        try:
            r = read_receipt(path)
        except Exception as e:  # noqa: BLE001
            return {"say": str(e)}
        line = f"{money(r['amount_cents'], r['currency'])} at {r['merchant']} on {r['date']}"
        row = add_expense(r["amount_cents"], r["merchant"], r["date"], source="receipt", currency=r.get("currency"))
        _last_logged.clear()
        _last_logged.update(r, row=row)
        return {"say": f"Logged {line}. Say 'undo that expense' to remove it.",
                "card": {"type": "info", "icon": "receipt_long", "title": "Expense logged", "text": line + "\nThe screenshot was sent to your vision model."}}
    if what == "confirm":
        r = confirm_pending()
        return {"say": f"Logged {money(r['amount_cents'], r['currency'])} at {r['merchant']}."} if r else {"say": "Nothing waiting to log."}
    if what == "cancel":
        if cancel_pending():
            return {"say": "Cancelled."}
        u = undo_last_logged()
        return {"say": f"Removed {money(u['amount_cents'], u['currency'])} at {u['merchant']}."} if u else {"say": "Nothing to cancel."}
    if what == "export":
        dest = os.path.join(HOME, "Documents", time.strftime("nimbus-transactions-%Y-%m-%d.csv"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        n = export_csv(dest)
        return {"say": f"Exported {n} transactions to {dest}"}
    raise ValueError(f"unknown finance command {what}")
