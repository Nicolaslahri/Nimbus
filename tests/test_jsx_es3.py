"""Premiere's ExtendScript is ES3: no let/const, arrow functions, template strings, classes, spread or default args."""
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integrations", "premiere", "panel", "src", "host", "nimbus")
BAD = [(r"\blet\s+[A-Za-z_$]", "let"), (r"\bconst\s+[A-Za-z_$]", "const"), (r"=>", "arrow function"), (r"`", "template string"),
       (r"^\s*class\s+\w", "class"), (r"\.\.\.[A-Za-z_$\[]", "spread"), (r"function\s*\w*\s*\([^)]*=", "default argument"),
       (r"\.(?:forEach|map|filter|reduce|indexOf|some|every|find|includes)\(", "ES5+ array method (write a loop)"),
       (r"\b(?:Object\.keys|Array\.isArray|JSON5)\b", "ES5+ built-in"), (r"\.trim\(\)", "String.trim (ES5)")]


def strip_comments_and_strings(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"//[^\n]*", "", src)
    return re.sub(r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", "\"\"", src)


class ES3(unittest.TestCase):
    def test_nimbus_host_files_are_es3(self):
        problems = []
        for name in sorted(os.listdir(ROOT)) if os.path.isdir(ROOT) else []:
            if not name.endswith(".jsx"):
                continue
            code = strip_comments_and_strings(open(os.path.join(ROOT, name), encoding="utf-8").read())
            for n, line in enumerate(code.splitlines(), 1):
                for rx, what in BAD:
                    if re.search(rx, line, re.M):
                        problems.append(f"{name}:{n}: {what}: {line.strip()[:90]}")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
