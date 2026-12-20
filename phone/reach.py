"""Can a phone really reach this PC? An honest answer per path, and a one-click fix for the firewall.

"Listening on 192.168.0.61:8790" only says Nimbus opened a socket. A phone still needs three more things: the PC's
firewall has to let the port in, the path has to exist (the phone must be on the home Wi-Fi, or on Tailscale and online),
and the phone has to accept the certificate. This module checks each of them and says so in plain words.

Everything here takes a `ctx` (installer.types.Ctx: `run(argv, elevate=, timeout=) -> (rc, out)` and `have(exe)`) so the
tests drive it with installer.testing.FakeCtx and never touch the real firewall, and a `read(path) -> str | None` file
reader. Nothing in this module runs a command as root except `fix_firewall` and `close_firewall`, and those refuse
unless the request came from a local click (`source` in LOCAL_SOURCES): never from a phone, MCP, the API or the model.

Verdict words (per path):
  ok              listening, firewall verified open (live rules read), and the path exists. The only green.
  likely          listening, the firewall's policy files say it is open but the live rules could not be read.
  probably_blocked the firewall's policy files say it is closed, live rules not readable.
  blocked         live rules read: the firewall drops it.
  off             this path is switched off (home Wi-Fi not allowed, Tailscale not running).
  phone_offline   Tailscale works on the PC but the phone's Tailscale is offline.
  no_phone        Tailscale works but no phone is on the tailnet.
  unknown         nothing could be read.
There is no "try it from here" self-test: a connection from this PC to its own LAN address travels over the loopback
interface, which every firewall lets through, so it would say "open" when it is closed. `lan_seen` (a phone really
connected over the home network) is the only active proof and turns "likely" into "ok".
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex
import sys
import tempfile
import time

WIN = sys.platform.startswith("win")
LOCAL_SOURCES = frozenset({"local", "bar", "voice"})
RULE_NAME = "Nimbus phone access"      # Windows display name, ufw comment
MARK = "nimbus-phone"                   # nft comment and block marker
CGNAT = ipaddress.ip_network("100.64.0.0/10")
NFT_CONF = "/etc/nftables.conf"
PHONE_OSES = ("ios", "android", "ipados")

LABEL_HOME = "At home"
LABEL_TS = "Anywhere (Tailscale)"

SAFARI_NOTE = ("Safari will say \"This Connection Is Not Private\". Tap Show Details, then \"visit this website\", then "
               "Visit Website. In Chrome tap Advanced, then Proceed. You only do this once per phone.")
SELFSIGNED_LIMITS = "Installing the app on the home screen, the microphone and notifications need Tailscale's real certificate."


class Refused(Exception):
    """A privileged step asked from somewhere other than a local click."""


def ensure_local(source) -> None:
    if str(source or "local") not in LOCAL_SOURCES:
        raise Refused("Opening or closing the firewall only works from a click on this computer")


def _read(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _run(ctx, argv, timeout=8, **kw):
    try:
        return ctx.run(list(argv), timeout=timeout, **kw)
    except Exception:  # noqa: BLE001  (a missing tool must never break the page)
        return 127, ""


def _net(s):
    try:
        return ipaddress.ip_network(str(s).strip(), strict=False)
    except ValueError:
        return None


# ---------------------------------------------------------------- addresses

def lan_subnet(ctx, ip: str | None) -> str | None:
    """'192.168.0.0/24' for the interface that owns `ip`; /24 when the prefix cannot be read."""
    if not ip:
        return None
    rc, out = _run(ctx, ["ip", "-4", "-o", "addr", "show"])
    if rc == 0:
        for m in re.finditer(r"inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", out):
            if m.group(1) == ip:
                n = _net(f"{ip}/{m.group(2)}")
                if n and n.prefixlen >= 8:
                    return str(n)
    n = _net(f"{ip}/24")
    return str(n) if n else None


# ---------------------------------------------------------------- nftables text

def _ports_in(spec: str) -> set[tuple[int, int]]:
    out = set()
    for part in re.split(r"[,\s]+", spec.strip("{} \t")):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if m:
            out.add((int(m.group(1)), int(m.group(2) or m.group(1))))
    return out


def _rule_matches(rule: str, port: int, src: str | None, iif: str | None) -> bool | None:
    """Does this chain rule accept `port` from `src` arriving on `iif`? True/False for an accept rule, None when the rule is
    not an accept rule (or does not apply to this packet)."""
    r = rule.strip()
    if not re.search(r"\baccept\b", r) or r.startswith("#"):
        return None
    m = re.search(r"\biif(?:name)?\s+(\{[^}]*\}|\"?[\w*.-]+\"?)", r)
    if m:
        names = {n.strip('"') for n in re.split(r"[,\s{}]+", m.group(1)) if n.strip('"')}
        if names <= {"lo"}:
            return None                      # loopback only: not for a phone
        if iif and not any(n == iif or (n.endswith("*") and iif.startswith(n[:-1])) for n in names):
            return None
    if re.search(r"\biif(?:name)?\s+!=", r):
        return None
    m = re.search(r"\bip\s+saddr\s+(\{[^}]*\}|[\d./]+)", r)
    if m and src:
        nets = [n for n in (_net(x) for x in re.split(r"[,\s{}]+", m.group(1)) if x) if n]
        a = ipaddress.ip_address(src.split("/")[0])
        if nets and not any(a in n if "/" not in src else (n.supernet_of(ipaddress.ip_network(src, strict=False))) for n in nets):
            return None
    m = re.search(r"\b(?:tcp|udp)\s+dport\s+(\{[^}]*\}|[\d-]+)", r) or re.search(r"\bdport\s+(\{[^}]*\}|[\d-]+)", r)
    if m:
        if re.search(r"\budp\s+dport", r):
            return None
        return any(a <= port <= b for a, b in _ports_in(m.group(1)))
    if re.search(r"\bct\s+state\b|\bicmp|\bmeta\s+l4proto\s+icmp|\bip6\b|\bsport\b", r):
        return None
    # An accept with no port in it: "iifname tailscale0 accept" opens everything on that interface; a bare "accept" opens all.
    return True if (m is None and (iif or re.fullmatch(r"(counter\s+)?accept(\s+comment\s+\S+)?", r))) else None


def parse_nft(text: str, port: int, src: str | None, iif: str | None = None) -> dict:
    """Read an `nft list ruleset` (or /etc/nftables.conf) and say whether `port` is let in from `src` (an IP or network)
    arriving on `iif`. Returns {filtering, allowed, chains:[{family, table, chain, policy}], nimbus_rule, input}.
    `filtering` is False when no base chain at the input hook can drop anything (no firewall in effect)."""
    chains: list[dict] = []
    stack: list[tuple[str, str]] = []
    table = ("", "")
    cur = None
    nimbus = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip() if MARK not in raw else raw.strip()
        if MARK in raw:
            nimbus = True
        if not line:
            continue
        m = re.match(r"table\s+(\w+)\s+(\S+)\s*\{", line)
        if m:
            table = (m.group(1), m.group(2))
            stack.append(("table", m.group(2)))
            continue
        m = re.match(r"chain\s+(\S+)\s*\{", line)
        if m and stack and stack[-1][0] == "table":
            cur = {"family": table[0], "table": table[1], "chain": m.group(1), "policy": "", "hook": "", "rules": []}
            chains.append(cur)
            stack.append(("chain", m.group(1)))
            continue
        if line.startswith("}"):
            if stack:
                kind, _ = stack.pop()
                if kind == "chain":
                    cur = None
            continue
        if cur is None:
            if line.endswith("{"):
                stack.append(("other", ""))
            continue
        if line.endswith("{"):
            stack.append(("other", ""))
            continue
        h = re.search(r"type\s+filter\s+hook\s+(\w+)", line)
        if h:
            cur["hook"] = h.group(1)
            p = re.search(r"policy\s+(\w+)", line)
            cur["policy"] = p.group(1) if p else "accept"
            continue
        p = re.match(r"policy\s+(\w+)", line)
        if p:
            cur["policy"] = p.group(1)
            continue
        cur["rules"].append(line.split("# handle")[0].strip())
    inputs = [c for c in chains if c["hook"] == "input"]
    allowed, filtering = True, False
    for c in inputs:
        policy = c["policy"] or "accept"
        verdict = None
        for rule in c["rules"]:
            if re.fullmatch(r"(counter\s+)?(drop|reject(\s+with\s+.*)?)", rule):
                verdict = False
                break
            r = _rule_matches(rule, port, src, iif)
            if r is True:
                verdict = True
                break
        if verdict is None:
            verdict = policy != "drop"
        if verdict is False or policy == "drop" or any(re.fullmatch(r"(counter\s+)?(drop|reject.*)", x) for x in c["rules"]):
            filtering = True
        allowed = allowed and verdict
    return {"filtering": filtering, "allowed": allowed if inputs else True, "input": bool(inputs), "nimbus_rule": nimbus,
            "chains": [{k: c[k] for k in ("family", "table", "chain", "policy", "hook")} for c in inputs]}


def nft_edit(conf: str, rule_line: str, remove: bool = False, table: str | None = None, chain: str = "input") -> str | None:
    """`conf` with the Nimbus block inserted (or removed) at the top of `chain` (in `table`), or None when the file has no such
    chain to put it in. Existing rules are never touched and nothing is flushed."""
    out, skipping = [], False
    for ln in conf.splitlines():          # always drop an old block first, so adding twice never doubles it
        if f"{MARK} begin" in ln:
            skipping = True
            continue
        if skipping:
            if f"{MARK} end" in ln:
                skipping = False
            continue
        out.append(ln)
    if remove:
        return "\n".join(out) + ("\n" if conf.endswith("\n") else "")
    in_table, start = table is None, None
    for i, ln in enumerate(out):
        s = ln.split("#", 1)[0].strip()
        m = re.match(r"table\s+\w+\s+(\S+)\s*\{", s)
        if m and table is not None:
            in_table = m.group(1) == table
        if in_table and re.match(rf"chain\s+{re.escape(chain)}\s*\{{", s):
            start = i
            break
    if start is None:
        return None
    at, j = start, start + 1
    while j < len(out):                    # rules go after the chain's own "type ... hook ...; policy ..." lines
        s = out[j].split("#", 1)[0].strip()
        if re.match(r"(type|policy)\s", s):
            at = j
        elif s:
            break
        j += 1
    indent = re.match(r"\s*", out[at]).group(0) + ("\t" if at == start else "")
    block = [f"{indent}# {MARK} begin (added by Nimbus: lets phones on your home network reach Nimbus)",
             f"{indent}{rule_line}",
             f"{indent}# {MARK} end"]
    out[at + 1:at + 1] = block
    return "\n".join(out) + "\n"


def nft_rule_line(subnet: str, port: int) -> str:
    return f'ip saddr {subnet} tcp dport {int(port)} ct state new accept comment "{MARK}"'


# ---------------------------------------------------------------- Linux firewall

def _unit_active(ctx, unit: str) -> bool:
    rc, out = _run(ctx, ["systemctl", "is-active", unit])
    return rc == 0 and out.strip() == "active"


def _fw(kind="none", active=False, port="unknown", reason="", **kw) -> dict:
    d = {"kind": kind, "active": active, "port": port, "reason": reason, "nimbus_rule": False, "can_fix": False,
         "live": False, "chain": None, "network": ""}
    d.update(kw)
    return d


def check_firewalld(ctx, port: int, subnet: str | None) -> dict | None:
    if not ctx.have("firewall-cmd"):
        return None
    rc, out = _run(ctx, ["firewall-cmd", "--state"])
    if rc != 0 or "running" not in out:
        return None
    rc, text = _run(ctx, ["firewall-cmd", "--list-all"])
    if rc != 0:
        return _fw("firewalld", True, "unknown", "firewalld is running but its rules could not be read", can_fix=True)
    ports = re.search(r"^\s*ports:\s*(.*)$", text, re.M)
    open_ports = {p for p in (ports.group(1).split() if ports else [])}
    rich = text.split("rich rules:", 1)[1] if "rich rules:" in text else ""
    nimbus = False
    allowed = f"{port}/tcp" in open_ports
    for rule in [r.strip() for r in rich.splitlines() if r.strip()]:
        if re.search(rf'port="{port}"', rule) and "accept" in rule:
            src = re.search(r'source address="([^"]+)"', rule)
            net = _net(src.group(1)) if src else None
            if not src or (net and subnet and net.supernet_of(_net(subnet))):
                allowed = True
            nimbus = True
    if allowed:
        return _fw("firewalld", True, "open", f"firewalld lets port {port} in", nimbus_rule=nimbus, can_fix=True, live=True)
    return _fw("firewalld", True, "blocked", f"firewalld does not allow port {port}", can_fix=True, live=True)


def check_ufw(ctx, port: int, subnet: str | None, read, path: str = "lan") -> dict | None:
    conf = read("/etc/ufw/ufw.conf") or ""
    enabled = bool(re.search(r"^ENABLED\s*=\s*yes", conf, re.M | re.I)) or _unit_active(ctx, "ufw")
    if not enabled:
        return None
    if path != "lan":
        # tailscaled puts its own "accept everything from tailscale0" rule (ts-input) in front of ufw, so ufw does not
        # decide Tailscale traffic. Not readable without root, so "likely", never a red verdict.
        return _fw("ufw", True, "likely", "ufw is on, and Tailscale adds its own rule ahead of it for Tailscale traffic")
    rc, out = _run(ctx, ["ufw", "status"]) if ctx.have("ufw") else (1, "")
    if rc == 0 and "inactive" in out.lower():
        return None
    if rc == 0 and out.strip():
        nimbus = RULE_NAME.lower() in out.lower()
        for line in out.splitlines():
            m = re.match(rf"^\s*{port}(?:/tcp)?\s+ALLOW(?:\s+IN)?\s+(\S.*)$", line)
            if m:
                src = m.group(1).strip()
                n = _net(src) if src.lower() != "anywhere" else None
                if src.lower().startswith("anywhere") or (n and subnet and n.supernet_of(_net(subnet))):
                    return _fw("ufw", True, "open", f"ufw lets port {port} in", nimbus_rule=nimbus, can_fix=True, live=True)
        return _fw("ufw", True, "blocked", f"ufw does not allow port {port}", nimbus_rule=nimbus, can_fix=True, live=True)
    rules = read("/etc/ufw/user.rules")
    policy = (re.search(r'^DEFAULT_INPUT_POLICY\s*=\s*"?(\w+)', read("/etc/default/ufw") or "", re.M) or [None, "DROP"])[1].upper()
    if rules is not None:
        hit = any(re.search(rf"--dport {port}\b.*-j ACCEPT", l) for l in rules.splitlines() if l.startswith("-A ufw-user-input"))
        if hit:
            return _fw("ufw", True, "likely", "ufw's rule files say the port is open (they need a password to read for certain)",
                       nimbus_rule=RULE_NAME in rules, can_fix=True)
    if policy in ("DROP", "REJECT"):
        return _fw("ufw", True, "probably_blocked", "ufw is on and drops what it has no rule for", can_fix=True)
    return _fw("ufw", True, "likely", "ufw is on but lets unlisted ports in", can_fix=True)


def check_nftables(ctx, port: int, subnet: str | None, read, path: str = "lan", ts_if: str = "tailscale0") -> dict | None:
    src = subnet if path == "lan" else str(CGNAT)
    iif = None if path == "lan" else ts_if
    live = ""
    if ctx.have("nft"):
        rc, live = _run(ctx, ["nft", "list", "ruleset"])
        if rc != 0:
            live = ""
    conf = read(NFT_CONF) or ""
    text, is_live = (live, True) if live.strip() else (conf, False)
    if not text.strip():
        if ctx.have("nft") or _unit_active(ctx, "nftables"):
            if _unit_active(ctx, "nftables"):
                return _fw("nftables", True, "unknown", "nftables is on but its rules need a password to read", can_fix=True)
        return None
    if not is_live and not _unit_active(ctx, "nftables"):
        return None                          # a config file nothing loads is not a firewall in effect
    p = parse_nft(text, port, src, iif)
    if not p["input"] or not p["filtering"]:
        if is_live:
            return _fw("nftables", True, "open", "nftables has no rule that drops incoming connections", live=True, can_fix=False)
        return _fw("nftables", True, "likely", "nftables's file does not drop incoming connections")
    chain = next((c for c in p["chains"] if c["table"] and c["chain"]), None)
    can_fix = bool(chain) and (is_live or bool(conf))
    base = dict(nimbus_rule=p["nimbus_rule"] or (MARK in conf), can_fix=can_fix, chain=chain, live=is_live)
    if p["allowed"]:
        return _fw("nftables", True, "open" if is_live else "likely",
                   f"nftables lets port {port} in" if is_live else "nftables's file lets the port in (the live rules need a password to read)", **base)
    return _fw("nftables", True, "blocked" if is_live else "probably_blocked",
               f"nftables drops everything except what it lists, and port {port} is not listed" if is_live
               else f"nftables's file drops everything except what it lists, and port {port} is not listed", **base)


WIN_QUERY = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$p=Get-NetFirewallProfile|ForEach-Object{[pscustomobject]@{Name=[string]$_.Name;Enabled=[string]$_.Enabled;In=[string]$_.DefaultInboundAction}};"
    "$r=Get-NetFirewallRule -Direction Inbound -Enabled True -Action Allow|ForEach-Object{"
    "$pf=$_|Get-NetFirewallPortFilter;$af=$_|Get-NetFirewallAddressFilter;$ap=$_|Get-NetFirewallApplicationFilter;"
    "[pscustomobject]@{Name=[string]$_.DisplayName;Profile=[string]$_.Profile;Port=(@($pf.LocalPort)-join ',');Proto=[string]$pf.Protocol;"
    "Remote=(@($af.RemoteAddress)-join ',');Program=[string]$ap.Program}};"
    "$n=Get-NetConnectionProfile|ForEach-Object{[pscustomobject]@{Name=[string]$_.Name;Category=[string]$_.NetworkCategory}};"
    "[pscustomobject]@{profiles=@($p);rules=@($r);net=@($n)}|ConvertTo-Json -Depth 4 -Compress"
)


def check_windows(ctx, port: int, python_exe: str | None = None) -> dict | None:
    from installer.elevate_win import parse_json_tail, powershell
    rc, out = _run(ctx, powershell(WIN_QUERY), timeout=25)
    data = parse_json_tail(out) if rc == 0 else None
    if not isinstance(data, dict):
        return _fw("windows", True, "unknown", "Windows Firewall could not be read", can_fix=True)
    profiles, rules, net = (data.get(k) or [] for k in ("profiles", "rules", "net"))
    profiles, rules, net = ([x] if isinstance(x, dict) else list(x) for x in (profiles, rules, net))  # one item = bare object
    private_net = any(str(n.get("Category", "")).lower().startswith("private") for n in net)
    public_only = bool(net) and not private_net and not any("domain" in str(n.get("Category", "")).lower() for n in net)
    if profiles and all(str(p.get("Enabled", "")).lower() in ("false", "0") for p in profiles):
        return _fw("windows", False, "open", "Windows Firewall is off", live=True)
    mine = [r for r in rules if str(r.get("Name", "")) == RULE_NAME]
    exe = os.path.basename(python_exe or sys.executable).lower()
    ok = False
    for r in rules:
        ports = str(r.get("Port", "")).replace(" ", "")
        proto = str(r.get("Proto", "")).upper()
        remote = str(r.get("Remote", "")).lower()
        if proto not in ("TCP", "6", "ANY", ""):
            continue
        if remote and not any(x in remote for x in ("localsubnet", "any", "*")):
            continue                         # scoped to some other address: not for a phone
        listed = any(a <= port <= b for a, b in _ports_in(ports.replace(",", " ")))
        prog = os.path.basename(str(r.get("Program", ""))).lower()
        if listed or (prog and prog == exe and ports.lower() in ("", "any")):
            ok = True
    base = dict(nimbus_rule=bool(mine), can_fix=True, live=True, network="public" if public_only else "private" if private_net else "")
    if ok:
        return _fw("windows", True, "open", f"Windows Firewall lets port {port} in", **base)
    if public_only:
        return _fw("windows", True, "blocked", "Windows treats this network as Public and blocks incoming connections", **base)
    return _fw("windows", True, "blocked", f"Windows Firewall blocks incoming connections to port {port}", **base)


_WORST_FIRST = ("blocked", "probably_blocked", "unknown", "likely", "open")


def firewall_state(ctx, port: int, subnet: str | None, read=_read, path: str = "lan", python_exe: str | None = None) -> dict:
    """The firewall verdict for `port` on this machine. `path` is "lan" or "tailnet" (which source and interface to test).
    Layers stack (ufw on top of an nftables file is common): every layer that is in effect is checked and the worst verdict
    wins; `layers` keeps each one so the fix can open every layer that blocks."""
    if getattr(ctx, "os", "linux") == "windows":
        r = check_windows(ctx, port, python_exe) or _fw("none", False, "unknown", "")
        return dict(r, layers=[r])
    layers = [r for r in (check_firewalld(ctx, port, subnet), check_ufw(ctx, port, subnet, read, path),
                          check_nftables(ctx, port, subnet, read, path)) if r]
    if not layers:
        r = _fw("none", False, "open", "No firewall is blocking incoming connections", live=True)
        return dict(r, layers=[])
    worst = min(layers, key=lambda l: _WORST_FIRST.index(l["port"]) if l["port"] in _WORST_FIRST else 2)
    out = dict(worst)
    out.update(kind=" and ".join(l["kind"] for l in layers), nimbus_rule=any(l["nimbus_rule"] for l in layers),
               can_fix=all(l["can_fix"] for l in layers if l["port"] != "open"), live=all(l["live"] for l in layers), layers=layers)
    return out


# ---------------------------------------------------------------- Tailscale

def tailscale_state(ctx, ts_exe: str | None = None) -> dict:
    """{installed, up, name, ip, https, phones:[{name, online, last_seen_s, os}], any_phone_online, ...} from `tailscale status --json`."""
    d = {"installed": False, "up": False, "name": "", "https": False, "phones": [], "any_phone_online": False, "state": "missing", "tailnet_ip": ""}
    exe = ts_exe or ("tailscale" if ctx.have("tailscale") else None)
    if not exe:
        return d
    d["installed"], d["state"] = True, "stopped"
    rc, out = _run(ctx, [exe, "status", "--json"], timeout=10)
    try:
        j = json.loads(out) if out.strip() else {}
    except ValueError:
        j = {}
    if not isinstance(j, dict) or not j:
        return d
    d["state"] = str(j.get("BackendState") or "stopped").lower()
    me = j.get("Self") or {}
    d["up"] = d["state"] == "running" and me.get("Online", True) is not False
    d["name"] = str(me.get("DNSName", "")).rstrip(".")
    d["https"] = bool(j.get("CertDomains"))
    ips = [i for i in (me.get("TailscaleIPs") or j.get("TailscaleIPs") or []) if ":" not in str(i)]
    d["tailnet_ip"] = ips[0] if ips else ""
    now = time.time()
    for p in (j.get("Peer") or {}).values():
        if str(p.get("OS", "")).lower() not in PHONE_OSES:
            continue
        seen = None
        ls = str(p.get("LastSeen") or "")
        if ls and not ls.startswith("0001"):
            try:
                import datetime
                seen = max(0, now - datetime.datetime.fromisoformat(ls.replace("Z", "+00:00")).timestamp())
            except ValueError:
                seen = None
        label = str(p.get("DNSName", "")).split(".")[0]
        host = str(p.get("HostName") or "")
        # iPhones report the host name "localhost"; the tailnet name ("iphone182") is the one the user sees in Tailscale
        d["phones"].append({"name": label if host.lower() in ("", "localhost") and label else host or label or "phone",
                            "online": bool(p.get("Online")), "last_seen_s": seen, "os": str(p.get("OS", ""))})
    d["any_phone_online"] = any(p["online"] for p in d["phones"])
    return d


def ago(seconds) -> str:
    if seconds is None:
        return "a while ago"
    s = int(seconds)
    if s < 120:
        return "just now"
    if s < 7200:
        return f"{s // 60} minutes ago"
    if s < 172800:
        return f"{s // 3600} hours ago"
    return f"{s // 86400} days ago"


# ---------------------------------------------------------------- the per-path verdict

def _urls(listeners: list[dict], serve_url: str | None) -> dict:
    """{'home': {...}, 'tailscale': {...}} with the URL each path would use and what the browser will think of its certificate."""
    out: dict[str, dict] = {}
    for l in listeners:
        if l.get("kind") == "local":
            continue
        scheme = "https" if l.get("tls") else "http"
        host = l.get("host") if l.get("tls") else l.get("ip")
        out["tailscale" if l["kind"] == "tailnet" else "home"] = {
            "url": f"{scheme}://{host}:{l['port']}", "ip": l["ip"], "port": l["port"], "tls": bool(l.get("tls")),
            "cert": "trusted" if l.get("cert") == "tailscale" else "selfsigned" if l.get("tls") else "none",
            "fingerprint": l.get("fingerprint") or ""}
    if serve_url:
        out["tailscale"] = {"url": serve_url, "ip": "", "port": int(serve_url.rsplit(":", 1)[-1]) if serve_url.rsplit(":", 1)[-1].isdigit() else 443,
                            "tls": True, "cert": "trusted", "fingerprint": "", "serve": True}
    return out


def _home_path(urls, cfg, ip, subnet, fw, lan_seen) -> dict:
    p = {"id": "home", "label": LABEL_HOME, "url": "", "cert": "none", "action": None}
    if not cfg.get("allow_lan"):
        p.update(state="off", level="off", title="Home Wi-Fi is off",
                 detail="Phones on your home Wi-Fi cannot connect until you allow it.", action={"id": "enable_lan", "label": "Allow home Wi-Fi"})
        return p
    u = urls.get("home")
    if not u:
        why = "This computer has no home network address right now." if not ip else "Nimbus could not listen on the home network."
        p.update(state="unavailable", level="bad", title="No home network found", detail=why + " Connect to your Wi-Fi or plug in a cable.")
        return p
    p.update(url=u["url"], cert=u["cert"], fingerprint=u["fingerprint"])
    st = "ok" if fw["port"] == "open" else fw["port"]
    if lan_seen and st in ("likely", "unknown", "probably_blocked"):
        st = "ok"
    verdicts = {
        "ok": ("ok", "ok", "Works: this computer accepts phones on your home Wi-Fi",
               "The firewall lets the phone in. The phone has to be on the same Wi-Fi."),
        "likely": ("likely", "warn", "Probably works",
                   "The firewall settings say it is open, but they could not be read for certain. Try scanning the code."),
        "blocked": ("blocked", "bad", "Blocked by this computer's firewall",
                    f"The {fw['kind']} firewall drops connections to Nimbus from your Wi-Fi. That is why a phone gets no answer."),
        "probably_blocked": ("probably_blocked", "bad", "Probably blocked by this computer's firewall",
                             f"The {fw['kind']} firewall is set to drop everything it has no rule for, and it has none for Nimbus."),
        "unknown": ("unknown", "warn", "Could not check the firewall", "Nimbus could not read this computer's firewall."),
    }
    state, level, title, detail = verdicts.get(st, verdicts["unknown"])
    if fw.get("network") == "public" and st == "blocked":
        detail = "Windows treats this network as Public, which blocks everything. Set the network to Private in Windows settings, then press Fix it."
    p.update(state=state, level=level, title=title, detail=detail)
    if state in ("blocked", "probably_blocked") and fw.get("can_fix"):
        p["action"] = {"id": "fix_firewall", "label": "Fix it"}
    if u["cert"] == "selfsigned":
        p["cert_note"] = SAFARI_NOTE + " " + SELFSIGNED_LIMITS
    elif u["cert"] == "none":
        p["cert_note"] = "This address is plain http. " + SELFSIGNED_LIMITS
    return p


def _ts_path(urls, ts, fw_ts, listeners) -> dict:
    p = {"id": "tailscale", "label": LABEL_TS, "url": "", "cert": "none", "action": None}
    if not ts["installed"]:
        p.update(state="off", level="off", title="Tailscale is not installed on this computer",
                 detail="Tailscale lets your phone reach this computer from anywhere. Install it on this computer and on your phone, then sign in to the same account.")
        return p
    if not ts["up"]:
        p.update(state="off", level="off", title="Tailscale is not running on this computer",
                 detail="Open Tailscale on this computer and sign in, then check again.")
        return p
    u = urls.get("tailscale")
    if not u:
        p.update(state="unavailable", level="warn", title="Nimbus is not listening on Tailscale",
                 detail="Tailscale is on, but Nimbus has no listener on it. Turn phone access off and on again.")
        return p
    p.update(url=u["url"], cert=u["cert"], fingerprint=u["fingerprint"])
    if u["cert"] == "selfsigned":
        p["cert_note"] = ((SAFARI_NOTE + " " + SELFSIGNED_LIMITS) + (" Or turn on HTTPS certificates in the Tailscale admin page for a warning-free address." if not ts["https"] else ""))
    elif u["cert"] == "none":
        p["cert_note"] = "The address is plain http inside the Tailscale tunnel. " + SELFSIGNED_LIMITS
    if fw_ts["port"] in ("blocked", "probably_blocked"):
        p.update(state=fw_ts["port"], level="bad", title="Blocked by this computer's firewall",
                 detail="The firewall drops connections that arrive through Tailscale. Allow the Tailscale interface in your firewall.")
        return p
    if not ts["phones"]:
        p.update(state="no_phone", level="warn", title="No phone is on your Tailscale network",
                 detail="Install Tailscale on your phone and sign in to the same account as this computer.", action={"id": "open_tailscale_phone", "label": "Open Tailscale on your phone"})
        return p
    if not ts["any_phone_online"]:
        newest = min((x["last_seen_s"] for x in ts["phones"] if x["last_seen_s"] is not None), default=None)
        names = ", ".join(x["name"] for x in ts["phones"][:2])
        p.update(state="phone_offline", level="warn", title="Open Tailscale on your phone",
                 detail=f"{names} has not been online on Tailscale ({ago(newest)}). Open the Tailscale app on the phone and switch it on.",
                 action={"id": "open_tailscale_phone", "label": "Open Tailscale on your phone"})
        return p
    ok_fw = fw_ts["port"] in ("open",)
    p.update(state="ok" if ok_fw else "likely", level="ok" if ok_fw else "warn",
             title="Works from anywhere" if ok_fw else "Probably works from anywhere",
             detail="Your phone is on Tailscale and Nimbus is listening on it." if ok_fw else "Your phone is on Tailscale. The firewall settings could not be read for certain.")
    return p


def snapshot(ctx, *, listeners: list[dict], serve_url: str | None = None, cfg: dict | None = None, lan_ip: str | None = None,
             lan_seen: bool = False, read=_read, ts_exe: str | None = None, python_exe: str | None = None) -> dict:
    """Everything Settings > Phone needs to be honest. Never raises."""
    cfg = cfg or {}
    port = next((l["port"] for l in listeners if l.get("kind") != "local"), None) or next((l["port"] for l in listeners), 0) or int(cfg.get("port") or 8790)
    lan = next((l["ip"] for l in listeners if l.get("kind") == "lan"), None) or lan_ip
    subnet = lan_subnet(ctx, lan) if lan else None
    fw = firewall_state(ctx, port, subnet, read, "lan", python_exe)
    fw_ts = firewall_state(ctx, port, subnet, read, "tailnet", python_exe)
    ts = tailscale_state(ctx, ts_exe)
    urls = _urls(listeners, serve_url)
    paths = [_ts_path(urls, ts, fw_ts, listeners), _home_path(urls, cfg, lan, subnet, fw, lan_seen)]
    ranked = sorted((p for p in paths if p.get("url")), key=lambda p: (
        {"ok": 0, "likely": 1}.get(p["state"], 2), 0 if p["cert"] == "trusted" else 1, 0 if p["id"] == "tailscale" else 1))
    qr = ranked[0]["id"] if ranked and ranked[0]["state"] in ("ok", "likely") else None
    for p in paths:
        p["qr"] = p["id"] == qr
    if qr and next(p for p in paths if p["id"] == qr)["state"] == "ok":
        best = next(p for p in paths if p["id"] == qr)
        head = {"level": "ok", "title": "A phone can reach Nimbus", "text": f"{best['label']}: {best['detail']}"}
    elif qr:
        best = next(p for p in paths if p["id"] == qr)
        head = {"level": "warn", "title": "A phone can probably reach Nimbus", "text": f"{best['label']}: {best['detail']}"}
    else:
        bad = next((p for p in paths if p["level"] == "bad"), None) or next((p for p in paths if p["level"] == "warn"), None) or paths[1]
        head = {"level": "bad" if bad["level"] == "bad" else "warn", "title": "A phone cannot reach Nimbus yet",
                "text": f"{bad['label']}: {bad['title']}. {bad['detail']}"}
    return {"port": port, "lan_ip": lan or "", "subnet": subnet or "", "paths": paths, "qr_path": qr, "headline": head,
            "firewall": {k: fw[k] for k in ("kind", "active", "port", "reason", "nimbus_rule", "can_fix", "live", "network")},
            "tailscale": {k: ts[k] for k in ("installed", "up", "name", "https", "phones", "any_phone_online", "state")},
            "checked_ms": int(time.time() * 1000)}


def pair_target(snap: dict | None, listeners: list[dict], serve_url: str | None) -> tuple[str, str, str]:
    """(base url, certificate fingerprint to pin, path id) for the pairing QR."""
    urls = _urls(listeners, serve_url)
    pid = (snap or {}).get("qr_path")
    if not pid or pid not in urls:
        pid = next((k for k in ("tailscale", "home") if k in urls), "")
    if pid and pid in urls:
        return urls[pid]["url"], urls[pid]["fingerprint"], pid
    return "", "", ""


# ---------------------------------------------------------------- the fix (explicit local click only)

def _result(ok: bool, message: str, **kw) -> dict:
    d = {"ok": ok, "message": message, "needs_terminal": "", "cancelled": False, "detail": ""}
    d.update(kw)
    return d


def _root_sh(ctx, script: str) -> dict:
    from installer.elevate_linux import run_root, tail
    r = run_root(ctx, ["sh", "-c", script])
    if r.needs_terminal:
        return _result(False, "Changing the firewall needs your password and no password dialog is available. Paste this in a terminal.",
                       needs_terminal=r.needs_terminal)
    if r.cancelled:
        return _result(False, "Cancelled at the password prompt. Nothing was changed.", cancelled=True)
    if not r.ok:
        return _result(False, "The firewall change failed. Nothing was left half done.", detail=tail(r.out))
    return _result(True, "")


def _state_dir(ctx) -> str:
    try:
        d = os.path.join(ctx.data_dir(), "phone")
    except Exception:  # noqa: BLE001
        d = os.path.join(tempfile.gettempdir(), "nimbus-phone")
    os.makedirs(d, exist_ok=True)
    return d


def _verb(opening: bool) -> str:
    return "opened" if opening else "closed"


def _change(ctx, port: int, subnet: str | None, read, opening: bool, source, python_exe: str | None = None) -> dict:
    ensure_local(source)
    if getattr(ctx, "os", "linux") == "windows":
        return _change_windows(ctx, port, opening)
    if not subnet:
        return _result(False, "Nimbus could not tell which home network to open. Connect to your Wi-Fi first.")
    fw = firewall_state(ctx, port, subnet, read, "lan")
    p = int(port)
    layers = fw["layers"]
    if not layers:
        return _result(True, "No firewall is blocking Nimbus, so there was nothing to change.")
    todo = [l for l in layers if (l["port"] != "open" or l["nimbus_rule"])] if opening else [l for l in layers if l["nimbus_rule"]]
    if not todo:
        return _result(True, f"Port {p} was already open." if opening else "Nimbus had not opened anything, so there was nothing to close.")
    scripts = []
    for layer in todo:
        kind = layer["kind"]
        if kind == "firewalld":
            rich = f'rule family="ipv4" source address="{subnet}" port port="{p}" protocol="tcp" accept'
            flag = "--add-rich-rule" if opening else "--remove-rich-rule"
            scripts.append(f"firewall-cmd --permanent {flag}={shlex.quote(rich)} && firewall-cmd --reload")
        elif kind == "ufw":
            if opening:
                scripts.append(f"ufw allow from {shlex.quote(subnet)} to any port {p} proto tcp comment {shlex.quote(RULE_NAME)}")
            else:
                scripts.append(f"ufw delete allow from {shlex.quote(subnet)} to any port {p} proto tcp")
        elif kind == "nftables":
            sc = _nft_script(ctx, layer, subnet, p, read, opening)
            if isinstance(sc, dict):
                return sc
            scripts.append(sc)
        else:
            return _result(False, "Nimbus does not know how to change this firewall.")
    res = _root_sh(ctx, " && ".join(f"({x})" for x in scripts) if len(scripts) > 1 else scripts[0])
    if not res["ok"]:
        return res
    after = firewall_state(ctx, p, subnet, read, "lan")
    if opening:
        good = after["port"] in ("open", "likely")
        return _result(good, f"Port {p} is now open to your home network ({subnet}) only." if good
                       else "The change ran, but the firewall still looks closed. Run the check again.")
    return _result(True, "Closed again. Phones on your home Wi-Fi can no longer reach Nimbus.")


def _nft_script(ctx, fw, subnet: str, port: int, read, opening: bool):
    """A root script for nftables, or a result dict when it cannot be done safely. The new text for /etc/nftables.conf is
    made here as the user (nothing is written yet); the root part validates it with `nft -c`, adds the rule to the live
    table without flushing anything, keeps a backup and only then replaces the file."""
    chain = fw.get("chain") or {}
    conf = read(NFT_CONF)
    rule = nft_rule_line(subnet, port)
    fam, tab, ch = chain.get("family"), chain.get("table"), chain.get("chain")
    new = nft_edit(conf, rule, remove=not opening, table=tab, chain=ch) if conf is not None else None
    if not (fam and tab and ch):
        return _result(False, "Nimbus could not find the incoming-connections chain in your nftables rules.")
    del_cmd = (f"for h in $(nft -a list chain {fam} {tab} {ch} | sed -n 's/.*comment \"{MARK}\".*# handle \\([0-9]*\\)$/\\1/p'); "
               f"do nft delete rule {fam} {tab} {ch} handle $h; done")
    # opening twice must not stack a second live rule: drop any earlier Nimbus rule, then insert
    live_cmd = f"{del_cmd} && nft insert rule {fam} {tab} {ch} {rule}" if opening else del_cmd
    if new is None:
        note = "nftables.conf has no input chain Nimbus can add to, so this change lasts until the next reboot." if opening else ""
        parts = [live_cmd]
        return " && ".join(parts) if parts[0] else _result(False, note or "Nothing to change.")
    cand = os.path.join(_state_dir(ctx), "nftables.new")
    with open(cand, "w", encoding="utf-8") as f:
        f.write(new)
    q = shlex.quote
    return " && ".join([f"nft -c -f {q(cand)}", live_cmd,
                        f"cp -p {q(NFT_CONF)} {q(NFT_CONF + '.nimbus-backup')}", f"cat {q(cand)} > {q(NFT_CONF)}"])


def _change_windows(ctx, port: int, opening: bool) -> dict:
    from installer.elevate_win import powershell, ps_quote
    name = ps_quote(RULE_NAME)
    drop = f"Get-NetFirewallRule -DisplayName {name} -ErrorAction SilentlyContinue | Remove-NetFirewallRule"
    if opening:
        script = (f"{drop}; New-NetFirewallRule -DisplayName {name} -Direction Inbound -Action Allow -Protocol TCP "
                  f"-LocalPort {int(port)} -RemoteAddress LocalSubnet -Profile Private | Out-Null")
    else:
        script = drop
    rc, out = ctx.run(powershell(script), elevate=True, timeout=120)
    if rc != 0:
        cancelled = rc in (1223, -1, 5) or "canceled by the user" in (out or "").lower()
        return _result(False, "Cancelled at the Windows permission prompt. Nothing was changed." if cancelled
                       else "The firewall change failed.", cancelled=cancelled, detail=(out or "")[-400:])
    if opening:
        return _result(True, f"Port {int(port)} is now open to your home network only, on private networks.")
    return _result(True, "Closed again. Phones on your home Wi-Fi can no longer reach Nimbus.")


def fix_firewall(ctx, port: int, subnet: str | None, read=_read, source="local") -> dict:
    """Open ONLY the Nimbus port to the local subnet. Raises Refused unless `source` is a local click."""
    return _change(ctx, port, subnet, read, True, source)


def close_firewall(ctx, port: int, subnet: str | None, read=_read, source="local") -> dict:
    """Undo `fix_firewall`: remove exactly the rule Nimbus added."""
    return _change(ctx, port, subnet, read, False, source)
