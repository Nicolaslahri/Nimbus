"""Premiere Pro / Adobe panels. CEP panels (.zxp) are unzipped into the per-user CEP folder; UXP plugins (.ccx)
go through Adobe's own Unified Plugin Installer. Windows only: the Adobe apps do not run on Linux."""
from __future__ import annotations

import os
import re
import urllib.parse
import zipfile
from xml.etree import ElementTree as ET

from .. import verify
from ..ledger import make_undo
from ..types import TIER_B, TIER_C, Candidate, Outcome, UndoRecord

UPIA = r"C:\Program Files\Common Files\Adobe\Adobe Desktop Common\RemoteComponents\UPI\UnifiedPluginInstallerAgent\UnifiedPluginInstallerAgent.exe"
CEP_VERSIONS = (9, 10, 11, 12)
ADOBE_WORDS = re.compile(r"\b(?:adobe|premiere(?: pro)?|after effects|photoshop|illustrator|extension|plug-?in|for)\b", re.I)


def cep_dir(ctx) -> str:
    return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~/AppData/Roaming"), "Adobe", "CEP", "extensions")


def ps(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def bundle_id(folder: str) -> str:
    try:
        root = ET.parse(os.path.join(folder, "CSXS", "manifest.xml")).getroot()
        return root.get("ExtensionBundleId") or ""
    except (OSError, ET.ParseError):
        return ""


class AdobeExtBackend:
    kind = "adobe-ext"
    os = ("windows",)

    def available(self, ctx) -> bool:
        return ctx.os == "windows"

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        m = re.search(r"https://\S+\.(?:zxp|ccx)\b", query)
        if m:
            u = m.group(0)
            host = urllib.parse.urlsplit(u).hostname or ""
            return [Candidate("adobe-ext", os.path.basename(urllib.parse.urlsplit(u).path), title=os.path.basename(u),
                              source=host, tier=TIER_B if host.endswith(("github.com", "githubusercontent.com", "adobe.com")) else TIER_C,
                              why_tier="" if host.endswith(("github.com", "githubusercontent.com", "adobe.com")) else "Adobe panel from an unknown website",
                              meta={"url": u, "format": u.rsplit(".", 1)[1].lower(), "unsigned": False})]
        q = ADOBE_WORDS.sub(" ", query)
        q = re.sub(r"\s+", " ", q).strip()
        if not q:
            return []
        try:
            data = ctx.http_json("https://api.github.com/search/repositories?per_page=%d&sort=stars&q=%s" % (
                limit, urllib.parse.quote(f"{q} premiere OR adobe OR cep OR zxp in:name,description,readme")))
        except Exception:  # noqa: BLE001
            return []
        out = []
        for r in (data or {}).get("items", [])[:limit]:
            try:
                rel = ctx.http_json(f"https://api.github.com/repos/{r['full_name']}/releases/latest")
            except Exception:  # noqa: BLE001
                continue
            asset = next((a for a in (rel or {}).get("assets", []) if str(a.get("name", "")).lower().endswith((".zxp", ".ccx"))), None)
            if not asset:
                continue
            stars = int(r.get("stargazers_count") or 0)
            out.append(Candidate("adobe-ext", r["full_name"], title=r.get("name") or r["full_name"], source="github.com",
                                 tier=TIER_B if stars >= 50 else TIER_C,
                                 why_tier="" if stars >= 50 else f"Adobe panel from a GitHub repository with {stars} stars",
                                 meta={"url": asset["browser_download_url"], "format": asset["name"].rsplit(".", 1)[1].lower(),
                                       "stars": stars, "description": r.get("description") or ""}))
        return out

    def install(self, ctx, cand: Candidate) -> Outcome:
        url, fmt = cand.meta.get("url", ""), cand.meta.get("format", "zxp")
        stage = os.path.join(ctx.data_dir(), "downloads")
        os.makedirs(stage, exist_ok=True)
        pkg = os.path.join(stage, os.path.basename(urllib.parse.urlsplit(url).path) or f"panel.{fmt}")
        try:
            ctx.download(url, pkg, sha256=cand.meta.get("sha256", ""))
        except Exception as e:  # noqa: BLE001
            return Outcome(False, f"Downloading {cand.title} failed.", detail=str(e)[-300:])
        if fmt == "ccx":
            if not os.path.exists(UPIA) and not ctx.have("UnifiedPluginInstallerAgent"):
                return Outcome(False, "Adobe's plugin installer is missing. Install Creative Cloud first.")
            rc, out = ctx.run([UPIA, "/install", pkg], timeout=300)
            if rc != 0:
                return Outcome(False, f"Installing {cand.title} failed.", detail=verify.tail(out))
            undo = make_undo("adobe-ext", cand.name, ctx.os, [[UPIA, "/remove", cand.name]], title=cand.title,
                             note="UXP plugin")
            cand.meta["installed_dir"] = ""
            return Outcome(True, f"Installed {cand.title}. Restart the Adobe app to see it.", undo=undo)
        name = re.sub(r"[^\w.-]", "_", os.path.splitext(os.path.basename(pkg))[0])
        target = os.path.join(cep_dir(ctx), name)
        try:
            with zipfile.ZipFile(pkg) as z:
                base = os.path.realpath(target)
                for m in z.namelist():
                    if not os.path.realpath(os.path.join(target, m)).startswith(base + os.sep):
                        return Outcome(False, "The panel package has unsafe paths. Nothing was installed.")
                z.extractall(target)
        except (zipfile.BadZipFile, OSError) as e:
            return Outcome(False, f"The {cand.title} package is not a valid Adobe panel.", detail=str(e))
        cand.meta["installed_dir"] = target
        signed = os.path.isdir(os.path.join(target, "META-INF"))
        if not signed:  # unsigned panels only load with PlayerDebugMode, a per-user flag Nimbus sets and records
            for v in CEP_VERSIONS:
                ctx.run(["reg", "add", f"HKCU\\Software\\Adobe\\CSXS.{v}", "/v", "PlayerDebugMode", "/t", "REG_SZ", "/d", "1", "/f"], timeout=20)
        undo = make_undo("adobe-ext", cand.name, ctx.os,
                         [["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           f"Remove-Item -LiteralPath {ps(target)} -Recurse -Force"]],
                         title=cand.title, note=target)
        return Outcome(True, f"Installed {cand.title} for Adobe apps. Restart Premiere and find it under Window, Extensions.", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        d = cand.meta.get("installed_dir")
        if d == "":
            return True, "UXP plugin"
        return bool(d) and os.path.exists(os.path.join(d, "CSXS", "manifest.xml")), str(d)

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=120)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=verify.tail(out))
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = AdobeExtBackend()
