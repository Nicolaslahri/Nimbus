"""Subscriptions finder, categoriser and budget alerts.

Reads the bank-statement transactions that the statement importer keeps in SQLite (read-only: this module never
writes to that database) and works out:

* a category for every merchant: your own rules first ("Swiggy is Food" saves one), then built-in keyword rules,
  then the category already stored with the transaction, then one batched question to the model for the leftovers;
* recurring charges (same merchant, similar amount, regular interval): monthly and yearly cost, the next renewal,
  duplicates (two services of one kind, or one service charged twice) and price hikes;
* category budgets with 80 % and 100 % alerts, once per month each, and spending anomalies for the daily brief.

Our own state (rules, budgets, categories the model chose, alerts already sent) lives in
<config dir>/finance_insights.json, chmod 600. Nothing here sends anything anywhere except the merchant names
(never amounts or account numbers) that go to the model fallback, and only when a model function is plugged in.

The statement table is found by name and its columns by common aliases, because the importer's schema may grow:
see ``read_transactions``. Spending is a negative amount, a "debit"/"DR" type, or a value in a debit column.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import statistics
import sys
import threading
from collections import defaultdict

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    STATE_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

SETTINGS_NAME = "finance_insights.json"
DEFAULT_DB_NAME = "finance.sqlite"
LOCK = threading.Lock()

CATEGORIES = ["Food", "Groceries", "Transport", "Shopping", "Bills", "Rent", "Entertainment", "Subscriptions",
              "Health", "Travel", "Education", "Fuel", "Insurance", "Investments", "Cash", "Transfers", "Income",
              "Other"]

# Set by the daemon: llm(prompt) -> text. Without it unknown merchants stay "Other".
LLM = None
# Set by the daemon: add_reminder(at_epoch, label) and notify(title, body). quick.py provides both.
ADD_REMINDER = None
NOTIFY = None


# ================================================================ settings (rules, budgets, alert memory)

def settings_path() -> str:
    return os.environ.get("NIMBUS_FINANCE_SETTINGS") or os.path.join(CONFIG_DIR, SETTINGS_NAME)


def db_path() -> str:
    return os.environ.get("NIMBUS_FINANCE_DB") or os.path.join(STATE_DIR, DEFAULT_DB_NAME)


def _blank() -> dict:
    return {"rules": {}, "llm_cache": {}, "budgets": {}, "alerts_sent": {}, "dismissed": [], "reminded": {}}


def load_settings(path: str | None = None) -> dict:
    path = path or settings_path()
    s = _blank()
    try:
        with open(path, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in s})
    except (OSError, ValueError):
        pass
    return s


def save_settings(s: dict, path: str | None = None) -> None:
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1, sort_keys=True)
    try:
        os.chmod(tmp, 0o600)  # no-op on Windows, where the profile folder is already per-user
    except OSError:
        pass
    os.replace(tmp, path)


# ================================================================ reading the statement database

_ALIASES = {
    "date": ("date", "txn_date", "transaction_date", "posted", "posted_at", "booking_date", "value_date", "ts"),
    "desc": ("merchant", "description", "narration", "payee", "details", "particulars", "memo", "name"),
    "amount": ("amount", "amt", "value"),
    "debit": ("debit", "withdrawal", "withdrawals", "dr"),
    "credit": ("credit", "deposit", "deposits", "cr"),
    "type": ("type", "txn_type", "direction", "dr_cr", "kind"),
    "category": ("category", "cat"),
}
_TABLES = ("transactions", "txns", "transaction", "statement_lines", "entries")


def _pick(cols: list[str], key: str) -> str | None:
    low = {c.lower(): c for c in cols}
    for a in _ALIASES[key]:
        if a in low:
            return low[a]
    return None


def parse_date(v) -> dt.date | None:
    if isinstance(v, (int, float)):
        try:
            return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v).date()
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(v, str):
        return None
    v = v.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y",
                "%d/%m/%y", "%d-%m-%y"):
        try:
            return dt.datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    try:
        return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _num(v) -> float:
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(re.sub(r"[^\d.\-]", "", str(v)) or 0)
    except ValueError:
        return 0.0


def read_transactions(path: str | None = None, table: str | None = None) -> list[dict]:
    """Spending rows only, oldest first: {date, desc, amount (positive), category}. Never writes to the database."""
    path = path or db_path()
    if not os.path.exists(path):
        return []
    con = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute("select name from sqlite_master where type in ('table','view')")]
        tbl = table or next((n for t in _TABLES for n in names if n.lower() == t), None)
        if not tbl:
            return []
        cur = con.execute(f'select * from "{tbl}"')
        cols = [d[0] for d in cur.description]
        c = {k: _pick(cols, k) for k in _ALIASES}
        if not (c["date"] and c["desc"] and (c["amount"] or c["debit"])):
            return []
        out = []
        for row in cur.fetchall():
            r = dict(zip(cols, row))
            day = parse_date(r[c["date"]])
            if not day:
                continue
            spend = 0.0
            if c["debit"] and (c["credit"] or not c["amount"]):
                spend = abs(_num(r[c["debit"]]))
            else:
                amt = _num(r[c["amount"]])
                kind = str(r[c["type"]] or "").lower() if c["type"] else ""
                if kind.startswith(("cr", "in", "dep")):
                    spend = 0.0
                elif kind.startswith(("dr", "deb", "out", "with")):
                    spend = abs(amt)
                else:
                    spend = -amt if amt < 0 else 0.0
            if spend <= 0:
                continue
            out.append({"date": day, "desc": str(r[c["desc"]] or ""), "amount": round(spend, 2),
                        "category": str(r[c["category"]] or "") if c["category"] else ""})
        out.sort(key=lambda t: t["date"])
        return out
    finally:
        con.close()


# ================================================================ merchants and categories

_TWO_WORD = {"amazon", "apple", "google", "youtube", "microsoft", "disney", "prime", "jio", "air", "indian", "star", "hdfc", "icici"}
_NOISE = re.compile(r"\b(com|net|upi|pos|ach|nach|neft|imps|rtgs|ecs|emi|ref|txn|debit|dr|payment|paid|purchase|card|"
                    r"online|to|at|via|pvt|ltd|limited|inc|llc|www|com|in|co|mandate|autopay|si)\b", re.I)


def merchant_key(desc: str) -> str:
    """Stable merchant name from a messy statement line: 'UPI/412345/NETFLIX.COM/Mumbai' -> 'netflix'."""
    d = desc.lower()
    d = re.sub(r"\S+@\S+", " ", d)                      # upi handles
    d = re.sub(r"[*/\\|_\-.,:;#()\[\]]", " ", d)
    d = re.sub(r"\b\w*\d\w*\b", " ", d)                 # reference numbers and ids
    d = _NOISE.sub(" ", d)
    words = [w for w in d.split() if len(w) > 1]
    if not words:
        return desc.strip().lower()[:20]
    # one word is the brand ("swiggy bangalore" -> "swiggy"); these brands sell several things, so keep two
    return " ".join(words[:2] if words[0] in _TWO_WORD and len(words) > 1 else words[:1])


_BUILTIN = [
    ("Subscriptions", r"netflix|spotify|hotstar|prime video|amazon prime|youtube (?:premium|music)|apple (?:music|one|tv)|"
                      r"disney|zee5|sonyliv|jiocinema|audible|icloud|google one|chatgpt|openai|anthropic|claude|notion|"
                      r"dropbox|adobe|microsoft 365|canva|github|linkedin|duolingo|medium|substack"),
    ("Food", r"swiggy|zomato|dominos|domino|mcdonald|kfc|starbucks|cafe|restaurant|pizza|burger|eatsure|barbeque|dunzo food"),
    ("Groceries", r"bigbasket|blinkit|zepto|instamart|dmart|grofers|jiomart|supermarket|grocery|more retail|reliance fresh"),
    ("Transport", r"uber|ola|rapido|metro|irctc|redbus|namma|bmtc|fastag|cab"),
    ("Fuel", r"petrol|diesel|fuel|hpcl|bpcl|iocl|indian oil|shell"),
    ("Shopping", r"amazon|flipkart|myntra|ajio|nykaa|meesho|ikea|decathlon|croma"),
    ("Bills", r"electricity|bescom|tneb|water bill|broadband|airtel|jio|vodafone|vi prepaid|bsnl|act fibernet|gas bill|recharge"),
    ("Rent", r"\brent\b|nobroker|landlord"),
    ("Health", r"pharmacy|apollo|medplus|1mg|pharmeasy|hospital|clinic|diagnostic|practo|cult\.?fit|gym"),
    ("Insurance", r"insurance|lic\b|hdfc life|icici pru|star health"),
    ("Investments", r"zerodha|groww|upstox|mutual fund|sip\b|coin|kuvera|ppf|nps"),
    ("Entertainment", r"bookmyshow|pvr|inox|steam|playstation|xbox|nintendo"),
    ("Travel", r"makemytrip|goibibo|airbnb|booking com|indigo|air india|vistara|cleartrip|hotel|oyo"),
    ("Education", r"udemy|coursera|byju|unacademy|school|college|tuition"),
    ("Cash", r"atm|cash withdrawal|cash wdl"),
]
_BUILTIN_RX = [(c, re.compile(p, re.I)) for c, p in _BUILTIN]

_CANON = {c.lower(): c for c in CATEGORIES}


def canonical_category(name: str) -> str:
    n = name.strip().lower()
    n = {"subscription": "subscriptions", "groceries": "groceries", "grocery": "groceries", "eating out": "food",
         "dining": "food", "bill": "bills", "utilities": "bills", "health care": "health",
         "medical": "health", "travelling": "travel", "taxi": "transport", "petrol": "fuel"}.get(n, n)
    return _CANON.get(n, name.strip().title())


def builtin_category(desc: str) -> str:
    for cat, rx in _BUILTIN_RX:
        if rx.search(desc):
            return cat
    return ""


def add_rule(merchant: str, category: str, settings: dict | None = None, path: str | None = None) -> str:
    """'Swiggy is Food': remember it for every past and future transaction of that merchant."""
    key = merchant_key(merchant) or merchant.strip().lower()
    cat = canonical_category(category)
    with LOCK:
        s = settings if settings is not None else load_settings(path)
        s["rules"][key] = cat
        s["llm_cache"].pop(key, None)
        save_settings(s, path)
    return cat


def categorize(txns: list[dict], settings: dict | None = None, use_llm: bool = True, path: str | None = None) -> dict[str, str]:
    """Category per merchant key, for the merchants that appear in ``txns``.
    Order: your rule, built-in keywords, category stored with the transaction, earlier model answer, model batch."""
    s = settings if settings is not None else load_settings(path)
    stored: dict[str, str] = {}
    sample: dict[str, str] = {}
    for t in txns:
        k = merchant_key(t["desc"])
        sample.setdefault(k, t["desc"])
        if t.get("category"):
            stored.setdefault(k, t["category"])
    result: dict[str, str] = {}
    pending: list[str] = []
    for k, desc in sample.items():
        if k in s["rules"]:
            result[k] = s["rules"][k]
        elif builtin_category(desc) or builtin_category(k):
            result[k] = builtin_category(desc) or builtin_category(k)
        elif stored.get(k) and stored[k].lower() not in ("", "uncategorized", "uncategorised", "other"):
            result[k] = canonical_category(stored[k])
        elif k in s["llm_cache"]:
            result[k] = s["llm_cache"][k]
        else:
            pending.append(k)
    if pending and use_llm and LLM:
        answers = _ask_model(pending, sample)
        if answers:
            with LOCK:
                s["llm_cache"].update(answers)
                save_settings(s, path)
            for k in pending:
                if k in answers:
                    result[k] = answers[k]
    for k in pending:
        result.setdefault(k, "Other")
    return result


def _ask_model(keys: list[str], sample: dict[str, str]) -> dict[str, str]:
    """One batched question (merchant names only, 60 at a time). Bad or partial answers are simply ignored."""
    out: dict[str, str] = {}
    for i in range(0, len(keys), 60):
        chunk = keys[i:i + 60]
        lines = "\n".join(f"{n + 1}. {sample[k][:60]}" for n, k in enumerate(chunk))
        prompt = ("Categorise each merchant from a bank statement into exactly one of: " + ", ".join(CATEGORIES) +
                  ".\nReply with only a JSON object mapping the number to the category, like {\"1\": \"Food\"}.\n" + lines)
        try:
            text = LLM(prompt)
            m = re.search(r"\{.*\}", text or "", re.S)
            data = json.loads(m.group(0)) if m else {}
        except Exception:
            continue
        for n, k in enumerate(chunk):
            v = data.get(str(n + 1))
            if isinstance(v, str) and v.strip().lower() in _CANON:
                out[k] = _CANON[v.strip().lower()]
    return out


# ================================================================ recurring charges

_PERIODS = [("weekly", 7, 1), ("fortnightly", 14, 2), ("monthly", 30.4, 4), ("quarterly", 91.3, 8),
            ("half-yearly", 182.6, 12), ("yearly", 365.25, 20)]  # name, days, tolerance in days
_PER_YEAR = {"weekly": 52.18, "fortnightly": 26.09, "monthly": 12, "quarterly": 4, "half-yearly": 2, "yearly": 1}

# services of one kind: paying for two of a group is flagged as a possible duplicate
GROUPS = {
    "video streaming": r"netflix|hotstar|prime video|amazon prime|disney|zee5|sonyliv|jiocinema|apple tv",
    "music streaming": r"spotify|youtube music|apple music|gaana|wynk|jiosaavn",
    "cloud storage": r"icloud|google one|dropbox|onedrive",
    "AI assistant": r"chatgpt|openai|anthropic|claude|gemini|perplexity",
}


def _period_of(median_gap: float, gaps: list[int]) -> str | None:
    for name, days, tol in _PERIODS:
        if abs(median_gap - days) <= tol and sum(abs(g - days) <= tol * 1.5 for g in gaps) >= max(1, int(len(gaps) * 0.7)):
            return name
    return None


def detect_recurring(txns: list[dict], min_occurrences: int = 3, amount_tolerance: float = 0.15,
                     today: dt.date | None = None) -> list[dict]:
    """Charges that repeat: same merchant, amounts within ``amount_tolerance`` of the median, and a steady interval.
    Yearly charges need only two hits. A price hike shows as ``hike`` when the newest charge is 3 %+ above the median
    of the ones before it. Charges long overdue (three periods without a hit) are marked ``active: False``."""
    today = today or dt.date.today()
    by: dict[str, list[dict]] = defaultdict(list)
    for t in txns:
        by[merchant_key(t["desc"])].append(t)
    found = []
    for key, rows in by.items():
        rows = sorted(rows, key=lambda t: t["date"])
        # collapse same-day duplicates for the interval maths but remember them
        dates = sorted({r["date"] for r in rows})
        if len(dates) < 2:
            continue
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        gaps = [g for g in gaps if g > 0]
        if not gaps:
            continue
        period = _period_of(statistics.median(gaps), gaps)
        if not period:
            continue
        if len(dates) < (2 if period in ("yearly", "half-yearly") else min_occurrences):
            continue
        amounts = [r["amount"] for r in rows]
        med = statistics.median(amounts)
        base = [r for r in rows if abs(r["amount"] - med) <= med * amount_tolerance]
        # a price hike moves the amount past the tolerance: judge the steady part, then look at the tail
        last = rows[-1]
        earlier = [r["amount"] for r in rows[:-1]]
        hike = None
        if len(earlier) >= 2:
            prev = statistics.median(earlier)
            if last["amount"] >= prev * 1.03 and last["amount"] <= prev * 2.5:
                hike = {"from": prev, "to": last["amount"], "pct": round((last["amount"] / prev - 1) * 100, 1)}
        if not hike and len(base) < max(2, int(len(rows) * 0.7)):
            continue
        if hike and len(base) < max(2, int(len(rows) * 0.5)):
            continue
        amount = last["amount"]
        days = dict((n, d) for n, d, _ in _PERIODS)[period]
        nxt = last["date"] + dt.timedelta(days=round(days))
        overdue = (today - last["date"]).days > days * 3
        per_year = _PER_YEAR[period]
        found.append({
            "merchant": key, "name": key.title(), "period": period, "amount": amount, "count": len(dates),
            "monthly": round(amount * per_year / 12, 2), "yearly": round(amount * per_year, 2),
            "last": last["date"], "next": nxt, "active": not overdue, "hike": hike,
            "sample": last["desc"],
        })
    found.sort(key=lambda s: -s["monthly"])
    return found


def find_duplicates(subs: list[dict], txns: list[dict] | None = None) -> list[dict]:
    """Two active services of one kind, or one service charged twice within a short window."""
    out = []
    active = [s for s in subs if s["active"]]
    for group, pat in GROUPS.items():
        rx = re.compile(pat, re.I)
        hit = [s for s in active if rx.search(s["merchant"]) or rx.search(s["sample"])]
        if len(hit) > 1:
            out.append({"kind": "same-type", "group": group, "merchants": [s["name"] for s in hit],
                        "monthly": round(sum(s["monthly"] for s in hit), 2)})
    if txns:
        seen: dict[tuple, dt.date] = {}
        names = {s["merchant"] for s in active}
        for t in txns:
            k = merchant_key(t["desc"])
            if k not in names:
                continue
            key = (k, t["amount"])
            sub = next(s for s in active if s["merchant"] == k)
            window = max(3, int({"weekly": 7, "fortnightly": 14}.get(sub["period"], 30) / 2))
            if key in seen and (t["date"] - seen[key]).days < window and (t["date"] - seen[key]).days >= 0:
                out.append({"kind": "double-charge", "merchants": [sub["name"]], "amount": t["amount"],
                            "dates": [seen[key], t["date"]]})
            seen[key] = t["date"]
    return out


def subscription_report(txns: list[dict] | None = None, today: dt.date | None = None, path: str | None = None) -> dict:
    txns = read_transactions() if txns is None else txns
    subs = detect_recurring(txns, today=today)
    s = load_settings(path)
    subs = [x for x in subs if x["merchant"] not in s["dismissed"]]
    live = [x for x in subs if x["active"]]
    return {"subs": subs, "monthly": round(sum(x["monthly"] for x in live), 2),
            "yearly": round(sum(x["yearly"] for x in live), 2),
            "duplicates": find_duplicates(subs, txns), "hikes": [x for x in live if x["hike"]]}


def dismiss(merchant: str, path: str | None = None) -> None:
    """Not a subscription (a rent payment, say): stop listing it."""
    key = merchant_key(merchant) or merchant.strip().lower()
    with LOCK:
        s = load_settings(path)
        if key not in s["dismissed"]:
            s["dismissed"].append(key)
        save_settings(s, path)


# ================================================================ renewal reminders

def plan_reminders(report: dict, days_before: int = 2, now: dt.datetime | None = None, hour: int = 9) -> list[dict]:
    """One reminder per active subscription whose renewal is still ahead: ``days_before`` days earlier at 9:00.
    A subscription renewing tomorrow is reminded this morning if that time is still ahead, else skipped."""
    now = now or dt.datetime.now()
    out = []
    for s in report["subs"]:
        if not s["active"]:
            continue
        at = dt.datetime.combine(s["next"] - dt.timedelta(days=days_before), dt.time(hour))
        if at <= now:
            continue
        out.append({"merchant": s["merchant"], "at": at, "renews": s["next"],
                    "label": f"{s['name']} renews {s['next'].strftime('%d %b')}: {fmt_money(s['amount'])}"})
    return out


def create_reminders(days_before: int = 2, now: dt.datetime | None = None, path: str | None = None,
                     report: dict | None = None) -> list[dict]:
    """Schedule the planned reminders through the daemon's reminder store, skipping ones already made for that renewal."""
    if not ADD_REMINDER:
        raise RuntimeError("reminders are not available here")
    report = report or subscription_report(path=path)
    made = []
    with LOCK:
        s = load_settings(path)
        for p in plan_reminders(report, days_before, now):
            tag = f"{p['merchant']}@{p['renews'].isoformat()}"
            if tag in s["reminded"]:
                continue
            ADD_REMINDER(p["at"].timestamp(), p["label"])
            s["reminded"][tag] = p["at"].isoformat()
            made.append(p)
        s["reminded"] = {k: v for k, v in s["reminded"].items() if v >= (dt.datetime.now() - dt.timedelta(days=400)).isoformat()}
        save_settings(s, path)
    return made


