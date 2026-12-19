"""Blur for privacy: a real pixel operation on a captured frame (never a translucent veil)."""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

CACHE = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / "nimbus-blur"
BLOCK = 12  # mosaic block in layout points: unreadable at any text size


def pixelate(frame, rect_px: tuple[float, float, float, float], block: int = BLOCK):
    """The region of a PIL frame (rect in frame pixels) as a mosaic image."""
    from PIL import Image
    x, y, w, h = [int(round(v)) for v in rect_px]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(frame.width, x + max(w, 1)), min(frame.height, y + max(h, 1))
    if x1 <= x0 or y1 <= y0:
        raise ValueError("blur region is outside the frame")
    crop = frame.crop((x0, y0, x1, y1)).convert("RGB")
    bw, bh = max(1, crop.width // block), max(1, crop.height // block)
    return crop.resize((bw, bh), Image.BILINEAR).resize(crop.size, Image.NEAREST)


def capture(frame, rect_layout, origin: tuple[float, float], px_per_pt: float, name: str) -> str:
    """Pixelate a layout-point rect of `frame` (a capture of the monitor at `origin`), save it, return a file:// URL."""
    x, y, w, h = rect_layout
    img = pixelate(frame, ((x - origin[0]) * px_per_pt, (y - origin[1]) * px_per_pt, w * px_per_pt, h * px_per_pt),
                   max(4, round(BLOCK * px_per_pt)))
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{name}-{int(time.time() * 1000) % 10**9}.png"
    img.save(path)
    return path.as_uri()


def sweep(older_than: float = 600.0) -> None:
    try:
        for p in CACHE.glob("*.png"):
            if time.time() - p.stat().st_mtime > older_than:
                p.unlink()
    except OSError:
        pass
