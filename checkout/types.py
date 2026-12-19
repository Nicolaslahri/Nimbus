"""Shared types for the universal checkout engine.

Every part of the engine imports these exact names (design section 3). All data
classes are frozen and hashable (tuples, never lists) so graphs can be hashed,
cached and compared. Nothing in here ever carries a field *value*: nodes only
say whether a value exists and how long it is.
"""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field, fields
from typing import Any, Mapping, Optional, Protocol, Sequence, runtime_checkable

NODE_KINDS = ("field", "choice", "button", "text", "frame", "total", "captcha", "file")


# ----------------------------------------------------------------------------
# helpers


def _snake(key: str) -> str:
    key = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", key)
    key = key.replace("-", "_").lower()
    return _ALIASES.get(key, key)


_ALIASES = {"max_length": "maxlength", "read_only": "readonly", "input_mode": "inputmode",
            "place_holder": "placeholder", "aria_label": "aria", "type": "input_type",
            "frame_id": "frame_path", "has_val": "has_value"}


def _tup(v: Any) -> tuple:
    if v is None:
        return ()
    if isinstance(v, (str, bytes)):
        return (v,)
    return tuple(v)


def _s(v: Any) -> str:
    return "" if v is None else str(v)


# ----------------------------------------------------------------------------
# observation


@dataclass(frozen=True)
class Node:
    nid: str
    kind: str = "field"  # one of NODE_KINDS
    frame_path: str = ""
    role: str = ""
    tag: str = ""
    input_type: str = ""
    autocomplete: tuple[str, ...] = ()
    name: str = ""
    ident: str = ""  # id attribute
    label: str = ""
    placeholder: str = ""
    aria: str = ""
    title: str = ""
    nearby: str = ""  # bounded to 80 chars by the observer
    pattern: str = ""
    maxlength: int = 0  # 0 = unset
    inputmode: str = ""
    readonly: bool = False
    disabled: bool = False
    visible: bool = True
    in_shadow: bool = False
    frame_origin: str = ""
    options: tuple[str, ...] = ()
    checked: bool = False
    selected: bool = False
    rect: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    has_value: bool = False
    value_len: int = 0
    lang: str = ""
    text: str = ""  # visible text (buttons/links/headings/totals); button value attrs go here too
    # extras the observer may know (all optional, never values)
    attrs: tuple[tuple[str, str], ...] = ()  # e.g. formcontrolname, data-field, aria-pressed, class
    group_hint: str = ""  # observer-assigned group id (radio name, fieldset id)

    def attr(self, key: str, default: str = "") -> str:
        want = key.replace("_", "").replace("-", "").lower()
        for k, v in self.attrs:
            if k == key or k.replace("_", "").replace("-", "").lower() == want:
                return v
        return default

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Node":
        known = {f.name for f in fields(cls)}
        kw: dict[str, Any] = {}
        extra: list[tuple[str, str]] = []
        for k, v in d.items():
            sk = _snake(k)
            if sk == "id":
                sk = "ident"
            if sk in known:
                kw[sk] = v
            elif isinstance(v, (str, int, float, bool)):
                extra.append((sk, str(v)))
        for k in ("autocomplete", "options"):
            if k in kw:
                v = kw[k]
                if k == "autocomplete" and isinstance(v, str):
                    v = v.split()
                kw[k] = tuple(_s(x) for x in _tup(v))
        if "attrs" in kw:
            a = kw["attrs"]
            if isinstance(a, Mapping):
                a = a.items()
            kw["attrs"] = tuple((_s(k), _s(v)) for k, v in a)
        if extra:
            kw["attrs"] = tuple(kw.get("attrs", ())) + tuple(extra)
        if "rect" in kw:
            r = tuple(float(x) for x in kw["rect"])
            kw["rect"] = (r + (0.0,) * 4)[:4]
        for k in ("nid", "kind", "frame_path", "role", "tag", "input_type", "name", "ident", "label",
                  "placeholder", "aria", "title", "nearby", "pattern", "inputmode", "frame_origin",
                  "lang", "text", "group_hint"):
            if k in kw:
                kw[k] = _s(kw[k])
        if "maxlength" in kw:
            try:
                kw["maxlength"] = max(0, int(kw["maxlength"] or 0))
            except (TypeError, ValueError):
                kw["maxlength"] = 0
        kw.setdefault("nid", "")
        return cls(**kw)


@dataclass(frozen=True)
class Group:
    """Observer-reported group (radio set, fieldset, otp boxes)."""

    gid: str
    kind: str = "choice"  # choice | otp | expiry | address | form
    nids: tuple[str, ...] = ()
    legend: str = ""


