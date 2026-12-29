"""Every working seat draws its tasks bar -- renamed, or without a plan -- and never `N running`.

The menu row and the seat's own status bar both read `menu.seat_progress`: the plan under the
seat's name or any name its rename pointers lead from, the newest written winning, else the
tasks of its unfinished jobs, else nothing at all. Offline: a temporary HOME, fake plans, jobs,
run records and rename pointers, `orch.tmux_out` patched; no tmux seat is ever started.
"""

import json
import os
import re
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, orch, run, statusbar, terminal, transitions, watch
from agentkit.guard import commands  # noqa: E402
from agentkit import record

NOW = 1_800_000_000
DAY = 86400
WAIT = {"reason": "spent", "since": NOW - 10, "until": NOW + 60, "continue": False}


class SeatBar(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.options = {}
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              return_value=("claude", "anthropic")))
        self.stack.enter_context(patch.object(watch, "pane_text", return_value="$ "))
        self.stack.enter_context(patch.object(menu.time, "time", return_value=NOW))

    def tmux(self, *args, **kwargs):
        for command in commands(args):
            if command[0] == "set-option" and "-u" not in command:
                self.options[command[command.index("-t") + 2]] = command[-1]
        return 0, ""

    def seat(self, name, was=None):
        """A seat by that name; `was` is the name it had before `ak orch rename`."""
        config.save_session(self.cfg, was or name, "fable", ["opus"],
                            {"repo": self.repo, "cwd": self.repo})
        if was:
            config.rename_session(was, name)
        seat = {"name": name, "repo": self.repo, "path": self.repo, "created": NOW - 5 * DAY,
                "attached": False, "exited": False, "legacy": False, "resumable": False}
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[seat]))
        return seat

    def going(self, run_id, owner, **changes):
        """A run the seat launched, still going: what keeps a seat working."""
        directory = config.RUNS / run_id
        directory.mkdir(parents=True)
        record.save_state(directory, {"run_id": run_id, "title": f"Task {run_id}", "state": "running",
                                   "verdict": None, "launched_session": owner, "reported": False,
                                   "repo": self.repo, "executor": "opus", "reviewer": "astra",
                                   "rounds": 2, "round_summaries": [], "finished_at": None,
                                   "started_at": NOW - 600, **changes})
        return directory

    def plan(self, name, done, total, at=None):
        path = config.plan_path(name)
        path.write_text("".join(["- [x] done\n"] * done + ["- [ ] todo\n"] * (total - done)))
        if at is not None:
            os.utime(path, (at, at))

    def job(self, job_id, seat, states, finished_at=None):
        directory = config.HOME / "jobs" / job_id
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps(
            {"job_id": job_id, "seat": seat, "started_at": NOW - DAY, "finished_at": finished_at,
             "tasks": [{"name": f"task-{n}.md", "state": state} for n, state in enumerate(states)]}))

    def drawn(self, seat):
        """(word, what the row says after it, the whole row, the status bar's line one as it reads)."""
        info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
        watch.announce_state(seat, cfg=self.cfg)
        row = "\n".join(terminal.plain(line) for line in menu.v5o_seat_blocks([info], 100)[0])
        last = row.partition(terminal.state_text(info["count"]) + " ")[2]
        return info["word"], last, row, re.sub(r"#\[[^\]]*\]", "", self.options[statusbar.TOP])

    def reading(self, seat, **facts):
        """The word announced on those facts, and which run readings deciding it made itself."""
        with ExitStack() as stack:
            spies = {name: stack.enter_context(patch.object(module, name, wraps=getattr(module, name)))
                     for module, name in ((record, "seat_runs"), (watch, "own_runs"),
                                          (transitions, "supersession_index"))}
            word = watch.announce_state(seat, cfg=self.cfg, **facts)["word"]
        return word, {name for name, spy in spies.items() if spy.called}

    def test_one_reading_supplies_the_word_and_its_task_squares(self):
        seat = self.seat("fix-api")
        directory = self.going("work", "fix-api", step="executor", step_at=NOW - 10)
        supplied = menu.seat_records("fix-api")
        record.save_state(directory, dict(record.read_state(directory), step="reviewer", step_at=NOW))
        with patch.object(menu, "run_records", side_effect=AssertionError), \
                patch.object(menu, "seat_records", side_effect=[supplied, menu.seat_records("fix-api")]) as view, \
                patch.object(menu, "own_tasks", wraps=menu.own_tasks) as tasks:
            for facts in ({}, dict(records=supplied), dict(records=[], mine=supplied)):
                tasks.reset_mock()
                answer = watch.announce_state(seat, cfg=self.cfg, **facts)
                self.assertEqual(answer["word"], "working")
                self.assertEqual(tasks.call_args.args[0][0][1]["step"], "executor")
            view.assert_called_once_with("fix-api")
            watch.announce_state(seat, cfg=self.cfg)
            self.assertEqual(tasks.call_args.args[0][0][1]["step"], "reviewer")

    def test_a_failed_compact_lookup_still_draws_the_tasks(self):
        seat = self.seat("fix-api")
        directory = self.going("work", "fix-api")
        with patch.object(record, "run_dirs", side_effect=OSError):
            watch.announce_state(seat, cfg=self.cfg, mine=[(directory, record.read_state(directory))])
            self.assertIn("■", self.options[statusbar.WHYS[1]])
        for failures in (1, 2):
            self.options.clear()
            with patch.object(record, "run_dirs", side_effect=[OSError] * failures + [[directory]]) as scans:
                watch.announce_state(seat, cfg=self.cfg)
                self.assertEqual(scans.call_count, failures + 1)
                self.assertIn("■", self.options[statusbar.WHYS[1]])

    def test_usage_wait_reuses_the_owned_reading_and_replacement_index(self):
        seat = self.seat("fix-api", was="api-fix")
        self.plan("fix-api", 1, 1)
        watch.seat_write("fix-api", usage_wait=WAIT)
        own = self.going("work", "api-fix")
        self.going("redo", "peer", state="pass", title="Task work", merged=True, finished_at=NOW - 5)
        # the peer's merge replaced a stalled run, so the wait has nothing to continue
        for state, word in (("stalled", "done"), ("running", "out of usage")):
            record.save_state(own, dict(record.read_state(own), state=state))
            records = menu.run_records()
            mine, index = watch.own_runs("fix-api", records), transitions.supersession_index(records)
            for facts, reads in ((dict(records=records, mine=mine, index=index), set()),
                                 (dict(mine=mine, index=index), set()),
                                 (dict(mine=mine), {"seat_runs", "supersession_index"}),
                                 (dict(index=index), {"seat_runs", "own_runs"})):
                self.assertEqual(self.reading(seat, **facts), (word, reads))
            # a second scan's runs decide it, and no scan is no evidence the wait is over
            for facts, failures, after in (({}, 1, word), (dict(mine=mine), 1, word), ({}, 2, "out of usage")):
                with patch.object(menu, "seat_records", side_effect=[OSError] * failures + [records]):
                    self.assertEqual(watch.announce_state(seat, cfg=self.cfg, **facts)["word"], after)

    def test_a_finished_plan_is_not_done_while_its_runs_cannot_be_read(self):
        seat = self.seat("fix-api")
        self.plan("fix-api", 1, 1, at=NOW - 30)
        own = self.going("work", "fix-api")
        for session in (seat, dict(seat, exited=True)):
            for state, word in (("stalled", "needs you"), ("pass", "done")):
                record.save_state(own, dict(record.read_state(own), state=state, merged=True,
                                            reported=True, finished_at=NOW - 60))
                with self.subTest(gone="exited" in session, state=state):
                    self.assertEqual(self.reading(session, number=1)[0], word)
                    with patch.object(menu, "seat_records", side_effect=OSError):
                        self.assertEqual(self.reading(session, number=1)[0], "idle")
                    self.assertEqual(watch.seat_read("fix-api")["word"], "idle")

    def test_a_renamed_seats_plan_under_its_old_name_draws_its_bar(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "api-fix")
        # the orchestrator inside still carries the old name, and goes on writing under it
        self.plan("api-fix", 3, 7)
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertRegex(last, r"^3 of 7 1 task [━╸]+─+$")
        self.assertIn(" 3 of 7", bar)
        self.assertEqual(watch.plan_progress("fix-api"), (3, 7))
        self.assertEqual(menu.seat_progress("fix-api"), (3, 7))

    def test_b_the_newer_of_two_plans_wins(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "fix-api")
        self.plan("fix-api", 1, 4, at=NOW - 3600)         # moved over by the rename, then left
        self.plan("api-fix", 5, 6, at=NOW - 60)           # written since, under the old name
        _, last, row, bar = self.drawn(seat)
        self.assertIn("5 of 6", last)
        self.assertIn("5 of 6", bar)
        self.plan("fix-api", 2, 4, at=NOW)                # now the new name's is the newer
        self.assertEqual(watch.plan_progress("fix-api"), (2, 4))
        _, last, row, bar = self.drawn(seat)
        self.assertIn("2 of 4", last)
        self.assertIn("2 of 4", bar)

    def test_c_without_a_plan_the_unfinished_jobs_draw_the_bar(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "fix-api")
        self.job("job-new", "fix-api", ["merged", "passed", "running", "queued"])
        self.job("job-old-name", "api-fix", ["skipped", "failed", "waiting"])   # resolves here
        self.job("job-finished", "fix-api", ["merged"] * 5, finished_at=NOW - DAY)
        # another seat's job is never this one's, even in a directory named after it
        self.job("fix-api", "web-portal", ["merged", "queued"])
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        # merged, passed and skipped are done, of every task of the two unfinished jobs
        self.assertRegex(last, r"^3 of 7 1 task [━╸]+─+$")
        self.assertIn(" 3 of 7", bar)
        self.assertEqual(menu.seat_progress("web-portal"), (1, 2))
        # a plan, once there is one, is what the bar reads
        self.plan("fix-api", 1, 2)
        self.assertIn("1 of 2", self.drawn(seat)[1])

    def test_d_going_runs_never_read_running(self):
        seat = self.seat("fix-api")
        for run_id in ("20260101-0900-one", "20260101-0901-two"):
            self.going(run_id, "fix-api")
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertNotIn("running", last)
        self.assertNotIn("running", row)
        self.assertNotIn("running", bar)
        self.job("job-new", "fix-api", ["merged", "running"])
        word, last, row, bar = self.drawn(seat)
        self.assertRegex(last, r"^1 of 2 2 tasks [━╸]+─+$")
        self.assertNotIn("running", row)
        self.assertNotIn("running", bar)

    def test_e_no_plan_and_no_job_is_a_line_with_nothing_done(self):
        seat = self.seat("fix-api")
        self.going("20260101-0900-going", "fix-api")
        self.job("job-finished", "fix-api", ["merged"], finished_at=NOW - DAY)
        self.job("fix-api", "web-portal", ["queued"])      # its directory's name is no owner
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertRegex(last, r"^no plan yet 1 task ─+$")
        self.assertIn(" no plan yet", bar)
        self.assertEqual(menu.seat_progress("fix-api"), (0, 0))
        # any word but idle draws its line where it has a plan, and never its reason
        self.assertRegex(menu.last_column("needs you", 3, 7), r"^[━╸]+─+ 3 of 7$")
        self.assertEqual(menu.last_column("done", 0, 0), "")
        self.assertEqual(menu.last_column("idle", 3, 7), "")

    def test_non_dict_health_on_a_merged_run_still_renders_the_seat(self):
        seat = self.seat("acme")
        merged = self.going("merged", "acme", state="pass", merged=True, finished_at=NOW - 30)
        path = merged / "run.json"
        base = json.loads(path.read_text())
        for bad in ("true", True, 1, ["cmd"], None):
            with self.subTest(health=bad):
                path.write_text(json.dumps({**base, "health": bad}))
                info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
                self.assertEqual(info["tasks"], [])
                self.assertFalse(watch.awaiting_live(record.read_state(merged), now=NOW))
                self.assertNotEqual(self.drawn(seat)[0], "working")
        self.going("queued-task", "acme", state="queued", slot_waiting=True)
        for bad in ("true", True, 1, ["cmd"], None):
            with self.subTest(queued=True, health=bad):
                path.write_text(json.dumps({**base, "health": bad}))
                info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
                self.assertIn((0, "waiting"), info["tasks"])
                self.assertEqual(self.drawn(seat)[0], "working")
                record.save_state(merged, {**record.read_state(merged), "health": bad})


if __name__ == "__main__":
    unittest.main(verbosity=2)
