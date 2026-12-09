"""`c` shows `review_rounds`, `executor_lines`, `orchestrator_lines` and `extra_rounds` on one
`Limits` row, at a glance, and Enter there opens `config · limits`: a row each under a plain
name, its value and `default N` where that is not ak's default, and under the rows the pointed
one's meaning, at 0 what off does, then its table and nothing more
(tests/test_key_limits_evidence_is_its_table.py), `extra_rounds` its meaning alone.  ← and →
move the pointed one a step (tests/test_key_limits_arrow_steps.py), saved to config.toml at
once, every other key kept; both line limits end with `no limit`, and a save that fails changes
nothing and says why.

The owner's ask of 3 Nov 2026: the keys' names were unclear to users.  Black-box: the program
`AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its harnesses the fakes of
tests/fixtures/fakeadapter.py, judged by the screen and config.toml.  The terminal has no colour
(NO_COLOR).  This test fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_limits_evidence_is_its_table import MODELS, stands

NAMES = ("Review rounds", "Max lines per executor task", "Max lines per orchestrator task",
         "Extra rounds with one or two findings left")
EXTRA = ("The further review rounds a change has while its last review left one or two blocking "
         "findings.")
WIDE = max(map(len, NAMES))


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def flat(screen):
    """The screen's words, each run of spaces and line ends one space: wrapped words read on."""
    return " ".join(screen.split())


def row(name, value, on=False):
    return f"{'›' if on else ' '} {name:<{WIDE}}  {value}"


def shown_value(screen, name):
    """The value on `name`'s lit row once drawn whole, or None while waiting or mid-draw."""
    if "←→ value" not in screen:
        return None
    prefix = f"› {name:<{WIDE}}  "
    line = next((line for line in lines(screen) if line.startswith(prefix)), "")
    rest = line[len(prefix):]
    if " ▸" in rest:
        return rest.split(" ▸", 1)[0].removeprefix("◂ ")
    if rest.startswith("◂ no limit default "):
        return "no limit"
    return None


