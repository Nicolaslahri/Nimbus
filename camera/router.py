"""Camera commands, handled before any model is asked. route(text) returns True when the camera layer took it.

Order: kill phrases, status questions, consent grants and "camera on", "turn on / off <feature>" (by title or alias), then feature phrases. A feature phrase for a
feature the user has not enabled gets one sentence pointing at Settings and the camera stays shut.
"""
import re
import threading

from . import consent, deps, kill, live, wanted
from . import features as feat
from .broker import get_broker
from .errors import CameraError
from .vision import Vision

STATUS_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:camera\s+status|is\s+(?:the|my)\s+camera\s+(?:on|off|active|running)"
                       r"|what(?:'s|\s+is)\s+(?:the\s+)?camera\s+doing)\W*$", re.I)
CLEAR_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:camera\s+on|(?:turn|switch)\s+(?:the\s+|my\s+)?camera\s+on"
                      r"|(?:turn|switch)\s+on\s+(?:the\s+|my\s+)?camera)\W*$", re.I)
GRANT_RES = (re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:turn\s+on|enable|switch\s+on)\s+(?:the\s+)?camera\s+for\s+(?P<f>.+?)\W*$", re.I),
             re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?allow\s+(?P<f>.+?)\s+to\s+use\s+(?:the\s+|my\s+)?camera\W*$", re.I))

# "turn on / enable / start / switch on / activate <feature>" and "turn off / disable / stop <feature>": a camera feature
# named by its title or a plain alias is the camera layer's, always, before any model or chat relay can see the words.
ONOFF_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?(?:(?P<on>turn\s+on|switch\s+on|enable|start|activate|begin)"
                      r"|(?P<off>turn\s+off|switch\s+off|disable|stop|deactivate|end|quit))\s+(?:the\s+|my\s+)?(?P<f>.+?)"
                      r"(?:\s+(?:feature|mode|please))?\W*$", re.I)
# Words people use for a feature, besides its id and title (compared with everything but letters and digits removed).
ALIASES = {
    "presence-pause": ("presence pause", "presence", "pause when i leave", "presence watching", "away pause", "auto pause",
                       "pause on leave", "pause media", "presence detection"),
    "posture-coach": ("posture coach", "posture", "posture reminders", "posture check", "posture watch", "the coach"),
    "gesture-keys": ("gestures", "gesture", "hand gestures", "hand gesture", "gesture keys", "gesture control", "hand signs"),
    "air-draw": ("air draw", "air drawing", "airdraw", "draw in the air", "air pen"),
    "call-check": ("call check", "camera check", "check my camera"),
    "look-at-this": ("look at this", "what am i holding"),
    "doc-scan": ("document scan", "doc scan", "document scanner", "scanner", "scan this"),
    "lens-translate": ("lens translate", "lens translation", "camera translate"),
    "sketch-to-ui": ("sketch to ui", "sketch to web", "sketch to page"),
    "reframe-track": ("reframe track", "reframe", "face track", "face tracking"),
    "maker-helper": ("maker helper", "build helper", "maker mode"),
}

RESUME_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?(?:resume|restart|continue)\s+(?:the\s+|my\s+)?camera(?:\s+features?)?\W*$", re.I)
_LIST_CAMS_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?(?:(?:list|show)(?:\s+me)?(?:\s+(?:all|the|my|available))*\s+(?:cameras|webcams)"
                           r"|(?:what|which)\s+(?:cameras|webcams)\s+(?:do\s+i\s+have|are\s+(?:there|available|connected)|can\s+i\s+use))\W*$", re.I)
_SWITCH_CAM_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?(?:switch|change|use|set|select|choose|swap)\s+(?:the\s+|my\s+)?(?:camera|webcam)\s+(?:to|over to|with)\s+(?:the\s+)?(?P<n>.+?)\W*$"
                            r"|^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?use\s+(?:the\s+)?(?:camera|webcam)\s+(?!to\b)(?P<n3>.+?)\W*$"
                            r"|^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?use\s+(?:the\s+)?(?P<n2>.+?)\s+(?:as\s+(?:the\s+|my\s+)?)?(?:camera|webcam)\W*$", re.I)

