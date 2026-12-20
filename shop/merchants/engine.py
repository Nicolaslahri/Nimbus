# SPDX-License-Identifier: MIT
"""Python reference executor for DOM routines (the extension runs ``routines.js``; same spec, same semantics).

A *routine* is a JSON-serialisable dict: ``{"op": ..., "rules_version": ..., ...}``. There is deliberately no
``type``/``fill``/``set_value`` op: routines can read, click and focus. The one exception is ``type_search``, which refuses
anything but a plain, non-sensitive search box. Results are
bounded structured data (capped lists, capped sanitised strings); raw page text is never returned.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from .dom import Document, Node, is_visible, matches, parse_html, parse_selector, select_all, visible_text

MAX_LIST = 60
MAX_TEXT = 160
MAX_TEXT_CAP = 400
MAX_REFS = 400
_STRIP = re.compile("[\x00-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]")
_WS = re.compile(r"\s+")


# Page text arrives fenced as untrusted ("<<<UNTRUSTED_PAGE nonce=abc>> ... <<<END nonce=abc"). The nonce changes on every
# read, so a fenced label never matched itself twice (live 2026-12-21: Blinkit "product moved" on add to cart) and the
# fence leaked into what the user saw. The fence is a transport wrapper: it goes, the text inside stays untrusted data.
_FENCE = re.compile(r"<<<(?:UNTRUSTED_PAGE|END)\b[^<>\n]*>*")


def clean(s, maxlen: int = MAX_TEXT) -> str:
    """Collapse whitespace, drop control, zero-width and bidi characters, truncate. Same as ``clean`` in routines.js."""
    if s is None:
        return ""
    s = _STRIP.sub("", _WS.sub(" ", _FENCE.sub(" ", str(s)))).strip()
    return s[:maxlen]


def fnv1a(s: str) -> str:
    h = 0x811C9DC5
    for b in s.encode("utf-8"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return format(h, "08x")


class Page:
    """A parsed page plus the ref registry (``r1``, ``r2`` ... stay valid until navigation)."""

    def __init__(self, html: str, url: str, top: bool = True, on_click=None):
        self.doc: Document = parse_html(html)
        self.url = url
        parts = urlsplit(url)
        self.origin = f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme else ""
        self.path = parts.path or "/"
        self.top = top
        self.refs: dict[str, Node] = {}
        self._rev: dict[int, str] = {}
        self.on_click = on_click
        self.clicks: list[Node] = []
        self.focused: Node | None = None
        self.typed: list = []
        self.on_type = None
        self.selected: list = []
        self.on_select = None
        self.scrolls: list = []
        self._ids: dict | None = None

    def ref(self, node: Node) -> str:
        r = self._rev.get(id(node))
        if r is None:
            if len(self.refs) >= MAX_REFS:
                return ""
            r = f"r{len(self.refs) + 1}"
            self.refs[r] = node
            self._rev[id(node)] = r
        return r


# ---------------------------------------------------------------- locating

def _text_of(page: Page, n: Node) -> str:
    t = visible_text(page.doc, n)
    if not t:
        t = n.attrs.get("value") or n.attrs.get("aria-label") or n.attrs.get("title") or ""
    return _WS.sub(" ", t).strip()


def _re(p: str, cs: bool = False) -> "re.Pattern":
    return re.compile(p, 0 if cs else re.I)


def locate(page: Page, root: Node | None, loc: dict) -> list[Node]:
    base = root if root is not None else page.doc.root
    out = []
    for n in select_all(base, loc.get("css", "*")):
        if loc.get("visible", True) and not is_visible(page.doc, n):
            continue
        if "text" in loc or "not_text" in loc:
            t = _text_of(page, n)
            cs = bool(loc.get("cs"))
            if "text" in loc and not _re(loc["text"], cs).search(t):
                continue
            if "not_text" in loc and _re(loc["not_text"], cs).search(t):
                continue
        if "attr" in loc:
            ok = True
            for k, rx in loc["attr"].items():
                if not _re(rx).search(n.attrs.get(k, "")):
                    ok = False
                    break
            if not ok:
                continue
        out.append(n)
    if loc.get("outermost"):
        out = _outermost(out)
    if loc.get("innermost"):
        out = _innermost(out)
    return out


def _outermost(nodes: list[Node]) -> list[Node]:
    ids = {id(n) for n in nodes}
    return [n for n in nodes if not any(id(a) in ids for a in n.ancestors())]


def _innermost(nodes: list[Node]) -> list[Node]:
    has_desc = {id(a) for n in nodes for a in n.ancestors()}
    return [n for n in nodes if id(n) not in has_desc]


def _field(page: Page, item: Node, fs: dict):
    if "any" in fs:
        for sub in fs["any"]:
            v = _field(page, item, sub)
            if v not in (None, "", False):
                return v
        return False if fs.get("exists") else None
    maxlen = min(int(fs.get("max", MAX_TEXT)), MAX_TEXT_CAP)
    targets = [item]
    if "css" in fs:
        targets = locate(page, item, {"css": fs["css"], **({"text": fs["text"]} if "text" in fs else {}),
                                      **({"visible": fs["visible"]} if "visible" in fs else {})})
        if not fs.get("all"):
            targets = targets[:1]
    vals = []
    for t in targets[:5]:
        a = fs.get("attr")
        raw = _text_of(page, t) if a in (None, "text") else t.attrs.get(a)
        if raw is None:
            continue
        if fs.get("regex"):
            m = _re(fs["regex"]).search(raw)
            if not m:
                continue
            raw = m.group(1) if m.re.groups and m.group(1) is not None else m.group(0)
        vals.append(clean(raw, maxlen))
    if fs.get("exists"):
        return bool(vals)
    if not vals:
        return None
    return " | ".join(vals) if fs.get("all") else vals[0]


def _read_list(page: Page, spec: dict) -> list[dict]:
    items = locate(page, None, spec["item"])
    if spec.get("outermost", True):
        items = _outermost(items)
    out = []
    for n in items[: min(int(spec.get("max", MAX_LIST)), MAX_LIST)]:
        row = {"ref": page.ref(n)}
        for name, fs in spec.get("fields", {}).items():
            row[name] = _field(page, n, fs)
        out.append(row)
    return out


def _fingerprint(page: Page, n: Node, label: str) -> tuple[str, str]:
    form = n.closest("form")
    action = n.attrs.get("formaction")
    if action is None and form is not None:
        action = form.attrs.get("action")
    action = urljoin(page.url, action) if (action is not None or form is not None) else ""
    fp = fnv1a(f"{n.tag}|{n.attrs.get('type', '')}|{n.attrs.get('id', '')}|{label}|{action}")
    return fp, action


def _by_id(page: Page, ident: str):
    if page._ids is None:
        page._ids = {}
        for d in page.doc.root.descendants():
            i = d.attrs.get("id")
            if i and i not in page._ids:
                page._ids[i] = d
    return page._ids.get(ident)


def _labelled_by(page: Page, n: Node) -> str:
    """The text of the elements an aria-labelledby names (same as labelledBy in routines.js)."""
    ids = [x for x in n.attrs.get("aria-labelledby", "").split() if x][:4]
    return clean(" ".join(_all_text(e) for e in (_by_id(page, i) for i in ids) if e is not None), 120)


def _all_labels(page: Page, n: Node) -> list[str]:
    """Every name a control can have: visible text, aria-label, title, value. A deny rule must hold for each of them."""
    return [x for x in (_text_of(page, n), n.attrs.get("aria-label", ""), n.attrs.get("title", ""), n.attrs.get("value", ""), _labelled_by(page, n)) if x]


def _action_of(page: Page, n: Node) -> str:
    return _fingerprint(page, n, "")[1]


_PAYISH_ANCESTOR = parse_selector("button, a[href], [role=button], input[type=submit], input[type=button], input[type=image]")
_SUBMITTERS = "button, input[type=submit], input[type=image], input[type=button], [role=button]"


def _default_denies() -> tuple[str, str]:
    from .base import ACTION_DENY_RE, FINAL_PAY_RE   # late: base imports this module
    return FINAL_PAY_RE, ACTION_DENY_RE


_HINT_ATTRS = ("id", "name", "class", "data-testid", "data-test", "data-qa", "data-action", "data-automation-id", "data-e2e", "data-cy",
               "onclick", "href", "formaction", "alt")


def _form_of(page: Page, n: Node):
    fid = n.attrs.get("form")
    if fid:
        f = _by_id(page, fid)
        if f is not None and f.tag == "form":
            return f
    return n.closest("form")


def _hinted(page: Page, n: Node) -> bool:
    """Same as the hint check in deniedSelf (routines.js): what the site calls the control in code, and where a link or form goes."""
    from .base import HINT_DENY_RE
    rx = _re(HINT_DENY_RE)
    bits = [n.attrs.get(a, "") for a in _HINT_ATTRS]
    f = _form_of(page, n)
    if f is not None:
        bits += [f.attrs.get("id", ""), f.attrs.get("name", ""), f.attrs.get("action", "")]
    for c in n.descendants():
        if c.tag == "img":
            bits.append(c.attrs.get("alt", ""))
        elif c.tag == "title":
            bits.append(_all_text(c))
    return any(b and rx.search(b) for b in bits)


def _denied_self(page: Page, n: Node, spec: dict) -> bool:
    """Same as deniedSelf in routines.js: the built-in pay rules always apply, the spec's come on top."""
    pay, act_re = _default_denies()
    rxs = [_re(pay)] + ([_re(spec["deny_label"])] if spec.get("deny_label") else [])
    if any(rx.search(l) for l in _all_labels(page, n) for rx in rxs):
        return True
    if _hinted(page, n):
        return True
    act = _action_of(page, n)
    if act:
        path = urlsplit(act).path
        if _re(act_re).search(path) or (spec.get("deny_action") and _re(spec["deny_action"]).search(path)):
            return True
    return False


