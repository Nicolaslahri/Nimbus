"""Desktop access: screenshots, windows, pointer and keyboard, opening things.

Linux: grim, hyprctl and ydotool (Hyprland), plus sway/X11 helpers for windows. Windows: ctypes (user32 SendInput,
EnumDisplayMonitors) and Pillow's ImageGrab; the Windows-only imports live inside functions so Linux never loads them."""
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

import vision

HOME = os.path.expanduser("~")
IMG_W = 1568  # Claude's long-edge limit: wider images are scaled down and its coordinates drift
WIN = sys.platform == "win32"


def run(*cmd: str, input: bytes | None = None, check: bool = True, timeout: float = 20) -> str:
    """Run a helper program. A hung helper (a frozen compositor socket, a stuck ydotoold) must not freeze a task."""
    try:
        p = subprocess.run(cmd, input=input, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{cmd[0]} did not answer in {timeout:g} s") from None
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd[0]}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout.decode(errors="replace")


def hypr(*args: str):
    if WIN:
        return _win_hypr(*args)
    return json.loads(run("hyprctl", *args, "-j"))


def dispatch(lua: str) -> None:
    if WIN:
        return _win_dispatch(lua)
    out = run("hyprctl", "dispatch", lua).strip()
    if not out.startswith("ok"):
        raise RuntimeError(f"hyprctl: {out}")


# ---------------------------------------------------------------- screen

_MOD_NAMES = {"ctrl", "control", "shift", "alt", "super", "win", "meta", "cmd", "command", "lctrl", "rctrl",
              "lshift", "rshift", "lalt", "ralt", "leftctrl", "leftshift", "leftalt", "lwin", "rwin"}


_KEY_WORDS = {"page down": "pagedown", "page up": "pageup", "caps lock": "capslock", "num lock": "numlock",
              "scroll lock": "scrolllock", "print screen": "printscreen", "pgdn": "pagedown", "pgup": "pageup",
              "escape key": "esc", "enter key": "enter", "return key": "enter", "space bar": "space",
              "back space": "backspace", "windows key": "super"}


def _norm_key(k) -> str:
    """'Page Down', 'left arrow', 'arrow-left', 'page_down' -> 'pagedown', 'left', 'left', 'pagedown'.  # winfix-r2:apps-keys"""
    k = str(k).strip().lower()
    if len(k) <= 1:
        return k
    n = re.sub(r"[\s_-]+", " ", k).strip()
    n = re.sub(r"^(\w+) arrow$|^arrow (\w+)$", lambda m: m.group(1) or m.group(2), n)
    n = _KEY_WORDS.get(n, n)
    return n.replace(" ", "") if " " in n else n


def split_combo(combo) -> list[str]:
    """Key names from what the model wrote: 'ctrl+shift+t', 'shift down', 'down shift', 'ctrl, c', ['ctrl','c'].
    Modifiers go first so 'down shift' presses like 'shift+down'. A lone '+' stays a key."""
    if isinstance(combo, (list, tuple)):
        parts = [str(k) for k in combo]
    else:
        combo = str(combo).strip()
        if "+" in combo:
            parts = re.split(r"\+(?!$)", combo)
        else:
            combo = re.sub(r"\b(\w+) arrow\b|\barrow (left|right|up|down)\b", lambda m: m.group(1) or m.group(2), combo, flags=re.I)
            combo = re.sub(r"\bpage (up|down)\b", lambda m: "page" + m.group(1), combo, flags=re.I)  # winfix-r2:apps-keys
            whole = re.sub(r"[\s_-]+", "", combo.lower())
            parts = [whole] if whole in ("pagedown", "pageup", "capslock", "numlock", "scrolllock", "printscreen") \
                else re.split(r"[\s,]+", combo)
    names = [_norm_key(k) for k in parts if k.strip()]
    mods = [k for k in names if k in _MOD_NAMES]
    return mods + [k for k in names if k not in _MOD_NAMES] if len(names) > 1 else names


