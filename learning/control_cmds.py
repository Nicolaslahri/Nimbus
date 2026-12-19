"""control_cmds: the user's control surface over everything Nimbus has learned. Plain dict cards, no UI code.

Three entry points, all of which end in Learner control methods (so every change is in the changelog and undoable):
  handle_command(msg)          stdin {"cmd":"learn","op":...} from the UI  -> card (never raises)
  handle_utterance(intent,ctx) "what have you learned", "forget X", "undo that", "stop learning", "why did you do that"
                               -> Handled | None.  handle(ctx) is the same thing with the intent parsed from ctx.text
                               and is what core's intercept() calls first.
  export_bundle / debug_bundle / learned_chip   helpers for export, the debug report and result cards

Ops for handle_command: list get review why edit forget restore purge undo redo confirm pin unpin disable enable toggle
accept reject export import teach_start teach_stop mode incognito stats changelog debug.

Safety rules kept here:
  * only an untainted user turn (voice/typed/ui) can use the utterance surface; model/system/tainted turns get None.
  * forget = tombstone, restorable for 30 days (RESTORE_DAYS). purge is the only hard delete and needs confirm=True and
    an item that is already forgotten. forget("all") needs ref "everything" (or everything=True) plus confirm=True; by
    voice that is a two-step "forget everything" then "yes, forget everything".
  * restoring or enabling an item the user never vouched for (trust below USER_CONFIRMED) puts it back as a candidate,
    never straight to active, so it cannot skip the confirm step.
  * exports drop any item that scans as a secret, and imports land in the review queue as EXTERNAL quarantine.
"""
from __future__ import annotations

import builtins
import json
import os
import re
import tempfile
from typing import Any

from .core import (Draft, Handled, Item, Kind, Op, Origin, Risk, Status, Trust, builtin_secret_scan,
                   make_turn_ctx, normalize, trust_for)

RESTORE_DAYS = 30
RESTORE_S = RESTORE_DAYS * 86400
PENDING_TTL = 60.0
UNDO_WINDOW_S = 300.0
MAX_IMPORT_BYTES = 5_000_000
KIND_ORDER = ("skill", "rule", "fact", "lesson", "concept", "note")
KIND_LABEL = {"skill": "Skills", "rule": "Rules", "fact": "Facts", "lesson": "Lessons", "concept": "Concepts",
              "note": "Notes"}
TRUST_LABEL = {4: "you told me", 3: "you showed me", 2: "you confirmed", 1: "I observed it", 0: "unverified"}
LIVE = (Status.active, Status.probation, Status.candidate, Status.suspect, Status.disabled)
EXPORTABLE = (Status.active, Status.probation, Status.candidate)
USER_ORIGINS = (Origin.user_voice, Origin.user_typed, Origin.user_ui)
OPS = ("list", "get", "review", "why", "edit", "forget", "restore", "purge", "undo", "redo", "confirm", "pin", "unpin",
       "disable", "enable", "toggle", "accept", "reject", "export", "import", "teach_start", "teach_stop", "mode",
       "incognito", "stats", "changelog", "debug")
FILLER = {"about", "the", "a", "an", "my", "to", "how", "that", "i", "said", "rule", "skill", "of"}
MAX_UNDO = 50
_HOME = os.path.expanduser("~")
_ID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


# ================================================================ small helpers
def _ago(now: float, t: float | None) -> str:
    if not t:
        return "never"
    d = max(0, now - t)
    for lim, unit, n in ((60, "s", 1), (3600, "m", 60), (86400, "h", 3600)):
        if d < lim:
            return f"{int(d // n)}{unit} ago" if unit != "s" else "just now"
    return f"{int(d // 86400)}d ago"


