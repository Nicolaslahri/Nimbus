"""Screen to Anki flashcards: "make flashcards from this".

Reads the current page (browser extension text, or OCR of a screenshot for slides and PDF pages), asks the model for
question/answer and cloze cards (with a plain no-AI fallback), drops cards it has already made, then pushes them to
AnkiConnect (localhost:8765). With Anki closed it writes a CSV and a .apkg file instead.

Everything outside this file is passed in (the model call, the screenshot, the page text), so the tests need no
Anki, no screen and no AI. Standard library only.
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

DEFAULT_DECK = "Nimbus"
ANKI_URL = "http://127.0.0.1:8765"
MAX_CARDS = 20
MAX_SOURCE = 12000  # characters of page text sent to the model


class FlashcardError(Exception):
    """A problem worth saying to the user in one sentence."""


# ================================================================ understanding the request

_NUMBERS = {"a few": 5, "a couple": 2, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20}
_NOUN = r"(?:anki\s+)?(?:flash\s?cards?|anki\s+cards?|study\s+cards?|cloze(?:\s+cards?|\s+deletions?)?)"
_TRIGGER = re.compile(
    r"^(?:(?:please|can you|could you|now|also|and)\s+)*(?:make|create|generate|build|write|add|turn|convert|give me|get me)\s+"
    r"(?:me\s+)?(?:(?:some|a few|a couple of|\d+|" + "|".join(k for k in _NUMBERS if k != "a few" and k != "a couple") + r")\s+)?"
    r".*?\b" + _NOUN + r"\b|^flash\s?card\s+(?:this|that|these|the)\b|^(?:anki|flashcard)\s+(?:this|that)\b"
    r"|^turn\s+(?:this|that|these|the\s+\w+)\b.*\b(?:into|to)\s+(?:anki\s+)?(?:flash\s?cards?|cards)\b", re.I)
_SOURCE = re.compile(r"\b(?:from|of|for|out of|using|based on|on)\s+(?:this|that|these|the|current|what(?:'s| is))\b"
                     r"(?:\s+(?:current|open|selected|highlighted))?(?:\s+(?:slide|page|pdf|article|screen|tab|site|"
                     r"website|text|selection|lecture|chapter|document|paper|notes?))?(?:\s+(?:here|on (?:my )?screen))?", re.I)
_DECK = re.compile(r"\b(?:(?:in|into|to|for|under|on)\s+(?:the\s+|my\s+|a\s+)?(?:new\s+)?(?:deck\s+(?:called|named)?\s*|"
                   r"(?:called|named)\s+)?|(?:called|named)\s+)([\w][\w .&'+:#-]*?)(?:\s+deck)?\s*$", re.I)
_DECK_WORD = re.compile(r"\bdeck\s+(?:called\s+|named\s+)?([\w][\w .&'+:#-]*?)\s*$", re.I)


def _clean_deck(name: str) -> str:
    name = re.sub(r"\s+", " ", name.replace(" colon colon ", "::")).strip(" .,:;!?\"'")
    name = re.sub(r"^(?:the|my|a)\s+", "", name, flags=re.I)
    name = re.sub(r"\s+deck$", "", name, flags=re.I)
    if not name or re.fullmatch(r"(?:this|that|it|them|here|anki|screen|page)", name, re.I):
        return ""
    return name.title() if name == name.lower() else name  # speech arrives in lower case


def match(text: str):
    """(label, action) for "make flashcards from this [in deck Biology]", else None."""
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!]?\s+", "", text.strip(), flags=re.I).rstrip(".!?").strip()
    if not t or not _TRIGGER.search(t):
        return None
    low = t.lower()
    rest = _SOURCE.sub(" ", re.sub(r"^.*?\b" + _NOUN + r"\b", " ", t, count=1, flags=re.I))
    m = _DECK_WORD.search(rest) or _DECK.search(rest)
    deck = _clean_deck(m.group(1)) if m else ""
    n = None
    d = re.search(r"\b(\d{1,2})\b", low)
    if d:
        n = int(d.group(1))
    else:
        for word, v in sorted(_NUMBERS.items(), key=lambda kv: -len(kv[0])):
            if re.search(rf"\b{word}\s+(?:\w+\s+)?(?:flash|anki|cloze|card|study)", low):
                n = v
                break
    kinds = "both"
    if re.search(r"\bcloze\b|\bfill (?:in )?the blank", low):
        kinds = "cloze"
    elif re.search(r"\bq(?:uestion)?s?\s*(?:and|&|/)\s*a(?:nswers?)?\b|\bquestion and answer|\bbasic\b|\bfront and back", low):
        kinds = "basic"
    action = {"do": "flashcards", "deck": deck, "kinds": kinds}
    if n:
        action["max"] = max(1, min(MAX_CARDS, n))
    return (f"Flashcards for {deck}" if deck else "Making flashcards"), action


# ================================================================ cards

PROMPT = """You turn study material into Anki flashcards. You get JSON with "text" (what is on the user's screen, maybe \
messy OCR), optional "title", "max_cards" and "kinds" ("both", "basic" or "cloze"). Make good cards: one fact per \
card, short, testable, self-contained (a card must make sense without the page), in the language of the text. Skip \
navigation, ads, page numbers and filler. Use two kinds: {"type":"basic","front":"question","back":"answer"} and \
{"type":"cloze","text":"A sentence with {{c1::the hidden words}} in it."} (cloze numbers start at c1, hide a key term, \
never a whole sentence). Reply with ONE JSON object: {"cards":[...]} and nothing else."""

_CLOZE = re.compile(r"\{\{c(\d+)::(.+?)(?:::(.+?))?\}\}", re.S)


def user_message(text: str, max_cards: int = 10, kinds: str = "both", title: str = "") -> str:
    note = {"text": text[:MAX_SOURCE], "max_cards": max_cards, "kinds": kinds}
    if title:
        note["title"] = title
    return json.dumps(note, ensure_ascii=False)


def _norm(s: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = _CLOZE.sub(lambda m: m.group(2), s)
    return re.sub(r"[^\w]+", " ", s.lower()).strip()


def card_key(card: dict) -> str:
    """The identity of a card: its visible question text, so rewording the hidden part or the cloze number is no new card."""
    base = card["text"] if card["type"] == "cloze" else card["front"]
    return hashlib.sha1(_norm(base).encode()).hexdigest()[:16]


def _text(v) -> str:
    return re.sub(r"[ \t]+", " ", re.sub(r"\s*\n\s*", "\n", str(v or ""))).strip()


def valid_cards(raw, kinds: str = "both", limit: int = MAX_CARDS) -> list[dict]:
    """Keep only well-formed cards, drop repeats inside the batch."""
    out, seen = [], set()
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        typ = str(c.get("type") or ("cloze" if c.get("text") else "basic")).lower()
        if typ == "cloze":
            text = _text(c.get("text") or c.get("front"))
            if kinds == "basic" or not _CLOZE.search(text) or len(_norm(text)) < 8:
                continue
            card = {"type": "cloze", "text": text[:600]}
        else:
            front, back = _text(c.get("front") or c.get("question") or c.get("q")), _text(c.get("back") or c.get("answer") or c.get("a"))
            if kinds == "cloze" or len(front) < 4 or not back or _norm(front) == _norm(back):
                continue
            card = {"type": "basic", "front": front[:400], "back": back[:800]}
        key = card_key(card)
        if key in seen:
            continue
        seen.add(key)
        out.append(card)
        if len(out) >= limit:
            break
    return out


def parse_cards(reply, kinds: str = "both", limit: int = MAX_CARDS) -> list[dict]:
    """Cards from a model reply: a dict, a JSON string, or JSON buried in prose."""
    if isinstance(reply, str):
        m = re.search(r"\{.*\}|\[.*\]", reply, re.S)
        try:
            reply = json.loads(m.group(0)) if m else None
        except ValueError:
            reply = None
    if isinstance(reply, dict):
        reply = reply.get("cards")
    return valid_cards(reply, kinds, limit)


_STOP = set("""about above after again against because before being below between both could during each from further
having their there these those through under until where which while would should other might shall every""".split())
_DEF = re.compile(r"^(?P<term>[A-Z0-9][^,;:.]{1,70}?)\s+(?:is|are|means|refers to|was|were|is defined as|is called)\s+(?P<def>.{12,})$")


def heuristic_cards(text: str, kinds: str = "both", limit: int = 10) -> list[dict]:
    """No-AI fallback: definitions become question cards, other facts become a cloze on their longest unusual word."""
    flat = re.sub(r"[ \t]+", " ", text.replace("\r", ""))
    sentences = []
    for chunk in re.split(r"\n{2,}|\n(?=[•\-*\u2022])|(?<=[.!?])\s+", flat):
        s = re.sub(r"^[•\-*\u2022\d.)\s]+", "", chunk.replace("\n", " ")).strip()
        if 25 <= len(s) <= 260 and len(s.split()) >= 5 and not re.search(r"https?://|©|\bcookie", s, re.I):
            sentences.append(s.rstrip("."))
    cards = []
    for s in sentences:
        m = _DEF.match(s)
        if m and kinds != "cloze":
            cards.append({"type": "basic", "front": f"What {'is' if not m['term'].endswith('s') else 'are'} {m['term']}?",
                          "back": m["def"][0].upper() + m["def"][1:] + "."})
            continue
        if kinds == "basic":
            continue
        words = [w for w in re.findall(r"[A-Za-z][\w'-]{5,}", s) if w.lower() not in _STOP]
        if not words:
            continue
        pick = max(words, key=lambda w: (w[0].isupper() and not s.startswith(w), len(w)))
        cards.append({"type": "cloze", "text": s.replace(pick, "{{c1::" + pick + "}}", 1) + "."})
    return valid_cards(cards, kinds, limit)


def generate(text: str, llm=None, kinds: str = "both", max_cards: int = 10, title: str = "") -> tuple[list[dict], str]:
    """(cards, how). `llm(user_message) -> dict|str` is the model; any failure drops to the plain fallback."""
    text = text.strip()
    if len(text) < 20:
        raise FlashcardError("There is not enough text there to make cards from.")
    if llm:
        try:
            cards = parse_cards(llm(user_message(text, max_cards, kinds, title)), kinds, max_cards)
            if cards:
                return cards, "ai"
        except Exception:  # noqa: BLE001
            pass
    return heuristic_cards(text, kinds, max_cards), "plain"


# ================================================================ remembering what was made

class Ledger:
    """Cards already made, by deck: JSON in the Nimbus config folder. Keys are hashes, no card text is kept."""

    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(CONFIG_DIR, "flashcards.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self.decks = {k: set(v) for k, v in data.get("decks", {}).items()}
        except (OSError, ValueError, AttributeError):
            self.decks = {}

    def seen(self, deck: str, card: dict) -> bool:
        return card_key(card) in self.decks.get(deck.lower(), ())

    def add(self, deck: str, cards: list[dict]) -> None:
        self.decks.setdefault(deck.lower(), set()).update(card_key(c) for c in cards)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"decks": {k: sorted(v) for k, v in self.decks.items()}}, f)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)


