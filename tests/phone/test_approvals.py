"""Phone approvals: server validation (phone/approvals.py), pure JS helpers, and the real sheet in headless Chrome.

No real windows (Chrome is headless, QT_QPA_PLATFORM=offscreen), no network beyond 127.0.0.1 on a random port.
Screenshots go to $NIMBUS_SHOTS (default: a temp dir) so a person can look at them.
"""
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakes  # noqa: E402  (puts the repo root on sys.path, forces QT_QPA_PLATFORM=offscreen)
from fakes import Cdp, Clock, DeviceKey  # noqa: E402

from phone import approvals, auth, devices  # noqa: E402
from phone.approvals import Approvals  # noqa: E402

WEB = os.path.join(fakes.ROOT, "phone", "web")
E2E = os.path.join(fakes.ROOT, "tests", "phone", "e2e")


# --------------------------------------------------------------------------- server side

class SinkDaemon:
    """Only what approvals needs from the daemon: an emit that feeds hooks, and two answer sinks that record."""

    def __init__(self):
        self.hooks, self.confirm_answers, self.reviews = [], [], []

    def emit(self, ev, data=None):
        for h in list(self.hooks):
            h(ev, data)

    def answer_confirm(self, cid, ok):
        self.confirm_answers.append((cid, bool(ok)))

    def review(self, rid, do):
        self.reviews.append((rid, do))


