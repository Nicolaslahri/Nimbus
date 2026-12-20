"""Makes this folder a package so `unittest discover` walks into it. Its tests import sibling helper modules by bare
name (`import helpers`), so the folder goes on sys.path first, exactly as when a file is run on its own."""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
