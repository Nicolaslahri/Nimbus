"""Sandbox for the optional QML an AI-written widget may carry.

The QML is parsed here, in Python, before anything touches Qt. Only a small allow-list of display types and
properties passes. There is no Process, no file or network type, no JavaScript block, no signal handler, no
`import` and no `Qt.` call except colour helpers. The widget gets exactly three read-only inputs, set by the host:
`values` (the values of its data sources), `now` (seconds since 1970) and `ui` (the Nimbus palette).

Anything the parser does not recognise is rejected: it fails closed.
"""
from __future__ import annotations

import re

MAX_CHARS = 4000
MAX_NODES = 60
MAX_DEPTH = 6

TYPES = {"Item", "Rectangle", "Text", "Row", "Column", "Grid", "Flow", "RowLayout", "ColumnLayout", "GridLayout",
         "Repeater", "Gradient", "GradientStop"}
PROPS = {
    "x", "y", "z", "width", "height", "implicitWidth", "implicitHeight", "opacity", "rotation", "scale", "visible", "clip",
    "color", "radius", "text", "spacing", "padding", "columns", "rows", "columnSpacing", "rowSpacing", "model",
    "horizontalAlignment", "verticalAlignment", "elide", "wrapMode", "maximumLineCount", "lineHeight", "gradient",
    "position", "orientation", "antialiasing", "layoutDirection", "flow", "id",
    "anchors.fill", "anchors.centerIn", "anchors.margins", "anchors.leftMargin", "anchors.rightMargin",
    "anchors.topMargin", "anchors.bottomMargin", "anchors.left", "anchors.right", "anchors.top", "anchors.bottom",
    "anchors.horizontalCenter", "anchors.verticalCenter", "anchors.horizontalCenterOffset",
    "anchors.verticalCenterOffset",
    "border.color", "border.width", "font.pixelSize", "font.bold", "font.italic", "font.weight", "font.letterSpacing",
    "Layout.fillWidth", "Layout.fillHeight", "Layout.preferredWidth", "Layout.preferredHeight", "Layout.alignment",
    "Layout.minimumWidth", "Layout.minimumHeight", "Layout.maximumWidth", "Layout.maximumHeight",
    "Layout.margins", "Layout.leftMargin", "Layout.rightMargin", "Layout.topMargin", "Layout.bottomMargin",
}
PROP_TYPES = {"real", "int", "string", "color", "bool", "var"}
ROOTS = {"values", "now", "ui", "parent", "modelData", "index", "Math", "Number", "String", "parseInt", "parseFloat",
         "true", "false", "null", "undefined", "NaN", "Infinity", "typeof", "Text", "Gradient", "Font", "Qt",
         "Layout", "Flow", "Grid", "Row", "Column"}  # the last five: only as the left side of Type.enum
QT_ALLOWED = {"rgba", "alpha", "darker", "lighter", "tint", "hsla", "hsva",  # Qt.* colour helpers and alignment
              "AlignLeft", "AlignRight", "AlignHCenter", "AlignVCenter", "AlignTop", "AlignBottom", "AlignCenter"}
ENUM_ROOTS = {"Text", "Gradient", "Font", "Layout", "Flow", "Grid", "Row", "Column", "Qt"}
MEMBER_BLOCK = {"constructor", "__proto__", "prototype", "call", "apply", "bind", "eval", "source", "toLocaleString",
                "__defineGetter__", "__defineSetter__", "__lookupGetter__", "valueOf", "caller", "callee", "arguments"}
KEYWORD_BLOCK = {"function", "new", "import", "pragma", "this", "with", "delete", "for", "while", "do", "try", "catch",
                 "finally", "throw", "return", "var", "let", "const", "class", "yield", "await", "async", "switch",
                 "case", "default", "break", "continue", "if", "else", "in", "of", "instanceof", "void", "debugger",
                 "signal", "required", "readonly", "alias", "default", "component", "enum", "on", "Component",
                 "Connections", "Process", "Timer", "Loader", "Image", "MouseArea", "WebView", "FileDialog",
                 "XMLHttpRequest", "WebSocket", "Canvas", "Shape", "ShaderEffect", "Qt.openUrlExternally",
                 "globalThis", "window", "document", "Date", "JSON", "Function", "Object", "eval"}
BAD_STRING = re.compile(r"(?i)(file:|qrc:|https?:|ftp:|data:|://|\\u|\\x|<\s*\w|javascript:|/etc/|\.\./)")

TOKEN = re.compile(r"""
    (?P<ws>[ \t\r]+)
  | (?P<nl>\n)
  | (?P<lc>//[^\n]*)
  | (?P<bc>/\*.*?\*/)
  | (?P<str>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
  | (?P<num>(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+))
  | (?P<id>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<op>===|!==|==|!=|<=|>=|&&|\|\||\+\+|--|=>|\*\*|\?\?|[-+*/%<>!?:.,;(){}\[\]=&|^~])
""", re.X | re.S)


class QmlRejected(ValueError):
    """The QML uses something outside the allow-list; the message says what."""