class Rig:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="nimbus-apv-")
        self.clock = Clock()
        self.reg = devices.DeviceRegistry(os.path.join(self.tmp, "devices.json"), max_devices=4, clock=self.clock)
        self.au = auth.Authenticator(self.reg, auth.ServerSecret(os.path.join(self.tmp, "secret")).key, clock=self.clock)
        self.daemon = SinkDaemon()
        self.apv = Approvals(self.au, lambda cid, ok, by: self.daemon.answer_confirm(cid, ok),
                             lambda rid, do, by: self.daemon.review(rid, do), clock=self.clock)
        self.daemon.hooks.append(self.apv.observe)
        self.phone = self.pair("Pixel")

    def pair(self, name):
        k = DeviceKey(name)
        rec = self.reg.add(name, k.public_b64u)
        k.device_id = rec["id"]
        k.record = self.reg.get(rec["id"])
        return k

    def confirm(self, cid="c1", extreme=False, countdown=60, summary="Delete 3 files from Downloads", age=0.0):
        self.daemon.emit("confirm", {"id": cid, "summary": summary, "countdown_s": countdown,
                                     "t0_ms": int((self.clock() - age) * 1000), "extreme": extreme})

    def review(self, rid="r1", seconds=5, age=0.0):
        self.daemon.emit("review", {"id": rid, "category": "message", "label": "Sending to Rahul", "short": "send",
                                    "now_label": "Send now", "seconds": seconds, "t0_ms": int((self.clock() - age) * 1000),
                                    "kind": "pixel", "rect": [1, 2, 3, 4], "pointer": [5, 6]})

    def answer(self, cid, ok, dev=None, signed=False, **kw):
        dev = dev or self.phone
        frame = {"t": "confirm_answer", "id": cid, "ok": ok}
        if signed:
            ts, n, s = dev.confirm_sig(cid, ok, ts_ms=kw.pop("ts_ms", self.clock.ms), nonce=kw.pop("nonce", None))
            frame.update(ts=ts, nonce=n, sig=s)
        frame.update(kw)
        return self.apv.answer_confirm(dev.record, frame)

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class ConfirmRules(unittest.TestCase):
    def setUp(self):
        self.r = Rig()

    def tearDown(self):
        self.r.close()

    def test_event_becomes_a_clean_frame(self):
        self.r.confirm(summary="Ship\x07 it\r\nnow")
        snap = self.r.apv.snapshot()
        self.assertEqual(snap["t"], "pending_sync")
        f = snap["confirms"][0]
        self.assertEqual((f["id"], f["extreme"], f["countdown_s"]), ("c1", False, 60))
        self.assertEqual(f["summary"], "Ship it\nnow")
        self.assertEqual(f["t0_ms"], self.r.clock.ms)

    def test_extreme_only_when_literally_true(self):
        for val in ("true", 1, "yes", None):
            self.r.daemon.emit("confirm", {"id": "cx", "summary": "x", "extreme": val})
            self.assertFalse(self.r.apv.pending_confirm("cx")["extreme"], val)
        self.r.daemon.emit("confirm", {"id": "cx", "summary": "x", "extreme": True})
        self.assertTrue(self.r.apv.pending_confirm("cx")["extreme"])

    def test_bad_events_ignored(self):
        for data in (None, "x", {}, {"id": 7}, {"id": "bad id!"}, {"id": "a" * 80}):
            self.assertIsNone(self.r.apv.observe("confirm", data))
        self.assertEqual(self.r.apv.snapshot()["confirms"], [])

    def test_countdown_clamped_and_summary_capped(self):
        self.r.daemon.emit("confirm", {"id": "a", "summary": "x" * 5000, "countdown_s": 99999})
        self.r.daemon.emit("confirm", {"id": "b", "summary": "y", "countdown_s": "NaN"})
        a, b = self.r.apv.pending_confirm("a"), self.r.apv.pending_confirm("b")
        self.assertLessEqual(len(a["summary"]), 600)
        self.assertEqual(a["countdown_s"], 300)
        self.assertEqual(b["countdown_s"], 60)

    def test_future_t0_is_clamped(self):
        self.r.daemon.emit("confirm", {"id": "f", "summary": "x", "t0_ms": self.r.clock.ms + 3_600_000})
        self.assertLessEqual(self.r.apv.pending_confirm("f")["t0_ms"], self.r.clock.ms + 5000)

    def test_normal_approve_needs_no_signature(self):
        self.r.confirm()
        res = self.r.answer("c1", True)
        self.assertTrue(res.accepted)
        self.assertEqual(self.r.daemon.confirm_answers, [("c1", True)])
        self.assertEqual(res.done_event(), {"id": "c1", "by": "phone:Pixel", "ok": True})
        self.assertEqual(res.frame(), {"t": "confirm_ack", "id": "c1", "accepted": True, "code": "ok"})

    def test_cancel_always_allowed_even_for_extreme_without_signature(self):
        self.r.confirm(extreme=True)
        res = self.r.answer("c1", False)
        self.assertTrue(res.accepted)
        self.assertEqual(self.r.daemon.confirm_answers, [("c1", False)])

    def test_first_answer_wins(self):
        self.r.confirm()
        other = self.r.pair("Tablet")
        self.assertTrue(self.r.answer("c1", True).accepted)
        second = self.r.answer("c1", False, dev=other)
        self.assertFalse(second.accepted)
        self.assertEqual(second.code, "already_answered")
        self.assertEqual(len(self.r.daemon.confirm_answers), 1)

    def test_answer_after_pc_answered(self):
        self.r.confirm()
        self.r.daemon.emit("confirm_done", {"id": "c1", "by": "pc", "ok": True})
        res = self.r.answer("c1", True)
        self.assertEqual((res.accepted, res.code), (False, "already_answered"))
        self.assertEqual(self.r.daemon.confirm_answers, [])

    def test_two_phones_race_only_one_reaches_the_daemon(self):
        self.r.confirm()
        other = self.r.pair("Tablet")
        results = []

        def go(dev):
            results.append(self.r.answer("c1", True, dev=dev))

        ts = [threading.Thread(target=go, args=(d,)) for d in (self.r.phone, other) * 4]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sum(1 for x in results if x.accepted), 1)
        self.assertEqual(len(self.r.daemon.confirm_answers), 1)

    def test_unknown_confirm(self):
        res = self.r.answer("nope", True)
        self.assertEqual((res.accepted, res.code), (False, "unknown_confirm"))

    def test_expired_after_countdown_plus_grace(self):
        self.r.confirm(countdown=10)
        self.r.clock.advance(10 + approvals.GRACE_S - 0.5)
        self.assertTrue(self.r.apv.pending_confirm("c1"))
        self.r.clock.advance(1.0)
        res = self.r.answer("c1", True)
        self.assertEqual((res.accepted, res.code), (False, "expired"))
        self.assertEqual(self.r.daemon.confirm_answers, [])

    def test_expired_cards_leave_the_snapshot(self):
        self.r.confirm(countdown=5)
        self.r.clock.advance(60)
        self.assertEqual(self.r.apv.snapshot()["confirms"], [])

    def test_malformed_answers(self):
        self.r.confirm()
        d = self.r.phone.record
        for frame in ({}, {"id": "c1"}, {"id": "c1", "ok": "yes"}, {"id": "c1", "ok": 1}, {"id": 5, "ok": True},
                      {"id": "c1\x00", "ok": True}, "ok", None):
            res = self.r.apv.answer_confirm(d, frame)
            self.assertEqual((res.accepted, res.code), (False, "bad_request"), frame)
        self.assertEqual(self.r.daemon.confirm_answers, [])
        self.assertTrue(self.r.apv.pending_confirm("c1"))   # junk did not spend the card

    def test_revoked_device_cannot_answer(self):
        self.r.confirm()
        self.r.reg.revoke(self.r.phone.device_id)
        res = self.r.answer("c1", True)
        self.assertEqual((res.accepted, res.code), (False, "unknown_device"))
        self.assertEqual(self.r.daemon.confirm_answers, [])

    def test_daemon_failure_reports_error_and_spends_card(self):
        def boom(*a):
            raise RuntimeError("daemon gone")
        r = Approvals(self.r.au, boom, boom, clock=self.r.clock)
        r.observe("confirm", {"id": "c1", "summary": "x", "t0_ms": self.r.clock.ms, "extreme": False})
        res = r.answer_confirm(self.r.phone.record, {"id": "c1", "ok": True})
        self.assertEqual((res.accepted, res.code), (False, "error"))


