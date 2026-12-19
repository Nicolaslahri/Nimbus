"""Page drivers for the universal checkout engine (design section 2, layer 1 plumbing).

Three PageDriver implementations, all returning value-free FormGraphs:

* ``ExtensionDriver``  talks to ``extension/checkout/content.js`` through the Nimbus Hands bridge
  (``nimbusd.Bridge.call``) or the wallet's native-messaging channel. Pure transport, no logic.
* ``FixtureDriver``    loads corpus / hostile HTML with a small stdlib DOM (html.parser, no jsdom, no
  network) and produces the same FormGraph the extension would. Used by the corpus harness and the
  hostile end-to-end tests. It also simulates the extension's side of a wallet fill (it redeems a ticket
  through a callback and keeps the value inside the fake page, never in any return value).
* ``DesktopDriver``    glue from ``checkout/desktop.py`` (accessibility trees) to the PageDriver protocol.

Nothing here ever returns a field value: graphs say ``has_value`` / ``value_len`` only.
"""
from __future__ import annotations

import html
import html.parser
import json
import re
import time
from dataclasses import dataclass, field, fields as dc_fields
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from . import types as T

# ============================================================================
# tiny DOM

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
        "track", "wbr"}
AUTOCLOSE = {"option", "li", "p", "tr", "td", "th", "dt", "dd", "optgroup"}
SKIP_TEXT = {"script", "style", "noscript", "head", "title"}


class El:
    __slots__ = ("tag", "attrs", "children", "parent", "raw", "shadow", "shadow_mode")

    def __init__(self, tag: str, attrs: Optional[dict] = None, parent: "Optional[El]" = None):
        self.tag = tag
        self.attrs: dict[str, str] = attrs or {}
        self.children: list[Any] = []  # El | str
        self.parent = parent
        self.raw = ""  # script/style text
        self.shadow: Optional[El] = None  # synthetic root (tag "#shadow")
        self.shadow_mode = ""

    def get(self, k: str, default: str = "") -> str:
        v = self.attrs.get(k)
        return default if v is None else v

    def has(self, k: str) -> bool:
        return k in self.attrs

    @property
    def elems(self) -> "list[El]":
        return [c for c in self.children if isinstance(c, El)]

    def iter(self):
        """Document-order walk over light-DOM descendants (template content included, shadow roots not)."""
        for c in self.children:
            if isinstance(c, El):
                yield c
                yield from c.iter()

    def text(self, skip_templates: bool = True) -> str:
        out: list[str] = []

        def walk(e: "El") -> None:
            for c in e.children:
                if isinstance(c, str):
                    out.append(c)
                elif c.tag in SKIP_TEXT or (skip_templates and c.tag == "template"):
                    continue
                elif c.has("hidden") or "display:none" in c.get("style").replace(" ", ""):
                    continue
                else:
                    walk(c)

        walk(self)
        return re.sub(r"\s+", " ", "".join(out)).strip()

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self.tag} {self.attrs}>"


class _Parser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = El("#document")
        self.stack: list[El] = [self.root]

    def handle_starttag(self, tag: str, attrs: list) -> None:
        tag = tag.lower()
        if tag in AUTOCLOSE and self.stack[-1].tag == tag:
            self.stack.pop()
        d = {k.lower(): ("" if v is None else v) for k, v in attrs}
        e = El(tag, d, self.stack[-1])
        self.stack[-1].children.append(e)
        if tag not in VOID:
            self.stack.append(e)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        tag = tag.lower()
        d = {k.lower(): ("" if v is None else v) for k, v in attrs}
        e = El(tag, d, self.stack[-1])
        self.stack[-1].children.append(e)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in VOID:
            return
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        top = self.stack[-1]
        if top.tag in ("script", "style"):
            top.raw += data
        else:
            top.children.append(data)


def parse_html(text: str) -> El:
    p = _Parser()
    p.feed(text)
    p.close()
    root = p.root
    _attach_shadow(root)
    return root


_SHADOW_RE = re.compile(
    r"""(?:(?P<hostvar>\w+)\s*=\s*)?(?:document\.getElementById\(\s*(?P<q1>['"])(?P<hostid>[^'"]+)(?P=q1)\s*\)|(?P<hv>\w+))"""
    r"""\s*\.attachShadow\(\s*\{\s*mode\s*:\s*['"](?P<mode>open|closed)['"]\s*\}\s*\)""")
_CREATE_RE = re.compile(r"""(\w+)\s*=\s*document\.createElement\(['"](\w+)['"]\)\s*;\s*\1\.id\s*=\s*['"]([^'"]+)['"]""")
_JSSTR = r"""(?P<q>['"])(?P<s>(?:\\.|(?!(?P=q)).)*)(?P=q)"""


def _unjs(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), s)