# ================================================================ budgets and alerts

def fmt_money(v: float) -> str:
    return f"₹{v:,.0f}" if abs(v - round(v)) < 0.005 else f"₹{v:,.2f}"


def set_budget(category: str, amount: float, path: str | None = None) -> str:
    if amount <= 0:
        raise ValueError("a budget needs an amount above zero")
    cat = canonical_category(category)
    with LOCK:
        s = load_settings(path)
        s["budgets"][cat] = round(float(amount), 2)
        save_settings(s, path)
    return cat


def remove_budget(category: str, path: str | None = None) -> bool:
    cat = canonical_category(category)
    with LOCK:
        s = load_settings(path)
        gone = s["budgets"].pop(cat, None) is not None
        save_settings(s, path)
    return gone


def month_spend(txns: list[dict], cats: dict[str, str], month: str) -> dict[str, float]:
    """Spend per category for 'YYYY-MM'."""
    spend: dict[str, float] = defaultdict(float)
    for t in txns:
        if t["date"].strftime("%Y-%m") == month:
            spend[cats.get(merchant_key(t["desc"]), "Other")] += t["amount"]
    return {k: round(v, 2) for k, v in spend.items()}


def budget_status(txns: list[dict] | None = None, today: dt.date | None = None, path: str | None = None) -> list[dict]:
    today = today or dt.date.today()
    txns = read_transactions() if txns is None else txns
    s = load_settings(path)
    cats = categorize(txns, s, path=path)
    spend = month_spend(txns, cats, today.strftime("%Y-%m"))
    out = []
    for cat, limit in sorted(s["budgets"].items()):
        spent = spend.get(cat, 0.0)
        out.append({"category": cat, "limit": limit, "spent": spent, "pct": round(spent / limit * 100, 1),
                    "left": round(limit - spent, 2)})
    return out


