"""live_sync: which names in STATE and HOME dirty what, the seats' move marker, and a tracker
answering an idle poll from four stats.  Offline: a temporary HOME whose files are stamped long
ago, so a touch moves one, and a fake clock for the tracker, long after them unless a test says."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit import config, live_sync, themes  # noqa: E402

OLD = 10**18     # nanoseconds: 2001, long before any test runs


def change(**flags):
    return live_sync.empty_change() | flags


class ClassifyName(unittest.TestCase):
    def test_each_name_dirties_its_part_and_any_other_none(self):
        seat = change(seats={"acme"})
        for name, expected in {
                "seat-acme.json": seat, b"notify-acme.json": seat, "plan-acme.md": seat,
                "hook-fix-api.json": change(seats={"fix-api"}),
                b"session-acme.json": change(sessions=True, seats={"acme"}),
                "seats-moved": change(tmux=True, sessions=True), "runs-moved": change(runs=True),
                "usage.json": change(usage=True), "watch.json": change(watch=True),
                themes.KEPT: change(kept=True), **dict.fromkeys([
                    "config.toml", Path("seat-acme.json"), None, "", b"", "seat-acme\0.json",
                    b"seat-\0.json", "seat-\ud800.json", "seat-acme.json.tmp", "seat-acme.lock",
                    "session-acme.json.lock", "card-acme.json", "seat-.json", "state/seat-acme.json"
                ])}.items():
            with self.subTest(name):
                self.assertEqual(live_sync.classify_name(name), expected)
                self.assertEqual(live_sync.classify_name(name, home=True),
                                 change(config=True) if name == "config.toml" else None)
        first = live_sync.merge_change(live_sync.classify_name("seat-acme.json"), None)
        self.assertIs(live_sync.merge_change(first, change(seats={"fix-api"}, tmux=True)), first)
        self.assertEqual(first, change(seats={"acme", "fix-api"}, tmux=True))
        self.assertEqual(live_sync.classify_name("seat-acme.json"), seat)    # a fresh dict


class Tracker(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="live-sync-")))
        self.enterContext(patch.object(config, "HOME", home))
        self.enterContext(patch.object(live_sync, "time")).time_ns.side_effect = lambda: self.now
        self.now, self.grain, self.state = OLD * 10, 0, config.STATE    # every stamp settled
        self.state.mkdir()
        for name in ["seat-acme.json", "session-acme.json", "plan-acme.md", "notify-acme.json",
                     "usage.json", "runs-moved", "seats-moved", "../config.toml"]:
            (self.state / name).write_text("{}")
            os.utime(self.state / name, ns=(OLD, OLD))
        self.tracker = live_sync.ChangeTracker()
        self.assertTrue(self.tracker.poll()["all"])

    def poll(self):
        """A poll after STATE's stamp moved, as a change in a later grain of its clock moves it."""
        self.grain += 1
        os.utime(self.state, ns=(OLD + self.grain, OLD + self.grain))
        return self.tracker.poll()

    def test_each_replace_deletion_and_touch_names_its_change(self):
        seat = change(seats={"acme"})
        for name, expected in [
                ("seat-acme.json", seat), ("plan-acme.md", seat), ("notify-acme.json", seat),
                ("session-acme.json", change(sessions=True, seats={"acme"})),
                ("usage.json", change(usage=True)), ("../config.toml", change(config=True))]:
            with self.subTest(name):
                (self.state / "new").write_text("[]")
                (self.state / "new").replace(self.state / name)     # whole, as ak writes
                self.assertEqual(self.poll(), expected)
        (self.state / "session-acme.json").unlink()
        self.assertEqual(self.poll(), change(sessions=True, seats={"acme"}))
        config.runs_moved_path().touch()
        self.assertEqual(self.poll(), change(runs=True))
        for act in [live_sync.touch_seats_moved, live_sync.seats_moved_path().unlink,
                    live_sync.touch_seats_moved]:     # updates the marker, deletes it, makes it
            act()
            self.assertEqual(self.poll(), change(tmux=True, sessions=True))

    def test_temporaries_locks_and_passing_errors_pass(self):
        for name in ["seat-acme.json.tmp", "session-acme.lock", "verify-acme.lock", "notes.txt"]:
            (self.state / name).write_text("")
        self.assertIsNone(self.poll())
        with patch.object(config, "HOME", Path(os.devnull)):    # no STATE can be made under it
            self.assertIsNone(live_sync.touch_seats_moved())
        os.utime(self.state / "seat-acme.json", ns=(OLD + 1, OLD + 1))   # in place: only full
        with patch.object(os, "listdir", side_effect=OSError("a passing error")):
            self.assertIsNone(self.tracker.poll(full=True))
        self.assertEqual(self.tracker.poll(), change(seats={"acme"}))    # read again

    def test_an_idle_poll_stats_four_and_a_change_its_stamp_misses_is_found_once_due(self):
        self.now = OLD              # each stamp newer than the clock: unsettled
        self.assertIsNone(self.poll())
        os.utime(self.state / "seat-acme.json", ns=(OLD + 1, OLD + 1))   # in place: no stamp moves
        self.assertIsNone(self.tracker.poll())      # not due: four stats alone, no read finds it
        self.now = OLD * 10
        self.assertEqual(self.tracker.poll(), change(seats={"acme"}))
        os.utime(self.state / "seat-acme.json", ns=(OLD + 2, OLD + 2))   # settled now: only full
        self.assertIsNone(self.tracker.poll())
        self.assertEqual(self.tracker.poll(full=True), change(seats={"acme"}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
