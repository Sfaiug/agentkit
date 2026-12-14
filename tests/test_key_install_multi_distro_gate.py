"""A server install on Fedora, Arch or openSUSE goes on past the system gate, and a first one there
as root, without sudo, or on a terminal where sudo refuses the account says what root pastes on
that system: its package manager installs sudo and the account joins `wheel`.  Stock Arch and
openSUSE leave %wheel commented out in /etc/sudoers, and openSUSE may lack the group and asks
root's password, so there the paste also makes the group and turns it on, with the account's own
password, in /etc/sudoers.d/wheel, linking it whole only where nothing is and going on only past
a regular file.  README's line gets git with apt-get, so root there is told ak's site's line.
Black-box: install.sh of the checkout `AK_BIN` names runs from outside in an empty HOME that is
the account's own (tests/fixtures/installer.py), on Linux with only that package manager.
"""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

MANAGERS = ("apt-get", "dnf", "pacman", "zypper")
GET_SUDO = {"dnf": "dnf install -y sudo && ",
            "pacman": "pacman -Syu --noconfirm --needed sudo && ",
            "zypper": "zypper --non-interactive install sudo && "}
DROP_IN = "/etc/sudoers.d/wheel"
TURN_ON = (f"t=$(mktemp {DROP_IN}.XXXXXX) && {{ printf '%s\\n'"
           f" 'Defaults:%wheel !targetpw' '%wheel ALL=(ALL:ALL) ALL' | install -m 0440 -T /dev/stdin $t"
           f" && ln -T $t {DROP_IN} 2>/dev/null; rm -f $t; }} && [ ! -L {DROP_IN} ] && [ -f {DROP_IN} ] && ")
WHEEL = {"dnf": "", "pacman": "groupadd -f wheel && " + TURN_ON,
         "zypper": "groupadd -f wheel && " + TURN_ON}


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class MultiDistro(unittest.TestCase):
    def fresh(self, manager, uid=os.getuid() or 1000, *gone):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home, uid)
        installer.without(home, *MANAGERS, *gone)
        home.refuse(manager)
        shutil.rmtree(home.path)
        home.path.mkdir()
        return home

    def refused(self, home, *, tty=False):
        if not tty:
            done = installer.run(home)
            self.assertEqual((done.code, done.out), (1, ""), done.err)
            self.assertEqual(list(home.path.iterdir()), [])
            return done.err.splitlines()
        primary, secondary = os.openpty()
        self.addCleanup(os.close, primary)
        with open(secondary, "rb") as term:
            done = subprocess.run(["bash", str(installer.INSTALL)], stdin=term, stdout=term,
                                  stderr=subprocess.PIPE, text=True, env=home.env, cwd=home.path,
                                  timeout=120)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(list(home.path.iterdir()), [])
        return done.stderr.splitlines()

    def test_each_goes_on_past_the_gate(self):
        for manager in GET_SUDO:
            with self.subTest(manager):
                done = installer.run(self.fresh(manager))
                self.assertIn("install mode: server", done.out, done.err)

    def test_a_first_install_as_root_is_told_that_system_s_commands(self):
        for manager in GET_SUDO:
            with self.subTest(manager):
                self.assertEqual(self.refused(self.fresh(manager, 0, "sudo")), [
                    "install.sh: ak installs as a user with sudo, not as root; make one and become it:",
                    f"  {GET_SUDO[manager]}{WHEEL[manager]}useradd -m -s /bin/bash -G wheel ak"
                    " && passwd ak && su - ak",
                    "then, as it, paste ak's install line:",
                    "  curl -fsSL https://agorsy.com/install | sh"])

    def test_an_account_without_sudo_is_told_that_system_s_commands(self):
        for manager in GET_SUDO:
            with self.subTest(manager):
                said = self.refused(self.fresh(manager, 1000, "sudo"))
                self.assertEqual(shlex.split(said[1]), [
                    "su", "-l", "-c", f"{GET_SUDO[manager]}{WHEEL[manager]}usermod -aG wheel ''"])

    def test_an_account_sudo_refuses_is_told_that_system_s_commands(self):
        for manager in GET_SUDO:
            with self.subTest(manager):
                home = self.fresh(manager, 1000)
                home.fake("sudo", "#!/bin/sh\nexit 1\n")
                said = self.refused(home, tty=True)
                grant = f"{WHEEL[manager]}usermod -aG wheel ''"
                self.assertIn("the wheel group", said[1])
                self.assertEqual(shlex.split(said[2]), ["su", "-l", "-c", grant])
                self.assertEqual(shlex.split(said[4]), ["sudo", "sh", "-c", grant] if WHEEL[manager]
                                 else ["sudo", "usermod", "-aG", "wheel", ""])

    def test_the_drop_in_goes_only_where_nothing_is_and_only_a_regular_file_goes_on(self):
        with tempfile.TemporaryDirectory() as folder:
            at, target, admin = Path(folder, "wheel"), Path(folder, "target"), Path(folder, "admin")
            target.write_text("kept\n")
            admin.write_text("%wheel ALL=(root) /usr/bin/systemctl status\n")
            turn_on = TURN_ON.replace(DROP_IN, str(at)) + "true"
            # what appears after the check, just before the drop-in is linked into place
            def late(make):
                return f"ln() {{ {make}; command ln \"$@\"; }}; "
            for label, make, goes_on, hook in (
                    ("absent", lambda: None, True, ""), ("absent under noclobber", lambda: None, True, "set -C; "),
                    ("regular", lambda: shutil.copy(admin, at), True, ""),
                    ("symlink", lambda: at.symlink_to(target), False, ""), ("directory", at.mkdir, False, ""),
                    ("regular after the check", lambda: None, True, late(f"cp {admin} {at}")),
                    ("directory after the check", lambda: None, False, late(f"mkdir {at}")),
                    ("a failed write", lambda: None, False, "trap '' XFSZ; ulimit -f 0; ")):
                with self.subTest(label):
                    make()
                    ran = subprocess.run(["sh", "-c", hook + turn_on], capture_output=True)
                    self.assertEqual(ran.returncode == 0, goes_on, ran.stderr)
                    self.assertEqual(list(Path(folder).glob("wheel.*")), [])
                    if label.startswith("absent"):
                        self.assertEqual(at.read_text(),
                                         "Defaults:%wheel !targetpw\n%wheel ALL=(ALL:ALL) ALL\n")
                        self.assertEqual(at.stat().st_mode & 0o777, 0o440)
                    elif label.startswith("regular"):
                        self.assertEqual(at.read_text(), admin.read_text())
                    elif label == "a failed write":
                        self.assertFalse(os.path.lexists(at))
                    else:
                        self.assertEqual(target.read_text(), "kept\n")
                        self.assertTrue(at.is_symlink() or at.is_dir() and not any(at.iterdir()))
                    shutil.rmtree(at) if at.is_dir() and not at.is_symlink() else at.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
