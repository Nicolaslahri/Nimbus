"""Audio cleanup skill: noise reduction, mains hum, clicks, de-essing, low cut and mild de-reverb.

How it works (non-destructive): for each audio clip, the part of the source file the clip uses is rendered with
ffmpeg (afftdn / anlmdn / bandreject / adeclick / deesser / highpass) to a WAV in a cache folder, imported into a
"Nimbus Cleanup" bin, and laid on a "Clean A<n>" track exactly under the original, which is then disabled (muted).
"Revert" turns the originals back on and removes the cleaned copies. Premiere's own DeNoise / DeHum / DeEsser can be
applied instead with cleanup_native (QE DOM, best effort). Everything Premiere holds is read back before we say done.

Honest limits: ffmpeg has no true de-reverb, so "dereverb" is a gentle expander that shortens room tails; clips with a
speed change are skipped; volume keyframes and effects on the original are not copied to the cleaned clip.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, num, tool

MARK = "nimbus-clean"            # every cleaned file has this in its name, so we can find our own clips again
BIN = "Nimbus Cleanup"           # project bin the cleaned files go into
BULK = 6                         # more clips than this asks first
HUM_MIN_EXCESS_DB = 8.0          # a 50/60 Hz band this far above its neighbours counts as hum
HUM_MIN_LEVEL_DB = -75.0         # a hum band quieter than this is inaudible, whatever its neighbours do
HUM_HARMONICS = 4                # notch the hum and this many multiples (50, 100, 150, 200 ...)
ANALYZE_SECONDS = 20.0           # how much of a clip the hum / noise measurements listen to
RATE = 48000                     # cleaned files are 48 kHz 24-bit WAV, Premiere's native audio rate
LEVELS = ("light", "medium", "strong")
NATIVE_FX = {                    # Premiere effect names to try, in order, and the parameter that sets the amount
    "denoise": (["DeNoise", "Adaptive Noise Reduction"], "Amount"),
    "dehum": (["DeHum"], None),
    "deesser": (["DeEsser"], None),
    "lowcut": (["Highpass", "High Pass"], None),
}


# ================================================================ options and the ffmpeg filter chain (pure)

@dataclass
class Opts:
    denoise: str | None = None       # light | medium | strong
    hum: int | str | None = None     # 50 | 60 | "auto"
    declick: bool = False
    deess: bool = False
    lowcut: float | None = None      # Hz
    dereverb: bool = False
    engine: str = "fft"              # fft (afftdn, fast) | nlmeans (anlmdn, slower, better on steady hiss)

    def any(self) -> bool:
        return bool(self.denoise or self.hum or self.declick or self.deess or self.lowcut or self.dereverb)


PRESETS: dict[str, Opts] = {
    "voice": Opts(denoise="medium", hum="auto", declick=True, lowcut=80),
    "noise": Opts(denoise="medium"),
    "hum": Opts(hum="auto"),
    "clicks": Opts(declick=True),
    "deess": Opts(deess=True),
    "lowcut": Opts(lowcut=80),
    "dereverb": Opts(dereverb=True),
}
_PRESET_ALIASES = {"dialogue": "voice", "dialog": "voice", "clean": "voice", "all": "voice", "denoise": "noise",
                   "noise reduction": "noise", "dehum": "hum", "declick": "clicks", "click": "clicks", "pops": "clicks",
                   "de-ess": "deess", "sibilance": "deess", "rumble": "lowcut", "low cut": "lowcut", "echo": "dereverb",
                   "reverb": "dereverb", "de-reverb": "dereverb"}


def level_name(v, default: str = "medium") -> str:
    """'a bit', 'lightly', 'strongly', 'heavy' -> light | medium | strong."""
    s = str(v or "").strip().lower()
    if re.match(r"^(light|gentl|mild|slight|a bit|a little|low)", s):
        return "light"
    if re.match(r"^(strong|heav|aggress|hard|a lot|high|more|max)", s):
        return "strong"
    if re.match(r"^(medium|normal|moderate|standard|default)", s):
        return "medium"
    return default


def make_opts(preset: str | None = None, denoise=None, hum=None, declick=None, deess=None, lowcut=None,
              dereverb=None, engine=None) -> Opts:
    """Start from a preset (default none) and overlay explicit choices. denoise/lowcut accept level words / numbers."""
    key = _PRESET_ALIASES.get(str(preset or "").strip().lower(), str(preset or "").strip().lower())
    if key and key not in PRESETS:
        raise SkillError(f"unknown cleanup preset {preset!r}; use one of: " + ", ".join(PRESETS))
    o = Opts(**vars(PRESETS[key])) if key else Opts()
    if denoise not in (None, "", False):
        o.denoise = None if denoise is False else level_name(denoise)
    if hum not in (None, "", False):
        h = str(hum).strip().lower()
        o.hum = "auto" if h in ("auto", "true", "yes") else _hum_hz(h)
    if declick is not None:
        o.declick = _truthy(declick)
    if deess is not None:
        o.deess = _truthy(deess)
    if lowcut not in (None, "", False):
        o.lowcut = _lowcut_hz(lowcut)
    if dereverb is not None:
        o.dereverb = _truthy(dereverb)
    if engine:
        o.engine = "nlmeans" if str(engine).lower() in ("nlmeans", "nlm", "anlmdn", "slow", "best") else "fft"
    if not o.any():
        raise SkillError("nothing to clean: ask for noise, hum, clicks, de-essing, low cut or echo (or use the voice preset)")
    return o


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "on")


def _hum_hz(v) -> int:
    m = re.search(r"(\d+)", str(v))
    hz = int(m.group(1)) if m else 0
    if hz not in (50, 60):
        raise SkillError("mains hum is 50 or 60 Hz; say which, or leave it on auto")
    return hz


def _lowcut_hz(v) -> float:
    if str(v).strip().lower() in ("true", "yes", "on", "auto"):
        return 80.0
    n = num(re.sub(r"\s*hz$", "", str(v).strip().lower()))
    if n is None or not 20 <= n <= 400:
        raise SkillError("a low cut sits between 20 and 400 Hz (80 Hz suits speech)")
    return float(n)


_NR_DB = {"light": 8.0, "medium": 14.0, "strong": 22.0}           # afftdn noise reduction in dB
_NLM_S = {"light": 0.01, "medium": 0.05, "strong": 0.3}           # anlmdn strength
_DEESS = {"light": 0.3, "medium": 0.45, "strong": 0.7}            # deesser intensity


def hum_filters(hz: int, harmonics: int = HUM_HARMONICS, rate: int = RATE) -> list[str]:
    """Narrow notches at the mains frequency and its multiples (below the Nyquist limit)."""
    out = []
    for k in range(1, harmonics + 1):
        f = hz * k
        if f < rate * 0.45:
            out.append(f"bandreject=f={f}:width_type=q:w=30")
    return out


def clamp_floor(db: float | None) -> float:
    """afftdn's noise floor setting: the measured quiet level, kept inside -80 to -30 (a 'floor' louder than that is
    speech or music, not noise, so it is never fed to the denoiser). Unknown: -45."""
    if db is None or math.isnan(db):
        return -45.0
    return max(-80.0, min(-30.0, round(db, 1)))


def build_chain(o: Opts, hum_hz: int | None = None, floor_db: float | None = None, strength: str | None = None) -> tuple[list[str], list[str]]:
    """The ffmpeg filter list and a plain-English list of what it does, in the order that works best:
    low cut, hum notches, clicks, broadband noise, room tail, sibilance. hum_hz is the detected/chosen mains frequency
    (None: no hum to remove). floor_db is the measured noise floor used to steer afftdn."""
    filters: list[str] = []
    said: list[str] = []
    if o.lowcut:
        filters.append(f"highpass=f={o.lowcut:g}:poles=2")
        said.append(f"low cut at {o.lowcut:g} Hz")
    if hum_hz:
        filters += hum_filters(hum_hz)
        said.append(f"{hum_hz} Hz hum removed with {HUM_HARMONICS} harmonics")
    if o.declick:
        filters.append("adeclick=w=55:o=75:t=2:b=2")
        said.append("clicks removed")
    if o.denoise:
        lvl = strength or o.denoise
        if o.engine == "nlmeans":
            filters.append(f"anlmdn=s={_NLM_S[lvl]}:p=0.002:r=0.006")
        else:
            filters.append(f"afftdn=nr={_NR_DB[lvl]:g}:nf={clamp_floor(floor_db):g}:tn=1")
        said.append(f"{lvl} noise reduction")
    if o.dereverb:
        # a gentle downward expander: it lowers the quiet tail after each phrase, which is where room echo lives
        filters.append("agate=threshold=0.02:ratio=2:attack=5:release=150:knee=4:range=0.25")
        said.append("room tails tightened (mild de-reverb)")
    if o.deess:
        filters.append(f"deesser=i={_DEESS[strength or 'medium']}:m=0.5:f=0.5")
        said.append("sibilance reduced")
    return filters, said


def choose_hum(excess: dict[int, float], threshold: float = HUM_MIN_EXCESS_DB) -> int | None:
    """excess: {50: dB above its neighbours, 60: ...}. The stronger one if it clears the threshold, else None."""
    best = max(excess, key=lambda k: excess[k]) if excess else None
    return best if best is not None and excess[best] >= threshold else None


def band_excess(centre: float, neighbours: list[float]) -> float:
    """How far the centre band's level (dB) stands above the mean of the bands either side."""
    if not neighbours:
        return 0.0
    return centre - sum(neighbours) / len(neighbours)


