"""An install whose python3 is older than 3.11 asks apt-get only for a newer Python apt lists.

apt-get reads a name no package has as a pattern: on Ubuntu 20.04 `python3.12` matches
`postgresql-plpython3-12`, and an install put PostgreSQL 12 on the machine before it stopped for
want of a Python.  So install.sh asks apt-get for python3.13, python3.12 or python3.11 only where
`apt-cache pkgnames NAME` prints that very name, and for none apt does not list.
Black-box: install.sh of the checkout `AK_BIN` names runs a server install in a Home made the
account's own by tests/fixtures/installer.py, no Python 3.11+ on its PATH but a python3 3.10, its
`sudo` running what it is given, its `apt-get` and `apt-cache` logging their calls, apt-cache
printing each name it lists beginning with the one asked, as pkgnames does.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home
from test_install_needs_sudo_and_python import OLD_PYTHON, PYTHONS, run_without_fallback_python

SUDO = '#!/bin/sh\n[ "$1" = -E ] && shift\nexec "$@"\n'
APT_CACHE = LOG + 'for name in {listed}; do case $name in "$2"*) echo "$name" ;; esac; done\n'
NEWER = ("python3.13", "python3.12", "python3.11")


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class AsksAptOnlyForAPythonItHas(unittest.TestCase):
    def install(self, *listed):
        """The newer Pythons apt-get is asked for where apt lists `listed`, and the install."""
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        installer.without(home, *PYTHONS)
        home.fake("python3", OLD_PYTHON)
        home.fake("sudo", SUDO)
        home.refuse("apt-get", LOG + "exit 0\n")
        home.refuse("apt-cache", APT_CACHE, listed=" ".join(listed))
        done = run_without_fallback_python(home, "--server")
        return [call[-1] for call in home.calls("apt-get") if call[-1] in NEWER], done

    def test_where_apt_lists_only_python3_11_apt_get_is_asked_for_it_alone(self):
        asked, done = self.install("python3.11", "python3.11-venv", "python3.12-acme")
        self.assertEqual(asked, ["python3.11"], done.out + done.err)

    def test_where_apt_lists_none_apt_get_is_asked_for_none_and_the_install_stops(self):
        asked, done = self.install("python3.12-acme", "python3.13-acme")
        self.assertEqual(asked, [], done.out + done.err)
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn("install.sh: ak needs python 3.11 or newer", done.err)


if __name__ == "__main__":
    unittest.main()
