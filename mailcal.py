"""Native calendar and mail accounts for Nimbus: IMAP/SMTP/CalDAV with an app password, or Microsoft Graph
(Outlook, Hotmail, Microsoft 365) through the OAuth device flow.

What it adds on top of integrations.py (which keeps the zero-setup iCal and Gmail-link paths):
  * "what's next" and the agenda, from CalDAV or Outlook, with recurring events expanded
  * "any mail from X" across the whole inbox, with a one-line preview
  * "add meeting tomorrow 5pm" as a draft; the event is created only after the user says yes
  * "reply to X saying ..." as a draft; the mail is sent only after the user says yes

Nothing here writes, sends or deletes until confirm() runs, and confirm() is only reachable from the user's own
"yes, send it" / "add it". Credentials live in the Nimbus config dir (Windows: %APPDATA%\\nimbus), file mode 600.

Network and OS access goes through small hooks (http, imap_connect, smtp_connect) so tests mock them and Windows
and Linux share one code path. Only config_dir() and write_private() know about the operating system.

Setup from a terminal:
    python3 mailcal.py add-imap you@example.com        (asks for the app password, keeps it private)
    python3 mailcal.py connect-outlook                 (device code flow; needs graph_client_id in mailcal.json)
"""
from __future__ import annotations

import base64
import datetime as dt
import email
import email.message
import email.utils
import imaplib
import json
import os
import re
import smtplib
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)
import xml.etree.ElementTree as ET

import integrations

UA = "Nimbus desktop assistant"
WIN = sys.platform.startswith("win")
GRAPH = "https://graph.microsoft.com/v1.0"
LOGIN = "https://login.microsoftonline.com/common/oauth2/v2.0"
GRAPH_SCOPE = "offline_access Calendars.ReadWrite Mail.ReadWrite Mail.Send"
PENDING_TTL = 300  # a draft waiting for "yes" goes stale after five minutes

IMAP_HOSTS = {"gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com", "yahoo.com": "imap.mail.yahoo.com",
              "icloud.com": "imap.mail.me.com", "me.com": "imap.mail.me.com", "zoho.com": "imap.zoho.com",
              "zohomail.in": "imap.zoho.in", "fastmail.com": "imap.fastmail.com", "outlook.com": "outlook.office365.com",
              "hotmail.com": "outlook.office365.com", "live.com": "outlook.office365.com"}
SMTP_HOSTS = {"gmail.com": "smtp.gmail.com", "googlemail.com": "smtp.gmail.com", "yahoo.com": "smtp.mail.yahoo.com",
              "icloud.com": "smtp.mail.me.com", "me.com": "smtp.mail.me.com", "zoho.com": "smtp.zoho.com",
              "zohomail.in": "smtp.zoho.in", "fastmail.com": "smtp.fastmail.com", "outlook.com": "smtp-mail.outlook.com",
              "hotmail.com": "smtp-mail.outlook.com", "live.com": "smtp-mail.outlook.com"}
CALDAV_HOSTS = {"icloud.com": "https://caldav.icloud.com/", "me.com": "https://caldav.icloud.com/",
                "fastmail.com": "https://caldav.fastmail.com/dav/", "zoho.com": "https://calendar.zoho.com/caldav/",
                "zohomail.in": "https://calendar.zoho.in/caldav/"}


class NotConnected(Exception):
    """No usable account; the message says how to add one."""


# ================================================================ OS adapters

def config_dir() -> str:
    if WIN:
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "nimbus")


