"""FakeCtx: a Ctx for tests. Nothing here touches the network, subprocess or the real package managers.

    ctx = FakeCtx(os="linux", have={"pacman"})
    ctx.script(("pacman", "-Ss"), (0, "extra/obs-studio 30.0\\n    Live streaming"))
    ctx.http["https://pypi.org/pypi/openpyxl/json"] = {...}
    ctx.files["https://x/y.zip"] = b"..."          # bytes `download` writes to dest
    ctx.calls                                       # every run(): (argv, elevate)
"""
from __future__ import annotations

import os
import tempfile


class FakeCtx:
    def __init__(self, os: str = "linux", have=(), data_dir: str | None = None, bridge=None):  # noqa: A002
        self.os = os
        self._have = set(have)
        self._data = data_dir or tempfile.mkdtemp(prefix="nimbus-fakectx-")
        self._bridge = bridge
        self.scripts: list[tuple[tuple, object]] = []
        self.calls: list[tuple[list[str], bool]] = []
        self.progress_log: list[tuple[str, float | None]] = []
        self.http: dict[str, object] = {}
        self.files: dict[str, bytes] = {}
        self.downloads: list[tuple[str, str]] = []
        self.on_run = None  # optional hook(argv, cwd) for tests that need side effects (files appearing)
        self.extras: dict = {}  # e.g. {"repo_setup": callable}

    # ---- scripting
    def script(self, prefix: tuple, result) -> None:
        """result: (rc, output), or a callable(argv) -> (rc, output). Longest matching prefix wins."""
        self.scripts.append((tuple(prefix), result))

    def ran(self, *prefix: str) -> bool:
        return any(a[:len(prefix)] == list(prefix) for a, _ in self.calls)

    # ---- Ctx
    def run(self, argv, *, elevate=False, timeout=600, env=None, cwd=None):
        argv = list(argv)
        self.calls.append((argv, elevate))
        if self.on_run:
            self.on_run(argv, cwd)
        best = None
        for prefix, res in self.scripts:
            if tuple(argv[:len(prefix)]) == prefix and (best is None or len(prefix) > len(best[0])):
                best = (prefix, res)
        if best is None:
            return 0, ""
        res = best[1]
        return res(argv) if callable(res) else res

    def have(self, exe: str) -> bool:
        return exe in self._have

    def progress(self, text, frac=None):
        self.progress_log.append((text, frac))

    def http_json(self, url, *, timeout=15):
        for k, v in self.http.items():
            if url == k or url.startswith(k):
                if isinstance(v, Exception):
                    raise v
                return v
        raise OSError(f"no fake response for {url}")

    def download(self, url, dest, *, sha256=""):
        self.downloads.append((url, dest))
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with open(dest, "wb") as f:
            f.write(self.files.get(url, b""))
        return dest

    def data_dir(self):
        return self._data

    def bridge(self):
        return self._bridge


class FakeBridge:
    """The Chrome bridge: `call(op, **kw)`. `pages` maps a url substring to a state dict; clicks are recorded."""
    def __init__(self, pages: dict | None = None):
        self.pages = pages or {}
        self.calls: list[tuple[str, dict]] = []
        self.url = ""
        self.after_click: dict | None = None  # state swapped in after any click (page after "Add to Chrome")

    def call(self, op, timeout=12, **kw):
        self.calls.append((op, kw))
        if op == "navigate":
            self.url = kw["url"]
            return {"url": self.url}
        if op in ("click", "click_selector"):
            if self.after_click is not None:
                key = next((k for k in self.pages if k in self.url), self.url)
                self.pages[key] = self.after_click
            return {"clicked": "Add to Chrome"}
        if op == "state":
            for k, v in self.pages.items():
                if k in self.url:
                    return v
            return {"elements": []}
        return {}
