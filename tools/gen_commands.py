#!/usr/bin/env python3
"""Writes docs/COMMANDS.md: every instant command Nimbus understands without a model, with example phrases.

The list is read from the code, not typed by hand: quick.RULES (the everyday commands), the video and Premiere quick
matchers and the browser video rules in nimbusd.py. Each example phrase below is run through the real matcher, and the
script fails when a phrase stops matching or when a quick.py rule has no example, so the document cannot drift.

    python3 tools/gen_commands.py            # rewrite docs/COMMANDS.md
    python3 tools/gen_commands.py --check    # exit 1 when docs/COMMANDS.md is out of date (the tests use this)
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "docs", "COMMANDS.md")

import quick  # noqa: E402

# quick.py rules by function name: (section, example phrases). The first phrase of a rule is the one shown first.
QUICK_DOCS: dict[str, tuple[str, list[str]]] = {
    "_time": ("Time, timers and reminders", ["what time is it", "time"]),
    "_date": ("Time, timers and reminders", ["what's the date", "what day is it"]),
    "_timer1": ("Time, timers and reminders", ["set a 5 minute timer for pasta", "10 minute timer"]),
    "_timer2": ("Time, timers and reminders", ["timer for 90 seconds"]),
    "_alarm": ("Time, timers and reminders", ["set an alarm for 7 am"]),
    "_remind_in": ("Time, timers and reminders", ["remind me in 20 minutes to stretch"]),
    "_remind_in2": ("Time, timers and reminders", ["remind me to stretch in 20 minutes"]),
    "_remind_at": ("Time, timers and reminders", ["remind me at 6 pm to call mom"]),
    "_remind_at2": ("Time, timers and reminders", ["remind me to call mom at 6 pm"]),
    "_cancel": ("Time, timers and reminders", ["cancel the timer", "clear all reminders"]),
    "_timers": ("Time, timers and reminders", ["how much time is left", "show my timers"]),
    "_weather": ("Weather, maths and conversions", ["what's the weather", "weather in Mumbai tomorrow"]),
    "_calc": ("Weather, maths and conversions", ["15% of 240", "twelve times seven", "square root of 144"]),
    "_convert": ("Weather, maths and conversions", ["5 miles in km", "70 fahrenheit in celsius", "100 dollars to rupees"]),
    "_convert2": ("Weather, maths and conversions", ["how many cups are in a litre"]),
    "_shot": ("Screen and system", ["take a screenshot", "screenshot this window", "take a screenshot of an area"]),
    "_bright": ("Devices", ["brightness 40", "brighter", "turn the brightness down"]),
    "_radio": ("Devices", ["turn off wifi", "turn on bluetooth", "turn on airplane mode"]),
    "_bt": ("Devices", ["connect my headphones", "disconnect my headphones"]),
    "_audio": ("Devices", ["switch audio to headphones"]),
    "_audio_list": ("Devices", ["what are my audio outputs", "show my bluetooth devices"]),
    "_audio_app": ("Devices", ["play spotify on my headphones"]),
    "_audio_vol": ("Devices", ["set headphones volume to 40", "turn the speakers up"]),
    "_audio_mute": ("Devices", ["mute my headphones"]),
    "_mic": ("Devices", ["mute the mic", "unmute my microphone"]),
    "_read_aloud": ("Devices", ["read the selected text aloud"]),
    "_tts_mute": ("Devices", ["mute replies", "unmute replies"]),
    "_dnd": ("Devices", ["do not disturb on", "turn off dnd"]),
    "_night": ("Devices", ["turn on night light", "turn off night mode"]),
    "_lock": ("Devices", ["lock the screen"]),
    "_power": ("Devices", ["sleep", "restart", "shut down"]),
    "_nimbus_settings": ("Devices", ["open settings", "nimbus settings"]),
    "_settings": ("Devices", ["open wifi settings", "open bluetooth settings"]),
    "_top": ("Screen and system", ["what's eating my GPU", "what's hogging my RAM"]),
    "_top_most": ("Screen and system", ["which app uses the most RAM"]),
    "_sys": ("Screen and system", ["battery", "disk space", "cpu usage"]),
    "_ip": ("Screen and system", ["what's my IP address"]),
    "_np": ("Media", ["what song is this"]),
    "_demo": ("Screen and system", ["show me all your animations", "orb demo"]),
    "_fwd": ("Media", ["skip forward 30 seconds"]),
    "_back": ("Media", ["go back 10 seconds", "rewind"]),
    "_restart": ("Media", ["restart the song"]),
    "_shuf": ("Media", ["shuffle on", "turn off repeat"]),
    "_remember": ("Memory", ["remember that my dog is called Biscuit"]),
    "_forget": ("Memory", ["forget about my dog"]),
    "_unforget": ("Memory", ["undo forget everything"]),
    "_memory": ("Memory", ["what do you know about me"]),
    "_home": ("Memory", ["I live in Mumbai"]),
    "_agenda": ("Calendar and mail (one-time setup, see the README)", ["what's on my calendar", "do I have any meetings tomorrow"]),
    "_next_event": ("Calendar and mail (one-time setup, see the README)", ["when is my next meeting"]),
    "_add_event": ("Calendar and mail (one-time setup, see the README)", ["add dentist to my calendar tomorrow"]),
    "_mail": ("Calendar and mail (one-time setup, see the README)", ["any new email from Sam", "check my email"]),
    "_compose": ("Calendar and mail (one-time setup, see the README)", ["email Sam about lunch saying see you at one"]),
    "_note": ("Notes, files and clipboard", ["note that the wifi password is on the fridge"]),
    "_notes": ("Notes, files and clipboard", ["read my notes"]),
    "_clip": ("Notes, files and clipboard", ["what's in my clipboard"]),
    "_brief": ("Daily brief", ["what's on my day", "daily brief"]),
    "_brief_time": ("Daily brief", ["set my daily brief for 8 am"]),
    "_brief_off": ("Daily brief", ["turn off my daily brief"]),
    "_brief_speak_on": ("Daily brief", ["read out my daily brief"]),
    "_brief_speak_off": ("Daily brief", ["stop reading my daily brief"]),
    "_brief_status": ("Daily brief", ["when is my daily brief set"]),
    "_focus_start": ("Focus sessions", ["start a 25 minute focus session", "focus for 45 minutes on the report"]),
    "_focus_pause": ("Focus sessions", ["pause the focus session"]),
    "_focus_resume": ("Focus sessions", ["resume the focus session"]),
    "_focus_stop": ("Focus sessions", ["stop the focus session"]),
    "_focus_extend": ("Focus sessions", ["add 10 minutes to the focus session"]),
    "_focus_status": ("Focus sessions", ["how is my focus going"]),
    "_focus_stats": ("Focus sessions", ["how much have I focused today"]),
    "_focus_week": ("Focus sessions", ["how much did I focus this week"]),
    "_todo_add1": ("Notes, files and clipboard", ["add milk to my todo list"]),
    "_todo_add2": ("Notes, files and clipboard", ["todo: call the bank"]),
    "_todo_list": ("Notes, files and clipboard", ["what's on my todo list"]),
    "_note_search": ("Notes, files and clipboard", ["what did I note about the gate"]),
    "_notes_dir": ("Notes, files and clipboard", ["use ~/Documents/Notes as my notes folder"]),
    "_todo_done": ("Notes, files and clipboard", ["done with the milk"]),
    "_clipboard_assistant": ("Notes, files and clipboard", ["show my clipboard history", "paste the second thing I copied", "clean my clipboard"]),
    "_lastdl": ("Notes, files and clipboard", ["open my last download"]),
    "_find": ("Notes, files and clipboard", ["find the file called invoice"]),
    "_win": ("Windows", ["minimize", "maximize this window", "fullscreen"]),
    "_movews": ("Windows", ["move this to workspace 2"]),
    "_gotodesk": ("Windows", ["go to desktop 2"]),
    "_kill": ("Windows", ["force quit firefox"]),
    "_closeapp": ("Windows", ["close chrome"]),
    "_snap": ("Windows", ["snap this window to the left"]),
    "_snap2": ("Windows", ["move this window to the top right"]),
    "_tomonitor": ("Windows", ["move this window to the next monitor"]),
    "_restorewin": ("Windows", ["restore this window"]),
    "_pinwin": ("Windows", ["pin this window"]),
    "_reveal": ("Notes, files and clipboard", ["show my last download in its folder"]),
    "_recent": ("Notes, files and clipboard", ["show my recent files"]),
    "_trashdl": ("Notes, files and clipboard", ["move my last download to the trash"]),
}

# Rules that other features own and document themselves (README sections, their own modules): stickies, calendar and mail
# follow-ups, cloud files, sending to a phone, modes, the phone and widget catch-alls. Rules defined in other modules
# (notifications.py, tasks_notes.py, messaging.py) are not listed here at all.
EXEMPT = {"_sticky", "_add_meeting", "_mail_reply", "_confirm_pending", "_cancel_pending", "_cloud_find", "_cloud_find2",
          "_to_phone", "_to_telegram", "_profile_set", "_profile_off", "_profile_status", "_profile_auto", "_phone", "_widget",
          # documented in their own README sections (inbox triage, meetings and recordings, memory review, triggers, invoices,
          # scam checks, game mode, the colour picker, mail follow-ups and unsubscribe, the gameplay clipper, undo)
          "_", "_inbox_rule", "_invoice", "_scam", "_game_mode", "_palette", "_followup", "_trigger_voice",
          "_clip_buffer", "_clip_last", "_clip_mark", "_clip_premiere", "_clip_that",
          "_meeting_archive", "_meeting_call", "_meeting_draft", "_meeting_mark", "_meeting_missed", "_meeting_notes",
          "_meeting_recipe", "_meeting_recipes", "_meeting_start", "_meeting_status", "_meeting_stop",
          "_mem_auto", "_mem_delete", "_mem_edit", "_mem_export", "_mem_pending", "_mem_resolve", "_mem_wipe", "_mem_wipe_ok",
          "_tl_exclude", "_tl_off", "_tl_on", "_tl_pause", "_tl_purge", "_tl_resume", "_tl_retention", "_tl_search", "_tl_status",
          "_unsub_go", "_unsub_no", "_unsub_pick", "_unsub_scan",
          # per-app volume only answers on Windows while that app is making sound, so it cannot be a fixed example
          "_app_mute", "_app_set", "_app_nudge",
          # focusing an open window answers only while a window of that name is open, so it cannot be a fixed example
          "_switch_window",
          # documented in their own README sections (skill packs, selection rewrite, break nudges, spending and budgets, YouTube)
          "_skill_install", "_skill_confirm", "_rewrite", "_breaks", "_fin_import", "_fin_ask", "_fin_receipt", "_fin_confirm",
          "_fin_cancel", "_fin_export", "_subs_list", "_subs_remind", "_subs_dismiss", "_budget_set", "_budget_status",
          "_budget_remove", "_category_rule", "_yt_meta", "_yt_pick"}


def rule_names() -> list[str]:
    """The quick.py rules that QUICK_DOCS has to cover."""
    return [fn.__name__ for _, fn in quick.RULES if fn.__module__ == quick.__name__ and fn.__name__ not in EXEMPT]


SECTION_ORDER = ["Time, timers and reminders", "Weather, maths and conversions", "Screen and system", "Devices", "Media",
                 "Windows", "Notes, files and clipboard", "Memory", "Daily brief", "Focus sessions", "Calendar and mail (one-time setup, see the README)"]


def quick_rows() -> tuple[dict[str, list[tuple[str, str, str]]], list[str]]:
    """({section: [(phrase, label, action)]}, problems)"""
    names = rule_names()
    problems = [f"quick.py rule {n} has no entry in QUICK_DOCS" for n in names if n not in QUICK_DOCS]
    problems += [f"QUICK_DOCS lists {n}, which is not a quick.py rule" for n in QUICK_DOCS if n not in names]
    sections: dict[str, list[tuple[str, str, str]]] = {}
    real_find, real_win = quick.notes.find_open_todo, quick.WIN
    quick.notes.find_open_todo = lambda q: [(0, q)]  # "done with the milk" only answers when such a todo exists
    quick.WIN = True  # the window snap/pin/restore rules answer on Windows only; document them whatever machine runs this
    try:
        return _quick_rows(sections, problems)
    finally:
        quick.notes.find_open_todo, quick.WIN = real_find, real_win


def _quick_rows(sections, problems):
    for fn_name, (section, phrases) in QUICK_DOCS.items():
        for phrase in phrases:
            hit = quick.match(phrase)
            winner = None
            if hit:  # which rule answered: the first whose pattern matches and returns something
                import re
                t = re.sub(r"\s+", " ", phrase.strip().rstrip(".!").strip())
                t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
                t = re.sub(r"\s+please$", "", t, flags=re.I)
                for rx, fn in quick.RULES:
                    m = rx.match(t)
                    if m and fn(m):
                        winner = fn.__name__
                        break
            if not hit:
                problems.append(f"{phrase!r} no longer matches any quick.py rule")
            elif winner != fn_name:
                problems.append(f"{phrase!r} is documented under {fn_name} but {winner} answers it")
            else:
                sections.setdefault(section, []).append((phrase, hit[0], hit[1]["do"]))
    return sections, problems


# nimbusd.py quick matchers that are not in quick.RULES. Each entry: (phrase, how it is checked).
VIDEO_EDIT_PHRASES = [
    "trim this from 0:10 to 0:45", "cut out 1:00 to 1:20", "cut the silences", "add captions", "add yellow captions",
    "add word by word captions", "make it vertical", "make a vertical short", "make it square",
    "compress for WhatsApp", "extract the audio", "extract the audio as wav", "render for YouTube", "render for TikTok",
    "normalize the loudness", "remove the retakes", "transcribe this video", "grade this clip teal-orange at 40%",
    "color correct this image", "install media tool anton",
]
PREMIERE_PHRASES = [
    "add a marker", "add a marker called intro", "cut here", "go to 1:30", "save the project", "undo", "next cut",
    "go to marker Intro",
]
BROWSER_VIDEO_PHRASES = [
    "skip the ad", "like this video", "turn on captions", "mute the video", "next chapter", "go to chapter 3",
    "speed up", "normal speed", "2x speed", "theater mode", "full screen the video",
]


FAST_PATH_PHRASES = [
    "pause", "next song", "previous", "play bohemian rhapsody by queen", "play lo-fi on spotify", "volume up",
    "set volume to 30", "mute", "open spotify", "go to workspace 2", "google best pizza near me",
    "search youtube for lofi", "open example.com", "scroll down", "message Sam on whatsapp saying running late",
    "ask claude to explain this error", "save a debug report",
]


def other_rows() -> tuple[dict[str, list[tuple[str, str]]], list[str]]:
    import nimbusd
    import premiere
    problems: list[str] = []
    out: dict[str, list[tuple[str, str]]] = {"Video editing (local FFmpeg)": [], "Premiere Pro (when Premiere is in front)": [],
                                             "Browser video (needs the browser extension)": [], "Websites": [],
                                             "Apps, music, volume and chat": []}
    for p in VIDEO_EDIT_PHRASES:
        r = nimbusd.video_quick(p, False)
        if r is None:
            problems.append(f"video phrase {p!r} no longer matches")
        else:
            out["Video editing (local FFmpeg)"].append((p, "op " + r["op"]))
    for p in PREMIERE_PHRASES:
        r = premiere.match_quick(p)
        if r is None:
            problems.append(f"Premiere phrase {p!r} no longer matches")
        else:
            out["Premiere Pro (when Premiere is in front)"].append((p, r[0]))
    for p in BROWSER_VIDEO_PHRASES:
        r = nimbusd.video_command(p)
        if r is None:
            problems.append(f"browser video phrase {p!r} no longer matches")
        else:
            a = r[1][0]
            out["Browser video (needs the browser extension)"].append((p, a["action"]))
    for p in FAST_PATH_PHRASES:
        r = nimbusd.fast_path(p, nimbusd._NoBridge())
        if r is None:
            problems.append(f"phrase {p!r} no longer has an instant path")
        else:
            out["Apps, music, volume and chat"].append((p, r[1][0]["do"]))
    for p in ("open youtube", "go to github in a new tab", "open gmail"):
        u = nimbusd.site_url(p)
        if u is None:
            problems.append(f"website phrase {p!r} no longer matches")
        else:
            out["Websites"].append((p, u.removeprefix("https://")))
    return out, problems


def render() -> tuple[str, list[str]]:
    qs, problems = quick_rows()
    others, p2 = other_rows()
    problems += p2
    L = ["# Instant commands", "",
         "Generated by `python3 tools/gen_commands.py` from the matchers in `quick.py` and `nimbusd.py`. Do not edit by hand.",
         "These requests are understood on your PC and never wait for a model. Say them with or without a leading",
         "\"Nimbus\", \"please\" or \"can you\". Several can be joined: \"pause, then what's eating my GPU\".", "",
         "The second column is the card or action Nimbus shows. Commands that need a tool your system lacks say so instead",
         "of failing quietly; window commands on Linux need Hyprland.", ""]
    for sec in SECTION_ORDER:
        rows = qs.get(sec, [])
        if not rows:
            continue
        L += [f"## {sec}", "", "| Say | Result |", "|---|---|"]
        L += [f"| \"{ph}\" | {label} (`{do}`) |" for ph, label, do in rows]
        L.append("")
    for sec, rows in others.items():
        L += [f"## {sec}", "", "| Say | Result |", "|---|---|"]
        L += [f"| \"{ph}\" | `{what}` |" for ph, what in rows]
        L.append("")
    L += ["Anything else goes to the selected model. Those requests can click, type and read the screen, so they take",
          "a few seconds.", ""]
    return "\n".join(L), problems


def main() -> int:
    text, problems = render()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if "--check" in sys.argv:
        try:
            current = open(OUT, encoding="utf-8").read()
        except OSError:
            current = ""
        if current != text:
            print("docs/COMMANDS.md is out of date: run python3 tools/gen_commands.py", file=sys.stderr)
            return 1
        return 0
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8").write(text)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
