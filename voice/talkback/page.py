"""What Settings > Voice shows: the engines and voices Talkback really has on this computer, and the voice download.

`describe(raw)` is a pure look at the machine (python packages, files on disk, speech programs): it loads no model
and imports no audio library, so it is cheap to call on every settings change. The result is the `tts` event the
page reads:

  engine      "auto" | "kokoro" | "pocket" | "system"      what the user chose
  voice       the voice id (Talkback voice, or the system voice's own name when a system engine speaks)
  rate        speech speed, 0.5 to 2
  replies     Talkback is on (the "Speak replies" switch)
  active      the engine id that would speak right now; "" only when none can (then the page warns)
  engines     [{id, name, available, online}]
  voices      [{id, name, style}] of the active engine (the chosen engine when nothing is active)
  voices_dir  where Piper voices go
  hint        a plain sentence about what is missing
  download    {needed, available, mb, state: idle|running|done|error, percent, stage, error}
"""
from __future__ import annotations

import importlib.util
import sys
from typing import Callable, Dict, List, Optional

from . import engines as _engines
from . import system
from .core import TalkbackConfig, VOICES, get_voice, list_voices

DOWNLOAD_MB = 350          # Kokoro weights (about 330 MB) plus the voice files
ENGINE_CHOICES = ("auto", "kokoro", "pocket", "system")
KOKORO_NAME = "Kokoro (neural voices)"
POCKET_NAME = "Pocket TTS (CPU)"


def _has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def kokoro_state() -> Dict[str, bool]:
    """installed = the python packages are there; downloaded = the voices are on disk; hub = the download can run."""
    k = _engines.KokoroEngine()
    wanted = [v for v in VOICES.values() if v.engine == "kokoro"]
    return {"installed": k.available(), "downloaded": k.is_downloaded(wanted), "hub": _has("huggingface_hub")}


def system_label(kinds: List[str]) -> str:
    return " / ".join(system.LABELS[k] for k in kinds) if kinds else "System voices"


def describe(raw: dict, download: Optional[dict] = None) -> dict:
    cfg = TalkbackConfig.from_dict({**(raw or {}), "enabled": (raw or {}).get("enabled") is True})
    choice = cfg.engine if cfg.engine in ENGINE_CHOICES else "auto"
    ks = kokoro_state()
    kinds = system.available_kinds()
    pocket = _has("pocket_tts")
    online = (raw or {}).get("online") if isinstance((raw or {}).get("online"), dict) else {}

    usable = {"kokoro": ks["installed"] and ks["downloaded"], "pocket": pocket, "system": bool(kinds)}
    order = [e for e in ("kokoro", "pocket", "system") if usable[e]]
    if choice == "auto":
        active = order[0] if order else ""
    else:
        active = choice if usable.get(choice) else ""

    engines: List[dict] = [{"id": "auto", "name": "Automatic", "available": bool(order), "online": False},
                           {"id": "kokoro", "name": KOKORO_NAME, "available": ks["installed"], "online": False},
                           {"id": "pocket", "name": POCKET_NAME, "available": pocket, "online": False},
                           {"id": "system", "name": system_label(kinds), "available": bool(kinds), "online": False}]
    for eid, name in (("edge", "Edge voices (online)"), ("openai", "OpenAI voices (online)")):
        if online.get(eid):
            engines.append({"id": eid, "name": name, "available": True, "online": True})

    needs_download = ks["installed"] and not ks["downloaded"] and choice in ("auto", "kokoro")
    shown = active or (choice if choice != "auto" else "kokoro" if ks["installed"] else "system" if kinds else "")
    sys_voice = str(raw.get("system_voice") or "") if raw else ""
    voices: List[dict] = []
    voice = cfg.voice
    if shown == "kokoro":
        voices = [{"id": v.id, "name": v.name, "style": v.style} for v in list_voices() if v.engine == "kokoro"]
    elif shown == "pocket":
        voices = [{"id": "alba", "name": "Alba", "style": "CPU voice"}]
        voice = "alba"
    elif shown == "system" and kinds:
        kind = system.pick_kind(str(raw.get("system_engine") or ""))
        names = system.voice_names(kind)
        voices = [{"id": n, "name": n, "style": ""} for n in names[:80]]
        voice = sys_voice if sys_voice in names else system.default_voice(kind)

    dl = dict(download or {})
    dl.setdefault("state", "idle")
    download_out = {"needed": needs_download, "available": ks["hub"], "mb": DOWNLOAD_MB, "state": dl["state"],
                    "percent": int(dl.get("percent") or 0), "stage": str(dl.get("stage") or ""), "error": str(dl.get("error") or "")}

    return {"engine": choice, "voice": voice, "rate": cfg.speed, "replies": cfg.enabled, "volume": cfg.volume,
            "active": active, "engines": engines, "voices": voices, "voices_dir": system.voices_dir(),
            "hint": hint(choice, ks, kinds, pocket, needs_download), "download": download_out}


def hint(choice: str, ks: dict, kinds: List[str], pocket: bool, needs_download: bool) -> str:
    """One plain sentence on what to do when nothing can speak; "" when something can."""
    if needs_download:
        return f"The voices are not downloaded yet. Download them here (about {DOWNLOAD_MB} MB, once)."
    if choice == "system" and not kinds:
        return "No system speech program found. Install espeak-ng, or Piper with a voice in the voices folder."
    if choice == "pocket" and not pocket:
        return "Pocket TTS is not installed. Run: pip install pocket-tts, or choose Automatic."
    if ks["downloaded"] and not ks["installed"] and choice in ("auto", "kokoro") and not kinds and not pocket:
        return ("The Kokoro voices are downloaded, but the kokoro Python package is missing in the Python Nimbus runs in. "
                "Run: pip install kokoro soundfile (and install espeak-ng).")
    if choice == "kokoro" and not ks["installed"]:
        return "Kokoro is not installed. Run: pip install kokoro soundfile (and install espeak-ng), or choose Automatic."
    if choice == "auto" and not (ks["installed"] and ks["downloaded"]) and not pocket and not kinds:
        return ("No speech engine is installed. For Nimbus's own voices run: pip install kokoro soundfile "
                "(and install espeak-ng). Or install espeak-ng alone for a plain voice.")
    return ""


def download_voices(progress: Callable[[str, int], None], voices=None) -> None:
    """Fetch Kokoro's weights and the voice files from the official Hugging Face repo Talkback already uses
    (hexgrad/Kokoro-82M). Blocking: call it off the main thread. Raises EngineUnavailable on failure."""
    wanted = voices or [v for v in VOICES.values() if v.engine == "kokoro"]
    _engines.KokoroEngine().download(wanted, progress)
