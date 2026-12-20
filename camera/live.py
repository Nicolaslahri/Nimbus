"""Starting and stopping camera features from Settings, the same way their voice phrases do.

A switch in Settings only records consent. Features that are meant to keep running (gestures, presence pause, posture
coach) are started right after the user switches them on, and stopped when they switch them off; the others say how to
start them by voice. Starting runs the feature's own spec.run() with the router's context and the feature's own phrase,
which is exactly what the voice path does after its consent and kill-switch checks. Nothing here opens a camera by
itself: spec.run() takes a lease, and the broker refuses one without consent or while the kill switch is tripped.
"""
import dataclasses
import threading

from . import consent, kill, wanted
from . import features as feat
from .errors import CameraError

# id -> (how: what to say, start phrase or None, stop phrase or None, keeps running by design)
# The phrases are checked against the real feature specs in tests/test_camera_settings_live.py.
TABLE = {
    "gesture-keys": ("enable gestures", "enable gestures", "gestures off", True),
    "presence-pause": ("pause when I leave", "pause when I leave", "stop watching", True),
    "posture-coach": ("start posture coach", "start posture coach", "stop posture coach", True),
    "air-draw": ("air draw", "air draw", "stop air draw", False),
    "call-check": ("check my camera", "check my camera", "stop preview", False),
    "look-at-this": ("what am I holding", "what am I holding", None, False),
    "doc-scan": ("scan this", "scan this", None, False),
    "lens-translate": ("translate this", None, None, False),
    "sketch-to-ui": ("turn this sketch into a web page", None, None, False),
    "reframe-track": ("track my face in a video file", None, None, False),
    "maker-helper": ("start a build session", None, None, False),
}
START_WAIT_S = 5.0
_result_sink = None

# Continuous features that could not be brought back at boot (the start failed). They stay granted but wait for the user's
# Start button, a voice phrase or "resume camera". A feature that was on when Nimbus stopped does not wait here: boot starts
# it again by itself (camera/wanted.py), because a switch the user flipped on stays on.
_paused: list = []
_paused_lock = threading.Lock()


def set_paused(ids) -> None:
    with _paused_lock:
        _paused[:] = list(dict.fromkeys(ids))


def paused_ids() -> list:
    with _paused_lock:
        return list(_paused)


def is_paused(fid: str) -> bool:
    with _paused_lock:
        return fid in _paused


def clear_paused(fid: str | None = None) -> None:
    with _paused_lock:
        if fid is None:
            _paused.clear()
        elif fid in _paused:
            _paused.remove(fid)


def _want(fid: str) -> None:
    """The user started this continuous feature: after a restart it comes back on by itself (router.boot)."""
    if is_continuous(fid):
        try:
            wanted.add(fid)
        except OSError:
            pass


def _unwant(fid: str) -> None:
    try:
        wanted.remove(fid)
    except OSError:
        pass


def holds_lease(fid: str) -> bool:
    try:
        return any(l["feature_id"] == fid for l in _broker().active_leases(block_s=0.25))
    except Exception:  # noqa: BLE001
        return False


def sync_wanted(fid: str) -> None:
    """After a feature ran from its own voice phrase (start, stop, status...): it is wanted exactly while it runs."""
    if not is_continuous(fid):
        return
    if thread_alive(fid) and holds_lease(fid):
        _want(fid)
    else:
        _unwant(fid)


LEASE_END_GRACE_S = 2.0
_starting: set = set()   # features whose _start is in flight (their thread may not exist yet)


def _unwant_if_gone(fid: str) -> None:
    if fid in _starting or thread_alive(fid):
        return
    _unwant(fid)


def _on_lease_event(ev: dict) -> None:
    """Broker observer (called under the broker lock: quick, never calls back into the broker). A continuous feature whose
    lease ended for any reason but the daemon shutting down is no longer wanted when it is really gone: the user took the
    permission back or switched the camera off ("no consent", "killed": at once), or it stopped (the user's stop, the
    posture coach 2 h limit, a crash, a lost camera: checked LEASE_END_GRACE_S later, once its loop has had time to end).
    A lease that closes while the feature keeps running (presence pause lets go of the camera during a call and takes it
    again) leaves it wanted. A shutdown (SIGTERM, restart, update) ends leases with reason "shutdown" and keeps the set."""
    fid = str(ev.get("feature_id"))
    if ev.get("event") != "close" or ev.get("reason") == "shutdown" or not is_continuous(fid):
        return
    if ev.get("reason") in ("killed", "no consent"):
        _unwant(fid)
        return
    t = threading.Timer(LEASE_END_GRACE_S, _unwant_if_gone, args=(fid,))
    t.daemon = True
    t.start()


