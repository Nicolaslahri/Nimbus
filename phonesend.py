"""Send a file from this PC to the user's phone.

Methods (the first one that is set up wins, unless the user named one):

- kdeconnect: KDE Connect (``kdeconnect-cli --share``). Linux, and Windows/macOS when the KDE Connect app is installed.
- phonelink: Windows Phone Link has no way to send a file from outside, so Nimbus opens Phone Link and shows the file
  in Explorer, ready to drag in. Honest fallback, not automatic.
- telegram: the user's own Telegram. With a bot token and chat id in ``phone.json`` it sends to the user's chat with
  their bot; with a Telethon login saved (api_id, api_hash, session) it goes to real "Saved messages".

Secrets live in ``phone.json`` in the Nimbus config folder (chmod 600). Sending always goes through a confirmation
in quick.py first; this module only does the sending.

    phone.json: {"telegram": {"bot_token": "...", "chat_id": "123"},
                 "kdeconnect_device": "Pixel 8"}
"""
from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
import sys
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)
import uuid

import cloudfiles

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
LABELS = {"kdeconnect": "KDE Connect", "phonelink": "Phone Link", "telegram": "Telegram"}
TELEGRAM_BOT_LIMIT = 50 * 1024 * 1024
ALIASES = {"kde connect": "kdeconnect", "kdeconnect": "kdeconnect", "kde": "kdeconnect",
           "phone link": "phonelink", "phonelink": "phonelink", "your phone": "phonelink",
           "telegram": "telegram", "telegram saved messages": "telegram", "saved messages": "telegram"}


class NotSetUp(Exception):
    """No way of sending to a phone is set up; the message says what to install or save."""


def method_of(word: str) -> str | None:
    return ALIASES.get(" ".join((word or "").lower().split()))


def _run(cmd: list[str], timeout: float = 15) -> subprocess.CompletedProcess:
    """Separate so tests can replace it."""
    kw = {"creationflags": 0x08000000} if WIN else {}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, **kw)


def kdeconnect_cli() -> str | None:
    p = shutil.which("kdeconnect-cli")
    if p:
        return p
    if WIN:
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
            if base:
                c = os.path.join(base, "KDE Connect", "bin", "kdeconnect-cli.exe")
                if os.path.exists(c):
                    return c
    if MAC:
        c = "/Applications/KDE Connect.app/Contents/MacOS/kdeconnect-cli"
        if os.path.exists(c):
            return c
    return None


def kde_devices(cli: str) -> list[tuple[str, str]]:
    """Reachable, paired devices as (id, name)."""
    r = _run([cli, "-a", "--id-name-only"])
    out = []
    for line in r.stdout.splitlines():
        did, _, name = line.strip().partition(" ")
        if did and name:
            out.append((did, name.strip()))
    return out


def telegram_creds() -> dict:
    t = cloudfiles.read_json("phone.json").get("telegram")
    return t if isinstance(t, dict) else {}


def telegram_mode() -> str:
    t = telegram_creds()
    if t.get("api_id") and t.get("api_hash") and t.get("session"):
        try:
            import telethon  # noqa: F401
            return "saved"
        except ImportError:
            pass
    if t.get("bot_token") and t.get("chat_id"):
        return "bot"
    return ""


def phonelink_available() -> bool:
    return WIN


def available() -> list[str]:
    out = []
    cli = kdeconnect_cli()
    if cli:
        try:
            if kde_devices(cli):
                out.append("kdeconnect")
        except (OSError, subprocess.SubprocessError):
            pass
    if telegram_mode():
        out.append("telegram")
    if phonelink_available():
        out.append("phonelink")
    return out


def pick(wanted: str | None = None) -> str:
    """The method to use. Raises NotSetUp with a helpful message."""
    have = available()
    if wanted:
        if wanted in have:
            return wanted
        raise NotSetUp(setup_hint(wanted))
    if have:
        return have[0]
    raise NotSetUp("Nothing is set up to reach your phone. Install KDE Connect on both (kdeconnect.kde.org), or save a "
                   "Telegram bot token and chat id in phone.json in the Nimbus config folder.")


