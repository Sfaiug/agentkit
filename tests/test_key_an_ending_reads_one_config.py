"""An ending says its verdict and its reason from one reading of the config.

On 17 Nov 2026 a provider edited between two reads of the config could tell a seat its run
finished `PASS merged` with no PR, or FAIL for a reason only a passing run gives.  Here
config.toml alternates between the reviewed and edited providers on every read.  The status
header also reads the config, so we run both orders to cover both verdicts.  The seat looks
up the ending by id (`ak run status <id>`) through tests/fixtures/akbin.py using `AK_BIN`.
"""

from itertools import cycle
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.unread import unread

RUN = "20261117-2300-acme-api"
PR = "https://github.com/acme/widget/pull/1"
READINGS = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}


class AnEndingReadsOneConfig(unittest.TestCase):
    def serve(self, path, texts):
        """Serve each config on its own FIFO, in turn."""
        path.unlink()
        os.mkfifo(path)
        stop = threading.Event()

        def feed():
            following = path.with_suffix(".next")
            for text in cycle(texts):
                # Hold both ends so an open that only checks the file type takes no turn.
                with path.open("r+b", buffering=0) as pipe:
                    pipe.write(text)
                    while unread(pipe):
                        if stop.wait(0.001):
                            return
                    # Install the next FIFO before this reader can see EOF.
                    os.mkfifo(following)
                    following.replace(path)

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        self.addCleanup(feeder.join)
        self.addCleanup(stop.set)

    def told(self, *models):
        """The ending a seat's look prints of a merged run opus built and astra reviewed, while
        config.toml gives `models` in turn, a read each."""
        home = Home()
        self.addCleanup(home.close)
        now = time.time()
        home.write(f".agentkit/runs/{RUN}/run.json", {
            "run_id": RUN, "title": "Acme api", "launched_session": "acme", "state": "pass",
            "verdict": "PASS", "pr": PR, "merged": True, "executor": "opus", "reviewer": "astra",
            "review": {"executor": "opus", "reviewer": "astra", "executor_provider": "anthropic",
                       "reviewer_provider": "openai", "verdict": "PASS", "returncode": 0,
                       "done_when": True},
            "started_at": now - 3600, "finished_at": now - 600, "handback_pending": True})
        texts = [akconfig.write(home, each).read_bytes() for each in models]
        self.serve(home.path / ".agentkit" / "config.toml", texts)
        done = home.ak("run", "status", RUN, env={
            "AGENTKIT_SESSION": "acme", "AK_HOST_READINGS": json.dumps(READINGS), "COLUMNS": "120"})
        self.assertEqual(done.code, 0, done.out + done.err)
        return next(line for line in done.out.splitlines() if line.startswith(f"  run {RUN} "))

    def test_its_verdict_and_reason_come_from_one_config(self):
        reviewed = ["opus", "astra"]
        edited = {"opus": {}, "astra": {"provider": "anthropic"}}   # its reviewer's own provider
        merged = set()
        for models in ((reviewed, edited), (edited, reviewed)):
            line = self.told(*models)
            merged.add(f"run {RUN} finished PASS merged: {PR}." in line)
            self.assertEqual("PASS merged" in line, PR in line, line)
        self.assertEqual(merged, {True, False})     # each order's ending read the other config


if __name__ == "__main__":
    unittest.main()
