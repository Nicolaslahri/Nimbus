"""Request routing: send each request down the fastest path that can still do it well.

    instant command  ->  text-only answer  ->  fast model (one simple step)  ->  full model + screenshot

classify() is a tiny local heuristic (regexes and a score, no network, microseconds). It only ever *predicts*; the
daemon keeps its own safety nets: the instant path is still decided by nimbusd.fast_path, a text answer that says
"needs_screen" falls through to the full route, and a fast-model run that gives up is retried on the full model.
When unsure, the answer is always the full route.

Speculative(): the screenshot for a screen task is captured on a background thread the moment the request arrives,
so it overlaps the instant-command check, the brain hand-over and the window/page reads instead of following them.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

INSTANT, TEXT, FAST, FULL = "instant", "text", "fast", "full"
TIERS = (INSTANT, TEXT, FAST, FULL)

FAST_MAX_TURNS = 8      # a "simple" task that needs more turns than this was not simple: escalate
SPEC_MAX_AGE = 2.5      # seconds a speculative screenshot stays usable

_PREFIX = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?(?:nimbus\W+)?"
                     r"(?:(?:please|can you|could you|would you|will you|i want you to|i need you to|go ahead and)\s+)*", re.I)
_SUFFIX = re.compile(r"[\s,]+(?:please|for me|now|thanks|thank you)\W*$", re.I)


def normalise(text: str) -> str:
    t = re.sub(r"\s+", " ", text.strip())
    t = _PREFIX.sub("", t)
    t = _SUFFIX.sub("", t)
    return t.strip(" .!?,").lower()


# ---------------------------------------------------------------- instant (prediction only; fast_path decides)
INSTANT_RX = re.compile(
    r"^(?:(?:set |turn )?(?:the )?volume\b|(?:un)?mute\b|(?:pause|resume|play|stop)(?: the)? (?:music|song|video|playback)\b|"
    r"(?:pause|resume|next|previous|skip)(?: (?:song|track|video|one))?$|next (?:song|track|video)\b|"
    r"previous (?:song|track|video)\b|(?:go )?(?:back|forward) a (?:song|track)\b|"
    r"(?:set |start )?(?:a |an )?(?:timer|alarm|stopwatch)\b|remind me (?:in|at|to)\b|"
    r"what(?:'s| is) the (?:time|date|weather)\b|what time is it\b|what(?:'s| is) today'?s? date\b|"
    r"(?:take |grab |snap )?(?:a )?screenshot\b|(?:go to |switch to )?workspace (?:\d+|one|two|three|four|five|six|seven|eight|nine)\b|"
    r"(?:turn |switch )?(?:the )?(?:wi-?fi|bluetooth|dnd|do not disturb|night light|mic(?:rophone)?) (?:on|off)\b|"
    r"(?:turn |switch )(?:on|off) (?:the )?(?:wi-?fi|bluetooth|dnd|do not disturb|night light|mic(?:rophone)?)\b|"
    r"(?:set |turn |lower |raise |increase |decrease |dim )?(?:the )?brightness\b|(?:lower|raise|dim) the brightness\b|lock (?:the |my )?(?:screen|computer|pc)\b|"
    r"close (?:this |the )?(?:window|tab|app)\b|(?:what(?:'s| is)|what song is) (?:playing|this song)\b|"
    r"(?:what is |what's |show )?(?:the |my )?(?:cpu|ram|memory|battery|disk) (?:usage|level|use|left)\b|"
    r"(?:my )?ip address\b|(?:open|show|launch) (?:the )?(?:settings|calendar|downloads(?: folder)?)\b|"
    r"(?:what(?:'s| is)|how much is|calculate|calc)\s+[\d(][\d\s.,+\-*/x×÷^%()]*[\d)]\s*\??$|"
    r"(?:open|launch|start)\s+(?:spotify|discord|firefox|chrome|terminal|files|steam|obsidian|code|vs ?code|youtube|gmail|"
    r"github|netflix|reddit|twitter|whatsapp|notepad|calculator|explorer)(?: app)?$|"
    r"play [^,]+ on spotify$|go to (?:youtube|google|github|reddit)$|"
    r"(?:note|remember|write down)\b.{0,6}(?:that |this )?(?!.*\bemail\b))", re.I)

# ---------------------------------------------------------------- text-only
# something about "this", "here" or the screen needs eyes
DEICTIC = re.compile(r"\b(this|these|here|screen|page|site|website|window|tab|video|picture|image|photo|"
                     r"popup|pop-up|button|menu|error|selected|highlighted|on my|open(?:ed)?|clipboard|copied|"
                     r"app|folder|file|document|doc|spreadsheet|email|inbox|message|chat|playing|currently)\b", re.I)
# "that"/"those" pointing at something on screen, not the relative pronoun ("a function that merges two lists")
THAT_REF = re.compile(r"\b(?:that|those)\b(?!\s+(?:\w+s|is|are|was|were|will|can|should|would|has|have|had|do|did|you|i|we|they)\b)", re.I)
# clipboard is read by the text path itself, so a clipboard question is still text-only
CLIPBOARD_OK = re.compile(r"\b(?:clipboard|what i copied|i copied)\b", re.I)

TEXT_START = re.compile(
    r"^(?:what\b(?!(?:'s| is)? (?:on|this|that|these|those|playing|open)\b)|who(?:'s| is| was| are)?\b|whom\b|whose\b|"
    r"when (?:is|was|did|does|will|do)\b|where (?:is|was|are|did|does)\b|why (?:is|are|do|does|did|can't|cant|isn't|"
    r"don't|doesn't)\b|which\b|how (?:many|much|long|far|old|tall|big|fast|hot|cold|deep|high|heavy|do you say|"
    r"do you spell|is|are|does|did|do (?!i\b|we\b))\b|is (?:it|there|a|an|the)\b|are\b|"
    r"was\b|were\b|does\b|do (?:you|i|we|they)\b|did\b|can (?:you|i|we) (?:explain|tell|spell|define|translate|"
    r"convert|calculate|recommend|suggest|give)\b|should (?:i|we)\b|define\b|definition of\b|explain\b|describe\b|compare\b|"
    r"summari[sz]e (?:what i copied|my clipboard|the clipboard|the text i copied)\b|"
    r"translate\b|convert\b|calculate\b|compute\b|spell\b|pronounce\b|tell me (?:about|a|an|how|why|what|who|some|"
    r"something)\b|give me (?:a|an|some|ideas|the)\b|give me (?:\w+ ){0,2}(?:tips|ideas|ways|reasons|examples|facts|options)\b|suggest\b|recommend\b|list\b|name (?:a|an|some|three|five|3|5|ten|10)\b|"
    r"write (?:me )?(?:a|an|some) (?:(?:[\w-]+ ){0,3})?(?:poem|joke|haiku|story|reply|caption|"
    r"limerick|tweet|slogan|message|email|sentence|paragraph|bio|toast|riddle|note|one-liner|essay|function|"
    r"script|program|query|regex|speech|letter|cover letter|summary|song|lyrics)\b|(?:say|tell) (?:me )?(?:a )?"
    r"(?:joke|riddle|fun fact|fact)\b|(?:hi|hello|hey|thanks|thank you|good (?:morning|evening|night|afternoon)|"
    r"how are you|what can you do|who are you|are you there|you there|cheers|nice|great|cool)\b|"
    r"(?:any|got any) (?:ideas|tips|suggestions)\b|(?:random|fun) (?:fact|number)\b|flip a coin|roll a (?:die|dice)|"
    r"pick (?:a|one)\b|synonym|antonym|rhyme|difference between\b|(?:i'?m|i am) (?:feeling|so|really|bored|tired)\b)", re.I)
# a question that still needs the machine
TEXT_BLOCK = re.compile(r"\b(?:on (?:my|the) (?:screen|desktop|pc|computer|laptop|monitor)|my (?:files?|folder|desktop|"
                        r"downloads|inbox|calendar|emails?|messages|battery|cpu|ram|disk|wifi|volume|screen)|"
                        r"currently (?:open|playing|running)|what(?:'s| is) (?:on|open|playing|running)|"
                        r"(?:new|unread|latest|last|recent|any) (?:e-?mails?|mail)\b|(?:my|the) (?:inbox|mail)\b|e-?mails? from\b|\binbox\b|e-?mailed me\b|"
                        r"(?:how many|do i have|have i got|did i get)\b[\w ]{0,20}\b(?:e-?mails?|mail)\b|"
                        r"open (?:windows|tabs|apps)|installed|in (?:this|the) (?:window|tab|page|video|file|folder|"
                        r"document|chat)|do (?:it|that|this) for me|for me\b.*\b(?:click|type|open|send|book|buy))\b", re.I)
# not a quick, cheap answer: needs the strong model even without a screenshot
TEXT_HARD = re.compile(r"\b(?:essay|code|script|function|regex|sql|program|algorithm|in detail|step by step|detailed|"
                       r"thorough|compare|comparison|pros and cons|plan|strategy|analy[sz]e|proof|derive|legal|medical|"
                       r"diagnos|tax|invest|contract|cover letter|resume|report|article|blog|presentation|outline|"
                       r"long|paragraphs?|pages?|words)\b", re.I)

# ---------------------------------------------------------------- screen tasks: simple or not
SIMPLE_START = re.compile(
    r"^(?:open|launch|start|close|quit|exit|switch to|focus|go to|go back|go forward|back to|scroll|click|double.click|"
    r"right.click|press|hit|type|write|enter|search(?: for)?|google|look up|play|pause|resume|zoom|refresh|reload|"
    r"new tab|next tab|previous tab|close tab|minimi[sz]e|maximi[sz]e|full.?screen|move|put|hide|show|select|copy|paste|"
    r"undo|redo|save|bring|toggle|turn|like|subscribe|follow|dismiss|accept|decline|skip|expand|collapse|scroll)\b", re.I)
CHAIN = re.compile(r"(?:\b(?:and then|then|after that|afterwards|after you|once (?:it|that|you)|before that|finally|"
                   r"also|while you|meanwhile|followed by)\b|;|,\s*and\b|,\s*(?:then\s+)?(?:open|click|type|go|send|"
                   r"search|play|close|press|scroll|write|fill|select|copy|paste|save|download|upload|log|sign|create|make|add|"
                   r"set|turn|switch|find|check|read|reply|post|share|rename|move|delete|remove)\b|\band\s+(?:then\s+)?(?:open|click|"
                   r"type|go|send|search|play|close|press|scroll|write|fill|select|copy|paste|save|download|upload|log|sign|"
                   r"create|make|add|set|turn|switch|find|check|read|reply|post|share|rename|move|delete|remove)\b)", re.I)
COMPLEX = re.compile(
    r"\b(?:form|fill(?: it)? (?:in|out)|register|checkout|check out|book(?:ing)?|buy|"
    r"purchase|order|pay|cheapest|compare|research|summari[sz]e|translate (?:this|the)|rewrite|"
    r"proofread|reply to|respond to|draft|compose|send|post|tweet|publish|upload|download|install|uninstall|delete|"
    r"remove|trash|erase|wipe|rename|organi[sz]e|sort|clean ?up|batch|every|each|all (?:of )?(?:the|my|these|those)|"
    r"everything|step by step|spreadsheet|excel|sheet|calendar event|schedule|reschedule|invite|configure|set ?up|"
    r"setup|troubleshoot|fix|debug|figure out|work out|find (?:me )?(?:the|a|an|all|out)|look for|look through|"
    r"go through|check (?:if|whether|my|the (?:latest|new))|make sure|until|keep (?:doing|trying|clicking)|repeat|loop|"
    r"premiere|timeline|sequence|footage|render|export|grade|lut|caption|subtitle|trim|cut|transcri|reframe|"
    r"photoshop|blender|davinci|resolve|obs|stream|record(?:ing)?|screen ?record|passwords?|credentials?|bank|"
    r"payment|credit card|crypto|wallet|commit|push|merge|deploy|log ?in to|log into|sign (?:in|up) (?:to|for|with))\b",
    re.I)
# topic words that only make a task hard when the verb is not a plain "click / type / go to" on a visible label
SOFT_COMPLEX = re.compile(r"\b(?:email|e-?mail|message|whatsapp|discord|slack|telegram|dm|login|log ?in|sign ?in|clip|layer|"
                          r"git|docker|terminal|command|script|ssh|sudo)\b", re.I)
PLAIN_VERB = re.compile(r"^(?:click|double.click|right.click|type|press|hit|focus|scroll|go to|switch to|select|move|"
                        r"open|close|hide|show|dismiss|accept|save|copy|paste|undo|redo)\b", re.I)
FUZZY = re.compile(r"\b(?:something|anything|somewhere|whatever|the one (?:that|with|where|about)|the (?:latest|newest|oldest|"
                   r"biggest|smallest|cheapest|best|worst)\b|which ever|maybe|probably|i think|"
                   r"or something|kind of|sort of|like the|that thing|the thing)\b", re.I)
SCREEN_READ = re.compile(r"\b(?:what(?:'s| is) (?:this|that|on)|what does (?:this|it) say|read (?:this|it|that|the)|"
                         r"describe (?:this|the screen)|why (?:is|isn't|won't|can't|does)|what happened|error|failed|"
                         r"not working|doesn't work|stuck|help me)\b", re.I)
ACTION_VERBS = re.compile(r"\b(?:open|launch|close|click|type|press|scroll|search|play|pause|go|switch|focus|select|copy|"
                          r"paste|save|download|upload|send|write|fill|log|sign|create|make|add|set|turn|find|check|"
                          r"read|reply|post|share|rename|move|delete|remove|drag|drop|zoom|refresh|reload|run|execute|build|test|start|stop|launch)\b", re.I)


@dataclass
class Decision:
    tier: str                      # instant | text | fast | full
    score: float = 0.0             # complexity score for screen tasks (higher = harder)
    reasons: list[str] = field(default_factory=list)
    text_model: str = "full"       # for a text-only answer: "fast" when a cheap model is enough
    screenshot: bool = True        # does this route need the screen?

    def __str__(self) -> str:
        return f"{self.tier}({self.score:g}) " + ",".join(self.reasons)


def complexity(t: str) -> tuple[float, list[str]]:
    """How hard a screen task looks (0 = one obvious step). t is the normalised text."""
    s, why = 0.0, []
    words = t.split()
    n = len(words)
    if n > 14:
        s += 3
        why.append("long")
    elif n > 9:
        s += 1.5
        why.append("wordy")
    elif n > 7:
        s += 0.5
    if CHAIN.search(t):
        s += 3
        why.append("chain")
    verbs = len(ACTION_VERBS.findall(t))
    if verbs >= 3:
        s += 2
        why.append("many-verbs")
    elif verbs == 2 and re.search(r"\band\b|,", t):
        s += 3
        why.append("two-steps")
    m = COMPLEX.search(t)
    if m:
        s += 4
        why.append("complex:" + m.group(0))
    elif SOFT_COMPLEX.search(t) and not PLAIN_VERB.match(t):
        s += 2.5
        why.append("topic")
    if FUZZY.search(t):
        s += 2
        why.append("fuzzy")
    if SCREEN_READ.search(t):
        s += 2.5
        why.append("reads-screen")
    if not SIMPLE_START.match(t):
        s += 1.5
        why.append("odd-verb")
    return s, why


def classify(text: str, *, check_instant: bool = True, quick_match=None) -> Decision:
    """Which path should this request take? Never touches the network or the desktop.

    quick_match: optional callable (quick.match) used as a second opinion for the instant tier."""
    t = normalise(text)
    if not t:
        return Decision(FULL, reasons=["empty"])
    words = t.split()
    if check_instant:
        if INSTANT_RX.match(t) and len(words) <= 12 and not CHAIN.search(t):
            return Decision(INSTANT, screenshot=False, reasons=["instant-pattern"])
        if quick_match is not None and len(words) <= 12 and not CHAIN.search(t):
            try:
                if quick_match(text):
                    return Decision(INSTANT, screenshot=False, reasons=["quick-rule"])
            except Exception:  # noqa: BLE001
                pass
    # text-only: a question or a bit of writing that needs nothing from the machine
    if TEXT_START.match(t) and not TEXT_BLOCK.search(t) and not CHAIN.search(t) and \
            (not (DEICTIC.search(t) or THAT_REF.search(t)) or CLIPBOARD_OK.search(t)) and len(words) <= 40:
        hard = bool(TEXT_HARD.search(t)) or len(words) > 22
        return Decision(TEXT, screenshot=False, text_model="full" if hard else "fast",
                        reasons=["question" + ("-hard" if hard else "")])
    s, why = complexity(t)
    if s <= 1.0:
        return Decision(FAST, s, why or ["simple-step"])
    return Decision(FULL, s, why)


# ---------------------------------------------------------------- picking the model for a decision
def fast_model(cfg: dict, model: str) -> str:
    """The configured cheap model ("" = off). A Claude model id is only used when the main model is a Claude too, so a
    custom provider is never handed an id it cannot serve."""
    fast = str(cfg.get("fast_model") or "").strip()
    if fast.startswith("claude") and not str(model or "").startswith("claude"):
        return ""
    return fast


def pick_model(decision: Decision, model: str, cfg: dict) -> str:
    """The model id this route should use. Without a configured fast model everything runs on the user's model."""
    fast = fast_model(cfg, model)
    if not fast or cfg.get("routing") is False:
        return model
    if decision.tier == FAST:
        return fast
    if decision.tier == TEXT and decision.text_model == "fast":
        return fast
    return model


