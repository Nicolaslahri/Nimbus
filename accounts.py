"""Settings > Accounts: one daemon command, {"cmd":"accounts","op":...}, for the services that used to need a terminal.

It only delegates to the modules that already do the work, and adds no new behaviour:
  telegram, discord, slack   messaging.py   bot or user token in messaging.json (mode 600)
  whatsapp                   messaging.py   no account of its own: it is the browser extension plus WhatsApp Web
  mail                       mailcal.py     IMAP/SMTP/CalDAV with an app password (also the "mail" key of config.json,
                                            which mail follow-ups, the inbox and unread mail read)
  outlook                    mailcal.py     Microsoft device-code sign-in (no password passes through Nimbus)
  obs                        obs.py         WebSocket host, port and password
  spotify                    spotify_api.py browser sign-in on 127.0.0.1 (PKCE), tokens in media-credentials.json
  business                   invoices.py / receivables.py   invoice.json plus business_name and upi_id in config.json

Ops: state | connect {service, fields} | test {service, account?} | disconnect {service, account?, confirmed:true}
     | cancel {service} | business_save {fields}
Every answer is the `accounts_state` event, so the page always re-reads the truth. `state["result"]` says what the last
op did ({service, op, ok, message}).

Secrets: a token or password arrives in `fields`, goes straight to its file, and is never put in a state, an event, a log
line or an error text (error texts are scrubbed of the secret that was just used). The state only says "saved".
Changes are refused unless they come from this computer (bar / voice / local); a phone, MCP or API caller can read the
state but cannot connect, disconnect or change anything. Disconnect needs confirmed:true (the page asks first).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import webbrowser

LOCAL_SOURCES = frozenset({"local", "bar", "voice"})
OPEN = webbrowser.open                       # the browser opener for sign-in pages (tests replace it)
_lock = threading.RLock()
_PENDING: dict[str, dict] = {}               # service -> {"message", "code"?, "url"?, "id"} while a sign-in is running
_BUSY: set[str] = set()
_LAST: dict = {}                             # the last op result, shown once

TOKEN_RE = re.compile(r"^\S{8,500}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-]{1,253}$")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9\-_.]{8,128}$")


def _f(id, label, secret=False, optional=False, placeholder="", help=""):
    return {"id": id, "label": label, "secret": secret, "optional": optional, "placeholder": placeholder, "help": help}


SPECS = [
    {"id": "telegram", "label": "Telegram", "group": "messaging", "icon": "send",
     "intro": "Read and send Telegram messages by voice. A bot only sees the chats it is part of.",
     "fields": [_f("token", "Bot token", secret=True, placeholder="123456:ABC...", help="Make a bot with @BotFather and paste its token.")]},
    {"id": "discord", "label": "Discord", "group": "messaging", "icon": "forum",
     "intro": "Read and send Discord messages in channels your bot can see.",
     "fields": [_f("token", "Bot token", secret=True, help="From the Discord developer portal, under your app's Bot page.")]},
    {"id": "slack", "label": "Slack", "group": "messaging", "icon": "tag",
     "intro": "Read and send Slack messages, DMs and group DMs.",
     "fields": [_f("token", "Bot or user token", secret=True, placeholder="xoxb-...", help="From your Slack app's OAuth page.")]},
    {"id": "whatsapp", "label": "WhatsApp", "group": "messaging", "icon": "chat",
     "intro": "WhatsApp has no personal API. Nimbus reads and types in WhatsApp Web through its browser extension.",
     "fields": []},
    {"id": "mail", "label": "Mail and calendar", "group": "mail", "icon": "mail",
     "intro": "Unread mail, follow-ups, drafts and your calendar, with an app password. Nimbus never sends mail without your yes.",
     "fields": [_f("user", "Email address", placeholder="you@example.com"),
                _f("password", "App password", secret=True, help="Make one in your mail provider's security page; not your normal password."),
                _f("imap", "Mail server", optional=True, placeholder="imap.example.com", help="Only if Nimbus does not know your provider."),
                _f("smtp", "Outgoing server", optional=True, placeholder="smtp.example.com"),
                _f("caldav", "Calendar address", optional=True, placeholder="https://...", help="Only for calendars on a CalDAV server.")]},
    {"id": "outlook", "label": "Outlook and Microsoft 365", "group": "mail", "icon": "event",
     "intro": "Mail and calendar through Microsoft's own sign-in. You type a short code on microsoft.com; no password passes through Nimbus.",
     "fields": [_f("client_id", "App id", optional=True, help="Needed once: the id of a free public-client app you made in Microsoft Entra.")]},
    {"id": "obs", "label": "OBS Studio", "group": "media", "icon": "videocam",
     "intro": "Scenes, recording and streaming by voice. In OBS turn on Tools, WebSocket Server Settings, Enable WebSocket server.",
     "fields": [_f("host", "Host", optional=True, placeholder="127.0.0.1"),
                _f("port", "Port", optional=True, placeholder="4455"),
                _f("password", "WebSocket password", secret=True, optional=True, help="Leave empty if OBS has no password.")]},
    {"id": "spotify", "label": "Spotify", "group": "media", "icon": "music_note",
     "intro": "Likes, queue and mood playlists. Sign-in opens Spotify's own page in your browser.",
     "fields": [_f("client_id", "Client id", optional=True, help="Needed once: from a free app at developer.spotify.com.")]},
]
BY_ID = {s["id"]: s for s in SPECS}
BUSINESS_FIELDS = ("name", "gstin", "address", "phone", "upi_id", "bank", "due_days")


class AccountError(Exception):
    """Something the user can fix; the text is shown as is."""


def _scrub(text, *secrets) -> str:
    t = str(text)
    for s in secrets:
        if s and len(str(s)) >= 4:
            t = t.replace(str(s), "…")
    return t[:200]


# ================================================================ state

def _messaging_part(sid: str) -> dict:
    import messaging
    if sid == "whatsapp":
        up = messaging.web_up()
        return {"connected": up, "configured": up,
                "detail": "The browser extension is connected" if up else "Open your browser with the Nimbus extension, then open web.whatsapp.com and link your phone."}
    has = bool(messaging.token(sid))
    return {"connected": has, "configured": has, "detail": "Token saved" if has else ""}


def _mail_accounts(kind: str) -> list[dict]:
    import mailcal
    out = []
    for name, a in mailcal.accounts().items():
        if (a.get("kind") == "graph") == (kind == "outlook"):
            out.append({"id": name, "label": a.get("user") or name,
                        "detail": ("mail and calendar" if a.get("kind") == "graph" else
                                   "mail and calendar" if a.get("caldav") else "mail")})
    return out


def _obs_part() -> dict:
    import obs
    c = obs.client()
    conf = c.conf()
    has_pw = bool(c.password())
    if c.up:
        return {"connected": True, "configured": True, "detail": "Connected" + (f" to OBS {c.version}" if c.version else "")}
    saved = bool(conf.get("host") or conf.get("port") or has_pw)
    return {"connected": False, "configured": saved,
            "detail": "Saved. OBS is not open or its WebSocket server is off." if saved else "",
            "values": {"host": str(conf.get("host") or ""), "port": str(conf.get("port") or "")}}


def _spotify_part() -> dict:
    import mediacreds
    c = mediacreds.get("spotify")
    on = bool(c.get("refresh_token") or c.get("access_token"))
    return {"connected": on, "configured": on or bool(c.get("client_id")),
            "detail": "Signed in" if on else ("Client id saved. Press Connect to sign in." if c.get("client_id") else ""),
            "values": {"client_id": ""}, "has": {"client_id": bool(c.get("client_id"))}}


def _seller() -> dict:
    import invoices
    s = dict(invoices.SELLER_TEMPLATE)
    try:
        with open(invoices.seller_path(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            s.update(d)
    except (OSError, ValueError):
        pass
    try:
        import receivables
        cfg = receivables._config()
    except Exception:  # noqa: BLE001
        cfg = {}
    s["name"] = str(s.get("name") or cfg.get("business_name") or "")
    s["upi_id"] = str(s.get("upi_id") or cfg.get("upi_id") or "")
    return s


def business_state() -> dict:
    s = _seller()
    return {"name": str(s["name"]), "gstin": str(s["gstin"]), "address": str(s["address"]), "phone": str(s["phone"]),
            "upi_id": str(s["upi_id"]), "bank": str(s["bank"]), "due_days": int(s.get("due_days") or 15),
            "saved": bool(str(s["name"]).strip())}


def state() -> dict:
    """The page's data. Each service is read on its own, so one missing module only blanks its own card."""
    services = []
    for spec in SPECS:
        sid = spec["id"]
        row = {"id": sid, "label": spec["label"], "group": spec["group"], "icon": spec["icon"], "intro": spec["intro"],
               "fields": spec["fields"], "connected": False, "configured": False, "detail": "", "accounts": [],
               "pending": None, "busy": sid in _BUSY, "error": ""}
        try:
            if spec["group"] == "messaging":
                row.update(_messaging_part(sid))
            elif sid in ("mail", "outlook"):
                accts = _mail_accounts(sid)
                row.update(connected=bool(accts), configured=bool(accts), accounts=accts,
                           detail=(f"{len(accts)} account{'s' if len(accts) != 1 else ''}" if accts else ""))
                if sid == "outlook":
                    import mailcal
                    row["has"] = {"client_id": bool(mailcal.load_conf().get("graph_client_id"))}
            elif sid == "obs":
                row.update(_obs_part())
            elif sid == "spotify":
                row.update(_spotify_part())
        except Exception as e:  # noqa: BLE001
            row["error"] = "Could not read this account: " + _scrub(e)
        with _lock:
            p = _PENDING.get(sid)
        if p:
            row["pending"] = {k: v for k, v in p.items() if k in ("message", "code", "url")}
        services.append(row)
    try:
        biz = business_state()
    except Exception:  # noqa: BLE001
        biz = {"name": "", "gstin": "", "address": "", "phone": "", "upi_id": "", "bank": "", "due_days": 15, "saved": False}
    return {"services": services, "business": biz, "result": dict(_LAST) if _LAST else None, "error": ""}


