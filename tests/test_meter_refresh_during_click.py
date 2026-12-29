"""Nothing is drawn while the button is down, so a click acts on the meter it went down on; one held
too long, let go elsewhere or ended by a key acts on nothing, whatever is there by then."""

import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, terminal
import test_menu_keys


def meter(label, provider="acme", login=None, used=20):
    return provider, label, {"meters": [{"name": "weekly", "used": used}]}, login


ACME = meter("Acme")
EXAMPLE = meter("Example", login="example")
DEMO = meter("Demo", login="demo")
COL = menu.usage_cell(110, 1)[0]
PRESS = f"\x1b[<0;{COL};3M".encode()
MOVE = f"\x1b[<32;{COL + 1};3M".encode()
RELEASE = f"\x1b[<0;{COL};3m".encode()
AFTER_MOVE = f"\x1b[<0;{COL + 1};3m".encode()
CLICK = terminal.Key("click", "", COL, 3)


class MeterRefreshDuringClick(unittest.TestCase):
    def setUp(self):
        read, self.write = os.pipe()
        self.addCleanup(os.close, self.write)
        stdin = self.enterContext(open(read, "rb", buffering=0))
        self.enterContext(patch.object(sys, "stdin", stdin))
        self.enterContext(patch.multiple(
            terminal, CLICK=0, _KEYED=b"", _HELD=None, _NEXT=None, _MOVED=0.0,
            _POINTER=None, _POINTED=terminal.Spot(), _SPOTS={}, _SPOT_WIDTH=0, _AWAY=False,
            _RESTS=None,
            _UNSEEN=False, _SHOWN=[], _PAINTED=[], time=SimpleNamespace(monotonic=lambda: 100.0)))
        self.draw(ACME, EXAMPLE, DEMO)

    def draw(self, *rows, width=110, lit=True):
        options = ([(30, 36, "pause"), (37, 42, "stop"), (1, width, None)] if lit
                   else [(30, 38, ("state", "working"))])
        self.spots = {6: ("fix-api", options), **menu.meter_spots(width, rows, 3)}
        terminal.lit([""] * 6, self.spots)

    def read(self, reports=b""):
        os.write(self.write, reports)
        return terminal.read_key(0)

    def test_held_too_long_it_clicks_nothing_whatever_is_there_by_then(self):
        for after in ([ACME, DEMO], [ACME, meter("Example", "demo", "example")], [],
                      [ACME, meter("Example", login="demo")], [ACME, EXAMPLE, DEMO]):
            with self.subTest(after=after):
                self.draw(ACME, EXAMPLE, DEMO)
                self.assertIsNone(self.read(PRESS))      # CLICK is over: the screen goes on
                self.draw(*after)
                self.assertIsNone(self.read(RELEASE))
        self.draw(ACME, DEMO)
        self.assertEqual(self.read(PRESS + PRESS + RELEASE), CLICK)      # one never reported up
        self.assertEqual(terminal.under(CLICK, self.spots).what, ("usage", menu.subscription(DEMO)))

    def test_no_draw_comes_before_the_button_is_up(self):
        terminal.CLICK = 60
        news, tell = os.pipe()
        self.addCleanup(os.close, news)
        self.addCleanup(os.close, tell)
        os.write(tell, b"1")
        os.write(self.write, PRESS)
        up = threading.Timer(0.3, os.write, (self.write, RELEASE))
        up.start()
        self.addCleanup(up.join)
        self.assertEqual(terminal.read_key(0, news), CLICK)     # its own time over, news to draw

    def test_a_click_sent_with_a_move_comes_after_its_draw_on_what_is_still_there(self):
        for lit, to, col, row, after, name in (
                (False, 4, 4, 6, [], "click"), (False, 32, 32, 6, [], "point"),
                (True, 4, 32, 6, [], "click"), (True, COL, COL, 3, [ACME, DEMO], "point"),
                (True, COL, COL, 3, [ACME, EXAMPLE, DEMO], "click")):
            with self.subTest(lit=lit, to=to, col=col, after=after):
                terminal._RESTS = None      # the pointer comes to what is there already
                self.draw(ACME, EXAMPLE, DEMO, lit=lit)
                move, click = f"\x1b[<35;{to};{row}M", f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m"
                self.assertEqual(self.read((move + click).encode()), terminal.Key("point", "", to, row))
                self.draw(*after)      # the row lit, its options where its state was
                terminal._MOVED = 0.0      # a frame later
                self.assertEqual(self.read(), terminal.Key(name, "", col, row))

    def test_a_click_sent_with_the_move_onto_what_is_drawn_there_comes_at_once(self):
        self.assertEqual(self.read(b"\x1b[<35;33;6M\x1b[<0;32;6M\x1b[<0;32;6m"),
                         terminal.Key("click", "", 32, 6))
        self.assertIsNone(self.read())

    def test_a_resize_before_release_leaves_the_row_as_wide_as_drawn(self):
        with patch.object(terminal, "width", return_value=100):
            self.draw(lit=False)
        with patch.object(terminal, "width", return_value=50):
            self.assertEqual(self.read(b"\x1b[<0;90;6M\x1b[<0;12;6m"),
                             terminal.Key("click", "", 12, 6))

    def test_let_go_elsewhere_it_is_the_pointer_s_move_there_or_no_key(self):
        self.assertIsNone(self.read(b"\x1b[<0;32;6M\x1b[<0;38;6m"))      # down on `pause`, up on `stop`
        other = menu.usage_cell(110, 2)[0]
        up = f"\x1b[<0;{other};3m".encode()
        self.assertIsNone(self.read(PRESS + up))
        self.assertEqual(self.read(PRESS + f"\x1b[<32;{other};3M".encode() + up),
                         terminal.Key("point", "", other, 3))

    def test_a_meter_moved_under_the_still_pointer_is_not_lit(self):
        self.assertEqual(self.read(MOVE).name, "point")
        self.draw(ACME, DEMO)
        self.assertIsNone(terminal.pointer_spot(self.spots).what)

    def test_a_click_that_ends_a_digit_s_wait_opens_no_meter_once_the_seat_closes(self):
        seats = [{"name": f"fix-api-{i}"} for i in range(1, 11)]
        live = Mock()
        live.heard.return_value = []

        def watch(last):
            last[0] = seats
        live.watch = watch

        def draw(cfg, found, keys, page, cursor, drawn, **_kw):
            self.draw(*cfg["rows"])
            drawn.update(spots=self.spots, cursor=cursor, pointing=False, order=[])
            return 0, 1

        def open_seat(cfg, seat, *args, **_kw):
            self.assertEqual(seat, seats[0])
            live.cfg = {"rows": after}

        def open_subscription(cfg, keyboard, whose):
            opened.append(next(row for row in cfg["rows"] if menu.subscription(row) == whose))

        with patch.multiple(menu, Live=lambda cfg: live, draw=draw, open_session=open_seat,
                            config_subscriptions=open_subscription,
                            usage_rows=lambda cfg, **_kw: cfg["rows"],
                            moving=lambda *a, **k: self.read()), \
                patch.multiple(terminal, Keyboard=Mock, sense=lambda: None, follow=lambda **k: False), \
                patch.object(menu.orch, "job_notices", return_value=[]):
            for after in [ACME, DEMO], [ACME, DEMO, EXAMPLE]:
                with self.subTest(after=after):
                    opened = []
                    live.cfg = {"rows": [ACME, EXAMPLE, DEMO]}
                    os.write(self.write, b"1" + PRESS + RELEASE + test_menu_keys.ESC)
                    self.assertEqual(menu.loop(live.cfg, dry_run=True), 0)
                    self.assertEqual((live.cfg["rows"], opened), (after, []))

    def test_a_key_pressed_with_the_button_down_ends_the_click_and_acts_on_what_is_drawn(self):
        self.draw(ACME, EXAMPLE)
        before = b"\x1b[<35;4;6M"     # a move still waiting to be drawn when the key is read
        for key, name in ((test_menu_keys.ENTER, "enter"), (b"\x1b[<64;4;6M", "wheel-up"),
                          (b"\x1b[<2;4;6M", "other"), (b"\x1b[<128;4;6M", "other")):
            self.assertEqual(self.read(before + PRESS + MOVE + key), terminal.Key(name))
            self.assertIsNone(self.read(AFTER_MOVE))
        self.assertEqual(self.read(PRESS + MOVE + test_menu_keys.DOWN), terminal.Key("down"))
        self.assertIsNone(self.read())
        self.draw()  # blank space under the still pointer, the seat on another line
        self.assertIsNone(self.read(AFTER_MOVE))
        self.assertFalse(terminal.away())
        self.assertEqual(self.read(test_menu_keys.ENTER), terminal.Key("enter"))

    def test_a_release_this_screen_saw_no_press_of_is_no_key(self):
        self.assertIsNone(self.read(b"\x1b[<0;4;6m"))

    def test_a_press_from_another_screen_cannot_take_the_pointer_off_the_meter(self):
        self.assertIsNone(self.read(PRESS))
        terminal.clicks_its_own(lambda: None)()
        self.draw(ACME, EXAMPLE, DEMO)
        point = self.read(MOVE)
        self.assertEqual(point, terminal.Key("point", "", COL + 1, 3))
        self.assertIsNone(self.read(AFTER_MOVE))
        self.assertEqual(terminal.pointer(), point)


