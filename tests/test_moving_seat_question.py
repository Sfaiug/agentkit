"""A question that opens or goes away while a harness redraws continuously changes the bar.

A spinning harness can keep writing inside SETTLE for tens of seconds without ever resting.
tools/idle-compact.py keeps its start and settle edges and also signals its coalescing Looks
thread once unbroken drawing spans WAKE since the last signal: unchanged frames cost no read
inside WAKE and no full look when watch.unseen is false, a quiet pane triggers no timer read,
the drawing callback stays nonblocking, and the final settled read still runs even right after
an in-motion read.

Offline: idle-compact.run runs in-process against a controlled Relay, an injected monotonic
clock, and test_live_status's seat with real Claude fixture panes; no sleeps or wall-time
assertions.
"""

import argparse
import importlib.util
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import statusbar, watch  # noqa: E402
import test_live_status  # noqa: E402

WRAPPER = REPO / "tools/idle-compact.py"
FIXTURES = REPO / "tests/fixtures"

spec = importlib.util.spec_from_file_location("idle_compact", WRAPPER)
idle_compact = importlib.util.module_from_spec(spec)
spec.loader.exec_module(idle_compact)

WORKING = "claude-working-pane.txt"
QUESTION = "claude-question-pane.txt"
PROMPT = "claude-prompt-pane.txt"


