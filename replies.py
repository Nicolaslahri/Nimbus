"""Reply drafting: "reply to this" in a chat, mail or comment box.

Nimbus reads the conversation (the page text through the browser extension, or a screenshot of the window),
writes a draft in the user's own tone (the facts in memory.py), and shows it on a card with Send / Edit / Cancel.

Nothing is ever sent by itself. The draft is only typed into the app when the user presses Send on the card, or
says "send it" / "yes" while the draft is waiting. "Edit" puts the draft into the message box without sending,
so the user can change it there. Before anything is typed, the window or page is checked to still be the one
the draft was written for.

nimbusd.py calls three things: `handle()` from Task.go, `follow_up()` for "send it" / "shorter", and
`card_action()` for the card's buttons. Everything else here is plain functions that need no desktop.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid

import memory

TTL = 600            # a draft waits this long (seconds) before it is forgotten
MAX_DRAFT = 2000     # characters
MAX_CONTEXT = 6000   # characters of conversation sent to the model

PROMPT = """You are Nimbus, writing a reply for the user to a message they are looking at. You get JSON: the \
conversation (page text, or a screenshot of the window), where it is (app, site, page title), what the user asked \
for, what you know about the user, and sometimes text they already typed in the box.
Write the reply AS THE USER, in their voice: match their usual tone, length, language and sign-off from the facts \
and from their own earlier messages in the conversation. Answer the last message addressed to them. Short and natural: \
a chat gets one or two lines, an email gets a greeting, the answer and a sign-off. Never invent facts, prices, dates \
or promises the conversation or the user did not give; if a detail is missing, keep the reply general or put \
[like this] where the user should fill it in. Do not use markdown. Do not add anything like "Here is a draft". If \
the user asked for specific content ("say I will be late"), say exactly that. If text is already in the box, it is \
what they want to say: polish it, do not replace the meaning.
Reply with ONE JSON object: {"reply": "the text to send", "to": "who it answers, a name if you can see one", \
"kind": "chat"|"email"|"comment"|"other", "needs_screen": false}
If there is no conversation to answer (an empty page, nothing readable), set "reply" to "" and "needs_screen" to true."""

# ---- what the user says -------------------------------------------------------------------------------------------

_LEAD = r"^(?:(?:hey|hi|ok|okay|yo)\s+)?(?:nimbus\W+)?(?:please\s+|can you\s+|could you\s+|just\s+)?"
_OBJ = (r"(?:to\s+)?(?:this|that|it|them|him|her|these|the\s+(?:last\s+|latest\s+|new\s+)?"
        r"(?:message|messages|mail|email|e-mail|chat|dm|comment|post|thread|text|question|one))")
_REPLY = re.compile(
    _LEAD + r"(?:(?:draft|write|compose|prepare|make|give me|get)\s+(?:me\s+)?(?:a\s+|the\s+)?)?"
    r"(?:reply|replies|response|respond|answer|write back|text back|message back|get back)"
    r"(?:\s+back)?(?:\s+" + _OBJ + r")?\b(?P<rest>.*)$", re.I | re.S)
_NOT = re.compile(r"\b(?:reply[- ]?all|replay|reply guy|auto[- ]?repl|how (?:do|to|can)|what is|why)\b", re.I)


def match(text: str) -> str | None:
    """"Reply to this", "draft a reply saying I'm late", "respond to him politely" -> the instruction part
    ("saying I'm late", "politely", or "" when there is none). None when it is not a reply request."""
    t = re.sub(r"\s+", " ", text.strip()).rstrip(".!")
    if not t or len(t.split()) > 40 or _NOT.search(t):
        return None
    m = _REPLY.match(t)
    if not m:
        return None
    rest = (m.group("rest") or "").strip(" ,.:;-")
    return rest


_YES = re.compile(r"^(?:yes|yeah|yep|yup|ok|okay|sure|send(?:\s+(?:it|that|the reply|the message|this))?|"
                  r"go(?:\s+ahead)?|looks good|that works|do it|post it|fire away)(?:\s+please)?$", re.I)
_NO = re.compile(r"^(?:no|nope|cancel(?:\s+(?:it|that|the reply))?|never\s?mind|discard(?:\s+it)?|"
                 r"don'?t\s+send(?:\s+it)?|scrap\s+(?:it|that)|forget\s+it|stop)$", re.I)
_EDIT = re.compile(r"^(?:edit(?:\s+(?:it|that))?|let me edit(?:\s+it)?|put it in the box|type it(?:\s+in)?)$", re.I)
_TONES = r"(?:polite|casual|formal|friendly|direct|concise|enthusiastic|professional|warm|brief|short|detailed|personal|firm|apologetic)"
_REVISE = re.compile(r"^(?:make (?:it|that)\b|(?:a\s+(?:bit|little)\s+)?(?:shorter|longer|warmer|friendlier|simpler|politer|funnier|"
                     r"more\s+" + _TONES + r"|less\s+" + _TONES + r"|casual|formal)\b|too\s+" + _TONES + r"|rewrite (?:it|that)|redo (?:it|that)|"
                     r"try again|change (?:it|that|the (?:reply|draft))|add (?:to (?:it|that) )?that\b|mention\b|sound (?:more|less)\b|"
                     r"(?:in|use|with)\s+(?:a\s+)?(?:\w+\s+)?(?:tone|language|emoji))", re.I)


def follow_up(text: str) -> tuple[str, str] | None:
    """While a draft waits: ("send"|"cancel"|"edit"|"revise", instruction). None when it is something else."""
    if not pending():
        return None
    t = re.sub(r"^(?:(?:hey|ok|okay)\s+)?nimbus\W+", "", text.strip(), flags=re.I).strip().rstrip(".!")
    if _YES.match(t):
        return "send", ""
    if _NO.match(t):
        return "cancel", ""
    if _EDIT.match(t):
        return "edit", ""
    if _REVISE.match(t) and len(t.split()) <= 25:
        return "revise", t
    return None


# ---- the waiting draft --------------------------------------------------------------------------------------------

_lock = threading.Lock()
_draft: dict | None = None


def pending() -> dict | None:
    with _lock:
        if _draft and time.time() - _draft["at"] > TTL:
            _clear_locked()
        return dict(_draft) if _draft else None


def _clear_locked() -> None:
    global _draft
    _draft = None


def clear(did: str | None = None) -> None:
    with _lock:
        if _draft and (did is None or _draft["id"] == did):
            _clear_locked()


def _store(text: str, target: dict, ctx_summary: str, instruction: str, who: str) -> dict:
    global _draft
    d = {"id": "r" + uuid.uuid4().hex[:8], "text": text, "target": target, "at": time.time(),
         "instruction": instruction, "summary": ctx_summary, "to": who}
    with _lock:
        _draft = d
    return dict(d)


# ---- what the model gets ------------------------------------------------------------------------------------------

TONE_WORDS = re.compile(r"\b(?:tone|style|formal|casual|polite|emoji|emojis|sign|signs|sign-off|regards|cheers|thanks|"
                        r"greeting|short|brief|language|hindi|spanish|french|german|reply|replies|write|writes|"
                        r"speak|speaks|calls|call me|my name|i am|i'm|prefer|prefers|friendly|slang|lowercase|"
                        r"capital|punctuation|signature)\b", re.I)


def user_voice() -> dict:
    """What memory knows that matters for writing as the user: the style facts first, then everything else."""
    facts = memory.facts()
    tone = [f for f in facts if TONE_WORDS.search(f)]
    rest = [f for f in facts if f not in tone]
    out: dict = {}
    if tone:
        out["how_the_user_writes"] = tone[:20]
    if rest:
        out["other_facts"] = rest[-25:]
    return out


def clip(text: str, limit: int = MAX_CONTEXT) -> str:
    """The end of the conversation is what matters: keep the last `limit` characters, cut at a line."""
    text = re.sub(r"[ \t]+\n", "\n", text or "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    nl = cut.find("\n")
    return "…" + (cut[nl + 1:] if 0 <= nl < 400 else cut)


def build_note(instruction: str, ctx: dict, extra: str = "", previous: str = "") -> dict:
    note: dict = {"time": time.strftime("%A %d %B %Y, %H:%M"),
                  "user_asked": instruction or "reply to the last message",
                  "where": {k: ctx[k] for k in ("app", "site", "title") if ctx.get(k)}}
    if ctx.get("selection"):
        note["selected_text"] = clip(ctx["selection"], 2500)
        note["selected_text_hint"] = "the user selected this: it is the message to answer"
    if ctx.get("text"):
        note["conversation"] = clip(ctx["text"])
    if ctx.get("box_text"):
        note["already_in_the_box"] = ctx["box_text"][:1500]
    voice = user_voice()
    if voice:
        note["what_you_know_about_the_user"] = voice
    if previous:
        note["your_previous_draft"] = previous
        note["change_requested"] = extra
    return note


def parse(r: dict | None) -> tuple[str, str, bool]:
    """(reply text, who it answers, needs_screen) from the model's JSON."""
    r = r or {}
    text = r.get("reply")
    text = text if isinstance(text, str) else ""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'“”":
        text = text[1:-1].strip()
    text = re.sub(r"^(?:here(?:'s| is) (?:a |the |your )?(?:draft|reply)[^:\n]*:\s*)", "", text, flags=re.I)
    who = r.get("to") if isinstance(r.get("to"), str) else ""
    return text[:MAX_DRAFT], who.strip()[:60], bool(r.get("needs_screen"))


