"""A nightly fix seeds its `AK_ONLY` command's CPU and memory from the suite under the same
resolved launch checkout before launch, leaving other fields, stores and differing `# once`
main checkouts alone, and hands that command's names to every piece a suite helper runs. On the
target a sharded one goes once, as one piece, and clears the fix only by naming each test as run,
none of them as failed or not there too."""

from contextlib import ExitStack, closing
import copy
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import threading
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import SHM, Sandbox, account_home
from agentkit import (box, config, gate, gitcall, helper, history, machines, nightly, record,
                      roundloop, run, suite_times, task as taskfile, turns, waiter, worker)

SUITE = 'cat "$AK_ONLY"'
SHARDED = 'test -f "$AK_TIMES" -a -n "$AK_SHARD" && cat "$AK_ONLY"'
ORDINARY = 'echo "handed ${AK_ONLY-nothing}"'
FALLBACK = (gate.HEAVY_CPUS, gate.HEAVY_MEM_MB)
# 120 names, the first ones shell to anything that reads them as more than data.
NAMES = ["tests/it's.py::t", 'tests/a b.py::t["$HOME"]', "tests/a.py::$(exit 3)`exit 4`; exit 5 #",
         "tests/a.py::\\t  *\t{a,b} \u00e9 'EOF'", *(f"tests/a.py::t{n}" for n in range(116))]
LISTED = "".join(f"{name}\n" for name in NAMES[:100])
# A helper of three places. A piece sees its own parcel's files, named as piece.sh names them,
# and none of the home's tasks; what it says is kept by tree and piece.
SSH = r"""#!/bin/bash
here=$(dirname "$0")
eval "set -- $2"
echo "$5" >>"$here/calls"
case $5 in
probe) printf 'cpus 6\nload 0\nroom_mb 524288\n' ;;
prepare) echo "$6" >>"$here/trees"; mkdir "$here/$6" && tar -x -C "$here/$6" ;;
run) for name in AK_TIMES AK_ONLY; do [ ! -f "$here/$6/$name" ] || export "$name=$here/$6/$name"; done
  AK_SHARD=${12} bwrap --dev-bind / / --tmpfs "$here/../home/tasks" bash -c "${16}" \
    >"$here/said-$6-${12%/*}" ;;
esac
"""


