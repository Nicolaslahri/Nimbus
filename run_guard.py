"""Safety gate for the LLM's raw shell ("run") action, on Windows (PowerShell) and Linux (bash).

Every command is classified before it runs:
  ok       nothing risky: run it as written
  trash    a plain file delete: move the files to the Recycle Bin / trash instead (recoverable, no question asked)
  extreme  permanent or system-wide damage, or something that cannot be sent to the trash: ask first

The classifier is pure (no filesystem, no OS calls) so it can be tested for either OS. It is not an allow-list:
normal commands (ls, git status, Get-Process, Format-Table ...) are "ok" and run untouched.
"""
from __future__ import annotations

import glob
import ntpath
import os
import posixpath
import re
import shlex
from dataclasses import dataclass, field


@dataclass
class Verdict:
    kind: str = "ok"                     # ok | trash | extreme
    reason: str = ""
    paths: list = field(default_factory=list)
    recurse: bool = False
    force: bool = False
    tool: str = ""


# ---------------------------------------------------------------- patterns

# the start of a command: beginning of text, after ; & | ( ) { } newline ` quote, or after a wrapper such as sudo / cmd /c
_LEAD = (r"(?:^|[;&|(){}\n`]|\$\()\s*"
         r"(?:(?:(?:ba|z|da|k)?sh|pwsh|powershell(?:\.exe)?|sudo|doas|nohup|time|env|command|exec|call|xargs|cmd(?:\.exe)?\s+/[ck]|start-process|start|&|"
         r"-exec|-execdir|-command|-c|then|do|else)\s+(?:-\S+\s+)*)*"
         r"['\"]?(?:[\w.~:\\/-]*[\\/])?")
_END = r"(?=$|[\s;&|(){}\"'`])"


def _cmd(names: str, tail: str = "") -> re.Pattern:
    return re.compile(_LEAD + r"(?:" + names + r")(?:\.exe|\.com|\.cmd)?" + _END + tail, re.I | re.M)


_DELETERS = _cmd(r"rm|rmdir|unlink|del|erase|rd|ri|remove-item|shred")

# (pattern, why). Anything here asks first, never just runs.
_EXTREME = [
    (_cmd(r"clear-recyclebin"), "empties the Recycle Bin for good"),
    (_cmd(r"format-volume|clear-disk|remove-partition|initialize-disk|diskpart|mkfs(?:\.\w+)?|wipefs|fdisk|parted|sfdisk"),
     "changes or erases a disk"),
    (_cmd(r"format", r"\s+[a-z]:"), "formats a drive"),
    (_cmd(r"cipher", r"\s+/w"), "wipes free disk space"),
    (_cmd(r"shred"), "overwrites files so they cannot be recovered"),
    (_cmd(r"dd", r"[^;&|\n]*\bof=\s*/dev/"), "writes straight to a disk"),
    (_cmd(r"vssadmin|wbadmin|bcdedit", r"[^;&|\n]*\bdelete\b"), "deletes backups or boot entries"),
    (_cmd(r"reg(?:\.exe)?", r"\s+delete\b"), "deletes registry keys"),
    (_cmd(r"remove-itemproperty|remove-item", r"[^;&|\n]*\b(?:hk(?:lm|cu|cr|u|cc)|registry)\s*:"),
     "deletes registry keys"),
    (_cmd(r"robocopy", r"[^;&|\n]*\s/(?:mir|purge)\b"), "mirrors a folder and deletes what is missing"),
    (_cmd(r"find", r"[^;&|\n]*\s-delete\b"), "find -delete removes files for good"),
    (_cmd(r"find", r"[^;&|\n]*\s-exec(?:dir)?\s+(?:rm|shred|unlink)\b"), "find -exec rm removes files for good"),
    (_cmd(r"git", r"\s+(?:clean\b|reset\s+--hard\b|push\b[^;&|\n]*(?:--force\b|\s-f\b))"),
     "throws away uncommitted work or rewrites remote history"),
    (_cmd(r"stop-computer|restart-computer|shutdown|reboot|poweroff|halt|init\s+[06]"), "shuts down or restarts the PC"),
    (_cmd(r"systemctl", r"\s+(?:poweroff|reboot|halt|suspend|mask|disable)\b"), "changes system power or services"),
    (_cmd(r"set-mppreference", r"[^;&|\n]*-disable"), "turns off Windows Defender protection"),
    (_cmd(r"netsh", r"[^;&|\n]*advfirewall[^;&|\n]*state\s+off"), "turns off the firewall"),
    (_cmd(r"set-executionpolicy"), "changes the PowerShell execution policy"),
    (_cmd(r"new-localuser|add-localgroupmember|net\s+user[^;&|\n]*\s/add|useradd|usermod|passwd|chpasswd"),
     "changes user accounts"),
    (_cmd(r"uninstall-\w+|winget\s+uninstall|choco\s+uninstall|scoop\s+uninstall|apt(?:-get)?\s+(?:remove|purge|autoremove)"
          r"|pacman\s+-R\w*|dnf\s+(?:remove|erase)|zypper\s+(?:rm|remove)|flatpak\s+uninstall|pip3?\s+uninstall"),
     "uninstalls software"),
    (_cmd(r"chmod|chown", r"[^;&|\n]*\s-R\b[^;&|\n]*\s/(?:\s|$)"), "changes permissions on the whole system"),
    (_cmd(r"invoke-expression|iex"), "runs text as code (Invoke-Expression), which I cannot inspect"),
    (re.compile(r"(?<=\s)-(?:enc|encodedcommand|ec)\b", re.I), "runs an encoded command, which I cannot inspect"),
    (re.compile(r"\b(?:curl|wget|irm|iwr|invoke-webrequest|invoke-restmethod|downloadstring)\b[^\n]*"
                r"(?:\|\s*(?:sudo\s+)?(?:sh|bash|zsh|iex|invoke-expression|python3?|powershell|pwsh)\b)", re.I),
     "downloads and runs code"),
    (re.compile(r"\[\s*(?:system\.)?io\.(?:file|directory)\s*\]\s*::\s*delete|"
                r"\.(?:delete|deletesync)\s*\(\s*(?:\$true)?\s*\)|"
                r"\b(?:os\.(?:remove|unlink|rmdir|removedirs)|shutil\.rmtree|rmSync|unlinkSync|fs\.rm|fs\.unlink|"
                r"File\.delete|FileUtils\.rm)", re.I),
     "deletes files from a script, outside the Recycle Bin"),
]

