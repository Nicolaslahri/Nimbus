"""Risk gate: plan approval, review countdown, commit recheck and spend limits.

Layered over the existing action guard in nimbusd.py (the "ask before deleting" confirm). Pure logic with injected
callbacks (ask, clock, sleep, snapshot) so every behaviour is testable with fake targets and no UI.

Four behaviours:
  1. Plan card: setting always|risky|never per category; a numbered plan the user can Approve/Edit/Cancel before tasks
     that touch money, messages, deletes or many files.
  2. Review countdown: 3-5 s overlay with Cancel/Approve-now before Send/Submit/Buy/Delete controls. The spoken word
     "wait" cancels it.
  3. Commit step: stop at the final submit with a confirmation (item, total, slot, screenshot). After a yes, re-read the
     page and abort if price or slot moved.
  4. Purchase ledger plus per-order and monthly caps. Nothing here ever completes a purchase by itself: a purchase
     always needs a live yes, and a cap breach is a hard stop that a yes cannot override.

Config lives in <config dir>/risk_gate.json, the ledger in <config dir>/purchase_ledger.jsonl (chmod 600).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

CATEGORIES = ("money", "message", "delete", "bulk")
PLAN_MODES = ("always", "risky", "never")


def config_dir() -> str:
    home = os.path.expanduser("~")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


# ---------------------------------------------------------------- policy

@dataclass
class CategoryPolicy:
    plan: str = "risky"        # "never" skips the plan card for this category; otherwise it applies when a task touches it
    countdown_s: float = 4.0   # 0 turns the review countdown off; clamped to 3..5 when on
    commit: bool = False       # stop at the final submit with a confirmation card
    enabled: bool = True       # false: this category is not gated at all


def _defaults() -> dict[str, CategoryPolicy]:
    return {
        "money": CategoryPolicy(countdown_s=5.0, commit=True),
        "message": CategoryPolicy(plan="risky", countdown_s=4.0),
        "delete": CategoryPolicy(plan="risky", countdown_s=4.0),
        "bulk": CategoryPolicy(plan="risky", countdown_s=0.0),
    }


@dataclass
class Policy:
    plan: str = "risky"                # always | risky | never: the numbered plan card before a task
    categories: dict[str, CategoryPolicy] = field(default_factory=_defaults)
    bulk_threshold: int = 10           # touching this many files counts as "many files"
    per_order_cap: Decimal | None = None   # None: no cap set (purchases still need a yes)
    monthly_cap: Decimal | None = None

    def cat(self, name: str) -> CategoryPolicy:
        return self.categories.get(name) or CategoryPolicy()

    @staticmethod
    def from_dict(o: dict | None) -> "Policy":
        p = Policy()
        o = o if isinstance(o, dict) else {}
        for name, raw in (o.get("categories") or {}).items():
            if name not in CATEGORIES or not isinstance(raw, dict):
                continue
            base = p.categories[name]
            plan = raw.get("plan", base.plan)
            try:
                cd = float(raw.get("countdown_s", base.countdown_s))
            except (TypeError, ValueError):
                cd = base.countdown_s
            p.categories[name] = CategoryPolicy(
                plan=plan if plan in PLAN_MODES else base.plan,
                countdown_s=clamp_countdown(cd),
                commit=bool(raw.get("commit", base.commit)),
                enabled=bool(raw.get("enabled", base.enabled)),
            )
        if o.get("plan") in PLAN_MODES:
            p.plan = o["plan"]
        try:
            p.bulk_threshold = max(2, int(o.get("bulk_threshold", p.bulk_threshold)))
        except (TypeError, ValueError):
            pass
        p.per_order_cap = parse_amount(o.get("per_order_cap"))
        p.monthly_cap = parse_amount(o.get("monthly_cap"))
        return p

    def to_dict(self) -> dict:
        return {
            "plan": self.plan,
            "categories": {k: {"plan": v.plan, "countdown_s": v.countdown_s, "commit": v.commit, "enabled": v.enabled}
                           for k, v in self.categories.items()},
            "bulk_threshold": self.bulk_threshold,
            "per_order_cap": str(self.per_order_cap) if self.per_order_cap is not None else None,
            "monthly_cap": str(self.monthly_cap) if self.monthly_cap is not None else None,
        }


def clamp_countdown(seconds: float) -> float:
    """0 means off; anything else is held to the 3-5 s review window."""
    if seconds <= 0:
        return 0.0
    return min(5.0, max(3.0, float(seconds)))


def load_policy(path: str | None = None) -> Policy:
    path = path or os.path.join(config_dir(), "risk_gate.json")
    try:
        with open(path, encoding="utf-8") as f:
            return Policy.from_dict(json.load(f))
    except (OSError, ValueError):
        return Policy()


def save_policy(policy: Policy, path: str | None = None) -> str:
    path = path or os.path.join(config_dir(), "risk_gate.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(policy.to_dict(), f, indent=2)
    _private(tmp)
    os.replace(tmp, path)
    return path


def _private(path: str) -> None:
    try:
        os.chmod(path, 0o600)  # no-op semantics on Windows, harmless
    except OSError:
        pass


# ---------------------------------------------------------------- classification

MONEY_WORDS = re.compile(r"\b(buy|purchase|pay|checkout|check out|place (?:the |your |my )?order|order now|book|reserve|subscribe|"
                         r"donate|tip|add to cart|transfer|send money|confirm order|complete order)\b", re.I)
MESSAGE_WORDS = re.compile(r"\b(send|reply|post|publish|tweet|submit|email|e-mail|message|dm|text|whatsapp|share|comment)\b", re.I)
DELETE_WORDS = re.compile(r"\b(delet\w*|remov\w*|trash|uninstall|erase|wipe|empty|discard|rm -\w*|shift\+del\w*)\b", re.I)
BULK_WORDS = re.compile(r"\b(all|every|each|everything|batch|bulk|entire|whole)\b.{0,40}\b(files?|photos?|emails?|messages?|"
                        r"documents?|folders?|images?|videos?|items?)\b", re.I)
COUNT_FILES = re.compile(r"\b(\d{1,6})\s+(?:\w+\s+)?(?:files?|photos?|emails?|messages?|documents?|folders?|images?|videos?|items?)\b", re.I)
# the button a person presses to make it final
FINAL_CONTROL = re.compile(r"^\s*(send|submit|buy(?: now)?|pay(?: now)?|place order|confirm(?: order| purchase| payment)?|"
                           r"purchase|checkout|book(?: now)?|reserve|delete|remove|post|publish|donate|subscribe|complete order|"
                           r"yes,? delete)\b", re.I)


def classify_text(text: str, policy: Policy | None = None) -> list[str]:
    """Categories a task's wording touches, most serious first."""
    policy = policy or Policy()
    out: list[str] = []
    t = text or ""
    if MONEY_WORDS.search(t):
        out.append("money")
    if MESSAGE_WORDS.search(t):
        out.append("message")
    if DELETE_WORDS.search(t):
        out.append("delete")
    m = COUNT_FILES.search(t)
    if BULK_WORDS.search(t) or (m and int(m.group(1)) >= policy.bulk_threshold):
        out.append("bulk")
    return [c for c in out if policy.cat(c).enabled]


