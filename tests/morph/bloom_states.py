#!/usr/bin/env python3
"""Real-state stills: drives the real shell/shell.qml (Quickshell stubbed) through the states Nimbus really has and saves a
crop around the orb for each. Used by hand and by tests/test_bloom_shell.py.

  QT_SCALE_FACTOR=1.3333 python3 tests/morph/bloom_states.py --out DIR [--only idle,timer]
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import shell_harness as H

NOW = lambda: int(time.time() * 1000)


def ev(name, data):
    return "root.onClient(JSON.stringify(%s))" % json.dumps({"ev": name, "data": data})


def card(d):
    return ev("card", d)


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
    ("convert", card({"type": "convert", "from": "100 USD", "to": "92.40 EUR"})),
    ("permission", "root.card = null; root.confirm = {id: 'c1', summary: 'Delete both clips for good?', countdown_s: 60, t0: Date.now(), irreversible: true}"),
    ("review", "root.confirm = null; " + ev("review", {"id": "r1", "category": "social", "label": "Post this to your public channel?", "short": "Post", "seconds": 8, "t0_ms": NOW()})),
    ("password", "root.review = null; " + ev("ask_secret", {"id": "k1", "label": "Administrator password", "key": "Password", "hint": "Needed once, to install the update"})),
    ("pair", "root.repo.secret = null; " + ev("phone_pair_card", {"id": "p1", "state": "waiting", "qr": ["1010101", "0101010", "1010101", "0111110", "1010101", "0101010", "1010101"], "where": "192.168.0.24:8477", "expires_in_s": 280, "total_s": 300})),
    ("error", "root.phonePair = null; root.busy = false; root.trayShown = true; root.errorText = 'The page did not load'"),
    ("menu", "root.errorText = ''; root.bloomStageForTests().openMenu(true)"),
    ("typing", "root.bloomStageForTests().openMenu(false); root.expanded = true"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    h = H.Harness()
    only = a.only.split(",") if a.only else None
    h.exec("root.loadingModel = false; root.lstate = 'listening'")
    for i, (name, code) in enumerate(STATES):
        if only and name not in only:
            continue
        for part in code.split(";") if False else [code]:
            h.exec(part)
        h.pump(300)
        for _ in range(40):
            h.exec("root.bloomStageForTests().step(1/30)"); h.pump(8)
        h.pump(1300)
        for _ in range(40):
            h.exec("root.bloomStageForTests().step(1/30)"); h.pump(8)
        c = h.orb_centre()
        h.snap(os.path.join(a.out, "%02d_%s.png" % (i, name)), (max(0, c[0] - 560), max(0, c[1] - 330), 1120, 460))
        print(name, h.run("root.bloomStageForTests().beatId"))
    print("warnings:", H.WARNINGS[:10])
    h.close()


if __name__ == "__main__":
    main()
