"""Hyprland desktop: screenshots, windows, pointer and keyboard (grim, hyprctl, ydotool), opening things."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import sys
import subprocess
import time

from PIL import Image, ImageDraw

HOME = os.path.expanduser("~")
IMG_W = 1568  # Claude's long-edge limit: wider images are scaled down and its coordinates drift


def run(*cmd: str, input: bytes | None = None, check: bool = True) -> str:
    p = subprocess.run(cmd, input=input, capture_output=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd[0]}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout.decode(errors="replace")


def hypr(*args: str):
    return json.loads(run("hyprctl", *args, "-j"))


def dispatch(lua: str) -> None:
    out = run("hyprctl", "dispatch", lua).strip()
    if not out.startswith("ok"):
        raise RuntimeError(f"hyprctl: {out}")


# ---------------------------------------------------------------- screen

class Screen:
    """The focused monitor in layout points, and the image Claude sees of it.

    A very wide monitor (an ultrawide) squeezed into one image leaves buttons and text too small to read, so it is
    cut into a left and a right half stacked one above the other: twice the detail, still one image and one set of
    coordinates. GAP is the divider strip between the halves."""

    GAP = 6

    def __init__(self) -> None:
        mons = hypr("monitors")
        m = next((m for m in mons if m.get("focused")), mons[0])
        self.name = m["name"]
        self.x, self.y = m["x"], m["y"]
        self.w = round(m["width"] / m["scale"])
        self.h = round(m["height"] / m["scale"])
        self.split = self.w / self.h > 2.2
        if self.split:
            self.hw = self.w / 2
            self.k = min(IMG_W / self.hw, (IMG_W - self.GAP) / (2 * self.h))
            self.iw = round(self.hw * self.k)
            self.hh = round(self.h * self.k)
            self.ih = 2 * self.hh + self.GAP
        else:
            self.hw = self.w
            self.k = min(IMG_W / self.w, IMG_W / self.h)
            self.iw, self.hh = round(self.w * self.k), round(self.h * self.k)
            self.ih = self.hh

    def layout_desc(self) -> str:
        if self.split:
            return (f"The screenshot is {self.iw}x{self.ih} px and shows the very wide monitor CUT IN TWO: the top part "
                    f"(y 0-{self.hh - 1}) is the LEFT half of the screen, the bottom part (y {self.hh + self.GAP}-"
                    f"{self.ih - 1}, below the red divider) is the RIGHT half. A window across the middle appears in "
                    f"both parts. Give coordinates in the screenshot as it is; they are mapped back for you.")
        return f"The screenshot is {self.iw}x{self.ih} px."

    def to_layout(self, x: float, y: float) -> tuple[int, int]:
        """Screenshot pixel -> absolute layout point."""
        if not (0 <= x < self.iw and 0 <= y < self.ih):
            raise ValueError(f"point {x},{y} is outside the {self.iw}x{self.ih} screenshot")
        dx = 0.0
        if self.split:
            if y >= self.hh + self.GAP:
                y, dx = y - self.hh - self.GAP, self.hw
            elif y >= self.hh:
                y = self.hh - 1  # on the divider: the bottom edge of the left half
        return round(self.x + dx + (x + 0.5) / self.k), round(self.y + (y + 0.5) / self.k)

    def to_image(self, lx: float, ly: float) -> tuple[int, int]:
        """Absolute layout point -> screenshot pixel."""
        rx, ry = lx - self.x, ly - self.y
        if self.split and rx >= self.hw:
            return round((rx - self.hw) * self.k), round(self.hh + self.GAP + ry * self.k)
        return round(rx * self.k), round(ry * self.k)

    def boxes(self, lx: float, ly: float, lw: float, lh: float) -> list[list[int]]:
        """A layout rectangle as screenshot rectangles [x, y, w, h], one per half it shows in (largest first)."""
        rx, ry = lx - self.x, ly - self.y
        parts = [(0.0, self.hw, 0)] + ([(self.hw, self.w, self.hh + self.GAP)] if self.split else [])
        out = []
        for x0, x1, oy in parts:
            a, b = max(rx, x0), min(rx + lw, x1)
            t, u = max(ry, 0), min(ry + lh, self.h)
            if b > a and u > t:
                out.append([round((a - x0) * self.k), round(oy + t * self.k), round((b - a) * self.k),
                            round((u - t) * self.k)])
        return sorted(out, key=lambda r: -r[2] * r[3])

    def shot(self) -> str:
        """JPEG base64 of the monitor as the model sees it, our own bar blacked out."""
        # Raw capture at full size and scaling here is ~4x faster than grim's own -s scaling and PNG encoding.
        raw = subprocess.run(["grim", "-o", self.name, "-t", "ppm", "-"], capture_output=True, check=True).stdout
        full = Image.open(io.BytesIO(raw)).convert("RGB")
        fw, fh = round(self.w * self.k), self.hh
        if full.size != (fw, fh):
            full = full.resize((fw, fh), Image.BILINEAR, reducing_gap=2.0)
        if self.split:
            im = Image.new("RGB", (self.iw, self.ih), (230, 40, 40))
            im.paste(full.crop((0, 0, self.iw, fh)), (0, 0))
            im.paste(full.crop((fw - self.iw, 0, fw, fh)), (0, self.hh + self.GAP))
        else:
            im = full
        d = ImageDraw.Draw(im)
        for lyr in own_layers(self.name):
            for x, y, w, h in self.boxes(lyr["x"], lyr["y"], lyr["w"], lyr["h"]):
                d.rectangle([x, y, x + w, y + h], fill=(0, 0, 0))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        return base64.b64encode(buf.getvalue()).decode()

    def windows(self) -> list[dict]:
        out = []
        for c in hypr("clients"):
            if not c.get("mapped") or c.get("hidden"):
                continue
            bx = self.boxes(*c["at"], *c["size"])
            out.append({
                "id": c["address"], "app": c["class"], "title": c["title"][:90],
                "box": bx[0] if bx else None, **({"box2": bx[1]} if len(bx) > 1 else {}),
                "workspace": c["workspace"]["name"], "focused": c.get("focusHistoryID") == 0,
            })
        return out


# The bar's visible pieces in layout points ({"x","y","w","h"}), reported by the bar itself. Its layer is much taller
# than what it draws (a fixed size keeps it from jumping), so blacking out the whole layer would hide real windows.
OWN_RECTS: list[dict] | None = None


def own_layers(output: str) -> list[dict]:
    if OWN_RECTS is not None:
        return OWN_RECTS
    try:
        levels = hypr("layers")[output]["levels"]
    except Exception:  # noqa: BLE001
        return []
    return [l for lv in levels.values() for l in lv if l.get("namespace") == "nimbus"]


# ---------------------------------------------------------------- input

KEYCODES = {
    "esc": 1, "escape": 1, "backspace": 14, "tab": 15, "enter": 28, "return": 28, "ctrl": 29, "control": 29,
    "shift": 42, "alt": 56, "space": 57, "capslock": 58, "delete": 111, "del": 111, "home": 102, "up": 103,
    "pageup": 104, "left": 105, "right": 106, "end": 107, "down": 108, "pagedown": 109, "insert": 110,
    "super": 125, "win": 125, "meta": 125, "cmd": 125, "rightshift": 54, "rightctrl": 97, "rightalt": 100,
    "mute": 113, "volumedown": 114, "volumeup": 115, "playpause": 164, "nextsong": 163, "previoussong": 165,
    "f11": 87, "f12": 88,
}
for _i in range(1, 11):
    KEYCODES[f"f{_i}"] = 58 + _i
for _row, _first in (("1234567890", 2), ("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    for _i, _c in enumerate(_row):
        KEYCODES[_c] = _first + _i
for _c, _code in (("-", 12), ("=", 13), ("[", 26), ("]", 27), (";", 39), ("'", 40), ("`", 41), ("\\", 43),
                  (",", 51), (".", 52), ("/", 53), ("minus", 12), ("plus", 13), ("equal", 13), ("comma", 51),
                  ("period", 52), ("slash", 53)):
    KEYCODES[_c] = _code


class Hands:
    """Drive-mode input. Knows where it left the pointer and when it pressed Esc."""

    def __init__(self, dry: bool) -> None:
        self.dry = dry
        self.at: tuple[int, int] | None = None
        self.moved = 0.0
        self.esc_at = 0.0
        self.held: list[int] = []

    def move(self, lx: int, ly: int) -> None:
        self.at, self.moved = (lx, ly), time.time()
        if not self.dry:
            dispatch(f"hl.dsp.cursor.move({{x={lx},y={ly}}})")
            # A warp is not motion: X11 (XWayland) apps such as Spotify ignore a click that comes without real
            # pointer movement first. A 1 px wiggle through the input device makes them see the pointer arrive.
            run("ydotool", "mousemove", "-x", "1", "-y", "0", check=False)
            run("ydotool", "mousemove", "-x", "-1", "-y", "0", check=False)
            time.sleep(0.03)
            self.moved = time.time()

    def click(self, button: str = "left", count: int = 1) -> None:
        if self.dry:
            return
        n = {"left": 0, "right": 1, "middle": 2}.get(button, 0)
        for i in range(count):
            run("ydotool", "click", f"0x{0x40 | n:02X}")  # press
            time.sleep(0.03)
            run("ydotool", "click", f"0x{0x80 | n:02X}")  # release
            if i + 1 < count:
                time.sleep(0.07)  # inside every toolkit's double-click window

    def button(self, down: bool) -> None:
        if not self.dry:
            run("ydotool", "click", "0x40" if down else "0x80")

    def keys(self, combo: str) -> None:
        names = [k.strip().lower() for k in re.split(r"\+(?!$)", combo) if k.strip()]
        codes = []
        for k in names:
            if k not in KEYCODES:
                raise ValueError(f"unknown key {k!r}")
            codes.append(KEYCODES[k])
        if 1 in codes:
            self.esc_at = time.time()
        if self.dry:
            return
        seq = [f"{c}:1" for c in codes] + [f"{c}:0" for c in reversed(codes)]
        run("ydotool", "key", *seq)

    def type(self, text: str) -> None:
        if self.dry:
            return
        if all(c in KEYCODES or c.isascii() and c.isprintable() or c in "\n\t" for c in text):
            run("ydotool", "type", "-d", "4", "-H", "4", "--", text)
        else:  # Hindi, emoji: paste
            subprocess.run(["wl-copy"], input=text.encode(), check=True)
            time.sleep(0.08)
            run("ydotool", "key", "29:1", "47:1", "47:0", "29:0")

    def scroll(self, notches: int) -> None:
        if not self.dry and notches:
            # ydotool wheel: positive y scrolls up; our notches are positive down.
            run("ydotool", "mousemove", "-w", "-x", "0", "-y", str(-notches))

    def stroke(self, pts: list[tuple[int, int]], button: int = 0) -> None:
        """Press, drag through every point (filling gaps so paint apps get a smooth line), release."""
        if self.dry or not pts:
            return
        self.move(*pts[0])
        time.sleep(0.03)
        run("ydotool", "click", f"0x{0x40 | button:02X}")
        try:
            last = pts[0]
            for p in pts[1:]:
                steps = max(1, int(max(abs(p[0] - last[0]), abs(p[1] - last[1])) // 12))
                for i in range(1, steps + 1):
                    x = round(last[0] + (p[0] - last[0]) * i / steps)
                    y = round(last[1] + (p[1] - last[1]) * i / steps)
                    dispatch(f"hl.dsp.cursor.move({{x={x},y={y}}})")
                last = p
            self.at, self.moved = last, time.time()
        finally:
            time.sleep(0.02)
            run("ydotool", "click", f"0x{0x80 | button:02X}")

    def release(self) -> None:
        if not self.dry:
            for c in reversed(self.held):
                run("ydotool", "key", f"{c}:0", check=False)
            self.held.clear()


# ---------------------------------------------------------------- open

def desktop_apps() -> list[tuple[str, list[str]]]:
    dirs = [os.path.join(HOME, ".local/share/applications")] + [
        os.path.join(d, "applications") for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")]
    seen, apps = set(), []
    for d in dirs:
        try:
            files = os.listdir(d)
        except OSError:
            continue
        for f in files:
            if not f.endswith(".desktop") or f in seen:
                continue
            seen.add(f)
            stem = f[:-8]
            names = [stem.lower(), stem.split(".")[-1].lower()]
            try:
                txt = open(os.path.join(d, f), errors="replace").read()
            except OSError:
                continue
            main = txt.split("\n[", 1)[0]
            if re.search(r"^NoDisplay=true", main, re.M):
                continue
            for k in ("Name", "GenericName"):
                m = re.search(rf"^{k}=(.+)$", main, re.M)
                if m:
                    names.append(m.group(1).strip().lower())
            apps.append((stem, names))
    return apps


FOLDERS = {"downloads": "DOWNLOAD", "download": "DOWNLOAD", "documents": "DOCUMENTS", "desktop": "DESKTOP",
           "pictures": "PICTURES", "photos": "PICTURES", "music": "MUSIC", "videos": "VIDEOS", "home": "HOME"}


def open_command(target: str) -> str:
    t = target.strip().strip('"')
    low = t.lower().removesuffix(" folder").removeprefix("my ").strip()
    if "://" in t or re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", t):
        url = t if "://" in t else "https://" + t
        return f"xdg-open '{url}'"
    if low in FOLDERS:
        return f'xdg-open "$(xdg-user-dir {FOLDERS[low]})"'
    if t.startswith(("/", "~/")):
        return f"xdg-open '{os.path.expanduser(t)}'"
    want = {"files": "dolphin", "file manager": "dolphin", "browser": "google chrome", "chrome": "google chrome",
            "terminal": "kitty"}.get(low, low)
    apps = desktop_apps()
    for stem, names in apps:
        if want in names:
            return f"gtk-launch '{stem}'"
    for stem, names in apps:
        if any(want in n for n in names[:4]):
            return f"gtk-launch '{stem}'"
    raise ValueError(f"no app, folder or link called {t!r}")


def hypr_exec(cmd: str) -> None:
    q = cmd.replace("\\", "\\\\").replace('"', '\\"')
    dispatch(f'hl.dsp.exec_cmd("{q}")')




def switch_workspace(n: int) -> str:
    """Workspace / virtual desktop N on whatever desktop this is."""
    import shutil
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        r = subprocess.run(["hyprctl", "dispatch", f'hl.dsp.focus({{workspace="{n}"}})'], capture_output=True, text=True)
        if r.stdout.strip() != "ok":  # older Hyprland: classic dispatcher
            r = subprocess.run(["hyprctl", "dispatch", "workspace", str(n)], capture_output=True, text=True)
    elif os.environ.get("SWAYSOCK"):
        r = subprocess.run(["swaymsg", "workspace", "number", str(n)], capture_output=True, text=True)
    elif shutil.which("niri") and os.environ.get("NIRI_SOCKET"):
        r = subprocess.run(["niri", "msg", "action", "focus-workspace", str(n)], capture_output=True, text=True)
    elif shutil.which("wmctrl"):
        r = subprocess.run(["wmctrl", "-s", str(n - 1)], capture_output=True, text=True)
    elif shutil.which("qdbus") or shutil.which("qdbus6"):
        q = shutil.which("qdbus6") or shutil.which("qdbus")
        r = subprocess.run([q, "org.kde.KWin", "/KWin", "setCurrentDesktop", str(n)], capture_output=True, text=True)
    else:
        return f"FAILED: no way to switch workspaces found on this desktop"
    return "ok" if r.returncode == 0 else f"FAILED: {(r.stdout + r.stderr).strip()[:200]}"


# ---------------------------------------------------------------- windows, any desktop
# One shape for every desktop: {"address", "class", "title", "at": [x, y], "size": [w, h], "workspace", "recent"}
# (recent: 0 = the focused window, higher = longer ago). New code uses these instead of hyprctl directly.

def _session() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if os.environ.get("SWAYSOCK"):
        return "sway"
    if os.environ.get("DISPLAY") and shutil.which("wmctrl"):
        return "x11"
    return "unknown"


SESSION = _session()


def list_windows() -> list[dict]:
    if SESSION == "hyprland":
        return [{"address": c["address"], "class": c.get("class", ""), "title": c.get("title", ""), "at": c["at"],
                 "size": c["size"], "workspace": c["workspace"]["name"], "recent": c.get("focusHistoryID", 99)}
                for c in hypr("clients") if c.get("mapped")]
    if SESSION == "sway":
        tree = json.loads(subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True, text=True).stdout)
        out = []

        def walk(n, ws=""):
            if n.get("type") == "workspace":
                ws = n.get("name", "")
            if n.get("pid") and n.get("rect"):
                r = n["rect"]
                out.append({"address": str(n["id"]), "class": n.get("app_id") or (n.get("window_properties") or {}).get("class", ""),
                            "title": n.get("name") or "", "at": [r["x"], r["y"]], "size": [r["width"], r["height"]],
                            "workspace": ws, "recent": 0 if n.get("focused") else 50})
            for k in n.get("nodes", []) + n.get("floating_nodes", []):
                walk(k, ws)
        walk(tree)
        return out
    if SESSION == "x11":
        active = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True).stdout.strip() \
            if shutil.which("xdotool") else ""
        out = []
        for line in subprocess.run(["wmctrl", "-lGx"], capture_output=True, text=True).stdout.splitlines():
            p = line.split(None, 8)
            if len(p) < 8:
                continue
            wid, ws, x, y, w, h, cls = p[0], p[1], *map(int, p[2:6]), p[6]
            out.append({"address": wid, "class": cls.split(".")[-1], "title": p[8] if len(p) > 8 else "", "at": [x, y],
                        "size": [w, h], "workspace": ws, "recent": 0 if active and int(wid, 16) == int(active) else 50})
        return out
    if SESSION == "windows":
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        fg, out = u.GetForegroundWindow(), []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            if u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd):
                t = ctypes.create_unicode_buffer(512)
                u.GetWindowTextW(hwnd, t, 512)
                c = ctypes.create_unicode_buffer(256)
                u.GetClassNameW(hwnd, c, 256)
                r = wintypes.RECT()
                u.GetWindowRect(hwnd, ctypes.byref(r))
                out.append({"address": str(hwnd), "class": c.value, "title": t.value, "at": [r.left, r.top],
                            "size": [r.right - r.left, r.bottom - r.top], "workspace": "",
                            "recent": 0 if hwnd == fg else 50})
            return True
        u.EnumWindows(cb, 0)
        return out
    return []


def focus_window(address: str) -> None:
    if SESSION == "hyprland":
        dispatch(f'hl.dsp.focus({{window="address:{address}"}})')
    elif SESSION == "sway":
        subprocess.run(["swaymsg", f"[con_id={address}]", "focus"], capture_output=True)
    elif SESSION == "x11":
        subprocess.run(["wmctrl", "-ia", address], capture_output=True)
    elif SESSION == "windows":
        import ctypes
        u = ctypes.windll.user32
        u.ShowWindow(int(address), 9)  # SW_RESTORE
        u.SetForegroundWindow(int(address))


def active_window() -> dict | None:
    ws = list_windows()
    return min(ws, key=lambda w: w["recent"]) if ws else None