def enabled(cfg: dict) -> bool:
    return cfg.get("routing") is not False


# ---------------------------------------------------------------- speculative screenshot
class Speculative:
    """Starts capture() on a thread now; take() hands the result over if it is still fresh and for the same screen."""

    def __init__(self, capture, screen=None, clock=time.time) -> None:
        self.screen, self.clock = screen, clock
        self.box: list = []
        self.err: BaseException | None = None
        self.started = clock()
        self.done_at = 0.0
        self._cancel = False
        self.thread = threading.Thread(target=self._run, args=(capture,), daemon=True)
        self.thread.start()

    def _run(self, capture) -> None:
        try:
            img = capture()
            if not self._cancel:
                self.box.append(img)
        except BaseException as e:  # noqa: BLE001
            self.err = e
        self.done_at = self.clock()

    def cancel(self) -> None:
        self._cancel = True

    def take(self, screen=None, timeout: float = 5.0, max_age: float = SPEC_MAX_AGE) -> str | None:
        """The screenshot, or None when it failed, is for another screen, or is too old to trust."""
        if self._cancel or (screen is not None and self.screen is not None and screen is not self.screen):
            return None
        self.thread.join(timeout)
        if not self.box:
            return None
        if self.clock() - self.started > max_age:
            return None  # captured too long ago: the screen has likely changed
        return self.box[0]
