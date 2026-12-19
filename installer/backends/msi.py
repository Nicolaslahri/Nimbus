"""Direct installers (.msi, .exe, .msix) from a download URL.

Flow: download (sha256 checked when known), read the Authenticode signature, install silently
with UAC through elevate_win. An installer without a valid signature is only run when the
candidate is already tier C, which means the single confirm card was shown. The undo command is
found by diffing the registry uninstall keys before and after.
"""
from __future__ import annotations

import dataclasses
import os
import re
import time
from urllib.parse import unquote, urlparse

from installer import elevate_win as w
from installer.types import TIER_B, TIER_C, Candidate, Outcome, UndoRecord

_EXT = (".msi", ".exe", ".msix", ".msixbundle", ".appx", ".appxbundle")
_URL = re.compile(r"https?://\S+", re.I)
_SHA = re.compile(r"\b[0-9a-f]{64}\b", re.I)
# Silent switches by installer framework; an explicit meta["silent"] always wins.
_SILENT = {
    "inno": ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"],
    "nsis": ["/S"],
    "wix": ["/quiet", "/norestart"],
    "default": ["/S"],
}
_TRUSTED_HOSTS = ("github.com", "objects.githubusercontent.com", "download.microsoft.com")


def filename_from_url(url: str) -> str:
    base = os.path.basename(unquote(urlparse(url).path)) or "installer.exe"
    base = re.sub(r"[^\w.\-+]", "_", base)
    return base if base.lower().endswith(_EXT) else base + ".exe"


def detect_silent(filename: str, meta: dict) -> list[str]:
    if meta.get("silent"):
        return list(meta["silent"])
    return _SILENT.get(meta.get("framework", ""), _SILENT["default"])


def signature_script(path: str) -> str:
    return ("$s=Get-AuthenticodeSignature -LiteralPath " + w.ps_quote(path) + ";"
            "[pscustomobject]@{Status=[string]$s.Status;Subject=[string]$s.SignerCertificate.Subject}"
            "|ConvertTo-Json -Compress")


def parse_signature(text: str) -> tuple[bool, str]:
    data = w.parse_json_tail(text)
    if not isinstance(data, dict):
        return False, ""
    return data.get("Status") == "Valid", (data.get("Subject") or "")


def _cn(subject: str) -> str:
    m = re.search(r"CN=(\"[^\"]+\"|[^,]+)", subject or "")
    return m.group(1).strip('"') if m else subject


