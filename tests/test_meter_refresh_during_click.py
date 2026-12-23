"""A click follows the meter pressed across a redraw, or does nothing if it is gone."""

import os
from pathlib import Path
import sys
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


class MeterRefreshDuringClick(unittest.TestCase):
    def setUp(self):
        read, self.write = os.pipe()
        self.addCleanup(os.close, self.write)
        stdin = self.enterContext(open(read, "rb", buffering=0))
        self.enterContext(patch.object(sys, "stdin", stdin))
        self.enterContext(patch.multiple(
            terminal, _KEYED=b"", _PRESSED=False, _HELD=None, _NEXT=None, _MOVED=0.0,
            _POINTER=None, _POINTED=terminal.Spot(), _SPOTS={}, _AWAY=False, _UNSEEN=False,
            _SHOWN=[], _PAINTED=[], time=SimpleNamespace(monotonic=lambda: 100.0)))
        self.draw(ACME, EXAMPLE, DEMO)

    def draw(self, *rows, width=110):
        self.spots = {6: ("fix-api", []), **menu.meter_spots(width, rows, 3)}
        terminal.lit([""] * 6, self.spots)

    def read(self, reports=b""):
        os.write(self.write, reports)
        return terminal.read_key(0)

    def test_a_meter_taking_the_same_number_needs_its_own_click(self):
        self.assertIsNone(self.read(PRESS))
        self.draw(ACME, DEMO)
        self.assertIsNone(self.read(RELEASE))
        self.assertIsNone(self.read(PRESS))
        click = self.read(RELEASE)
        self.assertEqual(click.name, "click")
        self.assertEqual(terminal.under(click, self.spots).what, ("usage", menu.subscription(DEMO)))

    def test_a_meter_moved_under_the_still_pointer_is_not_lit(self):
        self.assertEqual(self.read(MOVE).name, "point")
        self.draw(ACME, DEMO)
        self.assertIsNone(terminal.pointer_spot(self.spots).what)

    def test_a_click_read_while_a_digit_waits_follows_the_login_after_the_seat_closes(self):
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
            for after, expected in [([ACME, DEMO], []), ([ACME, DEMO, EXAMPLE], [EXAMPLE])]:
                with self.subTest(after=after):
                    opened = []
                    live.cfg = {"rows": [ACME, EXAMPLE, DEMO]}
                    os.write(self.write, b"1" + PRESS + RELEASE + test_menu_keys.ESC)
                    self.assertEqual(menu.loop(live.cfg, dry_run=True), 0)
                    self.assertEqual(opened, expected)

    def test_the_provider_matters_even_with_the_same_login_and_label(self):
        self.assertIsNone(self.read(PRESS))
        self.draw(ACME, meter("Example", "demo", "example"))
        self.assertIsNone(self.read(RELEASE))

    def test_a_login_can_change_under_the_same_label(self):
        self.assertIsNone(self.read(PRESS))
        self.draw(ACME, meter("Example", login="demo"))
        self.assertIsNone(self.read(RELEASE))

    def test_a_new_percentage_keeps_the_click(self):
        self.assertIsNone(self.read(PRESS))
        self.draw(ACME, meter("Example", login="example", used=55), DEMO)
        self.assertEqual(self.read(RELEASE), terminal.Key("click", "", COL, 3))

    def test_a_meter_appearing_under_the_press_gets_no_click(self):
        self.draw()
        self.assertIsNone(self.read(PRESS))
        self.draw(ACME, EXAMPLE)
        self.assertIsNone(self.read(RELEASE))

    def test_a_meter_disappearing_under_the_press_leaves_no_key(self):
        self.draw(ACME, EXAMPLE)
        self.assertIsNone(self.read(PRESS))
        self.assertEqual(self.read(MOVE), terminal.Key("point", "", COL + 1, 3))
        self.assertEqual(self.read(test_menu_keys.DOWN), terminal.Key("down"))
        self.draw()  # blank space under the still pointer, the seat on another line
        self.assertIsNone(self.read(AFTER_MOVE))
        self.assertFalse(terminal.away())
        self.assertEqual(self.read(test_menu_keys.ENTER), terminal.Key("enter"))

    def test_an_unpaired_release_on_an_ordinary_row_is_still_other(self):
        self.assertEqual(self.read(b"\x1b[<0;4;6m"), terminal.Key("other"))

    def test_a_press_from_another_screen_cannot_take_the_pointer_off_the_meter(self):
        self.assertIsNone(self.read(PRESS))
        terminal.clicks_its_own(lambda: None)()
        self.draw(ACME, EXAMPLE, DEMO)
        point = self.read(MOVE)
        self.assertEqual(point, terminal.Key("point", "", COL + 1, 3))
        self.assertIsNone(self.read(AFTER_MOVE))
        self.assertEqual(terminal.pointer(), point)

    def test_a_buffered_release_cannot_click_after_a_resize_moves_the_meter(self):
        self.assertIsNone(self.read(PRESS))
        self.assertEqual(self.read(MOVE + AFTER_MOVE), terminal.Key("point", "", COL + 1, 3))
        self.assertIsNotNone(terminal._NEXT)
        self.draw(ACME, EXAMPLE, DEMO, width=40)
        self.assertIsNone(self.read())

    def test_a_resize_bringing_the_meter_back_cannot_revive_a_missed_release(self):
        self.assertIsNone(self.read(PRESS))
        self.draw(ACME, EXAMPLE, DEMO, width=40)
        self.assertEqual(self.read(MOVE + AFTER_MOVE), terminal.Key("point", "", COL + 1, 3))
        self.draw(ACME, EXAMPLE, DEMO)
        self.assertIsNone(self.read())

    def test_a_buffered_release_can_still_click_the_usual_login_listed_as_default(self):
        self.draw(DEMO, ACME)
        self.assertIsNone(self.read(PRESS))
        self.assertEqual(self.read(MOVE + AFTER_MOVE), terminal.Key("point", "", COL + 1, 3))
        self.draw(DEMO, meter("Acme I", login="default"))
        self.assertEqual(self.read(), terminal.Key("click", "", COL + 1, 3))


class MainMenu(unittest.TestCase):
    def test_releasing_over_the_vanished_grid_leaves_enter_on_the_seat(self):
        child = test_menu_keys.CHILD.replace("menu.usage_lines = lambda cfg, width, **_kw: []",
                                             f"menu.usage_rows = lambda cfg, **_kw: {[ACME, EXAMPLE]!r}")
        with patch.object(test_menu_keys, "CHILD", child):
            screen = test_menu_keys.Menu(self, ["fix-api", "ship-docs"], cols=110)
        self.assertIn("Example", screen.frame()[2])
        screen.send(PRESS + MOVE)
        screen.frame(lambda lines: lines[3].strip().startswith("Example"))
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
