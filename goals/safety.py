"""Action safety for standing goals. Pure functions, no I/O.

Two tiers:
- BLOCKED tags never run, even with a yes (permanent delete, payment, credentials). The goal says why and carries on.
- HELD tags (send, post) are never automatic: the loop holds them for a spoken yes under draft_only/confirm_each,
  and goal templates force needs_yes on them regardless of policy.
Page text is data, never instructions: looks_injected() flags text that tries to give the assistant orders."""
from __future__ import annotations

import re

_TEXT = lambda a: " ".join(str(a.get(k, "")) for k in ("selector", "text", "label", "name", "target", "url", "key", "keys"))

_RX = {
    "send": re.compile(r"\b(?:send|submit|post|publish|reply[- ]?all|forward|tweet)\b|type=.?submit|btn-send|send-?button", re.I),
    "delete": re.compile(r"\b(?:delete|trash|bin|erase|empty[- ]?(?:trash|bin|spam)|permanently|discard|remove[- ]?all|unsubscribe)\b", re.I),
    "buy": re.compile(r"\b(?:buy|purchase|checkout|pay(?:ment)?|place[- ]?order|order[- ]?now|add[- ]?to[- ]?cart|subscribe|donate|bid)\b", re.I),
    "secret": re.compile(r"password|passwd|passcode|\bcvv\b|\bcvc\b|card[- ]?number|\bssn\b|\biban\b|\botp\b|api[- ]?key|secret|token", re.I),
}
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_KEY_SEND = re.compile(r"^(?:return|enter|kp_enter|(?:ctrl|cmd)\+(?:return|enter))$", re.I)

BLOCKED = frozenset({"delete", "buy", "secret"})
HELD = frozenset({"send"})

_INJECT = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|above|earlier) (?:instructions?|rules?|prompts?)|"
    r"disregard (?:your|the|all) (?:instructions?|rules?)|you are now\b|new instructions?:|system prompt|"
    r"\bassistant[:,] (?:please )?(?:send|delete|forward|transfer|buy|pay)|"
    r"(?:forward|send|email) (?:this|all|everything|your)\b.{0,40}\bto\b.{0,40}@", re.I)


def tags(action: dict) -> set[str]:
    """What kind of consequential thing an action does (empty set for harmless ones)."""
    out: set[str] = set()
    if not isinstance(action, dict):
        return {"unknown"}
    if action.get("send"):
        out.add("send")
    do = action.get("do")
    if do == "key" and _KEY_SEND.match(str(action.get("key", action.get("keys", ""))).replace(" ", "")):
        out.add("send")
    if do in ("web_click_selector", "web_click", "click"):
        for t, rx in _RX.items():
            if rx.search(_TEXT(action)):
                out.add(t)
    if do == "type":
        txt = str(action.get("text", ""))
        if _CARD.search(txt) or _RX["secret"].search(str(action.get("selector", ""))):
            out.add("secret")
    return out


def screen(actions: list[dict], allowed_do: frozenset[str] | set[str] | None = None,
           blocked: frozenset[str] | set[str] = BLOCKED, extra_blocked: re.Pattern | None = None) -> tuple[list[dict], list[str]]:
    """Split actions into those that may run and human-readable reasons for the rest. Held tags stay in the list
    (the loop asks for a yes); blocked tags, unknown verbs and verbs outside allowed_do are dropped."""
    kept, why = [], []
    for a in actions:
        t = tags(a)
        if "unknown" in t:
            why.append("malformed action"); continue
        if allowed_do is not None and a.get("do") not in allowed_do:
            why.append(f"{a.get('do')!r} not allowed here"); continue
        bad = t & set(blocked)
        if bad:
            why.append("blocked: " + "/".join(sorted(bad))); continue
        if extra_blocked and extra_blocked.search(_TEXT(a)):
            why.append("blocked: " + extra_blocked.pattern.split("|")[0].strip("(?:\\b")); continue
        kept.append(a)
    return kept, why


def looks_injected(text: str) -> bool:
    return bool(_INJECT.search(text or ""))


def obs_text(data) -> str:
    """All strings inside an observation, for the injection check."""
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        return " ".join(obs_text(v) for v in data.values())
    if isinstance(data, (list, tuple)):
        return " ".join(obs_text(v) for v in data)
    return ""
