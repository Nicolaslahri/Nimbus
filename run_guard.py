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
_LFLAG = r"(?:-[A-Za-z]\s+[^\s-]\S*\s+|-\S+\s+)*"   # winfix-r3:run-gate  option flags, optionally with a separate value
_LEAD = (r"(?:^|[;&|(){}\n`]|\$\()\s*"
         r"(?:(?:(?:ba|z|da|k)?sh|pwsh|powershell(?:\.exe)?|sudo|doas|nohup|time|env|command|exec|call|xargs|(?:cmd(?:\.exe)?|%comspec%|\$env:comspec)['\"]?\s+(?:/[a-z](?::\S+)?\s+)*/[ck]|start-process|saps|start|&|"
         r"eval|busybox|nice|ionice|setsid|stdbuf|timeout\s+\d\S*|[A-Za-z_]\w*=\S*|"
         r"-exec|-execdir|-command|-c|then|do|else)\s+" + _LFLAG + r")*"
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
                r"File\.delete|FileUtils\.rm|rmtree|remove_tree|Path\([^)]*\)\.(?:unlink|rmdir))|"
                r"\bunlink\s*\(?\s*(?:glob|[\"'$@])|"  # winfix-r3:run-gate  perl/ruby/php unlink
                r"['\"](?:rm|rmdir|del|erase|rd|unlink|shred|remove-item)['\"]\s*[,\]]", re.I),  # argv list of a delete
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

_WRAP = re.compile(r"^\s*(?:&\s*)?['\"]?(?:[^'\"\s]*[\\/])?(?:(?:sudo|doas)(?:\.exe)?['\"]?\s+(?:-\S+\s+)*|(?:cmd(?:\.exe)?|%comspec%|\$env:comspec)['\"]?\s+(?:/[a-z](?::\S+)?\s+)*?/[ck]\s+)", re.I)  # winfix-r3:run-gate  winfix-r4:run-gate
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
    s = re.sub(r"^&\s*", "", s)  # winfix-r3:run-gate  call operator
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

_RANK = {"ok": 0, "trash": 1, "extreme": 2}
_B64 = r"[A-Za-z0-9+/]{8,}={0,2}"
_ENC_RE = re.compile(r"(?<=\s)-(?:enc|encodedcommand|ec)\s+(" + _B64 + r")", re.I)


def _decode_enc(s: str) -> str:  # winfix-r3:run-gate
    """Replace `-EncodedCommand <base64>` by `-Command <decoded text>` so the decoded script is classified.
    Undecodable payloads are left alone (the extreme rule then asks)."""
    import base64

    def sub(m):
        try:
            raw = base64.b64decode(m.group(1), validate=True)
            txt = raw.decode("utf-16-le") if len(raw) % 2 == 0 else ""
        except Exception:  # noqa: BLE001
            return m.group(0)
        if not txt or any(ord(c) < 9 or (13 < ord(c) < 32) for c in txt):
            return m.group(0)
        return "-Command " + txt
    return _ENC_RE.sub(sub, s)


def _unquote(t: str) -> str:
    t = t.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        q = t[0]
        t = t[1:-1]
        t = t.replace("''", "'") if q == "'" else t.replace('\\"', '"').replace('`"', '"')
    elif t and t[0] in "'\"" and t.count(t[0]) == 1:
        t = t[1:]
    elif t and t[-1] in "'\"" and t.count(t[-1]) % 2:
        t = t[:-1]
    return t.replace('\\"', '"').strip()


def _split_commas(t: str) -> list[str]:
    t = re.sub(r"^\s*@\(|\)\s*$", "", t.strip())
    out, cur, q = [], "", ""
    for c in t:
        if q:
            cur += c
            q = "" if c == q else q
        elif c in "'\"":
            q = c
            cur += c
        elif c == ",":
            out.append(cur)
            cur = ""
        else:
            cur += c
    out.append(cur)
    return [x.strip() for x in out if x.strip()]


