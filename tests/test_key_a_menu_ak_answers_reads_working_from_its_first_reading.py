"""A menu ak answers itself reads `working` from when it is first read, whatever came before.

On the fixtures of `test_key_a_menu_ak_answers_itself_never_reads_needs_you.py`, with the clock
injected: Claude's limit menu reads `working` even when the seat's hook fact still says asking,
after a question without an answer read longer than `ANSWER_WAIT` ago, or on first sight of a
seat opened longer than `ANSWER_WAIT` ago; while a hook asking over no answerable rule still
reads `needs you`.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import Hooks, ROOT

READ_AT = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import orch, watch\n"
    "name, at = sys.argv[2], float(sys.argv[3])\n"
    "session = orch.find(name)\n"
    "live = watch.live_state(session, now=at)\n"
    "state = watch.session_state(name, now=at, session=session, live=live)\n"
    "print(json.dumps({'live': live, 'state': state, 'wait': watch.ANSWER_WAIT}))\n"
)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuAkAnswersReadsWorkingFromFirstReading(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.hooks = Hooks(self.home)

    def seat_record(self, name):
        return json.loads((self.home.path / ".agentkit" / "state" / f"seat-{name}.json").read_text())

    def why(self, name):
        done = self.home.ak("orch", "why", name)
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def read_at(self, name, at):
        done = self.home.run(sys.executable, "-c", READ_AT, str(ROOT), name, str(at))
        self.assertEqual(done.code, 0, done.err)
        return json.loads(done.out)

    def hook_asking(self, name):
        seat = Seat(self.home, name, screen="claude-prompt-pane.txt")
        self.assertEqual(self.hooks.fire("Stop", {}, seat=name, pane=seat, finished=True).code, 0)
        fired = self.hooks.fire("PermissionRequest", {"tool_name": "Bash"}, seat=name, finished=True)
        self.assertEqual(fired.code, 0, fired.err)
        return seat

    def assert_working_limit(self, found, began):
        self.assertEqual((found["live"]["authority"], found["live"]["rule"],
                          found["live"]["answerable"], found["live"]["began"]),
                         ("screen", "asking.limit", True, began))
        self.assertEqual((found["state"]["word"], found["state"]["reason"]),
                         ("working", "closing a menu ak answers itself"))

    def test_a_limit_menu_over_a_hook_asking_reads_working(self):
        seat = self.hook_asking("acme")
        seat.show("claude-limit-menu-pane.txt")
        out = self.why("acme")
        self.assertEqual(out.splitlines()[0], "acme  working")
        self.assertIn("reason:    closing a menu ak answers itself", out)
        self.assertIn("authority: screen  rule: asking.limit", out)
        record = self.seat_record("acme")
        self.assertEqual((record["word"], record["answerable"]), ("working", True))

        # Also when the hook asking was already read longer than ANSWER_WAIT ago.
        old = self.hook_asking("old-hook")
        old.show("claude-permission-pane.txt")
        self.why("old-hook")
        later = self.seat_record("old-hook")["began"] + 300.0
        old.show("claude-limit-menu-pane.txt")
        found = self.read_at("old-hook", later)
        self.assertGreater(300.0, found["wait"])
        self.assert_working_limit(found, later)

    def test_a_limit_menu_after_an_old_question_reads_working(self):
        seat = Seat(self.home, "beta", screen="claude-question-pane.txt")
        asked = self.read_at("beta", 10_000.0)
        self.assertEqual((asked["live"]["rule"], asked["live"]["answerable"],
                          asked["state"]["word"]), ("asking.question", False, "needs you"))

        seat.show("claude-limit-menu-pane.txt")
        later = 10_000.0 + asked["wait"] + 60.0
        self.assert_working_limit(self.read_at("beta", later), later)
        # Same rule read again keeps its first reading's `began` until `ANSWER_WAIT` passes.
        self.assert_working_limit(self.read_at("beta", later + asked["wait"] - 0.5), later)
        past = self.read_at("beta", later + asked["wait"])
        self.assertEqual((past["live"]["began"], past["state"]["word"]), (later, "needs you"))

    def test_a_limit_menu_on_first_sight_of_an_old_seat_reads_working(self):
        for name, screen in (("gamma", "claude-limit-menu-pane.txt"),
                             ("delta", "claude-question-pane.txt")):
            Seat(self.home, name, screen=screen)
            self.home.write(f".agentkit/state/seat-{name}.json",
                            {"session": name, "opened_at": 10_000.0})
        first = self.read_at("gamma", 10_300.0)
        self.assertGreater(300.0, first["wait"])
        self.assert_working_limit(first, 10_300.0)
        # A rule without an `answer` still takes `opened_at` on first sight.
        unanswerable = self.read_at("delta", 10_300.0)
        self.assertEqual((unanswerable["live"]["began"], unanswerable["live"]["answerable"],
                          unanswerable["state"]["word"]), (10_000.0, False, "needs you"))

    def test_a_hook_asking_without_an_answerable_rule_reads_needs_you(self):
        seat = self.hook_asking("eps")
        for screen in ("claude-permission-pane.txt", "claude-question-scrolled-pane.txt"):
            with self.subTest(screen):
                seat.show(screen)
                out = self.why("eps")
                self.assertEqual(out.splitlines()[0], "eps  needs you")
                self.assertIn("authority: hook  rule: PermissionRequest", out)
                record = self.seat_record("eps")
                self.assertEqual((record["word"], record["answerable"]), ("needs you", False))


if __name__ == "__main__":
    unittest.main()
