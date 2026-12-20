"""Config loader for the listening system.

Precedence (lowest to highest):
    core defaults < TOML file < legacy env (NIMBUS_MIC, ...) < NIMBUS_<SECTION>_<KEY> env < profile

`load` never raises on bad user input. A bad key (wrong type, out of range, unknown,
or one that breaks a cross-field rule) is dropped, the default (or the lower layer's
value) stays, and a message goes to `cfg._warnings`.

Extra attributes set on the returned Config (not part of to_dict/dump):
    _warnings        list[str]   everything that was dropped or odd
    _unknown         list[str]   dotted unknown keys seen in the file / env
    _layer_warnings  dict        {"file": [...], "env": [...], "profile": [...]}
    _profile         str         profile applied ("" if none)
    _source          str         path of the file that was read ("" if none)
    _restart_required list[str]  only set by watch(): changed keys that need a restart

stdlib only. No threads or I/O at import.
"""
from __future__ import annotations

import math
import os
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .core import Config, Dirs, TickThread, config_problems

__all__ = ["load", "validate", "dump", "watch", "Watcher", "PROFILES", "SAFE_LIVE",
           "default_path", "parse_toml", "LEGACY_ENV"]

# --------------------------------------------------------------------------
# Schema helpers
# --------------------------------------------------------------------------
MAX_FILE_BYTES = 1 << 20      # a config bigger than this is not a config; never slurp it

_P01 = (0.0, 1.0)
_POS = (1e-9, 1e9)
_NONNEG = (0.0, 1e9)

# dotted key -> (lo, hi) inclusive. Keys not listed get only a finiteness check.
RANGES: dict[str, tuple[float, float]] = {
    "audio.frame_ms": (5, 100), "audio.stall_s": (0.05, 120), "audio.ring_s": (1, 600),
    "aec.filter_ms": (10, 2000),
    "vad.on": _P01, "vad.off": _P01, "vad.min_speech_ms": (0, 5000),
    "vad.floor_ratio": (1.0, 50.0), "vad.floor_min": (0.0, 1.0),
    "endpoint.silence_ms": (50, 10000), "endpoint.silence_max_ms": (50, 20000),
    "endpoint.preroll_ms": (0, 5000), "endpoint.pad_ms": (0, 5000),
    "endpoint.max_utt_s": (0.5, 120), "endpoint.min_utt_ms": (0, 5000),
    "wake.threshold": _P01, "wake.media_bonus": _P01, "wake.patience": (1, 20),
    "speaker.soft_thr": _P01,
    "asr.beam": (1, 20), "asr.workers": (1, 8),
    "filters.hall_drop": _P01, "filters.cps_max": (1, 200), "filters.cps_min": (0, 100),
    "filters.lp_floor": (-20, 0), "filters.comp_max": (1.0, 20.0),
    "addressee.act": _P01, "addressee.ask": _P01, "addressee.followup_act": _P01,
    "addressee.media_bonus": _P01, "addressee.game_bonus": _P01,
    "followup.base_s": (0.5, 120), "followup.min_s": (0.5, 120), "followup.max_s": (0.5, 300),
    "barge.window_ms": (100, 10000), "barge.vad_on": _P01, "barge.grace_ms": (0, 5000),
    "context.poll_s": (0.1, 60), "context.call_enter_s": (0, 120), "context.call_exit_s": (0, 600),
    "timeouts.boot_s": (1, 1800), "timeouts.speech_s": (1, 300), "timeouts.followup_s": (0.5, 300),
    "timeouts.ptt_s": (1, 600), "timeouts.recover_s": (0.5, 300), "timeouts.suspend_s": (1, 86400),
    "timeouts.queued_s": (0.1, 300), "timeouts.decode_min_s": (0.1, 300),
    "timeouts.decode_mult": (0.5, 50), "timeouts.deciding_s": (0.1, 60),
    "timeouts.dispatch_s": (0.1, 60), "timeouts.queue_depth": (1, 50),
    "log.max_mb": (1, 10000), "log.ring": (10, 100000),
    "test.seed": (0, 2 ** 63),
}

# Keys that may change under a running pipeline: thresholds and windows only.
SAFE_LIVE = frozenset({
    "vad.on", "vad.off", "vad.min_speech_ms", "vad.floor_ratio", "vad.floor_min",
    "endpoint.silence_ms", "endpoint.silence_max_ms", "endpoint.preroll_ms",
    "endpoint.pad_ms", "endpoint.min_utt_ms",
    "wake.threshold", "wake.media_bonus", "wake.patience",
    "speaker.soft_thr", "speaker.required",
    "filters.hall_drop", "filters.cps_max", "filters.cps_min", "filters.lp_floor",
    "filters.comp_max",
    "addressee.act", "addressee.ask", "addressee.followup_act",
    "addressee.media_bonus", "addressee.game_bonus",
    "followup.base_s", "followup.min_s", "followup.max_s",
    "barge.window_ms", "barge.vad_on", "barge.grace_ms",
    "timeouts.followup_s",
})

