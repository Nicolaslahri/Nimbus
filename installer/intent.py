"""Intent: does this sentence ask to install, remove or undo something, and what should be searched?

A cheap regex gate decides whether to look at all. Then (optionally) a model names what to search for;
the model never writes shell. Without a model a rule parser still gets the common phrasings."""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field

STRONG = r"install|uninstall|reinstall"
WEAK = r"get|add|download|grab|fetch|put|setup|set\s?up|need|want|remove|delete|undo|take\s+off"
HINT_NOUN = (r"extensions?|add-?ons?|plug-?ins?|fonts?|typefaces?|packages?|librar(?:y|ies)|modules?|repos?|repositor(?:y|ies)|"
             r"apps?|applications?|programs?|software|tool|tools|cli|theme|codec|driver|github|pypi|npm|pip|flatpak|appimage|"
             r"winget|scoop|choco|chocolatey|aur|pacman|brew|crate|cargo")
NOT_SOFTWARE = (r"meeting|alarm|reminder|timer|calendar|appointment|call\b|event|account|wi-?fi|notification|routine|"
                r"schedule|shortcut|hotkey|volume|brightness|workspace|tab\b|window|folder|list\b|note\b|email|message|"
                r"playlist|song|music|video|movie|order|ticket|booking|flight|table|reservation|birthday|task\b|todo|"
                r"cart|basket|milk|coffee|water|food|recipe|dock\b|taskbar|favou?rites|startup|autostart|sidebar|panel\s+of")
_PIN_TO = re.compile(r"\b(?:to|on|in|into)\s+(?:my\s+|the\s+)?(?:dock|taskbar|favou?rites|desktop|startup|sidebar|bar|panel)\b", re.I)

_CAPABILITY = re.compile(
    r"\bi\s+(?:need|want|would like|wish i had)\s+(?:something|a tool|an? app|an? program|some ?thing|software|an? way|"
    r"an? application)\s+(?:to|for|that)\b|\b(?:is there|do you know|any)\s+(?:an?\s+)?(?:app|tool|program|software)\s+(?:to|for|that)\b|"
    r"\b(?:find|get|install|download)\s+me\s+(?:an?\s+)?(?:app|tool|program|software)\s+(?:to|for|that)\b|"
    r"^\s*(?:(?:hey\s+)?(?:nimbus\s*,?\s*)?)?(?:something|an?\s+(?:app|tool|program)|software)\s+(?:to|for|that)\b|"
    r"\bi\s+(?:need|want|require)\s+(?:something|anything)\s+(?:to|for|that|which)\b|"
    r"\bi\s+(?:need|want)\s+(?:an?\s+|some\s+)?(?:good\s+|free\s+|simple\s+|lightweight\s+)?[\w -]{0,24}?"
    r"(?:editor|recorder|player|converter|downloader|viewer|manager|client|scanner|compressor|extractor|burner|mixer|"
    r"screenshotter|screenshot tool|vpn|torrent client|pdf (?:reader|editor))\b|"
    r"\b(?:koi|ek)\s+(?:app|tool|software|program)\s+(?:jo|chahiye|batao|do|dena)\b|"
    r"\b(?:kuch|koi\s+\w+)\s+chahiye\b.*\b(?:karne|krne)\b|\b(?:karne|krne)\s+ke\s+liye\s+(?:kuch|koi\s+\w+)\s+chahiye\b", re.I)

