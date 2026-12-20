"""Screenshot tools: capture (full screen, window, region), annotate, copy, share, and stitch scrolling captures.

Every operating system sits behind a small adapter:

  Linux    grim + slurp (Hyprland/sway), then spectacle, gnome-screenshot, scrot; wl-copy / xclip
  Windows  mss (or Pillow's ImageGrab) for pixels, the Snipping overlay (ms-screenclip) for a region, winsys for the clipboard
  macOS    screencapture and osascript (best effort)

Capture returns the path of a PNG in Pictures/Screenshots. Annotation is Pillow only, so it behaves the same everywhere.
Sharing anywhere beyond the user's own PC (a webhook, a command) always asks first through the `confirm` callback; with no
callback it refuses. Credentials for share targets live in files in the Nimbus config folder (chmod 600; on Windows the
user profile already restricts them), never inside the config itself.
"""
from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
KINDS = ("screen", "window", "area")
MAX_OPS = 200
MAX_POINTS = 2000
MAX_STITCH_PIXELS = 120_000_000   # a full-page capture taller than this is cut off instead of exhausting memory


class ShotError(RuntimeError):
    """Something the user can act on; the message is plain English."""


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def config_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")


def _run(*cmd: str, timeout: float = 10, data: bytes | None = None) -> str:
    try:
        r = subprocess.run(list(cmd), capture_output=True, timeout=timeout, input=data)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (r.stdout or b"").decode("utf-8", "replace").strip()


# ================================================================ where pictures go

def shots_folder() -> str:
    folder = os.path.join(HOME, "Pictures", "Screenshots")
    os.makedirs(folder, exist_ok=True)
    return folder


def new_path(folder: str | None = None, label: str = "Screenshot", ext: str = "png") -> str:
    """A fresh file name; two in the same second must not overwrite each other."""
    folder = folder or shots_folder()
    stem = time.strftime(f"{label} %Y-%m-%d %H-%M-%S")
    path, n = os.path.join(folder, f"{stem}.{ext}"), 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem} ({n}).{ext}")
        n += 1
    return path


def last_shot(folder: str | None = None) -> str | None:
    """The newest picture in the screenshots folder (annotated copies count)."""
    folder = folder or shots_folder()
    try:
        files = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith((".png", ".jpg", ".jpeg"))]
    except OSError:
        return None
    return max(files, key=os.path.getmtime) if files else None


def in_shots_folder(path: str, folder: str | None = None) -> str:
    """The real path of a picture, only when it is an image inside the screenshots folder. Card actions carry a path;
    without this a crafted one would have Nimbus copy, annotate (writing next to it) or send any file the user owns."""
    root = os.path.realpath(folder or shots_folder())
    real = os.path.realpath(os.path.expanduser(str(path)))
    if os.path.commonpath([root, real]) != root or not real.lower().endswith((".png", ".jpg", ".jpeg")):
        raise ShotError("that is not one of your screenshots")
    return real


# ================================================================ capture adapters

def _hypr() -> bool:
    return bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))


def _linux_capture(kind: str, path: str, geo: str | None = None) -> str | None:
    """Returns None when it worked, or a short 'Cancelled' style message when the user backed out."""
    if have("grim"):
        if geo is None and kind == "window" and _hypr():
            w = json.loads(_run("hyprctl", "activewindow", "-j") or "{}")
            if w.get("at"):
                geo = f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}"
        elif geo is None and kind == "area":
            if not have("slurp"):
                raise ShotError("picking an area needs slurp (install it next to grim)")
            geo = _run("slurp", timeout=60)
            if not geo:
                return "Cancelled"
        if geo is None and kind == "screen" and _hypr():
            mon = next((m["name"] for m in json.loads(_run("hyprctl", "monitors", "-j") or "[]") if m.get("focused")), None)
            subprocess.run(["grim", *(["-o", mon] if mon else []), path], timeout=10)
        else:
            subprocess.run(["grim", *(["-g", geo] if geo else []), path], timeout=10)
    elif have("spectacle"):
        subprocess.run(["spectacle", "-b", "-n", {"window": "-a", "area": "-r"}.get(kind, "-f"), "-o", path], timeout=60)
    elif have("gnome-screenshot"):
        subprocess.run(["gnome-screenshot", *({"window": ["-w"], "area": ["-a"]}.get(kind, [])), "-f", path], timeout=60)
    elif have("scrot"):
        subprocess.run(["scrot", *({"window": ["-u"], "area": ["-s"]}.get(kind, [])), path], timeout=60)
    return None


