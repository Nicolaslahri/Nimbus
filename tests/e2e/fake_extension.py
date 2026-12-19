# SPDX-License-Identifier: MIT
"""A test double for the browser extension, speaking the real bridge protocol (bridge_auth) over a real socket to a
real nimbusd.Bridge. It serves the mock shop's pages and, for wallet fills, plays the extension plus the Native
Messaging host: it asks the real wallet service to release the value for the page's REAL origin and puts it in the
page. The value never goes back over the bridge."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time

import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(__file__), "..", ".."))
_sys.path.insert(0, _os.path.dirname(__file__))
import bridge_auth  # noqa: E402
import mockshop  # noqa: E402


def ws_connect(port: int, origin: str, host: str = "127.0.0.1", path: str = "/hands", timeout: float = 5.0):
    s = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
               + (f"Origin: {origin}\r\n" if origin is not None else "") + "\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:   # byte by byte: the first frame may follow the headers in the same packet
        chunk = s.recv(1)
        if not chunk:
            break
        head += chunk
    return s, head


def send_frame(s: socket.socket, data: bytes, op: int = 1) -> None:
    n = len(data)
    mask = os.urandom(4)
    head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
                                 if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
    s.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))


def recv_frame(s: socket.socket) -> tuple[int, bytes]:
    def exact(n):
        b = b""
        while len(b) < n:
            c = s.recv(n - len(b))
            if not c:
                raise ConnectionError
            b += c
        return b
    b0, b1 = exact(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", exact(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", exact(8))[0]
    return b0 & 0x0F, exact(n)


class FakeExtension:
    def __init__(self, port: int, ext_id: str, shop: mockshop.MockShop, token: str | None = None,
                 wallet_host=None) -> None:
        self.port, self.ext_id, self.shop, self.token = port, ext_id, shop, token
        self.origin = f"chrome-extension://{ext_id}"
        self.wallet_host = wallet_host   # a WalletClient with the host token (the Native Messaging host's role)
        self.sock = None
        self.ch: bridge_auth.Channel | None = None
        self.ops: list[str] = []
        self.stop = False
        self.refuse_daemon = False
        self.tickets: set = set()
        self.enforce_tickets = True
        self.used_tokens: set = set()
        self.click_requests: list = []
        self.requests: list[str] = []   # every request the daemon sent (for the leak sweep)
        self.replies: list[str] = []    # every reply this extension sent back (not counting 'state', see below)
        self.state_replies: list[str] = []   # 'state' replies deliberately echo a filled value (a naive extension): the daemon must mask them

    # -------------------------------------------------------------- handshake (extension side)
    def connect(self, pair_code: str | None = None) -> str:
        s, head = ws_connect(self.port, self.origin)
        if b" 101 " not in head.split(b"\r\n")[0] + b" ":
            s.close()
            raise ConnectionRefusedError(head.split(b"\r\n")[0].decode())
        op, payload = recv_frame(s)
        chal = json.loads(payload)
        nd = chal["nonce"]
        ne = os.urandom(16).hex()
        if pair_code is not None:
            send_frame(s, json.dumps({"auth": "pair", "ext": self.ext_id, "nonce": ne, "code": pair_code}).encode())
        else:
            send_frame(s, json.dumps({"auth": "hello", "ext": self.ext_id, "nonce": ne,
                                      "proof": bridge_auth.ext_proof(self.token, nd, ne, self.ext_id)}).encode())
        op, payload = recv_frame(s)
        reply = json.loads(payload)
        if reply.get("auth") == "denied":
            s.close()
            raise PermissionError(reply.get("reason"))
        token = reply.get("token") or self.token
        # The extension must verify the daemon before it does anything else.
        if not bridge_auth.verify_daemon_proof(token, nd, ne, self.ext_id, reply.get("proof")):
            s.close()
            raise PermissionError("daemon proof invalid")
        self.token = token
        self.ch = bridge_auth.Channel(bridge_auth.session_key(token, nd, ne, self.ext_id), "e2d", "d2e")
        self.sock = s
        threading.Thread(target=self._loop, daemon=True).start()
        return token

    def say(self, msg: dict) -> None:
        send_frame(self.sock, json.dumps(self.ch.seal(msg)).encode())

    def _loop(self) -> None:
        s = self.sock
        s.settimeout(None)
        try:
            while not self.stop:
                op, payload = recv_frame(s)
                if op == 8:
                    break
                if op != 1:
                    continue
                try:
                    req = self.ch.open(json.loads(payload))
                except bridge_auth.AuthError:
                    break
                self.requests.append(json.dumps(req))
                try:
                    reply = {"id": req["id"], "ok": True, "data": self.handle(req)}
                except Exception as e:  # noqa: BLE001
                    reply = {"id": req["id"], "ok": False, "error": str(e)}
                (self.state_replies if req["op"] == "state" else self.replies).append(json.dumps(reply))
                send_frame(self.sock, json.dumps(self.ch.seal(reply)).encode())
        except (OSError, ConnectionError, ValueError):
            pass

    def close(self) -> None:
        self.stop = True
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------------------------------------- ops
    def refuse(self, reason: str, **extra) -> dict:
        return {"ok": False, "refused": True, "reason": reason, **extra}

    def gate(self, req) -> "dict | None":
        """What NimbusWallet.broker.gateTab does: the tab must be https and at an origin the daemon sent the user to."""
        if req.get("tab") != 7:
            return self.refuse("tab_gone")
        origin = mockshop_origin(self.shop.url)
        if not origin.startswith("https://"):
            return self.refuse("not_https")
        if self.enforce_tickets and origin not in self.tickets:
            return self.refuse("no_ticket")
        return None

    def handle(self, req: dict):
        op = req["op"]
        self.ops.append(op)
        sh = self.shop
        if op == "state":
            els = [{"n": 1, "role": "textbox", "name": "Password", "type": "password", "autocomplete": "current-password",
                    "value": self.shop.filled.get("password", "")},
                   {"n": 2, "role": "textbox", "name": "Search", "type": "search", "value": ""},
                   {"n": 3, "role": "button", "name": "Place order", "type": "submit"},
                   {"n": 4, "role": "button", "name": "Proceed to checkout"},
                   {"n": 5, "role": "textbox", "name": "Card number", "autocomplete": "cc-number",
                    "value": self.shop.filled.get("cc-number", "")}]
            return {"url": sh.url, "title": "Mock Shop", "tabs": [{"id": 7, "active": True, "title": "Mock Shop"}],
                    "page": {"elements": els, "scrollY": 0, "height": 900, "viewport": [1000, 800], "visible_text": sh.html()[:200]}}
        if op == "navigate":
            for o in req.get("ticket_origins") or []:
                self.tickets.add(o)
            return {"url": req.get("url"), "tab": 7}
        if op == "wallet.ticket":
            for o in req.get("origins") or []:
                self.tickets.add(o)
            return {"ok": True}
        if op == "click":                              # the ordinary click: it presses whatever it is told to (the daemon must not)
            ctl = {3: "place-order", 4: "continue"}.get(req.get("n"), "other")
            return sh.press(ctl)
        if op == "click_selector":
            return sh.press("place-order") if "order" in str(req.get("selector")) else sh.press("other")
        if op == "shop.read_cart":
            g = self.gate(req)
            return g or {"ok": True, "tab": 7, "frame": 0, "cart": mockshop.read_cart(sh)}
        if op == "shop.find_pay_control":
            g = self.gate(req)
            if g:
                return g
            ctls = [{"id": "pc1", "kind": "final_pay", "label": "Place order", "visible": True, "enabled": True, "mismatch": False},
                    {"id": "pc2", "kind": "proceed", "label": "Proceed to checkout", "visible": True, "enabled": True, "mismatch": False}]
            return {"ok": True, "tab": 7, "frame": 0, "origin": mockshop_origin(sh.url), "controls": ctls, "pay_id": "pc1",
                    "ambiguous": False, "suspicious": False}
        if op == "shop.click_classified":
            g = self.gate(req)
            if g:
                return g
            self.click_requests.append(req)
            ok, why = bridge_auth.verify_pay_token(req.get("pay_token"), self.ch.key, tab=req.get("tab"), frame=req.get("frame", 0),
                                                   origin=mockshop_origin(sh.url), total_paise=None, seen=self.used_tokens)
            if not ok:
                return self.refuse(why)
            if req.get("control_id") != "pc1":
                return self.refuse("control_gone")
            seen = mockshop.read_cart(sh)["total_paise"]
            if seen != req.get("total_paise"):
                return self.refuse("total_changed", seen_paise=seen)
            out = sh.press("place-order")
            return {"ok": True, "label": out["clicked"], "origin": mockshop_origin(sh.url)}
        if op == "wallet.fill":
            g = self.gate(req)
            if g:
                return g
            origin = mockshop_origin(sh.url)
            try:
                out = self.wallet_host.call("release_fill", nonce=req["nonce"], origin=origin, frame_url=sh.url, role=req["role"],
                                            tab=req.get("tab"), frame=req.get("frame"))
            except Exception as e:  # noqa: BLE001
                return self.refuse(getattr(e, "reason", None) or getattr(e, "code", "native_error"), origin=origin)
            sh.filled[req["role"]] = out["value"]   # into the page, never back over the bridge
            return {"ok": True, "role": req["role"], "origin": origin, "frame": req.get("frame", 0)}
        raise ValueError("unknown op " + op)


def mockshop_origin(url: str) -> str:
    import re
    return re.match(r"(https://[^/]+)", url).group(1)
