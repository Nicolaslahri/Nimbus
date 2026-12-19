"""Meeting archive: ask your past meetings questions, and get a briefing before the next one.

Nimbus keeps each meeting in its own folder under <config>/meetings (override: NIMBUS_MEETINGS_DIR):

    2026-12-10 pricing sync/
        notes.md          summary, decisions, action items (any markdown; "- [ ] Priya: send the draft" is an action item)
        transcript.*      .md/.txt lines like "[12:34] Priya: ...", or .vtt / .srt
        meta.json         optional: {"title": ..., "start": "2026-12-10T14:00", "attendees": ["Priya Shah", ...]}

Everything is indexed on this PC into SQLite FTS5 (archive.db next to the meetings, mode 600). Optional local
embeddings (fastembed, only if it is installed) re-rank the results; without it, plain full-text search is used.
Nothing leaves the machine and nothing is sent anywhere.

    ask("what did we decide about pricing")           -> answer card with cited snippets (meeting, date, timestamp)
    ask("every time Priya mentioned the deadline")    -> every mention, oldest first
    briefing_for(event) / brief_next()                -> attendees, agenda, last meetings with the same people,
                                                         their open action items
    Watcher                                           -> reindexes new files and fires the briefing card 5 min before
                                                         a calendar event
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import struct
import sys
import threading
import time

import integrations
import memory
import win_store

if sys.platform.startswith("win"):
    _CONF = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
else:
    _CONF = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")), "nimbus")

TEXT_EXT = {".md", ".txt", ".vtt", ".srt"}
STOP = set("a an the of on in at to for and or about our my your their his her its we i they it is was were are be "
           "that this these those with from by as what when who whom which did do does said say says mention mentioned "
           "mentions talk talked talking discuss discussed discussing decide decided decision agree agreed regarding "
           "any all every each time times meeting meetings call calls anyone anything someone".split())
DECISION_RX = re.compile(r"\b(decid|agree|settled|conclude|resolved|going with|we(?:'ll| will) (?:go|use|ship|do)|approved|chose)", re.I)
ACTION_SECTION_RX = re.compile(r"action|to-?do|next steps?|follow[- ]?ups?|tasks?", re.I)
DECISION_SECTION_RX = re.compile(r"decision|decided|agreed|outcome", re.I)


def root() -> str:
    return os.environ.get("NIMBUS_MEETINGS_DIR") or os.path.join(_CONF, "meetings")


def db_path() -> str:
    return os.path.join(root(), "archive.db")


# ================================================================ optional embeddings

_EMB = {"tried": False, "fn": None}


def embedder():
    """A function list[str] -> list[list[float]] when a local embedding model is available, else None."""
    if not _EMB["tried"]:
        _EMB["tried"] = True
        if os.environ.get("NIMBUS_NO_EMBEDDINGS"):
            return None
        try:
            from fastembed import TextEmbedding  # optional: pip install fastembed
            model = TextEmbedding("BAAI/bge-small-en-v1.5")
            _EMB["fn"] = lambda texts: [list(map(float, v)) for v in model.embed(texts)]
        except Exception:  # noqa: BLE001  (not installed, no model downloaded, offline: plain FTS is fine)
            _EMB["fn"] = None
    return _EMB["fn"]


def _pack(v: list[float]) -> bytes:
    return struct.pack(f"{len(v)}f", *v)


def _unpack(b: bytes) -> list[float]:
    return list(struct.unpack(f"{len(b) // 4}f", b))


def _cos(a: list[float], b: list[float]) -> float:
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


# ================================================================ parsing

TS = r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,]\d+)?"
_LINE_RXS = [
    re.compile(r"^\s*[\[(]" + TS + r"[\])]\s*[-–—]?\s*(?:([^:\n]{1,40}?)\s*:\s+)?(.+)$"),            # [12:34] Priya: text
    re.compile(r"^\s*" + TS + r"\s*[-–—]?\s*(?:([^:\n]{1,40}?)\s*:\s+)(.+)$"),                       # 12:34 Priya: text
    re.compile(r"^\s*([^:\n\[(]{1,40}?)\s*[\[(]" + TS + r"[\])]\s*:\s*(.+)$"),                        # Priya [12:34]: text
]
_CUE_RX = re.compile(r"^\s*" + TS + r"\s*-->\s*" + TS)
_SPEAKER_RX = re.compile(r"^(?:<v\s+([^>]+)>|([A-Z][\w .'-]{0,30}?):\s+)(.*)$")


def _secs(h, m, s) -> int:
    return int(h or 0) * 3600 + int(m) * 60 + int(s)


def parse_transcript(text: str) -> list[dict]:
    """Turns of speech: [{ts: seconds | None, speaker, text}]. Understands "[mm:ss] Name: ..." lines, WebVTT and SRT."""
    out: list[dict] = []
    lines = text.replace("\r", "").split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        c = _CUE_RX.match(ln)
        if c:  # a subtitle cue: the lines up to the next blank line are the speech
            ts = _secs(*c.groups()[:3])
            body = []
            i += 1
            while i < len(lines) and lines[i].strip():
                body.append(lines[i].strip())
                i += 1
            joined = " ".join(body)
            m = _SPEAKER_RX.match(joined)
            speaker, said = (((m.group(1) or m.group(2) or "").strip(), m.group(3)) if m else ("", joined))
            said = re.sub(r"</?v[^>]*>|</?c[^>]*>", "", said).strip()
            if said:
                out.append({"ts": ts, "speaker": speaker, "text": said})
            continue
        i += 1
        if not ln or ln.isdigit() or ln.upper() == "WEBVTT":
            continue
        for k, rx in enumerate(_LINE_RXS):
            m = rx.match(ln)
            if m:
                g = m.groups()
                if k == 2:
                    speaker, ts, said = g[0], _secs(*g[1:4]), g[4]
                else:
                    ts, speaker, said = _secs(*g[0:3]), g[3] or "", g[4]
                if out and not g[3] and not speaker and k != 2:
                    speaker = out[-1]["speaker"]  # "[12:40] more text" continues the same speaker
                out.append({"ts": ts, "speaker": speaker.strip(), "text": said.strip()})
                break
        else:
            m = _SPEAKER_RX.match(ln)
            if m and not ln.startswith("#"):
                out.append({"ts": None, "speaker": (m.group(1) or m.group(2)).strip(), "text": m.group(3).strip()})
            elif out and out[-1]["ts"] is None and not ln.startswith("#"):
                out[-1]["text"] += " " + ln
            elif not ln.startswith("#"):
                out.append({"ts": None, "speaker": "", "text": ln})
    return [t for t in out if t["text"]]


def parse_notes(text: str) -> tuple[dict, list[dict]]:
    """(front matter, items) where an item is {section, text, action, done}: one bullet or paragraph each."""
    meta: dict = {}
    body = text.replace("\r", "")
    fm = re.match(r"^---\n(.*?)\n---\n", body, re.S)
    if fm:
        for ln in fm.group(1).split("\n"):
            k, _, v = ln.partition(":")
            if v.strip():
                meta[k.strip().lower()] = v.strip().strip("\"'")
        body = body[fm.end():]
    items: list[dict] = []
    section = ""
    para: list[str] = []

    def flush():
        if para:
            items.append({"section": section, "text": " ".join(para).strip(), "action": bool(ACTION_SECTION_RX.search(section)), "done": False})
            para.clear()

    for ln in body.split("\n"):
        h = re.match(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$", ln)
        if h:
            flush()
            section = h.group(2)
            if h.group(1) == "#" and "title" not in meta:
                meta["title"] = section
            continue
        b = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[( |x|X)\]\s*)?(.*)$", ln)
        if b:
            flush()
            box, txt = b.group(1), b.group(2).strip()
            if txt:
                items.append({"section": section, "text": txt, "action": box is not None or bool(ACTION_SECTION_RX.search(section)),
                              "done": box in ("x", "X")})
        elif ln.strip():
            para.append(ln.strip())
        else:
            flush()
    flush()
    return meta, items


def _people_from(v) -> list[str]:
    if isinstance(v, str):
        v = re.split(r"[,;]", v)
    return [re.sub(r"\s*<[^>]*>", "", str(x)).strip() for x in (v or []) if str(x).strip()]


def _date_from_name(name: str) -> dt.datetime | None:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})(?:[T_ -](\d{2})[:\-]?(\d{2}))?", name)
    if not m:
        return None
    try:
        return dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4) or 0), int(m.group(5) or 0))
    except ValueError:
        return None


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# ================================================================ index

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings(id TEXT PRIMARY KEY, title TEXT, start REAL, people TEXT);
CREATE TABLE IF NOT EXISTS docs(path TEXT PRIMARY KEY, meeting TEXT, sig TEXT);
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, meeting TEXT, doc TEXT, kind TEXT, section TEXT,
                                  ts INTEGER, speaker TEXT, text TEXT, done INTEGER DEFAULT 0);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, speaker, section, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS vecs(chunk INTEGER PRIMARY KEY, v BLOB);
"""
_lock = threading.RLock()


