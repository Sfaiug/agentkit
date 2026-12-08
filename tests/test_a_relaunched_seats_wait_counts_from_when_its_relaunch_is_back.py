"""A relaunched seat's wait for its prompt counts from when its relaunch is back, not `at`."""

from contextlib import contextmanager
from pathlib import Path
import sys, unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import watch
from test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready import (
    CODEX_PROMPT, LOADING, RelaunchedPromptReady, SEAT)

SENT = [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={SEAT}:", "Enter")]


class RelaunchedWaitFromBack(RelaunchedPromptReady):
    def setUp(self):
        super().setUp()
        self.ready_at, self.on_capture = self.clock.now, None

    def tmux(self, *args, timeout=None, **_kw):
        if args[0] == "capture-pane":
            self.on_capture and self.on_capture(timeout)
            self.screens = [CODEX_PROMPT if self.clock.now >= self.ready_at else LOADING]
        return super().tmux(*args, timeout=timeout, **_kw)

    def _marked(self, delay):
        at = self.clock.now
        self.clock.now += delay
        mark = self.mark_moved(at)
        self.ready_at = self.clock.now + 3
        return at, mark

    def test_wait_counts_from_when_relaunch_is_back(self):
        at, mark = self._marked(9)
        watch.continue_turns(self.cfg, lambda _: None, accounts=True)
        self.assertEqual((mark["at"], mark["back"], self.sent(), watch.seat_read(SEAT).get("midturn")), (at, at + 9, SENT, None))

    def test_mark_without_back_counts_from_at(self):
        _, mark = self._marked(9)
        mark.pop("back")
        watch.seat_write(SEAT, midturn=mark)
        watch.continue_turns(self.cfg, lambda _: None, accounts=True)
        self.assertEqual((self.sent(), watch.seat_read(SEAT).get("midturn")), ([], mark))

    def test_wait_counts_from_later_of_at_and_back(self):
        at, mark = self._marked(0)
        watch.seat_write(SEAT, midturn={**mark, "back": at - 9})
        watch.continue_turns(self.cfg, lambda _: None, accounts=True)
        self.assertEqual((self.sent(), watch.seat_read(SEAT).get("midturn")), (SENT, None))

    def test_back_is_sampled_under_seat_lock(self):
        lock = watch.seat_lock
        @contextmanager
        def delayed(name):
            self.clock.now += 8
            with lock(name): yield
        with patch.object(watch, "seat_lock", delayed): at, mark = self._marked(8)
        watch.continue_turns(self.cfg, lambda _: None, accounts=True)
        self.assertEqual((mark["back"], self.sent()), (at + 16, SENT))

    def test_superseded_mark_during_wait_types_only_the_latest_line(self):
        for post_wait in (False, True):
            self.calls.clear()
            at = self.clock.now
            self.clock.now += 9
            watch.relaunched(SEAT, "codex", watch.MOVED_LINE, at, launched=False)
            self.on_capture = lambda to, at=at, pw=post_wait: (
                self.clock.now >= at + 11 and (not pw or to is None) and (
                    setattr(self, "on_capture", None)
                    or watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE, at + 10, launched=False)))
            self.ready_at = at + 12
            for _ in range(2): watch.continue_turns(self.cfg, lambda _: None)
            self.assertEqual([a[-1] for a in self.sent() if "-l" in a], [watch.MIDTURN_LINE])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RelaunchedWaitFromBack(n) for n in loader.getTestCaseNames(RelaunchedWaitFromBack) if n in vars(RelaunchedWaitFromBack))


if __name__ == "__main__":
    unittest.main(verbosity=2)
