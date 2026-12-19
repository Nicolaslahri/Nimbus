"""peek: turn an IGNORE decision into the short label the bar shows ("ignored: TV audio").

Pure functions, no I/O, no threads. Imported only by the wiring module (pipeline).

``classify(decision)`` -> ``(kind, label)``
  kind   stable machine word for the bar's icon / colour
         (ask, media, echo, call, other, voice, noise, partial, not_me, system, muted)
  label  two or three words for a one-line peek: "TV audio", "my own voice", ...

The first matching rule wins; rules are ordered by how sure the reason is.
"""
from __future__ import annotations

from .core import Decision, Verdict

__all__ = ["classify", "peek_payload", "QUIET_CODES", "KINDS"]

KINDS = ("ask", "media", "echo", "call", "other", "voice", "noise", "partial", "not_me", "system", "muted")

# (reason code, kind, label), strongest evidence first.
_RULES: tuple[tuple[str, str, str], ...] = (
    ("tts_echo", "echo", "my own voice"),
    ("hallucination", "noise", "noise"),
    ("hint_echo", "noise", "noise"),
    ("play_corr", "media", "TV audio"),
    ("media_mode", "media", "TV audio"),
    ("call_mode", "call", "you are on a call"),
    ("other_addressee", "other", "talking to someone else"),
    ("spk_low", "voice", "not your voice"),
    ("incomplete", "partial", "unfinished sentence"),
    ("llm_no", "not_me", "not for me"),
    ("followup_expired", "not_me", "no wake word"),
    ("queue_drop", "system", "busy, dropped"),
    ("decode_timeout", "system", "could not decode"),
    ("forced_idle", "system", "reset"),
    ("stale", "system", "too late"),
    ("low_conf", "noise", "unclear"),
    ("empty", "noise", "nothing heard"),
    ("too_short", "noise", "too short"),
)

# Reasons that are not worth a peek at all: nothing was really said.
QUIET_CODES = frozenset({"empty", "too_short", "enrolling"})


def classify(d: Decision) -> tuple[str, str]:
    if d.verdict is Verdict.ASK:
        return "ask", "not sure that was for me"
    codes = {r.code for r in d.reasons}
    for code, kind, label in _RULES:
        if code in codes:
            return kind, label
    return "not_me", "not for me"


def peek_payload(d: Decision, explain: str = "") -> dict | None:
    """The ``ignored`` line for the shell, or None when this one is not worth showing."""
    if d.verdict not in (Verdict.IGNORE, Verdict.ASK):
        return None
    codes = list(d.codes())
    text = (d.text or "").strip()
    if d.verdict is Verdict.ASK:       # unsure band: a visible "say Nimbus first" peek instead of silence
        if not text:
            return None
        return {"ignored": text, "kind": "ask", "label": "not sure that was for me", "codes": codes,
                "reason": explain, "p": round(float(d.p), 3), "utt_id": d.utt_id}
    if not text and not any(c in codes for c in ("decode_timeout", "queue_drop", "forced_idle")):
        return None
    if codes and all(c in QUIET_CODES for c in codes):
        return None
    kind, label = classify(d)
    return {"ignored": text, "kind": kind, "label": label, "codes": codes,
            "reason": explain, "p": round(float(d.p), 3), "utt_id": d.utt_id}
