"""Change journal: a record of what Nimbus changed, with a way back.

Skills call record(action, undo_info) right after (or just before) they change something. Each entry says what was
done and carries what is needed to reverse it. Entries are grouped by task, shown as a card with one-click revert,
and can be undone by voice ("undo that", "undo the last task"). The journal is a JSON file in Nimbus's state folder
(readable by you only) and entries expire after 14 days.

Built-in kinds (each has an undoer; skills can add their own with register()):

  move, rename   {"src", "dst"}                       moved back, never over something that is there now
  trash          {"path", "trashed", "info"}          restored from the trash (never clobbers a new file)
  clipboard      {"before"}                           the previous text goes back on the clipboard
  volume         {"before": pct, "muted": bool|None}  level and mute restored
  brightness     {"before": pct}                      screen brightness restored
  window_move    {"address", "workspace"}             window sent back to its workspace (Hyprland)
  window_mode    {"address", "before"}                maximize / fullscreen put back (Hyprland)

Files are never removed with rm: trash() moves them to the desktop trash (freedesktop trash on Linux, ~/.Trash on
macOS, Nimbus's own trash folder on Windows) so they can be restored. The caller decides whether the user must
confirm first; this module only makes the deletion reversible.

Journaling never breaks the command it watches: record() swallows its own errors and returns None.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
if WIN:
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

PATH = os.path.join(STATE, "journal.json")  # tests point this somewhere else
EXPIRE_DAYS = 14
MAX_ENTRIES = 400
MAX_CLIPBOARD = 100_000  # a bigger clipboard than this is not journaled (the file would balloon)

_lock = threading.RLock()
_tls = threading.local()
_seq = 0


# ================================================================ storage

def _load() -> list[dict]:
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("entries", []) if isinstance(data, dict) else []
    except (OSError, ValueError):
        return []
    return [e for e in items if isinstance(e, dict) and e.get("id") and e.get("action")]


def _save(items: list[dict]) -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"entries": items}, f, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, PATH)


def _fresh(items: list[dict], now: float | None = None) -> list[dict]:
    cut = (now or time.time()) - EXPIRE_DAYS * 86400
    return [e for e in items if float(e.get("t", 0)) >= cut]


def entries() -> list[dict]:
    """All live entries, oldest first (expired ones are dropped from disk as a side effect)."""
    with _lock:
        items = _load()
        keep = _fresh(items)
        if len(keep) != len(items):
            _save(keep)
        return keep


# ================================================================ tasks

def _new_id() -> str:
    global _seq
    _seq += 1
    return f"{int(time.time() * 1000):x}{os.getpid() % 4096:03x}{_seq % 4096:03x}"


@contextlib.contextmanager
def task(label: str = ""):
    """Everything recorded inside the block (on this thread) belongs to one task. Nested blocks join the outer task."""
    cur = getattr(_tls, "task", None)
    if cur is not None:
        yield cur["id"]
        return
    _tls.task = {"id": _new_id(), "label": (label or "").strip()[:120]}
    try:
        yield _tls.task["id"]
    finally:
        _tls.task = None


def current_task() -> dict | None:
    return getattr(_tls, "task", None)


# ================================================================ record

def record(action: str, undo_info: dict, desc: str = "", icon: str = "", task_id: str | None = None,
           label: str = "") -> str | None:
    """Journal one change. `undo_info` is whatever the undoer for `action` needs. Returns the entry id, or None when
    it could not be saved (a failed journal must never fail the command)."""
    try:
        cur = current_task()
        tid = task_id or (cur["id"] if cur else None) or _new_id()
        lab = label or (cur["label"] if cur else "") or desc
        e = {"id": _new_id(), "task": tid, "label": lab, "t": time.time(), "action": action,
             "desc": desc or action, "icon": icon or ICONS.get(action, "history"), "undo": undo_info, "undone": False}
        with _lock:
            items = _fresh(_load())
            items.append(e)
            _save(items[-MAX_ENTRIES:])
        return e["id"]
    except Exception:  # noqa: BLE001
        return None


ICONS = {"move": "drive_file_move", "rename": "edit", "trash": "delete", "clipboard": "content_paste",
         "volume": "volume_up", "brightness": "brightness_6", "window_move": "open_with", "window_mode": "fullscreen"}


# ================================================================ undo

UNDOERS: dict = {}


def register(action: str, fn) -> None:
    """Teach the journal to reverse a new kind of change: fn(undo_info) -> short sentence, raise on failure."""
    UNDOERS[action] = fn


def find(entry_id: str) -> dict | None:
    return next((e for e in entries() if e["id"] == entry_id), None)


def undo_entry(entry_id: str) -> dict:
    """Reverse one entry. Returns {"ok": bool, "say": str, "id": id}. Already-undone entries are left alone."""
    with _lock:
        items = _fresh(_load())
        e = next((x for x in items if x["id"] == entry_id), None)
        if e is None:
            return {"ok": False, "say": "That change is no longer in the journal", "id": entry_id}
        if e.get("undone"):
            return {"ok": False, "say": "Already undone", "id": entry_id}
        fn = UNDOERS.get(e["action"])
        if fn is None:
            return {"ok": False, "say": f"I don't know how to undo '{e['action']}' on this system", "id": entry_id}
        try:
            say = fn(e.get("undo") or {}) or "Undone"
        except Exception as ex:  # noqa: BLE001
            return {"ok": False, "say": f"Couldn't undo: {ex}", "id": entry_id}
        e["undone"], e["undone_at"] = True, time.time()
        _save(items)
        return {"ok": True, "say": say, "id": entry_id}


def tasks(limit: int = 20) -> list[dict]:
    """Recent tasks, newest first: {"id", "label", "t", "entries": [...oldest first]}."""
    by: dict[str, dict] = {}
    for e in entries():
        t = by.setdefault(e["task"], {"id": e["task"], "label": e.get("label") or e.get("desc", ""), "t": e["t"],
                                      "entries": []})
        t["entries"].append(e)
        t["t"] = max(t["t"], e["t"])
    return sorted(by.values(), key=lambda t: t["t"], reverse=True)[:limit]


def undo_task(task_id: str | None = None) -> dict:
    """Reverse every change of a task, newest first. With no id: the latest task that still has something to undo."""
    ts = tasks(100)
    t = next((x for x in ts if x["id"] == task_id), None) if task_id else next(
        (x for x in ts if any(not e.get("undone") for e in x["entries"])), None)
    if t is None:
        return {"ok": False, "say": "Nothing to undo", "done": [], "failed": [], "task": task_id or ""}
    done, failed = [], []
    for e in reversed(t["entries"]):
        if e.get("undone"):
            continue
        r = undo_entry(e["id"])
        (done if r["ok"] else failed).append(r["say"] if r["ok"] else f"{e['desc']}: {r['say']}")
    if not done and not failed:
        return {"ok": False, "say": "That task is already undone", "done": [], "failed": [], "task": t["id"]}
    say = f"Undid {len(done)} change{'s' if len(done) != 1 else ''}" if done else "Nothing could be undone"
    if len(done) == 1 and not failed:
        say = done[0]
    if failed:
        say += f"; {len(failed)} could not be undone ({failed[0]})"
    return {"ok": bool(done), "say": say, "done": done, "failed": failed, "task": t["id"]}


def change_event(task_id: str) -> dict | None:
    """The `change` event for what a finished task changed on disk or in the system: {id, summary, undo_id, steps}, or None when it
    changed nothing that can still be undone. "Moved 12 files to Archive" when they all went to one folder."""
    t = next((x for x in tasks(100) if x["id"] == task_id), None)
    live = [e for e in (t["entries"] if t else []) if not e.get("undone")]
    if not live:
        return None
    n = len(live)
    acts = {e["action"] for e in live}
    if n == 1:
        summary = str(live[0].get("desc") or "Changed 1 thing")
    elif acts == {"move"}:
        dirs = {os.path.dirname(str((e.get("undo") or {}).get("dst", ""))) for e in live}
        summary = f"Moved {n} files to {_name(dirs.pop())}" if len(dirs) == 1 and "" not in dirs else f"Moved {n} files"
    elif acts == {"rename"}:
        summary = f"Renamed {n} files"
    elif acts == {"trash"}:
        summary = f"Moved {n} files to the trash"
    else:
        summary = f"{n} changes"
    return {"id": f"ch{task_id}", "summary": summary, "undo_id": f"task:{task_id}", "dry": False, "steps": n,
            "items": [{"label": str(e.get("desc") or "")} for e in live[-8:]]}


def undo_last() -> dict:
    """"Undo that": the most recent change that is still in effect."""
    live = [e for e in entries() if not e.get("undone")]
    if not live:
        return {"ok": False, "say": "Nothing to undo", "id": ""}
    return undo_entry(live[-1]["id"])


def has_recent(minutes: float = 30) -> bool:
    """Is there a change from the last few minutes that "undo that" could mean?"""
    cut = time.time() - minutes * 60
    return any(not e.get("undone") and e["t"] >= cut for e in entries())


# ================================================================ the card

def _ago(t: float) -> str:
    s = max(0, time.time() - t)
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{round(s / 60)} min ago"
    if s < 86400:
        return f"{round(s / 3600)} h ago"
    return dt.datetime.fromtimestamp(t).strftime("%d %b")


def card(task_id: str | None = None, limit: int = 8, title: str = "") -> dict:
    """The "what I changed" card: rows with a revert button each, and an "Undo all" for a single task."""
    ts = tasks(50)
    if task_id:
        ts = [t for t in ts if t["id"] == task_id]
    rows = []
    for t in ts:
        for e in reversed(t["entries"]):
            rows.append({"id": e["id"], "task": t["id"], "icon": e.get("icon") or "history", "text": e["desc"],
                         "when": _ago(e["t"]), "undone": bool(e.get("undone"))})
    rows = rows[:limit]
    one = ts[0] if task_id and ts else None
    return {"type": "journal", "title": title or (one["label"] if one else "What I changed"),
            "task": task_id or "", "items": rows,
            "can_undo_all": bool(one and any(not e.get("undone") for e in one["entries"]) and len(one["entries"]) > 1)}


def card_action(what: str, arg, emit) -> bool:
    """Buttons on the journal card. Returns True when the action was one of ours."""
    if what == "journal_undo":
        r = undo_entry(str(arg))
        tid = (find(str(arg)) or {}).get("task", "")
    elif what == "journal_undo_task":
        r = undo_task(str(arg))
        tid = str(arg)
    else:
        return False
    emit("say", r["say"])
    emit("card", card(tid or None, title="" if tid else "What I changed"))
    return True


# ================================================================ system adapters (mocked in tests)

def _run(*cmd: str, input: str | None = None, timeout: float = 6) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, input=input, timeout=timeout, encoding="utf-8")
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


def clipboard_get() -> str | None:
    if WIN:
        import winsys
        return winsys.clipboard_get()
    if MAC:
        return _run("pbpaste")
    if _have("wl-paste"):
        return _run("wl-paste", "-n")
    if _have("xclip"):
        return _run("xclip", "-selection", "clipboard", "-o")
    return None


def clipboard_set(text: str) -> bool:
    if WIN:
        import winsys
        winsys.clipboard_set(text)
        return True
    if MAC and _have("pbcopy"):
        subprocess.run(["pbcopy"], input=text, text=True, timeout=3, encoding="utf-8")
        return True
    if _have("wl-copy"):
        subprocess.run(["wl-copy"], input=text, text=True, timeout=3, encoding="utf-8")
        return True
    if _have("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, timeout=3, encoding="utf-8")
        return True
    return False


def volume_get() -> tuple[int, bool | None] | None:
    """(level in %, muted) of the default output, or None when this system cannot say."""
    try:
        if WIN:
            import winsys
            return winsys.volume_get(), bool(winsys._endpoint().GetMute())
        if MAC:
            out = _run("osascript", "-e", "output volume of (get volume settings)")
            return (int(out), None) if out.isdigit() else None
        out = _run("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")
        m = re.search(r"Volume:\s*([\d.]+)", out)
        return (round(float(m.group(1)) * 100), "MUTED" in out) if m else None
    except Exception:  # noqa: BLE001
        return None


def volume_set(pct: int, muted: bool | None = None) -> None:
    pct = max(0, min(150, int(pct)))
    if WIN:
        import winsys
        winsys.volume_set(pct)
        if muted is not None:
            winsys.volume_mute(muted)
    elif MAC:
        _run("osascript", "-e", f"set volume output volume {min(100, pct)}")
    else:
        _run("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%")
        if muted is not None:
            _run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0")


def brightness_get() -> int | None:
    try:
        if WIN:
            import winsys
            return winsys._wmi_brightness()
        if MAC:
            return None
        if _have("brightnessctl"):
            out = _run("brightnessctl", "-c", "backlight", "-m")
            m = re.search(r",(\d+)%", out)
            if m:
                return int(m.group(1))
        ddc = "/usr/bin/ddcutil" if os.path.exists("/usr/bin/ddcutil") else shutil.which("ddcutil")
        if ddc:
            m = re.search(r"current value =\s*(\d+), max value =\s*(\d+)", _run(ddc, "--sleep-multiplier", "0.5", "getvcp", "10", timeout=8))
            if m:
                return round(int(m.group(1)) * 100 / max(1, int(m.group(2))))
    except Exception:  # noqa: BLE001
        return None
    return None


def brightness_set(pct: int) -> None:
    import quick  # the same code path the "brightness" command uses
    quick.set_brightness(f"{max(0, min(100, int(pct)))}%")


def hypr_window(address: str = "") -> dict | None:
    """State of a Hyprland window (the active one with no address): {"address", "workspace", "fullscreen"}."""
    if WIN or MAC or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    try:
        if address:
            c = next((c for c in json.loads(_run("hyprctl", "clients", "-j") or "[]") if c.get("address") == address), None)
        else:
            c = json.loads(_run("hyprctl", "activewindow", "-j") or "{}")
        if not c or not c.get("address"):
            return None
        ws = c.get("workspace") or {}
        return {"address": c["address"], "workspace": str(ws.get("name") or ws.get("id", "")),
                "fullscreen": int(c.get("fullscreen") or 0), "title": c.get("title", ""), "cls": c.get("class", "")}
    except (ValueError, TypeError):
        return None


def hypr_dispatch(lua: str) -> None:
    _run("hyprctl", "dispatch", lua)


# ================================================================ file operations (record themselves)

def _name(p: str) -> str:
    return os.path.basename(p.rstrip("/\\")) or p


def move(src: str, dst: str, desc: str = "") -> str:
    """Move a file or folder and journal it. A folder as `dst` means "into it". Never overwrites. Returns the new path."""
    src = os.path.abspath(os.path.expanduser(src))
    dst = os.path.abspath(os.path.expanduser(dst))
    if not os.path.lexists(src):
        raise FileNotFoundError(f"{src} does not exist")
    if os.path.isdir(dst) and not os.path.islink(dst):
        dst = os.path.join(dst, _name(src))
    if os.path.lexists(dst):
        raise FileExistsError(f"{dst} already exists")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)
    same_dir = os.path.dirname(src) == os.path.dirname(dst)
    kind = "rename" if same_dir else "move"
    record(kind, {"src": src, "dst": dst},
           desc or (f"Renamed {_name(src)} to {_name(dst)}" if same_dir else f"Moved {_name(src)} to {os.path.dirname(dst)}"))
    return dst


def rename(path: str, new_name: str, desc: str = "") -> str:
    if os.sep in new_name or (os.altsep and os.altsep in new_name) or new_name in ("", ".", ".."):
        raise ValueError("a new name, not a path")
    p = os.path.abspath(os.path.expanduser(path))
    return move(p, os.path.join(os.path.dirname(p), new_name), desc)


def move_many(pairs: list[tuple[str, str]]) -> list[str]:
    """Tidy-style batch: every move is journaled under the current task (open one with task() first)."""
    return [move(a, b) for a, b in pairs]


def trash_dir() -> str:
    if WIN:
        return os.path.join(STATE, "trash")
    if MAC:
        return os.path.join(HOME, ".Trash")
    return os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), "Trash")


def _protected(p: str) -> bool:
    p = os.path.abspath(p)
    h = os.path.abspath(HOME)
    return p == os.path.abspath(os.sep) or p == h or h.startswith(p.rstrip(os.sep) + os.sep) or os.path.dirname(p) == p


def trash(path: str, desc: str = "") -> str:
    """Put a file or folder in the trash (never rm) and journal it so it can be restored. Returns where it went.
    The caller is responsible for asking the user first when the request was not explicit."""
    p = os.path.abspath(os.path.expanduser(path))
    if not os.path.lexists(p):
        raise FileNotFoundError(f"{p} does not exist")
    if _protected(p):
        raise PermissionError(f"won't trash {p}")
    base = trash_dir()
    files = base if (WIN or MAC) else os.path.join(base, "files")
    info_dir = None if (WIN or MAC) else os.path.join(base, "info")
    os.makedirs(files, exist_ok=True)
    if info_dir:
        os.makedirs(info_dir, exist_ok=True)
    name = _name(p)
    stem, ext = os.path.splitext(name)
    n, dest = 1, os.path.join(files, name)
    while os.path.lexists(dest) or (info_dir and os.path.lexists(os.path.join(info_dir, os.path.basename(dest) + ".trashinfo"))):
        n += 1
        dest = os.path.join(files, f"{stem}.{n}{ext}")
    info = ""
    if info_dir:
        info = os.path.join(info_dir, os.path.basename(dest) + ".trashinfo")
        with open(info, "w", encoding="utf-8") as f:
            f.write("[Trash Info]\nPath=" + urllib.parse.quote(p) + "\nDeletionDate="
                    + dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S") + "\n")
    try:
        shutil.move(p, dest)
    except Exception:
        if info:
            with contextlib.suppress(OSError):
                os.remove(info)
        raise
    record("trash", {"path": p, "trashed": dest, "info": info}, desc or f"Moved {name} to the trash")
    return dest


# ================================================================ settings (record themselves)

def note_clipboard_change(new_text: str | None = None, desc: str = "Changed the clipboard") -> str | None:
    """Call BEFORE the clipboard is overwritten: remembers the text that is there now."""
    before = clipboard_get()
    if before is None or len(before) > MAX_CLIPBOARD:
        return None
    return record("clipboard", {"before": before}, desc)


def note_volume_change(desc: str = "Changed the volume") -> str | None:
    """Call BEFORE the volume changes."""
    v = volume_get()
    if v is None:
        return None
    return record("volume", {"before": v[0], "muted": v[1]}, desc)


def note_brightness_change(desc: str = "Changed the brightness") -> str | None:
    """Call BEFORE the brightness changes."""
    b = brightness_get()
    if b is None:
        return None
    return record("brightness", {"before": b}, desc)


def note_window_change(kind: str, desc: str = "", address: str = "") -> str | None:
    """Call BEFORE a window (the active one, or the one at `address`) is moved ("move") or maximized / fullscreened
    ("mode"). Hyprland only; elsewhere it does nothing (the change simply is not undoable)."""
    w = hypr_window(address)
    if not w:
        return None
    label = w.get("cls") or w.get("title") or "window"
    if kind == "move":
        return record("window_move", {"address": w["address"], "workspace": w["workspace"]},
                      desc or f"Moved {label} to another workspace")
    return record("window_mode", {"address": w["address"], "before": w["fullscreen"]}, desc or f"Changed how {label} fills the screen")


# ================================================================ the undoers

def _undo_move(u: dict) -> str:
    src, dst = u["src"], u["dst"]
    if not os.path.lexists(dst):
        raise FileNotFoundError(f"{_name(dst)} is no longer at {os.path.dirname(dst)}")
    if os.path.lexists(src):
        raise FileExistsError(f"something is already at {src}")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    shutil.move(dst, src)
    return f"Put {_name(src)} back in {os.path.dirname(src)}"


def _undo_trash(u: dict) -> str:
    path, trashed = u["path"], u["trashed"]
    if not os.path.lexists(trashed):
        raise FileNotFoundError(f"{_name(path)} is no longer in the trash")
    target = path
    if os.path.lexists(target):  # something new took its place: keep both
        stem, ext = os.path.splitext(path)
        n, target = 1, f"{stem} (restored){ext}"
        while os.path.lexists(target):
            n += 1
            target = f"{stem} (restored {n}){ext}"
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.move(trashed, target)
    if u.get("info"):
        with contextlib.suppress(OSError):
            os.remove(u["info"])
    return f"Restored {_name(target)}" + (" (the original name was taken)" if target != path else "")


def _undo_clipboard(u: dict) -> str:
    if not clipboard_set(u.get("before", "")):
        raise RuntimeError("no clipboard tool on this system")
    return "Clipboard restored"


def _undo_volume(u: dict) -> str:
    volume_set(int(u["before"]), u.get("muted"))
    return f"Volume back to {int(u['before'])}%" + (" (muted)" if u.get("muted") else "")


def _undo_brightness(u: dict) -> str:
    brightness_set(int(u["before"]))
    return f"Brightness back to {int(u['before'])}%"


def _undo_window_move(u: dict) -> str:
    w = hypr_window(u["address"])
    if not w:
        raise RuntimeError("that window is gone")
    hypr_dispatch(f'hl.dsp.window.move({{workspace="{u["workspace"]}", follow=false, window="address:{u["address"]}"}})')
    return f"Window back on workspace {u['workspace']}"


def _undo_window_mode(u: dict) -> str:
    addr, before = u["address"], int(u.get("before", 0))
    w = hypr_window(addr)
    if not w:
        raise RuntimeError("that window is gone")
    if w["fullscreen"] != before:
        hypr_dispatch(f'hl.dsp.focus({{window="address:{addr}"}})')
        if w["fullscreen"]:
            hypr_dispatch(f"hl.dsp.window.fullscreen({{mode={0 if w['fullscreen'] == 2 else 1}}})")
        if before:
            hypr_dispatch(f"hl.dsp.window.fullscreen({{mode={0 if before == 2 else 1}}})")
    return "Window size put back"


for _k, _f in (("move", _undo_move), ("rename", _undo_move), ("trash", _undo_trash), ("clipboard", _undo_clipboard),
               ("volume", _undo_volume), ("brightness", _undo_brightness), ("window_move", _undo_window_move),
               ("window_mode", _undo_window_mode)):
    register(_k, _f)
