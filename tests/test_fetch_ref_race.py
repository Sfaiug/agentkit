"""agentkit: a fetch that meets another fetch on the same ref goes again, never ends a passed run.

Offline: a throwaway bare `origin` and a passed run's clone in an ignored sandbox,
with a temporary HOME. A fake `git` first on PATH answers the run's first fetches the way the
loser of two fetches racing for `refs/remotes/origin/main` hears it, and hands every other
call to the real git. The landing is the real one; the PR steps after the push are stubs.
"""

from contextlib import ExitStack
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
from fixtures.clock import Clock
from fixtures.landing import landing
from agentkit import config, deliver, gitcall, host, roundloop, run, turns
from agentkit import record

URL = "https://github.com/acme/widget/pull/7"
LOCKED = ("error: cannot lock ref 'refs/remotes/origin/main': is at 1111111 but expected 2222222\n"
          " ! 2222222..3333333  main       -> origin/main  (unable to update local ref)")
UNREACHABLE = "fatal: unable to access 'https://github.com/acme/widget/': Could not resolve host"
# another fetch holding git's lock, apostrophes in the ref name and the checkout path included
HELD = ("error: cannot lock ref 'refs/remotes/origin/acme's-fix': Unable to create "
        "'/srv/acme's repo/.git/refs/remotes/origin/acme's-fix.lock': File exists.\n\n"
        "Another git process seems to be running in this repository, e.g.\n"
        "remove the file manually to continue.\nFrom /srv/acme's repo/origin\n"
        " ! 2222222..3333333  acme's-fix -> origin/acme's-fix  (unable to update local ref)")
# beside a lost race, a stale name in the way of one ref, or a tag the fetch would clobber:
# no retry writes either
STALE = (LOCKED + "\nerror: cannot lock ref 'refs/remotes/origin/topic': "
         "'refs/remotes/origin/topic/child' exists; cannot create 'refs/remotes/origin/topic'")
CLOBBER = LOCKED + "\n ! [rejected]        v1         -> v1  (would clobber existing tag)"
ALWAYS = 10 ** 6
FAKE_GIT = """#!/bin/sh
if [ "$1" = -C ] && [ "$3" = fetch ]; then
    echo fetch >> "$FRR_FETCHES"
    if [ $(wc -l < "$FRR_FETCHES") -le "$FRR_FAILS" ]; then
        printf '%s\\n' "$FRR_ANSWER" >&2
        exit 1
    fi
fi
exec {git} "$@"
"""


