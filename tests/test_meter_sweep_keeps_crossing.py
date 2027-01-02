"""A fresh reading on the same login does not interrupt an active meter sweep.

Once a spent reset's light has begun crossing a login's bar over `Subscriptions` (`menu.meter_lit`),
the second of three on its line and alone, a new reading arriving on that login glides the meter
while the sweep finishes crossing the gliding bar, then lets the glide finish without replaying a
second sweep.  A reading that lands before the light has begun still lets the glide finish first.
"""

from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import menu, motion, over, terminal


def sweep_on_bar(text):
    cells = terminal.cell_texts(text.removesuffix("\033[K"))
    lit = [any(terminal.ink(terminal.colour(name), "38") + "m" + glyph in "".join(
        cells[first - 1:last]) for name in motion.RAINBOW for glyph in "━╸─=-")
        for first, last in (menu.usage_cell(120, n) for n in range(3))]
    assert not lit[0] and not lit[2], text
    return lit[1]


def plain_pct(text):
    return int(terminal.ANSI.sub("", text).split("%")[1].split()[-1])


class MeterSweepKeepsCrossing(unittest.TestCase):
    def run_subscriptions(self, stages, initial_left=20, spend_left=100, prov=None, width=120):
        back = 1003.0
        state = {"now": back - 1, "left": initial_left, "stage": 0}
        clock = motion.Clock(page=True)
        clock.opened = float("-inf")
        rows = [(name, name, prov or {}, None) for name in ("first", "acme", "last")]

        def acts(cfg, keyboard, sub, ends, on_spent, **_kw):
            def spend():
                state["left"], state["now"] = spend_left, back
                on_spent()
            return {("login", None): spend}         # an act that asks nothing first

        def matrix(title, body, places, rows, here, top, note, keys, *, moves, **kwargs):
            above, _, led = terminal.OVER.drawn()
            terminal.lit([title, "", "", *above, *body], {})
            clock.drawn([*led, *moves], lambda line: 4 + len(above) + line)
            state["stage"], terminal.OVER.read = state["stage"] + 1, None    # a key was read
            return stages(state, clock, back, here, top)

        with ExitStack() as stack:
            for module, values in (
                (menu, dict(
                    usage_rows=lambda _, **_kw: rows, grid_rows=lambda *_: rows,
                    usage_cells=lambda *args: [
                        (*row[:2], left, "—" if left is None else f"{left}% left")
                        for row, left in zip(rows, (50, state["left"], 50))],
                    login_notes=lambda *args: [(None, None, None)] * 3,
                    subscription_acts=acts,
                    matrix_key=matrix,
                    harness_plugin=lambda _: SimpleNamespace(plan_name=lambda _: None),
                )),
                (motion, dict(Clock=lambda **kwargs: clock, movable=lambda: True,
                              moment=lambda: state["now"])),
                (terminal, dict(colour_depth=lambda: 256, away=lambda **_kw: False,
                                width=lambda: width, height=lambda: 30,
                                OVER=over.Over(lambda: {"providers": {}}))),
            ):
                for name, value in values.items():
                    stack.enter_context(patch.object(module, name, value))
            stack.enter_context(patch.object(menu.logins, "harness", return_value="claude"))
            menu._subscriptions({"providers": {}}, None, ("acme", "default"))
        return clock

    def test_fresh_reading_mid_sweep_keeps_sweep_and_finishes_glide_without_replay(self):
        spent = ("spent", ("acme", "default"))

        def stages(state, clock, back, here, top):
            if state["stage"] == 1:
                clock.settle()
                return "enter", here, 0, top
            if state["stage"] == 2:
                first, deadline = clock.cells[(4, 1)]
                # during the initial glide: no sweep yet, percentage gliding
                mid_glide = first(back + motion.GLIDE / 2)
                self.assertFalse(sweep_on_bar(mid_glide))
                self.assertTrue(20 < plain_pct(mid_glide) < 100)
                # halfway through the sweep: fresh reading lands on the same login
                state["now"] = deadline - motion.SWEEP / 2
                self.assertTrue(sweep_on_bar(first(state["now"])))
                state["left"] = 80
                return None, here, None, top
            if state["stage"] == 3:
                anim, until = clock.cells[(4, 1)]
                now = state["now"]
                sweep_end = back + motion.GLIDE + motion.SWEEP
                self.assertAlmostEqual(until, now + motion.GLIDE)
                # sweep stays on the bar immediately and while gliding
                self.assertTrue(sweep_on_bar(anim(now)))
                self.assertEqual(plain_pct(anim(now)), 100)
                overlap = anim(now + (sweep_end - now) / 2)
                self.assertTrue(sweep_on_bar(overlap))
                self.assertTrue(80 < plain_pct(overlap) < 100)
                # once sweep ends, the glide finishes cleanly without sweep colours
                after_sweep = anim(sweep_end + 0.05)
                self.assertFalse(sweep_on_bar(after_sweep))
                self.assertTrue(80 < plain_pct(after_sweep) < 100)
                # redraw after sweep ended: must not start a second sweep
                state["now"] = sweep_end + 0.05
                return None, here, None, top
            anim, until = clock.cells[(4, 1)]
            self.assertFalse(sweep_on_bar(anim(state["now"])))
            self.assertFalse(sweep_on_bar(anim(until)))
            self.assertEqual(plain_pct(anim(until)), 80)
            return "back", here, None, top

        clock = self.run_subscriptions(stages)
        self.assertNotIn(spent, clock.touched)

    def test_fresh_reading_during_no_glide_sweep_and_at_same_moment_keeps_sweep(self):
        for offset in (0.0, motion.SWEEP / 2):
            with self.subTest(offset=offset):
                def stages(state, clock, back, here, top, offset=offset):
                    if state["stage"] == 1:
                        clock.settle()
                        return "enter", here, 0, top
                    if state["stage"] == 2:
                        first, deadline = clock.cells[(4, 1)]
                        self.assertAlmostEqual(deadline, back + motion.SWEEP)
                        state["now"] = back + offset
                        self.assertTrue(sweep_on_bar(first(state["now"])))
                        state["left"] = 80
                        return None, here, None, top
                    anim, until = clock.cells[(4, 1)]
                    self.assertAlmostEqual(until, state["now"] + motion.GLIDE)
                    self.assertTrue(sweep_on_bar(anim(state["now"])))
                    self.assertFalse(sweep_on_bar(anim(back + motion.SWEEP)))
                    self.assertEqual(plain_pct(anim(until)), 80)
                    return "back", here, None, top

                self.run_subscriptions(stages, initial_left=60, spend_left=60)

    def test_fresh_reading_before_sweep_starts_still_waits_for_glide(self):
        def stages(state, clock, back, here, top):
            if state["stage"] == 1:
                clock.settle()
                return "enter", here, 0, top
            if state["stage"] == 2:
                state["now"] = back + motion.GLIDE / 2
                state["left"] = 80
                return None, here, None, top
            anim, until = clock.cells[(4, 1)]
            new_glide_end = state["now"] + motion.GLIDE
            self.assertAlmostEqual(until, new_glide_end + motion.SWEEP)
            self.assertFalse(sweep_on_bar(anim(state["now"])))
            self.assertTrue(sweep_on_bar(anim(new_glide_end + motion.SWEEP / 2)))
            self.assertFalse(sweep_on_bar(anim(until)))
            return "back", here, None, top

        self.run_subscriptions(stages)

    def test_fresh_reading_mid_sweep_with_resets_in_hand_beside_meter(self):
        def stages(state, clock, back, here, top):
            if state["stage"] == 1:
                clock.settle()
                return "enter", here, 0, top
            if state["stage"] == 2:
                first, deadline = clock.cells[(4, 1)]
                state["now"] = deadline - motion.SWEEP / 2
                self.assertTrue(sweep_on_bar(first(state["now"])))
                state["left"] = 80
                return None, here, None, top
            anim, until = clock.cells[(4, 1)]
            frame = anim(state["now"])
            self.assertTrue(sweep_on_bar(frame))
            self.assertEqual(plain_pct(anim(until)), 80)
            return "back", here, None, top

        self.run_subscriptions(stages, prov={"resets": 1})

    def test_a_meter_with_no_bar_left_lights_no_other(self):
        def stages(state, clock, back, here, top):
            if state["stage"] == 1:
                clock.settle()
                return "enter", here, 0, top
            self.assertFalse(sweep_on_bar(clock.cells[(4, 1)][0](back + motion.SWEEP / 2)))
            return "back", here, None, top

        self.run_subscriptions(stages, spend_left=None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
