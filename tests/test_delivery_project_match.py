"""Admission reserves an open plan outcome in the task's own repository."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import box, config, gate, gitcall, handback, job as jobs, plan, record, run

SEAT = "fix-api"
CHECK = "test -f api.txt"
OTHER = "test -f web.txt"
SUITE = "test -f suite.txt"


def compose(what, project, check=CHECK, when="2026-12-03 09:00"):
    return plan.compose(what, f"check: `{check}`", project, when, None)


class DeliveryProjectMatch(LiveRuns):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            config.SESSION_ENV: SEAT, config.RUN_DIR_ENV: "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "4"}))
        self.stack.enter_context(patch.object(box, "check"))
        self.stack.enter_context(patch.object(gate, "seat_full", return_value=None))
        self.stack.enter_context(patch.object(run, "spawn_bg", return_value=0))
        self.stack.enter_context(patch.object(run, "preset_models", return_value=("opus", "astra")))
        self.stack.enter_context(patch.object(run, "redress_seat"))
        self.stack.enter_context(patch.object(handback, "redress_seat"))
        self.stack.enter_context(patch.object(jobs, "spawn_job_bg", return_value=0))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))

        self.alpha = self.make_repo("alpha")
        self.beta = self.make_repo("beta")
        self.cfg = config.load()
        config.save_session(self.cfg, SEAT, "opus", ["opus"],
                            {"cwd": str(self.root), "reviewers": ["astra"]})

    def make_repo(self, name, tests="none"):
        repo = config.CODE / name
        self.git(self.root, "clone", "-q", self.repo, repo)
        (repo / "AGENTS.md").write_text(f"---\ntests: {tests}\nhealth: none\nusers: none\n---\n")
        self.git(repo, "add", "AGENTS.md")
        self.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Rules")
        self.git(repo, "update-ref", config.RULES_REF, "HEAD")
        return repo

    def write_plan(self, *lines):
        config.plan_path(SEAT).write_text("\n".join(lines) + "\n")
        return [plan.link(plan.LINE.match(text)) for text in lines]

    def write_task(self, name, repo, *checks, folder=None, title=None):
        path = (folder or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        front = f"---\nrepo: {repo}\n---\n" if repo is not None else ""
        body = "\n".join(checks or (CHECK,))
        path.write_text(f"{front}# {title or path.stem}\n\n## Goal\nShip it.\n\n"
                        f"## Done when\n```bash\n{body}\n```\n")
        return path

    def clear_receipts(self):
        for root in (config.RUNS, config.JOBS):
            if not root.exists():
                continue
            for child in list(root.iterdir()):
                if child.is_dir():
                    for item in sorted(child.rglob("*"), reverse=True):
                        item.unlink() if item.is_file() or item.is_symlink() else item.rmdir()
                    child.rmdir()

    def active_run(self, name, plan_line, repo):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        record.save_state(directory, {
            "run_id": name, "state": "running", "launched_session": SEAT,
            "plan_line": plan_line, "repo": str(repo), **record.process_owner()})
        return directory

    def only_run(self):
        dirs = record.run_dirs()
        self.assertEqual(len(dirs), 1, dirs)
        return dirs[0], record.read_state(dirs[0])

    def only_job(self):
        dirs = jobs.job_dirs()
        self.assertEqual(len(dirs), 1, dirs)
        return dirs[0], jobs.read_job(dirs[0])

    def test_single_and_job_choose_betas_outcome_even_when_alpha_comes_first(self):
        alpha_line, beta_line = self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Beta works", plan.named(self.beta)),
        )
        beta_task = self.write_task("beta.md", self.beta)
        alpha_task = self.write_task("alpha.md", self.alpha)

        with chdir(self.alpha):
            self.assertEqual(run.main([str(beta_task), "--bg"]), 0)
        _, state = self.only_run()
        self.assertEqual((state["plan_line"], state["repo"]), (beta_line, str(self.beta)))

        self.clear_receipts()
        with chdir(self.alpha):
            self.assertEqual(run.main([str(beta_task), str(alpha_task), "--in-order", "--bg"]), 0)
        _, receipt = self.only_job()
        self.assertEqual([(step["plan_line"], step["repo"]) for step in receipt["tasks"]],
                         [(beta_line, str(self.beta)), (alpha_line, str(self.alpha))])

        # A task filed under ~/.agentkit/tasks/beta/ resolves Beta without a repo: header.
        self.clear_receipts()
        folder_task = self.write_task("folder.md", None, folder=config.HOME / "tasks" / "beta")
        with chdir(self.alpha):
            self.assertEqual(run.main([str(folder_task), "--bg"]), 0)
        _, state = self.only_run()
        self.assertEqual((state["plan_line"], state["repo"]), (beta_line, str(self.beta)))

    def test_refuses_beta_when_only_alpha_matches_or_only_alpha_is_free(self):
        self.write_plan(compose("Alpha works", plan.named(self.alpha)))
        alpha_task = self.write_task("alpha.md", self.alpha)
        beta_task = self.write_task("beta.md", self.beta)

        with self.assertRaisesRegex(config.Error, "ak plan add"):
            run.main([str(beta_task), "--bg"])
        self.assertEqual(record.run_dirs(), [])

        with self.assertRaisesRegex(config.Error, "ak plan add"):
            run.main([str(alpha_task), str(beta_task), "--in-order", "--bg"])
        self.assertEqual(jobs.job_dirs(), [])

        # Even with a fourth check that is the repo's landing suite, preflight refuses Beta.
        gamma = self.make_repo("gamma", tests=SUITE)
        gamma_four = self.write_task("gamma-four.md", gamma, CHECK, "test -f a.txt",
                                     "test -f b.txt", SUITE)
        with self.assertRaisesRegex(config.Error, "ak plan add"):
            run.main([str(gamma_four), "--bg"])
        _, state = self.only_run()
        self.assertEqual(state["state"], "error")
        self.assertIn("ak plan add", state["error"])
        self.clear_receipts()

        # Alpha free, Beta taken by an active run: single launch and job both refuse Beta.
        _, beta_line = self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Beta works", plan.named(self.beta)),
        )
        self.active_run("beta-holder", beta_line, self.beta)
        with self.assertRaisesRegex(config.Error, "already serves"):
            run.main([str(beta_task), "--bg"])
        self.assertEqual([d.name for d in record.run_dirs()], ["beta-holder"])
        with self.assertRaisesRegex(config.Error, "already serves"):
            run.main([str(alpha_task), str(beta_task), "--in-order", "--bg"])
        self.assertEqual(jobs.job_dirs(), [])

        # Two Beta tasks in one job cannot spill the second onto Alpha's free line.
        self.clear_receipts()
        beta_two = self.write_task("beta-two.md", self.beta)
        with self.assertRaisesRegex(config.Error, "already serves"):
            run.main([str(beta_task), str(beta_two), "--parallel", "2", "--bg"])
        self.assertEqual(jobs.job_dirs(), [])

    def test_final_claim_under_lock_uses_the_task_source_read_there(self):
        _, beta_line = self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Beta works", plan.named(self.beta)),
        )
        changing = self.write_task("changing.md", self.alpha)
        alpha_other = self.write_task("alpha-other.md", self.alpha, OTHER)

        # Single launch: task switches from Alpha to Beta before capture_launch reads it.
        check_queue = run.check_seat_queue

        def switch_to_beta(count):
            self.write_task("changing.md", self.beta)
            return check_queue(count)

        with patch.object(run, "check_seat_queue", side_effect=switch_to_beta):
            self.assertEqual(run.main([str(changing), "--bg"]), 0)
        directory, state = self.only_run()
        self.assertEqual((state["plan_line"], state["repo"]), (beta_line, str(self.beta)))
        self.assertIn(f"repo: {self.beta}", (directory / "task.md").read_text())

        # Single launch: rewritten to Beta when Beta is already taken refuses under the lock.
        self.write_task("changing.md", self.alpha)
        with patch.object(run, "check_seat_queue", side_effect=switch_to_beta):
            with self.assertRaisesRegex(config.Error, "already serves"):
                run.main([str(changing), "--bg"])
        self.assertEqual(len(record.run_dirs()), 1)

        # Single launch: rewritten to Beta when only Alpha has a line refuses under the lock.
        self.clear_receipts()
        self.write_plan(compose("Alpha works", plan.named(self.alpha)))
        self.write_task("changing.md", self.alpha)
        with patch.object(run, "check_seat_queue", side_effect=switch_to_beta):
            with self.assertRaisesRegex(config.Error, "ak plan add"):
                run.main([str(changing), "--bg"])
        self.assertEqual(record.run_dirs(), [])

        # Job launch: task switches from Alpha to Beta before job_create reads job_source.
        self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Beta works", plan.named(self.beta)),
            compose("Alpha other", plan.named(self.alpha), OTHER),
        )
        self.write_task("changing.md", self.alpha)
        real_create = jobs.job_create

        def switch_before_job(*args, **kwargs):
            self.write_task("changing.md", self.beta)
            return real_create(*args, **kwargs)

        with patch.object(jobs, "job_create", side_effect=switch_before_job):
            self.assertEqual(run.main([str(changing), str(alpha_other), "--in-order", "--bg"]), 0)
        _, receipt = self.only_job()
        self.assertEqual((receipt["tasks"][0]["plan_line"], receipt["tasks"][0]["repo"]),
                         (beta_line, str(self.beta)))

        # Job launch: rewritten to Beta when Beta is already taken refuses under the lock.
        self.write_task("changing.md", self.alpha)
        with patch.object(jobs, "job_create", side_effect=switch_before_job):
            with self.assertRaisesRegex(config.Error, "already serves"):
                run.main([str(changing), str(alpha_other), "--in-order", "--bg"])
        self.assertEqual(len(jobs.job_dirs()), 1)

        # Job launch: rewritten to Beta when only Alpha has a line refuses under the lock.
        self.clear_receipts()
        self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Alpha other", plan.named(self.alpha), OTHER),
        )
        self.write_task("changing.md", self.alpha)
        with patch.object(jobs, "job_create", side_effect=switch_before_job):
            with self.assertRaisesRegex(config.Error, "ak plan add"):
                run.main([str(changing), str(alpha_other), "--in-order", "--bg"])
        self.assertEqual(jobs.job_dirs(), [])

        # Pre-existing run_dir in capture_launch resolves via run_dir/task.md + original task_file.
        self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Beta works", plan.named(self.beta)),
        )
        orig = self.write_task("copied.md", None, folder=config.HOME / "tasks" / "beta")
        existing = config.RUNS / "premade"
        existing.mkdir(parents=True)
        (existing / "task.md").write_text(orig.read_text())
        with chdir(self.alpha):
            run.capture_launch(existing, {}, cfg=self.cfg, task_file=orig)
        self.assertEqual(record.read_state(existing)["plan_line"], beta_line)

    def test_scratch_keeps_command_only_lookup_while_failed_checkout_refuses(self):
        alpha_line, alpha_other = self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Alpha other", plan.named(self.alpha), OTHER),
        )
        scratch_one = self.write_task("scratch-one.md", "none")
        scratch_two = self.write_task("scratch-two.md", "none", OTHER)

        self.assertEqual(run.main([str(scratch_one), "--bg"]), 0)
        _, state = self.only_run()
        self.assertEqual((state["plan_line"], state["repo"], state["scratch"]),
                         (alpha_line, None, True))

        self.clear_receipts()
        self.assertEqual(run.main([str(scratch_one), str(scratch_two), "--parallel", "2", "--bg"]), 0)
        _, receipt = self.only_job()
        self.assertEqual([(step["plan_line"], step["repo"]) for step in receipt["tasks"]],
                         [(alpha_line, None), (alpha_other, None)])

        # Failed checkout lookups must not fall back to a scratch claim.
        self.clear_receipts()
        missing = self.write_task("missing.md", self.root / "not-a-repo")
        loop = self.root / "loop"
        loop.symlink_to(loop)
        cyclic = self.write_task("cyclic.md", loop)
        for bad in (missing, cyclic):
            with self.subTest(bad=bad.name):
                with self.assertRaises(config.Error):
                    run.main([str(bad), "--bg"])
                with self.assertRaises(config.Error):
                    run.main([str(bad), str(scratch_two), "--parallel", "2", "--bg"])
                self.assertEqual((record.run_dirs(), jobs.job_dirs()), ([], []))

        # A timed-out git rev-parse during cwd discovery also refuses without a scratch claim.
        cwd_task = self.write_task("cwd.md", None)
        real_tool_run = run.tool_run

        def timeout_toplevel(cmd, *args, **kwargs):
            if cmd[:2] == ["git", "rev-parse"] and "--show-toplevel" in cmd:
                return None, "", "timed out"
            return real_tool_run(cmd, *args, **kwargs)

        with chdir(self.root), patch.object(run, "tool_run", side_effect=timeout_toplevel):
            with self.assertRaises(gitcall.Stopped):
                run.main([str(cwd_task), "--bg"])
            with self.assertRaises(gitcall.Stopped):
                run.main([str(cwd_task), str(scratch_two), "--parallel", "2", "--bg"])
            with self.assertRaises(gitcall.Stopped):
                run.capture_launch(None, {}, cfg=self.cfg, task_file=cwd_task)
        self.assertEqual((record.run_dirs(), jobs.job_dirs()), ([], []))

    def test_saved_reservations_stand_as_recorded_by_plan_link(self):
        # A previous run's reservation stays held even when its checkout is gone.
        _, beta_line = self.write_plan(
            compose("Alpha works", plan.named(self.alpha)),
            compose("Beta works", plan.named(self.beta)),
        )
        gone = self.root / "deleted-checkout"
        prior = self.active_run("prior", beta_line, gone)
        self.write_task("task.md", gone, folder=prior)
        beta_task = self.write_task("beta.md", self.beta)
        seen_paths = []
        real_task_repo = run.task_repo

        def record_lookup(meta, task_path, task_file=None):
            seen_paths.append(Path(task_path).name)
            return real_task_repo(meta, task_path, task_file)

        with patch.object(run, "task_repo", side_effect=record_lookup):
            with self.assertRaisesRegex(config.Error, "already serves"):
                run.main([str(beta_task), "--bg"])
        self.assertEqual(set(seen_paths), {"beta.md"})

        # Two repositories cannot both reserve the same bare legacy plan line.
        self.clear_receipts()
        legacy_line, = self.write_plan(compose("Legacy works", "acme"))
        alpha_task = self.write_task("alpha.md", self.alpha)
        self.assertEqual(run.main([str(alpha_task), "--bg"]), 0)
        self.assertEqual(self.only_run()[1]["plan_line"], legacy_line)
        with self.assertRaisesRegex(config.Error, "already serves"):
            run.main([str(beta_task), "--bg"])

        # Indistinguishable plan.links share the same exclusion key.
        self.clear_receipts()
        shared_alpha, shared_beta = self.write_plan(
            compose("Same outcome", plan.named(self.alpha), when="2026-12-03 09:00"),
            compose("Same outcome", plan.named(self.beta), when="2026-12-03 09:00"),
        )
        self.assertEqual(shared_alpha, shared_beta)
        self.assertEqual(run.main([str(alpha_task), "--bg"]), 0)
        self.assertEqual(self.only_run()[1]["plan_line"], shared_alpha)
        with self.assertRaisesRegex(config.Error, "already serves"):
            run.main([str(beta_task), "--bg"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
