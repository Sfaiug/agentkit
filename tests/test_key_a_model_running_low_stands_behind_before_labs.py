"""Opus starts with wren of its own lab while astra runs low, and with astra if both run low."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from test_key_a_mark_running_low_stands_behind import MODELS


class ReviewerUsageBeforeLabs(unittest.TestCase):
    def test_usage_before_lab_at_launch(self):
        models = {**MODELS, "wren": {**MODELS["opus"], "model": "acme-wren-1"}}
        for used, reviewer in ((40, "wren"), (97, "astra")):
            with self.subTest(acme_used=used), Home() as home:
                meter = meters.install(home)
                meter.week("acme", used=used)
                meter.week("dune", used=97)
                akconfig.write(home, models)
                seat = Seat(home, alive=False, planned=True,
                            record={"workers": ["opus"], "reviewers": ["wren", "astra"]})
                task = taskfile.write(home, "none")
                launch = home.ak("run", str(task), "--bg", env={"AGENTKIT_SESSION": seat.name})
                self.assertEqual(launch.code, 0, launch.out + launch.err)
                self.assertIn(f"(opus/{reviewer})", launch.out)


if __name__ == "__main__":
    unittest.main()
