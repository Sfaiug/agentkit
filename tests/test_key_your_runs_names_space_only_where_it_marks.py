"""On `config · your runs` the key line names `␣ in the team or not` exactly while Space would turn
the mark of the keys' row: on every row but the orchestrator in use, at every size, as the row's
first line is always on the page (at 40 by 7 and 40 by 6 it alone is); Space, a click on those
words and a click on the row then turn it.  They take no body line from the orchestrator in use on
24 by 7, and the pointer on the key line leaves the row lit: a click on them there turns the mark
too, one on `esc back` goes back to `config`.  ↓ on the last row leaves it lit though a line under
it is out of view.
config.toml is never written.

Black-box: `AK_BIN` in a terminal in every colour over `tests/test_key_your_runs_screen.py`'s
history, with a dead proxy, pointer moves and clicks typed as `tests/test_key_one_highlight.py`
types them.  Fails on main and against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_names_plans_without_a_price import PROVIDERS
from test_key_models_own_tables import MODELS, home_of, used_home
from test_key_one_highlight import click, point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line
from test_key_your_runs_screen import AT_40, KEYS_40, counted


def settled(term, rows, body, tail, *keys):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` with
    key line `tail`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsNamesSpaceOnlyWhereItMarks(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.written = self.config.read_bytes()

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)

    def open_your_runs(self, size):
        """`Your runs` on `c`, drawn in every colour on `size` cells."""
        term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane,
                        "sleep 86400", server=SERVER)
        term.open("Your runs")
        return term

    def test_space_and_the_key_line_turn_the_last_row_s_mark_wherever_the_pointer_is(self):
        # 120 by 8 holds two body lines: the last row (crux) stands over the blank line under it,
        # and ↓ there leaves it so, the line on the plan without a price out of view.
        self.home = used_home()
        self.addCleanup(self.home.close)
        self.config = akconfig.write(
            self.home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"],
            settings={"money": {"currency": "EUR"}}, providers=PROVIDERS)
        self.written = self.config.read_bytes()
        page = self.home.ak("models", env={**ENV, "COLUMNS": "120"}).out.splitlines()
        crux = page[-3:-2]
        opened = [*crux, ""]
        term = self.open_your_runs((120, 30))
        term.wait(lambda _: read(term.screen(colours=True))[1])
        term.resize(120, 8)
        nova = next(at for at, line in enumerate(page) if "●" in line)
        settled(term, page[nova:nova + 1], page[nova - 1:nova + 1], ORCH_KEYS)
        settled(term, crux, opened, KEYS, *["Down"] * 2)
        back = settled(term, crux, opened, KEYS, "Down")
        crux_open = crux[0].replace("■", "□")
        marked = settled(term, [crux_open], [crux_open, ""], KEYS, "Space")
        term.type(click(1, marked.index(crux_open) + 1))
        settled(term, crux, opened, KEYS)
        # Clicking Space's words on the key line also flips it while they are offered, and clicking
        # the mark restores it again.
        keys_row = back.index(KEYS) + 1
        term.type(click(KEYS.index("␣") + 1, keys_row))      # where the pointer then rests, lit too
        marked = settled(term, [crux_open, KEYS], [crux_open, ""], KEYS)
        term.type(click(1, marked.index(crux_open) + 1))
        settled(term, crux, opened, KEYS)
        # Hovering the key line keeps its targets in place: clicking Space's words turns the mark
        # of the row, lit still, and clicking `esc back` returns to config, its `Your runs`
        # row under a title that is not Your runs'.
        mark_col = KEYS.index("␣") + 2
        term.type(point(mark_col, keys_row))
        settled(term, [*crux, KEYS], opened, KEYS)
        term.type(click(mark_col, keys_row))
        settled(term, [crux_open, KEYS], [crux_open, ""], KEYS)
        esc_col = KEYS.index("esc back") + 2
        term.type(point(esc_col, keys_row))
        settled(term, [crux_open, KEYS], [crux_open, ""], KEYS)
        term.type(click(esc_col, keys_row))
        term.wait(lambda shown: "Your runs" in shown and "your runs" not in lines(shown)[0])

    def test_at_every_size_every_row_but_the_orchestrator_in_use_names_space(self):
        term = self.open_your_runs((100, 30))
        settled(term, AT_100[3:4], AT_100, ORCH_KEYS)
        # 24 by 7 wraps the full key line to 3 rows, but the in-use orchestrator's 1-line key line
        # keeps its one body row visible.
        term.resize(24, 7)
        orch = "  ● Acme… high       75%"
        settled(term, [orch], [orch], ORCH_KEYS)

        def on(row):
            """Whether the highlight is on `row` alone, the key line under it naming Space."""
            shown, lit = read(term.screen(colours=True))
            return lit == [row] and shown[shown.index(row) + 1:][:3] == [
                "", KEYS[:-len(KEYS_40) - 1], KEYS_40]
        # 40 by 7 and 40 by 6 hold one body line: the first of each of the 5 rows under it
        named = [line for line in AT_40 if line[2:3] in tuple("○■□")]
        for height, key, rows in ((7, "Down", named), (6, "Up", named[-2::-1])):
            term.resize(40, height)
            for row in rows:
                term.keys(key)
                term.wait(lambda _: on(row))
        # the last, nova at low, takes the orchestrator's mark there
        term.keys("Space")
        term.resize(100, 30)
        counted(term, "Your team: 23 of 44", "○24 ●20 ■44 □20 ■44 □30")


if __name__ == "__main__":
    unittest.main(verbosity=2)
