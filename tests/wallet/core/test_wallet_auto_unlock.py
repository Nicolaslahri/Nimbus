# SPDX-License-Identifier: MIT
"""Unlock automatically on this computer: first manual unlock stores the key in the OS keyring, a restart unlocks silently,
the switch off deletes the key, a missing or locked keyring falls back (and says so once), and the key never leaks."""
import base64
import io
import json
import logging
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from tests import tmp_profile  # noqa: E402
from tests.fake_keyring import FakeKeyring  # noqa: E402
from wallet.audit import AuditLog  # noqa: E402
from wallet.backends.local import KdfParams, LocalVault  # noqa: E402
from wallet.config import Settings, load_settings  # noqa: E402
from wallet.keystore import ACCOUNT, SERVICE, Keystore  # noqa: E402
from wallet.service import AUTO_UNLOCK_FIX, WalletService  # noqa: E402

MASTER = "correct horse battery staple"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp_profile.isolate(self, self.tmp.name)
        self.kr = FakeKeyring()
        self.vpath = os.path.join(self.tmp.name, "vault.json")
        self.apath = os.path.join(self.tmp.name, "audit.jsonl")

    def svc(self, settings=None, kr=None):
        """A fresh service over the same vault file: this is what a restart looks like."""
        vault = LocalVault(self.vpath, keystore=Keystore(kr or self.kr), kdf=KdfParams.minimum())
        s = WalletService(vault, settings or Settings(), AuditLog(self.apath))
        self.addCleanup(s.lockman.stop) if hasattr(s.lockman, "stop") else None
        return s

    @staticmethod
    def ui(s, method, **p):
        r = s.handle_request({"id": 1, "token": s.tokens["ui"], "method": method, "params": p})
        return r

    def created(self, **kw):
        s = self.svc(**kw)
        self.assertTrue(self.ui(s, "create_vault", password=MASTER)["ok"])
        return s

    def stored_key_b64(self):
        return self.kr.d.get((SERVICE, ACCOUNT))


