"""Universal actions: one hotkey reads what is selected (text, a URL, files in the file manager), works out what
it is, and offers the actions that make sense as chips on a card. Chips can also be run by voice
("do translate on this").

The pieces:
  * read_selection(): the OS adapter (Wayland / X11 / Windows; macOS degrades to the clipboard).
  * classify(): text -> kinds (file, url, trace, json, measure, text) and the facts the actions need.
  * REGISTRY: a list of action specs. The built-ins are below; the user adds or overrides them in
    <config dir>/actions.json:  {"actions": [{"id": ..., "label": ..., "for": ["text"], "run": "url",
    "url": "https://example.com/?q={q}"}], "disable": ["shorten"]}.
  * run_action(): runs one spec. Anything that sends data to a third party or moves things around asks first:
    the menu card turns into a confirmation and nothing happens until the user taps Confirm.

Action "run" kinds: url (open a link built from the selection), builtin (a Python handler below), shell (an argv
list, never a shell string), ask (a prompt sent to the user's AI).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
USER_REGISTRY = os.path.join(CONFIG_DIR, "actions.json")
TTL = 600  # how long "this" keeps meaning the last selection, seconds
MAX_TEXT = 20000
RUN_KINDS = ("url", "builtin", "shell", "ask")
ALL_KINDS = ("file", "url", "trace", "json", "measure", "text")


# ================================================================ reading the selection

def _tool(name: str) -> bool:
    return shutil.which(name) is not None


def _out(*cmd: str, timeout: float = 3) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return r.stdout if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


class Env:
    """Everything that touches the OS, in one place so tests can swap it out."""

    def primary(self) -> str:
        """Text highlighted right now (the primary selection)."""
        if WIN:
            return self._win_copy_selection()
        if MAC:
            return ""  # no primary selection on macOS: the clipboard is all there is
        if _tool("wl-paste"):
            return _out("wl-paste", "-p", "-n")
        if _tool("xclip"):
            return _out("xclip", "-selection", "primary", "-o")
        return ""

    def clipboard_text(self) -> str:
        if WIN:
            import winsys
            return winsys.clipboard_get()
        if MAC:
            return _out("pbpaste")
        if _tool("wl-paste"):
            return _out("wl-paste", "-n")
        if _tool("xclip"):
            return _out("xclip", "-selection", "clipboard", "-o")
        return ""

    def clipboard_files(self) -> list[str]:
        """Files the file manager put on the clipboard (copied or cut)."""
        if WIN:
            raw = _out("powershell", "-NoProfile", "-Command",
                       "Get-Clipboard -Format FileDropList | ForEach-Object { $_.FullName }", timeout=5)
            return [l.strip() for l in raw.splitlines() if l.strip()]
        if MAC:
            return []
        raw = ""
        if _tool("wl-paste"):
            raw = _out("wl-paste", "-t", "text/uri-list")
            if not raw:
                raw = _out("wl-paste", "-t", "x-special/gnome-copied-files")
        elif _tool("xclip"):
            raw = _out("xclip", "-selection", "clipboard", "-t", "text/uri-list", "-o")
        return uri_paths(raw)

    def set_clipboard(self, text: str) -> None:
        if WIN:
            import winsys
            winsys.clipboard_set(text)
        elif MAC:
            subprocess.run(["pbcopy"], input=text, text=True, timeout=3, encoding="utf-8", errors="replace")
        elif _tool("wl-copy"):
            subprocess.run(["wl-copy", text], timeout=3)
        elif _tool("xclip"):
            subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, timeout=3, encoding="utf-8", errors="replace")

    def open(self, target: str) -> None:
        if WIN:
            os.startfile(target)  # noqa: S606
        else:
            subprocess.Popen(["open" if MAC else "xdg-open", target], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def fetch(self, url: str, limit: int = 400_000) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": "Nimbus desktop assistant"})
        with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310  (http/https only, checked by the caller)
            return r.read(limit).decode(r.headers.get_content_charset() or "utf-8", "replace")

    def _win_copy_selection(self) -> str:
        """Windows has no primary selection: press Ctrl+C in the focused app and read what lands on the clipboard."""
        try:
            import ctypes
            import winsys
            before = winsys.clipboard_get()
            u = ctypes.windll.user32
            for vk, up in ((0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2)):  # Ctrl down, C down, C up, Ctrl up
                u.keybd_event(vk, 0, up, 0)
            time.sleep(0.12)
            got = winsys.clipboard_get()
            if before and got != before:
                threading.Timer(2.0, winsys.clipboard_set, args=(before,)).start()  # put the old clipboard back
            return got if got != before else ""
        except Exception:  # noqa: BLE001
            return ""


ENV = Env()


def uri_paths(raw: str) -> list[str]:
    """Paths from a text/uri-list (or GNOME's copied-files) blob."""
    paths = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("file://"):
            p = urllib.parse.unquote(urllib.parse.urlparse(line).path)
            if WIN and re.match(r"^/[A-Za-z]:", p):
                p = p[1:]
            paths.append(p)
    return paths


def read_selection(env: Env | None = None, exists=os.path.exists) -> dict:
    """What the user has selected: files first (a file manager copy), then highlighted text, then the clipboard.
    Returns classify()'s dict."""
    env = env or ENV
    text = env.primary().strip()
    files = [] if text else env.clipboard_files()
    if not text and not files:
        text = env.clipboard_text().strip()
    return classify(text, files, exists=exists)


# ================================================================ working out what it is

TLDS = {"com", "org", "net", "io", "dev", "app", "ai", "co", "in", "uk", "de", "fr", "es", "it", "nl", "ru", "jp",
        "cn", "br", "au", "ca", "us", "info", "me", "tv", "xyz", "edu", "gov", "tech", "online", "site", "shop"}
URL_RX = re.compile(r"^(?:https?://|ftp://)[^\s<>\"]+$", re.I)
BARE_RX = re.compile(r"^(?:www\.)?(?:[a-z0-9-]+\.)+([a-z]{2,24})(?:[/?#]\S*)?$", re.I)
TRACE_MARKERS = (
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r'^\s*File ".+", line \d+', re.M),
    re.compile(r"^\s+at [\w$.<>\[\] ]+\(.+:\d+(?::\d+)?\)", re.M),      # JS / Java / C# frames
    re.compile(r"^\s+at .+:\d+:\d+$", re.M),
    re.compile(r"Exception in thread|panicked at|^goroutine \d+ \[|^error(?:\[E\d+\])?: ", re.M),
    re.compile(r"^\w*(?:Error|Exception): .+", re.M),
    re.compile(r"Segmentation fault|core dumped|Uncaught \w*Error"),
)
MEASURE_RX = re.compile(r"^(?P<cur>[$€£₹])?\s*(?P<num>-?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>[a-zA-Z°/$€£₹][a-zA-Z°/ ]{0,19})?$")
# Where a measurement goes when the user does not say.
DEFAULT_TARGET = {"km": "mi", "mi": "km", "m": "ft", "ft": "m", "cm": "in", "in": "cm", "mm": "in", "yd": "m",
                  "kg": "lb", "lb": "kg", "lbs": "kg", "g": "oz", "oz": "g", "l": "gallon", "gallon": "l", "gal": "l",
                  "ml": "fl oz", "c": "f", "f": "c", "kmh": "mph", "km/h": "mph", "kph": "mph", "mph": "km/h",
                  "mb": "gb", "gb": "mb", "tb": "gb", "kb": "mb", "usd": "inr", "eur": "usd", "inr": "usd",
                  "gbp": "usd", "$": "inr", "€": "usd", "£": "usd", "₹": "usd", "dollar": "inr", "euro": "usd",
                  "rupee": "usd", "pound": "kg", "mile": "km", "meter": "ft", "metre": "ft", "foot": "m", "feet": "m",
                  "inch": "cm", "inches": "cm", "kilometer": "mi", "kilometre": "mi", "kilogram": "lb",
                  "celsius": "f", "fahrenheit": "c"}


