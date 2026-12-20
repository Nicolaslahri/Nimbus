import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import signal
import subprocess
import tempfile
import unittest
from unittest import mock

import devops

SS = """LISTEN 0 511 127.0.0.1:3000 0.0.0.0:* users:(("node",pid=4242,fd=20))
LISTEN 0 511 [::1]:3000 [::]:* users:(("node",pid=4242,fd=21))
LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=900,fd=3))
LISTEN 0 4096 0.0.0.0:8080 0.0.0.0:* users:(("docker-proxy",pid=777,fd=4))
LISTEN 0 4096 0.0.0.0:5432 0.0.0.0:*
"""
NETSTAT = """Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:3000           0.0.0.0:0              LISTENING       4242
  TCP    [::]:445               [::]:0                 LISTENING       4
  TCP    127.0.0.1:50000        127.0.0.1:3000         ESTABLISHED     4242
"""
TASKLIST = '"node.exe","4242","Console","1","50,000 K"\n"System","4","Services","0","10 K"\n'
SSH_CONF = """Host *
  ServerAliveInterval 30
Host homeserver nas-box
  HostName 192.168.0.62
  User nick
  Port 2222
Host github.com
  HostName github.com
"""
PS = '{"Names":"jellyfin","Image":"jf","Status":"Up 3 hours","State":"running"}\n{"Names":"sonarr","Image":"s","Status":"Exited (1) 2 hours ago","State":"exited"}'


class FakeRun:
    """Stands in for subprocess.run: answers by the program and its first words, records every call."""

    def __init__(self, answers=None):
        self.answers, self.calls = answers or {}, []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        key = " ".join(argv)
        for k, v in self.answers.items():
            if key.startswith(k):
                if isinstance(v, Exception):
                    raise v
                rc, out = v if isinstance(v, tuple) else (0, v)
                return subprocess.CompletedProcess(argv, rc, out, "")
        raise FileNotFoundError(argv[0])

    def ran(self, prefix):
        return any(" ".join(c).startswith(prefix) for c in self.calls)


def go(args, confirm=None, fake=None):
    out = {"card": [], "say": []}
    emit = lambda k, v: out[k].append(v)
    return devops.run(args, emit, confirm), out