def classify_control(label: str, policy: Policy | None = None) -> str | None:
    """The category of a control the agent is about to press (by its visible label), or None for ordinary controls."""
    policy = policy or Policy()
    s = (label or "").strip()
    if not FINAL_CONTROL.match(s):
        return None
    if MONEY_WORDS.search(s) or re.match(r"(?i)\s*(buy|pay|purchase|checkout|book|reserve|place order|donate|subscribe|complete order|confirm (order|purchase|payment))", s):
        cat = "money"
    elif DELETE_WORDS.search(s):
        cat = "delete"
    else:
        cat = "message"
    return cat if policy.cat(cat).enabled else None


def needs_plan(text: str, policy: Policy) -> str | None:
    """The reason a plan card is needed, or None.
    plan=never: never. plan=risky: when the wording touches a gated category (a category set to 'never' is skipped).
    plan=always: every task; the category is "any" when nothing risky was spotted."""
    if policy.plan == "never":
        return None
    hit = [c for c in classify_text(text, policy) if policy.cat(c).plan != "never"]
    if hit:
        return hit[0]
    return "any" if policy.plan == "always" else None


# ---------------------------------------------------------------- money

_AMOUNT = re.compile(r"[-+]?\d[\d,.\s]*")


def parse_amount(value) -> Decimal | None:
    """'$1,299.00', '₹ 4.999,50', 12, '12.5 USD' -> Decimal. None when there is no number."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    m = _AMOUNT.search(str(value))
    if not m:
        return None
    s = m.group(0).strip().replace(" ", "")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):  # 4.999,50
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(",", "") + "." + tail if len(tail) in (1, 2) else s.replace(",", "")
    try:
        return Decimal(s).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


class Ledger:
    """Append-only purchase ledger, one JSON object per line, private to the user."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(config_dir(), "purchase_ledger.jsonl")
        self.lock = threading.Lock()

    def entries(self) -> list[dict]:
        out: list[dict] = []
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(o, dict):
                        out.append(o)
        except OSError:
            pass
        return out

    def record(self, amount: Decimal, item: str, when: datetime | None = None, **extra) -> dict:
        when = when or datetime.now(timezone.utc)
        row = {"at": when.isoformat(), "amount": str(amount), "item": item, **extra}
        with self.lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            new = not os.path.exists(self.path)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            if new:
                _private(self.path)
        return row

    def month_total(self, now: datetime | None = None) -> Decimal:
        now = now or datetime.now(timezone.utc)
        total = Decimal("0")
        for e in self.entries():
            try:
                at = datetime.fromisoformat(e["at"])
                if (at.year, at.month) == (now.year, now.month):
                    total += Decimal(str(e["amount"]))
            except (KeyError, ValueError, InvalidOperation):
                continue
        return total


