"""Payment ledger and overdue chaser.

Reads the invoices table of the gst-invoice tool (read-only: Nimbus never edits that database) and keeps its own small
ledger beside it for what Nimbus adds: payments marked as received and the chase drafts it has made.

  "who owes me money"   overdue invoices by client, with ageing buckets (1-30, 31-60, 61-90, 90+ days)
  "mark Sharma paid"    records the payment in Nimbus's own ledger (undo: "undo paid Sharma")
  "chase Sharma"        drafts an escalating, polite reminder (English or Hinglish) with a UPI link and opens WhatsApp Web
                        with the text already in the box. Nimbus NEVER presses send: the user reads it and sends it.
  "daily brief"         "Rs 84,000 overdue across 3 clients" (also available as brief_line() for any morning summary)

The gst-invoice schema is not fixed, so the invoices table is read through column aliases (see COLS). When no
gst-invoice database is found, Nimbus creates its own `invoices` table in receivables.db with the same shape, so
"add" tools and tests have somewhere to write.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import sys
import urllib.parse

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

BUCKETS = (("1-30 days", 1, 30), ("31-60 days", 31, 60), ("61-90 days", 61, 90), ("90+ days", 91, 10 ** 6))
DEFAULT_TERMS_DAYS = 15  # when an invoice has an invoice date but no due date

# The schema we create when there is no gst-invoice database (and the shape we expect from it).
OWN_SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no TEXT NOT NULL,
    client TEXT NOT NULL,
    phone TEXT,
    amount REAL NOT NULL,
    invoice_date TEXT,
    due_date TEXT,
    status TEXT DEFAULT 'unpaid'
);
CREATE TABLE IF NOT EXISTS payments (
    invoice_no TEXT PRIMARY KEY,
    paid_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client TEXT NOT NULL,
    at TEXT NOT NULL,
    level INTEGER NOT NULL,
    lang TEXT,
    total REAL
);
"""

# Column names tried, in order, for each field of gst-invoice's invoices table.
COLS = {
    "invoice_no": ("invoice_no", "invoice_number", "number", "inv_no", "invoice_id", "id"),
    "client": ("client", "client_name", "customer", "customer_name", "party", "party_name", "buyer", "bill_to"),
    "phone": ("phone", "mobile", "client_phone", "customer_phone", "whatsapp", "contact"),
    "amount": ("total", "grand_total", "amount", "total_amount", "invoice_total"),
    "invoice_date": ("invoice_date", "date", "issued_on", "created_at"),
    "due_date": ("due_date", "due", "due_on", "payment_due"),
    "status": ("status", "payment_status"),
    "paid_at": ("paid_at", "paid_on", "payment_date"),
    "amount_paid": ("amount_paid", "paid_amount", "received"),
}


class ReceivablesError(Exception):
    """Something the user should hear in plain words."""


# ================================================================ config and database

