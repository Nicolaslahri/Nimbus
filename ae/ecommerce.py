"""One After Effects template comp x N products -> N videos (host: host/nimbus/ecommerce.jsx).

  "make 10 videos from this product sheet" / "make a video for each product in <file>" / "product videos for the first 5
  rows" / "preview product 3" / "which slots does this template have" / "render all product videos" /
  "har product ka video banao" / "delete the product comps"; tools ae_ecommerce_build, ae_template_slots.

The template is a comp called 'Template' (or the one you name). Its slots are found by name: text layers {title} {price}
{compare} {discount} {cta}, image/video placeholder layers {image} {video}, or Essential Properties with those names when
the template is used as a precomp layer. A layer comment 'fit:cover' or 'fit:contain' picks how media is fitted.

Feeds (all read here, nothing else is imported): a CSV/TSV with header aliases (title, price, compare_at_price, discount, cta,
image, video, sku, handle; Hinglish 'naam', 'daam'), a Shopify product export CSV (grouped by Handle, first variant), a
Shopify storefront products.json from a file or a public URL the user names (no credentials are ever sent). Images with an
http(s) address are downloaded to a cache folder, only for the feed the user gave.

Flow: aeEcomSlots (read the template, refuse Cinema 4D) -> aeEcomSnapshot (timestamped .aep copy, once) -> aeEcomBuild once per
product (one undo step each) -> optional social variants -> ae.render.render queued one after another, '{handle}_{ratio}'.
Everything host-side is written from Adobe's documentation and has never run in a real After Effects: every such spot is
marked VERIFY ON LAPTOP and tools/smoke_checks/ae_ecommerce.py checks it live.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

from .core import SkillError, command, num, tool

try:                                                    # these belong to other tasks: guard, never create them
    from . import render as R
except Exception:  # noqa: BLE001
    R = None
try:
    from . import platforms as P
except Exception:  # noqa: BLE001
    P = None
try:
    from . import comps as C
except Exception:  # noqa: BLE001
    C = None

SLOTS = ("title", "price", "compare", "discount", "cta", "image", "video")
TEXT_SLOTS = ("title", "price", "compare", "discount", "cta")
OPTIONAL_HIDE = ("compare", "discount")               # layers hidden when the row has no such value
PRODUCTS_FOLDER = "Products"
MARKER = "nimbus-ecom"                                  # CompItem.comment prefix: the comps Nimbus made (and may delete)

# ================================================================ feed: headers

# field -> normalized header names, most specific first. A header is normalized by _norm_header.
ALIASES: dict[str, list[str]] = {
    "handle": ["handle", "slug", "url handle", "product handle", "product id", "id"],
    "title": ["title", "product title", "product name", "name", "product", "item", "item name", "naam", "nam",
              "product ka naam", "product naam"],
    "price": ["variant price", "price", "sale price", "selling price", "offer price", "our price", "daam", "dam", "kimat",
              "keemat", "rate", "offer daam", "sale daam", "naya daam"],
    "compare": ["variant compare at price", "compare at price", "compare price", "compare", "mrp", "original price",
                "old price", "list price", "regular price", "was price", "purana daam", "asli daam", "puraana daam"],
    "discount": ["discount", "discount percent", "discount pct", "discount percentage", "percent off", "off percent", "off",
                 "chhoot", "chhut", "chhoot percent", "discount off"],
    "cta": ["cta", "call to action", "button", "button text", "cta text"],
    "image": ["image src", "image", "image url", "image link", "photo", "picture", "img", "image path", "product image",
              "tasveer", "photo url", "photo link", "image_src"],
    "video": ["video", "video url", "video link", "video path", "clip", "video src"],
    "sku": ["variant sku", "sku", "item code", "code", "product code"],
}


def _norm_header(h) -> str:
    t = str(h or "").replace("﻿", "").strip().lower().replace("%", " percent ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", t)).strip()


def map_headers(headers: list[str]) -> dict[str, int]:
    """field -> column index. For each field the first alias (most specific) that some header matches wins."""
    norm = [_norm_header(h) for h in headers]
    out: dict[str, int] = {}
    used: set[int] = set()
    for field, names in ALIASES.items():
        for a in names:
            if a in norm:
                i = norm.index(a)
                if i not in used:
                    out[field] = i
                    used.add(i)
                    break
    return out


# ================================================================ feed: values

_SYMBOLS = {"₹": "₹", "$": "$", "€": "€", "£": "£"}


def parse_price(v) -> float | None:
    """'₹1,299.00' / 'Rs. 499/-' / 499 / '499.5' -> float; '' / None / junk / 0-less -> None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v >= 0 else None
    t = str(v).strip().lower()
    if not t:
        return None
    t = re.sub(r"(?:rs\.?|inr|usd|eur|gbp|rupees?|₹|\$|€|£|/-|only)", " ", t)
    t = t.replace(",", "").strip()
    m = re.search(r"\d+(?:\.\d+)?", t)
    return float(m.group(0)) if m else None


