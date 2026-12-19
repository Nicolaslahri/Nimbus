"""Test helper: static HTML -> FormGraph-like text/button/field/choice nodes.

Mirrors what the extension observer emits closely enough for the cart/product/
variant engines: '/'-joined element paths with sibling index, text runs split at
<br>, buttons, radios/checkboxes with resolved labels, aria-pressed/checked/selected.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Optional

VOID = {"br", "img", "input", "meta", "link", "hr", "area", "base", "col", "embed", "source", "wbr"}
SKIP = {"script", "style", "head", "title", "template"}


@dataclass
class N:
    nid: str
    kind: str = "text"
    tag: str = ""
    role: str = ""
    input_type: str = ""
    name: str = ""
    ident: str = ""
    label: str = ""
    placeholder: str = ""
    aria: str = ""
    title: str = ""
    nearby: str = ""
    text: str = ""
    options: tuple = ()
    checked: Optional[bool] = None
    selected: Optional[bool] = None
    disabled: bool = False
    visible: bool = True
    has_value: bool = False
    cls: str = ""


class _El:
    def __init__(self, tag, attrs, parent, idx):
        self.tag, self.attrs, self.parent, self.idx = tag, dict(attrs), parent, idx
        self.children: list = []  # _El or str
        self.counts: dict[str, int] = {}

    @property
    def path(self):
        seg = f"{self.tag}[{self.idx}]"
        return (self.parent.path + "/" + seg) if self.parent is not None and self.parent.tag != "#root" else seg


class _P(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _El("#root", [], None, 0)
        self.cur = self.root

    def _open(self, tag, attrs):
        i = self.cur.counts.get(tag, 0)
        self.cur.counts[tag] = i + 1
        el = _El(tag, attrs, self.cur, i)
        self.cur.children.append(el)
        return el

    def handle_starttag(self, tag, attrs):
        el = self._open(tag, attrs)
        if tag not in VOID:
            self.cur = el

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs)

    def handle_endtag(self, tag):
        e = self.cur
        while e is not None and e.tag != tag:
            e = e.parent
        if e is not None and e.parent is not None:
            self.cur = e.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def _plain(el) -> str:
    out = []
    for c in el.children:
        out.append(c if isinstance(c, str) else (_plain(c) if c.tag not in SKIP else ""))
    return " ".join("".join(out).split())


def _bool(v):
    return None if v is None else str(v).lower() == "true"


def html_to_nodes(html: str, *, url_origin: str = "") -> list[N]:
    p = _P()
    p.feed(html)
    out: list[N] = []

    def label_for(el, root) -> str:
        i = el.attrs.get("id")
        if i:
            def find(e):
                for c in e.children:
                    if isinstance(c, _El):
                        if c.tag == "label" and c.attrs.get("for") == i:
                            return _plain(c)
                        r = find(c)
                        if r:
                            return r
                return ""
            r = find(root)
            if r:
                return r
        if el.parent is not None and el.parent.tag == "label":
            return _plain(el.parent)
        return el.attrs.get("aria-label", "") or el.attrs.get("placeholder", "")

    def walk(el, parent_hidden=False):
        if el.tag in SKIP:
            return
        a = el.attrs
        hidden = parent_hidden or "hidden" in a or a.get("aria-hidden") == "true" or "display:none" in a.get("style", "").replace(" ", "")
        cls = a.get("class", "")
        state_checked = _bool(a.get("aria-pressed", a.get("aria-checked")))
        state_sel = _bool(a.get("aria-selected"))
        if state_sel is None and any(w in cls.split() for w in ("selected", "active", "chosen", "is-selected")):
            state_sel = True
        if el.tag == "input":
            t = a.get("type", "text")
            if t in ("radio", "checkbox"):
                lab = label_for(el, p.root)
                out.append(N(el.path, "choice", "input", a.get("role", t), t, a.get("name", ""), a.get("id", ""), lab, "", a.get("aria-label", ""), text=lab, checked=("checked" in a), disabled="disabled" in a, visible=not hidden))
            elif t in ("submit", "button"):
                v = a.get("value", "")
                out.append(N(el.path, "button", "input", "button", t, a.get("name", ""), a.get("id", ""), v, text=v, visible=not hidden))
            else:
                out.append(N(el.path, "field", "input", a.get("role", ""), t, a.get("name", ""), a.get("id", ""), label_for(el, p.root), a.get("placeholder", ""), a.get("aria-label", ""), visible=not hidden and t != "hidden", has_value=bool(a.get("value"))))
            return
        if el.tag in ("select", "textarea"):
            opts = tuple(_plain(c) for c in el.children if isinstance(c, _El) and c.tag == "option")
            sel = next((_plain(c) for c in el.children if isinstance(c, _El) and c.tag == "option" and "selected" in c.attrs), "")
            out.append(N(el.path, "field", el.tag, "", "select" if el.tag == "select" else "textarea", a.get("name", ""), a.get("id", ""), label_for(el, p.root), "", a.get("aria-label", ""), options=opts, text=sel, visible=not hidden))
            return
        if el.tag == "button" or a.get("role") == "button":
            t = _plain(el)
            out.append(N(el.path, "button", el.tag, "button", "", a.get("name", ""), a.get("id", ""), t, "", a.get("aria-label", ""), text=t, checked=state_checked, selected=state_sel, disabled="disabled" in a, visible=not hidden, cls=cls))
            return
        if a.get("role") in ("radio", "option", "tab", "checkbox", "switch") and not hidden:
            t = _plain(el)
            out.append(N(el.path, "choice", el.tag, a["role"], "", "", a.get("id", ""), t, "", a.get("aria-label", ""), text=t, checked=state_checked, selected=state_sel, disabled="disabled" in a or a.get("aria-disabled") == "true", cls=cls))
            return
        if el.tag == "label" and any(isinstance(c, _El) and c.tag == "input" and c.attrs.get("type") in ("radio", "checkbox") for c in el.children):
            for c in el.children:
                if isinstance(c, _El):
                    walk(c, hidden)
            return
        # ordered pass: text segments split by <br> and by child elements
        segs: list[tuple[int, str]] = []  # (position in children, text)
        events: list = []
        cur: list[str] = []
        for c in el.children:
            if isinstance(c, str):
                cur.append(c)
            else:
                t = " ".join("".join(cur).split())
                if t:
                    events.append(("t", t))
                cur = []
                if c.tag != "br":
                    events.append(("e", c))
        t = " ".join("".join(cur).split())
        if t:
            events.append(("t", t))
        ntext = sum(1 for k, _ in events if k == "t")
        ti = 0
        for kind, v in events:
            if kind == "t":
                nid = el.path if ntext == 1 else f"{el.path}#{ti}"
                ti += 1
                out.append(N(nid, "text", el.tag, a.get("role", ""), text=v, aria=a.get("aria-label", ""), visible=not hidden, selected=state_sel, checked=state_checked, cls=cls))
            else:
                walk(v, hidden)

    for c in p.root.children:
        if isinstance(c, _El):
            walk(c)
    return out