class ExtremeRules(unittest.TestCase):
    def setUp(self):
        self.r = Rig()
        self.r.confirm("x1", extreme=True, summary="Wire 50,000 to a new payee")

    def tearDown(self):
        self.r.close()

    def test_unsigned_approve_says_approve_on_pc_and_keeps_the_card(self):
        res = self.r.answer("x1", True)
        self.assertEqual((res.accepted, res.code, res.need_pc), (False, "approve_on_pc", True))
        self.assertEqual(self.r.daemon.confirm_answers, [])
        self.assertTrue(self.r.apv.pending_confirm("x1"))   # still answerable on the PC or by a signed retry

    def test_partial_signature_is_approve_on_pc(self):
        res = self.r.answer("x1", True, sig="abc")
        self.assertEqual(res.code, "approve_on_pc")

    def test_fresh_signature_approves(self):
        res = self.r.answer("x1", True, signed=True)
        self.assertEqual((res.accepted, res.code), (True, "ok"))
        self.assertEqual(self.r.daemon.confirm_answers, [("x1", True)])

    def test_signature_older_than_30s_refused(self):
        ts = self.r.clock.ms - 31_000
        res = self.r.answer("x1", True, signed=True, ts_ms=ts)
        self.assertEqual((res.accepted, res.code), (False, "stale_signature"))
        self.assertEqual(self.r.daemon.confirm_answers, [])

    def test_signature_just_inside_30s_ok(self):
        self.r.confirm("x2", extreme=True, age=40)    # card is 40 s old, signature is 29 s old
        res = self.r.answer("x2", True, signed=True, ts_ms=self.r.clock.ms - 29_000)
        self.assertTrue(res.accepted)

    def test_signature_made_before_the_card_existed_refused(self):
        self.r.clock.advance(20)
        self.r.confirm("x3", extreme=True)
        res = self.r.answer("x3", True, signed=True, ts_ms=self.r.clock.ms - 15_000)
        self.assertEqual((res.accepted, res.code), (False, "stale_signature"))

    def test_signature_bound_to_this_confirm(self):
        self.r.confirm("x2", extreme=True)
        ts, n, s = self.r.phone.confirm_sig("x2", True, ts_ms=self.r.clock.ms)
        res = self.r.apv.answer_confirm(self.r.phone.record, {"id": "x1", "ok": True, "ts": ts, "nonce": n, "sig": s})
        self.assertEqual((res.accepted, res.code), (False, "bad_signature"))

    def test_a_signed_no_cannot_be_flipped_to_yes(self):
        ts, n, s = self.r.phone.confirm_sig("x1", False, ts_ms=self.r.clock.ms)
        res = self.r.apv.answer_confirm(self.r.phone.record, {"id": "x1", "ok": True, "ts": ts, "nonce": n, "sig": s})
        self.assertEqual((res.accepted, res.code), (False, "bad_signature"))

    def test_other_phones_signature_refused(self):
        other = self.r.pair("Other")
        ts, n, s = other.confirm_sig("x1", True, ts_ms=self.r.clock.ms)
        res = self.r.apv.answer_confirm(self.r.phone.record, {"id": "x1", "ok": True, "ts": ts, "nonce": n, "sig": s})
        self.assertFalse(res.accepted)
        self.assertEqual(res.code, "bad_signature")

    def test_replayed_signature_refused(self):
        ts, n, s = self.r.phone.confirm_sig("x1", True, ts_ms=self.r.clock.ms)
        frame = {"id": "x1", "ok": True, "ts": ts, "nonce": n, "sig": s}
        first = self.r.apv.answer_confirm(self.r.phone.record, frame)
        self.assertTrue(first.accepted)
        self.r.confirm("x1", extreme=True)   # same id comes back (it cannot, but be strict)
        again = self.r.apv.answer_confirm(self.r.phone.record, frame)
        self.assertFalse(again.accepted)
        self.assertEqual(again.code, "replay")

    def test_garbage_timestamp(self):
        res = self.r.answer("x1", True, ts="soon", nonce="n" * 20, sig="AAAA")
        self.assertEqual((res.accepted, res.code), (False, "bad_timestamp_or_nonce"))

    def test_bad_signatures_count_toward_lockout(self):
        for i in range(5):
            self.r.answer("x1", True, ts=self.r.clock.ms, nonce=f"nonce{i:02d}" * 3, sig="A" * 86)
        self.assertTrue(self.r.au.throttle.is_locked(f"dev:{self.r.phone.device_id}"))

    def test_normal_confirm_is_not_made_extreme_by_the_phone(self):
        self.r.confirm("n1", extreme=False)
        res = self.r.answer("n1", True, extreme=False, signed=False)
        self.assertTrue(res.accepted)