# ================================================================ connect / test / disconnect

def _verify_token(sid: str, tok: str) -> tuple[bool, str, bool]:
    """(ok, message, rejected). rejected = the service said the token is wrong; anything else (no network) is not a verdict."""
    import messaging
    try:
        if sid == "telegram":
            r = messaging.http(f"https://api.telegram.org/bot{tok}/getMe")
            if not r.get("ok"):
                return False, "Telegram did not accept that token.", True
            u = (r.get("result") or {}).get("username")
            return True, "Connected as @" + messaging.clean(str(u or "your bot"), 60), False
        if sid == "discord":
            r = messaging.http(messaging.Discord.BASE + "/users/@me", {"Authorization": "Bot " + tok})
            return True, "Connected as " + messaging.clean(str(r.get("username") or "your bot"), 60), False
        if sid == "slack":
            r = messaging.http(messaging.Slack.BASE + "auth.test", {"Authorization": "Bearer " + tok}, {}, form=True)
            if not r.get("ok"):
                return False, "Slack did not accept that token.", True
            return True, "Connected to " + messaging.clean(str(r.get("team") or "Slack"), 60), False
    except messaging.MessagingError as e:
        msg = _scrub(e, tok)
        rejected = bool(re.match(r"^(401|403|404)\b", msg))
        return False, (f"{messaging.LABEL[sid]} did not accept that token." if rejected else f"Could not check it: {msg}"), rejected
    raise AccountError("Unknown service")


