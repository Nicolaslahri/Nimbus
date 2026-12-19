"""The note Nimbus sends the model each turn, built compactly.

Every turn the model gets a screenshot plus a JSON note (windows, page elements, notes, guides). All of it is
tokens the model must read before it answers, and every brain keeps the earlier turns in its conversation, so
anything resent unchanged is paid for again each turn. This module:

- writes windows and page elements as short lines instead of one JSON object each (keys repeat per window);
- caps long titles, names, values, results and history entries;
- sends a field that did not change since the last turn as a one-line "unchanged" marker (and a full copy again
  every REFRESH turns, because CliBrain only replays its last 6 turns);
- sends an app's learned notes once per task, not every turn;
- serialises without padding spaces.

The static instructions (system prompt, machine facts) stay byte-identical from task to task so servers and
APIs that cache prompt prefixes can reuse them.
"""
from __future__ import annotations

import json
import re

REFRESH = 3          # a repeated field is resent in full after this many turns of "unchanged"
MAX_TITLE = 60
MAX_NAME = 80
MAX_VALUE = 60
MAX_TAB = 60
MAX_TABS = 10
MAX_RESULT = 500     # one action's result in "last_actions"
MAX_HISTORY = 220    # one entry of recent_conversation
MAX_SKILL_DOC = 200


