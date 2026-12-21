"""An AK_ONLY list changes every night, even for the same measured suite."""

from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_suite_pieces as fixture
from agentkit import config, gate, nightly, run, task


class NightCost(unittest.TestCase):
    def test_the_first_check_has_the_suite_cost_before_the_fix_starts(self):
        fixture.SuitePieces.setUp(self)
        repo = self.root / "acme"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        measured = gate.suite_cost(fixture.SUITE, repo, None)[0]
        gate.write_suite_cost(measured, {"cpus": 1.8, "mem_mb": 970, "quiet": [7]})
        prices = {}

        def launch(directory, *args, **kwargs):
            path = directory / "task.md"
            command, = task.done_when(task.parse_task(path)[1], path)
            key = gate.suite_cost(command, repo, None)[0]
            prices[key] = gate.read_suite_cost(key)

        with (patch.object(config, "run_defaults", return_value={"workers": ["opus"]}),
              patch.object(run, "launch_refusal", return_value=None),
              patch.object(run, "already_under_way", return_value=[]),
              patch.object(run, "launch_for_seat", launch)):
            for day in ("first", "second"):
                nightly._start(repo, day, ["check_api"], fixture.SUITE)

        self.assertEqual(len(prices), 2)
        for key, price in prices.items():
            self.assertNotEqual(key, measured)
            self.assertEqual(price, {"cpus": 1.8, "mem_mb": 970})


if __name__ == "__main__":
    unittest.main()
