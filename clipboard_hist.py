"""Clipboard assistant: a local history of what was copied, and quick ways to clean it up.

- History: the last 50 text items, kept only on this PC (state folder, owner-only file). Items that password
  managers mark as secret are never stored, and so are items that look like a key or password. Turn it off with
  "turn off clipboard history" (or "clipboard_history": false in config.json): that also deletes what was saved.
- Words: "clipboard history", "paste what I copied before", "clean my clipboard", "copy my clipboard as plain text",
  "clear clipboard history". Translating the clipboard stays with the model (nimbusd sends the clipboard along).

Self-contained: no import of quick or nimbusd, so both can use it. Linux uses wl-paste/wl-copy (xclip as a
fallback); Windows uses winsys (the win32 clipboard).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")
CONFIG = os.path.join(CONFIG_DIR, "config.json")
PATH = os.path.join(STATE, "clipboard-history.json")
MAX_ITEMS = 50
MAX_CHARS = 20000  # longer copies are not kept (a whole book is not "what I copied before")
POLL = 1.0


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


# ================================================================ the privacy setting

def enabled() -> bool:
    """History is on unless config.json says "clipboard_history": false."""
    try:
        return json.load(open(CONFIG, encoding="utf-8")).get("clipboard_history", True) is not False
    except (OSError, ValueError):
        return True


def set_enabled(on: bool) -> None:
    try:
        cur = json.load(open(CONFIG, encoding="utf-8"))
    except (OSError, ValueError):
        cur = {}
    cur["clipboard_history"] = bool(on)
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    if os.path.exists(CONFIG):
        shutil.copy2(CONFIG, CONFIG + ".bak")
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2)
    if not WIN:
        os.chmod(tmp, 0o600)  # server keys live here
    os.replace(tmp, CONFIG)
    if not on:
        clear()


# ================================================================ the stored history

_lock = threading.Lock()
_items: list[dict] | None = None  # newest first: {"t": text, "at": epoch seconds}


def _load() -> list[dict]:
    global _items
    if _items is None:
        try:
            data = json.load(open(PATH, encoding="utf-8"))
            _items = [i for i in data if isinstance(i, dict) and isinstance(i.get("t"), str)][:MAX_ITEMS]
        except (OSError, ValueError, TypeError):
            _items = []
    return _items


def _save() -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(_items or [], f, ensure_ascii=False)
    os.replace(tmp, PATH)


def add(text: str) -> bool:
    """Remember a copied text (newest first, no duplicates). False when it was not kept."""
    if not text or not text.strip() or len(text) > MAX_CHARS or looks_secret(text):
        return False
    with _lock:
        items = _load()
        items[:] = [i for i in items if i["t"] != text]
        items.insert(0, {"t": text, "at": time.time()})
        del items[MAX_ITEMS:]
        try:
            _save()
        except OSError:
            pass
    return True


def items(n: int = MAX_ITEMS) -> list[dict]:
    with _lock:
        return [dict(i) for i in _load()[:n]]


def clear() -> int:
    global _items
    with _lock:
        n = len(_load())
        _items = []
        try:
            os.remove(PATH)
        except OSError:
            pass
    return n


# ================================================================ what not to keep

SECRET_PATTERNS = re.compile(
    r"^(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|"
    r"AIza[0-9A-Za-z_-]{30,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
PM_APPS = re.compile(r"keepass|bitwarden|1password|lastpass|dashlane|proton\s?pass|enpass|nordpass|vaultwarden|"
                     r"gnome-?keyring|seahorse|kwallet|roboform|keeper", re.I)


def looks_secret(text: str) -> bool:
    """A key or password rather than something to paste again: known key shapes, or one long mixed-up token."""
    t = text.strip()
    if SECRET_PATTERNS.match(t):
        return True
    if " " not in t and "\n" not in t and 12 <= len(t) <= 128 and not re.match(r"^(?:https?://|www\.|[\w.+-]+@)", t):
        kinds = sum(bool(re.search(p, t)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w\s]"))
        if kinds >= 3 and not re.search(r"[/\\]", t):  # a path has slashes; a generated password rarely does
            return True
    return False


def _hidden_types(types: str) -> bool:
    """Clipboard formats a password manager sets to say "do not record this" (KeePassXC, Bitwarden, 1Password ...)."""
    return bool(re.search(r"x-kde-passwordmanagerhint|org\.nspasteboard\.concealed|"
                          r"excludeclipboardcontentfrommonitorprocessing", types, re.I))


def _active_app() -> str:
    """Class of the focused window, where the desktop tells (Hyprland, Windows); empty when it cannot be seen."""
    try:
        if WIN:
            import winsys
            return str(winsys.active_window().get("class", "")) if hasattr(winsys, "active_window") else ""
        if _have("hyprctl"):
            out = subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True, text=True, timeout=1, encoding="utf-8").stdout
            return str(json.loads(out).get("class", ""))
    except Exception:  # noqa: BLE001
        pass
    return ""


def _linux_types() -> str:
    if _have("wl-paste"):
        return _run(["wl-paste", "--list-types"])
    if _have("xclip"):
        return _run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"])
    return ""


def _win_hidden() -> bool:
    try:
        import winsys
        u = winsys.api().u
        for name in ("ExcludeClipboardContentFromMonitorProcessing",):
            fmt = u.RegisterClipboardFormatW(name)
            if fmt and u.IsClipboardFormatAvailable(fmt):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def from_password_manager() -> bool:
    if WIN:
        return _win_hidden() or bool(PM_APPS.search(_active_app()))
    return _hidden_types(_linux_types()) or bool(PM_APPS.search(_active_app()))


# ================================================================ reading and writing the clipboard

def _run(cmd: list[str], timeout: float = 3) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def get_text() -> str:
    if WIN:
        import winsys
        try:
            return winsys.clipboard_get()
        except RuntimeError:
            return ""
    if _have("wl-paste"):
        return _run(["wl-paste", "-n", "--type", "text"])
    if _have("xclip"):
        return _run(["xclip", "-selection", "clipboard", "-o"])
    return ""


def set_text(text: str) -> None:
    """Put plain text on the clipboard (and nothing else: formatting that came with a copy is dropped)."""
    if WIN:
        import winsys
        winsys.clipboard_set(text)
    elif _have("wl-copy"):
        subprocess.run(["wl-copy", "--type", "text/plain"], input=text.encode("utf-8"), timeout=3, check=True)
    elif _have("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), timeout=3, check=True)
    else:
        raise RuntimeError("no clipboard tool (install wl-clipboard)")


# ================================================================ the watcher

_watch_started = False
_last_hash = ""


def poll_once() -> bool:
    """Look at the clipboard once; store new text. True when something was stored."""
    global _last_hash
    if not enabled():
        return False
    text = get_text()
    if not text:
        return False
    h = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
    if h == _last_hash:
        return False
    _last_hash = h
    if from_password_manager():
        return False
    return add(text)


def start_watcher() -> None:
    """One background thread, started once. It does nothing while history is off."""
    global _watch_started
    if _watch_started:
        return
    _watch_started = True

    def loop():
        global _last_hash
        was_on = True
        while True:
            try:
                on = enabled()
                if on and not was_on:
                    _last_hash = ""
                was_on = on
                if on:
                    poll_once()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(POLL if was_on else 5)

    # what is on the clipboard when Nimbus starts is not "history": remember it as seen but do not store it
    try:
        t = get_text()
        _last_hash = hashlib.sha1(t.encode("utf-8", "replace")).hexdigest() if t else ""
    except Exception:  # noqa: BLE001
        pass
    threading.Thread(target=loop, daemon=True, name="clipboard-history").start()


# ================================================================ cleaning text

TRACKING = re.compile(r"^(?:utm_\w*|fbclid|gclid|gclsrc|dclid|gbraid|wbraid|msclkid|yclid|twclid|ttclid|li_fat_id|"
                      r"igshid|igsh|mc_cid|mc_eid|_hsenc|_hsmi|__hs\w*|hsctatracking|mkt_tok|vero_id|vero_conv|"
                      r"oly_enc_id|oly_anon_id|ref_src|ref_url|referrer|spm|scid|s_cid|cmpid|ocid|"
                      r"pf_rd_\w+|pd_rd_\w+|_encoding|rb_clickid|ck_subscriber_id|trk|trkcampaign|"
                      r"si_src|sr_share|share_id|fb_source|fbc|fbp|_ga|_gl|gad_source|gad_campaignid)$", re.I)
SHARE_PARAMS = {  # per site: parameters that only say who shared the link (a YouTube "t" is a start time: kept)
    r"(?:^|\.)(?:youtube\.com|youtu\.be)$": {"si", "feature", "pp"},
    r"(?:^|\.)spotify\.com$": {"si", "context", "nd", "dlsi"},
    r"(?:^|\.)(?:twitter|x)\.com$": {"s", "t"},
    r"(?:^|\.)(?:reddit\.com|redd\.it)$": {"share_id", "context", "rdt"},
    r"(?:^|\.)(?:instagram|threads|tiktok|facebook|linkedin|medium|pinterest)\.(?:com|net)$": {"share", "share_id", "source", "sk", "is_copy_url", "is_from_webapp"},
}
URL_RX = re.compile(r"https?://[^\s<>\"'`]+", re.I)
_TRAIL = ".,;:!?)]}'\""


def clean_url(url: str) -> str:
    """The same link without tracking parameters (utm_*, fbclid, gclid ...); anything else is kept as it was."""
    trail = ""
    while url and url[-1] in _TRAIL and not (url[-1] == ")" and url.count("(") >= url.count(")")):
        trail = url[-1] + trail
        url = url[:-1]
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return url + trail
    if not p.netloc:
        return url + trail
    host = (p.hostname or "").lower()
    drop = set().union(*(v for rx, v in SHARE_PARAMS.items() if re.search(rx, host)))
    kept = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
            if not TRACKING.match(k) and k.lower() not in drop]
    path = p.path
    if re.search(r"(?:^|\.)amazon\.[a-z.]+$", host):
        path = re.sub(r"/ref=[^/?]*", "", path)
    query = urllib.parse.urlencode(kept, safe="/:@,+")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, query, p.fragment)) + trail


def clean_urls(text: str) -> str:
    return URL_RX.sub(lambda m: clean_url(m.group(0)), text)


_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)
_PROTECT = re.compile(r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.-]+|`[^`\n]*`|[\w./\\-]*[/\\][\w./\\-]+")


def _sentence_case(s: str) -> str:
    s = s.lower()
    s = re.sub(r"(^|[.!?]\s+|\n\s*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), s)
    return re.sub(r"\bi\b(?=[\s,.!?']|$)", "I", s)


def clean_text(text: str) -> str:
    """Tidy copied text: odd spaces and invisible characters, ragged spacing, ALL CAPS, lower-case sentences, and
    tracking parameters in links. Line breaks and indentation of lines are kept."""
    s = unicodedata.normalize("NFC", text).translate(_INVISIBLE)
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").replace(" ", " ").replace(" ", " ")
    s = clean_urls(s)
    holes: list[str] = []  # links, e-mail addresses, code and paths must not be re-cased or re-spaced

    def hide(m):
        holes.append(m.group(0))
        return f"\x00{len(holes) - 1}\x00"

    s = _PROTECT.sub(hide, s)
    lines = []
    for ln in s.split("\n"):
        indent = re.match(r"[ \t]*", ln).group(0)
        body = re.sub(r"[ \t]{2,}", " ", ln[len(indent):]).rstrip()
        body = re.sub(r"\s+([,;:!?])", r"\1", body)
        body = re.sub(r"(?<=\w)\s+\.(?=\s|$|[A-Z])", ".", body)  # "word ," -> "word,"
        body = re.sub(r"([,;!?])(?=[A-Za-z])", r"\1 ", body)  # "a,b" -> "a, b"
        body = re.sub(r"([.:])(?=[A-Z][a-z])", r"\1 ", body)  # "end.Next" -> "end. Next"
        lines.append(indent + body if body else "")
    s = "\n".join(lines)
    s = re.sub(r"\n{3,}", "\n\n", s).strip("\n")
    bare = re.sub(r"\x00\d+\x00", "", s)
    letters = [c for c in bare if c.isalpha()]
    if len(letters) >= 6 and not any(c.islower() for c in letters):
        s = _sentence_case(s)
    elif letters and not any(c.isupper() for c in letters) and len(s.split()) >= 3 and not re.search(r"(?:^|\s)-\w", bare) \
            and not re.search(r"[(){}\[\]=<>_;$#|\\]", bare):  # lower-case prose, not code or a command
        s = re.sub(r"(^|[.!?]\s+|\n\s*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), s)
        s = re.sub(r"\bi\b(?=[\s,.!?']|$)", "I", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: holes[int(m.group(1))], s)


# ================================================================ the words

ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
       "ninth": 9, "tenth": 10}  # place in the history list: 1 is the latest copy, 2 the one before
LABELS = {"clip_history": "Clipboard history", "clip_paste": "Paste earlier copy", "clip_clean": "Clean clipboard",
          "clip_plain": "Plain text", "clip_clear": "Clear clipboard history", "clip_privacy": "Clipboard history"}


def parse(text: str) -> dict | None:
    """Words to a quick-command dict, or None when this is not a clipboard request."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?")).lower()
    if not re.search(r"clipboard|copied|copy|paste|clean (?:this|that)|tracking|plain text", t):
        return None
    clip = r"(?:my |the |this )?clipboard"
    if re.match(r"(?:turn|switch|set|stop|disable|pause|start|enable|resume)\b", t) and re.fullmatch(
            rf"[a-z ]*?(?:{clip} history|(?:saving|recording|keeping) (?:what i copy|{clip}))[a-z ]*", t):
        on = bool(re.match(r"(?:start|enable|resume)\b", t) or re.search(r"\bon$|\bturn on\b|\bswitch on\b", t))
        return {"do": "clip_privacy", "on": on}
    if re.fullmatch(rf"(?:clear|delete|erase|wipe|forget) (?:all )?(?:of )?(?:my |the )?(?:{clip} history|"
                    rf"(?:everything )?(?:i(?:'ve)? )?copied(?: before)? history|{clip} history)", t):
        return {"do": "clip_clear"}
    if re.fullmatch(rf"(?:show|open|list|what(?:'s| is| was)(?: in)?|see|get)?\s*(?:me )?(?:my |the )?(?:{clip}|copy) history|"
                    rf"(?:show|list) (?:me )?(?:what|the things|the stuff) i(?:'ve| have)? copied(?: (?:before|earlier|recently|lately))?|"
                    rf"what (?:did|have) i (?:copy|copied)(?: (?:before|earlier|recently|lately|today))?|"
                    rf"(?:my )?recent(?:ly)? cop(?:ies|ied)(?: things)?|{clip} history", t):
        return {"do": "clip_history"}
    m = re.fullmatch(r"paste (?:in )?(?:(?:back )?(?:what|the (?:thing|text|stuff|one)(?: that)?) i (?:copied|had copied)"
                     r"(?: (?:before|earlier|previously|last time|then))?|"
                     r"(?:my |the )?(?:previous|prior|earlier|last|older)(?: (?:thing|one|text|copy|clipboard))?(?: i copied)?|"
                     r"(?:my |the )?(?:one|thing|text) (?:i copied )?before(?: that| this| it)?|"
                     r"(?:my |the )?(?:previous|earlier|last) clipboard|"
                     r"(?:what i copied )?(?:one |the one |a )?(?:before|earlier)"
                     r"( (?:that|this|it))?)", t)
    if m:
        return {"do": "clip_paste", "n": 2}
    m = re.fullmatch(r"paste (?:the )?(?:(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)|(?:number |item |copy |#)(\d{1,2})|"
                     r"(\d{1,2})(?:st|nd|rd|th)?)(?: (?:thing|one|item|copy|text))?(?: (?:i copied|from (?:my |the )?(?:clipboard )?history|"
                     r"in (?:my |the )?(?:clipboard )?history))?", t)
    if m:
        n = ORD[m.group(1)] if m.group(1) else int(m.group(2) or m.group(3))
        return {"do": "clip_paste", "n": n}
    if re.fullmatch(rf"(?:please )?(?:clean|tidy|fix|clean up|tidy up|sanitize|sanitise)(?: up)? (?:{clip}|(?:this|that) (?:text|link|url)|"
                    rf"what i (?:just )?copied|the (?:text|link|url) i (?:just )?copied)(?: (?:text|link|url|up))?|"
                    rf"(?:remove|strip) (?:the )?tracking(?: (?:stuff|junk|parameters|params))? (?:from|in|off) (?:{clip}|(?:this|that|the) (?:link|url))|"
                    rf"(?:clean|fix) (?:up )?(?:the )?(?:link|url|text|spacing) (?:in|on) {clip}", t):
        return {"do": "clip_clean"}
    if re.fullmatch(rf"(?:copy|make|turn|convert|strip)(?: {clip}| this| that| it| what i copied)?(?: (?:as|to|into|back to|in)) plain text|"
                    rf"(?:copy|make|turn|convert) (?:this|that|it|{clip}) (?:as |into |to )?plain text|"
                    rf"(?:strip|remove|clear) (?:the )?formatting(?: (?:from|of|in|on) (?:{clip}|this|that|it|what i copied))?|"
                    rf"plain text(?: (?:only|copy))?|paste as plain text|{clip} (?:as|to) plain text|"
                    rf"(?:make|turn) {clip} plain(?: text)?|copy as plain text", t):
        return {"do": "clip_plain", "paste": t.startswith("paste")}
    return None


