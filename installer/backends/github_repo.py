"""A GitHub repository, running. If the repo_setup pipeline is wired in (agents/repo-setup) it does the work and
owns its own plan card; otherwise a small clone-and-detect path in a folder Nimbus owns."""
from __future__ import annotations

import os
import re
import urllib.parse

from .. import pyenv, verify
from ..elevate_win import ps_quote
from ..ledger import make_undo
from ..types import TIER_B, TIER_C, Candidate, Outcome, UndoRecord

REPO_RX = re.compile(r"(?:github\.com/)?\b([\w.-]+/[\w.-]+?)(?:\.git)?\b(?:$|[\s/#?])")


def repos_dir(ctx) -> str:
    return os.path.join(ctx.data_dir(), "repos")


class GithubRepoBackend:
    kind = "github-repo"
    os = ("linux", "windows")
    no_retry = True

    def available(self, ctx) -> bool:
        return ctx.have("git") or bool((getattr(ctx, "extras", None) or {}).get("repo_setup"))

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = query.strip()
        m = REPO_RX.search(q + " ") if ("/" in q and " " not in q.strip()) else None
        if m:
            full = m.group(1)
            try:
                r = ctx.http_json(f"https://api.github.com/repos/{full}")
            except Exception:  # noqa: BLE001
                r = None
            if r and r.get("full_name"):
                return [self._cand(r, exact=True)]
            return []
        try:
            data = ctx.http_json("https://api.github.com/search/repositories?per_page=%d&sort=stars&q=%s" % (
                limit, urllib.parse.quote(q)))
        except Exception:  # noqa: BLE001
            return []
        return [self._cand(r) for r in (data or {}).get("items", [])[:limit]]

    @staticmethod
    def _cand(r: dict, exact: bool = False) -> Candidate:
        stars = int(r.get("stargazers_count") or 0)
        tier = TIER_B if exact or stars >= 100 else TIER_C
        return Candidate("github-repo", r["full_name"], title=r.get("name") or r["full_name"], source="github.com",
                         tier=tier, why_tier="" if tier == TIER_B else f"GitHub repository with only {stars} stars",
                         meta={"stars": stars, "exact": exact, "clone_url": r.get("clone_url") or f"https://github.com/{r['full_name']}.git",
                               "description": r.get("description") or "", "archived": bool(r.get("archived"))})

    def install(self, ctx, cand: Candidate) -> Outcome:
        rs = (getattr(ctx, "extras", None) or {}).get("repo_setup")
        if rs is not None:
            try:
                msg = rs.act({"what": "setup", "text": f"set up github.com/{cand.name}"})
            except Exception as e:  # noqa: BLE001
                return Outcome(False, f"Setting up {cand.name} failed.", detail=str(e)[-300:])
            cand.meta["via_repo_setup"] = True
            return Outcome(True, str(msg or f"Setting up {cand.name}."), undo=make_undo(
                "github-repo", cand.name, ctx.os, [], note="uninstall through repo setup", title=cand.title))
        dest = os.path.join(repos_dir(ctx), *cand.name.split("/"))
        cand.meta["dest"] = dest
        if not os.path.isdir(os.path.join(dest, ".git")):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            rc, out = ctx.run(["git", "clone", "--depth", "1", cand.meta["clone_url"], dest], timeout=600)
            if rc != 0:
                return Outcome(False, f"Downloading {cand.name} failed.", detail=verify.tail(out))
        steps, note = self.setup_steps(ctx, dest)
        for argv in steps:
            ctx.progress(" ".join(argv[:4]))
            rc, out = ctx.run(argv, timeout=1200, cwd=dest)
            if rc != 0:
                return Outcome(False, f"Downloaded {cand.name}, but setting it up failed.", detail=verify.tail(out))
        undo = make_undo("github-repo", cand.name, ctx.os, [self.remove_argv(ctx, dest)], note=dest, title=cand.title)
        return Outcome(True, f"Downloaded {cand.name} to {dest}. {note}".strip(), undo=undo)

    @staticmethod
    def remove_argv(ctx, dest: str) -> list[str]:
        if ctx.os == "windows":
            return ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Remove-Item -LiteralPath " + ps_quote(dest) + " -Recurse -Force"]
        return ["rm", "-rf", dest]

    @staticmethod
    def setup_steps(ctx, dest: str) -> tuple[list[list[str]], str]:
        has = lambda f: os.path.exists(os.path.join(dest, f))  # noqa: E731
        if has("package.json") and ctx.have("npm"):
            return [["npm", "install", "--ignore-scripts"]], "Dependencies installed (install scripts skipped)."
        if has("pyproject.toml") or has("requirements.txt") or has("setup.py"):
            py = pyenv.system_python(ctx)
            if py:
                venv = os.path.join(dest, ".venv")
                vpy = os.path.join(venv, "Scripts" if ctx.os == "windows" else "bin", "python" + (".exe" if ctx.os == "windows" else ""))
                steps = [[py, "-m", "venv", venv]]
                steps.append([vpy, "-m", "pip", "install", "-r", "requirements.txt"] if has("requirements.txt")
                             else [vpy, "-m", "pip", "install", "-e", "."])
                return steps, f"Python environment in {venv}."
        if has("Cargo.toml") and ctx.have("cargo"):
            return [["cargo", "build", "--release"]], "Built with cargo."
        return [], "I downloaded it but could not tell how to run it. Open its README for the next step."

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        if cand.meta.get("via_repo_setup"):
            return True, ""
        d = cand.meta.get("dest") or os.path.join(repos_dir(ctx), *cand.name.split("/"))
        return os.path.isdir(os.path.join(d, ".git")), d

    @staticmethod
    def _removes_only_under(ctx, argv: list[str], root: str) -> bool:
        """True only for the exact remove command remove_argv() builds, aimed inside `root` (a tampered ledger must not
        be able to delete anything else)."""
        if ctx.os == "windows":
            if len(argv) != 5 or argv[:4] != ["powershell", "-NoProfile", "-NonInteractive", "-Command"]:
                return False
            m = re.fullmatch(r"Remove-Item -LiteralPath '((?:[^'\u2018\u2019\u201a\u201b]|'')*)' -Recurse -Force", argv[4])
            return bool(m) and os.path.realpath(m.group(1).replace("''", "'")).lower().startswith(root.lower() + os.sep)
        return len(argv) == 3 and argv[:2] == ["rm", "-rf"] and os.path.realpath(argv[2]).startswith(root + os.sep)

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        if not undo.remove_argv:
            return Outcome(False, f"Remove {undo.name} with “uninstall {undo.name.split('/')[-1]}” through repo setup.")
        root = os.path.realpath(repos_dir(ctx))
        for argv in undo.remove_argv:
            if not self._removes_only_under(ctx, argv, root):  # what runs is checked, not the note beside it
                return Outcome(False, f"I will only remove repositories Nimbus cloned under {root}.")
            
            rc, out = ctx.run(argv, timeout=300)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=verify.tail(out))
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = GithubRepoBackend()
