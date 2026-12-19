"""Follow-up tracker and natural-language snooze for mail.

"Remind me if he doesn't reply in 3 days" stores the thread and a deadline in SQLite. Nimbus polls the thread; if the
deadline passes with no reply it saves a drafted nudge in the mail Drafts folder and notifies you, and if a reply
arrives first the follow-up cancels itself. "Snooze this until Monday morning" moves the mail out of the inbox into a
"Nimbus/Snoozed" folder and brings it back (unread) at the time. A date written in the mail can set the return time.

Nothing is ever sent: nudges are drafts, and you press Send yourself. Mail access goes through a small backend
interface: ImapBackend is the thin real one (the same `mail` settings in config.json as the unread-mail command);
tests use a fake backend and a fake clock. Linux, Windows and macOS all work (pure Python plus quick.notify).
"""
from __future__ import annotations

import datetime as dt
import email
import email.header
import email.message
import email.policy
import email.utils
import imaplib
import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_WAIT_DAYS = 3
POLL_SECONDS = 600           # how often the service looks at tracked threads
CHECK_EVERY = dt.timedelta(minutes=15)  # per-thread reply check before the deadline
SNOOZE_FOLDER = "Nimbus/Snoozed"
PARTS = {"morning": 9, "afternoon": 14, "evening": 18, "tonight": 20, "night": 20, "noon": 12, "midday": 12,
         "end of day": 17, "eod": 17}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
UNITS = {"minute": 1 / 1440, "min": 1 / 1440, "hour": 1 / 24, "hr": 1 / 24, "day": 1, "week": 7, "fortnight": 14,
         "month": 30}
NUMS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
        "nine": 9, "ten": 10, "couple of": 2, "few": 3}


class NotSetUp(Exception):
    """Mail is not configured (same meaning as integrations.NotSetUp)."""


# ================================================================ dates

def _state_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(base, "nimbus")


def _clock_in(t: str) -> tuple[int, int] | None:
    m = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", t) or re.search(r"\bat\s+(\d{1,2})(?::(\d{2}))?\b", t) \
        or re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", t)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    ap = m.group(3) if m.lastindex and m.lastindex >= 3 else None
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    return (h, mi) if h < 24 and mi < 60 else None


def _part_hour(t: str) -> int | None:
    for k, h in PARTS.items():
        if re.search(r"\b" + k + r"\b", t):
            return h
    return None


def _at(day: dt.datetime, t: str, default_hour: int = 9) -> dt.datetime:
    c = _clock_in(t)
    h, m = c if c else (_part_hour(t) if _part_hour(t) is not None else default_hour, 0)
    return day.replace(hour=h, minute=m, second=0, microsecond=0)


def parse_when(text: str, now: dt.datetime) -> dt.datetime | None:
    """'in 3 days', 'tomorrow morning', 'Monday morning', 'next week', 'friday at 3pm', '12 March', 'tonight'."""
    t = re.sub(r"\s+", " ", text.lower().strip().rstrip(".!"))
    t = re.sub(r"^(?:until|till|til|for|by|on|at|within|after)\s+", "", t)
    if not t:
        return None
    m = re.search(r"\b(?:in\s+|within\s+|after\s+)?(" + "|".join(sorted(NUMS, key=len, reverse=True)) + r"|\d+(?:\.\d+)?)\s+"
                  r"(minute|min|hour|hr|day|week|fortnight|month)s?\b(?!\s+(?:ago))", t)
    if m:
        n = NUMS.get(m.group(1)) or float(m.group(1))
        at = now + dt.timedelta(days=n * UNITS[m.group(2)])
        if UNITS[m.group(2)] >= 1 and (_clock_in(t) or _part_hour(t) is not None):
            at = _at(at, t)  # 'in 2 days at 3pm'
        return at.replace(second=0, microsecond=0)
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            return _at(dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))), t)
        except ValueError:
            return None
    d = _named_date(t, now)
    if d:
        return _at(d, t)
    if re.search(r"\btomorrow\b", t):
        return _at(now + dt.timedelta(days=1), t)
    if re.search(r"\b(?:today|tonight|this (?:morning|afternoon|evening))\b", t):
        at = _at(now, t, 18 if "tonight" in t else 9)
        return at if at > now else at + dt.timedelta(days=1)
    if re.search(r"\bnext week\b", t):
        return _at(now + dt.timedelta(days=7 - now.weekday()), t)
    if re.search(r"\b(?:this )?weekend\b", t):
        return _at(now + dt.timedelta(days=(5 - now.weekday()) % 7 or 7), t)
    if re.search(r"\bnext month\b", t):
        y, mo = (now.year + (now.month == 12), now.month % 12 + 1)
        return _at(dt.datetime(y, mo, 1), t)
    for i, w in enumerate(WEEKDAYS):
        if re.search(r"\b(?:" + w + r"|" + w[:3] + r")\b", t):
            return _at(now + dt.timedelta(days=(i - now.weekday()) % 7 or 7), t)
    c = _clock_in(t) or (_part_hour(t) is not None and (_part_hour(t), 0))
    if c:
        at = now.replace(hour=c[0], minute=c[1], second=0, microsecond=0)
        return at if at > now else at + dt.timedelta(days=1)
    return None


