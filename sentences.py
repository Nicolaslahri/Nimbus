"""Custom sentences and quicklinks: your own phrases, answered in milliseconds with no model.

Two things live here, both part of the instant-command matcher (quick.match calls in; nothing here talks to an AI):

* Sentence templates in ``sentences.yaml`` (or ``sentences.md`` with a ```yaml block) in the Nimbus config folder.
  Hassil-style: ``[turn] (on|off) the {room} (light|lamp)``. ``[x]`` is optional, ``(a|b)`` is a choice, ``{room}`` is
  a slot (a list from ``lists:``, or free text when no list has that name, or ``{n:number}``). Each sentence is bound
  to one of: ``shell`` (a command), ``rest`` (a web request), ``skill`` (a Nimbus skill) or ``prompt`` (words handed
  to the AI, the one binding that is not instant).
* Quicklinks: about 30 built-in URL templates with ``{query}`` ("yt lo-fi beats", "gh nimbus", "maps pizza near me"),
  your own under ``quicklinks:`` in the sentences file, and ones added by chat ("add a quicklink for my router at
  192.168.0.1", saved in ``quicklinks.json``, readable only by you).

Slot values from speech are always shell-quoted, so a spoken word can never become a command. Anything that sends
data (a REST call other than GET) or that you mark ``confirm: yes`` asks "say yes" first.

Test a phrase without running it:  python3 nimbusd.py sentences test "turn on the kitchen light"
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

CONFIRM_SECONDS = 30
KINDS = ("shell", "rest", "skill", "prompt")


# ================================================================ a small YAML reader (PyYAML is used when present)

def _strip_comment(s: str) -> str:
    q = ""
    for i, ch in enumerate(s):
        if q:
            if ch == "\\" and q == '"':
                continue
            if ch == q:
                q = ""
        elif ch in "'\"" and (i == 0 or s[i - 1] in " \t[{,:"):
            q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i]
    return s


def _split_top(s: str, sep: str) -> list[str]:
    out, depth, q, cur = [], 0, "", ""
    for i, ch in enumerate(s):
        if q:
            cur += ch
            if ch == q and (q == "'" or s[i - 1] != "\\"):
                q = ""
        elif ch in "'\"":
            q = ch
            cur += ch
        elif ch in "[{":
            depth += 1
            cur += ch
        elif ch in "]}":
            depth -= 1
            cur += ch
        elif ch == sep and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip() or out:
        out.append(cur)
    return out


def _scalar(s: str):
    s = s.strip()
    if not s or s in ("~", "null"):
        return None
    if s[0] == '"' and s[-1] == '"' and len(s) > 1:
        try:
            return json.loads(s)
        except ValueError:
            return s[1:-1]
    if s[0] == "'" and s[-1] == "'" and len(s) > 1:
        return s[1:-1].replace("''", "'")
    if s[0] == "[" and s[-1] == "]":
        return [_scalar(p) for p in _split_top(s[1:-1], ",") if p.strip()]
    if s[0] == "{" and s[-1] == "}":
        d = {}
        for p in _split_top(s[1:-1], ","):
            if p.strip():
                k, _, v = p.partition(":")
                d[str(_scalar(k))] = _scalar(v)
        return d
    low = s.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


_KEY = re.compile(r"""^(?:"([^"]+)"|'([^']+)'|([^\s:'"\[\]{}#,][^:]*?))\s*:(?:\s+(.*))?$""")


def mini_yaml(text: str):
    """The YAML this file needs: nested maps, lists, '- key: value' items, quoted/flow scalars, comments."""
    lines = []
    for raw in text.replace("\t", "    ").splitlines():
        body = _strip_comment(raw).rstrip()
        if body.strip():
            lines.append((len(body) - len(body.lstrip()), body.strip()))

    def block(i: int, indent: int):
        if i >= len(lines):
            return None, i
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            return lst(i, lines[i][0])
        return mp(i, lines[i][0])

    def lst(i: int, indent: int):
        out = []
        while i < len(lines) and lines[i][0] == indent and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
            rest = lines[i][1][1:].strip()
            if not rest:
                v, i = block(i + 1, indent + 1) if i + 1 < len(lines) and lines[i + 1][0] > indent else (None, i + 1)
                out.append(v)
            elif _KEY.match(rest) and rest[0] not in "\"'[{" or (rest[0] in "\"'" and _KEY.match(rest)):
                lines[i] = (indent + 2, rest)
                v, i = mp(i, indent + 2)
                out.append(v)
            else:
                out.append(_scalar(rest))
                i += 1
        return out, i

    def mp(i: int, indent: int):
        out = {}
        while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("- "):
            m = _KEY.match(lines[i][1])
            if not m:
                raise ValueError(f"cannot read line: {lines[i][1]}")
            key = next(g for g in m.groups()[:3] if g is not None).strip()
            val = m.group(4)
            if val is None or not val.strip():
                nxt = lines[i + 1] if i + 1 < len(lines) else None
                if nxt and (nxt[0] > indent or (nxt[0] == indent and nxt[1].startswith("- "))):
                    out[key], i = block(i + 1, nxt[0])
                else:
                    out[key], i = None, i + 1
            else:
                out[key] = _scalar(val)
                i += 1
        return out, i

    if not lines:
        return {}
    value, end = block(0, lines[0][0])
    if end < len(lines):
        raise ValueError(f"cannot read line: {lines[end][1]}")
    return value