# ---------------------------------------------------------------- protected paths

_WIN_SYSTEM = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
               "boot", "recovery", "efi", "msocache", "perflogs", "documents and settings", "config.msi"}
_POSIX_SYSTEM = {"usr", "etc", "bin", "sbin", "lib", "lib32", "lib64", "libx32", "boot", "dev", "proc", "sys", "efi",
                 "snap", "run"}


def _has_wild(p: str) -> bool:
    return any(c in p for c in "*?[")


def _norm(p: str, win: bool, home: str) -> str:
    mod = ntpath if win else posixpath
    if p.startswith("~") and (len(p) == 1 or p[1] in "/\\"):
        p = home + p[1:]
    if win and p.startswith("\\\\?\\"):
        p = p[4:]
    if not (ntpath.isabs(p) if win else posixpath.isabs(p)):
        p = mod.join(home, p)
    p = mod.normpath(p)
    return p.lower() if win else p


def protected(path: str, win: bool, home: str) -> bool:
    """True for roots, system folders, mount points, and the user's own profile folder: never trash these without asking."""
    raw = path
    if _has_wild(raw):  # judge the fixed folder in front of the first wildcard; a wildcard there hides what is hit
        cut = re.search(r"[*?\[]", raw).start()
        fixed = raw[:cut]
        sep = max(fixed.rfind("/"), fixed.rfind("\\") if win else -1)
        raw = fixed[:sep + 1] or "."
        wild, fixed = True, fixed[:sep + 1]
    else:
        wild, fixed = False, ""
    p = _norm(raw, win, home)
    h = _norm(home, win, home)
    if p == h:
        # `rm *.log` in the home folder is fine; only a bare `*` there wipes everything
        return not wild or bool(re.fullmatch(r"\*+(?:\.\*)?(?:[/\\]\*+)?", path[len(fixed):]))
    if win:
        drive, rest = ntpath.splitdrive(p)
        parts = [x for x in rest.replace("/", "\\").split("\\") if x]
        if not parts:
            return True  # drive root or share root
        if parts[0] in _WIN_SYSTEM:
            return True
        if parts[0] == "users" and len(parts) <= 2:
            return True
        return False
    parts = [x for x in p.split("/") if x]
    if not parts:
        return True
    top = parts[0]
    if top == "run" and len(parts) > 1 and parts[1] == "media":
        return len(parts) <= 3 and not wild or len(parts) < 3
    if top in _POSIX_SYSTEM:
        return True
    if top == "var":
        return not (len(parts) > 1 and parts[1] == "tmp")
    if top in ("opt", "srv", "root"):
        return len(parts) <= 1
    if top == "home":
        return len(parts) <= 2
    if top in ("mnt", "media"):
        return len(parts) <= 2
    return False


