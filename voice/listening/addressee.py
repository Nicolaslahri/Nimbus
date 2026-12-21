"""The Decider: fuse every FeatureSet into one Decision (provider "addressee").

Order of play for one utterance
  0. PTT bypass          push-to-talk is always ACT (hallucination only logged)
  1. empty / mode gate   no text, PAUSED or PRIVACY -> IGNORE
  2. hard rules          barge word during TTS/task -> INTERRUPT
                         wake + command            -> ACT (guarded, see below)
                         hallucination drop, call mode, TTS echo, playback
                         correlation with a foreign voice -> IGNORE
                         provider-supplied FeatureSet.hard
                         bare wake phrase          -> WAKE_ONLY
  3. fusion              logit of weighted features, p = sigmoid(logit)
  4. thresholds          act (lower in follow-up, higher in MEDIA / GAME),
                         ASK band [ask, act), else IGNORE
  5. reasons             top-5 contributions by |weight * value|

Guards on the wake+command rule (a deliberate tightening of "wake + cmd -> ACT"):
the shortcut does not fire when the audio is our own TTS (tts.overlap >= 0.7) or
a playback echo from a foreign voice (play.corr >= 0.75, spk.sim absent or low).
Otherwise a TV host saying the wake word, or Nimbus quoting itself, would act.

Everything is pure and deterministic given the inputs. No threads, no I/O, no
clock reads except for the latency/timestamp fields. A provider that raises is
counted and skipped; decide() itself never raises.

Weights live in cfg.addressee.weights (a dict, optional on AddrCfg) or the
`weights=` constructor argument, and may be updated live with set_weights() by
adapt.py. Unknown keys are ignored, missing ones fall back to DEFAULT_WEIGHTS.
"""
from __future__ import annotations

import difflib
import math
import threading
from typing import Callable, Iterable, Optional, Sequence

from .core import (ConvState, Ctx, Decision, Evidence, FeatureSet, Health, Mode,
                   Reason, StageBase, Verdict, register)

__all__ = [
    "Addressee", "DEFAULT_WEIGHTS", "WAKE_FILLER", "sigmoid", "fuse", "explain",
    "WAKE_TEXT_MIN", "CMD_MIN", "HALL_MAX_FOR_ACT", "TTS_ECHO_MIN",
    "PLAY_CORR_MIN", "SPK_LOW", "BIAS_KEY",
]

BIAS_KEY = "bias"
DEFAULT_WEIGHTS: dict[str, float] = {
    "bias": -1.0,
    "wake_text": 3.0,
    "wake_hit": 2.0,
    "spk": 2.5,              # x (spk.sim - 0.40)
    "followup": 1.2,         # x followup_open x (0.5 + lex.continuation)
    "cmd": 2.0,
    "other": -2.5,
    "incomplete": -1.0,
    "hall": -4.0,
    "play": -2.5,
    "tts": -4.0,
    "lp": 1.0,               # x clip(avg_logprob + 1, -1, 0.5)
    "media": -0.5,           # x ctx.media x (1 - ctx.headset)
    "llm": 1.5,              # x 2 x (llm.p - 0.5)
    "pending": 0.8,          # x pending_q x (nwords <= 8)
    "short": -0.7,           # x (dur < 0.6 and no wake)
    "solo": 1.3,             # x clear command while alone (no media/call/game/TV/echo)
    "presence": 3.0,         # x "can you hear me" / "are you there" while alone
}

WAKE_TEXT_MIN = 0.7
CMD_MIN = 0.5
HALL_MAX_FOR_ACT = 0.5
ALONE_ACT = 0.45           # when nothing else is talking, a likely command acts instead of asking back
ALONE_ACT_HEADSET = 0.33
TTS_ECHO_MIN = 0.7
PLAY_CORR_MIN = 0.75
SPK_LOW = 0.40
WAKE_PRESENT = 0.5          # "a wake phrase is there" for the drop rules
PENDING_MAX_WORDS = 8
SHORT_DUR_S = 0.6
BARGE_MIN = 0.5

# Tokens that may surround the wake word in a bare "hey nimbus" (en + Hinglish).
WAKE_FILLER = frozenset({
    "nimbus", "hey", "hi", "hello", "ok", "okay", "yo", "oye", "arre", "are",
    "suno", "sun", "ae", "haan", "please", "pls", "listen",
    "हे", "हाय", "सुनो", "सुन", "अरे", "ओये", "ओके", "प्लीज", "प्लीज़",
})
_WAKE_STEMS = ("nim", "limb", "निम", "निं")