def looks_like_url(s: str) -> str | None:
    """The normalised URL when s is just a link, else None."""
    s = s.strip().strip("<>")
    if not s or re.search(r"\s", s):
        return None
    if URL_RX.match(s):
        return s
    m = BARE_RX.match(s)
    if m and (s.lower().startswith("www.") or m.group(1).lower() in TLDS):
        return "https://" + s
    return None


def is_trace(s: str) -> bool:
    if len(s) < 12:
        return False
    hits = sum(1 for rx in TRACE_MARKERS if rx.search(s))
    lines = s.count("\n") + 1
    return hits >= 2 or (hits == 1 and (lines >= 2 or "Traceback" in s or "Exception" in s or "panicked" in s))


def parse_measure(s: str) -> dict | None:
    m = MEASURE_RX.match(s.strip())
    if not m:
        return None
    unit = (m.group("cur") or m.group("unit") or "").strip()
    if not unit:
        return None
    try:
        import quick
        key = quick.unit_key(unit)
        known = (key in quick.TEMPS or key in quick.CURRENCY or any(key in d for d in quick.UNITS.values()))
    except Exception:  # noqa: BLE001
        known, key = False, unit.lower()
    if not known:
        return None
    amount = float(m.group("num").replace(",", ""))
    target = DEFAULT_TARGET.get(key) or DEFAULT_TARGET.get(unit.lower())
    if not target:
        return None
    return {"amount": amount, "unit": unit, "to": target}


