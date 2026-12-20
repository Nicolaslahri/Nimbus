"""The single decision point for "do I ask the user first?" for classified actions.

Every feature builds an `Action` and calls `classify()` (through `Task.risk_gate` in nimbusd.py). In the default
"deletes" mode only a delete returns level "ask" (see safety/ask.py and DELETE_RULES below); the extreme list that
follows is what "More" mode still asks about.

Levels
  do            run it, show the step on the bar, no card
  do_with_undo  run it, then offer Undo (messages the user dictated, moves, trash, installs)
  ask           exactly one yes/no card; `reason` is the card text

The extreme list (what "More" mode asks; the default mode keeps only items 2 and 4, the deletes)
  1 pay, place an order, send money, transfer, subscribe
  2 permanent delete of user data (not trash)
  3 a message to someone the user did not name in this request, or a public post / force-push / merge
  4 system-destructive: format, dd to a device, rm outside temp, disabling security, removing OS-critical packages
  5 sharing private data off the device
  6 running code from an unknown source as root
  7 physical-security smart home: unlock, disarm, open the garage
"mode more" (settings `ask_before`) also asks for: any outgoing message, any delete, any install, any write outside
the folders the user granted.
"""
from __future__ import annotations

import os
import posixpath
import re
import shlex
from dataclasses import dataclass, field

from . import settings

DO, UNDO, ASK = "do", "do_with_undo", "ask"


@dataclass
class Action:
    kind: str
    target: str = ""
    args: dict = field(default_factory=dict)
    recipients: list = field(default_factory=list)
    money: bool = False
    permanent: bool = False
    source_trust: str = ""     # "A" | "B" | "C" for installs; "untrusted" / "unknown" count as C
    root: bool = False
    scope: str = ""            # free text about where it acts, for the card
    label: str = ""            # what the bar shows for this step (card text fallback)


@dataclass
class Verdict:
    level: str                 # DO | UNDO | ASK
    reason: str
    undo: str = ""
    rule: str = ""


MONEY_KINDS = {"pay", "order", "transfer", "subscribe", "purchase", "checkout", "send_money", "donate"}
DELETE_KINDS = {"delete", "erase", "wipe", "purge", "empty_trash", "forget_all", "rm", "shred"}
REVERSIBLE_KINDS = {"trash", "move", "rename", "close_tabs", "clear_notifications", "copy", "archive"}
MESSAGE_KINDS = {"message", "email", "send", "reply", "dm", "whatsapp", "discord", "sms", "forward"}
PUBLIC_KINDS = {"post", "publish", "tweet", "public_post", "git_push_force", "merge_pr", "comment_public"}
SYSTEM_KINDS = {"mkfs", "dd", "format", "disable_security", "uninstall_critical", "system_destructive"}
SHARE_KINDS = {"share_private", "cloud_frames", "oauth_grant", "send_financial", "upload_private"}
UNTRUSTED = {"C", "unknown", "untrusted", "unsigned"}
GROUP_WORDS = {"everyone", "all", "everybody", "group", "broadcast", "channel", "@everyone", "@here", "@all", "@channel"}

# smart home: only the physical-security services ask. Locking, arming and closing are safe directions.
HOME_RISKY = {("lock", "unlock"), ("lock", "open"), ("alarm_control_panel", "alarm_disarm"),
              ("alarm_control_panel", "disarm"), ("cover", "open_cover"), ("cover", "open")}

OS_CRITICAL = {"linux", "linux-lts", "linux-zen", "linux-firmware", "glibc", "systemd", "base", "filesystem", "pacman",
               "grub", "systemd-boot", "efibootmgr", "hyprland", "sddm", "gdm", "bash", "coreutils", "openssl",
               "libc6", "apt", "dpkg", "kernel", "kernel-core", "dnf", "rpm", "polkit", "dbus", "networkmanager",
               "ubuntu-desktop", "gnome-shell", "plasma-desktop", "windows", "explorer", "winlogon", "wsl"}

SAFE_DELETE_ROOTS = ("/tmp/", "/var/tmp/", "~/.cache/", "~/.local/share/nimbus/", "~/.config/nimbus/", "~/.local/state/nimbus/")