def _config() -> dict:
    try:
        with open(os.path.join(CONFIG_DIR, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def own_db_path() -> str:
    return os.path.join(CONFIG_DIR, "receivables.db")


def invoice_db_candidates(cfg: dict | None = None) -> list[str]:
    cfg = cfg if cfg is not None else _config()
    out = [os.environ.get("NIMBUS_INVOICE_DB", ""), str(cfg.get("invoices_db") or "")]
    share = os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share"))
    for base in (share, os.path.dirname(CONFIG_DIR), os.path.join(HOME, "Documents"), HOME):
        out += [os.path.join(base, "gst-invoice", n) for n in ("invoices.db", "gst-invoice.db", "data.db")]
    if WIN:
        local = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
        out.append(os.path.join(local, "gst-invoice", "invoices.db"))
    return [p for p in dict.fromkeys(out) if p]


def find_invoice_db(cfg: dict | None = None) -> str | None:
    for p in invoice_db_candidates(cfg):
        if os.path.isfile(p):
            return p
    return None


def _ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect("file:" + urllib.parse.quote(path) + "?mode=ro", uri=True, timeout=3)
    con.row_factory = sqlite3.Row
    return con


def open_own(path: str | None = None) -> sqlite3.Connection:
    path = path or own_db_path()
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=3)
    con.row_factory = sqlite3.Row
    con.executescript(OWN_SCHEMA)
    if new and not WIN:
        try:
            os.chmod(path, 0o600)  # client names, phone numbers and amounts
        except OSError:
            pass
    return con


# ================================================================ reading the ledger

def parse_date(s) -> dt.date | None:
    if s is None or s == "":
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _num(v) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(re.sub(r"[^\d.\-]", "", str(v or "")) or 0)
    except ValueError:
        return 0.0


def _pick(cols: set[str], key: str) -> str | None:
    lower = {c.lower(): c for c in cols}
    for name in COLS[key]:
        if name in lower:
            return lower[name]
    return None


def read_invoices(con: sqlite3.Connection, terms_days: int = DEFAULT_TERMS_DAYS, paise: bool = False) -> list[dict]:
    """Every invoice as {no, client, phone, amount, issued, due, paid}. `paid` is True once the source row says so."""
    tables = {r[0].lower(): r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    if "invoices" not in tables:
        raise ReceivablesError("The invoice database has no invoices table")
    cols = {r[1] for r in con.execute(f'PRAGMA table_info("{tables["invoices"]}")')}
    pick = {k: _pick(cols, k) for k in COLS}
    if not pick["client"] or not pick["amount"]:
        raise ReceivablesError("I can't find the client and total columns in the invoices table")
    div = 100 if paise else 1
    out = []
    for r in con.execute(f'SELECT * FROM "{tables["invoices"]}"'):
        def g(k):
            return r[pick[k]] if pick[k] else None
        amount = _num(g("amount")) / div
        issued, due = parse_date(g("invoice_date")), parse_date(g("due_date"))
        if due is None and issued is not None:
            due = issued + dt.timedelta(days=terms_days)
        status = str(g("status") or "").strip().lower()
        if status in ("cancelled", "canceled", "void", "draft"):
            continue
        paid = status in ("paid", "settled", "received", "closed") or bool(g("paid_at")) \
            or (pick["amount_paid"] is not None and amount > 0 and _num(g("amount_paid")) / div >= amount - 0.005)
        out.append({"no": str(g("invoice_no") if g("invoice_no") is not None else ""),
                    "client": str(g("client") or "").strip(), "phone": str(g("phone") or "").strip(),
                    "amount": amount, "issued": issued, "due": due, "paid": paid})
    return out


def _source_rows(cfg: dict, own: str | None, source: str | None) -> list[dict]:
    terms = int(cfg.get("payment_terms_days") or DEFAULT_TERMS_DAYS)
    src = source or find_invoice_db(cfg)
    if src:
        con = _ro(src)
        try:
            return read_invoices(con, terms, bool(cfg.get("invoices_amount_in_paise")))
        finally:
            con.close()
    con = open_own(own)
    try:
        return read_invoices(con, terms)
    finally:
        con.close()


def _marked(own: str | None) -> set[str]:
    con = open_own(own)
    try:
        return {r["invoice_no"] for r in con.execute("SELECT invoice_no FROM payments")}
    finally:
        con.close()


def load(cfg: dict | None = None, own: str | None = None, source: str | None = None,
         include_paid: bool = False) -> list[dict]:
    """Invoices with the Nimbus ledger's paid marks applied. Open ones only unless include_paid."""
    cfg = cfg if cfg is not None else _config()
    rows = _source_rows(cfg, own, source)
    marked = _marked(own)
    for r in rows:
        if r["no"] in marked:
            r["paid"] = True
    return rows if include_paid else [r for r in rows if not r["paid"]]


# ================================================================ ageing

def days_overdue(inv: dict, today: dt.date) -> int:
    return (today - inv["due"]).days if inv.get("due") else 0


def bucket_of(days: int) -> str | None:
    """None when not yet overdue."""
    if days < 1:
        return None
    for name, lo, hi in BUCKETS:
        if lo <= days <= hi:
            return name
    return None


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s.lower())).strip()


