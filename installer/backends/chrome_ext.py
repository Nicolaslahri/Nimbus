"""Chrome Web Store extensions through the Nimbus browser bridge (agents/extension).

Nimbus opens the store page and presses "Add to Chrome". Chrome then shows its own "Add extension" bubble:
that native prompt is the only confirmation and Nimbus never clicks it. No enterprise policy, no side-loading."""
from __future__ import annotations

import json
import re
import time
import urllib.parse

from ..ledger import make_undo
from ..types import TIER_A, Candidate, Outcome, UndoRecord

STORE = "https://chromewebstore.google.com"
ID_RX = re.compile(r"\b([a-p]{32})\b")
DETAIL_RX = re.compile(r"/detail/(?:([\w%.-]+)/)?([a-p]{32})")
ADD_RX = re.compile(r"^\s*(?:add|install) (?:to|in|for)\b|^\s*add to chrome", re.I)
REMOVE_RX = re.compile(r"^\s*remove from\b", re.I)
# Popular ones answer instantly without opening the store. The id is the store id.
KNOWN = {
    "dark reader": ("eimadpbcbfnmbkopoojfekhnkhdbieeh", "Dark Reader"),
    "ublock origin": ("cjpalhdlnbpafiamejdnhcphjbkeiagm", "uBlock Origin"),
    "bitwarden": ("nngceckbapebfimnlniiiahkandclblb", "Bitwarden Password Manager"),
    "react developer tools": ("fmkadmapgofadopljbjfkapdkoienihi", "React Developer Tools"),
    "grammarly": ("kbfnbcaeplbcioakkpcpgfkobkghlhen", "Grammarly"),
    "adblock": ("gighmmpiobklfepjocnamgkkbiglidom", "AdBlock"),
    "json formatter": ("bcjindcccaagfpapjjmafapmmgkkhgoa", "JSON Formatter"),
    "vimium": ("dbepggeogbaibhgnhhndojpepiihcmeb", "Vimium"),
}


def _elements(state) -> list[dict]:
    els = (state or {}).get("elements") if isinstance(state, dict) else None
    return [e for e in (els or []) if isinstance(e, dict)]


def _label(e: dict) -> str:
    return str(e.get("text") or e.get("label") or e.get("name") or "")


def _button(state, rx) -> dict | None:
    return next((e for e in _elements(state) if rx.search(_label(e))), None)


class ChromeExtBackend:
    kind = "chrome-ext"
    no_retry = True  # a missed click in Chrome's bubble is not a reason to install a different extension
    os = ("linux", "windows")

    def available(self, ctx) -> bool:
        b = ctx.bridge()
        return b is not None and bool(getattr(b, "up", True))

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = re.sub(r"\b(?:chrome|brave|edge|browser|extension|add-?on|plug-?in)s?\b", " ", query, flags=re.I)
        q = re.sub(r"\s+", " ", q).strip()
        m = DETAIL_RX.search(query) or ID_RX.search(query)
        if m:
            eid = m.group(m.lastindex) if m.re is DETAIL_RX else m.group(1)
            slug = (m.group(1) if m.re is DETAIL_RX and m.group(1) else "x")
            return [self._cand(eid, slug, slug.replace("-", " ").title() if slug != "x" else eid)]
        out = []
        ql = q.lower()
        for k, (eid, title) in KNOWN.items():
            if ql and (ql == k or ql in k or k in ql):
                out.append(self._cand(eid, k.replace(" ", "-"), title))
        if out or not ql:
            return out[:limit]
        b = ctx.bridge()
        if b is None:
            return []
        try:
            b.call("navigate", url=f"{STORE}/search/{urllib.parse.quote(q)}", newTab=True, focus=False, timeout=20)
            time.sleep(2)
            blob = json.dumps(b.call("state", timeout=8, max=200) or {})
        except Exception:  # noqa: BLE001
            return []
        seen = set()
        for m2 in DETAIL_RX.finditer(blob.replace("\\/", "/")):
            slug, eid = m2.group(1) or "x", m2.group(2)
            if eid not in seen:
                seen.add(eid)
                out.append(self._cand(eid, slug, slug.replace("-", " ").title() if slug != "x" else eid))
        return out[:limit]

    @staticmethod
    def _cand(eid: str, slug: str, title: str) -> Candidate:
        return Candidate("chrome-ext", eid, title=title, source="chrome-web-store", tier=TIER_A,
                         meta={"slug": slug, "url": f"{STORE}/detail/{slug}/{eid}", "description": title})

    def _state(self, b):
        return b.call("state", timeout=8, max=200) or {}

    def install(self, ctx, cand: Candidate) -> Outcome:
        b = ctx.bridge()
        if b is None:
            return Outcome(False, "The Nimbus browser extension is not connected, so I cannot add extensions.")
        url = cand.meta.get("url") or f"{STORE}/detail/x/{cand.name}"
        try:
            b.call("navigate", url=url, newTab=True, focus=True, timeout=20)
            time.sleep(1.5)
            st = self._state(b)
            if _button(st, REMOVE_RX):
                return Outcome(True, f"{cand.title} is already in your browser.")  # not ours: nothing to undo
            btn = None
            for _ in range(6):
                btn = _button(st, ADD_RX)
                if btn:
                    break
                time.sleep(1)
                st = self._state(b)
            if not btn:
                return Outcome(False, f"I could not find the Add button for {cand.title}. It may not be available for your browser.")
            ctx.progress(f"Adding {cand.title}. Approve Chrome's prompt.")
            b.call("click", n=btn.get("n"))
        except Exception as e:  # noqa: BLE001
            return Outcome(False, f"Adding {cand.title} failed.", detail=str(e)[-300:])
        return Outcome(True, f"Asked Chrome to add {cand.title}. Click Add extension in Chrome's prompt.",
                       undo=make_undo("chrome-ext", cand.name, ctx.os, [], note=url, title=cand.title))

    def verify(self, ctx, cand: Candidate, wait: float = 45) -> tuple[bool, str]:
        """Chrome's own bubble needs a click: wait for the store page to flip to "Remove from Chrome"."""
        b = ctx.bridge()
        if b is None:
            return False, "no browser bridge"
        end = time.time() + wait
        while True:
            try:
                st = self._state(b)
                if _button(st, REMOVE_RX):
                    return True, ""
            except Exception as e:  # noqa: BLE001
                return False, str(e)
            if time.time() >= end:
                return False, "Chrome never showed the extension as added. The Add extension prompt may have been dismissed."
            time.sleep(1.5)

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        b = ctx.bridge()
        if b is None:
            return Outcome(False, "The Nimbus browser extension is not connected.")
        try:
            b.call("navigate", url=undo.note or f"{STORE}/detail/x/{undo.name}", newTab=True, focus=True, timeout=20)
            time.sleep(1.5)
            btn = _button(self._state(b), REMOVE_RX)
            if not btn:
                return Outcome(True, "That extension was not in the browser.")
            b.call("click", n=btn.get("n"))
        except Exception as e:  # noqa: BLE001
            return Outcome(False, "Removing the extension failed.", detail=str(e)[-300:])
        return Outcome(True, "Asked Chrome to remove it. Confirm in Chrome's prompt.")


BACKEND = ChromeExtBackend()