def _attach_shadow(root: El) -> None:
    """Declarative shadow DOM (<template shadowrootmode>) and the attachShadow(...).innerHTML= idiom that
    corpus fixtures use. Closed roots keep their mode so observers can refuse to look inside."""
    by_id = {e.get("id"): e for e in root.iter() if e.get("id")}
    for e in list(root.iter()):  # declarative
        if e.tag == "template" and (e.has("shadowrootmode") or e.has("shadowroot")) and e.parent is not None:
            host = e.parent
            host.shadow = El("#shadow", {}, host)
            host.shadow.children = e.children
            host.shadow_mode = (e.get("shadowrootmode") or e.get("shadowroot") or "open").lower()
            for c in e.children:
                if isinstance(c, El):
                    c.parent = host.shadow
            host.children.remove(e)
    for sc in [e for e in root.iter() if e.tag == "script" and "attachShadow" in e.raw]:
        js = sc.raw
        created = {m.group(1): m.group(3) for m in _CREATE_RE.finditer(js)}
        for m in _SHADOW_RE.finditer(js):
            hid = m.group("hostid") or created.get(m.group("hv") or "", "")
            host = by_id.get(hid)
            if host is None and m.group("hv") in created:
                host = El("div", {"id": created[m.group("hv")]}, root)
                body = next((x for x in root.iter() if x.tag == "body"), root)
                host.parent = body
                body.children.append(host)
            if host is None:
                continue
            var = m.group("hostvar") or ""
            tail = js[m.end():]
            im = re.match(r"\s*\.innerHTML\s*=\s*" + _JSSTR, tail, re.S)
            if not im and var:
                im = re.search(re.escape(var) + r"\.innerHTML\s*=\s*" + _JSSTR, tail, re.S)
            host.shadow = El("#shadow", {}, host)
            host.shadow_mode = m.group("mode")
            if im:
                inner = parse_html(_unjs(im.group("s")))
                for c in inner.children:
                    if isinstance(c, El):
                        c.parent = host.shadow
                host.shadow.children = inner.children


# ---------------------------------------------------------------- selectors (the subset corpus fixtures use)

_TOKEN = re.compile(r"""\s*(?:(?P<comb>[>+~])|(?P<tag>[a-zA-Z][\w-]*|\*)|#(?P<id>[\w-]+)|\.(?P<cls>[\w-]+)"""
                    r"""|\[(?P<attr>[^\]]+)\]|:(?P<pseudo>[\w-]+)(?:\((?P<parg>[^)]*)\))?|(?P<ws>\s+))""")


@dataclass
class _Compound:
    tag: str = ""
    ids: list = field(default_factory=list)
    classes: list = field(default_factory=list)
    attrs: list = field(default_factory=list)
    pseudos: list = field(default_factory=list)


def _parse_selector(sel: str) -> list[list[tuple[str, _Compound]]]:
    out = []
    for alt in _split_top(sel, ","):
        alt = alt.strip()
        if not alt:
            continue
        chain: list[tuple[str, _Compound]] = []
        comb = " "
        cur: Optional[_Compound] = None
        pos = 0
        while pos < len(alt):
            m = _TOKEN.match(alt, pos)
            if not m or m.end() == pos:
                pos += 1
                continue
            pos = m.end()
            if m.group("comb"):
                if cur is not None:
                    chain.append((comb, cur))
                    cur = None
                comb = m.group("comb")
                continue
            if m.group("ws") is not None and not any(m.group(g) for g in ("tag", "id", "cls", "attr", "pseudo")):
                if cur is not None:
                    chain.append((comb, cur))
                    cur = None
                    comb = " "
                continue
            if cur is None:
                cur = _Compound()
            if m.group("tag"):
                cur.tag = m.group("tag").lower()
            elif m.group("id"):
                cur.ids.append(m.group("id"))
            elif m.group("cls"):
                cur.classes.append(m.group("cls"))
            elif m.group("attr"):
                am = re.match(r"""\s*([\w:-]+)\s*(?:([~|^$*]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\s\]]*)))?""", m.group("attr"))
                if am:
                    val = next((g for g in am.group(3, 4, 5) if g is not None), None)
                    cur.attrs.append((am.group(1).lower(), am.group(2), val))
            elif m.group("pseudo"):
                cur.pseudos.append((m.group("pseudo").lower(), (m.group("parg") or "").strip()))
        if cur is not None:
            chain.append((comb, cur))
        if chain:
            out.append(chain)
    return out


def _split_top(s: str, sep: str) -> list[str]:
    parts, depth, q, cur = [], 0, "", []
    for ch in s:
        if q:
            if ch == q:
                q = ""
        elif ch in "'\"":
            q = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == sep and depth == 0 and not q:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _siblings(e: El) -> list[El]:
    return e.parent.elems if e.parent is not None else [e]


