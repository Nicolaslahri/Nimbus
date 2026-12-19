#!/usr/bin/env python3
"""Starts the Nimbus daemon faster than `python3 nimbusd.py`.

Python never caches the bytecode of the script it is asked to run, so nimbusd.py (4,000+ lines) was compiled from
source on every start (about 30 ms). Here nimbusd is an ordinary import, whose bytecode is cached, and lazyboot
postpones the expensive regular expressions and imports until after the "ready" event. `python3 nimbusd.py` still
works and behaves the same, just slower to start.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# The bytecode cache is the point of this file, even where PYTHONDONTWRITEBYTECODE is set (it is on some systems).
sys.dont_write_bytecode = False
if not os.access(HERE, os.W_OK):  # an install folder the user cannot write to: keep the cache in their own folder
    sys.pycache_prefix = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"),
                                      "nimbus-pyc")

import lazyboot  # noqa: E402

lazyboot.install()

import nimbusd  # noqa: E402

if __name__ == "__main__":
    nimbusd.main()