def classify(text: str = "", files: list[str] | None = None, exists=os.path.exists) -> dict:
    """{"kinds": [...most specific first, "text" last for text], "text": str, "files": [...], plus facts}.
    Pure apart from `exists`, so it tests without a desktop."""
    text = (text or "").strip()[:MAX_TEXT]
    out: dict = {"text": text, "files": [], "kinds": []}
    paths = list(files or [])
    if not paths and text:  # a pasted path or file:// list counts when it points at something real
        lines = [l.strip().strip("'\"") for l in text.splitlines() if l.strip()]
        if lines and len(lines) <= 50:
            cand = [uri_paths(l)[0] if l.startswith("file://") else os.path.expanduser(l) for l in lines
                    if l.startswith(("/", "~", "file://")) or re.match(r"^[A-Za-z]:[\\/]", l)]
            if len(cand) == len(lines) and all(exists(p) for p in cand):
                paths = cand
    if paths:
        out["files"] = paths
        out["kinds"] = ["file"]
        out["label"] = os.path.basename(paths[0]) + (f" +{len(paths) - 1} more" if len(paths) > 1 else "")
        return out
    if not text:
        return out
    kinds: list[str] = []
    url = looks_like_url(text)
    if url:
        kinds.append("url")
        out["url"] = url
    elif text[:1] in "{[":
        try:
            if isinstance(json.loads(text), (dict, list)):
                kinds.append("json")
        except ValueError:
            pass
    if not kinds:
        meas = parse_measure(text) if "\n" not in text else None
        if meas:
            kinds.append("measure")
            out["measure"] = meas
        elif is_trace(text):
            kinds.append("trace")
    kinds.append("text")
    out["kinds"] = kinds
    out["label"] = re.sub(r"\s+", " ", text)[:90]
    return out


# ================================================================ the registry

def _a(id, label, icon, kinds, run, **kw):
    return {"id": id, "label": label, "icon": icon, "for": kinds, "run": run, **kw}


