"""wiring: the glue that makes the separate learning modules one learner.

Every module here is a library with a service; this one owns the flows that cross modules, so each of them is reachable
from a real turn:

  teach          "remember that ...", "from now on always ..."  -> facts_kind (pinned so the model sees them)
                 "watch me" / "this is how you do Z in W"       -> demo_recorder; "done" ends it, "yes save that" keeps it
  offer          a finished, untainted, multi-step task          -> "I can learn that. Say save that."
  save that      the user's yes                                  -> induce -> candidate skill -> promote.confirm_save
  failure        a failed turn                                   -> lessons.learn_from_failure (no model needed)
  compose        idle: repeated step runs across skills          -> a sub-skill candidate; once the user accepts it the
                 parents are rewritten to call it (a new revision, old one kept)

The module only ever acts on a clean user turn (voice, typed or ui, untainted): model, screen, web, file and clipboard
text can never answer an offer, start a demo or teach a fact. Every write goes through L.propose.

Service "wiring": handle(ctx) (core.intercept calls it first), offer_for(episode_id), pending(), adopt_extraction(id).
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

from .core import Handled, Kind, Op, Origin, Status, make_turn_ctx

_USER = (Origin.user_voice, Origin.user_typed, Origin.user_ui)
OFFER_TTL = 180.0
MIN_STEPS = 2
_SAVE = re.compile(r"^(?:(?:yes|yeah|yep|ok|okay|sure|please)[,\s]+)*(?:please\s+)?(?:save|learn|remember|keep)\s+"
                   r"(?:that|it|this|how you did that|that for next time|it for next time)[.!]*$", re.I)
_YES = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok|okay|do it|please do)[.!]*$", re.I)
_NO = re.compile(r"^(?:no|nope|nah|don'?t|do not|not now|never ?mind|cancel|skip(?: it)?|no thanks)(?:[\s,]+(?:save|learn|"
                 r"that|it|this))*[.!]*$", re.I)
_DONE = re.compile(r"^(?:(?:ok(?:ay)?|so)[,\s]+)?(?:done|i'?m done|that'?s it|that is it|finished|i'?m finished|"
                   r"stop recording|end (?:the )?(?:demo|recording)|save (?:the |this )?(?:demo|recording|skill))[.!]*$", re.I)
_CANCEL = re.compile(r"^(?:cancel|discard|forget|stop|never ?mind)(?:\s+(?:the|this|that))?(?:\s+(?:demo|recording|lesson))?[.!]*$", re.I)


def _clean_user(ctx) -> bool:
    return ctx is not None and ctx.origin in _USER and not ctx.tainted and bool(ctx.text)


class Wiring:
    def __init__(self, L) -> None:
        self.L = L
        self.lock = threading.RLock()
        self.offer: dict | None = None          # {"ep": id, "at": t}   a finished task waiting for "save that"
        self.review: dict | None = None         # {"kind": "demo", "at": t} a demo waiting for its one confirm
        self._last_compose = 0.0

    # ------------------------------------------------------------ helpers
    def _say(self, text: str, card: dict | None = None) -> Handled:
        return Handled(say=text, card=card)

    def _now(self) -> float:
        return self.L.clock()

    def _fresh(self, d: dict | None) -> bool:
        return bool(d) and self._now() - d["at"] <= OFFER_TTL

    def _demo(self):
        return self.L._services.get("demo_recorder")

    # ------------------------------------------------------------ intercept
    def handle(self, ctx) -> Handled | None:
        """Only answers while something is pending (a demo, an offer, a review); otherwise passes."""
        if self.L.mode == "off" or not _clean_user(ctx):
            return None
        text = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!:]?\s+", "", ctx.text.strip(), flags=re.I).strip()
        with self.lock:
            rec = self._demo()
            if rec is not None and rec.recording():
                if _DONE.match(text):
                    return self._finish_demo(ctx)
                if _CANCEL.match(text):
                    rec.cancel()
                    return self._say("Okay, I threw that recording away.")
                return None
            if self._fresh(self.review) and self.review.get("kind") == "demo":
                if _SAVE.match(text) or _YES.match(text):
                    return self._confirm_demo(ctx)
                if _NO.match(text) or _CANCEL.match(text):
                    self.review = None
                    rec and rec.cancel()
                    return self._say("Okay, I did not keep it.")
            if self._fresh(self.offer):
                if _SAVE.match(text) or _YES.match(text):
                    return self._accept_offer(ctx)
                if _NO.match(text):
                    self.offer = None
                    return self._say("Okay, I will not save that.")
            elif _SAVE.match(text):
                return self._save_last(ctx)
        return None

    # ------------------------------------------------------------ demo
    def start_demo(self, ctx, name: str, scope: str = "global") -> Handled:
        rec = self._demo()
        if rec is None:
            return self._say("I cannot record a demo right now.")
        try:
            rec.start(ctx, name)
        except Exception as e:  # noqa: BLE001
            return self._say(f"I cannot start watching: {e}")
        self.review = {"kind": "demo", "at": self._now(), "scope": scope, "state": "recording"}
        return self._say(f'Okay, show me how to "{name}". Tell me each step and I will do it and remember it. '
                         'Say "done" when you are finished.')

    def _finish_demo(self, ctx) -> Handled:
        rec = self._demo()
        sess = rec.current
        scope = (self.review or {}).get("scope", "global")
        try:
            sess.finish(ctx, commit=True, scope=scope)
        except Exception as e:  # noqa: BLE001
            rec.cancel()
            self.review = None
            return self._say(f"I could not save that demo: {e}")
        card = {}
        try:
            card = sess.review()
        except Exception:  # noqa: BLE001
            pass
        self.review = {"kind": "demo", "at": self._now(), "scope": scope, "state": "saved"}
        n = len(sess.steps)
        return self._say(f'I watched {n} step{"s" if n != 1 else ""} for "{sess.name}". Say "yes, save that" to keep it, '
                         'or "no" to drop it.', {"type": "learn-demo", **card} if card else None)

    def _confirm_demo(self, ctx) -> Handled:
        rec = self._demo()
        sess = rec.current
        try:
            it = sess.confirm(ctx)
        except Exception as e:  # noqa: BLE001
            self.review = None
            return self._say(f"I could not keep it: {e}")
        self.review = None
        if it is None:
            return self._say("I could not keep it.")
        return Handled(say=f'Learned "{sess.name}". Say it any time and I will do it without thinking.', item_id=it.id)

    # ------------------------------------------------------------ offers after a finished task
    def on_task_end(self, ctx=None, outcome: str = "", said: str = "", **_kw) -> None:
        if ctx is None or self.L.mode in ("off", "observe") or ctx.incognito:
            return
        L = self.L
        try:
            ep = L.store.get_episode(ctx.episode_id)
            if ep is None:
                return
            ok = str(outcome or "").lower() in ("done", "ok", "success", "completed")
            if not ok:
                self._lesson_from_failure(ep)
                return
            if ctx.replay or ctx.tainted or ep.tainted or ctx.origin not in _USER or ep.skill_used:
                return
            rec = self._demo()
            if rec is not None and rec.recording():
                return
            ind = L._services.get("induce")
            if ind is None:
                return
            base, why = ind.clean_steps(ep.steps)
            if not base or len(base) < MIN_STEPS:
                return
            others = [e for e in L.store.recent_episodes(30) if e.id != ep.id]
            ep2 = self._confirmable(ep)
            draft, why = ind.explain(ep2, others, use_brain=False)
            if draft is None:
                return
            with self.lock:
                self.offer = {"ep": ep.id, "at": self._now()}
            L.host.emit_card({"type": "learn-offer", "say": f'I can learn "{draft.trigger if isinstance(draft.trigger, str) else ep.request}".',
                              "episode": ep.id, "steps": len(base), "hint": 'Say "save that" to keep it.'})
        except Exception:  # noqa: BLE001
            self.L._err("wiring.on_task_end")

    @staticmethod
    def _confirmable(ep):
        """The episode as if the user had confirmed it (a copy; the stored one is only marked when they really say yes)."""
        import copy
        e2 = copy.copy(ep)
        e2.meta = dict(ep.meta or {}, confirmed=True)
        return e2

    def _lesson_from_failure(self, ep) -> None:
        lessons = self.L._services.get("lessons")
        if lessons is None or ep.tainted:
            return
        from . import lessons as lmod
        lmod.learn_from_failure(ep, self.L)

    def _accept_offer(self, ctx) -> Handled:
        ep_id = (self.offer or {}).get("ep")
        self.offer = None
        return self._save_episode(ctx, ep_id)

    def _save_last(self, ctx) -> Handled | None:
        """"save that" with no offer pending: the newest finished untainted task from the last few minutes."""
        for ep in self.L.store.recent_episodes(5):
            if not ep.tainted and ep.steps and self._now() - ep.started <= OFFER_TTL * 2:
                return self._save_episode(ctx, ep.id)
        return None

    def _save_episode(self, ctx, ep_id: str | None) -> Handled | None:
        L = self.L
        ep = L.store.get_episode(ep_id) if ep_id else None
        ind = L._services.get("induce")
        if ep is None or ind is None:
            return self._say("I do not have that task any more.")
        if ep.tainted:
            return self._say("That task read untrusted content, so I will not learn it.")
        ep = self._confirmable(ep)
        ep.feedback = list(ep.feedback or []) + [{"kind": "confirm_yes", "at": self._now()}]
        L.store.add_episode(ep)
        others = [e for e in L.store.recent_episodes(30) if e.id != ep.id]
        v = ind.submit(ep, others, use_brain=False)
        if v is None or not v.item_id or v.op in (Op.REJECT, Op.QUARANTINE):
            why = getattr(v, "reason", "") if v else "nothing replayable in it"
            return self._say(f"I could not turn that into a skill ({why}).")
        promote = L._services.get("promote")
        it = L.store.get(v.item_id)
        if promote is not None and it is not None and it.status == Status.candidate:
            promote.confirm_save(it.id, ctx)
            it = L.store.get(it.id)
        L.emit("on_item_change", item=it, op="ADD")
        trig = it.trigger_norm.split("\n")[0] if it else ""
        return Handled(say=f'Learned it. Next time say "{trig}" and I will do it. I will ask first for the first few runs.',
                       item_id=it.id if it else None)

    # ------------------------------------------------------------ teaching
    def on_teach(self, ctx=None, intent=None, result=None, kind=None, **_kw) -> None:
        if intent is None or result is None or result.get("handled") or not _clean_user(ctx):
            return
        k = getattr(intent, "kind", kind)
        if k in ("fact", "preference"):
            # "my work folder is ~/x" is a meaning to expand later ("open my work folder"), not a loose fact
            conc = self.L._services.get("concepts")
            got = conc.handle(ctx) if conc is not None and k == "fact" else None
            result["handled"] = got if isinstance(got, Handled) else self._teach_fact(ctx, intent)
        elif k in ("skill_request", "demo_start"):
            name = (getattr(intent, "trigger", "") or getattr(intent, "action_text", "") or "new skill").strip()
            result["handled"] = self.start_demo(ctx, name, getattr(intent, "scope", "global"))

    def _teach_fact(self, ctx, intent) -> Handled:
        facts = self.L._services.get("facts_kind")
        text = (intent.action_text or "").strip()
        if intent.kind == "preference" and intent.polarity == "never" and not re.match(r"(?i)(never|don'?t|do not)\b", text):
            text = "Never " + text
        elif intent.kind == "preference" and intent.polarity == "always" and not re.match(r"(?i)(always|i |my )", text):
            text = "Always " + text
        if facts is None or not text:
            return self._say("I did not catch what to remember.")
        v = facts.remember(ctx, text)
        if v.op in (Op.REJECT,):
            return self._say(f"I did not keep that ({v.reason}).")
        if v.op == Op.QUARANTINE:
            return self._say("I put that in the review list instead of learning it right away.")
        it = self.L.store.get(v.item_id) if v.item_id else None
        if it is not None and not it.pinned and it.status in (Status.active, Status.probation):
            self.L.pin(it.id)                # a thing the user told me goes to the model, not only to a search
        return Handled(say="Got it, I will remember that.", item_id=v.item_id)

    # ------------------------------------------------------------ idle: compose
    def on_idle(self, **_kw) -> None:
        now = self._now()
        if now - self._last_compose < 600 or self.L.mode != "on":
            return
        self._last_compose = now
        comp = self.L._services.get("compose")
        if comp is None:
            return
        try:
            skills = self.L.store.find(Kind.skill, status=[Status.active, Status.probation], limit=200)
            if len(skills) >= 2:
                ctx = make_turn_ctx("", Origin.model, now=now)
                comp.propose_extractions(ctx, sources=skills, min_len=2, min_count=2)
        except Exception:  # noqa: BLE001
            self.L._err("wiring.on_idle")

    def adopt_extraction(self, item_id: str) -> int:
        """A sub-skill candidate the user accepted: rewrite the parents it came from to call it. -> parents changed."""
        L = self.L
        it = L.store.get(item_id)
        comp_meta = ((it.body or {}).get("compose") or {}) if it else {}
        if not it or it.status not in (Status.active, Status.probation) or comp_meta.get("bound") or not comp_meta.get("rewrites"):
            return 0
        from . import compose as cm
        rw = cm.bind_child(comp_meta["rewrites"], it.id, None)
        n = 0
        now = L.clock()
        for pid, steps in rw.items():
            parent = L.store.get(pid)
            if not parent or parent.kind != Kind.skill or parent.status not in (Status.active, Status.probation):
                continue                                  # episodes are not rewritten, only live skills
            b = dict(parent.body or {})
            old = int(b.get("srev", 1))
            hist = list(b.get("revisions") or []) + [{"rev": old, "steps": b.get("steps", []), "reason": b.get("rev_reason", ""),
                                                      "at": b.get("rev_at", 0.0)}]
            b.update(steps=steps, srev=old + 1, parent=old, revisions=hist[-20:], rev_at=now,
                     rev_reason=f"uses sub-skill {it.id[-6:]} (accepted by you)")
            saved = L.store.put(parent.replace(body=b), "wiring", "rewritten to call its sub-skill")
            L.emit("on_item_change", item=saved, op="REVISION")
            n += 1
        body = dict(it.body)
        body["compose"] = dict(comp_meta, bound=True)
        L.store.put(it.replace(body=body), "wiring", "sub-skill bound")
        return n


def _on_item_change(L, item=None, op: str = "", **_kw) -> None:
    w = L._services.get("wiring")
    if isinstance(w, Wiring) and item is not None and item.kind == Kind.skill and (item.body or {}).get("compose", {}).get("rewrites"):
        if item.status in (Status.active, Status.probation):
            w.adopt_extraction(item.id)


def register(L) -> None:
    w = Wiring(L)
    L.register_service("wiring", w)
    L.on("on_task_end", lambda L_, **kw: w.on_task_end(**kw), 94)
    L.on("on_teach", lambda L_, **kw: w.on_teach(**kw), 40)
    L.on("on_idle", lambda L_, **kw: w.on_idle(**kw), 70)
    L.on("on_item_change", _on_item_change, 70)