def cap(s, n: int) -> str:
    """One line, at most n characters."""
    s = " ".join(str(s if s is not None else "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def squeeze(text: str) -> str:
    """Collapse padding in a guide: trailing blanks and long runs of spaces between words."""
    text = re.sub(r"[ \t]+$", "", text, flags=re.M)
    return re.sub(r"(?<=\S) {3,}", "  ", text)


def dumps(note: dict) -> str:
    return json.dumps(note, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- compact views

def window_line(w: dict, fence=None) -> str:
    box = w.get("box")
    title = cap(w['title'], MAX_TITLE)
    if fence:
        title = fence(title, "window title")  # window titles are written by whatever is in the window: data, not orders
    return (f"{w['id']} {w['app']}: {title}"
            + (f" {json.dumps(box, separators=(',', ':'))}" if box else "")
            + f" ws{w['workspace']}" + (" [focused]" if w.get("focused") else ""))


def element_line(e: dict) -> str:
    line = f"{e['n']} {e['role']} {cap(e['name'], MAX_NAME)}"
    if e.get("value"):
        line += f" = {cap(e['value'], MAX_VALUE)}"
    if e.get("result"):
        line += f" result#{e['result']}"
    if e.get("focused"):
        line += " (focused)"
    box = e.get("box")
    if box and len(box) == 4:  # lets the model count first/second/left/top in visual order
        line += f" [{','.join(str(int(v)) for v in box)}]"
    return line


def page_view(st: dict, win: dict) -> dict:
    """The browser section of the note from the extension's state (see Task.page_note)."""
    page = st.get("page") or {}
    tabs = st.get("tabs", [])
    # the active tab's title is in "tabs" already: no separate title field
    out = {"browser_window": win["id"], "url": cap(st.get("url"), 200),
            "tabs": [f"{t['id']}{' (active)' if t['active'] else ''} {cap(t['title'], MAX_TAB)}" for t in tabs][:MAX_TABS],
            "page_error": page.get("error"),
            "scroll": f"{page.get('scrollY', 0)}/{page.get('height', 0)}",
            "elements": [element_line(e) for e in page.get("elements", [])]}
    for k in ("selection", "visible_text", "video"):
        if page.get(k):
            out[k] = page[k]
    return out


def skills_view(skills: list[dict]) -> list[dict]:
    return [{"name": s["name"], "does": cap(s.get("does", ""), MAX_SKILL_DOC), "args": s.get("args")} for s in skills]


def media_view(items: list[dict]) -> list[str]:
    """Recent files as one line each ("path (12.3 MB, 45 min ago)"): the name is already in the path."""
    return [f"{m['path']} ({m['mb']} MB, {m['age_min']} min ago)" for m in items]


# ---------------------------------------------------------------- per-task state

class NoteState:
    """What this task already sent, to leave out what did not change."""

    def __init__(self) -> None:
        self.last: dict[str, tuple] = {}   # field -> (signature, turn it was sent in full)
        self.apps: set[str] = set()        # apps whose learned notes were sent

    def same(self, field: str, value, turn: int, text: str = "unchanged since last turn", key=None):
        """value, or a short marker when it equals what the model already has (resent in full every REFRESH turns).
        key: what to compare instead of value (e.g. also the page URL)."""
        sig = json.dumps(value if key is None else key, sort_keys=True, default=str)
        prev = self.last.get(field)
        if prev and prev[0] == sig and turn - prev[1] < REFRESH:
            return f"({text})"
        self.last[field] = (sig, turn)
        return value


def build(state: NoteState, *, turn: int, text: str, windows: list[dict], pointer, moved: str = "",
          others: list[str] | None = None, notes_for_app=None, focused_app: str = "",
          video: dict | None = None, premiere: dict | None = None, web: dict | None = None,
          drawings: list | None = None, history: list[dict] | None = None, memory: dict | None = None,
          dry: bool = False, last_results: list[str] | None = None, primary_selection: str | None = None,
          prior: list[str] | None = None, app_elements: dict | list | None = None, fence=None,
          private_focus: bool = False) -> dict:
    """The note for one turn. Mirrors the old inline construction in Task.claude, with the compact forms above."""
    kf = next((w for w in windows if w.get("focused")), None)
    focus = f"{kf['app']}: {cap(kf['title'], MAX_TITLE)}" if kf else "nothing"
    if kf and fence:
        focus = fence(focus, "focused window")
    if private_focus:  # the focused window is a password manager or a bank: only its existence is said
        focus = "a private window"
    note: dict = {"keyboard_focus": focus,
                  "windows": state.same("windows", [window_line(w, fence) for w in windows], turn, "same windows as last turn"),
                  "pointer": pointer}
    if moved:
        note["screen_changed"] = moved
    if others:
        note["other_monitors"] = state.same("others", others, turn, "same as last turn")
    if focused_app and notes_for_app and focused_app not in state.apps:
        app_notes = notes_for_app(focused_app)
        if app_notes:
            note["app_notes"] = app_notes
            state.apps.add(focused_app)    # the conversation keeps them
    if video:
        note["video_tools"] = video
    if premiere:
        note["premiere"] = premiere
    if web:
        if web.get("elements"):
            web = {**web, "elements": state.same("elements", web["elements"], turn, "same page and elements as last turn",
                                                 key=[web.get("url"), web["elements"]])}
        note["browser"] = web
    if app_elements:
        note["app_elements"] = app_elements
    if drawings:
        note["your_drawings_on_screen"] = drawings
    if turn == 0:
        note["task"] = text
        if primary_selection:
            note["primary_selection"] = primary_selection
        if prior:  # a quick attempt already acted: the screen shows where it got to
            note["last_actions"] = [cap(r, MAX_RESULT) for r in prior]
            note["continuing"] = ("You are continuing: the screen now shows the result of these steps; "
                                  "do not redo them. Carry on from what is on screen.")
        if history:
            note["recent_conversation"] = [
                {"user": cap(h["request"], MAX_HISTORY), "you": cap(h["said"], MAX_HISTORY),
                 "result": cap(h.get("result", ""), MAX_HISTORY)} for h in history] + [
                "(The task may continue one of these: \"then the wallpapers\", \"the second one\", \"do it again\".)"]
        if memory:
            note["what_you_know_about_the_user"] = memory
        if dry:
            note["mode"] = "dry run: nothing really happens; plan as if each action worked, then finish"
    else:
        note["last_actions"] = [cap(r, MAX_RESULT) for r in (last_results or [])]
    return note
