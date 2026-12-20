"""Screenshots Nimbus keeps on disk are owner-only and do not outlive the turn that needed them."""
import base64
import os
import stat
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test-screen-privacy.log"))

import nimbusd  # noqa: E402


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


@unittest.skipIf(os.name != "posix", "file modes are a POSIX thing")
class PrivateFiles(unittest.TestCase):
    def test_write_private_is_0600_even_over_an_open_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "screen.jpg")
            open(p, "wb").close()
            os.chmod(p, 0o644)
            nimbusd.write_private(p, b"x")
            self.assertEqual(mode(p), 0o600)
            self.assertEqual(open(p, "rb").read(), b"x")

    def test_write_private_refuses_a_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "victim")
            open(target, "w").write("keep")
            link = os.path.join(d, "screen.jpg")
            os.symlink(target, link)
            with self.assertRaises(OSError):
                nimbusd.write_private(link, b"x")
            self.assertEqual(open(target).read(), "keep")

    def test_agent_workdir_is_private(self):
        old = nimbusd.LOG
        with tempfile.TemporaryDirectory() as d:
            nimbusd.LOG = os.path.join(d, "nimbus.log")
            try:
                w = nimbusd.acp_workdir()
                os.chmod(w, 0o755)
                nimbusd.acp_workdir()
                self.assertEqual(mode(w), 0o700)
            finally:
                nimbusd.LOG = old

    def test_drop_file_is_quiet_when_gone(self):
        nimbusd.drop_file("/nonexistent/nimbus-x")

    def test_agent_screenshot_is_deleted_after_the_turn(self):
        seen = {}

        class Ag:
            image_ok = False
            turn = __import__("threading").Lock()

            def session(self, system, choice):
                return "s1", False

            def prompt(self, sid, blocks, on_text):
                f = [b for b in blocks if b["type"] == "text"][0]["text"].split("image file ")[1].split(" ")[0]
                seen["path"], seen["mode"] = f, mode(f)
                return '{"say": "ok"}'

        old_get, old_log = nimbusd.AcpAgent.get, nimbusd.LOG
        with tempfile.TemporaryDirectory() as d:
            nimbusd.LOG = os.path.join(d, "nimbus.log")
            nimbusd.AcpAgent.get = staticmethod(lambda tool: Ag())
            try:
                b = nimbusd.AcpBrain.__new__(nimbusd.AcpBrain)
                b.tool, b.choice, b.system, b.closed = "mcode", "", "sys", False
                b._ask([{"type": "text", "text": "hi"},
                        {"type": "image", "source": {"media_type": "image/jpeg", "data": base64.b64encode(b"jpg").decode()}}])
            finally:
                nimbusd.AcpAgent.get, nimbusd.LOG = old_get, old_log
            self.assertEqual(seen["mode"], 0o600)
            self.assertFalse(os.path.exists(seen["path"]))


if __name__ == "__main__":
    unittest.main()
