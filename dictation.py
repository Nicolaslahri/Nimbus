"""Dictation mode: speak, and the words are typed into whatever field has focus.

Speech-to-text is the listener's job (voice/listen.py). This module takes each transcribed utterance and
  1. finds the spoken editing commands in it ("new line", "scratch that", "select last sentence", "spell out ...",
     punctuation words, "stop dictation"), with plain rules and no AI,
  2. cleans the rest up (fillers out, punctuation fixed, "Tuesday, no, Wednesday" resolved, tone to suit the app)
     with a fast model, falling back to a local rule-based cleanup when the model is slow or wrong,
  3. types it through a per-OS adapter (wtype / ydotool / xdotool on Linux, SendInput on Windows, osascript on macOS),
  4. remembers what it typed so "scratch that" can take it back.

Nothing here ever presses a bare Enter: a "new line" is Shift+Enter in chat apps (Enter would send the message)
and is refused in terminals (Enter would run the command).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"

# ================================================================ spoken command grammar (no AI)

# Commands that change or remove text. Spoken inside a sentence they are probably words ("I will delete that file"),
# so they only count when set off by pauses: at the start or end of the utterance, or next to punctuation.
STRICT = {
    ("scratch", "that"): "scratch",
    ("delete", "that"): "delete",
    ("select", "last", "sentence"): "select_sentence",
    ("select", "the", "last", "sentence"): "select_sentence",
    ("capitalize", "that"): "capitalize",
    ("capitalise", "that"): "capitalize",
    ("put", "that", "back"): "redo",
    ("stop", "dictation"): "stop",
    ("end", "dictation"): "stop",
}
# These may also end an utterance without a pause before them ("see you at six scratch that"). "delete that" may not:
# "I will delete that" is too likely to be a sentence.
END_OK = {"scratch", "select_sentence", "capitalize", "stop"}
# Commands that are safe wherever they appear.
INLINE = {
    ("new", "line"): "newline",
    ("newline",): "newline",
    ("new", "paragraph"): "paragraph",
}
# Punctuation words: spoken words -> (characters, how they join). close = hugs the word before, open = hugs the
# word after, glue = hugs both, word = ordinary spacing.
PUNCT = {
    ("comma",): (",", "close"),
    ("period",): (".", "close"),
    ("full", "stop"): (".", "close"),
    ("question", "mark"): ("?", "close"),
    ("exclamation", "mark"): ("!", "close"),
    ("exclamation", "point"): ("!", "close"),
    ("colon",): (":", "close"),
    ("semicolon",): (";", "close"),
    ("semi", "colon"): (";", "close"),
    ("ellipsis",): ("...", "close"),
    ("dot", "dot", "dot"): ("...", "close"),
    ("open", "quote"): ('"', "open"),
    ("close", "quote"): ('"', "close"),
    ("end", "quote"): ('"', "close"),
    ("open", "paren"): ("(", "open"),
    ("open", "parenthesis"): ("(", "open"),
    ("close", "paren"): (")", "close"),
    ("close", "parenthesis"): (")", "close"),
    ("open", "bracket"): ("[", "open"),
    ("close", "bracket"): ("]", "close"),
    ("dash",): ("-", "word"),
    ("hyphen",): ("-", "glue"),
}
NATO = {w: w[0] for w in ("alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november "
                          "oscar papa quebec romeo sierra tango uniform victor whiskey xray yankee zulu").split()}
NATO.update({"alfa": "a"})
SPELL = (("spell", "out"), ("spell",))
_EDGE = ".,;:!?\"'()[]{}…-–—"
_BOUNDARY = ",.;:!?…"


@dataclass
class Op:
    kind: str          # text | newline | paragraph | scratch | delete | select_sentence | capitalize | redo | spell | stop
    text: str = ""


def _core(tok: str) -> str:
    return tok.strip(_EDGE).lower()


def _ends_pause(tok: str) -> bool:
    return bool(tok) and tok[-1] in _BOUNDARY


def _match(table: dict, cores: list[str], i: int):
    """The longest phrase from the table that starts at word i: (phrase, length) or None."""
    best = None
    for phrase in table:
        n = len(phrase)
        if tuple(cores[i:i + n]) == phrase and (best is None or n > best[1]):
            best = (phrase, n)
    return best


def _spelled(tok: str) -> str:
    """Letters from one token: "B", "b.", "bravo", or Whisper's joined "N-I-M" / "n.i.m."; '' if it is not a letter."""
    t = tok.strip(",;:!?\"'()")
    if re.fullmatch(r"[A-Za-z0-9](?:[-.][A-Za-z0-9])+\.?", t):
        return re.sub(r"[-.]", "", t)
    c = _core(tok)
    if len(c) == 1 and c.isalnum():
        return c
    return NATO.get(c, "")


