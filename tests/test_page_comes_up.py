"""A page comes up as it opens: under its header and rule it fades in out of the background
while the header keeps `agentkit` and writes the page's name out after it, in FADE seconds from
its first frame however long the draw before it took, and is then as drawn -- `c`, `p`, a
project's features, the models, the new-session picker and the pages `c` opens, Subscriptions
among them, as each opens.  A screen gone back to is drawn as it is, and a list one of `c`'s
pages opens comes up under its row as the line under the menu's highlighted row does.

The owner's pick of 18 Oct 2026 (motion 5, a page that slides in).  Offline: a temporary HOME,
no terminal, the motion clock's time injected and each frame it writes read back.
"""

from contextlib import redirect_stdout, suppress
import io
import os
from pathlib import Path
import re
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import menu, motion, terminal  # noqa: E402
from agentkit.terminal import Key  # noqa: E402

OPENED = 500.0


class Time:
    """`time` as motion.py sees it: what `now` says, every other name the real module's."""

    def __init__(self):
        self.now = OPENED

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


class Left(Exception):
    """The page left with no key, its opening as it got: a key ends it (motion.Clock.settle)."""


def rows(frame):
    """What a frame writes on each row it writes from its first column, {row: text}."""
    parts = re.split(r"\033\[(\d+);1H", frame)
    return {int(row): text for row, text in zip(parts[1::2], parts[2::2])}


