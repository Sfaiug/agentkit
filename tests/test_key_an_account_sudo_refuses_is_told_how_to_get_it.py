"""A first server install on a terminal asks sudo once and tells a refused account how to get it.

On a first server install (`! -e $AK`, non-root, not sandbox) from a terminal, install.sh runs
`sudo -n true` then `sudo -v` once before writing anything; if `-v` fails it exits 1 leaving HOME
empty and says how to add the account to sudo; otherwise, with no terminal, or on update, it goes on.
"""

import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home

ID = '#!/bin/sh\ncase "$1" in -un) printf "%s\\n" {acct} ;; -u) echo 1000 ;; *) exec /usr/bin/id "$@" ;; esac\n'
REFUSED = (lambda p, s, os=__import__("os"): (
    "install.sh: ak needs sudo to install packages, and sudo did not let acme in.\n"
    "If the password was right, add acme to the sudo group with root's password:\n"
    "  su -l -c 'usermod -aG sudo acme'\n"
    "or from an account that has sudo:\n"
    "  sudo usermod -aG sudo acme\n"
    "then log out and in again, and run this again:\n  "
    + ("bash " if p.exists() and not os.access(p, os.X_OK) else "")
    + (__import__("subprocess").check_output(["bash", "-c", 'LC_ALL=C; printf "%q" "$1"', "_", s], text=True) if "\n" in s
       else s if s and all(c.isascii() and (c.isalnum() or c in "_@:,./-") for c in s)
       else "'" + s.replace("'", "'\\''") + "'") + " --server\n"
))(installer.INSTALL, str(installer.INSTALL))


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class SudoRefused(unittest.TestCase):
    def fresh(self, sudo_body, *, acct="acme", update=False):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home, 1000)
        home.fake("id", ID.format(acct=shlex.quote(acct)))
        home.refuse("sudo", LOG + sudo_body)
        shutil.rmtree(home.path)
        (home.path / ".agentkit" if update else home.path).mkdir(parents=True)
        passwd = home.root / "passwd"
        passwd.write_text(f"{acct}:x:1000:1000::{home.path}:/bin/sh\n")
        return home, ["bwrap", "--dev-bind", "/", "/", "--ro-bind", str(passwd), "/etc/passwd",
                      "--", "bash", str(installer.INSTALL), "--server"]

    def run_pty(self, home, cmd, *, stop_on=None, timeout=30.0):
        master, slave = os.openpty()
        proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=subprocess.PIPE,
                                cwd=home.path, env=home.env, start_new_session=True)
        os.close(slave)
        out, err = bytearray(), bytearray()
        fds, deadline, stopped = {master: out, proc.stderr.fileno(): err}, time.monotonic() + timeout, False
        try:
            while fds and time.monotonic() < deadline:
                ready, _, _ = select.select(list(fds), [], [], 0.05)
                for fd in ready:
                    try:
                        chunk = os.read(fd, 65536)
                    except OSError:
                        chunk = b""
                    fds[fd].extend(chunk) if chunk else fds.pop(fd, None)
                stopped = bool(stop_on and stop_on.encode() in out)
                if stopped or (proc.poll() is not None and not ready):
                    break
            self.assertFalse(not stopped and fds and time.monotonic() >= deadline,
                             f"install.sh timed out:\n{out.decode('utf-8', 'replace')}")
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            rc = proc.wait(timeout=10)
            os.close(master)
            proc.stderr.close()
        return (None if stopped else rc), out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    def test_refused_sudo_exits_1_with_guidance_and_leaves_home_empty(self):
        home, cmd = self.fresh(
            'if [ "$*" = "-n true" ]; then echo "sudo: a password is required" >&2; fi\nexit 1\n')
        rc, out, err = self.run_pty(home, cmd, stop_on="install mode: server")
        self.assertEqual((rc, out, err), (1, "", REFUSED))
        self.assertEqual(list(home.path.iterdir()), [])
        self.assertEqual(home.calls("sudo"), [["-n", "true"], ["-v"]])
        home, cmd = self.fresh("exit 1\n", acct="acme$lab")
        rc, _, err = self.run_pty(home, cmd, stop_on="install mode: server")
        self.assertEqual(rc, 1)
        self.assertIn("  su -l -c 'usermod -aG sudo '\\''acme$lab'\\'''\n", err)
        self.assertIn("  sudo usermod -aG sudo 'acme$lab'\n", err)

    def test_sudo_v_succeeding_goes_on_once_before_apt_get(self):
        home, cmd = self.fresh('[ "$*" = "-v" ] && exit 0\nexit 1\n')
        home.env["BASH_FUNC_sudo%%"] = '() { command sudo -E "$@"; }'
        _, out, err = self.run_pty(home, cmd, stop_on="install mode: server")
        self.assertIn("install mode: server", out, err)
        calls = home.calls("sudo")
        self.assertEqual(calls[:2], [["-n", "true"], ["-v"]], calls)
        self.assertEqual(calls.count(["-v"]), 1, calls)
        self.assertEqual(home.calls("apt-get"), [])

    def test_passwordless_sudo_and_updates_go_on_and_never_call_v(self):
        for label, body, update in (("passwordless", '[ "$*" = "-n true" ] && exit 0\nexit 1\n', False),
                                    ("update", "exit 1\n", True)):
            with self.subTest(label):
                home, cmd = self.fresh(body, update=update)
                _, out, err = self.run_pty(home, cmd, stop_on="install mode: server")
                self.assertIn("install mode: server", out, err)
                self.assertNotIn(["-v"], home.calls("sudo"))

    def test_no_terminal_with_sudo_failing_goes_on_and_never_calls_v(self):
        home, cmd = self.fresh("exit 1\n")
        done = home.run(*cmd)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("install mode: server", done.out)
        self.assertNotIn(["-v"], home.calls("sudo"))


if __name__ == "__main__":
    unittest.main()
