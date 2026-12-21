"""Questions to the user and their answers: plan card, repo pick, secret field, elevation handoff.

Daemon -> UI is an event; UI -> daemon is a cmd with the same id. Answers never pass through a model."""
from __future__ import annotations

import threading
import time


class Interact:
    def __init__(self, emit):
        self.emit = emit
        self.cv = threading.Condition()
        self.answers: dict[str, object] = {}
        self.pending: set[str] = set()
        self.picks: dict[str, list] = {}       # open "Which one?" questions: id -> candidates (a spoken answer picks)
        self.open: dict[str, str] = {}          # every open question: id -> event (repo_plan, elevate, ...)

    def ask(self, event: str, payload: dict, timeout: float = 600, cancel: threading.Event | None = None):
        """Emit `event` with a fresh id and wait. Returns the answer, or None on timeout or cancel."""
        qid = f"rs{time.time_ns()}"
        with self.cv:
            self.pending.add(qid)
            self.open[qid] = event
            if event == "repo_pick":
                self.picks[qid] = list(payload.get("candidates") or [])
        self.emit(event, dict(payload, id=qid, timeout_s=timeout))
        deadline = time.monotonic() + timeout
        try:
            with self.cv:
                while qid not in self.answers:
                    if cancel is not None and cancel.is_set():
                        return None
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                    self.cv.wait(min(left, 0.25))
                return self.answers.pop(qid)
        finally:
            with self.cv:
                self.pending.discard(qid)
                self.answers.pop(qid, None)
                self.picks.pop(qid, None)
                self.open.pop(qid, None)

    def answer(self, qid: str, value) -> bool:
        """False when nobody is waiting for that id (late or forged answers are ignored)."""
        with self.cv:
            if qid not in self.pending:
                return False
            self.answers[qid] = value
            self.cv.notify_all()
            return True

    def voice_pick(self, text: str):
        """A spoken answer to the open "Which one?" list: (id, index or None for "none of these", label) or None when
        the words are not an answer to it (then they are an ordinary request). Owner 2026-12-21: "it doesn't listen,
        I have to click"."""
        import re  # noqa: PLC0415
        with self.cv:
            if not self.picks:
                return None
            qid, cands = next(reversed(self.picks.items()))
        t = re.sub(r"^\W*(?:sonic|nimbus)\W+", "", text.lower()).strip(" .!?")
        if re.fullmatch(r"(?:none(?: of (?:these|them|those))?|neither|nothing|no(?:ne)?|cancel|not (?:these|those|any(?: of (?:these|them))?)|"
                        r"none of these(?: ones)?|search again|something else)", t):
            return qid, None, "none of these"
        ords = {"first": 0, "one": 0, "1": 0, "1st": 0, "second": 1, "two": 1, "2": 1, "2nd": 1, "third": 2, "three": 2, "3": 2,
                "3rd": 2, "fourth": 3, "four": 3, "4": 3, "4th": 3, "fifth": 4, "five": 4, "5": 4, "5th": 4}
        m = re.fullmatch(r"(?:(?:pick|take|choose|use|open|set up|install|go with)\s+)?(?:the\s+)?(?:number\s+)?"
                         r"(first|second|third|fourth|fifth|last|one|two|three|four|five|[1-5](?:st|nd|rd|th)?)(?:\s+one)?", t)
        if m:
            i = len(cands) - 1 if m.group(1) == "last" else ords.get(m.group(1), -1)
            if 0 <= i < len(cands):
                c = cands[i]
                return qid, i, f"{c.get('owner')}/{c.get('name')}"
        stop = {"the", "one", "that", "this", "with", "pick", "take", "choose", "open", "repo", "please", "and", "from"}
        words = {w for w in re.findall(r"[a-z0-9]+", t) if len(w) >= 3 and w not in stop}
        best, score = None, 0
        for i, c in enumerate(cands):
            toks = set(re.findall(r"[a-z0-9]+", f"{c.get('owner', '')} {c.get('name', '')}".lower()))
            s = len(words & toks)
            if s > score:
                best, score = i, s
        anchored = re.match(r"^(?:the|pick|take|choose|go with|use|install|set up)\b", t) or re.search(r"\bone$", t)
        if best is not None and len(words) <= 4 and (score >= 2 or (score >= 1 and anchored)):
            c = cands[best]
            return qid, best, f"{c.get('owner')}/{c.get('name')}"
        return None

    def voice_answer(self, text: str):
        """A spoken answer to whatever setup question is open: (cmd dict for Service.handle_cmd, what to say) or None.
        The plan card (install / cancel), the admin-rights card (done / skip) and the repo list. A secret is never
        answered by voice. Owner 2026-12-21: "can't speak here as well"."""
        import re  # noqa: PLC0415
        with self.cv:
            if not self.open:
                return None
            qid, event = next(reversed(self.open.items()))
        t = re.sub(r"^\W*(?:sonic|nimbus)\W+", "", text.lower()).strip(" .!?")
        yes = re.fullmatch(r"(?:yes|yeah|yep|sure|ok(?:ay)?|install(?: it)?|go(?: ahead)?|do it|start|set (?:it )?up|confirm|"
                           r"go for it|let'?s go|proceed|continue|carry on|done|finished|i did it|it'?s done)(?: please)?", t)
        no = re.fullmatch(r"(?:no|nope|cancel|stop|don'?t|never ?mind|forget it|skip(?: it)?|not now|abort)(?: please)?", t)
        if event == "repo_plan" and (yes or no):
            return {"cmd": "repo_plan", "id": qid, "decision": "yes" if yes else "no"}, ("Installing" if yes else "Cancelled")
        if event == "elevate" and (yes or no):
            return {"cmd": "elevate_done", "id": qid, "ok": bool(yes)}, ("Carrying on" if yes else "Skipped")
        if event == "repo_pick":
            vp = self.voice_pick(text)
            if vp:
                q, idx, label = vp
                return {"cmd": "repo_pick", "id": q, "choice": idx}, ("None of these, searching again" if idx is None else f"Picked {label}")
        return None

    def owns(self, qid: str) -> bool:
        with self.cv:
            return qid in self.pending