class ReviewRules(unittest.TestCase):
    def setUp(self):
        self.r = Rig()

    def tearDown(self):
        self.r.close()

    def test_frame_drops_screen_coordinates(self):
        self.r.review()
        f = self.r.apv.snapshot()["reviews"][0]
        self.assertNotIn("rect", f)
        self.assertNotIn("pointer", f)
        self.assertEqual((f["label"], f["now_label"], f["seconds"]), ("Sending to Rahul", "Send now", 5))

    def test_cancel_and_now(self):
        for do in ("cancel", "now"):
            rig = Rig()
            rig.review()
            res = rig.apv.answer_review(rig.phone.record, {"id": "r1", "do": do})
            self.assertTrue(res.accepted, do)
            self.assertEqual(rig.daemon.reviews, [("r1", do)])
            rig.close()

    def test_unknown_action_refused(self):
        self.r.review()
        for do in ("send", "", None, 5, "NOW"):
            res = self.r.apv.answer_review(self.r.phone.record, {"id": "r1", "do": do})
            self.assertEqual((res.accepted, res.code), (False, "bad_request"), do)
        self.assertEqual(self.r.daemon.reviews, [])

    def test_first_answer_wins(self):
        self.r.review()
        self.assertTrue(self.r.apv.answer_review(self.r.phone.record, {"id": "r1", "do": "cancel"}).accepted)
        res = self.r.apv.answer_review(self.r.phone.record, {"id": "r1", "do": "now"})
        self.assertEqual((res.accepted, res.code), (False, "already_answered"))
        self.assertEqual(self.r.daemon.reviews, [("r1", "cancel")])

    def test_after_review_end(self):
        self.r.review()
        self.r.daemon.emit("review_end", {"id": "r1", "outcome": "fired", "source": "timer"})
        res = self.r.apv.answer_review(self.r.phone.record, {"id": "r1", "do": "cancel"})
        self.assertEqual((res.accepted, res.code), (False, "already_answered"))
        self.assertEqual(self.r.apv.snapshot()["reviews"], [])

    def test_expired(self):
        self.r.review(seconds=5)
        self.r.clock.advance(5 + approvals.GRACE_S + 1)
        res = self.r.apv.answer_review(self.r.phone.record, {"id": "r1", "do": "cancel"})
        self.assertEqual((res.accepted, res.code), (False, "expired"))

    def test_revoked_device(self):
        self.r.review()
        self.r.reg.revoke(self.r.phone.device_id)
        res = self.r.apv.answer_review(self.r.phone.record, {"id": "r1", "do": "cancel"})
        self.assertEqual(res.code, "unknown_device")

    def test_failed_daemon_call_frees_the_card_for_a_retry(self):
        calls = []

        def flaky(rid, do, by):
            calls.append(do)
            if len(calls) == 1:
                raise RuntimeError("x")
        r = Approvals(self.r.au, lambda *a: None, flaky, clock=self.r.clock)
        r.observe("review", {"id": "r1", "seconds": 5, "t0_ms": self.r.clock.ms})
        self.assertEqual(r.answer_review(self.r.phone.record, {"id": "r1", "do": "cancel"}).code, "error")
        self.assertTrue(r.answer_review(self.r.phone.record, {"id": "r1", "do": "cancel"}).accepted)


class Frames(unittest.TestCase):
    def test_done_frame_and_snapshot_roundtrip(self):
        r = Rig()
        r.confirm()
        r.review()
        self.assertEqual(len(r.apv.snapshot()["confirms"]), 1)
        self.assertEqual(len(r.apv.snapshot()["reviews"], ), 1)
        done = r.apv.observe("confirm_done", {"id": "c1", "by": "pc", "ok": False})
        self.assertEqual(done, {"t": "confirm_done", "id": "c1", "by": "pc", "ok": False})
        self.assertEqual(r.apv.snapshot()["confirms"], [])
        end = r.apv.observe("review_end", {"id": "r1", "outcome": "cancelled", "source": "esc"})
        self.assertEqual(end["outcome"], "cancelled")
        r.close()

    def test_unrelated_events_pass_through_as_none(self):
        r = Rig()
        for ev in ("say", "step", "status", "result"):
            self.assertIsNone(r.apv.observe(ev, {"id": "x"}))
        r.close()

    def test_pending_bounded(self):
        r = Rig()
        for i in range(100):
            r.confirm(f"c{i}")
        self.assertLessEqual(len(r.apv.snapshot()["confirms"]), approvals.MAX_PENDING)
        r.close()

    def test_result_frame_codes_are_known(self):
        for code in ("approve_on_pc", "stale_signature", "already_answered", "expired", "unknown_confirm"):
            self.assertIn(code, approvals.CODES)


# --------------------------------------------------------------------------- pure JS helpers (node)

