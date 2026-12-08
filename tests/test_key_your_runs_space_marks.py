"""On `config · your runs · new seats` Space on a row flips the page's own mark of it, at the
row's own effort: an orchestrator's row takes the one orchestrator mark, Space on the one drawn
in use changing nothing, a builder's or reviewer's is marked or unmarked, any row, a model
config.toml no longer holds too, and the page then counts for the team so marked, a role with no
model marked constraining nothing, its first line saying `Marked together`, every row staying in
its opening place under the highlight; config.toml stays byte for byte as it was.  A model
config.toml holds at no effort opens counted but unmarked, as `ak models` draws it, its row
staying for Space to mark it; once a mark changes, only those drawn count (a role with none
marked constraining nothing), the team now again only when the marks equal it with no blank-effort
model or empty role.  The key line reads
`↑↓ move   ␣ mark   ⏎ open   p models   esc back`.  Black-box: `AK_BIN` in a terminal in every
colour over tests/test_key_models_own_tables.py's history, with a dead proxy, the highlight read
as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, MODELS, NOTE_100, NOVA, TEAMS, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import AT_100, KEYS, last_line

# nova's rows: at high, then where no effort was recorded, each marked or not
HIGH, UNRECORDED = AT_100[3][1:], AT_100[4][1:]
MARKED_NOTE_100 = [
    "tasks: those begun with the models marked in the other two roles "
    "(any if none), at no other effort",
    *NOTE_100[1:]]


def unrecorded(team, orchestrators):
    """The page counting nova where no effort was recorded beside bolt and crux, those 20 tasks,
    5 live, its first line starting `team`, the orchestrators' rows `orchestrators`; gale and
    echo stay with 0 tasks."""
    note = MARKED_NOTE_100 if team == "Marked together" else NOTE_100
    return [f"{team}: 5 of 20 tasks went live, 11.0 h per task live, 4.0 h of it waiting", "",
            AT_100[2], *orchestrators, "",
            f"BUILDER{' ' * 18}tasks  went live  passed 1st review  reviews    time  usage",
            f"■ Bolt 3 max{' ' * 16}20        25%                15%      2.6  11.0 h      -",
            f"□ gale high{' ' * 18}0", "",
            f"REVIEWER{' ' * 17}tasks  went live  issues  false alarms    time  usage",
            f"■ Crux 2[ medium{' ' * 12}20        25%     3.2            0%  11.0 h      -",
            f"□ echo medium{' ' * 16}0", "", *note]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Opened(unittest.TestCase):
    def history(self):
        """The home whose history the page reads."""
        return home_of(TEAMS)

    def setUp(self):
        self.home = self.history()
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"

    def open(self, body=AT_100):
        """`Your runs` on `c`, on 100 by 30 cells, showing `body`, the highlight on its first
        row: the screen's lines `shown`, and config.toml's bytes `written`, as they then are."""
        self.written = self.config.read_bytes()
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("agentkit · config")
        self.term.keys(*["Down"] * 20, "Enter")
        self.shown = rested(self.term, body[3:4], body)
        self.assertEqual(last_line(self.shown), KEYS)

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)


class YourRunsSpaceMarks(Opened):
    def test_the_only_builder_unmarked_constrains_no_other_table(self):
        self.open()
        rested(self.term, AT_100[7:8], AT_100, "Down", "Down")
        # no builder marked constrains nothing: nova and crux count gale's 19 tasks beside bolt's
        bolt = "□" + AT_100[7][1:]
        rested(self.term, [bolt], [
            "Marked together: 33 of 63 tasks went live, 5.2 h per task live, 1.9 h of it waiting",
            "", AT_100[2],
            f"● {NOVA} high     43        65%           -           -         -   4.2 h      -",
            *AT_100[4:7], bolt, *AT_100[8:11],
            f"■ Crux 2[ medium{' ' * 12}63        52%     2.2            0%  5.2 h      -",
            AT_100[12], "", *MARKED_NOTE_100], "Space")

    def test_a_model_no_longer_configured_is_marked_at_its_rows_effort(self):
        self.open()
        rested(self.term, AT_100[8:9], AT_100, *["Down"] * 3)
        # gale's 19 tasks at high, 10 live, join the team's beside bolt's
        gale = "■" + AT_100[8][1:]
        rested(self.term, [gale], [
            "Marked together: 33 of 63 tasks went live, 5.2 h per task live, 1.9 h of it waiting",
            "", AT_100[2],
            f"● {NOVA} high     43        65%           -           -         -   4.2 h      -",
            *AT_100[4:8], gale, "", AT_100[10],
            f"■ Crux 2[ medium{' ' * 12}63        52%     2.2            0%  5.2 h      -",
            AT_100[12], "", *MARKED_NOTE_100], "Space")

    def test_an_orchestrators_row_of_no_effort_recorded_takes_the_mark(self):
        self.open()
        rested(self.term, AT_100[4:5], AT_100, "Down")
        rested(self.term, ["●" + UNRECORDED], unrecorded(
            "Marked together", ["○" + HIGH, "●" + UNRECORDED]), "Space")

    def test_space_on_the_one_in_use_leaves_the_page_and_the_config(self):
        self.open()
        self.term.keys("Space")
        # the pointer onto the row under it moves the highlight there: once it is there, Space
        # was read
        self.term.type(f"\x1b[<35;1;{self.shown.index(AT_100[4]) + 1}M")
        rested(self.term, AT_100[4:5], AT_100)

    def test_a_model_held_at_no_effort_opens_unmarked_and_space_marks_it(self):
        # nova at a blank effort: a run launched now records none, so the team counts nova's
        # tasks of none recorded, its row drawn as `ak models` draws it, unmarked
        akconfig.write(self.home, {**MODELS, "nova": {**MODELS["nova"], "effort": ""}},
                       orchestrator="nova", workers=["bolt"], reviewers=["crux"])
        opened = unrecorded("Your team now", ["○" + HIGH, "○" + UNRECORDED])
        self.open(opened)
        rested(self.term, opened[4:5], opened, "Down")
        rested(self.term, ["●" + UNRECORDED], unrecorded(
            "Marked together", ["○" + HIGH, "●" + UNRECORDED]), "Space")


class ModelsHeldAtNoEffort(Opened):
    def history(self):
        # a task built by bolt and one by gale at high, each orchestrated by nova, no effort
        # recorded but gale's, each passing crux's one review at none
        return home_of([("bolt", 1, 1, {"orchestrator_effort": None, "executor_effort": None}),
                        ("gale", 1, 1, {"orchestrator_effort": None, "executor": "gale",
                                        "executor_effort": "high"})],
                       lambda run_id, *_: [(run_id, 1, None)])

    def test_after_a_mark_only_the_marked_count_and_every_row_stays(self):
        # nova, bolt and crux at a blank effort: a run launched now records none, so the team
        # counts their tasks of none recorded, their rows drawn as `ak models` draws them,
        # unmarked
        akconfig.write(self.home, {**MODELS, "nova": {**MODELS["nova"], "effort": ""},
                                   "bolt": {**MODELS["bolt"], "exec_effort": ""},
                                   "crux": {**MODELS["crux"], "review_effort": ""}},
                       orchestrator="nova", workers=["bolt"], reviewers=["crux"])

        def body(team, nova, builders, crux):
            """The page, its first line `team`, its rows (mark, name, tasks)."""
            note = MARKED_NOTE_100 if team.startswith("Marked together") else NOTE_100
            return [team, "", *[line for heading, rows in (
                ("ORCHESTRATOR", [nova]), ("BUILDER", builders), ("REVIEWER", [crux]))
                for line in [f"{heading:<20}{HEADS[heading]}",
                             *(f"{mark} {name:<22}{tasks}" for mark, name, tasks in rows), ""]],
                    *note]
        opened = body("Your team now: 1 task", ("○", NOVA, 1),
                      [("□", "Bolt 3", 1), ("□", "gale high", 1)], ("□", "Crux 2[", 1))
        self.open(opened)
        # bolt marked alone leaves orchestrator and reviewer unconstrained, and gale's row stays
        marked = body("Marked together: 1 task", ("○", NOVA, 1),
                      [("■", "Bolt 3", 1), ("□", "gale high", 1)], ("□", "Crux 2[", 1))
        rested(self.term, marked[6:7], marked, "Down", "Space")
        # clearing bolt leaves no role marked, so nothing constrains nova or crux (both count 2)
        cleared = body("Marked together: 2 tasks", ("○", NOVA, 2),
                       [("□", "Bolt 3", 1), ("□", "gale high", 1)], ("□", "Crux 2[", 2))
        rested(self.term, cleared[6:7], cleared, "Space")
        # nova alone counts both builders' tasks; bolt then narrows it back to its one, then crux
        marked = body("Marked together: 2 tasks", ("●", NOVA, 2),
                      [("□", "Bolt 3", 1), ("□", "gale high", 1)], ("□", "Crux 2[", 2))
        rested(self.term, marked[3:4], marked, "Up", "Space")
        marked = body("Marked together: 1 task", ("●", NOVA, 1),
                      [("■", "Bolt 3", 1), ("□", "gale high", 1)], ("□", "Crux 2[", 1))
        rested(self.term, marked[6:7], marked, "Down", "Space")
        marked = body("Marked together: 1 task", ("●", NOVA, 1),
                      [("■", "Bolt 3", 1), ("□", "gale high", 1)], ("■", "Crux 2[", 1))
        rested(self.term, marked[10:11], marked, "Down", "Down", "Space")


if __name__ == "__main__":
    unittest.main()
