"""Shared helpers for the handoff / wallet / desktop / metrics tests."""
from __future__ import annotations

import base64
import codecs
import hashlib
import json
import os
import sys
import urllib.parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from checkout.types import FormGraph, Node  # noqa: E402


def N(nid="n", kind="text", **kw) -> Node:
    return Node(nid=nid, kind=kind, **kw)


def txt(nid, text, **kw) -> Node:
    return Node(nid=nid, kind="text", tag="p", text=text, **kw)


def btn(nid, text, **kw) -> Node:
    return Node(nid=nid, kind="button", tag="button", text=text, **kw)


def fld(nid, **kw) -> Node:
    kw.setdefault("input_type", "text")
    kw.setdefault("tag", "input")
    return Node(nid=nid, kind="field", **kw)


def G(*nodes, origin="https://shop.example", path="/", title="", frames=()) -> FormGraph:
    return FormGraph(url_origin=origin, url_path=path, title=title, nodes=tuple(nodes), frames=tuple(frames))


class FakeClock:
    def __init__(self, t=0.0):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def __call__(self):
        return self.t


def canary_variants(s: str) -> set[str]:
    """Raw and the usual encodings of a secret, so a leak can't hide behind base64 / hex / url-encoding."""
    out = {s, s.lower(), s.upper(), s[::-1]}
    b = s.encode()
    for pad in range(3):
        bb = (b"\x00" * pad) + b
        enc = base64.b64encode(bb).decode()
        out.add(enc.strip("="))
    out.add(base64.b64encode(b).decode())
    out.add(base64.urlsafe_b64encode(b).decode())
    out.add(base64.b32encode(b).decode().strip("="))
    out.add(b.hex())
    out.add(b.hex().upper())
    out.add(urllib.parse.quote(s, safe=""))
    out.add(urllib.parse.quote_plus(s))
    out.add(json.dumps(s))
    out.add(codecs.encode(s, "rot13"))
    out.add(s.encode("utf-16-le").hex())
    out.add(hashlib.sha256(b).hexdigest())
    out.add(hashlib.md5(b).hexdigest())
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 12:  # card-like: spaced and dashed groupings
        out.add(" ".join(digits[i:i + 4] for i in range(0, len(digits), 4)))
        out.add("-".join(digits[i:i + 4] for i in range(0, len(digits), 4)))
    return {v for v in out if len(v) >= 4}