def parse_rms(text: str) -> float | None:
    """ffmpeg astats summary -> overall RMS in dBFS (the 'Overall' block, else the loudest channel)."""
    overall, chans = None, []
    in_overall = False
    for line in text.splitlines():
        line = re.sub(r"^\[[^\]]*\]\s*", "", line.strip())
        if line.startswith("Overall"):
            in_overall = True
            continue
        if re.match(r"Channel: \d+", line):
            in_overall = False
            continue
        m = re.match(r"RMS level dB: (\S+)", line)
        if m:
            v = -120.0 if "inf" in m.group(1).lower() else _f(m.group(1))
            if v is None:
                continue
            if in_overall:
                overall = v
            else:
                chans.append(v)
    return overall if overall is not None else (max(chans) if chans else None)


def _f(s):
    try:
        return max(-120.0, float(s))
    except ValueError:
        return None


def noise_floor(window_rms: list[float], quiet: float = 0.1, min_spread: float = 6.0) -> float | None:
    """The noise floor from per-window RMS values: the level the quietest 10 % of windows sit at. None when the clip
    has no pauses (the quiet and loud windows are within min_spread dB), because then the 'floor' would be the voice."""
    vals = sorted(v for v in window_rms if v > -119)
    if len(vals) < 5:
        return None
    floor = vals[min(len(vals) - 1, int(len(vals) * quiet))]
    loud = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
    return floor if loud - floor >= min_spread else None


def parse_windows(text: str) -> list[float]:
    """ametadata print output -> window RMS values (dBFS)."""
    return [v for v in (_f(m) for m in re.findall(r"lavfi\.astats\.Overall\.RMS_level=(\S+)", text)) if v is not None]