def currency_of(v) -> str | None:
    """The symbol a raw price string carries ('$19' -> '$'), None when it has none."""
    t = str(v or "")
    for s in _SYMBOLS:
        if s in t:
            return s
    if re.search(r"\brs\.?|\binr\b|rupee", t, re.I):
        return "₹"
    return None


def _group_indian(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def fmt_price(x: float | None, symbol: str = "₹") -> str:
    """499 -> '₹499', 1299 -> '₹1,299', 129999 -> '₹1,29,999' (Indian grouping for the rupee), 499.5 -> '₹499.50'."""
    if x is None:
        return ""
    x = round(float(x), 2)                           # 499.995 must become 500, not '499.00'
    whole = int(x)
    frac = round(x - whole, 2)
    if abs(frac) < 0.005:
        body = _group_indian(whole) if symbol == "₹" else f"{whole:,}"
    else:
        body = (_group_indian(whole) if symbol == "₹" else f"{whole:,}") + f"{frac:.2f}"[1:]
    return f"{symbol}{body}"


def discount_percent(price: float | None, compare: float | None, given=None) -> int | None:
    """A discount column wins ('20%' / '20'); otherwise (compare - price) / compare when compare > price > 0."""
    if given not in (None, ""):
        g = parse_price(given)
        if g is not None and 0 < g < 100:
            return int(round(g))
    if price and compare and compare > price > 0:
        return int(round((compare - price) / compare * 100))
    return None


def slugify(s: str) -> str:
    t = re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")
    return t[:60]


def _row(n: int, **kw) -> dict:
    r = {"n": n, "handle": "", "title": "", "price": None, "compare": None, "discount": None, "cta": "", "image": "", "video": "",
         "sku": "", "price_raw": ""}
    r.update(kw)
    return r


def _finish(rows: list[dict]) -> list[dict]:
    """Fill handles (title slug, sku, or product-N), make them unique, derive the discount."""
    seen: dict[str, int] = {}
    for r in rows:
        h = slugify(r["handle"]) or slugify(r["title"]) or slugify(r["sku"]) or f"product-{r['n']}"
        k = seen.get(h, 0) + 1
        seen[h] = k
        r["handle"] = h if k == 1 else f"{h}-{k}"
        if r["compare"] is not None and r["price"] is not None and r["compare"] <= r["price"] and r["discount"] in (None, ""):
            r["compare"] = None                       # a 'compare' that is not higher shows nothing
        r["discount"] = discount_percent(r["price"], r["compare"], r["discount"])
    return rows


# ================================================================ feed: formats

def _cell(row: list, idx: dict, field: str) -> str:
    i = idx.get(field)
    return str(row[i]).strip() if i is not None and i < len(row) and row[i] is not None else ""


def _table(text: str) -> tuple[list[str], list[list[str]]]:
    text = text.lstrip("﻿")
    head = text.split("\n", 1)[0]
    delim = max((",", "\t", ";", "|"), key=lambda d: head.count(d))
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    if not rows:
        raise SkillError("the product sheet is empty")
    return [h.strip() for h in rows[0]], rows[1:]


def is_shopify_export(headers: list[str]) -> bool:
    n = {_norm_header(h) for h in headers}
    return "handle" in n and ("variant price" in n or "body html" in n or "vendor" in n)


def read_table_text(text: str) -> tuple[str, list[dict]]:
    """CSV/TSV text -> (kind, rows). kind is 'shopify-export' or 'csv'."""
    headers, body = _table(text)
    idx = map_headers(headers)
    if is_shopify_export(headers):
        return "shopify-export", _shopify_export(idx, body)
    if "title" not in idx and "handle" not in idx and "image" not in idx and "price" not in idx:
        raise SkillError("the sheet has no title, price or image column I know; headers seen: " + ", ".join(headers[:12]))
    rows = []
    for i, r in enumerate(body, 1):
        raw = _cell(r, idx, "price")
        rows.append(_row(i, handle=_cell(r, idx, "handle"), title=_cell(r, idx, "title"), price=parse_price(raw), price_raw=raw,
                         compare=parse_price(_cell(r, idx, "compare")), discount=_cell(r, idx, "discount") or None,
                         cta=_cell(r, idx, "cta"), image=_cell(r, idx, "image"), video=_cell(r, idx, "video"),
                         sku=_cell(r, idx, "sku")))
    return "csv", _finish(rows)


def _shopify_export(idx: dict, body: list[list[str]]) -> list[dict]:
    """Grouped by Handle in file order; the first variant row gives price and compare-at; the first Image Src wins."""
    groups: dict[str, dict] = {}
    for r in body:
        h = _cell(r, idx, "handle")
        if not h:
            continue
        g = groups.get(h)
        if g is None:
            raw = _cell(r, idx, "price")
            g = groups[h] = _row(len(groups) + 1, handle=h, title=_cell(r, idx, "title"), price=parse_price(raw), price_raw=raw,
                                 compare=parse_price(_cell(r, idx, "compare")), sku=_cell(r, idx, "sku"))
        else:
            if not g["title"]:
                g["title"] = _cell(r, idx, "title")
            if g["price"] is None:                      # first variant that has a price; a later variant never overrides
                raw = _cell(r, idx, "price")
                g["price"], g["price_raw"] = parse_price(raw), raw
                g["compare"] = parse_price(_cell(r, idx, "compare"))
        if not g["image"]:
            g["image"] = _cell(r, idx, "image")
    return _finish(list(groups.values()))


def read_products_json(obj) -> list[dict]:
    """Shopify storefront products.json ({"products": [...]}), a bare list, or {"product": {...}}."""
    if isinstance(obj, dict):
        prods = obj.get("products") if "products" in obj else ([obj["product"]] if "product" in obj else None)
    else:
        prods = obj
    if not isinstance(prods, list):
        raise SkillError("that JSON has no 'products' list; it should be a Shopify products.json")
    rows = []
    for i, p in enumerate(prods, 1):
        if not isinstance(p, dict):
            continue
        v = (p.get("variants") or [{}])[0] or {}
        imgs = p.get("images") or []
        img = ""
        if imgs and isinstance(imgs[0], dict):
            img = imgs[0].get("src") or ""
        elif imgs and isinstance(imgs[0], str):
            img = imgs[0]
        elif isinstance(p.get("image"), dict):
            img = p["image"].get("src") or ""
        raw = v.get("price")
        rows.append(_row(i, handle=p.get("handle") or "", title=p.get("title") or "", price=parse_price(raw),
                         price_raw="" if raw is None else str(raw), compare=parse_price(v.get("compare_at_price")),
                         image=img or "", sku=v.get("sku") or ""))
    return _finish(rows)


def _is_url(s) -> bool:
    return bool(re.match(r"https?://", str(s or "").strip(), re.I))


def products_json_url(url: str, page: int = 1) -> str:
    """The public endpoint for what the user named: shop root, /collections/x, /products/y or a products.json itself.
    Credentials in the address are refused."""
    u = urllib.parse.urlsplit(url.strip())
    if "@" in u.netloc:
        raise SkillError("only public product addresses are used; remove the username and password from the link")
    path = u.path.rstrip("/")
    if path.endswith("/products.json") or path == "/products.json":
        pass
    elif re.search(r"/products/[^/]+$", path):
        return urllib.parse.urlunsplit((u.scheme, u.netloc, path + ".json" if not path.endswith(".json") else path, "", ""))
    elif path.endswith(".json"):
        pass
    elif re.search(r"/collections/[^/]+$", path):
        path += "/products.json"
    else:
        path = (path + "/products.json") if path else "/products.json"
    q = dict(urllib.parse.parse_qsl(u.query))
    q.setdefault("limit", "250")
    if page > 1:
        q["page"] = str(page)
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, urllib.parse.urlencode(q), ""))


