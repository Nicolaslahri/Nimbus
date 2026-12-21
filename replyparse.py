"""Reading a model's reply: the JSON object inside it, and a check of the actions it asks for.

Models wrap the object in prose or ```json fences, think out loud in <think> blocks, and sometimes add a second
object or stray braces after it. The old greedy `\\{.*\\}` regex broke on all of those; this takes the first
complete JSON object that parses.
"""
import json
import re

_THINK = re.compile(r"<think>.*?</think>", re.S)
_DECODER = json.JSONDecoder()

# Every "do" the daemon's act() runs (kept in step with nimbusd.Run.act; tests/test_reply_parsing.py checks it).
KNOWN_DO = frozenset("""
spot click double_click right_click move hover scroll drag draw draw_edit draw_step clear_drawing macro_say api_call api_find stroke type key wheel wait focus open run
close_window workspace quiet volume media spotify quick remember note debug_report open_chat discord whatsapp type_in
edit_video premiere premiere_find premiere_cmd premiere_skill premiere_quick
ae ae_find ae_cmd ae_skill
web_go web_click web_click_text web_tab_site web_click_selector web_type web_scroll web_back web_tab web_media video
files layout routine screen_text confirm_step ui_click ui_type mcp mcp_find messages scroll_shot widget
clipper devops errhelp flashcards grants learn loop receivables run_code schedule
install repo_setup script script_list script_new shop_order shop_status universal vgit wallet_fill wallet_list open_tui
""".split())
_NEEDS_XY = {"click", "double_click", "right_click", "move", "hover", "scroll", "drag"}


def parse_reply(text: str | None) -> dict | None:
    """The first JSON object in a model reply, or None when there is none (or the reply is unfinished thinking)."""
    if not text:
        return None
    text = _THINK.sub("", text)
    if "<think>" in text:  # the model ran out while still thinking: whatever braces follow are not an answer
        return None
    pos = text.find("{")
    while pos != -1:
        try:
            obj, _ = _DECODER.raw_decode(text, pos)
        except ValueError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(obj, dict):
            return obj
        pos = text.find("{", pos + 1)
    return None


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def action_problem(a) -> str | None:
    """Why an action cannot run, or None when it looks runnable."""
    if not isinstance(a, dict):
        return "not an object"
    do = a.get("do")
    if not isinstance(do, str) or not do:
        return 'no "do"'
    if do not in KNOWN_DO:
        return f"unknown action {do!r}"
    if do in _NEEDS_XY and not (_num(a.get("x")) and _num(a.get("y"))):
        return f"{do} needs numeric x and y"
    if do == "key" and not str(a.get("keys") or "").strip():
        return "key needs keys"
    if do == "type" and not isinstance(a.get("text"), str):
        return "type needs text"
    if do in ("web_go",) and not str(a.get("url") or "").strip():
        return "web_go needs a url"
    if do in ("web_click", "web_type") and not _num(a.get("n")):
        return f"{do} needs an element number n"
    return None


def validate_actions(actions) -> tuple[list[dict], list[str]]:
    """Split a reply's "actions" into the runnable ones and the problems found (one string per rejected action)."""
    if actions is None:
        return [], []
    if not isinstance(actions, list):
        return [], ["actions is not a list"]
    good, bad = [], []
    for i, a in enumerate(actions):
        why = action_problem(a)
        (bad.append(f"action {i}: {why}") if why else good.append(a))
    return good, bad