def _result(service: str, op: str, ok: bool, message: str) -> None:
    _LAST.clear()
    _LAST.update({"service": service, "op": op, "ok": ok, "message": message, "at": time.time()})


def _connect_token(sid: str, fields: dict) -> tuple[bool, str]:
    import messaging
    tok = str(fields.get("token") or "").strip()
    if not TOKEN_RE.match(tok):
        raise AccountError("Paste the whole token (no spaces).")
    ok, msg, rejected = _verify_token(sid, tok)
    if rejected:
        return False, msg
    cfg = messaging.load_config()
    ent = cfg.setdefault(sid, {})
    ent["token"] = tok
    ent.pop("token_file", None)
    messaging.save_config(cfg)
    return True, msg if ok else "Saved. " + msg


def _connect_mail(fields: dict, save) -> tuple[bool, str]:
    import imaplib
    import mailcal
    user, pw = str(fields.get("user") or "").strip(), str(fields.get("password") or "")
    imap, smtp, caldav = (str(fields.get(k) or "").strip() for k in ("imap", "smtp", "caldav"))
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", user):
        raise AccountError("Enter your full email address.")
    if not pw.strip():
        raise AccountError("Enter the app password.")
    for h in (imap, smtp):
        if h and not HOST_RE.match(h):
            raise AccountError("A server name has letters, digits, dots and dashes only.")
    if caldav and not re.match(r"^https://\S+$", caldav):
        raise AccountError("The calendar address must start with https://")
    host = imap or mailcal.IMAP_HOSTS.get(user.split("@")[-1].lower(), "")
    if not host:
        raise AccountError(f"I don't know the mail server for {user.split('@')[-1]}. Fill in Mail server.")
    note = ""
    try:
        box = mailcal.imap_connect(host)
        try:
            box.login(user, pw)
        finally:
            try:
                box.logout()
            except Exception:  # noqa: BLE001
                pass
    except imaplib.IMAP4.error:
        return False, "The mail server did not accept that address and app password."
    except (OSError, TimeoutError) as e:
        note = " I could not reach the server to check it: " + _scrub(e, pw)
    name = mailcal.add_imap_account(user, pw, user, imap, smtp, caldav)
    try:   # the follow-up, inbox and unread-mail features read the "mail" key of config.json: set it once, never overwrite
        cur = {}
        try:
            with open(os.path.join(mailcal.config_dir(), "config.json"), encoding="utf-8-sig") as f:
                cur = json.load(f).get("mail") or {}
        except (OSError, ValueError):
            pass
        if not cur.get("user"):
            save("mail", {"user": user, "password_file": mailcal._secret_path(name), "imap": host})
    except Exception:  # noqa: BLE001
        pass
    return True, "Connected " + user + "." + note


