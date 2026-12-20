"""phone/reach.py: honest reachability per path and the one-click firewall fix. Every branch runs against FakeCtx and an
in-memory file map: the real firewall, pkexec and tailscale are never touched.

Run:  PYTHONPATH=. python3 -m unittest tests.test_phone_reach
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from installer.testing import FakeCtx  # noqa: E402
from phone import reach  # noqa: E402

INCIDENT_CONF = """#!/usr/sbin/nft -f
flush ruleset
table inet filter {
\tchain input {
\t\ttype filter hook input priority filter; policy drop;
\t\tiif lo accept
\t\tct state established,related accept
\t\ttcp dport 22 accept
\t}
\tchain forward {
\t\ttype filter hook forward priority filter; policy drop;
\t}
}
"""
TS_CONF = INCIDENT_CONF.replace("\t\ttcp dport 22 accept\n", "\t\ttcp dport 22 accept\n\t\tiifname \"tailscale0\" accept\n")
OPEN_CONF = INCIDENT_CONF.replace("\t\ttcp dport 22 accept\n", "\t\ttcp dport 22 accept\n\t\tip saddr 192.168.0.0/24 tcp dport 8790 accept\n")
ACCEPT_CONF = INCIDENT_CONF.replace("policy drop;\n\t\tiif lo", "policy accept;\n\t\tiif lo")

LAN = {"ip": "192.168.0.61", "port": 8790, "kind": "lan", "tls": True, "host": "192.168.0.61", "note": "", "fingerprint": "AA:BB", "cert": "selfsigned"}
TS_L = {"ip": "100.72.65.42", "port": 8790, "kind": "tailnet", "tls": True, "host": "pc.tail1234.ts.net", "note": "", "fingerprint": "CC:DD", "cert": "tailscale"}
LOOP = {"ip": "127.0.0.1", "port": 8790, "kind": "local", "tls": False, "host": "127.0.0.1", "note": "", "fingerprint": None, "cert": "none"}


def tsjson(state="Running", phones=(), https=True, online=True):
    peers = {}
    for i, (name, os_, on, seen_days) in enumerate(phones):
        ls = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seen_days * 86400))
        peers[f"nodekey:{i}"] = {"HostName": name, "OS": os_, "Online": on, "LastSeen": ls}
    return json.dumps({"BackendState": state, "Self": {"DNSName": "pc.tail1234.ts.net.", "Online": online, "TailscaleIPs": ["100.72.65.42"]},
                       "CertDomains": ["pc.tail1234.ts.net"] if https else [], "Peer": peers})


def files(**kw):
    m = {"/etc/nftables.conf": INCIDENT_CONF}
    m.update(kw)
    return lambda p: m.get(p)


def ctx_nft(**kw):
    c = FakeCtx(have={"nft", "ip", "systemctl", "tailscale", "pkexec", "pgrep"})
    c.script(("ip", "-4", "-o", "addr"), (0, "2: eth0    inet 192.168.0.61/24 brd 192.168.0.255 scope global eth0\n"))
    c.script(("systemctl", "is-active", "nftables"), (0, "active\n"))
    c.script(("systemctl", "is-active"), (3, "inactive\n"))
    c.script(("nft", "list", "ruleset"), (1, "Operation not permitted"))      # not root: the real ruleset is unreadable
    c.script(("tailscale", "status"), (0, tsjson()))
    c.script(("pgrep",), (0, "1234\n"))                                       # a polkit agent is running
    for k, v in kw.items():
        c.script(tuple(k.split("_")), v)
    return c


class Parse(unittest.TestCase):
    def test_incident_ruleset_drops_the_lan_port(self):
        p = reach.parse_nft(INCIDENT_CONF, 8790, "192.168.0.0/24")
        self.assertTrue(p["filtering"])
        self.assertFalse(p["allowed"])

    def test_ssh_alone_is_not_the_port(self):
        self.assertFalse(reach.parse_nft(INCIDENT_CONF, 8790, "192.168.0.0/24")["allowed"])
        self.assertTrue(reach.parse_nft(INCIDENT_CONF, 22, "192.168.0.0/24")["allowed"])

    def test_loopback_accept_is_not_for_a_phone(self):
        self.assertFalse(reach.parse_nft("table inet f {\n chain input {\n type filter hook input priority 0; policy drop;\n iif lo accept\n }\n}", 8790, "192.168.0.0/24")["allowed"])

    def test_subnet_scoped_rule_opens_the_lan_only(self):
        self.assertTrue(reach.parse_nft(OPEN_CONF, 8790, "192.168.0.0/24")["allowed"])
        self.assertFalse(reach.parse_nft(OPEN_CONF, 8790, "10.0.0.0/24")["allowed"])
        self.assertFalse(reach.parse_nft(OPEN_CONF, 8790, "100.64.0.0/10", "tailscale0")["allowed"])

    def test_interface_rule_lets_tailscale_in_but_not_the_lan(self):
        self.assertTrue(reach.parse_nft(TS_CONF, 8790, "100.64.0.0/10", "tailscale0")["allowed"])
        self.assertFalse(reach.parse_nft(TS_CONF, 8790, "192.168.0.0/24")["allowed"])

    def test_port_set_and_range(self):
        c = INCIDENT_CONF.replace("tcp dport 22 accept", "tcp dport { 22, 8000-9000 } accept")
        self.assertTrue(reach.parse_nft(c, 8790, "192.168.0.0/24")["allowed"])

    def test_policy_accept_means_no_firewall_in_effect(self):
        p = reach.parse_nft(ACCEPT_CONF, 8790, "192.168.0.0/24")
        self.assertFalse(p["filtering"])
        self.assertTrue(p["allowed"])

    def test_trailing_drop_blocks_even_with_policy_accept(self):
        c = ACCEPT_CONF.replace("\t\ttcp dport 22 accept\n", "\t\ttcp dport 22 accept\n\t\tdrop\n")
        self.assertFalse(reach.parse_nft(c, 8790, "192.168.0.0/24")["allowed"])


class NftEdit(unittest.TestCase):
    RULE = reach.nft_rule_line("192.168.0.0/24", 8790)

    def test_insert_after_policy_line_and_keep_every_other_rule(self):
        new = reach.nft_edit(INCIDENT_CONF, self.RULE, table="filter", chain="input")
        self.assertIn("flush ruleset", new)                     # the user's own flush stays; Nimbus adds none of its own
        self.assertEqual(new.count("nimbus-phone begin"), 1)
        lines = new.splitlines()
        i = next(n for n, l in enumerate(lines) if "policy drop" in l and "forward" not in l)
        self.assertIn("nimbus-phone begin", lines[i + 1])
        self.assertIn("tcp dport 22 accept", new)
        self.assertTrue(reach.parse_nft(new, 8790, "192.168.0.0/24")["allowed"])

    def test_twice_is_once_and_remove_restores_the_file(self):
        once = reach.nft_edit(INCIDENT_CONF, self.RULE, table="filter", chain="input")
        twice = reach.nft_edit(once, self.RULE, table="filter", chain="input")
        self.assertEqual(once, twice)
        self.assertEqual(reach.nft_edit(once, "", remove=True), INCIDENT_CONF)

    def test_no_such_chain_returns_none(self):
        self.assertIsNone(reach.nft_edit("table inet x {\n}\n", self.RULE, table="filter", chain="input"))

    def test_other_tables_chain_input_is_not_used(self):
        conf = "table ip other {\n\tchain input {\n\t\ttype filter hook input priority 0; policy accept;\n\t}\n}\n" + INCIDENT_CONF
        new = reach.nft_edit(conf, self.RULE, table="filter", chain="input")
        self.assertGreater(new.index("nimbus-phone begin"), new.index("table inet filter"))


class Firewalls(unittest.TestCase):
    def test_nft_conf_only_says_probably_blocked(self):
        fw = reach.firewall_state(ctx_nft(), 8790, "192.168.0.0/24", files())
        self.assertEqual((fw["kind"], fw["port"], fw["live"]), ("nftables", "probably_blocked", False))
        self.assertTrue(fw["can_fix"])
        self.assertEqual(fw["chain"]["table"], "filter")

    def test_nft_live_ruleset_is_blocked_for_certain(self):
        c = ctx_nft()
        c.scripts = [s for s in c.scripts if s[0] != ("nft", "list", "ruleset")]
        c.script(("nft", "list", "ruleset"), (0, INCIDENT_CONF.replace("flush ruleset\n", "")))
        fw = reach.firewall_state(c, 8790, "192.168.0.0/24", files())
        self.assertEqual((fw["port"], fw["live"]), ("blocked", True))

    def test_nft_with_our_rule_is_likely_open_and_offers_close(self):
        fw = reach.firewall_state(ctx_nft(), 8790, "192.168.0.0/24", files(**{"/etc/nftables.conf": reach.nft_edit(INCIDENT_CONF, TestRule, table="filter")}))
        self.assertEqual(fw["port"], "likely")
        self.assertTrue(fw["nimbus_rule"])

    def test_nft_unreadable_everywhere(self):
        fw = reach.firewall_state(ctx_nft(), 8790, "192.168.0.0/24", files(**{"/etc/nftables.conf": None}))
        self.assertEqual(fw["port"], "unknown")

    def test_nothing_installed_means_no_firewall(self):
        fw = reach.firewall_state(FakeCtx(have=set()), 8790, "192.168.0.0/24", lambda p: None)
        self.assertEqual((fw["kind"], fw["port"]), ("none", "open"))

    def test_firewalld_blocked_and_open(self):
        c = FakeCtx(have={"firewall-cmd"})
        c.script(("firewall-cmd", "--state"), (0, "running\n"))
        c.script(("firewall-cmd", "--list-all"), (0, "public (default)\n  ports: 22/tcp\n  rich rules: \n"))
        self.assertEqual(reach.firewall_state(c, 8790, "192.168.0.0/24", lambda p: None)["port"], "blocked")
        c.scripts.pop()
        c.script(("firewall-cmd", "--list-all"), (0, 'public\n  ports: 22/tcp\n  rich rules: \n\trule family="ipv4" source address="192.168.0.0/24" port port="8790" protocol="tcp" accept\n'))
        fw = reach.firewall_state(c, 8790, "192.168.0.0/24", lambda p: None)
        self.assertEqual(fw["port"], "open")
        self.assertTrue(fw["nimbus_rule"])

    def test_ufw_status_blocked_open_and_unreadable(self):
        c = FakeCtx(have={"ufw", "systemctl"})
        c.script(("systemctl", "is-active", "ufw"), (0, "active\n"))
        c.script(("ufw", "status"), (0, "Status: active\n\nTo   Action  From\n22/tcp  ALLOW  Anywhere\n"))
        self.assertEqual(reach.firewall_state(c, 8790, "192.168.0.0/24", lambda p: None)["port"], "blocked")
        c.scripts.pop()
        c.script(("ufw", "status"), (0, "Status: active\n\n8790/tcp  ALLOW  192.168.0.0/24\n"))
        self.assertEqual(reach.firewall_state(c, 8790, "192.168.0.0/24", lambda p: None)["port"], "open")
        c.scripts.pop()
        c.script(("ufw", "status"), (1, "ERROR: You need to be root"))
        fw = reach.firewall_state(c, 8790, "192.168.0.0/24", files(**{"/etc/default/ufw": 'DEFAULT_INPUT_POLICY="DROP"\n', "/etc/ufw/user.rules": None}))
        self.assertEqual(fw["port"], "probably_blocked")

    def test_ufw_inactive_falls_through(self):
        c = FakeCtx(have={"ufw", "systemctl"})
        c.script(("systemctl", "is-active"), (3, "inactive\n"))
        self.assertEqual(reach.firewall_state(c, 8790, None, lambda p: None)["kind"], "none")

    def test_windows_rule_present_and_absent(self):
        def q(rules, net="Private", enabled="True"):
            return (0, json.dumps({"profiles": [{"Name": "Private", "Enabled": enabled, "In": "Block"}], "rules": rules,
                                   "net": [{"Name": "home", "Category": net}]}))
        c = FakeCtx(os="windows")
        c.script(("powershell",), q([]))
        self.assertEqual(reach.firewall_state(c, 8790, None)["port"], "blocked")
        c = FakeCtx(os="windows")
        c.script(("powershell",), q([{"Name": reach.RULE_NAME, "Profile": "Private", "Port": "8790", "Proto": "TCP", "Remote": "LocalSubnet", "Program": ""}]))
        fw = reach.firewall_state(c, 8790, None)
        self.assertEqual(fw["port"], "open")
        self.assertTrue(fw["nimbus_rule"])
        c = FakeCtx(os="windows")
        c.script(("powershell",), q([{"Name": "Python", "Profile": "Private", "Port": "Any", "Proto": "TCP", "Remote": "Any", "Program": "C:\\Py\\python.exe"}]))
        self.assertEqual(reach.check_windows(c, 8790, "C:\\Py\\python.exe")["port"], "open")
        c = FakeCtx(os="windows")
        c.script(("powershell",), q([], net="Public"))
        fw = reach.firewall_state(c, 8790, None)
        self.assertEqual((fw["port"], fw["network"]), ("blocked", "public"))
        c = FakeCtx(os="windows")
        c.script(("powershell",), q([], enabled="False"))
        self.assertEqual(reach.firewall_state(c, 8790, None)["port"], "open")
        c = FakeCtx(os="windows")
        c.script(("powershell",), (1, "boom"))
        self.assertEqual(reach.firewall_state(c, 8790, None)["port"], "unknown")


TestRule = reach.nft_rule_line("192.168.0.0/24", 8790)


class Tailscale(unittest.TestCase):
    def ts(self, js, have=("tailscale",)):
        c = FakeCtx(have=set(have))
        c.script(("tailscale", "status"), (0, js))
        return reach.tailscale_state(c)

    def test_missing(self):
        self.assertFalse(reach.tailscale_state(FakeCtx(have=set()))["installed"])

    def test_stopped(self):
        s = self.ts(tsjson(state="Stopped"))
        self.assertTrue(s["installed"])
        self.assertFalse(s["up"])

    def test_phone_offline_for_18_days(self):
        s = self.ts(tsjson(phones=[("iPhone", "iOS", False, 18)]))
        self.assertTrue(s["up"])
        self.assertEqual(len(s["phones"]), 1)
        self.assertFalse(s["any_phone_online"])
        self.assertIn("18 days ago", reach.ago(s["phones"][0]["last_seen_s"]))

    def test_iphone_named_localhost_uses_its_tailnet_name(self):
        j = json.loads(tsjson(phones=[("localhost", "iOS", True, 0)]))
        j["Peer"]["nodekey:0"]["DNSName"] = "iphone182.pc.ts.net."
        s = self.ts(json.dumps(j))
        self.assertEqual(s["phones"][0]["name"], "iphone182")

    def test_ufw_does_not_decide_tailscale_traffic(self):
        c = FakeCtx(have={"ufw", "systemctl"})
        c.script(("systemctl", "is-active", "ufw"), (0, "active\n"))
        c.script(("ufw", "status"), (1, "ERROR: You need to be root"))
        rd = files(**{"/etc/default/ufw": 'DEFAULT_INPUT_POLICY="DROP"\n', "/etc/ufw/user.rules": None})
        self.assertEqual(reach.firewall_state(c, 8790, "192.168.0.0/24", rd, "lan")["port"], "probably_blocked")
        self.assertEqual(reach.firewall_state(c, 8790, "192.168.0.0/24", rd, "tailnet")["port"], "likely")

    def test_laptops_are_not_phones(self):
        s = self.ts(tsjson(phones=[("mac", "macOS", True, 0), ("Pixel", "android", True, 0)]))
        self.assertEqual([p["name"] for p in s["phones"]], ["Pixel"])
        self.assertTrue(s["any_phone_online"])

    def test_https_certs_flag(self):
        self.assertTrue(self.ts(tsjson(https=True))["https"])
        self.assertFalse(self.ts(tsjson(https=False))["https"])


def snap(c=None, listeners=(LOOP, TS_L, LAN), serve=None, cfg=None, read=None, **kw):
    return reach.snapshot(c or ctx_nft(), listeners=list(listeners), serve_url=serve, cfg=cfg if cfg is not None else {"allow_lan": True, "port": 8790},
                          read=read or files(), **kw)


def path(s, pid):
    return next(p for p in s["paths"] if p["id"] == pid)


class Snapshot(unittest.TestCase):
    def test_the_real_incident(self):
        c = ctx_nft()
        c.scripts = [x for x in c.scripts if x[0] != ("tailscale", "status")]
        c.script(("tailscale", "status"), (0, tsjson(phones=[("iPhone", "iOS", False, 18)])))
        s = snap(c)
        self.assertEqual(s["headline"]["level"], "bad")
        self.assertNotIn("can reach", s["headline"]["title"].replace("cannot reach", ""))
        home, ts = path(s, "home"), path(s, "tailscale")
        self.assertEqual(home["state"], "probably_blocked")
        self.assertEqual(home["action"]["id"], "fix_firewall")
        self.assertEqual(ts["state"], "probably_blocked")  # the same firewall also drops tailscale0 traffic in this conf
        self.assertIsNone(s["qr_path"])
        self.assertEqual(s["subnet"], "192.168.0.0/24")

    def test_tailscale_phone_offline_message(self):
        c = ctx_nft()
        c.scripts = [x for x in c.scripts if x[0] != ("tailscale", "status")]
        c.script(("tailscale", "status"), (0, tsjson(phones=[("iPhone", "iOS", False, 18)])))
        s = snap(c, read=files(**{"/etc/nftables.conf": TS_CONF}))
        ts = path(s, "tailscale")
        self.assertEqual(ts["state"], "phone_offline")
        self.assertEqual(ts["title"], "Open Tailscale on your phone")
        self.assertIn("18 days ago", ts["detail"])
        self.assertEqual(ts["action"]["id"], "open_tailscale_phone")

    def test_green_only_when_verified(self):
        c = ctx_nft()
        c.scripts = [x for x in c.scripts if x[0] not in (("tailscale", "status"), ("nft", "list", "ruleset"))]
        c.script(("tailscale", "status"), (0, tsjson(phones=[("iPhone", "iOS", True, 0)])))
        c.script(("nft", "list", "ruleset"), (0, TS_CONF.replace("flush ruleset\n", "").replace("tcp dport 22 accept\n", "tcp dport 22 accept\n\t\tip saddr 192.168.0.0/24 tcp dport 8790 accept\n")))
        s = snap(c)
        self.assertEqual(s["headline"]["level"], "ok")
        self.assertEqual(path(s, "tailscale")["state"], "ok")
        self.assertEqual(path(s, "home")["state"], "ok")
        self.assertEqual(s["qr_path"], "tailscale")
        self.assertTrue(path(s, "tailscale")["qr"])

    def test_conf_only_open_is_yellow_not_green(self):
        s = snap(read=files(**{"/etc/nftables.conf": OPEN_CONF.replace("\t\ttcp dport 22", "\t\tiifname \"tailscale0\" accept\n\t\ttcp dport 22")}))
        self.assertEqual(path(s, "home")["state"], "likely")
        self.assertEqual(path(s, "home")["level"], "warn")
        self.assertEqual(s["headline"]["level"], "warn")

    def test_lan_seen_upgrades_likely_to_ok(self):
        s = snap(read=files(**{"/etc/nftables.conf": OPEN_CONF}), lan_seen=True)
        self.assertEqual(path(s, "home")["state"], "ok")

    def test_lan_off_offers_to_allow_it(self):
        s = snap(listeners=(LOOP, TS_L), cfg={"allow_lan": False})
        home = path(s, "home")
        self.assertEqual((home["state"], home["action"]["id"]), ("off", "enable_lan"))

    def test_loopback_is_never_a_phone_address(self):
        s = snap(read=files(**{"/etc/nftables.conf": OPEN_CONF}))
        for p in s["paths"]:
            self.assertNotIn("127.0.0.1", p["url"])
        t, fp, pid = reach.pair_target(s, [LOOP], None)
        self.assertEqual((t, pid), ("", ""))

    def test_self_signed_lan_tells_what_safari_shows(self):
        s = snap(read=files(**{"/etc/nftables.conf": OPEN_CONF}))
        home = path(s, "home")
        self.assertEqual(home["cert"], "selfsigned")
        self.assertIn("This Connection Is Not Private", home["cert_note"])
        self.assertIn("once", home["cert_note"])

    def test_serve_url_is_the_trusted_tailscale_address(self):
        s = snap(listeners=(LOOP,), serve="https://pc.tail1234.ts.net:8443", read=files(**{"/etc/nftables.conf": ACCEPT_CONF}),
                 c=ctx_tsphone())
        ts = path(s, "tailscale")
        self.assertEqual((ts["url"], ts["cert"]), ("https://pc.tail1234.ts.net:8443", "trusted"))
        self.assertNotIn("cert_note", ts)

    def test_tailscale_not_running(self):
        c = ctx_nft()
        c.scripts = [x for x in c.scripts if x[0] != ("tailscale", "status")]
        c.script(("tailscale", "status"), (0, tsjson(state="Stopped")))
        self.assertEqual(path(snap(c), "tailscale")["state"], "off")

    def test_no_phone_on_tailnet(self):
        s = snap(ctx_tsphone(phones=()), read=files(**{"/etc/nftables.conf": TS_CONF}))
        self.assertEqual(path(s, "tailscale")["state"], "no_phone")

    def test_qr_prefers_trusted_tailscale_then_lan(self):
        s = snap(read=files(**{"/etc/nftables.conf": TS_CONF.replace("tcp dport 22 accept", "tcp dport 22 accept\n\t\tip saddr 192.168.0.0/24 tcp dport 8790 accept")}),
                 c=ctx_tsphone(phones=[("iPhone", "iOS", False, 18)]))
        self.assertEqual(s["qr_path"], "home")                       # Tailscale phone offline: the QR must not point there
        url, fp, pid = reach.pair_target(s, [LOOP, TS_L, LAN], None)
        self.assertEqual((url, fp, pid), ("https://192.168.0.61:8790", "AA:BB", "home"))


def ctx_tsphone(phones=(("iPhone", "iOS", True, 0),)):
    c = ctx_nft()
    c.scripts = [x for x in c.scripts if x[0] != ("tailscale", "status")]
    c.script(("tailscale", "status"), (0, tsjson(phones=list(phones))))
    return c


class Fix(unittest.TestCase):
    def run_fix(self, c, read, fn=reach.fix_firewall, **kw):
        return fn(c, 8790, "192.168.0.0/24", read, **kw)

    def root_calls(self, c):
        return [a for a, el in c.calls if a[0] == "sh" or el]

    def test_refuses_anything_but_a_local_click(self):
        c = ctx_nft()
        for src in ("phone", "mcp", "api", "model", "remote"):
            with self.assertRaises(reach.Refused):
                reach.fix_firewall(c, 8790, "192.168.0.0/24", files(), source=src)
            with self.assertRaises(reach.Refused):
                reach.close_firewall(c, 8790, "192.168.0.0/24", files(), source=src)
        self.assertEqual([x for x in c.calls if x[1]], [])
        self.assertFalse(any(a[0] == "sh" for a, _ in c.calls))

    def test_service_command_from_a_phone_is_refused(self):
        from phone.service import PhoneService
        svc = PhoneService.__new__(PhoneService)
        svc._reach_snap = {"port": 8790, "subnet": "192.168.0.0/24"}
        res = PhoneService.reach_change(svc, True, source="phone")
        self.assertFalse(res["ok"])
        self.assertIn("on this computer", res["message"])

    def test_nftables_open_validates_inserts_backs_up_and_never_flushes(self):
        c = ctx_nft()
        with tempfile.TemporaryDirectory() as d:
            c.data_dir = lambda: d
            res = self.run_fix(c, files())
            cand = Path(d, "phone", "nftables.new").read_text()
        sh = next(a for a, _ in c.calls if a[0] == "sh")
        script = sh[2]
        self.assertTrue(script.startswith("nft -c -f "))                       # validated before anything changes
        self.assertLess(script.index("nft -c"), script.index("nft insert rule inet filter input"))
        self.assertLess(script.index("nft insert rule"), script.index("cp -p /etc/nftables.conf"))
        self.assertLess(script.index("cp -p"), script.index("cat "))
        self.assertIn("ip saddr 192.168.0.0/24 tcp dport 8790", script)
        self.assertNotIn("flush", script)
        self.assertNotIn("0.0.0.0", script)
        self.assertIn("nimbus-phone begin", cand)
        self.assertIn("flush ruleset", cand)                                   # the user's line is theirs; not removed
        self.assertTrue(res["ok"] or "still looks closed" in res["message"])

    def test_nftables_close_removes_only_ours(self):
        c = ctx_nft()
        added = reach.nft_edit(INCIDENT_CONF, TestRule, table="filter")
        with tempfile.TemporaryDirectory() as d:
            c.data_dir = lambda: d
            self.run_fix(c, files(**{"/etc/nftables.conf": added}), reach.close_firewall)
            cand = Path(d, "phone", "nftables.new").read_text()
        self.assertEqual(cand, INCIDENT_CONF)
        script = next(a for a, _ in c.calls if a[0] == "sh")[2]
        self.assertIn("nft delete rule inet filter input handle", script)
        self.assertIn("nimbus-phone", script)

    def test_pkexec_is_the_elevation_and_no_polkit_gives_a_terminal_command(self):
        c = ctx_nft()
        c.scripts = [x for x in c.scripts if x[0] != ("pgrep",)]
        c.script(("pgrep",), (1, ""))
        with tempfile.TemporaryDirectory() as d:
            c.data_dir = lambda: d
            res = self.run_fix(c, files())
        self.assertFalse(res["ok"])
        self.assertTrue(res["needs_terminal"].startswith("sudo sh -c "))
        self.assertFalse(any(el for _, el in c.calls))                         # nothing ran as root

    def test_cancelled_at_the_password_prompt(self):
        c = ctx_nft()
        c.script(("sh",), (126, ""))
        with tempfile.TemporaryDirectory() as d:
            c.data_dir = lambda: d
            res = self.run_fix(c, files())
        self.assertTrue(res["cancelled"])
        self.assertIn("Nothing was changed", res["message"])

    def test_failed_validation_leaves_things_alone(self):
        c = ctx_nft()
        c.script(("sh",), (1, "Error: syntax error"))
        with tempfile.TemporaryDirectory() as d:
            c.data_dir = lambda: d
            res = self.run_fix(c, files())
        self.assertFalse(res["ok"])
        self.assertIn("syntax error", res["detail"])

    def test_firewalld_rich_rule_permanent_then_reload(self):
        c = FakeCtx(have={"firewall-cmd", "pkexec", "pgrep"})
        c.script(("firewall-cmd", "--state"), (0, "running\n"))
        c.script(("firewall-cmd", "--list-all"), (0, "public\n  ports: 22/tcp\n  rich rules: \n"))
        c.script(("pgrep",), (0, "1\n"))
        self.run_fix(c, lambda p: None)
        script = next(a for a, _ in c.calls if a[0] == "sh")[2]
        self.assertIn("firewall-cmd --permanent --add-rich-rule=", script)
        self.assertIn("source address=\"192.168.0.0/24\"", script)
        self.assertIn("port port=\"8790\"", script)
        self.assertLess(script.index("--add-rich-rule"), script.index("--reload"))
        c2 = FakeCtx(have={"firewall-cmd", "pkexec", "pgrep"})
        c2.script(("firewall-cmd", "--state"), (0, "running\n"))
        c2.script(("firewall-cmd", "--list-all"), (0, 'public\n  ports: 22/tcp\n  rich rules: \n\trule family="ipv4" source address="192.168.0.0/24" port port="8790" protocol="tcp" accept\n'))
        c2.script(("pgrep",), (0, "1\n"))
        self.run_fix(c2, lambda p: None, reach.close_firewall)
        self.assertIn("--remove-rich-rule=", next(a for a, _ in c2.calls if a[0] == "sh")[2])

    def test_ufw_allow_from_subnet_only(self):
        c = FakeCtx(have={"ufw", "systemctl", "pkexec", "pgrep"})
        c.script(("systemctl", "is-active", "ufw"), (0, "active\n"))
        c.script(("ufw", "status"), (0, "Status: active\n22/tcp ALLOW Anywhere\n"))
        c.script(("pgrep",), (0, "1\n"))
        self.run_fix(c, lambda p: None)
        script = next(a for a, _ in c.calls if a[0] == "sh")[2]
        self.assertTrue(script.startswith("ufw allow from 192.168.0.0/24 to any port 8790 proto tcp"))
        c2 = FakeCtx(have={"ufw", "systemctl", "pkexec", "pgrep"})
        c2.script(("systemctl", "is-active", "ufw"), (0, "active\n"))
        c2.script(("ufw", "status"), (0, "Status: active\n8790/tcp  ALLOW  192.168.0.0/24  # Nimbus phone access\n"))
        c2.script(("pgrep",), (0, "1\n"))
        self.run_fix(c2, lambda p: None, reach.close_firewall)
        self.assertTrue(next(a for a, _ in c2.calls if a[0] == "sh")[2].startswith("ufw delete allow from 192.168.0.0/24"))

    def test_close_with_nothing_of_ours_does_nothing(self):
        c = ctx_nft()
        res = self.run_fix(c, files(), reach.close_firewall)
        self.assertTrue(res["ok"])
        self.assertFalse(any(a[0] == "sh" for a, _ in c.calls))

    def test_stacked_ufw_and_live_nftables_are_both_opened_in_one_prompt(self):
        c = FakeCtx(have={"ufw", "nft", "systemctl", "pkexec", "pgrep"})
        c.script(("systemctl", "is-active", "ufw"), (0, "active\n"))
        c.script(("systemctl", "is-active"), (3, "inactive\n"))
        c.script(("ufw", "status"), (0, "Status: active\n22/tcp ALLOW Anywhere\n"))
        c.script(("nft", "list", "ruleset"), (0, INCIDENT_CONF.replace("flush ruleset\n", "")))
        c.script(("pgrep",), (0, "1\n"))
        with tempfile.TemporaryDirectory() as d:
            c.data_dir = lambda: d
            self.run_fix(c, files())
        scripts = [a for a, _ in c.calls if a[0] == "sh"]
        self.assertEqual(len(scripts), 1, "one polkit prompt, not one per layer")
        self.assertIn("ufw allow from", scripts[0][2])
        self.assertIn("nft insert rule inet filter input", scripts[0][2])

    def test_an_nftables_file_nothing_loads_is_not_a_firewall(self):
        c = FakeCtx(have={"nft", "systemctl"})
        c.script(("systemctl", "is-active"), (3, "inactive\n"))
        c.script(("nft", "list", "ruleset"), (1, "Operation not permitted"))
        self.assertEqual(reach.firewall_state(c, 8790, "192.168.0.0/24", files())["kind"], "none")

    def test_no_firewall_means_nothing_to_do(self):
        c = FakeCtx(have=set())
        res = self.run_fix(c, lambda p: None)
        self.assertTrue(res["ok"])
        self.assertEqual([x for x in c.calls if x[1]], [])

    def test_no_subnet_no_change(self):
        res = reach.fix_firewall(ctx_nft(), 8790, None, files())
        self.assertFalse(res["ok"])

    def test_windows_rule_is_local_subnet_private_only_and_elevated(self):
        c = FakeCtx(os="windows")
        reach.fix_firewall(c, 8790, None)
        argv, elevated = c.calls[-1]
        self.assertTrue(elevated)
        script = argv[-1]
        self.assertIn("New-NetFirewallRule", script)
        self.assertIn("-RemoteAddress LocalSubnet", script)
        self.assertIn("-Profile Private", script)
        self.assertIn("-LocalPort 8790", script)
        self.assertIn("-Protocol TCP", script)
        self.assertNotIn("Public", script)
        self.assertNotIn("-RemoteAddress Any", script)
        c = FakeCtx(os="windows")
        reach.close_firewall(c, 8790, None)
        close = c.calls[-1][0][-1]
        self.assertIn("Remove-NetFirewallRule", close)
        self.assertNotIn("New-NetFirewallRule", close)

    def test_windows_uac_cancel(self):
        c = FakeCtx(os="windows")
        c.script(("powershell",), (1223, "The operation was canceled by the user"))
        res = reach.fix_firewall(c, 8790, None)
        self.assertTrue(res["cancelled"])


if __name__ == "__main__":
    unittest.main()


class ServiceWiring(unittest.TestCase):
    """The service: asks reach.py, tells the page, picks the QR path, and never changes a firewall for a phone."""

    def make(self, ctx, read, binds=(("127.0.0.1", "local"), ("127.0.0.2", "lan"), ("127.0.0.3", "tailnet"))):
        from phone.bridge import PhoneBridge
        from phone.service import PhoneService
        import shutil
        d = tempfile.mkdtemp(prefix="reach-svc-")
        self.addCleanup(shutil.rmtree, d, True)
        self.events = []
        svc = PhoneService(None, PhoneBridge(None), lambda ev, data=None: self.events.append((ev, data)), {"port": 0, "allow_lan": True},
                           state_dir=d, gateway_kw={"binds": list(binds), "runner": lambda cmd, t=6: ""})
        svc.settings["allow_lan"] = True
        svc.reach_ctx, svc.reach_read = ctx, read
        self.assertTrue(svc.start())
        self.addCleanup(svc.stop)
        return svc

    def test_check_tells_the_page_and_the_qr_uses_the_working_path(self):
        c = ctx_tsphone(phones=[("iPhone", "iOS", False, 18)])
        c.scripts = [x for x in c.scripts if x[0] != ("ip", "-4", "-o", "addr")]
        c.script(("ip", "-4", "-o", "addr"), (0, "2: eth0    inet 127.0.0.2/24 scope global eth0\n"))
        svc = self.make(c, files(**{"/etc/nftables.conf": INCIDENT_CONF.replace("tcp dport 22 accept", "tcp dport 22 accept\n\t\tip saddr 127.0.0.0/24 tcp dport 1-65535 accept")}))
        snap = svc.reach_check()
        ev = [d for e, d in self.events if e == "phone_reach"]
        self.assertTrue(ev and ev[-1]["headline"])
        self.assertEqual(snap["qr_path"], "home")
        svc.pair_start()
        card = [d for e, d in self.events if e == "phone_pair_card"][-1]
        self.assertEqual(card["where"], "Home Wi-Fi")
        self.assertTrue(svc._pair_url.startswith("https://127.0.0.2:"))
        self.assertIn("f=", svc._pair_url)                       # the self-signed certificate is pinned in the QR

    def test_a_phone_cannot_open_the_firewall_through_the_command_path(self):
        c = ctx_nft()
        svc = self.make(c, files())
        svc.reach_check()
        svc.command({"cmd": "phone", "what": "reach_fix", "source": "phone"})
        import threading
        for t in threading.enumerate():
            if t.name == "phone-reach":
                t.join(5)
        self.assertFalse(any(a[0] == "sh" for a, _ in c.calls))
        self.assertFalse(any(el for _, el in c.calls))
