"""Windows helpers shared by the winget, scoop, choco, msi and store backends.

Pure functions only: nothing here touches the machine. Backends hand the argv lists to
ctx.run(); the runner's Windows Ctx calls wrap_elevated() when a backend passes elevate=True.
Nimbus never reads, stores or types a password: UAC shows its own secure-desktop prompt.
"""
from __future__ import annotations

import json
import re

# winget exit codes (unsigned 32-bit values, reported signed by some shells).
WINGET_ALREADY_INSTALLED = 0x8A150061      # APPINSTALLER_CLI_ERROR_PACKAGE_ALREADY_INSTALLED
WINGET_NO_UPGRADE = 0x8A15002B             # no applicable upgrade: it is already current
WINGET_NO_MATCH = 0x8A150014               # no package found matching the input criteria
WINGET_REBOOT_REQUIRED = 0x8A150109        # install ok, restart pending
MSI_REBOOT_CODES = (3010, 1641)            # msiexec: success, reboot needed / initiated

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_SPINNER_LINE = re.compile(r"^\s*[-\\|/]?\s*$")


def u32(rc: int) -> int:
    """Normalise a signed or unsigned exit code to its unsigned 32-bit form."""
    return rc & 0xFFFFFFFF


def clean_output(text: str) -> str:
    """Drop ANSI escapes, carriage-return progress redraws, spinner glyphs and block bars."""
    text = _ANSI.sub("", text or "")
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        # A progress redraw is "frame1\rframe2": keep only the last frame.
        line = raw.split("\r")[-1].rstrip()
        if _SPINNER_LINE.match(line):
            if line.strip() == "":
                lines.append("")
            continue
        if re.match(r"^\s*[█▒░]+", line):
            continue
        if re.match(r"^\s*[\d.]+\s*[KMG]?B\s*/\s*[\d.]+\s*[KMG]?B\s*$", line):
            continue
        lines.append(line)
    return "\n".join(lines)


def tail(text: str, n: int = 12) -> str:
    lines = [l for l in clean_output(text).split("\n") if l.strip()]
    return "\n".join(lines[-n:])


# --- PowerShell building -----------------------------------------------------------------

def ps_quote(value: str) -> str:
    """Single-quote a value for PowerShell (quotes doubled; nothing is interpolated). PowerShell also treats the
    curly single quotes U+2018 U+2019 U+201A U+201B as quote characters, so those are doubled too."""
    return "'" + re.sub("['\u2018\u2019\u201a\u201b]", lambda m: m.group(0) * 2, str(value)) + "'"


def powershell(script: str) -> list[str]:
    return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-Command", script]


def ps_call(argv: list[str]) -> list[str]:
    """Run argv through PowerShell so .ps1/.cmd shims (scoop) resolve. Args are quoted."""
    head, *rest = argv
    return powershell("& " + ps_quote(head) + "".join(" " + ps_quote(a) for a in rest))


def wrap_elevated(argv: list[str]) -> list[str]:
    """argv that runs `argv` as administrator through UAC and exits with its exit code.

    Start-Process -Verb RunAs cannot capture the child's output; the caller gets the exit code.
    """
    exe, *args = argv
    parts = ["$p = Start-Process -FilePath " + ps_quote(exe)]
    if args:
        parts.append(" -ArgumentList " + ps_quote(join_cmdline(args)))
    parts.append(" -Verb RunAs -Wait -PassThru; exit $p.ExitCode")
    return powershell("".join(parts))


def join_cmdline(args: list[str]) -> str:
    """Join args into one Windows command line, quoting those that need it."""
    out = []
    for a in args:
        a = str(a)
        if a == "" or re.search(r'[\s"]', a):
            a = '"' + a.replace('"', '\\"') + '"'
        out.append(a)
    return " ".join(out)


def split_cmdline(cmd: str) -> list[str]:
    """Split a Windows command line (uninstall strings) into argv. Quote aware, no escapes."""
    out, cur, quoted, have = [], [], False, False
    for ch in (cmd or "").strip():
        if ch == '"':
            quoted = not quoted
            have = True
        elif ch.isspace() and not quoted:
            if have or cur:
                out.append("".join(cur))
                cur, have = [], False
        else:
            cur.append(ch)
    if have or cur:
        out.append("".join(cur))
    return out


# --- output parsing ----------------------------------------------------------------------

