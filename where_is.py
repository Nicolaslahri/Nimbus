"""'Show me where X is': find X locally and draw on it, with no model call.

Order: page elements (browser in front), the focused window's accessibility tree, window names, then OCR of one
screenshot. A hit becomes one {"do":"draw"} action in screenshot pixels. A miss returns a short hint for the model's
single fallback turn. Locators are plain callables so tests plug in fakes."""
from __future__ import annotations

import base64
import os
import re
import tempfile
import threading
import time
from typing import Callable

LEAD = re.compile(r"^(?:(?:hey |ok |okay )?nimbus[,. ]+)?(?:please |pls )?(?:can you |could you |would you |will you )?", re.I)
SCREEN_TAIL = r"(?:\s+(?:on|in|at)\s+(?:the\s+|my\s+|this\s+)?(?:screen|page|window|display|monitor|desktop|tab))?"
DEICTIC = re.compile(r"^(?:it|this|that|these|those|here|there|them|everything|all|selection|what i selected|"
                     r"the (?:selection|selected \w+)|me|you)$", re.I)
NOT_UI = re.compile(r"\b(?:nearest|closest|best|cheapest|capital|city|country|located|address|store|shop|restaurant|"
                    r"hotel|station|airport|my (?:mom|mum|dad|wife|husband|friend|keys|phone|car)|everest|moon|sun)\b", re.I)

EXPLICIT = [  # a cue that this is about the screen
    re.compile(r"^(?:show|tell) me where (?:(?:is|are) )?(?:the |my |a )?(.+?)(?: (?:is|are))?" + SCREEN_TAIL + r"$", re.I),
    re.compile(r"^(?:point|look|show|zoom)(?: me)?(?: at| to| towards?)\s+(?:the |my |a )?(.+?)" + SCREEN_TAIL + r"$", re.I),
    re.compile(r"^(?:highlight|circle|spotlight|mark|underline)\s+(?:the |my |a )?(.+?)" + SCREEN_TAIL + r"$", re.I),
    re.compile(r"^(?:find|locate|spot)\s+(?:the |my |a )?(.+?)\s+(?:on|in)\s+(?:the |my |this )?(?:screen|page|window|display|desktop)$", re.I),
    re.compile(r"^where(?:'s| is| are) (?:the |my |a )?(.+?)\s+(?:on|in)\s+(?:the |my |this )?(?:screen|page|window|display|desktop)$", re.I),
]
BARE_APP = re.compile(r"^where(?:'s| is| are) (?:the |my )?([\w.+-]+(?: [\w.+-]+)?) (?:window|app|application)$", re.I)   # "where is claude window"
BARE = re.compile(r"^where(?:'s| is| are) (?:the |my )(.+)$", re.I)   # "where is the clock": needs the article and few words


# Things that are not words printed on the screen: the clock is digits in a bar, the battery an icon, a window is a
# frame. Reading the screen for these word-for-word finds a look-alike ("clock" -> "Clone"), so OCR never answers them.
SEMANTIC = re.compile(
    r"^(?:the |my )?(?:clock|time|date|battery|volume|sound|audio|brightness|wi-?fi|network|bluetooth|tray|system tray|"
    r"status ?bar|task ?bar|top ?bar|menu ?bar|bar|panel|dock|launcher|notifications?|wallpaper|background|desktop|cursor|"
    r"mouse(?: pointer)?|workspaces?|(?:active|focused|current|open|main) window|windows?|screen|monitor)$", re.I)
WINDOW_WORDS = re.compile(r"\s+(?:window|app|application|program)$", re.I)


def is_semantic(target: str) -> bool:
    return bool(SEMANTIC.match(" ".join(target.split())))


def parse(text: str) -> str | None:
    """The thing to find, or None when this is not a 'where is it on my screen' request."""
    text = " ".join(text.split())
    t = LEAD.sub("", text.strip()).strip().rstrip(".!?").strip()
    t = re.sub(r"(?:\s*,?\s+(?:please|pls|thanks|thank you|for me|now))+$", "", t, flags=re.I).strip()
    if not t or len(t) > 90:
        return None
    for rx in EXPLICIT:
        m = rx.match(t)
        if m:
            return _clean(m.group(1))
    m = BARE_APP.match(t)
    if m:
        return _clean(m.group(1) + " window")
    m = BARE.match(t)
    if m and len(m.group(1).split()) <= 4 and not NOT_UI.search(t):
        return _clean(m.group(1))
    return None


