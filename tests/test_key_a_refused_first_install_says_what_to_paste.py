"""A refused first server install says what to paste to carry it on, and pasted, it does.

As root, install.sh refuses and prints a command that makes an account `ak` with sudo, getting
sudo first where none is on the install's PATH, and becomes it; then README.md's install line,
which clones a checkout of that account's own.  As an account without sudo, it prints a root
login's `su -l -c` getting sudo and adding the account, as `id -un` names it, to the sudo group;
then this install again.  Black-box: the real install.sh of the checkout `AK_BIN` names runs
with no terminal (tests/fixtures/installer.py); what it printed indented is pasted, the first
line run by bash from another folder on a PATH of fakes of apt-get, useradd, passwd, usermod and
su that record each call.  They sit where Debian keeps them, useradd and usermod in an sbin only
root's PATH holds; su runs a `-c` string with bash on the caller's PATH, or on root's after `-l`,
as util-linux su does.  The account `acme` is made real by a passwd of bwrap's, so its HOME is
its own and the install no sandbox.
"""

import json
import os
import shlex
import shutil
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

BASH = shutil.which("bash")
INSTALL_LINE, = [line for line in (installer.CHECKOUT / "README.md").read_text().splitlines()
                 if "git clone" in line and "install.sh" in line]
FAKE = ("#!/bin/sh\n{python} -c 'import json, sys; print(json.dumps(sys.argv[1:]))'"
        ' "${{0##*/}}" "$@" >>{log}\n')
FAKES = {"bin": ("apt-get", "passwd", "su"), "sbin": ("useradd", "usermod")}
SU = '[ "$1" != -l ] || {{ PATH={root}; shift; }}\n[ "$1" != -c ] || exec {bash} -c "$2"\n'
ID = ('#!/bin/sh\ncase "$1" in -un) printf "%s\\n" {acct} ;; -u) echo 1000 ;;'
      ' *) exec /usr/bin/id "$@" ;; esac\n')
GET_SUDO = [["apt-get", "update"], ["apt-get", "install", "-y", "sudo"]]
BECOME_AK = [["useradd", "-m", "-s", "/bin/bash", "-G", "sudo", "ak"], ["passwd", "ak"],
             ["su", "-", "ak"]]


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class Pasted(unittest.TestCase):
    def account(self, uid, *drop):
        self.home = home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home, uid)
        if drop:
            installer.without(home, *drop)
        shutil.rmtree(home.path)
        home.path.mkdir()
        return home

    def paste(self, done, *path):
        """What the refusal printed indented, its first line run as pasted on `path`'s folders of
        fakes; its calls, the rest."""
        self.assertEqual(done.code, 1, done.out + done.err)
        first, *rest = [line[2:] for line in done.err.splitlines() if line.startswith("  ")]
        fakes, log = self.home.root / "fakes", self.home.root / "pasted.log"
        root = os.pathsep.join(str(fakes / folder) for folder in FAKES)
        for folder, names in FAKES.items():
            (fakes / folder).mkdir(parents=True)
            for name in names:
                script = FAKE.format(python=shlex.quote(sys.executable), log=shlex.quote(str(log)))
                if name == "su":
                    script += SU.format(root=shlex.quote(root), bash=shlex.quote(BASH))
                (fakes / folder / name).write_text(script)
                (fakes / folder / name).chmod(0o755)
        elsewhere = self.home.root / "elsewhere"
        elsewhere.mkdir()
        ran = self.home.run(BASH, "-c", first, cwd=elsewhere,
                            env={"PATH": os.pathsep.join(str(fakes / folder) for folder in path)})
        self.assertEqual(ran.code, 0, first + "\n" + ran.err)
        return [json.loads(line) for line in log.read_text().splitlines()], rest

    def test_root_without_sudo_gets_sudo_makes_ak_with_it_and_pastes_readme_s_line(self):
        calls, rest = self.paste(installer.run(self.account(0, "sudo")), *FAKES)
        self.assertEqual(calls, [*GET_SUDO, *BECOME_AK])
        self.assertEqual(rest, [INSTALL_LINE])

    def test_root_with_sudo_makes_ak_with_it_and_pastes_readme_s_line(self):
        calls, rest = self.paste(installer.run(self.account(0)), *FAKES)
        self.assertEqual(calls, BECOME_AK)
        self.assertEqual(rest, [INSTALL_LINE])

    def test_an_account_without_sudo_gets_it_as_root_joins_its_group_and_installs_again(self):
        for acct in ("acme", "acme$lab", "acme'lab"):
            with self.subTest(acct=acct):
                home = self.account(1000, "sudo")
                home.fake("id", ID.format(acct=shlex.quote(acct)))
                passwd = home.root / "passwd"
                passwd.write_text(f"{acct}:x:1000:1000::{home.path}:/bin/sh\n")
                calls, rest = self.paste(home.run(
                    "bwrap", "--dev-bind", "/", "/", "--ro-bind", str(passwd), "/etc/passwd",
                    "--", "bash", str(installer.INSTALL)), "bin")
                self.assertEqual(calls[0][:-1], ["su", "-l", "-c"])
                self.assertEqual(calls[1:], [*GET_SUDO, ["usermod", "-aG", "sudo", acct]])
                self.assertEqual([shlex.split(line) for line in rest], [[str(installer.INSTALL)]])


if __name__ == "__main__":
    unittest.main()