# ================================================================ AnkiConnect

class AnkiConnect:
    """The AnkiConnect add-on's HTTP API (https://foosoft.net/projects/anki-connect/)."""

    def __init__(self, url: str = ANKI_URL, key: str = "", timeout: float = 8):
        self.url, self.key, self.timeout = url, key, timeout

    def call(self, action: str, timeout: float | None = None, **params):
        body = {"action": action, "version": 6, "params": params}
        if self.key:
            body["key"] = self.key
        req = urllib.request.Request(self.url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:  # noqa: S310
            reply = json.loads(r.read().decode("utf-8"))
        if reply.get("error"):
            raise FlashcardError("Anki said: " + str(reply["error"]))
        return reply.get("result")

    def up(self) -> bool:
        try:
            return bool(self.call("version", timeout=1.5))
        except (OSError, ValueError, FlashcardError):
            return False

    def notes(self, deck: str, cards: list[dict]) -> list[dict]:
        out = []
        for c in cards:
            if c["type"] == "cloze":
                out.append({"deckName": deck, "modelName": "Cloze", "fields": {"Text": _field(c["text"])},
                            "tags": ["nimbus"]})
            else:
                out.append({"deckName": deck, "modelName": "Basic",
                            "fields": {"Front": _field(c["front"]), "Back": _field(c["back"])}, "tags": ["nimbus"]})
        return out

    def push(self, deck: str, cards: list[dict]) -> tuple[list[dict], list[dict]]:
        """(added, duplicates). Anki is the final say on duplicates, so a card made in another session is skipped too."""
        self.call("createDeck", deck=deck)
        notes = self.notes(deck, cards)
        for n in notes:
            n["options"] = {"allowDuplicate": False, "duplicateScope": "deck"}
        can = self.call("canAddNotes", notes=notes)
        todo = [(c, n) for c, n, ok in zip(cards, notes, can) if ok]
        dupes = [c for c, ok in zip(cards, can) if not ok]
        if todo:
            ids = self.call("addNotes", timeout=30, notes=[n for _, n in todo])
            added = []
            for (c, _), nid in zip(todo, ids):
                (added if nid else dupes).append(c)
        else:
            added = []
        return added, dupes


def _field(s: str) -> str:
    return html.escape(s, quote=False).replace("\n", "<br>")


# ================================================================ files when Anki is not running

def export_dir() -> str:
    docs = os.path.join(HOME, "Documents")
    return os.path.join(docs if os.path.isdir(docs) else HOME, "Nimbus", "Flashcards")


def _slug(deck: str) -> str:
    return re.sub(r"[^\w.-]+", "-", deck).strip("-")[:40] or "cards"


def write_csv(path: str, deck: str, cards: list[dict]) -> None:
    """One file Anki imports directly (File > Import, Anki 2.1.54+): each row names its note type and deck."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("#separator:Comma\n#html:true\n#notetype column:1\n#deck column:2\n#tags column:5\n")
        w = csv.writer(f)
        for c in cards:
            if c["type"] == "cloze":
                w.writerow(["Cloze", deck, _field(c["text"]), "", "nimbus"])
            else:
                w.writerow(["Basic", deck, _field(c["front"]), _field(c["back"]), "nimbus"])


_CSS = ".card{font-family:arial;font-size:20px;text-align:center;color:black;background-color:white}.cloze{font-weight:bold;color:blue}"


def _model(mid: int, name: str, cloze: bool) -> dict:
    flds = ["Text", "Back Extra"] if cloze else ["Front", "Back"]
    tm = ({"name": "Cloze", "qfmt": "{{cloze:Text}}", "afmt": "{{cloze:Text}}<br>{{Back Extra}}"} if cloze else
          {"name": "Card 1", "qfmt": "{{Front}}", "afmt": "{{FrontSide}}<hr id=answer>{{Back}}"})
    return {"id": mid, "name": name, "type": 1 if cloze else 0, "mod": 0, "usn": -1, "sortf": 0, "did": 1,
            "tags": [], "vers": [], "css": _CSS, "latexPre": "", "latexPost": "", "req": [[0, "any", [0]]],
            "flds": [{"name": n, "ord": i, "sticky": False, "rtl": False, "font": "Arial", "size": 20, "media": []}
                     for i, n in enumerate(flds)],
            "tmpls": [{**tm, "ord": 0, "bqfmt": "", "bafmt": "", "did": None, "bfont": "", "bsize": 0}]}


def write_apkg(path: str, deck: str, cards: list[dict]) -> None:
    """A minimal Anki package (legacy collection format, which every Anki version imports)."""
    now = int(time.time())
    deck_id = int(hashlib.sha1(deck.lower().encode()).hexdigest()[:10], 16)
    basic_id, cloze_id = 1607392319001, 1607392319002
    decks = {"1": {"id": 1, "name": "Default", "mod": now, "usn": -1, "desc": "", "dyn": 0, "conf": 1, "collapsed": False,
                   "lrnToday": [0, 0], "newToday": [0, 0], "revToday": [0, 0], "timeToday": [0, 0], "extendNew": 10,
                   "extendRev": 50},
             str(deck_id): {"id": deck_id, "name": deck, "mod": now, "usn": -1, "desc": "", "dyn": 0, "conf": 1,
                            "collapsed": False, "lrnToday": [0, 0], "newToday": [0, 0], "revToday": [0, 0],
                            "timeToday": [0, 0], "extendNew": 10, "extendRev": 50}}
    dconf = {"1": {"id": 1, "name": "Default", "mod": 0, "usn": -1, "maxTaken": 60, "autoplay": True, "timer": 0,
                   "replayq": True, "dyn": False,
                   "new": {"bury": True, "delays": [1, 10], "initialFactor": 2500, "ints": [1, 4, 7], "order": 1,
                           "perDay": 20, "separate": True},
                   "lapse": {"delays": [10], "leechAction": 0, "leechFails": 8, "minInt": 1, "mult": 0},
                   "rev": {"bury": True, "ease4": 1.3, "fuzz": 0.05, "ivlFct": 1, "maxIvl": 36500, "minSpace": 1,
                           "perDay": 200}}}
    conf = {"activeDecks": [1], "curDeck": 1, "newSpread": 0, "collapseTime": 1200, "timeLim": 0, "estTimes": True,
            "dueCounts": True, "curModel": str(basic_id), "nextPos": 1, "sortType": "noteFld", "sortBackwards": False,
            "addToCur": True}
    work = tempfile.mkdtemp(prefix="nimbus-apkg-")
    try:
        db_path = os.path.join(work, "collection.anki2")
        db = sqlite3.connect(db_path)
        db.executescript("""
            create table col (id integer primary key, crt integer not null, mod integer not null, scm integer not null,
              ver integer not null, dty integer not null, usn integer not null, ls integer not null, conf text not null,
              models text not null, decks text not null, dconf text not null, tags text not null);
            create table notes (id integer primary key, guid text not null, mid integer not null, mod integer not null,
              usn integer not null, tags text not null, flds text not null, sfld integer not null, csum integer not null,
              flags integer not null, data text not null);
            create table cards (id integer primary key, nid integer not null, did integer not null, ord integer not null,
              mod integer not null, usn integer not null, type integer not null, queue integer not null,
              due integer not null, ivl integer not null, factor integer not null, reps integer not null,
              lapses integer not null, left integer not null, odue integer not null, odid integer not null,
              flags integer not null, data text not null);
            create table revlog (id integer primary key, cid integer not null, usn integer not null, ease integer not null,
              ivl integer not null, lastIvl integer not null, factor integer not null, time integer not null,
              type integer not null);
            create table graves (usn integer not null, oid integer not null, type integer not null);
            create index ix_notes_usn on notes (usn); create index ix_cards_usn on cards (usn);
            create index ix_cards_nid on cards (nid); create index ix_cards_sched on cards (did, queue, due);
            create index ix_notes_csum on notes (csum);""")
        models = {str(basic_id): _model(basic_id, "Basic", False), str(cloze_id): _model(cloze_id, "Cloze", True)}
        db.execute("insert into col values (1,?,?,?,11,0,0,0,?,?,?,?,'{}')",
                   (now // 86400 * 86400, now * 1000, now * 1000, json.dumps(conf), json.dumps(models),
                    json.dumps(decks), json.dumps(dconf)))
        nid = now * 1000
        cid = nid
        for pos, c in enumerate(cards):
            nid += 1
            if c["type"] == "cloze":
                flds = [_field(c["text"]), ""]
                mid, ords = cloze_id, sorted({int(n) - 1 for n in re.findall(r"\{\{c(\d+)::", c["text"])}) or [0]
            else:
                flds, mid, ords = [_field(c["front"]), _field(c["back"])], basic_id, [0]
            sfld = re.sub(r"<[^>]+>", "", flds[0])
            db.execute("insert into notes values (?,?,?,?,-1,?,?,?,?,0,'')",
                       (nid, card_key(c) + hashlib.sha1(deck.encode()).hexdigest()[:6], mid, now, " nimbus ",
                        "\x1f".join(flds), sfld, int(hashlib.sha1(sfld.encode()).hexdigest()[:8], 16)))
            for o in ords:
                cid += 1
                db.execute("insert into cards values (?,?,?,?,?,-1,0,0,?,0,0,0,0,0,0,0,0,'')",
                           (cid, nid, deck_id, o, now, pos + 1))
        db.commit()
        db.close()
        tmp = path + ".part"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(db_path, "collection.anki2")
            z.writestr("media", "{}")
        os.replace(tmp, path)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def export(deck: str, cards: list[dict], folder: str | None = None) -> dict:
    folder = folder or export_dir()
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"{_slug(deck)}-{time.strftime('%Y%m%d-%H%M%S')}")
    write_csv(base + ".csv", deck, cards)
    write_apkg(base + ".apkg", deck, cards)
    return {"csv": base + ".csv", "apkg": base + ".apkg"}


# ================================================================ reading the screen

def _tesseract() -> str | None:
    exe = shutil.which("tesseract")
    if not exe and WIN:
        for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
            if os.path.exists(p):
                return p
    return exe


def ocr_image(path: str) -> str:
    exe = _tesseract()
    if not exe:
        hint = ("install it with winget install UB-Mannheim.TesseractOCR" if WIN else
                "install tesseract (brew install tesseract on a Mac, your package manager on Linux)")
        raise FlashcardError("I need Tesseract to read the screen, " + hint + ". In a browser with the extension I can read the page directly.")
    p = subprocess.run([exe, path, "stdout", "--psm", "3"], capture_output=True, text=True, timeout=60,
                       creationflags=0x08000000 if WIN else 0, encoding="utf-8")
    return p.stdout


def capture_window(path: str) -> bool:
    """A screenshot of the active window (Windows, Hyprland, other Linux, macOS). False when no tool worked."""
    try:
        if WIN:
            import winsys
            winsys.capture("window").save(path)
        elif sys.platform == "darwin":
            subprocess.run(["screencapture", "-x", path], timeout=15)
        elif shutil.which("grim"):
            geo = None
            if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
                w = json.loads(subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True, text=True,
                                              timeout=4, encoding="utf-8").stdout or "{}")
                if w.get("at"):
                    geo = f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}"
            subprocess.run(["grim", *(["-g", geo] if geo else []), path], timeout=15)
        elif shutil.which("spectacle"):
            subprocess.run(["spectacle", "-b", "-n", "-a", "-o", path], timeout=30)
        elif shutil.which("gnome-screenshot"):
            subprocess.run(["gnome-screenshot", "-w", "-f", path], timeout=30)
        elif shutil.which("scrot"):
            subprocess.run(["scrot", "-u", path], timeout=30)
    except (OSError, subprocess.SubprocessError, ImportError):
        return False
    return os.path.exists(path) and os.path.getsize(path) > 0


def read_screen(page=None, capture=capture_window, ocr=ocr_image) -> tuple[str, str]:
    """(text, title). `page()` returns the browser extension's {"text", "selection", "title"} or raises; if it gives
    nothing (a PDF tab, a slide viewer, no extension) the active window is photographed and read by OCR."""
    if page:
        try:
            got = page() or {}
            text = (got.get("selection") or "").strip()
            if len(text) < 40:
                text = (got.get("text") or "").strip()
            if len(text) >= 40:
                return text, str(got.get("title") or "")
        except Exception:  # noqa: BLE001
            pass
    tmp = tempfile.mkdtemp(prefix="nimbus-cards-")
    try:
        shot = os.path.join(tmp, "screen.png")
        if not capture(shot):
            raise FlashcardError("I could not take a screenshot to read.")
        return "\n".join(ln for ln in ocr(shot).splitlines() if len(ln.strip()) > 2), ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ================================================================ the whole job

def make_cards(text: str, deck: str = "", llm=None, kinds: str = "both", max_cards: int = 10, title: str = "",
               anki: AnkiConnect | None = None, ledger: Ledger | None = None, folder: str | None = None) -> dict:
    """Generate cards from `text`, skip ones already made for this deck, push to Anki or write files.
    Returns {"say", "deck", "added", "duplicates", "where", "files", "how"}."""
    deck = deck.strip() or DEFAULT_DECK
    anki, ledger = anki or AnkiConnect(), ledger or Ledger()
    cards, how = generate(text, llm, kinds, max_cards, title)
    fresh = [c for c in cards if not ledger.seen(deck, c)]
    skipped = len(cards) - len(fresh)
    res = {"deck": deck, "added": 0, "duplicates": skipped, "where": "none", "files": {}, "how": how}
    if not fresh:
        res["say"] = f"Those cards are already in {deck}." if cards else "I could not find anything worth a card."
        return res
    where, note = "files", ""
    if anki.up():
        try:
            added, dupes = anki.push(deck, fresh)
            ledger.add(deck, added + dupes)  # a card Anki already had counts as made
            res.update(added=len(added), duplicates=skipped + len(dupes), where="anki")
            res["say"] = (f"Added {len(added)} card{'s' if len(added) != 1 else ''} to {deck} in Anki"
                          + (f", skipped {res['duplicates']} you already have." if res["duplicates"] else "."))
            if not added:
                res["say"] = f"Anki already has all of those in {deck}."
            return res
        except (OSError, ValueError, FlashcardError) as e:
            note = f" Anki did not take them ({e})."
    files = export(deck, fresh, folder)
    ledger.add(deck, fresh)
    res.update(added=len(fresh), where=where, files=files)
    res["say"] = (f"Anki is not running, so I saved {len(fresh)} card{'s' if len(fresh) != 1 else ''} for {deck} to "
                  f"{os.path.basename(files['apkg'])}. Open it, or import the CSV.") if not note else \
        f"Saved {len(fresh)} cards for {deck} to {os.path.basename(files['apkg'])}.{note}"
    if res["duplicates"]:
        res["say"] += f" Skipped {res['duplicates']} repeats."
    return res


def run(action: dict, bridge, brain_factory, emit, browser_front: bool = False) -> str:
    """The daemon's entry point. `brain_factory()` gives a brain built with PROMPT (or None); `emit` shows cards."""
    def page():
        if bridge is not None and bridge.up and browser_front:
            return bridge.call("text", timeout=8)
        return None

    def llm(msg):
        if not brain_factory:
            return None
        brain = brain_factory()
        try:
            return brain.ask([{"type": "text", "text": msg}])
        finally:
            brain.close()

    emit("status", "Reading the screen…")
    try:
        text, title = read_screen(page)
        cfg = _config()
        res = make_cards(text, action.get("deck", ""), llm, action.get("kinds", "both"), int(action.get("max") or 10), title,
                         AnkiConnect(cfg.get("anki_connect_url") or ANKI_URL, cfg.get("anki_connect_key") or ""))
    except FlashcardError as e:
        emit("say", str(e))
        return "FAILED: " + str(e)
    emit("card", {"type": "info", "icon": "style", "title": f"{res['added']} card{'s' if res['added'] != 1 else ''} · {res['deck']}",
                  "text": res["say"]})
    emit("say", res["say"])
    return res["say"]


def _config() -> dict:
    try:
        with open(os.path.join(CONFIG_DIR, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
