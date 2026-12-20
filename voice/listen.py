# Listener for the Nimbus bar: a thin shell over the listening v2 pipeline (voice/listening/).
# Run by the bar (shell/shell.qml on Linux, windows/bar.py on Windows); talks JSON lines on stdin/stdout.
#
# stdin, one command per line (the old ones first, then the additive ones):
#   start | stop | cancel | auto on | auto off | quit
#   tts_start <text> | tts_end            Nimbus starts / stops speaking (so it never answers itself, and "stop" interrupts)
#   task running|idle                     a task is running (a stray TV line must not replace it)
#   mute <secs> | unmute                  "stop listening for 10 minutes" (secs 0 = until unmute)
#   why [n]                               why was the n-th most recent thing ignored?
#   listen_only on|off                    "listen to me only" (voice enrollment the first time)
#   enroll | enroll cancel                learn the user's voice
#   privacy on|off | feedback ignored|wrong | status
# stdout JSON lines: {"ready":true} {"level":0..1} {"partial":"..."} {"final":"..."} {"error":"..."}
#   always-on ("auto on"): {"speaking":true|false} marks an utterance in progress, {"heard":"...","secs":1.8,...}
#   is one thing said to Nimbus. Additive keys (old shells ignore them):
#   {"lstate":{"state":"listening|hearing|thinking|followup|speaking|working|muted|call|privacy|...","strict":..,"only_me":..,"until":..}}
#   {"ignored":"text","kind":"media|echo|call|other|voice|noise|partial|not_me","label":"TV audio","reason":"..."}
#   {"why":"explanation","text":"...","kind":..,"label":..}  {"enroll":{"state":"start|clip|done|failed","have":1,"need":3}}
#
# Engines. v2 is the default. NIMBUS_LISTEN=legacy forces the old single-file loop (voice/listen_legacy.py). v2 also
# falls back to it by itself when it cannot import or build, or when it has crashed 3 times in 2 minutes.
# Setup-screen additions ({"cmd":"meter"|"mic"|"reload"}, voice_status/level/mic_error lines): voice/setup_link.py.
# Audio: parec from the default PipeWire source on Linux, the sounddevice package on Windows; 16 kHz mono s16le.
import json
import os
import runpy
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # setup_link and win_mic sit next to this file
import setup_link  # noqa: E402
LEGACY = os.path.join(HERE, "listen_legacy.py")
WIN = sys.platform == "win32"
CRASH_WINDOW_S = 120.0
CRASH_LIMIT = 3
STABLE_S = 30.0


def _cache_dir() -> str:
    if os.environ.get("NIMBUS_DATA", "").strip():  # a separate install (docs/WINDOWS.md)
        return os.path.abspath(os.path.expanduser(os.environ["NIMBUS_DATA"]))
    if WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nimbus")
    return os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))


MARK = os.path.join(_cache_dir(), "nimbus-listen-starts.json")


def _note(msg: str) -> None:
    try:
        sys.stderr.write(f"[nimbus-listen] {msg}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def _say(**kw) -> None:
    try:
        sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass


def _starts() -> list:
    try:
        with open(MARK, encoding="utf-8") as f:
            v = json.load(f)
        return [float(t) for t in v if isinstance(t, (int, float))]
    except Exception:  # noqa: BLE001
        return []


def _write_starts(v: list) -> None:
    try:
        os.makedirs(os.path.dirname(MARK), exist_ok=True)
        tmp = MARK + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(v, f)
        os.replace(tmp, MARK)
    except Exception:  # noqa: BLE001
        pass


def crash_loop(now: float, starts: list) -> bool:
    """True when v2 was started CRASH_LIMIT times within CRASH_WINDOW_S without ever staying up STABLE_S."""
    return len([t for t in starts if now - t < CRASH_WINDOW_S]) >= CRASH_LIMIT


def choose_engine(env=None, now=None, starts=None) -> str:
    env = os.environ if env is None else env
    want = (env.get("NIMBUS_LISTEN") or "v2").strip().lower()
    if want in ("legacy", "old", "v1"):
        return "legacy"
    now = time.time() if now is None else now
    if crash_loop(now, _starts() if starts is None else starts):
        return "legacy"
    return "v2"


def _mark_stable_later() -> None:
    def clear() -> None:
        time.sleep(STABLE_S)
        _write_starts([])   # it stayed up: earlier starts no longer count as a crash loop
    threading.Thread(target=clear, name="nimbus-listen-stable", daemon=True).start()


def run_legacy(why: str) -> None:
    _note(f"using the legacy listener ({why})")
    sys.stdout = setup_link.protocol_stdout()  # the engines swap sys.stdout; the legacy loop wants the real one
    runpy.run_path(LEGACY, run_name="__main__")
    sys.exit(0)


def _clean_exit_clears_marker() -> None:
    """A normal quit (exit code 0) is not a crash: forget this start. pipeline.main() ends in os._exit."""
    real = os._exit

    def _exit(code=0):
        if code == 0:
            _write_starts([])
        real(code)
    os._exit = _exit


def run_v2() -> int:
    _clean_exit_clears_marker()
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from voice.listening import pipeline  # noqa: WPS433  (late: a broken v2 must still reach the fallback)
    return pipeline.main()


def main() -> None:
    if WIN:  # the bar reads our output as UTF-8; the Windows default code page would break Hindi
        for s in (sys.stdin, sys.stdout):
            try:
                s.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
    try:
        setup_link.install()   # voice_status, level meter, mic choice for the setup wizard (never stops the listener)
    except Exception as e:  # noqa: BLE001
        _note(f"setup link not installed: {type(e).__name__}: {e}")
    engine = choose_engine()
    if engine == "legacy":
        why = "NIMBUS_LISTEN=legacy" if (os.environ.get("NIMBUS_LISTEN", "").lower() in ("legacy", "old", "v1")) \
            else "v2 crashed repeatedly"
        run_legacy(why)
        return
    starts = [t for t in _starts() if time.time() - t < CRASH_WINDOW_S] + [time.time()]
    _write_starts(starts)
    _mark_stable_later()
    try:
        code = run_v2()          # pipeline.main() ends the process itself (os._exit); this is for a plain return
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001  (import/build failure: never leave the bar deaf)
        _note(f"v2 failed to start: {type(e).__name__}: {e}")
        run_legacy(f"v2 failed to start: {type(e).__name__}")
        return
    sys.exit(code or 0)


if __name__ == "__main__":
    main()
