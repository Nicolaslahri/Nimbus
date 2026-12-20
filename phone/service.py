"""The composition root of phone access: builds every part, wires them together and owns their lifetime.

nimbusd holds one `PhoneService` (through bridge.Phone). Nothing here runs unless phone access is on. When it is:

    registry + secret + Authenticator + PairingManager   who may talk (phone/devices.py, auth.py, pairing.py)
    GatewayAuth                                          adapts those to the duck-typed auth the Gateway wants
    Approvals                                            confirm and review answers, with the signature rule for extreme ones
    ShareService, QuickActions, AudioIngest              what a phone can send
    ScreenManager                                        opt-in screen view with the PC-side light
    Notifier                                             notifications (Web Push or the user's own ntfy)
    PhoneApi                                             the daemon_api the Gateway calls: frames in, frames out, /api/* routes
    Gateway                                              loopback + tailnet server (phone/gateway.py)

Events to the bar: phone_pair_card, phone_devices, phone_indicator (see windows/phone_ui.py), and a normal `confirm`
card for a screen-view request. That card is marked pc_only, which keeps it out of every phone hook, so a phone can
never approve its own screen request.
"""
from __future__ import annotations

import logging
import os
import threading
import time

from . import audio as audiomod
from . import approvals as approvalsmod
from . import auth as authmod
from . import consent
from . import devices as devicesmod
from . import filter as pfilter
from . import gateway as gatewaymod
from . import ntfy as ntfymod
from . import pairing as pairingmod
from . import push as pushmod
from . import qr
from . import quick_actions as quickmod
from . import reach as reachmod
from . import screen as screenmod
from . import share as sharemod

log = logging.getLogger("nimbus.phone")

SETTING_KEYS = ("enabled", "allow_lan", "push")      # kept in settings.json; screen_view lives in consent.py
SCREEN_PREFIX = "screen:"


def now_ms() -> int:
    return int(time.time() * 1000)


# ================================================================ auth adapter

class GatewayAuth:
    """Adapts Authenticator + registry + pairing to what the Gateway calls. Every refusal is None/False: no oracle."""

    def __init__(self, registry, authenticator, pairing) -> None:
        self.registry, self.au, self.pairing = registry, authenticator, pairing

    def verify_request(self, method, target, headers, body, ip):
        try:
            return self.au.verify_request(method, target, headers.get("authorization", ""), body, ip=ip)["id"]
        except authmod.AuthError:
            return None

    def issue_ticket(self, device_id):
        return self.au.issue_ticket(device_id)

    def redeem_ticket(self, ticket, ip):
        try:
            return self.au.redeem_ticket(ticket, ip=ip)["id"]
        except authmod.AuthError:
            return None

    def verify_challenge(self, device_id, nonce, sig):
        dev = self.registry.get(device_id)
        return bool(dev and authmod.verify_ecdsa(dev["pub_raw"], authmod.canonical_challenge(device_id, nonce), sig))

    def is_active(self, device_id):
        return self.registry.get(device_id) is not None

    def devices(self):
        return self.registry.list()

    def handle_pair(self, method, path, body, ip):
        p = path.rstrip("/")
        try:
            if method == "POST" and p == "/pair":
                return 200, self.pairing.submit(body.get("secret"), body.get("pub"), body.get("name"), body.get("proof"))
            if method == "POST" and p == "/pair/status":
                return 200, self.pairing.status(body.get("request_id"), body.get("poll_token"))
        except pairingmod.PairingError as e:
            return 403, {"error": e.code}
        return 404, {"error": "not_found"}


# ================================================================ the daemon_api the gateway calls

