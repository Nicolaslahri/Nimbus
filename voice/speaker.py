"""Optional local speaker matching. Keep only a normalized profile, never recordings."""
from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import threading

import numpy as np


def profile_path():
    root = (os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") if sys.platform == "win32" else (
        os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return Path(root) / "nimbus" / "speaker.npy"


class Encoder:
    """Chatterbox's small voice encoder, separate from its speech generation model."""
    def __init__(self, download=False):
        import torch
        from faster_whisper.feature_extractor import FeatureExtractor
        from huggingface_hub import hf_hub_download
        path = hf_hub_download("ResembleAI/chatterbox", "ve.pt",
                               revision="5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18",
                               local_files_only=not download)
        state = torch.load(path, weights_only=True, map_location="cpu")
        self.torch = torch
        torch.set_num_threads(1)
        self.network = torch.nn.LSTM(40, 256, 3, batch_first=True).eval()
        self.projection = torch.nn.Linear(256, 256).eval()
        for prefix, module in (("lstm.", self.network), ("proj.", self.projection)):
            module.load_state_dict({k[len(prefix):]: v for k, v in state.items() if k.startswith(prefix)})
        self.mel = torch.tensor(FeatureExtractor.get_mel_filters(16000, 400, 40), dtype=torch.float32)
        self.window = torch.hann_window(400)

    def __call__(self, audio):
        torch = self.torch
        with torch.inference_mode():
            x = torch.tensor(audio)
            spec = torch.stft(x, 400, hop_length=160, window=self.window, return_complex=True)
            mel = (self.mel @ spec.abs().square()).T
            if len(mel) < 160:
                mel = mel.repeat((160 // len(mel) + 1, 1))
            frames = mel.unfold(0, 160, 80).transpose(1, 2)
            _, (hidden, _) = self.network(frames)
            vectors = torch.nn.functional.normalize(self.projection(hidden[-1]).relu(), dim=1)
            return torch.nn.functional.normalize(vectors.mean(0), dim=0).numpy()


class Profile:
    def __init__(self, notify, path=None):
        self.path = path or profile_path()
        self.notify = notify
        self.encoder = None
        self.vector = None
        self.lock = threading.Lock()
        self.enrolling = False
        self.busy = False
        self.samples = []
        self.generation = 0
        self.failed = False

    def load(self):
        if not self.path.exists():
            return
        try:
            self.encoder = Encoder()
            self.vector = np.load(self.path, allow_pickle=False)
            if self.vector.shape != (256,) or not np.isfinite(self.vector).all():
                raise ValueError("invalid profile")
            self.notify(profile="active")
        except Exception:
            self.failed = True  # Never silently disable a configured speaker check.
            self.notify(profile="unavailable")

    def command(self, cmd):
        with self.lock:
            self.generation += 1
            self.enrolling = False
            self.busy = cmd == "enroll"
            self.samples.clear()
            if cmd == "forget":
                try:
                    self.path.unlink(missing_ok=True)
                except OSError:
                    self.failed = True
                    self.notify(profile="unavailable")
                    return
                self.vector = None
                self.failed = False
            if cmd == "enroll":
                self.notify(profile="loading")
                threading.Thread(target=self._prepare, args=(self.generation,), daemon=True).start()
            else:
                self.notify(profile="unavailable" if self.failed else "active" if self.vector is not None else "off")

    def _prepare(self, generation):
        try:
            if importlib.util.find_spec("torch") is None:
                # Only an explicit Download & enroll action may install the CPU runtime.
                if sys.prefix == sys.base_prefix:
                    raise ImportError("voice enrollment requires a virtual environment")
                subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                                "--index-url", "https://download.pytorch.org/whl/cpu", "torch>=2.6"],
                               check=True, stdout=sys.stderr, timeout=600)
                importlib.invalidate_caches()
            encoder = self.encoder or Encoder(download=True)
        except Exception as error:
            with self.lock:
                if generation == self.generation:
                    self.busy = False
                    self.generation += 1
                    self.notify(profile="setup" if isinstance(error, ImportError) else "download failed")
            return
        with self.lock:
            if generation == self.generation:
                self.encoder = encoder
                self.enrolling = True
                self.notify(profile="recording", progress=0)

    def collect(self, frame, speech):
        """Called only during intentional enrollment. Capture must keep draining."""
        with self.lock:
            if not self.enrolling:
                return
            if speech:
                self.samples.append(frame)
            if len(self.samples) == 500:  # 16 voiced seconds, ten 1.6 s windows
                audio = np.concatenate(self.samples)
                self.samples.clear()
                self.enrolling = False
                self.notify(profile="saving")
                threading.Thread(target=self._save, args=(audio, self.generation), daemon=True).start()
            elif speech and len(self.samples) % 25 == 0:
                self.notify(profile="recording", progress=len(self.samples) // 5)

    def _save(self, audio, generation):
        tmp = None
        try:
            vector = self.encoder(audio)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                tmp = Path(f.name)
                np.save(f, vector, allow_pickle=False)
            with self.lock:
                if self.generation != generation:
                    return
                os.replace(tmp, self.path)
                self.vector = vector
                self.busy = False
                self.failed = False
                self.generation += 1
                self.notify(profile="active")
        except Exception:
            with self.lock:
                if generation == self.generation:
                    self.busy = False
                    self.generation += 1
                    self.notify(profile="save failed")
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)

    def matches(self, audio):
        if self.failed or self.busy:
            return False
        vector = self.vector
        if vector is None:
            return True
        return float(self.encoder(audio) @ vector) >= 0.68