BUILTIN: list[dict] = [
    # text
    _a("search", "Search", "search", ["text"], "url", url="https://duckduckgo.com/?q={q}", voice=["search", "google", "look up"]),
    _a("translate", "Translate", "translate", ["text"], "url", url="https://translate.google.com/?sl=auto&op=translate&text={q}"),
    _a("define", "Define", "menu_book", ["text"], "url", url="https://www.google.com/search?q=define+{q}", max_words=3),
    _a("todo", "Add to to-do", "checklist", ["text"], "builtin", name="todo", voice=["add todo", "to do", "add to my todo"]),
    _a("note", "Save note", "edit_note", ["text"], "builtin", name="note", voice=["save note", "note", "jot"]),
    _a("summarise", "Summarise", "summarize", ["text"], "ask", min_chars=200,
       prompt="Summarise this in a few short sentences:\n\n{text}", voice=["summarize", "summarise", "tldr"]),
    _a("ask_ai", "Ask AI", "auto_awesome", ["text"], "ask", prompt="{text}", voice=["ask ai", "ask"]),
    # url
    _a("open_url", "Open", "open_in_new", ["url"], "builtin", name="open_url", voice=["open", "go to"]),
    _a("summarise_page", "Summarise page", "article", ["url"], "builtin", name="summarise_page", voice=["summarize page", "summarise page"]),
    _a("qr", "QR code", "qr_code_2", ["url", "text"], "builtin", name="qr", max_chars=900, voice=["qr", "qr code"]),
    _a("shorten", "Shorten", "link", ["url"], "builtin", name="shorten", confirm=True,
       confirm_text="Send this link to is.gd to shorten it?"),
    # files
    _a("open_file", "Open", "folder_open", ["file"], "builtin", name="open_file", voice=["open"]),
    _a("copy_path", "Copy path", "content_copy", ["file"], "builtin", name="copy_path", voice=["copy path", "copy the path"]),
    _a("compress", "Compress", "folder_zip", ["file"], "builtin", name="compress", voice=["compress", "zip"]),
    _a("move_documents", "Move to Documents", "drive_file_move", ["file"], "builtin", name="move", arg="~/Documents", confirm=True),
    _a("move_desktop", "Move to Desktop", "drive_file_move", ["file"], "builtin", name="move", arg="~/Desktop", confirm=True),
    _a("send_phone", "Send to phone", "send_to_mobile", ["file", "url"], "builtin", name="send_phone", confirm=True,
       confirm_text="Send this to your phone?", voice=["send to phone", "send to my phone"]),
    # error traces
    _a("explain", "Explain error", "bug_report", ["trace"], "ask", voice=["explain", "explain error"],
       prompt="Explain this error in plain words and say the most likely fix, briefly:\n\n{text}"),
    _a("search_error", "Search error", "search", ["trace"], "builtin", name="search_error"),
    # measurements
    _a("convert", "Convert", "swap_horiz", ["measure"], "builtin", name="convert", voice=["convert"]),
    # json
    _a("pretty_json", "Pretty-print", "data_object", ["json"], "builtin", name="pretty_json", voice=["pretty print", "format", "pretty"]),
    _a("minify_json", "Minify", "compress", ["json"], "builtin", name="minify_json"),
]