def _win_clip_seq() -> int:
    import ctypes
    return int(ctypes.windll.user32.GetClipboardSequenceNumber())  # type: ignore[attr-defined]


def _win_snip_region(timeout: float = 60.0, poll: float = 0.25):
    """Open Windows' own snipping overlay and wait for the picture it puts on the clipboard. None if cancelled."""
    from PIL import ImageGrab
    before = _win_clip_seq()
    os.startfile("ms-screenclip:")  # type: ignore[attr-defined]  # noqa: S606
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(poll)
        if _win_clip_seq() != before:
            img = ImageGrab.grabclipboard()
            if img is not None and hasattr(img, "save"):
                return img.convert("RGB")
            before = _win_clip_seq()  # something else was copied meanwhile; keep waiting for the snip
    return None


def _win_grab(kind: str, bbox: tuple[int, int, int, int] | None = None):
    """A PIL image: mss when it is installed (fast, multi-monitor safe), else winsys' ImageGrab path."""
    if bbox is None and kind == "window":
        import winsys
        return winsys.capture("window")
    try:
        import mss
        from PIL import Image
        with mss.mss() as s:
            mon = ({"left": bbox[0], "top": bbox[1], "width": bbox[2] - bbox[0], "height": bbox[3] - bbox[1]}
                   if bbox else s.monitors[0])
            raw = s.grab(mon)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except ImportError:
        if bbox is None:
            import winsys
            return winsys.capture("screen")
        from PIL import ImageGrab
        return ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")


def parse_region(text: str) -> tuple[int, int, int, int]:
    """'x,y WxH' (slurp's format) or 'x,y,w,h' -> (left, top, right, bottom)."""
    nums = [int(n) for n in re.findall(r"-?\d+", text)]
    if len(nums) != 4 or nums[2] <= 0 or nums[3] <= 0:
        raise ShotError(f"I can't read the region '{text}'")
    return nums[0], nums[1], nums[0] + nums[2], nums[1] + nums[3]


def capture(kind: str = "screen", region: str | None = None, folder: str | None = None) -> dict:
    """Take a screenshot. Returns {"path": ...} or {"cancelled": True}. `region` is 'x,y WxH' in screen pixels."""
    if kind not in KINDS:
        kind = "screen"
    path = new_path(folder)
    if WIN:
        if region:
            img = _win_grab("area", parse_region(region))
        elif kind == "area":
            img = _win_snip_region()
            if img is None:
                return {"cancelled": True}
        else:
            img = _win_grab(kind)
        img.save(path)
    elif MAC:
        args = ["screencapture", "-x"]
        if region:
            l, t, r, b = parse_region(region)
            args += ["-R", f"{l},{t},{r - l},{b - t}"]
        else:
            args += {"window": ["-w"], "area": ["-i"]}.get(kind, [])
        subprocess.run([*args, path], timeout=60)
    else:
        if _linux_capture(kind, path, region) == "Cancelled":
            return {"cancelled": True}
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        if kind == "area" or MAC:
            return {"cancelled": True}
        raise ShotError("no screenshot tool worked (install grim, spectacle, gnome-screenshot or scrot)")
    return {"path": path}


# ================================================================ clipboard adapter

def copy_image(path: str) -> bool:
    """Put the picture on the clipboard. False when this machine has no way to do it."""
    try:
        path = in_shots_folder(path)
    except ShotError:
        return False
    if WIN:
        try:
            import winsys
            from PIL import Image
            with Image.open(path) as im:   # winfix-r5: Windows keeps the file locked while the image is open
                winsys.clipboard_set_image(im)
            return True
        except Exception:  # noqa: BLE001
            return False
    if MAC:
        script = f'set the clipboard to (read (POSIX file "{path.replace(chr(34), "")}") as «class PNGf»)'
        return subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10).returncode == 0
    mime = mimetypes.guess_type(path)[0] or "image/png"
    if have("wl-copy"):
        with open(path, "rb") as f:
            subprocess.Popen(["wl-copy", "-t", mime], stdin=f)
        return True
    if have("xclip"):
        subprocess.Popen(["xclip", "-selection", "clipboard", "-t", mime, "-i", path])
        return True
    return False


# ================================================================ annotation (Pillow)

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _color(v, default="#ff4d4d") -> str:
    return v if isinstance(v, str) and _HEX.match(v) else default


def _num(v, lo=0.0, hi=1.0, default=0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, x))


