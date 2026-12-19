"""Saved prompt shortcuts for Nimbus.

Any working prompt can be saved under a short name ("standup") and run again later by three routes:
  - typing "/standup" in the bar (the bar shows a picker as soon as you type "/"),
  - saying "run standup",
  - a hotkey bound to `qs -p <dir>/shell ipc call nimbus prompt standup` (Linux) or `python3 prompts.py run standup`.

A shortcut is a markdown file in the config folder (~/.config/nimbus/prompts/standup.md, %APPDATA%\\nimbus\\prompts on
Windows) with an optional header between two "---" lines:

    ---
    description: Summarise this page
    scope: page                # "page" runs on the current browser page; the default is "global"
    domains: github.com, *.wikipedia.org
    auto: true                 # offer to run by itself on those domains (needs "prompt_auto": true in config.json)
    ---
    Summarise {url} in 5 bullets. Focus on: {args}

Placeholders: {selection} {url} {clipboard} {title} {domain} {date} {args}. Write \\{url} to keep the text "{url}".
The data a placeholder brings in (a page, the clipboard) is inserted exactly once and never expanded again, and it is
read only if the prompt uses it. Text after the shortcut name ("/standup monday") fills {args}, or is appended to the
prompt when the prompt has no {args}.

This module has no UI and no network. nimbusd.py calls `handle()` before a request reaches the model.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

WIN = os.name == "nt"
NAME_MAX = 40
KNOWN = ("selection", "url", "clipboard", "title", "domain", "date", "args")
NEEDED = ("selection", "url", "clipboard", "args")  # an empty value for these is an error, not an empty string
_PLACEHOLDER = re.compile(r"(\\?)\{(" + "|".join(KNOWN) + r")\}")
_HEADER_KEYS = ("description", "scope", "domains", "auto")
DIR: str | None = None  # tests point this at a temp folder
CONFIRM_SECONDS = 60


class PromptError(Exception):
    """Something the user can fix, worded for them."""


class Missing(PromptError):
    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__("This shortcut needs " + _and(["the " + n if n != "args" else "some extra words" for n in names])
                         + (" (select some text first)" if "selection" in names else "") + ".")


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# ---------------------------------------------------------------- storage
def config_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "nimbus")


def prompts_dir() -> str:
    return DIR or os.path.join(config_dir(), "prompts")


def slug(name: str) -> str:
    """'/Stand Up!' -> 'stand-up'. Raises PromptError when nothing usable is left (so a name can never be a path)."""
    s = re.sub(r"[^a-z0-9]+", "-", str(name).strip().lstrip("/").lower()).strip("-")[:NAME_MAX].strip("-")
    if not s:
        raise PromptError("A shortcut needs a name made of letters or numbers.")
    return s


class Prompt:
    def __init__(self, name: str, body: str, description: str = "", scope: str = "global",
                 domains: list[str] | None = None, auto: bool = False) -> None:
        self.name, self.body, self.description = slug(name), body.strip("\n"), description.strip()
        self.scope = "page" if scope == "page" else "global"
        self.domains = [d.strip().lower() for d in (domains or []) if d.strip()]
        self.auto = bool(auto)

    def as_dict(self) -> dict:
        return {"name": self.name, "description": self.description or first_line(self.body), "scope": self.scope,
                "domains": self.domains, "auto": self.auto}

    def dump(self) -> str:
        head = []
        if self.description:
            head.append("description: " + self.description.replace("\n", " "))
        if self.scope == "page":
            head.append("scope: page")
        if self.domains:
            head.append("domains: " + ", ".join(self.domains))
        if self.auto:
            head.append("auto: true")
        return ("---\n" + "\n".join(head) + "\n---\n" if head else "") + self.body + "\n"


def first_line(text: str, n: int = 70) -> str:
    line = next((l.strip() for l in text.splitlines() if l.strip()), "")
    return line if len(line) <= n else line[:n - 1].rstrip() + "…"


def parse(name: str, text: str) -> Prompt:
    """Markdown with an optional header. A file that starts with '---' but never closes it is all body."""
    meta: dict[str, str] = {}
    body = text
    m = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", text, re.S)
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            k, sep, v = line.partition(":")
            k = k.strip().lower()
            if sep and k in _HEADER_KEYS:
                meta[k] = v.split(" #", 1)[0].strip()
    return Prompt(name, body, meta.get("description", ""), meta.get("scope", "global"),
                  [d for d in re.split(r"[,\s]+", meta.get("domains", "")) if d],
                  meta.get("auto", "").lower() in ("true", "yes", "1", "on"))


def _path(name: str) -> str:
    return os.path.join(prompts_dir(), slug(name) + ".md")


def get(name: str) -> Prompt | None:
    try:
        p = _path(name)
        with open(p, encoding="utf-8") as f:
            return parse(os.path.splitext(os.path.basename(p))[0], f.read())
    except (OSError, PromptError):
        return None


def list_prompts() -> list[Prompt]:
    out = []
    try:
        names = sorted(os.listdir(prompts_dir()))
    except OSError:
        return out
    for fn in names:
        if fn.endswith(".md") and not fn.startswith("."):
            p = get(fn[:-3])
            if p and p.body.strip():
                out.append(p)
    return out


def save(name: str, body: str, description: str = "", scope: str = "global", domains: list[str] | None = None,
         auto: bool = False, overwrite: bool = False) -> Prompt:
    if not str(body).strip():
        raise PromptError("There is no prompt text to save.")
    p = Prompt(name, body, description, scope, domains, auto)
    if get(p.name) and not overwrite:
        raise PromptError(f"A shortcut called /{p.name} already exists.")
    d = prompts_dir()
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(p.dump())
        if not WIN:
            os.chmod(tmp, 0o600)
        os.replace(tmp, _path(p.name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p


def delete(name: str) -> bool:
    """Moves the file into prompts/.trash instead of erasing it. Callers must have asked the user first."""
    src = _path(name)
    if not os.path.exists(src):
        return False
    trash = os.path.join(prompts_dir(), ".trash")
    os.makedirs(trash, exist_ok=True)
    shutil.move(src, os.path.join(trash, f"{int(time.time())}-{os.path.basename(src)}"))
    return True


# ---------------------------------------------------------------- templating
def placeholders(body: str) -> list[str]:
    """The placeholders a prompt really uses (an escaped \\{url} does not count), in order, once each."""
    seen: list[str] = []
    for esc, n in _PLACEHOLDER.findall(body):
        if not esc and n not in seen:
            seen.append(n)
    return seen


def render(body: str, ctx: dict[str, str], args: str = "") -> str:
    """Fills the placeholders in one pass. Values are never scanned again, so a clipboard that contains '{url}' stays
    as typed. Raises Missing when a placeholder that needs data has none."""
    ctx = {**ctx, "args": args}
    lacking = [n for n in placeholders(body) if n in NEEDED and not str(ctx.get(n, "")).strip()]
    if lacking:
        raise Missing(lacking)

    def sub(m: re.Match) -> str:
        if m.group(1):  # \{url}: the user wants the braces
            return m.group(0)[1:]
        return str(ctx.get(m.group(2), ""))
    out = _PLACEHOLDER.sub(sub, body)
    if args and "args" not in placeholders(body):
        out = out.rstrip() + "\n\n" + args
    return out.strip()


def domain_of(url: str) -> str:
    try:
        host = urllib.parse.urlsplit(url if "//" in url else "//" + url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def domain_matches(url: str, patterns: list[str]) -> bool:
    """'github.com' matches github.com and gist.github.com; '*.wikipedia.org' matches any subdomain."""
    host = domain_of(url)
    if not host:
        return False
    for p in patterns:
        p = p.lower().removeprefix("www.")
        if fnmatch.fnmatch(host, p) or (not p.startswith("*") and host.endswith("." + p)):
            return True
    return False


def for_page(url: str, auto_only: bool = False) -> list[Prompt]:
    """Shortcuts meant for this page: page-scoped ones with no domains (any page) or a matching domain."""
    out = []
    for p in list_prompts():
        if p.scope != "page" or (auto_only and not p.auto):
            continue
        if p.domains and not domain_matches(url, p.domains):
            continue
        if auto_only and not p.domains:
            continue  # an auto shortcut with no domain would fire on every page
        out.append(p)
    return out


# ---------------------------------------------------------------- context (OS adapters)
def _out(*cmd: str, timeout: float = 3) -> str:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, encoding="utf-8")
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def clipboard_text() -> str:
    if WIN:
        return _out("powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw").rstrip("\r\n")
    if sys.platform == "darwin":
        return _out("pbpaste")
    if shutil.which("wl-paste"):
        return _out("wl-paste", "-n")
    if shutil.which("xclip"):
        return _out("xclip", "-selection", "clipboard", "-o")
    return ""


def selection_text() -> str:
    """The text selected in a desktop app: the X/Wayland primary selection. Windows and macOS have none, so the
    caller falls back to the browser's own selection (through the extension) and otherwise reports it as missing."""
    if WIN or sys.platform == "darwin":
        return ""
    if shutil.which("wl-paste"):
        return _out("wl-paste", "-p", "-n")
    if shutil.which("xclip"):
        return _out("xclip", "-selection", "primary", "-o")
    return ""


