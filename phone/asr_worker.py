"""Transcribe phone clips in the voice environment.

On Linux the daemon runs on the system python3 and faster-whisper lives in the voice venv (the one the bar starts
voice/listen.py with), so the daemon cannot load the model itself. phone/audio.py starts this file with the venv's
python once and keeps it: one JSON request per line on stdin ({"path", "language"}), one JSON answer per line on
stdout ({"text"} or {"error"}). The model loads on the first request and stays loaded.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def main() -> int:
    from phone import audio  # noqa: PLC0415  (same model choice and decoding as the in-process path)
    out = sys.stdout
    sys.stdout = sys.stderr   # anything the libraries print must not break the line protocol
    for line in sys.stdin:
        try:
            req = json.loads(line)
            text = audio.whisper_transcribe(str(req["path"]), str(req.get("language") or ""), local=True)
            ans = {"text": text}
        except audio.AudioError as e:
            ans = {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            ans = {"error": f"Speech model failed ({e.__class__.__name__})"}
        out.write(json.dumps(ans) + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