@dataclass
class CapResult:
    ok: bool
    reason: str = ""


def check_caps(amount: Decimal | None, policy: Policy, ledger: Ledger, now: datetime | None = None) -> CapResult:
    """Hard limits. An unknown amount is refused when any cap is set (we cannot prove it fits)."""
    if policy.per_order_cap is None and policy.monthly_cap is None:
        return CapResult(True)
    if amount is None:
        return CapResult(False, "can't read the total, so can't check it against your spend limit")
    if policy.per_order_cap is not None and amount > policy.per_order_cap:
        return CapResult(False, f"{amount} is over your per-order limit of {policy.per_order_cap}")
    if policy.monthly_cap is not None:
        spent = ledger.month_total(now)
        if spent + amount > policy.monthly_cap:
            return CapResult(False, f"{amount} would take this month to {spent + amount}, over your limit of {policy.monthly_cap}")
    return CapResult(True)


# ---------------------------------------------------------------- plan card

@dataclass
class PlanResult:
    decision: str            # approve | cancel
    steps: list[str]
    edited: bool = False


def plan_card(category: str, task: str, steps: list[str]) -> dict:
    return {"kind": "plan", "category": category, "task": task,
            "steps": [{"n": i + 1, "text": s} for i, s in enumerate(steps)],
            "buttons": ["approve", "edit", "cancel"]}


def review_plan(category: str, task: str, steps: list[str], ask) -> PlanResult:
    """ask(card) -> {"action": "approve"|"edit"|"cancel", "steps": [...]?}. Edit returns the revised list; an edit
    that empties the plan cancels. An unusable answer counts as cancel (fail closed)."""
    ans = ask(plan_card(category, task, list(steps)))
    act = (ans or {}).get("action") if isinstance(ans, dict) else None
    if act == "approve":
        return PlanResult("approve", list(steps))
    if act == "edit":
        new = [str(s).strip() for s in (ans.get("steps") or []) if str(s).strip()]
        return PlanResult("approve", new, True) if new else PlanResult("cancel", [])
    return PlanResult("cancel", [])


