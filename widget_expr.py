"""The tiny, safe expression and template language of Nimbus widgets.

Widget specs bind to live data with templates such as ``{{ np.title | default:"Nothing playing" }}`` and show or
hide parts with expressions such as ``np.playing && sys.cpu < 90``. Nothing here calls ``eval``: an expression is
tokenised and parsed into a small tree, and the tree can only read values (dict keys and list items), do arithmetic,
compare and apply the named filters below. It cannot call functions or touch attributes, so a widget spec from
anywhere is data, not code.

    compile_template(text)  -> parts (raises ExprError on a mistake, so a spec is checked when it is loaded)
    render_text(text, scope) -> str
    render_value(text, scope) -> the raw value when the whole string is one {{ }}, else the text
    evaluate(expression, scope) -> value (None when something is missing: never raises)
    truthy(value)
"""
from __future__ import annotations

import functools
import math
import re
import time

MAX_EXPR = 400          # characters in one expression
MAX_DEPTH = 24          # nesting of parentheses / indexes


class ExprError(ValueError):
    """A mistake in an expression or template, with a message fit to show to the person writing the widget."""


# ---------------------------------------------------------------- tokens

_TOK = re.compile(r"""\s*(?:(?P<num>\d+(?:\.\d+)?)
                         |(?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
                         |(?P<id>[A-Za-z_]\w*)
                         |(?P<op>\|\||&&|==|!=|<=|>=|[<>!+\-*/%()\[\].:|,]))""", re.X)


def tokenize(src: str) -> list[tuple[str, object]]:
    if len(src) > MAX_EXPR:
        raise ExprError("expression is too long")
    out: list[tuple[str, object]] = []
    pos = 0
    while pos < len(src):
        if src[pos:].strip() == "":
            break
        m = _TOK.match(src, pos)
        if not m:
            raise ExprError(f"unexpected character {src[pos:].strip()[:1]!r}")
        pos = m.end()
        if m.group("num") is not None:
            t = m.group("num")
            out.append(("num", float(t) if "." in t else int(t)))
        elif m.group("str") is not None:
            raw = m.group("str")[1:-1]
            out.append(("str", re.sub(r"\\(.)", r"\1", raw)))
        elif m.group("id") is not None:
            out.append(("id", m.group("id")))
        else:
            out.append(("op", m.group("op")))
    return out


# ---------------------------------------------------------------- parser

class _Parser:
    def __init__(self, toks: list) -> None:
        self.t, self.i, self.depth = toks, 0, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def is_op(self, *ops: str) -> bool:
        k, v = self.peek()
        return k == "op" and v in ops

    def expect(self, op: str) -> None:
        if not self.is_op(op):
            raise ExprError(f"expected {op!r}")
        self.i += 1

    def expr(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError("expression is nested too deeply")
        try:
            return self.or_()
        finally:
            self.depth -= 1

    def or_(self):
        a = self.and_()
        while self.is_op("||"):
            self.take()
            a = ("bin", "||", a, self.and_())
        return a

    def and_(self):
        a = self.not_()
        while self.is_op("&&"):
            self.take()
            a = ("bin", "&&", a, self.not_())
        return a

    def not_(self):
        if self.is_op("!"):
            self.take()
            return ("not", self.not_())
        return self.cmp()

    def cmp(self):
        a = self.add()
        if self.is_op("==", "!=", "<", "<=", ">", ">="):
            op = self.take()[1]
            a = ("bin", op, a, self.add())
        return a

    def add(self):
        a = self.mul()
        while self.is_op("+", "-"):
            op = self.take()[1]
            a = ("bin", op, a, self.mul())
        return a

    def mul(self):
        a = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.take()[1]
            a = ("bin", op, a, self.unary())
        return a

    def unary(self):
        if self.is_op("-"):
            self.take()
            return ("neg", self.unary())
        return self.atom()

    def atom(self):
        k, v = self.take()
        if k == "num":
            return ("lit", v)
        if k == "str":
            return ("lit", v)
        if k == "op" and v == "(":
            e = self.expr()
            self.expect(")")
            return e
        if k == "id":
            if v in ("true", "false", "null"):
                return ("lit", {"true": True, "false": False, "null": None}[v])
            parts: list = [v]
            while True:
                if self.is_op("."):
                    nxt = self.t[self.i + 1] if self.i + 1 < len(self.t) else (None, None)
                    if nxt[0] in ("id", "num") and not (nxt[0] == "num" and isinstance(nxt[1], float)):
                        self.i += 2
                        parts.append(str(nxt[1]))
                        continue
                    raise ExprError("expected a name after '.'")
                if self.is_op("["):
                    self.take()
                    parts.append(("idx", self.expr()))
                    self.expect("]")
                    continue
                break
            return ("path", parts)
        raise ExprError("expected a value" if k is not None else "the expression ends too early")


def parse_expression(src: str):
    p = _Parser(tokenize(src))
    tree = p.expr()
    if p.i != len(p.t):
        raise ExprError(f"unexpected {p.peek()[1]!r}")
    return tree


@functools.lru_cache(maxsize=512)
def compile_expression(src: str):
    src = src.strip()
    if src.startswith("{{") and src.endswith("}}"):
        src = src[2:-2]
    if not src.strip():
        raise ExprError("empty expression")
    return parse_expression(src)


# ---------------------------------------------------------------- evaluation

def truthy(v) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)):
        return v != 0 and not (isinstance(v, float) and math.isnan(v))
    if isinstance(v, (str, list, dict, tuple)):
        return len(v) > 0
    return True