def check_alerts(txns: list[dict] | None = None, today: dt.date | None = None, path: str | None = None,
                 notify: bool = True) -> list[dict]:
    """Budgets that crossed 80 % or 100 % this month and have not been announced yet. Each level fires once a month."""
    today = today or dt.date.today()
    month = today.strftime("%Y-%m")
    fired = []
    with LOCK:
        s = load_settings(path)
        for b in budget_status(txns, today, path):
            for level in (100, 80):
                if b["pct"] >= level:
                    tag = f"{month}:{b['category']}:{level}"
                    if tag in s["alerts_sent"]:
                        break  # the higher level already announced covers the lower one
                    for lower in [x for x in (80, 100) if x <= level]:
                        s["alerts_sent"][f"{month}:{b['category']}:{lower}"] = True
                    msg = (f"{b['category']} budget used up: {fmt_money(b['spent'])} of {fmt_money(b['limit'])}"
                           if level == 100 else
                           f"{b['category']} budget at {int(b['pct'])}%: {fmt_money(b['spent'])} of {fmt_money(b['limit'])}")
                    fired.append({**b, "level": level, "message": msg})
                    break
        s["alerts_sent"] = {k: v for k, v in s["alerts_sent"].items() if k[:7] >= (today - dt.timedelta(days=62)).strftime("%Y-%m")}
        save_settings(s, path)
    if notify and NOTIFY:
        for a in fired:
            NOTIFY("Budget alert", a["message"])
    return fired


