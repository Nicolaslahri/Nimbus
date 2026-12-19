"""Blur for privacy: a real pixel operation on a captured frame (never a translucent veil)."""
from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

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


_LOCK = threading.Lock()
_EXPIRY: dict[str, float] = {}      # path -> monotonic-free wall time after which it is deleted
TTL_DEFAULT = 900.0                 # a blur that is never released is still gone after 15 minutes


def _path_of(url: str) -> Path | None:
    if not url.startswith("file://"):
        return None
    p = Path(url2pathname(urlparse(url).path))   # file:///C:/x -> C:\x on Windows (a bare path would be /C:/x and never match)
    return p if p.parent == CACHE else None   # only ever touch our own files


def capture(frame, rect_layout, origin: tuple[float, float], px_per_pt: float, name: str,
            ttl: float | None = TTL_DEFAULT) -> str:
    """Pixelate a layout-point rect of `frame` (a capture of the monitor at `origin`), save it, return a file:// URL.
    The file is private (0600, dir 0700) and is deleted after `ttl` seconds or on release(), whichever is first."""
    x, y, w, h = rect_layout
    img = pixelate(frame, ((x - origin[0]) * px_per_pt, (y - origin[1]) * px_per_pt, w * px_per_pt, h * px_per_pt),
                   max(4, round(BLOCK * px_per_pt)))
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe = "".join(c for c in name if c.isalnum() or c in "-_") or "blur"
    path = CACHE / f"{safe}-{time.time_ns() // 1000 % 10**12}-{os.getpid()}.png"
    img.save(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if ttl:
        expire(path.as_uri(), ttl)
    return path.as_uri()


def expire(url: str, after: float) -> None:
    """Delete the captured image `after` seconds from now (a daemon timer; sweep() is the backstop)."""
    p = _path_of(url)
    if p is None:
        return
    with _LOCK:
        _EXPIRY[str(p)] = time.time() + after
    t = threading.Timer(max(0.0, after), release, (url,))
    t.daemon = True
    t.start()


def release(url: str) -> bool:
    """Delete the captured image now (drawing removed, cleared or expired). True if a file was removed."""
    p = _path_of(url)
    if p is None:
        return False
    with _LOCK:
        _EXPIRY.pop(str(p), None)
    try:
        p.unlink()
        return True
    except OSError:
        return False


def sweep(older_than: float = 600.0) -> int:
    """Backstop: delete expired captures and any stray file older than `older_than`. Returns how many went."""
    n, now = 0, time.time()
    try:
        files = list(CACHE.glob("*.png"))
    except OSError:
        return 0
    for p in files:
        with _LOCK:
            due = _EXPIRY.get(str(p))
        try:
            if (due is not None and now >= due) or (due is None and now - p.stat().st_mtime > older_than):
                p.unlink()
                with _LOCK:
                    _EXPIRY.pop(str(p), None)
                n += 1
        except OSError:
            pass
    return n