def _try_spell(toks: list[str], cores: list[str], i: int):
    """"spell out n i m" at word i: (letters, next index) or None when no letters follow."""
    for sp in SPELL:
        if tuple(cores[i:i + len(sp)]) == sp:
            j, letters = i + len(sp), ""
            while j < len(toks):
                got = _spelled(toks[j])
                if not got:
                    break
                letters += got
                j += 1
            return (letters, j) if letters else None
    return None


def _join_pieces(pieces: list[tuple[str, str]]) -> str:
    out, prev = "", "start"
    for s, kind in pieces:
        if not out:
            out = s
        elif kind in ("close", "glue") or prev in ("open", "glue"):
            if not (kind == "close" and out[-1] in ",.;:!?" and s[0] in ",.;:!?"):  # Whisper already wrote that mark
                out += s
        else:
            out += " " + s
        prev = kind
    return out


def parse_utterance(text: str, punctuation_words: bool = True, spell_case: str = "upper") -> list[Op]:
    """Split one transcribed utterance into text and editing commands."""
    toks = re.findall(r"\S+", text or "")
    cores = [_core(t) for t in toks]
    ops: list[Op] = []
    pieces: list[tuple[str, str]] = []

    def flush() -> None:
        if pieces:
            s = _join_pieces(pieces).strip()
            if s:
                ops.append(Op("text", s))
            pieces.clear()

    i, n = 0, len(toks)
    while i < n:
        sp = _try_spell(toks, cores, i)
        if sp:
            flush()
            ops.append(Op("spell", sp[0].upper() if spell_case == "upper" else sp[0].lower()))
            i = sp[1]
            continue
        m = _match(STRICT, cores, i)
        if m:
            phrase, ln = m
            # set off by a pause on both sides; the last word may carry it ("scratch that.") or end the utterance
            at_end = i + ln == n or _ends_pause(toks[i + ln - 1])
            if at_end and (i == 0 or _ends_pause(toks[i - 1]) or STRICT[m[0]] in END_OK):
                flush()
                ops.append(Op(STRICT[phrase]))
                i += ln
                continue
        m = _match(INLINE, cores, i)
        if m:
            flush()
            ops.append(Op(INLINE[m[0]]))
            i += m[1]
            continue
        if punctuation_words:
            m = _match(PUNCT, cores, i)
            if m:
                ch, kind = PUNCT[m[0]]
                if pieces or kind == "open":  # a lone "period" at the start of an utterance is just the word
                    pieces.append((ch, kind))
                    i += m[1]
                    continue
        pieces.append((toks[i], "word"))
        i += 1
    flush()
    return ops


START_RE = re.compile(r"^\W*(?:(?:start|begin|enter|turn on)\s+dictation(?:\s+mode)?|dictation\s+mode)\W*$", re.I)
STOP_RE = re.compile(r"^\W*(?:stop|end|exit|turn off)\s+dictation(?:\s+mode)?\W*$", re.I)


# ================================================================ cleanup: local rules and the model prompt

FILLERS = re.compile(r"(?<![\w'-])(?:u+m+|u+h+|e+r+m*|a+h+m*|h+m+|m+h?m+)(?![\w'-])[,.]?\s*", re.I)
_SELF_FIX = re.compile(r"\b([\w'-]+)[,.]\s+(?:no|sorry|i mean|no wait|wait no|actually)[,.]?\s+([\w'-]+)", re.I)