def _clean(target: str) -> str | None:
    target = re.sub(r"(^|\s)['\"“”‘’]+|['\"“”‘’]+(?=\s|$)", r"\1", target.strip()).strip()   # 'Send' button: quotes around a word
    target = re.sub(r"\s+(?:is|are)$", "", target).strip()
    target = re.sub(r"\s+(?:button|icon)$", "", target, flags=re.I) if len(target.split()) > 1 else target
    if not target or DEICTIC.match(target) or NOT_UI.search(target):
        return None
    return target


SECONDS = 60.0   # a where-is answer stays a minute: long enough to look up from what you were doing


def action_for(box, screen, target: str, shape: str = "circle") -> dict | None:
    """A draw action in screenshot pixels around a layout-point box, or None when it is off this screenshot."""
    try:
        # float pixels, not screen.to_image's rounded ints: on a downscaled screenshot one pixel is more than one
        # layout point, so rounding the corner and the size separately drew the ring off the word's centre
        from drawing.geometry import ShotMap
        sm = screen if hasattr(screen, "image_rects") else ShotMap.of(screen)
        parts = sm.image_rects(box)
        if not parts:
            return None
        px, py, w, h = max(parts, key=lambda r: r[2] * r[3])
        iw, ih = getattr(screen, "iw", 0), getattr(screen, "ih", 0)
        if iw and (px >= iw or py >= ih or px + w < 0 or py + h < 0):
            return None
        px, py = px - (max(8.0, w) - w) / 2, py - (max(8.0, h) - h) / 2     # a tiny box grows around its centre
        w, h = max(8.0, w), max(8.0, h)
        px, py = round(min(max(0.0, px), max(0.0, (iw or px + w) - w)), 1), round(min(max(0.0, py), max(0.0, (ih or py + h) - h)), 1)
        w, h = round(w, 1), round(h, 1)
    except (ValueError, TypeError, AttributeError):
        return None
    return {"do": "draw", "shape": shape, "at": {"px": [px, py], "wh": [w, h]}, "label": target, "seconds": SECONDS}


def locate(target: str, finders: list[tuple[str, Callable[[str], object]]], budget: float = 1.5):
    """First (source, box) a finder returns, or None. Finders must be quick or time-box themselves; no new finder
    starts once `budget` seconds are used."""
    end = time.time() + budget
    for name, f in finders:
        if time.time() > end:
            break
        try:
            box = f(target)
        except Exception:  # noqa: BLE001  (one broken source must not stop the others)
            continue
        if box is not None:
            return name, box
    return None


def timeboxed(fn: Callable[[], object], seconds: float):
    """fn() with a deadline: the result, or None when it takes longer (the work is left to finish in a thread)."""
    out: list = []
    th = threading.Thread(target=lambda: out.append(fn()), daemon=True)
    th.start()
    th.join(seconds)
    return out[0] if out else None


_A11Y_CACHE: dict = {}   # window title -> (stamp, A11yResolver)
A11Y_TTL = 4.0


def a11y_finder(window: dict | None, tree_fn: Callable | None = None, now: Callable[[], float] = time.time):
    """Finder over the focused window's accessibility tree (cached for a few seconds: the tree walk is the slow part)."""
    def find(target: str):
        if not window or not window.get("lat"):
            return None
        from drawing import resolve_a11y as ra
        from drawing.geometry import Box  # noqa: F401
        key = window.get("title", "")
        hit = _A11Y_CACHE.get(key)
        if hit and now() - hit[0] < A11Y_TTL:
            res = hit[1]
        else:
            tree = (tree_fn or ra.atspi_tree)(key)
            if not tree:
                return None
            nodes = ra.flatten(tree, tuple(window["lat"]), "", relative=True)
            res = ra.A11yResolver(nodes)
            _A11Y_CACHE[key] = (now(), res)
        found = res.named(target)
        return found[0] if found else None
    return find


def dom_finder(page, win, screen_name: str):
    def find(target: str):
        if not (page and win):
            return None
        from drawing import providers
        found = providers.dom_named(page, win, screen_name)(target)
        return found[0] if found else None
    return find


def window_finder(windows: list[dict]):
    """A window whose app or title holds the words ('where is firefox')."""
    from drawing.geometry import Box

    def find(target: str):
        t = WINDOW_WORDS.sub("", target.lower().strip()).strip() or target.lower().strip()
        if len(t) < 3:
            return None
        best = None
        for w in windows:
            app, title = str(w.get("app", "")).lower(), str(w.get("title", "")).lower()
            if "box" in w and not w["box"]:
                continue   # not on this screen: a circle there would point at nothing
            if app == "nimbus" and t != "nimbus":
                continue   # our own bar is never what "where is the window" means
            score = 2 if t == app else 1 if (t in app or t in title) else 0
            if score and w.get("lat") and w.get("lsize") and (best is None or score > best[0]):
                best = (score, w)
        if not best:
            return None
        w = best[1]
        return Box(w["lat"][0], w["lat"][1], w["lsize"][0], w["lsize"][1], "", "win")
    return find