def load_yaml(text: str):
    try:
        import yaml  # type: ignore
        return yaml.safe_load(text) or {}
    except ImportError:
        return mini_yaml(text)


# ================================================================ templates

class TemplateError(ValueError):
    pass


class _Compiler:
    """[optional] (a|b) {slot} {slot:number} to a regular expression, spaces between words kept flexible."""

    def __init__(self, lists: dict[str, dict[str, str]]) -> None:
        self.lists = lists
        self.literal = 0
        self.free = 0
        self.slots: list[str] = []

    def alts(self, s: str, i: int, close: str) -> tuple[str, int]:
        parts = []
        while True:
            seq, i = self.seq(s, i)
            parts.append(seq)
            if i < len(s) and s[i] == "|":
                i += 1
                continue
            break
        if close:
            if i >= len(s) or s[i] != close:
                raise TemplateError(f"missing {close!r}")
        elif i < len(s):
            raise TemplateError(f"unexpected {s[i]!r}")
        return (parts[0] if len(parts) == 1 else "(?:" + "|".join(parts) + ")"), i

    def seq(self, s: str, i: int) -> tuple[str, int]:
        units: list[tuple[str, str | None]] = []  # (regex, inner regex when the unit is just [optional])
        cur, cur_opt, nfrag = "", "", 0
        while i < len(s) and s[i] not in "|)]":
            ch = s[i]
            if ch.isspace():
                if nfrag:
                    units.append((cur, cur_opt if nfrag == 1 else None))
                    cur, cur_opt, nfrag = "", "", 0
                i += 1
            elif ch == "(":
                inner, i = self.alts(s, i + 1, ")")
                cur += inner if inner.startswith("(?:") else "(?:" + inner + ")"
                nfrag += 1
                i += 1
            elif ch == "[":
                inner, i = self.alts(s, i + 1, "]")
                cur += "(?:" + inner + ")?"
                cur_opt = inner
                nfrag += 1
                i += 1
            elif ch == "{":
                j = s.find("}", i)
                if j < 0:
                    raise TemplateError("missing '}'")
                cur += self.slot(s[i + 1:j])
                nfrag += 1
                i = j + 1
            else:
                cur += re.escape(ch)
                self.literal += 1
                nfrag += 1
                i += 1
        if nfrag:
            units.append((cur, cur_opt if nfrag == 1 else None))
        out, started = "", False
        for rx, inner in units:
            if inner:
                out += (r"(?:\s+" + inner + ")?") if started else ("(?:" + inner + r"\s+)?")
            else:
                out += rx if not started else r"\s+" + rx
                started = True
        return out, i

    def slot(self, spec: str) -> str:
        name, _, kind = spec.partition(":")
        name, kind = name.strip(), kind.strip()
        if not re.fullmatch(r"[A-Za-z_]\w*", name):
            raise TemplateError(f"bad slot name {{{spec}}}")
        if name in self.slots:
            raise TemplateError(f"slot {{{name}}} used twice")
        self.slots.append(name)
        if kind == "number":
            return rf"(?P<{name}>-?\d+(?:[.,]\d+)?)"
        if name in self.lists:
            words = sorted(self.lists[name], key=len, reverse=True)
            if not words:
                raise TemplateError(f"list {name} is empty")
            return rf"(?P<{name}>" + "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in words) + ")"
        self.free += 1
        return rf"(?P<{name}>.+?)"


