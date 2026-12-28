"""A seat's progress is a smooth line of how much of its plan is done, and its count.

The done share is `━` in the word's colour, a half cell `╸` where it ends inside one, then `─` in
the border's for the rest and `done of total`, muted; on a terminal and on a seat's bar alike every cell of the
line is the word's colour, as no colour outside the owner's themes rests on the screen
(12 Nov 2026).  It says nothing of the tasks in flight, which
the line under a highlighted row has, and no screen says when the work will finish.  The rows
draw it in the room they have, never wrapped or cut, and without colour or UTF-8 it reads in
plain characters.  Offline: a throwaway HOME, fake plans and run records, the real renderer.
"""

from contextlib import redirect_stdout
import io
import os
import re
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, history, menu, terminal
from agentkit import record

NOW = 1_800_000_000
WORKING, AMBER, BORDER, MUTED = (terminal.colour(word, shade=terminal.BLACK)
                                 for word in ("working", "needs you", "border", "muted"))


def cells(bar):
    """A tmux-drawn line, a cell at a time: (glyph, ink), its count's last, and what follows
    it."""
    found = []
    for ink, text in re.findall(r"#\[fg=#(\w+)\]([^#]*)", bar):
        found += [(char, ink) for char in text]
    return found, bar.rpartition("#[default]")[2]


