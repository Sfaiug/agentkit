"""An OpenCode launch creates latest/tui where no channel tui folder exists yet."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ADAPTER = str(Path(__file__).resolve().parents[1] / "adapters/opencode.sh")
NOTE = "opencode/latest/tui/go-upsell.json"


class FirstOpenCodeSeat(unittest.TestCase):
    def _home(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        binary = root / "home/.opencode/bin/opencode"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        (root / "rules.md").write_text("Follow the owner's task.\n")
        return root, root / "home", {"HOME": str(root / "home"), "PATH": "/usr/bin:/bin",
                                     "AGENTKIT_RULEBOOK": str(root / "rules.md"), "LC_ALL": "C"}

    def _launch(self, env):
        proc = subprocess.run([ADAPTER, "interactive", "acme/flash", "high"],
                              env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def test_creates_latest_note_when_state_folder_is_absent_or_empty(self):
        for make_empty in (False, True):
            with self.subTest(empty_opencode=make_empty):
                _, home, env = self._home()
                if make_empty:
                    (home / ".local/state/opencode").mkdir(parents=True)
                first = self._launch(env)
                self.assertTrue(first.stdout.strip())
                self.assertEqual(json.loads((home / ".local/state" / NOTE).read_text()), {"dontShow": True})
                self.assertEqual(first.stdout, self._launch(env).stdout)

    def test_xdg_state_home_receives_the_note_and_default_state_stays_absent(self):
        root, home, env = self._home()
        (xdg := root / "custom state").mkdir()
        self._launch({**env, "XDG_STATE_HOME": str(xdg)})
        self.assertEqual(json.loads((xdg / NOTE).read_text()), {"dontShow": True})
        self.assertFalse((home / ".local/state").exists())

    def test_existing_other_channel_creates_no_latest_folder(self):
        _, home, env = self._home()
        (dev_tui := home / ".local/state/opencode/dev/tui").mkdir(parents=True)
        self._launch(env)
        self.assertFalse((home / ".local/state/opencode/latest").exists())
        self.assertEqual(json.loads((dev_tui / "go-upsell.json").read_text()), {"dontShow": True})

    @unittest.skipIf(os.geteuid() == 0, "root writes a folder whatever its mode")
    def test_unwritable_xdg_state_home_does_not_fail_launch(self):
        root, _, env = self._home()
        baseline = self._launch(env).stdout
        (locked := root / "locked").mkdir()
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        proc = self._launch({**env, "XDG_STATE_HOME": str(locked)})
        self.assertEqual((proc.stdout, proc.stderr), (baseline, ""))
        self.assertFalse((locked / "opencode").exists())


if __name__ == "__main__":
    unittest.main()
