"""The tick's pick for a run parked out of usage is one function, its rebind another.

`watch.parked_pick` decides on the record and the readings it is handed alone; `bind_parked`
writes its answer on the record.  A seat building with opus and astra parks a run of opus:
with openai's window refilled the pick hands it to astra and the bind records the handover;
with every window spent it answers None and the record stays as it was.
Offline: run records in a temporary HOME, usage readings as a dict.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, job, record, staffing, watch

WEEK = 604800


class ParkedPick(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-parked-pick-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AGENTKIT_TMUX_SOCKET": "agentkit-test"}))
        config.ensure_dirs()
        self.cfg = config.load()
        config.save_session(self.cfg, "seat", "fable", ["opus", "astra"])
        self.now = time.time()
        self.run_dir = config.RUNS / "20261209-0100-parked"
        self.run_dir.mkdir(parents=True)
        record.save_state(self.run_dir, {
            "run_id": self.run_dir.name, "state": "exhausted", "quota_dry": True,
            "step": "executor", "executor": "opus", "reviewer": "astra",
            "workers": ["opus", "astra"], "launched_session": "seat",
            "worktree": str(self.root)})

    def readings(self, openai_used):
        """Every window spent but openai's, which has `openai_used` of its week."""
        return {name: {"meters": [{"name": "weekly", "used": 100 if name != "openai"
                                   else openai_used, "resets_at": self.now + WEEK,
                                   "window_secs": WEEK, "pace": None}]}
                for name in self.cfg["providers"]}

    def test_a_worker_that_can_run_is_picked_and_bound_on_the_record(self):
        with record.record(self.run_dir) as state:
            picked = watch.parked_pick(self.cfg, self.readings(10), ["opus"], state, self.now)
            self.assertEqual((picked[0], picked[2]), ("openai window refilled", "astra"))
            watch.bind_parked(self.cfg, self.run_dir, state, picked, self.now)
        state = record.read_state(self.run_dir)
        self.assertEqual((state["executor"], state["exec_session"]), ("astra", None))
        self.assertEqual(state["executor_history"],
                         [{"at": self.now, "from": "opus", "to": "astra", "reason": "dry"}])

    def test_with_none_that_can_run_it_answers_none_and_writes_nothing(self):
        before = record.read_state(self.run_dir)
        with record.record(self.run_dir) as state:
            self.assertIsNone(watch.parked_pick(self.cfg, self.readings(100), ["opus"], state,
                                                self.now))
            self.assertEqual(state, before)
        self.assertEqual(record.read_state(self.run_dir), before)
        self.assertFalse((self.run_dir / "log.txt").exists())

    def test_a_job_resumes_its_run_on_what_the_seat_marks_now(self):
        with record.record(self.run_dir) as state:
            state["workers"] = ["opus"]
        task = {"name": "a.md", "state": "queued", "run_id": self.run_dir.name}
        with patch.dict(os.environ, {"AGENTKIT_SESSION": "seat"}), \
                patch.object(staffing, "collect_usage", side_effect=[self.readings(10)]), \
                patch.object(job, "job_adopt_worker", lambda *_: task.update(state="merged")), \
                patch.object(job, "JOB_TICK", .01), patch.object(job, "JOB_PICKER_INTERVAL", 0):
            job.run_job_loop(self.cfg, self.root, {"job_id": "job", "tasks": [task]})
        state = record.read_state(self.run_dir)
        self.assertEqual((state["workers"], state["executor"], state.get("continued")),
                         (["opus", "astra"], "astra", {}))


if __name__ == "__main__":
    unittest.main()
