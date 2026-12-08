"""A press that changes nothing blinks nothing (the owner, 28 Nov 2026).

In-process on tests/test_hover.py's `run` and `Screens`, with `menu.blink` recorded."""

import os
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hover import (
    DOWN, ESC, RIGHT, Screens, at, config, menu, no_frame_passes, run, terminal, texts,
)
from test_key_features_screen import ROWS


class APressThatChangesNothingBlinksNothing(Screens):
    def test_left_at_first_value_blinks_nothing(self):
        self.cfg["review_rounds"] = 0
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = run(lambda: menu.config_limits(self.cfg), b"", b"\x1b[D", ESC)[1]
            self.assertEqual(blinked.call_args_list, [])
            row = at(screens[0], "Review rounds")[1]
            run(lambda: menu.config_limits(self.cfg), b"", RIGHT, ESC)
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        self.assertEqual([cell[0] for cell in cells], [row])

    def test_space_on_a_locked_switch_blinks_nothing(self):
        checkout = self.root / "code" / "ACME"
        entry = {"rows": [dict(row) for row in ROWS], "error": "", "asked": None, "going": False,
                 "set": 0, "flips": {}}
        started, hold, workers, waiting = threading.Event(), threading.Event(), [], []
        ready = threading.Event()
        self.addCleanup(lambda: (hold.set(), [worker.join(5) for worker in workers]))
        real_fetch, real_matrix = menu.Fetch, menu.matrix_key

        class TrackedFetch(real_fetch):
            def __init__(self, work):
                workers.append(self)
                waiting.append(self)
                super().__init__(work)

        def tracked_matrix(*args, **kwargs):
            if waiting and not waiting[-1].is_alive() and kwargs.get("began") is None:
                ready.set()
            return real_matrix(*args, **kwargs)

        def press_and_wait(answer):
            waiting.clear()
            ready.clear()
            with patch.object(menu, "features_run", return_value=answer):
                screens = run(lambda: menu.show_features(checkout),
                              b" ", lambda: ready.wait(5), ESC)[1]
            self.assertEqual(len(waiting), 1)
            self.assertTrue(ready.is_set(), "Features closed before set answered")
            return screens

        with patch.object(menu, "switches", return_value=entry["rows"]), \
                patch.dict(menu._SWITCHES, {str(checkout): entry}), \
                patch.object(menu, "Fetch", TrackedFetch), \
                patch.object(menu, "matrix_key", tracked_matrix), \
                patch.object(menu, "blink") as blinked:
            with patch.object(menu, "features_run",
                              side_effect=lambda *_, **__: (
                                  started.set(), hold.wait(), (None, ""))[2]) as asked, \
                    no_frame_passes():
                screens = run(lambda: menu.show_features(checkout), DOWN + DOWN + b" " + ESC)[1]
                self.assertEqual(blinked.call_args_list, [])
                self.assertEqual(asked.call_count, 0)
                row = at(screens[0], "Dark mode")[1]
                # held and a second Space while waited on: nothing blinked, second Space let go
                run(lambda: menu.show_features(checkout),
                    b" ", lambda: started.wait(5), b" ", ESC)
                self.assertTrue(started.is_set(), "held set worker did not start")
                self.assertEqual(blinked.call_args_list, [])
                self.assertEqual(asked.call_count, 1)
            hold.set()
            for worker in workers:
                worker.join(5)
            screens = press_and_wait((None, "refused"))
            self.assertIn("refused", "\n".join(texts(screens[-1])))
            self.assertEqual(blinked.call_args_list, [])
            press_and_wait((dict(ROWS[0]), ""))
            self.assertGreater(entry["set"], 0)
            self.assertEqual(blinked.call_args_list, [])
            screens = press_and_wait(({**ROWS[0], "you": True}, ""))
            self.assertIn("●", texts(screens[-1])[row - 1])
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        self.assertEqual([cell[0] for cell in cells], [row])

    def test_model_grid_presses_that_change_nothing_blink_nothing(self):
        config.save(self.cfg)
        grid = lambda *keys: run(lambda: menu.config_matrix(
            self.cfg, None, "abc1234", None, dict(self.cfg["defaults"]), {}), *keys)[1]
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = grid(DOWN, b" ", ESC)
            self.assertEqual(blinked.call_args_list, [])
            opus = at(screens[0], "Opus 5.5")[1]
            # Opus's effort is xhigh (4th of 5): clicking that bar cell sets the level already set
            bar = texts(screens[0])[opus - 1].index("━") + 1
            click = f"\x1b[<0;{bar + 3};{opus}M\x1b[<0;{bar + 3};{opus}m".encode()
            grid(click, ESC)
            self.assertEqual(blinked.call_args_list, [])
            # a step on a model of one effort changes nothing and blinks nothing
            with patch.object(menu, "efforts_now", return_value=["xhigh"]):
                grid(DOWN + RIGHT, b" ", ESC)
            self.assertEqual(blinked.call_args_list, [])
            # a seat's orchestrator press that draws its Restart card blinks nothing
            with patch.object(menu.orch, "switch_orchestrator",
                              side_effect=lambda *_, asked=None, **__: "" if asked(True) else None
                              ) as switched:
                run(lambda: menu.config_matrix(self.cfg, None, "abc1234", "fix-api",
                                               dict(self.selected), {}), b" ", ESC, ESC)
            switched.assert_called_once()
            self.assertEqual(blinked.call_args_list, [])
            fable = at(screens[0], "Fable 5.1")[1]
            grid(RIGHT, b" ", ESC)
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        self.assertEqual([cell[0] for cell in cells], [fable])

    def test_space_on_the_orchestrator_in_use_on_your_runs_blinks_nothing(self):
        config.save(self.cfg)
        runs = lambda *keys: run(lambda: menu.your_runs_screen(
            self.cfg, None, dict(self.cfg["defaults"]), {}), b"", *keys)[1]
        row_of = lambda screens, text: next(
            at(screen, text)[1] for screen in screens if text in "\n".join(texts(screen)))
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = runs(b" ", ESC)
            self.assertEqual(blinked.call_args_list, [])
            # clicking the mark of the orchestrator drawn in use changes nothing and blinks nothing
            orch = row_of(screens, "● Opus 5.5")
            runs(DOWN, f"\x1b[<0;1;{orch}M\x1b[<0;1;{orch}m".encode(), ESC)
            self.assertEqual(blinked.call_args_list, [])
            builder = row_of(runs(DOWN, b" ", ESC), "■ Opus 5.5")
        # Opus's builder row, unmarked: all of it as drawn
        blinked.assert_called_once_with([(builder, 1, 1), (builder, 2, 100)])

    def test_space_on_a_company_refused_blinks_nothing(self):
        # on 40 cells its one model's name is as long as it is drawn: its cell reaches the edge
        name = "Acme Extended Reasoning Ultra+"
        listed = ({"Acme": {"acme-1": name}}, ["Acme"])
        company = lambda *keys: run(lambda: menu.company_list(self.cfg, "your runs"), b"", *keys,
                                    b" ", ESC, cols=40)[1]
        with patch.object(menu.matrix, "refresh"), \
                patch.object(menu, "companies_listed", return_value=listed), \
                patch.object(menu, "blink") as blinked, no_frame_passes():
            with patch.object(menu, "models_listed", return_value="config.toml changed"):
                company()
            self.assertEqual(blinked.call_args_list, [])
            with patch.object(menu, "models_listed", return_value=""):
                acme = at(company(RIGHT)[0], name)
        # the model's cell from the space before its mark to the edge, the space after it gone
        blinked.assert_called_once_with([(acme[1], acme[0] - 3, 40)])

    def test_picking_the_model_already_picked_blinks_nothing(self):
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            run(lambda: menu.config_done_check(self.cfg), b"", DOWN, b"\r", b"\r", ESC)
            self.assertEqual(blinked.call_args_list, [])
            screens = run(lambda: menu.config_done_check(self.cfg),
                          b"", DOWN, b"\r", DOWN, b"\r", ESC)[1]
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        row = next(number for screen in screens
                   for number, line in enumerate(texts(screen), 1) if line.startswith("›   ○ "))
        self.assertEqual([cell[0] for cell in cells], [row])

    def catalog(self, pick, marked=lambda: False, asked=lambda: None):
        """`Models`, a list of several of one choice, `Bolt`, whose pick is `pick`, Space on it:
        what `blink` was given.  `asked()` runs each time the list is asked."""
        def choices():
            asked()
            return [([("■" if marked() else "□", "dim"), ("Bolt", None)], pick, marked())]
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            run(lambda: menu.config_page("catalog", lambda: ([("Models", "", (choices, True))], "")),
                b"", b"\r", b" ", ESC, ESC)
        return blinked.call_args_list

    def test_a_pick_that_says_something_or_draws_a_screen_blinks_nothing(self):
        self.assertEqual(self.catalog(lambda: "the config needs one model"), [])
        saved = []

        def drawing():          # a screen of its own, which the list asked again puts back
            saved.extend((terminal.on_screen(), terminal._SPOTS))
            terminal.frame("catalog wait", ["  asking Acme"])
        self.assertEqual(self.catalog(drawing, asked=lambda: saved and terminal.show(*saved)), [])
        on = []
        self.assertEqual(len(self.catalog(lambda: on.append(1), lambda: bool(on))), 1)

    def test_money_fields_blink_only_when_their_save_changes_their_setting(self):
        config.save(self.cfg)
        path = config.HOME / config.CONFIG_NAME
        base = path.read_text()
        money = lambda *keys: run(lambda: menu.config_money(self.cfg), *keys)[1]
        with patch.object(menu.usage, "plan", side_effect=lambda provider, _: (
                "max 20x" if provider == "anthropic" else None)), \
                patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = money(ESC)
            vat = at(screens[0], "VAT")[1]
            plan = at(screens[0], "Anthropic")[1]
            # VAT: empty when unset, Esc, refused, failed save blink nothing
            money(DOWN + b"\r\r" + ESC)
            money(DOWN + b"\r19", ESC, ESC)
            money(DOWN + b"\rabc\r" + ESC)
            with patch.object(config, "save", side_effect=OSError("read-only")):
                money(DOWN + b"\r19\r" + ESC)
            self.assertEqual(blinked.call_args_list, [])
            # VAT: new value blinks its row once; same value (even as save tidies) blinks nothing
            money(DOWN + b"\r19\r" + ESC)
            blinked.assert_called_once_with([(vat, 1, 100)])
            blinked.reset_mock()
            self.cfg["turns_on_machines"] = True
            money(DOWN + b"\r19\r" + ESC)
            self.assertNotIn("turns_on_machines", self.cfg)
            self.assertEqual(blinked.call_args_list, [])
            # ExactFloat: 19.0 equals 19 (no blink), 19.0000000000000000000001 does not (blinks)
            self.cfg["money"]["vat"] = config.ExactFloat("19.0")
            money(DOWN + b"\r19\r" + ESC)
            self.assertEqual(blinked.call_args_list, [])
            self.cfg["money"]["vat"] = config.ExactFloat("19.0000000000000000000001")
            money(DOWN + b"\r19\r" + ESC)
            blinked.assert_called_once_with([(vat, 1, 100)])
            blinked.reset_mock()
            # VAT cleared blinks once
            money(DOWN + b"\r\r" + ESC)
            blinked.assert_called_once_with([(vat, 1, 100)])
            blinked.reset_mock()

            # Plan price: empty when unset, Esc, refused, failed save blink nothing
            money(DOWN + DOWN + b"\r\r" + ESC)
            money(DOWN + DOWN + b"\r175", ESC, ESC)
            money(DOWN + DOWN + b"\rabc\r" + ESC)
            with patch.object(config, "save", side_effect=OSError("read-only")):
                money(DOWN + DOWN + b"\r175\r" + ESC)
            self.assertEqual(blinked.call_args_list, [])
            # Plan price: new value blinks its row; same value (and 180.0 vs 180) blinks nothing
            money(DOWN + DOWN + b"\r175.50\r" + ESC)
            blinked.assert_called_once_with([(plan, 1, 100)])
            blinked.reset_mock()
            self.cfg["turns_on_machines"] = True
            money(DOWN + DOWN + b"\r175.5\r" + ESC)
            self.assertEqual(blinked.call_args_list, [])
            self.cfg["money"]["paid"]["USD"]["anthropic"]["max 20x"] = 180.0
            money(DOWN + DOWN + b"\r180\r" + ESC)
            self.assertEqual(blinked.call_args_list, [])
            # Deep dotted tables under [money] still load without recursing in _read_toml
            path.write_text(base + "\n[money." + ".".join(["deep"] * 650) + "]\nvalue = 1\n")
            self.assertIn("deep", config.load()["money"])
            # Loaded from config.toml, [money.paid] keeps ExactFloat precision: 19.0 == 19,
            # 19.0000000000000000000001 != 19; replacing a huge hex int does not convert it to str
            limit = sys.get_int_max_str_digits()
            self.addCleanup(sys.set_int_max_str_digits, limit)
            sys.set_int_max_str_digits(640)
            for literal, typed, want in (("19.0", b"19", 0),
                                         ("19.0000000000000000000001", b"19", 1),
                                         (hex(10 ** 640), b"19.50", 1)):
                path.write_text(f'{base}\n[money.paid.USD.anthropic]\n"max 20x" = {literal}\n')
                loaded = config.load()
                run(lambda: menu.config_money(loaded), DOWN + DOWN + b"\r" + typed + b"\r" + ESC)
                self.assertEqual(blinked.call_count, want)
                blinked.reset_mock()
            # A boolean in config is not the int 1: replacing it with 1 blinks
            self.cfg["money"]["paid"]["USD"]["anthropic"]["max 20x"] = True
            money(DOWN + DOWN + b"\r1\r" + ESC)
            blinked.assert_called_once_with([(plan, 1, 100)])
            blinked.reset_mock()
            # Plan price cleared blinks once
            money(DOWN + DOWN + b"\r\r" + ESC)
            blinked.assert_called_once_with([(plan, 1, 100)])

    def test_machine_runs_at_once_blinks_only_when_its_save_changes_max_runs(self):
        config.save(self.cfg)
        machine = lambda *keys: run(lambda: menu.config_machines(self.cfg), *keys)[1]
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            # Empty / 0 when unset, refused, Esc, and failed save blink nothing
            screens = machine(b"\r" + DOWN + DOWN + b"\r\r\r0\r\rabc\r\r4", ESC, ESC, ESC)
            runs = next(at(screen, "runs at once")[1] for screen in screens
                        if "runs at once" in "\n".join(texts(screen)))
            with patch.object(config, "save", side_effect=OSError("read-only")):
                machine(b"\r" + DOWN + DOWN + b"\r4\r" + ESC, ESC)
            self.assertEqual(blinked.call_args_list, [])
            # New value blinks once; same value (even as save tidies) blinks nothing
            machine(b"\r" + DOWN + DOWN + b"\r4\r" + ESC, ESC)
            blinked.assert_called_once_with([(runs, 1, 100)])
            blinked.reset_mock()
            self.cfg["turns_on_machines"] = True
            machine(b"\r" + DOWN + DOWN + b"\r4\r" + ESC, ESC)
            self.assertNotIn("turns_on_machines", self.cfg)
            self.assertEqual(blinked.call_args_list, [])
            # Clearing with 0 blinks once
            machine(b"\r" + DOWN + DOWN + b"\r0\r" + ESC, ESC)
            blinked.assert_called_once_with([(runs, 1, 100)])
        # A second writer or a machines.json tick after _saved never replaces what the blink shows,
        # while the redraw after the blink reads live again
        self.cfg.pop("max_runs", None)
        self.cfg["machines"] = {"acme": {"max_runs": 9}}
        config.save(self.cfg)
        real_saved, flashed = menu._saved, []

        def capture(cells):
            flashed.extend(terminal.plain(terminal.on_screen()[row - 1]) for row, _, _ in cells)

        def after_write(*args, **kwargs):
            result = real_saved(*args, **kwargs)
            other = config.load()
            other["max_runs"] = 9
            config.save(other)
            return result

        def after_tick(*args, **kwargs):
            result = real_saved(*args, **kwargs)
            said = dict(name=socket.gethostname(), memory_mb=16384, free_mb=8192, cores=8,
                        load=1, battery=0)
            menu.machines._write(lambda record: record.update({"acme": {"said": said}}))
            return result

        with patch.dict(os.environ), no_frame_passes():
            os.environ.pop("AK_MAX_RUNS", None)
            loaded = config.load()
            with patch.object(menu.machines, "itself", return_value=None), \
                    patch.object(menu, "_saved", side_effect=after_write), \
                    patch.object(menu, "blink", side_effect=capture):
                screens = run(lambda: menu.config_machines(loaded),
                              b"\r" + DOWN + DOWN + b"\r4\r" + ESC, ESC)[1]
            self.assertEqual([line.rstrip().split()[-1] for line in flashed], ["4"])
            # post-blink redraw picks up the live config.toml cap 9
            self.assertTrue(any("runs at once" in line and line.rstrip().endswith(" 9")
                                for screen in screens for line in texts(screen)))

            flashed.clear()
            config.save(self.cfg)
            loaded = config.load()
            with patch.object(menu, "_saved", side_effect=after_tick), \
                    patch.object(menu, "blink", side_effect=capture):
                run(lambda: menu.config_machines(loaded),
                    b"\r" + DOWN + DOWN + b"\r4\r" + ESC, ESC)
            self.assertEqual([line.rstrip().split()[-1] for line in flashed], ["4"])

            # With AK_MAX_RUNS set, the blink still shows the stored value saved (4, not 9)
            flashed.clear()
            config.save({**self.cfg, "max_runs": 2})
            loaded = config.load()
            with patch.dict(os.environ, {"AK_MAX_RUNS": "9"}), \
                    patch.object(menu.machines, "itself", return_value=None), \
                    patch.object(menu, "blink", side_effect=capture):
                run(lambda: menu.config_machines(loaded),
                    b"\r" + DOWN + DOWN + b"\r4\r" + ESC, ESC)
            self.assertEqual([line.rstrip().split()[-1] for line in flashed], ["4"])

            # A malformed config written after _saved does not suppress the blink on home or helper
            def after_break(*args, **kwargs):
                result = real_saved(*args, **kwargs)
                path = config.HOME / config.CONFIG_NAME
                path.write_text(path.read_text() + "\n[models.\n")
                return result

            for nav in (b"\r", DOWN + b"\r"):
                flashed.clear()
                config.save({**self.cfg, "max_runs": 2})
                loaded = config.load()
                with patch.object(menu.machines, "itself", return_value=None), \
                        patch.object(menu, "_saved", side_effect=after_break), \
                        patch.object(menu, "blink", side_effect=capture), \
                        self.assertRaises(config.Error):
                    run(lambda: menu.config_machines(loaded),
                        nav + DOWN + DOWN + b"\r4\r" + ESC, ESC)
                self.assertEqual([line.rstrip().split()[-1] for line in flashed], ["4"])

def load_tests(loader, tests, pattern):
    """Only this file's own cases: Screens' own run in tests/test_hover.py."""
    return unittest.TestSuite([
        APressThatChangesNothingBlinksNothing(name)
        for name in APressThatChangesNothingBlinksNothing.__dict__ if name.startswith("test_")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