class Context:
    """Lazy values for the placeholders. `page` is a callable returning {"url","title","selection"} from the browser
    (or raising when there is none). Nothing is read until a prompt asks for it."""

    def __init__(self, page=None, clipboard=clipboard_text, selection=selection_text, now=time.time) -> None:
        self._page, self._clip, self._sel, self._now = page, clipboard, selection, now
        self._cache: dict[str, str] = {}
        self._page_data: dict | None = None

    def page(self) -> dict:
        if self._page_data is None:
            try:
                self._page_data = dict(self._page() or {}) if self._page else {}
            except Exception:  # noqa: BLE001  (no browser, or it did not answer)
                self._page_data = {}
        return self._page_data

    def get(self, name: str) -> str:
        if name in self._cache:
            return self._cache[name]
        if name == "url":
            v = self.page().get("url", "")
        elif name == "title":
            v = self.page().get("title", "")
        elif name == "domain":
            v = domain_of(self.page().get("url", ""))
        elif name == "selection":
            v = self.page().get("selection", "") or self._sel()
        elif name == "clipboard":
            v = self._clip()
        elif name == "date":
            v = time.strftime("%Y-%m-%d", time.localtime(self._now()))
        else:
            v = ""
        self._cache[name] = str(v or "")
        return self._cache[name]

    def for_body(self, body: str) -> dict[str, str]:
        return {n: self.get(n) for n in placeholders(body) if n != "args"}


