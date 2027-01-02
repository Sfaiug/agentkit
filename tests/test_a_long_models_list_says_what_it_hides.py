"""A models table longer than its screen keeps its column names and counts the rows it hides.

The owner, 23 Dec 2026: "what if the model selection is too large and does not fit on the
screen. How is that handeled."  Walked end to end on a session's models page in a terminal, then
laid out at many heights: `c`'s rows under the table or none, folded, plain, a list open over it.
"""

from itertools import product
from pathlib import Path
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home  # noqa: E402
from fixtures.akseat import Seat  # noqa: E402
from fixtures.akterm import Terminal  # noqa: E402
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import drop_list, effort_row, menu, terminal  # noqa: E402

NAMES = ["orchestrates", "builds", "reviews"]
MORE = [f"Model {n}" for n in range(12)]


def hidden(lines):
    """The rows a page says it hides, above and below, on the header's rule too."""
    said = dict(re.findall(r"[ ─-] ([↑^↓v]) (\d+) more(?=  | [─-]|$)", "\n".join(lines), re.M))
    return int(said.get("↑", said.get("^", 0))), int(said.get("↓", said.get("v", 0)))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OnATerminal(unittest.TestCase):
    def _home(self):
        home = Home()
        self.addCleanup(home.close)
        config = home.path / ".agentkit/config.toml"
        config.write_text(config.read_text() + "".join(
            f'\n[models.model-{n}]\nharness = "opencode"\nprovider = "mimo"\nmodel = "acme-{n}"\n'
            f'label = "{label}"\neffort = "high"\n' for n, label in enumerate(MORE)))
        Seat(home, "acme-fix")
        home.tick()
        return home

    def test_a_sessions_models_walked_from_the_first_to_the_last_and_back(self):
        term = Terminal(self._home(), size=(120, 18))
        term.press("acme-fix", "models")

        def at(name):
            """How many models show, and are hidden above and below, the highlight on `name`."""
            lines = [line.rstrip() for line in term.wait(
                lambda screen: "· acme-fix · models" in screen and f"› {name} " in screen).splitlines()]
            self.assertEqual(lines[2].split()[-3:], NAMES)
            return sum(line[27:28] in tuple("○●") for line in lines), *hidden(lines)
        shown, above, below = at("Fable 5.1")
        every = shown + below
        self.assertTrue(above == 0 < below, (above, below))
        term.keys(*["Down"] * (every + 2))
        shown, above, below = at(MORE[-1])
        self.assertEqual((shown + above, below), (every, 0))
        term.keys(*["Up"] * (every + 2))
        self.assertEqual(sum(at("Fable 5.1")), every)

    def test_a_row_cut_by_the_count_stays_under_the_pointer_and_takes_a_click(self):
        term = Terminal(self._home(), size=(100, 35))
        term.wait("esc leave")
        term.keys("c")
        line = lambda screen, text: next(
            (n for n, row in enumerate(screen.splitlines(), 1) if row.startswith(text)), 0)
        before = line(term.wait(lambda s: line(s, "  Model 11") and "↓ 2 more" in s), "  Model 11")
        term.type(f"\x1b[<35;27;{before}M")
        self.assertEqual(line(term.wait(lambda s: line(s, "› Model 11")), "› Model 11"), before)
        term.type("\x1b[<35;1;1M")
        term.wait(lambda screen: line(screen, "  Model 11") == before)
        term.type(f"\x1b[<35;5;{before - 1}M")
        term.wait(lambda screen: line(screen, "  Model 11") == before and "↓ 2 more" in screen)
        term.keys("Escape")
        term.wait("esc leave")
        term.press("acme-fix", "models")
        term.wait("Fable 5.1")
        term.resize(24, 18)
        narrow = term.wait(lambda screen: len(screen.splitlines()[1]) == 24
                           and all(word in screen for word in ("Opus 5.5", "↓", "orche"))).splitlines()
        opus = next(n for n, row in enumerate(narrow, 1) if "Opus 5.5" in row)
        builds = opus + 2
        col = next(n for n, ch in enumerate(narrow[builds - 1], 1) if ch in "■□")
        was = narrow[builds - 1][col - 1]
        term.type(f"\x1b[<35;{col};{builds}M")
        self.assertEqual(line(term.wait(lambda screen: line(screen, "› Opus 5.5")), "› Opus 5.5"), opus)
        term.type(f"\x1b[<0;{col};{builds}M\x1b[<0;{col};{builds}m")
        term.wait(lambda screen: screen.splitlines()[builds - 1][col - 1:col] == ("□" if was == "■" else "■"))


