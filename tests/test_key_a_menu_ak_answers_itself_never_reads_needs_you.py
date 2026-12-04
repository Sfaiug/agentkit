"""A menu ak answers itself reads `working` while ak's key can still close it, not `needs you`.

Black-box on the fixtures of `test_key_a_reading_another_reader_published_is_still_looked_at.py`
except where the clock is injected: a Claude limit menu no look has answered reads and publishes
`working` with `closing a menu ak answers itself`, reads `working` one moment before
`ANSWER_WAIT` and, a tick begun since having ended, `needs you` once `ANSWER_WAIT` has passed
since `began` (and at once on a legacy seat), while a question no rule answers and a
hook-authored permission read `needs you`.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import Hooks, ROOT

ASK_STATE = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import watch\n"
    "name = sys.argv[2]\n"
    "began = watch.seat_read(name)['began']\n"
    "print(json.dumps({\n"
    "    'before': watch.session_state(name, now=began + watch.ANSWER_WAIT - 0.5),\n"
    "    'at_ceiling': watch.session_state(name, now=began + watch.ANSWER_WAIT),\n"
    "    'legacy': watch.session_state(name, now=began, session={'name': name, 'legacy': True}),\n"
    "}))\n"
)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuAkAnswersItself(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.hooks = Hooks(self.home)

    def seat_record(self, name):
        return json.loads((self.home.path / ".agentkit" / "state" / f"seat-{name}.json").read_text())

    def idle_then(self, name, screen):
        seat = Seat(self.home, name, screen="claude-prompt-pane.txt")
        self.assertEqual(self.hooks.fire("Stop", {}, seat=name, pane=seat, finished=True).code, 0)
        self.assertEqual(self.seat_record(name).get("word"), "idle")
        seat.show(screen)
        return seat

    def why(self, name):
        done = self.home.ak("orch", "why", name)
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def test_a_limit_menu_reads_working_until_answer_wait_then_needs_you(self):
        self.idle_then("acme", "claude-limit-menu-pane.txt")
        out = self.why("acme")
        self.assertEqual(out.splitlines()[0], "acme  working")
        self.assertIn("reason:    closing a menu ak answers itself", out)
        self.assertIn("authority: screen  rule: asking.limit", out)
        record = self.seat_record("acme")
        self.assertEqual(record["word"], "working")
        self.assertEqual(record["reason"], "closing a menu ak answers itself")
        self.assertIs(record["answerable"], True)

        self.home.write(".agentkit/state/watch.json", {"tick": {
            "started_at": record["began"] + 1, "ended_at": record["began"] + 2,
            "slowest": {"pass": "seat health", "seconds": 0}}})
        asked = self.home.run(sys.executable, "-c", ASK_STATE, str(ROOT), "acme")
        self.assertEqual(asked.code, 0, asked.err)
        states = json.loads(asked.out)
        self.assertEqual(states["before"]["word"], "working")
        self.assertEqual(states["before"]["reason"], "closing a menu ak answers itself")
        self.assertNotIn("question", states["before"])
        self.assertEqual(states["at_ceiling"]["word"], "needs you")
        self.assertIs(states["at_ceiling"].get("question"), True)
        self.assertEqual(states["legacy"]["word"], "needs you")
        self.assertIs(states["legacy"].get("question"), True)

    def test_a_question_no_rule_answers_reads_needs_you(self):
        self.idle_then("beta", "claude-question-pane.txt")
        out = self.why("beta")
        self.assertEqual(out.splitlines()[0], "beta  needs you")
        record = self.seat_record("beta")
        self.assertEqual(record["word"], "needs you")
        self.assertIs(record["answerable"], False)

    def test_a_hook_permission_reads_needs_you(self):
        seat = self.idle_then("gamma", "claude-prompt-pane.txt")
        fired = self.hooks.fire("PermissionRequest", {"tool_name": "Bash"}, seat="gamma",
                                finished=True)
        self.assertEqual(fired.code, 0, fired.err)
        seat.show("claude-permission-pane.txt")
        out = self.why("gamma")
        self.assertEqual(out.splitlines()[0], "gamma  needs you")
        self.assertIn("authority: hook  rule: PermissionRequest", out)
        record = self.seat_record("gamma")
        self.assertEqual(record["word"], "needs you")
        self.assertIs(record["answerable"], False)


if __name__ == "__main__":
    unittest.main()