def setup_hint(method: str) -> str:
    if method == "kdeconnect":
        return ("KDE Connect isn't ready: install it on this PC and your phone, pair them, and keep the phone "
                "connected to the same network.")
    if method == "telegram":
        return ("Telegram isn't set up: message @BotFather to make a bot, send it any message, then save "
                "{\"telegram\": {\"bot_token\": \"...\", \"chat_id\": \"...\"}} in phone.json in the Nimbus config folder.")
    if method == "phonelink":
        return "Phone Link is only on Windows."
    return "Unknown way to reach your phone."


def check_file(path: str) -> int:
    if not os.path.isfile(path):
        raise RuntimeError(f"{os.path.basename(path) or path} isn't a file I can send")
    return os.path.getsize(path)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" or n >= 100 else f"{n:.1f} {unit}"
        n /= 1024
    return ""


# ================================================================ sending

def send(path: str, method: str) -> str:
    """Send the file. Returns a short sentence on success; raises RuntimeError with the reason otherwise."""
    size = check_file(path)
    if method == "kdeconnect":
        return _send_kde(path)
    if method == "telegram":
        return _send_telegram(path, size)
    if method == "phonelink":
        return _send_phonelink(path)
    raise RuntimeError("unknown way to send")


def _send_kde(path: str) -> str:
    cli = kdeconnect_cli()
    if not cli:
        raise RuntimeError("KDE Connect isn't installed")
    devs = kde_devices(cli)
    if not devs:
        raise RuntimeError("no paired phone is reachable right now; open KDE Connect on it")
    want = str(cloudfiles.read_json("phone.json").get("kdeconnect_device") or "").lower()
    dev = next((d for d in devs if want and want in d[1].lower()), devs[0])
    r = _run([cli, "-d", dev[0], "--share", path], timeout=30)
    if r.returncode != 0:
        raise RuntimeError("KDE Connect couldn't send it: " + (r.stderr.strip() or r.stdout.strip() or "unknown error")[:120])
    return f"Sent to {dev[1]} with KDE Connect"


def _send_phonelink(path: str) -> str:
    if not WIN:
        raise RuntimeError("Phone Link is only on Windows")
    try:
        os.startfile("ms-phonelink:")  # noqa: S606
    except (OSError, AttributeError):
        pass
    subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"], stdin=subprocess.DEVNULL,
                     creationflags=0x08000000)
    return "Phone Link can't take a file from outside, so I opened it and showed the file: drag it onto your phone"


def multipart(fields: dict, filefield: str, path: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    name = os.path.basename(path)
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    safe = name.replace('"', "_").replace("\r", "_").replace("\n", "_")
    with open(path, "rb") as f:
        body = f.read()
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{filefield}"; filename="{safe}"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n".encode() + body + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _post(url: str, body: bytes, ctype: str, timeout: float = 120) -> dict:
    """Separate so tests can replace it."""
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype, "User-Agent": "Nimbus desktop assistant"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        return json.loads(r.read().decode("utf-8") or "{}")


def _send_telegram(path: str, size: int) -> str:
    t = telegram_creds()
    mode = telegram_mode()
    if mode == "saved":
        return _send_telethon(path, t)
    if mode != "bot":
        raise RuntimeError(setup_hint("telegram"))
    if size > TELEGRAM_BOT_LIMIT:
        raise RuntimeError(f"too big for Telegram's bot limit ({human_size(size)}, the limit is 50 MB)")
    body, ctype = multipart({"chat_id": str(t["chat_id"])}, "document", path)
    try:
        r = _post(f"https://api.telegram.org/bot{t['bot_token']}/sendDocument", body, ctype)
    except Exception as e:  # noqa: BLE001  never put the URL (it holds the token) in the message
        raise RuntimeError("Telegram didn't accept it" + (f" (HTTP {e.code})" if hasattr(e, "code") else "")) from None
    if not r.get("ok"):
        raise RuntimeError("Telegram said no: " + str(r.get("description", ""))[:100])
    return "Sent to your Telegram"


def _send_telethon(path: str, t: dict) -> str:
    import asyncio
    from telethon import TelegramClient  # type: ignore

    async def go():
        async with TelegramClient(os.path.expanduser(t["session"]), int(t["api_id"]), t["api_hash"]) as c:
            await c.send_file("me", path)
    try:
        asyncio.run(go())
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("Telegram login failed: " + type(e).__name__) from None
    return "Saved to your Telegram Saved Messages"
