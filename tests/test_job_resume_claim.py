"""Of every resume that found a job's launcher dead -- by hand, in the background or the tick's
-- one takes the job over: each claims it only while the receipt names the launcher it read, so
a later one never writes over the owner nor starts again a task the owner started; it claims
the receipt as it then stands, and a stop between the read and the claim stands.  A launcher that
died starting a task leaves that task the run whose first receipt it wrote, never a second one.

Offline: `InterruptedRuns`' throwaway HOME, fake adapters, dead job and fake placement.  A
resume by hand is a forked process held at `box.check`, after its read and before its claim,
until the test lets it go, and ended there by its cleanup otherwise; a task's start is
`job.job_start_task`, written down and ended there.
"""

from contextlib import redirect_stdout
import io
import os
import time
import unittest
from unittest.mock import patch

import test_audit_recover_interrupted_runs as audit
from agentkit import box, config, job as jobs, record, run, watch


class ResumeClaim(unittest.TestCase):
    script, finish_children = audit.InterruptedRuns.script, audit.InterruptedRuns.finish_children
    dead_job, placements = audit.InterruptedRuns.dead_job, audit.InterruptedRuns.placements

    def setUp(self):
        audit.InterruptedRuns.setUp(self)
        self.addCleanup(os.chdir, os.getcwd())   # a resume goes to the job's launch directory
        self.releases = {}   # each held resume's pid: the one writer of the pipe it waits on

    def job(self, name):
        config.save_session(self.cfg, "owner", self.executor, [self.executor, self.reviewer])
        task = self.root / "a.md"
        task.write_text(self.task)
        return self.dead_job(name, tasks=[{"name": "a.md", "title": "A", "after": [],
                                           "state": "queued", "run_id": None,
                                           "task_file": str(task)}])

    def resume(self, job_dir):
        """`ak run resume <job>` in a process of its own, returned once it has read the receipt:
        its pid, which `finish` lets go on to its claim."""
        ready, held = os.pipe()
        go, release = os.pipe()
        pid = os.fork()
        if pid == 0:
            code = 70
            try:
                # the test holds its only writer, so a test that ends first ends it at `meet`
                for writer in (release, *self.releases.values()):
                    os.close(writer)
                def started(_cfg, _job_dir, task, *_rest):
                    with (self.root / "starts").open("a") as starts:
                        starts.write(f"{os.getpid()} {task['name']}\n")
                    os._exit(0)

                def meet():
                    os.write(held, b".")
                    if not os.read(go, 1):
                        os._exit(70)

                with patch.object(box, "check", side_effect=meet), \
                        patch.object(jobs, "job_start_task", side_effect=started), \
                        redirect_stdout(io.StringIO()):
                    code = jobs.cmd_job_resume([job_dir.name])
            except config.Error:
                code = 2
            finally:
                os._exit(code)
        os.close(held)
        os.close(go)
        self.releases[pid] = release
        self.addCleanup(lambda: pid in self.releases and self.finish(pid, go=False))
        self.assertEqual(os.read(ready, 1), b".")
        os.close(ready)
        return pid

    def finish(self, pid, go=True):
        release = self.releases.pop(pid)
        if go:
            os.write(release, b".")
        os.close(release)
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])

    def starts(self):
        path = self.root / "starts"
        return path.read_text().splitlines() if path.exists() else []

    def test_two_resumes_by_hand_start_the_task_once(self):
        job_dir = self.job("20261215-1500-twice")
        first, second = self.resume(job_dir), self.resume(job_dir)
        self.assertEqual(self.finish(first), 0)
        self.assertEqual(self.starts(), [f"{first} a.md"])
        # the second read the same dead launcher; the first has since started a.md
        self.assertEqual(self.finish(second), 2)
        self.assertEqual(self.starts(), [f"{first} a.md"])
        job = jobs.read_job(job_dir)
        self.assertEqual(job["pid"], first)
        self.assertEqual([(task["name"], task["state"]) for task in job["tasks"]],
                         [("a.md", "running")])

    def test_a_resume_by_hand_stands_down_for_the_ticks_relaunch(self):
        job_dir = self.job("20261215-1500-ticked")
        by_hand = self.resume(job_dir)
        started, placement = self.placements()
        said = []
        # one in the background reads it too, and the tick relaunches it after that read
        with placement, patch.object(box, "check",
                                     side_effect=lambda: watch.resume_dead_jobs(log=said.append)), \
                redirect_stdout(io.StringIO()), self.assertRaises(config.Error) as refused:
            jobs.cmd_job_resume([job_dir.name, "--bg"])
        self.assertIn("was taken over since this resume read it", str(refused.exception))
        self.assertEqual(self.finish(by_hand), 2)
        self.assertEqual(self.starts(), [])
        self.assertEqual(len(started), 1)
        job = jobs.read_job(job_dir)
        self.assertEqual(job["pid"], os.getpid())   # the child the tick started
        self.assertEqual(len(job["relaunches"]), 1)
        self.assertEqual([(task["name"], task["state"], task["run_id"]) for task in job["tasks"]],
                         [("a.md", "queued", None)])

    def test_a_resume_by_hand_says_the_end_a_job_came_to_since_its_read_delivered_or_not(self):
        def end():
            job = jobs.read_job(job_dir)
            job["tasks"][0]["state"], job["finished_at"] = "merged", time.time()
            jobs.save_job(job_dir, job)

        for launcher in ("gone", "delivering"):
            job_dir, said = self.job(f"20261215-1500-{launcher}"), io.StringIO()
            with self.subTest(launcher=launcher), redirect_stdout(said), \
                    patch.object(box, "check", side_effect=end), \
                    patch.object(record, "process_active", return_value=launcher != "gone"):
                self.assertEqual(jobs.cmd_job_resume([job_dir.name]), 0)
                self.assertEqual(said.getvalue(), f"job {job_dir.name}: 1 merged (already finished)\n")

    def test_a_resume_by_hand_claims_the_receipt_as_it_stands(self):
        job_dir = self.job("20261215-1500-last-save")
        jobs.save_job(job_dir, {**jobs.read_job(job_dir), "owner_words": ["acme"]})
        tidied = []

        def meanwhile():
            # the launcher's last save before it died started a.md, and gc tidied the receipt
            last = jobs.read_job(job_dir)
            last["tasks"][0].update(state="running", run_id="20261215-1500-a")
            jobs.save_job(job_dir, last)
            jobs.forget_owner_words(tidied.append)

        with patch.object(box, "check", side_effect=meanwhile), \
                patch.object(jobs, "run_job_loop", return_value=0) as loop, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(jobs.cmd_job_resume([job_dir.name]), 0)
        self.assertEqual(len(tidied), 1)
        for job in (loop.call_args.args[2], jobs.read_job(job_dir)):
            self.assertEqual([(task["state"], task["run_id"]) for task in job["tasks"]],
                             [("running", "20261215-1500-a")])
            self.assertNotIn("owner_words", job)
            self.assertEqual(job["pid"], os.getpid())

    def test_the_background_child_takes_its_job_over_a_receipt_tidied_since_its_read(self):
        job_dir = self.job("20261215-1500-tidied")
        jobs.save_job(job_dir, {**jobs.read_job(job_dir), "owner_words": ["acme"]})
        started, placement = self.placements()
        with placement, redirect_stdout(io.StringIO()):
            self.assertEqual(jobs.cmd_job_resume([job_dir.name, "--bg"]), 0)
        # the child it started, run here: gc takes the owner's words out after its read
        tidied = []
        with patch.dict(os.environ, {config.JOB_DIR_ENV: str(job_dir)}), \
                patch.object(box, "check",
                             side_effect=lambda: jobs.forget_owner_words(tidied.append)), \
                patch.object(jobs, "run_job_loop", return_value=0) as loop, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(jobs.cmd_job_resume([job_dir.name]), 0)
        self.assertEqual(len(tidied), 1)
        self.assertEqual(len(started), 1)
        self.assertEqual(loop.call_count, 1)
        for job in (loop.call_args.args[2], jobs.read_job(job_dir)):
            self.assertNotIn("owner_words", job)
            self.assertEqual(job["pid"], os.getpid())

    def test_a_stop_between_the_ticks_read_and_its_claim_stands(self):
        job_dir = self.job("20261215-1500-stopped")
        spawn = jobs.spawn_job_bg

        def stop_before_claim(*args, **kwargs):
            self.assertEqual(run.main(["stop", job_dir.name]), 0)
            return spawn(*args, **kwargs)

        started, placement = self.placements()
        said = []
        with placement, patch.object(jobs, "spawn_job_bg", side_effect=stop_before_claim):
            watch.resume_dead_jobs(log=said.append)
        self.assertEqual(started, [])
        self.assertEqual(said, [f"WARN cannot relaunch job {job_dir.name}: "
                                f"{job_dir.name} changed while the tick read it"])
        job = jobs.read_job(job_dir)
        self.assertTrue(job["finished_at"])
        self.assertEqual(job["pid"], 99999999)
        self.assertNotIn("relaunches", job)
        self.assertEqual([task["state"] for task in job["tasks"]], ["stopped"])

    def test_a_launcher_that_died_starting_a_task_leaves_one_run_of_it(self):
        for dies_at, kept in (("prepare", False), ("preflight", True)):
            with self.subTest(dies_at):
                job_dir = self.job(f"20261215-1500-{dies_at}")
                before = record.run_dirs()
                if (pid := os.fork()) == 0:
                    with patch.object(run, dies_at, side_effect=lambda *_a, **_kw: os._exit(9)), \
                            redirect_stdout(io.StringIO()):
                        jobs.cmd_job_resume([job_dir.name])
                    os._exit(70)
                self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
                started = [path.name for path in record.run_dirs() if path not in before]
                with patch.dict(os.environ, {"AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}), \
                        patch.object(jobs, "JOB_TICK", 0.05), redirect_stdout(io.StringIO()):
                    self.assertEqual(jobs.cmd_job_resume([job_dir.name]), 0)
                task, = jobs.read_job(job_dir)["tasks"]
                self.assertEqual(task["state"], "passed")
                self.assertEqual([task["run_id"]] == started, kept)
                self.assertEqual(sum(record.read_state(path) is not None
                                     for path in record.run_dirs() if path not in before), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