def _preview(s: str, n: int = 64) -> str:
    one = re.sub(r"\s+", " ", s).strip()
    return one if len(one) <= n else one[:n - 1] + "…"


def run(a: dict, emit=None) -> dict:
    """Do a clipboard command. Returns {"say": ..., "card": ...} like quick's helpers."""
    do = a["do"]
    if do == "clip_privacy":
        on = bool(a.get("on", True))
        set_enabled(on)
        if on:
            start_watcher()
            return {"say": "Clipboard history is on. It stays on this PC",
                    "card": {"type": "info", "icon": "content_paste", "title": "Clipboard history on",
                             "text": "Last 50 copies, kept only on this PC. Say \"turn off clipboard history\" to stop."}}
        return {"say": "Clipboard history is off and what I had saved is deleted",
                "card": {"type": "info", "icon": "content_paste_off", "title": "Clipboard history off",
                         "text": "Nothing is recorded and the saved copies are gone."}}
    if do == "clip_clear":
        n = clear()
        return {"say": f"Deleted {n} saved cop{'y' if n == 1 else 'ies'}" if n else "The history was already empty",
                "card": {"type": "info", "icon": "delete_sweep", "title": "Clipboard history cleared",
                         "text": f"{n} item{'s' if n != 1 else ''} deleted"}}
    if do == "clip_history":
        if not enabled():
            return {"say": "Clipboard history is off. Say \"turn on clipboard history\" to use it",
                    "card": {"type": "info", "icon": "content_paste_off", "title": "Clipboard history off",
                             "text": "Say \"turn on clipboard history\" to start saving copies."}}
        its = items(10)
        if not its:
            return {"say": "Nothing in the clipboard history yet",
                    "card": {"type": "info", "icon": "content_paste", "title": "Clipboard history", "text": "Empty so far"}}
        return {"say": f"{len(its)} recent cop{'y' if len(its) == 1 else 'ies'}. The latest is {_preview(its[0]['t'], 60)}",
                "card": {"type": "notes", "title": "Clipboard history",
                         "items": [f"{i}. {_preview(x['t'])}" for i, x in enumerate(its, 1)]}}
    if do == "clip_paste":
        if not enabled():
            return {"say": "Clipboard history is off, so there is nothing earlier to paste"}
        its = items()
        n = max(1, int(a.get("n", 2)))
        cur = get_text()
        if its and cur and its[0]["t"] != cur:  # the live clipboard is newer than the last poll: it is item 1
            its.insert(0, {"t": cur})
        if n > len(its):
            return {"say": "I don't have that many copies saved" if its else "Nothing earlier in the clipboard history"}
        text = its[n - 1]["t"]
        set_text(text)
        return {"say": f"Pasting {_preview(text, 50)}",
                "card": {"type": "info", "icon": "content_paste_go", "title": "Pasting earlier copy",
                         "text": _preview(text, 200)}}
    text = get_text()
    if not text.strip():
        return {"say": "The clipboard has no text"}
    if do == "clip_plain":
        set_text(text)
        return {"say": "Clipboard is plain text now",
                "card": {"type": "info", "icon": "text_fields", "title": "Plain text",
                         "text": _preview(text, 200)}}
    if do == "clip_clean":
        new = clean_text(text)
        if new == text:
            return {"say": "It was already clean"}
        set_text(new)
        links = len(URL_RX.findall(text)) and clean_urls(text) != text
        return {"say": "Cleaned and copied" + (", tracking removed from the link" if links else ""),
                "card": {"type": "info", "icon": "cleaning_services", "title": "Cleaned clipboard",
                         "text": _preview(new, 240)}}
    raise ValueError(do)
