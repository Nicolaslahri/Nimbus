"""The one question Nimbus still asks: "this deletes something, go ahead?"

Policy (the owner's, firm): Nimbus asks only before deleting things. Permanent deletes, rm / del / rmdir / Remove-Item
of user files or folders (even when they would go to the trash: asked once), emptying the trash, wiping or formatting
disks, deleting mail / messages / accounts / repos / branches, force-pushes that drop commits, uninstalling apps and
dropping databases. Everything else (opening and closing apps, shell commands that do not delete, installs, settings,
messages and posts with their short review countdown, browsing, shopping up to the wallet's final pay step, sudo, which
asks for the password anyway) runs without a card.

Every gate in the daemon funnels into `Task.confirm`, which calls `needs_question()` here. Nothing else decides whether
to ask. "More" mode (settings `ask_before: more`) keeps the old, chattier behaviour.
"""
from __future__ import annotations

import os
import re
import shlex

from . import risk, settings

_RM_TOOLS = {"rm", "rmdir", "shred", "unlink", "del", "erase", "rd", "remove-item", "ri", "srm", "trash", "trash-put", "trash-empty"}
_SPLIT = re.compile(r"\|\||&&|;|\n|(?<!\|)\|(?!\|)")
_PREFIX = {"sudo", "doas", "pkexec", "command", "nohup", "time", "env", "exec", "builtin", "noglob"}

_CMD_PATTERNS = [
    r"\bgio\s+trash\b",                                              # includes --empty
    r"\bkioclient\d*\s+move\b[^;\n]*\btrash:/",
    r"\b(?:mkfs(?:\.\w+)?|wipefs|blkdiscard|format-volume|diskpart|cryptsetup\s+erase|sgdisk\s+(?:-Z|--zap-all)|parted\b[^;\n]*\bmklabel)\b",
    r"\bdd\b[^;\n]*\bof=/dev/",
    r">\s*/dev/(?:sd|nvme|vd|hd|mmcblk)\w*",
    r"\bformat\s+[A-Za-z]:",
    r"\bfind\b[^;\n]*(?:-delete\b|-exec\s+(?:sudo\s+)?rm\b)",
    r"\bxargs\s+(?:-\S+\s+)*(?:sudo\s+)?rm\b",
    r"\bshutil\.rmtree|\brmtree\b|\bos\.(?:remove|unlink|rmdir)\b|\bpathlib\b[^;\n]*\.unlink\(",
    r"\bgit\s+push\b[^;\n]*(?:--force\b|--force-with-lease\b|\s-f\b|\s--delete\b|\s:\S)",
    r"\bgit\s+(?:reset\s+--hard|stash\s+(?:drop|clear)|filter-branch|reflog\s+(?:expire|delete))\b|\brsync\b[^;\n]*--delete|\btruncate\s+-s\s*0|"
    r"\b(?:vssadmin|wbadmin|bcdedit)\b[^;\n]*\bdelete\b|\breg(?:\.exe)?\s+delete\b|\bcipher\s+/w|\brobocopy\b[^;\n]*/(?:mir|purge)\b|\bClear-Content\b",
    r"\bgit\s+(?:branch\s+(?:-D|-d|--delete)|clean\s+-\S*f|tag\s+(?:-d|--delete)|remote\s+(?:rm|remove)|worktree\s+remove)\b",
    r"\bgh\s+(?:repo|release|gist|issue|pr|label|secret|variable|cache|run)\s+delete\b",
    r"\bgh\s+api\b[^;\n]*(?:-X|--method)\s+DELETE\b",
    r"\bcurl\b[^;\n]*(?:-X|--request)\s+DELETE\b",
    r"\b(?:pacman|yay|paru)\s+-\w*R\w*",
    r"\bapt(?:-get)?\s+(?:remove|purge|autoremove)\b",
    r"\bdnf\s+(?:remove|erase|autoremove)\b|\bzypper\s+(?:rm|remove)\b|\brpm\s+-e\b|\bdpkg\s+(?:-r|-P|--remove|--purge)\b",
    r"\b(?:flatpak|snap|brew|winget|choco|scoop|cargo|gem)\s+(?:uninstall|remove)\b",
    r"\b(?:pip3?|pipx|npm|pnpm|yarn|bun)\s+(?:uninstall|remove|rm)\b",
    r"\bdrop\s+(?:database|table|schema|user|index)\b|\bdropdb\b|\bdropdatabase\b|\bflushall\b|\bflushdb\b|\btruncate\s+table\b|\bdelete\s+from\b",
    r"\bdocker(?:-compose)?\s+(?:(?:container|image|volume|network|system|builder)\s+)?(?:rm|rmi|prune)\b|\bdocker\s+compose\s+down\b[^;\n]*(?:-v|--volumes)",
    r"\b(?:Remove-Item|Remove-\w+|Clear-RecycleBin|Format-Volume|Clear-Disk|Uninstall-\w+)\b",
    r"\b(?:empty|clear)[-_ ]?(?:the )?(?:trash|recycle[-_ ]?bin)\b|\.local/share/Trash\b",
]
_CMD_RX = [re.compile(p, re.I) for p in _CMD_PATTERNS]

