import os, sys, unittest
from unittest import mock
from xml.dom import minidom
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import win_notifications as wn


class ToastXml(unittest.TestCase):
    def test_escapes_and_parses(self):
        x = wn.toast_xml('He said "hi" <b> & \x00\x07 bye', "a'b")
        d = minidom.parseString(x)
        self.assertEqual(len(d.getElementsByTagName("text")), 2)
        self.assertIn("He said", d.getElementsByTagName("text")[0].firstChild.data)
        self.assertNotIn("\x00", x)

    def test_empty_body_one_line_and_truncation(self):
        d = minidom.parseString(wn.toast_xml("t" * 5000))
        self.assertEqual(len(d.getElementsByTagName("text")), 1)
        self.assertEqual(len(d.getElementsByTagName("text")[0].firstChild.data), 200)


class Fallback(unittest.TestCase):
    def test_winrt_then_powershell(self):
        wn._winrt_ok = True
        with mock.patch.object(wn, "_show_winrt", side_effect=ImportError), \
             mock.patch.object(wn, "_show_powershell", return_value=0) as ps:
            self.assertEqual(wn.toast("a", "b", wait=True), 0)
            wn.toast("c")
            self.assertEqual(ps.call_count, 2)
        self.assertFalse(wn._winrt_ok)
        wn._winrt_ok = True

    def test_transient_error_does_not_disable_winrt(self):
        wn._winrt_ok = True
        with mock.patch.object(wn, "_show_winrt", side_effect=OSError), mock.patch.object(wn, "_show_powershell", return_value=0):
            wn.toast("a")
        self.assertTrue(wn._winrt_ok)

    def test_surrogates_and_noncharacters_stripped(self):
        x = wn.toast_xml("a\ud800b\uffff", "c")
        minidom.parseString(x.encode("utf-8"))

    def test_winrt_success_skips_powershell(self):
        with mock.patch.object(wn, "_show_winrt") as w, mock.patch.object(wn, "_show_powershell") as ps:
            wn.toast("a")
            w.assert_called_once()
            ps.assert_not_called()


class Logging(unittest.TestCase):
    def test_winrt_failure_is_logged_and_falls_back(self):
        wn._winrt_ok = True
        with mock.patch.object(wn, "_show_winrt", side_effect=OSError("com")), \
             mock.patch.object(wn, "_show_powershell", return_value=0) as ps, \
             self.assertLogs("nimbus.notifications", "WARNING") as cm:
            self.assertEqual(wn.toast("a"), 0)
        ps.assert_called_once()
        self.assertIn("com", cm.output[0])

    def test_powershell_failure_returned_and_logged(self):
        wn._winrt_ok = False
        try:
            with mock.patch.object(wn, "_show_powershell", return_value=3), \
                 self.assertLogs("nimbus.notifications", "WARNING"):
                self.assertEqual(wn.toast("a", wait=True), 3)
        finally:
            wn._winrt_ok = True


class PowerShellCommand(unittest.TestCase):
    def test_xml_passed_via_env_and_command_encoded(self):
        import base64
        xml = wn.toast_xml("t", "it's \"x\"")
        with mock.patch.object(wn.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertEqual(wn._show_powershell(xml, True), 0)
        cmd, kw = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(kw["env"]["NIMBUS_XML"], xml)
        script = base64.b64decode(cmd[cmd.index("-EncodedCommand") + 1]).decode("utf-16-le")
        self.assertIn(wn.AUMID, script)
        self.assertNotIn("it's", script)  # payload never spliced into the script text

    def test_nowait_uses_popen_returns_zero(self):
        with mock.patch.object(wn.subprocess, "Popen") as po:
            self.assertEqual(wn._show_powershell("<toast/>", False), 0)
        po.assert_called_once()


if __name__ == "__main__":
    unittest.main()