# ================================================================ anomalies and the daily brief

def find_anomalies(txns: list[dict], today: dt.date | None = None, days: int = 7, path: str | None = None) -> list[str]:
    """Plain-English flags for the last ``days``: a charge well above that merchant's usual, a first-time big charge,
    or a category running far above its three-month average."""
    today = today or dt.date.today()
    s = load_settings(path)
    cats = categorize(txns, s, use_llm=False, path=path)
    since = today - dt.timedelta(days=days)
    out = []
    history: dict[str, list[float]] = defaultdict(list)
    for t in txns:
        if t["date"] < since:
            history[merchant_key(t["desc"])].append(t["amount"])
    allamt = [t["amount"] for t in txns if t["date"] < since]
    typical = statistics.median(allamt) if allamt else 0
    for t in txns:
        if not (since <= t["date"] <= today):
            continue
        k = merchant_key(t["desc"])
        past = history.get(k, [])
        if len(past) >= 3 and t["amount"] > statistics.median(past) * 3 and t["amount"] - statistics.median(past) > 500:
            out.append(f"{k.title()} charged {fmt_money(t['amount'])}, about {t['amount'] / statistics.median(past):.0f}x your usual")
        elif not past and typical and t["amount"] > typical * 8 and t["amount"] >= 2000:
            out.append(f"New merchant {k.title()}: {fmt_money(t['amount'])}, much bigger than a normal charge")
    month = today.strftime("%Y-%m")
    prev = [(today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)]
    for _ in range(2):
        prev.append((prev[-1] - dt.timedelta(days=1)).replace(day=1))
    cur = month_spend(txns, cats, month)
    hist = [month_spend(txns, cats, d.strftime("%Y-%m")) for d in prev]
    frac = today.day / 30.0
    for cat, v in cur.items():
        vals = [h.get(cat, 0) for h in hist if h]
        avg = sum(vals) / len(vals) if vals and any(vals) else 0
        if avg and today.day >= 7 and v > avg * 1.5 and v > avg * frac * 1.5 + 500:
            out.append(f"{cat} is at {fmt_money(v)} this month against a usual {fmt_money(avg)} for the whole month")
    return out


