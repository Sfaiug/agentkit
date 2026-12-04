"""A listed machine with no `work` line takes what it last said it is, whatever an old
`turns_on_machines` in config.toml says: one that has not answered yet tests alone.  The first
save drops the switch.

Black-box: AK_BIN runs under a terminal in a temporary HOME whose config.toml holds the switch
on and lists one invented machine that has never answered.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachinesUnwrittenMarksFollowOnlyWhatItSaid(unittest.TestCase):
    def test_the_switch_marks_no_machine_and_a_save_drops_it(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass")
        akconfig.write(home, ["fable"], settings={"turns_on_machines": True},
                       extra="[machines.acme-new]\n")
        term = Terminal(home, "attach", "--overlay", size=(120, 40), env={"NO_COLOR": "1"})
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: "agentkit · config " in screen and "Machines" in screen)
        term.keys(*(["Down"] * 5))       # one model, then the fifth config row
        term.wait("› Machines")
        term.keys("Enter")
        term.wait(lambda screen: "config · machines" in screen and "acme-new" in screen)
        term.keys("Down", "Enter")
        term.wait(lambda screen: "config · machines · acme-new" in screen and all(
            mark in " ".join(screen.split()) for mark in ("builds and reviews ○ off", "tests ● on")))
        term.keys("Space")
        term.wait(lambda screen: "builds and reviews ● on" in " ".join(screen.split()))
        cfg = akconfig.read(home)
        self.assertNotIn("turns_on_machines", cfg)
        self.assertEqual(cfg["machines"], {"acme-new": {"work": ["turns", "tests"]}})
        term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(term.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
