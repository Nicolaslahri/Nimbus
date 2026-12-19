"""Fonts: Google Fonts (the google/fonts repository) into the user font folder. No root, no system change."""
from __future__ import annotations

import os
import re

from .. import verify
from ..ledger import make_undo
from ..types import TIER_A, Candidate, Outcome, UndoRecord

API = "https://api.github.com/repos/google/fonts/contents/"
LICENSE_DIRS = ("ofl", "apache", "ufl")
FONT_EXT = (".ttf", ".otf")
FILLER = re.compile(r"\b(?:fonts?|typefaces?|family|the|a|an|please)\b", re.I)


def slug(query: str) -> str:
    return re.sub(r"[^a-z0-9]", "", FILLER.sub(" ", query.lower()))


def fonts_dir(ctx) -> str:
    if ctx.os == "windows":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"),
                            "Microsoft", "Windows", "Fonts")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "fonts", "nimbus")


def _regname(path: str) -> str:
    return " (OpenType)" if path.lower().endswith(".otf") else " (TrueType)"


from ..elevate_win import ps_quote  # noqa: E402  (one quoting rule for every PowerShell line, curly quotes included)


class FontBackend:
    kind = "font"
    os = ("linux", "windows")

    def available(self, ctx) -> bool:
        return True

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        s = slug(query)
        if not s:
            return []
        for lic in LICENSE_DIRS:
            try:
                entries = ctx.http_json(f"{API}{lic}/{s}")
            except Exception:  # noqa: BLE001
                continue
            files = [e for e in (entries if isinstance(entries, list) else [])
                     if str(e.get("name", "")).lower().endswith(FONT_EXT) and e.get("download_url")]
            if not files:
                continue
            title = re.sub(r"\[.*?\]|-.*", "", files[0]["name"].rsplit(".", 1)[0]) or s
            return [Candidate("font", s, title=title, source="google-fonts", tier=TIER_A,
                              meta={"files": [(e["name"], e["download_url"]) for e in files][:24], "license": lic,
                                    "exact": True, "description": f"{title} font family"})]
        return []

    def install(self, ctx, cand: Candidate) -> Outcome:
        dest = fonts_dir(ctx)
        if ctx.os != "windows":
            dest = os.path.join(dest, cand.name)
        os.makedirs(dest, exist_ok=True)
        paths = []
        files = cand.meta.get("files") or []
        for i, (fname, url) in enumerate(files):
            ctx.progress(f"Downloading {fname}", (i + 1) / max(1, len(files)))
            p = os.path.join(dest, os.path.basename(fname))
            try:
                ctx.download(url, p)
            except Exception as e:  # noqa: BLE001
                return Outcome(False, f"Downloading the {cand.title} font failed.", detail=str(e)[-300:])
            paths.append(p)
        if not paths:
            return Outcome(False, "That font has no files to install.")
        if ctx.os == "windows":
            script = "; ".join(
                "New-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts' -Name "
                f"{ps_quote(os.path.basename(p) + _regname(p))} -Value {ps_quote(p)} -PropertyType String -Force | Out-Null"
                for p in paths)
            ctx.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60)
            undo_argv = [["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(
                f"Remove-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts' -Name "
                f"{ps_quote(os.path.basename(p) + _regname(p))} -ErrorAction SilentlyContinue; "
                f"Remove-Item -LiteralPath {ps_quote(p)} -Force -ErrorAction SilentlyContinue" for p in paths)]]
        else:
            ctx.run(["fc-cache", "-f", dest], timeout=120)
            undo_argv = [["rm", "-rf", dest], ["fc-cache", "-f"]]
        undo = make_undo("font", cand.name, ctx.os, undo_argv, note=dest, title=cand.title or cand.name)
        return Outcome(True, f"Installed the {cand.title} font ({len(paths)} files). Restart apps to see it.", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        d = fonts_dir(ctx)
        if ctx.os == "windows":
            ok = all(os.path.exists(os.path.join(d, os.path.basename(n))) for n, _ in (cand.meta.get("files") or [])[:1])
            return ok, d
        rc, out = ctx.run(["fc-list", ":", "family"], timeout=60)
        title = (cand.title or cand.name).lower()
        return rc == 0 and title in out.lower(), verify.tail(out, 3)

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=120)
            if rc != 0:
                return Outcome(False, f"Removing the {undo.name} font failed.", detail=verify.tail(out))
        return Outcome(True, f"Removed the {undo.name} font.")


BACKEND = FontBackend()
