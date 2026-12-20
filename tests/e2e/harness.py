# SPDX-License-Identifier: MIT
"""Shared setup for the end-to-end tests: a real wallet service (unix socket, tokens, local vault with canary
secrets), a real nimbusd Bridge with the authenticated protocol, a fake extension on it, the mock shop, and a Task
wired to a Daemon stand-in. Nothing here touches a real vault, shop, browser, or the user's Nimbus."""
from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(__file__))

import bridge_auth  # noqa: E402
import nimbus_bridge  # noqa: E402
import nimbusd  # noqa: E402
from wallet import redact  # noqa: E402
from wallet import service as svcmod  # noqa: E402
from wallet.audit import AuditLog  # noqa: E402
from wallet.backends.local import KdfParams, LocalVault  # noqa: E402
from wallet.config import Settings, save_settings  # noqa: E402
from wallet.keystore import Keystore  # noqa: E402
from tests.fake_keyring import FakeKeyring  # noqa: E402
from wallet import service as _wallet_service  # noqa: E402
from wallet.service import WalletClient, WalletService, write_tokens  # noqa: E402

# one entry point for both transports (unix socket, loopback TCP on Windows); older trees only have serve_unix
serve = getattr(_wallet_service, "serve", None) or _wallet_service.serve_unix

import fake_extension  # noqa: E402
import mockshop  # noqa: E402

MASTER = "CANARY-master-Zx81!qpw"
PW = "CANARY-login-pw-7f3a9c!x"
CARD = "4111111111111111"
UPI = "canary.user@okhdfc"
PHONE = "9876543210"
ADDR_LINE = "CANARY Lane 12B"
CANARIES = (MASTER, PW, CARD, UPI, ADDR_LINE)
EXT_ID = "a" * 32
SHOP = "https://shop.test"


class Capture(io.StringIO):
    """Stands in for stdout: every emit() line lands here."""

    def lines(self) -> list[dict]:
        out = []
        for ln in self.getvalue().splitlines():
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class E2E(unittest.TestCase):
    hostile = False
    allowlist: list = []

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nimbus-e2e-")
        self.addCleanup(self.tmp.cleanup)
        t = self.tmp.name
        os.makedirs(os.path.join(t, "cfg"), exist_ok=True)
        env = mock.patch.dict(os.environ, {"NIMBUS_WALLET_DIR": os.path.join(t, "w"), "NIMBUS_WALLET_RUNTIME": os.path.join(t, "r")})
        env.start()
        self.addCleanup(env.stop)
        self.log = os.path.join(t, "nimbus.log")
        for name, val in (("LOG", self.log), ("CONFIG", os.path.join(t, "cfg", "config.json"))):
            p = mock.patch.object(nimbusd, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.out = Capture()
        p = mock.patch.object(sys, "stdout", self.out)
        p.start()
        self.addCleanup(p.stop)
        save_settings(Settings(per_order_limit=1000.0, per_day_limit=3000.0, merchant_allowlist=list(self.allowlist)))

        # ---- the real wallet service on a unix socket (loopback TCP on Windows)
        self.audit = AuditLog(os.path.join(t, "audit.jsonl"))
        vault = LocalVault(os.path.join(t, "vault.json"), keystore=Keystore(FakeKeyring()), kdf=KdfParams.minimum())
        self.svc = WalletService(vault, Settings(), self.audit)
        self.addCleanup(redact.clear_registry)
        self.ui("create_vault", password=MASTER)
        self.ui("put_item", handle="login:shop", fields={"username": "nick@example.com", "password": PW}, origins=[SHOP], label="Shop")
        self.ui("put_item", handle="card:hdfc", fields={"number": CARD, "exp": "12/30", "name": "Nick L"}, origins=[SHOP],
                payment_iframe_origins=["https://pay.test"])
        self.ui("put_item", handle="upi:primary", fields={"upi_id": UPI}, origins=[SHOP])
        self.ui("put_item", handle="addr:home", fields={"line1": ADDR_LINE, "city": "Pune", "postal": "411001", "phone": PHONE},
                origins=[SHOP], label="Home")
        write_tokens(self.svc)
        self.srv, self.thread = serve(self.svc)
        self.addCleanup(self._stop_srv)
        self.host = WalletClient(self.svc.tokens["host"])

        # ---- the shop, the bridge, the extension
        self.shop = mockshop.MockShop(hostile=self.hostile)
        self.port = free_port()
        self.bridge = nimbusd.Bridge(self.port, token=nimbus_bridge.new_token())
        self.addCleanup(self._close_bridge)
        for _ in range(100):
            if bridge_auth.port_in_use(self.port):
                break
            time.sleep(0.02)
        self.ext = fake_extension.FakeExtension(self.port, EXT_ID, self.shop, wallet_host=self.host)
        self.addCleanup(self.ext.close)
        self.ext.tickets.add(SHOP)   # the user's request sent the browser there (a navigation ticket)
        self.ext.connect(pair_code=self.bridge.start_pairing())
        for _ in range(100):
            if self.bridge.up:
                break
            time.sleep(0.02)
        self.assertTrue(self.bridge.up)

        # ---- the daemon stand-in and a task
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.bridge, d.wallet = self.bridge, nimbusd.WalletLink()
        d.pay_approvals = nimbusd.PayApprovals()
        d.ledger = nimbusd.DayLedger(os.path.join(t, "cfg", "direct-orders.json"))
        d.shop = nimbusd.ShopLink(d)
        d.cfg, d.task = {}, None
        d.screen = types.SimpleNamespace()
        self.d = d
        self.task = nimbusd.Task(d, "order milk", True)
        self.task.dry = False
        self.task.tab_id = 7
        self.task.page_url = SHOP + "/checkout"
        self.task.page = self.ext.handle({"op": "state"})["page"]      # what page_note would have read

    # ------------------------------------------------------------------ plumbing
    def _stop_srv(self):
        try:
            self.srv.close()
        except OSError:
            pass

    def _close_bridge(self):
        try:
            self.bridge.close()
        except Exception:  # noqa: BLE001
            pass

    def rpc(self, who, method, **params):
        return self.svc.handle_request({"id": 1, "token": self.svc.tokens[who], "method": method, "params": params})

    def ui(self, method, **p):
        r = self.rpc("ui", method, **p)
        self.assertTrue(r["ok"], r)
        return r["result"]

    def cards(self) -> list[dict]:
        return [l["data"] for l in self.out.lines() if l.get("ev") == "confirm_card"]

    def answer_cards(self, yes=True, source="local", good_hash=True, on_card=None, timeout=8.0):
        """A scripted user: answers every confirm card that appears (the pay card, then any extra-confirm card)."""
        done = threading.Event()
        seen: list[str] = []

        def run():
            t0 = time.time()
            while time.time() - t0 < timeout:
                for c in self.cards():
                    if c["id"] in seen:
                        continue
                    seen.append(c["id"])
                    if on_card:
                        on_card(c)
                    self.task.answer_confirm(c["id"], yes, source, c["cart_hash"] if good_hash else "sha256:forged")
                time.sleep(0.02)
            done.set()
        threading.Thread(target=run, daemon=True).start()
        return done

    def audit_actions(self) -> list[str]:
        return [e["action"] for e in self.audit.tail(200)]

    def refused(self) -> list:
        """Audit entries where the daemon recorded a refusal (outcome=refused)."""
        return [e for e in self.audit.tail(200) if e.get("outcome") == "refused"]

    def click_pay(self):
        return self.task.act({"do": "web_click", "n": 3}, [])

    def cart_two_milks(self):
        self.shop.search_add("milk", 2)
        self.shop.go_checkout()
