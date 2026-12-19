"""Workspace layouts: "save this layout as coding", "set up my coding layout", "focus mode for writing".

A layout is the set of open windows at one moment: which app, which workspace, floating or tiled, where and how big.
Saving reads the desktop; restoring launches the apps that are missing, waits for their windows, then puts every
window back. Layouts live in the user's config.json under the key "layouts":

    "layouts": {"coding": {"saved": 1766100000, "focus": false, "screen": [0, 0, 2560, 1440], "workspace": "2",
                           "windows": [{"app": "kitty", "title": "~/code", "launch": "gtk-launch 'kitty'",
                                        "workspace": "2", "floating": false, "at": [10, 10], "size": [1200, 900]}]}}

Everything that touches the desktop goes through an Env (Hyprland + generic Linux, Windows), so the logic is tested
with a fake one. Tiled windows on Hyprland cannot be given a pixel position (the tiler owns it): they are put on the
right workspace and the tiler lays them out, while floating windows get their exact place and size.
Focus layouts ("focus writing") save only the current workspace and turn Do Not Disturb on when restored.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time

WIN = sys.platform.startswith("win")
KEY = "layouts"
OWN = re.compile(r"quickshell|nimbus", re.I)  # the bar and its overlays are never part of a layout
WAIT_S = 12.0  # how long a restore waits for launched apps to show their windows


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def layout_name(raw: str) -> str:
    """'my Coding' / 'the coding' -> 'coding'."""
    n = re.sub(r"^(?:my|the|a|an)\s+", "", raw.strip().lower())
    n = re.sub(r"\s+(?:layout|setup)$", "", n)
    return re.sub(r"[^a-z0-9 _-]", "", n).strip()


# ---------------------------------------------------------------- phrases

_NAME = r"(?:my\s+|the\s+|a\s+)?([\w][\w \-]{0,40}?)"


def match(text: str) -> tuple[str, dict] | None:
    """(label, action) for a layout request, else None. Needs the word layout (or focus mode) so nothing else is caught."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    low = t.lower()
    if re.match(r"^(?:end|stop|exit|leave|turn off|disable|finish)\s+(?:the\s+)?focus(?:\s+mode)?$", low):
        return "Ending focus mode", {"do": "layout", "op": "focus_off"}
    m = (re.match(r"^(?:save|remember|store)\s+(?:this|the current|my current|current)\s+(?:layout|window layout|setup|workspace)"
                  r"\s+(?:as|for)\s+" + _NAME + r"(?:\s+layout)?$", low)
         or re.match(r"^(?:save|remember|store)\s+(?:this|it)\s+as\s+" + _NAME + r"\s+layout$", low)
         or re.match(r"^(?:save|remember|store)\s+(?:my\s+)?(?:layout|window layout)\s+(?:as|for)\s+" + _NAME + r"$", low))
    if m:
        name = layout_name(m.group(1))
        fm = re.match(r"^focus(?:\s+mode)?(?:\s+(?:for|on))?\s*(.*)$", name)
        if fm:
            name = "focus " + fm.group(1).strip() if fm.group(1).strip() else "focus"
        return (f"Saving the {name} layout", {"do": "layout", "op": "save", "name": name}) if name else None
    m = re.match(r"^(?:save|remember|store)\s+(?:this|the current|my current|current)?\s*(?:as\s+)?(?:a\s+)?focus(?:\s+mode|\s+layout)"
                 r"(?:\s+(?:for|on|as)\s+" + _NAME + r")?$", low)
    if m:
        what = layout_name(m.group(1) or "")
        name = ("focus " + what).strip()
        return f"Saving the {name} layout", {"do": "layout", "op": "save", "name": name}
    m = (re.match(r"^(?:start|enter|begin|turn on|activate|go into|go to|switch to|set up|let'?s do|i want)\s+(?:a\s+|my\s+|the\s+)?focus mode"
                  r"(?:\s+(?:for|on))?\s*(.*)$", low)
         or re.match(r"^focus mode(?:\s+(?:for|on))?\s*(.*)$", low)
         or re.match(r"^(?:start|enter|begin|turn on|activate|set up)?\s*(?:my\s+|the\s+)?([\w ]+?)\s+focus mode$", low))
    if m:
        what = layout_name(m.group(1))
        name = ("focus " + what).strip()
        return f"Focus mode{' for ' + what if what else ''}", {"do": "layout", "op": "restore", "name": name, "focus": True}
    m = re.match(r"^(?:set\s*up|setup|restore|load|apply|bring up|bring back|switch to|go to|open|start)\s+(?:up\s+)?(?:my\s+|the\s+)?"
                 r"([\w][\w \-]{0,40}?)\s+(?:layout|window layout)$", low)
    if m:
        name = layout_name(m.group(1))
        if name.startswith("focus"):
            return "Focus mode", {"do": "layout", "op": "restore", "name": name, "focus": True}
        return f"Setting up the {name} layout", {"do": "layout", "op": "restore", "name": name}
    m = re.match(r"^(?:delete|remove|forget|drop)\s+(?:my\s+|the\s+)?([\w][\w \-]{0,40}?)\s+layout$", low)
    if m:
        name = layout_name(m.group(1))
        return f"Deleting the {name} layout", {"do": "layout", "op": "delete", "name": name}
    if re.match(r"^(?:list|show|what are|what)\s+(?:me\s+)?(?:my\s+|all\s+)?(?:saved\s+)?(?:window\s+|workspace\s+)?layouts?"
                r"(?:\s+(?:do i have|i have|i saved|are saved))?$", low):
        return "Layouts", {"do": "layout", "op": "list"}
    return None


