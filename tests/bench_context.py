"""Per-turn note size and build time, before (the old inline construction) and after (turn_note), on 10 dry fixtures.

Run: python3 tests/bench_context.py        (nothing touches the desktop; the desktop pieces are fixtures)
Tokens are chars / 4. "Before" is a faithful copy of the note code Task.claude had at bb803a5, fed the same inputs."""
import json
import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("XDG_CONFIG_HOME", tempfile.mkdtemp())

import editing  # noqa: E402
import memory  # noqa: E402
import nimbusd  # noqa: E402
import turn_note  # noqa: E402
import video  # noqa: E402
import premiere  # noqa: E402

LOREM = "Settings and preferences for your account profile page"


def windows(n=12, ws=1):
    apps = ["firefox", "kitty", "discord", "Spotify", "code", "Adobe Premiere Pro", "thunar", "obs", "steam", "mpv", "Slack", "chromium"]
    return [{"id": f"0x5581{i:04x}", "app": apps[i % len(apps)], "title": f"{apps[i % len(apps)]} - {LOREM} {i}" * 2,
             "box": [i * 40, 30 + i * 10, 900, 600], "workspace": str(1 + i % 3), "focused": i == 0, "recent": i,
             "lat": [0, 0], "lsize": [900, 600]} for i in range(n)]


def page(n=120, long=False):
    roles = ["link", "button", "textbox", "checkbox", "menuitem", "tab"]
    els = [{"n": i, "role": roles[i % 6], "name": (LOREM + f" item {i}") * (4 if long and i % 5 == 0 else 1)[:400] if False else
            ((LOREM + f" item {i} ") * (6 if long and i % 5 == 0 else 1)).strip(),
            "value": ("typed text " * 8) if i % 17 == 0 else "", "focused": i == 3} for i in range(n)]
    return {"url": "https://www.example.com/watch?v=abcdefghijk&list=PLxyz&index=4&t=120s",
            "title": "Some long page title that repeats the active tab", "tabs": [
                {"id": 100 + i, "active": i == 0, "title": f"Tab number {i} - {LOREM}"} for i in range(14)],
            "page": {"elements": els, "scrollY": 400, "height": 9000}}


def web_old(st, win):
    pg = st["page"]
    els = [f"{e['n']} {e['role']} “{e['name']}”" + (f" value=“{e['value']}”" if e.get("value") else "") +
           (" (focused)" if e.get("focused") else "") for e in pg.get("elements", [])]
    return {"browser_window": win["id"], "url": st.get("url"), "title": st.get("title"),
            "tabs": [f"{t['id']}{' (active)' if t['active'] else ''} {t['title']}" for t in st.get("tabs", [])][:15],
            "page_error": pg.get("error"), "scroll": f"{pg.get('scrollY', 0)}/{pg.get('height', 0)}", "elements": els}


MEDIA = [{"path": f"/home/nicolas/Videos/Recordings/Screen recording 2026-12-1{i} at 21.4{i}.mkv",
          "name": f"Screen recording 2026-12-1{i} at 21.4{i}.mkv", "mb": 123.4 + i, "age_min": 30 * i + 5} for i in range(8)]
PREM = {"status": "ready", "message": "", "version": "26.0", "project": "Client reel", "sequence": "Interview A",
        "playhead_seconds": 12.5, "readOnly": False}
HISTORY = [{"at": time.time(), "request": "make a vertical short from my latest recording " * 2,
            "said": "Done, it is on your Desktop as short.mp4 " * 3, "result": "VIDEO: wrote /home/nicolas/Videos/short.mp4 " * 4}
           for _ in range(6)]
ANSWERS = ["Click: button Save (410,300)", "Type: hello", "Run: ls -la ~/Pictures/Wallpapers -> " + "wallpaper-file-name.jpg\n" * 40]

APP_NOTES = [f"- When using this app, the thing that works is number {i}: press ctrl+k then type the name." for i in range(30)]
NOTE_DIR = tempfile.mkdtemp()


def old_note(turn, text, wins, web, others, video_on, prem_on, results, drawings, hist, guide_state, app):
    focused = next((w for w in wins if w["focused"]), None)
    kf = focused
    note = {"keyboard_focus": f"{kf['app']}: {kf['title']}" if kf else "nothing",
            "windows": [{k: w[k] for k in ("id", "app", "title", "box", "workspace", "focused")} for w in wins],
            "pointer": (500, 400)}
    if others:
        note["other_monitors"] = others
    if focused and nimbusd.load_notes(focused["app"]):
        note["app_notes"] = nimbusd.load_notes(focused["app"])
    if video_on and not guide_state["v"]:
        note["video_tools"] = {"how": video.GUIDE, "recent_videos": MEDIA, "last_edited": None}
        guide_state["v"] = True
    if prem_on and not guide_state["p"]:
        note["premiere"] = {"how": premiere.GUIDE, "panel": PREM["status"], **PREM}
        note["premiere"]["editing_skills"] = {"how": editing.GUIDE, "skills": editing.find_tools(text)}
        guide_state["p"] = True
    if web:
        note["browser"] = web_old(web, {"id": "0x1"})
    if drawings:
        note["your_drawings_on_screen"] = drawings[-8:] + ["(an overlay only you made: remove it with clear_drawing, never by clicking)"]
    if turn == 0:
        note["task"] = text
        if hist:
            note["recent_conversation"] = [{"user": h["request"], "you": h["said"], "result": h["result"]} for h in hist] + [
                "(The task may continue one of these: \"then the wallpapers\", \"the second one\", \"do it again\".)"]
        if nimbusd.DESKTOP_NOTES:
            note["desktop_notes"] = nimbusd.DESKTOP_NOTES
        mem = memory.for_model()
        if mem:
            note["what_you_know_about_the_user"] = mem
        note["mode"] = "dry run: nothing really happens; plan as if each action worked, then finish"
    else:
        note["last_actions"] = results
    return json.dumps(note, ensure_ascii=False)


