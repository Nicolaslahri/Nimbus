"""What the Settings page (and the tray) can ask of the camera layer. One function, plain dicts in and out, so it can
be tested without the daemon: handle({"op": ..., ...}) -> the state to show.

Every change here is the user's own click; features cannot call this.
"""
from . import config, consent, enroll, kill, ledger
from . import features as feat
from . import vision


def cloud_target():
    """{model, host} of the cloud vision model frames would go to, or None when none is set up."""
    ep = vision.default_endpoints(True)
    return {"model": ep.model, "host": ep.host} if ep else None


def state(error: str = "") -> dict:
    feat.discover()
    have = consent.all_features()
    return {"killed": kill.is_tripped(), "cloud_target": cloud_target(), "error": error,
            "features": [{"id": s.id, "title": s.title, "icon": s.icon, "description": s.description,
                          "cloud_capable": s.cloud_capable, "enabled": have.get(s.id, {}).get("enabled", False),
                          "cloud": have.get(s.id, {}).get("cloud_frames", False)}
                         for s in feat.registry.values() if s.uses_camera],
            "ledger": {"persist": ledger.get_ledger().persist}}


def handle(o: dict) -> dict:
    op, fid, err = o.get("op", "state"), str(o.get("feature", "")), ""
    try:
        if op in ("grant", "revoke", "cloud"):
            feat.discover()
            if fid not in feat.registry or not feat.registry[fid].uses_camera:
                err = "Unknown camera feature."
            elif op == "grant":
                consent.grant(fid)
            elif op == "revoke":
                consent.revoke(fid)
            elif not o.get("on"):
                consent.set_cloud(fid, False)
            else:
                tgt = cloud_target()
                if not feat.registry[fid].cloud_capable:
                    err = "This feature cannot use a cloud model."
                elif tgt is None:
                    err = "No cloud vision model is set up."
                elif o.get("ack") is not True:
                    err = "Confirm the notice first."
                else:
                    consent.set_cloud(fid, True, ack=tgt)
        elif op in ("presence_resume", "presence_stop"):   # the Presence card's own buttons
            from .features import presence_pause  # noqa: PLC0415
            presence_pause.resume_now() if op == "presence_resume" else presence_pause.stop_watching()
        elif op == "kill":
            kill.trip("settings")
        elif op == "clear":
            kill.clear(confirmed=o.get("confirmed") is True)
        elif op == "ledger_persist":
            on = o.get("on") is True
            ledger.get_ledger().set_persist(on)
            config.set_option("ledger_persist", on)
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
