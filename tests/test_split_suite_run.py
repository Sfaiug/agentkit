"""A measured slow whole suite earns one split run, with ak's concurrent branch check; a
maintenance launch interrupted before its first record leaves only staging proven unused, and its child
is complete only once its record and history row agree it was not needed or merged.

Offline: temporary HOME, fake clock, admission and launches; short local proof commands.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import care_release, config, gate, gc, history, run, task, watch, worker
from agentkit import record
import test_suite_pieces as pieces
from test_red_target import make_loop, make_repos


class SplitSuiteRun(unittest.TestCase):
    def setUp(self):
        pieces.SuitePieces.setUp(self)
        self.repo = self.root / "acme"
        self.repo.mkdir()
        run.git(self.repo, "init", "-q", "-b", "main")
        self.cfg = config.load()
        self.lp = SimpleNamespace(state={**record.read_state(self.run_dir),
                                        "repo": str(self.repo), "target": "main",
                                        "base": "origin/main", "launched_session": "seat",
                                        "workers": ["opus"], "reviewers": ["astra"]},
                                  wt=self.repo, run_dir=self.run_dir, cfg=self.cfg,
                                  log=self.logs.append)
        record.save_state(self.run_dir, self.lp.state)
        self.clock, self.prepared, self.spawned = 0, [], []
        self.stack.enter_context(patch.object(run, "prepare", side_effect=self.prepare))
        self.stack.enter_context(patch.object(run, "spawn_bg", side_effect=self.spawn))
        self.stack.enter_context(patch.object(watch, "seat_closed", return_value=False))
        config.save_session(self.cfg, "seat", "opus", ["astra"])
        config.update_session("seat", reviewers=["astra"])

    def prepare(self, directory, opts, log, cfg, receipt=None, **_kw):
        self.prepared.append((directory, opts))
        record.save_state(directory, {**receipt, "run_id": directory.name,
                                      "state": "queued", "slot_waiting": True})

    def spawn(self, directory, argv, **_kw):
        self.spawned.append(directory)

    def measure(self, command="true", attempts=((121, 0, False),)):
        attempts = iter(attempts)
        def limited(argv, limit, output, **_kw):
            seconds, code, killed = next(attempts)
            self.clock += seconds
            output.write(b"fixture suite\n")
            return code, "", killed
        with patch.object(gate.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(worker, "boxed", side_effect=limited):
            gate.run_done_when([command], self.lp.wt, self.run_dir / "gate.log", set(),
                               limit=1000, run_dir=self.run_dir, heavy=True)
        return gate.suite_cost(command, self.lp.wt, self.run_dir)[0]

    def start(self, command="true"):
        gate.split_suite_run(self.lp, command)

    def test_measured_wall_time_without_a_cgroup_and_the_two_minute_floor(self):
        for seconds, count in ((119, 0), (120, 0), (120.01, 1)):
            path = self.measure(attempts=((seconds, 0, False),))
            self.assertAlmostEqual(gate.read_suite_cost(path)["wall_seconds"], seconds)
            self.start()
            self.assertEqual(len(self.spawned), count)
        child = record.read_state(self.spawned[0])
        self.assertEqual(child["launched_session"], "seat")
        self.assertEqual(child["repo"], str(self.repo))
        self.assertEqual(child["workers"], ["astra"])
        self.assertEqual(child["reviewers"], ["astra"])
        self.assertEqual(child["followup"]["run"], self.run_dir.name)
        self.assertEqual(child["split_suite"], "true")
        self.assertTrue(self.prepared[0][1]["--first"])
        meta, body, _ = task.parse_task(self.spawned[0] / "task.md")
        self.assertEqual((meta["repo"], meta["base"], meta["target"]),
                         (str(self.repo), "origin/main", "main"))
        for phrase in ("AK_SHARD=k/N", "1-based", "everything when unset", "--shard=k/N",
                       "conftest", "by position", "no temp dir, port, database or other file",
                       "every test exactly once", "`AK_RAN`", "`AK_FAILED`", "`AK_ONLY`",
                       "`AK_NOT_THERE`", "cannot be loaded", "only where its variable is set",
                       "`AK_SHARD=1/1`", "each once"):
            self.assertIn(phrase, body)

    def test_wait_and_cost_lookup_are_not_suite_time(self):
        def waiting(*_args, **_kw):
            self.clock += 500
        suite_cost = gate.suite_cost
        def lookup(*args):
            self.clock += 500
            return suite_cost(*args)
        with patch.object(gate, "_acquire_gate_turn", side_effect=waiting), \
                patch.object(gate, "suite_cost", side_effect=lookup):
            path = self.measure(attempts=((119, 0, False),))
        self.assertEqual(gate.read_suite_cost(path)["wall_seconds"], 119)
        self.start()
        self.assertEqual(self.spawned, [])

    def test_retries_are_measured_separately_and_keep_a_slow_attempt(self):
        path = self.measure(attempts=((60, 1, False), (70, 0, False)))
        self.assertEqual(gate.read_suite_cost(path)["wall_seconds"], 70)
        self.start()
        self.assertEqual(self.spawned, [])
        self.measure(attempts=((121, 1, False), (1, 0, False)))
        self.start()
        self.assertEqual(len(self.spawned), 1)

    def test_busy_and_killed_attempts_do_not_earn_a_split(self):
        with patch.object(gate, "busy_turn", return_value=0):
            path = self.measure(attempts=((200, 75, False), (119, 0, False)))
        self.assertEqual(gate.read_suite_cost(path)["wall_seconds"], 119)
        self.start()
        path.unlink()
        self.measure(attempts=((200, worker.TIMEOUT, True),))
        self.assertFalse(path.exists())
        self.start()
        self.assertEqual(self.spawned, [])

    def test_existing_shards_and_another_runs_measurement_start_nothing(self):
        command = "true # AK_SHARD"
        path = gate.suite_cost(command, self.repo, self.run_dir)[0]
        gate.write_suite_cost(path, {"wall_seconds": 300, "run_id": "fixture"})
        self.start(command)
        path = self.measure()
        gate.write_suite_cost(path, {"run_id": "another-run"})
        self.start()
        self.assertEqual(self.spawned, [])

    def test_each_line_gets_one_run_whatever_its_ending_even_after_retention(self):
        path = self.measure()
        self.start()
        directory = self.spawned[0]
        receipt = record.read_state(directory)
        for ending in ("running", "queued", "pass", "fail", "blocked", "not_needed", "stopped"):
            record.save_state(directory, {**receipt, "state": ending})
            self.measure()
            self.start()
            self.assertEqual(self.spawned, [directory], ending)
            self.assertEqual(gate.read_suite_cost(path)["split_run"], directory.name)
        shutil.rmtree(directory)
        self.start()
        self.assertEqual(self.spawned, [directory])
        self.measure("echo changed")
        self.start("echo changed")
        self.assertEqual(len(self.spawned), 2)

    def test_a_changed_line_waits_for_the_repositories_open_split(self):
        self.measure()
        self.start()
        path = self.measure("echo changed")
        self.start("echo changed")
        self.assertEqual(len(self.spawned), 1)
        self.assertNotIn("split_run", gate.read_suite_cost(path))
        directory = self.spawned[0]
        record.save_state(directory, {**record.read_state(directory), "state": "fail"})
        self.start("echo changed")
        self.assertEqual(len(self.spawned), 2)

    def test_repository_and_session_are_taken_from_the_discovering_run(self):
        self.measure()
        self.start()
        other = self.root / "another-project"
        other.mkdir()
        run.git(other, "init", "-q", "-b", "main")
        self.lp.state.update(repo=str(other), launched_session="other-seat")
        self.lp.wt = other
        record.save_state(self.run_dir, self.lp.state)
        self.measure()
        self.start()
        self.assertEqual(len(self.spawned), 2)
        child = record.read_state(self.spawned[-1])
        self.assertEqual(child["repo"], str(other))
        self.assertEqual(child["launched_session"], "other-seat")

    def test_competing_launches_and_a_queued_launch_failure_keep_one_receipt(self):
        self.measure()
        with patch.object(run, "spawn_bg", side_effect=OSError("fixture launch failure")), \
                ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: self.start(), range(3)))
        self.assertEqual(len(self.prepared), 1)
        self.assertTrue(record.read_state(self.prepared[0][0])["slot_waiting"])
        self.start()
        self.assertEqual(len(self.prepared), 1)
        self.assertTrue(any("fixture launch failure" in line for line in self.logs))

    def test_closed_executorless_and_seatless_runs_do_not_consume_the_line(self):
        path = self.measure()
        with patch.object(watch, "seat_closed", return_value=True):
            self.start()
        workers = config.session_records()["seat"].get("workers")
        config.update_session("seat", workers=[])          # it launches no task
        self.start()
        config.update_session("seat", workers=workers)
        self.lp.state["launched_session"] = None
        self.start()
        self.assertEqual(self.spawned, [])
        self.assertNotIn("split_run", gate.read_suite_cost(path))

    def test_final_check_starts_the_split_for_its_declared_suite(self):
        folder = self.root / "landing"
        folder.mkdir()
        _, _, wt = make_repos(folder)
        (wt / "AGENTS.md").write_text("---\ntests: true\n---\n")
        run.git(wt, "add", "AGENTS.md")
        run.git(wt, "commit", "-m", "Declare fixture suite")
        self.lp, self.run_dir, _ = make_loop(folder, wt, ["true # once"], cfg=self.cfg)
        self.lp.state["launched_session"] = "seat"
        record.save_state(self.run_dir, self.lp.state)
        limited = worker.boxed
        def suite(argv, limit, **kwargs):
            if argv != ["bash", "-c", "true"]:
                return limited(argv, limit, **kwargs)
            self.clock += 121
            return 0, "", False
        with patch.object(gate.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(worker, "boxed", side_effect=suite):
            self.assertTrue(run.final_check(self.lp, "origin/main"))
        self.assertEqual(len(self.spawned), 1)

    def test_aks_check_reads_the_branch_and_runs_all_three_pieces_concurrently(self):
        self.measure()
        self.start()
        _, body, _ = task.parse_task(self.spawned[0] / "task.md")
        check, = task.done_when(body, self.spawned[0] / "task.md")
        def proof():
            return subprocess.run(["bash", "-c", check], cwd=self.repo,
                                  capture_output=True, text=True, timeout=15,
                                  env={**os.environ, "AK_SHARD": "99/99"})
        for declaration in ("", "---\ntests: true\n---\n"):
            (self.repo / "AGENTS.md").write_text(declaration)
            self.assertNotEqual(proof().returncode, 0)
        (self.repo / "suite.py").write_text('''import os, pathlib, sys, time
tests = [str(i) for i in range(9)]
def name(key, names):
    with open(os.environ.get(key, os.devnull), "a") as named:
        named.writelines(f"{test}\\n" for test in names)
if "AK_ONLY" in os.environ:
    asked = pathlib.Path(os.environ["AK_ONLY"]).read_text().split()
    name("AK_RAN", [test for test in asked if test in tests])
    name("AK_NOT_THERE", [test for test in asked if test not in tests])
    sys.exit()
k, n = map(int, os.environ["AK_SHARD"].split("/"))
if n == 1 and not pathlib.Path("piecemeal").exists():
    name("AK_RAN", tests)
    sys.exit()
assert n == 3
root = pathlib.Path("proof")
root.mkdir(exist_ok=True)
(root / f"started-{k}").touch()
until = time.monotonic() + 5
while len(list(root.glob("started-*"))) < n:
    assert time.monotonic() < until, "pieces were run serially"
    time.sleep(0.01)
ran = [test for test in tests if int(test) % n == k - 1]
(root / f"tests-{k}").write_text(" ".join(ran))
name("AK_RAN", ran)
sys.exit(3 if k == 2 and pathlib.Path("fail").exists() else 0)
''')
        (self.repo / "AGENTS.md").write_text("---\ntests: python3 suite.py # AK_SHARD\n---\n")
        result = proof()
        self.assertEqual(result.returncode, 0, result.stderr)
        tests = [int(test) for path in (self.repo / "proof").glob("tests-*")
                 for test in path.read_text().split()]
        self.assertCountEqual(tests, range(9))
        shutil.rmtree(self.repo / "proof")
        (self.repo / "piecemeal").touch()     # runs nothing whole: no split proves itself
        self.assertNotEqual(proof().returncode, 0)
        (self.repo / "piecemeal").unlink()
        shutil.rmtree(self.repo / "proof")
        (self.repo / "fail").touch()
        self.assertNotEqual(proof().returncode, 0)
        self.assertEqual(len(list((self.repo / "proof").glob("tests-*"))), 3)

    def stage(self, name):
        """A maintenance launch's staging, as it is before the child's first record."""
        directory = config.RUNS / name
        (directory / "regression").mkdir(parents=True)
        (directory / "log.txt").touch()
        (directory / "task.md").write_text("restore the cart")
        return directory

    def read(self, key, child):
        with closing(history._connect()) as db:
            return care_release.classify(db, key, child, time.time())

    def test_an_interrupted_maintenance_launch_is_unused_only_before_its_first_record(self):
        key = "a" * 64
        directory = self.stage(f"20261216-1054-maintain-{key}")
        def launch():
            run.launch_for_seat(directory, self.lp.state, {"repo": str(self.repo)}, self.cfg)
        def interrupted(*_args):     # the launch's own writer, stopped before its replace
            started.set()
            crash.wait(10)
            raise OSError("fixture crash")
        self.assertEqual(self.read(key, directory.name), "unused")
        started, crash = threading.Event(), threading.Event()
        with patch.object(Path, "replace", interrupted), ThreadPoolExecutor(1) as pool:
            launching = pool.submit(launch)
            self.assertTrue(started.wait(10))
            self.assertTrue((directory / "run.tmp").is_file())
            self.assertIsNone(self.read(key, directory.name))
            crash.set()
            self.assertRaises(OSError, launching.result)
        self.assertEqual(self.read(key, directory.name), "unused")
        launch()
        self.assertEqual(record.read_state(directory)["state"], "queued")
        self.assertIsNone(self.read(key, directory.name))
        (directory / "run.json").unlink()
        self.assertEqual(self.read(key, directory.name), "unused")
        history.start_run(directory.name, repo=str(self.repo))
        self.assertIsNone(self.read(key, directory.name))

    def test_staging_partial_unreadable_old_linked_or_misnamed_holds_the_request(self):
        self.read(None, "")     # opens the connection history keeps for the process's life
        descriptors = os.listdir("/proc/self/fd")
        for number, spoil in enumerate((
                lambda d: (d / "task.md").write_text(""),
                lambda d: (d / "task.md").unlink(),
                lambda d: (d / "log.txt").write_text("started"),
                lambda d: (d / "regression" / "regression.sh").touch(),
                lambda d: (d / "regression").rmdir(),
                lambda d: (d / "result.md").touch(),
                lambda d: (d / "recovery.lock").touch(),
                lambda d: os.mkfifo(d / "run.tmp"),
                lambda d: (d / "run.tmp").symlink_to("task.md"),
                lambda d: (d / "task.md").unlink() or (d / "task.md").symlink_to(
                    "../fixture/run.json"),
                lambda d: (d / "task.md").chmod(0),
                lambda d: os.link(d / "task.md", d.with_suffix(".md")),
                lambda d: os.link(d / "log.txt", d.with_suffix(".txt")),
                lambda d: os.link(self.run_dir / "run.json", d / "run.tmp"),
                lambda d: (d / "regression").chmod(0o300),
                lambda d: (d / "run.tmp").touch(0),
                lambda d: os.utime(d, (0, time.time() - gc.RUN_DIR_AGE - 1)),
                lambda d: os.utime(d, (0, time.time() + 60)),
                lambda d: shutil.rmtree(d) or d.symlink_to(self.stage("elsewhere"))), 1):
            key = f"{number:064x}"
            spoil(self.stage(f"20261216-1054-maintain-{key}"))
            self.assertIsNone(self.read(key, f"20261216-1054-maintain-{key}"), number)
        key = "c" * 64
        good = self.stage(f"20261216-1054-maintain-{key}")
        (good / "run.tmp").touch()
        for name in ("task.md", "log.txt", "run.tmp"):
            (good / name).chmod(0o400)        # read access is all a staged file needs
        self.assertEqual(self.read(key, good.name), "unused")
        config.RUNS.chmod(0o750)
        self.assertIsNone(self.read(key, good.name))
        config.RUNS.chmod(0o700)
        (self.root / "linked").symlink_to(self.root)     # a link above the runs folder
        with patch.object(config, "RUNS", self.root / "linked" / "runs"), \
                patch.object(os, "open", side_effect=os.open) as entered:
            self.assertIsNone(self.read(key, good.name))
        entered.assert_not_called()
        with closing(history._connect()) as db:
            db.execute("BEGIN")     # a snapshot older than a history row written since
            self.assertIsNone(care_release.classify(db, key, good.name, time.time()))
        for wrong, child in ((key.upper(), f"20261216-1054-maintain-{key.upper()}"),
                             (key[1:], f"20261216-1054-maintain-{key[1:]}"),
                             (key, f"20261216-1054-maintain-{'d' * 64}"),
                             (key, f"20261316-1054-maintain-{key}"),
                             (key, f"\uff120261216-1054-maintain-{key}"),
                             (key, f"20261216-1054-maintain-{key}\n"),
                             (key, f"20261216-1054-review-{key}"),
                             (key.encode(), good.name), (None, good.name)):
            if not (config.RUNS / child).exists():
                self.stage(child)
            self.assertIsNone(self.read(wrong, child), repr(child))
        self.assertEqual(self.read(key, good.name), "unused")
        self.assertEqual(len(os.listdir("/proc/self/fd")), len(descriptors))

    def test_a_maintenance_child_is_complete_once_record_and_history_agree_it_delivered(self):
        key, now = "a" * 64, time.time()
        directory = self.stage(f"20261216-1054-maintain-{key}")
        path, moved = directory / "run.json", directory / "moved"
        history.start_run(directory.name, repo=str(self.repo))
        ending = {"run_id": directory.name, "started_at": now - 21, "finished_at": now - 2,
                  "state": "not_needed", "followup": {"care": key}}
        def classify(row={}, spoil=lambda: None, **saved):
            config.RUNS.chmod(0o700)
            path.unlink(missing_ok=True)
            moved.unlink(missing_ok=True)
            path.write_text(json.dumps(state := {**ending, **saved}))
            spoil()
            with closing(history._connect()) as db:
                db.execute("UPDATE runs SET final_state=:final_state, started_at=:started_at, "
                           "finished_at=:finished_at WHERE run_id=:run_id",
                           {"final_state": state["state"], "started_at": now - 22,   # its queuing
                            "finished_at": state["finished_at"], **row, "run_id": directory.name})
                db.commit()
                return care_release.classify(db, key, directory.name, now)
        self.assertEqual(classify(state="pass", merged=True), "complete")
        for row, saved in (
                ({}, {"state": "pass"}), ({}, {"state": "pass", "merged": "yes"}),
                ({"final_state": "running", "finished_at": None}, {}), ({}, {"run_id": "fixture"}),
                ({"final_state": "pass"}, {"merged": True}), ({}, {"followup": {"care": "b" * 64}}),
                ({"finished_at": now - 3}, {}), ({}, {"finished_at": now + 1}),
                *(({"started_at": at}, {}) for at in (now - 20, 0)),
                *(({}, {"started_at": at}) for at in (now - 1, None)),
                *(({}, {"state": state}) for state in (
                    "fail", "error", "blocked", "stopped", "interrupted", *record.GOING))):
            self.assertIsNone(classify(row, **saved), (row, saved))
        with patch.object(care_release, "_RECORD_BYTES", 10):
            self.assertIsNone(classify())
        for spoil in (lambda: path.replace(moved) or path.symlink_to("moved"),
                      lambda: path.write_text('{"state": "running", ' + path.read_text()[1:]),
                      lambda: path.write_text("[" * 100_000), lambda: path.write_text("[]"),
                      lambda: path.unlink(), lambda: config.RUNS.chmod(0o750)):
            self.assertIsNone(classify(spoil=spoil))
        with patch.object(os, "read", side_effect=os.read) as read:
            self.assertIsNone(classify(spoil=lambda: path.unlink() or os.mkfifo(path)))
            self.assertIsNone(classify(spoil=lambda: os.link(path, moved)))
        read.assert_not_called()
        with record._write_lock(directory):
            self.assertIsNone(classify())
        for columns in "repo TEXT UNIQUE, run_id TEXT", "run_id TEXT COLLATE NOCASE PRIMARY KEY":
            with closing(sqlite3.connect(":memory:")) as db:    # no exact key of run_id alone
                db.execute(f"CREATE TABLE runs (final_state, started_at, finished_at, {columns})")
                db.execute("INSERT INTO runs (run_id, final_state, started_at, finished_at) "
                           "VALUES (?, 'not_needed', ?, ?)", (directory.name, now - 22, now - 2))
                db.commit()
                self.assertIsNone(care_release.classify(db, key, directory.name, now), columns)
                self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone(), (0,))
        real = {call: getattr(os, call) for call in ("open", "read", "readlink")}
        for meanwhile in (lambda: config.RUNS.chmod(0o750), lambda: os.link(path, moved),
                          lambda: path.write_text(path.read_text().replace("not_", "un__")),
                          lambda: (config.RUNS.rename(self.root / "old"), config.RUNS.mkdir(0o700),
                                   (self.root / "old" / directory.name).rename(directory)),
                          lambda: history.start_run(directory.name, repo=str(self.repo))):
            with patch.object(os, "read", lambda *args: (real["read"](*args), meanwhile())[0]):
                self.assertIsNone(classify())
        with patch.object(os, "read", lambda fd, size: real["read"](fd, size - 2)), \
                patch.object(os, "pread", return_value=json.dumps(ending).encode()):    # cut short
            self.assertIsNone(classify(spoil=lambda: path.write_text(path.read_text() + "{}")))
        # As a folder is entered, the record read or its place looked at last, it or a folder above
        # moves, and a copy or a link back takes its name.
        for call, target, link in (
                ("open", config.RUNS, True), ("open", directory, True), ("read", path, False),
                ("read", config.RUNS, False), ("readlink", directory, False),
                ("readlink", directory, True)):
            saved = target.with_name("saved")
            def swap(what, *args, **kwargs):
                if (call == "read" or call == "open" and what == target.name
                        or call == "readlink" and real[call](what) == str(path)):
                    target.rename(saved)
                    copy = shutil.copytree if saved.is_dir() else shutil.copy2
                    target.symlink_to(saved) if link else copy(saved, target)
                    if call == "open":      # not even entered
                        self.assertRaises(OSError, real[call], what, *args, **kwargs)
                return real[call](what, *args, **kwargs)
            with patch.object(os, call, swap):
                answer = classify()
            shutil.rmtree(target) if saved.is_dir() and not link else target.unlink()
            saved.rename(target)
            self.assertIsNone(answer, (call, target, link))
        self.assertEqual(classify(), "complete")


if __name__ == "__main__":
    unittest.main()
