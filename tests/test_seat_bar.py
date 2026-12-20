"""Every working seat draws its tasks bar -- renamed, or without a plan -- and never `N running`.

The menu row and the seat's own status bar both read `menu.seat_progress`: the plan under the
seat's name or any name its rename pointers lead from, the newest written winning, else the
tasks of its unfinished jobs, else nothing at all. Offline: a temporary HOME, fake plans, jobs,
run records and rename pointers, `orch.tmux_out` patched; no tmux seat is ever started.
"""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, orch, parsed, record, statusbar, terminal, watch
from agentkit.guard import commands  # noqa: E402

NOW = 1_800_000_000
DAY = 86400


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

    def going(self, run_id, owner):
        """A run the seat launched, still going: what keeps a seat working."""
        directory = config.RUNS / run_id
        directory.mkdir(parents=True)
        record.save_state(directory, {"run_id": run_id, "title": f"Task {run_id}", "state": "running",
                                   "verdict": None, "launched_session": owner, "reported": False,
                                   "repo": self.repo, "executor": "opus", "reviewer": "astra",
                                   "rounds": 2, "round_summaries": [], "finished_at": None,
                                   "started_at": NOW - 600})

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
        """(word, the row's last column, the whole row, the status bar's line one as it reads)."""
        info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
        watch.announce_state(seat, cfg=self.cfg)
        row = "\n".join(terminal.plain(line) for line in menu.v5o_seat_blocks([info], 100)[0])
        last = menu._last_text(info, menu.v5o_column_widths([info], 100)["sent"])
        return info["word"], last, row, re.sub(r"#\[[^\]]*\]", "", self.options[statusbar.TOP])

    def working_bar(self, seat):
        answer = watch.announce_state(seat, cfg=self.cfg)
        self.assertEqual(answer["word"], "working")
        self.assertEqual(watch.seat_read(seat["name"])["word"], "working")
        self.assertEqual(self.options["set-titles-string"], f"{seat['name']} · working")
        return re.sub(r"#\[[^\]]*\]", "", self.options[statusbar.WHY])

    def test_one_reading_supplies_the_word_and_its_task_squares(self):
        seat = self.seat("fix-api")
        self.going("work", "fix-api")
        directory = config.RUNS / "work"
        state = dict(record.read_state(directory), step="executor", step_at=NOW - 10)
        record.save_state(directory, state)
        decide = watch.session_state

        def turn(*args, **facts):
            answer = decide(*args, **facts)
            record.save_state(directory, dict(state, step="reviewer", step_at=NOW))
            return answer

        with patch.object(watch, "session_state", side_effect=turn), \
                patch.object(menu, "seat_records", wraps=menu.seat_records) as view:
            self.assertIn("■□□", self.working_bar(seat))
            view.assert_called_once_with("fix-api")
        self.assertIn("■■□", self.working_bar(seat))

    def test_a_failed_compact_lookup_still_draws_the_tasks(self):
        seat = self.seat("fix-api")
        self.going("work", "fix-api")
        with patch.object(menu, "seat_records", side_effect=OSError):
            self.assertIn("■□□", self.working_bar(seat))

    def test_a_first_bar_uses_the_recovered_scan_even_if_the_run_then_finishes(self):
        seat = self.seat("fix-api")
        self.going("work", "fix-api")
        directory = config.RUNS / "work"
        finished = dict(record.read_state(directory), state="pass", verdict="PASS", finished_at=NOW)
        decide = watch.session_state

        def finish(*args, **facts):
            answer = decide(*args, **facts)
            record.save_state(directory, finished)
            return answer

        scans = [OSError, OSError, [directory], [directory]]
        with patch.object(record, "run_dirs", side_effect=scans), \
                patch.object(watch, "session_state", side_effect=finish):
            self.assertIn("■□□", self.working_bar(seat))

    def unreadable_runs(self, error=OSError):
        opening = Path.open

        def reopen(path, *args, **kwargs):
            if path.name == "run.json" and path.parent.parent == config.RUNS:
                raise error("temporary read failure")
            return opening(path, *args, **kwargs)

        return patch.object(Path, "open", reopen)

    def test_a_changed_unreadable_run_does_not_hide_an_unchanged_worker(self):
        seat = self.seat("fix-api")
        self.going("work", "fix-api")
        self.going("later", "fix-api")
        later = config.RUNS / "later"
        with patch.object(parsed, "FRESH", 0):
            self.assertEqual(self.working_bar(seat).count("■□□"), 2)
            record.save_state(later, dict(record.read_state(later), state="pass", verdict="PASS",
                                          finished_at=NOW))
            with self.unreadable_runs():
                self.assertEqual(self.working_bar(seat).count("■□□"), 1)

    def test_a_failed_reopen_still_draws_the_cached_run(self):
        seat = self.seat("fix-api")
        self.going("work", "fix-api")
        receipt = config.RUNS / "work" / "run.json"
        with patch.object(parsed, "FRESH", 0):
            self.assertIn("■□□", self.working_bar(seat))
            with self.unreadable_runs():
                self.assertIn("■□□", self.working_bar(seat))
            record.save_state(receipt.parent, dict(record.read_state(receipt.parent), step="reviewer"))
            self.assertIn("■■□", self.working_bar(seat))
            with self.unreadable_runs():
                self.assertIn("■■□", self.working_bar(seat))
            for error in (OSError, PermissionError):
                # A new process has just the saved summaries and the full census.
                menu.run_records()
                menu._RUN_RECORDS.close()
                menu._SEAT_RECORDS.close()
                menu._RUN_RECORDS = menu._SEAT_RECORDS = None
                parsed.forget(receipt, record._state)
                parsed.forget(receipt, record.seat_summary)
                with self.subTest(error=error), self.unreadable_runs(error):
                    self.assertIn("■■□", self.working_bar(seat))

    def test_a_writer_blocking_compact_table_creation_leaves_matching_full_rows_readable(self):
        seat = self.seat("fix-api")
        self.going("work", "fix-api")
        directory = config.RUNS / "work"
        with patch.object(parsed, "FRESH", 0):
            menu.run_records()
            menu._RUN_RECORDS.close()
            menu._RUN_RECORDS = None
            parsed.forget(directory / "run.json", record._state)
            with closing(sqlite3.connect(config.STATE / menu.RUN_RECORDS)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                with self.unreadable_runs():
                    self.assertIn("■□□", self.working_bar(seat))
                record.save_state(directory, dict(record.read_state(directory), state="pass",
                                                  verdict="PASS", finished_at=NOW))
                with self.unreadable_runs():
                    self.assertEqual(menu.seat_tasks("fix-api"), [])

    def test_a_renamed_seats_plan_under_its_old_name_draws_its_bar(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "api-fix")
        # the orchestrator inside still carries the old name, and goes on writing under it
        self.plan("api-fix", 3, 7)
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertRegex(last, r"^[━╸]+─+ 3 of 7 · 1 task$")
        self.assertIn(last, row)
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
        self.assertIn(last, row)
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
        self.assertRegex(last, r"^[━╸]+─+ 3 of 7 · 1 task$")
        self.assertIn(last, row)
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
        self.assertRegex(last, r"^[━╸]+─+ 1 of 2 · 2 tasks$")
        self.assertNotIn("running", row)
        self.assertNotIn("running", bar)

    def test_e_no_plan_and_no_job_is_a_line_with_nothing_done(self):
        seat = self.seat("fix-api")
        self.going("20260101-0900-going", "fix-api")
        self.job("job-finished", "fix-api", ["merged"], finished_at=NOW - DAY)
        self.job("fix-api", "web-portal", ["queued"])      # its directory's name is no owner
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertRegex(last, r"^─+ no plan yet · 1 task$")
        self.assertIn(last, row)
        self.assertIn(" no plan yet", bar)
        self.assertEqual(menu.seat_progress("fix-api"), (0, 0))
        # any word but idle draws its line where it has a plan, and never its reason
        self.assertRegex(menu.last_column("needs you", 3, 7), r"^[━╸]+─+ 3 of 7$")
        self.assertEqual(menu.last_column("done", 0, 0), "")
        self.assertEqual(menu.last_column("idle", 3, 7), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
