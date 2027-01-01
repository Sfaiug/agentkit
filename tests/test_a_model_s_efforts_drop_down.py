"""A model's efforts drop open a line under its cell, a line each, marks under the cell's, those
off dim, the box as wide as the cell's column, over rows that stay; on a page 14 rows high its
light and the column heads stay, the pointer off it too, and a click beside it closes it and does
nothing else, on the header too; nothing under it moves over it.  A seat's orchestrator picks one
there and runs at it once the page closes.  In-process over a Sandbox's config, and on a pty."""

import json
import re
import unittest
from unittest.mock import patch

from test_config_effort_words import ConfigBodyHelpers
from test_config_matrix import DOWN, ENTER, ESC, RIGHT, SPACE, UP, Screen, row
from agentkit import drop_list, effort_row, menu, orch, terminal

EVERY = ["low", "medium", "high", "xhigh", "max", "minimal"]


class Drawn(ConfigBodyHelpers):
    def opened(self, column, width, utf8=True):
        """Opus's line, its page before and with `column`'s open, the places, the box's ends."""
        record = {"orchestrator": "opus", "workers": ["opus", "astra"], "reviewers": ["opus"]}
        with patch.object(terminal, "layout_width", return_value=width), \
                patch.object(terminal, "utf8", return_value=utf8):
            boxes = {}
            lines, places = menu.config_body(self.cfg, None, 0, record, rows=(), boxes=boxes)
            rows = effort_row.listed(menu.effort_levels(self.cfg["models"]["opus"], self.cfg),
                                     ["xhigh", "minimal"], ["low"])     # one it no longer offers
            cell = (("model", "opus"), *boxes["opus", column])
            laid, spots = drop_list.laid(lines, places, cell, rows, None)
        at = sorted(line for line, (what, _) in places.items() if what == cell[0])[cell[1]]
        return (at, *([terminal.plain(line, True) for line in page] for page in (lines, laid)),
                spots, cell[2] - 1, cell[2] + cell[3] - 2)

    def test_a_line_under_the_words_as_wide_as_their_column_over_rows_that_stay(self):
        for column in range(3):
            at, before, after, spots, left, right = self.opened(column, 100)
            marks = [n for n, char in enumerate(before[at]) if char in "●■"]
            self.assertEqual((left, right),
                             (marks[column] - 2, marks[column] + marks[1] - marks[0] - 3))
            self.assertEqual([line[left:right + 1].split() for line in after[at + 1:at + 9]], [
                ["┌" + "─" * (right - left - 1) + "┐"],     # `−`: some of Apply's sessions
                *(["│", mark, word, "│"] for mark, word in zip("−□□■□■", EVERY)),
                ["└" + "─" * (right - left - 1) + "┘"]])
            for line, was in zip(after, before + [""] * 9):       # nothing else moved
                self.assertEqual((line[:left].rstrip(), line[right + 1:]),
                                 (was[:left].rstrip(), was[right + 1:]))
            self.assertEqual({what if what[0] == "effort" else cells[0][3]     # all else beside
                              for what, cells in spots.values()},
                             {drop_list.BESIDE, *(("effort", word) for word in EVERY)})
        self.assertEqual(self.opened(2, 120)[-1], 119)      # the last role's: to the layout's end
        row = {0: (("model", "x"), [])}         # an off row's word dim; a word it cuts, blank
        with patch.object(terminal, "colour_depth", return_value=256), \
                patch.object(terminal, "utf8", return_value=True):
            self.assertIn(terminal.styled("low", "dim"), drop_list.laid(
                [""], row, (row[0][0], 0, 1, 12), [(("effort", "low"), "□", "low", 0)], None)[0][2])
            under = ["", f"ab 星星星 {terminal.styled('x', 'accent')}", "a bc def g Contributor"]
            lines = drop_list.laid(under, row, (row[0][0], 0, 5, 4), [], None)[0]
            self.assertEqual([terminal.plain(line, True) for line in lines[1:]],
                             ["ab  ┌──┐  x", "a bc└──┘ g Contributor"])
            self.assertTrue(lines[1].endswith(terminal.styled("x", "accent")))
            self.assertEqual(drop_list.laid(under, row, (row[0][0], 0, 14, 4), [], None)[0][2],
                             "a bc def g   └──┘")
        at, _, after, *_ = self.opened(1, 40, utf8=False)    # folded: under its role's own line
        left = after[at].index(" x ") - 1
        self.assertEqual((after[at].split(), after[at + 1][left:], after[at + 2][left:left + 3]),
                         (["builds", "x", "xhigh"], "+" + "-" * (38 - left) + "+", "| -"))

    def test_the_column_names_stay_over_the_last_models_a_list_covers(self):
        body = [menu.Heads(" " * 12 + "builds"), "  Opus 5.5  ■ low", "│ ■ low", "│ □ high", "└"]
        for kind in menu.LISTS:
            for over in ("model", "opus"), ("harness", "claude"):   # one with none left, over all
                places = {1: (over, []), 2: ((kind, "low"), []), 3: ((kind, "high"), [])}
                said = [terminal.plain(line) for line in menu.page_said(body, places, 1, 4).values()]
                self.assertEqual([line.split() for line in said], [["builds"]])

    def test_each_effort_is_one_row_no_other_reads_as_and_a_click_on_any_letter_of_it_its_own(self):
        every = ["low", "high", "低", "\\u4f4e"]       # the last spelt as the third's escape
        for utf8, words in ((True, ["low", "high", "低", "\\x5cu4f4e"]),
                            (False, ["low", "high", "\\u4f4e", "\\x5cu4f4e"])):
            with patch.object(terminal, "utf8", return_value=utf8), \
                    patch.object(terminal, "colour_depth", return_value=0):
                rows = effort_row.listed([*every, "low"], ["high"])
                lines, places = drop_list.laid([""], {0: (("model", "x"), [])}, (
                    ("model", "x"), 0, 1, 14), rows, ("effort", "high"))
                on, off, _ = effort_row.MARKS[not utf8]
                self.assertEqual([line[1:-1].rstrip() for line in lines[2:-1]], [
                    f"[{on}]high" if word == "high" else f" {off} {word}" for word in words])
                spots = {line + 3: place for line, place in
                         menu.page_places(places, 0, len(lines)).items()}
                self.assertEqual([terminal.under(terminal.Key("click", col=col, row=at), spots).what
                                  for at, word in enumerate(words, 5)
                                  for col in (5, 4 + terminal.cells(word))],
                                 [("effort", word) for word in every for _ in range(2)])


