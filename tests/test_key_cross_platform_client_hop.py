"""Run the Windows entry point from outside, with no server modules available."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

AK = Path(__file__).resolve().parents[1] / (os.environ.get("AK_BIN") or "bin/ak")
WINDOWS = """
import runpy, subprocess, sys
sys.platform = "win32"
sys.modules.update(dict.fromkeys("fcntl termios tty pty pwd grp resource".split()))
runpy.run_path(sys.argv.pop(1), run_name="__main__")
"""


class WindowsClient(unittest.TestCase):
    def test_windows_entry_point(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        env = dict(os.environ, HOME=home, USERPROFILE=home, PATH="")
        def ak(*args):
            return subprocess.run([sys.executable, "-I", "-c", WINDOWS, AK, *args], env=env,
                                  cwd=home, capture_output=True, text=True, timeout=30)
        self.assertIn("install.ps1 --client ALIAS", ak().stderr)
        server = Path(home, ".agentkit/state/server")
        server.parent.mkdir(parents=True)
        server.write_bytes(b"-oX\n")
        self.assertEqual(ak("--dry-run").returncode, 2)
        server.write_bytes(b" acme-vm\r\n")
        for prefix in ([], ["attach"]):
            done = ak(*prefix, "--dry-run")
            self.assertEqual((done.returncode, done.stdout), (0, "would run ssh -t acme-vm ak --client\n"))
            self.assertEqual(ak(*prefix, "--help").returncode, 0)
            self.assertEqual(ak(*prefix, "--unknown").returncode, 2)
        for args in ("run", "run --help", "run -- --help", "watch", "orch", "browser"):
            done = ak(*args.split())
            self.assertEqual((done.returncode, done.stdout, len(done.stderr.splitlines())), (2, "", 1))
            self.assertIn("WSL2", done.stderr)


if __name__ == "__main__":
    unittest.main()
