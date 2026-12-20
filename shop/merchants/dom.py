# SPDX-License-Identifier: MIT
"""Tiny HTML DOM, CSS selector subset and visibility model (pure stdlib).

This is the Python reference for the extension-side routines in ``routines.js``. Both sides implement the same
selector subset and the same visible-text walk, so a rule written once means the same on both. It is also what
the adapter tests run against saved or synthetic pages, without a browser.

Selector subset (enforced by ``validate_selector``): tag, ``*``, ``#id``, ``.class``, ``[a]``, ``[a=v]``,
``[a~=v]``, ``[a^=v]``, ``[a$=v]``, ``[a*=v]`` (optional ``i`` flag), ``:first-child``, ``:last-child``, ``:checked`` (the ``checked`` attribute here, live state in the browser),
``:nth-child(k)``, ``:not(<compound>)``, combinators descendant and ``>``, and comma lists.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
NEVER_VISIBLE = {"head", "script", "style", "template", "noscript", "title", "meta", "link"}
_AUTOCLOSE = {"li": {"li"}, "option": {"option"}, "p": {"p"}, "tr": {"tr"}, "td": {"td", "th"}, "th": {"td", "th"}}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "text", "index")

    def __init__(self, tag: str, attrs: dict | None = None, parent: "Node | None" = None, text: str = ""):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node] = []
        self.parent = parent
        self.text = text
        self.index = 0

    # navigation
    def elements(self):
        return [c for c in self.children if c.tag != "#text"]

    def descendants(self):
        stack = list(reversed(self.children))
        while stack:
            n = stack.pop()
            if n.tag == "#text":
                continue
            yield n
            stack.extend(reversed(n.children))

    def ancestors(self):
        n = self.parent
        while n is not None:
            yield n
            n = n.parent

    def closest(self, tag: str) -> "Node | None":
        n: Node | None = self
        while n is not None:
            if n.tag == tag:
                return n
            n = n.parent
        return None

    def get(self, name: str, default: str | None = None) -> str | None:
        return self.attrs.get(name, default)

    def __repr__(self) -> str:  # pragma: no cover - debugging only
        return f"<{self.tag} {self.attrs.get('id', '')}>"


class Document:
    def __init__(self, root: Node, style_text: str):
        self.root = root
        self.style_text = style_text
        self._rules: list[tuple[list, dict]] | None = None
        self._vis: dict[int, bool] = {}

    def all(self):
        return self.root.descendants()

    def rules(self):
        if self._rules is None:
            self._rules = _parse_rules(self.style_text)
        return self._rules


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.cur = self.root
        self.style: list[str] = []
        self._in_style = False
        self._in_raw: str | None = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        closes = _AUTOCLOSE.get(tag)
        if closes and self.cur.tag in closes:
            self.cur = self.cur.parent or self.root
        node = Node(tag, {k.lower(): (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(node)
        if tag in VOID:
            return
        self.cur = node
        if tag == "style":
            self._in_style = True
        if tag in ("script", "textarea", "title"):
            self._in_raw = tag

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        node = Node(tag, {k.lower(): (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in VOID:
            return
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is None:
            return
        self.cur = n.parent or self.root
        if tag == "style":
            self._in_style = False
        if tag == self._in_raw:
            self._in_raw = None

    def handle_data(self, data):
        if self._in_style:
            self.style.append(data)
            return
        if self._in_raw == "script":
            return
        self.cur.children.append(Node("#text", parent=self.cur, text=data))

    def handle_comment(self, data):
        return


def parse_html(html: str) -> Document:
    b = _Builder()
    b.feed(html)
    b.close()
    return Document(b.root, "\n".join(b.style))


# ---------------------------------------------------------------- selectors

class SelectorError(ValueError):
    pass


_IDENT = r"[A-Za-z_\- -￿][A-Za-z0-9_\- -￿]*"
_FORBIDDEN = re.compile(r"::|\\|[+~]")


def _parse_compound(s: str, i: int):
    comp = {"tag": None, "id": None, "classes": [], "attrs": [], "pseudos": []}
    n = len(s)
    start = i
    m = re.compile(r"\*|" + _IDENT).match(s, i)
    if m:
        comp["tag"] = m.group(0).lower() if m.group(0) != "*" else None
        i = m.end()
    while i < n:
        c = s[i]
        if c == "#":
            m = re.compile(_IDENT).match(s, i + 1)
            if not m:
                raise SelectorError(f"bad id in {s!r}")
            comp["id"] = m.group(0)
            i = m.end()
        elif c == ".":
            m = re.compile(_IDENT).match(s, i + 1)
            if not m:
                raise SelectorError(f"bad class in {s!r}")
            comp["classes"].append(m.group(0))
            i = m.end()
        elif c == "[":
            j = s.find("]", i)
            if j < 0:
                raise SelectorError(f"unclosed [ in {s!r}")
            body = s[i + 1:j].strip()
            m = re.match(r"^(" + _IDENT + r")\s*(?:([~^$*]?=)\s*(\"[^\"]*\"|'[^']*'|[^\s\]]+)(?:\s+(i))?)?$", body)
            if not m:
                raise SelectorError(f"bad attribute selector {body!r}")
            val = m.group(3)
            if val is not None and val[:1] in "\"'":
                val = val[1:-1]
            comp["attrs"].append((m.group(1).lower(), m.group(2), val, bool(m.group(4))))
            i = j + 1
        elif c == ":":
            m = re.compile(r":(" + _IDENT + r")").match(s, i)
            if not m:
                raise SelectorError(f"bad pseudo in {s!r}")
            name = m.group(1).lower()
            i = m.end()
            arg = None
            if i < n and s[i] == "(":
                depth, j = 1, i + 1
                while j < n and depth:
                    depth += (s[j] == "(") - (s[j] == ")")
                    j += 1
                if depth:
                    raise SelectorError(f"unclosed ( in {s!r}")
                arg = s[i + 1:j - 1]
                i = j
            if name not in ("first-child", "last-child", "nth-child", "not", "checked"):
                raise SelectorError(f"unsupported pseudo :{name}")
            if name == "not":
                inner, end = _parse_compound(arg or "", 0)
                if end != len(arg or ""):
                    raise SelectorError(":not() takes one compound selector")
                arg = inner
            elif name == "nth-child":
                if not re.fullmatch(r"\s*[0-9]+\s*", arg or ""):
                    raise SelectorError(":nth-child() takes an integer")
                arg = int(arg)
            comp["pseudos"].append((name, arg))
        else:
            break
    if i == start:
        raise SelectorError(f"empty selector in {s!r}")
    return comp, i


def parse_selector(sel: str):
    """-> list of complex selectors, each a list of (combinator, compound); combinator is ' ' or '>' (None first)."""
    if _FORBIDDEN.search(re.sub(r"\[[^\]]*\]", "[]", sel)):
        raise SelectorError(f"selector uses unsupported syntax: {sel!r}")
    out = []
    for part in _split_top(sel, ","):
        part = part.strip()
        if not part:
            raise SelectorError(f"empty selector in {sel!r}")
        i, n, comb, seq = 0, len(part), None, []
        while i < n:
            comp, i = _parse_compound(part, i)
            seq.append((comb, comp))
            j = i
            while j < n and part[j] == " ":
                j += 1
            if j >= n:
                break
            if part[j] == ">":
                comb = ">"
                j += 1
                while j < n and part[j] == " ":
                    j += 1
            else:
                comb = " "
            i = j
        out.append(seq)
    return out


def _split_top(s: str, sep: str):
    parts, depth, cur, q = [], 0, [], None
    for ch in s:
        if q:
            cur.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "\"'":
            q = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def validate_selector(sel: str) -> None:
    parse_selector(sel)


def _match_compound(node: Node, c) -> bool:
    if c["tag"] and node.tag != c["tag"]:
        return False
    if c["id"] is not None and node.attrs.get("id") != c["id"]:
        return False
    if c["classes"]:
        have = (node.attrs.get("class") or "").split()
        if any(k not in have for k in c["classes"]):
            return False
    for name, op, val, ci in c["attrs"]:
        v = node.attrs.get(name)
        if v is None:
            return False
        if op is None:
            continue
        a, b = (v.lower(), val.lower()) if ci else (v, val)
        if op == "=" and a != b:
            return False
        if op == "~=" and b not in a.split():
            return False
        if op == "^=" and not (b and a.startswith(b)):
            return False
        if op == "$=" and not (b and a.endswith(b)):
            return False
        if op == "*=" and not (b and b in a):
            return False
    for name, arg in c["pseudos"]:
        sibs = node.parent.elements() if node.parent else [node]
        if name == "first-child" and sibs[0] is not node:
            return False
        if name == "last-child" and sibs[-1] is not node:
            return False
        if name == "nth-child" and not (0 < arg <= len(sibs) and sibs[arg - 1] is node):
            return False
        if name == "checked" and "checked" not in node.attrs and "selected" not in node.attrs:
            return False
        if name == "not" and _match_compound(node, arg):
            return False
    return True


def _match_complex(node: Node, seq, k: int) -> bool:
    comb, comp = seq[k]
    if not _match_compound(node, comp):
        return False
    if k == 0:
        return True
    nxt = seq[k][0]
    if nxt == ">":
        p = node.parent
        return p is not None and p.tag != "#document" and _match_complex(p, seq, k - 1)
    p = node.parent
    while p is not None and p.tag != "#document":
        if _match_complex(p, seq, k - 1):
            return True
        p = p.parent
    return False


def matches(node: Node, parsed) -> bool:
    return any(_match_complex(node, seq, len(seq) - 1) for seq in parsed)


_SEL_CACHE: dict[str, list] = {}


def select_all(root: Node, sel: str) -> list[Node]:
    parsed = _SEL_CACHE.get(sel)
    if parsed is None:
        parsed = _SEL_CACHE[sel] = parse_selector(sel)
    return [n for n in root.descendants() if matches(n, parsed)]


# ---------------------------------------------------------------- hidden-ness

_DECL = re.compile(r"([a-zA-Z\-]+)\s*:\s*([^;]+)")


def _parse_decls(text: str) -> dict:
    return {m.group(1).lower(): m.group(2).strip().lower().replace("!important", "").strip() for m in _DECL.finditer(text)}


def _px(v: str) -> float | None:
    m = re.match(r"^(-?[0-9]*\.?[0-9]+)(px|em|rem|vw|vh|%)?$", v.strip())
    return float(m.group(1)) if m else None


def decls_hide(d: dict) -> bool:
    if d.get("display") == "none":
        return True
    if d.get("visibility") in ("hidden", "collapse"):
        return True
    op = d.get("opacity")
    if op is not None:
        try:
            if float(op) <= 0.001:
                return True
        except ValueError:
            pass
    fs = d.get("font-size")
    if fs is not None and _px(fs) == 0:
        return True
    for k in ("left", "right", "top", "text-indent"):
        v = d.get(k)
        if v is not None:
            n = _px(v)
            if n is not None and n <= -1000:
                return True
    if d.get("clip", "").replace(" ", "") in ("rect(0,0,0,0)", "rect(0px,0px,0px,0px)"):
        return True
    cp = d.get("clip-path", "").replace(" ", "")
    if cp.startswith("inset(50%") or cp.startswith("inset(100%"):
        return True
    tr = d.get("transform", "").replace(" ", "")
    if tr in ("scale(0)", "scale(0,0)"):
        return True
    w, h = _px(d.get("width", "x")), _px(d.get("height", "x"))
    if (w == 0 or h == 0) and d.get("overflow", d.get("overflow-x", "")) == "hidden":
        return True
    if (w == 0 and h == 0):
        return True
    if d.get("max-height") is not None and _px(d["max-height"]) == 0 and d.get("overflow") == "hidden":
        return True
    return False


def _parse_rules(css: str):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@media[^{]*\{(.*?\})\s*\}", r"\1", css, flags=re.S)
    rules = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        sel, body = m.group(1).strip(), m.group(2)
        if sel.startswith("@"):
            continue
        try:
            parsed = parse_selector(sel)
        except SelectorError:
            continue
        rules.append((parsed, _parse_decls(body)))
    return rules


def element_hidden_self(doc: Document, node: Node) -> bool:
    if node.tag in NEVER_VISIBLE:
        return True
    a = node.attrs
    if "hidden" in a or a.get("aria-hidden", "").lower() == "true" or "inert" in a:
        return True
    if node.tag == "input" and a.get("type", "").lower() == "hidden":
        return True
    if node.tag == "dialog" and "open" not in a:
        return True
    if "style" in a and decls_hide(_parse_decls(a["style"])):
        return True
    for parsed, decls in doc.rules():
        if decls and decls_hide(decls) and matches(node, parsed):
            return True
    return False


def is_visible(doc: Document, node: Node) -> bool:
    key = id(node)
    got = doc._vis.get(key)
    if got is not None:
        return got
    v = not element_hidden_self(doc, node) and (node.parent is None or node.parent.tag == "#document" or is_visible(doc, node.parent))
    doc._vis[key] = v
    return v


_WS = re.compile(r"\s+")
_BLOCKISH = {"br", "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "ul", "ol", "button", "label"}


def visible_text(doc: Document, node: Node) -> str:
    """Text of the visible subtree, whitespace collapsed. Same walk as ``routines.js``."""
    out: list[str] = []

    def walk(n: Node):
        for c in n.children:
            if c.tag == "#text":
                out.append(c.text)
            else:
                if element_hidden_self(doc, c):
                    continue
                if c.tag in _BLOCKISH:
                    out.append(" ")
                walk(c)
                if c.tag in _BLOCKISH:
                    out.append(" ")

    walk(node)
    return _WS.sub(" ", "".join(out)).strip()
