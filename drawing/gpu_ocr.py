"""GPU screen reading: a warm RapidOCR worker (drawing/gpu_ocr_worker.py) in a venv that has onnxruntime-gpu.

Linux: the daemon is on the system python and the GPU libraries are in ~/.local/share/nimbus/ocr-venv (CUDA).
Windows: the daemon's own python holds onnxruntime-directml + rapidocr (windows/requirements-ocr.txt).
The worker starts in the background at boot and loads once; until it says ready, and whenever it is missing or
broke, read() returns None and the caller uses tesseract as before. Nothing here ever raises into a command.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
LOAD_TIMEOUT = 180.0     # the first load compiles/loads the CUDA kernels
RETRY_AFTER = 60.0       # after a crash or failed load, do not respawn more often than this


def ocr_python() -> str | None:
    """The python that has the GPU OCR libraries: NIMBUS_OCR_VENV, the Nimbus OCR venv, or this python (Windows)."""
    win = os.name == "nt"
    for d in (os.environ.get("NIMBUS_OCR_VENV", ""), os.path.expanduser("~/.local/share/nimbus/ocr-venv")):
        exe = os.path.join(d, "Scripts" if win else "bin", "python.exe" if win else "python") if d else ""
        if exe and os.path.isfile(exe):
            return exe
    if importlib.util.find_spec("rapidocr_onnxruntime") and importlib.util.find_spec("onnxruntime"):
        exe = sys.executable
        if win and exe.lower().endswith("pythonw.exe"):
            alt = exe[:-len("pythonw.exe")] + "python.exe"
            exe = alt if os.path.isfile(alt) else exe
        return exe
    return None


class GpuOcr:
    def __init__(self, exe: str | None = None) -> None:
        self.exe = exe
        self.p: subprocess.Popen | None = None
        self.state = "idle"          # idle | loading | ready | failed
        self.provider = ""
        self.last_fail = 0.0
        self.lock = threading.Lock()  # one image at a time on the worker
        self._start_lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self.state == "ready" and self.p is not None and self.p.poll() is None

    def _readline(self, timeout: float) -> str:
        box: dict = {}
        p = self.p
        t = threading.Thread(target=lambda: box.__setitem__("line", p.stdout.readline()), daemon=True)
        t.start()
        t.join(timeout)
        return box.get("line") or ""

    def _launch(self) -> None:
        exe = self.exe or ocr_python()
        if not exe or os.environ.get("NIMBUS_GPU_OCR", "1") == "0":
            self.state = "failed"
            self.last_fail = time.time() + 3600   # nothing to start: do not look again for an hour
            return
        self.state = "loading"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self.p = subprocess.Popen([exe, os.path.join(_HERE, "gpu_ocr_worker.py")], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                      cwd=os.path.join(_HERE, ".."), creationflags=flags)
            ans = json.loads(self._readline(LOAD_TIMEOUT) or "{}")
        except (OSError, ValueError):
            ans = {}
        if ans.get("ready") and ans.get("gpu"):
            self.provider, self.state = str(ans.get("provider") or "gpu"), "ready"
        else:       # no usable GPU provider (or it crashed): tesseract is as fast as a CPU run of these models
            self.kill()
            self.state, self.last_fail = "failed", time.time()

    def kill(self) -> None:
        p, self.p = self.p, None
        if p:
            try:
                p.kill()
            except OSError:
                pass

    def start(self, block: bool = False) -> None:
        """Begin loading in the background (cheap to call again). block=True waits for the load, for tests/bench."""
        with self._start_lock:
            if self.state == "loading" or self.ready:
                return
            if self.state == "failed" and time.time() - self.last_fail < RETRY_AFTER:
                return
            self.state = "loading"
        t = threading.Thread(target=self._launch, daemon=True, name="gpu-ocr-load")
        t.start()
        if block:
            t.join(LOAD_TIMEOUT + 5)

    def read(self, path: str, timeout: float = 8.0) -> list | None:
        """[[quad, text, conf], ...] in image pixels, or None when the GPU worker cannot answer right now."""
        if not self.ready:      # loading, never started (warm() starts it at boot) or failed: caller falls back
            return None
        if not self.lock.acquire(timeout=timeout):
            return None
        try:
            self.p.stdin.write(json.dumps({"path": path}) + "\n")
            self.p.stdin.flush()
            line = self._readline(timeout)
            if not line:
                raise OSError("no answer")
            ans = json.loads(line)
        except (OSError, ValueError, AttributeError):
            self.kill()
            self.state, self.last_fail = "failed", time.time()
            return None
        finally:
            self.lock.release()
        if "error" in ans:
            return None
        self.last_ms = ans.get("ms", 0)
        return ans.get("lines") or []

    last_ms = 0


_engine: GpuOcr | None = None
_engine_lock = threading.Lock()


def engine() -> GpuOcr:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = GpuOcr()
        return _engine


def warm() -> bool:
    """Start loading the model in the background at boot. False when this machine has no GPU OCR set up."""
    if os.environ.get("NIMBUS_GPU_OCR", "1") == "0" or not ocr_python():
        return False
    engine().start()
    return True
