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
    def test_the_row_in_force_chosen_blinks_nothing_another_its_row(self):
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = run(lambda: menu.settings_page.show(self.cfg), b"", b" ", b" ", ESC, ESC)[1]
            self.assertEqual(blinked.call_args_list, [])
            row = at(screens[0], "tasks of 201 to 250")[1]
            run(lambda: menu.settings_page.show(self.cfg), b"", b" ", b"\x1b[A", b" ", ESC, ESC)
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
            self.cfg, None, None, dict(self.cfg["defaults"]), {}), *keys)[1]
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = grid(DOWN, b" ", ESC)
            self.assertEqual(blinked.call_args_list, [])
            # Space on a model of one effort changes nothing and blinks nothing
            with patch.object(menu, "effort_levels", return_value=["xhigh"]):
                grid(DOWN + RIGHT, b" ", ESC)
            self.assertEqual(blinked.call_args_list, [])
            # a seat's orchestrator press that draws its Restart card blinks nothing
            with patch.object(menu.orch, "switch_orchestrator",
                              side_effect=lambda *_, asked=None, **__: "" if asked(True) else None
                              ) as switched:
                run(lambda: menu.config_matrix(self.cfg, None, "fix-api",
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
        runs = lambda *keys: run(lambda: menu.your_runs_page.show(self.cfg), b"", *keys)[1]
        row_of = lambda screens, text: next(
            at(screen, text)[1] for screen in screens if text in "\n".join(texts(screen)))
        with patch.object(menu, "blink") as blinked, no_frame_passes(), \
                patch.multiple(menu.your_runs_page.own, FEW=0, figures=lambda *_: ["0"]):
            # each has a row, though none did a task
            screens = runs(b" ", ESC)
            self.assertEqual(blinked.call_args_list, [])
            # clicking the mark of the orchestrator drawn in use changes nothing and blinks nothing
            orch = row_of(screens, "● Opus 5.5")
            runs(DOWN, f"\x1b[<0;1;{orch}M\x1b[<0;1;{orch}m".encode(), ESC)
            self.assertEqual(blinked.call_args_list, [])
            builder = row_of(runs(DOWN, b" ", ESC), "■ Opus 5.5")
        # Opus's builder row, unmarked: all of it as drawn
        blinked.assert_called_once_with([(builder, 1, 100)])

    def test_picking_the_model_already_picked_blinks_nothing(self):
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            run(lambda: menu.config_audit(self.cfg), b"", DOWN, b"\r", b"\r", ESC)
            self.assertEqual(blinked.call_args_list, [])
            screens = run(lambda: menu.config_audit(self.cfg),
                          b"", DOWN, b"\r", DOWN, b"\r", ESC)[1]
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        row = next(number for screen in screens
                   for number, line in enumerate(texts(screen), 1) if line.startswith("›   ○ "))
        self.assertEqual([cell[0] for cell in cells], [row])

    def catalog(self, pick, marked=lambda: False, asked=lambda: None):
        """A list of several of one choice, `Bolt`, whose pick is `pick`, Space on it:
        what `blink` was given.  `asked()` runs each time the list is asked."""
        def choices():
            asked()
            return [([("■" if marked() else "□", "dim"), ("Bolt", None)], pick, marked(), "bolt")]
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            run(lambda: menu.config_page("catalog", lambda: ([("Acme", "", (choices, True))], "")),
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



def load_tests(loader, tests, pattern):
    """Only this file's own cases: Screens' own run in tests/test_hover.py."""
    return unittest.TestSuite([
        APressThatChangesNothingBlinksNothing(name)
        for name in APressThatChangesNothingBlinksNothing.__dict__ if name.startswith("test_")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
