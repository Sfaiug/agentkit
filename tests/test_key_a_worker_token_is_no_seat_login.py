"""A host with only Claude's worker token has no seat login: check 6h leaves Claude out.

Block 6h (`tests/smoke.sh`) runs through the harness of
tests/test_key_every_harnesss_seat_takes_aks_line.py, with Claude's real adapter and manifest,
fakes of `claude` and `security` (no Keychain entry), and the other five harnesses absent as
that key makes them.  A worker token alone is no seat login, so 6h skips Claude as not on this
host and opens no seat; a credentials file beside it with no access token is a broken seat
login and fails, and a turn check (`ak contract`) with an empty worker token still fails: a
named login's own, `claude_oauth_token.<account>`, never the usual one's.
"""

from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures.akbin import Home  # noqa: E402
import test_key_every_harnesss_seat_takes_aks_line as seat_key  # noqa: E402


class AWorkerTokenIsNoSeatLogin(unittest.TestCase):
    def home_adapters(self, home):
        """Absent stubs for the other five harnesses, and the repository's own Claude adapter
        and manifest, with fakes of `claude` and `security` (no Keychain entry)."""
        adapters = seat_key.EveryHarnesssSeatTakesAksLine.adapters(self, home, seats={})
        (adapters / "claude.toml").unlink(missing_ok=True)
        for name in ("claude.sh", "claude.toml"):
            (adapters / name).symlink_to(seat_key.REPO / "adapters" / name)
        home.fake("claude", "#!/bin/sh\nexit 0\n")
        home.fake("security", "#!/bin/sh\nexit 1\n")
        return adapters

    def run_6h(self, home):
        adapters = self.home_adapters(home)
        return seat_key.EveryHarnesssSeatTakesAksLine.check(
            self, home, AGENTKIT_ADAPTER_DIR=str(adapters))

    def failed_labels(self, home):
        failed = home.root / "failed"
        return failed.read_text().splitlines() if failed.exists() else []

    def test_worker_token_alone_skips_claude_and_opens_no_seat(self):
        with Home(tmux_log=True) as home:
            home.write(".agentkit/secrets/claude_oauth_token", "acme-worker-token\n")
            done = self.run_6h(home)
            said = done.out + done.err
            lines = done.out.splitlines()
            skipped = [line for line in lines if line.startswith("SKIP  6h claude: ")]
            self.assertEqual(len(skipped), 1, said)
            self.assertIn("not on this host", skipped[0])
            self.assertFalse([line for line in lines if line.startswith("FAIL  6h claude")], said)
            self.assertEqual(self.failed_labels(home), [], said)
            self.assertFalse([call for call in home.calls("tmux") if "new-session" in call], said)
            self.assertEqual(list((home.path / ".agentkit/state").glob("session-*.json")), [], said)

    def test_credentials_without_access_token_beside_worker_token_fails(self):
        with Home(tmux_log=True) as home:
            home.write(".agentkit/secrets/claude_oauth_token", "acme-worker-token\n")
            home.write(".claude/.credentials.json", {"claudeAiOauth": {}})
            done = self.run_6h(home)
            said = done.out + done.err
            lines = done.out.splitlines()
            failed = [line for line in lines if line.startswith("FAIL  6h claude: ")]
            self.assertEqual(len(failed), 1, said)
            self.assertIn("login check failed", failed[0])
            self.assertFalse([line for line in lines if line.startswith("SKIP  6h claude")], said)
            self.assertEqual(self.failed_labels(home), ["6h claude"], said)
            self.assertFalse([call for call in home.calls("tmux") if "new-session" in call], said)
            self.assertEqual(list((home.path / ".agentkit/state").glob("session-*.json")), [], said)

    def test_turn_check_still_fails_a_broken_worker_token(self):
        with Home() as home:
            adapters = self.home_adapters(home)
            home.write(".agentkit/secrets/claude_oauth_token", "")
            done = home.ak("contract", "claude", env={"AGENTKIT_ADAPTER_DIR": str(adapters)})
            said = done.out + done.err
            self.assertEqual(done.code, 1, said)
            self.assertIn("FAIL  3 claude:", done.out, said)

    def test_a_named_logins_turn_check_reads_its_own_worker_token(self):
        for token, value, verdict in (("claude_oauth_token", "acme-worker-token\n", "NOT CHECKED"),
                                      ("claude_oauth_token.acme", "", "FAIL")):
            with self.subTest(token=token), Home() as home:
                adapters = self.home_adapters(home)
                config = home.path / ".agentkit/config.toml"
                config.write_text(config.read_text().replace(
                    "[providers.anthropic]\n", '[providers.anthropic]\naccounts = ["acme"]\n', 1))
                home.write(f".agentkit/secrets/{token}", value)
                done = home.ak("contract", "claude", env={"AGENTKIT_ADAPTER_DIR": str(adapters)})
                lines = [line for line in done.out.splitlines() if "  3 claude: " in line]
                self.assertEqual(len(lines), 1, done.out + done.err)
                self.assertTrue(lines[0].startswith(f"{verdict}  3 claude: "), lines[0])
                self.assertIn("/.claude-acme/.credentials.json", lines[0])


if __name__ == "__main__":
    unittest.main()
