"""The page of a listed machine that is a stand-in whose record here says it takes over ends with
`make this the home`, dim `home moves here within about 20 minutes once it is steady`: Enter
writes `home = "HOST"` at the top of config.toml and the row reads `becoming the home`, dim `once
it is steady · Enter takes that back`, whose Enter takes the line out; Enter on it once its record
says `no` writes nothing and says `HOST no longer takes over`, on Machines where the page held
that row alone.  A machine with no record, one whose record says `no`, and the home's
own page have no such row; a stand-in that is no listed machine opens a page of that row alone.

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
PICK = "make this the home home moves here within about 20 minutes once it is steady"
PICKED = "becoming the home once it is steady · Enter takes that back"


def reading(name):
    """A machine's record: one check, answered, its reading printing host `name`."""
    return {"checks": [[AT, True]], "said": {"at": AT, "name": name, "cores": 4, "battery": False,
                                             "memory_mb": 8192, "free_mb": 4096, "load": 1}}


def machine_page(term, downs, held=False):
    """`term`'s ak, as it opens, on the page `downs` rows down `config · machines` opens, each
    screen known by its title and rows; by its rows alone where its motion clock is `held`
    (AK_MOTION_CLOCK), as no title then writes itself out."""
    term.wait("esc leave")
    term.keys("c")
    term.wait(lambda screen: (held or "agentkit · config " in screen)
              and "Machines" in screen and "esc back" in screen)
    term.keys(*(["Down"] * 5))       # one model, then the fifth config row
    term.wait("› Machines")
    term.keys("Enter")
    term.wait(lambda screen: (held or "config · machines" in screen)
              and "+ add a machine" in screen)
    term.keys(*(["Down"] * downs), "Enter")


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

    def opened(self, downs, title, *rows):
        """The rows of the page `downs` rows down `config · machines` opens (shows)."""
        self.term = Terminal(self.home, "attach", "--overlay", size=(160, 40),
                             env={"NO_COLOR": "1", "AK_NOW": LATER})
        machine_page(self.term, downs)
        return self.shows(f"config · machines · {title}", *rows)

    def shows(self, title, *rows):
        """The rows under `title`, each its words one space apart, once it shows `rows`."""
        screen = self.term.wait(lambda screen: all(
            row in " ".join(screen.split()) for row in (title, *rows, "esc back")))
        lines = [" ".join(line.replace("›", "").split()) for line in screen.splitlines()]
        first = next(at for at, line in enumerate(lines) if title in line) + 2  # under the rule
        last = next(at for at, line in enumerate(lines) if "esc back" in line)
        return [line for line in lines[first:last] if line]

    def home_lines(self):
        """config.toml's `home` lines, each with whether it stands above every table."""
        lines = self.config.read_text().splitlines()
        tables = next(at for at, line in enumerate(lines) if line.startswith("["))
        return [(line, at < tables) for at, line in enumerate(lines) if line.startswith("home")]

    def leave(self):
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)
        self.assertEqual(self.home.calls("ssh"), [])

    def test_the_stand_in_s_page_makes_it_the_home_and_takes_that_back(self):
        self.told("acme-vm", "yes")
        rows = self.opened(1, "acme-box", "last 24 hours", PICK)
        self.assertEqual(rows[-1], PICK, rows)
        self.term.keys(*(["Down"] * (len(rows) - 1)))
        self.term.wait("› make this the home")
        self.term.keys("Enter")
        self.assertEqual(self.shows("acme-box", PICKED)[-1], PICKED)
        self.assertEqual(self.home_lines(), [('home = "acme-vm"', True)])
        self.term.keys("Enter")
        self.assertEqual(self.shows("acme-box", PICK)[-1], PICK)
        self.assertEqual(self.home_lines(), [])
        self.told("acme-vm", "no")      # under the row as it was drawn
        self.term.keys("Enter")
        self.term.wait(lambda screen: "make this the home" not in screen
                       and "acme-vm no longer takes over" in screen)
        self.assertEqual(self.home_lines(), [])
        self.leave()

    def test_no_record_no_takeover_and_the_home_have_no_such_row(self):
        self.told("acme-vm", "no")
        for downs, title in ((0, "this one"), (1, "acme-box"), (2, "acme-laptop")):
            rows = self.opened(downs, title, "last 7 days")
            self.assertTrue(rows[-1].startswith("last 7 days"), rows)
            self.leave()

    def test_a_stand_in_no_listed_machine_is_opens_a_page_of_the_row_alone(self):
        self.told("acme-mini", "back")
        self.assertEqual(self.opened(3, "acme-mini", PICK), [PICK])
        self.term.keys("Enter")
        self.assertEqual(self.shows("acme-mini", PICKED), [PICKED])
        self.assertEqual(self.home_lines(), [('home = "acme-mini"', True)])
        self.told("acme-mini", "no")    # under the row as it was drawn
        self.term.keys("Enter")
        self.term.wait(lambda screen: "+ add a machine" in screen
                       and "acme-mini no longer takes over" in screen)
        self.assertEqual(self.home_lines(), [('home = "acme-mini"', True)])
        self.leave()


if __name__ == "__main__":
    unittest.main()