@dataclass(frozen=True)
class FormGraph:
    url_origin: str = ""
    url_path: str = ""
    title: str = ""
    lang: str = ""
    nodes: tuple[Node, ...] = ()
    frames: tuple[str, ...] = ()  # frame origins present
    groups: tuple[Group, ...] = ()
    captured_at: float = 0.0
    source: str = "dom"  # "dom" | "a11y" | "merged"

    def node(self, nid: str) -> Optional[Node]:
        for n in self.nodes:
            if n.nid == nid:
                return n
        return None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "FormGraph":
        groups = []
        for g in d.get("groups", ()) or ():
            if isinstance(g, Group):
                groups.append(g)
            else:
                groups.append(Group(gid=_s(g.get("gid", g.get("id", ""))), kind=_s(g.get("kind", "choice")),
                                    nids=tuple(_s(x) for x in g.get("nids", ())), legend=_s(g.get("legend", ""))))
        nodes = tuple(n if isinstance(n, Node) else Node.from_dict(n) for n in d.get("nodes", ()) or ())
        return cls(
            url_origin=_s(d.get("url_origin", d.get("urlOrigin", ""))),
            url_path=_s(d.get("url_path", d.get("urlPath", ""))),
            title=_s(d.get("title", "")),
            lang=_s(d.get("lang", "")),
            nodes=nodes,
            frames=tuple(_s(x) for x in d.get("frames", ()) or ()),
            groups=tuple(groups),
            captured_at=float(d.get("captured_at", d.get("capturedAt", 0.0)) or 0.0),
            source=_s(d.get("source", "dom")) or "dom",
        )


# ----------------------------------------------------------------------------
# semantics


@dataclass(frozen=True)
class Semantic:
    name: str
    confidence: float
    evidence: tuple[str, ...] = ()
    sensitivity: str = "none"  # "secret" | "pii" | "none"
    fill: str = "skip"  # "wallet" | "intent" | "user" | "skip" | "choice"


@dataclass(frozen=True)
class Classified:
    node: Node
    semantic: Semantic
    group_id: str = ""  # shared by the members of one logical field (OTP boxes, choice set)
    group_lead: bool = True  # False for non-lead members of a multi-node logical field
    group_nids: tuple[str, ...] = ()  # all member nids, in order, on every member
    needs_fallback: bool = False
    source: str = "heuristic"  # "heuristic" | "model" | "hint"


class PageKind(enum.Enum):
    location_gate = "location_gate"
    login_identifier = "login_identifier"
    login_password = "login_password"
    login_otp = "login_otp"
    login_chooser = "login_chooser"
    search = "search"
    product = "product"
    variant = "variant"
    cart = "cart"
    address = "address"
    slot = "slot"
    shipping = "shipping"
    review = "review"
    payment_method = "payment_method"
    payment_card = "payment_card"
    payment_upi = "payment_upi"
    payment_redirect = "payment_redirect"
    handoff_otp = "handoff_otp"
    handoff_captcha = "handoff_captcha"
    handoff_3ds = "handoff_3ds"
    handoff_upi = "handoff_upi"
    handoff_passkey = "handoff_passkey"
    handoff_social = "handoff_social"
    handoff_magic_link = "handoff_magic_link"
    handoff_bank = "handoff_bank"
    result = "result"
    subscription_plan = "subscription_plan"
    ticket_select = "ticket_select"
    bill_fetch = "bill_fetch"
    unknown = "unknown"


class HandoffKind(enum.Enum):
    OTP = "OTP"
    PASSKEY = "PASSKEY"
    SOCIAL_LOGIN = "SOCIAL_LOGIN"
    MAGIC_LINK = "MAGIC_LINK"
    CAPTCHA = "CAPTCHA"
    UPI_APPROVAL = "UPI_APPROVAL"
    UPI_QR = "UPI_QR"
    THREEDS_OTP = "THREEDS_OTP"
    THREEDS_APP = "THREEDS_APP"
    CVV = "CVV"
    FILE_UPLOAD = "FILE_UPLOAD"
    GEOLOCATION = "GEOLOCATION"
    AGE_GATE = "AGE_GATE"
    NETBANKING = "NETBANKING"
    BANK_PAGE = "BANK_PAGE"
    TERMS = "TERMS"


CONTROL_KINDS = ("advance", "final_pay", "dispatch", "avoid", "handoff", "other")
AVOID_KINDS = ("skip_cart", "destructive", "account_creation", "backward", "promo_apply", "upsell",
               "marketing_optin")


@dataclass(frozen=True)
class Control:
    nid: str
    kind: str = "other"  # one of CONTROL_KINDS
    avoid_kind: str = ""  # one of AVOID_KINDS when kind == "avoid"
    label: str = ""
    confidence: float = 0.0
    evidence: tuple[str, ...] = ()
    handoff: Optional[HandoffKind] = None  # set when kind == "handoff"


