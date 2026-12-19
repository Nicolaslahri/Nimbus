"""Speaker verification as a SOFT feature (provider "speaker").

Never a veto on its own: it only reports spk.sim (cosine to the enrolled
centroid), spk.enrolled, and the reasons spk_low / spk_high for the addressee
fusion to weigh. Not enrolled, too-short audio, backend missing, call too slow
or backend error all mean the feature is simply absent (no penalty).

Pieces
  SpeakerEmbedder   protocol: embed(pcm) -> unit-ish vector (192/256 floats)
  WeSpeakerOnnx     wespeaker-voxceleb-ecapa-tdnn512 via onnxruntime (lazy, optional)
  FakeSpeaker       tests: embedding comes from a tag byte pattern (see fake_clip)
  SpeakerStage      FeatureProvider: compute(), enroll(), enroll_from_log(),
                    note_acted() (online adaptation + passive enrollment pool)
  main()            tiny CLI: status | enroll WAV... | passive (needs a running pool)

Every embed call runs on a single daemon worker with a hard 150 ms wait. A hung
worker is abandoned (daemon) and replaced on reset(); while it is busy, compute()
returns "absent" instantly instead of queueing.
"""
from __future__ import annotations

import collections
import os
import queue
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterable, Optional, Protocol, Sequence, runtime_checkable

from .core import (BYTES_PER_SECOND, SR, Ctx, Evidence, FeatureSet, Health,
                   Reason, StageBase)

__all__ = [
    "SpeakerEmbedder", "WeSpeakerOnnx", "FakeSpeaker", "fake_clip", "SpeakerStage",
    "cosine", "save_profile", "load_profile", "available", "main",
    "MIN_AUDIO_S", "HIGH_THR", "TIMEOUT_S", "STUCK_S", "OUTLIER_COS", "MIN_PASSIVE_CLIPS",
    "ADAPT_RATE", "ADAPT_MAX_DRIFT", "MODEL_URL",
]

MIN_AUDIO_S = 0.8
HIGH_THR = 0.60
TIMEOUT_S = 0.150
STUCK_S = 5.0                 # a worker busy this long is considered hung and replaced
REQUIRED_GAIN = 4.0         # how much harder a mismatch counts when speaker.required is on
ENROLL_CLIP_S = 20.0          # hard bound per clip for explicit enrollment
OUTLIER_COS = 0.5
MIN_PASSIVE_CLIPS = 8
ADAPT_RATE = 0.02
ADAPT_MAX_DRIFT = 0.85        # adapted centroid must stay this close to the enrolled anchor
MAX_EMBED_S = 6.0             # only the last 6 s are embedded
MODEL_FILE = "wespeaker-voxceleb-ecapa-tdnn512.onnx"
MODEL_URL = ("https://huggingface.co/Wespeaker/wespeaker-voxceleb-ecapa-tdnn512/"
             "resolve/main/voxceleb_ECAPA512.onnx")   # Apache-2.0, ~25 MB, fetched once on request
_POOL_MAX = 64


def _np():
    """Lazy numpy. None when not installed."""
    try:
        import numpy
        return numpy
    except Exception:
        return None


def available() -> dict:
    """What can run here, for status/health output."""
    out = {"numpy": _np() is not None}
    try:
        import onnxruntime  # noqa: F401
        out["onnxruntime"] = True
    except Exception:
        out["onnxruntime"] = False
    return out