class AutoUnlock(Base):
    def test_default_is_on(self):
        self.assertTrue(Settings().auto_unlock)
        self.assertTrue(Settings.from_dict({}).auto_unlock)
        self.assertFalse(Settings.from_dict({"auto_unlock": False}).auto_unlock)

    def test_first_unlock_stores_key_and_restart_unlocks(self):
        s = self.created()
        self.assertIsNotNone(self.stored_key_b64())          # stored on creation (the first unlock)
        self.ui(s, "lock")
        # restart: a brand new service, vault locked
        s2 = self.svc()
        self.assertEqual(s2.backend.status()["state"], "locked")
        self.assertTrue(s2.auto_unlock_at_start())
        self.assertEqual(s2.backend.status()["state"], "unlocked")
        self.assertFalse(s2.handle_request({"id": 1, "token": s2.tokens["ui"], "method": "status", "params": {}})["result"]["locked"])

    def test_manual_unlock_of_older_vault_enrols(self):
        s = self.created(settings=Settings(auto_unlock=False))
        self.assertIsNone(self.stored_key_b64())
        self.ui(s, "lock")
        s2 = self.svc()                                      # switch on (default), nothing stored yet
        self.assertFalse(s2.auto_unlock_at_start())          # first run: stays locked, no complaint
        self.assertEqual(s2._take_auto_note(), "")
        self.assertTrue(self.ui(s2, "unlock", password=MASTER)["ok"])
        self.assertIsNotNone(self.stored_key_b64())
        self.ui(s2, "lock")
        s3 = self.svc()
        self.assertTrue(s3.auto_unlock_at_start())

    def test_wrong_password_stores_nothing(self):
        s = self.created(settings=Settings(auto_unlock=False))
        self.ui(s, "lock")
        s2 = self.svc()
        self.assertFalse(self.ui(s2, "unlock", password="not the password")["ok"])
        self.assertIsNone(self.stored_key_b64())

    def test_switch_off_deletes_key_and_stops_auto_unlock(self):
        s = self.created()
        self.assertIsNotNone(self.stored_key_b64())
        r = self.ui(s, "set_settings", auto_unlock=False)
        self.assertTrue(r["ok"])
        self.assertIsNone(self.stored_key_b64())
        self.assertFalse(load_settings().auto_unlock)
        self.assertIsNone(json.load(open(self.vpath)).get("os_wrap"))
        self.ui(s, "lock")
        s2 = self.svc(settings=load_settings())
        self.assertFalse(s2.auto_unlock_at_start())
        self.assertEqual(s2.backend.status()["state"], "locked")

    def test_switch_back_on_while_unlocked_stores_again(self):
        s = self.created()
        self.ui(s, "set_settings", auto_unlock=False)
        self.ui(s, "set_settings", auto_unlock=True)
        self.assertIsNotNone(self.stored_key_b64())

    def test_keyring_missing_falls_back_and_says_so_once(self):
        s = self.svc(kr=object())                            # no usable keyring: refused by the keystore
        self.assertTrue(self.ui(s, "create_vault", password=MASTER)["ok"])   # the wallet itself still works
        self.assertEqual(s.backend.status()["state"], "unlocked")
        first = self.ui(s, "status")["result"]["auto_unlock_note"]
        self.assertEqual(first, AUTO_UNLOCK_FIX)
        self.assertEqual(self.ui(s, "status")["result"]["auto_unlock_note"], "")
        self.ui(s, "lock")
        self.assertFalse(s.auto_unlock_at_start())
        self.assertTrue(self.ui(s, "unlock", password=MASTER)["ok"])         # today's behaviour
        self.assertEqual(self.ui(s, "status")["result"]["auto_unlock_note"], "")   # not repeated

    def test_keyring_locked_at_restart_falls_back_once(self):
        s = self.created()
        self.ui(s, "lock")
        self.kr.fail = RuntimeError("keyring is locked")
        s2 = self.svc()
        self.assertFalse(s2.auto_unlock_at_start())
        self.assertEqual(s2.backend.status()["state"], "locked")
        self.assertEqual(self.ui(s2, "status")["result"]["auto_unlock_note"], AUTO_UNLOCK_FIX)
        self.assertEqual(self.ui(s2, "status")["result"]["auto_unlock_note"], "")
        self.assertTrue(self.ui(s2, "unlock", password=MASTER)["ok"])        # manual unlock still works

    def test_note_names_a_fix_in_plain_words(self):
        self.assertIn("keyring", AUTO_UNLOCK_FIX)
        self.assertIn("Settings", AUTO_UNLOCK_FIX)

    def test_payments_still_need_the_card_and_reveal_still_needs_password(self):
        s = self.created()
        self.ui(s, "lock")
        s2 = self.svc()
        s2.auto_unlock_at_start()
        # reveal wants a fresh master password even though the OS unlock mode is not "os": auto-unlock does not weaken it
        r = self.ui(s2, "reveal", handle="login:x", role="password", password="")
        self.assertFalse(r["ok"])

    def test_key_never_in_logs_events_audit_or_status(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        logging.getLogger().addHandler(h)
        self.addCleanup(logging.getLogger().removeHandler, h)
        s = self.created()
        self.ui(s, "lock")
        s2 = self.svc()
        s2.auto_unlock_at_start()
        outs = [json.dumps(self.ui(s2, "status")), json.dumps(self.ui(s2, "events", since=0)), buf.getvalue(),
                open(self.apath).read(), open(os.path.join(self.tmp.name, "nimbus", "wallet", "settings.json")).read()
                if os.path.exists(os.path.join(self.tmp.name, "nimbus", "wallet", "settings.json")) else ""]
        key_b64 = self.stored_key_b64()
        key_hex = base64.b64decode(key_b64).hex()
        for o in outs:
            self.assertNotIn(key_b64, o)
            self.assertNotIn(key_hex, o)
        # and the vault file holds only the wrapped DEK, never the wrapping key itself
        raw = open(self.vpath).read()
        self.assertNotIn(key_b64, raw)
        self.assertNotIn(key_hex, raw)
        self.assertNotIn(MASTER, raw)


class BlockingKeyring(FakeKeyring):
    """A locked Secret Service waiting on an unlock prompt: get_password does not return until released."""
    __module__ = "keyring.backends.SecretService"
    def __init__(self):
        super().__init__()
        import threading
        self.entered, self.release = threading.Event(), threading.Event()
        self.block = False

    def get_password(self, s, a):
        if self.block:
            self.entered.set()
            self.release.wait(10)
        return super().get_password(s, a)


class KeyringPrompt(Base):
    def test_waiting_keyring_does_not_freeze_status(self):
        import threading
        kr = BlockingKeyring()
        s = self.svc(kr=kr)
        self.assertTrue(self.ui(s, "create_vault", password=MASTER)["ok"])
        self.ui(s, "lock")
        s2 = self.svc(kr=kr)
        kr.block = True
        t = threading.Thread(target=s2.auto_unlock_at_start, daemon=True)
        t.start()
        self.assertTrue(kr.entered.wait(5))
        done = []
        q = threading.Thread(target=lambda: done.append(self.ui(s2, "status")), daemon=True)
        q.start()
        q.join(2)
        self.assertTrue(done and done[0]["ok"], "status froze while the keyring waited on a prompt")
        kr.release.set()
        t.join(5)
        self.assertEqual(self.ui(s2, "status")["result"]["backend"]["state"], "unlocked")

    def test_typed_password_wins_over_late_keyring(self):
        import threading
        kr = BlockingKeyring()
        s = self.svc(kr=kr)
        self.assertTrue(self.ui(s, "create_vault", password=MASTER)["ok"])
        self.ui(s, "lock")
        s2 = self.svc(kr=kr)
        kr.block = True
        t = threading.Thread(target=s2.auto_unlock_at_start, daemon=True)
        t.start()
        self.assertTrue(kr.entered.wait(5))
        self.assertTrue(self.ui(s2, "unlock", password=MASTER)["ok"])
        kr.release.set()
        t.join(5)
        self.assertEqual(self.ui(s2, "status")["result"]["backend"]["state"], "unlocked")


if __name__ == "__main__":
    unittest.main()


class FakeClock:
    def __init__(self):
        self.mono, self.wall = 1000.0, 1_700_000_000.0

    def advance(self, s):
        self.mono += s
        self.wall += s


class NoIdleLockByDefault(Base):
    def test_default_is_never_and_zero_is_allowed(self):
        self.assertEqual(Settings().autolock_s, 0)
        self.assertEqual(Settings.from_dict({}).autolock_s, 0)
        self.assertEqual(Settings.from_dict({"autolock_s": 0, "autolock_user_set": True}).autolock_s, 0)
        self.assertEqual(Settings.from_dict({"autolock_s": 5}).autolock_s, 0)      # below the minimum: default

    def test_a_service_with_the_default_never_locks_when_idle(self):
        from wallet.lock import LockManager
        clock = FakeClock()
        locks = []
        lm = LockManager(locks.append, Settings().autolock_s, monotonic=lambda: clock.mono, wall=lambda: clock.wall,
                         screen_locked=lambda: False)
        lm.arm()
        clock.advance(86400 * 3)
        self.assertIsNone(lm.check())
        self.assertEqual(locks, [])
        lm.set_idle(60)    # Settings > Wallet can still set one
        lm.arm()
        clock.advance(61)
        self.assertEqual(lm.check(), "idle")


class Migration(Base):
    def write(self, d):
        p = os.path.join(self.tmp.name, "settings-test.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
        return p

    def test_old_default_60_with_no_record_becomes_never_and_is_saved(self):
        p = self.write({"autolock_s": 60, "unlock_mode": "password"})
        self.assertEqual(load_settings(p).autolock_s, 0)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["autolock_s"], 0)
        self.assertEqual(load_settings(p).autolock_s, 0)

    def test_old_code_default_300_is_migrated_too(self):
        self.assertEqual(load_settings(self.write({"autolock_s": 300})).autolock_s, 0)

    def test_a_value_the_user_chose_is_left_alone(self):
        p = self.write({"autolock_s": 60, "autolock_user_set": True})
        self.assertEqual(load_settings(p).autolock_s, 60)
        self.assertEqual(load_settings(self.write({"autolock_s": 900})).autolock_s, 900)

    def test_choosing_60_in_settings_sticks_across_restart(self):
        s = self.created(settings=Settings())
        self.assertTrue(self.ui(s, "set_settings", autolock_s=60)["ok"])
        self.assertEqual(s.settings.autolock_s, 60)
        self.assertTrue(s.settings.autolock_user_set)
        self.assertEqual(load_settings().autolock_s, 60)


class SilentReunlock(Base):
    def make(self):
        from wallet.lock import LockManager
        self.clock = FakeClock()
        vault = LocalVault(self.vpath, keystore=Keystore(self.kr), kdf=KdfParams.minimum())
        lm = LockManager(lambda r: None, 60, monotonic=lambda: self.clock.mono, wall=lambda: self.clock.wall,
                         screen_locked=lambda: False)
        s = WalletService(vault, Settings(autolock_s=60, autolock_user_set=True), AuditLog(self.apath),
                          clock=lambda: self.clock.mono, lock_manager=lm)
        self.assertTrue(self.ui(s, "create_vault", password=MASTER)["ok"])
        return s

    def hints(self, s):
        return s.handle_request({"id": 1, "token": s.tokens["daemon"], "method": "list_hints", "params": {}})

    def test_request_after_an_idle_lock_unlocks_silently(self):
        s = self.make()
        self.clock.advance(61)
        self.assertEqual(s.lockman.check(), "idle")
        self.assertEqual(s.backend.status()["state"], "locked")
        r = self.hints(s)
        self.assertTrue(r["ok"], r)
        self.assertEqual(s.backend.status()["state"], "unlocked")
        self.assertEqual(s.audit.tail(1)[0]["mode"], "auto")

    def test_not_after_the_lock_button(self):
        s = self.make()
        self.ui(s, "lock")
        self.assertEqual(self.hints(s)["error"]["code"], "locked")
        self.assertTrue(self.ui(s, "unlock", password=MASTER)["ok"])     # a typed unlock clears the manual lock
        s._lock("idle")
        self.assertTrue(self.hints(s)["ok"])

    def test_not_when_the_switch_is_off(self):
        s = self.make()
        self.ui(s, "set_settings", auto_unlock=False)
        s._lock("idle")
        self.assertEqual(self.hints(s)["error"]["code"], "locked")

    def test_keyring_down_fails_locked_and_is_not_asked_again_for_a_while(self):
        s = self.make()
        s._lock("idle")
        self.kr.fail = RuntimeError("keyring is locked")
        self.assertEqual(self.hints(s)["error"]["code"], "locked")
        self.kr.fail = None
        self.assertEqual(self.hints(s)["error"]["code"], "locked")      # inside the retry gap
        self.clock.advance(31)
        self.assertTrue(self.hints(s)["ok"])

    def test_reveal_still_needs_the_master_password_after_a_silent_unlock(self):
        s = self.make()
        self.ui(s, "put_item", handle="card:hdfc", fields={"number": "4111111111111111", "exp": "12/30", "name": "N L"},
                origins=["https://shop.test"])
        s._lock("idle")
        r = self.ui(s, "reveal", handle="card:hdfc")
        self.assertFalse(r["ok"])                                       # no password given: refused
        r = self.ui(s, "reveal", handle="card:hdfc", password="wrong password here")
        self.assertFalse(r["ok"])
        r = self.ui(s, "reveal", handle="card:hdfc", password=MASTER)
        self.assertTrue(r["ok"], r)
