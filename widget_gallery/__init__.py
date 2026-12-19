"""Nimbus widget gallery: ready-made widget specs, their data providers and the host that serves them to the bar.

A widget is a plain-data *spec* (see spec.py): what it is called, its settings, a data provider and a layout that binds
provider data to a few element types (text, bar, list, buttons). The bar renders the resolved model, so it never needs
widget-specific code. Everything OS-specific lives in adapters.py.
"""
from .host import Host  # noqa: E402,F401
