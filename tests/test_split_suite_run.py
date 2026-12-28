"""A slow whole suite the landing line passes earns one split run, with ak's concurrent branch
check; a maintenance launch interrupted before its first record leaves only staging proven unused,
and its child is complete only once its record and history row agree it was not needed or merged.
A suite cut into pieces and at its ceiling earns one run a day that makes a group of like tests
cheaper (`TidyRun`).

Offline: temporary HOME, fake check lengths, admission and launches; short local proof commands.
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
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import (care_release, config, gate, gc, handback, history, host, land, record, run,
                      suite_times, task, watch)
from fixtures.clock import Clock
import test_lander_red_main as red_main
import test_suite_pieces as pieces


class SplitSuiteRun(unittest.TestCase):
    def setUp(self):
        pieces.SuitePieces.setUp(self)
        self.repo = self.root / "acme"
        self.repo.mkdir()
        run.git(self.repo, "init", "-q", "-b", "main")
        self.cfg = config.load()
        self.state = {**record.read_state(self.run_dir), "repo": str(self.repo), "target": "main",
                      "base": "origin/main", "launched_session": "seat",
                      "workers": ["opus"], "reviewers": ["astra"]}
        record.save_state(self.run_dir, self.state)
        self.prepared, self.spawned = [], []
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

    def start(self, command="true", seconds=121):
        """The start a green check of the line makes; where `command`'s cost record is."""
        path = gate.suite_cost(command, self.repo, None)[0]
        gate.split_suite_run(self.run_dir, self.state, command, seconds, path, self.logs.append)
        return path

    def line(self, seconds):
        """A landing line of its own whose checks report `seconds` for each passing command."""
        line = red_main.RedMain()
        self.addCleanup(line.doCleanups)
        line.setUp()
        check = line.gate_run
        def slow(*args, took, **kw):
            answer = check(*args, took=took, **kw)
            took.update(dict.fromkeys(took, (seconds, 0)))
            return answer
        line.gate_run = slow
        return line

    def test_a_green_whole_check_of_the_line_starts_the_split(self):
        line = self.line(240)
        first = line.member("fix-a", **{"a.txt": "a\n"})
        linked = line.root / "linked"
        run.git(line.repo, "worktree", "add", "-q", "--detach", str(linked))
        with record.record(first) as state:
            state["repo"] = str(linked)
        land.check_line(line.turn)
        self.assertIn("land", line.wait(first))
        [(directory, _)] = line.prepared
        child = record.read_state(directory)
        self.assertEqual(
            (child["split_suite"], child["launched_session"], child["followup"]["run"]),
            (red_main.SUITE, "seat", "fix-a"))
        text = (directory / "task.md").read_text()
        self.assertIn("# Split the slow test suite", text)
        self.assertIn("ran whole for 240 seconds", text)
        path = gate.suite_cost(red_main.SUITE, line.repo, None)[0]
        cost = gate.read_suite_cost(path)
        self.assertEqual((cost["green_seconds"], cost["split_run"]), (240, directory.name))
        shutil.rmtree(directory)    # only the lander's cost record remains
        second = line.member("fix-b", joined=2, **{"b.txt": "b\n"})
        land.check_line(line.turn)
        self.assertIn("land", line.wait(second))
        self.assertEqual((len(line.checks), len(line.prepared)), (2, 1))
        self.assertEqual(gate.read_suite_cost(path)["split_run"], directory.name)

    def test_only_a_green_whole_check_of_the_slow_line_as_declared_starts_it(self):
        def red(task_file):     # beside a suite that passes
            task_file.write_text(task_file.read_text().replace("true  # once", "false  # once"))
        cut = {"AGENTS.md": f"---\ntests: {red_main.SUITE} # AK_SHARD\n---\n"}
        for case, seconds, files, spoil, verdict in (
                ("quick", 120, {}, None, "land"), ("red", 240, {}, red, "fix"),
                ("the change cuts it", 240, cut, None, "land")):
            with self.subTest(case):
                line = self.line(seconds)
                member = line.member("fix-a", **files)
                if spoil:
                    spoil(member / "task.md")
                land.check_line(line.turn)
                self.assertIn(verdict, line.wait(member))
                self.assertEqual(line.prepared, [])

    def test_a_green_length_that_could_not_be_saved_starts_no_split(self):
        line = self.line(240)
        first = line.member("fix-a")
        save = gate.write_suite_cost

        def fail(path, updates):
            if "green_seconds" in updates:
                raise OSError("disk full")
            save(path, updates)
        with patch.object(gate, "write_suite_cost", fail):
            land.check_line(line.turn)
        self.assertIn("land", line.wait(first))
        self.assertEqual(line.prepared, [])

    def test_a_failed_start_leaves_the_split_to_the_next_green_whole_check(self):
        line, logs = self.line(240), []
        first = line.member("fix-a", **{"a.txt": "a\n"})
        with patch.object(handback, "start_followups", side_effect=RuntimeError("no start")):
            land.check_line(line.turn, logs.append)
        self.assertIn("land", line.wait(first))
        self.assertIn("WARN could not start the suite split: no start", logs)
        second = line.member("fix-b", joined=2, **{"b.txt": "b\n"})
        land.check_line(line.turn)
        self.assertEqual(record.read_state(line.prepared[0][0])["followup"]["run"], second.name)

    def test_the_two_minute_floor_and_what_the_run_is_told(self):
        for seconds, count in ((119, 0), (120, 0), (120.01, 1)):
            self.start(seconds=seconds)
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
                       "`AK_NOT_THERE`", "cannot be loaded in both", "only where its variable is set",
                       "`AK_SHARD=1/1`", "each once",
                       "`PASS  <file> (<seconds>s)` for each file that passes"):
            self.assertIn(phrase, body)

    def test_a_line_already_cut_starts_nothing(self):
        self.start("true # AK_SHARD")
        self.assertEqual(self.spawned, [])

    def test_each_line_gets_one_run_whatever_its_ending_even_after_retention(self):
        path = self.start()
        directory = self.spawned[0]
        receipt = record.read_state(directory)
        for ending in ("running", "queued", "pass", "fail", "blocked", "not_needed", "stopped"):
            record.save_state(directory, {**receipt, "state": ending})
            self.start()
            self.assertEqual(self.spawned, [directory], ending)
            self.assertEqual(gate.read_suite_cost(path)["split_run"], directory.name)
        shutil.rmtree(directory)
        self.start()
        self.assertEqual(self.spawned, [directory])
        self.start("echo changed")
        self.assertEqual(len(self.spawned), 2)

    def test_a_changed_line_waits_for_the_repositories_open_split(self):
        self.start()
        path = self.start("echo changed")
        self.assertEqual(len(self.spawned), 1)
        self.assertNotIn("split_run", gate.read_suite_cost(path))
        directory = self.spawned[0]
        record.save_state(directory, {**record.read_state(directory), "state": "fail"})
        self.start("echo changed")
        self.assertEqual(len(self.spawned), 2)

    def test_repository_and_session_are_taken_from_the_discovering_run(self):
        self.start()
        other = self.root / "another-project"
        other.mkdir()
        run.git(other, "init", "-q", "-b", "main")
        self.state.update(repo=str(other), launched_session="other-seat")
        self.repo = other
        self.start()
        self.assertEqual(len(self.spawned), 2)
        child = record.read_state(self.spawned[-1])
        self.assertEqual(child["repo"], str(other))
        self.assertEqual(child["launched_session"], "other-seat")

    def test_competing_launches_and_a_queued_launch_failure_keep_one_receipt(self):
        with patch.object(run, "spawn_bg", side_effect=OSError("fixture launch failure")), \
                ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: self.start(), range(3)))
        self.assertEqual(len(self.prepared), 1)
        self.assertTrue(record.read_state(self.prepared[0][0])["slot_waiting"])
        self.start()
        self.assertEqual(len(self.prepared), 1)
        self.assertTrue(any("fixture launch failure" in line for line in self.logs))

    def test_closed_executorless_and_seatless_runs_do_not_consume_the_line(self):
        with patch.object(watch, "seat_closed", return_value=True):
            self.start()
        workers = config.session_records()["seat"].get("workers")
        config.update_session("seat", workers=[])          # it launches no task
        self.start()
        config.update_session("seat", workers=workers)
        self.state["launched_session"] = None
        path = self.start()
        self.assertEqual(self.spawned, [])
        self.assertNotIn("split_run", gate.read_suite_cost(path))
        self.state["launched_session"] = "seat"
        self.start()
        self.assertEqual(len(self.spawned), 1)

    def test_aks_check_reads_the_branch_and_runs_all_three_pieces_concurrently(self):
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
            run.launch_for_seat(directory, self.state, {"repo": str(self.repo)}, self.cfg)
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


