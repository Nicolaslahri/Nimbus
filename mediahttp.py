"""A tiny JSON-over-HTTP helper for the media integrations, with one seam (`opener`) that tests replace."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)

UA = "Nimbus desktop assistant"


class HttpError(Exception):
    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(f"HTTP {status}" + (f": {message}" if message else ""))
        self.status = status


def _default_opener(req: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(req, timeout=timeout)


opener = _default_opener  # tests assign a fake taking (Request, timeout) and returning a file-like object


def request(method: str, url: str, *, params: dict | None = None, headers: dict | None = None,
            json_body=None, form: dict | None = None, timeout: float = 8):
    """(parsed JSON or None for an empty body). Raises HttpError for 4xx/5xx. Never logs headers or bodies."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    hdrs = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        hdrs["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with opener(req, timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.reason if isinstance(e.reason, str) else "") from None
    except urllib.error.URLError as e:
        raise ConnectionError(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {e.reason}") from None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None