# ---------------------------------------------------------------- parsing a simple delete

_WRAP = re.compile(r"^\s*(?:(?:sudo|doas)\s+(?:-\S+\s+)*|cmd(?:\.exe)?\s+/[ck]\s+)", re.I)
_DEL_NAMES = {"rm", "rmdir", "unlink", "del", "erase", "rd", "ri", "remove-item"}
_COMPLEX = re.compile(r"[;&|<>`\n]|\$\(|\$[A-Za-z_{]|%[A-Za-z_]+%")
_WIN_FLAGVAL = {"include", "exclude", "filter", "credential", "stream", "destination"}


def _tokens(s: str, win: bool) -> list[str] | None:
    if win:
        out = []
        for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'|(\S+)', s):
            if m.group(3) is not None:
                out.append(m.group(3))
            else:
                out.append("\0" + (m.group(1) if m.group(1) is not None else m.group(2)))  # \0 marks a quoted token
        return out
    try:
        return shlex.split(s, posix=True)
    except ValueError:
        return None


def _simple_delete(cmd: str, win: bool) -> Verdict | None:
    """Parse `rm -rf a b`, `Remove-Item -Recurse -Force C:\\x`, `del /q f`, ... into a trash verdict, or None."""
    s = cmd.strip()
    while True:
        m = _WRAP.match(s)
        if not m:
            break
        s = s[m.end():]
    s = re.sub(r"-confirm:\s*(?:\$false|\$true|0|1)", "", s, flags=re.I)
    s = re.sub(r"\s+-(?:erroraction|ea)\s+\w+", lambda m: " -ea", s, flags=re.I)
    if _COMPLEX.search(s):
        return None
    toks = _tokens(s, win)
    if not toks:
        return None
    first = toks[0].lstrip("\0")
    name = re.split(r"[\\/]", first)[-1].lower()
    name = re.sub(r"\.(exe|cmd|com)$", "", name)
    if name not in _DEL_NAMES:
        return None
    v = Verdict(kind="trash", tool=name)
    only_paths = False
    i = 1
    while i < len(toks):
        t = toks[i]
        quoted = t.startswith("\0")
        t = t.lstrip("\0")
        i += 1
        if not only_paths and not quoted and t == "--" and not win:
            only_paths = True
            continue
        if not only_paths and not quoted and len(t) > 1 and t[0] == "-":
            low = t[1:].lower()
            if not win:
                if low == "-no-preserve-root":
                    return None
                if low in ("-recursive", "-dir"):
                    v.recurse = low == "-recursive" or v.recurse
                elif low == "-force":
                    v.force = True
                elif not low.startswith("-"):
                    v.recurse = v.recurse or "r" in t[1:]
                    v.force = v.force or "f" in t[1:]
                continue
            key = low.split(":")[0]
            if key == "whatif":
                return Verdict(kind="ok")
            if key in ("path", "literalpath", "lp", "pa", "l"):
                if i >= len(toks):
                    return None
                nxt = toks[i]
                i += 1
                v.paths += _split_ps(nxt.lstrip("\0"), nxt.startswith("\0"))
                continue
            if key in ("ea", "erroraction"):
                v.force = True
                continue
            if key in _WIN_FLAGVAL or any(k.startswith(key) and len(key) >= 2 for k in _WIN_FLAGVAL):
                return None
            if key and "recurse".startswith(key):
                v.recurse = True
            elif key and "force".startswith(key):
                v.force = True
            elif re.fullmatch(r"[rRfvIid]+", t[1:]):
                v.recurse = v.recurse or "r" in t[1:].lower()
                v.force = v.force or "f" in t[1:]
            elif "verbose".startswith(key) or "confirm".startswith(key):
                pass
            else:
                return None
            continue
        if win and not quoted and re.fullmatch(r"/[a-zA-Z](?::\S*)?", t):  # cmd style: /s /q /f
            v.recurse = v.recurse or t[1].lower() == "s"
            v.force = v.force or t[1].lower() in "fq"
            continue
        v.paths += _split_ps(t, quoted) if win else [t]
    if not v.paths:
        return None
    for p in v.paths:
        if re.match(r"^[A-Za-z][A-Za-z0-9_.-]+:", p) and not (win and re.match(r"^[A-Za-z]:", p)):
            return Verdict(kind="extreme", reason="deletes something that is not a file on disk", tool=name)
    return v