@unittest.skipUnless(shutil.which("node"), "node not installed")
class PureHelpers(unittest.TestCase):
    def run_js(self, body):
        script = f"const A=require({json.dumps(os.path.join(WEB, 'approvals.js'))});{body}"
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_countdown_math(self):
        r = self.run_js("""
          const it={kind:'confirm',t0_ms:1000000,total_s:60};
          console.log(JSON.stringify([A.remainingMs(it,1000000),A.remainingMs(it,1030000),A.remainingMs(it,1100000),
            A.fraction(it,1030000),A.caption(it,1041000),A.caption(it,1059900),A.caption(it,1060000),
            A.caption({kind:'review',t0_ms:0,total_s:5},1500),A.caption({kind:'review',t0_ms:0,total_s:5},6000)]))""")
        self.assertEqual(r, [60000, 30000, 0, 0.5, "Auto-cancel in 19s", "Auto-cancel in 1s", "Time is up",
                             "Goes ahead in 4s", "Going ahead"])

    def test_deep_links(self):
        r = self.run_js("""
          console.log(JSON.stringify([A.parseLink('#confirm=c123'),A.parseLink('?x=1&review=r9'),A.parseLink('#approve=ab-_1'),
            A.parseLink('#confirm='),A.parseLink('#confirm=a b'),A.parseLink('#confirm=%E0%A4%A'),A.parseLink('#confirm=../../x'),
            A.parseLink(''),A.parseLink(null),A.link('review','r 1')]))""")
        self.assertEqual(r[:3], [{"kind": "confirm", "id": "c123"}, {"kind": "review", "id": "r9"}, {"kind": "confirm", "id": "ab-_1"}])
        self.assertEqual(r[3:9], [None] * 6)
        self.assertEqual(r[9], "#review=r%201")

    def test_toitem_defends_against_junk(self):
        r = self.run_js("""
          const a=A.toItem({id:'c1',summary:'x'.repeat(9999),countdown_s:'abc',extreme:'true'},'confirm',5);
          const b=A.toItem({id:'bad id'},'confirm',5);
          const c=A.toItem({id:'r1',seconds:99999,label:'hi\\u0007',now_label:''},'review',5);
          console.log(JSON.stringify([a.summary.length,a.total_s,a.extreme,a.t0_ms,b,c.total_s,c.label,c.nowLabel]))""")
        self.assertEqual(r, [600, 60, False, 5, None, 15, "hi", "Do it now"])

    def test_wording(self):
        r = self.run_js("""console.log(JSON.stringify([A.doneNote('pc',true,false),A.doneNote('phone:Pixel',false,false),
          A.doneNote('phone:Pixel',true,true),A.doneNote('',undefined,false),A.messageFor('approve_on_pc'),A.messageFor('zzz')]))""")
        self.assertEqual(r[:4], ["Approved on the PC", "Cancelled on Pixel", "Approved from this phone", "Handled on the PC"])
        self.assertIn("PC", r[4])
        self.assertEqual(r[5], "Something went wrong. Try again.")


# --------------------------------------------------------------------------- the real sheet in Chrome

class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, path):
        name = path.split("?")[0].split("#")[0].lstrip("/")
        for base in (E2E, WEB):
            p = os.path.join(base, name)
            if name and os.path.isfile(p) and os.path.realpath(p).startswith(os.path.realpath(base)):
                return p
        return os.path.join(WEB, "__missing__")


