"""A run's bar redress (`handback.publish_seat`) announces the seat of that very name under its
lock, which a rename takes too: a rename landing between finding the seat and announcing it would
write the seat file back under the name it retired.  The name is the one tmux holds, never
resolved: no seat record, readable or not, sends it to another seat or stops it.
"""

import sys
from pathlib import Path
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, handback, notify, orch, watch


class PublishSeatUnderLock(Sandbox):
    def published(self, seats, name="fix-api", announce=None):
        """The names of the seats announced for `name` among `seats`."""
        announced = []

        def announcing(seat, **_kw):
            announced.append(seat["name"])
            announce and announce(seat)

        with patch.object(orch, "sessions", return_value=seats), \
                patch.object(watch, "announce_state", side_effect=announcing):
            handback.publish_seat(name)
        return announced

    def test_a_seat_is_announced_under_the_lock_its_rename_takes(self):
        def rename(seat):
            with notify.session_lock(seat["name"], wait=False) as free:
                self.assertIsNone(free)
        self.assertEqual(self.published([{"name": "fix-api"}], announce=rename), ["fix-api"])

    def test_the_runs_are_read_once_no_draw_is_deciding_that_seat(self):
        reads = []

        def read():
            with config.seat_file_lock(config.seat_state_path("fix-api").with_suffix(".announce"),
                                       wait=False) as free:
                reads.append(free)
            return []
        with patch.object(orch, "sessions", return_value=[{"name": "fix-api"}]):
            handback.publish_seat("fix-api", read)
        self.assertEqual(reads, [False], "a draw's newer runs would be overwritten by older ones")

    def test_a_seat_renamed_away_is_left_to_its_rename(self):
        config.session_path("fix-api").write_text("{}\n")
        config.rename_session("fix-api", "parse-api")
        self.assertEqual(self.published([{"name": "parse-api"}]), [])
        self.assertFalse(config.seat_state_path("fix-api").exists())

    def test_the_seat_of_that_very_name_is_announced_whatever_the_records_say(self):
        config.session_path("fix-api").write_text("{}\n")
        self.assertEqual(self.published([{"name": "fix api"}, {"name": "fix-api"}], name="fix api"),
                         ["fix api"])
        config.session_path("fix-api").write_text("{\n")
        config.session_path("parse-api").write_text("{\n")
        notify.outbox().mkdir(exist_ok=True)
        (notify.outbox() / "pending.clear").write_text('{"session": "parse-api", "prefix": "x"}\n')
        for name in ("fix-api", "test-api"):
            with self.subTest(name=name):
                self.assertEqual(self.published([{"name": name}], name=name), [name])

    def test_a_seat_reached_only_by_finds_slug_fallback_is_left_alone(self):
        self.assertEqual(self.published([{"name": "fix-api"}], name="fix api"), [])


if __name__ == "__main__":
    unittest.main()
