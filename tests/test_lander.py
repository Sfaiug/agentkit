"""A lander checks parked line members, then each member resumes to land or fix itself.

Offline: real git and gate commands in an acme sandbox, fake process ownership and wakes.
No model, delivery, live state or process cleanup is allowed.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.akbin import rerun_on_tmpfs
from fixtures.landing import proven
from fixtures.sandbox import account_home
from test_capacity_reserve_before_slots import descriptors
from test_key_a_red_check_s_pieces_are_tried_before_the_next_whole_check import PIECES, SUITE as SHARDED_SUITE
from agentkit import (activity, behind, box, config, deliver, gate, gc, helper, host, land, menu, record, roundloop,
                      run, status, statusbar, suite_times, turns, watch, worker)

SUITE = "test -f base.txt && test ! -f broken.txt"
ONCE = "test -f tip.txt && test -f work.txt"


def climb_ladder(turn):
    """Climb the retry ladder of every red target on `turn` at once: the next pass probes
    the tip again and, red past the ladder's last step, starts the target's repair."""
    path = land._trees(turn)[0]
    data = json.loads(path.read_text())
    for entry in data["red"].values():
        entry.update(probes=len(turns.TRANSIENT_BACKOFF), at=0)
    path.write_text(json.dumps(data))
    land.check_line(turn)


class LanderFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-lander-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root, places=(self.root,)))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "",
            "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "AK_HOST_READINGS": json.dumps({"cpus": 16, "load": 0, "free_mb": 16000}),
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        for name in ("HOME", "RUNS", "JOBS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        config.ensure_dirs()
        self.stack.enter_context(patch.object(land, "start_line"))
        # a pass's length is the host's load: one that wrote nothing shrinks no later pass here
        # unless a test says it checked something (test_lander_every_pass_moves_the_line)
        self.stack.enter_context(patch.object(land, "CHECKED", float("inf")))
        self.stack.enter_context(patch.object(record, "process_active", return_value=False))
        self.wake = self.stack.enter_context(patch.object(watch, "launch_resume", return_value=os.getpid()))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        # This host fits no probe of a red stack's narrowing round (land._round): each step runs
        # alone, in the order these tests check.
        self.stack.enter_context(patch.object(gate, "places", return_value=0))
        for module, name in ((worker, "turn"), (worker, "call"), (roundloop, "resolve_conflicts"),
                             (run, "do_merge"), (run, "stop_run_tree")):
            self.stack.enter_context(patch.object(module, name, side_effect=AssertionError(name)))
        self.remote = self.root / "origin.git"
        run.git(self.root, "init", "--bare", "--initial-branch=main", str(self.remote))
        self.repo = self.root / "acme"
        run.git(self.root, "clone", str(self.remote), str(self.repo))
        run.git(self.repo, "config", "user.name", "fixture")
        run.git(self.repo, "config", "user.email", "fixture@localhost")
        (self.repo / "base.txt").write_text("base\n")
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {SUITE}\nhealth: none\n---\n")
        self.commit("base")
        run.git(self.repo, "push", "origin", "main")
        run.git(self.repo, "symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        self.turn = deliver.merge_lock_path(str(self.remote), "origin/main")
        self.checks = []
        self.gate_run = gate.run_done_when
        self.stack.enter_context(patch.object(gate, "run_done_when", side_effect=self.check))

    def commit(self, message):
        run.git(self.repo, "add", ".")
        run.git(self.repo, "commit", "-m", message)

    def advance(self, **files):
        run.git(self.repo, "checkout", "main")
        for name, text in {"tip.txt": "tip\n", **files}.items():
            (self.repo / name).write_text(text)
        self.commit("target moved")
        run.git(self.repo, "push", "origin", "main")
        # The checker must fetch rather than trust the previously recorded target tip.
        run.git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)

    def member(self, name="fix-api", joined=1, method="squash", once=ONCE, **files):
        branch = f"ak/{name}"
        run.git(self.repo, "checkout", "-b", branch, self.base)
        for path, text in {"work.txt": "work\n", **files}.items():
            (self.repo / path).write_text(text)
        self.commit(name)
        identity = run.commit_identity(self.repo)
        run.git(self.repo, "checkout", "main")
        directory = config.RUNS / name
        directory.mkdir()
        (directory / "task.md").write_text(
            f"# {name}\n\n## Done when\n```bash\nfalse\n{once}  # once\n{SUITE}\n```\n")
        record.save_state(directory, {
            "run_id": name, "state": "waiting", "pid": 1234, "rounds": 3,
            "process_identity": {"boot": "fixture", "ticks": 1}, "scope": "none",
            "repo": str(self.repo), "worktree": str(self.repo), "branch": branch,
            "base": "origin/main", "target": "main", "base_sha": self.base,
            "merge_method": method, "review": {"verdict": "PASS", "done_when": True,
                "passed_head_sha": identity["head_sha"], **identity},
            "waiting_on": {"line": self.turn.name, "joined": joined}})
        return directory

    def check(self, cmds, cwd, log_path, *args, **kw):
        self.checks.append((list(cmds), Path(cwd), kw))
        self.assertNotEqual(Path(cwd), self.repo)
        self.assertTrue(kw["heavy"])
        self.assertIsNone(kw.get("run_dir"))
        return self.gate_run(cmds, cwd, log_path, *args, **kw)

    def wait(self, directory):
        return record.read_state(directory)["waiting_on"]

    def moving(self, read, count=1):
        # The command starts without waiting for the display writer.
        deadline = time.monotonic() + 10
        expected = [(2, "moving")] * count
        while (tasks := read()) != expected and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(tasks, expected)
        return tasks

    def assert_cleaned(self):
        self.assertEqual(list(config.WT.glob("land-*")), [])
        self.assertEqual(run.git(self.repo, "worktree", "list", "--porcelain").count("worktree "), 1)

    def assert_only_target_green(self):
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        self.assertEqual(set(land._trees(self.turn)[1]), {tree})


class Lander(LanderFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # One whole check at a time, the deepest stack's first: two at once start in either order.
        self.stack.enter_context(patch.object(gate, "whole_checks_that_fit", return_value=1))

    def test_a_recorded_tree_is_forgotten_after_a_day(self):
        now = 1_000_000
        with patch.object(land.time, "time", return_value=now):
            land.note(self.turn, ["a", "b"], "leader")
        with patch.object(land.time, "time", return_value=now + land.KEEP - 1):
            for tree in ("a", "b"):
                self.assertEqual(land.passed(self.turn, tree)["tested"], tree)
        with patch.object(land.time, "time", return_value=now + land.KEEP + 1):
            for tree in ("a", "b"):
                self.assertIsNone(land.passed(self.turn, tree))

    def assert_a_shared_tree_runs_each_tasks_own_checks(self):
        head = self.member("head", once="true")
        tail = self.member("tail", joined=2, once="test -f acceptance.txt")
        self.advance()
        land.check_line(self.turn)
        land.check_line(self.turn)
        tree = self.wait(head)["land"]
        self.assertEqual(Path(self.wait(tail)["fix"]["log"]).name, f"lander-{tree}.log")
        self.assertIn("test -f acceptance.txt", [cmd for cmds, _, _ in self.checks for cmd in cmds])
        self.assert_cleaned()

    def test_a_tree_checked_in_the_same_pass_still_runs_another_tasks_checks(self):
        with patch.object(gate, "whole_checks_that_fit", return_value=2):
            self.assert_a_shared_tree_runs_each_tasks_own_checks()

    def test_a_tree_green_from_an_earlier_pass_still_runs_another_tasks_checks(self):
        self.assert_a_shared_tree_runs_each_tasks_own_checks()

    def test_join_order_one_check_and_only_the_parked_verdict_changes(self):
        later = self.member("a-later", 20)
        first = self.member("z-first", 10.5)
        originals = {d: record.read_state(d) for d in (first, later)}
        self.advance()
        run.git(self.repo, "config", "rebase.updateRefs", "true")
        land.check_line(self.turn)
        self.assertEqual([cmds for cmds, _, _ in self.checks], [[ONCE, SUITE]])
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [first.name])
        tree = self.wait(first)["land"]
        self.assertEqual(self.wait(later)["land"], tree)
        for directory, original in originals.items():
            current = record.read_state(directory)
            current["waiting_on"].pop("land")
            self.assertEqual(current["waiting_on"].pop("after"),
                             {} if directory == first else {first.name: tree})
            self.assertTrue(record.finite_number(current.pop("verdict_at")))
            self.assertEqual(current, original)
            self.assertEqual(run.git(self.repo, "rev-parse", original["branch"]),
                             original["review"]["head_sha"])
        self.assertEqual(land.passed(self.turn, tree)["tested"], tree)
        self.assertEqual(land.passed(self.turn, tree)["leader"], first.name)
        self.assert_cleaned()

    def test_running_live_and_other_line_records_are_never_written(self):
        directory = self.member()
        self.advance()
        for state, wait, active in (("running", {"line": self.turn.name, "joined": 1}, False),
                                     ("waiting", {"line": ".merge-other.lock", "joined": 1}, False),
                                     ("waiting", {"line": self.turn.name}, False),
                                     ("waiting", "not a line", False),
                                     ("waiting", {"line": self.turn.name, "joined": 1}, True)):
            with self.subTest(state=state, wait=wait, active=active):
                with record.record(directory) as current:
                    current.update(state=state, waiting_on=wait)
                before = (directory / "run.json").read_bytes()
                with patch.object(record, "process_active", return_value=active):
                    land.check_line(self.turn)
                self.assertEqual((directory / "run.json").read_bytes(), before)
        self.assertEqual(self.checks, [])
        self.wake.assert_not_called()

    def test_the_first_failing_once_command_and_log_wake_a_fix(self):
        failing = "printf 'FAIL once check\\n'; exit 1"
        directory = self.member(once=failing, **{"broken.txt": "broken\n"})
        self.advance()
        land.check_line(self.turn)
        fix = self.wait(directory)["fix"]
        self.assertIn(failing, fix["line"])
        self.assertIn("FAIL once check", fix["line"])
        self.assertIn(SUITE, Path(fix["log"]).read_text())
        self.assertIn("Tree: ", Path(fix["log"]).read_text())
        # a check of the member's own is the member's: the target is not asked
        self.assertFalse((directory / "target-probe.log").exists())
        self.assertEqual(land._trees(self.turn)[1], {})
        self.wake.assert_called_once()
        self.assert_cleaned()

    def test_a_memory_kill_in_once_leaves_the_suites_failure_to_the_fixer(self):
        directory = self.member()
        self.advance()
        kills = []

        def boxed(argv, limit, *, cwd, output, **_kw):
            if argv[-1] == ONCE:
                kills.append(True)
                return -9, "", False
            if (Path(cwd) / "work.txt").exists():
                output.write(b"FAIL price\n")
                return 1, "", False
            return 0, "", False

        with patch.object(gate._SuiteMeasure, "oom", side_effect=lambda *args: len(kills)), \
                patch.object(worker, "boxed", side_effect=boxed):
            land.check_line(self.turn)
        self.assertEqual(len(kills), 2)
        fix = self.wait(directory)["fix"]
        self.assertEqual(fix["command"], SUITE)
        self.assertEqual(fix["line"], f"`{SUITE}` — FAIL price")
        self.assertEqual([cmds for cmds, *_ in self.checks], [[ONCE, SUITE], [SUITE]])

    def test_a_narrow_checkout_refreshes_the_target_and_reads_its_own_tree(self):
        run.git(self.repo, "push", "origin", "main:refs/heads/dev")
        mapping = "+refs/heads/dev:refs/remotes/origin/dev"
        run.git(self.repo, "config", "remote.origin.fetch", mapping)
        self.advance()
        tip = run.git(self.repo, "rev-parse", "HEAD")
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        run.git(self.repo, "replace", tip, self.base)
        state = {"repo": str(self.repo), "target": "main"}
        tracking = "refs/remotes/origin/main"
        for merged in (False, True):
            run.git(self.repo, "update-ref", tracking, self.base)
            self.assertEqual(land._fetch_target(state, merged=merged)[2:], (tip, tree))
            self.assertEqual(run.git(self.repo, "show-ref", "--verify", "--hash", tracking), tip)
            self.assertEqual(run.git(self.repo, "config", "remote.origin.fetch"), mapping)

    def test_a_renamed_target_prunes_the_old_ref_without_updating_a_local_branch(self):
        run.git(self.repo, "branch", "dev")
        run.git(self.repo, "push", "origin", "main:refs/heads/release")
        run.git(self.remote, "update-ref", "-d", "refs/heads/release")
        self.advance()
        run.git(self.repo, "push", str(self.remote), "main:refs/heads/dev", "main:refs/heads/release/api")
        run.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/dev:refs/heads/dev")
        state = {"repo": str(self.repo), "target": "release/api"}
        tip = run.git(self.repo, "rev-parse", "HEAD")
        for merged in (True, False):
            self.assertEqual(land._fetch_target(state, merged=merged)[2], tip)
            self.assertEqual(run.git(self.repo, "rev-parse", "refs/heads/dev"), self.base)
            self.assertEqual(run.git(self.repo, "rev-parse", "refs/remotes/origin/release/api"), tip)

    def test_a_successful_fetch_must_leave_the_advertised_commit_on_a_direct_ref(self):
        state = {"repo": str(self.repo), "target": "main"}
        self.advance()
        with patch.object(run, "fetch", return_value=(0, "")), self.assertRaises(config.Error):
            land._fetch_target(state)
        run.git(self.repo, "symbolic-ref", "refs/remotes/origin/main", "refs/heads/main")
        with self.assertRaises(config.Error):
            land._fetch_target(state)

    def test_checks_get_project_settings_but_no_checkout_from_the_project_or_caller(self):
        directory = self.member(once='test "$ACME_LANDING" = from-env')
        other = self.root / "other"
        run.git(self.root, "clone", "-b", record.read_state(directory)["branch"], str(self.repo), str(other))
        run.git(other, "config", "acme.ready", "true")
        run.git(self.repo, "config", "acme.ready", "false")
        draft = other / "build/draft"
        draft.parent.mkdir()
        draft.write_text("owner draft")
        suite = ('git clean -fd -- build/ && git cat-file -e HEAD:work.txt && '
                 'git cat-file -e HEAD:tip.txt && git diff --quiet HEAD && '
                 'test "$PYTEST_ADDOPTS" = --strict-markers && '
                 'test "$(git config --bool acme.ready)" = false')
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        (config.ENV / "acme.env").write_text(
            f"ACME_LANDING=from-env\nGIT_WORK_TREE={other}\nGIT_INDEX_FILE={other}/.git/index\n"
            f"GIT_CONFIG={other}/.git/config\nPYTEST_ADDOPTS=--strict-markers\n")
        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_COMMON_DIR=str(other / ".git"),
                        GIT_CONFIG=str(other / ".git/config"), PYTEST_ADDOPTS="-k smoke"):
            keys = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG", "PYTEST_ADDOPTS")
            before = [os.environ.get(key) for key in keys]
            land.check_line(self.turn)
            self.assertEqual([os.environ.get(key) for key in keys], before)
        self.assertEqual(draft.read_text(), "owner draft")
        self.assertIn(suite, self.checks[0][0])
        self.assertNotIn("fix", self.wait(directory))
        self.assertIn("land", self.wait(directory))
        self.assert_cleaned()

    def test_landing_check_ignores_git_config_from_caller_or_project_env(self):
        other = self.root / "sibling"
        run.git(self.root, "clone", "-q", str(self.repo), str(other))
        run.git(other, "config", "acme.ready", "true")
        run.git(self.repo, "config", "acme.ready", "false")
        suite = 'test "$(git config --bool acme.ready)" = true'
        self.advance()
        for case, env_file, inherited in (
                ("caller", "", {"GIT_CONFIG": str(other / ".git/config")}),
                ("project", f"GIT_CONFIG={other}/.git/config\n", {}),
        ):
            with self.subTest(case=case):
                directory = self.member(f"fix-{case}", **{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
                (config.ENV / "acme.env").write_text(env_file)
                with patch.dict(os.environ, inherited):
                    before = os.environ.get("GIT_CONFIG")
                    land.check_line(self.turn)
                    self.assertEqual(os.environ.get("GIT_CONFIG"), before)
                self.assertIn("fix", self.wait(directory))
                self.assertNotIn("land", self.wait(directory))
                shutil.rmtree(directory)
                for path in config.RUNS.glob(f"{self.turn.stem}.*"):
                    path.unlink(missing_ok=True)
        self.assert_cleaned()

    def test_narrow_check_restores_only_its_scratch_at_its_own_commit(self):
        directory = self.member()
        state = record.read_state(directory)
        head = state["review"]["head_sha"]
        run.git(self.repo, "config", "extensions.worktreeConfig", "true")
        scratch, _ = land._scratch(self.repo, head, self.stack)
        run.git(scratch, "checkout", state["branch"])
        for checkout in (self.repo, scratch):
            (checkout / "base.txt").write_text("staged")
            run.git(checkout, "add", "base.txt")
            (checkout / "base.txt").write_text("unstaged")
            (checkout / "draft").write_text("draft")
            run.git(checkout, "clone", "-q", str(self.remote), "fixture")
        run.git(scratch, "config", "--worktree", "core.worktree", str(self.repo))
        with patch.dict(os.environ, GIT_DIR=str(self.repo / ".git"), GIT_WORK_TREE=str(self.repo),
                        GIT_INDEX_FILE=str(self.repo / ".git/index")):
            land._check_tests(directory, state, scratch, state["review"]["tree_sha"],
                              ': "$AK_SHARD"', "1/2", ["missing"], lambda _: None)
        self.assertEqual(run.git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")
        self.assertEqual(run.git(self.repo, "show", ":base.txt"), "staged")
        self.assertEqual((self.repo / "base.txt").read_text(), "unstaged")
        self.assertEqual((self.repo / "draft").read_text(), "draft")
        self.assertTrue((self.repo / "fixture/.git").is_dir())
        run.git(scratch, "config", "--worktree", "--unset", "core.worktree")
        self.assertEqual(run.git(scratch, "rev-parse", "HEAD"), head)
        self.assertEqual(run.git_out(scratch, "symbolic-ref", "-q", "HEAD")[0], 1)
        self.assertEqual(run.git(scratch, "status", "--porcelain"), "")

    def test_a_failing_declared_suite_wakes_a_fix(self):
        directory = self.member(**{"broken.txt": "broken\n"})
        self.advance()
        land.check_line(self.turn)
        self.assertIn(SUITE, self.wait(directory)["fix"]["line"])
        self.assert_only_target_green()
        self.wake.assert_called_once()

    def test_recorded_verdicts_resume_the_member_with_its_own_process(self):
        green = self.member("acme-land")
        red = self.member("acme-fix", joined=2, **{"broken.txt": "broken\n"})
        self.advance()
        owner = {"pid": 5678, "process_identity": {"boot": "fixture", "ticks": 2}}
        land.check_line(self.turn)
        # red only on top of the green, it waits for the green to leave the line
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [green.name])
        self.assertEqual(self.wait(red)["after"], {green.name: self.wait(green)["land"]})
        for directory, verdict in ((green, "land"), (red, "fix")):
            with self.subTest(verdict=verdict):
                parked = record.read_state(directory)
                self.assertIn(verdict, parked["waiting_on"])
                with (patch.object(config, "load", return_value={}),
                      patch.object(record, "process_owner", return_value=owner),
                      patch.object(run, "place_here", return_value=None),
                      patch.object(run, "drive", return_value=0) as drive):
                    self.assertEqual(run.resume_run([directory.name]), 0)
                current = record.read_state(directory)
                self.assertEqual(current["waiting_on"], parked["waiting_on"])
                self.assertEqual(current["state"], "queued")
                self.assertEqual(current["resume_from"], "waiting")
                self.assertEqual(current["pid"], owner["pid"])
                self.assertEqual(current["process_identity"], owner["process_identity"])
                self.assertEqual(current["review"], parked["review"])
                drive.assert_called_once()
                self.assertEqual(drive.call_args.kwargs["prior"], current)

    def test_a_red_behind_a_run_that_leaves_the_line_unlanded_wakes_its_fixer(self):
        green = self.member("acme-land")
        red = self.member("acme-fix", joined=2, **{"broken.txt": "broken\n"})
        self.advance()
        land.check_line(self.turn)
        land.check_line(self.turn)
        self.assertNotIn(red.name, [call.args[0] for call in self.wake.call_args_list])
        with record.record(green) as current:
            current["state"] = "stopped"
        self.wake.reset_mock()
        wait, checks = self.wait(red), len(self.checks)
        land.check_line(self.turn)
        self.assertEqual(self.wait(red), wait)
        self.assertEqual(len(self.checks), checks)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [red.name])

    def test_a_stacked_deliverys_red_required_checks_outlive_the_run_ahead_landing(self):
        head = self.member("acme-api", once="true", **{"api.txt": "new api\n"})
        tail = self.member("acme-client", joined=2, once="true", **{"client.txt": "client\n"})
        self.advance()
        land.check_line(self.turn)
        with record.record(head) as current:
            current.update(state="pass", merged=True)
        lp = SimpleNamespace(state=record.read_state(tail), run_dir=tail)
        lp.write = lambda: record.save_state(tail, lp.state)
        with patch.object(deliver, "checks", return_value=(False, "required checks failed: unit")):
            self.assertFalse(deliver.wait_checks(lp, "https://github.com/acme/widgets/pull/2"))
        parked = self.wait(tail)
        land.check_line(self.turn)
        self.assertEqual(self.wait(tail), parked)

    def test_a_member_whose_rules_fail_once_a_red_ahead_is_removed_is_told(self):
        head = self.member("red-head", **{"broken.txt": "broken\n"})
        tail = self.member("bad-rules", joined=2,
                           **{"AGENTS.md": f"---\ntests: {SUITE}\nunread-key: true\n---\n"})
        self.advance()
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(head))
        self.assertIn("unread-key", self.wait(tail)["fix"]["line"])

    def isolate(self, number, during):
        """A pass over a green head, a red member and a tail, `during` run once check `number` has:
        the whole stack's, the head's, the red's.  The three, and which of them and of the
        target's `fresh.txt` each check held."""
        members = [self.member("head", **{"head.txt": "head\n"}),
                   self.member("red", joined=2, **{"broken.txt": "broken\n"}),
                   self.member("tail", joined=3, **{"tail.txt": "tail\n"})]
        self.advance()
        held = []

        def check(cmds, cwd, *args, **kw):
            held.append({name for name in ("head", "broken", "tail", "fresh")
                         if (Path(cwd) / f"{name}.txt").exists()})
            answer = self.check(cmds, cwd, *args, **kw)
            if len(held) == number:
                during(*members)
            return answer

        self.stack.enter_context(patch.object(gate, "run_done_when", side_effect=check))
        self.fetch = self.stack.enter_context(patch.object(run, "fetch", side_effect=run.fetch))
        return members, held

    def test_an_isolated_reds_tail_waits_for_a_pass_on_the_target_that_moved(self):
        (head, red, tail), held = self.isolate(
            1, lambda *_: self.advance(**{"fresh.txt": "fresh\n"}))
        land.check_line(self.turn)
        self.assertEqual(held, [{"head", "broken", "tail"}, {"head"}, {"head", "broken"}])
        self.assertEqual(self.wait(red)["after"], {head.name: self.wait(head)["land"]})
        self.assertIn("fix", self.wait(red))
        self.assertEqual(set(self.wait(tail)), {"line", "joined"})
        # the head's own delivery finds the target moved and rejoins the line
        with record.record(head) as current:
            current["waiting_on"] = {"line": self.turn.name, "joined": 1}
        land.check_line(self.turn)
        self.assertEqual(held[3:], [{"head", "tail", "fresh"}])
        for directory in (head, tail):
            self.assertIn("land", self.wait(directory))
        self.assertIn("fix", self.wait(red))
        self.assert_cleaned()

    def assert_the_pass_checks_the_tail(self, number=0, during=None):
        (_, red, tail), held = self.isolate(number, during)
        land.check_line(self.turn)
        self.assertEqual(held[3:], [{"head", "tail"}])
        self.assertIn("fix", self.wait(red))
        self.assertIn("land", self.wait(tail))
        self.assertEqual(self.fetch.call_count, 2)      # as the pass starts, and at the rebuild
        self.assert_cleaned()

    def test_an_isolated_reds_tail_is_checked_in_the_pass_on_an_unchanged_target(self):
        self.assert_the_pass_checks_the_tail()

    def test_an_isolated_reds_tail_is_checked_in_the_pass_once_the_head_under_it_merged(self):
        def merge(head, *_):
            self.advance(**{"work.txt": "work\n", "head.txt": "head\n"})
            with record.record(head) as current:
                current.update(state="pass", merged=True)
                current["review"]["tree_sha"] = current["waiting_on"]["land"]

        self.assert_the_pass_checks_the_tail(3, merge)

    def test_a_failed_target_read_after_an_isolated_red_checks_nothing_more(self):
        away = self.root / "away.git"
        (_, red, tail), held = self.isolate(3, lambda *_: self.remote.rename(away))
        with self.assertRaisesRegex(config.Error, "cannot read a commit for origin/main"):
            land.check_line(self.turn)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(len(held), 3)
        self.assertIn("fix", self.wait(red))
        self.assertEqual(set(self.wait(tail)), {"line", "joined"})
        self.assert_cleaned()
        away.rename(self.remote)
        land.check_line(self.turn)
        self.assertEqual(held[3:], [{"head", "tail"}])
        self.assertIn("land", self.wait(tail))

    def test_conflict_wakes_a_fix_without_a_gate_or_a_fixer(self):
        directory = self.member(**{"base.txt": "branch\n"})
        original = record.read_state(directory)
        self.advance(**{"base.txt": "target\n"})
        land.check_line(self.turn)
        fix = self.wait(directory)["fix"]
        self.assertIn("rebase of origin/main failed", fix["line"])
        self.assertIn("CONFLICT", Path(fix["log"]).read_text())
        self.assertEqual(self.checks, [])
        self.assertEqual(run.git(self.repo, "rev-parse", original["branch"]),
                         original["review"]["head_sha"])
        self.assertEqual(land._trees(self.turn)[1], {})
        self.wake.assert_called_once()
        self.assert_cleaned()

    def test_a_repaired_member_keeps_its_place(self):
        # At the back it would wait a lap while landings change the file it was fixed in.
        head = self.member("head")
        tail = self.member("tail", joined=2)
        log = head / "lander.log"
        log.write_text("CONFLICT (content): Merge conflict in ARCHITECTURE.md\n")
        with record.record(head) as state:
            state["state"] = "running"
            state["waiting_on"]["fix"] = {"line": "rebase of origin/main failed", "log": str(log)}
        state = record.read_state(head)
        lp = SimpleNamespace(state=state, wt=self.repo, run_dir=head, log=lambda _: None,
                             write=lambda: record.save_state(head, state))
        with patch.object(roundloop, "integrate", return_value=True), patch.object(roundloop, "fix_final_check", return_value=True):
            self.assertFalse(deliver.land_from_line(lp, "origin/main", lambda: True))
        self.assertEqual(self.wait(head), {"line": self.turn.name, "joined": 1})
        self.assertEqual([d.name for d, _ in land.line(self.turn)], ["head", "tail"])

    def test_the_same_integration_tree_skips_the_suite_on_the_members_landing(self):
        for method in ("squash", "rebase", "merge"):
            with self.subTest(method=method):
                directory = self.member(method, method=method, **{"broken.txt": "broken\n"})
                state = record.read_state(directory)
                run.git(self.repo, "checkout", state["branch"])
                run.git(self.repo, "rm", "broken.txt")
                self.commit("landing fix")
                # A landing re-review keeps the earlier probe head after reviewing the fix.
                with record.record(directory) as current:
                    current["review"].update(run.commit_identity(self.repo))
                self.advance(**{f"{method}.txt": method})
                land.check_line(self.turn)
                state = record.read_state(directory)
                tree = state["waiting_on"]["land"]
                run.git(self.repo, "checkout", state["branch"])
                lp = SimpleNamespace(state=state, wt=self.repo, run_dir=directory,
                                     base_sha=state["base_sha"], target=state["target"],
                                     log=lambda _: None,
                                     write=lambda: record.save_state(directory, state))
                checks = len(self.checks)
                # Git finished the integration before the run could save its new reviewed head.
                with patch.object(deliver, "_finish_rewrite", side_effect=KeyboardInterrupt), \
                        self.assertRaises(KeyboardInterrupt):
                    deliver.land_from_line(lp, "origin/main", self.fail)
                self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^{tree}"), tree)
                state = lp.state = record.read_state(directory)
                self.assertNotEqual(run.git(self.repo, "rev-parse", "HEAD"), state["review"]["head_sha"])
                self.assertTrue(deliver.land_from_line(lp, "origin/main", lambda: True))
                self.assertEqual(state["final_check"]["tree_sha"], tree)
                self.assertEqual(state["final_check"]["suite"], SUITE)
                self.assertEqual(len(self.checks), checks)
                with record.record(directory) as current:
                    current["state"] = "running"

    def test_a_crash_after_green_reuses_the_tree_before_writing_the_verdict(self):
        directory = self.member()
        self.advance()
        with patch.object(record, "record", side_effect=RuntimeError("crash after green")):
            with self.assertRaisesRegex(RuntimeError, "crash after green"):
                land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(len(land._trees(self.turn)[1]), 1)
        self.assertNotIn("land", self.wait(directory))
        self.wake.assert_not_called()
        self.assert_cleaned()
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertIn("land", self.wait(directory))
        self.wake.assert_called_once()

    def test_a_crash_after_the_verdict_retries_the_wake_without_checking(self):
        directory = self.member()
        self.advance()
        self.wake.side_effect = [RuntimeError("crash before wake"), os.getpid()]
        with self.assertRaisesRegex(RuntimeError, "crash before wake"):
            land.check_line(self.turn)
        verdict = self.wait(directory)
        land.check_line(self.turn)
        self.assertEqual(self.wait(directory), verdict)
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(self.wake.call_count, 2)

    def test_a_refused_wake_preserves_red_and_retries_without_a_check(self):
        directory = self.member(once="false")
        self.advance()
        self.wake.side_effect = [False, 999]
        land.check_line(self.turn)
        verdict = self.wait(directory)
        self.assertIn("fix", verdict)
        land.check_line(self.turn)
        self.assertEqual(self.wait(directory), verdict)
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(self.wake.call_count, 2)

    def test_a_member_changed_during_the_check_is_never_written_or_woken(self):
        for ending in ("running", "stopped", "waiting"):
            with self.subTest(ending=ending):
                directory = self.member(ending)
                self.advance(**{f"{ending}.txt": ending})
                changed = []

                def race(cmds, cwd, log_path, *args, **kw):
                    answer = self.check(cmds, cwd, log_path, *args, **kw)
                    with record.record(directory) as current:
                        current.update(state=ending, waiting_on={"ref": "origin/main"},
                                       pid=5678, error="a concurrent change")
                    changed.append((directory / "run.json").read_bytes())
                    return answer

                with patch.object(gate, "run_done_when", side_effect=race):
                    land.check_line(self.turn)
                self.assertEqual((directory / "run.json").read_bytes(), changed[0])
                self.wake.assert_not_called()
                self.assert_cleaned()

    def test_one_pass_per_line(self):
        self.member()
        self.advance()
        with self.turn.with_suffix(".lander.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            land.check_line(self.turn)
        self.assertEqual(self.checks, [])
        self.wake.assert_not_called()
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.wake.assert_called_once()

    def test_a_delivery_does_not_block_a_pass(self):
        directory = self.member()
        self.advance()
        lp = SimpleNamespace(wt=self.repo, state={}, write=lambda: None)
        with deliver.merge_lock(lp, "origin/main"):
            land.check_line(self.turn)
            self.assertIn("land", self.wait(directory))
            with self.turn.open("a") as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(len(self.checks), 1)
        self.wake.assert_called_once()

    def until_display(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)

    def assert_display(self, saved, reason, since, age, word="waiting"):
        tasks = menu.own_tasks(saved, now=1120)
        self.assertEqual(tasks, [(2, word)] * len(saved))
        self.assertEqual([(t.reason, t.since) for t in tasks], [(reason, since)] * len(saved))
        note = f"{reason} {age}"
        many = (len(saved), 0, 0) if word == "waiting" else (0, 0, len(saved))
        self.assertEqual(statusbar.counts(tasks), ((0, 0, 0), (0, 0, 0), many))
        for _, state in saved:
            self.assertEqual(status.parked_line(state, now=1120), note)

    def test_an_available_turn_never_reports_a_capacity_wait(self):
        directory = self.member()
        self.advance()
        state = record.read_state(directory)
        (config.HOME / config.CONFIG_NAME).write_text("max_gates = 1\n")

        def check(*args, **kw):
            self.assertEqual(len(gate._heavy_held()), 1)
            self.assertEqual(menu.own_tasks([(directory, state)])[0].reason, "waiting to land")
            self.assertIn("1st in line to land", status.parked_line(state))
            return self.check(*args, **kw)

        with (patch.dict(os.environ, {"AK_MAX_RUNS": ""}),
              patch.object(gate, "run_done_when", side_effect=check) as ran,
              patch.object(land.check_activity, "waiting", wraps=land.check_activity.waiting) as waiting):
            land.check_line(self.turn)
        ran.assert_called_once()
        waiting.assert_not_called()
        self.assertIn("land", self.wait(directory))

    def test_setup_wait_ends_before_the_gate_even_if_a_display_fails(self):
        first, later = self.member("first"), self.member("later", 2, more="yes")
        saved = [(d, record.read_state(d)) for d in (first, later)]
        self.advance()
        scope = activity.scope

        def display(directory, *args, **kw):
            if directory == first:
                raise OSError
            return scope(directory, *args, **kw)

        def poll(_seconds):
            self.assertEqual(menu.own_tasks(saved[:1])[0].reason, "waiting to land")
            self.assert_display(saved[1:], "waiting for machine setup", 800, "5m")

        with (patch.object(gate.machine_setup, "pending", side_effect=[True, True, False]),
              patch.object(activity, "time") as clock, patch.object(activity, "scope", display),
              patch.object(land, "time", wraps=time) as land_clock):
            clock.time.return_value = 800
            land_clock.sleep.side_effect = poll
            land.check_line(self.turn)
            land_clock.sleep.assert_called_once()
        for directory, _ in saved:
            self.assertIn("land", self.wait(directory))
            self.assertEqual(activity.current(directory), [])
        with land.check_activity.prepare(saved), patch.object(activity, "scope", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested), land.check_activity.waiting():
                self.fail("continued after stop")

    def test_a_heavy_turn_wait_never_marks_a_member_even_if_it_resumes(self):
        directory = self.member()
        self.advance()
        (config.HOME / config.CONFIG_NAME).write_text("max_gates = 1\n")
        changed = []
        with gate.gate_lock(None, 0).open("a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)

            def poll(_seconds, **_kw):
                with record.record(directory) as current:
                    current.update(state="running", pid=5678)
                changed.append((directory / "run.json").read_bytes())
                fcntl.flock(holder, fcntl.LOCK_UN)

            def check(cmds, cwd, log_path, *args, **kw):
                self.assertEqual(len(gate._heavy_held()), 1)
                return self.check(cmds, cwd, log_path, *args, **kw)

            with (patch.dict(os.environ, {"AK_MAX_RUNS": ""}),
                  patch.object(gate, "time", wraps=gate.time) as clock,
                  patch.object(gate, "run_done_when", side_effect=check),
                  patch.object(gate, "mark_gate_wait", side_effect=AssertionError("member write")),
                  patch.object(gate.history, "close_step", side_effect=AssertionError("member step"))):
                clock.sleep.side_effect = poll
                land.check_line(self.turn)
        self.assertEqual((directory / "run.json").read_bytes(), changed[0])
        self.assertEqual(len(gate._heavy_held()), 0)
        self.wake.assert_not_called()

    def test_a_busy_retry_ends_the_wait_for_room_beside_it(self):
        suite = ': "$AK_SHARD"'
        directory = self.member(once=suite)
        saved = [(directory, record.read_state(directory))]
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        proven(self.repo, self.turn.name, suite)
        wait, busy, placement = gate.wait, [True], []

        def boxed(*_args, env, only, failed, ran, **_kw):
            if not only and busy:
                failed.append(f"test_{env['AK_SHARD'][0]}.py")
                ran.extend(failed)
                return 1, "", False
            if busy:
                busy.pop()
                return gate.SUITE_BUSY, "", False
            ran.extend(only or [])
            return 0, "", False

        def completed(*args, **kw):
            if display.time.return_value == 800:
                self.until_display(lambda: menu.own_tasks(saved)[0].reason == gate.GATE_WAIT)
                self.assert_display(saved, gate.GATE_WAIT, 800, "5m")
                placement.extend(activity.current(directory))
                display.time.return_value = 900
            return wait(*args, **kw)

        def sleeping(_seconds):
            self.until_display(lambda: not any(w.identity.get("waiting") == 800
                                               for w in activity.current(directory)))
            current = activity.current(directory)
            for reports in (current, current + placement, placement + current):
                with patch.object(activity, "current", return_value=reports):
                    self.assert_display(saved, "tests busy, waiting to retry", 900, "3m")

        with (patch.object(worker, "boxed", boxed), patch.object(activity, "time") as display,
              patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(host, "cpu_room", return_value=0), patch.object(gate, "wait", completed),
              patch.object(gate, "time", wraps=time) as clock):
            display.time.return_value = 800
            clock.sleep.side_effect = sleeping
            land.check_line(self.turn)
            clock.sleep.assert_called_once()
        self.assertIn("land", self.wait(directory))

    def test_a_busy_suite_gives_back_and_retakes_the_checkers_heavy_turn(self):
        flag, go = self.root / "busy", self.root / "go"
        os.mkfifo(go)
        fd = os.open(go, os.O_RDWR)
        self.addCleanup(os.close, fd)
        cmd = (f"test -f '{flag}' || {{ touch '{flag}'; exit 75; }}; "
               f'test "$AK_HEAVY_TURN" = 1 && read -t 25 < "{go}"')
        members = [self.member("first", once=cmd), self.member("later", 2, more="yes")]
        saved = [(d, record.read_state(d)) for d in members]
        self.advance()
        (config.HOME / config.CONFIG_NAME).write_text("max_gates = 1\n")
        released, held, waiting = [], {}, [(2, "waiting")] * 2
        spawned, resume = threading.Event(), threading.Event()
        launch, popen, child = worker.limited, subprocess.Popen, None

        def tasks():
            return menu.own_tasks([(d, record.read_state(d)) for d in members], now=1120)

        def poll(_seconds, **_kw):
            released.append(len(gate._heavy_held()))
            if len(released) == 1:
                self.assert_display(saved, gate.GATE_WAIT, 500, "10m")
                display.time.return_value = 800
                fcntl.flock(holder, fcntl.LOCK_UN)
            elif len(released) == 2:
                self.assert_display(saved, "tests busy, waiting to retry", 800, "5m")
                display.time.return_value = 950
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                self.assert_display(saved, gate.GATE_WAIT, 950, "2m")
                display.time.return_value = 1000
                fcntl.flock(holder, fcntl.LOCK_UN)

        def retry(*args, **kw):
            if not flag.exists() or spawned.is_set():
                return launch(*args, **kw)

            def start(*args, **kw):
                nonlocal child
                self.assertEqual(tasks(), waiting)
                child = popen(*args, **kw)
                spawned.set()
                resume.wait(20)
                return child

            with patch.object(subprocess, "Popen", start):
                result = launch(*args, **kw)
            self.assertEqual(tasks(), waiting)
            if held:
                # The reader saw the launch and readiness before reap. The same
                # thread now has another live child with its own session.
                with (popen(["cat"], stdin=subprocess.PIPE, start_new_session=True),
                      patch.object(activity, "current", side_effect=held.get),
                      patch.object(land.check_activity, "_touch", return_value=1000)):
                    self.assertEqual(tasks(), waiting)
            return result

        with (gate.gate_lock(None, 0).open("a") as holder,
              patch.dict(os.environ, {"AK_MAX_RUNS": ""}),
              patch.object(gate, "time", wraps=gate.time) as clock,
              patch.object(activity, "time") as display,
              patch.object(activity, "_copy", wraps=activity._copy) as copies,
              patch.object(worker, "limited", retry),
              patch.object(gate, "mark_gate_wait", side_effect=AssertionError("member write")),
              patch.object(gate.history, "close_step", side_effect=AssertionError("member step")),
              ThreadPoolExecutor(1) as pool):
            fcntl.flock(holder, fcntl.LOCK_EX)
            clock.sleep.side_effect = poll
            display.time.return_value = 500
            job = pool.submit(land.check_line, self.turn)
            try:
                self.assertTrue(spawned.wait(15))
                reason = f"running tests on {gate.history.machine_name()}"
                if (host.PROC / "thread-self/children").exists():
                    self.moving(tasks, 2)
                    self.assert_display(saved, reason, 1000, "2m", "moving")
                    held.update((d, activity.current(d)) for d in members)
                    with patch.object(host, "PROC", self.root):
                        self.assertEqual(tasks(), waiting)
                display.time.return_value = 1100
                resume.set()
                for directory in members:
                    self.published(directory, child)
                with patch.object(host, "PROC", self.root):
                    self.moving(tasks, 2)
                    self.assert_display(saved, reason, 1000, "2m", "moving")
                for d, state in saved:
                    self.assertEqual(record.read_state(d), state)
                    for changes in (dict(pid=43), dict(process_identity={}), dict(finished_at=1),
                                    dict(interrupted_at=2), dict(review=dict(state["review"], head_sha="new")),
                                    dict(waiting_on=dict(state["waiting_on"], joined=99)),
                                    dict(waiting_on=dict(state["waiting_on"], line="other"))):
                        self.assertEqual(menu.own_tasks([(d, state | changes)]), waiting[:1])
                    self.assertEqual(menu.own_tasks([(d, dict(state, state="stopped"))]), [])
                with patch.object(record, "process_active", return_value=True):
                    self.assertEqual(tasks(), waiting)
                with patch.object(host, "proc_stat", return_value=host.ProcStat("S", 1, -1, 1)):
                    self.assertEqual(tasks(), waiting)  # same PID, another birth
            finally:
                resume.set()
                os.write(fd, b"go\n")
            job.result()
        self.assertEqual(released, [1, 0, 1])
        # Only the initial empty mapping per member. Exit needs no timed clear.
        self.assertEqual(sum(not any(call.args[2]) for call in copies.call_args_list), 2)
        self.assertEqual(tasks(), waiting)
        for directory in members:
            self.assertIn("land", self.wait(directory))
        self.assertEqual(len(gate._heavy_held()), 0)
        self.wake.assert_called_once()

    def test_a_fast_exit_needs_no_display_clear_before_the_next_check(self):
        directory = self.member(once="true")
        self.advance()
        popen, launch = subprocess.Popen, worker.limited

        def fast(*args, **kw):
            child = popen(*args, **kw)
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            return child

        def run(*args, **kw):
            with patch.object(subprocess, "Popen", fast):
                return launch(*args, **kw)

        with (patch.object(worker, "limited", side_effect=run) as commands,
              patch.object(activity, "_copy", wraps=activity._copy) as copies):
            land.check_line(self.turn)
        self.assertEqual(commands.call_count, 2)
        self.assertLessEqual(copies.call_count, 1 + commands.call_count)
        self.assertEqual(sum(not any(call.args[2]) for call in copies.call_args_list), 1)
        self.assertIn("land", self.wait(directory))

    def test_a_failed_display_update_never_writes_a_clear(self):
        directory = self.member()
        returned, failed, encoded = (threading.Event() for _ in range(3))

        def fail(*_args):
            if returned.wait(10):
                failed.set()
            raise OSError

        def too_large(*_args, **_kw):
            encoded.set()
            raise MemoryError

        with land.check_activity.prepare([(directory, record.read_state(directory))]):
            publish = land.check_activity.on_child.get()
            with patch.object(activity, "_copy", side_effect=fail) as writes, descriptors(0):
                publish(os.getpid(), "1/1")
                returned.set()
                self.assertTrue(failed.wait(10))
                with patch.object(activity, "_encode", too_large):
                    publish(os.getpid())
                    self.assertTrue(encoded.wait(10))
            writes.assert_called_once()
            self.assertTrue(any(writes.call_args.args[2]))

    def test_a_pinned_lander_still_shows_its_local_command_after_an_update(self):
        directory = self.member()
        state = record.read_state(directory)
        folder = directory / ".activity"
        folder.mkdir()
        with (folder / "old.progress.json").open("wb") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            info = dict(attempt=land.check_activity._attempt(state), child=os.getpid(),
                        birth=host.proc_stat(os.getpid()).start)
            data = json.dumps(["landing", 100, info]).encode().ljust(4064)
            file.write(hashlib.sha256(data).digest() + data)
            file.flush()
            active = menu.task_projection(state, now=200, run_dir=directory)
            self.assertEqual((active, active.since), ((2, "moving"), 100))
            with patch.object(host, "frozen_cgroup", return_value="/held"):
                paused = menu.task_projection(state, now=200, run_dir=directory)
                self.assertEqual((paused, paused.reason, paused.since), ((2, "waiting"), "tests suspended", None))

    def published(self, directory, *children, since=None):
        deadline = time.monotonic() + 10
        while True:
            reports = activity.current(directory)
            for work in reports:
                rows = work.identity.get("children", ())
                if ([row[0] for row in rows] == [child.pid for child in children]
                        and (since is None or work.identity.get("since") == [since] * len(rows))):
                    return rows
            self.assertLess(time.monotonic(), deadline, reports)
            time.sleep(.01)

    def test_overlapping_pieces_keep_the_age_of_their_own_work(self):
        directory = self.member()
        state = record.read_state(directory)

        def start(at, **kw):
            child = opened.enter_context(subprocess.Popen(["cat"], stdin=subprocess.PIPE))
            display.time.return_value = at
            publish(child.pid, at, **kw)
            return child

        def finish(child, piece):
            child.communicate()
            publish.finished(piece)

        def since(*children):
            self.published(directory, *children)
            return menu.task_projection(state, now=1000, run_dir=directory).since

        with (ExitStack() as opened, patch.object(activity, "time") as display,
              land.check_activity.prepare([(directory, state)]) as publish):
            a, b = start(100), start(200)
            rows = self.published(directory, a, b)
            self.assertEqual([row[3] for row in rows], [100, 200])
            finish(a, 100)
            self.assertEqual(since(b), 100)
            c, remote, retry = start(300), start(400, place="acme-helper"), start(500, retry=True)
            self.published(directory, b, c, remote, retry)
            finish(b, 200)
            self.assertEqual(since(c, remote, retry), 100)
            finish(c, 300)
            self.assertEqual(since(remote, retry), 400)
            finish(remote, 400)
            self.assertEqual(since(retry), 500)
            finish(retry, 500)
            fresh = start(600)
            self.assertEqual(since(fresh), 600)
            fresh.communicate()    # a gap even before cleanup reports the exit
            later = start(700)
            self.assertEqual(since(fresh, later), 700)
            unsplit = opened.enter_context(subprocess.Popen(["cat"], stdin=subprocess.PIPE))
            display.time.return_value = 800
            publish(unsplit.pid)
            self.assertEqual(since(unsplit), 800)

    def test_a_box_hands_over_its_ready_time_before_its_scratch_disappears(self):
        members = [self.member("first"), self.member("later", 2, more="yes")]
        saved = [(d, record.read_state(d)) for d in members]
        log = config.RUNS / "checker"
        log.mkdir()

        def launch(opened, piece, at):
            out = opened.enter_context(record.scratch(log))
            child = opened.enter_context(subprocess.Popen(["cat"], stdin=subprocess.PIPE))
            with box.command(["cat"], os.environ, out, cwd=self.repo):
                display.time.return_value = at
                publish(child.pid, piece)
            return child, Path(out, box.PROCESSES)

        def ready(report, at):
            display.time.return_value = at
            stamp = report.with_suffix(".ready")
            stamp.touch()
            os.utime(stamp, (at, at))
            stamp.replace(report)

        def starts():
            return [task.since for task in menu.own_tasks(saved, now=500)]

        def published(*children, since=None):
            for directory in members:
                self.published(directory, *children, since=since)

        for scenario in ("overlap", "second ready first", "paused", "exited", "finished"):
            with (self.subTest(scenario=scenario), patch.object(activity, "time") as display,
                  land.check_activity.prepare(saved) as publish, ExitStack() as second, ExitStack() as first):
                since = 130 if scenario == "overlap" else 240
                expected = [since] * len(saved)
                a, one = launch(first, "one", 100)
                if scenario != "second ready first":
                    ready(one, 130)
                b, two = launch(second, "two", 200)
                published(a, b)
                held = patch.object(host, "frozen_cgroup", side_effect=lambda pid: pid == a.pid)
                if scenario == "paused":
                    second.enter_context(held)
                if scenario in ("exited", "finished"):
                    first.close()
                if scenario == "finished":
                    publish.finished("one")
                    published(b)
                overlap = scenario in ("overlap", "second ready first")
                if not overlap:
                    self.assertEqual(menu.own_tasks(saved), [(2, "waiting")] * 2)
                ready(two, 240)
                if overlap:
                    if scenario == "second ready first":
                        ready(one, 260)
                    # Keep both running until the writer has witnessed the overlap.
                    published(a, b, since=since)
                    self.assertEqual(starts(), expected)
                    second.enter_context(held)
                self.assertEqual(starts(), expected)
                if scenario == "finished":
                    continue
                first.close()
                self.assertFalse(one.exists())
                self.assertEqual(starts(), expected)
                # A helper launch can update the report while the first box is being reaped.
                remote = second.enter_context(subprocess.Popen(["cat"], stdin=subprocess.PIPE))
                publish(remote.pid, "remote", "acme-helper")
                published(a, b, remote)
                self.assertEqual(starts(), expected)
                publish.finished("one")
                published(b, remote)
                self.assertEqual(starts(), expected)

    def test_a_silent_box_starts_for_every_member_at_the_supervisors_touch(self):
        members = [self.member("first"), self.member("later", 2, more="yes")]
        saved = [(d, record.read_state(d)) for d in members]
        checks = land.check_activity

        def tasks():
            return menu.own_tasks(saved, now=display.time.return_value)

        with (record.scratch(members[0]) as out, patch.object(activity, "time") as display,
              checks.prepare(saved) as publish, subprocess.Popen(["cat"], stdin=subprocess.PIPE) as child):
            display.time.return_value = 100
            with box.command(["true"], os.environ, out, cwd=self.repo) as (_, _, spawn):
                with descriptors(0):
                    publish(child.pid, "one")
                self.assertFalse(spawn["began"]())
            self.assertIsNone(box.current_report.get())
            deadline = time.monotonic() + 10
            while not all(map(activity.current, members)) and time.monotonic() < deadline:
                time.sleep(.01)
            for directory in members:
                work, = activity.current(directory)
                item, = work.identity["children"]
                self.assertEqual(len(item), 4)
            display.time.return_value += worker.BOX_START + 1
            with patch.object(checks, "_ready", wraps=checks._ready) as read:
                self.assertEqual(tasks(), [(2, "waiting")] * 2)
                read.assert_called_once()
                # No new callback, output or watchdog poll, however late the box.
                report = Path(out, box.PROCESSES)
                report.touch()
                began = display.time.return_value
                os.utime(report, (began, began))
                display.time.return_value += 7200
                active = tasks()
                self.assertEqual(active, [(2, "moving")] * 2)
                self.assertEqual([task.since for task in active], [began] * 2)
                self.assertEqual(read.call_count, 2)
            earlier = activity.current(members[0])
            with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as helper:
                publish(helper.pid, "two", "acme-helper")
                self.published(members[0], child, helper)
                report.write_text('{"returncode": 0, "processes": []}')
                self.assertIsNone(child.poll())
                # The helper started after the reader took its snapshot but before the result.
                with patch.object(activity, "current", side_effect=[earlier, activity.current(members[0])]):
                    self.assertEqual(menu.own_tasks(saved[:1])[0].reason, "running tests on acme-helper")
            self.assertEqual(tasks(), [(2, "waiting")] * 2)
            report.write_bytes(b"")
            self.assertEqual(tasks(), [(2, "moving")] * 2)
            child.stdin.close()
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            self.assertEqual(tasks(), [(2, "waiting")] * 2)

    def test_box_evidence_cannot_redirect_the_reader(self):
        checks = land.check_activity
        directory = self.member()
        folder = directory / "tmp12345678"
        outside = self.root / folder.name
        outside.mkdir()
        other = outside / box.PROCESSES
        other.touch()
        scratch = f"{directory.name}/{folder.name}"
        folder.symlink_to(outside)
        self.assertIsNone(checks._ready(scratch))
        folder.unlink()
        folder.mkdir()
        report = folder / box.PROCESSES
        report.symlink_to(other)
        self.assertIsNone(checks._ready(scratch))
        report.unlink()
        os.mkfifo(report)
        self.assertIsNone(checks._ready(scratch))
        self.assertIsNone(checks._ready(f"../{folder.name}"))
        self.assertIsNone(checks._ready(str(outside)))

    def test_admitted_checks_share_one_helper_name_per_pass(self):
        checks = land.check_activity
        directory = self.member()
        state = record.read_state(directory)
        remote = "acme@runner.example.test"
        children = [(11, 10, remote, 120)]
        work = activity.Work("landing", 130, dict(attempt=checks._attempt(state), children=children))
        merged = dict(state, state="pass", merged=True)
        entry = self.turn.name, dict(commit=self.base, at=100)
        behind = activity.Work("behind", 130, dict(attempt=checks._delivery(merged, *entry),
                                                   children=children, retries=[11]))

        def draw():
            return menu.task_projection(state, now=200, run_dir=directory)

        cfg = config.HOME / config.CONFIG_NAME
        cfg.write_text(f'[machines."{remote}"]\n[machine_names]\nacme-mini = "Studio"\n')
        readings = config.STATE / "machines.json"
        os.mkfifo(readings)
        with (patch.object(host, "proc_stat", return_value=None) as proc,
              patch.object(activity, "current", return_value=[work, behind]),
              patch.object(checks.behind, "pending", return_value={directory.name: [entry]}),
              patch.object(checks.machines, "label", wraps=checks.machines.label) as label):
            self.assertEqual(draw(), (2, "waiting"))
            label.assert_not_called()
            proc.return_value = host.ProcStat("S", 1, 10, 1)
            with checks.look.one_look():
                self.assertEqual(draw().reason, "running tests on runner")
                self.assertEqual(status._activity(directory, merged, now=200),
                                 ("working", "retrying tests on runner 1m"))
                label.assert_called_once_with(remote)
            readings.unlink()
            readings.write_text(json.dumps({remote: {"said": {"name": "acme-mini"}}}))
            self.assertEqual(status.parked_line(state, now=200), "running tests on Studio 1m")
            label.reset_mock()
            label.side_effect = OSError
            with checks.look.one_look():
                self.assertEqual((draw(), draw().reason, draw().since),
                                 ((2, "moving"), f"running tests on {remote}", 120))
                label.assert_called_once_with(remote)
            for stop in (record.StopRequested, checks.gitcall.Stopped):
                label.side_effect = stop
                self.assertRaises(stop, draw)

    def test_only_different_active_machines_need_distinct_labels(self):
        east, west = "ak@runner.east.test", "ak@runner.west.test"
        runs = [(d, record.read_state(d)) for d in map(self.member, ("parser", "cli", "api"))]
        cfg = config.HOME / config.CONFIG_NAME
        readings = config.STATE / "machines.json"

        def check(places, expected):
            live = {}
            for pid, ((directory, state), place) in enumerate(zip(runs, places), 11):
                live[directory] = [activity.Work("landing", 130, dict(
                    attempt=land.check_activity._attempt(state), children=[(pid, 10, place, 120)]))]
            for order in (runs[:len(places)], runs[:len(places)][::-1]):
                with patch.object(activity, "current", side_effect=live.get), land.check_activity.look.one_look():
                    tasks = menu.own_tasks(order, now=200)
                    rows = status._status_activities(order, 200, None, {}, False, {})
                self.assertEqual({t.run: t.reason for t in tasks},
                                 {d.name: f"running tests on {name}" for (d, _), name in zip(runs, expected)})
                self.assertEqual([rows[d] for d, _ in order], [("working", f"{t.reason} 1m") for t in tasks])

        with (patch.object(host, "proc_stat", return_value=host.ProcStat("S", 1, 10, 1)),
              patch.object(host, "frozen_cgroup", return_value=False),
              patch("socket.gethostname", return_value="runner")):
            check([east, west], [east, west])
            readings.write_text(json.dumps({a: {"said": {"name": "  "}} for a in (east, west)}))
            check([east, west], [east, west])
            check([west, west], ["runner", "runner"])
            check([west, None], [west, "runner"])
            check(["runner", None], ["runner (remote)", "runner"])
            listed = f'[machines."{west}"]\n'
            cfg.write_text(listed + '[machine_names]\nacme-mini = "Studio"\n')
            readings.write_text(json.dumps({a: {"said": {"name": "acme-mini"}} for a in (east, west)}))
            check([east, west], ["Studio", "Studio"])
            readings.write_text(json.dumps({west: {"said": {"name": "acme-mini"}},
                                            "runner": {"said": {"name": "acme-west"}}}))
            listed += '[machines.runner]\n[machine_names]\n'
            cfg.write_text(listed + 'acme-mini = "Mac Mini"\nacme-west = "Mac  Mini"\n')
            check([west, "runner"], [west, "runner"])
            cfg.write_text(listed + 'acme-mini = "runner (remote)"\n')
            check([west, "runner", None], ["runner (remote)", "runner (remote 2)", "runner"])

    def test_suspended_pieces_leave_executing_siblings_visible(self):
        directory = self.member()
        state = record.read_state(directory)
        children = [(11, 10, None, 100), (12, 10, None, 110), (13, 10, "acme-helper", 120)]
        work = activity.Work("landing", 130, dict(attempt=land.check_activity._attempt(state),
                                                  children=children, retries=[12]))
        live = {11: host.ProcStat("t", 1, 10, 1), 12: host.ProcStat("S", 1, 10, 1)}

        def draw():
            return menu.task_projection(state, now=200, run_dir=directory)

        held = work._replace(identity=work.identity | {"children": children[:2]})
        with (patch.object(activity, "current", return_value=[held]) as read,
              patch.object(host, "proc_stat", side_effect=live.get) as stat,
              patch.object(host, "frozen_cgroup", return_value="/held") as frozen):
            paused = draw()
            self.assertEqual((paused, paused.reason, paused.age), ((2, "waiting"), "tests suspended", None))
            read.assert_called_once_with(directory)
            self.assertEqual([c.args for c in stat.call_args_list], [(11,), (12,)])
            frozen.assert_called_once_with(12)
            read.return_value = [work]
            self.assertEqual(draw().reason, paused.reason)    # missing helper, unchanged report
            for client in ("S", "T"):
                frozen.reset_mock()
                live[13] = host.ProcStat(client, 1, 10, 1)
                remote = draw()
                self.assertEqual((remote, remote.reason, remote.since),
                                 ((2, "moving"), "running tests on acme-helper", 120))
                frozen.assert_called_once_with(12)
            # The helper started before shard 12 exited during validation.
            with patch.dict(live, {12: None}), patch.object(activity, "current", side_effect=[[held], [work]]):
                self.assertEqual(draw().reason, remote.reason)
            frozen.return_value = None
            local = draw()
            self.assertEqual((local, local.reason, local.since),
                             ((2, "moving"), f"retrying tests on {gate.history.machine_name()}", 110))
            # The first piece is suspended, the second is still building its box.
            with patch.dict(held.identity, boxes=[None, "fix-api/tmp12345678"]):
                read.return_value = [held]
                self.assertEqual(draw().reason, paused.reason)
                read.return_value = [work]
            frozen.side_effect = OSError
            self.assertEqual(draw().reason, remote.reason)
            frozen.side_effect = record.StopRequested
            with self.assertRaises(record.StopRequested):
                draw()

    def test_the_last_live_shard_shows_before_the_others_finish_cleanup(self):
        directory = self.member()
        saved = [(directory, record.read_state(directory))]
        live = {200: host.ProcStat("S", 1, 200, 1)}
        with (patch.object(host, "proc_stat", live.get), patch.object(activity, "time") as display,
              land.check_activity.prepare(saved)):
            publish = land.check_activity.on_child.get()
            for pid in range(1, 201):
                display.time.return_value = pid
                publish(pid, str(pid), f"helper-{pid}")
            # No piece has returned its box yet. The evidence exceeds one page.
            active, = self.moving(lambda: menu.own_tasks(saved, now=250))
            self.assertEqual((active.reason, active.since), ("running tests on helper-200", 200))
            work, = activity.current(directory)
            earlier = work._replace(identity=work.identity | {"children": work.identity["children"][:-1]})
            with patch.object(activity, "current", side_effect=[[earlier], [work]]):
                self.assertEqual(menu.own_tasks(saved)[0].reason, active.reason)
            live[200] = live[200]._replace(start=work.identity["children"][-1][1] + 1)
            self.assertEqual(menu.own_tasks(saved), [(2, "waiting")])    # PID reused

    def test_display_failures_leave_the_verdict_and_stops_alone(self):
        members = [self.member("first"), self.member("later", 2, more="yes")]
        self.advance()
        with patch.object(land.check_activity, "ExitStack", side_effect=MemoryError):
            with land.check_activity.prepare([(d, record.read_state(d)) for d in members]):
                self.assertIsNone(land.check_activity.on_child.get())
        with patch.object(activity, "progress", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                land.check_line(self.turn)
        stopped = threading.Event()

        def stop(**_kw):
            stopped.set()
            raise record.StopRequested

        with patch.object(activity, "progress") as progress, self.assertRaises(record.StopRequested):
            progress.return_value.__enter__.return_value = stop
            with land.check_activity.prepare([(d, record.read_state(d)) for d in members]):
                land.check_activity.on_child.get()(os.getpid(), "1/1")
                self.assertTrue(stopped.wait(10))
        first, second = MagicMock(), MagicMock()
        first.__exit__.side_effect = MemoryError
        second.__exit__.side_effect = record.StopRequested
        with patch.object(activity, "progress", side_effect=[first, second]):
            with self.assertRaises(record.StopRequested):
                land.check_line(self.turn)
        first.__exit__.assert_called_once()
        with patch.object(activity, "progress") as progress:
            broken = progress.return_value
            broken.__enter__.side_effect = MemoryError
            progress.side_effect = [MemoryError, broken]
            land.check_line(self.turn)
            broken.__enter__.assert_called_once()
        for directory in members:
            self.assertIn("land", self.wait(directory))

    def test_a_sharded_suite_holds_derived_turns_without_claiming_its_member(self):
        pieces, go = self.root / "pieces", self.root / "go"
        os.mkfifo(go)
        fd = os.open(go, os.O_RDWR)
        self.addCleanup(os.close, fd)
        suite = (f'printf "%s\\n" "$AK_SHARD" >> "{pieces}" && {SUITE} && '
                 f'{{ test "$AK_SHARD" != 1/4 || read -t 25 < "{go}"; }}')
        directory = self.member(once=suite)     # leading its list, it takes its turns first
        original = record.read_state(directory)
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        proven(self.repo, self.turn.name, suite)
        (config.HOME / config.CONFIG_NAME).write_text("max_gates = 9\n")
        launch = worker.limited
        last_sibling = iter((False, False, True))

        def tasks():
            return menu.own_tasks([(directory, record.read_state(directory))], now=1120)

        def overlap(*args, **kw):
            shard = kw["env"]["AK_SHARD"]
            if shard != "1/4":
                self.moving(tasks)    # hold the first command across all three siblings
                display.time.return_value = 1100
            result = launch(*args, **kw)
            if shard == "1/4":
                self.assertEqual(tasks(), [(2, "waiting")])
            elif next(last_sibling):
                try:
                    active, = self.moving(tasks)
                    self.assertEqual(active.reason, f"running tests on {gate.history.machine_name()}")
                    self.assertEqual(active.since, 1000)
                finally:
                    os.write(fd, b"go\n")
            return result

        def check(cmds, cwd, log_path, *args, **kw):
            self.assertEqual(len(gate._heavy_held()), 2)
            self.assertEqual(tasks(), [(2, "waiting")])
            return self.check(cmds, cwd, log_path, *args, **kw)

        with (patch.dict(os.environ, {"AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(
                {"cpus": 4, "load": 0, "free_mb": 820})}),
              patch.object(activity, "time") as display,
              patch.object(worker, "limited", overlap),
              patch.object(gate, "run_done_when", side_effect=check),
              patch.object(gate, "mark_gate_wait", side_effect=AssertionError("member write")),
              patch.object(gate.history, "close_step", side_effect=AssertionError("member step"))):
            display.time.return_value = 1000
            land.check_line(self.turn)
        self.assertEqual(sorted(pieces.read_text().splitlines()), ["1/4", "2/4", "3/4", "4/4"])
        current = record.read_state(directory)
        tree = current["waiting_on"].pop("land")
        self.assertEqual(current["waiting_on"].pop("after"), {})
        self.assertTrue(record.finite_number(current.pop("verdict_at")))
        self.assertEqual(current, original)
        self.assertEqual(land.passed(self.turn, tree)["tested"], tree)
        self.assertEqual(len(gate._heavy_held()), 0)
        self.wake.assert_called_once()
        self.assert_cleaned()

    def test_a_piece_waits_from_the_first_blocked_poll_until_it_has_a_turn(self):
        directory = self.member()
        saved = [(directory, record.read_state(directory))]
        polls = []

        def wait(_seconds):
            polls.append(True)
            self.until_display(lambda: activity.current(directory))
            self.assert_display(saved, gate.GATE_WAIT, 800, "5m")
            display.time.return_value = 1000
            if len(polls) == 2:
                hold.give(turn)

        with patch.object(activity, "time") as display, land.check_activity.prepare(saved):
            hold = gate._GateHold(ExitStack(), [object()])
            turn = hold.take(lambda: False)
            display.time.return_value = 800
            with patch.object(hold.lock, "wait", wait), ThreadPoolExecutor(1) as pool:
                self.assertIs(pool.submit(hold.take, lambda: False).result(), turn)
            self.until_display(lambda: not activity.current(directory))
            self.assertIn("1st in line to land", status.parked_line(saved[0][1]))

    def test_a_helper_piece_replayed_here_shows_each_machine_to_the_same_members(self):
        self.helper_replays(1, helper.LOST, "retrying tests")

    def test_waiting_for_helper_admission_outlasts_a_running_sibling(self):
        from test_suite_takes_freed_turns import remote
        suite = ': "$AK_SHARD"'
        directory = self.member(once=suite)
        saved = [(directory, record.read_state(directory))]
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        proven(self.repo, self.turn.name, suite)
        away = helper.Away("acme-helper", "key", "acme", "img", 2, 2, 820, 2, "", "", "")
        admit, running, release = (self.root / name for name in ("admit", "running", "release"))

        def piece(_away, shard, _cmd):
            if shard == "1/4":
                return remote("true", before=f'until test -e "{admit}"; do sleep .02; done; ')
            if shard == "4/4":
                return remote(f'touch "{running}"; until test -e "{release}"; do sleep .02; done')
            return remote("true")

        with (patch.object(activity, "time") as display,
              patch.object(gate, "_home_tests", return_value=False),
              patch.object(helper, "start", return_value=(away, "")),
              patch.object(helper, "finish"), patch.object(helper, "piece", piece),
              patch.object(helper, "reports", return_value=(b"",) * 4), ThreadPoolExecutor(1) as pool):
            display.time.return_value = 800
            job = pool.submit(land.check_line, self.turn)
            try:
                self.until_display(lambda: running.exists() and any(
                    w.identity.get("waiting") == 800 and w.identity.get("children")
                    for w in activity.current(directory)))
                self.moving(lambda: menu.own_tasks(saved))
                self.assert_display(saved, "running tests on acme-helper", 800, "5m", "moving")
                display.time.return_value = 1000
                release.touch()
                self.until_display(lambda: menu.own_tasks(saved)[0].reason == gate.GATE_WAIT)
                self.assert_display(saved, gate.GATE_WAIT, 800, "5m")
            finally:
                release.touch()
                admit.touch()
            job.result()
        self.assertIn("land", self.wait(directory))
        self.assertEqual(activity.current(directory), [])

    def test_a_busy_or_full_helper_leaves_the_first_execution_to_this_host(self):
        self.helper_replays(gate.SUITE_BUSY, helper.FULL, "running tests")

    def helper_replays(self, first, second, local_reason):
        suite = ': "$AK_SHARD"'
        members = [self.member("first", once=suite), self.member("later", 2, once=suite, more="yes")]
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        proven(self.repo, self.turn.name, suite)
        away = helper.Away("acme-helper", "key", "acme", "img", 1, 2, 820, 1, "", "", "")
        launch, places = worker.limited, []

        def tasks():
            return menu.own_tasks([(d, record.read_state(d)) for d in members], now=1120)

        def run(argv, limit, *, env, on_child, **_kw):
            remote = argv == ["remote"]
            place = gate.history.machine_name(away.alias if remote else None)
            display.time.return_value = started = 1000 + len(places)

            def observe():
                active = self.moving(tasks, 2)
                reason = "running tests" if remote else local_reason
                self.assertEqual([(t.reason, t.since) for t in active],
                                 [(f"{reason} on {place}", started)] * 2)
                places.append(place)

            # The pipe holds the child until communicate closes it after on_spawn.
            self.assertEqual(tasks(), [(2, "waiting")] * 2)
            launch(["cat"], limit, stdin=subprocess.PIPE, on_child=on_child, on_spawn=observe)
            self.assertEqual(tasks(), [(2, "waiting")] * 2)
            code = first if env["AK_SHARD"] == "1/2" else second
            return code if remote else 0, "", False

        with (patch.object(activity, "time") as display,
              patch.object(worker, "boxed", run),
              patch.object(worker, "limited", run),
              patch.object(helper, "start", return_value=(away, "")),
              patch.object(helper, "finish"), patch.object(helper, "piece", return_value=["remote"]),
              patch.object(helper, "reports", return_value=(b"",) * 4)):
            display.time.return_value = 900    # another piece can wait before the first launch
            land.check_line(self.turn)
        self.assertEqual(places, [away.alias] * 2 + [gate.history.machine_name()] * 2)
        self.assertTrue(all("land" in self.wait(d) for d in members))

    def test_a_checked_member_claimed_before_the_verdict_ends_the_pass(self):
        first = self.member("first", joined=1)
        later = self.member("later", joined=2)
        self.advance()
        before = (first / "run.json").read_bytes()
        # claimed once its stack has been checked: before then the pass reads it free
        with patch.object(record, "process_active", side_effect=lambda *_: bool(self.checks)):
            land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertEqual((first / "run.json").read_bytes(), before)
        self.assertNotIn("land", self.wait(later))
        self.wake.assert_not_called()

    def test_a_gate_changing_the_pinned_tree_never_marks_it_green(self):
        directory = self.member(once="printf changed >> work.txt")
        self.advance()
        land.check_line(self.turn)
        self.assertIn("Checkout changed during", self.wait(directory)["fix"]["line"])
        self.assert_only_target_green()     # no command names the red: the suite whole is probed
        self.wake.assert_called_once()
        self.assert_cleaned()

    def test_a_check_uses_a_symlinked_worktree_home_without_noatime_support(self):
        disk = self.root / "disk"
        (disk / "wt").mkdir(parents=True)
        linked = self.root / "linked"
        linked.symlink_to(disk, target_is_directory=True)
        directory = self.member()
        self.advance()
        with patch.object(config, "WT", linked / "wt"), \
                patch.object(os, "O_NOATIME", create=True):
            del os.O_NOATIME
            land.check_line(self.turn)
            self.assertIn("land", self.wait(directory))
            self.assert_cleaned()

    def test_an_abandoned_check_is_collected_with_its_git_registration(self):
        self.member()
        self.advance()
        temporary, git_out = tempfile.TemporaryDirectory, run.git_out
        abandoned = []

        def uncleaned(*args, **kw):
            tmp = temporary(*args, **kw)
            tmp._finalizer.detach()
            tmp.cleanup = lambda: None
            return tmp

        def leave_checkout(cwd, *args, **kw):
            if args[:2] == ("worktree", "remove"):
                return 1, "interrupted before cleanup"
            return git_out(cwd, *args, **kw)

        def interrupted(cmds, cwd, *args, **kw):
            scratch = Path(cwd)
            (scratch / "build").mkdir()
            (scratch / "build/output").write_text("unfinished output\n")
            abandoned.append(scratch)
            raise RuntimeError("simulated hard kill")

        # Skip both cleanup paths, as a hard kill does, without killing a real process.
        with patch.object(land.tempfile, "TemporaryDirectory", side_effect=uncleaned), \
                patch.object(run, "git_out", side_effect=leave_checkout), \
                patch.object(gate, "run_done_when", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "simulated hard kill"):
                land.check_line(self.turn)
        scratch, = abandoned
        self.assertTrue(scratch.is_dir())
        self.assertIn(str(scratch), run.git(self.repo, "worktree", "list", "--porcelain"))
        later = time.time() + 30 * 86400
        self.assertEqual(gc.stale_worktrees(later, {str(scratch)}), [])
        planned = gc.stale_worktrees(later, set())
        self.assertEqual([item["path"] for item in planned], [str(scratch)])
        self.assertEqual(planned[0]["kind"], "orphan-worktree")
        with patch.object(gc.retention, "process_dirs", return_value=[]):
            gc.clear_tree(scratch, lambda _: None)
        self.assert_cleaned()

    def test_timing_borrows_the_requested_checkout_under_a_siblings_git_environment(self):
        other = self.root / "sibling"
        run.git(self.root, "clone", str(self.repo), str(other))
        run.git(self.repo, "config", "ak.repository", "aaaaaaaaaaaa")
        run.git(self.repo, "config", "ak.suiteRepository", "bbbbbbbbbbbb")
        suite_times._path("bbbbbbbbbbbb").write_text('{"base.txt":7}')
        (self.repo / "base.txt").write_text("tip")
        (self.repo / "fixtures").mkdir()
        (self.repo / "fixtures/input").write_text("original")
        self.commit("tip")
        for repo in (self.repo, other):
            (repo / "base.txt").write_text("staged")
            run.git(repo, "add", "base.txt")
            (repo / "base.txt").write_text("unstaged")
            (repo / "draft").write_text("draft")

        def state():
            paths = (".git/HEAD", ".git/config", ".git/index", "base.txt", "draft")
            return [(run.git(repo, "show-ref"), [(repo / path).read_bytes() for path in paths])
                    for repo in (self.repo, other)]

        command = """
            set -e
            test -s .git/objects/info/alternates
            test "$(git config --local ak.repository)" = aaaaaaaaaaaa
            test "$(git config --local ak.suiteRepository)" = bbbbbbbbbbbb
            test "$(cat "$AK_TIMES")" = '{"base.txt":7}'
            test "$(git show HEAD:base.txt)" = "$(cat base.txt)"
            test -z "$(git status --porcelain)"
            test ! -d deps/.git
            echo deps/ >>.git/info/exclude
            git init -q deps
            echo "PASS  $(cat base.txt) (2s)"
            action=$(cat "$AK_ONLY")
            case $action in
                move) git reset --hard HEAD^ ;;
                edit) echo changed >base.txt ;;
                unreadable) echo changed >fixtures/input && chmod 000 fixtures ;;
                add) touch draft ;;
                --*) git update-index "$action" base.txt && echo changed >base.txt ;;
            esac
        """
        before = state()
        env = dict(GIT_TRACE="1", GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other),
                   GIT_INDEX_FILE=str(other / ".git/index"))
        with patch.dict(os.environ, env):
            edits = ["move", "edit", "unreadable", "add", "--skip-worktree", "--assume-unchanged"]
            versions = [(self.base, ["base"]), *(("HEAD", [edit]) for edit in edits), ("HEAD", ["tip"])]
            self.assertEqual(suite_times.timed(self.repo, versions, command),
                             [{"base": 2}] + [{}] * len(edits) + [{"tip": 2}])
            self.assertEqual({key: os.environ[key] for key in env}, env)
        self.assertEqual(state(), before)

    def test_timing_checks_the_submodule_revision_even_when_status_ignores_it(self):
        self.advance()
        run.git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                str(self.remote), "lib")
        run.git(self.repo, "config", "-f", ".gitmodules", "submodule.lib.ignore", "all")
        self.commit("add library")
        command = """
            set -e
            git -c protocol.file.allow=always submodule update --init -q
            if grep -qx previous "$AK_ONLY"; then git -C lib checkout -q HEAD^; fi
            echo 'PASS  integration (45s)'
        """
        versions = [("HEAD", ["current"]), ("HEAD", ["previous"])]
        self.assertEqual(suite_times.timed(self.repo, versions, command), [{"integration": 45}, {}])

    def test_an_old_name_outside_utf8_leaves_only_its_own_comparison_untimed(self):
        raw = self.repo / os.fsdecode(b"test_\xff.py")
        literal = self.repo / os.fsdecode("test_\ufffd.py".encode())
        raw.write_text("raw")
        literal.write_text("other")
        self.commit("tests")
        base = run.git(self.repo, "rev-parse", "HEAD")
        raw.rename(self.repo / "test_new.py")
        literal.rename(self.repo / "test_slow.py")
        (self.repo / "cost").write_text("120")
        self.commit("move and slow down")
        command = """
            while IFS= read -r name; do
                test -f "$name" && echo "PASS  $name ($(cat cost 2>/dev/null || echo 1)s)"
            done <"$AK_ONLY"
        """
        times = {"test_new.py": 120, "test_slow.py": 120}
        result = suite_times.refusal(self.repo, base, command, {command: (times, 4)})
        self.assertIn("FAIL  test_slow.py: 120s, up from 1s", result)
        self.assertNotIn("FAIL  test_new.py:", result)

    def test_timing_refusal_uses_checked_target_or_exact_tracking_ref(self):
        older = self.base
        run.git(self.repo, "tag", "origin/main", older)
        run.git(self.repo, "tag", "refs/remotes/origin/main", older)
        self.advance(**{"test_slow.py": "10\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        run.git(self.repo, "fetch", "origin")

        docs = self.member("docs", **{"docs.md": "notes\n"})
        docs_state = record.read_state(docs)
        run.git(self.repo, "checkout", "--detach", docs_state["review"]["head_sha"])

        def timed_pass(move=None, reported=None):
            def run_gate(*_args, marks, timings, **_kw):
                if move is not None:
                    run.git(self.repo, "update-ref", "refs/remotes/origin/main", move)
                marks.append(0)
                if reported is not None:
                    timings[SUITE] = (reported, 2)
                return True, "ok"
            return run_gate

        # Unpinned: reads exact remote-tracking ref, ignoring the ancestor tags.
        with patch.object(gate, "run_done_when", side_effect=timed_pass(reported={"test_slow.py": 120})):
            ok, _ = land._check(docs, docs_state, self.repo, [SUITE], docs / "out.log",
                                lambda _: None, suite=SUITE)[:2]
        self.assertTrue(ok)

        # Pinned: keeps checked_target even if the tracking ref moves during the suite.
        with patch.object(gate, "run_done_when",
                          side_effect=timed_pass(move=older, reported={"test_slow.py": 120})):
            ok, _ = land._check(docs, docs_state, self.repo, [SUITE], docs / "out.log",
                                lambda _: None, suite=SUITE,
                                checked_target=(self.repo, "origin/main", self.base))[:2]
        self.assertTrue(ok)

        # Edited slow file still fails and times against the pinned base commit.
        edited = self.member("edited", **{"test_slow.py": "120\n"})
        edited_state = record.read_state(edited)
        run.git(self.repo, "checkout", "--detach", edited_state["review"]["head_sha"])
        seen = []

        def fake_timed(_cwd, versions, _cmd):
            seen.append(versions[0][0])
            return {"test_slow.py": 10.0}, {"test_slow.py": 120.0}

        with patch.object(gate, "run_done_when",
                          side_effect=timed_pass(move=older, reported={"test_slow.py": 120})), \
                patch.object(suite_times, "timed", side_effect=fake_timed):
            ok, text = land._check(edited, edited_state, self.repo, [SUITE], edited / "out.log",
                                   lambda _: None, suite=SUITE,
                                   checked_target=(self.repo, "origin/main", self.base))[:2]
        self.assertFalse(ok)
        self.assertEqual(seen, [self.base])
        self.assertIn(f"120s, up from 10s on {self.base}", text)

        # Genuinely new slow file still fails against the exact remote-tracking ref.
        run.git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)
        added = self.member("added", **{"test_new_slow.py": "120\n"})
        added_state = record.read_state(added)
        run.git(self.repo, "checkout", "--detach", added_state["review"]["head_sha"])
        with patch.object(gate, "run_done_when",
                          side_effect=timed_pass(reported={"test_new_slow.py": 120})):
            ok, text = land._check(added, added_state, self.repo, [SUITE], added / "out.log",
                                   lambda _: None, suite=SUITE)[:2]
        self.assertFalse(ok)
        self.assertIn("FAIL  test_new_slow.py: 120s exceeds the piece target", text)

        # Missing tracking ref: no timing evidence does no lookup; timing evidence ignores tags.
        run.git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        run.git(self.repo, "checkout", "--detach", docs_state["review"]["head_sha"])
        with patch.object(gate, "run_done_when", side_effect=timed_pass(reported=None)):
            ok, _ = land._check(docs, docs_state, self.repo, [SUITE], docs / "out.log",
                                lambda _: None, suite=SUITE)[:2]
        self.assertTrue(ok)
        with patch.object(gate, "run_done_when",
                          side_effect=timed_pass(reported={"test_slow.py": 120})):
            with self.assertRaises(config.Error):
                land._check(docs, docs_state, self.repo, [SUITE], docs / "out.log",
                            lambda _: None, suite=SUITE)


class MovedTargetLeads(LanderFixture, unittest.TestCase):
    SHARDED = SHARDED_SUITE

    def setup_moved(self, move_files=None, delete=()):
        self.stack.enter_context(patch.object(gate, "whole_checks_that_fit", return_value=1))
        run.git(self.repo, "checkout", "main")
        (self.repo / "t").mkdir(exist_ok=True)
        for name in ("1-a", "2-c"):
            (self.repo / "t" / f"{name}.sh").write_text(f"test ! -f {name.split('-')[1]}.txt\n")
        (self.repo / "suite.sh").write_text(PIECES)
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {self.SHARDED}\nhealth: none\n---\n")
        self.commit("sharded suite")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        proven(self.repo, self.turn.name, self.SHARDED)
        m1 = self.member("first", joined=1, once="true", **{"a.txt": "bad\n", "m1.txt": "1\n"})
        m2 = self.member("second", joined=2, once="true", **{"c.txt": "bad\n", "m2.txt": "2\n"})
        m3 = self.member("third", joined=3, once="true", **{"m3.txt": "3\n"})
        moved, inner = [False], self.check

        def move_once(cmds, cwd, log_path, *args, **kw):
            if not moved[0]:
                moved[0] = True
                run.git(self.repo, "checkout", "main")
                for rel in delete:
                    (self.repo / rel).unlink(missing_ok=True)
                for rel, text in {"fresh.txt": "yes\n", **(move_files or {})}.items():
                    (self.repo / rel).write_text(text)
                self.commit("moved")
                run.git(self.repo, "push", "origin", "main")
            return inner(cmds, cwd, log_path, *args, **kw)

        with patch.object(gate, "run_done_when", side_effect=move_once):
            land.check_line(self.turn)
        self.assertEqual(self.wait(m1)["fix"]["tests"], ["1-a.sh"])
        self.assertNotIn("fix", self.wait(m2))
        self.assertIn("carried", land.passes(self.turn))
        self.checks.clear()
        return m1, m2, m3

    def test_leads_survive_intervening_prove_tip_and_are_consumed_once(self):
        _, m2, m3 = self.setup_moved()
        owed = self.member("owed", joined=0, once="true")
        with record.record(owed) as state:
            state.update(state="pass", merged=True)
            state.pop("waiting_on", None)
        behind.owe(self.turn, run.git(self.repo, "rev-parse", "origin/main"), owed.name)
        with patch.object(record, "process_active", side_effect=lambda s: s.get("run_id") in ("second", "third")):
            land.check_line(self.turn)
        self.assertIn("carried", land.passes(self.turn))
        self.checks.clear()
        land.check_line(self.turn)
        self.assertNotIn("carried", land.passes(self.turn))
        self.assertEqual(self.wait(m2)["fix"]["tests"], ["2-c.sh"])
        self.assertIn("land", self.wait(m3))
        self.assertEqual(sum(1 for _, _, kw in self.checks if kw.get("only") is None), 1)

    def test_disallowed_split_retains_whole_check_protection(self):
        _, m2, m3 = self.setup_moved(move_files={"t/2-c.sh": "true\n"})
        with record.record(m2) as state:
            state["landing_whole"] = [self.SHARDED]
        land.check_line(self.turn)
        self.assertFalse(any(kw.get("only") for _, _, kw in self.checks))
        self.assertTrue("land" in self.wait(m2) and "land" in self.wait(m3))

    def test_absent_test_on_moved_target_retains_whole_check_protection(self):
        _, m2, m3 = self.setup_moved(delete=("t/2-c.sh",))
        land.check_line(self.turn)
        self.assertTrue(any(kw.get("only") == ["2-c.sh"] for _, _, kw in self.checks))
        self.assertEqual(sum(1 for _, _, kw in self.checks if kw.get("only") is None), 1)
        self.assertTrue("land" in self.wait(m2) and "land" in self.wait(m3))

    def test_stale_malformed_unrelated_and_costly_leads_are_ignored(self):
        _, m2, m3 = self.setup_moved(move_files={"t/2-c.sh": "true\n"})
        saved, now = land.passes(self.turn)["carried"], time.time()
        stack = [(m2, record.read_state(m2))]
        self.assertTrue(land._unpack_carried({**saved, "code": "e" * 40}, self.SHARDED, stack, self.repo)[0])
        bad_cases = [
            "bad", {}, {**saved, "extra": 1},
            *({**saved, "code": c} for c in ("0" * 40, "bad", None, "E" * 40)),
            *({**saved, "at": a} for a in (now - land.KEEP, now + 60, True)),
            *({**saved, "members": m} for m in ({"other": "a" * 40}, {"second": "bad"})),
            *({**saved, "parts": [{"piece": p, "tests": t}]} for p, t in (
                ("0/2", ["2-c.sh"]), ("3/2", ["2-c.sh"]), ("9" * 5000 + "/2", ["2-c.sh"]),
                ("1/" + "9" * 5000, ["2-c.sh"]), ("1/" + "9" * 4000, ["2-c.sh"]),
                ("1/2", ["1-a.sh", "1-a.sh"]), ("1/2", ["bad\nname"])))]
        for bad in bad_cases:
            self.assertEqual(land._unpack_carried(bad, self.SHARDED, stack, self.repo), ([], None), bad)
        with patch.object(gate, "green_seconds", return_value=10.0), \
                patch.object(suite_times, "read", return_value={"2-c.sh": 20.0}):
            self.assertEqual(land._unpack_carried(saved, self.SHARDED, stack, self.repo), ([], None))
        bad_parts = [{"piece": "9" * 5000 + "/2", "tests": ["2-c.sh"]}]
        land._keep_passes(self.turn, {**land.passes(self.turn), "carried": {**saved, "parts": bad_parts}})
        land.check_line(self.turn)
        self.assertFalse(any(kw.get("only") for _, _, kw in self.checks))
        self.assertNotIn("carried", land.passes(self.turn))
        self.assertTrue("land" in self.wait(m2) and "land" in self.wait(m3))

    def test_new_red_target_blames_nobody_and_repairs_target(self):
        _, m2, m3 = self.setup_moved(move_files={"t/2-c.sh": "false\n"})
        with patch.object(land, "_start_repair", return_value="repair-1"):
            land.check_line(self.turn)
        self.assertFalse("fix" in self.wait(m2) or "fix" in self.wait(m3))
        self.assertIn("2-c.sh", land.red_tests(self.turn, run.git(self.repo, "rev-parse", "origin/main^{tree}")))

    def test_known_red_target_skips_leads_and_lands_over(self):
        _, m2, m3 = self.setup_moved(move_files={"t/2-c.sh": "false\n"})
        tip, tree = run.git(self.repo, "rev-parse", "origin/main"), run.git(self.repo, "rev-parse", "origin/main^{tree}")
        rep = self.member("repair-target", joined=9, once="true")
        with record.record(rep) as state:
            state.update(state="running", repair={"target": "main", "command": self.SHARDED}, repair_tip=tip)
            state.pop("waiting_on", None)
        land.note(self.turn, [], rep.name, red={tree: {
            "probe": {"command": self.SHARDED, "piece": "2/2", "sha": tip, "text": "red"},
            "at": time.time(), "probes": len(turns.TRANSIENT_BACKOFF) + 1, "run": rep.name, "tests": ["2-c.sh"]}})
        land.check_line(self.turn)
        self.assertFalse(any(kw.get("only") for _, _, kw in self.checks))
        self.assertTrue("land" in self.wait(m2) and "land" in self.wait(m3))

    def test_known_red_or_disappearing_member_leaves_survivor_needing_whole_check(self):
        _, m2, m3 = self.setup_moved()
        with record.record(m2) as state:
            state["waiting_on"]["fix"] = {"line": "already red", "log": str(m2 / "x.log")}
        land.check_line(self.turn)
        self.assertEqual(self.wait(m2)["fix"]["line"], "already red")
        self.assertEqual(sum(1 for _, _, kw in self.checks if kw.get("only") is None), 1)
        self.assertIn("land", self.wait(m3))


if __name__ == "__main__":
    REPO = rerun_on_tmpfs(REPO)
    unittest.main(verbosity=2)