def parse_json_tail(text: str):
    """The last JSON object or array printed in PowerShell output, or None."""
    text = clean_output(text)
    for i in range(len(text) - 1, -1, -1):
        if text[i] in "[{" and (i == 0 or text[i - 1] == "\n"):
            try:
                return json.loads(text[i:])
            except ValueError:
                continue
    try:
        return json.loads(text)
    except ValueError:
        return None


def parse_table(text: str) -> list[dict[str, str]]:
    """Parse winget/scoop style fixed-width tables into rows keyed by lower-cased header.

    The header is followed by a dashes line. Column starts come from the header, which
    survives names containing single spaces. Rows shorter than a column get "".
    """
    lines = clean_output(text).split("\n")
    for i, line in enumerate(lines[:-1]):
        nxt = lines[i + 1].strip()
        if nxt and set(nxt) <= {"-", " "} and len(nxt) >= 3 and line.strip():
            header, body = line, lines[i + 2:]
            break
    else:
        return []
    cols = [(m.group(0), m.start()) for m in re.finditer(r"\S+", header)]
    if not cols:
        return []
    rows = []
    for row in body:
        if not row.strip():
            if rows:
                break
            continue
        rec = {}
        for j, (name, start) in enumerate(cols):
            end = cols[j + 1][1] if j + 1 < len(cols) else len(row)
            rec[name.lower()] = row[start:end].strip() if start < len(row) else ""
        rows.append(rec)
    return rows


def match_score(query: str, name: str, ident: str = "") -> float:
    """0..1 relevance of a result to the query. Exact id/name beats prefix beats substring."""
    q = re.sub(r"[^a-z0-9]+", "", query.lower())
    if not q:
        return 0.0
    best = 0.0
    for cand in (name, ident, ident.split(".")[-1] if ident else ""):
        c = re.sub(r"[^a-z0-9]+", "", (cand or "").lower())
        if not c:
            continue
        if c == q:
            best = max(best, 1.0)
        elif c.startswith(q):
            best = max(best, 0.8)
        elif q in c:
            best = max(best, 0.6)
        elif c in q:
            best = max(best, 0.4)
    # Multi-word queries: share of words found in the name.
    words = [w for w in re.split(r"\W+", query.lower()) if w]
    if len(words) > 1:
        hay = (name + " " + ident).lower()
        best = max(best, 0.5 * sum(w in hay for w in words) / len(words))
    return best


def winget_ok(rc: int) -> bool:
    """winget exit status that means the package is present afterwards."""
    return u32(rc) in (0, WINGET_ALREADY_INSTALLED, WINGET_NO_UPGRADE, WINGET_REBOOT_REQUIRED)


# --- installed-program registry (for msi/exe undo and verify) ---------------------------

UNINSTALL_ENTRIES_PS = (
    "$p='HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
    "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
    "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*';"
    "$r=@(Get-ItemProperty $p -ErrorAction SilentlyContinue | Where-Object {$_.DisplayName} | "
    "Select-Object @{n='key';e={$_.PSChildName}},DisplayName,DisplayVersion,Publisher,"
    "UninstallString,QuietUninstallString);"
    "ConvertTo-Json -InputObject $r -Compress"
)


def parse_uninstall_entries(text: str) -> list[dict]:
    data = parse_json_tail(text)
    if isinstance(data, dict):
        data = [data]
    return [d for d in (data or []) if isinstance(d, dict) and d.get("DisplayName")]


_GUID = re.compile(r"\{[0-9A-Fa-f-]{36}\}")


def uninstall_argv(entry: dict, exe_silent: list[str] | None = None) -> list[str] | None:
    """Silent uninstall command for a registry entry, or None when there is nothing usable."""
    quiet = (entry.get("QuietUninstallString") or "").strip()
    if quiet:
        return split_cmdline(quiet)
    cmd = (entry.get("UninstallString") or "").strip()
    if not cmd:
        return None
    if "msiexec" in cmd.lower():
        g = _GUID.search(cmd)
        return ["msiexec", "/x", g.group(0), "/qn", "/norestart"] if g else None
    argv = split_cmdline(cmd)
    return argv + list(exe_silent or ["/S"]) if argv else None


def name_matches(display: str, wanted: str) -> bool:
    a = re.sub(r"[^a-z0-9]+", "", display.lower())
    b = re.sub(r"[^a-z0-9]+", "", wanted.lower())
    return bool(b) and (b in a or a in b)