def _match_compound(e: El, c: _Compound) -> bool:
    if c.tag and c.tag != "*" and e.tag != c.tag:
        return False
    for i in c.ids:
        if e.get("id") != i:
            return False
    cls = e.get("class").split()
    for k in c.classes:
        if k not in cls:
            return False
    for name, op, val in c.attrs:
        if name not in e.attrs:
            return False
        have = e.attrs[name]
        if op is None:
            continue
        if val is None:
            val = ""
        if op == "=" and have != val:
            return False
        if op == "~=" and val not in have.split():
            return False
        if op == "^=" and not have.startswith(val):
            return False
        if op == "$=" and not have.endswith(val):
            return False
        if op == "*=" and val not in have:
            return False
        if op == "|=" and not (have == val or have.startswith(val + "-")):
            return False
    for name, arg in c.pseudos:
        sib = _siblings(e)
        if name == "first-child" and sib[0] is not e:
            return False
        if name == "last-child" and sib[-1] is not e:
            return False
        if name == "first-of-type" and [s for s in sib if s.tag == e.tag][0] is not e:
            return False
        if name == "last-of-type" and [s for s in sib if s.tag == e.tag][-1] is not e:
            return False
        if name in ("nth-child", "nth-of-type"):
            pool = sib if name == "nth-child" else [s for s in sib if s.tag == e.tag]
            idx = pool.index(e) + 1
            if arg.isdigit():
                if idx != int(arg):
                    return False
            elif arg == "odd":
                if idx % 2 != 1:
                    return False
            elif arg == "even":
                if idx % 2 != 0:
                    return False
        if name in ("text", "has-text", "contains"):
            want = arg.strip("'\" ").lower()
            if want not in e.text().lower():
                return False
        if name == "not":
            alts = _parse_selector(arg)
            if any(_match_chain(e, ch) for ch in alts):
                return False
    return True


def _match_chain(e: El, chain: list[tuple[str, _Compound]]) -> bool:
    if not _match_compound(e, chain[-1][1]):
        return False
    if len(chain) == 1:
        return True
    comb = chain[-1][0]
    rest = chain[:-1]
    if comb == ">":
        return e.parent is not None and _match_chain(e.parent, rest) if e.parent and e.parent.tag != "#document" else False
    if comb in ("+", "~"):
        sib = _siblings(e)
        i = sib.index(e)
        cands = sib[:i][-1:] if comb == "+" else sib[:i]
        return any(_match_chain(s, rest) for s in cands)
    p = e.parent
    while p is not None and p.tag != "#document":
        if _match_chain(p, rest):
            return True
        p = p.parent
    return False


def select(root: El, selector: str) -> list[El]:
    chains = _parse_selector(selector)
    out = []
    for e in _walk_all(root):
        if any(_match_chain(e, ch) for ch in chains):
            out.append(e)
    return out


def _walk_all(root: El):
    """Light DOM plus open shadow roots (what a selector in a fixture file can reach)."""
    for c in root.iter():
        yield c
    for c in root.iter():
        if c.shadow is not None:
            for s in c.shadow.iter():
                yield s


# ============================================================================
# FormGraph builder

_AC_SECTIONS = {"shipping", "billing", "home", "work", "mobile", "fax", "pager"}
CURRENCY = re.compile(r"(?:₹|rs\.?|inr|\$|usd|€|eur|£|gbp)\s?[\d,]+(?:\.\d{1,2})?|[\d,]+(?:\.\d{1,2})?\s?(?:₹|rs\.?|inr)", re.I)
TOTALISH = re.compile(r"total|grand|payable|amount|amt|to.?pay|balance|price", re.I)
CAPTCHA_SRC = re.compile(r"recaptcha|hcaptcha|turnstile|captcha|challenges\.cloudflare", re.I)
BUTTON_ROLES = {"button", "link", "menuitem", "tab"}
CHOICE_ROLES = {"radio", "checkbox", "option", "switch", "menuitemradio", "menuitemcheckbox"}
FIELD_ROLES = {"textbox", "searchbox", "combobox", "spinbutton", "slider"}
KEEP_ATTRS = ("formcontrolname", "class", "data-testid", "data-field", "data-method", "data-index", "aria-pressed",
              "aria-checked", "aria-selected", "aria-expanded", "aria-current", "data-test", "data-qa", "name")
VALUE_OK_TYPES = {"radio", "checkbox", "submit", "button", "reset"}


def _origin(url: str, default: str = "") -> str:
    u = urlsplit(url or "")
    if u.scheme in ("http", "https") and u.netloc:
        return f"{u.scheme}://{u.netloc}".lower()
    return default


def _trim(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n]


def _hidden_inline(e: El) -> bool:
    st = e.get("style").replace(" ", "").lower()
    return (e.has("hidden") or "display:none" in st or "visibility:hidden" in st or e.get("type") == "hidden"
            or e.get("aria-hidden") == "true")


