"""pytest glue for the listening tests (ignored by unittest discover)."""
import os


def pytest_configure(config):
    config.addinivalue_line("markers", "model: needs real models; set NIMBUS_MODEL_TESTS=1")


def pytest_collection_modifyitems(config, items):
    import pytest
    if os.environ.get("NIMBUS_MODEL_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="set NIMBUS_MODEL_TESTS=1")
    for it in items:
        if "model" in it.keywords:
            it.add_marker(skip)