def _named_date(t: str, now: dt.datetime, future: bool = True) -> dt.datetime | None:
    names = "|".join(m[:3] + r"(?:" + m[3:] + r")?" if len(m) > 3 else m for m in MONTHS)
    pats = [r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + names + r")\b\.?(?:,?\s+(\d{4}))?",
            r"\b(" + names + r")\b\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?"]
    for i, p in enumerate(pats):
        m = re.search(p, t)
        if not m:
            continue
        day, mon = (m.group(1), m.group(2)) if i == 0 else (m.group(2), m.group(1))
        mi = next((k for k, name in enumerate(MONTHS) if name.startswith(mon[:3])), None)
        if mi is None:
            continue
        year = int(m.group(3)) if m.group(3) else now.year
        try:
            d = dt.datetime(year, mi + 1, int(day))
        except ValueError:
            continue
        if future and not m.group(3) and d.date() < now.date():
            d = d.replace(year=year + 1)
        return d
    return None


def dates_in_text(text: str, now: dt.datetime) -> list[dt.datetime]:
    """Future calendar dates written in a mail ('by 12 March', 'due 2026-01-15'), earliest first."""
    out: list[dt.datetime] = []
    low = text.lower()
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", low):
        try:
            out.append(dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    rest = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", low)
    for chunk in re.split(r"[\n;]|(?<=[a-z0-9])\.\s", rest):
        d = _named_date(chunk, now)
        if d:
            out.append(d)
    return sorted({d for d in out if d.date() >= now.date()})


def mail_date_resurface(text: str, now: dt.datetime) -> tuple[dt.datetime, dt.datetime] | None:
    """(when to bring the mail back, the date it mentions): 9:00 the day before, or 8:00 on the day if that has passed."""
    for d in dates_in_text(text, now):
        before = d.replace(hour=9) - dt.timedelta(days=1)
        if before > now:
            return before, d
        same = d.replace(hour=8)
        if same > now:
            return same, d
    return None


# ================================================================ mail backend

@dataclass
class Message:
    thread_id: str            # Message-ID of the mail the thread is tracked by
    subject: str = ""
    sender: str = ""
    to: str = ""
    date: dt.datetime = field(default_factory=dt.datetime.now)
    body: str = ""


class MailBackend:
    """What the tracker needs from a mailbox. ImapBackend is the real one; tests bring their own."""

    def latest_sent(self, to_hint: str = "") -> Message | None: raise NotImplementedError
    def current_message(self) -> Message | None: raise NotImplementedError
    def replies_since(self, thread_id: str, since: dt.datetime) -> list[Message]: raise NotImplementedError
    def message(self, thread_id: str) -> Message | None: raise NotImplementedError
    def hide(self, thread_id: str) -> None: raise NotImplementedError
    def restore(self, thread_id: str) -> None: raise NotImplementedError
    def save_draft(self, to: str, subject: str, body: str, thread_id: str) -> str: raise NotImplementedError


def _dec(s: str) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(s or ""))).strip()
    except Exception:  # noqa: BLE001
        return (s or "").strip()


def _local(d: dt.datetime) -> dt.datetime:
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def _parse_msg(raw: bytes, body: bool = True) -> Message:
    m = email.message_from_bytes(raw, policy=email.policy.default)
    try:
        date = _local(email.utils.parsedate_to_datetime(m.get("Date", "")))
    except Exception:  # noqa: BLE001
        date = dt.datetime.now()
    text = ""
    if body:
        part = m.get_body(preferencelist=("plain", "html")) if hasattr(m, "get_body") else None
        if part is not None:
            try:
                text = part.get_content()
            except Exception:  # noqa: BLE001
                text = ""
            if part.get_content_type() == "text/html":
                text = re.sub(r"<[^>]+>", " ", text)
    return Message((m.get("Message-ID") or "").strip(), _dec(m.get("Subject", "")), _dec(m.get("From", "")),
                   _dec(m.get("To", "")), date, text[:20000])