def _denied(page: Page, n: Node, spec: dict) -> bool:
    """A control is a pay control if it is one, or sits (up to 6 levels) inside one."""
    if _denied_self(page, n, spec):
        return True
    for i, a in enumerate(n.ancestors()):
        if i >= 6:
            break
        if matches(a, _PAYISH_ANCESTOR) and _denied_self(page, a, spec):
            return True
    return False


def _submits(n: Node) -> bool:
    t = n.attrs.get("type", "").lower()
    return (n.tag == "button" and t not in ("button", "reset")) or (n.tag == "input" and t in ("submit", "image"))


def _form_has_pay(page: Page, n: Node, spec: dict) -> bool:
    f = _form_of(page, n)
    if f is None:
        return False
    return any(is_visible(page.doc, b) and _denied_self(page, b, spec) for b in select_all(f, _SUBMITTERS))


def _disabled(n: Node) -> bool:
    return "disabled" in n.attrs or n.attrs.get("aria-disabled", "").lower() == "true"


def _find_control(page: Page, spec: dict) -> dict:
    deny = _re(spec["deny"]) if spec.get("deny") else None
    for tier in spec["tiers"]:
        found = [n for n in locate(page, None, tier) if not (deny and deny.search(_text_of(page, n)))]
        if not found:
            continue
        if len(found) > 1:
            # the same control drawn twice (identical label and form/target) is one action; anything else is ambiguous
            keys = {clean(_text_of(page, x), 80) + "|" + (_fingerprint(page, x, "")[1] or "") for x in found}
            if len(keys) != 1 or not (_fingerprint(page, found[0], "")[1] or ""):   # same non-empty form/target only
                return {"status": "ambiguous", "count": min(len(found), 99)}
            found = found[:1]
        n = found[0]
        label = clean(_text_of(page, n), 80)
        fp, action = _fingerprint(page, n, label)
        return {"status": "found", "ref": page.ref(n), "label": label, "fingerprint": fp,
                "disabled": _disabled(n), "form_action": clean(action, 200), "tag": n.tag}
    return {"status": "none"}


