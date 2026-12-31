"""A seat gone between two draws fades out on the ak screen: `theta`, between `acme` and `beta`,
stopped from outside the menu, part way through `motion.LEAVES` stands on its row in the
characters it had, each in a colour between its own and the background, `beta`'s row as it was;
past it the screen is the one `ak` opened afresh on that home shows.  Stopped in the refresh a
fourth seat begins in, or another seat changes project in, `theta` goes at once.

The owner (28 Nov 2026): "the row fades only when nothing else in the list changes at that
moment, otherwise it goes at once."  Black-box: the program `AK_BIN` names, in a person's
terminal (tests/fixtures/akterm.py) on the injected motion clock (tests/fixtures/clock.py), over
tests/fixtures/akseat.py's seats, each update it writes read by `pipe-pane`; the screen is
judged as tmux holds it, colours and all, only at moments the clock is held at.
"""

import re
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, clock, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import looks, plain, settled
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal

LEAVES = 0.2                    # motion.LEAVES
OPENED = 1000.0                 # the moment the clock stands at
ORDER = ("acme", "theta", "beta", "delta")      # the seats, numbered in this order
SIZE, ENV = (100, 30), {"COLORTERM": "truecolor"}
UPDATE = re.compile(r"\x1b\[\?2026h(.*?)\x1b\[\?2026l", re.S)
CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def rgb(shown, ground=38):
    """A cell's look's colour of `ground`, 38 its text's or 48 its background's, as (R, G, B)."""
    return next((tuple(map(int, part.split(";")[2:])) for part in shown
                 if part.startswith(f"{ground};2;")), None)


def between(colour, start, end):
    """Whether `colour` is neither `start` nor `end`, each channel between theirs."""
    return None not in (colour, start, end) and colour not in (start, end) and all(
        min(a, b) <= c <= max(a, b) for c, a, b in zip(colour, start, end))


def fading(line, was):
    """Whether `line` shows what `was` did, each cell but a blank in a colour between the one it
    had and the background it was on."""
    return plain(line) == plain(was) and all(
        between(rgb(now), rgb(then), rgb(then, 48))
        for (char, now), (_, then) in zip(line, was) if char != " ")


def row(rows, name):
    """The screen row, from 0, seat `name` is numbered on; None where it has none."""
    return next((n for n, line in enumerate(rows)
                 if re.match(rf"[› ] +\d +{name} ", plain(line))), None)


