"""A first server install as root stops at its first line, having written nothing; an update goes on.

A fresh rented box logs one in as root, often with no sudo for apt-get, and as root Claude Code
refuses the --dangerously-skip-permissions a seat starts with.  So a server install where `id -u`
says 0 and HOME holds no .agentkit says on stderr that ak installs as a user with sudo, how to
make one, and exits 1, HOME as empty as it was.  A root HOME holding .agentkit is an update and
goes on past that line, as any other account's install does.  Black-box: install.sh of the
checkout `AK_BIN` names runs from outside in an empty HOME that is the account's own
(tests/fixtures/installer.py), on Linux with an apt-get, with a fake `id`.
"""

import shutil
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

REFUSED = ("install.sh: ak installs as a user with sudo, not as root; make one"
           " (adduser NAME && usermod -aG sudo NAME), log in as it and run this again\n")
# installer.ID's account, whose `id -u` is `uid`
ID = '#!/bin/sh\ncase "$1" in -un) exit 0 ;; -u) echo {uid}; exit 0 ;; esac\nexec /usr/bin/id "$@"\n'


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class Root(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)                 # its apt-get a program, as Debian's is
        installer.own_home(home)
        shutil.rmtree(home.path)
        home.path.mkdir()

    def install(self, uid):
        self.home.fake("id", ID.format(uid=uid))
        return installer.run(self.home)

    def test_a_first_install_as_root_is_refused_with_home_untouched(self):
        done = self.install(0)
        self.assertEqual((done.code, done.out, done.err), (1, "", REFUSED))
        self.assertEqual(list(self.home.path.iterdir()), [])

    def test_an_update_as_root_goes_on_past_that_line(self):
        (self.home.path / ".agentkit").mkdir()
        done = self.install(0)
        self.assertNotIn(REFUSED, done.err)
        self.assertTrue((self.home.path / ".agentkit" / "config.toml").is_file(), done.out + done.err)

    def test_so_does_a_first_install_as_any_other_account(self):
        done = self.install(1000)
        self.assertNotIn(REFUSED, done.err)
        self.assertTrue((self.home.path / ".agentkit" / "config.toml").is_file(), done.out + done.err)


if __name__ == "__main__":
    unittest.main()