@unittest.skipUnless(fakes.CHROME, "headless Chrome not installed")
class InChrome(unittest.TestCase):
    shots = None

    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.port = cls.httpd.server_address[1]
        cls.shots = os.environ.get("NIMBUS_SHOTS") or tempfile.mkdtemp(prefix="nimbus-apv-shots-")
        os.makedirs(cls.shots, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.cdp = Cdp(390, 844, 3)
        self.cdp.open_page(f"http://127.0.0.1:{self.port}/approvals_page.html")
        self.cdp.wait_js("typeof window.apv === 'object'")
        self.rig = Rig()
        self.frame_ms = self.cdp.eval("window.NOW")
        self.rig.clock.t = self.frame_ms / 1000.0

    def tearDown(self):
        self.cdp.close()
        self.rig.close()

    # helpers
    def feed(self, frame):
        self.cdp.eval("window.apv.handle(%s)" % json.dumps(frame))

    def confirm_frame(self, cid="c1", extreme=False, summary="Delete 3 files from Downloads", countdown=60, age=0):
        return {"t": "confirm", "id": cid, "summary": summary, "countdown_s": countdown, "extreme": extreme,
                "t0_ms": self.frame_ms - int(age * 1000)}

    def review_frame(self, rid="r1", seconds=5, age=0, label="Sending to Rahul"):
        return {"t": "review", "id": rid, "label": label, "short": "send", "now_label": "Send now", "seconds": seconds,
                "t0_ms": self.frame_ms - int(age * 1000), "category": "message"}

    def out(self):
        return self.cdp.eval("window.out")

    def shot(self, name):
        self.cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        import time
        time.sleep(0.45)   # arrival animation
        return self.cdp.screenshot(os.path.join(self.shots, name + ".png"))

    def text(self, sel):
        return self.cdp.eval("(document.querySelector(%s)||{}).textContent || ''" % json.dumps(sel))

    def visible(self, sel):
        return self.cdp.eval("""(s=>{const e=document.querySelector(s);if(!e)return false;
            const r=e.getBoundingClientRect();return r.width>0&&r.height>0})(%s)""" % json.dumps(sel))

    def hold(self, sel, ms):
        """A real finger: press, wait, release (touch events through CDP)."""
        box = self.cdp.eval("""(s=>{const r=document.querySelector(s).getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2}})(%s)""" % json.dumps(sel))
        import time
        pt = [{"x": box["x"], "y": box["y"], "id": 1}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": pt})
        time.sleep(ms / 1000.0)
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def tap(self, sel):
        box = self.cdp.eval("""(s=>{const r=document.querySelector(s).getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2}})(%s)""" % json.dumps(sel))
        pt = [{"x": box["x"], "y": box["y"], "id": 1}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": pt})
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def setup_signing(self):
        pub = self.cdp.eval("""(async () => {
            const kp = await crypto.subtle.generateKey({name:'ECDSA',namedCurve:'P-256'}, false, ['sign','verify']);
            window.signKey = kp.privateKey;
            const raw = new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey));
            return btoa(String.fromCharCode(...raw)).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,'');
        })()""")
        rec = self.rig.reg.add("Chrome phone", pub)
        self.cdp.eval("window.deviceId = %s" % json.dumps(rec["id"]))
        return self.rig.reg.get(rec["id"])

    # ---- confirm
    def test_confirm_sheet_shows_and_counts_down(self):
        self.feed(self.confirm_frame(age=41))
        self.assertTrue(self.visible(".apv-sheet"))
        self.assertEqual(self.text(".apv-title"), "Allow this?")
        self.assertIn("Delete 3 files", self.text(".apv-body"))
        self.assertEqual(self.text(".apv-cap"), "Auto-cancel in 19s")
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-bar').style.transform"), "scaleX(0.3167)")
        self.cdp.eval("window.NOW += 10000; window.apv.tick()")
        self.assertEqual(self.text(".apv-cap"), "Auto-cancel in 9s")
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-cap').dataset.low"), "1")
        self.shot("confirm")

    def test_touch_targets_are_at_least_44px(self):
        self.feed(self.confirm_frame())
        sizes = self.cdp.eval("[...document.querySelectorAll('.apv-btn')].map(b=>{const r=b.getBoundingClientRect();return [r.width,r.height]})")
        self.assertTrue(sizes)
        for w, h in sizes:
            self.assertGreaterEqual(w, 44)
            self.assertGreaterEqual(h, 44)

    def test_approve_sends_once_and_goes_busy(self):
        self.feed(self.confirm_frame())
        self.tap(".apv-go")
        self.tap(".apv-go")   # a nervous double tap
        self.assertEqual(self.out(), [{"t": "confirm_answer", "id": "c1", "ok": True}])
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-sheet').dataset.phase"), "sending")
        self.assertTrue(self.cdp.eval("document.querySelector('.apv-go').disabled"))

    def test_cancel_sends_ok_false(self):
        self.feed(self.confirm_frame())
        self.tap(".apv-cancel")
        self.assertEqual(self.out(), [{"t": "confirm_answer", "id": "c1", "ok": False}])

    def test_confirm_done_clears_the_card(self):
        self.feed(self.confirm_frame())
        self.feed({"t": "confirm_done", "id": "c1", "by": "pc", "ok": True})
        self.assertEqual(self.text(".apv-note"), "Approved on the PC")
        self.cdp.wait_js("document.querySelector('.apv').dataset.open === '0'", 4)
        self.assertEqual(self.cdp.eval("window.apv.ids()"), [])

    def test_answer_from_other_phone_is_named(self):
        self.feed(self.confirm_frame())
        self.feed({"t": "confirm_done", "id": "c1", "by": "phone:Tablet", "ok": False})
        self.assertEqual(self.text(".apv-note"), "Cancelled on Tablet")

    def test_server_refusal_reopens_with_a_message(self):
        self.feed(self.confirm_frame())
        self.tap(".apv-go")
        self.feed({"t": "confirm_ack", "id": "c1", "accepted": False, "code": "bad_signature"})
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-sheet').dataset.phase"), "open")
        self.assertIn("verify", self.text(".apv-note"))
        self.assertFalse(self.cdp.eval("document.querySelector('.apv-go').disabled"))

    def test_gone_codes_close_the_card(self):
        self.feed(self.confirm_frame())
        self.tap(".apv-go")
        self.feed({"t": "confirm_ack", "id": "c1", "accepted": False, "code": "already_answered"})
        self.assertEqual(self.text(".apv-note"), "Already answered.")
        self.cdp.wait_js("document.querySelector('.apv').dataset.open === '0'", 4)

    def test_dead_socket_keeps_the_card_open(self):
        self.cdp.eval("window.sock = false")
        self.feed(self.confirm_frame())
        self.tap(".apv-go")
        self.assertEqual(self.out(), [])
        self.assertEqual(self.text(".apv-note"), "Not connected. Try again.")
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-sheet').dataset.phase"), "open")

    def test_timed_out_card_disappears(self):
        self.feed(self.confirm_frame(countdown=5, age=4.5))
        self.cdp.eval("window.NOW += 1000; window.apv.tick()")
        self.assertEqual(self.text(".apv-cap"), "Time is up")
        self.cdp.wait_js("window.apv.ids().length === 0", 5)

    def test_two_cards_stack_and_snapshot_reconciles(self):
        self.feed(self.confirm_frame("c1", summary="First"))
        self.feed(self.confirm_frame("c2", summary="Second"))
        self.assertEqual(self.text(".apv-body"), "First")
        self.assertEqual(self.text(".apv-more"), "+1 waiting")
        self.feed({"t": "pending_sync", "confirms": [self.confirm_frame("c2", summary="Second")], "reviews": []})
        self.assertEqual(self.cdp.eval("window.apv.ids()"), ["c2"])
        self.assertEqual(self.text(".apv-body"), "Second")
        self.feed({"t": "pending_sync", "confirms": [], "reviews": []})
        self.assertEqual(self.cdp.eval("window.apv.ids()"), [])
        self.shot("empty_after_sync")

    def test_escape_cancels(self):
        self.feed(self.confirm_frame())
        self.cdp.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        self.assertEqual(self.out(), [{"t": "confirm_answer", "id": "c1", "ok": False}])

    def test_server_clock_offset_from_hello(self):
        # the phone clock is 20 s behind the PC; the card must still show the PC's countdown
        self.cdp.eval("window.apv.destroy(); window.apv = NimbusApprovals.create({root: document.body, haptics: false})")
        self.cdp.eval("window.apv.handle({t:'hello', server_ms: Date.now() + 20000})")
        self.cdp.eval("window.apv.handle({t:'confirm', id:'c9', summary:'x', countdown_s:60, extreme:false, t0_ms: Date.now() + 20000 - 10000})")
        self.assertEqual(self.text(".apv-cap"), "Auto-cancel in 50s")

    # ---- extreme
    def test_extreme_has_hold_button_and_early_release_sends_nothing(self):
        self.feed(self.confirm_frame("x1", extreme=True, summary="Pay 50,000 to Acme Traders"))
        self.assertEqual(self.text(".apv-title"), "This could be hard to undo")
        self.assertTrue(self.visible(".apv-hold"))
        self.assertFalse(self.visible(".apv-go"))
        self.shot("extreme")
        self.hold(".apv-hold", 100)
        import time
        time.sleep(0.5)
        self.assertEqual(self.out(), [])
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-hold').dataset.holding"), "0")

    def test_hold_progress_is_drawn(self):
        import time
        self.feed(self.confirm_frame("x1", extreme=True, summary="Pay 50,000 to Acme Traders"))
        time.sleep(0.4)
        box = self.cdp.eval("""(()=>{const r=document.querySelector('.apv-hold').getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2}})()""")
        self.cdp.eval("document.querySelector('.apv-hold').addEventListener('pointerup', e => e.stopImmediatePropagation(), true)")
        self.cdp.eval("window.HOLDTEST = 1")
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": box["x"], "y": box["y"], "id": 1}]})
        time.sleep(0.13)
        p = float(self.cdp.eval("getComputedStyle(document.querySelector('.apv-hold')).getPropertyValue('--p')"))
        self.assertTrue(0.1 < p < 0.95, p)
        self.cdp.screenshot(os.path.join(self.shots, "extreme_holding.png"))
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def test_a_plain_tap_on_hold_button_does_nothing(self):
        self.feed(self.confirm_frame("x1", extreme=True))
        self.tap(".apv-hold")
        import time
        time.sleep(0.4)
        self.assertEqual(self.out(), [])

    def test_hold_signs_and_server_accepts(self):
        dev = self.setup_signing()
        self.feed(self.confirm_frame("x1", extreme=True))
        self.rig.daemon.emit("confirm", {"id": "x1", "summary": "x", "extreme": True, "countdown_s": 60, "t0_ms": self.frame_ms})
        self.hold(".apv-hold", 700)
        self.cdp.wait_js("window.out.length === 1", 5)
        frame = self.out()[0]
        self.assertEqual((frame["t"], frame["id"], frame["ok"]), ("confirm_answer", "x1", True))
        self.assertTrue(frame["sig"] and frame["nonce"] and frame["ts"])
        res = self.rig.apv.answer_confirm(dev, frame)
        self.assertEqual((res.accepted, res.code), (True, "ok"))
        self.assertEqual(self.rig.daemon.confirm_answers, [("x1", True)])

    def test_forged_signature_from_page_is_refused_by_server(self):
        dev = self.setup_signing()
        self.rig.daemon.emit("confirm", {"id": "x1", "summary": "x", "extreme": True, "countdown_s": 60, "t0_ms": self.frame_ms})
        other = DeviceKey("evil")
        other.device_id = dev["id"]    # claims to be the paired phone, signs with its own key
        ts, n, s = other.confirm_sig("x1", True, ts_ms=self.frame_ms)
        res = self.rig.apv.answer_confirm(dev, {"id": "x1", "ok": True, "ts": ts, "nonce": n, "sig": s})
        self.assertFalse(res.accepted)

    def test_no_signing_key_means_approve_on_pc(self):
        self.feed(self.confirm_frame("x1", extreme=True))
        self.hold(".apv-hold", 700)   # signKey never set, so sign() throws
        self.cdp.wait_js("!!document.querySelector('.apv-pc')", 5)
        self.assertEqual(self.out(), [])
        self.assertTrue(self.cdp.eval("document.querySelector('.apv-pc').disabled"))
        self.assertIn("approved on the PC", self.text(".apv-note"))
        self.assertTrue(self.visible(".apv-cancel"))
        self.shot("extreme_pc_only")

    def test_server_says_approve_on_pc(self):
        self.feed(self.confirm_frame("x1", extreme=True))
        self.feed({"t": "confirm_ack", "id": "x1", "accepted": False, "code": "approve_on_pc"})
        self.assertTrue(self.visible(".apv-pc"))
        self.assertFalse(self.visible(".apv-hold"))

    def test_extreme_cancel_needs_no_hold(self):
        self.feed(self.confirm_frame("x1", extreme=True))
        self.tap(".apv-cancel")
        self.assertEqual(self.out(), [{"t": "confirm_answer", "id": "x1", "ok": False}])

    def test_card_answered_on_pc_while_signing_sends_nothing_more(self):
        self.setup_signing()
        self.feed(self.confirm_frame("x1", extreme=True))
        self.feed({"t": "confirm_done", "id": "x1", "by": "pc", "ok": True})
        self.assertEqual(self.out(), [])

    # ---- review pause
    def test_review_card_counts_down_and_sends_now_or_cancel(self):
        self.feed(self.review_frame(age=1.5))
        self.assertEqual(self.text(".apv-eyebrow"), "Review")
        self.assertEqual(self.text(".apv-title"), "Sending to Rahul")
        self.assertEqual(self.text(".apv-cap"), "Goes ahead in 4s")
        self.assertEqual(self.text(".apv-go .apv-btn-label"), "Send now")
        self.assertEqual(self.cdp.eval("document.querySelector('.apv').dataset.modal"), "0")   # no dimming
        self.shot("review")
        self.tap(".apv-go")
        self.assertEqual(self.out(), [{"t": "review_answer", "id": "r1", "do": "now"}])

    def test_review_cancel(self):
        self.feed(self.review_frame())
        self.tap(".apv-cancel")
        self.assertEqual(self.out(), [{"t": "review_answer", "id": "r1", "do": "cancel"}])

    def test_review_end_shows_outcome(self):
        self.feed(self.review_frame())
        self.feed({"t": "review_end", "id": "r1", "outcome": "cancelled", "source": "esc"})
        self.assertEqual(self.text(".apv-note"), "Cancelled")
        self.cdp.wait_js("window.apv.ids().length === 0", 4)

    def test_review_takes_the_front_over_a_waiting_confirm(self):
        self.feed(self.confirm_frame("c1"))
        self.feed(self.review_frame("r1"))
        self.assertEqual(self.cdp.eval("document.querySelector('.apv-sheet').dataset.kind"), "review")
        self.assertEqual(self.text(".apv-more"), "+1 waiting")
        self.feed({"t": "review_end", "id": "r1", "outcome": "fired", "source": "timer"})
        self.cdp.wait_js("document.querySelector('.apv-sheet') && document.querySelector('.apv-sheet').dataset.kind === 'confirm'", 4)

    # ---- deep link
    def test_deep_link_before_the_card_arrives(self):
        self.feed(self.confirm_frame("c1", summary="First"))
        self.cdp.eval("window.apv.open('#confirm=c2')")
        self.assertEqual(self.text(".apv-body"), "First")
        self.feed(self.confirm_frame("c2", summary="The one you tapped"))
        self.assertEqual(self.text(".apv-body"), "The one you tapped")

    def test_deep_link_to_a_card_already_gone(self):
        self.cdp.eval("window.apv.open('#confirm=old1')")
        self.feed({"t": "pending_sync", "confirms": [], "reviews": []})
        self.assertEqual(self.text(".apv-title"), "That request is no longer waiting.")
        self.tap(".apv-go")
        self.cdp.wait_js("document.querySelector('.apv').dataset.open === '0'", 3)

    def test_deep_link_to_existing_card_jumps_to_it(self):
        self.feed(self.confirm_frame("c1", summary="First"))
        self.feed(self.confirm_frame("c2", summary="Second"))
        self.cdp.eval("window.apv.open('#confirm=c2')")
        self.assertEqual(self.text(".apv-body"), "Second")

    def test_bad_deep_link_is_ignored(self):
        self.assertFalse(self.cdp.eval("window.apv.open('#confirm=../x')"))

    # ---- hostile text
    def test_card_text_is_never_html(self):
        self.feed(self.confirm_frame(summary='<img src=x onerror="window.pwned=1"><b>bold</b>'))
        self.assertIn("<img", self.text(".apv-body"))
        self.assertIsNone(self.cdp.eval("window.pwned"))
        self.assertEqual(self.cdp.eval("document.querySelectorAll('.apv-body *').length"), 0)

    def test_long_text_stays_inside_the_screen(self):
        self.feed(self.confirm_frame(summary="word " * 400))
        import time
        time.sleep(0.5)
        r = self.cdp.eval("(()=>{const r=document.querySelector('.apv-sheet').getBoundingClientRect();return [r.left,r.right,r.top,r.bottom,innerWidth,innerHeight]})()")
        self.assertGreaterEqual(r[0], 0)
        self.assertLessEqual(r[1], r[4])
        self.assertGreaterEqual(r[2], 0)
        self.assertLessEqual(r[3], r[5])
        self.shot("long_text")

    def test_reduced_motion_turns_animation_off(self):
        self.cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        self.feed(self.confirm_frame())
        self.assertEqual(self.cdp.eval("getComputedStyle(document.querySelector('.apv-sheet')).animationName"), "none")

    def test_sheet_takes_focus_not_a_button(self):
        self.feed(self.confirm_frame())
        self.assertEqual(self.cdp.eval("document.activeElement.className.indexOf('apv-sheet') >= 0"), True)

    def test_on_change_reports_counts(self):
        self.feed(self.confirm_frame("c1"))
        self.feed(self.review_frame("r1"))
        self.assertEqual(self.cdp.eval("window.changes[window.changes.length-1]"), {"confirms": 1, "reviews": 1})

    def test_no_console_errors(self):
        self.feed(self.confirm_frame())
        self.feed(self.review_frame())
        self.feed({"t": "confirm_done", "id": "c1", "by": "pc"})
        self.assertEqual([c for c in self.cdp.console if c.startswith("EXC")], [])


if __name__ == "__main__":
    unittest.main()
