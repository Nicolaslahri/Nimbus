"""Your phone, from Nimbus: notifications, find my phone, clipboard to phone, texts, battery.

Backends (small adapters; the first one that can do a job does it):

* KDE Connect (Linux, Windows, macOS): needs the ``kdeconnect-cli`` tool that ships with KDE Connect and the
  KDE Connect app on the phone. Everything works. Notifications and battery are read over D-Bus (``busctl`` or
  ``gdbus``), so those two are Linux-only.
* GSConnect (GNOME on Linux): ring, share text and the device list through its D-Bus actions. Best effort, not
  tested on real hardware.
* Phone Link (Windows): has no public API. Mirrored notifications are read from the Windows notification
  database, and a text is handed over by copying it and opening Phone Link. No ring, no battery, no auto send.

Sending a text never happens in one step: ``draft_sms`` only stores a draft and shows it; ``send_draft`` runs when
the user says yes ("send it"). Drafts live in memory only and expire after five minutes. Settings live in
``phone.json`` in the Nimbus config folder (owner-only on Linux and macOS, the user profile on Windows).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

import memory

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

DRAFT_TTL = 300
PHONE_LINK_APP = r"shell:AppsFolder\Microsoft.YourPhone_8wekyb3d8bbwe!App"
# Android apps whose notifications count as "texts"
SMS_APPS = re.compile(r"messages|messaging|\bsms\b|\bmms\b|text", re.I)

SETUP = {
    "linux": "Install KDE Connect (or GSConnect on GNOME) on this PC and the KDE Connect app on your phone, then pair them.",
    "win": "Install KDE Connect from the Microsoft Store and pair your phone, or sign in to Phone Link.",
    "mac": "Install KDE Connect for macOS and the KDE Connect app on your phone, then pair them.",
}


class PhoneError(RuntimeError):
    """Something the user can act on; the message says what."""


def setup_hint() -> str:
    return SETUP["win" if WIN else "mac" if MAC else "linux"]


UNLINKED = "Your phone isn't linked. Pair it in Settings > Phone."

# Nimbus's own phone link (the phone/ package). The daemon sets own_online to a callable returning the ids of the phones
# connected right now; without it only "paired" is known.
own_online = None


def own_devices() -> list[dict]:
    """Phones paired with Nimbus's own link (devices.json, public keys only). Empty when none or unreadable."""
    try:
        from phone import devices as _devs
        return _devs.DeviceRegistry().list()
    except Exception:  # noqa: BLE001
        return []


def own_connected(devs: list[dict]) -> list[dict]:
    try:
        live = set(own_online() or ()) if own_online else set()
    except Exception:  # noqa: BLE001
        live = set()
    return [d for d in devs if d["id"] in live]


def no_phone_hint() -> str:
    """What to tell the user when no KDE Connect style backend exists: the own link is preferred."""
    devs = own_devices()
    if devs:
        return (f"{devs[0]['name']} is linked to Nimbus, but Nimbus's own phone link can't do that yet. "
                + setup_hint())
    return UNLINKED


# ================================================================ settings and process helpers

def cfg_path() -> str:
    return os.path.join(CONFIG_DIR, "phone.json")


