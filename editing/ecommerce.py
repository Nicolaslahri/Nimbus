"""ecommerce: one template sequence x N products, from a sheet or a Shopify feed.

"make a video for each product in this sheet": read the feed (pure Python), then for every product ONE bridge call
(nimbusEcomBuild, host/nimbus/ecommerce.jsx) clones the template sequence, fills its text slots by NAME and swaps its
media placeholders, and reports what it filled and verified per slot. All the new sequences are one Nimbus operation
(ctx.group); nothing is deleted. Then every new sequence is queued in Media Encoder as '{handle}_{ratio}' and the queue
is started once.

Feeds (no credentials, nothing but public data)
  generic CSV/TSV (also a spreadsheet saved as CSV): header mapping with aliases, Hinglish headers ('daam', 'naam')
  Shopify product export CSV: Handle, Title, Variant Price, Variant Compare At Price, Image Src; rows grouped by Handle
  Shopify storefront products.json: a file, or a store URL (only the public /products.json is ever fetched)
Template: a sequence named in the command or "Product Template". Slots are found by name:
  text   graphics/MOGRT clips whose text fields are named {title} {price} {compare} {discount} {cta}
  media  clips named {image} {video} (placeholders)
Unverified calls (marked UNVERIFIED in the host file, probed by nimbusEcomProbe and tools/smoke_checks/pr_ecommerce.py):
  MOGRT text set by field name on non-AE-authored templates, projectItem swap on a track item, project item pixel size.
When a MOGRT text field will not take the text, a Pillow overlay (titles.py helpers) is placed in its place.
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from math import gcd
from pathlib import Path

from .core import SkillError, command, num, tool

try:  # P01: what really worked on this Premiere
    from . import capabilities as _caps
except ImportError:  # pragma: no cover
    _caps = None

DEFAULT_TEMPLATE = "Product Template"
DEFAULT_CTA = "Shop Now"
SLOT_TEXT = ("title", "price", "compare", "discount", "cta")
SLOT_MEDIA = ("image", "video")
MAX_PRODUCTS = 200
MAX_DOWNLOAD = 60 * 1024 * 1024

# ================================================================ headers

# canonical field -> normalised header names (lower-case letters and digits only). First listed wins on ties.
ALIASES: dict[str, list[str]] = {
    "handle": ["handle", "slug", "productid", "id", "urlhandle", "permalink", "productslug"],
    "title": ["title", "name", "productname", "producttitle", "product", "item", "itemname", "naam", "nam",
              "productkanaam", "नाम", "प्रोडक्ट"],
    "price": ["variantprice", "price", "saleprice", "sellingprice", "offerprice", "finalprice", "currentprice",
              "daam", "dam", "keemat", "kimat", "qeemat", "kemat", "mulya", "rate", "amount", "cost", "दाम", "कीमत"],
    "compare_at_price": ["variantcompareatprice", "compareatprice", "compareprice", "compare", "mrp", "originalprice",
                         "listprice", "oldprice", "wasprice", "regularprice", "puranadaam", "puranidaam", "puranakeemat",
                         "asliprice", "asalidaam", "एमआरपी"],
    "discount": ["discount", "discountpercent", "discountpct", "discountpercentage", "percentoff", "off", "offpercent",
                 "chhoot", "chhut", "chut", "छूट", "saving", "savings"],
    "cta": ["cta", "calltoaction", "button", "buttontext", "buttonlabel", "action", "actiontext"],
    "image": ["imagesrc", "image", "imageurl", "imagepath", "img", "photo", "picture", "pic", "thumbnail", "photourl",
              "tasveer", "tasvir", "foto", "फोटो", "तस्वीर"],
    "video": ["video", "videosrc", "videourl", "videopath", "clip", "footage", "mediavideo"],
    "sku": ["variantsku", "sku", "code", "itemcode", "productcode", "articleno"],
}
FIELDS = tuple(ALIASES)


def norm_header(h) -> str:
    return re.sub(r"[\W_]+", "", str(h or "").strip().lower())


def map_headers(headers: list[str], override: dict | None = None) -> dict[str, str]:
    """{canonical field: the header it comes from}. override: {field: header text} wins (exact, case-blind)."""
    normed = {h: norm_header(h) for h in headers}
    out: dict[str, str] = {}
    used: set[str] = set()
    for f, want in (override or {}).items():
        for h, n in normed.items():
            if f in ALIASES and n == norm_header(want) and h not in used:
                out[f] = h
                used.add(h)
                break
    for f, names in ALIASES.items():
        if f in out:
            continue
        for name in names:
            hit = next((h for h, n in normed.items() if n == name and h not in used), None)
            if hit is not None:
                out[f] = hit
                used.add(hit)
                break
    return out


# ================================================================ money

_CURRENCY = [(r"₹", "₹"), (r"\brs\.?|\binr\b|रु", "Rs."), (r"\$|\busd\b", "$"), (r"€|\beur\b", "€"), (r"£|\bgbp\b", "£")]


def currency_of(raw) -> str:
    s = str(raw or "").lower()
    for rx, sym in _CURRENCY:
        if re.search(rx, s):
            return sym
    return ""


def parse_money(raw) -> float | None:
    """'₹1,499.00', 'Rs. 499', '1.499,50', '499/-', 499 -> float; None when there is no number."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = re.sub(r"[^\d.,]", "", str(raw))
    s = s.strip(".,")
    if not s or not re.search(r"\d", s):
        return None
    if "." in s and "," in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        s = s.replace("," if dec == "." else ".", "").replace(dec, ".")
    elif "," in s:
        tail = s.rsplit(",", 1)[1]
        s = s.replace(",", "") if len(tail) == 3 or s.count(",") > 1 else s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def group_digits(n: int, style: str = "western") -> str:
    s = str(abs(int(n)))
    if style == "none" or len(s) <= 3:
        out = s
    elif style == "indian":
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        out = ",".join(parts + [tail])
    else:
        out = f"{int(s):,}"
    return ("-" if n < 0 else "") + out