def ageing(invoices: list[dict], today: dt.date | None = None) -> dict:
    """{'buckets': {name: {'count','amount'}}, 'total': float, 'clients': [{client, amount, oldest_days, invoices}]}
    covering overdue invoices only, clients sorted by the oldest debt first."""
    today = today or dt.date.today()
    buckets = {name: {"count": 0, "amount": 0.0} for name, _, _ in BUCKETS}
    clients: dict[str, dict] = {}
    for inv in invoices:
        d = days_overdue(inv, today)
        b = bucket_of(d)
        if not b:
            continue
        buckets[b]["count"] += 1
        buckets[b]["amount"] += inv["amount"]
        c = clients.setdefault(norm(inv["client"]), {"client": inv["client"], "phone": "", "amount": 0.0,
                                                     "oldest_days": 0, "invoices": []})
        c["amount"] += inv["amount"]
        c["oldest_days"] = max(c["oldest_days"], d)
        c["phone"] = c["phone"] or inv["phone"]
        c["invoices"].append({**inv, "days": d})
    ordered = sorted(clients.values(), key=lambda c: (-c["oldest_days"], -c["amount"]))
    return {"buckets": buckets, "total": sum(b["amount"] for b in buckets.values()), "clients": ordered}


def inr(x: float) -> str:
    """Indian digit grouping: 84000 -> 'Rs 84,000', 1250000 -> 'Rs 12,50,000'. Paise shown only when present."""
    whole, frac = divmod(round(float(x) * 100), 100)
    s = str(int(whole))
    if len(s) > 3:
        s = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", s[:-3]) + "," + s[-3:]
    return "Rs " + s + (f".{int(frac):02d}" if frac else "")


def brief_line(invoices: list[dict] | None = None, today: dt.date | None = None) -> str | None:
    """'Rs 84,000 overdue across 3 clients', or None when nothing is overdue (or there is no ledger yet)."""
    try:
        invoices = load() if invoices is None else invoices
    except (ReceivablesError, sqlite3.Error, OSError):
        return None
    a = ageing(invoices, today)
    n = len(a["clients"])
    if not n:
        return None
    return f"{inr(a['total'])} overdue across {n} client{'s' if n != 1 else ''}"


# ================================================================ messages

def escalation_level(days: int, prior_chases: int = 0) -> int:
    """0 friendly nudge, 1 firm reminder, 2 formal notice, 3 final notice. An earlier chase bumps it by one."""
    base = 0 if days <= 14 else 1 if days <= 30 else 2 if days <= 60 else 3
    return min(3, base + (1 if prior_chases else 0))


def valid_vpa(v: str) -> bool:
    return bool(re.fullmatch(r"[\w.\-]{2,256}@[a-zA-Z][\w.\-]{1,63}", v or ""))


def upi_link(vpa: str, name: str, amount: float, note: str) -> str:
    q = urllib.parse.urlencode({"pa": vpa, "pn": name, "am": f"{amount:.2f}", "cu": "INR", "tn": note},
                               quote_via=urllib.parse.quote)
    return "upi://pay?" + q


def _inv_list(invs: list[dict]) -> str:
    return ", ".join(f"{i['no']} ({inr(i['amount'])})" if i["no"] else inr(i["amount"]) for i in invs[:5]) \
        + (f" and {len(invs) - 5} more" if len(invs) > 5 else "")


