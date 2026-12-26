"""A server install's closing list names a model program only where none is installed, and asks for
Claude's worker token only where Claude's program is.

install.sh asks which model program to install, and one is enough.  So its closing list ("what
this run could not do") names no program the machine does not have, unless it has none at all:
then one line says so and that a terminal run of ./install.sh asks which to install.  Claude's
worker token lines (missing, expiring soon, expired) appear only where Claude's program is
installed.  A file of a program's name that cannot be run is no program.  Each program installed
and not logged in keeps its one login line, as before, and the `summary:` line counts the lines
listed.
Black-box: install.sh of the checkout `AK_BIN` names runs from outside in a Home made the
account's own by tests/fixtures/installer.py, first with its fake of every program and no login,
then with none on its PATH, the host's taken off too, but a `codex` file it cannot run, then
with only a fake codex and its login on disk; and a Home with codex alone (plus a non-executable
`claude`), then with Claude's program added, across missing, expiring and expired worker tokens.
"""

import json
from pathlib import Path
import re
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_an_opencode_provider_says_how_it_signs_in import OPENCODE
from test_key_install_says_what_this_machine_is import shell_quote

# each program, its adapter and how its login line says the login goes
PROGRAMS = {"claude": ("claude", "(open the URL, paste the code)"), "codex": ("codex", "(device code)"),
            "muse": ("muse", "(device code)"), "grok": ("grokbuild", "(device code)"),
            "opencode": ("opencode", "(sign in or paste the provider key)"),
            "agy": ("antigravity", "(open the URL, paste the code)")}
NONE = (f"  no model program is installed -- re-run {shell_quote(str(installer.INSTALL))} "
        "--server in a terminal; it asks which to install")


def listed(done):
    """The `summary:` line's count and the lines it lists, each with its two-space indent."""
    lines = done.out[done.out.index("summary: "):].splitlines()
    count = re.fullmatch(r"summary: server; (\d+) thing\(s\) this install could not do:",
                         lines[0])
    items = []
    for line in lines[1:]:
        if not line.startswith("  "):
            break
        items.append(line)
    return int(count[1]) if count else 0, items