def _cancel_sleeper(sid: str, flow_id: str):
    def sleep(sec):
        end = time.time() + sec
        while time.time() < end:
            with _lock:
                p = _PENDING.get(sid)
            if not p or p.get("id") != flow_id:
                raise RuntimeError("Sign-in cancelled")
            time.sleep(min(0.5, max(0.0, end - time.time())))
    return sleep


def _spawn(fn, sync: bool) -> None:
    if sync:
        fn()
    else:
        threading.Thread(target=fn, daemon=True, name="accounts-flow").start()


def _connect_outlook(fields: dict, emit, sync: bool) -> tuple[bool, str]:
    import mailcal
    cid = str(fields.get("client_id") or "").strip()
    if cid:
        if not CLIENT_ID_RE.match(cid):
            raise AccountError("That app id does not look right.")
        c = mailcal.load_conf()
        c["graph_client_id"] = cid
        mailcal.save_conf(c)
    try:
        flow = mailcal.start_device_flow()
    except (mailcal.NotConnected, RuntimeError) as e:
        return False, _scrub(e)
    fid = os.urandom(6).hex()
    with _lock:
        _PENDING["outlook"] = {"id": fid, "code": str(flow.get("user_code", "")), "url": str(flow.get("verification_uri", "")),
                               "message": "Open the address and type the code. Nimbus finishes by itself."}

    def finish():
        try:
            who = mailcal.finish_device_flow(flow, sleep=_cancel_sleeper("outlook", fid))
            ok, msg = True, f"Connected {who}."
        except Exception as e:  # noqa: BLE001
            ok, msg = False, _scrub(e)
        with _lock:
            mine = _PENDING.get("outlook", {}).get("id") == fid
            if mine:
                _PENDING.pop("outlook", None)
        if mine or ok:
            _result("outlook", "connect", ok, msg)
            emit("accounts_state", state())
    _spawn(finish, sync)
    return True, "Open the address shown and type the code."