def load_user_registry(path: str | None = None) -> tuple[list[dict], set[str]]:
    """User additions and disables from actions.json. Bad entries are skipped, never fatal."""
    try:
        with open(path or USER_REGISTRY, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return [], set()
    if not isinstance(data, dict):
        return [], set()
    ok = []
    for a in data.get("actions", []) if isinstance(data.get("actions"), list) else []:
        if not isinstance(a, dict) or not re.match(r"^[\w.-]{1,40}$", str(a.get("id", ""))):
            continue
        if a.get("run") not in RUN_KINDS or not str(a.get("label", "")).strip():
            continue
        kinds = [k for k in (a.get("for") or ["text"]) if k in ALL_KINDS]
        if not kinds:
            continue
        if a["run"] == "shell" and not (isinstance(a.get("argv"), list) and a["argv"] and all(isinstance(x, str) for x in a["argv"])):
            continue
        if a["run"] == "url" and not str(a.get("url", "")).startswith(("http://", "https://")):
            continue
        if a["run"] == "ask" and not str(a.get("prompt", "")).strip():
            continue
        if a["run"] == "builtin" and a.get("name") not in HANDLERS:
            continue
        ok.append({**a, "for": kinds, "icon": a.get("icon") or "bolt", "label": str(a["label"])[:30], "user": True})
    return ok, {str(x) for x in data.get("disable", []) if isinstance(x, str)}


def registry(path: str | None = None) -> list[dict]:
    users, off = load_user_registry(path)
    by_id = {a["id"]: a for a in BUILTIN}
    for u in users:
        by_id[u["id"]] = u  # a user entry with a built-in's id replaces it
    return [a for a in by_id.values() if a["id"] not in off]


def applies(spec: dict, sel: dict) -> bool:
    kinds = sel.get("kinds") or []
    if not any(k in kinds for k in spec["for"]):
        return False
    text = sel.get("text", "")
    if spec.get("max_words") and len(text.split()) > spec["max_words"]:
        return False
    if spec.get("min_chars") and len(text) < spec["min_chars"]:
        return False
    if spec.get("max_chars") and len(text) > spec["max_chars"]:
        return False
    if spec.get("pattern") and not re.search(spec["pattern"], text):
        return False
    return True


def chips_for(sel: dict, reg: list[dict] | None = None) -> list[dict]:
    """The actions that fit this selection, the ones made for its most specific type first."""
    reg = registry() if reg is None else reg
    kinds = sel.get("kinds") or []
    keep = [a for a in reg if applies(a, sel)]

    def rank(a):
        return min(kinds.index(k) for k in a["for"] if k in kinds)
    keep.sort(key=rank)  # stable: registry order inside a rank
    return keep


# ================================================================ handlers

class Ctx:
    """What a handler may use: the selection, OS adapter, and the daemon's hooks."""

    def __init__(self, sel: dict, env: Env, ask=None, emit=None):
        self.sel, self.env, self.ask, self.emit = sel, env, ask, emit

    @property
    def text(self) -> str:
        return self.sel.get("text", "")

    @property
    def files(self) -> list[str]:
        return self.sel.get("files", [])


def _say(msg: str, icon: str = "check_circle", title: str = "", text: str = "") -> dict:
    return {"say": msg, "card": {"type": "info", "icon": icon, "title": title or msg, "text": text}}


def _data_dir() -> str:
    try:
        import quick
        return os.path.dirname(quick.NOTES)
    except Exception:  # noqa: BLE001
        return os.path.join(HOME, "Documents")


def h_todo(c: Ctx, spec: dict) -> dict:
    path = os.path.join(_data_dir(), "Nimbus todo.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = re.sub(r"\s+", " ", c.text).strip()[:300]
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"- [ ] {line}\n")
    return _say("Added to your to-do list", "checklist", "To-do added", line)


def h_note(c: Ctx, spec: dict) -> dict:
    import quick
    return quick.add_note(re.sub(r"\s+", " ", c.text).strip()[:600])


def h_open_url(c: Ctx, spec: dict) -> dict:
    url = c.sel["url"]
    c.env.open(url)
    return _say("Opening it", "open_in_new", "Opening", url)


def h_summarise_page(c: Ctx, spec: dict) -> dict:
    url = c.sel["url"]
    if not url.lower().startswith(("http://", "https://")):
        return _say("I can only read web pages", "error")
    if not c.ask:
        return _say("No AI is connected", "error")
    html = c.env.fetch(url)
    body = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", " ", html)
    body = re.sub(r"(?s)<[^>]+>", " ", body)
    body = re.sub(r"\s+", " ", urllib.parse.unquote(body)).strip()[:8000]
    if len(body) < 80:
        return _say("That page has no text I can read", "error")
    c.ask("Summarise this web page in a few short sentences.\n\nPage: " + url + "\n\n" + body, "Page summary")
    return {}


def h_qr(c: Ctx, spec: dict) -> dict:
    data = c.sel.get("url") or c.text
    if not _tool("qrencode"):
        return _say("Install qrencode to make QR codes", "qr_code_2", "QR code", "qrencode is not installed.")
    path = os.path.join(tempfile.gettempdir(), f"nimbus-qr-{abs(hash(data)) % 10**8}.png")
    subprocess.run(["qrencode", "-s", "10", "-o", path, data], check=True, timeout=10)
    c.env.open(path)
    return _say("Here is the QR code", "qr_code_2", "QR code", data[:120])


def h_shorten(c: Ctx, spec: dict) -> dict:
    url = c.sel["url"]
    if not url.lower().startswith(("http://", "https://")):
        return _say("I can only shorten web links", "error")
    api = "https://is.gd/create.php?format=simple&url=" + urllib.parse.quote(url, safe="")
    short = c.env.fetch(api, 2000).strip()
    if not short.startswith("http"):
        return _say("The shortener refused that link", "error", text=short[:120])
    c.env.set_clipboard(short)
    return _say("Short link copied", "link", short, "Copied to the clipboard")


def h_open_file(c: Ctx, spec: dict) -> dict:
    for p in c.files[:5]:
        c.env.open(p)
    return _say("Opening it", "folder_open", "Opening", c.sel.get("label", ""))


def h_copy_path(c: Ctx, spec: dict) -> dict:
    c.env.set_clipboard("\n".join(c.files))
    return _say("Path copied", "content_copy", "Path copied", "\n".join(c.files)[:200])


def unique(path: str) -> str:
    """A path that does not exist yet: name (2).ext, name (3).ext..."""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{base} ({n}){ext}"):
        n += 1
    return f"{base} ({n}){ext}"


def h_compress(c: Ctx, spec: dict) -> dict:
    files = [f for f in c.files if os.path.exists(f)]
    if not files:
        return _say("Those files are gone", "error")
    if len(files) == 1:
        target = unique(files[0].rstrip("/\\") + ".zip")
    else:
        target = unique(os.path.join(os.path.dirname(files[0]), time.strftime("Archive %Y-%m-%d %H%M.zip")))
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            if os.path.isdir(f):
                root = os.path.dirname(f.rstrip("/\\"))
                for d, _, names in os.walk(f):
                    for n in names:
                        full = os.path.join(d, n)
                        if os.path.abspath(full) != os.path.abspath(target):
                            z.write(full, os.path.relpath(full, root))
            elif os.path.abspath(f) != os.path.abspath(target):
                z.write(f, os.path.basename(f))
    return _say("Compressed", "folder_zip", os.path.basename(target), f"{os.path.getsize(target) / 1e6:.1f} MB · next to the original")


def h_move(c: Ctx, spec: dict) -> dict:
    dest = os.path.expanduser(spec.get("arg", ""))
    if not dest:
        return _say("No destination set", "error")
    os.makedirs(dest, exist_ok=True)
    moved = 0
    for f in c.files:
        if os.path.exists(f):
            shutil.move(f, unique(os.path.join(dest, os.path.basename(f.rstrip("/\\")))))  # never overwrites
            moved += 1
    c.sel["files"] = []  # they are not where they were any more
    return _say(f"Moved {moved} file{'s' if moved != 1 else ''}", "drive_file_move", f"Moved to {os.path.basename(dest) or dest}", dest)


def h_send_phone(c: Ctx, spec: dict) -> dict:
    if not _tool("kdeconnect-cli"):
        return _say("Pair your phone with KDE Connect first", "send_to_mobile", "No phone connection",
                    "Install KDE Connect on this PC and your phone. Windows and macOS are not supported yet.")
    ids = _out("kdeconnect-cli", "-a", "--id-only").split()
    if not ids:
        return _say("No paired phone is reachable", "send_to_mobile", "No phone", "Open KDE Connect on the phone.")
    if c.files:
        for f in c.files:
            subprocess.run(["kdeconnect-cli", "-d", ids[0], "--share", f], timeout=15)
    else:
        subprocess.run(["kdeconnect-cli", "-d", ids[0], "--share-text", c.sel.get("url") or c.text], timeout=15)
    return _say("Sent to your phone", "send_to_mobile")


def h_search_error(c: Ctx, spec: dict) -> dict:
    lines = [l.strip() for l in c.text.splitlines() if l.strip()]
    msgs = [l for l in lines if re.search(r"(?:Error|Exception|panicked|error)\b", l)]
    q = (msgs[-1] if msgs else lines[-1])[:200]
    c.env.open("https://duckduckgo.com/?q=" + urllib.parse.quote_plus(q))
    return _say("Searching the error", "search", "Searching", q)


def h_convert(c: Ctx, spec: dict) -> dict:
    import quick
    m = c.sel["measure"]
    return quick.convert(m["amount"], m["unit"], m["to"])


def h_pretty_json(c: Ctx, spec: dict) -> dict:
    pretty = json.dumps(json.loads(c.text), indent=2, ensure_ascii=False)
    c.env.set_clipboard(pretty)
    return {"say": "Formatted and copied", "card": {"type": "info", "icon": "data_object", "title": "Formatted JSON",
                                                    "text": pretty[:1500]}}


def h_minify_json(c: Ctx, spec: dict) -> dict:
    mini = json.dumps(json.loads(c.text), separators=(",", ":"), ensure_ascii=False)
    c.env.set_clipboard(mini)
    return _say("Minified and copied", "compress", "Minified JSON", mini[:300])


HANDLERS = {"todo": h_todo, "note": h_note, "open_url": h_open_url, "summarise_page": h_summarise_page, "qr": h_qr,
            "shorten": h_shorten, "open_file": h_open_file, "copy_path": h_copy_path, "compress": h_compress,
            "move": h_move, "send_phone": h_send_phone, "search_error": h_search_error, "convert": h_convert,
            "pretty_json": h_pretty_json, "minify_json": h_minify_json}


def fill(template: str, sel: dict, quote: bool = False) -> str:
    """{text} {q} {url} {path} {paths} {name} in a template. q is the URL-encoded text."""
    text = sel.get("text", "")
    files = sel.get("files", [])
    vals = {"text": text, "q": urllib.parse.quote_plus(sel.get("url") or text), "url": sel.get("url", text),
            "path": files[0] if files else "", "paths": "\n".join(files),
            "name": os.path.basename(files[0]) if files else ""}
    return re.sub(r"\{(text|q|url|path|paths|name)\}", lambda m: vals[m.group(1)], template)


def execute(spec: dict, c: Ctx) -> dict:
    """Run one spec against a selection. Returns {"say", "card"} (either may be missing)."""
    kind = spec["run"]
    if kind == "url":
        url = fill(spec["url"], c.sel)
        c.env.open(url)
        return _say("Opening it", "open_in_new", spec["label"], url[:140])
    if kind == "builtin":
        return HANDLERS[spec["name"]](c, spec)
    if kind == "shell":
        argv = [fill(a, c.sel) for a in spec["argv"]]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=int(spec.get("timeout", 20)), encoding="utf-8", errors="replace")
        tail = (r.stdout or r.stderr).strip()[:400]
        return _say(f"{spec['label']} done" if r.returncode == 0 else f"{spec['label']} failed",
                    "terminal", spec["label"], tail)
    if kind == "ask":
        if not c.ask:
            return _say("No AI is connected", "error")
        c.ask(fill(spec["prompt"], c.sel), spec["label"])
        return {}
    raise ValueError(f"unknown run kind {kind}")