MAX_DOWNLOAD = 40 * 1024 * 1024


def http_get(url: str, max_bytes: int = MAX_DOWNLOAD, timeout: float = 25.0) -> bytes:
    """Plain public GET: no cookies, no credentials, http(s) only."""
    if not _is_url(url):
        raise SkillError(f"not a web address: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "Nimbus/1.0 (product video builder)", "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310  (scheme checked above)
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise SkillError(f"{url} is bigger than {max_bytes // 1048576} MB")
    return data


class Feed:
    def __init__(self, rows, kind, source, base_dir=None):
        self.rows, self.kind, self.source, self.base_dir = rows, kind, source, base_dir

    def __len__(self):
        return len(self.rows)


def read_feed(source, fetch=None, max_pages: int = 4) -> Feed:
    """source: a path (csv/tsv/json) or a public http(s) address. fetch(url) -> bytes is injectable for tests."""
    fetch = fetch or http_get
    src = str(source or "").strip().strip("\"'")
    if not src:
        raise SkillError("which product sheet? give a CSV file, a Shopify export or a products.json address")
    if _is_url(src):
        if re.search(r"\.(?:csv|tsv)(?:\?|$)", src, re.I):
            kind, rows = read_table_text(_decode(fetch(src)))
            return Feed(rows, kind, src)
        rows, page = [], 1
        while page <= max_pages:
            try:
                data = json.loads(_decode(fetch(products_json_url(src, page))))
            except json.JSONDecodeError as e:
                raise SkillError("that address did not return a products.json (is the shop public?)") from e
            except SkillError:
                raise
            except Exception as e:  # noqa: BLE001
                raise SkillError(f"could not read {src}: {e}") from e
            got = read_products_json(data)
            for g in got:
                g["n"] = len(rows) + 1
                rows.append(g)
            if len(got) < 250 or "/products/" in src:
                break
            page += 1
        return Feed(rows, "products.json", src)
    p = Path(os.path.expanduser(src))
    if not p.is_file():
        raise SkillError(f"I could not find the product sheet {p}")
    text = _decode(p.read_bytes())
    if p.suffix.lower() == ".json" or text.lstrip().startswith(("{", "[")):
        try:
            return Feed(read_products_json(json.loads(text)), "products.json", str(p), p.parent)
        except json.JSONDecodeError as e:
            raise SkillError(f"{p.name} is not valid JSON: {e}") from e
    kind, rows = read_table_text(text)
    return Feed(rows, kind, str(p), p.parent)


def _decode(b: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return b.decode(enc)
        except UnicodeError:
            continue
    return b.decode("utf-8", "replace")


# ================================================================ media cache

_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp", ".mp4", ".mov", ".m4v", ".webm", ".avi"}


def cache_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".nimbus" / "cache" / "ecommerce"


def _sniff_ext(data: bytes) -> str:
    """The file type the bytes really are ('' when unknown): a CDN may answer a .jpg address with PNG or WebP."""
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ""


def download(url: str, folder: Path | None = None, fetch=None) -> str:
    """http(s) image or video -> a file in the cache folder (named by the address, so a second run reuses it)."""
    folder = folder or cache_dir()
    ext = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    ext = ext if ext in _EXT else ".jpg"
    dest = folder / (hashlib.sha1(url.encode()).hexdigest()[:16] + ext)
    if dest.is_file() and dest.stat().st_size > 0:
        return str(dest)
    folder.mkdir(parents=True, exist_ok=True)
    data = (fetch or http_get)(url)
    if not data:
        raise SkillError("empty download")
    real = _sniff_ext(data)
    if real and real != dest.suffix:
        dest = dest.with_suffix(real)
        if dest.is_file() and dest.stat().st_size > 0:
            return str(dest)
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    return str(dest)


def resolve_media(value: str, base_dir, fetch=None, folder=None) -> str:
    """'' -> ''; an address -> downloaded path; a file path (relative to the feed's folder) -> absolute path or SkillError."""
    v = str(value or "").strip()
    if not v:
        return ""
    if _is_url(v):
        return download(v, folder, fetch)
    p = Path(os.path.expanduser(v))
    if not p.is_absolute() and base_dir:
        p = Path(base_dir) / p
    if not p.is_file():
        raise SkillError(f"file not found: {v}")
    return str(p)


# ================================================================ rows -> host payload

def payload(row: dict, symbol: str = "₹", discount_format: str = "{n}% OFF") -> dict:
    """What aeEcomBuild gets: slot -> text (None = leave the template's text), media paths, the handle."""
    sym = currency_of(row.get("price_raw")) or symbol
    d = row.get("discount")
    return {"handle": row["handle"], "n": row["n"],
            "text": {"title": row.get("title") or None, "price": fmt_price(row.get("price"), sym) or None,
                     "compare": fmt_price(row.get("compare"), sym) if row.get("compare") else None,
                     "discount": discount_format.format(n=d) if d else None, "cta": row.get("cta") or None},
            "media": {"image": row.get("image") or None, "video": row.get("video") or None}}


def select(rows: list[dict], rows_spec=None, limit=None) -> list[dict]:
    """rows_spec: '3', '2-4', [1, 3], 3; limit: the first N. 1-based feed positions."""
    if rows_spec in (None, "", "all"):
        chosen = list(rows)
    else:
        want: list[int] = []
        spec = rows_spec if isinstance(rows_spec, (list, tuple)) else re.split(r"[,\s]+", str(rows_spec))
        for s in spec:
            m = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", str(s).strip())
            if m:
                want += list(range(int(m.group(1)), int(m.group(2)) + 1))
            elif str(s).strip().isdigit():
                want.append(int(s))
        bad = [w for w in want if w < 1 or w > len(rows)]
        if bad or not want:
            raise SkillError(f"the sheet has {len(rows)} products; there is no row {bad[0] if bad else rows_spec}")
        chosen = [rows[w - 1] for w in dict.fromkeys(want)]
    if limit:
        chosen = chosen[:max(1, int(limit))]
    return chosen


# ================================================================ the job

_LAST: dict = {"source": None}


def default_feed() -> str | None:
    """The sheet used last, else the newest product sheet in Downloads or Desktop (csv/tsv/json with 'product' in the name)."""
    if _LAST["source"]:
        return _LAST["source"]
    found = []
    for d in ("Downloads", "Desktop", "Documents"):
        root = Path(os.path.expanduser("~")) / d
        if root.is_dir():
            for f in root.glob("*"):
                if f.suffix.lower() in (".csv", ".tsv", ".json") and "product" in f.name.lower():
                    found.append(f)
    return str(max(found, key=lambda f: f.stat().st_mtime)) if found else None


def _plain(msg: str) -> str:
    m = re.search(r"template: (.*)", str(msg), re.S)
    return m.group(1).strip() if m else str(msg)


def slots(ctx, template: str = "Template", check: bool = False) -> dict:
    """aeEcomSlots. check=True also refuses a template that uses the Cinema 4D renderer (raises SkillError)."""
    try:
        return ctx.ae("aeEcomSlots", {"optionsJson": json.dumps({"template": template or "Template", "check": bool(check)})}, timeout=30,
                      read=True)
    except SkillError as e:
        raise SkillError(_plain(e)) from e


def probe(ctx, image: str | None = None) -> dict:
    """Capability probe: every host call this skill relies on that has never run in a real After Effects (TextDocument write,
    sourceRectAtTime, boxTextSize, CompItem.duplicate, replaceSource on footage and precomp layers, Essential Properties
    group, comp.renderer, app.fonts, Project.usedFonts, expression errors, importFile). Each entry is {ok, value|error}."""
    return ctx.ae("aeEcomProbe", {"optionsJson": json.dumps({"image": image} if image else {})}, timeout=60)


def slots_sentence(r: dict) -> str:
    have = r.get("slots") or []
    if not have:
        return (f"{r.get('template', 'Template')} has no slots. Name text layers {{title}} {{price}} {{compare}} {{discount}} "
                f"{{cta}} and image or video placeholders {{image}} {{video}}.")
    by: dict[str, list[str]] = {}
    for s in have:
        by.setdefault(s["slot"], []).append(s["kind"] + (f" in {s['comp']}" if s.get("comp") and s["comp"] != r.get("template") else ""))
    parts = [f"{{{k}}} ({', '.join(dict.fromkeys(v))})" for k, v in by.items()]
    missing = [f"{{{k}}}" for k in ("title", "price", "image") if k not in by]
    out = f"{r.get('template')} has {len(by)} slot{'s' if len(by) != 1 else ''}: {', '.join(parts)}."
    if missing:
        out += f" Not found: {', '.join(missing)}."
    return out


def _ratio_tag(w, h) -> str:
    key = P.from_size(w, h) if P else None
    if key:
        return P.ratio(key).replace(":", "x")
    from math import gcd
    g = gcd(int(w), int(h)) or 1
    return f"{int(w) // g}x{int(h) // g}"


def _out_path(out_dir, handle: str, ratio_tag: str, template: str) -> str | None:
    if R is None:
        return None
    key = R.resolve_key(template)
    info = R.TEMPLATE_INFO.get(key or "", {"ext": "mov"})
    base = f"{R.clean_name(handle)}_{ratio_tag}"
    root = Path(out_dir) if out_dir else R.render_dir() / "Products"
    if info.get("sequence"):
        return str(root / base / f"{base}_[#####].{info['ext']}")
    return str(root / f"{base}.{info['ext']}")


def _fatal(msg: str) -> bool:
    return "template:" in str(msg)


def build(ctx, source=None, template: str = "Template", rows=None, limit=None, render=True, render_template="h264",
          variants=None, out_dir=None, currency: str = "₹", discount_format: str = "{n}% OFF", preview: bool = False,
          fetch=None, shrink: bool = True) -> dict:
    """The whole job. Returns {summary, built, skipped, failed, jobs}. Raises SkillError before touching After Effects when
    the feed, the template or the render template is wrong."""
    src = source or default_feed()
    if not src:
        raise SkillError("which product sheet? say 'make a video for each product in <file>'")
    feed = read_feed(src, fetch)
    _LAST["source"] = src
    chosen = select(feed.rows, rows, limit)
    if not chosen:
        raise SkillError("the sheet has no products")
    tpl = template or "Template"

    skipped, todo = [], []
    for r in chosen:
        why = "no price" if r.get("price") is None else "no image" if not (r.get("image") or "").strip() else ""
        if why:
            skipped.append({"n": r["n"], "handle": r["handle"], "reason": why})
        else:
            todo.append(r)
    if not todo:
        raise SkillError("every product is missing an image or a price: " + ", ".join(f"{s['handle']} ({s['reason']})" for s in skipped[:6]))

    sl = slots(ctx, tpl, check=True)                                   # fails here when the template is missing or uses Cinema 4D
    if not sl.get("slots"):
        raise SkillError(slots_sentence(sl))
    ratio_keys = []
    if variants:
        keys = P.parse_list(variants) if isinstance(variants, str) else [P.canon(v) for v in variants]
        ratio_keys = [k for k in keys if k]
        if not ratio_keys and variants:
            raise SkillError(f"variants must be platform names ({', '.join(P.PLATFORMS) if P else ''})")
    rtemplate = render_template
    if render and R is not None:                           # a missing output template should stop us before anything is built
        prep = R.prepare(ctx, tpl)
        R.choose_template(rtemplate, prep.get("templates") or [])

    ready = []
    for r in todo:                                         # downloads: only for the feed the user gave
        try:
            media = {"image": resolve_media(r["image"], feed.base_dir, fetch), "video": resolve_media(r.get("video"), feed.base_dir, fetch)}
        except SkillError as e:
            skipped.append({"n": r["n"], "handle": r["handle"], "reason": str(e)})
            continue
        except Exception as e:  # noqa: BLE001
            skipped.append({"n": r["n"], "handle": r["handle"], "reason": f"download failed: {e}"})
            continue
        ready.append(dict(r, image=media["image"], video=media["video"]))
    if not ready:
        raise SkillError("no product could be built: " + "; ".join(f"{s['handle']}: {s['reason']}" for s in skipped[:5]))

    opts = {"template": tpl, "folder": PRODUCTS_FOLDER, "shrink": bool(shrink), "open": True}
    built: list[dict] = []
    failed = None
    with ctx.group("product videos"):
        ctx.ae("aeEcomSnapshot", {"label": "product videos"}, timeout=90, read=True)       # one timestamped .aep copy, no approval
        for r in ready:
            if ctx.stopped():
                failed = {"n": r["n"], "handle": r["handle"], "problems": ["stopped"], "template": False}
                break
            ctx.progress(f"product {r['n']}: {r['handle']}")
            try:
                res = ctx.change("aeEcomBuild", {"rowJson": json.dumps(payload(r, currency, discount_format)),
                                                 "optionsJson": json.dumps(opts)}, timeout=90)
            except SkillError as e:
                if _fatal(str(e)):
                    failed = {"n": r["n"], "handle": r["handle"], "problems": [_plain(e)], "template": True}
                    break
                skipped.append({"n": r["n"], "handle": r["handle"], "reason": str(e)})
                continue
            if res.get("failed"):                          # expression error or missing font: it will repeat for every row
                failed = {"n": r["n"], "handle": r["handle"], "problems": res.get("problems") or ["template problem"], "template": True}
                break
            built.append(dict(res, n=r["n"], handle=r["handle"]))
        if built and ratio_keys and not failed and C is not None:
            for b in built:
                _variants(ctx, b, ratio_keys)

    jobs: list[dict] = []
    if render and built and not failed and not preview:
        for b in built:
            for c in [b["comp"]] + list(b.get("variants") or []):
                tag = _ratio_tag(c.get("width", 0), c.get("height", 0))
                j = R.render(ctx, {"id": c.get("id"), "name": c["name"]}, rtemplate, out_path=_out_path(out_dir, b["handle"], tag, rtemplate))
                jobs.append({"handle": b["handle"], "comp": c["name"], "job": j.get("id") if isinstance(j, dict) else j,
                             "out": j.get("out") if isinstance(j, dict) else None})
    out = {"built": built, "skipped": skipped, "failed": failed, "jobs": jobs, "feed": feed.kind, "slots": sl.get("slots"),
           "preview": preview, "rendered": bool(jobs)}
    out["summary"] = summary(out, len(chosen))
    return out


def _variants(ctx, b: dict, keys: list[str]) -> None:
    comp = b["comp"]
    ts = C.targets_for(keys, (comp.get("width"), comp.get("height")))
    if not ts:
        return
    spec = {"targets": ts, "method": "precomp", "mode": "fill", "compId": comp.get("id"), "open": False}
    r = ctx.change("aeCompVariant", {"specJson": json.dumps(spec)}, timeout=90)
    vs = r.get("variants") or []
    if vs:                                                  # file them under Products and mark them so 'delete' finds them
        ctx.change("aeEcomAdopt", {"idsJson": json.dumps([v["id"] for v in vs]), "handle": b["handle"], "folder": PRODUCTS_FOLDER})
    b["variants"] = vs


def summary(r: dict, asked: int) -> str:
    built, skipped, failed = r["built"], r["skipped"], r["failed"]
    s = []
    if r["preview"] and built:
        s.append(f"Built {built[0]['comp']['name']} and opened it.")
    elif built:
        s.append(f"Built {len(built)} of {asked} product comp{'s' if len(built) != 1 else ''} in {PRODUCTS_FOLDER}.")
    warn = [f"{b['handle']}: {w}" for b in built for w in (b.get("warnings") or [])]
    if failed:
        s.append(f"Stopped at product {failed['n']} ({failed['handle']}): {'; '.join(failed['problems'])}. Nothing was rendered.")
    if r["rendered"]:
        s.append(f"Queued {len(r['jobs'])} render{'s' if len(r['jobs']) != 1 else ''} one after another.")
    if skipped:
        s.append("Skipped: " + "; ".join(f"{x['handle']} ({x['reason']})" for x in skipped[:8]) + (" ..." if len(skipped) > 8 else "") + ".")
    if warn:
        s.append("Heads up: " + "; ".join(warn[:5]) + ".")
    return " ".join(s) or "Nothing was built."


# ================================================================ existing product comps

def product_comps(ctx) -> list[dict]:
    r = ctx.ae("aeEcomList", {"optionsJson": json.dumps({"folder": PRODUCTS_FOLDER})})
    return r.get("comps") or []


def render_all(ctx, render_template="h264", out_dir=None) -> dict:
    cs = [c for c in product_comps(ctx) if not c.get("nested")]
    if not cs:
        raise SkillError("there are no product comps yet; build them first")
    if R is None:
        raise SkillError("rendering is not available")
    jobs = []
    for c in cs:
        handle = c.get("handle") or c["name"]
        j = R.render(ctx, {"id": c.get("id"), "name": c["name"]}, render_template,
                     out_path=_out_path(out_dir, handle, _ratio_tag(c.get("width", 0), c.get("height", 0)), render_template))
        jobs.append({"handle": handle, "comp": c["name"], "job": j.get("id") if isinstance(j, dict) else j})
    return {"jobs": jobs, "summary": f"Queued {len(jobs)} render{'s' if len(jobs) != 1 else ''} one after another."}


def delete_product_comps(ctx) -> str:
    cs = product_comps(ctx)
    if not cs:
        return "There are no product comps made by Nimbus in Products."
    with ctx.group("delete product comps"):
        r = ctx.change("aeEcomDelete", {"optionsJson": json.dumps({"folder": PRODUCTS_FOLDER, "ids": [c["id"] for c in cs]})})
    return f"Deleted {r.get('removed', 0)} product comp{'s' if r.get('removed', 0) != 1 else ''}."


# ================================================================ phrases and tools

def _raw(ctx, slot: str | None) -> str | None:
    """The slot as the user typed it: normalize() lower-cased the text, but a path is case-sensitive."""
    if not slot:
        return None
    t = getattr(ctx, "text", "") or ""
    i = t.lower().rfind(slot.lower())
    return (t[i:i + len(slot)] if i >= 0 else slot).strip().strip("\"'")


def _tell(r: dict) -> str:
    return r["summary"]


@command("ae_template_slots",
         r"(?:which|what) slots? (?:does|has|have) (?:this|the|my) (?:product )?template(?: comp)? (?:have|got|contain)",
         r"(?:list|show)(?: me)? (?:the )?(?:template )?slots(?: (?:of|in) (?:this|the) template)?",
         r"template (?:slots|ke slots)",
         examples=["which slots does this template have"], priority=4)
def slots_command(ctx):
    return slots_sentence(slots(ctx))


@command("ae_ecom_from_sheet",
         r"(?:make|create|build)(?: me)? (?P<n>{num}) (?:product )?videos? from (?:this|the|my) (?:product )?(?:sheet|feed|csv|list|file)",
         r"(?:make|create|build)(?: me)? (?:a )?(?:product )?videos? (?:for|from) (?:each|every|all) (?:the )?product in (?P<src>.+)",
         r"(?:make|create|build)(?: me)? (?:a )?(?:product )?videos? for (?:each|every|all)(?: the)? products?",
         r"(?:product )?videos? for (?:the )?first (?P<n2>{num}) (?:rows?|products?)(?: (?:in|of|from) (?P<src2>.+))?",
         r"(?:har|sabhi|saare) products? (?:ka|ke) videos? (?:banao|bana do|bana de)(?: (?:from|in) (?P<src3>.+))?",
         examples=["make 10 videos from this product sheet", "make a video for each product in products.csv",
                   "product videos for the first 5 rows", "har product ka video banao"], priority=4)
def make_from_sheet(ctx, n=None, src=None, n2=None, src2=None, src3=None):
    count = n or n2
    return _tell(build(ctx, _raw(ctx, src or src2 or src3), limit=int(num(count)) if count else None))


@command("ae_ecom_preview", r"preview (?:the )?product (?P<n>\d+)(?: (?:from|in) (?P<src>.+))?",
         r"(?:build|make) (?:only )?product (?P<n2>\d+) (?:first|only)", examples=["preview product 3"], priority=4)
def preview_command(ctx, n=None, src=None, n2=None):
    return _tell(build(ctx, _raw(ctx, src), rows=int(n or n2), render=False, preview=True))


@command("ae_ecom_render_all", r"render all (?:the )?product videos?", r"(?:saare|sabhi|har) product (?:videos?|comps?) render kar do",
         examples=["render all product videos"], priority=4)
def render_all_command(ctx):
    return render_all(ctx)["summary"]


@command("ae_ecom_delete", r"(?:delete|remove) (?:all )?(?:the )?product comps", examples=["delete the product comps"], priority=4)
def delete_command(ctx):
    return delete_product_comps(ctx)


@tool("ae_ecommerce_build",
      "Make one video per product from a product sheet and a template comp. source: a CSV/TSV, a Shopify product export CSV, "
      "a products.json file or a public shop address (omit to reuse the last sheet). The template comp (default 'Template') has "
      "text layers named {title} {price} {compare} {discount} {cta} and image/video placeholder layers {image} {video} (or "
      "Essential Properties with those names). Each product becomes a duplicate of the template in the 'Products' folder; nested "
      "precomps holding slots are duplicated too. Rows without a price or image are skipped and listed. Stops at the first "
      "expression error or missing font. Saves a timestamped .aep copy first; one undo step per product; renders are queued one "
      "after another as '<handle>_<ratio>'. rows: '3', '2-4' or a list (1-based); limit: the first N; preview=true builds one "
      "and opens it without rendering.",
      {"source": "path or public URL of the product sheet / products.json", "template": "template comp name (default Template)",
       "rows": "which rows: '3', '2-4' or [1,3]", "limit": "only the first N rows", "render": "bool, queue renders (default true)",
       "render_template": "prores422|prores4444|png_seq|h264 (default h264)", "variants": "social sizes to add per product, e.g. 'reels, square'",
       "out_dir": "folder for the videos", "currency": "symbol when the sheet has none (default ₹)", "preview": "bool, build only, open it",
       "shrink": "bool, shrink text to the template box width (default true)"},
      keywords=["product", "ecommerce", "shopify", "csv", "sheet", "feed", "template", "bulk", "videos", "catalogue", "price", "each product"])
def build_tool(ctx, source=None, template="Template", rows=None, limit=None, render=True, render_template="h264", variants=None,
               out_dir=None, currency="₹", preview=False, shrink=True):
    return build(ctx, source, template, rows, limit, render, render_template, variants, out_dir, currency, preview=preview, shrink=shrink)


@tool("ae_template_slots",
      "List the slots a product template comp has (text {title} {price} {compare} {discount} {cta}, media {image} {video}), "
      "also inside nested precomps and Essential Properties. Says which are missing and whether the comp uses Cinema 4D.",
      {"template": "template comp name (default Template)"},
      keywords=["template", "slots", "product", "placeholder", "ecommerce"])
def slots_tool(ctx, template="Template"):
    r = slots(ctx, template)
    return dict(r, summary=slots_sentence(r))