def expand(p: Prompt, args: str, ctx: Context) -> str:
    return render(p.body, ctx.for_body(p.body), args.strip())


# ---------------------------------------------------------------- understanding what the user said
_SLASH = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]*)(?:\s+(.*))?$", re.S)
_RUN = re.compile(r"^(?:please\s+)?(?:run|use|start|launch|do)\s+(?:my\s+|the\s+)?(.+?)\s*$", re.I)
_SUFFIX = re.compile(r"\s+(?:shortcut|prompt|skill)$", re.I)
_SAVE = re.compile(r"^(?:please\s+)?(?:save|keep|make|turn)\s+(?:that|this|it|the last (?:prompt|request|one))"
                   r"(?:\s+(?:prompt|request))?\s+(?:as|into|to be)\s+(?:a\s+|my\s+)?(?:new\s+)?(page\s+)?(?:shortcut|prompt|skill)"
                   r"(?:\s+(?:called|named)\s+|\s+)?/?([\w -]{0,60})?$", re.I)
_SAVE2 = re.compile(r"^(?:please\s+)?(?:save|keep)\s+(?:that|this|it)\s+(?:as|under)\s+/([\w-]+)$", re.I)
_LIST = re.compile(r"^(?:please\s+)?(?:list|show|what are)\s+(?:all\s+)?(?:my\s+)?(?:saved\s+)?(?:shortcuts|prompts|skills)$"
                   r"|^what shortcuts do i have$", re.I)
