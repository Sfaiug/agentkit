"""README.md's install line gets git with apt-get when missing, through sudo or as root by itself, and
skips both otherwise.  Where git cannot be installed, an account with no sudo among them, it says how to
get git and sudo with the root password, and nothing else runs; what it says, pasted, gets both as root
and adds the account to the sudo group.

Black-box: reads the one line of README.md holding `git clone` and `install.sh` (as install.sh
does) from the checkout `AK_BIN` names and runs it with bash in a temporary HOME on a PATH holding
only bash and xargs, which the line and what it says call, and recording fakes of `sudo` (for an
account other than root), `apt-get`, `su` and (when present or installed) `git`; `id` is faked
for the account's uid alone.  su runs a `-c` string with bash, after `-l` on root's PATH, which
alone holds the fake of `usermod`, as util-linux su does, under a passwd of bwrap's that the real
`id` reads.  A fresh rented box logs one in as root, often with no sudo.
"""

import json, shlex, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer

BASH, PY = shutil.which("bash") or "/bin/bash", shlex.quote(sys.executable)
LOG = ("import json, os, pathlib, shutil, sys; "
       "pathlib.Path({log!r}).open('a').write(json.dumps([{name!r}, *sys.argv[1:]]) + '\\n')")


def fake(path, name, log, body=""):
    code = LOG.format(log=str(log), name=name) + (f"\n{body}\n" if body else "\n")
    path.write_text(f"#!/bin/sh\nexec {PY} -c {shlex.quote(code)} " + '"$@"\n')
    path.chmod(0o755)

# What it says names the account by its uid, which every shell reads alike: a shell reading this
# name would make another of it.
ACCOUNT = "acme's $lab"
NO_GIT = ["ak could not install git; if this account cannot use sudo, get both with the root password:",
          '  su -l -c "apt-get update && apt-get install -y git sudo && id -unz +1000 | xargs -0 usermod -aG sudo"',
          "then log out and in again, and paste this line again"]