# ---------------------------------------------------------------- countdown

WAIT_WORDS = re.compile(r"^\s*(wait|hold on|hold it|stop|cancel|no|not yet|nimbus,? wait)\W*$", re.I)


def is_wait_word(text: str) -> bool:
    return bool(WAIT_WORDS.match(text or ""))


class Countdown:
    """3-5 s review before a final control is pressed. Resolve with approve_now(), cancel() or hear('wait')."""

    def __init__(self, seconds: float, label: str, clock=time.monotonic, sleep=time.sleep, tick: float = 0.05) -> None:
        self.seconds, self.label = clamp_countdown(seconds), label
        self.clock, self.sleep, self.tick = clock, sleep, tick
        self.result: str | None = None  # go | cancel
        self._lock = threading.Lock()

    def _set(self, r: str) -> None:
        with self._lock:
            if self.result is None:
                self.result = r

    def cancel(self) -> None:
        self._set("cancel")

    def approve_now(self) -> None:
        self._set("go")

    def hear(self, text: str) -> bool:
        if is_wait_word(text):
            self.cancel()
            return True
        return False

    def card(self, remaining: float) -> dict:
        return {"kind": "countdown", "label": self.label, "remaining": round(max(0.0, remaining), 1),
                "total": self.seconds, "buttons": ["cancel", "approve_now"]}

    def run(self, show=None) -> str:
        """Blocks until done. Returns 'go' (time ran out or approved now) or 'cancel'. Time running out means the user
        had the window to stop it and didn't; only the commit step needs an explicit yes."""
        if self.seconds <= 0:
            return "go"
        end = self.clock() + self.seconds
        while self.result is None:
            left = end - self.clock()
            if left <= 0:
                self._set("go")
                break
            if show:
                show(self.card(left))
            self.sleep(min(self.tick, left))
        return self.result or "go"


# ---------------------------------------------------------------- commit step

@dataclass
class Snapshot:
    item: str = ""
    total: Decimal | None = None
    slot: str = ""
    screenshot: str = ""  # path or base64 handle, shown on the card

    @staticmethod
    def make(item="", total=None, slot="", screenshot="") -> "Snapshot":
        return Snapshot(str(item or "").strip(), parse_amount(total), re.sub(r"\s+", " ", str(slot or "")).strip(), screenshot)


@dataclass
class CommitResult:
    status: str   # committed | declined | blocked_cap | moved | unreadable
    detail: str = ""
    snapshot: Snapshot | None = None

    @property
    def go(self) -> bool:
        return self.status == "committed"


def commit_card(s: Snapshot) -> dict:
    return {"kind": "commit", "item": s.item, "total": str(s.total) if s.total is not None else "unknown",
            "slot": s.slot, "screenshot": s.screenshot, "buttons": ["confirm", "cancel"]}


def commit_step(snapshot: Snapshot, policy: Policy, ledger: Ledger, confirm, reread, now: datetime | None = None) -> CommitResult:
    """Stop at the final submit.
    confirm(card) -> bool: the user's live yes. reread() -> Snapshot: fresh read of the page after that yes.
    Returns go only when: caps pass, the user said yes, and price and slot are unchanged on the re-read.
    The caller presses the final control only when result.go, then calls record_purchase()."""
    caps = check_caps(snapshot.total, policy, ledger, now)
    if not caps.ok:
        return CommitResult("blocked_cap", caps.reason, snapshot)
    if not confirm(commit_card(snapshot)):
        return CommitResult("declined", "you said no", snapshot)
    try:
        fresh = reread()
    except Exception as e:  # noqa: BLE001
        return CommitResult("unreadable", f"couldn't re-check the page: {e}", snapshot)
    if not isinstance(fresh, Snapshot):
        return CommitResult("unreadable", "couldn't re-check the page", snapshot)
    if fresh.total != snapshot.total:
        return CommitResult("moved", f"the total changed from {snapshot.total} to {fresh.total}", fresh)
    if fresh.slot != snapshot.slot:
        return CommitResult("moved", f"the slot changed from '{snapshot.slot}' to '{fresh.slot}'", fresh)
    caps = check_caps(fresh.total, policy, ledger, now)  # the ledger may have moved while the card was open
    if not caps.ok:
        return CommitResult("blocked_cap", caps.reason, fresh)
    return CommitResult("committed", "", fresh)


