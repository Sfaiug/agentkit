"""Unguarded `adapters/claude.sh login` takes the credentials file for a login only where it holds
a non-blank claudeAiOauth.accessToken, and `login again` signs in even with no python3 to ask."""

import json, os, pty, shutil, subprocess, tempfile, unittest
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1] / "adapters/claude.sh"


class ClaudeLoginReadsTheToken(unittest.TestCase):
    def login(self, creds, *args, bare=False):
        """The return code of `login` at a terminal over `creds`, and each sign-in it started."""
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            (home / ".claude").mkdir()
            (home / ".claude/.credentials.json").write_text(json.dumps(creds))
            for name, text in (("claude", '#!/bin/sh\nprintf "%s\\n" "$*" >>"$HOME/calls"\n'),
                               ("security", "#!/bin/sh\nexit 44\n")):   # no Keychain item
                (home / name).write_text(text)
                (home / name).chmod(0o755)
            primary, secondary = pty.openpty()
            try:
                proc = subprocess.run([shutil.which("bash"), str(ADAPTER), "login", *args], stdin=secondary,
                                      capture_output=True, text=True, timeout=30,
                                      env={"HOME": str(home), "PATH": str(home) if bare else f"{home}:{os.environ['PATH']}"})
            finally:
                os.close(primary)
                os.close(secondary)
            calls = home / "calls"
            return proc.returncode, calls.read_text() if calls.exists() else ""

    def test_only_a_token_under_claudeAiOauth_stands_for_a_login(self):
        self.assertEqual(self.login({"claudeAiOauth": {"accessToken": "tok"}}), (0, ""))
        for creds in ({"claudeAiOauth": {"accessToken": " "}}, {"other": {"accessToken": "tok"}}):
            self.assertEqual(self.login(creds), (0, "auth login\n"), creds)

    def test_login_again_signs_in_without_python3(self):
        self.assertEqual(self.login({"claudeAiOauth": {"accessToken": "tok"}}, "again", bare=True), (0, "auth login\n"))


if __name__ == "__main__":
    unittest.main()