def _resolve(page: Page, spec: dict):
    t = spec["target"]
    root = None
    if "ref" in t:
        root = page.refs.get(t["ref"])
        if root is None:
            return None, "stale_ref"
        if not is_visible(page.doc, root):
            return None, "not_visible"
        if "sub" not in t:
            return [root], None
        nodes = locate(page, root, t["sub"])
    else:
        nodes = locate(page, None, t["loc"])
    return nodes, None


_SENSITIVE_AC = re.compile(r"cc-|one-time-code|password|cardnumber", re.I)
_SENSITIVE_NAME = re.compile(r"card|cvv|cvc|otp|pin\b|pass|upi|vpa|aadhaar|pan\b", re.I)
_SEARCHY = re.compile(r"search|query|^q$", re.I)


_STRONG = "a[href], button, input, select, textarea, [role=button], [role=link], [onclick], [tabindex]"
_STRONG_NO_TAB = "a[href], button, input, select, textarea, [role=button], [role=link], [onclick]"
_WEAK = "div, span, p, li, label"
_ACT_TEXT = re.compile(r"^(add( to (cart|bag|basket))?|\+|\u2212|\u2013|-|plus|minus)$", re.I)
_ACTION_LABEL = re.compile(r"^(add( to (cart|bag|basket|trolley))?|\+|\u2212|\u2013|-|buy now|add)$|\badd to (cart|bag|basket|trolley)\b", re.I)
_MONEY = re.compile(r"(?:\u20b9|rs\.?\s|inr\s)\s?[0-9][0-9,]*(?:\.[0-9]{1,2})?", re.I)
_SECRETISH = re.compile(r"[0-9][0-9 \-]{8,}[0-9]|\b(?:cvv|cvc|otp|pin|password|passwd)\b", re.I)
_P_STRONG, _P_STRONG_NO_TAB = parse_selector(_STRONG), parse_selector(_STRONG_NO_TAB)


