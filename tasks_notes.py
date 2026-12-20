"""Tasks and notes in Todoist, Notion and Obsidian: add a task or note, list today, complete a task, search notes.

Credentials: Todoist and Notion use a token the user makes in the service's settings. Tokens live in their own files in the
Nimbus config dir (Linux/macOS: ~/.config/nimbus, Windows: %APPDATA%\\nimbus), mode 600, never in config.json and never
printed. Save one with:  python3 tasks_notes.py set-token todoist   (the token is typed hidden, or piped on stdin).
Obsidian needs no token: it works on the vault's markdown files (found automatically, or "obsidian_vault" in config).

config.json, all optional:  "tasks": {"default": "todoist", "obsidian_vault": "~/Notes", "notion_database": "<id>",
"notion_notes_page": "<page id>", "notion_date_property": "Date", "notion_done_property": "Done"}

Nothing here deletes anything. Completing a task only ticks it. The network and the clock go through _request and _now so
tests never touch either.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)

PROVIDERS = ("todoist", "notion", "obsidian")
UA = "Nimbus desktop assistant"


class NotSetUp(Exception):
    """args[0] is the provider (a key of SETUP) that still needs its one-time setup."""


class TaskError(Exception):
    """A service answered with an error; the message is safe to say out loud (never holds a token)."""


# ================================================================ OS adapters

def config_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "nimbus")


def obsidian_registry_paths() -> list[str]:
    """Where Obsidian lists the vaults it knows about, per OS."""
    if sys.platform.startswith("win"):
        return [os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "obsidian", "obsidian.json")]
    if sys.platform == "darwin":
        return [os.path.expanduser("~/Library/Application Support/obsidian/obsidian.json")]
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return [os.path.join(home, "obsidian", "obsidian.json"),
            os.path.expanduser("~/.var/app/md.obsidian.Obsidian/config/obsidian/obsidian.json")]


def _private_write(path: str, text: str) -> None:
    """Write a secret so only this user can read it: created 600 up front (no window where it is wider)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if not sys.platform.startswith("win"):  # Windows keeps it in the user's own profile; chmod means little there
        os.fchmod(fd, 0o600)  # before any secret is written, also if the file already existed with wider rights
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def token_path(provider: str) -> str:
    return os.path.join(config_dir(), f"{provider}-token")


def save_token(provider: str, token: str) -> str:
    if provider not in ("todoist", "notion"):
        raise ValueError(f"{provider} has no token")
    token = token.strip()
    if not token or re.search(r"\s", token):
        raise ValueError("that does not look like a token")
    _private_write(token_path(provider), token + "\n")
    return token_path(provider)


