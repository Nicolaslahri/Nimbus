"""One rule for every outgoing web request that carries a key, token or password: a redirect never takes it to another site.

Python's urllib follows a 301/302/303 and copies every header of the first request onto the next, Authorization and the
`X-Plex-Token` / `X-Emby-Token` style keys included, whatever host the Location names, and from https to plain http. A
server that is compromised, a proxy login page that bounces to a vendor, or an open redirect on the right host is enough to
hand the token over. Importing this module installs the rule for urllib's default opener, so `urllib.request.urlopen`
(and the test fakes that replace it) keep working unchanged:

  * https to http: refused.
  * the same site (same scheme, host and port, or the same host upgraded from http to https): headers are kept.
  * any other host: the request is followed without its sign-in headers (only the harmless ones below stay), which is what
    a pre-signed download link needs, and the token is not part of it.
"""
from __future__ import annotations

import sys
import urllib.parse

KEEP = {"user-agent", "accept", "accept-language", "accept-encoding"}
DEFAULT_PORT = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int]:
    u = urllib.parse.urlsplit(url)
    scheme = (u.scheme or "").lower()
    try:
        port = u.port or DEFAULT_PORT.get(scheme, 0)
    except ValueError:
        port = 0
    return scheme, (u.hostname or "").lower(), port


def same_site(old: str, new: str) -> bool:
    """True when the credentials of `old` may go to `new`."""
    o, n = _origin(old), _origin(new)
    if o == n:
        return True
    return o[0] == "http" and n[0] == "https" and o[1] == n[1] and n[2] == 443 and o[2] in (80, 0)


_cls = None


def _redirect_class():
    """SafeRedirect, built on first use: subclassing urllib's handler needs urllib.request, which the daemon's start-up
    keeps unloaded until it is warm (lazyboot), so merely importing this module must not load it."""
    global _cls
    if _cls is None:
        import urllib.request

        class SafeRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                old = req.full_url
                new_abs = urllib.parse.urljoin(old, newurl)
                if _origin(old)[0] == "https" and _origin(new_abs)[0] != "https":
                    return None  # never downgrade: the caller gets the HTTPError for the redirect
                out = super().redirect_request(req, fp, code, msg, headers, newurl)
                if out is None or same_site(old, new_abs):
                    return out
                for k in list(out.headers):
                    if k.lower() not in KEEP:
                        del out.headers[k]
                out.unredirected_hdrs.clear()
                return out

        _cls = SafeRedirect
    return _cls


def __getattr__(name):  # safehttp.SafeRedirect
    if name == "SafeRedirect":
        return _redirect_class()
    raise AttributeError(name)


def install() -> None:
    """Make SafeRedirect the redirect handler of urllib's default opener (once)."""
    import urllib.request
    cls = _redirect_class()
    current = getattr(urllib.request, "_opener", None)
    if current is not None and any(isinstance(h, cls) for h in getattr(current, "handlers", [])):
        return
    urllib.request.install_opener(urllib.request.build_opener(cls))


def _install_when_urllib_loads() -> None:
    mod = sys.modules.get("urllib.request")
    try:
        import lazyboot
        if mod is not None and type(mod).__name__ == "_LazyModule":
            lazyboot.after_load("urllib.request", install)   # the rule goes in the moment urllib.request is really loaded
            return
    except ImportError:
        pass
    install()


_install_when_urllib_loads()