def cosine(a, b) -> float:
    np = _np()
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _unit(v):
    np = _np()
    v = np.asarray(v, dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-9 else v


# --------------------------------------------------------------------------
# Embedders
# --------------------------------------------------------------------------
@runtime_checkable
class SpeakerEmbedder(Protocol):
    name: str

    def embed(self, pcm: bytes):  # -> np.ndarray (192/256,)
        ...


def fake_clip(tag: int, secs: float = 1.2, variant: int = 0) -> bytes:
    """Synthetic 'voice' for FakeSpeaker: bytes [tag, variant] repeated. Same tag =
    same speaker (variant adds small per-clip jitter); different tag = different."""
    n = max(2, int(secs * BYTES_PER_SECOND)) // 2
    return bytes([tag & 0xFF, variant & 0xFF]) * n


class FakeSpeaker:
    """Deterministic embedder. Embedding = unit(base(tag) + 0.15 * jitter(tag, variant))."""
    name = "fake"

    def __init__(self, dim: int = 192, sleep_s: float = 0.0):
        self.dim = dim
        self.sleep_s = sleep_s
        self.calls = 0

    def embed(self, pcm: bytes):
        np = _np()
        self.calls += 1
        if self.sleep_s:
            time.sleep(self.sleep_s)
        if len(pcm) < 2:
            return np.zeros(self.dim, dtype=np.float32)
        tag, var = pcm[0], pcm[1]
        base = np.random.RandomState(1000 + tag).standard_normal(self.dim)
        jit = np.random.RandomState(50000 + tag * 256 + var).standard_normal(self.dim)
        return _unit(_unit(base) + 0.15 * _unit(jit))


class WeSpeakerOnnx:
    """wespeaker ECAPA-TDNN512 ONNX. Needs numpy + onnxruntime + the model file;
    constructing without them raises RuntimeError with a clear message."""
    name = "wespeaker"

    def __init__(self, model_path: Path):
        if _np() is None:
            raise RuntimeError("speaker: numpy not installed")
        try:
            import onnxruntime as ort
        except Exception as e:
            raise RuntimeError(f"speaker: onnxruntime not installed ({e})")
        model_path = Path(model_path)
        if not model_path.exists():
            raise RuntimeError(f"speaker: model file missing: {model_path} (run download())")
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(str(model_path), so, providers=["CPUExecutionProvider"])
        self._in = self._sess.get_inputs()[0].name
        self._mel = None

    @staticmethod
    def download(dest: Path, url: str = MODEL_URL, timeout: float = 30.0) -> Path:
        """Explicit one-time fetch (atomic). Never called implicitly."""
        import urllib.request
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f, urllib.request.urlopen(url, timeout=timeout) as r:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return dest

    def _fbank(self, pcm: bytes):
        """Kaldi-style 80-bin log-mel fbank + mean normalisation, numpy only."""
        np = _np()
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)
        win, hop, nfft, nmel = 400, 160, 512, 80
        if len(x) < win:
            x = np.pad(x, (0, win - len(x)))
        n = 1 + (len(x) - win) // hop
        idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
        fr = x[idx]
        fr = fr - fr.mean(axis=1, keepdims=True)
        fr = np.concatenate([fr[:, :1], fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1)
        fr = fr * np.hamming(win).astype(np.float32)
        spec = np.abs(np.fft.rfft(fr, nfft, axis=1)) ** 2
        if self._mel is None:
            mel = lambda f: 1127.0 * np.log(1.0 + f / 700.0)
            pts = np.linspace(mel(20.0), mel(SR / 2), nmel + 2)
            hz = 700.0 * (np.exp(pts / 1127.0) - 1.0)
            bins = np.fft.rfftfreq(nfft, 1.0 / SR)
            fb = np.zeros((nmel, len(bins)), dtype=np.float32)
            for i in range(nmel):
                lo, c, hi = hz[i], hz[i + 1], hz[i + 2]
                up = (bins - lo) / max(c - lo, 1e-9)
                dn = (hi - bins) / max(hi - c, 1e-9)
                fb[i] = np.maximum(0.0, np.minimum(up, dn))
            self._mel = fb
        feats = np.log(np.maximum(spec @ self._mel.T, 1e-10)).astype(np.float32)
        return feats - feats.mean(axis=0, keepdims=True)

    def embed(self, pcm: bytes):
        np = _np()
        feats = self._fbank(pcm)[None, :, :]
        out = self._sess.run(None, {self._in: feats})[0]
        return np.asarray(out, dtype=np.float32).reshape(-1)


# --------------------------------------------------------------------------
# Profile persistence (atomic)
# --------------------------------------------------------------------------
def save_profile(path: Path, centroid, anchor, spread, n: int, model: str) -> None:
    """Write speaker.npz atomically: temp file in the same dir, fsync, os.replace."""
    np = _np()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".speaker-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            np.savez(f, centroid=np.asarray(centroid, dtype=np.float32),
                     anchor=np.asarray(anchor, dtype=np.float32),
                     spread=np.asarray(spread, dtype=np.float32),
                     n=np.int64(n), model=np.str_(model), v=np.int64(1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def load_profile(path: Path) -> Optional[dict]:
    """Return {centroid, anchor, spread, n, model} or None if missing/corrupt."""
    np = _np()
    path = Path(path)
    if np is None or not path.exists():
        return None
    try:
        with np.load(path, allow_pickle=False) as z:
            d = {"centroid": z["centroid"].astype(np.float32),
                 "anchor": z["anchor"].astype(np.float32),
                 "spread": z["spread"].astype(np.float32),
                 "n": int(z["n"]), "model": str(z["model"])}
        if not (np.isfinite(d["centroid"]).all() and np.isfinite(d["anchor"]).all()):
            return None
        if d["centroid"].ndim != 1 or d["centroid"].shape != d["anchor"].shape:
            return None
        return d
    except Exception:
        return None


# --------------------------------------------------------------------------
# Bounded single-worker runner
# --------------------------------------------------------------------------
class _Worker:
    """One daemon thread, one job at a time. call() waits at most `timeout` real
    seconds; if the thread is still busy the next call returns (False, None)
    immediately instead of queueing behind a hung embed."""

    def __init__(self):
        self._q: "queue.Queue" = queue.Queue(maxsize=1)
        self._busy = threading.Event()
        self.t_busy = 0.0                   # monotonic time the running job started
        self._dead = False
        self._t = threading.Thread(target=self._run, name="speaker-embed", daemon=True)
        self._t.start()

    def _run(self):
        while not self._dead:
            try:
                fn, box, done = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                box.append(("ok", fn()))
            except BaseException as e:  # noqa: BLE001 - worker must never die
                box.append(("err", e))
            finally:
                self._busy.clear()          # before done.set(): the caller's next call must not see "busy"
                done.set()

    def busy(self) -> bool:
        return self._busy.is_set()

    def call(self, fn, timeout: float):
        """-> (status, value) with status in ok|err|timeout|busy."""
        if self._busy.is_set():
            return "busy", None
        box: list = []
        done = threading.Event()
        self.t_busy = time.monotonic()
        self._busy.set()
        try:
            self._q.put_nowait((fn, box, done))
        except queue.Full:
            self._busy.clear()
            return "busy", None
        if not done.wait(timeout):
            return "timeout", None
        return box[0]

    def abandon(self):
        self._dead = True


# --------------------------------------------------------------------------
# The stage
# --------------------------------------------------------------------------
class SpeakerStage(StageBase):
    name = "speaker"

    def __init__(self, embedder: Optional[SpeakerEmbedder] = None, ctx: Optional[Ctx] = None, *,
                 path: Optional[Path] = None, timeout_s: float = TIMEOUT_S,
                 soft_thr: Optional[float] = None, high_thr: float = HIGH_THR):
        super().__init__(ctx)
        self._embedder = embedder
        self._path = Path(path) if path else None
        self.timeout_s = timeout_s
        self._soft_thr = soft_thr
        self.high_thr = high_thr
        self._lock = threading.RLock()
        self._worker: Optional[_Worker] = None
        self._centroid = None
        self._anchor = None
        self._spread = None
        self._n = 0
        self._dirty = 0
        self._emb_cache: "collections.OrderedDict[int, object]" = collections.OrderedDict()
        self._pool: "collections.deque[bytes]" = collections.deque(maxlen=_POOL_MAX)
        self._backend_err = ""
        if ctx is not None:
            self._load()

    # -- config / paths -------------------------------------------------
    @property
    def soft_thr(self) -> float:
        if self._soft_thr is not None:
            return self._soft_thr
        return self.ctx.cfg.speaker.soft_thr if self.ctx else 0.40

    @property
    def enabled(self) -> bool:
        return self.ctx.cfg.speaker.enabled if self.ctx else True

    @property
    def path(self) -> Path:
        if self._path:
            return self._path
        if self.ctx is not None:
            return Path(self.ctx.dirs.data) / "speaker.npz"
        return Path(os.path.expanduser("~/.local/share/nimbus/speaker.npz"))

    @property
    def required(self) -> bool:
        return bool(getattr(self.ctx.cfg.speaker, "required", False)) if self.ctx else False

    @property
    def enrolled(self) -> bool:
        return self._centroid is not None

    # -- lifecycle ------------------------------------------------------
    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        if self._embedder is None:
            self._embedder = self._make_default_embedder()
        self._load()
        self.beat()

    def stop(self) -> None:
        super().stop()
        self._flush()
        if self._worker:
            self._worker.abandon()
            self._worker = None

    def reset(self) -> None:
        """Replace a possibly hung worker; keep the profile."""
        with self._lock:
            if self._worker and self._worker.busy():
                self._worker.abandon()
                self._worker = None
            self._emb_cache.clear()

    def _make_default_embedder(self):
        try:
            p = Path(self.ctx.dirs.cache) / MODEL_FILE
            return WeSpeakerOnnx(p)
        except Exception as e:  # noqa: BLE001
            self._backend_err = str(e)
            return None

    def _load(self) -> None:
        d = load_profile(self.path)
        with self._lock:
            if d is None:
                self._centroid = self._anchor = self._spread = None
                self._n = 0
                return
            self._centroid, self._anchor, self._spread, self._n = (
                d["centroid"], d["anchor"], d["spread"], d["n"])

    def _flush(self) -> None:
        with self._lock:
            if not (self._dirty and self.enrolled):
                return
            c, a, s, n = self._centroid, self._anchor, self._spread, self._n
            self._dirty = 0
        try:
            save_profile(self.path, c, a, s, n, getattr(self._embedder, "name", "?"))
        except Exception:
            self.counters["save_err"] += 1

    # -- bounded embedding ----------------------------------------------
    def _worker_get(self) -> _Worker:
        w = self._worker
        if w is not None and w.busy() and time.monotonic() - w.t_busy > STUCK_S:
            # a job has been running far past its budget: it is hung. Abandon the
            # daemon thread and start a fresh one so the feature recovers by itself.
            w.abandon()
            self._worker = w = None
            self.counters["worker_replaced"] += 1
        if w is None:
            self._worker = w = _Worker()
        return w

    def _embed_bounded(self, pcm: bytes):
        """Embedding or None (timeout, busy, error, no backend). Never raises."""
        emb = self._embedder
        if emb is None:
            self.counters["no_backend"] += 1
            return None
        pcm = pcm[-int(MAX_EMBED_S * BYTES_PER_SECOND):]
        fault = self.ctx.fault if self.ctx else None

        def job():
            if fault is not None:
                fault.hit("speaker.embed")
            return emb.embed(pcm)

        status, val = self._worker_get().call(job, self.timeout_s)
        if status != "ok":
            self.counters[status] += 1
            return None
        v = self._valid(val)
        if v is None:
            self.counters["bad_embedding"] += 1
        return v

    def _valid(self, v):
        np = _np()
        try:
            v = np.asarray(v, dtype=np.float32).reshape(-1)
        except Exception:
            return None
        if v.size < 8 or not np.isfinite(v).all() or float(np.linalg.norm(v)) < 1e-6:
            return None
        if self._centroid is not None and v.shape != self._centroid.shape:
            return None
        return _unit(v)

    # -- FeatureProvider ------------------------------------------------
    def similarity(self, pcm: bytes) -> Optional[float]:
        """Cosine similarity of `pcm` to the enrolled voice, or None (not enrolled, disabled, too
        short, backend busy or failing). For the barge-in fast path; bounded, never raises."""
        try:
            if not self.enabled or _np() is None or not self.enrolled:
                return None
            if len(pcm) < MIN_AUDIO_S * BYTES_PER_SECOND:
                return None
            e = self._embed_bounded(pcm)
            with self._lock:
                c = self._centroid
            if e is None or c is None:
                return None
            return float(cosine(e, c))
        except Exception:  # noqa: BLE001
            self.counters["similarity_err"] += 1
            return None

    def compute(self, ev: Evidence) -> FeatureSet:
        try:
            return self._compute(ev)
        except Exception:  # noqa: BLE001 - a feature must never break a decision
            self.counters["compute_err"] += 1
            return FeatureSet({})

    def _compute(self, ev: Evidence) -> FeatureSet:
        self.beat()
        if not self.enabled or _np() is None:
            return FeatureSet({})
        if not self.enrolled:
            return FeatureSet({"spk.enrolled": 0.0})
        vals = {"spk.enrolled": 1.0}
        pcm = ev.utt.pcm
        if len(pcm) < MIN_AUDIO_S * BYTES_PER_SECOND:
            self.counters["too_short"] += 1
            return FeatureSet(vals)
        e = self._embed_bounded(pcm)
        if e is None:
            return FeatureSet(vals)
        with self._lock:
            c = self._centroid
            if c is None:
                return FeatureSet(vals)
            sim = cosine(e, c)
            self._emb_cache[ev.utt.id] = e
            while len(self._emb_cache) > 16:
                self._emb_cache.popitem(last=False)
        reasons = []
        gap = self.soft_thr - sim
        if gap > 0 and self.required:
            # "listen to me only": a clearly different voice is pushed hard below the soft threshold,
            # so the fused score cannot be rescued by the wake word alone.
            vals["spk.sim"] = max(-1.0, self.soft_thr - REQUIRED_GAIN * gap)
        else:
            vals["spk.sim"] = sim
        if sim < self.soft_thr:
            reasons.append(Reason("spk_low", "speaker", -gap * (REQUIRED_GAIN if self.required else 1.0),
                                  f"sim={sim:.2f}"))
        elif sim > self.high_thr:
            reasons.append(Reason("spk_high", "speaker", sim - self.high_thr, f"sim={sim:.2f}"))
        return FeatureSet(vals, tuple(reasons))

    # -- enrollment -----------------------------------------------------
    def _build_profile(self, embs: list, reject: bool, min_keep: int):
        """-> (centroid, spread, kept, rejected) or None if fewer than min_keep survive."""
        np = _np()
        embs = [_unit(e) for e in embs]
        kept = list(range(len(embs)))
        rejected: list[int] = []
        if reject and len(embs) >= 3:
            cen = _unit(np.mean([embs[i] for i in kept], axis=0))
            for _ in range(3):  # iterate: a big outlier can drag the first centroid
                sims = [cosine(embs[i], cen) for i in range(len(embs))]
                new_kept = [i for i, s in enumerate(sims) if s >= OUTLIER_COS]
                if not new_kept or new_kept == kept:
                    break
                kept = new_kept
                cen = _unit(np.mean([embs[i] for i in kept], axis=0))
            rejected = [i for i in range(len(embs)) if i not in kept]
        if len(kept) < min_keep or not kept:
            return None
        cen = _unit(np.mean([embs[i] for i in kept], axis=0))
        spread = np.array([cosine(embs[i], cen) for i in kept], dtype=np.float32)
        return cen, spread, kept, rejected

    def _commit(self, cen, spread, n: int) -> None:
        with self._lock:
            self._centroid = cen.copy()
            self._anchor = cen.copy()
            self._spread = spread
            self._n = n
            self._dirty = 0
            self._emb_cache.clear()
        save_profile(self.path, cen, cen, spread, n, getattr(self._embedder, "name", "?"))

    def _embed_blocking(self, clips: Sequence[bytes]) -> list:
        """Enrollment is a user-driven batch: embed directly, no 150 ms bound."""
        if self._embedder is None:
            raise RuntimeError(self._backend_err or "speaker: no embedding backend")
        out = []
        w = _Worker()                       # private worker: a hung model can't hang the caller
        try:
            for pcm in clips:
                if len(pcm) < MIN_AUDIO_S * BYTES_PER_SECOND:
                    continue
                tail = pcm[-int(MAX_EMBED_S * BYTES_PER_SECOND):]
                status, val = w.call(lambda tail=tail: self._embedder.embed(tail), ENROLL_CLIP_S)
                if status == "err":
                    raise val
                if status != "ok":
                    raise RuntimeError(f"speaker: embedding {status}")
                v = self._valid(val)
                if v is not None:
                    out.append(v)
        finally:
            w.abandon()
        return out

    def enroll(self, clips: list) -> None:
        """Explicit enrollment: mean normalized embedding + per-clip spread, saved atomically.
        Clips shorter than 0.8 s are skipped; ValueError if nothing usable."""
        if _np() is None:
            raise RuntimeError("speaker: numpy not installed")
        embs = self._embed_blocking(clips)
        prof = self._build_profile(embs, reject=False, min_keep=1)
        if prof is None:
            raise ValueError("no usable enrollment clips (need >= 0.8 s each)")
        cen, spread, kept, _ = prof
        self._commit(cen, spread, len(kept))

    def note_acted(self, ev: Evidence, feats: Optional[dict] = None) -> None:
        """Call after an utterance was ACTed. With wake.text it joins the passive-enrollment
        pool, and (if spk.sim > 0.6) nudges the centroid 2% toward it, bounded by drift."""
        try:
            f = feats if feats is not None else ev.feats
            fs = {**ev.utt.feats, **ev.feats, **(f or {})}
            woke = bool(fs.get("wake.text")) or (ev.utt.ctx or {}).get("wake_text")
            if not woke:
                return
            if len(ev.utt.pcm) >= MIN_AUDIO_S * BYTES_PER_SECOND:
                with self._lock:
                    self._pool.append(bytes(ev.utt.pcm[-int(MAX_EMBED_S * BYTES_PER_SECOND):]))
            sim = fs.get("spk.sim")
            if sim is not None and sim > self.high_thr:
                self._adapt(ev.utt.id)
        except Exception:  # noqa: BLE001
            self.counters["note_err"] += 1

    def _adapt(self, utt_id: int) -> bool:
        np = _np()
        with self._lock:
            e = self._emb_cache.get(utt_id)
            if e is None or self._centroid is None:
                return False
            new = _unit((1.0 - ADAPT_RATE) * self._centroid + ADAPT_RATE * e)
            if cosine(new, self._anchor) < ADAPT_MAX_DRIFT:
                self.counters["adapt_clamped"] += 1
                return False
            self._centroid = new
            self._dirty += 1
            self.counters["adapted"] += 1
            flush = self._dirty >= 10
        if flush:
            self._flush()
        return True

    def enroll_from_log(self, n: int = 10, clips: Optional[Iterable[bytes]] = None, *,
                        min_clips: int = MIN_PASSIVE_CLIPS, force: bool = False) -> dict:
        """Self-enrollment from confirmed commands (ACTed with the wake word).
        Takes the latest n clips (default: the pool filled by note_acted, or `clips`),
        rejects outliers (cosine to centroid < 0.5), needs >= min_clips survivors.
        Refuses to overwrite an existing profile unless force. Returns a result dict."""
        if self.enrolled and not force:
            return {"ok": False, "reason": "already_enrolled", "used": 0, "rejected": 0}
        with self._lock:
            src = list(clips) if clips is not None else list(self._pool)
        src = src[-max(n, 1):]
        if len(src) < min_clips:
            return {"ok": False, "reason": "not_enough_clips", "used": 0,
                    "rejected": 0, "have": len(src)}
        try:
            embs = self._embed_blocking(src)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reason": f"backend: {e}", "used": 0, "rejected": 0}
        prof = self._build_profile(embs, reject=True, min_keep=min_clips)
        if prof is None:
            return {"ok": False, "reason": "too_many_outliers", "used": 0,
                    "rejected": max(0, len(embs) - min_clips + 1) if embs else 0}
        cen, spread, kept, rejected = prof
        self._commit(cen, spread, len(kept))
        return {"ok": True, "reason": "", "used": len(kept), "rejected": len(rejected)}

    def clear(self) -> None:
        """Forget the profile (memory and disk)."""
        with self._lock:
            self._centroid = self._anchor = self._spread = None
            self._n = 0
            self._dirty = 0
        try:
            self.path.unlink()
        except OSError:
            pass

    # -- health ---------------------------------------------------------
    def health(self) -> Health:
        if _np() is None:
            state, ok = "numpy not installed", True
        elif not self.enabled:
            state, ok = "disabled", True
        elif self._embedder is None:
            state, ok = f"no backend ({self._backend_err or 'not loaded'})", True
        elif not self.enrolled:
            state, ok = "not enrolled", True
        else:
            state, ok = "running", True
        if self._worker is not None and self._worker.busy():
            state += " (embed busy)"
        return Health(ok, state, self._last_beat, dict(self.counters))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _read_wav16k(path: str) -> bytes:
    import wave
    with wave.open(path, "rb") as w:
        if w.getframerate() != SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: need 16 kHz mono 16-bit wav")
        return w.readframes(w.getnframes())


def main(argv: Optional[list] = None) -> int:
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    from .core import Config, Dirs
    dirs = Dirs.default("win" if os.name == "nt" else "linux")
    ctx = Ctx.make(Config(), dirs=dirs)
    st = SpeakerStage(ctx=ctx)
    if cmd == "status":
        print({"enrolled": st.enrolled, "path": str(st.path), "deps": available()})
        return 0
    if cmd == "enroll" and len(argv) > 1:
        st.start(ctx)
        try:
            st.enroll([_read_wav16k(p) for p in argv[1:]])
        except Exception as e:  # noqa: BLE001
            print(f"enroll failed: {e}")
            return 1
        print("enrolled", st.path)
        return 0
    if cmd == "clear":
        st.clear()
        return 0
    print("usage: python -m voice.listening.speaker status | enroll a.wav b.wav ... | clear")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