def local_cleanup(text: str, tone: str = "neutral") -> str:
    """Cleanup with plain rules: used when the model is slow, wrong or switched off. Drops fillers and repeated
    words, resolves a one-word "Tuesday, no, Wednesday", spaces and capitalizes, ends the sentence."""
    t = re.sub(r"\s+", " ", text or "").strip()
    t = FILLERS.sub("", t)
    t = _SELF_FIX.sub(lambda m: m.group(2), t)
    t = re.sub(r"\b(\w+)(\s+\1\b)+", r"\1", t, flags=re.I)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"\bi\b(?=[\s',.!?]|$)", "I", t)
    if tone != "code":   # code, commands and notes keep the case they were said in
        t = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), t)
    t = t.strip(" ,;")
    if t and tone != "code" and t[-1] not in ".!?…:)\"'" and not t.endswith(("-", "/")):
        t += "."
    return t


TONES = {
    "casual": "casual and conversational, like a chat message: contractions fine, short sentences, no stiff phrasing",
    "formal": "polished and professional, like an email: full sentences, no slang, correct punctuation",
    "neutral": "neutral and clear: keep the speaker's own register",
    "code": "literal: the text goes into code, a terminal or notes; change as little as possible, no added full stop",
}

CLEANUP_SYSTEM = """You clean up speech-to-text for dictation. The user spoke; the text will be typed into an app.
You get JSON: {"spoken": "...", "tone": "...", "app": "...", "before": "..."}.
Return JSON only: {"text": "<the cleaned text>"}.
Rules:
- Remove filler sounds and false starts (um, uh, you know, like when it is only a filler).
- Fix punctuation and capitalization. "before" is the text already in the field: continue it naturally (do not
  capitalize mid-sentence, and do not repeat it).
- Apply spoken self-corrections: "Tuesday, no, Wednesday" becomes "Wednesday"; "meet at 3, I mean 4" becomes "meet at 4".
- Keep the speaker's words and meaning. Do not add facts, do not answer questions in the text, do not summarize.
- Hinglish and Hindi are fine: keep every language and script exactly as spoken, never translate or transliterate.
- Keep names, numbers, code, URLs and anything inside quotes unchanged.
- Match the tone given. No greeting, no sign-off, no commentary, no markdown, no line breaks.
- If the spoken text is only noise, return {"text": ""}."""

CASUAL_APPS = ("discord", "slack", "whatsapp", "telegram", "signal", "element", "messages", "messenger", "teams",
               "skype", "viber", "zulip", "ferdium")
CASUAL_TITLES = ("whatsapp", "messenger", "discord", "telegram", "slack", "instagram", "twitter", "reddit")
FORMAL_APPS = ("thunderbird", "evolution", "geary", "kmail", "outlook", "mail", "mutt", "betterbird", "mailspring",
               "winword", "soffice")
FORMAL_TITLES = ("gmail", "inbox", "outlook", "proton mail", "zoho mail", "yahoo mail", "new message")
CODE_APPS = ("code", "vscodium", "cursor", "zed", "emacs", "nvim", "vim", "idea", "pycharm", "webstorm", "clion",
             "sublime_text", "kate", "gedit", "notepad++", "devenv")
TERMINAL_APPS = ("kitty", "alacritty", "foot", "wezterm", "konsole", "gnome-terminal", "xterm", "terminal",
                 "windowsterminal", "cmd", "powershell", "ghostty", "tilix", "urxvt")


def _app_in(cls: str, names: tuple) -> bool:
    return any(a == cls or a in cls.replace("_", ".").split(".") or (len(a) > 4 and a in cls) for a in names)


@dataclass
class Profile:
    app: str = ""
    tone: str = "neutral"
    soft_newline: bool = False     # chat apps: Enter sends, so a new line is Shift+Enter
    allow_newline: bool = True     # terminals: Enter would run what was typed


def profile_for(window: dict | None, overrides: dict | None = None) -> Profile:
    """The tone and newline behaviour for the focused app. overrides (config "dictation"."tones") maps an app
    class or a word in the window title to "casual" | "formal" | "neutral" | "code"."""
    w = window or {}
    cls = re.sub(r"\.exe$", "", str(w.get("class") or w.get("app") or "").lower())
    title = str(w.get("title") or "").lower()
    tone = None
    for key, val in (overrides or {}).items():
        k = str(key).lower()
        if val in TONES and k and (k == cls or k in title):
            tone = val
            break
    if tone is None:
        if _app_in(cls, TERMINAL_APPS + CODE_APPS):
            tone = "code"
        elif any(t in title for t in FORMAL_TITLES) or _app_in(cls, FORMAL_APPS):
            tone = "formal"
        elif any(t in title for t in CASUAL_TITLES) or _app_in(cls, CASUAL_APPS):
            tone = "casual"
        else:
            tone = "neutral"
    return Profile(app=cls, tone=tone, soft_newline=tone == "casual", allow_newline=not _app_in(cls, TERMINAL_APPS))