def _clip(s: Any, n: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _scan(L, text: str) -> bool:
    """True if text looks like it holds a secret (core's built-in scan plus the secrets_guard module when loaded)."""
    if not text:
        return False
    return bool(builtin_secret_scan(text) or L._svc("secrets_guard", "scan", text))


def _strings(x: Any):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _strings(v)


def _scrub_paths(x: Any) -> Any:
    """Replace the home directory with ~ everywhere in a JSON-like value."""
    if isinstance(x, str):
        return x.replace(_HOME, "~") if _HOME and len(_HOME) > 1 else x
    if isinstance(x, dict):
        return {k: _scrub_paths(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_scrub_paths(v) for v in x]
    return x


def _redact(L, s: str) -> str:
    """Blank anything secret-looking in free text (used where an item cannot simply be dropped: logs, errors)."""
    from . import core
    out = s or ""
    for rx in getattr(core, "_SECRET_RE", []):
        out = rx.sub("[redacted]", out)
    if hasattr(core, "_CARD_RE"):
        out = core._CARD_RE.sub(lambda m: "[redacted]" if builtin_secret_scan(m.group(0)) else m.group(0), out)
    red = getattr(L.service("secrets_guard"), "redact", None) if L.has_service("secrets_guard") else None
    if callable(red):
        try:
            r = red(out)
            out = r if isinstance(r, str) else out
        except Exception:  # noqa: BLE001
            pass
    return _scrub_paths(out)


def _triggers(it: Item) -> list[str]:
    return [t for t in (it.trigger_norm or "").split("\n") if t]


def _app_of(scope: str) -> str:
    return scope[4:] if scope.startswith("app:") else ""


class ControlCmds:
    def __init__(self, learner) -> None:
        self.L = learner
        self._pending: dict | None = None
        self._loose = False

    # ------------------------------------------------------------ cards
    def item_card(self, it: Item) -> dict:
        L, now = self.L, self.L.clock()
        conf = L.item_conf(it, now)
        body = it.body or {}
        risk = str(body.get("risk", "")) if isinstance(body, dict) else ""
        chips = [it.status.value, TRUST_LABEL.get(int(it.trust), "unverified"), f"{round(conf * 100)}% sure"]
        chips.append(f"used {it.uses}x" if it.uses else "not used yet")
        if it.last_used:
            chips.append("last " + _ago(now, it.last_used))
        if it.pinned:
            chips.append("pinned")
        if it.status in (Status.candidate, Status.suspect):
            chips.append("needs your OK")
        if risk in (Risk.confirm.value, Risk.never_replay.value):
            chips.append("asks before it runs" if risk == Risk.confirm.value else "never runs by itself")
        card = {"id": it.id, "kind": it.kind.value, "scope": it.scope, "app": _app_of(it.scope), "text": _clip(it.text, 300),
                "triggers": _triggers(it), "trust": int(it.trust), "trust_label": TRUST_LABEL.get(int(it.trust), ""),
                "conf": round(conf, 2), "uses": it.uses, "successes": it.successes, "failures": it.failures,
                "last_used": it.last_used or None, "last_used_ago": _ago(now, it.last_used), "status": it.status.value,
                "pinned": it.pinned, "created": it.created, "source": it.source, "chips": chips}
        steps = body.get("steps") if isinstance(body, dict) else None
        if isinstance(steps, list):
            card["steps"] = len(steps)
        if it.status == Status.tombstone:
            until = (it.deleted_at or now) + RESTORE_S
            card["restorable_until"] = until
            card["can_restore"] = now <= until
        card["actions"] = self._actions(it)
        return card

    @staticmethod
    def _actions(it: Item) -> list[str]:
        if it.status == Status.tombstone:
            return ["restore", "purge"]
        a = ["edit", "forget", "pin" if not it.pinned else "unpin"]
        a.append("enable" if it.status == Status.disabled else "disable")
        if it.status in (Status.candidate, Status.suspect, Status.probation) and int(it.trust) < int(Trust.USER_CONFIRMED):
            a.append("confirm")
        return a + ["why"]

    def list_card(self, kind: str | None = None, scope: str | None = None, status: str | None = None,
                  q: str | None = None, limit: int = 200) -> dict:
        L = self.L
        items = L.list(kind, status, scope, q, limit)
        if q and not items:
            items = [i for i in self._search(q, status=None, limit=limit)]
        groups: dict[tuple, list] = {}
        for it in items:
            groups.setdefault((it.kind.value, _app_of(it.scope)), []).append(self.item_card(it))
        order = {k: n for n, k in enumerate(KIND_ORDER)}
        out = [{"kind": k, "label": KIND_LABEL.get(k, k.title()) + (f" in {app}" if app else " (everywhere)"),
                "app": app, "items": sorted(v, key=lambda c: (-c["pinned"], -c["conf"]))}
               for (k, app), v in sorted(groups.items(), key=lambda kv: (order.get(kv[0][0], 9), kv[0][1] != "", kv[0][1]))]
        n = len(items)
        pending = len(L.store.quarantine_list("pending", 1000))
        forgotten = len(L.store.find(status=Status.tombstone, limit=1000))
        say = (f"I have learned {n} thing{'s' if n != 1 else ''}" + (f" about {q}" if q else "") + "."
               if n else "I have not learned anything" + (f" about {q}" if q else "") + " yet.")
        if pending:
            say += f" {pending} waiting for your OK."
        return {"type": "learned-list", "ok": True, "say": say, "count": n, "groups": out, "pending_review": pending,
                "forgotten": forgotten, "mode": L.mode, "incognito": L.incognito(),
                "filters": {"kind": kind, "scope": scope, "status": status, "q": q},
                "actions": ["review", "undo", "export", "import"] + (["restore"] if forgotten else [])}

    def review_card(self, limit: int = 50) -> dict:
        L = self.L
        entries = []
        for q in L.review_queue(limit):
            d = q.get("draft") or {}
            prov = q.get("provenance") or {}
            text = _clip(d.get("text", ""), 240)
            if prov.get("tainted"):
                src = "it came from " + (", ".join(map(str, prov.get("taint") or [])) or "something you did not say")
            elif prov.get("origin") == "system" or q.get("reason") == "imported bundle":
                src = "it came from an imported file"
            else:
                src = "the " + str(q.get("reason") or "safety check") + " check held it"
            steps = (d.get("body") or {}).get("steps") if isinstance(d.get("body"), dict) else None
            entries.append({"id": q["id"], "kind": d.get("kind", ""), "scope": d.get("scope", "global"), "text": text,
                            "triggers": d.get("trigger") if isinstance(d.get("trigger"), list) else
                            ([d["trigger"]] if d.get("trigger") else []),
                            "steps": len(steps) if isinstance(steps, list) else 0, "state": q.get("state", ""),
                            "reason": q.get("reason", ""), "source": src, "at": q.get("at"),
                            "trust": prov.get("trust", 0),
                            "question": f"Nimbus wants to remember: {text}. Approve?", "actions": ["accept", "reject"]})
        say = (f"{len(entries)} thing{'s' if len(entries) != 1 else ''} waiting for your OK." if entries
               else "Nothing is waiting for your OK.")
        return {"type": "learned-review", "ok": True, "say": say, "count": len(entries), "items": entries}

    def why_card(self, item_id: str | None = None, episode_id: str | None = None) -> dict:
        L = self.L
        it = L.store.get(item_id) if item_id else None
        ep = None
        if not it and not episode_id and L.has_service("retrieval"):
            # the retrieval module knows which learned items the last turn actually used (notes, lessons, skills)
            last = getattr(L, "_retrieval_last", None) or {}
            try:
                txt = L.service("retrieval").explain()
            except Exception:  # noqa: BLE001
                txt, last = "", {}
            ids = [i for i in last.get("ids", []) if L.store.get(i)]
            if txt and ids:
                cards = [self.item_card(L.store.get(i)) for i in ids]
                return {"type": "learned-why", "ok": True, "item": cards[0], "items": cards, "episode": last.get("episode"),
                        "say": _redact(L, txt), "actions": ["edit", "forget", "disable"]}
        if not it:
            ep = L.store.get_episode(episode_id) if episode_id else next(iter(L.store.recent_episodes(1)), None)
            if ep and ep.skill_used:
                it = L.store.get(ep.skill_used)
        if not it:
            return {"type": "learned-why", "ok": True, "item": None, "episode": ep.id if ep else None,
                    "say": "That was not something I learned. I worked it out from your request."}
        ev = L.store.evidence(it.id, 5)
        log = [r for r in L.store.changelog(it.id, 5)]
        card = self.item_card(it)
        origin = {"user_voice": "you told me", "user_typed": "you typed it", "demo": "you showed me"}.get(it.source, "")
        say = f"I did that because of something I learned: {_clip(it.text, 140)}. " + \
              f"It is {TRUST_LABEL.get(int(it.trust), 'unverified')}, {round(card['conf'] * 100)}% sure, used {it.uses} times."
        return {"type": "learned-why", "ok": True, "item": card, "episode": ep.id if ep else None, "say": say,
                "origin": origin or it.source, "evidence": ev, "history": [
                    {"at": r["at"], "op": r["op"], "actor": r["actor"], "reason": r["reason"]} for r in log],
                "actions": ["edit", "forget", "disable"]}

    def result(self, op: str, ok: bool, say: str, item: Item | None = None, **extra) -> dict:
        card: dict = {"type": "learned-result", "op": op, "ok": ok, "say": say}
        if item is not None:
            card["item"] = self.item_card(item)
        card.update(extra)
        if ok and op != "undo":
            card.setdefault("actions", ["undo"])
        return card

    def error(self, op: str, msg: str, **extra) -> dict:
        return {"type": "learned-error", "op": op, "ok": False, "say": msg, "error": msg, **extra}

    def learned_chip(self, items: Any) -> dict | None:
        """Metadata for result cards: 'Used something I learned', tap to see, edit, forget. items = ids and/or Items."""
        out = []
        for x in items or []:
            it = x if isinstance(x, Item) else self.L.store.get(str(x))
            if it is not None and it.status not in (Status.tombstone,):
                out.append({"id": it.id, "kind": it.kind.value, "text": _clip(it.text, 80), "trust": int(it.trust)})
        if not out:
            return None
        n = len(out)
        return {"learned": {"label": "Used " + (_clip(out[0]["text"], 40) if n == 1 else f"{n} things I learned"),
                            "items": out, "actions": ["why", "edit", "forget"]}}

    # ------------------------------------------------------------ resolving what the user means
    def _search(self, ref: str, status: Any = None, limit: int = 10) -> list[Item]:
        """Items matching free text. FTS first, then a token-subset scan so short words still match."""
        L = self.L
        ref = (ref or "").strip()
        if not ref:
            return []
        if _ID_RE.match(ref.upper()):
            it = L.store.get(ref.upper()) or L.store.get(ref)
            if it:
                return [it]
        it = L.store.get(ref)
        if it:
            return [it]
        want = set(normalize(ref).split()) - FILLER
        pool = L.store.find(status=status, limit=2000, include_dead=status is not None) if status else \
            L.store.find(limit=2000)
        scored = []
        for it in pool:
            hay = normalize(" ".join([it.text, it.trigger_norm.replace("\n", " ")]))
            toks = set(hay.split())
            if hay == normalize(ref):
                scored.append((3, it))
            elif want and want <= toks:
                scored.append((2, it))
        if not scored:
            for it in L.store.find(q=ref, status=status, limit=limit, include_dead=status is not None):
                scored.append((1, it))
        scored.sort(key=lambda s: (-s[0], -int(s[1].pinned), -(s[1].last_used or s[1].created)))
        if scored and scored[0][0] == 3:
            return [i for sc, i in scored if sc == 3][:limit]
        self._loose = bool(scored) and scored[0][0] == 1
        return [i for _, i in scored][:limit]

    def _resolve_one(self, ref: str, status: Any = None):
        """-> (item, None) | (None, [candidates]) | (None, []). A word-overlap guess is never acted on alone: the
        user is asked to pick it, so "forget the rule about coffee" cannot erase an unrelated note."""
        self._loose = False
        c = self._search(ref, status=status)
        if len(c) == 1 and not self._loose:
            return c[0], None
        return None, c

    @staticmethod
    def _bookkeeping(r: dict) -> bool:
        """Evidence counters the system bumps after a turn: not something the user taught, so not 'the last thing'."""
        return r.get("label") == "evidence" and r.get("actor") == "system"

    def _last_changed(self, undone: int = 0) -> dict | None:
        for r in self.L.store.changelog(None, 200):
            if r["undone"] == undone and r["op"] != "PURGE" and not self._bookkeeping(r):
                return r
        return None

    # ------------------------------------------------------------ mutations (all through Learner control methods)
    def forget(self, ref: str, *, confirm: bool = False, everything: bool = False) -> dict:
        L = self.L
        ref = (ref or "").strip()
        if ref.lower() in ("all", "everything"):
            if not (confirm is True and (everything is True or ref.lower() == "everything")):
                n = len(L.store.find(status=list(LIVE), limit=100000))
                return {"type": "learned-confirm", "op": "forget", "ok": False, "needs_confirm": True, "count": n,
                        "say": f"This forgets all {n} things I learned. Say or send \"forget everything\" and confirm to go ahead. "
                               f"You can restore them for {RESTORE_DAYS} days.",
                        "confirm": {"op": "forget", "id": "everything", "confirm": True}}
            ids = [i.id for i in L.store.find(status=list(LIVE), limit=100000)]
            with L.store.batch("forget everything"):
                for i in ids:
                    L.forget(i)
            return self.result("forget", True, f"Forgot everything I learned ({len(ids)} items). Say undo within "
                               f"{RESTORE_DAYS} days to bring it back.", count=len(ids))
        it, many = self._resolve_one(ref)
        if it is None:
            if many:
                return self._choose("forget", many)
            return self.error("forget", f"I have nothing learned that matches {ref!r}.")
        done = L.forget(it.id)
        if done is None:
            return self.error("forget", "Could not forget that.")
        return self.result("forget", True, f"Forgot: {_clip(it.text, 100)}. Say undo to bring it back "
                           f"(or restore it within {RESTORE_DAYS} days).", done, restorable_until=L.clock() + RESTORE_S,
                           actions=["undo", "restore"])

    def _choose(self, op: str, items: list[Item]) -> dict:
        items = items[:5]
        self._pending = {"kind": "choose", "op": op, "ids": [i.id for i in items], "ts": self.L.clock()}
        return {"type": "learned-choose", "op": op, "ok": False, "needs_choice": True,
                "say": f"Which one should I {op}? " + " ".join(f"{n}. {_clip(i.text, 60)}." for n, i in enumerate(items, 1)),
                "choices": [{"n": n, **self.item_card(i)} for n, i in enumerate(items, 1)]}

    def restore(self, ref: str) -> dict:
        L = self.L
        it, many = self._resolve_one(ref, status=Status.tombstone)
        if it is None:
            return self._choose("restore", many) if many else self.error("restore", "I have nothing forgotten that matches.")
        if it.status != Status.tombstone:
            return self.result("restore", True, "That is already back.", it, actions=[])
        if L.clock() - (it.deleted_at or 0) > RESTORE_S:
            return self.error("restore", f"That was forgotten more than {RESTORE_DAYS} days ago, so it can no longer be restored.")
        with L.store.batch("restore"):
            back = L.restore(it.id)
            back = self._cap_status(back)
        return self.result("restore", True, "Restored: " + _clip(it.text, 100) +
                           ("" if back and back.status == Status.active else ". It needs your OK before I use it."), back)

    def _cap_status(self, it: Item | None) -> Item | None:
        """Anything the user never vouched for goes back as a candidate, not active (no skipping the confirm step)."""
        if it is not None and it.status == Status.active and int(it.trust) < int(Trust.USER_CONFIRMED):
            return self.L.store.set_status(it.id, Status.candidate, "user", "needs confirmation after restore/enable")
        return it

    def enable(self, ref: str) -> dict:
        L = self.L
        it, many = self._resolve_one(ref)
        if it is None:
            return self._choose("enable", many) if many else self.error("enable", "No match.")
        with L.store.batch("enable"):
            back = self._cap_status(L.enable(it.id))
        return self.result("enable", True, "Turned on: " + _clip(it.text, 100), back)

    def _by_id(self, op: str, id: str, fn, say: str) -> dict:
        it = self.L.store.get(str(id or ""))
        if it is None:
            it, many = self._resolve_one(str(id or ""))
            if it is None:
                return self._choose(op, many) if many else self.error(op, "No match.")
        res = fn(it.id)
        if res is None:
            return self.error(op, "Nothing changed.")
        return self.result(op, True, say.format(t=_clip(it.text, 100)), res if isinstance(res, Item) else self.L.store.get(it.id))

    def purge(self, ref: str, *, confirm: bool = False, all_forgotten: bool = False) -> dict:
        """The only hard delete. Needs confirm=True, and only already-forgotten items qualify."""
        L = self.L
        if all_forgotten or ref.strip().lower() in ("forgotten", "all forgotten"):
            dead = L.store.find(status=Status.tombstone, limit=100000)
        else:
            it = L.store.get(ref)
            if it is None:
                return self.error("purge", "No such item.")
            if it.status != Status.tombstone:
                return self.error("purge", "Forget it first; only forgotten items can be erased for good.")
            dead = [it]
        if not dead:
            return self.error("purge", "Nothing forgotten to erase.")
        if confirm is not True:
            return {"type": "learned-confirm", "op": "purge", "ok": False, "needs_confirm": True, "count": len(dead),
                    "say": f"This erases {len(dead)} forgotten item(s) for good. It cannot be undone. Confirm to go ahead.",
                    "confirm": {"op": "purge", "id": ref, "confirm": True, "all_forgotten": bool(all_forgotten)}}
        n = sum(1 for d in dead if L.purge(d.id, confirmed=True))
        return {"type": "learned-result", "op": "purge", "ok": True, "count": n, "say": f"Erased {n} item(s) for good."}

    def undo(self, n: int = 1) -> dict:
        L = self.L
        n = max(1, min(int(n), MAX_UNDO))
        rows = [r for r in L.store.changelog(None, 600) if r["undone"] == 0 and r["op"] != "PURGE"]
        if not any(not self._bookkeeping(r) for r in rows):
            return self.error("undo", "Nothing to undo.")
        labels, seen, wanted, depth = [], set(), set(), 0
        for r in rows:                       # walk back from the newest batch until n real changes are covered
            if r["batch_id"] in seen:
                continue
            seen.add(r["batch_id"])
            depth += 1
            if not self._bookkeeping(r):
                labels.append(r["label"] or r["reason"] or r["op"])
                wanted.add(r["batch_id"])
            if len(wanted) >= n:
                break
        ids = L.undo(depth)
        cards = [self.item_card(i) for i in (L.store.get(x) for x in dict.fromkeys(ids)) if i]
        return {"type": "learned-result", "op": "undo", "ok": True, "say": f"Undid: {', '.join(labels[:n])}.",
                "items": cards, "count": len(set(ids)), "actions": ["redo"]}

    def redo(self) -> dict:
        ids = self.L.redo()
        if not ids:
            return self.error("redo", "Nothing to redo.")
        cards = [self.item_card(i) for i in (self.L.store.get(x) for x in dict.fromkeys(ids)) if i]
        return {"type": "learned-result", "op": "redo", "ok": True, "say": "Redone.", "items": cards,
                "count": len(set(ids)), "actions": ["undo"]}

    def edit(self, id: str, text: Any = None, trigger: Any = None, body: Any = None) -> dict:
        L = self.L
        if text is None and trigger is None and body is None:
            return self.error("edit", "Say what to change: text, trigger or body.")
        v = L.edit(str(id), text, trigger, body)
        if v.op == Op.REJECT:
            return self.error("edit", {"looks like a secret": "That looks like a secret, so I will not store it."}.get(
                v.reason, v.reason or "Could not edit."))
        return self.result("edit", True, "Updated.", L.store.get(str(id)))

    def accept(self, qid: str) -> dict:
        v = self.L.accept(str(qid))
        if v.op == Op.REJECT:
            return self.error("accept", {"not pending": "That is no longer waiting.",
                                         "looks like a secret": "It looked like a secret, so I dropped it."}.get(v.reason, v.reason))
        return self.result("accept", True, "OK, I will remember that.", self.L.store.get(v.item_id) if v.item_id else None)

    def reject(self, qid: str) -> dict:
        qid = str(qid)
        was_item = self.L.store.get(qid) is not None
        if not was_item and not self.L.store.quarantine_get(qid):
            return self.error("reject", "No such item waiting.")
        self.L.reject(qid)
        return self.result("reject", True, "OK, I will not remember that.", self.L.store.get(qid) if was_item else None,
                           actions=["undo"] if was_item else [])

    def set_mode(self, mode: str) -> dict:
        try:
            m = self.L.set_mode(mode)
        except ValueError as e:
            return self.error("mode", str(e))
        say = {"on": "Learning is on.", "ask": "Learning is on; I will ask before I save anything.",
               "observe": "Paused: I will not learn from what you say. Say \"start learning\" to resume.",
               "off": "Learning is fully off, including voice controls. Turn it back on from the Learned panel."}[m]
        return {"type": "learned-result", "op": "mode", "ok": True, "mode": m, "say": say}

    def set_incognito(self, on: bool | None) -> dict:
        v = self.L.incognito(on if on is not None else not self.L.incognito())
        return {"type": "learned-result", "op": "incognito", "ok": True, "incognito": v,
                "say": "Incognito: nothing from now on is learned or recorded." if v else "Incognito is off."}

    # ------------------------------------------------------------ teach by demonstration (delegates to demo_recorder)
    def teach_start(self, name: str, ctx=None) -> dict:
        rec = self.L._services.get("demo_recorder")
        if rec is None:
            return self.error("teach_start", "Teaching by demonstration is not available.")
        ctx = ctx or make_turn_ctx(name, Origin.user_ui, now=self.L.clock())
        try:
            s = rec.start(ctx, name)
        except Exception as e:  # noqa: BLE001
            return self.error("teach_start", str(e))
        return {"type": "learned-result", "op": "teach_start", "ok": True, "name": s.name,
                "say": f"Recording '{s.name}'. Do the steps, then say stop teaching.", "actions": ["teach_stop"]}

    def teach_stop(self, ctx=None, cancel: bool = False) -> dict:
        rec = self.L._services.get("demo_recorder")
        s = getattr(rec, "current", None) if rec is not None else None
        if s is None or s.state not in ("recording", "review"):
            return self.error("teach_stop", "I am not recording anything.")
        if cancel:
            rec.cancel()
            return {"type": "learned-result", "op": "teach_stop", "ok": True, "say": "Cancelled, nothing saved."}
        ctx = ctx or make_turn_ctx("", Origin.user_ui, now=self.L.clock())
        try:
            s.finish(ctx)
            card = s.review()
        except Exception as e:  # noqa: BLE001
            return self.error("teach_stop", str(e))
        card.setdefault("say", f"Saved '{s.name}' for your OK. Confirm it to use it.")
        return card

    # ------------------------------------------------------------ export / import / debug
    def export_bundle(self, path: str | None = None, kinds: Any = None) -> dict:
        """Write learned items to a JSON bundle. Anything that scans as a secret is dropped, home paths become ~."""
        L = self.L
        ks = {Kind(k).value for k in ([kinds] if isinstance(kinds, str) else (kinds or []))}
        items = L.store.find(status=list(EXPORTABLE), limit=100000)
        out, skipped = [], 0
        for it in items:
            if ks and it.kind.value not in ks:
                continue
            d = it.to_dict()
            d.update(id="", superseded_by=None, source=d.get("source", "")[:40])
            if any(_scan(L, s) for s in _strings(d)) or any(_scan(L, s) for s in _strings(it.body)):
                skipped += 1
                continue
            out.append(_scrub_paths(d))
        if not path:
            d0 = os.path.join(L.host.config_dir(), "learning", "exports")
            path = os.path.join(d0, "learned-%d.json" % int(L.clock()))
        path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {"nimbus_learning": 1, "exported": L.clock(), "kinds": sorted(ks) or "all", "items": out}
        blob = json.dumps(data, indent=1, ensure_ascii=False, default=str)
        if builtin_secret_scan(blob):          # last line of defence: the whole file must scan clean
            raise ValueError("export refused: bundle still scans as holding a secret")
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(blob)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return {"type": "learned-export", "op": "export", "ok": True, "path": path, "count": len(out),
                "skipped_secrets": skipped,
                "say": f"Exported {len(out)} item(s) to {path}." + (f" Left out {skipped} that looked like secrets." if skipped else "")}

    def import_bundle(self, path: str) -> dict:
        """Imported items are EXTERNAL: they land in the review queue and nothing is active until you approve it."""
        L = self.L
        p = os.path.abspath(os.path.expanduser(str(path or "")))
        if not os.path.isfile(p):
            return self.error("import", "I cannot find that file.")
        if os.path.getsize(p) > MAX_IMPORT_BYTES:
            return self.error("import", "That file is too big to be a Nimbus bundle.")
        try:
            with builtins.open(p, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return self.error("import", "That file is not a Nimbus bundle.")
        if not isinstance(data, dict) or data.get("nimbus_learning") != 1 or not isinstance(data.get("items"), list):
            return self.error("import", "That file is not a Nimbus bundle.")
        total = len(data["items"])
        try:
            n = L.import_bundle(p)
        except Exception as e:  # noqa: BLE001
            return self.error("import", f"Import failed: {e}")
        return {"type": "learned-import", "op": "import", "ok": True, "count": n, "skipped": max(0, total - n),
                "say": f"Imported {n} item(s) into the review queue. Nothing is used until you approve it.",
                "actions": ["review"]}

    def debug_bundle(self) -> dict:
        """Safe summary for debug_report: counts, modes, scrubbed errors. No item text, no request text."""
        L = self.L
        try:
            from . import LOAD_ERRORS
        except Exception:  # noqa: BLE001
            LOAD_ERRORS = {}
        items = L.store.find(status=list(LIVE) + [Status.tombstone], limit=5000, include_dead=True)
        eps = L.store.recent_episodes(20)
        out = {"stats": L.stats(), "load_errors": {k: _redact(L, str(v))[:300] for k, v in LOAD_ERRORS.items()},
               "errors": [_redact(L, str(e))[-400:] for e in L.errors[-20:]],
               "items": [{"id": i.id, "kind": i.kind.value, "status": i.status.value, "trust": int(i.trust),
                          "conf": round(L.item_conf(i), 2), "uses": i.uses, "scope": i.scope} for i in items[:500]],
               "changelog": [{"at": r["at"], "op": r["op"], "actor": r["actor"], "item": r["item_id"],
                              "undone": r["undone"]} for r in L.store.changelog(None, 30)],
               "episodes": [{"id": e.id, "outcome": e.outcome, "steps": len(e.steps), "app": e.app,
                             "skill_used": e.skill_used, "tainted": e.tainted} for e in eps],
               "pending_review": len(L.store.quarantine_list("pending", 1000))}
        blob = json.dumps(out, default=str)
        if builtin_secret_scan(blob):
            out["errors"], out["load_errors"] = ["[withheld: scan hit]"], {}
        return out

    # ------------------------------------------------------------ the command surface
    def handle_command(self, msg: dict) -> dict:
        op = "?"
        try:
            msg = dict(msg or {})
            op = str(msg.get("op") or "list").lower()
            if op not in OPS:
                return self.error(op, f"Unknown learn op {op!r}.", ops=list(OPS))
            return getattr(self, "_op_" + op)(msg)
        except PermissionError as e:
            return self.error(op, str(e))
        except Exception as e:  # noqa: BLE001
            self.L._err(f"control_cmds.{op}")
            return self.error(op, f"{type(e).__name__}: {_redact(self.L, str(e))}"[:200])

    def _id(self, m: dict) -> str:
        v = m.get("id") or m.get("ref") or m.get("q") or ""
        return str(v)

    def _op_list(self, m):
        return self.list_card(m.get("kind"), m.get("scope") or (("app:" + m["app"]) if m.get("app") else None),
                              m.get("status"), m.get("q"), int(m.get("limit", 200)))

    def _op_get(self, m):
        it = self.L.store.get(self._id(m))
        return self.result("get", True, _clip(it.text, 120), it, actions=[]) if it else self.error("get", "No such item.")

    def _op_review(self, m): return self.review_card(int(m.get("limit", 50)))
    def _op_why(self, m): return self.why_card(m.get("id"), m.get("episode"))
    def _op_edit(self, m): return self.edit(self._id(m), m.get("text"), m.get("trigger"), m.get("body"))
    def _op_forget(self, m): return self.forget(self._id(m), confirm=m.get("confirm") is True, everything=m.get("everything") is True)
    def _op_restore(self, m): return self.restore(self._id(m))
    def _op_purge(self, m): return self.purge(self._id(m), confirm=m.get("confirm") is True, all_forgotten=m.get("all_forgotten") is True)
    def _op_undo(self, m): return self.undo(max(1, int(m.get("n", 1))))
    def _op_redo(self, m): return self.redo()
    def _op_confirm(self, m): return self._by_id("confirm", self._id(m), self.L.confirm_item, "Confirmed: {t}")
    def _op_pin(self, m): return self._by_id("pin", self._id(m), lambda i: self.L.pin(i, m.get("pinned", True) is not False), "Pinned: {t}")
    def _op_unpin(self, m): return self._by_id("unpin", self._id(m), lambda i: self.L.pin(i, False), "Unpinned: {t}")
    def _op_disable(self, m): return self._by_id("disable", self._id(m), self.L.disable, "Turned off: {t}")
    def _op_enable(self, m): return self.enable(self._id(m))
    def _op_accept(self, m): return self.accept(self._id(m))
    def _op_reject(self, m): return self.reject(self._id(m))
    def _op_export(self, m): return self.export_bundle(m.get("path"), m.get("kinds") or m.get("kind"))
    def _op_import(self, m): return self.import_bundle(m.get("path"))
    def _op_teach_start(self, m): return self.teach_start(str(m.get("name") or m.get("text") or ""))
    def _op_teach_stop(self, m): return self.teach_stop(cancel=m.get("cancel") is True)
    def _op_stats(self, m): return {"type": "learned-stats", "ok": True, **self.L.stats()}
    def _op_debug(self, m): return {"type": "learned-debug", "ok": True, **self.debug_bundle()}

    def _op_mode(self, m): return self.set_mode(str(m.get("mode", "on")))

    def _op_incognito(self, m):
        return self.set_incognito(m.get("on") if isinstance(m.get("on"), bool) else None)

    def _op_changelog(self, m):
        rows = self.L.store.changelog(m.get("id"), int(m.get("limit", 50)))
        return {"type": "learned-changelog", "ok": True, "rows": rows, "say": f"{len(rows)} recent change(s)."}

    def _op_toggle(self, m):
        """With an id: switch that item on/off. Without: pause/resume learning (on <-> observe)."""
        ref = self._id(m)
        if ref:
            it = self.L.store.get(ref)
            if it is None:
                return self.error("toggle", "No such item.")
            return self.enable(it.id) if it.status == Status.disabled else self._by_id("toggle", it.id, self.L.disable, "Turned off: {t}")
        if m.get("mode"):
            return self.set_mode(str(m["mode"]))
        return self.set_mode("on" if self.L.mode != "on" else "observe")

    # ------------------------------------------------------------ voice / typed
    _LEAD = re.compile(r"^(?:(?:hey|ok|okay)\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|will you\s+)?")
    _KINDS = {"skill": "skill", "skills": "skill", "rule": "rule", "rules": "rule", "fact": "fact", "facts": "fact",
              "lesson": "lesson", "lessons": "lesson", "note": "note", "notes": "note"}

    def parse(self, text: str) -> tuple[str, dict] | None:
        t = re.sub(r"[?.!,]+$", "", (text or "").strip().lower())
        t = self._LEAD.sub("", t).strip()
        if not t or len(t) > 160:
            return None
        if re.fullmatch(r"(?:what|which)(?: have| did| do)? you (?:have )?(?:learn(?:ed|t)|(?:ve )?learn(?:ed|t))"
                        r"(?:(?: so far| until now| lately| today)*)(?:\s+(?:about|in|for|on)\s+(.+))?", t) or \
                re.fullmatch(r"what (?:have|did) you (?:learn(?:ed|t)|remember(?:ed)?)(?: so far)?(?:\s+(?:about|in|for)\s+(.+))?", t) or \
                re.fullmatch(r"what you(?:'ve| have)? learn(?:ed|t)", t):
            m = re.search(r"\b(?:about|in|for|on)\s+(.+)$", t)
            return "list", {"q": m.group(1).strip() if m else ""}
        m = re.fullmatch(r"(?:show|list|open)(?: me)?(?: (?:all|everything))?(?: (?:of )?(?:the|your))?\s*"
                         r"(?:what you(?:'ve| have) learn(?:ed|t)|learned(?: things| list)?|learning(?: list)?|"
                         r"learned (skills|rules|facts|lessons|notes)|what you know about me)", t)
        if m:
            return "list", {"kind": self._KINDS.get(m.group(1) or "", "")}
        if re.fullmatch(r"(?:what do you want to remember|show (?:the )?review queue|anything (?:to review|waiting)|"
                        r"what(?:'s| is) waiting for (?:my )?(?:ok|approval)|review (?:what you(?:'ve| have) learn(?:ed|t)|the queue))", t):
            return "review", {}
        if re.fullmatch(r"(?:why did you (?:do|say) (?:that|this)|why (?:did you do|do you do) that|why'd you do that|"
                        r"how did you know (?:that|how to do that)|what made you do that|why that)", t):
            return "why", {}
        if re.fullmatch(r"(?:stop|pause) learning(?: from me)?", t):
            return "mode", {"mode": "observe"}
        if re.fullmatch(r"(?:turn learning off|disable learning|learning off)", t):
            return "mode", {"mode": "off"}
        if re.fullmatch(r"(?:start|resume|enable|turn on) learning(?: again)?|learn again|turn learning on|learning on", t):
            return "mode", {"mode": "on"}
        if re.fullmatch(r"(?:ask me before (?:you )?learn(?:ing)?(?: anything)?)", t):
            return "mode", {"mode": "ask"}
        if re.fullmatch(r"(?:go incognito|incognito(?: mode)?(?: on)?|turn (?:on )?incognito(?: on)?)", t):
            return "incognito", {"on": True}
        if re.fullmatch(r"(?:stop incognito|leave incognito|incognito(?: mode)? off|turn incognito off|exit incognito)", t):
            return "incognito", {"on": False}
        if re.fullmatch(r"undo (?:the )?(?:last )?(?:thing )?(?:you )?(?:learn(?:ed|t|ing)|what you (?:just )?learn(?:ed|t))", t):
            return "undo", {"explicit": True}
        if re.fullmatch(r"undo (?:that|it|the last (?:change|thing))", t):
            return "undo", {"explicit": False}
        if re.fullmatch(r"redo (?:that|it|the last (?:change|thing)|what you learn(?:ed|t))", t):
            return "redo", {}
        if re.fullmatch(r"export (?:what you(?:'ve| have) learn(?:ed|t)|(?:your |my )?(?:learning|learned (?:skills|things)|memory))", t):
            return "export", {}
        if re.fullmatch(r"(?:yes[, ]*)?(?:approve|accept|remember)(?: (?:that|it|this|the (?:last )?one))?", t) and t != "remember":
            return "approve", {}
        if re.fullmatch(r"(?:reject|decline|(?:do not|don't|dont) remember)(?: (?:that|it|this|the (?:last )?one))?", t):
            return "reject", {}
        if re.fullmatch(r"(?:forget|unlearn) (?:everything|all(?: of)?(?: (?:that|it|this|what you(?:'ve| have) learn(?:ed|t)))?|"
                        r"everything you(?:'ve| have) learn(?:ed|t))", t) or t in ("forget all", "unlearn everything"):
            return "forget_all", {}
        m = re.fullmatch(r"(?:forget|unlearn)\s+(?:(?:about|how to|the rule|the skill|that i said|what i said about)\s+)?(.+)", t)
        if m:
            ref = m.group(1).strip()
            if ref in ("it", "about it", "this", "them", "that"):
                return ("forget_last", {}) if ref == "that" else None     # "forget it" is just an idiom
            return "forget", {"ref": ref}
        m = re.fullmatch(r"(?:permanently|for good) (?:forget|delete|erase) (?:everything|all)(?: you(?:'ve| have) forgotten)?", t) or \
            re.fullmatch(r"(?:erase|purge|empty) (?:the |all )?(?:forgotten|forgotten things)(?: for good)?", t)
        if m:
            return "purge_all", {}
        m = re.fullmatch(r"restore (.+)", t) or re.fullmatch(r"(?:bring back|unforget) (.+)", t)
        if m and m.group(1) not in ("that file", "the window", "window"):
            return "restore", {"ref": re.sub(r"^(?:the )?(?:forgotten )?", "", m.group(1)).strip()}
        return self._parse_show(text)

    def _parse_show(self, text: str) -> tuple[str, dict] | None:
        """The looser wordings ("what do you remember", "what did I teach you", "list my shortcuts"): the teach parser knows them."""
        try:
            from . import teach_parser
            it = teach_parser.parse(text)
            about, hit = "", False
            if it is not None and it.kind == "show_learned":
                about, hit = str((it.slots or {}).get("about") or ""), True
            elif re.fullmatch(r"(?:what did i teach you|(?:list|show|what are)(?: me)?(?: all)?(?: of)? my "
                              r"(?:taught |learned )?(?:shortcuts|rules|skills|lessons|phrases))", re.sub(r"[?.!,]+$", "", text.strip().lower())):
                hit = True
            if not hit:
                return None
            return "list", {"q": "" if about in ("", "me") else about}
        except Exception:  # noqa: BLE001
            return None

    def handle(self, ctx) -> Handled | None:
        return self.handle_utterance(None, ctx)

    def handle_utterance(self, intent: Any, ctx) -> Handled | None:
        L = self.L
        if ctx is None or ctx.origin not in USER_ORIGINS or ctx.tainted or getattr(ctx, "replay", False):
            return None
        if trust_for(ctx) < Trust.USER_VOICE:
            return None
        text = ctx.text or ""
        now = L.clock()
        if self._pending and now - self._pending["ts"] > PENDING_TTL:
            self._pending = None
        if self._pending:
            r = self._answer_pending(text, ctx)
            if r is not None:
                return r
        if isinstance(intent, str):
            intent = {"intent": intent}
        if isinstance(intent, dict) and intent.get("intent"):
            name, args = str(intent["intent"]), {k: v for k, v in intent.items() if k != "intent"}
        else:
            p = self.parse(text)
            if p is None:
                return None
            name, args = p
        if self._pending:
            self._pending = None
        try:
            return self._dispatch(name, args, ctx)
        except Exception:  # noqa: BLE001
            L._err("control_cmds.utterance")
            return Handled(say="I could not do that just now.")

    def _h(self, card: dict, item_id: str | None = None) -> Handled:
        it = card.get("item") or {}
        return Handled(say=card.get("say"), card=card, item_id=item_id or it.get("id"))

    def _dispatch(self, name: str, a: dict, ctx) -> Handled | None:
        L = self.L
        if name in ("list", "learned"):
            c = self.list_card(a.get("kind") or None, None, None, a.get("q") or None)
            if a.get("q") and not c["count"]:
                c["say"] = f"I have not learned anything about {a['q']}."
            return self._h(c)
        if name == "review":
            return self._h(self.review_card())
        if name == "why":
            return self._h(self.why_card())
        if name == "mode":
            return self._h(self.set_mode(a.get("mode", "on")))
        if name == "incognito":
            return self._h(self.set_incognito(bool(a.get("on", True))))
        if name == "export":
            return self._h(self.export_bundle())
        if name == "redo":
            if not any(r["undone"] == 1 for r in L.store.changelog(None, 200)):
                return None
            return self._h(self.redo())
        if name == "undo":
            return self._undo_utterance(a)
        if name in ("approve", "accept", "reject"):
            q = L.review_queue(5)
            if not q:
                return None                       # nothing waiting: not ours
            if len(q) > 1:
                return self._h(self.review_card())
            if name != "reject":
                prov = q[0].get("provenance") or {}
                if prov.get("tainted") or prov.get("origin") == "system" or q[0].get("reason") == "imported bundle" \
                        or prov.get("source") == "audit":
                    # something that came from outside, or a safety hold: a spoken "ok" is not enough, show it first
                    c = self.review_card()
                    c["say"] = "That one did not come from you, so I will not approve it by voice. " + c["say"] + \
                               " Open the review list and approve it there."
                    return self._h(c)
            return self._h(self.accept(q[0]["id"]) if name != "reject" else self.reject(q[0]["id"]))
        if name == "forget_all":
            n = len(L.store.find(status=list(LIVE), limit=100000))
            if not n:
                return Handled(say="I have not learned anything, so there is nothing to forget.")
            self._pending = {"kind": "forget_all", "ts": L.clock(), "count": n}
            c = self.forget("everything")
            c["say"] = f"That forgets all {n} things I learned. Say \"yes, forget everything\" to confirm."
            return self._h(c)
        if name == "purge_all":
            dead = L.store.find(status=Status.tombstone, limit=100000)
            if not dead:
                return Handled(say="Nothing forgotten to erase.")
            self._pending = {"kind": "purge_all", "ts": L.clock(), "count": len(dead)}
            c = self.purge("forgotten")
            c["say"] = f"That erases {len(dead)} forgotten items for good, with no undo. Say \"yes, erase them permanently\" to confirm."
            return self._h(c)
        if name == "forget_last":
            r = self._last_changed()
            if not r or L.clock() - r["at"] > UNDO_WINDOW_S or r["op"] not in ("ADD", "UPDATE", "SUPERSEDE"):
                return None
            return self._h(self.forget(r["item_id"]))
        if name == "forget":
            return self._h(self.forget(str(a.get("ref", ""))))
        if name == "restore":
            return self._h(self.restore(str(a.get("ref", ""))))
        return None

    def _undo_utterance(self, a: dict) -> Handled | None:
        L = self.L
        r = self._last_changed()
        if r is None:
            return Handled(say="Nothing to undo.", card=self.error("undo", "Nothing to undo.")) if a.get("explicit") else None
        if not a.get("explicit"):
            # bare "undo that": ours only when the last thing that happened was a learning change, not an action
            if L.clock() - r["at"] > UNDO_WINDOW_S:
                return None
            last = next(iter(L.store.recent_episodes(1)), None)
            if last is not None and last.started > r["at"]:
                return None                       # an action ran after it: leave "undo that" to corrections
        return self._h(self.undo())

    def _answer_pending(self, text: str, ctx) -> Handled | None:
        p, t = self._pending, re.sub(r"[?.!,]+", " ", (text or "").lower()).strip()
        yes = bool(re.search(r"\b(?:yes|yep|yeah|confirm|confirmed|do it|go ahead|sure)\b", t))
        no = bool(re.search(r"\b(?:no|nope|cancel|stop|never ?mind|don'?t|abort)\b", t))
        if p["kind"] == "choose":
            n = {"first": 1, "one": 1, "1": 1, "second": 2, "two": 2, "2": 2, "third": 3, "three": 3, "3": 3,
                 "fourth": 4, "four": 4, "4": 4, "fifth": 5, "five": 5, "5": 5}
            m = re.fullmatch(r"(?:the |number |option )?(first|second|third|fourth|fifth|[1-5]|one|two|three|four|five)(?: one)?", t)
            if no and not m:
                self._pending = None
                return Handled(say="OK, left as it is.")
            if not m or n[m.group(1)] > len(p["ids"]):
                return None
            self._pending = None
            ref = p["ids"][n[m.group(1)] - 1]
            c = {"forget": self.forget, "restore": self.restore, "enable": self.enable}.get(p["op"], self.forget)(ref)
            return self._h(c)
        if p["kind"] == "forget_all":
            if no:
                self._pending = None
                return Handled(say="OK, I kept everything.")
            if yes and re.search(r"\b(?:forget|unlearn)\b", t) and re.search(r"\beverything\b|\ball\b", t):
                self._pending = None
                return self._h(self.forget("everything", confirm=True, everything=True))
            if yes:
                return Handled(say="To be sure, say \"yes, forget everything\".")
            return None
        if p["kind"] == "purge_all":
            if no:
                self._pending = None
                return Handled(say="OK, nothing erased.")
            if yes and re.search(r"\b(?:permanent(?:ly)?|for good|erase)\b", t):
                self._pending = None
                return self._h(self.purge("forgotten", confirm=True, all_forgotten=True))
            if yes:
                return Handled(say="To be sure, say \"yes, erase them permanently\".")
            return None
        return None


def register(L) -> None:
    if not isinstance(L._services.get("control_cmds"), ControlCmds):
        L.register_service("control_cmds", ControlCmds(L))


# module-level conveniences (the spec's function API)
def handle_command(msg: dict, L=None) -> dict:
    from . import core
    L = L or core.get()
    if L is None:
        return {"type": "learned-error", "ok": False, "say": "Learning is not running.", "error": "no learner"}
    register(L)
    return L._services["control_cmds"].handle_command(msg)
