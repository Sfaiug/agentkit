"""live_sync: which names in STATE and HOME dirty what, the seats' move marker, and a tracker
answering an idle poll from four stats.  Offline: a temporary HOME whose files are stamped long
ago, so a touch moves one; the tracker's clock is faked only where its stamp must have settled."""

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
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
        self.assertEqual(live_sync.classify_name("config.toml", home=True), change(config=True))
        self.assertIsNone(live_sync.classify_name("usage.json", home=True))

    def test_each_call_is_fresh_and_merges(self):
        first = live_sync.classify_name("seat-acme.json")
        self.assertIs(live_sync.merge_change(first, None), first)
        self.assertIs(live_sync.merge_change(first, change(seats={"fix-api"}, tmux=True)), first)
        self.assertEqual(first, change(seats={"acme", "fix-api"}, tmux=True))
        self.assertEqual(live_sync.classify_name("seat-acme.json"), change(seats={"acme"}))


class Tracker(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="live-sync-")))
        self.enterContext(patch.object(config, "HOME", home))
        self.state = config.STATE
        for name in ["seat-acme.json", "session-acme.json", "plan-acme.md", "notify-acme.json",
                     "usage.json", "runs-moved", "seats-moved"]:
            self.write(self.state / name)
        self.write(home / "config.toml")
        self.tracker = live_sync.ChangeTracker()
        self.assertTrue(self.tracker.poll()["all"])
        self.assertIsNone(self.tracker.poll())

    def write(self, path, text="{}"):
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text)
        os.utime(temporary, ns=(OLD, OLD))
        os.replace(temporary, path)

    def test_each_replace_names_its_change(self):
        state, seat = self.state, change(seats={"acme"})
        for path, expected in [
                (state / "seat-acme.json", seat), (state / "plan-acme.md", seat),
                (state / "notify-acme.json", seat), (state / "usage.json", change(usage=True)),
                (state / "session-acme.json", change(sessions=True, seats={"acme"})),
                (config.HOME / "config.toml", change(config=True))]:
            with self.subTest(path.name):
                self.write(path, "[changed]")
                self.assertEqual(self.tracker.poll(), expected)

    def test_deletions_markers_and_files_ignored(self):
        (self.state / "session-acme.json").unlink()
        self.assertEqual(self.tracker.poll(), change(sessions=True, seats={"acme"}))
        config.runs_moved_path().touch()
        self.assertEqual(self.tracker.poll(), change(runs=True))
        moved = change(tmux=True, sessions=True)
        live_sync.touch_seats_moved()                    # updates the marker
        self.assertEqual(self.tracker.poll(), moved)
        live_sync.seats_moved_path().unlink()
        self.assertEqual(self.tracker.poll(), moved)
        live_sync.touch_seats_moved()                    # makes it again
        self.assertEqual(self.tracker.poll(), moved)
        for name in ["seat-acme.json.tmp", "session-acme.lock", "verify-acme.lock", "notes.txt"]:
            (self.state / name).write_text("")
        self.assertIsNone(self.tracker.poll())
        with patch.object(config, "HOME", Path(os.devnull)):    # no STATE can be made under it
            self.assertIsNone(live_sync.touch_seats_moved())

    def test_full_poll_finds_a_file_changed_in_place(self):
        # with the stamp settled, an idle poll reads only STATE and the three files beside it
        with patch.object(live_sync, "time", SimpleNamespace(time_ns=lambda: OLD * 10)):
            tracker = live_sync.ChangeTracker(self.state, config.HOME)
            self.assertTrue(tracker.poll()["all"])
            os.utime(self.state / "seat-acme.json", ns=(OLD + 1, OLD + 1))
            self.assertIsNone(tracker.poll())
            self.assertEqual(tracker.poll(full=True), change(seats={"acme"}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
