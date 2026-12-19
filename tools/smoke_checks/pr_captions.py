"""Real-Premiere smoke checks for captions (editing/captions.py, editing/srtloop.py, host/nimbus/captions.jsx).

Run on the Windows laptop with Premiere open and a sequence active: python tools/editing_smoke.py
Everything here is UNVERIFIED against a real Premiere: the checks say which caption-track calls this build really has.

  caption api typeof               what Sequence/captionTracks/importFiles are (no change)
  srt import + createCaptionTrack  importFiles on an .srt, createCaptionTrack, read the track count and cue count back
  srt replace previous track       a second apply with replace=true: are the old Nimbus caption clips removable by script
  devanagari srt on a unicode path Devanagari text in an .srt inside a Devanagari folder name imports and builds a track
"""
import json
import os
import tempfile
import time

APP = "premiere"

SRT_ROMAN = """1
00:00:00,500 --> 00:00:02,000
Haan toh aaj hum dekhenge

2
00:00:02,100 --> 00:00:04,000
ki yeh product kaise use karna hai

3
00:00:04,500 --> 00:00:06,000
Price sirf ₹499 hai
"""

SRT_DEVANAGARI = """1
00:00:00,500 --> 00:00:02,000
हाँ तो आज हम देखेंगे

2
00:00:02,100 --> 00:00:04,000
ये प्रोडक्ट कैसे इस्तेमाल करना है
"""


def _write(folder, name, text):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


def _stamp():
    return str(int(time.time() * 1000))


def _apply(call, path, replace):
    return call("nimbusCaptionsApplySrt", {"srtPath": path, "startSeconds": 0, "format": "subtitle", "replace": bool(replace)}, 60)


def check_typeof(call):
    r = call("nimbusCaptionsProbe", {})
    assert r.get("hasSequence"), "no active sequence: open one"
    detail = (f"createCaptionTrack={r.get('createCaptionTrack')} captionTracks={r.get('captionTracks')} "
              f"importFiles={r.get('importFiles')} formatSubtitle={r.get('formatSubtitle')} format708={r.get('format708')} "
              f"tracks={r.get('captionTrackCount')} clipRemove={r.get('clipRemove')} app={r.get('appVersion')}")
    assert r.get("createCaptionTrack") == "function", ("createCaptionTrack is not a function on this Premiere: native caption tracks "
                                                       "are unavailable and Nimbus will redraw overlays instead. " + detail)
    return detail


def check_import_and_create(call):
    path = _write(os.path.join(tempfile.gettempdir(), "nimbus-smoke"), f"nimbus-captions-smoke-{_stamp()}.srt", SRT_ROMAN)
    r = _apply(call, path, False)
    assert r.get("readable"), "Premiere would not let a script count caption tracks (seq.captionTracks): " + json.dumps(r)
    assert r.get("verified"), "createCaptionTrack ran but the track count did not grow: " + json.dumps(r)
    cues = r.get("cues", -1)
    note = "" if cues == 3 else f" (expected 3 cues in the new track, read {cues}: check how Premiere counts caption clips)"
    return f"tracks {r.get('tracksBefore')} -> {r.get('tracksAfter')}, cues read back: {cues}, api result: {r.get('apiResult')}{note}"


def check_replace(call):
    folder = os.path.join(tempfile.gettempdir(), "nimbus-smoke")
    first = _write(folder, f"nimbus-captions-smoke-a-{_stamp()}.srt", SRT_ROMAN)
    second = _write(folder, f"nimbus-captions-smoke-b-{_stamp()}.srt", SRT_ROMAN.replace("product", "PRODUCT"))
    a = _apply(call, first, True)
    assert a.get("verified"), "first apply not confirmed: " + json.dumps(a)
    b = _apply(call, second, True)
    assert b.get("verified"), "second apply not confirmed: " + json.dumps(b)
    assert b.get("removedClips", 0) > 0, ("the old Nimbus caption clips could not be removed by script (clip.remove on a caption clip); "
                                          "edits will leave the old track behind and tell the user to delete it. " + json.dumps(b))
    assert not b.get("staleLeft"), "old Nimbus caption track still holds clips after the removal attempt: " + json.dumps(b)
    return f"replaced {b.get('replaced')} old track(s), removed {b.get('removedClips')} clips, tracks now {b.get('tracksAfter')}"


def check_devanagari_path(call):
    folder = os.path.join(tempfile.gettempdir(), "nimbus-smoke", "कैप्शन")
    path = _write(folder, f"nimbus-captions-smoke-हिंदी-{_stamp()}.srt", SRT_DEVANAGARI)
    r = _apply(call, path, False)
    assert r.get("verified"), "a Devanagari .srt on a Devanagari path did not produce a caption track: " + json.dumps(r, ensure_ascii=False)
    return f"unicode path ok, tracks {r.get('tracksBefore')} -> {r.get('tracksAfter')}, cues {r.get('cues')}"


CHECKS = [
    ("caption api typeof", check_typeof, {"mutates": False, "needs": ["open_sequence"]}),
    ("srt import + createCaptionTrack readback", check_import_and_create, {"mutates": True, "needs": ["open_sequence"]}),
    ("srt replace previous nimbus caption track", check_replace, {"mutates": True, "needs": ["open_sequence"]}),
    ("devanagari srt on a unicode path", check_devanagari_path, {"mutates": True, "needs": ["open_sequence"]}),
]
