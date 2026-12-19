"""notes_kind: per-app notes ("what works in Firefox") stored as Kind.note items scoped to `app:<slug>`.

Replaces the old app-notes/<app>.md files (unlocked appends, no junk filter, no provenance):
  draft_note(app, text, ctx)      -> Draft          build a note draft (cleaned, scoped to the app)
  save_note_shim(app, text, ctx)  -> Verdict        drop-in for nimbusd.save_note; goes through L.propose
  load(app, limit=30)             -> list[Item]     newest `limit` notes for that app only
  render(app)                     -> str            "- note" lines for the prompt
  import_legacy(app_notes_dir)    -> int            one-way import of old .md files as candidates

Every write is serialised by one process-wide lock (check + propose is atomic), so concurrent threads cannot
double-insert. Originals in app-notes/ are only ever read, never changed: they stay as the backup.
Notes written by the model are untrusted-ish (candidate); text from tainted sources is quarantined by core.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Any

from .core import Draft, Item, Kind, Op, Origin, Status, Trust, Verdict, make_turn_ctx, normalize, trust_for
from . import core as _core

NOTE_MAX = 240
MIN_LEN = 8
MAX_LEGACY_BYTES = 512 * 1024      # a runaway old file must not stall startup
MAX_LEGACY_LINES = 300
LOAD_STATUSES = (Status.active, Status.probation, Status.candidate)
_LOCK = threading.RLock()
_L: Any = None

# the old self-written filler: "...the thing that works is number 7: ..."
_JUNK_NUMBER = re.compile(r"\bnumber\s+\d+\b", re.I)


def slug(app: str) -> str:
    """Same naming rule the old files used, so firefox.md maps to app:firefox."""
    return re.sub(r"[^\w.-]+", "_", (app or "").strip().lower()).strip("_")[:60]


def scope_for(app: str) -> str:
    s = slug(app)
    return f"app:{s}" if s else ""


def clean(text: str) -> str:
    t = " ".join((text or "").split())
    t = re.sub(r"^[-*•]\s+", "", t)
    return t[:NOTE_MAX].strip()


def is_junk(text: str) -> bool:
    t = clean(text)
    return len(t) < MIN_LEN or bool(_JUNK_NUMBER.search(t)) or not re.search(r"[a-zA-Z]{3}", t)


def _learner():
    return _L or _core.get()


def draft_note(app: str, text: str, ctx=None) -> Draft:
    """A note draft for `app`. Raises ValueError when there is no app or no text."""
    scope, t = scope_for(app), clean(text)
    if not scope:
        raise ValueError("a note needs an app")
    if not t:
        raise ValueError("empty note")
    src = ctx.origin.value if ctx is not None else "model"
    return Draft(Kind.note, t, "", {"app": slug(app)}, scope, src, t)


def load(app: str, limit: int = 30, statuses=LOAD_STATUSES) -> list[Item]:
    """Newest `limit` notes of this app, oldest first. Other apps' notes never appear."""
    L, scope = _learner(), scope_for(app)
    if L is None or not scope:
        return []
    items = L.store.find(kind=Kind.note, scope=scope, status=list(statuses), limit=1000)
    items.sort(key=lambda i: (i.created, i.id))
    return items[-max(0, int(limit)):] if limit else []


def render(app: str, limit: int = 30) -> str:
    return "\n".join(f"- {i.text}" for i in load(app, limit))


def _existing(L, scope: str, text: str) -> Item | None:
    """Same note in ANY state (find() hides tombstoned/archived rows by default, which let forgotten notes come back)."""
    n = normalize(text)
    for i in L.store.find(kind=Kind.note, scope=scope, status=list(Status), limit=5000):
        if normalize(i.text) == n:
            return i
    return None


def save_note_shim(app: str, text: str, ctx=None) -> Verdict:
    """Replacement for the direct file append. Never raises."""
    L = _learner()
    if L is None:
        return Verdict(Op.REJECT, None, "learning not running")
    try:
        if ctx is None:
            ctx = make_turn_ctx("", Origin.model, app=app, now=L.clock())
        d = draft_note(app, text, ctx)
        if ctx.origin == Origin.model and is_junk(d.text):
            return Verdict(Op.REJECT, None, "junk")
        with _LOCK:
            old = _existing(L, d.scope, d.text)
            if old is not None and old.superseded_by is None:
                if old.status == Status.tombstone:
                    # the user forgot this: only the user may teach it again, never the model or a page
                    if trust_for(ctx) < Trust.USER_VOICE:
                        return Verdict(Op.REJECT, old.id, "you asked me to forget this")
                elif old.status in (Status.disabled, Status.archived) and trust_for(ctx) < Trust.USER_VOICE:
                    return Verdict(Op.NOOP, old.id, "already known")
                elif old.status not in (Status.disabled, Status.archived):
                    return Verdict(Op.NOOP, old.id, "already known")
            return L.propose(ctx, d)
    except ValueError as e:
        return Verdict(Op.REJECT, None, str(e))
    except Exception as e:  # noqa: BLE001
        return Verdict(Op.REJECT, None, f"error: {type(e).__name__}")


def import_legacy(app_notes_dir: str) -> int:
    """Read app-notes/*.md ('- note' lines) into candidate notes. Returns how many were newly added.
    Skips junk, duplicates and short lines; leaves the files untouched. Safe to run repeatedly."""
    L = _learner()
    if L is None or not app_notes_dir or not os.path.isdir(app_notes_dir):
        return 0
    added = 0
    for fn in sorted(os.listdir(app_notes_dir)):
        if not fn.endswith(".md"):
            continue
        app = fn[:-3]
        try:
            with open(os.path.join(app_notes_dir, fn), encoding="utf-8", errors="replace") as f:
                lines = [ln[2:] for ln in f.read(MAX_LEGACY_BYTES).splitlines() if ln.startswith("- ")][-MAX_LEGACY_LINES:]
        except OSError:
            continue
        seen: set[str] = set()
        for ln in lines:
            t = clean(ln)
            if is_junk(t) or normalize(t) in seen:
                continue
            seen.add(normalize(t))
            # model-origin, untainted: legacy notes were model-written, so they land as candidates
            ctx = make_turn_ctx("", Origin.model, app=app, now=L.clock())
            try:
                d = draft_note(app, t, ctx)
            except ValueError:
                continue
            d = Draft(d.kind, d.text, d.trigger, {**d.body, "legacy": True}, d.scope, "legacy-import", d.evidence_text)
            with _LOCK:
                if _existing(L, d.scope, d.text) is not None:
                    continue
                v = L.propose(ctx, d)
            if v.op == Op.ADD:
                added += 1
    return added


def register(L) -> None:
    global _L
    _L = L
    L.register_service("notes_kind", __import__(__name__, fromlist=["x"]))
