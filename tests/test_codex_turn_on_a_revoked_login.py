"""A Codex turn whose login was revoked says so only on stdout, and a worker reads it from stderr.log.

Measured on Codex 0.179.0, `codex exec --json` on a revoked ChatGPT login exits 1 with the
revoked-token message in its `turn.failed` event on stdout while stderr holds only 401 refresh
noise. The adapter appends the last `turn.failed` message whole on one line to stderr.log on a
non-zero exit, so `worker.auth_scanner("codex")` matches `[auth] signatures` and parks the run
`waiting_login` instead of retrying into the same wall.
"""

import json
from pathlib import Path
import shlex
import sys
import tomllib
import unittest

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(TESTS))
from agentkit import worker  # noqa: E402
from fixtures.akbin import Home  # noqa: E402
from fixtures.hookdrive import ROOT  # noqa: E402

SAID = ("Your access token could not be refreshed because your refresh token was revoked. "
        "Please log out and sign in again.")
NOISE = "ERROR codex_login::auth::manager: Failed to refresh token status=401 Unauthorized\n"
REVOKED_EVENTS = (
    json.dumps({"type": "error", "message": SAID}) + "\n"
    + json.dumps({"type": "turn.failed", "error": {"message": SAID}}) + "\n"
)


class CodexRevokedLogin(unittest.TestCase):
    def run_codex(self, events, stderr, code):
        with Home() as home:
            events_file = home.write("fake-events.jsonl", events)
            stderr_file = home.write("fake-stderr.log", stderr)
            home.fake(
                "codex",
                "#!/bin/bash\n"
                "[ $1 != mcp ] || exit 0\n"
                "cat >/dev/null\n"
                f"cat {shlex.quote(str(stderr_file))} >&2\n"
                f"cat {shlex.quote(str(events_file))}\n"
                f"exit {code}\n",
            )
            prompt, out = home.write("prompt.md", "Fix the api.\n"), home.path / "out"
            done = home.run(str(ROOT / "adapters/codex.sh"), "run", "m-1", "high", str(home.path),
                            str(prompt), str(out))
            self.assertEqual(done.code, code, done.err)
            return (out / "stderr.log").read_text(), worker.auth_scanner("codex")(out)

    def test_a_failed_turn_leaves_its_turn_failed_message_where_a_worker_reads(self):
        stderr, matched = self.run_codex(REVOKED_EVENTS, NOISE, 1)
        self.assertEqual(stderr, NOISE + SAID + "\n")
        signatures = tomllib.loads((ROOT / "adapters/codex.toml").read_text())["auth"]["signatures"]
        self.assertIn(SAID, signatures)
        self.assertEqual(matched, SAID)

    def test_a_turn_that_passed_leaves_stderr_as_codex_wrote_it(self):
        stderr, matched = self.run_codex(REVOKED_EVENTS, NOISE, 0)
        self.assertEqual(stderr, NOISE)
        self.assertIsNone(matched)

    def test_a_failed_turn_with_no_turn_failed_event_appends_nothing(self):
        only_error = json.dumps({"type": "error", "message": SAID}) + "\n"
        stderr, matched = self.run_codex(only_error, NOISE, 1)
        self.assertEqual(stderr, NOISE)
        self.assertIsNone(matched)

    def test_a_failed_turn_appends_its_last_turn_failed_message_whole_on_one_line(self):
        events = (
            "not json\n"
            + json.dumps({"type": "turn.failed", "error": {"message": "earlier failure"}}) + "\n"
            + json.dumps({"type": "turn.failed", "error": {"message": "first line\nsecond line"}}) + "\n"
        )
        stderr, matched = self.run_codex(events, "ERROR without newline", 1)
        self.assertEqual(stderr, "ERROR without newline\nfirst line second line\n")
        self.assertIsNone(matched)

    def test_a_failed_turns_error_kind_is_read_in_the_home_it_ran_on(self):
        event = '{"type": "event_msg", "payload": {"type": "task_%s", "error": %s}}\n'
        refused = event % ("complete", '{"codex_error_info": "cyber_policy"}')
        continued = '{"type": "session_meta", "payload": {"id": "sess-a"}}\n' + refused
        with Home() as home:
            home.fake("codex", """#!/bin/bash
                [ $1 != mcp ] || exit 0
                day=${CODEX_HOME:-$HOME/.codex}/sessions/2026/12/21; mkdir -p "$day"
                cat >>"$day/rollout-2026-12-21T10-00-00-sess-a$SUFFIX.jsonl"
                echo '{"type": "thread.started", "thread_id": "sess-a"}'; exit 1""")
            (home.path / ".codex-second/sessions").mkdir(parents=True)
            for env, wrote, kind in (({}, refused, "cyber_policy"), ({}, event % ("started", "null"), ""),
                                     ({"SUFFIX": "_b"}, continued, "cyber_policy"),
                                     ({"SUFFIX": "_b", "CODEX_HOME": f"{home.path}/original-archived"},
                                      continued, "cyber_policy"),
                                     ({"AGENTKIT_ACCOUNT": "second"}, refused, "cyber_policy"),
                                     ({"CODEX_HOME": f"{home.path}/own"}, refused, "cyber_policy")):
                home.run(str(ROOT / "adapters/codex.sh"), "run", "m-1", "high", str(home.path),
                         str(home.write("prompt.md", wrote)), str(home.path / "out"), env=env)
                self.assertEqual((home.path / "out/error_kind").read_text().strip(), kind, env)


if __name__ == "__main__":
    unittest.main()
