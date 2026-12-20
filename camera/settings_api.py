"""What the Settings page (and the tray) can ask of the camera layer. One function, plain dicts in and out, so it can
be tested without the daemon: handle({"op": ..., ...}) -> the state to show.

Every change here is the user's own click; features cannot call this.
"""
import threading
import time

from . import config, consent, deps, enroll, kill, ledger, live
from . import features as feat
from . import vision


def cloud_target():
    """{model, host} of the cloud vision model frames would go to, or None when none is set up."""
    ep = vision.default_endpoints(True)
    return {"model": ep.model, "host": ep.host} if ep else None


_notifier = None
_last_error = ""   # a start that failed after handle() had already answered; shown until the next op
_now = time.monotonic
_last_clear = -1e9
CLEAR_KILL_GAP_S = 1.0   # "Turn camera back on" then "Camera off" in this gap is one double click or key repeat, not a choice
# The UI control that sent "kill": it is stored as hard_off_by ("settings:camera-page") so a trip can be traced.
KILL_SOURCES = ("camera-page", "assistant-panel", "island-card", "ledger-card")


def set_notifier(fn) -> None:
    """The daemon gives fn(state_dict); it is called when something finishes in the background (a package install)."""
    global _notifier
    _notifier = fn
    deps.set_notifier(None if fn is None else _push)
    if fn is not None:
        _watch_broker()


_watched = None
_push_timer = None
PUSH_DELAY_S = 0.4


def _lease_changed(_ev: dict) -> None:
    """A camera lease opened or closed (a loop started, stopped itself, or died): tell the page soon, so its Running badge
    follows what the camera really does and not the last time it was asked. Runs under the broker's lock, so it only
    sets a timer; the state is read later."""
    global _push_timer
    if _notifier is None or _push_timer is not None:
        return

    def fire():
        global _push_timer
        _push_timer = None
        _push()
    _push_timer = threading.Timer(PUSH_DELAY_S, fire)
    _push_timer.daemon = True
    _push_timer.start()


def _watch_broker() -> None:
    global _watched
    try:
        b = live._broker()
        if b is not _watched:
            b.add_observer(_lease_changed)
            _watched = b
    except Exception:  # noqa: BLE001  (the page then refreshes only when it asks, as before)
        pass


def _push(error: str = "") -> None:
    fn = _notifier
    if fn is not None:
        try:
            fn(state(error))
        except Exception:  # noqa: BLE001
            pass


def report_start_result(fid: str, ok: bool, text: str) -> None:
    """live.py calls this when a start that was still running after the answer went out finishes: a failure becomes the
    page's error (and a push), a success clears an old one."""
    global _last_error
    _last_error = "" if ok else (text or "A camera feature could not start.")
    _push()


live.set_result_sink(report_start_result)


def _feature_row(s, have: dict, d: dict, killed: bool) -> dict:
    on = have.get(s.id, {}).get("enabled", False)
    run = live.running(s.id)
    return {"id": s.id, "title": s.title, "icon": s.icon, "description": s.description,
            "cloud_capable": s.cloud_capable, "enabled": on, "cloud": have.get(s.id, {}).get("cloud_frames", False),
            "how": live.how(s.id),                       # the phrase to say, in plain words: Say "<how>"
            "paused": bool(on and not run and live.is_paused(s.id)),   # was on before a restart; waits for Start / Resume
            "running": run,                              # holding the camera right now (the indicator dot is showing)
            "continuous": live.is_continuous(s.id),      # runs by itself once switched on (gestures, presence, posture)
            "can_start": bool(on and not run and not killed and live.has_start(s.id) and d["cv2"])}


def _posture_view() -> dict:
    from .features import posture_coach  # noqa: PLC0415
    return posture_coach.settings_view()


