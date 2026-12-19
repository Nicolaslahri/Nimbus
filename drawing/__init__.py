"""Nimbus drawing v2: what the model draws on the user's screen.

DrawEngine (engine.py) is the one entry point nimbusd calls; everything else is a pure, testable module.
Coordinates are ABSOLUTE layout points (global compositor space) everywhere in here; the QML hosts map them to
window-local points with shell/draw/DrawMap.js.
"""
from .geometry import Box, Monitor  # noqa: F401