_DELETE = re.compile(r"^(?:delete|remove|forget)\s+(?:my\s+|the\s+)?(?:shortcut|prompt|skill)\s+/?([\w-]+)$", re.I)
_YES = re.compile(r"^(?:yes,?\s*)?(?:please\s+)?delete (?:it|that|the shortcut)(?:\s+(?:please|now))?$|^yes delete (?:it|that)$", re.I)


def find_invocation(text: str) -> tuple[str, str, bool] | None:
    """(name, args, typed_slash) when the text calls a saved shortcut; None when it is an ordinary request.
    A typed "/name" always counts (an unknown name is reported); "run <words>" only when a saved shortcut matches, so
    "run the dishwasher" is left alone. The longest saved name at the start of the words wins; the rest is {args}."""
    text = text.strip()
    m = _SLASH.match(text)
    if m:
        return slug(m.group(1)), (m.group(2) or "").strip(), True
    m = _RUN.match(text)
    if not m:
        return None
    rest = _SUFFIX.sub("", m.group(1).strip(" .!?"))
    words = rest.split()
    have = {p.name for p in list_prompts()}
    for n in range(len(words), 0, -1):
        try:
            cand = slug(" ".join(words[:n]))
        except PromptError:
            continue
        if cand in have:
            return cand, " ".join(words[n:]), False
    return None


def derive_name(body: str) -> str:
    words = re.findall(r"[a-z0-9]+", body.lower())
    stop = {"the", "a", "an", "to", "of", "and", "me", "my", "please", "can", "you", "for", "in", "on", "this"}
    keep = [w for w in words if w not in stop][:3] or words[:3] or ["prompt"]
    return slug("-".join(keep))


class Shortcuts:
    """State the daemon keeps between requests: the last ordinary prompt, and a pending delete."""

    def __init__(self, context=None, clock=time.time) -> None:
        self.last: str = ""
        self.last_name: str = ""
        self._pending: tuple[str, float] | None = None
        self._ctx = context      # () -> Context
        self._clock = clock

    def remember(self, text: str) -> None:
        """Call with every request that is not itself a shortcut command, so 'save that' has something to save."""
        text = text.strip()
        if text and not text.startswith("/") and not _SAVE.match(text.strip(" .!?")) \
                and not _SAVE2.match(text.strip(" .!?")):
            self.last = text

    def listing(self) -> list[dict]:
        return [p.as_dict() for p in list_prompts()]

    def handle(self, text: str, page_url: str = "") -> dict | None:
        """None: not for us, carry on. {"say": ..}: answer this and stop. {"run": prompt_text, ...}: run this instead."""
        t = text.strip()
        if not t:
            return None
        if self._pending and _YES.match(t.strip(" .!")):
            name, until = self._pending
            self._pending = None
            if self._clock() <= until:
                return {"say": f"Deleted /{name}. It is in the prompts trash folder if you want it back."
                        if delete(name) else f"There is no shortcut called /{name}.", "changed": True}
            return {"say": "That was too long ago. Ask again to delete it."}
        self._pending = None
        if _LIST.match(t.strip(" .!?")):
            names = [p.name for p in list_prompts()]
            return {"say": "Your shortcuts: " + ", ".join("/" + n for n in names) + "." if names else
                    "You have no saved shortcuts yet. Say \"save that as a shortcut\" after a request you like."}
        m = _DELETE.match(t.strip(" .!?"))
        if m:
            name = slug(m.group(1))
            if not get(name):
                return {"say": f"There is no shortcut called /{name}."}
            self._pending = (name, self._clock() + CONFIRM_SECONDS)
            return {"say": f"Delete /{name}? Say \"yes, delete it\" within a minute."}
        t2 = t.strip(" .!?")
        m = _SAVE.match(t2)
        m2 = None if m else _SAVE2.match(t2)
        if m or m2:
            if not self.last:
                return {"say": "There is no earlier request to save yet."}
            page = bool(m and m.group(1))
            raw = (m.group(2) if m else m2.group(1)) or ""
            try:
                p = save(slug(raw) if raw.strip() else derive_name(self.last), self.last,
                         scope="page" if page else "global")
            except PromptError as e:
                return {"say": str(e)}
            return {"say": f"Saved as /{p.name}. Type /{p.name} or say \"run {p.name.replace('-', ' ')}\".",
                    "changed": True, "saved": p.name}
        inv = find_invocation(t)
        if not inv:
            return None
        name, args, typed = inv
        p = get(name)
        if not p:
            return {"say": f"There is no shortcut called /{name}. Type / to see them."} if typed else None
        try:
            ctx = self._ctx() if self._ctx else Context()
            if p.scope == "page" and not ctx.page().get("url"):
                return {"say": f"/{p.name} runs on a web page, and the browser extension is not connected "
                               "or has no page open."}
            text = expand(p, args, ctx)
        except PromptError as e:
            return {"say": f"/{p.name}: {e}"}
        self.last_name = p.name
        return {"run": text, "name": p.name}


