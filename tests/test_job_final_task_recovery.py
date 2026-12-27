"""A job whose launcher died after its last task ended, before it wrote the job's own ending, is
finished by the tick or a resume by hand: its wait ends and its seat hears it once."""

from contextlib import redirect_stdout
import io, os, threading, unittest
from unittest.mock import patch

import test_audit_recover_interrupted_runs as audit
from agentkit import config, job as jobs, stop, watch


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


if __name__ == "__main__":
    unittest.main()
