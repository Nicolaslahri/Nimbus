"""AppImages from vendor GitHub releases, kept in the nimbus apps dir with a desktop entry.

Only builds a published checksum vouches for are tier B; anything unverifiable is tier C so the user
gets the single confirm card. Nothing here needs root.
"""
from __future__ import annotations

import os
import platform
import re
import time
import urllib.parse

from ..elevate_linux import tail
from ..types import TIER_B, TIER_C, Candidate, Ctx, Outcome, UndoRecord

FEED = "https://appimage.github.io/feed.json"
REPO_OK = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ARCH_TOKENS = {
    "x86_64": ("x86_64", "amd64", "x64", "linux64"),
    "aarch64": ("aarch64", "arm64"),
}
_OTHER_ARCH = ("aarch64", "arm64", "armv7", "armhf", "i386", "i686", "ia32")


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "app"


def _one_line(s: str) -> str:
    """A .desktop value is one line: a newline in a feed's app name must not add keys (a second Exec=) to the entry."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", s).strip() or "App"


def apps_dir(ctx: Ctx) -> str:
    return os.path.join(ctx.data_dir(), "apps")


def applications_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "applications")


def pick_asset(assets: list[dict], machine: str | None = None) -> dict | None:
    """The AppImage asset for this CPU, ignoring zsync and checksum sidecars."""
    machine = machine or platform.machine() or "x86_64"
    want = _ARCH_TOKENS.get(machine, (machine,))
    imgs = [a for a in assets if isinstance(a, dict) and re.search(r"\.appimage$", a.get("name", ""), re.I)]
    tagged = [a for a in imgs if any(t in a["name"].lower() for t in want)]
    if tagged:
        return tagged[0]
    untagged = [a for a in imgs if not any(t in a["name"].lower() for t in _OTHER_ARCH)]
    return untagged[0] if untagged else None


def asset_sha256(asset: dict, assets: list[dict], ctx: Ctx) -> str:
    """GitHub's own asset digest, or a <name>.sha256 sidecar. Empty when nothing vouches for the file."""
    d = str(asset.get("digest") or "")
    if d.startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", d[7:]):
        return d[7:]
    for a in assets:
        if a.get("name", "").lower() in (asset["name"].lower() + ".sha256", asset["name"].lower() + ".sha256sum"):
            tmp = os.path.join(apps_dir(ctx), ".sum-" + _slug(a["name"]))
            try:
                os.makedirs(os.path.dirname(tmp), exist_ok=True)
                ctx.download(a["browser_download_url"], tmp)
                with open(tmp, encoding="utf-8", errors="replace") as f:
                    m = re.search(r"\b[0-9a-fA-F]{64}\b", f.read(4096))
                return m.group(0).lower() if m else ""
            except Exception:
                return ""
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    return ""


class AppImageBackend:
    kind = "appimage"
    os = ("linux",)

    def available(self, ctx: Ctx) -> bool:
        return True  # needs only network and a writable data dir; FUSE problems surface at verify

    def _release(self, ctx: Ctx, repo: str):
        try:
            rel = ctx.http_json(f"https://api.github.com/repos/{repo}/releases/latest", timeout=15)
        except Exception:
            return None, None, ""
        if not isinstance(rel, dict):
            return None, None, ""
        assets = rel.get("assets") or []
        a = pick_asset(assets)
        return rel, a, (asset_sha256(a, assets, ctx) if a else "")

    def search(self, ctx: Ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = (query or "").strip().lower()
        if not q:
            return []
        try:
            feed = ctx.http_json(FEED, timeout=20)
        except Exception:
            return []
        items = feed.get("items") if isinstance(feed, dict) else feed
        toks = q.split()
        hits = []
        for it in items or []:
            name = str(it.get("name", ""))
            nl = name.lower()
            blob = nl + " " + str(it.get("description", "")).lower()
            if not all(t in blob for t in toks):
                continue
            repo = ""
            for l in it.get("links") or []:
                if str(l.get("type", "")).lower() == "github" and REPO_OK.match(str(l.get("url", ""))):
                    repo = l["url"]
                    break
            if not repo:
                continue
            s = 100.0 if nl == q else 55.0 if nl.startswith(q) else 30.0 if q in nl else 10.0
            hits.append((s, name, repo, it))
        hits.sort(key=lambda h: -h[0])
        cands = []
        for s, name, repo, it in hits[:limit]:
            _, asset, sha = self._release(ctx, repo)
            if not asset:
                continue
            tier, why = (TIER_B, f"vendor release on github.com/{repo} with a published checksum") if sha else \
                        (TIER_C, f"AppImage from github.com/{repo} with no published checksum to verify")
            cands.append(Candidate(kind="appimage", name=repo, title=name, source=f"github.com/{repo}", tier=tier,
                                   why_tier=why, score=s - (0 if sha else 5),
                                   meta={"url": asset["browser_download_url"], "sha256": sha, "asset": asset["name"],
                                         "size": asset.get("size", 0), "desc": it.get("description", "")}))
        return cands

    def _paths(self, ctx: Ctx, cand: Candidate) -> tuple[str, str]:
        slug = _slug(cand.title or cand.name.split("/")[-1])
        return os.path.join(apps_dir(ctx), f"{slug}.AppImage"), os.path.join(applications_dir(), f"nimbus-{slug}.desktop")

    def install(self, ctx: Ctx, cand: Candidate) -> Outcome:
        title = cand.title or cand.name
        url = cand.meta.get("url", "")
        if not url.startswith("https://"):
            return Outcome(False, f"No download link for {title}.")
        dest, desktop = self._paths(ctx, cand)
        ctx.progress(f"Downloading {title}", 0.1)
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            os.makedirs(os.path.dirname(desktop), exist_ok=True)
            ctx.download(url, dest, sha256=cand.meta.get("sha256", ""))
        except Exception as e:
            return Outcome(False, f"Downloading {title} failed.", detail=str(e)[-400:])
        try:
            os.chmod(dest, 0o755)
            with open(desktop, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nType=Application\n"
                        f"Name={_one_line(title)}\nExec=\"{dest}\" %U\nIcon=application-x-executable\n"
                        "Terminal=false\nCategories=Utility;\nComment=Installed by Nimbus\n")
        except OSError as e:
            return Outcome(False, f"Could not set up {title}.", detail=str(e))
        undo = UndoRecord(kind="appimage", name=cand.name, os="linux",
                          remove_argv=[["rm", "-f", dest], ["rm", "-f", desktop]], elevate=False,
                          installed_at=time.time(), note=f"AppImage {cand.meta.get('asset', '')} from {cand.source}")
        return Outcome(True, f"Installed {title} as an AppImage.", undo=undo.__dict__)

    def verify(self, ctx: Ctx, cand: Candidate) -> tuple[bool, str]:
        dest, desktop = self._paths(ctx, cand)
        if not (os.path.isfile(dest) and os.access(dest, os.X_OK)):
            return False, f"{dest} is missing or not executable"
        with open(dest, "rb") as f:
            head = f.read(4)
        if head != b"\x7fELF":
            return False, "downloaded file is not a program (not an ELF binary)"
        if not os.path.isfile(desktop):
            return False, "menu entry was not created"
        return True, f"{os.path.basename(dest)} is ready and in the app menu"

    def uninstall(self, ctx: Ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=60)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=tail(out))
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = AppImageBackend()