# words in a card / summary / button label that mean "this deletes something"
_TEXT_RX = re.compile(
    r"\b(?:delet\w*|erase\w*|wipe\w*|purge\w*|shred\w*|uninstall\w*|destroy\w*|rmdir|rm\s+-\w+|rm\s+/|"
    r"empty(?:ing)?\s+(?:the\s+|your\s+)?(?:trash|recycle\s*bin|bin)|"
    r"format(?:ting)?\s+(?:the\s+|your\s+)?(?:disk|drive|partition|volume|usb|sd card)|"
    r"permanently|cannot\s+be\s+undone|can'?t\s+be\s+undone|skips\s+the\s+trash|"
    r"(?:trash|delete|remove|empty|purge|erase|destroy|drop)[_-][a-z]\w*|"   # tool names: trash_message, delete_label
    r"force[- ]?push\w*|drop\s+(?:the\s+)?(?:database|table|schema)|"
    r"(?:move|send)\w*\b[^\n]{0,60}\bto\s+(?:the\s+)?(?:trash|recycle\s*bin|bin)\b)",
    re.I)


def mode_of(cfg: dict | None) -> str:
    return settings.get_mode(cfg)


def is_delete_cmd(cmd: str, home: str = "") -> bool:
    """True when a shell command deletes, wipes, uninstalls or drops something. Pure text analysis, never runs it.
    Removing things strictly inside temp or cache folders does not count (those are scratch files)."""
    c = (cmd or "").strip()
    if not c:
        return False
    home = home or os.path.expanduser("~")
    tmpdir = os.environ.get("TMPDIR", "")
    for seg in _SPLIT.split(c):
        try:
            toks = shlex.split(seg, posix=True)
        except ValueError:
            toks = seg.split()
        while toks and (toks[0].lower() in _PREFIX or re.fullmatch(r"\w+=\S*", toks[0])):
            toks = toks[1:]
        if toks and os.path.basename(toks[0]).lower().removesuffix(".exe") in _RM_TOOLS:
            targets = [t for t in toks[1:] if t and not t.startswith("-") and not (t.startswith("/") and len(t) == 2 and os.name == "nt")]
            if not targets:
                return True  # `trash-empty`, `rm` with a glob the shell expands, `del /s` ...
            if all(risk._safe_target(t, home, tmpdir) for t in targets):
                continue
            return True
    if re.search(r"(?:\$\(|`|<\(|\bxargs\s+|\bexec\s+|-exec\s+|\bthen\s+|\bdo\s+|\beval\s+['\"]?)\s*(?:sudo\s+)?(?:rm|rmdir|shred|unlink)\b", c):
        return True  # a delete hidden inside a substitution, a loop or xargs
    for rx in _CMD_RX:
        m = rx.search(c)
        if m and not (rx.pattern.startswith(r"\bfind\b") and re.search(r"/tmp/|/var/tmp/|\$TMPDIR|~/\.cache/", c)):
            return True
    return False


def is_delete_text(text: str) -> bool:
    """True when the words of a card or summary say it deletes something."""
    return bool(_TEXT_RX.search(text or ""))


def norm_key(text: str) -> str:
    """The identity of one delete inside a task, so the same thing is never asked twice."""
    return re.sub(r"\s+", " ", (text or "").strip().lower())[:240]


def needs_question(summary: str, *, delete: bool | None = None, destructive: bool = False, mode: str = settings.DELETES) -> bool:
    """The one decision: does this confirmation become a card? `delete` is the caller's own knowledge (None: read the
    words of the summary). In "more" mode every card the old code raised is still raised."""
    if mode == settings.MORE:
        return True
    if destructive:
        return True
    if delete is not None:
        return bool(delete)
    return is_delete_text(summary)
