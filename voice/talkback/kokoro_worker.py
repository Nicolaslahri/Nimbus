"""Kokoro worker: runs Kokoro in a Python that has torch, for a daemon whose own Python does not.

Started by engines.KokoroWorkerEngine with the venv's python. Speaks JSON lines: one JSON object per line on
stdin (commands) and on stdout (events). Nothing else may touch stdout, so the real stdout is kept for the protocol
and fd 1 is pointed at stderr before any library is imported.

  commands  {"cmd": "ping"}
            {"cmd": "warm"}                                    load the model now
            {"cmd": "synth", "id": n, "text": s, "voice": "atlas", "speed": 1.0}
            {"cmd": "stop", "upto": n}                         barge-in: jobs with id <= n: cut the synthesis in progress, drop the queue
            {"cmd": "quit"}
  events    {"ev": "ready"}                                    imports done, commands accepted
            {"ev": "pong"}
            {"ev": "loaded", "device": "cuda"}                 reply to warm (or {"ev": "error", "id": 0, "error": s})
            {"ev": "chunk", "id": n, "rate": 24000, "pcm": base64 of mono s16le}
            {"ev": "done", "id": n, "cancelled": bool}
            {"ev": "error", "id": n, "error": s}

NIMBUS_KOKORO_FAKE=1 swaps the model for a short tone, so the protocol can be tested with no torch (tests only).
"""
from __future__ import annotations

import base64
import json
import os
import queue
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    out_lock = threading.Lock()

    def send(**ev) -> None:
        line = json.dumps(ev, separators=(",", ":"))
        with out_lock:
            out.write(line + "\n")
            out.flush()

    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from voice.talkback import engines
    from voice.talkback.core import Audio, EngineUnavailable, get_voice

    if os.environ.get("NIMBUS_KOKORO_FAKE") == "1":
        import math
        import struct

        class Fake(engines.KokoroEngine):
            def available(self): return True
            def warmup(self): self.device = "fake"; self._model = object()
            def stream(self, text, voice, speed):
                self._cancel.clear()
                for part in range(3):
                    if self._cancel.is_set():
                        return
                    n = 2400
                    pcm = struct.pack("<%dh" % n, *(int(8000 * math.sin(i / 20.0)) for i in range(n)))
                    yield Audio(pcm, engines.KOKORO_RATE)
                    if os.environ.get("NIMBUS_KOKORO_FAKE_SLOW"):
                        self._cancel.wait(0.3)
        engine = Fake()
    else:
        engine = engines.KokoroEngine(device=os.environ.get("NIMBUS_KOKORO_DEVICE") or None)

    jobs: "queue.Queue[dict]" = queue.Queue()
    stop_mark = [0]          # jobs with an id up to this were cancelled (a stop can arrive before the job starts)
    warm_lock = threading.Lock()

    def warm(id_: int = 0) -> bool:
        with warm_lock:
            try:
                engine.warmup()
            except Exception as e:  # noqa: BLE001
                send(ev="error", id=id_, error=f"could not load Kokoro: {e}")
                return False
        return True

    def synth_loop() -> None:
        while True:
            job = jobs.get()
            if job is None:
                return
            jid = int(job.get("id", 0))
            if jid <= stop_mark[0]:
                send(ev="done", id=jid, cancelled=True)
                continue
            try:
                if getattr(engine, "_model", None) is None and not warm(jid):
                    send(ev="done", id=jid, cancelled=True)
                    continue
                cancelled = False
                for a in engine.stream(str(job.get("text", "")), get_voice(job.get("voice")), float(job.get("speed") or 1.0)):
                    if jid <= stop_mark[0]:
                        cancelled = True
                        break
                    send(ev="chunk", id=jid, rate=a.rate, pcm=base64.b64encode(a.pcm).decode("ascii"))
                send(ev="done", id=jid, cancelled=cancelled or jid <= stop_mark[0])
            except Exception as e:  # noqa: BLE001
                send(ev="error", id=jid, error=f"{e.__class__.__name__}: {e}")
                send(ev="done", id=jid, cancelled=True)

    threading.Thread(target=synth_loop, name="kokoro-synth", daemon=True).start()
    send(ev="ready")
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            c = json.loads(raw)
        except ValueError:
            continue
        cmd = c.get("cmd") if isinstance(c, dict) else None
        if cmd == "ping":
            send(ev="pong")
        elif cmd == "warm":
            threading.Thread(target=lambda: warm() and send(ev="loaded", device=str(getattr(engine, "device", "") or "")),
                             daemon=True).start()
        elif cmd == "synth":
            jobs.put(c)
        elif cmd == "stop":
            stop_mark[0] = max(stop_mark[0], int(c.get("upto") or 0))
            engine.cancel()
        elif cmd == "quit":
            break
    jobs.put(None)
    try:
        engine.close()
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
