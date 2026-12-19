"""The real wiring: bridge.Phone -> PhoneService -> Gateway with every real part behind it, a fake daemon in front.

Everything binds 127.0.0.1 on a random port; state lives in a temp folder; no window, no real network."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakes  # noqa: E402

from phone import auth, bridge, consent, filter as pfilter, pairing, qr  # noqa: E402

LOOP = [("127.0.0.1", "local")]


class Env:
    """A Phone wired like nimbusd does it, on a temp state folder."""

    def __init__(self, cfg=None, capturer=None, transcriber=None, start=True):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-svc-")
        self.old_consent = os.environ.get("NIMBUS_PHONE_CONSENT")
        os.environ["NIMBUS_PHONE_CONSENT"] = os.path.join(self.tmp, "consent.json")
        consent.reset_cache()
        self.daemon = fakes.FakeDaemon()
        self.events = []
        self.hooks = self.daemon.hooks

        def emit(ev, data=None):
            self.events.append((ev, data))
            self.daemon.emit(ev, data)
        self.emit = emit
        c = {"phone": dict({"port": 0, "tls": "off"}, **(cfg or {}))}
        self.phone = bridge.Phone(self.daemon, emit, self.hooks, c, state_dir=os.path.join(self.tmp, "state"),
                                  gateway_kw={"binds": LOOP}, capturer=capturer, transcriber=transcriber)
        if start:
            self.phone.command({"what": "enable"})

    @property
    def svc(self):
        return self.phone.service

    @property
    def port(self):
        return self.phone.gateway.port()

    def last(self, ev):
        got = [d for e, d in self.events if e == ev]
        return got[-1] if got else None

    def pair(self, name="Pixel 8"):
        """The whole pairing dance as the PWA does it; returns the paired DeviceKey."""
        self.phone.command({"what": "pair_start"})
        card = self.last("phone_pair_card")
        assert card["state"] == "waiting", card
        secret = card["url"].split("#", 1)[1].split("&")[0][2:]
        k = fakes.DeviceKey(name)
        pub = k.public_b64u
        proof = k.sign(pairing.canonical_pair(secret, name, pub).encode()
                       if isinstance(pairing.canonical_pair(secret, name, pub), str) else pairing.canonical_pair(secret, name, pub))
        st, _, body = fakes.http_call(self.port, "POST", "/pair", json_body={"secret": secret, "pub": pub, "name": name, "proof": proof})
        assert st == 200, (st, body)
        req = json.loads(body)
        card = fakes.until(lambda: (self.last("phone_pair_card") or {}).get("state") == "request" and self.last("phone_pair_card"))
        self.phone.command({"what": "pair_decision", "id": card["id"], "approve": True})
        st, _, body = fakes.http_call(self.port, "POST", "/pair/status", json_body={"request_id": req["request_id"], "poll_token": req["poll_token"]})
        k.device_id = json.loads(body)["device_id"]
        return k

    def close(self):
        try:
            self.phone.shutdown()
        finally:
            if self.old_consent is None:
                os.environ.pop("NIMBUS_PHONE_CONSENT", None)
            else:
                os.environ["NIMBUS_PHONE_CONSENT"] = self.old_consent
            consent.reset_cache()
            shutil.rmtree(self.tmp, ignore_errors=True)


class OffByDefault(unittest.TestCase):
    def test_nothing_listens_and_no_hook_is_installed(self):
        e = Env(start=False)
        self.addCleanup(e.close)
        self.assertFalse(e.phone.on)
        self.assertIsNone(e.phone.gateway)
        self.assertEqual(e.hooks, [])

    def test_a_string_false_does_not_turn_it_on(self):
        e = Env({"enabled": "false"}, start=False)
        self.addCleanup(e.close)
        self.assertFalse(e.phone.on)

    def test_the_literal_true_in_config_turns_it_on(self):
        e = Env({"enabled": True}, start=False)
        self.addCleanup(e.close)
        self.assertTrue(e.phone.on)
        self.assertEqual(len(e.hooks), 2)

    def test_disable_closes_everything(self):
        e = Env()
        self.addCleanup(e.close)
        port = e.port
        e.phone.command({"what": "disable"})
        self.assertFalse(e.phone.on)
        self.assertEqual(e.hooks, [])
        st = None
        try:
            st = fakes.http_call(port, "GET", "/api/ping")[0]
        except OSError:
            pass
        self.assertIsNone(st)

    def test_the_switch_survives_a_restart(self):
        e = Env()
        self.addCleanup(e.close)
        state = e.svc.state_dir
        e.phone.shutdown()
        again = bridge.Phone(fakes.FakeDaemon(), lambda *a: None, [], {"phone": {"port": 0, "tls": "off"}}, state_dir=state,
                             gateway_kw={"binds": LOOP})
        self.addCleanup(again.shutdown)
        self.assertTrue(again.on)
        mode = os.stat(os.path.join(state, "settings.json")).st_mode & 0o777
        self.assertEqual(mode, 0o600)


class Binding(unittest.TestCase):
    def test_only_loopback_is_bound(self):
        e = Env()
        self.addCleanup(e.close)
        for l in e.phone.gateway.listeners:
            self.assertEqual(l["ip"], "127.0.0.1")


class Pairing(unittest.TestCase):
    def test_qr_card_and_approval(self):
        e = Env()
        self.addCleanup(e.close)
        e.phone.command({"what": "pair_start"})
        card = e.last("phone_pair_card")
        self.assertEqual(card["state"], "waiting")
        self.assertTrue(card["url"].startswith("http://127.0.0.1:%d/pair#s=" % e.port))
        self.assertTrue(card["qr"] and set("".join(card["qr"])) <= {"0", "1"})
        self.assertEqual(len({len(r) for r in card["qr"]}), 1)
        self.assertIn("This PC only", card["where"])
        k = e.pair("Pixel 8")
        self.assertTrue(k.device_id)
        devs = e.last("phone_devices")["devices"]
        self.assertEqual([d["name"] for d in devs], ["Pixel 8"])
        self.assertTrue(e.last("phone_devices")["enabled"])

    def test_deny_pairs_nothing(self):
        e = Env()
        self.addCleanup(e.close)
        e.phone.command({"what": "pair_start"})
        secret = e.last("phone_pair_card")["url"].split("#", 1)[1].split("&")[0][2:]
        k = fakes.DeviceKey("Evil")
        pub = k.public_b64u
        cp = pairing.canonical_pair(secret, "Evil", pub)
        proof = k.sign(cp if isinstance(cp, bytes) else cp.encode())
        st, _, body = fakes.http_call(e.port, "POST", "/pair", json_body={"secret": secret, "pub": pub, "name": "Evil", "proof": proof})
        self.assertEqual(st, 200)
        card = fakes.until(lambda: (e.last("phone_pair_card") or {}).get("state") == "request" and e.last("phone_pair_card"))
        e.phone.command({"what": "pair_decision", "id": card["id"], "approve": False})
        self.assertEqual(e.last("phone_pair_card")["state"], "denied")
        self.assertEqual(e.svc.registry.list(), [])

    def test_pair_start_is_ignored_while_off(self):
        e = Env(start=False)
        self.addCleanup(e.close)
        e.phone.command({"what": "pair_start"})
        self.assertIsNone(e.last("phone_pair_card"))

    def test_revoke_cuts_the_live_socket(self):
        e = Env()
        self.addCleanup(e.close)
        k = e.pair()
        ws, _ = _open_ws(e, k)
        e.phone.command({"what": "revoke", "id": k.device_id})
        bye = ws.wait_for(lambda f: f.get("t") == "bye")
        self.assertEqual(bye["reason"], "revoked")
        st = fakes.http_call(e.port, "GET", "/api/ping", key=k)[0]
        self.assertEqual(st, 401)
        self.assertEqual(e.last("phone_devices")["devices"], [])


def _open_ws(e, key, last_seq=0):
    st, _, body = fakes.http_call(e.port, "POST", "/api/ws-ticket", body=b"{}", key=key)
    assert st == 200, (st, body)
    ws = fakes.WSClient(e.port, "/ws?ticket=" + json.loads(body)["ticket"])
    ch = ws.recv_json()
    ws.send_json({"t": "auth", "sig": key.challenge_sig(ch["nonce"]), "last_seq": last_seq})
    ws.wait_for(lambda f: f.get("t") == "hello")
    return ws, ch


class Commands(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.close)
        self.k = self.e.pair()
        self.ws, _ = _open_ws(self.e, self.k)

    def test_typed_task_starts_as_phone_and_ack_carries_the_cid(self):
        self.ws.send_json({"t": "task", "cid": "c-1", "text": "open the calculator"})
        ack = self.ws.wait_for(lambda f: f.get("t") == "ack" and f.get("re") == "task")
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["cid"], "c-1")
        self.assertEqual(self.e.daemon.tasks[0][:2], ("open the calculator", "phone"))

    def test_busy_pc_says_so(self):
        self.e.daemon.refuse = True
        self.ws.send_json({"t": "task", "cid": "c-2", "text": "again"})
        ack = self.ws.wait_for(lambda f: f.get("t") == "ack" and f.get("re") == "task")
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["cid"], "c-2")

    def test_steps_reach_the_phone_live(self):
        self.e.daemon.emit("step", {"id": "s1", "label": "Open Settings"})
        f = self.ws.wait_for(lambda f: f.get("t") == "step")
        self.assertEqual(f["title"], "Open Settings")

    def test_secrets_never_reach_the_phone(self):
        self.e.daemon.emit("say", "key sk-" + "a" * 40 + " is set")
        f = self.ws.wait_for(lambda f: f.get("t") == "say")
        self.assertNotIn("sk-aaaa", json.dumps(f))

    def test_the_pcs_confirm_needs_a_fresh_signature_to_approve(self):
        self.e.daemon.open_confirm("k1", "Delete the exports folder?")  # nimbusd's cards carry extreme: True
        self.ws.wait_for(lambda f: f.get("t") == "confirm" and f.get("id") == "k1")
        self.ws.send_json({"t": "confirm_answer", "id": "k1", "ok": True})
        refused = self.ws.wait_for(lambda f: f.get("t") == "confirm_ack")
        self.assertEqual((refused["accepted"], refused["code"]), (False, "approve_on_pc"))
        self.assertEqual(self.e.daemon.confirm_answers, [])
        ts, nonce, sig = self.k.confirm_sig("k1", True)
        self.ws.send_json({"t": "confirm_answer", "id": "k1", "ok": True, "ts": ts, "nonce": nonce, "sig": sig})
        fakes.until(lambda: self.e.daemon.confirm_answers)
        self.assertEqual(self.e.daemon.confirm_answers[0][:2], ("k1", True))

    def test_cancel_needs_no_signature(self):
        self.e.daemon.open_confirm("k2", "Send it?")
        self.ws.wait_for(lambda f: f.get("t") == "confirm" and f.get("id") == "k2")
        self.ws.send_json({"t": "confirm_answer", "id": "k2", "ok": False})
        fakes.until(lambda: self.e.daemon.confirm_answers)
        self.assertEqual(self.e.daemon.confirm_answers[0][:2], ("k2", False))

    def test_the_first_answer_wins_and_the_phone_hears_who(self):
        self.e.daemon.open_confirm("k3", "Send it?")
        self.ws.wait_for(lambda f: f.get("t") == "confirm" and f.get("id") == "k3")
        self.e.daemon.task.answer_confirm("k3", False, by="pc")
        done = self.ws.wait_for(lambda f: f.get("t") == "confirm_done" and f.get("id") == "k3")
        self.assertEqual(done["by"], "pc")

    def test_a_task_started_on_the_pc_shows_up_on_the_phone(self):
        self.e.phone.task_started("tidy my downloads", "pc")
        f = self.ws.wait_for(lambda f: f.get("t") == "task")
        self.assertEqual((f["text"], f["source"]), ("tidy my downloads", "pc"))

    def test_quick_actions_route(self):
        st, _, body = fakes.http_call(self.e.port, "GET", "/api/quick", key=self.k)
        self.assertEqual(st, 200)
        ids = [a["id"] for a in json.loads(body)["actions"]]
        self.assertIn("weather", ids)
        st, _, body = fakes.http_call(self.e.port, "POST", "/api/quick/weather/run", body=b"{}", key=self.k)
        self.assertEqual(st, 200, body)
        self.assertEqual(self.e.daemon.tasks[-1][:2], ("What's the weather today?", "phone"))

    def test_push_status_route(self):
        st, _, body = fakes.http_call(self.e.port, "GET", "/api/push/status", key=self.k)
        self.assertEqual(st, 200)
        self.assertFalse(json.loads(body)["enabled"])

    def test_unsigned_api_is_refused(self):
        self.assertEqual(fakes.http_call(self.e.port, "GET", "/api/quick")[0], 401)
        self.assertEqual(fakes.http_call(self.e.port, "POST", "/api/share")[0], 401)


class Share(unittest.TestCase):
    def test_a_shared_link_waits_and_only_starts_when_an_action_is_picked(self):
        e = Env()
        self.addCleanup(e.close)
        k = e.pair()
        boundary = "XBOUND"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"url\"\r\n\r\nhttps://example.com/a\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\nAn article\r\n--{boundary}--\r\n").encode()
        st, _, out = fakes.http_call(e.port, "POST", "/api/share", body=body, key=k,
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        self.assertEqual(st, 201, out)
        self.assertEqual(e.daemon.tasks, [])  # sharing alone never starts a task
        sid = json.loads(out)["share"]["id"]
        st, _, out = fakes.http_call(e.port, "POST", f"/api/share/{sid}/do", json_body={"action": "summarize"}, key=k)
        self.assertEqual(st, 200, out)
        self.assertEqual(len(e.daemon.tasks), 1)
        self.assertIn("example.com/a", e.daemon.tasks[0][0])


class Audio(unittest.TestCase):
    def test_a_clip_becomes_a_task(self):
        e = Env(transcriber=lambda path, lang: "what time is it")
        self.addCleanup(e.close)
        k = e.pair()
        ws, _ = _open_ws(e, k)
        import base64
        ws.send_json({"t": "audio_start", "id": "a1", "mime": "audio/webm"})
        ws.send_json({"t": "audio_chunk", "id": "a1", "n": 0, "b64": base64.b64encode(b"\x1a\x45\xdf\xa3" + b"\0" * 4000).decode()})
        ws.send_json({"t": "audio_end", "id": "a1"})
        fakes.until(lambda: e.daemon.tasks)
        self.assertEqual(e.daemon.tasks[0][:2], ("what time is it", "phone"))


class FakeCap:
    def available(self):
        return True

    def name(self):
        return "fake"

    def grab(self):
        return b"\xff\xd8\xff\xd9", 4, 4


class ScreenView(unittest.TestCase):
    def setUp(self):
        self.e = Env(capturer=FakeCap())
        self.addCleanup(self.e.close)
        self.k = self.e.pair()
        self.ws, _ = _open_ws(self.e, self.k)

    def test_off_until_the_pc_opts_in(self):
        self.ws.send_json({"t": "screen_start"})
        d = self.ws.wait_for(lambda f: f.get("t") == "screen_denied")
        self.assertEqual(d["reason"], "disabled")

    def test_the_request_is_a_pc_only_card_and_a_phone_cannot_see_or_answer_it(self):
        self.e.phone.command({"what": "setting", "key": "screen_view", "value": True})
        self.ws.send_json({"t": "screen_start"})
        self.ws.wait_for(lambda f: f.get("t") == "screen_pending")
        card = fakes.until(lambda: [d for ev, d in self.e.events if ev == "confirm" and str(d.get("id")).startswith("screen:")])[0]
        self.assertTrue(card["pc_only"])
        self.assertIn("Pixel 8", card["summary"])
        # the phone never saw it as a confirm card, and cannot answer it
        self.ws.send_json({"t": "confirm_answer", "id": card["id"], "ok": True})
        time.sleep(0.3)
        self.assertIsNone(self.e.svc.screen.active())
        # the PC bar answers: the light goes on first, then the stream starts
        self.assertTrue(self.e.phone.answer_pc_confirm(card["id"], True))
        started = self.ws.wait_for(lambda f: f.get("t") == "screen_started")
        self.assertTrue(started)
        self.assertTrue(self.e.last("phone_indicator")["active"])
        self.e.phone.command({"what": "stop_screen"})
        self.ws.wait_for(lambda f: f.get("t") == "screen_stopped")
        self.assertFalse(self.e.last("phone_indicator")["active"])

    def test_the_stop_phrase_is_the_kill_switch(self):
        self.e.phone.command({"what": "setting", "key": "screen_view", "value": True})
        self.assertTrue(self.e.phone.kill_phrase("stop screen view"))
        self.ws.send_json({"t": "screen_start"})
        d = self.ws.wait_for(lambda f: f.get("t") == "screen_denied")
        self.assertEqual(d["reason"], "killed")

    def test_a_pc_only_event_skips_the_phone_hooks(self):
        import contextlib
        import io
        import nimbusd
        seen = []
        hook = lambda ev, data: seen.append(data["id"])  # noqa: E731
        nimbusd.EMIT_HOOKS.append(hook)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                nimbusd.emit("confirm", {"id": "bar-only", "pc_only": True})
                nimbusd.emit("confirm", {"id": "everyone"})
        finally:
            nimbusd.EMIT_HOOKS.remove(hook)
        self.assertEqual(seen, ["everyone"])


class Qr(unittest.TestCase):
    def test_encodes_and_decodes(self):
        import shutil as sh
        import subprocess
        if not sh.which("zbarimg"):
            self.skipTest("zbarimg not installed")
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        text = "https://pc.tailnet.ts.net:8443/pair#s=" + "k" * 43 + "&f=AB12-CD34"
        rows = qr.encode(text)
        sc, qz = 8, 4
        n = len(rows)
        im = Image.new("L", ((n + 2 * qz) * sc,) * 2, 255)
        px = im.load()
        for r, row in enumerate(rows):
            for c, ch in enumerate(row):
                if ch == "1":
                    for y in range(sc):
                        for x in range(sc):
                            px[(c + qz) * sc + x, (r + qz) * sc + y] = 0
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "q.png")
            im.save(p)
            out = subprocess.run(["zbarimg", "-q", "--raw", p], capture_output=True, text=True).stdout
        self.assertEqual(out.strip(), text)

    def test_too_long_is_refused(self):
        with self.assertRaises(ValueError):
            qr.encode("x" * 1000)


if __name__ == "__main__":
    unittest.main()