def _connect_obs(fields: dict, save) -> tuple[bool, str]:
    import obs
    host = str(fields.get("host") or "").strip() or "127.0.0.1"
    port_s = str(fields.get("port") or "").strip() or str(obs.DEFAULT_PORT)
    if not HOST_RE.match(host):
        raise AccountError("The host is a name or an address like 127.0.0.1.")
    if not port_s.isdigit() or not 1 <= int(port_s) <= 65535:
        raise AccountError("The port is a number from 1 to 65535.")
    pw = str(fields.get("password") or "")
    c = obs.client()
    conf = dict(c.conf())
    conf.update(host=host, port=int(port_s))
    if pw:
        obs.set_password(pw)
    save("obs", conf)
    c.cfg = None
    return _test_obs(pw, saved=True)


def _test_obs(pw: str = "", saved: bool = False) -> tuple[bool, str]:
    import obs
    c = obs.client()
    c.disconnect()
    try:
        c.connect()
    except obs.ObsError as e:
        return False, (("Saved. " if saved else "") + _scrub(e, pw))
    except OSError as e:
        return False, _scrub(e, pw)
    c.wanted = True
    return True, "Connected to OBS" + (f" {c.version}" if c.version else "") + (f", scene {c.scene}" if c.scene else "")


def _connect_spotify(fields: dict, emit, sync: bool) -> tuple[bool, str]:
    import mediacreds
    import spotify_api
    cid = str(fields.get("client_id") or "").strip()
    if cid:
        if not CLIENT_ID_RE.match(cid):
            raise AccountError("That client id does not look right.")
        mediacreds.save("spotify", {"client_id": cid})
    try:
        spotify_api.client_id()
    except spotify_api.SpotifyError as e:
        return False, _scrub(e)
    fid = os.urandom(6).hex()
    with _lock:
        _PENDING["spotify"] = {"id": fid, "message": "Finish signing in on the Spotify page that opened in your browser."}

    def finish():
        try:
            spotify_api.login(open_browser=OPEN)
            ok, msg = True, "Spotify is connected."
        except Exception as e:  # noqa: BLE001
            ok, msg = False, _scrub(e)
        with _lock:
            mine = _PENDING.get("spotify", {}).get("id") == fid
            if mine:
                _PENDING.pop("spotify", None)
        if mine:
            _result("spotify", "connect", ok, msg)
            emit("accounts_state", state())
    _spawn(finish, sync)
    return True, "Finish signing in in your browser."


def _connect(sid: str, fields: dict, emit, save, sync: bool) -> tuple[bool, str]:
    if sid in ("telegram", "discord", "slack"):
        return _connect_token(sid, fields)
    if sid == "whatsapp":
        import messaging
        return messaging.web_up(), ("WhatsApp Web is connected through the extension." if messaging.web_up() else
                                    "Load the Nimbus extension, open web.whatsapp.com and link your phone. Then press Test.")
    if sid == "mail":
        return _connect_mail(fields, save)
    if sid == "outlook":
        return _connect_outlook(fields, emit, sync)
    if sid == "obs":
        return _connect_obs(fields, save)
    if sid == "spotify":
        return _connect_spotify(fields, emit, sync)
    raise AccountError("Unknown service")


