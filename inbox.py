"""Voice inbox triage and replies in the user's own style.

"Go through my inbox" walks the unread threads one at a time: a one-line summary and a tag (needs-reply, FYI,
newsletter, receipt), then voice actions: archive, snooze, star, reply, next. "Reply: Thursday works, ask for the
invoice" expands into a draft in the user's style (a small profile built from their sent mail and cached) with tone
presets. A draft is only ever saved to the mail account's Drafts folder: this module has no way to send mail, by design.
"What do I need to do from this email" proposes todos and an event and creates them only after a yes.

Mail comes through a small Backend interface; ImapBackend sits on the same app-password setup as integrations.py, and
tests use a fake one. Nothing here imports quick.py: quick.py calls handle() and passes in what it needs (notes, URLs).
"""
from __future__ import annotations

import datetime as dt
import email
import email.header
import email.message
import email.utils
import imaplib
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

import integrations
import win_store

IDLE_SECS = 15 * 60  # a triage session left alone this long ends, so "next" goes back to meaning "next track"
PROFILE_DAYS = 7
TAGS = ("needs-reply", "FYI", "newsletter", "receipt")
TONES = ("friendly", "formal", "brief", "casual", "warm")

if sys.platform.startswith("win"):
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")), "nimbus")


def _path(name: str) -> str:
    return os.path.join(CONFIG_DIR, name)


