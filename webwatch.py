"""Web watcher: "watch this price, tell me under 5000", "tell me when this is back in stock", "tell me when this page
changes". Watchers live in SQLite, are polled on a timer, and raise a card plus a desktop notification when the
condition is met. Price watchers keep a history that the card draws as a sparkline.

Nimbus only ever READS pages here (GET). It never clicks, adds to a cart or buys anything.

Pages are fetched one of two ways, the first that works:
  1. the browser extension's hidden fetch (op "fetch": your cookies and your region, so logged-in and
     geo-priced pages work), when the extension is connected;
  2. plain HTTP from this PC.
Neither runs the page's JavaScript, so a price drawn only by script is not found; the watcher then says so
instead of watching nothing.

Layers, so each is testable alone:
  parse(text)            words -> action dict (or None)            used by quick.match
  extract_* / diff       page HTML -> price / stock / text          pure functions
  Store                  SQLite                                     tmp path in tests
  Engine                 create / list / stop / check / history     injectable fetcher, judge and notifier
  run(a, emit)           action dict -> {"say", "card"}             used by quick.run
"""
from __future__ import annotations

import difflib
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0 Nimbus-webwatch",
      "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en"}
MAX_BYTES = 2_000_000
DEFAULT_INTERVAL = 1800          # seconds between checks of one page
MIN_INTERVAL = 60                # never poll one page faster than this
HISTORY_CAP = 2000               # rows kept per watcher
SPARK_POINTS = 40


class WatchError(Exception):
    """Something to tell the user in plain words."""


# ================================================================ a tiny tolerant DOM

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SKIP_TEXT = {"script", "style", "noscript", "template", "svg", "head", "iframe"}


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent", "items")

    def __init__(self, tag: str, attrs: dict, parent: "Node | None") -> None:
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.kids: list[Node] = []
        self.items: list = []  # text (str) and child nodes, in page order

    @property
    def own_text(self) -> str:
        return " ".join(i for i in self.items if isinstance(i, str))

    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def text(self, skip: set[str] = SKIP_TEXT) -> str:
        if self.tag in skip:
            return ""
        out = [i if isinstance(i, str) else i.text(skip) for i in self.items]
        return re.sub(r"\s+", " ", " ".join(out)).strip()

    def walk(self):
        yield self
        for k in self.kids:
            yield from k.walk()

    def ancestors(self):
        n = self.parent
        while n:
            yield n
            n = n.parent


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root
        self.scripts: list[tuple[dict, str]] = []
        self._script: tuple[dict, list[str]] | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        n = Node(tag, a, self.cur)
        self.cur.kids.append(n)
        self.cur.items.append(n)
        if tag == "script":
            self._script = (a, [])
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        n = Node(tag, a, self.cur)
        self.cur.kids.append(n)
        self.cur.items.append(n)

    def handle_endtag(self, tag):
        if tag == "script" and self._script:
            self.scripts.append((self._script[0], "".join(self._script[1])))
            self._script = None
        n = self.cur
        while n and n.tag != tag:
            n = n.parent
        if n and n.parent:
            self.cur = n.parent

    def handle_data(self, data):
        if self._script is not None:
            self._script[1].append(data)
        else:
            self.cur.items.append(data)


def parse_html(src: str) -> tuple[Node, list[tuple[dict, str]]]:
    b = _Builder()
    try:
        b.feed(src)
        b.close()
    except Exception:  # noqa: BLE001  (a broken page still gets whatever parsed)
        pass
    return b.root, b.scripts


# ---------------------------------------------------------------- selectors: tag #id .class [attr] [attr=v], space and >

_COMPOUND = re.compile(r"([a-zA-Z][\w-]*|\*)?((?:[#.][\w-]+|\[[^\]]+\])*)")


def _compound(sel: str):
    m = _COMPOUND.fullmatch(sel)
    if not m or not sel:
        raise WatchError(f"I don't understand the selector '{sel}'")
    tag, rest = m.group(1), m.group(2)
    need = []
    for part in re.findall(r"[#.][\w-]+|\[[^\]]+\]", rest):
        if part[0] == "#":
            need.append(("id", "=", part[1:]))
        elif part[0] == ".":
            need.append(("class", "~", part[1:]))
        else:
            am = re.fullmatch(r"\[\s*([\w:-]+)\s*(?:([~^$*]?=)\s*[\"']?([^\"'\]]*)[\"']?)?\s*\]", part)
            if not am:
                raise WatchError(f"I don't understand the selector part '{part}'")
            need.append((am.group(1), am.group(2) or "?", am.group(3) or ""))
    return (tag.lower() if tag and tag != "*" else None), need


def _matches(n: Node, c) -> bool:
    tag, need = c
    if tag and n.tag != tag:
        return False
    for name, op, val in need:
        have = n.attrs.get(name)
        if op == "?":
            if have is None:
                return False
        elif op == "~":
            if val not in n.classes():
                return False
        elif have is None:
            return False
        elif op == "=" and have != val:
            return False
        elif op == "^=" and not have.startswith(val):
            return False
        elif op == "$=" and not have.endswith(val):
            return False
        elif op == "*=" and val not in have:
            return False
        elif op == "~=" and val not in have.split():
            return False
    return True


def select(root: Node, selector: str) -> list[Node]:
    """Nodes matching a simple CSS selector (compounds joined by ' ' or '>'; no commas or pseudo-classes)."""
    toks = re.findall(r">|[^\s>]+", selector.strip())
    if not toks or toks[0] == ">" or toks[-1] == ">":
        raise WatchError(f"I don't understand the selector '{selector}'")
    steps: list[tuple[str, tuple]] = []
    comb = " "
    for t in toks:
        if t == ">":
            comb = ">"
            continue
        steps.append((comb, _compound(t)))
        comb = " "
    hits = []
    for n in root.walk():
        if n.tag == "#root" or not _matches(n, steps[-1][1]):
            continue
        cur, ok = n, True
        for i in range(len(steps) - 1, 0, -1):
            comb, _ = steps[i]
            want = steps[i - 1][1]
            if comb == ">":
                cur = cur.parent
                if not cur or cur.tag == "#root" or not _matches(cur, want):
                    ok = False
                    break
            else:
                nxt = next((a for a in cur.ancestors() if a.tag != "#root" and _matches(a, want)), None)
                if not nxt:
                    ok = False
                    break
                cur = nxt
        if ok:
            hits.append(n)
    return hits