def _test(sid: str, account: str) -> tuple[bool, str]:
    import messaging
    if sid in ("telegram", "discord", "slack"):
        tok = messaging.token(sid)
        if not tok:
            return False, "Not connected."
        ok, msg, _ = _verify_token(sid, tok)
        return ok, msg
    if sid == "whatsapp":
        up = messaging.web_up()
        return up, "WhatsApp Web is reachable through the extension." if up else "The browser extension is not connected."
    if sid in ("mail", "outlook"):
        import mailcal
        accts = mailcal.accounts()
        name = account if account in accts else next((n for n, a in accts.items() if (a.get("kind") == "graph") == (sid == "outlook")), "")
        if not name:
            return False, "Not connected."
        a = accts[name]
        try:
            if a.get("kind") == "graph":
                mailcal._graph(name, a, "GET", "/me/mailFolders/inbox?$select=totalItemCount")
                return True, f"{a.get('user') or name}: mail works" + (", calendar works" if mailcal.can_read_calendar() else "")
            box = mailcal.imap_connect(a["imap"])
            try:
                box.login(a["user"], mailcal._password(name, a))
            finally:
                try:
                    box.logout()
                except Exception:  # noqa: BLE001
                    pass
            msg = f"{a['user']}: mail works"
            if a.get("caldav"):
                try:
                    mailcal.caldav_calendar(name, a)
                    msg += ", calendar works"
                except Exception as e:  # noqa: BLE001
                    msg += ", but the calendar did not answer: " + _scrub(e)
            return True, msg
        except Exception as e:  # noqa: BLE001
            return False, "Could not sign in: " + _scrub(e)
    if sid == "obs":
        return _test_obs()
    if sid == "spotify":
        import spotify_api
        try:
            me = spotify_api.api("GET", "/me") or {}
        except spotify_api.SpotifyError as e:
            return False, _scrub(e)
        return True, "Signed in as " + str(me.get("display_name") or me.get("id") or "your account")[:60]
    raise AccountError("Unknown service")


def _disconnect(sid: str, account: str, save) -> str:
    import messaging
    if sid in ("telegram", "discord", "slack"):
        cfg = messaging.load_config()
        ent = cfg.get(sid)
        if isinstance(ent, dict):
            ent.pop("token", None)
            ent.pop("token_file", None)   # only the reference: a token file the user keeps elsewhere is not deleted
            if not ent:
                cfg.pop(sid, None)
            messaging.save_config(cfg)
        return f"{messaging.LABEL[sid]} disconnected."
    if sid == "whatsapp":
        return "WhatsApp is only the browser extension. Log out in WhatsApp Web to stop it."
    if sid in ("mail", "outlook"):
        import mailcal
        c = mailcal.load_conf()
        gone = []
        for name, a in list(c["accounts"].items()):
            if name == account or (not account and (a.get("kind") == "graph") == (sid == "outlook")):
                gone.append((name, c["accounts"].pop(name)))
        if not gone:
            raise AccountError("That account is not connected.")
        mailcal.save_conf(c)
        for name, a in gone:
            for suffix in ("", ".token"):
                try:
                    os.unlink(mailcal._secret_path(name + suffix))
                except OSError:
                    pass
            try:   # the config.json "mail" entry that this account made
                with open(os.path.join(mailcal.config_dir(), "config.json"), encoding="utf-8-sig") as f:
                    m = json.load(f).get("mail") or {}
                if m.get("user") == a.get("user"):
                    save("mail", {})
            except (OSError, ValueError):
                pass
        return "Disconnected " + ", ".join(str(a.get("user") or n) for n, a in gone) + "."
    if sid == "obs":
        import obs
        c = obs.client()
        c.wanted = False
        c.disconnect()
        conf = dict(c.conf())
        conf.pop("password_file", None)       # a password file kept elsewhere is only forgotten, never deleted
        try:
            os.unlink(os.path.join(obs.quick.CONFIG_DIR, "obs-password"))
        except OSError:
            pass
        save("obs", conf)
        return "OBS disconnected and its saved password removed."
    if sid == "spotify":
        import mediacreds
        mediacreds.save("spotify", {"access_token": None, "refresh_token": None, "expires_at": None})
        return "Spotify signed out."
    raise AccountError("Unknown service")


