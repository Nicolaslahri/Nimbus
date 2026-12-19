"""System text-to-speech for read_along: spd-say/espeak-ng (Linux), say (macOS), SAPI through PowerShell (Windows).
speak(text, rate) starts speech and returns a handle at once; handle.wait(timeout), handle.cancel(). No network, no model."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys


class SpeechHandle:
    def __init__(self, proc: subprocess.Popen | None) -> None:
        self.proc = proc

    def wait(self, timeout: float | None = None) -> bool:
        if self.proc is None:
            return True
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def cancel(self) -> None:
        p = self.proc
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=1)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass


def _argv(text: str, rate: float) -> list[str] | None:
    rate = max(0.5, min(2.5, float(rate or 1.0)))
    if sys.platform == "win32":
        ps = ("Add-Type -AssemblyName System.Speech;$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
              f"$s.Rate={max(-10, min(10, round((rate - 1) * 8)))};$s.Speak([Console]::In.ReadToEnd())")
        return ["powershell", "-NoProfile", "-Command", ps]
    if sys.platform == "darwin" and shutil.which("say"):
        return ["say", "-r", str(int(175 * rate)), text]
    if shutil.which("espeak-ng"):
        return ["espeak-ng", "-s", str(int(160 * rate)), text]
    if shutil.which("espeak"):
        return ["espeak", "-s", str(int(160 * rate)), text]
    if shutil.which("spd-say"):
        return ["spd-say", "-w", "-r", str(max(-100, min(100, int((rate - 1) * 100)))), text]
    return None


def available() -> bool:
    return _argv("x", 1.0) is not None


def speak(text: str, rate: float = 1.0) -> SpeechHandle:
    argv = _argv(text, rate)
    if argv is None:
        raise RuntimeError("no text-to-speech engine found (install espeak-ng or speech-dispatcher)")
    stdin = subprocess.PIPE if sys.platform == "win32" else subprocess.DEVNULL
    p = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sys.platform == "win32" and p.stdin:
        try:
            p.stdin.write(text.encode("utf-8"))
            p.stdin.close()
        except Exception:  # noqa: BLE001
            pass
    return SpeechHandle(p)


def page_hooks(bridge):
    """get_paragraphs / scroll_to for read_along through the extension: ops page_paragraphs and scroll_paragraph."""
    def get_paragraphs() -> list[str]:
        r = bridge.call("page_paragraphs", timeout=8)
        return list((r or {}).get("paragraphs") or [])

    def scroll_to(i: int) -> None:
        bridge.call("scroll_paragraph", index=int(i), timeout=4)

    return get_paragraphs, scroll_to