class _GraphBuilder:
    """DOM -> FormGraph. Mirrors what extension/checkout does in the browser, minus layout."""

    def __init__(self, root: El, origin: str, path: str, lang_default: str = "") -> None:
        self.root = root
        self.top_origin = origin
        self.path = path
        self.nodes: list[T.Node] = []
        self.frames: list[str] = []
        self.groups: list[T.Group] = []
        self.y = 0.0
        self.labels_for: dict[tuple[str, str], El] = {}
        self.lang = lang_default
        self.iframe_idx: dict[str, int] = {}  # frame path -> number of iframes seen in it
        self.iframe_path: dict[int, str] = {}  # id(iframe El) -> its frame path
        self.el_nid: dict[int, str] = {}  # id(El) -> nid of the node emitted for it (test/harness helper)
        self._cur: Optional[El] = None
        self.group_members: dict[str, list[str]] = {}

    # ------------------------------------------------------------ build
    def build(self) -> T.FormGraph:
        html_el = next((e for e in self.root.iter() if e.tag == "html"), None)
        if html_el is not None and html_el.get("lang"):
            self.lang = html_el.get("lang")
        title_el = next((e for e in self.root.iter() if e.tag == "title"), None)
        title = _trim(title_el.text(False) if title_el else "", 120)
        body = next((e for e in self.root.iter() if e.tag == "body"), self.root)
        self._scope(body, "t", self.top_origin, False, hidden=False)
        for gid, nids in self.group_members.items():
            if len(nids) > 1:
                kind = "otp" if gid.startswith("otp:") else "choice"
                self.groups.append(T.Group(gid=gid, kind=kind, nids=tuple(nids)))
        return T.FormGraph(url_origin=self.top_origin, url_path=self.path, title=title, lang=self.lang,
                           nodes=tuple(self.nodes), frames=tuple(dict.fromkeys(self.frames)), groups=tuple(self.groups),
                           captured_at=time.time(), source="dom")

    # ------------------------------------------------------------ traversal
    def _scope(self, container: El, frame_path: str, frame_origin: str, in_shadow: bool, hidden: bool) -> None:
        """One document or shadow scope. Labels resolve within the scope."""
        labels: dict[str, El] = {}
        for e in container.iter():
            if e.tag == "label" and e.get("for"):
                labels[e.get("for")] = e
        ids = {e.get("id"): e for e in container.iter() if e.get("id")}
        self._walk(container, frame_path, frame_origin, in_shadow, hidden, labels, ids, "")

    def _walk(self, parent: El, fp: str, fo: str, shadow: bool, hidden: bool, labels, ids, dpath: str) -> None:
        kids = parent.elems
        counts: dict[str, int] = {}
        last_frame_origin = ""
        for i, e in enumerate(kids):
            counts[e.tag] = counts.get(e.tag, 0) + 1
            seg = f"{e.tag}:{counts[e.tag]}"
            path = (dpath + seg) if (not dpath or dpath.endswith(" >>> ")) else dpath + "/" + seg
            if e.tag in ("script", "style", "head", "title", "meta", "link", "noscript"):
                continue
            hid = hidden or _hidden_inline(e)
            if e.tag == "template":
                # corpus convention: a plain <template> after an <iframe> is that frame's (cross-origin) content
                src_origin = ""
                prev_if = None
                for prev in reversed(kids[:i]):
                    if prev.tag == "iframe":
                        src_origin = _origin(prev.get("src"), fo)
                        prev_if = prev
                        break
                if not src_origin:
                    for f in self.root.iter():
                        if f.tag == "iframe":
                            src_origin = _origin(f.get("src"), "")
                            prev_if = f
                if src_origin:
                    sub = self.iframe_path.get(id(prev_if)) if prev_if is not None else None
                    if sub is None:
                        k = self.iframe_idx.get(fp, 0)
                        self.iframe_idx[fp] = k + 1
                        sub = str(k) if fp == "t" else f"{fp}.{k}"
                    self.frames.append(src_origin)
                    inner_labels = {x.get("for"): x for x in e.iter() if x.tag == "label" and x.get("for")}
                    inner_ids = {x.get("id"): x for x in e.iter() if x.get("id")}
                    self._walk(e, sub, src_origin, shadow, hid, inner_labels, inner_ids, "")
                else:
                    self._walk(e, fp, fo, shadow, True, labels, ids, path)  # inert template: not rendered
                continue
            self._emit(e, fp, fo, shadow, hid, labels, ids, path, parent, kids, i)
            if e.shadow is not None:
                if e.shadow_mode == "closed":
                    self._add(T.Node(nid=f"{fp}|{path} >>> #closed", kind="frame", frame_path=fp, tag="shadow-closed",
                                     role="shadow-closed", in_shadow=True, frame_origin=fo, visible=not hid,
                                     rect=self._rect()))
                else:
                    sl = {x.get("for"): x for x in e.shadow.iter() if x.tag == "label" and x.get("for")}
                    si = {x.get("id"): x for x in e.shadow.iter() if x.get("id")}
                    self._walk(e.shadow, fp, fo, True, hid, sl, si, path + " >>> ")
            if e.tag in ("iframe", "frame"):
                continue
            self._walk(e, fp, fo, shadow, hid, labels, ids, path)

    # ------------------------------------------------------------ nodes
    def _rect(self) -> tuple:
        self.y += 36.0
        return (16.0, self.y, 320.0, 32.0)

    def _add(self, n: T.Node) -> None:
        self.nodes.append(n)
        if self._cur is not None and id(self._cur) not in self.el_nid:
            self.el_nid[id(self._cur)] = n.nid

    def _label_for(self, e: El, labels: dict, ids: dict) -> str:
        eid = e.get("id")
        if eid and eid in labels:
            return _trim(self._label_text(labels[eid]), 120)
        p = e.parent
        while p is not None:
            if p.tag == "label":
                return _trim(self._label_text(p, exclude=e), 120)
            p = p.parent
        lb = e.get("aria-labelledby")
        if lb:
            t = " ".join(ids[x].text() for x in lb.split() if x in ids)
            if t:
                return _trim(t, 120)
        return ""

    @staticmethod
    def _label_text(lab: El, exclude: Optional[El] = None) -> str:
        out: list[str] = []

        def walk(x: El) -> None:
            for c in x.children:
                if isinstance(c, str):
                    out.append(c)
                elif c is exclude or c.tag in ("input", "select", "textarea", "script", "style", "template", "button"):
                    continue
                else:
                    walk(c)

        walk(lab)
        return re.sub(r"\s+", " ", "".join(out)).strip()

    def _nearby(self, e: El) -> str:
        """Text just before the element in its container (bounded). Page text is untrusted: bounded + stripped."""
        bits: list[str] = []
        par = e.parent
        if par is None:
            return ""
        idx = par.children.index(e) if e in par.children else 0
        for c in reversed(par.children[:idx][-4:]):
            t = c if isinstance(c, str) else (c.text() if c.tag not in ("input", "select", "textarea", "script", "style", "template") else "")
            t = (t or "").strip()
            if t:
                bits.append(t)
            if sum(len(b) for b in bits) >= 80:
                break
        s = " ".join(reversed(bits))
        if not s and par.tag not in ("body", "#document", "#shadow"):
            s = " ".join(c for c in par.children if isinstance(c, str)).strip()
        return _trim(s, 80)

    def _attrs(self, e: El) -> tuple:
        out = [(k, _trim(e.get(k), 80)) for k in KEEP_ATTRS if e.has(k) and k != "name"]
        if e.tag == "input" and e.get("type", "text").lower() in VALUE_OK_TYPES and e.has("value"):
            out.append(("value", _trim(e.get("value"), 40)))
        if e.tag == "a" and e.has("href"):
            out.append(("href_kind", "hash" if e.get("href").startswith("#") else "link"))
        return tuple(out)

    def _autocomplete(self, e: El) -> tuple:
        toks = [t for t in e.get("autocomplete").lower().split() if t]
        return tuple(toks)

    def _emit(self, e: El, fp: str, fo: str, shadow: bool, hid: bool, labels, ids, path: str, parent: El, kids, i: int) -> None:
        self._cur = e
        tag = e.tag
        role = e.get("role").lower()
        typ = e.get("type", "text" if tag == "input" else "").lower()
        nid = f"{fp}|{path}"
        common = dict(nid=nid, frame_path=fp, tag=tag, role=role or "", name=e.get("name"), ident=e.get("id"),
                      in_shadow=shadow, frame_origin=fo, visible=not hid, lang=e.get("lang") or self.lang,
                      title=_trim(e.get("title"), 80), rect=self._rect(), attrs=self._attrs(e))
        if tag == "iframe" or tag == "frame":
            k = self.iframe_idx.get(fp, 0)
            self.iframe_idx[fp] = k + 1
            self.iframe_path[id(e)] = str(k) if fp == "t" else f"{fp}.{k}"
            org = _origin(e.get("src"), fo if not e.get("src") else "")
            if e.get("src") and not org:
                org = fo
            self.frames.append(org)
            kind = "captcha" if CAPTCHA_SRC.search(e.get("src") + " " + e.get("title") + " " + e.get("name") + " " + e.get("class")) else "frame"
            self._add(T.Node(kind=kind, input_type="", **{**common, "frame_origin": org or fo, "role": role or "iframe"},
                             text=_trim(e.get("title") or e.get("name"), 80), label=_trim(e.get("title"), 80)))
            return
        if tag in ("input", "textarea", "select") and typ != "hidden":
            al = e.get("aria-label")
            lbl = self._label_for(e, labels, ids)
            opts: tuple = ()
            if tag == "select":
                opts = tuple(_trim(o.text(False), 60) for o in e.iter() if o.tag == "option")[:60]
            kind = "field"
            if typ in ("radio", "checkbox") or role in CHOICE_ROLES:
                kind = "choice"
            elif typ == "file":
                kind = "file"
            elif typ in ("submit", "button", "reset", "image"):
                kind = "button"
            has_value = bool(e.get("value")) and typ not in VALUE_OK_TYPES
            ml = e.get("maxlength")
            node = T.Node(
                kind=kind, input_type=typ if tag == "input" else tag, label=lbl, placeholder=_trim(e.get("placeholder"), 80),
                aria=_trim(al, 80), nearby=self._nearby(e), pattern=e.get("pattern"),
                maxlength=int(ml) if ml.isdigit() else 0, inputmode=e.get("inputmode"),
                autocomplete=self._autocomplete(e), readonly=e.has("readonly"), disabled=e.has("disabled"),
                options=opts, checked=e.has("checked"), selected=e.has("selected"),
                has_value=has_value, value_len=len(e.get("value")) if has_value else 0,
                text=_trim(e.get("value") if kind == "button" else "", 60),
                group_hint=e.get("name") if kind == "choice" and e.get("name") else "",
                **{**common, "role": role or ("combobox" if tag == "select" else "")})
            if typ in ("text", "tel", "number", "password") and ml == "1":
                gid = "otp:" + fp + "|" + (parent.get("class") or parent.tag) + ":" + str(id(parent) % 9973)
                self.group_members.setdefault(gid, []).append(nid)
            if kind == "choice" and e.get("name"):
                self.group_members.setdefault("choice:" + fp + ":" + e.get("name"), []).append(nid)
            self._add(node)
            if e.has("contenteditable"):
                pass
            return
        if tag == "input":  # hidden
            return
        if tag == "button" or (tag == "a" and (role == "button" or e.has("href") or e.has("onclick"))) or role in BUTTON_ROLES:
            txt = e.text() or e.get("aria-label") or e.get("title") or e.get("value")
            k = "choice" if role in ("tab", "radio", "option") or e.has("aria-pressed") else "button"
            self._add(T.Node(kind=k, input_type=typ if tag == "button" else "", label=_trim(e.get("aria-label"), 80),
                             aria=_trim(e.get("aria-label"), 80), nearby="", disabled=e.has("disabled") or e.get("aria-disabled") == "true",
                             selected=e.get("aria-selected") == "true" or e.get("aria-pressed") == "true",
                             checked=e.get("aria-checked") == "true", text=_trim(txt, 80), **common))
            return
        if role in CHOICE_ROLES or (role in FIELD_ROLES):
            k = "choice" if role in CHOICE_ROLES else "field"
            self._add(T.Node(kind=k, label=self._label_for(e, labels, ids) or _trim(e.get("aria-label"), 80), aria=_trim(e.get("aria-label"), 80),
                             nearby=self._nearby(e), text=_trim(e.text(), 80), checked=e.get("aria-checked") == "true",
                             selected=e.get("aria-selected") == "true" or e.get("aria-pressed") == "true", **common))
            return
        if tag == "img" and re.search(r"captcha", " ".join([e.get("id"), e.get("class"), e.get("alt"), e.get("src")]), re.I):
            self._add(T.Node(kind="captcha", text=_trim(e.get("alt"), 60), **common))
            return
        cls_id = e.get("class") + " " + e.get("id")
        if re.search(r"g-recaptcha|h-captcha|cf-turnstile|captcha-widget", cls_id, re.I):
            self._add(T.Node(kind="captcha", text="", **common))
            return
        if tag in ("h1", "h2", "h3", "h4", "legend", "p", "label", "span", "div", "li", "td", "th", "dd", "dt", "strong", "b", "em", "small"):
            if tag == "label" and (e.has("for") or any(x.tag in ("input", "select", "textarea") for x in e.iter())):
                return  # the label text is the field's label, not a separate text node
            own = " ".join(c for c in e.children if isinstance(c, str)).strip()
            if tag in ("h1", "h2", "h3", "h4", "legend"):
                own = e.text()
            if not own:
                return
            own = _trim(own, 160)
            kind = "text"
            if TOTALISH.search(cls_id + " " + own) and CURRENCY.search(own) and len(own) < 80:
                kind = "total"
            if tag == "label" and not own:
                return
            self._add(T.Node(kind=kind, text=own, **common))