def compile_template(template: str, lists: dict[str, dict[str, str]] | None = None):
    """-> (compiled regex, rank key, slot names). Raises TemplateError."""
    c = _Compiler(lists or {})
    rx, _ = c.alts(template.strip(), 0, "")
    if c.literal == 0:
        raise TemplateError("needs at least one fixed word")
    try:
        pat = re.compile("^" + rx + "$", re.I)
    except re.error as e:
        raise TemplateError(str(e)) from None
    return pat, (c.free, -c.literal), c.slots


def _norm_lists(raw) -> dict[str, dict[str, str]]:
    """lists: {room: [kitchen, 'lounge -> living room']} to {room: {spoken: value}} (spoken is lower-case)."""
    out: dict[str, dict[str, str]] = {}
    for name, items in (raw or {}).items():
        d: dict[str, str] = {}
        for it in items if isinstance(items, list) else [items]:
            spoken, arrow, value = str(it).partition("->")
            spoken = re.sub(r"\s+", " ", spoken.strip().lower())
            if spoken:
                d[spoken] = value.strip() if arrow else spoken
        out[str(name)] = d
    return out


# ================================================================ quicklinks

DEFAULT_LINKS: dict[str, dict] = {
    "yt": {"url": "https://www.youtube.com/results?search_query={query}", "alias": ["youtube"]},
    "gh": {"url": "https://github.com/search?q={query}", "alias": ["github"]},
    "maps": {"url": "https://www.google.com/maps/search/{query}", "alias": ["google maps"]},
    "imdb": {"url": "https://www.imdb.com/find/?q={query}"},
    "g": {"url": "https://www.google.com/search?q={query}", "alias": ["google"]},
    "ddg": {"url": "https://duckduckgo.com/?q={query}", "alias": ["duckduckgo"]},
    "wiki": {"url": "https://en.wikipedia.org/w/index.php?search={query}", "alias": ["wikipedia"]},
    "reddit": {"url": "https://www.reddit.com/search/?q={query}"},
    "amazon": {"url": "https://www.amazon.com/s?k={query}"},
    "ebay": {"url": "https://www.ebay.com/sch/i.html?_nkw={query}"},
    "flipkart": {"url": "https://www.flipkart.com/search?q={query}"},
    "stackoverflow": {"url": "https://stackoverflow.com/search?q={query}", "alias": ["stack overflow"]},
    "mdn": {"url": "https://developer.mozilla.org/en-US/search?q={query}"},
    "npm": {"url": "https://www.npmjs.com/search?q={query}"},
    "pypi": {"url": "https://pypi.org/search/?q={query}"},
    "crates": {"url": "https://crates.io/search?q={query}", "alias": ["crates.io"]},
    "dockerhub": {"url": "https://hub.docker.com/search?q={query}", "alias": ["docker hub"]},
    "arch": {"url": "https://wiki.archlinux.org/index.php?search={query}", "alias": ["arch wiki"]},
    "aur": {"url": "https://aur.archlinux.org/packages?K={query}"},
    "hn": {"url": "https://hn.algolia.com/?q={query}", "alias": ["hacker news"]},
    "translate": {"url": "https://translate.google.com/?sl=auto&tl=en&text={query}&op=translate"},
    "spotify": {"url": "https://open.spotify.com/search/{query}"},
    "soundcloud": {"url": "https://soundcloud.com/search?q={query}"},
    "twitter": {"url": "https://x.com/search?q={query}", "alias": ["x"]},
    "linkedin": {"url": "https://www.linkedin.com/search/results/all/?keywords={query}"},
    "letterboxd": {"url": "https://letterboxd.com/search/{query}/"},
    "wolfram": {"url": "https://www.wolframalpha.com/input?i={query}", "alias": ["wolfram alpha"]},
    "unsplash": {"url": "https://unsplash.com/s/photos/{query}"},
    "pinterest": {"url": "https://www.pinterest.com/search/pins/?q={query}"},
    "images": {"url": "https://www.google.com/search?tbm=isch&q={query}", "alias": ["google images"]},
    "gmail": {"url": "https://mail.google.com/mail/u/0/#search/{query}"},
    "drive": {"url": "https://drive.google.com/drive/search?q={query}", "alias": ["google drive"]},
    "calendar": {"url": "https://calendar.google.com/calendar/u/0/r/search?q={query}", "alias": ["google calendar"]},
}