def record_purchase(ledger: Ledger, snapshot: Snapshot, when: datetime | None = None) -> dict:
    if snapshot.total is None:
        raise ValueError("no total to record")
    return ledger.record(snapshot.total, snapshot.item, when, slot=snapshot.slot)


# ---------------------------------------------------------------- gate: one call per action

@dataclass
class Verdict:
    allow: bool
    reason: str = ""
    category: str | None = None


class Gate:
    """What nimbusd calls. Holds the policy, ledger and the live countdown (so a spoken 'wait' can reach it)."""

    def __init__(self, policy: Policy | None = None, ledger: Ledger | None = None, **clock) -> None:
        self.policy = policy or load_policy()
        self.ledger = ledger or Ledger()
        self.clock = clock  # clock=, sleep= for tests
        self.active: Countdown | None = None

    def reload(self) -> None:
        self.policy = load_policy()

    def hear(self, text: str) -> bool:
        c = self.active
        return bool(c and c.hear(text))

    def before_action(self, label: str, show=None, confirm=None, snapshot=None, reread=None, dry: bool = False) -> Verdict:
        """Run the gates for one control about to be pressed. label = the control's visible text.
        confirm(card)->bool and show(card) talk to the UI; snapshot() reads the page for the commit card."""
        cat = classify_control(label, self.policy)
        if cat is None:
            return Verdict(True)
        cp = self.policy.cat(cat)
        if dry:
            return Verdict(True, "dry run: would review before pressing " + label, cat)
        if cp.countdown_s > 0:
            cd = Countdown(cp.countdown_s, label, **self.clock)
            self.active = cd
            try:
                if cd.run(show) == "cancel":
                    return Verdict(False, "you cancelled", cat)
            finally:
                self.active = None
        if cat == "money" and cp.commit:
            if confirm is None:
                return Verdict(False, "no way to ask you, so not buying", cat)
            snap = snapshot() if snapshot else Snapshot.make(item=label)
            res = commit_step(snap, self.policy, self.ledger, confirm, reread or (lambda: snap))
            if not res.go:
                return Verdict(False, res.detail or res.status, cat)
            try:
                if res.snapshot and res.snapshot.total is not None:
                    record_purchase(self.ledger, res.snapshot)
            except (OSError, ValueError):
                pass
        return Verdict(True, "", cat)

    def plan_for(self, task: str, steps: list[str], ask) -> PlanResult | None:
        """None when no plan card is needed for this task."""
        cat = needs_plan(task, self.policy)
        if cat is None or not steps:
            return None
        return review_plan(cat, task, steps, ask)


# ---------------------------------------------------------------- glue for nimbusd

_shared: Gate | None = None


def shared() -> Gate:
    global _shared
    if _shared is None:
        _shared = Gate()
    return _shared


def card_summary(card: dict) -> str:
    """Plain text for the existing confirm card (summary + detail lines), so the current bars show it unchanged."""
    k = card.get("kind")
    if k == "commit":
        lines = [f"Buy: {card.get('item') or 'this order'}", f"Total: {card.get('total')}"]
        if card.get("slot"):
            lines.append(f"Slot: {card['slot']}")
        return "\n".join(lines)
    if k == "plan":
        return "Plan:\n" + "\n".join(f"{s['n']}. {s['text']}" for s in card.get("steps", []))
    return str(card.get("label", ""))
