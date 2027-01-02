"""A slow whole suite the landing line passes earns one split run, with ak's concurrent branch
check; a maintenance launch interrupted before its first record leaves only staging proven unused,
and its child is complete only once its record and history row agree it was not needed or merged.
A suite cut into pieces and at its ceiling earns one run a day that makes a group of like tests
cheaper (`TidyRun`).

Offline: temporary HOME, fake check lengths, admission and launches; short local proof commands.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import (config, delivery_latency, gate, handback, history, host, land, record, run,
                      suite_times, task, watch)
from fixtures.clock import Clock
import test_lander_red_main as red_main
import test_suite_pieces as pieces


@contextmanager
def launching_version(root):
    installed = root / ".local/bin/ak"
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.symlink_to(REPO / "bin/ak")
    with tempfile.TemporaryDirectory(dir=root) as folder:
        version = Path(folder)
        (version / "bin").mkdir()
        (version / "bin/ak").symlink_to(REPO / "bin/ak")
        with patch.object(config, "REPO", version):
            yield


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
                ("quick", min(delivery_latency.TARGETS), {}, None, "land"),
                ("red", 240, {}, red, "fix"),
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

    def test_the_median_delivery_target_is_the_floor_and_what_the_run_is_told(self):
        budget = min(delivery_latency.TARGETS)
        for seconds, count in ((budget - 0.125, 0), (budget, 0), (budget + 0.125, 1)):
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
        for phrase in (f"for {budget + 0.125:g} seconds, longer than the {budget:g} the median",
                       "`tests:` line in AGENTS.md's front matter, added where missing",
                       "Keep every existing test",
                       "AK_SHARD=k/N", "1-based", "everything when unset", "--shard=k/N",
                       "conftest", "by position", "no temp dir, port, database or other file",
                       "every test exactly once", "`AK_RAN`", "`AK_FAILED`", "`AK_ONLY`",
                       "`AK_NOT_THERE`", "cannot be loaded in both", "only where its variable is set",
                       "`AK_SHARD=1/1` without `AK_TIMES`", "`AK_SHARD`, `AK_ONLY` and `AK_TIMES` unset",
                       "same nonempty set of tests, each once",
                       "possibly empty", "A test without a time there still runs",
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
        with launching_version(self.root):
            self.start()
        _, body, _ = task.parse_task(self.spawned[0] / "task.md")
        check, = task.done_when(body, self.spawned[0] / "task.md")
        (config.ENV / "acme.env").write_text("PYTEST_ADDOPTS=--strict-markers\n")
        run.load_repo_env(self.repo)

        def proof():
            return subprocess.run(["bash", "-c", check], cwd=self.repo,
                                  capture_output=True, text=True, timeout=15,
                                  env={**gate.suite_env(), "AK_SHARD": "99/99"})
        for declaration in ("", "---\ntests: true\n---\n"):
            (self.repo / "AGENTS.md").write_text(declaration)
            self.assertNotEqual(proof().returncode, 0)
        (self.repo / "suite.py").write_text('''import os, pathlib, sys, time
assert os.environ["PYTEST_ADDOPTS"] == "--strict-markers"
tests = [str(i) for i in range(9)]
def name(key, names):
    with open(os.environ.get(key, os.devnull), "a") as named:
        named.writelines(f"{test}\\n" for test in names)
if "AK_ONLY" in os.environ:
    asked = pathlib.Path(os.environ["AK_ONLY"]).read_text().split()
    name("AK_RAN", [test for test in asked if test in tests])
    name("AK_NOT_THERE", [test for test in asked if test not in tests])
    sys.exit()
if "AK_SHARD" not in os.environ or (
        os.environ["AK_SHARD"] == "1/1" and not pathlib.Path("piecemeal").exists()):
    name("AK_RAN", tests)
    sys.exit()
k, n = map(int, os.environ["AK_SHARD"].split("/"))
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
        (self.repo / "piecemeal").touch()     # fails only as 1/1
        self.assertNotEqual(proof().returncode, 0)
        (self.repo / "piecemeal").unlink()
        shutil.rmtree(self.repo / "proof")
        (self.repo / "fail").touch()
        self.assertNotEqual(proof().returncode, 0)
        self.assertEqual(len(list((self.repo / "proof").glob("tests-*"))), 3)

    def test_aks_check_hands_all_but_the_two_whole_runs_the_recorded_times(self):
        (self.repo / "AGENTS.md").write_text("---\ntests: python3 suite.py # AK_SHARD\n---\n")
        (self.repo / "suite.py").write_text('''import os, pathlib
tests = ["alpha", "beta", "gamma"]
path = os.environ.get("AK_TIMES")
times = pathlib.Path(path).read_text() if path else None
if path:
    pathlib.Path(path).write_text("spoiled")    # reaches no other run
ran = pathlib.Path(os.environ["AK_RAN"])
pathlib.Path("given", ran.name).write_text(repr(times))
if "AK_ONLY" in os.environ:
    asked = pathlib.Path(os.environ["AK_ONLY"]).read_text().split()
    pathlib.Path(os.environ["AK_NOT_THERE"]).write_text(
        "".join(f"{test}\\n" for test in asked if test not in tests))
    mine = [test for test in asked if test in tests]
else:
    k, n = map(int, os.environ.get("AK_SHARD", "1/1").split("/"))
    mine = tests[k - 1::n]
    if times and pathlib.Path("drops").exists():
        mine = [test for test in mine if test in times]
ran.write_text("".join(f"{test}\\n" for test in mine))
''')
        self.stack.enter_context(chdir(self.repo))
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_TIMES": str(self.root / "caller"), "AK_SHARD": "99/99", "AK_ONLY": "caller"}))
        given = self.repo / "given"
        given.mkdir()
        for times in ("", json.dumps({"alpha": 8, "gamma": 0.4})):
            with self.subTest(times), patch.object(suite_times, "handed", return_value=times):
                gate.check_suite_pieces()
                self.assertEqual({path.name: path.read_text() for path in given.iterdir()}, {
                    "whole": "None", "unsharded": "None", **dict.fromkeys(
                        ("1", "2", "3", *(f"{trial}-AK_RAN" for trial in
                                          ("one", "two", "missing", "both"))), repr(times))})
                (self.repo / "drops").touch()
                if times:
                    with self.assertRaisesRegex(SystemExit, "'beta' 0/1"):
                        gate.check_suite_pieces()
                else:
                    gate.check_suite_pieces()    # no times: that split still holds every test
                (self.repo / "drops").unlink()


CART, TAX, LOGIN = "tests/test_cart.py", "tests/test_cart_tax.py", "tests/test_login.py"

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
        for key in gate.SUITE_CONTROLS:     # a suite running this file hands it its own
            os.environ.pop(key, None)       # put back with the environment `setUp` patched
        self.now, clock = time.time(), Clock(time.sleep)
        clock.time = lambda: self.now
        self.times = {CART: 300, TAX: 200, LOGIN + "::a": 60, LOGIN + "::b": 40}
        for patcher in (patch.object(gate, "time", clock), patch.object(handback, "time", clock),
                        patch.object(host, "cpu_count", return_value=1), patch.object(
                            suite_times, "_kept", side_effect=lambda *_: json.dumps(self.times))):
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
        self.commit({os.fsdecode(raw): "cart_total rounded" for raw in (b"test_\xff.py", b"test_\xfe.py")})
        self.times.update({"test_\udcff.py": 310, "test_\udcfe.py": 30})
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

    def test_the_comparison_runs_after_the_launching_version_is_gone(self):
        with launching_version(self.root):
            self.start(1)
        path = self.spawned[0] / "task.md"
        check, = task.done_when(task.parse_task(path)[1], path)
        self.commit({"runner.py": RUNNER, CART: "300", TAX: "180", "AGENTS.md":
                     "---\ntests: python3 runner.py # AK_SHARD\n---\n"}, "main")
        self.commit({CART: "120", TAX: None})
        done = subprocess.run(["bash", "-c", check], cwd=self.repo, text=True, timeout=60,
                              capture_output=True,
                              env={**os.environ, "STARTED": tempfile.mkdtemp(dir=self.root)})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("480 s on main, 120 s here", done.stdout)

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
        self.commit({LOGIN: "cart_total session"})
        self.assertEqual(self.start(2), [CART, LOGIN])
        path = self.spawned[-1] / "task.md"
        self.assertEqual(task.done_when(task.parse_task(path)[1], path),
                         [f"{config.REPO}/bin/ak cheaper {LOGIN}"])
        record.save_state(self.spawned[-1], {"state": "fail"})
        self.now += 89 * 86400
        self.start(2)           # each file had its run
        self.now += 1
        self.assertEqual(self.start(3), [LOGIN, CART])
        path = self.spawned[-1] / "task.md"
        self.assertEqual(task.done_when(task.parse_task(path)[1], path),
                         [f"{config.REPO}/bin/ak cheaper {CART} {TAX}"])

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

    def cheaper(self, *argv, **env):
        # ak's own folders are read-only in the box of the builder who asks before handing in
        (home := Path(tempfile.mkdtemp(dir=self.root))).chmod(0o500)
        return subprocess.run(
            [REPO / "bin" / "ak", "cheaper", *argv], cwd=self.repo, text=True, timeout=60,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env={**os.environ, "HOME": str(home), "STARTED": tempfile.mkdtemp(dir=self.root), **env})

    def timed_cart(self, seconds):
        self.commit({"runner.py": RUNNER, CART: str(seconds), "AGENTS.md":
                     "---\ntests: python3 runner.py\n---\n"}, "main")

    def test_the_branch_sets_the_time_even_when_a_tag_would_pass(self):
        self.timed_cart(300)
        for tag in ("origin/main", "refs/remotes/origin/main", "origin/team/dev"):
            run.git(self.repo, "tag", tag)
        self.commit({CART: "90"}, "main", "team/dev")
        for seconds, code in ((72, 1), (60, 0)):
            self.commit({CART: str(seconds)})
            for name in (None, "main", "team/dev"):
                with self.subTest(seconds=seconds, target=name):
                    args = ("--target", name) if name else ()
                    done = self.cheaper(*args, CART)
                    self.assertEqual(done.returncode, code, done.stdout)
                    self.assertIn(f"90 s on {name or 'main'}, {seconds} s here", done.stdout)
        run.git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        run.git(self.repo, "branch", "origin/main")
        for args in ((), ("--target", "main")):
            done = self.cheaper(*args, CART)
            self.assertEqual(done.returncode, 2, done.stdout)

    def test_a_commit_of_the_target_has_nothing_to_compare(self):
        self.timed_cart(45)
        self.commit({CART: "90"}, "main")
        # the tip, and an older one that would pass: its test took half as long
        for commit in ("origin/main", "origin/main^"):
            with self.subTest(commit):
                run.git(self.repo, "checkout", "-q", "--detach", commit)
                done = self.cheaper(CART, STARTED=(started := tempfile.mkdtemp(dir=self.root)))
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("nothing to compare", done.stdout)
                self.assertEqual(os.listdir(started), [])    # neither side's tests ran

    def test_a_target_expression_uses_origins_reflog(self):
        self.timed_cart(240)
        self.commit({CART: "45"}, "main")
        self.commit({CART: "36"})
        done = self.cheaper("--target", "HEAD@{0}", CART)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("45 s on HEAD@{0}, 36 s here", done.stdout)

    def test_without_a_default_the_current_branch_can_be_named_origin_main(self):
        run.git(self.repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.timed_cart(300)
        run.git(self.repo, "switch", "-qc", "origin/main")
        run.git(self.repo, "tag", "origin/main")
        self.commit({CART: "90"})
        run.git(self.repo, "tag", "HEAD", "HEAD^")
        (self.repo / CART).write_text("72")
        sibling = self.root / "other"
        run.git(self.repo, "init", "-q", str(sibling))
        done = self.cheaper(CART, GIT_DIR=str(sibling / ".git"))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("90 s on origin/main, 72 s here", done.stdout)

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
                done = self.cheaper(*argv)
                self.assertEqual(done.returncode, code, done.stdout)
                self.assertIn(said, done.stdout)
                self.assertNotRegex(done.stdout, r"(?m)^PASS  ")    # kept as no time of the suite's

    def test_neither_side_starts_before_both_sides_files_are_written(self):
        self.timed_cart(300)
        self.commit({CART: "90"})
        write, popen, started = Path.write_text, subprocess.Popen, []

        def start(*args, **kw):
            if "AK_TIMES" in (kw.get("env") or {}):
                started.append(kw["cwd"])
                raise AssertionError("a suite started")
            return popen(*args, **kw)

        for unwritable in ("here-AK_ONLY", "here-AK_TIMES"):
            def fail(path, *args, **kw):
                if path.name == unwritable:
                    raise OSError("disk full")
                return write(path, *args, **kw)

            with (self.subTest(unwritable), chdir(self.repo), patch.dict(os.environ),
                  patch.object(Path, "write_text", fail),
                  patch.object(subprocess, "Popen", side_effect=start)):
                with self.assertRaisesRegex(OSError, "disk full"):
                    gate.check_cheaper([CART])
                self.assertEqual(started, [])


if __name__ == "__main__":
    unittest.main()
