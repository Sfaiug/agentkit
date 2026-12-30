"""A read costs the open runs it looks at: the 6,000 at rest add one listing of plain strings, and
a record that did not change has its paths resolved only at a full read.

In-process, for what no black-box check can see, as tests/test_run_records_read_once.py is; the
screen-level bound is tests/test_key_an_open_screen_at_rest_costs_little.py.  A cost is
`time.thread_time`, against the same thread doing what a read used to, so a slow host raises both.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import SHM, Sandbox
from agentkit import behind, config, deliver, gitcall, menu, open_runs, parsed, record, transitions, watch

RUNS = 6000
OPEN = 5
WEEK = 7 * 86400


def write(directory, *, ago=0, **extra):
    """A run's record naming paths of its own, written `ago` seconds ago."""
    directory.mkdir(parents=True, exist_ok=True)
    state = {"run_id": directory.name, "state": "pass", "repo": str(directory / "repo"),
             "task": str(directory / "task.md"), **extra}
    temporary = directory / "run.tmp"
    temporary.write_text(json.dumps(state))
    temporary.replace(directory / "run.json")
    if ago:
        written = time.time() - ago
        os.utime(directory / "run.json", (written, written))


def read():
    return menu.run_records(rest_may_lag=True)


def fresh():
    """What a reader that has seen nothing finds."""
    return open_runs.Reader().read(menu.attended, lambda *_: None)


def later(reads=1):
    """Past the next full read, for `reads` of them."""
    clock = open_runs.time.monotonic
    return patch.object(open_runs.time, "monotonic",
                        lambda: clock() + reads * (open_runs.CEILING + 1))


@contextmanager
def resolving():
    """The paths `os.path.realpath` is asked of meanwhile."""
    real, paths = os.path.realpath, []

    def counting(path, **kw):
        paths.append(path)
        return real(path, **kw)

    with patch.object(os.path, "realpath", counting):
        yield paths