def _q(s: str) -> str:
    return '"' + s.replace("\\", "").replace('"', "") + '"'


class ImapBackend(MailBackend):
    """Thin IMAP client. Replies are found by In-Reply-To / References headers; snooze moves mail to a folder."""

    def __init__(self, host: str, user: str, password: str, timeout: float = 15) -> None:
        self.host, self.user, self.password, self.timeout = host, user, password, timeout

    @classmethod
    def from_config(cls) -> "ImapBackend":
        import integrations
        try:
            c = integrations._mail_cfg()
        except integrations.NotSetUp:
            raise NotSetUp("mail") from None
        return cls(c["host"], c["user"], c["password"])

    def _box(self) -> imaplib.IMAP4:
        box = imaplib.IMAP4_SSL(self.host, timeout=self.timeout)
        box.login(self.user, self.password)
        return box

    @staticmethod
    def _special(box: imaplib.IMAP4, flag: str, fallbacks: list[str]) -> str:
        try:
            _, rows = box.list()
            for r in rows or []:
                s = r.decode("utf-8", "replace") if isinstance(r, bytes) else str(r)
                if flag.lower() in s.lower():
                    m = re.search(r'"([^"]+)"\s*$', s) or re.search(r"\s(\S+)\s*$", s)
                    if m:
                        return m.group(1)
            names = [re.search(r'"([^"]+)"\s*$', r.decode("utf-8", "replace")) for r in rows or [] if isinstance(r, bytes)]
            have = {m.group(1) for m in names if m}
            return next((f for f in fallbacks if f in have), fallbacks[-1])
        except Exception:  # noqa: BLE001
            return fallbacks[-1]

    def _sent(self, box) -> str:
        return self._special(box, r"\Sent", ["[Gmail]/Sent Mail", "Sent Items", "Sent"])

    def _drafts(self, box) -> str:
        return self._special(box, r"\Drafts", ["[Gmail]/Drafts", "Drafts"])

    def _fetch(self, box, num: bytes) -> Message:
        _, d = box.fetch(num, "(BODY.PEEK[])")
        return _parse_msg(d[0][1])

    def latest_sent(self, to_hint: str = "") -> Message | None:
        box = self._box()
        try:
            box.select(_q(self._sent(box)), readonly=True)
            _, data = box.search(None, *(["TO", _q(to_hint)] if to_hint else ["ALL"]))
            ids = data[0].split()
            return self._fetch(box, ids[-1]) if ids else None
        finally:
            _logout(box)

    def current_message(self) -> Message | None:
        box = self._box()
        try:
            box.select("INBOX", readonly=True)
            _, data = box.search(None, "ALL")
            ids = data[0].split()
            return self._fetch(box, ids[-1]) if ids else None
        finally:
            _logout(box)

    def replies_since(self, thread_id: str, since: dt.datetime) -> list[Message]:
        box = self._box()
        found: dict[str, Message] = {}
        try:
            box.select("INBOX", readonly=True)
            for hdr in ("In-Reply-To", "References"):
                _, data = box.search(None, "HEADER", hdr, _q(thread_id))
                for n in data[0].split():
                    m = self._fetch(box, n)
                    if m.date >= since and self.user.lower() not in m.sender.lower():
                        found[m.thread_id or str(n)] = m
        finally:
            _logout(box)
        return list(found.values())

    def message(self, thread_id: str) -> Message | None:
        box = self._box()
        try:
            for folder in ("INBOX", SNOOZE_FOLDER, self._sent(box)):
                if box.select(_q(folder), readonly=True)[0] != "OK":
                    continue
                _, data = box.search(None, "HEADER", "Message-ID", _q(thread_id))
                if data[0].split():
                    return self._fetch(box, data[0].split()[-1])
        finally:
            _logout(box)
        return None

    def _move(self, thread_id: str, src: str, dst: str, unread: bool = False) -> None:
        box = self._box()
        try:
            box.create(_q(dst))  # fine if it exists
            if box.select(_q(src))[0] != "OK":
                return
            _, data = box.search(None, "HEADER", "Message-ID", _q(thread_id))
            for n in data[0].split():
                if box.copy(n, _q(dst))[0] == "OK":
                    box.store(n, "+FLAGS", r"(\Deleted)")  # the copy exists, so this is a move, not a delete
                    if unread:
                        box.select(_q(dst))
                        box.store(b"*", "-FLAGS", r"(\Seen)")
                        box.select(_q(src))
            box.expunge()
        finally:
            _logout(box)

    def hide(self, thread_id: str) -> None:
        self._move(thread_id, "INBOX", SNOOZE_FOLDER)

    def restore(self, thread_id: str) -> None:
        self._move(thread_id, SNOOZE_FOLDER, "INBOX", unread=True)

    def save_draft(self, to: str, subject: str, body: str, thread_id: str) -> str:
        msg = email.message.EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.user, to, subject
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid()
        if thread_id:
            msg["In-Reply-To"] = msg["References"] = thread_id
        msg.set_content(body)
        box = self._box()
        try:
            folder = self._drafts(box)
            box.append(_q(folder), r"(\Draft)", imaplib.Time2Internaldate(dt.datetime.now().timestamp()), msg.as_bytes())
        finally:
            _logout(box)
        return msg["Message-ID"]


