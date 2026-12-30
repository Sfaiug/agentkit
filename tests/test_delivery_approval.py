"""A review's history row keeps the commit it reviewed and when ak first stood behind its PASS,
and its run the first such moment and commit, never moved by a later review.

The moment is taken once the reviewer exited 0 with a PASS ak weighed, on checks that did not
fail, the commit it was given verified and still in the checkout, clean, a PR's too: before waiting for
chosen tests or running another author's suite, and kept where they turn it to
FAIL.  A review whose PASS never stood has none; each review keeps its own.  In-process
`roundloop.review` on a hand-built loop (as in test_deferred_checks.py), its reviewer and tests
faked, ak's clock counting reads.
"""

from contextlib import ExitStack, closing, contextmanager
from functools import partial
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock
from fixtures.hand_in import submitting
from agentkit import (activity, beside_review, config, gitcall, history, menu, record, round_tests,
                      roundloop, run, status)

PASS = (0, "VERDICT: PASS", None, False)
FAIL = (0, "VERDICT: FAIL\n## Findings\n- api.py:1 - wrong answer - breaks callers", None, False)


class Ticks(Clock):
    """ak's clock as roundloop reads it: each read one second after the last."""

    def __init__(self):
        super().__init__(time.sleep)
        self.now = 0

    def time(self):
        self.now += 1
        return self.now


class Loop:
    """What `roundloop.review` reads of a run's loop, on a checkout one commit past its base."""

    def __init__(self, root):
        self.cfg = {"models": {name: {"harness": "test", "model": name, "effort": "high",
                                      "provider": provider}
                               for name, provider in (("executor", "acme"), ("reviewer", "beta"))},
                    "providers": {"acme": {}, "beta": {}}}
        self.run_dir = self.round_dir = root / "fix-api"
        self.run_dir.mkdir()
        self.wt = root / "workspace"
        self.wt.mkdir()
        run.git(self.wt, "init", "-b", "main")
        run.git(self.wt, "config", "user.name", "fixture")
        run.git(self.wt, "config", "user.email", "fixture@localhost")
        run.git(self.wt, "commit", "--allow-empty", "-m", "base")
        self.base_sha = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "api.py").write_text("answer = 41\n")
        run.git(self.wt, "add", "api.py")
        run.git(self.wt, "commit", "-m", "change")
        self.validation = run.commit_identity(self.wt)
        self.body, self.cmds, self.once, self.every = "# Fix the API", ["true"], [], []
        self.scratch, self.base, self.upstream = False, "main", "origin/main"
        self.state = {"run_id": "fix-api", "round_summaries": [], "executor": "executor",
                      "reviewer": "reviewer"}
        self.rnd, self.reviewer, self.executor, self.review_sid = 1, "reviewer", "executor", None
        self.artifacts, self.turn_limit, self.done_when_limit = set(), 1, 60

    def save(self):
        pass

    write = save

    def log(self, _message):
        pass

    def role(self, name):
        return name

    def dir(self, name):
        return self.round_dir / name


class Approving(unittest.TestCase):
    """A loop to review in a temporary HOME whose history keeps its run, `fix-api`."""

    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix=".ak-test-approval-", dir=REPO))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": ""}))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, root / name.lower()))
        self.clock = stack.enter_context(patch.object(roundloop, "time", Ticks()))
        self.lp = Loop(root)
        self.head = self.lp.validation["head_sha"]
        history.start_run("fix-api", repo="acme")
        self.tested = []    # the moment each run of tests behind a PASS began

    def behind(self, passed):
        def ran(*_args):
            self.tested.append(self.clock.time())
            return passed, "$ sh suite.sh\n[exit 1]"
        return ran

    def review(self, answer, ok=True, chosen=None, passed=True, record=True):
        """The review's verdict and its history row's (approved_at, reviewed_head_sha)."""
        with patch.object(roundloop.turns, "call_retrying", side_effect=submitting(answer)), \
                patch.object(round_tests, "chosen", return_value=chosen), \
                patch.object(roundloop, "chosen_tests", side_effect=self.behind(passed)), \
                patch.object(roundloop, "verify_work", side_effect=self.behind(passed)):
            verdict = roundloop.review(self.lp, "Fixed it", ok, "$ true\n[exit 0]", record=record)
        row = history.reviews()["fix-api"][-1]
        self.assertEqual(row["verdict"], verdict)
        return verdict, row["approved_at"], row["reviewed_head_sha"]

    def first(self, run_id="fix-api"):
        """The run's first approval: (first_approved_at, first_approved_head)."""
        with closing(history._connect(readonly=True)) as db:
            return db.execute("SELECT first_approved_at, first_approved_head FROM runs "
                              "WHERE run_id = ?", (run_id,)).fetchone()