SESSION_GATE = True     # "Nimbus" opens a session; no addressee guessing (owner's decision 2026-12-21)
SESSION_S = 20.0        # seconds a session stays open after the last sentence


_FOLLOW_ON = __import__("re").compile(r"^\W*(?:ok(?:ay)?\W+|now\W+)?(?:keep\s+(?:going|scrolling)|more|a\s+(?:bit|little)\s+more|"
                                     r"again|continue|stop|faster|slower|one\s+more|scroll\b|go\s+(?:back|to|up|down)|up|down|"
                                     r"(?:back\s+)?to\s+(?:the\s+)?(?:top|bottom)|top|bottom|pause|play|next|louder|quieter)\b")


def _mic_is_headset() -> bool:
    try:
        from .context import mic_is_headset  # noqa: PLC0415
        return mic_is_headset()
    except Exception:  # noqa: BLE001
        return False


def _keep_audio(pcm: bytes, verdict: str, text: str, source: str) -> None:
    """Every utterance the live app hears, kept for benchmarking (owner's call 2026-12-21: keep all, no expiry).
    ~/.cache/nimbus-audio/<ms>.wav (16 kHz mono s16) + index.tsv: file, verdict, source, text. Off the decision thread."""
    import os, time, wave  # noqa: E401, PLC0415

    def write() -> None:
        try:
            d = os.path.expanduser("~/.cache/nimbus-audio")
            os.makedirs(d, exist_ok=True)
            name = f"{int(time.time() * 1000)}.wav"
            with wave.open(os.path.join(d, name), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm)
            with open(os.path.join(d, "index.tsv"), "a", encoding="utf-8") as f:
                f.write(f"{name}\t{verdict}\t{source}\t{text.replace(chr(9), ' ').replace(chr(10), ' ')}\n")
        except Exception:  # noqa: BLE001 - a full disk never breaks listening
            pass
    threading.Thread(target=write, name="nimbus-keep-audio", daemon=True).start()


def _wakeish(w: str) -> bool:
    """A word that is the wake word or a plausible mishearing of it."""
    if w in WAKE_FILLER or w.startswith(_WAKE_STEMS):
        return True
    return len(w) >= 5 and difflib.SequenceMatcher(None, w, "nimbus").ratio() >= 0.72

# contribution term -> (reason code when it pushes up, code when it pushes down)
_TERM_CODE = {
    "wake_text": ("wake_text", "wake_text"),
    "wake_hit": ("wake_hit", "wake_hit"),
    "spk": ("spk_high", "spk_low"),
    "followup": ("followup_open", "followup_open"),
    "cmd": ("cmd_like", "cmd_like"),
    "other": ("other_addressee", "other_addressee"),
    "incomplete": ("incomplete", "incomplete"),
    "hall": ("hallucination", "hallucination"),
    "play": ("play_corr", "play_corr"),
    "tts": ("tts_echo", "tts_echo"),
    "lp": ("low_conf", "low_conf"),
    "media": ("media_mode", "media_mode"),
    "llm": ("llm_yes", "llm_no"),
    "pending": ("followup_open", "followup_open"),
    "short": ("too_short", "too_short"),
    "solo": ("cmd_like", "cmd_like"),
    "presence": ("cmd_like", "cmd_like"),
}
# which feature supplies the number shown in a reason's detail
_TERM_FEAT = {
    "wake_text": "wake.text", "wake_hit": "wake.hit", "spk": "spk.sim",
    "followup": "conv.followup_open", "cmd": "lex.cmd", "other": "lex.other_addressee",
    "incomplete": "lex.incomplete", "hall": "hall.p", "play": "play.corr",
    "tts": "tts.overlap", "lp": "asr.avg_logprob", "media": "ctx.media",
    "llm": "llm.p", "pending": "conv.pending_q", "short": "asr.dur",
    "solo": "lex.cmd", "presence": "lex.presence",
}


def sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-min(x, 60.0)))
    e = math.exp(max(x, -60.0))
    return e / (1.0 + e)