# ================================================================ prices

CUR = {"₹": "₹", "rs": "₹", "rs.": "₹", "inr": "₹", "$": "$", "usd": "$", "us$": "$", "€": "€", "eur": "€", "£": "£",
       "gbp": "£", "¥": "¥", "jpy": "¥", "aud": "A$", "cad": "C$"}
_MONEY = re.compile(r"(?P<pre>₹|Rs\.?|INR|US\$|USD|\$|€|EUR|£|GBP|¥|JPY|AUD|CAD)\s*(?P<n>\d[\d.,]*\d|\d)"
                    r"|(?P<n2>\d[\d.,]*\d|\d)\s*(?P<post>₹|€|£|Rs\.?|INR|USD|EUR|GBP)(?![A-Za-z])", re.I)


def parse_number(s: str) -> float | None:
    """'₹5,499.00' -> 5499.0, '1.299,99' -> 1299.99, '1,29,999' -> 129999.0, '4999' -> 4999.0."""
    s = re.sub(r"[^\d.,]", "", s or "").strip(".,")
    if not s:
        return None
    if "." in s and "," in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        other = "," if dec == "." else "."
        s = s.replace(other, "").replace(dec, ".")
    elif "," in s:
        parts = s.split(",")
        s = ("".join(parts[:-1]) + "." + parts[-1]) if len(parts) == 2 and len(parts[1]) in (1, 2) else "".join(parts)
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def money_in(text: str) -> list[tuple[float, str]]:
    out = []
    for m in _MONEY.finditer(text or ""):
        cur = (m.group("pre") or m.group("post") or "").lower().rstrip(".")
        v = parse_number(m.group("n") or m.group("n2"))
        if v is not None and v > 0:
            out.append((v, CUR.get(cur, CUR.get(cur + ".", ""))))
    return out


def fmt_money(v: float | None, cur: str = "") -> str:
    if v is None:
        return "?"
    s = f"{v:,.0f}" if abs(v - round(v)) < 0.005 else f"{v:,.2f}"
    return f"{cur}{s}" if cur and len(cur) <= 2 else (f"{s} {cur}".strip())


def _jsonld(scripts) -> list:
    out = []
    for a, body in scripts:
        if "ld+json" in a.get("type", ""):
            try:
                out.append(json.loads(body))
            except ValueError:
                continue

    def flat(x):
        if isinstance(x, list):
            for i in x:
                yield from flat(i)
        elif isinstance(x, dict):
            yield x
            for k in ("@graph", "offers", "itemListElement", "mainEntity"):
                if k in x:
                    yield from flat(x[k])
    return [d for o in out for d in flat(o)]


_AVAIL = {"instock": True, "limitedavailability": True, "onlineonly": True, "instoreonly": True, "preorder": False,
          "presale": False, "outofstock": False, "soldout": False, "discontinued": False, "backorder": False}


def _avail_of(v) -> bool | None:
    return _AVAIL.get(re.sub(r"[^a-z]", "", str(v).split("/")[-1].lower()))


def extract_price(src: str, selector: str = "", root: "Node | None" = None, scripts=None) -> tuple[float, str, str] | None:
    """(value, currency symbol, where it came from) or None. A selector wins; then structured data; then
    price-looking elements; then the first currency amount in the page text."""
    if root is None:
        root, scripts = parse_html(src)
    if selector:
        for n in select(root, selector):
            raw = n.attrs.get("content") or n.attrs.get("data-price") or n.text()
            v = parse_number(raw if n.attrs.get("content") or n.attrs.get("data-price") else _first_money_text(raw))
            if v is not None:
                return v, (money_in(n.text()) or [(0, "")])[0][1], "selector"
        return None
    cur_default = ""
    for d in _jsonld(scripts or []):
        t = str(d.get("@type", ""))
        if "Offer" in t or "Product" in t:
            for k in ("price", "lowPrice"):
                if k in d:
                    v = parse_number(str(d[k]))
                    if v:
                        c = str(d.get("priceCurrency", "")).lower()
                        return v, CUR.get(c, c.upper() if c else cur_default), "structured data"
    for n in root.walk():
        if n.tag == "meta":
            key = (n.attrs.get("property") or n.attrs.get("name") or n.attrs.get("itemprop") or "").lower()
            if key in ("product:price:amount", "og:price:amount", "price", "twitter:data1") and n.attrs.get("content"):
                v = parse_number(n.attrs["content"])
                if v:
                    cur = next((x.attrs.get("content", "") for x in root.walk() if x.tag == "meta" and (
                        x.attrs.get("property") or x.attrs.get("itemprop") or "").lower() in
                        ("product:price:currency", "og:price:currency", "pricecurrency")), "").lower()
                    return v, CUR.get(cur, cur.upper()), "meta tag"
    # elements that call themselves a price, skipping struck-through "was" prices
    best = None
    for n in root.walk():
        label = " ".join([n.attrs.get("itemprop", ""), n.attrs.get("id", ""), " ".join(n.classes())]).lower()
        if "price" not in label or any(w in label for w in ("old", "was", "mrp", "strike", "compare", "list-price", "original", "save")):
            continue
        if any(a.tag in ("s", "del", "strike") for a in n.ancestors()) or n.tag in ("s", "del", "strike"):
            continue
        raw = n.attrs.get("content") if n.attrs.get("itemprop") == "price" and n.attrs.get("content") else n.text()
        ms = money_in(raw) or ([(parse_number(raw), "")] if parse_number(raw) and len(raw) < 24 else [])
        if ms:
            cand = ms[0]
            if best is None or (cand[1] and not best[1]):
                best = cand
            if cand[1]:
                break
    if best and best[0]:
        return best[0], best[1], "price element"
    ms = money_in(visible_text(root))
    if ms:
        return ms[0][0], ms[0][1], "page text"
    return None


