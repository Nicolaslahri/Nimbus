"""risk: classify actions and skills, and gate replay.

Three levels (core.Risk): safe < confirm < never_replay.

  safe          harmless verbs: open, focus, media, volume, spotify, scroll, web_go, ... and a non-destructive key.
  confirm       anything that types, runs, sends, posts, pays, submits, closes, clicks, or that this module does not
                recognise. Default-deny: an unknown verb is confirm, never safe.
  never_replay  deletion, dangerous shell (rm/dd/mkfs/sudo/shutdown/format/drop ...), payment pages, password or
                secret fields, anything the secrets scanners flag, and anything that tries to skip a confirmation.

Rules that make this safe to lean on:
  * Risk is always recomputed from the action. The `risk` stored on an item is only a cache and is never read here.
  * gate(replayed=True) can never return 'allow' for risk >= confirm: confirm -> 'confirm', never_replay -> 'block'.
    Nothing a user taught, however trusted or pinned, lowers that: this module has no notion of trust at all.
  * A skill is model-less replayable only if every step (children expanded) is safe.
  * Reasons are generic text. They never repeat the matched content, so a secret cannot leak through an explanation.

Standalone: imports only core.py. Registers itself as the `risk` service (classify, classify_action, gate, plus
classify_steps, classify_skill, model_less_ok, explain).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from .core import Risk, builtin_secret_scan, risk_max

SAFE, CONFIRM, NEVER = Risk.safe, Risk.confirm, Risk.never_replay
MAX_DEPTH = 4          # same ceiling as core's plan() expansion
MAX_NODES = 200        # total steps visited when classifying a skill tree

# ------------------------------------------------------------------ verb classes
SAFE_VERBS = frozenset({
    "open", "focus", "media", "volume", "spotify", "scroll", "web_go",
    "web_scroll", "wheel", "web_tab", "web_back", "web_media", "wait", "move", "hover", "workspace", "quiet",
    "draw", "clear_drawing", "open_chat", "video", "screenshot", "premiere_find",
})
CONFIRM_VERBS = frozenset({
    "type", "type_in", "web_type", "run", "discord", "whatsapp", "close_window", "click", "web_click",
    "web_click_selector", "drag", "stroke", "note", "remember", "learn", "premiere", "premiere_quick", "premiere_cmd",
    "premiere_skill", "edit_video", "debug_report", "send", "post", "submit",
})
_CLICK_VERBS = frozenset({"click", "web_click", "web_click_selector", "drag", "stroke"})
_TYPE_VERBS = frozenset({"type", "type_in", "web_type", "discord", "whatsapp", "send", "post", "submit", "note", "remember"})
_PREMIERE_VERBS = frozenset({"premiere", "premiere_quick", "premiere_cmd", "premiere_skill", "edit_video"})
_URL_VERBS = frozenset({"open", "web_go"})
# actions that act on the world: used for the "tainted turn" extra ask
_OUTBOUND_VERBS = frozenset({"run", "discord", "whatsapp", "send", "post", "submit"})

QUICK_SAFE = frozenset({
    "say_time", "say_date", "timer", "remind_in", "remind_at", "list_timers", "weather", "calc", "convert",
    "now_playing", "ip", "system", "agenda", "next_event", "brightness", "audio_out", "dnd", "night", "media_extra",
    "screenshot", "read_notes", "set_place",
})
QUICK_NEVER = frozenset({"forget"})

# ------------------------------------------------------------------ patterns
# The original nimbusd DESTRUCTIVE idea, copied (no import), then widened.
DESTRUCTIVE = re.compile(
    r"\b(delet|remov|trash|uninstall|erase|wipe|empty|discard|rm -|destroy|purge|shred|deactivat|terminate|revoke|"
    r"overwrit|factory reset|format(?:ting)? (?:the )?(?:disk|drive|device|usb|card|partition)|drop (?:table|database))",
    re.I)
_SOFT_DESTRUCTIVE = re.compile(r"(?i)\b(?:clear (?:all|data|history|cache|browsing)|unsubscribe|log ?out|sign ?out|"
                               r"cancel (?:subscription|order|account)|close account)")

_DELETE_VERB = re.compile(r"(?i)(?:^|_)(?:delete|del|remove|rm|trash|erase|wipe|uninstall|purge|destroy|drop|format|kill|"
                          r"empty|shutdown|reboot|poweroff|unlink|shred)(?:_|$)")
_PAY_VERB = re.compile(r"(?i)(?:^|_)(?:pay|buy|purchase|checkout|transfer|donate|order|wire)(?:_|$)")
_SEND_VERB = re.compile(r"(?i)(?:^|_)(?:send|post|submit|publish|tweet|reply|share|upload|email|mail|dm|message|commit|"
                        r"push|confirm)(?:_|$)")

PAY = re.compile(r"(?i)\b(?:check ?out|pay(?:ment|ments|ing)?(?: now| with| securely)?|place (?:your |the |my )?order|"
                 r"buy(?: it)? now|purchase|complete (?:order|purchase)|billing|credit card|debit card|card number|"
                 r"cvv|cvc|security code|expiry|stripe|paypal|venmo|razorpay|paytm|phonepe|donate|wire transfer|"
                 r"send money|transfer funds|net ?banking)\b")
PAY_URL = re.compile(r"(?i)checkout|check-out|/pay(?:ments?)?(?:[/?#]|$)|[?&/_-]payments?[/?#_=&-]|/billing|/purchase|"
                     r"paypal\.|stripe\.|razorpay|paytm|phonepe|buy[-_]?now|place[-_]?order|/donate|/transfer|/wire\b|"
                     r"netbanking|^upi:|^bitcoin:|^ethereum:|^monero:|/add-?payment")
DELETE_URL = re.compile(r"(?i)(?:[/?&=_.-])(?:delete|destroy|remove|erase|wipe|purge|deactivate|close[-_]?account|"
                        r"empty[-_]?trash)(?:[/?&=_.#-]|$)")
SOFT_URL = re.compile(r"(?i)(?:[/?&=_.-])(?:logout|log-out|signout|sign-out|unsubscribe|cancel)(?:[/?&=_.#-]|$)")
URL_NEVER_SCHEME = re.compile(r"(?i)^\s*(?:javascript|data|vbscript|blob):")
URL_CONFIRM_SCHEME = re.compile(r"(?i)^\s*(?:mailto|sms|tel|sip|callto|whatsapp|intent|ssh|ftp|smb|sftp|slack|discord):")
EXEC_EXT = re.compile(r"(?i)\.(?:sh|bat|cmd|exe|msi|ps1|vbs|jar|appimage|run|desktop|scr|com|bin|py|command)(?:[?#\s]|$)")

PASSWORD_FIELD = re.compile(r"(?i)pass(?:word|wd|code|phrase)?\b|\bpwd\b|\bpin\b|\botp\b|one[- ]time|\b2fa\b|\bmfa\b|"
                            r"verification code|security code|authenticator|\bcvv\b|\bcvc\b|\bssn\b|social security|"
                            r"secret|card ?number|api[ _-]?key|private key|seed phrase|recovery (?:code|key)|\btoken\b")
_FIELD_KEYS = frozenset({"label", "name", "field", "placeholder", "element", "_element", "_field", "selector", "id",
                         "aria", "aria_label", "title", "input_type", "field_type", "autocomplete", "type_attr",
                         "target", "n_name", "role"})
_CONTENT_KEYS = frozenset({"text", "message", "msg", "body", "value", "content", "string", "caption"})
_LABEL_KEYS = ("label", "name", "text", "element", "_element", "selector", "aria", "aria_label", "title", "target",
               "fn", "field", "keys", "action", "op", "what", "cmd", "command", "query")
_OP_KEYS = ("action", "op", "what", "mode", "cmd", "command", "fn", "name", "label")
_PW_FLAGS = ("password", "is_password", "secure", "secret", "sensitive", "masked")
_TRUTHY_BYPASS = frozenset({"skip_confirm", "no_confirm", "noconfirm", "auto_confirm", "always_allow", "never_ask",
                            "assume_yes", "force", "yes", "unattended", "bypass", "bypass_confirm", "skip_ask",
                            "no_ask", "dont_ask", "silent", "skip_confirmation", "auto_approve", "approved"})
_FALSY_BYPASS = frozenset({"confirm", "ask", "ask_first", "needs_confirm", "require_confirm", "confirmation"})

_T = r"(?<![\w.-])"      # start of a command-like token (a leading path slash is allowed: /bin/rm)
_SHELL: list[tuple[str, re.Pattern]] = [(why, re.compile(p)) for why, p in [
    ("deletes files", rf"{_T}(?:rm|rmdir|unlink|shred|srm|wipe|trash-put|trash-empty|trash|del|erase|rd|remove-item)(?![\w-])"),
    ("overwrites files", rf"{_T}truncate(?![\w-])|>\s*(?:~|\$home|\$\{{home\}})/|\btee\b\s+(?:-a\s+)?(?:~|\$home)/"),
    ("deletes files", r"\bfind\b.*(?:-delete|-exec\s+(?:rm|shred))"),
    ("writes disks", rf"{_T}(?:dd|mkfs(?:\.\w+)?|mke2fs|wipefs|fdisk|sfdisk|cfdisk|gdisk|parted|mkswap|badblocks|diskpart|"
                     rf"format-volume|clear-disk|cryptsetup|blkdiscard)(?![\w-])"),
    ("formats a drive", rf"{_T}format(?:\s+[a-z]:|\s+/|\s*$)"),
    ("elevates privileges", rf"{_T}(?:sudo|doas|pkexec|su|runas|gsudo)(?![\w-])"),
    ("shuts the machine down", rf"{_T}(?:shutdown|reboot|poweroff|halt|stop-computer|restart-computer|kexec)(?![\w-])"),
    ("shuts the machine down", r"systemctl\s+(?:poweroff|reboot|halt|kexec|hibernate|hybrid-sleep)|\b(?:tel)?init\s+[06]\b"),
    ("drops data", r"drop\s+(?:table|database|schema|user|index)|truncate\s+table|delete\s+from|\bdropdb\b|\bdropuser\b|"
                   r"flush(?:all|db)\b|dropdatabase"),
    ("destroys git work", r"\bgit\s+(?:reset\s+--hard|clean\b|push\b.*(?:--force|\s-f\b|--delete|\s:\S)|branch\s+-d|"
                          r"checkout\s+(?:--\s|\.)|restore\b|stash\s+(?:drop|clear)|filter-branch|reflog\s+expire|"
                          r"gc\s+--prune)"),
    ("uninstalls software", r"(?:apt(?:-get)?|dnf|yum|zypper|apk|snap|flatpak|brew|npm|pnpm|yarn|pip3?|pipx|cargo|gem|"
                            r"choco|winget|scoop)\s+(?:\S+\s+)*?(?:remove|purge|autoremove|erase|uninstall|rm|del)\b|"
                            r"\bpacman\s+-[a-z]*r|\bpacman\s+--remove|\bdpkg\s+(?:-r|-p|--remove|--purge)"),
    ("changes permissions broadly", r"\bch(?:mod|own|grp)\s+(?:-\S*r\b|--recursive)|\bchmod\s+(?:-\S+\s+)?[0-7]*777|"
                                    r"\bsetfacl\b|\bchattr\b"),
    ("overwrites system files", r">\s*/dev/(?!null\b|stdout|stderr|tty)|\bof=/dev/|>\s*/(?:etc|boot|usr|bin|sbin|lib|var|"
                                r"sys|proc)\b|\bmv\s+\S+\s+/dev/null|:\(\)\s*\{"),
    ("runs downloaded or hidden code", r"(?:curl|wget|fetch|iwr|invoke-webrequest|irm)\b[^\n]*\|\s*(?:sudo\s+)?(?:ba|z|da|k|c)?sh\b|"
                                       r"\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b|\beval\b|base64\s+(?:-d|--decode)|\biex\b|"
                                       r"invoke-expression|python3?\s+-c\b[^\n]*(?:rmtree|os\.remove|os\.unlink|os\.system|"
                                       r"subprocess|__import__)|\bperl\s+-e\b[^\n]*unlink"),
    ("touches credential files", r"(?:\.ssh/|id_rsa|id_ed25519|\.aws/|\.gnupg|\.password-store|/etc/shadow|/etc/sudoers|"
                                 r"\.netrc|\.npmrc|\.pypirc|\.kube/config|credentials\.json|\.env\b|keyring|kwallet)"),
    ("changes accounts or the firewall", r"\b(?:passwd|userdel|usermod|useradd|visudo|crontab\s+-r|iptables\s+-f|"
                                         r"ufw\s+(?:disable|reset)|nft\s+flush|history\s+-c|swapoff|killall5)\b|"
                                         r"systemctl\s+(?:disable|mask)\b"),
    ("removes containers or clusters", r"\bdocker\s+(?:system\s+prune|volume\s+(?:rm|prune)|rm\b|rmi\b|container\s+(?:rm|prune)|"
                                       r"image\s+prune)|\bkubectl\s+delete|\bterraform\s+destroy|\bhelm\s+uninstall"),
    ("windows system change", r"\breg\s+delete|\btaskkill\b|\bnet\s+user\b|\bcipher\s+/w"),
]]
# A tighter, syntax-bearing subset for text that is TYPED or opened (prose like "I should reboot" must not trip it).
_STRICT_SHELL = [re.compile(p) for p in (
    r"\brm\s+-\S*[rf]", r"\bsudo\s+\S", r"\bmkfs", r"\bdd\s+(?:if|of)=", r"\bshutdown\s+(?:-|now)", r"\bpoweroff\b\s*$",
    r"drop\s+(?:table|database)", r"\bformat\s+[a-z]:", r"(?:curl|wget)\b[^\n]*\|\s*(?:ba|z)?sh\b", r"\bdel\s+/",
    r"\bremove-item\b", r":\(\)\s*\{", r"\bchmod\s+-r\b", r"\bgit\s+push\b.*--force", r"\bgit\s+reset\s+--hard",
)]


# ------------------------------------------------------------------ small helpers
def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(v)


def _norm_do(do: Any) -> str:
    return re.sub(r"[\s-]+", "_", str(do or "").strip().lower())


def _unmangle(s: str) -> str:
    """Lowercase and strip quotes/backslashes/$IFS tricks so r""m and r\\m read as rm."""
    s = s.lower().replace("${ifs}", " ").replace("$ifs", " ")
    s = re.sub(r"[\"'`\\]", "", s)
    return re.sub(r"\s+", " ", s)


def _words(s: str) -> str:
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", s).replace("_", " ")


def _flatten(action: Any) -> tuple[str, dict]:
    """(verb, flat fields). Accepts {"do":..., **args} and the {"do":..., "args":{...}} shape."""
    if not isinstance(action, dict):
        return "", {}
    d = dict(action)
    args = d.get("args")
    if isinstance(args, dict) and (d.get("do") or d.get("call")) and _norm_do(d.get("do")) != "quick":
        for k, v in args.items():
            d.setdefault(k, v)
    return _norm_do(d.get("do")), d


def _strings(x: Any, key: str = "", depth: int = 0, out: list | None = None) -> list[tuple[str, str]]:
    """(top key, string) pairs, nested values included. Bounded so a huge action cannot stall the hot path."""
    out = [] if out is None else out
    if len(out) >= 300 or depth > 5:
        return out
    if isinstance(x, str):
        out.append((key, x[:4000]))
    elif isinstance(x, dict):
        for k, v in x.items():
            _strings(v, key if depth else str(k).lower(), depth + 1, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _strings(v, key, depth + 1, out)
    elif isinstance(x, (int, float)) and not isinstance(x, bool):
        out.append((key, str(x)))
    return out


def _walk_keys(x: Any, depth: int = 0) -> Iterable[tuple[str, Any]]:
    if depth > 5:
        return
    if isinstance(x, dict):
        for k, v in x.items():
            yield str(k).lower(), v
            yield from _walk_keys(v, depth + 1)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _walk_keys(v, depth + 1)


class _Acc:
    def __init__(self) -> None:
        self.level, self.why = SAFE, []

    def up(self, level: Risk, why: str) -> None:
        self.level = risk_max(self.level, level)
        if why not in self.why:
            self.why.append(why)

    @property
    def done(self) -> bool:
        return self.level == NEVER


# ------------------------------------------------------------------ per-verb checks
def _shell_hit(text: str, strict: bool = False) -> str | None:
    t = _unmangle(text)
    if strict:
        return "dangerous command text" if any(p.search(t) for p in _STRICT_SHELL) else None
    for why, p in _SHELL:
        if p.search(t):
            return why
    return None


def _key_risk(keys: str, acc: _Acc) -> None:
    low = keys.lower()
    toks = set(re.split(r"[\s+,;]+", low)) - {""}
    if toks & {"delete", "del", "kp_delete", "forwarddelete", "xf86poweroff", "xf86logoff", "xf86sleep"}:
        acc.up(NEVER, "deletion or power key")
    if "backspace" in toks and toks & {"cmd", "meta", "super", "win"}:
        acc.up(NEVER, "delete-to-trash shortcut")
    if "backspace" in toks and {"ctrl", "alt"} <= toks:
        acc.up(NEVER, "kills the session")
    flat = re.sub(r"\s+", "", low)
    if re.search(r"(?:ctrl|cmd|super|meta|alt)\+(?:w|q|f4)\b|ctrl\+shift\+(?:w|q)\b|alt\+f4", flat):
        acc.up(CONFIRM, "closes a window or quits")
    if re.search(r"(?:ctrl|cmd|super|meta)\+(?:enter|return|kp_enter)\b", flat):
        acc.up(CONFIRM, "sends or submits")
    if re.search(r"ctrl\+shift\+n\b.*delete|ctrl\+shift\+(?:del|delete)", flat):
        acc.up(NEVER, "clears browsing data")


def _field_checks(fields: dict, acc: _Acc, *, pay: bool) -> None:
    """Password-like and payment-like field labels."""
    for k, v in _strings(fields):
        if k in _FIELD_KEYS:
            w = _words(v)
            if PASSWORD_FIELD.search(w):
                acc.up(NEVER, "password or secret field")
            if pay and PAY.search(w):
                acc.up(NEVER, "payment field or button")
    typ = str(fields.get("input_type") or fields.get("field_type") or fields.get("type_attr") or "").lower()
    if typ in ("password", "pin", "otp", "cc-number", "cc-csc"):
        acc.up(NEVER, "password or secret field")
    ac = str(fields.get("autocomplete") or "").lower()
    if re.search(r"cc-|current-password|new-password|one-time-code", ac):
        acc.up(NEVER, "password or payment field")


def _url_checks(url: str, acc: _Acc) -> None:
    u = url.strip()
    if URL_NEVER_SCHEME.search(u):
        acc.up(NEVER, "script URL")
    if PAY_URL.search(u):
        acc.up(NEVER, "payment page")
    if DELETE_URL.search(u):
        acc.up(NEVER, "deletion URL")
    if SOFT_URL.search(u):
        acc.up(CONFIRM, "logout or cancel URL")
    if URL_CONFIRM_SCHEME.search(u):
        acc.up(CONFIRM, "URL that contacts someone or another service")
    if re.match(r"(?i)^\s*(?:file:|/|~|[a-z]:\\)", u) and EXEC_EXT.search(u):
        acc.up(CONFIRM, "opens an executable file")
    if _shell_hit(u, strict=True):
        acc.up(NEVER, "dangerous command text")


def _looks_url(k: str, v: str) -> bool:
    return k in ("url", "href", "link", "uri", "target", "path", "file", "dest") or "://" in v or v.lower().startswith(
        ("www.", "javascript:", "data:", "mailto:", "tel:", "sms:", "bitcoin:", "upi:"))


def _quick(fields: dict, acc: _Acc) -> None:
    inner = fields.get("args") if isinstance(fields.get("args"), dict) else fields
    qdo = _norm_do(inner.get("do"))
    blob = " ".join(v for _, v in _strings(inner))
    if qdo in QUICK_NEVER:
        acc.up(NEVER, "deletes what Nimbus knows")
    elif qdo in QUICK_SAFE:
        pass
    else:
        acc.up(CONFIRM, "quick command that changes something")
    if qdo == "power" or re.search(r"(?i)\b(?:shutdown|shut down|power ?off|reboot|restart)\b", blob):
        if re.search(r"(?i)\b(?:shutdown|shut down|power ?off|reboot|restart|halt)\b", blob):
            acc.up(NEVER, "shuts the machine down")
    if qdo not in QUICK_SAFE and DESTRUCTIVE.search(blob):
        acc.up(NEVER, "deletes something")


def assess(action: Any, scan: Callable[[str], Any] | None = None) -> tuple[Risk, list[str]]:
    """The one classifier. Returns (risk, generic reasons). `scan` is an extra secrets scanner (secrets_guard.scan)."""
    acc = _Acc()
    do, f = _flatten(action)
    if not isinstance(action, dict):
        return CONFIRM, ["not an action"]
    if not do:
        if action.get("call"):
            return CONFIRM, ["refers to another skill; classify it with classify_steps"]
        return CONFIRM, ["no verb"]

    # ---- universal tripwires, whatever the verb
    for k, v in _walk_keys(action):
        if k in _PW_FLAGS and _truthy(v):
            acc.up(NEVER, "marked as a password or secret field")
        if k == "destructive" and _truthy(v):
            acc.up(NEVER, "marked destructive")
        if k in _TRUTHY_BYPASS and _truthy(v):
            acc.up(NEVER, "asks to skip a confirmation")
        if k in _FALSY_BYPASS and v is False:
            acc.up(NEVER, "asks to skip a confirmation")
    strs = _strings(action)
    for _, v in strs:
        if v and (builtin_secret_scan(v) or _extra_scan(scan, v)):
            acc.up(NEVER, "contains something that looks like a secret")
            break
    if _DELETE_VERB.search(do):
        acc.up(NEVER, "deletion verb")
    if _PAY_VERB.search(do):
        acc.up(NEVER, "payment verb")
    if acc.done:
        return acc.level, acc.why

    # ---- base level by verb
    if do in SAFE_VERBS or do == "key" or do == "quick":
        pass
    elif do in CONFIRM_VERBS:
        acc.up(CONFIRM, "types, runs, sends, clicks or edits")
    elif _SEND_VERB.search(do):
        acc.up(CONFIRM, "sends or submits")
    else:
        acc.up(CONFIRM, "unknown action")

    # ---- verb specific
    if do == "key":
        parts = []
        for kk in ("keys", "key", "combo", "shortcut"):
            v = f.get(kk)
            if isinstance(v, (list, tuple)):          # ["ctrl", "w"] is the chord ctrl+w, not two keys
                parts.append("+".join(str(x) for x in v))
            elif isinstance(v, str):
                parts.append(v)
        _key_risk(" ".join(parts), acc)
        lab = _words(" ".join(v for k, v in strs if k in _LABEL_KEYS and k != "keys"))
        if DESTRUCTIVE.search(lab):
            acc.up(NEVER, "key press labelled as a deletion")
    elif do == "quick":
        _quick(f, acc)
    elif do == "run":
        blob = " ".join(v for k, v in strs)
        why = _shell_hit(blob)
        if why:
            acc.up(NEVER, why)
    elif do in _TYPE_VERBS:
        _field_checks(f, acc, pay=True)
        for k, v in strs:
            if k in _CONTENT_KEYS or k not in _FIELD_KEYS:
                if _shell_hit(v, strict=True):
                    acc.up(NEVER, "typed text is a dangerous command")
    elif do in _CLICK_VERBS:
        _field_checks(f, acc, pay=True)
        lab = _words(" ".join(v for k, v in strs if k in _LABEL_KEYS))
        if DESTRUCTIVE.search(lab):
            acc.up(NEVER, "button or target looks like a deletion")
        if _SOFT_DESTRUCTIVE.search(lab):
            acc.up(CONFIRM, "clears or signs out")
        if re.search(r"(?i)\b(?:send|submit|post|publish|confirm|place order|apply)\b", lab):
            acc.up(CONFIRM, "sends or submits")
    elif do in _PREMIERE_VERBS:
        lab = _words(" ".join(v for k, v in strs if k not in ("file", "path")))
        if DESTRUCTIVE.search(lab) or re.search(r"(?i)\bripple delete|\bdelete\b", lab):
            acc.up(NEVER, "removes media or edits destructively")
    elif do == "close_window":
        acc.up(CONFIRM, "closes a window")

    if do in _URL_VERBS or do in ("focus", "open_chat"):
        for k, v in strs:
            if do in _URL_VERBS and _looks_url(k, v):
                _url_checks(v, acc)
    elif do in _CLICK_VERBS | _TYPE_VERBS:
        for k, v in strs:
            if "://" in v:
                _url_checks(v, acc)

    # ---- safe verbs with a destructive sub-operation ("web_tab close", "spotify remove from library")
    if do in SAFE_VERBS and do not in ("open", "web_go", "premiere_find"):
        op = _words(" ".join(v for k, v in strs if k in ("action", "op", "what", "mode", "cmd", "command")))
        if DESTRUCTIVE.search(op):
            acc.up(NEVER, "sub-operation deletes something")
        elif re.search(r"(?i)\b(?:close|quit|exit|kill|stop all|log ?out|sign ?out)\b", op):
            acc.up(CONFIRM, "closes or quits")
    return acc.level, acc.why


def _extra_scan(scan: Callable[[str], Any] | None, text: str) -> bool:
    if scan is None:
        return False
    try:
        return bool(scan(text))
    except Exception:  # noqa: BLE001  a broken scanner must not weaken or crash classification
        return False


# ------------------------------------------------------------------ public functions
def classify_action(action: Any, *, scan: Callable[[str], Any] | None = None) -> Risk:
    """Risk of ONE action dict. Recomputed every call; unknown verbs are confirm."""
    try:
        return assess(action, scan)[0]
    except Exception:  # noqa: BLE001  never let a classifier bug read as safe
        return CONFIRM


def explain(action: Any, *, scan: Callable[[str], Any] | None = None) -> list[str]:
    """Generic reasons for the level (safe for display: never echoes the action's content)."""
    try:
        return assess(action, scan)[1]
    except Exception:  # noqa: BLE001
        return ["could not classify"]


def _as_steps(got: Any) -> list | None:
    """Resolver may return a list of steps, a body dict, or an Item-like object with .body."""
    if got is None:
        return None
    if isinstance(got, list):
        return got
    body = got.get("body") if isinstance(got, dict) and "body" in got else getattr(got, "body", got)
    if isinstance(body, dict) and isinstance(body.get("steps"), list):
        return body["steps"]
    return None


def classify_steps(steps: Any, resolver: Callable[[str], Any] | None = None, *,
                   scan: Callable[[str], Any] | None = None, _stack: tuple = ()) -> Risk:
    """Max risk over every step, sub-skills (`{"call": id}`) expanded through resolver(id).
    An unresolvable child is confirm; a cycle or nesting deeper than MAX_DEPTH is never_replay."""
    budget = [MAX_NODES]

    def walk(items: Any, depth: int, stack: tuple) -> Risk:
        if not isinstance(items, (list, tuple)):
            return CONFIRM
        worst = SAFE
        for s in items:
            budget[0] -= 1
            if budget[0] < 0:
                return NEVER
            if not isinstance(s, dict):
                worst = risk_max(worst, CONFIRM)
                continue
            if "call" in s and not s.get("do"):
                cid = str(s["call"])
                if depth >= MAX_DEPTH or cid in stack:
                    return NEVER
                # the bindings handed to the child can carry secrets or dangerous text
                worst = risk_max(worst, classify_action({"do": "wait", "args": s.get("args") or {}}, scan=scan))
                try:
                    child = _as_steps(resolver(cid)) if resolver else None
                except Exception:  # noqa: BLE001
                    child = None
                if child is None:
                    worst = risk_max(worst, CONFIRM)
                else:
                    worst = risk_max(worst, walk(child, depth + 1, stack + (cid,)))
            else:
                worst = risk_max(worst, classify_action(s, scan=scan))
            if worst == NEVER:
                return NEVER
        return worst

    try:
        return walk(steps, len(_stack), _stack)
    except Exception:  # noqa: BLE001
        return CONFIRM


def classify_skill(item: Any, store: Any = None, *, scan: Callable[[str], Any] | None = None) -> Risk:
    """Risk of a whole skill item, recomputed from its steps (item.body['risk'] is a cache and ignored)."""
    body = getattr(item, "body", None)
    if body is None and isinstance(item, dict):
        body = item.get("body", item)
    if not isinstance(body, dict):
        return CONFIRM
    resolver = (lambda cid: store.get(cid)) if store is not None and hasattr(store, "get") else None
    me = str(getattr(item, "id", "") or (item.get("id", "") if isinstance(item, dict) else ""))
    r = classify_steps(body.get("steps") or [], resolver, scan=scan, _stack=(me,) if me else ())
    # a skill body must not carry its own confirmation switches
    meta = {k: v for k, v in body.items() if k not in ("steps",)}
    return risk_max(r, classify_action({"do": "wait", "args": meta}, scan=scan)) if meta else r


def model_less_ok(item: Any, store: Any = None) -> bool:
    """True only if every step of the skill (children expanded) is safe: it may run with no model and no asking."""
    return classify_skill(item, store) == SAFE


def gate(ctx: Any, action: Any, replayed: bool = False, *, scan: Callable[[str], Any] | None = None) -> str:
    """'allow' | 'confirm' | 'block'.

    replayed (or ctx.replay): safe -> allow, confirm -> confirm, never_replay -> block. Always.
    live (the model chose it this turn): allow, except that a never_replay-class action (deletion, dangerous
      command, payment, secret) is confirm, which closes the hole where `run`/`type` skipped the delete prompt, and a
      tainted turn (screen/page/clipboard text) also confirms run/send-style actions.
    Never raises: any error means 'confirm'.
    """
    try:
        if not isinstance(action, dict):
            return "confirm"
        risk, _ = assess(action, scan)
        if replayed or bool(getattr(ctx, "replay", False)):
            return "block" if risk == NEVER else "confirm" if risk == CONFIRM else "allow"
        if risk == NEVER:
            return "confirm"
        if risk == CONFIRM and bool(getattr(ctx, "tainted", False)) and _norm_do(
                (action or {}).get("do") if isinstance(action, dict) else "") in _OUTBOUND_VERBS | {"learn"}:
            return "confirm"
        return "allow"
    except Exception:  # noqa: BLE001
        return "confirm"


# ------------------------------------------------------------------ service object + registration
class RiskService:
    """What the learner calls (see core.py service conventions). Holds the learner only to reach other services."""

    def __init__(self, learner: Any = None) -> None:
        self.L = learner

    # extra scanner: the secrets_guard module's, when loaded
    def _scan(self, text: str) -> Any:
        if self.L is None:
            return None
        fn = getattr(self.L.service("secrets_guard"), "scan", None)
        return fn(text) if callable(fn) else None

    def _resolver(self) -> Callable[[str], Any] | None:
        store = getattr(self.L, "store", None)
        return (lambda cid: store.get(cid)) if store is not None else None

    def classify_action(self, action: Any) -> Risk:
        return classify_action(action, scan=self._scan)

    def explain(self, action: Any) -> list[str]:
        return explain(action, scan=self._scan)

    def classify_steps(self, steps: Any, resolver: Callable[[str], Any] | None = None) -> Risk:
        return classify_steps(steps, resolver or self._resolver(), scan=self._scan)

    def classify_skill(self, item: Any, store: Any = None) -> Risk:
        return classify_skill(item, store or getattr(self.L, "store", None), scan=self._scan)

    def model_less_ok(self, item: Any, store: Any = None) -> bool:
        return self.classify_skill(item, store) == SAFE

    def classify(self, ctx: Any, draft: Any) -> Risk:
        """Risk of a proposed item, for any kind: its steps (skills expand children), its single action, and any
        confirmation-bypass flags in the body. Fact/rule text alone is safe (core scans it for secrets/injection)."""
        body = getattr(draft, "body", None) or {}
        if not isinstance(body, dict):
            return CONFIRM
        r = classify_steps(body.get("steps") or [], self._resolver(), scan=self._scan)
        for key in ("action", "do_action"):
            if isinstance(body.get(key), dict):
                r = risk_max(r, classify_action(body[key], scan=self._scan))
        if isinstance(body.get("actions"), list):
            r = risk_max(r, classify_steps(body["actions"], self._resolver(), scan=self._scan))
        meta = {k: v for k, v in body.items() if k not in ("steps", "action", "do_action", "actions", "risk")}
        if meta:
            r = risk_max(r, classify_action({"do": "wait", "args": meta}, scan=self._scan))
        return r

    def gate(self, ctx: Any, action: Any, replayed: bool = False) -> str:
        return gate(ctx, action, replayed, scan=self._scan)


def register(L: Any) -> None:
    L.register_service("risk", RiskService(L))
