"""On `config · your runs` Space on a row flips the page's own mark of it, at the
row's own effort: an orchestrator's row takes the one orchestrator mark, Space on the one drawn
in use changing nothing, a builder's or reviewer's is marked or unmarked, any row, a model
config.toml no longer holds too, and the page then counts for the team so marked, a role with no
model marked constraining nothing, its first line saying `Marked together`, every row staying in
its opening place under the highlight; config.toml stays byte for byte as it was.  A model
config.toml holds at no effort opens unmarked, as `ak models` draws it, its rows at an effort
recorded staying for Space to mark them, and an unmarked role constrains nothing from opening,
returning to `Your team` once the marks match those the page opened with; with no row to
list, the page holds its tables' headings, ↓ and Space changing nothing.  The key line reads
`↑↓ move   ␣ in the team or not   esc back`.  Black-box: `AK_BIN` in a terminal in every colour over
tests/test_key_your_runs_screen.py's history, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import MODELS, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import AT_100, KEYS, ORCH_KEYS, TEAMS, counted, last_line

# nova's rows: at high, then at low, each marked or not
HIGH, LOW = AT_100[3][3:], AT_100[4][3:]


TURNED = [*AT_100[:3], "  ○" + HIGH, "  ●" + LOW, *AT_100[5:]]  # no count changes, nor a word


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Opened(unittest.TestCase):
    def history(self):
        """The home whose history the page reads."""
        return home_of(TEAMS)

    def setUp(self):
        self.home = self.history()
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"

    def open(self, body=AT_100, lit=None):
        """`Your runs` on `c`, on 100 by 30 cells, showing `body`, the highlight on `lit` (its
        first row where omitted): the screen's lines `shown`, and config.toml's bytes `written`,
        as they then are."""
        self.written = self.config.read_bytes()
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.open("Your runs")
        self.shown = rested(self.term, body[3:4] if lit is None else lit, body)
        want = ORCH_KEYS if lit == [] or lit is None and body[3].startswith("  ● ") else KEYS
        self.assertEqual(last_line(self.shown), want)

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)


class YourRunsSpaceMarks(Opened):
    def test_the_only_builder_unmarked_constrains_no_other_table(self):
        self.open()
        rested(self.term, AT_100[7:8], AT_100, "Down", "Down")
        # no builder marked constrains nothing: nova and crux count gale's 20 tasks beside bolt's
        counted(self.term, "Marked together: 33 of 64", "●44 ○20 □44 □20 ■64 □30", "Space")

    def test_a_model_no_longer_configured_is_marked_at_its_rows_effort(self):
        self.open()
        rested(self.term, AT_100[8:9], AT_100, *["Down"] * 3)
        # gale's 20 tasks at high, 10 live, join the team's beside bolt's
        counted(self.term, "Marked together: 33 of 64", "●44 ○20 ■44 ■20 ■64 □30", "Space")

    def test_another_orchestrators_row_takes_the_mark(self):
        self.open()
        rested(self.term, AT_100[4:5], AT_100, "Down")
        rested(self.term, ["  ●" + LOW], TURNED, "Space")

    def test_space_on_the_one_in_use_leaves_the_page_and_the_config(self):
        self.open()
        self.term.keys("Space")
        # the pointer onto the row under it moves the highlight there: once it is there, Space
        # was read
        self.term.type(f"\x1b[<35;1;{self.shown.index(AT_100[4]) + 1}M")
        rested(self.term, AT_100[4:5], AT_100)

    def test_a_model_held_at_no_effort_opens_unmarked_and_space_marks_it(self):
        # nova at a blank effort opens unmarked, its rows at high and low there, and Space marks
        # the one at low
        akconfig.write(self.home, {**MODELS, "nova": {**MODELS["nova"], "effort": ""}},
                       orchestrator="nova", workers=["bolt"], reviewers=["crux"])
        opened = [*AT_100[:3], "  ○" + HIGH, *AT_100[4:]]
        self.open(opened)
        rested(self.term, opened[4:5], opened, "Down")
        rested(self.term, ["  ●" + LOW], TURNED, "Space")


def held_at_no_effort(home):
    """`home`'s config.toml holding nova, bolt and crux, the team now, at a blank effort."""
    akconfig.write(home, {**MODELS, "nova": {**MODELS["nova"], "effort": ""},
                          "bolt": {**MODELS["bolt"], "exec_effort": ""},
                          "crux": {**MODELS["crux"], "review_effort": ""}},
                   orchestrator="nova", workers=["bolt"], reviewers=["crux"])


class ModelsHeldAtNoEffort(Opened):
    def history(self):
        # bolt's 20 tasks and gale's 20 at high, each orchestrated by nova at high, live and
        # passing crux's one review at medium in 2.8 h
        return home_of([("bolt", 20, 20, {}),
                        ("gale", 20, 20, {"executor": "gale", "executor_effort": "high"})],
                       lambda run_id, *_: [(run_id, 1, "medium")])

    def test_after_a_mark_only_the_marked_count_and_every_row_stays(self):
        # nova, bolt and crux at a blank effort open unmarked, so no role constrains another at
        # opening either, and marking and clearing bolt returns to that opening page, each row all
        # live, passing its one review, in an hour of building and half of one of reviewing
        held_at_no_effort(self.home)
        opened = """\
  Your team   40 tasks    100% merged    1.5 h of work a merged task

  orchestrates                tasks  merged           missed asks            time                $
  ○ Acme Nova 7 Plus high        40  ━━━━━━━━━━ 100%            –               –                –

  builds                      tasks  merged               reviews            time                $
  □ Bolt 3           max         20  ━━━━━━━━━━ 100%          1.0           1.0 h                –
  □ gale             high        20  ━━━━━━━━━━ 100%          1.0           1.0 h                –

  reviews                     tasks  merged           broke later            time                $
  □ Crux 2[          medium      40  ━━━━━━━━━━ 100%           0%           0.5 h                –
""".splitlines()
        self.open(opened)
        # bolt marked alone narrows to bolt's 20 tasks, and clearing it restores the opening 40
        counted(self.term, "Marked together: 20 of 20", "○20 ■20 □20 □20", "Down", "Space")
        rested(self.term, opened[6:7], opened, "Space")
        # nova alone counts both builders' tasks; bolt then narrows it back to its 20, then crux
        counted(self.term, "Your team: 40 of 40", "●40 □20 □20 □40", "Up", "Space")
        counted(self.term, "Marked together: 20 of 20", "●20 ■20 □20 □20", "Down", "Space")
        counted(self.term, "Marked together: 20 of 20", "●20 ■20 □20 ■20", "Down", "Down", "Space")


class NoRowToList(Opened):
    def history(self):
        return home_of([])

    def test_with_no_row_to_list_the_page_holds_its_headings_and_keys_change_nothing(self):
        # the team now held at no effort, and no run: no row, none highlighted, and ↓ and Space
        # change nothing
        held_at_no_effort(self.home)
        opened = """\
  Your team   no tasks yet

  orchestrates   tasks  merged                    missed asks                     time           $

  builds         tasks  merged              passed 1st review      reviews        time           $

  reviews        tasks  merged           issues  false alarms  broke later        time           $
""".splitlines()
        self.open(opened, lit=[])
        self.term.keys("Down", "Space")
        # the pointer onto `esc back` lights it: once it is lit, ↓ and Space were read
        self.term.type(f"\x1b[<35;{ORCH_KEYS.index('esc back') + 1};{self.shown.index(ORCH_KEYS) + 1}M")
        rested(self.term, [ORCH_KEYS], opened)


if __name__ == "__main__":
    unittest.main()