# ================================================================ invoice business details

def _save_business(fields: dict, save) -> str:
    import invoices
    import receivables
    v = {k: str(fields.get(k) if fields.get(k) is not None else "").strip() for k in BUSINESS_FIELDS}
    if not v["name"]:
        raise AccountError("Enter your business name.")
    v["gstin"] = v["gstin"].upper()
    if v["gstin"] and not invoices.valid_gstin(v["gstin"]):
        raise AccountError("That GSTIN is not valid.")
    if v["upi_id"] and not receivables.valid_vpa(v["upi_id"]):
        raise AccountError("A UPI id looks like name@bank.")
    try:
        days = int(v["due_days"] or 15)
    except ValueError:
        raise AccountError("Payment days is a whole number.") from None
    if not 1 <= days <= 365:
        raise AccountError("Payment days is between 1 and 365.")
    if len(v["address"]) > 300 or len(v["bank"]) > 400 or len(v["phone"]) > 24 or len(v["name"]) > 120:
        raise AccountError("One of those is too long.")
    path = invoices.seller_path()
    cur = dict(invoices.SELLER_TEMPLATE)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            cur.update(d)
    except (OSError, ValueError):
        pass
    cur.update(name=v["name"], gstin=v["gstin"], address=v["address"], phone=v["phone"], upi_id=v["upi_id"], bank=v["bank"], due_days=days)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    save("business_name", v["name"])      # the payment-chase messages read these two from config.json
    save("upi_id", v["upi_id"])
    return "Business details saved."


# ================================================================ the command

def handle(d, o: dict, emit, save, sync: bool = False) -> dict:
    """The daemon's `accounts` command. Always emits accounts_state and returns it. Never raises."""
    op = str(o.get("op") or "state")
    sid = str(o.get("service") or "")
    err = ""
    if op != "state":
        if str(o.get("source") or "local") not in LOCAL_SOURCES:
            err = "That can only be changed on this computer."
        elif op != "business_save" and sid not in BY_ID:
            err = "Unknown service."
        else:
            with _lock:
                busy = sid in _BUSY
                if not busy:
                    _BUSY.add(sid)
            if busy:
                err = "Still working on that."
            else:
                try:
                    fields = o.get("fields") if isinstance(o.get("fields"), dict) else {}
                    secrets = [str(v) for k, v in fields.items() if isinstance(v, str) and k in ("token", "password")]
                    try:
                        if op == "connect":
                            ok, msg = _connect(sid, fields, emit, save, sync)
                            _result(sid, op, ok, msg)
                        elif op == "test":
                            ok, msg = _test(sid, str(o.get("account") or ""))
                            _result(sid, op, ok, msg)
                        elif op == "disconnect":
                            if o.get("confirmed") is not True:
                                raise AccountError("Confirm before disconnecting.")
                            msg = _disconnect(sid, str(o.get("account") or ""), save)
                            with _lock:
                                _PENDING.pop(sid, None)
                            _result(sid, op, True, msg)
                        elif op == "cancel":
                            with _lock:
                                _PENDING.pop(sid, None)
                            _result(sid, op, True, "Cancelled.")
                        elif op == "business_save":
                            _result("business", op, True, _save_business(fields, save))
                        else:
                            err = "Unknown request."
                    except AccountError as e:
                        err = str(e)
                        _result(sid or "business", op, False, err)
                    except Exception as e:  # noqa: BLE001
                        err = "That didn't work: " + _scrub(e, *secrets)
                        _result(sid or "business", op, False, err)
                finally:
                    with _lock:
                        _BUSY.discard(sid)
    st = state()
    st["error"] = err
    emit("accounts_state", st)
    return st
