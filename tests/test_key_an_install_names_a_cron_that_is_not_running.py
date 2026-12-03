"""A Linux server install whose crontab holds the tick says so only where a cron runs it.

In a container, and under WSL2 without systemd, the cron package installs and nothing starts it,
so the tick in the crontab never runs.  Whether a `cron` or `crond` runs is read from the `status`
file of each numbered folder of `AK_PROC`: with neither, the install's `server:` line gives way
to a note saying how to start cron, and the tick is written all the same.  Black-box: install.sh
of the checkout `AK_BIN` names, run as tests/test_key_install_cron.py runs it.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

NOTE = ("note: cron is not running here, so nothing runs ak watch; start it "
        "(sudo service cron start) and have it start with this machine\n")
WRITTEN = "server: ak watch runs every three minutes from cron\n"
THERE = "server: the ak watch cron is already installed\n"
# no cron running among them: a name holding a line `cron`, which Linux escapes, a folder that is
# not a process's, a `Cron`, which the installs' bash, told to match case blind, still tells apart,
# and a `cron` that has exited and that its parent has not reaped yet
HOST = {folder: f"Name:\t{name}\nState:\t{state}\n" for folder, name, state in (
    ("1", "systemd", "S (sleeping)"), ("2", "anacron", "S (sleeping)"),
    ("3", "worker\\ncron", "S (sleeping)"), ("4-old", "cron", "S (sleeping)"),
    ("5", "Cron", "S (sleeping)"), ("6", "cron", "Z (zombie)"))}


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class Cron(unittest.TestCase):
    def installs(self, running={}):
        """A server install writing the tick, then one finding it, on HOST running `running` too."""
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        proc = home.root / "proc"
        for folder, status in {**HOST, **running}.items():
            (proc / folder).mkdir(parents=True)
            (proc / folder / "status").write_text(status)
        home.env.update(AK_PROC=str(proc), BASHOPTS="nocasematch")
        done = installer.run(home, "--server"), installer.run(home)
        for each in done:
            self.assertEqual(each.code, 0 if running else 1, each.out + each.err)
        self.assertTrue((home.root / "crontab").read_text().endswith(" # agentkit watch\n"))
        return done

    def test_with_no_cron_running_a_note_says_how_to_start_it_in_place_of_the_server_line(self):
        for done in self.installs():
            self.assertIn(NOTE, done.err)
            for line in (WRITTEN, THERE):
                self.assertNotIn(line, done.out + done.err)

    def test_with_cron_running_the_server_line_is_said_and_no_note(self):
        for name in ("cron", "crond"):
            with self.subTest(name):
                written, there = self.installs({"9": f"Name:\t{name}\nState:\tS (sleeping)\n"})
                self.assertIn(WRITTEN, written.out)
                self.assertIn(THERE, there.out)
                for done in (written, there):
                    self.assertNotIn(NOTE, done.err)


if __name__ == "__main__":
    unittest.main()