CART, TAX, LOGIN = "tests/test_cart.py", "tests/test_cart_tax.py", "tests/test_login.py"
# Runs the files AK_ONLY lists, once both sides started, at the seconds each one's text gives.
RUNNER = """import os, pathlib, signal, time
started = pathlib.Path(os.environ["STARTED"])
(started / str(os.getpid())).touch()
signal.alarm(60)
while len(list(started.iterdir())) < 2:
    time.sleep(0.01)
assert os.environ["AK_SHARD"] == "1/1"
code = 0
for name in pathlib.Path(os.environ["AK_ONLY"]).read_text().splitlines():
    seconds, *unnamed = pathlib.Path(name).read_text().split()
    if seconds == "setup":      # a runner may end red for a name it has no test of
        code = print(name, file=open(os.environ["AK_NOT_THERE"], "a")) or 1
        continue
    if not unnamed:
        print(name, file=open(os.environ["AK_RAN"], "a"))
    if pathlib.Path(os.environ.get("AK_TIMES", "")).is_file():     # only then ak keeps them
        print(f"PASS  {name} ({float(seconds)}s)")
raise SystemExit(code)
"""


class TidyRun(unittest.TestCase):
    prepare, spawn, line = SplitSuiteRun.prepare, SplitSuiteRun.spawn, SplitSuiteRun.line

    def setUp(self):
        SplitSuiteRun.setUp(self)
        self.now, clock = time.time(), Clock(time.sleep)
        clock.time = lambda: self.now
        self.times = {CART: 300, TAX: 200, LOGIN + "::a": 60, LOGIN + "::b": 40}
        for patcher in (patch.object(gate, "time", clock), patch.object(handback, "time", clock),
                        patch.object(host, "cpu_count", return_value=1), patch.object(
                            suite_times, "handed", side_effect=lambda _: json.dumps(self.times))):
            self.stack.enter_context(patcher)
        self.commit({CART: "cart_total rounded", TAX: "cart_total tax", LOGIN: "session"}, "main")
        run.git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    def commit(self, files, *targets):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(exist_ok=True)
            path.unlink() if text is None else path.write_text(text)
        run.git(self.repo, "add", "-A")
        run.git(self.repo, "-c", "user.name=a", "-c", "user.email=a@acme.test", "commit", "-qm", "x")
        for target in targets:
            run.git(self.repo, "update-ref", f"refs/remotes/origin/{target}", "HEAD")

    def start(self, count, command="true # AK_SHARD"):
        """A green check of the line, `count` runs started by then: the first file each had."""
        path = gate.suite_cost(command, self.repo, None)[0]
        gate.tidy_suite_run(self.run_dir, self.state, command, self.repo, path, self.logs.append)
        self.assertEqual(len(self.spawned), count, self.logs)
        return [each["files"][0] for each in gate.read_suite_cost(path).get("tidy_runs", [])]

    def test_a_green_whole_check_of_a_cut_suite_at_its_ceiling_starts_it(self):
        line, self.times = self.line(240), {"test_a.py": 600}
        line.member("fix-a", **{"test_a.py": "a\n", "AGENTS.md":
                                f"---\ntests: {red_main.SUITE} # AK_SHARD\n---\n"})
        land.check_line(line.turn)
        child = record.read_state(line.prepared[0][0])
        self.assertEqual((child["launched_session"], child["followup"]["run"]), ("seat", "fix-a"))

    def test_the_costliest_file_and_those_like_it_are_the_task(self):
        self.start(1)
        path = self.spawned[0] / "task.md"
        body = task.parse_task(path)[1]
        self.assertEqual(task.done_when(body, path),    # the login shares no word with the cart
                         [f"{config.REPO}/bin/ak cheaper {CART} {TAX}"])
        for phrase in (f"`{CART}`: 300 s", f"`{TAX}`: 200 s", "half as long as today",
                       "put the fault it was written for back in"):
            self.assertIn(phrase, body)
        ended = {**record.read_state(self.spawned[0]), "state": "blocked"}
        self.assertFalse(handback.routine_ending(ended))    # typed to the seat, as a split's is

    def test_one_a_day_none_while_one_is_open_and_no_file_again_for_90_days(self):
        self.start(1)
        self.now += 86400
        with patch.multiple(self, run_dir=self.spawned[0], state=record.read_state(self.spawned[0])):
            self.start(1)       # its own green check, while it is still open
        self.start(1, "echo; true # AK_SHARD")      # nor does a changed line's suite start one
        record.save_state(self.spawned[-1], {"state": "fail"})
        self.now -= 1
        self.start(1)
        self.now += 1
        self.assertEqual(self.start(2), [CART, LOGIN])
        record.save_state(self.spawned[-1], {"state": "fail"})
        self.now += 89 * 86400
        self.start(2)           # each file had its run
        self.now += 1
        self.assertEqual(self.start(3), [LOGIN, CART])

    def test_a_failed_start_spends_no_file_unless_the_tick_takes_it_up(self):
        for failure in (OSError("disk full"), RuntimeError("no start")):
            with patch.object(run, "prepare", side_effect=failure):
                self.assertEqual(self.start(0), [])
            self.assertIn(str(failure), self.logs[-1])
        with patch.object(run, "spawn_bg", side_effect=OSError("no child")):
            self.assertEqual(self.start(0), [CART])     # its record waits for a slot

    def test_a_small_uncut_or_untimed_suite_reads_nothing_more(self):
        with patch.object(gate, "tidied") as tidied:
            self.start(0, "true")
            self.times[CART] = 299
            self.start(0)
            self.times = {}
            self.start(0)
        tidied.assert_not_called()

    def test_its_check_compares_both_sides_at_once(self):
        a, b, new = "tests/test_a.py", "tests/test_b.py", "tests/test_set up é.py"
        self.commit({"runner.py": RUNNER, a: "300", b: "180", "AGENTS.md":
                     "---\ntests: python3 runner.py # AK_SHARD\n---\n"}, "main", "release")
        for files, argv, code, said in (
                ({a: "75", b: None}, (a, b), 0, "480 s on main, 75 s here"),
                ({a: "140"}, (a, b), 0, "480 s on main, 320 s here"),
                ({a: "140.1"}, (a, b), 1, "480 s on main, 320.1 s here"),
                ({a: "75", b: None, "tests/test_new.py": "300"}, (a, b), 1, "480 s on main, 375 s here"),
                ({a: None, b: None, "tests/a.test.ts": "480"}, (a, b), 1, "480 s on main, 480 s here"),
                ({a: "75", b: "60", new: "setup"}, (a, b), 0, "480 s on main, 135 s here"),
                ({a: "75", b: "red", new: "setup"}, (a, b), 1, "here: exit 1"),
                ({a: "75", b: "red"}, (a, b), 1, "here: exit 1"),
                ({a: "75", b: "10 unnamed"}, (a, b), 1, f"missing: {b}"),
                # a file it takes out unasked counts too, on the target named
                ({a: None}, ("--target", "release", b), 0, "480 s on release, 180 s here")):
            with self.subTest(files):
                run.git(self.repo, "checkout", "-qB", "fix-api", "origin/main")
                self.commit(files)
                done = subprocess.run(
                    [REPO / "bin" / "ak", "cheaper", *argv], cwd=self.repo, text=True, timeout=60,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    env={**os.environ, "STARTED": tempfile.mkdtemp(dir=self.root)})
                self.assertEqual(done.returncode, code, done.stdout)
                self.assertIn(said, done.stdout)
                self.assertNotRegex(done.stdout, r"(?m)^PASS  ")    # kept as no time of the suite's


if __name__ == "__main__":
    unittest.main()
