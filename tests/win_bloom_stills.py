#!/usr/bin/env python3
"""Stills of the Windows bar in the bloom look: windows/bar.qml with the real stage, driven through the states Nimbus really has
(the same list tests/morph/bloom_states.py uses on Linux), at the scalings Windows runs at.

  QT_QPA_PLATFORM=offscreen python3 tests/win_bloom_stills.py --scale 1.25 --out bloom-shots/win-p2/1.25 [--only idle,timer]

The mock monitor is 1920 x 1080 physical with a 48 px taskbar, so the work area (the window) is (1920 / scale) x (1032 / scale)
logical pixels, and the stills are that many device pixels wider again.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def ev(name, data):
    return "root.onClient(JSON.stringify(%s))" % json.dumps({"ev": name, "data": data})


def card(d):
    return ev("card", d)


NOW = lambda: int(time.time() * 1000)

STATES = [
    ("idle", "root.lstate = 'listening'; root.loadingModel = false"),
    ("listening", "root.listening = true; root.partial = ''"),
    ("hearing", "root.listening = false; root.hearing = true; root.partial = 'what is the weather in Lisbon tomorrow'"),
    ("thinking", "root.hearing = false; root.busy = true; root.status = 'Checking the forecast…'"),
    ("steps", ev("step", {"id": "s1", "label": "Open Premiere", "icon": "open_in_new"}) + ";" + ev("step", {"id": "s2", "label": "Click Export", "icon": "ads_click"})),
    ("reply", "root.busy = false; root.finishRun('Done'); root.trayShown = true; root.sayText = 'Sunny in Lisbon tomorrow, around twenty-two degrees, with a light breeze from the west.'"),
    ("timer", "root.sayText = ''; " + card({"type": "timer", "id": "t1", "label": "Focus timer", "ends": time.time() + 1500, "total": 1500})),
    ("weather", card({"type": "weather", "place": "Lisbon", "title": "tomorrow", "temp": 22, "cond": "Sunny spells", "high": 24, "low": 15, "icon": "partly_cloudy_day"})),
    ("media", card({"type": "media", "title": "Heartless (Alex Wann Remix)", "artist": "WhoMadeWho", "playing": True, "len": 345, "pos": 204, "t0": time.time()})),
    ("calc", card({"type": "calc", "expr": "18% of 240", "result": "43.2"})),
    ("permission", "root.card = null; root.confirm = {id: 'c1', summary: 'Delete both clips for good?', countdown_s: 60, t0: Date.now(), irreversible: true}"),
    ("review", "root.confirm = null; " + ev("review", {"id": "r1", "category": "social", "label": "Post this to your public channel?", "short": "Post", "seconds": 8, "t0_ms": NOW()})),
    ("password", "root.review = null; " + ev("ask_secret", {"id": "k1", "label": "Administrator password", "key": "Password", "hint": "Needed once, to install the update"})),
    ("pair", "root.repo.secret = null; " + ev("phone_pair_card", {"id": "p1", "state": "waiting", "qr": ["1010101", "0101010", "1010101", "0111110", "1010101", "0101010", "1010101"], "where": "192.168.0.24:8477", "expires_in_s": 280, "total_s": 300})),
    ("error", "root.phonePair = null; root.busy = false; root.trayShown = true; root.errorText = 'The page did not load'"),
    ("menu", "root.errorText = ''; root.bloomStageForTests().openMenu(true)"),
    ("typing", "root.bloomStageForTests().openMenu(false); root.expanded = true"),
    ("typing-pill-top", "root.expanded = false; root.bloomStageForTests().closeAll()"),
]

# where the orb sits (window coordinates are scaled by the work area): the default spot, then the four corners
SPOTS = [("default", None), ("corner-tl", (0.04, 0.06)), ("corner-tr", (0.96, 0.06)), ("corner-bl", (0.04, 0.92)), ("corner-br", (0.96, 0.92))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--scale", type=float, default=1.25)
    ap.add_argument("--only", default="")
    ap.add_argument("--spots", action="store_true", help="also the orb in the four corners (idle, typing, reply)")
    a = ap.parse_args()
    os.environ["QT_SCALE_FACTOR"] = str(a.scale)
    from tests import win_bloom_harness as W
    w, h = round(1920 / a.scale), round(1032 / a.scale)

    class H(W.Host):
        dpr = a.scale
        work = (w, h)

        def runTest(self):
            pass

    H.setUpClass()
    t = H()
    t.setUp()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    only = a.only.split(",") if a.only else None

    def settle(n=40):
        for _ in range(n):
            t.js("root.bloomStageForTests().step(1/30)")
            W.spin(8)

    def snap(name):
        W.spin(300)
        settle()
        W.spin(1300)
        settle()
        t.grab(out / ("%s.png" % name))
        print(name, t.js("root.bloomStageForTests().beatId"), "mask", len(t.bridge.masks[-1]) if t.bridge.masks else None)

    t.js("root.loadingModel = false; root.lstate = 'listening'")
    for i, (name, code) in enumerate(STATES):
        if only and name not in only:
            continue
        t.js(code)
        snap("%02d_%s" % (i, name))
    if a.spots:
        for name, frac in SPOTS[1:]:
            t.bridge.home = [frac[0] * w, frac[1] * h]
            t.bridge.screenChanged.emit()
            for state, code in (("idle", "root.expanded = false; root.sayText = ''; root.card = null"),
                                ("typing", "root.expanded = true"),
                                ("reply", "root.expanded = false; root.trayShown = true; root.sayText = 'Sunny in Lisbon tomorrow, around twenty-two degrees.'")):
                t.js(code)
                snap("spot_%s_%s" % (name, state))
    t.tearDown()
    H.tearDownClass()


if __name__ == "__main__":
    main()
