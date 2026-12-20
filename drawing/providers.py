"""Glue between what nimbusd already knows (page elements, marks, windows, OCR) and the anchor resolver.

Every function here is pure: it takes plain data and returns a provider callable for drawing.anchors.Sources.
"""
from __future__ import annotations

import csv
import io
import shutil
import subprocess
from typing import Callable

from .anchors import Sources, Word
from .geometry import Box, ShotMap


def css_to_box(css: list[float], page: dict, win: dict, screen: str = "") -> Box:
    """A page element's CSS box [x, y, w, h] -> layout points, with the same maths as Task.point() for web_click:
    the window's width over the viewport's CSS width (side panel included), anchored at the page's top-left."""
    vw, vh = page["viewport"]
    side = max(0, (page.get("chrome") or [0, 0])[0])
    f = win["lsize"][0] / max(1, vw + side)
    top = win["lat"][1] + win["lsize"][1] - vh * f
    return Box(win["lat"][0] + css[0] * f, top + css[1] * f, css[2] * f, css[3] * f, screen, "dom")


def dom_provider(page: dict | None, win: dict | None, screen: str = "") -> Callable[[int], Box | None]:
    els = {e.get("n"): e for e in (page or {}).get("elements", [])} if page else {}

    def get(n: int) -> Box | None:
        e = els.get(n)
        if not (e and win and page and e.get("box")):
            return None
        return css_to_box(e["box"], page, win, screen)
    return get


def dom_named(page: dict | None, win: dict | None, screen: str = "") -> Callable[[str], list[Box]]:
    def find(text: str) -> list[Box]:
        t = text.lower().strip()
        out = []
        for e in (page or {}).get("elements", []) if page else []:
            name = str(e.get("name", "")).lower()
            if e.get("box") and win and (name == t or (len(t) > 2 and t in name)):
                out.append((name != t, css_to_box(e["box"], page, win, screen)))
        return [b for _, b in sorted(out, key=lambda x: x[0])]
    return find


def marks_provider(marks: list[dict], screen: str = "") -> Callable[[str], Box | None]:
    """marks: [{"id":"m7","box":[x,y,w,h],"name":..}] with boxes already in layout points (marks.py adds the window origin)."""
    by = {m["id"]: m for m in marks or []}

    def get(i: str) -> Box | None:
        m = by.get(i)
        return Box(*m["box"], screen, "a11y") if m and m.get("box") else None
    return get


def marks_named(marks: list[dict], screen: str = "") -> Callable[[str], list[Box]]:
    def find(text: str) -> list[Box]:
        t = text.lower().strip()
        hit = [m for m in marks or [] if m.get("box") and (str(m.get("name", "")).lower() == t or (len(t) > 2 and t in str(m.get("name", "")).lower()))]
        hit.sort(key=lambda m: str(m.get("name", "")).lower() != t)
        return [Box(*m["box"], screen, "a11y") for m in hit]
    return find


def windows_provider(clients: list[dict], active: str = "", screen: str = "") -> Callable[[str], Box | None]:
    from .resolve_win import WinResolver
    res = WinResolver(clients, active, screen)
    return res.box


def window_address_provider(clients: list[dict], active: str = "") -> Callable[[str], str]:
    """"active" | address | class or title word -> the real window address ("" when no mapped window matches)."""
    from .resolve_win import WinResolver
    res = WinResolver(clients, active)
    return lambda which: str((res.find(which) or {}).get("address", ""))


def window_at_provider(clients: list[dict], screen: str = "") -> Callable[[float, float], tuple[str, Box] | None]:
    """The topmost mapped window under a layout point (clients are in stacking order, front first)."""
    def at(x: float, y: float):
        for c in sorted((c for c in clients if c.get("mapped", True)), key=lambda c: c.get("focusHistoryID", 99)):
            b = Box(c["at"][0], c["at"][1], c["size"][0], c["size"][1], screen, "win")
            if b.contains(x, y):
                return c["address"], b
        return None
    return at


def words_from_tsv(tsv: str, shot: ShotMap) -> list[Word]:
    """Tesseract TSV (screenshot px) -> Word boxes in layout points. conf is 0-100 there, 0-1 here."""
    out = []
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        try:
            txt, conf = (r.get("text") or "").strip(), float(r.get("conf", -1))
            if not txt or conf < 0:
                continue
            x, y, w, h = (float(r[k]) for k in ("left", "top", "width", "height"))
            for b in shot.rect(x, y, max(w, 1), max(h, 1))[:1]:
                out.append(Word(txt, Box(b.x, b.y, b.w, b.h, shot.name, "ocr"), conf / 100.0))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def ocr_provider(image_path: str, shot: ShotMap) -> Callable[[], list[Word]]:
    """Lazy OCR of the screenshot with the tesseract CLI when installed (cached after the first call)."""
    cache: list[list[Word]] = []

    def get() -> list[Word]:
        if not cache:
            words: list[Word] = []
            exe = shutil.which("tesseract")
            if exe and image_path:
                try:
                    tsv = subprocess.run([exe, image_path, "-", "--psm", "11", "tsv"], capture_output=True, text=True,
                                         timeout=12, encoding="utf-8", errors="replace").stdout
                    words = words_from_tsv(tsv, shot)
                except (OSError, subprocess.SubprocessError):
                    words = []
            cache.append(words)
        return cache[0]
    return get


