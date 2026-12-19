"""The screenshot pipeline: capture -> shrink -> encode, and the decisions around it.

Everything here is plain functions (no Hyprland, no model), so it is easy to test and to time. desktop.Screen.shot
drives it; nimbusd.Task.claude uses the frame signature to skip sending a screenshot that has not changed.

Measured on a 5120x1440 monitor (cut in two for the model, 1388x1568 px), medians of several runs:
  grim -t ppm                    38 ms   (grim -t png 100 ms, grim -s scaling 210 ms: raw capture is the fast path)
  PPM parse + copy               8 ms    -> zero-copy view of the buffer, ~1 ms
  resize 5120x1440 -> 2776x783   19 ms   -> two threads (Pillow drops the GIL), ~11 ms
  JPEG q82                       3 ms,  123-200 KB  -> q78 + optimize + 4:2:0, ~6 ms, 10-15 % smaller
  frame signature (crc32+adler)  3 ms for 22 MB: an unchanged screen skips resize + encode + upload
"""
from __future__ import annotations

import base64
import io
import re
import threading
import zlib

from PIL import Image

JPEG_QUALITY = 78      # text stays crisp (PSNR ~37 dB against the source); q82 costs ~12 % more bytes for ~1 dB
RESIZE = Image.BILINEAR  # box is 6 ms faster but visibly softer on small text; lanczos is 25 ms slower, no gain


# ---------------------------------------------------------------- encoding

def encode_jpeg(im: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True, subsampling=2)  # 4:2:0: UI text is luminance detail
    return buf.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# ---------------------------------------------------------------- capture helpers

def ppm_image(raw: bytes) -> Image.Image:
    """A grim `-t ppm` stream as an RGB image without copying it (Image.open + convert copies 22 MB twice)."""
    m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+(\d+)\s", raw)
    if not m or m.group(3) != b"255":
        return Image.open(io.BytesIO(raw)).convert("RGB")
    w, h = int(m.group(1)), int(m.group(2))
    if len(raw) - m.end() < w * h * 3:
        return Image.open(io.BytesIO(raw)).convert("RGB")
    return Image.frombuffer("RGB", (w, h), memoryview(raw)[m.end():m.end() + w * h * 3], "raw", "RGB", 0, 1)


def signature(raw: bytes, extra: object = ()) -> int:
    """A fast fingerprint of a raw capture plus whatever else shapes the picture (blacked-out areas, mask).
    crc32 + adler32 of 22 MB take ~3 ms; a cryptographic hash would take 20."""
    return (zlib.crc32(raw) << 32 | zlib.adler32(raw)) ^ (hash(repr(extra)) & 0xFFFFFFFF)


def resize_parallel(im: Image.Image, size: tuple[int, int], parts: int = 4) -> Image.Image:
    """Resize with the rows split over threads: Pillow releases the GIL while it works, so two halves take
    about 60 % of the time of one call. The seams are exact (each strip reads its own source rows)."""
    w, h = size
    if im.size == size:
        return im
    if parts < 2 or h < 64 or im.size[1] < 64:
        return im.resize(size, RESIZE)
    out = Image.new("RGB", size)
    bounds = [round(h * i / parts) for i in range(parts + 1)]
    sy = im.size[1] / h

    def work(i: int) -> None:
        y0, y1 = bounds[i], bounds[i + 1]
        # a strip of the source (with a little margin so the filter sees its neighbours), resized to the strip
        pad = 2
        s0, s1 = max(0.0, (y0 - pad) * sy), min(float(im.size[1]), (y1 + pad) * sy)
        top = max(0, y0 - pad)
        strip = im.resize((w, round((s1 - s0) / sy)), RESIZE, box=(0, s0, im.size[0], s1))
        out.paste(strip.crop((0, y0 - top, w, y1 - top)), (0, y0))

    threads = [threading.Thread(target=work, args=(i,)) for i in range(1, parts)]
    for t in threads:
        t.start()
    work(0)
    for t in threads:
        t.join()
    return out


# ---------------------------------------------------------------- frame reuse

class FrameCache:
    """The last encoded frame, by signature. Asking for a capture whose signature is the one just encoded returns
    the same JPEG text without resizing or encoding again."""

    def __init__(self) -> None:
        self.sig: int | None = None
        self.data: str = ""
        self.lock = threading.Lock()

    def get(self, sig: int) -> str | None:
        with self.lock:
            return self.data if sig == self.sig and self.data else None

    def put(self, sig: int, data: str) -> None:
        with self.lock:
            self.sig, self.data = sig, data


# ---------------------------------------------------------------- deciding what to send

# Tasks that only look at one window and change nothing ("summarise this page"): the rest of the screen can stay
# out of the picture. Nothing that moves between apps, acts, or names another window.
_READ_VERB = r"(?:summari[sz]e|explain|read|translate|proofread|review|describe|what(?:'s| is| does)|tell me what)"
_THIS_WIN = r"(?:this|the (?:current|open|front))\s+(?:page|window|tab|email|e-?mail|message|document|doc|file|article|code|error|chat|thread|post|pdf)"
FOCUS_ONLY = re.compile(rf"^\W*(?:nimbus\W+)?(?:please\s+)?{_READ_VERB}\b[^.?!]*?\b{_THIS_WIN}", re.I)
FOCUS_BLOCK = re.compile(r"\b(?:then|and then|after that|also|open|switch|go to|copy|paste|send|reply|click|type|close|"
                         r"save|delete|move|drag|in (?:the )?(?:other|second|next)|on (?:the )?(?:other|second) (?:screen|monitor)|"
                         r"all (?:my )?windows|every window|screen)\b", re.I)


def focus_only(text: str) -> bool:
    """True when the request is just about looking at the window in front."""
    return bool(FOCUS_ONLY.search(text)) and not FOCUS_BLOCK.search(text)


CLIPBOARD = re.compile(r"\b(?:clipboard|what i(?:'ve)? copied|(?:the )?(?:text|link|thing) i (?:just )?copied|copied (?:text|link))\b", re.I)


def clipboard_task(text: str) -> bool:
    """A question about the clipboard text: the answer route has it, so no screenshot is needed at all."""
    return bool(CLIPBOARD.search(text))


def pad_box(box: tuple[int, int, int, int], iw: int, ih: int, pad: int = 12) -> tuple[int, int, int, int]:
    x, y, w, h = box
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(iw, x + w + pad), min(ih, y + h + pad)
    return x0, y0, x1 - x0, y1 - y0


def edge_for(cfg: dict, prov: dict | None, default: int) -> int:
    """The long edge (px) of the screenshot for a model: the provider's own `image_edge`, else the config's
    `vision.image_edge`, else the default. A local vision model pays prefill time per 28x28 patch, so a smaller
    picture is the biggest speed knob there; keep it at the default for Claude."""
    for src in (prov or {}, (cfg.get("vision") or {})):
        try:
            v = int(src.get("image_edge") or 0)
        except (TypeError, ValueError):
            v = 0
        if 512 <= v <= 4096:
            return v
    return default
