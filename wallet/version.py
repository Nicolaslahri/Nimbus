# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""A hash of the wallet package's code. The service reports the one it started with; the daemon compares it with the code on
disk and restarts a service that is older (a long-running process never sees a deploy otherwise)."""
from __future__ import annotations

import hashlib
import os


def code_version(root: "str | None" = None) -> str:
    root = root or os.path.dirname(os.path.abspath(__file__))
    h = hashlib.sha256()
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(base, name)
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            h.update(os.path.relpath(path, root).replace(os.sep, "/").encode() + b"\0" + data + b"\0")
    return h.hexdigest()[:16]
