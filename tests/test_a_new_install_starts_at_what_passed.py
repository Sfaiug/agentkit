"""A new install starts at the version that passed: README.md's install line leaves ~/agentkit
on main, clean, at the commit origin's `live` names, and runs install.sh there once.

Only a host that may push moves `live`, after the turns that tested it were paid; a clone left
at main's newest commit would start on code that passed nowhere yet.  On main, clean, the
checkout is one ak moves on like any install behind main (`update.left_as_is`).  Offline: a
temporary HOME's curl serves get.sh and git rewrites its URL to a throwaway origin whose
`live` is one commit behind its main.
"""

from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

# The fake install.sh records the commit it ran at outside the checkout, so recording changes
# nothing there, and appends, so a second run shows.
INSTALL = '#!/bin/sh\ngit -C "$(dirname "$0")" rev-parse HEAD >>"$HOME/ran"\n'


def install_line():
    line, = (line for line in (installer.CHECKOUT / "README.md").read_text().splitlines()
             if line.startswith("curl "))
    return line


def serve_get_sh(home):
    home.fake("curl", f"#!/bin/sh\nexec /bin/cat {shlex.quote(str(installer.CHECKOUT / 'get.sh'))}\n")
    home.env.update(AK_TTY="", GIT_ALLOW_PROTOCOL="file")


class ANewInstallStartsAtWhatPassed(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        serve_get_sh(self.home)
        self.origin = self.home.root / "origin"
        self.git(self.home.path, "config", "--global", f"url.{self.origin}.insteadOf",
                 "https://agorsy.com/agentkit.git")
        self.origin.mkdir()
        self.git(self.origin, "init", "-q", "-b", "main")
        (self.origin / "install.sh").write_text(INSTALL)
        (self.origin / "install.sh").chmod(0o755)
        self.git(self.origin, "add", "install.sh")
        self.git(self.origin, "commit", "-q", "-m", "acme passed")
        self.git(self.origin, "branch", "live")
        # main's installer differs, so a checkout left with main's files runs or shows it.
        (self.origin / "install.sh").write_text('#!/bin/sh\necho untested >>"$HOME/ran"\n')
        self.git(self.origin, "commit", "-qam", "acme untested")

    def git(self, where, *args):
        done = self.home.run("git", "-C", str(where), *args)
        self.assertEqual(done.code, 0, done.err)
        return done.out.strip()

    def test_the_install_line_runs_install_sh_once_at_live_on_main(self):
        line = self.home.run("sh", "-c", install_line())
        self.assertEqual(line.code, 0, line.err)
        live, checkout = self.git(self.origin, "rev-parse", "live"), self.home.path / "agentkit"
        self.assertEqual((self.home.path / "ran").read_text().split(), [live])
        self.assertEqual(self.git(checkout, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(self.git(checkout, "rev-parse", "origin/live"), live)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), live)
        self.assertEqual(self.git(checkout, "status", "--porcelain", "--untracked-files=all"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
