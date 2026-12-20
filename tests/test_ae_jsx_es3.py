"""After Effects' ExtendScript is ES3 (plus a few ES5 odds and ends we do not rely on): the host files must stay inside it.

Same idea as tests/test_jsx_es3.py (Premiere), pointed at integrations/aftereffects/panel/src/host/nimbus, with a real
tokenizer (so a '//' inside a string or regex does not hide code) and AE-specific rules: no JSON use before the polyfill
in 00_core.jsx, and no display-name lookups for properties that have a match name (locale-fragile).
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integrations", "aftereffects", "panel", "src", "host", "nimbus")

# (regex over code with strings blanked, what). Array-only methods are flagged on any receiver; indexOf only when the
# receiver looks like an array (String.prototype.indexOf is ES3, Array.prototype.indexOf is ES5).
BAD = [(r"\blet\s+[A-Za-z_$\[{]", "let"), (r"\bconst\s+[A-Za-z_$\[{]", "const"), (r"=>", "arrow function"), (r"`", "template string"),
       (r"^\s*class\s+\w", "class"), (r"\.\.\.[A-Za-z_$\[(]", "spread/rest"), (r"function\s*\w*\s*\([^)]*=", "default argument"),
       (r"\.(?:forEach|map|filter|reduce|reduceRight|some|every|find|findIndex|includes|flat|flatMap|fill|startsWith|endsWith|repeat|padStart|padEnd|bind)\s*\(",
        "ES5+ method (write a loop)"),
       (r"\b(?:Object\.(?:keys|values|entries|assign|create|freeze|defineProperty|getPrototypeOf)|Array\.(?:isArray|from|of)|Date\.now|"
        r"Number\.(?:isInteger|isNaN|isFinite)|Math\.(?:trunc|sign|hypot|log2|log10|cbrt)|Symbol|Promise|Map|Set|WeakMap)\b", "ES5+ built-in"),
       (r"\.trim(?:Left|Right|Start|End)?\s*\(", "String.trim (ES5)"), (r"\bfor\s*\([^;()]*\bof\b", "for...of"),
       (r"\?\?|\?\.[A-Za-z_$\[(]", "?? or ?."), (r"\*\*", "** operator"), (r"\b(?:async|await|yield)\b", "async/await/yield"),
       (r"(?:^|[{,])\s*(?:get|set)\s+[A-Za-z_$][\w$]*\s*\(", "object getter/setter"), (r",\s*[\]}]", "trailing comma"),
       (r"\b0[bBoO][0-9]", "ES6 number literal"), (r"\{\s*\[[^\]]+\]\s*:", "computed property name"),
       # ExtendScript has no ES5 Date/Object extras either (Date.toISOString is the usual slip), and ES3 reserved words may not be property names
       (r"\.(?:toISOString|toJSON|getOwnPropertyNames|getOwnPropertyDescriptor|isFrozen|isSealed|seal|preventExtensions)\s*\(", "ES5 Date/Object method"),
       (r"\.(?:break|case|catch|continue|default|delete|do|else|finally|for|function|if|in|instanceof|new|return|switch|this|throw|try|typeof|var|void|while|with|class|enum|export|extends|import|super|const)\b(?!\s*:)", "reserved word as a property name"),
       (r"[{,]\s*(?:break|case|catch|continue|default|delete|do|else|finally|for|function|if|in|instanceof|new|return|switch|this|throw|try|typeof|var|void|while|with|class|enum|export|extends|import|super|const)\s*:", "reserved word as an object key")]
ARRAYISH = re.compile(r"(?<![\w$.\]\)])(?:arr|array|list|names|keys|ids|items|layers|props|steps|results|rows|found|seen|matches|templates|have|wanted|"
                      r"paths|parts|words|tokens|queue|stack|out|res|ret|result|elements)\.(?:indexOf|lastIndexOf)\s*\(")
PLURAL_ARRAY = re.compile(r"(?<![\w$.\]\)])(?:[A-Za-z_$][\w$]*(?:Names|List|Arr|Array|Ids|Keys|Items))\.(?:indexOf|lastIndexOf)\s*\(")

DISPLAY = ["Transform", "Position", "Anchor Point", "Scale", "Rotation", "Opacity", "Orientation", "X Rotation", "Y Rotation", "Z Rotation",
           "Effects", "Masks", "Mask", "Marker", "Source Text", "Text", "Time Remap", "Audio", "Audio Levels", "Contents", "Mask Path",
           "Mask Feather", "Mask Opacity", "Mask Expansion", "Path Options", "More Options", "Animators", "Range Selector 1"]
DISPLAY_RX = re.compile(r"""(?:\.property|\bproperty|\.effect|\.mask)\s*\(\s*(["'])(%s)\1\s*\)""" % "|".join(re.escape(d) for d in DISPLAY))
CALL_STYLE_RX = re.compile(r"""\b(?:layer|comp|thisLayer)\s*\(\s*(["'])(%s)\1\s*\)\s*\(""" % "|".join(re.escape(d) for d in DISPLAY))


def tokenize(src: str, keep_strings: bool = False) -> str:
    """Source with comments removed and (unless keep_strings) every string/regex literal replaced by "". Newlines are kept
    so line numbers stay right."""
    out, i, n = [], 0, len(src)
    prev = ""            # last significant character, to tell a regex literal from a division
    word = ""
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("\n" * src.count("\n", i, j))
            i = j
            continue
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            lit = src[i:j + 1]
            out.append(lit if keep_strings else '""')
            prev, i, word = '"', j + 1, ""
            continue
        if c == "/" and (prev in "(,=:[!&|?{};" or prev == "" or word in ("return", "typeof", "case")):
            j, in_class = i + 1, False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            j += 1
            while j < n and src[j].isalpha():
                j += 1
            out.append('""')
            prev, i, word = '"', j, ""
            continue
        out.append(c)
        if c.isalnum() or c in "_$":
            word += c
        else:
            word = ""
        if not c.isspace():
            prev = c
        i += 1
    return "".join(out)


def problems_in(code: str, name: str) -> list[str]:
    found = []
    for n, line in enumerate(code.splitlines(), 1):
        for rx, what in BAD:
            if re.search(rx, line, re.M):
                found.append(f"{name}:{n}: {what}: {line.strip()[:90]}")
        for rx in (ARRAYISH, PLURAL_ARRAY):
            if rx.search(line):
                found.append(f"{name}:{n}: Array.indexOf is ES5 (write a loop): {line.strip()[:90]}")
    return found


def host_files() -> list[str]:
    return sorted(f for f in os.listdir(ROOT) if f.endswith(".jsx")) if os.path.isdir(ROOT) else []


def read(name: str) -> str:
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


class ES3(unittest.TestCase):
    def test_host_folder_has_files(self):
        self.assertIn("00_core.jsx", host_files())

    def test_nimbus_host_files_are_es3(self):
        found = []
        for name in host_files():
            found += problems_in(tokenize(read(name)), name)
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_core_loads_first_and_json_is_not_used_before_the_polyfill(self):
        names = host_files()
        self.assertEqual(names[0], "00_core.jsx", "00_core.jsx must sort first: it defines JSON, _aeOk, _aeGroup...")
        code = tokenize(read("00_core.jsx"))
        guard = re.search(r"if\s*\(\s*typeof\s+JSON\s*===?\s*[\"']undefined[\"']\s*\)", read("00_core.jsx"))
        self.assertTrue(guard, "00_core.jsx must define JSON only when the engine has none")
        first_use = re.search(r"\bJSON\s*\.", code)
        self.assertTrue(first_use)
        self.assertGreaterEqual(first_use.start(), re.search(r"if\s*\(\s*typeof\s+JSON\s*===?\s*\"\"\s*\)", code).start(),
                               "JSON used before the polyfill")
        # nothing may run JSON at load time outside functions in the files that precede the polyfill (none do: 00_core is first)
        for name in names[1:]:
            self.assertFalse(re.search(r"(?m)^JSON\s*=", tokenize(read(name))), f"{name} redefines JSON")

    def test_no_display_name_lookups_for_matchnamed_properties(self):
        found = []
        for name in host_files():
            code = tokenize(read(name), keep_strings=True)
            for n, line in enumerate(code.splitlines(), 1):
                if DISPLAY_RX.search(line) or CALL_STYLE_RX.search(line):
                    found.append(f"{name}:{n}: {line.strip()[:100]}")
        self.assertEqual(found, [], "display-name lookups break in a localized After Effects; use matchNames:\n" + "\n".join(found))


class LinterSelfTest(unittest.TestCase):
    """The lint has to catch what it claims to."""

    def bad(self, src):
        return problems_in(tokenize(src), "x.jsx")

    def test_catches_es6_and_es5(self):
        for src in ["let a = 1;", "const b = 2;", "var f = (x) => x;", "var s = `t`;", "var o = {a:1,};", "var a = [1,2,];", "x.map(function(){});",
                    "x.forEach(function(){});", "var k = Object.keys(o);", "if (Array.isArray(x)) {}", "var t = s.trim();", "class A {}",
                    "f(...args);", "for (var k of list) {}", "var a = b?.c;", "var d = Date.now();", "s.startsWith('x');", "names.indexOf(x);",
                    "var o = { get a() { return 1; } };", "var n = a ?? b;", "var p = 2 ** 3;", "var t = d.toISOString();", "p.catch(f);", "var o = { default: 1 };",
                    "var o = { a: 1, delete: 2 };", "x.new(1);"]:
            self.assertTrue(self.bad(src), src)

    def test_allows_string_indexof_and_es3(self):
        for src in ["if (String(x).indexOf('a') === 0) {}", "if ($.os.indexOf('Windows') >= 0) {}", "var o = {a: 1, b: [1, 2]};", "for (var k in o) {}",
                    "var s = 'let x = 1; // =>';", "// const y = 2", "/* let z */ var a = 1;", "var r = /\\/\\/ =>/.test(s);", "var q = x ? y : z;", "var o = { 'default': 1 }; var s = 'a.default';", "var d = x.defaults; var f = x.newName;",
                    "text.indexOf(prefix) === 0;", "var t = a / b; var u = c / d;"]:
            self.assertEqual(self.bad(src), [], src)

    def test_tokenizer_keeps_line_numbers_and_handles_division_vs_regex(self):
        code = tokenize("var a = 1;\n/* two\nlines */\nvar b = x / 2 / 3;\nvar c = /a\\/b/.test('//');\nlet d;")
        self.assertEqual(self.bad("var a = 1;\n/* two\nlines */\nvar b = x / 2 / 3;\nvar c = /a\\/b/.test('//');\nlet d;")[0][:8], "x.jsx:6:")
        self.assertEqual(code.count("\n"), 5)

    def test_display_name_lookup_detector(self):
        for src in ['layer.property("Position")', "g.property('Opacity')", 'layer.property( "Transform" )', 'comp.layer("Transform")("Position")']:
            self.assertTrue(DISPLAY_RX.search(src) or CALL_STYLE_RX.search(src), src)
        for src in ['layer.property("ADBE Position")', 'layer.property("Nimbus Controls")', 'parade.property(name)']:
            self.assertFalse(DISPLAY_RX.search(src) or CALL_STYLE_RX.search(src), src)


if __name__ == "__main__":
    unittest.main()
