"""Shared setup for the camera tests: a private consent file, a fake clock, a fake capture, a broker with no threads."""
import os
import tempfile
import unittest
from unittest import mock

from camera import consent, kill
from camera.broker import CameraBroker
from camera.fakes import FakeCapture, FakeClock, synthetic_frame


class CamCase(unittest.TestCase):
    cloud_default = False   # nimbus_defaults.CAMERA_CLOUD_VISION: off here so older tests keep their "local unless set_cloud" setup; r42 tests set True

    def setUp(self):
        import nimbus_defaults
        p = mock.patch.object(nimbus_defaults, "CAMERA_CLOUD_VISION", self.cloud_default)
        p.start()
        self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        env = mock.patch.dict(os.environ, {"NIMBUS_CAMERA_CONSENT": os.path.join(self.tmp, "consent.json"),
                                           "NIMBUS_CAMERA_CONFIG": os.path.join(self.tmp, "camera.json")})
        env.start()
        self.addCleanup(env.stop)
        consent._reset_cache()
        kill._listeners.clear()
        consent._listeners.clear()
        self.events = []
        self.clock = FakeClock()
        self.caps = []
        self.factory_calls = 0

    def factory(self, w=640, h=480, fps=15):
        self.factory_calls += 1
        self.events.append(("factory", None))
        cap = FakeCapture(frames=None)
        self.caps.append(cap)
        return cap

    def make_broker(self, emit="record", threaded=False, factory="default", **kw):
        if emit == "record":
            emit = lambda ev, data: self.events.append((ev, data))  # noqa: E731
        b = CameraBroker(capture_factory=self.factory if factory == "default" else factory, clock=self.clock, emit=emit,
                         threaded=threaded, **kw)
        self.addCleanup(b.shutdown)
        return b

    def pump(self, broker, seconds, dt=0.01):
        """Run the capture loop by hand for `seconds` of fake time."""
        for _ in range(round(seconds / dt)):
            self.clock.advance(dt)
            broker.step()

    def camera_events(self):
        return [d for ev, d in self.events if ev == "camera"]