TEMPLATES = {
    "en": [
        "Hi {name}, a gentle reminder that {what} is pending. The total due is {total}. {pay}Thank you!{sig}",
        "Hello {name}, following up on {what}, now {days} days past due. The total outstanding is {total}. "
        "Could you please clear it this week? {pay}{sig}",
        "Dear {name}, despite earlier reminders {what} remains unpaid, {days} days overdue. "
        "Please settle {total} within 3 days or let me know when it will be paid. {pay}{sig}",
        "Dear {name}, this is a final reminder: {what} is {days} days overdue and {total} is still outstanding. "
        "Please pay immediately, or call me today so we can sort it out. {pay}{sig}",
    ],
    "hi": [
        "Namaste {name}, ek chhota sa reminder: {what} abhi pending hai. Total {total} baaki hai. "
        "{pay}Dhanyavaad!{sig}",
        "Hello {name}, {what} ka payment {days} din se due hai. Total {total} baaki hai. "
        "Please is hafte clear kar dijiye. {pay}{sig}",
        "{name} ji, pehle bhi reminder bheja tha, par {what} abhi tak unpaid hai ({days} din late). "
        "Please 3 din mein {total} bhej dijiye ya bata dijiye kab tak ho jayega. {pay}{sig}",
        "{name} ji, yeh final reminder hai: {what} {days} din se overdue hai aur {total} abhi bhi baaki hai. "
        "Please turant payment kijiye ya aaj mujhe call kijiye. {pay}{sig}",
    ],
}
LANG_NAMES = {"en": "English", "hi": "Hinglish"}


def pick_lang(text: str = "", default: str = "en") -> str:
    if re.search(r"\b(hinglish|hindi)\b", text, re.I):
        return "hi"
    if re.search(r"\benglish\b", text, re.I):
        return "en"
    return default if default in TEMPLATES else "en"


def build_message(client: str, invoices: list[dict], level: int, lang: str = "en", *, vpa: str = "",
                  payee: str = "", sender: str = "", today: dt.date | None = None) -> str:
    """The reminder text. With a valid `vpa` it carries a upi://pay link for the total; otherwise it just asks."""
    today = today or dt.date.today()
    total = sum(i["amount"] for i in invoices)
    days = max((days_overdue(i, today) for i in invoices), default=0)
    first = client.split()[0] if client.split() else client
    if len(invoices) == 1 and invoices[0]["no"]:
        what = f"invoice {invoices[0]['no']}" + ("" if lang == "hi" else f" ({inr(total)})")
    else:
        what = f"{len(invoices)} invoices ({_inv_list(invoices)})"
    pay = ""
    if valid_vpa(vpa):
        note = f"Invoice {invoices[0]['no']}" if len(invoices) == 1 and invoices[0]["no"] else "Pending invoices"
        pay = "Pay by UPI: " + upi_link(vpa, payee or sender or "Payee", total, note) + " "
    text = TEMPLATES.get(lang, TEMPLATES["en"])[max(0, min(3, level))].format(
        name=first, what=what, total=inr(total), days=days, pay=pay, sig=(f"\n- {sender}" if sender else ""))
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", text)).strip()


def phone_digits(phone: str, default_cc: str = "91") -> str:
    """Digits for WhatsApp: a bare 10-digit number gets 91; '+', spaces and a leading 00 are dropped."""
    d = re.sub(r"\D", "", phone or "")
    d = d[2:] if d.startswith("00") else d
    if len(d) == 10:
        d = default_cc + d
    elif len(d) == 11 and d.startswith("0"):
        d = default_cc + d[1:]
    return d if 8 <= len(d) <= 15 else ""


def whatsapp_url(phone: str, text: str) -> str:
    """WhatsApp Web's own prefill link. It fills the message box and stops: only the user can press send."""
    digits = phone_digits(phone)
    q = {"phone": digits, "text": text} if digits else {"text": text}
    return "https://web.whatsapp.com/send?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)


# ================================================================ client lookup and actions