class InstallLineGetsGit(unittest.TestCase):
    def run_line(self, pasted=None, *, has_git=False, apt_fail=None, uid=1000, has_sudo=True):
        lines = [line for line in (installer.CHECKOUT / "README.md").read_text().splitlines()
                 if "git clone" in line and "install.sh" in line]
        self.assertEqual(len(lines), 1, lines)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        home, fake_bin, sbin, passwd, log, staged_git, staged_sh = (root / name for name in (
            "home", "bin", "sbin", "passwd", "events.log", "git", "install.sh"))
        home.mkdir(); fake_bin.mkdir(); sbin.mkdir(); (fake_bin / "bash").symlink_to(BASH)
        (fake_bin / "xargs").symlink_to(shutil.which("xargs"))
        fake(staged_sh, "install.sh", log)
        fake(staged_git, "git", log, (
            "if sys.argv[1:2] == ['clone']:\n"
            "  d = pathlib.Path(sys.argv[-1]); d.mkdir(parents=True, exist_ok=True)\n"
            f"  shutil.copy2({str(staged_sh)!r}, d / 'install.sh')"))
        if uid and has_sudo:
            fake(fake_bin / "sudo", "sudo", log, "os.execvp(sys.argv[1], sys.argv[1:])")
        (fake_bin / "id").write_text(
            f"#!/bin/sh\ncase \"$1\" in -u) echo {uid} ;; *) exec {shutil.which('id')} \"$@\" ;; esac\n")
        (fake_bin / "id").chmod(0o755)
        # Root's passwd under su: GNU id reads a bare number as a login's name before a uid, so
        # one login here is named as the account's uid.
        passwd.write_text(f"{ACCOUNT}:x:{uid}:{uid}::/:/bin/sh\n{uid}:x:{uid + 1}:{uid + 1}::/:/bin/sh\n")
        box = ["bwrap", "--dev-bind", "/", "/", "--ro-bind", str(passwd), "/etc/passwd", "--", BASH, "-c"]
        fake(fake_bin / "su", "su", log, (
            f"if sys.argv[1] == '-l': os.environ['PATH'] += {':' + str(sbin)!r}; del sys.argv[1]\n"
            f"if sys.argv[1] == '-c': os.execv({shutil.which('bwrap')!r}, [*{box!r}, sys.argv[2]])"))
        fake(sbin / "usermod", "usermod", log)
        fake(fake_bin / "apt-get", "apt-get", log, (
            f"if sys.argv[1:2] == [{apt_fail!r}]: sys.exit(1)\n"
            f"if sys.argv[1:4] == ['install', '-y', 'git']: shutil.copy2({str(staged_git)!r}, {str(fake_bin / 'git')!r})\n"
            "elif sys.argv[1:] != ['update']: sys.exit(2)"))
        if has_git:
            shutil.copy2(staged_git, fake_bin / "git")
        done = subprocess.run([BASH, "-c", pasted or lines[0]], cwd=home, timeout=30,
                              env={"HOME": str(home), "PATH": str(fake_bin)}, capture_output=True, text=True)
        return done, home, ([json.loads(r) for r in log.read_text().splitlines()] if log.exists() else [])

    def test_missing_git_runs_apt_get_then_clones_and_installs(self):
        done, home, calls = self.run_line()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(calls[:4], [["sudo", "apt-get", "update"], ["apt-get", "update"],
                                     ["sudo", "apt-get", "install", "-y", "git"], ["apt-get", "install", "-y", "git"]])
        self.assertEqual((calls[4][:2], calls[4][-1], calls[-1]),
                         (["git", "clone"], str(home / "agentkit"), ["install.sh"]))

    def test_as_root_with_no_sudo_apt_get_runs_by_itself_then_clones_and_installs(self):
        done, home, calls = self.run_line(uid=0)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(calls[:2], [["apt-get", "update"], ["apt-get", "install", "-y", "git"]])
        self.assertEqual((calls[2][:2], calls[2][-1], calls[-1]),
                         (["git", "clone"], str(home / "agentkit"), ["install.sh"]))

    def test_an_account_with_neither_git_nor_sudo_is_told_how_to_get_git_and_nothing_runs(self):
        done, home, calls = self.run_line(has_sudo=False)
        self.assertEqual((done.returncode, done.stdout, calls), (1, "", []), done.stderr)
        self.assertEqual(done.stderr.splitlines()[-3:], NO_GIT)
        self.assertFalse((home / "agentkit").exists())
        done, _, calls = self.run_line(NO_GIT[1], has_sudo=False)
        self.assertEqual((done.returncode, calls[1:]), (0, [
            ["apt-get", "update"], ["apt-get", "install", "-y", "git", "sudo"],
            ["usermod", "-aG", "sudo", ACCOUNT]]), done.stderr)

    def test_failed_apt_get_does_not_clone_and_exits_nonzero(self):
        for fail in ("update", "install"):
            with self.subTest(fail):
                done, home, calls = self.run_line(apt_fail=fail)
                self.assertEqual((done.returncode, done.stderr.splitlines()[-3:]), (1, NO_GIT))
                self.assertFalse((home / "agentkit").exists())
                self.assertIn(["sudo", "apt-get", "update"], calls)
                self.assertEqual(["sudo", "apt-get", "install", "-y", "git"] in calls, fail == "install")
                self.assertFalse(any(c[0] in ("git", "install.sh") for c in calls), calls)

    def test_present_git_skips_sudo_and_apt_get_and_installs(self):
        done, _, calls = self.run_line(has_git=True)
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        self.assertFalse(any(c[0] in ("sudo", "apt-get") for c in calls), calls)
        self.assertEqual((calls[0][:2], calls[-1]), (["git", "clone"], ["install.sh"]))


if __name__ == "__main__":
    unittest.main()
