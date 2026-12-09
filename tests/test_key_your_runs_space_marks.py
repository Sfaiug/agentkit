"""On `config · your runs · new seats` Space on a row flips the page's own mark of it, at the
row's own effort: an orchestrator's row takes the one orchestrator mark, Space on the one drawn
in use changing nothing, a builder's or reviewer's is marked or unmarked, any row, a model
config.toml no longer holds too, and the page then counts for the team so marked, a role with no
model marked constraining nothing, its first line saying `Marked together`, every row staying in
its opening place under the highlight; config.toml stays byte for byte as it was.  A model
config.toml holds at no effort opens unmarked, as `ak models` draws it, its rows at an effort
recorded staying for Space to mark them, and an unmarked role constrains nothing from opening;
with no row to list, the page holds its tables' headings, ↓ and Space changing nothing.  The key
line reads `↑↓ move   ␣ mark   p models   esc back`.  Black-box: `AK_BIN` in a terminal in every
colour over tests/test_key_your_runs_screen.py's history, with a dead proxy, the highlight read
as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, MODELS, NOTE_100, NOVA, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import AT_100, KEYS, TEAMS, last_line

# nova's rows: at high, then at low, each marked or not
HIGH, LOW = AT_100[3][1:], AT_100[4][1:]
MARKED_NOTE_100 = [
    "tasks: builders with the marked reviewers, reviewers with the marked builders, "
    "orchestrators with",
    "both (any if none), at no other effort",
    *NOTE_100[2:]]


def orchestrated(team, orchestrators):
    """The page with `orchestrators` marked beside bolt and crux: switching orchestrator keeps
    every count (44 tasks, 23 live), only the first line's lead, the orchestrator marks and the
    note change."""
    note = MARKED_NOTE_100 if team == "Marked together" else NOTE_100
    return [AT_100[0].replace("Your team now", team), "", AT_100[2], *orchestrators,
            *AT_100[5:-len(NOTE_100)], *note]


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
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("agentkit · config")
        self.term.keys(*["Down"] * 20, "Enter")
        self.shown = rested(self.term, body[3:4] if lit is None else lit, body)
        self.assertEqual(last_line(self.shown), KEYS)

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)


class YourRunsSpaceMarks(Opened):
    def test_the_only_builder_unmarked_constrains_no_other_table(self):
        self.open()
        rested(self.term, AT_100[7:8], AT_100, "Down", "Down")
        # no builder marked constrains nothing: nova and crux count gale's 19 tasks beside bolt's,
        # though too few for gale's own row
        bolt = "□" + AT_100[7][1:]
        rested(self.term, [bolt], [
            "Marked together: 33 of 63 tasks went live, 5.2 h per task live, 1.9 h of it waiting",
            "", AT_100[2],
            f"● {NOVA} high     43        65%           -           -         -   4.2 h      -",
            *AT_100[4:7], bolt, *AT_100[8:10],
            f"■ Crux 2[ medium{' ' * 12}63        52%     2.2            0%  5.2 h      -",
            AT_100[11], "", *MARKED_NOTE_100], "Space")

    def test_another_orchestrators_row_takes_the_mark(self):
        self.open()
        rested(self.term, AT_100[4:5], AT_100, "Down")
        rested(self.term, ["●" + LOW], orchestrated(
            "Marked together", ["○" + HIGH, "●" + LOW]), "Space")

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
        opened = [*AT_100[:3], "○" + HIGH, *AT_100[4:-len(NOTE_100)], *MARKED_NOTE_100]
        self.open(opened)
        rested(self.term, opened[4:5], opened, "Down")
        rested(self.term, ["●" + LOW], orchestrated(
            "Marked together", ["○" + HIGH, "●" + LOW]), "Space")


class ModelNoLongerConfigured(Opened):
    def history(self):
        # bolt's 20 tasks, all live, and gale's 20 at high, 10 live, each reviewed by crux
        return home_of([("now", 20, 20, {}),
                        ("gale", 20, 10, {"executor": "gale", "executor_effort": "high"})])

    def test_a_model_no_longer_configured_is_marked_at_its_rows_effort(self):
        def body(team, nova, gale, crux, note):
            """The page: its first line `team`, nova's, gale's and crux's rows, then `note`."""
            return [team, "", f"ORCHESTRATOR{' ' * 13}tasks  went live  in the end  answers in"
                    "  left out   time  usage", nova, "", AT_100[6],
                    f"■ Bolt 3 max{' ' * 16}20       100%                75%      1.2  2.8 h      -",
                    gale, "", AT_100[9], crux, "", *note]
        gale = f" gale high{' ' * 17}20        50%                35%      2.1  5.5 h      -"
        opened = body(
            "Your team now: 20 of 20 tasks went live, 2.8 h per task live, 1.0 h of it waiting",
            f"● {NOVA} high     20       100%           -           -         -  2.8 h      -",
            "□" + gale,
            f"■ Crux 2[ medium{' ' * 12}20       100%     0.5            0%  2.8 h      -",
            NOTE_100)
        self.open(opened)
        rested(self.term, opened[7:8], opened, "Down", "Down")
        # gale's 20 tasks at high, 10 live, join the team's beside bolt's
        rested(self.term, ["■" + gale], body(
            "Marked together: 30 of 40 tasks went live, 3.7 h per task live, 1.3 h of it waiting",
            f"● {NOVA} high     40        75%           -           -         -  3.7 h      -",
            "■" + gale,
            f"■ Crux 2[ medium{' ' * 12}40        75%     1.4            0%  3.7 h      -",
            MARKED_NOTE_100), "Space")


class ModelsHeldAtNoEffort(Opened):
    def history(self):
        # a task built by bolt and one by gale at high, each orchestrated by nova, no effort
        # recorded but gale's, each passing crux's one review at none
        return home_of([("bolt", 1, 1, {"orchestrator_effort": None, "executor_effort": None}),
                        ("gale", 1, 1, {"orchestrator_effort": None, "executor": "gale",
                                        "executor_effort": "high"})],
                       lambda run_id, *_: [(run_id, 1, None)])

    def test_with_no_row_to_list_the_page_holds_its_headings_and_keys_change_nothing(self):
        # nova, bolt and crux at a blank effort open unmarked, and no model did a role at an
        # effort recorded in 20 tasks: no row, none highlighted, and ↓ and Space change nothing
        akconfig.write(self.home, {**MODELS, "nova": {**MODELS["nova"], "effort": ""},
                                   "bolt": {**MODELS["bolt"], "exec_effort": ""},
                                   "crux": {**MODELS["crux"], "review_effort": ""}},
                       orchestrator="nova", workers=["bolt"], reviewers=["crux"])
        opened = ["Your team now: 2 tasks", "",
                  *[line for heading in ("ORCHESTRATOR", "BUILDER", "REVIEWER")
                    for line in (f"{heading:<14}{HEADS[heading]}", "")], *MARKED_NOTE_100]
        self.open(opened, lit=[])
        self.term.keys("Down", "Space")
        # the pointer onto `esc back` lights it: once it is lit, ↓ and Space were read
        self.term.type(f"\x1b[<35;{KEYS.index('esc back') + 1};{self.shown.index(KEYS) + 1}M")
        rested(self.term, [KEYS], opened)


if __name__ == "__main__":
    unittest.main()