def _gpu_words(full_fn: Callable, shot_map):
    """Words of the full-resolution screen read by the warm GPU worker, or None when it is not up (tesseract then)."""
    try:
        from drawing import gpu_ocr, resolve_ocr as ro
        eng = gpu_ocr.engine()
        if not eng.ready:
            return None
        got = full_fn()
        lines = eng.read(got[0]) if got else None
        if lines is None:
            return None
        return ro.words_from_rapid_layout(lines, shot_map, got[1] / max(shot_map.w, 1.0))
    except Exception:  # noqa: BLE001
        return None


def ocr_finder(shot_fn: Callable[[], str], shot_map, backend: Callable | None = None, full_fn: Callable | None = None):
    """OCR of one screenshot (written to a temp file): the warm GPU worker when it is up, else tesseract; empty when
    no engine is installed. The words of the last image are kept for 2 s, so a second look at the same screen is free."""
    seen: list = []

    def find(target: str):
        from drawing import resolve_ocr as ro
        if backend is None and full_fn is not None:
            if seen and seen[0] == "gpu" and time.time() - seen[1] < 1.0:
                return ro.match_words(target, seen[2], strict=True)
            gw = _gpu_words(full_fn, shot_map)
            if gw is not None:
                seen[:] = ["gpu", time.time(), gw]
                return ro.match_words(target, gw, strict=True)
        b64 = shot_fn()
        if not b64:
            return None
        if seen and seen[0] == hash(b64) and time.time() - seen[1] < 2.0:
            return ro.match_words(target, seen[2], strict=True)
        fd, path = tempfile.mkstemp(suffix=".jpg", prefix="nimbus-where-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(base64.b64decode(b64))
            words = (backend or ro.auto_backend)(path, shot_map)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        seen[:] = [hash(b64), time.time(), words]
        return ro.match_words(target, words, strict=True)
    return find


FALLBACK_HINT = ("Fast lookup of “{t}” found nothing in the page, the accessibility tree or the windows. Find it in the "
                 "screenshot and answer in ONE turn: a single draw action (circle or arrow with at:{{text:\"{t}\"}} or "
                 "px) and a short say, done:true. No clicks, no navigating, no verifying screenshot. If it is not on "
                 "the screen, say so.")


def handle(task, t0: float, emit, shot_map_fn: Callable | None = None) -> bool:
    """Run the local route for `task.text`. True: handled (exit emitted). False: not this kind of request, or nothing
    found; task.where_hint then holds the one-turn instruction for the model."""
    target = parse(task.text)
    task.where_hint = ""
    if not target:
        return False
    emit("status", "Looking…")
    windows = task.windows()
    finders: list = []
    try:
        if task.d.bridge.up:
            task.page_note(windows)
            if task.page and task.win:
                finders.append(("dom", dom_finder(task.page, task.win, task.screen.name)))
    except Exception:  # noqa: BLE001
        pass
    focused = next((w for w in windows if w.get("focused")), None)
    if focused:
        finders.append(("a11y", lambda t, f=a11y_finder(focused): timeboxed(lambda: f(t), 1.2)))
    sem = is_semantic(target)       # clock/time/bar/window...: not an app name or printed word, the model decides
    if not sem:
        finders.append(("window", window_finder(windows)))
    if shot_map_fn and not sem:
        finders.append(("ocr", ocr_finder(task.screen.shot, shot_map_fn(), full_fn=getattr(task.screen, "grab_full", None))))
    got = locate(target, finders)
    act = action_for(got[1], task.screen, target, "box" if got and got[0] == "window" else "circle") if got else None
    if not act:
        task.where_hint = FALLBACK_HINT.format(t=target)
        return False
    res = task.run_actions([act], windows)
    if task.stopped:
        task.finish("stopped", t0)    # through the task's own exit: a second, generic 'failed' exit followed otherwise
    elif any("FAILED" in r or '"ok": false' in r for r in res):
        task.where_hint = FALLBACK_HINT.format(t=target)   # the engine could not anchor it: the model can
        return False
    else:
        task.said = f"Here’s the {target}."
        emit("say", task.said)
        task.finish("done", t0, verified=True)
    return True