def format_amount(value: float, grouping: str = "western") -> str:
    whole = round(value)
    if abs(value - whole) < 0.005:
        return group_digits(whole, grouping)
    cents = f"{abs(value):.2f}".split(".")[1]
    return f"{group_digits(int(value), grouping)}.{cents}"


def format_price(value, symbol: str = "₹", fmt: str = "{symbol}{amount}", grouping: str | None = None) -> str:
    """499 -> '₹499'; symbol 'Rs.' -> 'Rs. 499'; fmt can be 'Only {symbol}{amount}/-'."""
    if value is None:
        return ""
    sym = symbol or ""
    if grouping in (None, "", "auto"):
        grouping = "indian" if sym in ("₹", "Rs.", "INR") else "western"
    shown = sym + (" " if sym and sym[-1].isalpha() or sym.endswith(".") else "")
    try:
        return fmt.format(symbol=shown, amount=format_amount(float(value), grouping))
    except (KeyError, IndexError, ValueError) as e:
        raise SkillError(f"price format {fmt!r} must use {{symbol}} and {{amount}} only") from e


def discount_percent(price, compare) -> int | None:
    if price is None or compare is None or compare <= 0 or price >= compare:
        return None
    return int(round((1 - price / compare) * 100))


def parse_discount(raw, price=None, compare=None) -> tuple[int | None, float | None]:
    """The sheet's own discount cell -> (percent, compare price when it was an amount off and we can derive one)."""
    if raw is None or str(raw).strip() == "":
        return None, None
    s = str(raw)
    n = parse_money(s)
    if n is None or n <= 0:
        return None, None
    if "%" in s or "percent" in s.lower() or (not currency_of(s) and n <= 95):
        return int(round(n)), None
    if price is not None:  # an amount off
        cmp_ = price + n
        return discount_percent(price, cmp_), cmp_
    return None, None


# ================================================================ reading feeds

@dataclass
class Feed:
    kind: str                       # generic | shopify_csv | products_json
    source: str
    rows: list[dict]                # one dict per product: FIELDS keys (strings) plus "line" and "currency"
    mapping: dict = field(default_factory=dict)
    base_dir: str = ""
    warnings: list[str] = field(default_factory=list)


def slugify(s: str) -> str:
    s = re.sub(r"[^\w]+", "-", str(s or "").strip().lower(), flags=re.UNICODE).strip("-_")
    return s[:80] or "product"


def _decode(data: bytes) -> str:
    """UTF-8 (with or without BOM), UTF-16 only when it has a BOM (without one, almost any even-length byte string
    'decodes' as UTF-16 garbage), else Windows-1252 as Excel writes it."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeError:
            pass
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    return data.decode("utf-8", "replace")


def read_table(text: str) -> tuple[list[str], list[dict]]:
    """CSV/TSV/semicolon text -> (headers, rows). Delimiter sniffed from the header line."""
    text = text.lstrip("\ufeff")
    first = text.split("\n", 1)[0]
    delim = max((",", "\t", ";", "|"), key=lambda d: first.count(d))
    if first.count(delim) == 0:
        delim = ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    rows = [r for r in reader]
    if not rows:
        return [], []
    headers = [h.strip() for h in rows[0]]
    out = []
    for i, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        d = {h: (r[j].strip() if j < len(r) else "") for j, h in enumerate(headers) if h}
        d["__line"] = i
        out.append(d)
    return headers, out


def is_shopify_csv(headers: list[str]) -> bool:
    n = {norm_header(h) for h in headers}
    return "handle" in n and "title" in n and bool(n & {"variantprice", "imagesrc", "bodyhtml", "variantsku"})


def _shopify_group(headers: list[str], rows: list[dict]) -> list[dict]:
    """Rows of one Handle -> one product: title/body from the first row, price from the first variant that has one,
    image from the lowest Image Position (first row with an Image Src)."""
    m = map_headers(headers)
    out: dict[str, dict] = {}
    order: list[str] = []
    img_pos = norm_header("Image Position")
    pos_key = next((h for h in headers if norm_header(h) == img_pos), None)
    best_pos: dict[str, float] = {}
    for r in rows:
        h = r.get(m.get("handle", ""), "").strip()
        if not h:
            continue
        p = out.get(h)
        if p is None:
            p = out[h] = {f: "" for f in FIELDS}
            p["handle"] = h
            p["line"] = r["__line"]
            order.append(h)
        for f in ("title", "sku"):
            if not p[f] and r.get(m.get(f, ""), "").strip():
                p[f] = r[m[f]].strip()
        if not p["price"] and r.get(m.get("price", ""), "").strip():
            p["price"] = r[m["price"]].strip()
            p["compare_at_price"] = r.get(m.get("compare_at_price", ""), "").strip()
        src = r.get(m.get("image", ""), "").strip()
        if src:
            try:
                pos = float(r.get(pos_key, "") or 1e9) if pos_key else 1e9
            except ValueError:
                pos = 1e9
            if not p["image"] or pos < best_pos.get(h, 1e9):
                p["image"] = src
                best_pos[h] = pos
        for f in ("cta", "video", "discount"):
            if not p[f] and r.get(m.get(f, ""), "").strip():
                p[f] = r[m[f]].strip()
    return [out[h] for h in order]


def _generic_rows(headers: list[str], rows: list[dict], mapping: dict) -> list[dict]:
    out = []
    for r in rows:
        p = {f: (r.get(mapping[f], "") if f in mapping else "").strip() for f in FIELDS}
        p["line"] = r["__line"]
        p["currency"] = currency_of(p.get("price", "")) or currency_of(p.get("compare_at_price", ""))
        out.append(p)
    return out


def rows_from_products_json(data) -> list[dict]:
    """A storefront /products.json payload ({"products":[...]} or a bare list) -> product dicts."""
    items = data.get("products") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise SkillError("that JSON has no products list: expected a Shopify storefront products.json")
    out = []
    for i, pr in enumerate(items, start=1):
        if not isinstance(pr, dict):
            continue
        variants = [v for v in pr.get("variants") or [] if isinstance(v, dict)]
        v = next((x for x in variants if x.get("available", True) and x.get("price") not in (None, "")), None) \
            or next((x for x in variants if x.get("price") not in (None, "")), {})
        images = [x for x in pr.get("images") or [] if isinstance(x, dict) and x.get("src")]
        images.sort(key=lambda x: x.get("position") or 0)
        img = images[0]["src"] if images else ""
        if not img and isinstance(pr.get("image"), dict):
            img = pr["image"].get("src", "")
        out.append({"handle": str(pr.get("handle") or ""), "title": str(pr.get("title") or ""),
                    "price": "" if v.get("price") is None else str(v.get("price")),
                    "compare_at_price": "" if v.get("compare_at_price") in (None, "") else str(v.get("compare_at_price")),
                    "discount": "", "cta": "", "image": str(img or ""), "video": "", "sku": str(v.get("sku") or ""),
                    "line": i, "currency": ""})
    return out


# ---- network (only ever the public storefront JSON and the media the feed names)

class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    """A public address may not bounce the download to localhost or the home network."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme not in ("http", "https") or not _resolves_public(u.hostname or ""):
            raise SkillError("that address redirects somewhere that is not public")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _resolves_public(host: str) -> bool:
    """_public_host plus DNS: a public-looking name that points at a private address (127.0.0.1.nip.io) is refused."""
    if not _public_host(host):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True                      # cannot resolve: the download itself will fail with the real reason
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def _http_get(url: str, timeout: float = 20.0, limit: int = MAX_DOWNLOAD) -> bytes:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not _resolves_public(u.hostname or ""):
        raise SkillError("not a public address")
    req = urllib.request.Request(url, headers={"User-Agent": "Nimbus/1.0 (+product video batch)", "Accept": "*/*"})
    opener = urllib.request.build_opener(_PublicRedirects)
    with opener.open(req, timeout=timeout) as r:  # noqa: S310  (http/https only, checked above)
        data = r.read(limit + 1)
    if len(data) > limit:
        raise SkillError("that download is bigger than the limit")
    return data