def naming_a_program(items):
    return [item for item in items if item.split()[0] in PROGRAMS]


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class ListsOnlyWhatIsMissing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        home.write(".agentkit/secrets/claude_oauth_token", "acme-token\n")
        cls.logged_out = installer.run(home, "--server")
        installer.without(home, *PROGRAMS)
        (home.bin / "codex").touch(mode=0o644)
        cls.none = installer.run(home, "--server")
        home.fake("codex", "#!/bin/sh\nexit 0\n")
        home.write(".codex/auth.json", '{"OPENAI_API_KEY": "acme-key"}\n')
        cls.chosen = installer.run(home, "--server")

    def items(self, done):
        self.assertEqual(done.code, 0, done.out + done.err)
        count, items = listed(done)
        self.assertEqual(count, len(items), done.out)
        return items

    def test_with_none_installed_one_line_says_so(self):
        items = self.items(self.none)
        self.assertEqual(naming_a_program(items), [])
        self.assertEqual(items.count(NONE), 1, items)
        self.assertEqual([item for item in items if item != NONE], self.items(self.chosen))

    def test_with_one_installed_and_logged_in_no_program_is_named(self):
        items = self.items(self.chosen)
        self.assertEqual(naming_a_program(items), [])
        self.assertNotIn(NONE, items)

    def test_each_installed_and_not_logged_in_keeps_its_login_line(self):
        items = self.items(self.logged_out)
        logins = naming_a_program(items)
        for name, (adapter, how) in PROGRAMS.items():
            cmd = shell_quote(str(installer.CHECKOUT / "adapters" / f"{adapter}.sh"))
            self.assertEqual(logins.count(f"  {name} login -- run `{cmd} login` in a terminal "
                                          f"{how}"), 1, logins)
        self.assertEqual(len(logins), len(PROGRAMS), logins)
        self.assertEqual([item for item in items if item not in logins], self.items(self.chosen))

    def test_login_commands_quote_a_checkout_path_with_spaces(self):
        with Home() as home:
            installer.prepare(home)
            installer.own_home(home)
            checkout = home.root / "acme's kit"
            checkout.symlink_to(installer.CHECKOUT, target_is_directory=True)
            items = self.items(home.run("bash", str(checkout / "install.sh"), "--server"))
            logins = {item.split()[0]: item for item in items if " login -- run " in item}
            self.assertEqual(logins.keys(), PROGRAMS.keys(), items)
            for name, (adapter, how) in PROGRAMS.items():
                expected = checkout / "adapters" / f"{adapter}.sh"
                self.assertEqual(
                    logins[name],
                    f"  {name} login -- run `{shell_quote(str(expected))} login` in a terminal {how}",
                )
                command = logins[name].split("`")[1]
                self.assertEqual(shlex.split(command), [str(expected), "login"])
                parsed = home.run("bash", "-c", f"printf '%s\\0' {command}")
                self.assertEqual(parsed.code, 0, parsed.err)
                self.assertEqual(parsed.out.split("\0")[:-1], [str(expected), "login"])

    def test_claude_worker_token_is_listed_only_where_claude_is_installed(self):
        with Home() as home:
            installer.prepare(home)
            installer.own_home(home)
            installer.without(home, *PROGRAMS)
            home.fake("codex", "#!/bin/sh\nexit 0\n")
            home.write(".codex/auth.json", '{"OPENAI_API_KEY": "acme-key"}\n')
            # a non-executable file named claude is not an installed program
            (home.bin / "claude").touch(mode=0o644)
            token = home.path / ".agentkit/secrets/claude_oauth_token"
            # expiring: an hour off the day boundary so ten days left never flips mid-run
            states = (
                ("missing", None,
                 rf"  claude worker token -- run `claude setup-token` in a terminal and write it to "
                 rf"{re.escape(str(token))}, so a worker never shares the seat's login"),
                ("expiring", 355 * 86400 - 3600,
                 rf"  claude worker token expires \d{{4}}-\d{{2}}-\d{{2}} \(in 10 days\) -- run "
                 rf"`claude setup-token` in a terminal and replace {re.escape(str(token))}"),
                ("expired", 400 * 86400,
                 rf"  claude worker token expired \d{{4}}-\d{{2}}-\d{{2}} -- run "
                 rf"`claude setup-token` in a terminal and replace {re.escape(str(token))}"),
            )

            def put_token(ago):
                if ago is None:
                    token.unlink(missing_ok=True)
                else:
                    home.write(".agentkit/secrets/claude_oauth_token", "acme-token\n", ago=ago)

            for name, ago, _ in states:
                with self.subTest(claude=False, token=name):
                    put_token(ago)
                    items = self.items(installer.run(home, "--server"))
                    self.assertEqual(naming_a_program(items), [])
                    self.assertEqual([item for item in items
                                      if "claude" in item.replace(str(home.path), "").lower()], [])

            home.fake("claude", "#!/bin/sh\nexit 0\n")
            for name, ago, pattern in states:
                with self.subTest(claude=True, token=name):
                    put_token(ago)
                    items = self.items(installer.run(home, "--server"))
                    matches = [item for item in items if re.fullmatch(pattern, item)]
                    self.assertEqual(len(matches), 1, items)

    def test_opencode_oauth_provider_hint_does_not_ask_for_key_only(self):
        with Home() as home:
            installer.prepare(home)
            installer.own_home(home)
            home.env["AGENTKIT_PROVIDER"] = "acme"
            calls = home.root / "opencode-calls"
            integrations = {"data": [{"id": "acme", "name": "Acme",
                                      "methods": [{"id": "acme-account", "type": "oauth"}]}]}
            home.fake("opencode", OPENCODE % (calls, json.dumps(integrations)))
            items = self.items(installer.run(home, "--server"))
            login = home.run(str(installer.CHECKOUT / "adapters" / "opencode.sh"),
                             "login", tty=True)
            self.assertEqual(login.code, 0, login.out + login.err)
            self.assertIn("auth login --method acme-account acme", calls.read_text().splitlines())
            [row] = [item for item in items if item.startswith("  opencode login ")]
            self.assertTrue(row.endswith(
                "/adapters/opencode.sh login` in a terminal (sign in or paste the provider key)"),
                row)


if __name__ == "__main__":
    unittest.main()