class AkScreen:
    """A home of `acme` and `beta` on the held motion clock, where `seat` starts one in its place
    in ORDER, and ak's screen opened on it."""

    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        akconfig.write(self.home, {"fable": "claude"})
        self.made = int(time.time()) - 600
        for name in ("acme", "beta"):
            self.seat(name)
        clock.standing(self.home, "AK_MOTION_CLOCK", OPENED)

    def seat(self, name):
        """`name` started from outside the menu, numbered in its place in ORDER."""
        Seat(self.home, name, model="fable", cwd=self.home.path / "code/acme",
             record={"created": self.made + ORDER.index(name)})

    def open(self):
        """ak's screen in a terminal of its own, its looks once it rests."""
        term = Terminal(self.home, size=SIZE, env=ENV)
        return term, settled(term, "esc leave")

    def at(self, seconds):
        """ak's motion at `seconds` from now on, its clock's file swapped whole."""
        moment = Path(self.home.env["AK_MOTION_CLOCK"])
        moment.with_suffix(".new").write_text(repr(seconds))
        moment.with_suffix(".new").replace(moment)

    def shows(self, term, test):
        """The terminal's looks once `test` of them holds: tmux may be read part way through a
        frame."""
        deadline = time.monotonic() + 30
        while True:
            rows = looks(term.screen(colours=True))
            if test(rows):
                return rows
            self.assertLess(time.monotonic(), deadline, f"never so:\n{term.screen()}")
            time.sleep(0.05)

    def pipe(self, term):
        """Every update `term`'s program writes from here on, kept in `self.raw` as written."""
        self.raw = self.home.root / "raw"
        self.raw.touch()
        self.menu_start = 0
        self.home.tmux("pipe-pane", "-t", term.pane, f"cat >{self.raw}", server=SERVER)

    def updates(self):
        """Each complete update's position and text, leaving the recording whole for replay."""
        raw = self.raw.read_bytes().decode("utf-8", "replace")
        for update in UPDATE.finditer(raw, self.menu_start):
            yield update.start(), CSI.sub("", update[1])

    def stop(self, name):
        """`name` stopped from outside the menu."""
        done = self.home.ak("orch", "stop", name)
        self.assertEqual(done.code, 0, done.err)

    def file(self, name, project):
        """`name` filed under `project` from outside the menu."""
        done = self.home.ak("orch", "project", name, project)
        self.assertEqual(done.code, 0, done.err)

    def repos(self, *names):
        """Initialised project checkouts under `~/code`."""
        for name in names:
            done = self.home.run("git", "init", "-q", str(self.home.path / "code" / name))
            self.assertEqual(done.code, 0, done.err)

    def begun(self):
        """Whether the fade has written its first frame: theta's row as it stood, none of acme's."""
        return any("theta" in text and "acme" not in text for _, text in self.updates())

    def in_one_read(self, change):
        """ak's screen, `change()` made while it reads nothing -- on the past screen `p` opens on
        a seat stopped before -- so back from there one read finds all of it, each update the
        screen back writes kept (`pipe`)."""
        Seat(self.home, "zeta", model="fable", cwd=self.home.path / "code/acme", alive=False)
        self.home.write(".agentkit/state/seat-zeta.json",
                        {"stopped_at": time.time() - 60, "closed_by_owner": True})
        term, _ = self.open()
        term.keys("p")
        term.wait("⏎ open again")
        change()
        self.pipe(term)
        term.keys("Escape")

        # Past sessions can redraw the newly stopped theta without acme before Esc lands.
        # Keep the first main-screen update itself, even if the pipe has already written more.
        def back(_):
            for start, text in self.updates():
                if "esc leave" in text:
                    self.menu_start = start
                    return True
        term.wait(back)
        return term


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASeatGoneFadesOut(AkScreen, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.seat("theta")

    def test_theta_fades_where_it_stood_and_then_the_screen_is_the_one_ak_opens(self):
        term, before = self.open()
        theta, beta = row(before, "theta"), row(before, "beta")
        self.pipe(term)
        self.stop("theta")
        term.wait(lambda _: self.begun())
        self.at(OPENED + LEAVES / 2)
        self.shows(term, lambda rows: fading(rows[theta], before[theta])
                   and rows[beta] == before[beta])
        self.at(OPENED + LEAVES + 0.05)
        self.shows(term, lambda rows: row(rows, "beta") == theta
                   and not any("theta" in plain(line) for line in rows))
        fresh, _ = self.open()
        self.shows(term, lambda rows: rows == looks(fresh.screen(colours=True)))

    def test_theta_stopped_as_a_fourth_seat_begins_goes_at_once(self):
        term = self.in_one_read(lambda: (self.stop("theta"), self.seat("delta")))
        shown = self.shows(term, lambda rows: row(rows, "delta") is not None)
        self.assertFalse([plain(line) for line in shown if "theta" in plain(line)])

    def test_theta_stopped_as_beta_changes_project_goes_at_once(self):
        self.repos("acme", "atoll")
        for name, project in (("acme", "acme"), ("beta", "acme"), ("theta", "atoll")):
            self.file(name, project)
        term = self.in_one_read(lambda: (self.file("beta", "atoll"), self.stop("theta")))
        shown = self.shows(term, lambda rows: row(rows, "theta") is None
                           and any(plain(line) == "atoll" for line in rows)
                           and next(n for n, line in enumerate(rows)
                                    if plain(line) == "atoll") < row(rows, "beta"))
        self.assertFalse(self.begun())
        self.assertFalse([plain(line) for line in shown if "theta" in plain(line)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