def _public_host(host: str) -> bool:
    h = (host or "").lower()
    if not h or h == "localhost" or h.endswith(".local") or h.endswith(".internal"):
        return False
    try:
        ip = ipaddress.ip_address(h)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)
    except ValueError:
        return "." in h


def storefront_url(source: str, page: int = 1, per_page: int = 250) -> str:
    """'mystore.com', 'https://mystore.com/collections/shoes' -> .../products.json?limit=250&page=1 (public JSON only)."""
    s = source.strip()
    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s
    u = urllib.parse.urlsplit(s)
    if u.scheme not in ("http", "https") or not _public_host(u.hostname or ""):
        raise SkillError("I only read public store addresses (https://yourstore.com or .../products.json)")
    path = u.path.rstrip("/")
    if "/admin" in path.lower():
        raise SkillError("only the public storefront /products.json is read: no Admin API, no credentials")
    if not path.endswith("/products.json"):
        if path.endswith(".json"):
            raise SkillError("only the storefront /products.json is read: no Admin API, no credentials")
        path += "/products.json"
    q = urllib.parse.urlencode({"limit": per_page, "page": page})
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, q, ""))


def fetch_storefront(source: str, want: int = MAX_PRODUCTS) -> list[dict]:
    rows: list[dict] = []
    for page in range(1, 6):
        url = storefront_url(source, page)
        try:
            data = json.loads(_decode(_http_get(url, limit=20 * 1024 * 1024)))
        except SkillError:
            raise
        except Exception as e:  # noqa: BLE001
            raise SkillError(f"could not read {url}: {e}") from e
        got = rows_from_products_json(data)
        rows.extend(got)
        if len(got) < 250 or len(rows) >= want:
            break
    return rows


def is_url(s: str) -> bool:
    t = s.strip()
    if re.match(r"^https?://", t, re.I):
        return True
    return bool(re.match(r"^[\w.-]+\.[a-z]{2,}(?:/\S*)?$", t, re.I)) and not os.path.exists(t) \
        and not re.search(r"\.(csv|tsv|txt|json|xlsx?)$", t, re.I)


def load_feed(source: str, mapping: dict | None = None, want: int = MAX_PRODUCTS) -> Feed:
    """A CSV/TSV/products.json path, or a public Shopify store URL -> Feed. Raises SkillError with the reason."""
    src = os.path.expanduser(str(source or "").strip().strip("\"'"))
    if not src:
        raise SkillError("which sheet? give me a CSV path, a Shopify products.json file or a store address")
    if re.match(r"^https?://", src, re.I) and not src.lower().split("?")[0].endswith((".csv", ".tsv")):
        return Feed("products_json", src, _finish(fetch_storefront(src, want)), base_dir="")
    if re.match(r"^https?://", src, re.I):
        raise SkillError("download the sheet and give me the file path (I only fetch public storefront products.json)")
    if not os.path.isfile(src):
        if is_url(src):
            return Feed("products_json", src, _finish(fetch_storefront(src, want)))
        raise SkillError(f"I can't find {src}")
    with open(src, "rb") as fh:
        raw = fh.read()
    text = _decode(raw)
    base = os.path.dirname(os.path.abspath(src))
    if src.lower().endswith((".xlsx", ".xls")):
        raise SkillError("save the sheet as CSV (File > Download > CSV in Sheets, Save As CSV in Excel) and give me that file")
    if src.lower().endswith(".json") or text.lstrip().startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError as e:
            raise SkillError(f"{src} is not valid JSON: {e}") from e
        return Feed("products_json", src, _finish(rows_from_products_json(data)), base_dir=base)
    headers, rows = read_table(text)
    if not headers or not rows:
        raise SkillError(f"{os.path.basename(src)} has no product rows")
    if is_shopify_csv(headers):
        grouped = _shopify_group(headers, rows)
        for p in grouped:
            p["currency"] = ""
        return Feed("shopify_csv", src, _finish(grouped), map_headers(headers, mapping), base, [])
    m = map_headers(headers, mapping)
    if "title" not in m:
        raise SkillError("I can't find a product name column: name one 'title', 'name' or 'naam' "
                         f"(columns I see: {', '.join(headers[:8])})")
    warns = [] if "price" in m else ["no price column found (looked for price, daam, keemat, mrp ...)"]
    return Feed("generic", src, _finish(_generic_rows(headers, rows, m)), m, base, warns)