_GATE_STRONG = re.compile(rf"\b(?:{STRONG})\b", re.I)
_GATE_WEAK = re.compile(rf"\b(?:{WEAK})\b", re.I)
_GATE_NOUN = re.compile(rf"\b(?:{HINT_NOUN})\b|github\.com/|\bfor\s+(?:vs\s?code|vscode|cursor|codium|chrome|firefox|brave|edge|premiere|photoshop)\b", re.I)
_PUT_ON_PC = re.compile(r"\b(?:put|get|have|want|need|download|install|use)\b.*\bon\s+my\s+(?:pc|computer|laptop|machine|desktop)\b", re.I)
_REMOVE = re.compile(r"^\s*(?:please\s+|nimbus,?\s+)*(?:uninstall|remove|delete|get\s+rid\s+of|take\s+off)\b", re.I)
_UNDO = re.compile(r"^\s*(?:please\s+|nimbus,?\s+)*(?:undo|revert)\s+(?:that(?:\s+install(?:ation)?)?|this(?:\s+install(?:ation)?)?|the\s+(?:last\s+)?install(?:ation)?|it|last\s+install(?:ation)?|my\s+last\s+install(?:ation)?)\s*[.!]?$", re.I)
_REMOVE_THAT = re.compile(r"^\s*(?:please\s+|nimbus,?\s+)*(?:remove|uninstall|delete|get\s+rid\s+of)\s+(?:that|it|this)\s*[.!]?$", re.I)
_SET_UP = re.compile(r"\bset\s?up\b\s+(.*)", re.I)
_KNOWN = re.compile(r"\b(?:obs|ffmpeg|vlc|gimp|krita|blender|audacity|handbrake|kdenlive|inkscape|node(?:js)?|python|rust|docker|"
                    r"git|neovim|vim|htop|btop|yt-dlp|7zip|imagemagick|discord|spotify|steam|telegram|signal|firefox|chromium|"
                    r"libreoffice|thunderbird|qbittorrent|jq|ripgrep|fzf|tmux|wget|curl|vlc|mpv|zoom|slack|notion|obsidian|figma|postman|"
                    r"wireshark|filezilla|brave|chrome|vscode|vs\s?code|davinci(?:\s+resolve)?|darktable|ardour|lmms|"
                    r"flameshot|shotcut|openshot|sublime(?:\s+text)?|bitwarden|keepassxc|syncthing|zotero|anki|calibre|"
                    r"telegram|whatsapp|skype|dropbox|nextcloud|handbrake|winrar|putty|powertoys|"
                    r"paint\.?net|sharex|git|java|jdk|ruby|php|deno|bun|pnpm|yarn|pipx|ollama|lm\s?studio)\b", re.I)


@dataclass
class Intent:
    action: str = "install"          # install | remove | undo
    kind_hint: str = ""              # app | chrome-ext | vscode-ext | font | python | node | repo | adobe-ext | ""
    queries: list[str] = field(default_factory=list)
    goal: str = ""
    editor: str = ""                 # code | cursor | codium when the user named one
    browser: str = ""
    raw: str = ""


_TYPO_VERBS = ("install", "uninstall", "download", "reinstall", "setup")
_HINGLISH_TAIL = re.compile(r"\s*(?:please\s+|pls\s+|plz\s+)?(?:kar\s*do|karo|kar\s*de|kardo|kar\s*dena|krdo|kr\s*do|kar\s*dijiye|karna)\s*[.!]?$", re.I)
_HINGLISH_ADD = re.compile(r"^\s*(?P<x>.+?)\s+(?:laga\s*do|lagao|laga\s*de|lagado|laga\s*dena|daal\s*do|dal\s*do|daalo|daal\s*de)\s*[.!]?$", re.I)
_HINGLISH_NEED = re.compile(r"^\s*(?:mujhe|mereko|mujhko|muje|mjhe|hamein)\s+(?P<x>.+?)\s+(?:chahiye|chaiye|chahie|chahiye\s+yaar|chaahiye)\s*[.!]?$", re.I)
_HINGLISH_CAP = re.compile(r"^\s*(?:mujhe|mereko|mujhko)?\s*(?P<x>.+?)\s+(?:karne|krne)\s+ke\s+liye\s+(?:kuch|koi\s+\w+|app|tool|software)\s*(?:chahiye|chaiye|batao|do|dena)?\s*[.!?]?$", re.I)
_HINGLISH_REMOVE = re.compile(r"^\s*(?P<x>.+?)\s+(?:hata\s*do|hatao|hata\s*de|uninstall\s+kar\s*do|nikal\s*do|nikaal\s*do|delete\s+kar\s*do|remove\s+kar\s*do)\s*[.!]?$", re.I)


