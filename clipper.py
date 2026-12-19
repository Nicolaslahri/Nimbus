"""Research clipper: "clip this", "cite this", "what did I save about X".

Separate from memory.py (short facts about the user). This keeps *material the user read*: a selection with its page
URL, title, date and source app, an automatic summary and tags, in a local SQLite store (full-text search through
FTS5, with a LIKE fallback) plus a Markdown copy of every clip. It also formats citations (APA, MLA, Chicago),
keeps a per-project bibliography and exports BibTeX. Nothing here touches the network; page metadata comes from the
browser extension ("meta" op) and the selection from the system clipboard tools.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading

if sys.platform.startswith("win"):
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"),
                              "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")),
                              "nimbus")
DIR = os.path.join(CONFIG_DIR, "clips")          # clips.db and one Markdown file per clip
DB = os.path.join(DIR, "clips.db")
_lock = threading.Lock()
STATE = {"project": "general"}

STOP = set("""a about above after again all also am an and any are as at be because been before being below between both but
by can could did do does doing down during each few for from further had has have having he her here hers him his how i if
in into is it its just me more most my no nor not now of off on once only or other our out over own same she should so some
such than that the their them then there these they this those through to too under until up very was we were what when
where which while who whom why will with would you your""".split())


# ---------------------------------------------------------------- store

def _connect(path: str | None = None) -> sqlite3.Connection:
    path = path or DB
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    if new:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    c.execute("""CREATE TABLE IF NOT EXISTS clips(id INTEGER PRIMARY KEY, ts TEXT, url TEXT, title TEXT, app TEXT,
                 text TEXT, summary TEXT, tags TEXT, project TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS refs(id INTEGER PRIMARY KEY, project TEXT, key TEXT, meta TEXT,
                 UNIQUE(project, key))""")
    try:
        c.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS clips_fts USING fts5(title, text, summary, tags,
                     content='clips', content_rowid='id')""")
        c.execute("PRAGMA user_version = 1")
    except sqlite3.OperationalError:  # SQLite built without FTS5: recall falls back to LIKE
        pass
    return c


def _has_fts(c: sqlite3.Connection) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='clips_fts'").fetchone())


def summarize(text: str, n: int = 2, limit: int = 280) -> str:
    """Extractive summary: the n most informative sentences, kept in reading order. No model call."""
    text = re.sub(r"\s+", " ", text or "").strip()
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", text)
    sents = [s for s in sents if len(s) > 3]
    if len(sents) <= n:
        return text[:limit].rstrip()
    freq: dict[str, int] = {}
    for w in re.findall(r"[a-z][a-z'-]{2,}", text.lower()):
        if w not in STOP:
            freq[w] = freq.get(w, 0) + 1
    def score(s: str) -> float:
        ws = [w for w in re.findall(r"[a-z][a-z'-]{2,}", s.lower()) if w not in STOP]
        return sum(freq[w] for w in ws) / (len(ws) + 5) if ws else 0.0
    best = sorted(range(len(sents)), key=lambda i: -score(sents[i]))[:n]
    return " ".join(sents[i] for i in sorted(best))[:limit].rstrip()