def card(d: dict) -> dict:
    return {"type": "reply", "id": d["id"], "text": d["text"], "to": d.get("to", ""), "where": d.get("summary", ""),
            "q": "Reply" + (f" to {d['to']}" if d.get("to") else "")}


# ---- reading the screen -------------------------------------------------------------------------------------------

BROWSER_LIKE = re.compile(r"chrom|brave|vivaldi|edge|opera|thorium|helium|firefox|zen", re.I)


def app_ctx(win: dict | None) -> dict:
    return {"app": (win or {}).get("app", ""), "title": (win or {}).get("title", "")}


def read_context(task, windows: list[dict]) -> tuple[dict, list]:
    """(context, extra content blocks). The browser extension gives page text; anything else is a screenshot."""
    focused = next((w for w in windows if w.get("focused")), None)
    ctx = app_ctx(focused)
    blocks: list = []
    page = None
    if focused and BROWSER_LIKE.search(ctx["app"]) and task.d.bridge.up:
        try:
            page = task.d.bridge.call("conversation", timeout=6, max=MAX_CONTEXT)
        except Exception:  # noqa: BLE001
            page = None
    if page and not page.get("error"):
        ctx.update({"site": page.get("host", ""), "title": page.get("title") or ctx["title"],
                    "text": page.get("text", ""), "selection": page.get("selection", ""),
                    "box_text": (page.get("box") or {}).get("value", "")})
    if not ctx.get("site") or len(ctx.get("text", "")) < 60:  # nothing readable as text: look at the window
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": task.screen.shot()}})
    return ctx, blocks