def find_client(invoices: list[dict], name: str) -> list[str]:
    """Distinct client names (as stored) that match `name`: exact first, then whole-word, then substring."""
    n = norm(name)
    if not n:
        return []
    names = list(dict.fromkeys(i["client"] for i in invoices if i["client"]))
    for test in (lambda c: norm(c) == n, lambda c: n in norm(c).split(), lambda c: n in norm(c)):
        hit = [c for c in names if test(c)]
        if hit:
            return hit
    return []


def mark_paid(invoice_nos: list[str], when: dt.date | None = None, own: str | None = None) -> int:
    when = when or dt.date.today()
    con = open_own(own)
    try:
        with con:
            for no in invoice_nos:
                con.execute("INSERT OR REPLACE INTO payments(invoice_no, paid_at) VALUES (?, ?)", (no, when.isoformat()))
    finally:
        con.close()
    return len(invoice_nos)


def undo_paid(invoice_nos: list[str], own: str | None = None) -> int:
    con = open_own(own)
    try:
        with con:
            return sum(con.execute("DELETE FROM payments WHERE invoice_no = ?", (no,)).rowcount for no in invoice_nos)
    finally:
        con.close()


def prior_chases(client: str, own: str | None = None) -> int:
    con = open_own(own)
    try:
        return con.execute("SELECT COUNT(*) FROM chases WHERE client = ?", (norm(client),)).fetchone()[0]
    finally:
        con.close()


def log_chase(client: str, level: int, lang: str, total: float, own: str | None = None) -> None:
    con = open_own(own)
    try:
        with con:
            con.execute("INSERT INTO chases(client, at, level, lang, total) VALUES (?,?,?,?,?)",
                        (norm(client), dt.datetime.now().isoformat(timespec="seconds"), level, lang, total))
    finally:
        con.close()


def draft_chase(name: str, invoices: list[dict], cfg: dict, lang: str | None = None, today: dt.date | None = None,
                own: str | None = None) -> dict:
    """Everything for one chase, nothing done yet: {client, phone, lang, level, text, url, total, days, ...}."""
    today = today or dt.date.today()
    hits = find_client(invoices, name)
    if not hits:
        raise ReceivablesError(f"I don't see any open invoices for {name}")
    if len(hits) > 1:
        raise ReceivablesError("That matches " + ", ".join(hits[:4]) + ". Which one?")
    client = hits[0]
    over = [i for i in invoices if norm(i["client"]) == norm(client) and days_overdue(i, today) >= 1]
    if not over:
        raise ReceivablesError(f"{client} has nothing overdue yet")
    over.sort(key=lambda i: i["due"])
    days = max(days_overdue(i, today) for i in over)
    level = escalation_level(days, prior_chases(client, own))
    lang = lang or pick_lang("", str(cfg.get("chase_language") or "en"))
    vpa, biz = str(cfg.get("upi_id") or ""), str(cfg.get("business_name") or "")
    text = build_message(client, over, level, lang, vpa=vpa, payee=biz, sender=biz, today=today)
    phone = next((i["phone"] for i in over if i["phone"]), "")
    return {"client": client, "phone": phone, "lang": lang, "level": level, "text": text,
            "url": whatsapp_url(phone, text), "total": sum(i["amount"] for i in over), "days": days,
            "no_upi": not valid_vpa(vpa), "no_phone": not phone_digits(phone)}


# ================================================================ the words

RULES: list[tuple[re.Pattern, callable]] = []
LANGS = r"(english|hinglish|hindi)"


def _rule(pattern: str):
    def deco(fn):
        RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@_rule(r"^(?:who (?:all )?owes me(?: any)?(?: money)?|(?:show |list )?(?:my )?(?:overdue|unpaid|pending|outstanding) "
       r"(?:invoices?|payments?|dues|money|receivables)|who hasn'?t paid(?: me)?|(?:show )?(?:my )?receivables|"
       r"payments? (?:due|pending|overdue))\??$")
def _owes(m):
    return {"do": "owes"}