OCR_INSTALL_HINT = "sudo pacman -S tesseract tesseract-data-eng (Arch) or sudo apt install tesseract-ocr (Debian, Ubuntu)"


def ocr_available() -> bool:
    """Text search on the screen needs grim and an engine: the tesseract program (called directly: no pytesseract, no
    gi) or the GPU worker (it has tesseract as the fallback, so the program stays the requirement)."""
    return bool(shutil.which("tesseract") and shutil.which("grim"))


def _png_width(data: bytes) -> int:
    return int.from_bytes(data[16:20], "big") if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 24 else 0


def words_from_tsv_layout(tsv: str, shot: ShotMap, scale: float) -> list[Word]:
    """Tesseract TSV of a grab of the whole monitor (image px; scale = image px per layout point) -> Words in layout points."""
    out = []
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        try:
            txt, conf = (r.get("text") or "").strip(), float(r.get("conf", -1))
            if not txt or conf < 0:
                continue
            x, y, w, h = (float(r[k]) / scale for k in ("left", "top", "width", "height"))
            out.append(Word(txt, Box(shot.x + x, shot.y + y, max(w, 1.0), max(h, 1.0), shot.name, "ocr"), conf / 100.0))
        except (ValueError, KeyError, TypeError, ZeroDivisionError):
            continue
    return out


def screen_ocr_provider(shot: ShotMap, run=subprocess.run, timeout: float = 20.0) -> Callable[[], list[Word]] | None:
    """Lazy OCR of the monitor the model sees (Linux: grim grab piped to the tesseract CLI, cached after the first call
    for a few seconds). None when tesseract or grim is missing: the anchor error then says so in plain words."""
    if not ocr_available():
        return None
    import tempfile
    import time
    cache: list = []

    def get() -> list[Word]:
        if cache and time.time() - cache[0] < 3.0:
            return cache[1]
        words: list[Word] = []
        geo = f"{round(shot.x)},{round(shot.y)} {round(shot.w)}x{round(shot.h)}"
        try:
            png = run(["grim", "-g", geo, "-t", "png", "-"], capture_output=True, timeout=15).stdout
            width = _png_width(png)
            if width:
                with tempfile.NamedTemporaryFile(suffix=".png") as f:
                    f.write(png)
                    f.flush()
                    from . import resolve_ocr
                    try:
                        from . import gpu_ocr
                        lines = gpu_ocr.engine().read(f.name)      # warm GPU worker; None -> tesseract below
                    except Exception:  # noqa: BLE001
                        lines = None
                    if lines is not None:
                        words = resolve_ocr.words_from_rapid_layout(lines, shot, width / max(shot.w, 1.0))
                        cache[:] = [time.time(), words]
                        return words
                    tsv = run([shutil.which("tesseract") or "tesseract", f.name, "-", "--psm", "11", "tsv"], capture_output=True,
                              text=True, timeout=timeout, encoding="utf-8", errors="replace").stdout
                words = words_from_tsv_layout(tsv, shot, width / max(shot.w, 1.0))
        except (OSError, subprocess.SubprocessError):
            words = []
        cache[:] = [time.time(), words]
        return words
    return get


def build_sources(shot: ShotMap, *, page=None, win=None, marks=None, clients=None, active="", image_path="",
                  words=None, dom_id=None, dom_by_id=None, elements=None, labels=None, screen_ocr=False) -> Sources:
    """The Sources for one request. Everything optional."""
    name = shot.name
    src = Sources(shot=shot)
    if page and win:
        src.dom = dom_provider(page, win, name)
        named = dom_named(page, win, name)
        src.named = named
    if marks:
        src.marks = marks_provider(marks, name)
        mn = marks_named(marks, name)
        prev = src.named
        src.named = (lambda t: (prev(t) if prev else []) or mn(t))
    if clients is not None:
        src.windows = windows_provider(clients, active, name)
        src.window_at = window_at_provider(clients, name)
        src.window_addr = window_address_provider(clients, active)
    src.words = words or (ocr_provider(image_path, shot) if image_path else None) or (screen_ocr_provider(shot) if screen_ocr else None)
    src.dom_id, src.dom_by_id = dom_id, dom_by_id
    boxes: list[Box] = []
    if page and win:
        boxes += [css_to_box(e["box"], page, win, name) for e in page.get("elements", []) if e.get("box")]
    boxes += [Box(*m["box"], name, "a11y") for m in marks or [] if m.get("box")]
    src.elements = elements or ((lambda: boxes) if boxes else None)
    src.labels = labels or {**{f"n{e.get('n')}": e.get("name", "") for e in (page or {}).get("elements", [])},
                            **{m["id"]: m.get("name", "") for m in marks or []}}
    return src
