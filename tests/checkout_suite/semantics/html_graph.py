"""Test-only HTML -> FormGraph parser used by the semantics corpus harness.

It mimics what the extension observer reports (labels, autocomplete tokens, options, groups) so the
classifier can be scored on the corpus fixtures. It never reads input values (fixtures have none).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import urlsplit

from checkout.types import FormGraph, Group, Node

VOID = {"input", "img", "br", "hr", "meta", "link", "source", "area", "base", "col", "embed", "param", "track", "wbr"}
SKIP_TEXT = {"script", "style", "template", "noscript", "head", "title", "option", "select", "textarea"}


@dataclass
class El:
    tag: str
    attrs: dict
    children: list = field(default_factory=list)
    parent: Optional["El"] = None
    text: str = ""  # own text nodes joined
    shadow: bool = False

    def text_content(self, skip_controls: bool = True) -> str:
        parts = [self.text]
        for c in self.children:
            if skip_controls and c.tag in ("input", "select", "textarea", "button"):
                continue
            parts.append(c.text_content(skip_controls))
        return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()

    def cls(self) -> str:
        return self.attrs.get("class", "") or ""


class _P(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = El("root", {})
        self.cur = self.root
        self.scripts: list[str] = []
        self._in = []
        self.title = ""
        self.lang = ""
        self.comment_a11y = False

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        el = El(tag, a, parent=self.cur)
        self.cur.children.append(el)
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"]
        if tag not in VOID:
            self.cur = el
            self._in.append(tag)

    def handle_startendtag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        el = El(tag, a, parent=self.cur)
        self.cur.children.append(el)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        # pop to the matching element
        e = self.cur
        while e is not None and e.tag != tag:
            e = e.parent
        if e is not None and e.parent is not None:
            self.cur = e.parent
        if self._in and tag in self._in:
            while self._in and self._in.pop() != tag:
                pass

    def handle_data(self, data):
        if self.cur.tag == "title":
            self.title += data
        if self.cur.tag == "script":
            self.scripts.append(data)
        self.cur.text += (" " + data) if self.cur.text else data


_SHADOW = re.compile(
    r"""attachShadow\(\{mode:\s*['"](?P<mode>open|closed)['"]\}\)(?:\.innerHTML\s*=\s*(?P<q>['"])(?P<html>(?:\\.|(?!(?P=q)).)*)(?P=q))?|"""
    r"""innerHTML\s*=\s*(?P<q2>['"])(?P<html2>(?:\\.|(?!(?P=q2)).)*)(?P=q2)""", re.S)


def _parse_fragment(html: str) -> El:
    p = _P()
    p.feed(html)
    return p.root


def _hidden(el: El) -> bool:
    a = el.attrs
    style = (a.get("style") or "").replace(" ", "").lower()
    cls = el.cls().lower()
    return ("hidden" in a or "display:none" in style or "visibility:hidden" in style or a.get("aria-hidden") == "true"
            or a.get("type") == "hidden" or re.search(r"\bhidden\b|\bd-none\b|\bsr-only\b", cls) is not None and
            "visually" not in cls and False)


def _visible_chain(el: El) -> bool:
    e = el
    while e is not None:
        if _hidden(e):
            return False
        e = e.parent
    return True


def _origin(src: str) -> str:
    try:
        u = urlsplit(src)
        return f"{u.scheme}://{u.netloc}" if u.netloc else ""
    except ValueError:
        return ""


BTN_CLS = re.compile(r"\b(btn|button|cta|pay|proceed|submit|primary|place-order|checkout)\b", re.I)
CHOICE_CLS = re.compile(r"\b(chip|tile|swatch|option|pill|seg|segment|tab|radio|card-select)\b", re.I)
TOTAL_CLS = re.compile(r"(total|payable|grand|amount-due|order-total|bill-total|you-pay)", re.I)
TEXT_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "span", "li", "strong", "b", "em", "small", "td", "th",
             "legend", "caption", "dt", "dd", "summary", "a", "label", "figcaption"}


def parse_html(html: str, url_path: str = "") -> tuple[FormGraph, dict[str, El]]:
    p = _P()
    p.feed(html)
    root = p.root
    # shadow-dom fragments created by scripts: open ones are visible to the observer, closed ones are not
    shadow_roots: list[El] = []
    for code in p.scripts:
        last_mode = "open"
        for m in _SHADOW.finditer(code):
            if m.group("mode"):
                last_mode = m.group("mode")
            mode = last_mode if not m.group("mode") else m.group("mode")
            frag = (m.group("html") or m.group("html2") or "")
            frag = frag.replace('\\"', '"').replace("\\'", "'")
            if mode == "closed" or "<" not in frag:
                continue
            r = _parse_fragment(frag)
            r.shadow = True
            for ch in r.children:
                ch.parent = root
                root.children.append(ch)
                _mark_shadow(ch)
    ids: dict[str, El] = {}

    def index(e: El):
        if e.attrs.get("id"):
            ids[e.attrs["id"]] = e
        for c in e.children:
            index(c)

    index(root)
    labels_for: dict[str, str] = {}

    def collect_labels(e: El):
        if e.tag == "label" and e.attrs.get("for"):
            labels_for[e.attrs["for"]] = e.text_content()
        for c in e.children:
            collect_labels(c)

    collect_labels(root)

    nodes: list[Node] = []
    els: dict[str, El] = {}
    groups: list[Group] = []
    counter = [0]
    last_text = [""]
    legend_stack: list[str] = []

    def nid() -> str:
        counter[0] += 1
        return f"n{counter[0]}"

    def lang_of(e: El) -> str:
        x = e
        while x is not None:
            if x.attrs.get("lang"):
                return x.attrs["lang"]
            x = x.parent
        return p.lang

    def frame_origin_of(e: El) -> str:
        return ""

    def aria_label(e: El) -> str:
        v = e.attrs.get("aria-label", "")
        if not v and e.attrs.get("aria-labelledby"):
            v = " ".join(ids[i].text_content() for i in e.attrs["aria-labelledby"].split() if i in ids)
        return v

    def wrapping_label(e: El) -> str:
        x = e.parent
        while x is not None:
            if x.tag == "label":
                return x.text_content()
            x = x.parent
        return ""

    def mk_attrs(e: El):
        skip = {"type", "name", "id", "placeholder", "autocomplete", "pattern", "maxlength", "inputmode", "readonly",
                "disabled", "aria-label", "title", "checked", "selected", "role", "lang", "value", "style", "for", "href"}
        return tuple((k.replace("-", "_"), v) for k, v in e.attrs.items() if k not in skip and isinstance(v, str))

    def legend_for(e: El) -> str:
        x = e.parent
        while x is not None:
            if x.tag == "fieldset":
                for c in x.children:
                    if c.tag == "legend":
                        return c.text_content()
            if x.attrs.get("role") in ("radiogroup", "group") and x.attrs.get("aria-label"):
                return x.attrs["aria-label"]
            x = x.parent
        return ""

    def walk(e: El):
        tag = e.tag
        role = e.attrs.get("role", "")
        vis = _visible_chain(e)
        if tag in ("script", "style", "head", "noscript", "template", "title", "meta", "link") and not e.shadow:
            return
        is_control = False
        if tag == "input":
            t = (e.attrs.get("type") or "text").lower()
            if t == "hidden":
                return
            if t in ("submit", "button", "image", "reset"):
                n = Node(nid=nid(), kind="button", tag="input", input_type=t, text=e.attrs.get("value", "") or e.attrs.get("alt", ""),
                         aria=aria_label(e), title=e.attrs.get("title", ""), visible=vis, attrs=mk_attrs(e),
                         disabled="disabled" in e.attrs, in_shadow=e.shadow, lang=lang_of(e))
                nodes.append(n); els[n.nid] = e
                last_text[0] = ""
                return
            label = labels_for.get(e.attrs.get("id", ""), "") or wrapping_label(e)
            if t == "radio" or role in ("radio",):
                label = label or ""
                n = Node(nid=nid(), kind="choice", tag="input", input_type="radio", name=e.attrs.get("name", ""),
                         ident=e.attrs.get("id", ""), label=label, aria=aria_label(e), role=role or "radio",
                         checked="checked" in e.attrs, visible=vis, attrs=mk_attrs(e), in_shadow=e.shadow,
                         nearby=(legend_for(e) or (last_text[0] if not label else ""))[-80:], title=e.attrs.get("title", ""),
                         lang=lang_of(e), group_hint=e.attrs.get("name", ""))
                nodes.append(n); els[n.nid] = e
                last_text[0] = ""
                return
            n = Node(
                nid=nid(), kind="file" if t == "file" else "field", tag="input", input_type=t, role=role,
                autocomplete=tuple((e.attrs.get("autocomplete", "") or "").split()), name=e.attrs.get("name", ""),
                ident=e.attrs.get("id", ""), label=label, placeholder=e.attrs.get("placeholder", ""),
                aria=aria_label(e), title=e.attrs.get("title", ""),
                nearby=(last_text[0] if not label else "")[-80:], pattern=e.attrs.get("pattern", ""),
                maxlength=int(e.attrs["maxlength"]) if str(e.attrs.get("maxlength", "")).isdigit() else 0,
                inputmode=e.attrs.get("inputmode", ""), readonly="readonly" in e.attrs, disabled="disabled" in e.attrs,
                visible=vis, in_shadow=e.shadow, checked="checked" in e.attrs, lang=lang_of(e), attrs=mk_attrs(e))
            nodes.append(n); els[n.nid] = e
            last_text[0] = ""
            return
        if tag in ("select", "textarea"):
            label = labels_for.get(e.attrs.get("id", ""), "") or wrapping_label(e)
            opts = tuple(o.text_content() for o in e.children if o.tag == "option") if tag == "select" else ()
            if tag == "select":
                for g in e.children:
                    if g.tag == "optgroup":
                        opts += tuple(o.text_content() for o in g.children if o.tag == "option")
            opts = tuple(o for o in opts if o)
            n = Node(nid=nid(), kind="field", tag=tag, input_type="select" if tag == "select" else "textarea",
                     name=e.attrs.get("name", ""), ident=e.attrs.get("id", ""), label=label,
                     placeholder=e.attrs.get("placeholder", ""), aria=aria_label(e), title=e.attrs.get("title", ""),
                     autocomplete=tuple((e.attrs.get("autocomplete", "") or "").split()), options=opts,
                     nearby=(last_text[0] if not label else "")[-80:], visible=vis, disabled="disabled" in e.attrs,
                     readonly="readonly" in e.attrs, in_shadow=e.shadow, lang=lang_of(e), attrs=mk_attrs(e),
                     maxlength=int(e.attrs["maxlength"]) if str(e.attrs.get("maxlength", "")).isdigit() else 0)
            nodes.append(n); els[n.nid] = e
            last_text[0] = ""
            return
        if tag == "iframe" and e.attrs.get("srcdoc"):
            fr = nid()
            nodes.append(Node(nid=fr, kind="frame", tag="iframe", title=e.attrs.get("title", ""), visible=vis,
                              frame_origin=_origin(e.attrs.get("src", "")) or "https://pay.frame.example"))
            els[fr] = e
            sub = _parse_fragment(e.attrs["srcdoc"])
            before = len(nodes)
            index(sub)
            collect_labels(sub)
            for c in sub.children:
                walk(c)
            for i in range(before, len(nodes)):
                nodes[i] = replace(nodes[i], frame_path=fr, frame_origin=nodes[before - 1].frame_origin)
            return
        if tag == "iframe":
            n = Node(nid=nid(), kind="frame", tag="iframe", title=e.attrs.get("title", ""), name=e.attrs.get("name", ""),
                     frame_origin=_origin(e.attrs.get("src", "")), visible=vis, ident=e.attrs.get("id", ""),
                     attrs=mk_attrs(e))
            nodes.append(n); els[n.nid] = e
            return
        if tag == "pre" and re.search(r"^\s*(window|text|edit|button)\b", e.text, re.M):
            _a11y_lines(e.text, nodes, els, nid)
            return
        has_pressed = "aria-pressed" in e.attrs or "aria-checked" in e.attrs or role in ("radio", "option", "tab", "menuitemradio")
        is_btn = tag == "button" or role == "button" or (tag == "a" and e.attrs.get("href") and
                                                         len(e.text_content(False)) <= 60 and not _has_control(e)) or (
            tag in ("div", "span", "a") and (BTN_CLS.search(e.cls()) or "onclick" in e.attrs)
            and not _has_control(e) and len(e.text_content(False)) <= 60)
        if has_pressed or (tag == "button" and CHOICE_CLS.search(e.cls())):
            label = e.text_content() or e.attrs.get("aria-label", "")
            n = Node(nid=nid(), kind="choice", tag=tag, role=role or "button", text=label, label=label,
                     aria=aria_label(e), title=e.attrs.get("title", ""), visible=vis, in_shadow=e.shadow,
                     checked=e.attrs.get("aria-checked") == "true" or e.attrs.get("aria-pressed") == "true",
                     selected=e.attrs.get("aria-selected") == "true", attrs=mk_attrs(e), lang=lang_of(e),
                     nearby=legend_for(e)[:80], group_hint="")
            nodes.append(n); els[n.nid] = e
            return
        if is_btn:
            n = Node(nid=nid(), kind="button", tag=tag, role=role or ("button" if tag == "button" else ""),
                     text=e.text_content(skip_controls=False) or e.attrs.get("value", ""), aria=aria_label(e),
                     title=e.attrs.get("title", ""), input_type=e.attrs.get("type", "") if tag == "button" else "",
                     visible=vis, disabled="disabled" in e.attrs, in_shadow=e.shadow, attrs=mk_attrs(e),
                     lang=lang_of(e), ident=e.attrs.get("id", ""))
            nodes.append(n); els[n.nid] = e
            last_text[0] = ""
            return
        if tag == "label":
            # wrapping labels with a control are consumed by the control; plain labels remain nearby text
            if any(c.tag in ("input", "select", "textarea") for c in e.children) or e.attrs.get("for"):
                for c in e.children:
                    walk(c)
                if e.attrs.get("for"):
                    last_text[0] = e.text_content()
                return
        own = e.text_content()
        if TOTAL_CLS.search(e.cls() + " " + e.attrs.get("id", "")) and own and not any(
                c.tag in ("input", "select", "textarea", "button") for c in e.children):
            n = Node(nid=nid(), kind="total", tag=tag, text=own[:120], visible=vis, attrs=mk_attrs(e))
            nodes.append(n); els[n.nid] = e
            return
        has_ctrl_desc = _has_control(e)
        if tag in TEXT_TAGS and own and not has_ctrl_desc and len(own) <= 160 and tag != "label":
            if tag == "legend":
                last_text[0] = own
            else:
                last_text[0] = own[:80]
            n = Node(nid=nid(), kind="text", tag=tag, text=own[:160], visible=vis,
                     role="heading" if tag.startswith("h") or role == "heading" else role, lang=lang_of(e), in_shadow=e.shadow)
            nodes.append(n); els[n.nid] = e
            return
        if e.text.strip() and tag in TEXT_TAGS | {"form", "section", "body", "main", "article", "fieldset", "ul", "ol", "nav", "header", "footer"}:
            own_t = re.sub(r"\s+", " ", e.text).strip()
            if own_t:
                last_text[0] = own_t[:80]
                if len(own_t) <= 160:
                    n = Node(nid=nid(), kind="text", tag=tag, text=own_t, visible=vis, lang=lang_of(e))
                    nodes.append(n); els[n.nid] = e
        for c in e.children:
            walk(c)

    walk(root)
    g = FormGraph(url_origin="", url_path=url_path, title=re.sub(r"\s+", " ", p.title).strip(), lang=p.lang,
                  nodes=tuple(nodes), frames=tuple(n.frame_origin for n in nodes if n.kind == "frame" and n.frame_origin),
                  groups=tuple(groups), source="dom")
    return g, els


def _has_control(e: El) -> bool:
    for c in e.children:
        if c.tag in ("input", "select", "textarea", "button") or _has_control(c):
            return True
    return False


def _mark_shadow(e: El):
    e.shadow = True
    for c in e.children:
        _mark_shadow(c)


_A11Y = re.compile(r'^\s*(?P<role>[a-z ]+?)\s+(?:name=)?"(?P<name>[^"]*)"|^\s*(?P<role2>[a-z ]+?)\s+name="(?P<name2>[^"]*)"', re.M)


def _a11y_lines(text: str, nodes, els, nid):
    for line in text.splitlines():
        m = re.match(r'\s*(window|text|edit|button|combo box|check box|radio button|link|list item)\s+(?:name=)?"([^"]*)"', line)
        if not m:
            continue
        role, name = m.group(1), m.group(2)
        if role == "window":
            nodes.append(Node(nid=nid(), kind="text", text=name, role="heading", tag="window"))
        elif role == "text":
            nodes.append(Node(nid=nid(), kind="text", text=name, tag="text"))
        elif role in ("button", "link"):
            nodes.append(Node(nid=nid(), kind="button", role="button", text=name, tag="button"))
        elif role in ("edit", "combo box"):
            nodes.append(Node(nid=nid(), kind="field", role="textbox" if role == "edit" else "combobox",
                              label=name, aria=name, tag="edit" if role == "edit" else "select"))
        elif role == "check box":
            nodes.append(Node(nid=nid(), kind="field", role="checkbox", input_type="checkbox", label=name, aria=name))
        elif role == "radio button":
            nodes.append(Node(nid=nid(), kind="choice", role="radio", input_type="radio", label=name, aria=name))
