"""Version requirements: read a spec (PEP 440, poetry caret, npm ranges, .nvmrc style), decide which runtime to use.

Pure functions, no network. A spec is a list of OR-alternatives, each a list of (op, version tuple) that must all hold."""
from __future__ import annotations

import re

PYTHON_PREFERENCE = [(3, 12), (3, 13), (3, 11), (3, 10), (3, 14), (3, 9), (3, 8), (3, 7)]
NODE_PREFERENCE = [22, 24, 20, 18, 16, 14, 12]
JAVA_LTS = [8, 11, 17, 21, 25]
NODE_CODENAMES = {"argon": 4, "boron": 6, "carbon": 8, "dubnium": 10, "erbium": 12, "fermium": 14, "gallium": 16,
                  "hydrogen": 18, "iron": 20, "jod": 22, "krypton": 24}
_BIG = 10 ** 6
_TOKEN = re.compile(r"(>=|<=|==|!=|~=|===|\^|~|>|<|=)?\s*v?(\d+(?:\.(?:\d+|[xX*]))*(?:\.[xX*])?)")


def vtuple(text: str) -> tuple:
    out = []
    for p in re.split(r"[.]", str(text).strip().lstrip("vV")):
        m = re.match(r"\d+", p)
        if not m:
            break
        out.append(int(m.group()))
    return tuple(out)


def _pad(t: tuple, n: int, fill: int = 0) -> tuple:
    return tuple(t) + (fill,) * (n - len(t))


def _cmp(a: tuple, b: tuple) -> int:
    n = max(len(a), len(b), 3)
    a, b = _pad(a, n), _pad(b, n)
    return (a > b) - (a < b)


def _bump(t: tuple, idx: int) -> tuple:
    t = _pad(t, idx + 1)
    return t[:idx] + (t[idx] + 1,)


def _expand(op: str, raw: str) -> list:
    """One comparator -> list of (op, tuple) constraints."""
    wild = bool(re.search(r"[xX*]", raw))
    parts = [p for p in raw.split(".") if not re.fullmatch(r"[xX*]", p)]
    t = tuple(int(p) for p in parts)
    if not t:
        return []
    if op in ("^",):
        up = _bump(t[:1], 0) if t[0] > 0 or len(t) == 1 else _bump(t[:2], 1)
        return [(">=", t), ("<", up)]
    if op in ("~",):
        up = _bump(t[:1], 0) if len(t) == 1 else _bump(t[:2], 1)
        return [(">=", t), ("<", up)]
    if op == "~=":
        up = _bump(t[:-1], len(t) - 2) if len(t) > 1 else _bump(t, 0)
        return [(">=", t), ("<", up)]
    if op in ("", "=", "==") and (wild or len(t) <= 2 and op == ""):
        return [(">=", t), ("<", _bump(t, len(t) - 1))]
    if op in ("==", "=", "===", ""):
        return [("==", t)]
    if wild and op in (">=", ">", "<=", "<"):
        return [(op, t)]
    return [(op, t)]


def parse_spec(text: str) -> list:
    """'>=3.9,<3.13' / '^18 || >=20' / '3.11' / '~=3.10' -> [[(op, tuple)...], ...]. [] = no constraint."""
    text = (text or "").strip()
    if not text or re.fullmatch(r"(?i)(node|latest|stable|current|\*|x|system)", text):
        return []
    if text.lower().startswith("lts"):
        return []
    alts = []
    for chunk in re.split(r"\|\|", text):
        cons = []
        for m in _TOKEN.finditer(chunk):
            cons += _expand(m.group(1) or "", m.group(2))
        if cons:
            alts.append(cons)
    return alts


def satisfies(spec: list, version) -> bool:
    """version: tuple or string. Missing parts of the version count as the highest patch (a 'minor line')."""
    v = vtuple(version) if isinstance(version, str) else tuple(version)
    if not spec:
        return True
    vv = _pad(v, 3, _BIG)
    for alt in spec:
        ok = True
        for op, t in alt:
            c = _cmp(vv, t)
            if op == ">=" and c < 0 or op == ">" and c <= 0 or op == "<" and c >= 0 or op == "!=" and c == 0:
                ok = False
            elif op == "<=" and _cmp(vv, _pad(t, 3, _BIG)) > 0:
                ok = False
            elif op == "==" and _cmp(vv[:len(t)], t) != 0:
                ok = False
            if not ok:
                break
        if ok:
            return True
    return False


def line_satisfies(spec: list, line: tuple) -> bool:
    """Does any release inside this major (or major.minor) line satisfy the spec? Probes the line's ends and the
    spec's own bounds, which is enough for ranges like ~16.13 or <=20.5."""
    if not spec:
        return True
    probes = {_pad(line, 3, 0), _pad(line, 3, _BIG)}
    for alt in spec:
        for _op, t in alt:
            if tuple(t[:len(line)]) == tuple(line):
                full = _pad(t, 3)
                probes.update({full, _pad(t, 3, _BIG), full[:2] + (full[2] + 1,), full[:2] + (max(0, full[2] - 1),),
                               full[:1] + (full[1] + 1, 0), full[:1] + (max(0, full[1] - 1), _BIG)})
    return any(satisfies(spec, p) for p in probes if tuple(p[:len(line)]) == tuple(line))


def _series(text: str, keep: int) -> str:
    """A bare pin like 'v20.11.0' or '3.11.4' means the whole 20.x / 3.11 line; operators are left alone."""
    t = (text or "").strip()
    if re.fullmatch(r"[vV]?\d+(\.\d+){0,3}", t):
        return ".".join(t.lstrip("vV").split(".")[:keep])
    return t


def pick_python(spec_text: str, prefer_stable: bool = True):
    """-> '3.12' style request, or None when nothing constrains it. Raises ValueError when no supported version fits."""
    spec = parse_spec(_series(spec_text, 2))
    if not spec:
        return None
    for c in PYTHON_PREFERENCE:
        if line_satisfies(spec, c):
            return f"{c[0]}.{c[1]}"
    raise ValueError(f"no Python version fits {spec_text!r}")


def pick_node(spec_text: str):
    """-> major as str ('22'), 'lts' for lts/* style, or None when unconstrained. Raises ValueError when impossible."""
    t = (spec_text or "").strip()
    low = t.lower().removeprefix("lts/")
    if t.lower().startswith("lts"):
        return str(NODE_CODENAMES[low]) if low in NODE_CODENAMES else "lts"
    spec = parse_spec(_series(t, 1))
    if not spec:
        return None
    for m in NODE_PREFERENCE:
        if line_satisfies(spec, (m,)):
            return str(m)
    raise ValueError(f"no Node version fits {spec_text!r}")


def lts_java(n: int) -> int:
    for v in JAVA_LTS:
        if v >= n:
            return v
    return JAVA_LTS[-1]


def host_ok(spec_text: str, host_version: str, keep: int = 1) -> bool:
    """Does the version already on this PC satisfy the requirement? Unknown host version -> False.
    keep: how much of a bare pin counts (1 = major for Node, 2 = minor for Python)."""
    if not host_version:
        return False
    spec = parse_spec(_series(spec_text, keep))
    return satisfies(spec, vtuple(host_version)) if spec else True