class ReadOfTheOpenRuns(Sandbox):
    @classmethod
    def setUpClass(cls):
        cls.runs = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=SHM)))
        for n in range(RUNS):
            write(cls.runs / f"rest-{n:04}", ago=WEEK)

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(config, "RUNS", self.runs))
        # Every run here was written long before, so `parsed` keeps it and it is at rest; full
        # reads wait for `later`, however long this host took over the first.
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.stack.enter_context(patch.object(open_runs, "SHARE", 1e-9))
        self.open = [config.RUNS / f"open-{n}" for n in range(OPEN)]
        for directory in self.open:
            write(directory, ago=WEEK, state="running")
        self.first = read()

    def tearDown(self):
        # Only the resting files are shared. One test takes one away.
        for path in self.runs.iterdir():
            if not path.name.startswith("rest-"):
                shutil.rmtree(path) if path.is_dir() else path.unlink()

    def moved(self, change):
        """`change` to the directory of runs, its stat changed for certain: two changes inside
        one tick of the filesystem's clock can leave it reading the same, as `parsed` says."""
        change()
        info = os.stat(config.RUNS)
        os.utime(config.RUNS, ns=(info.st_atime_ns, info.st_mtime_ns + 1))

    def test_a_lock_file_costs_a_listing_of_strings(self):
        names = [str(directory) for directory, _ in self.first]
        # as a read did: new Paths against those of the last list, which have been compared before
        kept = [Path(name) for name in names]
        self.assertEqual(kept, [Path(name) for name in names])
        reads, yardsticks = [], []
        for n in range(3):
            self.moved((config.RUNS / f"merge-{n}.lock").touch)
            began = time.thread_time()
            found = read()
            reads.append(time.thread_time() - began)
            self.assertIs(found, self.first)
            began = time.thread_time()
            listed = [Path(name) for name in names]
            same = listed == kept
            yardsticks.append(time.thread_time() - began)
            self.assertTrue(same)
        self.assertLess(min(reads) * 3, min(yardsticks), (reads, yardsticks))

    def test_only_a_changed_record_or_a_full_read_resolves_paths(self):
        with resolving() as paths:
            for _ in range(3):
                read()
        self.assertEqual(paths, [])

        changed = self.open[0]
        write(changed, ago=WEEK, state="running", round=2)
        with resolving() as paths:
            self.assertEqual(dict(read())[changed]["round"], 2)
        # and the sandbox they are held against, once for the read
        self.assertLessEqual(set(paths), {str(changed / "repo"), str(changed / "task.md"),
                                          config.TMP})
        self.assertIn(str(changed / "task.md"), paths)

        with resolving() as paths, later():
            read()
        for directory in (config.RUNS / "rest-0000", config.RUNS / f"rest-{RUNS - 1}", changed):
            self.assertIn(str(directory / "task.md"), paths)
            self.assertIn(str(directory / "repo"), paths)
        self.assertGreaterEqual(len(paths), 2 * (RUNS + OPEN))

    def test_a_symlink_that_moved_shows_by_the_next_full_read(self):
        smoke = config.TMP / "smoke-acme"
        smoke.mkdir(parents=True)
        link, directory = self.root / "link", self.open[0]
        link.symlink_to(self.root)
        write(directory, ago=WEEK, state="running", repo=str(link))
        self.assertIn(directory, dict(read()))
        link.unlink()
        link.symlink_to(smoke)
        self.assertIn(directory, dict(read()))        # no record changed: as it found it
        with later():
            self.assertNotIn(directory, dict(read()))

    def test_plainly_asked_every_run_is_looked_at_and_every_path_resolved(self):
        with resolving() as paths:
            found = menu.run_records()
        self.assertEqual(found, self.first)
        self.assertGreaterEqual(len(paths), 2 * (RUNS + OPEN))

    def test_the_answer_is_a_fresh_readers(self):
        new = config.RUNS / "new"
        lock = config.RUNS / "merge.lock"
        rest = config.RUNS / "rest-0007"
        self.addCleanup(write, rest, ago=WEEK)
        steps = {"a new directory": lambda: write(new),
                 "a directory removed": lambda: shutil.rmtree(new),
                 "a directory at rest removed": lambda: shutil.rmtree(rest),
                 "a lock file added": lock.touch,
                 "a lock file removed": lock.unlink}
        before, last = list(self.first), self.first
        for name, step in steps.items():
            with self.subTest(name):
                self.moved(step)
                found = read()
                self.assertEqual(found, fresh())
                self.assertTrue(all(isinstance(directory, Path) for directory, _ in found))
                if "lock" in name:
                    self.assertIs(found, last)
                self.assertIs(read(), found)          # nothing changed: the same object
                last = found
        self.assertEqual(self.first, before)          # never changed in place

    def test_a_directory_keeps_its_path_while_listed(self):
        before = {directory.name: directory for directory, _ in self.first}
        self.moved(lambda: write(config.RUNS / "new"))
        for directory, _ in read():
            if directory.name != "new":
                self.assertIs(directory, before[directory.name])

    def test_save_is_told_what_it_was(self):
        reader, told = open_runs.Reader(), []
        save = lambda looked, went: told.append((list(looked), went))
        reader.read(menu.attended, save)
        self.assertEqual(sorted(run.name for run in told[-1][0]),
                         sorted(directory.name for directory, _ in self.first))
        self.assertIsNone(told[-1][1])                # a full read: every run was looked at
        gone = self.open[1]
        self.moved(lambda: shutil.rmtree(gone))
        reader.read(menu.attended, save)
        self.assertEqual(sorted(run.name for run in told[-1][0]),
                         sorted(directory.name for directory in self.open if directory != gone))
        self.assertEqual(told[-1][1], [gone.name])


