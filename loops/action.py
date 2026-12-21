"""The model-facing action {"do":"loop",...}: validate it, then start a loop or control one.

    validate(act)            -> (True, spec) | (False, "helpful error"); never raises
    run(act, registry, say)  -> {"ok": bool, "say": str, "id": str | None}; never raises

A start spec is {"kind","name"?,"params","limits"}; a control spec is {"op","id"?,"amount"?}. Everything is
whitelisted and clamped here so the model can never ask for a runaway loop. Python 3.11+, standard library only.
"""
from __future__ import annotations

import re

from .runtime import LoopError

KINDS = ("scroll", "skip_ads", "refresh", "click", "watch", "keep_awake", "hold_volume",
         "click_every", "read_along", "watch_page", "watch_download", "watch_process", "volume_guard", "sleep_timer")
OPS = ("stop", "pause", "resume", "faster", "slower", "reverse", "more", "less", "stop_all", "list", "set")
STOP_ON = ("blur", "takeover", "end")
PARAMS = {
    "scroll": ("speed", "dir", "wpm", "speak", "at"),
    "skip_ads": (),
    "refresh": ("every_s", "until", "speed"),
    "click": ("text", "selector", "every_s", "speed"),
    "watch": ("text", "selector", "gone", "change", "notify", "every_s"),
    "keep_awake": (),
    "hold_volume": ("level",),
    "click_every": ("text", "selector", "every_s", "speed", "count"),
    "read_along": ("speed", "wpm", "speak"),
    "watch_page": ("text", "selector", "regex", "gone", "change", "notify", "every_s"),
    "watch_download": ("path", "notify"),
    "watch_process": ("pid", "name", "notify"),
    "volume_guard": ("level", "while", "duck"),
    "sleep_timer": ("for_s",),
}
KIND_ALIASES = {"scrolling": "scroll", "autoscroll": "scroll", "read": "scroll", "skip_ad": "skip_ads", "skipads": "skip_ads",
                "skip": "skip_ads", "ads": "skip_ads", "reload": "refresh", "refreshing": "refresh", "clicking": "click",
                "monitor": "watch", "watching": "watch", "awake": "keep_awake", "stay_awake": "keep_awake",
                "caffeinate": "keep_awake", "volume": "hold_volume", "keep_volume": "hold_volume",
                "clickevery": "click_every", "click_every": "click_every", "readalong": "read_along", "read_aloud": "read_along",
                "watchpage": "watch_page", "watch_downloads": "watch_download", "download": "watch_download",
                "process": "watch_process", "volumeguard": "volume_guard", "sleeptimer": "sleep_timer",
                "timer": "sleep_timer"}
OP_ALIASES = {"cancel": "stop", "end": "stop", "enough": "stop", "halt": "stop", "stop_everything": "stop_all",
              "stopall": "stop_all", "cancel_all": "stop_all", "hold": "pause", "continue": "resume", "unpause": "resume",
              "speed_up": "faster", "quicker": "faster", "slow_down": "slower", "back": "reverse", "status": "list",
              "what": "list"}
SPEED_MIN, SPEED_MAX = 0.1, 8.0
MAX_S, MIN_S = 28800, 1
MIN_EVERY_S = 1.0
_WORDS = {"crawl": 0.25, "very slow": 0.25, "very slowly": 0.25, "slow": 0.5, "slowly": 0.5, "gentle": 0.5, "gently": 0.5,
          "normal": 1.0, "medium": 1.0, "steady": 1.0, "fast": 2.0, "quick": 2.0, "quickly": 2.0, "very fast": 4.0,
          "very quickly": 4.0, "rapid": 4.0}

PROMPT_SNIPPET = (
    'LOOP {"do":"loop","kind":K,"params":{..},"limits":{"max_s":N}} = KEEP doing something until the user says stop; '
    'runs locally, no more model turns. K: scroll{speed:"slow"|0.1-8,dir:1|-1}, skip_ads, refresh{every_s,until:{text|change:"price"}}, '
    'click|click_every{text|selector,every_s}, watch|watch_page{text|selector|regex|change,notify}, keep_awake, hold_volume|volume_guard{level}, '
    'read_along{wpm,speed}, watch_download{path}, watch_process{pid|name}, sleep_timer{for_s}. '
    'limits: max_s<=28800. Optional "name". '
    'Control: {"do":"loop","op":"stop|pause|resume|faster|slower|reverse|more|less|set|stop_all|list","id":name,"amount":x}. '
    'Never repeat the action yourself.'
)

