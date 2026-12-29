"""Paste README's line on a Debian machine with no git. Only the package commands need sudo.
When sudo cannot help, paste the recovery command on root's login PATH, where usermod lives
and id names root. The command must still add the original account to the sudo group.
"""

import json, shlex, shutil, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from test_a_new_install_starts_at_what_passed import install_line, serve_get_sh

BASH, PY = shutil.which("bash") or "/bin/bash", shlex.quote(sys.executable)
LOG = ("import json, os, pathlib, shutil, sys; "
       "pathlib.Path({log!r}).open('a').write(json.dumps([{name!r}, *sys.argv[1:]]) + '\\n')")
ACCOUNT = "acme's $lab"


def fake(path, name, log, body=""):
    code = LOG.format(log=str(log), name=name) + (f"\n{body}\n" if body else "\n")
    path.write_text(f"#!/bin/sh\nexec {PY} -c {shlex.quote(code)} " + '"$@"\n')
    path.chmod(0o755)


class InstallLineGetsGit(unittest.TestCase):
    def run_line(self, pasted=None, *, has_git=False, apt_fail=None, uid=1000, has_sudo=True):
        home = self.enterContext(Home())
        serve_get_sh(home)
        fake_bin = home.bin
        sbin, log, staged_git, staged_sh = (home.root / name for name in (
            "sbin", "events.log", "git", "install.sh"))
        sbin.mkdir()
        home.env.update(PATH=str(fake_bin), USER=ACCOUNT, FAKE_UID=str(uid))
        for tool in ("sh", "grep", "mkdir", "mktemp", "mv", "rmdir", "rm"):
            (fake_bin / tool).symlink_to(shutil.which(tool))
        home.fake("uname", "#!/bin/sh\necho Linux\n")
        home.fake("id", '#!/bin/sh\ncase "$1" in -u) echo "$FAKE_UID" ;; *) echo "$USER" ;; esac\n')
        fake(staged_sh, "install.sh", log)
        fake(staged_git, "git", log, (
            "if sys.argv[1] == 'ls-remote': print('oid refs/heads/main')\n"
            "if sys.argv[1] == 'clone': (pathlib.Path(sys.argv[-1]) / '.git').mkdir(parents=True)\n"
            "if sys.argv[1] == 'checkout-index':\n"
            "  d = pathlib.Path(sys.argv[-1].removeprefix('--prefix='))\n"
            f"  shutil.copy2({str(staged_sh)!r}, d / 'install.sh')"))
        if uid and has_sudo:
            fake(fake_bin / "sudo", "sudo", log, "os.execvp(sys.argv[1], sys.argv[1:])")
        fake(fake_bin / "su", "su", log, (
            "if sys.argv[1:3] != ['-l', '-c']: sys.exit(1)\n"
            f"os.environ.update(PATH={str(sbin)!r} + ':' + os.environ['PATH'], USER='root', FAKE_UID='0')\n"
            f"os.execv({BASH!r}, ['bash', '-c', sys.argv[3]])"))
        fake(sbin / "usermod", "usermod", log)
        fake(fake_bin / "apt-get", "apt-get", log, (
            f"if sys.argv[1:2] == [{apt_fail!r}]: sys.exit(1)\n"
            f"if sys.argv[-1] == 'git': shutil.copy2({str(staged_git)!r}, {str(fake_bin / 'git')!r})\n"
            "elif sys.argv[1:] != ['update']: sys.exit(2)"))
        if has_git:
            shutil.copy2(staged_git, fake_bin / "git")
        done = home.run(BASH, "-c", pasted or install_line())
        return done, home.path, ([json.loads(r) for r in log.read_text().splitlines()] if log.exists() else [])

    def assert_installed(self, calls, home):
        self.assertFalse(any(c[0] in ("su", "sudo") for c in calls), calls)
        self.assertEqual(len([c for c in calls if c[:2] == ["git", "clone"]]), 1)
        self.assertEqual(list(home.glob("agentkit*")), [home / "agentkit"])     # and nothing beside it
        self.assertEqual(calls[-1], ["install.sh"])

    def test_missing_git_runs_apt_get_then_clones_and_installs(self):
        done, home, calls = self.run_line()
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(calls[:4], [["sudo", "apt-get", "update"], ["apt-get", "update"],
                                     ["sudo", "apt-get", "install", "-y", "git"], ["apt-get", "install", "-y", "git"]])
        self.assert_installed(calls[4:], home)

    def test_as_root_with_no_sudo_apt_get_runs_by_itself_then_clones_and_installs(self):
        done, home, calls = self.run_line(uid=0)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(calls[:2], [["apt-get", "update"], ["apt-get", "install", "-y", "git"]])
        self.assert_installed(calls[2:], home)

    def assert_recovery(self, done):
        self.assertEqual((done.code, done.out), (1, ""), done.err)
        why, command, retry, line = done.err.splitlines()[-4:]
        self.assertEqual(why, "Git is missing and sudo cannot install it. With root's password, run:")
        self.assertTrue(command.startswith("  su -l -c "), command)
        self.assertEqual(retry, "then log out and in again, and run:")
        self.assertEqual(line, "  " + install_line())
        ran, _, calls = self.run_line(command, has_sudo=False)
        self.assertEqual((ran.code, calls[1:]), (0, [
            ["apt-get", "update"], ["apt-get", "install", "-y", "sudo", "git"],
            ["usermod", "-aG", "sudo", "--", ACCOUNT]]), ran.err)

    def test_an_account_with_neither_git_nor_sudo_is_told_how_to_get_git_and_nothing_runs(self):
        done, home, calls = self.run_line(has_sudo=False)
        self.assertEqual(calls, [], done.err)
        self.assertFalse((home / "agentkit").exists())
        self.assert_recovery(done)

    def test_failed_apt_get_does_not_clone_and_exits_nonzero(self):
        for fail in ("update", "install"):
            with self.subTest(fail):
                done, home, calls = self.run_line(apt_fail=fail)
                self.assert_recovery(done)
                self.assertFalse((home / "agentkit").exists())
                self.assertIn(["sudo", "apt-get", "update"], calls)
                self.assertEqual(["sudo", "apt-get", "install", "-y", "git"] in calls, fail == "install")
                self.assertFalse(any(c[0] in ("git", "install.sh") for c in calls), calls)

    def test_present_git_skips_sudo_and_apt_get_and_installs(self):
        done, home, calls = self.run_line(has_git=True)
        self.assertEqual((done.code, done.out), (0, ""), done.err)
        self.assertFalse(any(c[0] == "apt-get" for c in calls), calls)
        self.assert_installed(calls, home)


if __name__ == "__main__":
    unittest.main()