def brief_lines(today: dt.date | None = None, path: str | None = None, txns: list[dict] | None = None) -> list[str]:
    """Lines for the daily brief: budgets near limit, renewals soon, anomalies. Empty when there is nothing to say
    or no statement data, so the brief stays quiet."""
    today = today or dt.date.today()
    try:
        txns = read_transactions() if txns is None else txns
    except sqlite3.Error:
        return []
    if not txns:
        return []
    lines = []
    for b in budget_status(txns, today, path):
        if b["pct"] >= 80:
            lines.append(f"{b['category']} budget at {int(b['pct'])}% ({fmt_money(b['spent'])} of {fmt_money(b['limit'])})")
    rep = subscription_report(txns, today, path)
    for s in rep["subs"]:
        if s["active"] and 0 <= (s["next"] - today).days <= 3:
            lines.append(f"{s['name']} renews {s['next'].strftime('%d %b')}: {fmt_money(s['amount'])}")
    for h in rep["hikes"]:
        lines.append(f"{h['name']} went up {h['hike']['pct']:g}% to {fmt_money(h['amount'])}")
    lines += find_anomalies(txns, today, path=path)
    return lines


# ================================================================ voice layer (called from quick.py)

DOS = ("subs_list", "subs_remind", "budget_set", "budget_status", "budget_remove", "category_rule", "subs_dismiss")


