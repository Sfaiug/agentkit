"""Removing a past session (`p`, `x`, `Remove`) waits through `menu.waited` with the keyboard kept
(`back=False`): past the card's fade, the page's title, `removing fix-api` beside the spinner, no
`esc back`, and the header rule's rainbow gliding past `motion.WAIT` with its characters
unchanged; keys sent meanwhile are let go, and once the removal ends the list is the one it would
have been with no key sent, without `fix-api` and with no line of the removal's own.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: `AK_BIN` in a
true-colour terminal (tests/fixtures/akterm.py) with `AK_MOTION_CLOCK` held, the removal held on
a FIFO `.agentkit/runs/<id>/run.json` its stop reads, answered on release, the wait judged as
tests/test_key_reading_run_history_moves_the_rule.py judges one.
"""

import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER
from test_key_past_sessions_by_day import KEYS, opened
import test_key_reading_run_history_moves_the_rule as history
from test_key_reading_run_history_moves_the_rule import OFFLINE, lines, settled

HEAD = "agentkit · past sessions"
DOING = "removing fix-api"
GONE = lambda screen: KEYS in screen and "fix-api" not in screen


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RemovingAPastSessionMovesTheRule(unittest.TestCase):
    at, let_go, wait_rule, assert_waiting = (history.ReadingRunHistoryMovesTheRule.at,
                                             history.ReadingRunHistoryMovesTheRule.let_go,
                                             history.ReadingRunHistoryMovesTheRule.wait_rule,
                                             history.ReadingRunHistoryMovesTheRule.assert_waiting)

    def removing(self, term):
        term.keys("x")
        term.wait("› ✓ Keep")
        term.keys("Down")
        term.wait("› × Remove")
        term.keys("Enter")

    def test_removing_a_past_session_moves_the_rule_and_drops_keys(self):
        unheld, plain, _ = opened(self, COLORTERM="truecolor", **OFFLINE)
        self.addCleanup(unheld.tmux, "respawn-pane", "-k", "-t", plain.pane, "sleep 86400",
                        server=SERVER)
        self.removing(plain)
        expected = settled(plain.wait(GONE))

        home, term, _ = opened(self, held=1000.0, COLORTERM="truecolor", **OFFLINE)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        clock = Path(home.env["AK_MOTION_CLOCK"])
        held = home.path / ".agentkit/runs/hold-remove/run.json"   # read by the stop: it blocks
        held.parent.mkdir(parents=True)
        os.mkfifo(held)
        began = 1010.0
        self.at(clock, began)
        self.removing(term)
        # past the card's fade (motion.LEAVES, 0.2 s) in small steps, so the wait begins near began
        deadline = time.monotonic() + 30
        while DOING not in (shown := term.screen()):
            self.assertLess(time.monotonic(), deadline, f"no wait for the removal:\n{shown}")
            began += 0.05
            self.at(clock, began)
            time.sleep(0.05)
        self.assert_waiting(shown, HEAD, DOING)
        still = term.screen(colours=True).rstrip("\n").split("\n")[1]
        chars = lines(shown)[1]
        self.assertEqual(chars, "─" * len(chars))
        rule = still
        for moment in (0.5, 1.0):     # past motion.WAIT (0.15 s), then a later moment
            self.at(clock, began + moment)
            rule = self.wait_rule(term, rule, f"the rule did not move at {moment}")
            self.assertNotEqual(rule, still)
            self.assertEqual(lines(term.screen())[1], chars)
        for moment, key in zip((1.4, 1.8, 2.2), ("Escape", "x", "Enter")):
            term.keys(key)            # had it been kept: the page left, a card, a reopening
            self.at(clock, began + moment)
            rule = self.wait_rule(term, rule, f"the wait did not keep moving after {key}")
            self.assert_waiting(term.screen(), HEAD, DOING)
        self.let_go(held)
        term.wait(GONE)
        self.at(clock, began + 10.0)      # past the list's rise back up
        got = term.wait(GONE)
        self.assertNotIn("removed fix-api", got)
        self.assertEqual(settled(got), expected)


if __name__ == "__main__":
    unittest.main()
