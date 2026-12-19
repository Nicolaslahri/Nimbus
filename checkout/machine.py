"""Checkout state machine (pure and deterministic).

`Machine.step(observation) -> Decision` maps what the page IS (PageKind, classified fields, controls,
cart snapshot, findings) to Actions. It never performs I/O, never reads a clock, never sees a field value
and never clicks a final pay control: it stops with a confirmation card (`stop_confirm`). A click on the
final control is produced only by `Machine.confirm()` after the user accepted that exact card, with a
wallet-minted pay token, and only if a fresh evaluation still produces the same card hash.

States: INTENT LOCATION AUTH DISCOVER VARIANT CART ADDRESS SLOT_SHIPPING REVIEW PAY_STEP CONFIRM HANDOFF
RESULT RECOVER ABORT. Transitions follow the detected PageKind, so states are skipped, repeated or
entered out of order as the site dictates.

Extra handoff roles beyond `HandoffKind`: ``ASK_USER`` (ambiguity, missing data, loop, unknown origin)
and ``ABORT`` (look-alike host, insecure origin, repeated refusal). Both are `Action(op="handoff")`.
"""
from __future__ import annotations

import enum
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Iterable, Mapping, Optional, Protocol, Sequence

from . import safety as S
from .adapters import Hints, MerchantHintLoader
from .intent_ctx import IntentContext, Prefs, identifier_kind, pincodes_in
from .types import (Action, CartFinding, CartSnapshot, Classified, Control, HandoffKind, OrderIntent,
                    PageKind)


class State(enum.Enum):
    INTENT = "INTENT"
    LOCATION = "LOCATION"
    AUTH = "AUTH"
    DISCOVER = "DISCOVER"
    VARIANT = "VARIANT"
    CART = "CART"
    ADDRESS = "ADDRESS"
    SLOT_SHIPPING = "SLOT_SHIPPING"
    REVIEW = "REVIEW"
    PAY_STEP = "PAY_STEP"
    CONFIRM = "CONFIRM"
    HANDOFF = "HANDOFF"
    RESULT = "RESULT"
    RECOVER = "RECOVER"
    ABORT = "ABORT"


KIND_STATE = {
    "location_gate": State.LOCATION,
    "login_identifier": State.AUTH, "login_password": State.AUTH, "login_otp": State.AUTH, "login_chooser": State.AUTH,
    "search": State.DISCOVER, "product": State.DISCOVER, "bill_fetch": State.DISCOVER,
    "variant": State.VARIANT, "subscription_plan": State.VARIANT, "ticket_select": State.VARIANT,
    "cart": State.CART, "address": State.ADDRESS, "slot": State.SLOT_SHIPPING, "shipping": State.SLOT_SHIPPING,
    "review": State.REVIEW, "payment_method": State.PAY_STEP, "payment_card": State.PAY_STEP,
    "payment_upi": State.PAY_STEP, "payment_redirect": State.HANDOFF, "result": State.RESULT,
    "unknown": State.RECOVER,
}
KIND_HANDOFF = {
    "handoff_otp": "OTP", "handoff_captcha": "CAPTCHA", "handoff_3ds": "THREEDS_OTP", "handoff_upi": "UPI_APPROVAL",
    "handoff_passkey": "PASSKEY", "handoff_social": "SOCIAL_LOGIN", "handoff_magic_link": "MAGIC_LINK",
    "handoff_bank": "BANK_PAGE", "login_otp": "OTP", "payment_redirect": "BANK_PAGE",
}
PAY_KINDS = {"review", "payment_method", "payment_card", "payment_upi", "cart", "subscription_plan", "ticket_select", "bill_fetch"}
FINAL_KINDS = ("final_pay", "dispatch")


def kind_str(k: Any) -> str:
    if isinstance(k, enum.Enum):
        v = k.value
        return str(v if isinstance(v, str) else k.name).lower()
    return str(k or "unknown").lower()


def _hk(k: Any) -> str:
    if isinstance(k, enum.Enum):
        return str(k.value)
    return str(k or "")


# ----------------------------------------------------------------------------
# inputs


@dataclass(frozen=True)
class Candidate:
    """A selectable thing: variant tile, slot, payment method, plan, result card, location suggestion."""

    nid: str
    label: str = ""
    kind: str = "variant"  # variant | slot | method | plan | result | suggest | stored | ticket | address
    score: float = 0.0  # product/variant score from part 4; 0 = machine scores by token overlap
    selected: bool = False
    enabled: bool = True
    price: Optional[float] = None
    group: str = ""


@dataclass(frozen=True)
class Recurring:
    price: float
    period: str = "month"
    interval: int = 1
    trial_days: int = 0
    free_trial: bool = False