def normalize_url(raw: str) -> str:
    """'192.168.0.1' -> http://192.168.0.1 ; 'example.com/x' -> https://example.com/x. Raises ValueError."""
    u = re.sub(r"\s+dot\s+", ".", raw.strip().strip("<>\"'").rstrip(".,;"), flags=re.I)
    u = re.sub(r"\s+colon\s+", ":", u, flags=re.I)
    if "://" not in u:
        host = re.split(r"[/?#]", u, 1)[0].split("@")[-1]
        bare = host.rsplit(":", 1)[0] if re.search(r":\d+$", host) else host
        local = (re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", bare) or bare in ("localhost",) or "." not in bare
                 or bare.endswith((".local", ".lan", ".home", ".internal")))
        u = ("http://" if local else "https://") + u
    p = urllib.parse.urlsplit(u)
    try:
        p.port  # noqa: B018  (raises on junk like "javascript:alert(1)")
        ok = p.scheme in ("http", "https") and p.hostname and re.fullmatch(r"[\w.\-\[\]:]+", p.hostname)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"'{raw}' does not look like a web address")
    return u


def _link_name(raw: str) -> str:
    n = re.sub(r"^(?:my|the|a)\s+", "", raw.strip().lower())
    n = re.sub(r"\s+", " ", n).strip(" .,'\"")
    if not re.fullmatch(r"[a-z0-9][a-z0-9 ._-]{0,39}", n):
        raise ValueError(f"'{raw}' is not a name I can use for a quicklink")
    return n


def _origin(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}/"


def fill_url(url: str, query: str) -> str:
    return url.replace("{query}", urllib.parse.quote_plus(query.strip())).replace("{query_raw}", urllib.parse.quote(query.strip()))


# ================================================================ loading (cached by file time)

class Book:
    """Everything loaded: compiled sentences, links, errors."""

    def __init__(self) -> None:
        self.sentences: list[dict] = []
        self.links: dict[str, dict] = {}
        self.errors: list[str] = []
        self.lists: dict[str, dict[str, str]] = {}
        self.link_rx: dict[str, re.Pattern] = {}
        self.names: dict[str, str] = {}  # spoken name or alias -> link key


def _files() -> list[str]:
    return [os.path.join(CONFIG_DIR, n) for n in ("sentences.yaml", "sentences.yml", "sentences.md", "quicklinks.json")]


def _signature() -> tuple:
    sig = []
    for p in _files():
        try:
            st = os.stat(p)
            sig.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    return (CONFIG_DIR, tuple(sig))


def _read_yaml_file(path: str):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if path.endswith(".md"):
        blocks = re.findall(r"```ya?ml\s*\n(.*?)```", text, re.S)
        text = "\n".join(blocks)
    return load_yaml(text)


def _build() -> Book:
    b = Book()
    doc: dict = {}
    for p in _files()[:3]:
        if os.path.exists(p):
            try:
                d = _read_yaml_file(p)
                if isinstance(d, dict):
                    for k, v in d.items():
                        if isinstance(v, dict) and isinstance(doc.get(k), dict):
                            doc[k].update(v)
                        elif isinstance(v, list) and isinstance(doc.get(k), list):
                            doc[k] += v
                        else:
                            doc[k] = v
                else:
                    b.errors.append(f"{os.path.basename(p)}: expected a map at the top")
            except (OSError, ValueError) as e:
                b.errors.append(f"{os.path.basename(p)}: {e}")
    b.lists = _norm_lists(doc.get("lists"))
    for n, entry in enumerate(doc.get("sentences") or doc.get("phrases") or [], 1):
        try:
            b.sentences.append(_make_sentence(entry, b.lists))
        except (TemplateError, ValueError) as e:
            b.errors.append(f"sentence {n}: {e}")
    b.sentences.sort(key=lambda s: s["rank"])  # fewest free slots, then most fixed words; stable
    links = {k: dict(v) for k, v in DEFAULT_LINKS.items()}
    for k, v in (doc.get("quicklinks") or {}).items():
        if isinstance(v, str):
            v = {"url": v}
        if isinstance(v, dict) and v.get("url"):
            links[str(k).lower()] = {"url": str(v["url"]), "alias": list(v.get("alias") or v.get("aliases") or [])}
        else:
            b.errors.append(f"quicklink {k}: needs a url")
    try:
        with open(os.path.join(CONFIG_DIR, "quicklinks.json"), encoding="utf-8") as f:
            saved = json.load(f)
        for k in saved.get("removed", []):
            links.pop(k, None)
        for k, v in (saved.get("links") or {}).items():
            links[k] = {"url": v["url"], "alias": v.get("alias", [])}
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        b.errors.append(f"quicklinks.json: {e}")
    b.links = links
    _build_link_rx(b)
    return b