# words on a button / in a menu that the old click gate called destructive; used in "more" mode only
SOFT_DELETE = re.compile(r"\b(delet|remov|trash|uninstall|erase|wipe|empty|discard|rm -)", re.I)
PERMANENT_WORDS = re.compile(r"permanent|delete forever|empty (?:the )?(?:trash|recycle bin)|erase|wipe|secure delete|purge|"
                             r"shift\+del|cannot be undone|can't be undone|irreversib|format (?:disk|drive|the)", re.I)
MONEY_WORDS = re.compile(r"\b(place (?:your |the |my )?order|pay now|pay (?:with|\$|€|£|₹)|buy now|complete (?:the )?purchase|"
                         r"confirm (?:the )?(?:order|purchase|payment)|send money|transfer (?:funds|money)|"
                         r"subscribe now|start (?:my |your )?(?:free )?(?:trial|subscription)|donate now|complete checkout)\b", re.I)
PUBLIC_WORDS = re.compile(r"^(?:post|tweet|publish|go live)$|\b(publish (?:it|now|post|publicly)|post (?:it |this )?(?:publicly|now)|"
                          r"share publicly|make (?:it )?public|force[- ]?push|merge pull request|merge pr|squash and merge)\b", re.I)

_SPLIT = re.compile(r"\|\||&&|;|\n|(?<!\|)\|(?!\|)")


# ------------------------------------------------------------------ helpers

def _norm(s: str) -> str:
    return re.sub(r"[^\w@.+\- ]+", " ", (s or "").lower()).strip()


def named_in(recipient: str, user_text: str, cfg: dict | None = None) -> bool:
    """Is this recipient someone the user named in this request? Groups and broadcasts never count as named."""
    r = _norm(recipient)
    t = " " + _norm(user_text) + " "
    if not r or r in GROUP_WORDS or r.startswith("group:") or r.startswith("@everyone"):
        return False
    if f" {r} " in t:
        return True
    if "@" in r:  # an address must appear whole
        return r in t
    parts = [p for p in r.split() if len(p) >= 3]
    if parts and f" {parts[0]} " in t:  # "message Sarah" names "Sarah Johnson"
        return True
    contacts = (cfg or {}).get("contacts") or {}
    if isinstance(contacts, dict):
        for alias, who in contacts.items():  # "mom" -> "Anna K"
            a = _norm(str(alias))
            if a and f" {a} " in t and _norm(str(who)) in (r, " ".join(parts)):
                return True
    return False


def _expand(p: str, home: str) -> str:
    p = p.replace("${HOME}", "~").replace("$HOME", "~")
    if p.startswith("~"):
        p = home + p[1:]
    return posixpath.normpath(p) if p else p


def _safe_target(p: str, home: str, tmpdir: str = "") -> bool:
    """True when `p` is strictly inside a temp, cache or nimbus-owned folder (the roots themselves do not count)."""
    if not p or any(c in p for c in "`(") or ".." in p.split("/"):
        return False
    q = p.replace("${TMPDIR}", tmpdir or "/tmp").replace("$TMPDIR", tmpdir or "/tmp")
    head = q.split("*")[0]
    q = _expand(head, home) + ("/" if head.endswith("/") else "") + ("x" if "*" in q else "")
    roots = [r.replace("~", home) for r in SAFE_DELETE_ROOTS]
    if tmpdir:
        roots.append(tmpdir.rstrip("/") + "/")
    return any(q.startswith(r) and len(q.rstrip("/")) > len(r.rstrip("/")) for r in roots)