def _own_text(n: Node) -> str:
    return "".join(c.text for c in n.children if c.tag == "#text")


def _img_url(page: Page, n: Node) -> str:
    """A product photo address: src, else data-src; https only, bounded. Same as imgUrl in routines.js."""
    for attr in ("src", "data-src"):
        raw = n.attrs.get(attr, "").strip()
        if not raw or len(raw) > 400:
            continue
        u = urljoin(page.url, raw)
        sp = urlsplit(u)
        if sp.scheme == "https" and sp.netloc and "@" not in sp.netloc and len(u) <= 400 and not re.search(r"\s", u):
            return u
    return ""


def _image_of(page: Page, n: Node) -> str:
    """The product photo of a control: the first visible image inside it, else the one visible image of the nearest card around
    it (up to two levels up; a container holding several images or more than three controls is a list, not a card). Generic: no site selectors."""
    node: "Node | None" = n
    for depth in range(4):
        if node is None or node.tag in ("body", "html"):
            return ""
        imgs = [i for i in node.descendants() if i.tag == "img" and is_visible(page.doc, i)]
        if imgs:
            if depth == 0:
                return next((u for u in (_img_url(page, i) for i in imgs) if u), "")
            if len(imgs) != 1 or depth > 2:
                return ""
            ctl = [c for c in select_all(node, _STRONG) if is_visible(page.doc, c)]
            return _img_url(page, imgs[0]) if len(ctl) <= 3 else ""      # a card holds a link and an ADD; a list holds many cards
        node = node.parent
    return ""


def _price_of(n: Node) -> str:
    """The price printed in the same product card as a control (nearest ancestor showing exactly one price, up to 8 levels)."""
    a = n
    for _ in range(8):
        if a.parent is None or a.parent.tag == "#document":
            break
        a = a.parent
        if a.tag in ("body", "html"):
            break
        t = _all_text(a)
        if len(t) > 1500:
            break
        m = _MONEY.findall(t)
        if m:
            return clean(m[0], 30) if len(m) <= 3 else ""
    return ""


def _opt_value(o: Node) -> str:
    return o.attrs["value"] if "value" in o.attrs else _WS.sub(" ", _all_text(o)).strip()


def _options(n: Node) -> list[Node]:
    return select_all(n, "option")


