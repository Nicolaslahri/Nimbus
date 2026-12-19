"""Rank candidates and choose one. Deterministic first; the model only breaks a close call."""
from __future__ import annotations

import math
import re

from . import intent as intent_mod
from .types import TIER_A, TIER_B, Candidate

# Lower is preferred. Native beats flatpak beats appimage; winget beats scoop beats choco; official beats AUR.
SOURCE_RANK = {
    "pacman": 0, "winget": 0, "store": 1, "flatpak": 2, "aur": 3, "appimage": 4, "cargo": 5,
    "scoop": 1, "choco": 2, "msi": 4, "pipx": 3, "pip": 1, "npm": 1,
    "chrome-ext": 0, "vscode-ext": 0, "font": 0, "adobe-ext": 0, "github-repo": 2,
}
TIER_WEIGHT = {TIER_A: 30.0, TIER_B: 15.0}


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def tokens(s: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) > 2}


def relevance(c: Candidate, queries: list[str]) -> float:
    best = 0.0
    names = {norm(c.name), norm(c.title), norm(c.name.split("/")[-1])}
    desc = str(c.meta.get("description", "")) + " " + c.title
    for q in queries:
        nq = norm(q)
        if not nq:
            continue
        r = 0.0
        if nq in names:
            r = 50.0
        elif any(n.startswith(nq) for n in names if n):
            r = 28.0
        elif any(nq in n for n in names if n):
            r = 18.0
        else:
            qt = tokens(q)
            if qt:
                hit = len(qt & (tokens(c.name) | tokens(desc)))
                r = 8.0 * hit / len(qt) * min(len(qt), 3)
        best = max(best, r)
    return best


def popularity(c: Candidate) -> float:
    m = c.meta
    n = float(m.get("votes") or m.get("downloads") or m.get("stars") or m.get("installs") or 0)
    return min(8.0, math.log10(n + 1) * 1.6)


def score(c: Candidate, queries: list[str]) -> float:
    s = relevance(c, queries) + TIER_WEIGHT.get(c.tier, 0.0) + popularity(c) - 2.0 * SOURCE_RANK.get(c.kind, 6)
    c.score = round(s, 3)
    return c.score


def rank(cands: list[Candidate], queries: list[str], hint: str = "") -> list[Candidate]:
    """Best first. Candidates with no relevance at all are dropped unless nothing else is left."""
    for c in cands:
        score(c, queries)
    keep = [c for c in cands if relevance(c, queries) > 0] or list(cands)
    return sorted(keep, key=lambda c: (-c.score, SOURCE_RANK.get(c.kind, 6), c.name))


CHOOSE = """The user wants: {goal!r}. Pick the best match from these candidates. Prefer the official, well-known one.
{lines}
Reply with ONE JSON object: {{"pick": <number>}}. No other text."""


def pick(cands: list[Candidate], queries: list[str], goal: str = "", ask=None, hint: str = "") -> tuple[Candidate | None, list[Candidate]]:
    """(chosen, alternatives). The model only decides when the top two are within 6 points and it has a say."""
    ranked = rank(cands, queries, hint)[:8]
    if not ranked:
        return None, []
    top = ranked[0]
    if ask is not None and len(ranked) > 1 and ranked[0].score - ranked[1].score < 6 and ranked[0].name != ranked[1].name:
        lines = "\n".join(f"{i}. {c.title or c.name} ({c.kind}, {c.source}, tier {c.tier}) {str(c.meta.get('description', ''))[:80]}"
                          for i, c in enumerate(ranked))
        try:
            data = intent_mod.unwrap(ask(CHOOSE.format(goal=goal or ", ".join(queries), lines=lines)))
            i = int((data or {}).get("pick"))
            if 0 <= i < len(ranked) and ranked[i].tier <= top.tier:  # the model may not move us to a worse tier
                top = ranked[i]
        except Exception:  # noqa: BLE001
            pass
    return top, [c for c in ranked if c is not top][:4]
