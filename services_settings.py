"""Settings > Integrations > Services: connect, test, disconnect and status for Home Assistant, Jellyfin and Plex.

Thin layer over the code that already stores the credentials (homeassistant.json, media-credentials.json). A token
arrives from the settings window, goes straight into the private file and is never returned, logged or put in a
message: `state()` only says whether one is saved.
"""
from __future__ import annotations

import json
import re

import homeassistant
import homemedia
import mediacreds

KINDS = ("homeassistant", "jellyfin", "plex")
_DEFAULT_PORT = {"jellyfin": "8096", "plex": "32400"}
_SECRET_FIELD = {"jellyfin": "api_key", "plex": "token"}
_NAMES = {"homeassistant": "Home Assistant", "jellyfin": "Jellyfin", "plex": "Plex"}


class ServiceError(Exception):
    """Spoken to the user; never carries a secret."""


def normalize_url(kind: str, text: str) -> str:
    if kind == "homeassistant":
        return homeassistant.normalize_url(text)
    u = (text or "").strip().strip("<>\"' ").rstrip("/")
    if not u:
        raise ValueError(f"I need the address of {_NAMES[kind]}, like http://192.168.0.62:{_DEFAULT_PORT[kind]}")
    if "://" not in u:
        u = "http://" + u
    m = re.match(r"^(https?)://([^/\s:@]+)(?::(\d{1,5}))?(/[^\s]*)?$", u, re.I)
    if not m:
        raise ValueError(f"that does not look like an address. Try http://192.168.0.62:{_DEFAULT_PORT[kind]}")
    scheme, host, port, path = m.group(1).lower(), m.group(2), m.group(3), (m.group(4) or "").rstrip("/")
    if not port and scheme == "http":
        port = _DEFAULT_PORT[kind]
    return f"{scheme}://{host}" + (f":{port}" if port else "") + path


def _check_secret(kind: str, text: str) -> str:
    if kind == "homeassistant":
        return homeassistant.check_token(text)
    t = (text or "").strip().strip("\"' ")
    if not re.fullmatch(r"\S{8,}", t):
        raise ValueError("that does not look like a key (a long string without spaces)")
    return t


def _url_and_secret(kind: str) -> tuple[str, bool]:
    if kind == "homeassistant":
        c = homeassistant.load_config()
        return str(c.get("url") or ""), bool(c.get("token"))
    c = mediacreds.get(kind)
    return str(c.get("url") or ""), bool(c.get(_SECRET_FIELD[kind]))


def state() -> list[dict]:
    """[{id, kind, name, url, has_secret, status, detail}] for the services that have anything saved."""
    out = []
    for kind in KINDS:
        url, has = _url_and_secret(kind)
        if url or has:
            out.append({"id": kind, "kind": kind, "name": _NAMES[kind], "url": url, "has_secret": has,
                        "status": "idle" if has and url else "needs_secret", "detail": ""})
    return out


def set_service(kind: str, patch: dict) -> str:
    """patch: {url?, secret?, clear_secret?}. Returns a short message; raises ServiceError."""
    if kind not in KINDS:
        raise ServiceError("Unknown service.")
    patch = patch if isinstance(patch, dict) else {}
    try:
        url = normalize_url(kind, str(patch["url"])) if patch.get("url") not in (None, "") else None
        secret = _check_secret(kind, str(patch["secret"])) if patch.get("secret") not in (None, "") else None
    except ValueError as e:
        raise ServiceError(str(e)) from None
    clear = patch.get("clear_secret") is True
    if kind == "homeassistant":
        if clear:
            cfg = homeassistant.load_config()
            cfg.pop("token", None)
            homeassistant._write_private(homeassistant._cfg_path(), json.dumps(cfg, indent=2))
        if url is not None or secret is not None:
            homeassistant.save_config(url=url, token=secret)
    else:
        fields: dict = {}
        if url is not None:
            fields["url"] = url
        if secret is not None:
            fields[_SECRET_FIELD[kind]] = secret
        elif clear:
            fields[_SECRET_FIELD[kind]] = None
        if fields:
            mediacreds.save(kind, fields)
    return f"Saved {_NAMES[kind]}."


def test(kind: str) -> str:
    """Ask the server who it is. Returns a message; raises ServiceError."""
    if kind not in KINDS:
        raise ServiceError("Unknown service.")
    try:
        if kind == "homeassistant":
            if not homeassistant.configured():
                raise ServiceError("Add the address and the access token first.")
            return f"Connected to {homeassistant.test_connection()}."
        if kind == "jellyfin":
            j = homemedia.Jellyfin.from_creds()
            info = j.get("/System/Info") or {}
            return f"Connected to {info.get('ServerName') or 'Jellyfin'}."
        p = homemedia.Plex.from_creds()
        info = (p.get("/") or {}).get("MediaContainer") or {}
        return f"Connected to {info.get('friendlyName') or 'Plex'}."
    except (homeassistant.HAError, homemedia.HomeMediaError) as e:
        raise ServiceError(homeassistant.redact(str(e))) from None


def remove(kind: str) -> str:
    if kind not in KINDS:
        raise ServiceError("Unknown service.")
    if kind == "homeassistant":
        homeassistant.disconnect()
    else:
        mediacreds.forget(kind)
    return f"Disconnected {_NAMES[kind]}."


def handle(cmd: str, o: dict) -> tuple[dict, list[dict]]:
    """One settings command -> (event {ok,message,id}, fresh state). Never raises."""
    kind = str(o.get("id", "")).strip().lower()
    try:
        if cmd == "service_set":
            msg = set_service(kind, o.get("patch"))
            url, has = _url_and_secret(kind)
            if url and has:   # a complete set of details: check it right away
                try:
                    msg = test(kind)
                except ServiceError as e:
                    return {"ok": False, "message": str(e), "id": kind}, state()
            ev = {"ok": True, "message": msg, "id": kind}
        elif cmd == "service_test":
            ev = {"ok": True, "message": test(kind), "id": kind}
        elif cmd == "service_remove":
            ev = {"ok": True, "message": remove(kind), "id": kind}
        else:
            ev = {"ok": True, "message": "", "id": ""}
    except ServiceError as e:
        ev = {"ok": False, "message": str(e), "id": kind}
    except Exception as e:  # noqa: BLE001
        ev = {"ok": False, "message": f"That did not work ({type(e).__name__}).", "id": kind}
    return ev, state()