def _logout(box) -> None:
    try:
        box.logout()
    except Exception:  # noqa: BLE001
        pass


# ================================================================ store + service

SCHEMA = """
CREATE TABLE IF NOT EXISTS followups(
  id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, subject TEXT, to_addr TEXT,
  sent_at TEXT NOT NULL, deadline TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
  last_checked TEXT, resolved_at TEXT, draft_id TEXT);
CREATE TABLE IF NOT EXISTS snoozes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, subject TEXT, sender TEXT,
  until TEXT NOT NULL, reason TEXT, status TEXT NOT NULL DEFAULT 'snoozed', created_at TEXT NOT NULL,
  resolved_at TEXT);
"""
ISO = "%Y-%m-%dT%H:%M:%S"


def _s(d: dt.datetime) -> str:
    return d.strftime(ISO)


def _d(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, ISO)


def _first(name: str) -> str:
    name = re.sub(r"<.*?>|\"", "", name).strip()
    return (name.split() or [""])[0].split("@")[0].capitalize() if name else ""


def default_nudge(m: Message) -> tuple[str, str]:
    """(subject, body) of the nudge. Plain and short; the user edits it and sends it."""
    who = _first(m.to)
    subj = m.subject if m.subject.lower().startswith("re:") else "Re: " + (m.subject or "my earlier message")
    topic = re.sub(r"^re:\s*", "", m.subject, flags=re.I) or "my earlier message"
    return subj, (f"Hi {who},\n\n" if who else "Hi,\n\n") + \
        f"Just following up on my note about \"{topic}\". Could you let me know when you get a chance?\n\nThanks"


