"""A live update whose install.sh failed is retried by the next tick until it passes.

The fast-forward already moved HEAD to origin's main, so the tick has nothing to move: it runs
install.sh again for the code checked out, origin answering or not, says the failure once, and
says the pass.  An update running meanwhile holds the lock, so the tick leaves the install to it.

Offline throughout: origin is a throwaway bare repository, ~/agentkit is its clone under a
temporary HOME, and install.sh is a fake committed there that fails when `broken` sat beside the
clone as it started, and waits while `hold` does.  The real ~/agentkit and its origin are never
read or written here.
"""

from contextlib import ExitStack
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, update

INSTALL = """#!/bin/sh
[ "$1" != --prepare ] || exit 0
d="$(dirname "$0")/.."
[ ! -e "$d/broken" ] || failed=1
echo installed >>"$d/installs"
while [ -e "$d/hold" ]; do sleep 0.01; done
[ -z "$failed" ] || { echo broken; exit 3; }
"""


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True,
                          text=True, timeout=60).stdout.strip()


class GoLiveRetriesInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-go-live-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}))
        stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        config.ensure_dirs()
        self.origin, self.seed, self.clone = (self.root / "origin.git", self.root / "seed",
                                              self.root / "agentkit")
        stack.enter_context(patch.object(config, "REPO", self.clone))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
                       check=True, timeout=60)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.seed)],
                       check=True, capture_output=True, timeout=60)
        git(self.seed, "symbolic-ref", "HEAD", "refs/heads/main")
        (self.seed / "install.sh").write_text(INSTALL)
        (self.seed / "install.sh").chmod(0o755)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "first")
        git(self.seed, "push", "-q", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)],
                       check=True, capture_output=True, timeout=60)
        # a host that may not push: the tick's push of `live` goes nowhere
        git(self.clone, "remote", "set-url", "--push", "origin", str(self.root / "gone.git"))
        (self.seed / "notes").write_text("second\n")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "second")
        git(self.seed, "push", "-q", "origin", "main")
        self.new = git(self.seed, "rev-parse", "HEAD")

    def installs(self):
        path = self.root / "installs"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def tick(self):
        """One tick's go_live: what it logged, and the commands it ran."""
        said = []
        with patch.object(update.subprocess, "run", wraps=subprocess.run) as ran:
            update.go_live(said.append)
        return said, [call.args[0] for call in ran.call_args_list]

    def test_a_failed_install_is_retried_without_a_pull_until_it_passes(self):
        (self.root / "broken").write_text("")
        said, _ = self.tick()
        self.assertEqual(said[0], f"WARN agentkit did not go live at {self.new[:12]}:")
        self.assertIn("  broken", said)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.new)
        self.assertEqual(self.installs(), 1)
        said, ran = self.tick()                  # retried, not said again, nothing moved
        self.assertEqual(said, [])
        self.assertEqual(self.installs(), 2)
        self.assertFalse([cmd for cmd in ran if "merge" in cmd], ran)
        (self.root / "broken").unlink()
        git(self.clone, "remote", "set-url", "origin", str(self.root / "gone.git"))
        said, ran = self.tick()                  # offline, retried still; the pass says so
        self.assertEqual(said, [f"agentkit is live at {self.new[:12]}"])
        self.assertEqual(self.installs(), 3)
        self.assertFalse([cmd for cmd in ran if "merge" in cmd], ran)
        self.assertEqual(self.tick()[0], [])     # passed: no further install
        self.assertEqual(self.installs(), 3)

    def test_an_update_running_meanwhile_cannot_clear_the_retry(self):
        # A failed install still owes a retry after the tick that found it running.
        (self.root / "broken").touch()
        (self.root / "hold").touch()
        first = threading.Thread(target=update.update_agentkit)
        first.start()
        while self.installs() < 1:
            time.sleep(0.01)
        try:
            self.assertEqual(self.tick()[0], [])
        finally:
            (self.root / "hold").unlink()
            first.join()
        self.assertEqual(self.installs(), 1)
        (self.root / "broken").unlink()
        self.tick()
        self.assertEqual(self.installs(), 2)

    def test_a_concurrent_fetch_race_recovers_within_the_same_pass(self):
        git(self.origin, "update-ref", "refs/heads/live", self.new)
        hook = self.root / "parallel"
        hook.write_text(
            '#!/bin/sh\nset -eu\n'
            'if mkdir "$HOME/once" 2>/dev/null; then\n'
            ' (\n'
            '  unset GIT_DIR GIT_COMMON_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_OBJECT_DIRECTORY\n'
            f'  GIT_CONFIG_GLOBAL=/dev/null git -C "{self.clone}" fetch -q origin main </dev/null\n'
            ' )\n'
            'fi\n'
            'exec "$@"\n')
        hook.chmod(0o755)
        settings = self.root / ".gitconfig"
        settings.write_text(f"[uploadpack]\n    packObjectsHook = {hook}\n")
        real, codes, said = update._git, [], []

        def observe(*args, **kw):
            result = real(*args, **kw)
            if args[:1] == ("fetch",):
                codes.append(result[0])
            return result

        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(settings)}), \
                patch.object(update, "_git", side_effect=observe):
            update.go_live(said.append)
            self.assertTrue((self.root / "once").is_dir())
            self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.new)
            self.assertEqual(
                git(self.clone, "show-ref", "--verify", "--hash", "refs/remotes/origin/live"),
                self.new)
            self.assertEqual(self.installs(), 1)
            self.assertEqual(said, [f"agentkit is live at {self.new[:12]}"])
            self.assertEqual(codes, [1, 0])
            update.go_live(said.append)         # healthy fetch runs once
            self.assertEqual(codes, [1, 0, 0])

    def test_a_failed_fetch_retries_only_with_remaining_budget_and_succeeding_retry(self):
        previous = git(self.clone, "rev-parse", "HEAD")
        real = update._git
        cases = (
            ("unchanged", False, True, 0, False),
            ("second failure", True, False, 1, False),
            ("second failure keeps pending install", True, False, 1, True),
            ("budget exhausted", True, True, update.FETCH_CAP, False),
            ("recovered within budget", True, True, update.FETCH_CAP / 2, False),
        )
        for name, moved, recovered, delay, pending in cases:
            with self.subTest(name):
                git(self.clone, "update-ref", "refs/remotes/origin/main", previous)
                (self.root / "installs").unlink(missing_ok=True)
                marker = config.STATE / update.PENDING
                marker.touch() if pending else marker.unlink(missing_ok=True)
                calls, clock = [], [100.0]

                def observe(*args, **kw):
                    if args[:1] == ("fetch",):
                        calls.append(kw.get("timeout", update.FETCH_CAP))
                        if len(calls) == 1:
                            if moved:
                                git(self.clone, "fetch", "-q", "origin", "main")
                            clock[0] += delay
                            return 1, ""
                        if not recovered:
                            return 1, ""
                    return real(*args, **kw)

                with patch.object(update, "_git", side_effect=observe), \
                        patch.object(update.time, "monotonic", side_effect=lambda: clock[0]):
                    update.go_live(lambda _: None)
                retry = moved and delay < update.FETCH_CAP
                installed = retry and recovered
                self.assertEqual(git(self.clone, "rev-parse", "HEAD"),
                                 self.new if installed else previous)
                self.assertEqual(self.installs(), int(installed or pending))
                self.assertEqual(len(calls), 1 + retry)
                self.assertTrue(all(0 < cap <= update.FETCH_CAP for cap in calls), calls)
                if retry:
                    self.assertLessEqual(calls[1], update.FETCH_CAP - delay)

    def test_missing_ambiguous_or_unreadable_tracking_ref_never_retries(self):
        previous = git(self.clone, "rev-parse", "HEAD")
        loose = self.clone / ".git" / "refs" / "remotes" / "origin" / "main"
        real_git, real_run = update._git, update.subprocess.run
        # Fetch `self.new` into objects only (by URL), leaving refs/remotes/origin/main at previous.
        git(self.clone, "fetch", "-q", str(self.origin), "main")

        def reset():
            loose.unlink(missing_ok=True)
            git(self.clone, "update-ref", "refs/remotes/origin/main", previous)
            for extra in ("refs/heads/origin/main", "refs/heads/refs/remotes/origin/main"):
                subprocess.run(["git", "-C", str(self.clone), "update-ref", "-d", extra],
                               capture_output=True, timeout=60)

        def case(name, setup, during, *, warn_after=False):
            with self.subTest(name):
                reset()
                setup()
                fetches, reads = [], [0]

                def observe_git(*args, **kw):
                    if args[:1] == ("fetch",):
                        fetches.append(args)
                        during()
                        return 1, ""
                    return real_git(*args, **kw)

                def observe_run(cmd, *args, **kw):
                    proc = real_run(cmd, *args, **kw)
                    if warn_after and "show-ref" in cmd:
                        reads[0] += 1
                        if reads[0] == 2:
                            return subprocess.CompletedProcess(cmd, 0, proc.stdout, "warning: noisy\n")
                    return proc

                with patch.object(update, "_git", side_effect=observe_git), \
                        patch.object(update.subprocess, "run", side_effect=observe_run), \
                        patch.object(update.time, "monotonic", return_value=100.0):
                    update.go_live(lambda _: None)
                self.assertEqual(len(fetches), 1)
                self.assertEqual(git(self.clone, "rev-parse", "HEAD"), previous)
                self.assertEqual(self.installs(), 0)

        case("missing before",
             lambda: git(self.clone, "update-ref", "-d", "refs/remotes/origin/main"),
             lambda: git(self.clone, "update-ref", "refs/remotes/origin/main", self.new))
        case("missing after",
             lambda: None,
             lambda: git(self.clone, "update-ref", "-d", "refs/remotes/origin/main"))
        case("ambiguous local branch",
             lambda: git(self.clone, "update-ref", "refs/heads/origin/main", previous),
             lambda: git(self.clone, "update-ref", "refs/heads/origin/main", self.new))
        case("ambiguous full-path branch",
             lambda: (git(self.clone, "update-ref", "-d", "refs/remotes/origin/main"),
                      git(self.clone, "update-ref", "refs/heads/refs/remotes/origin/main", previous)),
             lambda: git(self.clone, "update-ref", "refs/heads/refs/remotes/origin/main", self.new))
        case("corrupt ref after",
             lambda: None,
             lambda: loose.write_text("broken\n"))
        case("dangling oid after",
             lambda: None,
             lambda: loose.write_text("f" * 40 + "\n"))
        case("dangling symref after",
             lambda: None,
             lambda: loose.write_text("ref: refs/remotes/origin/missing\n"))
        case("stderr warning after",
             lambda: None,
             lambda: git(self.clone, "update-ref", "refs/remotes/origin/main", self.new),
             warn_after=True)

    def test_a_local_branch_named_origin_main_is_never_installed_after_a_retry(self):
        git(self.clone, "checkout", "-qb", "origin/main")
        (self.clone / "notes").write_text("unpublished\n")
        git(self.clone, "add", "notes")
        git(self.clone, "commit", "-qm", "local only")
        local = git(self.clone, "rev-parse", "HEAD")
        git(self.clone, "checkout", "-q", "main")
        git(self.origin, "update-ref", "refs/heads/live", self.new)
        lock = self.clone / ".git" / "refs" / "remotes" / "origin" / "live.lock"
        lock.touch()
        real, codes = update._git, []

        def observe(*args, **kw):
            result = real(*args, **kw)
            if args[:1] == ("fetch",):
                codes.append(result[0])
                lock.unlink(missing_ok=True)
            return result

        with patch.object(update, "_git", side_effect=observe), \
                patch.object(update, "may_push", return_value=False):
            update.go_live(lambda _: None)
        self.assertEqual(codes, [1, 0])
        self.assertNotEqual(local, self.new)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.new)
        self.assertEqual(self.installs(), 1)

    def test_the_tracking_ref_probe_never_triggers_a_lazy_fetch_in_a_partial_clone(self):
        git(self.clone, "config", "remote.origin.promisor", "true")
        git(self.clone, "config", "remote.origin.partialclonefilter", "blob:none")
        git(self.origin, "config", "uploadpack.allowFilter", "true")
        (self.clone / ".git" / "refs" / "remotes" / "origin" / "main").write_text(self.new + "\n")
        trace = self.root / "trace"
        with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}), \
                patch.object(update, "may_push", return_value=False), \
                patch.object(update, "live_tick") as tick, patch.object(update, "_move"):
            update.go_live(lambda _: None)
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        fetches = [e["argv"] for e in events if e.get("event") == "start" and "fetch" in e["argv"]]
        self.assertTrue(tick.call_args.args[2])
        self.assertEqual(len(fetches), 1, fetches)

    def test_git_diagnostics_do_not_hide_origin_main_outside_retry_evidence(self):
        (self.root / "broken").touch()
        real, passes = subprocess.run, []

        def observe(cmd, *args, **kw):
            if "fetch" in cmd and "--prune" in cmd:
                proc = real(cmd, *args, **kw)
                passes.append(proc.returncode)
                if len(passes) == 1:
                    update.go_live(lambda _: None)        # queued wake during failing install
                return proc
            if passes and "show-ref" in cmd and cmd[-1] == "refs/remotes/origin/main":
                kw = {**kw, "env": {**kw["env"], "GIT_TRACE": "1"}}
            return real(cmd, *args, **kw)

        with patch.object(update, "may_push", return_value=False), \
                patch.object(subprocess, "run", side_effect=observe):
            update.go_live(lambda _: None)
        self.assertEqual((passes, self.installs()), ([0, 0], 1))
        with patch.dict(os.environ, {"GIT_TRACE": "1"}):
            self.assertEqual(update.owed_live(time.time())[0], self.new)


if __name__ == "__main__":
    unittest.main()