def connect() -> sqlite3.Connection:
    os.makedirs(root(), mode=0o700, exist_ok=True)
    fresh = not os.path.exists(db_path())
    con = sqlite3.connect(db_path(), timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    if fresh:
        try:
            os.chmod(db_path(), 0o600)
        except OSError:
            pass
    return con


def _meeting_dirs() -> dict[str, list[str]]:
    """meeting id (folder name, or file stem for loose files) -> its text files."""
    out: dict[str, list[str]] = {}
    r = root()
    if not os.path.isdir(r):
        return out
    for name in sorted(os.listdir(r)):
        p = os.path.join(r, name)
        if os.path.isdir(p):
            files = [os.path.join(p, f) for f in sorted(os.listdir(p))
                     if os.path.splitext(f)[1].lower() in TEXT_EXT or f == "meta.json"]
            if files:
                out[name] = files
        elif os.path.splitext(name)[1].lower() in (".md", ".txt", ".vtt", ".srt"):
            out[os.path.splitext(name)[0]] = [p]
    return out


def _sig(p: str) -> str:
    st = os.stat(p)
    return f"{st.st_mtime_ns}:{st.st_size}"


def reindex(embed=None) -> dict:
    """Bring the index up to date: new and changed files are read, removed ones forgotten. Cheap when nothing changed."""
    embed = embed if embed is not None else embedder()
    stats = {"meetings": 0, "added": 0, "removed": 0}
    with _lock:
        con = connect()
        try:
            known = {r["path"]: r for r in con.execute("SELECT path, meeting, sig FROM docs")}
            seen: set[str] = set()
            for mid, files in _meeting_dirs().items():
                changed = False
                for p in files:
                    seen.add(p)
                    try:
                        sig = _sig(p)
                    except OSError:
                        continue
                    if p in known and known[p]["sig"] == sig:
                        continue
                    changed = True
                    _drop_doc(con, p)
                    if not p.endswith("meta.json"):
                        stats["added"] += _index_doc(con, mid, p, embed)
                    con.execute("INSERT OR REPLACE INTO docs VALUES (?,?,?)", (p, mid, sig))
                if changed or not con.execute("SELECT 1 FROM meetings WHERE id=?", (mid,)).fetchone():
                    _refresh_meeting(con, mid, files)
            for p in set(known) - seen:
                _drop_doc(con, p)
                con.execute("DELETE FROM docs WHERE path=?", (p,))
                stats["removed"] += 1
            live = {m for m in _meeting_dirs()}
            for (mid,) in con.execute("SELECT id FROM meetings").fetchall():
                if mid not in live:
                    con.execute("DELETE FROM meetings WHERE id=?", (mid,))
            stats["meetings"] = con.execute("SELECT COUNT(*) FROM meetings").fetchone()[0]
            con.commit()
        finally:
            con.close()
    return stats


def _drop_doc(con, path: str) -> None:
    ids = [r[0] for r in con.execute("SELECT id FROM chunks WHERE doc=?", (path,))]
    for i in ids:
        con.execute("DELETE FROM fts WHERE rowid=?", (i,))
        con.execute("DELETE FROM vecs WHERE chunk=?", (i,))
    con.execute("DELETE FROM chunks WHERE doc=?", (path,))


def _add_chunk(con, mid, doc, kind, section, ts, speaker, text, done=False) -> int:
    cur = con.execute("INSERT INTO chunks(meeting,doc,kind,section,ts,speaker,text,done) VALUES (?,?,?,?,?,?,?,?)",
                      (mid, doc, kind, section or "", ts, speaker or "", text, int(done)))
    con.execute("INSERT INTO fts(rowid,text,speaker,section) VALUES (?,?,?,?)", (cur.lastrowid, text, speaker or "", section or ""))
    return cur.lastrowid


def _index_doc(con, mid: str, path: str, embed) -> int:
    text = _read(path)
    ext = os.path.splitext(path)[1].lower()
    base = os.path.basename(path).lower()
    ids: list[tuple[int, str]] = []
    if base.startswith("notes") and ext == ".md":
        fm, items = parse_notes(text)
        head = str(fm.get("title") or "")
        for it in items:
            if head and head.lower() not in it["section"].lower():
                it["section"] = f"{head} / {it['section']}" if it["section"] else head
            kind = "action" if it["action"] else "decision" if DECISION_SECTION_RX.search(it["section"]) else "notes"
            ids.append((_add_chunk(con, mid, path, kind, it["section"], None, "", it["text"], it["done"]), it["text"]))
    else:
        for t in parse_transcript(text):
            ids.append((_add_chunk(con, mid, path, "transcript", "", t["ts"], t["speaker"], t["text"]), t["text"]))
    if embed and ids:
        try:
            for (cid, _), v in zip(ids, embed([t for _, t in ids])):
                con.execute("INSERT OR REPLACE INTO vecs VALUES (?,?)", (cid, _pack(v)))
        except Exception:  # noqa: BLE001  (a broken embedder must not break search)
            pass
    return len(ids)


def _refresh_meeting(con, mid: str, files: list[str]) -> None:
    meta: dict = {}
    for p in files:
        if p.endswith("meta.json"):
            try:
                meta.update(json.loads(_read(p)))
            except (OSError, ValueError):
                pass
    for p in files:
        if os.path.basename(p).lower().startswith("notes") and p.endswith(".md"):
            fm, _ = parse_notes(_read(p))
            for k, v in fm.items():
                meta.setdefault(k, v)
    title = str(meta.get("title") or re.sub(r"^\d{4}-\d{2}-\d{2}[T_ -]?(?:\d{2}[:\-]?\d{2})?[\s_-]*", "", mid).replace("-", " ").replace("_", " ").strip() or mid)
    start = None
    for k in ("start", "date", "when"):
        if meta.get(k):
            try:
                start = dt.datetime.fromisoformat(str(meta[k]).replace("Z", "")).timestamp()
                break
            except ValueError:
                pass
    if start is None:
        d = _date_from_name(mid)
        start = d.timestamp() if d else max((os.path.getmtime(p) for p in files if os.path.exists(p)), default=time.time())
    people = _people_from(meta.get("attendees") or meta.get("people") or meta.get("participants"))
    for r in con.execute("SELECT DISTINCT speaker FROM chunks WHERE meeting=? AND speaker<>''", (mid,)):
        if r[0].lower() not in {x.lower() for x in people}:
            people.append(r[0])
    con.execute("INSERT OR REPLACE INTO meetings VALUES (?,?,?,?)", (mid, title, start, json.dumps(people)))


def has_meetings() -> bool:
    try:
        reindex()
        with _lock:
            con = connect()
            try:
                return con.execute("SELECT 1 FROM meetings LIMIT 1").fetchone() is not None
            finally:
                con.close()
    except (sqlite3.Error, OSError):
        return False


# ================================================================ search

def _terms(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'-]*", text.lower()) if w not in STOP and len(w) > 1]


def _fts_query(terms: list[str], mode: str) -> str:
    q = [f'"{t.replace(chr(34), "")}"*' if len(t) > 2 else f'"{t}"' for t in terms]
    return (" AND " if mode == "and" else " OR ").join(q)


def fmt_ts(sec) -> str:
    if sec is None:
        return ""
    h, r = divmod(int(sec), 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def cite(hit: dict) -> str:
    d = dt.datetime.fromtimestamp(hit["start"]).strftime(win_store.tf("%-d %b %Y")) if hit.get("start") else ""
    parts = [hit["title"], d, fmt_ts(hit["ts"])]
    return " · ".join(p for p in parts if p)


def _snippet(text: str, terms: list[str], width: int = 190) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= width:
        return text
    low = text.lower()
    pos = min((low.find(t) for t in terms if low.find(t) >= 0), default=0)
    a = max(0, pos - width // 3)
    b = min(len(text), a + width)
    return ("…" if a else "") + text[a:b].strip() + ("…" if b < len(text) else "")


def search(topic: str, speaker: str = "", limit: int = 8, decision: bool = False, chronological: bool = False,
           embed=None) -> list[dict]:
    """Cited hits: [{text, snippet, title, start, ts, speaker, kind, section, meeting, score}]."""
    terms = _terms(topic)
    spk_terms = _terms(speaker)
    with _lock:
        con = connect()
        try:
            rows: list[sqlite3.Row] = []
            for mode in ("and", "or"):
                if not terms:
                    break
                sql = ("SELECT c.*, m.title, m.start, bm25(fts) AS rank FROM fts JOIN chunks c ON c.id = fts.rowid "
                       "JOIN meetings m ON m.id = c.meeting WHERE fts MATCH ? ")
                args: list = ["{text section} : (" + _fts_query(terms, mode) + ")"]
                if spk_terms:  # the person said it, or the notes name them
                    sql += "AND (c.speaker LIKE ? OR c.text LIKE ?) "
                    args += [f"%{speaker.strip()}%", f"%{spk_terms[0]}%"]
                rows = con.execute(sql + "ORDER BY rank LIMIT 200", args).fetchall()
                if rows:
                    break
            if not terms and spk_terms:  # "what did Priya say": everything by that speaker
                rows = con.execute("SELECT c.*, m.title, m.start, 0.0 AS rank FROM chunks c JOIN meetings m ON m.id=c.meeting "
                                   "WHERE c.speaker LIKE ? LIMIT 200", [f"%{speaker.strip()}%"]).fetchall()
            hits = []
            for r in rows:
                d = dict(r)
                score = r["rank"]  # bm25: more negative is better
                if decision and (r["kind"] == "decision" or DECISION_RX.search(r["text"])):
                    score -= 3.0
                d["score"], d["snippet"] = score, _snippet(r["text"], terms)
                hits.append(d)
            emb = embed if embed is not None else embedder()
            if emb and hits and terms:
                hits = _rerank(con, hits, topic, emb)
        finally:
            con.close()
    if chronological:
        hits.sort(key=lambda h: (h["start"] or 0, h["ts"] if h["ts"] is not None else -1))
    else:
        hits.sort(key=lambda h: h["score"])
    return hits[:limit]


def _rerank(con, hits: list[dict], query: str, emb) -> list[dict]:
    try:
        qv = emb([query])[0]
        sims = {}
        for h in hits:
            row = con.execute("SELECT v FROM vecs WHERE chunk=?", (h["id"],)).fetchone()
            if row:
                sims[h["id"]] = _cos(qv, _unpack(row[0]))
        for h in hits:
            h["score"] -= 4.0 * sims.get(h["id"], 0.0)  # a close meaning counts like a strong keyword match
    except Exception:  # noqa: BLE001
        pass
    return hits


# ================================================================ questions

_NAME = r"([A-Za-z][\w.'-]*(?:\s+[A-Z][\w.'-]*)?)"
ASK_RXS = [
    ("decide", re.compile(r"^what (?:did|have) (?:we|i|you|they|the team)\s+(?:all\s+)?(?:decide|decided|agree|agreed|conclude|settle|settled)(?: on| about| upon)?\s+(.+?)\??$", re.I)),
    ("every", re.compile(r"^(?:every|each) time\s+" + _NAME + r"\s+(?:mention(?:ed)?|said|say|talk(?:ed)? about|brought up|raised|discuss(?:ed)?)\s+(.+?)\??$", re.I)),
    ("when", re.compile(r"^when did\s+" + _NAME + r"\s+(?:mention|say|talk about|bring up|raise|discuss)\s+(.+?)\??$", re.I)),
    ("said", re.compile(r"^what did\s+" + _NAME + r"\s+(?:say|mention|think|decide) (?:about|on|regarding)\s+(.+?)\??$", re.I)),
    ("search", re.compile(r"^(?:search|find|look up|look through|dig up)\s+(?:my |the |our )?(?:past )?(?:meetings?|meeting notes|transcripts?)\s*(?:for|about|on)?\s+(.+?)\??$", re.I)),
    ("search", re.compile(r"^(?:what|where) (?:was|were|have we) (?:said|discussed|talked about|covered)\s+(?:about|on|regarding)\s+(.+?)\s+(?:in|across)\s+(?:my |our |the |past )?(?:meetings?|notes)\??$", re.I)),
]
BRIEF_RX = re.compile(r"^(?:brief me|give me a (?:pre-?meeting )?brief(?:ing)?|prep(?:are)? me|get me ready|pre-?meeting brief(?:ing)?)"
                      r"(?: (?:for|on|before))?(?: my| the)?\s*(?:next )?(?:meeting|call|event|appointment)?\s*\??$", re.I)
PRONOUNS = {"we", "i", "you", "they", "he", "she", "someone", "anyone", "everyone", "who"}


def parse_question(text: str) -> dict | None:
    t = re.sub(r"\s+", " ", text.strip()).rstrip("?.! ")
    if BRIEF_RX.match(t):
        return {"kind": "brief"}
    for kind, rx in ASK_RXS:
        m = rx.match(t)
        if not m:
            continue
        g = m.groups()
        if kind in ("every", "when", "said"):
            if g[0].lower() in PRONOUNS:
                continue
            return {"kind": kind, "speaker": g[0].strip(), "topic": g[1].strip()}
        return {"kind": kind, "speaker": "", "topic": g[0].strip()}
    return None


def ask(question: str, limit: int = 6, embed=None) -> dict:
    """An answer card, with the meeting and the timestamp for every line."""
    q = parse_question(question) or {"kind": "search", "speaker": "", "topic": question}
    reindex(embed)
    kind, topic, who = q["kind"], q.get("topic", ""), q.get("speaker", "")
    hits = search(topic, who, limit=limit, decision=kind == "decide", chronological=kind in ("every", "when"), embed=embed)
    label = topic.strip() or who
    if not hits:
        return {"say": f"I found nothing about {label} in your meetings",
                "card": {"type": "info", "icon": "search_off", "title": "No match", "text": f"Nothing about {label} in your meeting notes or transcripts"}}
    items = []
    for h in hits:
        who_s = f"{h['speaker']}: " if h["speaker"] else ""
        items.append(f"{who_s}{h['snippet']}  ({cite(h)})")
    n = len(hits)
    if kind == "decide":
        top = hits[0]
        say = f"{cite(top)}: {top['snippet']}"
    elif kind in ("every", "when", "said"):
        say = f"{who} came back to {topic} {n} time{'s' if n != 1 else ''}, most recently {cite(hits[-1] if kind != 'said' else hits[0])}"
    else:
        say = f"{n} match{'es' if n != 1 else ''} about {topic}, best in {hits[0]['title']}"
    title = {"decide": f"Decided: {topic}", "every": f"{who} on {topic}", "when": f"{who} on {topic}", "said": f"{who} on {topic}"}.get(kind, f"Meetings: {topic}")
    return {"say": say[:300], "hits": hits,
            "card": {"type": "notes", "icon": "forum", "title": f"{title} · {n}", "items": items}}


# ================================================================ briefing

def _names(p: dict | str) -> set[str]:
    """The lowercase name tokens and email local part we can match a person on."""
    if isinstance(p, str):
        name, email = p, ""
    else:
        name, email = p.get("name", ""), p.get("email", "")
    out = {w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) > 1}
    if email:
        local = email.split("@")[0].lower()
        out |= {w for w in re.split(r"[._+-]", local) if len(w) > 1}
    return out


def _same_person(a: dict | str, b: dict | str) -> bool:
    na, nb = _names(a), _names(b)
    if not na or not nb:
        return False
    if isinstance(a, dict) and isinstance(b, dict) and a.get("email") and a["email"].lower() == b.get("email", "").lower():
        return True
    if len(na) == 1 or len(nb) == 1:  # "Priya" matches "Priya Shah"
        return bool(na & nb)
    return len(na & nb) >= 2


def briefing_for(event: dict, now: dt.datetime | None = None, max_past: int = 3) -> dict:
    """Everything useful before this calendar event, from the calendar and the archive."""
    now = now or dt.datetime.now()
    reindex()
    me = (memory.slot("my_name") or "").lower()
    guests = [a for a in event.get("attendees", []) if not (me and me in a.get("name", "").lower())]
    agenda = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", ln).strip() for ln in (event.get("description") or "").split("\n")
              if ln.strip() and not re.match(r"(?i)^\s*(https?://|join |meeting id|passcode|dial|-::~)", ln)][:6]
    past: list[dict] = []
    actions: list[dict] = []
    with _lock:
        con = connect()
        try:
            rows = con.execute("SELECT * FROM meetings WHERE start < ? ORDER BY start DESC", (now.timestamp(),)).fetchall()
            title_words = _terms(event.get("title", ""))
            for r in rows:
                people = json.loads(r["people"] or "[]")
                shared = [g["name"] for g in guests if any(_same_person(g, p) for p in people)]
                same_title = bool(title_words) and set(title_words) <= set(_terms(r["title"]))
                if shared or same_title:
                    past.append({"id": r["id"], "title": r["title"], "start": r["start"], "shared": shared, "same_title": same_title})
            past.sort(key=lambda m: (not m["same_title"], -len(m["shared"]), -m["start"]))
            past = sorted(past[:max_past], key=lambda m: -m["start"])
            for r in rows:
                for c in con.execute("SELECT * FROM chunks WHERE meeting=? AND kind='action' AND done=0", (r["id"],)):
                    who = [g["name"] for g in guests if any(w in re.findall(r"[a-z0-9]+", c["text"].lower()) for w in _names(g) if len(w) > 2)]
                    if who:
                        actions.append({"person": who[0], "text": re.sub(r"^\W*" + re.escape(who[0].split()[0]) + r"\W+", "", c["text"], flags=re.I),
                                        "meeting": r["title"], "start": r["start"]})
            for m in past:
                m["notes"] = [c["text"] for c in con.execute(
                    "SELECT text FROM chunks WHERE meeting=? AND kind IN ('decision','notes') ORDER BY (kind='decision') DESC, id LIMIT 2", (m["id"],))]
        finally:
            con.close()
    return {"title": event.get("title", ""), "start": event.get("start"), "where": event.get("where", ""),
            "attendees": [g["name"] for g in guests], "agenda": agenda, "past": past, "actions": actions[:6]}


def briefing_card(b: dict, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    items: list[str] = []
    if b["attendees"]:
        items.append("With: " + ", ".join(b["attendees"][:8]) + (f" +{len(b['attendees']) - 8}" if len(b["attendees"]) > 8 else ""))
    if b["agenda"]:
        items.append("Agenda: " + " · ".join(b["agenda"]))
    for m in b["past"]:
        d = dt.datetime.fromtimestamp(m["start"]).strftime(win_store.tf("%-d %b"))
        why = "same meeting" if m["same_title"] else "with " + ", ".join(m["shared"][:3])
        note = f": {_snippet(m['notes'][0], [], 140)}" if m.get("notes") else ""
        items.append(f"Last time ({d}, {m['title']}, {why}){note}")
    for a in b["actions"]:
        items.append(f"Open: {a['person']}, {a['text']}  ({a['meeting']}, {dt.datetime.fromtimestamp(a['start']).strftime(win_store.tf('%-d %b'))})")
    if not (b["past"] or b["actions"]):
        items.append("No earlier meetings with these people in your archive")
    mins = int((b["start"] - now).total_seconds() // 60) if b.get("start") else 0
    when = "now" if mins <= 0 else f"in {mins} min"
    return {"type": "notes", "icon": "event_upcoming", "title": f"{b['title']} · {when}", "items": items}


def brief_next(now: dt.datetime | None = None) -> dict:
    """'brief me for my next meeting' (raises integrations.NotSetUp when no calendar is connected)."""
    now = now or dt.datetime.now()
    evs = [x for x in integrations.events(now - dt.timedelta(minutes=10), now + dt.timedelta(days=14))
           if not x["all_day"] and x["end"] > now]
    if not evs:
        return {"say": "Nothing coming up in the next two weeks"}
    b = briefing_for(evs[0], now)
    card = briefing_card(b, now)
    return {"say": f"{b['title']} {card['title'].split(' · ')[-1]}" + (f", with {', '.join(b['attendees'][:3])}" if b["attendees"] else ""),
            "card": card}


def handle(a: dict) -> dict:
    """The quick.py hook for the two instant commands."""
    if a["do"] == "meeting_brief":
        return brief_next()
    return ask(a["q"])


# ================================================================ the clock: reindex and fire briefings

class Watcher(threading.Thread):
    """Every half minute: pick up new meeting files, and 5 minutes before a calendar event show its briefing card."""

    def __init__(self, emit, cfg: dict | None = None, interval: float = 30.0):
        super().__init__(daemon=True, name="meeting-archive")
        cfg = cfg or {}
        self.emit, self.interval = emit, interval
        self.lead = float(cfg.get("meeting_brief_minutes", 5))
        self.enabled = cfg.get("meeting_briefing", True) is not False
        self.fired: set[tuple] = set()

    def tick(self, now: dt.datetime | None = None) -> int:
        now = now or dt.datetime.now()
        try:
            reindex()
        except (OSError, sqlite3.Error):
            pass
        if not self.enabled:
            return 0
        try:
            evs = integrations.events(now, now + dt.timedelta(minutes=self.lead + 1))
        except Exception:  # noqa: BLE001  (no calendar yet, offline: stay quiet)
            return 0
        n = 0
        for e in evs:
            key = (e["title"], e["start"])
            lead = (e["start"] - now).total_seconds()
            if e["all_day"] or key in self.fired or not 0 < lead <= self.lead * 60:
                continue
            self.fired.add(key)
            try:
                self.emit("card", briefing_card(briefing_for(e, now), now))
                n += 1
            except Exception:  # noqa: BLE001
                pass
        return n

    def run(self) -> None:
        while True:
            self.tick()
            time.sleep(self.interval)


def start_watcher(emit, cfg: dict | None = None) -> Watcher:
    w = Watcher(emit, cfg)
    w.start()
    return w
