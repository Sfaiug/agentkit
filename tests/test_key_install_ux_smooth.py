"""Terminal installs in a throwaway account, with recording adapters and a fake sudo clock."""

import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_install_asks_which_subscription import PROGRAMS, TERMINAL


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class TerminalInstall(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home, 1000)

    def install(self, script, role, answer=""):
        done = self.home.run(sys.executable, "-c", TERMINAL, "bash", str(script), role,
                             input=answer + "\n")
        self.assertEqual(done.code, 0, done.out + done.err)
        return done.out

    def test_only_the_chosen_programs_install_and_log_in_once(self):
        home = self.home
        installer.without(home, *PROGRAMS)
        home.fake("sudo", "#!/bin/sh\nexit 1\n")
        for secret in ("discord_webhook", "discord_user_id"):
            home.write(f".agentkit/secrets/{secret}", "acme\n")
        script = installer.copy(home.root / "checkout")
        for adapter in (script.parent / "adapters").glob("*.sh"):
            adapter.write_text(f"""#!/bin/sh
case $1 in install|login) echo "{adapter.stem} $1" >>"$HOME/calls" ;; esac
""")
        for answer, programs in (
                ("claude, chatgpt", ["claude", "codex"]),
                ("claude codex", ["claude", "codex"]),
                ("chatgpt, codex", ["codex"]),
                ("CHATGPT\tClaude, codex", ["claude", "codex"]),
                ("claude, bogus", []), ("claude bogus", []), ("all bogus", [])):
            with self.subTest(answer=answer):
                calls = home.write("calls", "")
                out = self.install(script, "--server", answer)
                self.assertEqual(calls.read_text().splitlines(),
                                 [f"{p} {v}" for p in programs for v in ("install", "login")], out)
                if not programs:
                    self.assertIn("'bogus' is not one of:", out)
                    self.assertIn("installing nothing", out)

    def test_sudo_is_validated_once_refreshed_and_stopped_on_exit(self):
        home = self.home
        home.fake("sudo", """#!/bin/sh
echo "$PPID $*" >>"$HOME/sudo"
case "$*" in
  -v) : >"$HOME/valid" ;;
  "-n true") test -e "$HOME/valid" ;;
  *) exit 1 ;;
esac
""")
        # Advance the first interval immediately, then leave the next sleep to be interrupted.
        home.fake("sleep", """#!/bin/sh
[ "$1" = 50 ] || exec /bin/sleep "$@"
if [ ! -e "$HOME/loop" ]; then
  echo "$PPID" >"$HOME/loop"
  for fd in 0 1 2; do readlink "/proc/$PPID/fd/$fd" >>"$HOME/stdio"; done
  exit 0
fi
echo "$$" >"$HOME/sleeper"
exec /bin/sleep 50
""")
        home.fake("tailscale", """#!/bin/bash
[ "$*" = status ] || exit 1
for i in {1..500}; do
  [ -s "$HOME/sleeper" ] && exit 0
  /bin/sleep 0.01
done
""")
        self.install(installer.INSTALL, "--client")
        calls = (home.path / "sudo").read_text().splitlines()
        parent = calls[0].split()[0]
        self.assertEqual(calls[:3], [f"{parent} {args}" for args in ("-n true", "-v", "-n true")])
        self.assertEqual(sum(call.endswith(" -v") for call in calls), 1)
        loop = int((home.path / "loop").read_text())
        self.assertNotEqual(loop, int(parent))
        self.assertIn(f"{loop} -n true", calls)
        self.assertEqual((home.path / "stdio").read_text().splitlines(), ["/dev/null"] * 3)
        for pid in (loop, int((home.path / "sleeper").read_text())):
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_previous_exit_trap_can_wait_for_its_child_and_sees_installer_status(self):
        home = self.home
        statuses = home.write("exit", "")
        home.fake("sudo", '#!/bin/sh\n[ "$*" = "-n true" ]\n')
        home.env["BASH_ENV"] = str(home.write("env", """unset BASH_ENV
true & logger=$!
trap 'rc=$?; wait "$logger" && echo "$rc" >>"$HOME/exit"' EXIT
"""))
        for args, code in (((), 0), (("--phone-key", "invalid"), 2)):
            done = home.run(sys.executable, "-c", TERMINAL, "bash", str(installer.INSTALL),
                            "--client", *args, input="\n")
            self.assertEqual(done.code, code, done.out + done.err)
        self.assertEqual(statuses.read_text(), "0\n2\n")


if __name__ == "__main__":
    unittest.main()
