"""Among reviewers running low, more left wins before lab, then the draw."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from test_key_a_mark_running_low_stands_behind import MODELS
from test_key_writer_reviews_only_without_room import until_true


class ReviewerWithMoreLeft(unittest.TestCase):
    def test_more_left_before_lab_at_launch(self):
        models = {**MODELS, "wren": {**MODELS["opus"], "model": "acme-wren-1"}}
        # Draw a favors astra, b favors wren.
        for draw, acme, dune, reviewer in (("a", 96, 99, "wren"), ("b", 96, 99, "wren"),
                                          ("b", 97, 97, "astra")):
            with self.subTest(draw=draw, acme=acme, dune=dune), Home() as home:
                meter = meters.install(home)
                meter.week("acme", used=acme)
                meter.week("dune", used=dune)
                akconfig.write(home, models)
                seat = Seat(home, alive=False, planned=True,
                            record={"workers": ["opus"], "reviewers": ["wren", "astra"]})
                task = taskfile.write(home, "none")
                launch = home.ak("run", str(task), "--bg",
                                 env={"AGENTKIT_SESSION": seat.name, "AK_PICK_DRAW": draw})
                self.assertEqual(launch.code, 0, launch.out + launch.err)
                self.assertIn(f"(opus/{reviewer})", launch.out)
                log = taskfile.only_run(home) / "log.txt"
                until_true(lambda: " executor=" in log.read_text())
                self.assertIn(f" executor=opus reviewer={reviewer} ", log.read_text())


if __name__ == "__main__":
    unittest.main()
