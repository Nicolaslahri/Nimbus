"""Optional self-hosted ntfy publisher: the alternative to Web Push.

Off unless the user supplies their own ntfy server URL and topic in Settings. It
sends the same content-free text as Web Push (title and a generic line), so a
server the user runs sees "Nimbus needs you" and nothing about the task.

Nothing is sent to ntfy.sh or any default server: with no URL there is no publisher.
"""
from __future__ import annotations

import base64
import ipaddress
import re
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PRIORITY = {"confirm": "high", "review": "high", "error": "high", "done": "default"}
TAGS = {"confirm": "raised_hand", "review": "hourglass_flowing_sand", "error": "warning", "done": "white_check_mark"}


class NtfyConfigError(ValueError):
    pass


def _is_private_host(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host in ("localhost",) or host.endswith((".local", ".lan", ".home", ".internal", ".ts.net"))
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10")


def validate_server(url: str, allow_plain_http_public: bool = False) -> str:
    """Normalise the user's server URL. Plain http is accepted only for private/tailnet hosts."""
    if not isinstance(url, str) or not url.strip():
        raise NtfyConfigError("server URL is empty")
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise NtfyConfigError("server must be an http(s) URL without credentials")
    if parts.scheme == "http" and not _is_private_host(host) and not allow_plain_http_public:
        raise NtfyConfigError("plain http is only allowed for a private or tailnet host")
    if parts.query or parts.fragment:
        raise NtfyConfigError("server URL must not carry a query")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float = 8.0) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (scheme checked)
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


class NtfyPublisher:
    """``publish(kind, payload)`` matches what ``push.Notifier`` calls."""

    def __init__(self, server: str, topic: str, token: str = "", user: str = "", password: str = "",
                 click_url: str = "", transport=None, allow_plain_http_public: bool = False):
        self.server = validate_server(server, allow_plain_http_public)
        if not TOPIC_RE.match(topic or ""):
            raise NtfyConfigError("topic must be 1-64 letters, digits, - or _")
        self.topic = topic
        self.token = token
        self.user, self.password = user, password
        self.click_url = click_url  # optional: the tailnet PWA address, so a tap opens Nimbus
        if click_url:
            validate_server(click_url, True)
        self.transport = transport or urllib_transport
        self.last_status = 0

    @classmethod
    def from_config(cls, raw: dict | None, **kw) -> "NtfyPublisher | None":
        """Build from the settings dict, or None when ntfy is not configured/enabled."""
        if not isinstance(raw, dict) or not raw.get("enabled") or not raw.get("server"):
            return None
        return cls(raw["server"], raw.get("topic", ""), raw.get("token", ""), raw.get("user", ""),
                   raw.get("password", ""), raw.get("click_url", ""), **kw)

    def _headers(self, kind: str, payload: dict) -> dict:
        headers = {
            "Title": _ascii(payload.get("title", "Nimbus")),
            "Priority": PRIORITY.get(kind, "default"),
            "Tags": TAGS.get(kind, ""),
            "Content-Type": "text/plain; charset=utf-8",
        }
        if self.click_url:
            headers["Click"] = self.click_url
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        elif self.user:
            cred = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            headers["Authorization"] = f"Basic {cred}"
        return headers

    def publish(self, kind: str, payload: dict) -> bool:
        text = str(payload.get("body", "")) or "Open Nimbus."
        status = self.transport(f"{self.server}/{quote(self.topic)}", self._headers(kind, payload), text.encode("utf-8"))
        self.last_status = status
        return 200 <= status < 300


def _ascii(text: str) -> str:
    return text.encode("ascii", "ignore").decode("ascii") or "Nimbus"