def _selected_index(opts: list[Node]) -> int:
    for i, o in enumerate(opts):
        if "selected" in o.attrs:
            return i
    return next((i for i, o in enumerate(opts) if "disabled" not in o.attrs), -1)


def _elements(page: Page, spec: dict) -> dict:
    pay_re, adv_re = _re(spec["pay_re"]), _re(spec["advance_re"])
    rows = []
    row_of: dict[int, str] = {}
    cap = min(int(spec.get("max", 80)), 120)
    for n in select_all(page.doc.root, _STRONG + ", " + _WEAK):
        if len(rows) >= cap:   # past the cap only action controls are looked at, and cheaply first
            quick = clean(n.attrs.get("value") or n.attrs.get("aria-label") or _labelled_by(page, n) or ("" if len(n.elements()) > 4 else _all_text(n)), 40)
            if not _ACTION_LABEL.search(quick):
                continue
        strong = matches(n, _P_STRONG)
        if not strong:
            full = _all_text(n)
            if n.elements() or len(full) > 20 or not _ACT_TEXT.search(clean(full, 20)):
                continue
        elif n.attrs.get("tabindex") == "-1" and not matches(n, _P_STRONG_NO_TAB):
            continue
        if not is_visible(page.doc, n):
            continue
        t = n.attrs.get("type", "").lower()
        if n.tag == "input" and t in ("hidden", "image"):
            continue
        ac, name = n.attrs.get("autocomplete", ""), n.attrs.get("name", "") + " " + n.attrs.get("id", "")
        sensitive = (n.tag in ("input", "textarea") and (t == "password" or bool(_SENSITIVE_AC.search(ac)) or bool(_SENSITIVE_NAME.search(name)))) \
            or (n.tag == "select" and (bool(_SENSITIVE_AC.search(ac)) or bool(_SENSITIVE_NAME.search(name))))
        if n.tag in ("input", "textarea", "select"):
            kind = "choice" if t in ("checkbox", "radio") else ("button" if t in ("submit", "button", "reset") else "select" if n.tag == "select" else "input")
            label = (n.attrs.get("value") or n.attrs.get("aria-label") or _labelled_by(page, n) or n.attrs.get("title") or "") if kind == "button" \
                else (n.attrs.get("aria-label") or _labelled_by(page, n) or n.attrs.get("placeholder") or n.attrs.get("name") or "")
            if sensitive:
                label = "[sensitive field]"
        else:
            kind = "link" if n.tag == "a" or n.attrs.get("role") == "link" else "button"
            label = _text_of(page, n)
        label = clean(label, 120)
        cls = None
        if kind == "button" or kind == "link":
            if pay_re.search(label):
                cls = "pay"
            elif adv_re.search(label) and not _re(spec["advance_deny"]).search(label):
                cls = "advance"
        row = {"ref": page.ref(n), "tag": n.tag, "kind": kind, "label": label, "class": cls, "sensitive": sensitive,
               "search_box": bool(kind == "input" and not sensitive and (t == "search" or _SEARCHY.search(name + " " + n.attrs.get("placeholder", "") + " " + n.attrs.get("aria-label", "")))),
               "disabled": _disabled(n), "in": ""}
        for a in n.ancestors():
            if id(a) in row_of:
                row["in"] = row_of[id(a)]
                break
        row_of[id(n)] = row["ref"]
        if n.tag == "a":
            href = urljoin(page.url, n.attrs.get("href", ""))
            sp = urlsplit(href)
            row["href_origin"] = f"{sp.scheme}://{sp.netloc}".lower() if sp.scheme in ("http", "https") else ""
        if kind in ("link", "button"):
            row["image"] = _image_of(page, n)
            row["price"] = _price_of(n)
        if kind == "choice":
            row["checked"] = "checked" in n.attrs
        if kind == "select" and not sensitive:
            opts = _options(n)
            row["options"] = [clean(_all_text(o), 40) for o in opts if "disabled" not in o.attrs and clean(_all_text(o), 40)][:15]
            si = _selected_index(opts)
            row["selected"] = clean(_all_text(opts[si]), 40) if si >= 0 else ""
        if len(rows) < cap or _ACTION_LABEL.search(label) or cls:    # a page's action controls always make the list
            rows.append(row)
        if len(rows) >= cap + 20:
            break
    heads = [clean(_text_of(page, h), 80) for h in select_all(page.doc.root, "h1, h2, h3") if is_visible(page.doc, h)][:6]
    return {"elements": rows, "headings": heads}


