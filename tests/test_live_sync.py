"""live_sync: what each name in STATE and HOME dirties, the seats' move marker, and a tracker
answering an idle poll from four stats.  Offline: a temporary HOME, its files stamped long ago."""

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
        first = live_sync.classify_name("seat-acme.json")
        self.assertIs(live_sync.merge_change(first, None), first)
        self.assertIs(live_sync.merge_change(first, change(seats={"fix-api"}, tmux=True)), first)
        self.assertEqual(first, change(seats={"acme", "fix-api"}, tmux=True))
        self.assertEqual(live_sync.classify_name("seat-acme.json"), seat)    # a fresh dict


class Tracker(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="live-sync-")))
        self.enterContext(patch.object(config, "HOME", home))
        self.state = config.STATE
        self.state.mkdir()
        for name in ["seat-acme.json", "session-acme.json", "plan-acme.md", "notify-acme.json",
                     "usage.json", "runs-moved", "seats-moved", "../config.toml"]:
            (self.state / name).write_text("{}")
            os.utime(self.state / name, ns=(OLD, OLD))
        self.tracker = live_sync.ChangeTracker()
        self.assertTrue(self.tracker.poll()["all"])

    def settle(self):
        """STATE stamped long ago and read: its next change moves the stamp, as in a later grain."""
        os.utime(self.state, ns=(OLD, OLD))
        self.assertIsNone(self.tracker.poll())

    def test_each_replace_deletion_and_touch_names_its_change(self):
        seat, state = change(seats={"acme"}), self.state
        for path, expected in [
                (state / "seat-acme.json", seat), (state / "plan-acme.md", seat),
                (state / "notify-acme.json", seat), (state / "usage.json", change(usage=True)),
                (state / "session-acme.json", change(sessions=True, seats={"acme"})),
                (config.HOME / "config.toml", change(config=True))]:
            with self.subTest(path.name):
                self.settle()
                path.with_name("new").write_text("[]")
                path.with_name("new").replace(path)     # whole, as ak writes
                self.assertEqual(self.tracker.poll(), expected)
        self.settle()
        (state / "session-acme.json").unlink()
        self.assertEqual(self.tracker.poll(), change(sessions=True, seats={"acme"}))
        config.runs_moved_path().touch()
        self.assertEqual(self.tracker.poll(), change(runs=True))
        moved = change(tmux=True, sessions=True)
        for act in [live_sync.touch_seats_moved, live_sync.seats_moved_path().unlink,
                    live_sync.touch_seats_moved]:     # updates the marker, deletes it, makes it
            act()
            self.assertEqual(self.tracker.poll(), moved)

    def test_idle_temporaries_locks_and_no_state(self):
        self.assertIsNone(self.tracker.poll())
        for name in ["seat-acme.json.tmp", "session-acme.lock", "verify-acme.lock", "notes.txt"]:
            (self.state / name).write_text("")
        self.assertIsNone(self.tracker.poll(full=True))      # every file read: none of these counts
        with patch.object(config, "HOME", Path(os.devnull)):    # no STATE can be made under it
            self.assertIsNone(live_sync.touch_seats_moved())
        self.state.rename(self.state.with_name("old"))
        self.state.write_text("")                           # a file where STATE was holds nothing
        self.assertEqual(self.tracker.poll(), change(
            seats={"acme"}, sessions=True, usage=True, runs=True, tmux=True))

    def test_only_full_sees_a_change_that_moves_no_stamp(self):
        os.utime(self.state / "seat-acme.json", ns=(OLD + 1, OLD + 1))   # in place: STATE's stays
        self.assertIsNone(self.tracker.poll())      # four stats alone: a read of the files finds it
        self.assertEqual(self.tracker.poll(full=True), change(seats={"acme"}))
        os.utime(self.state / "seat-acme.json", ns=(OLD + 2, OLD + 2))
        with patch.object(os, "listdir", side_effect=OSError("a passing error")):
            self.assertIsNone(self.tracker.poll(full=True))
        self.assertEqual(self.tracker.poll(), change(seats={"acme"}))    # cut short: read again


if __name__ == "__main__":
    unittest.main(verbosity=2)