def _fix_typo(w: str) -> str:
    lw = w.lower()
    if lw in _TYPO_VERBS or len(lw) < 5 or not lw.isalpha():
        return w
    near = difflib.get_close_matches(lw, _TYPO_VERBS, n=1, cutoff=0.78)
    return near[0] if near else w


def normalize(text: str) -> str:
    """One English sentence from casual, typo-ridden or Hinglish input. Words the rules already understand pass through."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!]?\s+", "", t, flags=re.I)
    t = re.sub(r"\b(?:pls|plz)\b", "please", t, flags=re.I)
    m = _HINGLISH_REMOVE.match(t)
    if m:
        return "uninstall " + m["x"].strip()
    m = _HINGLISH_CAP.match(t)
    if m and not re.search(r"\bchahiye\b", m["x"], re.I):
        return "I need something to " + m["x"].strip()
    m = _HINGLISH_NEED.match(t)
    if m:
        return "I need " + m["x"].strip()
    m = _HINGLISH_ADD.match(t)
    if m:
        return "install " + m["x"].strip()
    t = _HINGLISH_TAIL.sub("", t)
    words = t.split(" ")
    if words:  # only the first three words can be the verb; a typo in a name stays a typo in the name
        words[:3] = [_fix_typo(w) for w in words[:3]]
    t = " ".join(words)
    t = re.sub(r"^((?:please )?(?:can|could|would|will) you (?:please )?)?(?:download|install) (.+) kar$", r"\1install \2", t, flags=re.I)
    m = re.match(r"^(?P<x>.+?)\s+(?:install|download)$", t, re.I)  # "obs install" / "vlc download"
    if m and not re.search(rf"\b(?:{WEAK}|{STRONG}|revert|how|why|what|when|to)\b", m["x"], re.I):
        t = "install " + m["x"]
    return t


def looks_like_undo(text: str) -> bool:
    """"undo that", "remove it": reverse the last thing Nimbus installed (api checks the ledger first)."""
    t = normalize(text)
    return bool(_UNDO.match(t) or _REMOVE_THAT.match(t))


_FILE_WORDS = re.compile(r"\b(?:files?|folders?|director(?:y|ies)|photos?|pictures?|images?|docs?|documents?|downloads?|trash|bin|history|"
                         r"cache|cookies|tabs?|messages?|emails?|mails?|notes?|events?|lines?|text|word|words|paragraph|page|clip|"
                         r"clips|track|layer|layers|sequence|marker|markers|timeline|background|watermark|noise|tag|tags)\b", re.I)


def looks_like_install(text: str) -> bool:
    """Cheap gate: is this probably a request to install, set up, get or remove a piece of software?"""
    t = normalize(text)
    if not t or len(t) > 400:
        return False
    if _UNDO.match(t) or _REMOVE_THAT.match(t):
        return False  # "undo that" belongs to looks_like_undo: another feature may own a plain undo
    if _CAPABILITY.search(t) or _PKG_FOR.match(t):
        return True
    if _PIN_TO.search(t) and not _GATE_STRONG.search(t):
        return False  # "add the app to my dock" pins something that is already there
    if _GATE_STRONG.search(t):
        if re.search(r"\b(?:how|why|what|when)\b.*\b(?:install|uninstall)", t, re.I) and not re.match(r"\s*(?:please\s+)?(?:install|uninstall)", t, re.I):
            return False
        obj = re.sub(r"^\s*(?:please\s+)?(?:re|un)?install\s+", "", t, flags=re.I)
        if re.search(NOT_SOFTWARE, obj, re.I) and not (_GATE_NOUN.search(obj) or _KNOWN.search(obj)):
            return False  # "install an alarm for 7am" is not software
        return True
    if re.search(NOT_SOFTWARE, t, re.I) and not _GATE_NOUN.search(t):
        return False
    if re.match(r"\s*(?:please\s+)?(?:remove|delete|get\s+rid\s+of|take\s+off)\b", t, re.I):
        if _FILE_WORDS.search(t) or re.search(NOT_SOFTWARE, t, re.I):
            return False  # "delete the old files", "remove the tab": not an uninstall
        return bool(_GATE_NOUN.search(t) or _KNOWN.search(t))
    m = _SET_UP.search(t)
    if m and not re.search(NOT_SOFTWARE, m.group(1), re.I):
        return bool(_GATE_NOUN.search(t) or _KNOWN.search(t) or re.match(r"\s*(?:please\s+)?set\s?up\s+[\w.+-]+\s*[.!]?$", t, re.I))
    if _GATE_WEAK.search(t) and (_GATE_NOUN.search(t) or _PUT_ON_PC.search(t) or _ADOBE_ASSET.search(t)):
        if re.search(r"\b(?:download|get|grab|fetch)\b", t, re.I) and re.search(
                r"\b(?:my|the)\s+(?:file|photo|picture|report|invoice|statement|attachment|pdf|document|email|video|song)\b", t, re.I) \
                and not _GATE_NOUN.search(t):
            return False
        return True
    if _KNOWN.search(t) and (_PUT_ON_PC.search(t) or re.match(
            r"\s*(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?(?:get|add|grab|download|fetch|put|have)\s+(?:me\s+)?"
            r"(?:the\s+|a\s+|an\s+)?[\w.+-]+(?:\s+[\w.+-]+){0,3}\s*[.!]?$", t, re.I)):
        return True
    if re.match(r"\s*(?:i\s+)?(?:need|want)\s+(?:to\s+(?:use|have)\s+)?(?:the\s+|a\s+)?(?:[\w.+-]+)\s*[.!]?$", t, re.I) and _KNOWN.search(t):
        return True
    return False


_PKG_FOR = re.compile(r"\s*(?:an?\s+|the\s+|some\s+)?(?:npm|pip|pypi|python|node(?:js)?)\s+(?:package|library|module)s?\s+(?:for|to|that)\b", re.I)
_ADOBE_ASSET = re.compile(r"\b(?:premiere|after\s+effects|photoshop|illustrator|lightroom)\b.*\b(?:script|panel|preset|plug-?in|extension|lut)s?\b|"
                          r"\b(?:script|panel|preset|plug-?in|extension)s?\b.*\b(?:for|in)\s+(?:premiere|after\s+effects|photoshop|illustrator)", re.I)

_FILLER = re.compile(
    r"\b(?:please|nimbus|can you|could you|would you|will you|i want you to|i need you to|for me|on my (?:pc|computer|laptop|machine|desktop)|"
    r"i need|i want|i'd like|i would like|get me|give me|find me|install|uninstall|reinstall|set\s?up|setup|download|grab|fetch|"
    r"get rid of|take off|get|add|put|remove|delete|the|an?|some|that|this|my|to|it|and|then|up|running|working|going|ready|usable|please)\b", re.I)
_TYPE_WORDS = re.compile(
    rf"\b(?:{HINT_NOUN})\b|\b(?:for|in|on|to)\s+(?:vs\s?code|vscode|visual studio code|cursor|codium|vscodium|chrome|google chrome|"
    r"firefox|brave|edge|chromium|premiere(?: pro)?|after effects|photoshop|illustrator|adobe)\b", re.I)


def _clean_name(text: str) -> str:
    s = _TYPE_WORDS.sub(" ", text)
    s = _FILLER.sub(" ", s)
    s = re.sub(r"[^\w.+@/#:-]+", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -.")


def parse_rules(text: str) -> Intent:
    """Deterministic parse: what kind, which editor, and the name to search. Good for the common phrasings."""
    raw = (text or "").strip()
    t = normalize(raw)
    low = t.lower()
    it = Intent(raw=raw)
    if _UNDO.match(t):
        it.action = "undo"
        return it
    if _REMOVE.match(t):
        it.action = "remove"
    editor = re.search(r"\b(vs\s?code|vscode|visual studio code|cursor|codium|vscodium)\b", low)
    if editor:
        e = editor.group(1)
        it.editor = "cursor" if e == "cursor" else "codium" if "codium" in e else "code"
    br = re.search(r"\b(chrome|google chrome|brave|edge|chromium|firefox)\b", low)
    if br:
        it.browser = br.group(1).replace("google ", "")
    if re.search(r"github\.com/|\b(?:github|repo|repository)\b", low):
        it.kind_hint = "repo"
    elif re.search(r"\b(premiere|after effects|photoshop|illustrator|adobe|\.zxp|\.ccx)\b", low):
        it.kind_hint = "adobe-ext"
    elif it.editor and re.search(r"\b(?:extension|plug-?in|add-?on)s?\b|\bfor\b|\bin\b", low):
        it.kind_hint = "vscode-ext"
    elif re.search(r"\b(?:fonts?|typefaces?)\b", low):
        it.kind_hint = "font"
    elif re.search(r"\b(?:python|pip|pypi|pipx)\b", low):
        it.kind_hint = "python"
    elif re.search(r"\b(?:npm|node(?:js)?\s+(?:package|module)|javascript\s+(?:package|library)|yarn|pnpm)\b", low):
        it.kind_hint = "node"
    elif re.search(r"\b(?:extension|add-?on)s?\b", low) or re.search(
            r"\b(?:for|in|on|to)\s+(?:google\s+)?(?:chrome|brave|edge|chromium|firefox)\b", low):
        it.kind_hint = "chrome-ext"  # a bare "install firefox" is the app, not an extension
    elif re.search(r"\bplug-?ins?\b", low) and it.browser:
        it.kind_hint = "chrome-ext"
    cap = _CAPABILITY.search(t)
    if cap:
        goal = t[cap.end():].strip(" .!?")
        it.goal = goal
        it.queries = [goal] if goal else []
        guess_from_goal(it, goal or t)
        return it
    name = _clean_name(t)
    if it.kind_hint == "adobe-ext":
        name = re.sub(r"(?<![\w-])(?:premiere(?:\s+pro)?|after\s+effects|photoshop|illustrator|lightroom|adobe|scripts?|panels?)(?![\w-])", " ", name, flags=re.I)
        name = re.sub(r"\s+", " ", name).strip()
    if it.kind_hint == "repo":
        m = re.search(r"github\.com/([\w.-]+/[\w.-]+)", t) or re.search(r"\b([\w.-]+/[\w.-]+)\b", t)
        if m and "/" in m.group(1):
            name = m.group(1).removesuffix(".git")
    if it.kind_hint == "python":
        name = re.sub(r"\b(?:python|pip|pypi|pipx|for)\b", " ", name, flags=re.I)
        name = re.sub(r"\s+", " ", name).strip()
    name = re.sub(r"^(?:for|to|that|which)\s+", "", name).strip()
    it.goal = name
    it.queries = [name] if name else []
    if it.kind_hint in ("python", "node", "") and name and len(name.split()) > 1:
        guess_from_goal(it, name)
    return it


# What to search for when no model is around to name it. Only for "something to do X" style asks;
# a plain product name never goes through this table.
GOAL_GUESS = [
    (r"record(?:ing)?\b.*\bscreen|screen\s*(?:record|cast|capture)", "", ["obs-studio", "simplescreenrecorder", "kooha"]),
    (r"\bscreenshot", "", ["flameshot", "spectacle", "shutter"]),
    (r"video\s+edit|edit\b.*\bvideos?", "", ["kdenlive", "shotcut", "openshot"]),
    (r"\bpdf\b.*\b(?:edit|merge|split)|(?:edit|merge|split)\b.*\bpdf", "", ["pdfarranger", "okular", "xournalpp"]),
    (r"convert\b.*\bvideos?|video\s+convert", "", ["handbrake", "ffmpeg"]),
    (r"download\b.*\b(?:youtube|videos?)|youtube\s+download", "", ["yt-dlp"]),
    (r"\bpassword\s+manage", "", ["bitwarden", "keepassxc"]),
    (r"\btorrent", "", ["qbittorrent"]),
    (r"image\s+edit|edit\b.*\b(?:photos?|images?)|photoshop", "", ["gimp", "krita"]),
    (r"\b(?:play|watch)\b.*\bvideos?|video\s+player|media\s+player", "", ["vlc", "mpv"]),
    (r"\bnote\s*tak|\bnotes\b", "", ["obsidian", "joplin"]),
    (r"\bexcel\b|\bxlsx?\b|spreadsheet", "python", ["openpyxl", "xlsxwriter", "pandas"]),
    (r"\bpdf\b", "python", ["pypdf", "pdfplumber"]),
    (r"\bhttp\b|web\s+requests?", "python", ["requests", "httpx"]),
    (r"date\s+format|format\s+dates?|dates?\b", "node", ["dayjs", "date-fns"]),
]


def guess_from_goal(it: Intent, goal: str) -> None:
    """Fill in queries (and the kind when the ask names a python or node package) from the goal's words."""
    low = goal.lower()
    for rx, kind, qs in GOAL_GUESS:
        if kind and it.kind_hint not in (kind, ""):
            continue
        if kind and not (it.kind_hint == kind or re.search(r"\b(?:python|pip|package|library|module|npm|node)\b", it.raw.lower())):
            continue
        if re.search(rx, low):
            it.queries = qs + [q for q in it.queries if q not in qs]
            if kind and not it.kind_hint:
                it.kind_hint = kind
            return