# ---------------------------------------------------------------- the desktop, behind one small class

class Env:
    """What a layout needs from the desktop. The real one is below; tests give a fake with the same methods."""

    def windows(self) -> list[dict]:
        """[{address, class, title, at, size, workspace, floating, pid, exe}] of the user's real windows."""
        raise NotImplementedError

    def screen(self) -> list[int]:
        """[x, y, w, h]: the bounding box of every monitor, in layout points."""
        raise NotImplementedError

    def active_workspace(self) -> str:
        return ""

    def launch_command(self, win: dict) -> str | None:
        return None

    def launch(self, cmd: str) -> None:
        raise NotImplementedError

    def place(self, win: dict, entry: dict, box: tuple[int, int, int, int] | None) -> bool:
        """Put the window on its workspace and, when floating, at box (x, y, w, h). True when it ended up right."""
        raise NotImplementedError

    def switch_workspace(self, ws: str) -> None:
        pass

    def sleep(self, s: float) -> None:
        time.sleep(s)


def desktop_stem(cls: str, apps: list[tuple[str, list[str]]]) -> str | None:
    """The .desktop file whose app a window class belongs to (exact name first, then the last dotted part)."""
    want = norm(cls)
    if not want:
        return None
    for stem, names in apps:
        if want in {norm(stem), norm(stem.split(".")[-1])}:
            return stem
    for stem, names in apps:
        if want in {norm(n) for n in names}:
            return stem
    tail = norm(cls.split(".")[-1])
    for stem, names in apps:
        if tail and tail in {norm(stem.split(".")[-1])} | {norm(n) for n in names[:3]}:
            return stem
    return None


