# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Allow-listed schemas for wallet and shop events, and the one function every emit() goes through.

For the five wallet/shop events only the listed keys survive, with the listed types; free-form `data` is dropped.
For every other event the whole payload is deep-scrubbed by wallet.redact. If redaction itself fails the event is
dropped and an audit entry is attempted (fail closed): a raw event is never emitted.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

from . import redact

# Schema mini-language: "str:N" (max N chars), "int", "num", "bool", "enum:a|b|c", "handle", "role",
# ["item-schema"] for a list, {"k": schema} for a nested dict. Unknown keys are dropped; bad values are dropped.
_HANDLE = re.compile(r"^(login|card|upi|addr):[a-z0-9][a-z0-9._-]{0,63}$")
_ROLES = ("username|password|totp|cc-number|cc-exp|cc-name|cc-csc|address-line1|address-line2|address-city|"
          "address-state|address-postal|phone|upi-id")
_LINE = {"name": "str:120", "qty": "num", "unit_price": "num", "line_total": "num"}
_FEE = {"label": "str:80", "amount": "num"}
_FINDING = {"kind": "str:40", "severity": "enum:block|warn|info", "detail": "str:200"}

EVENT_SCHEMAS: dict[str, dict] = {
    "wallet_fill": {"handle": "handle", "role": "enum:" + _ROLES, "origin": "str:120", "task": "str:64",
                    "tab": "int", "frame": "int", "outcome": "enum:ok|refused|error", "hint": "str:80", "at": "num"},
    "wallet_refused": {"handle": "handle", "role": "enum:" + _ROLES, "origin": "str:120", "task": "str:64",
                       "tab": "int", "frame": "int", "reason": "str:64", "warning": "str:200", "at": "num"},
    "shop_state": {"task": "str:64", "state": "str:40", "step": "str:80", "merchant": "str:80", "origin": "str:120",
                   "items": "int", "total": "num", "message": "str:200", "at": "num"},
    "confirm_card": {"id": "str:64", "task": "str:64", "merchant": "str:80", "origin": "str:120", "lines": [_LINE],
                     "fees": [_FEE], "discounts": [_FEE], "total": "num", "currency": "str:8",
                     "address_display": "str:200", "payment_hint": "str:80", "slot_or_eta": "str:80",
                     "cart_hash": "str:80", "needs_extra_confirm": "bool", "reasons": ["str:200"],
                     "findings": [_FINDING], "expires_at": "num", "first_time_merchant": "bool"},
    "handoff": {"task": "str:64", "state": "enum:waiting_user_otp|waiting_user_upi|waiting_user_3ds|waiting_user_cvv|"
                                           "confirming_result|done|cancelled", "merchant": "str:80",
                "message": "str:200", "cancellable": "bool", "at": "num"},
}


def _check(schema: Any, v: Any) -> "tuple[bool, Any]":
    if isinstance(schema, list):
        if not isinstance(v, (list, tuple)):
            return False, None
        out = []
        for item in v[:50]:
            ok, x = _check(schema[0], item)
            if ok:
                out.append(x)
        return True, out
    if isinstance(schema, dict):
        if not isinstance(v, dict):
            return False, None
        return True, _apply(schema, v)
    if schema == "int":
        return (isinstance(v, int) and not isinstance(v, bool)), v
    if schema == "num":
        return (isinstance(v, (int, float)) and not isinstance(v, bool)), v
    if schema == "bool":
        return isinstance(v, bool), v
    if schema == "handle":
        return (isinstance(v, str) and bool(_HANDLE.match(v))), v
    if schema.startswith("enum:"):
        return (isinstance(v, str) and v in schema[5:].split("|")), v
    if schema.startswith("str:"):
        if not isinstance(v, str):
            return False, None
        return True, redact.scrub_line(v)[: int(schema[4:])]
    return False, None


def _apply(schema: dict, data: dict) -> dict:
    out: dict = {}
    for k, sch in schema.items():
        if k in data:
            ok, v = _check(sch, data[k])
            if ok:
                out[k] = v
    return out


def sanitize(ev: str, data: Any) -> Any:
    """The payload to emit for (ev, data). Raises on redaction failure; use safe_event() in hooks."""
    schema = EVENT_SCHEMAS.get(ev)
    if schema is not None:
        return _apply(schema, data) if isinstance(data, dict) else {}
    return redact.scrub(data)


_audit_sink: Optional[Callable[[str, str], None]] = None


def set_failure_audit(fn: Optional[Callable[[str, str], None]]) -> None:
    """fn(event_name, reason_code) is called when an event had to be dropped. Must not raise secrets."""
    global _audit_sink
    _audit_sink = fn


def safe_event(ev: str, data: Any) -> "tuple[str, Any] | None":
    """What emit() should write, or None if the event must be dropped. Never raises."""
    try:
        return ev, sanitize(ev, data)
    except Exception as e:  # noqa: BLE001
        try:
            if _audit_sink:
                _audit_sink(str(ev)[:40], type(e).__name__)
        except Exception:  # noqa: BLE001
            pass
        return None


def safe_line(line: str) -> str:
    """A log line, redacted. On any failure the line is replaced by a fixed notice."""
    try:
        return redact.scrub_line(line)
    except Exception:  # noqa: BLE001
        return redact.MARK + ": log line dropped]"


def safe_model_json(note: Any) -> str:
    """json.dumps for model prompts, with the deep scrub applied first. On failure the note is withheld."""
    import json
    try:
        return json.dumps(redact.scrub(note), ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return json.dumps({"error": "note withheld: redaction failed"})
