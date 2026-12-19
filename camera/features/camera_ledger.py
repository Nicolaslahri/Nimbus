"""Camera privacy auditor: what used the camera, whether it is on now, and a self test that proves the promises hold.

This feature never opens the camera and needs no consent (uses_camera=False): it only reads counters the broker
reports (camera.ledger) and runs the self test against a fake camera. Phrases: "what used the camera", "camera
history", "camera status", "is the camera on", "run a camera self test", "clear camera history".
"""
import re
import time

from .. import kill, ledger
from . import FeatureSpec, Result, register_feature, registry

FEATURE_ID = "camera-ledger"
_PRE = r"^\W*(?:(?:hey\s+)?nimbus\W+)?"
_CLEAR = re.compile(_PRE + r"(?:clear|delete|forget|erase|wipe)\s+(?:the\s+|my\s+)?camera\s+(?:history|use|usage|log)\W*$", re.I)
_TEST = re.compile(_PRE + r"(?:(?:run|do|start)\s+)?(?:a\s+|the\s+)?camera\s+self[\s-]?test\W*$", re.I)
PHRASES = [
    _CLEAR.pattern, _TEST.pattern,
    r"\bwhat\s+(?:has\s+|have\s+)?(?:used|is\s+using|was\s+using)\s+(?:the\s+|my\s+)?camera\b",
    _PRE + r"(?:show\s+(?:me\s+)?)?(?:the\s+)?camera\s+(?:history|use|usage|log)\W*$",
    _PRE + r"camera\s+status\W*$",
    _PRE + r"is\s+(?:the|my)\s+camera\s+(?:on|off|active|running)\W*$",
]


def _title(fid: str) -> str:
    spec = registry.get(fid)
    return spec.title if spec else fid.replace("-", " ").replace("_", " ").capitalize()


def fmt_seconds(s: float) -> str:
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {(s % 3600) // 60:02d} min"


def fmt_last(ts, now: float) -> str:
    if ts is None:
        return "Not yet"
    t, n = time.localtime(ts), time.localtime(now)
    days = (time.struct_time(n)[7] - t[7]) + 365 * (n[0] - t[0]) if n[0] - t[0] in (0, 1) else 99
    if days == 0:
        return "Today " + time.strftime("%H:%M", t)
    if days == 1:
        return "Yesterday " + time.strftime("%H:%M", t)
    return time.strftime("%a %d %b", t)


def headline(active: list, killed: bool) -> str:
    if killed or not active:
        return "Camera is off"
    return "Camera is on for " + ", ".join(sorted({_title(f) for f in active}))


def history_card(led, active_features: list, killed: bool, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    tiles = []
    for s in led.summary():
        tiles.append({"id": s["feature_id"], "title": _title(s["feature_id"]), "last_used": fmt_last(s["last_used_ts"], now),
                      "count": s["leases_opened"], "seconds": fmt_seconds(s["total_seconds"]),
                      "cloud": s["cloud_seconds"] > 0, "cloud_seconds": fmt_seconds(s["cloud_seconds"])})
    where = f"Last {ledger.KEEP_DAYS} days, kept on this computer" if led.persist else "Since Nimbus started"
    if not tiles:
        where = "Nothing has used the camera " + ("yet" if led.persist else "since Nimbus started")
    return {"type": "camera_ledger", "mode": "history", "icon": "shield", "tone": "cyan", "title": "Camera use",
            "headline": headline(active_features, killed), "sub": where, "tiles": tiles, "killed": bool(killed)}


def selftest_card(result: dict, holders, killed: bool) -> dict:
    checks = result["checks"]
    bad = [c for c in checks if not c["ok"]]
    if result.get("busy"):
        head = "A feature is using the camera right now"
    elif not bad:
        head = f"All {len(checks)} checks passed"
    else:
        head = f"{len(bad)} of {len(checks)} checks failed"
    card = {"type": "camera_ledger", "mode": "selftest", "icon": "shield", "tone": "cyan", "title": "Camera self test",
            "headline": head, "sub": "Runs on a fake camera. Your real camera is not opened." if not result.get("busy")
            else "Run the self test again when nothing is using it.",
            "checks": [{"ok": bool(c["ok"]), "label": c["label"], "note": c.get("note", "")} for c in checks],
            "holders": None, "killed": bool(killed), "passed": bool(result["passed"])}
    if holders is None:
        card["holders_note"] = "Checking other apps is not available on Windows."
    elif holders:
        card["holders"] = holders
    return card


def run(ctx, text: str) -> Result:
    led = ledger.get_ledger()
    led.attach(ctx.broker)
    killed = kill.is_tripped()
    t = (text or "").strip()
    if _CLEAR.match(t):
        led.clear()
        msg = "Camera history cleared."
        ctx.card({"type": "info", "icon": "shield", "title": "Camera use", "text": msg})
        ctx.say(msg)
        return Result(ok=True, text=msg)
    if _TEST.match(t):
        ctx.status("Running the camera self test")
        res = ledger.run_selftest(real_broker=ctx.broker)
        card = selftest_card(res, ledger.scan_video_holders(), killed)
        ctx.card(card)
        ctx.say(card["headline"] + ".")
        return Result(ok=bool(res["passed"]) or bool(res.get("busy")), text=card["headline"], card=card, data=res)
    card = history_card(led, [l["feature_id"] for l in ctx.broker.active_leases()], killed, now=led._wall())
    ctx.card(card)
    ctx.say(card["headline"] + ".")
    return Result(ok=True, text=card["headline"], card=card)


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Camera use", icon="shield", default_fps=1, phrases=PHRASES, needs_vision=False,
    cloud_capable=False, run=run, uses_camera=False,
    description="What used the camera, whether it is on, and a self test of the privacy promises.")


def register() -> FeatureSpec:
    return register_feature(SPEC)


register()