def watch_leases() -> None:
    """Attach the observer above to the current broker (idempotent; boot calls it, a new broker needs it again)."""
    try:
        _broker().add_observer(_on_lease_event)
    except Exception:  # noqa: BLE001
        pass


def set_result_sink(fn) -> None:
    """fn(feature_id, ok, text): told when a start that outlived START_WAIT_S finishes (settings_api shows it)."""
    global _result_sink
    _result_sink = fn


def how(fid: str) -> str:
    return TABLE.get(fid, ("", None, None, False))[0]


def continuous_ids() -> list:
    return [f for f, row in TABLE.items() if row[3]]


def is_continuous(fid: str) -> bool:
    return bool(TABLE.get(fid, ("", None, None, False))[3])


def has_start(fid: str) -> bool:
    return TABLE.get(fid, ("", None, None, False))[1] is not None


def _broker():
    from . import router  # noqa: PLC0415
    from .broker import get_broker  # noqa: PLC0415
    return router._env["broker"] or get_broker()


# Features that run on a thread of their own: "running" means that thread is alive, not merely that a lease exists. A
# lease with no thread behind it (a start that is stuck opening the camera, or died) is not running and shows no light
# worth trusting; Settings used to say "Running" for it (round 20).
THREADS = {"gesture-keys": "camera-gestures", "presence-pause": "camera-presence", "posture-coach": "camera-posture-coach"}


def thread_alive(fid: str) -> bool:
    name = THREADS.get(fid)
    return bool(name) and any(t.name == name and t.is_alive() for t in threading.enumerate())


def running(fid: str) -> bool:
    """True while the feature really runs: its own thread is alive (continuous features), or it holds the camera. Never
    waits for the broker (a stuck open holds its lock): a busy broker means "not running"."""
    if fid in THREADS:
        return thread_alive(fid)
    try:
        return any(l["feature_id"] == fid for l in _broker().active_leases(block_s=0.25))
    except Exception:  # noqa: BLE001
        return False


def _release_leases(fid: str) -> None:
    """Whatever happened to the feature's own stop, make sure no lease of it is left holding the camera."""
    try:
        _broker().close_feature(fid)
    except Exception:  # noqa: BLE001
        pass


def _run_phrase(fid: str, phrase: str, quiet: bool = False) -> tuple:
    """Run the feature with `phrase` through the router's context. -> (ok, what it said). The feature has already said
    it aloud and on a card by the time this returns. quiet: a start nobody asked for just now (the boot resume of what the
    user had on): the feature starts, but its start line and start card are not spoken or shown; once run() has returned the
    context is normal again, so what the feature says later (a break reminder, away notice) is heard."""
    from . import router  # noqa: PLC0415
    spec = feat.registry.get(fid)
    if spec is None:
        return False, "Unknown camera feature."
    said = []
    ctx = router.make_context(spec)
    real_say, real_card = ctx.say, ctx.card
    hush = [bool(quiet)]

    def say(text):
        said.append(str(text))
        if not hush[0]:
            real_say(text)

    def card(c):
        if not hush[0]:
            real_card(c)

    try:
        res = spec.run(dataclasses.replace(ctx, say=say, card=card), phrase)
        ok = bool(getattr(res, "ok", True))
        text = (getattr(res, "text", "") or (said[-1] if said else "")).strip()
    except CameraError as e:
        ok, text = False, {"killed": "The camera is switched off.", "no consent": f"{spec.title} is not turned on."}.get(
            str(e), f"The camera is not available: {e}.")
        router._info(spec.title, text)
    except Exception as e:  # noqa: BLE001
        ok, text = False, f"{spec.title} hit a problem: {type(e).__name__}."
        router._info(spec.title, text)
    finally:
        hush[0] = False
    return ok, text


def _with_timeout(fn, *args) -> tuple:
    """Run fn(fid, phrase) off the caller's thread. Slow (a camera that takes seconds to give a picture): answer "still
    starting" now and report the real outcome through the result sink when it comes, instead of saying nothing."""
    out, done, late = [], threading.Event(), []
    lock = threading.Lock()

    def work():
        try:
            res = fn(*args)
        except Exception as e:  # noqa: BLE001
            res = (False, f"The camera is not available: {type(e).__name__}.")
        with lock:
            out.append(res)
            was_late = bool(late)
        done.set()
        if was_late:
            _tell(args[0], res)

    threading.Thread(target=work, name="camera-live", daemon=True).start()
    if not done.wait(START_WAIT_S):
        with lock:
            if not out:
                late.append(1)
                return None, "Still starting: waiting for the camera to show a picture."
    return out[0]


