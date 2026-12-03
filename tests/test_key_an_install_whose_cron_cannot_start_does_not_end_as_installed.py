"""A Linux server install whose cron cannot be started does not end as installed.

Where `service cron start` leaves no `cron` or `crond` under `AK_PROC`, install.sh names cron in
its closing summary with `sudo service cron start`, starting with the machine, and the quoted
command to re-run it; prints no (j) closing lines; keeps an existing `state/server`; and exits 1.
Once cron runs, `state/server` goes, cron leaves the summary, (j) prints and the install exits 0.
"""

import shlex
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_an_install_names_a_cron_that_is_not_running import HOST
from test_key_an_install_whose_cron_is_not_running_starts_it import SERVICE, SUDO
from test_key_install_lists_only_what_is_missing import listed
from test_key_install_says_what_this_machine_is import ANSWER, HOME_LINES


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class CronCannotStart(unittest.TestCase):
    def setup_home(self, action):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        checkout = home.root / "acme's ak"
        script = installer.copy(checkout)
        (checkout / "tools" / "machine.sh").write_text(ANSWER.format(battery=0))
        proc = home.root / "proc"
        for folder, comm in HOST.items():
            (proc / folder).mkdir(parents=True)
            (proc / folder / "comm").write_text(comm)
        home.refuse("sudo", SUDO)
        home.refuse("service", SERVICE, action=action.format(pid=shlex.quote(str(proc / "9"))))
        home.write(".agentkit/state/server", "acme-box\n")
        home.env.update(AK_PROC=str(proc), AK_RUN_SYSTEMD=str(home.root / "run-systemd"),
                        AK_LIMA_CIDATA=str(home.root / "lima-cidata"), BASHOPTS="nocasematch")
        return home, script

    def test_unstartable_cron_exits_1_keeps_server_record_names_rerun_and_skips_home(self):
        home, script = self.setup_home(":")
        record = home.path / ".agentkit/state/server"
        for run_args in (("--server", "--phone-key", "ssh-ed25519 AAAA"), ("--server",)):
            with self.subTest(args=run_args):
                done = home.run("bash", str(script), *run_args)
                self.assertEqual(done.code, 1, done.out + done.err)
                self.assertEqual(record.read_text(), "acme-box\n")
                self.assertTrue((home.root / "crontab").read_text().endswith(" # agentkit watch\n"))
                count, items = listed(done)
                self.assertEqual(count, len(items), done.out)
                [line] = [item for item in items if item.startswith("  cron -- ")]
                self.assertIn("sudo service cron start", line)
                self.assertIn("start with this machine", line)
                rerun = line.split("then run: ", 1)[1]
                self.assertEqual(shlex.split(rerun), [str(script), *run_args], line)
                self.assertNotIn("This machine is ak's home", done.out + done.err)

    def test_once_cron_runs_install_succeeds_removes_server_record_and_prints_home(self):
        home, script = self.setup_home("(mkdir -p {pid} && printf 'cron\\n' >{pid}/comm)")
        done = home.run("bash", str(script), "--server")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertFalse((home.path / ".agentkit/state/server").exists())
        count, items = listed(done)
        self.assertEqual(count, len(items), done.out)
        self.assertEqual([item for item in items if item.startswith("  cron -- ")], [], items)
        self.assertTrue(done.out.endswith(HOME_LINES), done.out)


if __name__ == "__main__":
    unittest.main()