def _make_sentence(entry, lists) -> dict:
    if not isinstance(entry, dict):
        raise ValueError("each sentence must be a map with 'say' and a binding")
    says = entry.get("say") or entry.get("phrase") or entry.get("sentence")
    says = [says] if isinstance(says, str) else list(says or [])
    kinds = [k for k in KINDS if entry.get(k) not in (None, "")]
    if not says:
        raise ValueError("missing 'say'")
    if len(kinds) != 1:
        raise ValueError(f"{says[0]!r}: give exactly one of {', '.join(KINDS)}")
    kind = kinds[0]
    pats = []
    for s in says:
        try:
            pats.append(compile_template(str(s), lists))
        except TemplateError as e:
            raise TemplateError(f"{s!r}: {e}") from None
    bind = entry[kind]
    if kind == "rest":
        bind = {"url": bind} if isinstance(bind, str) else dict(bind or {})
        bind["method"] = str(bind.get("method", "GET")).upper()
        if not re.match(r"^https?://", str(bind.get("url", "")), re.I):
            raise ValueError(f"{says[0]!r}: rest needs an http(s) url")
    confirm = entry.get("confirm")
    if confirm is None:
        confirm = kind == "rest" and bind["method"] != "GET"
    return {"say": says[0], "kind": kind, "bind": bind, "reply": entry.get("reply"), "confirm": bool(confirm),
            "wait": bool(entry.get("wait")), "pats": pats, "rank": min(p[1] for p in pats)}


# Built-in quicklink names that are everyday English words: "drive mode plus quick shell GUI" or "images of the sea" is a
# sentence, not a search. Without a verb ("search drive for x", "open drive") they are not matched.
PLAIN_WORD_LINKS = frozenset({"drive", "images", "calendar", "translate", "arch", "crates"})
BARE_LINK_MAX_WORDS = 6   # "yt lo-fi beats": a short query; a long sentence starting with a name is not a search


def _build_link_rx(b: Book) -> None:
    names: dict[str, str] = {}
    for key, v in b.links.items():
        names[key] = key
        for a in v.get("alias", []):
            names[str(a).lower()] = key
    b.names = names

    def alt(keys):
        return "|".join(re.escape(n).replace(r"\ ", r"\s+") for n in sorted(keys, key=len, reverse=True))
    qkeys = {n for n, k in names.items() if "{query" in b.links[k]["url"]}
    short = {n for n in qkeys if n == names[n] and not (n in PLAIN_WORD_LINKS and b.links[n] == DEFAULT_LINKS.get(n))}
    if short:
        b.link_rx["bare"] = re.compile(rf"^(?P<k>{alt(short)})\s+(?:for\s+)?(?P<q>.+)$", re.I)
    if qkeys:
        b.link_rx["search"] = re.compile(
            rf"^(?:search|find|look\s+up|look\s+for)\s+(?:on\s+)?(?P<k>{alt(qkeys)})\s+for\s+(?P<q>.+)$", re.I)
        b.link_rx["on"] = re.compile(
            rf"^(?:search|find|look\s+up|look\s+for)\s+(?P<q>.+?)\s+(?:on|in)\s+(?P<k>{alt(qkeys)})$", re.I)
    b.link_rx["open"] = re.compile(
        rf"^(?:open|go\s+to|launch|take\s+me\s+to)\s+(?:my\s+|the\s+)?(?P<k>{alt(names)})$", re.I)


_cache: dict = {"sig": None, "book": None}


def book() -> Book:
    sig = _signature()
    if _cache["sig"] != sig or _cache["book"] is None:
        _cache["book"], _cache["sig"] = _build(), sig
    return _cache["book"]


# ================================================================ matching

def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?,").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
    return re.sub(r"\s+please$", "", t, flags=re.I)


def _values(m: re.Match, lists: dict[str, dict[str, str]]) -> dict[str, str]:
    out = {}
    for k, v in m.groupdict().items():
        if v is None:
            continue
        v = re.sub(r"\s+", " ", v.strip())
        out[k] = lists[k].get(v.lower(), v) if k in lists else v
    return out


def find_sentence(text: str, b: Book | None = None):
    """-> (sentence, slot values) or None."""
    b = b or book()
    t = _clean(text)
    for s in b.sentences:
        for pat, _, _ in s["pats"]:
            m = pat.match(t)
            if m:
                return s, _values(m, b.lists)
    return None