def _finish(rows: list[dict]) -> list[dict]:
    """Unique handles (made from the title when missing)."""
    seen: dict[str, int] = {}
    for r in rows:
        h = slugify(r.get("handle") or r.get("title") or r.get("sku") or "")
        n = seen.get(h, 0) + 1
        seen[h] = n
        r["handle"] = h if n == 1 else f"{h}-{n}"
    return rows


# ================================================================ derived fields

def make_product(raw: dict, opts: dict | None = None) -> dict:
    """A feed row -> {handle, line, texts:{title,price,compare,discount,cta}, price, compare, discount, image, video}.
    opts: currency ('auto' | '₹' | 'Rs.' | '$'), price_format, grouping, discount_format, cta."""
    o = opts or {}
    price = parse_money(raw.get("price"))
    compare = parse_money(raw.get("compare_at_price"))
    pct, cmp_from_amount = parse_discount(raw.get("discount"), price, compare)
    if compare is None and cmp_from_amount is not None:
        compare = cmp_from_amount
    if compare is not None and price is not None and compare <= price:
        compare = None                                  # not a real "was" price
    if pct is None:
        pct = discount_percent(price, compare)
    cur = o.get("currency") or "auto"
    if cur == "auto":
        cur = raw.get("currency") or currency_of(raw.get("price")) or currency_of(raw.get("compare_at_price")) or "₹"
    fmt = o.get("price_format") or "{symbol}{amount}"
    grp = o.get("grouping")
    dfmt = o.get("discount_format") or "{pct}% OFF"
    cta = (raw.get("cta") or "").strip() or (o.get("cta") or DEFAULT_CTA)
    try:
        dtxt = dfmt.format(pct=pct) if pct else ""
    except (KeyError, IndexError, ValueError) as e:
        raise SkillError(f"discount format {dfmt!r} must use {{pct}} only") from e
    texts = {"title": re.sub(r"\s+", " ", (raw.get("title") or "").strip()),
             "price": format_price(price, cur, fmt, grp),
             "compare": format_price(compare, cur, fmt, grp) if compare else "",
             "discount": dtxt, "cta": cta}
    return {"handle": raw["handle"], "line": raw.get("line"), "sku": raw.get("sku", ""), "texts": texts,
            "price": price, "compare": compare, "discount": pct, "image": (raw.get("image") or "").strip(),
            "video": (raw.get("video") or "").strip()}


def select_rows(rows: list[dict], spec=None, limit=None) -> list[dict]:
    """spec: None | 'first 5' | '3' | '2-6' | '1,4,7' | handle | int. limit: first N."""
    if spec in (None, "", "all"):
        picked = list(rows)
    else:
        s = str(spec).strip().lower()
        m = re.fullmatch(r"(?:first|top)\s+(\d+)", s)
        if m:
            picked = rows[:int(m.group(1))]
        else:
            idx: list[int] = []
            ok = True
            for part in re.split(r"[,\s]+and\s+|[,\s]+", s):
                if not part:
                    continue
                r = re.fullmatch(r"(\d+)\s*(?:-|to)\s*(\d+)", part)
                if r:
                    idx.extend(range(int(r.group(1)), int(r.group(2)) + 1))
                elif part.isdigit():
                    idx.append(int(part))
                else:
                    ok = False
            if ok and idx:
                bad = [i for i in idx if not 1 <= i <= len(rows)]
                if bad:
                    raise SkillError(f"the sheet has {len(rows)} products: there is no product {bad[0]}")
                picked = [rows[i - 1] for i in idx]
            else:
                picked = [r for r in rows if r["handle"] == slugify(s) or r["handle"] == s]
                if not picked:
                    raise SkillError(f"no product {spec!r} in the sheet")
    if limit not in (None, ""):
        picked = picked[:max(1, int(limit))]
    if len(picked) > MAX_PRODUCTS:
        raise SkillError(f"{len(picked)} products is a lot: do them in batches of {MAX_PRODUCTS} (say 'first 100 rows')")
    return picked


# ================================================================ slots

def slot_key(name) -> str | None:
    """'{title}', 'Compare At Price', 'MRP', 'image' -> 'compare' ... None when it is not a slot name."""
    n = norm_header(name)
    table = {"title": "title", "name": "title", "productname": "title", "producttitle": "title",
             "price": "price", "saleprice": "price", "offerprice": "price", "sellingprice": "price",
             "compare": "compare", "compareat": "compare", "compareatprice": "compare", "compareprice": "compare",
             "mrp": "compare", "oldprice": "compare", "originalprice": "compare", "wasprice": "compare",
             "discount": "discount", "discountpercent": "discount", "off": "discount", "save": "discount",
             "cta": "cta", "button": "cta", "calltoaction": "cta",
             "image": "image", "img": "image", "photo": "image", "productimage": "image",
             "video": "video", "clip": "video", "productvideo": "video"}
    return table.get(n)


def describe_slots(info: dict) -> str:
    """The template as one line a person can read."""
    slots = info.get("slots") or []
    name = info.get("name") or DEFAULT_TEMPLATE
    if not slots:
        return (f"'{name}' has no slots: name a MOGRT text field {{title}} {{price}} {{compare}} {{discount}} {{cta}} "
                "and an image or video placeholder clip {image} or {video}")
    text = [s for s in slots if s["kind"] == "text"]
    media = [s for s in slots if s["kind"] == "media"]
    bits = []
    if text:
        bits.append("text " + ", ".join(f"{{{s['field']}}} on V{s['track'] + 1}" for s in text))
    if media:
        bits.append("media " + ", ".join(f"{{{s['field']}}} on V{s['track'] + 1}" for s in media))
    missing = [f for f in ("title", "price", "image") if f not in {s["field"] for s in slots}]
    tail = f". Not there: {', '.join('{' + f + '}' for f in missing)}" if missing else ""
    return f"'{name}' has {len(slots)} slots: " + "; ".join(bits) + tail


