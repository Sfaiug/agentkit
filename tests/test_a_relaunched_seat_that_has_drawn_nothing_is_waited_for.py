"""A relaunched seat whose pane reads blank is waited for past INBOX_WARMUP, up to BLANK_WAIT.

In-process, driving `watch.continue_turns` with a fake tmux and `tests/fixtures/clock.py`.
"""

from pathlib import Path
import sys, unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import watch
from test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready import (
    CODEX_PROMPT, LOADING, RelaunchedPromptReady, SEAT)

SENT = [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={SEAT}:", "Enter")]
BLANK = "\n  \n\n"


class RelaunchedBlank(RelaunchedPromptReady):
    def tmux(self, *args, timeout=None, **_kw):
        if args[0] == "capture-pane":
            self.screens = [self.drawn if self.clock.now >= self.drawn_at else BLANK]
        return super().tmux(*args, timeout=timeout, **_kw)

    def typed(self, drawn_at=float("inf"), drawn=CODEX_PROMPT):
        """What the pass that begins as the relaunch is back types, the pane blank till `drawn_at`."""
        self.drawn_at, self.drawn = self.clock.now + drawn_at, drawn
        self.mark_moved()
        watch.continue_turns(self.cfg, lambda _: None, accounts=True)
        return self.sent()

    def test_blank_for_sixteen_seconds_then_at_prompt_is_typed_once(self):
        self.assertEqual(self.typed(16), SENT)

    def test_blank_throughout_types_nothing(self):
        self.assertEqual(self.typed(), [])

    def test_loading_screen_throughout_sleeps_no_longer_than_wait(self):
        waited, wait_prompt = [], watch._wait_prompt

        def measured(session, harness, wait):
            before = len(self.clock.sleeps)
            wait_prompt(session, harness, wait)
            waited.append((sum(self.clock.sleeps[before:]), wait))
        with patch.object(watch, "_wait_prompt", measured):
            self.assertEqual(self.typed(0, LOADING), [])
        [(slept, wait)] = waited
        self.assertLessEqual(slept, wait)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RelaunchedBlank(n) for n in loader.getTestCaseNames(RelaunchedBlank) if n in vars(RelaunchedBlank))


if __name__ == "__main__":
    unittest.main(verbosity=2)