# legacy env var -> dotted key (applied before NIMBUS_<SECTION>_<KEY>)
LEGACY_ENV: dict[str, str] = {
    "NIMBUS_MIC": "audio.source",
    "NIMBUS_LANGS": "asr.langs",
    "NIMBUS_WHISPER": "asr.model",
}

# Built-in profiles: ordered ops (dotted key, "set"|"add", value).
PROFILES: dict[str, list[tuple[str, str, Any]]] = {
    # quiet room, nobody else talking: be a little more eager
    "quiet": [
        ("vad.on", "set", 0.45),
        ("wake.threshold", "add", -0.05),
        ("wake.media_bonus", "set", 0.0),
        ("addressee.media_bonus", "set", 0.0),
        ("addressee.act", "add", -0.05),
    ],
    # TV / YouTube / music playing in the room: be strict
    "tv": [
        ("vad.on", "set", 0.6),
        ("wake.threshold", "add", 0.1),
        ("addressee.act", "set", 0.75),
        ("speaker.enabled", "set", True),
        ("speaker.soft_thr", "add", 0.05),
        ("speaker.required", "set", True),
    ],
    # headset: no speaker leakage into the mic, so no echo canceller and no media penalty
    "headset": [
        ("aec.mode", "set", "off"),
        ("wake.media_bonus", "set", 0.0),
        ("addressee.media_bonus", "set", 0.0),
    ],
}

_SECTIONS = tuple(Config().to_dict().keys())
_DEFAULTS: dict[str, Any] = {}
for _s, _body in Config().to_dict().items():
    for _k, _v in _body.items():
        _DEFAULTS[f"{_s}.{_k}"] = _v


def default_path() -> Path:
    return Dirs.default("win" if os.name == "nt" else "linux").config / "listening.toml"


# --------------------------------------------------------------------------
# TOML reading (tomllib -> tomli -> tiny parser)
# --------------------------------------------------------------------------
def parse_toml(text: str) -> dict:
    """Parse TOML text. Raises ValueError on a syntax error."""
    try:
        import tomllib as _t  # py311+
    except ImportError:
        try:
            import tomli as _t  # type: ignore
        except ImportError:
            return _mini_toml(text)
    try:
        return _t.loads(text)
    except Exception as e:  # TOMLDecodeError subclasses ValueError, but be safe
        raise ValueError(str(e)) from e


def _strip_comment(line: str) -> str:
    out, q, esc = [], "", False
    for ch in line:
        if q:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\" and q == '"':
                esc = True
            elif ch == q:
                q = ""
        elif ch in "\"'":
            q = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


def _split_items(s: str) -> list[str]:
    items, cur, q, depth = [], [], "", 0
    for ch in s:
        if q:
            cur.append(ch)
            if ch == q:
                q = ""
        elif ch in "\"'":
            q = ch
            cur.append(ch)
        elif ch == "[":
            depth += 1
            cur.append(ch)
        elif ch == "]":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        items.append(tail)
    return items


def _mini_value(s: str):
    s = s.strip()
    if not s:
        raise ValueError("empty value")
    if s[0] == '"' and s[-1] == '"' and len(s) >= 2:
        import json
        return json.loads(s)
    if s[0] == "'" and s[-1] == "'" and len(s) >= 2:
        return s[1:-1]
    if s[0] == "[" and s[-1] == "]":
        return [_mini_value(x) for x in _split_items(s[1:-1])]
    if s == "true":
        return True
    if s == "false":
        return False
    t = s.replace("_", "")
    try:
        return int(t, 0) if t.lstrip("+-")[:2].lower() in ("0x", "0o", "0b") else int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        raise ValueError(f"bad value: {s}")