@dataclass(frozen=True)
class PageGuess:
    kind: PageKind
    confidence: float
    evidence: tuple[str, ...] = ()
    runners_up: tuple[tuple[PageKind, float], ...] = ()
    handoff: Optional[HandoffKind] = None


# ----------------------------------------------------------------------------
# intent and cart (shared with product-cart and machine-safety parts)


@dataclass(frozen=True)
class IntentItem:
    name: str
    qty: float = 1.0
    unit: str = ""  # g, kg, ml, l, pcs, ...
    pack_size: str = ""  # "6 pack", "500 g"
    brand: str = ""
    strength: str = ""  # "500 mg"
    size: str = ""
    color: str = ""
    veg: Optional[bool] = None
    options: tuple[tuple[str, str], ...] = ()  # extra required option key/values


@dataclass(frozen=True)
class OrderIntent:
    kind: str = "order"  # order | bill_pay | ticket | ride | subscription | topup | recharge
    items: tuple[IntentItem, ...] = ()
    max_total: float = 0.0  # 0 = not set
    currency: str = "INR"
    origins: tuple[str, ...] = ()  # allowed origins (empty = any, subject to wallet policy)
    address_handle: str = ""
    payment_handle: str = ""
    recurring_ok: bool = False
    notes: str = ""
    context: tuple[tuple[str, str], ...] = ()  # e.g. ("pincode","201301"), ("city","Noida")


@dataclass(frozen=True)
class CartLine:
    name: str
    qty: float = 1.0
    unit_price: float = 0.0
    amount: float = 0.0
    unit: str = ""
    pack: str = ""
    kind: str = "item"  # item | fee | discount | tax | tip | donation | insurance | addon | shipping
    pre_checked: bool = False


@dataclass(frozen=True)
class CartSnapshot:
    lines: tuple[CartLine, ...] = ()
    total: float = 0.0
    currency: str = ""
    address_hash: str = ""
    slot: str = ""
    payment_hint: str = ""
    recurring: bool = False
    origin: str = ""


@dataclass(frozen=True)
class CartFinding:
    kind: str
    severity: str = "warn"  # info | warn | block
    detail: str = ""


# ----------------------------------------------------------------------------
# actions and protocols


@dataclass(frozen=True)
class Action:
    op: str  # fill_wallet | fill_intent | click | choose | wait | scroll_into_view | handoff | stop_confirm
    nid: str = ""
    role: str = ""  # semantic name / FillRole for wallet fills
    handle: str = ""  # wallet handle "kind:slug" - never a secret
    text: str = ""  # non-secret text (fill_intent value, choose label, handoff kind)


@dataclass(frozen=True)
class FieldRef:
    nid: str
    frame_path: str = ""
    frame_origin: str = ""


@dataclass(frozen=True)
class FillTicket:
    nonce: str
    handle: str = ""
    role: str = ""
    ok: bool = True
    reason: str = ""


@dataclass(frozen=True)
class HandleHint:
    handle: str  # "kind:slug"
    kind: str
    label: str = ""  # non-secret display label (e.g. "Visa ending 4242")


@dataclass(frozen=True)
class FieldDescription:
    """The ONLY thing a model fallback ever sees about a field. No values, no URLs, no body text."""

    kind: str = "field"
    input_type: str = ""
    tag: str = ""
    role: str = ""
    label: str = ""
    placeholder: str = ""
    aria: str = ""
    title: str = ""
    nearby: str = ""
    options: tuple[str, ...] = ()
    neighbours: tuple[str, ...] = ()  # semantics of adjacent classified fields
    page_hint: str = ""  # coarse PageKind name, if known
    lang: str = ""
    maxlength: int = 0
    inputmode: str = ""


@runtime_checkable
class PageDriver(Protocol):
    def observe(self) -> FormGraph: ...

    def perform(self, action: Action) -> None: ...

    def settle(self) -> None: ...


@runtime_checkable
class WalletBridge(Protocol):
    def list_handles(self, kind: str) -> Sequence[HandleHint]: ...

    def request_fill(self, handle: str, role: str, target: FieldRef) -> FillTicket: ...

    def authorise_origin(self, handle: str, origin: str, frame_origin: str = "") -> bool: ...

    def mint_pay_token(self, cart_hash: str, total: float, origin: str, tab: str = "", frame: str = "") -> str: ...

    def consume_pay_token(self, token: str, cart_hash: str, total: float, origin: str) -> bool: ...

    def audit(self, event: Mapping[str, Any]) -> None: ...


@runtime_checkable
class ModelFallback(Protocol):
    """Receives a FieldDescription (as a plain dict) and returns a semantic name,
    ``(name, confidence)`` or ``{"semantic": name, "confidence": x}``. Anything else is rejected."""

    def classify(self, description: Mapping[str, Any]) -> Any: ...


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


@runtime_checkable
class MetricsSink(Protocol):
    def record(self, event: str, **fields: Any) -> None: ...