class AtManyHeights(Sandbox):
    def test_the_highlight_shows_an_open_list_s_model_too_and_the_rest_is_counted(self):
        models = self.cfg["models"]
        models.update((label, {**models["opus"], "model": label, "label": label}) for label in MORE)
        efforts = effort_row.listed(["low", "medium", "high", "xhigh", "max"], ["high"], ())
        for width, utf8, under in ((100, True, ()), (100, False, menu.CONFIG_ROWS), (24, True, ()),
                                   (40, True, menu.CONFIG_ROWS), (46, True, menu.CONFIG_ROWS)):
            with mock.patch.object(terminal, "layout_width", return_value=width), \
                    mock.patch.object(terminal, "utf8", return_value=utf8):
                rows, boxes = {}, {}
                body, places = menu.config_body(self.cfg, rows=under, boxes=boxes)
                if width == 46:     # two rows on one line, as Apply's panel has them
                    meters = [(at, at + 20, ("usage", at), ("usage", at)) for at in (1, 24)]
                    body = ["meters", *body]
                    places = {0: (None, meters), **{line + 1: at for line, at in places.items()}}
                for line in places:
                    for row in menu.rows_on(places, line):
                        rows.setdefault(row, []).append(line)
                for height in range(8, 45, 3):
                    top = 0
                    for here in [*rows, *reversed(rows)]:
                        with self.subTest(width=width, height=height, here=here), \
                                mock.patch.object(terminal, "height", return_value=height):
                            top = self.moved(body, places, rows, here, top)
                    for (name, role), (here, *_) in product(
                            (("opus", 1), (MORE[5], 2), (MORE[-1], 1)), efforts):
                        model, nth, *box = ("model", name), *boxes[name, role]
                        laid = drop_list.laid(body, places, (model, nth, *box), efforts, here)
                        listed = {row: [line for line, at in laid[1].items() if at[0] == row]
                                  for row, *_ in efforts}
                        others = {**rows, here: listed[here]}
                        mine = others.pop(model)        # its name shows, so it is not counted
                        with self.subTest(width=width, height=height, model=name, here=here), \
                                mock.patch.object(terminal, "height", return_value=height):
                            top = self.moved(*laid, others, here, top, (mine[0], mine[nth]), listed)

    def test_a_page_s_open_list_s_row_folded_over_lines_shows_none_without_its_name(self):
        ids = [("listed", 0, n) for n in range(6)]
        with mock.patch.object(terminal, "layout_width", return_value=24):
            body, places = menu.page_body([(("row", 0), "Acme", "Model 0"), *(
                (row, None, [("□", "dim"), (f"Model {row[2]}", None), *[("newer: Model 12", "muted")] * (
                    row[2] % 2)]) for row in ids)])
            listed = {row: [line for line, at in places.items() if at[0] == row] for row in ids}
            self.assertEqual([len(lines) for lines in listed.values()], [1, 2] * 3)
            for height in range(8, 20):
                top = 0
                for here in [*ids, *reversed(ids)]:
                    with self.subTest(height=height, here=here), \
                            mock.patch.object(terminal, "height", return_value=height):
                        top = self.moved(body, places, listed, here, top, (), listed)

    def test_any_other_page_counts_them_right_under_its_rows(self):
        rows = [("row", n) for n in range(9)]
        places = {n: (row, [(1, 80, None)]) for n, row in enumerate(rows)}
        for utf8, said in (True, "  ↑ 1 more  ↓ 4 more"), (False, "  ^ 1 more  v 4 more"):
            with self.subTest(utf8=utf8), mock.patch.multiple(
                    terminal, utf8=lambda: utf8, height=lambda: 12, width=lambda: 80,
                    read_key=lambda *_a, **_kw: terminal.Key("esc")), \
                    mock.patch.object(terminal, "frame", return_value={}) as frame:
                menu.matrix_key("acme", [f"row {n}" for n in range(9)], places, rows, rows[4], 1,
                                "a note", "  esc back")
                self.assertEqual([terminal.plain(line, spaced=True) for line in frame.call_args[0][1]],
                                 [*(f"row {n}" for n in range(1, 5)), said, "  a note"])
                self.assertEqual(frame.call_args[1]["more"], "")

    def moved(self, body, places, rows, here, top, over=(), listed={}):
        """The top of the page once the highlight comes to `here` from a page at `top`, `over`
        the lines of the model a list is open for, its name alone on a page of two, and `listed`
        that list's rows, the only ones counted while it is open."""
        def page(row, top):
            return menu.matrix_page(body, places, row, top, (), "esc back")
        top, room = page(here, top)
        shown, spots = menu.page_shown(body, places, here, top, room)
        if fits := len(rows[here]) <= room:
            self.assertEqual([shown[line - top] for line in rows[here]], [body[line] for line in rows[here]])
        self.assertLessEqual({body[line] for line in over[:room - 1]}, set(shown))
        whole, own = ([row for row, lines in of.items() if all(line - top in spots for line in lines)]
                      for of in (rows, listed))
        said = [terminal.plain(line, True) for line in shown]
        if listed:
            at = [list(listed).index(row) for row in own]
            self.assertEqual(hidden(said), (at[0], len(listed) - 1 - at[-1]))
        elif fits:
            self.assertEqual(len(whole) + sum(hidden(said)), len(rows))
        else:           # a row taller than the page, its lines out of view counted too
            self.assertTrue(any(hidden(said)), said)
        # no mark whose model's name is out of view
        self.assertLessEqual({row for row, _, _ in spots.values() if row in rows},
                             {row for row, _, part in spots.values() if part == 0})
        if isinstance(body[0], menu.Heads) and any(
                row[0] == "model" and rows[row][0] > top for row in whole) and (
                room >= menu.page_least(body, places)):
            self.assertEqual(said[0].split()[-3:], NAMES)
        for row in whole[:1] + whole[-1:]:      # the rows beside the counts, under the pointer
            self.assertEqual(page(row, top)[0], top)
        # each row under a count, lit there as a pointer holds it: what is out of view before it
        # and after it stays said, and nothing stands between the rows in view
        counted = listed or rows
        for lit in {row for at in menu.page_said(body, places, top, room) if at < room
                    for row in menu.rows_on(places, top + at) if row in counted}:
            shown, spots = menu.page_shown(body, places, lit, top, room)
            said = [terminal.plain(line, True) for line in (
                terminal.rule_line(said=menu.page_rule(body, places, lit, top, room)), *shown)]
            out = [[line for line in lines if line - top not in spots] for lines in counted.values()]
            at = next(line for line in counted[lit] if line - top in spots)
            self.assertEqual(hidden(said), tuple(sum(lines != [] and (lines[0] > at) == after
                                                     for lines in out) for after in (False, True)), (lit, said))
            self.assertNotIn(" ", "".join(" x"[not lines] for lines in out).strip(), (lit, said))
        return top


if __name__ == "__main__":
    unittest.main()