def have_slot(info: dict, name: str) -> bool:
    return any(s["field"] == name for s in info.get("slots") or [])


def plan_rows(products: list[dict], info: dict, media_ok: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(buildable, skipped[{handle, line, why}]). A row is skipped when the template has the slot and the row lacks
    the value: no price for {price}, no usable image for {image}, no title for {title}."""
    media_ok = media_ok or {}
    todo, skipped = [], []
    for p in products:
        why = None
        if have_slot(info, "title") and not p["texts"]["title"]:
            why = "no title"
        elif have_slot(info, "price") and p["price"] is None:
            why = "no price"
        elif have_slot(info, "image") and not p["image"]:
            why = "no image"
        elif have_slot(info, "image") and media_ok.get(p["handle"], True) is False:
            why = "image could not be read"
        if why:
            skipped.append({"handle": p["handle"], "line": p.get("line"), "why": why})
        else:
            todo.append(p)
    return todo, skipped


# ================================================================ media

def media_cache_dir() -> Path:
    d = Path.home() / ".nimbus" / "ecommerce" / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


_MAGIC = [(b"\xff\xd8\xff", ".jpg"), (b"\x89PNG", ".png"), (b"GIF8", ".gif"), (b"RIFF", ".webp"), (b"\x00\x00\x00", ".mp4")]


def _sniff_ext(data: bytes, url: str) -> str:
    for magic, ext in _MAGIC:
        if data.startswith(magic):
            if ext == ".webp" and data[8:12] != b"WEBP":
                continue
            if ext == ".mp4" and data[4:8] not in (b"ftyp",):
                continue
            return ext
    e = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
    return e if e in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".mov", ".avif") else ".jpg"


def image_size(path: str):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return None


def _to_png(path: str) -> str:
    """Premiere cannot read WebP/AVIF: convert with Pillow when we have it."""
    try:
        from PIL import Image
        out = os.path.splitext(path)[0] + ".png"
        if not os.path.isfile(out):
            with Image.open(path) as im:
                im.convert("RGBA" if "A" in im.getbands() else "RGB").save(out)
        return out
    except Exception:  # noqa: BLE001
        return path


def resolve_media(value: str, base_dir: str = "") -> tuple[str | None, str]:
    """A path, a path next to the sheet or an http(s) URL -> (local file, '') or (None, why)."""
    v = (value or "").strip()
    if not v:
        return None, "empty"
    if re.match(r"^https?://", v, re.I):
        u = urllib.parse.urlsplit(v)
        if not _public_host(u.hostname or ""):
            return None, "not a public address"
        key = hashlib.sha1(v.encode()).hexdigest()[:16]
        for f in media_cache_dir().glob(key + ".*"):
            if f.stat().st_size > 0:
                return str(f), ""
        try:
            data = _http_get(v)
        except Exception as e:  # noqa: BLE001
            return None, f"download failed: {e}"
        if not data or data[:1] in (b"<", b"{"):
            return None, "that address did not return an image or video"
        dest = media_cache_dir() / (key + _sniff_ext(data, v))
        tmp = str(dest) + ".part"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest)
        path = str(dest)
        if path.endswith((".webp", ".avif")):
            path = _to_png(path)
        return path, ""
    for cand in (v, os.path.join(base_dir, v) if base_dir else v):
        cand = os.path.expanduser(cand)
        if os.path.isfile(cand):
            ap = os.path.abspath(cand)
            return (_to_png(ap) if ap.lower().endswith((".webp", ".avif")) else ap), ""
    return None, f"file not found: {v}"


# ================================================================ finding the sheet

def feed_dirs() -> list[Path]:
    h = Path.home()
    return [h / "Downloads", h / "Documents", h / "Desktop", h]


_STATE = lambda: Path.home() / ".nimbus" / "ecommerce.json"  # noqa: E731
FEED_RECENT_DAYS = 21


def remember_feed(path: str, template: str | None) -> None:
    try:
        p = _STATE()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"feed": path, "template": template or "", "at": time.time()}), encoding="utf-8")
    except OSError:
        pass


def last_state() -> dict:
    try:
        return json.loads(_STATE().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def find_feed(explicit: str | None = None) -> str:
    """The sheet the user means: what they named, else the one used last, else the newest CSV/products.json lying in
    Downloads/Documents/Desktop from the last weeks."""
    if explicit and explicit.strip():
        return explicit.strip()
    last = last_state().get("feed")
    if last and (is_url(last) or os.path.isfile(last)):
        return last
    newest, best = None, 0.0
    cutoff = time.time() - FEED_RECENT_DAYS * 86400
    for d in feed_dirs():
        try:
            for e in os.scandir(d):
                if e.is_file() and re.search(r"\.(csv|tsv)$|products.*\.json$", e.name, re.I):
                    t = e.stat().st_mtime
                    if t > cutoff and t > best:
                        newest, best = e.path, t
        except OSError:
            continue
    if newest:
        return newest
    raise SkillError("which sheet? give me the path to a CSV or Shopify products.json, or a store address")


# ================================================================ building

def sequence_name(template: str, handle: str) -> str:
    return f"{template} - {handle}"


def ratio_label(w: int, h: int) -> str:
    """1080x1920 -> '9x16' (file-name safe)."""
    if not w or not h:
        return "0x0"
    g = gcd(int(w), int(h))
    a, b = int(w) // g, int(h) // g
    if a > 32 or b > 32:                      # odd sizes: nearest simple ratio
        for n, d in ((16, 9), (9, 16), (1, 1), (4, 5), (5, 4), (4, 3), (3, 4), (21, 9), (2, 3), (3, 2)):
            if abs(w / h - n / d) < 0.02:
                return f"{n}x{d}"
        return f"{w}x{h}"
    return f"{a}x{b}"


def _ladder(key: str, rungs: list[str]) -> list[str]:
    if _caps is not None:
        try:
            return list(_caps.ladder(key, list(rungs)))
        except Exception:  # noqa: BLE001
            pass
    return list(rungs)


def _report(key: str, rung: str | None, ok: bool) -> None:
    if _caps is not None and rung:
        try:
            _caps.report(key, rung, ok)
        except Exception:  # noqa: BLE001
            pass


def build_options(o: dict, info: dict) -> dict:
    return {"template": info.get("name") or o.get("template") or DEFAULT_TEMPLATE,
            "templateId": info.get("sequenceId") or "",
            "fit": o.get("fit") or "fit",
            "swapOrder": _ladder("ecom_media_swap", ["projectitem", "remove_overwrite"]),
            "textOrder": _ladder("ecom_mgt_text", ["json", "plain"]),
            "bin": o.get("bin") or "Nimbus Products"}


def build_one(ctx, p: dict, info: dict, bopts: dict, base_dir: str) -> dict:
    """ONE nimbusEcomBuild call for one product (media is downloaded first); fallback overlays only if text is stubborn."""
    media = {}
    sizes = {}
    for kind in SLOT_MEDIA:
        if not have_slot(info, kind):
            continue
        val = p.get(kind)
        if not val:
            continue
        path, why = resolve_media(val, base_dir)
        if not path:
            raise SkillError(f"{kind} for {p['handle']}: {why}")
        media[kind] = path
        sz = image_size(path) if kind == "image" else None
        if sz:
            sizes[kind] = list(sz)
    row = {"handle": p["handle"], "texts": p["texts"], "media": media, "mediaSize": sizes, "line": p.get("line")}
    r = ctx.change("nimbusEcomBuild", {"rowJson": json.dumps(row), "optionsJson": json.dumps(bopts)},
                   undo_steps=lambda res: int(res.get("undoSteps", 1)), timeout=180)
    if hasattr(ctx, "_inexact"):
        ctx._inexact = True       # the host's undoSteps is a count of what it asked for (imports, bin, clone), not Premiere's undo stack:
        # mark the group inexact so 'undo everything' restores the snapshot instead of counting Ctrl+Z
    for s in r.get("slots", []):
        if s["kind"] == "media" and s.get("method"):
            _report("ecom_media_swap", s["method"], bool(s.get("ok")))
        if s["kind"] == "text" and s.get("method"):
            _report("ecom_mgt_text", s["method"], bool(s.get("ok")))
    stubborn = [s for s in r.get("slots", []) if s["kind"] == "text" and not s.get("ok") and s.get("stubborn")]
    if stubborn:
        _overlay_fallback(ctx, r, stubborn, p)
    return r


OVERLAY_POSITION = {"title": "top", "price": "center", "compare": "center", "discount": "top", "cta": "bottom"}


def _overlay_fallback(ctx, built: dict, stubborn: list[dict], p: dict) -> None:
    """MOGRT text would not set: draw the text with Pillow (titles.py helpers) and put it where the slot was."""
    try:
        from . import titles as T
    except ImportError:
        return
    w, h, fps = int(built.get("width") or 1920), int(built.get("height") or 1080), float(built.get("fps") or 30)
    for s in stubborn:
        text = p["texts"].get(s["field"], "")
        if not text:
            s["ok"], s["method"], s["note"] = True, "blank", "empty text: left blank"
            continue
        try:
            spec = T.build_spec("text", text, style="impact", animation="fade", position=OVERLAY_POSITION.get(s["field"], "center"),
                                seconds=max(0.5, float(s["end"]) - float(s["start"])))
            frames = max(2, int(round((float(s["end"]) - float(s["start"])) * fps)))
            path = T.render_overlay(spec, w, h, fps, frames, progress=ctx.progress, stopped=ctx.stopped)
            r = ctx.change("nimbusEcomOverlay", {"sequenceId": built["sequenceId"], "path": path, "bin": "Nimbus Graphics",
                                                 "track": s["track"], "start": s["start"], "seconds": float(s["end"]) - float(s["start"]),
                                                 "replaceClip": True}, undo_steps=lambda res: int(res.get("undoSteps", 1)), timeout=90)
            s["ok"] = s["verified"] = bool(r.get("verified"))
            s["method"] = "pillow_overlay"
            s["note"] = "drawn as an overlay (position approximate)" if s["ok"] else "overlay not confirmed"
        except SkillError as e:
            s["note"] = f"overlay failed: {e}"


def export_jobs(built: list[dict], folder: str, ext: str, exists=None) -> list[dict]:
    from . import export as X
    jobs, taken = [], set()
    for b in built:
        stem = X.safe_name(f"{b['handle']}_{ratio_label(b.get('width'), b.get('height'))}")
        path = X.unique_path(folder, stem, ext, lambda q: (exists or os.path.exists)(q) or q in taken)
        taken.add(path)
        jobs.append({"sequenceId": b["sequenceId"], "outputPath": path})
    return jobs


def queue_exports(ctx, built: list[dict], preset=None, folder=None) -> tuple[str, list[dict]]:
    """Queue every built sequence in Media Encoder and start the queue ONCE. Returns (what to tell, jobs)."""
    try:
        from . import export as X
    except ImportError:
        return "Exports not queued: the export skill is missing.", []
    prep = ctx.pp("nimbusExportPrepare", {"extraDirsJson": "[]", "wantPresets": True}, timeout=30)
    if not prep.get("ame"):
        return ("Built, but Media Encoder is not scriptable here, so nothing was queued: export each sequence from "
                "Premiere's Queue button."), []
    first = built[0]
    portrait = (first.get("height") or 0) > (first.get("width") or 0)
    arg = preset or ("vertical" if portrait else "youtube_1080")
    pr = X.resolve_preset(arg, prep.get("presets", []))
    dest = X._out_folder(folder, X.out_root() / "Product Videos")
    jobs = export_jobs(built, dest, pr["ext"])
    r = ctx.pp("nimbusEcomExport", {"jobsJson": json.dumps(jobs), "presetPath": pr["path"], "removeOnDone": True},
               timeout=60 + 15 * len(jobs))
    n = len(r.get("queued", []))
    bad = r.get("failed", [])
    msg = f"Queued {n} export{'s' if n != 1 else ''} in Media Encoder ({pr['label']}) to {dest}, started once."
    if not r.get("started") and n:
        msg = f"Queued {n} exports in Media Encoder to {dest}, but the queue did not start: press Start Queue in Media Encoder."
    if bad:
        msg += f" Not queued: {', '.join(b.get('handle') or b.get('sequenceId', '?') for b in bad)}."
    return msg, jobs


def run_batch(ctx, source=None, template=None, rows=None, limit=None, export=True, preset=None, folder=None,
              mapping=None, **opts) -> str:
    """Build one sequence per product. Returns the report."""
    src = find_feed(source)
    feed = load_feed(src, mapping, want=MAX_PRODUCTS)
    picked = select_rows(feed.rows, rows, limit)
    if not picked:
        raise SkillError("the sheet has no products")
    products = [make_product(r, opts) for r in picked]
    info = ctx.pp("nimbusEcomSlots", {"template": template or DEFAULT_TEMPLATE}, timeout=30)
    if not info.get("slots"):
        raise SkillError(describe_slots(info))
    # fetch media first so a bad image skips its row instead of failing mid-batch
    media_ok: dict[str, bool] = {}
    for p in products:
        if have_slot(info, "image") and p["image"]:
            path, _ = resolve_media(p["image"], feed.base_dir)
            media_ok[p["handle"]] = bool(path)
    todo, skipped = plan_rows(products, info, media_ok)
    if not todo:
        raise SkillError("nothing to build: " + "; ".join(f"{s['handle']} ({s['why']})" for s in skipped[:5]))
    bopts = build_options(dict(opts, template=template), info)
    built, failed = [], []
    with ctx.group("Product videos"):
        for i, p in enumerate(todo, start=1):
            ctx.progress(f"Product {i} of {len(todo)}: {p['handle']}")
            try:
                r = build_one(ctx, p, info, bopts, feed.base_dir)
            except SkillError as e:
                failed.append({"handle": p["handle"], "why": str(e)})
                if len(failed) >= 3 and not built:
                    raise SkillError(f"stopped after {len(failed)} failures: {failed[-1]['why']}") from e
                continue
            r["handle"] = p["handle"]
            built.append(r)
    remember_feed(src, template)
    exported = ""
    if export and built:
        try:
            exported, _ = queue_exports(ctx, built, preset, folder)
        except SkillError as e:
            exported = f"Built, not exported: {e}"
    return _report_text(info, feed, built, skipped, failed, exported, len(picked))


def _report_text(info, feed, built, skipped, failed, exported, asked) -> str:
    names = info.get("name") or DEFAULT_TEMPLATE
    parts = [f"Built {len(built)} of {asked} product videos from '{names}' ({feed.kind.replace('_', ' ')})."]
    weak = []
    for b in built:
        for s in b.get("slots", []):
            if not s.get("ok"):
                weak.append(f"{b['handle']}: {{{s['field']}}} {s.get('note') or 'not filled'}")
            elif not s.get("verified", True):
                weak.append(f"{b['handle']}: {{{s['field']}}} set but unverified")
            elif s.get("method") == "pillow_overlay":
                weak.append(f"{b['handle']}: {{{s['field']}}} as an overlay (template text would not set)")
    if built and not weak:
        parts.append("Every slot filled and read back.")
    if weak:
        parts.append("Check: " + "; ".join(weak[:6]) + ("; ..." if len(weak) > 6 else "") + ".")
    if skipped:
        parts.append("Skipped " + str(len(skipped)) + ": " + "; ".join(
            f"{s['handle']} (row {s['line']}, {s['why']})" for s in skipped[:8]) + ("; ..." if len(skipped) > 8 else "") + ".")
    if failed:
        parts.append("Failed " + str(len(failed)) + ": " + "; ".join(f"{f['handle']} ({f['why']})" for f in failed[:4]) + ".")
    for w in feed.warnings:
        parts.append(w + ".")
    if exported:
        parts.append(exported)
    parts.append("Say 'undo everything you just did' to take them all back.")
    return " ".join(parts)


def run_slots(ctx, template=None) -> str:
    return describe_slots(ctx.pp("nimbusEcomSlots", {"template": template or DEFAULT_TEMPLATE}, timeout=30))


def run_preview(ctx, which, source=None, template=None, **opts) -> str:
    """Build ONE product (no export) so the look can be checked."""
    return run_batch(ctx, source, template, rows=str(which), export=False, **opts)


# ================================================================ commands and tools

def _orig(ctx, captured: str) -> str:
    c = (captured or "").strip()
    src = getattr(ctx, "text", "") or ""
    m = re.search(re.escape(c), src, re.I) if c else None
    return (m.group(0) if m else c).strip().strip("\"'")


_FILE = r"(?P<src>(?:[a-z]:[\\/]|[\\/~.]|https?://)\S.*?|\w[\w.-]*\.(?:csv|tsv|json|com|in|store|co)\b\S*)"
_TPL = r"(?: (?:using|with|on|from) (?:the )?(?:sequence |template )(?:called |named )?(?P<tpl>[^\"]+?))?"


@command("ecommerce_each_in_sheet",
         r"(?:make|create|build|generate|do) (?:a )?(?:product )?videos? for (?:each|every|all) (?:the )?products?(?: in (?:this|the|my) (?:sheet|spreadsheet|csv|feed|catalog|catalogue|store))?" + _TPL,
         examples=["make a video for each product in this sheet", "make a video for every product in the csv",
                   "create a video for each product in my store"])
def ecommerce_each_cmd(ctx, tpl=None):
    return run_batch(ctx, None, _orig(ctx, tpl) if tpl else None)


@command("ecommerce_from_file",
         r"(?:make|create|build|generate) (?:the )?(?:product videos?|videos? for (?:the )?products?|videos? from)(?: from| in| for| using)? " + _FILE + _TPL,
         examples=["make product videos from C:\\Users\\Nick\\Downloads\\products.csv", "make product videos from ~/Downloads/shoes.csv",
                   "make product videos from mystore.com", "make product videos from https://mystore.in/collections/new"])
def ecommerce_from_file_cmd(ctx, src, tpl=None):
    return run_batch(ctx, _orig(ctx, src), _orig(ctx, tpl) if tpl else None)


@command("ecommerce_first_rows",
         r"(?:make|create|build|generate) (?:the )?(?:product videos?|videos? for (?:the )?products?) for (?:the )?(?:first|top) (?P<n>\d+) (?:rows?|products?)(?: (?:of|from|in) " + _FILE + r")?" + _TPL,
         examples=["make product videos for the first 3 products",
                   "make product videos for the first 10 rows of ~/Downloads/shoes.csv"],
         priority=1)
def ecommerce_first_cmd(ctx, n, src=None, tpl=None):
    return run_batch(ctx, _orig(ctx, src) if src else None, _orig(ctx, tpl) if tpl else None, limit=int(n))


@command("ecommerce_first_rows_short", r"product videos? for (?:the )?(?:first|top) (?P<n>\d+) (?:rows?|products?)",
         examples=["product videos for the first 5 rows"], priority=2)
def ecommerce_first_short_cmd(ctx, n):
    return run_batch(ctx, None, None, limit=int(n))


@command("ecommerce_preview",
         r"preview (?:the )?(?:product|row) (?P<n>\d+|[\w-]+?)(?: (?:from|of|in) " + _FILE + r")?" + _TPL,
         examples=["preview product 3", "preview product 12 from ~/Downloads/shoes.csv"])
def ecommerce_preview_cmd(ctx, n, src=None, tpl=None):
    return run_preview(ctx, n, _orig(ctx, src) if src else None, _orig(ctx, tpl) if tpl else None)


@command("ecommerce_slots",
         r"(?:which|what) slots (?:does|do) (?:the |this |my )?(?:product )?template (?:have|has|contain)(?: (?:called|named) (?P<tpl>.+))?",
         r"(?:show|list) (?:the )?(?:product )?template slots(?: (?:of|for) (?P<tpl2>.+))?",
         examples=["which slots does this template have", "what slots does the product template have", "show template slots"])
def ecommerce_slots_cmd(ctx, tpl=None, tpl2=None):
    t = tpl or tpl2
    return run_slots(ctx, _orig(ctx, t) if t else None)


@command("ecommerce_hinglish", r"har product ka video banao(?: " + _FILE + r")?",
         r"sab(?:hi)? products? ke (?:liye )?videos? banao(?: " + _FILE + r")?",
         examples=["har product ka video banao", "har product ka video banao ~/Downloads/shoes.csv"])
def ecommerce_hinglish_cmd(ctx, src=None):
    return run_batch(ctx, _orig(ctx, src) if src else None)


@tool("ecommerce_build",
      "Make one video per product from a sheet (CSV/TSV, Shopify product export CSV, or a storefront products.json file or "
      "store address): clones the template sequence, fills its {title} {price} {compare} {discount} {cta} MOGRT fields and "
      "swaps its {image} {video} placeholder clips, then queues exports as '{handle}_{ratio}'. One undo group; nothing deleted.",
      {"source": "CSV/TSV/products.json path or public store URL; default the last sheet used, else the newest in Downloads",
       "template": f"sequence name, default '{DEFAULT_TEMPLATE}'", "rows": "'first 5', '3', '2-6', '1,4,7' or a handle; default all",
       "limit": "first N products", "export": "true (default) queues Media Encoder exports; false builds only",
       "preset": "export preset phrase, default youtube 1080 (vertical for portrait templates)", "folder": "export folder",
       "currency": "'auto' (default), '₹', 'Rs.', '$'", "price_format": "default '{symbol}{amount}'",
       "discount_format": "default '{pct}% OFF'", "cta": f"default '{DEFAULT_CTA}'",
       "fit": "fit (default) or fill for placeholder media",
       "mapping": "{field: header} to name columns the aliases miss, fields: title price compare_at_price discount cta image video sku handle"},
      keywords=["ecommerce", "shopify", "product video", "csv", "sheet", "price", "discount", "batch", "template", "catalog",
                "har product ka video", "mogrt"])
def ecommerce_build_tool(ctx, source=None, template=None, rows=None, limit=None, export=True, preset=None, folder=None,
                         currency=None, price_format=None, discount_format=None, cta=None, fit=None, mapping=None):
    return run_batch(ctx, source, template, rows, limit, _truthy(export), preset, folder, mapping,
                     currency=currency, price_format=price_format, discount_format=discount_format, cta=cta, fit=fit)


@tool("ecommerce_slots", "List the slots (text fields and media placeholders, by name) a product template sequence has.",
      {"template": f"sequence name, default '{DEFAULT_TEMPLATE}'"}, keywords=["template", "slots", "mogrt", "placeholder"])
def ecommerce_slots_tool(ctx, template=None):
    return run_slots(ctx, template)


@tool("ecommerce_preview", "Build ONE product video from the sheet (no export) so the template can be checked.",
      {"which": "row number (1 = first product) or handle", "source": "sheet path or store URL, optional",
       "template": f"sequence name, default '{DEFAULT_TEMPLATE}'"}, keywords=["preview", "product", "template", "one"])
def ecommerce_preview_tool(ctx, which="1", source=None, template=None):
    return run_preview(ctx, which, source, template)


def _truthy(v) -> bool:
    return str(v).strip().lower() not in ("false", "0", "no", "off", "none", "")