SCHEMA = {
    "type": "object",
    "properties": {
        "do": {"const": "loop"},
        "kind": {"enum": list(KINDS)},
        "name": {"type": "string", "maxLength": 24},
        "params": {"type": "object", "properties": {
            "speed": {"oneOf": [{"type": "number", "minimum": SPEED_MIN, "maximum": SPEED_MAX}, {"type": "string"}]},
            "dir": {"enum": [1, -1]}, "wpm": {"type": "number", "minimum": 40, "maximum": 600}, "speak": {"type": "boolean"},
            "every_s": {"type": "number", "minimum": MIN_EVERY_S}, "text": {"type": "string", "maxLength": 120},
            "selector": {"type": "string", "maxLength": 200}, "gone": {"type": "boolean"}, "notify": {"type": "boolean"},
            "change": {"oneOf": [{"enum": ["price"]}, {"type": "boolean"}]}, "regex": {"type": "string", "maxLength": 200},
            "path": {"type": "string", "maxLength": 300}, "pid": {"type": "integer", "minimum": 1},
            "name": {"type": "string", "maxLength": 60}, "while": {"enum": ["call"]}, "duck": {"type": "boolean"},
            "count": {"type": "integer", "minimum": 1}, "for_s": {"type": "number", "minimum": 1, "maximum": MAX_S},
            "level": {"type": "integer", "minimum": 0, "maximum": 100},
            "until": {"type": "object", "properties": {"text": {"type": "string"}, "selector": {"type": "string"},
                                                       "change": {"enum": ["price"]}, "gone": {"type": "boolean"}}},
        }, "additionalProperties": False},
        "limits": {"type": "object", "properties": {
            "max_s": {"type": "number", "minimum": MIN_S, "maximum": MAX_S},
            "stop_on": {"type": "array", "items": {"enum": list(STOP_ON)}}}, "additionalProperties": False},
        "op": {"enum": list(OPS)},
        "id": {"type": "string"},
        "amount": {"oneOf": [{"type": "number"}, {"type": "string"}, {"type": "object"}]},
    },
    "required": ["do"],
    "oneOf": [{"required": ["kind"]}, {"required": ["op"]}],
}


class _Bad(Exception):
    pass


def _norm(s) -> str:
    return re.sub(r"[\s\-]+", "_", str(s or "").strip().lower())


def _num(v, name: str) -> float:
    if isinstance(v, bool):
        raise _Bad(f"{name} must be a number")
    try:
        x = float(v) if isinstance(v, (int, float)) else float(str(v).strip().rstrip("xXsS%"))
    except (TypeError, ValueError):
        raise _Bad(f"{name} must be a number, got {v!r}") from None
    if x != x or x in (float("inf"), float("-inf")):
        raise _Bad(f"{name} must be a finite number")
    return x


def _speed(v) -> float:
    if isinstance(v, str) and v.strip().lower() in _WORDS:
        return _WORDS[v.strip().lower()]
    return round(min(max(_num(v, "speed"), SPEED_MIN), SPEED_MAX), 3)


def _text(v, name: str, cap: int) -> str:
    s = str(v).strip()
    if not s:
        raise _Bad(f"{name} is empty")
    return s[:cap]


