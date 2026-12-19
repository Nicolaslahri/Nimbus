"""Shared test helpers: repo path setup, tiny node builders, corpus location."""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from checkout.types import FormGraph, Node  # noqa: E402

CORPUS_CANDIDATES = (
    os.path.join(ROOT, "tests", "fixtures", "checkout"),
    os.path.join(ROOT, "tests", "fixtures", "checkout_corpus"),
    "/mnt/DriveD/Projects/Nimbus-wt/universal-checkout-corpus",
)


def corpus_dir() -> str | None:
    for d in CORPUS_CANDIDATES:
        if os.path.isdir(os.path.join(d, "1")) and os.path.isdir(os.path.join(d, "5")):
            return d
    return None


def field(nid: str, **kw) -> Node:
    kw.setdefault("tag", "input")
    kw.setdefault("input_type", "text")
    return Node(nid=nid, kind="field", **kw)


def button(nid: str, text: str, **kw) -> Node:
    kw.setdefault("tag", "button")
    return Node(nid=nid, kind="button", text=text, **kw)


def text(nid: str, t: str, **kw) -> Node:
    return Node(nid=nid, kind="text", text=t, **kw)


def choice(nid: str, label: str, **kw) -> Node:
    kw.setdefault("role", "radio")
    kw.setdefault("input_type", "radio")
    return Node(nid=nid, kind="choice", label=label, **kw)


def graph(*nodes: Node, **kw) -> FormGraph:
    return FormGraph(nodes=tuple(nodes), **kw)
