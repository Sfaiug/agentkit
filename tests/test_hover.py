"""Whatever a click there acts on lights up under the pointer, on every screen, as the keys light
it: a row on the selection to the layout's last column, a key-line item or a cell on it over its
width, and that goes when the pointer leaves; what no click acts on -- a model's name, the
arrows' words -- is as blank space.  The keys and the pointer never show two highlights, nothing
is acted on while the pointer has the highlight out, and a flood of moves is one draw.

The screens under the menu run in this process on the real `terminal.read_key`, the keyboard
taken, their keys on a pipe written whole before they read, the way one read finds a flood:
a move of the pointer is the SGR report a terminal in modes 1003 and 1006 sends.  What a screen
writes is played onto a grid of cells (`played`), so a test reads what the screen shows, not how
it was written.  The main menu and the effort shimmer run in children on ptys through
tests/test_menu_keys.py and tests/test_config_matrix.py, with real terminals.  Nothing here reads the
owner's ~/.agentkit, starts a session or reaches a project; the only process signalled is the
test's own child.
"""

from collections import namedtuple
import io
import os
from pathlib import Path
import re
import select
import sys
import termios
import threading
import time
import types
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, call, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, motion, terminal
from agentkit.themes import RAINBOW
from test_config_matrix import Screen
from test_menu_keys import Menu
from fixtures.sandbox import Sandbox

ESC, RIGHT, DOWN = b"\x1b", b"\x1b[C", b"\x1b[B"
Cell = namedtuple("Cell", "char lit reverse fore")


def heads_line(lines):
    """Where the page under the meters begins: the column headings over the models."""
    return next(number for number, line in enumerate(lines) if line.split()[:1] == ["orchestrates"])


FEATURES = [
    {"id": "dark", "name": "Dark mode", "you": False, "everyone": False, "you_switchable": True},
    {"id": "beta", "name": "Beta search", "you": True, "everyone": False, "you_switchable": True},
]


def move(col, row):
    """The pointer moved to `col`, `row` with no button down, as mode 1003 reports it in 1006."""
    return f"\x1b[<35;{col};{row}M".encode()


