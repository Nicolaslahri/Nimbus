"""nimbusd glue: builds the DrawEngine from the daemon's own state and runs the follow loop.

Kept apart from nimbusd.py so the daemon only needs: make(daemon), act(task, action), cmd(daemon, obj), prompt().
Nothing here runs at import time; every desktop call is best effort (a failure means "no such source", never a crash).
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time

from . import providers
from .engine import DrawEngine
from .follow import FollowSources, FollowTracker
from .geometry import Box, Monitor, ShotMap
from .win_events import norm_addr
from .prompt import DRAW_PROMPT, your_drawings_note  # noqa: F401


def prompt_block() -> str:
    """The drawing section for SYSTEM (a str.format template, so braces are doubled)."""
    return DRAW_PROMPT.replace("{", "{{").replace("}", "}}")


def monitors_now(hypr) -> list[Monitor]:
    out = []
    try:
        for m in hypr("monitors"):
            out.append(Monitor(m["name"], m["x"], m["y"], round(m["width"] / m["scale"]), round(m["height"] / m["scale"])))
    except Exception:  # noqa: BLE001
        pass
    return out


def clients_now(hypr) -> list[dict]:
    try:
        return [c for c in hypr("clients") if c.get("mapped")]
    except Exception:  # noqa: BLE001
        return []


def window_box_of(clients: list[dict], addr: str) -> Box | None:
    """The box of the mapped client whose address is `addr` (any 0x case), None when no such window is on screen."""
    want = norm_addr(addr)
    for c in clients:
        if want and norm_addr(c.get("address")) == want:
            return Box(c["at"][0], c["at"][1], c["size"][0], c["size"][1], "", "win")
    return None


def dom_hooks(daemon):
    """(dom_id, dom_by_id): stable element ids (data-nd, set by extension/draw_bridge.js) and their live boxes, so a
    drawing on page element 12 keeps following it after the page is renumbered or scrolled."""
    state: dict = {}

    def dom_id(n: int):
        task = getattr(daemon, "task", None)
        if task is not None:
            state["win"] = getattr(task, "win", None)
        try:
            r = daemon.bridge.call("draw_anchor", timeout=2, n=n) or {}
        except Exception:  # noqa: BLE001
            return None
        return r.get("nd")

    def by_id(ids):
        win = state.get("win")
        if not (win and ids):
            return {}
        try:
            r = daemon.bridge.call("draw_rects", timeout=1.5, ids=list(ids)) or {}
        except Exception:  # noqa: BLE001
            return {}
        page = {"viewport": r.get("viewport") or [1, 1], "chrome": r.get("chrome") or [0, 0]}
        out = {}
        for nd in ids:
            css = (r.get("rects") or {}).get(nd)
            out[nd] = providers.css_to_box(css, page, win, "") if css else None
        return out
    return dom_id, by_id


def ui_marks(task) -> list[dict]:
    """Controls of the native app in front (the accessibility snapshot the model's app_elements came from) as marks, so
    {"at":{"text":"Save"}} finds a real control instead of failing for want of OCR. Boxes are layout points."""
    snap = getattr(task, "ui", None) or {}
    out = []
    for e in snap.get("elements", []) if isinstance(snap, dict) else []:
        b = e.get("box")
        if b and len(b) == 4 and b[2] > 1 and b[3] > 1 and e.get("name"):
            out.append({"id": f"m{e.get('n')}", "box": list(b), "name": e["name"]})
    return out


def make(daemon, emit, hypr, active_window_address, marks_for=ui_marks) -> DrawEngine:
    """The engine for a running daemon. `daemon.screen` is the monitor the model sees; the current task (if any) has
    the page element list and browser window; `marks_for(task)` may return ui marks (boxes in layout points)."""

    dom_id, dom_by_id = dom_hooks(daemon)
    daemon.dom_boxes_by_id = dom_by_id

    def make_sources():
        sc = daemon.screen
        shot = ShotMap.of(sc, monitors_now(hypr))
        task = getattr(daemon, "task", None)
        page, win = getattr(task, "page", None), getattr(task, "win", None)
        marks = []
        try:
            marks = marks_for(task) if marks_for and task else []
        except Exception:  # noqa: BLE001
            marks = []
        clients = clients_now(hypr)
        return providers.build_sources(shot, page=page, win=win, marks=marks, clients=clients,
                                       active=active_window_address() or "",
                                       dom_id=dom_id, dom_by_id=dom_by_id,
                                       screen_ocr=sys.platform.startswith("linux"))

    eng = DrawEngine(emit, make_sources, lambda: monitors_now(hypr), frame=lambda: daemon.screen_frame() if hasattr(daemon, "screen_frame") else None,
                     confirm_s=confirm_seconds())
    return eng


def confirm_seconds() -> float:
    """How long a draw waits for the Quickshell overlay to say it is on a window (Linux shell only: the Windows and
    mac hosts do not answer, so they are not asked). NIMBUS_DRAW_CONFIRM=0 turns it off."""
    if not sys.platform.startswith("linux"):
        return 0.0
    try:
        return max(0.0, float(os.environ.get("NIMBUS_DRAW_CONFIRM", "2.5")))
    except ValueError:
        return 2.5


class DrawFailed(RuntimeError):
    """A draw / draw_edit / draw_step the engine could not put on screen: the step must fail, not show a green tick."""


class DrawNoTarget(DrawFailed):
    """A draw that names nothing to point at. Asking again with the same words cannot help: it fails once, no retry."""


def act(task, a: dict) -> str:
    """Run a draw / draw_edit / clear_drawing / draw_step action for the model; the result is the action's text."""
    eng = task.d.draw
    do = a.get("do")
    try:
        if do == "draw":
            r = eng.draw(a)
        elif do == "draw_edit":
            r = eng.edit(a)
        elif do == "draw_step":
            r = eng.step(int(a.get("dir", 1)), str(a.get("group", "")))
        else:
            r = eng.clear(a)
    except DrawFailed:
        raise
    except Exception as e:  # noqa: BLE001  (the engine may raise instead of returning ok:false)
        if "no usable target" in str(e):
            raise DrawNoTarget(str(e)) from e
        raise
    if isinstance(r, dict) and r.get("ok") is False:
        why = str(r.get("why") or "nothing was drawn")
        if "no usable target" in why:
            raise DrawNoTarget(why)
        raise DrawFailed(why)
    task.d.overlay_until = time.time() + 3600 if eng.open() else 0.0
    task.d.overlay = eng.context()
    return json.dumps(r)


def cmd(daemon, o: dict) -> bool:
    """A command from the overlay (draw_click, draw_step, draw_expired, ink_done, pen_cancel, draw_cleared)."""
    if o.get("cmd") in ("draw_shown", "draw_click", "draw_step", "draw_expired", "ink_done", "pen_cancel", "draw_cleared"):
        r = daemon.draw.cmd(o)
        daemon.overlay_until = time.time() + 3600 if daemon.draw.open() else 0.0
        daemon.overlay = daemon.draw.context()
        return r is not None
    return False


def start_follow(daemon, hypr, active_window_address) -> None:
    """Keep drawings attached: Hyprland socket2 events plus a 300 ms poll (the fallback that always works)."""
    eng = daemon.draw

    def window_box(addr: str):
        return window_box_of(clients_now(hypr), addr)

    def dom_boxes(ids):
        fn = getattr(daemon, "dom_boxes_by_id", None)
        return fn(ids) if fn else {}

    ft = FollowTracker(eng, FollowSources(window_box=window_box, active_window=active_window_address, dom_boxes=dom_boxes))
    daemon.follow = ft
    try:
        daemon.bridge.on_draw_event = ft.dom_event
    except AttributeError:
        pass

    def poll():
        while True:
            time.sleep(0.3)
            if eng.open() or eng.pen:
                try:
                    ft.poll()
                except Exception:  # noqa: BLE001
                    pass

    def events():
        sig, rt = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"), os.environ.get("XDG_RUNTIME_DIR")
        if not (sig and rt):
            return
        path = f"{rt}/hypr/{sig}/.socket2.sock"
        while True:
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(path)
                buf = b""
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if eng.open():
                            ft.window_event(line.decode("utf-8", "replace"))
            except OSError:
                time.sleep(2)

    threading.Thread(target=poll, daemon=True, name="draw-poll").start()
    threading.Thread(target=events, daemon=True, name="draw-events").start()