class PhoneApi:
    def __init__(self, svc: "PhoneService") -> None:
        self.svc = svc
        self.gateway = None

    # frames from a phone
    def on_frame(self, device_id, frame, reply):
        s = self.svc
        dev = s.registry.get(device_id)
        if dev is None:
            return
        t = frame.get("t")
        if t == "confirm_answer":
            reply(s.approvals.answer_confirm(dev, frame).frame())
        elif t == "review_answer":
            reply(s.approvals.answer_review(dev, frame).frame())
        elif t in ("task", "cancel", "quick"):
            reply(s.bridge.handle(frame, device=dev["name"]))
        elif t == "ping":
            reply({"t": "pong", "now_ms": now_ms()})
        elif isinstance(t, str) and t.startswith("audio_"):
            s.audio.handle(device_id, frame)
        elif isinstance(t, str) and t.startswith("screen_"):
            s.screen.handle(device_id, dev["name"], frame)

    def replay(self, last_seq):
        return self.svc.bridge.ring.since(last_seq)

    def snapshot(self):
        return [self.svc.bridge.snapshot(), self.svc.approvals.snapshot()]

    def on_connect(self, device_id):
        # live frames already reach this socket: the bridge calls the gateway's broadcast for every frame it publishes
        self.svc.refresh_devices()

    def on_disconnect(self, device_id):
        s = self.svc
        s.audio.drop_device(device_id)
        s.screen.on_disconnect(device_id)
        s.refresh_devices()

    # /api/* beyond ping, ws-ticket and devices
    def handle_api(self, device_id, req):
        s = self.svc
        p = req.path
        if p.startswith("/api/share"):
            return s.share.handle_request(device_id, req)
        if p.startswith("/api/quick"):
            return s.quick.handle_request(device_id, req)
        if p.startswith("/api/push"):
            body = {}
            if req.body:
                try:
                    import json
                    body = json.loads(req.body.decode("utf-8"))
                except ValueError:
                    return 400, {"ok": False, "error": "bad json"}
            return s.notifier.handle_api(req.method, p, device_id, body, req.header("user-agent"))
        if p == "/api/audio":
            return 404, {"error": "not_found"}  # audio travels over the socket
        return 404, {"error": "not_found"}


# ================================================================ the service