def _tokens(src: str) -> list[tuple[str, str, int]]:
    out, pos, line = [], 0, 1
    while pos < len(src):
        m = TOKEN.match(src, pos)
        if not m:
            raise QmlRejected(f"line {line}: unexpected character {src[pos]!r}")
        kind, text = m.lastgroup, m.group()
        if kind == "nl":
            line += 1
        elif kind == "bc":
            line += text.count("\n")
        elif kind not in ("ws", "lc"):
            out.append((kind, text, line))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, toks):
        self.t = toks
        self.i = 0
        self.nodes = 0
        self.ids: set[str] = set()
        self.decl: set[str] = set()

    # -- helpers
    def peek(self, n=0):
        return self.t[self.i + n] if self.i + n < len(self.t) else ("eof", "", 0)

    def eat(self, text=None):
        k, v, ln = self.peek()
        if text is not None and v != text:
            raise QmlRejected(f"line {ln}: expected {text!r} but found {v!r}")
        self.i += 1
        return k, v, ln

    # -- structure
    def parse(self):
        # pre-scan: collect ids and declared property names so expressions may refer to them
        for j, (k, v, ln) in enumerate(self.t):
            if v == "id" and self.t[j + 1:j + 2] and self.t[j + 1][1] == ":" and j + 2 < len(self.t):
                self.ids.add(self.t[j + 2][1])
            if v == "property" and j + 2 < len(self.t):
                self.decl.add(self.t[j + 2][1])
        if self.ids & {"values", "now", "ui"} or self.decl & {"values", "now", "ui"}:
            raise QmlRejected("the names values, now and ui are reserved for the host")
        k, v, ln = self.peek()
        if v != "Item":
            raise QmlRejected("the root object must be an Item")
        self.obj(0)
        if self.i < len(self.t):
            raise QmlRejected(f"line {self.peek()[2]}: only one root object is allowed")

    def obj(self, depth):
        if depth > MAX_DEPTH:
            raise QmlRejected("objects are nested too deeply")
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise QmlRejected(f"more than {MAX_NODES} objects")
        k, name, ln = self.eat()
        if k != "id" or name not in TYPES:
            raise QmlRejected(f"line {ln}: type {name!r} is not allowed here (allowed: {', '.join(sorted(TYPES))})")
        self.eat("{")
        while self.peek()[1] != "}":
            if self.peek()[0] == "eof":
                raise QmlRejected("missing }")
            self.member(depth)
            while self.peek()[1] == ";":
                self.eat()
        self.eat("}")

    def member(self, depth):
        k, v, ln = self.peek()
        if k != "id":
            raise QmlRejected(f"line {ln}: unexpected {v!r}")
        if v == "property":
            self.eat()
            _, ptype, l2 = self.eat()
            if ptype not in PROP_TYPES:
                raise QmlRejected(f"line {l2}: property type {ptype!r} not allowed")
            _, pname, l3 = self.eat()
            if not re.fullmatch(r"[a-z][A-Za-z0-9_]{0,30}", pname):
                raise QmlRejected(f"line {l3}: bad property name {pname!r}")
            self.eat(":")
            self.expr(ln)
            return
        # a child object: Type {
        if v[0].isupper() and self.peek(1)[1] == "{":
            self.obj(depth + 1)
            return
        # a property key, maybe dotted: a.b.c :
        key = [v]
        self.eat()
        while self.peek()[1] == "." and self.peek(1)[0] == "id":
            self.eat()
            key.append(self.eat()[1])
        name = ".".join(key)
        if self.peek()[1] != ":":
            raise QmlRejected(f"line {ln}: {name!r} must be followed by ':'")
        self.eat(":")
        if re.fullmatch(r"on[A-Z]\w*", key[-1]) or "onCompleted" in name:
            raise QmlRejected(f"line {ln}: signal handlers are not allowed ({name})")
        if name not in PROPS and name not in self.decl:
            raise QmlRejected(f"line {ln}: property {name!r} is not allowed")
        if name == "id":
            _, ident, l2 = self.eat()
            if not re.fullmatch(r"[a-z][A-Za-z0-9_]{0,30}", ident) or ident in ROOTS:
                raise QmlRejected(f"line {l2}: bad id {ident!r}")
            return
        nk, nv, _ = self.peek()
        if nk == "id" and nv[0].isupper() and self.peek(1)[1] == "{" and nv in TYPES:  # gradient: Gradient { ... }
            self.obj(depth + 1)
            return
        if nv == "{":
            raise QmlRejected(f"line {ln}: JavaScript blocks are not allowed")
        self.expr(ln)

    # -- expressions
    def _starts_member(self, j):
        """Does the token at j begin a new member (so the current expression ended on the line before)?"""
        k, v, _ = self.t[j]
        if k != "id":
            return False
        nxt = self.t[j + 1][1] if j + 1 < len(self.t) else ""
        if v == "property" or (v[0].isupper() and nxt == "{" and v in TYPES):
            return True
        n = j + 1
        while n + 1 < len(self.t) and self.t[n][1] == "." and self.t[n + 1][0] == "id":
            n += 2
        return n < len(self.t) and self.t[n][1] == ":"

    def expr(self, start_line):
        depth, prev_val, q = 0, "", 0
        first = True
        while True:
            k, v, ln = self.peek()
            if k == "eof":
                break
            if depth == 0 and (v == "}" or v == ";"):
                break
            if depth == 0 and not first and ln > start_line and self._line_start(self.i) and self._starts_member(self.i) \
                    and q == 0 and prev_val not in {"?", ":", "+", "-", "*", "/", "%", "&&", "||", "??", ",", "(", "[", "!",
                                                                                         "<", ">", "<=", ">=", "==", "!=",
                                                                                         "===", "!=="}:
                break
            first = False
            if k == "id":
                self.ident(v, ln, prev_val)
            elif k == "str":
                if BAD_STRING.search(v):
                    raise QmlRejected(f"line {ln}: a string that looks like a path, URL or markup: {v[:30]}")
            elif k == "op":
                if v in ("(", "[", "{"):
                    depth += 1
                    if v == "{":
                        raise QmlRejected(f"line {ln}: object literals and blocks are not allowed in expressions")
                elif v in (")", "]", "}"):
                    depth -= 1
                    if depth < 0:
                        raise QmlRejected(f"line {ln}: unbalanced {v}")
                elif v in ("=", "++", "--", "=>", "**"):
                    raise QmlRejected(f"line {ln}: {v!r} is not allowed (expressions only read values)")
                elif v == "?":
                    q += 1
                elif v == ":" and q:
                    q -= 1
            first = False
            prev_val = v
            self.i += 1
        if depth:
            raise QmlRejected("unbalanced brackets")

    def _line_start(self, j):
        return j == 0 or self.t[j - 1][2] < self.t[j][2]

    def ident(self, v, ln, prev):
        if prev == ".":
            if v in MEMBER_BLOCK:
                raise QmlRejected(f"line {ln}: .{v} is not allowed")
            return
        if v in KEYWORD_BLOCK:
            raise QmlRejected(f"line {ln}: {v!r} is not allowed")
        nxt = self.peek(1)[1]
        if v == "Qt":
            if nxt != "." or self.peek(2)[1] not in QT_ALLOWED:
                raise QmlRejected(f"line {ln}: only the Qt colour helpers and Qt.Align* are allowed")
            return
        if v in ROOTS or v in self.ids or v in self.decl:
            if v in ENUM_ROOTS and v != "Qt" and nxt != ".":
                raise QmlRejected(f"line {ln}: {v!r} is a type, not a value")
            return
        raise QmlRejected(f"line {ln}: unknown name {v!r}")


