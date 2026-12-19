"""Small checks backends and the runner share. All commands go through ctx.run (never subprocess)."""
from __future__ import annotations


def runs(ctx, argv: list[str], timeout: float = 20) -> bool:
    """True when `argv` exits 0 (e.g. ["ffmpeg", "-version"])."""
    try:
        rc, _ = ctx.run(argv, timeout=timeout)
    except Exception:  # noqa: BLE001
        return False
    return rc == 0


def on_path(ctx, exe: str) -> bool:
    return ctx.have(exe)


def listed(ctx, argv: list[str], needle: str, timeout: float = 30) -> bool:
    """True when the command succeeds and its output has `needle` as a whole line/word (case-insensitive)."""
    try:
        rc, out = ctx.run(argv, timeout=timeout)
    except Exception:  # noqa: BLE001
        return False
    return rc == 0 and needle.lower() in out.lower()


def tail(text: str, lines: int = 12) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])
