"""Saving the bar's settings.json without losing keys it does not know about (winfix-r6).

The bar's QML sends the keys it owns; other parts of Nimbus keep their own in the same file (the drive mode and its
consent, for one). A save therefore merges into what is on disk: new values win, every other key stays. The write
goes through a temporary file and an atomic replace, so a crash cannot leave a half-written file. A file that is
unreadable or not an object is kept aside as settings.json.bad instead of being overwritten with less.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def merge_settings(old: object, new: object) -> dict:
    """`new` laid over `old`: keys only in `old` survive; nested objects are merged the same way."""
    out = dict(old) if isinstance(old, dict) else {}
    if not isinstance(new, dict):
        return out
    for k, v in new.items():
        out[k] = merge_settings(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def save_settings(path: Path, text: str) -> bool:
    """Merge the JSON object in `text` into the file at `path`. Returns False when `text` is not a JSON object."""
    try:
        new = json.loads(text)
    except ValueError:
        return False
    if not isinstance(new, dict):
        return False
    path = Path(path)
    old: dict = {}
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raw = ""
    if raw.strip():
        try:
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                raise ValueError("not an object")
            old = loaded
        except ValueError:
            try:
                os.replace(path, path.with_name(path.name + ".bad"))
            except OSError:
                pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(merge_settings(old, new), ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return True