class FollowupService:
    def __init__(self, backend: MailBackend, db_path: str | None = None, clock: Callable[[], dt.datetime] | None = None,
                 notify: Callable[[str, str], None] | None = None, drafter: Callable[[Message], tuple[str, str]] | None = None) -> None:
        self.backend = backend
        self.clock = clock or dt.datetime.now
        self.notify = notify or (lambda title, body: None)
        self.drafter = drafter or default_nudge
        self.emit: Callable[[str, dict], None] = lambda ev, data: None
        self.path = db_path or os.path.join(_state_dir(), "followups.db")
        self.lock = threading.RLock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        new = not os.path.exists(self.path)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if new or os.name != "nt":
            try:
                os.chmod(self.path, 0o600)  # subjects and addresses live here
            except OSError:
                pass

    def close(self) -> None:
        self.db.close()

    # ---- follow-ups
    def track(self, who: str = "", when: str = "") -> dict:
        """Watch the latest mail you sent (to `who`, if named) and flag it if nobody replies by the deadline."""
        now = self.clock()
        hint = "" if re.fullmatch(r"(?:he|she|they|them|him|her|it|this (?:person|guy)|that (?:person|guy)|)", who.strip().lower()) else who
        msg = self.backend.latest_sent(hint)
        if not msg:
            raise ValueError(f"I can't find a mail you sent to {who}" if hint else "I can't find a mail you sent")
        deadline = parse_when(when, now) if when.strip() else now + dt.timedelta(days=DEFAULT_WAIT_DAYS)
        if not deadline or deadline <= now:
            raise ValueError(f"I didn't get when: '{when}'")
        with self.lock:
            old = self.db.execute("SELECT id FROM followups WHERE thread_id=? AND status='waiting'", (msg.thread_id,)).fetchone()
            if old:
                self.db.execute("UPDATE followups SET deadline=? WHERE id=?", (_s(deadline), old["id"]))
                fid = old["id"]
            else:
                fid = self.db.execute(
                    "INSERT INTO followups(thread_id,subject,to_addr,sent_at,deadline) VALUES(?,?,?,?,?)",
                    (msg.thread_id, msg.subject, msg.to, _s(msg.date), _s(deadline))).lastrowid
            self.db.commit()
        return {"id": fid, "subject": msg.subject, "to": msg.to, "deadline": deadline}

    def cancel(self, who: str = "") -> list[dict]:
        who = who.strip().lower()
        with self.lock:
            rows = [r for r in self.db.execute("SELECT * FROM followups WHERE status='waiting' ORDER BY deadline")
                    if not who or who in (r["to_addr"] or "").lower() or who in (r["subject"] or "").lower()]
            if not who and rows:
                rows = rows[:1]
            for r in rows:
                self.db.execute("UPDATE followups SET status='cancelled', resolved_at=? WHERE id=?", (_s(self.clock()), r["id"]))
            self.db.commit()
        return [dict(r) for r in rows]

    def pending(self) -> dict:
        with self.lock:
            return {"followups": [dict(r) for r in self.db.execute("SELECT * FROM followups WHERE status='waiting' ORDER BY deadline")],
                    "snoozes": [dict(r) for r in self.db.execute("SELECT * FROM snoozes WHERE status='snoozed' ORDER BY until")]}

    # ---- snooze
    def snooze(self, when: str = "", from_mail_date: bool = False) -> dict:
        """Take the newest inbox mail out of the inbox until `when`, or until the date written in it."""
        now = self.clock()
        msg = self.backend.current_message()
        if not msg:
            raise ValueError("There's no mail to snooze")
        reason, until = "snoozed", None
        if from_mail_date or not when.strip():
            hit = mail_date_resurface(msg.body + "\n" + msg.subject, now)
            if hit:
                until, reason = hit[0], f"date in the mail: {hit[1].day} {hit[1]:%b}"
            elif from_mail_date:
                raise ValueError("I can't find a future date in that mail")
        if until is None:
            until = parse_when(when, now) if when.strip() else \
                (now + dt.timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        if not until or until <= now:
            raise ValueError(f"I didn't get when: '{when}'")
        self.backend.hide(msg.thread_id)
        with self.lock:
            sid = self.db.execute("INSERT INTO snoozes(thread_id,subject,sender,until,reason,created_at) VALUES(?,?,?,?,?,?)",
                                  (msg.thread_id, msg.subject, msg.sender, _s(until), reason, _s(now))).lastrowid
            self.db.commit()
        return {"id": sid, "subject": msg.subject, "sender": msg.sender, "until": until, "reason": reason}

    def unsnooze(self, which: str = "") -> list[dict]:
        which = which.strip().lower()
        with self.lock:
            rows = [r for r in self.db.execute("SELECT * FROM snoozes WHERE status='snoozed' ORDER BY until")
                    if not which or which in (r["subject"] or "").lower() or which in (r["sender"] or "").lower()]
            if not which:
                rows = rows[:1]
        for r in rows:
            self._return(r, "cancelled")
        return [dict(r) for r in rows]

    def _return(self, r: sqlite3.Row, status: str = "returned") -> None:
        self.backend.restore(r["thread_id"])
        with self.lock:
            self.db.execute("UPDATE snoozes SET status=?, resolved_at=? WHERE id=?", (status, _s(self.clock()), r["id"]))
            self.db.commit()

    # ---- the poll
    def tick(self) -> list[dict]:
        """Run on a timer. Returns what happened: {'kind': 'nudge'|'replied'|'return', ...}."""
        now = self.clock()
        events: list[dict] = []
        with self.lock:
            fups = [r for r in self.db.execute("SELECT * FROM followups WHERE status='waiting'")]
            snz = [r for r in self.db.execute("SELECT * FROM snoozes WHERE status='snoozed' AND until<=?", (_s(now),))]
        for r in fups:
            due = _d(r["deadline"]) <= now
            if not due and r["last_checked"] and now - _d(r["last_checked"]) < CHECK_EVERY:
                continue
            try:
                replies = self.backend.replies_since(r["thread_id"], _d(r["sent_at"]))
            except Exception:  # noqa: BLE001  (offline: try again next tick, never nudge on a failed check)
                continue
            if replies:
                self._finish("followups", r["id"], "replied", now)
                events.append({"kind": "replied", "id": r["id"], "subject": r["subject"], "from": replies[0].sender})
            elif due:
                orig = Message(r["thread_id"], r["subject"] or "", "", r["to_addr"] or "", _d(r["sent_at"]))
                subj, body = self.drafter(orig)
                try:
                    draft = self.backend.save_draft(r["to_addr"] or "", subj, body, r["thread_id"])
                except Exception:  # noqa: BLE001
                    continue
                with self.lock:
                    self.db.execute("UPDATE followups SET status='nudged', resolved_at=?, draft_id=? WHERE id=?",
                                    (_s(now), draft, r["id"]))
                    self.db.commit()
                events.append({"kind": "nudge", "id": r["id"], "subject": r["subject"], "to": r["to_addr"], "draft": draft})
                self.notify("No reply yet", f"{_first(r['to_addr'] or '') or 'They'} hasn't answered \"{r['subject']}\". "
                                            "A nudge is in your Drafts; check it and press Send.")
            else:
                with self.lock:
                    self.db.execute("UPDATE followups SET last_checked=? WHERE id=?", (_s(now), r["id"]))
                    self.db.commit()
        for r in snz:
            try:
                self._return(r)
            except Exception:  # noqa: BLE001
                continue
            events.append({"kind": "return", "id": r["id"], "subject": r["subject"], "sender": r["sender"]})
            self.notify("Snoozed mail is back", f"{r['subject']} ({r['sender']})")
        for e in events:
            self.emit("card", _card(e))
        return events

    def _finish(self, table: str, rid: int, status: str, now: dt.datetime) -> None:
        with self.lock:
            self.db.execute(f"UPDATE {table} SET status=?, resolved_at=? WHERE id=?", (status, _s(now), rid))
            self.db.commit()


def _card(e: dict) -> dict:
    title = {"nudge": "No reply yet", "return": "Snoozed mail is back", "replied": "They replied"}[e["kind"]]
    text = e.get("subject") or ""
    if e["kind"] == "nudge":
        text += " · nudge saved in Drafts"
    return {"type": "info", "icon": "mark_email_unread", "title": title, "text": text}


# ================================================================ words

PRONOUN = r"(?:he|she|they|them|him|her|it|[\w.'@+-]+(?: [\w.'-]+){0,2})"
NO_REPLY = r"(?:doesn'?t|does not|don'?t|do not|hasn'?t|has not|haven'?t|have not|won'?t|will not|never|fails? to|isn'?t)\s+" \
           r"(?:reply|replies|replied|respond|responds|responded|answer|answers|answered|write back|get back|come back|getting back)"
RULES: list[tuple[re.Pattern, Callable]] = []


def _rule(p: str):
    def deco(fn):
        RULES.append((re.compile(p, re.I), fn))
        return fn
    return deco


@_rule(r"^(?:remind me|ping me|tell me|let me know|nudge me|alert me)\s+(?:if|when|in case|unless)\s+(" + PRONOUN + r")\s+" + NO_REPLY +
       r"(?:\s+to me|\s+back)?(?:\s+to (?:this|that|my) (?:email|mail|message))?\s*(.*)$")
def _follow(m):
    who = m.group(1).strip()
    return {"do": "followup", "op": "track", "who": "" if who.lower() in ("he", "she", "they", "them", "him", "her", "it") else who,
            "when": m.group(2).strip()}


@_rule(r"^(?:follow up|follow-up|chase|nudge)\s+(?:with\s+|on\s+)?(?:(.+?)\s+)?(?:if (?:there(?:'s| is) )?no (?:reply|response|answer))\s*(.*)$")
def _follow2(m):
    return {"do": "followup", "op": "track", "who": (m.group(1) or "").strip(), "when": (m.group(2) or "").strip()}


@_rule(r"^(?:remind me to )?follow up (?:with\s+)?(.+?)\s+((?:in|after|on|by|next|tomorrow)\b.*)$")
def _follow3(m):
    return {"do": "followup", "op": "track", "who": m.group(1).strip(), "when": m.group(2).strip()}


@_rule(r"^snooze\s+(?:this|that|it|the|my|(?:the )?(?:latest|last|newest|current|open))(?:\s+(?:email|mail|message|thread|one))?"
       r"\s*(?:until|till|til|for|to|till)?\s*(.*)$")
def _snooze(m):
    when = m.group(1).strip()
    return {"do": "followup", "op": "snooze", "when": when,
            "from_mail": bool(re.search(r"\b(?:the )?(?:date|deadline|due date)\b.*\b(?:in|mentioned|it|mail|email)\b|^(?:the )?(?:date|deadline) in", when))}


@_rule(r"^(?:bring|resurface|unsnooze|wake)\s+(?:back\s+)?(?:the\s+)?(?:snoozed\s+)?(?:mail|email|message|it|this)?\s*(?:back)?$")
def _unsnooze(m):
    return {"do": "followup", "op": "unsnooze"}


@_rule(r"^(?:what|which|list|show)\b.*\b(?:follow[- ]?ups?|snoozed)\b.*$")
def _list(m):
    return {"do": "followup", "op": "list"}


@_rule(r"^(?:cancel|stop|forget|drop|remove)\s+(?:the |my )?(?:follow[- ]?up|tracking|reminder to follow up)(?:\s+(?:with|on|for)\s+(.+))?$")
def _cancel(m):
    return {"do": "followup", "op": "cancel", "who": (m.group(1) or "").strip()}


def match(text: str) -> dict | None:
    for rx, fn in RULES:
        m = rx.match(text.strip())
        if m:
            return fn(m)
    return None


def _when_s(d: dt.datetime, now: dt.datetime) -> str:
    day = "today" if d.date() == now.date() else "tomorrow" if d.date() == (now + dt.timedelta(days=1)).date() \
        else d.strftime("%a %d %b").replace(" 0", " ")
    return f"{day} at {d:%H:%M}"


_SERVICE: FollowupService | None = None


def service() -> FollowupService:
    global _SERVICE
    if _SERVICE is None:
        import quick
        _SERVICE = FollowupService(ImapBackend.from_config(), notify=quick.notify)
    return _SERVICE


def run_command(a: dict, svc: FollowupService | None = None) -> dict:
    """Run a parsed command; returns {'say', 'card'} like the other instant commands."""
    svc = svc or service()
    now = svc.clock()
    op = a["op"]
    if op == "track":
        r = svc.track(a.get("who", ""), a.get("when", ""))
        w = _when_s(r["deadline"], now)
        return {"say": f"OK, I'll check {w} and draft a nudge if there's no reply",
                "card": {"type": "info", "icon": "schedule_send", "title": f"Follow up {w}", "text": r["subject"] or r["to"]}}
    if op == "snooze":
        r = svc.snooze(a.get("when", ""), a.get("from_mail", False))
        w = _when_s(r["until"], now)
        return {"say": f"Snoozed until {w}", "card": {"type": "info", "icon": "snooze", "title": f"Snoozed until {w}", "text": r["subject"]}}
    if op == "unsnooze":
        rows = svc.unsnooze()
        return {"say": "Brought it back" if rows else "Nothing is snoozed"}
    if op == "cancel":
        rows = svc.cancel(a.get("who", ""))
        return {"say": "Follow-up cancelled" if rows else "No follow-up to cancel"}
    p = svc.pending()
    items = [f"Follow up: {r['subject']} ({_when_s(_d(r['deadline']), now)})" for r in p["followups"]] + \
            [f"Snoozed: {r['subject']} (back {_when_s(_d(r['until']), now)})" for r in p["snoozes"]]
    return {"say": f"{len(items)} waiting" if items else "No follow-ups or snoozed mail",
            "card": {"type": "notes", "title": "Mail follow-ups", "items": items or ["Nothing waiting"], "icon": "mail"}}


def start(emit: Callable[[str, dict], None], notify: Callable[[str, str], None] | None = None) -> threading.Thread | None:
    """Poll in the background. Quietly does nothing until mail is set up and something is being tracked."""
    def loop():
        import time
        while True:
            time.sleep(POLL_SECONDS)
            try:
                svc = service()
                svc.emit = emit
                if notify:
                    svc.notify = notify
                if svc.pending()["followups"] or svc.pending()["snoozes"]:
                    svc.tick()
            except Exception:  # noqa: BLE001  (not set up, offline: try again next round)
                pass
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
