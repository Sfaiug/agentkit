"""No config or environment setting caps how many runs go at once.

Black-box: `AK_BIN` on a temporary Home with calm injected readings.  With `max_runs = 1` at the
top of config.toml and one run already going, a second run is admitted and passes; any value of
`max_runs` (top-level or under `[machines.*]`) or `AK_MAX_RUNS` other than `0` is unread and
kept on save, while `AK_MAX_RUNS=0` still lifts host gates.
"""

import json
import subprocess
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home, owner
from fixtures.gitrig import Rig

CALM = json.dumps({"free_mb": 64000, "mem_total_mb": 128000, "cpus": 8, "load": 0.1,
                   "slice_cpu_pressure": 0, "slice_memory_pressure": 0})
TIGHT = json.dumps({"free_mb": 128, "mem_total_mb": 16384, "cpus": 8, "load": 0.1})


class NoSettingCapsTheRunCount(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.home.env.pop("AK_MAX_RUNS", None)
        self.home.env["AK_HOST_READINGS"] = CALM
        self.rig = Rig(self.home, "widgets")
        fakeadapter.install(self.home, claude="work", codex="pass")

    def going_run(self):
        holder = subprocess.Popen(["sleep", "600"], start_new_session=True)
        self.addCleanup(lambda: (holder.kill(), holder.wait()))
        now = time.time()
        self.home.write(".agentkit/runs/20261225-1200-acme-holds/run.json", {
            "run_id": "20261225-1200-acme-holds", "title": "holds", "state": "running",
            "slot_waiting": False, "run_depth": 0, "started_at": now, "queued_at": now,
            "slot_started_at": now, **owner(holder.pid)})

    def test_max_runs_one_with_a_run_going_still_admits_a_new_run(self):
        akconfig.write(self.home, ["opus", "astra"], settings={"max_runs": 1},
                       extra='[machines.acme-box]\nmax_runs = "any"\n')
        self.going_run()
        status = self.home.ak("run", "status", env={"AK_MAX_RUNS": "1"})
        self.assertEqual(status.code, 0, status.err)
        self.assertNotIn("runs at once", status.out)
        help_out = self.home.ak("run", "--help")
        self.assertEqual(help_out.code, 0, help_out.err)
        self.assertNotIn("max_runs", help_out.out)
        task = taskfile.write(self.home, self.rig.path, "Add alpha file")
        done = self.home.ak("run", str(task), "--no-merge", "--anyway", timeout=120)
        self.assertEqual(done.code, 0, done.out + done.err)
        cfg = akconfig.read(self.home)
        self.assertEqual((cfg["max_runs"], cfg["machines"]["acme-box"]["max_runs"]), (1, "any"))

    def test_any_max_runs_or_nonzero_env_is_ignored_and_zero_still_lifts_gates(self):
        akconfig.write(self.home, ["opus", "astra"], settings={"max_runs": -1},
                       extra="[machines.acme-box]\nmax_runs = 0\n")
        task = taskfile.write(self.home, self.rig.path, "Add beta file")
        for env in ({"AK_MAX_RUNS": "many"}, {"AK_MAX_RUNS": "0", "AK_HOST_READINGS": TIGHT}):
            with self.subTest(env=env):
                done = self.home.ak("run", str(task), "--no-merge", "--anyway", env=env,
                                    timeout=120)
                self.assertEqual(done.code, 0, done.out + done.err)


if __name__ == "__main__":
    unittest.main()