def _clip(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _words(text: str) -> list[str]:
    out = []
    for w in text.lower().replace(",", " ").replace(".", " ").replace("!", " ").replace("?", " ").split():
        w = w.strip("'\"-")
        if w:
            out.append(w)
    return out


# ---------------------------------------------------------------------------
# Pure fusion (usable on its own by adapt.py and the harness)
# ---------------------------------------------------------------------------
def fuse(feats: dict[str, float], weights: Optional[dict[str, float]] = None, *,
         wake: Optional[bool] = None) -> tuple[float, list[tuple[str, float, float]]]:
    """Return (logit, contributions) with contributions = [(term, value, contribution)].

    Absent features contribute nothing. `wake` overrides the derived "wake present"
    flag used by the short-utterance penalty.
    """
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        for k, v in weights.items():
            fv = _num(v)
            if k in w and fv is not None:
                w[k] = fv
    g = lambda k: _num(feats.get(k))  # noqa: E731
    terms: list[tuple[str, float, float]] = []

    def add(term: str, value: float, scale: float) -> None:
        terms.append((term, value, w[term] * scale))

    wt, wh = g("wake.text"), g("wake.hit")
    if wt is not None:
        add("wake_text", wt, wt)
    if wh is not None:
        add("wake_hit", wh, wh)
    sim = g("spk.sim")
    if sim is not None:
        add("spk", sim, sim - SPK_LOW)
    fo = g("conv.followup_open") or 0.0
    if fo:
        add("followup", fo, fo * (0.5 + (g("lex.continuation") or 0.0)))
    for term, key in (("cmd", "lex.cmd"), ("other", "lex.other_addressee"),
                      ("incomplete", "lex.incomplete"), ("hall", "hall.p"),
                      ("play", "play.corr"), ("tts", "tts.overlap")):
        v = g(key)
        if v is not None:
            add(term, v, v)
    lp = g("asr.avg_logprob")
    if lp is not None:
        add("lp", lp, _clip(lp + 1.0, -1.0, 0.5))
    media = g("ctx.media")
    if media:
        add("media", media, media * (1.0 - (g("ctx.headset") or 0.0)))
    llm = g("llm.p")
    if llm is not None:
        add("llm", llm, 2.0 * (llm - 0.5))
    pq = g("conv.pending_q") or 0.0
    nw = g("asr.nwords")
    if pq and (nw is None or nw <= PENDING_MAX_WORDS):
        add("pending", pq, pq)
    dur = g("asr.dur")
    has_wake = wake if wake is not None else ((wt or 0.0) >= WAKE_PRESENT or (wh or 0.0) >= WAKE_PRESENT)
    if dur is not None and dur < SHORT_DUR_S and not has_wake:
        add("short", dur, 1.0)
    # "Alone": nothing suggests the speech is not meant for us (no media, call, game,
    # our own TTS, a playback echo, a third party being addressed, a hallucination).
    # Then a clear command or a presence check is for us even without the wake word,
    # and middling ASR confidence must not turn it into a silent drop.
    alone = (not (g("ctx.media") or 0.0) and not (g("ctx.call") or 0.0)
             and not (g("ctx.game") or 0.0)
             and (g("tts.overlap") or 0.0) < 0.3 and (g("play.corr") or 0.0) < 0.5
             and (g("lex.other_addressee") or 0.0) < 0.5
             and (g("hall.p") or 0.0) < HALL_MAX_FOR_ACT
             and (g("lex.incomplete") or 0.0) < 0.7)
    nowake = 1.0 - _clip(max(wt or 0.0, wh or 0.0), 0.0, 1.0)   # a wake word already carries the weight
    if alone and nowake > 0.0:
        cmd = g("lex.cmd") or 0.0
        if cmd >= CMD_MIN:
            add("solo", cmd, _clip((cmd - 0.4) / 0.5, 0.0, 1.0) * nowake)
        pres = g("lex.presence") or 0.0
        if pres >= 0.5:
            add("presence", pres, pres * nowake)
    logit = w["bias"] + sum(c for _, _, c in terms)
    return logit, terms


def _reason_for(term: str, value: float, contrib: float) -> Reason:
    up, down = _TERM_CODE[term]
    code = up if contrib >= 0 else down
    return Reason(code, "fusion", round(contrib, 4), f"{value:.2f}")


# ---------------------------------------------------------------------------
class Addressee(StageBase):
    """Decider. Providers are FeatureProviders consulted in order (later wins)."""

    name = "addressee"

    def __init__(self, ctx: Optional[Ctx] = None, providers: Iterable = (), *,
                 cfg=None, weights: Optional[dict] = None,
                 clock=None, phase_fn: Optional[Callable[[], str]] = None):
        super().__init__(ctx)
        self._providers: list = list(providers)
        self._cfg = cfg if cfg is not None else (ctx.cfg if ctx is not None else None)
        self._clock = clock if clock is not None else (ctx.clock if ctx is not None else None)
        self._phase_fn = phase_fn
        self._w_lock = threading.Lock()
        self._override: dict[str, float] = dict(weights or {})
        if self._cfg is None:
            from .core import Config
            self._cfg = Config()

    # -- configuration -------------------------------------------------
    def set_providers(self, providers: Iterable) -> None:
        self._providers = list(providers)

    def add_provider(self, p) -> None:
        self._providers.append(p)

    def set_weights(self, weights: dict) -> None:
        """Replace the live override (adapt.py). Thread-safe; takes effect next decide()."""
        with self._w_lock:
            self._override = dict(weights or {})

    def weights(self) -> dict[str, float]:
        """Effective weights: defaults < cfg.addressee.weights < constructor/set_weights."""
        w = dict(DEFAULT_WEIGHTS)
        cw = getattr(self._cfg.addressee, "weights", None)
        with self._w_lock:
            ov = dict(self._override)
        for src in (cw, ov):
            if isinstance(src, dict):
                for k, v in src.items():
                    fv = _num(v)
                    if k in w and fv is not None:
                        w[k] = fv
        return w

    # -- feature merge --------------------------------------------------
    def merge(self, ev: Evidence) -> tuple[dict[str, float], list[Reason], Optional[tuple]]:
        feats: dict[str, float] = {}
        for k, v in (ev.feats or {}).items():
            fv = _num(v)
            if fv is not None:
                feats[k] = fv
        reasons: list[Reason] = []
        hard = None
        for p in self._providers:
            try:
                fs = p.compute(ev)
            except Exception:  # noqa: BLE001 - one bad provider never kills a decision
                self.counters["provider_err"] += 1
                continue
            if not isinstance(fs, FeatureSet):
                self.counters["provider_bad"] += 1
                continue
            for k, v in (fs.values or {}).items():
                fv = _num(v)
                if fv is not None:        # absent / NaN keys are skipped
                    feats[k] = fv
            reasons.extend(fs.reasons or ())
            if fs.hard is not None:
                hard = fs.hard
        self._fill_from_conv(ev, feats)
        return feats, reasons, hard

    @staticmethod
    def _fill_from_conv(ev: Evidence, f: dict[str, float]) -> None:
        c: ConvState = ev.conv
        f.setdefault("conv.followup_open", 1.0 if c.followup_open else 0.0)
        f.setdefault("conv.pending_q", 1.0 if c.pending_q else 0.0)
        if c.since_reply_s < 1e8:
            f.setdefault("conv.since_reply_s", float(c.since_reply_s))
        f.setdefault("tts.active", 1.0 if c.tts_active else 0.0)
        f.setdefault("ctx.media", 1.0 if ev.mode == Mode.MEDIA else 0.0)
        f.setdefault("ctx.call", 1.0 if ev.mode == Mode.CALL else 0.0)
        f.setdefault("ctx.game", 1.0 if ev.mode == Mode.GAME else 0.0)
        tr = ev.tr
        if tr is not None:
            f.setdefault("asr.dur", float(tr.audio_s))
            f.setdefault("asr.nwords", float(len(_words(tr.text))))

    # -- thresholds -----------------------------------------------------
    @staticmethod
    def _alone(feats: dict, ev) -> bool:
        """Nothing else seems to be talking: no media, call or game, not our own TTS or a playback echo, not clearly
        addressed to someone else. Then the user is almost certainly talking to us."""
        g = feats.get
        if getattr(ev, "mode", None) in (Mode.MEDIA, Mode.GAME, Mode.CALL):
            return False
        return (not (g("ctx.media") or 0.0) and not (g("ctx.call") or 0.0) and not (g("ctx.game") or 0.0)
                and (g("tts.overlap") or 0.0) < 0.3 and (g("play.corr") or 0.0) < 0.5
                and (g("lex.other_addressee") or 0.0) < 0.5 and (g("hall.p") or 0.0) < HALL_MAX_FOR_ACT)

    def thresholds(self, mode: Mode, followup_open: bool) -> tuple[float, float]:
        a = self._cfg.addressee
        act = a.followup_act if followup_open else a.act
        if mode == Mode.MEDIA:
            act += a.media_bonus
        elif mode == Mode.GAME:
            act += a.game_bonus
        ask = min(a.ask, act)
        return act, ask

    # -- decide ---------------------------------------------------------
    def decide(self, ev: Evidence) -> Decision:
        try:
            d = self._decide(ev)
        except Exception as e:  # noqa: BLE001 - last line of defence: never raise
            self.counters["decide_err"] += 1
            d = self._fallback(ev, e)
        self.counters[f"verdict_{d.verdict.value}"] += 1
        self.beat()
        return d

    def _fallback(self, ev: Evidence, err: Exception) -> Decision:
        ptt = ev.utt.source == "ptt"
        text = ev.tr.text.strip() if ev.tr is not None else ""
        return self._finish(ev, Verdict.ACT if (ptt and text) else Verdict.IGNORE,
                            1.0 if ptt else 0.0, "ptt" if ptt else "none",
                            [Reason("ptt" if ptt else "low_conf", "error", 0.0,
                                    f"decider error {type(err).__name__}")], dict(ev.feats or {}))

    def _finish(self, ev: Evidence, verdict: Verdict, p: float, route: str,
                reasons: Sequence[Reason], feats: dict[str, float]) -> Decision:
        now = self._clock.now() if self._clock is not None else ev.utt.t1
        if self._clock is not None:
            lat = int(max(0.0, now - ev.utt.t1) * 1000)
        else:
            lat = int(ev.tr.decode_ms) if ev.tr is not None else 0
        if getattr(self._cfg.addressee, "keep_audio", False) and getattr(ev.utt, "pcm", None):
            _keep_audio(ev.utt.pcm, verdict.value if hasattr(verdict, "value") else str(verdict),
                        ev.tr.text.strip() if ev.tr is not None else "", ev.utt.source)
        return Decision(
            utt_id=ev.utt.id, verdict=verdict, p=float(p),
            text=ev.tr.text.strip() if ev.tr is not None else "",
            lang=ev.tr.lang if ev.tr is not None else "",
            route=route, reasons=tuple(reasons),
            feats={**dict(feats), **({"ep.wait_ms": float(ev.utt.ctx.get("wait_ms"))}            # timing: endpoint silence wait
                                     if isinstance(getattr(ev.utt, "ctx", None), dict) and ev.utt.ctx.get("wait_ms") is not None else {}),
                   **({"asr.decode_ms": float(ev.tr.decode_ms)} if ev.tr is not None and getattr(ev.tr, "decode_ms", None) else {})},  # type: ignore[arg-type]
            phase=self._phase_fn() if self._phase_fn else "", mode=ev.mode.value,
            latency_ms=lat, t=now)

    def _decide(self, ev: Evidence) -> Decision:
        feats, prov_reasons, hard = self.merge(ev)
        cfg = self._cfg
        text = ev.tr.text.strip() if ev.tr is not None and ev.tr.ok else ""
        g = lambda k, d=0.0: feats.get(k, d)  # noqa: E731
        wt, wh = g("wake.text"), g("wake.hit")
        has_wake = wt >= WAKE_PRESENT or wh >= WAKE_PRESENT
        hall = g("hall.p")
        fo = g("conv.followup_open") >= 0.5

        # 0. push-to-talk bypass --------------------------------------
        if ev.utt.source == "ptt":
            if not text:
                return self._finish(ev, Verdict.IGNORE, 0.0, "ptt",
                                    [Reason("empty", "ptt", 0.0, "no text from push-to-talk")], feats)
            rs = [Reason("ptt", "ptt", 0.0, "push-to-talk bypass")]
            if hall >= cfg.filters.hall_drop:
                rs.append(Reason("hallucination", "ptt", 0.0, f"{hall:.2f} (log only)"))
            return self._finish(ev, Verdict.ACT, 1.0, "ptt", rs, feats)

        # 1. nothing to decide on / muted modes -----------------------
        if not text:
            why = (ev.tr.err or "no text") if ev.tr is not None else "no transcript"
            return self._finish(ev, Verdict.IGNORE, 0.0, "none",
                                [Reason("empty", "hard", 0.0, why)], feats)
        if ev.mode in (Mode.PAUSED, Mode.PRIVACY):
            return self._finish(ev, Verdict.IGNORE, 0.0, "none",
                                [Reason("call_mode", "hard", 0.0, f"mode {ev.mode.value}")], feats)

        logit, terms = fuse(feats, self.weights(), wake=has_wake)
        p = sigmoid(logit)
        # only terms that actually moved the score (a zero-weight term is noise in the log)
        contribs = [_reason_for(t, v, c) for t, v, c in terms if abs(c) >= 0.005]
        contribs.sort(key=lambda r: (-abs(r.weight), r.code))

        def reasons_with(rule: Reason) -> list[Reason]:
            return ([rule] + contribs)[:5]

        # 2. hard rules, in priority order ----------------------------
        busy = ev.conv.tts_active or ev.conv.task_running or g("tts.active") >= 0.5
        tts_echo = g("tts.overlap") >= TTS_ECHO_MIN
        spk = feats.get("spk.sim")
        foreign_playback = g("play.corr") >= PLAY_CORR_MIN and (spk is None or spk < SPK_LOW)
        bw = g("barge.word")
        # a bare stop word interrupts; "stop the music" / "cancel my meeting" style prefixes only
        # with the wake word, otherwise they are ordinary commands for the fusion to judge.
        # Our own voice saying "stop", or a TV saying it (playback correlation, no wake), never does.
        is_barge = bw >= 0.95 or (bw >= 0.9 and has_wake)
        if is_barge and busy and not tts_echo and not (foreign_playback and not has_wake):
            return self._finish(ev, Verdict.INTERRUPT, max(p, 0.99), "barge",
                                reasons_with(Reason("barge_word", "hard", 0.0,
                                                    "stop word during " + ("speech" if ev.conv.tts_active
                                                                           or g("tts.active") >= 0.5 else "task"))),
                                feats)


        # "listen to me only": an enrolled voice that does not match is never rescued by the wake word
        foreign_voice = bool(getattr(self._cfg.speaker, "required", False)) and spk is not None \
            and g("spk.enrolled", 1.0) >= 0.5 and spk < self._cfg.speaker.soft_thr
        if foreign_voice:
            return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                reasons_with(Reason("spk_low", "hard", 0.0, f"sim {spk:.2f}, listening to the owner only")),
                                feats)
        # ---- session (the owner's decision, 2026-12-21): no guessing whether he is talking to Nimbus. "Nimbus" opens a
        # SESSION_S session; inside it every sentence goes through (each one extends it). Outside a session only the
        # wake word (or push-to-talk / the stop word above) gets through, so a video or a room never gives commands.
        if getattr(cfg.addressee, "session", False):
            now = self._clock.now() if self._clock is not None else ev.utt.t1
            until = getattr(self, "_session_until", 0.0)
            if tts_echo or (foreign_playback and not has_wake):
                return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                    reasons_with(Reason("tts_echo" if tts_echo else "play_corr", "hard", 0.0, "own voice / playback")), feats)
            # something playing (a video, music): only "Sonic" gets through, no follow-ups (owner 2026-12-21: a video
            # kept the session open and Nimbus answered "I love you, baby")
            # A noisy room: speech without the wake word that is not command-like (a TV, a phone, people talking) in
            # the last minute. Then, like with media playing on this PC, only the wake word gets through.
            chatter = getattr(self, "_chatter", [])
            chatter = [t for t in chatter if now - t < 60.0]
            is_chatter = not has_wake and g("lex.cmd") < 0.5 and not _FOLLOW_ON.match(text.lower())
            noisy = bool(chatter)
            if is_chatter:
                chatter.append(now)
            self._chatter = chatter
            # commands and scroll follow-ons in a session always go through ("Sonic, scroll down" ... "more"): only chatter
            # is held back by media or a noisy room (live 18:09: every "More." was dropped as media_mode)
            commandish = g("lex.cmd") >= 0.5 or bool(_FOLLOW_ON.match(text.lower()))
            # a video playing on speakers (ctx.media means playing AND not on a headset): no follow-ups at all, every
            # command needs "Sonic" (owner's choice 2026-12-21); its speech runs into anything said without the wake word
            # ...but a follow-up that is a command or a question still counts inside the window ("Install." "Is it
            # done?" "Did you do it?" after a task, live 2026-12-21: the owner: "it should always listen to follow-ups"),
            # and a headset mic does not hear the speakers at all
            asked = g("lex.cmd") >= 0.4 or g("lex.question") >= 0.5 or bool(_FOLLOW_ON.match(text.lower()))
            if not has_wake and g("ctx.media") >= 0.5 and now >= getattr(self, "_bare_wake_until", 0.0) \
                    and not (asked and now < until) and not _mic_is_headset():
                return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                    reasons_with(Reason("media_mode", "hard", 0.0, "video on speakers: say Sonic")), feats)
            if not has_wake and now < until and not commandish and noisy:
                return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                    reasons_with(Reason("media_mode", "hard", 0.0,
                                                        "media playing: say Sonic" if g("ctx.media") >= 0.5 else "noisy room: say Sonic")), feats)
            if has_wake or now < until:
                self._session_until = now + float(getattr(cfg.addressee, "session_s", SESSION_S))
                if has_wake and self._wake_only(text, feats):
                    self._bare_wake_until = now + 6.0      # "Sonic." ... "close both Spotify tabs": the next sentence counts
                    return self._finish(ev, Verdict.WAKE_ONLY, max(p, cfg.addressee.act), "wake",
                                        reasons_with(Reason("wake_text", "hard", 0.0, "session opened")), feats)
                if hall >= 0.9 and not has_wake:   # Whisper inventing words in silence ("Thank you.") is not a command
                    return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                        reasons_with(Reason("hallucination", "hard", 0.0, f"{hall:.2f}")), feats)
                return self._finish(ev, Verdict.ACT, max(p, cfg.addressee.act), "wake" if has_wake else "followup",
                                    reasons_with(Reason("wake_text" if has_wake else "followup_open", "hard", 0.0,
                                                        "wake word" if has_wake else "in a session")), feats)
            return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                reasons_with(Reason("no_session", "hard", 0.0, "say Nimbus first")), feats)

        if wt >= WAKE_TEXT_MIN and g("lex.cmd") >= CMD_MIN and hall < HALL_MAX_FOR_ACT \
                and not tts_echo and not foreign_playback and not foreign_voice:
            return self._finish(ev, Verdict.ACT, max(p, cfg.addressee.act), "wake",
                                reasons_with(Reason("wake_text", "hard", 0.0,
                                                    f"wake {wt:.2f} + command {g('lex.cmd'):.2f}")),
                                feats)

        if hall >= cfg.filters.hall_drop and not has_wake:
            return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                reasons_with(Reason("hallucination", "hard", 0.0, f"{hall:.2f}")), feats)
        if (ev.mode == Mode.CALL or g("ctx.call") >= 0.5) and not has_wake:
            return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                reasons_with(Reason("call_mode", "hard", 0.0, "on a call")), feats)
        if tts_echo:
            return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                reasons_with(Reason("tts_echo", "hard", 0.0, f"{g('tts.overlap'):.2f}")), feats)
        if foreign_playback:
            return self._finish(ev, Verdict.IGNORE, min(p, 0.05), "none",
                                reasons_with(Reason("play_corr", "hard", 0.0, f"{g('play.corr'):.2f}")), feats)

        if hard is not None:
            try:
                hv, hcode = hard
                hv = Verdict(hv)
                rule = Reason(hcode, "provider", 0.0, "provider hard rule")
            except Exception:  # noqa: BLE001
                hv, rule = None, None
                self.counters["bad_hard"] += 1
            if hv is not None and not (hv == Verdict.IGNORE and has_wake and wt >= WAKE_TEXT_MIN):
                route = "barge" if hv == Verdict.INTERRUPT else self._route(feats, has_wake, fo, ev, hv)
                return self._finish(ev, hv, max(p, 0.99) if hv in (Verdict.ACT, Verdict.INTERRUPT)
                                    else min(p, 0.05), route, reasons_with(rule), feats)

        if has_wake and self._wake_only(text, feats):
            return self._finish(ev, Verdict.WAKE_ONLY, max(p, cfg.addressee.act), "wake",
                                reasons_with(Reason("wake_text", "hard", 0.0, "wake phrase only")), feats)

        # 3/4. fusion + thresholds ------------------------------------
        act, ask = self.thresholds(ev.mode, fo)
        if self._alone(feats, ev) and (feats.get("lex.cmd") or 0.0) >= 0.5 and (feats.get("lex.question") or 0.0) < 0.5 \
                and not ((feats.get("lex.continuation") or 0.0) >= 0.3
                         and _words(text or "")[:1] in (["and"], ["but"], ["or"], ["so"], ["then"], ["also"], ["plus"])) \
                and (feats.get("lex.incomplete") or 0.0) < 0.7 and not (feats.get("spk.sim") is not None and
                                                                      feats.get("spk.sim") < SPK_LOW):
            # a clear command with nothing else talking acts; chatter keeps the normal bar. A headset mic hears only the
            # wearer, so the bar drops further there.
            act = min(act, ALONE_ACT_HEADSET if (feats.get("ctx.headset") or 0.0) >= 0.5 else ALONE_ACT)
        if p >= act:
            verdict = Verdict.ACT
        elif p >= ask:
            verdict = Verdict.ASK
        else:
            verdict = Verdict.IGNORE
        route = self._route(feats, has_wake, fo, ev, verdict)
        return self._finish(ev, verdict, p, route, contribs[:5], feats)

    @staticmethod
    def _route(feats: dict[str, float], has_wake: bool, fo: bool, ev: Evidence, verdict: Verdict) -> str:
        if verdict == Verdict.IGNORE:
            return "none"
        if has_wake:
            return "wake"
        if fo:
            return "followup"
        if feats.get("conv.pending_q", 0.0) >= 0.5:
            return "pending"
        return "command"

    @staticmethod
    def _wake_only(text: str, feats: dict[str, float]) -> bool:
        wo = feats.get("wake.only")
        if wo is not None:
            return wo >= 0.5
        ws = _words(text)
        return bool(ws) and any(w.startswith(_WAKE_STEMS) or w in ("nimbus", "निम्बस") for w in ws) \
            and all(_wakeish(w) for w in ws)

    # -- explain ----------------------------------------------------------
    def explain(self, d: Decision) -> str:
        return explain(d)

    # -- Stage ------------------------------------------------------------
    def health(self) -> Health:
        h = super().health()
        h.counters["providers"] = len(self._providers)
        return h