def _all_text(n: Node) -> str:
    """textContent: every text node below ``n``, in document order (hidden or not)."""
    out: list[str] = []

    def walk(x: Node) -> None:
        for c in x.children:
            if c.tag == "#text":
                out.append(c.text)
            else:
                walk(c)
    walk(n)
    return "".join(out)


def _lines(page: Page, spec: dict) -> dict:
    mx = min(int(spec.get("max", 150)), 200)
    out: list[str] = []
    last = ""
    body = next((d for d in page.doc.root.descendants() if d.tag == "body"), page.doc.root)
    for el in body.descendants():
        if el.tag in ("input", "textarea", "select", "option", "script", "style", "template", "noscript", "head", "title"):
            continue
        t = clean(" ".join(c.text for c in el.children if c.tag == "#text"), 100)
        if not t or t == last or not is_visible(page.doc, el):
            continue
        out.append(t)
        last = t
        if len(out) >= mx:
            break
    return {"lines": out}


def _type_search(page: Page, spec: dict, base: dict) -> dict:
    nodes, err = _resolve(page, spec)
    if err:
        return {**base, "ok": False, "reason": err}
    if len(nodes) != 1:
        return {**base, "ok": False, "reason": "none" if not nodes else "ambiguous"}
    n = nodes[0]
    t = n.attrs.get("type", "").lower()
    name = n.attrs.get("name", "") + " " + n.attrs.get("id", "")
    sensitive = t == "password" or bool(_SENSITIVE_AC.search(n.attrs.get("autocomplete", ""))) or bool(_SENSITIVE_NAME.search(name))
    searchy = t == "search" or bool(_SEARCHY.search(name + " " + n.attrs.get("placeholder", "") + " " + n.attrs.get("aria-label", "")))
    if n.tag != "input" or sensitive or not searchy or t not in ("", "text", "search"):
        return {**base, "ok": False, "reason": "not_a_search_box"}
    text = clean(spec.get("text"), 80)
    if not text or _SECRETISH.search(text):
        return {**base, "ok": False, "reason": "bad_text"}
    if _disabled(n) or "readonly" in n.attrs:
        return {**base, "ok": False, "reason": "disabled"}
    if _denied(page, n, spec) or _form_has_pay(page, n, spec):
        return {**base, "ok": False, "reason": "pay_control_denied"}
    f = n.closest("form")
    if f is not None:
        for x in select_all(f, "input, textarea"):
            xt = x.attrs.get("type", "").lower()
            if xt == "password" or _SENSITIVE_AC.search(x.attrs.get("autocomplete", "")) or _SENSITIVE_NAME.search(x.attrs.get("name", "") + " " + x.attrs.get("id", "")):
                return {**base, "ok": False, "reason": "not_a_search_box"}
    page.focused = n
    page.typed.append((n, text))
    if page.on_type:
        page.on_type(n, text)
    return {**base, "ok": True, "typed": 1}


def _fold(x) -> str:
    return clean(x, 120).lower()


