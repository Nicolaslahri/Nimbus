"""scoop: user-level portable installs (no admin). Buckets main/extras and friends are tier B."""
from __future__ import annotations

import dataclasses
import re
import time

from installer import elevate_win as w
from installer.types import TIER_B, TIER_C, Candidate, Outcome, UndoRecord

OFFICIAL_BUCKETS = {"main", "extras", "versions", "nerd-fonts", "java", "games"}


def _scoop(*args: str) -> list[str]:
    return w.ps_call(["scoop", *args])


def parse_search(text: str) -> list[dict]:
    """Both scoop output shapes: the table (new) and the "'bucket' bucket:" list (old)."""
    rows = []
    for r in w.parse_table(text):
        if r.get("name"):
            rows.append({"name": r["name"], "version": r.get("version", ""),
                         "bucket": r.get("source", "") or "main", "bin": r.get("binary", "")})
    if rows:
        return rows
    bucket = "main"
    for line in w.clean_output(text).split("\n"):
        m = re.match(r"^'([^']+)' bucket:?\s*$", line.strip())
        if m:
            bucket = m.group(1)
            continue
        m = re.match(r"^\s+(\S+)\s+\(([^)]*)\)", line)
        if m:
            rows.append({"name": m.group(1), "version": m.group(2), "bucket": bucket, "bin": ""})
    return rows


class Scoop:
    kind = "scoop"
    os = ("windows",)

    def available(self, ctx) -> bool:
        return ctx.have("scoop")

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        rc, out = ctx.run(_scoop("search", query), timeout=90)
        cands = []
        for r in parse_search(out):
            official = r["bucket"] in OFFICIAL_BUCKETS
            cands.append(Candidate(
                kind=self.kind, name=r["name"], title=r["name"], source=f"scoop/{r['bucket']}",
                tier=TIER_B if official else TIER_C,
                why_tier=("official scoop bucket" if official else f"third-party scoop bucket '{r['bucket']}'"),
                score=w.match_score(query, r["name"]) - (0 if official else 0.2),
                meta={"version": r["version"], "bucket": r["bucket"]}))
        cands.sort(key=lambda c: -c.score)
        return cands[:limit]

    def _have_bucket(self, ctx, bucket: str) -> bool:
        rc, out = ctx.run(_scoop("bucket", "list"), timeout=30)
        return bucket.lower() in w.clean_output(out).lower().split()

    def install(self, ctx, cand: Candidate) -> Outcome:
        bucket = cand.meta.get("bucket", "main")
        ref = cand.name if bucket == "main" else f"{bucket}/{cand.name}"
        ctx.progress(f"Installing {cand.title or cand.name} with scoop", 0.1)
        if bucket != "main" and not self._have_bucket(ctx, bucket):
            if bucket not in OFFICIAL_BUCKETS:
                return Outcome(False, f"The scoop bucket '{bucket}' is not added on this PC",
                               detail="Only official buckets are added automatically.")
            rc, out = ctx.run(_scoop("bucket", "add", bucket), timeout=300)
            if rc != 0:
                return Outcome(False, f"Could not add the scoop {bucket} bucket", detail=w.tail(out))
        rc, out = ctx.run(_scoop("install", ref), timeout=1800)
        text = w.clean_output(out)
        failed = re.search(r"(?im)^\s*(error|couldn't find manifest|'[^']+' isn't installed correctly)", text)
        if rc != 0 or (failed and "was installed successfully" not in text):
            return Outcome(False, f"Could not install {cand.title or cand.name}", detail=w.tail(out))
        undo = None
        if "already installed" not in text.lower():
            undo = dataclasses.asdict(UndoRecord(
                kind=self.kind, name=cand.name, os="windows",
                remove_argv=[_scoop("uninstall", cand.name)], elevate=False,
                installed_at=time.time(), note=cand.title or cand.name))
        return Outcome(True, f"Installed {cand.title or cand.name} via scoop", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        rc, out = ctx.run(_scoop("list"), timeout=60)
        names = {r.get("name", "").lower() for r in w.parse_table(out)}
        if cand.name.lower() in names or re.search(rf"(?im)^\s*{re.escape(cand.name)}\s", w.clean_output(out)):
            return True, "listed by scoop"
        return False, "scoop does not list it"

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        title = undo.note or undo.name
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=600)
            if rc != 0:
                return Outcome(False, f"Could not remove {title}", detail=w.tail(out))
        return Outcome(True, f"Removed {title}")


BACKEND = Scoop()
