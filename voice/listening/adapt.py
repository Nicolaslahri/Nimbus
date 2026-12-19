"""On-device learning for the listening pipeline: conservative and reversible.

What it learns (all from Nimbus's own event log and the user's corrections):

1. Hallucination bag: whole utterances that were IGNOREd with hall.p > 0.5 at
   low avg_logprob, seen >= 3 times and never contradicted, go to
   halluc_user.json (max 200 entries, expire after 60 days unused).
2. Threshold calibration: Platt scaling on the logged p fitted from feedback
   labels (wrong_ignore / wrong_accept / "ACT then stop within 3 s"). Needs
   >= 30 labeled points, nudges addressee.act / ask within +/-0.08 of the
   defaults, never more than 0.08 away from the value a week ago.
3. Weight tuning: L2 logistic regression (warm start from the current weights,
   200 iterations, capped step) on logged features. Needs >= 100 labeled
   points and must beat the current model on a held-out 20% by > 2% log-loss.
4. Noise profile: per hour-of-day media / noise statistics. Advisory only.
5. Voice corrections over the bus ("that wasn't for you", "you should have
   heard that", en / hi) become `feedback` events on the last ACT / IGNORE.

Output is the overlay ~/.config/nimbus/listening.adapt.toml (config.py loads
it last) plus halluc_user.json. Hard rules and barge words are never touched.
Every change is appended to adapt_history.jsonl; reset_adapt() restores defaults.

Everything here is stdlib only. No function raises on bad files or bad data;
problems are reported in AdaptReport.errors. Background work is gated on idle,
checks `abort` between steps, and never runs during SPEECH / DECODE.
"""
from __future__ import annotations

import collections
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from .core import (AddrCfg, Config, Dirs, FEATURE_KEYS, StageBase, TickThread, register)

import unicodedata

log = logging.getLogger("nimbus.listening.adapt")

ADAPT_TOML = "listening.adapt.toml"     # in Dirs.config, loaded by config.py last
BAG_FILE = "halluc_user.json"           # in Dirs.config
LEARNED_COMPAT = "halluc_learned.json"  # in Dirs.data, what HallucinationFilter reads
STATE_FILE = "adapt_state.json"         # in Dirs.data
HISTORY_FILE = "adapt_history.jsonl"    # in Dirs.data
FEEDBACK_FILE = "adapt_feedback.jsonl"  # in Dirs.data (voice / UI feedback, survives log rotation)

WEEK_S = 7 * 86400.0
DAY_S = 86400.0

__all__ = [
    "ADAPT_TOML", "BAG_FILE", "LEARNED_COMPAT", "STATE_FILE", "HISTORY_FILE", "FEEDBACK_FILE",
    "AdaptParams", "AdaptReport", "Sample", "Adapter", "adapt_offline", "reset_adapt",
    "classify_correction", "is_stop_text", "build_samples", "fit_platt", "platt", "platt_inverse",
    "fit_weights", "load_overlay_dict", "status", "suggest_profile", "main",
]


# ---------------------------------------------------------------------------
# Parameters / report
# ---------------------------------------------------------------------------
@dataclass
class AdaptParams:
    # hallucination bag
    bag_min_count: int = 3
    bag_hall_p: float = 0.5
    bag_lp_max: float = -0.5          # mean avg_logprob must be at or below this
    bag_max_entries: int = 200
    bag_expire_days: float = 60.0
    bag_max_words: int = 20
    # calibration
    calib_min_labeled: int = 30
    calib_max_drift: float = 0.08     # from defaults, and from the value a week ago
    calib_min_change: float = 0.005
    calib_l2: float = 0.5
    cancel_window_s: float = 3.0
    ask_gap: float = 0.10
    # weights
    weights_min_labeled: int = 100
    weights_iters: int = 200
    weights_l2: float = 0.02
    weights_lr: float = 0.5
    weights_max_step: float = 0.3     # per weight, per run
    weights_gain: float = 0.02        # required relative held-out log-loss gain
    weights_holdout_mod: int = 5      # 1 in 5 -> 20% held out
    weights_min_holdout: int = 10
    # implicit labels (uncontradicted decisions), low weight
    implicit_act_w: float = 0.3
    implicit_ignore_w: float = 0.05
    implicit_ignore_min_p: float = 0.15
    implicit_cap: int = 500
    # noise profile
    noise_min_n: int = 20
    noise_media_tv: float = 0.35
    # live
    correction_window_s: float = 60.0
    idle_s: float = 600.0


@dataclass
class AdaptReport:
    new_records: int = 0
    bag_added: list = field(default_factory=list)
    bag_removed: list = field(default_factory=list)
    thresholds: dict = field(default_factory=dict)      # key -> (old, new)
    weights_applied: bool = False
    weights_status: str = "skipped"
    calib_status: str = "skipped"
    labeled: int = 0
    notes: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    aborted: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.bag_added or self.bag_removed or self.thresholds or self.weights_applied)


@dataclass
class Sample:
    utt_id: int
    ts: float
    p: float
    feats: dict
    y: int                  # 1 = should have acted, 0 = should have ignored
    w: float                # sample weight
    explicit: bool          # user label (feedback or cancel), not implicit
    kind: str


