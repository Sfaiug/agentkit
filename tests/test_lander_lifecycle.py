"""Line changes and the tick start fresh landers; stops never wake.

Offline: sandbox records, fake process placement, host readings, checks and wakes.
"""

import atexit
from contextlib import ExitStack
import fcntl
import functools
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, deliver, gitcall, host, land, orch, record, run, watch, worker
from fixtures.sandbox import SHM
import test_lander_wakes as wakes


@functools.lru_cache(maxsize=1)
def _delivery_template():
    """Build the bare remote and prepared clones once per process on tmpfs."""
    tpl = tempfile.TemporaryDirectory(prefix=".ak-test-lander-tpl-", dir=SHM)
    atexit.register(tpl.cleanup)
    root = Path(tpl.name)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    with patch.dict(os.environ, env, clear=True):
        remote, owner, wt = wakes.make_repos(root)
        (owner / "AGENTS.md").write_text(f"---\ntests: {wakes.SUITE}\nhealth: none\n---\n")
        run.git(owner, "add", "-A")
        run.git(owner, "commit", "-m", "declare suite")
        run.git(owner, "push", "origin", "main")
        run.git(wt, "fetch", "origin")
        run.git(wt, "rebase", "origin/main")
    return remote, owner, wt


def _copy_repos(root):
    tpl_remote, tpl_owner, tpl_wt = _delivery_template()
    remote, owner, wt = root / "origin.git", root / "owner", root / "wt"
    shutil.copytree(tpl_remote, remote)
    for src, dst in ((tpl_owner, owner), (tpl_wt, wt)):
        shutil.copytree(src, dst, dirs_exist_ok=True)
        cfg = dst / ".git/config"
        cfg.write_text(cfg.read_text().replace(str(tpl_remote), str(remote)))
    return remote, owner, wt


