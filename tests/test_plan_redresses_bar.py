"""Writing a seat's plan dresses its bar at once: the bar's progress counts the plan, and waiting
for the next look or tick shows a count the seat has already moved past.

The bar is dressed under the seat's lock, which a rename takes too, so a rename landing
meanwhile cannot retire the seat between finding it and writing its bar; a seat with no bar of
ak's to dress is left alone, and a bar that cannot be dressed never fails the plan's write.
"""

import sys
import threading
from pathlib import Path
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
import agentkit
from agentkit import config, notify, orch, plan, watch

LINES = ["- [ ] the parser works", "- [x] the lexer works"]


class PlanRedressesBar(Sandbox):
    def written(self, seats, inside_held=False, failing=False, name="fix-api"):
        """The plan written for `name` among `seats`: the seats whose bar was dressed, each
        with the plan it saw and whether a rename could have taken the seat's lock then."""
        dressed = []

        def rename(name, free):
            with notify.session_lock(name, wait=False) as got:
                free.append(got)

        def announce(seat, **_kw):
            free = []      # a rename takes the seat's lock: it must find it held
            other = threading.Thread(target=rename, args=(seat["name"], free))
            other.start()
            other.join(15)
            dressed.append((seat["name"], plan.lines(seat["name"]), free))
            if failing:
                raise RuntimeError("tmux is gone")

        with patch.object(orch, "sessions", return_value=seats), \
                patch.object(watch, "announce_state", side_effect=announce):
            if inside_held:
                with plan.held(name) as current:
                    plan.write(current, LINES)
            else:
                plan.write(name, LINES)
        self.assertEqual(plan.lines(name), LINES)
        return dressed

    def test_a_live_seat_is_dressed_under_its_lock_with_the_plan_written(self):
        for inside_held in (False, True):
            with self.subTest(inside_held=inside_held):
                self.assertEqual(self.written([{"name": "fix-api"}], inside_held),
                                 [("fix-api", LINES, [None])])

    def test_a_seat_with_no_bar_of_aks_is_left_alone(self):
        for seat in ({"name": "fix-api", "legacy": True},
                     *({"name": "fix-api", closed: True} for closed in orch.CLOSED),
                     {"name": "other"}):
            with self.subTest(seat=seat):
                self.assertEqual(self.written([seat]), [])
        # a seat whose record keeps a spaced name reaches the slugged seat only by `find`'s
        # fallback, whose lock it does not hold
        config.session_path("fix api").write_text("{}\n")
        self.assertEqual(self.written([{"name": "fix-api"}], name="fix api"), [])

    def test_a_bar_that_cannot_be_dressed_never_fails_the_write(self):
        self.assertEqual(len(self.written([{"name": "fix-api"}], failing=True)), 1)
        with patch.object(orch, "sessions", side_effect=config.Error("no tmux")):
            plan.write("fix-api", LINES[:1])
        self.assertEqual(plan.lines("fix-api"), LINES[:1])
        # nor does a publisher that cannot load
        with patch.dict(sys.modules, {"agentkit.watch": None}), patch.dict(vars(agentkit)):
            del vars(agentkit)["watch"]
            plan.write("fix-api", LINES)
        self.assertEqual(plan.lines("fix-api"), LINES)


if __name__ == "__main__":
    unittest.main()