class PageComesUp(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(terminal, "colour_depth", return_value=24))
        self.stack.enter_context(patch.object(terminal, "_POINTER", None))
        self.stack.enter_context(patch.object(terminal, "width", return_value=100))
        self.stack.enter_context(patch.object(terminal, "height", return_value=24))
        self.time = Time()
        self.stack.enter_context(patch.object(motion, "time", self.time))
        self.made = []
        made, Clock = self.made, motion.Clock

        class Kept(Clock):        # each clock a screen makes, kept to read once it has gone
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                made.append(self)
        self.stack.enter_context(patch.object(motion, "Clock", Kept))

    def assert_comes_up(self, clock, name):
        lines = clock.rising
        self.assertEqual(clock.opened, OPENED)
        header = terminal.header_line(name, terminal.plain(lines[0]).split()[-1])
        self.assertEqual(lines[0], header)
        for at, x in ((0, 0), (0.5, None), (1, 1)):
            self.time.now = OPENED + at * motion.FADE
            written = rows(clock.frame())
            # `agentkit` and the rule stay as drawn; the name writes itself out after it
            self.assertTrue(written[1].startswith(terminal.styled("agentkit", "bold")))
            self.assertEqual(terminal.cells(written[1]), terminal.cells(header))
            self.assertEqual(written[2], lines[1])
            if x is not None:
                self.assertEqual(written[1], motion.titled(header, x))
            amount = 1 - motion.eased((self.time.now - OPENED) / motion.FADE)
            for row, line in enumerate(lines[2:], 3):       # what stands over the page stays
                self.assertEqual(written[row], line if row < terminal.top()
                                 else terminal.fade(line, amount))
        self.assertEqual(written[1], header)
        self.assertIsNone(clock.rising)     # and up: drawn as it is from here

    def test_the_name_writes_itself_out_after_agentkit(self):
        header = terminal.header_line("past sessions", "19:01")
        self.assertEqual(terminal.plain(motion.titled(header, 0)).split(), ["agentkit", "19:01"])
        half = motion.titled(header, 0.5)
        self.assertTrue(terminal.plain(half, True).startswith("agentkit · past "), half)
        self.assertNotIn("sessions", half)
        self.assertEqual(terminal.cells(half), terminal.cells(header))
        self.assertEqual(motion.titled(header, 1), header)
        menus = terminal.header_line("", "19:01")
        self.assertEqual(motion.titled(menus, 0), menus)          # the menu's has no name

    def test_it_comes_up_from_the_background_however_long_its_draw_took(self):
        clock = motion.Clock(page=True)
        clock.rise(["agentkit", "", "fix-api"])
        self.time.now += motion.FADE                    # the draw ran the fade's length
        self.assertEqual(rows(clock.frame())[3], terminal.fade("fix-api", 1))

    def test_a_cell_on_a_background_comes_up_out_of_it_from_its_own_colour(self):
        # a glow's background with no blue, as `needs you`'s has: its 0 is a channel, no reset
        word = terminal.styled("x", "needs you")
        with patch.object(terminal, "THEME", terminal.BLACK):
            tones = [re.findall(r"\x1b\[(38;2;[\d;]+)mx", terminal.fade(line, 0.5))
                     for line in (word, terminal.backed(word, "403000", 1, 1))]
        # #d79200 half way to black, and to #403000
        self.assertEqual(tones, [["38;2;108;73;0"], ["38;2;140;97;0"]])

    def test_past_comes_up_under_its_header_as_it_opens(self):
        seat = {"name": "fix-api", "repo": None, "path": "/", "created": 9000, "closed": 9500}
        output = io.StringIO()
        with patch.object(terminal, "taken", return_value=True), suppress(Left), \
                patch.object(terminal, "read_key", side_effect=Left), redirect_stdout(output):
            menu.show_past({"fixture": True}, [seat], keyboard=None)
        clock, = self.made
        self.assertNotIn("\033[H" + terminal.styled("agentkit", "bold"), output.getvalue())  # never first drawn as it is
        self.assertIn("fix-api", terminal.plain("".join(clock.rising)))
        self.assert_comes_up(clock, "past sessions")

    def pages(self):
        """The pages `c` opens: each one's name and how it opens."""
        return (("settings", lambda: menu.settings_page.show(self.cfg)),
                ("notifications", menu.notifications_page.show),
                ("weekly audit", lambda: menu.config_audit(self.cfg)),
                ("machines", lambda: menu.config_machines(self.cfg)),
                ("subscriptions", lambda: menu.config_subscriptions(self.cfg, None)))

    def read(self, opens, keys, step=motion.FADE / 6):
        """What `opens()` writes read with `keys`, each `step` seconds after the one before,
        then left (`Left`); and the clock it made.  A key may be a call, read at once, giving
        the key."""
        keys = iter(keys)

        def read_key(*_args, **_kwargs):
            key = next(keys, Left)
            if key is Left:
                raise Left
            if callable(key):
                return key()
            self.time.now += step
            return key
        self.made.clear()
        self.time.now, output = OPENED, io.StringIO()
        with patch.object(terminal, "taken", return_value=True), suppress(Left), \
                patch.object(terminal, "read_key", side_effect=read_key), redirect_stdout(output):
            opens()
        clock, = self.made
        return output.getvalue(), clock

    def test_cs_pages_come_up_under_their_header_as_they_open(self):
        for name, opens in self.pages():
            with self.subTest(name):
                output, clock = self.read(opens, [], step=0)
                self.assertNotIn("\033[H" + terminal.styled("agentkit", "bold"), output)  # never first drawn as it is
                self.assert_comes_up(clock, f"config · {name}")

    def test_a_cs_page_comes_up_under_the_usage_over_it_which_stands(self):
        with patch.object(terminal.NOTHING, "drawn", lambda: (["  Claude  60% left", ""], {}, ())):
            _, clock = self.read(lambda: menu.config_machines(self.cfg), [], step=0)
            self.assertEqual(clock.rising[2:4], ["  Claude  60% left", ""])
            self.assert_comes_up(clock, "config · machines")

    def test_a_cs_page_gone_back_to_from_a_list_or_a_field_is_drawn_as_it_is(self):
        pages = dict(self.pages())
        adds = [Key("down")] * len(menu.usage_rows(self.cfg))

        def left():           # Esc on `+ add a subscription`, its own clock let go: one is judged
            _, added = self.made
            self.made.remove(added)
            return Key("esc")
        for name, keys in (("weekly audit", [Key("down"), Key("enter"), Key("esc")]),
                           ("notifications", [Key("enter"), Key("esc")]),
                           ("subscriptions", [*adds, Key("enter"), left])):
            with self.subTest(name):
                output, clock = self.read(pages[name], keys)
                back = terminal.ANSI.sub("", output.rsplit("\033[H", 1)[-1])
                self.assertTrue(back.startswith(f"agentkit · config · {name}"),
                                repr(back[:120]))
                self.assertIsNone(clock.rising)

    def test_a_list_a_cs_page_opens_comes_up_under_its_row(self):
        """Weekly audit's `Orchestrator`, on screen row 4, opened once the page is up: each
        choice under it fades in in FADE seconds from the draw, and nothing else moves."""
        frames = []

        def drawn():              # the key after Enter, read once the list is drawn
            clock, began, lines = self.made[0], self.time.now, terminal.on_screen()
            for at in (0.5, 1):
                self.time.now = began + at * motion.FADE
                amount = 1 - motion.eased((self.time.now - began) / motion.FADE)
                frames.append((amount, rows(clock.frame()), lines))
            return Key("esc")
        self.read(lambda: menu.config_audit(self.cfg), [Key("down"), Key("enter"), drawn], step=1)
        choices = list(range(5, 5 + len(menu.config.offered(self.cfg))))
        self.assertEqual(len(frames), 2)
        for amount, written, lines in frames:
            self.assertEqual(sorted(written), choices)
            for row in choices:
                self.assertEqual(written[row], terminal.fade(lines[row - 1], amount))

    def test_a_page_gone_back_to_is_drawn_as_it_is(self):
        """`x` on the past screen as it opens: the stop's own screen, and the page back as it is,
        as `c` is back from its models."""
        seats = [{"name": name, "repo": None, "path": "/", "created": 9000, "closed": 9500}
                 for name in ("fix-api", "fix-web")]
        keys = iter([terminal.Key("char", "x"), terminal.Key("left"), terminal.Key("enter"),
                     terminal.Key("esc")])

        def read_key(*_args, **_kwargs):
            self.time.now += motion.FADE / 6        # each key well inside the opening
            return next(keys)
        # waited out: a stop slower than one frame, on a busy machine, reads keys of its own
        output, join = io.StringIO(), menu.Fetch.join
        with patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "read_key", side_effect=read_key), \
                patch.object(menu, "teardown", return_value=[sys.executable, "-c", ""]), \
                patch.object(menu.Fetch, "join", lambda stop, _timeout=None: join(stop)), \
                redirect_stdout(output):
            menu.show_past({"fixture": True}, seats, keyboard=Mock())
        back = terminal.ANSI.sub("", output.getvalue().rsplit("\033[H", 1)[-1])
        self.assertTrue(back.startswith("agentkit · past sessions"), repr(back[:120]))
        clock, = self.made
        self.assertIsNone(clock.rising)


if __name__ == "__main__":
    unittest.main()