class UnchangedWaitAndRetryOpenRuns(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.stack.enter_context(patch.object(open_runs, "SHARE", 1e-9))
        self.now = time.time_ns() / 1e9
        self.stack.enter_context(patch.object(time, "time", lambda: self.now))
        config.session_path("acme").write_text("{}")

    def case(self, name, *, ago=7200, **extra):
        directory = config.RUNS / name
        write(directory, ago=ago, **{"launched_session": "acme", **extra})
        return directory

    def test_a_missed_receipt_reopens_just_its_merges_on_the_next_read(self):
        turn = deliver.merge_lock_path("acme", "origin/main")
        one = self.case("one", merged=True, delivery_origin="acme", target="main", live_at=self.now)
        two = self.case("two", on_target=True, final_check={"where": "landing"})
        late = self.case("late", merged=False)
        self.case("unrelated", merged=True)
        behind.owe(turn, "a" * 40, "one")
        behind.owe(turn, None, "two")
        behind.owe(turn, None, "late")
        path = turn.with_suffix(".behind")
        saved = path.read_bytes()
        reader = open_runs.Reader()

        def scan():
            reader.read(menu.attended, lambda *_: None)
            return [d for d, _ in reader.split[2]]

        with patch.object(config, "open_regular", side_effect=OSError) as failed:
            self.assertEqual(scan(), [])
        failed.assert_called_once_with(path, nofollow=True)
        self.case("late", merged=True)
        with (patch.object(os, "scandir", side_effect=AssertionError),
              patch.object(config, "open_regular", wraps=config.open_regular) as opened,
              patch.object(record, "read_state", wraps=record.read_state) as reads):
            self.assertEqual(scan(), [late, one, two])
        opened.assert_called_once_with(path, nofollow=True)
        self.assertCountEqual([c.args[0] for c in reads.call_args_list], [late, one, two])
        self.assertEqual([d.name for d, _ in reader.split[1]], ["unrelated"])
        self.assertEqual(path.read_bytes(), saved)
        behind.prove(turn, ["one", "late"])
        scan()
        self.assertEqual(reader.open, {two})
        behind.settle(turn, ["two"])
        scan()
        self.assertFalse(reader.open)
        with later():
            self.assertEqual(scan(), [])

    def test_repaired_delivery_flags_reach_the_records_returned_by_both_reads(self):
        turn = deliver.merge_lock_path("acme", "origin/main")
        flags = ("merged", "on_target")
        for flag in flags:
            self.case(flag, **{flag: 1})
            behind.owe(turn, None, flag)
        incremental, full = open_runs.Reader(), open_runs.Reader()
        for reader in (incremental, full):
            reader.read(menu.attended, lambda *_: None)
            self.assertEqual(reader.split[2], [])

        for flag in flags:
            self.case(flag, **{flag: True})
        full.due = 0
        for reader in (incremental, full):
            shown = dict(reader.read(menu.attended, lambda *_: None))
            self.assertEqual([d.name for d, _ in reader.split[2]], list(flags))
            for directory, state in reader.split[2]:
                self.assertIs(shown[directory], state)
                self.assertIs(state[directory.name], True)
                self.assertTrue(behind.for_run(directory.name, state))

    def test_only_a_matching_unproven_receipt_keeps_an_old_merge_open(self):
        turn = deliver.merge_lock_path("acme", "origin/main")
        release = deliver.merge_lock_path("acme", "origin/release")
        for name, fields in (
            ("valid", {"delivery_origin": "acme", "base": "origin/main"}),
            ("saved", {"state": "error", "waiting_on": {"line": turn.name, "behind": True}}),
            ("wrong", {"state": "error", "waiting_on": {"line": release.name, "behind": True}}),
            ("stopped", {"state": "stopped"}),
            ("later", {"started_at": self.now + 1}),
            ("bad-start", {"started_at": True}),
            ("another", {"run_id": "valid"}),
            ("unmerged", {"merged": False}),
            ("landing", {"final_check": {"where": "landing"}}),
            ("target", {"delivery_origin": "acme", "target": "release"}),
            ("origin", {"delivery_origin": "other", "target": "main"}),
            ("bad-origin", {"delivery_origin": ["acme"], "target": "main"}),
            ("proven", {}),
        ):
            self.case(name, **{"merged": True, **fields})
            behind.owe(turn, None, name)
        behind.prove(turn, ["proven"])
        deliver.merge_lock_path("other", "origin/main").with_suffix(".behind").write_text("{")
        reader = open_runs.Reader()
        reader.read(menu.attended, lambda *_: None)
        self.assertEqual([d.name for d, _ in reader.split[2]], ["saved", "valid"])
        rest = reader.split[1]
        reader.read(menu.attended, lambda *_: None)
        self.assertIs(reader.split[1], rest)

        row = dict(run="valid", commit=None, at=self.now)
        turn.with_suffix(".behind").write_text(json.dumps([
            "broken", dict(row, at=True), dict(row, commit="bad"), dict(row, proven=0), {"run": "valid"}]))
        reader.read(menu.attended, lambda *_: None)
        self.assertFalse(reader.open)
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(config, "open_regular", side_effect=stop), self.assertRaises(stop):
                reader.read(menu.attended, lambda *_: None)

    def test_unchanged_health_and_retry_stay_open_beside_damaged_and_settled_records(self):
        config.session_path("old-acme").write_text(json.dumps({"renamed": "acme"}))
        base_health = dict(merged=True, finished_at=self.now - 7200, health={"command": "true"})
        base_retry = dict(state="error", finished_at=self.now - 7200, error_retry_at=self.now - 15)
        self.case("ordinary", finished_at=self.now - 7200)
        self.case("health", **base_health)
        self.case("deploy", **base_health, deployed="true")
        self.case("retry", **base_retry)
        self.case("renamed-retry", **{**base_retry, "launched_session": "old-acme"})
        for name, extra in (
            ("done", {**base_health, "live_at": self.now - 1}),
            ("expired-health", {**base_health, "finished_at": self.now - 20000}),
            ("stopped-health", {**base_health, "state": "stopped"}),
            ("huge-health", {**base_health, "finished_at": 10**400}),
            ("nan-health", {**base_health, "finished_at": float("nan")}),
            ("bad-health-field", {**base_health, "health": "true"}),
            ("empty-health", {**base_health, "health": {}}),
            ("obj-health-cmd", {**base_health, "health": {"command": {"bad": 1}}}),
            ("nul-health-cmd", {**base_health, "health": {"command": "true\0bad"}}),
            ("blank-health-cmd", {**base_health, "health": {"command": "   "}}),
            ("bad-health-repo", {**base_health, "repo": ["bad"]}),
            ("nul-health-repo", {**base_health, "repo": "/repo\0bad"}),
            ("unscheduled-error", dict(state="error", finished_at=self.now - 7200)),
            ("handed-back-retry", {**base_retry, "handed_back": self.now - 10}),
            ("notified-retry", {**base_retry, "recovery_notified": self.now - 10}),
            ("acked-retry", {**base_retry, "recovery_acknowledged_at": self.now - 10}),
            ("expired-retry", {**base_retry, "finished_at": self.now - 90000}),
            ("expired-since-retry", {**base_retry, "error_since": self.now - 90000}),
            ("missing-session-retry", {**base_retry, "launched_session": "gone"}),
            ("huge-retry-at", {**base_retry, "error_retry_at": 10**400}),
            ("neg-huge-retry-at", {**base_retry, "error_retry_at": -(10**400)}),
            ("huge-retry-ended", {**base_retry, "finished_at": 10**400}),
            ("nul-session-retry", {**base_retry, "launched_session": "bad\0name"}),
        ):
            self.case(name, **extra)

        reader = open_runs.Reader()
        shown = reader.read(menu.attended, lambda *_: None)
        expected = {"health", "deploy", "retry", "renamed-retry"}
        self.assertEqual({d.name for d, _ in reader.split[2]}, expected)
        self.assertEqual({d.name for d in reader.open}, expected)
        self.assertEqual({d.name for d, _ in reader.split[1]} | expected,
                         {d.name for d, _ in shown})
        # Display filtering stays local: scheduler, wait and inspection rules stay unchanged.
        self.assertTrue(transitions.may_be_going({**base_retry, "error_retry_at": -(10**400)}))
        self.assertTrue(watch.awaiting_live({**base_health, "repo": ["bad"]}))
        self.assertTrue(watch.awaiting_live({**base_health, "repo": "r",
                                             "health": {"command": "true\0bad"}}))
        retry_dir = config.RUNS / "retry"
        retry_state = record.read_state(retry_dir, shared=True)
        with patch.object(Path, "is_file", side_effect=OSError("transient stat error")):
            with self.assertRaises(OSError):
                transitions.tick_admission(retry_state, now=self.now)
            self.assertFalse(open_runs._open(retry_dir, retry_state))
        with patch.object(transitions, "going", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                open_runs._open(retry_dir, retry_state)

    def seat_beside_bad_finish(self, **broken):
        self.case("valid", merged=True, finished_at=self.now - 7200, health={"command": "true"})
        self.case("broken", finished_at=10**400, **broken)
        with patch.object(menu.orch, "listing", return_value=[dict(name="acme", repo="acme")]):
            _, _, (_, [seat], _, _) = menu.rows(self.cfg)
        self.assertEqual([task.run for task in seat["tasks"]], ["valid"])
        return seat["word"], seat["since"]

    def test_unreadable_finish_cannot_start_a_health_wait(self):
        self.assertEqual(self.seat_beside_bad_finish(merged=True, health={"command": "true"}),
                         ("working", self.now - 7200))

    def test_unreadable_finish_leaves_an_error_undated(self):
        self.assertEqual(self.seat_beside_bad_finish(state="error", error_retry_at=self.now - 15),
                         ("needs you", None))

    def test_undated_parked_run_keeps_the_other_tasks_visible(self):
        self.case("valid", merged=True, finished_at=self.now - 7200, health={"command": "true"})
        for word in ("error", "waiting_login"):
            with self.subTest(word), patch.object(menu.orch, "listing",
                                                  return_value=[dict(name="acme", repo="acme")]):
                for name, ended in (("dated", self.now - 60), ("broken", "unknown")):
                    self.case(name, state=word, finished_at=ended, waiting_for="codex")
                _, _, (_, [seat], _, _) = menu.rows(self.cfg)
                self.assertIn("valid", [task.run for task in seat["tasks"]])
                self.assertEqual((seat["word"], seat["since"]), ("needs you", None))

    def test_unreadable_finish_leaves_other_merges_due_for_a_probe(self):
        for name, ended in (("broken", 10**400), ("valid", self.now - 60)):
            self.case(name, merged=True, finished_at=ended, health={"command": "true"},
                      pr=f"https://example.org/acme/{name}/pull/1")
        with patch.object(watch, "after_merge_sha", return_value="a" * 40), \
                patch.object(watch, "after_merge_health", return_value=("passed", None, None)) as probe:
            watch.after_merge_checks({}, True, self.fail)
        self.assertEqual([call.args[0].name for call in probe.call_args_list], ["valid"])

    def test_unreadable_deployed_at_leaves_other_merges_due_for_a_probe(self):
        for stamp in ("unknown", 10**400, float("nan"), True):
            with self.subTest(stamp=stamp):
                self.assertTrue(watch.after_merge_window(
                    {"finished_at": self.now - 60, "deployed_at": stamp}, self.now))
                self.assertFalse(watch.after_merge_window(
                    {"finished_at": self.now - watch.AFTER_MERGE_WINDOW - 60, "deployed_at": stamp},
                    self.now))
        for name, stamp in (("bad", "unknown"), ("healthy", self.now - 100)):
            self.case(name, merged=True, finished_at=self.now - 200, deployed="true",
                      deployed_at=stamp, health={"command": "true"},
                      pr=f"https://example.org/acme/{name}/pull/3")
        with patch.object(watch, "after_merge_sha", return_value="a" * 40), \
                patch.object(watch, "after_merge_health", return_value=("passed", None, None)) as probe:
            watch.after_merge_checks({}, True, self.fail, now=self.now)
        self.assertEqual([call.args[0].name for call in probe.call_args_list], ["bad", "healthy"])

    def test_unreadable_deployment_timestamps_do_not_break_revert_or_discovery(self):
        sha = "a" * 40
        bad = self.case("bad", merged=True, finished_at=self.now - watch.AFTER_MERGE_WINDOW - 60,
                        repo=str(self.root), deployed="true", deployed_at="unknown",
                        deployed_asked="unknown", health_failures=watch.REVERT_FAILURES,
                        merge_sha=sha, pr="https://example.org/acme/bad/pull/3")
        other = self.case("other", merged=True, finished_at=self.now - watch.AFTER_MERGE_WINDOW - 60,
                          repo=str(self.root), deployed="true", merge_sha=sha,
                          pr="https://example.org/acme/other/pull/3")
        bad_st, other_st = record.read_state(bad), record.read_state(other)
        status = (bad_st["finished_at"], "bad", bad, bad_st, sha, bad_st["pr"], "failed", None, None)
        with patch.object(watch, "after_merge_deployed", return_value=True):
            key = "example.org/acme/bad"
            probes = {watch._probe_key(key, bad_st, sha, "deployed"): (True, "")}
            self.assertIsNone(watch.after_merge_revert([status], probes, key, self.now, False, self.fail))
        projects = {
            "example.org/acme/bad": [status],
            "example.org/acme/other": [
                (other_st["finished_at"], "other", other, other_st, sha, other_st["pr"], "ignored", None, None),
            ],
        }
        with patch.object(watch, "health_command", return_value=(True, "")):
            watch.discover_deployments(projects, {}, self.now, self.fail)
        self.assertEqual(record.read_state(bad)["deployed_at"], self.now)
        self.assertEqual(record.read_state(other)["deployed_at"], self.now)

    def test_follower_never_waits_on_an_unreadable_finish(self):
        for live in (None, self.now - 60):
            directory = self.case("broken", merged=True, finished_at=10**400, live_at=live,
                                  health={"command": "true"})
            with patch.object(watch.handback, "live_owed", return_value=bool(live)), \
                    patch.object(watch.handback, "rides", return_value=False), \
                    patch.object(watch, "after_merge_sha", side_effect=AssertionError), \
                    patch.object(time, "sleep", side_effect=AssertionError):
                self.assertEqual(watch.follow_live(directory, []), 0)

    def test_handback_sweep_ages_only_readable_endings(self):
        old = self.now - 7200
        broken = self.case("broken", state="error", finished_at=10**400)
        undated = self.case("undated", state="error", started_at=10**400)
        retry = self.case("retry", state="error", finished_at=old, error_since=10**400)
        interrupted = self.case("interrupted", state="error", finished_at=10**400, interrupted_at=old)
        valid = self.case("valid", state="error", finished_at=old)
        watch.sweep_preexisting(lambda line: None)
        for directory in (broken, undated):
            state = record.read_state(directory)
            self.assertFalse(state.get("handed_back"))
            self.assertFalse(watch.orphan_fresh(state, "acme"))
        for directory in (interrupted, retry, valid):
            self.assertTrue(record.read_state(directory).get("handed_back"))

    def test_historic_runs_do_not_query_session_or_watch(self):
        for n in range(10):
            self.case(f"plain-{n}", finished_at=self.now - WEEK)
            self.case(f"merged-{n}", merged=True, finished_at=self.now - WEEK)
            self.case(f"live-{n}", merged=True, finished_at=self.now - 7200, live_at=self.now - 1,
                      health={"command": "true"})
            self.case(f"stopped-{n}", state="stopped", merged=True, finished_at=self.now - 7200,
                      health={"command": "true"})
            self.case(f"err-plain-{n}", state="error", finished_at=self.now - 7200)
            self.case(f"err-old-{n}", state="error", finished_at=self.now - WEEK,
                      error_retry_at=self.now - 15)
            self.case(f"err-settled-{n}", state="error", finished_at=self.now - 7200,
                      error_retry_at=self.now - 15, handed_back=self.now - 10)
        reader = open_runs.Reader()
        with patch.object(transitions, "launched_session",
                          wraps=transitions.launched_session) as session_calls, \
                patch.object(watch, "awaiting_live", wraps=watch.awaiting_live) as live_calls, \
                patch.object(watch, "verifying", wraps=watch.verifying) as probe_calls:
            reader.read(menu.attended, lambda *_: None)
        self.assertEqual(session_calls.call_count, 0)
        self.assertEqual(live_calls.call_count, 0)
        self.assertEqual(probe_calls.call_count, 0)
        self.assertEqual(reader.split[2], [])

    def test_transition_to_rest_stays_consistent_with_split_fold_and_full_read_timing(self):
        self.case("a-nan", merged=True, finished_at=float("nan"),
                  health={"command": "true"}, title="Fix A")
        self.case("a-huge", merged=True, finished_at=10**400,
                  health={"command": "true"}, title="Fix A")
        self.case("ordinary", finished_at=self.now - 7200, title="Fix A")
        health = self.case("health", merged=True, finished_at=self.now - 7200,
                           health={"command": "true"}, title="Fix A")
        retry = self.case("retry", state="error", finished_at=self.now - 7200,
                          error_retry_at=self.now - 15, title="Fix B")
        live_done = self.case("live-done", merged=True, finished_at=self.now - 7200,
                              health={"command": "true"}, title="Fix C")

        def assert_fold_matches(shown):
            silent = {d.name: age for d, s in shown
                      for age in [menu.silent_for_run(d, s, now=self.now)] if age}
            self.assertEqual(menu.FOLDS.of(shown, self.now),
                             (transitions.supersession_index(shown),
                              transitions.runs_by_seat(shown), silent))

        first = read()
        reader = menu._RUN_RECORDS.reader
        rest0 = reader.split[1]
        self.assertEqual({d.name for d, _ in reader.split[2]}, {"health", "retry", "live-done"})
        assert_fold_matches(first)

        # Health expires, retry's session closes, and live-done records live_at (still >1h mtime).
        self.now += 4000
        config.session_path("acme").unlink()
        write(live_done, ago=11200, launched_session="acme", merged=True,
              finished_at=self.now - 7200, live_at=self.now - 1, health={"command": "true"},
              title="Fix C")
        incremental = read()
        self.assertIs(reader.split[1], rest0)          # resting list stays the same until full read
        self.assertEqual(reader.open, set())           # all three stopped being open immediately
        self.assertEqual({d.name for d, _ in reader.split[2]}, {"health", "retry", "live-done"})
        self.assertEqual(dict(reader.split[2])[live_done]["live_at"], self.now - 1)
        assert_fold_matches(incremental)

        # Next incremental read looks at none of the expired/settled runs.
        with patch.object(record, "read_state", wraps=record.read_state) as reads:
            self.assertIs(read(), incremental)
        self.assertEqual(reads.call_count, 0)

        # By the next full read (CEILING), all three move into rest and leave split[2].
        with later():
            after_full = read()
        self.assertEqual(reader.split[2], [])
        self.assertEqual({d.name for d, _ in reader.split[1]},
                         {"a-nan", "a-huge", "ordinary", "health", "retry", "live-done"})
        self.assertNotIn(health, reader.open)
        self.assertNotIn(retry, reader.open)
        assert_fold_matches(after_full)

    def test_fold_shares_session_resolution_across_rest_and_expiring_moving_runs(self):
        for name in ("completed", "pending"):
            write(config.RUNS / name, ago=7200, merged=True, finished_at=self.now - 7200,
                  launched_session="legacy",
                  health={"command": "true"} if name == "pending" else {})
        menu.FOLDS.of(read(), self.now)
        self.now += 4000
        resolve = config.resolve_session

        def rename_mid_fold(name):
            result = resolve(name)
            if name == "legacy" and not config.session_path("legacy").exists():
                config.rename_session("legacy", "legacy-new")
            return result

        with patch.object(config, "resolve_session", rename_mid_fold):
            shown = read()
            groups = menu.FOLDS.of(shown, self.now)[1]
        self.assertEqual(menu._RUN_RECORDS.reader.open, set())
        self.assertEqual(list(groups.values()), [shown])


if __name__ == "__main__":
    unittest.main(verbosity=2)
