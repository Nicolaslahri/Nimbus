"""Tailscale discovery and TLS for the phone gateway.

Three ways to get HTTPS, tried by `make_context` in the order the mode asks for:
  serve        `tailscale serve` terminates HTTPS (real certificate, tailnet only, never Funnel) and forwards plain HTTP to
               the gateway's loopback port. The gateway then listens on loopback only and needs no certificate itself.
  auto         a real Tailscale certificate on the tailnet listener when the tailnet has HTTPS certificates on, otherwise
               a self-signed certificate made locally, with a warning (PWA install, microphone and the service worker may
               refuse to work on a self-signed page).
  self-signed  skip the Tailscale certificate.
  off          plain HTTP; only ever accepted on loopback and the tailnet (WireGuard already encrypts the tailnet).
Nothing here talks to the internet except `tailscale cert`, which Tailscale itself runs against its own service.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import ssl
import subprocess
import sys

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
CREATE_NO_WINDOW = 0x08000000 if WIN else 0
CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale addresses


def ip_of(s: str):
    try:
        return ipaddress.ip_address(str(s).split("%")[0])
    except ValueError:
        return None


def is_tailnet(s: str) -> bool:
    a = ip_of(s)
    return bool(a and a.version == 4 and a in CGNAT)


def run(cmd: list[str], timeout: float = 6) -> str:
    """stdout of `cmd`, or "" when it fails, is missing or times out."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def find_tailscale() -> str | None:
    p = shutil.which("tailscale")
    if p:
        return p
    if WIN:
        c = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe")
        return c if os.path.exists(c) else None
    if MAC and os.path.exists("/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        return "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    return None


def tailnet_ip(runner=run) -> str | None:
    """This machine's tailnet IPv4 (100.64.0.0/10), or None when Tailscale is down or missing."""
    ts = find_tailscale()
    if ts:
        for line in runner([ts, "ip", "-4"]).split():
            if is_tailnet(line):
                return line
    out = runner(["ipconfig"] if WIN else ["ifconfig"] if MAC else ["ip", "-4", "-o", "addr"])
    for m in re.finditer(r"\b(100\.(?:\d{1,3}\.){2}\d{1,3})\b", out):
        if is_tailnet(m.group(1)):
            return m.group(1)
    return None


def tailnet_dns_name(runner=run) -> str | None:
    """The MagicDNS name of this machine (host.tailnet.ts.net), or None."""
    ts = find_tailscale()
    if not ts:
        return None
    try:
        name = (json.loads(runner([ts, "status", "--json"]) or "{}").get("Self") or {}).get("DNSName", "")
    except ValueError:
        return None
    name = str(name).rstrip(".")
    return name or None


# ---------------------------------------------------------------- tailscale serve

def serve_args(port: int, https_port: int = 8443) -> list[str]:
    """Command that makes `tailscale serve` front the loopback port. Serve is tailnet-only; Funnel is never used."""
    return ["serve", "--bg", f"--https={int(https_port)}", f"http://127.0.0.1:{int(port)}"]


def serve_apply(port: int, https_port: int = 8443, runner=run) -> tuple[bool, str]:
    """Point `tailscale serve` at the gateway. Returns (ok, https URL or the reason it failed)."""
    ts, name = find_tailscale(), tailnet_dns_name(runner)
    if not ts or not name:
        return False, "Tailscale is not running or has no MagicDNS name"
    runner([ts, *serve_args(port, https_port)], 20)
    status = runner([ts, "serve", "status"], 10)
    if f"127.0.0.1:{int(port)}" not in status:
        return False, "tailscale serve did not accept the configuration (HTTPS certificates must be enabled for the tailnet)"
    return True, f"https://{name}:{int(https_port)}"


def serve_off(https_port: int = 8443, runner=run) -> None:
    ts = find_tailscale()
    if ts:
        runner([ts, "serve", f"--https={int(https_port)}", "off"], 15)


# ---------------------------------------------------------------- certificates

def server_context(cert: str, key: str) -> ssl.SSLContext | None:
    try:
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.minimum_version = ssl.TLSVersion.TLSv1_2
        c.load_cert_chain(cert, key)
        return c
    except (ssl.SSLError, OSError):
        return None


def cert_fingerprint(cert_path: str) -> str | None:
    """sha256 of the leaf certificate (hex, upper case, colon separated): what the pairing QR pins."""
    try:
        with open(cert_path, "r", encoding="ascii") as f:
            pem = f.read()
        der = ssl.PEM_cert_to_DER_cert(pem[pem.index("-----BEGIN CERTIFICATE-----"):pem.index("-----END CERTIFICATE-----") + 25])
    except (OSError, ValueError):
        return None
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def _private_key_file(path: str) -> None:
    if not WIN:
        os.chmod(path, 0o600)


def selfsigned(folder: str, hosts: list[str], runner=run) -> tuple[str, str] | None:
    """(cert, key) paths of a self-signed P-256 certificate covering `hosts` (IPs and names). Reused while it covers them."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    cert, key, stamp = (os.path.join(folder, n) for n in ("selfsigned.crt", "selfsigned.key", "selfsigned.hosts"))
    want = ",".join(sorted(set(hosts)))
    try:
        if os.path.exists(cert) and os.path.exists(key):
            with open(stamp, encoding="utf-8") as f:
                if f.read() == want:
                    return cert, key
    except OSError:
        pass
    san = ",".join(("IP:" if ip_of(h) else "DNS:") + h for h in sorted(set(hosts)))
    made = False
    if shutil.which("openssl"):
        runner(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                "-keyout", key, "-out", cert, "-days", "825", "-subj", "/CN=Nimbus phone", "-addext", f"subjectAltName={san}"], 30)
        made = os.path.exists(cert) and os.path.exists(key)
    if not made:
        made = _selfsigned_py(cert, key, hosts)
    if not made:
        return None
    _private_key_file(key)
    with open(stamp, "w", encoding="utf-8") as f:
        f.write(want)
    return cert, key


def _selfsigned_py(cert: str, key: str, hosts: list[str]) -> bool:
    try:
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        return False
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Nimbus phone")])
    sans = [x509.IPAddress(ip_of(h)) if ip_of(h) else x509.DNSName(h) for h in hosts]
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=825))
         .add_extension(x509.SubjectAlternativeName(sans), critical=False).sign(k, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))
    return True


def tailscale_cert(folder: str, name: str, runner=run) -> tuple[str, str] | None:
    ts = find_tailscale()
    if not ts or not name:
        return None
    os.makedirs(folder, mode=0o700, exist_ok=True)
    cert, key = os.path.join(folder, "tailscale.crt"), os.path.join(folder, "tailscale.key")
    for f in (cert, key):  # a stale pair must not pass for a fresh one
        if os.path.exists(f):
            os.remove(f)
    runner([ts, "cert", "--cert-file", cert, "--key-file", key, name], 40)
    if os.path.exists(cert) and os.path.exists(key):
        _private_key_file(key)
        return cert, key
    return None


class TlsPlan:
    """What `make_context` decided for one listener."""

    def __init__(self, ctx: ssl.SSLContext | None, host: str, note: str, warning: str = "", cert: str | None = None,
                 kind: str = "none") -> None:
        self.ctx, self.host, self.note, self.warning, self.cert, self.kind = ctx, host, note, warning, cert, kind

    @property
    def fingerprint(self) -> str | None:
        return cert_fingerprint(self.cert) if self.cert else None


def make_context(folder: str, host: str, listener: str, mode: str = "auto", dns_name: str | None = None,
                 allow_http: bool = False, runner=run, extra_hosts: list[str] | None = None) -> TlsPlan:
    """TLS for a listener. `listener` is "local" (loopback), "tailnet" or "lan". Raises ValueError when the mode cannot be
    honoured safely (for example plain HTTP on the LAN)."""
    mode = (mode or "auto").lower()
    if listener == "local":  # http://127.0.0.1 is already a secure context for browsers; nothing travels the network
        return TlsPlan(None, host, "plain HTTP on loopback", kind="none")
    if mode == "serve":
        raise ValueError("tls=serve means Tailscale serves HTTPS: only the loopback listener exists, no certificate is needed")
    if mode == "off":
        if listener == "lan" and not allow_http:
            raise ValueError("plain HTTP on the LAN is off: turn TLS on or set phone.allow_http")
        return TlsPlan(None, host, "plain HTTP (tls off)", "TLS is off: the phone cannot install the app or use the microphone on this address",
                       kind="none")
    if mode == "auto" and listener == "tailnet":
        name = dns_name or tailnet_dns_name(runner)
        got = tailscale_cert(folder, name, runner) if name else None
        ctx = server_context(*got) if got else None
        if ctx:
            return TlsPlan(ctx, name, "Tailscale certificate", cert=got[0], kind="tailscale")
    hosts = [host, "127.0.0.1", "localhost"] + ([dns_name] if dns_name else []) + list(extra_hosts or [])
    got = selfsigned(folder, hosts, runner)
    ctx = server_context(*got) if got else None
    if ctx:
        return TlsPlan(ctx, host, "self-signed certificate",
                       "Self-signed certificate: the phone asks you to trust it once, and installing the app, the microphone "
                       "and notifications may not work. Enable Tailscale HTTPS certificates or tls=serve for a real one.",
                       cert=got[0], kind="selfsigned")
    if listener == "tailnet":
        return TlsPlan(None, host, "plain HTTP over the tailnet (encrypted by Tailscale)",
                       "No way to make HTTPS (install openssl or enable Tailscale HTTPS certificates): plain HTTP over the tailnet. "
                       "The phone cannot install the app or use the microphone.", kind="none")
    raise ValueError("no way to make HTTPS (install openssl or enable Tailscale HTTPS certificates) and plain HTTP is not allowed here")
