"""A read of the runs for the menu's frame does no work whose answer it already has: a running
run whose record or log was written within the hour is not walked through for its newest file,
the sandbox and each path a run names are resolved once a pass, and the seat many runs name is
followed through its renames once.

The owner's report (18 Oct 2026): ak still took well over a second to its first frame.  With a
few thousand runs, each read resolved the sandbox again for every run, walked every file of
every busy run, and read the record of the seat a run named once for each run.  Offline: a
temporary HOME, the clock and the files' times chosen; nothing walks a real run.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses  # noqa: E402
from agentkit import config, menu, orch, parsed, record, run as run_mod, watch  # noqa: E402

NOW = 100000


def run(name, at, **state):
    """A running run whose every file was last written at `at`."""
    directory = config.RUNS / name
    directory.mkdir(parents=True)
    record.save_state(directory, {"run_id": name, "state": "running", **state})
    (directory / "log.txt").write_text("step\n")
    for path in directory.iterdir():
        os.utime(path, (at, at))
    return directory


class SkipsKnownWork(Sandbox):
    def test_a_busy_run_is_not_walked_and_a_quiet_one_still_says_how_long(self):
        busy, quiet = run("busy", NOW - 60), run("quiet", NOW - 2 * 3600)
        walks = self.stack.enter_context(patch.object(watch, "run_last_write",
                                                      wraps=watch.run_last_write))
        self.assertIsNone(menu.silent_for_run(busy, record.read_state(busy), now=NOW))
        self.assertEqual(menu.silent_for_run(quiet, record.read_state(quiet), now=NOW), "2h")
        self.assertEqual([call.args[0].name for call in walks.call_args_list], ["quiet"])

    def test_a_quiet_run_is_walked_once_a_minute_and_a_written_record_needs_none(self):
        quiet = run("quiet", NOW - 2 * 3600)
        walks = self.stack.enter_context(patch.object(watch, "run_last_write",
                                                      wraps=watch.run_last_write))
        clock = self.stack.enter_context(patch.object(menu.time, "monotonic", return_value=1000.0))
        state = record.read_state(quiet)
        self.assertEqual([menu.silent_for_run(quiet, state, now=NOW) for _ in range(3)], ["2h"] * 3)
        self.assertEqual(walks.call_count, 1)
        clock.return_value += menu.WALK_EVERY
        self.assertEqual(menu.silent_for_run(quiet, state, now=NOW), "2h")
        self.assertEqual(walks.call_count, 2)
        clock.return_value += menu.WALK_EVERY
        os.utime(quiet / "run.json", (NOW - 60, NOW - 60))
        self.assertIsNone(menu.silent_for_run(quiet, state, now=NOW))
        self.assertEqual(walks.call_count, 2)

    def test_the_sandbox_and_each_path_resolve_once_a_pass(self):
        states = [{"task": str(config.RUNS / f"run-{n}" / "task.md"), "repo": "/c/acme"}
                  for n in range(20)]
        smoke = {"task": str(config.TMP / "smoke-1" / "task.md")}
        (config.TMP / "other").mkdir(parents=True)
        (config.TMP / "smoke-2").symlink_to(config.TMP / "other")
        beside = {"task": str(config.TMP / "smoke-2" / "task.md")}  # resolves to `other`
        resolve = self.stack.enter_context(patch.object(menu.os.path, "realpath",
                                                        wraps=os.path.realpath))
        resolved = {}
        self.assertEqual([menu.smoke_run(state, resolved) for state in [*states, smoke, beside]],
                         [False] * 20 + [True, False])
        self.assertEqual(resolve.call_count, 1 + 20 + 1 + 2)    # the sandbox, then each path

    def test_a_link_that_loops_in_the_sandbox_names_no_run_of_the_suite_s(self):
        smoke = config.TMP / "smoke-3"
        smoke.mkdir(parents=True)
        (smoke / "loop").symlink_to("loop")
        for path in (smoke / "loop", smoke / "gone" / ".." / "loop"):
            for key in ("task", "repo"):
                with self.subTest(path=path, key=key):
                    self.assertFalse(menu.smoke_run({key: str(path)}))

    def test_a_parent_step_cannot_erase_a_loop_in_an_owner_s_task_link(self):
        smoke = config.TMP / "smoke-3"
        smoke.mkdir(parents=True)
        (smoke / "task.md").write_text("# acme\n")
        (smoke / "loop").symlink_to("loop")
        target = str(smoke / "loop") + "/../task.md"
        task = self.root / "task.md"
        task.symlink_to(target)
        for value in (target, str(task), "~/task.md"):
            for key in ("task", "repo"):
                with self.subTest(path=value, key=key):
                    self.assertFalse(menu.smoke_run({key: value}))

    def test_filing_follows_each_seat_s_renames_once(self):
        runs = [{"launched_session": name, "repo": "/c/acme"}
                for name in ("acme-api", "acme-docs") * 15]
        follows = self.stack.enter_context(patch.object(config, "resolve_session",
                                                        wraps=config.resolve_session))
        orch.file_projectless([{"name": "acme-api"}], runs)
        self.assertEqual(sorted(call.args[0] for call in follows.call_args_list),
                         ["acme-api", "acme-docs"])

    def test_a_cold_pr_with_a_deep_field_still_appears(self):
        pr = "https://github.com/other/widget/pull/7"
        directory = self.ended("foreign", owner="seat", foreign=True, pr=pr)
        path = directory / "run.json"
        prefix = path.read_text().rstrip()[:-1] + ', "extra": '

        def direct(depth):  # one frame like own_prs before it began reusing records
            path.write_text(prefix + "[" * depth + "1" + "]" * depth + "}")
            return record.read_state(directory)

        low, high = 1, 100_000
        while high - low > 1:
            middle = (low + high) // 2
            if direct(middle):
                low = middle
            else:
                high = middle
        self.assertEqual(direct(low)["pr"], pr)
        with patch.object(watch, "pages", return_value=([], None)):
            self.assertEqual(watch.own_prs({"own": {}}, "me", self.fail), {pr: "seat"})

    def test_read_only_sweeps_reuse_current_runs_without_filling_the_cache(self):
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.stack.enter_context(patch.object(watch, "pages", return_value=([], None)))
        config.save_session(self.cfg, "seat", "opus", ["astra"], {"cwd": str(self.root)})

        pr1 = "https://github.com/other/widget/pull/7"
        pr2 = "https://github.com/other/widget/pull/9"
        pr3 = "https://github.com/other/widget/pull/10"
        bystander = self.ended("bystander", owner="seat", finished_at=NOW - 7200,
                               handed_back=True, reported=True)
        foreign = self.ended("foreign", owner="seat", finished_at=NOW - 7200,
                             handed_back=True, reported=True, foreign=True, pr=pr1)

        # Cold miss: all screening passes work without inserting into the cache.
        self.assertIsNone(parsed.kept(bystander / "run.json", record._state))
        self.assertIsNone(parsed.kept(foreign / "run.json", record._state))
        logs = []
        self.assertEqual(watch.own_prs({"own": {}}, "me", self.fail), {pr1: "seat"})
        self.assertEqual(watch.sweep_preexisting(logs.append, now=NOW), 0)
        watch.resume_waiting(dry_run=True, log=logs.append, now=NOW)
        self.assertEqual(len(list(record.sweep_records())), 2)
        self.assertIsNone(parsed.kept(bystander / "run.json", record._state))
        self.assertIsNone(parsed.kept(foreign / "run.json", record._state))

        waiting = self.ended("waiting", owner="seat", state="waiting", finished_at=NOW - 60,
                             worktree=str(self.root / "gone"),
                             waiting_on={"ref": "origin/main", "sha": "a" * 40})
        job_wait = self.ended("job-wait", owner="seat", state="waiting", job_id="job-1",
                              finished_at=NOW - 60, worktree=str(self.root / "gone"))
        preexisting = self.ended("old-ending", owner="seat", finished_at=NOW - 7200)

        # Warm the cache, then run each pass: unchanged records are never reopened.
        warmed = record.runs_now()
        with parses() as opened:
            self.assertCountEqual(list(record.sweep_records()), warmed)
            self.assertEqual(watch.own_prs({"own": {}}, "me", self.fail), {pr1: "seat"})
        self.assertEqual(opened, [])

        dry_logs = []
        with parses() as opened:
            watch.resume_waiting(dry_run=True, log=dry_logs.append, now=NOW)
        self.assertEqual(opened, [])
        self.assertTrue(any("would interrupt waiting" in line for line in dry_logs), dry_logs)

        # Real waiting work still reads fresh before interrupting; bystanders stay closed.
        wait_logs = []
        with parses() as opened:
            watch.resume_waiting(log=wait_logs.append, now=NOW)
        self.assertEqual(opened, ["waiting", "waiting"])  # locked read in record() + write lock
        self.assertEqual(record.read_state(waiting)["state"], "interrupted")

        # Single-run job path still reads fresh directly.
        job_logs = []
        with parses() as opened:
            watch.resume_waiting(dry_run=True, log=job_logs.append, now=NOW, run=job_wait)
        self.assertEqual(opened, ["job-wait"])
        self.assertTrue(any("would interrupt job-wait" in line for line in job_logs), job_logs)

        # Re-warm after `waiting` changed, then exercise sweep_preexisting's locked-read fallback:
        # mark_delivery must not mutate the earlier shared record in place.
        record.runs_now()
        shared_pre = parsed.kept(preexisting / "run.json", record._state)[1]
        shared_before = dict(shared_pre)
        real_read = record.read_state
        missed = []

        def drop_first_locked(run_dir, *args, **kwargs):
            locked = f"{run_dir}/{record.DELIVERY_LOCK}" in record.held_locks()
            if run_dir == preexisting and locked and not missed:
                missed.append(True)
                return None
            return real_read(run_dir, *args, **kwargs)

        sweep_logs = []
        with patch.object(record, "read_state", side_effect=drop_first_locked), parses() as opened:
            self.assertEqual(watch.sweep_preexisting(sweep_logs.append, now=NOW), 1)
        self.assertTrue(missed)
        self.assertEqual(opened, ["old-ending"])
        self.assertEqual(shared_pre, shared_before)
        self.assertEqual(record.read_state(preexisting)["handback_note"], watch.PREEXISTING_NOTE)

        # Re-warm `old-ending`: a warm quiet preexisting sweep opens nothing at all.
        record.runs_now()
        with parses() as opened:
            self.assertEqual(watch.sweep_preexisting(logs.append, now=NOW), 0)
        self.assertEqual(opened, [])

        # Replacement, new cold file, and unreadable record all take effect across passes
        # without reopening unchanged runs or growing the cache.
        wt = self.root / "worktree"
        wt.mkdir()
        cached_before = {key for key in parsed._KEPT if key[1] is record._state}
        record.save_state(bystander, {**record.read_state(bystander), "foreign": True, "pr": pr2,
                                      "handed_back": False, "reported": False})
        record.save_state(waiting, {**record.read_state(waiting), "state": "waiting",
                                    "worktree": str(wt)})
        added = self.ended("added", owner="seat", finished_at=NOW - 7200,
                           handed_back=True, reported=True, foreign=True, pr=pr3)
        (foreign / "run.json").write_text('{"state":')

        with parses() as opened:
            self.assertEqual(watch.own_prs({"own": {}}, "me", self.fail),
                             {pr2: "seat", pr3: "seat"})
        self.assertEqual(sorted(opened), ["added", "bystander", "foreign", "waiting"])

        # Replaced waiting run still reads fresh before resuming when upstream moves.
        resume_logs = []
        with patch.object(watch.transitions, "upstream_sha", return_value="b" * 40), \
                patch.object(run_mod, "spawn_bg", return_value=0) as spawn, \
                parses() as opened:
            watch.resume_waiting(log=resume_logs.append, now=NOW)
        spawn.assert_called_once()
        self.assertNotIn("old-ending", opened)
        self.assertNotIn("job-wait", opened)
        self.assertEqual(opened.count("waiting"), 3)  # replaced miss + record() + write lock
        self.assertEqual(record.read_state(waiting)["waiting_resume_at"], NOW)

        with parses() as opened:
            self.assertEqual(watch.sweep_preexisting(logs.append, now=NOW), 1)
        self.assertNotIn("old-ending", opened)
        self.assertNotIn("job-wait", opened)
        self.assertEqual(record.read_state(bystander)["handback_note"], watch.PREEXISTING_NOTE)
        self.assertIsNone(parsed.kept(added / "run.json", record._state))
        self.assertEqual({key for key in parsed._KEPT if key[1] is record._state}, cached_before)


if __name__ == "__main__":
    unittest.main()