def _num(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return float(v) if "." in v else int(v)
        except ValueError:
            return None
    return None


def _get(cur, key):
    if isinstance(cur, dict):
        return cur.get(key)
    if isinstance(cur, (list, tuple)):
        try:
            return cur[int(key)]
        except (ValueError, IndexError, TypeError):
            return None
    return None


def _eval(node, scope):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "path":
        parts = node[1]
        cur = scope.get(parts[0]) if isinstance(scope, dict) else None
        for p in parts[1:]:
            if isinstance(p, tuple):
                key = _eval(p[1], scope)
                if isinstance(key, float) and key == int(key):
                    key = int(key)
                cur = _get(cur, key) if isinstance(key, (str, int)) else None
            else:
                cur = _get(cur, p)
            if cur is None:
                return None
        return cur
    if kind == "not":
        return not truthy(_eval(node[1], scope))
    if kind == "neg":
        n = _num(_eval(node[1], scope))
        return -n if n is not None else None
    op, a, b = node[1], node[2], node[3]
    if op == "||":
        x = _eval(a, scope)
        return x if truthy(x) else _eval(b, scope)
    if op == "&&":
        x = _eval(a, scope)
        return _eval(b, scope) if truthy(x) else x
    x, y = _eval(a, scope), _eval(b, scope)
    if op == "==":
        return x == y
    if op == "!=":
        return x != y
    if op in ("<", "<=", ">", ">="):
        nx, ny = _num(x), _num(y)
        if nx is None or ny is None:
            if isinstance(x, str) and isinstance(y, str):
                nx, ny = x, y
            else:
                return False
        return {"<": nx < ny, "<=": nx <= ny, ">": nx > ny, ">=": nx >= ny}[op]
    if op == "+" and (isinstance(x, str) or isinstance(y, str)) and (_num(x) is None or _num(y) is None):
        return f"{_to_text(x)}{_to_text(y)}"
    nx, ny = _num(x), _num(y)
    if nx is None or ny is None:
        return None
    try:
        return {"+": lambda: nx + ny, "-": lambda: nx - ny, "*": lambda: nx * ny,
                "/": lambda: nx / ny, "%": lambda: nx % ny}[op]()
    except ZeroDivisionError:
        return None


def evaluate(expression: str, scope: dict):
    """Value of an expression, or None if it is missing or invalid. Never raises."""
    try:
        return _eval(compile_expression(expression), scope)
    except (ExprError, RecursionError, TypeError, ValueError, OverflowError):
        return None


# ---------------------------------------------------------------- filters

def fmt_time(ts, fmt: str = "%H:%M") -> str:
    """strftime that also takes the no-zero-padding directives (day, hour, ...) on every OS, and never fails."""
    try:
        t = time.localtime(float(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    pads = {"d": t.tm_mday, "H": t.tm_hour, "I": (t.tm_hour % 12) or 12, "m": t.tm_mon, "M": t.tm_min, "S": t.tm_sec,
            "j": t.tm_yday}
    fmt = re.sub(r"%-([dHImMSj])", lambda m: str(pads[m.group(1)]), fmt[:60])
    try:
        return time.strftime(fmt, t)
    except ValueError:
        return ""


def _to_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return str(int(v)) if v == int(v) and abs(v) < 1e15 else f"{v:.2f}".rstrip("0").rstrip(".")
    if isinstance(v, (list, dict, tuple)):
        import json
        return json.dumps(v, ensure_ascii=False, default=str)[:200]
    return str(v)


def _f_round(v, n=0):
    x = _num(v)
    if x is None:
        return v
    n = int(_num(n) or 0)
    r = round(x, n)
    return int(r) if n <= 0 else r


def _f_duration(v):
    x = _num(v)
    if x is None:
        return v
    s = max(0, int(x))
    h, r = divmod(s, 3600)
    m, sec = divmod(r, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _f_bytes(v):
    x = _num(v)
    if x is None:
        return v
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(x) < 1024 or unit == "TB":
            return f"{x:.0f} {unit}" if unit == "B" or x >= 100 else f"{x:.1f} {unit}"
        x /= 1024


def _f_ago(v):
    x = _num(v)
    if x is None:
        return v
    d = int(time.time() - x)
    if d < 0:
        return "soon"
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{d // 60} min ago"
    if d < 86400:
        return f"{d // 3600} h ago"
    return f"{d // 86400} d ago"


def _f_in(v):
    x = _num(v)
    if x is None:
        return v
    d = int(x - time.time())
    if d <= 0:
        return "now"
    if d < 3600:
        return f"in {max(1, d // 60)} min"
    if d < 86400:
        return f"in {d // 3600} h {d % 3600 // 60:02d} min"
    return f"in {d // 86400} d"


FILTERS = {
    "round": _f_round,
    "int": lambda v: int(_num(v)) if _num(v) is not None else v,
    "upper": lambda v: _to_text(v).upper(),
    "lower": lambda v: _to_text(v).lower(),
    "title": lambda v: _to_text(v).title(),
    "trim": lambda v: _to_text(v).strip(),
    "trunc": lambda v, n=40: (lambda s, k: s if len(s) <= k else s[:max(0, k - 1)] + "…")(_to_text(v), int(_num(n) or 40)),
    "default": lambda v, d="": d if not truthy(v) and v != 0 else v,
    "pct": lambda v: f"{int(round(_num(v)))}%" if _num(v) is not None else v,
    "duration": _f_duration,
    "bytes": _f_bytes,
    "clock": lambda v, f="%H:%M": fmt_time(v, f),
    "ago": _f_ago,
    "in": _f_in,
    "len": lambda v: len(v) if isinstance(v, (str, list, dict, tuple)) else 0,
    "join": lambda v, s=", ": s.join(_to_text(x) for x in v) if isinstance(v, (list, tuple)) else v,
    "first": lambda v: v[0] if isinstance(v, (list, tuple)) and v else None,
    "yesno": lambda v, a="yes", b="no": a if truthy(v) else b,
    "clamp": lambda v, lo=0, hi=100: min(max(_num(v), _num(lo)), _num(hi)) if _num(v) is not None else v,
}


# ---------------------------------------------------------------- templates

_BRACES = re.compile(r"\{\{(.*?)\}\}", re.S)


class Expr:
    __slots__ = ("tree", "filters")

    def __init__(self, tree, filters) -> None:
        self.tree, self.filters = tree, filters


def _parse_braces(inner: str) -> Expr:
    p = _Parser(tokenize(inner))
    tree = p.expr()
    filters: list[tuple[str, list]] = []
    while p.is_op("|"):
        p.take()
        k, name = p.take()
        if k != "id" or name not in FILTERS:
            raise ExprError(f"unknown filter {name!r}" if k == "id" else "expected a filter name after '|'")
        args: list = []
        while p.is_op(":"):
            p.take()
            neg = False
            if p.is_op("-"):
                p.take()
                neg = True
            k2, v2 = p.take()
            if k2 in ("num", "str"):
                args.append(-v2 if neg else v2)
            elif k2 == "id":
                args.append({"true": True, "false": False, "null": None}.get(v2, v2))
            else:
                raise ExprError("expected a filter argument after ':'")
        filters.append((name, args))
    if p.i != len(p.t):
        raise ExprError(f"unexpected {p.peek()[1]!r}")
    return Expr(tree, filters)


@functools.lru_cache(maxsize=1024)
def compile_template(text: str) -> tuple:
    """Parts of a template: plain strings and Expr objects. Raises ExprError for a mistake inside {{ }}."""
    parts: list = []
    pos = 0
    for m in _BRACES.finditer(text):
        if m.start() > pos:
            parts.append(text[pos:m.start()])
        parts.append(_parse_braces(m.group(1)))
        pos = m.end()
    if pos < len(text):
        parts.append(text[pos:])
    if "{{" in "".join(p for p in parts if isinstance(p, str)) or "}}" in "".join(p for p in parts if isinstance(p, str)):
        raise ExprError("unbalanced {{ }}")
    return tuple(parts)


def _run(e: Expr, scope):
    try:
        v = _eval(e.tree, scope)
        for name, args in e.filters:
            v = FILTERS[name](v, *args)
        return v
    except (TypeError, ValueError, OverflowError, RecursionError, IndexError, KeyError):
        return None


def render_value(text: str, scope: dict):
    """The raw value when `text` is exactly one {{ }}; otherwise the text with each {{ }} filled in."""
    parts = compile_template(text)
    if len(parts) == 1 and isinstance(parts[0], Expr):
        return _run(parts[0], scope)
    return "".join(p if isinstance(p, str) else _to_text(_run(p, scope)) for p in parts)


def render_text(text: str, scope: dict) -> str:
    return _to_text(render_value(text, scope))


def references(text: str) -> set[str]:
    """The top-level names (sources, vars, it ...) a template or expression reads."""
    out: set[str] = set()

    def walk(n):
        if not isinstance(n, tuple):
            return
        if n[0] == "path":
            out.add(n[1][0])
            for p in n[1][1:]:
                if isinstance(p, tuple):
                    walk(p[1])
        else:
            for c in n[1:]:
                if isinstance(c, tuple):
                    walk(c)
    for p in compile_template(text):
        if isinstance(p, Expr):
            walk(p.tree)
    return out


def expression_references(src: str) -> set[str]:
    return references("{{" + src.strip().removeprefix("{{").removesuffix("}}") + "}}")


to_text = _to_text