def _mini_toml(text: str) -> dict:
    """Subset of TOML: [a.b] tables, key = string/number/bool/single-line array."""
    root: dict = {}
    cur = root
    for n, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw)
        if not line:
            continue
        if line.startswith("[") and line.endswith("]") and not line.startswith("[["):
            cur = root
            for part in line[1:-1].split("."):
                part = part.strip().strip('"')
                if not part:
                    raise ValueError(f"line {n}: bad table header")
                cur = cur.setdefault(part, {})
                if not isinstance(cur, dict):
                    raise ValueError(f"line {n}: table clashes with a value")
            continue
        if "=" not in line:
            raise ValueError(f"line {n}: expected key = value")
        k, v = line.split("=", 1)
        k = k.strip().strip('"')
        if not k:
            raise ValueError(f"line {n}: empty key")
        try:
            cur[k] = _mini_value(v)
        except ValueError as e:
            raise ValueError(f"line {n}: {e}")
    return root


# --------------------------------------------------------------------------
# Coercion and per-key validation
# --------------------------------------------------------------------------
_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


def _coerce(path: str, raw: Any) -> Any:
    """Convert raw (TOML value or env string) to the type of the default. ValueError if bad."""
    d = _DEFAULTS[path]
    if isinstance(d, bool):
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.strip().lower() in _TRUE + _FALSE:
            return raw.strip().lower() in _TRUE
        if isinstance(raw, int) and raw in (0, 1):
            return bool(raw)
        raise ValueError("expected true/false")
    if isinstance(d, (tuple, list)):
        if isinstance(raw, str):
            raw = [x.strip() for x in raw.split(",") if x.strip()]
        if not isinstance(raw, (list, tuple)):
            raise ValueError("expected a list of strings")
        if not all(isinstance(x, str) and x.strip() for x in raw):
            raise ValueError("expected a list of non-empty strings")
        if d and not raw:
            raise ValueError("must not be empty")
        return [x.strip() for x in raw]
    if isinstance(d, str):
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("expected a non-empty string")
        return raw.strip()
    if d is None or isinstance(d, float):
        if d is None and (raw is None or (isinstance(raw, str) and raw.strip().lower() in ("", "none", "null"))):
            return None
        if isinstance(raw, bool):
            raise ValueError("expected a number")
        try:
            v = float(raw.strip() if isinstance(raw, str) else raw)
        except (TypeError, ValueError):
            raise ValueError("expected a number")
        if not math.isfinite(v):
            raise ValueError("must be finite")
        return v
    if isinstance(d, int):
        if isinstance(raw, bool):
            raise ValueError("expected an integer")
        try:
            if isinstance(raw, str):
                v = float(raw.strip())
            else:
                v = float(raw)
        except (TypeError, ValueError):
            raise ValueError("expected an integer")
        if not math.isfinite(v) or v != int(v):
            raise ValueError("expected an integer")
        return int(v)
    raise ValueError("unsupported key type")


def _check_range(path: str, v: Any) -> None:
    r = RANGES.get(path)
    if r is None or v is None or isinstance(v, (bool, str, list)):
        return
    lo, hi = r
    if not (lo <= v <= hi):
        raise ValueError(f"must be between {lo:g} and {hi:g}, got {v:g}")


def _flatten(d: Mapping, where: str, unknown: list, warns: list) -> dict:
    """{section: {key: val}} -> {"section.key": val}; unknowns reported, not kept."""
    out: dict[str, Any] = {}
    for sec, body in d.items():
        if sec not in _SECTIONS:
            unknown.append(sec)
            warns.append(f"{where}: unknown section [{sec}] ignored")
            continue
        if not isinstance(body, Mapping):
            unknown.append(sec)
            warns.append(f"{where}: {sec} must be a table, ignored")
            continue
        for k, v in body.items():
            p = f"{sec}.{k}"
            if p not in _DEFAULTS:
                unknown.append(p)
                warns.append(f"{where}: unknown key {p} ignored")
            else:
                out[p] = v
    return out


def _with(plain: dict, items: Mapping[str, Any]) -> dict:
    new = {s: dict(b) for s, b in plain.items()}
    for p, v in items.items():
        s, k = p.split(".", 1)
        new[s][k] = v
    return new


def _apply_layer(plain: dict, items: Mapping[str, Any], where: str, warns: list,
                 ops: Optional[Mapping[str, str]] = None) -> dict:
    """Merge items into plain key by key. Each key must coerce, be in range and not
    introduce a new cross-field problem; otherwise it is dropped with a warning.
    Keys rejected only for a cross-field clash are retried once the rest are in."""
    base_problems = set(config_problems(Config.from_dict(plain)))
    pending: list[tuple[str, Any]] = []
    for p, raw in items.items():
        try:
            if ops and ops.get(p) == "add":
                cur = plain[p.split(".")[0]][p.split(".")[1]]
                raw = _coerce(p, cur + raw)
                if RANGES.get(p) == _P01:
                    raw = min(1.0, max(0.0, raw))
            v = _coerce(p, raw)
            _check_range(p, v)
        except ValueError as e:
            warns.append(f"{where}: {p}={raw!r} dropped ({e})")
            continue
        pending.append((p, v))
    while pending:
        progress, left, last_err = False, [], {}
        for p, v in pending:
            trial = _with(plain, {p: v})
            new = set(config_problems(Config.from_dict(trial))) - base_problems
            if new:
                left.append((p, v))
                last_err[p] = "; ".join(sorted(new))
            else:
                plain, progress = trial, True
        if not progress:
            for p, v in left:
                warns.append(f"{where}: {p}={v!r} dropped ({last_err[p]})")
            break
        pending = left
    return plain


