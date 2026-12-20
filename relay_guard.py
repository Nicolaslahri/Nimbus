"""The chat relay: a model step that types the user's request into a chat app (Claude, ChatGPT, ...) and sends it.

Two rules keep it from taking over a run:
- It only runs for a request that is clearly addressed to a chat ("ask Claude to ...", "tell it ...", "in ChatGPT, ...").
  Any other request ("turn on presence pause", "pause the music") that a model decides to forward to a visible chat is
  refused, so a command meant for Nimbus is never handed to another assistant.
- Once the message is sent the run is over: a pause (the user moved the mouse) may hold it for RELAY_PAUSE_LIMIT_S at
  most, never the 5 minutes an ordinary paused run may wait.
"""
import re

RELAY_PAUSE_LIMIT_S = 4.0

_CHAT = r"(?:claude|chat\s?gpt|gemini|copilot|perplexity|grok|deepseek|mistral|le\s+chat)"
CHAT_APP_RE = re.compile(r"\b" + _CHAT + r"\b", re.I)
_LEAD = r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+|can\s+you\s+|could\s+you\s+|and\s+|also\s+|now\s+|then\s+)*"
ADDRESSED_RES = tuple(re.compile(p, re.I) for p in (
    _LEAD + _CHAT + r"\b\s*[,:]",                                                   # "Claude, check the build"
    r"\b(?:ask|tell|message|msg|dm|text|ping|prompt|query|consult)\s+(?:the\s+)?" + _CHAT + r"\b",       # "ask Claude to ..."
    r"\b(?:ask|tell|message|prompt|ping)\s+(?:it|him|her|them)\b",                  # "ask it to ..." (the chat on screen)
    r"\b(?:send|type|write|put|paste|say|post|reply|forward|give)\b.{0,80}?\b(?:to|in|into|on|at)\s+(?:the\s+|my\s+)?" + _CHAT + r"\b",
    r"\b(?:type|write|say|send|reply)\b.{0,80}?\b(?:there|in\s+(?:the|this|that)\s+chat|in\s+(?:the\s+)?chat\s+box)\b",
    r"\b(?:in|into|on|with)\s+(?:the\s+|my\s+)?" + _CHAT + r"(?:\s+(?:chat|app|window|session|conversation|thread))?\b",
    r"\b(?:to|in)\s+(?:the|my|that|this)\s+" + _CHAT + r"\s+(?:chat|session|conversation|thread|window)\b",
    r"\b" + _CHAT + r"\b",                                                        # a chat named anywhere: "have claude review it"
    r"\b(?:the|that|this|my)\s+(?:chat|agent|assistant)(?:\s+(?:box|window|app|session))?\b",   # "tell the agent ...", "in the chat"
    r"\b(?:ask|tell|message|prompt|ping)\s+(?:the\s+)?(?:agent|assistant|bot)\b",
))


def is_chat_app(app: str) -> bool:
    return bool(CHAT_APP_RE.search(str(app or "")))


def is_chat_send(action: dict) -> bool:
    """A type_in step that puts text into a chat app and sends it."""
    return (isinstance(action, dict) and action.get("do") == "type_in" and is_chat_app(action.get("app", ""))
            and action.get("send", True) is not False)


def addressed_to_chat(request: str) -> bool:
    """True when the user's own words name a chat as the place to send something."""
    t = str(request or "")
    return any(rx.search(t) for rx in ADDRESSED_RES)


def refuse(request: str, action: dict) -> str:
    """"" when the step may run; else the sentence to say. Only a chat send for a request not addressed to a chat is refused."""
    if not is_chat_send(action) or addressed_to_chat(request):
        return ""
    return "That is a command for me, not a message for the chat, so I did not send it there."
