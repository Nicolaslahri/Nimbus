"""Optional ducking: lower other apps' volume while Nimbus speaks, restore it after.

Linux: pactl on PulseAudio/PipeWire sink-inputs, per-channel, so a user's balance survives. Windows: pycaw audio
sessions when installed (otherwise a no-op). Nimbus's own streams (our pid and the pw-play child) are never touched.
Every duck is recorded in a small state file, so a crash while ducked is undone by restore_stale() at next start,
and a watchdog restores on its own after MAX_DUCK_S.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from typing import Callable, Dict, List, Optional

WIN = sys.platform == "win32"
MAX_DUCK_S = 90.0


def _run(cmd: List[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def default_state_path() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "nimbus", "duck-state.json")


class Ducker:
    def __init__(self, level: float = 0.3, runner: Callable[[List[str]], str] = _run, state_path: Optional[str] = None,
                 own_pids: Callable[[], List[int]] = lambda: [], sessions=None, timer=threading.Timer):
        self.level = max(0.0, min(1.0, level))
        self._run = runner
        self.state_path = state_path or default_state_path()
        self._own_pids = own_pids
        self._sessions = sessions           # Windows: callable returning pycaw-like sessions; tests inject fakes
        self._timer_cls = timer
        self._saved: Dict[str, List[int]] = {}     # sink-input index -> original per-channel raw volumes
        self._win_saved: Dict[int, float] = {}     # session pid -> original scalar volume
        self._timer = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return bool(self._saved or self._win_saved)

    # -- public
    def duck(self) -> int:
        """Lower other apps. Idempotent. Returns how many streams were ducked."""
        with self._lock:
            if self.active:
                return len(self._saved) + len(self._win_saved)
            try:
                n = self._duck_win() if WIN or self._sessions else self._duck_pulse()
            except Exception:
                n = 0
            if n:
                self._write_state()
                self._timer = self._timer_cls(MAX_DUCK_S, self.restore)
                self._timer.daemon = True
                self._timer.start()
            return n

    def restore(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            saved, self._saved = self._saved, {}
            wsaved, self._win_saved = self._win_saved, {}
            for idx, vols in saved.items():
                self._run(["pactl", "set-sink-input-volume", idx] + [str(v) for v in vols])
            if wsaved:
                try:
                    for s in (self._sessions() if self._sessions else self._win_sessions()):
                        pid = s.ProcessId
                        if pid in wsaved:
                            s.SimpleAudioVolume.SetMasterVolume(wsaved[pid], None)
                except Exception:
                    pass
            self._clear_state()

    def restore_stale(self) -> None:
        """Undo a duck left by a crashed run (reads the state file)."""
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            return
        for idx, vols in (st.get("pulse") or {}).items():
            self._run(["pactl", "set-sink-input-volume", str(idx)] + [str(v) for v in vols])
        self._clear_state()

    # -- Linux
    def _duck_pulse(self) -> int:
        raw = self._run(["pactl", "--format=json", "list", "sink-inputs"])
        try:
            inputs = json.loads(raw) if raw else []
        except ValueError:
            return 0
        own = {os.getpid(), *self._own_pids()}
        n = 0
        for si in inputs:
            props = si.get("properties") or {}
            try:
                pid = int(props.get("application.process.id", -1))
            except (TypeError, ValueError):
                pid = -1
            if pid in own or props.get("application.name") in ("pw-play", "paplay", "Nimbus"):
                continue
            if si.get("corked") or si.get("mute"):
                continue
            vols = [int(v["value"]) for v in (si.get("volume") or {}).values() if "value" in v]
            if not vols:
                continue
            idx = str(si["index"])
            self._saved[idx] = vols
            self._run(["pactl", "set-sink-input-volume", idx] + [str(int(v * self.level)) for v in vols])
            n += 1
        return n

    # -- Windows (pycaw is optional)
    def _win_sessions(self):
        from pycaw.pycaw import AudioUtilities  # type: ignore
        return AudioUtilities.GetAllSessions()

    def _duck_win(self) -> int:
        own = {os.getpid(), *self._own_pids()}
        n = 0
        for s in (self._sessions() if self._sessions else self._win_sessions()):
            pid = getattr(s, "ProcessId", 0)
            if not pid or pid in own:
                continue
            vol = s.SimpleAudioVolume
            cur = vol.GetMasterVolume()
            self._win_saved[pid] = cur
            vol.SetMasterVolume(cur * self.level, None)
            n += 1
        return n

    # -- state file
    def _write_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"pulse": self._saved}, f)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _clear_state(self) -> None:
        try:
            os.remove(self.state_path)
        except OSError:
            pass
