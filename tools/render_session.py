#!/usr/bin/env python3
"""Render a whole Nimbus session offscreen as an MP4: the real shell/shell.qml (Quickshell stubbed, see
tests/morph/shell_harness.py), at real size, on a wallpaper. Always offscreen, no window is opened.

  python3 tools/render_session.py --wall dark.png --out /tmp/sess            idle, click, expand, type, run, speak, done, collapse
  python3 tools/render_session.py --wall mid.png --story error               a task that fails
  python3 tools/render_session.py --wall bright.png --story review           a review-pause countdown
  python3 tools/render_session.py --wall dark.png --story cards              a result card anchored to the orb

Frames are timestamped as they are grabbed, so the MP4 plays at the speed the shell really ran (the software renderer
may drop below 60 fps; the encoder repeats frames, it never speeds them up). Stills for each beat land beside the MP4.
"""
import argparse, os, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tests", "morph"))
import shell_harness as H

CROP = (360, 380, 1200, 700)     # x, y, w, h on the 1920x1080 screen: the bar window area around the bottom-centre orb
TYPED = "open my last invoice and email it to Sam"


class Rec:
    def __init__(self, h, out, name, crop):
        self.h, self.out, self.name, self.crop = h, out, name, crop
        self.dir = tempfile.mkdtemp(prefix="sess-")
        self.frames = []          # (path, t)
        self.t0 = time.time()
        self.stills = {}

    def grab(self):
        p = os.path.join(self.dir, "f%05d.jpg" % len(self.frames))
        img = self.h.view.grabWindow().copy(*self.crop)
        img.save(p, "JPG", 94)
        self.frames.append((p, time.time() - self.t0))

    def run(self, ms, every=16):
        end = time.time() + ms / 1000.0
        while time.time() < end:
            self.h.pump(every)
            self.grab()

    def still(self, label):
        self.h.view.grabWindow().copy(*self.crop).save(os.path.join(self.out, "%s_%s.png" % (self.name, label)))

    def finish(self, fps=30):
        lst = os.path.join(self.dir, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for i, (p, t) in enumerate(self.frames):
                d = (self.frames[i + 1][1] - t) if i + 1 < len(self.frames) else 0.04
                f.write("file '%s'\nduration %.4f\n" % (p, max(d, 0.001)))
            f.write("file '%s'\n" % self.frames[-1][0])
        mp4 = os.path.join(self.out, self.name + ".mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-vf", "fps=%d,format=yuv420p" % fps,
                        "-c:v", "libx264", "-crf", "18", mp4], check=True)
        shutil.rmtree(self.dir, ignore_errors=True)
        n = len(self.frames); dur = self.frames[-1][1]
        print("%s: %d frames in %.1f s (%.1f grabs/s) -> %s" % (self.name, n, dur, n / dur, mp4))
        return mp4


def ev(h, name, data):
    h.event(name, data)


def story_full(h, r):
    h.exec("root.driveConsent = true")
    h.q("client", "(o.running = true)")
    r.run(1800); r.still("1_idle")
    h.exec("root.toggle()")
    r.run(250); r.still("2_expanding")
    r.run(900); r.still("3_expanded")
    for i in range(1, len(TYPED) + 1):
        h.exec("root.input.text = %s" % H.js(TYPED[:i]))
        r.run(45)
    r.run(500); r.still("4_typed")
    h.exec("root.send(root.input.text || %s)" % H.js(TYPED))
    r.run(1500); r.still("5_thinking")
    ev(h, "status", "Working…")
    r.run(700)
    ev(h, "screenshot", {})
    r.run(1100); r.still("6_screenshot")
    ev(h, "step", {"id": "s1", "label": "Click Invoices", "icon": "ads_click", "points": []})
    r.run(1600); r.still("7_click")
    ev(h, "step", {"id": "s2", "label": "Type “Sam”", "icon": "keyboard", "points": []})
    r.run(1600); r.still("8_type")
    ev(h, "result", {"id": "s2", "ok": True})
    h.exec("root.status = 'Writing the reply'")
    r.run(900)
    h.exec("root.level = 0")
    ev(h, "exit", {"ok": True, "ms": 6200})
    h.exec("root.sayText = 'Done. I emailed the March invoice to Sam.'")
    r.run(300); r.still("9_done")
    for i in range(14):                      # speaking
        h.exec("root.speakLevel = %f" % (0.25 + 0.5 * abs(((i * 37) % 10) / 10.0)))
        r.run(220)
    r.still("10_speaking")
    r.run(6500); r.still("11_collapsing")
    r.run(2500); r.still("12_orb_again")