class NightlyFixCost(Sandbox):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Static for the git binary and this checkout: probe once instead of every subtest.
        cls._local_vars = gitcall.tool_run(["git", "rev-parse", "--local-env-vars"])
        cls._repo_head = waiter.head(config.REPO)

    def setUp(self):
        # Keep fixture repos, SQLite history and records off the busy checkout disk.
        super().setUp(directory=SHM)
        # A gate ends by killing what its run marked: never the run these tests are started in.
        self.stack.enter_context(patch.dict(os.environ, {
            worker.RUN_MARKER: "", "AK_PARENT_RUN": "", "AK_RUN_LOG": ""}))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        # Neither host /run services nor Go builds exist in these fixtures.
        self.stack.enter_context(patch.object(box, "_copy_run", lambda *_args, **_kw: None))
        self.stack.enter_context(patch.object(box, "_go_cache", lambda *_args, **_kw: None))
        real_tool_run, real_head = gitcall.tool_run, waiter.head
        self.stack.enter_context(patch.object(
            gitcall, "tool_run",
            side_effect=lambda cmd, *args, **kw: self._local_vars
            if cmd == ["git", "rev-parse", "--local-env-vars"] and not args and not kw
            else real_tool_run(cmd, *args, **kw)))
        self.stack.enter_context(patch.object(
            waiter, "head",
            side_effect=lambda repo, env=None, **_kw: self._repo_head
            if Path(repo) == config.REPO else real_head(repo, env=env)))
        self.repo = self.make_repo("acme", SUITE)
        self._linked = None
        self._previous_fix = None

    @property
    def linked(self):
        if self._linked is None:
            self._linked = self.root / "linked"
            gitcall.git(self.repo, "worktree", "add", "-q", "-b", "side", str(self._linked), "HEAD")
        return self._linked

    def make_repo(self, name, tests):
        origin = self.root / f"{name}.git"
        repo = self.root / name
        gitcall.git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        gitcall.git(self.root, "init", "-q", "-b", "main", str(repo))
        (repo / "AGENTS.md").write_text(f"---\ntests: {tests}\nhealth: none\n---\n# {name}\n")
        gitcall.git(repo, "add", "AGENTS.md")
        gitcall.git(repo, "commit", "-qm", "base", env=gitcall.STAMP)
        gitcall.git(repo, "remote", "add", "origin", str(origin))
        gitcall.git(repo, "push", "-q", "-u", "origin", "main")
        gitcall.git(repo, "remote", "set-head", "origin", "main")
        return repo

    def set_tests(self, repo, tests):
        content = f"---\ntests: {tests}\nhealth: none\n---\n# acme\n"
        if (repo / "AGENTS.md").read_text() == content:
            return
        (repo / "AGENTS.md").write_text(content)
        gitcall.git(repo, "commit", "-aqm", "tests", env=gitcall.STAMP)
        gitcall.git(repo, "push", "-q", "origin", "main")

    def cost_path(self, command, checkout):
        return gate._suite_cost_path(command, Path(checkout).resolve())

    def task_command(self, checkout, started, names, tests):
        task = nightly._write_task(checkout, started, names, tests)
        _, body, _ = taskfile.parse_task(task)
        return taskfile.split_once(taskfile.done_when(body, task)[0])[0]

    def launch(self, checkout, tests=SUITE, started="night-1", names=("tests/a.py::t1",),
               *, measure=True):
        seen = {}

        def spawn(run_dir, argv):
            _, body, _ = taskfile.parse_task(run_dir / "task.md")
            cmd, once = taskfile.split_once(taskfile.done_when(body, run_dir / "task.md")[0])
            seen.update(run_dir=run_dir, cmd=cmd, once=once)
            if measure:
                seen.update(at_launch=gate.suite_cost(cmd, checkout, run_dir)[1:],
                            landing=gate.suite_cost(cmd, checkout, None)[1:])

        with patch.object(run, "spawn_bg", side_effect=spawn), \
                patch.object(run, "preset_models", return_value=("opus", "astra")):
            nightly._start(checkout, started, list(names), tests)
        return seen

    def test_first_check_and_borrowed_tip_see_measured_cost_only(self):
        source = {"cpus": 1.52, "mem_mb": 957, "quiet": [11, 22],
                  "green_seconds": 300, "green_cpus": 1.4, "green_source": "src"}
        src_path = self.cost_path(SUITE, self.repo)
        gate.write_suite_cost(src_path, source)
        link = self.root / "acme-link"
        link.symlink_to(self.repo)
        seen = self.launch(link)
        self.assertEqual(seen["at_launch"], (1.52, 957))
        borrowed = self.root / "borrowed"
        gitcall.clone_borrowing(self.repo, borrowed)
        self.assertEqual(gate.suite_cost(seen["cmd"], borrowed, seen["run_dir"])[1:], (1.52, 957))
        self.assertEqual(gate.read_suite_cost(self.cost_path(seen["cmd"], self.repo)),
                         {"cpus": 1.52, "mem_mb": 957})
        self.assertEqual(gate.read_suite_cost(src_path), source)

    def test_single_present_measurement_fills_only_that_field(self):
        cases = (
            ("night-cpu", {"cpus": 1.52, "mem_mb": "bad"}, (1.52, gate.HEAVY_MEM_MB), {"cpus": 1.52}),
            ("night-mem", {"cpus": 0, "mem_mb": 957}, (gate.HEAVY_CPUS, 957), {"mem_mb": 957}),
        )
        for started, source, expected, stored in cases:
            with self.subTest(started=started):
                src_path = self.cost_path(SUITE, self.repo)
                src_path.unlink(missing_ok=True)
                gate.write_suite_cost(src_path, source)
                seen = self.launch(self.repo, started=started)
                self.assertEqual(seen["at_launch"], expected)
                self.assertEqual(gate.read_suite_cost(self.cost_path(seen["cmd"], self.repo)), stored)

    def test_existing_destination_prices_and_extra_fields_stay_intact(self):
        gate.write_suite_cost(self.cost_path(SUITE, self.repo),
                              {"cpus": 1.52, "mem_mb": 957, "quiet": [99], "green_seconds": 500})
        cmd = self.task_command(self.repo, "night-keep", ["tests/a.py::t1"], SUITE)
        dest = self.cost_path(cmd, self.repo)
        gate.write_suite_cost(dest, {"cpus": 2.4, "mem_mb": -5, "quiet": [7], "green_seconds": 42})
        seen = self.launch(self.repo, started="night-keep")
        self.assertEqual(seen["at_launch"], (2.4, 957))
        self.assertEqual(gate.read_suite_cost(dest),
                         {"cpus": 2.4, "mem_mb": 957, "quiet": [7], "green_seconds": 42})
        cmd2 = self.task_command(self.repo, "night-both", ["tests/a.py::t1"], SUITE)
        dest2 = self.cost_path(cmd2, self.repo)
        gate.write_suite_cost(dest2, {"cpus": 2.4, "mem_mb": 1200, "quiet": [3]})
        with patch.object(gate, "write_suite_cost", side_effect=AssertionError("unexpected write")):
            seen2 = self.launch(self.repo, started="night-both")
        self.assertEqual(seen2["at_launch"], (2.4, 1200))

    def test_once_seeds_main_checkout_and_skips_when_main_differs(self):
        tests = f"{SUITE} # once"
        self.set_tests(self.repo, tests)
        gate.write_suite_cost(self.cost_path(tests, self.repo), {"cpus": 1.52, "mem_mb": 957})
        gate.write_suite_cost(self.cost_path(tests, self.linked), {"cpus": 1.9, "mem_mb": 800})
        on_main = self.launch(self.repo, tests=tests, started="night-main-once")
        self.assertTrue(on_main["once"])
        self.assertEqual(on_main["landing"], (1.52, 957))
        on_linked = self.launch(self.linked, tests=tests, started="night-linked-once")
        self.assertTrue(on_linked["once"])
        self.assertEqual(on_linked["at_launch"], FALLBACK)
        self.assertEqual(on_linked["landing"], FALLBACK)
        self.assertFalse(self.cost_path(on_linked["cmd"], self.linked).exists())
        self.assertFalse(self.cost_path(on_linked["cmd"], self.repo).exists())

    def test_linked_worktree_uses_only_its_own_price_never_its_parents(self):
        parent_cost = {"cpus": 3.1, "mem_mb": 1800, "quiet": [5]}
        parent_path = self.cost_path(SUITE, self.repo)
        gate.write_suite_cost(parent_path, parent_cost)
        unpriced = self.launch(self.linked, started="night-linked-empty")
        self.assertEqual(unpriced["at_launch"], FALLBACK)
        self.assertFalse(self.cost_path(unpriced["cmd"], self.linked).exists())
        gate.write_suite_cost(self.cost_path(SUITE, self.linked), {"cpus": 1.52, "mem_mb": 957})
        priced = self.launch(self.linked, started="night-linked-own")
        self.assertEqual(priced["at_launch"], (1.52, 957))
        borrowed = self.root / "borrowed-linked"
        gitcall.clone_borrowing(self.linked, borrowed)
        self.assertEqual(gate.suite_cost(priced["cmd"], borrowed, priced["run_dir"])[1:], (1.52, 957))
        self.assertEqual(gate.read_suite_cost(parent_path), parent_cost)
        self.assertFalse(self.cost_path(priced["cmd"], self.repo).exists())

    def test_refusal_write_failure_unknown_inputs_and_stops(self):
        gate.write_suite_cost(self.cost_path(SUITE, self.repo), {"cpus": 1.52, "mem_mb": 957})
        cmd = self.task_command(self.repo, "night-refused", ["tests/a.py::t1"], SUITE)
        with patch.object(run, "launch_refusal", return_value="refused"), \
                self.assertRaises(config.Error):
            self.launch(self.repo, started="night-refused")
        self.assertFalse(self.cost_path(cmd, self.repo).exists())

        with patch.object(gate, "write_suite_cost", side_effect=OSError("disk full")):
            failed = self.launch(self.repo, started="night-io")
        self.assertEqual(failed["at_launch"], FALLBACK)

        loop = self.root / "loop"
        loop.symlink_to(loop)
        for args in ((None, SUITE, self.repo), (SUITE, "", self.repo),
                     ("other", SUITE, None), ("other", SUITE, ""), ("other", SUITE, loop)):
            gate.inherit_suite_cost(*args, exact=True)

        with patch.object(gate, "write_suite_cost", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            self.launch(self.repo, started="night-stop")

        tests = f"{SUITE} # once"
        self.set_tests(self.repo, tests)
        with patch.object(gitcall, "common_dir", side_effect=gitcall.Stopped("timed out")), \
                self.assertRaises(gitcall.Stopped):
            self.launch(self.repo, tests=tests, started="night-git-stop")

    def on_helper(self):
        """The repository's pieces can go to a helper, and none runs here unless a test lets it."""
        self.fake = self.root / "fake"
        self.fake.mkdir()
        (self.fake / "ssh").write_text(SSH)
        (self.fake / "ssh").chmod(0o755)
        (self.repo / helper.RECIPE).parent.mkdir(parents=True)
        (self.repo / helper.RECIPE).write_text("FROM acme/base\n")
        gitcall.git(self.repo, "add", helper.RECIPE)
        gitcall.git(self.repo, "commit", "-qm", "recipe", env=gitcall.STAMP)
        for target, name, value in (
                # Run through bash so the fake works even when /dev/shm is mounted noexec.
                (machines, "ssh", lambda alias, *_: ["bash", str(self.fake / "ssh"), alias]),
                (machines, "helpers", lambda: ["acme-box"]), (machines, "work", lambda _: ["tests"]),
                (worker, "ACTIVITY_POLL", 0.01), (gate, "_acquire_gate_turn", lambda *_a, **_kw: None)):
            self.stack.enter_context(patch.object(target, name, value))
        self.home = self.stack.enter_context(patch.object(
            worker, "boxed", side_effect=AssertionError("a piece ran at home")))

    def said(self):
        """What each piece there said, by tree in the order they were prepared."""
        log = self.fake / "trees"
        trees = log.read_text().splitlines() if log.exists() else []
        return [[path.read_text() for path in sorted(self.fake.glob(f"said-{tree}-*"))]
                for tree in trees if any(self.fake.glob(f"said-{tree}-*"))]

    def test_the_helper_receives_the_night_selection(self):
        seen = self.launch(self.repo, names=NAMES, measure=False)
        home = subprocess.run(["bash", "-c", seen["cmd"]], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual((home.returncode, home.stdout), (0, LISTED))
        self.on_helper()
        for command, told in ((seen["cmd"], LISTED), (ORDINARY, "handed nothing\n")):
            with self.subTest(command=command):
                ok, text = gate.run_round([command], self.repo, self.root / "round.log", set(), 60,
                                          None, 60, seen["run_dir"])
                self.assertTrue(ok, text)
                self.assertEqual(self.said()[-1], [f"--- $ {command} ---\n{told}"])

    def test_a_split_night_and_the_suites_beside_it_each_read_their_own_tree(self):
        # As a landing runs them: a `# once` line, a list's shared trees and no run directory.
        night = self.launch(self.repo, tests=f"{SHARDED} # once", names=NAMES, measure=False)["cmd"]
        self.on_helper()
        cmds = [f"{ORDINARY} # $AK_SHARD", night, f"{ORDINARY} # again $AK_SHARD"]
        ok, text = gate.run_done_when(cmds, self.repo, self.root / "gate.log", set(), heavy=True)
        self.assertTrue(ok, text)
        ordinary = ["handed nothing\n"] * 6
        self.assertEqual(self.said(), [ordinary, [LISTED] * 6, ordinary])
        calls = (self.fake / "calls").read_text().split()
        self.assertEqual((calls.count("prepare"), calls.count("finish")), (3, 3))

    def test_a_helper_joining_a_split_night_late_reads_its_names_too(self):
        seen = self.launch(self.repo, tests=SHARDED, names=NAMES, measure=False)
        self.on_helper()
        there, limited = threading.Event(), worker.limited

        def turn(*_args, **_kw):
            files = ExitStack()
            return gate._GateHold(files, [files.enter_context((self.root / "slot").open("a"))], pieces=2)

        def piece(*args, **kwargs):
            there.set()
            return limited(*args, **kwargs)

        # The home keeps its first piece until one starts there: a helper that only answered can
        # still find no piece left.
        self.home.side_effect = lambda *_a, **_kw: (0 if there.wait(120) else 1, "", False)
        with patch.object(gate, "_acquire_gate_turn", turn), patch.object(gate, "GATE_POLL", 0.01), \
                patch.object(worker, "limited", piece):
            ok, text = gate.run_done_when([seen["cmd"]], self.repo, self.root / "gate.log", set(),
                                          run_dir=seen["run_dir"], heavy=True)
        self.assertTrue(ok, text)
        self.assertEqual({told for tree in self.said() for told in tree}, {LISTED})

    def test_only_a_night_under_way_ships_names_and_a_piece_without_them_runs_nothing(self):
        seen = self.launch(self.repo, names=NAMES, measure=False)
        times = suite_times.handed(self.repo)
        line, files = gate.pinned(seen["cmd"], times)
        self.assertEqual(files, {"AK_TIMES": times, "AK_ONLY": LISTED})
        self.assertNotIn(NAMES[4], line)
        code = worker.limited(["bash", "-c", line.replace(SUITE, "echo broader")], 30,
                              cwd=str(self.repo), activity=self.root / "piece.log",
                              env=gate.suite_env())[0]
        self.assertFalse(gate.ran_to_end(code), code)
        # A red stack's probe run here keeps the line, and any other line its own list, whatever
        # it exports.
        line, files = gate.pinned(seen["cmd"], times, only=["t"], here=True)
        self.assertEqual((".names" in line, files["AK_ONLY"]), (True, "t\n"))
        other = f"export AK_ONLY={self.repo}/AGENTS.md; {SUITE}"
        self.assertEqual(gate.pinned(other, times)[1], {"AK_TIMES": times})
        self.assertEqual(gate.pinned(other, times, only=["t"])[1], {"AK_TIMES": times, "AK_ONLY": "t\n"})
        path = seen["run_dir"] / "run.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "state": "stopped"}))
        line, files = gate.pinned(seen["cmd"], times)
        self.assertEqual(files, {"AK_TIMES": times})
        self.assertIn(".names", line)

    def fix(self, tests, started, names=NAMES, **changed):
        """The loop of a night's fix run before its first turn, its record as launched but `changed`."""
        if self._previous_fix is not None:
            # Earlier subtests' runs are done; leaving them running makes already_under_way scan all of them.
            prior = record.read_state(self._previous_fix)
            if prior and prior.get("state") == "running":
                record.save_state(self._previous_fix, {**prior, "state": "pass"})
        self.set_tests(self.repo, tests)
        directory = self.launch(self.repo, tests, started, names, measure=False)["run_dir"]
        self._previous_fix = directory
        state = record.read_state(directory)
        state.update({"base": "main", "target": "main", "rounds": 2, "round_summaries": [],
                      "base_sha": gitcall.git(self.repo, "rev-parse", "HEAD"), "executor": "opus",
                      "branch": f"ak/{directory.name}", "reviewer": "astra", "state": "running",
                      **changed})
        record.save_state(directory, state)
        run.history_start(state, lambda _: None)
        return self.loop(directory, state)

    def loop(self, directory, state):
        task = directory / "task.md"
        _, body, _ = taskfile.parse_task(task)
        cmds = gitcall.round_commands(taskfile.done_when(body, task), self.repo, "main",
                                      scratch=False, landing=not state.get("no_merge"))
        return roundloop.Loop(self.cfg, directory, state, {}, lambda _: None, self.repo, body, cmds, "")

    def clone_fix(self, base, suffix):
        """A fresh run directory and history row sharing a launched fix's task and command."""
        directory = base.run_dir.parent / f"{base.run_dir.name}-{suffix}"
        directory.mkdir()
        (directory / "task.md").write_text((base.run_dir / "task.md").read_text())
        state = {**base.state, "run_id": directory.name}
        record.save_state(directory, state)
        run.history_start(state, lambda _: None)
        return roundloop.Loop(self.cfg, directory, state, {}, lambda _: None, self.repo,
                              base.body, base.cmds, "")

    def cache_checkouts(self):
        """Run real `_check_checkout` once per `(source, head)` and copy it for repeated subtests."""
        real, saved = roundloop._check_checkout, {}

        def checkout(source, dst, head):
            key = (Path(source).resolve(), head)
            if key not in saved:
                saved[key] = self.root / f"tip-{len(saved)}"
                real(source, saved[key], head)
            shutil.copytree(saved[key], dst, symlinks=True)

        self.stack.enter_context(patch.object(roundloop, "_check_checkout", side_effect=checkout))

    def cleared(self, loop):
        try:
            roundloop.check_fix_on_tip(loop)
        except turns.NotNeeded:
            return True
        return False

    def rows(self, query, loop):
        with closing(history._connect(readonly=True)) as db:
            return [tuple(row) for row in db.execute(query, (loop.run_dir.name,))]

    def test_the_target_check_runs_the_list_once_and_clears_only_what_it_names_as_run(self):
        self.cache_checkouts()
        work = self.root / "goes"
        work.mkdir()
        self.stack.enter_context(account_home(self.root, places=(work,)))
        self.stack.enter_context(patch.dict(os.environ, {"AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=3))
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0))
        full, part = 'cat "$AK_ONLY" >"$AK_RAN"', 'head -n1 "$AK_ONLY" >"$AK_RAN"'
        red = 'head -n1 "$AK_ONLY" >"$AK_FAILED"; exit 1'
        once = "test -e seen-{0} || {{ touch seen-{0}; {1}; }}"
        script = work / "step.sh"
        script_trace = work / "trace"
        script_tests = (f'{{ echo "$AK_SHARD"; cat "$AK_ONLY"; }} >>{shlex.quote(str(script_trace))}; '
                        f'bash {shlex.quote(str(script))}')
        # Launch the passing case on its own tip/command first, then switch the same repo to a
        # second tip/command for the remaining cases so stale tips or cached suites still fail.
        shared = None
        for index, (name, body, clears, exits, reds) in enumerate((
                ("full", full, True, [0], []),
                ("partial", part, False, [1], []),
                ("silent", "true", False, [1], []),
                ("failed", f"{full}; {red}", False, [1, 1], [(NAMES[0], 0)]),
                ("recovered", f"{full}; {once.format('red', red)}", True, [1, 0], [(NAMES[0], 1)]),
                ("half recovered", f"{once.format('half', f'{full}; {red}')}; {part}", False, [1, 1], []),
                ("busy", f"{once.format('busy', 'exit 75')}; {full}", True, [75, 0], []))):
            with self.subTest(name):
                if index == 0:
                    trace = work / name
                    tests = f'{{ echo "$AK_SHARD"; cat "$AK_ONLY"; }} >>{shlex.quote(str(trace))}; {body}'
                    loop = self.fix(tests, name)
                    tip = gitcall.git(self.repo, "rev-parse", "origin/main")
                else:
                    if shared is None:
                        shared = self.fix(script_tests, "goes")
                        shared_tip = gitcall.git(self.repo, "rev-parse", "origin/main")
                    trace, tests, tip = script_trace, script_tests, shared_tip
                    trace.unlink(missing_ok=True)
                    script.write_text(body.replace("seen-", f"{work}/seen-"))
                    loop = self.clone_fix(shared, index)
                self.assertEqual(self.cleared(loop), clears, (loop.run_dir / "tip.log").read_text())
                self.assertEqual(trace.read_text(), f"1/1\n{LISTED}" * len(exits))
                self.assertEqual(self.rows("SELECT round, kind, tree, command, exit FROM checks "
                                           "WHERE run_id=? ORDER BY rowid", loop),
                                 [(0, "done-when", tip, tests, code) for code in exits])
                self.assertEqual(self.rows("SELECT test, flaky FROM test_reds WHERE run_id=?", loop),
                                 reds)

    def test_a_green_exit_that_contradicts_itself_clears_nothing_and_goes_once(self):
        self.cache_checkouts()
        work = self.root / "replies"
        work.mkdir()
        self.stack.enter_context(account_home(self.root, places=(work,)))
        self.stack.enter_context(patch.dict(os.environ, {"AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=3))
        names = ["tests/a.py::with spaces", "tests/b.py"]
        failed, absent = 'echo "{}" >"$AK_FAILED"', 'echo "{}" >"$AK_NOT_THERE"'
        case, part = "tests/b.py::case", "tests/a.py::with spaces#2"
        shown = "shown run (AK_RAN) and named as failed (AK_FAILED)"
        missing = f"named as not there (AK_NOT_THERE) though run (AK_RAN): {names[1]}"
        both = f"{failed}; {absent}"
        once = f"test -e {work}/seen || {{ touch {work}/seen; {failed.format(names[1])}; exit 1; }}; "
        script = work / "reply.sh"
        script_trace = work / "trace"
        script_tests = (f'echo "$AK_SHARD" >>{shlex.quote(str(script_trace))}; '
                        f'tac "$AK_ONLY" >"$AK_RAN"; bash {shlex.quote(str(script))}')
        shared = None
        for index, (name, reply, exits, said, reds) in enumerate((
                ("other order", "true", [0], None, []),
                ("failed", failed.format(names[1]), [1], f"{shown}: {names[1]}", [(names[1], 0)]),
                ("failed case", failed.format(case), [1], f"{shown}: {case}", []),
                ("failed part", failed.format(part), [1], f"{shown}: {part}", []),
                ("absent", absent.format(names[1]), [1], missing, []),
                ("failed and absent", both.format(names[1], names[1]), [1],
                 missing, [(names[1], 0)]),
                ("failed and absent case", both.format(case, case), [1],
                 f"named as failed (AK_FAILED): {case}", []),
                ("contradicting re-run", once + failed.format(case), [1, 1], f"{shown}: {case}", []))):
            with self.subTest(name):
                if index == 0:
                    trace = work / name
                    loop = self.fix(f'echo "$AK_SHARD" >>{shlex.quote(str(trace))}; '
                                    f'tac "$AK_ONLY" >"$AK_RAN"; {reply}', name, names)
                else:
                    if shared is None:
                        shared = self.fix(script_tests, "replies", names)
                    trace = script_trace
                    trace.unlink(missing_ok=True)
                    (work / "seen").unlink(missing_ok=True)
                    script.write_text(reply)
                    loop = self.clone_fix(shared, index)
                self.assertEqual(self.cleared(loop), exits == [0])
                self.assertEqual(trace.read_text(), "1/1\n" * len(exits))
                self.assertEqual(self.rows("SELECT exit FROM checks WHERE run_id=? ORDER BY rowid",
                                           loop), [(code,) for code in exits])
                self.assertEqual(self.rows("SELECT test, flaky FROM test_reds WHERE run_id=?", loop),
                                 reds)
                if said:
                    self.assertIn(f"[{said}]", (loop.run_dir / "tip.log").read_text().splitlines())

    def test_a_quiet_list_on_the_target_has_the_whole_silence_and_ceiling(self):
        gate.write_suite_cost(self.cost_path(SHARDED, self.repo), {"quiet": [100] * gate.QUIET_RUNS})
        loop = self.fix(SHARDED, "night-quiet", silence_minutes=20, ceiling_hours=2)
        self.assertEqual(gate.quiet_window(SHARDED, self.repo, loop.run_dir, 20 * 60), 5 * 60)
        given = []

        def quiet_for_18_minutes(_cmd, limit, *, silence, ran, only, on_timeout, **_kw):
            given.append((-(-limit // 3600), silence))    # the hours begun: a slow host spends some
            if silence < 18 * 60:
                on_timeout("silence", os.getpid())
                return worker.TIMEOUT, "", True
            ran += only
            return 0, "", False

        with patch.object(worker, "boxed", quiet_for_18_minutes):
            self.assertTrue(self.cleared(loop))
        self.assertEqual(given, [(2, 20 * 60)])

    def test_any_other_check_on_the_target_runs_as_it_is_written(self):
        self.cache_checkouts()
        def extra(line):
            def add(loop):
                task = loop.run_dir / "task.md"
                task.write_text(task.read_text().removesuffix("```\n") + f"{line}\n```\n")
            return add

        def names(data):
            return lambda loop: nightly._names_file(loop.state["task_file"]).write_bytes(data)

        def swap(loop):
            task = loop.run_dir / "task.md"
            task.write_text(task.read_text().replace(f"; {SHARDED}\n", f"; {SHARDED}; ./also\n"))

        def same(_loop):
            pass

        listed = LISTED.encode()
        base = self.fix(SHARDED, "sharded")
        base_task = (base.run_dir / "task.md").read_text()
        base_names = nightly._names_file(base.state["task_file"])
        base_state = copy.deepcopy(base.state)
        for name, tests, change, changed in (
                ("older", SHARDED, lambda loop: loop.state.pop("night_tests"), {}),
                ("other names", SHARDED, same, {"night_names": NAMES[1:100]}),
                ("no names", SHARDED, names(b""), {"night_names": []}),
                ("unencodable", SHARDED, same, {"night_names": ["\ud800"]}),
                ("cut", SHARDED, names(listed[:-1]), {}), ("bytes", SHARDED, names(b"\xff" + listed), {}),
                ("gone", SHARDED, lambda loop: nightly._names_file(loop.state["task_file"]).unlink(), {}),
                ("beside", SHARDED, extra("./also"), {}), ("landing", SHARDED, extra("./also # once"), {}),
                ("longer", SHARDED, swap, {}),
                ("unsplit", SUITE, same, {}),
                ("once", f"{SHARDED} # once", same, {"no_merge": True})):
            with self.subTest(name):
                if tests == SHARDED:
                    (base.run_dir / "task.md").write_text(base_task)
                    base_names.write_bytes(listed)
                    loop = self.loop(base.run_dir, {**copy.deepcopy(base_state), **changed})
                    change(loop)
                    if change is not same:
                        loop = self.loop(loop.run_dir, loop.state)
                else:
                    loop = self.fix(tests, name, **changed)
                with patch.object(gate, "run_round", return_value=(True, "")) as written, \
                        patch.object(gate, "run_done_when", side_effect=AssertionError(name)):
                    self.assertTrue(self.cleared(loop))
                self.assertEqual(written.call_args.args[0], loop.every)


if __name__ == "__main__":
    unittest.main()