def find_link(text: str, b: Book | None = None):
    """-> (key, url, query) or None."""
    b = b or book()
    t = _clean(text)
    for which in ("bare", "search", "on", "open"):
        rx = b.link_rx.get(which)
        m = rx.match(t) if rx else None
        if not m:
            continue
        key = b.names[re.sub(r"\s+", " ", m.group("k").lower())]
        url = b.links[key]["url"]
        if which == "open":
            return key, (_origin(url) if "{query" in url else url), ""
        q = m.group("q").strip()
        if which == "bare" and len(q.split()) > BARE_LINK_MAX_WORDS:
            continue
        if q:
            return key, fill_url(url, q), q
    return None


def sub(template: str, slots: dict[str, str], quote=lambda v: v) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: quote(slots.get(m.group(1), "")), template)


def shell_quote(v: str) -> str:
    if WIN:
        return '"' + re.sub(r'[&|<>^%"]', "", v) + '"'
    return shlex.quote(v)


def _args_for(s: dict, slots: dict[str, str]) -> dict:
    reply = sub(str(s["reply"]), slots) if s.get("reply") else ""
    a = {"do": "custom", "kind": s["kind"], "name": s["say"], "reply": reply, "confirm": s["confirm"],
         "wait": s["wait"], "slots": slots}
    b = s["bind"]
    if s["kind"] == "shell":
        a["cmd"] = sub(str(b), slots, shell_quote)
    elif s["kind"] == "rest":
        a["method"] = b["method"]
        a["url"] = sub(b["url"], slots, urllib.parse.quote_plus)
        a["headers"] = {str(k): sub(str(v), slots) for k, v in (b.get("headers") or {}).items()}
        body = b.get("body")
        if isinstance(body, (dict, list)):
            a["body"] = json.dumps(_sub_tree(body, slots))
        elif body is not None:
            esc = (lambda v: json.dumps(v)[1:-1]) if str(body).lstrip()[:1] in "{[" else (lambda v: v)
            a["body"] = sub(str(body), slots, esc)
    elif s["kind"] == "skill":
        a["prompt"] = f"Use the {b} skill. " + (", ".join(f"{k}: {v}" for k, v in slots.items()) if slots else "")
    else:
        a["prompt"] = sub(str(b), slots)
    return a


def _sub_tree(x, slots):
    if isinstance(x, str):
        return sub(x, slots)
    if isinstance(x, list):
        return [_sub_tree(i, slots) for i in x]
    if isinstance(x, dict):
        return {k: _sub_tree(v, slots) for k, v in x.items()}
    return x


def match(text: str):
    """The hook quick.match calls first: your own sentences (not the prompt ones, they need the AI). (label, args)."""
    b = book()
    pend = _pending_answer(_clean(text))
    if pend:
        return pend
    hit = find_sentence(text, b) if b.sentences else None
    if hit and hit[0]["kind"] not in ("prompt", "skill"):
        return hit[0]["say"][:40], _args_for(*hit)
    ml = _manage_links(_clean(text))
    return ml


def match_links(text: str):
    """The hook quick.match calls after its own rules: quicklinks."""
    hit = find_link(text)
    if hit:
        key, url, q = hit
        return "Quicklink", {"do": "custom", "kind": "link", "name": key, "url": url, "query": q}
    return None


def rewrite(text: str) -> str:
    """A prompt/skill sentence turns into the words for the AI; anything else is returned unchanged."""
    try:
        b = book()
        hit = find_sentence(text, b) if b.sentences else None
    except Exception:  # noqa: BLE001  (a broken file must never break a task)
        return text
    if hit and hit[0]["kind"] in ("prompt", "skill"):
        return _args_for(*hit)["prompt"].strip()
    return text


# ---------------------------------------------------------------- chat: add / remove / list quicklinks

_ADD = re.compile(r"^(?:add|create|make|save|set\s+up)\s+(?:a\s+|new\s+|another\s+)*quick\s?link\s+"
                  r"(?:for|called|named|to)\s+(?P<name>.+?)\s+(?:at|to|as|=|pointing\s+to|which\s+is)\s+(?P<url>\S+(?:\s+(?:dot|colon)\s+\S+)*)$", re.I)