_PATHPFX = r"['\"]?(?:[^'\";&|\n]*[\\/])?"
_START = r"(?:^|[\s;&|(){}`'\"])"
_CMD_RE = re.compile(_START + _PATHPFX + r"(?:cmd(?:\.exe)?|%comspec%|\$env:comspec)['\"]?(?:\s+/[a-z](?::\S+)?(?=\s))*?\s+/[ckr]\b[ \t]*(.*)$", re.I | re.S)  # winfix-r4:run-gate
_SH_RE = re.compile(_START + r"(?:[^\s;&|]*/)?(?:(?:ba|z|da|k|a|c|tc|fi)?sh|su|runuser|busybox\s+sh)\s+(?:-\S+\s+)*?-[A-Za-z]*c[A-Za-z]*\s+(.*)$", re.I | re.S)
_EVAL_RE = re.compile(_START + r"eval\s+(.*)$", re.I | re.S)
_IEX_RE = re.compile(_START + r"(?:invoke-expression|iex)(?:\s+-command)?\s+(.*)$", re.I | re.S)
_PS_RE = re.compile(_START + _PATHPFX + r"(?:powershell|pwsh)(?:\.exe)?['\"]?\s+(.*)$", re.I | re.S)
_SAPS_RE = re.compile(_START + r"(?:start-process|saps|start)\s+(.*)$", re.I | re.S)
_PS_VALFLAGS = {"executionpolicy", "ep", "windowstyle", "w", "version", "inputformat", "if", "outputformat", "of",
                "configurationname", "workingdirectory", "psconsolefile", "custompipename"}
_SAPS_VALFLAGS = {"windowstyle", "verb", "workingdirectory", "credential", "redirectstandardinput",
                  "redirectstandardoutput", "redirectstandarderror", "inputobject"}


