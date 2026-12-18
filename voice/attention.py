"""Pure local turn-taking rules. No I/O, model calls, or transcript history."""
from __future__ import annotations

import re

WAKE = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?(?:nimbus|निम्बस|निंबस)\b[\s,.:!?-]*", re.I)
STOP = re.compile(r"^\W*(?:nimbus\W+)?(?:stop|cancel|wait|hold on|never ?mind|ruko|bas)\W*$", re.I)
MEDIA = re.compile(
    r"(?:(?:pause|resume|play|stop|unpause) (?:the |my |this )?(?:video|music|song|spotify|youtube|track|podcast|movie)"
    r"|(?:next|previous|skip) (?:the )?(?:song|track|video)"
    r"|(?:set |turn )?(?:the )?volume (?:up|down|(?:to )?\d{1,3} ?%?)"
    r"|(?:mute|unmute) (?:the )?(?:sound|audio|volume))")
APPS = re.compile(
    r"(?:open|launch|start|switch to) (?:the |my )?(?:(?:google )?chrome|firefox|brave|edge|safari|spotify|"
    r"discord|slack|whatsapp|telegram|chatgpt|claude|(?:visual studio|vs) code|codex|terminal|notepad|"
    r"calculator|settings|file explorer|files|explorer|outlook|youtube|gmail|steam|calendar|browser|"
    r"figma|obs|word|excel|powerpoint|teams|zoom|[\w-]+\.(?:com|net|org|io|dev))(?: app)?")
# Match entire requests so a website mentioned in conversation never opens.
SITES = {
    "youtube": "www.youtube.com", "you tube": "www.youtube.com",
    "youtube music": "music.youtube.com", "gmail": "mail.google.com",
    "google": "www.google.com", "google maps": "maps.google.com",
    "github": "github.com", "git hub": "github.com", "reddit": "www.reddit.com",
    "spotify": "open.spotify.com", "chatgpt": "chatgpt.com", "discord": "discord.com",
}
SITE_REQUEST = re.compile(
    r"(?:(?:hey|ok(?:ay)?)[, ]+)?(?:(?:can|could|would|will) you )?(?:please )?"
    r"(?:open(?: up)?|visit|go to|launch) (?:(?:a|the|my) )?(?:new )?"
    r"(?P<site>[\w.-]+(?: \w+){0,2}?)(?P<tab> (?:in (?:a )?(?:new )?)?(?:browser )?tab)?"
    r"(?: for me)?(?:,? please)?")


def site_url(command):
    m = SITE_REQUEST.fullmatch(command)
    if not m:
        return None
    site = m["site"]
    # Preserve native app launches unless a browser tab was requested.
    if not m["tab"] and site in {"spotify", "chatgpt", "discord"}:
        return None
    host = SITES.get(site)
    if not host and m["tab"] and re.fullmatch(r"(?:[\w-]+\.)+(?:com|net|org|io|dev)", site):
        host = site
    return "https://" + host if host else None


NAV = re.compile(
    r"(?:scroll (?:up|down)(?: (?:a little|a bit|a lot|\d+))?|(?:open (?:a )?)?new tab|"
    r"(?:close|reopen|next|previous|switch) (?:this |the )?tab|(?:reload|refresh) (?:this |the )?page|"
    r"(?:switch to )?workspace \d+|zoom (?:in|out)|(?:go )?full ?screen|"
    r"(?:summari[sz]e|explain|read) (?:the |this |my )?(?:screen|page|selected text|selection|document)|"
    r"what(?:'s| is) on (?:my |the )?screen)")
# A command embedded in a conversation is still conversation.
SIDE_TALK = re.compile(
    r"\b(?:bro|dude|guys|mom|dad|honey|babe|buddy|man listen|on your|your phone|you said|i said|"
    r"he said|she said|they said|i told|i think|you know|can you hear me|when you|if you|for you)\b"
    r"|[.!?]\s+\w", re.I)
RISK = re.compile(
    r"\b(?:delet\w*|remov\w*|erase|format|purchase|buy|pay|send|post|email|message|transfer|"
    r"install|uninstall|run|execute|shutdown|shut down|reboot|restart|password|log out|sign out)\b", re.I)
INCOMPLETE = re.compile(
    r"(?:^|\s)(?:a|an|the|and|or|then|to|for|with|in|at|on|my|from|that|please can you|"
    r"open|launch|turn|set|make|show|send|search|find|remind me|can you|could you|uh|um|actually)$")
MEDIA_CONTEXT = re.compile(r"\b(?:music|volume|spotify|video|song|track|play|youtube|louder|quieter)\b")
MIC_CHECK = re.compile(r"(?:hey[ ,]+)?(?:are you (?:still )?listening(?: to me)?|can you hear me|are you there|mic check)")
REQUEST = re.compile(
    r"(?:search (?:the web |google |youtube )?for|google|look up|summari[sz]e|translate|explain|"
    r"calculate|convert|define|compare|tell me about|show me how to|give me a summary of|"
    r"write (?:a|an|me a)|help me (?:with|write|understand|fix)) .+|"
    r"(?:open|launch|switch to|close|minimi[sz]e|maximi[sz]e) (?:this |the |my )?(?:[\w-]+ app|window|browser|tab|downloads folder)|"
    r"(?:play|put on) (?:some |my )?(?:music|songs|lo[ -]?fi|playlist)|"
    r"(?:turn (?:up|down) (?:the )?volume|(?:increase|decrease|lower|raise) (?:the )?(?:volume|brightness))")
