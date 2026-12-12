"""On `config · your runs` only a row's mark lights under the pointer, as on `c`: the pointer on a
model's name, its numbers or any folded line of its row is as blank space (no highlight on any
row, nothing lit, a key after that bringing the highlight back on the row it was on); the pointer
on a row's mark highlights that row alone, as the keys light it; a click on a name or folded line
changes nothing, while a click on a mark flips the page's own mark, config.toml as it was.
Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_screen.py's
history, with a dead proxy, pointer moves and clicks typed as tests/test_key_one_highlight.py
types them; fails on main and against /bin/false."""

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
from test_key_your_runs_screen import BOLT_40, ECHO_40, GALE_40, NOVA_40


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
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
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

    def test_only_a_rows_mark_lights_and_flips_on_click(self):
        term = self.open()
        self.settled(term, AT_100[3:4], tail=ORCH_KEYS)
        shown, _ = self.settled(term, AT_100[7:8], "Down", "Down")    # on Bolt
        bolt, gale, crux = (shown.index(AT_100[at]) + 1 for at in (7, 8, 11))
        back = (KEYS.index("esc back") + 1, shown.index(KEYS) + 1)
        number_col = shown[gale - 1].index("50%") + 1
        # pointer on a model's name: no highlight on any row, nothing lit
        term.type(point(4, gale))
        self.settled(term, [])
        # prove the next move is read: onto `esc back`, then onto the model's numbers
        term.type(point(*back))
        self.settled(term, [KEYS])
        term.type(point(number_col, gale))
        self.settled(term, [])
        # a key after that brings the highlight back on the row it was on (Bolt), without flipping
        _, cells = self.settled(term, AT_100[7:8], "Space")
        self.assertEqual(lit_rows(cells), {bolt: list(range(1, 101))})
        # pointer on a row's mark: that row highlighted, one highlight only
        term.type(point(1, crux))
        _, cells = self.settled(term, AT_100[11:12])
        self.assertEqual(lit_rows(cells), {crux: list(range(1, 101))})
        # click on a name changes nothing (both with keys holding a row and from blank space)
        self.settled(term, AT_100[8:9], "Up")
        term.type(click(4, crux) + point(*back))
        self.settled(term, [KEYS])
        term.type(point(4, crux))
        self.settled(term, [])
        term.type(click(4, crux) + point(*back))
        self.settled(term, [KEYS])
        # click on a mark flips it; clicking again restores it
        term.type(click(1, crux))
        flipped = ["□" + AT_100[11][1:]]
        term.wait(lambda _: read(term.screen(colours=True))[1] == flipped)
        self.assertIn("Marked together:", term.screen())
        term.type(click(1, crux))
        _, cells = self.settled(term, AT_100[11:12])
        self.assertEqual(lit_rows(cells), {crux: list(range(1, 101))})

    def test_folded_lines_are_as_blank_space_under_the_pointer(self):
        term = self.open((40, 58))
        shown, _ = self.settled(term, NOVA_40, body=AT_40, width=40, tail=ORCH_KEYS)
        bolt = shown.index(BOLT_40[0]) + 1
        # pointer on a folded row's name: blank space, nothing lit
        term.type(point(4, bolt))
        self.settled(term, [], body=AT_40, width=40, tail=ORCH_KEYS)
        # pointer on its mark: every folded line of that row highlighted, one highlight only
        term.type(point(1, bolt))
        _, cells = self.settled(term, BOLT_40, body=AT_40, width=40)
        self.assertEqual(lit_rows(cells), {row: list(range(1, 41)) for row in range(bolt, bolt + 4)})
        # pointer on a folded line (column 1 included): blank space, nothing lit
        term.type(point(1, bolt + 1))
        self.settled(term, [], body=AT_40, width=40)
        # click on a folded line changes nothing; Space brings the highlight back on Bolt
        term.type(click(1, bolt + 1))
        self.settled(term, BOLT_40, "Space", body=AT_40, width=40)
        # click on its mark flips it (the wrapped team line grows by one row, moving Bolt down)
        term.type(click(1, bolt))
        flipped = []
        term.wait(lambda _: flipped.append(read(term.screen(colours=True)))
                  or flipped[-1][1] == ["□ Bolt 3 max", *BOLT_40[1:]])
        bolt_after = flipped[-1][0].index("□ Bolt 3 max") + 1
        term.type(click(1, bolt_after))
        self.settled(term, BOLT_40, body=AT_40, width=40)

    def test_pointing_at_a_mark_turning_a_folded_page_never_fades_onto_another_model(self):
        # 40 by 42 on a held motion clock: pointing at echo's mark turns the page so Gale's
        # folded lines land where Nova's stood; Nova's fading highlight never bleeds onto Gale
        clock, next_clock = self.home.root / "clock", self.home.root / "clock.next"
        clock.write_text("1000")
        term = self.open((40, 42), env={"AK_MOTION_CLOCK": str(clock)})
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
            return ([plain(line).rstrip() for line in frame[2:3]] == AT_40[16:17]
                    and [plain(line).rstrip() for line in frame[17:20]] == ECHO_40
                    and grounds(frame[17:20]) == {COMES})
        term.wait(turned)
        frame = frames[-1]
        self.assertEqual([plain(line).rstrip() for line in frame[nova + 1:nova + 4]], GALE_40[1:])
        self.assertEqual(grounds(frame[nova + 1:nova + 4]), {BLACK})


if __name__ == "__main__":
    unittest.main(verbosity=2)