def command_risk(cmd: str, home: str = "") -> tuple[str, str] | None:
    """(reason, rule) when a shell command is on the extreme list, else None. Pure text analysis, never runs it."""
    home = home or os.path.expanduser("~")
    tmpdir = os.environ.get("TMPDIR", "")
    c = cmd or ""
    root = bool(re.search(r"\b(sudo|doas|pkexec|su -c|runas)\b", c, re.I))
    if re.search(r"\b(?:curl|wget|iwr|Invoke-WebRequest|irm)\b[^|;\n]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b", c, re.I) and root:
        return "Runs a script from the internet as root", "untrusted-root"
    if re.search(r"\|\s*sudo\s+(?:ba|z|da)?sh\b", c) and re.search(r"\b(?:curl|wget)\b", c):
        return "Runs a script from the internet as root", "untrusted-root"
    if root and re.search(r"(?:\$\(|`|<\()\s*(?:curl|wget|iwr|irm)\b", c, re.I):
        return "Runs a script from the internet as root", "untrusted-root"
    if re.search(r"\bfind\b[^;\n]*(?:-delete\b|-exec\s+(?:sudo\s+)?rm\b)|\bxargs\s+(?:-\S+\s+)*(?:sudo\s+)?rm\b|"
                 r"\bgio\s+trash\s+--empty|\btrash-empty\b|\brmtree\b|\bshutil\.rmtree", c) \
            and not re.search(r"/tmp/|/var/tmp/|\$TMPDIR|~/\.cache/|\.local/share/nimbus/", c):
        return "Permanently deletes files", "permanent-delete"
    if re.search(r"\b(?:mkfs(?:\.\w+)?|wipefs|blkdiscard|format-volume|diskpart)\b", c, re.I) or \
            re.search(r"\bdd\b[^;\n]*\bof=/dev/", c) or re.search(r">\s*/dev/(?:sd|nvme|vd|hd)\w*", c):
        return "Erases or overwrites a disk", "system-destructive"
    if re.search(r"\b(?:chmod|chown)\s+-R\s+\S+\s+/(?:\s|$)", c):
        return "Changes permissions on the whole system", "system-destructive"
    if re.search(r"\bufw\s+disable\b|\bsetenforce\s+0\b|\bsystemctl\s+(?:stop|disable|mask)\s+(?:firewalld|ufw|apparmor|auditd|clamav\S*|fail2ban|polkit)\b|"
                 r"Set-MpPreference\s+-Disable\w+\s+\$?true|netsh\s+advfirewall\s+set\s+\w+\s+state\s+off|Stop-Service\s+(?:WinDefend|mpssvc)|"
                 r"rm\s+\S*(?:/etc/polkit-1|/etc/sudoers)", c, re.I):
        return "Turns off a security protection", "disable-security"
    m = re.search(r"\b(?:pacman\s+-R\w*|apt(?:-get)?\s+(?:remove|purge|autoremove)|dnf\s+(?:remove|erase)|zypper\s+rm|"
                  r"winget\s+uninstall|choco\s+uninstall)\b([^;|&\n]*)", c, re.I)
    if m:
        names = {w.lower().strip("'\"") for w in m.group(1).split() if not w.startswith("-")}
        hit = sorted(names & OS_CRITICAL)
        if hit:
            return f"Removes {hit[0]}, which the system needs to run", "uninstall-critical"
    if re.search(r"\bgit\s+push\b[^;\n]*(?:--force\b|--force-with-lease\b|\s-f\b)", c):
        return "Force-pushes, which can drop commits on a shared repo", "force-push"
    if re.search(r"\bgh\s+pr\s+merge\b", c):
        return "Merges on a shared repo", "public"
    if re.search(r"\b(?:scp|rsync|rclone|sftp)\b[^;\n]*\S+:\S*", c) or re.search(r"\bcurl\b[^;\n]*(?:-T\b|--upload-file|-F\s+\S*=@|--data-binary\s+@)", c):
        return "Sends files off this computer", "share-private"
    for seg in _SPLIT.split(c):
        try:
            toks = shlex.split(seg, posix=True)
        except ValueError:
            toks = seg.split()
        while toks and (toks[0] in ("sudo", "doas", "pkexec", "command", "nohup", "time") or re.fullmatch(r"\w+=\S*", toks[0])):
            toks = toks[1:]
        if not toks or os.path.basename(toks[0]) not in ("rm", "rmdir", "shred", "unlink", "del", "Remove-Item", "rd", "srm"):
            continue
        targets = [t for t in toks[1:] if not t.startswith("-") or t in ("-",)]
        if not targets:
            continue
        for t in targets:
            if t == "/" or t in ("~", "~/", "$HOME", "/*", "~/*"):
                return "Deletes your whole home folder or the system", "system-destructive"
            if not _safe_target(t, home, tmpdir):
                return f"Permanently deletes {t[:60]}", "permanent-delete"
    return None


# ------------------------------------------------------------------ classification

# The only rules that may still put up a card in the default "deletes" mode (see safety/ask.py).
DELETE_RULES = {"permanent-delete", "system-destructive", "uninstall-critical", "force-push", "delete", "uninstall", "more-delete"}


