"""VS Code, Cursor and VSCodium extensions: `<editor> --install-extension`, searched on Open VSX."""
from __future__ import annotations

import re
import urllib.parse

from .. import verify
from ..ledger import make_undo
from ..types import TIER_A, TIER_B, TIER_C, Candidate, Outcome, UndoRecord

EDITORS = {"code": ("code", "code.cmd", "code-oss"), "cursor": ("cursor", "cursor.cmd"),
           "codium": ("codium", "vscodium", "codium.cmd")}
EDITOR_WORDS = re.compile(r"(?<![\w.-])(?:for|in|on|to)?\s*(?:vs\s?code|vscode|visual studio code|cursor|codium|vscodium)(?![\w.-])|(?<![\w.-])extensions?(?![\w.-])", re.I)
ID_RX = re.compile(r"^[\w-]+\.[\w.-]+$")


def editor_exe(ctx, want: str = "") -> tuple[str, str]:
    """(kind, exe) of the editor to use: the named one if present, else the first installed."""
    order = ([want] if want in EDITORS else []) + [k for k in EDITORS if k != want]
    for k in order:
        for exe in EDITORS[k]:
            if ctx.have(exe):
                return k, exe
    return "", ""


def wanted_editor(query: str) -> str:
    q = query.lower()
    return "cursor" if "cursor" in q else "codium" if "codium" in q else "code" if re.search(r"vs\s?code|vscode|visual studio", q) else ""


class VscodeExtBackend:
    kind = "vscode-ext"
    os = ("linux", "windows")

    def available(self, ctx) -> bool:
        return bool(editor_exe(ctx)[1])

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        want = wanted_editor(query)
        ek, exe = editor_exe(ctx, want)
        if not exe:
            return []
        text = EDITOR_WORDS.sub(" ", query).strip()
        if ID_RX.match(text):  # the user gave publisher.name
            return [Candidate("vscode-ext", text, title=text, source="marketplace", tier=TIER_B,
                              meta={"editor": exe, "exact": True, "downloads": 10**6})]
        try:
            data = ctx.http_json("https://open-vsx.org/api/-/search?size=%d&query=%s" % (limit, urllib.parse.quote(text)))
        except Exception:  # noqa: BLE001
            return []
        out = []
        for e in (data or {}).get("extensions", [])[:limit]:
            eid = f"{e.get('namespace')}.{e.get('name')}"
            dl = int(e.get("downloadCount") or 0)
            verified = bool(e.get("verified"))
            tier = TIER_A if verified or dl >= 100_000 else TIER_B if dl >= 1_000 else TIER_C
            out.append(Candidate("vscode-ext", eid, title=e.get("displayName") or eid, source="open-vsx", tier=tier,
                                 why_tier="" if tier != TIER_C else "extension with almost no downloads",
                                 meta={"editor": exe, "downloads": dl, "verified": verified,
                                       "description": e.get("description", ""), "rating": e.get("averageRating")}))
        return out

    def install(self, ctx, cand: Candidate) -> Outcome:
        ek, exe = editor_exe(ctx)
        exe = cand.meta.get("editor") or exe
        if not exe:
            return Outcome(False, "I could not find VS Code, Cursor or VSCodium here.")
        rc, out = ctx.run([exe, "--install-extension", cand.name, "--force"], timeout=300)
        if rc != 0 or "failed" in out.lower() and "successfully" not in out.lower():
            return Outcome(False, f"Installing {cand.title or cand.name} failed.", detail=verify.tail(out))
        undo = make_undo("vscode-ext", cand.name, ctx.os, [[exe, "--uninstall-extension", cand.name]],
                         note=exe, title=cand.title or cand.name)
        return Outcome(True, f"Added {cand.title or cand.name} to {exe}. Reload the window to use it.", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        exe = cand.meta.get("editor") or editor_exe(ctx)[1]
        rc, out = ctx.run([exe, "--list-extensions"], timeout=60)
        return rc == 0 and cand.name.lower() in out.lower().split(), out

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=120)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=verify.tail(out))
        return Outcome(True, f"Removed the {undo.name} extension.")


BACKEND = VscodeExtBackend()