_DEL = re.compile(r"^(?:remove|delete|forget|drop)\s+(?:the\s+|my\s+)?(?:quick\s?link\s+(?:for\s+|called\s+|named\s+)?(?P<a>.+)|(?P<b>.+?)\s+quick\s?link)$", re.I)
_LIST = re.compile(r"^(?:list|show|what(?:'s|\s+are)?|which)\s+(?:me\s+)?(?:all\s+)?(?:my\s+|the\s+)?quick\s?links?(?:\s+do\s+i\s+have)?$", re.I)


def _manage_links(t: str):
    m = _ADD.match(t)
    if m:
        return "New quicklink", {"do": "custom", "kind": "add_link", "name": m.group("name"), "url": m.group("url")}
    m = _DEL.match(t)
    if m:
        return "Remove quicklink", {"do": "custom", "kind": "del_link", "name": m.group("a") or m.group("b")}
    if _LIST.match(t):
        return "Quicklinks", {"do": "custom", "kind": "list_links"}
    return None


def _write_links(mutate) -> None:
    path = os.path.join(CONFIG_DIR, "quicklinks.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("links", {})
    data.setdefault("removed", [])
    mutate(data)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    _cache["sig"] = None


def add_link(name: str, url: str) -> str:
    key, full = _link_name(name), normalize_url(url)

    def mutate(d):
        d["links"][key] = {"url": full}
        if key in d["removed"]:
            d["removed"].remove(key)
    _write_links(mutate)
    return key


def del_link(name: str) -> str:
    b = book()
    key = b.names.get(_link_name(name))
    if not key:
        raise ValueError(f"I have no quicklink called {name}")

    def mutate(d):
        d["links"].pop(key, None)
        if key in DEFAULT_LINKS and key not in d["removed"]:
            d["removed"].append(key)
    _write_links(mutate)
    return key


# ================================================================ doing it

_PENDING: dict = {"a": None, "until": 0.0}
_YES = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok(?:ay)?|do it|go ahead|confirm(?:ed)?|run it)$", re.I)
_NO = re.compile(r"^(?:no|nope|cancel|stop|never\s*mind|don'?t)$", re.I)


def _pending_answer(t: str):
    if _PENDING["a"] and time.time() < _PENDING["until"]:
        if _YES.match(t):
            return "Confirmed", {"do": "custom", "kind": "confirmed"}
        if _NO.match(t):
            return "Cancelled", {"do": "custom", "kind": "declined"}
    return None


def open_url(url: str) -> None:
    if not re.match(r"^https?://", url, re.I):
        raise ValueError("only web addresses can be opened")
    if WIN:
        os.startfile(url)  # type: ignore[attr-defined]  # noqa: S606
    elif MAC:
        subprocess.Popen(["open", url], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", url], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def spawn(cmd: str, wait: bool = False) -> str:
    """Run a shell line. Not waited for by default (apps and long jobs), or waited up to 15 s for its first line."""
    if wait:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15, encoding="utf-8")
        out = (r.stdout or r.stderr or "").strip().splitlines()
        if r.returncode:
            raise RuntimeError((out[0] if out else f"it exited with {r.returncode}")[:200])
        return out[0][:200] if out else ""
    kw: dict = {}
    if WIN:
        kw["creationflags"] = 0x08000000 | 0x00000008  # no window, detached
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    return ""


def _env(s: str) -> str:
    """{env:NAME} -> the environment variable, so tokens stay out of the sentences file."""
    return re.sub(r"\{env:(\w+)\}", lambda m: os.environ.get(m.group(1), ""), s)


def http_call(method: str, url: str, headers: dict, body: str | None) -> tuple[int, str]:
    req = urllib.request.Request(_env(url), data=_env(body).encode() if body is not None else None, method=method,
                                headers={"User-Agent": "Nimbus desktop assistant", **{k: _env(v) for k, v in headers.items()}})
    if body is not None and not any(k.lower() == "content-type" for k in req.headers):
        req.add_header("Content-Type", "application/json" if body.lstrip()[:1] in "{[" else "text/plain")
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            return r.status, r.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""


def _summary(a: dict) -> str:
    if a["kind"] == "rest":
        return f"{a['method']} {urllib.parse.urlsplit(a['url']).netloc}"
    return a.get("cmd", a.get("name", ""))[:80]