class Keys(unittest.TestCase):
    def test_at_14_rows_the_light_stays_and_a_click_beside_does_nothing_but_close_it(self):
        screen = Screen(self, rows=14)
        for keys, word in ((DOWN + RIGHT * 3 + ENTER, "xhigh"), (DOWN * 9, "max"), (UP * 9, "low")):
            lines = screen.through(keys)
            self.assertIn(f"│ {lines.lit[1]} {word} ", lines[lines.lit[0]])
            # a count of the rows above may lead the heads on their line
            self.assertIn(list(orch.ROLE_HEADS), [line.split()[-3:] for line in lines])
        for at, mark in ((b"99;9", "■"), (b"40;1", "□")):    # the pointer off it, on the header
            lines = screen.press(b"\x1b[<35;%bM" % at)      # too: its light stays, and Space acts
            self.assertIn(f"│ {lines.lit[1]} low ", lines[lines.lit[0]])
            screen.press(SPACE, lambda now: f"│ {mark} low " in now[lines.lit[0]])
        before = screen.session.read_bytes()
        lines = screen.click(5, 3, lambda lines: not any("│" in line for line in lines))  # a meter
        self.assertEqual((lines[0].split("  ")[0], screen.session.read_bytes()),
                         ("agentkit · fix-api · models", before))
        screen.through(ENTER)
        screen.click(40, 1, lambda lines: not any("│" in line for line in lines))   # the header
        screen.leave()

    def test_a_mark_another_window_sets_under_the_list_is_not_drawn_over_it(self):
        screen = Screen(self, workers=("opus",))
        at = row(screen.through(DOWN + RIGHT * 3 + ENTER), "haiku")[0]
        mark = len(screen.text())
        screen.session.write_text(json.dumps({**screen.record(), "workers": ["opus", "haiku"]}))
        screen.frame(lambda lines: lines[at - 1].endswith("┐  ■ xhigh"), after=mark)
        # its line drawn whole, and no frame of a mark filling on it
        self.assertEqual(set(re.findall(rf"\x1b\[{at};(\d+)H", screen.text()[mark:])), {"1"})
        screen.through(ESC)
        screen.leave()


class Picked(unittest.TestCase):
    def test_a_seats_orchestrator_picks_in_its_list_and_runs_at_it_once_the_page_closes(self):
        screen = Screen(self)
        screen.frame()
        given, record = screen.path.read_bytes(), screen.session.read_bytes()
        box = lambda lines: [ln.split("│")[1].split() for ln in lines if ln.count("│") == 2]
        lines = screen.through(DOWN + RIGHT + SPACE)    # Space on its words: their list
        self.assertEqual(sum(box(lines), []), "○ low ○ medium ○ high ● xhigh ○ max".split())
        self.assertEqual(lines[-1], "  ↑↓ move   ⏎ close the list   esc back")  # on its own
        self.assertIn("␣ pick", screen.through(DOWN)[-1])
        lines = screen.through(SPACE)
        self.assertEqual([mark for mark, _ in box(lines)], ["○", "○", "○", "○", "●"])
        self.assertIn("● max", row(lines, "opus")[1])   # its row says it; the list stays open
        self.assertEqual(screen.session.read_bytes(), record)     # held till the page closes
        screen.through(ESC)
        screen.leave()
        self.assertEqual((screen.effort("opus"), screen.path.read_bytes()), ("max", given))

    def test_what_a_role_continues_with_picks_the_one_it_runs_at_saved_where_it_stands(self):
        for session in (None, "fix-api"):      # the model's own; its record's
            screen = Screen(self, session=session)
            haiku = lambda lines: row(lines, "haiku")[1].split("Haiku 4.5")[-1].split()
            screen.press(DOWN * 2 + RIGHT + b"w", lambda lines: haiku(lines)[1:3] == ["▒", "xhigh"])
            lines = screen.press(RIGHT + SPACE, lambda lines: "│ ○ none" in str(lines))
            self.assertIn(" ● xhigh", lines[lines.lit[0]])
            at, line = next(pair for pair in enumerate(lines, 1) if "○ none" in pair[1])
            screen.click(line.index("none") + 1, at, lambda now: haiku(now)[1:3] == ["▒", "none"])
            screen.through(ESC)
            screen.leave()
            haikus = (screen.record()["efforts"] if session else screen.saved()["models"])["haiku"]
            self.assertEqual((haikus["effort"], haikus["exec_effort"]), ("xhigh", "none"))

    def test_enter_on_the_mark_of_what_a_seat_continues_with_opens_its_list(self):
        screen = Screen(self)
        screen.frame()
        screen.press(b"w", lambda lines: "▒" in row(lines, "fable")[1])
        lines = screen.through(ENTER)
        self.assertIn(" ● xhigh", lines[lines.lit[0]])
        screen.through(ESC)
        screen.leave()


if __name__ == "__main__":
    unittest.main()