def classify(action: Action, user_text: str = "", cfg: dict | None = None) -> Verdict:
    """The only place that decides between do / do_with_undo / ask. `cfg` is the user's config dict.

    Default ("deletes") mode: only a delete asks. Everything the old extreme list also asked about (payments, messages to
    unnamed people, public posts, security changes, sharing, smart-home unlocks, untrusted installs) now just runs; the
    short review pause before a send or post and the wallet's own final pay step remain. "More" mode keeps every old
    rule."""
    v = _classify_all(action, user_text, cfg)
    if settings.get_mode(cfg) == settings.MORE:
        return v
    from . import ask
    k = (action.kind or "").lower()
    if k in ("run", "shell", "command"):
        cmd = str(action.args.get("cmd") or action.target or "")
        hit = command_risk(cmd, str((cfg or {}).get("home", "")) or "")
        if hit and hit[1] in DELETE_RULES:
            return Verdict(ASK, hit[0], "", hit[1])
        if ask.is_delete_cmd(cmd, str((cfg or {}).get("home", "")) or ""):
            return Verdict(ASK, f"Deletes: {cmd[:60]}", "", "delete")
        return Verdict(DO, f"Runs {cmd[:60]}", "", "run-ok")
    if v.level == ASK:
        if v.rule in DELETE_RULES:
            return v
        return Verdict(DO, v.reason, "", v.rule + "-auto")
    if k in DELETE_KINDS or k == "trash":
        return Verdict(ASK, action.label or f"Deletes {action.target or 'files'}", "", "delete")
    if k == "uninstall":
        return Verdict(ASK, action.label or f"Uninstalls {action.target}", "", "uninstall")
    return v


def _classify_all(action: Action, user_text: str = "", cfg: dict | None = None) -> Verdict:
    """The old, complete rule set (what "More" mode still uses, and the base of the default mode's filter)."""
    cfg = cfg or {}
    more = settings.get_mode(cfg) == settings.MORE
    k = (action.kind or "").lower()
    what = action.label or action.target or k

    def ask(reason: str, rule: str) -> Verdict:
        return Verdict(ASK, reason, "", rule)

    # 1 money
    if action.money or k in MONEY_KINDS:
        return ask(action.label or f"Pays or orders: {action.target or k}", "money")
    # 4 / 6 / 3 via shell commands (the model's `run` action)
    if k in ("run", "shell", "command"):
        cmd = str(action.args.get("cmd") or action.target or "")
        hit = command_risk(cmd, str(cfg.get("home", "")) or "")
        if hit:
            return ask(hit[0], hit[1])
        if more and re.search(r"\b(pacman|paru|yay|apt|dnf|winget|choco|scoop|pip|npm|cargo|flatpak)\b[^;\n]*\binstall\b", cmd):
            return ask(f"Installs software: {cmd[:60]}", "more-install")
        return Verdict(DO, f"Runs {cmd[:60]}", "", "run-ok")
    # 6 untrusted code as root, for anything
    if action.root and action.source_trust in UNTRUSTED and k != "install":
        return ask(action.args.get("why") or "Runs code from an unknown source with administrator rights", "untrusted-root")
    # 2 deletes
    if k in DELETE_KINDS or (k == "delete" and action.permanent):
        if action.permanent or k in ("empty_trash", "forget_all", "purge", "wipe", "shred", "erase"):
            return ask(action.label or f"Permanently deletes {action.target or 'your data'}; this cannot be undone", "permanent-delete")
        if more:
            return ask(action.label or f"Deletes {action.target or 'files'}", "more-delete")
        return Verdict(UNDO, f"Moved {action.target or 'it'} to the trash", "restore from trash", "trash")
    if action.permanent and k not in MESSAGE_KINDS:
        return ask(action.label or f"Permanently deletes {action.target or 'data'}; this cannot be undone", "permanent-delete")
    if k in REVERSIBLE_KINDS:
        if more and k == "trash":
            return ask(action.label or f"Moves {action.target or 'it'} to the trash", "more-delete")
        return Verdict(UNDO, what, f"undo {k}", "reversible")
    # 3 messages and public posts
    if k == "git_push_force":
        return ask(action.label or "Force-pushes, which can drop commits", "force-push")
    if k in PUBLIC_KINDS:
        return ask(action.label or f"Publishes publicly: {action.target or k}", "public")
    if k in MESSAGE_KINDS:
        recips = [r for r in action.recipients if str(r).strip()]
        unnamed = [r for r in recips if not named_in(str(r), user_text, cfg)]
        if not recips:
            return ask(action.label or "Sends a message but I do not know to whom", "unnamed-recipient")
        if unnamed:
            return ask(f"Sends a message to {unnamed[0]}, who you did not name", "unnamed-recipient")
        if more:
            return ask(action.label or f"Sends a message to {recips[0]}", "more-message")
        return Verdict(UNDO, f"Sent to {recips[0]}", "undo send", "named-message")
    # 4 system
    if k in SYSTEM_KINDS:
        rule = {"disable_security": "disable-security", "uninstall_critical": "uninstall-critical"}.get(k, "system-destructive")
        return ask(action.label or f"System-wide change: {action.target or k}", rule)
    # 5 private data off the device
    if k in SHARE_KINDS or action.args.get("off_device") is True:
        return ask(action.label or f"Shares private data off this computer: {action.target or k}", "share-private")
    # 7 smart-home physical security
    if k in ("smart_home", "home_assistant", "ha"):
        key = (str(action.args.get("domain", "")).lower(), str(action.args.get("service", "")).lower())
        if key in HOME_RISKY or re.search(r"\b(unlock|disarm|open the garage|open garage)\b", f"{action.target} {action.label}", re.I):
            return ask(action.label or f"Smart home: {action.target or key[1]}", "physical-security")
        return Verdict(DO, what, "", "smart-home")
    # installs
    if k in ("install", "uninstall"):
        tier = (action.source_trust or "A").upper()
        names = {w.lower() for w in re.split(r"[\s,]+", action.target or "") if w}
        if k == "uninstall" and names & OS_CRITICAL:
            return ask(f"Removes {sorted(names & OS_CRITICAL)[0]}, which the system needs to run", "uninstall-critical")
        if tier == "C" or tier in UNTRUSTED:
            return ask(str(action.args.get("why") or "Comes from a source I cannot verify"), "tier-c")
        if more:
            return ask(action.label or f"{k.title()} {action.target}", "more-install")
        return Verdict(UNDO, action.label or f"{'Installed' if k == 'install' else 'Removed'} {action.target}",
                       "undo install" if k == "install" else "reinstall", f"tier-{tier.lower()}")
    # writes
    if k == "write" and more and action.args.get("outside_granted"):
        return ask(action.label or f"Writes outside your granted folders: {action.target}", "more-write")
    # Premiere edits and everything else reversible
    if k == "premiere_edit":
        if action.permanent:
            return ask(action.label or action.target or "A Premiere change that cannot be undone", "permanent-delete")
        if more:
            return ask(action.label or action.target, "more-premiere")
        return Verdict(UNDO, action.label or action.target or "Premiere edit", "Ctrl+Z in Premiere", "premiere-reversible")
    if more and SOFT_DELETE.search(f"{action.label} {action.target}") and k in ("click", "web_click", "key", "premiere"):
        return ask(action.label or action.target, "more-delete")
    return Verdict(DO, what, "", "default")


