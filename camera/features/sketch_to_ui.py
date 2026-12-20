"""Sketch to UI: hold a hand-drawn page layout to the camera and get an HTML/CSS scaffold.

Flow: one snapshot -> deskew (camera/docscan_cv.py when the doc-scan feature has landed, else the whole frame) ->
one vision call that returns the layout as JSON (regions with a type, a box in percent and the label written in the
box) -> a deterministic Python generator turns that JSON into semantic HTML. No model writes the markup, so the
structure is the same every time and every label is escaped.

Privacy: one snapshot, local vision unless the user turned on cloud for this feature (camera.vision handles the
notice), nothing is saved. The result card shows the code with Copy, Save as... and Open preview.
  - Save as... asks again on a confirm card, then writes exactly one file: ~/Projects/sketch-<stamp>/index.html.
    That is the only place this feature writes to the user's disk.
  - Open preview shows the page in the default browser from a short-lived private temp file (removed after
    PREVIEW_TTL_S); if the page was already saved it opens the saved file instead.
"""
import html as _html
import importlib
import json
import os
import pathlib
import re
import tempfile
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass, field

from . import FeatureSpec, Result, register_feature

FEATURE_ID = "sketch-to-ui"
TYPES = ("header", "nav", "hero", "card-grid", "text", "button", "image", "form", "footer")
MAX_REGIONS = 40
MAX_DEPTH = 3
PREVIEW_TTL_S = 300.0
PENDING_TTL_S = 1800.0
FOOTNOTE = "Camera used for 2 s, nothing saved"
UNREADABLE = "I could not read the layout. Hold the sketch flat and well lit so it fills most of the view, then try again."

LAYOUT_PROMPT = (
    "This is a photo of a hand-drawn website or app layout (a wireframe). List the regions you can see as JSON and "
    "nothing else. Format: {\"regions\":[{\"type\":T,\"x\":X,\"y\":Y,\"w\":W,\"h\":H,\"label\":\"text written in the box "
    "or null\",\"children\":[]}]} where T is one of header, nav, hero, card-grid, text, button, image, form, footer. "
    "x, y, w and h are the box in percent of the sketch (x,y is the top-left corner, all 0 to 100). For a card-grid "
    "give \"columns\" (how many cards across) and put each card in \"children\" when the cards have their own writing. "
    "Children use percent of their parent box. Read labels exactly as written and use null when a box has no writing. "
    "Do not invent regions.")
SYSTEM = ("You read hand-drawn wireframes for the user, who is holding one up on purpose. Reply with JSON only. "
          "Describe boxes and the words written in them. If a person is in the picture, ignore them.")

_ALIASES = {
    "cards": "card-grid", "card-grid": "card-grid", "cardgrid": "card-grid", "grid": "card-grid", "cards-grid": "card-grid",
    "gallery": "card-grid", "features": "card-grid", "navbar": "nav", "nav-bar": "nav", "navigation": "nav", "menu": "nav",
    "banner": "hero", "jumbotron": "hero", "img": "image", "picture": "image", "photo": "image", "video": "image",
    "heading": "text", "title": "text", "paragraph": "text", "section": "text", "content": "text", "cta": "button",
    "btn": "button", "input": "form", "contact": "form", "signup": "form", "sign-up": "form", "bottom": "footer",
    "top": "header", "topbar": "header", "top-bar": "header",
}


# ---------------------------------------------------------------- what the user asked for
_STYLE_RES = (("tailwind", re.compile(r"\btailwind(?:\s*css)?\b", re.I)),
              ("nickflix", re.compile(r"\bnick\s*-?\s*flix\b", re.I)),
              ("plain", re.compile(r"\b(?:plain|vanilla|normal|regular)\s+css\b|\bno\s+framework\b", re.I)))


def parse_style(text: str) -> str:
    for name, rx in _STYLE_RES:
        if rx.search(text or ""):
            return name
    return "plain"


# ---------------------------------------------------------------- the layout model
@dataclass
class Region:
    type: str
    x: float
    y: float
    w: float
    h: float
    label: str | None = None
    columns: int = 0
    children: list = field(default_factory=list)
    order: int = 0


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*%?\s*", v)
        return float(m.group(1)) if m else None
    return None


