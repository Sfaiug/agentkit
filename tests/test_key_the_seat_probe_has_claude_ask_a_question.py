"""6h must see Claude's question as the menu does, answer it and await the end of the turn."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time
import unittest

from fixtures import fakeadapter
from fixtures.akbin import Home, REAL_TMUX
from fixtures.akseat import FIXTURES, Seat

PROBE = Path(__file__).with_name("probe_seat.py").resolve()
CARD = (FIXTURES / "claude-2.1.341-question-pane.txt").read_text()
# A changed hint under the options leaves the named bottom rule reading as a composer.
# Without that rule the screen decides nothing, so the hook alone decides.
CHANGED = CARD.replace("to navigate", "to move")
UNFRAMED = CHANGED.rsplit("\n", 2)[0] + "\n"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SeatQuestion(unittest.TestCase):
    def start(self, harness="claude", model="opus"):
        self.home = self.enterContext(Home())
        fakeadapter.install(self.home, **{harness: "pass"})

        def frame(kind):
            # Leave room for the probe's longest line even in a short capture.
            return "\n" * 20 + (FIXTURES / f"{harness}-{kind}-pane.txt").read_text()

        self.prompt = frame("prompt")
        self.seat = Seat(self.home, model=model, screen=self.prompt)
        pool = self.enterContext(ThreadPoolExecutor(1))
        self.done = pool.submit(self.home.run, sys.executable, str(PROBE), "acme", "--wait", "3")
        self.seat.wait_lines(1, bound=15)
        self.seat.show(frame("working"))
        self.seat.wait_lines(2, bound=15)
        self.seat.show(self.prompt)

    def hook(self, event):
        self.home.write(".agentkit/state/hook-acme.json", {
            "session": "acme", "event": event, "at": time.time(),
            "kind": "AskUserQuestion" if event in ("PermissionRequest", "PostToolUse") else ""})

    def ask(self, card, event):
        self.start()
        lines = self.seat.wait_lines(3, bound=15)
        self.assertIn("AskUserQuestion", lines[2])
        self.hook(event)
        self.seat.show(card)
        return "".join(line + "\r" for line in lines)

    def test_enter_selects_the_first_option_even_when_only_the_hook_reads_the_question(self):
        for card in (CARD, UNFRAMED):
            with self.subTest(framed=card == CARD):
                typed = self.ask(card, "PermissionRequest")
                self.seat.wait_lines(4, bound=15)
                self.hook("Stop")
                self.seat.show(self.prompt)
                done = self.done.result()
                self.assertEqual(done.code, 0, done.err)
                self.assertEqual(self.seat.typed(), typed + "\r")

    def test_a_drawn_question_read_otherwise_fails_without_answering(self):
        for card, event, state in ((CHANGED, "PermissionRequest", "at_prompt"),
                                   (UNFRAMED, "UserPromptSubmit", "working")):
            with self.subTest(state=state):
                typed = self.ask(card, event)
                done = self.done.result()
                self.assertEqual(done.code, 1, done.err)
                self.assertIn("asking", done.err.splitlines()[0])
                self.assertIn(f"state='{state}'", done.err.splitlines()[0])
                self.assertIn("to move · enter to select", done.err)
                self.assertEqual(self.seat.typed(), typed)

    def test_the_composer_alone_does_not_end_the_turn(self):
        self.ask(CARD, "UserPromptSubmit")
        self.seat.wait_lines(4, bound=15)
        self.hook("PostToolUse")
        self.seat.show(self.prompt)
        done = self.done.result()
        self.assertEqual(done.code, 1, done.err)
        self.assertIn("at_prompt", done.err)
        self.assertIn("hook='working'", done.err)

    def test_muse_stops_after_the_two_lines(self):
        self.start("muse", "spark")
        done = self.done.result()
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(len(self.seat.lines()), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