def parse_amount(text: str) -> float:
    t = text.lower().replace(",", "").replace("₹", "").replace("rs.", "").replace("rs", "").replace("rupees", "").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(k|thousand|lakh|lac|l)?$", t)
    if not m:
        raise ValueError(f"I didn't get the amount '{text}'")
    v = float(m.group(1))
    return v * {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lac": 1e5, "l": 1e5}.get(m.group(2) or "", 1)


def run(a: dict) -> dict | str:
    """Execute one voice command; returns what quick.run expects: a string or {"say", "card"}."""
    do = a["do"]
    if do == "category_rule":
        cat = add_rule(a["merchant"], a["category"])
        return {"say": f"Okay, {a['merchant'].strip().title()} is {cat}",
                "card": {"type": "info", "icon": "category", "title": cat, "text": f"{a['merchant'].strip().title()} saved as {cat}"}}
    if do == "budget_set":
        cat = set_budget(a["category"], parse_amount(a["amount"]))
        v = parse_amount(a["amount"])
        return {"say": f"{cat} budget set to {fmt_money(v)} a month. I'll warn you at 80 and 100 percent",
                "card": {"type": "info", "icon": "savings", "title": f"{cat}: {fmt_money(v)}/month", "text": "Alerts at 80% and 100%"}}
    if do == "budget_remove":
        cat = canonical_category(a["category"])
        return f"Removed the {cat} budget" if remove_budget(cat) else f"There was no {cat} budget"
    if do == "budget_status":
        rows = budget_status()
        if not rows:
            return {"say": "No budgets yet. Say, set a food budget of 5000",
                    "card": {"type": "info", "icon": "savings", "title": "No budgets", "text": "Say: set a food budget of 5000"}}
        items = [f"{b['category']}: {fmt_money(b['spent'])} of {fmt_money(b['limit'])} ({int(b['pct'])}%)" for b in rows]
        worst = max(rows, key=lambda b: b["pct"])
        return {"say": f"{worst['category']} is highest at {int(worst['pct'])} percent of its budget",
                "card": {"type": "notes", "title": "Budgets this month", "items": items}}
    if do == "subs_dismiss":
        dismiss(a["merchant"])
        return f"Okay, {a['merchant'].strip().title()} is not a subscription"
    rep = subscription_report()
    if do == "subs_remind":
        made = create_reminders(report=rep)
        return (f"Set {len(made)} renewal reminder{'s' if len(made) != 1 else ''}" if made
                else "No new renewals to remind you about")
    # subs_list
    live = [s for s in rep["subs"] if s["active"]]
    if not live:
        return {"say": "I found no recurring charges. Import a statement first",
                "card": {"type": "info", "icon": "autorenew", "title": "No subscriptions found", "text": "Import a statement first"}}
    items = [f"{s['name']}: {fmt_money(s['amount'])} {s['period']} ({fmt_money(s['monthly'])}/mo), next {s['next'].strftime('%d %b')}"
             + (f", up {s['hike']['pct']:g}%" if s["hike"] else "") for s in live[:8]]
    for d in rep["duplicates"]:
        items.append(("Possible duplicate: " + " and ".join(d["merchants"]) + f" ({d['group']})") if d["kind"] == "same-type"
                     else f"Charged twice: {d['merchants'][0]} {fmt_money(d['amount'])}")
    say = f"{len(live)} subscriptions, {fmt_money(rep['monthly'])} a month, {fmt_money(rep['yearly'])} a year"
    if rep["hikes"]:
        say += f". {rep['hikes'][0]['name']} went up"
    return {"say": say, "card": {"type": "notes", "title": f"Subscriptions: {fmt_money(rep['monthly'])}/mo", "items": items}}