def _select(page: Page, spec: dict, base: dict) -> dict:
    nodes, err = _resolve(page, spec)
    if err:
        return {**base, "ok": False, "reason": err}
    if len(nodes) != 1:
        return {**base, "ok": False, "reason": "none" if not nodes else "ambiguous"}
    n = nodes[0]
    if n.tag != "select":
        return {**base, "ok": False, "reason": "not_a_select"}
    if _SENSITIVE_AC.search(n.attrs.get("autocomplete", "")) or _SENSITIVE_NAME.search(n.attrs.get("name", "") + " " + n.attrs.get("id", "")):
        return {**base, "ok": False, "reason": "sensitive_field"}
    if _disabled(n):
        return {**base, "ok": False, "reason": "disabled"}
    if _denied(page, n, spec) or _form_has_pay(page, n, spec):
        return {**base, "ok": False, "reason": "pay_control_denied"}
    want = _fold(spec.get("value"))
    if not want or _SECRETISH.search(want):
        return {**base, "ok": False, "reason": "bad_text"}
    opts = _options(n)
    hit = [o for o in opts if _fold(_all_text(o)) == want or _fold(_opt_value(o)) == want]
    if not hit:
        hit = [o for o in opts if _fold(_all_text(o)).startswith(want)]
    if len(hit) != 1:
        return {**base, "ok": False, "reason": "ambiguous_option" if hit else "no_such_option"}
    if "disabled" in hit[0].attrs:
        return {**base, "ok": False, "reason": "option_disabled"}
    page.selected.append((n, hit[0]))
    if page.on_select:
        page.on_select(n, hit[0])
    return {**base, "ok": True, "selected": clean(_all_text(hit[0]), 60)}


def run(page: Page, spec: dict) -> dict:
    op = spec.get("op")
    base = {"origin": page.origin, "path": clean(page.path, 200), "top": page.top}
    if op == "info":
        return {**base, "ok": True}
    if op == "read":
        for i, a in enumerate(spec.get("anchors", [])):
            if not locate(page, None, a):
                return {**base, "ok": False, "reason": "anchor_missing", "anchor": i}
        if spec.get("absent"):
            for i, a in enumerate(spec["absent"]):
                if locate(page, None, a):
                    return {**base, "ok": False, "reason": "unexpected_present", "anchor": i}
        lists = {name: _read_list(page, ls) for name, ls in spec.get("lists", {}).items()}
        scalars = {name: _field(page, page.doc.root, fs) for name, fs in spec.get("scalars", {}).items()}
        return {**base, "ok": True, "lists": lists, "scalars": scalars}
    if op == "elements":
        return {**base, "ok": True, **_elements(page, spec)}
    if op == "page_lines":
        return {**base, "ok": True, **_lines(page, spec)}
    if op == "type_search":
        return _type_search(page, spec, base)
    if op == "select":
        return _select(page, spec, base)
    if op == "scroll":
        page.scrolls.append(spec.get("dir", "down"))
        return {**base, "ok": True, "scrolled": 1}
    if op == "find_control":
        return {**base, "ok": True, **_find_control(page, spec)}
    if op in ("click", "reveal"):
        nodes, err = _resolve(page, spec)
        if err:
            return {**base, "ok": False, "reason": err}
        if len(nodes) != 1:
            return {**base, "ok": False, "reason": "none" if not nodes else "ambiguous", "count": min(len(nodes), 99)}
        n = nodes[0]
        if op == "click":
            if _denied(page, n, spec) or (_submits(n) and _form_has_pay(page, n, spec)):
                return {**base, "ok": False, "reason": "pay_control_denied"}
            if _disabled(n):
                return {**base, "ok": False, "reason": "disabled"}
            page.clicks.append(n)
            if page.on_click:
                page.on_click(n)
        else:
            page.focused = n
        return {**base, "ok": True, "clicked": 1 if op == "click" else 0}
    if op == "press":
        res = _find_control(page, {"tiers": spec["tiers"], "deny": spec.get("deny")})
        if res.get("status") != "found":
            return {**base, "ok": False, "reason": "control_" + res.get("status", "none")}
        if res["ref"] != spec["ref"] or res["fingerprint"] != spec["fingerprint"]:
            return {**base, "ok": False, "reason": "fingerprint_changed"}
        if res["disabled"]:
            return {**base, "ok": False, "reason": "disabled"}
        n = page.refs[res["ref"]]
        page.clicks.append(n)
        if page.on_click:
            page.on_click(n)
        return {**base, "ok": True, "clicked": 1}
    return {**base, "ok": False, "reason": "unknown_op"}


class PyExecutor:
    """Executor over one ``Page`` (tests). A real executor is the extension bridge: ``run(spec) -> dict``."""

    def __init__(self, page: Page):
        self.page = page

    def run(self, spec: dict) -> dict:
        return run(self.page, spec)