def new_note(state, turn, text, wins, web, others, video_on, prem_on, results, drawings, hist, guide_state, app):
    focused = next((w for w in wins if w["focused"]), None)
    vn = pn = None
    if video_on and not guide_state["v"]:
        vn = {"how": turn_note.squeeze(video.GUIDE), "recent_videos": turn_note.media_view(video.recent_media()), "last_edited": None}
        guide_state["v"] = True
    if prem_on and not guide_state["p"]:
        pn = {"how": turn_note.squeeze(premiere.GUIDE), **PREM}
        pn["editing_skills"] = {"how": editing.GUIDE, "skills": turn_note.skills_view(editing.find_tools(text))}
        guide_state["p"] = True
    note = turn_note.build(state, turn=turn, text=text, windows=wins, pointer=(500, 400), others=others,
                           notes_for_app=nimbusd.load_notes, focused_app=focused["app"] if focused else "",
                           video=vn, premiere=pn, web=turn_note.page_view(web, {"id": "0x1"}) if web else None,
                           drawings=(drawings[-8:] + ["(an overlay only you made: remove it with clear_drawing, never by clicking)"]) if drawings else None,
                           history=hist, memory=memory.for_model() if turn == 0 else None, dry=True, last_results=results)
    return turn_note.dumps(note)


def scenarios():
    w12, w6 = windows(12), windows(6)
    long_page = page(150, long=True)
    mon = ["HDMI-A-1 (2560x1440): firefox: Some page (id 0xabc); discord: chat (id 0xdef). Not in the screenshot; focus a window there to see and use it."]
    return [  # name, text, turns, kwargs
        ("1 web search (youtube)", "open youtube and search lo-fi beats", 3, dict(wins=w12, web=page(120), app="firefox")),
        ("2 web, long names", "find the cheapest option on this page", 3, dict(wins=w12, web=long_page, app="firefox")),
        ("3 plain desktop, notes", "change the wallpaper to something dark", 3, dict(wins=w12, app="kitty", notes=True)),
        ("4 video edit", "remove the silences from my last screen recording", 3, dict(wins=w6, video_on=True, app="kitty")),
        ("5 premiere", "in premiere cut the clip at the playhead and sync audio", 4, dict(wins=w12, prem_on=True, app="Adobe Premiere Pro")),
        ("6 two monitors", "move discord to the other screen", 2, dict(wins=w12, others=mon, app="discord")),
        ("7 long history", "do it again but bigger", 2, dict(wins=w6, hist=HISTORY, app="kitty")),
        ("8 drawing overlay", "circle the save button", 2, dict(wins=w6, drawings=[{"kind": "circle", "at": [10, 20]}] * 12, app="firefox")),
        ("9 long action results", "list my wallpapers then pick one", 3, dict(wins=w12, app="kitty", long_results=True)),
        ("10 web + premiere + video", "put the clip from this page into premiere and grade it", 4,
         dict(wins=w12, web=page(100), prem_on=True, video_on=True, app="firefox")),
    ]


def run(fn_name):
    import copy
    results = []
    for name, text, turns, kw in scenarios():
        guide = {"v": False, "p": False}
        state = turn_note.NoteState()
        sizes, times = [], []
        for turn in range(turns):
            res = [ANSWERS[2] if kw.get("long_results") else ANSWERS[0], ANSWERS[1]] if turn else []
            args = (turn, text, kw["wins"], kw.get("web"), kw.get("others"), kw.get("video_on"), kw.get("prem_on"), res,
                    kw.get("drawings"), kw.get("hist"), guide, kw["app"])
            best, out, after = 1e9, "", None
            for _ in range(5):   # each repeat starts from the same per-task state; the first one is kept
                g, st = dict(guide), copy.deepcopy(state)
                a = args[:-2] + (g,) + args[-1:]
                t = time.perf_counter()
                out_i = old_note(*a) if fn_name == "old" else new_note(st, *a)
                best = min(best, (time.perf_counter() - t) * 1000)
                if after is None:
                    out, after = out_i, (g, st)
            guide.update(after[0])
            state = after[1]
            sizes.append(len(out))
            times.append(best)
        results.append((name, sum(sizes), sum(times), sizes))
    return results


def main():
    # app notes for the focused apps
    os.makedirs(nimbusd.NOTES_DIR, exist_ok=True)
    for app in ("kitty", "firefox", "Adobe Premiere Pro", "discord"):
        open(nimbusd._note_path(app), "w").write("\n".join(APP_NOTES) + "\n")
    premiere.readiness = lambda: dict(PREM)
    video.recent_media = lambda *a, **k: MEDIA
    old, new = run("old"), run("new")
    print(f"{'scenario':32} {'turns':>5} {'old tok':>8} {'new tok':>8} {'saved':>6} {'old ms':>8} {'new ms':>8}")
    to, tn = 0, 0
    for (n, so, mo, _), (_, sn, mn, _) in zip(old, new):
        to, tn = to + so, tn + sn
        print(f"{n:32} {len(_):>5} {so // 4:>8} {sn // 4:>8} {100 - 100 * sn // so:>5}% {mo:>8.2f} {mn:>8.2f}")
    print(f"{'TOTAL':32} {'':>5} {to // 4:>8} {tn // 4:>8} {100 - 100 * tn // to:>5}%")


if __name__ == "__main__":
    main()