def _fmt(r: Reason, feats: dict[str, float]) -> str:
    v = r.detail
    c = r.code
    if c == "wake_text":
        return f"heard the wake phrase ({v})" if r.stage != "hard" else f"wake phrase with a command ({v})"
    if c == "wake_hit":
        return f"wake word detector fired {v}"
    if c == "spk_low":
        return f"speaker similarity {v}, not your voice"
    if c == "spk_high":
        return f"speaker similarity {v}, sounds like you"
    if c == "followup_open":
        return "conversation is open" if not v else f"follow-up window open ({v})"
    if c == "cmd_like":
        return f"sounds like a command ({v})" if r.weight >= 0 else f"does not sound like a command ({v})"
    if c == "other_addressee":
        return f"addressed to someone else ({v})"
    if c == "incomplete":
        return f"sentence looks unfinished ({v})"
    if c == "hallucination":
        return f"looks like a speech-to-text hallucination ({v})"
    if c == "tts_echo":
        return f"echo of my own voice, text overlap {v}"
    if c == "play_corr":
        return f"playback correlation {v}, matches what the speakers are playing"
    if c == "call_mode":
        return v or "call mode"
    if c == "media_mode":
        return "media is playing"
    if c == "low_conf":
        return f"low recognition confidence ({v})" if r.weight < 0 else f"confident recognition ({v})"
    if c == "too_short":
        return f"too short ({v}s)"
    if c == "empty":
        return f"nothing heard ({v})"
    if c == "barge_word":
        return f"stop word ({v})"
    if c == "ptt":
        return "push-to-talk"
    if c == "llm_yes":
        return f"intent check says yes ({v})"
    if c == "llm_no":
        return f"intent check says no ({v})"
    return c if not v else f"{c} {v}"


def explain(d: Decision) -> str:
    """One human sentence for the `why` command, e.g.
    'ignored: speaker similarity 0.22, not your voice; playback correlation 0.81 ...'."""
    v = d.verdict
    head = {Verdict.ACT: "acted", Verdict.IGNORE: "ignored", Verdict.ASK: "asked back",
            Verdict.INTERRUPT: "interrupted", Verdict.WAKE_ONLY: "woke up"}[v]
    pro = v in (Verdict.ACT, Verdict.INTERRUPT, Verdict.WAKE_ONLY)
    pick: list[Reason] = []
    for r in d.reasons:
        if r.stage in ("hard", "ptt", "provider", "error") or (r.weight >= 0.0 if pro else r.weight < 0.0):
            pick.append(r)
    if v == Verdict.ASK:           # an ASK sits between: show strongest on each side
        pick = list(d.reasons)
    if not pick:
        pick = list(d.reasons)
    parts = [_fmt(r, d.feats) for r in pick[:4]]
    body = "; ".join(parts) if parts else "no strong signal"
    tail = f" (p={d.p:.2f}, {d.mode} mode)"
    return f"{head}: {body}{tail}"


@register("addressee")
def _factory(ctx: Ctx) -> Addressee:
    return Addressee(ctx)
