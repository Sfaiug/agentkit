"""A server install starts the distro's cron and checks that its active unit survives reboot."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home

UNITS = {"dnf": "crond", "pacman": "cronie", "zypper": "cron"}
SUDO = LOG + """
[ "$1" = -n ] || exit 1
shift
case "$1" in service|systemctl) exec "$@" ;; esac
exit 1
"""
SYSTEMCTL = LOG + """
case "$1" in
  start) touch "$HOME/starting"; exit 1 ;;
  is-active) [ ! -f "$HOME/inactive" ] ;;
  is-enabled) cat "$HOME/state"; ! grep -qx disabled "$HOME/state" ;;
  enable) [ ! -f "$HOME/refused" ] || exit 1; echo enabled >"$HOME/state" ;;
  *) exit 1 ;;
esac
"""
# The daemon appears only when the installer waits, even after a failed start command.
SLEEP = LOG + r"""
if [ -f "$HOME/starting" ]; then
  printf 'Name:\tcrond\nState:\tS (sleeping)\n' >"$AK_PROC/1/status"
fi
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class LinuxCron(unittest.TestCase):
    def machine(self, manager, *, running=True, systemd=True, state="disabled"):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        installer.without(home, "apt-get", *UNITS)
        home.refuse(manager)
        home.refuse("sudo", SUDO)
        home.refuse("systemctl", SYSTEMCTL)
        home.refuse("service", LOG + 'touch "$HOME/starting"\nexit 1\n')
        home.refuse("sleep", SLEEP)
        home.env["AK_RUN_SYSTEMD"] = str(home.root / ("run" if systemd else "no-systemd"))
        home.write("state", state)
        if not running:
            (Path(home.env["AK_PROC"]) / "1/status").unlink()
        return home

    def install(self, home, code=0):
        done = installer.run(home, "--server")
        self.assertEqual(done.code, code, done.out + done.err)
        return done

    def unit_calls(self, home):
        return [c for c in home.calls("systemctl") if c[0] in ("start", "is-active", "is-enabled", "enable")]

    def test_waits_after_nonzero_start_and_enables_the_exact_unit(self):
        for manager, unit in UNITS.items():
            with self.subTest(manager):
                home = self.machine(manager, running=False)
                done = self.install(home)
                self.assertEqual(home.calls("sleep"), [["0.2"]])
                self.assertEqual(home.calls("service"), [])
                for action in ("start", "enable"):
                    self.assertIn(["-n", "systemctl", action, unit], home.calls("sudo"))
                self.assertEqual(self.unit_calls(home), [
                    ["start", unit], ["is-active", "-q", unit], ["is-enabled", unit],
                    ["enable", unit], ["is-enabled", unit]])
                self.assertNotIn("not enabled to start at boot", done.err)
                self.assertNotIn("after each restart", done.err)

    def test_successful_systemctl_start_without_a_daemon_still_fails(self):
        home = self.machine("pacman", running=False)
        home.refuse("systemctl", LOG + '[ "$1" = start ]\n')
        done = self.install(home, code=1)
        self.assertEqual(self.unit_calls(home), [["start", "cronie"]])
        self.assertEqual(home.calls("sleep"), [["0.2"]] * 15)
        self.assertIn("start it (sudo systemctl start cronie)", done.err)

    def test_running_cron_enabled_only_until_reboot_gets_enabled_for_good(self):
        home = self.machine("pacman", state="enabled-runtime")
        done = self.install(home)
        self.assertEqual(self.unit_calls(home), [
            ["is-active", "-q", "cronie"], ["is-enabled", "cronie"],
            ["enable", "cronie"], ["is-enabled", "cronie"]])
        self.assertNotIn("not enabled to start at boot", done.err)

    def test_warns_when_enable_leaves_only_runtime_enablement(self):
        home = self.machine("dnf", state="enabled-runtime")
        home.write("refused", "")
        done = self.install(home)
        self.assertEqual(self.unit_calls(home)[-2:], [["enable", "crond"], ["is-enabled", "crond"]])
        self.assertIn("note: crond is not enabled to start at boot", done.err)

    def test_leaves_persistent_and_static_units_alone(self):
        for state in ("enabled", "static"):
            with self.subTest(state):
                home = self.machine("zypper", state=state)
                done = self.install(home)
                self.assertEqual(self.unit_calls(home), [["is-active", "-q", "cron"], ["is-enabled", "cron"]])
                self.assertNotIn("not enabled to start at boot", done.err)

    def test_a_running_process_does_not_enable_an_inactive_unit(self):
        home = self.machine("dnf")
        home.write("inactive", "")
        self.install(home)
        self.assertEqual(self.unit_calls(home), [["is-active", "-q", "crond"]])

    def test_without_systemd_starts_and_names_the_service_after_restart(self):
        home = self.machine("dnf", running=False, systemd=False)
        done = self.install(home)
        self.assertIn(["-n", "service", "crond", "start"], home.calls("sudo"))
        self.assertEqual(home.calls("sleep"), [["0.2"]])
        self.assertEqual(self.unit_calls(home), [])
        self.assertIn("`sudo service crond start` is needed after each restart", done.err)

    def test_failed_service_names_the_same_command_in_note_and_summary(self):
        home = self.machine("dnf", running=False, systemd=False)
        home.refuse("service")
        done = self.install(home, code=1)
        self.assertEqual(home.calls("sleep"), [["0.2"]] * 15)
        self.assertIn("start it (sudo service crond start)", done.err)
        self.assertIn("start it with `sudo service crond start`", done.out)


if __name__ == "__main__":
    unittest.main()
