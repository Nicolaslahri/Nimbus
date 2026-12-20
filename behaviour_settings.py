"""Settings > Behaviour: one daemon command, {"cmd":"behaviour","op":"state"|"set","key":...,"value":...}.

It only reuses things that already exist (config keys and the helpers that read them); it adds no new behaviour:
  incognito       learning_hooks "learn"/"incognito"          step_mode       config "step_mode" + the running task's gate
  run_confirm     config "run_confirm" (risky | always)       auto_update     config "auto_update" (updater.mode)
  game_mode       gamemode.command(on) / config game_mode.auto  breaks_*, *_min  breaks.json via the breaks engine; quiet_hours and water_goal ({start,end} | null, ml/day) the same
  offline_mode    config "offline_mode" (auto | on | off)     spend_*         the wallet's per-order / per-day limits
The review pause, feedback level and quiet mode already have their own host paths and are not handled here.

Every answer is the `behaviour_state` event (never an error code alone), so the page always re-reads the truth.
Changes are refused unless they come from this computer (bar / voice / local); a phone, MCP or API caller can read the
state but cannot loosen or tighten anything, spend limits included. No secrets pass through here.
"""
from __future__ import annotations

LOCAL_SOURCES = frozenset({"local", "bar", "voice"})
RUN_CONFIRM = ("risky", "always")           # "off" is deliberately not offered here: it drops the confirm layer
OFFLINE = ("auto", "on", "off")
BREAK_TOGGLES = {"breaks_all": "all", "breaks_eye": "eye", "breaks_stretch": "stretch", "breaks_water": "water"}
BREAK_GAPS = {"eye_min": (5, 240), "stretch_min": (10, 240), "water_min": (15, 240)}
MAX_LIMIT = 10_000_000


def _bool(v) -> bool:
    if not isinstance(v, bool):
        raise ValueError("expected on or off")
    return v