def _norm_type(t) -> str:
    k = re.sub(r"[\s_]+", "-", str(t or "").strip().lower())
    if k in TYPES:
        return k
    return _ALIASES.get(k, "text")


def _clean_label(v) -> str | None:
    if v is None or isinstance(v, (dict, list)):
        return None
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(v)).strip()
    s = re.sub(r"\s+", " ", s)
    if not s or s.lower() in ("null", "none", "n/a"):
        return None
    return s[:120]


def _region_from(o, depth: int, counter: list):
    if not isinstance(o, dict) or counter[0] >= MAX_REGIONS:
        return None
    box = o.get("bbox") or o.get("box")
    if isinstance(box, (list, tuple)) and len(box) == 4:
        x, y, w, h = (_num(b) for b in box)
    else:
        x, y, w, h = (_num(o.get(k)) for k in ("x", "y", "w", "h"))
        if w is None and h is None:
            w, h = _num(o.get("width")), _num(o.get("height"))
    if None in (x, y, w, h) or w <= 0 or h <= 0:
        return None
    x, y = min(max(x, 0.0), 99.0), min(max(y, 0.0), 99.0)
    w, h = max(1.0, min(w, 100.0 - x)), max(1.0, min(h, 100.0 - y))
    counter[0] += 1
    cols = _num(o.get("columns") if o.get("columns") is not None else o.get("cols"))
    r = Region(_norm_type(o.get("type")), x, y, w, h, _clean_label(o.get("label") if "label" in o else o.get("text")),
               columns=max(0, min(int(cols), 6)) if cols else 0, order=counter[0])
    kids = o.get("children")
    if depth < MAX_DEPTH and isinstance(kids, list):
        r.children = [c for c in (_region_from(k, depth + 1, counter) for k in kids) if c is not None]
    return r


def _json_candidates(text: str):
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S | re.I)
    if fence:
        yield fence.group(1).strip()
    yield t
    for a, b in (("{", "}"), ("[", "]")):
        i, j = t.find(a), t.rfind(b)
        if 0 <= i < j:
            yield t[i:j + 1]