def check(src: str) -> str:
    """Return the QML unchanged when it passes; raise QmlRejected with the reason when not."""
    if not isinstance(src, str) or not src.strip():
        raise QmlRejected("empty QML")
    if len(src) > MAX_CHARS:
        raise QmlRejected(f"more than {MAX_CHARS} characters")
    if "\x00" in src:
        raise QmlRejected("binary data")
    toks = _tokens(src)
    p = _Parser(toks)
    p.parse()
    _check_parent(toks)
    return src


PARENT_OK = {"width", "height", "x", "y", "left", "right", "top", "bottom", "horizontalCenter", "verticalCenter",
             "implicitWidth", "implicitHeight"}


def _check_parent(toks) -> None:
    """`parent` (and the palette `ui`) may only be read for plain geometry / colours: no parent.parent.children
    climbing out of the widget into the host, and no ui["..."] / parent["..."] computed access."""
    texts = [t[1] for t in toks]
    for i, (kind, v, ln) in enumerate(toks):
        if v not in ("parent", "ui") or (i and texts[i - 1] == "."):
            continue
        nxt = texts[i + 1] if i + 1 < len(texts) else ""
        if nxt == "[":
            raise QmlRejected(f"line {ln}: {v}[...] is not allowed")
        if v == "ui":
            continue
        if nxt == ".":
            prop = texts[i + 2] if i + 2 < len(texts) else ""
            after = texts[i + 3] if i + 3 < len(texts) else ""
            if prop not in PARENT_OK or after in (".", "["):
                raise QmlRejected(f"line {ln}: parent.{prop} is not allowed (only its width, height, x, y and edges)")


UI_DEFAULT = {"ink": "#f5f5ff", "dim": "#b0b4ce", "cyan": "#83e4fa", "violet": "#bdaaff", "danger": "#ff899c"}


def host_source(src: str, data=None, now: float = 0.0) -> str:
    """The text handed to Qt: fixed imports, and the three host inputs declared on the root object with their first
    values already in place (so no binding ever sees an undefined `data`). The data is JSON with every non-ASCII
    character escaped; a string cannot break out of its quotes."""
    import json
    check(src)
    head, brace, rest = src.partition("{")
    blob = json.dumps(data if data is not None else {}, ensure_ascii=True, default=str)
    return ("import QtQuick\nimport QtQuick.Layouts\n" + head + brace +
            f"\n property var values: ({blob})\n property real now: {float(now)!r}\n"
            f" property var ui: ({json.dumps(UI_DEFAULT)})\n" + rest)
