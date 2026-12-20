"""pytest setup: tests never open real windows and never write the user's live log (~/.cache/nimbus.log).
Set before any test module imports nimbusd, because LOG is read at import. unittest runs rely on the
sys.modules guard in nimbusd.log_line; tests/bench_speed_live.py sets the same variables for itself."""
import os
import tempfile

from tests import tmp_profile

# Every per-user location (APPDATA, LOCALAPPDATA, USERPROFILE, HOME, XDG_*) points into a throwaway profile for the whole run, so
# a test that forgets to isolate itself can never write the real one (tests/tmp_profile.py is the per-test version).
tmp_profile.install()

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NIMBUS_TEST"] = "1"
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.mkdtemp(prefix="nimbus-test-"), "nimbus.log"))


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
