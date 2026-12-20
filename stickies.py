"""Sticky notes: the data, the words that drive them, and the card they show.

Notes live in one JSON file in the Nimbus config folder (%APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus
elsewhere), written atomically with owner-only permissions. A note has a colour, optional title and text, a checklist
and a pinned flag. The card is a small widget spec that the bar draws with the shared ResultCard.qml:

    {"type": "sticky", "widget": {"kind": "sticky", "version": 1}, "id": "sticky", "pinned": bool,
     "palette": {name: "#rrggbb"}, "notes": [note, ...], "focus": note id | "", "confirm": note id | ""}

Nothing here talks to the OS beyond files, so it behaves the same on Linux, Windows and macOS.
Deleting a note is a two step: the voice command or the bin button only asks (card["confirm"]), and the note goes
only when the card sends delete with confirm=True.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid

HOME = os.path.expanduser("~")
if sys.platform.startswith("win"):
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
PATH = os.path.join(CONFIG_DIR, "stickies.json")

PALETTE = {"yellow": "#ffe27a", "orange": "#ffb86b", "pink": "#ff9ec4", "purple": "#c4a4ff",
           "blue": "#8fd0ff", "green": "#9fe5b0", "grey": "#d3d8e6"}
ALIASES = {"red": "pink", "rose": "pink", "violet": "purple", "lilac": "purple", "cyan": "blue", "teal": "blue",
           "lime": "green", "white": "grey", "gray": "grey", "silver": "grey", "gold": "yellow", "peach": "orange"}
COLOR_RX = "|".join(sorted([*PALETTE, *ALIASES], key=len, reverse=True))
MAX_NOTES, MAX_ITEMS, MAX_TEXT, MAX_ITEM, MAX_TITLE, CARD_NOTES = 60, 100, 4000, 300, 60, 12

_lock = threading.RLock()


def colour(word: str | None, default: str = "yellow") -> str:
    w = (word or "").strip().lower()
    w = ALIASES.get(w, w)
    return w if w in PALETTE else default


# ================================================================ storage

def _clean_item(i) -> dict | None:
    if isinstance(i, str):
        i = {"t": i}
    if not isinstance(i, dict):
        return None
    t = str(i.get("t", "")).strip()[:MAX_ITEM]
    return {"t": t, "done": bool(i.get("done"))} if t else None


def _pos(p) -> dict | None:
    try:
        return {"x": int(p["x"]), "y": int(p["y"])} if isinstance(p, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def _clean_note(n) -> dict | None:
    if not isinstance(n, dict):
        return None
    items = [x for x in (_clean_item(i) for i in (n.get("items") or [])) if x][:MAX_ITEMS]
    now = time.time()
    return {"id": str(n.get("id") or uuid.uuid4().hex[:8]), "title": str(n.get("title", "")).strip()[:MAX_TITLE],
            "text": str(n.get("text", ""))[:MAX_TEXT], "color": colour(n.get("color")), "pinned": bool(n.get("pinned")),
            "items": items, "pos": _pos(n.get("pos")), "created": float(n.get("created") or now), "updated": float(n.get("updated") or now)}


def load() -> list[dict]:
    with _lock:
        try:
            with open(PATH, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            try:  # unreadable: keep the bad file for the user and start clean instead of crashing every command
                os.replace(PATH, PATH + ".bad")
            except OSError:
                pass
            return []
        raw = data.get("notes") if isinstance(data, dict) else data
        return [n for n in (_clean_note(x) for x in (raw or [])) if n][:MAX_NOTES]


def save(notes: list[dict]) -> None:
    with _lock:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        tmp = f"{PATH}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "notes": notes}, f, ensure_ascii=False, indent=1)
        try:
            os.chmod(tmp, 0o600)  # no effect on Windows, where the profile folder is already private
        except OSError:
            pass
        os.replace(tmp, PATH)


def ordered(notes: list[dict]) -> list[dict]:
    return sorted(notes, key=lambda n: (not n["pinned"], -n["updated"]))


def find(notes: list[dict], nid: str | None = None, name: str = "", color: str = "") -> dict | None:
    """The note an id, a title word or a colour points at; with nothing to go on, the most recent one."""
    if nid:
        return next((n for n in notes if n["id"] == nid), None)
    pool = ordered(notes)
    if color:
        return next((n for n in pool if n["color"] == color), None)
    if name:
        w = name.strip().lower()
        for n in pool:
            if w in n["title"].lower() or w in n["text"].lower() or any(w in i["t"].lower() for i in n["items"]):
                return n
        return None
    return pool[0] if pool else None


# ================================================================ operations

def split_items(text: str) -> list[str]:
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s*;\s*|\n+", text.strip())
    parts = [p.strip(" .") for p in parts if p.strip(" .")]
    if len(parts) > 1:  # "milk, eggs and bread": the last "and" is a separator too
        last = re.split(r"\s+and\s+", parts[-1])
        parts = parts[:-1] + [x for x in last if x]
    return parts


def _touch(n: dict) -> None:
    n["updated"] = time.time()


def create(text: str = "", color: str = "yellow", title: str = "", items: list[str] | None = None,
           pinned: bool = False) -> dict:
    with _lock:
        notes = load()
        if len(notes) >= MAX_NOTES:
            raise ValueError("That's a lot of stickies. Delete one first.")
        n = _clean_note({"text": text, "color": color, "title": title, "items": items or [], "pinned": pinned})
        notes.append(n)
        save(notes)
        return n


def add_item(text: str, nid: str | None = None, name: str = "", color: str = "") -> dict:
    """Append checklist items (comma separated) to a sticky; makes one if none fits."""
    added = split_items(text) or ([text.strip()] if text.strip() else [])
    if not added:
        raise ValueError("Add what?")
    with _lock:
        notes = load()
        n = find(notes, nid, name, color)
        if n is None:
            n = _clean_note({"title": name, "color": color or "yellow"})
            notes.append(n)
        room = MAX_ITEMS - len(n["items"])
        n["items"] += [{"t": t[:MAX_ITEM], "done": False} for t in added[:max(room, 0)]]
        _touch(n)
        save(notes)
        return n


def update(nid: str, **kw) -> dict:
    """Edit a note: text, title, color, pinned, or one checklist entry (item=index with t= and/or done=)."""
    with _lock:
        notes = load()
        n = find(notes, nid)
        if n is None:
            raise ValueError("That sticky is gone")
        if "text" in kw:
            n["text"] = str(kw["text"])[:MAX_TEXT]
        if "title" in kw:
            n["title"] = str(kw["title"]).strip()[:MAX_TITLE]
        if "color" in kw:
            n["color"] = colour(kw["color"], n["color"])
        if "pinned" in kw:
            n["pinned"] = bool(kw["pinned"])
        if "pos" in kw:
            n["pos"] = _pos(kw["pos"])
        if kw.get("new_item"):
            n["items"] += [{"t": str(kw["new_item"]).strip()[:MAX_ITEM], "done": False}][:max(MAX_ITEMS - len(n["items"]), 0)]
        if "item" in kw:
            i = int(kw["item"])
            if not 0 <= i < len(n["items"]):
                raise ValueError("No such item")
            if "t" in kw:
                t = str(kw["t"]).strip()[:MAX_ITEM]
                if t:
                    n["items"][i]["t"] = t
                else:
                    del n["items"][i]
                    i = -1
            if "done" in kw and i >= 0:
                n["items"][i]["done"] = bool(kw["done"])
            if kw.get("remove") and i >= 0:
                del n["items"][i]
        if kw.get("clear_done"):
            n["items"] = [i for i in n["items"] if not i["done"]]
        _touch(n)
        save(notes)
        return n


def check_off(text: str, name: str = "", color: str = "", done: bool = True) -> tuple[dict, str]:
    """Tick the checklist item that best matches `text`; returns (note, item text)."""
    w = text.strip().lower()
    with _lock:
        notes = load()
        pools = [find(notes, None, name, color)] if (name or color) else ordered(notes)
        for n in pools:
            if n is None:
                continue
            for i in n["items"]:
                if w and (w in i["t"].lower() or i["t"].lower() in w):
                    i["done"] = done
                    _touch(n)
                    save(notes)
                    return n, i["t"]
    raise ValueError(f"I didn't find '{text}' on your stickies")


def delete(nid: str, confirm: bool = False) -> bool:
    """Only ever deletes with confirm=True (the card's yes button)."""
    if not confirm:
        return False
    with _lock:
        notes = load()
        keep = [n for n in notes if n["id"] != nid]
        if len(keep) == len(notes):
            return False
        save(keep)
        return True


# ================================================================ the card

def card(focus: str = "", confirm: str = "", notes: list[dict] | None = None) -> dict:
    allnotes = ordered(load() if notes is None else notes)
    shown = allnotes[:CARD_NOTES]
    if focus and not any(n["id"] == focus for n in shown):
        f = next((n for n in allnotes if n["id"] == focus), None)
        if f:
            shown = [f] + shown[:CARD_NOTES - 1]
    return {"type": "sticky", "widget": {"kind": "sticky", "version": 1}, "id": "sticky",
            "pinned": any(n["pinned"] for n in allnotes), "palette": PALETTE, "focus": focus, "confirm": confirm,
            "total": len(allnotes), "notes": [{k: n[k] for k in ("id", "title", "text", "color", "pinned", "items")}
                                              for n in shown]}


def pinned_card() -> dict | None:
    """The card to put back on screen when Nimbus starts, if anything is pinned."""
    notes = load()
    pins = [n for n in notes if n["pinned"]]
    return card(notes=pins) if pins else None


# ================================================================ the words

NOTE = r"(?:sticky(?:\s+notes?)?|sticky-notes?|stickies|post-?its?(?:\s+notes?)?)"
SEL = rf"(?:(?:my|the|this|that|a|an)\s+)?(?:(?P<c>{COLOR_RX})\s+|(?P<n>[a-z][a-z' -]*?)\s+)?{NOTE}(?:\s+(?:list|note))?"
RULES: list[tuple[re.Pattern, str]] = []


def _r(pattern: str, kind: str) -> None:
    RULES.append((re.compile(pattern, re.I), kind))


_r(rf"^(?:(?:make|create|add|new|write|start|stick|put up|pin up)\s+(?:me\s+)?(?:a|an|another|one|new)?\s*(?:new\s+)?|(?:a|new)\s+)"
   rf"(?:(?P<c>{COLOR_RX})\s+)?(?P<list>check-?list\s+|to-?do(?:\s+list)?\s+|shopping\s+list\s+)?{NOTE}"
   rf"(?:\s+(?:in|with)\s+(?:a\s+)?(?P<c2>{COLOR_RX})(?:\s+colou?r)?)?"
   rf"(?:\s+(?:called|named|titled)\s+(?P<title>[a-z0-9' -]+?)(?=\s+(?:that|saying|with|:)|\s*$|\s*[:,-]))?"
   rf"\s*(?:(?:that\s+)?(?:says|saying|reads|about|for|with|to)\s+|[:,-]\s*|\s+)?(?P<text>.*)$", "create")
_r(rf"^(?:{NOTE})\s*[:,-]\s*(?P<text>.+)$", "create")
_r(rf"^(?:add|put|append|stick)\s+(?P<text>.+?)\s+(?:to|on|onto|in|into)\s+{SEL}$", "add")
_r(rf"^(?:check off|tick off|cross off|cross out|complete)\s+(?P<text>.+?)\s+(?:on|in|from|off)\s+{SEL}$", "done")
_r(rf"^mark\s+(?P<text>.+?)\s+(?:as\s+)?(?P<un>un)?(?:done|complete[d]?|finished)\s+(?:on|in|from)\s+{SEL}$", "done")
_r(rf"^(?P<pin>pin|unpin)\s+{SEL}$", "pin")
_r(rf"^(?:delete|remove|trash|throw away|get rid of|bin)\s+{SEL}$", "delete")
_r(rf"^(?:make|turn|change|colou?r|paint)\s+{SEL}\s+(?:to\s+|into\s+)?(?P<c3>{COLOR_RX})$", "color")
_r(rf"^(?:(?:show|open|read|see|list|what(?:'s| is| are) on)\s+(?:me\s+)?(?:all\s+)?(?:my|the)\s+|my\s+){NOTE}$"
   rf"|^(?:show|open)\s+{NOTE}$|^{NOTE}$", "show")


def match(text: str) -> dict | None:
    """Words to a sticky command, or None. Text is already stripped of 'hey nimbus' and 'please'."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    for rx, kind in RULES:
        m = rx.match(t)
        if not m:
            continue
        g = m.groupdict()
        c = colour(g.get("c3") or g.get("c") or g.get("c2"), "") if (g.get("c3") or g.get("c") or g.get("c2")) else ""
        name = (g.get("n") or "").strip()
        if name.lower() in ("my", "the", "this", "that", "a", "an", "new", "another"):
            name = ""
        if kind == "create":
            body = (g.get("text") or "").strip()
            if g.get("list") or re.match(r"^(?:check-?list|to-?do)\b", t, re.I):
                return {"do": "sticky", "op": "create", "color": c, "title": (g.get("title") or "").strip(),
                        "items": split_items(body), "text": ""}
            return {"do": "sticky", "op": "create", "color": c, "title": (g.get("title") or "").strip(),
                    "items": [], "text": body}
        if kind == "add":
            return {"do": "sticky", "op": "add", "text": g["text"].strip(), "name": name, "color": c}
        if kind == "done":
            return {"do": "sticky", "op": "done", "text": g["text"].strip(), "name": name, "color": c,
                    "done": not g.get("un")}
        if kind == "pin":
            return {"do": "sticky", "op": "pin", "pinned": g["pin"].lower() == "pin", "name": name, "color": c}
        if kind == "delete":
            return {"do": "sticky", "op": "delete", "name": name, "color": c}
        if kind == "color":
            return {"do": "sticky", "op": "color", "name": name, "new_color": colour(g.get("c3")), "color": ""}
        return {"do": "sticky", "op": "show"}
    return None


def _preview(n: dict) -> str:
    return n["title"] or n["text"].split("\n")[0][:40] or (n["items"][0]["t"] if n["items"] else "blank sticky")


def run(a: dict) -> dict:
    """Do a sticky command; returns {"say": ..., "card": ...} like the other quick commands."""
    op = a.get("op", "show")
    if op == "create":
        n = create(a.get("text", ""), a.get("color") or "yellow", a.get("title", ""), a.get("items") or [])
        what = _preview(n)
        say = f"Sticky added: {what}" if what != "blank sticky" else "New sticky, type in it"
        return {"say": say, "card": card(focus=n["id"])}
    if op == "add":
        n = add_item(a["text"], None, a.get("name", ""), a.get("color", ""))
        return {"say": f"Added to your sticky", "card": card(focus=n["id"])}
    if op == "done":
        n, item = check_off(a["text"], a.get("name", ""), a.get("color", ""), a.get("done", True))
        return {"say": ("Checked off " if a.get("done", True) else "Unchecked ") + item, "card": card(focus=n["id"])}
    if op in ("pin", "color", "delete"):
        n = find(load(), None, a.get("name", ""), a.get("color", ""))
        if n is None:
            raise ValueError("No sticky like that")
        if op == "delete":  # never deletes by voice: the card asks, the user taps yes
            return {"say": "Tap yes to delete that sticky", "card": card(focus=n["id"], confirm=n["id"])}
        if op == "pin":
            update(n["id"], pinned=a["pinned"])
            return {"say": "Pinned" if a["pinned"] else "Unpinned", "card": card(focus=n["id"])}
        update(n["id"], color=a["new_color"])
        return {"say": f"Made it {a['new_color']}", "card": card(focus=n["id"])}
    notes = load()
    if not notes:
        return {"say": "No stickies yet. Say make a sticky note.", "card": card()}
    return {"say": f"You have {len(notes)} sticky note" + ("" if len(notes) == 1 else "s"), "card": card()}


def action(arg, emit) -> None:
    """A button or an edit on the card. arg is {"op": ..., "id": ..., ...}; the card is sent back refreshed."""
    if not isinstance(arg, dict):
        return
    op, nid = str(arg.get("op", "")), str(arg.get("id", ""))
    focus = nid
    confirm = ""
    try:
        if op == "new":
            focus = create("", colour(arg.get("color")))["id"]
        elif op == "text":
            update(nid, text=arg.get("text", ""))
        elif op == "title":
            update(nid, title=arg.get("title", ""))
        elif op == "color":
            update(nid, color=arg.get("color"))
        elif op == "pin":
            update(nid, pinned=bool(arg.get("pinned")))
        elif op == "toggle":
            update(nid, item=int(arg["item"]), done=bool(arg.get("done")))
        elif op == "item":
            update(nid, item=int(arg["item"]), t=arg.get("text", ""))
        elif op == "add_item":
            if str(arg.get("text", "")).strip():
                update(nid, new_item=arg["text"])
        elif op == "remove_item":
            update(nid, item=int(arg["item"]), remove=True)
        elif op == "clear_done":
            update(nid, clear_done=True)
        elif op == "ask_delete":
            confirm = nid
        elif op == "delete":
            delete(nid, confirm=bool(arg.get("confirm")))
            focus = ""
        elif op != "show":
            return
    except (ValueError, KeyError, TypeError) as e:
        emit("say", str(e))
        return
    emit("card", card(focus=focus, confirm=confirm))


def ui_command(o: dict, emit) -> None:
    """Settings > Widgets > sticky notes. {"cmd":"sticky","op":...,"id":...}; answers with a "stickies" event (the notes), never a card.
    ops: list | new{color} | text{text} | title{title} | tint{color} | pin{pinned} | item{index,done} | add_item{text} | move{pos:{x,y}} | delete."""
    op, nid = str(o.get("op", "list")), str(o.get("id", ""))
    try:
        if op == "new":
            create("", colour(o.get("color")))
        elif op == "text":
            update(nid, text=o.get("text", ""))
        elif op == "title":
            update(nid, title=o.get("title", ""))
        elif op == "tint":
            update(nid, color=o.get("color"))
        elif op == "pin":
            update(nid, pinned=bool(o.get("pinned")))
        elif op == "item":
            update(nid, item=int(o["index"]), done=bool(o.get("done")))
        elif op == "add_item":
            if str(o.get("text", "")).strip():
                update(nid, new_item=o["text"])
        elif op == "move":
            update(nid, pos=o.get("pos"))
        elif op == "delete":
            delete(nid, confirm=True)
    except (ValueError, KeyError, TypeError) as e:
        emit("widget_error", {"id": "", "error": str(e)})
    emit("stickies", {"notes": [{k: n.get(k) for k in ("id", "title", "text", "color", "pinned", "items", "pos")} for n in ordered(load())]})