def write_private(path: str, text: str) -> None:
    """Write a secret so only the user can read it: mode 600 on Linux and macOS; on Windows the file sits in the
    user's own profile, which other accounts cannot read, and the read-only-for-others bits are not meaningful."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _conf_path() -> str:
    return os.path.join(config_dir(), "mailcal.json")


def _secret_path(name: str) -> str:
    return os.path.join(config_dir(), "mailcal-secrets", re.sub(r"[^\w.@-]", "_", name))


def load_conf() -> dict:
    try:
        with open(_conf_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("accounts", {})
    return d


def save_conf(d: dict) -> None:
    write_private(_conf_path(), json.dumps(d, indent=1))


def read_secret(name: str) -> str:
    try:
        with open(_secret_path(name), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


# ================================================================ network hooks (mocked in tests)

def http(method: str, url: str, headers: dict | None = None, data: bytes | None = None, timeout: float = 12) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def imap_connect(host: str) -> imaplib.IMAP4_SSL:
    return imaplib.IMAP4_SSL(host, timeout=12)


def smtp_connect(host: str, port: int):
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context())
    s = smtplib.SMTP(host, port, timeout=15)
    s.starttls(context=ssl.create_default_context())
    return s


# ================================================================ accounts

def add_imap_account(user: str, password: str, name: str = "", imap: str = "", smtp: str = "", caldav: str = "") -> str:
    """Save an app-password account. The password goes to its own mode-600 file, never into the config."""
    dom = user.split("@")[-1].lower()
    name = name or user
    acct = {"kind": "imap", "user": user, "imap": imap or IMAP_HOSTS.get(dom, ""), "smtp": smtp or SMTP_HOSTS.get(dom, ""),
            "caldav": caldav or CALDAV_HOSTS.get(dom, "")}
    if not acct["imap"]:
        raise ValueError(f"I don't know the mail server for {dom}; pass imap=...")
    write_private(_secret_path(name), password)
    c = load_conf()
    c["accounts"][name] = acct
    save_conf(c)
    return name


def accounts() -> dict[str, dict]:
    c = load_conf()["accounts"]
    if not c:  # the older config.json "mail" entry from integrations.py still works
        try:
            m = json.load(open(os.path.join(config_dir(), "config.json"), encoding="utf-8")).get("mail") or {}
            pw = os.path.expanduser(m.get("password_file", ""))
            if m.get("user") and os.path.exists(pw):
                dom = m["user"].split("@")[-1].lower()
                c = {m["user"]: {"kind": "imap", "user": m["user"], "imap": m.get("imap") or IMAP_HOSTS.get(dom, ""),
                                 "smtp": m.get("smtp") or SMTP_HOSTS.get(dom, ""), "caldav": "", "password_file": pw}}
        except (OSError, ValueError):
            pass
    return c


def pick(kind: str | None = None) -> tuple[str, dict]:
    for n, a in accounts().items():
        if kind is None or a.get("kind") == kind:
            return n, a
    raise NotConnected("Add a mail account first: run  python3 mailcal.py add-imap you@example.com  "
                       "(app password) or  python3 mailcal.py connect-outlook")


def connected() -> bool:
    return bool(accounts())


def _password(name: str, a: dict) -> str:
    if a.get("password_file"):
        with open(a["password_file"], encoding="utf-8") as f:
            return f.read().strip()
    pw = read_secret(name)
    if not pw:
        raise NotConnected(f"The app password for {name} is missing; add the account again")
    return pw


# ================================================================ Microsoft Graph (OAuth device flow)

def _form(d: dict) -> bytes:
    return urllib.parse.urlencode(d).encode()


def start_device_flow(client_id: str = "") -> dict:
    """Step 1: returns {user_code, verification_uri, device_code, interval, expires_in, message}. Show the code to
    the user; they type it at the address on any device. No password ever passes through Nimbus."""
    cid = client_id or load_conf().get("graph_client_id", "")
    if not cid:
        raise NotConnected("Outlook needs an app registration: make a free 'public client' app in Entra ID "
                           "(Allow public client flows: Yes), then put its id in mailcal.json as graph_client_id")
    code, body = http("POST", f"{LOGIN}/devicecode", {"Content-Type": "application/x-www-form-urlencoded"},
                      _form({"client_id": cid, "scope": GRAPH_SCOPE}))
    d = json.loads(body or b"{}")
    if code != 200 or "device_code" not in d:
        raise RuntimeError(d.get("error_description", "Microsoft refused the sign-in request")[:160])
    d["client_id"] = cid
    return d


def finish_device_flow(flow: dict, name: str = "outlook", sleep=time.sleep) -> str:
    """Step 2: polls until the user approves (or the code expires), then saves the refresh token privately."""
    deadline = time.time() + int(flow.get("expires_in", 900))
    interval = int(flow.get("interval", 5))
    while time.time() < deadline:
        code, body = http("POST", f"{LOGIN}/token", {"Content-Type": "application/x-www-form-urlencoded"},
                          _form({"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                 "client_id": flow["client_id"], "device_code": flow["device_code"]}))
        d = json.loads(body or b"{}")
        if "access_token" in d:
            _store_token(name, d)
            c = load_conf()
            c["accounts"][name] = {"kind": "graph", "user": name, "client_id": flow["client_id"]}
            save_conf(c)
            return name
        err = d.get("error")
        if err == "slow_down":
            interval += 5
        elif err != "authorization_pending":
            raise RuntimeError(d.get("error_description", "sign-in failed")[:160])
        sleep(interval)
    raise RuntimeError("The sign-in code expired; ask me to connect Outlook again")


def _store_token(name: str, d: dict) -> None:
    write_private(_secret_path(name + ".token"), json.dumps({
        "access": d["access_token"], "refresh": d.get("refresh_token", ""),
        "exp": time.time() + int(d.get("expires_in", 3600)) - 60}))


def _graph_token(name: str, a: dict) -> str:
    try:
        t = json.loads(read_secret(name + ".token"))
    except ValueError:
        raise NotConnected("Outlook is not signed in; run  python3 mailcal.py connect-outlook")
    if time.time() < t["exp"]:
        return t["access"]
    code, body = http("POST", f"{LOGIN}/token", {"Content-Type": "application/x-www-form-urlencoded"},
                      _form({"grant_type": "refresh_token", "client_id": a["client_id"],
                             "refresh_token": t["refresh"], "scope": GRAPH_SCOPE}))
    d = json.loads(body or b"{}")
    if "access_token" not in d:
        raise NotConnected("Outlook sign-in expired; connect it again")
    d.setdefault("refresh_token", t["refresh"])
    _store_token(name, d)
    return d["access_token"]


def _graph(name: str, a: dict, method: str, path: str, body: dict | None = None, extra: dict | None = None) -> dict:
    h = {"Authorization": "Bearer " + _graph_token(name, a), "Content-Type": "application/json", **(extra or {})}
    code, raw = http(method, GRAPH + path, h, json.dumps(body).encode() if body is not None else None)
    if code >= 400:
        raise RuntimeError(f"Outlook said {code}")
    return json.loads(raw) if raw else {}


def _utc_iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _from_graph(s: str) -> dt.datetime:
    return dt.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)


# ================================================================ calendar

def _caldav_req(a: dict, name: str, method: str, url: str, body: str = "", depth: str = "0", ctype: str = "application/xml"):
    # The app password goes out as Basic auth: only over https, and only to the host the account was set up with
    # (a server-supplied href must not be able to point it at someone else).
    u = urllib.parse.urlsplit(url)
    base = urllib.parse.urlsplit(a.get("caldav") or a.get("calendar_url") or url)
    if u.scheme != "https" or (u.hostname or "").lower() != (base.hostname or "").lower():
        raise RuntimeError("I will only send calendar credentials over https to the server you set up")
    auth = base64.b64encode(f"{a['user']}:{_password(name, a)}".encode()).decode()
    h = {"Authorization": "Basic " + auth, "Content-Type": ctype + "; charset=utf-8", "Depth": depth}
    return http(method, url, h, body.encode())


NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}


def _href_of(xml: bytes, path: str) -> str:
    try:
        el = ET.fromstring(xml).find(path, NS)
    except ET.ParseError:
        return ""
    return (el.text or "").strip() if el is not None else ""


def caldav_calendar(name: str, a: dict) -> str:
    """The calendar collection to use: a configured address, or found by the standard CalDAV discovery steps."""
    if a.get("calendar_url"):
        return a["calendar_url"]
    base = a.get("caldav")
    if not base:
        raise NotConnected(f"No CalDAV address for {name}; add  caldav=https://...  when adding the account")
    pf = lambda prop: ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                       f"<d:prop>{prop}</d:prop></d:propfind>")
    _, x = _caldav_req(a, name, "PROPFIND", base, pf("<d:current-user-principal/>"))
    principal = urllib.parse.urljoin(base, _href_of(x, ".//d:current-user-principal/d:href") or base)
    _, x = _caldav_req(a, name, "PROPFIND", principal, pf("<c:calendar-home-set/>"))
    home = urllib.parse.urljoin(principal, _href_of(x, ".//c:calendar-home-set/d:href") or principal)
    _, x = _caldav_req(a, name, "PROPFIND", home, pf("<d:resourcetype/><d:displayname/>"), depth="1")
    try:
        for r in ET.fromstring(x).findall("d:response", NS):
            if r.find(".//c:calendar", NS) is not None:
                url = urllib.parse.urljoin(home, r.findtext("d:href", "", NS))
                a["calendar_url"] = url
                c = load_conf()
                if name in c["accounts"]:
                    c["accounts"][name]["calendar_url"] = url
                    save_conf(c)
                return url
    except ET.ParseError:
        pass
    raise RuntimeError("I could not find a calendar on that server")


def events(start: dt.datetime, end: dt.datetime) -> list[dict]:
    """Events from every connected calendar, merged and sorted, in integrations.events() shape."""
    out: list[dict] = []
    seen = False
    for name, a in accounts().items():
        if a["kind"] == "graph":
            seen = True
            d = _graph(name, a, "GET", "/me/calendarView?" + urllib.parse.urlencode({
                "startDateTime": _utc_iso(start), "endDateTime": _utc_iso(end), "$orderby": "start/dateTime", "$top": "50",
                "$select": "subject,start,end,isAllDay,location,isCancelled"}), extra={"Prefer": 'outlook.timezone="UTC"'})
            for e in d.get("value", []):
                if e.get("isCancelled"):
                    continue
                s, en = _from_graph(e["start"]["dateTime"]), _from_graph(e["end"]["dateTime"])
                if e.get("isAllDay"):
                    s, en = s.replace(hour=0, minute=0), en.replace(hour=0, minute=0)
                out.append({"title": e.get("subject") or "(no title)", "start": s, "end": en, "all_day": bool(e.get("isAllDay")),
                            "where": (e.get("location") or {}).get("displayName", "")})
        elif a.get("caldav"):
            seen = True
            url = caldav_calendar(name, a)
            q = ('<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                 "<d:prop><c:calendar-data/></d:prop><c:filter><c:comp-filter name=\"VCALENDAR\"><c:comp-filter name=\"VEVENT\">"
                 f'<c:time-range start="{start.astimezone(dt.timezone.utc):%Y%m%dT%H%M%SZ}" '
                 f'end="{end.astimezone(dt.timezone.utc):%Y%m%dT%H%M%SZ}"/></c:comp-filter></c:comp-filter></c:filter>'
                 "</c:calendar-query>")
            code, x = _caldav_req(a, name, "REPORT", url, q, depth="1")
            if code >= 400:
                raise RuntimeError(f"The calendar server said {code}")
            try:
                for cd in ET.fromstring(x).iter("{urn:ietf:params:xml:ns:caldav}calendar-data"):
                    out += integrations.parse_ics(cd.text or "", start, end)
            except ET.ParseError:
                raise RuntimeError("The calendar server sent something I could not read")
    if not seen:
        raise NotConnected("no calendar account")
    return sorted(out, key=lambda e: (not e["all_day"], e["start"]))


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def make_ics(title: str, start: dt.datetime, minutes: int = 60, uid: str = "") -> str:
    uid = uid or f"{int(time.time() * 1000)}-{os.getpid()}@nimbus"
    u = lambda d: d.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Nimbus//EN", "BEGIN:VEVENT", f"UID:{uid}",
                        f"DTSTAMP:{u(dt.datetime.now())}", f"DTSTART:{u(start)}", f"DTEND:{u(start + dt.timedelta(minutes=minutes))}",
                        f"SUMMARY:{_esc(title)}", "END:VEVENT", "END:VCALENDAR", ""])


def _create_event(title: str, start: dt.datetime, minutes: int) -> None:
    for name, a in accounts().items():
        if a["kind"] == "graph":
            _graph(name, a, "POST", "/me/events", {
                "subject": title, "start": {"dateTime": _utc_iso(start), "timeZone": "UTC"},
                "end": {"dateTime": _utc_iso(start + dt.timedelta(minutes=minutes)), "timeZone": "UTC"}})
            return
        if a.get("caldav"):
            ics = make_ics(title, start, minutes)
            uid = re.search(r"UID:(\S+)", ics).group(1)
            url = caldav_calendar(name, a).rstrip("/") + "/" + re.sub(r"[^\w.-]", "_", uid) + ".ics"
            code, _ = _caldav_req(a, name, "PUT", url, ics, ctype="text/calendar")
            if code >= 400:
                raise RuntimeError(f"The calendar server said {code}")
            return
    raise NotConnected("No writable calendar is connected")


def can_read_calendar() -> bool:
    return any(a["kind"] == "graph" or a.get("caldav") for a in accounts().values())


def can_write_calendar() -> bool:
    return any(a["kind"] == "graph" or a.get("caldav") for a in accounts().values())


def whats_next() -> dict:
    now = dt.datetime.now()
    evs = [x for x in events(now, now + dt.timedelta(days=14)) if not x["all_day"] and x["end"] > now]
    if not evs:
        return {"say": "Nothing coming up in the next two weeks"}
    x = evs[0]
    mins = (x["start"] - now).total_seconds() / 60
    rel = "now" if mins <= 0 else f"in {int(mins)} min" if mins < 90 else integrations._when(x, x["start"].date() != now.date())
    return {"say": f"{x['title']} {rel}" + (f" at {x['where']}" if x["where"] else ""),
            "card": {"type": "info", "icon": "event", "title": x["title"], "text": f"{rel}" + (f" · {x['where']}" if x["where"] else "")}}


# ================================================================ mail

def _dec(s: str) -> str:
    return integrations._dec(s)


def _safe(s: str) -> str:
    return re.sub(r'["\\\r\n]', "", s).strip()


def _snippet(raw: bytes) -> str:
    m = email.message_from_bytes(raw)
    body = ""
    for part in (m.walk() if m.is_multipart() else [m]):
        if part.get_content_type() == "text/plain":
            try:
                body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            break
    return re.sub(r"\s+", " ", body).strip()[:140]


def _seen(msg) -> bool:
    """True if the \\Seen flag shows up anywhere in the FETCH reply (servers put FLAGS before or after the body)."""
    for part in msg:
        for x in (part if isinstance(part, tuple) else (part,)):
            if isinstance(x, bytes) and b"\\Seen" in x[:200]:
                return True
    return False


def search_mail(sender: str = "", limit: int = 6) -> list[dict]:
    """Newest first: {id, name, addr, subject, date, preview, unread, account}. Read-only on every provider."""
    sender = _safe(sender)
    name, a = pick()
    if a["kind"] == "graph":
        q = {"$top": str(limit), "$select": "id,subject,from,receivedDateTime,bodyPreview,isRead"}
        if sender:
            q["$search"] = f'"from:{sender}"'
        else:
            q["$orderby"] = "receivedDateTime desc"
        d = _graph(name, a, "GET", "/me/messages?" + urllib.parse.urlencode(q))
        return [{"id": m["id"], "name": m["from"]["emailAddress"].get("name", ""), "addr": m["from"]["emailAddress"]["address"],
                 "subject": m.get("subject") or "(no subject)", "date": m.get("receivedDateTime", ""),
                 "preview": (m.get("bodyPreview") or "")[:140].replace("\n", " "), "unread": not m.get("isRead", True),
                 "account": name} for m in d.get("value", [])]
    box = imap_connect(a["imap"])
    rows: list[dict] = []
    try:
        box.login(a["user"], _password(name, a))
        box.select("INBOX", readonly=True)
        _, data = box.search(None, *(["FROM", f'"{sender}"'] if sender else ["ALL"]))
        for i in reversed(data[0].split()[-limit:]):
            _, msg = box.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REPLY-TO)] FLAGS)")
            h = email.message_from_bytes(msg[0][1])
            nm, ad = email.utils.parseaddr(_dec(h.get("Reply-To") or h.get("From", "")))
            nm = nm or email.utils.parseaddr(_dec(h.get("From", "")))[0]
            try:
                _, pv = box.fetch(i, "(BODY.PEEK[TEXT]<0.2000>)")
                prev = _snippet(b"Content-Type: text/plain\r\n\r\n" + pv[0][1])
            except Exception:  # noqa: BLE001
                prev = ""
            rows.append({"id": i.decode(), "name": nm, "addr": ad, "subject": _dec(h.get("Subject", "(no subject)")),
                         "date": h.get("Date", ""), "preview": prev, "unread": not _seen(msg),
                         "message_id": h.get("Message-ID", ""), "account": name})
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    return rows


def mail_from(sender: str) -> dict:
    rows = search_mail(sender)
    who = f" from {sender}" if sender else ""
    if not rows:
        return {"say": f"No mail{who}", "card": {"type": "info", "icon": "mark_email_read", "title": f"Nothing from {sender}" if sender else "Empty inbox",
                                                  "text": "No messages found"}}
    items = [f"{'• ' if r['unread'] else ''}{r['name'] or r['addr']}: {r['subject']}" for r in rows]
    r0 = rows[0]
    say = f"{len(rows)} message{'s' if len(rows) != 1 else ''}{who}. Latest from {r0['name'] or r0['addr']}: {r0['subject']}"
    if r0["preview"]:
        say += f". It starts: {r0['preview'][:100]}"
    return {"say": say, "card": {"type": "notes", "title": f"Mail{who}", "items": items, "icon": "mail"}}


# ---------------------------------------------------------------- drafts (nothing leaves until confirm())

_lock = threading.Lock()
_pending: dict | None = None


def _set_pending(kind: str, payload: dict, summary: str) -> None:
    global _pending
    with _lock:
        _pending = {"kind": kind, "payload": payload, "summary": summary, "until": time.time() + PENDING_TTL}


def pending() -> dict | None:
    with _lock:
        return _pending if _pending and time.time() < _pending["until"] else None


def cancel() -> bool:
    global _pending
    with _lock:
        had = bool(_pending and time.time() < _pending["until"])
        _pending = None
        return had


def draft_reply(sender: str, text: str) -> dict:
    rows = search_mail(sender, limit=1)
    if not rows:
        return {"say": f"I found no mail from {sender} to reply to"}
    r = rows[0]
    subj = r["subject"] if r["subject"].lower().startswith("re:") else "Re: " + r["subject"]
    body = text.strip().rstrip(".") + "."
    body = body[0].upper() + body[1:]
    _set_pending("reply", {"to": r["addr"], "subject": subj, "body": body, "orig": r}, f"Reply to {r['name'] or r['addr']}")
    return {"say": f"Draft to {r['name'] or r['addr']} ({r['addr']}): {body}. Say send it, or cancel",
            "card": {"type": "notes", "icon": "edit_note", "title": f"Reply to {r['name'] or r['addr']}",
                     "items": [f"To: {r['addr']}", subj, body, "Say \"send it\" to send, or \"cancel\""]}}


def draft_event(title: str, start: dt.datetime, minutes: int = 60) -> dict:
    when = start.strftime("%a %-d %b, %-I:%M %p") if not WIN else start.strftime("%a %#d %b, %#I:%M %p")
    _set_pending("event", {"title": title, "start": start, "minutes": minutes}, f"{title}, {when}")
    return {"say": f"Add {title} on {when}? Say yes to add it, or cancel",
            "card": {"type": "info", "icon": "edit_calendar", "title": title, "text": f"{when} · say \"add it\" to confirm"}}


def _send_mail(to: str, subject: str, body: str, orig: dict) -> None:
    name, a = pick()
    if a["kind"] == "graph":
        _graph(name, a, "POST", f"/me/messages/{urllib.parse.quote(orig['id'], safe='')}/reply", {"comment": body})
        return
    if not a.get("smtp"):
        raise NotConnected("No outgoing mail server known for this account; add smtp=... when adding it")
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"] = a["user"], to, subject
    m["Date"] = email.utils.formatdate(localtime=True)
    if orig.get("message_id"):
        m["In-Reply-To"] = m["References"] = orig["message_id"]
    m.set_content(body)
    s = smtp_connect(a["smtp"], int(a.get("smtp_port", 587)))
    try:
        s.login(a["user"], _password(name, a))
        s.send_message(m)
    finally:
        try:
            s.quit()
        except Exception:  # noqa: BLE001
            pass


def confirm() -> dict:
    """The user said yes: perform the waiting action exactly once."""
    global _pending
    with _lock:
        p, _pending = (_pending if _pending and time.time() < _pending["until"] else None), None
    if not p:
        return {"say": "Nothing is waiting for a yes"}
    d = p["payload"]
    if p["kind"] == "reply":
        _send_mail(d["to"], d["subject"], d["body"], d["orig"])
        return {"say": f"Sent to {d['to']}", "card": {"type": "info", "icon": "mark_email_read", "title": "Sent", "text": d["subject"]}}
    _create_event(d["title"], d["start"], d["minutes"])
    return {"say": f"Added {p['summary']}", "card": {"type": "info", "icon": "event_available", "title": "Added", "text": p["summary"]}}


# ================================================================ command line setup

def _cli(argv: list[str]) -> int:
    import getpass
    if len(argv) >= 2 and argv[0] == "add-imap":
        n = add_imap_account(argv[1], getpass.getpass("App password (hidden): "))
        print(f"Saved {n} in {config_dir()}")
        return 0
    if argv[:1] == ["connect-outlook"]:
        f = start_device_flow()
        print(f.get("message") or f"Open {f['verification_uri']} and enter {f['user_code']}")
        print("Connected as", finish_device_flow(f))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