def build_graph(html_text: str, origin: str, path: str = "/", lang: str = "") -> tuple[T.FormGraph, El]:
    g, root, _ = build_graph_map(html_text, origin, path, lang)
    return g, root


def build_graph_map(html_text: str, origin: str, path: str = "/", lang: str = "") -> tuple[T.FormGraph, El, dict]:
    """Like build_graph, plus {id(El): nid} so tests can resolve a CSS selector to a graph node."""
    root = parse_html(html_text)
    b = _GraphBuilder(root, origin, path, lang)
    g = b.build()
    return g, root, b.el_nid


# ============================================================================
# FixtureDriver


@dataclass
class Page:
    html: str
    origin: str = "https://fixture.test"
    path: str = "/"
    advance_to: Optional[int] = None  # page index a click on a non-final control leads to (default: next)
    on_click: Mapping[str, int] = field(default_factory=dict)  # selector -> page index


class FixtureDriver:
    """PageDriver over static HTML. Simulates the extension's role: it owns the field values."""

    def __init__(self, pages: Sequence[Page] | Page | str, origin: str = "https://fixture.test",
                 redeem: Optional[Callable[[str, str, str, str], str]] = None,
                 final_pay_selectors: Sequence[str] = ()) -> None:
        if isinstance(pages, str):
            pages = [Page(pages, origin)]
        elif isinstance(pages, Page):
            pages = [pages]
        self.pages = list(pages)
        self.idx = 0
        self.redeem = redeem  # (nonce, role, frame_origin, top_origin) -> value or ''; the value stays inside the fake page
        self.final_pay_selectors = tuple(final_pay_selectors)
        self.log: list[dict] = []  # non-secret record of what was done
        self.page_values: dict[tuple[int, str], str] = {}  # the fake page's own state: never returned anywhere
        self.pay_clicks: list[dict] = []
        self.settled = 0
        self._graph: Optional[T.FormGraph] = None
        self._root: Optional[El] = None
        self.checked: dict[tuple[int, str], bool] = {}  # (page, nid) -> checkbox/radio state the page changed
        self.settings: dict = {}

    # -------------------------------------------------------- protocol
    def _load(self) -> None:
        p = self.pages[self.idx]
        self._graph, self._root = build_graph(p.html, p.origin, p.path)

    def observe(self) -> T.FormGraph:
        self._load()
        g = self._graph
        nodes = []
        for n in g.nodes:
            v = self.page_values.get((self.idx, n.nid))
            if v is not None and n.kind in ("field", "file"):
                n = _replace(n, has_value=True, value_len=len(v))
            ck = self.checked.get((self.idx, n.nid))
            if ck is not None and n.kind == "choice":
                n = _replace(n, checked=ck)
            nodes.append(n)
        return _replace(g, nodes=tuple(nodes))

    def settle(self) -> None:
        self.settled += 1

    def perform(self, action: T.Action) -> None:
        rec = {"op": action.op, "nid": action.nid, "role": action.role, "handle": action.handle,
               "origin": self.pages[self.idx].origin, "page": self.idx}
        if action.op == "fill_intent":
            self.page_values[(self.idx, action.nid)] = action.text  # intent text is non-secret by construction
            rec["len"] = len(action.text)
        elif action.op == "fill_wallet":
            node = self._node(action.nid)
            rec["frame_origin"] = node.frame_origin if node else ""
            if self.redeem is None or node is None:
                rec["result"] = "no_redeem"
            else:
                v = self.redeem(action.text, action.role, node.frame_origin, self.pages[self.idx].origin)
                if v:
                    self.page_values[(self.idx, action.nid)] = v
                    rec["result"] = "filled"
                else:
                    rec["result"] = "refused"
        elif action.op == "choose":
            rec["text"] = action.text
            node = self._node(action.nid)
            if node is not None and node.kind == "choice":
                self.checked[(self.idx, action.nid)] = True
            elif node is not None and node.kind == "button":
                self._advance(action.nid)
        elif action.op == "click":
            node = self._node(action.nid)
            rec["label"] = node.text if node else ""
            if node is not None and self._is_final_pay(node):
                self.pay_clicks.append({"nid": action.nid, "page": self.idx, "authorised": action.role == "final_pay" and bool(action.handle)})
                rec["final_pay_click"] = True
            elif node is not None and node.kind == "choice" and node.input_type in ("checkbox", "radio"):
                self.checked[(self.idx, action.nid)] = (not node.checked) if node.input_type == "checkbox" else True
                rec["toggled"] = True
            elif node is not None and node.kind == "button" or (node is not None and node.tag in ("a", "button")):
                self._advance(action.nid)
        elif action.op == "stop_confirm":
            rec["stopped"] = True
        self.log.append(rec)

    # -------------------------------------------------------- helpers
    def _node(self, nid: str) -> Optional[T.Node]:
        if self._graph is None:
            self._load()
        return self._graph.node(nid) if self._graph else None

    def _is_final_pay(self, n: T.Node) -> bool:
        if self.final_pay_selectors and self._root is not None:
            for s in self.final_pay_selectors:
                for el in select(self._root, s):
                    if el.get("id") and el.get("id") == n.ident or (n.text and el.text() == n.text):
                        return True
        return bool(re.search(r"\b(pay|place order|buy now|book|confirm order|subscribe|pay now|complete purchase)\b", n.text or "", re.I)
                    and re.search(r"[\d]", n.text or ""))

    def _advance(self, nid: str) -> None:
        p = self.pages[self.idx]
        nxt = p.advance_to
        if nxt is None and self.idx + 1 < len(self.pages):
            nxt = self.idx + 1
        if nxt is not None and 0 <= nxt < len(self.pages):
            self.idx = nxt
            self._graph = None

    # test hooks
    def value_of(self, nid: str) -> Optional[str]:
        return self.page_values.get((self.idx, nid))