LEDGER_ID = "camera-ledger"   # the privacy auditor: answers status questions with a card when it is registered
_env = {"emit": None, "confirm": None, "broker": None, "vision": None}


def configure(emit=None, confirm=None, broker=None, vision=None) -> None:
    """The daemon gives the router its output (emit(event, data)) and a yes/no asker. Both are optional."""
    for k, v in (("emit", emit), ("confirm", confirm), ("broker", broker), ("vision", vision)):
        if v is not None:
            _env[k] = v


def _out(ev: str, data) -> None:
    fn = _env["emit"]
    if fn is None:
        from .indicator import default_emit  # noqa: PLC0415
        fn = default_emit()
    if fn is not None:
        try:
            fn(ev, data)
        except Exception:  # noqa: BLE001
            pass


def _say(text: str) -> None:
    _out("say", text)


def _info(title: str, text: str, icon: str = "videocam") -> None:
    _out("card", {"type": "info", "icon": icon, "title": title, "text": text})
    _out("say", text)


def _find_feature(name: str):
    key = re.sub(r"[^a-z0-9]+", "", name.lower())
    for spec in feat.registry.values():
        if not spec.uses_camera:
            continue
        if key in (re.sub(r"[^a-z0-9]+", "", spec.id.lower()), re.sub(r"[^a-z0-9]+", "", spec.title.lower())):
            return spec
    return None


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _feature_by_name(name: str):
    """The camera feature a plain name points at (id, title or alias), else None."""
    if not feat.registry:
        feat.discover()
    key = _norm(name)
    if not key:
        return None
    for spec in feat.registry.values():
        if not spec.uses_camera or spec.id not in live.TABLE:
            continue
        names = (spec.id, spec.title) + ALIASES.get(spec.id, ())
        if key in {_norm(n) for n in names}:
            return spec
    return None


def _feature_switch(t: str, done, sync: bool = False) -> bool:
    """"turn on presence pause", "stop posture coach", "disable gestures": run the feature's own start or stop phrase,
    or say how to use it. True when t named a camera feature (done was called), False when it did not."""
    m = ONOFF_RE.match(t)
    if not m:
        return False
    spec = _feature_by_name(m.group("f"))
    if spec is None:
        return False
    on = bool(m.group("on"))
    fid = spec.id
    phrase = live.TABLE[fid][1 if on else 2]
    if phrase is None:
        how = live.how(fid)
        if on:
            _info(spec.title, f"{spec.title} runs when you ask for it. Say \"{how}\"." if how else f"{spec.title} runs when you ask for it.")
        else:
            _info(spec.title, f"{spec.title} is not running: it only looks when you ask, then lets go of the camera.")
        _finish(done, True)
        return True
    if not on and not live.running(fid) and not consent.is_granted(fid):
        _info(spec.title, f"{spec.title} is already off.")
        _finish(done, True)
        return True
    if route(phrase, sync=sync, done=done, _canon=True):   # the feature's own start or stop phrase: its consent, lease and timeout rules
        return True
    _info(spec.title, f"Say \"{live.how(fid)}\" to use {spec.title}.")   # never hand a feature's name on to a model
    _finish(done, True)
    return True


def _device_command(t: str):
    """"switch/use/change the camera to <name>" and "list cameras": answered here, no model. None when t is neither."""
    from . import camdevice  # noqa: PLC0415
    m = _SWITCH_CAM_RE.match(t)
    if m:
        # "use the camera to scan this" is another request: with "use", a name that matches no camera is not ours
        explicit = not re.match(r"\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?use\b", t, re.I)
        return camdevice.switch_to(m.group("n") or m.group("n3") or m.group("n2"), explicit=explicit)
    if _LIST_CAMS_RE.match(t) and not STATUS_RE.match(t):
        return camdevice.list_text()
    return None


