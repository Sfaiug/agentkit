"""A line marked for an earlier launch is not typed into the pane a later launch started."""

from contextlib import contextmanager
from pathlib import Path
import sys, unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import config, notify, orch, watch
from test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready import (
    RelaunchedPromptReady, SEAT)


class EarlierLaunchMarkNotTyped(RelaunchedPromptReady):
    def _launch(self, started_ok=True):
        def start(_n, _m, _c, _cmd, _s, started=lambda: None, _still=None, _unsent=None):
            if not started_ok:
                raise config.Error("no pane")
            started()

        with patch.object(orch, "_start_harness", side_effect=start):
            orch.launch(SEAT, "astra", self.root, ["codex"], None)

    def _typed_lines(self):
        return [args[-1] for args in self.sent() if "-l" in args]

    def test_relaunch_clears_earlier_mark_under_lock_until_new_mark(self):
        watch.relaunched(SEAT, "codex", watch.MOVED_LINE, self.clock.time(), launched=False)
        lock, before_unlock = notify.session_lock, []

        @contextmanager
        def spy_lock(name, wait=True):
            with lock(name, wait=wait) as held:
                try: yield held
                finally: before_unlock.append(watch.seat_read(held).get("midturn"))

        with patch.object(notify, "session_lock", spy_lock):
            self._launch()
        watch.continue_turns(self.cfg, lambda _: None)
        self.assertEqual((before_unlock, self.sent()), ([None], []))
        watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE, self.clock.time(), launched=False)
        for _ in range(2): watch.continue_turns(self.cfg, lambda _: None)
        self.assertEqual((self._typed_lines(), watch.seat_read(SEAT).get("midturn")),
                         ([watch.MIDTURN_LINE], None))

    def test_launch_that_never_starts_keeps_earlier_mark(self):
        watch.relaunched(SEAT, "codex", watch.MOVED_LINE, self.clock.time(), launched=False)
        mark = watch.seat_read(SEAT)["midturn"]
        with self.assertRaises(config.Error): self._launch(started_ok=False)
        self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)

    def test_gone_or_replaced_mark_at_send_lock_types_nothing_whatever_its_at(self):
        lock = notify.session_lock
        for shape in ("fresh", "no_back", "aged"):
            for change in ("gone", "replaced"):
                with self.subTest(shape=shape, change=change):
                    self.calls.clear()
                    at = self.clock.time() - (20 if shape == "aged" else 0)
                    watch.relaunched(SEAT, "codex", watch.MOVED_LINE, at, launched=False)
                    if shape == "no_back":
                        mark = watch.seat_read(SEAT)["midturn"]
                        mark.pop("back", None)
                        watch.seat_write(SEAT, midturn=mark)
                    switched = []

                    @contextmanager
                    def before_lock(name, wait=True):
                        if not switched:
                            switched.append(True)
                            if change == "gone": watch.seat_write(SEAT, midturn=None)
                            else: watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE,
                                                   self.clock.time(), launched=False)
                        with lock(name, wait=wait) as held: yield held

                    with patch.object(notify, "session_lock", before_lock):
                        watch.continue_turns(self.cfg, lambda _: None)
                    self.assertEqual(self.sent(), [])
                    if change == "replaced":
                        watch.continue_turns(self.cfg, lambda _: None)
                        self.assertEqual(self._typed_lines(), [watch.MIDTURN_LINE])
                    else:
                        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_current_mark_is_typed_once(self):
        watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE, self.clock.time(), launched=False)
        for _ in range(2): watch.continue_turns(self.cfg, lambda _: None)
        self.assertEqual((self._typed_lines(), watch.seat_read(SEAT).get("midturn")),
                         ([watch.MIDTURN_LINE], None))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(EarlierLaunchMarkNotTyped(n)
                              for n in loader.getTestCaseNames(EarlierLaunchMarkNotTyped)
                              if n in vars(EarlierLaunchMarkNotTyped))


if __name__ == "__main__":
    unittest.main(verbosity=2)
