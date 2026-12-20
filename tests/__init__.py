"""Makes every test module importable both ways: `python -m unittest tests.test_x` and `unittest discover`.

Puts the repo root, windows/, voice/ and tests/ itself on sys.path, so a module needs no path shim of its own and
helpers such as winmock / qtapp import the same way everywhere. (winfix-r3:tests)
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, os.path.join(_ROOT, "voice"), os.path.join(_ROOT, "windows"), _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)