@dataclass(frozen=True)
class Observation:
    """One scan of the page after classification, step detection and cart extraction."""

    kind: Any  # PageKind or its string
    origin: str
    graph_hash: str = ""
    classified: tuple[Classified, ...] = ()
    controls: tuple[Control, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    cart: Optional[CartSnapshot] = None
    findings: tuple[CartFinding, ...] = ()
    texts: tuple[str, ...] = ()  # untrusted page text snippets (headings, banners); screened before any model use
    handoff: Optional[HandoffKind] = None
    bank_page: bool = False
    pay_amount: Optional[float] = None  # amount shown on the final control / pay bar
    emi: bool = False
    recurring: Optional[Recurring] = None
    errors: tuple[str, ...] = ()  # inline validation errors the page shows (not serviceable, invalid pincode)
    settled: bool = True


@dataclass(frozen=True)
class ConfirmCard:
    origin: str
    total: str
    currency: str
    pay_nid: str
    pay_label: str
    cart_hash: str
    lines: tuple[str, ...] = ()
    fees: tuple[str, ...] = ()
    recurring: str = ""
    extra_confirms: tuple[str, ...] = ()  # codes the user must acknowledge
    warnings: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    terms_pending: bool = False
    dispatch: bool = False

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    def summary(self) -> str:
        head = f"{self.currency} {self.total} at {S.host_of(self.origin)}"
        if self.blockers:
            return "BLOCKED " + head + ": " + "; ".join(self.blockers)
        tail = ("; " + "; ".join(self.warnings)) if self.warnings else ""
        return head + (f" ({self.recurring})" if self.recurring else "") + tail


@dataclass(frozen=True)
class Decision:
    actions: tuple[Action, ...]
    state: State
    status: str  # continue | confirm | handoff | ask | abort | result
    reason: str = ""
    kind: str = ""
    flags: tuple[str, ...] = ()
    issues: tuple[S.Issue, ...] = ()
    card: Optional[ConfirmCard] = None
    question: str = ""
    missing: tuple[str, ...] = ()
    handoff: str = ""

    @property
    def terminal(self) -> bool:
        return self.status in ("confirm", "abort", "result")

    @property
    def settles(self) -> bool:
        return any(a.op in ("fill_wallet", "fill_intent", "click", "choose") for a in self.actions)


@dataclass(frozen=True)
class ConfirmReceipt:
    """The user's yes on one specific card, plus the wallet's single-use pay token for that cart hash."""

    card_hash: str
    pay_token: str
    user_confirmed: bool = True
    acknowledged: frozenset = frozenset()  # extra_confirms codes the user ticked
    terms_accepted: bool = False


class ObservationDriver(Protocol):
    """Test/engine seam: produces Observations and performs Actions. The Machine never calls it."""

    def observe(self) -> Observation: ...

    def perform(self, action: Action) -> None: ...

    def settle(self) -> None: ...


@dataclass
class RunResult:
    decisions: list
    final: Decision
    performed: list


# ----------------------------------------------------------------------------
# helpers

_WORD = re.compile(r"[a-z0-9ऀ-ॿ]+")
_METHOD_WORDS = {
    "upi": ("upi", "gpay", "google pay", "phonepe", "bhim", "paytm upi", "यूपीआई"),
    "card": ("card", "credit", "debit", "कार्ड"),
    "cod": ("cash on delivery", "cod", "pay on delivery", "cash", "कैश"),
    "wallet": ("wallet", "balance", "वॉलेट"),
    "netbanking": ("net banking", "netbanking", "internet banking", "नेट बैंकिंग"),
}
_SOCIAL = re.compile(r"(google|facebook|apple|twitter|microsoft|github|truecaller|sign in with|continue with)", re.I)
_PASSKEY = re.compile(r"(passkey|security key|webauthn|fingerprint|face id)", re.I)
_MAGIC = re.compile(r"(magic link|email me a link|sign-in link|link to (my )?email)", re.I)


def _tokens(s: str) -> set[str]:
    return set(_WORD.findall((s or "").lower()))


def _overlap(label: str, want: str) -> float:
    a, b = _tokens(label), _tokens(want)
    if not a or not b:
        return 0.0
    return len(a & b) / len(b)


def _dec(x: Any) -> Optional[Decimal]:
    return S.D(x)


def _key(d: Mapping[str, Any]) -> str:
    return json.dumps(d, sort_keys=True, default=str)


def cart_hash(origin: str, cart: Optional[CartSnapshot], pay_label: str = "") -> str:
    if cart is None:
        return hashlib.sha256(_key({"o": S.host_of(origin)}).encode()).hexdigest()[:24]
    lines = [(l.name, str(S.D(l.qty)), str(S.D(l.amount)), l.kind, l.unit, l.pack) for l in cart.lines]
    payload = {"o": S.host_of(origin), "t": str(S.D(cart.total)), "c": (cart.currency or "").upper(),
               "l": lines, "a": cart.address_hash, "s": cart.slot, "r": bool(cart.recurring)}
    return hashlib.sha256(_key(payload).encode()).hexdigest()[:24]


# ----------------------------------------------------------------------------
# machine


class Machine:
    def __init__(self, intent: Any = None, *, ctx: Optional[IntentContext] = None, prefs: Optional[Prefs] = None,
                 limits: Optional[S.SpendLimits] = None, ledger: Optional[S.SpendLedger] = None,
                 wallet_handles: Optional[Mapping[str, str]] = None, hints_loader: Optional[Any] = None,
                 known_origins: Iterable[str] = (), approved_origins: Iterable[str] = (),
                 loop_limit: int = 3, max_polls: int = 600, rates: Optional[Mapping[str, Decimal]] = None):
        self.intent = intent if intent is not None else OrderIntent()
        self.ctx = ctx if ctx is not None else IntentContext.from_intent(self.intent)
        self.prefs = prefs or Prefs()
        self.limits = limits or S.SpendLimits()
        self.ledger = ledger or S.SpendLedger()
        self.handles = dict(wallet_handles or {})
        self.hints_loader = hints_loader
        self.hints: Optional[Hints] = None
        self.known = {S.registrable(S.host_of(o)) or o for o in known_origins}
        self.loop_limit, self.max_polls = loop_limit, max_polls
        self.rates = dict(rates or {})
        self.policy = S.OriginPolicy(expected=tuple(getattr(self.intent, "origins", ()) or ()), approved=approved_origins)
        self.state = State.INTENT
        self.history: list[tuple[str, str]] = []
        self.seen = Counter()
        self.clicks = Counter()
        self.fills = Counter()
        self.polls = 0
        self.stuck = 0
        self.unknown_count = 0
        self.steps = 0
        self.baseline_total: Optional[Decimal] = None
        self.baseline_fees: set[str] = set()
        self.aborted: Optional[str] = None
        self.last_card: Optional[ConfirmCard] = None
        self.used_cards: set[str] = set()
        self.origin_log: list[str] = []
        self._consent_nids: set[str] = set()
        self._terms_nids: list[str] = []
        self._last_final: str = ""
        self._cvv_nid: str = ""
        self._last_handoff_key: Optional[tuple] = None

    # -- public API ----------------------------------------------------------
    def approve_origin(self, origin: str) -> None:
        """The user said yes to continuing on this (foreign) origin. Never overrides look-alike or insecure."""
        self.policy.approve(origin)

    def accept_total(self, total: Any) -> None:
        """The user accepted a changed total; re-baseline so drift is measured from here."""
        self.baseline_total = _dec(total)

    def run(self, driver: ObservationDriver, max_steps: int = 80, stop_on_handoff: bool = True) -> RunResult:
        decisions, performed = [], []
        last = None
        for _ in range(max_steps):
            obs = driver.observe()
            last = self.step(obs)
            decisions.append(last)
            for a in last.actions:
                if a.op in ("stop_confirm",):
                    continue
                driver.perform(a)
                performed.append(a)
            if last.terminal or (stop_on_handoff and last.status in ("handoff", "ask")):
                break
            if last.settles or any(a.op == "wait" for a in last.actions):
                driver.settle()
        if last is None:
            last = Decision((), self.state, "ask", "no steps")
        return RunResult(decisions, last, performed)

    # -- core ----------------------------------------------------------------
    def step(self, obs: Observation) -> Decision:
        self.steps += 1
        kind = kind_str(obs.kind)
        flags: list[str] = []
        if self.aborted:
            return self._abort(self.aborted, kind, flags, sticky=True)

        # origin policy runs on every observation: redirects and iframes-to-top navigations change it
        verdict = self.policy.classify(obs.origin)
        if not self.origin_log or self.origin_log[-1] != S.host_of(obs.origin):
            self.origin_log.append(S.host_of(obs.origin))
        if verdict.hard_stop:
            self.aborted = f"{verdict.kind}: {verdict.host} ({verdict.reason})"
            return self._abort(self.aborted, kind, flags)
        if verdict.kind == "bound":
            self.policy.bind(obs.origin)
            self._load_hints()
        if verdict.kind == "bank" or obs.bank_page or kind in ("handoff_bank",):
            return self._handoff("BANK_PAGE", obs, kind, flags, "bank or 3-DS page: the user completes it")
        if verdict.kind == "foreign":
            return self._ask("origin", f"Site moved to {verdict.host}, which is not the site this order started on. Continue there?",
                             kind, flags + ["foreign_origin"], key=("origin", verdict.host))

        # injection screen: page text that reaches a model is cleaned; here we only flag
        hostile = False
        for t in obs.texts:
            r = S.screen_text(t)
            if r.flagged:
                hostile = True
                flags.append("injection:" + ",".join(r.hits))
        if hostile:
            flags.append("page_text_untrusted")
        controls = {c.nid: c for c in obs.controls if not S.label_is_hostile(c.label)}
        for c in obs.controls:
            if c.nid not in controls:
                flags.append(f"hostile_control:{c.nid}")
        self._controls_map = {c.nid: c for c in obs.controls}  # vet sees hostile ones too, to refuse them

        # state tracking
        st = KIND_STATE.get(kind, State.RECOVER)
        if kind.startswith("handoff_"):
            st = State.HANDOFF
        self.state = st
        self.history.append((kind, obs.graph_hash))

        # handoffs: typed, never time out into a pay click
        hk = self._handoff_kind(obs, kind, controls)
        if hk:
            return self._handoff(hk, obs, kind, flags, "user step")

        if kind == "result":
            self.state = State.RESULT
            return Decision((), State.RESULT, "result", "order flow finished", kind, tuple(flags))

        if kind == "unknown":
            self.unknown_count += 1
            if self.unknown_count == 1:
                return Decision(self._vet([Action("wait", text="unknown page, rescanning")], obs, verdict, controls), State.RECOVER, "continue", "unknown page", kind, tuple(flags))
            if self.unknown_count == 2 and obs.controls:
                return Decision(self._vet([Action("scroll_into_view", nid=obs.controls[0].nid)], obs, verdict, controls), State.RECOVER, "continue", "unknown page, scrolling", kind, tuple(flags))
            return self._ask("unknown", "I cannot tell what this page is. Please take over or tell me what to do.", kind, flags, key=("unknown", obs.graph_hash))
        self.unknown_count = 0

        key = (kind, obs.graph_hash)
        if self.seen[key] >= self.loop_limit:
            return self._ask("loop", f"Stuck on the same {kind} page after {self.seen[key]} tries.", kind, flags + ["loop"], key=("loop",) + key)

        # cart: re-verify totals on every observation
        issues = self._cart_issues(obs, kind)
        blockers = [i for i in issues if i.blocks]
        if obs.errors:
            err = " | ".join(S.screen_text(e).text or "(hidden)" for e in obs.errors[:3])
            return self._ask("form_error", f"The site reports an error: {err[:160]}", kind, flags, key=("err", obs.graph_hash))

        # build the batch for this page
        batch: list[Action] = []
        pending: dict[str, list] = {"missing": [], "user": [], "terms": [], "ask": [], "handle": []}
        self._consent_nids = set()
        self._terms_nids = []
        self._cvv_nid = ""
        self._plan_fields(obs, kind, verdict, blockers, batch, pending, flags)
        self._plan_candidates(obs, kind, batch, pending, flags)

        final = next((c for c in obs.controls if c.kind in FINAL_KINDS and c.nid in controls), None)

        if batch:
            self.stuck = 0
            actions = self._vet(batch, obs, verdict, controls, flags)
            self._count(actions, key)
            return Decision(tuple(actions), st, "continue", "filling and choosing", kind, tuple(flags), tuple(issues),
                            missing=tuple(sorted(set(pending["missing"]))))

        if pending["user"]:
            return self._handoff(pending["user"][0], obs, kind, flags, "needs the user")
        if pending["ask"]:
            return self._ask("choice", pending["ask"][0], kind, flags, key=("choice", obs.graph_hash, pending["ask"][0]))
        if pending["handle"] and not batch:
            return self._ask("wallet", "No wallet item for: " + ", ".join(sorted(set(pending["handle"]))), kind, flags,
                             missing=tuple(sorted(set(pending["handle"]))), key=("handle", obs.graph_hash))
        if pending["missing"] and not batch:
            miss = tuple(sorted(set(pending["missing"])))
            return self._ask("missing", "Missing details: " + ", ".join(miss), kind, flags, missing=miss, key=("missing", obs.graph_hash))

        # nothing left to fill: stop at the final control, or advance
        if final is not None:
            return self._stop_confirm(obs, kind, final, issues, pending, flags)
        if blockers:
            return self._ask("blocked", "; ".join(i.detail for i in blockers[:3]), kind, flags + ["blocked"], issues=tuple(issues), key=("blocked", obs.graph_hash))
        adv = self._pick_advance(obs, controls)
        if adv is not None:
            if pending["terms"] and not self._terms_ok(obs):
                return self._handoff("TERMS", obs, kind, flags, "terms need the user's explicit yes")
            self.stuck = 0
            ck = (kind, obs.graph_hash, adv.nid)
            if self.clicks[ck] >= 2:
                return self._ask("loop", f"Clicking '{adv.label[:40]}' does not move the page forward.", kind, flags + ["loop"], key=("click",) + ck)
            self.clicks[ck] += 1
            actions = self._vet([Action("click", nid=adv.nid, text=adv.label[:60])], obs, verdict, controls, flags)
            self._count(actions, key)
            if not actions:
                return self._ask("refused", "The next control was refused by the safety policy.", kind, flags, key=("refused", obs.graph_hash))
            return Decision(tuple(actions), st, "continue", "advance", kind, tuple(flags), tuple(issues))
        if pending["terms"]:
            return self._handoff("TERMS", obs, kind, flags, "terms need the user's explicit yes")
        self.stuck += 1
        if self.stuck > 3:
            return self._ask("stuck", f"No way forward on the {kind} page.", kind, flags, key=("stuck", obs.graph_hash))
        self._count([Action("wait")], key)
        return Decision((Action("wait", text="no actionable control yet"),), st, "continue", "waiting for page", kind, tuple(flags), tuple(issues))

    # -- confirm -------------------------------------------------------------
    def confirm(self, receipt: ConfirmReceipt, obs: Observation) -> Decision:
        """The only path that can produce a click on the final control."""
        kind = kind_str(obs.kind)
        flags: list[str] = []
        if self.aborted:
            return self._abort(self.aborted, kind, flags, sticky=True)
        verdict = self.policy.classify(obs.origin)
        controls = {c.nid: c for c in obs.controls}
        self._controls_map = dict(controls)
        final = next((c for c in obs.controls if c.kind in FINAL_KINDS), None)
        refuse = None
        if not receipt.user_confirmed:
            refuse = "user did not confirm"
        elif not receipt.pay_token:
            refuse = "no pay token"
        elif final is None:
            refuse = "final control is not on the page"
        elif not verdict.fill_ok:
            refuse = f"origin changed ({verdict.kind})"
        elif self.last_card is None or receipt.card_hash != self.last_card.cart_hash:
            refuse = "receipt does not match the card shown"
        elif receipt.card_hash in self.used_cards:
            refuse = "card already used"
        if refuse is None:
            issues = self._cart_issues(obs, kind, update_baseline=False)
            fresh = self._build_card(obs, final, issues, terms_pending=bool(self.last_card.terms_pending))
            if fresh.cart_hash != receipt.card_hash:
                refuse = "page changed since the card was shown"
            elif fresh.blocked:
                refuse = "blocked: " + "; ".join(fresh.blockers)
            elif not set(fresh.extra_confirms) <= set(receipt.acknowledged):
                refuse = "extra confirmations missing: " + ",".join(sorted(set(fresh.extra_confirms) - set(receipt.acknowledged)))
            elif fresh.terms_pending and not receipt.terms_accepted:
                refuse = "terms not accepted"
        if refuse:
            return Decision((Action("handoff", role="ASK_USER", text=refuse[:200]),), State.CONFIRM, "ask", refuse, kind, ("confirm_refused",), question=refuse)
        acts: list[Action] = []
        if self._terms_nids and receipt.terms_accepted:
            acts += [Action("click", nid=n, role="consent.tick_terms") for n in self._terms_nids]
        if self._cvv_nid:
            acts.append(Action("fill_wallet", nid=self._cvv_nid, role="pay.card.cvv", handle=self.handles.get("card", "")))
        acts.append(Action("click", nid=final.nid, role="final_pay", handle=receipt.pay_token, text=final.label[:60]))
        out = self._vet(acts, obs, verdict, controls, flags, confirmed=True)
        if not out or out[-1].nid != final.nid:
            return Decision((Action("handoff", role="ASK_USER", text="safety policy refused the pay click"),), State.CONFIRM, "ask", "refused", kind, tuple(flags + ["confirm_refused"]))
        self.used_cards.add(receipt.card_hash)
        self.state = State.HANDOFF
        return Decision(tuple(out), State.HANDOFF, "continue", "user confirmed; pay clicked once", kind, tuple(flags))

    # -- planning ------------------------------------------------------------
    def _plan_fields(self, obs: Observation, kind: str, verdict: S.OriginVerdict, blockers: list, batch: list,
                     pending: dict, flags: list) -> None:
        leads = [c for c in obs.classified if c.group_lead]
        sems = [c.semantic.name for c in leads if c.node.visible]
        occ: Counter = Counter()
        orig_host = S.host_of(obs.origin)
        for c in leads:
            n, s = c.node, c.semantic
            name = s.name
            if not n.visible:
                continue  # hidden fields are never touched (honeypots, hidden password fields)
            if name.startswith("consent."):
                self._plan_consent(c, pending, batch, kind)
                continue
            if s.fill in ("skip", "choice") or name in ("unknown", ""):
                continue
            if s.fill == "user":
                pending["user"].append(self._user_handoff(name))
                continue
            if n.disabled or n.readonly or n.has_value:
                if name.startswith("pax.") or name.startswith("addr."):
                    occ[name] += 1
                continue
            if s.confidence < self.prefs.min_fill_confidence:
                flags.append(f"low_confidence:{name}")
                if s.sensitivity == "secret":
                    pending["ask"].append(f"I am not sure which field is {name}; please fill it yourself.")
                continue
            fk = (orig_host, n.nid, name)
            if self.fills[fk] >= 2:
                pending["ask"].append(f"The page keeps clearing the {name} field.")
                continue
            if s.fill == "wallet" or s.sensitivity == "secret":
                if name in ("pay.card.cvv", "pay.card.cvc"):
                    self._cvv_nid = n.nid  # filled only inside confirm()
                    continue
                if blockers:
                    continue
                ok, why = self._wallet_target_ok(name, n, verdict, orig_host)
                if not ok:
                    pending["user"].append("CVV" if "cvv" in name else "ASK_USER")
                    flags.append(f"wallet_fill_refused:{name}:{why}")
                    continue
                handle = self._handle_for(name)
                if not handle:
                    pending["handle"].append(name)
                    continue
                self.fills[fk] += 1
                batch.append(Action("fill_wallet", nid=n.nid, role=name, handle=handle))
                continue
            if s.fill == "intent":
                ident = "either"
                if name in ("auth.identifier", "auth.username"):
                    ident = identifier_kind(input_type=n.input_type, autocomplete=n.autocomplete,
                                            hints=(n.label, n.placeholder, n.aria, n.nearby, n.name), pattern=n.pattern)
                prefix_out = bool(re.search(r"\+\s?\d{1,3}\b", f"{n.nearby} {n.label}")) and "phone" in name or (
                    bool(re.search(r"\+\s?\d{1,3}\b", n.nearby)) and ident == "phone")
                val = self.ctx.value_for(name, page_semantics=sems, identifier=ident, maxlength=n.maxlength,
                                         prefix_outside=prefix_out, occurrence=occ[name])
                occ[name] += 1
                if not val:
                    pending["missing"].append(name)
                    continue
                self.fills[fk] += 1
                batch.append(Action("fill_intent", nid=n.nid, role=name, text=val))
                if name in ("addr.pincode",):
                    batch.append(Action("wait", text="pincode lookup"))
                    self.ctx.carry("pincode", val, "filled")

    def _plan_consent(self, c: Classified, pending: dict, batch: list, kind: str) -> None:
        n, s = c.node, c.semantic
        label = " ".join(x for x in (n.label, n.aria, n.nearby) if x)
        d = S.consent_decision(s.name, n.checked, editable=not (n.disabled or n.readonly), label=label)
        self._consent_nids.add(n.nid)
        if d.action == "untick":
            batch.append(Action("click", nid=n.nid, role="consent.untick", text=s.name))
        elif d.action == "ask":
            pending["ask"].append(f"A pre-ticked option ({s.name}) cannot be unticked; please check it.")
        elif d.action in ("terms", "tick") or S.terms_need_user(s.name, n.checked, label):
            host = S.registrable(S.host_of(self.policy.bound or ""))
            if host in self.prefs.terms_ok:
                batch.append(Action("click", nid=n.nid, role="consent.tick_terms", text="terms (user said yes earlier)"))
            else:
                pending["terms"].append(n.nid)
                self._terms_nids.append(n.nid)

    def _plan_candidates(self, obs: Observation, kind: str, batch: list, pending: dict, flags: list) -> None:
        groups: dict[tuple[str, str], list[Candidate]] = {}
        for cd in obs.candidates:
            if S.label_is_hostile(cd.label):
                flags.append(f"hostile_candidate:{cd.nid}")
                continue
            groups.setdefault((cd.kind, cd.group), []).append(cd)
        for (ckind, grp), cands in groups.items():
            sel = [c for c in cands if c.selected]
            live = [c for c in cands if c.enabled and not c.selected]
            if ckind == "stored":
                if not sel and live:
                    pending["ask"].append("Choose which saved payment instrument to use.")
                continue  # changing a stored instrument is the user's call
            if ckind == "slot":
                pick = self._pick_slot([c for c in cands if c.enabled])
                if pick is not None and not pick.selected:
                    batch.append(Action("choose", nid=pick.nid, text=pick.label[:60]))
                elif pick is None and not sel and live:
                    pending["ask"].append("Which delivery or shipping option do you want?")
                continue
            if ckind == "method":
                pick = self._pick_method([c for c in cands if c.enabled])
                if pick is None:
                    if not sel:
                        pending["ask"].append("Which payment method should I use?")
                elif not pick.selected:
                    batch.append(Action("choose", nid=pick.nid, text=pick.label[:60]))
                continue
            scored = sorted(((self._score(c), c) for c in cands if c.enabled), key=lambda t: -t[0])
            if not scored:
                continue
            top_s, top = scored[0]
            second = scored[1][0] if len(scored) > 1 else 0.0
            if sel:
                cur = max(self._score(c) for c in sel)
                if cur >= self.prefs.pick_threshold or ckind in ("suggest", "address", "ticket"):
                    continue
            if top_s >= self.prefs.pick_threshold and (top_s - second >= self.prefs.pick_margin or len(scored) == 1):
                if not top.selected:
                    batch.append(Action("choose", nid=top.nid, text=top.label[:60]))
            elif ckind in ("variant", "plan", "result", "ticket", "address", "suggest"):
                if sel:
                    continue
                labels = "; ".join(c.label[:30] for _, c in scored[:3])
                pending["ask"].append(f"Not sure which {ckind} matches your request ({labels}). Which one?")

    def _score(self, c: Candidate) -> float:
        if c.score > 0:
            return c.score
        want = {
            "plan": self.prefs.plan_pref,
            "suggest": " ".join([self.ctx.slot("pincode"), self.ctx.slot("city"), self.ctx.slot("area")]),
            "address": " ".join([self.ctx.slot("pincode"), self.ctx.slot("flat"), self.ctx.slot("society")]),
        }.get(c.kind, self.ctx.query)
        return _overlap(c.label, want)

    def _pick_slot(self, cands: list[Candidate]) -> Optional[Candidate]:
        if not cands:
            return None
        pref = (self.prefs.slot_pref or "earliest").lower()
        sel = [c for c in cands if c.selected]
        if sel and pref in ("earliest", "cheapest"):
            return sel[0]
        if pref == "cheapest":
            priced = [c for c in cands if c.price is not None]
            return min(priced, key=lambda c: c.price) if priced else cands[0]
        if pref == "earliest":
            return cands[0]
        scored = sorted(cands, key=lambda c: -_overlap(c.label, pref))
        return scored[0] if _overlap(scored[0].label, pref) > 0 else None

    def _pick_method(self, cands: list[Candidate]) -> Optional[Candidate]:
        pref = (self.prefs.payment_pref or "").lower()
        if not pref:
            sel = [c for c in cands if c.selected]
            return sel[0] if sel else None
        words = _METHOD_WORDS.get(pref, (pref,))
        hits = [c for c in cands if any(w in c.label.lower() for w in words)]
        if pref == "cod" and not self.prefs.allow_cod:
            return None
        if pref != "cod":
            hits = [c for c in hits if not any(w in c.label.lower() for w in _METHOD_WORDS["cod"])]
        if pref == "card" or pref == "upi":
            other = "upi" if pref == "card" else "card"
            hits = [c for c in hits if not (pref == "card" and any(w in c.label.lower() for w in _METHOD_WORDS["upi"]) and "card" not in c.label.lower())]
        if not hits:
            return None
        return next((c for c in hits if c.selected), hits[0])

    # -- wallet gating -------------------------------------------------------
    def _handle_for(self, role: str) -> str:
        if role.startswith("auth."):
            return self.handles.get("login", "")
        if role.startswith("pay.card"):
            return self.handles.get("card", "")
        if role.startswith("pay.upi"):
            return self.handles.get("upi", "")
        if role.startswith("addr."):
            return self.handles.get("addr", "")
        return self.handles.get(role.split(".")[0], "")

    def _wallet_target_ok(self, role: str, n: Any, verdict: S.OriginVerdict, page_host: str) -> tuple[bool, str]:
        if not verdict.fill_ok:
            return False, f"origin {verdict.kind}"
        if role.startswith("pay.card") or role.startswith("pay.upi"):
            fo = n.frame_origin
            if fo and S.host_of(fo) != page_host:
                fv = self.policy.classify(fo)
                if fv.kind not in ("psp", "bound"):
                    return False, f"frame {fv.kind}"
            elif verdict.kind not in ("bound", "psp"):
                return False, "page not bound"
            if n.in_shadow and not n.frame_origin and verdict.kind != "bound":
                return False, "shadow root on unbound page"
        if role.startswith("auth.") and verdict.kind not in ("bound",):
            return False, "login only on the bound origin"
        return True, ""

    @staticmethod
    def _user_handoff(name: str) -> str:
        if name.startswith("auth.otp"):
            return "OTP"
        if "captcha" in name:
            return "CAPTCHA"
        if name.startswith("file"):
            return "FILE_UPLOAD"
        if "passkey" in name:
            return "PASSKEY"
        if "geoloc" in name:
            return "GEOLOCATION"
        if "age" in name.split(".")[-1]:
            return "AGE_GATE"
        return "ASK_USER"

    def _handoff_kind(self, obs: Observation, kind: str, controls: Mapping[str, Control]) -> Optional[str]:
        if obs.handoff is not None:
            return _hk(obs.handoff)
        if kind in KIND_HANDOFF:
            return KIND_HANDOFF[kind]
        if kind == "login_chooser":
            adv = [c for c in controls.values() if c.kind == "advance"]
            hand = [c for c in controls.values() if c.kind == "handoff"]
            if not adv and hand:
                h = hand[0]
                if h.handoff is not None:
                    return _hk(h.handoff)
                if _PASSKEY.search(h.label):
                    return "PASSKEY"
                if _MAGIC.search(h.label):
                    return "MAGIC_LINK"
                return "SOCIAL_LOGIN"
        return None

    def _pick_advance(self, obs: Observation, controls: Mapping[str, Control]) -> Optional[Control]:
        cands = [c for c in obs.controls if c.kind == "advance" and c.nid in controls and c.confidence >= 0.4
                 and getattr(c, "enabled", True) and not (self.hints and self.hints.avoids(c.label))]
        if not cands:
            return None
        h = self.hints
        cands.sort(key=lambda c: ((h.advance_rank(c.label) if h else 0), -c.confidence))
        return cands[0]

    def _terms_ok(self, obs: Observation) -> bool:
        return S.registrable(S.host_of(self.policy.bound or "")) in self.prefs.terms_ok

    # -- cart / money ----------------------------------------------------------
    def _cart_issues(self, obs: Observation, kind: str, update_baseline: bool = True) -> list[S.Issue]:
        issues: list[S.Issue] = []
        for f in obs.findings:
            sev = {"block": "block", "blocking": "block", "error": "block", "info": "info"}.get(str(f.severity).lower(), "warn")
            issues.append(S.Issue("cart:" + f.kind, sev, f.detail))
        want = self.ctx.observe_pincode_mismatch(p for t in obs.texts for p in pincodes_in(t))
        if want:
            issues.append(S.Issue("address_mismatch", "block", want))
        cart = obs.cart
        if cart is None:
            return issues
        rec = None
        if obs.recurring is not None:
            r = obs.recurring
            rec = S.project_recurring(r.price, r.period, interval=r.interval, trial_days=r.trial_days,
                                      free_trial=r.free_trial, currency=cart.currency or "INR")
        elif cart.recurring:
            rec = S.RecurringProjection(Decimal(0), Decimal(0), Decimal(0), 0, "recurring charge, amount not shown")
        total = _dec(cart.total)
        eff = total if (total and total > 0) else (rec.monthly if rec and rec.monthly > 0 else total)
        origin_host = S.registrable(S.host_of(obs.origin))
        first = bool(origin_host) and origin_host not in self.known
        recurring_ok = bool(getattr(self.intent, "recurring_ok", False)) or self.prefs.trial_ok and bool(obs.recurring and obs.recurring.free_trial)
        im = getattr(self.intent, "max_total", 0) or 0
        issues += S.check_spend(eff, limits=self.limits, ledger=self.ledger, currency=cart.currency or "",
                                intent_currency=getattr(self.intent, "currency", "INR") or "INR", intent_max=im,
                                recurring=rec, recurring_ok=recurring_ok, emi=obs.emi or bool(self.prefs.emi_ok is False and any(
                                    re.search(r"\bemi\b", (l.name or ""), re.I) for l in cart.lines)),
                                first_time_origin=first, rates=self.rates)
        if self.baseline_total is None and total and total > 0 and kind in PAY_KINDS and update_baseline:
            self.baseline_total = total
            self.baseline_fees = {(n or "").lower() for n, *_ in S.fee_lines(cart)}
        issues += S.check_drift(self.baseline_total, total, self.baseline_fees, cart, self.limits, self.prefs.allow_fee_kinds,
                                late_stage=kind in ("review", "payment_method", "payment_card", "payment_upi"))
        if obs.pay_amount is not None and total is not None:
            pa = _dec(obs.pay_amount)
            if pa is not None and abs(pa - total) > Decimal("0.5"):
                issues.append(S.Issue("pay_amount_mismatch", "block", f"pay control shows {S.money(pa)}, cart total is {S.money(total)}"))
        return issues

    def _build_card(self, obs: Observation, final: Control, issues: list[S.Issue], terms_pending: bool = False) -> ConfirmCard:
        cart = obs.cart
        blockers = [i.detail or i.kind for i in issues if i.blocks]
        if cart is None:
            blockers.append("no cart total could be read")
        extra = tuple(sorted({i.kind.split(":")[0] for i in issues if i.extra_confirm and not i.blocks}))
        warns = tuple(i.detail for i in issues if i.severity == "warn" and not i.blocks)
        lines = tuple(f"{l.name} x{S.money(l.qty).rstrip('0').rstrip('.')}" for l in (cart.lines if cart else ()) if l.kind == "item")
        fees = tuple(f"{n}: {S.money(a)}" for n, k, a, p in (S.fee_lines(cart) if cart else ()))
        rec = next((i.detail for i in issues if i.kind == "recurring"), "")
        return ConfirmCard(
            origin=obs.origin, total=S.money(cart.total) if cart else "?", currency=(cart.currency if cart else "") or "INR",
            pay_nid=final.nid, pay_label=final.label[:60], cart_hash=cart_hash(obs.origin, cart, final.label),
            lines=lines, fees=fees, recurring=rec, extra_confirms=extra, warnings=warns, blockers=tuple(blockers),
            terms_pending=terms_pending, dispatch=final.kind == "dispatch")

    def _stop_confirm(self, obs: Observation, kind: str, final: Control, issues: list[S.Issue], pending: dict, flags: list) -> Decision:
        card = self._build_card(obs, final, issues, terms_pending=bool(pending["terms"]))
        self.last_card = card
        self.state = State.CONFIRM
        self._last_final = final.nid
        return Decision((Action("stop_confirm", nid=final.nid, text=card.summary()[:240]),), State.CONFIRM, "confirm",
                        "blocked" if card.blocked else "final pay control reached", kind, tuple(flags), tuple(issues), card=card)

    # -- terminal helpers ------------------------------------------------------
    def _handoff(self, hk: str, obs: Observation, kind: str, flags: list, reason: str) -> Decision:
        key = (hk, obs.graph_hash, S.host_of(obs.origin))
        self.state = State.HANDOFF
        if self._last_handoff_key == key and hk != "ASK_USER":
            self.polls += 1
            if self.polls <= self.max_polls:
                return Decision((Action("wait", text=f"waiting for user: {hk}"),), State.HANDOFF, "handoff", reason, kind, tuple(flags), handoff=hk)
        self._last_handoff_key = key
        self.polls = 0
        return Decision((Action("handoff", role=hk, text=reason[:200]),), State.HANDOFF, "handoff", reason, kind, tuple(flags), handoff=hk)

    def _ask(self, code: str, question: str, kind: str, flags: Sequence[str], *, key: tuple = (), issues: tuple = (),
             missing: tuple = ()) -> Decision:
        self.state = State.RECOVER if code in ("unknown", "stuck", "loop") else self.state
        return Decision((Action("handoff", role="ASK_USER", text=question[:200]),), self.state, "ask", code, kind,
                        tuple(flags), issues, question=question, missing=missing, handoff="ASK_USER")

    def _abort(self, reason: str, kind: str, flags: list, sticky: bool = False) -> Decision:
        self.state = State.ABORT
        return Decision((Action("handoff", role="ABORT", text=reason[:200]),), State.ABORT, "abort", reason, kind, tuple(flags))

    def _count(self, actions: Sequence[Action], key: tuple) -> None:
        if any(a.op in ("click", "choose", "fill_wallet", "fill_intent", "wait") for a in actions):
            self.seen[key] += 1

    def _load_hints(self) -> None:
        if self.hints is not None or self.policy.bound is None:
            return
        loader = self.hints_loader
        if loader is None:
            return
        try:
            self.hints = loader.hints_for(self.policy.bound, self.intent)
        except Exception:
            self.hints = None
        if self.hints:
            for o in self.hints.origins:
                self.policy.expected.add(S.host_of(o))
            self.policy.psp = tuple(self.policy.psp) + tuple(self.hints.psp)
        else:
            self.hints = Hints()  # sentinel: looked up, nothing found

    # -- vetting ---------------------------------------------------------------
    def _vet(self, actions: Sequence[Action], obs: Observation, verdict: S.OriginVerdict,
             controls: Mapping[str, Control], flags: Optional[list] = None, confirmed: bool = False) -> list[Action]:
        """Every action passes the intent-scope check before it leaves the machine."""
        flags = flags if flags is not None else []
        allc = getattr(self, "_controls_map", dict(controls))
        field_nids = {c.node.nid for c in obs.classified if c.node.visible and not c.node.disabled}
        cand_nids = {c.nid for c in obs.candidates}
        out = []
        for a in actions:
            if a.op == "click" and a.role.startswith("consent."):
                ok = a.nid in self._consent_nids or a.nid in self._terms_nids
                ok = ok and (a.role == "consent.untick" or (a.role == "consent.tick_terms" and (confirmed or self._terms_ok(obs))))
                if ok:
                    out.append(a)
                else:
                    flags.append(f"refused:{a.op}:{a.nid}:consent")
                continue
            v = S.check_scope(a, controls=allc, field_nids=field_nids, candidate_nids=cand_nids, origin=verdict,
                              intent_kind=getattr(self.intent, "kind", "order"), confirmed=confirmed)
            if v.ok:
                out.append(a)
            else:
                flags.append(f"refused:{a.op}:{a.nid}:{v.reason}")
        return out