def auto_for(url: str, recent: dict[str, float], now: float, cooldown: float = 1800) -> Prompt | None:
    """The auto shortcut to offer for a page that just loaded, at most once per cooldown per shortcut and domain."""
    dom = domain_of(url)
    for p in for_page(url, auto_only=True):
        key = p.name + "@" + dom
        if now - recent.get(key, -1e9) >= cooldown:
            recent[key] = now
            return p
    return None


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """'ctrl+alt+1' -> (Windows modifier flags, virtual-key code) for RegisterHotKey; None if it is not a plain
    modifier(s) + one letter, digit or F-key. At least one modifier is required, so a bare key is never grabbed."""
    mods = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8, "super": 0x8}
    flags, key = 0, ""
    for part in re.split(r"\s*\+\s*", spec.strip().lower()):
        if part in mods:
            flags |= mods[part]
        elif not key and part:
            key = part
        else:
            return None
    if not flags or not key:
        return None
    if re.fullmatch(r"[a-z0-9]", key):
        return flags | 0x4000, ord(key.upper())  # MOD_NOREPEAT
    m = re.fullmatch(r"f([1-9]|1[0-2])", key)
    return (flags | 0x4000, 0x70 + int(m.group(1)) - 1) if m else None


def main(argv: list[str]) -> int:
    """python3 prompts.py list | show NAME | run NAME [args...] | save NAME TEXT...  (run prints the filled prompt;
    a hotkey on Windows can pipe it to the bar). Reads the clipboard and selection only if the prompt uses them."""
    if not argv or argv[0] in ("list", "-l"):
        for p in list_prompts():
            print(f"/{p.name}\t{p.as_dict()['description']}")
        return 0
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "show" and rest:
            p = get(rest[0])
            print(p.dump() if p else "no such shortcut", end="")
            return 0 if p else 1
        if cmd == "run" and rest:
            p = get(rest[0])
            if not p:
                print("no such shortcut", file=sys.stderr)
                return 1
            print(expand(p, " ".join(rest[1:]), Context()))
            return 0
        if cmd == "save" and len(rest) >= 2:
            print("saved /" + save(rest[0], " ".join(rest[1:])).name)
            return 0
    except PromptError as e:
        print(e, file=sys.stderr)
        return 1
    print(main.__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