def story_voice(h, r):
    """Hands-free: the bar never opens, the orb alone shows listening, thinking, the steps, speaking and done."""
    h.exec("root.driveConsent = true")
    h.q("client", "(o.running = true)")
    r.run(1500); r.still("1_idle")
    h.exec("root.listening = true; root.partial = 'what is the weather in Lisbon'")
    for i in range(30):
        h.exec("root.level = %f" % (0.15 + 0.6 * abs(((i * 53) % 10) / 10.0)))
        r.run(60)
    r.still("2_listening")
    h.exec("root.listening = false; root.level = 0; root.send('what is the weather in Lisbon')")
    r.run(1500); r.still("3_thinking")
    ev(h, "screenshot", {})
    r.run(1000); r.still("4_screenshot")
    ev(h, "step", {"id": "s1", "label": "Click Search", "icon": "ads_click", "points": []})
    r.run(1500); r.still("5_click")
    ev(h, "step", {"id": "s2", "label": "Type “Lisbon weather”", "icon": "keyboard", "points": []})
    r.run(1500); r.still("6_type")
    ev(h, "result", {"id": "s2", "ok": True})
    ev(h, "exit", {"ok": True, "ms": 4100})
    h.exec("root.sayText = 'Sunny in Lisbon, twenty two degrees.'")
    for i in range(16):
        h.exec("root.speakLevel = %f" % (0.2 + 0.55 * abs(((i * 37) % 10) / 10.0)))
        r.run(200)
    r.still("7_speaking")
    h.exec("root.speakLevel = 0")
    r.run(4000); r.still("8_after")
    r.run(3000)


def story_error(h, r):
    h.exec("root.driveConsent = true")
    h.q("client", "(o.running = true)")
    r.run(1200)
    h.exec("root.send('open the report')")
    r.run(1500)
    ev(h, "step", {"id": "s1", "label": "Click Reports", "icon": "ads_click", "points": []})
    r.run(1500)
    ev(h, "result", {"id": "s1", "ok": False, "error": "no such button"})
    ev(h, "exit", {"ok": False, "error": "The page did not load"})
    r.run(300); r.still("1_error")
    r.run(3500); r.still("2_error_later")
    r.run(8000); r.still("3_after")


def story_review(h, r):
    h.exec("root.driveConsent = true")
    h.q("client", "(o.running = true)")
    r.run(1200)
    h.exec("root.send('send the email to Sam')")
    r.run(1200)
    ev(h, "review", {"id": "r1", "category": "send", "label": "Send the email", "short": "Send", "seconds": 5, "kind": "keyboard"})
    r.run(1000); r.still("1_countdown")
    r.run(2400); r.still("2_countdown_late")
    ev(h, "review_end", {"id": "r1", "outcome": "sent"})
    r.run(1800)
    ev(h, "exit", {"ok": True, "ms": 5200})
    r.run(2500); r.still("3_after")


def story_cards(h, r):
    r.run(1000)
    ev(h, "card", {"type": "answer", "title": "Weather", "text": "Sunny in Lisbon, 22 degrees, light breeze from the west."})
    r.run(2500); r.still("1_card")
    r.run(2500)


STORIES = {"full": story_full, "voice": story_voice, "error": story_error, "review": story_review, "cards": story_cards}

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wall", default="dark", help="dark|mid|bright or an image path")
    ap.add_argument("--story", default="full", choices=sorted(STORIES))
    ap.add_argument("--out", default="session_out")
    ap.add_argument("--name")
    ap.add_argument("--reduced", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    h = H.Harness(bg=a.wall, reduced=a.reduced)
    wall = os.path.splitext(os.path.basename(a.wall))[0]
    r = Rec(h, a.out, a.name or "%s_%s%s" % (a.story, wall, "_reduced" if a.reduced else ""), CROP)
    try:
        h.pump(500)
        STORIES[a.story](h, r)
        r.finish()
    finally:
        h.close()