_APP_NAMES = {"org.gnome.gedit": "Notes", "gedit": "Notes", "org.kde.kate": "Kate", "code": "VS Code", "vscodium": "VSCodium",
              "org.mozilla.firefox": "Firefox", "firefox": "Firefox", "google-chrome": "Chrome", "chrome": "Chrome", "chromium": "Chromium",
              "org.gnome.notes": "Notes", "notes": "Notes", "notepad": "Notepad", "winword": "Word", "excel": "Excel", "slack": "Slack",
              "discord": "Discord", "thunderbird": "Thunderbird", "obsidian": "Obsidian", "telegram-desktop": "Telegram"}


def app_display(window: dict | None) -> str:
    """The focused app's name for a person (\"Notes\", not \"org.gnome.Gedit\"). \"\" when no window is known."""
    w = window or {}
    cls = re.sub(r"\.exe$", "", str(w.get("class") or w.get("app") or "").strip(), flags=re.I)
    if not cls:
        return ""
    low = cls.lower()
    if low in _APP_NAMES:
        return _APP_NAMES[low]
    last = re.split(r"[./]", low)[-1] if "." in low and low.count(".") >= 2 else low
    if last in _APP_NAMES:
        return _APP_NAMES[last]
    return re.sub(r"[-_]+", " ", last).strip().title()


def build_cleanup_prompt(spoken: str, profile: Profile | None = None, before: str = "") -> tuple[str, str]:
    """(system prompt, user message) for the cleanup model. The system prompt is fixed so a warm session can keep it;
    everything that changes per utterance goes in the JSON user message."""
    p = profile or Profile()
    msg = {"spoken": spoken, "tone": TONES.get(p.tone, TONES["neutral"]), "app": p.app or "unknown",
           "before": (before or "")[-160:]}
    return CLEANUP_SYSTEM, json.dumps(msg, ensure_ascii=False)


