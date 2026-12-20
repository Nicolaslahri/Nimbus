# SPDX-License-Identifier: MIT
"""A very small browser for tests: HTTPS to the mock shop with a cookie jar, forms and links, and iframes.

It is an *executor* in the sense of ``shop.merchants.base.Executor``: ``run(spec)`` runs a DOM routine on the current
page through the Python reference engine, and clicks cause real navigation. It is not a JavaScript engine: the mock
shop is server-rendered on purpose. Clicking a wrapper element reaches its sole inner control (a stand-in for event
delegation); anything else that is not a link or a submit control does nothing.
"""
from __future__ import annotations

import http.client
import socket
import ssl
from urllib.parse import urlencode, urljoin, urlsplit

from shop.merchants import engine
from shop.merchants.dom import Node, select_all


class _Conn(http.client.HTTPSConnection):
    def __init__(self, host, port, ctx, server_hostname):
        super().__init__("127.0.0.1", port, context=ctx, timeout=10)
        self._sni = server_hostname

    def connect(self):
        sock = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self._sni)


class MiniBrowser:
    def __init__(self, shop):
        self.shop = shop
        ctx = ssl.create_default_context(cafile=shop.ca_pem)
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        self.ctx = ctx
        self.cookies: dict[str, dict[str, str]] = {}
        self.page: engine.Page | None = None
        self.history: list[str] = []
        self.requests: list[tuple[str, str]] = []

    # ---- network
    def _fetch(self, method: str, url: str, form: dict | None = None, hops: int = 8) -> tuple[str, str]:
        u = urlsplit(url)
        host = u.hostname or ""
        body = urlencode(form).encode() if form is not None else None
        headers = {"Host": u.netloc, "Connection": "close"}
        jar = self.cookies.get(host, {})
        if jar:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        c = _Conn(host, u.port or 443, self.ctx, host)
        c.request(method, (u.path or "/") + (f"?{u.query}" if u.query else ""), body=body, headers=headers)
        r = c.getresponse()
        data = r.read().decode("utf-8", "replace")
        for k, v in r.getheaders():
            if k.lower() == "set-cookie":
                kv = v.split(";")[0]
                n, _, val = kv.partition("=")
                self.cookies.setdefault(host, {})[n] = val
        self.requests.append((method, url))
        c.close()
        if r.status in (301, 302, 303) and hops:
            return self._fetch("GET", urljoin(url, r.getheader("Location") or "/"), None, hops - 1)
        return url, data

    def goto(self, url: str) -> engine.Page:
        final, html = self._fetch("GET", url)
        self.page = self._page(html, final)
        self.history.append(final)
        return self.page

    def _page(self, html: str, url: str) -> engine.Page:
        p = engine.Page(html, url, on_click=self._on_click)
        p.on_type = self._on_type
        return p

    def _on_type(self, node: Node, text: str) -> None:
        """What a real page does when the type_search routine fills a search box and presses Enter: the form is submitted."""
        node.attrs["value"] = text
        form = node.closest("form")
        btns = select_all(form, "button, input[type=submit]") if form is not None else []
        if btns:
            self._on_click(btns[0])

    @property
    def url(self) -> str:
        return self.page.url if self.page else ""

    def cookie(self, host: str, name: str = "sid") -> str:
        return self.cookies.get(host, {}).get(name, "")

    # ---- executor interface
    def run(self, spec: dict) -> dict:
        assert self.page is not None, "goto() first"
        return engine.run(self.page, spec)

    def frame(self, index: int = 0) -> "FrameExecutor":
        """Executor for the n-th iframe of the page (a separate origin, ``top`` False)."""
        assert self.page is not None
        frames = select_all(self.page.doc.root, "iframe")
        src = urljoin(self.page.url, frames[index].attrs["src"])
        _, html = self._fetch("GET", src)
        return FrameExecutor(engine.Page(html, src, top=False))

    # ---- clicks
    def _on_click(self, node: Node) -> None:
        target = self._clickable(node)
        if target is None:
            return
        page = self.page
        assert page is not None
        if target.tag == "a" and target.attrs.get("href"):
            return self._nav(urljoin(page.url, target.attrs["href"]))
        form = target.closest("form")
        if form is not None and (target.tag == "button" and target.attrs.get("type", "submit") == "submit" or target.attrs.get("type") == "submit"):
            data: dict[str, str] = {}
            for inp in select_all(form, "input, select, textarea"):
                t = inp.attrs.get("type", "text").lower()
                name = inp.attrs.get("name")
                if not name or t in ("submit", "button"):
                    continue
                if t in ("checkbox", "radio") and "checked" not in inp.attrs:
                    continue
                data[name] = inp.attrs.get("value", "on" if t in ("checkbox", "radio") else "")
            if target.attrs.get("name"):
                data[target.attrs["name"]] = target.attrs.get("value", "")
            action = urljoin(page.url, form.attrs.get("action", page.url))
            method = form.attrs.get("method", "get").upper()
            if method == "GET":
                sep = "&" if "?" in action else "?"
                return self._nav(action + (sep + urlencode(data) if data else ""))
            final, html = self._fetch("POST", action, data)
            self.page = self._page(html, final)
            self.history.append(final)

    def _nav(self, url: str) -> None:
        self.goto(url)

    def _clickable(self, node: Node):
        n: Node | None = node
        while n is not None:
            if n.tag == "a" or n.tag == "button" or (n.tag == "input" and n.attrs.get("type") in ("submit", "button")):
                return n
            n = n.parent
        inner = [d for d in node.descendants() if d.tag in ("a", "button") or (d.tag == "input" and d.attrs.get("type") == "submit")]
        return inner[0] if len(inner) == 1 else None

    def type_into(self, *a, **k):  # pragma: no cover
        raise AssertionError("MiniBrowser is read/click only on purpose: tests drive logins through the form helpers below")

    def submit_form(self, form_css: str, values: dict[str, str]) -> None:
        """Test-side stand-in for the *user* (or the wallet fill broker) typing into a form and pressing its submit control."""
        assert self.page is not None
        form = select_all(self.page.doc.root, form_css)[0]
        for name, v in values.items():
            inp = [i for i in select_all(form, "input") if i.attrs.get("name") == name][0]
            inp.attrs["value"] = v
        btn = select_all(form, "button, input[type=submit]")[0]
        self._on_click(btn)


class FrameExecutor:
    def __init__(self, page: engine.Page):
        self.page = page

    def run(self, spec: dict) -> dict:
        return engine.run(self.page, spec)
