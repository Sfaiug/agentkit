"""On `config · limits`, ← and → move the limit the pointer is on one step down or up, saved to
config.toml at once: `Review rounds` 0 to 5, `Max lines per executor task` 0 to 1000 in hundreds
then `no limit`, `Max lines per orchestrator task` 0 to 200 in 25s then `no limit`,
`Extra rounds with two or fewer findings left` by one from 0 with no top, past the most digits
Python writes in decimal too.  A value between steps, as written by hand, moves to the next step
in the arrow's direction, and neither arrow moves past an end.  The pointed row shows its value
as `◂ value ▸`, a side's arrow left out at that end, a click on one moving it as its key does,
and the key line reads `↑↓ limit   ←→ value   esc back`.  A pointed value too wide
beside its label, as on 40 cells, folds under it whole, never an arrow parted from it, and a
label too wide for its line wraps at its words.

The owner's design of 5 Nov 2026; 22 Nov 2026: "Let the page count on."  Black-box: the program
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

MODELS = {"fable": {"harness": "claude", "effort": "xhigh"},
          "astra": {"harness": "codex", "effort": "high"}}
# each row's name: its key in config.toml, its steps, `...` last where they go on with no top,
# and ak's default
LIMITS = {"Review rounds": ("review_rounds", list(range(6)), 3),
          "Max lines per executor task": ("executor_lines", [*range(0, 1001, 100), "no limit"], 300),
          "Max lines per orchestrator task": ("orchestrator_lines", [*range(0, 201, 25), "no limit"],
                                              50),
          "Extra rounds with two or fewer findings left": ("extra_rounds", [0, 1, 2, 3, 4, ...], 2)}
NAMES = list(LIMITS)
WIDE = max(map(len, NAMES))
KEY_LINE = "  ↑↓ limit   ←→ value   esc back"


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def row(name, value, on=False, down=True, up=True):
    """`name`'s row as drawn: its value, `off` for 0, between the arrows it moves by where `on`,
    and `default N` after where that is not ak's default."""
    default = LIMITS[name][2]
    shown = " ".join([*["◂"] * (on and down), "off" if value == 0 else str(value),
                      *["▸"] * (on and up), *[f"default {default}"] * (value != default)])
    return f"{'›' if on else ' '} {name:<{WIDE}}  {shown}"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ArrowSteps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        fakeadapter.install(cls.home, claude="pass", codex="pass")

    def limits(self, settings=None, size=(100, 40)):
        """`config · limits` from `c`, in a window of its own `size` cells, over a config.toml
        setting `settings`."""
        akconfig.write(self.home, MODELS, settings=settings)
        term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["j"] * 6)     # Limits is the seventh row, the two models first.
        term.wait("› Limits")
        term.keys("Enter")
        # the page's own key line: the wait while it reads your runs is titled `config · limits`
        # too, and the keys sent during it are dropped
        term.wait(KEY_LINE)
        return term

    def pointed(self, term, name, value, **ends):
        """Once `name`'s row is pointed and shows `value`: the screen's lines, and `value` is
        what config.toml holds."""
        shown = lines(term.wait(lambda screen: row(name, value, True, **ends) in lines(screen)))
        self.assertEqual(akconfig.read(self.home).get(LIMITS[name][0], LIMITS[name][2]), value)
        return shown

    def point(self, term, name, value, **ends):
        term.keys(*["j"] * NAMES.index(name))
        return self.pointed(term, name, value, **ends)

    def test_the_pointed_row_shows_its_value_between_arrows_and_the_key_line_names_them(self):
        def drawn(lit):     # what it asserts is what it waits for: tmux may be read mid-draw
            rows = [row(name, LIMITS[name][2], on=name == lit) for name in NAMES]
            term.wait(lambda screen: [line for line in lines(screen)
                                      if any(name in line for name in NAMES)] == rows
                      and KEY_LINE in lines(screen))
            self.pointed(term, lit, LIMITS[lit][2])     # and config.toml holds what it shows
        term = self.limits()
        drawn(NAMES[0])
        term.keys("j")
        drawn(NAMES[1])

    def test_each_limit_walks_its_steps_from_0_up_and_back_each_saved_at_once(self):
        for name, (key, steps, _) in LIMITS.items():
            with self.subTest(name=name):
                term = self.limits({key: 0})
                self.point(term, name, 0, down=False)
                numbers = [step for step in steps if step is not ...]
                path = [*range(1, len(numbers)), *range(len(numbers) - 2, -1, -1)]
                for at, before in zip(path, [0, *path]):
                    term.keys("Right" if at > before else "Left")
                    self.pointed(term, name, numbers[at], down=at > 0,
                                 up=at < len(numbers) - 1 or steps[-1] is ...)

    def test_a_value_between_steps_moves_to_the_next_step_each_way(self):
        for name, held, arrow, value in ((NAMES[1], 250, "Right", 300), (NAMES[1], 250, "Left", 200),
                                         (NAMES[1], 2000, "Right", "no limit"),
                                         (NAMES[1], 2000, "Left", 1000),
                                         (NAMES[2], 60, "Right", 75), (NAMES[2], 60, "Left", 50),
                                         # the largest number a 64-bit program holds, under no limit
                                         (NAMES[1], 2**63 - 1, "Right", "no limit"),
                                         (NAMES[2], 2**63 - 1, "Right", "no limit")):
            with self.subTest(name=name, held=held, arrow=arrow):
                term = self.limits({LIMITS[name][0]: held})
                self.point(term, name, held)
                term.keys(arrow)
                self.pointed(term, name, value, up=value != "no limit")

    def test_neither_end_moves_further(self):
        for name, (key, steps, _) in LIMITS.items():
            with self.subTest(name=name):
                term = self.limits({key: 0})
                self.point(term, name, 0, down=False)
                term.keys("Left", "Right")      # ← at the bottom moves nothing: → takes the next
                self.pointed(term, name, steps[1])
                if steps[-1] is ...:
                    continue                    # no top: the walk up passes its last number
                # One step at a time: a save past motion.WAIT draws a wait and drops queued keys.
                for step in steps[2:]:
                    term.keys("Right")
                    self.pointed(term, name, step, up=step != steps[-1])
                term.keys("Right", "Left")      # → at the top moves nothing: ← takes the one under
                self.pointed(term, name, steps[-2])

    def test_past_the_most_digits_written_in_decimal_the_count_goes_on(self):
        # 4300, Python's own most (sys.get_int_max_str_digits) in the program's environment,
        # built from nothing; this test's own has none, whatever its caller's holds
        sys.set_int_max_str_digits(0)
        held = 10 ** 4300 - 1
        # tall enough for every row whole: on a page taller than the window, ↓ pages it first
        term = self.limits({"extra_rounds": held}, size=(140, 100))
        term.keys(*["j"] * 3)
        term.wait(f"› {NAMES[3]}")
        # each drawn as config.toml writes it, in hex past those digits
        for arrow, value, drawn in (("Right", held + 1, hex(held + 1)), ("Left", held, str(held))):
            term.keys(arrow)
            # drawn again, its lines joined: config.toml holds it before a save past motion.WAIT
            # ends its wait, which drops the keys sent meanwhile
            term.wait(lambda screen: drawn in "".join(map(str.strip, lines(screen))))
            self.assertEqual(akconfig.read(self.home)["extra_rounds"], value)

    def test_a_click_on_an_arrow_moves_the_value_as_its_key_does(self):
        term = self.limits()
        for name, (_, steps, default) in LIMITS.items():
            with self.subTest(name=name):
                at = steps.index(default)
                # each click aimed at its row as drawn whole: tmux may be read part way through
                shown = self.pointed(term, name, default)
                for arrow, value in (("▸", steps[at + 1]), ("◂", default), ("◂", steps[at - 1])):
                    row_at = next(number for number, line in enumerate(shown, 1)
                                  if line.startswith(f"› {name}"))
                    column = shown[row_at - 1].index(arrow) + 1
                    term.type(f"\x1b[<0;{column};{row_at}M\x1b[<0;{column};{row_at}m")
                    shown = self.pointed(term, name, value, up=value != steps[-1])
                term.keys("j")

    def test_on_40_cells_a_value_too_wide_beside_its_label_folds_under_it_whole(self):
        # five cells beside the label once held `◂ 300`, its `▸` alone on the line under it
        term = self.limits(size=(40, 40))
        # each label's lines, one too wide for the line wrapped at its words
        for label, value in (([NAMES[1]], "◂ 300 ▸"), ([NAMES[2]], "◂ 50 ▸"),
                             (["Extra rounds with two or fewer", "findings left"], "◂ 2 ▸")):
            with self.subTest(name=label[0]):
                term.keys("j")

                def folded(screen):     # the lit row's lines: tmux may be read mid-draw
                    shown = lines(screen)
                    at = next((number for number, line in enumerate(shown)
                               if line.startswith(f"› {label[0]}")), len(shown))
                    return shown[at:at + len(label) + 1] == [
                        f"› {label[0]}", *(f"  {part}" for part in label[1:]), f"    {value}"]
                term.wait(folded)


if __name__ == "__main__":
    unittest.main()
