"""The nimbus-owned Python venv (pip backend) and PyPI lookups (pip and pipx backends)."""
from __future__ import annotations

import os
import re
import sys

from .types import TIER_A, TIER_B, TIER_C


def venv_dir(ctx) -> str:
    return os.path.join(ctx.data_dir(), "venv")


def venv_python(ctx) -> str:
    if ctx.os == "windows":
        return os.path.join(venv_dir(ctx), "Scripts", "python.exe")
    return os.path.join(venv_dir(ctx), "bin", "python")


def venv_bin(ctx) -> str:
    return os.path.join(venv_dir(ctx), "Scripts" if ctx.os == "windows" else "bin")


def system_python(ctx) -> str:
    for exe in (("python", "py") if ctx.os == "windows" else ("python3", "python")):
        if ctx.have(exe):
            return exe
    return ""


def ensure_venv(ctx) -> tuple[bool, str]:
    py = venv_python(ctx)
    if os.path.exists(py):
        return True, py
    sp = system_python(ctx)
    if not sp:
        return False, "Python is not installed"
    ctx.progress("Creating Nimbus's Python environment…")
    rc, out = ctx.run([sp, "-m", "venv", venv_dir(ctx)], timeout=180)
    return (rc == 0), (py if rc == 0 else out)


def candidates_names(query: str) -> list[str]:
    """Package names worth trying for a query: the words themselves, joined and dashed."""
    q = re.sub(r"[^A-Za-z0-9._ -]+", " ", query).strip().lower()
    words = [w for w in re.split(r"[\s_]+", q) if w]
    out = []
    if len(words) == 1:
        out.append(words[0])
    if len(words) > 1:
        out += ["-".join(words), "".join(words)]
        if len(words) <= 3:
            out += words
    seen, res = set(), []
    for n in out:
        if n not in seen and re.fullmatch(r"[a-z0-9][a-z0-9._-]*", n):
            seen.add(n)
            res.append(n)
    return res[:5]


def pypi_info(ctx, name: str) -> dict | None:
    try:
        data = ctx.http_json(f"https://pypi.org/pypi/{name}/json")
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) and data.get("info") else None


def tier_for(info: dict) -> tuple[str, str]:
    """Exact-name PyPI packages with a real release history are tier A; very young ones are C (typosquats)."""
    releases = len(info.get("releases") or {}) or 1
    if releases >= 5:
        return TIER_A, ""
    if releases >= 2:
        return TIER_B, ""
    return TIER_C, "brand-new PyPI package with a single release"


def console_app(info: dict) -> bool:
    cl = " ".join((info.get("info") or {}).get("classifiers") or [])
    return "Environment :: Console" in cl or "Topic :: Utilities" in cl


def current_python_is_windows() -> bool:
    return sys.platform.startswith("win")