def _extract_json(text: str) -> dict | None:
    if isinstance(text, dict):
        return text
    s = str(text or "")
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def unwrap(reply) -> dict | None:
    """Brain replies are dicts; the answerer wraps free text in {"answer": "..."}. Return our JSON either way."""
    if isinstance(reply, dict):
        if any(k in reply for k in ("queries", "pick", "kind_hint")):
            return reply
        if "answer" in reply:
            return _extract_json(reply["answer"])
        return None
    return _extract_json(reply)


PROMPT = """You help a desktop assistant install software. The user said: {text!r}.
Machine: {notes}
Reply with ONE JSON object and nothing else:
{{"action": "install|remove|undo",
  "kind_hint": "app|chrome-ext|vscode-ext|font|python|node|repo|adobe-ext",
  "queries": ["up to 4 short names to search package indexes for, best first; real package or product names, no commands"],
  "goal": "what the user wants in a few words",
  "editor": "code|cursor|codium|", "browser": "chrome|brave|edge|firefox|"}}
You never write shell commands. For "something to record my screen" give names like "obs-studio", "simplescreenrecorder".
For "the python package for excel files" give "openpyxl", "xlsxwriter". Use the exact product name for a named thing."""


def resolve_intent(text: str, ask=None, notes: str = "") -> Intent:
    """Rules first; if a model is available, let it name what to search. `ask(prompt)->reply` may raise."""
    base = parse_rules(text)
    if base.action == "undo" or ask is None:
        return base
    needs_model = (not base.queries) or bool(_CAPABILITY.search(text)) or len(base.queries[0].split()) > 3
    if not needs_model:
        return base
    try:
        data = unwrap(ask(PROMPT.format(text=text, notes=notes or "unknown")))
    except Exception:  # noqa: BLE001
        data = None
    if not data:
        return base
    qs = [str(q).strip() for q in (data.get("queries") or []) if str(q).strip()][:4]
    if qs:
        base.queries = qs + [q for q in base.queries if q not in qs]
    if data.get("kind_hint") in ("app", "chrome-ext", "vscode-ext", "font", "python", "node", "repo", "adobe-ext") and not base.kind_hint:
        base.kind_hint = data["kind_hint"]
    if data.get("action") in ("install", "remove") and base.action != "remove":
        base.action = data["action"]
    base.goal = str(data.get("goal") or base.goal)
    base.editor = base.editor or str(data.get("editor") or "")
    base.browser = base.browser or str(data.get("browser") or "")
    return base