# ================================================================ the menu and the glue

LAST: dict = {"sel": None, "at": 0.0}


def remember(sel: dict) -> None:
    LAST["sel"], LAST["at"] = sel, time.time()


def current(env: Env | None = None, fresh: bool = False) -> dict | None:
    """The selection "this" refers to: the one the menu showed (until TTL), or a fresh read."""
    if not fresh and LAST["sel"] and time.time() - LAST["at"] < TTL:
        return LAST["sel"]
    sel = read_selection(env)
    if sel["kinds"]:
        remember(sel)
        return sel
    return None


def menu_card(sel: dict, reg: list[dict] | None = None) -> dict:
    chips = chips_for(sel, reg)
    kind = sel["kinds"][0] if sel["kinds"] else ""
    names = {"file": "Files", "url": "Link", "trace": "Error", "json": "JSON", "measure": "Measurement", "text": "Text"}
    return {"type": "actions", "id": "actions", "title": names.get(kind, "Selection"), "kind": kind,
            "preview": sel.get("label", ""),
            "chips": [{"id": a["id"], "label": a["label"], "icon": a["icon"], "confirm": bool(a.get("confirm"))} for a in chips]}


def show_menu(emit, env: Env | None = None) -> bool:
    """The hotkey: read the selection and put the chips on a card."""
    sel = read_selection(env)
    if not sel["kinds"]:
        emit("card", {"type": "info", "icon": "ads_click", "title": "Nothing selected",
                      "text": "Select some text, a link or files, then press the shortcut again."})
        return False
    remember(sel)
    emit("card", menu_card(sel))
    return True