def status_text() -> str:
    b = _env["broker"] or get_broker()
    if kill.is_tripped():
        return "The camera is switched off. Say camera on to turn it back on."
    leases = b.active_leases()
    if not leases:
        return "The camera is off. Nothing is reading it."
    titles = sorted({(feat.registry[l["feature_id"]].title if l["feature_id"] in feat.registry else l["feature_id"]) for l in leases})
    where = "to a cloud model" if any(l["cloud"] for l in leases) else "on this computer"
    return f"The camera is on for {', '.join(titles)}. Frames are processed {where}."


def make_context(spec) -> "feat.FeatureContext":
    broker = _env["broker"] or get_broker()
    status = lambda t: _out("status", t)  # noqa: E731
    vision = _env["vision"] or Vision(broker=broker, status=status)
    confirm = _env["confirm"] or (lambda q: False)
    return feat.FeatureContext(broker=broker, vision=vision, say=_say, card=lambda c: _out("card", c),
                               draw=lambda d: _out("draw", d), status=status, confirm=confirm,
                               settings=lambda key, default=None: default)


def _finish(done, ok: bool) -> None:
    if done:
        done(ok)


def route(text: str, *, sync: bool = False, done=None, _canon: bool = False) -> bool:
    """True if the camera layer handled the text. done(ok) is called exactly once when it did."""
    t = (text or "").strip()
    if not t:
        return False
    if kill.is_kill_phrase(t):
        kill.trip("phrase")
        _info("Camera off", "Camera off.", "videocam_off")
        _finish(done, True)
        return True
    if STATUS_RE.match(t) and LEDGER_ID not in feat.registry:
        _info("Camera", status_text())
        _finish(done, True)
        return True
    if CLEAR_RE.match(t):
        if not kill.is_tripped():
            _info("Camera", "The camera is not switched off. Each feature still needs its own toggle in Settings.")
        else:
            ok = False
            try:
                ok = bool(_env["confirm"] and _env["confirm"]("Turn the camera back on? Features stay off until you enable them in Settings."))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                kill.clear(confirmed=True)
                _info("Camera", "The camera is allowed again. Turn on each feature you want in Settings.")
            else:
                _info("Camera", "To turn the camera back on, use the Camera switch in Settings.")
        _finish(done, True)
        return True
    if RESUME_RE.match(t):
        _info("Camera", resume_paused())
        _finish(done, True)
        return True
    sw = _device_command(t)
    if sw is not None:
        _info("Camera", sw)
        _finish(done, True)
        return True
    for rx in GRANT_RES:
        m = rx.match(t)
        if m:
            spec = _find_feature(m.group("f"))
            if spec is None:
                _info("Camera", f"I do not know a camera feature called {m.group('f')}.")
            else:
                consent.grant(spec.id)
                _info(spec.title, f"Camera access is on for {spec.title}. Say camera off any time to stop it.")
                if live.is_continuous(spec.id):   # gestures, presence pause, posture coach: on means running
                    threading.Thread(target=live.start_reporting, args=(spec.id,), name=f"camera-start-{spec.id}", daemon=True).start()
            _finish(done, True)
            return True
    if not feat.registry:   # boot only discovers when something was already on: a feature turned on later must still match
        feat.discover()
    if not _canon and _feature_switch(t, done, sync):
        return True
    hit = feat.match_phrase(t)
    if hit is None:
        return False
    spec, text = hit
    if spec.uses_camera and not consent.is_granted(spec.id) and spec.defer_when_off and not spec.is_open(text):
        return False
    if spec.uses_camera and not consent.is_granted(spec.id) and not spec.is_open(text):
        _info(spec.title, f"{spec.title} needs the camera. Turn it on in Settings, Camera.")
        _finish(done, True)
        return True

    def run() -> None:
        ok = False
        try:
            res = spec.run(make_context(spec), text)
            ok = bool(getattr(res, "ok", True))
            live.sync_wanted(spec.id)   # its own start/stop phrase: wanted exactly while it runs
        except CameraError as e:
            msg = {"killed": "The camera is switched off.", "no consent": f"{spec.title} is not turned on in Settings."}.get(
                str(e), f"The camera is not available: {e}.")
            _info(spec.title, msg)
        except Exception as e:  # noqa: BLE001
            _info(spec.title, f"{spec.title} hit a problem: {type(e).__name__}.")
        _finish(done, ok)

    if sync:
        run()
    else:
        threading.Thread(target=run, name=f"camera-{spec.id}", daemon=True).start()
    return True


