#!/usr/bin/env python3
"""Stills of the setup wizard and the care reminders, said by the orb, in the REAL shell (tests/morph/shell_harness.py): the
wizard's own step screens run unseen, the daemon events below are the ones the real daemon sends, the pill is what the stage
draws. Nothing is mocked inside Nimbus.

  QT_SCALE_FACTOR=1.3333 python3 tests/morph/onboarding_stills.py --out DIR [--only welcome,brain] [--list]

Offscreen, software renderer. Nothing talks to a daemon, a microphone or the network.
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
import shell_harness as H

STEPS = ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"]
OPENAI = {"id": "openai", "name": "OpenAI", "has": False}
KEYS = [OPENAI, {"id": "gemini", "name": "Google Gemini", "has": False}, {"id": "minimax", "name": "MiniMax", "has": False}, {"id": "deepseek", "name": "DeepSeek", "has": False}]


class Rig:
    def __init__(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'"); self.h.pump(300)

    def ev(self, name, data): self.h.event(name, data)
    def js(self, code): return self.h.run(code)
    def stage(self, code): return self.h.stage(code)
    def pump(self, ms=250): self.h.pump(ms)

    def ready(self, status="todo", setup=None, persona=None, phase="first_run"):
        steps = [{"id": i, "status": status, "msg": "", "required": i == "brain", "applies": True, "new": False} for i in STEPS]
        self.ev("ready", {"onboarding": {"phase": phase, "current": "welcome", "steps": steps, "persona": persona or {"os": "linux", "desktop": "hyprland", "hasClaude": True, "localServers": ["Ollama"]}},
                          "setup": setup if setup is not None else {"claude": True, "claude_signed_in": True}, "keys": KEYS})
        self.pump(500)

    def go(self, step):
        """Show one wizard step (single mode: no `onboarding_set` writes), as the Settings > Setup page does."""
        self.js("root.onboardWizard.closeWizard('single')"); self.pump(100)
        self.js("root.onboardWizard.openWizard({mode: 'single', step: %s})" % json.dumps(step)); self.pump(500)

    def act(self, d): self.js("root.bloomStageForTests().runAct({k: 'onb', d: %s})" % json.dumps(d)); self.pump(300)
    def submit(self, text): self.stage("st.pillItem.submitted(%s)" % json.dumps(text)); self.pump(300)
    def beat(self): return self.js("(function(b){ return {id: b.id, label: b.label, text: b.text, sub: b.sub, value: b.value, rows: b.rows.map(r => r.text + ' | ' + (r.note || '')), acts: b.acts.map(a => a.t)} })(root.bloomStageForTests().beat)")
    def sent(self): return [json.loads(x) for x in self.h.q("client", "o.writes")]
    def card(self, d): self.ev("card", d); self.pump(400)
    def clear_card(self): self.js("root.card = null"); self.pump(300)

    def snap(self, out, name):
        for _ in range(60):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(4)
        self.h.pump(1100)
        for _ in range(80):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(4)
        c = self.js("root.bloomStageForTests().orbCenter")
        cx, cy = c.x(), c.y()
        s = float(os.environ.get("QT_SCALE_FACTOR", "1"))
        w, hh = 1060 * s, 380 * s
        self.h.snap(os.path.join(out, name + ".png"), (max(0, cx * s - 280 * s), max(0, cy * s - 230 * s), w, hh))
        b = self.beat()
        print("%-26s %-34s %s" % (name, b["id"], b["label"]))


def scenarios():
    S = {}
    def sc(name):
        def deco(fn): S[name] = fn; return fn
        return deco

    @sc("01_welcome")
    def _(r): r.ready(); r.go("welcome")
    @sc("02_private")
    def _(r): r.ready(); r.go("welcome"); r.act({"do": "private"})
    @sc("03_brain")
    def _(r): r.ready(); r.go("brain"); r.ev("servers_found", {"servers": [{"name": "Ollama", "url": "http://127.0.0.1:11434/v1", "kind": "ollama"}]})
    @sc("04_brain_signing_in")
    def _(r): r.ready(setup={"claude": True, "claude_signed_in": False}); r.go("brain"); r.act({"do": "choose", "choice": "claude"})
    @sc("05_brain_no_local_server")
    def _(r): r.ready(); r.go("brain"); r.ev("servers_found", {"servers": []}); r.act({"do": "choose", "choice": "local"})
    @sc("06_brain_which_provider")
    def _(r): r.ready(); r.go("brain"); r.act({"do": "choose", "choice": "key"})
    @sc("07_brain_the_key")
    def _(r): r.ready(); r.go("brain"); r.act({"do": "choose", "choice": "key"}); r.act({"do": "provider", "id": "openai"})
    @sc("08_brain_key_refused")
    def _(r):
        r.ready(); r.go("brain"); r.act({"do": "choose", "choice": "key"}); r.act({"do": "provider", "id": "openai"}); r.submit("sk-not-a-real-key-123456")
        r.ev("brain_result", {"ok": False, "kind": "key", "code": "key_invalid", "detail": "Incorrect API key provided"}); r.pump(300)
    @sc("09_brain_connected")
    def _(r):
        r.ready(); r.go("brain"); r.act({"do": "choose", "choice": "key"}); r.act({"do": "provider", "id": "openai"}); r.submit("sk-not-a-real-key-123456")
        r.ev("brain_result", {"ok": True, "kind": "key", "last4": "3456", "ms": 812}); r.pump(300)
    @sc("10_how_to_talk")
    def _(r): r.ready(); r.go("mic")
    @sc("11_talk_shortcut")
    def _(r):
        r.ready(); r.go("hotkey")
        r.ev("hypr_binds", {"kind": "hyprland", "actions": [{"id": "talk", "label": "Talk", "chord": "Super+Space", "default": "Super+Space"}], "diff": "", "lines": [], "changed": False})
        r.pump(300); r.ev("hotkey_result", {"combo": "Super+Space", "ok": True}); r.pump(300)
    @sc("12_talk_shortcut_changing")
    def _(r):
        S["11_talk_shortcut"](r); r.act({"do": "hk_change"})
        flow = "root.bloomStageForTests().onboardingFlow"
        r.js("%s.keyDown({key: 0x01000023, modifiers: 0x04000000 | 0x08000000, isAutoRepeat: false})" % flow); r.pump(200)      # Ctrl + Alt held
    @sc("13_microphone_ask")
    def _(r):
        r.ready(); r.go("mic"); r.act({"do": "howtalk", "mode": "key"})
        r.ev("mic_devices", {"devices": [{"id": "hx", "name": "HyperX QuadCast", "default": True}], "selected": "hx", "permission": "unknown"}); r.pump(300)
    @sc("14_no_microphone")
    def _(r):
        r.ready(); r.go("mic"); r.act({"do": "howtalk", "mode": "key"}); r.ev("mic_devices", {"devices": [], "selected": "", "permission": "unknown"}); r.pump(300)
    @sc("15_speech_model")
    def _(r):
        S["13_microphone_ask"](r); r.ev("perm", {"id": "mic", "status": "granted"}); r.ev("voice_status", {"phase": "downloading", "pct": 30, "detail": "142 of 480 MB"}); r.pump(300)
    @sc("16_microphone_test")
    def _(r):
        S["13_microphone_ask"](r); r.ev("perm", {"id": "mic", "status": "granted"}); r.ev("voice_status", {"phase": "ready"}); r.pump(200)
        for lv in (0.3, 0.02, 0.3, 0.02):
            r.ev("mic_level", {"level": lv, "peak": lv}); r.pump(120)
    @sc("17_spoken_replies")
    def _(r):
        r.ready(); r.go("voicereply")
        r.ev("tts_voices", {"available": True, "output": True, "voices": [{"id": "aria", "name": "Aria"}, {"id": "ryan", "name": "Ryan"}], "mode": "short", "sentence": "Your timer is set for ten minutes"}); r.pump(300)
    @sc("18_choosing_a_voice")
    def _(r): S["17_spoken_replies"](r); r.act({"do": "talkback", "mode": "short"})
    @sc("19_voice_could_not_install")
    def _(r):
        r.ready(); r.go("voicereply")
        r.ev("tts_voices", {"available": False, "output": True, "voices": [], "fix": {"label": "Install a voice"}}); r.ev("tts_install", {"state": "failed"}); r.pump(300)
    @sc("20_permission_screen")
    def _(r):
        r.ready(); r.go("connect")
        for i in ("screen_capture", "input_control", "notifications"): r.ev("perm", {"id": i, "status": "denied"})
        r.pump(2200)
    @sc("21_permission_click")
    def _(r): S["20_permission_screen"](r); r.act({"do": "perm_no"})
    @sc("22_permission_notifications")
    def _(r): S["21_permission_click"](r); r.act({"do": "perm_no"})
    @sc("23_connections")
    def _(r):
        r.ready(); r.go("connect")
        for i in ("screen_capture", "input_control", "notifications"): r.ev("perm", {"id": i, "status": "granted"})
        r.ev("pair", {"browsers": [{"id": "chrome", "name": "Chrome"}]}); r.pump(2200)
    @sc("24_pairing_the_browser")
    def _(r): S["23_connections"](r); r.act({"do": "pair_open"}); r.ev("pair", {"browsers": [{"id": "chrome", "name": "Chrome"}], "code": "482913"}); r.pump(300)
    @sc("25_try_something")
    def _(r):
        r.ready(); r.go("try")
        r.ev("tryit", {"chips": [{"id": "screen", "label": "What’s on my screen?", "run": "what is on my screen"}, {"id": "timer", "label": "Set a timer for five minutes", "run": "timer 5 minutes"}, {"id": "dl", "label": "Open my downloads", "run": "open downloads"}], "last": None}); r.pump(300)
    @sc("26_all_set")
    def _(r):
        S["25_try_something"](r); r.ev("first_win", {"id": "timer", "ms": 900}); r.pump(200); r.act({"do": "try_done"})
    @sc("27_finish_later")
    def _(r): r.ready(); r.js("root.onboardWizard.openWizard({mode: 'full'})"); r.pump(300); r.js("root.onboardWizard.askLeave()"); r.pump(300)
    @sc("28_first_setup_nudge")
    def _(r):
        r.ready(status="todo", phase="incomplete"); r.js("root.onboardWizard._closedUnfinished = true"); r.pump(400)
    # ---- care: the reminders the daemon sends (breaks.py, the posture coach, reminders)
    @sc("30_care_water")
    def _(r): r.ready(phase="done", status="ok"); r.card({"type": "info", "icon": "water_drop", "title": "Water", "kind": "water", "text": "Time for a glass of water. 5 of 8 glasses today.", "cups": 5, "goal": 8, "snooze_left": True, "at": time.time()})
    @sc("31_care_eye")
    def _(r): r.ready(phase="done", status="ok"); r.card({"type": "info", "icon": "visibility", "title": "Eye break", "kind": "eye", "text": "Look at something 20 feet away for 20 seconds.", "seconds": 20, "snooze_left": True, "at": time.time()})
    @sc("32_care_stretch")
    def _(r): r.ready(phase="done", status="ok"); r.card({"type": "info", "icon": "self_improvement", "title": "Stretch", "kind": "stretch", "text": "Stand up, roll your shoulders and fix your posture.", "snooze_left": True, "at": time.time()})
    @sc("33_care_break")
    def _(r): r.ready(phase="done", status="ok"); r.card({"type": "break", "icon": "self_improvement", "title": "Posture coach", "text": "You have been sitting a while. A stretch might help.", "buttons": [{"label": "Snooze 30 min", "what": "posture_snooze", "quiet": True}, {"label": "Done", "what": "posture_done", "primary": True}]})
    @sc("34_care_reminder")
    def _(r): r.ready(phase="done", status="ok"); r.card({"type": "ring", "kind": "reminder", "id": "r1", "label": "Call the dentist.", "snooze": True})
    return S


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/onb-stills"); ap.add_argument("--only", default=""); ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    S = scenarios()
    if a.list:
        print("\n".join(S)); return
    os.makedirs(a.out, exist_ok=True)
    want = [x for x in a.only.split(",") if x]
    for name, fn in S.items():
        if want and not any(name.startswith(w) or w in name for w in want): continue
        r = Rig()
        try:
            fn(r); r.snap(a.out, name)
        finally:
            r.h.close()
        if H.WARNINGS: print("WARN", H.WARNINGS[:3]); del H.WARNINGS[:]

if __name__ == "__main__":
    main()
