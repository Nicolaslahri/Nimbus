"""'Test my setup': one pass over everything Nimbus needs, each result with a plain reason and, when there is one, a
one-click fix the bar can run. Pure checks, nothing is changed here and nothing is sent to a model.

nimbusd passes in what it already knows (`ctx`) so this module imports nothing from it:
  win, claude (path or None), claude_signed_in, servers [{url,name,key}], local_servers [(name,url)], keys (api_keys()),
  bridge_up, browser_exe, model, models [[id,icon,name]], probe(url, key, timeout) -> [model ids], config_path.

A check is {id, title, status, detail, fix}. status: ok | warn | fail | off (not needed, shown dimmed).
fix is None or {"label": ..., "do": signin|rescan|extension|settings|premiere, ...}, which the bar maps to a command.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error

# What the bar shows first, so the first red line is the one to fix first.
ORDER = {"fail": 0, "warn": 1, "ok": 2, "off": 3}

DIAGNOSE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:nimbus[, ]+)?(?:please\s+)?(?:(?:can you|could you)\s+)?"
    r"(?:test|check|diagnose|verify|run (?:a )?(?:check|diagnostic|test) on)\s+(?:my |the |your )?"
    r"(?:nimbus\s+)?(?:set ?up|install(?:ation)?|health|config(?:uration)?|everything|connection)s?"
    r"(?:\s+(?:please|now))?\s*[.!?]*$|"
    r"^(?:nimbus[, ]+)?(?:run (?:the )?)?(?:self[- ]?test|diagnostics?|health ?check|setup (?:test|check))\s*[.!?]*$|"
    r"^(?:nimbus[, ]+)?is (?:everything|nimbus|my setup) (?:(?:set ?up|working|ok(?:ay)?|ready)\s*)?(?:(?:right|correctly|properly)\s*)?[?.!]*$|"
    r"^(?:nimbus[, ]+)?why (?:isn't|is not|doesn't|does not|won't) nimbus (?:working|work|answering|answer|responding|respond)\s*[?.!]*$",
    re.I)


def wants_diagnose(text: str) -> bool:
    """Does what was typed or said ask for the setup test?"""
    return bool(DIAGNOSE.match(text.strip()))


def friendly_error(e: BaseException | str, url: str = "") -> str:
    """A network failure in words a person can act on (no stack traces, no 'errno 111')."""
    s = str(e)
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return "The server wants an API key. Add it after the address, like  192.168.0.62:8090 sk-..."
        if e.code == 404:
            return "The server answered, but not like an OpenAI-style API. Check the address and port."
        return f"The server answered with an error ({e.code})."
    low = s.lower()
    if "refused" in low or "errno 111" in low or "10061" in low:
        return "Nothing is listening there. Start the server, and check the port number."
    if "timed out" in low or "timeout" in low:
        return "The server did not answer in time. Is it on, and is this the right address?"
    if "name or service not known" in low or "getaddrinfo" in low or "11001" in low or "nodename" in low:
        return "That address could not be found. Check the spelling, or use the IP address."
    if "no route" in low or "unreachable" in low or "network is" in low or "10065" in low:
        return "This computer cannot reach that address. Is it on the same network (or VPN)?"
    if "ssl" in low or "certificate" in low:
        return "The secure connection failed. Try  http://  instead of  https://  for a server on your own network."
    if "json" in low or "expecting value" in low:
        return "Something answered, but it is not a model server. Check the port."
    return (s[:100] or "No answer") + (f" ({url})" if url and len(s) < 4 else "")


def _chk(id_: str, title: str, status: str, detail: str, fix: dict | None = None) -> dict:
    return {"id": id_, "title": title, "status": status, "detail": detail, "fix": fix}


def _venv_dirs(win: bool) -> list[str]:
    la = os.environ.get("LOCALAPPDATA", "")
    return [d for d in (os.environ.get("NIMBUS_VENV", ""),
                        os.path.join(la, "nimbus", "venv") if win and la else "",
                        os.path.expanduser("~/.local/share/nimbus/venv"),
                        os.path.expanduser("~/AI/caller/.venv")) if d and os.path.isdir(d)]


def speech_model_installed(win: bool = False) -> str | None:
    """The venv holding faster-whisper (voice/listen.py's own search order), or None."""
    for v in _venv_dirs(win):
        pat = os.path.join(v, "Lib", "site-packages", "faster_whisper") if win else os.path.join(v, "lib", "*", "site-packages", "faster_whisper")
        if glob.glob(pat):
            return v
    return None


def _run(*a: str, timeout: float = 3) -> tuple[int, str]:
    try:
        r = subprocess.run(a, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
        return r.returncode, (r.stdout or "").strip()
    except Exception:  # noqa: BLE001
        return 1, ""


def mic_present(win: bool) -> bool | None:
    """True/False when it can tell, None when it cannot (no tool to ask)."""
    if win:
        return None  # the bar's own voice process reports it; Windows has no cheap query
    if shutil.which("pactl"):
        rc, out = _run("pactl", "list", "short", "sources")
        if rc == 0:
            return any(".monitor" not in ln.split("\t")[1] for ln in out.splitlines() if "\t" in ln)
    if shutil.which("arecord"):
        rc, out = _run("arecord", "-l")
        return rc == 0 and "card" in out
    return None


def _probe_all(ctx: dict, targets: list[tuple[str, str, str, float]]) -> list[tuple[str, str, object, float, str]]:
    """Ask every server at once: [(name, url, models | None, seconds, error)]. Slow servers do not add up."""
    res: list = [None] * len(targets)

    def one(i: int, name: str, url: str, key: str, to: float) -> None:
        t0 = time.time()
        try:
            res[i] = (name, url, ctx["probe"](url, key, to), time.time() - t0, "")
        except Exception as e:  # noqa: BLE001
            res[i] = (name, url, None, time.time() - t0, friendly_error(e, url))
    ts = [threading.Thread(target=one, args=(i, *t), daemon=True) for i, t in enumerate(targets)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(8)
    return [r or ("?", "", None, 8.0, "No answer in time") for r in res]


def run_checks(ctx: dict) -> list[dict]:
    win = bool(ctx.get("win"))
    out: list[dict] = []
    claude, signed = ctx.get("claude"), bool(ctx.get("claude_signed_in"))
    servers = ctx.get("servers") or []
    keys = [k for k in ctx.get("keys") or [] if k.get("has")]

    # ---- brains: the Claude CLI, local servers that are running, the user's own servers, API keys
    probes = _probe_all(ctx, [(n, u, "", 0.8) for n, u in ctx.get("local_servers") or []]
                        + [(s.get("name") or re.sub(r"^https?://", "", s["url"]).split("/")[0], s["url"], s.get("key", ""), 4.0)
                           for s in servers])
    n_local = len(ctx.get("local_servers") or [])
    working = bool(claude and signed) or bool(keys)
    brains: list[dict] = []
    if claude and signed:
        brains.append(_chk("claude", "Claude", "ok", "Installed and signed in."))
    elif claude:
        brains.append(_chk("claude", "Claude", "warn", "Installed, but not signed in yet.", {"label": "Sign in", "do": "signin"}))
    else:
        brains.append(_chk("claude", "Claude", "off", "Not installed. Optional if you use a model server or an API key.",
                           {"label": "Get Claude", "do": "signin"}))
    for i, (name, url, models, secs, err) in enumerate(probes):
        local = i < n_local
        if models is not None:
            working = working or bool(models)
            n = len(models)
            brains.append(_chk("srv:" + url, name, "ok" if n else "warn",
                               f"Answered in {secs * 1000:.0f} ms with {n} model{'s' if n != 1 else ''}."
                               if n else "Running, but it has no model loaded.",
                               None if n else {"label": "Open models", "do": "settings"}))
        elif not local:  # a server the user added that does not answer is a problem; a local one not running is not
            brains.append(_chk("srv:" + url, name, "fail", err, {"label": "Fix address", "do": "settings"}))
    for k in keys:
        brains.append(_chk("key:" + k["id"], k["name"], "ok", "API key saved" + (f" ({k['hint']})." if k.get("hint") else ".")))
    if not working:
        out.append(_chk("brain", "A brain to think with", "fail",
                        "No model to talk to yet. Sign in with Claude, add a server, or paste an API key.",
                        {"label": "Sign in" if claude else "Get Claude", "do": "signin"}))
    else:
        out.append(_chk("brain", "A brain to think with", "ok", "At least one model is ready."))
    out += brains

    models = ctx.get("models") or []
    cur = ctx.get("model")
    if models and cur and not any(m[0] == cur for m in models):
        out.append(_chk("model", "Chosen model", "warn", "The model you picked is no longer in the list. Pick another.",
                        {"label": "Pick a model", "do": "settings"}))
    elif cur:
        name = next((m[2] for m in models if m[0] == cur), cur)
        out.append(_chk("model", "Chosen model", "ok", f"{name}."))

    # ---- voice
    venv = speech_model_installed(win)
    mic = mic_present(win)
    if not venv:
        out.append(_chk("speech", "Speech model", "warn",
                        "The speech model is not installed, so voice is off. Typing works. Re-run the installer to add it."))
    else:
        out.append(_chk("speech", "Speech model", "ok", "Installed."))
    if mic is False:
        out.append(_chk("mic", "Microphone", "warn", "No microphone found. Plug one in, or check the sound settings."))
    elif mic:
        out.append(_chk("mic", "Microphone", "ok", "Found."))

    # ---- browser
    if ctx.get("bridge_up"):
        out.append(_chk("browser", "Browser extension", "ok", "Connected."))
    elif ctx.get("browser_exe"):
        out.append(_chk("browser", "Browser extension", "warn",
                        f"{os.path.basename(ctx['browser_exe'])} is installed; the extension is not connected. Nimbus can add it for you.",
                        {"label": "Set up for me", "do": "extension"}))
    else:
        out.append(_chk("browser", "Browser extension", "off", "No Chrome, Edge or Chromium found. Web tasks are limited without one."))

    # ---- desktop control (Linux: Nimbus clicks and types through ydotool)
    if not win:
        for tool, why in (("grim", "screenshots"), ("hyprctl", "window control"), ("qs", "the bar")):
            if not shutil.which(tool):
                out.append(_chk("tool:" + tool, tool, "warn" if tool != "hyprctl" else "off",
                                f"Not installed ({why}). Install the '{tool}' package."))
        if shutil.which("ydotool"):
            running = _run("pgrep", "-x", "ydotoold")[0] == 0
            writable = os.access("/dev/uinput", os.W_OK)
            if not running:
                out.append(_chk("ydotool", "Mouse and keyboard", "fail",
                                "ydotoold is not running, so clicking and typing will not work. Run:  systemctl --user enable --now ydotool"))
            elif not writable:
                out.append(_chk("ydotool", "Mouse and keyboard", "fail",
                                "No permission for /dev/uinput. Add yourself to the 'input' group, then log in again."))
            else:
                out.append(_chk("ydotool", "Mouse and keyboard", "ok", "ydotoold is running."))
        else:
            out.append(_chk("ydotool", "Mouse and keyboard", "fail", "ydotool is not installed, so clicking and typing will not work."))

    # ---- config file
    path = ctx.get("config_path")
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                json.load(f)
            mode_ok = win or (os.stat(path).st_mode & 0o077) == 0
            out.append(_chk("config", "Settings file", "ok" if mode_ok else "warn",
                            "Readable." if mode_ok else "Readable by other users on this computer. Run:  chmod 600 " + path))
        except (OSError, ValueError):
            out.append(_chk("config", "Settings file", "fail",
                            f"{path} is damaged. Nimbus keeps a copy next to it ending in .bak; restore that."))

    out.sort(key=lambda c: ORDER.get(c["status"], 9))  # stable: keeps the order within a status
    return out


def summary(checks: list[dict]) -> dict:
    n = {s: sum(1 for c in checks if c["status"] == s) for s in ("ok", "warn", "fail", "off")}
    if n["fail"]:
        head = f"{n['fail']} thing{'s' if n['fail'] != 1 else ''} to fix"
    elif n["warn"]:
        head = f"Works, {n['warn']} thing{'s' if n['warn'] != 1 else ''} to look at"
    else:
        head = "Everything works"
    return {"head": head, **n}