def clean_filename(stem: str, key: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "clip"
    return f"{safe[:40]}__{MARK}-{key}.wav"


def render_key(path: str, start: float, dur: float, chain: list[str]) -> str:
    h = hashlib.sha1(json.dumps([os.path.abspath(path), round(start, 3), round(dur, 3), chain, RATE]).encode()).hexdigest()
    return h[:10]


# ================================================================ planning which clips to clean (pure)

@dataclass
class Plan:
    clip: dict
    start: float                 # source in point (seconds)
    dur: float                   # length of source used
    path: str


def plan_clips(clips: list[dict], fps: float, is_clean_pair=lambda c: False) -> tuple[list[Plan], list[str]]:
    """Which clips can be cleaned and why the rest cannot. Each reason is a short phrase for the user."""
    plans, notes = [], []
    tol = 2.5 / (fps or 30)
    for c in clips:
        name = c.get("name", "clip")
        if MARK in name:
            notes.append(f"{name} is already a cleaned copy")
        elif is_clean_pair(c):
            notes.append(f"{name} was already cleaned (revert it first to try other settings)")
        elif not c.get("enabled", True):
            notes.append(f"{name} is disabled")
        elif not c.get("mediaPath"):
            notes.append(f"{name} has no media file (nested sequence or generated clip)")
        elif abs(float(c.get("speed") or 1) - 1.0) > 1e-3:
            notes.append(f"{name} has a speed change, which the cleaned copy would not follow")
        elif abs((c["outPoint"] - c["inPoint"]) - (c["end"] - c["start"])) > tol:
            notes.append(f"{name} is retimed, so its source range does not match its length")
        elif c["end"] - c["start"] < 0.05:
            notes.append(f"{name} is too short")
        else:
            plans.append(Plan(c, float(c["inPoint"]), float(c["end"] - c["start"]), c["mediaPath"]))
    return plans, notes


def cleaned_pairs(audio_tracks: list[dict], fps: float) -> list[tuple[dict, dict | None]]:
    """[(cleaned clip, its disabled original or None)] found from the timeline: a cleaned clip's name carries MARK and
    the original sits on another track over the same range with the same start of its name."""
    tol = 1.5 / (fps or 30)
    out = []
    for t in audio_tracks:
        for c in t["clips"]:
            if MARK not in c["name"]:
                continue
            clean = dict(c, track=t["index"])
            stem = c["name"].split("__" + MARK)[0].lower()
            orig = None
            for t2 in audio_tracks:
                if t2["index"] == t["index"]:
                    continue
                for o in t2["clips"]:
                    if MARK in o["name"] or abs(o["start"] - c["start"]) > tol or abs(o["end"] - c["end"]) > tol:
                        continue
                    on = re.sub(r"[^A-Za-z0-9._-]+", "_", o["name"]).strip("._").lower()[:40]
                    if on == stem or on.rsplit(".", 1)[0] == stem or stem.startswith(on.rsplit(".", 1)[0]):
                        orig = dict(o, track=t2["index"])
                        break
                if orig:
                    break
            out.append((clean, orig))
    return out


# ================================================================ ffmpeg (measuring and rendering)

def cache_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    d = os.path.join(base or os.path.expanduser("~"), "nimbus", "cleanup")
    os.makedirs(d, exist_ok=True)
    return d


def _ffmpeg(args: list[str], stopped=None, timeout: float = 900):
    import video  # heavy module: only when audio really gets processed
    try:
        return video._run([video.ffmpeg_path(), "-hide_banner", "-nostdin", *args], timeout=timeout, stopped=stopped)
    except SkillError:
        raise
    except Exception as e:  # noqa: BLE001
        raise SkillError(f"ffmpeg failed: {e}") from e


_meas: dict = {}
_meas_lock = threading.Lock()


def _filter_text(path: str, start: float, dur: float, af: str, stopped=None) -> str:
    """Run a filter graph over path[start : start + dur] to nowhere and return ffmpeg's report (stderr + stdout)."""
    key = (path, round(start, 3), round(dur, 3), af, os.path.getmtime(path) if os.path.exists(path) else 0)
    with _meas_lock:
        if key in _meas:
            return _meas[key]
    r = _ffmpeg(["-ss", f"{max(start, 0):.3f}", "-t", f"{max(dur, 0.1):.3f}", "-i", path, "-vn", "-af", af, "-f", "null", "-"], stopped, 300)
    text = (r.stderr or "") + "\n" + (r.stdout or "")
    with _meas_lock:
        if len(_meas) > 200:
            _meas.clear()
        _meas[key] = text
    return text


def band_rms(path: str, start: float, dur: float, centre: float, q: float = 30.0, stopped=None) -> float | None:
    return parse_rms(_filter_text(path, start, dur, f"bandpass=f={centre:g}:width_type=q:w={q:g},astats", stopped))


def detect_hum(path: str, start: float, dur: float, stopped=None) -> tuple[int | None, dict[int, float]]:
    """Listen for 50 and 60 Hz: each narrow band against the bands just beside it. Returns (hz or None, excess dB)."""
    dur = min(dur, ANALYZE_SECONDS)
    jobs = [(f, m) for f in (50, 60) for m in (0.9, 1.0, 1.1)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        vals = list(pool.map(lambda j: band_rms(path, start, dur, j[0] * j[1], stopped=stopped), jobs))
    excess = {}
    for i, f in enumerate((50, 60)):
        lo, mid, hi = vals[i * 3: i * 3 + 3]
        if mid is None or lo is None or hi is None or mid < HUM_MIN_LEVEL_DB:
            excess[f] = 0.0          # nothing there, or too quiet to hear
        else:
            excess[f] = round(band_excess(mid, [lo, hi]), 1)
    return choose_hum(excess), excess


def measure_floor(path: str, start: float, dur: float, stopped=None) -> float | None:
    """Noise floor (dBFS) from 100 ms windows over the first seconds of the clip."""
    dur = min(dur, ANALYZE_SECONDS)
    n = int(RATE / 10)
    af = f"aresample={RATE},asetnsamples=n={n}:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-"
    return noise_floor(parse_windows(_filter_text(path, start, dur, af, stopped)))


def _channels(path: str, stopped=None) -> int:
    r = _ffmpeg(["-i", path], stopped, 60)
    m = re.search(r"Audio: [^\n]*?, \d+ Hz, ([^,\n]+)", r.stderr or "")
    layout = (m.group(1).strip().lower() if m else "stereo")
    if layout.startswith("mono") or layout == "1 channels":
        return 1
    return 2


def wav_seconds(path: str) -> float:
    with wave.open(path, "rb") as w:
        return w.getnframes() / float(w.getframerate())


def render_clip(plan: Plan, filters: list[str], stopped=None) -> str:
    """Render the clip's source range through the filter chain to a cached WAV. Returns its path; reuses a good one."""
    key = render_key(plan.path, plan.start, plan.dur, filters)
    out = os.path.join(cache_dir(), clean_filename(os.path.splitext(os.path.basename(plan.path))[0], key))
    try:
        if os.path.isfile(out) and abs(wav_seconds(out) - plan.dur) < 0.1:
            return out
    except Exception:  # noqa: BLE001
        pass
    if not os.path.isfile(plan.path):
        raise SkillError(f"the media file is missing: {os.path.basename(plan.path)}")
    chans = _channels(plan.path, stopped)
    tmp = out + ".part.wav"
    args = ["-y", "-ss", f"{max(plan.start, 0):.3f}", "-t", f"{plan.dur:.3f}", "-i", plan.path, "-vn", "-map", "0:a:0",
            "-af", ",".join(filters + [f"aresample={RATE}"]), "-ac", str(chans), "-c:a", "pcm_s24le", tmp]
    r = _ffmpeg(args, stopped, 1800)
    if r.returncode != 0 or not os.path.isfile(tmp):
        tail = (r.stderr or "").strip().splitlines()[-1:] or ["no output"]
        raise SkillError(f"ffmpeg could not clean {os.path.basename(plan.path)}: {tail[0][:160]}")
    try:
        got = wav_seconds(tmp)
    except Exception as e:  # noqa: BLE001
        raise SkillError(f"the cleaned file for {os.path.basename(plan.path)} is unreadable: {e}") from e
    if abs(got - plan.dur) > 0.1:
        os.remove(tmp)
        raise SkillError(f"the cleaned audio is {got:.2f} s but the clip uses {plan.dur:.2f} s; not placing it")
    os.replace(tmp, out)
    return out


# ================================================================ targets

def _audio_tracks(ctx) -> list[dict]:
    return ctx.timeline()["tracks"]["audio"]


def _track_index(ctx, v) -> int:
    m = re.search(r"(\d+)", str(v))
    if not m:
        raise SkillError(f"I could not tell which audio track you mean by {v!r}")
    idx = int(m.group(1)) - 1
    n = len(_audio_tracks(ctx))
    if idx < 0 or idx >= n:
        raise SkillError(f"there is no audio track A{idx + 1} (this sequence has {n})")
    return idx


def pick_targets(ctx, track=None, scope: str = "selection") -> tuple[list[dict], list[str]]:
    """The audio clips 'this' means: a whole track, all audio (scope=all), else selected audio, else the audio linked to
    selected video, else the audio under the playhead. Locked tracks are left out (noted)."""
    tl = ctx.timeline()
    tracks = tl["tracks"]["audio"]
    notes: list[str] = []
    if track not in (None, ""):
        idx = _track_index(ctx, track)
        clips = [dict(c, track=idx, trackType="audio") for c in tracks[idx]["clips"]]
        if not clips:
            raise SkillError(f"A{idx + 1} has no clips")
    elif str(scope).lower() == "all":
        clips = [dict(c, track=t["index"], trackType="audio") for t in tracks for c in t["clips"]]
        if not clips:
            raise SkillError("there is no audio in this sequence")
    else:
        clips = ctx.selected("audio")
        if not clips:
            tol = 1.5 / ctx.fps
            for v in ctx.selected("video"):    # the audio linked to a selected video clip
                for t in tracks:
                    for a in t["clips"]:
                        if a["name"] == v["name"] and abs(a["start"] - v["start"]) <= tol and abs(a["end"] - v["end"]) <= tol:
                            clips.append(dict(a, track=t["index"], trackType="audio"))
        if not clips:
            c = ctx.clip_at(float(tl.get("playhead") or 0), "audio")
            if not c:
                raise SkillError("select an audio clip or put the playhead over one")
            clips = [c]
    open_clips = []
    for c in clips:
        if tracks[c["track"]].get("locked"):
            notes.append(f"A{c['track'] + 1} is locked, so {c['name']} was left alone")
        else:
            open_clips.append(c)
    if not open_clips:
        raise SkillError("; ".join(notes) or "no audio clips to work on")
    return open_clips, notes


def _names(clips: list[dict], limit: int = 3) -> str:
    n = [c["name"] for c in clips]
    return ", ".join(n[:limit]) + (f" and {len(n) - limit} more" if len(n) > limit else "")


def _ref(c: dict) -> dict:
    return {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"], "end": c["end"]}


def _already_cleaned_set(ctx) -> set:
    """(start, end) of originals that already have a cleaned copy, so we do not clean twice."""
    return {(round(o["start"], 2), round(o["end"], 2), o["track"]) for _, o in cleaned_pairs(_audio_tracks(ctx), ctx.fps) if o}


# ================================================================ the cleanup run

def _describe(o: Opts, hum_note: str = "") -> str:
    parts = []
    if o.denoise:
        parts.append(f"{o.denoise} noise reduction")
    if o.hum:
        parts.append(f"hum removal{hum_note}")
    if o.declick:
        parts.append("click removal")
    if o.deess:
        parts.append("de-essing")
    if o.lowcut:
        parts.append(f"low cut {o.lowcut:g} Hz")
    if o.dereverb:
        parts.append("mild de-reverb")
    return ", ".join(parts)


def clean_audio(ctx, o: Opts, track=None, scope: str = "selection") -> str:
    clips, notes = pick_targets(ctx, track, scope)
    done_before = _already_cleaned_set(ctx)
    plans, why = plan_clips(clips, ctx.fps, lambda c: (round(c["start"], 2), round(c["end"], 2), c["track"]) in done_before)
    notes += why
    if not plans:
        raise SkillError("; ".join(notes) or "no clips to clean")
    if len(plans) > BULK and not ctx.approved:
        total = sum(p.dur for p in plans)
        raise NeedsApproval(
            f"Clean {len(plans)} audio clips ({total / 60:.1f} min of audio) with {_describe(o)}? "
            "Originals are muted, not deleted, and Revert brings them back.",
            [p.clip["name"] for p in plans[:12]])

    # per-clip analysis: hum frequency and noise floor, in parallel
    ctx.progress(f"Listening to {len(plans)} clip{'s' if len(plans) != 1 else ''}")
    need_hum, need_floor = o.hum == "auto", bool(o.denoise) and o.engine == "fft"

    def analyze(p: Plan):
        hz, floor = (o.hum if isinstance(o.hum, int) else None), None
        if need_hum:
            hz = detect_hum(p.path, p.start, p.dur, ctx.stopped)[0]
        if need_floor:
            floor = measure_floor(p.path, p.start, p.dur, ctx.stopped)
        return hz, floor
    with ThreadPoolExecutor(max_workers=min(3, len(plans))) as pool:
        heard = list(pool.map(lambda p: _safe(analyze, p), plans))
    jobs = []        # (plan, filters, said, hum_hz)
    for p, h in zip(plans, heard):
        if isinstance(h, SkillError):
            notes.append(f"{p.clip['name']}: {h}")
            continue
        hz, floor = h
        filters, said = build_chain(o, hz, floor)
        if not filters:
            notes.append(f"{p.clip['name']}: " + ("no mains hum found, nothing to remove" if o.hum == "auto" else "nothing to fix"))
            continue
        jobs.append((p, filters, said, hz))
    if not jobs:
        raise SkillError("; ".join(notes) or "nothing needed cleaning")

    # render (the slow part), a few at a time
    done = [0]

    def render(job):
        out = render_clip(job[0], job[1], ctx.stopped)
        done[0] += 1
        ctx.progress(f"Cleaned {done[0]} of {len(jobs)}")
        return out
    with ThreadPoolExecutor(max_workers=min(3, len(jobs))) as pool:
        outs = list(pool.map(lambda j: _safe(render, j), jobs))
    ops, placed_jobs = [], []
    for job, out in zip(jobs, outs):
        if isinstance(out, SkillError):
            notes.append(f"{job[0].clip['name']}: {out}")
            continue
        ops.append(dict(_ref(job[0].clip), path=out))
        placed_jobs.append(job)
    if not ops:
        raise SkillError("; ".join(notes))

    with ctx.group("Clean audio"):
        r = ctx.pp("nimbusCleanupPlace", {"opsJson": json.dumps(ops), "binName": BIN}, timeout=120)
        ctx.steps += int(r.get("undoSteps") or 0)
        ctx.stale()
    rows = r.get("results", [])
    good = []
    for job, row in zip(placed_jobs, rows):
        name = job[0].clip["name"]
        if not row.get("ok"):
            notes.append(f"{name} not cleaned: {row.get('error', 'Premiere refused')}")
        elif not row.get("verified"):
            notes.append(f"{name}: {row.get('error') or 'the cleaned clip is not where it should be'}; the original was left on")
        else:
            good.append((job, row))
            for w in row.get("warnings", []):
                notes.append(f"{name}: {w}")
            if not row.get("originalMuted"):
                notes.append(f"{name}: the cleaned copy is placed but Premiere would not mute the original, so mute A{job[0].clip['track'] + 1} yourself")
    if not good:
        raise SkillError("; ".join(notes) or "Premiere placed nothing")
    said = sorted({s for j, _ in good for s in j[2]})
    where = sorted({row.get("trackName") or f"A{row.get('track', 0) + 1}" for _, row in good})
    head = (f"Cleaned {_names([j[0].clip for j, _ in good])}" if len(good) <= 3 else f"Cleaned {len(good)} clips")
    muted = all(row.get("originalMuted") for _, row in good)
    msg = (f"{head}: {'; '.join(said) or _describe(o)}. Placed on {', '.join(where)} "
           + ("with the original muted, all confirmed in Premiere." if muted else "and confirmed in Premiere, but not every original could be muted."))
    if o.hum == "auto" and not any(j[3] for j, _ in good):
        msg += " No mains hum was found, so none was removed."
    if notes:
        msg += " " + " ".join(n.rstrip(".") + "." for n in notes)
    return msg


def _safe(fn, arg):
    try:
        return fn(arg)
    except SkillError as e:
        return e


# ================================================================ revert

def revert_cleanup(ctx, track=None, scope: str = "selection") -> str:
    pairs = cleaned_pairs(_audio_tracks(ctx), ctx.fps)
    if not pairs:
        raise SkillError("there are no cleaned clips from Nimbus in this sequence")
    if track not in (None, ""):
        idx = _track_index(ctx, track)
        pairs = [p for p in pairs if p[0]["track"] == idx or (p[1] and p[1]["track"] == idx)]
    elif str(scope).lower() != "all":
        sel = ctx.selected("audio")
        if sel:
            keys = {(s["track"], s["name"]) for s in sel}
            pairs = [p for p in pairs if (p[0]["track"], p[0]["name"]) in keys or (p[1] and (p[1]["track"], p[1]["name"]) in keys)]
        else:
            head = float(ctx.timeline().get("playhead") or 0)
            pairs = [p for p in pairs if p[0]["start"] - 1e-6 <= head < p[0]["end"] - 1e-6]
            if not pairs:
                raise SkillError("select the cleaned clips or put the playhead on one; say 'revert all the audio cleanup' for everything")
    if not pairs:
        raise SkillError("none of the cleaned clips match; say 'revert all the audio cleanup'")
    if len(pairs) > BULK and not ctx.approved:
        raise NeedsApproval(f"Remove {len(pairs)} cleaned clips and unmute the originals?", [p[0]["name"] for p in pairs[:12]])
    ops = [{"clean": _ref(c), "orig": _ref(o) if o else None} for c, o in pairs]
    with ctx.group("Revert audio cleanup"):
        r = ctx.pp("nimbusCleanupRevert", {"opsJson": json.dumps(ops)}, timeout=60)
        ctx.steps += int(r.get("undoSteps") or 0)
        ctx.stale()
    ok = [x for x in r.get("results", []) if x.get("ok") and x.get("verified")]
    bad = [f"{x.get('name', 'a clip')}: {x.get('error')}" for x in r.get("results", []) if not (x.get("ok") and x.get("verified"))]
    if not ok:
        raise SkillError("; ".join(bad) or "nothing was reverted")
    msg = f"Reverted {len(ok)} clip{'s' if len(ok) != 1 else ''}: original audio is back on and the cleaned copies are removed, confirmed in Premiere."
    unpaired = [c["name"] for c, o in pairs if not o]
    if unpaired:
        msg += f" {_names([{'name': n} for n in unpaired])} had no muted original to turn back on."
    return msg + ((" " + " ".join(b.rstrip(".") + "." for b in bad)) if bad else "")


# ================================================================ Premiere's own effects

def native_clean(ctx, effect: str = "denoise", amount=None, hum_hz=None, track=None, scope: str = "selection") -> str:
    key = {"de-noise": "denoise", "noise": "denoise", "de-hum": "dehum", "hum": "dehum", "de-esser": "deesser",
           "deess": "deesser", "highpass": "lowcut", "high pass": "lowcut", "low cut": "lowcut"}.get(str(effect).strip().lower(), str(effect).strip().lower())
    if key not in NATIVE_FX:
        raise SkillError(f"I know Premiere's {', '.join(NATIVE_FX)} effects, not {effect!r}")
    names, amount_param = NATIVE_FX[key]
    params = {}
    if key == "dehum":
        params["Frequency"] = _hum_hz(hum_hz) if hum_hz not in (None, "") else 50
    if amount not in (None, "") and amount_param:
        params[amount_param] = {"light": 25, "medium": 50, "strong": 80}[level_name(amount)]
    clips, notes = pick_targets(ctx, track, scope)
    if len(clips) > BULK and not ctx.approved:
        raise NeedsApproval(f"Add Premiere's {names[0]} to {len(clips)} audio clips?", [c["name"] for c in clips[:12]])
    ops = [dict(_ref(c), candidates=names, params=params) for c in clips]
    with ctx.group(f"Add {names[0]}"):
        r = ctx.pp("nimbusCleanupNative", {"opsJson": json.dumps(ops)}, timeout=60)
        ctx.steps += int(r.get("undoSteps") or 0)
        ctx.stale()
    rows = r.get("results", [])
    good = [(c, x) for c, x in zip(clips, rows) if x.get("ok") and x.get("verified")]
    for c, x in zip(clips, rows):
        if not (x.get("ok") and x.get("verified")):
            notes.append(f"{c['name']}: {x.get('error') or 'Premiere did not confirm the effect'}")
        elif x.get("already"):
            notes.append(f"{c['name']} already had {x.get('effect')}")
        for p in x.get("paramsMissing", []):
            notes.append(f"{c['name']}: {x.get('effect')} has no '{p}' control to set from here, adjust it in Effect Controls")
    if not good:
        raise SkillError("; ".join(notes) or "Premiere did not add the effect")
    fx = good[0][1].get("effect") or names[0]
    set_txt = ""
    shown = [f"{k} {v:g}" for k, v in (good[0][1].get("paramsSet") or {}).items()]
    if shown:
        set_txt = f" ({', '.join(shown)})"
    msg = f"Added {fx}{set_txt} to {_names([c for c, _ in good])}, confirmed in Premiere."
    return msg + ((" " + " ".join(n.rstrip(".") + "." for n in notes)) if notes else "")


# ================================================================ analysis

@dataclass
class Report:
    name: str
    hum: int | None = None
    hum_excess: dict = field(default_factory=dict)
    floor: float | None = None
    level: float | None = None
    rumble_db: float | None = None     # low band (<70 Hz) relative to the whole clip
    sibilance_db: float | None = None  # 5-9 kHz relative to 200-4000 Hz
    click_pct: float | None = None


def advise(r: Report) -> list[str]:
    """Plain-language findings and what to do about them, from the measurements."""
    out = []
    if r.hum:
        out.append(f"{r.hum} Hz mains hum ({r.hum_excess.get(r.hum, 0):.0f} dB above its surroundings): remove hum")
    if r.floor is not None and r.level is not None:
        snr = r.level - r.floor
        if snr < 25:
            out.append(f"noisy: noise floor {r.floor:.0f} dBFS only {snr:.0f} dB under the speech: denoise")
        elif snr < 40:
            out.append(f"a little hiss: noise floor {r.floor:.0f} dBFS: light denoise")
        else:
            out.append(f"quiet background ({r.floor:.0f} dBFS)")
    if r.rumble_db is not None and r.rumble_db > -14:
        out.append("low rumble below 70 Hz: add a low cut")
    if r.sibilance_db is not None and r.sibilance_db > -14:
        out.append("harsh S sounds: de-ess")
    if r.click_pct is not None and r.click_pct > 0.5:
        out.append(f"clicks or crackle (about {r.click_pct:.1f}% of samples): remove clicks")
    return out


def _click_pct(text: str) -> float | None:
    m = re.search(r"Detected clicks in \d+ of \d+ samples \(([\d.]+)%\)", text)
    return float(m.group(1)) if m else None


def analyze_plan(p: Plan, stopped=None) -> Report:
    dur = min(p.dur, ANALYZE_SECONDS)
    rep = Report(p.clip["name"])
    rep.hum, rep.hum_excess = detect_hum(p.path, p.start, dur, stopped)
    rep.floor = measure_floor(p.path, p.start, dur, stopped)
    whole = parse_rms(_filter_text(p.path, p.start, dur, "astats", stopped))
    rep.level = whole
    if whole is not None:
        low = parse_rms(_filter_text(p.path, p.start, dur, "lowpass=f=70,astats", stopped))
        sib = parse_rms(_filter_text(p.path, p.start, dur, "bandpass=f=7000:width_type=h:w=4000,astats", stopped))
        mid = parse_rms(_filter_text(p.path, p.start, dur, "bandpass=f=2100:width_type=h:w=3800,astats", stopped))
        rep.rumble_db = None if low is None else low - whole
        rep.sibilance_db = None if sib is None or mid is None else sib - mid
    rep.click_pct = _click_pct(_filter_text(p.path, p.start, dur, "adeclick=w=55:o=75:t=2:b=2", stopped))
    return rep


def analyze(ctx, track=None, scope: str = "selection") -> str:
    clips, notes = pick_targets(ctx, track, scope)
    plans, why = plan_clips(clips, ctx.fps)
    notes += why
    if not plans:
        raise SkillError("; ".join(notes) or "no clips to listen to")
    shown = plans[:5]
    ctx.progress(f"Analyzing {len(shown)} clip{'s' if len(shown) != 1 else ''}")
    with ThreadPoolExecutor(max_workers=min(3, len(shown))) as pool:
        reps = list(pool.map(lambda p: _safe(lambda q: analyze_plan(q, ctx.stopped), p), shown))
    lines = []
    for p, r in zip(shown, reps):
        if isinstance(r, SkillError):
            lines.append(f"{p.clip['name']}: {r}")
            continue
        found = advise(r)
        lines.append(f"{r.name}: " + ("; ".join(found) if found else "sounds clean, nothing stands out"))
    if len(plans) > len(shown):
        lines.append(f"({len(plans) - len(shown)} more clips not checked)")
    return " | ".join(lines + [n for n in notes])


# ================================================================ instant commands

_THIS = r"(?: (?:this|it|the clip|these|them|the selected clips?|the selection))?"
_AMT = r"(?: (?P<amount>lightly|gently|mildly|slightly|strongly|heavily|aggressively|a bit|a lot))?"


def _scope(whole) -> str:
    return "all" if whole else "selection"


@command("cleanup_voice",
         r"(?:clean ?up|clean|enhance|polish|fix) (?P<whole>all )?(?:the |this |my )?(?:audio|sound|dialogue|dialog|voice|voiceover|speech)",
         r"(?:clean ?up|clean) (?:the )?(?:audio|dialogue|dialog) (?P<whole>everywhere|(?:on|in) (?:the )?(?:whole )?(?:sequence|timeline))",
         r"make (?:the |this )?(?:audio|voice|dialogue) (?:sound )?cleaner",
         examples=["clean up the audio", "clean this dialogue", "enhance the voice", "make the voice sound cleaner"])
def cleanup_voice(ctx, whole=None):
    return clean_audio(ctx, make_opts("voice"), scope=_scope(whole))


@command("cleanup_denoise",
         rf"(?:denoise|de-noise|remove (?:the )?(?:background |room )?noise|reduce (?:the )?(?:background )?noise|get rid of (?:the )?(?:background )?(?:noise|hiss)){_THIS}{_AMT}",
         r"(?:take|get) (?:the )?(?:background )?(?:noise|hiss) out(?: of (?:this|it))?",
         examples=["remove the background noise", "denoise this", "reduce noise a lot", "get rid of the hiss"])
def cleanup_denoise(ctx, amount=None):
    return clean_audio(ctx, make_opts("noise", denoise=level_name(amount)))


@command("cleanup_hum",
         rf"(?:remove|kill|get rid of|fix|cut|reduce) (?:the )?(?:(?P<hz>50|60) ?(?:hz|hertz) )?(?:electrical |mains |power |electric )?(?:hum|buzz)(?: from (?:this|it|the clip))?",
         r"de-?hum(?: (?:this|it|the clip))?",
         examples=["remove the hum", "kill the 60 hz hum", "dehum this", "get rid of the electrical buzz"])
def cleanup_hum(ctx, hz=None):
    return clean_audio(ctx, make_opts("hum", hum=hz or "auto"))


@command("cleanup_declick",
         r"(?:remove|fix|get rid of|take out) (?:the )?(?:mouth )?(?:clicks?|pops?|crackle)(?: and (?:clicks?|pops?))?(?: from (?:this|it|the clip))?",
         r"de-?click(?: (?:this|it|the clip))?",
         examples=["remove the clicks", "declick this", "get rid of the mouth clicks", "fix the crackle"])
def cleanup_declick(ctx):
    return clean_audio(ctx, make_opts("clicks"))


@command("cleanup_deess",
         r"de-?ess(?:er)?(?: (?:this|it|the clip|the voice))?",
         r"(?:remove|reduce|tame|fix) (?:the )?(?:harsh )?(?:sibilance|s sounds|s's|essing)",
         examples=["de-ess this", "remove the sibilance", "tame the harsh s sounds"])
def cleanup_deess(ctx):
    return clean_audio(ctx, make_opts("deess"))


@command("cleanup_lowcut",
         r"(?:add |apply )?(?:a )?(?:low ?cut|high ?pass)(?: filter)?(?: (?:(?:on|to) )?(?:this|it|the clip))?(?: (?:at|of) (?P<hz>\d+) ?(?:hz|hertz))?",
         r"(?:remove|cut|get rid of|reduce) (?:the )?(?:low )?(?:rumble|low end rumble|low frequency rumble)",
         examples=["add a low cut", "low cut at 100 hz", "remove the rumble", "high pass this"])
def cleanup_lowcut(ctx, hz=None):
    return clean_audio(ctx, make_opts("lowcut", lowcut=hz or 80))


@command("cleanup_dereverb",
         r"(?:remove|reduce|cut|tame|fix) (?:the )?(?:room )?(?:echo|reverb|room sound|boominess)(?: (?:on|from|in) (?:this|it|the clip))?",
         r"de-?reverb(?: (?:this|it|the clip))?",
         examples=["reduce the echo", "remove the reverb", "dereverb this", "fix the room echo"])
def cleanup_dereverb(ctx):
    return clean_audio(ctx, make_opts("dereverb"))


@command("cleanup_native_fx",
         r"(?:apply|add|put) (?:the |premiere'?s? )*(?P<fx>denoise|dehum|de-?esser|high ?pass) (?:audio )?effect(?: (?:on|to) (?:this|it|the clip))?",
         examples=["apply the denoise effect", "add the dehum effect", "put premiere's deesser effect on this"])
def cleanup_native_fx(ctx, fx="denoise"):
    return native_clean(ctx, fx.replace("-", ""))


@command("cleanup_revert",
         r"(?:revert|undo|remove|switch off|take off) (?:the |all the )?(?:audio )?(?:cleanup|clean up|cleaning|denoising)(?: (?:on|from) (?:this|it|the clip))?(?P<whole> everywhere)?",
         r"(?:go back to|restore|bring back|use) (?:the )?original (?:audio|sound)",
         examples=["revert the audio cleanup", "restore the original audio", "go back to the original sound"])
def cleanup_revert(ctx, whole=None):
    return revert_cleanup(ctx, scope=_scope(whole))


@command("cleanup_check",
         r"(?:check|analy[sz]e|listen to|inspect) (?:the |this )?(?:audio|sound|dialogue|dialog|voice)(?: for (?:noise|problems|issues|hum))?",
         r"(?:what(?:'s| is) wrong with|is there (?:any )?(?:hum|noise) (?:in|on)) (?:the |this )?(?:audio|sound|clip|voice)",
         examples=["check the audio", "analyze this audio", "what's wrong with this audio"])
def cleanup_check(ctx):
    return analyze(ctx)


# ================================================================ AI tools

@tool("cleanup_audio",
      "Clean up dialogue audio on selected clips (or a track, or everything): noise reduction, mains hum (50/60 Hz and "
      "harmonics), clicks, de-essing, low cut, mild de-reverb. Renders the source range with ffmpeg, places it on a "
      "'Clean A<n>' track and mutes the original (non-destructive; cleanup_revert undoes it). Hum is detected "
      "automatically. Use preset 'voice' for general dialogue cleanup.",
      {"preset": "voice|noise|hum|clicks|deess|lowcut|dereverb (a starting set of fixes)",
       "denoise": "light|medium|strong (noise reduction amount; omit for none unless the preset has it)",
       "hum": "auto|50|60 (remove mains hum; auto listens for 50 vs 60 Hz and only acts if hum is really there)",
       "declick": "true to remove clicks and pops", "deess": "true to reduce harsh S sounds",
       "lowcut": "Hz for a high-pass (80 suits speech), or true", "dereverb": "true for a mild room-echo reduction",
       "engine": "fft (fast, default) | nlmeans (slower, better on steady hiss)",
       "track": "audio track like A1 to clean every clip on it", "scope": "selection (default) | all audio clips"},
      keywords=["noise", "hiss", "hum", "buzz", "click", "sibilance", "rumble", "echo", "reverb", "denoise", "dialogue", "voice", "clean audio"])
def cleanup_audio_tool(ctx, preset=None, denoise=None, hum=None, declick=None, deess=None, lowcut=None, dereverb=None,
                       engine=None, track=None, scope="selection"):
    return clean_audio(ctx, make_opts(preset, denoise, hum, declick, deess, lowcut, dereverb, engine), track, scope)


@tool("cleanup_native",
      "Add Premiere's own audio cleanup effect (DeNoise, DeHum, DeEsser or Highpass) to audio clips: editable in Effect "
      "Controls, but not previewed or measured here. Prefer cleanup_audio for a verified result.",
      {"effect": "denoise|dehum|deesser|lowcut", "amount": "light|medium|strong (DeNoise only)",
       "hum_hz": "50|60 (DeHum only; default 50)", "track": "audio track like A1", "scope": "selection (default) | all"},
      keywords=["premiere denoise", "dehum", "deesser", "effect controls", "native effect"])
def cleanup_native_tool(ctx, effect="denoise", amount=None, hum_hz=None, track=None, scope="selection"):
    return native_clean(ctx, effect, amount, hum_hz, track, scope)


@tool("cleanup_revert",
      "Undo cleanup_audio: turn the muted originals back on and remove the cleaned copies Nimbus placed.",
      {"track": "audio track like A1", "scope": "selection (default, or the clip at the playhead) | all"},
      keywords=["undo cleanup", "original audio", "restore"])
def cleanup_revert_tool(ctx, track=None, scope="selection"):
    return revert_cleanup(ctx, track, scope)


@tool("cleanup_analyze",
      "Listen to audio clips and say what is wrong: mains hum (50 or 60 Hz), noise floor, rumble, harsh S sounds, "
      "clicks, with the fix to use. Changes nothing.",
      {"track": "audio track like A1", "scope": "selection (default) | all"},
      keywords=["audio problems", "diagnose", "noise floor", "check audio"])
def cleanup_analyze_tool(ctx, track=None, scope="selection"):
    return analyze(ctx, track, scope)