class LanderLifecycle(unittest.TestCase):
    def setUp(self):
        # Keep throwaway records off the shared checkout disk.
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-lander-lifecycle-", dir=SHM)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "caller", "AK_PARENT_RUN": "caller",
            "AK_RUN_LOG": "caller.log", "AK_RUN_DEPTH": "2", "AK_MAX_RUNS": "0",
            "AGENTKIT_SESSION": "caller-seat", "AGENTKIT_RUN_DIR": "caller",
            "AGENTKIT_JOB_DIR": "caller-job", "AK_RUN_SCOPE": "caller-scope",
            "AK_RUN_ROLE": "executor", "AGENTKIT_UNATTENDED": "1",
            "GIT_DIR": str(self.root / "sibling/.git"),
            "GIT_CONFIG": str(self.root / "sibling/.git/config")}))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        config.ensure_dirs()
        self.stack.enter_context(patch.object(record, "process_active", return_value=False))
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "mem_total_mb": 16000, "free_mb": 8000}))
        self.ceiling = self.stack.enter_context(patch.object(
            orch, "slice_memory_max_mb", return_value=10000))
        self.oom = self.stack.enter_context(patch.object(orch, "scope_oom_policy", return_value=True))
        self.stack.enter_context(patch.object(config, "run_memory_max_mb", return_value=None))
        self.starts = []
        self.spawn = self.stack.enter_context(patch.object(
            orch, "start_in_slice", side_effect=self.start))
        self.turn = config.RUNS / ".merge-acme.lock"

    def start(self, argv, unit, env, output, log=lambda _: None, **kw):
        self.starts.append((argv, unit, env, output, kw))
        return os.getpid()

    def member(self, name="fix-api", turn=None, **extra):
        directory = config.RUNS / name
        directory.mkdir()
        record.save_state(directory, {
            "run_id": name, "state": "waiting", "pid": 1234,
            "repo": str(self.root / "acme"), "base": "origin/main",
            "review": {"verdict": "PASS", "head_sha": "head"},
            "waiting_on": {"line": (turn or self.turn).name, "joined": 1}, **extra})
        return directory

    def test_a_checker_started_by_older_code_sheds_its_excess_weight(self):
        self.member()
        argv, name, *_ = self.starts[0]
        member, group = self.root / "cgroup", self.root / "runs.slice"
        old = host.KERNEL_WEIGHT_MAX
        with patch.dict(os.environ, AK_CGROUP_ROOT=str(self.root), AK_CGROUP_FILE=str(member)), \
                patch.object(orch, "run_slice_cgroup", return_value=group), \
                patch.object(land, "_clear_left"), patch.object(land, "line", return_value=[]), \
                patch.object(run, "set_property", return_value=False) as setting:
            for parent, key, weight, expected in (
                    (group, name + ".scope", old, True), (group, name + ".service", old, True),
                    (group, name + ".scope", host.CPU_WEIGHT_MAX, False),
                    (group, name + ".scope", run.RUN_CPU_WEIGHT, False),
                    (group, name + ".scope", old + 1, False), (group, name + ".scope", "+91", False),
                    (group, name + ".scope", "?", False), (self.root, name + ".scope", old, False),
                    (group, name.replace("acme", "other") + ".scope", old, False)):
                unit = parent / key
                unit.mkdir(parents=True, exist_ok=True)
                member.write_text(f"0::/{unit.relative_to(self.root)}\n")
                (unit / "cpu.weight").write_text(f"{weight}\n")
                setting.reset_mock()
                self.assertEqual(run.main(argv[3:]), 0)
                if expected:
                    setting.assert_called_once_with(key, "CPUWeight", host.CPU_WEIGHT_MAX, run.say)
                else:
                    setting.assert_not_called()

    def test_join_starts_an_independent_pass_with_the_landing_allowance(self):
        self.member()
        self.assertEqual(len(self.starts), 1)
        argv, unit, env, output, kw = self.starts[0]
        self.assertEqual(argv, [sys.executable, str(REPO / "bin" / "ak"),
                                "run", "--lander", self.turn.name])
        self.assertTrue(unit.startswith("agentkit-lander-acme-"))
        self.assertEqual(kw["target_slice"], orch.run_slice_name())
        self.assertIn("MemoryMax=4000M", kw["properties"])
        self.assertIn("MemorySwapMax=1000M", kw["properties"])
        # Every passed run waits behind this check: it outweighs every run for the CPU.
        self.assertIn(f"CPUWeight={host.CPU_WEIGHT_MAX}", kw["properties"])
        self.assertFalse(kw.get("nice"))
        self.assertNotIn(f"CPUWeight={run.RUN_CPU_WEIGHT}", kw["properties"])
        self.assertEqual(output, self.turn.with_suffix(".log"))
        self.assertEqual(env["AK_RUN_DEPTH"], "0")
        for key in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG", "AK_RUN_SCOPE",
                    "AK_RUN_ROLE", config.RUN_DIR_ENV, config.JOB_DIR_ENV,
                    config.SESSION_ENV, config.UNATTENDED_ENV, "GIT_DIR", "GIT_CONFIG"):
            self.assertNotIn(key, env)

    def test_recorded_suite_need_can_exceed_the_current_run_allowance(self):
        self.member(memory_cap_mb=6000, peak_rss_mb=7200.25)
        properties = self.starts[0][4]["properties"]
        self.assertIn("MemoryMax=7201M", properties)
        self.assertIn("MemorySwapMax=1800M", properties)

    def test_a_live_first_member_finishes_cleanup_before_a_pass_starts(self):
        self.member()
        self.starts.clear()
        with patch.object(record, "process_active", return_value=True):
            self.assertFalse(land.start_line(self.turn))
        self.assertEqual(self.starts, [])

    def test_a_live_first_member_does_not_prevent_starting_a_pass_for_later_members(self):
        code = self.root / "ready-code"
        first = self.member(ak_checkout=str(self.root / "active-code"))
        self.member("fix-docs", pid=None, ak_checkout=str(code))
        self.starts.clear()
        with patch.object(record, "process_active", side_effect=lambda state: bool(state.get("pid"))):
            self.assertTrue(land.start_line(self.turn))
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.starts[0][0][1], str(REPO / "bin" / "ak"))
        self.assertEqual([member.name for member, _ in land.line(self.turn)],
                         [first.name, "fix-docs"])

    def test_a_woken_green_member_allows_a_pass_behind_it(self):
        first = self.member(state="running", worktree=str(self.root), waiting_on={
            "line": self.turn.name, "joined": 1, "land": "tree"})
        self.assertEqual(self.starts, [])
        with patch.object(record, "process_active", side_effect=lambda state: bool(state.get("pid"))):
            later = self.member("fix-docs", pid=None)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual([member for member, _ in land.line(self.turn)], [first, later])

    def test_a_blamed_first_member_does_not_choose_the_pass_checkout(self):
        first = self.member(ak_checkout=str(self.root / "blamed-code"), waiting_on={
            "line": self.turn.name, "joined": 1, "fix": {"line": "failed"},
            "after": {"departed": "tree"}})
        code = self.root / "ready-code"
        self.member("fix-docs", ak_checkout=str(code), waiting_on={
            "line": self.turn.name, "joined": 2})
        self.starts.clear()
        self.assertTrue(land.start_line(self.turn))
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.starts[0][0][1], str(REPO / "bin" / "ak"))
        self.assertEqual([member.name for member, _ in land.line(self.turn)],
                         [first.name, "fix-docs"])

    def test_a_line_with_only_blame_still_starts_a_pass_to_wake_its_fixer(self):
        first = self.member(ak_checkout=str(self.root / "blamed-code"), waiting_on={
            "line": self.turn.name, "joined": 1, "fix": {"line": "failed"},
            "after": {"departed": "tree"}})
        self.assertEqual(len(self.starts), 1)
        with patch.object(watch, "launch_resume", return_value=999) as wake:
            land.check_line(self.turn)
        wake.assert_called_once_with(first.name, unittest.mock.ANY)

    def test_a_live_rejoiner_behind_a_green_member_finishes_cleanup_before_a_pass(self):
        self.member(state="running", worktree=str(self.root), pid=5678, waiting_on={
            "line": self.turn.name, "joined": 1, "land": "tree"})
        self.member("fix-docs", pid=4321, waiting_on={"line": self.turn.name, "joined": 2})
        self.starts.clear()
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") in (5678, 4321)):
            self.assertFalse(land.start_line(self.turn))
            self.assertEqual(self.starts, [])
            with record.record(config.RUNS / "fix-docs") as current:
                current.update(pid=None)
            self.assertTrue(land.start_line(self.turn))
        self.assertEqual(len(self.starts), 1)

    def test_a_suite_oom_keeps_the_lander_scope_running(self):
        self.member(memory_cap_mb=6000)
        _, properties = run.run_scope_limits(cap_mb=6000, cpu_weight=host.CPU_WEIGHT_MAX)
        self.assertEqual(self.starts[0][4]["properties"], properties)
        self.assertIn("OOMPolicy=continue", properties)

    def test_an_older_manager_gets_no_unsupported_oom_property(self):
        self.oom.return_value = False
        self.member()
        self.assertNotIn("OOMPolicy=continue", self.starts[0][4]["properties"])

    def test_a_host_without_a_slice_derives_memory_from_its_own_reading(self):
        self.ceiling.return_value = None
        self.member()
        self.assertIn("MemoryMax=6400M", self.starts[0][4]["properties"])

    def test_rejoin_and_departure_start_after_the_new_record_is_visible(self):
        directory = self.member()
        self.member("fix-docs")
        self.starts.clear()
        with record.record(directory) as state:
            state["waiting_on"]["fix"] = {"line": "failed", "log": "lander.log"}
        state = record.read_state(directory)
        record.save_state(directory, {**state, "state": "running"})
        lp = run.Loop.__new__(run.Loop)
        lp.state, lp.write = state, lambda: record.save_state(directory, lp.state)
        lp.log = lambda _line: None
        with patch.object(deliver, "turn_path", return_value=self.turn):
            self.assertFalse(deliver.rejoin_line(lp, "origin/main", "fixed"))
        self.assertNotIn("fix", record.read_state(directory)["waiting_on"])
        with record.record(directory) as state:
            state.update(state="pass", merged=True)
            state.pop("waiting_on")
        self.assertEqual(len(self.starts), 3)
        self.assertEqual([member.name for member, _ in land.line(self.turn)], ["fix-docs"])
        record.save_state(directory, record.read_state(directory))
        self.assertEqual(len(self.starts), 3, "an unchanged save starts no extra pass")

    def test_a_woken_members_bookkeeping_does_not_start_another_suite(self):
        directory = self.member()
        self.member("fix-docs")
        self.starts.clear()
        for changes in ({"state": "queued"}, {"state": "running"},
                        {"scope": "agentkit-run-fix-api", "memory_cap_mb": 6000},
                        {"review": {"verdict": "PASS", "head_sha": "rebased"}},
                        {"final_check": {"outcome": "passed", "tree_sha": "tree"}}):
            with record.record(directory) as state:
                state.update(changes)
        self.assertEqual(self.starts, [])

    def test_moving_between_lines_starts_both(self):
        directory = self.member()
        self.member("fix-docs")
        self.starts.clear()
        other = config.RUNS / ".merge-other.lock"
        with record.record(directory) as state:
            state["waiting_on"]["line"] = other.name
        self.assertEqual({start[0][-1] for start in self.starts}, {self.turn.name, other.name})

    def test_a_held_singleton_defers_the_join_until_the_tick(self):
        with self.turn.with_suffix(".lander.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.member()
            watch.resume_waiting(log=lambda _: None)
            self.spawn.assert_not_called()
        watch.resume_waiting(log=lambda _: None)
        self.assertEqual(len(self.starts), 1)

    def test_tick_starts_each_line_once_and_retries_saved_verdict_wakes(self):
        self.member()
        self.member("fix-docs")
        other = config.RUNS / ".merge-other.lock"
        self.member("fix-tests", turn=other,
                    waiting_on={"line": other.name, "joined": 2, "land": "tree"})
        self.starts.clear()
        watch.resume_waiting(log=lambda _: None)
        self.assertEqual(len(self.starts), 2)
        self.assertEqual({start[0][-1] for start in self.starts}, {self.turn.name, other.name})
        watch.resume_waiting(dry_run=True, log=lambda _: None)
        self.assertEqual(len(self.starts), 2)

    def test_a_failed_launch_leaves_members_for_the_next_tick(self):
        self.spawn.side_effect = OSError("manager unavailable")
        directory = self.member()
        self.assertEqual(record.read_state(directory)["state"], "waiting")
        self.spawn.side_effect = self.start
        watch.resume_waiting(log=lambda _: None)
        self.assertEqual(len(self.starts), 1)

    def test_each_pass_starts_the_installed_entry_point_after_an_upgrade(self):
        installed = self.root / ".local" / "bin" / "ak"
        installed.parent.mkdir(parents=True)
        releases = [self.root / "release-1-ak", self.root / "release-2-ak"]
        for release in releases:
            release.touch()
        installed.symlink_to(releases[0])
        with patch.object(land, "check_line", side_effect=AssertionError("in-process check")):
            self.member()
            self.assertEqual(Path(self.starts[-1][0][1]).resolve(), releases[0])
            installed.unlink()
            installed.symlink_to(releases[1])
            watch.resume_waiting(log=lambda _: None)
            self.assertEqual(Path(self.starts[-1][0][1]).resolve(), releases[1])
        self.assertEqual(len(self.starts), 2)
        self.assertEqual([start[0][1] for start in self.starts], [str(installed)] * 2)
        self.assertNotEqual(self.starts[0][1], self.starts[1][1])

    def test_the_child_entry_checks_just_its_line(self):
        with patch.object(land, "check_line") as check:
            self.assertEqual(run.main(["--lander", self.turn.name]), 0)
        check.assert_called_once_with(self.turn, run.say)
        with self.assertRaises(config.Error):
            run.main(["--lander", "../.merge-other.lock"])

    def test_stopping_during_a_check_prevents_the_verdict_and_wake(self):
        directory = self.member()

        def stop(*_args, **_kw):
            with record.record(directory) as state:
                state.update(state="stopped", verdict="STOPPED")
                state.pop("waiting_on")
            return {directory: {"land": "tree"}}

        with (patch.object(land, "refresh_target", return_value=("target", "target-tree")),
              patch.object(land.gitcall, "no_auto_gc") as prepare,
              patch.object(land, "_check_members", side_effect=stop),
              patch.object(watch, "launch_resume") as wake):
            land.check_line(self.turn)
        prepare.assert_called_once_with(self.root / "acme")
        self.assertEqual(record.read_state(directory)["state"], "stopped")
        self.assertEqual(land.line(self.turn), [])
        wake.assert_not_called()


class LanderDelivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Static for the git binary: probe once instead of on every gitcall.project_env call.
        cls._local_vars = gitcall.tool_run(["git", "rev-parse", "--local-env-vars"])
        cls._tool_run = staticmethod(gitcall.tool_run)
        cls._boxed = staticmethod(worker.boxed)

    def _new_case(self):
        case = wakes.LanderWakes()
        try:
            # Keep throwaway Git repos, SQLite history and records off the shared checkout disk.
            case.setUp(directory=SHM, repos=_copy_repos)
            case.stack.enter_context(patch.object(
                record, "process_active", side_effect=lambda state: bool(state.get("pid"))))
            case.stack.enter_context(patch.object(host, "host_readings", return_value={
                "mem_total_mb": 16000}))
            case.stack.enter_context(patch.object(orch, "slice_memory_max_mb", return_value=10000))
            case.stack.enter_context(patch.object(orch, "scope_oom_policy", return_value=True))
        except BaseException:
            case.doCleanups()
            raise
        return case

    def setUp(self):
        self._start_line, self._launch_resume = land.start_line, watch.launch_resume
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(
            gitcall, "tool_run",
            side_effect=lambda cmd, *args, **kw: self._local_vars
            if cmd == ["git", "rev-parse", "--local-env-vars"] and not args and not kw
            else self._tool_run(cmd, *args, **kw)))

        def suite_check(cmd, limit, *, cwd=None, first=None, **kw):
            # The fixture suite only checks broken.txt; building a bwrap box and copying /run
            # on every delivery setup stalls under heavy parallel shard load.
            if cmd == ["bash", "-c", wakes.SUITE] and not first:
                return int((Path(cwd) / "broken.txt").exists()), "", False
            return self._boxed(cmd, limit, cwd=cwd, first=first, **kw)

        self.stack.enter_context(patch.object(worker, "boxed", side_effect=suite_check))
        self.case = self._new_case()
        self.addCleanup(self.case.doCleanups)
        self.starts = []

        def start(*_args, **_kw):
            with self.case.turn.open("a") as probe:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    free = True
                except BlockingIOError:
                    free = False
            self.starts.append((len(self.case.merges),
                                record.read_state(self.case.directory).get("waiting_on"), free))
            return os.getpid()

        self.case.stack.enter_context(patch.object(orch, "start_in_slice", side_effect=start))
        land.start_line.side_effect = self._start_line

    def prepare(self, method="squash"):
        self.case.park(method)
        other = config.RUNS / "fix-docs"
        other.mkdir()
        record.save_state(other, {
            "run_id": other.name, "state": "waiting", "repo": str(self.case.wt),
            "base": "origin/main", "review": {"verdict": "PASS", "head_sha": "other"},
            "waiting_on": {"line": self.case.turn.name, "joined": 20}})
        self.starts.clear()

    def landed(self, method):
        self.prepare(method)
        self.assertEqual(run.cmd_resume([self.case.directory.name]), 0)
        self.assertTrue(record.read_state(self.case.directory)["merged"])
        self.assertEqual([member.name for member, _ in land.line(self.case.turn)], ["fix-docs"])
        self.assertEqual(self.starts, [(1, None, False), (1, None, True)])

    def test_squash_starts_the_next_pass_while_delivery_holds_its_lock(self):
        self.landed("squash")

    def test_rebase_starts_the_next_pass_while_delivery_holds_its_lock(self):
        self.landed("rebase")

    def test_merge_starts_the_next_pass_while_delivery_holds_its_lock(self):
        self.landed("merge")

    def test_work_already_on_target_starts_the_next_pass_before_unlock(self):
        self.prepare()
        run.git(self.case.wt, "push", "origin", "HEAD:main")
        self.assertEqual(run.cmd_resume([self.case.directory.name]), 0)
        self.assertTrue(record.read_state(self.case.directory)["on_target"])
        self.assertEqual(self.starts, [(0, None, False), (0, None, True)])

    def test_a_changed_target_rejoin_starts_passes_for_members_behind_it(self):
        self.prepare()
        (self.case.owner / "other.txt").write_text("external move\n")
        self.case.commit(self.case.owner, "move target")
        run.git(self.case.owner, "push", "origin", "main")
        self.assertEqual(run.cmd_resume([self.case.directory.name]), 0)
        wait = record.read_state(self.case.directory)["waiting_on"]
        self.assertEqual(wait, {"line": self.case.turn.name, "joined": 10})
        self.assertEqual(self.starts, [(0, wait, False), (0, wait, True), (0, wait, True)])

    def test_delivery_and_lander_handoffs_keep_caller_git_settings(self):
        launch, real_start = self._launch_resume, self._start_line
        caller_full = {
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "acme.profile",
            "GIT_CONFIG_VALUE_0": "caller", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_PARAMETERS": "'acme.param=caller'",
            "GIT_NO_REPLACE_OBJECTS": "0", "GIT_REPLACE_REF_BASE": "refs/caller/",
        }
        for mode, initial in (("caller", caller_full), ("none", {})):
            with self.subTest(mode=mode):
                case = self._new_case()
                try:
                    case.wake.side_effect = launch
                    land.start_line.side_effect = real_start
                    proj_global, proj_system = case.root / "proj-global", case.root / "proj-system"
                    proj_global.touch()
                    proj_system.touch()
                    (config.ENV / f"{case.wt.name}.env").write_text(
                        "GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=acme.profile\nGIT_CONFIG_VALUE_0=project\n"
                        f"GIT_CONFIG_GLOBAL={proj_global}\nGIT_CONFIG_SYSTEM={proj_system}\n"
                        "GIT_CONFIG_NOSYSTEM=0\nGIT_CONFIG_PARAMETERS=\"'acme.param=project'\"\n"
                        "GIT_NO_REPLACE_OBJECTS=1\nGIT_REPLACE_REF_BASE=refs/project/\n"
                        f"GIT_DIR={case.root / 'project-git'}\nGIT_CONFIG={case.root / 'project-cfg'}\n"
                        "ACME_VAR=kept\n")
                    resumes, landers = {}, []

                    def capture(argv, unit, env, *args, **kw):
                        if argv[-2] == "resume":
                            resumes[argv[-1]] = env
                        elif "--lander" in argv:
                            landers.append(env)
                        return os.getpid()

                    pr = config.RUNS / "fix-docs"
                    pr.mkdir()
                    (pr / "task.md").write_text("# Review PR\n")
                    wt = case.root / "pr"
                    run.git(case.wt, "worktree", "add", "--detach", str(wt), "origin/main")
                    (wt / "docs.txt").write_text("pr doc\n")
                    case.commit(wt, "Add PR commit")
                    identity = run.commit_identity(wt)
                    for key in list(gitcall.git_controls(os.environ)):
                        os.environ.pop(key, None)
                    os.environ.update({
                        **initial,
                        config.RUN_DIR_ENV: str(case.root / "stale-run"),
                        config.ACCOUNT_ENV: "acct-caller",
                    })
                    with patch.object(orch, "start_in_slice", side_effect=capture), \
                            patch.object(run, "pr_view", return_value={"headRefOid": identity["head_sha"]}):
                        record.save_state(pr, dict(
                            run_id=pr.name, state="waiting", worktree=str(wt), repo=str(case.wt),
                            base="origin/main", review_pr=wakes.URL, head_sha=identity["head_sha"],
                            review=dict(identity, verdict="PASS"),
                            waiting_on=dict(line=case.turn.name, joined=20)))
                        case.park()
                        self.assertEqual(gitcall.git_controls(os.environ), initial)
                        self.assertIn("land", record.read_state(pr)["waiting_on"])
                        landers.clear()
                        resume_env = {
                            **resumes[case.directory.name],
                            config.ACCOUNT_ENV: "acct-caller",
                            worker.RUN_MARKER: "marker-caller",
                            "GIT_DIR": str(case.root / "caller-git"),
                            "GIT_CONFIG": str(case.root / "caller-cfg"),
                        }
                        with patch.dict(os.environ, resume_env, clear=True):
                            self.assertEqual(run.cmd_resume([case.directory.name]), 0)
                            self.assertEqual(gitcall.git_controls(os.environ), initial)
                    self.assertEqual(set(resumes), {case.directory.name, pr.name})
                    self.assertTrue(landers)
                    for env in (*resumes.values(), *landers):
                        self.assertEqual(gitcall.git_controls(env), initial)
                        self.assertEqual(env.get("ACME_VAR"), "kept")
                        self.assertNotIn(config.RUN_DIR_ENV, env)
                        self.assertNotIn(config.ACCOUNT_ENV, env)
                    for env in landers:
                        for key in (worker.RUN_MARKER, "GIT_DIR", "GIT_CONFIG"):
                            self.assertNotIn(key, env)
                    receipt = (case.directory / "run.json").read_text()
                    self.assertNotIn("acme.profile", receipt)
                    self.assertNotIn("acme.param", receipt)
                finally:
                    case.doCleanups()

    def test_same_process_work_after_completed_or_interrupted_delivery_keeps_caller_controls(self):
        caller = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "acme.profile",
                  "GIT_CONFIG_VALUE_0": "caller"}
        os.environ.update(caller)
        (config.ENV / f"{self.case.wt.name}.env").write_text("GIT_CONFIG_VALUE_0=project\n")
        self.prepare()
        self.assertEqual(os.environ.get("GIT_CONFIG_VALUE_0"), "caller")
        seen_in_job, calls = [], []

        def interrupt_merge(lp, *_args, **_kw):
            seen_in_job.append(run.git(lp.wt, "config", "--get", "acme.profile"))
            raise KeyboardInterrupt("cut short")

        with patch.object(deliver, "do_merge", side_effect=interrupt_merge), \
                self.assertRaises(KeyboardInterrupt):
            run.cmd_resume([self.case.directory.name])
        self.assertEqual(seen_in_job, ["project"])
        self.assertEqual(os.environ.get("GIT_CONFIG_VALUE_0"), "caller")

        def capture(argv, unit, env, *args, **kw):
            if "--lander" in argv:
                calls.append((os.environ.get("GIT_CONFIG_VALUE_0"), env.get("GIT_CONFIG_VALUE_0")))
            return os.getpid()

        with record.record(self.case.directory) as state:
            state.update(state="waiting", pid=None, process_identity=None)
        with patch.object(orch, "start_in_slice", side_effect=capture):
            self.assertEqual(run.cmd_resume([self.case.directory.name]), 0)
        self.assertTrue(record.read_state(self.case.directory)["merged"])
        self.assertEqual(calls, [("project", "caller"), ("project", "caller")])
        self.assertEqual(os.environ.get("GIT_CONFIG_VALUE_0"), "caller")

    def test_seat_excluded_git_control_stays_out_of_handoff_launches(self):
        self.case.wake.side_effect = self._launch_resume
        adapters = self.case.root / "private-adapters"
        adapters.mkdir()
        (adapters / "acme.toml").write_text('[launch]\nseat_env = ["GIT_CONFIG_GLOBAL"]\n')
        private = self.case.root / "seat.gitconfig"
        private.write_text("[acme]\nprofile = seat\n")
        os.environ[config.ADAPTER_DIR_ENV] = str(adapters)
        os.environ["GIT_CONFIG_GLOBAL"] = str(private)
        (config.ENV / f"{self.case.wt.name}.env").write_text("GIT_CONFIG_GLOBAL=/dev/null\n")
        seen = {}
        with patch.object(orch, "start_in_slice",
                          side_effect=lambda argv, _u, env, *a, **kw:
                          seen.__setitem__(argv[-2], "GIT_CONFIG_GLOBAL" in env) or os.getpid()):
            self.prepare()
            self.assertEqual(run.cmd_resume([self.case.directory.name]), 0)
        self.assertEqual(seen, {"resume": False, "--lander": False})
        self.assertEqual(os.environ.get("GIT_CONFIG_GLOBAL"), str(private))


if __name__ == "__main__":
    unittest.main(verbosity=2)
