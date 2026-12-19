#!/usr/bin/env python3
"""Daemon-side peer for the extension tests: speaks bridge_auth.py (the real module) over JSON lines on stdin/stdout.
Run as `python3 -I bridge_peer.py`. Commands: init, pairing_start, challenge, respond, seal, open, canon, mint_pay."""
import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
sys.path.insert(0, ROOT)
import bridge_auth  # noqa: E402

state = {}


def handle(c):
    cmd = c["cmd"]
    if cmd == "init":
        d = tempfile.mkdtemp(prefix="nimbus-peer-")
        st = bridge_auth.Store(d)
        if c.get("token"):
            bridge_auth._write_private(st.token_path, c["token"].encode())
        state["auth"] = bridge_auth.Authenticator(st)
        for p in c.get("pins", []):
            st.pin(p)
        return {"token": st.token()}
    a = state["auth"]
    if cmd == "pairing_start":
        return {"code": a.pairing.start()}
    if cmd == "challenge":
        nd, msg = a.challenge()
        state["nd"] = nd
        return {"msg": msg}
    if cmd == "respond":
        try:
            out, ch, ext = a.respond(c["origin"], state["nd"], c["reply"])
        except bridge_auth.AuthError as e:
            return {"error": str(e)}
        state["ch"] = ch
        return {"msg": out}
    if cmd == "seal":
        return {"frame": state["ch"].seal(c["m"])}
    if cmd == "open":
        try:
            return {"m": state["ch"].open(c["frame"])}
        except bridge_auth.AuthError as e:
            return {"error": str(e)}
    if cmd == "canon":
        return {"text": bridge_auth.canonical(c["obj"])}
    if cmd == "mint_pay":
        b = base64.urlsafe_b64encode(json.dumps(c["payload"], separators=(",", ":")).encode()).rstrip(b"=").decode()
        mac = hmac.new(state["ch"].key, ("pay1|" + b).encode(), hashlib.sha256).hexdigest()
        return {"token": "v1." + b + "." + mac}
    return {"error": "unknown cmd"}


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        out = handle(json.loads(line))
    except Exception as e:  # noqa: BLE001
        out = {"error": "peer: " + repr(e)}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
