"""An ordered job starts its next task on a merge its earlier run's own record proves, while that
run still checks its seat's plan; the job ends only once every worker has.  Offline.

A real repository with a bare origin (`LiveRuns`) and each task's drive faked: it merges by
pushing its file to origin, records its ending, then holds as a trailing plan check would.  The
scheduler's own sleeps are counted (`Clock`), so a wait is measured in its passes, not seconds.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.clock import Clock
from fixtures.live_runs import LiveRuns
from agentkit import config, host, job, record, staffing

BOUND = 60      # seconds a wait may take before the test fails; nothing waits it out
FIXTURE = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")


class OrderedDelivery(LiveRuns):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            config.SESSION_ENV: "", "AK_MAX_RUNS": "0", "AK_RUN_DEPTH": "0"}))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        (self.repo / "AGENTS.md").write_text("---\ntests: none\nhealth: none\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", "Rules")
        self.git(self.repo, "update-ref", config.RULES_REF, "HEAD")
        origin, self.upstream = self.root / "origin.git", self.root / "upstream"
        self.git(self.root, "clone", "-q", "--bare", self.repo, origin)
        self.git(self.repo, "remote", "add", "origin", origin)
        self.git(self.root, "clone", "-q", origin, self.upstream)
        self.passes, self.turn, self.order, self.seen = 0, threading.Condition(), [], {}
        self.ending, self.trailing = {}, {}
        self.stack.enter_context(patch.object(job, "time", Clock(self.pass_by)))
        self.stack.enter_context(patch.object(job, "JOB_TICK", .01))
        self.stack.enter_context(patch.object(job, "job_drive", side_effect=self.drive))
        for name, answer in (("collect_usage", {}), ("pick_models", None)):
            self.stack.enter_context(patch.object(staffing, name, return_value=answer))

    def pass_by(self, seconds):
        """The scheduler's sleep between passes: counted, then slept."""
        with self.turn:
            self.passes += 1
            self.turn.notify_all()
        time.sleep(seconds)

    def after(self, passes=0, until=lambda: True):
        """Whether the scheduler went round `passes` more times and then found `until` so."""
        with self.turn:
            goal = self.passes + passes
            return self.turn.wait_for(lambda: self.passes >= goal and until(), BOUND)

    def drive(self, cfg, directory, *_args, **_kw):
        """A task's run: it merges its file, records its ending, then makes its trailing check."""
        name = Path(record.read_state(directory)["task_file"]).stem
        self.order.append(f"{name} started")
        self.seen[name] = self.git(self.repo, "ls-tree", "--name-only", "origin/main").split()
        (self.upstream / f"{name}.txt").write_text(f"{name}\n")
        self.git(self.upstream, "add", ".")
        self.git(self.upstream, *FIXTURE, "commit", "-qm", f"Add {name}")
        self.git(self.upstream, "push", "-q", "origin", "HEAD:main")
        with record.record(directory) as state:
            state.update(state="pass", verdict="PASS", merged=True, finished_at=time.time(),
                         **self.ending.get(name, {}))
        self.trailing.get(name, lambda: None)()
        self.order.append(f"{name} ended")

    def state_of(self, name):
        return next(task["state"] for task in job.read_job(self.directory)["tasks"]
                    if task["name"] == f"{name}.md")

    def launch(self, parallel=None):
        """Tasks a and b as an ordered job, its loop under way: (its thread, its exit code)."""
        paths = [self.root / f"{name}.md" for name in "ab"]
        for path in paths:
            path.write_text(f"---\nrepo: {self.repo}\n---\n# Add {path.stem}\n\n"
                            "## Done when\n```bash\ntrue\n```\n")
        self.directory, saved = job.job_create(config.load(), paths, {"--in-order": True},
                                               parallel)
        ended = []
        loop = threading.Thread(target=lambda: ended.append(
            job.run_job_loop(config.load(), self.directory, saved)), daemon=True)
        loop.start()
        return loop, ended

    def finish(self, loop, ended):
        loop.join(BOUND)
        self.assertEqual(ended, [0])
        self.assertEqual([task["state"] for task in job.read_job(self.directory)["tasks"]],
                         ["merged", "merged"])
        self.assertIn("a.txt", self.seen["b"])

    def test_the_next_task_starts_while_a_merged_run_checks_its_plan(self):
        held = threading.Event()
        self.trailing["a"] = lambda: held.wait(BOUND)
        loop, ended = self.launch()
        self.assertTrue(self.after(until=lambda: self.state_of("b") == "merged"))
        # b ended first: the job goes round and stays open on a's worker
        self.assertTrue(self.after(2))
        self.assertEqual((self.state_of("a"), job.read_job(self.directory)["finished_at"]),
                         ("running", None))
        self.assertTrue(loop.is_alive())
        held.set()
        self.finish(loop, ended)
        self.assertEqual(self.order, ["a started", "b started", "b ended", "a ended"])

    def test_a_merge_settled_while_its_record_is_read_skips_nothing(self):
        held = threading.Event()
        self.trailing["a"] = lambda: held.wait(BOUND)

        def read_late(_job_dir, _task, worker):
            """a's worker settles its merge while the scheduler reads a's record: no proof."""
            if worker:
                held.set()
                worker.join(BOUND)
            return False
        self.stack.enter_context(patch.object(job, "job_merged_ahead", side_effect=read_late))
        self.finish(*self.launch())

    def held_back(self, parallel=None):
        """a's run merges and holds its check while the scheduler goes round: b waits for it."""
        self.trailing["a"] = lambda: self.seen.update(
            waited=self.after(3) and self.state_of("b"))
        self.finish(*self.launch(parallel))
        self.assertEqual(self.seen["waited"], "queued")
        self.assertEqual(self.order, ["a started", "a ended", "b started", "b ended"])

    def test_one_at_a_time_the_next_task_waits_for_the_worker(self):
        self.held_back(parallel=1)

    def test_a_record_its_process_no_longer_writes_keeps_the_wait(self):
        self.ending["a"] = {"pid": 99999999}
        self.held_back()

    def test_only_a_live_runs_record_of_its_own_merge_lets_the_next_task_start(self):
        live, gone = threading.current_thread(), threading.Thread(target=lambda: None)
        owner = record.process_owner()
        good = {"job_id": "job-acme", "state": "pass", "verdict": "PASS", "merged": True,
                "merge_failed": False, "finished_at": 2000.0, "policy": {"rounds": 3}, **owner}
        identity = owner["process_identity"]
        other_boot = {"process_identity": {**identity, "boot": "other-boot"}}
        in_part = {"process_identity": {key: identity[key] for key in ("boot", "ticks")}}

        def ahead(name, task, saved, thread):
            directory = config.RUNS / name
            directory.mkdir()
            if isinstance(saved, dict):     # a value of `...` leaves its key out
                saved = json.dumps({key: value for key, value in
                                    {**good, "run_id": name, **saved}.items() if value is not ...})
            if saved is not None:
                (directory / "run.json").write_text(saved)
            task = {"name": "a.md", "state": "running", "run_id": name, "started_at": 1000.0,
                    **task}
            return job.job_merged_ahead(config.JOBS / "job-acme", task, thread)

        cases = [("its live run's merge", {}, {}, live),
                 ("no worker", {}, {}, None), ("a worker that ended", {}, {}, gone),
                 ("a task not running", {"state": "queued"}, {}, live),
                 ("a task with no run", {"run_id": None}, {}, live),
                 ("a task with no start", {"started_at": None}, {}, live),
                 ("a start that is a boolean", {"started_at": True}, {}, live),
                 ("a start after the ending", {"started_at": 3000.0}, {}, live),
                 ("no record", {}, None, live), ("a torn record", {}, "{", live),
                 ("a record that is a list", {}, "[]", live),
                 ("another job's run", {}, {"job_id": "job-other"}, live),
                 ("no job", {}, {"job_id": None}, live),
                 ("another run's record", {}, {"run_id": "fix-api-other"}, live),
                 ("a provisional merge", {}, {"state": "running"}, live),
                 ("a pass not merged", {}, {"merged": False}, live),
                 ("a merge as a number", {}, {"merged": 1}, live),
                 ("a merge in words", {}, {"merged": "true"}, live),
                 ("no ending time", {}, {"finished_at": None}, live),
                 ("an ending at the start", {}, {"finished_at": 1000.0}, live),
                 ("an ending that is a boolean", {"started_at": .5}, {"finished_at": True}, live),
                 ("an ending that is no number", {}, {"finished_at": float("nan")}, live),
                 ("an ending never", {}, {"finished_at": float("inf")}, live),
                 ("an ending in words", {}, {"finished_at": "2000"}, live),
                 ("a dead process", {}, {"pid": 99999999}, live),
                 ("a pid that is a boolean", {}, {"pid": True}, live),
                 ("a pid in words", {}, {"pid": str(os.getpid())}, live),
                 ("a recycled pid", {}, {"process_identity": {
                     **identity, "ticks": identity["ticks"] + 1}}, live),
                 ("no identity", {}, {"process_identity": None}, live),
                 ("an empty identity", {}, {"process_identity": {}}, live),
                 ("an identity in words", {}, {"process_identity": "boot"}, live),
                 ("another boot's process", {}, other_boot, live),
                 ("an identity in part", {}, in_part, live),
                 ("a pid past any process", {}, {"pid": 10**60}, live),
                 ("a pid of none", {}, {"pid": 0}, live),
                 ("ticks as a fraction", {}, {"process_identity": {
                     **identity, "ticks": float(identity["ticks"])}}, live),
                 ("no verdict", {}, {"verdict": ...}, live),
                 ("a verdict of none", {}, {"verdict": None}, live),
                 ("a failing verdict", {}, {"verdict": "FAIL"}, live),
                 ("a merge that failed", {}, {"merge_failed": True}, live),
                 ("a merge failure as a list", {}, {"merge_failed": []}, live),
                 ("a policy that is true", {}, {"policy": True}, live),
                 ("a policy that is false", {}, {"policy": False}, live),
                 ("a policy number unreadable", {}, {"policy": {"rounds": "0xbroken"}}, live),
                 ("a policy its reader cannot rename", {}, {"policy": ["rounds"]}, live),
                 ("a policy in words", {}, {"policy": "fast"}, live)]
        for n, (why, task, saved, thread) in enumerate(cases):
            with self.subTest(why):
                self.assertIs(ahead(f"fix-api-{n}", task, saved, thread), not n)
        # a process whose identity cannot be read proves no match, whatever the record names
        with patch.object(host, "process_identity", return_value=None):
            for n, saved in enumerate(({}, other_boot, in_part)):
                with self.subTest("an unreadable identity", saved=saved):
                    self.assertIs(ahead(f"fix-api-unread-{n}", {}, saved, live), False)


if __name__ == "__main__":
    unittest.main()