class FetchRefRace(unittest.TestCase):
    def setUp(self):
        real_git = shutil.which("git")
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-fetch-ref-race-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, self.root / name.lower()))
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(FAKE_GIT.format(git=real_git))
        (bin_dir / "gh").write_text("#!/bin/sh\nexit 1\n")
        for tool in ("git", "gh"):
            (bin_dir / tool).chmod(0o755)
        self.fetches = self.root / "fetches"
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AK_RUN_ROLE": "", "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "FRR_FETCHES": str(self.fetches), "FRR_FAILS": "0", "FRR_ANSWER": "",
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}))
        stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        stack.enter_context(patch.object(run, "final_check", return_value=True))
        stack.enter_context(patch.object(run, "execute", side_effect=AssertionError("fixer")))
        stack.enter_context(patch.object(roundloop, "execute", side_effect=AssertionError("fixer")))
        stack.enter_context(patch.object(turns, "call_retrying",
                                         side_effect=AssertionError("reviewer")))
        stack.enter_context(patch.object(deliver, "rights", return_value=(None, None)))
        stack.enter_context(patch.object(deliver, "open_pr", return_value=URL))
        stack.enter_context(patch.object(deliver, "wait_checks", return_value=True))
        self.merges = stack.enter_context(patch.object(
            deliver, "do_merge", side_effect=lambda lp, url, upstream, **_kw:
            lp.state.update(merged=True) or True))
        config.ensure_dirs()
        self.lp = self.passed_run()
        # These failures belong to a parked member.
        deliver.join_line(self.lp, "origin/main", lambda: True)
        self.assertIn("line", self.lp.state["waiting_on"])

    def passed_run(self):
        """A run of a bare origin whose ak/fix-api passed review and is ready to land."""
        remote, wt = self.root / "origin.git", self.root / "fix-api"
        run.git(self.root, "init", "--bare", "--initial-branch=main", str(remote))
        run.git(self.root, "clone", str(remote), str(wt))
        run.git(wt, "config", "user.name", "fixture")
        run.git(wt, "config", "user.email", "fixture@localhost")
        (wt / "AGENTS.md").write_text("---\ntests: none\nhealth: none\n---\n")
        run.git(wt, "add", "AGENTS.md")
        for name in ("base.txt", "api.txt"):
            (wt / name).write_text(f"{name}\n")
            run.git(wt, "add", name)
            run.git(wt, "commit", "-m", name)
            if name == "base.txt":
                run.git(wt, "push", "origin", "main")
                run.git(wt, "symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
                run.git(wt, "checkout", "-b", "ak/fix-api")
        run_dir = config.RUNS / "fix-api"
        run_dir.mkdir(parents=True)
        (run_dir / "log.txt").touch()
        (run_dir / "task.md").write_text("# Fix API\n\n## Done when\n```bash\ntrue\n```\n")
        head = run.git(wt, "rev-parse", "HEAD")
        tree = run.git(wt, "rev-parse", "HEAD^{tree}")
        cfg = config.load()
        executor_provider, reviewer_provider = run.review_providers(cfg, "opus", "astra")

        def log(msg):
            with (run_dir / "log.txt").open("a") as fh:
                fh.write(f"[00:00:00] {msg}\n")

        state = {
            "run_id": run_dir.name, "title": "fix-api", "state": "running", "verdict": "PASS",
            **record.process_owner(), "started_at": time.time(),
            "review": {"executor": "opus", "executor_provider": executor_provider,
                       "reviewer": "astra", "reviewer_provider": reviewer_provider,
                       "returncode": 0, "verdict": "PASS", "done_when": True,
                       "head_sha": head, "tree_sha": tree},
            "round_summaries": [{"round": 1, "verdict": "PASS", "done_when": True,
                                 "summary": "work", "head_sha": head, "tree_sha": tree}],
            "rounds": 3, "base": "origin/main", "target": "origin/main",
            "base_sha": run.git(wt, "rev-parse", "origin/main^{commit}"),
            "branch": "ak/fix-api", "worktree": str(wt), "repo": str(wt), "executor": "opus",
            "reviewer": "astra", "merge_method": "squash", "merged": False,
            "merge_failed": False, "merge_note": None, "findings": "",
        }
        record.save_state(run_dir, state)
        return run.Loop(cfg, run_dir, state, {}, log, wt, "body", ["true"], "context")

    def land(self, fails, answer):
        """Land the run while its first `fails` fetches answer `answer`."""
        self.fetches.unlink(missing_ok=True)
        os.environ.update(FRR_FAILS=str(fails), FRR_ANSWER=answer)
        return landing(self.lp)

    def attempts(self):
        return len(self.fetches.read_text().splitlines())

    def test_a_fetch_that_lost_the_ref_lock_twice_goes_again_and_the_run_merges(self):
        self.assertTrue(self.land(2, HELD))
        self.merges.assert_called_once()
        self.assertTrue(self.lp.state["merged"])
        self.assertIsNone(self.lp.state["merge_note"])
        self.assertFalse(self.lp.state["merge_failed"])
        self.assertGreater(self.attempts(), 2)

    def test_other_fetch_failures_leave_the_passed_member_waiting(self):
        for answer in (UNREACHABLE, STALE, CLOBBER):
            with self.subTest(answer=answer):
                with self.assertRaises(config.Error) as error:
                    self.land(ALWAYS, answer)
                self.assertEqual(self.attempts(), 1)
                self.assertIn(answer, str(error.exception))
                self.assertEqual(self.lp.state["state"], "waiting")
                self.assertEqual(self.lp.state["verdict"], "PASS")
                self.assertFalse(self.lp.state["merge_failed"])
        self.merges.assert_not_called()

    def test_a_prompt_refused_on_the_last_retry_is_not_the_previous_ref_lock(self):
        elapsed, attempts = [], []
        clock = Clock(elapsed.append)
        clock.monotonic = lambda: sum(elapsed)

        def fetching(cmd, timeout, **_kw):
            attempts.append(timeout)
            if len(attempts) == 1:
                elapsed.append(timeout - 1)
                return subprocess.CompletedProcess(cmd, 1, "", LOCKED)
            if len(attempts) == 2:
                elapsed.append(timeout)
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 128, "",
                                               "fatal: could not read Username: terminal prompts disabled")

        with patch.object(gitcall, "time", clock), patch.object(gitcall, "run_capped", fetching):
            with self.assertRaises(gitcall.Stopped):
                gitcall.fetch(self.root, "origin", check=True)
        self.assertEqual(attempts, [gitcall.TOOL_CAP, 1, 1])

    def test_direct_integration_rechecks_origin_before_each_kind_of_fetch_retry(self):
        real, url = gitcall.run_capped, run.git(self.lp.wt, "remote", "get-url", "origin")
        for failure in ("lock", "timeout"):
            attempts = []
            def change(cmd, timeout, **kwargs):
                if cmd[3:4] != ["fetch"]:
                    return real(cmd, timeout, **kwargs)
                self.assertFalse(attempts)
                attempts.append(cmd)
                # Even a replacement with the same URL invalidates the first advertisement.
                run.git(self.lp.wt, "remote", "set-url", "origin", url)
                if failure == "timeout":
                    raise subprocess.TimeoutExpired(cmd, timeout)
                return subprocess.CompletedProcess(cmd, 1, "", LOCKED)
            with self.subTest(failure=failure), patch.object(gitcall, "run_capped", change), \
                    patch.object(gitcall, "time", Clock(lambda _: None)):
                self.assertFalse(roundloop.integrate(self.lp, "origin/main"))
                self.assertEqual((len(attempts), "origin changed" in self.lp.state["merge_note"]), (1, True))

    def test_a_config_written_anew_under_the_same_origin_voids_the_answer_not_the_delivery(self):
        real, url = gitcall.run_capped, run.git(self.lp.wt, "remote", "get-url", "origin")
        for since, at, times, to in (
                ("", "ls-remote", 1, url), ("", "fetch", 1, url), ("", "var", 1, url), ("", "ls-remote", 99, url),
                ("fetch", "ls-remote", 1, url), ("ls-remote", "var", 1, url),      # once those timed out
                ("ls-remote", "var", 1, url + "/../b"), ("ls-remote", "var", 3, url + "/../b")):
            ran, wrote, lands = [""], [], not since and times == 1
            def rewriting(cmd, timeout, **kwargs):
                ran.extend(cmd[3:4])
                if since == ran[-1] and to == url:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                done = real(cmd, timeout, **kwargs)
                if since in ran[:-1] and at == ran[-1] and len(wrote) < times:
                    wrote.append(run.git(self.lp.wt, "remote", "set-url", "origin", to))
                return done
            with self.subTest(since=since, at=at, times=times), patch.object(gitcall, "run_capped", rewriting):
                self.assertEqual((roundloop.integrate(self.lp, "origin/main"), ran.count(since)), (lands, 1))
                self.assertTrue(wrote and (lands or "origin changed" in self.lp.state["merge_note"]))
            run.git(self.lp.wt, "remote", "set-url", "origin", url)

    def test_a_ref_lock_outlasting_the_git_limit_is_reported_not_retried_forever(self):
        # gitcall's clock moves only by its own pauses and what each fetch takes, never by host
        # load: the first fetch leaves half a second of the limit, the second is stopped at it,
        # then one retry with that same budget.
        passed, took, capped = [], gitcall.TOOL_CAP - 0.5, gitcall.run_capped
        clock = Clock(passed.append)
        clock.monotonic = lambda: sum(passed)

        def fetching(cmd, timeout, **popen):
            if cmd[3:4] == ["fetch"]:
                passed.append(min(took, timeout))
                if timeout < took:
                    raise subprocess.TimeoutExpired(cmd, timeout)     # as run_capped stops it
            return capped(cmd, timeout, **popen)

        with patch.object(gitcall, "time", clock), \
                patch.object(gitcall, "run_capped", side_effect=fetching) as calls:
            with self.assertRaises(config.Error) as error:
                self.land(ALWAYS, LOCKED)
        allowed = [call.kwargs["timeout"] for call in calls.call_args_list
                   if call.args[0][3:4] == ["fetch"]]
        self.assertEqual(allowed, [gitcall.TOOL_CAP, 0.5, 0.5])
        self.assertIn("cannot lock ref 'refs/remotes/origin/main'", str(error.exception))
        self.assertEqual(self.lp.state["state"], "waiting")
        self.assertEqual(self.lp.state["verdict"], "PASS")
        self.assertFalse(self.lp.state["merge_failed"])
        self.merges.assert_not_called()


if __name__ == "__main__":
    unittest.main()
