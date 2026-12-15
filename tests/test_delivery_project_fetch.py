"""Independent project rule fetches overlap while shared Git stores stay serial.

Offline: real local Git repositories in a temporary HOME, synchronized with barriers and events.
"""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import subprocess
import threading
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, host, orch


class ProjectFetch(Sandbox):
    def setUp(self):
        super().setUp()
        config.CODE.mkdir(parents=True, exist_ok=True)
        self._seq = 0

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", "-C", str(cwd), "-c", "user.name=Acme", "-c", "user.email=acme@example.com", *args],
            check=True, capture_output=True, text=True).stdout.strip()

    def make_repo(self, name, checkout=None):
        upstream = self.root / "remotes" / f"{name}-{self._seq}"
        self._seq += 1
        upstream.parent.mkdir(parents=True, exist_ok=True)
        self.git(self.root, "init", "-q", "-b", "main", str(upstream))
        (upstream / "AGENTS.md").write_text(f"# {name}\n\n{name} rule one.\n")
        self.git(upstream, "add", "AGENTS.md")
        self.git(upstream, "commit", "-qm", "initial rules")
        target = config.CODE / name if checkout is None else Path(checkout)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.git(self.root, "clone", "-q", str(upstream), str(target))
        return upstream, target

    def push_rule(self, upstream, text, *, branch=None):
        if branch:
            self.git(upstream, "checkout", "-qb", branch)
        (upstream / "AGENTS.md").write_text(text)
        self.git(upstream, "commit", "-qam", f"update {branch or 'main'}")

    def seat(self, name, repo):
        config.save_session(self.cfg, name, "opus", ["astra"], {"cwd": str(repo), "repo": str(repo)})

    @contextmanager
    def cpus(self, count):
        with ExitStack() as stack:
            stack.enter_context(patch.object(host, "cpu_count", return_value=count))
            if hasattr(os, "sched_getaffinity"):
                stack.enter_context(patch.object(os, "sched_getaffinity", return_value=set(range(count))))
            yield

    def test_independent_stores_overlap_and_shared_worktree_and_aliases_stay_serial(self):
        up_s, shared = self.make_repo("acme-shared")
        wt, symlink = self.root / "b-shared-wt", self.root / "c-shared-link"
        self.git(shared, "worktree", "add", "-q", "-b", "side", str(wt))
        symlink.symlink_to(shared)
        (self.root / "pad").mkdir()
        dotdot = self.root / "pad" / ".." / "code" / "acme-shared"
        up_1, same_1 = self.make_repo("acme", self.root / "d-one/acme")
        up_2, same_2 = self.make_repo("acme", self.root / "e-two/acme")
        self.push_rule(up_s, "Shared two.\n")
        self.push_rule(up_1, "One release.\n", branch="release")
        self.push_rule(up_2, "Two two.\n")
        for name, path in (("s-main", shared), ("s-wt", wt), ("s-link", symlink),
                           ("s-dotdot", dotdot), ("s-one", same_1), ("s-two", same_2)):
            self.seat(name, path)

        shared_paths = sorted((shared, wt, symlink, dotdot))
        barrier, lock, real_fetch = threading.Barrier(3, timeout=5), threading.Lock(), orch.fetch_project
        shared_active, shared_peak, shared_order = 0, 0, []

        def traced(repo):
            nonlocal shared_active, shared_peak
            if repo in shared_paths:
                with lock:
                    shared_active += 1
                    shared_peak = max(shared_peak, shared_active)
                    shared_order.append(repo)
                try:
                    if repo == shared_paths[0]:
                        barrier.wait()
                    return real_fetch(repo)
                finally:
                    with lock:
                        shared_active -= 1
            barrier.wait()
            return real_fetch(repo)

        caller = threading.current_thread()
        class CallerSet(set):
            def add(inner, item):
                self.assertIs(threading.current_thread(), caller)
                super().add(item)

        keep = self.root / "already-fetched"
        fetched = CallerSet([keep])
        with self.cpus(16), patch.object(orch, "fetch_project", side_effect=traced):
            orch.fetch_projects(fetched)
        self.assertEqual((shared_peak, shared_order), (1, shared_paths))
        self.assertEqual(fetched, {keep, shared, wt, symlink, dotdot, same_1, same_2})
        for seat_name, text in (("s-main", "Shared two."), ("s-wt", "Shared two."),
                                ("s-link", "Shared two."), ("s-one", "One release."), ("s-two", "Two two.")):
            self.assertIn(text, config.seat_rulebook(seat_name))

    def test_failures_ungrouped_serial_sorted_errors_and_inherited_git_env(self):
        up_other, other = self.make_repo("acme-other", self.root / "outside/acme-other")
        self.push_rule(up_other, "Other two.\n")
        other_before = self.git(other, "rev-parse", "refs/remotes/origin/main")
        up_bad, bad_remote = self.make_repo("a-bad-remote", self.root / "a-bad-remote")
        up_bad.rename(up_bad.with_name("removed"))
        hub_up, hub = self.make_repo("b-hub", self.root / "b-hub")
        self.push_rule(hub_up, "Hub two.\n")
        hub_before = self.git(hub, "rev-parse", "refs/remotes/origin/main")
        child, gone = hub / "c-gone-git", self.root / "d-missing"
        child.mkdir()
        up_1, ok_1 = self.make_repo("y-ok", self.root / "y-ok")
        up_2, ok_2 = self.make_repo("z-ok", self.root / "z-ok")
        self.push_rule(up_1, "Ok one.\n")
        self.push_rule(up_2, "Ok two.\n")
        for name, path in (("s-bad", bad_remote), ("s-child", child), ("s-gone", gone),
                           ("s-y", ok_1), ("s-z", ok_2)):
            self.seat(name, path)

        lock, active, ungrouped_active, real_fetch = threading.Lock(), 0, [], orch.fetch_project

        def traced(repo):
            nonlocal active
            with lock:
                active += 1
                if repo in (child, gone):
                    ungrouped_active.append(active)
            try:
                return real_fetch(repo)
            finally:
                with lock:
                    active -= 1

        keep, fetched = self.root / "caller-entry", {self.root / "caller-entry"}
        env = {"GIT_DIR": str(other / ".git"), "GIT_COMMON_DIR": str(other / ".git"),
               "GIT_WORK_TREE": str(other)}
        with self.cpus(16), patch.dict(os.environ, env), \
                patch.object(orch, "fetch_project", side_effect=traced), \
                self.assertRaises(config.Error) as raised:
            orch.fetch_projects(fetched)
        names = ("a-bad-remote", "c-gone-git", "d-missing")
        self.assertEqual([next((n for n in names if n in m), "") for m in str(raised.exception).split("; ")],
                         list(names))
        self.assertEqual((ungrouped_active, fetched), ([1, 1], {keep, ok_1, ok_2}))
        self.assertIn("Ok two.", config.seat_rulebook("s-z"))
        self.assertEqual(self.git(other, "rev-parse", "refs/remotes/origin/main"), other_before)
        self.assertEqual(self.git(hub, "rev-parse", "refs/remotes/origin/main"), hub_before)

    def test_single_checkout_single_cpu_and_pool_failure_fall_back_serially(self):
        _, repo_a = self.make_repo("acme-a")
        no_pool = patch.object(orch, "ThreadPoolExecutor", side_effect=AssertionError("pool"))
        with self.cpus(16), no_pool:
            fetched = set()
            orch.fetch_projects(fetched)
        self.assertEqual(fetched, {repo_a})

        _, repo_b = self.make_repo("acme-b")
        _, repo_c = self.make_repo("acme-c")
        real_pool = orch.ThreadPoolExecutor
        class HalfPool(real_pool):
            calls = 0
            def submit(self, fn, *args, **kwargs):
                self.calls += 1
                if self.calls > 1:
                    raise RuntimeError("can't start new thread")
                return super().submit(fn, *args, **kwargs)

        for cpus, pool_patch in ((1, no_pool),
                                 (16, patch.object(orch, "ThreadPoolExecutor", side_effect=RuntimeError("no thread"))),
                                 (16, patch.object(orch, "ThreadPoolExecutor", HalfPool))):
            before = set(threading.enumerate())
            with self.cpus(cpus), pool_patch:
                fetched = set()
                orch.fetch_projects(fetched)
            self.assertEqual(fetched, {repo_a, repo_b, repo_c})
            self.assertFalse([t for t in set(threading.enumerate()) - before if t.is_alive()])

    def test_overlap_is_bounded_on_many_repositories(self):
        repos = [self.make_repo(f"acme-{i}")[1] for i in range(6)]
        cap, barrier, lock = 3, threading.Barrier(3, timeout=5), threading.Lock()
        entered = active = peak = 0
        seen_workers, real_fetch, real_pool = [], orch.fetch_project, orch.ThreadPoolExecutor

        def make_pool(*args, **kwargs):
            seen_workers.append(kwargs.get("max_workers", args[0] if args else None))
            return real_pool(*args, **kwargs)

        def traced(repo):
            nonlocal entered, active, peak
            with lock:
                entered, active = entered + 1, active + 1
                peak, wait_here = max(peak, active), entered <= cap
            try:
                if wait_here:
                    barrier.wait()
                return real_fetch(repo)
            finally:
                with lock:
                    active -= 1

        before = set(threading.enumerate())
        with self.cpus(9), patch.object(orch, "ThreadPoolExecutor", side_effect=make_pool), \
                patch.object(orch, "fetch_project", side_effect=traced):
            fetched = set()
            orch.fetch_projects(fetched)
        self.assertEqual((seen_workers, peak, fetched), ([cap], cap, set(repos)))
        self.assertFalse([t for t in set(threading.enumerate()) - before if t.is_alive()])


if __name__ == "__main__":
    unittest.main(verbosity=2)