@_rule(r"^(?:mark|set)\s+(?:invoice\s+|inv\.?\s+)?(.+?)\s+(?:as\s+)?(?:paid|received)$"
       r"|^(?:got|received)\s+(?:the\s+)?payment\s+(?:from|for)\s+(.+)$|^(.+?)\s+(?:has|have)\s+paid(?:\s+me)?$")
def _paid(m):
    who = (m.group(1) or m.group(2) or m.group(3) or "").strip()
    if not who or who.lower() in ("i", "he", "she", "they", "it", "that", "this", "me", "you", "we"):
        return None
    return {"do": "paid", "who": who}


@_rule(r"^undo\s+(?:the\s+)?(?:paid|payment)(?:\s+(?:for|of|from))?\s+(?:invoice\s+)?(.+)$"
       r"|^(?:mark|set)\s+(?:invoice\s+)?(.+?)\s+(?:as\s+)?unpaid$")
def _unpaid(m):
    return {"do": "unpaid", "who": (m.group(1) or m.group(2)).strip()}


@_rule(r"^(?:chase|nudge|dun)\s+(?:up\s+)?(.+)$|^(?:send\s+|draft\s+|write\s+)?(?:a\s+)?(?:payment\s+)?reminder\s+(?:to|for)\s+(.+)$"
       r"|^remind\s+(.+?)\s+to\s+pay(?:\s+(?:me|up))?(.*)$")
def _chase(m):
    who = (m.group(1) or m.group(2) or m.group(3) or "").strip()
    tail = m.group(4) or ""
    lm = re.search(r"\s+(?:in|on|using|with)\s+(?:the\s+)?" + LANGS + r"(?:\s+version)?$", (who + " " + tail).strip(), re.I)
    lang = lm.group(1) if lm else ""
    who = re.sub(r"\s+(?:in|on|using|with)\s+(?:the\s+)?" + LANGS + r"(?:\s+version)?$", "", who, flags=re.I)
    who = re.sub(r"\s+(?:for|about)\s+(?:the\s+)?(?:payment|money|dues?|invoices?)$", "", who, flags=re.I).strip()
    if not who or re.fullmatch(r"(?:me|myself|us|up)", who, re.I):
        return None
    return {"do": "chase", "who": who, "lang": lang}


@_rule(r"^(?:my\s+)?(?:daily|morning)\s+(?:brief|briefing|summary)$|^(?:overdue|money)\s+(?:brief|summary)$")
def _brief(m):
    return {"do": "brief"}


LABELS = {"owes": "Who owes you", "paid": "Marking paid", "unpaid": "Undoing paid", "chase": "Drafting a reminder",
          "brief": "Daily brief"}


def match(text: str) -> tuple[str, dict] | None:
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    for rx, fn in RULES:
        m = rx.match(t)
        if m:
            args = fn(m)
            if args:
                return LABELS[args["do"]], args
    return None


# ================================================================ doing it

def _items(clients: list[dict]) -> list[str]:
    return [f"{c['client']}: {inr(c['amount'])}, {c['oldest_days']} days"
            + (f" ({len(c['invoices'])} invoices)" if len(c["invoices"]) > 1 else "") for c in clients[:8]]