def state(error: str = "") -> dict:
    feat.discover()
    have = consent.all_features()
    d, killed = deps.info(), kill.is_tripped()
    return {"killed": killed, "paused": live.paused_ids(), "cloud_target": cloud_target(), "error": error or _last_error,
            "features": [_feature_row(s, have, d, killed) for s in feat.registry.values() if s.uses_camera],
            "deps": d,
            "ledger": {"persist": ledger.get_ledger().persist}, "posture": _posture_view()}


def handle(o: dict) -> dict:
    global _last_error, _last_clear
    op, fid, err = o.get("op", "state"), str(o.get("feature", "")), ""
    if op != "state":
        _last_error = ""
    try:
        if op in ("grant", "revoke", "cloud"):
            feat.discover()
            if fid not in feat.registry or not feat.registry[fid].uses_camera:
                err = "Unknown camera feature."
            elif op == "grant":
                consent.grant(fid)
                err = live.on_grant(fid)   # a feature that runs by itself starts now; the others say how to start them
            elif op == "revoke":
                consent.revoke(fid)
                live.on_revoke(fid)
            elif not o.get("on"):
                consent.set_cloud(fid, False)
            else:   # the user's own switch is the consent: no notice to confirm, and no target needed (the local model answers when none)
                if not feat.registry[fid].cloud_capable:
                    err = "This feature cannot use a cloud model."
                else:
                    tgt = cloud_target()
                    consent.set_cloud(fid, True, ack=dict(tgt or consent.default_ack(), by="user"))
        elif op in ("start", "stop"):   # the feature's own phrase, run the way a spoken one is
            feat.discover()
            if fid not in feat.registry or not feat.registry[fid].uses_camera:
                err = "Unknown camera feature."
            else:
                err = live.start(fid) if op == "start" else live.stop(fid)
        elif op == "resume":   # the orb's "Camera features paused after restart" toast, or Settings
            from . import router  # noqa: PLC0415
            msg = router.resume_paused()
            err = msg if msg.startswith(("The camera is switched off", "No camera features")) else ""
        elif op == "stop_all":   # the orb's camera-in-use bead: stop every feature that holds the camera (not the kill switch)
            ids = [l["feature_id"] for l in live._broker().active_leases(block_s=0.5)]
            for f in dict.fromkeys(ids):
                err = live.stop(f) or err
        elif op == "install_deps":   # only ever from the local Settings page: pip into this Python's own environment
            err = deps.install()
        elif op == "download_models":   # the Download model button: MediaPipe's official files into <config>/models
            err = deps.download_models()
        elif op in ("presence_resume", "presence_stop"):   # the Presence card's own buttons
            from .features import presence_pause  # noqa: PLC0415
            presence_pause.resume_now() if op == "presence_resume" else presence_pause.stop_watching()
        elif op == "kill":
            src = o.get("source")
            if _now() - _last_clear < CLEAR_KILL_GAP_S:
                err = "Ignored: that came right after turning the camera back on. Press Camera off again to switch it off."
            else:
                kill.trip("settings:" + src if src in KILL_SOURCES else "settings")
        elif op == "clear":
            was = kill.is_tripped()
            kill.clear(confirmed=o.get("confirmed") is True)
            if was and not kill.is_tripped():
                _last_clear = _now()
        elif op == "ledger_persist":
            on = o.get("on") is True
            ledger.get_ledger().set_persist(on)
            config.set_option("ledger_persist", on)
        elif op in ("posture_set", "posture_reset"):   # Settings, Camera: how often the posture coach speaks up
            from .features import posture_coach  # noqa: PLC0415
            if op == "posture_reset":
                posture_coach.reset_settings()
            else:
                posture_coach.set_setting(str(o.get("key", "")), o.get("value"))
        elif op == "ledger_clear":
            ledger.get_ledger().clear()
        elif op == "forget_face":
            try:
                enroll.forget()
            except NotImplementedError:
                err = "No face is stored: Nimbus does not keep one."
    except Exception as e:  # noqa: BLE001  (CameraError and friends: show the message, keep the state)
        err = str(e)
    return state(err)
