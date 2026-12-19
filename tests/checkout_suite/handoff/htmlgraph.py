"""Test helper: turn a corpus fixture (static HTML) into a FormGraph, the way the extension observer would.

Deliberately naive and stdlib-only. It lives in the handoff test folder so this part does not depend on the
extension-graph or corpus-normaliser parts. It never captures values.
"""
from __future__ import annotations

import json
import os
import re
from html.parser import HTMLParser
from typing import Optional

from checkout.types import FormGraph, Node

HERE = os.path.dirname(__file__)
CORPUS = os.path.abspath(os.path.join(HERE, "..", "..", "fixtures", "checkout"))

TEXT_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th", "span", "div", "label", "legend",
             "strong", "b", "small", "summary", "em", "section", "dt", "dd", "caption", "title", "body", "html"}
VOID = {"input", "img", "br", "hr", "meta", "link", "source", "area", "base", "col", "embed", "param", "track", "wbr"}


def _with(n: Node, **kw) -> Node:
    import dataclasses
    return dataclasses.replace(n, **kw)


def _origin(src: str) -> str:
    m = re.match(r"(https?://[^/?#]+)", src or "")
    return m.group(1).lower() if m else ""


class _P(HTMLParser):
    def __init__(self, page_origin: str) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[Node] = []
        self.frames: list[str] = []
        self.stack: list[list] = []  # [tag, own_text_parts, attrs]
        self.n = 0
        self.page_origin = page_origin
        self.labels_for: dict[str, str] = {}
        self.label_stack: list[str] = []
        self.last_text = ""
        self.hidden_depth = 0
        self.title = ""
        self.pending: list[dict] = []  # input nodes awaiting label resolution
        self.extra: list[Node] = []
        self.in_script = False

    def _nid(self, tag: str) -> str:
        self.n += 1
        return f"{tag}-{self.n}"

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        style = a.get("style", "").replace(" ", "").lower()
        hid = ("hidden" in a) or "display:none" in style or "visibility:hidden" in style or a.get("type") == "hidden" \
            or a.get("aria-hidden") == "true" and tag != "div"
        if tag not in VOID:
            self.stack.append([tag, [], a, hid])
        if hid and tag not in VOID:
            self.hidden_depth += 1
        vis = not (hid or self.hidden_depth > (1 if hid and tag not in VOID else 0))
        if tag == "input":
            t = (a.get("type") or "text").lower()
            kind = "field"
            if t in ("checkbox", "radio"):
                kind = "choice"
            elif t in ("submit", "button", "image", "reset"):
                kind = "button"
            elif t == "file":
                kind = "file"
            self._add_input(a, t, kind, vis)
        elif tag == "textarea":
            self._add_input(a, "textarea", "field", vis)
        elif tag == "select":
            self._add_input(a, "select", "field", vis)
        elif tag == "iframe":
            src = a.get("src", "")
            o = _origin(src)
            if o:
                self.frames.append(o)
            self.nodes.append(Node(nid=self._nid("iframe"), kind="frame", tag="iframe", title=a.get("title", ""),
                                   frame_origin=o, visible=vis, attrs=tuple((k, v) for k, v in a.items()
                                                                            if k in ("src", "class", "id", "name")),
                                   ident=a.get("id", ""), name=a.get("name", "")))
        elif tag in ("canvas", "img", "svg"):
            self.nodes.append(Node(nid=self._nid(tag), kind="text", tag=tag, role=a.get("role", ""),
                                   aria=a.get("aria-label", ""), title=a.get("title", ""), ident=a.get("id", ""),
                                   name=a.get("name", ""), visible=vis, text=a.get("alt", ""),
                                   attrs=tuple((k, v) for k, v in a.items() if k in ("alt", "class", "src"))))
        elif tag == "label":
            self.label_stack.append(a.get("for", ""))
        if a.get("srcdoc"):
            sub = _P(self.page_origin)
            sub.feed(a["srcdoc"])
            sub.close()
            for n in sub.finish():
                self.extra.append(_with(n, frame_origin=self.page_origin, nid="sd" + n.nid))
        if a.get("data-nimbus-shadow"):
            pass

    def _add_input(self, a, t, kind, vis):
        nid = self._nid("in")
        try:
            ml = int(a.get("maxlength", "0") or 0)
        except ValueError:
            ml = 0
        node = dict(nid=nid, kind=kind, tag="input" if t not in ("textarea", "select") else t, input_type=t,
                    autocomplete=tuple(a.get("autocomplete", "").split()), name=a.get("name", ""),
                    ident=a.get("id", ""), placeholder=a.get("placeholder", ""), aria=a.get("aria-label", ""),
                    title=a.get("title", ""), pattern=a.get("pattern", ""), maxlength=ml,
                    inputmode=a.get("inputmode", ""), readonly="readonly" in a, disabled="disabled" in a,
                    visible=vis, nearby=self.last_text[-80:], text=a.get("value", "") if kind == "button" else "",
                    role=a.get("role", ""), checked="checked" in a,
                    attrs=tuple((k, v) for k, v in a.items() if k in ("formcontrolname", "data-testid", "data-field",
                                                                     "class", "required", "aria-required", "accept")))
        if self.label_stack:
            node["_wrap"] = len(self.label_stack)
        self.pending.append(node)

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == "script":
            for m in re.finditer(r"""innerHTML\s*=\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""", data):
                raw = m.group(1) if m.group(1) is not None else m.group(2)
                try:
                    html = json.loads('"' + raw + '"') if m.group(1) is not None else \
                        json.loads('"' + raw.replace("\\'", "'").replace('"', '\\"') + '"')
                except ValueError:
                    continue
                sub = _P(self.page_origin)
                sub.feed(html)
                sub.close()
                for n in sub.finish():
                    self.extra.append(_with(n, in_shadow=True, nid="sh" + n.nid))
            return
        if not data.strip():
            return
        t = " ".join(data.split())
        if self.stack and self.stack[-1][0] in ("script", "style"):
            return
        self.last_text = (self.last_text + " " + t)[-200:]
        if self.stack:
            self.stack[-1][1].append(t)

    def handle_endtag(self, tag):
        if tag == "label" and self.label_stack:
            self.label_stack.pop()
        if tag in VOID:
            return
        while self.stack:
            top = self.stack.pop()
            if top[3]:
                self.hidden_depth -= 1
            if top[0] == tag:
                break
        else:
            return
        txt = " ".join(top[1]).strip()
        a = top[2]
        vis = not (top[3] or self.hidden_depth > 0)
        if tag in ("button", "a") or a.get("role") == "button":
            if tag == "a" and not a.get("href") and a.get("role") != "button":
                pass
            self.nodes.append(Node(nid=self._nid("btn"), kind="button", tag=tag, role=a.get("role", ""),
                                   text=txt, aria=a.get("aria-label", ""), title=a.get("title", ""),
                                   ident=a.get("id", ""), name=a.get("name", ""), visible=vis,
                                   attrs=tuple((k, v) for k, v in a.items() if k in ("class", "data-testid"))))
        elif tag == "label":
            if a.get("for"):
                self.labels_for[a["for"]] = txt
            if txt:
                self.nodes.append(Node(nid=self._nid("txt"), kind="text", tag=tag, text=txt, visible=vis))
            wrap = [p for p in self.pending if p.get("_wrap") and "label" not in p]
            for p in wrap:
                p["label"] = txt
        elif tag == "title":
            self.title = txt
        elif tag in TEXT_TAGS and txt and tag not in ("html", "body", "title"):
            self.nodes.append(Node(nid=self._nid("txt"), kind="text", tag=tag, text=txt, visible=vis))
        if tag in TEXT_TAGS and txt:
            self.last_text = txt

    def finish(self) -> list[Node]:
        out = []
        for p in self.pending:
            p = dict(p)
            p.pop("_wrap", None)
            if not p.get("label") and p["ident"] in self.labels_for:
                p["label"] = self.labels_for[p["ident"]]
            p.setdefault("label", "")
            out.append(Node(**p))
        return list(self.nodes) + out + self.extra


def html_to_graph(html: str, page_origin: str = "https://shop.example", path: str = "/") -> FormGraph:
    p = _P(page_origin)
    p.feed(html)
    p.close()
    nodes = tuple(p.finish())
    return FormGraph(url_origin=page_origin, url_path=path, title=p.title, nodes=nodes,
                     frames=tuple(dict.fromkeys(p.frames)), source="dom")


def load_fixture(json_path: str) -> tuple[dict, Optional[str]]:
    with open(json_path, encoding="utf-8") as f:
        meta = json.load(f)
    html_path = os.path.splitext(json_path)[0] + ".html"
    html = None
    if os.path.exists(html_path):
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
    return meta, html


def iter_fixtures():
    for root, _dirs, files in os.walk(CORPUS):
        for fn in sorted(files):
            if fn.endswith(".json") and fn.lower() not in ("index.json",):
                jp = os.path.join(root, fn)
                try:
                    meta, html = load_fixture(jp)
                except (ValueError, OSError):
                    continue
                if html and isinstance(meta, dict):
                    yield os.path.relpath(jp, CORPUS), meta, html