def auto_tags(text: str, title: str = "", n: int = 5) -> list[str]:
    freq: dict[str, int] = {}
    for w in re.findall(r"[a-z][a-z-]{3,}", (title + " " + title + " " + (text or "")).lower()):
        if w not in STOP:
            freq[w] = freq.get(w, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
    return [w for w, _ in ranked[:n]]


def save_clip(text: str, url: str = "", title: str = "", app: str = "", project: str | None = None,
              tags: list[str] | None = None, now: dt.datetime | None = None, path: str | None = None) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("nothing to clip")
    now = now or dt.datetime.now()
    tags = tags if tags else auto_tags(text, title)
    row = dict(ts=now.isoformat(timespec="seconds"), url=url or "", title=title or "", app=app or "", text=text,
               summary=summarize(text), tags=",".join(tags), project=project or STATE["project"])
    with _lock:
        c = _connect(path)
        with c:
            cur = c.execute("INSERT INTO clips(ts,url,title,app,text,summary,tags,project) VALUES(?,?,?,?,?,?,?,?)",
                            tuple(row.values()))
            row["id"] = cur.lastrowid
            if _has_fts(c):
                c.execute("INSERT INTO clips_fts(rowid,title,text,summary,tags) VALUES(?,?,?,?,?)",
                          (row["id"], row["title"], row["text"], row["summary"], row["tags"]))
        c.close()
    _write_markdown(row, path)
    return row


def _write_markdown(row: dict, path: str | None = None) -> str:
    d = os.path.join(os.path.dirname(path or DB), "md")
    os.makedirs(d, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", (row["title"] or "clip").lower()).strip("-")[:40] or "clip"
    f = os.path.join(d, f"{row['ts'][:10]}-{row['id']}-{slug}.md")
    body = (f"# {row['title'] or 'Clip'}\n\n- Saved: {row['ts']}\n- Source: {row['url'] or 'n/a'}\n"
            f"- App: {row['app'] or 'n/a'}\n- Project: {row['project']}\n- Tags: {row['tags']}\n\n"
            f"**Summary:** {row['summary']}\n\n> " + row["text"].replace("\n", "\n> ") + "\n")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(body)
    return f


def _fts_query(q: str) -> str:
    words = [w for w in re.findall(r"[\w'-]+", q.lower()) if w not in STOP]
    return " OR ".join('"' + w.replace('"', "") + '"' for w in words)


def recall(query: str, limit: int = 5, project: str | None = None, path: str | None = None) -> list[dict]:
    """Best-matching clips for a spoken query. FTS5 (bm25) when available, else every-word LIKE."""
    words = [w for w in re.findall(r"[\w'-]+", query.lower()) if w not in STOP]
    if not words:
        return []
    with _lock:
        c = _connect(path)
        try:
            rows = []
            if _has_fts(c):
                sql = ("SELECT c.* FROM clips_fts f JOIN clips c ON c.id=f.rowid WHERE clips_fts MATCH ? "
                       + ("AND c.project=? " if project else "") + "ORDER BY bm25(clips_fts) LIMIT ?")
                args = [_fts_query(query)] + ([project] if project else []) + [limit]
                try:
                    rows = c.execute(sql, args).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                like = " AND ".join("(title||' '||text||' '||summary||' '||tags) LIKE ?" for _ in words)
                sql = f"SELECT * FROM clips WHERE {like} " + ("AND project=? " if project else "") + "ORDER BY id DESC LIMIT ?"
                rows = c.execute(sql, [f"%{w}%" for w in words] + ([project] if project else []) + [limit]).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()


# ---------------------------------------------------------------- citations

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def parse_date(s: str) -> tuple[int | None, int | None, int | None]:
    m = re.search(r"(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?", s or "")
    if not m:
        return None, None, None
    y, mo, d = (int(g) if g else None for g in m.groups())
    if mo is not None and not 1 <= mo <= 12:
        mo = d = None
    return y, mo, d


def split_name(a: str) -> tuple[str, str]:
    """('Last', 'First Middle') from 'First Last' or 'Last, First'."""
    a = re.sub(r"\s+", " ", a or "").strip()
    if "," in a:
        last, first = [p.strip() for p in a.split(",", 1)]
        return last, first
    parts = a.split(" ")
    return (parts[-1], " ".join(parts[:-1])) if len(parts) > 1 else (a, "")


def _initials(first: str) -> str:
    return " ".join(p[0] + "." if "-" not in p else "-".join(q[0] + "." for q in p.split("-") if q)
                    for p in first.split() if p)


def _meta(m: dict) -> dict:
    m = dict(m)
    m["authors"] = [a for a in (m.get("authors") or []) if a and a.strip()]
    m["title"] = re.sub(r"\s+", " ", m.get("title") or "").strip()
    m["doi"] = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", (m.get("doi") or "").strip(), flags=re.I)
    return m


def _doi_or_url(m: dict) -> str:
    return f"https://doi.org/{m['doi']}" if m["doi"] else (m.get("url") or "")


def _end(s: str) -> str:
    return s if s.endswith((".", "?", "!")) else s + "."


def apa(meta: dict, accessed: dt.date | None = None) -> str:
    m = _meta(meta)
    names = []
    for a in m["authors"]:
        last, first = split_name(a)
        names.append(f"{last}, {_initials(first)}" if first else last)
    if not names:
        who = ""
    elif len(names) == 1:
        who = names[0]
    elif len(names) <= 20:
        who = ", ".join(names[:-1]) + ", & " + names[-1]
    else:
        who = ", ".join(names[:19]) + ", . . . " + names[-1]
    y, mo, d = parse_date(m.get("date", ""))
    if y and mo and d and not m.get("journal"):
        when = f"({y}, {MONTHS[mo - 1]} {d})"
    else:
        when = f"({y})" if y else "(n.d.)"
    head = _end(who) + " " if who else ""
    title = m["title"] or "Untitled"
    if m.get("journal"):
        j = m["journal"]
        vol = f", {m['volume']}" if m.get("volume") else ""
        iss = f"({m['issue']})" if m.get("issue") else ""
        pg = f", {m['pages']}" if m.get("pages") else ""
        out = f"{head}{when}. {_end(title)} {j}{vol}{iss}{pg}."
    else:
        site = f" {m['site']}." if m.get("site") and not who.startswith(m["site"]) else ""
        if not who:
            out = f"{_end(title)} {when}.{site}"
        else:
            out = f"{head}{when}. {_end(title)}{site}"
    link = _doi_or_url(m)
    return (out + (" " + link if link else "")).strip()


def _mla_month(mo: int) -> str:
    n = MONTHS[mo - 1]
    return n if len(n) <= 5 else ("Sept." if n == "September" else n[:3] + ".")


def mla(meta: dict, accessed: dt.date | None = None) -> str:
    m = _meta(meta)
    names = []
    for i, a in enumerate(m["authors"]):
        last, first = split_name(a)
        names.append(f"{last}, {first}" if i == 0 and first else (f"{first} {last}".strip()))
    if not names:
        who = ""
    elif len(names) == 1:
        who = names[0]
    elif len(names) == 2:
        who = f"{names[0]}, and {names[1]}"
    else:
        who = f"{names[0]}, et al"
    y, mo, d = parse_date(m.get("date", ""))
    if y:
        when = " ".join(str(p) for p in ([d] if d else []) + ([_mla_month(mo)]
                                                                if mo else []) + [y])
    else:
        when = ""
    parts = [_end(who)] if who else []
    parts.append(f"“{_end(m['title'] or 'Untitled')}”")
    container = m.get("journal") or m.get("site") or ""
    tail = []
    if container:
        tail.append(container)
    if m.get("journal"):
        if m.get("volume"):
            tail.append(f"vol. {m['volume']}")
        if m.get("issue"):
            tail.append(f"no. {m['issue']}")
    if when:
        tail.append(when)
    if m.get("pages"):
        tail.append(f"pp. {m['pages']}")
    link = re.sub(r"^https?://", "", _doi_or_url(m)) if not m["doi"] else f"https://doi.org/{m['doi']}"
    if link:
        tail.append(link)
    parts.append(_end(", ".join(tail)) if tail else "")
    out = " ".join(p for p in parts if p)
    if not m["doi"] and accessed and not m.get("journal"):
        out += f" Accessed {accessed.day} {_mla_month(accessed.month)} {accessed.year}."
    return out.strip()


def chicago(meta: dict, accessed: dt.date | None = None) -> str:
    m = _meta(meta)
    names = []
    for i, a in enumerate(m["authors"]):
        last, first = split_name(a)
        names.append(f"{last}, {first}" if i == 0 and first else f"{first} {last}".strip())
    if not names:
        who = ""
    elif len(names) == 1:
        who = names[0]
    elif len(names) <= 10:
        who = ", ".join(names[:-1]) + ", and " + names[-1]
    else:
        who = ", ".join(names[:7]) + ", et al"
    y, mo, d = parse_date(m.get("date", ""))
    when = ", ".join(p for p in ([f"{MONTHS[mo - 1]} {d}" if mo and d else MONTHS[mo - 1] if mo else ""] + [str(y) if y else ""]) if p)
    parts = [_end(who)] if who else []
    parts.append(f"“{_end(m['title'] or 'Untitled')}”")
    if m.get("journal"):
        j = m["journal"]
        vol = f" {m['volume']}" if m.get("volume") else ""
        iss = f" ({m['issue']})" if m.get("issue") else ""
        pg = f": {m['pages']}" if m.get("pages") else ""
        parts.append(f"{j}{vol}{iss}{pg}" + (f" ({y})" if y else "") + ".")
    else:
        bits = [b for b in (m.get("site"), when) if b]
        if bits:
            parts.append(_end(", ".join(bits)))
    link = _doi_or_url(m)
    if link:
        parts.append(_end(link))
    out = " ".join(parts)
    if not m["doi"] and accessed and not m.get("journal") and not y:
        out += f" Accessed {MONTHS[accessed.month - 1]} {accessed.day}, {accessed.year}."
    return out.strip()


def bibtex_key(m: dict) -> str:
    m = _meta(m)
    last = split_name(m["authors"][0])[0] if m["authors"] else (m.get("site") or "anon")
    last = re.sub(r"[^a-z0-9]", "", last.lower()) or "anon"
    y = parse_date(m.get("date", ""))[0]
    first = next((w for w in re.findall(r"[a-z]{3,}", m["title"].lower()) if w not in STOP), "")
    return f"{last}{y or ''}{first}"


def _bib_escape(s: str) -> str:
    return re.sub(r"([&%$#_])", r"\\\1", s or "")


def bibtex(meta: dict, key: str | None = None) -> str:
    m = _meta(meta)
    kind = "article" if m.get("journal") else "misc"
    y, mo, d = parse_date(m.get("date", ""))
    fields = [("author", " and ".join(f"{l}, {f}".rstrip(", ") for l, f in map(split_name, m["authors"]))),
              ("title", "{" + _bib_escape(m["title"]) + "}" if m["title"] else ""),
              ("journal", _bib_escape(m.get("journal", ""))), ("volume", m.get("volume", "")),
              ("number", m.get("issue", "")), ("pages", (m.get("pages") or "").replace("-", "--").replace("–", "--")),
              ("year", str(y) if y else ""), ("month", MONTHS[mo - 1][:3].lower() if mo else ""),
              ("publisher", _bib_escape(m.get("site", "")) if kind == "misc" else ""),
              ("doi", m["doi"]), ("url", m.get("url", ""))]
    body = ",\n".join(f"  {k} = {{{v}}}" if k != "title" else f"  title = {{{v}}}" for k, v in fields if v)
    return f"@{kind}{{{key or bibtex_key(m)},\n{body}\n}}"


STYLES = {"apa": apa, "mla": mla, "chicago": chicago}


def format_citation(meta: dict, style: str = "apa", accessed: dt.date | None = None) -> str:
    style = (style or "apa").lower()
    if style in ("bibtex", "bib"):
        return bibtex(meta)
    if style not in STYLES:
        raise ValueError(f"unknown citation style: {style}")
    return STYLES[style](meta, accessed)


def clean_meta(raw: dict, url: str = "", title: str = "") -> dict:
    """Normalise what the extension scraped (citation_* tags, JSON-LD, OpenGraph) into one dict."""
    raw = raw or {}
    authors = raw.get("authors") or []
    if isinstance(authors, str):
        authors = [a.strip() for a in re.split(r";|\band\b|\s*\|\s*", authors) if a.strip()]
    doi = raw.get("doi") or ""
    if not doi:
        mm = re.search(r"\b(10\.\d{4,9}/[^\s\"<>]+)", url or "")
        doi = mm.group(1).rstrip(".,;)") if mm else ""
    return {"title": raw.get("title") or title, "authors": authors, "date": raw.get("date") or "",
            "doi": doi, "url": raw.get("url") or url, "site": raw.get("site") or "",
            "journal": raw.get("journal") or "", "volume": raw.get("volume") or "",
            "issue": raw.get("issue") or "", "pages": raw.get("pages") or "",
            "pdf": bool(raw.get("pdf")) or (url or "").lower().split("?")[0].endswith(".pdf")}


# ---------------------------------------------------------------- bibliography

def add_reference(meta: dict, project: str | None = None, path: str | None = None) -> str:
    """Adds to a project's bibliography; the same key is not added twice. Returns the key."""
    project = project or STATE["project"]
    key = bibtex_key(meta)
    with _lock:
        c = _connect(path)
        try:
            with c:
                have = [r["key"] for r in c.execute("SELECT key FROM refs WHERE project=?", (project,))]
                dup = c.execute("SELECT key FROM refs WHERE project=? AND meta=?",
                                (project, json.dumps(meta, sort_keys=True))).fetchone()
                if dup:
                    return dup["key"]
                k, i = key, 0
                while k in have:
                    i += 1
                    k = key + chr(ord("a") + i - 1)
                c.execute("INSERT INTO refs(project,key,meta) VALUES(?,?,?)", (project, k, json.dumps(meta, sort_keys=True)))
        finally:
            c.close()
    return k


def bibliography(project: str | None = None, style: str = "apa", path: str | None = None) -> list[str]:
    project = project or STATE["project"]
    with _lock:
        c = _connect(path)
        rows = [(r["key"], json.loads(r["meta"])) for r in c.execute("SELECT key, meta FROM refs WHERE project=?", (project,))]
        c.close()
    out = [format_citation(m, style) for _, m in rows]
    return sorted(out, key=lambda s: s.lower())


def export_bibtex(project: str | None = None, path: str | None = None, dest: str | None = None) -> str:
    project = project or STATE["project"]
    with _lock:
        c = _connect(path)
        rows = [(r["key"], json.loads(r["meta"])) for r in c.execute("SELECT key, meta FROM refs WHERE project=? ORDER BY id", (project,))]
        c.close()
    text = "\n\n".join(bibtex(m, k) for k, m in rows) + ("\n" if rows else "")
    if dest is None:
        dest = os.path.join(os.path.dirname(path or DB), f"{re.sub(r'[^a-z0-9]+', '-', project.lower()).strip('-') or 'project'}.bib")
    with open(dest, "w", encoding="utf-8") as f:
        f.write(text)
    return dest


# ---------------------------------------------------------------- OS adapters (selection, active app)

def get_selection() -> str:
    """The text selected in the focused app. Wayland/X11 primary selection; Windows has no such thing, so it reads
    the clipboard (copy first). macOS and anything else returns ''."""
    cmds: list[list[str]] = []
    if sys.platform.startswith("win"):
        cmds = [["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"]]
    elif sys.platform == "darwin":
        cmds = [["pbpaste"]]
    else:
        if shutil.which("wl-paste") and os.environ.get("WAYLAND_DISPLAY"):
            cmds.append(["wl-paste", "--primary", "--no-newline"])
        if shutil.which("xclip"):
            cmds.append(["xclip", "-o", "-selection", "primary"])
        if shutil.which("wl-paste"):
            cmds.append(["wl-paste", "--no-newline"])
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=3, encoding="utf-8")
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return ""


# ---------------------------------------------------------------- voice

def match(text: str) -> tuple[str, dict] | None:
    """Spoken phrase -> (label, action) for the fast path, or None."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?")).strip()
    low = t.lower()
    m = re.match(r"^(?:what|which)\s+(?:did|have)\s+i\s+(?:save|saved|clip|clipped|remember|bookmark)\w*\s+(?:about|on|for|regarding)\s+(.+)$", low) \
        or re.match(r"^(?:recall|search (?:my )?clips? (?:for|about)|find (?:my )?clips? (?:about|on|for))\s+(.+)$", low)
    if m:
        return "Recall clips", {"op": "recall", "query": m.group(1).strip()}
    m = re.match(r"^(?:cite|reference)\s+(?:this|the (?:page|pdf|paper|article))(?:\s+(?:in|as)\s+(apa|mla|chicago|bibtex))?"
                 r"(?:\s+(?:to|for|in)\s+(?:the\s+)?(?:project\s+)?(.+?))?$", low)
    if m:
        return "Cite this", {"op": "cite", "style": m.group(1) or "", "project": (m.group(2) or "").strip()}
    m = re.match(r"^(?:export|save)\s+(?:the\s+)?(?:my\s+)?(?:bibtex|bibliography)(?:\s+(?:for|of)\s+(?:project\s+)?(.+))?$", low)
    if m:
        return "Export bibliography", {"op": "export", "project": (m.group(1) or "").strip()}
    m = re.match(r"^(?:clip|save|remember)\s+(?:this|that|the selection)(?:\s+(?:to|for|in)\s+(?:the\s+)?(?:project\s+)?(.+?))?$", low) \
        or re.match(r"^(?:clip it|remember this)$", low)
    if m and not re.match(r"^(?:remember|save)\s+that\s+\w", low):
        return "Clip this", {"op": "clip", "project": ((m.group(1) if m.lastindex else "") or "").strip()}
    m = re.match(r"^(?:set|switch|use)\s+(?:the\s+)?(?:clip|research|bibliography)\s+project\s+(?:to\s+)?(.+)$", low)
    if m:
        return "Clip project", {"op": "project", "name": m.group(1).strip()}
    return None


def _spoken_list(rows: list[dict]) -> str:
    if not rows:
        return "I don't have anything saved about that."
    first = rows[0]
    s = f"{len(rows)} clip{'s' if len(rows) != 1 else ''}. Top: {first['title'] or first['url'] or 'untitled'}, saved {first['ts'][:10]}. {first['summary']}"
    return s[:400]


def run(action: dict, emit, bridge=None, active_app=lambda: "") -> str:
    """Execute a match() action. emit(kind, payload) speaks or shows a card; bridge is the browser Bridge."""
    op = action.get("op")
    if action.get("project"):
        STATE["project"] = re.sub(r"\s+", " ", action["project"]).strip()
    if op == "project":
        STATE["project"] = action["name"]
        msg = f"Clip project is now {STATE['project']}"
    elif op == "recall":
        rows = recall(action["query"])
        emit("card", {"type": "notes", "title": "Saved clips", "items": [f"{r['title'] or r['url']}: {r['summary'][:90]}" for r in rows]}
             if rows else {"type": "info", "icon": "search_off", "title": "Nothing saved", "text": action["query"]})
        msg = _spoken_list(rows)
    elif op in ("clip", "cite"):
        page = {}
        if bridge is not None and getattr(bridge, "up", False):
            try:
                page = bridge.call("meta", timeout=6) or {}
            except Exception:
                page = {}
        url, title = page.get("url", ""), page.get("title", "")
        if op == "clip":
            text = (page.get("selection") or "").strip() or get_selection()
            if not text:
                msg = "Nothing is selected to clip."
            else:
                r = save_clip(text, url, title, active_app() or "", tags=None)
                emit("card", {"type": "info", "icon": "bookmark_add", "title": "Clipped", "text": (r["title"] or r["url"] or r["text"])[:80]})
                msg = f"Clipped to {r['project']}. Tags: {r['tags'].replace(',', ', ')}."
        else:
            meta = clean_meta(page.get("meta") or {}, url, title)
            if not meta["title"] and not meta["url"]:
                msg = "I can't see a page to cite. Open it in the browser with the extension."
            else:
                style = action.get("style") or "apa"
                key = add_reference(meta)
                cite = format_citation(meta, style, dt.date.today())
                emit("card", {"type": "notes", "title": f"Citation ({style.upper()})", "items": [cite]})
                msg = f"Cited in {style.upper()} and added to the {STATE['project']} bibliography as {key}."
    elif op == "export":
        dest = export_bibtex()
        msg = f"Exported the {STATE['project']} bibliography to {dest}"
    else:
        msg = "Unknown clipper action."
    emit("say", msg)
    return msg