def _split_ps(t: str, quoted: bool) -> list[str]:
    return [t] if quoted or "," not in t else [x for x in t.split(",") if x]


# ---------------------------------------------------------------- the classifier

def classify(cmd: str, win: bool, home: str) -> Verdict:
    s = (cmd or "").strip()
    if not s:
        return Verdict()
    for pat, why in _EXTREME:
        if pat.search(s):
            # a plain `rm`/`Remove-Item` is handled below (trash); only the pure "extreme" rules end here
            return Verdict(kind="extreme", reason=why)
    if not _DELETERS.search(s):
        return Verdict()
    v = _simple_delete(s, win)
    if v is None:
        return Verdict(kind="extreme", reason="deletes files in a way I cannot send to the Recycle Bin"
                       if win else "deletes files in a way I cannot send to the trash")
    if v.kind != "trash":
        return v
    for p in v.paths:
        if protected(p, win, home):
            return Verdict(kind="extreme", reason=f"deletes a system or top-level folder ({p})", tool=v.tool)
    return v


# ---------------------------------------------------------------- acting on it

def _expand(p: str, home: str, win: bool) -> list[str]:
    if p.startswith("~") and (len(p) == 1 or p[1] in "/\\"):
        p = home + p[1:]
    if not os.path.isabs(p):
        p = os.path.join(home, p)
    return sorted(glob.glob(p)) if _has_wild(p) else [p]


def _permanent(path: str) -> None:
    import shutil
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def gate(cmd: str, win: bool, home: str, confirm, asked: bool = False, trash=None) -> str | None:
    """Run the safety gate for one shell command.

    Returns a result string when the command was handled here (files sent to the trash), None when the caller should
    run the command as written (it is fine, or the user approved it). Raises PermissionError if the user said no.
    `confirm(summary)` asks the user and returns True/False; `asked` means they were already asked for this action.
    """
    if trash is None:
        import win_files
        trash = win_files.trash
    v = classify(cmd, win, home)
    bin_name = "the Recycle Bin" if win else "the trash"
    if v.kind == "ok":
        return None
    if v.kind == "extreme":
        if asked or confirm(f"Run this? It {v.reason}: {cmd.strip()[:200]}"):
            return None
        raise PermissionError("you said no")
    # trash: expand wildcards and relative paths ourselves, then move each one
    targets: list[str] = []
    for p in v.paths:
        targets += _expand(p, home, win)
    moved, failed, missing = [], [], []
    for t in targets:
        if not os.path.lexists(t):
            missing.append(t)
            continue
        isdir = os.path.isdir(t) and not os.path.islink(t)
        if isdir and v.tool in ("del", "erase"):
            return f"FAILED (exit 1): {t} is a folder"
        if isdir and not v.recurse:
            if v.tool == "rm" or v.tool == "unlink":
                return f"FAILED (exit 1): {t} is a folder (use -r to remove it with its contents)"
            if os.listdir(t):
                return f"FAILED (exit 1): {t}: the folder is not empty (use -Recurse / /s to remove it with its contents)"
        try:
            trash(t)
            moved.append(t)
        except Exception as e:  # noqa: BLE001  (no bin on that drive, too long, locked ...)
            failed.append((t, str(e)))
    out = []
    if moved:
        out.append(f"moved to {bin_name} (you can restore it): " + ", ".join(moved))
    if failed:
        names = ", ".join(t for t, _ in failed)
        why = failed[0][1]
        if not asked and not confirm(f"{why}. Delete {names} permanently? This cannot be undone."):
            raise PermissionError("you said no")
        for t, _ in failed:
            _permanent(t)
        out.append("permanently deleted (approved): " + names)
    if missing and not v.force:
        return "FAILED (exit 1): no such file: " + ", ".join(missing) + (("; " + "; ".join(out)) if out else "")
    return "exit 0: " + ("; ".join(out) or "nothing to delete")
