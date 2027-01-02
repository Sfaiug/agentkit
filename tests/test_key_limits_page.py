"""`c`'s tab Settings is four sentences over the rows of one setting.  A limit's rows say
what 1,000 finished lines took at each of its values, the orchestrator's how changes of each size
went done by it and by a builder.

The owner's ask of 25 Dec 2026.  Black-box: the program
`AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its harnesses the fakes of
tests/fixtures/fakeadapter.py, judged by the screen and config.toml.  The terminal has no colour
(NO_COLOR).  This test fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_one_highlight import click

MODELS = {"bolt": {"harness": "claude", "effort": "max"},
          "crux": {"harness": "codex", "effort": "medium"}}
SAID = ["  A builder adds at most [300] lines in one task, an orchestrator at most  50  itself.",
        "", "  A task gets  3  reviews, and  2  more when only one or two findings are left.", "",
        "  It is stopped and split when a review finds  6  or more.", "",
        "  After a safety pause a session  waits for me", "", "─" * 100,
        "  1,000 finished lines" + " " * 19 + "tasks   go through    held up    not counted yet"
        + " " * 10 + "$"]


def lines(screen):
    """Its lines, the tabs' left out."""
    return [line.rstrip() for line in screen.split("\n") if "   Machines  " not in line]


def rows(shown):
    return [line for line in shown if line[2:3] in ("○", "●")]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class FourSentencesOverOneTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        fakeadapter.install(cls.home, claude="pass", codex="pass")

    def _close(self):
        if pane := getattr(self, "_pane", None):
            self._pane = None
            self.home.tmux("respawn-pane", "-k", "-t", pane, "sleep 86400", server=SERVER)

    def c(self, settings=None, size=(100, 41)):
        self._close()
        akconfig.write(self.home, MODELS, settings=settings)
        term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        self._pane = term.pane
        self.addCleanup(self._close)
        term.open("Settings")
        return term, lines(term.wait("␣ choose"))

    def kept(self, small=False, unrated=0, **at_once):
        """The hourly count: bolt's and gale's 20 launches with crux at 300 lines, bolt's at 250; where
        `small`, at 50 and 40 too, beside as many changes of its own as an orchestrator."""
        took = lambda n, merged, lines, hours: [
            ["launches", n], ["merged", merged], ["lines", lines], ["hours", hours],
            ["lost", hours / 2], [["openai", "pro"], 9], ["rated", [1000 - unrated, 1]],
            [["nova-8"], [unrated, 1]]]
        at = [["executor_lines", 300, took(20, 10, 2500, 60)],
              ["executor_lines", 250, took(20, 16, 3200, 32)],
              ["review_rounds", 3, took(20, 16, 3200, 32)],
              *[["executor_lines", 50, took(20, 10, 450, 10)],
                ["executor_lines", 40, took(20, 15, 540, 9)]] * small]
        other = [["executor_lines", 300, took(20, 18, 5000, 30)]]
        itself = [["orchestrator_lines", 50, took(20, 16, 720, 56)],
                  ["orchestrator_lines", 40, took(20, 19, 720, 57)]] * small
        role = lambda name, harness, effort: {"name": name, "model": name, "harness": harness,
                                              "effort": effort, "reviewed": True}
        state, term = self.home.path / ".agentkit/state", Terminal(self.home)
        self._pane = term.pane
        term.open("Your runs")      # ak's own count, of no run, says in which version it keeps one
        term.wait(lambda _: (state / "your-runs.json").exists())
        self.addCleanup((state / "same-work.json").unlink, True)
        version = json.loads((state / "your-runs.json").read_text())["version"]
        self.home.write(".agentkit/state/same-work.json", {**at_once, "version": version, "teams": [
            {"orchestrator": role("bolt", "claude", "max"), "executor": None, "reviewer": None,
             "at": itself},
            *({"orchestrator": None, "executor": role(name, "claude", "max"),
               "reviewer": role("crux", "codex", "medium"), "at": took_at}
              for name, took_at in (("bolt", at), ("gale", other)))]})

    def test_sentences_over_the_lit_one_s_rows(self):
        _, shown = self.c()
        self.assertEqual(shown[3:3 + len(SAID) + 8], [*SAID, *(
            f"  {'○●'[lines == 300]} tasks of {f'{lines - 49} to' if lines > 50 else 'up to'} "
            f"{lines} lines" for lines in range(50, 401, 50))])
        self.assertNotIn("rescope_findings", akconfig.read(self.home))      # opening saves nothing

    def test_off_no_limit_and_one_read_plainly_and_stand_in_a_row_of_their_own(self):
        _, shown = self.c({"executor_lines": "no limit", "orchestrator_lines": 0, "extra_rounds": 0,
                           "review_rounds": 1, "rescope_findings": 0})
        self.assertEqual([*shown[3:8:2], *rows(shown)[-2:]], [
            "  A builder adds [any number of] lines in one task, an orchestrator at most  0  "
            "itself.",
            "  A task gets  1  review, and  0  more when only one or two findings are left.",
            "  It is  never  stopped and split for its findings.",
            "  ○ tasks of 1051 to 1100 lines", "  ● no limit"])
        _, shown = self.c({"orchestrator_lines": "no limit"})
        self.assertIn("an orchestrator  any number of lines  itself.", shown[3])

    def test_a_choice_is_saved_at_once_every_other_key_kept_and_two_more_stand_beyond_it(self):
        term, shown = self.c({"executor_lines": 275, "max_runs": 7})
        self.assertEqual(rows(shown)[4:], [
            "  ○ tasks of 201 to 250 lines", "  ● 275 lines",
            *(f"  ○ tasks of {n - 49} to {n} lines" for n in (300, 350, 400))])
        term.keys("Space", "Down", "Down", "Space")
        shown = lines(term.wait("  ○ tasks of 401 to 450 lines"))
        self.assertEqual(shown[3], SAID[0].replace("[300]", " 350 "))
        self.assertEqual(rows(shown)[4:], [
            "  ○ tasks of 201 to 250 lines", "  ○ tasks of 251 to 300 lines",
            "› ● tasks of 301 to 350 lines", "  ○ tasks of 351 to 400 lines",
            "  ○ tasks of 401 to 450 lines"])
        self.assertEqual([akconfig.read(self.home)[key] for key in ("executor_lines", "max_runs")],
                         [350, 7])
        term.keys("Escape", "Escape")
        term.wait("esc leave")

    def test_each_setting_s_first_and_last_row_and_one_saved_under_its_own_key(self):
        term, shown = self.c({"review_rounds": 30})
        keys = next(n for n, line in enumerate(shown) if "␣ choose" in line)
        for move, first, chosen, last, key, value, press in (
                ("Left", "tasks of up to 50 lines", "tasks of 201 to 250 lines",
                 "tasks of 351 to 400 lines", "executor_lines", 250, "Enter"),
                ("Right", "up to 10 lines", "31 to 40 lines", "61 to 70 lines",
                 "orchestrator_lines", 40, "Space"),
                ("Down", "none more", "1 more", "4 more", "extra_rounds", 1, "Enter"),
                ("Left", "10 reviews", "29 reviews", "32 reviews", "review_rounds", 29, "Space"),
                ("Down", "1 finding", "5 findings", "8 findings", "rescope_findings", 5, "Enter")):
            with self.subTest(key=key):
                term.keys(move)
                shown = lines(term.wait(f"  ○ {last}\n"))
                self.assertEqual([line[4:] for line in rows(shown)[::len(rows(shown)) - 1]],
                                 [first, last])
                self.assertIn("␣ choose", shown[keys])      # as long a page whichever is lit
                term.keys("Enter", "Up", press)
                term.wait(f"› ● {chosen}\n")
                self.assertEqual(akconfig.read(self.home)[key], value)
                term.keys("Escape")
                term.wait(lambda screen: "›" not in screen)

    def test_a_table_says_what_1000_lines_took_by_the_team_now_its_columns_standing(self):
        self.kept(at_once=2)
        term, shown = self.c()
        self.assertEqual([shown[len(SAID) + 2], rows(shown)[5]], [
            "  1,000 finished lines by your team      tasks   go through    held up    all of it "
            "done after     $",
            "  ● tasks of 251 to 300 lines" + " " * 16 + "8          50%          4    ━━━━━━━━━ 12.0 h"
            + " " * 6 + "1.66"])
        term.keys("Down", "Left")       # 3 reviews but none beside them have 20 of the team's launches
        term.wait("[3] reviews")
        term.wait("1,000 finished lines by every team")
        for limit in (50, 350):      # nobody tried it, below or above both tried values
            _, shown = self.c({"executor_lines": limit}, size=(60, 30))
            self.assertIn("  lines by your team ", " ".join(shown))
            self.assertEqual(rows(shown)[5].split()[-4:], ["50%", "12.0", "h", "1.66"])
        _, shown = self.c({"executor_lines": 1300})      # 250 is now just above the first row
        self.assertIn("by your team", " ".join(shown))
        self.assertIn("50%", rows(shown)[0])

    def test_a_price_says_where_it_leaves_out_a_hundredth_of_the_usage(self):
        note = "  * Usage leaves out tokens with no rate yet for Nova 8."
        for unrated, mark in (20, "*"), (9, ""):
            self.kept(small=True, unrated=unrated, at_once=2)
            term, shown = self.c()
            self.assertEqual(rows(shown)[5].split()[-1], f"1.66{mark}")
            self.assertEqual(shown.count(note), bool(mark))
            term.keys("Right")
            shown = lines(term.wait("merged after"))
            self.assertIn(f"  0.26{mark}  ", " ".join(rows(shown)))
            self.assertEqual(shown.count(note), bool(mark))

    def test_the_orchestrator_s_changes_of_each_size_stand_beside_a_builder_s(self):
        self.kept(small=True, at_once=2)
        term, _ = self.c(size=(120, 40))
        term.keys("Right", "Space")
        shown = lines(term.wait("› ● 41 to 50 lines"))
        side = "{}  {}%        {} h      {}      "
        self.assertEqual(shown[len(SAID) + 2:len(SAID) + 4] + rows(shown)[3:4] + [
            line for line in shown if line[:1] == "›"], [
            "  changes of" + " " * 18 + "done by the orchestrator" + " " * 22 + "done by a builder",
            " " * 30 + ("go through        merged after         $      " * 2).rstrip(),
            "  ○ 31 to 40 lines" + " " * 12 + (side.format("━━━━━━━━━━━╸", 95, "3.0", "0.22")
                                               + side.format("━━━━━━━━━───", 75, 0.6, 0.28)).rstrip(),
            "› ● 41 to 50 lines" + " " * 12 + (side.format("━━━━━━━━━╸──", 80, 3.5, 0.26)
                                               + side.format("━━━━━━──────", 50, "1.0", 0.42)).rstrip()])

    def test_a_click_lights_a_setting_s_row_in_force_and_on_a_row_saves_it(self):
        term, shown = self.c()
        for pressed, lit in (("  6  or", "› ● 6 findings"), ("  ○ 5 findings", "› ● 5 findings")):
            row, line = next(one for one in enumerate(shown, 2) if pressed in one[1])
            time.sleep(1)       # what has just come under the pointer takes no click yet
            term.type(click(line.index(pressed) + 3, row))
            shown = lines(term.wait(f"{lit}\n"))
        self.assertEqual(akconfig.read(self.home)["rescope_findings"], 5)

    def test_a_save_that_fails_changes_nothing_and_says_why(self):
        term, before = self.c()
        given = (self.home.path / ".agentkit/config.toml").read_bytes()
        (blocked := self.home.path / ".agentkit/config.tmp").mkdir()
        self.addCleanup(blocked.rmdir)
        term.keys("Space", "Up", "Space")
        shown = lines(term.wait("Is a directory"))
        self.assertEqual([shown[3], *rows(shown)[4:6]], [
            SAID[0].replace("[300]", " 300 "), "› ○ tasks of 201 to 250 lines",
            "  ● tasks of 251 to 300 lines"])
        at = next(n for n, line in enumerate(before) if line.startswith("  Notifications "))
        self.assertEqual(shown[at], before[at])     # what it says is under it, for the version
        self.assertNotIn("  Version", "\n".join(shown))
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), given)

    def test_at_40_cells_sentences_wrap_at_words_and_a_number_too_long_for_a_line_is_cut(self):
        _, shown = self.c({"extra_rounds": 10 ** 4300 - 1}, size=(40, 40))
        self.assertEqual(shown[3:14], [
            "  A builder adds at most [300] lines in", "  one task, an orchestrator at most  50",
            "  itself.", "", "  A task gets  3  reviews, and", "   " + "9" * 35 + "…",
            "  more when only one or two findings are", "  left.", "",
            "  It is stopped and split when a review", "  finds  6  or more."])


if __name__ == "__main__":
    unittest.main()
