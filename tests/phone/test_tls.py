import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import tls  # noqa: E402


class Tailscale(unittest.TestCase):
    def test_tailnet_ip_from_tailscale_cli(self):
        with mock.patch.object(tls, "find_tailscale", return_value="/usr/bin/tailscale"):
            self.assertEqual(tls.tailnet_ip(lambda c, t=6: "100.101.102.103\n"), "100.101.102.103")

    def test_tailnet_ip_ignores_non_tailnet(self):
        with mock.patch.object(tls, "find_tailscale", return_value=None):
            self.assertIsNone(tls.tailnet_ip(lambda c, t=6: "inet 8.8.8.8/24 inet 192.168.0.4/24 inet 100.200.1.1/32"))
            self.assertEqual(tls.tailnet_ip(lambda c, t=6: "inet 100.64.2.3/32"), "100.64.2.3")

    def test_dns_name(self):
        with mock.patch.object(tls, "find_tailscale", return_value="/ts"):
            self.assertEqual(tls.tailnet_dns_name(lambda c, t=6: '{"Self":{"DNSName":"pc.tail1234.ts.net."}}'), "pc.tail1234.ts.net")
            self.assertIsNone(tls.tailnet_dns_name(lambda c, t=6: "not json"))

    def test_serve_never_uses_funnel(self):
        args = tls.serve_args(8790, 8443)
        self.assertEqual(args[0], "serve")
        self.assertNotIn("funnel", " ".join(args))
        self.assertIn("http://127.0.0.1:8790", args)

    def test_serve_apply_checks_status(self):
        calls = []

        def runner(cmd, timeout=6):
            calls.append(cmd)
            if "status" in cmd and cmd[1] == "status":
                return '{"Self":{"DNSName":"pc.t.ts.net."}}'
            if cmd[1:3] == ["serve", "status"]:
                return "https://pc.t.ts.net:8443 -> http://127.0.0.1:8790"
            return ""
        with mock.patch.object(tls, "find_tailscale", return_value="/ts"):
            self.assertEqual(tls.serve_apply(8790, 8443, runner), (True, "https://pc.t.ts.net:8443"))
            self.assertFalse(tls.serve_apply(9999, 8443, runner)[0])
            tls.serve_off(8443, runner)
        self.assertEqual(calls[-1], ["/ts", "serve", "--https=8443", "off"])

    def test_serve_apply_without_tailscale(self):
        with mock.patch.object(tls, "find_tailscale", return_value=None):
            self.assertFalse(tls.serve_apply(1)[0])


class Certs(unittest.TestCase):
    def test_selfsigned_made_reused_and_private(self):
        d = tempfile.mkdtemp()
        got = tls.selfsigned(d, ["127.0.0.1", "localhost"])
        self.assertTrue(got)
        cert, key = got
        if os.name != "nt":
            self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        fp = tls.cert_fingerprint(cert)
        self.assertRegex(fp, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        self.assertEqual(tls.selfsigned(d, ["localhost", "127.0.0.1"]), got)      # same hosts: reused
        self.assertEqual(tls.cert_fingerprint(cert), fp)
        tls.selfsigned(d, ["127.0.0.1", "100.64.0.9"])                              # new host: regenerated
        self.assertNotEqual(tls.cert_fingerprint(cert), fp)
        self.assertTrue(tls.server_context(cert, key))

    def test_python_fallback_when_no_openssl(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(tls.shutil, "which", return_value=None):
            got = tls.selfsigned(d, ["127.0.0.1"])
        self.assertTrue(got and tls.server_context(*got))


class Plans(unittest.TestCase):
    def test_loopback_is_plain(self):
        p = tls.make_context(tempfile.mkdtemp(), "127.0.0.1", "local", "auto")
        self.assertIsNone(p.ctx)
        self.assertEqual(p.warning, "")

    def test_tailnet_falls_back_to_selfsigned_with_warning(self):
        with mock.patch.object(tls, "find_tailscale", return_value=None):
            p = tls.make_context(tempfile.mkdtemp(), "127.0.0.2", "tailnet", "auto")
        self.assertIsNotNone(p.ctx)
        self.assertEqual(p.kind, "selfsigned")
        self.assertIn("Self-signed", p.warning)
        self.assertTrue(p.fingerprint)

    def test_tailnet_prefers_tailscale_cert(self):
        d = tempfile.mkdtemp()
        sc = tls.selfsigned(d, ["pc.t.ts.net"])  # stand-in for what `tailscale cert` would write

        def fake_cert(folder, name, runner=None):
            return sc
        with mock.patch.object(tls, "find_tailscale", return_value="/ts"), mock.patch.object(tls, "tailscale_cert", fake_cert):
            p = tls.make_context(tempfile.mkdtemp(), "100.64.0.9", "tailnet", "auto", dns_name="pc.t.ts.net")
        self.assertEqual((p.kind, p.host, p.warning), ("tailscale", "pc.t.ts.net", ""))

    def test_selfsigned_mode_skips_tailscale_cert(self):
        with mock.patch.object(tls, "tailscale_cert", side_effect=AssertionError("must not be called")):
            p = tls.make_context(tempfile.mkdtemp(), "127.0.0.2", "tailnet", "self-signed", dns_name="pc.t.ts.net")
        self.assertEqual(p.kind, "selfsigned")

    def test_plain_http_on_lan_refused(self):
        with self.assertRaises(ValueError):
            tls.make_context(tempfile.mkdtemp(), "192.168.0.4", "lan", "off")
        p = tls.make_context(tempfile.mkdtemp(), "192.168.0.4", "lan", "off", allow_http=True)
        self.assertIsNone(p.ctx)
        self.assertTrue(p.warning)

    def test_no_cert_tools_on_lan_refused_on_tailnet_plain(self):
        with mock.patch.object(tls, "selfsigned", return_value=None), mock.patch.object(tls, "find_tailscale", return_value=None):
            with self.assertRaises(ValueError):
                tls.make_context(tempfile.mkdtemp(), "192.168.0.4", "lan", "auto")
            p = tls.make_context(tempfile.mkdtemp(), "100.64.0.9", "tailnet", "auto")
            self.assertIsNone(p.ctx)
            self.assertTrue(p.warning)


if __name__ == "__main__":
    unittest.main()
