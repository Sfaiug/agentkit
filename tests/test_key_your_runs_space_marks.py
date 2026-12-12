"""On `config · your runs · new seats` Space on a row flips the page's own mark of it, at the
row's own effort: an orchestrator's row takes the one orchestrator mark, Space on the one drawn
in use changing nothing, a builder's or reviewer's is marked or unmarked, any row, a model
config.toml no longer holds too, and the page then counts for the team so marked, a role with no
model marked constraining nothing, its first line saying `Marked together`, every row staying in
its opening place under the highlight; config.toml stays byte for byte as it was.  A model
config.toml holds at no effort opens unmarked, as `ak models` draws it, its rows at an effort
recorded staying for Space to mark them, and an unmarked role constrains nothing from opening,
returning to `Your team now` once the marks match those the page opened with; with no row to
list, the page holds its tables' headings, ↓ and Space changing nothing.  The key line reads
`↑↓ move   ␣ mark   esc back`.  Black-box: `AK_BIN` in a terminal in every colour over
tests/test_key_your_runs_screen.py's history, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, MODELS, NOTE_100, NOVA, WENT_LIVE, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import AT_100, KEYS, ORCH_KEYS, TEAMS, last_line

# nova's rows: at high, then at low, each marked or not
HIGH, LOW = AT_100[3][1:], AT_100[4][1:]
MARKED_NOTE_100 = [
    "tasks: builders with the marked reviewers, reviewers with the marked builders, "
    "orchestrators with",
    f"both (any if none), at no other effort · {WENT_LIVE}",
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

    def open(self, body=AT_100, lit=None, width=100):
        """`Your runs` on `c`, on `width` by 30 cells, showing `body`, the highlight on `lit` (its
        first row where omitted): the screen's lines `shown`, and config.toml's bytes `written`,
        as they then are."""
        self.written = self.config.read_bytes()
        self.term = Terminal(self.home, size=(width, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("agentkit · config")
        self.term.keys(*["Down"] * 20, "Enter")
        self.shown = rested(self.term, body[3:4] if lit is None else lit, body)
        want = ORCH_KEYS if lit == [] or lit is None and body[3].startswith("● ") else KEYS
        self.assertEqual(last_line(self.shown), want)

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)


class YourRunsSpaceMarks(Opened):
    def test_the_only_builder_unmarked_constrains_no_other_table(self):
        self.open()
        rested(self.term, AT_100[7:8], AT_100, "Down", "Down")
        # no builder marked constrains nothing: nova and crux count gale's 20 tasks beside bolt's
        bolt = "□" + AT_100[7][1:]
        rested(self.term, [bolt], [
            "Marked together: 33 of 64 tasks went live, 2.9 h of work and 2.4 h of wait per task live",
            "", AT_100[2],
            f"● {NOVA} high     44  64% 49–76           -           -            -  2.4 h  2.0 h      -",
            *AT_100[4:7], bolt, *AT_100[8:11],
            f"■ Crux 2[ medium{' ' * 12}64  52% 40–63     2.2            0%  2.9 h  2.4 h      -",
            AT_100[12], "", *MARKED_NOTE_100], "Space")

    def test_a_model_no_longer_configured_is_marked_at_its_rows_effort(self):
        self.open()
        rested(self.term, AT_100[8:9], AT_100, *["Down"] * 3)
        # gale's 20 tasks at high, 10 live, join the team's beside bolt's
        gale = "■" + AT_100[8][1:]
        rested(self.term, [gale], [
            "Marked together: 33 of 64 tasks went live, 2.9 h of work and 2.4 h of wait per task live",
            "", AT_100[2],
            f"● {NOVA} high     44  64% 49–76           -           -            -  2.4 h  2.0 h      -",
            *AT_100[4:8], gale, "", AT_100[10],
            f"■ Crux 2[ medium{' ' * 12}64  52% 40–63     2.2            0%  2.9 h  2.4 h      -",
            AT_100[12], "", *MARKED_NOTE_100], "Space")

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
        # opening either, and marking and clearing bolt returns to that opening page
        held_at_no_effort(self.home)
        # each row all live, its range by its tasks, passing its one review, in 1.5 h work and
        # 1.2 h wait: 5 cells each
        live = {20: "100% 84–100", 40: "100% 91–100"}
        said = {"ORCHESTRATOR": "           -           -            -  1.5 h  1.2 h      -",
                "BUILDER": "               100%      1.0  1.5 h  1.2 h      -",
                "REVIEWER": "     0.0             -  1.5 h  1.2 h      -"}
        heads = {heading: head.replace("tasks  ", "tasks    ")
                 .replace("  work  wait", "   work   wait") for heading, head in HEADS.items()}

        def body(team, nova, builders, crux):
            """The page, its first line `team` over `crux`'s tasks, its rows (mark, name, tasks),
            each saying `live` of its tasks and what `said` does after."""
            return [f"{team}: {crux[2]} of {crux[2]} tasks went live, 1.5 h of work and 1.2 h "
                    "of wait per task live", "", *[line for heading, rows in (
                        ("ORCHESTRATOR", [nova]), ("BUILDER", builders), ("REVIEWER", [crux]))
                        for line in [f"{heading:<25}{heads[heading]}",
                                     *(f"{mark} {name:<21}{tasks:>7}  {live[tasks]}{said[heading]}"
                                       for mark, name, tasks in rows), ""]],
                    *MARKED_NOTE_100]
        nova, bolt, gale, crux = f"{NOVA} high", "Bolt 3 max", "gale high", "Crux 2[ medium"
        opened = body("Your team now", ("○", nova, 40), [("□", bolt, 20), ("□", gale, 20)],
                      ("□", crux, 40))
        self.open(opened, width=101)
        # bolt marked alone narrows to bolt's 20 tasks, and clearing it restores the opening 40
        marked = body("Marked together", ("○", nova, 20), [("■", bolt, 20), ("□", gale, 20)],
                      ("□", crux, 20))
        rested(self.term, marked[6:7], marked, "Down", "Space")
        rested(self.term, opened[6:7], opened, "Space")
        # nova alone counts both builders' tasks; bolt then narrows it back to its 20, then crux
        marked = body("Marked together", ("●", nova, 40), [("□", bolt, 20), ("□", gale, 20)],
                      ("□", crux, 40))
        rested(self.term, marked[3:4], marked, "Up", "Space")
        marked = body("Marked together", ("●", nova, 20), [("■", bolt, 20), ("□", gale, 20)],
                      ("□", crux, 20))
        rested(self.term, marked[6:7], marked, "Down", "Space")
        marked = body("Marked together", ("●", nova, 20), [("■", bolt, 20), ("□", gale, 20)],
                      ("■", crux, 20))
        rested(self.term, marked[10:11], marked, "Down", "Down", "Space")


class NoRowToList(Opened):
    def history(self):
        return home_of([])

    def test_with_no_row_to_list_the_page_holds_its_headings_and_keys_change_nothing(self):
        # the team now held at no effort, and no run: no row, none highlighted, and ↓ and Space
        # change nothing
        held_at_no_effort(self.home)
        opened = ["Your team now has no task yet", "",
                  *[line for heading in ("ORCHESTRATOR", "BUILDER", "REVIEWER")
                    for line in (f"{heading:<14}{HEADS[heading]}", "")], *MARKED_NOTE_100]
        self.open(opened, lit=[])
        self.term.keys("Down", "Space")
        # the pointer onto `esc back` lights it: once it is lit, ↓ and Space were read
        self.term.type(f"\x1b[<35;{ORCH_KEYS.index('esc back') + 1};{self.shown.index(ORCH_KEYS) + 1}M")
        rested(self.term, [ORCH_KEYS], opened)


if __name__ == "__main__":
    unittest.main()
