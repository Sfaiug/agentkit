"""The changes of a seat marked first stand before the other seats' in `land.line`."""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from test_delivery_project_match import SEAT, ProjectMatchFixture
from agentkit import config, job, land, record, run


class FirstSeatsLandFirst(Sandbox):
    def line(self):
        return [directory.name for directory, _ in land.line(Path("line"))]

    def test_the_mark_orders_what_is_not_yet_green(self):
        config.save_session(config.load(), "acme", "opus", ["opus"], {"created": 10})
        for joined, (name, seat, state, wait) in enumerate((
                ("other", "fix-api", {}, {}), ("failed-twice", "acme", {"landing_reds": 2}, {}),
                ("damaged-count", "acme", {"landing_reds": "2"}, {}),
                ("gone-seat", "acme", {"seat_created": 9}, {}),
                ("mine", "acme", {}, {}), ("failed-once", "acme", {"landing_reds": 1}, {}),
                ("repair", None, {"repair": {"target": "main"}}, {}),
                ("green", "fix-api", {}, {"land": "tree"}))):
            (config.RUNS / name).mkdir()
            record.save_state(config.RUNS / name, {
                "run_id": name, "launched_session": seat, "seat_created": 10,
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


class ARunKeepsItsOwnSeat(ProjectMatchFixture):
    def test_a_seat_that_takes_the_name_has_only_what_it_launches(self):
        def seat(name, created):
            config.save_session(self.cfg, name, "opus", ["opus"], {"created": created})

        def made(directory):
            return record.read_state(directory)["seat_created"]

        seat(SEAT, 10)
        own, _ = self.capture(self.b_md)
        self.assertEqual(run.main([str(self.a_md), str(self.o_md), "--bg"]), 0)
        directory, = job.job_dirs()
        saved = job.read_job(directory)

        def step(number):
            return job.job_start_task(self.cfg, directory, saved["tasks"][number], saved["opts"],
                                      lambda _: None)[0]

        seat(SEAT, 20)
        seat("fix-web", 30)
        self.assertEqual((made(own), made(step(0))), (10, 10))
        with patch.dict(os.environ, {config.SESSION_ENV: "fix-web"}):     # it resumed the job
            self.assertEqual(made(step(1)), 30)
        fix = config.RUNS / "fix"
        fix.mkdir()
        (fix / "task.md").write_text(self.b_md.read_text())
        run.launch_for_seat(fix, record.read_state(own), {"followup": {"run": own.name}}, self.cfg)
        self.assertEqual(made(fix), 10)
        self.clear()
        self.assertEqual(made(self.capture(self.b_md)[0]), 20)


if __name__ == "__main__":
    unittest.main()
