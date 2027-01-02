"""A seat task starts only with its captured reserved plan check."""

from contextlib import chdir
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
sys.path.insert(0, str(TESTS))
from test_delivery_project_match import (
    CHECK, OTHER, SEAT, SPAWN_BG, SUITE, ProjectMatchFixture)
from agentkit import config, gate, job as jobs, orch, plan, record, run

OPTS = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
        "--no-merge": False, "--no-worktree": False, "--anyway": False, "--first": False,
        "--bg": False}


def _claim(state, **_kw):
    state.update(state="running", slot_waiting=False)
    return True


def _swap_after_capture(real_capture):
    def wrapped(*args, **kwargs):
        run_dir, taken = real_capture(*args, **kwargs)
        task = run_dir / "task.md"
        task.write_text(task.read_text().replace(CHECK, OTHER))
        return run_dir, taken
    return wrapped


class DeliveryReservedCheck(ProjectMatchFixture):
    def setUp(self):
        super().setUp()
        for name in ("announce", "announce_safely", "stop_run_tree"):
            self.stack.enter_context(patch.object(run, name))

    def _run_fresh(self, run_dir, *, env=None):
        """Drive a queued run through admission until its setup starts; return (exc, setups)."""
        wait = gate.wait_for_slot

        def admit(*args, **kwargs):
            with patch.object(gate, "claim_slot", side_effect=_claim):
                return wait(*args, **kwargs)

        with patch.dict(os.environ, env or {}), \
                patch.object(gate, "wait_for_slot", side_effect=admit), \
                patch.object(run.jobs, "forget_owner_words", side_effect=config.Error("setup")) as setup:
            with self.assertRaises(config.Error) as ended:
                run.drive(self.cfg, run_dir, dict(OPTS), run.logger(run_dir))
        return ended.exception, setup.call_count

    def test_admission_replacement_rejected_for_detached_and_resumed_children(self):
        children = []

        def start(argv, _unit, child_env, *_args, **_kw):
            children.append((argv[argv.index("run") + 1:], child_env))
            return os.getpid()

        self.stack.enter_context(patch.object(orch, "start_in_slice", side_effect=start))
        self.stack.enter_context(patch.object(run, "spawn_bg", SPAWN_BG))
        wait = gate.wait_for_slot
        four = self.write_task("four.md", self.beta, CHECK, "test -f a.txt", "test -f b.txt", SUITE)

        for mode, source, line in (("detached", self.a_md, self.a_line),
                                   ("resumed", self.a_md, self.a_line),
                                   ("detached-suite", four, self.b_line)):
            for substituted in (False, True):
                with self.subTest(mode=mode, substituted=substituted):
                    self.clear()
                    children.clear()
                    self.assertEqual(run.main([str(source), "--bg"]), 0)
                    run_dir, = record.run_dirs()
                    st = record.read_state(run_dir)
                    self.assertEqual((st["plan_line"], st["plan_check"]), (line, CHECK))
                    task = run_dir / "task.md"
                    saved = task.read_text()
                    if mode == "resumed":
                        record.save_state(run_dir, run.interrupt(st, "fixture"))
                        self.assertEqual(run.main(["resume", run_dir.name, "--bg"]), 0)

                    def admit(*args, **kwargs):
                        task.write_text(saved.replace(
                            CHECK, OTHER if substituted else f"{CHECK}  # once"))
                        with patch.object(gate, "claim_slot", side_effect=_claim):
                            return wait(*args, **kwargs)

                    argv, child_env = children[-1]
                    with patch.dict(os.environ, child_env, clear=True), \
                            patch.object(gate, "wait_for_slot", side_effect=admit) as waited, \
                            patch.object(run.jobs, "forget_owner_words", side_effect=config.Error("setup")) as setup:
                        with self.assertRaises(config.Error) as ended:
                            run.main(argv)
                    self.assertEqual((waited.call_count, setup.call_count), (1, 0 if substituted else 1))
                    if substituted:
                        self.assertIn(CHECK, str(ended.exception))
                        self.assertIn("## Done when", str(ended.exception))
                    else:
                        self.assertEqual(str(ended.exception), "setup")
                    self.assertEqual(record.read_state(run_dir)["state"], "error")

    def test_initial_preflight_enforces_reserved_check_and_unrescuable_miss(self):
        real_capture = run.capture_launch
        with patch.object(run, "capture_launch", side_effect=_swap_after_capture(real_capture)):
            with self.assertRaises(config.Error) as refused:
                run.main([str(self.a_md), "--bg"])
        self.assertIn(CHECK, str(refused.exception))
        st = record.read_state(record.run_dirs()[0])
        self.assertEqual((st["state"], st["plan_line"], st["plan_check"]), ("error", self.a_line, CHECK))

        # Three checks plus the landing suite missing at capture cannot be rescued by a later plan edit.
        self.write_plan(self.plans[0])
        four = self.write_task("four.md", self.beta, CHECK, "test -f a.txt", "test -f b.txt", SUITE)

        def rescue_after_capture(*args, **kwargs):
            result = real_capture(*args, **kwargs)
            config.plan_path(SEAT).write_text("\n".join(self.plans) + "\n")
            return result

        with patch.object(run, "capture_launch", side_effect=rescue_after_capture):
            with self.assertRaisesRegex(config.Error, "ak plan add"):
                run.main([str(four), "--bg"])
        st = record.read_state(record.run_dirs()[0])
        self.assertEqual((st["state"], st["plan_line"], st["plan_check"]), ("error", None, None))

        # judge_queued keeps read retry on temporary absence, and refuses a substituted task.
        self.write_plan(*self.plans)
        self.assertEqual(run.main([str(self.a_md), "--bg"]), 0)
        run_dir, = record.run_dirs()
        task = run_dir / "task.md"
        saved = task.read_text()
        task.unlink()
        with patch.object(run, "started_on", return_value="next-head"):
            self.assertFalse(run.judge_queued(run_dir, dict(OPTS), lambda _: None, self.cfg))
            self.assertEqual(record.read_state(run_dir)["state"], "queued")
            task.write_text(saved.replace(CHECK, OTHER))
            self.assertTrue(run.judge_queued(run_dir, dict(OPTS), lambda _: None, self.cfg))
        st = record.read_state(run_dir)
        self.assertEqual(st["state"], "error")
        self.assertIn(CHECK, st["error"])

    def test_job_run_from_another_seat_checks_preflight_and_fresh_start(self):
        config.save_session(self.cfg, "fix-web", "opus", ["opus"], {"reviewers": ["astra"]})
        self.assertEqual(run.main([str(self.a_md), str(self.o_md), "--bg"]), 0)
        job_dir, = jobs.job_dirs()
        saved = jobs.read_job(job_dir)
        step = saved["tasks"][0]
        plan.write(SEAT, [self.plans[0].replace("[ ]", "[x]") + " · done abcdef0", self.plans[1]])

        with patch.dict(os.environ, {config.SESSION_ENV: "fix-web"}), \
                patch.object(run, "capture_launch", side_effect=_swap_after_capture(run.capture_launch)):
            with self.assertRaises(config.Error) as refused:
                jobs.job_start_task(self.cfg, job_dir, step, saved["opts"], lambda _: None)
        self.assertIn(CHECK, str(refused.exception))

        for substituted in (False, True):
            with self.subTest(substituted=substituted):
                for path in record.run_dirs():
                    shutil.rmtree(path)
                with patch.dict(os.environ, {config.SESSION_ENV: "fix-web"}):
                    run_dir, _ = jobs.job_start_task(self.cfg, job_dir, step, saved["opts"], lambda _: None)
                if substituted:
                    task = run_dir / "task.md"
                    task.write_text(task.read_text().replace(CHECK, OTHER))
                exc, setups = self._run_fresh(run_dir, env={config.SESSION_ENV: "fix-web"})
                self.assertEqual(setups, 0 if substituted else 1)
                self.assertIn(CHECK if substituted else "setup", str(exc))
                self.assertEqual("relaunch: " in (run_dir / "result.md").read_text(), not substituted)

    def test_earlier_receipts_outside_seat_resumed_workspaces_and_legacy_jobs(self):
        for label, extra in (
            ("earlier", {"plan_line": self.a_line}),
            ("resumed-workspace", {"plan_line": self.a_line, "plan_check": CHECK,
                                   "worktree": str(self.alpha), "branch": "main", "base": "main",
                                   "base_sha": self.base, "rounds": 1, "round_summaries": [],
                                   "findings": "", "executor": "opus", "reviewer": "astra"}),
        ):
            with self.subTest(case=label):
                self.clear()
                run_dir = config.RUNS / label
                run_dir.mkdir()
                (run_dir / "task.md").write_text(self.o_md.read_text())
                state = {"run_id": label, "state": "queued", "slot_waiting": True,
                         "launched_session": SEAT, "repo": str(self.alpha), "scratch": False,
                         **record.process_owner(), **extra}
                record.save_state(run_dir, state)
                with patch.object(run.jobs, "forget_owner_words", side_effect=config.Error("setup")) as setup:
                    with self.assertRaisesRegex(config.Error, "^setup$"):
                        run.loop(self.cfg, run_dir, run_dir / "task.md", dict(OPTS),
                                 lambda _: None, prior=state if "worktree" in extra else None)
                self.assertEqual(setup.call_count, 1)

        # Launch outside a seat records no plan_check and runs even after edits.
        self.clear()
        with patch.dict(os.environ, {config.SESSION_ENV: ""}):
            self.assertEqual(run.main([str(self.a_md), "--bg"]), 0)
        run_dir, = record.run_dirs()
        self.assertNotIn("plan_check", record.read_state(run_dir))
        (run_dir / "task.md").write_text(self.o_md.read_text())
        self.assertEqual(self._run_fresh(run_dir, env={config.SESSION_ENV: ""})[1], 1)

        # Legacy job step without plan_line uses its pinned checkout: free match, taken refusal, no match.
        job_dir = config.JOBS / "20261203-0900-legacy"
        step = {"name": self.folder.name, "title": "folder", "state": "queued",
                "run_id": None, "task_file": str(self.folder), "repo": str(self.beta)}
        with chdir(self.alpha):
            self.clear()
            run_dir, _ = jobs.job_start_task(self.cfg, job_dir, step, dict(OPTS), lambda _: None)
            st = record.read_state(run_dir)
            self.assertEqual((st["plan_line"], st["plan_check"]), (self.b_line, CHECK))
            with self.assertRaisesRegex(config.Error, "already serves"):
                jobs.job_start_task(self.cfg, job_dir, step, dict(OPTS), lambda _: None)
            self.write_plan(self.plans[0])
            run_dir, _ = jobs.job_start_task(self.cfg, job_dir, step, dict(OPTS), lambda _: None)
            st = record.read_state(run_dir)
            self.assertIsNone(st["plan_line"])
            self.assertNotIn("plan_check", st)
            self.assertEqual(self._run_fresh(run_dir)[1], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