class MovingSeatQuestion(unittest.TestCase):
    def setUp(self):
        self.seat = test_live_status.LiveStatus()
        self.seat.setUp()
        self.addCleanup(lambda: self.assertTrue(self.seat.doCleanups()))

    def show(self, name):
        text = (FIXTURES / name).read_text(encoding="utf-8")
        self.seat.pane.return_value = text
        return text

    def bar(self):
        return test_live_status.drawn(self.seat.options.get(statusbar.TOP, ""))

    def run_script(self, steps, *, seat=True, exit_code=0):
        """Drive idle_compact.run through scripted (kind, dt, pane) steps on an injected clock.

        kind is 'draw' (harness wrote output) or 'quiet' (time passed with no output).
        Returns recorded wakes, reads, full looks, poll timeouts, and run's exit code.
        """
        now = 100.0
        wakes, reads, looks_made, timeouts = [], [], [], []
        finished, closed = [], []
        index = 0
        looks = None

        if seat:
            def do_look(wait=True):
                if wait:
                    watch.hook_look("herdr")
                looks_made.append((
                    round(now - 100.0, 6), wait,
                    watch.seat_read("herdr").get("word"), self.bar(),
                ))

            with patch.object(idle_compact.threading.Thread, "start"):
                looks = idle_compact.Looks("herdr", "claude", "/fake/agentkit-test", "%7",
                                           look=do_look)

            def read():
                reads.append(round(now - 100.0, 6))
                return self.seat.pane.return_value

            looks.read = read
            real_set = looks.wake.set

            def track_wake():
                wakes.append(round(now - 100.0, 6))
                real_set()

            looks.wake.set = track_wake

        def drain():
            if looks is None:
                return
            while looks.wake.is_set():
                looks.wake.clear()
                looks.check()

        testcase = self

        class ControlledRelay:
            def __init__(self, master_fd, stdin_fd, stdout_fd, output):
                self.output = output
                self.active = True

            def poll(self, timeout):
                nonlocal now, index
                timeouts.append(round(timeout, 6))
                kind, dt, pane = steps[index]
                index += 1
                now += dt
                if pane is not None:
                    testcase.show(pane)
                if kind == "draw":
                    before = len(reads)
                    self.output(b"frame")
                    # Drawing path must only signal the event, never capture or look synchronously.
                    testcase.assertEqual(len(reads), before, "read ran on the drawing path")
                    drain()
                if index >= len(steps):
                    self.active = False
                return kind == "draw"

            def finish(self):
                drain()
                finished.append(round(now - 100.0, 6))

            def close(self):
                closed.append(round(now - 100.0, 6))

        def waitpid(pid, flags):
            drain()
            if flags == os.WNOHANG:
                return (0, 0) if index < len(steps) else (pid, exit_code << 8)
            return (pid, exit_code << 8)

        options = argparse.Namespace(harness="claude")
        with patch.object(idle_compact.os, "forkpty", return_value=(4242, 99)), \
             patch.object(idle_compact.os, "isatty", return_value=False), \
             patch.object(idle_compact.os, "close"), \
             patch.object(idle_compact.os, "waitpid", side_effect=waitpid), \
             patch.object(idle_compact.time, "monotonic", side_effect=lambda: now), \
             patch.object(idle_compact, "seat_looks", return_value=looks), \
             patch.object(idle_compact, "Relay", ControlledRelay):
            code = idle_compact.run(options, ["fake-harness"])

        return {
            "wakes": wakes, "reads": reads, "looks": looks_made,
            "timeouts": timeouts, "finished": finished, "closed": closed, "code": code,
        }

    def test_dialog_opening_and_closing_in_one_continuous_burst_updates_the_bar_cheaply(self):
        step = idle_compact.SETTLE / 2     # 0.25 s: always inside SETTLE so the burst never rests
        wake = idle_compact.WAKE           # 5.0 s
        per_wake = int(wake / step)        # 20 frames per WAKE
        # 20.25 s continuous burst: working -> question at 6.0 s -> working at 16.0 s -> prompt at
        # 20.25 s, then rests for SETTLE.
        steps = [("draw", 0.0, WORKING)]
        for i in range(1, per_wake * 4 + 2):
            elapsed = i * step
            pane = None
            if elapsed == 6.0:
                pane = QUESTION
            elif elapsed == 16.0:
                pane = WORKING
            elif elapsed == 20.25:
                pane = PROMPT
            steps.append(("draw", step, pane))
        steps.append(("quiet", idle_compact.SETTLE, None))

        result = self.run_script(steps)

        # Wakes only at start (0), each WAKE of unbroken drawing (5, 10, 15, 20), and settle (20.75).
        self.assertEqual(result["wakes"], [0.0, 5.0, 10.0, 15.0, 20.0, 20.75])
        self.assertEqual(result["reads"], [0.0, 5.0, 10.0, 15.0, 20.0, 20.75])
        # Unchanged reads at 5.0 (still working) and 15.0 (still same question) trigger no full look;
        # dialog appearing (10.0), dialog clearing (20.0), and settled prompt (20.75) each update
        # both the published word and the tmux bar, plus the non-waiting exit look.
        self.assertEqual(
            [(at, wait, word) for at, wait, word, _ in result["looks"]],
            [
                (0.0, True, "working"),
                (10.0, True, "needs you"),
                (20.0, True, "working"),
                (20.75, True, "idle"),
                (20.75, False, "idle"),
            ],
        )
        self.assertIn("working", result["looks"][0][3])
        self.assertIn("needs you", result["looks"][1][3])
        self.assertIn("working", result["looks"][2][3])
        self.assertIn("idle", result["looks"][3][3])
        self.assertEqual(result["code"], 0)

    def test_settled_read_still_runs_right_after_an_in_motion_read(self):
        step = idle_compact.SETTLE / 2
        per_wake = int(idle_compact.WAKE / step)
        steps = [("draw", 0.0, WORKING)]
        steps.extend(("draw", step, None) for _ in range(per_wake))     # reaches WAKE at 5.0 s
        # Screen changes to prompt immediately after the in-motion read, then settles.
        steps.append(("draw", step, PROMPT))
        steps.append(("quiet", idle_compact.SETTLE, None))

        result = self.run_script(steps)

        self.assertEqual(result["wakes"], [0.0, 5.0, 5.75])
        self.assertEqual(result["reads"], [0.0, 5.0, 5.75])
        self.assertEqual(
            [(at, wait, word) for at, wait, word, _ in result["looks"]],
            [(0.0, True, "working"), (5.75, True, "idle"), (5.75, False, "idle")],
        )

    def test_quiet_pane_triggers_no_timer_reads(self):
        steps = [
            ("draw", 0.0, PROMPT),
            ("quiet", idle_compact.SETTLE, None),
            # Pane sits quiet for several WAKE intervals: no timer reads it.
            ("quiet", idle_compact.WAKE, QUESTION),
            ("quiet", idle_compact.WAKE, None),
            ("quiet", idle_compact.WAKE, None),
        ]

        result = self.run_script(steps)

        self.assertEqual(result["wakes"], [0.0, 0.5])
        self.assertEqual(result["reads"], [0.0, 0.5])
        self.assertEqual(result["timeouts"], [idle_compact.WAKE, idle_compact.SETTLE,
                                              idle_compact.WAKE, idle_compact.WAKE,
                                              idle_compact.WAKE])
        self.assertEqual(
            [(at, wait, word) for at, wait, word, _ in result["looks"]],
            [(0.0, True, "idle"), (15.5, False, "idle")],
        )

    def test_no_seat_keeps_relay_and_exit_unchanged(self):
        step = idle_compact.SETTLE / 2
        steps = [("draw", 0.0, WORKING)]
        steps.extend(("draw", step, None) for _ in range(int(idle_compact.WAKE / step) * 2))
        steps.append(("quiet", idle_compact.WAKE, None))

        result = self.run_script(steps, seat=False, exit_code=7)

        self.assertEqual(result["wakes"], [])
        self.assertEqual(result["reads"], [])
        self.assertEqual(result["looks"], [])
        self.assertTrue(all(timeout == idle_compact.WAKE for timeout in result["timeouts"]),
                        result["timeouts"])
        self.assertEqual(len(result["finished"]), 1)
        self.assertEqual(len(result["closed"]), 1)
        self.assertEqual(result["code"], 7)

    def test_coalescing_looks_thread_runs_a_follow_up_settled_check(self):
        entered_first = threading.Event()
        release_first = threading.Event()
        saw_second = threading.Event()
        stop = threading.Event()
        seen_panes = []
        looked = []
        thread_ref = []
        real_thread = idle_compact.threading.Thread

        def capture_thread(*args, **kwargs):
            t = real_thread(*args, **kwargs)
            thread_ref.append(t)
            return t

        def do_look(wait=True):
            watch.hook_look("herdr")
            looked.append(watch.seat_read("herdr").get("word"))
            if len(looked) == 1:
                entered_first.set()
                release_first.wait(5)
            elif len(looked) == 2:
                saw_second.set()

        self.show(WORKING)
        with patch.object(idle_compact.threading, "Thread", side_effect=capture_thread):
            looks = idle_compact.Looks("herdr", "claude", "/fake/agentkit-test", "%7",
                                       look=do_look)

        def read():
            if stop.is_set():
                raise SystemExit
            pane = self.seat.pane.return_value
            seen_panes.append(pane)
            return pane

        looks.read = read
        try:
            # In-motion wake starts a look and holds inside it.
            looks.wake.set()
            self.assertTrue(entered_first.wait(5))
            # While the in-motion look is still running, the screen moves to prompt and settles,
            # signalling wake multiple times: they coalesce into one follow-up check.
            self.show(PROMPT)
            looks.wake.set()
            looks.wake.set()
            release_first.set()
            self.assertTrue(saw_second.wait(5))
        finally:
            stop.set()
            release_first.set()
            looks.wake.set()
            thread_ref[0].join(5)

        self.assertFalse(thread_ref[0].is_alive())
        self.assertEqual(len(seen_panes), 2)
        self.assertEqual(looked, ["working", "idle"])
        self.assertEqual(watch.seat_read("herdr").get("word"), "idle")


if __name__ == "__main__":
    unittest.main()