def parse_layout(text: str):
    """The model's reply -> list of Region, or None when it is not a usable layout."""
    for cand in _json_candidates(text):
        try:
            data = json.loads(cand)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            for key in ("regions", "layout", "sections", "elements"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                data = [data] if "type" in data else None
        if not isinstance(data, list):
            continue
        counter = [0]
        regions = [r for r in (_region_from(o, 0, counter) for o in data) if r is not None]
        if regions:
            return regions
    return None


def regions_from_dicts(items) -> list:
    """Build regions from plain dicts (tests, or a caller that already has the JSON)."""
    counter = [0]
    return [r for r in (_region_from(o, 0, counter) for o in items) if r is not None]


# ---------------------------------------------------------------- reading order
def group_rows(regions) -> list:
    """Sort top to bottom, left to right, and put boxes that share a band side by side in one row. Two boxes that
    overlap each other are not side by side: the one that sorts later drops to the next row. Deterministic."""
    ordered = sorted(regions, key=lambda r: (round(r.y), round(r.x), r.order))
    rows: list = []
    for r in ordered:
        placed = False
        if rows:
            row = rows[-1]
            top, bottom = min(q.y for q in row), max(q.y + q.h for q in row)
            v = min(bottom, r.y + r.h) - max(top, r.y)
            clash = any(min(q.x + q.w, r.x + r.w) - max(q.x, r.x) > 0.3 * min(q.w, r.w) for q in row)
            if v >= 0.5 * min(r.h, bottom - top) and not clash:
                row.append(r)
                placed = True
        if not placed:
            rows.append([r])
    return [sorted(row, key=lambda q: (q.x, q.order)) for row in rows]


def _card_count(r: Region) -> int:
    if r.children:
        rows = group_rows(r.children)
        return max(len(x) for x in rows) if rows else len(r.children)
    return r.columns or 3


def describe_regions(regions) -> list:
    """Short names in reading order, for the card's tile: ['header', '3-card grid', 'footer']."""
    out = []
    for row in group_rows(regions):
        for r in row:
            out.append(f"{_card_count(r)}-card grid" if r.type == "card-grid" else r.type)
    return out


# ---------------------------------------------------------------- the generator
_PLAIN_CSS = """\
*{box-sizing:border-box}body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.5;color:#1c1c22;background:#fff}
a{color:inherit}.page{max-width:72rem;margin:0 auto;padding:0 1.5rem}main{display:grid;gap:2.5rem;padding:2.5rem 0}
.row,.cards{display:grid;gap:1.5rem}.cards{grid-template-columns:repeat(var(--cols,3),1fr)}
header,nav,footer{padding:1.25rem 0;display:flex;gap:1.5rem;align-items:center;flex-wrap:wrap}
header{border-bottom:1px solid #0002}footer{border-top:1px solid #0002;color:#555}.brand{font-weight:700;font-size:1.25rem}
nav a{text-decoration:none}.hero{padding:4rem 0;text-align:center}.hero h1,.hero h2{font-size:2.5rem;margin:0 0 .5rem}
.btn{display:inline-block;padding:.65rem 1.25rem;border-radius:.5rem;background:#1c1c22;color:#fff;text-decoration:none;border:0;font:inherit;cursor:pointer}
.card{border:1px solid #0002;border-radius:.75rem;padding:1.25rem;display:grid;gap:.75rem;align-content:start}
.ph{margin:0;display:grid;place-items:center;min-height:10rem;background:#0000000d;border:1px dashed #0004;border-radius:.75rem;color:#555}
form{display:grid;gap:.75rem;max-width:32rem}label{display:grid;gap:.25rem;font-size:.9rem}input,textarea{font:inherit;padding:.55rem .7rem;border:1px solid #0004;border-radius:.4rem}
@media (max-width:720px){.row,.cards{grid-template-columns:1fr!important}}"""

_NICKFLIX_CSS = """\
:root{--paper:#faf7f6;--ink:#161616;--red:#b31212;--black:#101012}
*{box-sizing:border-box}body{margin:0;font-family:"Funnel Display",system-ui,sans-serif;line-height:1.5;color:var(--ink);background:var(--paper)}
h1,h2,h3{font-weight:700;letter-spacing:-.02em}h1 em,h2 em{font-family:"Instrument Serif",Georgia,serif;font-style:italic;font-weight:400}
a{color:inherit}.page{max-width:76rem;margin:0 auto;padding:0 1.5rem}main{display:grid;gap:3rem;padding:3rem 0}
.row,.cards{display:grid;gap:1.5rem}.cards{grid-template-columns:repeat(var(--cols,3),1fr)}
header,nav,footer{padding:1.25rem 0;display:flex;gap:1.5rem;align-items:center;flex-wrap:wrap}
header{border-bottom:1px solid #16161629}footer{border-top:1px solid #16161629;color:#161616a3}.brand{font-weight:700;font-size:1.25rem}
nav a{text-decoration:none}.hero{padding:5rem 1.5rem;text-align:center;background:var(--black);color:var(--paper);border-radius:1rem}
.hero h1,.hero h2{font-size:clamp(2.4rem,6vw,4.5rem);margin:0 0 .75rem}
.btn{display:inline-block;padding:.7rem 1.4rem;border-radius:999px;background:var(--red);color:#fff;text-decoration:none;border:1px solid var(--red);font:inherit;cursor:pointer}
.card{border:1px solid #16161629;border-radius:.75rem;padding:1.25rem;display:grid;gap:.75rem;align-content:start}
.ph{margin:0;display:grid;place-items:center;min-height:10rem;background:#1616160d;border:1px dashed #16161652;border-radius:.75rem;color:#161616a3}
form{display:grid;gap:.75rem;max-width:32rem}label{display:grid;gap:.25rem;font-size:.9rem}input,textarea{font:inherit;padding:.55rem .7rem;border:1px solid #16161652;border-radius:.4rem;background:#fff}
@media (max-width:720px){.row,.cards{grid-template-columns:1fr!important}}"""

_TW = {
    "body": "bg-white text-neutral-900 antialiased", "page": "mx-auto max-w-6xl px-6",
    "main": "grid gap-10 py-10", "row": "grid gap-6 max-md:!grid-cols-1", "cards": "grid gap-6 max-md:!grid-cols-1",
    "header": "flex flex-wrap items-center gap-6 border-b border-neutral-200 py-5", "brand": "text-xl font-bold",
    "nav": "flex flex-wrap items-center gap-6 py-5", "navlink": "hover:underline",
    "hero": "py-16 text-center", "h1": "mb-2 text-5xl font-bold", "lead": "mb-6 text-neutral-600",
    "btn": "inline-block rounded-lg bg-neutral-900 px-5 py-2.5 text-white", "card": "grid content-start gap-3 rounded-xl border border-neutral-200 p-5",
    "h2": "text-2xl font-semibold", "h3": "text-lg font-semibold", "text": "grid gap-2",
    "ph": "grid min-h-40 place-items-center rounded-xl border border-dashed border-neutral-400 bg-neutral-100 text-neutral-500",
    "form": "grid max-w-lg gap-3", "label": "grid gap-1 text-sm", "input": "rounded-md border border-neutral-400 px-3 py-2",
    "footer": "flex flex-wrap items-center gap-6 border-t border-neutral-200 py-5 text-neutral-500",
}


class _Gen:
    def __init__(self, style: str) -> None:
        self.style = style if style in ("plain", "tailwind", "nickflix") else "plain"
        self.h1_used = False
        self.n = 0

    def c(self, key: str) -> str:
        cls = _TW.get(key, "") if self.style == "tailwind" else {"h1": "", "h2": "", "h3": "", "lead": "", "text": "text",
                                                                  "navlink": "", "input": "", "label": ""}.get(key, key)
        return f' class="{cls}"' if cls else ""

    @staticmethod
    def e(s) -> str:
        return _html.escape(str(s), quote=True)

    def label(self, r: Region) -> str:
        return self.e(r.label or "Section")

    def heading(self, r: Region, level: int = 2) -> str:
        return f"<h{level}{self.c('h' + str(level))}>{self.label(r)}</h{level}>"

    def row_style(self, row) -> str:
        return "grid-template-columns:" + " ".join(f"{max(1, round(q.w))}fr" for q in row)

    def rows(self, regions) -> str:
        return self.render_rows(group_rows(regions))

    def render_rows(self, rows) -> str:
        out = []
        for row in rows:
            if len(row) == 1:
                out.append(self.region(row[0]))
            else:
                inner = "\n".join(self.region(q) for q in row)
                out.append(f'<div{self.c("row")} style="{self.row_style(row)}">\n{inner}\n</div>')
        return "\n".join(out)

    def region(self, r: Region) -> str:
        return getattr(self, "r_" + r.type.replace("-", "_"))(r)

    def inner(self, r: Region) -> str:
        return ("\n" + self.rows(r.children)) if r.children else ""

    def r_header(self, r: Region) -> str:
        return f'<header{self.c("header")}><a{self.c("brand")} href="#">{self.label(r)}</a>{self.inner(r)}</header>'

    def r_nav(self, r: Region) -> str:
        if r.children:
            return f'<nav{self.c("nav")} aria-label="Main">{self.inner(r)}\n</nav>'
        names = [p.strip() for p in re.split(r"[,|/·]+", r.label or "") if p.strip()] or ["Section"]
        links = "".join(f'<a{self.c("navlink")} href="#">{self.e(n)}</a>' for n in names)
        return f'<nav{self.c("nav")} aria-label="Main">{links}</nav>'

    def r_hero(self, r: Region) -> str:
        level = 2 if self.h1_used else 1
        self.h1_used = True
        h = r.h
        return (f'<section{self.c("hero")} style="min-height:{int(max(8, min(h, 100)) * 4)}px">'
                f'{self.heading(r, level)}<p{self.c("lead")}>A short line that says what this is about.</p>'
                f'<a{self.c("btn")} href="#">Get started</a>{self.inner(r)}</section>')

    def r_card_grid(self, r: Region) -> str:
        if r.children:
            cards = []
            for k in (q for row in group_rows(r.children) for q in row):
                body = self.rows(k.children) if k.children else "<p>Short description goes here.</p>"
                if k.type == "card-grid":  # a grid inside a grid
                    cards.append(f'<article{self.c("card")}>{self.r_card_grid(k)}</article>')
                elif k.type == "image" and not k.children:
                    cards.append(f'<article{self.c("card")}>{self.r_image(k)}</article>')
                else:
                    cards.append(f'<article{self.c("card")}><h3{self.c("h3")}>{self.label(k)}</h3>\n{body}\n</article>')
            n, inner = _card_count(r), "\n".join(cards)
        else:
            n = _card_count(r)
            inner = "\n".join(f'<article{self.c("card")}><h3{self.c("h3")}>Card {i + 1}</h3><p>Short description goes here.</p></article>'
                              for i in range(n))
        title = f"{self.heading(r)}\n" if r.label else ""
        return (f'<section aria-label="{self.label(r)}">{title}<div{self.c("cards")} style="--cols:{n};grid-template-columns:repeat({n},1fr)">\n'
                f'{inner}\n</div></section>')

    def r_text(self, r: Region) -> str:
        return (f'<section{self.c("text")}>{self.heading(r)}<p>Write the text for this section here. '
                f'It is placeholder copy.</p>{self.inner(r)}</section>')

    def r_button(self, r: Region) -> str:
        return f'<p><a{self.c("btn")} href="#">{self.label(r)}</a></p>'

    def r_image(self, r: Region) -> str:
        return (f'<figure{self.c("ph")} role="img" aria-label="{self.label(r)}" style="min-height:{int(max(5, min(r.h, 100)) * 4)}px">'
                f'<figcaption>{self.label(r)}</figcaption></figure>')

    def r_form(self, r: Region) -> str:
        label = r.label or ""
        parts = [p.strip() for p in re.split(r"[,;|]+", label) if p.strip()]
        title, fields = (None, parts) if len(parts) > 1 else (r.label, ["Name", "Email", "Message"])
        out = []
        for f in fields:
            self.n += 1
            fid = f"f{self.n}"
            slug = re.sub(r"[^a-z0-9]+", "-", f.lower()).strip("-") or "field"
            multi = bool(re.search(r"message|comment|note|about|details|text", f, re.I))
            ctl = (f'<textarea id="{fid}" name="{slug}" rows="4"{self.c("input")}></textarea>' if multi else
                   f'<input id="{fid}" name="{slug}" type="{"email" if "mail" in f.lower() else "text"}"{self.c("input")}>')
            out.append(f'<label{self.c("label")} for="{fid}">{self.e(f)}{ctl}</label>')
        head = f"<h2{self.c('h2')}>{self.e(title or 'Section')}</h2>\n" if title or len(parts) <= 1 else ""
        return f'<form action="#" method="post">\n{head}{chr(10).join(out)}\n<button{self.c("btn")} type="submit">Send</button>\n</form>'

    def r_footer(self, r: Region) -> str:
        return f'<footer{self.c("footer")}><p>{self.label(r)}</p>{self.inner(r)}</footer>'


def _page_title(regions) -> str:
    for want in ("header", "hero"):
        for row in group_rows(regions):
            for r in row:
                if r.type == want and r.label:
                    return r.label
    return "Sketch page"


def layout_to_html(regions, style: str = "plain", title: str | None = None) -> str:
    """Regions (parse_layout / regions_from_dicts) -> a complete HTML document. Pure and deterministic; every label
    that reaches the markup is escaped."""
    g = _Gen(style)
    rows = group_rows(regions)
    lead = 0
    while lead < len(rows) and all(q.type in ("header", "nav") for q in rows[lead]):
        lead += 1
    tail = len(rows)
    while tail > lead and all(q.type == "footer" for q in rows[tail - 1]):
        tail -= 1

    top, mid, bottom = g.render_rows(rows[:lead]), g.render_rows(rows[lead:tail]), g.render_rows(rows[tail:])
    body = "\n".join(p for p in (top, f'<main{g.c("main")}>\n{mid}\n</main>' if mid else "", bottom) if p)
    body = "\n".join(("  " + ln) if ln else ln for ln in body.split("\n"))
    head_extra = ('  <script src="https://cdn.tailwindcss.com"></script>' if g.style == "tailwind" else
                  "  <style>\n" + (_NICKFLIX_CSS if g.style == "nickflix" else _PLAIN_CSS) + "\n  </style>")
    note = {"tailwind": "Tailwind via the Play CDN: fine for a first look, build it properly before shipping.",
            "nickflix": "NickFlix theme tokens: Studio Paper, Studio Ink, Studio Red, Studio Black.",
            "plain": "Plain CSS, no framework."}[g.style]
    return (f'<!DOCTYPE html>\n<html lang="en">\n<head>\n  <meta charset="utf-8">\n'
            f'  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'  <title>{_html.escape(title or _page_title(regions), quote=True)}</title>\n'
            f'  <!-- Made by Nimbus from a sketch. {note} -->\n{head_extra}\n</head>\n'
            f'<body{g.c("body")}>\n  <div{g.c("page")}>\n{body}\n  </div>\n</body>\n</html>\n')


# ---------------------------------------------------------------- seeing the sketch
def deskew(image):
    """Straighten the page. Uses camera/docscan_cv.py when it exists (the doc-scan feature); otherwise the whole
    frame is the sketch. Never raises: a failed scan is just the full frame."""
    try:
        mod = importlib.import_module("camera.docscan_cv")
    except Exception:  # noqa: BLE001  (not built yet, or opencv is not installed)
        return image
    for name in ("deskew", "deskew_page", "scan_page", "rectify"):
        fn = getattr(mod, name, None)
        if callable(fn):
            try:
                out = fn(image)
                out = out[0] if isinstance(out, tuple) else out
                if out is not None and getattr(out, "shape", None) is not None and out.size:
                    return out
            except Exception:  # noqa: BLE001
                pass
            break
    return image


def read_layout(vision, image) -> list | None:
    """One vision call -> regions, or None when the reply is not a layout. Raises CameraError if no model answers."""
    reply = vision.ask(deskew(image), LAYOUT_PROMPT, SYSTEM, feature_id=FEATURE_ID)
    return parse_layout(reply)


# ---------------------------------------------------------------- the card and its buttons
_pending: dict = {}
_lock = threading.Lock()
STYLE_LABELS = {"plain": "Plain CSS", "tailwind": "Tailwind", "nickflix": "NickFlix theme"}


def _remember(code: str, regions, style: str) -> str:
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if now - v["t"] > PENDING_TTL_S]:
            del _pending[k]
        while len(_pending) >= 8:
            del _pending[min(_pending, key=lambda k: _pending[k]["t"])]
        sid = uuid.uuid4().hex[:8]
        _pending[sid] = {"code": code, "t": now, "asked": False, "saved": None, "regions": regions, "style": style, "stamp": now}
    return sid