class PhoneService:
    def __init__(self, daemon, bridge, emit, cfg: dict | None = None, state_dir: str | None = None,
                 gateway_kw: dict | None = None, transcriber=None, capturer=None, push_transport=None) -> None:
        self.daemon, self.bridge, self.emit = daemon, bridge, emit
        self.cfg = dict(cfg or {})
        self.state_dir = state_dir or gatewaymod.default_state_dir()
        self.gateway_kw = dict(gateway_kw or {})
        self._transcriber, self._capturer, self._push_transport = transcriber, capturer, push_transport
        self._lock = threading.RLock()
        self.gateway: gatewaymod.Gateway | None = None
        self.running = False
        self._pair_url = ""
        self._pair_path = ""
        self._reach_snap: dict | None = None      # last answer of phone/reach.py: which path the QR uses
        self.reach_ctx = None                       # tests inject an installer.testing.FakeCtx
        self.reach_read = reachmod._read            # file reader seam for the same
        self._pair_qr: list[str] = []
        self._pair_total = 0
        self._pair_expires_ms = 0
        self.settings = self._load_settings()
        self.registry = self.secret = self.authn = self.pairing = self.gauth = self.approvals = None
        self.api = PhoneApi(self)
        self.share = self.quick = self.audio = self.screen = self.notifier = None

    def _private_dir(self) -> None:
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass

    def _prepare(self) -> None:
        """Create the key material and registries. Called by start() only: while phone access is off nothing is
        written to disk (not even a server secret)."""
        if self.registry is not None:
            return
        self._private_dir()
        self.registry = devicesmod.DeviceRegistry(os.path.join(self.state_dir, "devices.json"))
        self.secret = authmod.ServerSecret(os.path.join(self.state_dir, "server_secret"))
        self.authn = authmod.Authenticator(self.registry, self.secret.key)
        self.pairing = pairingmod.PairingManager(self.registry)
        self.gauth = GatewayAuth(self.registry, self.authn, self.pairing)
        self.approvals = approvalsmod.Approvals(self.authn, self._confirm_sink, self._review_sink)
        self.registry.on_revoke(self._on_revoke)
        self.pairing.on_event(self._on_pair_event)

    # ------------------------------------------------------------------ settings (persisted next to the keys)
    def _settings_path(self) -> str:
        return os.path.join(self.state_dir, "settings.json")

    def _load_settings(self) -> dict:
        import json
        try:
            with open(self._settings_path(), encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        return {k: raw[k] for k in SETTING_KEYS if isinstance(raw.get(k), bool)}

    def _save_settings(self) -> None:
        import json
        self._private_dir()
        tmp = self._settings_path() + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.settings, f)
        os.replace(tmp, self._settings_path())

    def effective(self, key: str) -> bool:
        """A switch the user flipped wins; else the config's literal true; else off."""
        if key in self.settings:
            return self.settings[key] is True
        if key == "push":
            return isinstance(self.cfg.get("push"), dict) and self.cfg["push"].get("enabled") is True
        return self.cfg.get(key) is True

    def gateway_cfg(self) -> dict:
        c = dict(self.cfg)
        c["enabled"] = True
        c["allow_lan"] = self.effective("allow_lan")
        return c

    # ------------------------------------------------------------------ parts that need the gateway
    def _build_parts(self) -> None:
        send = self.send_to
        submit = sharemod.bridge_submit(self.bridge)
        self.bridge.attach_roots = [os.path.realpath(r) for r in list(self.bridge.attach_roots)] + [
            os.path.realpath(sharemod.quarantine_dir(os.path.join(self.state_dir, "share")))]
        self.share = sharemod.ShareService(submit, folder=os.path.join(self.state_dir, "share"),
                                           notify=lambda device, data: self.send_to(device, dict(data, t="share_waiting")))
        self.quick = quickmod.QuickActions(submit, folder=os.path.join(self.state_dir, "quick"))
        audio_dir = os.path.join(self.state_dir, "audio")
        os.makedirs(audio_dir, mode=0o700, exist_ok=True)
        self.audio = audiomod.AudioIngest(self._audio_task, send, transcriber=self._transcriber,
                                          language=str(self.cfg.get("language") or ""), root=audio_dir,
                                          on_state=self._audio_state)
        self.screen = screenmod.ScreenManager(send, self._screen_emit, capturer=self._capturer)
        pc = self.cfg.get("push") if isinstance(self.cfg.get("push"), dict) else {}
        pc = dict(pc, enabled=self.effective("push"))
        try:
            publisher = ntfymod.NtfyPublisher.from_config(pc.get("ntfy"))
        except ntfymod.NtfyConfigError:
            publisher = None  # a bad ntfy setting means no ntfy, never a default server
        self.notifier = pushmod.Notifier(state_dir=self.state_dir, config=pc, transport=self._push_transport,
                                         ntfy_publisher=publisher, foreground=lambda: set())

    def send_to(self, device_id: str, frame: dict) -> bool:
        gw = self.gateway
        return bool(gw and gw.send_to(device_id, frame))

    def _audio_task(self, text, source="phone", device=None):
        ack = self.bridge._cmd_task({}, device, False, text=text)  # noqa: SLF001 (same path as typing)
        if not ack.get("ok") and device:
            self.send_to(device, {"t": "audio_error", "id": "", "message":
                                  "Nimbus is busy with another task." if ack.get("error") == "busy" else "Nimbus could not start that."})
        return ack.get("ok")

    def _audio_state(self, device, state):
        if state == "listening":
            self.bridge.set_phase("listening")
        elif state == "idle" and self.bridge.phase == "listening":
            self.bridge.set_phase("idle")

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> bool:
        """Start listening. Idempotent. Raises nothing the daemon cannot survive: returns False on failure."""
        with self._lock:
            if self.running:
                return True
            try:
                self._prepare()
                if self.share is None:
                    self._build_parts()
                gw = gatewaymod.Gateway(self.api, self.gauth, self.gateway_cfg(), state_dir=self.state_dir, **self.gateway_kw)
                self.api.gateway = gw
                gw.start()
                if self._fanout not in self.bridge.on_publish:
                    self.bridge.on_publish.append(self._fanout)
            except Exception:  # noqa: BLE001
                log.exception("phone gateway did not start")
                self.gateway = None
                return False
            self.gateway = gw
            self.running = True
        self.refresh_devices()
        return True

    def _fanout(self, frame: dict) -> None:
        gw = self.gateway
        if gw is not None:
            gw.broadcast(frame)

    def stop(self) -> None:
        if self._fanout in self.bridge.on_publish:
            self.bridge.on_publish.remove(self._fanout)
        with self._lock:
            gw, self.gateway = self.gateway, None
            self.running = False
            self.api.gateway = None
        try:
            if self.pairing is not None:
                self.pairing.cancel()
        except Exception:  # noqa: BLE001
            pass
        if self.screen is not None:
            self.screen.shutdown()
        if gw is not None:
            gw.stop()
        if self.audio is not None:
            self.audio.close()
        self.emit("phone_pair_card", {"state": "closed"})
        self.refresh_devices()

    def shutdown(self) -> None:
        self.stop()
        if self.notifier is not None:
            self.notifier.close()

    # ------------------------------------------------------------------ events from the daemon
    def observe(self, ev, data) -> None:
        """Hook for every emitted event: approvals (confirm and review bookkeeping) and notifications."""
        try:
            if isinstance(data, dict) and data.get("pc_only"):
                return
            if self.approvals is not None:
                self.approvals.observe(ev, data)
            if self.notifier is not None:
                for f in pfilter.to_frames(ev, data, now_ms()):
                    self.notifier.handle_event(f)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ sinks for answers
    def _task(self):
        t = getattr(self.daemon, "task", None)
        return t if t is not None and getattr(t, "_running", False) else None

    def _confirm_sink(self, cid, ok, by) -> None:
        t = self._task()
        if t is not None:
            t.answer_confirm(cid, ok, by=by)

    def _review_sink(self, rid, do, by) -> None:
        t = self._task()
        if t is not None and hasattr(t, "answer_review"):
            t.answer_review(rid, do)
            self.emit("review_end", {"id": rid, "outcome": do, "source": by})

    # ------------------------------------------------------------------ the PC side: pairing and settings
    def _where(self) -> str:
        gw = self.gateway
        if gw is None:
            return ""
        kinds = {l["kind"] for l in gw.listeners}
        if self._pair_path == "home":
            return "Home Wi-Fi"
        if self._pair_path == "tailscale" and not gw.serve_url:
            return "Tailscale"
        if gw.serve_url:
            return "Tailscale (HTTPS)"
        if "tailnet" in kinds:
            ip = next(l["ip"] for l in gw.listeners if l["kind"] == "tailnet")
            return "Tailscale " + ip
        if "lan" in kinds:
            return "Home Wi-Fi"
        return "This PC only: turn on Tailscale to reach it from your phone"

    def pair_start(self) -> None:
        if not self.running or self.gateway is None:
            return
        try:
            w = self.pairing.start()
        except pairingmod.PairingError as e:
            self.emit("phone_pair_card", {"id": "pair", "state": "expired", "error": e.code})
            return
        base, fp, self._pair_path = reachmod.pair_target(self._reach_snap, self.gateway.listeners, self.gateway.serve_url)
        url = self.pairing.qr_payload(base or self.gateway.base_url() or "", w["secret"], fp if base else (self.gateway.fingerprint() or ""))
        self._pair_url = url
        try:
            self._pair_qr = qr.encode(url)
        except ValueError:
            self._pair_qr = []
        self._pair_expires_ms = int(w["expires"] * 1000)
        self._pair_total = max(1, int(w["expires"] - time.time()))
        self._push_pair("waiting")

    # ------------------------------------------------------------------ can a phone really get here?
    def _ctx(self):
        if self.reach_ctx is not None:
            return self.reach_ctx
        from installer.runner import RealCtx
        return RealCtx()

    def reach_check(self, last: dict | None = None) -> dict | None:
        """Work out, path by path, whether a phone can open Nimbus, and tell the settings page ("phone_reach"). Slow (runs
        a few read-only commands): call from a worker thread. `last` is the result of a fix or close, shown on the page."""
        gw = self.gateway
        if gw is None:
            self._reach_snap = None
            self.emit("phone_reach", None)
            return None
        try:
            snap = reachmod.snapshot(self._ctx(), listeners=gw.listeners, serve_url=gw.serve_url, cfg=self.gateway_cfg(),
                                     lan_ip=gatewaymod.lan_ip() if hasattr(gatewaymod, "lan_ip") else None,
                                     lan_seen=gw.lan_seen, read=self.reach_read)
        except Exception:  # noqa: BLE001  (a probe that breaks must not break the page)
            log.exception("phone reach check failed")
            return None
        snap["last"] = last
        self._reach_snap = snap
        self.emit("phone_reach", snap)
        return snap

    def reach_change(self, opening: bool, source="local") -> dict:
        """Fix it / Close it again. Only from a click on this computer: a phone, MCP or the model never gets here."""
        try:
            reachmod.ensure_local(source)
        except reachmod.Refused as e:
            return {"ok": False, "message": str(e), "needs_terminal": "", "cancelled": False, "detail": ""}
        snap = self._reach_snap or self.reach_check() or {}
        fn = reachmod.fix_firewall if opening else reachmod.close_firewall
        res = fn(self._ctx(), int(snap.get("port") or 0), snap.get("subnet") or None, self.reach_read, source)
        self.reach_check(last=res)
        return res

    def reach_command(self, what: str, source="local") -> None:
        def job():
            if what == "reach_check":
                self.reach_check()
            else:
                self.reach_change(what == "reach_fix", source)
        threading.Thread(target=job, name="phone-reach", daemon=True).start()

    def _push_pair(self, state: str, **extra) -> None:
        d = {"id": "pair", "state": state, "where": self._where(), "total_s": self._pair_total,
             "expires_ms": self._pair_expires_ms, "server_fp": self.gateway.fingerprint() if self.gateway else ""}
        if state == "waiting":
            d.update(url=self._pair_url, qr=self._pair_qr)
        d.update(extra)
        self.emit("phone_pair_card", d)

    def _on_pair_event(self, event: str, payload: dict) -> None:
        if event == "pending":
            self._push_pair("request", id=payload.get("request_id"), device={
                "name": payload.get("name", ""), "fingerprint": payload.get("fingerprint", ""), "platform": ""})
        elif event == "approved":
            d = payload.get("device") or {}
            self._push_pair("approved", id=payload.get("request_id"), device={
                "name": d.get("name", ""), "fingerprint": d.get("fingerprint", ""), "platform": ""})
            self.refresh_devices()
        elif event == "denied":
            self._push_pair("denied", id=payload.get("request_id"))
        elif event == "expired":
            self._push_pair("expired", id=payload.get("request_id"))
        elif event == "window_closed":
            self.emit("phone_pair_card", {"id": "pair", "state": "expired" if payload.get("reason") else "closed"})

    def refresh_devices(self) -> None:
        gw = self.gateway
        live = {c["device"] for c in gw.connected_devices()} if gw else set()
        devs = [dict(d, platform="", online=d["id"] in live) for d in (self.registry.list() if self.registry else [])]
        listening = ", ".join(f"{l['ip']}:{l['port']}" for l in gw.listeners) if gw else ""
        self.emit("phone_devices", {"enabled": self.running, "allow_lan": self.effective("allow_lan"),
                                    "push": self.effective("push"), "screen_view": consent.is_allowed(),
                                    "max_devices": self.registry.max_devices if self.registry else 5, "listening": listening, "devices": devs})

    def _on_revoke(self, ids) -> None:
        gw = self.gateway
        for d in ids if isinstance(ids, (list, tuple, set)) else [ids]:
            if gw is not None:
                gw.close_device(d, "revoked")
            self.bridge.kick(d)
            if self.audio is not None:
                self.audio.drop_device(d)
            if self.screen is not None:
                self.screen.on_disconnect(d)
            if self.share is not None:
                self.share.revoke_device(d)
            if self.notifier is not None:
                self.notifier.forget_device(d)
        self.refresh_devices()

    def command(self, o: dict) -> None:
        """{"cmd":"phone","what":...} from the bar's settings and pairing cards."""
        what = str(o.get("what", ""))
        if what in ("reach_check", "reach_fix", "reach_close"):
            self.reach_command(what, str(o.get("source") or "local"))
            return
        if self.registry is None:  # never started: only the switches mean anything
            if what == "setting":
                self.set_setting(str(o.get("key", "")), o.get("value"))
            self.refresh_devices()
            return
        try:
            if what == "pair_start":
                self.pair_start()
            elif what == "pair_cancel":
                self.pairing.cancel()
            elif what == "pair_decision":
                rid = str(o.get("id", ""))
                if o.get("approve") is True:
                    self.pairing.approve(rid)
                else:
                    self.pairing.deny(rid)
            elif what == "revoke":
                self.registry.revoke(str(o.get("id", "")))
            elif what == "revoke_all":
                self.registry.revoke_all()
            elif what == "stop_screen" and self.screen is not None:
                self.screen.stop("user")
            elif what == "setting":
                self.set_setting(str(o.get("key", "")), o.get("value"))
        except pairingmod.PairingError:
            pass
        self.refresh_devices()

    def set_setting(self, key: str, value) -> None:
        if key == "screen_view" and isinstance(value, bool):
            consent.set_allowed(value)  # opt-in is its own file with its own kill switch
            if not value and self.screen is not None:
                self.screen.stop("disabled")
            return
        if key not in SETTING_KEYS or not isinstance(value, bool):
            return
        self.settings[key] = value
        self._save_settings()
        if key == "enabled":
            self.start() if value else self.stop()
        elif key == "allow_lan" and self.running:
            self.stop()
            self.start()
            self.reach_command("reach_check")   # the home path just changed: re-check it for the page
        elif key == "push" and self.notifier is not None:
            self.notifier.set_config(dict(self.cfg.get("push") or {}, enabled=value))

    # ------------------------------------------------------------------ screen view requests on the PC
    def _screen_emit(self, ev: str, data: dict) -> None:
        """ScreenManager emits phone_indicator (goes to the bar as is) and request events (shown as a PC-only card)."""
        if ev == "phone_screen_request":
            name = pfilter.scrub(data.get("name") or "A phone", 40)
            self.emit("confirm", {"id": SCREEN_PREFIX + str(data["id"]), "pc_only": True, "extreme": True,
                                  "countdown_s": int(data.get("expires_s") or 60),
                                  "summary": f"{name} wants to watch your screen. A light stays on while it does."})
        elif ev == "phone_screen_request_done":
            self.emit("confirm_done", {"id": SCREEN_PREFIX + str(data["id"]), "by": data.get("result", ""), "pc_only": True})
        else:
            self.emit(ev, data)

    def answer_pc_confirm(self, cid: str, ok: bool) -> bool:
        """The bar answered a card. True when it was a screen-view card (the daemon then must not pass it to a task)."""
        if not cid.startswith(SCREEN_PREFIX):
            return False
        if self.screen is not None:
            self.screen.answer(cid[len(SCREEN_PREFIX):], ok is True, "pc")
        return True

    def kill_phrase(self, text: str) -> bool:
        """True (and the kill switch trips) when the user said the stop phrase for screen view."""
        if consent.is_kill_phrase(text):
            if self.screen is not None:
                self.screen.kill("phrase")
            else:
                consent.trip("phrase")
            self.refresh_devices()
            return True
        return False
