"""A background run starts with its announced reviewer, even when opus picks itself."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from test_key_a_mark_running_low_stands_behind import MODELS
from test_key_writer_reviews_only_without_room import until_true


class ReviewerUsageBeforeLabs(unittest.TestCase):
    def test_usage_before_lab_at_launch(self):
        models = {**MODELS, "wren": {**MODELS["opus"], "model": "acme-wren-1"}}
        for own, used, reviewer in (("wren", 40, "wren"), ("wren", 97, "astra"),
                                    ("opus", 40, "opus")):
            with self.subTest(own=own, acme_used=used), Home() as home:
                meter = meters.install(home)
                meter.week("acme", used=used)
                meter.week("dune", used=97)
                akconfig.write(home, models)
                seat = Seat(home, alive=False, planned=True,
                            record={"workers": ["opus"], "reviewers": [own, "astra"]})
                task = taskfile.write(home, "none")
                launch = home.ak("run", str(task), "--bg", env={"AGENTKIT_SESSION": seat.name})
                self.assertEqual(launch.code, 0, launch.out + launch.err)
                self.assertRegex(launch.out, rf"\(opus/{reviewer}(?:, self-reviewed)?\)")
                log = taskfile.only_run(home) / "log.txt"
                until_true(lambda: " executor=" in log.read_text())
                self.assertIn(f" executor=opus reviewer={reviewer} ", log.read_text())


if __name__ == "__main__":
    unittest.main()
