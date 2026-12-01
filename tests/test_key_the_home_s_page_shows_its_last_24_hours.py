"""The home's page (`c`, Machines, `this one`) ends, under `sessions at once`, with a row `last 24
hours` drawn as another machine's: 24 marks of its own `home` readings and what those hours ran
short of, or `no readings yet`.  The readings are read once as the page opens, so a reading kept
while it is open shows on the next visit, and Enter and Space on the row do nothing.
Black-box: AK_BIN under a terminal with state/readings' UTC day files."""

import json, socket, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

H = 3600
SAID = {"system": "Linux", "processor": "arm64", "cores": 4, "memory_mb": 8192, "free_mb": 4096,
        "disk_free_mb": 102400, "battery": 0, "power": 1}
ROW = "last 24 hours"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomesPageShowsItsLast24Hours(unittest.TestCase):
    def setUp(self):
        self.home, self.now, self.here = Home(), time.time(), socket.gethostname()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        self.config = akconfig.write(self.home, ["fable"])
        self.term = Terminal(self.home, "attach", "--overlay", size=(120, 40), env={"NO_COLOR": "1"})
        for wait, keys in (("esc leave", ("c",)),
                           (lambda s: "agentkit · config " in s and "Machines" in s, ("Down",) * 5),
                           ("› Machines", ("Enter",))):
            self.term.wait(wait)
            self.term.keys(*keys)
        self.term.wait(lambda s: "config · machines" in s and "› this one" in s and "esc back" in s)

    def keep(self, offset, who, load):
        at = self.now - offset
        folder = self.home.path / ".agentkit/state/readings"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / time.strftime("%Y-%m-%d.jsonl", time.gmtime(at))).open("ab") as file:
            file.write(("\n" + json.dumps({"at": at, **who, **SAID, "load": load}) + "\n").encode())

    def visit(self, value):
        """The home's page, opened from Machines, once its last 24 hours read `value`."""
        self.term.keys("Enter")
        shown = self.term.wait(lambda s: "config · machines · this one" in s and "esc back" in s
                               and f"{ROW} {value}" in " ".join(s.split()))
        return " ".join(shown.split())

    def test_hours_over_its_processors_are_marked_and_counted_as_the_page_opens(self):
        for offset, who, load in (
            (25 * H + 1800, {"home": self.here}, 8.0),        # before the 24 hours
            (6 * H + 1800, {"home": "acme-other"}, 8.0),      # another host's home
            (5 * H + 1800, {"machine": self.here}, 8.0),      # a listed machine of its name
            (3 * H + 1800, {"home": self.here}, 4.0),         # full, not over
            (2 * H + 1800, {"home": self.here}, 2.0),
            (H + 1800, {"home": self.here}, 6.0), (1800, {"home": self.here}, 8.0),
        ):
            self.keep(offset, who, load)
        marks = "·" * 20 + "█▄██"
        flat = self.visit(f"{marks} short of processors in 2 of 24 hours")
        self.assertLess(flat.index("runs at once"), flat.index("sessions at once"))
        self.assertLess(flat.index("sessions at once"), flat.index(ROW))
        before = self.config.read_bytes()
        self.keep(13 * H + 1800, {"home": self.here}, 8.0)     # kept while the page is open
        self.term.keys("Down", "Down", "Down", "Down")
        screen = self.term.wait(f"› {ROW}")
        self.assertIn(f"{ROW} {marks} short of processors in 2 of 24 hours", " ".join(screen.split()))
        keys = next(line for line in reversed(screen.splitlines()) if line.strip())
        self.assertTrue("⏎" not in keys and "␣" not in keys, keys)
        self.term.keys("Enter", "Space", "Up")
        self.term.wait("› sessions at once")
        self.assertEqual(self.config.read_bytes(), before)
        self.term.keys("Escape")
        self.term.wait(lambda s: "› this one" in s and "runs at once" not in s)
        self.visit("·" * 10 + "█" + "·" * 9 + "█▄██ short of processors in 3 of 24 hours")
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)

    def test_no_readings_says_no_readings_yet(self):
        self.keep(1800, {"machine": self.here}, 8.0)
        screen = self.visit("no readings yet")
        self.assertLess(screen.index("sessions at once"), screen.index(f"{ROW} no readings yet"))
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