# ---- the request --------------------------------------------------------------------------------------------------

def _ask(brain, note: dict, blocks: list) -> tuple[str, str, bool]:
    r = brain.ask(blocks + [{"type": "text", "text": json.dumps(note, ensure_ascii=False)}])
    return parse(r)


def handle(task, model: str, t0: float, instruction: str, make_brain, emit) -> bool:
    """Draft a reply and show the card. True when the request was handled (even when it failed, with a message)."""
    emit("status", "Reading the conversation…")
    windows = task.windows()
    ctx, blocks = read_context(task, windows)
    summary = " · ".join(x for x in (ctx.get("app"), ctx.get("site"), (ctx.get("title") or "")[:50]) if x)
    note = build_note(instruction, ctx)
    emit("status", "Writing the reply…")
    brain = make_brain()
    try:
        text, who, needs = _ask(brain, note, blocks)
        if (needs or not text) and not blocks:  # page text was not enough: try again looking at the window
            blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": task.screen.shot()}}]
            text, who, needs = _ask(brain, note, blocks)
    except Exception:  # noqa: BLE001
        emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": "I could not write the reply"})
        return True
    finally:
        try:
            brain.close()
        except Exception:  # noqa: BLE001
            pass
    if not text:
        emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": "I could not find a message to reply to. Open the conversation and try again"})
        return True
    target = {"app": ctx.get("app", ""), "title": ctx.get("title", ""), "id": next((w["id"] for w in windows if w.get("focused")), ""),
              "kind": "browser" if ctx.get("site") else "app", "url": ""}
    if target["kind"] == "browser":
        target["url"] = _url_of(task)
    d = _store(text, target, summary, instruction, who)
    task.said = "Draft ready. Say send it, or change it."
    emit("card", card(d))
    emit("say", "Here is a draft. Say send it, edit, or cancel.")
    emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": round((time.time() - t0) * 1000)})
    return True


def _url_of(task) -> str:
    try:
        return str((task.d.bridge.call("state", timeout=4, max=1) or {}).get("url", ""))
    except Exception:  # noqa: BLE001
        return ""


