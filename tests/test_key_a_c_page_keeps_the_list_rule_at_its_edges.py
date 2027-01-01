"""A `c` page keeps the list rule at its edges.  On `c` → Machines, a machine added to config.toml
while another listed machine's reading changes lands at once with that change, its row at its
resting ink from its first frame, while one added alone still comes up by itself.  A stand-in's
page, `config · machines · HOST`, whose one row goes as its record no longer takes over fades that
row out where it stood in `motion.LEAVES`, and past that Machines is up.  The owner, 6 Dec 2026:
"A single change animates and a batch lands at once ... It works the same way on every list."

Black-box: `AK_BIN` in a true-colour terminal on a held `AK_MOTION_CLOCK`, every write piped from
tmux, on tests/test_key_a_machine_added_comes_up_by_itself.py's home with one machine listed and
read, a stand-in recorded by `ak standby` as
tests/test_key_the_home_is_picked_on_the_machines_page.py records one, a fade judged as
tests/test_key_a_feature_gone_alone_fades_where_it_stood.py judges it.  On the held clock a row
coming up stays in the background's ink till the clock moves, so the screen once it rests is the
first frame.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
import test_key_a_feature_gone_alone_fades_where_it_stood as feature_gone
import test_key_a_machine_added_comes_up_by_itself as machine_added
import test_key_a_machine_just_added_comes_up as machines
import test_key_the_home_is_picked_on_the_machines_page as picked

FIRST = machine_added.FIRST
NEW, NEW_LABEL = "acme@acme-new.example", "acme-new"
STAND_IN, PICK = "acme-standby", "make this the home"
PAGE = f"config · machines · {STAND_IN}"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACPageKeepsTheListRuleAtItsEdges(unittest.TestCase):
    setUp = machine_added.AMachineAddedComesUpByItself.open_with_one
    add, leave = machines.AMachineJustAddedComesUp.add, machines.AMachineJustAddedComesUp.leave
    at, when = machines.AMachineJustAddedComesUp.at, machines.AMachineJustAddedComesUp.when
    told = picked.TheHomeIsPickedOnTheMachinesPage.told
    _fading = feature_gone.AFeatureGoneAloneFadesWhereItStood._fading
    _assert_faded = feature_gone.AFeatureGoneAloneFadesWhereItStood._assert_faded

    def arrives(self):
        """The screen once config.toml lists NEW beside FIRST and the page is drawn again, and
        NEW's row as it rests past whatever moves."""
        akconfig.write(self.home, ["fable"], extra=f'[machines.{FIRST}]\n[machines."{NEW}"]\n')
        self.term.keys("z")
        first = settled(self.term, NEW_LABEL)
        row = machines.row_of(first, NEW_LABEL)
        self.at(self.now + machines.PAST)
        past = self.when(lambda rows: all(
            ink != back for ink, back in map(machines.inked, rows[row])))
        return first, past[row]

    def test_a_machine_added_while_another_s_reading_changes_lands_at_once(self):
        record = self.home.path / ".agentkit/state/machines.json"
        readings = json.loads(record.read_text())
        readings[FIRST]["said"]["cores"] = 12
        record.write_text(json.dumps(readings))
        first, past = self.arrives()
        self.assertIn(" 20% ", plain(first[machines.row_of(first, FIRST)]))       # 2.41 on 12 cores
        self.assertEqual(first[machines.row_of(first, NEW_LABEL)], past,
                         "the machine added came up by itself beside a change")
        self.leave()

    def test_a_machine_added_alone_still_comes_up_by_itself(self):
        first, past = self.arrives()
        row = first[machines.row_of(first, NEW_LABEL)]
        self.assertTrue(all(ink == back for ink, back in map(machines.inked, row)),
                        "the machine added alone was drawn as it is")
        self.assertNotEqual(row, past)
        self.leave()

    def test_a_stand_in_s_last_row_gone_alone_fades_where_it_stood(self):
        self.told(STAND_IN, "yes")
        self.term.keys("z")
        self.term.wait(STAND_IN)            # its row, over `+ add a machine`
        self.term.keys("Up", "Enter")
        self.term.wait(PICK)
        self.at(self.now + machines.PAST)
        before = settled(self.term, lambda screen: PAGE in screen and f"› {PICK}" in screen)
        row = machines.row_of(before, PICK)
        screen_back = machines.inked(before[row - 1][0])[1]     # the rule over the rows
        since = self.raw.stat().st_size

        self.told(STAND_IN, "no")
        began = self.now
        self.term.keys("z")
        self.term.wait(lambda screen: self._fading(self.raw, PICK, PAGE, since)
                       or PICK not in screen)
        self.assertTrue(self._fading(self.raw, PICK, PAGE, since), "the last row never faded out")
        self.at(began + feature_gone.LEAVES / 2)
        mid = self.when(lambda rows: len(rows) > row and rows[row] != before[row])
        self._assert_faded(mid[row], before[row], screen_back)

        self.at(began + feature_gone.LEAVES + 0.05)
        settled(self.term, lambda screen: "config · machines" in screen and PAGE not in screen
                and machines.added.ADD in screen)
        self.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