QUESTION = re.compile(
    r"(?:what(?:'s| is| are| does)|who (?:is|was|invented)|how (?:do i|can i|to|does|many|much)|"
    r"when (?:is|was|did)|where (?:is|are)|why (?:does|is)|which (?:is|are)) .+")
FOLLOW_UP = re.compile(
    r"(?:(?:and |now )?(?:what about|how about|also show me|tell me more about) .+|"
    r"tell me more|go on|continue|try again|do that again|explain (?:that|it) again|"
    r"make (?:that|it) (?:shorter|longer|simpler|bigger|smaller)|repeat that)")
SAFE_QUICK = {
    "say_time", "say_date", "timer", "remind_in", "remind_at", "list_timers", "weather",
    "calc", "convert", "screenshot", "brightness", "system", "now_playing", "settings", "read_notes",
    "agenda", "next_event", "cancel_timer",
}


def clean(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").strip(" .!?\n\t").split())


def hold_ms(text: str) -> int:
    """How long a pause can be before committing this *complete audio snapshot*."""
    low = clean(WAKE.sub("", text))
    if not low or INCOMPLETE.search(low) or low.endswith((",", "-", ":")):
        return 800 if low else 320
    if site_url(low) or STOP.fullmatch(low) or MEDIA.fullmatch(low) or NAV.fullmatch(low) or APPS.fullmatch(low):
        return 160
    if re.fullmatch(r"(?:pause|resume|mute|unmute|skip|volume (?:up|down)|take a screenshot|"
                    r"what(?:'s| is) the weather(?: today)?|what time is it|(?:set |start )?(?:a )?\w+ minutes? timer)", low):
        return 192
    return 448 if len(low.split()) < 10 else 608


def classify(text, match, *, call=False, playing=False, recent="", armed=False,
             pending=None, busy=False, matched=False):
    """Return (request, reason). A bare wake is the only accepted empty request."""
    text = text.strip()
    wake = WAKE.match(text)
    if wake:
        rest = text[wake.end():].strip()
        if not rest:
            return "", "wake"
        if not re.match(r"^(?:is(?! it\b| there\b)|was|has|keeps|doesn't|isn't|and|can be|works)\b", rest, re.I):
            return rest, "wake word"
        return None
    if not text:
        return None
    low = clean(text)
    if matched and not call and not busy and MIC_CHECK.fullmatch(low):
        return text, "mic check"
    if SIDE_TALK.search(low) or RISK.search(low):
        return None
    if armed and not INCOMPLETE.search(low):
        return text, "after wake word"
    if call or busy:
        return None
    cmd = re.sub(r"^(?:(?:can|could|would) you |please )", "", low).removesuffix(" please")
    cmd = re.sub(r"^(?:hey|okay|ok|now|please)[, ]+", "", cmd)
    if cmd in ("show system stats", "show me system stats"):
        cmd = "system stats"
    if MEDIA.fullmatch(cmd):
        return cmd, "media control"
    if playing or MEDIA_CONTEXT.search(recent.lower()):
        if cmd in ("pause", "resume", "skip", "mute", "unmute"):
            return cmd, "media control"
        if re.fullmatch(r"(?:turn|make) (?:it|the volume) (?:a (?:little|bit) )?(?:down|up|louder|quieter)(?: a (?:bit|little))?", cmd):
            return "volume " + ("up" if re.search(r"\b(up|louder)\b", cmd) else "down"), "volume follow-up"
    if playing and not matched:
        return None
    if site_url(cmd):
        return cmd, "website"
    if APPS.fullmatch(cmd) or NAV.fullmatch(cmd):
        return cmd, "desktop command"
    if re.fullmatch(r"(?:play|put on) [\w '’-]{1,70} (?:on|in) (?:spotify|youtube)", cmd):
        return cmd, "playback"
    if recent and re.fullmatch(r"(?:no,? )?(?:the )?(?:first|second|third|other) one", cmd):
        if re.search(r"\b(?:list|search|find|show|options|results|choose)\b", recent, re.I):
            return cmd, "selection"
    if pending and pending.get("slot") == "weather_place":
        hint = pending.get("hint", "")
        if (hint and low in ("yes", "correct", clean(hint))) or re.fullmatch(r"(?:my city is|i live in|the city is) [\w -]{2,36}", low):
            return text, "city answer"
    if len(cmd.split()) > 22 or re.search(r"\b(?:and then|and open|and click|and type)\b", cmd):
        return None
    if REQUEST.fullmatch(cmd):
        return text, "assistant request"
    quick = match(cmd)
    if not quick:
        if matched or recent:
            # Questions about the other person are often conversation.
            if QUESTION.fullmatch(cmd) and not re.search(r"\b(?:you|your|he|she|they|we|him|her|us|them)\b", cmd):
                return text, "question"
            if recent and FOLLOW_UP.fullmatch(cmd):
                return text, "follow-up"
        return None
    if quick[1]["do"] not in SAFE_QUICK:
        return None
    kind = quick[1]["do"]
    if kind == "convert" and not re.search(r"\d|^convert |^how many ", cmd):
        return None
    if kind in {"system", "settings", "weather", "say_time", "say_date"} and len(cmd.split()) == 1:
        return None
    return cmd, "instant command"