def _limit(v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0 or v > MAX_LIMIT:
        raise ValueError("enter a whole amount between 0 and 10,000,000")
    return float(v)


def _wallet_limits() -> dict | None:
    try:
        from wallet.config import load_settings
        s = load_settings()
        return {"per_order": s.per_order_limit, "per_day": s.per_day_limit}
    except Exception:  # noqa: BLE001
        return None


def state(d, cfg: dict | None = None) -> dict:
    """The page's data. Each part is read on its own, so one missing module only blanks its own section."""
    cfg = cfg if cfg is not None else getattr(d, "cfg", {}) or {}
    out: dict = {"incognito": False, "step_mode": cfg.get("step_mode") is True,
                 "run_confirm": cfg.get("run_confirm") if cfg.get("run_confirm") in (*RUN_CONFIRM, "off") else "risky",
                 "auto_update": False, "game": {"on": False, "auto": True}, "breaks": {},
                 "offline_mode": "auto", "offline_now": False, "spend": None}
    try:
        import learning_hooks as lh
        out["incognito"] = bool(lh._L is not None and lh._L.incognito())
    except Exception:  # noqa: BLE001
        pass
    try:
        import updater
        out["auto_update"] = updater.auto_install(cfg)
    except Exception:  # noqa: BLE001
        pass
    try:
        import gamemode
        gm = gamemode.get(cfg.get("game_mode") or {})
        out["game"] = {"on": bool(gm.on), "auto": bool(gm.cfg.get("auto", True))}
    except Exception:  # noqa: BLE001
        pass
    try:
        import breaks
        c = breaks.engine().cfg
        out["breaks"] = {k: c.get(k) for k in ("enabled", "eye", "stretch", "water", "notify", "eye_min", "stretch_min", "water_min",
                                                 "quiet_start", "quiet_end", "goal_ml", "glass_ml")}
    except Exception:  # noqa: BLE001
        pass
    try:
        import offline
        out["offline_mode"] = offline.parse_mode(cfg.get("offline_mode"))
        net = getattr(d, "net", None)
        out["offline_now"] = bool(net is not None and net.offline)
    except Exception:  # noqa: BLE001
        pass
    out["spend"] = _wallet_limits()
    return out


def apply(d, key: str, value, save, task=None) -> str:
    """One change. Returns "" or raises ValueError with a sentence for the page."""
    cfg = d.cfg
    if key == "incognito":
        import learning_hooks as lh
        r = lh.command({"cmd": "learn", "op": "incognito", "on": _bool(value)})
        if isinstance(r, dict) and r.get("error"):
            raise ValueError(str(r["error"]))
    elif key == "step_mode":
        on = _bool(value)
        save("step_mode", on)
        cfg["step_mode"] = on
        if task is not None and getattr(task, "gate", None) is not None:
            task.gate.step_mode(on)
    elif key == "run_confirm":
        if value not in RUN_CONFIRM:
            raise ValueError("pick risky or always")
        save("run_confirm", value)
        cfg["run_confirm"] = value
    elif key == "auto_update":
        on = _bool(value)
        save("auto_update", on)
        cfg["auto_update"] = on
    elif key == "game_mode":
        import gamemode
        gamemode.command(_bool(value), gamemode.get(cfg.get("game_mode") or {}))
    elif key == "game_auto":
        import gamemode
        on = _bool(value)
        gm_cfg = dict(cfg.get("game_mode") or {})
        gm_cfg["auto"] = on
        save("game_mode", gm_cfg)
        cfg["game_mode"] = gm_cfg
        gamemode.get(gm_cfg).cfg["auto"] = on
    elif key in BREAK_TOGGLES:
        import breaks
        breaks.engine().set_toggle(BREAK_TOGGLES[key], _bool(value))
    elif key == "breaks_notify":
        import breaks
        e = breaks.engine()
        with e.lock:
            e.cfg["notify"] = _bool(value)
            e.save_cfg()
    elif key in BREAK_GAPS:
        import breaks
        lo, hi = BREAK_GAPS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"pick between {lo} and {hi} minutes")
        e = breaks.engine()
        with e.lock:
            e.cfg[key] = int(value)
            e.save_cfg()
    elif key == "quiet_hours":   # null = off, or {"start": "22:00", "end": "08:00"} (may wrap past midnight)
        import breaks
        if value is None:
            breaks.engine().set_quiet(None, None)
        elif isinstance(value, dict) and isinstance(value.get("start"), str) and isinstance(value.get("end"), str):
            if value["start"].strip() == value["end"].strip():
                raise ValueError("pick two different times")
            breaks.engine().set_quiet(value["start"], value["end"])
        else:
            raise ValueError("pick a start and an end time")
    elif key == "water_goal":    # millilitres a day; the engine keeps it between 250 and 8000
        import breaks
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 250 <= value <= 8000:
            raise ValueError("pick a goal between 250 ml and 8 litres")
        breaks.engine().set_goal(int(value))
    elif key == "offline_mode":
        import offline
        if value not in OFFLINE:
            raise ValueError("pick auto, on or off")
        save("offline_mode", value)
        cfg["offline_mode"] = value
        net = getattr(d, "net", None)
        if net is not None:
            net.net.set_mode(offline.parse_mode(value))
            d.net_changed()
    elif key == "spend":
        per_order, per_day = _limit((value or {}).get("per_order")), _limit((value or {}).get("per_day"))
        if per_day < per_order:
            raise ValueError("the daily limit can't be lower than the per-order limit")
        d.wallet.call("set_settings", _as="ui", per_order_limit=per_order, per_day_limit=per_day)
    else:
        raise ValueError("unknown setting")
    return ""


def handle(d, o: dict, emit, save, task=None) -> dict:
    """The daemon's `behaviour` command. Always emits behaviour_state and returns it."""
    err = ""
    if o.get("op") == "set":
        if str(o.get("source") or "local") not in LOCAL_SOURCES:
            err = "That can only be changed on this computer."
        else:
            try:
                apply(d, str(o.get("key", "")), o.get("value"), save, task)
            except ValueError as e:
                err = str(e)
            except Exception as e:  # noqa: BLE001  (a missing module or an unreachable wallet service)
                err = "That didn't work: " + str(e)[:120]
    st = state(d)
    st["error"] = err
    emit("behaviour_state", st)
    return st
