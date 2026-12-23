"""A seat's wait is over once its plan is done, and its line calls live only what is confirmed.

On 24 Oct 2026 a seat's last run merged and went live, finishing its plan, while its `ak wait`
named another seat's unrelated run: nothing woke it to write its final message, and the wait
kept it `working` for three days.  Now the tick's wait pass (`watch.wait_over`) also ends a wait
whose seat's own work is done (`watch.work_live`): one line at its quiet prompt, once,
held while a run of its own still waits on its live check or a plan line is open, and `ak wait`
from such a seat is refused.  A health window running out, or a project without `health:`, ends
it as well, so the line says the plan is done and calls a merge live only on its run's `live_at`.
The fixture is fixtures.seats: a temporary HOME, a fake tmux and pane.
"""

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from fixtures.seats import NOW, SEAT, SENDER, Seats
from agentkit import config, orch, record, watch

REPO = Path(__file__).resolve().parents[1]
AK_MAIN = runpy.run_path(str(REPO / "bin/ak"))["main"]
THEIRS, MINE = "20261024-0900-fix-api", "20261024-0800-acme-docs"
OVER = "your wait is over. Decide the next step."
MERGED = {"state": "pass", "verdict": "PASS", "merged": True, "finished_at": NOW - 60}
HEALTH = {"health": {"command": "curl -fsS https://acme.test/ok"}}


class WaitEndsWhenPlanDone(Seats):
    def setUp(self):
        super().setUp()
        config.plan_path(SEAT).write_text("- [x] the docs build\n")
        self.receipt(THEIRS, SENDER, state="running", finished_at=None)
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 300})

    def receipt(self, name, seat, **state):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        record.save_state(directory, {"run_id": name, "title": f"Task {name}",
                                      "launched_session": seat, "repo": str(self.root / seat),
                                      "started_at": NOW - 600, **state})

    def ticked(self):
        """The lines one wait pass typed into the seat."""
        before = len(self.typed)
        self.tick()
        return self.typed[before:]

    def test_one_tick_types_the_line_once_and_the_wait_is_over_claiming_no_merge(self):
        self.assertEqual(self.ticked(), [f"your plan is done; {OVER}"])
        self.assertTrue(watch.seat_read(SEAT)["wait"]["over"])
        self.assertIsNone(watch.waiting_on(SEAT))
        self.assertEqual(self.ticked(), [])

    def test_a_run_of_its_own_awaiting_live_holds_the_line_until_it_is_live(self):
        self.receipt(MINE, SEAT, **MERGED, **HEALTH)
        self.assertEqual(self.ticked(), [])
        self.assertEqual(watch.waiting_on(SEAT)["on"], THEIRS)
        self.receipt(MINE, SEAT, **MERGED, **HEALTH, live_at=NOW - 10)
        self.assertEqual(self.ticked(),
                         [f"your plan is done and its merged changes are live; {OVER}"])

    def test_a_merge_past_its_health_window_or_without_health_is_unconfirmed(self):
        for fields in ({**HEALTH, "finished_at": NOW - watch.AFTER_MERGE_WINDOW - 60}, {}):
            with self.subTest(fields=fields):
                watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 300})
                self.receipt(MINE, SEAT, **{**MERGED, **fields})
                self.assertEqual(self.ticked(), ["your plan is done; live status is unconfirmed "
                                                 f"for 1 of its 1 merged changes; {OVER}"])

    def test_two_merges_confirmed_live_and_one_not_are_told_apart(self):
        for minute in (0, 2):
            self.receipt(f"20261024-080{minute}-acme-docs", SEAT, **MERGED, live_at=NOW - 30)
        self.assertEqual(self.ticked(),
                         [f"your plan is done and its merged changes are live; {OVER}"])
        # between the confirmed two, so neither the first record nor the last decides alone
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 300})
        self.receipt("20261024-0801-acme-docs", SEAT, **MERGED)
        self.assertEqual(self.ticked(), ["your plan is done; live status is unconfirmed for 1 "
                                         f"of its 3 merged changes; {OVER}"])

    def test_an_open_plan_line_keeps_the_wait(self):
        config.plan_path(SEAT).write_text(
            "- [ ] the docs build · check: `false` · acme · written 2026-10-24 12:00\n")
        self.assertEqual(self.ticked(), [])
        self.assertEqual(watch.waiting_on(SEAT)["on"], THEIRS)

    def test_a_gone_seat_is_told_without_reopening_and_reads_done(self):
        self.seat["exited"] = True
        with patch.object(orch, "ensure") as ensure:
            self.assertEqual(self.ticked(), [])
        ensure.assert_not_called()
        self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])
        self.assertEqual(watch.session_state(SEAT, NOW, session=self.seat, cfg=self.cfg)["word"],
                         "done")

    def test_ak_wait_from_such_a_seat_is_refused_and_writes_no_wait(self):
        watch.seat_write(SEAT, wait=None)
        err = io.StringIO()
        with patch.dict(os.environ, {config.SESSION_ENV: SEAT}), \
                patch.object(sys, "argv", [str(REPO / "bin/ak"), "wait", THEIRS]), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(AK_MAIN(), 1)
        self.assertEqual(err.getvalue().count("\n"), 1, err.getvalue())
        self.assertIsNone(watch.seat_read(SEAT).get("wait"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
