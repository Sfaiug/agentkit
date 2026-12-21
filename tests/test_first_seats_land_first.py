"""The changes of a seat marked first stand before the other seats' in `land.line`."""

from pathlib import Path
import unittest

from fixtures.sandbox import Sandbox
from agentkit import config, land, record


class FirstSeatsLandFirst(Sandbox):
    def line(self):
        return [directory.name for directory, _ in land.line(Path("line"))]

    def test_the_mark_orders_what_is_not_yet_green(self):
        config.save_session(config.load(), "acme", "opus", ["opus"], {"created": 10})
        for joined, (name, seat, state, wait) in enumerate((
                ("other", "fix-api", {}, {}), ("failed-twice", "acme", {"landing_reds": 2}, {}),
                ("damaged-count", "acme", {"landing_reds": "2"}, {}),
                ("gone-seat", "acme", {"started_at": 9}, {}),
                ("mine", "acme", {}, {}), ("failed-once", "acme", {"landing_reds": 1}, {}),
                ("repair", None, {"repair": {"target": "main"}}, {}),
                ("green", "fix-api", {}, {"land": "tree"}))):
            (config.RUNS / name).mkdir()
            record.save_state(config.RUNS / name, {
                "run_id": name, "launched_session": seat, "started_at": 10,
                "state": "waiting", **state,
                "waiting_on": {"line": "line", "joined": joined, **wait}})
        joined = ["green", "repair", "other", "failed-twice", "damaged-count", "gone-seat",
                  "mine", "failed-once"]
        self.assertEqual(self.line(), joined)
        config.set_seat_first("acme", True)
        config.rename_session("acme", "build")
        self.assertEqual(self.line(), ["green", "repair", "mine", "failed-once", "other",
                                       "failed-twice", "damaged-count", "gone-seat"])
        config.session_path("build").write_text("{")    # damaged, it says nothing
        self.assertEqual(self.line(), joined)


if __name__ == "__main__":
    unittest.main()
