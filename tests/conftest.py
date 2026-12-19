"""pytest setup: tests never open real windows and never write the user's live log (~/.cache/nimbus.log).
Set before any test module imports nimbusd, because LOG is read at import. unittest runs rely on the
sys.modules guard in nimbusd.log_line; tests/bench_speed_live.py sets the same variables for itself."""
import os
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NIMBUS_TEST"] = "1"
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.mkdtemp(prefix="nimbus-test-"), "nimbus.log"))