def _write_private(path: str, data: dict) -> None:
    """Style profile and snooze list are about the user's mail, so they are written readable by the user only."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# ================================================================ messages and backends

@dataclass
class Msg:
    uid: str
    sender_name: str = ""
    sender_addr: str = ""
    to: str = ""
    subject: str = ""
    body: str = ""
    date: dt.datetime | None = None
    message_id: str = ""
    references: str = ""
    bulk: bool = False  # has List-Unsubscribe or Precedence: bulk


@dataclass
class Thread:
    msgs: list[Msg]
    tag: str = "FYI"
    summary: str = ""

    @property
    def last(self) -> Msg:
        return self.msgs[-1]

    @property
    def uids(self) -> list[str]:
        return [m.uid for m in self.msgs]

    @property
    def who(self) -> str:
        return self.last.sender_name or self.last.sender_addr


@dataclass
class Draft:
    to: str
    subject: str
    body: str
    in_reply_to: str = ""
    references: str = ""


class Backend:
    """What triage needs from a mailbox. There is deliberately no send(): drafts only."""
    me: str = ""

    def unread(self, limit: int) -> list[Msg]: raise NotImplementedError
    def archive(self, uids: list[str]) -> None: raise NotImplementedError
    def star(self, uids: list[str]) -> None: raise NotImplementedError
    def sent_bodies(self, n: int) -> list[str]: raise NotImplementedError
    def save_draft(self, d: Draft) -> str: raise NotImplementedError


def _text_of(m: email.message.Message) -> str:
    """The plain text of a message; HTML-only mail is reduced to its text."""
    plain = html = ""
    for part in (m.walk() if m.is_multipart() else [m]):
        if part.get_content_maintype() != "text" or part.get_filename():
            continue
        try:
            txt = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        if part.get_content_subtype() == "html":
            html = html or txt
        else:
            plain = plain or txt
    if plain:
        return plain
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html)
    return re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", html))


def parse_message(uid: str, raw: bytes) -> Msg:
    h = email.message_from_bytes(raw)
    name, addr = email.utils.parseaddr(integrations._dec(h.get("From", "")))
    try:
        date = email.utils.parsedate_to_datetime(h.get("Date", "")).astimezone().replace(tzinfo=None)
    except Exception:  # noqa: BLE001
        date = None
    return Msg(uid=uid, sender_name=name, sender_addr=addr.lower(), to=integrations._dec(h.get("To", "")),
               subject=integrations._dec(h.get("Subject", "")) or "(no subject)", body=_text_of(h), date=date,
               message_id=(h.get("Message-ID") or "").strip(), references=(h.get("References") or h.get("In-Reply-To") or "").strip(),
               bulk=bool(h.get("List-Unsubscribe")) or (h.get("Precedence", "").lower() in ("bulk", "list", "junk")))


class ImapBackend(Backend):
    """IMAP over the app password integrations.py already uses. Archive moves out of the Inbox (nothing is deleted),
    star sets \\Flagged, and reading never marks anything as read."""

    def __init__(self) -> None:
        self.c = integrations._mail_cfg()
        self.me = self.c["user"]

    def _box(self) -> imaplib.IMAP4_SSL:
        box = imaplib.IMAP4_SSL(self.c["host"], timeout=15)
        box.login(self.c["user"], self.c["password"])
        return box

    @staticmethod
    def _folder(box, flag: str, fallbacks: tuple[str, ...]) -> str:
        try:
            _, lines = box.list()
            for ln in lines or []:
                s = ln.decode("utf-8", "replace") if isinstance(ln, bytes) else str(ln)
                if flag in s:
                    return re.search(r'"?([^"]+)"?\s*$', s).group(1).strip()
                for fb in fallbacks:
                    if s.rstrip('"').endswith(fb):
                        return fb
        except Exception:  # noqa: BLE001
            pass
        return fallbacks[0]

    def unread(self, limit: int) -> list[Msg]:
        box = self._box()
        out: list[Msg] = []
        try:
            box.select("INBOX", readonly=True)
            _, data = box.uid("SEARCH", None, "UNSEEN")
            for uid in data[0].split()[-limit:]:
                _, msg = box.uid("FETCH", uid, "(BODY.PEEK[]<0.30000>)")
                if msg and msg[0] and isinstance(msg[0], tuple):
                    out.append(parse_message(uid.decode(), msg[0][1]))
        finally:
            _logout(box)
        return out

    def archive(self, uids: list[str]) -> None: raise NotImplementedError
    def star(self, uids: list[str]) -> None: raise NotImplementedError
    def sent_bodies(self, n: int) -> list[str]: raise NotImplementedError
    def save_draft(self, d: Draft) -> str: raise NotImplementedError


def _text_of(m: email.message.Message) -> str:
    """The plain text of a message; HTML-only mail is reduced to its text."""
    plain = html = ""
    for part in (m.walk() if m.is_multipart() else [m]):
        if part.get_content_maintype() != "text" or part.get_filename():
            continue
        try:
            txt = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        if part.get_content_subtype() == "html":
            html = html or txt
        else:
            plain = plain or txt
    if plain:
        return plain
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", html)
    return re.sub(r"[ \t]+", " ", re.sub(r"<[^>]+>", " ", html))


def parse_message(uid: str, raw: bytes) -> Msg:
    h = email.message_from_bytes(raw)
    name, addr = email.utils.parseaddr(integrations._dec(h.get("From", "")))
    try:
        date = email.utils.parsedate_to_datetime(h.get("Date", "")).astimezone().replace(tzinfo=None)
    except Exception:  # noqa: BLE001
        date = None
    return Msg(uid=uid, sender_name=name, sender_addr=addr.lower(), to=integrations._dec(h.get("To", "")),
               subject=integrations._dec(h.get("Subject", "")) or "(no subject)", body=_text_of(h), date=date,
               message_id=(h.get("Message-ID") or "").strip(), references=(h.get("References") or h.get("In-Reply-To") or "").strip(),
               bulk=bool(h.get("List-Unsubscribe")) or (h.get("Precedence", "").lower() in ("bulk", "list", "junk")))


class ImapBackend(Backend):
    """IMAP over the app password integrations.py already uses. Archive moves out of the Inbox (nothing is deleted),
    star sets \\Flagged, and reading never marks anything as read."""

    def __init__(self) -> None:
        self.c = integrations._mail_cfg()
        self.me = self.c["user"]

    def _box(self) -> imaplib.IMAP4_SSL:
        box = imaplib.IMAP4_SSL(self.c["host"], timeout=15)
        box.login(self.c["user"], self.c["password"])
        return box

    @staticmethod
    def _folder(box, flag: str, fallbacks: tuple[str, ...]) -> str:
        try:
            _, lines = box.list()
            for ln in lines or []:
                s = ln.decode("utf-8", "replace") if isinstance(ln, bytes) else str(ln)
                if flag in s:
                    return re.search(r'"?([^"]+)"?\s*$', s).group(1).strip()
                for fb in fallbacks:
                    if s.rstrip('"').endswith(fb):
                        return fb
        except Exception:  # noqa: BLE001
            pass
        return fallbacks[0]

    def unread(self, limit: int) -> list[Msg]:
        box = self._box()
        out: list[Msg] = []
        try:
            box.select("INBOX", readonly=True)
            _, data = box.uid("SEARCH", None, "UNSEEN")
            for uid in data[0].split()[-limit:]:
                _, msg = box.uid("FETCH", uid, "(BODY.PEEK[]<0.30000>)")
                if msg and msg[0] and isinstance(msg[0], tuple):
                    out.append(parse_message(uid.decode(), msg[0][1]))
        finally:
            _logout(box)
        return out

    def _each(self, uids: list[str], fn) -> None:
        box = self._box()
        try:
            box.select("INBOX")
            for u in uids:
                fn(box, u)
            box.expunge()
        finally:
            _logout(box)

    def archive(self, uids: list[str]) -> None:
        """Out of the Inbox, never deleted. Gmail: drop the Inbox label. Others: MOVE, or COPY to the archive folder and
        only then remove from the Inbox. If there is no archive folder this raises and leaves the mail where it is."""
        box = self._box()
        try:
            box.select("INBOX")
            gmail = "gmail" in self.c["host"] or "google" in self.c["host"]
            can_move = b"MOVE" in (box.capabilities or ())
            dest = "" if gmail else self._folder(box, "\\Archive", ("Archive",))
            for u in uids:
                if gmail:
                    box.uid("STORE", u, "-X-GM-LABELS", "(\\Inbox)")
                elif can_move:
                    if box.uid("MOVE", u, f'"{dest}"')[0] != "OK":
                        raise RuntimeError("the mail server could not archive that")
                else:
                    if box.uid("COPY", u, f'"{dest}"')[0] != "OK":
                        raise RuntimeError("the mail server has no Archive folder")
                    box.uid("STORE", u, "+FLAGS", "(\\Deleted)")
            if not gmail and not can_move:
                box.expunge()
        finally:
            _logout(box)

    def star(self, uids: list[str]) -> None:
        box = self._box()
        try:
            box.select("INBOX")
            for u in uids:
                box.uid("STORE", u, "+FLAGS", "(\\Flagged)")
        finally:
            _logout(box)

    def sent_bodies(self, n: int) -> list[str]:
        box = self._box()
        out: list[str] = []
        try:
            folder = self._folder(box, "\\Sent", ("[Gmail]/Sent Mail", "Sent", "Sent Items"))
            if box.select(f'"{folder}"', readonly=True)[0] != "OK":
                return []
            _, data = box.uid("SEARCH", None, "ALL")
            for uid in data[0].split()[-n:]:
                _, msg = box.uid("FETCH", uid, "(BODY.PEEK[]<0.20000>)")
                if msg and msg[0] and isinstance(msg[0], tuple):
                    out.append(_text_of(email.message_from_bytes(msg[0][1])))
        finally:
            _logout(box)
        return out

    def save_draft(self, d: Draft) -> str:
        m = email.message.EmailMessage()
        m["From"], m["To"], m["Subject"] = self.me, d.to, d.subject
        if d.in_reply_to:
            m["In-Reply-To"] = d.in_reply_to
            m["References"] = (d.references + " " + d.in_reply_to).strip()
        m.set_content(d.body)
        box = self._box()
        try:
            folder = self._folder(box, "\\Drafts", ("[Gmail]/Drafts", "Drafts"))
            typ, _ = box.append(f'"{folder}"', "(\\Draft)", imaplib.Time2Internaldate(time.time()), m.as_bytes())
            if typ != "OK":
                raise RuntimeError("the mail server refused the draft")
        finally:
            _logout(box)
        return folder


def _logout(box) -> None:
    try:
        box.logout()
    except Exception:  # noqa: BLE001
        pass


# ================================================================ tags, summaries, threads

RECEIPT = re.compile(r"\b(receipt|invoice|order (?:confirm|#|no)|your order|payment (?:received|confirm|successful)|"
                     r"you(?:'ve| have) paid|thanks for your purchase|booking confirm|tax invoice|shipped|delivered)\b", re.I)
NEWS = re.compile(r"\b(newsletter|digest|weekly|unsubscribe|this week in|roundup|top stories|new arrivals|% off|sale)\b", re.I)
ASKS_RX = re.compile(r"\?|\b(can you|could you|would you|will you|please (?:send|let|confirm|share|review|reply|check|advise)|"
                     r"let me know|need you to|waiting (?:for|on) you|get back to me|your thoughts|rsvp|are you (?:free|available))\b", re.I)
AUTOMATED = re.compile(r"(no-?reply|donotreply|do-not-reply|notifications?@|mailer-daemon|alerts?@|news@|newsletter@|updates?@)", re.I)


def tag_of(m: Msg) -> str:
    body = m.body[:3000]
    if AUTOMATED.search(m.sender_addr) and (RECEIPT.search(m.subject) or RECEIPT.search(body[:600])):
        return "receipt"
    if m.bulk or NEWS.search(m.subject) or (AUTOMATED.search(m.sender_addr) and NEWS.search(body)):
        return "newsletter"
    if AUTOMATED.search(m.sender_addr):
        return "FYI"
    if ASKS_RX.search(strip_quotes(body)[:1500]) or ASKS_RX.search(m.subject):
        return "needs-reply"
    return "FYI"


def strip_quotes(body: str) -> str:
    out = []
    for ln in body.replace("\r", "").split("\n"):
        s = ln.strip()
        if re.match(r"^On .{5,80}wrote:?$", s) or re.match(r"^-{2,}\s*(Original Message|Forwarded)", s, re.I) or s.startswith("From:") and out and not out[-1]:
            break
        if s.startswith(">") or s == "--" or s == "-- ":
            if s.startswith(">"):
                continue
            break
        out.append(ln)
    return "\n".join(out).strip()


def summarize(m: Msg) -> str:
    """One short line: the first real sentence of the newest text."""
    text = strip_quotes(m.body)
    text = re.sub(r"https?://\S+", "", text)
    for para in re.split(r"\n\s*\n|\n", text):
        s = re.sub(r"\s+", " ", para).strip()
        if len(s) < 12 or re.match(r"^(hi|hello|hey|dear|good (?:morning|afternoon|evening))\b[^.!?]{0,30}[,!.]?$", s, re.I):
            continue
        s = re.sub(r"^(hi|hello|hey|dear)\b[^,]{0,30},\s*", "", s, flags=re.I)
        first = re.split(r"(?<=[.!?])\s", s)[0]
        return first if len(first) <= 110 else first[:107].rstrip() + "..."
    return m.subject


def norm_subject(s: str) -> str:
    return re.sub(r"^\s*((re|fwd?|aw)\s*:\s*)+", "", s, flags=re.I).strip().lower()


def group_threads(msgs: list[Msg]) -> list[Thread]:
    """Unread messages become threads: same subject (ignoring Re:/Fwd:) and the same correspondent or reference chain."""
    groups: dict[str, list[Msg]] = {}
    ids: dict[str, str] = {}
    for m in sorted(msgs, key=lambda x: x.date or dt.datetime.min):
        key = None
        for ref in m.references.split():
            key = key or ids.get(ref)
        key = key or norm_subject(m.subject) + "|" + (m.sender_addr if not m.references else "")
        if key not in groups and m.references:
            alt = norm_subject(m.subject)
            key = next((k for k in groups if k.startswith(alt + "|")), key)
        groups.setdefault(key, []).append(m)
        if m.message_id:
            ids[m.message_id] = key
    threads = [Thread(g) for g in groups.values()]
    for t in threads:
        t.tag = tag_of(t.last)
        t.summary = summarize(t.last)
    threads.sort(key=lambda t: (TAGS.index(t.tag) if t.tag in TAGS else 9, -(t.last.date or dt.datetime.min).timestamp()))
    return threads


# ================================================================ style profile

GREETINGS = ("hi", "hey", "hello", "dear", "good morning", "good afternoon", "good evening", "yo", "hiya")
SIGNOFFS = ("thanks", "thank you", "thanks!", "best", "best regards", "regards", "kind regards", "cheers", "warm regards",
            "warmly", "many thanks", "thanks so much", "talk soon", "take care", "sincerely", "best wishes", "thx")
CONTRACTION = re.compile(r"\b\w+'(?:t|s|re|ll|ve|d|m)\b", re.I)
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")


def build_profile(bodies: list[str]) -> dict:
    """What the user's sent mail sounds like: how they greet, sign off, how long and how loud they are. Only these
    summary numbers and the sign-off words are kept, never the mail itself."""
    greets, signs, names, lens = Counter(), Counter(), Counter(), []
    sentences = excl = contr = emoji = lower = comma_after = n = 0
    for raw in bodies:
        text = strip_quotes(raw)
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        if not lines:
            continue
        n += 1
        g = re.match(r"^(" + "|".join(GREETINGS) + r")\b(\s+[A-Z][\w'-]+)?\s*([,!.]?)", lines[0], re.I)
        greets[g.group(1).lower() if g else ""] += 1
        if g and g.group(3) == ",":
            comma_after += 1
        for i in range(len(lines) - 1, max(len(lines) - 5, -1), -1):
            core = lines[i].rstrip(",.! ").lower()
            if core in [s.rstrip("!") for s in SIGNOFFS]:
                signs[lines[i].strip().capitalize()] += 1  # as written, comma or not
                if i + 1 < len(lines) and len(lines[i + 1].split()) <= 3 and re.match(r"^[A-Z][\w.' -]+$", lines[i + 1]):
                    names[lines[i + 1]] += 1
                break
        body_lines = [l for l in lines if not (re.match(r"^(" + "|".join(GREETINGS) + r")\b", l, re.I) and len(l.split()) <= 3)]
        words = len(" ".join(body_lines).split())
        lens.append(words)
        excl += text.count("!")
        contr += len(CONTRACTION.findall(text))
        emoji += len(EMOJI.findall(text))
        for s in re.split(r"(?<=[.!?])\s+", " ".join(body_lines)):
            if s:
                sentences += 1
                lower += s[0].islower()
    if not n:
        return {"samples": 0}
    greet = greets.most_common(1)[0][0]
    sign = signs.most_common(1)[0][0] if signs and signs.most_common(1)[0][1] * 2 >= n else ""
    sig_name = names.most_common(1)[0][0] if names and names.most_common(1)[0][1] * 2 >= max(1, sum(signs.values())) else ""
    return {"samples": n, "greeting": greet, "greeting_comma": comma_after * 2 >= max(1, sum(v for k, v in greets.items() if k)),
            "signoff": sign, "signature": sig_name, "avg_words": round(sum(lens) / n, 1),
            "exclaim": round(excl / max(1, sentences), 2), "contractions": round(contr / max(1, sum(lens)) * 100, 2),
            "emoji": emoji > 0, "casual": lower * 4 > max(1, sentences), "built": time.time()}


def load_profile(backend: Backend, refresh: bool = False) -> dict:
    """Cached for PROFILE_DAYS in inbox-style.json (0600); rebuilt from the newest sent mail after that."""
    p = _read(_path("inbox-style.json"))
    if p.get("built") and not refresh and time.time() - p["built"] < PROFILE_DAYS * 86400 and p.get("account") == backend.me:
        return p
    try:
        p = build_profile(backend.sent_bodies(40))
    except Exception:  # noqa: BLE001 - no sent folder or no network: write in the plain default style
        p = {"samples": 0}
    p["built"] = p.get("built") or time.time()
    p["account"] = backend.me
    _write_private(_path("inbox-style.json"), p)
    return p


# ================================================================ drafting

CONTRACTIONS = {"can't": "cannot", "won't": "will not", "don't": "do not", "I'll": "I will", "I'm": "I am", "I've": "I have",
                "it's": "it is", "that's": "that is", "we'll": "we will", "isn't": "is not", "didn't": "did not",
                "doesn't": "does not", "couldn't": "could not", "wouldn't": "would not", "let's": "let us", "I'd": "I would"}
DAYS = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?"


def _cap(s: str) -> str:
    s = s.strip()
    s = re.sub(r"\b(" + DAYS + r")\b", lambda m: m.group(1).capitalize(), s, flags=re.I)
    s = re.sub(r"\bi\b", "I", s)
    return s[:1].upper() + s[1:]


def _end(s: str, mark: str = ".") -> str:
    s = s.strip().rstrip(".")
    return s if s[-1:] in "!?" else s + mark


def clause_to_sentence(c: str) -> str:
    """One spoken instruction ("ask for the invoice") becomes the sentence the user would write."""
    c = c.strip().rstrip(".,")
    low = c.lower()
    m = re.match(r"^(?:ask|asks)\s+(?:them|him|her|you)?\s*(if|whether|when|what|where|how|who|why)\s+(.+)$", low)
    if m:
        return _cap(f"Could you let me know {m.group(1)} {m.group(2)}?")
    m = re.match(r"^(?:ask|asks)\s+(?:them|him|her)?\s*(?:for|to send|to share)\s+(?:the\s+|a\s+|an\s+|their\s+)?(.+)$", low)
    if m:
        return _cap(f"Could you send over the {m.group(1)}?")
    m = re.match(r"^ask\s+(?:them|him|her)?\s*about\s+(.+)$", low)
    if m:
        return _cap(f"Could you tell me more about {m.group(1)}?")
    m = re.match(r"^ask\s+(?:them\s+)?to\s+(.+)$", low)
    if m:
        return _cap(f"Could you {m.group(1)}?")
    m = re.match(r"^(.+?)\s+works(?:\s+(?:for me|fine|great|well))?$", low)
    if m:
        return _cap(f"{m.group(1)} works for me.")
    if re.match(r"^(?:say\s+|tell them\s+)?(?:thanks|thank you|thank them)(?:\s+for (.+))?$", low):
        mm = re.match(r"^(?:say\s+|tell them\s+)?(?:thanks|thank you|thank them)(?:\s+for (.+))?$", low)
        return _cap(f"Thanks for {mm.group(1)}.") if mm.group(1) else "Thanks for your email."
    if re.match(r"^(?:decline|say no|pass|turn (?:it|them) down)$", low):
        return "Thanks for thinking of me, but I'll have to pass on this."
    if re.match(r"^(?:accept|say yes|sounds good|agree)$", low):
        return "Sounds good to me."
    m = re.match(r"^confirm\s+(.+)$", low)
    if m:
        return _cap(f"Confirming {m.group(1)}.")
    m = re.match(r"^(?:say|tell them|tell him|tell her|let them know|let him know|let her know)\s+(?:that\s+)?(.+)$", c, re.I)
    if m:
        return _end(_cap(m.group(1)))
    return _end(_cap(c))


def split_clauses(text: str) -> list[str]:
    parts = re.split(r"\s*(?:,|;|\bthen\b|\band also\b|\.\s+)\s*(?:and\s+)?", text.strip())
    out: list[str] = []
    for p in (x for x in parts if x and x.strip()):
        # "and" joins instructions only when the next part starts with a verb we know
        sub = re.split(r"\s+and\s+(?=(?:ask|say|tell|thank|confirm|let)\b)", p)
        out.extend(sub)
    return out


def _first_name(m: Msg) -> str:
    n = (m.sender_name or "").strip()
    if not n:
        return ""
    if "," in n:  # "Last, First"
        n = n.split(",", 1)[1].strip() or n
    return n.split()[0].strip("\"'")


def compose_body(instruction: str, msg: Msg, profile: dict, tone: str = "") -> str:
    sentences = [clause_to_sentence(c) for c in split_clauses(instruction)]
    prof = profile or {}
    name = _first_name(msg)
    tone = (tone or "").lower()
    loud = prof.get("exclaim", 0) > 0.25
    greet_word = prof.get("greeting", "hi") or ("hi" if tone != "formal" else "dear")
    sign = prof.get("signoff") or "Thanks,"
    sig = prof.get("signature", "")
    comma = prof.get("greeting_comma", True)
    opener = ""
    if tone == "formal":
        greet_word, sign = "dear", "Best regards,"
        opener = "Thank you for your email."
    elif tone == "friendly":
        greet_word, sign = "hi", "Cheers,"
        sentences = [s[:-1] + "!" if s.endswith(".") and i == len(sentences) - 1 else s for i, s in enumerate(sentences)]
    elif tone == "warm":
        greet_word, sign = "hi", "Warm regards,"
        opener = "Hope you're doing well."
    elif tone == "casual":
        greet_word, sign = "hey", "Thanks,"
    elif tone == "brief":
        greet_word, sign = "hi", sign or "Thanks"
    elif loud and sentences and sentences[-1].endswith("."):
        sentences[-1] = sentences[-1][:-1] + "!"
    if tone == "formal":
        sentences = [re.sub(r"\b(" + "|".join(map(re.escape, CONTRACTIONS)) + r")\b", lambda m: CONTRACTIONS.get(m.group(1), m.group(1)), s) for s in sentences]
    if tone == "brief" and len(sentences) > 2:
        sentences = sentences[:2]
    greet = ""
    if greet_word:
        greet = greet_word.capitalize() + (f" {name}" if name else "")
        greet += "," if (comma or tone == "formal") else ""
    if tone == "casual":
        sentences = [s[:1].lower() + s[1:] if s[:2] not in ("I ", "I'") else s for s in sentences]
    parts = [p for p in (greet, " ".join(([opener] if opener else []) + sentences)) if p]
    body = "\n\n".join(parts)
    if sign:
        body += "\n\n" + sign
        if sig:
            body += "\n" + sig
    return body


LLM: Callable[[str], str] | None = None  # optional: set to a function that takes a prompt and returns text


def draft_reply(instruction: str, msg: Msg, profile: dict, tone: str = "") -> Draft:
    body = compose_body(instruction, msg, profile, tone)
    if LLM:
        try:
            prompt = (f"Write a short email reply for me. Style profile (JSON): {json.dumps({k: v for k, v in profile.items() if k not in ('built', 'account')})}. "
                      f"Tone: {tone or 'my usual'}. What I want to say: {instruction}. Replying to {msg.sender_name} about "
                      f"\"{msg.subject}\": {strip_quotes(msg.body)[:600]}. Return only the email body.")
            got = (LLM(prompt) or "").strip()
            if got:
                body = got
        except Exception:  # noqa: BLE001 - the template draft stands
            pass
    subj = msg.subject if re.match(r"^\s*re\s*:", msg.subject, re.I) else "Re: " + msg.subject
    return Draft(to=msg.sender_addr, subject=subj, body=body, in_reply_to=msg.message_id, references=msg.references)


# ================================================================ "what do I need to do"

TODO_RX = re.compile(r"\b(please|could you|can you|would you|need(?:s)? (?:you )?to|don't forget|remember to|make sure|"
                     r"by (?:end of|eod|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d)|deadline|due|"
                     r"let me know|send (?:me|over)|confirm|rsvp|review|sign)\b", re.I)
MEETING_RX = re.compile(r"\b(meeting|call|lunch|dinner|coffee|catch[- ]up|appointment|webinar|demo|interview|sync|standup|meet)\b", re.I)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def find_when(text: str, today: dt.date | None = None) -> tuple[dt.date | None, tuple[int, int] | None]:
    today = today or dt.date.today()
    low = text.lower()
    day: dt.date | None = None
    if re.search(r"\btoday\b", low):
        day = today
    elif re.search(r"\btomorrow\b", low):
        day = today + dt.timedelta(days=1)
    else:
        m = re.search(r"\b(?:on |next |this )?(" + DAYS + r")\b", low)
        if m:
            idx = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(m.group(1)[:3])
            delta = (idx - today.weekday()) % 7 or 7
            day = today + dt.timedelta(days=delta)
        m = re.search(r"\b(\d{4})-(\d\d)-(\d\d)\b", low)
        if m:
            day = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        for rx, d_i, m_i in ((r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + "|".join(MONTHS) + r")[a-z]*\b", 1, 2),
                             (r"\b(" + "|".join(MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", 2, 1)):
            m = re.search(rx, low)
            if m:
                try:
                    mon = MONTHS.index(m.group(m_i)[:3]) + 1
                    day = dt.date(today.year, mon, int(m.group(d_i)))
                    if day < today:
                        day = day.replace(year=today.year + 1)
                except ValueError:
                    pass
                break
    tm = None
    m = re.search(r"\b(\d{1,2})(?::(\d\d))?\s*(am|pm)\b", low) or re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b()", low)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if m.group(3) == "pm" and h < 12:
            h += 12
        elif m.group(3) == "am" and h == 12:
            h = 0
        if h < 24:
            tm = (h, mi)
    return day, tm


def extract_actions(msgs: list[Msg], today: dt.date | None = None) -> dict:
    """Todos (requests and deadlines in the thread, newest first) and at most one event (a meeting with a date)."""
    m = msgs[-1]
    text = "\n".join(re.sub(r"https?://\S+", "", strip_quotes(x.body)) for x in reversed(msgs))
    sents = [re.sub(r"\s+", " ", s).strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text)]
    sents = [s for s in sents if 8 < len(s) < 220 and not re.match(r"^(hi|hello|hey|dear|thanks|thank you|best|regards|cheers)\b[^.!?]{0,25}$", s, re.I)]
    todos: list[str] = []
    event = None
    for s in sents:
        day, tm = find_when(s, today)
        if event is None and day and MEETING_RX.search(s):
            event = {"title": m.subject if len(m.subject) < 60 else s[:60], "day": day, "time": tm}
        if TODO_RX.search(s):
            t = re.sub(r"^(?:and |also |but )", "", s).rstrip(".")
            t = re.sub(r"^(?:please|could you|can you|would you)\s+", "", t, flags=re.I)
            t = _cap(t.rstrip("?"))
            if t not in todos:
                todos.append(t)
    if not todos and tag_of(m) == "needs-reply":
        todos.append(f"Reply to {m.sender_name or m.sender_addr} about {norm_subject(m.subject)}")
    return {"todos": todos[:4], "event": event}


# ================================================================ the triage session

@dataclass
class Session:
    backend: Backend
    threads: list[Thread] = field(default_factory=list)
    i: int = 0
    profile: dict = field(default_factory=dict)
    draft: Draft | None = None
    draft_saved: str | None = None  # the folder the current draft was saved to
    tone: str = ""
    instruction: str = ""
    pending: dict | None = None  # waiting for a yes/no
    last_used: float = field(default_factory=time.time)
    done: dict = field(default_factory=lambda: {"archived": 0, "starred": 0, "snoozed": 0, "drafts": 0, "skipped": 0})

    @property
    def cur(self) -> Thread | None:
        return self.threads[self.i] if self.i < len(self.threads) else None


_lock = threading.Lock()
_session: Session | None = None
backend_factory: Callable[[], Backend] = ImapBackend  # tests and other providers replace this


def active() -> bool:
    s = _session
    return bool(s and time.time() - s.last_used < IDLE_SECS)


def end() -> None:
    global _session
    _session = None


def _snoozed() -> dict:
    d = _read(_path("inbox-snooze.json"))
    now = time.time()
    return {k: v for k, v in d.items() if v > now}


def snooze_until(text: str, now: dt.datetime | None = None) -> tuple[dt.datetime, str]:
    now = now or dt.datetime.now()
    low = text.lower()
    m = re.search(r"\b(?:in|for)\s+(\d+|an?|one|two|three)\s*(hour|hr|minute|min|day|week)s?\b", low)
    if m:
        n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}.get(m.group(1)) or int(m.group(1))
        unit = {"hour": "hours", "hr": "hours", "minute": "minutes", "min": "minutes", "day": "days", "week": "weeks"}[m.group(2)]
        return now + dt.timedelta(**{unit: n}), f"{n} {m.group(2)}{'s' if n != 1 else ''}"
    if "tonight" in low or "this evening" in low:
        t = now.replace(hour=19, minute=0, second=0, microsecond=0)
        return (t if t > now else t + dt.timedelta(days=1)), "tonight"
    if "next week" in low:
        d = now + dt.timedelta(days=(7 - now.weekday()) % 7 or 7)
        return d.replace(hour=9, minute=0, second=0, microsecond=0), "next week"
    day, tm = find_when(low, now.date())
    if day and "tomorrow" not in low or (day and tm):
        h, mi = tm or (9, 0)
        return dt.datetime.combine(day, dt.time(h, mi)), day.strftime("%A")
    t = (now + dt.timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    return t, "tomorrow morning"


def _card_thread(s: Session, extra: str = "") -> dict:
    t = s.cur
    items = []
    for n, th in enumerate(s.threads[s.i:s.i + 6]):
        items.append(("> " if n == 0 else "  ") + f"[{th.tag}] {th.who}: {th.summary}"[:96])
    count = len(s.threads) - s.i
    text = f"{t.last.subject}" + (f" · {len(t.msgs)} messages" if len(t.msgs) > 1 else "")
    return {"type": "notes", "icon": "mail", "title": f"Inbox · {count} left · {t.tag}",
            "items": items, "added": extra or text}


def _speak_thread(s: Session) -> str:
    t = s.cur
    n = f", {len(t.msgs)} messages" if len(t.msgs) > 1 else ""
    return f"{s.i + 1} of {len(s.threads)}, {t.tag}. {t.who}{n}: {t.summary}"


def _finish(s: Session) -> dict:
    d = s.done
    bits = [f"{v} {k}" for k, v in d.items() if v]
    end()
    say = "Inbox done" + (": " + ", ".join(bits) if bits else "")
    return {"say": say, "card": {"type": "info", "icon": "mark_email_read", "title": "Inbox triage done", "text": ", ".join(bits) or "Nothing changed"}}


def _advance(s: Session) -> dict:
    s.i += 1
    s.draft, s.pending, s.tone, s.instruction = None, None, "", ""
    s.draft_saved = None
    if not s.cur:
        return _finish(s)
    return {"say": _speak_thread(s), "card": _card_thread(s)}


def start(limit: int = 30) -> dict:
    """Begin a triage walk over the unread mail."""
    global _session
    be = backend_factory()
    msgs = be.unread(limit)
    snoozed = _snoozed()
    threads = [t for t in group_threads(msgs) if not any(u in snoozed for u in t.uids)]
    if not threads:
        return {"say": "No unread mail", "card": {"type": "info", "icon": "mark_email_read", "title": "Inbox zero", "text": "No unread mail"}}
    s = Session(backend=be, threads=threads)
    _session = s
    n = len(threads)
    counts = Counter(t.tag for t in threads)
    mix = ", ".join(f"{counts[t]} {t}" for t in TAGS if counts[t])
    intro = f"{n} thread{'s' if n != 1 else ''}: {mix}. "
    return {"say": intro + _speak_thread(s), "card": _card_thread(s)}


START = re.compile(r"^(?:go (?:through|over)|triage|walk me through|run through|clear|read (?:out )?)\s*(?:my|the)?\s*(?:unread\s+)?(?:inbox|emails?|mail)(?:\s+(?:one by one|for me))?$|"
                   r"^check\s*(?:my|the)?\s*(?:unread\s+)?inbox(?:\s+(?:one by one|for me))?$|"  # "check my email" is the unread-mail card
                   r"^(?:inbox triage|triage inbox|start inbox triage)$", re.I)
END = re.compile(r"^(?:stop|exit|quit|end|finish|that'?s (?:all|enough)|i'?m done|done with (?:the |my )?(?:inbox|email|mail)|leave (?:the |my )?inbox)(?:\s+(?:triage|inbox|email|mail))?$", re.I)
SESSION_CMD = re.compile(
    r"^(?:(?P<next>next(?: (?:one|email|message|thread))?|skip(?: it| this| this one)?|leave it|pass)|"
    r"(?P<archive>archive(?: (?:it|this|that|this one))?|done with (?:it|this)|file it)|"
    r"(?P<star>star(?: (?:it|this|that))?|flag(?: it| this)?)|"
    r"(?P<snooze>snooze(?: (?:it|this|that))?(?:\s+.*)?|remind me (?:about (?:it|this) )?(?:tomorrow|tonight|later|next week))|"
    r"(?P<read>read (?:it|this|that|the (?:email|message|whole thing))(?: out)?|open (?:it|this)|more|tell me more)|"
    r"(?P<save>save(?: (?:it|the draft|draft|this))?|looks good|that'?s good|keep (?:it|that)|use (?:it|that))|"
    r"(?P<discard>discard(?: (?:it|the draft))?|scrap (?:it|that)|never mind|cancel)|"
    r"(?P<tone>(?:make it|more|be|try|sound|say it)\s+(?P<tone_w>friendly|friendlier|formal|more formal|brief|shorter|short|casual|warm|warmer|polite)(?: tone)?|(?P<tone_w2>friendly|formal|brief|casual|warm) (?:tone|version))|"
    r"(?P<yes>yes|yeah|yep|confirm|do it|go ahead|sure|ok(?:ay)?|add (?:it|them))|"
    r"(?P<no>no|nope|don'?t|skip that)|"
    r"(?P<todo>(?:what|whats|what's) (?:do i need|should i do|do i have) to do(?: from| about| with)? (?:this|that|the|it)?(?: email| message| mail| one)?|"
    r"(?:what do i need to do|action items?|add (?:a )?todo)(?: from| for| about)?(?: this| that| the)?(?: email| message| mail)?)"
    r")$", re.I)
REPLY = re.compile(r"^(?:reply|respond|answer|write back)(?:\s+(?:to (?:it|this|that|them|him|her))?)?\s*(?:[:,\-]|with|saying|that)?\s*(?P<text>.*)$", re.I)
TONE_WORD = {"friendlier": "friendly", "more formal": "formal", "shorter": "brief", "short": "brief", "warmer": "warm", "polite": "formal"}


def handles(text: str) -> bool:
    """Should the instant-command layer give this phrase to inbox.handle()?"""
    t = _norm(text)
    if START.match(t):
        return True
    if not active():
        return False
    return bool(END.match(t) or SESSION_CMD.match(t) or REPLY.match(t))


def _norm(text: str) -> str:
    t = re.sub(r"\s+", " ", text.strip()).strip(".!").strip()
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+)?", "", t, flags=re.I)
    return re.sub(r"\s+please$", "", t, flags=re.I)


def handle(text: str, ctx: dict | None = None) -> dict:
    """Run one triage phrase. ctx may hold add_note(text) and open_url(url), supplied by quick.py."""
    ctx = ctx or {}
    t = _norm(text)
    with _lock:
        if START.match(t):
            return start()
        s = _session
        if not s or not active():
            return {"say": "Say \"go through my inbox\" first", "card": {"type": "info", "icon": "mail", "title": "No inbox walk running",
                                                                        "text": "Say \"go through my inbox\" to start"}}
        s.last_used = time.time()
        if END.match(t):
            return _finish(s)
        m = SESSION_CMD.match(t)
        if m:
            return _command(s, m, t, ctx)
        r = REPLY.match(t)
        if r:
            return _reply(s, r.group("text").strip())
    return {"say": "I didn't get that"}


def _command(s: Session, m, t: str, ctx: dict) -> dict:
    kind = ""
    for k in ("next", "archive", "star", "snooze", "read", "save", "discard", "tone", "yes", "no", "todo"):
        if m.group(k):
            kind = k
            break
    th = s.cur
    if kind == "yes" and not s.pending:
        return {"say": "Nothing to confirm"}
    if kind == "no" and not s.pending:
        return {"say": "Okay"}
    if kind == "yes":
        return _confirm(s, ctx)
    if kind == "no":
        s.pending = None
        return {"say": "Okay, not adding anything"}
    if kind == "next":
        s.done["skipped"] += 1
        return _advance(s)
    if kind == "archive":
        s.backend.archive(th.uids)
        s.done["archived"] += 1
        r = _advance(s)
        return {**r, "say": "Archived. " + r["say"]}
    if kind == "star":
        s.backend.star(th.uids)
        s.done["starred"] += 1
        r = _advance(s)
        return {**r, "say": "Starred. " + r["say"]}
    if kind == "snooze":
        until, label = snooze_until(t)
        snz = _snoozed()
        for u in th.uids:
            snz[u] = until.timestamp()
        _write_private(_path("inbox-snooze.json"), snz)
        s.done["snoozed"] += 1
        r = _advance(s)
        return {**r, "say": f"Snoozed until {label}. " + r["say"]}
    if kind == "read":
        body = strip_quotes(th.last.body)
        body = re.sub(r"\s+", " ", body)[:900]
        return {"say": body or "The message is empty", "card": {"type": "info", "icon": "mail", "title": th.last.subject[:60], "text": body[:400]}}
    if kind == "tone":
        if not s.instruction:
            return {"say": "Say your reply first, like: reply, Thursday works"}
        w = (m.group("tone_w") or m.group("tone_w2") or "").lower()
        s.tone = TONE_WORD.get(w, w)
        return _show_draft(s)
    if kind == "save":  # drafts save themselves when written; "save" / "looks good" just moves on
        if not s.draft:
            return {"say": "There is no draft yet. Say: reply, then what to say"}
        saved = getattr(s, "draft_saved", None)
        if not saved:
            saved = s.backend.save_draft(s.draft)
            s.done["drafts"] += 1
        r = _advance(s)
        return {**r, "say": f"Draft is in {saved}. It is not sent. " + r["say"]}
    if kind == "discard":
        had = s.draft is not None
        kept = s.draft_saved
        s.draft, s.instruction, s.tone, s.draft_saved = None, "", "", None
        return {"say": ("Draft dropped here. The saved copy stays in " + kept + ", delete it there if you do not want it" if kept else "Draft dropped") if had else "Nothing to drop"}
    if kind == "todo":
        acts = extract_actions(th.msgs)
        if not acts["todos"] and not acts["event"]:
            return {"say": "Nothing to do in this one", "card": {"type": "info", "icon": "task_alt", "title": "No action found", "text": th.last.subject}}
        s.pending = {"kind": "actions", **acts}
        lines = [f"Todo: {x}" for x in acts["todos"]]
        spoken = [f"{len(acts['todos'])} todo{'s' if len(acts['todos']) != 1 else ''}: " + "; ".join(acts["todos"])] if acts["todos"] else []
        ev = acts["event"]
        if ev:
            when = ev["day"].strftime(win_store.tf("%a %-d %b")) + (f" {ev['time'][0]:02d}:{ev['time'][1]:02d}" if ev["time"] else "")
            lines.append(f"Event: {ev['title']}, {when}")
            spoken.append(f"event {ev['title']} on {when}")
        return {"say": ". ".join(spoken) + ". Add them? Say yes.",
                "card": {"type": "notes", "icon": "task_alt", "title": "Add these? Say yes or no", "items": lines}}
    return {"say": "I didn't get that"}


def _confirm(s: Session, ctx: dict) -> dict:
    p, s.pending = s.pending, None
    if not p or p.get("kind") != "actions":
        return {"say": "Nothing waiting"}
    made = []
    add_note, open_url = ctx.get("add_note"), ctx.get("open_url")
    for todo in p["todos"]:
        if add_note:
            add_note(todo)
        made.append(todo)
    ev = p["event"]
    if ev and open_url:
        start_dt = dt.datetime.combine(ev["day"], dt.time(*(ev["time"] or (0, 0))))
        open_url(integrations.add_event_url(ev["title"], start_dt, all_day=not ev["time"]))
        made.append("event (check it and press Save in the calendar)")
    return {"say": f"Added {len(made)}: " + "; ".join(made), "card": {"type": "notes", "icon": "task_alt", "title": "Added", "items": made}}


def _reply(s: Session, instruction: str) -> dict:
    if not instruction:
        return {"say": "Reply with what? For example: reply, Thursday works, ask for the invoice"}
    if not s.profile:
        s.profile = load_profile(s.backend)
    s.instruction, s.tone = instruction, ""
    return _show_draft(s)


def _show_draft(s: Session) -> dict:
    th = s.cur
    s.draft = draft_reply(s.instruction, th.last, s.profile, s.tone)
    tone = f" ({s.tone})" if s.tone else ""
    preview = s.draft.body.replace("\n\n", " / ").replace("\n", " ")
    try:  # saved at once as a draft (never sent); the user can discard or reword it
        s.draft_saved = s.backend.save_draft(s.draft)
        s.done["drafts"] += 1
        tail = f"Saved to {s.draft_saved}, not sent. Say make it formal, friendly or brief to redo it, discard to drop it, or next."
    except Exception as e:  # noqa: BLE001
        s.draft_saved = None
        tail = f"I could not save it ({e}). Say save to try again, or make it formal, friendly, brief."
    return {"say": f"Draft{tone}: {preview[:240]}. {tail}",
            "card": {"type": "info", "icon": "edit_note", "title": f"Draft to {th.who}{tone}", "text": s.draft.body[:600]}}