class DeliveryApproval(Approving):
    def test_only_the_joins_wait_for_tests_on_this_review(self):
        lp, check, joins = self.lp, beside_review.check, []
        began = self.clock.now = time.time()
        lp.state.update(state="running", base_proof="owed", slot_started_at=began, **record.process_owner())
        lp.save = lambda: roundloop.Loop.write(lp)
        lp.save()

        def reviewing():
            task = menu.task_projection(record.read_state(lp.run_dir), began + 420, lp.run_dir)
            self.assertEqual((task, task.reason), ((1, "moving"), "reviewing"))

        def reviewer(*_args, **_kw):
            reviewing()
            # A retry after the speculative checks finish renews the slot on disk only.
            with record.record(lp.run_dir) as state:
                state.update(slot_started_at=began + 200, queued_at=began + 180,
                             transient_wait=dict(pid=state["pid"], since=began + 60,
                                                 until=began + 180, reason="retry"))
            return PASS

        def join(name, finish, discard=False):
            joins.append(name)
            state = record.read_state(lp.run_dir)
            self.assertEqual(state["step"], "reviewer")
            now = began + 420
            task = menu.task_projection(state, now, lp.run_dir)
            self.assertEqual((task, task.since), ((1, "waiting"), began + 300))
            self.assertEqual(status._activity(lp.run_dir, state, now), ("waiting", "waiting for tests 2m"))
            retry = dict(pid=state["pid"], since=began + 360, until=now + 300, reason="retry")
            task = menu.task_projection(dict(state, transient_wait=retry), now, lp.run_dir)
            self.assertEqual((task.reason, task.age), ("waiting to retry", "1m"))
            for changed in (dict(slot_started_at=began), dict(started_at=began),
                            dict(run_id="other"), dict(finished_at=now)):
                self.assertEqual(menu.task_projection(state | changed, now, lp.run_dir), (1, "moving"))
            return finish(discard)

        @contextmanager
        def observed(name, *args, **kwargs):
            with check(name, *args, **kwargs) as start:
                yield lambda: partial(join, name, start())

        with patch.object(beside_review, "check", observed), patch.object(activity, "time") as clock:
            clock.time.return_value = began + 300
            self.assertEqual(self.review(reviewer, chosen=("sh suite.sh", ["a.py"]))[0], "PASS")
        self.assertEqual(joins, ["base-proof", "chosen", "own"])
        reviewing()
        self.assertEqual(activity.current(lp.run_dir), [])

    def test_a_failed_join_and_a_broken_display_leave_the_verdict_to_the_worker(self):
        lp = self.lp
        lp.state.update(state="running", step="reviewer", **record.process_owner())
        record.save_state(lp.run_dir, lp.state)
        chosen = "sh suite.sh", ["a.py"]
        with patch.object(activity, "scope", side_effect=OSError):
            self.assertEqual(self.review(PASS, chosen=chosen, passed=False)[0], "FAIL")
        with patch.object(activity, "scope", side_effect=gitcall.Stopped), self.assertRaises(gitcall.Stopped):
            self.review(PASS, chosen=chosen)

        def stopped(*_args):
            raise record.StopRequested

        with patch.object(self, "behind", return_value=stopped), self.assertRaises(record.StopRequested):
            self.review(PASS, chosen=chosen)
        self.assertEqual(activity.current(lp.run_dir), [])

    def test_a_pass_keeps_its_approval_even_if_the_tests_turn_it(self):
        pr = {"review_pr": "https://github.com/acme/api/pull/7", "head_sha": self.head}
        kept = None
        for state, chosen, passed, verdict in (({}, None, True, "PASS"),
                                               ({}, ("sh suite.sh", ["a.py"]), True, "PASS"),
                                               ({}, ("sh suite.sh", ["a.py"]), False, "FAIL"),
                                               (pr, None, False, "FAIL")):
            with self.subTest(state=state, chosen=chosen, passed=passed):
                self.lp.state.update(state)
                self.tested.clear()
                found, approved_at, head = self.review(PASS, chosen=chosen, passed=passed)
                self.assertEqual((found, head), (verdict, self.head))
                self.assertIsNotNone(approved_at)
                self.assertEqual(len(self.tested), bool(chosen or state))
                if state:
                    self.assertLess(approved_at, self.tested[0])
                kept = kept or approved_at      # the first, whatever a later review becomes
                self.assertEqual(self.first(), (kept, self.head))

    def test_a_pass_that_never_stood_is_never_approved(self):
        def moved(*_args, **_kw):
            (self.lp.wt / "api.py").write_text("answer = 42\n")     # the checkout under review
            return PASS

        capped = roundloop.prompts.capped

        def switching(lp, diff):    # another commit checked out once the change is read
            run.git(self.lp.wt, "commit", "--allow-empty", "-m", "between")
            return capped(lp, diff)

        def back(*_args, **_kw):    # and the reviewed one again before the reviewer looks
            run.git(self.lp.wt, "reset", "--hard", self.head)
            return PASS

        for answer, ok, diffed in ((FAIL, True, capped), ((1, *PASS[1:]), True, capped),
                                   (PASS, False, capped), (moved, True, capped),
                                   (back, True, switching)):
            with self.subTest(answer=answer, ok=ok), \
                    patch.object(roundloop.prompts, "capped", side_effect=diffed):
                run.git(self.lp.wt, "checkout", "--", "api.py")
                self.tested.clear()
                self.assertEqual(self.review(answer, ok=ok, chosen=("sh suite.sh", ["a.py"])),
                                 ("FAIL", None, self.head))
                if not ok:
                    self.assertEqual(self.tested, [])
        self.assertEqual(self.first(), (None, None))

    def test_a_pr_whose_checkout_changed_under_its_review_passes_unapproved(self):
        armed = []      # what befalls the checkout as the approval reads its files
        capped, git_out = roundloop.prompts.capped, gitcall.git_out

        def nothing():
            pass

        def edit():
            (self.lp.wt / "api.py").write_text("answer = 42\n")     # tracked, in the checkout

        def stage():    # an edit staged, its file put back as it was
            edit()
            run.git(self.lp.wt, "add", "api.py")
            (self.lp.wt / "api.py").write_text("answer = 41\n")

        def replace():
            run.git(self.lp.wt, "commit", "--allow-empty", "-m", "replaced")

        def stop():
            raise gitcall.Stopped("git diff did not answer in time")

        def replacing(lp, diff):    # a new HEAD once the pinned change is read
            replace()
            return capped(lp, diff)

        def read(repo, *args, **kw):
            if armed and args == ("diff", "--quiet", self.head):
                armed.pop()()
            return git_out(repo, *args, **kw)

        self.lp.state.update(review_pr="https://github.com/acme/api/pull/7", head_sha=self.head)
        del self.lp.validation      # a PR's loop verifies nothing before its review
        self.lp.cmds = []
        for during, diffed, reading, verdict in ((edit, capped, (), "PASS"),
                                                 (stage, capped, (), "PASS"),
                                                 (nothing, replacing, (), "PASS"),
                                                 (nothing, capped, (replace,), "FAIL"),
                                                 (nothing, capped, (stop,), "PASS")):
            def answer(*_args, **_kw):
                during()
                armed.extend(reading)
                return PASS

            with self.subTest(during=during, diffed=diffed, reading=reading), \
                    patch.object(roundloop.prompts, "capped", side_effect=diffed), \
                    patch.object(gitcall, "git_out", side_effect=read):
                run.git(self.lp.wt, "reset", "--hard", self.head)
                self.assertEqual(self.review(answer), (verdict, None, self.head))
                self.assertEqual(armed, [])
        self.assertEqual(self.first(), (None, None))

    def test_a_scratch_review_has_no_commit_to_approve(self):
        self.lp.scratch, self.lp.validation = True, {}
        self.assertEqual(self.review(PASS), ("PASS", None, None))
        self.assertEqual(self.first(), (None, None))

    def test_each_review_in_one_round_keeps_its_own_approval(self):
        first = self.review(PASS)
        second = self.review(PASS, record=False)
        self.assertEqual([found for found, _, _ in (first, second)], ["PASS", "PASS"])
        self.assertLess(first[1], second[1])
        self.assertEqual(len(history.reviews()["fix-api"]), 2)


if __name__ == "__main__":
    unittest.main()