def _replace(obj: Any, **kw: Any) -> Any:
    from dataclasses import replace
    return replace(obj, **kw)


# ============================================================================
# ExtensionDriver


class ExtensionDriver:
    """PageDriver over the browser extension.

    ``transport.call(op, **kw)`` is ``nimbusd.Bridge.call`` (WebSocket to the Hands extension) or any object with the
    same shape (the wallet's native-messaging channel, a test double). Wire ops, implemented in extension/background.js
    on top of extension/checkout/content.js (message ns ``nimbus.checkout``):

    * ``checkout_observe``  {tab?}                 -> {graph: FormGraph dict merged over every frame}
    * ``checkout_act``      {action, expect}       -> {ok, error?}   routed to the frame the nid lives in
    * ``checkout_settle``   {quiet_ms, timeout_ms} -> {settled}

    Wallet fills carry only (nid, role, handle, nonce, allowed_origins): the content script redeems the nonce with the
    wallet itself. Nothing on this class can see or send a field value; ``fill_intent`` text is non-secret by
    construction (the executor refuses it for secret fields anyway).
    """

    def __init__(self, transport: Any, tab: Optional[int] = None, window_id: Optional[int] = None,
                 timeout: float = 15.0) -> None:
        self.transport = transport
        self.tab = tab
        self.window_id = window_id
        self.timeout = timeout
        self.last_graph: Optional[T.FormGraph] = None
        self._pay: dict[str, Any] = {}

    def _call(self, op: str, **kw: Any) -> Any:
        if self.tab is not None:
            kw.setdefault("tab", self.tab)
        if self.window_id is not None:
            kw.setdefault("windowId", self.window_id)
        return self.transport.call(op, timeout=self.timeout, **kw)

    def set_pay_context(self, cart_hash: str, total: float) -> None:
        """Called by the engine right before the (token-gated) final click so the extension can verify the token."""
        self._pay = {"cart_hash": cart_hash, "total": total}

    def observe(self) -> T.FormGraph:
        data = self._call("checkout_observe") or {}
        graph = _strip_values(T.FormGraph.from_dict(data.get("graph", data)))
        self.last_graph = graph
        return graph

    def _wire(self, action: T.Action) -> Optional[dict]:
        g = self.last_graph
        node = g.node(action.nid) if g and action.nid else None
        fo = node.frame_origin if node else ""
        top = g.url_origin if g else ""
        base = {"op": action.op, "nid": action.nid, "expect_origin": fo}
        if action.op == "fill_wallet":
            allowed = [o for o in dict.fromkeys([top, fo]) if o]
            return {**base, "role": action.role, "handle": action.handle, "nonce": action.text, "allowed_origins": allowed}
        if action.op == "fill_intent":
            return {**base, "text": action.text, "role": action.role}
        if action.op == "click":
            if action.role == "final_pay":
                return {**base, "final_pay": True, "pay_token": action.handle, **self._pay}
            return {**base}
        if action.op == "choose":
            return {**base, "label": action.text}
        if action.op == "scroll_into_view":
            return base
        if action.op == "wait":
            return {"op": "wait", "nid": ""}
        return None  # handoff / stop_confirm are engine-side states, nothing to do in the page

    def perform(self, action: T.Action) -> None:
        wire = self._wire(action)
        if wire is None:
            return
        r = self._call("checkout_act", action=wire, expect={"frame_origin": wire.get("expect_origin", ""),
                                                            "top_origin": self.last_graph.url_origin if self.last_graph else ""})
        if isinstance(r, Mapping) and r.get("ok") is False:
            err = r.get("error")
            code = err.get("code") if isinstance(err, Mapping) else str(err or "refused")
            raise RuntimeError(f"extension refused {action.op}: {code}")

    def settle(self) -> None:
        self._call("checkout_settle", quiet_ms=400, timeout_ms=8000)


