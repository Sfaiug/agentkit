"""A Linux server install whose cron cannot be started does not end as installed.

Where `service cron start` leaves no `cron`/`crond` under `AK_PROC`, install.sh names cron and a
pasteable retry command in its summary, skips (j), keeps `state/server`, and exits 1.
"""

import shlex, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_an_install_names_a_cron_that_is_not_running import HOST
from test_key_an_install_whose_cron_is_not_running_starts_it import SERVICE, SUDO
from test_key_install_lists_only_what_is_missing import listed
from test_key_install_says_what_this_machine_is import ANSWER, HOME_LINES, NEW_TERMINAL


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class CronCannotStart(unittest.TestCase):
    def setup_home(self, dirname="acme's ak", mode=0o755):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        script = installer.copy(home.root / dirname)
        script.chmod(mode)
        (script.parent / "tools/machine.sh").write_text(ANSWER.format(battery=0))
        proc = home.root / "proc"
        for folder, status in HOST.items():
            (proc / folder).mkdir(parents=True); (proc / folder / "status").write_text(status)
        home.refuse("sudo", SUDO); home.refuse("service", SERVICE, action=":")
        home.write(".agentkit/state/server", "acme-box\n")
        home.env.update(AK_PROC=str(proc), AK_RUN_SYSTEMD=str(home.root / "run-systemd"),
                        AK_LIMA_CIDATA=str(home.root / "lima-cidata"), BASHOPTS="nocasematch")
        return home, script

    def assert_failed(self, home, done):
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual((home.path / ".agentkit/state/server").read_text(), "acme-box\n")
        count, items = listed(done)
        self.assertEqual(count, len(items), done.out)
        [line] = [item for item in items if item.startswith("  cron -- ")]
        for want in ("sudo service cron start", "start with this machine"):
            self.assertIn(want, line)
        self.assertNotIn("This machine is ak's home", done.out + done.err)
        return line.split("then run: ", 1)[1]

    def test_unstartable_cron_fails_keeps_server_and_prints_runnable_rerun(self):
        cases = (("acme's ak", 0o755, ("--server", "--phone-key", "ssh-ed25519 AAAA"), False),
                 ("acme=ak", 0o755, ("--server",), True), ("acme-ak", 0o644, ("--server",), True))
        for dirname, mode, args, relative in cases:
            with self.subTest(dirname=dirname, mode=oct(mode)):
                home, script = self.setup_home(dirname, mode)
                target = str(script.relative_to(home.root)) if relative else str(script)
                rerun = self.assert_failed(home, home.run("bash", target, *args, cwd=home.root))
                self.assertTrue((home.root / "crontab").read_text().endswith(" # agentkit watch\n"))
                self.assertEqual(shlex.split(rerun), (["bash"] if mode == 0o644 else []) + [str(script), *args])
                (home.root / "proc/9").mkdir()
                (home.root / "proc/9/status").write_text("Name:\tcron\nState:\tS (sleeping)\n")
                done = home.run("bash", "-c", rerun, cwd=home.root)
                self.assertEqual(done.code, 0, f"{rerun!r}: {done.out}{done.err}")
                self.assertFalse((home.path / ".agentkit/state/server").exists())
                self.assertEqual([i for i in listed(done)[1] if i.startswith("  cron -- ")], [])
                self.assertTrue(done.out.removesuffix(NEW_TERMINAL).endswith(HOME_LINES), done.out)

    def test_unstartable_cron_fails_when_crontab_is_missing_unreadable_or_refuses(self):
        for problem in ("missing", "unreadable", "refused"):
            with self.subTest(problem=problem):
                home, script = self.setup_home()
                if problem == "missing": installer.without(home, "crontab")
                else: home.fake("crontab", f"#!/bin/sh\nexit {2 if problem == 'unreadable' else 1}\n")
                self.assert_failed(home, home.run("bash", str(script), "--server"))

if __name__ == "__main__": unittest.main()