class DesktopEnv(Env):
    """Hyprland through hyprctl, Windows through Win32, other desktops through desktop.list_windows (no placement)."""

    def __init__(self) -> None:
        import desktop
        self.d = desktop
        self.session = desktop.SESSION
        self._apps = None

    # ---- reading
    def windows(self) -> list[dict]:
        d = self.d
        out = []
        if self.session == "hyprland":
            for c in d.hypr("clients"):
                ws = (c.get("workspace") or {}).get("name", "")
                if not c.get("mapped", True) or c.get("hidden") or not c.get("class") or ws.startswith("special"):
                    continue
                out.append({"address": c["address"], "class": c["class"], "title": c.get("title", ""), "at": list(c["at"]),
                            "size": list(c["size"]), "workspace": ws, "floating": bool(c.get("floating")),
                            "pid": c.get("pid", 0), "exe": ""})
        else:
            for w in d.list_windows():
                if self.session == "windows" and w.get("class") in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                    continue
                exe = ""
                if self.session == "windows":
                    try:
                        import winsys
                        exe = winsys.window_exe(int(w["address"]))
                    except Exception:  # noqa: BLE001
                        pass
                out.append({**w, "floating": True, "pid": 0, "exe": exe})
        return [w for w in out if not OWN.search(w["class"] or "")]

    def screen(self) -> list[int]:
        d = self.d
        try:
            mons = d.hypr("monitors")
        except Exception:  # noqa: BLE001
            mons = []
        if not mons:
            return [0, 0, 0, 0]
        boxes = []
        for m in mons:
            s = m.get("scale") or 1
            boxes.append((m["x"], m["y"], m["x"] + int(m["width"] / s), m["y"] + int(m["height"] / s)))
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        return [x0, y0, max(b[2] for b in boxes) - x0, max(b[3] for b in boxes) - y0]

    def active_workspace(self) -> str:
        if self.session != "hyprland":
            return ""
        try:
            return str(self.d.hypr("activeworkspace").get("name", ""))
        except Exception:  # noqa: BLE001
            return ""

    # ---- launching
    def launch_command(self, win: dict) -> str | None:
        d = self.d
        if self.session == "windows":
            stem = (win.get("exe") or "").lower().removesuffix(".exe")
            try:
                return d.open_command(stem) if stem else None
            except ValueError:
                return None
        if self._apps is None:
            self._apps = d.desktop_apps()
        stem = desktop_stem(win["class"], self._apps)
        if stem:
            return f"gtk-launch '{stem}'"
        pid = win.get("pid") or 0
        try:  # an app with no .desktop file: the command line it was started with
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
            if argv and os.path.isabs(argv[0]) and os.access(argv[0], os.X_OK):
                return shlex.join(argv)
        except OSError:
            pass
        return None

    def launch(self, cmd: str) -> None:
        self.d.hypr_exec(cmd)

    # ---- placing
    def _hypr(self, *forms: tuple[str, list[str]]) -> bool:
        """Try a Lua dispatch, then the classic one; True when Hyprland answered ok to either."""
        for lua, classic in forms:
            r = subprocess.run(["hyprctl", "dispatch", lua], capture_output=True, text=True, encoding="utf-8")
            if r.stdout.strip() == "ok":
                return True
            if classic:
                r = subprocess.run(["hyprctl", "dispatch", *classic], capture_output=True, text=True, encoding="utf-8")
                if r.stdout.strip() == "ok":
                    return True
        return False

    def place(self, win: dict, entry: dict, box: tuple[int, int, int, int] | None) -> bool:
        a = win["address"]
        if self.session == "windows":
            if box:
                import winsys
                winsys.place_window(int(a), *box)
            ws = entry.get("workspace") or ""
            if ws.isdigit():
                self.d.move_window_to_workspace(a, int(ws))
            return True
        if self.session != "hyprland":
            return False
        ok = True
        ws = entry.get("workspace") or ""
        if ws and ws != win.get("workspace"):
            ok &= self._hypr((f'hl.dsp.window.move({{workspace="{ws}", follow=false, window="address:{a}"}})',
                              ["movetoworkspacesilent", f"{ws},address:{a}"]))
        if entry.get("floating") != win.get("floating"):
            on = bool(entry.get("floating"))
            ok &= self._hypr((f'hl.dsp.window.float({{action="{"on" if on else "off"}", window="address:{a}"}})',
                              ["setfloating" if on else "settiled", f"address:{a}"]))
        if entry.get("floating") and box:
            x, y, w, h = box
            ok &= self._hypr((f'hl.dsp.window.resize({{x={w}, y={h}, relative=false, window="address:{a}"}})',
                              ["resizewindowpixel", f"exact {w} {h},address:{a}"]))
            ok &= self._hypr((f'hl.dsp.window.move({{x={x}, y={y}, relative=false, window="address:{a}"}})',
                              ["movewindowpixel", f"exact {x} {y},address:{a}"]))
        return bool(ok)

    def switch_workspace(self, ws: str) -> None:
        if ws.isdigit():
            self.d.switch_workspace(int(ws))