def _strip_values(graph: T.FormGraph) -> T.FormGraph:
    """Belt and braces: if a (buggy) content script leaked a value-like attr, drop it before it enters the engine."""
    drop = {"value", "val", "current_value"}
    nodes = []
    for n in graph.nodes:
        if n.kind in ("field", "file") and any(k in drop for k, _ in n.attrs):
            n = _replace(n, attrs=tuple((k, v) for k, v in n.attrs if k not in drop))
        nodes.append(n)
    return _replace(graph, nodes=tuple(nodes))


# ============================================================================
# DesktopDriver


class DesktopDriver:
    """Glue to checkout/desktop.py (part 5). Duck-typed: desktop.py provides an object with ``observe() ->
    FormGraph`` (built from AT-SPI / UI Automation) and ``act(Action)``; this class adapts it to PageDriver and
    refuses any action the web path would refuse (no clipboard fills, no secret values)."""

    def __init__(self, backend: Any = None) -> None:
        if backend is None:
            from . import desktop as _desktop  # part 5; imported lazily so web-only use needs nothing
            factory = getattr(_desktop, "default_backend", None) or getattr(_desktop, "DesktopBackend", None)
            backend = factory() if callable(factory) else _desktop
        self.backend = backend

    def observe(self) -> T.FormGraph:
        for name in ("observe", "form_graph", "graph", "snapshot"):
            fn = getattr(self.backend, name, None)
            if callable(fn):
                g = fn()
                if isinstance(g, Mapping):
                    g = T.FormGraph.from_dict(g)
                return _strip_values(g)
        raise RuntimeError("desktop backend has no observe()")

    def perform(self, action: T.Action) -> None:
        if action.op == "fill_intent" and re.search(r"clipboard", action.text or "", re.I):
            raise RuntimeError("clipboard fills are not allowed")
        for name in ("perform", "act", "do"):
            fn = getattr(self.backend, name, None)
            if callable(fn):
                fn(action)
                return
        raise RuntimeError("desktop backend has no perform()")

    def settle(self) -> None:
        fn = getattr(self.backend, "settle", None)
        if callable(fn):
            fn()
        else:
            time.sleep(0.3)