def _first_money_text(raw: str) -> str:
    ms = money_in(raw)
    if ms:
        return str(ms[0][0])
    return raw


# ================================================================ stock

OUT_WORDS = ("out of stock", "sold out", "currently unavailable", "temporarily unavailable", "notify me when",
             "email me when", "back in stock soon", "no longer available", "unavailable in your", "coming soon")
IN_WORDS = ("in stock", "add to cart", "add to bag", "add to basket", "buy now", "only a few left", "ships from",
            "available now", "order now")


def extract_stock(src: str, selector: str = "", root: "Node | None" = None, scripts=None) -> bool | None:
    """True / False when the page says, None when it does not."""
    if root is None:
        root, scripts = parse_html(src)
    if selector:
        text = " ".join(n.text() for n in select(root, selector)).lower()
        return _stock_words(text)
    for d in _jsonld(scripts or []):
        if "availability" in d:
            v = _avail_of(d["availability"])
            if v is not None:
                return v
    for n in root.walk():
        if n.attrs.get("itemprop") == "availability":
            v = _avail_of(n.attrs.get("href") or n.attrs.get("content") or n.text())
            if v is not None:
                return v
    return _stock_words(visible_text(root).lower())


def _stock_words(text: str) -> bool | None:
    if any(w in text for w in OUT_WORDS):
        return False
    if any(w in text for w in IN_WORDS):
        return True
    return None


# ================================================================ text and diffs

def visible_text(root: Node) -> str:
    return root.text()


def page_title(root: Node) -> str:
    for n in root.walk():
        if n.tag == "title":
            return n.text()[:120]
    for n in root.walk():
        if n.tag == "h1":
            return n.text()[:120]
    return ""


def snapshot(src: str, selector: str = "", root: "Node | None" = None) -> str:
    """The readable text of a page (or of the selected part), one sentence-ish line each, for diffing."""
    if root is None:
        root, _ = parse_html(src)
    if selector:
        text = "\n".join(n.text() for n in select(root, selector))
    else:
        body = next((n for n in root.walk() if n.tag == "body"), root)
        parts = []
        for n in body.walk():
            if n.tag in SKIP_TEXT or any(a.tag in SKIP_TEXT for a in n.ancestors()):
                continue
            t = n.own_text.strip()
            if t:
                parts.append(re.sub(r"\s+", " ", t))
        text = "\n".join(parts)
    return text[:30000]


def diff_lines(old: str, new: str) -> tuple[list[str], list[str]]:
    o, n = old.splitlines(), new.splitlines()
    added, removed = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += o[i1:i2]
        if tag in ("replace", "insert"):
            added += n[j1:j2]
    return added, removed


def describe_diff(added: list[str], removed: list[str], limit: int = 220) -> str:
    bits = []
    if added:
        bits.append("now: " + " | ".join(a[:90] for a in added[:3]))
    if removed:
        bits.append("was: " + " | ".join(r[:90] for r in removed[:3]))
    return "; ".join(bits)[:limit]


_NOISE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b|\b\d{4}-\d{2}-\d{2}\b|\b(?:rendered|generated|last updated|page loaded|"
                    r"cached|session|csrf|nonce|token)\b", re.I)


def _noisy(line: str) -> bool:
    """A line that only says what time it is (or similar): never worth an alert on its own."""
    return bool(_NOISE.search(line)) and len(line) < 80


def change_size(old: str, new: str) -> float:
    """0..1 share of the text that changed."""
    if not old and not new:
        return 0.0
    return 1.0 - difflib.SequenceMatcher(None, old, new, autojunk=True).ratio()


# ================================================================ fetching (read-only GET)

def fetch_http(url: str, timeout: float = 15) -> str:
    if not re.match(r"https?://", url, re.I):
        raise WatchError("only http and https pages can be watched")
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(MAX_BYTES)
            enc = r.headers.get_content_charset() or "utf-8"
    except OSError as e:
        if hasattr(e, "close"):
            e.close()
        raise WatchError(f"couldn't reach {urllib.parse.urlsplit(url).netloc or url}: {getattr(e, 'reason', e)}") from e
    return raw.decode(enc, "replace")


# ================================================================ storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS watchers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, label TEXT NOT NULL, kind TEXT NOT NULL,
  selector TEXT NOT NULL DEFAULT '', threshold REAL, direction TEXT NOT NULL DEFAULT 'below',
  interval INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active', created REAL NOT NULL,
  last_check REAL NOT NULL DEFAULT 0, next_check REAL NOT NULL DEFAULT 0, last_value REAL, currency TEXT NOT NULL DEFAULT '',
  last_stock INTEGER, last_text TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '',
  hit_at REAL, hit_note TEXT NOT NULL DEFAULT '', fails INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, watcher_id INTEGER NOT NULL, at REAL NOT NULL, value REAL, in_stock INTEGER,
  note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS hist_w ON history(watcher_id, at);