class PlanBar(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(menu.time, "time", return_value=NOW))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")

    def test_the_done_share_is_a_line_in_the_words_colour_then_its_count(self):
        drawn, after = cells(menu.last_column("working", 3, 8, 30, tmux=True))
        drawn, count = drawn[:-len("3 of 8")], drawn[-len("3 of 8"):]
        self.assertEqual((count, after), ([(char, MUTED) for char in "3 of 8"], ""))
        self.assertEqual(len(drawn), 30 - len(" 3 of 8"))
        # 23 cells, three eighths of them done: eight and a half
        self.assertEqual("".join(char for char, _ in drawn), "━" * 8 + "╸" + "─" * 14)
        self.assertEqual({ink for char, ink in drawn if char == "─"}, {BORDER})

    def test_a_seat_s_bar_draws_the_line_its_row_draws(self):
        # cell for cell the row's inks in the black theme, each the word's own colour, whichever
        # process writes the bar
        for word, colour in (("working", WORKING), ("needs you", AMBER)):
            with patch.object(terminal, "colour_depth", return_value=24):
                row = terminal.plan_bar(3, 8, 30, 8, word)
            screen = ["".join(f"{int(part):02x}" for part in ink.split(";"))
                      for ink in re.findall(r"38;2;([\d;]+)m[━╸]", row)]
            self.assertEqual(screen, [colour] * 9)
            for light in (False, True):
                with self.subTest(word=word, light=light), \
                        patch.object(terminal, "THEME", terminal.WHITE if light else terminal.BLACK):
                    bar, _ = cells(terminal.plan_bar(3, 8, 30, 8, word, tmux=True))
                    self.assertEqual([ink for char, ink in bar if char in "━╸"], screen)

    def test_on_a_terminal_the_line_rests_in_its_words_colour(self):
        with patch.object(terminal, "colour_depth", return_value=24):
            line = terminal.plan_bar(4, 8, 28, 8, "working")
        inks = re.findall(r"38;2;([\d;]+)m[━╸]", line)
        self.assertEqual(set(inks), {";".join(str(int(WORKING[at:at + 2], 16)) for at in (0, 2, 4))})
        self.assertTrue(terminal.plain(line).endswith(" 4 of 8"))

    def test_eight_colours_draw_the_whole_line_in_the_words_own_tone(self):
        # they hold no tone between the word's and the background, so nothing fades
        for light in (False, True):
            with self.subTest(light=light), patch.object(terminal, "THEME", terminal.WHITE if light else terminal.BLACK), \
                    patch.object(terminal, "colour_depth", return_value=8):
                line = terminal.plan_bar(4, 8, 28, 8, "working")
            self.assertEqual(set(re.findall(r"\x1b\[(\d+)m[━╸]", line)),
                             {terminal.STATE_STYLES["working"][3]})
            self.assertTrue(terminal.plain(line).endswith(" 4 of 8"))

    def test_without_colour_or_utf8_it_reads_in_plain_characters(self):
        self.assertEqual(menu.last_column("working", 3, 7, 20), "━━━━━╸─────── 3 of 7")
        with patch.dict(os.environ, {"LANG": "C", "LC_ALL": ""}):
            self.assertEqual(menu.last_column("working", 3, 7, 20), "======------- 3 of 7")
        # a phone's line is all the room there is: the line takes that and never more
        self.assertEqual(menu.last_column("working", 3, 7, 10, narrow=True), "━╸─ 3 of 7")
        self.assertEqual(menu.last_column("working", 3, 7, 6, narrow=True), "3 of 7")
        self.assertEqual(menu.last_column("working", 3, 7, 6), "━━━╸──── 3 of 7")
        self.assertEqual(menu.last_column("working", 0, 0), "──────── no plan yet")

    def going(self, run_id, owner, ran=0, **extra):
        """A run that seat launched, its first `ran` rounds' directories made as the loop makes
        them when each round's executor starts."""
        directory = config.RUNS / run_id
        directory.mkdir(parents=True)
        for rnd in range(1, ran + 1):
            (directory / f"round-{rnd}").mkdir()
        record.save_state(directory, {
            "run_id": run_id, "title": run_id, "state": "running", "launched_session": owner,
            "repo": self.repo, "executor": "opus", "reviewer": "astra", "rounds": 3,
            "round_summaries": [], "started_at": NOW - 900, **extra})

    def draw(self, width):
        with patch.object(terminal, "width", return_value=width), \
                patch.object(menu, "seat_row_state",
                             return_value={"word": "working", "reason": "", "since": None}), \
                redirect_stdout(io.StringIO()) as out:
            menu.draw(self.cfg, [{"name": "acme-ci", "repo": self.repo, "path": self.repo,
                                  "created": NOW}])
        return out.getvalue().splitlines()

    def test_rows_draw_it_in_the_room_they_have_and_no_estimate(self):
        config.save_session(self.cfg, "acme-ci", "fable", ["opus"],
                            {"repo": self.repo, "cwd": self.repo})
        (config.STATE / "plan-acme-ci.md").write_text("- [x] a\n- [x] b\n- [ ] c\n- [ ] d\n")
        self.going("20261002-1500-fix-ci", "acme-ci", task_file="/t/gh2-fix-ci.md",
                   step="reviewer", step_at=NOW - 60)
        row = next(line for line in self.draw(100) if "acme-ci" in line)
        self.assertRegex(row, r"● working +2 of 4 +1 task +[━╸]+─+$")
        self.assertEqual(terminal.cells(row), 100)      # the whole room, to the content's edge
        # short of room its state and what follows go on their own line, which still takes it
        lines = self.draw(50)
        tail = lines[next(n for n, line in enumerate(lines) if "acme-ci" in line) + 1]
        self.assertRegex(tail, r"^  ● working +2 of 4 +1 task +[━╸]+─+$")
        self.assertEqual(terminal.cells(tail), 50)
        for line in self.draw(100) + lines:
            self.assertNotRegex(line, r"~\d+[mhd] left")
        # the room beside the row holds its line and its count, the line shorter as the room
        # is: never wrapped or cut, its colours kept, and never under the row on one screen
        # while beside it on another one as wide (the owner, 29 Oct 2026)
        info = {"number": "1", "name": "acme-progress-checks", "orchestrator": "gpt-astra",
                "count": "working", "word": "working", "sentence": "", "bar": (1, 6)}
        for width in (120, 99):
            with patch.object(terminal, "colour_depth", return_value=24):
                [line] = menu.v5o_seat_blocks([info], width)[0]
            self.assertEqual(terminal.cells(line), width)
            self.assertRegex(line, r"38;2;77;163;255m[━╸]")   # the tip, in working's colour
            self.assertRegex(terminal.plain(line), " 1 of 6 [━╸]+─+$")
        self.assertFalse(hasattr(menu, "seat_estimate"))
        self.assertFalse(hasattr(history, "estimate_seconds"))

    def test_every_row_on_a_screen_draws_its_line_the_same_way(self):
        # the owner, 29 Oct 2026: short lines beside some rows and long ones under others were
        # one screen drawn two ways.  A narrow screen draws every one under its row, a wider one
        # every one beside it, a draft's mark and a count of any width alike
        rows = [{"number": str(n), "name": name, "orchestrator": "Opus 5.5", "count": "working",
                 "word": "working", "sentence": "", "bar": bar, "unsent": unsent}
                for n, (name, bar, unsent) in enumerate([
                    ("acme-reviews", (113, 117), ""), ("acme-checkout", (12, 13), ""),
                    ("fix-api", (1, 1), ""), ("acme-web", None, ""),
                    ("acme-docs", (4, 8), "a draft")], 1)]
        for width in range(40, 121):
            with self.subTest(width=width):
                blocks = menu.v5o_seat_blocks(rows, width)
                self.assertEqual({len(block) for block in blocks}, {1 if width >= 92 else 2})
        # a draft's mark never takes its row's count's place, nor turns a row
        rows += [dict(rows[3], unsent="a draft"), dict(rows[2], bar=(1, 6), unsent="a draft"),
                 dict(rows[0], word="out of usage", unsent="a draft", back=time.time() + 172800)]
        said = ["113 of 117", "12 of 13", "1 of 1", "no plan yet", "4 of 8", "no plan yet",
                "1 of 6", "back "]
        for width in range(40, 121):
            with self.subTest(width=width):
                blocks = menu.v5o_seat_blocks(rows, width)
                self.assertEqual({len(block) for block in blocks}, {1 if width >= 92 else 2})
                for row, block, count in zip(rows, blocks, said):
                    drawn = " ".join(terminal.plain(line) for line in block)
                    self.assertIn(count, drawn)
                    self.assertEqual("¶" in drawn, bool(row["unsent"]))

    def test_each_column_has_one_place_whatever_a_row_says_and_every_line_ends_on_one_edge(self):
        # the owner, 25 Dec 2026: "Everything should have its place"
        rows = [{"number": str(n), "name": name, "orchestrator": "Opus 5.5 xhigh", "count": word,
                 "word": word, "bar": bar, "tasks": ("t",) * tasks, "back": 1800000000,
                 "unsent": "a draft" * (word == "idle")}
                for n, (name, word, bar, tasks) in enumerate([
                    ("acme-review-flow", "working", (113, 117), 2), ("fix-api", "done", (1, 1), 0),
                    ("acme-web", "working", None, 12), ("acme-docs", "needs you", (4, 8), 1),
                    ("acme-checkout", "idle", None, 0), ("fix-cli", "paused", (2, 14), 0),
                    ("fix-web", "out of usage", (3, 9), 1)], 1)]
        quiet = [dict(row, count="idle", word="idle", bar=None, tasks=(), unsent="") for row in rows]
        columns = (r"(?<=[●✓!○║] )[a-z ]+?(?=  |$)", r"\d+ of \d+|no plan yet|back [^ ].*?(?=  |$)",
                   r"[━╸─]+$", "¶", r"\d+ tasks?")
        for width in range(40, 131):
            with self.subTest(width=width):
                lines = [terminal.plain(line, spaced=True).rstrip()
                         for block in menu.v5o_seat_blocks(rows, width) for line in block]
                # the tasks end in theirs, and under 50 columns give way: every row keeps its line
                places = [{found.end() if each == columns[-1] else found.start()
                           for line in lines for found in re.finditer(each, line)}
                          for each in columns]
                self.assertEqual([len(each) for each in places], [1, 1, 1, 1, width >= 50],
                                 "\n".join(lines))
                self.assertLessEqual({len(line) for line in lines if line[-1] in "━╸─"},
                                     {min(width, 120)})
                self.assertEqual(*(menu.v5o_column_widths(each, width) for each in (rows, quiet)))

    def test_a_long_return_leaves_its_row_the_tasks_and_a_draft_s_word_every_row_its_line(self):
        rows = [{"number": "1", "name": "acme-checkout", "orchestrator": "Opus 5.5 xhigh",
                 "count": word, "word": word, "bar": (3, 8), "tasks": ("t",) * 12, "unsent": "a draft",
                 "back": time.time() + 172800} for word in ("out of usage", "working")]
        for width, tasks, word in ((40, "", ""), (49, "", " unsent"), (60, " 12 tasks", " unsent"),
                                   (120, " 12 tasks", " unsent")):
            back, line = (terminal.plain(lines[-1]) for lines in menu.v5o_seat_blocks(rows, width))
            self.assertRegex(back, rf" back \w+ \d+:\d+{tasks} ¶{word}$")
            self.assertRegex(line, rf" 3 of 8 ¶{tasks} ━+╸?─+$")

    def test_a_stand_in_s_main_is_whole_where_it_fits_and_takes_no_row_s_line(self):
        rows = [{"number": "1", "name": "acme-web", "orchestrator": "Opus 5.5 xhigh", "count": "working",
                 "word": "working", "bar": (3, 8), "main": main} for main in ("Fable 5.1", None)]
        for width, main in (40, " ▒ for F"), (60, " ▒ for Fable 5.1"), (87, ""), (120, " ▒ for Fable 5.1"):
            lines = [terminal.plain(line, spaced=True) for line in sum(menu.v5o_seat_blocks(rows, width), [])]
            self.assertRegex(lines[0], rf"^   1   acme-web  Opus 5.5 xhigh{main}\S*(  .*)?$")
            for line in lines[len(lines) // 2 - 1::len(lines) // 2]:
                self.assertRegex(line, r"● working +3 of 8 +━+╸?─+$")
        for model in ("Opus 5.5 xhigh", "Fable 5.2 xhigh"):
            stand = dict(rows[0], name="acme-checkout-redesign", orchestrator=model, tasks=("t",))
            draft = [stand, dict(rows[1], unsent="a draft")]
            for width in range(50, 121):
                self.assertEqual(menu.v5o_column_widths([stand, rows[1]], width),
                                 menu.v5o_column_widths(draft, width))
                first, second = (terminal.plain(lines[-1]) for lines in menu.v5o_seat_blocks(draft, width))
                self.assertRegex(first, r"3 of 8 1 task [━╸─]{7,}$")
                self.assertRegex(second, r"3 of 8 ¶ unsent [━╸─]{7,}$")

    def test_a_name_is_cut_before_a_long_model_is(self):
        row = {"number": "1", "name": "acme-checkout-redesign", "count": "working", "word": "working",
               "orchestrator": "LongCat 2.5 Flash Free xhigh", "model": "LongCat 2.5 Flash Free"}
        for width in range(45, 121):
            head = terminal.plain(menu.v5o_seat_blocks([row], width)[0][0])
            self.assertIn(row["orchestrator"], head)
            self.assertEqual("…" in head, width < 59, width)

    def test_a_row_draws_its_last_column_in_the_cells_it_truly_has_left(self):
        # long name and model columns leave the bar few cells: neither it nor a sentence
        # runs past the edge, and each is there whole or cut with its `…`
        info = {"number": "1", "name": "acme-integration-checks", "orchestrator": "gpt-astra",
                "count": "working", "word": "working", "sentence": "", "bar": (1, 9), "runs": []}
        asks = dict(info, count="needs you", word="needs you", sentence="Merge #75 first?")
        for width in (60, 61, 62, 101, 102):
            for depth in (0, 8, 24):
                with self.subTest(width=width, depth=depth), \
                        patch.object(terminal, "colour_depth", return_value=depth):
                    bar, ask = menu.v5o_seat_blocks([info, asks], width)
                    for line in bar + ask:
                        self.assertLessEqual(terminal.cells(line), width, line)
                    # short of room each goes under its row, with colour or without
                    self.assertEqual((len(bar), len(ask)), (2, 2) if width < 102 else (1, 1))
                    self.assertIn("1 of 9", terminal.plain("".join(bar)))
                    # a row asking draws its line too, and its question opens under it, never
                    # beside it
                    self.assertIn("1 of 9", terminal.plain("".join(ask)))
                    self.assertNotIn("Merge", terminal.plain(" ".join(ask)))

    def test_a_row_s_head_never_runs_past_the_screen(self):
        # the widest number, name, model and state at once: the name and the model share what
        # the number and the state leave; every head fits and states align beside or below it
        narrow = {"number": "1", "name": "acme", "orchestrator": "gpt-astra", "count": "working",
                  "word": "working", "sentence": "", "bar": (3, 7), "runs": []}
        wide = {"number": "1234", "name": "acme-integration-testing",
                "orchestrator": "acme-model-max", "count": "needs you", "word": "needs you",
                "sentence": "Merge first?", "bar": None, "runs": []}
        for width in range(6, 131):
            for depth in (0, 24):
                with self.subTest(width=width, depth=depth), \
                        patch.object(terminal, "colour_depth", return_value=depth):
                    rows = [menu.v5o_seat_blocks(infos, width) for infos in
                            ([narrow], [wide], [dict(wide, sentence="")], [narrow, wide])]
                    for line in (line for blocks in rows for block in blocks for line in block):
                        self.assertLessEqual(terminal.cells(line), min(width, 120), line)
                    if width >= 30 and not depth:
                        states = [next(line for line in block if label in line)
                                  for block, label in zip(rows[-1], ("● working", "! needs you"))]
                        self.assertEqual(states[0].index("● working"), states[1].index("! needs you"),
                                         states)

    def test_a_highlighted_head_keeps_its_number_at_any_width(self):
        # below the narrowest head the rest is cut, never the indent the highlight's `›` takes
        info = {"number": "1", "name": "acme", "orchestrator": "gpt-astra", "count": "working",
                "word": "working", "sentence": "", "runs": [], "repo": None}
        groups = ([{"name": "acme", "checkout": None, "seats": [info]}], [info], 0, {})
        for width in range(11, 41):
            for number in ("1", "1234"):
                for depth in (0, 24):
                    with self.subTest(width=width, number=number, depth=depth), \
                            patch.dict(info, number=number), \
                            patch.object(terminal, "width", return_value=width), \
                            patch.object(terminal, "height", return_value=100), \
                            patch.object(terminal, "colour_depth", return_value=depth), \
                            patch.object(menu, "usage_lines", return_value=[]), \
                            patch.object(menu, "usage_rows", return_value=[]), \
                            redirect_stdout(io.StringIO()) as output:
                        drawn = {}
                        menu.draw({}, [], groups=groups, drawn=drawn, cursor="acme")
                        lines = terminal.ANSI.sub("", output.getvalue()).splitlines()
                        row = next(row for row, spot in drawn["spots"].items()
                                   if spot[0] == "acme")
                        # its band's blanks off, to the layout's edge
                        self.assertRegex(lines[row - 1].rstrip(), rf"^› +{number}(  |$)")
                        self.assertLessEqual(terminal.cells(lines[row - 1]), width)

    def test_a_phone_s_tasks_line_never_runs_past_the_screen(self):
        # the progress line keeps its room below a narrow row, even with a state line between
        for width, done, total in ((22, 127, 143), (24, 4999, 9999), (30, 3, 7), (40, 3, 7)):
            info = {"number": "1", "name": "acme", "orchestrator": "sol", "count": "working",
                    "word": "working", "sentence": "", "bar": (done, total), "solo": True}
            for depth in (0, 8, 24):
                with self.subTest(width=width, depth=depth), \
                        patch.object(terminal, "colour_depth", return_value=depth):
                    block = menu.v5o_seat_blocks([info], width)[0]
                    for line in block:
                        self.assertLessEqual(terminal.cells(line), width, line)
                    self.assertIn(f"{done} of {total}", terminal.plain(block[-1]))

    def test_a_seat_waiting_to_land_wraps_or_cuts_its_sentence_as_any_row_does(self):
        info = {"number": "1", "name": "acme-ci", "orchestrator": "fable", "count": "working",
                "word": "working", "bar": (0, 6), "runs": [],
                "sentence": "waiting · 3rd in line to land on release/acme-api-integration"}
        for width in (40, 50, 60, 100):
            with self.subTest(width=width):
                for line in menu.v5o_seat_blocks([info], width)[0]:
                    self.assertLessEqual(terminal.cells(line), width, line)



if __name__ == "__main__":
    unittest.main(verbosity=2)