# --------------------------------------------------------------------------
# Env
# --------------------------------------------------------------------------
def _env_items(env: Mapping[str, str], warns: list) -> tuple[dict, dict]:
    legacy: dict[str, Any] = {}
    for var, path in LEGACY_ENV.items():
        val = env.get(var)
        if val is not None and val.strip():
            legacy[path] = val
    new: dict[str, Any] = {}
    for var, val in env.items():
        if not var.startswith("NIMBUS_") or var in LEGACY_ENV:
            continue
        rest = var[len("NIMBUS_"):].lower()
        for sec in _SECTIONS:
            if rest.startswith(sec + "_"):
                p = f"{sec}.{rest[len(sec) + 1:]}"
                if p in _DEFAULTS:
                    new[p] = val
                break  # other NIMBUS_* vars (NIMBUS_VENV ...) are not ours: ignore silently
    return legacy, new


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
def _profile_ops(name: str, user_profiles: Mapping, unknown: list, warns: list):
    # the requested name is lower-cased by load(); match user tables the same way
    user_profiles = {str(k).strip().lower(): v for k, v in user_profiles.items()}
    if name in user_profiles:
        body = user_profiles[name]
        if isinstance(body, Mapping):
            items = _flatten(body, f"profile {name}", unknown, warns)
            return [(p, "set", v) for p, v in items.items()]
    if name in PROFILES:
        return PROFILES[name]
    warns.append(f"profile {name!r} unknown (have: {', '.join(sorted(set(PROFILES) | set(user_profiles)))})")
    return None


def load(path=None, env: Optional[Mapping[str, str]] = None, profile: Optional[str] = None) -> Config:
    """Build a Config. Never raises on bad user values (see module docstring)."""
    env = os.environ if env is None else env
    plain = Config().to_dict()
    lw: dict[str, list] = {"file": [], "env": [], "profile": []}
    unknown: list[str] = []
    user_profiles: dict = {}
    file_profile = ""
    source = ""
    user_keys: set[str] = set()      # dotted keys the user set in the file or the environment

    # 1. file
    explicit = path is not None
    p = Path(path).expanduser() if explicit else default_path()
    try:
        exists = p.is_file()
    except OSError:
        exists = False
    if exists:
        try:
            if p.stat().st_size > MAX_FILE_BYTES:
                raise ValueError(f"larger than {MAX_FILE_BYTES // 1024} KiB")
            data = parse_toml(p.read_text(encoding="utf-8"))
            source = str(p)
        except (OSError, ValueError, UnicodeDecodeError) as e:
            lw["file"].append(f"file {p}: unreadable, using defaults ({e})")
            data = {}
        up = data.pop("profiles", {})
        user_profiles = up if isinstance(up, Mapping) else {}
        fp = data.pop("profile", "")
        file_profile = fp if isinstance(fp, str) else ""
        items = _flatten(data, "file", unknown, lw["file"])
        plain = _apply_layer(plain, items, "file", lw["file"])
        user_keys |= set(items)
    elif explicit:
        lw["file"].append(f"file {p}: not found, using defaults")

    # 2. env: legacy names first, then NIMBUS_<SECTION>_<KEY>
    legacy, new = _env_items(env, lw["env"])
    plain = _apply_layer(plain, legacy, "env", lw["env"])
    plain = _apply_layer(plain, new, "env", lw["env"])
    user_keys |= set(legacy) | set(new)

    # 3. profile
    pname = profile or env.get("NIMBUS_PROFILE") or file_profile or ""
    pname = pname.strip().lower() if isinstance(pname, str) else ""
    if pname:
        ops = _profile_ops(pname, user_profiles, unknown, lw["profile"])
        if ops is None:
            ops, pname = [], ""
        # a profile may touch the same key twice; apply in order, one op per layer
        for key, how, val in ops:
            plain = _apply_layer(plain, {key: val}, f"profile {pname}", lw["profile"],
                                 {key: how})

    cfg = Config.from_dict(plain)
    cfg._warnings = lw["file"] + lw["env"] + lw["profile"]
    cfg._layer_warnings = lw
    cfg._unknown = unknown
    cfg._profile = pname
    cfg._source = source
    cfg._explicit = frozenset(user_keys)
    return cfg