class Msi:
    kind = "msi"
    os = ("windows",)

    def available(self, ctx) -> bool:
        return ctx.have("powershell") or ctx.have("pwsh")

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        """There is no index to search: a direct link in the request (or its GitHub release
        asset) is the only thing this backend can offer. The resolver may also build
        Candidates itself with meta url/sha256."""
        m = _URL.search(query)
        if not m:
            return []
        url = m.group(0).rstrip(".,)")
        if not urlparse(url).path.lower().endswith(_EXT):
            return []
        sm = _SHA.search(query)
        sha = sm.group(0).lower() if sm else ""
        host = (urlparse(url).hostname or "").lower()
        https = url.lower().startswith("https://")
        known = https and (sha or any(host == h or host.endswith("." + h) for h in _TRUSTED_HOSTS))
        fname = filename_from_url(url)
        return [Candidate(
            kind=self.kind, name=fname, title=os.path.splitext(fname)[0], source=host,
            tier=TIER_B if known else TIER_C,
            why_tier=("direct download from a known host; signature checked before running"
                      if known else "installer from an unknown source; it is run with admin rights"),
            score=0.5, meta={"url": url, "sha256": sha or ""})]

    # --- helpers -----------------------------------------------------------------------

    def _signature(self, ctx, path: str) -> tuple[bool, str]:
        rc, out = ctx.run(w.powershell(signature_script(path)), timeout=60)
        return parse_signature(out)

    def _entries(self, ctx) -> list[dict]:
        rc, out = ctx.run(w.powershell(w.UNINSTALL_ENTRIES_PS), timeout=60)
        return w.parse_uninstall_entries(out)

    def _install_argv(self, path: str, meta: dict) -> list[str]:
        low = path.lower()
        if low.endswith(".msi"):
            return ["msiexec", "/i", path, "/qn", "/norestart"] + list(meta.get("msi_args", []))
        if low.endswith((".msix", ".msixbundle", ".appx", ".appxbundle")):
            return w.powershell("Add-AppxPackage -Path " + w.ps_quote(path))
        return [path] + detect_silent(os.path.basename(path), meta)

    # --- Backend -----------------------------------------------------------------------

    def install(self, ctx, cand: Candidate) -> Outcome:
        title = cand.title or cand.name
        url = cand.meta.get("url", "")
        if not url.lower().startswith("https://") and cand.tier != TIER_C:
            return Outcome(False, f"Refusing a non-HTTPS download for {title}", detail=url)
        dest = os.path.join(ctx.data_dir(), "downloads", filename_from_url(url))
        ctx.progress(f"Downloading {title}", 0.1)
        try:
            path = ctx.download(url, dest, sha256=cand.meta.get("sha256", ""))
        except Exception as e:  # checksum mismatch, network error
            return Outcome(False, f"Could not download {title}", detail=str(e))
        signed, subject = self._signature(ctx, path)
        cand.meta["signature"] = "valid" if signed else "none"
        cand.meta["signer"] = _cn(subject)
        if not signed and cand.tier != TIER_C:
            return Outcome(False, f"{title} has no valid publisher signature",
                           detail="unsigned installer; needs the one-time confirmation (tier C)")
        ctx.progress(f"Installing {title} (Windows will ask to allow it)", 0.5)
        before = {e.get("key"): e for e in self._entries(ctx)} if not path.lower().endswith(
            (".msix", ".msixbundle", ".appx", ".appxbundle")) else {}
        argv = self._install_argv(path, cand.meta)
        is_appx = argv[0] == "powershell"
        rc, out = ctx.run(argv, elevate=not is_appx, timeout=1800)
        if rc != 0 and rc not in w.MSI_REBOOT_CODES:
            return Outcome(False, f"Could not install {title}", detail=w.tail(out) or f"exit code {rc}")
        undo = self._undo_record(ctx, cand, before, is_appx)
        signer = f", signed by {cand.meta['signer']}" if signed and cand.meta.get("signer") else ""
        return Outcome(True, f"Installed {title}{signer}" + (" (restart needed)" if rc in w.MSI_REBOOT_CODES else ""),
                       undo=undo)

    def _undo_record(self, ctx, cand: Candidate, before: dict, is_appx: bool) -> dict | None:
        title = cand.title or cand.name
        if is_appx:
            pkg = cand.meta.get("package") or cand.title or cand.name
            return dataclasses.asdict(UndoRecord(
                kind=self.kind, name=cand.name, os="windows",
                remove_argv=[w.powershell("Get-AppxPackage -Name " + w.ps_quote(pkg) + " | Remove-AppxPackage")],
                elevate=False, installed_at=time.time(), note=title))
        new = [e for e in self._entries(ctx) if e.get("key") not in before]
        want = cand.meta.get("display_name") or title
        pick = next((e for e in new if w.name_matches(e["DisplayName"], want)), new[0] if len(new) == 1 else None)
        argv = w.uninstall_argv(pick, cand.meta.get("uninstall_silent")) if pick else None
        if not argv:
            return None
        cand.meta["display_name"] = pick["DisplayName"]
        return dataclasses.asdict(UndoRecord(
            kind=self.kind, name=pick["DisplayName"], os="windows", remove_argv=[argv], elevate=True,
            installed_at=time.time(), note=title))

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        want = cand.meta.get("display_name") or cand.title or cand.name
        if cand.name.lower().endswith((".msix", ".msixbundle", ".appx", ".appxbundle")):
            pkg = cand.meta.get("package") or cand.title or cand.name
            rc, out = ctx.run(w.powershell("Get-AppxPackage -Name " + w.ps_quote(pkg) + " | Select -Expand Name"), timeout=60)
            return (pkg.lower() in out.lower(), "found as an app package" if pkg.lower() in out.lower()
                    else "no app package with that name")
        for e in self._entries(ctx):
            if w.name_matches(e["DisplayName"], want):
                return True, f"found in installed programs as {e['DisplayName']}"
        return False, f"{want} is not in the installed programs list"

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        title = undo.note or undo.name
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, elevate=undo.elevate, timeout=900)
            if rc != 0 and rc not in w.MSI_REBOOT_CODES:
                return Outcome(False, f"Could not remove {title}", detail=w.tail(out) or f"exit code {rc}")
        return Outcome(True, f"Removed {title}")


BACKEND = Msi()
