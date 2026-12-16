"""With both models marked for both roles and running low, the one with more left does both."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from test_key_a_mark_running_low_stands_behind import DRAWS, MARKED, MODELS
from test_key_writer_reviews_only_without_room import until_true


class MoreLeftFirstAmongLow(unittest.TestCase):
    def test_more_left_builds_under_both_draws(self):
        # DRAWS[0] draws opus first and DRAWS[1] draws astra first when tied.
        for draw in DRAWS[:2]:
            with self.subTest(draw=draw), Home() as home:
                meter = meters.install(home)
                meter.week("acme", used=99)
                meter.week("dune", used=96)
                akconfig.write(home, MODELS)
                seat = Seat(home, alive=False, planned=True,
                            record={"workers": MARKED, "reviewers": MARKED})
                task = taskfile.write(home, "none")
                launch = home.ak("run", str(task), "--bg",
                                 env={"AGENTKIT_SESSION": seat.name, "AK_PICK_DRAW": draw})
                self.assertEqual(launch.code, 0, launch.out + launch.err)
                self.assertIn("(astra/astra, self-reviewed)", launch.out)
                log = taskfile.only_run(home) / "log.txt"
                until_true(lambda: " executor=" in log.read_text())
                self.assertIn(" executor=astra reviewer=astra ", log.read_text())


if __name__ == "__main__":
    unittest.main()
