"""Voice commands for cloud files and "send this file to my phone". quick.py maps the words to these."""
from __future__ import annotations

import os
import re

import cloudfiles
import phonesend

PROVIDER_WORDS = r"google\s?drive|g\s?drive|one\s?drive|drop\s?box|(?:the\s+)?cloud|drive"
CONFIRMED = object()  # a.get("confirmed") is CONFIRMED only when Nimbus itself built the follow-up after the user's yes: JSON from a model cannot hold it
THIS = re.compile(r"^(?:this|that|it|the|this one|that one)(?:\s+(?:file|document|doc|pdf|one))?$", re.I)
LAST_DL = re.compile(r"^(?:my\s+|the\s+)?(?:last|latest|newest|most recent)\s+(?:download(?:ed)?(?:\s+file)?|file i downloaded)$"
                     r"|^(?:the\s+)?file i (?:just\s+)?downloaded$", re.I)


def cloud_find(a: dict, open_path) -> dict:
    """a: {"name": ..., "where": "dropbox"|...|""}. Opens the best hit, shows the rest."""
    prov = cloudfiles.provider_of(a.get("where", ""))
    try:
        hits = cloudfiles.find(a["name"], prov)
    except cloudfiles.NotSetUp:
        label = cloudfiles.NAMES.get(prov or "", "Cloud files")
        return {"say": f"{label} isn't connected on this PC",
                "card": {"type": "info", "icon": "cloud_off", "title": f"{label} isn't connected", "text": cloudfiles.SETUP_TEXT}}
    label = cloudfiles.NAMES.get(prov or "", "your cloud files")
    if not hits:
        return {"say": f"Nothing called {a['name']} in {label}",
                "card": {"type": "info", "icon": "cloud_off", "title": f"No match in {label}", "text": a["name"]}}
    top = hits[0]
    open_path(cloudfiles.target_of(top))
    items = [f"{h['name']} · {cloudfiles.NAMES[h['provider']]}" for h in hits[:6]]
    return {"say": f"Opened {top['name']} from {cloudfiles.NAMES[top['provider']]}" + (f", and {len(hits) - 1} more match" + ("es" if len(hits) > 2 else "") if len(hits) > 1 else ""),
            "card": {"type": "notes", "title": f"{label}: {a['name']}", "items": items, "icon": "cloud"}}


def clipboard_path(text: str) -> str:
    t = (text or "").strip().splitlines()[0].strip().strip('"') if (text or "").strip() else ""
    if t.startswith("file://"):
        from urllib.parse import unquote, urlparse
        u = urlparse(t)
        t = unquote(u.path)
        if re.match(r"^/[A-Za-z]:/", t):  # file:///C:/x
            t = t[1:]
    return os.path.expanduser(t) if t and os.path.isfile(os.path.expanduser(t)) else ""


def resolve_target(name: str, *, clipboard, last_download, local_hits) -> str:
    """Which file does the user mean? clipboard / last_download / local_hits are supplied by quick.py (they differ
    per OS). Returns a path or raises RuntimeError."""
    name = name.strip().strip('"')
    if os.path.isfile(os.path.expanduser(name)):
        return os.path.expanduser(name)
    if THIS.match(name):
        p = clipboard_path(clipboard())
        if p:
            return p
        raise RuntimeError("Copy the file (or its path) first, or tell me its name")
    if LAST_DL.match(name):
        return last_download()
    name = re.sub(r"^(?:the\s+|my\s+)?(?:file|document|doc|pdf)\s+(?:called\s+|named\s+)?", "", name, flags=re.I)
    hits = [h for h in local_hits(name) if os.path.isfile(h)]
    if not hits:
        try:
            hits = [h["path"] for h in cloudfiles.search_local(name) if h.get("path")]
        except OSError:
            hits = []
    if not hits:
        raise RuntimeError(f"no file called {name}")
    return hits[0]


def send_phone(a: dict, *, resolve) -> dict:
    """Step one builds a question (the caller raises NeedInfo). Step two (a['confirmed'] is CONFIRMED) sends.
    Returns {"ask": question, "then": args} for step one, or a normal result dict."""
    try:
        path = a.get("path") or resolve(a["target"])
        method = phonesend.pick(a.get("via") or phonesend.method_of(a.get("how", "")))
    except phonesend.NotSetUp as e:
        return {"say": str(e).split(". ")[0] + ".", "card": {"type": "info", "icon": "phonelink_off",
                                                              "title": "Can't reach your phone yet", "text": str(e)}}
    path = os.path.abspath(path)  # never a bare relative name that a sender could read as an option
    name = os.path.basename(path)
    if a.get("confirmed") is not CONFIRMED:
        size = phonesend.human_size(phonesend.check_file(path))
        folder = os.path.dirname(path).replace(os.path.expanduser("~"), "~")
        return {"ask": f"Send {name} ({size}, from {folder}) to your phone with {phonesend.LABELS[method]}? Say yes to send.",
                "then": {"do": "send_phone", "path": path, "via": method, "confirmed": CONFIRMED}}
    msg = phonesend.send(path, method)
    return {"say": msg, "card": {"type": "info", "icon": "send_to_mobile", "title": name, "text": msg}}