def load_token(provider: str) -> str:
    env = os.environ.get(f"NIMBUS_{provider.upper()}_TOKEN", "").strip()
    if env:
        return env
    try:
        with open(token_path(provider), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def config() -> dict:
    try:
        with open(os.path.join(config_dir(), "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return {}
    t = cfg.get("tasks")
    return t if isinstance(t, dict) else {}


# ================================================================ plumbing

def _now() -> dt.datetime:
    return dt.datetime.now()


def _request(method: str, url: str, headers: dict, body: dict | None = None, timeout: int = 12):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": UA, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TaskError("The token was refused. Make a new one and save it again.") from None
        raise TaskError(f"The service said {e.code}") from None
    except (urllib.error.URLError, OSError):
        raise TaskError("Could not reach the service") from None
    return json.loads(raw) if raw.strip() else {}


def _results(d) -> list:
    return d if isinstance(d, list) else (d.get("results") or [])


def _pick(items: list[dict], text: str, key: str = "title") -> tuple[dict | None, list[dict]]:
    """The one item the user means by text: (match, []) or (None, several candidates) or (None, [])."""
    q = text.lower().strip()
    if not q:
        return None, []
    exact = [i for i in items if i[key].lower().strip() == q]
    if len(exact) == 1:
        return exact[0], []
    sub = [i for i in items if q in i[key].lower()]
    if len(sub) == 1:
        return sub[0], []
    if sub or len(exact) > 1:
        return None, (exact or sub)
    words = set(re.findall(r"\w+", q))
    cand = [i for i in items if words and words <= set(re.findall(r"\w+", i[key].lower()))]
    if len(cand) == 1:
        return cand[0], []
    if cand:
        return None, cand
    close = difflib.get_close_matches(q, [i[key].lower() for i in items], n=1, cutoff=0.8)
    if close:
        return next(i for i in items if i[key].lower() == close[0]), []
    return None, []


# ================================================================ Todoist

class Todoist:
    name = "Todoist"
    base = "https://api.todoist.com/api/v1"

    def _h(self) -> dict:
        tok = load_token("todoist")
        if not tok:
            raise NotSetUp("todoist")
        return {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}

    def add_task(self, text: str, due: str = "") -> str:
        # Quick Add understands "tomorrow 5pm", "#Project", "p1" itself, like the Todoist app's own box
        d = _request("POST", self.base + "/tasks/quick", self._h(), {"text": f"{text} {due}".strip()})
        return d.get("content") or text

    add_note = add_task  # Todoist has no notes; a note becomes a task

    def _open(self, query: str) -> list[dict]:
        d = _request("GET", self.base + "/tasks/filter?" + urllib.parse.urlencode({"query": query}), self._h())
        return [{"id": t["id"], "title": t.get("content", ""), "due": ((t.get("due") or {}).get("date") or "")[:10]}
                for t in _results(d)]

    def list_today(self) -> list[dict]:
        return self._open("today | overdue")

    def complete(self, text: str) -> tuple[str | None, list[dict]]:
        item, many = _pick(self._open("today | overdue"), text)
        if not item:
            item, many = _pick(self._open("all"), text)
        if not item:
            return None, many
        _request("POST", f"{self.base}/tasks/{urllib.parse.quote(str(item['id']))}/close", self._h(), {})
        return item["title"], []

    def search(self, q: str) -> list[dict]:
        return [{"title": t["title"], "snippet": t["due"], "where": "Todoist"}
                for t in self._open("search: " + q.replace('"', ""))][:8]


# ================================================================ Notion

NOTION_DONE = {"done", "complete", "completed", "finished", "closed"}


class Notion:
    name = "Notion"
    base = "https://api.notion.com/v1"

    def _h(self) -> dict:
        tok = load_token("notion")
        if not tok:
            raise NotSetUp("notion")
        return {"Authorization": f"Bearer {tok}", "Notion-Version": "2022-06-28", "Content-Type": "application/json"}

    def _db(self) -> str:
        db = str(config().get("notion_database") or "").strip()
        if not db:
            raise NotSetUp("notion")
        return db

    def _schema(self) -> dict:
        db = self._db()
        d = _request("GET", f"{self.base}/databases/{db}", self._h())
        props = d.get("properties") or {}
        cfg = config()
        want_date, want_done = cfg.get("notion_date_property"), cfg.get("notion_done_property")

        def find(types, wanted):
            if wanted in props:
                return wanted
            return next((n for n, p in props.items() if p.get("type") in types), "")
        title = next((n for n, p in props.items() if p.get("type") == "title"), "")
        done = find(("checkbox", "status"), want_done)
        return {"db": db, "title": title, "date": find(("date",), want_date), "done": done,
                "done_type": (props.get(done) or {}).get("type", ""),
                "done_options": [o["name"] for o in ((props.get(done) or {}).get("status") or {}).get("options", [])]}

    @staticmethod
    def _title_of(page: dict) -> str:
        for p in (page.get("properties") or {}).values():
            if p.get("type") == "title":
                return "".join(t.get("plain_text", "") for t in p.get("title", [])).strip()
        return ""

    def add_task(self, text: str, due: str = "") -> str:
        s = self._schema()
        props = {s["title"]: {"title": [{"text": {"content": text[:1900]}}]}}
        if due and s["date"]:
            props[s["date"]] = {"date": {"start": due}}
        _request("POST", self.base + "/pages", self._h(), {"parent": {"database_id": s["db"]}, "properties": props})
        return text

    def add_note(self, text: str, due: str = "") -> str:
        page = str(config().get("notion_notes_page") or "").strip()
        if not page:
            return self.add_task(text)
        title, _, body = text.partition("\n")
        children = [{"object": "block", "type": "paragraph",
                     "paragraph": {"rich_text": [{"type": "text", "text": {"content": body[:1900]}}]}}] if body else []
        _request("POST", self.base + "/pages", self._h(),
                 {"parent": {"page_id": page}, "properties": {"title": {"title": [{"text": {"content": title[:1900]}}]}},
                  "children": children})
        return title

    def _is_done(self, page: dict, s: dict) -> bool:
        p = (page.get("properties") or {}).get(s["done"]) or {}
        if p.get("type") == "checkbox":
            return bool(p.get("checkbox"))
        if p.get("type") == "status":
            return ((p.get("status") or {}).get("name") or "").lower() in NOTION_DONE
        return False

    def _today_pages(self, s: dict) -> list[dict]:
        body: dict = {"page_size": 50}
        if s["date"]:
            body["filter"] = {"property": s["date"], "date": {"on_or_before": _now().date().isoformat()}}
        d = _request("POST", f"{self.base}/databases/{s['db']}/query", self._h(), body)
        out = []
        for p in _results(d):
            if self._is_done(p, s):
                continue
            date = (((p.get("properties") or {}).get(s["date"]) or {}).get("date") or {}).get("start") or ""
            out.append({"id": p["id"], "title": self._title_of(p), "due": date[:10]})
        return out

    def list_today(self) -> list[dict]:
        return self._today_pages(self._schema())

    def complete(self, text: str) -> tuple[str | None, list[dict]]:
        s = self._schema()
        if not s["done"]:
            raise TaskError("The Notion database has no checkbox or status property to tick")
        item, many = _pick(self._today_pages(s), text)
        if not item:
            return None, many
        if s["done_type"] == "checkbox":
            val = {"checkbox": True}
        else:
            name = next((o for o in s["done_options"] if o.lower() in NOTION_DONE), "")
            if not name:
                raise TaskError("The status property has no Done option")
            val = {"status": {"name": name}}
        _request("PATCH", f"{self.base}/pages/{urllib.parse.quote(item['id'])}", self._h(), {"properties": {s["done"]: val}})
        return item["title"], []

    def search(self, q: str) -> list[dict]:
        d = _request("POST", self.base + "/search", self._h(),
                     {"query": q, "page_size": 8, "filter": {"property": "object", "value": "page"}})
        return [{"title": self._title_of(p) or "(untitled)", "snippet": "", "where": "Notion", "url": p.get("url", "")}
                for p in _results(d)]


# ================================================================ Obsidian (the vault's markdown files)

TASK_RX = re.compile(r"^(\s*[-*+]\s+)\[ \]\s+(.*)$")
DUE_RX = re.compile(r"(?:📅|due::?)\s*(\d{4}-\d{2}-\d{2})")
MAX_FILES = 5000


class Obsidian:
    name = "Obsidian"

    def vault(self) -> str:
        v = str(config().get("obsidian_vault") or "").strip()
        if v:
            v = os.path.expanduser(v)
            if os.path.isdir(v):
                return v
            raise NotSetUp("obsidian")
        found = []
        for reg in obsidian_registry_paths():
            try:
                with open(reg, encoding="utf-8") as f:
                    vs = (json.load(f).get("vaults") or {}).values()
            except (OSError, ValueError, AttributeError):
                continue
            found += [x for x in vs if isinstance(x, dict) and os.path.isdir(x.get("path", ""))]
        found.sort(key=lambda x: not x.get("open"))
        if found:
            return found[0]["path"]
        raise NotSetUp("obsidian")

    def _notes(self, root: str):
        n = 0
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            for f in files:
                if f.lower().endswith(".md"):
                    n += 1
                    if n > MAX_FILES:
                        return
                    yield os.path.join(d, f)

    def _daily(self, root: str) -> str:
        folder = ""
        try:
            with open(os.path.join(root, ".obsidian", "daily-notes.json"), encoding="utf-8") as f:
                folder = json.load(f).get("folder", "")
        except (OSError, ValueError, AttributeError):
            pass
        folder = str(config().get("obsidian_daily_folder", folder) or "").strip("/\\")
        path = os.path.normpath(os.path.join(root, folder, f"{_now():%Y-%m-%d}.md"))
        if os.path.commonpath([root, path]) != os.path.normpath(root):  # a folder setting must not leave the vault
            raise TaskError("The daily note folder is outside the vault")
        return path

    @staticmethod
    def _read(path: str) -> str:
        with open(path, encoding="utf-8", newline="") as f:  # newline="": keep the file's own CRLF/LF untouched
            return f.read()

    @staticmethod
    def _write(path: str, text: str) -> None:
        """Replace a note in one step, so Obsidian or a sync tool never sees half a file."""
        tmp = path + ".nimbus-tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)

    @classmethod
    def _append(cls, path: str, line: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = cls._read(path) if os.path.exists(path) else ""
        nl = "\r\n" if "\r\n" in old else "\n"
        cls._write(path, old + ("" if not old or old.endswith("\n") else nl) + line + nl)

    def add_task(self, text: str, due: str = "") -> str:
        root = self.vault()
        self._append(self._daily(root), f"- [ ] {text}" + (f" 📅 {due}" if due else ""))
        return text

    def add_note(self, text: str, due: str = "") -> str:
        root = self.vault()
        self._append(self._daily(root), f"- {_now():%H:%M} {text.replace(chr(10), ' ')}")
        return text

    def _open_tasks(self, root: str, everywhere: bool) -> list[dict]:
        today = _now().date().isoformat()
        daily = self._daily(root)
        files = list(self._notes(root)) if everywhere else [daily]
        out = []
        for p in files:
            try:
                lines = self._read(p).split("\n")
            except (OSError, UnicodeDecodeError):
                continue
            for i, ln in enumerate(lines):
                ln = ln.rstrip("\r")
                m = TASK_RX.match(ln)
                if not m:
                    continue
                due = (DUE_RX.search(ln) or [None, ""])[1]
                if everywhere and not (due and due <= today) and os.path.normpath(p) != os.path.normpath(daily):
                    continue
                title = DUE_RX.sub("", m.group(2)).strip()
                out.append({"title": title, "due": due, "path": p, "line": i})
        return out

    def list_today(self) -> list[dict]:
        return self._open_tasks(self.vault(), True)

    def complete(self, text: str) -> tuple[str | None, list[dict]]:
        root = self.vault()
        item, many = _pick(self._open_tasks(root, True), text)
        if not item:
            item, many = _pick(self._all_open(root), text)
        if not item:
            return None, many
        lines = self._read(item["path"]).split("\n")
        cur = lines[item["line"]] if item["line"] < len(lines) else ""
        m = TASK_RX.match(cur.rstrip("\r"))
        if not m or DUE_RX.sub("", m.group(2)).strip() != item["title"]:
            raise TaskError("The note changed meanwhile; try again")
        cr = "\r" if cur.endswith("\r") else ""
        lines[item["line"]] = TASK_RX.sub(r"\1[x] \2", cur.rstrip("\r")) + f" ✅ {_now().date().isoformat()}" + cr
        self._write(item["path"], "\n".join(lines))
        return item["title"], []

    def _all_open(self, root: str) -> list[dict]:
        out = []
        for p in self._notes(root):
            try:
                lines = self._read(p).split("\n")
            except (OSError, UnicodeDecodeError):
                continue
            for i, ln in enumerate(lines):
                m = TASK_RX.match(ln.rstrip("\r"))
                if m:
                    out.append({"title": DUE_RX.sub("", m.group(2)).strip(), "due": "", "path": p, "line": i})
        return out

    def search(self, q: str) -> list[dict]:
        root, ql = self.vault(), q.lower()
        by_name, by_body = [], []
        for p in self._notes(root):
            title = os.path.splitext(os.path.basename(p))[0]
            if ql in title.lower():
                by_name.append({"title": title, "snippet": "", "where": "Obsidian", "path": p})
                continue
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            i = text.lower().find(ql)
            if i >= 0:
                s = text[max(0, i - 30): i + len(q) + 50].replace("\n", " ").strip()
                by_body.append({"title": title, "snippet": s, "where": "Obsidian", "path": p})
        return (by_name + by_body)[:8]


IMPL = {"todoist": Todoist, "notion": Notion, "obsidian": Obsidian}


def configured() -> list[str]:
    """Providers that look set up right now, without any network call."""
    out = []
    if load_token("todoist"):
        out.append("todoist")
    if load_token("notion") and config().get("notion_database"):
        out.append("notion")
    try:
        Obsidian().vault()
        out.append("obsidian")
    except NotSetUp:
        pass
    return out


def resolve(provider: str = "") -> str:
    if provider:
        return provider
    d = str(config().get("default") or "").lower()
    have = configured()
    if d in PROVIDERS and (d in have or not have):
        return d
    if have:
        return have[0]
    raise NotSetUp("any")


# ================================================================ what the bar says and shows

SETUP = {
    "todoist": ("Todoist needs a token", "Todoist: Settings, Integrations, Developer, copy the API token. Then run "
                "python3 tasks_notes.py set-token todoist and paste it. It is kept in a private file in the Nimbus config folder."),
    "notion": ("Notion needs a token and a database", "Notion: make an internal integration at notion.so/profile/integrations, "
              "share your tasks database with it, run python3 tasks_notes.py set-token notion, and put "
              "\"tasks\": {\"notion_database\": \"<database id>\"} in config.json."),
    "obsidian": ("Obsidian needs a vault", "Open your vault in Obsidian once, or put \"tasks\": {\"obsidian_vault\": \"/path/to/vault\"} "
                 "in the Nimbus config.json."),
    "any": ("Pick where tasks live", "Set up Todoist (python3 tasks_notes.py set-token todoist), Notion, or an Obsidian vault "
            "(\"tasks\": {\"obsidian_vault\": \"/path\"} in config.json)."),
}


def _norm_due(due: str) -> str:
    """Words to an ISO date for the services that need one (Todoist reads the words itself)."""
    d = (due or "").strip().lower()
    today = _now().date()
    if d == "today":
        return today.isoformat()
    if d == "tomorrow":
        return (today + dt.timedelta(days=1)).isoformat()
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    d = d.replace("on ", "").replace("next ", "").strip()
    if d in names:
        ahead = (names.index(d) - today.weekday()) % 7 or 7
        return (today + dt.timedelta(days=ahead)).isoformat()
    return d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else ""


def _card_list(title: str, rows: list[str], icon: str) -> dict:
    return {"type": "notes", "title": title, "items": rows, "icon": icon}


def run(op: str, a: dict) -> dict:
    """op: add_task | add_note | list_today | complete | search. Returns {"say", "card"}. Raises NotSetUp, TaskError."""
    prov = resolve(a.get("provider", ""))
    svc = IMPL[prov]()
    label = svc.name
    if op in ("add_task", "add_note"):
        text = a["text"].strip()
        text = text[:1].upper() + text[1:]
        due = a.get("due", "")
        if prov != "todoist":
            due = _norm_due(due)
        saved = getattr(svc, op)(text, due)
        what = "Task" if op == "add_task" else "Note"
        return {"say": f"Added to {label}: {saved}",
                "card": {"type": "info", "icon": "task_alt" if op == "add_task" else "edit_note",
                         "title": f"{what} added to {label}", "text": saved}}
    if op == "list_today":
        rows = svc.list_today()
        if not rows:
            return {"say": f"Nothing due today in {label}",
                    "card": {"type": "info", "icon": "task_alt", "title": f"{label}: all clear", "text": "Nothing due today"}}
        today = _now().date().isoformat()
        items = [r["title"] + (" (overdue)" if r.get("due") and r["due"] < today else "") for r in rows]
        say = f"{len(rows)} task{'s' if len(rows) != 1 else ''} today in {label}. First: {rows[0]['title']}"
        return {"say": say, "card": _card_list(f"{len(rows)} today · {label}", items[:10], "checklist")}
    if op == "complete":
        done, many = svc.complete(a["text"])
        if done:
            return {"say": f"Done: {done}", "card": {"type": "info", "icon": "check_circle", "title": "Completed", "text": done}}
        if many:
            return {"say": f"Which one? {len(many)} tasks match",
                    "card": _card_list("Which one did you mean?", [m["title"] for m in many[:6]], "help")}
        return {"say": f"No open task like {a['text']} in {label}",
                "card": {"type": "info", "icon": "search_off", "title": "Not found", "text": a["text"]}}
    if op == "search":
        rows = svc.search(a["text"])
        if not rows:
            return {"say": f"Found nothing for {a['text']} in {label}",
                    "card": {"type": "info", "icon": "search_off", "title": "Not found", "text": a["text"]}}
        items = [r["title"] + (f": {r['snippet']}" if r["snippet"] else "") for r in rows]
        return {"say": f"{len(rows)} result{'s' if len(rows) != 1 else ''}. Top: {rows[0]['title']}",
                "card": _card_list(f"{label}: {a['text']}", items, "search")}
    raise ValueError(f"unknown task op {op}")


# ================================================================ the words (prepended to quick.RULES)

_PROV = r"(todoist|notion|obsidian)"
_LIST = r"(?:(?:my|the)\s+)?(?:todoist|notion|obsidian|tasks?|to-?do(?:s| list)?|task list)"
_DUE = r"(today|tomorrow|(?:on |next )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|\d{4}-\d{2}-\d{2})"


def _prov_of(*texts: str) -> str:
    for t in texts:
        m = re.search(_PROV, t or "", re.I)
        if m:
            return m.group(1).lower()
    return ""


def _add_task(m):
    text, target, due = m.group(1).strip(), m.group(2), (m.group(3) or "")
    if re.search(r"\b(?:calendar|event|reminder)$", text, re.I):
        return None
    return {"do": "tn_add_task", "text": text, "due": due.replace("on ", "").replace("next ", ""),
            "provider": _prov_of(target)}


def _add_note(m):
    return {"do": "tn_add_note", "text": m.group(1).strip(), "provider": _prov_of(m.group(2))}


def _today(m):
    return {"do": "tn_list_today", "provider": _prov_of(m.group(0))}


def _complete(m):
    g = [x for x in m.groups() if x]
    text = g[0].strip()
    if re.fullmatch(r"(?:it|this|that|the window|the tab)", text, re.I):
        return None
    return {"do": "tn_complete", "text": re.sub(r"^(?:the )?(?:task\s+)?", "", text, flags=re.I).strip(),
            "provider": _prov_of(m.group(0))}


def _search(m):
    g = [x for x in m.groups() if x]
    return {"do": "tn_search", "text": g[0].strip(), "provider": _prov_of(m.group(0))}


_TARGET = r"((?:my |the )?(?:todoist|notion|tasks?|to-?do(?:s| list)?|task list))"
RULES: list[tuple[re.Pattern, callable]] = [
    (re.compile(r"^(?:add|put|create|new)\s+(?:a\s+)?(?:task\s+)?(.+?)\s+(?:to|on|in|into)\s+" + _TARGET +
                r"(?:\s+(?:for|due|on)\s+" + _DUE + r")?$", re.I), _add_task),
    (re.compile(r"^(?:todoist|add task|new task)\s*[:,]\s*(.+)$", re.I),
     lambda m: {"do": "tn_add_task", "text": m.group(1).strip(), "due": "", "provider": "todoist" if m.group(0).lower().startswith("todoist") else ""}),
    (re.compile(r"^(?:add|put|save|jot|write)\s+(?:a\s+)?(?:note\s+)?(.+?)\s+(?:to|in|into|on)\s+(?:my\s+|the\s+)?(obsidian|notion)(?:\s+notes?)?$", re.I), _add_note),
    (re.compile(r"^(?:what(?:'s| is| are)|show|list|read|check)(?: me)?\s+(?:on\s+)?(?:my\s+)?(?:" + r"(?:tasks?|to-?dos?|todoist|to-?do list)(?: list)?"
                r"(?: for)?\s+today|today'?s\s+(?:tasks?|to-?dos?|todoist|to-?do list)|(?:todoist|notion|obsidian)\s+(?:tasks?\s+)?(?:for\s+)?today|"
                r"(?:due|on)\s+today)\??$", re.I), _today),
    (re.compile(r"^what(?:'s| is| do i have)(?: on)?(?: my)?\s+(?:to-?do(?: list)?|tasks?)(?: today)?\??$|^(?:my )?(?:tasks?|to-?dos?) (?:for )?today$|"
                r"^what do i have to do today\??$", re.I), _today),
    (re.compile(
        # "complete X" is common English: it only counts with a task word, a named service, or the "mark X done" form
        r"^(?:complete|finish|tick off|check off|cross off)\s+(?:the\s+)?task\s+(.+?)(?:\s+(?:in|on|from)\s+" + _LIST + r")?$|"
        r"^(?:complete|finish|tick off|check off|cross off)\s+(.+?)\s+(?:in|on|from)\s+" + _LIST + r"$|"
        r"^mark\s+(?:the\s+)?(?:task\s+)?(.+?)\s+(?:as\s+)?(?:done|complete|completed|finished)(?:\s+(?:in|on|from)\s+" + _LIST + r")?$",
        re.I), _complete),
    (re.compile(r"^(?:search|find|look up|look for)\s+(?:for\s+)?(.+?)\s+(?:in|on|from)\s+(?:my\s+)?(?:obsidian|notion|notes)(?:\s+vault)?$|"
                r"^(?:search|find|look)\s+(?:my\s+)?(?:obsidian|notion|notes)(?:\s+vault)?\s+for\s+(.+)$", re.I), _search),
]

LABELS = {"tn_add_task": "New task", "tn_add_note": "New note", "tn_list_today": "Tasks today",
          "tn_complete": "Complete task", "tn_search": "Search notes"}


# ================================================================ setup from a terminal

def _main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "set-token" and argv[2] in ("todoist", "notion"):
        if sys.stdin.isatty():
            import getpass
            tok = getpass.getpass(f"{argv[2]} token (hidden): ")
        else:
            tok = sys.stdin.read()
        try:
            print("Saved to", save_token(argv[2], tok))
        except ValueError as e:
            print(e)
            return 1
        return 0
    print("usage: python3 tasks_notes.py set-token todoist|notion")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