# ---------------------------------------------------------------- saving

def capture(env: Env, focus: bool = False) -> dict:
    """The desktop as a layout. focus: only the workspace the user is on."""
    wins = env.windows()
    active = env.active_workspace()
    if focus and active:
        wins = [w for w in wins if w.get("workspace") == active]
    wins.sort(key=lambda w: (str(w.get("workspace")), w.get("at", [0, 0])[0], w.get("at", [0, 0])[1]))
    entries = []
    for w in wins:
        e = {"app": w["class"], "title": (w.get("title") or "")[:80], "workspace": w.get("workspace", ""),
             "floating": bool(w.get("floating", True)), "at": [int(v) for v in w["at"]], "size": [int(v) for v in w["size"]]}
        cmd = env.launch_command(w)
        if cmd:
            e["launch"] = cmd
        entries.append(e)
    return {"saved": int(time.time()), "focus": focus, "screen": env.screen(), "workspace": active, "windows": entries}


def scale_box(entry: dict, saved: list[int], now: list[int]) -> tuple[int, int, int, int] | None:
    """The saved rectangle on today's screens (scaled when the monitors changed size since saving)."""
    if not entry.get("at") or not entry.get("size"):
        return None
    x, y = entry["at"]
    w, h = entry["size"]
    if saved and now and saved[2] and saved[3] and now[2] and now[3] and (saved[2], saved[3]) != (now[2], now[3]):
        fx, fy = now[2] / saved[2], now[3] / saved[3]
        x, y = now[0] + (x - saved[0]) * fx, now[1] + (y - saved[1]) * fy
        w, h = w * fx, h * fy
    return int(x), int(y), max(120, int(w)), max(80, int(h))


# ---------------------------------------------------------------- restoring

def _claim(entry: dict, pool: list[dict]) -> dict | None:
    """The open window that is this entry: same app, the best title match first."""
    same = [w for w in pool if norm(w["class"]) == norm(entry["app"])]
    if not same:
        return None
    want = norm(entry.get("title", ""))
    same.sort(key=lambda w: (0 if want and norm(w.get("title", "")) == want else 1))
    return same[0]


def restore(env: Env, layout: dict, wait: float = WAIT_S) -> dict:
    """Bring a layout back. Returns {"placed": n, "launched": [apps], "missing": [apps], "misplaced": [apps]}."""
    entries = layout.get("windows", [])
    pool = list(env.windows())
    matched: list[tuple[dict, dict]] = []
    todo: list[dict] = []
    for e in entries:
        w = _claim(e, pool)
        if w:
            pool.remove(w)
            matched.append((e, w))
        else:
            todo.append(e)
    before = {w["address"] for w in env.windows()}
    launched, missing = [], []
    for e in todo:
        if e.get("launch"):
            try:
                env.launch(e["launch"])
                launched.append(e)
            except Exception:  # noqa: BLE001
                missing.append(e)
        else:
            missing.append(e)
    deadline = time.monotonic() + wait
    waiting = list(launched)
    while waiting and time.monotonic() < deadline:
        env.sleep(0.4)
        fresh = [w for w in env.windows() if w["address"] not in before and w not in [m[1] for m in matched]]
        for e in list(waiting):
            w = _claim(e, [x for x in fresh if x["address"] not in {m[1]["address"] for m in matched}])
            if w:
                matched.append((e, w))
                waiting.remove(e)
    missing += waiting  # launched but never showed a window
    now = env.screen()
    misplaced = []
    for e, w in matched:
        box = scale_box(e, layout.get("screen") or [], now)
        try:
            if not env.place(w, e, box):
                misplaced.append(e)
        except Exception:  # noqa: BLE001
            misplaced.append(e)
    if layout.get("workspace"):
        env.switch_workspace(str(layout["workspace"]))
    return {"placed": len(matched) - len(misplaced), "launched": [e["app"] for e in launched if e not in waiting],
            "missing": [e["app"] for e in missing], "misplaced": [e["app"] for e in misplaced]}


