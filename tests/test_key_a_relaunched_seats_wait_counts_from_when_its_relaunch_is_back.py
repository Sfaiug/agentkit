"""A relaunched seat's wait for its prompt counts from when its relaunch is back, not `at`.

In-process, on the fake tmux and injected clock of
`test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready`.
"""

import sys, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import watch
from test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready import (
    CODEX_PROMPT, LOADING, RelaunchedPromptReady, SEAT,
)


class RelaunchedWaitFromBack(RelaunchedPromptReady):
    def setUp(self):
        super().setUp()
        self.ready_at = self.clock.now

    def tmux(self, *args, timeout=None, **_kw):
        if args[0] == "capture-pane":
            self.screens = [CODEX_PROMPT if self.clock.now >= self.ready_at else LOADING]
        return super().tmux(*args, timeout=timeout, **_kw)

    def test_wait_counts_from_when_relaunch_is_back(self):
        at = self.clock.now
        self.clock.now += 9
        mark = self.mark_moved(at)
        self.assertEqual((mark["at"], mark["back"]), (at, at + 9))
        self.ready_at = self.clock.now + 3
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE),
                                       ("-t", f"={SEAT}:", "Enter")])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_mark_without_back_counts_from_at(self):
        at = self.clock.now
        self.clock.now += 9
        mark = self.mark_moved(at)
        mark.pop("back")
        watch.seat_write(SEAT, midturn=mark)
        self.ready_at = self.clock.now + 3
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [])
        self.assertEqual(sum(self.clock.sleeps), 1.0)
        self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)

    def test_wait_counts_from_later_of_at_and_back(self):
        at = self.clock.now
        mark = self.mark_moved(at)
        watch.seat_write(SEAT, midturn={**mark, "back": at - 9})
        self.ready_at = self.clock.now + 3
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE),
                                       ("-t", f"={SEAT}:", "Enter")])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(
        RelaunchedWaitFromBack(name) for name in loader.getTestCaseNames(RelaunchedWaitFromBack)
        if name in vars(RelaunchedWaitFromBack))


if __name__ == "__main__":
    unittest.main(verbosity=2)