class _Abort(Exception):
    pass


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _n(text: str) -> str:
    """Comparison form of a transcript."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text).lower()
    return " ".join(re.sub(r"[^\w\s]|_", " ", t).split())


def _clip(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-min(z, 60.0)))
    e = math.exp(max(z, -60.0))
    return e / (1.0 + e)


def _logit(p: float) -> float:
    p = _clip(p, 1e-4, 1 - 1e-4)
    return math.log(p / (1 - p))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:                   # noqa: BLE001
        return default


def hour_of(ts: float) -> int:
    try:
        return time.localtime(ts).tm_hour
    except Exception:                   # noqa: BLE001
        return 0


# ---------------------------------------------------------------------------
# Voice corrections and cancel words (en / hi, regex only: no cross-module imports)
# ---------------------------------------------------------------------------
_APOS = str.maketrans({"’": "'", "‘": "'", "`": "'"})

_WRONG_ACCEPT = [re.compile(p, re.I) for p in (
    r"\b(that|it|this)\s+(was\s*n'?t|wasnt|was\s+not|is\s*n'?t|isnt|is\s+not)\s+(for|meant\s+for|to)\s+you\b",
    r"\bnot\s+for\s+you\b",
    r"\bi\s*(was\s*n'?t|wasnt|was\s+not|am\s+not|'?m\s+not|am\s*n'?t)\s+(talking|speaking)\s+to\s+you\b",
    r"^\s*(no[, ]+)?not\s+you\s*[.!]*\s*$",
    r"\b(tumse|tujhse|aapse|tumhe)\s+(nahi|nahin|nai|na)\s+(kaha|bola|keh|bol|baat)\b",
    r"\bye\s+(tumhare|tere|aapke|tumhaare)\s+liye\s+(nahi|nahin)\s+tha\b",
    r"\b(main|mai|mein|me)\s+tumse\s+baat\s+nahi\s+kar\s+(raha|rahi)\b",
    r"तुमसे\s+नहीं\s+(कहा|बोला|बात)",
    r"तुम्हारे\s+लिए\s+नहीं\s+था",
)]
_WRONG_IGNORE = [re.compile(p, re.I) for p in (
    r"\byou\s+should\s*(have|'ve|ve|\s+have)\s+(heard|answered|responded|replied)\b",
    r"\byou\s+(missed|did\s*n'?t\s+hear|didnt\s+hear|did\s+not\s+hear)\s+(that|me|it)\b",
    r"\bwhy\s+(did\s*n'?t|didnt|did\s+not)\s+you\s+(answer|respond|reply|hear)\b",
    r"\bi\s+was\s+(talking|speaking)\s+to\s+you\b",
    r"\b(tumhe|tujhe|aapko)\s+(sunna|sunana)\s+chahiye\s+(tha|thi)\b",
    r"\b(maine|mene)\s+(tumse|tujhse)\s+(kaha|bola)\s+(tha|thi)\b",
    r"\b(main|mai|mein|me)\s+tumse\s+baat\s+kar\s+(raha|rahi)\s+(tha|thi)\b",
    r"तुम्हें\s+सुनना\s+चाहिए\s+था",
    r"मैं\s+तुमसे\s+बात\s+कर\s+(रहा|रही)\s+था",
    r"तुमने\s+सुना\s+नहीं",
)]
_STOP = re.compile(
    r"^\s*(?:(?:hey\s+)?nimbus[, ]+)?(?:stop|cancel|abort|never\s*mind|wait|hold\s+on|quiet|enough|"
    r"ruko|rukiye|ruk\s+ja|ruk|band\s+karo|bas|रुको|रुकिए|रुक|बंद\s+करो|बस)"
    r"(?:\s+(?:it|that|please|now|stop|ruko|karo))?\s*[.!?]*\s*$", re.I)


# Short words that are real commands or answers to a question: never learned as hallucinations.
_PROTECTED = frozenset(_n(w) for w in (
    "yes", "no", "ok", "okay", "yeah", "yep", "nope", "sure", "stop", "pause", "play", "resume",
    "next", "previous", "back", "mute", "unmute", "louder", "quieter", "cancel", "wait", "go",
    "haan", "ha", "nahi", "nahin", "theek hai", "thik hai", "ruko", "bas", "chalo", "roko",
    "band karo", "shuru karo", "hello", "hi", "hey", "thanks", "thank you",
    "हाँ", "हां", "नहीं", "ठीक है", "रुको", "बस", "चलो"))


def classify_correction(text: str) -> Optional[str]:
    """'wrong_accept' | 'wrong_ignore' | None for a spoken correction."""
    if not text:
        return None
    t = " ".join(text.translate(_APOS).split())
    if any(r.search(t) for r in _WRONG_ACCEPT):
        return "wrong_accept"
    if any(r.search(t) for r in _WRONG_IGNORE):
        return "wrong_ignore"
    return None


def is_stop_text(text: str) -> bool:
    return bool(text) and bool(_STOP.match(" ".join(text.translate(_APOS).split())))


# ---------------------------------------------------------------------------
# Log reading
# ---------------------------------------------------------------------------
def _iter_jsonl(path: Path, abort: Optional[Callable[[], bool]] = None) -> Iterable[dict]:
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for i, line in enumerate(fh):
            if abort is not None and i % 2000 == 0 and abort():
                raise _Abort()
            line = line.strip()
            if not line or line[0] != "{":
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def _verdict(rec: dict) -> str:
    v = rec.get("verdict", "")
    return str(getattr(v, "value", v)).lower()


def _ts(rec: dict) -> float:
    for k in ("ts", "t"):
        try:
            return float(rec[k])
        except (KeyError, TypeError, ValueError):
            continue
    return 0.0


def _sane(rec: dict) -> bool:
    """Normalise a record in place; False for junk. One poisoned line (utt_id "x", p "high")
    must never make every future run fail before the watermark can advance."""
    try:
        rec["utt_id"] = int(rec["utt_id"])
        if "p" in rec:
            p = float(rec["p"])
            rec["p"] = p if math.isfinite(p) else 0.0
        for k in ("ts", "t"):
            if k in rec and not math.isfinite(float(rec[k])):
                return False
        if not isinstance(rec.get("feats", {}) or {}, dict):
            rec["feats"] = {}
        if not isinstance(rec.get("reasons", ()) or (), (list, tuple)):
            rec["reasons"] = []
        return True
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def read_records(paths: Iterable[Path], abort=None) -> tuple[list, list]:
    """(decisions, feedbacks), each sorted by ts. Tolerates junk lines."""
    decisions, feedbacks = [], []
    for p in paths:
        for rec in _iter_jsonl(Path(p), abort):
            if "verdict" in rec and "utt_id" in rec:
                if _sane(rec):
                    decisions.append(rec)
            elif rec.get("label") in ("wrong_ignore", "wrong_accept") and "utt_id" in rec:
                if _sane(rec):
                    feedbacks.append(rec)
            elif isinstance(rec.get("decision"), dict) and "verdict" in rec["decision"]:
                d = dict(rec["decision"])
                d.setdefault("ts", _ts(rec))
                if _sane(d):
                    decisions.append(d)
    decisions.sort(key=_ts)
    feedbacks.sort(key=_ts)
    return decisions, feedbacks


def _log_paths(dirs: Dirs, cfg: Optional[Config], extra: Optional[Iterable]) -> list[Path]:
    if extra is not None:
        return [Path(p) for p in extra]
    out: list[Path] = []
    cfg = cfg or Config()
    base = Path(os.path.expanduser(cfg.log.path))
    for cand in (base.with_name(base.name + ".1"), base):
        if cand.exists():
            out.append(cand)
    fb = Path(dirs.data) / FEEDBACK_FILE
    if fb.exists():
        out.append(fb)
    return out


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------
_HARD = frozenset({
    "hallucination", "hint_echo", "tts_echo", "play_corr", "call_mode", "empty", "too_short",
    "stale", "queue_drop", "decode_timeout", "forced_idle", "barge_word", "ptt", "user_corrected",
})


def _codes(rec: dict) -> set:
    out = set()
    for r in rec.get("reasons", ()) or ():
        out.add(r.get("code") if isinstance(r, dict) else str(r))
    return out


def _find_decision(index: dict, utt_id: int, ts: float) -> Optional[dict]:
    lst = index.get(utt_id)
    if not lst:
        return None
    best = None
    for d in lst:
        if _ts(d) <= ts + 1e-6:
            best = d
    return best or lst[-1]


def _index(decisions: list) -> dict:
    idx: dict = collections.defaultdict(list)
    for d in decisions:
        try:
            idx[int(d["utt_id"])].append(d)
        except (KeyError, TypeError, ValueError):
            continue
    return idx


def build_samples(decisions: list, feedbacks: list, params: Optional[AdaptParams] = None,
                  since: float = 0.0) -> list[Sample]:
    """Turn logs into labeled samples. Explicit labels: feedback + ACT-then-stop.
    Implicit (low weight): ACTs nobody contradicted, near-miss IGNOREs nobody contradicted."""
    prm = params or AdaptParams()
    idx = _index(decisions)
    labelled: dict[int, Sample] = {}
    seen_fb = set()

    def mk(d: dict, y: int, w: float, explicit: bool, kind: str) -> Sample:
        feats = {k: float(v) for k, v in (d.get("feats") or {}).items()
                 if isinstance(v, (int, float))}
        return Sample(int(d["utt_id"]), _ts(d), float(d.get("p", 0.0)), feats, y, w, explicit, kind)

    for fb in feedbacks:
        if _ts(fb) <= since:
            continue
        try:
            uid = int(fb["utt_id"])
        except (KeyError, TypeError, ValueError):
            continue
        key = (uid, fb["label"], round(_ts(fb)))
        if key in seen_fb:
            continue
        seen_fb.add(key)
        d = _find_decision(idx, uid, _ts(fb))
        if d is None or _ts(d) <= since:
            continue
        y = 1 if fb["label"] == "wrong_ignore" else 0
        labelled[id(d)] = mk(d, y, 1.0, True, fb["label"])

    # ACT followed within N s by a stop / cancel -> probable false accept
    for i, d in enumerate(decisions):
        if _verdict(d) != "act" or _ts(d) <= since or id(d) in labelled:
            continue
        df = d.get("feats") or {}
        try:
            if float(df.get("wake.hit", 0.0)) >= 0.5 or float(df.get("wake.text", 0.0)) >= 0.5:
                continue        # "Nimbus, play music" then "stop" is a real command, not a false accept
        except (TypeError, ValueError):
            pass
        t0 = _ts(d)
        for nxt in decisions[i + 1:i + 6]:
            if _ts(nxt) - t0 > prm.cancel_window_s:
                break
            if _ts(nxt) < t0:
                continue
            if _verdict(nxt) == "interrupt" or is_stop_text(str(nxt.get("text", ""))):
                if is_stop_text(str(d.get("text", ""))):
                    break               # the ACT itself was a stop command
                labelled[id(d)] = mk(d, 0, 1.0, True, "cancel")
                break

    # implicit labels
    acts = ign = 0
    for d in reversed(decisions):
        if id(d) in labelled or _ts(d) <= since:
            continue
        v = _verdict(d)
        text = str(d.get("text", ""))
        if classify_correction(text) or is_stop_text(text):
            continue
        codes = _codes(d)
        if v == "act" and acts < prm.implicit_cap:
            labelled[id(d)] = mk(d, 1, prm.implicit_act_w, False, "implicit_act")
            acts += 1
        elif (v == "ignore" and not (codes & _HARD) and ign < prm.implicit_cap
              and float(d.get("p", 0.0)) >= prm.implicit_ignore_min_p):
            labelled[id(d)] = mk(d, 0, prm.implicit_ignore_w, False, "implicit_ignore")
            ign += 1
    return sorted(labelled.values(), key=lambda s: s.ts)


# ---------------------------------------------------------------------------
# Platt scaling
# ---------------------------------------------------------------------------
def platt(p: float, a: float, b: float) -> float:
    return _sigmoid(a * _logit(p) + b)


def platt_inverse(q: float, a: float, b: float) -> Optional[float]:
    """p such that platt(p) == q, or None when the fit is degenerate."""
    if a < 0.05:
        return None
    return _sigmoid((_logit(q) - b) / a)


def fit_platt(samples: list[Sample], l2: float = 0.5, iters: int = 60) -> tuple[float, float]:
    """Weighted logistic fit of y on logit(p), regularised toward the identity (a=1, b=0).
    Projected Newton; a is kept in [0.2, 5]."""
    xs = [_logit(s.p) for s in samples]
    a, b = 1.0, 0.0
    for _ in range(iters):
        ga = l2 * (a - 1.0)
        gb = l2 * b
        haa = hab = hbb = l2 + 1e-9
        hab = 0.0
        for x, s in zip(xs, samples):
            q = _sigmoid(a * x + b)
            r = s.w * (q - s.y)
            ga += r * x
            gb += r
            h = s.w * q * (1 - q)
            haa += h * x * x
            hab += h * x
            hbb += h
        det = haa * hbb - hab * hab
        if det < 1e-12:
            break
        da = (gb * hab - ga * hbb) / det
        db = (ga * hab - gb * haa) / det
        na = _clip(a + da, 0.2, 5.0)
        nb = _clip(b + db, -6.0, 6.0)
        if abs(na - a) < 1e-7 and abs(nb - b) < 1e-7:
            a, b = na, nb
            break
        a, b = na, nb
    return a, b


# ---------------------------------------------------------------------------
# Weight tuning
# ---------------------------------------------------------------------------
_SCALE = {"asr.avg_logprob": 1.0, "asr.compress": 2.0, "asr.cps": 20.0, "asr.dur": 5.0,
          "asr.nwords": 10.0, "conv.since_reply_s": 30.0, "spk.sim": 1.0}
_NO_TUNE = frozenset({"barge.word", "wake.text"})       # hard-rule inputs stay untouched
TUNABLE = tuple(k for k in FEATURE_KEYS if k not in _NO_TUNE)


def _x(feats: dict, keys: tuple) -> list:
    return [_clip(float(feats.get(k, 0.0)) / _SCALE.get(k, 1.0), -4.0, 4.0) for k in keys]


def _logloss(probs: list, samples: list[Sample]) -> float:
    tot = sw = 0.0
    for q, s in zip(probs, samples):
        q = _clip(q, 1e-4, 1 - 1e-4)
        tot -= s.w * (math.log(q) if s.y else math.log(1 - q))
        sw += s.w
    return tot / sw if sw else float("inf")


def holdout(s: Sample, mod: int) -> bool:
    h = hashlib.sha1(f"{s.utt_id}:{round(s.ts, 3)}".encode()).hexdigest()
    return int(h[:8], 16) % mod == 0


def fit_weights(train: list[Sample], w0: dict, params: AdaptParams,
                abort: Optional[Callable[[], bool]] = None) -> dict:
    """L2-regularised (toward w0) logistic regression, then step-capped. Returns raw-unit weights
    including 'bias'."""
    keys = tuple(k for k in TUNABLE)
    sc = [_SCALE.get(k, 1.0) for k in keys]
    ws = [float(w0.get(k, 0.0)) * s for k, s in zip(keys, sc)]
    ws0 = list(ws)
    bias = bias0 = float(w0.get("bias", 0.0))
    X = [_x(s.feats, keys) for s in train]
    sw = sum(s.w for s in train) or 1.0
    nk = len(keys)
    for it in range(params.weights_iters):
        if abort is not None and it % 20 == 0 and abort():
            raise _Abort()
        g = [0.0] * nk
        gb = 0.0
        for xi, s in zip(X, train):
            z = bias + sum(w * x for w, x in zip(ws, xi))
            r = s.w * (_sigmoid(z) - s.y)
            gb += r
            for j in range(nk):
                if xi[j]:
                    g[j] += r * xi[j]
        bias -= params.weights_lr * (gb / sw + params.weights_l2 * (bias - bias0))
        for j in range(nk):
            ws[j] -= params.weights_lr * (g[j] / sw + params.weights_l2 * (ws[j] - ws0[j]))
    out = {"bias": bias0 + _clip(bias - bias0, -params.weights_max_step, params.weights_max_step)}
    for k, s, wj, w0j in zip(keys, sc, ws, ws0):
        new_raw = wj / s
        old_raw = w0j / s
        out[k] = old_raw + _clip(new_raw - old_raw, -params.weights_max_step, params.weights_max_step)
    return out


def _predict(w: dict, feats: dict) -> float:
    z = float(w.get("bias", 0.0))
    for k in TUNABLE:
        wk = w.get(k)
        if wk:
            z += wk * _clip(float(feats.get(k, 0.0)), -1e3, 1e3)
    return _sigmoid(z)


# ---------------------------------------------------------------------------
# State / persistence
# ---------------------------------------------------------------------------
def _fresh_state() -> dict:
    return {"v": 1, "watermark": 0.0, "epoch": 0.0, "cands": {}, "vetoed": [],
            "thresholds": {}, "weights": {}, "calib_n": 0, "weights_n": 0, "noise": {}}


def _load_state(dirs: Dirs) -> dict:
    st = _fresh_state()
    d = _read_json(Path(dirs.data) / STATE_FILE, None)
    if isinstance(d, dict):
        for k in st:
            if k in d and type(d[k]) is type(st[k]):
                st[k] = d[k]
        if isinstance(d.get("watermark"), (int, float)):
            st["watermark"] = float(d["watermark"])
    return st


def _load_bag(dirs: Dirs) -> dict:
    d = _read_json(Path(dirs.config) / BAG_FILE, None)
    ent = d.get("entries") if isinstance(d, dict) else None
    out = {}
    if isinstance(ent, dict):
        for t, e in ent.items():
            if isinstance(t, str) and isinstance(e, dict):
                out[t] = {"count": int(e.get("count", 0)), "last_seen": float(e.get("last_seen", 0.0)),
                          "avg_logprob": float(e.get("avg_logprob", 0.0))}
    return out


def _append_history(dirs: Dirs, rec: dict) -> None:
    try:
        p = Path(dirs.data) / HISTORY_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    except OSError as e:
        log.warning("adapt history write failed: %s", e)
    log.info("adapt change: %s", rec)


def _history(dirs: Dirs) -> list:
    return list(_iter_jsonl(Path(dirs.data) / HISTORY_FILE))


def _value_a_week_ago(hist: list, key: str, now: float, default: float) -> float:
    val = default
    for h in hist:
        if h.get("kind") == "threshold" and h.get("key") == key and float(h.get("ts", 0)) <= now - WEEK_S:
            val = float(h["new"])
        if h.get("kind") == "reset" and float(h.get("ts", 0)) <= now - WEEK_S:
            val = default
    return val


def _toml_key(k: str) -> str:
    return k.replace(".", "_")


def _overlay_text(state: dict, bag_n: int, suggestions: list) -> str:
    lines = ["# Written by nimbus listening adapt. Undo with: nimbus listening reset-adapt",
             "# Hard rules and the stop words are never changed here."]
    for s in suggestions:
        lines.append(f"# advisory: {s}")
    th = state.get("thresholds") or {}
    if th:
        lines += ["", "[addressee]"]
        for k in ("act", "ask"):
            if k in th:
                lines.append(f"{k} = {round(float(th[k]), 4)}")
    w = state.get("weights") or {}
    if w:
        lines += ["", "[addressee.weights]"]
        for k in sorted(w):
            lines.append(f"{_toml_key(k)} = {round(float(w[k]), 5)}")
    return "\n".join(lines) + "\n"


def _write_overlay(dirs: Dirs, state: dict, suggestions: list) -> bool:
    """Write (or remove) the overlay. True when the file content changed."""
    path = Path(dirs.config) / ADAPT_TOML
    has = bool(state.get("thresholds") or state.get("weights"))
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if not has:
        if old is not None:
            path.unlink()
            return True
        return False
    text = _overlay_text(state, 0, suggestions)
    if old == text:
        return False
    _atomic_write(path, text)
    return True


def _write_bag(dirs: Dirs, entries: dict) -> None:
    phrases = sorted(entries)
    body = {"v": 1, "max_entries": 200, "entries": entries, "phrases": phrases}
    _atomic_write(Path(dirs.config) / BAG_FILE, json.dumps(body, indent=1, sort_keys=True))
    _atomic_write(Path(dirs.data) / LEARNED_COMPAT, json.dumps({"phrases": phrases}))


def load_overlay_dict(dirs: Dirs) -> dict:
    """The adapt overlay as a plain dict (for config.py or tests). {} when absent or broken."""
    p = Path(dirs.config) / ADAPT_TOML
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        import tomllib
        return tomllib.loads(text)
    except Exception:                   # noqa: BLE001
        return _mini_toml(text)


def _mini_toml(text: str) -> dict:
    """Reads only what _overlay_text writes: [a.b] tables of key = number lines."""
    out: dict = {}
    cur = out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = out
            for part in line[1:-1].split("."):
                cur = cur.setdefault(part.strip(), {})
        elif "=" in line:
            k, v = line.split("=", 1)
            try:
                cur[k.strip()] = float(v.strip())
            except ValueError:
                pass
    return out


# ---------------------------------------------------------------------------
# Noise profile (advisory)
# ---------------------------------------------------------------------------
def _update_noise(noise: dict, decisions: list) -> None:
    for d in decisions:
        f = d.get("feats") or {}
        h = str(hour_of(_ts(d)))
        e = noise.setdefault(h, {"n": 0, "media": 0.0, "noise_n": 0, "noise": 0.0, "ignored": 0})
        e["n"] += 1
        e["media"] += float(f.get("ctx.media", 0.0))
        if "noise.floor_db" in f:
            e["noise_n"] += 1
            e["noise"] += float(f["noise.floor_db"])
        if _verdict(d) == "ignore":
            e["ignored"] += 1


def suggest_profile(noise: dict, hour: int, params: Optional[AdaptParams] = None) -> Optional[str]:
    """'tv' or 'quiet' for an hour of day, None when there is too little data."""
    prm = params or AdaptParams()
    e = noise.get(str(hour))
    if not e or e["n"] < prm.noise_min_n:
        return None
    return "tv" if e["media"] / e["n"] >= prm.noise_media_tv else "quiet"


def _noise_suggestions(noise: dict, params: AdaptParams) -> list:
    tv = [h for h in range(24) if suggest_profile(noise, h, params) == "tv"]
    if not tv:
        return []
    runs, start, prev = [], tv[0], tv[0]
    for h in tv[1:]:
        if h != prev + 1:
            runs.append((start, prev))
            start = h
        prev = h
    runs.append((start, prev))
    return ["profile 'tv' looks right for hours " + ", ".join(
        f"{a:02d}-{b:02d}" if a != b else f"{a:02d}" for a, b in runs)]


# ---------------------------------------------------------------------------
# The offline run
# ---------------------------------------------------------------------------
def _current_weights(state: dict, supplied: Optional[dict]) -> dict:
    """Weights the addressee currently uses: supplied by the caller (siblings never import each
    other) plus whatever adapt already applied. Empty means unknown, so no tuning."""
    base: dict = dict(supplied) if supplied else {}
    base.update({k: float(v) for k, v in (state.get("weights") or {}).items()})
    return base


def adapt_offline(dirs: Dirs, *, cfg: Optional[Config] = None, log_paths: Optional[Iterable] = None,
                  now: Optional[float] = None, params: Optional[AdaptParams] = None,
                  current_weights: Optional[dict] = None,
                  abort: Optional[Callable[[], bool]] = None, dry_run: bool = False) -> AdaptReport:
    """Run every learner over the event log. Idempotent: with no new records it changes nothing.
    Never raises; failures land in report.errors."""
    prm = params or AdaptParams()
    rep = AdaptReport()
    now = time.time() if now is None else now
    try:
        _run(dirs, cfg, log_paths, now, prm, current_weights, abort, dry_run, rep)
    except _Abort:
        rep.aborted = True
        rep.notes.append("aborted: pipeline became busy")
    except Exception as e:              # noqa: BLE001
        rep.errors.append(f"{type(e).__name__}: {e}")
        log.exception("adapt run failed")
    return rep


def _run(dirs, cfg, log_paths, now, prm, supplied_w, abort, dry_run, rep: AdaptReport) -> None:
    def chk():
        if abort is not None and abort():
            raise _Abort()

    state = _load_state(dirs)
    paths = _log_paths(dirs, cfg, log_paths)
    decisions, feedbacks = read_records(paths, abort)
    chk()
    wm, epoch = state["watermark"], state["epoch"]
    floor = max(wm, epoch)
    new_dec = [d for d in decisions if _ts(d) > floor]
    new_fb = [f for f in feedbacks if _ts(f) > floor]
    rep.new_records = len(new_dec) + len(new_fb)
    idx = _index(decisions)
    entries = _load_bag(dirs)
    bag_before = {t: dict(e) for t, e in entries.items()}
    barge_words = {_n(w) for w in (cfg.barge.words if cfg else ()) if w}

    # --- 1. hallucination bag ------------------------------------------------
    cut = now - prm.bag_expire_days * DAY_S
    for t in [t for t, e in entries.items() if e["last_seen"] < cut]:
        del entries[t]
        rep.bag_removed.append(t)
        _hist(dirs, dry_run, {"ts": now, "kind": "bag_expire", "text": t})
    for t in [t for t, c in state["cands"].items() if c["last"] < cut]:
        del state["cands"][t]
    vetoed = set(state["vetoed"])
    for fb in new_fb:                                   # user said it was real speech: forget it
        if fb.get("label") != "wrong_ignore":
            continue
        d = _find_decision(idx, int(fb["utt_id"]), _ts(fb))
        t = _n(str(d.get("text", ""))) if d else ""
        if t:
            vetoed.add(t)
            state["cands"].pop(t, None)
            if entries.pop(t, None) is not None:
                rep.bag_removed.append(t)
                _hist(dirs, dry_run, {"ts": now, "kind": "bag_veto", "text": t})
    corrected = set()
    for fb in feedbacks:
        if fb.get("label") == "wrong_ignore":
            d = _find_decision(idx, int(fb["utt_id"]), _ts(fb))
            if d is not None:
                corrected.add(id(d))
    chk()
    for d in new_dec:
        f = d.get("feats") or {}
        if _verdict(d) != "ignore" or float(f.get("hall.p", 0.0)) <= prm.bag_hall_p or id(d) in corrected:
            continue
        text = str(d.get("text", ""))
        t = _n(text)
        if (not t or t in vetoed or t in _PROTECTED or "nimbus" in t or len(t.split()) > prm.bag_max_words
                or t in barge_words or float(f.get("wake.hit", 0.0)) > 0.5
                or classify_correction(text) or is_stop_text(text)):
            continue
        lp = f.get("asr.avg_logprob")
        ts = _ts(d)
        if t in entries:
            e = entries[t]
            e["count"] += 1
            e["last_seen"] = max(e["last_seen"], ts)
            continue
        c = state["cands"].setdefault(t, {"count": 0, "lp_sum": 0.0, "lp_n": 0, "last": ts})
        c["count"] += 1
        c["last"] = max(c["last"], ts)
        if isinstance(lp, (int, float)):
            c["lp_sum"] += float(lp)
            c["lp_n"] += 1
        if (c["count"] >= prm.bag_min_count and c["lp_n"] >= prm.bag_min_count
                and c["lp_sum"] / c["lp_n"] <= prm.bag_lp_max):
            entries[t] = {"count": c["count"], "last_seen": c["last"],
                          "avg_logprob": round(c["lp_sum"] / c["lp_n"], 4)}
            del state["cands"][t]
            rep.bag_added.append(t)
            _hist(dirs, dry_run, {"ts": now, "kind": "bag_add", "text": t, "count": c["count"]})
    while len(entries) > prm.bag_max_entries:
        victim = min(entries, key=lambda k: (entries[k]["count"], entries[k]["last_seen"]))
        del entries[victim]
        rep.bag_removed.append(victim)
        _hist(dirs, dry_run, {"ts": now, "kind": "bag_evict", "text": victim})
    state["vetoed"] = sorted(vetoed)[-500:]

    # --- 4. noise profile (new records only, so reruns do not double count) ----
    _update_noise(state["noise"], new_dec)

    # --- 2/3. calibration and weights -------------------------------------------
    chk()
    samples = build_samples(decisions, feedbacks, prm, since=epoch)
    explicit = [s for s in samples if s.explicit]
    rep.labeled = len(explicit)
    _calibrate(dirs, state, samples, explicit, now, prm, dry_run, rep, chk)
    _tune(dirs, state, samples, explicit, now, prm, supplied_w, dry_run, rep, abort)

    # --- persist ----------------------------------------------------------------
    state["watermark"] = max([wm] + [_ts(d) for d in decisions] + [_ts(f) for f in feedbacks])
    suggestions = _noise_suggestions(state["noise"], prm)
    if dry_run:
        return
    try:
        if entries != bag_before or not (Path(dirs.config) / BAG_FILE).exists() and entries:
            _write_bag(dirs, entries)
        _write_overlay(dirs, state, suggestions)
        _atomic_write(Path(dirs.data) / STATE_FILE, json.dumps(state, sort_keys=True))
    except OSError as e:
        rep.errors.append(f"write failed: {e}")


def _hist(dirs: Dirs, dry_run: bool, rec: dict) -> None:
    if dry_run:
        return
    _append_history(dirs, rec)


def _calibrate(dirs, state, samples, explicit, now, prm, dry_run, rep, chk) -> None:
    n = len(explicit)
    if n < prm.calib_min_labeled:
        rep.calib_status = f"need {prm.calib_min_labeled} labeled points, have {n}"
        return
    if n <= state["calib_n"]:
        rep.calib_status = "no new labeled data"
        return
    pos = sum(s.w for s in samples if s.y == 1)
    neg = sum(s.w for s in samples if s.y == 0)
    if pos < 3 or neg < 3:
        rep.calib_status = "one-sided labels"
        return
    chk()
    a, b = fit_platt(samples, prm.calib_l2)
    state["calib_n"] = n
    defaults = AddrCfg()
    hist = _history(dirs)
    cur = dict(state["thresholds"])
    new_vals: dict = {}
    for key in ("act", "ask"):
        dflt = getattr(defaults, key)
        target = platt_inverse(dflt, a, b)
        if target is None:
            continue
        v7 = _value_a_week_ago(hist, key, now, dflt)
        lo = max(dflt - prm.calib_max_drift, v7 - prm.calib_max_drift)
        # raising a threshold means missing commands, the costlier error: half the room upwards
        up = prm.calib_max_drift * 0.5
        hi = min(dflt + up, v7 + up)
        new_vals[key] = round(_clip(target, lo, hi), 4)
    if "act" in new_vals and "ask" in new_vals and new_vals["act"] - new_vals["ask"] < prm.ask_gap:
        new_vals["ask"] = round(max(0.05, new_vals["act"] - prm.ask_gap), 4)
        if new_vals["act"] - new_vals["ask"] < prm.ask_gap:
            new_vals.pop("ask")
    for key, nv in new_vals.items():
        old = float(cur.get(key, getattr(defaults, key)))
        if abs(nv - old) < prm.calib_min_change:
            continue
        rep.thresholds[key] = (old, nv)
        cur[key] = nv
        _hist(dirs, dry_run, {"ts": now, "kind": "threshold", "key": key, "old": old, "new": nv,
                              "platt_a": round(a, 4), "platt_b": round(b, 4), "n": n})
    # drop entries equal to the defaults so the overlay stays minimal
    for key in list(cur):
        if abs(cur[key] - getattr(defaults, key)) < 1e-9:
            del cur[key]
    state["thresholds"] = cur
    rep.calib_status = f"platt a={a:.3f} b={b:.3f} n={n}" + ("" if rep.thresholds else " (no change)")


def _tune(dirs, state, samples, explicit, now, prm, supplied_w, dry_run, rep, abort) -> None:
    n = len(explicit)
    if n < prm.weights_min_labeled:
        rep.weights_status = f"need {prm.weights_min_labeled} labeled points, have {n}"
        return
    if n <= state["weights_n"]:
        rep.weights_status = "no new labeled data"
        return
    w0 = _current_weights(state, supplied_w)
    if not w0:
        rep.weights_status = "no baseline weights known"
        return
    train = [s for s in samples if not holdout(s, prm.weights_holdout_mod)]
    held = [s for s in samples if holdout(s, prm.weights_holdout_mod)]
    if len(held) < prm.weights_min_holdout or len(train) < 20:
        rep.weights_status = "held-out set too small"
        return
    state["weights_n"] = n
    cand = fit_weights(train, w0, prm, abort)
    base_ll = _logloss([s.p for s in held], held)
    cand_ll = _logloss([_predict(cand, s.feats) for s in held], held)
    gain = (base_ll - cand_ll) / base_ll if base_ll > 0 else 0.0
    if gain <= prm.weights_gain:
        rep.weights_status = f"rejected: held-out gain {gain:+.3%} <= {prm.weights_gain:.0%}"
        return
    changed = {k: round(v, 5) for k, v in cand.items()
               if abs(v - float(w0.get(k, 0.0))) > 1e-6}
    state["weights"] = {**(state.get("weights") or {}), **changed}
    rep.weights_applied = True
    rep.weights_status = f"applied: held-out gain {gain:+.3%}"
    _hist(dirs, dry_run, {"ts": now, "kind": "weights", "gain": round(gain, 5), "n": n,
                          "old": {k: float(w0.get(k, 0.0)) for k in changed}, "new": changed})


# ---------------------------------------------------------------------------
# Reset / status
# ---------------------------------------------------------------------------
def reset_adapt(dirs: Dirs, *, what: Iterable[str] = ("thresholds", "weights", "bag"),
                now: Optional[float] = None) -> dict:
    """Restore defaults: removes the overlay values (and learned bag). Old state is kept as a
    backup in Dirs.data; learning restarts from `now` (older log lines are not re-learned)."""
    now = time.time() if now is None else now
    what = set(what)
    st = _load_state(dirs)
    out = {"removed": [], "errors": []}
    try:
        _atomic_write(Path(dirs.data) / f"adapt_backup_{int(now)}.json", json.dumps(
            {"state": st, "bag": _load_bag(dirs)}, sort_keys=True))
        if "thresholds" in what:
            st["thresholds"] = {}
            out["removed"].append("thresholds")
        if "weights" in what:
            st["weights"] = {}
            out["removed"].append("weights")
        if what & {"thresholds", "weights"}:
            st["calib_n"] = st["weights_n"] = 0
        if "bag" in what:
            st["cands"], st["vetoed"] = {}, []
            for p in (Path(dirs.config) / BAG_FILE, Path(dirs.data) / LEARNED_COMPAT):
                if p.exists():
                    p.unlink()
            out["removed"].append("bag")
        st["epoch"] = now
        _write_overlay(dirs, st, [])
        _atomic_write(Path(dirs.data) / STATE_FILE, json.dumps(st, sort_keys=True))
        _append_history(dirs, {"ts": now, "kind": "reset", "what": sorted(what)})
    except OSError as e:
        out["errors"].append(str(e))
    return out


def status(dirs: Dirs) -> dict:
    st = _load_state(dirs)
    bag = _load_bag(dirs)
    return {"thresholds": st["thresholds"], "weights": st["weights"], "bag_entries": len(bag),
            "bag_candidates": len(st["cands"]), "watermark": st["watermark"],
            "epoch": st["epoch"], "profile_by_hour": {h: suggest_profile(st["noise"], h)
                                                      for h in range(24)}}


# ---------------------------------------------------------------------------
# Live component: bus corrections plus the idle job
# ---------------------------------------------------------------------------
_KIND_LABEL = {"ignored": "wrong_ignore", "wrong": "wrong_accept"}
_BUSY_JOB = frozenset({"queued", "decoding", "deciding", "dispatch"})


@register("adapt")
class Adapter(StageBase):
    """Subscribes to the bus for spoken corrections and runs adapt_offline when the pipeline has
    been idle for `idle_s`. Never runs while a phase other than IDLE or a job is in flight."""

    name = "adapt"

    def __init__(self, ctx=None, params: Optional[AdaptParams] = None,
                 phase_fn: Optional[Callable[[], str]] = None,
                 current_weights: Optional[dict] = None):
        super().__init__(ctx)
        self.params = params or AdaptParams()
        self.phase_fn = phase_fn
        self.current_weights = current_weights
        self._lock = threading.Lock()
        self._phase = "idle"
        self._jobs: dict = {}
        self._last_act: Optional[dict] = None
        self._last_ignore: Optional[dict] = None
        self._corrected: set = set()
        self._activity = 0.0
        self._last_run = 0.0
        self._unsubs: list = []
        self._tick: Optional[TickThread] = None
        self.last_report: Optional[AdaptReport] = None
        if ctx is not None:
            self._activity = self._last_run = ctx.clock.now()

    # -- lifecycle ---------------------------------------------------------
    def start(self, ctx=None) -> None:
        if self._unsubs or self._tick is not None:     # a second start() must not leak threads
            for u in self._unsubs:
                try:
                    u()
                except Exception:       # noqa: BLE001
                    pass
            self._unsubs.clear()
            if self._tick is not None:
                self._tick.stop()
                self._tick = None
        super().start(ctx or self.ctx)
        now = self.ctx.clock.now()
        self._activity = self._last_run = now
        self._unsubs.append(self.ctx.bus.subscribe("*", self._on_bus))
        if not self.ctx.cfg.test.sync:
            self._tick = TickThread(self.tick, 30.0, name="nimbus-adapt")
            self._tick.start()

    def stop(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:           # noqa: BLE001
                pass
        self._unsubs.clear()
        if self._tick:
            self._tick.stop()
            self._tick = None
        super().stop()

    # -- bus ---------------------------------------------------------------
    def _on_bus(self, p: dict) -> None:
        """Cheap and non-blocking (bus budget is 200 ms)."""
        try:
            topic = p.get("_topic", "")
            now = self.ctx.clock.now() if self.ctx else 0.0
            self._activity = now
            if topic == "phase.changed":
                ph = p.get("phase") or p.get("to") or p.get("new")
                self._phase = str(getattr(ph, "value", ph) or self._phase).lower()
                return
            if topic == "job.state":
                st = str(getattr(p.get("state"), "value", p.get("state", ""))).lower()
                jid = p.get("job_id", p.get("utt_id"))
                with self._lock:
                    if st in _BUSY_JOB:
                        self._jobs[jid] = now
                    else:
                        self._jobs.pop(jid, None)
            if topic == "feedback":
                if p.get("source") == "adapt":
                    return
                if "label" not in p and p.get("kind") in _KIND_LABEL:
                    # shell/stdin form: "feedback ignored|wrong" -> last IGNORE / last ACT
                    lab = _KIND_LABEL[p["kind"]]
                    self._give(lab, self._last_ignore if lab == "wrong_ignore" else self._last_act,
                               now)
                else:
                    self._persist_feedback(p, now)
                return
            if "verdict" in p and "utt_id" in p:
                self._on_decision(p, now)
        except Exception:               # noqa: BLE001
            self.counters["handler_errors"] += 1

    def _on_decision(self, p: dict, now: float) -> None:
        v = _verdict(p)
        text = str(p.get("text", ""))
        label = classify_correction(text)
        if label is None and "user_corrected" in _codes(p) and v != "act":
            label = "wrong_accept"
        if label == "wrong_accept":
            self._give("wrong_accept", self._last_act, now)
            return
        if label == "wrong_ignore":
            self._give("wrong_ignore", self._last_ignore, now)
            return
        rec = {"utt_id": p["utt_id"], "t": now, "text": text}
        if v == "act":
            self._last_act = rec
        elif v == "ignore":
            self._last_ignore = rec

    def _give(self, label: str, target: Optional[dict], now: float) -> None:
        if not target or now - target["t"] > self.params.correction_window_s:
            self.counters["correction_no_target"] += 1
            return
        key = (target["utt_id"], label)
        if key in self._corrected:
            return
        self._corrected.add(key)
        if len(self._corrected) > 200:
            self._corrected.clear()
        fb = {"utt_id": target["utt_id"], "label": label, "source": "adapt", "text": target["text"]}
        self.ctx.bus.publish("feedback", fb)
        self._persist_feedback(fb, now)
        self.counters[label] += 1

    def _persist_feedback(self, p: dict, now: float) -> None:
        label = p.get("label")
        if label not in ("wrong_ignore", "wrong_accept") or "utt_id" not in p or self.ctx is None:
            return
        rec = {"utt_id": p["utt_id"], "label": label, "ts": self.ctx.clock.wall(),
               "source": p.get("source", "user")}
        try:
            fp = Path(self.ctx.dirs.data) / FEEDBACK_FILE
            fp.parent.mkdir(parents=True, exist_ok=True)
            with open(fp, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
        except OSError:
            self.counters["feedback_write_errors"] += 1

    # -- idle job ------------------------------------------------------------
    def _phase_now(self) -> str:
        if self.phase_fn is not None:
            try:
                ph = self.phase_fn()
                return str(getattr(ph, "value", ph)).lower()
            except Exception:           # noqa: BLE001
                return "unknown"
        return self._phase

    def busy(self) -> bool:
        if self._phase_now() != "idle":
            return True
        with self._lock:
            return bool(self._jobs)

    def tick(self) -> Optional[AdaptReport]:
        """Run the offline job if the pipeline has been idle long enough. Returns the report if run."""
        if self.ctx is None:
            return None
        now = self.ctx.clock.now()
        if self.busy():
            self._activity = now        # busy time is activity: restart the idle countdown
            return None
        if now - self._activity < self.params.idle_s or now - self._last_run < self.params.idle_s:
            return None
        return self.run_now()

    def run_now(self) -> AdaptReport:
        self._last_run = self.ctx.clock.now()
        rep = adapt_offline(self.ctx.dirs, cfg=self.ctx.cfg, now=self.ctx.clock.wall(),
                            params=self.params, current_weights=self.current_weights,
                            abort=self.busy)
        self.last_report = rep
        if rep.changed:
            self.ctx.bus.publish("fault", {"kind": "adapt_changed", "thresholds": dict(rep.thresholds),
                                           "bag_added": list(rep.bag_added), "info": True})
        return rep

    def reset(self) -> None:           # Stage.reset: transient state only
        self._last_act = self._last_ignore = None


# ---------------------------------------------------------------------------
# CLI: python -m voice.listening.adapt [run|reset|status]
# ---------------------------------------------------------------------------
def main(argv: Optional[list] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="nimbus listening adapt")
    ap.add_argument("cmd", choices=("run", "reset", "status"), nargs="?", default="status")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    dirs = Dirs.default("win" if os.name == "nt" else "linux")
    if a.cmd == "reset":
        print(json.dumps(reset_adapt(dirs)))
    elif a.cmd == "run":
        r = adapt_offline(dirs, dry_run=a.dry_run)
        print(json.dumps(r.__dict__, default=str, indent=1))
    else:
        print(json.dumps(status(dirs), indent=1, default=str))
    return 0


if __name__ == "__main__":              # pragma: no cover
    raise SystemExit(main())
