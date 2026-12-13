"""On `config · your runs · new seats` every row the page opened with stays in that role's table
in its opening order, whatever is marked, and a role with no model marked constrains nothing:
unmarking the only builder and the only reviewer leaves every row the page opened with still on
it, the orchestrator's row counting all its tasks, and Space on the builder's and reviewer's rows
marks them again and brings back the page as it opened; a row with no task under the marks as they
stand says `0` tasks and nothing else and can be marked like any other.  Black-box: `AK_BIN` in a
terminal in every colour over tests/test_key_your_runs_screen.py's history, with a dead proxy, the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_own_tables import HEADS, NOVA, REVIEWER_100
from test_key_your_runs_highlight import rested
from test_key_your_runs_screen import AT_100
from test_key_your_runs_space_marks import CRUX_ALL, MARKED_NOTE_100, Opened


class YourRunsRowsStayToBeMarkedAgain(Opened):
    def test_with_builder_and_reviewer_unmarked_every_row_stays_and_can_be_marked_again(self):
        self.open()
        # unmark the only builder: builder constrains nothing, all six rows stay in opening order
        rested(self.term, AT_100[7:8], AT_100, "Down", "Down")
        bolt_open = "□" + AT_100[7][1:]
        no_builder = [
            "Marked together: 33 of 64 tasks merged, 2.9 h of work and 2.4 h of wait per merged task",
            "", AT_100[2],
            f"● {NOVA} high     44  64% 49–76           -           -            -  2.4 h  2.0 h      -",
            *AT_100[4:7], bolt_open, *AT_100[8:11],
            "■ " + CRUX_ALL,
            AT_100[12], "", *MARKED_NOTE_100]
        rested(self.term, [bolt_open], no_builder, "Space")
        # unmark the only reviewer too: every opening row stays and nova high counts all 74 tasks
        rested(self.term, no_builder[11:12], no_builder, "Down", "Down")
        bolt_all = (f"□ Bolt 3 max{' ' * 16}74  31% 22–42                22%      2.5  "
                    "4.8 h  4.0 h      -")
        crux_all = "□ " + CRUX_ALL
        neither = [
            "Marked together: 33 of 94 tasks merged, 4.3 h of work and 3.6 h of wait per merged task",
            "", AT_100[2],
            f"● {NOVA} high     74  38% 28–49           -           -            -  4.0 h  3.3 h      -",
            *AT_100[4:7], bolt_all, *AT_100[8:11], crux_all, AT_100[12], "", *MARKED_NOTE_100]
        rested(self.term, [crux_all], neither, "Space")
        # Space on the builder marks it again, and Space on the reviewer restores the opening page
        rested(self.term, [bolt_all], neither, "Up", "Up")
        bolt_marked = "■" + bolt_all[1:]
        crux_open = "□" + AT_100[11][1:]
        builder_back = [
            "Marked together: 23 of 74 tasks merged, 4.8 h of work and 4.0 h of wait per merged task",
            *AT_100[1:3],
            f"● {NOVA} high     54  33% 22–47           -           -            -  4.5 h  3.8 h      -",
            *AT_100[4:7], bolt_marked, *AT_100[8:11], crux_open, AT_100[12], "", *MARKED_NOTE_100]
        rested(self.term, [bolt_marked], builder_back, "Space")
        rested(self.term, [crux_open], builder_back, "Down", "Down")
        rested(self.term, AT_100[11:12], AT_100, "Space")

    def test_a_zero_task_row_stays_in_place_and_can_be_marked(self):
        self.open()
        # switch reviewer to echo alone: gale (reviewed only by crux) stays with 0 tasks alone
        rested(self.term, AT_100[12:13], AT_100, *["Down"] * 5)
        echo_marked = "■" + AT_100[12][1:]
        with_echo = [
            "Marked together: 23 of 74 tasks merged, 4.8 h of work and 4.0 h of wait per merged task",
            *AT_100[1:3],
            f"● {NOVA} high     54  33% 22–47           -           -            -  4.5 h  3.8 h      -",
            *AT_100[4:7],
            f"■ Bolt 3 max{' ' * 16}74  31% 22–42                22%      2.5  4.8 h  4.0 h      -",
            *AT_100[8:12], echo_marked, "", *MARKED_NOTE_100]
        rested(self.term, [echo_marked], with_echo, "Space")
        rested(self.term, with_echo[11:12], with_echo, "Up")
        # with crux unmarked, echo's 30 tasks, none merged, say their hours and usage in all,
        # past 100 cells: every row folds, on a pane tall enough to hold them
        self.term.resize(100, 40)
        rested(self.term, with_echo[11:12], with_echo)
        in_all = ["work 45.0 h  wait 37.5 h", "  usage - in all"]
        crux_unmarked = ["□ Crux 2[ medium", "  tasks 44  merged 52% 38–66  issues 2.2  taken back -"
                         "  broke later 0%  work 2.9 h  wait 2.4 h", "  usage -"]
        echo_only = [
            "Marked together: 0 of 30 tasks merged, 45.0 h of work and 37.5 h of wait in all", "",
            "ORCHESTRATOR", f"● {NOVA} high",
            f"  tasks 30  merged 0% 0–11  plan lines -  answers in -  missed asks -  {in_all[0]}",
            in_all[1], f"○ {NOVA} low", "  tasks 0", "",
            "BUILDER", "■ Bolt 3 max",
            f"  tasks 30  merged 0% 0–11  passed 1st review 0%  reviews 3.0  {in_all[0]}",
            in_all[1], "□ gale high", "  tasks 0", "",
            "REVIEWER", *crux_unmarked, "■ echo medium",
            f"  tasks 30  merged 0% 0–11  issues 4.0  taken back -  broke later -  {in_all[0]}",
            in_all[1], "", *MARKED_NOTE_100]
        rested(self.term, crux_unmarked, echo_only, "Space")
        # mark gale's 0-task row in place, then unmark bolt so only the 0-task pair is marked
        rested(self.term, echo_only[13:15], echo_only, "Up")
        gale_marked = ["■ gale high", "  tasks 0"]
        both = [*echo_only[:13], *gale_marked, *echo_only[15:18],
                "  tasks 64  merged 52% 40–63  issues 2.2  taken back -  broke later 0%"
                "  work 2.9 h  wait 2.4 h", *echo_only[19:]]
        rested(self.term, gale_marked, both, "Space")
        rested(self.term, both[10:13], both, "Up")
        heads = {role: head.replace("tasks  ", "tasks     ") for role, head in HEADS.items()}
        bolt_unmarked = (f"□ Bolt 3 max{' ' * 16}30    0% 0–11                 0%      3.0  "
                         "45.0 h  37.5 h  - in all")
        rested(self.term, [bolt_unmarked], [
            "Marked together has no task yet", "",
            f"ORCHESTRATOR{' ' * 13}{heads['ORCHESTRATOR']}",
            f"● {NOVA} high      0", f"○ {NOVA} low       0", "",
            f"BUILDER{' ' * 18}"
            + heads["BUILDER"].replace("  work  wait  usage", "    work    wait     usage"),
            bolt_unmarked, f"■ gale high{' ' * 18}0", "", REVIEWER_100,
            f"□ Crux 2[ medium{' ' * 12}20  50% 30–70     2.3           -            -  3.0 h  2.5 h      -",
            f"■ echo medium{' ' * 16}0", "",
            *MARKED_NOTE_100], "Space")


if __name__ == "__main__":
    unittest.main()
