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
    read = None     # where set, a capture at `read(start, timeout)`: (pane or None, seconds taken)

    def tmux(self, *args, timeout=None, **_kw):
        if args[0] == "capture-pane" and self.read:
            pane, took = self.read(self.clock.now, timeout)
            self.calls.append((args, timeout))
            self.clock.now += took
            return (124, "") if pane is None else (0, pane)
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
        with patch.object(watch, "_wait_prompt", wraps=watch._wait_prompt) as waited:
            self.assertEqual(self.typed(0, LOADING), [])
        self.assertLessEqual(sum(self.clock.sleeps), waited.call_args.args[2])    # all the pass slept

    def captured(self, wait, read):
        """The timeouts of the captures `_wait_prompt` makes, each read by `read`."""
        self.read = read
        watch._wait_prompt(self.seat, "codex", wait)
        return [timeout for args, timeout in self.calls if args[0] == "capture-pane"]

    def test_a_capture_not_given_after_a_blank_read_counts_against_wait(self):
        self.assertEqual(self.captured(2, lambda _, t: (None, t) if self.calls else (BLANK, 0)), [2, 2])

    def test_no_capture_is_made_with_nothing_left_of_wait(self):
        reads = iter([(LOADING, 0), (BLANK, 0.375)])
        self.assertEqual(self.captured(0.75, lambda *_: next(reads)), [0.75, 0.25])

    def test_a_capture_running_over_blank_wait_stays_within_both(self):
        at, drawn = self.clock.now, self.clock.now + watch.BLANK_WAIT - watch.SENT_POLL
        self.captured(4, lambda start, _: (LOADING, 2.5 if start == drawn else 0) if start >= drawn else (BLANK, 0))
        self.assertLessEqual(self.clock.now - at, 4 + watch.BLANK_WAIT + watch.SENT_POLL)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RelaunchedBlank(n) for n in loader.getTestCaseNames(RelaunchedBlank) if n in vars(RelaunchedBlank))


if __name__ == "__main__":
    unittest.main(verbosity=2)
