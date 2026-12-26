"""One continuous redraw opens and dismisses a question before settling at the prompt."""

from math import ceil
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_screen_change_look as screen
from test_screen_change_look import idle_compact
from test_live_status import drawn
from agentkit import statusbar, watch


class MovingSeatQuestion(unittest.TestCase):
    def test_question_opens_and_closes_while_the_screen_keeps_moving(self):
        fixture = screen.Check()
        fixture.setUp()
        self.addCleanup(lambda: self.assertTrue(fixture.doCleanups()))
        looks, made = fixture.looks()
        looks.read = Mock(name="looks.read", wraps=looks.read)

        step = idle_compact.SETTLE / 2
        frames = ceil(idle_compact.WAKE / step)
        interval = frames * step
        # Leave both the spinner and the question unchanged across a check.
        changes = {
            0: "claude-working-pane.txt",
            frames + 1: "claude-question-pane.txt",
            3 * frames + 1: "claude-working-pane.txt",
            4 * frames + 1: "claude-prompt-pane.txt",
        }
        now = 0.0
        checks = []

        def check():
            # Run the signalled worker between frames, outside the drawing callback.
            looks.read.assert_not_called()
            if looks.wake.is_set():
                looks.wake.clear()
                looks.check()
                looks.read.assert_called()      # and again after a look
                looks.read.reset_mock()
                word = watch.seat_read("herdr")["word"]
                self.assertIn(word, drawn(fixture.seat.options[statusbar.TOP]))
                checks.append((now, len(made), word))

        class Burst:
            def __init__(self, master_fd, stdin_fd, stdout_fd, output):
                self.output = output
                self.active = True
                self.frame = 0

            def poll(self, timeout):
                nonlocal now
                if self.frame > max(changes):
                    now += timeout
                    self.active = False
                    return
                now = self.frame * step
                if self.frame in changes:
                    fixture.show(changes[self.frame])
                self.output(b"frame")
                check()
                self.frame += 1

            def finish(self):
                check()  # settle signal from the last poll

            def close(self):
                pass

        def waitpid(pid, flags):
            # A failed assertion ends the burst early. Let cleanup reap the child on SIGHUP.
            if flags and not system.kill.called:
                return 0, 0
            return pid, 0

        with (
            patch.object(idle_compact, "os", environ={}) as system,
            patch.object(idle_compact, "time", wraps=idle_compact.time) as clock,
            patch.object(idle_compact, "seat_looks", return_value=looks),
            patch.object(idle_compact, "Relay", Burst),
        ):
            system.forkpty.return_value = (4242, 99)
            system.isatty.return_value = False
            system.waitpid.side_effect = waitpid
            system.waitstatus_to_exitcode.return_value = 0
            clock.monotonic.side_effect = lambda: now
            idle_compact.run(SimpleNamespace(harness="claude"), ["fake-harness"])

        looks.read.assert_not_called()  # No capture between the settled check and exit.
        # Only a changed reading earns a full look.
        self.assertEqual(checks, [
            (0, 1, "working"),
            (interval, 1, "working"),
            (2 * interval, 2, "needs you"),
            (3 * interval, 2, "needs you"),
            (4 * interval, 3, "working"),
            (4 * interval + step + idle_compact.SETTLE, 4, "idle"),
        ])


if __name__ == "__main__":
    unittest.main()