def run(a: dict, emit, bridge=None, opener=None, today: dt.date | None = None, cfg: dict | None = None,
        own: str | None = None, source: str | None = None) -> str:
    """Do one receivables command. `bridge` (Nimbus's browser bridge) opens the prefilled WhatsApp Web page in a new
    tab; without it `opener(url)` is used (the system browser). Nothing here ever sends a message."""
    cfg = cfg if cfg is not None else _config()
    today = today or dt.date.today()
    do = a["do"]

    def say(msg: str) -> str:
        emit("say", msg)
        return msg

    try:
        everything = load(cfg, own, source, include_paid=True)
    except ReceivablesError as e:
        return say(str(e))
    except (sqlite3.Error, OSError) as e:
        return say(f"I couldn't read the invoice database ({e})")
    invs = [i for i in everything if not i["paid"]]

    if do in ("owes", "brief"):
        ag = ageing(invs, today)
        line = brief_line(invs, today)
        if not line:
            text = "Nobody owes you anything overdue" + ("" if invs else ". No open invoices found")
            emit("card", {"type": "info", "icon": "payments", "title": "All clear", "text": text})
            return say(text)
        buckets = [f"{n}: {inr(b['amount'])} ({b['count']})" for n, b in ag["buckets"].items() if b["count"]]
        if do == "owes":
            emit("card", {"type": "notes", "title": line, "items": _items(ag["clients"]) + buckets})
        else:
            emit("card", {"type": "info", "icon": "payments", "title": line, "text": "; ".join(buckets)})
        return say(line)

    if do in ("paid", "unpaid"):
        who = a["who"]
        pool = invs if do == "paid" else [i for i in everything if i["paid"]]
        by_no = [i for i in pool if i["no"] and norm(i["no"]) == norm(who)]
        if by_no:
            chosen, label = by_no, by_no[0]["no"]
        else:
            hits = find_client(pool, who)
            if not hits:
                return say(f"I can't find {'an open' if do == 'paid' else 'a paid'} invoice for {who}")
            if len(hits) > 1:
                return say("That matches " + ", ".join(hits[:4]) + ". Which one?")
            chosen = [i for i in pool if norm(i["client"]) == norm(hits[0])]
            label = hits[0]
            if do == "paid" and len(chosen) > 1:
                return say(f"{label} has {len(chosen)} open invoices ({_inv_list(chosen)}). "
                           "Say which invoice number to mark paid.")
        nos = [i["no"] for i in chosen]
        if do == "paid":
            mark_paid(nos, today, own)
            msg = f"Marked {label} paid ({inr(sum(i['amount'] for i in chosen))}). Say \"undo paid {label}\" to reverse it"
        else:
            undo_paid(nos, own)
            msg = f"{label} is open again"
        left = brief_line(load(cfg, own, source), today) or "Nothing overdue now"
        emit("card", {"type": "info", "icon": "payments", "title": msg.split(". ")[0], "text": left})
        return say(msg)

    if do == "chase":
        lang = pick_lang(a["lang"], "en") if a.get("lang") else None
        try:
            d = draft_chase(a["who"], invs, cfg, lang, today, own)
        except ReceivablesError as e:
            return say(str(e))
        opened = False
        try:
            if bridge is not None and getattr(bridge, "up", False):
                bridge.call("navigate", url=d["url"], newTab=True, timeout=25)  # fills the box; never types or sends
                opened = True
            elif opener is not None:
                opener(d["url"])
                opened = True
        except Exception:  # noqa: BLE001  (a closed browser must not lose the draft)
            opened = False
        log_chase(d["client"], d["level"], d["lang"], d["total"], own)
        tone = ("friendly nudge", "firm reminder", "formal notice", "final notice")[d["level"]]
        notes = []
        if d["no_phone"]:
            notes.append("No phone number on the invoice, so pick the chat yourself.")
        if d["no_upi"]:
            notes.append('Add "upi_id" to the Nimbus config to include a payment link.')
        emit("card", {"type": "notes", "title": f"Reminder for {d['client']}: {inr(d['total'])}, {d['days']} days",
                      "items": [d["text"]] + notes})
        msg = (f"Draft for {d['client']} is ready in WhatsApp Web ({tone}, {LANG_NAMES[d['lang']]}). "
               "I haven't sent it. Check it and press send" if opened else
               f"Draft for {d['client']} is on the card ({tone}). I couldn't open WhatsApp Web, so copy it across. "
               "I haven't sent anything")
        say(msg)
        return msg + "\n" + d["text"]

    raise ValueError(do)
