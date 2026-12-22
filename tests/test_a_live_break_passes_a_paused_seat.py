"""A break of a live project is told to a seat that is not paused (`watch.after_merge_seat`)."""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch, record, watch


class LiveBreaksPassAPausedSeat(Sandbox):
    def test_its_own_seat_then_the_other_one_of_that_project(self):
        merged = {"merged": True, "pr": "https://github.com/acme/app/pull/1"}
        for name in ("acme", "fix-api"):
            config.save_session(config.load(), name, "opus", ["opus"])
            (config.RUNS / name).mkdir()
            record.save_state(config.RUNS / name, {**merged, "launched_session": name})
        seats = [{"name": "acme", "created": 2}, {"name": "fix-api", "created": 1}]
        broke = {"launched_session": "acme"}, watch.after_merge_repo(merged["pr"])[3]
        with patch.object(orch, "sessions", return_value=seats), \
                patch.object(orch, "find", return_value=seats[0]):
            self.assertEqual(watch.after_merge_seat(*broke, None), seats[0])
            config.set_seat_paused("acme", True)
            self.assertEqual(watch.after_merge_seat(*broke, None), seats[1])
            config.update_session("acme", asleep=20, launched=10)
            self.assertEqual(watch.after_merge_seat(*broke, None), seats[1])
            self.assertEqual(watch.after_merge_seat(*broke, {"seat": 2}), seats[0])
            config.set_seat_paused("fix-api", True)
            self.assertIsNone(watch.after_merge_seat(*broke, None))


if __name__ == "__main__":
    unittest.main()
