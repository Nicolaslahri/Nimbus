"""STT vocabulary biasing for Nimbus.

Speech recognition mishears proper nouns ("spotty five", "k den live", "hyper land"). This module
  1. collects the names that matter on this machine (installed apps, open window titles, contacts, custom
     words, words the user corrected) and caches them in the config folder, refreshed in the background;
  2. writes a short hotword string to `vocab-hotwords.txt` that voice/listen.py feeds to faster-whisper;
  3. snaps what the recogniser still got wrong back onto a known name (edit distance + a rough phonetic key).

snap() is pure and fast (well under 20 ms for hundreds of names). Nothing here touches the network.
Custom words: `vocab.json` in the config folder: {"words": [...], "contacts": [...], "slots": {"name": [...]}}.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

WIN = sys.platform == "win32"
DARWIN = sys.platform == "darwin"
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

BASE = ["Nimbus", "Claude", "ChatGPT", "Discord", "Spotify"]
# Live 2026-12-21: an app called "stop" put "stop" in the hotwords, so "stop spotify" was dropped as a hint-list echo.
COMMAND_VERBS = frozenset("stop pause play resume open close quit exit kill start launch run mute unmute next skip previous "
                          "switch show hide go turn set call message search find".split())
REFRESH_SECS = 300
MAX_HOTWORDS = 40
# Ordinary words that must never be snapped onto a name, even when they look alike.
COMMON = frozenset("""about above after again all also and any app are ask back been before best big black blue book call can
chat close come cool could dark data desk did does done down drive each edit email even every fast file files find fire first
folder for found free from game get give going good great green had has have help here hey high home how into just keep kind
know last late let light like list live look made make many mail map mean menu might mode more most move much music must name
need new next nice not note now off old one only open other our out over page paste pick play please pop put read red ready
right run said same save say see send set show side some stop take tell text than that the their them then there these they
this time tool turn type under until use very video voice volume want was way web well went were what when where which while
who why will window with work would write yes you your set up number numbers label labels badge badges grid digit digits
scroll click double right hide cancel undo speed""".split())

_lock = threading.Lock()
_state = {"entities": [], "hot": "", "at": 0.0, "index": None, "started": False}


# ---------------------------------------------------------------- matching

def _lev(a: str, b: str, cap: int = 99) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


_SUBS = [("ph", "f"), ("ck", "k"), ("kn", "n"), ("wr", "r"), ("gh", ""), ("sch", "sk"), ("ch", "x"), ("sh", "x"),
         ("th", "t"), ("qu", "kw"), ("x", "ks")]
_MAP = str.maketrans({"c": "k", "q": "k", "z": "s", "v": "f", "w": "f", "d": "t", "b": "p", "g": "k"})


def phon(s: str) -> str:
    """A rough sound key: keeps the first letter, drops vowels and h/y, folds look-alike consonants, collapses repeats."""
    s = re.sub(r"[^a-z]", "", s.lower())
    if not s:
        return ""
    for a, b in _SUBS:
        s = s.replace(a, b)
    s = s.translate(_MAP)
    out = [s[0]]
    for ch in s[1:]:
        if ch in "aeiouyh" or ch == out[-1]:
            continue
        out.append(ch)
    return "".join(out)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _build_index(entities: list[str]) -> list[tuple[str, str, str]]:
    """[(canonical, squashed lowercase, phonetic key)], names too short or too common to snap onto left out."""
    out, seen = [], set()
    for e in entities:
        n = _norm(e)
        if len(n) < 4 or n in seen or n in COMMON:
            continue
        seen.add(n)
        out.append((e, n, phon(e)))
    return out


def _bucket(index):
    """Every way of matching needs the same first sound, so only compare names that start alike."""
    b: dict = {}
    for item in index:
        b.setdefault(item[2][:1], []).append(item)
    return b


def _score(cand: str, ckey: str, n: str, key: str) -> float | None:
    """Lower is closer; None when the candidate is not close enough to count as the same name."""
    if cand == n:
        return 0.0
    limit = 1 if len(n) <= 8 else 2
    d = _lev(cand, n, limit + 1)
    if d <= limit and d / max(len(cand), len(n)) <= 0.25 and ckey and ckey[0] == key[0]:
        return d / max(len(cand), len(n))
    if len(key) >= 3 and ckey == key and abs(len(cand) - len(n)) <= 3:  # sounds the same
        return 0.3
    dk = _lev(ckey, key, 1)
    if len(key) >= 4 and len(ckey) >= 4 and dk <= 1 and ckey[:2] == key[:2] and abs(len(cand) - len(n)) <= 1:
        return 0.35 + dk * 0.05
    return None


_NAMING = re.compile(r"\b(?:timers?|alarms?|reminders?|notes?|lists?|playlists?|folders?|files?|layouts?|widgets?|projects?|"
                     r"documents?|docs?|sheets?|tabs?|groups?|workspaces?|shortcuts?|sequences?)\b.*\bcall it\b", re.I)


def snap(text: str, entities=None, max_words: int = 3) -> str:
    """Replace words that nearly match a known name (or that name split into pieces) with the name itself."""
    if not text:
        return text
    index = _bucket(_build_index(entities)) if entities is not None else _get_index()
    if not index:
        return text
    toks = [(m.start(), m.end(), m.group()) for m in re.finditer(r"[A-Za-z0-9']+", text)]
    out, i, last = [], 0, 0
    while i < len(toks):
        best = None  # (score, words used, canonical)
        for k in range(min(max_words, len(toks) - i), 0, -1):
            span = toks[i:i + k]
            # words must be separated by plain whitespace, not punctuation
            if any(text[span[j][1]:span[j + 1][0]].strip() for j in range(k - 1)):
                continue
            words = [w for _, _, w in span]
            cand = _norm("".join(words))
            if len(cand) < 4 or cand in COMMON or (k == 1 and words[0].lower() in COMMON):
                continue
            if k > 1 and all(w.lower() in COMMON for w in words):
                continue
            if [w.lower() for w in words] == ["call", "it"] and _NAMING.search(text):
                continue   # "set a timer ... and call it pasta" names the thing; it is not "Claude" (live 2026-12-21)
            ckey = phon(cand)
            for canon, n, key in index.get(ckey[:1], ()):
                if abs(len(n) - len(cand)) > 4:
                    continue
                s = _score(cand, ckey, n, key)
                if s is not None:
                    s -= 0.05 * (k - 1)  # a name spread over several words beats a lone word that is merely close
                    if best is None or s < best[0] - 1e-9:
                        best = (s, k, canon)
            if best and best[0] <= 0.0 and best[1] == k:
                break
        if best:
            a, b = toks[i][0], toks[i + best[1] - 1][1]
            out.append(text[last:a])
            out.append(best[2])
            last, i = b, i + best[1]
        else:
            i += 1
    out.append(text[last:])
    return "".join(out)


# ---------------------------------------------------------------- collecting names (per-OS adapters)

def _apps_linux() -> list[str]:
    try:
        import desktop
        names = []
        for stem, ns in desktop.desktop_apps():
            names += [n for n in ns[2:] if n] or [stem.split(".")[-1]]
        return names
    except Exception:  # noqa: BLE001
        return []


def _apps_windows() -> list[str]:
    try:
        import desktop
        return [n for n, _p in desktop._win_start_menu()]
    except Exception:  # noqa: BLE001
        return []


def _apps_mac() -> list[str]:
    out = []
    for d in ("/Applications", os.path.join(HOME, "Applications")):
        try:
            out += [f[:-4] for f in os.listdir(d) if f.endswith(".app")]
        except OSError:
            pass
    return out


def installed_apps() -> list[str]:
    return _apps_windows() if WIN else _apps_mac() if DARWIN else _apps_linux()


def open_windows() -> list[str]:
    """App classes plus the last part of each window title ("Doc – Kdenlive" gives "Kdenlive")."""
    try:
        import desktop
        wins = desktop.list_windows()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for w in wins:
        cls = (w.get("class") or "").split(".")[-1]
        if cls:
            out.append(cls)
        for part in re.split(r"\s[-–—|]\s", w.get("title") or ""):
            if 3 < len(part) <= 24 and not re.search(r"\d{3,}|[/\\]", part):
                out.append(part.strip())
    return out


def _read_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _user_file() -> dict:
    try:
        return _read_json(os.path.join(CONFIG_DIR, "vocab.json"))
    except (OSError, ValueError):
        return {}


def custom_words(user: dict | None = None) -> tuple[list[str], list[str]]:
    """(user words, contacts + sentence-slot values)"""
    user = _user_file() if user is None else user
    words = [str(w) for w in user.get("words", []) if w]
    words += [str(w) for w in (user.get("corrected") or {}).values() if w]
    other = [str(c) for c in user.get("contacts", []) if c]
    for vals in (user.get("slots") or {}).values():
        other += [str(v) for v in vals if v]
    return words, other


def learn(heard: str, right: str, config_dir: str | None = None) -> None:
    """Remember a correction ("spotty five" was really "Spotify"): it joins the word list at once."""
    d = config_dir or CONFIG_DIR
    path = os.path.join(d, "vocab.json")
    try:
        user = _read_json(path)
    except (OSError, ValueError):
        user = {}
    user.setdefault("corrected", {})[heard.strip().lower()] = right.strip()
    os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(user, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    refresh(force=True)


def collect(apps=None, windows=None, user=None) -> list[str]:
    """All names, most useful first, duplicates removed."""
    words, other = custom_words(user)
    apps = installed_apps() if apps is None else apps
    windows = open_windows() if windows is None else windows
    seen, out = set(), []
    for n in list(BASE) + words + other + list(windows) + sorted(apps, key=len):
        n = re.sub(r"\s+", " ", str(n)).strip()
        k = n.lower()
        if len(n) < 3 or k in seen:
            continue
        seen.add(k)
        out.append(n)
    return out


def hotwords(entities: list[str], limit: int = MAX_HOTWORDS) -> str:
    return " ".join([e for e in entities if len(e) <= 24][:limit])


# ---------------------------------------------------------------- cache and background refresh

def _cache_path() -> str:
    return os.path.join(CONFIG_DIR, "vocab-cache.json")


def hotwords_path() -> str:
    return os.path.join(CONFIG_DIR, "vocab-hotwords.txt")


def _set(entities: list[str], at: float) -> None:
    with _lock:
        _state.update(entities=entities, hot=hotwords(entities), at=at, index=None)


def _get_index():
    with _lock:
        if _state["index"] is None:
            _state["index"] = _bucket(_build_index(_state["entities"] or BASE))
        return _state["index"]


def _write_private(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def refresh(force: bool = False) -> list[str]:
    """Rebuild the name list (slow: reads app folders and windows); call off the main thread."""
    if not force and time.time() - _state["at"] < REFRESH_SECS and _state["entities"]:
        return _state["entities"]
    ents = collect()
    now = time.time()
    _set(ents, now)
    try:
        _write_private(_cache_path(), json.dumps({"at": now, "entities": ents}, ensure_ascii=False))
        _write_private(hotwords_path(), _state["hot"])
    except OSError:
        pass
    return ents


def load_cache() -> bool:
    try:
        c = _read_json(_cache_path())
        _set(list(c["entities"]), float(c["at"]))
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def start(interval: int = REFRESH_SECS) -> None:
    """Load the cache now and keep it fresh in a daemon thread. Safe to call twice."""
    with _lock:
        if _state["started"]:
            return
        _state["started"] = True
    load_cache()

    def loop():
        while True:
            try:
                refresh(force=time.time() - _state["at"] >= interval)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(interval)

    threading.Thread(target=loop, daemon=True, name="vocab").start()


def is_hint_echo(text: str) -> bool:
    """True when the text is only hotwords: Whisper sometimes recites its hint list over silence."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) < 2:
        return False
    if words[0] in COMMAND_VERBS:   # "stop spotify", "open discord": a command, even when every word is also an app name
        return False
    hot = set(re.findall(r"[a-z0-9]+", _state["hot"].lower())) | {w.lower() for w in BASE}
    return all(w in hot for w in words)


def read_hotwords(default: str = " ".join(BASE)) -> str:
    """For the voice process: the cached hotword string, or the default."""
    try:
        with open(hotwords_path(), encoding="utf-8") as f:
            return f.read().strip() or default
    except OSError:
        return default