def load_cfg() -> dict:
    try:
        with open(cfg_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cfg(d: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    path = cfg_path()
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def set_cfg(**kw) -> dict:
    d = load_cfg()
    d.update(kw)
    save_cfg(d)
    return d


def run(cmd: list[str], timeout: float = 8) -> tuple[int, str]:
    """(exit code, stdout). Never raises; (127, "") when the tool is missing. Tests replace this."""
    try:
        flags = subprocess.CREATE_NO_WINDOW if WIN else 0
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=flags, encoding="utf-8")
        return p.returncode, p.stdout.strip()
    except FileNotFoundError:
        return 127, ""
    except Exception:  # noqa: BLE001
        return 1, ""


def _which(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


# ================================================================ KDE Connect

def kdeconnect_cli() -> str | None:
    p = _which("kdeconnect-cli", "kdeconnect-cli.exe")
    if p:
        return p
    cands = []
    if WIN:
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
            if base:
                cands.append(os.path.join(base, "KDE Connect", "bin", "kdeconnect-cli.exe"))
    elif MAC:
        cands += ["/Applications/KDE Connect.app/Contents/MacOS/kdeconnect-cli",
                  "/Applications/kdeconnect-cli.app/Contents/MacOS/kdeconnect-cli"]
    return next((c for c in cands if os.path.isfile(c)), None)


def _flatten(x):
    if isinstance(x, (list, tuple)):
        for i in x:
            yield from _flatten(i)
    else:
        yield x


class KdeConnect:
    name = "KDE Connect"
    caps = {"devices", "ring", "clipboard", "sms_send", "battery", "notifications"}

    def __init__(self, cli: str) -> None:
        self.cli = cli
        if not _which("busctl", "gdbus"):  # battery and notifications are D-Bus only: Windows and macOS have none
            self.caps = self.caps - {"battery", "notifications"}

    # -- devices
    def devices(self) -> list[dict]:
        rc, out = run([self.cli, "--list-devices"])
        found = []
        for line in out.splitlines():
            m = re.match(r"^-\s*(.+?):\s*(\S+)\s*\((.*)\)\s*$", line.strip())
            if m:
                state = m.group(3).lower()
                found.append({"name": m.group(1), "id": m.group(2), "paired": "paired" in state and "not paired" not in state,
                              "reachable": "reachable" in state and "unreachable" not in state})
        return found

    def _d(self, dev: dict) -> list[str]:
        return ["-d", dev["id"]]

    # -- jobs
    def ring(self, dev: dict) -> None:
        rc, out = run([self.cli, "--ring", *self._d(dev)])
        if rc:
            raise PhoneError("The ring did not go through; is KDE Connect running on the phone?")

    def share_text(self, dev: dict, text: str) -> None:
        rc, out = run([self.cli, "--share-text", text, *self._d(dev)])
        if rc:
            raise PhoneError("Could not send the text to your phone")

    def send_sms(self, dev: dict, number: str, text: str) -> None:
        rc, out = run([self.cli, "--send-sms", text, "--destination", number, *self._d(dev)], timeout=15)
        if rc:
            raise PhoneError("The text did not go through; check the phone has the SMS permission for KDE Connect")

    # -- D-Bus (Linux)
    def _prop(self, path: str, iface: str, prop: str):
        if _which("busctl"):
            rc, out = run(["busctl", "--user", "--json=short", "get-property", "org.kde.kdeconnect", path, iface, prop])
            if rc == 0 and out:
                try:
                    return json.loads(out)["data"]
                except (ValueError, KeyError, TypeError):
                    pass
        if _which("gdbus"):
            rc, out = run(["gdbus", "call", "--session", "--dest", "org.kde.kdeconnect", "--object-path", path,
                           "--method", "org.freedesktop.DBus.Properties.Get", iface, prop])
            m = re.search(r"<(.*)>", out)
            if rc == 0 and m:
                v = m.group(1).strip().strip("'\"")
                return True if v == "true" else False if v == "false" else int(v) if re.fullmatch(r"-?\d+", v) else v
        return None

    def battery(self, dev: dict) -> dict | None:
        path = f"/modules/kdeconnect/devices/{dev['id']}/battery"
        iface = "org.kde.kdeconnect.device.battery"
        pct = self._prop(path, iface, "charge")
        if not isinstance(pct, int) or isinstance(pct, bool) or pct < 0:
            return None
        return {"pct": pct, "charging": bool(self._prop(path, iface, "isCharging"))}

    def notifications(self, dev: dict) -> list[dict]:
        base = f"/modules/kdeconnect/devices/{dev['id']}/notifications"
        iface = "org.kde.kdeconnect.device.notifications"
        paths: list[str] = []
        if _which("busctl"):
            rc, out = run(["busctl", "--user", "--json=short", "call", "org.kde.kdeconnect", base, iface, "activeNotifications"])
            if rc == 0 and out:
                try:
                    paths = [p for p in _flatten(json.loads(out).get("data")) if isinstance(p, str) and p.startswith("/")]
                except (ValueError, AttributeError):
                    paths = []
        elif _which("gdbus"):
            rc, out = run(["gdbus", "call", "--session", "--dest", "org.kde.kdeconnect", "--object-path", base,
                           "--method", iface + ".activeNotifications"])
            paths = re.findall(r"'(/[^']+)'", out)
        items = []
        for p in paths:
            ni = iface + ".notification"
            d = {k: self._prop(p, ni, k) for k in ("appName", "title", "text", "ticker", "dismissable", "silent")}
            if d["silent"] is True or d["dismissable"] is False:  # ongoing and silent ones are noise
                continue
            title, text = str(d["title"] or ""), str(d["text"] or "")
            if not title and not text and d["ticker"]:
                title = str(d["ticker"])
            if title or text:
                items.append({"id": p.rsplit("/", 1)[-1], "app": str(d["appName"] or "Phone"), "title": title, "text": text})
        return items


# ================================================================ GSConnect (GNOME)

def gv_str(s: str) -> str:
    """A GVariant text-format string literal: quotes, backslashes and newlines escaped so clipboard text cannot break out."""
    s = s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r")
    return "'" + s + "'"


GS_DEST, GS_PATH = "org.gnome.Shell.Extensions.GSConnect", "/org/gnome/Shell/Extensions/GSConnect"


class GSConnect:
    name = "GSConnect"
    caps = {"devices", "ring", "clipboard"}

    def devices(self) -> list[dict]:
        rc, out = run(["gdbus", "call", "--session", "--dest", GS_DEST, "--object-path", GS_PATH,
                       "--method", "org.freedesktop.DBus.ObjectManager.GetManagedObjects"])
        found = []
        for blk in re.split(r"objectpath '", out)[1:] if "objectpath '" in out else re.split(r"\{'/", out)[1:]:
            i, n = re.search(r"'Id': <'([^']+)'>", blk), re.search(r"'Name': <'([^']+)'>", blk)
            if i and n:
                conn = re.search(r"'Connected': <(true|false)>", blk)
                paired = re.search(r"'Paired': <(true|false)>", blk)
                found.append({"name": n.group(1), "id": i.group(1),
                              "paired": not paired or paired.group(1) == "true",
                              "reachable": not conn or conn.group(1) == "true"})
        return found

    def _action(self, dev: dict, name: str, *params: str) -> None:
        arg = "[" + ", ".join(f"<{gv_str(p)}>" for p in params) + "]"
        rc, out = run(["gdbus", "call", "--session", "--dest", GS_DEST, "--object-path", f"{GS_PATH}/Device/{dev['id']}",
                       "--method", "org.gtk.Actions.Activate", name, arg, "{}"])
        if rc:
            raise PhoneError("GSConnect did not accept that")

    def ring(self, dev: dict) -> None:
        self._action(dev, "ring")

    def share_text(self, dev: dict, text: str) -> None:
        self._action(dev, "shareText", text)


# ================================================================ Phone Link (Windows)

def wpn_db_path() -> str:
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"),
                        "Microsoft", "Windows", "Notifications", "wpndatabase.db")


def parse_toast(payload) -> tuple[str, str]:
    """(title, text) from a Windows toast XML payload; empty strings when it is not a toast."""
    if isinstance(payload, bytes):
        try:
            payload = payload.decode("utf-8-sig", "ignore")
        except Exception:  # noqa: BLE001
            return "", ""
    try:
        root = ET.fromstring(str(payload).strip("\x00 \r\n"))
    except ET.ParseError:
        return "", ""
    texts = [(t.text or "").strip() for t in root.iter("text") if (t.text or "").strip()]
    return (texts[0] if texts else ""), "\n".join(texts[1:])


def phone_link_notifications(db: str | None = None, limit: int = 30) -> list[dict]:
    """Recent notifications that Phone Link mirrored from the phone, read from a copy of the (locked) database."""
    db = db or wpn_db_path()
    if not os.path.isfile(db):
        return []
    tmp = tempfile.mkdtemp(prefix="nimbus-wpn-")
    try:
        for ext in ("", "-wal", "-shm"):
            if os.path.isfile(db + ext):
                shutil.copy2(db + ext, os.path.join(tmp, "w.db" + ext))
        con = sqlite3.connect(os.path.join(tmp, "w.db"))
        try:
            rows = con.execute(
                "SELECT n.Id, n.Payload, n.ArrivalTime, h.PrimaryId FROM Notification n "
                "JOIN NotificationHandler h ON n.HandlerId = h.RecordId "
                "WHERE h.PrimaryId LIKE '%YourPhone%' AND n.Type = 'toast' ORDER BY n.ArrivalTime DESC LIMIT ?",
                (limit,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out = []
    for nid, payload, arrived, _ in rows:
        title, text = parse_toast(payload)
        if title or text:
            out.append({"id": str(nid), "app": "Phone Link", "title": title, "text": text})
    return out


class PhoneLink:
    name = "Phone Link"
    caps = {"notifications", "clipboard", "sms_draft"}

    def devices(self) -> list[dict]:
        return [{"name": "your phone", "id": "phonelink", "paired": True, "reachable": True}] if self.installed() else []

    @staticmethod
    def installed() -> bool:
        return WIN and os.path.isfile(wpn_db_path())

    def notifications(self, dev: dict) -> list[dict]:
        return phone_link_notifications()

    def open_app(self) -> None:
        subprocess.Popen(["explorer.exe", PHONE_LINK_APP])


# ================================================================ choosing

def backends() -> list:
    out: list = []
    cli = kdeconnect_cli()
    if cli:
        out.append(KdeConnect(cli))
    if not WIN and not MAC and _which("gdbus"):
        rc, names = run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus",
                         "--method", "org.freedesktop.DBus.NameHasOwner", GS_DEST])
        if rc == 0 and "true" in names:
            out.append(GSConnect())
    if WIN and PhoneLink.installed():
        out.append(PhoneLink())
    return out


def pick(cap: str, bks: list | None = None):
    bks = backends() if bks is None else bks
    if not bks:
        raise PhoneError(no_phone_hint())
    for b in bks:
        if cap in b.caps:
            return b
    names = " and ".join(b.name for b in bks)
    raise PhoneError(f"{names} cannot do that. " + {
        "ring": "Find my phone needs KDE Connect.", "battery": "Phone battery needs KDE Connect on Linux.",
        "notifications": "Reading phone notifications needs KDE Connect on Linux or Phone Link on Windows.",
        "sms_send": "Sending texts from the PC needs KDE Connect."}.get(cap, setup_hint()))


def device_for(b, wanted: str = "") -> dict:
    devs = [d for d in b.devices() if d["paired"]]
    wanted = (wanted or load_cfg().get("device") or "").lower()
    if wanted:
        hit = [d for d in devs if wanted in (d["id"].lower(), d["name"].lower())]
        devs = hit or devs
    live = [d for d in devs if d["reachable"]]
    if live:
        return live[0]
    if devs:
        raise PhoneError(f"{devs[0]['name']} is not reachable. Is it on the same Wi-Fi with KDE Connect open?")
    raise PhoneError("No paired phone found. Pair it in KDE Connect, or link it to Nimbus in Settings > Phone.")


# ================================================================ jobs

def find_phone() -> dict:
    b = pick("ring")
    dev = device_for(b)
    b.ring(dev)
    return {"say": f"Ringing {dev['name']}", "card": {"type": "info", "icon": "phonelink_ring", "title": f"Ringing {dev['name']}",
                                                       "text": "Press a button on the phone to stop it"}}


def status_card() -> dict:
    """"Is my phone connected": Nimbus's own link first, then KDE Connect / GSConnect / Phone Link."""
    own = own_devices()
    if own:
        live = own_connected(own)
        if live:
            say = f"Yes, {live[0]['name']} is connected."
        else:
            say = f"{own[0]['name']} is paired but not connected right now. Open Nimbus on the phone."
        return {"say": say, "card": {"type": "info", "icon": "smartphone", "title": "Phone", "text": say}}
    bks = backends()
    if not bks:
        raise PhoneError(UNLINKED)
    devs = [d for b in bks for d in b.devices() if d["paired"]]
    if not devs:
        raise PhoneError(UNLINKED)
    live = [d for d in devs if d["reachable"]]
    say = f"Yes, {live[0]['name']} is connected." if live else f"{devs[0]['name']} is paired but not reachable. Is it on the same Wi-Fi?"
    return {"say": say, "card": {"type": "info", "icon": "smartphone", "title": "Phone", "text": say}}


def battery_card() -> dict:
    b = pick("battery")
    dev = device_for(b)
    info = b.battery(dev)
    if not info:
        raise PhoneError("Could not read the phone's battery. Is the Battery plugin on in KDE Connect?")
    pct, ch = info["pct"], info["charging"]
    say = f"{dev['name']} is at {pct} percent" + (" and charging" if ch else "")
    return {"say": say, "card": {"type": "system", "title": "Phone", "rows": [
        {"label": dev["name"][:18], "icon": "battery_charging_full" if ch else "smartphone", "pct": pct,
         "text": "Charging" if ch else "", "battery": True}]}}


def send_clipboard(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise PhoneError("The clipboard is empty")
    b = pick("clipboard")
    if isinstance(b, PhoneLink):  # Phone Link syncs the clipboard itself when cross-device copy is on
        raise PhoneError("Phone Link shares the clipboard on its own. Turn on Cross-device copy and paste in its settings, "
                         "or install KDE Connect to send it on request.")
    dev = device_for(b)
    b.share_text(dev, text)
    return {"say": f"Sent to {dev['name']}", "card": {"type": "info", "icon": "content_paste_go", "title": f"Sent to {dev['name']}",
                                                       "text": text[:120] + ("…" if len(text) > 120 else ""),
                                                       "kind": "phone_sent", "device": dev["name"]}}


def _notifs() -> list[dict]:
    bks = backends()
    out: list[dict] = []
    done = False
    for b in bks:
        if "notifications" in b.caps:
            try:
                out += b.notifications(device_for(b))
                done = True
            except PhoneError:
                continue
    if not bks:
        raise PhoneError(setup_hint())
    if not done and not out:
        if not any("notifications" in b.caps for b in bks):
            pick("notifications", bks)  # raises: says what is needed
        raise PhoneError("No phone is reachable right now")
    return out


def recent_texts(n: int = 4) -> dict:
    """Texts are read from the messaging app's notifications mirrored to the PC."""
    items = [x for x in _notifs() if SMS_APPS.search(x["app"])][:n]
    if not items:
        return {"say": "No new texts on your phone", "card": {"type": "info", "icon": "sms", "title": "No new texts",
                                                              "text": "Texts show up here from the phone's notifications"}}
    rows = [f"{x['title']}: {x['text']}".strip(": ") for x in items]
    say = "; ".join(rows[:3])
    return {"say": say, "card": {"type": "notes", "title": f"{len(items)} text{'s' if len(items) != 1 else ''}", "items": rows}}


def recent_notifications(n: int = 5) -> dict:
    items = _notifs()[:n]
    if not items:
        return {"say": "Nothing new on your phone", "card": {"type": "info", "icon": "smartphone", "title": "Phone is quiet",
                                                             "text": "No notifications"}}
    rows = [f"{x['app']}: {x['title']}" + (f" - {x['text']}" if x["text"] else "") for x in items]
    return {"say": f"{len(items)} notification{'s' if len(items) != 1 else ''} on your phone",
            "card": {"type": "notes", "title": "Phone notifications", "items": rows}}


# ================================================================ texts: draft first, send on yes

DRAFT: dict | None = None
_lock = threading.Lock()


def clean_number(s: str) -> str | None:
    d = re.sub(r"[\s().-]", "", s)
    return d if re.fullmatch(r"\+?\d{5,15}", d) else None


def resolve_number(to: str) -> str:
    n = clean_number(to)
    if n:
        return n
    first = to.split()[0].lower() if to.split() else ""
    for f in memory.facts():
        if first and re.search(r"\b" + re.escape(first) + r"\b", f.lower()):
            m = re.search(r"\+?\d[\d\s().-]{5,}\d", f)
            if m and clean_number(m.group(0)):
                return clean_number(m.group(0)) or ""
    raise PhoneError(f"I do not have a number for {to}. Tell me: \"{to.split()[0].title() if first else 'Name'}'s phone number is ...\"")


def draft_sms(to: str, text: str) -> dict:
    """Store a draft. Nothing is sent. A fresh draft replaces an older one."""
    global DRAFT
    text = text.strip()
    if not text:
        raise PhoneError("What should the text say?")
    number = resolve_number(to)
    pick("sms_send")  # fail now, not after the user said yes, when nothing here can send
    with _lock:
        DRAFT = {"to": to.strip(), "number": number, "text": text, "at": time.time()}
    return {"say": f"Text to {to.strip()}: {text}. Say send it to send, or cancel.",
            "card": {"type": "info", "icon": "sms", "title": f"Text to {to.strip()}",
                     "text": text[:140] + " · say “send it” to send"}}


def has_draft() -> bool:
    with _lock:
        return bool(DRAFT) and time.time() - DRAFT["at"] < DRAFT_TTL


def cancel_draft() -> dict:
    global DRAFT
    with _lock:
        had, DRAFT = DRAFT, None
    return {"say": "Draft discarded" if had else "No draft to discard"}


def send_draft() -> dict:
    """Only called when the user said yes to the draft shown to them."""
    global DRAFT
    with _lock:
        d = DRAFT
        DRAFT = None
    if not d or time.time() - d["at"] >= DRAFT_TTL:
        return {"say": "No text is waiting to be sent"}
    b = pick("sms_send")
    dev = device_for(b)
    b.send_sms(dev, d["number"], d["text"])
    return {"say": f"Sent to {d['to']}", "card": {"type": "info", "icon": "mark_email_read", "title": f"Sent to {d['to']}",
                                                   "text": d["text"][:140]}}


def hand_over_draft(to: str, text: str) -> dict:
    """Phone Link cannot send from outside: copy the text, open Phone Link, the user pastes and sends."""
    from_clip = None
    try:
        import winsys
        winsys.clipboard_set(text)
        from_clip = True
        PhoneLink().open_app()
    except Exception:  # noqa: BLE001
        pass
    return {"say": "Text copied. Paste it in Phone Link and press send." if from_clip else "Could not open Phone Link"}


# ================================================================ mirroring notifications into Nimbus

class Monitor:
    """Polls the phone's notifications and hands each new one to ``emit``. Off until the user turns it on."""

    def __init__(self, emit) -> None:
        self.emit = emit
        self.seen: set[str] = set()
        self.primed = False
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.thread:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="phone-monitor")
            self.thread.start()

    def _loop(self) -> None:
        while True:
            wait = 60
            try:
                if load_cfg().get("mirror"):
                    self.poll()
                    wait = 6
                else:
                    self.primed = False
            except Exception:  # noqa: BLE001
                wait = 30
            time.sleep(wait)

    def poll(self) -> list[dict]:
        """One round: returns the notifications announced (all but the first round, which only records what is there)."""
        block = {a.lower() for a in load_cfg().get("block_apps", [])}
        now: dict[str, dict] = {}
        for b in backends():
            if "notifications" not in b.caps:
                continue
            try:
                dev = device_for(b)
                for x in b.notifications(dev):
                    now[f"{b.name}:{dev['id']}:{x['id']}:{x['title']}:{x['text']}"] = x
            except PhoneError:
                continue
        fresh = [x for k, x in now.items() if k not in self.seen]
        self.seen = set(now) | (self.seen if len(self.seen) < 500 else set())
        if not self.primed:
            self.primed = True
            return []
        shown = [x for x in fresh if x["app"].lower() not in block]
        for x in shown:
            self.emit("card", {"type": "info", "icon": "sms" if SMS_APPS.search(x["app"]) else "smartphone",
                               "title": (x["title"] or x["app"])[:60], "text": f"{x['app']} · {x['text']}"[:160]})
        return shown


MONITOR: Monitor | None = None


def start_monitor(emit) -> None:
    global MONITOR
    if MONITOR is None:
        MONITOR = Monitor(emit)
        MONITOR.start()


def set_mirror(on: bool) -> dict:
    set_cfg(mirror=on)
    return {"say": "Phone notifications will show here" if on else "Phone notifications are off",
            "card": {"type": "info", "icon": "smartphone", "title": "Phone notifications " + ("on" if on else "off"),
                     "text": "New ones from your phone pop up in Nimbus" if on else "Nimbus will not mirror them"}}


# ================================================================ the words

_PH = r"(?:my |the )?(?:phone|mobile|cell(?: ?phone)?|android|iphone)"
_PATTERNS: list[tuple[re.Pattern, callable]] = []


def _p(pattern: str):
    def deco(fn):
        _PATTERNS.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@_p(rf"^(?:find|ring|locate|call|buzz) {_PH}$|^where(?:'s| is) {_PH}$|^make {_PH} ring$|^i (?:lost|can'?t find) {_PH}$")
def _find(m):
    return {"do": "phone_find"}


@_p(rf"^(?:(?:what(?:'s| is)|whats) )?(?:the )?{_PH}(?:'s)? battery(?: level| percentage| left| life| charge)?(?: is)?(?: at| now| right now)?$"
    rf"|^how much (?:battery|charge) (?:does|is) {_PH} (?:have|left|got)(?: left)?$"
    rf"|^how much battery is left on {_PH}$|^battery (?:on|of) {_PH}$|^how (?:charged|full) is {_PH}(?: battery)?$"
    rf"|^is {_PH}(?: battery)? (?:charging|charged|low|dying|dead|full|plugged in)$|^is {_PH} (?:battery )?(?:low|running low) on (?:battery|charge)$"
    rf"|^(?:can you |could you )?(?:check|tell me|show me|what(?:'s| is)) (?:the )?(?:battery (?:on|of) {_PH}|{_PH}(?:'s)? battery)(?: level)?$")
def _battery(m):
    return {"do": "phone_battery"}


_LINKED = r"(?:connected|linked|paired|online|reachable|on|hooked up|synced|syncing|working|there)"
_TAIL = (r"(?: (?:right now|now|currently|at the moment))?"
         r"(?: (?:to|with) (?:nimbus|the pc|my pc|the computer|my computer|this pc|the laptop|my laptop|kde ?connect|the wi-?fi|wi-?fi|the network|my network))?"
         r"(?: (?:right now|now|currently|at the moment))?")
@_p(rf"^(?:(?:can|could) you )?(?:(?:check|tell me|see|confirm|verify) )?(?:if |whether )?(?:is|are) {_PH}(?: and (?:the |my )?(?:pc|computer|laptop))? {_LINKED}(?: up)?{_TAIL}$"
    rf"|^(?:(?:can|could) you )?(?:(?:check|tell me|see|confirm|verify) )?(?:if |whether )?{_PH} (?:is )?{_LINKED}(?: up)?{_TAIL}$"
    rf"|^(?:(?:can|could) you )?(?:(?:check|tell me|see|confirm|verify) )?(?:if |whether )?(?:is|are) (?:nimbus|the pc|my pc|my computer|the computer) (?:connected|linked|paired)(?: up)? (?:to|with) {_PH}$"
    rf"|^(?:did|does|has) {_PH} (?:connect|pair|link)(?:ed)?(?: (?:to|with) (?:nimbus|the pc|my pc|the computer))?$"
    rf"|^(?:check|show|what(?:'s| is)) {_PH}(?:'s)? (?:status|connection)$|^{_PH} (?:status|connection)$|^{_PH} (?:connection )?status$")
def _status(m):
    return {"do": "phone_status"}


@_p(rf"^(?:send|share|push|beam) (?:my |the )?clipboard to {_PH}$|^(?:send|share) (?:this|that|it) to {_PH}$")
def _clip(m):
    return {"do": "phone_clipboard"}


@_p(rf"^(?:read|check|show|any|do i have any|what(?:'s| are))(?: me)?(?: my)?(?: new| unread)? (?:texts?|sms|text messages) ?(?:on {_PH}|from {_PH})?\??$"
    rf"|^(?:did|has) (?:anyone|someone) (?:text|texted|message|messaged) me\??$")
def _texts(m):
    return {"do": "phone_texts"}


@_p(rf"^(?:read|check|show|what(?:'s| are)|any)(?: me)?(?: my)? (?:new )?{_PH}(?: notifications?)$|^(?:read|show|check) (?:my )?phone notifications$")
def _notifs_rule(m):
    return {"do": "phone_notifs"}


@_p(r"^(?:text|sms|message)\s+(.+?)\s+(?:saying|that says|and say|to say)\s+(.+)$"
    r"|^(?:send (?:a |an )?(?:text|sms)(?: message)? to)\s+(.+?)\s*(?:saying|that says|:|with)\s+(.+)$")
def _draft(m):
    g = [x for x in m.groups() if x]
    return {"do": "phone_draft", "to": g[0].strip(), "text": g[1].strip()}


@_p(r"^(?:yes[, ]*)?send (?:it|the text|the sms|that|the draft|the message)(?: now)?$|^yes send(?: it)?$")
def _send_it(m):
    return {"do": "phone_send"} if has_draft() else None  # without a draft, "send it" is not ours


@_p(r"^(?:cancel|discard|scrap|forget|never ?mind)(?: about)? (?:the |that |my )?(?:text|sms|draft)$|^don'?t send (?:it|the text|that)$")
def _cancel(m):
    return {"do": "phone_cancel"} if has_draft() else None


@_p(rf"^(?:turn on|enable|start|mirror) (?:mirroring )?{_PH} notifications$|^mirror {_PH} notifications$")
def _mirror_on(m):
    return {"do": "phone_mirror", "on": True}


@_p(rf"^(?:turn off|disable|stop|stop mirroring) (?:mirroring )?{_PH} notifications$")
def _mirror_off(m):
    return {"do": "phone_mirror", "on": False}


def parse(text: str) -> dict | None:
    """Args for ``run_args`` when the text is a phone command, else None."""
    for rx, fn in _PATTERNS:
        m = rx.match(text)
        if m:
            a = fn(m)
            if a:
                return a
    return None


LABELS = {"phone_status": "Phone", "phone_find": "Find my phone", "phone_battery": "Phone battery", "phone_clipboard": "To phone",
          "phone_texts": "Texts", "phone_notifs": "Phone", "phone_draft": "Draft text", "phone_send": "Sending text",
          "phone_cancel": "Draft", "phone_mirror": "Phone"}


def run_args(a: dict, clipboard=lambda: "") -> dict:
    """Runs a parsed command; raises PhoneError (a RuntimeError) with a sentence the user can act on."""
    do = a["do"]
    if do == "phone_find":
        return find_phone()
    if do == "phone_battery":
        return battery_card()
    if do == "phone_status":
        return status_card()
    if do == "phone_clipboard":
        return send_clipboard(clipboard())
    if do == "phone_texts":
        return recent_texts()
    if do == "phone_notifs":
        return recent_notifications()
    if do == "phone_draft":
        bks = backends()
        if bks and not any("sms_send" in b.caps for b in bks) and any("sms_draft" in b.caps for b in bks):
            return hand_over_draft(a["to"], a["text"])
        return draft_sms(a["to"], a["text"])
    if do == "phone_send":
        return send_draft()
    if do == "phone_cancel":
        return cancel_draft()
    if do == "phone_mirror":
        return set_mirror(bool(a["on"]))
    raise ValueError(do)