class Screen:
    """The focused monitor in layout points, and the image Claude sees of it.

    A very wide monitor (an ultrawide) squeezed into one image leaves buttons and text too small to read, so it is
    cut into a left and a right half stacked one above the other: twice the detail, still one image and one set of
    coordinates. GAP is the divider strip between the halves."""

    GAP = 6

    def __init__(self, edge: int | None = None) -> None:
        edge = edge or IMG_W  # the long edge of the picture; a model that reads small pictures can ask for less
        if WIN:
            # DPI-aware, so these are physical pixels: the same units SendInput and ImageGrab use (scale is 1).
            self.name, self.x, self.y, self.w, self.h = _win_focused_monitor()
        elif sys.platform == "darwin":
            import macsys
            self.name, self.x, self.y, self.w, self.h = macsys.main_display()
        else:
            mons = hypr("monitors")
            m = next((m for m in mons if m.get("focused")), mons[0])
            self.name = m["name"]
            self.x, self.y = m["x"], m["y"]
            self.w = round(m["width"] / m["scale"])
            self.h = round(m["height"] / m["scale"])
        self.edge = edge
        self.cache = vision.FrameCache()
        self.stats: dict = {}  # what the last shot() cost: capture_ms, shrink_ms, encode_ms, bytes, same
        self.split = self.w / self.h > 2.2
        if self.split:
            self.hw = self.w / 2
            self.k = min(edge / self.hw, (edge - self.GAP) / (2 * self.h))
            self.iw = round(self.hw * self.k)
            self.hh = round(self.h * self.k)
            self.ih = 2 * self.hh + self.GAP
        else:
            self.hw = self.w
            self.k = min(edge / self.w, edge / self.h)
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
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            raise ValueError(f"point {x!r},{y!r} is not a pair of numbers") from None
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

    def shot(self, keep: list | None = None) -> str:
        """JPEG base64 of the monitor as the model sees it, our own bar blacked out. `keep`: layout rectangles
        [x, y, w, h] to leave visible; the rest of the screen is painted flat grey (it costs next to nothing to
        send, and every coordinate stays valid). self.stats has the timings of this call."""
        return self.shot_ex(keep)[0]

    def shot_ex(self, keep: list | None = None) -> tuple[str, dict]:
        """shot() plus its stats. When the screen is pixel-identical to the previous call the cached JPEG comes
        back (stats["same"] is True) without shrinking or encoding again."""
        t0 = time.perf_counter()
        # Raw capture at full size and scaling here is ~4x faster than grim's own -s scaling and PNG encoding.
        sig = None
        if WIN:
            import win_capture
            full = win_capture.grab((self.x, self.y, self.x + self.w, self.y + self.h))
        else:
            raw = subprocess.run(["grim", "-o", self.name, "-t", "ppm", "-"], capture_output=True, check=True, timeout=15).stdout
            layers = [(l["x"], l["y"], l["w"], l["h"]) for l in own_layers(self.name)]
            sig = vision.signature(raw, (layers, keep, self.iw, self.ih))
            hit = self.cache.get(sig)
            if hit:
                self.stats = {"capture_ms": round((time.perf_counter() - t0) * 1000, 1), "shrink_ms": 0, "encode_ms": 0,
                              "bytes": len(hit) * 3 // 4, "same": True, "size": [self.iw, self.ih]}
                return hit, self.stats
            full = vision.ppm_image(raw)
        t1 = time.perf_counter()
        fw, fh = round(self.w * self.k), self.hh
        if full.size != (fw, fh):
            full = vision.resize_parallel(full, (fw, fh))
        if self.split:
            im = Image.new("RGB", (self.iw, self.ih), (230, 40, 40))
            im.paste(full.crop((0, 0, self.iw, fh)), (0, 0))
            im.paste(full.crop((fw - self.iw, 0, fw, fh)), (0, self.hh + self.GAP))
        else:
            im = full
        if keep:
            keep_px = [b for r in keep for b in self.boxes(*r)]
            if keep_px:
                clear = Image.new("L", im.size, 0)
                cd = ImageDraw.Draw(clear)
                for x, y, w, h in keep_px:
                    cd.rectangle([x, y, x + w, y + h], fill=255)
                im = Image.composite(im, Image.new("RGB", im.size, (58, 58, 58)), clear)
        d = ImageDraw.Draw(im)
        for lyr in own_layers(self.name):
            for x, y, w, h in self.boxes(lyr["x"], lyr["y"], lyr["w"], lyr["h"]):
                d.rectangle([x, y, x + w, y + h], fill=(0, 0, 0))
        try:  # password managers and banking pages are painted black before the picture leaves this function
            import action_guard
            action_guard.mask(im, self.windows())
        except Exception:  # noqa: BLE001  (no window list: the picture is still useful)
            pass
        t2 = time.perf_counter()
        data = vision.encode_jpeg(im)
        out = vision.b64(data)
        t3 = time.perf_counter()
        if sig is not None:
            self.cache.put(sig, out)
        self.stats = {"capture_ms": round((t1 - t0) * 1000, 1), "shrink_ms": round((t2 - t1) * 1000, 1),
                      "encode_ms": round((t3 - t2) * 1000, 1), "bytes": len(data), "same": False,
                      "size": [self.iw, self.ih]}
        return out, self.stats

    _full: tuple | None = None
    _full_dir: str = ""     # one folder and file per process: a Screen is made per task, the 20 MB grab must not pile up

    def grab_full(self, max_age: float = 1.0) -> tuple[str, int] | None:
        """The monitor at full resolution as a file for the GPU reader: (path, width in px), or None. The model's
        screenshot is shrunk to ~1400 px, which loses small text; the GPU reads the real pixels in the same time.
        A grab younger than max_age seconds is reused. The file is overwritten by the next grab."""
        now = time.time()
        last = Screen._full
        if last and now - last[0] < max_age and last[3] == self.name and os.path.isfile(last[1]):
            return last[1], last[2]
        try:
            import tempfile
            raw = b""
            if WIN:
                import win_capture
                im, ext = win_capture.grab((self.x, self.y, self.x + self.w, self.y + self.h)), ".bmp"
            else:
                raw = subprocess.run(["grim", "-o", self.name, "-t", "ppm", "-"], capture_output=True, check=True,
                                     timeout=15).stdout
                im, ext = vision.ppm_image(raw), ".ppm"
            if not Screen._full_dir:
                Screen._full_dir = tempfile.mkdtemp(prefix="nimbus-ocr-")
            path = os.path.join(Screen._full_dir, "screen" + ext)
            if raw[:2] == b"P6":
                with open(path, "wb") as f:
                    f.write(raw)            # grim's own bytes: no re-encode
            else:
                im.save(path)
        except Exception:  # noqa: BLE001
            return None
        Screen._full = (now, path, im.size[0], self.name)
        return path, im.size[0]

    def windows(self) -> list[dict]:
        out = []
        if WIN:
            for w in list_windows():
                bx = self.boxes(*w["at"], *w["size"])
                out.append({"id": w["address"], "app": w.get("app") or w["class"], "title": w["title"][:90],
                            "box": bx[0] if bx else None, **({"box2": bx[1]} if len(bx) > 1 else {}),
                            "workspace": w["workspace"], "focused": w["recent"] == 0})
            return out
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


def grab_region(geo: str) -> Image.Image:
    """A screen region as an RGB image; `geo` is grim's "x,y WxH" in layout points. Same call on every platform."""
    if sys.platform == "darwin":
        import macsys
        m = re.match(r"\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)", geo)
        if not m:
            raise ValueError(f"bad region {geo!r}")
        return macsys.grab_region(*map(int, m.groups()))
    if WIN:
        import win_capture
        m = re.match(r"\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)", geo)
        if not m:
            raise ValueError(f"bad region {geo!r}")
        x, y, w, h = map(int, m.groups())
        return win_capture.grab((x, y, x + w, y + h))
    raw = subprocess.run(["grim", "-g", geo, "-t", "ppm", "-"], capture_output=True, check=True, timeout=15).stdout
    return Image.open(io.BytesIO(raw)).convert("RGB")


# The bar's visible pieces in layout points ({"x","y","w","h"}), reported by the bar itself. Its layer is much taller
# than what it draws (a fixed size keeps it from jumping), so blacking out the whole layer would hide real windows.
OWN_RECTS: list[dict] | None = None


def own_layers(output: str) -> list[dict]:
    if OWN_RECTS is not None:
        return OWN_RECTS
    if WIN:  # the Windows bar hides itself from screen capture (WDA_EXCLUDEFROMCAPTURE), nothing to black out
        return []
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


_REAL_INPUT = ("move", "click", "button", "keys", "type", "scroll", "hscroll", "stroke")


def _yielding(cls):
    """Every method that sends real pointer or key input first lets the user finish with the mouse (takeover.MouseWatch
    sets `before_input`). Nothing else waits: thinking, shell, API and browser-extension steps never come through here.
    A button release never waits (the button must not stay down under the user's hand), nor does anything while we hold
    a button. If the user moved the pointer since we placed it, a click/press/scroll first goes back to our own spot."""
    import functools

    raw_move = cls.__dict__.get("move")

    def wrap(name, fn):
        @functools.wraps(fn)
        def inner(self, *a, **k):
            hook = getattr(self, "before_input", None)
            if hook and not self.dry:
                releasing = name == "button" and not (a[0] if a else k.get("down", True))
                if not releasing and not getattr(self, "_btn_held", False):
                    displaced = hook()
                    if displaced and name in ("click", "button", "scroll", "hscroll") and self.at and raw_move:
                        raw_move(self, *self.at)
            if name == "button" and not self.dry:
                self._btn_held = bool(a[0] if a else k.get("down", True))
            return fn(self, *a, **k)
        return inner
    for name in _REAL_INPUT:
        if name in cls.__dict__:
            setattr(cls, name, wrap(name, cls.__dict__[name]))
    return cls


@_yielding
class Hands:
    """Drive-mode input. Knows where it left the pointer and when it pressed Esc."""

    def __init__(self, dry: bool) -> None:
        self.dry = dry
        self.at: tuple[int, int] | None = None
        self.moved = 0.0
        self.esc_at = 0.0
        self.held: list[int] = []
        self.before_input = None  # takeover.MouseWatch.yield_to_user: waits while the user is on the mouse
        self.on_move = None  # takeover.MouseWatch.note_agent_move: tells the watcher where we put the pointer

    def _note(self, x: int, y: int) -> None:
        if self.on_move:
            self.on_move(x, y)

    def move(self, lx: int, ly: int) -> None:
        self.at, self.moved = (lx, ly), time.time()
        self._note(lx, ly)
        if not self.dry:
            dispatch(f"hl.dsp.cursor.move({{x={lx},y={ly}}})")
            # A warp is not motion: X11 (XWayland) apps such as Spotify ignore a click that comes without real
            # pointer movement first. A 1 px wiggle through the input device makes them see the pointer arrive.
            run("ydotool", "mousemove", "-x", "1", "-y", "0", check=False)
            run("ydotool", "mousemove", "-x", "-1", "-y", "0", check=False)
            time.sleep(0.03)
            self.moved = time.time()
            self._note(lx, ly)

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
        names = split_combo(combo)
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
            run("ydotool", "type", "-d", "4", "-H", "4", "--", text, timeout=20 + len(text) * 0.03)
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
                steps = max(1, int(max(abs(p[0] - last[0]), abs(p[1] - last[1])) // 24))
                for i in range(1, steps + 1):
                    x = round(last[0] + (p[0] - last[0]) * i / steps)
                    y = round(last[1] + (p[1] - last[1]) * i / steps)
                    dispatch(f"hl.dsp.cursor.move({{x={x},y={y}}})")
                    self._note(x, y)
                last = p
            self.at, self.moved = last, time.time()
        finally:
            time.sleep(0.02)
            run("ydotool", "click", f"0x{0x80 | button:02X}")

    def release(self) -> None:
        self._btn_held = False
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
                txt = open(os.path.join(d, f), encoding="utf-8", errors="replace").read()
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


_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_WIN_SHELLY = re.compile(r'["&|<>^%`\x00-\x1f\x7f]')   # anything cmd.exe would treat as syntax inside `start "" "<x>"`


def _sh_single(s: str) -> str:
    """s as one POSIX single-quoted word: a ' inside it cannot end the quote (hypr_exec runs the line through sh)."""
    return "'" + s.replace("'", "'\\''") + "'"


def _url_arg(url: str) -> str:
    """A URL as `'...'` for the xdg-open line. A ' is %27 and a space %20 (same URL, cannot close the quote);
    control characters are refused, they are never part of a link a person says or a page links to."""
    if _CTRL.search(url):
        raise ValueError(f"not a link I can open: {url[:40]!r}")
    return "'" + url.replace("'", "%27").replace(" ", "%20") + "'"


_NOT_AN_APP = frozenset("us me you him her them it its that this there here one thing something stuff".split())


def open_command(target: str) -> str:
    if WIN:
        return _win_open_command(target)
    if sys.platform == "darwin":
        import macsys
        return macsys.open_command(target)
    t = target.strip().strip('"')
    if _CTRL.search(t):
        raise ValueError("not something I can open")
    low = t.lower().removesuffix(" folder").removeprefix("my ").strip()
    if "://" in t or re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", t):
        url = t if "://" in t else "https://" + t
        return f"xdg-open {_url_arg(url)}"
    if low in FOLDERS:
        return f'xdg-open "$(xdg-user-dir {FOLDERS[low]})"'
    if t.startswith(("/", "~/")):
        return f"xdg-open {_sh_single(os.path.expanduser(t))}"
    want = {"files": "dolphin", "file manager": "dolphin", "browser": "google chrome", "chrome": "google chrome",
            "terminal": "kitty"}.get(low, low)
    apps = desktop_apps()
    for stem, names in apps:
        if want in names:
            return f"gtk-launch {_sh_single(stem)}"
    # a loose match needs a real word to match: "us" is inside "music player" but names no app (Start us opened Spotify)
    if len(want) >= 3 and want not in _NOT_AN_APP:
        for stem, names in apps:
            if any((want in n if len(want) >= 4 else re.search(r"(?<![a-z0-9])" + re.escape(want), n)) for n in names[:4]):
                return f"gtk-launch {_sh_single(stem)}"
    raise ValueError(f"no app, folder or link called {t!r}")


def hypr_exec(cmd: str) -> None:
    if WIN:
        return _win_exec(cmd)
    if sys.platform == "darwin":
        subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    q = cmd.replace("\\", "\\\\").replace('"', '\\"')
    dispatch(f'hl.dsp.exec_cmd("{q}")')




def switch_workspace(n: int) -> str:
    """Workspace / virtual desktop N on whatever desktop this is."""
    if WIN:
        return _win_switch_desktop(n)
    import shutil
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        r = subprocess.run(["hyprctl", "dispatch", f'hl.dsp.focus({{workspace="{n}"}})'], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.stdout.strip() != "ok":  # older Hyprland: classic dispatcher
            r = subprocess.run(["hyprctl", "dispatch", "workspace", str(n)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif os.environ.get("SWAYSOCK"):
        r = subprocess.run(["swaymsg", "workspace", "number", str(n)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif shutil.which("niri") and os.environ.get("NIRI_SOCKET"):
        r = subprocess.run(["niri", "msg", "action", "focus-workspace", str(n)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif shutil.which("wmctrl"):
        r = subprocess.run(["wmctrl", "-s", str(n - 1)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif shutil.which("qdbus") or shutil.which("qdbus6"):
        q = shutil.which("qdbus6") or shutil.which("qdbus")
        r = subprocess.run([q, "org.kde.KWin", "/KWin", "setCurrentDesktop", str(n)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    else:
        return f"FAILED: no way to switch workspaces found on this desktop"
    return "ok" if r.returncode == 0 else f"FAILED: {(r.stdout + r.stderr).strip()[:200]}"


def switch_workspace_rel(rel: str) -> str:
    """Next / previous / other (the one before) workspace, relative to the one on screen."""
    if WIN:
        return "FAILED: relative workspaces are not built for Windows yet"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        ws = {"next": "e+1", "prev": "e-1", "other": "previous"}[rel]
        r = subprocess.run(["hyprctl", "dispatch", f'hl.dsp.focus({{workspace="{ws}"}})'], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.stdout.strip() != "ok":
            r = subprocess.run(["hyprctl", "dispatch", "workspace", ws], capture_output=True, text=True, encoding="utf-8", errors="replace")
    elif os.environ.get("SWAYSOCK"):
        r = subprocess.run(["swaymsg", "workspace", {"next": "next", "prev": "prev", "other": "back_and_forth"}[rel]],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    else:
        return "FAILED: no way to step workspaces found on this desktop"
    return "ok" if r.returncode == 0 else f"FAILED: {(r.stdout + r.stderr).strip()[:200]}"


# ---------------------------------------------------------------- windows, any desktop
# One shape for every desktop: {"address", "class", "title", "at": [x, y], "size": [w, h], "workspace", "recent"}
# (recent: 0 = the focused window, higher = longer ago). New code uses these instead of hyprctl directly.

def _session() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if os.environ.get("SWAYSOCK"):
        return "sway"
    if os.environ.get("DISPLAY") and shutil.which("wmctrl"):
        return "x11"
    return "unknown"


SESSION = _session()


def list_windows() -> list[dict]:
    if SESSION == "macos":
        import macsys
        return macsys.list_windows()
    if SESSION == "hyprland":
        return [{"address": c["address"], "class": c.get("class", ""), "title": c.get("title", ""), "at": c["at"],
                 "size": c["size"], "workspace": c["workspace"]["name"], "recent": c.get("focusHistoryID", 99)}
                for c in hypr("clients") if c.get("mapped")]
    if SESSION == "sway":
        tree = json.loads(subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout)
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
        active = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip() \
            if shutil.which("xdotool") else ""
        out = []
        for line in subprocess.run(["wmctrl", "-lGx"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.splitlines():
            p = line.split(None, 8)
            if len(p) < 8:
                continue
            wid, ws, x, y, w, h, cls = p[0], p[1], *map(int, p[2:6]), p[6]
            out.append({"address": wid, "class": cls.split(".")[-1], "title": p[8] if len(p) > 8 else "", "at": [x, y],
                        "size": [w, h], "workspace": ws, "recent": 0 if active and int(wid, 16) == int(active) else 50})
        return out
    if SESSION == "windows":
        import win_windows
        return win_windows.list_windows()
    return []


def focus_window(address: str) -> None:
    if SESSION == "macos":
        import macsys
        return macsys.focus_window(address)
    if SESSION == "hyprland":
        dispatch(f'hl.dsp.focus({{window="address:{address}"}})')
    elif SESSION == "sway":
        subprocess.run(["swaymsg", f"[con_id={address}]", "focus"], capture_output=True)
    elif SESSION == "x11":
        subprocess.run(["wmctrl", "-ia", address], capture_output=True)
    elif SESSION == "windows":
        import win_windows
        win_windows.focus(int(address))


def active_window() -> dict | None:
    ws = list_windows()
    return min(ws, key=lambda w: w["recent"]) if ws else None


OWN_CLASS = re.compile(r"^nimbus(?:$|[-_. ])", re.I)


def is_own_window(w: dict) -> bool:
    """Is this window Nimbus itself (its bar or overlay)? Words like "close this" never mean that."""
    if OWN_CLASS.match(str(w.get("class", ""))):
        return True
    if WIN:
        try:
            import winsys
            return winsys.window_pid(int(w["address"])) in own_pids()
        except Exception:  # noqa: BLE001
            return False
    return False


def target_window(windows: list[dict] | None = None) -> dict | None:
    """The window the user is looking at: the most recently focused one that is not Nimbus and not hidden away.
    "this", "it", "here" and an empty target all mean this window."""
    best = None
    for w in (windows if windows is not None else list_windows()):
        if is_own_window(w) or str(w.get("workspace", "")) == "special:minimized":
            continue
        if SESSION == "windows":
            try:
                import winsys
                if w.get("class") in winsys._SHELL_CLASSES:
                    continue
            except Exception:  # noqa: BLE001
                pass
        if best is None or w.get("recent", 99) < best.get("recent", 99):
            best = w
    return best


def focus_target_window() -> dict | None:
    """The window above, brought back to the keyboard if Nimbus's own window holds it, so keys and closes land there."""
    ws = list_windows()
    w = target_window(ws)
    cur = min(ws, key=lambda x: x.get("recent", 99)) if ws else None
    if w and cur and cur is not w and is_own_window(cur):
        focus_window(w["address"])
        time.sleep(0.1)
    return w


# ================================================================ Windows
# Everything below runs only on Windows. ctypes.wintypes and the Win32 structures are built on first use, so
# importing this module on Linux never touches them. Not tested on a real Windows machine yet.

_W = None


_DWM = None


def _dwm_frame(hwnd, rect) -> int:
    """DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS) into rect with explicit argtypes (HWND is pointer-sized).
    Returns the HRESULT, or -1 when dwmapi is unavailable; non-zero means rect was not filled."""
    global _DWM
    import ctypes
    from ctypes import wintypes
    try:
        if _DWM is None:
            _DWM = ctypes.WinDLL("dwmapi")
            _DWM.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
            _DWM.DwmGetWindowAttribute.restype = ctypes.c_long
        return _DWM.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect))
    except (AttributeError, OSError):
        return -1


def _win_dpi_aware() -> str:
    """Per-monitor DPI awareness for the whole process, set before the first window, screen or input call: without it
    Windows virtualises every size on scaled displays and boxes, screenshots and clicks land off target."""
    import win_dpi
    return win_dpi.ensure_process_dpi_aware()


def _win():
    """user32 and friends with explicit argument types (64-bit handles are truncated without them), built once."""
    global _W
    if _W is not None:
        return _W
    import ctypes
    import types
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):  # MOUSEINPUT is the largest member: it decides sizeof(INPUT) (40 bytes on x64)
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    class MONITORINFOEX(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    u.SendInput.restype = wintypes.UINT
    u.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    u.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
    u.GetSystemMetrics.argtypes = (ctypes.c_int,)
    u.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    u.VkKeyScanW.argtypes = (wintypes.WCHAR,)
    u.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFOEX))
    u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    u.GetForegroundWindow.restype = wintypes.HWND
    MonEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                     wintypes.LPARAM)
    u.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), MonEnumProc, wintypes.LPARAM)

    _win_dpi_aware()

    _W = types.SimpleNamespace(ctypes=ctypes, wintypes=wintypes, u=u, INPUT=INPUT, MONITORINFOEX=MONITORINFOEX,
                               MonEnumProc=MonEnumProc)
    return _W


def _win_monitors() -> list[tuple[str, int, int, int, int, bool]]:
    """[(name, x, y, w, h, primary)] in physical pixels."""
    W = _win()
    out = []

    def cb(hmon, hdc, rect, lparam):
        mi = W.MONITORINFOEX()
        mi.cbSize = W.ctypes.sizeof(mi)
        if W.u.GetMonitorInfoW(hmon, W.ctypes.byref(mi)):
            r = mi.rcMonitor
            out.append((mi.szDevice, r.left, r.top, r.right - r.left, r.bottom - r.top, bool(mi.dwFlags & 1)))
        return True
    W.u.EnumDisplayMonitors(None, None, W.MonEnumProc(cb), 0)
    if not out:  # enumeration failed: fall back to the primary screen's size
        out.append(("primary", 0, 0, W.u.GetSystemMetrics(0), W.u.GetSystemMetrics(1), True))
    return out


def _win_cursor() -> tuple[int, int]:
    W = _win()
    p = W.wintypes.POINT()
    W.u.GetCursorPos(W.ctypes.byref(p))
    return p.x, p.y


def own_pids() -> set[int]:
    """Process ids whose windows are Nimbus's own: this process, its parent and the bar itself. The venv's python.exe
    is a launcher that starts the real interpreter as a child, so the parent is the launcher and the bar is the
    grandparent: the bar passes its own id down in NIMBUS_BAR_PID."""
    out = {os.getpid()}
    try:
        out.add(os.getppid())
    except OSError:  # Windows: the parent has already exited (a launcher that handed over) and its id is gone
        pass
    try:
        out.add(int(os.environ.get("NIMBUS_BAR_PID", "")))
    except ValueError:
        pass
    return out


def _win_focused_monitor() -> tuple[str, int, int, int, int]:
    """The monitor of the window in front (where the user works), unless that is Nimbus's own bar: then the one under
    the pointer (they just clicked or spoke to the bar there). Else the primary one."""
    mons = _win_monitors()
    cx, cy = _win_cursor()
    try:
        W = _win()
        fg = W.u.GetForegroundWindow()
        pid = W.wintypes.DWORD()
        W.u.GetWindowThreadProcessId(fg, W.ctypes.byref(pid))
        if fg and pid.value not in own_pids():
            r = W.wintypes.RECT()
            W.u.GetWindowRect(fg, W.ctypes.byref(r))
            cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    except Exception:  # noqa: BLE001
        pass
    import win_dpi
    m = win_dpi.monitor_at(mons, cx, cy)  # a point in a gap (monitors of different heights) goes to the nearest one
    return (m or next((m for m in mons if m[5]), mons[0]))[:5]


def _win_client(w: dict) -> dict:
    app = w.get("app") or w["class"]
    return {"address": w["address"], "class": app, "initialClass": app, "title": w["title"], "at": w["at"],
            "size": w["size"], "workspace": {"name": w["workspace"]}, "mapped": True, "hidden": False,
            "focusHistoryID": w["recent"], "pid": w.get("pid", 0)}


def _win_hypr(*args: str):
    """The few hyprctl queries nimbusd makes, answered in hyprctl's JSON shape."""
    what = args[0] if args else ""
    if what == "clients":
        # class: the program's name ('chrome'), like Hyprland's app id, not the Win32 class ('Chrome_WidgetWin_1')
        return [_win_client(w) for w in list_windows()]
    if what == "activewindow":
        w = active_window()
        if not w or w["recent"] != 0:
            return {}
        return _win_client(w)
    if what == "cursorpos":
        x, y = _win_cursor()
        return {"x": x, "y": y}
    if what == "monitors":
        foc, ws = _win_focused_monitor(), ""
        try:
            import win_windows
            ws = str(win_windows.current_desktop() or "")
        except Exception:  # noqa: BLE001
            pass
        return [{"name": n, "x": x, "y": y, "width": w, "height": h, "scale": 1.0, "focused": (n, x, y, w, h) == foc,
                 "activeWorkspace": {"name": ws}} for n, x, y, w, h, _p in _win_monitors()]
    if what == "layers":
        return {}
    raise RuntimeError(f"hyprctl {what}: not available on Windows")


def _win_dispatch(lua: str) -> None:
    """The few Hyprland dispatches nimbusd makes, mapped onto Win32."""
    W = _win()
    m = re.search(r'hl\.dsp\.focus\(\{window="address:(\d+)"\}\)', lua)
    if m:
        return focus_window(m.group(1))
    m = re.search(r'hl\.dsp\.cursor\.move\(\{x=(-?\d+),y=(-?\d+)\}\)', lua)
    if m:
        _win_send_mouse(int(m.group(1)), int(m.group(2)))
        return
    m = re.search(r'hl\.dsp\.focus\(\{workspace="(\d+)"\}\)', lua)
    if m:
        r = _win_switch_desktop(int(m.group(1)))
        if r != "ok":
            raise RuntimeError(r)
        return
    if "hl.dsp.window.close()" in lua:
        # The window in front is usually Nimbus's own bar (it has the keyboard while a command is typed): close the
        # window the user was working in instead.
        target = W.u.GetForegroundWindow()
        try:
            import winsys
            target = winsys.top_window() or target
        except Exception:  # noqa: BLE001
            pass
        if W.u.PostMessageW(target, 0x0010, 0, 0) == 0:  # WM_CLOSE: the app may still ask to save  # winfix-r3:models
            raise RuntimeError("couldn't close that window (Windows refused; it may be running as administrator)")
        return
    raise RuntimeError(f"hyprctl dispatch not available on Windows: {lua[:80]}")


# ---- input

_MOUSE = {"move": 0x0001, "abs": 0x8000, "vdesk": 0x4000, "wheel": 0x0800, "hwheel": 0x1000,
          "down": {0: 0x0002, 1: 0x0008, 2: 0x0020}, "up": {0: 0x0004, 1: 0x0010, 2: 0x0040}}
_KEYUP, _KEYUNICODE, _KEYEXT = 0x0002, 0x0004, 0x0001

_WIN_VK = {
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "ctrl": 0x11,
    "control": 0x11, "shift": 0x10, "alt": 0x12, "space": 0x20, "capslock": 0x14, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "super": 0x5B, "win": 0x5B, "meta": 0x5B, "cmd": 0x5B, "windows": 0x5B,
    "rightshift": 0xA1, "rightctrl": 0xA3, "rightalt": 0xA5,
    "mute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF, "nextsong": 0xB0, "previoussong": 0xB1, "playpause": 0xB3,
    "printscreen": 0x2C, "menu": 0x5D,
}
for _i in range(1, 13):
    _WIN_VK[f"f{_i}"] = 0x6F + _i
_WIN_VK.update({"minus": 0xBD, "plus": 0xBB, "equal": 0xBB, "comma": 0xBC, "period": 0xBE, "slash": 0xBF})
for _i in range(13, 25):
    _WIN_VK[f"f{_i}"] = 0x6F + _i
_WIN_VK.update({"pause": 0x13, "numlock": 0x90, "scrolllock": 0x91, "rightwin": 0x5C, "rwin": 0x5C, "leftwin": 0x5B,
                "lwin": 0x5B, "leftshift": 0xA0, "leftctrl": 0xA2, "leftalt": 0xA4, "volumemute": 0xAD,
                "stop": 0xB2, "stopmedia": 0xB2, "prevsong": 0xB1, "backslash": 0xDC, "semicolon": 0xBA,
                "grave": 0xC0, "apostrophe": 0xDE, "bracketleft": 0xDB, "bracketright": 0xDD, "apps": 0x5D,
                "sysrq": 0x2C, "prtsc": 0x2C, "browserback": 0xA6, "browserforward": 0xA7, "browserrefresh": 0xA8,
                "browserhome": 0xAC})
# Keys that need KEYEVENTF_EXTENDEDKEY, or Windows reads them as the numpad twins (arrows as numpad 2/4/6/8 ...).
_WIN_EXT = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5, 0x2C, 0x90}


def _win_vk(name: str) -> tuple[int, bool]:
    """(virtual key, needs shift) for a key name as the model writes it: 'ctrl', 'page_down', 'f5', 'a', ';'."""
    vk, mods = _win_vk_mods(name)
    return vk, bool(mods & 1)


def _win_vk_mods(name: str) -> tuple[int, int]:
    """(virtual key, modifier bits the layout needs: 1 shift, 2 ctrl, 4 alt). AltGr layouts return ctrl+alt (6)."""
    k = _norm_key(name) if len(name.strip()) > 1 else name.strip().lower()
    if k in _WIN_VK:
        return _WIN_VK[k], 0
    if len(k) == 1:
        if k.isascii() and k.isalnum():
            return ord(k.upper()), 0
        r = _win().u.VkKeyScanW(k) & 0xFFFF  # punctuation depends on the keyboard layout
        if r != 0xFFFF:
            return r & 0xFF, (r >> 8) & 7
    raise ValueError(f"unknown key {name!r}")


def _win_input(*items) -> None:
    W = _win()
    arr = (W.INPUT * len(items))(*items)
    n = W.u.SendInput(len(items), arr, W.ctypes.sizeof(W.INPUT))
    if n != len(items):
        # Blocked: usually an elevated window in front (UIPI) or a locked desktop.
        try:
            err = W.ctypes.get_last_error()
        except Exception:  # noqa: BLE001
            err = 0
        raise RuntimeError(f"Windows refused the input ({n}/{len(items)} events, error {err}): is an administrator "
                           "window or the lock screen in front?")


def _win_key_item(vk: int, down: bool):
    W = _win()
    i = W.INPUT(type=1)
    flags = (0 if down else _KEYUP) | (_KEYEXT if vk in _WIN_EXT else 0)
    i.ki.wVk, i.ki.wScan, i.ki.dwFlags = vk, W.u.MapVirtualKeyW(vk, 0), flags
    return i


def _win_mouse_item(flags: int, dx: int = 0, dy: int = 0, data: int = 0):
    i = _win().INPUT(type=0)
    i.mi.dx, i.mi.dy, i.mi.mouseData, i.mi.dwFlags = dx, dy, data & 0xFFFFFFFF, flags
    return i


def _win_send_mouse(x: int, y: int) -> None:
    """Absolute move to a point of the virtual desktop (all monitors), in physical pixels."""
    W = _win()
    import win_dpi
    vx, vy = W.u.GetSystemMetrics(76), W.u.GetSystemMetrics(77)
    vw, vh = W.u.GetSystemMetrics(78), W.u.GetSystemMetrics(79)
    nx, ny = win_dpi.to_abs(x, y, vx, vy, vw, vh)  # 0..65535 over the virtual desktop, negative origins included
    _win_input(_win_mouse_item(_MOUSE["move"] | _MOUSE["abs"] | _MOUSE["vdesk"], nx, ny))
    # The normalised mapping rounds, and a DPI-virtualised stack can drift a pixel or two: check where the pointer
    # really is and nudge it with SetCursorPos if it missed, so a click never lands beside the target.
    try:
        pt = W.wintypes.POINT()
        if W.u.GetCursorPos(W.ctypes.byref(pt)) and (abs(pt.x - x) > 1 or abs(pt.y - y) > 1):
            W.u.SetCursorPos(int(x), int(y))
    except Exception:  # noqa: BLE001
        pass


@_yielding
class _WinHands(Hands):
    """Same interface as Hands, driven through SendInput."""

    def __init__(self, dry: bool) -> None:
        super().__init__(dry)
        self.btns: set[int] = set()  # mouse buttons we hold down, so release() can let go

    def move(self, lx: int, ly: int) -> None:
        self.at, self.moved = (lx, ly), time.time()
        self._note(lx, ly)
        if not self.dry:
            _win_send_mouse(lx, ly)
            time.sleep(0.03)  # let the target see the pointer arrive before a click follows
            self.moved = time.time()
            self._note(lx, ly)

    def _btn(self, n: int, down: bool) -> None:
        _win_input(_win_mouse_item(_MOUSE["down" if down else "up"][n]))
        (self.btns.add if down else self.btns.discard)(n)

    def click(self, button: str = "left", count: int = 1) -> None:
        if self.dry:
            return
        n = {"left": 0, "right": 1, "middle": 2}.get(button, 0)
        for i in range(count):
            self._btn(n, True)
            time.sleep(0.03)
            self._btn(n, False)
            if i + 1 < count:
                time.sleep(0.07)  # inside the system double-click time

    def button(self, down: bool) -> None:
        if not self.dry:
            self._btn(0, down)

    def keys(self, combo: str) -> None:
        names = split_combo(combo)
        vks = []
        for k in names:
            vk, mods = _win_vk_mods(k)
            for bit, mvk in ((1, 0x10), (2, 0x11), (4, 0x12)):  # shift, ctrl, alt: what the layout needs for this key
                if mods & bit and mvk not in vks and not (mvk == 0x10 and 0xA0 in vks or mvk == 0x11 and 0xA2 in vks
                                                          or mvk == 0x12 and 0xA4 in vks):
                    vks.append(mvk)
            vks.append(vk)
        if 0x1B in vks:
            self.esc_at = time.time()
        if self.dry:
            return
        # All presses, then the releases in reverse, in one call so nothing can slip between them.
        try:
            _win_input(*[_win_key_item(v, True) for v in vks], *[_win_key_item(v, False) for v in reversed(vks)])
        except RuntimeError:
            for v in reversed(vks):  # a half-delivered combo must not leave Ctrl or Shift stuck down
                try:
                    _win_input(_win_key_item(v, False))
                except RuntimeError:
                    pass
            raise

    def type(self, text: str) -> None:
        if self.dry:
            return
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        batch: list = []

        def flush() -> None:
            if batch:
                _win_input(*batch)
                batch.clear()
                time.sleep(0.01)  # a pause per chunk instead of per character: ~10x faster, still no dropped keys

        for ch in text:
            if ch == "\n":
                batch += [_win_key_item(0x0D, True), _win_key_item(0x0D, False)]
            elif ch == "\t":
                batch += [_win_key_item(0x09, True), _win_key_item(0x09, False)]
            else:
                # KEYEVENTF_UNICODE sends the character itself (any language, emoji), whatever the keyboard layout is.
                units = ch.encode("utf-16-le", errors="replace")
                for j in range(0, len(units), 2):  # outside the BMP: two surrogate units, each down+up
                    cu = int.from_bytes(units[j:j + 2], "little")
                    for fl in (_KEYUNICODE, _KEYUNICODE | _KEYUP):
                        i = _win().INPUT(type=1)
                        i.ki.wVk, i.ki.wScan, i.ki.dwFlags = 0, cu, fl
                        batch.append(i)
            if len(batch) >= 48 or ch in "\n\t":  # Enter/Tab can move focus: let the app settle before the next char
                flush()
        flush()

    def scroll(self, notches: int) -> None:
        if not self.dry and notches:
            # Wheel delta is in units of 120, positive = up; our notches are positive down.
            _win_input(_win_mouse_item(_MOUSE["wheel"], data=-notches * 120))

    def hscroll(self, notches: int) -> None:
        """Sideways wheel; positive = right."""
        if not self.dry and notches:
            _win_input(_win_mouse_item(_MOUSE["hwheel"], data=notches * 120))

    def stroke(self, pts: list[tuple[int, int]], button: int = 0) -> None:
        """Press, drag through every point (filling gaps so paint apps get a smooth line), release."""
        if self.dry or not pts:
            return
        self.move(*pts[0])
        time.sleep(0.03)
        self._btn(button, True)
        try:
            last = pts[0]
            for p in pts[1:]:
                steps = max(1, int(max(abs(p[0] - last[0]), abs(p[1] - last[1])) // 12))
                for i in range(1, steps + 1):
                    x, y = round(last[0] + (p[0] - last[0]) * i / steps), round(last[1] + (p[1] - last[1]) * i / steps)
                    _win_send_mouse(x, y)
                    self._note(x, y)
                    time.sleep(0.002)
                last = p
            self.at, self.moved = last, time.time()
        finally:
            time.sleep(0.02)
            self._btn(button, False)

    def release(self) -> None:
        self._btn_held = False
        if not self.dry:
            for n in list(self.btns):
                self._btn(n, False)
            for v in reversed(self.held):
                _win_input(_win_key_item(v, False))
            self.held.clear()


Hands = _WinHands if WIN else Hands


# ---- opening things

_WIN_ALIASES = {"files": "explorer", "file manager": "explorer", "file explorer": "explorer", "explorer": "explorer",
                "terminal": "wt", "browser": "chrome", "google chrome": "chrome", "edge": "msedge",
                "calculator": "calc", "settings": "ms-settings:", "paint": "mspaint", "notes": "notepad"}
# Apps that start through a URL scheme (the Store or per-user installs have no stable .exe on PATH).
_WIN_SCHEMES = {"spotify": "spotify:", "discord": "discord:", "steam": "steam:", "whatsapp": "whatsapp:",
                "telegram": "tg:", "slack": "slack:"}
_WIN_CSIDL = {"DESKTOP": 0x10, "DOCUMENTS": 0x05, "MUSIC": 0x0D, "VIDEOS": 0x0E, "PICTURES": 0x27}


def _win_folder(key: str) -> str:
    try:  # the Known Folders API knows Downloads too, and follows OneDrive and a moved folder
        import winsys
        path = winsys.known_folder({"DOWNLOAD": "downloads"}.get(key, key.lower()))
        if path and os.path.isdir(path):
            return path
    except Exception:  # noqa: BLE001
        pass
    if key in _WIN_CSIDL:
        try:
            W = _win()
            buf = W.ctypes.create_unicode_buffer(260)
            if W.ctypes.windll.shell32.SHGetFolderPathW(None, _WIN_CSIDL[key], None, 0, buf) == 0 and buf.value:
                return buf.value  # follows OneDrive redirection
        except OSError:
            pass
    return os.path.join(HOME, {"DOWNLOAD": "Downloads", "DOCUMENTS": "Documents", "DESKTOP": "Desktop",
                               "PICTURES": "Pictures", "MUSIC": "Music", "VIDEOS": "Videos"}.get(key, ""))


_WIN_PROGRAM_FILE = re.compile(r"\.(exe|lnk|bat|cmd|msc|msi|ps1)(/|$)", re.I)  # "notepad.exe" is a program, not a site


def _win_app_path_exists(exe: str) -> bool:
    """True when `start` could launch exe: on PATH, or registered under App Paths (HKCU/HKLM)."""
    exe = exe if exe.lower().endswith(".exe") else exe + ".exe"
    if shutil.which(exe):
        return True
    try:
        import winreg
    except ImportError:
        return False
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"):
                return True
        except OSError:
            continue
    return False


def _win_open_command(target: str) -> str:
    """A command string like the Linux one. URLs and folders keep the `xdg-open '<x>'` shape on purpose: nimbusd
    recognises it to route links through the browser extension, and _win_exec turns it into os.startfile."""
    t = target.strip().strip('"')
    if re.search(r"[\x00-\x1f\x7f]", t):
        raise ValueError("not something I can open")
    low = t.lower().removesuffix(" folder").removeprefix("my ").strip()
    if "://" in t or (re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", t) and not _WIN_PROGRAM_FILE.search(t)):
        return f"xdg-open {_url_arg(t if '://' in t else 'https://' + t)}"
    key = FOLDERS.get(low)
    if key == "HOME":
        return f"xdg-open '{HOME}'"
    if key:
        return f"xdg-open '{_win_folder(key)}'"
    m = re.match(r"^~[\\/]+(desktop|documents|downloads|pictures|videos|music)(?:[\\/]+(.*))?$", t, re.I)  # winfix-r2:onedrive
    if m:
        import known_folders
        base = known_folders.get(m.group(1))
        return f"xdg-open '{os.path.join(base, m.group(2)) if m.group(2) else base}'"
    if re.match(r"^[A-Za-z]:[\\/]", t) or t.startswith(("\\\\", "~")):
        return f"xdg-open '{os.path.expanduser(t)}'"
    want = _WIN_ALIASES.get(low, low)
    if _WIN_SHELLY.search(want):  # the lines below put `want` inside cmd.exe's `start "" "<want>"`
        raise ValueError(f"no app, folder or link called {t!r}")
    if want in _WIN_SCHEMES or low in _WIN_SCHEMES:
        return f'start "" "{_WIN_SCHEMES.get(want) or _WIN_SCHEMES[low]}"'
    if re.fullmatch(r"[a-z][a-z0-9+.-]*:", want) or shutil.which(want):
        return f'start "" "{want}"'
    import win_apps  # Start Menu shortcuts and Store (UWP) apps, matched by name
    if want in ("chrome", "msedge", "firefox", "notepad", "calc", "mspaint", "explorer", "wt"):
        # winfix-r2:apps-keys  `start "" "mspaint"` on a PC without Paint says ok and pops a Windows error dialog:
        # check App Paths (which `start` knows even when PATH does not), then the Start Menu, before emitting it.
        if want == "explorer" or _win_app_path_exists(want):
            return f'start "" "{want}"'
        exact = win_apps.find(low)
        if exact and win_apps.norm(exact.name) == win_apps.norm(low):
            return win_apps.launch_command(exact)
        label = {"mspaint": "Paint", "msedge": "Edge", "calc": "Calculator", "wt": "Windows Terminal"}.get(want, want.capitalize())
        raise ValueError(f"{label} isn't installed. Say \"install {label.lower()}\" and I can get it for you")
    hit = win_apps.find(low)
    if hit:
        return win_apps.launch_command(hit)
    raise ValueError(f"no app, folder or link called {t!r}")


def _win_exec(cmd: str) -> None:
    m = re.match(r"^xdg-open '(.+)'$", cmd)
    if m:
        os.startfile(m.group(1))  # type: ignore[attr-defined]  # URLs, folders, files: the default handler
        return
    # `start` is a cmd.exe builtin; detached so the launched app does not die with us.
    subprocess.Popen(cmd, shell=True, creationflags=0x00000008 | 0x00000200, close_fds=True,  # DETACHED | NEW_GROUP
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _win_desktop(n: int):
    """pyvda's VirtualDesktop n (1-based), creating desktops up to n when there are fewer."""
    from pyvda import VirtualDesktop, get_virtual_desktops
    while len(get_virtual_desktops()) < n:
        VirtualDesktop.create()
    return VirtualDesktop(n)


def _win_switch_desktop(n: int) -> str:
    """Virtual desktop N, made if it does not exist yet. pyvda talks to Windows' own virtual-desktop interface
    (undocumented, but pyvda follows it across Windows 10 and 11 builds); if that fails, fall back to stepping
    with Win+Ctrl+Left/Right, which needs the desktops to exist."""
    try:
        _win_desktop(n).go()
        return "ok"
    except Exception:  # noqa: BLE001  (pyvda missing or this Windows build not supported)
        pass
    try:
        h = Hands(False)
        for _ in range(10):
            h.keys("win+ctrl+left")
            time.sleep(0.12)
        for _ in range(max(0, n - 1)):
            h.keys("win+ctrl+right")
            time.sleep(0.2)
        return "ok"
    except (RuntimeError, ValueError) as e:
        return f"FAILED: {e}"


def move_window_to_workspace(address: str, n: int) -> str:
    """Move a window to workspace / virtual desktop N (made if missing on Windows). address as list_windows gives it."""
    if WIN:
        try:
            from pyvda import AppView
            AppView(int(address)).move(_win_desktop(n))
            return "ok"
        except Exception as e:  # noqa: BLE001
            return f"FAILED: {e}"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        r = subprocess.run(["hyprctl", "dispatch", f'hl.dsp.window.move({{workspace="{n}", window="address:{address}"}})'],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.stdout.strip() != "ok":
            r = subprocess.run(["hyprctl", "dispatch", "movetoworkspacesilent", f"{n},address:{address}"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        return "ok" if r.stdout.strip() == "ok" else f"FAILED: {r.stdout.strip()[:200]}"
    if os.environ.get("SWAYSOCK"):
        r = subprocess.run(["swaymsg", f"[con_id={address}]", "move", "container", "to", "workspace", "number", str(n)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        return "ok" if r.returncode == 0 else f"FAILED: {r.stderr.strip()[:200]}"
    return "FAILED: moving windows between workspaces is not supported on this desktop"