def confirm_card(spec: dict, sel: dict) -> dict:
    what = spec.get("confirm_text") or ""
    if not what:
        n = len(sel.get("files", []))
        what = f"{spec['label']} for {n} file{'s' if n != 1 else ''}?" if n else f"{spec['label']}?"
        if spec.get("name") == "move":
            what = f"Move {n} file{'s' if n != 1 else ''} to {spec.get('arg')}? They leave their current folder."
    return {"type": "actions", "id": "actions", "title": "Are you sure?", "kind": "confirm", "preview": what,
            "confirm": {"id": spec["id"], "text": what}, "chips": []}


def run_action(action_id: str, emit, env: Env | None = None, ask=None, confirmed: bool = False,
               reg: list[dict] | None = None) -> str:
    """Run a chip on the remembered selection. Actions flagged `confirm` stop at a confirmation card first."""
    env = env or ENV
    reg = registry() if reg is None else reg
    spec = next((a for a in reg if a["id"] == action_id), None)
    sel = current(env)
    if not spec:
        emit("say", "I don't know that action")
        return "unknown action"
    if not sel:
        emit("say", "Nothing is selected any more")
        return "no selection"
    if not applies(spec, sel):
        emit("say", f"{spec['label']} does not fit this")
        return "does not apply"
    if spec.get("confirm") and not confirmed:
        emit("card", confirm_card(spec, sel))
        return "waiting for confirmation"
    try:
        r = execute(spec, Ctx(sel, env, ask, emit))
    except Exception as e:  # noqa: BLE001
        emit("say", f"{spec['label']} failed: {str(e)[:100]}")
        return "failed"
    if r.get("card"):
        emit("card", r["card"])
    if r.get("say"):
        emit("say", r["say"])
    return r.get("say") or "ok"


