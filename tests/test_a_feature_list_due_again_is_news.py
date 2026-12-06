"""A menu's watcher and the warm reader (`agentkit/warm.py`) read again only when `Live.recorded`
changes, and only a read asks a project's feature `list` again: one due again is news, in every
cycle, to whichever snapshot a reader throttled by its CPU last took."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import menu
from fixtures.sandbox import Sandbox


class Due(Sandbox):
    def setUp(self):
        super().setUp()
        self.now, pending = 0.0, []
        self.stack.enter_context(patch.dict(menu._SWITCHES, clear=True))
        self.stack.enter_context(patch.object(menu.motion, "moment", lambda: self.now))
        self.stack.enter_context(patch.object(
            menu, "features_run", return_value=([{"id": "export"}], "")))   # always the same
        self.stack.enter_context(patch.object(menu.threading, "Thread", lambda target, args, **_kw:
                                              SimpleNamespace(start=lambda: pending.append(args))))
        self.live, self.acme = menu.Live(self.cfg), self.root / "acme"
        self.addCleanup(self.live.close)

        def read(every=menu.FEATURES_EVERY):    # a read, and the list it asks landing
            menu.switches(self.acme, every)
            while pending:
                menu._list_switches(*pending.pop())
        self.read = read

    def test_each_due_list_is_news_to_any_snapshot_before_it(self):
        self.read()
        quiet = self.live.recorded()
        self.now = menu.FEATURES_EVERY - 1
        self.assertEqual(self.live.recorded(), quiet)
        self.now = menu.FEATURES_EVERY
        due = self.live.recorded()
        self.assertNotEqual(due, quiet)         # an idle reader reads, and its read asks
        self.read()                             # ... and the list answers the same
        self.now = 2 * menu.FEATURES_EVERY
        self.assertNotEqual(self.live.recorded(), due)  # a reader that slept through all that

    def test_a_features_screens_asks_are_no_news_when_answered_the_same(self):
        self.read()
        quiet = self.live.recorded()
        for _ in range(3):
            self.now += menu.TICK
            self.read(menu.TICK)
            self.assertEqual(self.live.recorded(), quiet)

    def test_a_due_list_is_tried_again_after_a_read_that_raises(self):
        self.read()
        self.live.seen = self.live.recorded()
        self.now = menu.FEATURES_EVERY
        failure = OSError("read raised before asking for the feature list")
        with patch.object(self.live, "read",
                          side_effect=[failure, lambda *_a, **_kw: self.read()]) as read:
            with self.assertRaises(OSError) as raised:
                self.live.poll()
            self.assertIs(raised.exception, failure)
            self.assertEqual(read.call_count, 1)
            self.assertFalse(self.live.drain())
            self.now += menu.STIR
            self.assertTrue(self.live.poll())
            self.assertEqual(read.call_count, 2)
            self.assertTrue(self.live.drain())


if __name__ == "__main__":
    unittest.main()