# Settings on the settings screen are each shown with ak's default and the board
# numbers it moves [30 Oct 2026]; since 5 Nov 2026, the numbers a limit moves show as its
# chart under it.
@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        fakeadapter.install(cls.home, claude="pass", codex="pass")

    def _close(self):
        if pane := getattr(self, "_pane", None):
            self._pane = None
            self.home.tmux("respawn-pane", "-k", "-t", pane, "sleep 86400", server=SERVER)

    def c(self, settings=None, size=(100, 40)):
        """`c` in a window of its own, over a config.toml setting `settings`."""
        self._close()
        akconfig.write(self.home, MODELS, settings=settings)
        return self.opened(size)

    def opened(self, size):
        term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        self._pane = term.pane
        self.addCleanup(self._close)
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: "Your runs" in screen and "esc back" in screen)
        return term

    def limits(self, term):
        """`config · limits` opened from `c`."""
        term.keys(*["j"] * 7)     # Limits is the eighth row, the two models first.
        term.wait("› Limits")
        term.keys("Enter")
        # the page's own key line, drawn after its rows: the header can read `config · limits`
        # over `c`'s rows while the page reads what it shows
        return term.wait("←→ value")

    def point(self, term, name):
        """Move onto `name` and return the screen once its lit row is drawn whole."""
        if step := NAMES.index(name):
            term.keys(*["j"] * step)
        return term.wait(lambda screen: shown_value(screen, name) is not None)

    def moved(self, term, name, arrows, expected):
        """`name` pointed and stepped one key at a time (a save past motion.WAIT draws a wait
        and drops queued keys), once its lit row reads `expected`."""
        screen = self.point(term, name)
        stop = expected.removeprefix("◂ ").split(" ▸")[0].split(" default ")[0]
        for arrow in arrows:
            before = shown_value(screen, name)
            if before == stop:
                break
            term.keys(arrow)
            screen = term.wait(lambda screen, was=before:
                               (now := shown_value(screen, name)) is not None and now != was)
        target = row(name, expected, on=True)
        term.wait(lambda screen: target in lines(screen))

    def test_extra_rounds_says_what_it_means_and_shows_no_chart(self):
        term = self.c({"extra_rounds": 1})
        self.limits(term)
        term.keys(*["j"] * NAMES.index(NAMES[3]))
        # the rescoping row under it (tests/test_key_limits_sets_rescope_findings.py)
        want = (f"› {NAMES[3]} ◂ 1 ▸ default 2 Findings that end a run for rescoping 6 "
                f"{EXTRA} ↑↓ limit")
        term.wait(lambda screen: want in flat(screen))

    def test_c_shows_one_limits_row_with_the_four_values(self):
        want = ("  Limits      review 3 rounds · executor 300 lines · orchestrator 50 "
                "lines · extra 2 rounds")
        shown = lines(self.c().wait(lambda screen: want in lines(screen)))
        for gone in ("review_rounds", "executor_lines", "orchestrator_lines", "extra_rounds"):
            self.assertFalse([line for line in shown if line.split()[:1] == [gone]], shown)

    def test_enter_on_limits_opens_the_page_with_the_four_plain_names(self):
        shown = lines(self.limits(self.c({"orchestrator_lines": 0})))
        self.assertIn("agentkit · config · limits", shown[0])
        self.assertEqual([line for line in shown if any(name in line for name in NAMES)],
                         [row(NAMES[0], "◂ 3 ▸", on=True), row(NAMES[1], "300"),
                          row(NAMES[2], "off default 50"), row(NAMES[3], "2")])
        self.assertEqual(akconfig.read(self.home)["orchestrator_lines"], 0)

    def test_on_a_narrow_terminal_each_value_folds_under_its_name_never_cut(self):
        # a name too wide for the line wraps at its words, and even a value one cell wide
        # folds: the widest name leaves no room beside any
        for extra, drawn in ((3, "    3 default 2"), (2, "    2")):
            with self.subTest(extra_rounds=extra):
                shown = lines(self.limits(self.c({"review_rounds": 4, "executor_lines": 1000,
                                                  "orchestrator_lines": 0, "extra_rounds": extra},
                                                 size=(40, 50))))
                at = shown.index(f"› {NAMES[0]}")
                self.assertEqual(shown[at:at + 9], [
                    f"› {NAMES[0]}", "    ◂ 4 ▸ default 3", f"  {NAMES[1]}",
                    "    1000 default 300", f"  {NAMES[2]}", "    off default 50",
                    "  Extra rounds with one or two findings", "  left", drawn])

    def test_moving_to_1000_lines_per_executor_task_saves_it(self):
        term = self.c({"executor_lines": 900, "max_runs": 7, "custom_flag": True})
        self.limits(term)
        self.moved(term, NAMES[1], ("Right",), "◂ 1000 ▸ default 300")
        saved = akconfig.read(self.home)
        self.assertEqual((saved["executor_lines"], saved["max_runs"], saved["custom_flag"]),
                         (1000, 7, True))
        term.keys("Escape")
        term.wait("executor 1000 lines")

    def test_moving_off_lines_per_orchestrator_task_saves_zero(self):
        term = self.c()
        self.limits(term)
        self.moved(term, NAMES[2], ("Left",) * 2, "off ▸ default 50")
        self.assertEqual(akconfig.read(self.home)["orchestrator_lines"], 0)
        term.wait(stands("orchestrator_lines", 0, runs=False))

    def test_moving_executors_off_saves_zero_and_explains_who_builds(self):
        term = self.c()
        self.limits(term)
        self.moved(term, NAMES[1], ("Left",) * 3, "off ▸ default 300")
        self.assertEqual(akconfig.read(self.home)["executor_lines"], 0)
        term.wait(stands("executor_lines", 0, runs=False))
        term.keys("Escape")
        term.wait("executor off")

    def test_the_second_builder_cannot_be_switched_off(self):
        # the other on its lowest step over 0, so the one ← that would take it to 0 is refused
        for off, target, (key, low) in (("executor_lines", NAMES[2], ("orchestrator_lines", 25)),
                                        ("orchestrator_lines", NAMES[1], ("executor_lines", 100))):
            with self.subTest(off=off):
                term = self.c({off: 0, key: low})
                given = (self.home.path / ".agentkit/config.toml").read_bytes()
                self.limits(term)
                self.point(term, target)
                term.keys("Left")
                term.wait(lambda screen: "cannot both be 0" in screen
                          and shown_value(screen, target) == str(low))
                self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), given)

    def test_moving_review_off_saves_zero_and_explains_checks_only(self):
        term = self.c()
        self.limits(term)
        self.moved(term, NAMES[0], ("Left",) * 3, "off ▸ default 3")
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 0)
        term.wait(stands("review_rounds", 0, runs=False))
        term.keys("Escape")
        term.wait("review off")

    def test_both_line_limits_end_with_no_limit_and_save_it(self):
        for key, name in zip(("executor_lines", "orchestrator_lines"), NAMES[1:]):
            with self.subTest(key=key):
                term = self.c()
                self.limits(term)
                default = "300" if key == "executor_lines" else "50"
                self.moved(term, name, ("Right",) * 20, f"◂ no limit default {default}")
                self.assertEqual(akconfig.read(self.home)[key], "no limit")
                term.keys("Right", "Escape")   # → at the top moves nothing before Esc leaves
                term.wait(("executor" if key == "executor_lines" else "orchestrator") + " no limit")
                self.assertEqual(akconfig.read(self.home)[key], "no limit")

    def test_a_pick_that_cannot_be_saved_changes_nothing_and_says_why(self):
        term = self.c()
        given = (self.home.path / ".agentkit/config.toml").read_bytes()
        blocked = self.home.path / ".agentkit/config.tmp"
        blocked.mkdir()
        self.addCleanup(blocked.rmdir)
        self.limits(term)
        term.keys("Right")
        term.wait(lambda screen: "Is a directory" in screen
                  and row(NAMES[0], "◂ 3 ▸", on=True) in lines(screen))
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), given)


if __name__ == "__main__":
    unittest.main()
