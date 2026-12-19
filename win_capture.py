"""Fast screen capture for Windows: the Windows side of grim.

grab(bbox)          any rectangle of the virtual desktop (physical pixels, may be negative on a left/top monitor);
                    a rectangle with no pixel on the desktop raises instead of coming back black
grab_window(hwnd)   one window through PrintWindow, so a window that is partly or wholly off the desktop still
                    captures (winsys.capture uses it for exactly that case)
virtual_screen()    the desktop rectangle (left, top, right, bottom), or None when it cannot be read

Backends, tried in order and remembered after the first success:
  dxcam   DXGI desktop duplication (NIMBUS_CAPTURE=dxcam only: fastest, but it needs a GPU output, returns no
          frame when nothing changed, and only sees the primary output, so rectangles outside the primary monitor
          are left to mss; it is opt-in)
  mss     GDI BitBlt through ctypes, no Pillow round trip; roughly 2-4x faster than ImageGrab on a 4K desktop
  pillow  ImageGrab.grab, always present (Pillow is a hard dependency)
A backend that raises is dropped for the rest of the run and the next one is used, so a missing optional package or
a driver quirk never costs a screenshot. NIMBUS_CAPTURE=pillow|mss|dxcam forces one first.

Everything Windows-only is imported inside functions; this module imports cleanly on Linux (and is unit tested there
with fake backends)."""
from __future__ import annotations

import ctypes
import os
import sys
import threading

from PIL import Image

_ORDER_DEFAULT = ("mss", "pillow")
_dead: set[str] = set()
_fails: dict[str, int] = {}
_tls = threading.local()
_lock = threading.Lock()
last_backend: str | None = None  # which backend produced the latest grab (for the debug report and benchmark)


def _order() -> list[str]:
    want = os.environ.get("NIMBUS_CAPTURE", "").strip().lower()
    order = list(_ORDER_DEFAULT)
    if want in ("dxcam", "mss", "pillow"):
        order = [want] + [b for b in ("mss", "pillow") if b != want]
    return [b for b in order if b not in _dead]


def _norm(bbox) -> tuple[int, int, int, int]:
    l, t, r, b = (int(round(v)) for v in bbox)
    if r <= l or b <= t:
        raise ValueError(f"empty capture region {bbox!r}")
    return l, t, r, b


class _MssHandle:
    """One mss instance owned by a thread. threading.local drops it when the thread ends, and __del__ then releases
    its GDI handles, so short-lived worker threads do not leak them."""

    def __init__(self):
        import mss  # optional
        self.sct = mss.mss()

    def close(self):
        sct, self.sct = self.sct, None
        if sct is not None:
            try:
                sct.close()
            except Exception:  # noqa: BLE001
                pass

    __del__ = close


def _grab_mss(bbox) -> Image.Image:
    h = getattr(_tls, "mss", None)
    if h is None:
        h = _tls.mss = _MssHandle()  # one per thread: its GDI handles are thread-bound
    l, t, r, b = bbox
    shot = h.sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
    return Image.frombytes("RGB", shot.size, bytes(shot.bgra), "raw", "BGRX")


def _grab_pillow(bbox) -> Image.Image:
    from PIL import ImageGrab
    # all_screens: without it only the primary monitor can be captured, whatever the bbox says.
    return ImageGrab.grab(bbox=bbox, all_screens=True).convert("RGB")


class _Unsupported(Exception):
    """A backend cannot answer this particular request; try the next one, and do not count it as a failure."""


def _primary_size() -> tuple[int, int] | None:
    try:
        u = ctypes.WinDLL("user32")
        w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1)  # SM_CXSCREEN / SM_CYSCREEN: the primary monitor
        return (w, h) if w > 0 and h > 0 else None
    except Exception:  # noqa: BLE001
        return None


def _grab_dxcam(bbox) -> Image.Image:
    import dxcam  # optional
    # dxcam.create() with no output index duplicates the primary output only, and region= is relative to that
    # output. The primary monitor's origin is (0, 0) by definition, so a rectangle inside it maps 1:1; anything
    # else (another monitor, or spanning several) is mss's job.
    size = _primary_size()
    if size is None or bbox[0] < 0 or bbox[1] < 0 or bbox[2] > size[0] or bbox[3] > size[1]:
        raise _Unsupported("region is not inside the primary monitor")
    cam = getattr(_tls, "dxcam", None)
    if cam is None:
        cam = _tls.dxcam = dxcam.create(output_color="RGB")
    frame = cam.grab(region=bbox)
    if frame is None:  # nothing changed since the last frame: not an error, but this backend cannot answer now
        raise _Unsupported("dxcam returned no frame")
    return Image.fromarray(frame)


_BACKENDS = {"mss": _grab_mss, "pillow": _grab_pillow, "dxcam": _grab_dxcam}