def card_action(arg, emit, env: Env | None = None, ask=None) -> None:
    """The chip buttons: arg is {"id": ..., "confirmed": bool}, or {"id": "cancel"}."""
    if not isinstance(arg, dict):
        return
    if arg.get("id") == "cancel":
        emit("card", {"type": "cancelled", "id": "actions"})
        return
    run_action(str(arg.get("id", "")), emit, env, ask, confirmed=arg.get("confirmed") is True)


# ---------------------------------------------------------------- by voice

VOICE_RX = re.compile(
    r"^(?:(?:please\s+)?(?:do|run|use|apply|try)\s+(?P<a>.+?)\s+(?:on|to|for|with)\s+(?:this|that|it|these|those|the selection|"
    r"(?:my |the )?(?:selected|highlighted)(?: \w+)?|(?:this|that) (?:selection|text|link|url|file|files|error))"
    r"|(?P<b>.+?)\s+(?:this|that|the) (?:selection|selected text|highlighted text|selected files?))$", re.I)
MENU_RX = re.compile(r"^(?:what can i do with (?:this|that|it)|(?:show |open )?(?:the )?actions(?: menu)?(?: for (?:this|that|it|the selection))?|"
                     r"(?:actions|do something) (?:on|with|for) (?:this|that|it|the selection))$", re.I)


def find_action(phrase: str, reg: list[dict]) -> dict | None:
    """The spec a spoken name points at: exact label/id/alias first, then a unique prefix or substring."""
    p = re.sub(r"[^\w ]+", " ", phrase.lower()).strip()
    p = re.sub(r"^(?:the|an?)\s+", "", p)
    p = re.sub(r"\s+", " ", p)
    if not p:
        return None
    for a in reg:
        names = {a["id"].replace("_", " "), re.sub(r"[^\w ]+", " ", a["label"].lower()).strip(),
                 *(re.sub(r"[^\w ]+", " ", v.lower()).strip() for v in a.get("voice", []))}
        if p in names:
            return a
    hits = [a for a in reg if re.sub(r"[^\w ]+", " ", a["label"].lower()).startswith(p)
            or p in a["id"].replace("_", " ")]
    return hits[0] if len(hits) == 1 else None


def voice_match(text: str, reg: list[dict] | None = None) -> tuple[str, str] | None:
    """('Label', action_id) for "do translate on this" and friends, ("Actions", "menu") for "what can I do with this"."""
    t = re.sub(r"^(?:(?:hey|ok|okay)\s+)?nimbus[, ]+", "", text.strip().rstrip(".!?"), flags=re.I).strip()
    if MENU_RX.match(t):
        return "Actions", "menu"
    m = VOICE_RX.match(t)
    if not m:
        return None
    reg = registry() if reg is None else reg
    spec = find_action(m.group("a") or m.group("b") or "", reg)
    return (spec["label"], spec["id"]) if spec else None


def voice_run(name: str, emit, ask=None, env: Env | None = None) -> str:
    """Run a voice-picked action on a fresh read of the selection (falling back to the last one the menu showed)."""
    env = env or ENV
    sel = read_selection(env)
    if sel["kinds"]:
        remember(sel)
    if name == "menu":
        return "shown" if show_menu(emit, env) else "nothing selected"
    return run_action(name, emit, env, ask)