def _tell(fid: str, res: tuple) -> None:
    ok, text = res
    spec = feat.registry.get(fid)
    if not ok:
        _unwant(fid)
        try:
            from . import router  # noqa: PLC0415
            router._info(spec.title if spec else "Camera", text or "Could not start.")
        except Exception:  # noqa: BLE001
            pass
    if _result_sink is not None:
        try:
            _result_sink(fid, ok, text)
        except Exception:  # noqa: BLE001
            pass


def _start(fid: str, quiet: bool = False) -> tuple:
    _starting.add(fid)
    try:
        return _start_inner(fid, quiet)
    finally:
        _starting.discard(fid)


def _start_inner(fid: str, quiet: bool = False) -> tuple:
    """-> (ok, text, spoken). ok is True / False / None (still starting). spoken: the feature already said `text`."""
    feat.discover()
    spec = feat.registry.get(fid)
    if spec is None or not spec.uses_camera:
        return False, "Unknown camera feature.", False
    clear_paused(fid)   # starting it is the user's own say-so: it is no longer waiting for one
    row = TABLE.get(fid)
    if row is None or row[1] is None:
        return False, (f"Say \"{how(fid)}\" to use this one." if how(fid) else "Start this one by voice."), False
    if kill.is_tripped():
        return False, "The camera is switched off. Switch it back on first.", False
    if not consent.is_granted(fid):
        return False, f"Turn on {spec.title} first.", False
    if running(fid):
        _want(fid)
        return True, "", False
    if fid in THREADS:   # a lease whose loop is gone (it died, or never got going) would keep the camera held: let it go
        _release_leases(fid)
    _want(fid)   # after the release above (its lease-close event unwants): the user asked for it, so it is wanted
    ok, text = _with_timeout(_run_phrase, fid, row[1], quiet)
    if ok is False:
        _unwant(fid)
    if ok is None:   # still starting after START_WAIT_S: not a failure, not a success; the outcome is pushed later
        return None, text, False
    if ok and fid in THREADS and not thread_alive(fid):
        # the feature said "on" but nothing is running (a loop that died in its first moments): never report that as on
        _unwant(fid)
        return False, f"{spec.title} did not start: its camera loop stopped right away.", not quiet
    return bool(ok), ("" if ok else (text or f"{spec.title} could not start.")), not quiet   # a quiet start hushed the feature's own failure line: say it


def start(fid: str) -> str:
    """Start one feature the way its voice phrase does. Returns "" on success, else a sentence for the user."""
    ok, text, _spoken = _start(fid)
    return text if ok is None else ("" if ok else text)


def start_reporting(fid: str, on_fail=None, quiet: bool = False) -> None:
    """start() for callers that have nobody to return a sentence to (the Resume button, a spoken grant): the outcome goes
    to the user, a failure as a card (and aloud when the feature itself did not already say it) and to Settings. quiet: the
    boot resume; a success says nothing (the camera indicator shows it is on), a failure is still reported."""
    try:
        ok, text, spoken = _start(fid, quiet)
    except Exception as e:  # noqa: BLE001
        ok, text, spoken = False, f"The camera is not available: {type(e).__name__}.", False
    if ok is None:
        return   # the late outcome is reported by _with_timeout when it arrives
    if not ok and on_fail is not None:
        try:
            on_fail(fid)
        except Exception:  # noqa: BLE001
            pass
    if not ok:
        try:
            from . import router  # noqa: PLC0415
            spec = feat.registry.get(fid)
            if spoken:
                router._out("card", {"type": "info", "icon": "videocam", "title": spec.title if spec else "Camera", "text": text})
            else:
                router._info(spec.title if spec else "Camera", text)
        except Exception:  # noqa: BLE001
            pass
    if _result_sink is not None:
        try:
            _result_sink(fid, bool(ok), text)
        except Exception:  # noqa: BLE001
            pass


def stop(fid: str) -> str:
    """Stop a feature (its own stop phrase; stopping never needs consent). Always acts: the phrase is sent whether or not
    the page thought it was running, and any lease left behind is closed. Returns "" or a sentence."""
    spec = feat.registry.get(fid)
    if spec is None:
        return "Unknown camera feature."
    clear_paused(fid)
    _unwant(fid)   # the user stopped it: it stays off after a restart
    row = TABLE.get(fid)
    err = ""
    if row is not None and row[2] is not None:
        ok, text = _run_phrase(fid, row[2])
        err = "" if ok else text
    _release_leases(fid)
    return err


def on_grant(fid: str) -> str:
    """The user switched a feature on: start it if it is meant to keep running. Returns "" or a sentence."""
    return start(fid) if is_continuous(fid) else ""


def on_revoke(fid: str) -> None:
    """The user switched a feature off: it must not keep running. (Most loops stop on the consent event themselves; this
    is the second hand, for a loop that has not seen the event yet.)"""
    if is_continuous(fid):
        stop(fid)