class MainMenu(unittest.TestCase):
    def test_releasing_over_the_vanished_grid_leaves_enter_on_the_seat(self):
        child = test_menu_keys.CHILD.replace("menu.usage_lines = lambda cfg, width, **_kw: []",
                                             f"menu.usage_rows = lambda cfg, **_kw: {[ACME, EXAMPLE]!r}")
        with patch.object(test_menu_keys, "CHILD", child):
            screen = test_menu_keys.Menu(self, ["fix-api", "ship-docs"], cols=110)
        self.assertIn("Example", screen.frame()[2])
        screen.send(PRESS + MOVE)
        screen.frame(lambda lines: lines[4].strip().startswith("Example"))
        mark = len(screen.text())
        screen.send(test_menu_keys.DOWN)
        selected = screen.frame(lambda lines: any(line.startswith("›") for line in lines),
                                after=mark)
        self.assertIn("fix-api", screen.highlighted(selected))
        screen.resize(12, 110)
        folded = screen.frame(lambda lines: " · Example " in "\n".join(lines))
        self.assertIn("fix-api", screen.highlighted(folded))
        screen.send(AFTER_MOVE + test_menu_keys.ENTER)
        screen.saw("<opened fix-api>")
        screen.leave()
        self.assertEqual(screen.text().count("<opened "), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