def build_card(code: str, regions, style: str, sid: str, stamp: float | None = None, saved: str | None = None) -> dict:
    c = {"type": "sketch", "icon": "web", "title": "Sketch to page", "id": sid, "style": style,
         "style_label": STYLE_LABELS.get(style, "Plain CSS"), "code": code, "regions": describe_regions(regions),
         "footnote": FOOTNOTE}
    if saved:
        c["saved"] = _short(saved)
    elif stamp is not None:
        c["save_to"] = _short(save_dir(stamp))        # where Save puts it: the card asks "Save to ~/Projects/sketch-...?"
    return c


def save_dir(now=None) -> str:
    return os.path.join(os.path.expanduser("~"), "Projects", "sketch-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time())))


def _short(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home) else path


def save_page(code: str, now=None) -> str:
    """Write ~/Projects/sketch-<stamp>/index.html (never overwrites) and return the file path."""
    base = save_dir(now)
    d, n = base, 1
    while True:
        try:
            os.makedirs(d)
            break
        except FileExistsError:
            n += 1
            d = f"{base}-{n}"
    path = os.path.join(d, "index.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    return path


def _preview(entry: dict, opener) -> None:
    if entry.get("saved") and os.path.isfile(entry["saved"]):
        opener(pathlib.Path(entry["saved"]).as_uri())
        return
    d = tempfile.mkdtemp(prefix="nimbus-sketch-")  # private (0700) and short-lived
    path = os.path.join(d, "index.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(entry["code"])

    def clean() -> None:
        try:
            os.remove(path)
            os.rmdir(d)
        except OSError:
            pass
    t = threading.Timer(PREVIEW_TTL_S, clean)
    t.daemon = True
    t.start()
    opener(pathlib.Path(path).as_uri())


def handle_card_action(what: str, arg, emit, opener=None, now=None) -> bool:
    """The buttons on the sketch card (called from quick.card_action). True when the action was ours."""
    if not str(what).startswith("sketch_"):
        return False
    with _lock:
        entry = _pending.get(str(arg))
    if entry is None:
        emit("say", "That sketch is gone. Hold it up again and ask once more.")
        return True
    sid = str(arg)
    if what == "sketch_save_here":  # the card says "Save to <folder>?" itself, so pressing its Save is the yes: no second card
        entry["asked"] = True
        what = "sketch_save_ok"
    if what == "sketch_save":  # step one: ask. Nothing is written yet.
        entry["asked"] = True
        card = build_card(entry["code"], entry["regions"], entry["style"], sid)
        card["confirm"] = {"path": _short(os.path.join(save_dir(now or entry.get("stamp")), "index.html"))}
        emit("card", card)
    elif what == "sketch_save_cancel":
        entry["asked"] = False
        emit("card", build_card(entry["code"], entry["regions"], entry["style"], sid, entry.get("stamp")))
        emit("say", "Not saved.")
    elif what == "sketch_save_ok":
        if not entry["asked"]:  # only after the confirm card was shown
            emit("say", "Press Save as first.")
            return True
        entry["asked"] = False
        try:
            path = save_page(entry["code"], now or entry.get("stamp"))
        except OSError as e:
            emit("say", f"I could not save it: {e.strerror or type(e).__name__}.")
            return True
        entry["saved"] = path
        emit("card", build_card(entry["code"], entry["regions"], entry["style"], sid, saved=path))
        emit("say", f"Saved to {_short(path)}")
    elif what == "sketch_preview":
        try:
            _preview(entry, opener or webbrowser.open)
        except OSError as e:
            emit("say", f"I could not open the preview: {e.strerror or type(e).__name__}.")
    else:
        return False
    return True


# ---------------------------------------------------------------- the feature
def run(ctx, text: str) -> Result:
    style = parse_style(text)
    with ctx.broker.lease(FEATURE_ID, "read a hand-drawn layout", fps=2) as lease:
        img = lease.frame(timeout_s=2.0)
        if img is None:
            ctx.status("The camera has no picture yet")
            return _fail(ctx, "The camera has no picture yet. Hold the sketch up and try again.")
        ctx.status("Reading the sketch")
        regions = read_layout(ctx.vision, img.data)
    if not regions:
        return _fail(ctx, UNREADABLE)
    code = layout_to_html(regions, style)
    sid = _remember(code, regions, style)
    card = build_card(code, regions, style, sid, _pending[sid]["stamp"])
    summary = ", ".join(card["regions"])
    ctx.card(card)
    ctx.say(f"I read {summary}. The page code is on the card.")
    return Result(ok=True, text=summary, card=card, data={"style": style, "regions": card["regions"]})


def _fail(ctx, msg: str) -> Result:
    card = {"type": "info", "icon": "web", "title": "Sketch to page", "text": msg}
    ctx.card(card)
    ctx.say(msg)
    return Result(ok=False, text=msg, card=card)


_THIS = r"(?:this|that|the|my|these)"
_KIND = r"(?:(?:hand[- ]?drawn|paper|rough|quick)\s+)?(?:sketch|wireframe|drawing|layout|mock-?up|design|doodle)"
SPEC = FeatureSpec(
    id=FEATURE_ID, title="Sketch to UI", icon="web", default_fps=2,
    phrases=[rf"\b(?:turn|make|convert|change)\s+{_THIS}\s+{_KIND}\s+(?:in)?to\s+(?:a\s+|an\s+)?(?:(?:web\s*)?page|(?:web)?site|html|ui|app|screen)\b",
             rf"\bbuild\s+{_THIS}\s+{_KIND}\b",
             r"\b(?:sketch|wireframe)\s+to\s+(?:html|ui|page|code|website|site)\b",
             rf"\bmake\s+{_THIS}\s+into\s+a\s+(?:web\s*)?(?:site|page)\b",
             r"\bmake\s+this\s+into\s+a\s+website\b"],
    needs_vision=True, cloud_capable=True, run=run,
    description="Hold a hand-drawn layout to the camera and get an HTML/CSS scaffold. One snapshot, nothing saved unless you ask.")
register_feature(SPEC)
