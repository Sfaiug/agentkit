"""A chosen test its tree lacks is handed once.

The time record keeps a part while its file exists, so a reviewer's PASS can choose a part its tree
no longer holds.  Where the tree holds none of the tests chosen, their go passes nothing: the PASS
stands, as for a review that chose none, and nothing is handed again.

Black-box, on the fixtures of tests/test_key_every_change_lands_through_the_whole_suite.py: in a
project whose time record still times a part `gone` of `t/ok.sh`, a landing on record red on it, a
change of prose alone is reviewed PASS on an idle host (AK_HOST_READINGS) and merges, its
project's runner logging the tests each go of it is handed.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_every_change_lands_through_the_whole_suite as every

PART = "t/ok.sh::gone"
# each go handed tests names them: one line for the one part
HANDED = every.NAMED.replace('echo "alone $*"', 'echo "alone $(cat "$AK_ONLY")"')


class AChosenTestItsTreeLacksIsHandedOnce(unittest.TestCase):
    line, start, until = (vars(every.EveryChangeLandsThroughTheWholeSuite)[name]
                          for name in ("line", "start", "until"))

    def test_a_pass_that_chose_only_a_part_its_tree_lacks_hands_it_once_and_stands(self):
        line = self.line(PART, **{"suite.sh": HANDED})
        run_dir = self.start(line, every.PROSE)
        self.until(run_dir, lambda state: state.get("merged"))
        self.assertEqual([run for run in line.runs() if run[0] == "alone"], [("alone", PART)])


if __name__ == "__main__":
    unittest.main()