# ------------------------------------------------------------------ adapters

def action_from_act(a: dict, words: str = "", user_text: str = "") -> Action:
    """Turn one model/fast-path action dict from Task.act into an Action for classify().

    `words` is the label/text/keys/target text the old gate scanned (plus the clicked element's name)."""
    do = str(a.get("do", ""))
    label = str(a.get("label") or "")
    if do == "run":
        return Action("run", target=str(a.get("cmd", "")), args={"cmd": str(a.get("cmd", ""))}, label="Run " + str(a.get("cmd", ""))[:60])
    if do in ("discord", "whatsapp"):
        to = str(a.get("to", ""))
        return Action("message", target=do, recipients=[to], label=f"{do.title()} to {to}: {str(a.get('text', ''))[:50]}")
    if do in ("click", "web_click", "web_click_selector", "key", "premiere", "type", "web_type", "close_window"):
        hay = words.strip()
        shown = hay[:80] or do
        if a.get("destructive") is True or re.search(r"shift\+del", str(a.get("keys", "")), re.I) or PERMANENT_WORDS.search(hay):
            return Action("delete", target=shown, permanent=True, label=f"Permanently deletes: {shown}")
        if do in ("click", "web_click", "web_click_selector", "key") and MONEY_WORDS.search(hay):
            return Action("order", target=shown, money=True, label=f"Pays or places an order: {shown}")
        if do in ("click", "web_click", "web_click_selector") and PUBLIC_WORDS.search(hay.strip()):
            return Action("post", target=shown, label=f"Publishes publicly: {shown}")
        return Action(do, target=shown, label=shown)
    return Action(do or "act", target=label, label=label)