def perform(a: dict, emit=None) -> dict:
    """Do a custom action; returns {"say", "card"?} for quick.run."""
    kind = a["kind"]
    if kind == "link":
        open_url(a["url"])
        label = f"{a['name']}: {a['query']}" if a.get("query") else a["name"]
        return {"say": f"Opening {label}", "card": {"type": "info", "icon": "link", "title": a["name"],
                                                      "text": a["query"] or urllib.parse.urlsplit(a["url"]).netloc}}
    if kind == "add_link":
        key = add_link(a["name"], a["url"])
        return {"say": f"Saved quicklink {key}. Say open {key}.",
                "card": {"type": "info", "icon": "add_link", "title": f"Quicklink: {key}", "text": book().links[key]["url"]}}
    if kind == "list_links":
        links = sorted(book().links)
        return {"say": f"You have {len(links)} quicklinks", "card": {"type": "info", "icon": "link", "title": "Quicklinks",
                                                                   "text": ", ".join(links)}}
    if kind == "del_link":
        key = book().names.get(_link_name(a["name"]))
        if not key:
            raise ValueError(f"I have no quicklink called {a['name']}")
        return _ask({"do": "custom", "kind": "do_del_link", "name": key}, f"Remove the {key} quicklink?")
    if kind == "do_del_link":
        del_link(a["name"])
        return {"say": f"Removed quicklink {a['name']}"}
    if kind == "confirmed":
        pend, _PENDING["a"] = _PENDING["a"], None
        return perform(pend, emit) if pend else {"say": "Nothing to confirm"}
    if kind == "declined":
        _PENDING["a"] = None
        return {"say": "Okay, cancelled"}
    if a.get("confirm") and not a.get("_ok"):
        return _ask(dict(a, _ok=True), f"Run {a['name']}? ({_summary(a)})")
    if kind == "shell":
        out = spawn(a["cmd"], a.get("wait", False))
        return {"say": a.get("reply") or out or "Done"}
    if kind == "rest":
        code, text = http_call(a["method"], a["url"], a.get("headers", {}), a.get("body"))
        if code >= 400:
            raise RuntimeError(f"{urllib.parse.urlsplit(a['url']).netloc} answered {code}")
        return {"say": a.get("reply") or f"Done ({code})"}
    raise ValueError(f"unknown custom action {kind}")


def _ask(a: dict, question: str) -> dict:
    _PENDING["a"], _PENDING["until"] = a, time.time() + CONFIRM_SECONDS
    return {"say": question + " Say yes or no.",
            "card": {"type": "info", "icon": "help", "title": question, "text": "Say yes or no"}}


# ================================================================ command line

def explain(text: str) -> dict:
    """What would happen for this phrase, without doing it."""
    b = book()
    t = _clean(text)
    hit = find_sentence(text, b) if b.sentences else None
    if hit:
        s, slots = hit
        a = _args_for(s, slots)
        what = a.get("cmd") or (f"{a['method']} {urllib.parse.urlsplit(a['url']).netloc}" if s["kind"] == "rest" else a.get("prompt", ""))
        return {"match": "sentence", "template": s["say"], "kind": s["kind"], "slots": slots, "does": what,
                "instant": s["kind"] in ("shell", "rest"), "confirm": s["confirm"]}
    ml = _manage_links(t)
    if ml:
        return {"match": "quicklink-management", "kind": ml[1]["kind"], "name": ml[1].get("name"), "instant": True}
    link = find_link(text, b)
    if link:
        return {"match": "quicklink", "key": link[0], "url": link[1], "query": link[2], "instant": True}
    return {"match": None}


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "help"
    b = book()
    if cmd == "test" and len(argv) > 1:
        text = " ".join(argv[1:])
        r = explain(text)
        if r["match"] is None:
            try:
                import quick
                q = quick.match(text)
            except Exception:  # noqa: BLE001
                q = None
            print("no custom match" + (f"; built-in instant command: {q[0]} {q[1]}" if q else "; goes to the AI"))
        else:
            print(json.dumps(r, indent=2, ensure_ascii=False))
        for e in b.errors:
            print("warning:", e, file=sys.stderr)
        return 0
    if cmd == "list":
        for s in b.sentences:
            print(f"{s['kind']:7} {s['say']}")
        for k in sorted(b.links):
            print(f"link    {k}  {b.links[k]['url']}")
        return 0
    if cmd == "check":
        for e in b.errors:
            print("error:", e)
        print(f"{len(b.sentences)} sentences, {len(b.links)} quicklinks, {len(b.errors)} problems")
        return 1 if b.errors else 0
    print("usage: nimbus sentences test \"phrase\" | list | check\nfiles: " + os.path.join(CONFIG_DIR, "sentences.yaml"))
    return 0 if cmd == "help" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
