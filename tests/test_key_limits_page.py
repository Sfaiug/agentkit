"""`c` shows `executor_lines` and `review_rounds` on one `Settings` row, at a glance, and Enter
there opens `config · settings`: a row for each limit under a plain
name, its value and `default N` where that is not ak's default, and under the rows the pointed
one's meaning, at 0 what off does, and nothing counted.  ← and → move the pointed one a step
(tests/test_key_limits_arrow_steps.py), saved to config.toml at once, every other key kept; both
line limits end with `no limit`, and a save that fails changes nothing and says why.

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

MODELS = {"bolt": {"harness": "claude", "effort": "max"},
          "crux": {"harness": "codex", "effort": "medium"}}
# Each limit in the page's order: its row, ak's default, what it means and what off does
LIMITS = {
    "review_rounds": (
        "Review rounds", 3,
        "The review rounds a change has before it goes back to its orchestrator to split or "
        "re-scope.", "Off: no reviewer, so a change lands when its checks pass."),
    "executor_lines": (
        "Max lines per executor task", 300, "The most added lines a first review reads.",
        "Off: executors build nothing."),
    "orchestrator_lines": (
        "Max lines per orchestrator task", 50, "The most added lines an orchestrator builds.",
        "Off: orchestrators build nothing themselves."),
    "extra_rounds": (
        "Extra rounds with two or fewer findings left", 2,
        "The further review rounds a change has while its last review left two or fewer blocking "
        "findings.", "Off: a change has no further round, however few findings are left."),
    "rescope_findings": (
        "Rescoping threshold", 6,
        "The blocking findings in one review that send a change back to be split or re-scoped.",
        "Off: no stop for rescoping.")}
ROWS = tuple(row[0] for row in LIMITS.values())
NAMES = ROWS[:4]
WIDE = max(map(len, NAMES))


def stands(key, held):
    """A test of the screen: `key`'s row pointed at `held`, and all under the rows, word for word,
    its meaning and at 0 what off does."""
    name, _, meaning, off = LIMITS[key]
    lit = f"› {name:<{WIDE}}  {'off' if held == 0 else f'◂ {held} ▸'}"

    def test(screen):
        shown = lines(screen)
        names = [at for at, line in enumerate(shown) if line[2:].startswith(ROWS)]
        keys = [at for at, line in enumerate(shown) if "←→ value" in line]
        return (bool(names and keys) and any(line.startswith(lit) for line in shown)
                and "\n".join(shown[names[-1] + 1:keys[0]]).strip("\n")
                == "\n".join(f"  {line}" for line in [meaning, *[off] * (held == 0)]))
    return test


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def row(name, value, on=False):
    return f"{'›' if on else ' '} {name:<{WIDE}}  {value}"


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
        """`config · settings` opened from `c`."""
        term.keys("Escape")
        term.open("Settings")
        return term.wait("←→ value")

    def point(self, term, name):
        """Move onto `name` and wait until its row is lit."""
        if step := NAMES.index(name):
            term.keys(*["j"] * step)
        term.wait(f"› {name}")

    def moved(self, term, name, arrow, values):
        """`name` pointed and stepped through `values` one key at a time: a save past
        motion.WAIT draws a wait and drops queued keys."""
        self.point(term, name)
        for value in values:
            term.keys(arrow)
            target = row(name, value, on=True)
            term.wait(lambda screen, target=target: target in lines(screen))

    def test_each_limit_says_what_it_means_and_at_0_what_off_does_and_counts_nothing(self):
        for key, (_, default, *_) in LIMITS.items():
            for held in (default, 0):
                with self.subTest(key=key, held=held):
                    term = self.c({key: held})
                    self.limits(term)
                    term.keys(*["j"] * list(LIMITS).index(key))
                    term.wait(stands(key, held))

    def test_c_shows_one_settings_row_with_the_lines_a_task_and_its_reviews(self):
        for settings, said in (({}, "300 lines a task, 3 reviews"),
                               ({"executor_lines": "no limit", "review_rounds": 1},
                                "no line limit, 1 review")):
            with self.subTest(said):
                want = f"  Settings                     {said}"
                self.c(settings).wait(lambda screen, want=want: want in lines(screen))

    def test_enter_on_settings_opens_the_page_with_the_four_plain_names(self):
        shown = lines(self.limits(self.c({"orchestrator_lines": 0})))
        self.assertIn("agentkit · config · settings", shown[0])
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
                    "  Extra rounds with two or fewer", "  findings left", drawn])

    def test_moving_to_1000_lines_per_executor_task_saves_it(self):
        term = self.c({"executor_lines": 900, "max_runs": 7, "custom_flag": True})
        self.limits(term)
        self.moved(term, NAMES[1], "Right", ("◂ 1000 ▸ default 300",))
        saved = akconfig.read(self.home)
        self.assertEqual((saved["executor_lines"], saved["max_runs"], saved["custom_flag"]),
                         (1000, 7, True))
        term.keys("Escape")
        term.wait("1000 lines a task, 3 reviews")

    def test_moving_off_lines_per_orchestrator_task_saves_zero(self):
        term = self.c()
        self.limits(term)
        self.moved(term, NAMES[2], "Left", ("◂ 25 ▸ default 50", "off ▸ default 50"))
        self.assertEqual(akconfig.read(self.home)["orchestrator_lines"], 0)
        term.wait(stands("orchestrator_lines", 0))

    def test_moving_executors_off_saves_zero_and_explains_who_builds(self):
        term = self.c()
        self.limits(term)
        self.moved(term, NAMES[1], "Left",
                   ("◂ 200 ▸ default 300", "◂ 100 ▸ default 300", "off ▸ default 300"))
        self.assertEqual(akconfig.read(self.home)["executor_lines"], 0)
        term.wait(stands("executor_lines", 0))
        term.keys("Escape")
        term.wait("0 lines a task, 3 reviews")

    def test_the_second_builder_cannot_be_switched_off(self):
        # the other on its lowest step over 0, so the one ← that would take it to 0 is refused
        for off, target, (key, low, default) in (
                ("executor_lines", NAMES[2], ("orchestrator_lines", 25, 50)),
                ("orchestrator_lines", NAMES[1], ("executor_lines", 100, 300))):
            with self.subTest(off=off):
                term = self.c({off: 0, key: low})
                given = (self.home.path / ".agentkit/config.toml").read_bytes()
                self.limits(term)
                self.point(term, target)
                term.keys("Left")
                want = row(target, f"◂ {low} ▸ default {default}", on=True)
                term.wait(lambda screen, want=want:
                          "cannot both be 0" in screen and want in lines(screen))
                self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), given)

    def test_moving_review_off_saves_zero_and_explains_checks_only(self):
        term = self.c()
        self.limits(term)
        self.moved(term, NAMES[0], "Left", ("◂ 2 ▸ default 3", "◂ 1 ▸ default 3", "off ▸ default 3"))
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 0)
        term.wait(stands("review_rounds", 0))
        term.keys("Escape")
        term.wait("300 lines a task, 0 reviews")

    def test_both_line_limits_end_with_no_limit_and_save_it(self):
        for key, name, steps, default in (
                ("executor_lines", NAMES[1], range(400, 1001, 100), 300),
                ("orchestrator_lines", NAMES[2], range(75, 201, 25), 50)):
            with self.subTest(key=key):
                term = self.c()
                self.limits(term)
                self.moved(term, name, "Right",
                           (*(f"◂ {step} ▸ default {default}" for step in steps),
                            f"◂ no limit default {default}"))
                self.assertEqual(akconfig.read(self.home)[key], "no limit")
                term.keys("Right", "Escape")   # → at the top moves nothing before Esc leaves
                term.wait("no line limit, 3 reviews" if key == "executor_lines" else "› Settings")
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