def validate(cfg: Config) -> list[str]:
    """Human-readable problems: ranges, cross-field rules, unknown keys seen at load."""
    errs: list[str] = []
    d = cfg.to_dict()
    for p, dflt in _DEFAULTS.items():
        s, k = p.split(".", 1)
        v = d[s][k]
        try:
            v2 = _coerce(p, list(v) if isinstance(v, tuple) else v)
            _check_range(p, v2)
        except ValueError as e:
            errs.append(f"{p}: {e}")
    errs += config_problems(cfg)
    for u in getattr(cfg, "_unknown", []):
        errs.append(f"unknown key: {u}")
    return errs


def _toml_val(v: Any) -> str:
    import json
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, float):
        r = repr(v)
        return r if any(c in r for c in ".en") else r + ".0"
    return str(v)


def dump(cfg: Config) -> str:
    """TOML text for `nimbus why config`. dump -> load round-trips (None values are
    written as comments, which load back as the default None)."""
    out: list[str] = []
    for sec, body in cfg.to_dict().items():
        out.append(f"[{sec}]")
        for k, v in body.items():
            if v is None:
                out.append(f"# {k} = unset")
            else:
                out.append(f"{k} = {_toml_val(v)}")
        out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------
# Hot reload
# --------------------------------------------------------------------------
class Watcher:
    """Polls a config file's mtime. Use poll_once() in tests; start()/stop() in production."""

    def __init__(self, path, cb: Callable[[Config], None], interval_s: float = 5.0,
                 env: Optional[Mapping[str, str]] = None, profile: Optional[str] = None,
                 initial: Optional[Config] = None):
        self.path = Path(path).expanduser()
        self.cb, self.interval_s, self.env, self.profile = cb, interval_s, env, profile
        self.current = initial if initial is not None else load(self.path, env, profile)
        self.rejected = 0
        self.applied = 0
        self.last_error = ""
        self._stamp = self._stat()
        self._lock = threading.Lock()
        self._tick = TickThread(self.poll_once, interval_s, "nimbus-config-watch")

    def _stat(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def poll_once(self) -> bool:
        """Check the file once. True if cb was called with a new config."""
        with self._lock:
            stamp = self._stat()
            if stamp == self._stamp or stamp is None:
                return False
            self._stamp = stamp
            new = load(self.path, self.env, self.profile)
            fw = new._layer_warnings["file"]
            errs = validate(new)
            if fw or errs:
                self.rejected += 1
                self.last_error = "; ".join(fw + errs)
                return False
            self.last_error = ""
            cur = self.current.to_dict()
            nxt = new.to_dict()
            live: dict[str, Any] = {}
            restart: list[str] = []
            for p in _DEFAULTS:
                s, k = p.split(".", 1)
                if cur[s][k] != nxt[s][k]:
                    if p in SAFE_LIVE:
                        live[p] = nxt[s][k]
                    else:
                        restart.append(p)
            if not live and not restart:
                return False
            merged = self.current.overlay(_with({s: {} for s in _SECTIONS}, live))
            merged._warnings, merged._unknown = [], []
            merged._layer_warnings = {"file": [], "env": [], "profile": []}
            merged._profile = new._profile
            merged._source = new._source
            merged._explicit = getattr(new, "_explicit", frozenset())
            merged._restart_required = restart
            self.current = merged
            self.applied += 1
        try:
            self.cb(merged)
        except Exception as e:
            self.last_error = f"callback raised: {e!r}"
        return True

    def start(self) -> "Watcher":
        self._tick.start()
        return self

    def stop(self) -> None:
        self._tick.stop()


def watch(path, cb: Callable[[Config], None], interval_s: float = 5.0, *,
          env: Optional[Mapping[str, str]] = None, profile: Optional[str] = None,
          initial: Optional[Config] = None, start: bool = True) -> Watcher:
    """Poll `path` every interval_s (default 5 s, mtime+size, no inotify). On change the
    file is loaded and, only if it validates cleanly, cb(new_cfg) is called. new_cfg has
    safe-live keys (thresholds, windows) updated; other changed keys are NOT applied and
    are listed in new_cfg._restart_required. Returns the Watcher; call .stop()."""
    w = Watcher(path, cb, interval_s, env, profile, initial)
    if start:
        w.start()
    return w