class Cfg(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ssh = os.path.join(self.tmp.name, "config")
        with open(self.ssh, "w") as f:
            f.write(SSH_CONF)
        self.cfgfile = os.path.join(self.tmp.name, "devops.json")
        for p in (mock.patch.object(devops, "SSH_CONFIG", self.ssh), mock.patch.object(devops, "CONFIG", self.cfgfile),
                  mock.patch.object(devops, "_sleep"), mock.patch.object(devops, "WIN", False), mock.patch.object(devops, "MAC", False)):
            p.start()
            self.addCleanup(p.stop)

    def config(self, d):
        with open(self.cfgfile, "w") as f:
            json.dump(d, f)


class Words(Cfg):
    def do(self, text):
        m = devops.match(text)
        return m[1] if m else None

    def test_ports(self):
        self.assertEqual(self.do("what is on port 3000"), {"do": "port_info", "port": 3000})
        self.assertEqual(self.do("What's running on port 8080?"), {"do": "port_info", "port": 8080})
        self.assertEqual(self.do("is port 5173 in use"), {"do": "port_info", "port": 5173})
        self.assertEqual(self.do("who is using port 22"), {"do": "port_info", "port": 22})
        self.assertEqual(self.do("kill port 8080"), {"do": "kill_port", "port": 8080, "force": False})
        self.assertEqual(self.do("please kill port 8080"), {"do": "kill_port", "port": 8080, "force": False})
        self.assertEqual(self.do("force kill port 8080"), {"do": "kill_port", "port": 8080, "force": True})
        self.assertEqual(self.do("free up port 3000")["do"], "kill_port")
        self.assertEqual(self.do("kill whatever is on port 3000")["port"], 3000)

    def test_dev_servers_and_containers(self):
        for t in ("list dev servers", "what dev servers are running", "show my dev servers", "what ports are in use"):
            self.assertEqual(self.do(t), {"do": "dev_servers"}, t)
        for t in ("list containers", "docker ps", "what containers are running", "show my docker containers"):
            self.assertEqual(self.do(t), {"do": "containers"}, t)

    def test_container_actions(self):
        self.assertEqual(self.do("restart the jellyfin container"), {"do": "c_restart", "name": "jellyfin"})
        self.assertEqual(self.do("docker restart sonarr"), {"do": "c_restart", "name": "sonarr"})
        self.assertEqual(self.do("restart container radarr"), {"do": "c_restart", "name": "radarr"})
        self.assertEqual(self.do("logs for jellyfin"), {"do": "logs", "name": "jellyfin", "host": ""})
        self.assertEqual(self.do("show the last logs of sonarr")["name"], "sonarr")
        self.assertEqual(self.do("tail jellyfin logs")["name"], "jellyfin")
        self.assertEqual(self.do("why is jellyfin crashing"), {"do": "why", "name": "jellyfin", "host": ""})
        self.assertEqual(self.do("why does sonarr keep restarting")["name"], "sonarr")
        self.assertEqual(self.do("what's wrong with sonarr")["do"], "why")
        self.assertEqual(self.do("compose up media"), {"do": "compose_up", "project": "media"})
        self.assertEqual(self.do("docker compose up"), {"do": "compose_up", "project": ""})
        self.assertEqual(self.do("docker prune"), {"do": "prune"})
        self.assertEqual(self.do("clean up docker"), {"do": "prune"})

    def test_hosts_only_when_known(self):
        self.assertEqual(self.do("is homeserver up"), {"do": "host_up", "host": "homeserver"})
        self.assertIsNone(self.do("is chrome up"))  # unknown names fall through to the other commands
        self.assertIsNone(self.do("restart jellyfin on the mainframe"))
        self.assertIsNone(self.do("is the toaster up"))
        self.config({"aliases": {"nas": "homeserver", "server": "homeserver"}, "wol": {"homeserver": "aa:bb:cc:dd:ee:ff"}})
        self.assertEqual(self.do("is the NAS up"), {"do": "host_up", "host": "homeserver"})
        self.assertEqual(self.do("restart jellyfin on the server"), {"do": "r_restart", "name": "jellyfin", "host": "homeserver"})
        self.assertEqual(self.do("why is jellyfin crashing on the server")["host"], "homeserver")
        self.assertEqual(self.do("status of nginx on the server"), {"do": "svc_status", "name": "nginx", "host": "homeserver"})
        self.assertEqual(self.do("systemctl status nginx")["host"], "")
        self.assertEqual(self.do("logs for jellyfin on the server")["host"], "homeserver")
        self.assertEqual(self.do("wake the NAS"), {"do": "wake", "name": "NAS"})
        self.assertIsNone(self.do("wake me up"))
        self.assertEqual(self.do("tailscale status"), {"do": "tailscale"})
        self.assertEqual(self.do("who is on my tailnet"), {"do": "tailscale"})

    def test_does_not_steal_ordinary_commands(self):
        for t in ("open spotify", "kill chrome", "restart the song", "what time is it", "turn on wifi", "what is the weather",
                  "is it up", "close the tab"):
            self.assertIsNone(devops.match(t), t)


class SshConfig(Cfg):
    def test_parse_skips_wildcards(self):
        h = devops.ssh_hosts()
        self.assertEqual(set(h), {"homeserver", "nas-box", "github.com"})
        self.assertEqual(h["homeserver"], {"hostname": "192.168.0.62", "user": "nick", "port": 2222})

    def test_allowlist_narrows(self):
        self.config({"hosts": ["homeserver"]})
        self.assertEqual(set(devops.allowed_hosts()), {"homeserver"})
        self.assertIsNone(devops.resolve_host("github"))

    def test_ssh_refuses_unlisted_host_and_never_runs(self):
        fake = FakeRun()
        with mock.patch("subprocess.run", fake):
            rc, out, err = devops.ssh("evil.example", "id")
        self.assertEqual(rc, 1)
        self.assertEqual(fake.calls, [])

    def test_missing_ssh_config(self):
        os.remove(self.ssh)
        self.assertEqual(devops.ssh_hosts(), {})


class Ports(Cfg):
    def fake(self, **extra):
        a = {"ss": SS, "docker ps --format": "jellyfin\t0.0.0.0:8080->8096/tcp, :::8080->8096/tcp\nweb\t0.0.0.0:9000-9001->80-81/tcp",
             "ps -o uid=": " 1000"}
        a.update(extra)
        return FakeRun(a)

    def tools(self, *names):
        return mock.patch.object(devops.shutil, "which", lambda t: "/usr/bin/" + t if t in names else None)

    def test_parse_and_dedupe(self):
        with mock.patch("subprocess.run", self.fake()), self.tools("ss", "docker"):
            rows = devops.listeners()
        self.assertEqual([(r["port"], r["proc"]) for r in rows], [(22, "sshd"), (3000, "node"), (5432, ""), (8080, "docker-proxy")])

    def test_what_is_on_port(self):
        with mock.patch("subprocess.run", self.fake()), self.tools("ss", "docker"):
            said, out = go({"do": "port_info", "port": 3000})
            self.assertIn("node (pid 4242)", said)
            self.assertEqual(out["card"][0]["title"], "Port 3000")
            self.assertIn("Docker container jellyfin", go({"do": "port_info", "port": 8080})[0])
            self.assertIn("nothing is listening", go({"do": "port_info", "port": 1234})[0].lower())

    def test_kill_needs_confirm_and_signals(self):
        fake = self.fake()
        sent = []
        calls = {"n": 0}
        real = devops.listeners

        def listeners():  # still there on the first check, gone on the second
            calls["n"] += 1
            return real() if calls["n"] < 3 else []
        with mock.patch("subprocess.run", fake), self.tools("ss", "docker"), mock.patch.object(devops, "listeners", listeners), \
                mock.patch.object(devops, "_signal", lambda p, s: sent.append((p, s))), mock.patch.object(devops.os, "getuid", return_value=1000):
            said, _ = go({"do": "kill_port", "port": 3000, "force": False}, confirm=lambda s: False)
            self.assertEqual(sent, [])
            self.assertIn("left it running", said)
            asked = []
            said, _ = go({"do": "kill_port", "port": 3000, "force": False}, confirm=lambda s: asked.append(s) or True)
        self.assertEqual(sent, [(4242, signal.SIGTERM)])
        self.assertIn("node (pid 4242)", asked[0])
        self.assertIn("free", said)

    def test_force_uses_sigkill(self):
        sent = []
        with mock.patch("subprocess.run", self.fake()), self.tools("ss"), mock.patch.object(devops.os, "getuid", return_value=1000), \
                mock.patch.object(devops, "_signal", lambda p, s: sent.append((p, s))):
            go({"do": "kill_port", "port": 3000, "force": True}, confirm=lambda s: True)
        self.assertEqual(sent[0][1], signal.SIGKILL)

    def test_never_kills_system_or_other_users(self):
        sent = []
        with mock.patch("subprocess.run", self.fake()), self.tools("ss"), mock.patch.object(devops, "_signal", lambda p, s: sent.append(p)), \
                mock.patch.object(devops.os, "getuid", return_value=1000):
            said, _ = go({"do": "kill_port", "port": 22, "force": True}, confirm=lambda s: True)
            self.assertIn("system process", said)
            said, _ = go({"do": "kill_port", "port": 5432, "force": True}, confirm=lambda s: True)  # not visible: not ours
            self.assertIn("Not killing", said)
        with mock.patch("subprocess.run", self.fake(**{"ps -o uid=": " 0"})), self.tools("ss"), mock.patch.object(devops, "_signal", lambda p, s: sent.append(p)), \
                mock.patch.object(devops.os, "getuid", return_value=1000):
            said, _ = go({"do": "kill_port", "port": 3000, "force": False}, confirm=lambda s: True)
            self.assertIn("root", said)
        self.assertEqual(sent, [])

    def test_no_confirm_channel_changes_nothing(self):
        fake = self.fake()
        with mock.patch("subprocess.run", fake), self.tools("ss"):
            said, _ = go({"do": "kill_port", "port": 3000, "force": False})
        self.assertIn("ask you first", said)
        self.assertEqual(fake.calls, [])

    def test_docker_aware_kill_stops_the_container(self):
        fake = self.fake(**{"docker stop": ""})
        sent = []
        with mock.patch("subprocess.run", fake), self.tools("ss", "docker"), mock.patch.object(devops, "_signal", lambda p, s: sent.append(p)):
            said, _ = go({"do": "kill_port", "port": 8080, "force": False}, confirm=lambda s: "jellyfin" in s)
        self.assertTrue(fake.ran("docker stop jellyfin"))
        self.assertEqual(sent, [])  # docker-proxy itself is never signalled
        self.assertIn("Stopped container jellyfin", said)

    def test_dev_servers(self):
        with mock.patch("subprocess.run", self.fake()), self.tools("ss", "docker"), mock.patch.object(devops.os, "getuid", return_value=1000):
            said, out = go({"do": "dev_servers"})
        self.assertIn("3000 node", said)
        self.assertIn("8080 jellyfin", said)
        self.assertNotIn("sshd", said)
        self.assertEqual(out["card"][0]["title"], "Dev servers")

    def test_lsof_fallback_on_mac(self):
        lsof = "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\nnode 4242 nick 20u IPv4 0x1 0t0 TCP 127.0.0.1:3000 (LISTEN)\n"
        with mock.patch("subprocess.run", FakeRun({"lsof": lsof})), self.tools("lsof"), mock.patch.object(devops, "MAC", True):
            self.assertEqual(devops.listeners()[0]["port"], 3000)

    def test_windows_netstat_path_and_taskkill(self):
        fake = FakeRun({"netstat": NETSTAT, "tasklist /FO": TASKLIST, "tasklist /FI": '"node.exe","4242","Console","1","5 K","Running","DESKTOP\\\\nick","0:00:01","N/A"',
                        "taskkill": "SUCCESS"})
        gone = {"n": 0}
        real = devops.listeners

        def listeners():
            gone["n"] += 1
            return real() if gone["n"] < 3 else []
        with mock.patch("subprocess.run", fake), mock.patch.object(devops, "WIN", True), mock.patch.object(devops, "NO_WINDOW", 0x08000000), \
                self.tools("docker"):
            rows = devops.listeners()
            self.assertEqual([(r["port"], r["proc"], r["pid"]) for r in rows], [(445, "System", 4), (3000, "node.exe", 4242)])
            with mock.patch.object(devops, "listeners", listeners):
                said, _ = go({"do": "kill_port", "port": 3000, "force": True}, confirm=lambda s: True)
                self.assertTrue(fake.ran("taskkill /PID 4242 /T /F"))
            said, _ = go({"do": "kill_port", "port": 445, "force": True}, confirm=lambda s: True)
            self.assertIn("system process", said)


class Containers(Cfg):
    def tools(self):
        return mock.patch.object(devops.shutil, "which", lambda t: "/usr/bin/docker" if t == "docker" else None)

    def test_list(self):
        with mock.patch("subprocess.run", FakeRun({"docker ps -a": PS})), self.tools():
            said, out = go({"do": "containers"})
        self.assertEqual(said, "1 running, 1 stopped: sonarr")
        self.assertTrue(out["card"][0]["items"][0].startswith("jellyfin"))

    def test_no_engine_says_so(self):
        with mock.patch.object(devops.shutil, "which", lambda t: None):
            said, _ = go({"do": "containers"})
        self.assertIn("aren't installed", said)

    def test_restart_confirms_and_matches_loosely(self):
        fake = FakeRun({"docker ps -a": PS, "docker restart": "jellyfin"})
        with mock.patch("subprocess.run", fake), self.tools():
            go({"do": "c_restart", "name": "jelly"}, confirm=lambda s: False)
            self.assertFalse(fake.ran("docker restart"))
            said, _ = go({"do": "c_restart", "name": "jelly"}, confirm=lambda s: True)
        self.assertTrue(fake.ran("docker restart jellyfin"))
        self.assertEqual(said, "Restarted jellyfin")

    def test_unknown_container(self):
        with mock.patch("subprocess.run", FakeRun({"docker ps -a": PS})), self.tools():
            self.assertEqual(go({"do": "c_restart", "name": "plex"}, confirm=lambda s: True)[0], "No container called plex")

    def test_logs_tail(self):
        fake = FakeRun({"docker ps -a": PS, "docker logs --tail 50 jellyfin": "started\nERROR db locked\nok"})
        with mock.patch("subprocess.run", fake), self.tools():
            said, out = go({"do": "logs", "name": "jellyfin", "host": ""})
        self.assertIn("1 look like errors", said)
        self.assertEqual(out["card"][0]["items"][-1], "ok")

    def test_why_crashing_oom(self):
        logs = "\n".join(["boot"] * 10 + ["fatal: Out of memory: killed process"])
        fake = FakeRun({"docker ps -a": PS, "docker inspect -f": "exited exit=137 oom=true restarts=4",
                        "docker logs --tail 100 sonarr": logs})
        with mock.patch("subprocess.run", fake), self.tools():
            said, _ = go({"do": "why", "name": "sonarr", "host": ""})
        self.assertIn("running out of memory", said)
        self.assertIn("restarted 4 times", said)
        self.assertIn("Last error: fatal", said)
        self.assertTrue(fake.ran("docker logs --tail 100 sonarr"))

    def test_summaries(self):
        s = devops.summarize_crash("web", {"status": "exited", "exit": 1, "oom": False, "restarts": 0},
                                   ["listen EADDRINUSE: address already in use :::3000"])
        self.assertIn("exited with code 1", s)
        self.assertIn("port it needs is already in use", s)
        self.assertIn("running right now", devops.summarize_crash("web", {"status": "running", "exit": 0, "restarts": 0, "oom": False}, ["ok"]))

    def test_compose_up(self):
        proj = os.path.join(self.tmp.name, "media")
        os.mkdir(proj)
        with open(os.path.join(proj, "compose.yaml"), "w") as f:
            f.write("services: {}")
        self.config({"compose": {"media": proj, "blog": os.path.join(self.tmp.name, "nope")}})
        cwds = []
        fake = FakeRun({"docker compose up -d": ""})
        orig = fake.__call__

        def spy(argv, **kw):
            cwds.append(kw.get("cwd"))
            return orig(argv, **kw)
        with mock.patch("subprocess.run", spy), self.tools():
            self.assertFalse(fake.ran("docker compose"))
            said, _ = go({"do": "compose_up", "project": "media"}, confirm=lambda s: False)
            self.assertEqual(said, "OK, not starting it")
            said, _ = go({"do": "compose_up", "project": "med"}, confirm=lambda s: True)
            self.assertIn("Compose is up in media", said)
            self.assertEqual(cwds[-1], proj)
            self.assertIn("no compose file", go({"do": "compose_up", "project": "blog"}, confirm=lambda s: True)[0])
            self.assertIn("Which project", go({"do": "compose_up", "project": ""}, confirm=lambda s: True)[0])

    def test_prune_confirms_and_never_touches_volumes(self):
        fake = FakeRun({"docker system prune": "Deleted Containers:\nTotal reclaimed space: 1.2GB"})
        asked = []
        with mock.patch("subprocess.run", fake), self.tools():
            said, _ = go({"do": "prune"}, confirm=lambda s: asked.append(s) or False)
            self.assertEqual(fake.calls, [])
            said, _ = go({"do": "prune"}, confirm=lambda s: True)
        self.assertEqual(said, "Pruned, freed 1.2GB")
        self.assertIn("Volumes are kept", asked[0])
        self.assertEqual(fake.calls[0], ["docker", "system", "prune", "-f"])  # no --volumes, no -a

    def test_podman_json_names_list(self):
        pod = json.dumps({"Names": ["db"], "Image": "pg", "Status": "Up 1 minute", "State": "running"})
        with mock.patch("subprocess.run", FakeRun({"podman ps -a": pod})), \
                mock.patch.object(devops.shutil, "which", lambda t: "/usr/bin/podman" if t == "podman" else None):
            self.assertEqual(devops.containers()[0]["name"], "db")


class Homelab(Cfg):
    def setUp(self):
        super().setUp()
        self.config({"aliases": {"nas": "homeserver", "server": "homeserver"}, "wol": {"homeserver": "AA:BB:CC:DD:EE:FF"}})

    def test_is_it_up(self):
        with mock.patch("subprocess.run", FakeRun({"ping": ""})), mock.patch.object(devops, "_tcp", return_value=True) as tcp:
            said, out = go({"do": "host_up", "host": "homeserver"})
        self.assertEqual(said, "homeserver is up")
        tcp.assert_called_with("192.168.0.62", 2222)
        with mock.patch("subprocess.run", FakeRun({"ping": (1, "")})), mock.patch.object(devops, "_tcp", return_value=False):
            self.assertEqual(go({"do": "host_up", "host": "homeserver"})[0], "homeserver looks down")
        with mock.patch("subprocess.run", FakeRun({"ping": ""})), mock.patch.object(devops, "_tcp", return_value=False):
            self.assertIn("SSH isn't answering", go({"do": "host_up", "host": "homeserver"})[0])

    def test_windows_ping_flags(self):
        fake = FakeRun({"ping": ""})
        with mock.patch("subprocess.run", fake), mock.patch.object(devops, "_tcp", return_value=True), mock.patch.object(devops, "WIN", True):
            go({"do": "host_up", "host": "homeserver"})
        self.assertEqual(fake.calls[0][:4], ["ping", "-n", "1", "-w"])

    def test_remote_restart_confirms_then_ssh(self):
        fake = FakeRun({"ssh": ""})
        with mock.patch("subprocess.run", fake):
            said, _ = go({"do": "r_restart", "name": "jellyfin", "host": "homeserver"}, confirm=lambda s: False)
            self.assertEqual(fake.calls, [])
            asked = []
            said, _ = go({"do": "r_restart", "name": "jellyfin", "host": "homeserver"}, confirm=lambda s: asked.append(s) or True)
        self.assertIn("jellyfin on homeserver", asked[0])
        call = fake.calls[0]
        self.assertEqual(call[:5], ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6"])
        self.assertIn("homeserver", call)
        self.assertIn("docker restart jellyfin", call[-1])
        self.assertEqual(said, "Restarted jellyfin on homeserver")

    def test_injection_is_rejected(self):
        fake = FakeRun({"ssh": ""})
        with mock.patch("subprocess.run", fake):
            said, _ = go({"do": "r_restart", "name": "x; rm -rf /", "host": "homeserver"}, confirm=lambda s: True)
            said2, _ = go({"do": "svc_status", "name": "$(reboot)", "host": "homeserver"})
        self.assertIn("isn't a service name", said)
        self.assertIn("isn't a service name", said2)
        self.assertEqual(fake.calls, [])

    def test_service_status_remote_and_local(self):
        active = "* nginx.service - nginx\n   Active: active (running) since Sat 2026-12-19; 3h ago\n"
        fake = FakeRun({"ssh": active, "systemctl status": (3, "* x.service\n   Active: inactive (dead)\n")})
        with mock.patch("subprocess.run", fake), mock.patch.object(devops.shutil, "which", lambda t: "/usr/bin/" + t):
            self.assertEqual(go({"do": "svc_status", "name": "nginx", "host": "homeserver"})[0], "nginx on homeserver: active (running)")
            self.assertEqual(go({"do": "svc_status", "name": "x", "host": ""})[0], "x: inactive (dead)")
        self.assertTrue(fake.ran("ssh -o BatchMode=yes"))

    def test_service_status_windows_and_mac_degrade(self):
        with mock.patch("subprocess.run", FakeRun({"sc query": "SERVICE_NAME: Spooler\n        STATE              : 4  RUNNING"})), mock.patch.object(devops, "WIN", True):
            self.assertEqual(go({"do": "svc_status", "name": "Spooler", "host": ""})[0], "Spooler is running")
        with mock.patch.object(devops.shutil, "which", lambda t: None):
            self.assertIn("isn't available", go({"do": "svc_status", "name": "nginx", "host": ""})[0])
            self.assertIn("isn't available", devops.service_logs("nginx")["say"])

    def test_remote_logs_and_why(self):
        fake = FakeRun({"ssh": "exited exit=1 oom=false restarts=2\n---\nboot\nconnection refused to db:5432"})
        with mock.patch("subprocess.run", fake):
            said, _ = go({"do": "why", "name": "jellyfin", "host": "homeserver"})
        self.assertIn("jellyfin on homeserver exited with code 1", said)
        self.assertIn("depends on", said)
        fake = FakeRun({"ssh": "a\nb\nerror: x"})
        with mock.patch("subprocess.run", fake):
            said, _ = go({"do": "logs", "name": "jellyfin", "host": "homeserver"})
        self.assertIn("on homeserver, 1 look like errors", said)
        self.assertIn("journalctl -u jellyfin", fake.calls[0][-1])

    def test_unreachable_host(self):
        with mock.patch("subprocess.run", FakeRun({"ssh": (255, "")})):
            self.assertIn("Couldn't reach homeserver", go({"do": "why", "name": "jellyfin", "host": "homeserver"})[0])

    def test_tailscale(self):
        js = json.dumps({"BackendState": "Running", "Self": {"HostName": "desk"},
                         "Peer": {"a": {"HostName": "nas", "Online": True}, "b": {"HostName": "phone", "Online": False}}})
        with mock.patch("subprocess.run", FakeRun({"/usr/bin/tailscale status --json": js})), \
                mock.patch.object(devops.shutil, "which", lambda t: "/usr/bin/tailscale"):
            said, out = go({"do": "tailscale"})
        self.assertEqual(said, "Tailscale is running: 1 of 2 devices online")
        self.assertEqual(out["card"][0]["items"][0], "nas  ·  online")
        with mock.patch.object(devops.shutil, "which", lambda t: None):
            self.assertIn("isn't installed", go({"do": "tailscale"})[0])

    def test_wake_on_lan(self):
        sent = []
        with mock.patch.object(devops, "_udp_broadcast", lambda b, *a: sent.append(b)):
            go({"do": "wake", "name": "NAS"}, confirm=lambda s: False)
            self.assertEqual(sent, [])
            said, _ = go({"do": "wake", "name": "NAS"}, confirm=lambda s: True)
            self.assertIn("Sent the wake packet", said)
            self.assertIn("MAC address", go({"do": "wake", "name": "toaster"}, confirm=lambda s: True)[0])
        self.assertEqual(sent[0], b"\xff" * 6 + bytes.fromhex("AABBCCDDEEFF") * 16)
        self.assertEqual(len(sent[0]), 102)


class Hook(Cfg):
    def test_fast_path_routes_to_devops(self):
        import nimbusd
        fp = nimbusd.fast_path("what is on port 3000", mock.Mock(up=False))
        self.assertEqual(fp[1][0]["do"], "devops")
        self.assertEqual(fp[1][0]["args"], {"do": "port_info", "port": 3000})
        fp = nimbusd.fast_path("kill port 8080", mock.Mock(up=False))
        self.assertEqual(fp[0], "Kill port")


if __name__ == "__main__":
    unittest.main()
