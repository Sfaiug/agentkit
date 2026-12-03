"""A Linux server install whose crontab holds the tick starts cron when none is running.

Where `cron_runs` finds neither `cron` nor `crond` under `AK_PROC`, install.sh calls
`sudo service cron start` and waits briefly for cron to appear.  Once it does, the install prints
its `server:` line instead of the "cron is not running" note, and when `AK_RUN_SYSTEMD`
(/run/systemd/system) is missing it also notes that cron must be started after each restart.
Black-box: install.sh of the checkout `AK_BIN` names, run as
tests/test_key_an_install_names_a_cron_that_is_not_running.py runs it.
"""

import shlex
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home
from test_key_an_install_names_a_cron_that_is_not_running import HOST, NOTE, THERE, WRITTEN

RESTART = ("note: nothing starts cron when this machine starts, so `sudo service cron start` "
           "is needed after each restart\n")
# Allow only `service` through fake sudo so the install cannot touch host files under /etc.
SUDO = LOG + '[ "$1" = -n ] && shift\n[ "$1" = service ] && exec "$@"\nexit 1\n'
SERVICE = LOG + '[ "$1 $2" = "cron start" ] && {action}\n'
# {cron} in an action: the status of a cron that has started, as Linux tells it
RUNNING = "Name:\tcron\nState:\tS (sleeping)\n"


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class StartCron(unittest.TestCase):
    def setup_home(self, action, *, systemd):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        proc, run_systemd = home.root / "proc", home.root / "run-systemd"
        for folder, status in HOST.items():
            (proc / folder).mkdir(parents=True)
            (proc / folder / "status").write_text(status)
        if systemd:
            run_systemd.mkdir()
        home.refuse("sudo", SUDO)
        home.refuse("service", SERVICE, action=action.format(pid=shlex.quote(str(proc / "9")),
                                                             cron=shlex.quote(RUNNING)))
        home.env.update(AK_PROC=str(proc), AK_RUN_SYSTEMD=str(run_systemd),
                        BASHOPTS="nocasematch")
        return home

    def run_install(self, home, *args, code=0):
        done = installer.run(home, *args)
        self.assertEqual(done.code, code, done.out + done.err)
        self.assertTrue((home.root / "crontab").read_text().endswith(" # agentkit watch\n"))
        return done

    def assert_started_once_via_sudo(self, home):
        self.assertEqual(home.calls("service"), [["cron", "start"]])
        sudo_calls = [c for c in home.calls("sudo") if c[-3:] == ["service", "cron", "start"]]
        self.assertEqual(len(sudo_calls), 1, home.calls("sudo"))

    def test_starts_cron_immediately_with_systemd_and_skips_restart_note(self):
        home = self.setup_home("(mkdir -p {pid} && printf %s {cron} >{pid}/status)", systemd=True)
        written, there = self.run_install(home, "--server"), self.run_install(home)
        self.assert_started_once_via_sudo(home)
        self.assertIn(WRITTEN, written.out)
        self.assertIn(THERE, there.out)
        for done in (written, there):
            self.assertNotIn(NOTE, done.err)
            self.assertNotIn(RESTART, done.err)

    def test_waits_for_delayed_cron_and_notes_restart_without_systemd(self):
        delayed = ("((sleep 0.2; mkdir -p {pid}; printf %s {cron} >{pid}/tmp "
                   "&& mv {pid}/tmp {pid}/status) </dev/null >/dev/null 2>&1 &)")
        home = self.setup_home(delayed, systemd=False)
        written, there = self.run_install(home, "--server"), self.run_install(home)
        self.assert_started_once_via_sudo(home)
        self.assertIn(WRITTEN, written.out)
        self.assertIn(RESTART, written.err)
        self.assertIn(THERE, there.out)
        self.assertNotIn(RESTART, there.err)
        for done in (written, there):
            self.assertNotIn(NOTE, done.err)

    def test_reports_running_cron_even_when_service_exits_nonzero(self):
        home = self.setup_home("(mkdir -p {pid} && printf %s {cron} >{pid}/status; exit 1)",
                               systemd=False)
        done = self.run_install(home, "--server")
        self.assert_started_once_via_sudo(home)
        self.assertIn(WRITTEN, done.out)
        self.assertNotIn(NOTE, done.err)
        self.assertIn(RESTART, done.err)

    def test_when_service_does_not_start_cron_prints_today_s_note(self):
        home = self.setup_home(":", systemd=False)
        done = self.run_install(home, "--server", code=1)
        self.assert_started_once_via_sudo(home)
        self.assertIn(NOTE, done.err)
        self.assertNotIn(RESTART, done.err)
        for line in (WRITTEN, THERE):
            self.assertNotIn(line, done.out + done.err)


if __name__ == "__main__":
    unittest.main()
