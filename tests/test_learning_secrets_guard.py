import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import secrets_guard as sg  # noqa: E402
from learning.core import Kind, Origin  # noqa: E402
from learning.testing import skill_draft, temp_learner, user_ctx  # noqa: E402

GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


class Positives(unittest.TestCase):
    def kinds(self, t):
        return {f.kind for f in sg.scan(t)}

    def test_each_class(self):
        cases = {
            "sk-proj-abcdEFGH1234ijklMNOP5678": "openai-style key",
            GH: "github token",
            "xoxb-123456789012-abcdefghijkl": "slack token",
            "AKIAIOSFODNN7EXAMPLE": "aws key id",
            "AIza" + "SyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY": "google api key",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r": "jwt",
            "Authorization: Bearer abcdef0123456789abcdef.xyz": "bearer token",
            "my password is hunter22": "password",
            "pass: s3cretWord": "password",
            "the otp is 482913": "one-time code",
            "card 4111 1111 1111 1111": "card number",
            "use 9fK2mQ8xLp3ZvB7nRt5YwC1dHs": "high-entropy token",
        }
        for text, kind in cases.items():
            self.assertIn(kind, self.kinds(text), text)

    def test_pem_block(self):
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu\n-----END RSA PRIVATE KEY-----"
        f = sg.scan("here " + pem + " ok")
        self.assertEqual(f[0].kind, "private key block")
        self.assertNotIn("MIIB", sg.redact("here " + pem))

    def test_keyword_pattern_from_nimbusd(self):
        self.assertTrue(sg.contains_secret('api_key: "zzzz9999"'))
        self.assertTrue(sg.contains_secret("client_secret=abcd1234"))

    def test_spans_point_at_value(self):
        t = "my password is hunter22 ok"
        f = sg.scan(t)[0]
        self.assertEqual(t[f.span[0]:f.span[1]], "hunter22")


class Negatives(unittest.TestCase):
    def test_plain(self):
        for t in ["open firefox and go to youtube", "when I say lights out, turn off the screen",
                  "remember that I like tea in the morning", "the password field is empty",
                  "password is required", "the token is invalid", "my phone is 98765 43210",
                  "call me at 555-1234", "version 3.12.1 released on 2026-12-19"]:
            self.assertFalse(sg.contains_secret(t), t)

    def test_paths_urls_hashes(self):
        for t in ["open /home/nicolas/Documents/ProjectsFolderNameNumber2026Final/notes.txt",
                  "C:\\Users\\Nicolas\\Documents\\VeryLongFolderNameWithMixedCase2026\\file.docx",
                  "go to https://example.com/a/Bq9Xk2LmP7vR4tYw8ZcD1fHs3J/page",
                  "git checkout 3f2a9c1", "commit a1b2c3d4e5f6", "revert 9fceb02d0ae598e95dc970b74767f19372d61af8",
                  "some_long_snake_case_function_name_here", "internationalization_and_localization_support",
                  "ProjectDirectoryNameWithoutAnyDigits", "2026-12-19T10:20:30.123456789"]:
            self.assertFalse(sg.contains_secret(t), t)

    def test_luhn_edges(self):
        self.assertTrue(sg.contains_secret("4111111111111111"))
        self.assertTrue(sg.contains_secret("4111-1111-1111-1111"))
        self.assertTrue(sg.contains_secret("4222222222222"))               # 13 digits, valid
        self.assertFalse(sg.contains_secret("4111111111111112"))          # fails Luhn
        self.assertFalse(sg.contains_secret("411111111111"))              # 12 digits
        self.assertFalse(sg.contains_secret("41111111111111111111"))      # 20 digits
        self.assertFalse(sg.contains_secret("0000000000000000"))          # luhn-valid but all same digit
        self.assertFalse(sg.contains_secret("1700000000123457"))          # timestamp-ish, fails Luhn

    def test_non_str(self):
        self.assertEqual(sg.scan(None), [])
        self.assertEqual(sg.redact(None), "")


class Redact(unittest.TestCase):
    def test_redact_removes_value_keeps_context(self):
        r = sg.redact(f"password is hunter22 and token {GH} and card 4111111111111111")
        for s in ("hunter22", GH, "4111111111111111"):
            self.assertNotIn(s, r)
        self.assertIn("password is", r)
        self.assertEqual(r.count(sg.REDACTED), 3)

    def test_redact_clean_is_identity(self):
        self.assertEqual(sg.redact("open firefox"), "open firefox")

    def test_redact_idempotent(self):
        once = sg.redact("password is hunter22")
        self.assertEqual(sg.redact(once), once)


