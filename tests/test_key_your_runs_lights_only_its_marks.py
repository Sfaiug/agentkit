"""On `config · your runs` a row lights whole under the pointer, as it is pressed: the pointer on its
mark, its name, its numbers, past them or on any folded line of it highlights that row alone, every
line of it, as the keys light it, and a click there flips the page's own mark, config.toml as it
was; the pointer off the rows puts the highlight out, the keys going on from there.
Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_screen.py's
history, with a dead proxy, pointer moves and clicks typed as tests/test_key_one_highlight.py
types them; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, plain
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of
from test_key_one_highlight import BLACK, COMES, SELECTION, click, grounds, lit_rows, point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, AT_40, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line
from test_key_your_runs_screen import BOLT_40, ECHO_40, FULL_40, KEYS_40, NOVA_40


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsLightsOnlyItsMarks(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.written = self.config.read_bytes()

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)

    def open(self, size=(100, 30), env=None):
        """`Your runs` on `c`, drawn in every colour on `size` cells."""
        term = Terminal(self.home, size=size, env={**COLOURED, **(env or {})})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.open("Your runs")
        return term

    def settled(self, term, rows, *keys, body=AT_100, width=100, tail=KEYS):
        """`keys` pressed, `(plain lines, cell looks)` once `body` and `tail` are drawn at rest
        with only `rows` on the selection (nothing lit when `rows` is empty)."""
        if keys:
            term.keys(*keys)
        reads = []

        def ready(_):
            raw = term.screen(colours=True, blank=True)
            shown, lit = read(raw)
            cells = looks(raw)
            reads.append((shown, lit, cells))
            if (lit, body_lines(shown), last_line(shown)) != (rows, body, tail):
                return False
            if any("7" in look for line in cells for _, look in line):
                return False
            if not rows:
                return lit_rows(cells) == {} and grounds(cells) <= {BLACK}
            if rows == [tail]:
                return list(lit_rows(cells)) == [shown.index(tail) + 1] and grounds(cells) <= {BLACK, SELECTION}
            band = list(range(1, width + 1))
            want = {shown.index(row) + 1: band for row in rows}
            return lit_rows(cells) == want and grounds(cells) <= {BLACK, SELECTION}
        term.wait(ready)
        return reads[-1][0], reads[-1][2]

    def test_a_row_lights_and_flips_from_any_cell_of_it(self):
        term = self.open()
        self.settled(term, AT_100[3:4], tail=ORCH_KEYS)
        shown, _ = self.settled(term, AT_100[7:8], "Down", "Down")    # on Bolt
        gale, crux = (shown.index(AT_100[at]) + 1 for at in (8, 11))
        back = (KEYS.index("esc back") + 1, shown.index(KEYS) + 1)
        number_col = shown[gale - 1].index("50%") + 1
        # on gale's name, its numbers, past them and its mark, each move proved read by one to crux
        for col in (4, number_col, 100, 1):
            term.type(point(col, gale))
            self.settled(term, AT_100[8:9])
            term.type(point(4, crux))
            self.settled(term, AT_100[11:12])
        # onto `esc back` that alone is lit, a key going on from crux
        term.type(point(*back))
        self.settled(term, [KEYS])
        self.settled(term, AT_100[8:9], "Up")
        # a click on a name flips the mark, one past the numbers restores it
        term.type(click(4, crux))
        flipped = ["□" + AT_100[11][1:]]
        term.wait(lambda _: read(term.screen(colours=True))[1] == flipped)
        self.assertIn("Marked together:", term.screen())
        term.type(click(100, crux))
        self.settled(term, AT_100[11:12])

    def test_a_folded_row_lights_and_flips_from_any_line_of_it(self):
        term = self.open(FULL_40)
        shown, _ = self.settled(term, NOVA_40, body=AT_40, width=40, tail=ORCH_KEYS)
        bolt = shown.index(BOLT_40[0]) + 1
        # on its name, on a folded line's first column and past its last line's text: every line of
        # it, ↓ between two proving each move read
        for col, line in ((4, 0), (1, 1), (40, 3)):
            term.type(point(col, bolt + line))
            self.settled(term, BOLT_40, body=AT_40, width=40, tail=KEYS_40)
            self.settled(term, AT_40[16:20], "Down", body=AT_40, width=40, tail=KEYS_40)
        term.type(click(1, bolt + 1))
        term.wait(lambda _: read(term.screen(colours=True))[1] == ["□ Bolt 3 max", *BOLT_40[1:]])
        term.type(click(4, bolt))
        self.settled(term, BOLT_40, body=AT_40, width=40, tail=KEYS_40)

    def test_pointing_at_a_mark_turning_a_folded_page_never_fades_onto_another_model(self):
        clock, next_clock = self.home.root / "clock", self.home.root / "clock.next"
        clock.write_text("1000")
        term = self.open((40, FULL_40[1] - 3), env={"AK_MOTION_CLOCK": str(clock)})
        opening = term.wait(lambda screen: ECHO_40[0] in screen and AT_40[0] in screen)
        nova = opening.splitlines().index(NOVA_40[0])
        echo = opening.splitlines().index(ECHO_40[0])
        next_clock.write_text("1010")
        next_clock.replace(clock)
        term.wait(lambda _: grounds(looks(term.screen(colours=True, blank=True))[nova:nova + len(NOVA_40)])
                  == {SELECTION})
        term.type(point(1, echo + 1))
        frames = []

        def turned(_):
            frame = looks(term.screen(colours=True, blank=True))
            frames.append(frame)
            return ([plain(line).rstrip() for line in frame[2:3]] == AT_40[3:4]
                    and [plain(line).rstrip() for line in frame[25:29]] == ECHO_40
                    and grounds(frame[25:29]) == {COMES})
        term.wait(turned)
        frame = frames[-1]
        self.assertEqual([plain(line).rstrip() for line in frame[nova:nova + 3]], AT_40[7:10])
        self.assertEqual(grounds(frame[nova:nova + 3]), {BLACK})


if __name__ == "__main__":
    unittest.main(verbosity=2)