"""


def default_db_path() -> str:
    import quick
    return os.path.join(quick.STATE, "webwatch.db")


class Store:
    def __init__(self, path: str | None = None) -> None:
        self.path = path or default_db_path()
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()
        if self.path != ":memory:":
            try:  # page addresses can carry tokens: owner only (no-op on Windows)
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def q(self, sql: str, *a):
        with self.lock:
            return self.db.execute(sql, a).fetchall()

    def x(self, sql: str, *a) -> int:
        with self.lock:
            cur = self.db.execute(sql, a)
            self.db.commit()
            return cur.lastrowid

    def close(self) -> None:
        with self.lock:
            self.db.close()


# ================================================================ the engine

def host_of(url: str) -> str:
    h = urllib.parse.urlsplit(url).netloc.lower()
    return re.sub(r"^www\.", "", h)


class Engine:
    """fetcher(url) -> html text. judge(prompt) -> str|None (a model, optional). notifier(title, body)."""

    def __init__(self, store: Store | None = None, fetcher=None, judge=None, notifier=None, emit=None,
                 now=time.time, min_interval: int = MIN_INTERVAL) -> None:
        self.store = store or Store()
        self.fetcher = fetcher or fetch_http
        self.judge = judge
        self.notifier = notifier or (lambda title, body: None)
        self.emit = emit or (lambda ev, data: None)
        self.now = now
        self.min_interval = min_interval
        self.current_url = lambda: ""        # the page the user is looking at ("watch this")
        self.checking = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---------------------------------------------------------- reading a page
    def read(self, url: str, kind: str, selector: str = "") -> dict:
        src = self.fetcher(url)
        root, scripts = parse_html(src)
        out: dict = {"title": page_title(root)}
        if kind == "price":
            hit = extract_price(src, selector, root, scripts)
            if hit is None and self.judge:
                hit = self._model_price(root)
            if hit is None:
                raise WatchError("I couldn't find a price on that page" + (" with that selector" if selector else "")
                                 + ". It may be drawn by JavaScript; tell me the selector to read.")
            out["value"], out["currency"], out["source"] = hit
            out["stock"] = extract_stock(src, "", root, scripts)
        elif kind == "stock":
            out["stock"] = extract_stock(src, selector, root, scripts)
            hit = None
            try:
                hit = extract_price(src, "", root, scripts)
            except WatchError:
                pass
            if hit:
                out["value"], out["currency"] = hit[0], hit[1]
        else:
            out["text"] = snapshot(src, selector, root)
            if not out["text"].strip():
                raise WatchError("that page has no readable text to watch" + (" in that selector" if selector else ""))
        return out

    def _model_price(self, root: Node):
        text = visible_text(root)[:3000]
        try:
            ans = self.judge("Find the current selling price of the main product in this page text. Reply with ONLY "
                             "the number and currency symbol, like '₹5,499', or the word none.\n\n" + text)
        except Exception:  # noqa: BLE001
            return None
        ms = money_in(ans or "") or ([(parse_number(ans), "")] if ans and parse_number(ans) and len(ans) < 20 else [])
        return (ms[0][0], ms[0][1], "model") if ms and ms[0][0] else None

    # ---------------------------------------------------------- creating
    def create(self, url: str, kind: str, threshold: float | None = None, direction: str = "below",
               selector: str = "", interval: int = DEFAULT_INTERVAL, label: str = "") -> dict:
        """Reads the page once (the baseline), then stores the watcher. Returns {"watcher", "already": note?}."""
        if not url:
            raise WatchError("Open the page first, or give me its link.")
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url
        if kind not in ("price", "stock", "change"):
            raise WatchError(f"I can't watch for '{kind}'")
        first = self.read(url, kind, selector)
        interval = max(int(interval), self.min_interval)
        t = self.now()
        label = (label or first.get("title") or host_of(url))[:80]
        already = ""
        if kind == "price" and threshold is not None:
            if (direction == "below" and first["value"] <= threshold) or (direction == "above" and first["value"] >= threshold):
                already = f"It's already {fmt_money(first['value'], first.get('currency', ''))}, past your {fmt_money(threshold)}."
        if kind == "stock" and first.get("stock") is True:
            already = "It's in stock right now."
        if kind == "stock" and first.get("stock") is None:
            raise WatchError("I can't tell from that page whether it's in stock. Give me a selector for the stock text.")
        if already:
            return {"watcher": None, "already": already, "first": first}
        wid = self.store.x(
            "INSERT INTO watchers(url,label,kind,selector,threshold,direction,interval,status,created,last_check,next_check,"
            "last_value,currency,last_stock,last_text) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            url, label, kind, selector, threshold, direction, interval, "active", t, t, t + interval,
            first.get("value"), first.get("currency", ""),
            None if first.get("stock") is None else int(first["stock"]), first.get("text", ""))
        self._record(wid, t, first)
        return {"watcher": self.get(wid), "already": "", "first": first}

    def _record(self, wid: int, t: float, r: dict, note: str = "") -> None:
        if r.get("value") is None and r.get("stock") is None and not note:
            return
        self.store.x("INSERT INTO history(watcher_id,at,value,in_stock,note) VALUES(?,?,?,?,?)", wid, t, r.get("value"),
                     None if r.get("stock") is None else int(r["stock"]), note)
        self.store.x("DELETE FROM history WHERE watcher_id=? AND id NOT IN "
                     "(SELECT id FROM history WHERE watcher_id=? ORDER BY id DESC LIMIT ?)", wid, wid, HISTORY_CAP)

    # ---------------------------------------------------------- reading back
    def get(self, wid: int) -> dict | None:
        rows = self.store.q("SELECT * FROM watchers WHERE id=?", wid)
        return dict(rows[0]) if rows else None

    def list(self, include_stopped: bool = False) -> list[dict]:
        rows = self.store.q("SELECT * FROM watchers " + ("" if include_stopped else "WHERE status!='stopped' ") + "ORDER BY id")
        return [dict(r) for r in rows]

    def find(self, words: str, include_stopped: bool = False) -> list[dict]:
        """Watchers that a phrase like 'the sony headphones', 'amazon' or 'this' points at."""
        words = (words or "").strip().lower()
        ws = self.list(include_stopped)
        if not words or words in ("it", "that", "everything", "all", "them", "all of them"):
            return ws
        if words in ("this", "this page", "this one", "this product", "the page"):
            cur = self.current_url()
            hit = [w for w in ws if cur and self._same_page(w["url"], cur)]
            return hit
        toks = [t for t in re.findall(r"[a-z0-9]+", words) if t not in ("the", "my", "a", "an", "of", "for", "on", "price", "page")]
        if not toks:
            return ws
        return [w for w in ws if all(t in (w["label"] + " " + w["url"]).lower() for t in toks)]

    @staticmethod
    def _same_page(a: str, b: str) -> bool:
        pa, pb = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
        return pa.netloc.lower() == pb.netloc.lower() and pa.path.rstrip("/") == pb.path.rstrip("/")

    def history(self, wid: int) -> list[dict]:
        return [dict(r) for r in self.store.q("SELECT at,value,in_stock,note FROM history WHERE watcher_id=? ORDER BY at, id", wid)]

    def stop(self, wid: int) -> None:
        """Stops polling. The history stays, so 'price history' still works; nothing is deleted."""
        self.store.x("UPDATE watchers SET status='stopped' WHERE id=?", wid)

    # ---------------------------------------------------------- checking
    def due(self) -> list[dict]:
        return [dict(r) for r in self.store.q("SELECT * FROM watchers WHERE status='active' AND next_check<=? ORDER BY next_check", self.now())]

    def check(self, wid: int) -> dict:
        """Check one watcher now. Returns {"hit": bool, "message": str, "watcher": dict}."""
        w = self.get(wid)
        if not w or w["status"] == "stopped":
            raise WatchError("that watcher is stopped")
        t = self.now()
        try:
            r = self.read(w["url"], w["kind"], w["selector"])
        except WatchError as e:
            fails = w["fails"] + 1
            backoff = min(w["interval"] * (2 ** min(fails, 4)), 86400)
            self.store.x("UPDATE watchers SET last_check=?, next_check=?, last_error=?, fails=? WHERE id=?",
                         t, t + backoff, str(e)[:200], fails, wid)
            return {"hit": False, "message": "", "error": str(e), "watcher": self.get(wid)}
        msg = self._evaluate(w, r)
        status = "done" if msg and w["kind"] != "change" else "active"
        sets = {"last_check": t, "next_check": t + w["interval"], "last_error": "", "fails": 0, "status": status}
        if r.get("value") is not None:
            sets["last_value"], sets["currency"] = r["value"], r.get("currency", "") or w["currency"]
        if r.get("stock") is not None:
            sets["last_stock"] = int(r["stock"])
        if w["kind"] == "change":
            sets["last_text"] = r["text"]
        if msg:
            sets["hit_at"], sets["hit_note"] = t, msg
        self.store.x("UPDATE watchers SET " + ",".join(f"{k}=?" for k in sets) + " WHERE id=?", *sets.values(), wid)
        self._record(wid, t, r, note=msg)
        w2 = self.get(wid)
        if msg:
            self._alert(w2, msg)
        return {"hit": bool(msg), "message": msg, "watcher": w2}

    def _evaluate(self, w: dict, r: dict) -> str:
        """The sentence to tell the user, or '' when nothing worth telling happened."""
        cur = r.get("currency", "") or w["currency"]
        if w["kind"] == "price":
            v, old = r["value"], w["last_value"]
            if w["threshold"] is not None:
                if w["direction"] == "below" and v <= w["threshold"]:
                    return f"Now {fmt_money(v, cur)}, at or under your {fmt_money(w['threshold'], cur)}."
                if w["direction"] == "above" and v >= w["threshold"]:
                    return f"Now {fmt_money(v, cur)}, at or over your {fmt_money(w['threshold'], cur)}."
                return ""
            if old is not None and v < old - 1e-9:
                return f"Dropped from {fmt_money(old, cur)} to {fmt_money(v, cur)}."
            return ""
        if w["kind"] == "stock":
            if r.get("stock") is True and w["last_stock"] != 1:
                return "Back in stock." + (f" {fmt_money(r['value'], cur)}." if r.get("value") else "")
            return ""
        old, new = w["last_text"], r["text"]
        if old == new:
            return ""
        added, removed = diff_lines(old, new)
        added, removed = [x for x in added if not _noisy(x)], [x for x in removed if not _noisy(x)]
        if not added and not removed:  # only clocks and dates moved
            return ""
        summary = describe_diff(added, removed)
        if self.judge:
            try:
                ans = self.judge(
                    f"Someone asked to be told when the page '{w['label']}' changes in a way that matters"
                    + (f" (watching: {w['note']})" if w["note"] else "")
                    + ". Ignore timestamps, counters, ads, cookie banners, rotating recommendations and layout noise. "
                      "Reply with 'yes: <one short sentence about what changed>' or 'no'.\n\nAdded lines:\n"
                    + "\n".join(added[:20])[:1500] + "\n\nRemoved lines:\n" + "\n".join(removed[:20])[:1500])
            except Exception:  # noqa: BLE001
                ans = None
            if ans is not None:
                a = ans.strip()
                if a.lower().startswith("no"):
                    return ""
                if a.lower().startswith("yes"):
                    return "Changed: " + (a.split(":", 1)[1].strip() if ":" in a else summary)[:200]
        if change_size(old, new) < 0.01:  # no model, or no answer: tiny edits are noise
            return ""
        return "Changed. " + summary

    def _alert(self, w: dict, msg: str) -> None:
        title = {"price": "Price alert", "stock": "Back in stock", "change": "Page changed"}[w["kind"]]
        try:
            self.notifier(f"{title}: {w['label']}", msg)
        except Exception:  # noqa: BLE001
            pass
        card = self.card([w], alert=True, title=f"{title}: {w['label'][:50]}", note=msg)
        self.emit("card", card)
        self.emit("say", f"{title}: {w['label'][:50]}. {msg}")

    def tick(self) -> list[dict]:
        """Check everything that is due. Never raises."""
        out = []
        with self.checking:
            for w in self.due():
                try:
                    out.append(self.check(w["id"]))
                except Exception as e:  # noqa: BLE001
                    out.append({"hit": False, "message": "", "error": str(e), "watcher": w})
        return out

    def tick_all(self) -> list[dict]:
        """'Check now': every active watcher, due or not."""
        out = []
        with self.checking:
            for w in self.list():
                if w["status"] == "active":
                    try:
                        out.append(self.check(w["id"]))
                    except Exception as e:  # noqa: BLE001
                        out.append({"hit": False, "error": str(e), "watcher": w})
        return out

    # ---------------------------------------------------------- background polling
    def start(self, every: float = 20.0) -> None:
        if self._thread and self._thread.is_alive():
            return

        def loop():
            while not self._stop.wait(every):
                self.tick()
        self._thread = threading.Thread(target=loop, daemon=True, name="webwatch")
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()

    # ---------------------------------------------------------- cards
    def spark(self, wid: int, n: int = SPARK_POINTS) -> list[float]:
        vals = [h["value"] for h in self.history(wid) if h["value"] is not None]
        return downsample(vals, n)

    def item(self, w: dict) -> dict:
        cur = w["currency"]
        vals = [h["value"] for h in self.history(w["id"]) if h["value"] is not None]
        it = {"id": w["id"], "label": w["label"], "host": host_of(w["url"]), "url": w["url"], "kind": w["kind"],
              "status": w["status"], "spark": downsample(vals, SPARK_POINTS)}
        if w["kind"] == "price":
            it["value"] = fmt_money(w["last_value"], cur)
            if w["threshold"] is not None:
                it["target"] = ("under " if w["direction"] == "below" else "over ") + fmt_money(w["threshold"], cur)
            else:
                it["target"] = "any drop"
            if vals:
                it["low"], it["high"] = fmt_money(min(vals), cur), fmt_money(max(vals), cur)
            if len(vals) > 1:
                it["trend"] = "down" if vals[-1] < vals[0] else "up" if vals[-1] > vals[0] else "flat"
            pct = week_change(self.history(w["id"]), self.now())
            if pct is not None:
                it["week_pct"] = pct          # signed whole percent over the last 7 days: -8 reads "down 8% this week"
        elif w["kind"] == "stock":
            it["value"] = "in stock" if w["last_stock"] == 1 else "out of stock" if w["last_stock"] == 0 else "unknown"
            it["target"] = "back in stock"
        else:
            it["value"] = "watching"
            it["target"] = "any change"
        it["state"] = "hit" if w["status"] == "done" else "stopped" if w["status"] == "stopped" else ("error" if w["last_error"] else "watching")
        if w["last_error"]:
            it["error"] = w["last_error"]
        it["checked"] = w["last_check"]
        return it

    def card(self, ws: list[dict], alert: bool = False, title: str = "", note: str = "", history: bool = False) -> dict:
        return {"type": "watch", "alert": alert, "history": history, "title": title or "Wishlist", "note": note,
                "icon": "notifications_active" if alert else "visibility", "items": [self.item(w) for w in ws]}


def week_change(history: list[dict], now: float, days: int = 7) -> int | None:
    """The price change over the last `days` days as a signed whole percent (-8 = down 8%), from the first reading in the window to the
    latest. None with fewer than two readings in the window, or when the first reading is not a positive price."""
    vals = [h["value"] for h in history if h.get("value") is not None and now - float(h.get("at") or 0) <= days * 86400]
    if len(vals) < 2 or not vals[0] or vals[0] <= 0:
        return None
    return int(round((vals[-1] - vals[0]) / vals[0] * 100))


def downsample(vals: list[float], n: int) -> list[float]:
    """At most n points, keeping the first, the last and the extremes of each bucket so the shape survives."""
    if len(vals) <= n:
        return [float(v) for v in vals]
    out = [float(vals[0])]
    inner = vals[1:-1]
    buckets = n - 2
    for i in range(buckets):
        chunk = inner[i * len(inner) // buckets:(i + 1) * len(inner) // buckets]
        if chunk:
            out.append(float(max(chunk) if i % 2 else min(chunk)))
    out.append(float(vals[-1]))
    return out


# ================================================================ the words

_CURR = r"(?:rs\.?|₹|\$|€|£|inr|usd|rupees?|dollars?)?"
_NUM = r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakhs?)?"
_BELOW_STRICT = re.compile(r"(?:under|below|less than|lower than|cheaper than|at or below|at most|<=?)\s*" + _CURR + r"\s*" + _NUM
                           + r"|(?:drops?|falls?|goes?|gets?|comes?)\s+(?:down\s+)?(?:to|below|under)\s*" + _CURR + r"\s*" + _NUM, re.I)
_ABOVE = re.compile(r"(?:over|above|more than|higher than|at least|rises? (?:to|above|over)|goes? up to|>=?)\s*" + _CURR + r"\s*" + _NUM, re.I)
_URL = re.compile(r"https?://[^\s,]+|\bwww\.[^\s,]+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|in|org|net|io|co|shop|store|app|dev|uk|de)(?:/[^\s,]*)?", re.I)
_SELECTOR = re.compile(r"(?:selector|css)\s+[\"'`]?([^\"'`]+?)[\"'`]?\s*$", re.I)
_VIDEO = re.compile(r"\b(?:youtube|youtu\.be|netflix|twitch|video|videos|movie|film|stream|episode|show|series|anime|trailer|tv)\b", re.I)
_EVERY = re.compile(r"\bevery\s+(\d+)?\s*(minute|min|hour|hr|day)s?\b", re.I)


def _amount(m: re.Match) -> float:
    groups = [g for g in m.groups() if g is not None]
    n = parse_number(groups[0]) or 0.0
    mult = (groups[1].lower() if len(groups) > 1 else "")
    return n * (1000 if mult in ("k", "thousand") else 100000 if mult.startswith("lakh") else 1)


def parse(text: str) -> dict | None:
    """Words -> {"do": "webwatch", "op": ...} or None. Kept narrow so ordinary requests are not caught."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?")).strip()
    low = t.lower()
    if re.match(r"^(?:show|list|open|see|what(?:'s| is| are)|display)?\s*(?:me\s+)?(?:all\s+)?(?:my\s+)?(?:wish\s?list|watch\s?list|price watch(?:es|ers)?|"
                r"web watch(?:es|ers)?|watchers?|tracked (?:prices|pages|products|items))$", low) or \
            re.match(r"^what (?:am i|are you) (?:watching|tracking)(?: for me)?$", low) or \
            re.match(r"^(?:show|list) (?:what|everything) (?:i(?:'m| am)|you(?:'re| are)) (?:watching|tracking)$", low):
        return {"do": "webwatch", "op": "list"}
    m = re.match(r"^(?:show\s+|give\s+|tell\s+)?(?:me\s+)?(?:the\s+)?(?:price|stock) history(?:\s+(?:of|for|on)\s+(.+))?$", low) or \
        re.match(r"^how has (?:the price of\s+)?(.+?)(?: price)? changed(?: lately| recently)?$", low)
    if m:
        return {"do": "webwatch", "op": "history", "which": (m.group(1) or "this").strip()}
    m = re.match(r"^(?:stop|cancel|end|quit|pause)\s+(?:watching|tracking|monitoring)(?:\s+(?:the\s+|my\s+)?(.+))?$", low) or \
        re.match(r"^(?:remove|take)\s+(.+?)\s+(?:off|from)\s+(?:my\s+)?(?:wish\s?list|watch\s?list)$", low) or \
        re.match(r"^(?:stop|cancel)\s+(?:all\s+)?(?:my\s+)?(?:(?:price|web)\s+)?(watchers?|watches|alerts|price alerts)$", low)
    if m:
        which = (m.group(1) or "this").strip()
        if which in ("watchers", "watcher", "watches", "alerts", "price alerts"):
            which = "all"
        return {"do": "webwatch", "op": "stop", "which": which}
    if re.match(r"^(?:check|refresh|update|recheck)\s+(?:all\s+)?(?:my\s+)?(?:wish\s?list|watch\s?list|watchers?|prices|price watch(?:es|ers)?|web watch(?:es|ers)?)(?:\s+now)?$", low):
        return {"do": "webwatch", "op": "check"}

    # creating a watcher
    starts = re.match(r"^(?:please\s+)?(?:watch|track|monitor|keep (?:an eye|a close eye) on|keep watching|keep tracking|"
                      r"tell me when|let me know when|let me know if|notify me when|notify me if|alert me when|alert me if|"
                      r"tell me if|ping me when|warn me when|add (?:this|it|that)(?: [\w ]+?)? to my (?:wish\s?list|watch\s?list))\b", low)
    if not starts:
        return None
    want_stock = re.search(r"\b(?:back in stock|in stock|restock(?:ed)?|available again|comes? back|is available|become available|"
                           r"availability|back in)\b", low)
    chg = re.search(r"\b(?:changes?|changed|updates?|updated|is updated|gets? updated|new (?:post|version|content|item)s?|different)\b", low)
    price_word = re.search(r"\b(?:price|cost|costs|cheaper|discount|sale|deal|drops?|dips?|falls?|under|below|less than|over|above|"
                           r"rises?|goes? (?:up|down))\b", low)
    below = _BELOW_STRICT.search(low)
    above = _ABOVE.search(low)
    kind = "stock" if want_stock else "price" if (price_word or below or above) and not (chg and not price_word) else "change" if chg else None
    if kind is None and re.match(r"^(?:watch|track|monitor|add)\b", low) and not _VIDEO.search(low) and (
            _URL.search(t) or re.search(r"\b(?:this|that) (?:page|product|item|listing|deal|price)\b|\bthe price\b", low)):
        kind = "price"
    if kind is None:
        return None
    a: dict = {"do": "webwatch", "op": "create", "kind": kind, "direction": "below"}
    if kind == "price":
        if below:
            a["threshold"] = _amount(below)
        elif above:
            a["threshold"], a["direction"] = _amount(above), "above"
        else:
            m = re.search(r"\b(?:under|below|to|at)\s*" + _CURR + r"\s*" + _NUM + r"\s*$", low)
            if m:
                a["threshold"] = _amount(m)
    um = _URL.search(t)
    if um:
        a["url"] = um.group(0).rstrip(".,)")
    sm = _SELECTOR.search(t)
    if sm:
        a["selector"] = sm.group(1).strip()
    em = _EVERY.search(low)
    if em:
        n = int(em.group(1) or 1)
        a["interval"] = n * {"minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400}[em.group(2).lower()]
    return a


# ================================================================ running a command (glue to Nimbus)

ENGINE: Engine | None = None


def engine() -> Engine:
    """The shared engine, made on first use with a notifier that uses Nimbus's own."""
    global ENGINE
    if ENGINE is None:
        import quick
        ENGINE = Engine(notifier=lambda title, body: (quick.notify(title, body), quick.sound("message-new-instant")))
    return ENGINE


def attach(emit, fetcher=None, judge=None, current_url=None, start: bool = True) -> Engine:
    """Called by the daemon at start-up: wires the card channel, the browser's hidden fetch, a model, and the poller."""
    e = engine()
    e.emit = emit
    if judge:
        e.judge = judge
    if current_url:
        e.current_url = current_url
    if fetcher:
        e.fetcher = fetcher
    if start:
        e.start()
    return e


def extension_fetcher(bridge, fallback=fetch_http):
    """Hidden fetch through the browser extension when it is connected, else plain HTTP."""
    def fetch(url: str) -> str:
        if getattr(bridge, "up", False):
            try:
                r = bridge.call("fetch", timeout=25, url=url)
                if isinstance(r, dict) and r.get("text") and 200 <= int(r.get("status", 200)) < 400:
                    return r["text"]
            except Exception:  # noqa: BLE001  (extension asleep or the page refused: try plain HTTP)
                pass
        return fallback(url)
    return fetch


def _pretty_interval(sec: int) -> str:
    return f"{sec // 86400} day{'s' if sec >= 172800 else ''}" if sec % 86400 == 0 else \
        f"{sec // 3600} hour{'s' if sec >= 7200 else ''}" if sec % 3600 == 0 else f"{max(1, sec // 60)} minutes"


def run(a: dict, emit) -> dict:
    """Returns {"say": ..., "card": ...}; raises ValueError with a sentence for the user."""
    e = engine()
    op = a.get("op")
    try:
        if op == "create":
            url = a.get("url") or e.current_url()
            if not url:
                raise WatchError("Open the page first, or give me its link.")
            kind = a.get("kind", "price")
            res = e.create(url, kind, a.get("threshold"), a.get("direction", "below"), a.get("selector", ""),
                           a.get("interval", DEFAULT_INTERVAL))
            if res["already"]:
                return {"say": res["already"] + " Nothing to wait for.",
                        "card": {"type": "info", "icon": "check_circle", "title": "Already there", "text": res["already"]}}
            w = res["watcher"]
            what = {"price": "the price", "stock": "stock", "change": "changes"}[kind]
            cur = fmt_money(w["last_value"], w["currency"]) if w["last_value"] is not None else ""
            if kind == "price":
                goal = f"under {fmt_money(w['threshold'], w['currency'])}" if w["threshold"] is not None and w["direction"] == "below" else \
                       f"over {fmt_money(w['threshold'], w['currency'])}" if w["threshold"] is not None else "any drop"
                say = f"Watching {what} of {w['label'][:40]}: {cur} now, I'll tell you on {goal}"
            elif kind == "stock":
                say = f"Watching {w['label'][:40]}: out of stock now, I'll tell you when it's back"
            else:
                say = f"Watching {w['label'][:40]} for changes"
            say += f". Checking every {_pretty_interval(w['interval'])}."
            return {"say": say, "card": e.card([w], title="Now watching")}
        if op == "list":
            ws = e.list()
            if not ws:
                return {"say": "You're not watching anything. Say 'watch this price, tell me under 5000'.",
                        "card": {"type": "info", "icon": "visibility_off", "title": "Not watching anything",
                                 "text": "Open a product page and say: watch this price, tell me under 5000"}}
            return {"say": f"You're watching {len(ws)} thing{'s' if len(ws) != 1 else ''}", "card": e.card(ws, title="Wishlist")}
        if op == "history":
            ws = e.find(a.get("which", "this")) or ([w for w in e.list() if w["kind"] == "price"] if a.get("which") in ("this", "") and len(e.list()) == 1 else [])
            ws = [w for w in ws if w["kind"] in ("price", "stock")]
            if not ws:
                raise WatchError("I'm not watching a price like that. Say 'show my wishlist' to see what I watch.")
            w = ws[0]
            vals = [h for h in e.history(w["id"]) if h["value"] is not None]
            if not vals:
                raise WatchError(f"No price history for {w['label'][:40]} yet.")
            cur = w["currency"]
            lo, hi = min(h["value"] for h in vals), max(h["value"] for h in vals)
            say = (f"{w['label'][:40]}: {fmt_money(vals[-1]['value'], cur)} now, lowest {fmt_money(lo, cur)}, "
                   f"highest {fmt_money(hi, cur)}, over {len(vals)} checks")
            return {"say": say, "card": e.card([w], title="Price history: " + w["label"][:40], history=True)}
        if op == "stop":
            which = a.get("which", "this")
            ws = e.find(which)
            if not ws:
                raise WatchError("I'm not watching anything like that." if which not in ("this", "") else
                                 "I'm not watching this page. Say 'show my wishlist'.")
            for w in ws:
                e.stop(w["id"])
            names = ", ".join(w["label"][:30] for w in ws[:3])
            return {"say": f"Stopped watching {names}. Their price history is kept.",
                    "card": {"type": "info", "icon": "visibility_off", "title": f"Stopped {len(ws)}",
                             "text": names + " · history kept"}}
        if op == "check":
            res = e.tick_all()
            hits = [r for r in res if r.get("hit")]
            return {"say": f"Checked {len(res)}; {len(hits)} to tell you about" if res else "Nothing to check",
                    "card": e.card(e.list(), title="Wishlist")} if res else {"say": "You're not watching anything"}
    except WatchError as err:
        raise ValueError(str(err)) from err
    raise ValueError(f"unknown web watch command {op}")


def card_action(what: str, arg, emit) -> bool:
    """Buttons on the watch card. Returns True if handled."""
    if what == "watch_stop":
        e = engine()
        try:
            e.stop(int(arg))
        except (TypeError, ValueError):
            return True
        emit("card", e.card(e.list(), title="Wishlist") if e.list() else
             {"type": "info", "icon": "visibility_off", "title": "Not watching anything", "text": ""})
        emit("say", "Stopped. History kept")
        return True
    if what == "watch_open":
        w = engine().get(int(arg)) if str(arg).isdigit() else None
        if w:
            import quick
            quick.open_path(w["url"])
        return True
    return False


if __name__ == "__main__":  # python3 webwatch.py list  (looks at the same database the assistant uses)
    en = engine()
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        for w_ in en.list(True):
            it = en.item(w_)
            print(w_["id"], it["state"], it["kind"], it["label"], it["value"], "->", it["target"])