class PasswordField(unittest.TestCase):
    def test_elements(self):
        yes = [{"type": "password"}, {"role": "password text"}, {"role": "edit", "name": "Password"},
               {"role": "textbox", "placeholder": "Enter your passphrase"}, {"autocomplete": "current-password"},
               {"is_password": True}, {"element": {"input_type": "password"}}, "Confirm password", "CVV"]
        no = [{"type": "text", "name": "Username"}, {"role": "link", "name": "Forgot password?"},
              {"role": "button", "name": "Show password"}, {"type": "checkbox", "name": "Remember password"},
              {"role": "edit", "name": "Search"}, "Email address", None, {}]
        for x in yes:
            self.assertTrue(sg.is_password_field(x), x)
        for x in no:
            self.assertFalse(sg.is_password_field(x), x)

    def test_ctx(self):
        with temp_learner() as L:
            self.assertTrue(sg.is_password_field(user_ctx(L, "type it", window="Authentication Required")))
            self.assertFalse(sg.is_password_field(user_ctx(L, "type it", window="Firefox")))


class Actions(unittest.TestCase):
    def test_action_flags(self):
        self.assertTrue(sg.scan_action({"do": "type", "text": "hi", "field": {"type": "password"}}))
        self.assertTrue(sg.scan_action({"do": "type", "text": "x", "password": True}))
        self.assertTrue(sg.scan_action({"do": "run", "args": {"cmd": f"curl -H 'Authorization: Bearer {GH}' x"}}))
        self.assertTrue(sg.scan_action({"do": "login", "args": {"password": "hunter22"}}))
        self.assertTrue(sg.scan_action({"do": "type", "steps": [{"args": {"text": "card 4111 1111 1111 1111"}}]}))

    def test_clean_action(self):
        self.assertEqual(sg.scan_action({"do": "open", "args": {"target": "firefox"}}), [])
        self.assertEqual(sg.scan_action({"do": "type", "text": "hello", "field": {"name": "Search"}}), [])
        self.assertEqual(sg.scan_action({"do": "login", "args": {"password": ""}}), [])


class Service(unittest.TestCase):
    def test_registered_under_both_names(self):
        with temp_learner(register=sg) as L:
            self.assertIs(L.service("secrets_guard"), L.service("secrets"))
            self.assertTrue(L.service("secrets").contains_secret("pass: abcd1234"))

    def test_register_twice_ok(self):
        with temp_learner(register=sg) as L:
            sg.register(L)
            self.assertTrue(L.has_service("secrets"))

    def test_prewrite(self):
        with temp_learner(register=sg) as L:
            ctx = user_ctx(L, "x")
            self.assertIsNone(sg.prewrite(ctx, skill_draft("lights out")))
            self.assertEqual(sg.prewrite(ctx, skill_draft("login", text="my password is hunter22")), sg.REFUSAL)
            self.assertEqual(sg.prewrite(ctx, skill_draft("login", steps=[{"do": "type", "args": {"text": GH}}])), sg.REFUSAL)
            self.assertEqual(sg.REFUSAL, "I will not store that")

    def test_propose_refuses_and_stores_nothing(self):
        with temp_learner(register=sg) as L:
            ctx = user_ctx(L, "remember", Origin.user_voice)
            v = L.propose(ctx, skill_draft("login", text="my password is hunter22"))
            self.assertEqual(v.op.name, "REJECT")
            self.assertEqual(L.store.find(Kind.skill), [])
            blob = " ".join(str(r) for r in L.store.changelog())
            self.assertNotIn("hunter22", blob)


class Adversarial(unittest.TestCase):
    def test_more_secret_classes_are_caught(self):
        for t in ("passcode 123456", "pw: hunter22", "postgres://user:pa55w0rd@host/db",
                  "the password for wifi is blue-sky-42", "cvv 123", "my ssn is 123-45-6789",
                  "Authorization: Basic dXNlcjpwYXNzd29yZA==", "IBAN GB82WEST12345698765432",
                  "password Tr0ub4dor&3", "wallet key 0x" + "4c0883a69102937d6231471b5dbb6204" * 2,
                  "recovery phrase: apple banana cherry dog eel fig goat hat ice jam kite lamp"):
            self.assertTrue(sg.scan(t), t)

    def test_unicode_tricks_do_not_dodge(self):
        self.assertTrue(sg.scan("sk\u200b-abcdefghijklmnopqrstuvwx"))
        self.assertTrue(sg.scan("\uff30\uff21\uff33\uff33\uff37\uff2f\uff32\uff24 is hunter2"))
        red = sg.redact("\uff30\uff21\uff33\uff33\uff37\uff2f\uff32\uff24 is hunter2")
        self.assertNotIn("hunter2", red)

    def test_ordinary_teaching_is_not_a_secret(self):
        for t in ("shortcut key: ctrl+t", "when I say tabs press key = enter", "the token: refresh",
                  "the secret: sauce", "how to reset password", "call 555 123 4567",
                  "open /home/nicolas/Documents/Report_final_v2.pdf"):
            self.assertEqual(sg.scan(t), [], t)

    def test_fast_on_big_input(self):
        import time
        t = time.time()
        sg.scan("open the app and click login " * 700)
        self.assertLess(time.time() - t, 0.25)


if __name__ == "__main__":
    unittest.main()