def revise(task, model: str, t0: float, change: str, make_brain, emit) -> bool:
    d = pending()
    if not d:
        return False
    emit("status", "Rewriting…")
    ctx = {"app": d["target"].get("app", ""), "title": d["target"].get("title", "")}
    windows = task.windows()
    live, blocks = read_context(task, windows)
    note = build_note(d["instruction"], {**ctx, **{k: v for k, v in live.items() if v}}, change, d["text"])
    brain = make_brain()
    try:
        text, who, _ = _ask(brain, note, blocks)
    except Exception:  # noqa: BLE001
        emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": "I could not rewrite the reply"})
        return True
    finally:
        try:
            brain.close()
        except Exception:  # noqa: BLE001
            pass
    if not text:
        emit("exit", {"outcome": "failed", "verified": False, "ok": False, "error": "I could not rewrite the reply"})
        return True
    d2 = _store(text, d["target"], d["summary"], d["instruction"], who or d.get("to", ""))
    task.said = "Draft updated."
    emit("card", card(d2))
    emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": round((time.time() - t0) * 1000)})
    return True


# ---- sending (only from the user's own Send / "send it") -----------------------------------------------------------

def _same_place(task, target: dict) -> str | None:
    """None when the window / page is still the one the draft was written for; else why not."""
    try:
        w = next((w for w in task.windows() if w.get("focused")), None)
    except Exception:  # noqa: BLE001
        w = None
    if target.get("kind") == "browser":
        if not task.d.bridge.up:
            return "the browser extension is not connected"
        if w and not BROWSER_LIKE.search(w.get("app", "")):
            task.raise_browser([])
        url = _url_of(task)
        if target.get("url") and url and url.split("#")[0] != target["url"].split("#")[0]:
            return "the page changed since the draft"
        return None
    if w and target.get("app") and w.get("app") != target["app"]:
        return None  # type_in brings the app's window up itself
    return None


def deliver(task, d: dict, text: str, send: bool) -> str:
    """Type `text` into the place the draft belongs to; press Enter only when send. Returns "" or an error."""
    target = d["target"]
    why = _same_place(task, target)
    if why:
        return f"I did not {'send' if send else 'type'} it: {why}"
    if task.dry:
        return ""
    if target.get("kind") == "browser":
        try:
            task.d.bridge.call("type", n="reply", text=text, enter=False)
        except Exception as e:  # noqa: BLE001
            return f"I could not find the message box ({e}). Click it and press Edit"
        task.raise_browser([])
        if send:
            time.sleep(0.15)
            task.hands.keys("enter")
        return ""
    r = task.type_in(target.get("app", ""), text, send)
    return "" if r == "ok" else r.replace("FAILED: ", "")


def card_action(daemon, what: str, arg, emit, make_task) -> None:
    """The card's buttons: reply_send / reply_edit / reply_cancel, arg {"id", "text"}."""
    arg = arg if isinstance(arg, dict) else {}
    d = pending()
    if not d or (arg.get("id") and arg["id"] != d["id"]):
        emit("say", "That draft is gone")
        return
    if what == "reply_cancel":
        clear(d["id"])
        emit("card", {"type": "cancelled", "id": d["id"]})
        emit("say", "Cancelled. Nothing was sent")
        return
    text = str(arg.get("text") or d["text"]).strip()[:MAX_DRAFT]
    if not text:
        emit("say", "The reply is empty")
        return
    task = make_task()
    err = deliver(task, d, text, send=(what == "reply_send"))
    if err:
        emit("say", err)
        return
    clear(d["id"])
    emit("card", {"type": "cancelled", "id": d["id"]})
    emit("say", "Typed it into the box. Edit it there" if what == "reply_edit" else "Sent")


def handle_follow_up(task, model: str, t0: float, kind: str, instruction: str, make_brain, emit, make_task) -> bool:
    """"send it" / "cancel" / "edit" / "make it shorter" said while a draft waits."""
    d = pending()
    if not d:
        return False
    if kind == "revise":
        return revise(task, model, t0, instruction, make_brain, emit)
    what = {"send": "reply_send", "cancel": "reply_cancel", "edit": "reply_edit"}[kind]
    card_action(task.d, what, {"id": d["id"]}, emit, make_task)
    emit("exit", {"outcome": "done", "verified": None, "ok": True, "ms": round((time.time() - t0) * 1000)})
    return True
