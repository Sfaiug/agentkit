"""A seat's own PR under its build limit is reviewed and its size recorded (tests/test_seat_pr_under_fifty_lines.py holds the limit); inbox PRs run freely.

Offline: local git fixtures, a temporary HOME, and fake GitHub and reviewer calls.
"""

from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import (config, gate, gc, gitcall, handback, history, notify, plan, run, staffing,
                      status, turns, watch)
from agentkit import record
from fixtures.own_pr import end_runs_going

URL = "https://github.com/acme/widget/pull/7"


class OwnPrReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-own-pr-review-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_NOTIFY_SINK": "",
            "AGENTKIT_SESSION": "fix-api",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "NO_COLOR": "1"}))
        config.ensure_dirs()
        self.cfg = config.load()
        config.save_session(self.cfg, "fix-api", "opus", ["opus", "astra"])
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "old.txt").write_text("old\n")
        (self.repo / "AGENTS.md").write_text("---\nusers: none\n---\n")
        (self.repo / ".gitattributes").write_text("*.generated linguist-generated=true\n")
        self.base = self.commit()
        self.git("update-ref", "refs/remotes/origin/main", self.base)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def change(self, lines):
        (self.repo / "work.txt").write_text("work\n" * lines)
        return self.commit()

    def review(self, author="owner", seat="fix-api", background=False,
               want_review=None, launch_only=False, merge=None):
        end_runs_going()                # each call is a launch of its own
        directory = config.RUNS / f"review-{len(list(config.RUNS.iterdir()))}"
        directory.mkdir()
        head = self.git("rev-parse", "HEAD")
        info = dict(state="OPEN", title="Mend the fence", author=author,
                    baseRefName="main", headRefOid=head, body="small fix")

        def passed(lp, *_args, **_kw):
            lp.state.update(verdict="PASS", round_summaries=[{"verdict": "PASS"}])
            return "PASS"

        def merged(lp, *_args, **_kw):
            lp.state["merged"] = True
            return True

        opts = {"--review": want_review, "--review-pr": URL}

        def reviewed(directory, *_args, **_kw):
            return run.review_pr(self.cfg, directory, URL, opts, lambda _: None)

        with ExitStack() as mocks:
            mocks.enter_context(patch.dict(os.environ, {"AGENTKIT_SESSION": seat}))
            if not background:      # a background launch records its own run
                run.capture_launch(directory, {"--review-pr": URL})
            for name, value in (("pr_view", info), ("viewer_login", "owner"),
                                ("checkout_for", self.repo), ("fetch", (0, "")),
                                ("origin_default", "main"), ("collect_usage", {}),
                                ("ready_order", ["astra"]), ("post_review", True),
                                ("checks", (True, "")), ("gh_json", (info, ""))):
                mocks.enter_context(patch.object(run, name, return_value=value))
            self.made = []
            mocks.enter_context(patch.object(run, "make_worktree", side_effect=lambda *args: (
                self.made.append(args), (self.repo, "ak/pr-7"))[1]))
            mocks.enter_context(patch.object(gc, "disk_pressure", return_value=False))
            for name in ("exclude_junk", "join_session_project", "restore_review_checkout",
                         "write_result", "refused"):
                mocks.enter_context(patch.object(run, name))
            reviewer = mocks.enter_context(patch.object(run, "review", side_effect=passed))
            usage = run.collect_usage
            self.reviewer, self.usage = reviewer, usage
            mocks.enter_context(patch.object(run, "merge_own_pr", side_effect=merge or merged))
            inbox = mocks.enter_context(patch.object(watch, "ask_inbox", return_value=0))
            if background:
                mocks.enter_context(patch.object(run, "spawn_bg", return_value=0,
                                                 side_effect=None if launch_only else reviewed))
                state = run.review_pr_main(self.cfg, opts, {"--bg": True},
                                           ["--review-pr", URL, "--bg"], None)
            else:
                state = reviewed(directory)
        return state, reviewer, usage, inbox

    def test_an_own_pr_within_the_ceiling_is_reviewed_and_its_size_recorded(self):
        under = config.policy()["orchestrator_lines"] - 1
        self.change(under)   # under the seat's limit, generated files aside
        (self.repo / "output.generated").write_text("generated\n" * 1000)
        self.commit()
        firsts = []
        for background in (False, True):
            with self.subTest(background=background):
                state, reviewer, usage, _ = self.review(background=background)
                self.assertEqual(state["state"], "pass")
                self.assertTrue(state["own_pr"])
                self.assertTrue(state["merged"])
                reviewer.assert_called_once()
                self.assertEqual(usage.call_count, 2 if background else 1)
                run.history_finish(state)
                self.assertEqual(history.get(state["run_id"])["changed_lines"], under)
                firsts.append(history.get(state["run_id"])["first_review_lines"])
        # the first review records what it read; the second run reviews a PR already reviewed
        self.assertEqual(firsts, [under, None])

    def test_an_own_pr_parked_off_the_line_is_the_tick_s_to_retry(self):
        self.change(2)

        def parked(lp, *_args, **_kw):
            # the merge step's park on a red target (`roundloop.park_waiting`), before any line
            lp.state.update(state="waiting", error="origin/main itself fails: `false`",
                            waiting_on={"ref": "origin/main", "sha": self.base})
            return False

        state = self.review(merge=parked)[0]
        self.assertEqual(state["state"], "waiting")
        said = []
        watch.resume_waiting(dry_run=True, log=said.append, run=config.RUNS / state["run_id"])
        self.assertEqual(said, [f"would resume {state['run_id']} after the next merge to origin/main"])

    def test_an_own_pr_review_resumed_before_its_verdict_keeps_the_size_it_first_read(self):
        predecessor = self.change(2)
        (self.repo / "extra.txt").write_text("extra\n")
        head = self.commit()
        directory = config.RUNS / "review-interrupted"
        directory.mkdir()
        opts = {"--review": None, "--review-pr": URL, "--no-merge": True}
        run.capture_launch(directory, {"--review-pr": URL})
        info = dict(state="OPEN", title="Mend the fence", author="owner",
                    baseRefName="main", headRefOid=head, body="small fix")
        with ExitStack() as mocks:
            for name, value in (("pr_view", info), ("viewer_login", "owner"),
                                ("checkout_for", self.repo), ("origin_default", "main"),
                                ("fetch", (0, "")),
                                ("collect_usage", {}), ("ready_order", ["astra"]),
                                ("make_worktree", (self.repo, "ak/pr-7"))):
                mocks.enter_context(patch.object(run, name, return_value=value))
            mocks.enter_context(patch.object(gc, "disk_pressure", return_value=False))
            for name in ("exclude_junk", "join_session_project", "write_result"):
                mocks.enter_context(patch.object(run, name))
            mocks.enter_context(patch.object(run, "review", side_effect=turns.Exhausted("stopped")))
            for _ in range(2):
                with self.assertRaises(turns.Exhausted):
                    run.review_pr_round(self.cfg, directory, URL, opts, lambda _: None)
                # the target takes the PR's first commit while the review waits: what is left reads 1 line
                self.git("update-ref", "refs/remotes/origin/main", predecessor)
        self.assertEqual(history.get(directory.name)["first_review_lines"], 3)

    def test_files_the_target_marks_generated_after_the_merge_base_are_left_out(self):
        # the marking landed on the target on its own while the PR stayed open: the merge base
        # lacks it, the target's tip has it
        self.git("checkout", "-qb", "feature")
        attrs = "*.generated linguist-generated=true\nwork.txt linguist-generated\n"
        (self.repo / ".gitattributes").write_text(attrs)
        self.change(config.policy()["executor_lines"] + 100)
        self.git("checkout", "-q", "main")
        (self.repo / ".gitattributes").write_text(attrs)
        self.git("update-ref", "refs/remotes/origin/main", self.commit())
        self.git("checkout", "-q", "feature")
        state, reviewer, _, _ = self.review()
        self.assertEqual(state["state"], "pass")
        self.assertEqual(state["base_sha"], self.base)
        reviewer.assert_called_once()
        run.history_finish(state)
        self.assertEqual(history.get(state["run_id"])["changed_lines"], 1)     # the attribute line

    def test_an_own_pr_review_carries_the_seats_open_plan_lines(self):
        here = plan.named(self.repo)
        config.plan_path("fix-api").write_text(
            f"- [x] the gate opens · check: `test -f gate.txt` · {here} · written 2026-10-01 10:00"
            " · done 0123456789ab\n"
            f"- [ ] the fence holds · check: `test -f fence.txt` · {here} · written 2026-10-02 12:00\n"
            "- [ ] the other site loads · check: `true` · ~/code/site#0123456789ab"
            " · written 2026-10-02 12:00\n"
            "- [ ] a hand-kept note\n")
        self.change(5)
        own = Path(self.review()[0]["task"]).read_text()
        self.assertIn("## The plan this PR serves", own)
        self.assertIn("- [ ] the fence holds · check: `test -f fence.txt`", own)
        self.assertIn("- [ ] the other site loads · check: `true` · ~/code/site#", own)
        self.assertNotIn("the gate opens", own)
        self.assertNotIn("a hand-kept note", own)
        self.assertIn("An outcome on this repository that this PR claims to deliver but misses "
                      "is a finding whose proof is that line's check, run with `--run`.", own)
        theirs = Path(self.review(author="acme-friend")[0]["task"]).read_text()
        self.assertNotIn("## The plan this PR serves", theirs)

    def test_a_rename_while_the_plan_is_read_keeps_its_lines(self):
        line = plan.compose("the fence holds", "check: `test -f fence.txt`", plan.named(self.repo),
                            "2026-11-18 09:00", self.base[:12])
        plan.write("fix-api", [line])
        renamed, errors = threading.Event(), []

        def rename():       # as `ak orch rename` does, under both names' locks
            try:
                with notify.session_lock("fix-api"), notify.session_lock("fix-api-renamed"):
                    config.rename_session("fix-api", "fix-api-renamed")
            except BaseException as exc:    # noqa: BLE001 - reported below
                errors.append(exc)
            finally:
                renamed.set()

        renamer, located = threading.Thread(target=rename), plan.path

        def rename_once_located(name):
            found = located(name)
            if not renamer.is_alive() and not renamed.is_set():
                renamer.start()
                renamed.wait(1)     # under the plan's lock it waits for the read
            return found

        with patch.object(plan, "path", side_effect=rename_once_located):
            context = run.plan_context("fix-api")
        renamer.join(5)
        self.assertEqual(errors, [])
        self.assertIn(line, plan.lines("fix-api-renamed"))
        self.assertIn(line, context)

    def test_an_unreadable_plan_refuses_the_review_before_any_checkout(self):
        self.change(5)
        config.plan_path("fix-api").write_bytes(b"- [ ] \xff\xfe not text\n")
        with self.assertRaises(config.Error):
            self.review()
        self.assertEqual(self.made, [], "a checkout was made for a refused review")

    def test_another_authors_pr_and_a_review_without_a_seat_run(self):
        self.change(1000)
        for author, seat in (("other", "fix-api"), ("owner", "")):
            with self.subTest(author=author, seat=seat):
                state, reviewer, _, inbox = self.review(author, seat)
                self.assertFalse(state["own_pr"])
                reviewer.assert_called_once()
                inbox.assert_called_once()

    def test_background_own_pr_keeps_the_parent_launch_line_and_self_review_mark(self):
        self.change(40)
        for reviewer, mark in ((None, "(astra review)"), ("opus", "(opus review, self-reviewed)")):
            with self.subTest(reviewer=reviewer), redirect_stdout(io.StringIO()) as out, \
                    patch.object(run, "refuse_unready"), patch.object(staffing, "refuse_unready"):
                self.assertEqual(self.review(background=True, want_review=reviewer,
                                             launch_only=True)[0], 0)
                self.assertIn(f"launched: Review PR #7: Mend the fence {mark}", out.getvalue())
                self.reviewer.assert_not_called()

    def test_background_explicit_reviewer_is_refused_in_the_parent(self):
        self.change(40)
        with patch.object(run, "refuse_unready", side_effect=config.Error("astra cannot run here")), patch.object(staffing, "refuse_unready", side_effect=config.Error("astra cannot run here")), \
                self.assertRaisesRegex(config.Error, "astra cannot run here"):
            self.review(background=True, want_review="astra", launch_only=True)
        config.save_session(self.cfg, "fix-api", "opus", ["opus", "astra"], {"reviewers": ["astra"]})
        with self.assertRaisesRegex(config.Error, "not a reviewer"):
            self.review(background=True, want_review="opus", launch_only=True)

    def test_git_without_check_attr_source_reviews_and_records_sizes_without_changing_index(self):
        self.change(40)
        (self.repo / "output.generated").write_text("generated\n" * 1000)
        head = self.commit()
        (self.repo / ".gitattributes").write_text("*.generated -linguist-generated\n")
        self.git("add", ".gitattributes")
        index = self.repo / ".git" / "index"
        before = index.read_bytes()
        real_tool = run.tool_run

        def older_git(cmd, *args, **kwargs):
            if "check-attr" in cmd and any(arg.startswith("--source=") for arg in cmd):
                return 129, "", "error: unknown option 'source'"
            return real_tool(cmd, *args, **kwargs)

        with patch.object(gitcall, "tool_run", side_effect=older_git):
            state, reviewer, _, _ = self.review()
            self.assertEqual(state["state"], "pass")
            reviewer.assert_called_once()
            state.update(delivery_sha=head, worktree=str(self.root / "gone"))
            run.history_finish(state)
            self.assertEqual(history.get(state["run_id"])["changed_lines"], 40)
        self.assertEqual(index.read_bytes(), before)

    def test_merged_size_counts_additions_and_deletions_and_survives_collection(self):
        self.change(5)
        (self.repo / "old.txt").unlink()
        (self.repo / "output.generated").write_text("generated\n" * 1000)
        head = self.commit()
        state = dict(run_id="merged", repo=str(self.repo), worktree=str(self.root / "gone"),
                     base_sha=self.base, delivery_sha=head, merged=True, state="pass",
                     verdict="PASS", finished_at=2, round_summaries=[{"verdict": "PASS"}])
        history.start_run("merged", repo=str(self.repo), started_at=1)
        run.history_finish(state)
        self.assertEqual(history.get("merged")["changed_lines"], 6)
        history.start_run("unmerged", repo=str(self.repo), started_at=1)
        state = {**state, "run_id": "unmerged", "merged": False}
        run.history_finish(state)
        self.assertIsNone(history.get("unmerged")["changed_lines"])
        directory = config.RUNS / "unmerged"
        directory.mkdir()
        record.save_state(directory, state)
        with patch.object(handback, "start_followups"):
            handback.record_decision(directory, state, "merged by the maintainer", merged=True)
        self.assertTrue(record.read_state(directory)["merged"])
        self.assertEqual(history.get("unmerged")["changed_lines"], 6)

    def test_history_status_names_no_size_ceiling(self):
        with redirect_stdout(io.StringIO()) as out, patch.object(gate, "host_status_line"):
            status.cmd_status(["--history"])
        self.assertNotIn("size ceiling", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
