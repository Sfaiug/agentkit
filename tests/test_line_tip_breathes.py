"""While a model works, the tip of its seat's line breathes.

The owner's design (14 Oct 2026): motion means a model is working right now.  The `●` of a
working seat breathes, and in the same phase so does the tip of its row's progress line; the
line the highlighted row opens, which draws no task's squares (the owner, 17 Nov 2026), and a
seat that needs you or is done, stand still.  Offline: a temporary HOME, fake seats and runs,
the motion clock read, no terminal.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, motion, terminal  # noqa: E402

WORDS = {"acme-api": "working", "acme-docs": "needs you"}


def run(name, seat, **state):
    return Path(name), {"run_id": name, "launched_session": seat, "started_at": 9000,
                        "task_file": f"/t/{name}.md", **state}


class Breathes(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(terminal, "colour_depth", return_value=24))
        self.stack.enter_context(patch.object(terminal, "_POINTER", None))
        self.stack.enter_context(patch.object(menu, "seat_row_state", side_effect=lambda cfg, s, **_kw:
                                              {"word": WORDS[s["name"]], "reason": "", "since": None}))
        self.seats = [{"name": name, "repo": "", "path": "", "created": 9000} for name in WORDS]
        for name in WORDS:
            config.save_session(self.cfg, name, "opus", ["astra"])
            config.plan_path(name).write_text("- [x] a\n- [x] b\n- [ ] c\n- [ ] d\n")
        self.records = [run("g1", "acme-api", state="running", step="reviewer"),
                        run("g2", "acme-api", state="queued"),
                        run("g3", "acme-docs", state="running", step="executor")]

    def drawn(self, cursor, width=99):       # where the working line ends on half a cell
        clock = motion.Clock()
        clock.grows = {}            # opened long ago: no line grows in
        with patch.object(terminal, "width", return_value=width), \
                patch.object(terminal, "height", return_value=30), \
                redirect_stdout(io.StringIO()) as out:
            menu.draw(self.cfg, self.seats, menu.KEYS, 0, cursor, {}, look=False,
                      records=self.records, clock=clock,
                      pointing=width > 59)    # narrower, its options leave a line little room
        lines = terminal.ANSI.sub("", out.getvalue().split("\033[J")[0]).split("\n")
        # the highlighted row's band runs on to the layout's edge in blanks
        return [line.replace("\033[K", "").rstrip() for line in lines], clock

    def cell(self, lines, row_of, char, last=True):
        row = next(n for n, line in enumerate(lines, 1) if char in line and row_of(line))
        line = lines[row - 1]
        return row, terminal.cells(line[:line.rfind(char) if last else line.find(char)]) + 1

    def test_the_tip_breathes_and_nothing_else_of_theirs(self):
        lines, clock = self.drawn("acme-api")
        tip = self.cell(lines, lambda line: " acme-api " in line, "╸")
        self.assertIn(tip, clock.cells)
        # the two model lines acme-api opens at the top hold still
        top = next(n for n, line in enumerate(lines, 1) if "build   6 Astra xhigh" in line)
        self.assertEqual(lines[top].strip(), "Opus 5.5 xhigh  review  6 Astra xhigh")
        self.assertFalse([cell for cell in clock.cells if cell[0] in (top, top + 1)])
        # a seat that needs you holds its line still
        still = self.cell(lines, lambda line: " acme-docs " in line, "━")
        self.assertNotIn(still, clock.cells)

    def test_a_tip_on_the_line_under_a_narrow_row_breathes(self):
        for width, tip in ((59, "━"), (40, "╸")):
            lines, clock = self.drawn("acme-api", width)
            row = self.cell(lines, lambda line: " acme-api " in line, "●")[0] + 1
            line = lines[row - 1]
            self.assertRegex(line, f"^ +━*{tip}─+ 2 of 4 · 2 tasks$")
            self.assertIn((row, terminal.cells(line[:line.rfind(tip)]) + 1), clock.cells)

    def test_draft_glyphs_stay_still(self):
        self.seats = self.seats[:1]
        self.records = self.records[:1]
        for width in (120, 59, 40):
            for draft in ("explain ━ please", "explain ■□□ please",
                          "example " * 8 + "╸ ■□□ ■■□ ■■■"):
                with self.subTest(width=width, draft=draft), patch.object(
                        menu, "seat_row_state", return_value={"word": "working", "reason": "",
                                                             "unsent": draft, "since": None}):
                    lines, clock = self.drawn("acme-api", width)
                    dot = self.cell(lines, lambda line: " acme-api " in line, "●")
                    # the row keeps its own progress line beside the mark, its tip breathing
                    bar = next(n for n, line in enumerate(lines, 1) if "2 of 4" in line)
                    self.assertIn(dot, clock.cells)
                    self.assertEqual({row for row, _ in set(clock.cells) - {dot}}, {bar})

    def test_only_the_last_bar_cell_breathes_in_each_palette(self):
        for light in (False, True):
            for width in (100, 59, 40):
                with self.subTest(light=light, width=width), \
                        patch.object(terminal, "colour_depth", return_value=24), \
                        patch.object(terminal, "THEME", terminal.WHITE if light else terminal.BLACK):
                    lines, clock = self.drawn("acme-docs", width)
                    dot = self.cell(lines, lambda line: " acme-api " in line, "●")
                    row = dot[0] + (width < 60)
                    line = lines[row - 1]
                    tip = max(line.rfind("━"), line.rfind("╸"))
                    self.assertEqual(set(clock.cells),
                                     {dot, (row, terminal.cells(line[:tip]) + 1)})

    def test_each_breathes_in_the_dots_phase(self):
        config.plan_path("acme-api").write_text("- [x] a\n" + "- [ ] b\n" * 29)      # half a cell alone
        lines, clock = self.drawn("acme-api")
        dot = self.cell(lines, lambda line: " acme-api " in line, "●", last=False)
        tip = self.cell(lines, lambda line: " acme-api " in line, "╸")
        for now in (0.0, 0.5, 1.0):
            dim = motion.breath(now)
            self.assertEqual(terminal.plain(clock.cells[tip][0](now)), "╸")
            self.assertIn(terminal.faded("working", motion.DIMMER * dim)[1:].lower(),
                          "".join(f"{int(part):02x}" for part in clock.cells[tip][0](now)
                                  .split("38;2;")[1].split("m")[0].split(";")))
            self.assertIn(dot, clock.cells)


if __name__ == "__main__":
    unittest.main()
