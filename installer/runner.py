"""RealCtx (the Ctx backends run against) and Installer (search -> pick -> gate -> install -> verify -> ledger).

Long jobs run on a worker thread owned by api.py; everything here is plain blocking code so tests can drive it
with FakeCtx. Root steps never see a password: Linux wraps argv in pkexec (polkit shows the user's own dialog),
Windows wraps it in Start-Process -Verb RunAs (UAC)."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import resolve, search, trust, verify
from .ledger import Ledger
from .types import Candidate, Outcome, UndoRecord

UA = "Nimbus-installer/1.0 (+https://github.com/Nicolaslahri)"
WIN = sys.platform.startswith("win")


class RealCtx:
    def __init__(self, emit=None, job_id: str = "", name: str = "", extras: dict | None = None, bridge=None,
                 cancel: threading.Event | None = None):
        self.os = "windows" if WIN else "linux"
        self._emit = emit or (lambda ev, data: None)
        self.job_id, self.name = job_id, name
        self.extras = extras or {}
        self._bridge = bridge
        self.cancel = cancel or threading.Event()
        self._last_emit = 0.0

    # ---- Ctx
    def run(self, argv, *, elevate=False, timeout=600, env=None, cwd=None):
        argv = [str(a) for a in argv]
        if elevate:
            if WIN:
                from .elevate_win import wrap_elevated
                argv = wrap_elevated(argv)
            elif argv[0] != "pkexec":
                argv = ["pkexec", *argv]
        e = dict(os.environ)
        e.update(env or {})
        kw = {"creationflags": 0x08000000} if WIN else {"start_new_session": True}
        try:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 env=e, cwd=cwd, text=True, errors="replace", **kw)
        except FileNotFoundError:
            return 127, f"{argv[0]}: not found"
        except OSError as ex:
            return 126, str(ex)
        timer = threading.Timer(timeout, self._kill, args=(p,))
        timer.start()
        lines: list[str] = []
        try:
            for line in p.stdout:  # type: ignore[union-attr]
                lines.append(line)
                if self.cancel.is_set():
                    self._kill(p)
                    break
                self._line(line)
            p.wait()
        finally:
            timer.cancel()
            p.stdout.close()  # type: ignore[union-attr]
        return p.returncode, "".join(lines)[-20000:]

    @staticmethod
    def _kill(p) -> None:
        try:
            p.kill()
        except OSError:
            pass

    def _line(self, line: str) -> None:
        now = time.monotonic()
        text = line.strip()
        if text and now - self._last_emit > 0.4:
            self._last_emit = now
            self.progress(text[:120])

    def have(self, exe: str) -> bool:
        import shutil
        return shutil.which(exe) is not None

    def progress(self, text, frac=None):
        self._emit("install_progress", {"id": self.job_id, "name": self.name, "text": text, "frac": frac})

    def http_json(self, url, *, timeout=15):
        if urllib.parse.urlsplit(url).scheme != "https":
            raise ValueError("only https")
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def download(self, url, dest, *, sha256=""):
        if urllib.parse.urlsplit(url).scheme != "https":
            raise ValueError("only https downloads")
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        h = hashlib.sha256()
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        tmp = dest + ".part"
        with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            n = 0
            while chunk := r.read(256 * 1024):
                if self.cancel.is_set():
                    raise RuntimeError("cancelled")
                f.write(chunk)
                h.update(chunk)
                n += len(chunk)
                if total:
                    self.progress("Downloading " + os.path.basename(dest), n / total)
        if sha256 and h.hexdigest() != sha256.lower().removeprefix("sha256:"):
            os.unlink(tmp)
            raise ValueError("checksum mismatch")
        os.replace(tmp, dest)
        return dest

    def data_dir(self):
        base = (os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")) if WIN else (
            os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"))
        d = os.path.join(base, "nimbus")
        os.makedirs(d, exist_ok=True)
        return d

    def bridge(self):
        return self._bridge


@dataclass
class Result:
    ok: bool
    summary: str
    undo: dict | None = None
    cand: Candidate | None = None
    declined: bool = False
    final: bool = False  # do not retry on another candidate
    needs_terminal: str = ""
    detail: str = ""
    alternatives: list[Candidate] = field(default_factory=list)


# What undoes an install of a thing Nimbus did not install itself ("uninstall obs"). Backend.uninstall runs it.
def default_removal(kind: str, name: str, os_name: str, ctx=None) -> tuple[list[list[str]], bool] | None:
    py = None
    if ctx is not None:
        vdir = os.path.join(ctx.data_dir(), "venv")
        py = os.path.join(vdir, "Scripts" if os_name == "windows" else "bin", "python.exe" if os_name == "windows" else "python")
    table = {
        "pacman": ([["pacman", "-Rns", "--noconfirm", name]], True),
        "aur": ([["pacman", "-Rns", "--noconfirm", name]], True),
        "flatpak": ([["flatpak", "uninstall", "-y", name]], False),
        "cargo": ([["cargo", "uninstall", name]], False),
        "pipx": ([["pipx", "uninstall", name]], False),
        "winget": ([["winget", "uninstall", "-e", "--id", name, "--silent"]], False),
        "scoop": ([["scoop", "uninstall", name]], False),
        "choco": ([["choco", "uninstall", "-y", name]], True),
        "vscode-ext": ([["code", "--uninstall-extension", name]], False),
    }
    if kind == "pip" and py:
        return [[py, "-m", "pip", "uninstall", "-y", name]], False
    return table.get(kind)


class Installer:
    """gate(cand) -> bool decides (through safety.risk); the Installer never asks by itself."""

    def __init__(self, ctx, backends: list, ledger: Ledger | None = None, gate=None, ask=None, say=None):
        self.ctx = ctx
        self.backends = backends
        self.ledger = ledger or Ledger()
        self.gate = gate or (lambda cand: True)
        self.ask = ask
        self.say = say or (lambda text: None)

    def backend_for(self, kind: str):
        return next((b for b in self.backends if b.kind == kind), None)

    # ---- install
    def install(self, intent) -> Result:
        ctx = self.ctx
        usable = search.eligible(self.backends, ctx, intent.kind_hint)
        if not usable:
            return Result(False, "There is no way to install that kind of thing on this computer yet.")
        ctx.progress("Looking for " + (intent.goal or ", ".join(intent.queries)) + "…")
        cands = search.search_all(ctx, usable, intent.queries)
        chosen, alts = resolve.pick(cands, intent.queries, intent.goal, self.ask, intent.kind_hint)
        if chosen is None:
            return Result(False, f"I could not find {intent.goal or intent.queries[0] if intent.queries else 'that'} "
                                 "in any package source.")
        # One retry if verify fails, but only on the same thing from another source: never on a different package
        # that merely sounds alike (obs-studio failing must not install obs-studio-browser).
        def same_thing(a: Candidate) -> bool:
            keys = {resolve.norm(chosen.title), resolve.norm(chosen.name.split("/")[-1].split(".")[-1])} - {""}
            return bool(keys & {resolve.norm(a.title), resolve.norm(a.name.split("/")[-1].split(".")[-1])}) \
                or resolve.relevance(a, intent.queries) >= 50
        same = [a for a in alts if same_thing(a) and a.tier <= chosen.tier][:1]
        attempts = [chosen] + same
        last: Result | None = None
        for i, cand in enumerate(attempts):
            if i and cand.kind == attempts[0].kind and cand.name == attempts[0].name:
                continue
            trust.apply(cand)
            if not self.gate(cand):
                return Result(False, f"Okay, I did not install {cand.title or cand.name}.", cand=cand, declined=True)
            last = self._install_one(cand)
            last.alternatives = alts
            if last.ok or last.needs_terminal or last.declined or last.final:
                return last
            ctx.progress(f"That did not work, trying {attempts[1].title or attempts[1].name}…" if i == 0 and len(attempts) > 1 else "")
        return last or Result(False, "Install failed.")

    def _install_one(self, cand: Candidate) -> Result:
        ctx = self.ctx
        b = self.backend_for(cand.kind)
        title = cand.title or cand.name
        if b is None:
            return Result(False, f"I cannot install from {cand.kind} here.", cand=cand)
        ctx.progress(f"Installing {title}…")
        try:
            out: Outcome = b.install(ctx, cand)
        except Exception as e:  # noqa: BLE001
            return Result(False, f"Installing {title} failed.", cand=cand, detail=str(e)[-400:])
        if out.needs_terminal:
            return Result(False, out.summary, cand=cand, needs_terminal=out.needs_terminal, detail=out.detail)
        if not out.ok:
            return Result(False, out.summary or f"Installing {title} failed.", cand=cand, detail=out.detail)
        ctx.progress(f"Checking {title} works…")
        try:
            ok, why = b.verify(ctx, cand)
        except Exception as e:  # noqa: BLE001
            ok, why = False, str(e)
        if not ok:
            return Result(False, f"{title} installed but I could not confirm it works.", cand=cand,
                          detail=verify.tail(why), final=bool(getattr(b, "no_retry", False)))
        undo = dict(out.undo or {})
        if undo:
            undo.setdefault("title", title)
            undo.setdefault("installed_at", time.time())
            self.ledger.add(undo)
        return Result(True, out.summary or f"Installed {title} via {cand.kind}.", undo=undo or None, cand=cand)

    # ---- remove
    def find_installed(self, intent) -> tuple[UndoRecord | None, dict | None]:
        """The thing to remove: the ledger first, then whatever a backend confirms is installed."""
        if not intent.queries and not intent.goal:
            rec = self.ledger.last()
            return (self.record(rec), rec) if rec else (None, None)
        for q in [intent.goal, *intent.queries]:
            rec = self.ledger.find(q) if q else None
            if rec:
                return self.record(rec), rec
        usable = [b for b in search.eligible(self.backends, self.ctx, intent.kind_hint)]
        cands = search.search_all(self.ctx, usable, intent.queries)
        for c in resolve.rank(cands, intent.queries, intent.kind_hint)[:6]:
            b = self.backend_for(c.kind)
            try:
                present = b is not None and b.verify(self.ctx, c)[0]
            except Exception:  # noqa: BLE001
                present = False
            if present:
                rem = default_removal(c.kind, c.name, self.ctx.os, self.ctx)
                if rem:
                    return UndoRecord(c.kind, c.name, self.ctx.os, rem[0], elevate=rem[1], note=c.title), None
        return None, None

    @staticmethod
    def record(rec: dict) -> UndoRecord:
        names = {f.name for f in dataclasses.fields(UndoRecord)}
        return UndoRecord(**{k: v for k, v in rec.items() if k in names})

    def remove(self, undo: UndoRecord, ledger_rec: dict | None = None) -> Result:
        b = self.backend_for(undo.kind)
        title = (ledger_rec or {}).get("title") or undo.note or undo.name
        if b is None:
            return Result(False, f"I do not know how to remove {title}.")
        if undo.elevate and not trust.elevated_remove_ok(undo.kind, undo.name, undo.remove_argv):
            return Result(False, f"I will not remove {title} with administrator rights: its undo record was changed.")
        self.ctx.progress(f"Removing {title}…")
        try:
            out = b.uninstall(self.ctx, undo)
        except Exception as e:  # noqa: BLE001
            return Result(False, f"Removing {title} failed.", detail=str(e)[-400:])
        if out.needs_terminal:
            return Result(False, out.summary, needs_terminal=out.needs_terminal, detail=out.detail)
        if not out.ok:
            return Result(False, out.summary or f"Removing {title} failed.", detail=out.detail)
        self.ledger.remove({"kind": undo.kind, "name": undo.name})
        return Result(True, out.summary or f"Removed {title}.")