def _bool(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def _regex(v) -> str:
    rx = _text(v, "regex", 200)
    try:
        re.compile(rx)
    except re.error as e:
        raise _Bad(f"regex is not valid: {e}") from None
    return rx


def _until(v) -> dict:
    if isinstance(v, str):
        v = {"text": v}
    if not isinstance(v, dict):
        raise _Bad("until must be an object like {\"text\": \"in stock\"} or {\"change\": \"price\"}")
    out: dict = {}
    if v.get("text"):
        out["text"] = _text(v["text"], "until.text", 120)
    if v.get("selector"):
        out["selector"] = _text(v["selector"], "until.selector", 200)
    if _norm(v.get("change")) == "price":
        out["change"] = "price"
    if "gone" in v:
        out["gone"] = _bool(v["gone"])
    if not out:
        raise _Bad("until needs text, selector or change:\"price\"")
    return out


def _param(key: str, v):
    if key == "speed":
        return _speed(v)
    if key == "dir":
        if isinstance(v, str) and _norm(v) in ("up", "back", "backward", "backwards", "reverse"):
            return -1
        if isinstance(v, str) and _norm(v) in ("down", "forward", "forwards"):
            return 1
        return -1 if _num(v, "dir") < 0 else 1
    if key == "wpm":
        return int(min(max(_num(v, "wpm"), 40), 600))
    if key == "every_s":
        return round(max(_num(v, "every_s"), MIN_EVERY_S), 3)
    if key == "level":
        return int(min(max(_num(v, "level"), 0), 100))
    if key in ("speak", "gone", "notify", "duck"):
        return _bool(v)
    if key == "regex":
        return _regex(v)
    if key == "path":
        return _text(v, "path", 300)
    if key == "name":
        return _text(v, "name", 60)
    if key == "pid":
        n = int(_num(v, "pid"))
        if n < 1:
            raise _Bad("pid must be a positive number")
        return n
    if key == "count":
        return int(min(max(_num(v, "count"), 1), 100000))
    if key == "for_s":
        return int(min(max(_num(v, "for_s"), MIN_S), MAX_S))
    if key == "while":
        if _norm(v) not in ("call", "calls", "a_call", "meeting"):
            raise _Bad("while must be \"call\"")
        return "call"
    if key == "text":
        return _text(v, "text", 120)
    if key == "selector":
        return _text(v, "selector", 200)
    if key == "change":
        if isinstance(v, bool) or _norm(v) in ("true", "any", "yes", "1"):
            return bool(_bool(v))
        if _norm(v) != "price":
            raise _Bad("change must be \"price\" or true")
        return "price"
    if key == "until":
        return _until(v)
    raise _Bad(f"unknown param {key}")


_PARAM_ALIASES = {"every": "every_s", "every_seconds": "every_s", "interval": "every_s", "interval_s": "every_s",
                  "seconds": "every_s", "direction": "dir", "volume": "level", "percent": "level"}


def _limits(raw) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _Bad("limits must be an object like {\"max_s\": 600}")
    out: dict = {}
    for k, v in raw.items():
        k = _norm(k)
        if k in ("max_s", "max_seconds", "duration_s", "seconds"):
            out["max_s"] = int(min(max(_num(v, "max_s"), MIN_S), MAX_S))
        elif k in ("max_min", "max_minutes", "minutes"):
            out["max_s"] = int(min(max(_num(v, "max_min") * 60, MIN_S), MAX_S))
        elif k in ("max_h", "max_hours", "hours"):
            out["max_s"] = int(min(max(_num(v, "max_h") * 3600, MIN_S), MAX_S))
        elif k == "stop_on":
            items = [v] if isinstance(v, str) else v
            if not isinstance(items, (list, tuple)):
                raise _Bad("stop_on must be a list")
            out["stop_on"] = [s for s in dict.fromkeys(_norm(i) for i in items) if s in STOP_ON]
    return out


def _slug(name) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", str(name).strip().lower()).strip("-")[:24]


def _sel(act: dict) -> str | None:
    v = act.get("id") if act.get("id") not in (None, "") else act.get("name")
    if v in (None, ""):
        return None
    return str(v).strip() or None


def validate(act) -> tuple[bool, dict | str]:
    """Check and normalise a {"do":"loop",...} action. Never raises."""
    try:
        return _validate(act)
    except _Bad as e:
        return False, str(e)
    except Exception as e:  # noqa: BLE001
        return False, f"bad loop action: {e}"


def _validate(act) -> tuple[bool, dict | str]:
    if not isinstance(act, dict):
        return False, "a loop action must be an object like {\"do\":\"loop\",\"kind\":\"scroll\"}"
    if act.get("op") not in (None, ""):
        op = _norm(act["op"])
        op = OP_ALIASES.get(op, op)
        if op not in OPS:
            return False, f"unknown loop op '{act['op']}'. Use one of: {', '.join(OPS)}"
        spec: dict = {"op": op}
        sel = _sel(act)
        if sel:
            spec["id"] = sel
        if op == "set":
            amt = act.get("amount", act.get("speed"))
            if isinstance(amt, dict):
                patch = {}
                if "speed" in amt:
                    patch["speed"] = _speed(amt["speed"])
                if "dir" in amt:
                    patch["dir"] = _param("dir", amt["dir"])
                if not patch:
                    raise _Bad("set needs a speed or dir")
                spec["amount"] = patch
            elif amt is None:
                raise _Bad("set needs an amount, e.g. {\"op\":\"set\",\"amount\":2}")
            else:
                spec["amount"] = _speed(amt)
        elif op in ("faster", "slower", "more", "less") and str(act.get("amount") or "").strip().lower() == "half":
            spec["amount"] = "half"
        return True, spec
    raw_kind = _norm(act.get("kind"))
    kind = KIND_ALIASES.get(raw_kind, raw_kind)
    if kind not in KINDS:
        what = f"unknown loop kind '{act.get('kind')}'" if raw_kind else "a loop needs a kind"
        return False, f"{what}. Use one of: {', '.join(KINDS)}"
    raw = act.get("params") or {}
    if not isinstance(raw, dict):
        return False, "params must be an object"
    allowed = PARAMS[kind]
    params: dict = {}
    for k, v in raw.items():
        k = _norm(k)
        k = _PARAM_ALIASES.get(k, k)
        if k in allowed and v is not None:
            params[k] = _param(k, v)
    for k in allowed:   # a model that put loose params at the top level still gets them
        if k not in params and act.get(k) is not None:
            params[k] = _param(k, act[k])
    if kind in ("click", "click_every") and not (params.get("text") or params.get("selector")):
        params["text"] = "next"
    if kind in ("watch", "watch_page") and not (params.get("text") or params.get("selector") or params.get("regex")
                                               or params.get("change")):
        raise _Bad("watch needs text, selector or change:\"price\" to look for")
    if kind == "watch_process" and not (params.get("pid") or params.get("name")):
        raise _Bad("watch_process needs a pid or a process name")
    if kind == "sleep_timer" and "for_s" not in params:
        raise _Bad("sleep_timer needs for_s, how many seconds until sleep")
    if kind in ("hold_volume", "volume_guard") and "level" not in params:
        params["level"] = 25
    if kind == "refresh" and "every_s" not in params:
        params["every_s"] = 60.0
    limits = _limits(act.get("limits"))
    for k in ("max_s", "max_min", "max_minutes", "stop_on"):  # top-level shortcuts
        if k in act:
            for lk, lv in _limits({k: act[k]}).items():
                limits.setdefault(lk, lv)
    spec = {"kind": kind, "params": params, "limits": limits}
    name = _slug(act.get("name") or "")
    if name:
        spec["name"] = name
    return True, spec


class _Result(dict):
    """A dict that prints as its spoken line and answers `"text" in result` from it, so callers that still treat
    the result as text keep working."""
    def __init__(self, ok: bool, say: str, id: str | None = None) -> None:
        super().__init__(ok=ok, say=say, id=id)

    def __str__(self) -> str:
        return self["say"]

    def __contains__(self, item) -> bool:
        return dict.__contains__(self, item) or (isinstance(item, str) and item in self["say"])


def _result(ok: bool, say: str, id: str | None = None) -> dict:
    return _Result(ok, say, id)


def _names(ls) -> str:
    return " and ".join(getattr(l, "name", str(l)) for l in ls)


def run(act, registry, say=None) -> dict:
    """Start or control a loop. registry: a LoopRegistry or anything with .loops (the Daemon). say(text) is called
    with the spoken line when given. Never raises."""
    out = _run(act, registry)
    if say is not None:
        try:
            say(out["say"])
        except Exception:  # noqa: BLE001
            pass
    return out


def _run(act, owner) -> dict:
    reg = getattr(owner, "loops", owner)
    if reg is None:
        return _result(False, "loops are not available")
    ok, spec = validate(act)
    if not ok:
        return _result(False, f"could not do that: {spec}")
    try:
        if "op" in spec:
            return _control(spec, reg)
        loop = reg.start(spec)
        txt = (act["say"] if isinstance(act.get("say"), str) and act["say"].strip() else
               f"started {loop.name} ({getattr(loop, 'label', loop.kind)}); say stop to end it")
        return _result(True, txt, getattr(loop, "id", None))
    except LoopError as e:
        return _result(False, f"could not start: {e}")
    except Exception as e:  # noqa: BLE001
        return _result(False, f"loop failed: {e}")


def _control(spec: dict, reg) -> dict:
    op, sel, amt = spec["op"], spec.get("id"), spec.get("amount")
    if op == "list":
        from .controller import describe
        ls = reg.list()
        return _result(True, describe(reg), ls[-1].id if ls else None)
    if op == "stop_all" or (op == "stop" and not sel):
        ls = reg.stop_all("you said stop")
        return _result(True, f"Stopped {_names(ls)}." if ls else "Nothing to stop.", ls[0].id if ls else None)
    if op == "stop":
        ls = reg.stop(sel, "you said stop")
        return _result(bool(ls), f"Stopped {_names(ls)}." if ls else f"No loop '{sel}' to stop.", ls[0].id if ls else None)
    if op == "pause":
        ls = reg.pause(sel, "paused by you") if sel else reg.pause_all("paused by you", only_input=False)
        return _result(bool(ls), "Paused." if ls else "Nothing to pause.", ls[0].id if ls else None)
    if op == "resume":
        ls = reg.resume(sel) if sel else reg.resume_all()
        return _result(bool(ls), "Resuming." if ls else "Nothing is paused.", ls[0].id if ls else None)
    loop = reg.adjust(sel, op, amt)
    if loop is None:
        return _result(False, "Nothing to adjust.")
    return _result(True, "Done.", getattr(loop, "id", None))
