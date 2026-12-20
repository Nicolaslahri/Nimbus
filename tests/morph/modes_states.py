#!/usr/bin/env python3
"""Real-state stills of the Modes and Notices of the bloom: drives the real shell/shell.qml (Quickshell stubbed) with the daemon
events and ui properties each state really has, and saves a crop around the orb for each. Compare with the prototype's own stills:
  QT_SCALE_FACTOR=1.3333 python3 design/orb-bloom/launch.py --shots DIR --only 117,118,...

  QT_SCALE_FACTOR=1.3333 python3 tests/morph/modes_states.py --out DIR [--only focus,dictation]
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import shell_harness as H

NOW = time.time()
ev = lambda name, data: "root.onClient(JSON.stringify(%s))" % json.dumps({"ev": name, "data": data})
card = lambda d: ev("card", d)
voice = lambda o: "root.onVoice(JSON.stringify(%s))" % json.dumps(o)
OFFER = [{"label": "Not now", "what": "meeting_offer_no", "arg": "Zoom"}, {"label": "Record", "what": "meeting_start", "arg": "meeting"}]
RESET = "root.card = null; root.busy = false; root.errorText = ''; root.sayText = ''; root.stepWait = null; root.stepsModel.clear(); root.panelClear && root.panelClear()"

# (name, setup code, hold: wall ms to wait before the still, steps of the stage clock)
STATES = [
    ("in_control", ev("step", {"id": "s1", "label": "Click Export", "icon": "ads_click"}) + ";root.busy = true", 250),
    ("taking_over_steps", "", 3200),
    ("your_turn", RESET + ";" + ev("step_wait", {"id": "s2", "label": "Click Export", "points": []}), 600),
    ("handing_back", RESET + ";" + ev("step", {"id": "s3", "label": "Press Ctrl+S", "icon": "keyboard_command_key"}) + ";root.busy = true;", 300),
    ("handing_back_done", "root.busy = false", 700),
    ("dictation", ev("dictation", {"active": True, "last": "and send the draft to Maya before lunch, comma, then book the room for three", "app": "Notes"}), 600),
    ("focus_session", ev("dictation", {"active": False}) + ";" + card({"type": "timer", "id": "f1", "label": "Deep work", "ends": NOW + 1438, "total": 1500, "focus": True}), 600),
    ("focus_complete", card({"type": "ring", "kind": "timer", "label": "Focus complete · 25:00", "id": "f1"}), 600),
    ("call_started", card({"type": "info", "icon": "mic", "title": "You joined a call", "text": "Record it?", "id": "meeting-offer", "actions": OFFER}), 600),
    ("recording", "root.card = null;" + ev("meeting_state", {"recording": True, "current": {"title": "Weekly sync", "kind": "meeting", "started": NOW - 768, "bookmarks": 2}}), 600),
    ("meeting_saved", ev("meeting_state", {"recording": False}) + ";" + card({"type": "info", "icon": "description", "title": "Meeting saved", "id": "meeting",
                                                                      "text": "212 lines · 6 bookmarks · 38:00\n/home/n/Documents/Nimbus meetings/2026-12-20-sync", "actions": [{"label": "Open", "what": "open", "arg": "/x"}]}), 600),
    ("learning_voice", "root.card = null;" + voice({"enroll": {"state": "clip", "have": 1, "need": 3, "prompt": "The harbour lights came on at dusk."}}), 600),
    ("voice_learned", voice({"enroll": {"state": "done"}}), 600),
    ("back_online", voice({"enroll": {"state": "cancelled"}}) + ";" + ev("conn", {"state": "reconnecting", "detail": "model server"}) + ";" + ev("conn", {"state": "ok"}), 900),
    ("something_to_undo", ev("change", {"summary": "Moved 12 files to Archive", "undo_id": "u1", "undo_until": NOW + 1800}) + ";root.rawChange = null", 900),      # the old receipt bar is the extra window's, not the stage's
    ("blocked", ev("guard", {"verdict": "block", "rule": "delete", "why": "permanent delete declined", "action": "rm"}), 900),
    ("notice_while_busy", RESET + ";root.busy = true; root.status = 'Reading the three reports...';" + ev("usage_alert", {"text": "Usage limit is close"}) + ";" + ev("guard", {"verdict": "block", "why": "second"}) + ";" + ev("notice", {"kind": "extension", "text": "A third notice"}), 900),
    ("updated", RESET + ";" + ev("updated", {"version": "0.9.4"}), 900),
    ("history", "root.bloomStageForTests().panel = 'notices'", 900),
    ("no_notifications", "root.bloomStageForTests().modesObj.act({'do': 'clear_notices'})", 900),
    ("tip", "root.bloomStageForTests().panel = '';" + ev("tip", {"id": "clip", "title": "After a good moment in a game, say “clip that”.", "body": "Saves the last 30 seconds", "action": {"label": "Try it", "cmd": "clip"}}), 900),
    ("repair", "root.bloomStageForTests().modesObj.tipGone = true;" + ev("onboarding", {"onboarding": {"repair": [{"id": "mic"}]}}), 900),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    only = a.only.split(",") if a.only else None
    h = H.Harness()
    h.exec("root.loadingModel = false; root.lstate = 'listening'")
    for i, (name, code, hold) in enumerate(STATES):
        h.exec("var m = root.bloomStageForTests().modesObj; m.current = null; m.pending = []")      # one notice at a time per still
        h.exec(code) if code else None
        h.exec("root.expanded = false")
        h.pump(200)
        for _ in range(int(hold / 33)):
            h.exec("root.bloomStageForTests().step(1/30)"); h.pump(25)
        if only and name not in only:
            continue
        c = h.orb_centre()
        k = h.view.grabWindow().width() / 1920.0       # device pixels per logical px (QT_SCALE_FACTOR)
        h.snap(os.path.join(a.out, "%02d_%s.png" % (i, name)), (k * max(0, c[0] - 420), k * max(0, c[1] - 330), k * 840, k * 470))
        print(name, h.run("root.bloomStageForTests().beatId"), h.run("root.bloomStageForTests().modesObj.current ? root.bloomStageForTests().modesObj.current.text : ''"))
    print("warnings:", H.WARNINGS[:10])
    h.close()


if __name__ == "__main__":
    main()