def played(text, rows=40):
    """The screen `text` leaves: {row: [Cell]}, rows from 1; `lit` where a background is set,
    `fore` the foreground's colour where one is."""
    grid, row, col, back, reverse, fore, saved = {}, 1, 1, False, False, None, (1, 1)
    for token in re.findall(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[78]|.", text, re.S):
        if token in ("\x1b7", "\x1b8"):              # the cursor kept, and back where it was
            saved, (row, col) = ((row, col), (row, col)) if token == "\x1b7" else (saved, saved)
        elif not token.startswith("\x1b["):
            if token == "\r":
                col = 1
            elif token == "\n":                  # the terminal's own \r\n
                if row == rows:
                    grid = {number - 1: line for number, line in grid.items() if number > 1}
                else:
                    row += 1
                col = 1
            else:
                line = grid.setdefault(row, [])
                line += [Cell(" ", False, False, None)] * (col - 1 - len(line))
                line[col - 1:col] = [Cell(token, back, reverse, fore)]
                col += 1
            continue
        params, final = token[2:-1], token[-1]
        if final == "H":
            row, col = (int(part) for part in params.split(";")) if params else (1, 1)
        elif final == "A":
            row -= int(params or 1)
        elif final in "KJ":
            grid[row] = grid.get(row, [])[:col - 1]
            for below in range(row + 1, rows + 1) if final == "J" else ():
                grid.pop(below, None)
        elif final == "m":
            codes = [int(code or 0) for code in params.split(";")]
            while codes:
                code = codes.pop(0)
                if code in (38, 48):
                    size = 2 if codes[0] == 5 else 4        # 5;n or 2;r;g;b
                    colour, codes = tuple(codes[:size]), codes[size:]
                    back = back if code == 38 else True
                    fore = colour if code == 38 else fore
                else:
                    back = back and code not in (0, 49)
                    fore = fore if code not in (0, 39) else None
                    reverse = code == 7 or reverse and code not in (0, 27)
    return grid


def texts(grid):
    """Each row's text, row 1 first, its trailing blanks gone."""
    return ["".join(cell.char for cell in grid.get(row, [])).rstrip()
            for row in range(1, max(grid, default=0) + 1)]


def marked(grid, kind):
    """{row: the text of the cells drawn `lit` or `reverse` on it}."""
    return {row: "".join(cell.char for cell in line if getattr(cell, kind)).strip()
            for row, line in grid.items() if any(getattr(cell, kind) for cell in line)
            and "  Machines  " not in "".join(cell.char for cell in line)}  # nor the open tab


def highlighted(grid):
    """The rows the keys' highlight is on: the ones starting with its `›`."""
    return [line for line in texts(grid) if line.startswith("›")]


def first_mark(grid, text):
    """(column, row) of the first thing drawn after `text` on its row: a model's or a feature's
    first mark."""
    col, row = at(grid, text)
    after = col - 1 + len(text)
    line = texts(grid)[row - 1]
    return after + next(n for n, char in enumerate(line[after:]) if not char.isspace()) + 1, row


def on(menu, name):
    """Wait for `menu` to show `name`'s row highlighted."""
    menu.until(lambda text: any(name in line for line in highlighted(played(text))),
               f"{name} highlighted")


def at(grid, text, nth=0):
    """(column, row) of the `nth` place `text` is drawn, counted from 1."""
    found = [(line.index(text) + 1, row) for row, line in enumerate(texts(grid), 1)
             if text in line]
    return found[nth]


def no_frame_passes():
    """A frame (motion.FRAME) that no reading of a flood of moves can outlast, however slow the
    host: the draws counted are the ones for where the pointer ended, never one a frame's passing
    adds while the flood is still read."""
    return patch.object(terminal.motion, "FRAME", 60.0)


def run(screen, *keys, cols=100, rows=40, depth=24):
    """`screen()` read off `keys` on a taken keyboard in `depth` colours: what it answered, each
    whole screen it wrote -- the writes from one top-left to the next -- played (`played`).

    The first of `keys` is on the pipe whole before the screen reads, the way one read finds a
    flood, and each after it once the screen has read all before it and drawn what they asked
    for; the pipe is closed behind the last, so a screen reading past them ends on its EOF.
    Nothing fades where the highlight left (tests/test_highlight_glows.py's), so a key goes in
    on the screen as drawn, not on a fade a slow host's frames still write.
    """
    read, write = os.pipe()
    os.write(write, keys[0])
    out, done = io.StringIO(), threading.Event()

    def feed():
        for chunk in keys[1:]:
            if callable(chunk):
                if not done.is_set():
                    chunk()
                continue
            size = -1
            while not done.is_set() and (select.select([read], [], [], 0)[0]
                                         or not size or size != len(out.getvalue())):
                size = len(out.getvalue())
                time.sleep(0.15)
            if not done.is_set():
                os.write(write, chunk)
        os.close(write)
    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    with open(read, "rb", buffering=0) as stdin, patch.object(sys, "stdin", stdin), \
            redirect_stdout(out), \
            patch.multiple(terminal, _TAKEN=types.SimpleNamespace(again=(None, None)),
                           _KEYED=b"", _POINTER=None, _SPOTS={},
                           _POINTED=terminal.Spot(), _MOVED=0.0, _NEXT=None, _HELD=None,
                           _AWAY=False, _ASKED=False), \
            patch.object(terminal, "colour_depth", return_value=depth), \
            patch.object(motion.Clock, "light", lambda clock, now, moves: None), \
            patch.dict(os.environ, {"COLUMNS": str(cols), "LINES": str(rows),
                                    "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}):
        try:
            answer = screen()
        finally:
            done.set()
            feeder.join()
    text, screens = out.getvalue(), []
    for end in [match.start() for match in re.finditer(re.escape("\x1b[H"), text)][1:] + [None]:
        screens.append(played(text[:end], rows))
    return answer, screens


class Screens(Sandbox):
    """Each screen under the menu, read in this process."""

    def setUp(self):
        super().setUp()
        self.metered()
        self.seat = "fix-api"
        self.selected = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}

    def matrix(self, *keys):
        """The models page of the seat, `c` with none: each screen it drew."""
        return run(lambda: menu.config_matrix(self.cfg, None, self.seat,
                                              self.selected, {}), *(keys or [ESC]))[1]

    def assertOneHighlight(self, grid, text):
        rows = highlighted(grid)
        self.assertEqual(len(rows), 1, texts(grid))
        self.assertIn(text, rows[0])

    def test_the_matrix_lights_the_row_and_the_cell_under_the_pointer(self):
        first = self.matrix()[0]
        self.assertOneHighlight(first, "Fable 5.1")
        label = at(first, "6 Astra")
        beside = (label[0] + len("6 Astra") + 1, label[1])   # on its row, between its cells
        line = texts(first)[label[1] - 1]
        mark = (line.index("○", label[0]) + 1, label[1])          # its orchestrator mark
        # blank on its row is on nothing: nothing lights, the keys' highlight off as off every
        # row, and a key brings it back where it was
        screens = self.matrix(move(*beside), DOWN, ESC)
        self.assertEqual((highlighted(screens[1]), marked(screens[1], "lit")), ([], {}))
        self.assertOneHighlight(screens[2], "Opus 5.5")
        # its label takes no click, so the pointer there is as on blank space
        screens = self.matrix(move(*label), ESC)
        self.assertEqual((highlighted(screens[1]), marked(screens[1], "lit")), ([], {}))
        # on a mark the cell lights, as the keys light it: one highlight, not two
        last = self.matrix(move(*mark) + ESC)[-1]
        self.assertOneHighlight(last, "6 Astra")
        self.assertEqual(marked(last, "lit"), {mark[1]: "○"})
        self.assertEqual(marked(last, "reverse"), {})
        # a key takes it from there: the next cell is the keys', lit the same
        last = self.matrix(move(*mark) + RIGHT + ESC)[-1]
        self.assertOneHighlight(last, "6 Astra")
        self.assertEqual(marked(last, "lit"), {mark[1]: "□"})
        self.assertEqual(marked(last, "reverse"), {})
        # off every row the row and its cell lose it, a key-line item lighting alone and
        # nothing on no item at all, and an arrow moves it on from where it was
        keys = at(first, "esc back")
        screens = self.matrix(move(*mark), move(*keys), move(1, len(texts(first)) + 2), RIGHT,
                              ESC)
        self.assertEqual(len(screens), 5)
        self.assertEqual(marked(screens[2], "lit"), {keys[1]: "esc back"})
        self.assertEqual((highlighted(screens[2]), marked(screens[2], "reverse")), ([], {}))
        self.assertEqual(marked(screens[3], "lit"), {})
        self.assertEqual((highlighted(screens[3]), marked(screens[3], "reverse")), ([], {}))
        self.assertOneHighlight(screens[4], "6 Astra")
        self.assertEqual(marked(screens[4], "lit"), {mark[1]: "□"})

    def test_the_highlighted_model_opens_no_line_and_nothing_moves(self):
        self.stack.enter_context(patch.object(terminal, "height", return_value=40))  # one page
        self.seat = None
        # git's answer waited for, so each opening draws the same page
        self.stack.enter_context(patch.object(menu.Fetch, "is_alive", return_value=False))
        first = self.matrix()[0]
        # each model by its full name (config.model_name)
        names = [config.model_name(self.cfg, name) for name in menu.config_models(self.cfg)]
        rows = {text: at(first, text) for text in (*names, *menu.CONFIG_ROWS)}
        for name in names:
            mark = first_mark(first, name)
            line = texts(first)[mark[1] - 1]
            if line[mark[0] - 1] == "■":     # the last orchestrator takes no press: its builds mark
                mark = (next(n for n, char in enumerate(line[mark[0]:], mark[0] + 1)
                             if char in "■□"), mark[1])
            for keys in (move(*mark) + ESC, move(*mark) + RIGHT + ESC):
                last = self.matrix(keys)[-1]
                self.assertOneHighlight(last, name)
                self.assertFalse(any(" runs on " in text for text in texts(last)))
                self.assertEqual({text: at(last, text) for text in rows}, rows)
        # on a screen too short for them all, the pointer on the last model's first mark lights
        # it, the page as it was; a click on its name acts on nothing and leaves it so
        self.stack.enter_context(patch.object(terminal, "height", return_value=30))
        first = self.matrix()[0]
        label, mark = at(first, names[-1]), first_mark(first, names[-1])
        screens = self.matrix(move(*mark), ESC)
        self.assertEqual(at(screens[-1], names[-1]), label)
        self.assertOneHighlight(screens[-1], names[-1])
        self.assertEqual(marked(screens[-1], "lit"),
                         {label[1]: texts(first)[label[1] - 1][mark[0] - 1]})
        click = "\x1b[<0;{0};{1}M\x1b[<0;{0};{1}m".format(*label).encode()
        screens = self.matrix(move(*label), click + ESC)
        # drawn again as it was under the header's clock: a redraw ends a row lower, so its
        # blank rows off the end go
        self.assertEqual("\n".join(texts(screens[-1])[1:]).rstrip(),
                         "\n".join(texts(screens[1])[1:]).rstrip())
        self.assertEqual(at(screens[-1], names[-1]), label)
        self.assertEqual((highlighted(screens[-1]), marked(screens[-1], "lit")), ([], {}))
        # and a click on the header, off every row, leaves the keys' cell where it was, and
        # out while the pointer is there
        header = b"\x1b[<0;1;1M\x1b[<0;1;1m"
        screens = self.matrix(RIGHT, header, ESC)
        self.assertEqual(marked(screens[2], "lit"), marked(screens[1], "lit"))
        screens = self.matrix(move(1, 1), header, ESC)
        self.assertEqual((highlighted(screens[2]), marked(screens[2], "lit")), ([], {}))

    def test_on_a_short_screen_the_page_keeps_its_place_under_the_highlight(self):
        self.stack.enter_context(patch.object(terminal, "height", return_value=19))
        first = self.matrix()[0]
        names = menu.config_models(self.cfg)
        full = {name: config.model_name(self.cfg, name) for name in names}
        shown = [name for name in names if full[name] in "\n".join(texts(first))]
        self.assertLess(len(shown), len(names))
        rows = {full[name]: at(first, full[name]) for name in shown}
        for name in shown:
            last = self.matrix(move(*rows[full[name]]) + ESC)[-1]
            self.assertEqual({text: at(last, text) for text in rows}, rows)

    def test_on_a_short_screen_the_meters_stay_over_every_page(self):
        self.stack.enter_context(patch.object(terminal, "height", return_value=19))
        first = self.matrix()[0]
        names = [config.model_name(self.cfg, name) for name in menu.config_models(self.cfg)]
        page = heads_line(texts(first))
        last = self.matrix(DOWN * (len(names) - 1) + ESC)[-1]
        self.assertIn(names[-1], highlighted(last)[0])
        self.assertNotIn(names[0], "\n".join(texts(last)))
        self.assertGreater(page, 3)
        self.assertEqual(texts(last)[2:page], texts(first)[2:page])

    def test_leaving_a_meter_clears_its_detail_and_keeps_the_keyboards_position(self):
        first = self.matrix()[0]
        line = heads_line(texts(first)) - 1     # a meter's detail, over the page
        screens = self.matrix(move(*at(first, "Claude")), move(1, 1), b"\x1b[D", ESC)    # ←: none there
        details = [texts(grid)[line].strip() for grid in screens]
        self.assertIn("Claude", details[1])
        self.assertEqual(details[2], "")
        self.assertEqual(marked(screens[2], "lit"), {})
        self.assertEqual(details[3], details[1])

    def test_clicking_another_orchestrator_on_folded_c_keeps_it_above_the_restart_card(self):
        self.selected["orchestrator"] = "fable"
        framed, backing = menu.framed, []
        def switch(cfg, name, model, providers=None, ask=None):
            self.assertEqual(model, "opus")
            menu.restart_asked(cfg, name, model, ask)(False)
        def draw(clock, title, lines, at, card, keys, *rest):
            backing.append([terminal.plain(line, False) for line in lines[:at]])
            return framed(clock, title, lines, at, card, keys, *rest)
        with patch.object(terminal, "height", return_value=18), \
                patch.object(menu, "config_meters", return_value=([], {})), \
                patch.object(menu, "switch_waited", side_effect=switch), \
                patch.object(menu, "framed", side_effect=draw):
            screen = lambda: menu.config_matrix(self.cfg, None, "fix-api",
                                                self.selected, {})
            shown = texts(run(screen, ESC, cols=30, rows=18, depth=0)[1][0])
            target = shown.index("  Opus 5.5") + 1
            col, row = shown[target].index("○") + 1, target + 1
            click = f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()
            run(screen, click, ESC, ESC, cols=30, rows=18, depth=0)
        self.assertTrue(any(line.split() == ["orchestrates", "○"] for line in backing[0]), backing[0])

    def test_clicking_your_runs_replays_no_role_change_on_return(self):
        self.stack.enter_context(patch.object(terminal, "height", return_value=40))
        self.seat = None
        config.save(self.cfg, dict(self.selected))
        col, row = at(self.matrix()[0], "Your runs")
        click = f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()
        animations, begin = [], motion.Clock.begin
        def observed(clock, key, start, line, since, before):
            if key == ("mark", "astra", 2):
                animations.append(before)
            return begin(clock, key, start, line, since, before)
        with patch.object(menu.your_runs_page, "show",
                          side_effect=lambda cfg: config.save(
                              cfg, {**self.selected, "reviewers": ["fable"]})) as opened, \
                patch.object(motion.Clock, "begin", observed):
            self.matrix(click + ESC)
        opened.assert_called_once()
        self.assertEqual(animations, [])

    def test_moves_sent_while_the_rule_glides_are_one_draw(self):
        checkout = self.root / "code" / "ACME"
        entry = {"rows": FEATURES, "error": "", "asked": time.monotonic(), "going": True,
                 "set": 0, "flips": {}}
        with patch.object(menu, "switches", return_value=FEATURES), \
                patch.dict(menu._SWITCHES, {str(checkout): entry}), no_frame_passes():
            first = run(lambda: menu.show_features(checkout), ESC)[1][0]
            dark, beta = first_mark(first, "Dark mode"), first_mark(first, "Beta search")
            flood = b"".join(move(*(dark if n % 2 else beta)) for n in range(499))
            screens = run(lambda: menu.show_features(checkout), flood + move(*dark) + ESC)[1]
        self.assertEqual(len(screens), 2)               # the first draw, and one for them all
        self.assertEqual(len(highlighted(screens[-1])), 1)
        self.assertIn("Dark mode", highlighted(screens[-1])[0])

    def test_an_effort_shimmering_under_the_pointer_keeps_its_light(self):
        # Its motion on a clock standing still until the test moves it (motion.moment), so each
        # frame shows the moment set, however late the host's load makes it.
        clock = self.root / "clock"
        clock.write_text("0")
        screen = Screen(self, env={"AK_MOTION_CLOCK": str(clock)})
        lines = screen.frame()
        row = next(number for number, line in enumerate(lines, 1) if "Opus 5.5" in line)
        line = lines[row - 1]
        word = line.index("xhigh") + 1                  # the orchestrator's, beside its mark
        # the pointer on the word's last letter, another window saves one that ends before it
        screen.press(move(word + 4, row), lambda lines: lines.lit)
        screen.runs_at("max")
        screen.frame(lambda lines: lines[row - 1][word - 1:].startswith("max "))
        mark = len(screen.text())
        screen.press(move(word, row))

        def whole(text):
            """`text` through its last whole update: no draw read half written."""
            return text[:text.rfind("\x1b[?2026l")]

        def look(text):
            """The word as the screen shows it, each letter in its colour, whatever wrote it:
            the light's frame, or the screen's redraw (menu.STIR) writing its row."""
            return [(cell.char, cell.fore) for cell in played(whole(text))[row][word - 1:word + 2]]
        # each letter shone, the light's head on it (motion.passing), then the word settled
        places = len("max") + len(RAINBOW) - 1
        looks = [look(screen.text())]           # the head on the first, since the click
        for moment in (1.5 * motion.SWEEP / places, 2.5 * motion.SWEEP / places, motion.SWEEP):
            clock.with_name("clock.new").write_text(repr(moment))
            clock.with_name("clock.new").replace(clock)     # never read half written
            looks.append(screen.until(lambda text: (new := look(text)) not in looks and new,
                                      f"look {len(looks) + 1} on the word"))
        text = whole(screen.text())
        updates = list(re.finditer(r"\x1b\[(\d+);(\d+)H", text[mark:]))
        frames = 0
        for number, update in enumerate(updates):
            if tuple(map(int, update.groups())) != (row, word):
                continue
            frames += 1
            end = mark + updates[number + 1].start() if number + 1 < len(updates) else len(text)
            with self.subTest(frame=frames):
                grid = played(text[:end])
                self.assertEqual(marked(grid, "lit"), {row: "max"})
                self.assertEqual(marked(grid, "reverse"), {})
        self.assertEqual(marked(played(text), "lit"), {row: "max"})
        self.assertEqual(marked(played(text), "reverse"), {})
        screen.leave()

    def test_five_hundred_moves_in_one_read_draw_one_frame(self):
        first = self.matrix()[0]
        rows = len(texts(first))
        flood = b"".join(move(1 + n % 60, 1 + n % rows) for n in range(499))
        mark = first_mark(first, "Grok 4.7")
        with no_frame_passes():
            screens = self.matrix(flood + move(*mark) + ESC)
        self.assertEqual(len(screens), 2)               # the first draw, and the one for them
        self.assertOneHighlight(screens[-1], "Grok 4.7")    # where the pointer ended

    def test_the_switches_screen_lights_a_feature_and_its_mark(self):
        checkout = self.root / "code" / "ACME"
        entry = {"rows": FEATURES, "error": "", "asked": None, "going": False, "set": 0,
                 "flips": {}}
        with patch.object(menu, "switches", return_value=FEATURES), \
                patch.dict(menu._SWITCHES, {str(checkout): entry}):
            first = run(lambda: menu.show_features(checkout), ESC)[1][0]
            self.assertOneHighlight(first, "Dark mode")
            row = at(first, "Beta search")[1]
            everyone = (at(first, "everyone")[0] + 3, row)
            last = run(lambda: menu.show_features(checkout), move(*everyone) + ESC)[1][-1]
        self.assertOneHighlight(last, "Beta search")
        self.assertEqual(marked(last, "lit"), {row: "○"})
        self.assertEqual(marked(last, "reverse"), {})

    def test_a_setting_lights_alone_in_its_sentence_and_a_row_under_it_whole(self):
        self.stack.enter_context(no_frame_passes())
        first, cell, _, row = run(lambda: menu.settings_page.show(self.cfg), b"", move(16, 5),
                                  b"\x1b[<0;16;5M\x1b[<0;16;5m", move(5, 14), ESC, ESC)[1][:4]
        self.assertEqual([marked(grid, "lit") for grid in (first, cell, row)],
                         [{3: "300"}, {5: "3"}, {14: "› ○ 2 reviews"}])

    def test_the_new_session_screen_lights_a_model_and_its_mark(self):
        def picking(keys):
            return run(lambda: menu.config_matrix(self.cfg, None,
                                                  selected=dict(self.selected), providers={},
                                                  born=True), keys)

        answer, screens = picking(ESC)
        self.assertFalse(answer)
        self.assertOneHighlight(screens[0], "Fable 5.1")      # the first model, as on `c`
        row = at(screens[0], "6 Astra")[1]
        review = (texts(screens[0])[row - 1].index("■", at(screens[0], "review")[0] - 1) + 1, row)
        last = picking(move(*review) + ESC)[1][-1]
        self.assertEqual(len(highlighted(last)), 1)
        self.assertEqual(at(last, highlighted(last)[0])[1], row)
        self.assertEqual(marked(last, "lit"), {row: "■"})
        self.assertEqual(marked(last, "reverse"), {})

    def test_a_list_and_a_question_move_their_highlight_onto_the_pointer(self):
        def around(lines, _):
            terminal.frame("config · add a subscription", lines,
                           terminal.keys("esc back", enter="add"))
            return 3

        choices = ["Claude", "ChatGPT", "Grok"]
        answer, screens = run(lambda: terminal.choose(choices, around=around),
                              move(5, 5) + ESC)
        self.assertIsNone(answer)
        self.assertEqual(highlighted(screens[-1]), ["› Grok"])
        keys = at(screens[0], "esc back")
        last = run(lambda: terminal.choose(choices, around=around), move(*keys) + ESC)[1][-1]
        self.assertEqual((marked(last, "lit"), highlighted(last)), ({keys[1]: "esc back"}, []))
        # from Grok onto `esc back` only that is lit; `k` goes on from Grok, the key line's
        # light out with the rest of it
        screens = run(lambda: terminal.choose(choices, around=around), move(5, 5), move(*keys),
                      b"k", move(1, 2), ESC)[1]
        self.assertEqual([(marked(grid, "lit"), highlighted(grid)) for grid in screens[1:]],
                         [({5: "Grok"}, ["› Grok"]), ({keys[1]: "esc back"}, []),
                          ({4: "ChatGPT"}, ["› ChatGPT"]), ({}, [])])
        # on nothing the highlight is out, Enter only brings it back, and the next one picks
        answer, screens = run(lambda: terminal.choose(choices, around=around), move(5, 5),
                              move(1, 2), b"\r", ESC)
        self.assertIsNone(answer)
        self.assertEqual([highlighted(grid) for grid in screens[1:]],
                         [["› Grok"], [], ["› Grok"]])
        self.assertEqual(run(lambda: terminal.choose(choices, around=around), move(5, 5),
                             move(1, 2), b"\r", b"\r")[0], "Grok")
        # asked over a screen's own rows, the pointer on one of them is on nothing of the list's:
        # a seat, and a meter over it, a cell that is a row of its own

        def over(lines, _):
            terminal.frame("agentkit", ["  Claude  60% left", "  1  seat-a", *lines], "esc back",
                           places={0: (None, [(3, 18, ("usage", 1), ("usage", 1))]),
                                   1: ("seat-a", [])})
            return 5

        screens = run(lambda: terminal.choose(["Keep", "Stop"], around=over), move(5, 6),
                      move(5, 4), move(5, 6), move(5, 3), ESC)[1]
        self.assertEqual([highlighted(grid) for grid in screens[1:]],
                         [["› Stop"], [], ["› Stop"], []])
        # what the pointer lit is what a click there picks
        self.assertEqual(run(lambda: terminal.choose(choices, around=around),
                             move(5, 4) + b"\x1b[<0;5;4M\x1b[<0;5;4m")[0], "ChatGPT")

        def asked(card, keys):
            terminal.frame("stop", card, keys)
            return 3

        answer, screens = run(lambda: terminal.confirm("Stop acme?", "it stops", "Stop", asked),
                              ESC)
        self.assertFalse(answer)
        stop = at(screens[0], "Stop", 1)
        answer, screens = run(lambda: terminal.confirm("Stop acme?", "it stops", "Stop", asked),
                              move(*stop) + ESC)
        self.assertFalse(answer)                        # Esc keeps, wherever the pointer is
        self.assertEqual(len(highlighted(screens[-1])), 1)
        self.assertIn("Stop", highlighted(screens[-1])[0])

    def test_header_motion_after_keyboard_navigation_clears_the_highlight(self):
        def around(lines, _):
            terminal.frame("config · add a subscription", lines,
                           terminal.keys("esc back", enter="add"))
            return 3

        choose = lambda: terminal.choose(["Claude", "ChatGPT", "Grok"], around=around)
        screens = run(choose, move(5, 5), b"k", move(1, 2), ESC)[1]
        self.assertOneHighlight(screens[1], "Grok")
        self.assertOneHighlight(screens[2], "ChatGPT")
        self.assertEqual(highlighted(screens[-1]), [])
        # a click on the header first leaves the keys their highlight, for that move to take
        screens = run(choose, move(5, 5), b"k", b"\x1b[<0;1;1M\x1b[<0;1;1m", move(1, 2), ESC)[1]
        self.assertEqual(highlighted(screens[-1]), [])
        # and one the pointer holds goes out with it, the move after it within that blank space
        screens = run(choose, move(5, 5), b"\x1b[<0;1;1M\x1b[<0;1;1m", move(2, 1), ESC)[1]
        self.assertEqual(highlighted(screens[-1]), [])

    def test_a_screens_key_line_lights_the_item_under_the_pointer(self):
        def screen():
            while True:
                terminal.frame("acme", ["  nothing here"], "esc back")
                key = terminal.read_key()
                if key is not None and key.name in ("esc", "eof"):
                    return

        first = run(screen, ESC)[1][0]
        keys = at(first, "esc back")
        screens = run(screen, move(*keys), move(keys[0] + 3, keys[1]), ESC)[1]
        self.assertEqual(marked(screens[-1], "lit"), {keys[1]: "esc back"})
        self.assertEqual(len(screens), 2)           # a move within the item draws nothing
        screens = run(screen, move(*keys), move(1, 1), ESC)[1]
        self.assertEqual(len(screens), 3)
        self.assertEqual(marked(screens[-1], "lit"), {})    # and one off it puts it out
        last = run(screen, move(*keys), ESC, depth=8)[1][-1]
        self.assertEqual(marked(last, "reverse"), {keys[1]: "esc back"})    # eight colours

    def test_a_key_at_the_key_lines_end_is_lit_within_the_terminal(self):
        # each key ends its line on the terminal's last column, `esc back` after another and
        # `a apply to current sessions` alone: its light ends there, never past the edge, where it
        # would wrap onto the row under it
        for line, cols, key in (("r your runs   esc back", 24, "esc back"),
                                (f"{menu.APPLY_KEY}   esc back", 2 + len(menu.APPLY_KEY), menu.APPLY_KEY)):
            def screen():
                while True:
                    terminal.frame("acme", ["  nothing here"], line)
                    typed = terminal.read_key()
                    if typed is not None and typed.name in ("esc", "eof"):
                        return
            with self.subTest(key):
                first = run(screen, ESC, cols=cols)[1][0]
                keys = at(first, key)
                last = run(screen, move(*keys), ESC, cols=cols)[1][-1]
                self.assertEqual(marked(last, "lit"), {keys[1]: key})
                self.assertLessEqual(max(map(len, last.values())), cols, texts(last))
                self.assertEqual(at(last, "esc back"), at(first, "esc back"))

    def test_x_remove_clicked_with_the_highlight_out_brings_it_back_and_the_next_removes(self):
        seats = [{"name": name, "repo": None, "closed": 1} for name in ("alpha", "beta")]
        closed = self.stack.enter_context(patch.object(menu, "teardown", return_value=[
            sys.executable, "-c", ""]))          # the stop's process, doing nothing here
        self.stack.enter_context(patch.object(menu, "STIR", 60.0))      # however slow the host

        def screen():
            return menu.show_past({}, seats, keyboard=Mock())
        col, row = at(run(screen, ESC)[1][0], "x remove")
        click = f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()
        screens = run(screen, move(col, row), click, click, b"\x1b[D", b"\r", ESC)[1]
        hidden = next(number for number, grid in enumerate(screens) if not highlighted(grid))
        self.assertRegex(highlighted(screens[hidden + 1])[0], "alpha .*open again")    # the first
        self.assertEqual(closed.call_args_list, [call("alpha", False, forget=True)])  # and the second
        col, row = at(run(screen, ESC)[1][0], "remove")     # its own, `yes` then under the click
        screens = run(screen, move(1, 1), b"\x1b[<0;5;4M\x1b[<0;5;4m", move(col, row), f"\x1b[<0;"
                      f"{col};{row}M\x1b[<0;{col};{row}m".encode(), move(col + 1, row), ESC,
                      RIGHT, b"\x1b[<0;15;7M\x1b[<0;15;7m", ESC, ESC)[1]      # on `⏎ remove`
        self.assertEqual([", ".join(marked(grid, "lit").values()) for grid in screens[1:9]],
                         ["", "open again", "remove", "no", "yes", "open again", "remove", "no"])

    def test_a_click_on_enter_reopen_reopens_the_highlighted_past_session(self):
        seats = [{"name": "alpha", "repo": None, "closed": 1}]
        opened = self.stack.enter_context(patch.object(menu, "open_session"))

        def screen():
            return menu.show_past({}, seats, keyboard=Mock())
        col, row = at(run(screen, ESC)[1][0], "⏎ open again")
        run(screen, f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode(), ESC)
        self.assertEqual([args for args, _ in opened.call_args_list], [({}, seats[0], False)])

    def test_a_key_line_click_on_config_page_keeps_its_row_highlighted(self):
        value = ["one"]

        def flip():
            value[0] = "two" if value[0] == "one" else "one"

        def screen():
            menu.config_page("money", lambda: (
                [("Currency", value[0], ("mark", flip)),
                 ("Model", "alpha", (lambda: [("alpha", lambda: "", True, "alpha")], False))], ""))

        with patch.object(menu, "blink"):
            col, row = at(run(screen, ESC)[1][0], "␣ mark")
            screens = run(screen, f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode(), ESC)[1]
            self.assertEqual(value, ["two"])
            self.assertEqual(highlighted(screens[-1]), ["› Currency  two"])
            col, row = at(run(screen, b"j", ESC)[1][-1], "⏎ open")
            screens = run(screen, b"j", f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode(),
                          ESC, ESC)[1]
            self.assertEqual(highlighted(screens[-2]), ["›   alpha"])

    def test_a_question_typed_on_a_screen_lights_its_key_line(self):
        def typed():
            terminal.frame("new session", [], "esc back")
            return terminal.field("Name: ", "auto")

        first = run(typed, ESC)[1][0]
        keys = at(first, "esc back")
        answer, screens = run(typed, move(*keys), ESC)
        self.assertEqual(answer, terminal.ESC)
        self.assertEqual(marked(screens[-1], "lit"), {keys[1]: "esc back"})
        self.assertIn("Name: auto", texts(screens[-1]))         # the answer's line kept

    def test_a_move_is_answered_at_once_and_one_within_its_spot_never(self):
        read, write = os.pipe()
        self.addCleanup(os.close, write)
        clock = types.SimpleNamespace(now=1000.0, step=0.0)

        def monotonic():
            """The test's own clock, which a busy host never moves: each look finds `step` gone."""
            clock.now += clock.step
            return clock.now

        def wait(ready, _write, _error, timeout):
            """`select` on that clock: what is sent is there at once, and when nothing is the
            clock goes on by `timeout`."""
            found = select.select(ready, [], [], 0)[0]
            clock.now += 0 if found else timeout
            return found, [], []
        drawn = ["", "", " aaaaaaaa", " bbbbbbbb"]       # rows a and b, columns 2 to 9
        with open(read, "rb", buffering=0) as stdin, patch.object(sys, "stdin", stdin), \
                patch.multiple(terminal, _TAKEN=types.SimpleNamespace(again=(None, None)),
                               _KEYED=b"", _POINTER=None, _POINTED=terminal.Spot(), _MOVED=0.0,
                               _NEXT=None, select=types.SimpleNamespace(select=wait),
                               time=types.SimpleNamespace(monotonic=monotonic)):
            terminal.lit(drawn, {3: ("a", []), 4: ("b", [])})
            os.write(write, move(2, 3))
            began = clock.now
            self.assertEqual(terminal.read_key(1).name, "point")
            self.assertLess(clock.now - began, 0.1)
            terminal.lit(drawn, {3: ("a", []), 4: ("b", [])})     # drawn: a is highlighted
            was = terminal.pointer_moved()
            clock.now += 0.01
            os.write(write, move(9, 3))
            self.assertIsNone(terminal.read_key(0.2))
            self.assertEqual(terminal.pointer(), terminal.Key("point", "", 9, 3))   # for a draw
            self.assertGreater(terminal.pointer_moved(), was)     # even within one spot
            os.write(write, move(9, 4) + b"j")                  # a key read past a move is next
            self.assertEqual(terminal.read_key(1), terminal.Key("point", "", 9, 4))
            self.assertEqual(terminal.read_key(1), terminal.Key("char", "j"))
            self.assertIsNone(terminal._POINTER)                # and hands the highlight back
            # a move a frame has not come for is answered by a later read, once it has
            terminal.lit(drawn, {3: ("a", []), 4: ("b", [])})
            clock.now += 0.06                                   # a frame since the last move
            os.write(write, move(2, 3))
            self.assertEqual(terminal.read_key(0).name, "point")
            began = clock.now
            os.write(write, move(2, 4))
            self.assertIsNone(terminal.read_key(0))
            self.assertEqual(terminal.read_key(1), terminal.Key("point", "", 2, 4))
            self.assertGreaterEqual(clock.now - began, 0.04)
            # moves on and on within one spot keep to the read's time
            terminal.lit(drawn, {3: ("a", []), 4: ("b", [])})
            os.write(write, move(5, 4) * 300)     # faster than read, in a page every pipe holds
            began, clock.step = clock.now, 0.001
            self.assertIsNone(terminal.read_key(0.05))
            self.assertLess(clock.now - began, 0.1)


class MainMenu(unittest.TestCase):
    def test_the_main_list_and_its_key_line_follow_the_pointer_and_the_terminal_comes_back(self):
        menu = Menu(self, ["seat-a", "seat-b", "seat-c"], drafts={"seat-b": "Deploy?"})
        lines = menu.frame()
        self.assertIn("\x1b[?1003h\x1b[?1006h", menu.text())     # every move, in SGR form
        row = next(number for number, line in enumerate(lines, 1) if "seat-c" in line)
        menu.send(move(20, row))
        on(menu, "seat-c")
        keyline = (lines[-1].index("c config") + 1, len(lines))
        menu.send(move(*keyline))
        menu.until(lambda text: marked(played(text), "lit") == {keyline[1]: "c config"}
                   and not highlighted(played(text)), "c config lit, and no seat")
        # a key moves the one highlight on from the pointer's, and the key line's light goes
        menu.send(b"k")
        menu.frame(lambda lines: any(line.startswith("›  2   seat-b") for line in lines))

        def seat_b_alone(text):         # its row lit to its end, and nothing else
            grid = played(text)
            rows = highlighted(grid)
            return (list(marked(grid, "lit").values()) == rows and "seat-b" in "".join(rows)
                    and texts(grid)[keyline[1] - 3] == "       ¶ Deploy?")
        menu.until(seat_b_alone, "seat-b alone lit")
        top = next(number for number, line in enumerate(lines, 1) if "seat-a" in line)
        menu.send(move(20, top))
        on(menu, "seat-a")
        # five hundred moves at once are a draw for each frame it took to read them, not one each
        drawn = menu.text().count("<drawing")
        menu.send(b"".join(move(1 + n % 90, top) for n in range(499)) + move(70, top))
        on(menu, "seat-a")
        time.sleep(0.5)
        self.assertLessEqual(menu.text().count("<drawing") - drawn, 4)
        menu.leave()
        self.assertEqual(termios.tcgetattr(menu.slave), menu.before)
        self.assertIn("\x1b[?1006l\x1b[?1003l", menu.written().rsplit("\x1b[J", 1)[-1])

    def test_the_pointer_moves_the_highlight_while_a_digit_waits_for_a_second(self):
        menu = Menu(self, [f"seat-{n:02d}" for n in range(1, 13)])
        lines = menu.frame()
        row = next(number for number, line in enumerate(lines, 1) if "seat-05" in line)
        menu.send(b"1" + move(20, row))
        text = menu.saw("<opened seat-01>")
        before = played(text[:text.index("<opened seat-01>")])
        self.assertEqual(len(highlighted(before)), 1)
        self.assertIn("seat-05", highlighted(before)[0])        # drawn inside the half second
        menu.frame(lambda lines: "seat-01" in menu.highlighted(lines))
        menu.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