def card_action(what: str, arg) -> bool:
    """A button on a camera feature's card. True if it was one of ours (then it ran, or was refused with a sentence)."""
    hit = feat.card_actions.get(what)
    if hit is None:
        return False
    fid, handler = hit
    spec = feat.registry.get(fid)
    if spec is None:
        return False
    if kill.is_tripped():
        _info(spec.title, "The camera is switched off.", "videocam_off")
    elif not consent.is_granted(fid):
        _info(spec.title, f"{spec.title} is not turned on in Settings.")
    else:
        try:
            handler(make_context(spec), arg)
        except CameraError as e:
            _info(spec.title, f"{spec.title} could not do that: {e}")
        except Exception as e:  # noqa: BLE001
            _info(spec.title, f"{spec.title} hit a problem: {type(e).__name__}.")
    return True


def _start_ledger() -> None:
    """The privacy ledger needs no consent (it never takes a lease), so it is always registered and watching."""
    try:
        from . import ledger
        from .features import camera_ledger
        camera_ledger.register()
        ledger.get_ledger().attach(_env["broker"] or get_broker())
    except Exception:  # noqa: BLE001  (the auditor failing must not stop the camera layer from booting)
        pass


def boot() -> list:
    """Called once by the daemon at start. Finds the features and brings back what the user had on: a continuous feature
    (gestures, presence pause, posture coach) that was running because the user started it (voice phrase, Settings switch,
    grant, Resume) when Nimbus stopped is started again, on a thread, through live.start_reporting so a failure is
    visible; the camera indicator shows as usual. A feature the user stopped (stop phrase, Settings off, revoke) or that
    stopped by itself (posture coach 2 h limit, a crash) is not in the wanted set and stays off. "Camera off" (the kill
    switch) keeps everything off across restarts. A start that fails here leaves the feature paused, with the one-click
    Resume toast. Nothing else opens the camera. Returns the ids whose start was launched."""
    _start_ledger()
    live.clear_paused()
    live.watch_leases()
    if not any(v["enabled"] for v in consent.all_features().values()):
        return []
    feat.discover()
    try:
        consent.migrate_defaults()   # once per nimbus_defaults.VERSION: features that were already on get the cloud-frames default
    except Exception:  # noqa: BLE001  (a settings file that cannot be written must not stop the camera coming back)
        pass
    if kill.is_tripped():
        return []
    want = [f for f in wanted.ids() if live.is_continuous(f) and f in feat.registry and consent.is_granted(f) and live.has_start(f)]
    for fid in want:
        threading.Thread(target=live.start_reporting, args=(fid, _boot_start_failed, True), name=f"camera-start-{fid}", daemon=True).start()
    return want


def _boot_start_failed(fid: str) -> None:
    """A start at boot did not work: keep it granted and offer the one-click Resume."""
    live.set_paused(live.paused_ids() + [fid])
    ev = paused_event()
    if ev:
        _out("camera_paused", ev)


def paused_event():
    """{"features": [{"id", "title"}]} for the features waiting to be resumed, or None when there are none."""
    rows = [{"id": f, "title": feat.registry[f].title if f in feat.registry else f} for f in live.paused_ids()
            if consent.is_granted(f)]
    return {"features": rows} if rows else None


def resume_paused() -> str:
    """Start every paused feature (the user's one click or "resume camera"). Returns a sentence for the user."""
    ids = [f for f in live.paused_ids() if consent.is_granted(f) and f in feat.registry]
    if kill.is_tripped():
        return "The camera is switched off. Switch it back on first."
    if not ids:
        live.clear_paused()
        return "No camera features are paused."
    titles = [feat.registry[f].title for f in ids]
    for fid in ids:
        threading.Thread(target=live.start_reporting, args=(fid,), name=f"camera-start-{fid}", daemon=True).start()
    return "Resuming " + ", ".join(titles) + "."