def _dpi_aware():
    """Per-monitor DPI awareness for the current thread so rectangles and pixels are the same units."""
    try:
        import winsys
        return winsys._Dpi()
    except Exception:  # noqa: BLE001
        return _Null()


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def virtual_screen() -> tuple[int, int, int, int] | None:
    """The whole desktop (every monitor) as (left, top, right, bottom); None off Windows or when it cannot be read."""
    if sys.platform != "win32":
        return None
    try:
        u = ctypes.WinDLL("user32")
        l, t = u.GetSystemMetrics(76), u.GetSystemMetrics(77)  # SM_X/YVIRTUALSCREEN
        w, h = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
        return (l, t, l + w, t + h) if w > 0 and h > 0 else None
    except Exception:  # noqa: BLE001
        return None


def grab(bbox) -> Image.Image:
    """RGB image of `bbox` = (left, top, right, bottom) in virtual-desktop pixels. A rectangle that does not touch
    the desktop at all raises ValueError (GDI would hand back a black image and hide the mistake)."""
    global last_backend
    bbox = _norm(bbox)
    vs = virtual_screen()
    if vs and (bbox[2] <= vs[0] or bbox[0] >= vs[2] or bbox[3] <= vs[1] or bbox[1] >= vs[3]):
        raise ValueError(f"capture region {bbox!r} is outside the desktop {vs!r}")
    err: Exception | None = None
    with _dpi_aware():
        for name in _order():
            try:
                img = _BACKENDS[name](bbox)
            except _Unsupported as e:
                err = e
                continue
            except Exception as e:  # noqa: BLE001
                err = e
                # A missing package is final; anything else (secure desktop, display change) may be a one-off, so a
                # backend is only dropped after three failures in a row. Pillow is the last resort and never dropped.
                with _lock:
                    _fails[name] = _fails.get(name, 0) + 1
                    if name != "pillow" and (isinstance(e, ImportError) or _fails[name] >= 3):
                        _dead.add(name)
                continue
            _fails[name] = 0
            last_backend = name
            return img
    raise RuntimeError(f"screen capture failed: {err}")


# ------------------------------------------------------------------ one window

def grab_window(hwnd: int, fallback_bbox=None) -> Image.Image:
    """A window's own pixels through PrintWindow(PW_RENDERFULLCONTENT), which works for a window that is covered
    by others and for GPU-drawn apps (Chrome, Electron). If that gives nothing (a black or failed result), the
    screen rectangle `fallback_bbox` is grabbed instead."""
    try:
        with _dpi_aware():
            img = _print_window(hwnd)
        if img is not None and img.getbbox() is not None:  # an all-black image means the window refused
            return img
    except Exception:  # noqa: BLE001
        pass
    if fallback_bbox is None:
        raise RuntimeError("window capture failed and no fallback region given")
    return grab(fallback_bbox)


def _print_window(hwnd: int) -> Image.Image | None:  # pragma: no cover - Windows only
    from ctypes import wintypes as w
    u = ctypes.WinDLL("user32", use_last_error=True)
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    r = w.RECT()
    if not u.GetWindowRect(w.HWND(hwnd), ctypes.byref(r)):
        return None
    wd, ht = r.right - r.left, r.bottom - r.top
    if wd < 8 or ht < 8:
        return None
    for fn, res, args in (
            (u.GetDC, w.HDC, [w.HWND]), (u.ReleaseDC, ctypes.c_int, [w.HWND, w.HDC]),
            (u.PrintWindow, w.BOOL, [w.HWND, w.HDC, w.UINT]),
            (g.CreateCompatibleDC, w.HDC, [w.HDC]), (g.CreateCompatibleBitmap, w.HBITMAP, [w.HDC, ctypes.c_int, ctypes.c_int]),
            (g.SelectObject, w.HGDIOBJ, [w.HDC, w.HGDIOBJ]), (g.DeleteObject, w.BOOL, [w.HGDIOBJ]),
            (g.DeleteDC, w.BOOL, [w.HDC]),
            (g.GetDIBits, ctypes.c_int, [w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT])):
        fn.restype, fn.argtypes = res, args

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                    ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                    ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                    ("biClrImportant", w.DWORD)]
    bih = BIH(ctypes.sizeof(BIH), wd, -ht, 1, 32, 0, 0, 0, 0, 0, 0)  # negative height = top-down rows
    buf = ctypes.create_string_buffer(wd * ht * 4)
    sdc = u.GetDC(None)
    mdc = g.CreateCompatibleDC(sdc)
    bmp = g.CreateCompatibleBitmap(sdc, wd, ht)
    old = g.SelectObject(mdc, bmp)
    try:
        ok = u.PrintWindow(w.HWND(hwnd), mdc, 2)  # PW_RENDERFULLCONTENT
        if not ok:
            return None
        g.SelectObject(mdc, old)
        if not g.GetDIBits(mdc, bmp, 0, ht, buf, ctypes.byref(bih), 0):
            return None
    finally:
        g.DeleteObject(bmp)
        g.DeleteDC(mdc)
        u.ReleaseDC(None, sdc)
    return Image.frombuffer("RGB", (wd, ht), buf, "raw", "BGRX", 0, 1)


def reset() -> None:
    """Forget dropped backends (tests, and after the user installs mss/dxcam)."""
    with _lock:
        _dead.clear()
        _fails.clear()
    h = getattr(_tls, "mss", None)
    if h is not None:
        h.close()
    for k in ("mss", "dxcam"):
        if hasattr(_tls, k):
            delattr(_tls, k)