def _ps_args(rest: str) -> str | None:
    """Text of the command that follows powershell's own options."""
    toks = list(re.finditer(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|\S+', rest))
    i = 0
    while i < len(toks):
        t = toks[i].group(0)
        if t.startswith("-") and len(t) > 1:
            k = t[1:].lower().split(":")[0]
            if k in ("c", "command") or ("command".startswith(k) and len(k) >= 2 and k not in ("co",)):
                nxt = toks[i + 1].start() if i + 1 < len(toks) else len(rest)
                return rest[nxt:]
            if k in ("file", "f"):
                return None
            i += 2 if k in _PS_VALFLAGS else 1
            continue
        return rest[toks[i].start():]
    return None


def _saps_inner(rest: str) -> str | None:
    """Start-Process <file> [-ArgumentList ...] as one command line."""
    toks = list(re.finditer(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|\S+', rest))
    file_, args, pos = None, "", []
    i = 0
    while i < len(toks):
        t = toks[i].group(0)
        if t.startswith("-") and len(t) > 1 and not t.startswith("-- "):
            k = t[1:].lower().split(":")[0]
            if k in ("filepath", "file", "fi", "f") or ("filepath".startswith(k) and len(k) >= 2):
                if i + 1 < len(toks):
                    file_ = _unquote(toks[i + 1].group(0))
                i += 2
            elif "argumentlist".startswith(k) or k == "args":
                # value runs to the next -Flag (or end of text)
                j = i + 1
                end = len(rest)
                while j < len(toks) and not re.match(r"-[A-Za-z]+$", toks[j].group(0)):
                    j += 1
                if j < len(toks):
                    end = toks[j].start()
                args = rest[toks[i + 1].start():end] if i + 1 < len(toks) else ""
                i = j
            elif k in _SAPS_VALFLAGS or any(x.startswith(k) and len(k) >= 2 for x in _SAPS_VALFLAGS):
                i += 2
            else:
                i += 1
            continue
        pos.append(t)
        i += 1
    if file_ is None and pos:
        file_ = _unquote(pos.pop(0))
    if file_ is None:
        return None
    if not args and pos:
        args = " ".join(pos)
    if "," in args or args.strip().startswith("@("):
        parts = [(f'"{x}"' if re.search(r"\s", x) else x) for x in map(_unquote, _split_commas(args))]
    else:
        parts = [_unquote(args)]
    f = f'"{file_}"' if re.search(r"\s", file_) else file_
    return (f + " " + " ".join(parts)).strip()


_SET_RE = re.compile(r"\bset\s+\"?(\w+)=([^&|\"\n]*)", re.I)


def _cmd_expand(t: str) -> str:  # winfix-r4:run-gate
    """What cmd really runs: carets removed, `set x=del & %x%` / `!x!` expanded."""
    t = t.replace("^", "")
    for _ in range(3):
        vals = {m.group(1).lower(): m.group(2).strip() for m in _SET_RE.finditer(t)}
        if not vals:
            break
        new = re.sub(r"[%!](\w+)[%!]", lambda m: vals.get(m.group(1).lower(), m.group(0)), t)
        if new == t:
            break
        t = new
    return t


def _unwrap(s: str) -> list[tuple[str, bool]]:  # winfix-r3:run-gate
    """Command texts hidden inside shell/cmd/PowerShell wrappers (cmd /c, powershell -Command, Start-Process,
    Invoke-Expression, sh -c, eval ...) as (text, leading); `leading` means the wrapper is the whole command, so the
    inner text is everything that runs. The caller classifies each inner text again."""
    out = []

    def lead(m) -> bool:
        first = m.group(0)[:1]
        return (s[:m.start()] + (first if first in "& \t\n" else "")).strip() in ("", "&")

    for rx in (_CMD_RE, _SH_RE, _EVAL_RE, _IEX_RE):
        for m in rx.finditer(s):
            inner = _unquote(m.group(m.lastindex or 1))
            out.append((inner, lead(m)))
            if rx is _CMD_RE:  # winfix-r4:run-gate  cmd's ^ escape and set-variable tricks hide the real command
                out.append((_cmd_expand(inner), lead(m)))
    for m in _PS_RE.finditer(s):
        r = _ps_args(m.group(1))
        if r:
            out.append((_unquote(r), lead(m)))
    for m in _SAPS_RE.finditer(s):
        r = _saps_inner(m.group(1))
        if r:
            out.append((r, lead(m)))
    return [(x, ld) for x, ld in out if x and x != s]


# ---------------------------------------------------------------- the classifier

def _classify_one(s: str, win: bool, home: str, soft: list | None = None) -> Verdict:
    for pat, why in _EXTREME:
        if pat.search(s):
            # a plain `rm`/`Remove-Item` is handled below (trash); only the pure "extreme" rules end here
            return Verdict(kind="extreme", reason=why)
    if not _DELETERS.search(s):
        return Verdict()
    v = _simple_delete(s, win)
    if v is None:
        if soft is not None:
            soft.append(1)  # winfix-r3:run-gate  generic "cannot parse": a wrapper's inner text may explain it
        return Verdict(kind="extreme", reason="deletes files in a way I cannot send to the Recycle Bin"
                       if win else "deletes files in a way I cannot send to the trash")
    if v.kind != "trash":
        return v
    for p in v.paths:
        if protected(p, win, home):
            return Verdict(kind="extreme", reason=f"deletes a system or top-level folder ({p})", tool=v.tool)
    return v


def classify(cmd: str, win: bool, home: str, _depth: int = 0) -> Verdict:
    s = (cmd or "").strip()
    if not s:
        return Verdict()
    s = _decode_enc(s)  # winfix-r3:run-gate
    soft: list = []
    best = _classify_one(s, win, home, soft)
    if _depth < 6:
        inner = [(classify(t, win, home, _depth + 1), ld) for t, ld in _unwrap(s)]
        if soft:  # the generic extreme came only from not parsing a wrapper: a leading wrapper's inner verdict replaces it
            lead = [v for v, ld in inner if ld]
            if lead:
                best = max(lead, key=lambda v: _RANK[v.kind])
        for v, _ in inner:
            if _RANK[v.kind] > _RANK[best.kind]:
                best = v
    return best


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


def _scratch(targets: list[str], home: str) -> bool:
    """True when every target is inside a temp or cache folder: scratch files are removed without a question."""
    try:
        from safety import risk
        tmp = os.environ.get("TMPDIR", "")
        return all(risk._safe_target(t.replace("\\", "/"), home, tmp) for t in targets)
    except Exception:  # noqa: BLE001
        return False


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
    if not asked and targets and not _scratch(targets, home):
        # The owner's policy: a delete is the one thing Nimbus asks about, even when it goes to the bin (asked once per task).
        names = ", ".join(os.path.basename(t.rstrip("/\\")) or t for t in targets[:4]) + (f" and {len(targets) - 4} more" if len(targets) > 4 else "")
        if not confirm(f"Delete {names}? It goes to {bin_name}, so you can restore it."):
            raise PermissionError("you said no")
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
