"""An install prints how to start ak where its starting PATH finds none once done.

Black-box: server and client installs (own home and sandbox) as
tests/test_key_a_laptop_is_given_a_client_command_it_can_paste.py makes them, across a PATH finding
no `ak`, an executable `ak` first on PATH, `~/.local/bin` on PATH before `ak` is linked there, and
an existing `AK_LIMA_CIDATA` directory.
"""

import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_install_says_what_this_machine_is import ANSWER, HOME_LINES, NEW_TERMINAL

LINE = NEW_TERMINAL.rstrip("\n")
CLIENT_LAST = "  tailscale -- `sudo tailscale up` (or the app), so the client can reach the server"


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class InstallSaysHowToStartAk(unittest.TestCase):
    def run_install(self, *args, own=True, case="no-ak"):
        with Home() as home:
            installer.prepare(home)
            if own: installer.own_home(home)
            installer.without(home, "ak")
            cidata, checkout = home.root / "lima-cidata", home.root / "checkout"
            home.env["AK_LIMA_CIDATA"] = str(cidata)
            script = installer.copy(checkout)
            (checkout / "tools/machine.sh").write_text(ANSWER.format(battery=0))
            if case == "first-on-path": home.fake("ak", "#!/bin/sh\nexit 0\n")
            elif case == "local-bin":
                self.assertFalse((home.path / ".local/bin/ak").exists())
                home.env["PATH"] = f"{home.path / '.local/bin'}:{home.env['PATH']}"
            elif case == "lima": cidata.mkdir()
            done = home.run("bash", "./install.sh", *args, cwd=checkout)
            self.assertEqual(done.code, 0, done.out + done.err)
            return done, home.path, script

    def test_server_client_and_sandbox_print_the_line_only_where_starting_path_finds_no_ak(self):
        for role, args in (("server", ("--server",)), ("client", ("--client", "acme-box"))):
            for own in (True, False):
                with self.subTest(role=role, own=own, case="no-ak"):
                    done, _, _ = self.run_install(*args, own=own, case="no-ak")
                    self.assertEqual(done.out.splitlines()[-1], LINE, done.out)
            for case in ("first-on-path", "local-bin", "lima"):
                with self.subTest(role=role, case=case):
                    done, path, _ = self.run_install(*args, case=case)
                    last = (CLIENT_LAST if role == "client" else
                            "  claude worker token -- run `claude setup-token` in a terminal and write it to "
                            f"{path}/.agentkit/secrets/claude_oauth_token, so a worker never shares the seat's login"
                            if case == "lima" else HOME_LINES.splitlines()[-1])
                    self.assertEqual(done.out.splitlines()[-1], last, done.out)
                    self.assertNotIn(LINE, done.out + done.err)


if __name__ == "__main__": unittest.main()