def parse_cleanup_reply(reply) -> str | None:
    """The cleaned text out of the model's reply (a dict, a JSON string or bare text); None if unusable."""
    if isinstance(reply, dict):
        t = reply.get("text")
        return t.strip() if isinstance(t, str) else None
    if not isinstance(reply, str):
        return None
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip())
    try:
        o = json.loads(s)
        if isinstance(o, (dict, str)):
            return parse_cleanup_reply(o)
    except ValueError:
        pass
    m = re.search(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"', s)
    if m:
        try:
            return json.loads('"' + m.group(1) + '"').strip()
        except ValueError:
            return None
    return s if s and not s.startswith("{") else None


def sane(spoken: str, cleaned: str | None) -> bool:
    """Reject a model answer that drifted: empty for real speech, much longer than what was said, or a chat reply."""
    if cleaned is None or "\n" in cleaned.strip():
        return False
    sw, cw = len(spoken.split()), len(cleaned.split())
    if sw >= 3 and cw == 0:
        return False
    if cw > sw * 1.6 + 4 or (sw >= 8 and cw < sw * 0.25):
        return False
    return not re.match(r"^(sure|here(?:'s| is)|certainly|of course)\b", cleaned, re.I)


def http_asker(cfg: dict, config_dir: str = ""):
    """A cleanup asker for an OpenAI-compatible endpoint: cfg = {"url", "model", "key_file", "timeout"}."""
    import urllib.request

    def ask(system: str, user: str) -> dict:
        key = ""
        if cfg.get("key_file"):
            try:
                path = os.path.expanduser(cfg["key_file"])
                key = open(path if os.path.isabs(path) else os.path.join(config_dir, path), encoding="utf-8").read().strip()
            except OSError:
                pass
        body = json.dumps({"model": cfg.get("model", ""), "max_tokens": 400, "temperature": 0,
                           "chat_template_kwargs": {"enable_thinking": False},
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
        req = urllib.request.Request(cfg["url"].rstrip("/") + "/chat/completions", body,
                                     {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout", 6))) as r:
            return {"text": parse_cleanup_reply(json.load(r)["choices"][0]["message"]["content"]) or ""}
    return ask


# ================================================================ typing adapters

class TyperError(RuntimeError):
    pass


class Typer:
    """Types into the focused field. Subclasses implement the OS calls; every call is one small operation."""
    name = "none"

    def available(self) -> bool:
        return False

    def type_text(self, s: str) -> None:
        raise TyperError("no way to type on this system")

    def backspace(self, n: int) -> None:
        raise TyperError("no way to type on this system")

    def select_back(self, n: int) -> None:
        raise TyperError("no way to type on this system")

    def newline(self, soft: bool = False) -> None:
        raise TyperError("no way to type on this system")


def _chunks(n: int, size: int = 200):
    n = max(0, min(int(n), 4000))
    while n > 0:
        yield min(size, n)
        n -= size


class LinuxTyper(Typer):
    """wtype on Wayland (types any Unicode), else ydotool, else xdotool on X11. run and which are injectable for tests."""

    K = {"BackSpace": 14, "Left": 105, "Return": 28, "Shift": 42, "Ctrl": 29, "v": 47}  # linux input-event codes

    def __init__(self, run=None, which=None, env=None) -> None:
        self._run = run or (lambda cmd, **kw: subprocess.run(cmd, check=True, timeout=20, **kw))
        which = which or shutil.which
        wayland = bool((os.environ if env is None else env).get("WAYLAND_DISPLAY"))
        if wayland and which("wtype"):
            self.name = "wtype"
        elif which("ydotool"):
            self.name = "ydotool"
        elif which("xdotool") and not wayland:
            self.name = "xdotool"
        else:
            self.name = "none"

    def available(self) -> bool:
        return self.name != "none"

    def _need(self) -> None:
        if self.name == "none":
            raise TyperError("install wtype or ydotool to dictate")

    def _keys(self, *codes: int) -> None:
        self._run(["ydotool", "key", *[f"{c}:1" for c in codes], *[f"{c}:0" for c in reversed(codes)]])

    def type_text(self, s: str) -> None:
        self._need()
        if not s:
            return
        if self.name == "wtype":
            self._run(["wtype", "--", s])
        elif self.name == "xdotool":
            self._run(["xdotool", "type", "--clearmodifiers", "--delay", "4", "--", s])
        elif all(c.isascii() and c.isprintable() for c in s):
            self._run(["ydotool", "type", "-d", "4", "-H", "4", "--", s])
        else:  # Hindi, emoji: through the clipboard
            self._run(["wl-copy"], input=s.encode())
            time.sleep(0.08)
            self._keys(self.K["Ctrl"], self.K["v"])

    def backspace(self, n: int) -> None:
        self._need()
        for k in _chunks(n):
            if self.name == "wtype":
                self._run(["wtype", *(["-k", "BackSpace"] * k)])
            elif self.name == "xdotool":
                self._run(["xdotool", "key", "--clearmodifiers", *(["BackSpace"] * k)])
            else:
                self._run(["ydotool", "key", *[f"{self.K['BackSpace']}:{d}" for _ in range(k) for d in (1, 0)]])

    def select_back(self, n: int) -> None:
        self._need()
        for k in _chunks(n, 400):
            if self.name == "wtype":
                self._run(["wtype", "-M", "shift", *(["-k", "Left"] * k), "-m", "shift"])
            elif self.name == "xdotool":
                self._run(["xdotool", "key", "--clearmodifiers", *(["shift+Left"] * k)])
            else:
                body = [f"{self.K['Left']}:{d}" for _ in range(k) for d in (1, 0)]
                self._run(["ydotool", "key", f"{self.K['Shift']}:1", *body, f"{self.K['Shift']}:0"])

    def newline(self, soft: bool = False) -> None:
        self._need()
        if self.name == "wtype":
            self._run(["wtype", *(["-M", "shift"] if soft else []), "-k", "Return", *(["-m", "shift"] if soft else [])])
        elif self.name == "xdotool":
            self._run(["xdotool", "key", "--clearmodifiers", "shift+Return" if soft else "Return"])
        else:
            self._keys(*((self.K["Shift"], self.K["Return"]) if soft else (self.K["Return"],)))


class WindowsTyper(Typer):
    """SendInput through desktop.py's helpers (Unicode keystrokes: any language, whatever the keyboard layout).
    type_fn(text) and tap_fn(*vks, repeat=n) are injectable for tests."""
    name = "sendinput"
    VK = {"BackSpace": 0x08, "Return": 0x0D, "Shift": 0x10, "Left": 0x25}

    def __init__(self, type_fn=None, tap_fn=None) -> None:
        self._type, self._tap = type_fn, tap_fn

    def available(self) -> bool:
        return WIN or self._type is not None

    def _load(self) -> None:
        if self._type is not None:
            return
        import desktop
        self._type = desktop._WinHands(False).type

        def tap(*vks: int, repeat: int = 1) -> None:
            items = []
            for _ in range(repeat):
                items += [desktop._win_key_item(v, True) for v in vks] + [desktop._win_key_item(v, False) for v in reversed(vks)]
            desktop._win_input(*items)
        self._tap = tap

    def type_text(self, s: str) -> None:
        self._load()
        self._type(s.replace("\n", " "))   # a line break goes through newline(), never as a bare Enter in text

    def backspace(self, n: int) -> None:
        self._load()
        for k in _chunks(n):
            self._tap(self.VK["BackSpace"], repeat=k)

    def select_back(self, n: int) -> None:
        self._load()
        for k in _chunks(n, 400):
            self._tap(self.VK["Shift"], self.VK["Left"], repeat=k)

    def newline(self, soft: bool = False) -> None:
        self._load()
        self._tap(*((self.VK["Shift"], self.VK["Return"]) if soft else (self.VK["Return"],)))


class MacTyper(Typer):
    """macOS: System Events through osascript (needs the Accessibility permission). Best effort, not tested on a Mac."""
    name = "osascript"
    CODES = {"BackSpace": 51, "Left": 123, "Return": 36}

    def __init__(self, run=None, which=None) -> None:
        self._run = run or (lambda cmd, **kw: subprocess.run(cmd, check=True, timeout=20, **kw))
        self._which = which or shutil.which

    def available(self) -> bool:
        return bool(self._which("osascript"))

    def _script(self, line: str) -> None:
        self._run(["osascript", "-e", f'tell application "System Events" to {line}'])

    def type_text(self, s: str) -> None:
        self._script('keystroke "' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"')

    def backspace(self, n: int) -> None:
        for k in _chunks(n):
            self._script(f"repeat {k} times\nkey code {self.CODES['BackSpace']}\nend repeat")

    def select_back(self, n: int) -> None:
        for k in _chunks(n, 400):
            self._script(f"repeat {k} times\nkey code {self.CODES['Left']} using shift down\nend repeat")

    def newline(self, soft: bool = False) -> None:
        self._script(f"key code {self.CODES['Return']}" + (" using shift down" if soft else ""))


def default_typer() -> Typer:
    return WindowsTyper() if WIN else MacTyper() if MAC else LinuxTyper()


# ================================================================ the session

@dataclass
class Result:
    ok: bool = True
    typed: str = ""
    ops: list[str] = field(default_factory=list)
    stopped: bool = False
    via: str = "none"       # model | local | none
    error: str = ""
    note: str = ""


class Dictation:
    """One dictation session. Keeps what it typed (to take it back), the selection it made, and serializes utterances.

    ask(system, user) -> dict or str is the cleanup model call; None means local cleanup only.
    window() -> the focused window dict (class, title). Both are injected, so tests need neither a desktop nor a model.
    The history only knows what this session typed: if the user types or moves the cursor by hand in between,
    "scratch that" still removes the characters it typed last, at the cursor."""

    HISTORY = 200

    def __init__(self, typer: Typer | None = None, ask=None, window=None, cfg: dict | None = None, emit=None) -> None:
        self.typer = typer or default_typer()
        self.ask = ask
        self.window = window or (lambda: None)
        self.cfg = cfg or {}
        self.emit = emit or (lambda ev, data: None)
        self.active = False
        self.chunks: list[str] = []     # what this session typed, newest last
        self.redo_stack: list[str] = []
        self.selected = 0               # characters selected back from the end of the typed text
        self.lock = threading.Lock()
        self.timeout = float(self.cfg.get("model_timeout", 4.0))
        self.min_ai_words = int(self.cfg.get("ai_min_words", 3))

    # ---- lifecycle
    def start(self) -> Result:
        if not self.typer.available():
            return Result(ok=False, error="Dictation needs wtype or ydotool installed" if not (WIN or MAC) else "Dictation cannot type here")
        self.active = True
        self.chunks, self.redo_stack, self.selected = [], [], 0
        try:
            app = app_display(self.window())
        except Exception:  # noqa: BLE001
            app = ""
        self._notify(app=app)          # the pill reads "typing into Notes" from the first beat, not only after the first insert
        return Result(note="Dictation on. Say stop dictation to end.")

    def stop(self) -> Result:
        self.active = False
        self.selected = 0
        self._notify()
        return Result(stopped=True, note="Dictation off")

    def toggle(self) -> Result:
        return self.stop() if self.active else self.start()

    def _notify(self, **extra) -> None:
        try:
            self.emit("dictation", {"active": self.active, "last": self.last_inserted(), **extra})
        except Exception:  # noqa: BLE001
            pass

    # ---- state
    def tail(self) -> str:
        return "".join(self.chunks[-40:])[-4000:]

    def last_inserted(self) -> str:
        return self.chunks[-1] if self.chunks else ""

    def _push(self, s: str) -> None:
        self.chunks.append(s)
        del self.chunks[:-self.HISTORY]

    def _drop_tail(self, n: int) -> str:
        """Forget the last n typed characters (they were deleted or replaced); returns them."""
        gone = ""
        while n > 0 and self.chunks:
            c = self.chunks.pop()
            if len(c) <= n:
                gone, n = c + gone, n - len(c)
            else:
                gone = c[-n:] + gone
                self.chunks.append(c[:-n])
                n = 0
        return gone

    # ---- one utterance
    def handle(self, utterance: str, once: bool = False) -> Result:
        """Run one transcribed utterance. once=True works while dictation mode is off (push-to-talk dictation)."""
        with self.lock:
            if not self.active and not once:
                return Result(ok=False, error="Dictation is off")
            if not self.typer.available():
                return Result(ok=False, error="Nothing to type with: install wtype or ydotool")
            res = Result()
            ops = parse_utterance(utterance, self.cfg.get("punctuation_words", True), self.cfg.get("spell_case", "upper"))
            prof = profile_for(self.window(), self.cfg.get("tones"))
            ops = self._fold_scratch(ops)
            try:
                for i, op in enumerate(ops):
                    self._run_op(op, prof, res, ops[i + 1] if i + 1 < len(ops) else None)
                    res.ops.append(op.kind)
                    if res.stopped:
                        break
            except Exception as e:  # noqa: BLE001
                res.ok, res.error = False, f"Typing failed: {e}"
            self._notify(app=app_display(self.window()) or prof.app, tone=prof.tone, typed=res.typed)
            return res

    @staticmethod
    def _fold_scratch(ops: list[Op]) -> list[Op]:
        """"hello there, scratch that": the scratch cancels the words said just before it in the same breath."""
        out: list[Op] = []
        for op in ops:
            if op.kind in ("scratch", "delete") and out and out[-1].kind in ("text", "spell"):
                out.pop()
            else:
                out.append(op)
        return out

    def _space_before(self, s: str) -> str:
        last = self.tail()[-1:]
        if not last or last.isspace() or last in "([" or not s or s[0] in ",.;:!?)]…":
            return ""
        return " "

    def _type(self, s: str, res: Result) -> None:
        if not s:
            return
        if self.selected:  # typing over a selection replaces it
            self._drop_tail(self.selected)
            self.selected = 0
        s = self._space_before(s) + s
        self.typer.type_text(s)
        self._push(s)
        self.redo_stack.clear()
        res.typed += s

    def _clean(self, spoken: str, prof: Profile, res: Result) -> str:
        words = len(spoken.split())
        if self.ask is not None and words >= (6 if prof.tone == "code" else self.min_ai_words):
            system, user = build_cleanup_prompt(spoken, prof, self.tail())
            out: list = []

            def work() -> None:
                try:
                    out.append(self.ask(system, user))
                except Exception:  # noqa: BLE001
                    out.append(None)
            th = threading.Thread(target=work, daemon=True)
            th.start()
            th.join(self.timeout)
            cleaned = parse_cleanup_reply(out[0]) if out else None
            if cleaned is not None:
                cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if sane(spoken, cleaned):
                res.via = "model"
                return cleaned
        res.via = "local" if res.via != "model" else "model"
        return local_cleanup(spoken, prof.tone)

    def _run_op(self, op: Op, prof: Profile, res: Result, nxt: Op | None = None) -> None:
        k = op.kind
        if k == "text":
            text = self._clean(op.text, prof, res)
            if nxt is not None and nxt.kind == "spell":
                text = text.rstrip(".")   # "my tag is" + spelled letters: one sentence, not two
            self._type(text, res)
        elif k == "spell":
            self._type(op.text, res)
        elif k in ("newline", "paragraph"):
            if not prof.allow_newline:
                res.note = "New line is off in terminals (Enter would run the command)"
                return
            if self.selected:
                self._drop_tail(self.selected)
                self.selected = 0
            count = 1 if k == "newline" else 2
            for _ in range(count):
                self.typer.newline(prof.soft_newline)
            self._push("\n" * count)
            self.redo_stack.clear()
            res.typed += "\n" * count
        elif k in ("scratch", "delete"):
            self.undo(res)
        elif k == "redo":
            self.redo(res)
        elif k == "select_sentence":
            self._select_sentence(res)
        elif k == "capitalize":
            self._capitalize(res)
        elif k == "stop":
            self.active = False
            self.selected = 0
            res.stopped = True
            res.note = "Dictation off"

    # ---- editing
    def undo(self, res: Result | None = None) -> Result:
        """Take back the selection if there is one, else the last thing typed."""
        res = res or Result()
        if self.selected:
            gone = self._drop_tail(self.selected)
            self.typer.backspace(1)   # Backspace removes the whole selection
            self.selected = 0
            if self.tail().endswith(" "):   # and the space that separated it from the sentence before
                self.typer.backspace(1)
                self._drop_tail(1)
            self.redo_stack.append(gone)
            res.note = f"Deleted “{gone.strip()[:40]}”"
        elif self.chunks:
            last = self.chunks.pop()
            self.typer.backspace(len(last))
            self.redo_stack.append(last)
            res.note = f"Took back “{last.strip()[:40]}”"
        else:
            res.note = "Nothing to take back"
        return res

    def redo(self, res: Result | None = None) -> Result:
        res = res or Result()
        if not self.redo_stack:
            res.note = "Nothing to put back"
            return res
        s = self.redo_stack.pop()
        self.typer.type_text(s)
        self._push(s)
        res.typed += s
        return res

    def _select_sentence(self, res: Result) -> None:
        t = self.tail()
        body = t.rstrip()
        if not body:
            res.note = "Nothing to select"
            return
        sentence = re.split(r"(?<=[.!?…])\s+|\n+", body)[-1]
        n = len(sentence) + len(t) - len(body)
        self.typer.select_back(n)
        self.selected = n
        res.note = f"Selected “{sentence[:40]}”"

    def _capitalize(self, res: Result) -> None:
        t = self.tail()
        if not t.strip():
            res.note = "Nothing to capitalize"
            return
        if self.selected:
            new = re.sub(r"(\w)(\S*)", lambda m: m.group(1).upper() + m.group(2), t[-self.selected:])
            self._drop_tail(self.selected)
            self.selected = 0
            self.typer.type_text(new)       # typing over the selection replaces it
            self._push(new)
            res.typed += new
            return
        m = re.search(r"(\w+)(\W*)$", t)
        if not m or m.group(1)[0].isupper():
            res.note = "Already capitalized"
            return
        word, trail = m.group(1), m.group(2)
        n = len(word) + len(trail)
        self.typer.backspace(n)
        self._drop_tail(n)
        new = word[0].upper() + word[1:] + trail
        self.typer.type_text(new)
        self._push(new)
        res.typed += new