# ---------------------------------------------------------------- the action nimbusd runs

def _names(apps: list[str]) -> str:
    seen = list(dict.fromkeys(a.split(".")[-1] if "." in a else a for a in apps))
    return ", ".join(seen[:4]) + (f" and {len(seen) - 4} more" if len(seen) > 4 else "")


def run(a: dict, *, env: Env, config: dict, save, emit, confirm, dnd=None) -> str:
    """Do one layout action. config: the loaded config dict; save(layouts_dict) writes it back; emit(ev, data) talks to
    the bar; confirm(summary) asks the user; dnd(bool) switches Do Not Disturb (focus layouts)."""
    op = a.get("op")
    store = dict(config.get(KEY) or {})

    def say(text: str, title: str = "Layouts", icon: str = "dashboard") -> str:
        emit("card", {"type": "info", "icon": icon, "title": title, "text": text})
        emit("say", text)
        return text

    if op == "list":
        if not store:
            return say("No layouts saved yet. Arrange your windows and say \"save this layout as coding\".")
        rows = [f"{n} ({len(v.get('windows', []))} windows)" for n, v in sorted(store.items())]
        return say("; ".join(rows))
    if op == "focus_off":
        if dnd:
            try:
                dnd(False)
            except Exception as e:  # noqa: BLE001
                return say(f"Couldn't switch Do Not Disturb off: {e}")
        return say("Focus mode is off.", "Focus mode", "visibility")
    name = layout_name(a.get("name", ""))
    if op == "save":
        if not name:
            return say("What should I call it? Say \"save this layout as coding\".")
        lay = capture(env, focus=name.startswith("focus"))
        if not lay["windows"]:
            return say("I couldn't see any windows to save on this desktop.")
        if name in store and not confirm(f"Replace the saved {name} layout with what is open now?"):
            return say("Kept the old layout.")
        store[name] = lay
        save(store)
        n = len(lay["windows"])
        return say(f"Saved {n} window{'s' if n != 1 else ''} as the {name} layout: {_names([w['app'] for w in lay['windows']])}.",
                   f"Saved {name}")
    if op == "delete":
        if name not in store:
            return say(f"There is no {name} layout.")
        if not confirm(f"Delete the saved {name} layout?"):
            return say("Kept it.")
        store.pop(name)
        save(store)
        return say(f"Deleted the {name} layout.")
    if op == "restore":
        lay = store.get(name)
        if not lay and a.get("focus") and name in ("", "focus"):
            lay = None
        if not lay:
            if a.get("focus"):  # no arrangement saved: focus mode is still Do Not Disturb
                if dnd:
                    try:
                        dnd(True)
                    except Exception:  # noqa: BLE001
                        pass
                return say(f"No {name or 'focus'} layout saved yet, so I only silenced notifications. Arrange your windows "
                           f"and say \"save this as focus mode for {name.removeprefix('focus').strip() or 'writing'}\".",
                           "Focus mode", "visibility")
            near = [n for n in store if name in n or n in name]
            hint = f" Did you mean {near[0]}?" if near else (f" You have: {', '.join(sorted(store))}." if store else "")
            return say(f"I don't have a {name} layout.{hint}")
        r = restore(env, lay)
        if lay.get("focus") and dnd:
            try:
                dnd(True)
            except Exception:  # noqa: BLE001
                pass
        parts = [f"{r['placed']} window{'s' if r['placed'] != 1 else ''} in place"]
        if r["launched"]:
            parts.append(f"started {_names(r['launched'])}")
        if r["missing"]:
            parts.append(f"couldn't open {_names(r['missing'])}")
        if r["misplaced"]:
            parts.append(f"couldn't position {_names(r['misplaced'])}")
        head = "Focus mode" if lay.get("focus") else f"{name.capitalize()} layout"
        return say(f"{head}: " + ", ".join(parts) + ".", head, "visibility" if lay.get("focus") else "dashboard")
    return say("I didn't get that layout request.")
