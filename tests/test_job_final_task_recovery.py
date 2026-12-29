"""A job whose launcher died after its last task ended, before it wrote the job's own ending, is
finished by the tick or a resume by hand: its wait ends and its seat hears it once."""

from contextlib import redirect_stdout
import io, os, threading, unittest
from unittest.mock import patch

import test_audit_recover_interrupted_runs as audit
from agentkit import config, job as jobs, record, stop, watch


class FinalTask(unittest.TestCase):
    script, finish_children = audit.InterruptedRuns.script, audit.InterruptedRuns.finish_children
    dead_job, placements = audit.InterruptedRuns.dead_job, audit.InterruptedRuns.placements

    def finish(self, ending, code, said, by_hand):
        audit.InterruptedRuns.setUp(self)
        config.save_session(self.cfg, "owner", self.executor, [self.executor, self.reviewer])
        self.seats.append({"name": "owner"})
        job_dir = self.dead_job("20260101-0000-fix-api", cwd=os.getcwd())
        job = jobs.read_job(job_dir)
        started, placement = self.placements()
        with placement, patch.object(jobs, "job_start_task", side_effect=AssertionError), \
                patch.dict(os.environ, {config.JOB_DIR_ENV: str(job_dir)}), \
                redirect_stdout(io.StringIO()):
            jobs.job_settle(self.cfg, job_dir, job, job["tasks"][0], None, ending, print,
                            threading.Lock())
            verdict = jobs.read_job(job_dir)["tasks"][0]["verdict_line"]      # `print` above lost it
            (job_dir / "log.txt").write_text(f"12:00:00 my {verdict}\n")      # another task's
            if code is None:
                return stop.stop_job(job_dir, False, why="stopped") and self.said(job_dir, verdict)
            if not by_hand:
                watch.resume_dead_jobs()
            for _ in range(2):      # the second finds it finished
                self.assertEqual(jobs.cmd_job_resume([job_dir.name]), code)
                watch.resume_dead_jobs()
        self.assertEqual(len(started), 0 if by_hand else 1)
        self.assertTrue(watch.wait_fact({"kind": "job", "on": job_dir.name})[0])
        self.assertEqual([said in call.args[1] for call in self.typed.call_args_list], [True])
        self.said(job_dir, verdict)

    def said(self, job_dir, verdict):
        rows = [row.partition(" ")[2] for row in (job_dir / "log.txt").read_text().splitlines()]
        self.assertEqual(rows.count(verdict), 1)

    def test_the_tick_finishes_it(self):
        self.finish({"merged": True}, 0, "all 1 tasks finished", by_hand=False)

    def test_a_stop_says_it_too(self):
        self.finish({"merged": True}, None, "", by_hand=True)

    def test_a_resume_by_hand_finishes_a_failed_one(self):
        self.finish({"state": "fail"}, 1, "1 task(s) need you", by_hand=True)

    def test_a_write_only_log_does_not_block_finishing(self):
        audit.InterruptedRuns.setUp(self)
        job_dir = self.dead_job("20260101-0001-write-only", cwd=os.getcwd())
        task = {"name": "a.md", "state": "merged", "verdict_line": "a.md: PASS, merged"}
        log = job_dir / "log.txt"
        with redirect_stdout(io.StringIO()):
            jobs.job_logger(job_dir)(task["verdict_line"])
            log.chmod(0o200)
            self.addCleanup(lambda: log.exists() and log.chmod(0o600))
            self.assertEqual(jobs.run_job_loop(self.cfg, job_dir,
                                               {"job_id": job_dir.name, "tasks": [task]}), 0)
        self.assertTrue(jobs.read_job(job_dir).get("finished_at"))

    def test_a_multiline_task_name_is_not_mistaken_for_its_verdict(self):
        audit.InterruptedRuns.setUp(self)
        job_dir = self.dead_job("20260101-0002-multiline", cwd=os.getcwd())
        verdict = "fix\napi.md: PASS, passed"
        (job_dir / "log.txt").write_text("12:00:00 fix\napi.md start: 20260101-0002-fix-api\n")
        job = {"job_id": job_dir.name, "tasks": [
            {"name": "fix\napi.md", "state": "passed", "verdict_line": verdict}]}
        with redirect_stdout(io.StringIO()):
            jobs.say_verdicts(job_dir, job, jobs.job_logger(job_dir))
            jobs.say_verdicts(job_dir, job, jobs.job_logger(job_dir))
        text = (job_dir / "log.txt").read_text()
        self.assertEqual(text.count(verdict), 1)

    def test_a_parallel_save_or_missing_verdict_line_still_says_the_verdict(self):
        audit.InterruptedRuns.setUp(self)
        job_dir = self.dead_job("20260101-0003-parallel", cwd=os.getcwd())
        a = {"name": "a.md", "state": "running", "run_id": "run-a"}
        b = {"name": "b.md", "state": "running", "run_id": "run-b"}
        job = {"job_id": job_dir.name, "tasks": [a, b]}
        jobs.save_job(job_dir, job)
        run_dir = config.RUNS / "run-a"
        run_dir.mkdir(parents=True)
        run_state = {"run_id": "run-a", "job_id": job_dir.name, "state": "blocked",
                     "verdict": "BLOCKED", "error": "missing schema"}
        record.save_state(run_dir, run_state)
        log, lock, real_verdict = jobs.job_logger(job_dir), threading.Lock(), jobs.job_verdict_line

        def interleave(task, state=None):
            if task["name"] == "a.md":
                jobs.job_settle(self.cfg, job_dir, job, b, None, {"merged": True}, log, lock)
                raise KeyboardInterrupt
            return real_verdict(task, state)

        with redirect_stdout(io.StringIO()), patch.object(jobs, "job_verdict_line", interleave):
            with self.assertRaises(KeyboardInterrupt):
                jobs.job_ladder(self.cfg, job_dir, job, a, run_dir, run_state, 1, log, lock)
        # a stayed running on disk until verdict_line was ready, so stop marks and logs it
        self.assertEqual(jobs.read_job(job_dir)["tasks"][0]["state"], "running")
        with redirect_stdout(io.StringIO()):
            stop.stop_job(job_dir, False, why="stopped")
        self.assertIn("a.md: stopped", (job_dir / "log.txt").read_text())

        # and a receipt already saved terminal without verdict_line recovers it from its run
        bare_dir = self.dead_job("20260101-0004-bare", cwd=os.getcwd())
        jobs.save_job(bare_dir, {"job_id": bare_dir.name, "tasks": [
            {"name": "a.md", "state": "blocked", "run_id": "run-a"}]})
        with redirect_stdout(io.StringIO()):
            stop.stop_job(bare_dir, False, why="stopped")
        self.assertIn("a.md: BLOCKED: missing schema", (bare_dir / "log.txt").read_text())


if __name__ == "__main__":
    unittest.main()
