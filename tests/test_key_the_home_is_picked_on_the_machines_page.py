"""On `config · machines` the lit row of a stand-in whose record here says it takes over ends with
`make home`: Enter writes `home = "HOST"` at the top of config.toml and the word reads `stay home`,
whose Enter takes the line out; once its record says `no` the word is gone from under the light,
which lights no other.  A machine with no record, one whose record says `no`, and the home's own
row have no such word; a stand-in that is no listed machine has that word alone.

Black-box: AK_BIN under a terminal in a temporary HOME with invented machines and recorded
readings, the home's clocks from AK_NOW (`wall seconds-since-boot boot`).  No machine is asked.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

TOLD = "1789000000 50000 acme-boot-1"      # the home's clocks at the stand-in's request
LATER = "1789000180 50180 acme-boot-1"     # three minutes on, as the page is drawn
AT = 1789000000 - 60                       # the tick that last read each machine
PICK, PICKED = "make home", "stay home"


def reading(name):
    """A machine's record: one check, answered, its reading printing host `name`."""
    return {"checks": [[AT, True]], "said": {"at": AT, "name": name, "cores": 4, "battery": False,
                                             "memory_mb": 8192, "free_mb": 4096, "load": 1}}


def machine_page(term, downs, held=False):
    """`term`'s ak, as it opens, `downs` rows down `config · machines`, that
    screen known by its title and rows; by its rows alone where its motion clock is `held`
    (AK_MOTION_CLOCK), as no title then writes itself out."""
    term.open("Machines")
    term.wait(lambda screen: (held or "config · machines" in screen)
              and "+ add a machine" in screen)
    term.keys("Up", *["Down"] * (1 + downs))        # to its tab and back first


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomeIsPickedOnTheMachinesPage(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        self.config = akconfig.write(self.home, ["fable"],
                                     extra="[machines.acme-box]\n[machines.acme-laptop]\n")
        self.home.write(".agentkit/state/machines.json", {
            "this one": reading("acme-home"), "acme-box": reading("acme-vm"),
            "acme-laptop": reading("acme-laptop")})

    def told(self, host, takes):
        """`host`'s request, as its pass makes it, its record saying `takes`."""
        self.home.env["AK_NOW"] = TOLD
        began = self.home.ak("standby", "--began")
        self.assertEqual(began.code, 0, began.out + began.err)
        done = self.home.ak("standby", "--copied", host, *began.out.split(), takes)
        self.assertEqual(done.code, 0, done.out + done.err)

    def opened(self, downs, name, held):
        """The row of `name`, `downs` rows down `config · machines` (shows)."""
        self.term = Terminal(self.home, size=(160, 40), env={"NO_COLOR": "1", "AK_NOW": LATER})
        machine_page(self.term, downs)
        return self.shows(name, held)

    def shows(self, name, held):
        """`name`'s row, its words one space apart, once it is lit and holds `held`, the lit word
        in brackets."""
        lit = lambda screen: " ".join(screen.partition("\n›")[2].partition("\n")[0].split())
        return lit(self.term.wait(lambda screen: lit(screen).startswith(f"{name} ")
                                  and held in lit(screen)))

    def home_lines(self):
        """config.toml's `home` lines, each with whether it stands above every table."""
        lines = self.config.read_text().splitlines()
        tables = next(at for at, line in enumerate(lines) if line.startswith("["))
        return [(line, at < tables) for at, line in enumerate(lines) if line.startswith("home")]

    def leave(self):
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)
        self.assertEqual(self.home.calls("ssh"), [])

    def test_the_stand_in_s_row_makes_it_the_home_and_takes_that_back(self):
        self.told("acme-vm", "yes")
        self.opened(1, "acme-box", PICK)
        self.term.keys("Right")
        self.shows("acme-box", f"[{PICK}]")
        self.term.keys("Enter")
        self.shows("acme-box", f"[{PICKED}]")
        self.assertEqual(self.home_lines(), [('home = "acme-vm"', True)])
        self.term.keys("Enter")
        self.shows("acme-box", f"[{PICK}]")
        self.assertEqual(self.home_lines(), [])
        self.told("acme-vm", "no")      # under the word as it was drawn
        self.term.wait(lambda screen: PICK not in screen)
        self.term.keys("Enter", "Down")     # nothing lit in its place, so Enter does nothing
        self.shows("acme-laptop", "tests")
        self.assertEqual(self.home_lines(), [])
        self.leave()

    def test_no_record_no_takeover_and_the_home_have_no_such_word(self):
        self.told("acme-vm", "no")
        for downs, title in ((0, "this one"), (1, "acme-box"), (2, "acme-laptop")):
            self.assertNotIn("home", self.opened(downs, title, "tests"))
            self.leave()

    def test_a_stand_in_no_listed_machine_is_has_the_word_alone(self):
        self.told("acme-mini", "back")
        self.assertTrue(self.opened(3, "acme-mini", f"[{PICK}]").endswith(f"… [{PICK}]"))
        self.term.keys("Enter")
        self.shows("acme-mini", f"[{PICKED}]")
        self.assertEqual(self.home_lines(), [('home = "acme-mini"', True)])
        self.told("acme-mini", "no")    # under the word as it was drawn
        self.shows("acme-mini", " stand-in · copy 3m old")
        self.term.keys("Enter")
        self.assertEqual(self.home_lines(), [('home = "acme-mini"', True)])
        self.leave()


if __name__ == "__main__":
    unittest.main()