def _font(px: int):
    from PIL import ImageFont
    for name in ("DejaVuSans-Bold.ttf", "segoeuib.ttf", "Arial Bold.ttf", "arialbd.ttf", "Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


def _box(op: dict, w: int, h: int) -> tuple[int, int, int, int]:
    x1, x2 = sorted((_num(op.get("x1")) * w, _num(op.get("x2")) * w))
    y1, y2 = sorted((_num(op.get("y1")) * h, _num(op.get("y2")) * h))
    return int(x1), int(y1), max(int(x1) + 1, int(x2)), max(int(y1) + 1, int(y2))


def _arrow(draw, x1, y1, x2, y2, color, width):
    import math
    draw.line([(x1, y1), (x2, y2)], fill=color, width=width)
    ang = math.atan2(y2 - y1, x2 - x1)
    head = max(12, width * 4)
    for da in (math.radians(155), math.radians(-155)):
        draw.line([(x2, y2), (x2 + head * math.cos(ang + da), y2 + head * math.sin(ang + da))], fill=color, width=width)


def annotate_image(img, ops: list[dict]):
    """Apply drawing operations to a PIL image and return the result. Coordinates are 0..1 of the picture, so the
    same notes work whatever size the editor showed. Unknown or malformed operations are skipped."""
    from PIL import Image, ImageDraw, ImageFilter
    img = img.convert("RGB")
    ops = [o for o in (ops or []) if isinstance(o, dict)][:MAX_OPS]
    for op in ops:                     # crop first, so every other note lands on the cropped picture
        if op.get("t") == "crop":
            img = img.crop(_box(op, *img.size))
    w, h = img.size
    scale = max(1, round(max(w, h) / 900))      # strokes stay readable on a 4K capture
    for op in ops:
        t = op.get("t")
        if t == "crop":
            continue
        color, lw = _color(op.get("color")), max(2, int(_num(op.get("w"), 1, 24, 4)) * scale)
        if t in ("blur", "redact"):
            box = _box(op, w, h)
            region = img.crop(box)
            if t == "redact":
                region = Image.new("RGB", region.size, "#000000")
            else:  # pixelate: unlike a gaussian blur it cannot be sharpened back to the text underneath
                bw, bh = max(1, region.width // 12), max(1, region.height // 12)
                region = region.resize((bw, bh), Image.NEAREST).resize(region.size, Image.NEAREST)
            img.paste(region, box[:2])
            continue
        if t == "highlight":
            layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(layer).rectangle(_box(op, w, h), fill=(*_hex_rgb(color), 90))
            img = Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
            continue
        d = ImageDraw.Draw(img)
        if t == "rect":
            d.rectangle(_box(op, w, h), outline=color, width=lw)
        elif t == "ellipse":
            d.ellipse(_box(op, w, h), outline=color, width=lw)
        elif t == "arrow":
            _arrow(d, _num(op.get("x1")) * w, _num(op.get("y1")) * h, _num(op.get("x2")) * w, _num(op.get("y2")) * h, color, lw)
        elif t == "pen":
            pts = [(_num(p[0]) * w, _num(p[1]) * h) for p in (op.get("pts") or [])[:MAX_POINTS]
                   if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 2:
                d.line(pts, fill=color, width=lw, joint="curve")
        elif t == "text":
            text = str(op.get("text", ""))[:200]
            if text:
                px = max(12, int(_num(op.get("size"), 0.01, 0.2, 0.04) * h))
                x, y = _num(op.get("x")) * w, _num(op.get("y")) * h
                font = _font(px)
                bb = d.textbbox((x, y), text, font=font)
                d.rectangle((bb[0] - 6, bb[1] - 4, bb[2] + 6, bb[3] + 4), fill="#101018")
                d.text((x, y), text, fill=color, font=font)
    return img


def _hex_rgb(c: str) -> tuple[int, int, int]:
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def annotate_file(path: str, ops: list[dict], folder: str | None = None) -> str:
    """Write the annotated picture next to the original (never over it) and return its path."""
    from PIL import Image
    path = in_shots_folder(path)
    if not os.path.isfile(path):
        raise ShotError("that screenshot is gone")
    out = annotate_image(Image.open(path), ops)
    dest = new_path(folder or os.path.dirname(path), "Screenshot annotated")
    out.save(dest)
    return dest


# ================================================================ scrolling capture (browser extension)

def stitch(frames: list[tuple[int, "object"]], total_height: int):
    """Join page slices into one tall picture. `frames` are (top offset in picture pixels, PIL image), in order. A
    later slice overwrites the overlap, which is what hides sticky headers captured in the first slice only."""
    from PIL import Image
    if not frames:
        raise ShotError("the page gave no pictures")
    width = max(f.width for _, f in frames)
    total = max(total_height, max(y + f.height for y, f in frames))
    if width * total > MAX_STITCH_PIXELS:
        total = MAX_STITCH_PIXELS // width
    out = Image.new("RGB", (width, total), "#ffffff")
    for y, f in frames:
        if y < total:
            out.paste(f.convert("RGB"), (0, max(0, y)))
    return out


def decode_data_url(url: str):
    from PIL import Image
    if not url.startswith("data:image/") or "," not in url:
        raise ShotError("the browser sent something that is not a picture")
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")


def scroll_capture(bridge, folder: str | None = None, max_frames: int = 40) -> dict:
    """Whole-page capture of the front browser tab through the extension (op 'scroll_capture')."""
    if not getattr(bridge, "up", False):
        raise ShotError("the browser extension is not connected, so I can only capture what is on screen")
    data = bridge.call("scroll_capture", timeout=90, max_frames=max_frames)
    dpr = float(data.get("dpr") or 1)
    frames = [(int(round(float(f["y"]) * dpr)), decode_data_url(f["image"])) for f in data.get("frames", [])]
    img = stitch(frames, int(round(float(data.get("height") or 0) * dpr)))
    path = new_path(folder, "Screenshot page")
    img.save(path)
    return {"path": path, "title": data.get("title", ""), "truncated": bool(data.get("truncated"))}


# ================================================================ sharing

def _secure_read(path: str) -> str:
    """A secret from a file in the config folder. On Linux/macOS a file others can read is tightened to 600 first."""
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(config_dir(), path)
    try:
        if os.name == "posix" and os.stat(path).st_mode & 0o077:
            os.chmod(path, 0o600)
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError as e:
        raise ShotError(f"I can't read the key file {os.path.basename(path)}") from e


def save_secret(name: str, value: str) -> str:
    """Store a share credential in the config folder with owner-only access; returns the file path."""
    os.makedirs(config_dir(), exist_ok=True)
    path = os.path.join(config_dir(), name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)
    if os.name == "posix":
        os.chmod(path, 0o600)
    return path


def load_targets(cfg: dict) -> dict:
    """Share targets from config.json: {"screenshots": {"targets": {"name": {...}}}}. Names are matched in lowercase."""
    raw = ((cfg or {}).get("screenshots") or {}).get("targets") or {}
    return {str(k).lower(): v for k, v in raw.items() if isinstance(v, dict)}


def _no_redirect_opener():
    """An opener that follows no redirects. Built on first use: urllib.request loads lazily at start-up (lazyboot)."""
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(_NoRedirect)


def _webhook_ok(url: str) -> bool:
    """https anywhere, plain http only to this very machine (exact host match, not a prefix)."""
    u = urllib.parse.urlparse(url)
    return u.scheme == "https" and bool(u.hostname) or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"))


def _post_file(url: str, path: str, field: str, token: str, extra: dict, timeout: float = 60):
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in extra.items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{os.path.basename(path)}"\r\n'
                 f"Content-Type: {mime}\r\n\r\n").encode() + f.read() + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": "Nimbus desktop assistant"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # no redirects: the bearer token must only ever go to the address the user configured
    opener = _no_redirect_opener()
    with opener.open(urllib.request.Request(url, data=body, headers=headers, method="POST"), timeout=timeout) as r:
        return r.status, r.read(2000).decode("utf-8", "replace")


def share(path: str, target: str, cfg: dict | None = None, confirm=None, open_url=None, contact_email=None) -> str:
    """Send a screenshot somewhere and return a sentence saying what happened.

    target: 'clipboard', a configured target name (webhook or command), a folder name from config, or a person
    ('Rahul', 'rahul@x.com'). A person gets a prefilled email with the picture already on the clipboard (the
    user pastes it and presses Send), so nothing is ever sent by Nimbus itself to a person. Webhooks and commands
    ask first through `confirm(summary) -> bool` and refuse when it is missing."""
    path = in_shots_folder(path)
    if not os.path.isfile(path):
        raise ShotError("that screenshot is gone")
    name = (target or "clipboard").strip()
    low = name.lower()
    if low in ("clipboard", "the clipboard", "my clipboard"):
        return "Copied to the clipboard" if copy_image(path) else "This machine has no clipboard tool for pictures"
    t = load_targets(cfg or {}).get(low)
    if t:
        kind = t.get("type")
        if kind == "folder":
            dest = os.path.expanduser(str(t.get("path", "")))
            if not dest:
                raise ShotError(f"the {name} folder has no path in the settings")
            os.makedirs(dest, exist_ok=True)
            shutil.copy2(path, os.path.join(dest, os.path.basename(path)))
            return f"Saved a copy in {name}"
        if kind in ("webhook", "command"):
            what = (urllib.parse.urlparse(str(t.get("url", ""))).hostname or "its server") if kind == "webhook" \
                else "the command " + (os.path.basename(str((t.get("argv") or ["?"])[0])) or "?")
            if confirm is None or not confirm(f"Send screenshot {os.path.basename(path)} to {name} ({what})?"):
                return "Not sent"
            if kind == "webhook":
                url = str(t.get("url", ""))
                if not _webhook_ok(url):
                    raise ShotError(f"{name} must use an https address")
                token = _secure_read(t["token_file"]) if t.get("token_file") else ""
                status, _ = _post_file(url, path, str(t.get("field", "file")), token, dict(t.get("fields") or {}))
                return f"Sent to {name}" if status < 300 else f"{name} answered {status}"
            argv = [str(a).replace("{file}", path) for a in (t.get("argv") or [])]
            if not argv:
                raise ShotError(f"{name} has no command in the settings")
            subprocess.run(argv, timeout=60, check=True)
            return f"Sent to {name}"
        raise ShotError(f"{name} is set up with an unknown type")
    to = contact_email(name) if contact_email else (name if "@" in name else "")
    if not copy_image(path):
        raise ShotError("this machine has no clipboard tool for pictures, so I can't prepare an email with it")
    if open_url:
        import integrations
        open_url(integrations.compose_url(to, "Screenshot", "(paste the screenshot here)"))
    return (f"Email to {to or name} is open and the screenshot is on the clipboard: paste it and press Send"
            if open_url else "The screenshot is on the clipboard")


# ================================================================ spoken forms

SHARE_RX = re.compile(
    r"^(?:take\s+(?:a\s+)?)?(?:screen ?shot|screen capture)\s*(?:of\s+)?(?:(?:the|this)\s+)?(window|area|region|screen)?\s*"
    r"(?:and|then)\s+(?:send|share|email|mail|message|text|post)\s+(?:it|that|this)?\s*(?:to|with)\s+(.+)$", re.I)
SEND_LAST_RX = re.compile(
    r"^(?:send|share|email|mail)\s+(?:the\s+|my\s+)?(?:last|latest|that|this)\s+screen ?shot\s+(?:to|with)\s+(.+)$", re.I)
ANNOTATE_RX = re.compile(
    r"^(?:annotate|mark up|edit|draw on)\s+(?:the\s+|my\s+)?(?:last\s+|latest\s+|that\s+|this\s+)?screen ?shot$"
    r"|^(?:take\s+(?:a\s+)?)?screen ?shot\s*(?:of\s+)?(?:(?:the|this)\s+)?(window|area|region|screen)?\s*(?:and|then)\s+(?:annotate|mark (?:it )?up|edit|draw on)(?:\s+it)?$", re.I)
COPY_LAST_RX = re.compile(r"^copy\s+(?:the\s+|my\s+)?(?:last\s+|latest\s+)?screen ?shot(?:\s+to (?:the )?clipboard)?$", re.I)
SCROLL_RX = re.compile(
    r"^(?:take\s+(?:a\s+)?)?(?:scrolling|full[- ]page|whole[- ]page|long)\s+screen ?shot(?:\s+of\s+(?:this|the)\s+(?:page|site|tab))?$"
    r"|^screen ?shot\s+(?:the\s+)?(?:whole|full|entire)\s+page$|^capture\s+(?:the\s+)?(?:whole|full|entire)\s+page$", re.I)

_KIND = {"region": "area", "part": "area", "selection": "area"}


def match(text: str) -> dict | None:
    """Spoken screenshot extras -> an args dict for quick.run (or {"do": "scroll_shot"}); None if not one of ours."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    if (m := SHARE_RX.match(t)):
        k = (m.group(1) or "screen").lower()
        return {"do": "shot_share", "kind": _KIND.get(k, k), "to": m.group(2).strip(), "fresh": True}
    if (m := SEND_LAST_RX.match(t)):
        return {"do": "shot_share", "to": m.group(1).strip(), "fresh": False}
    if (m := ANNOTATE_RX.match(t)):
        k = (m.group(1) or "").lower()
        return {"do": "shot_annotate", "fresh": bool(re.match(r"^(?:take\s+(?:a\s+)?)?screen ?shot", t, re.I)),
                "kind": _KIND.get(k, k or "area")}
    if COPY_LAST_RX.match(t):
        return {"do": "shot_copy"}
    if SCROLL_RX.match(t):
        return {"do": "scroll_shot"}
    return None
