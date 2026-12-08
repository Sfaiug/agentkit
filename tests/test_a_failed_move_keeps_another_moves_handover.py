"""A move of a seat that fails puts its handover file back as it found it, and only as no other
move of the seat could have written it since.

A move wrote the file and built its command before it took the seat's lock, and put the file back
after letting the lock go: two moves of one seat at once, the one that failed put back the bytes
it read before the other wrote, and the conversation that won lost the handover its rulebook
names.  Now the file is written, the command built, the harness launched and the file put back in
one hold of the seat's lock.  `test_seat_move_keeps_conversation`'s stage.
"""

import threading
import unittest
from unittest.mock import patch

from test_seat_move_keeps_conversation import locked
from test_switch_hands_over_at_launch import HandsOver
from agentkit import notify, orch


class FailedMove(HandsOver):
    def test_a_move_that_fails_leaves_the_file_as_it_was(self):
        self.refused = "no such pane"
        self.assertTrue(self.move("astra"))
        self.assertFalse(self.handed.exists())
        self.assertEqual(self.record()["orchestrator"], "opus")
        self.refused = None
        self.move("astra")
        handover = self.handover()
        self.said["codex"] = [{"who": "user", "text": "And for a deleted one?"}]
        self.refused = "no such pane"
        self.assertTrue(self.move_on("fable"))
        self.assertEqual(self.handover(), handover)
        self.assertEqual(self.record()["orchestrator"], "astra")

    def test_a_move_that_fails_beside_another_keeps_the_handover_the_other_wrote(self):
        first, held_off, moved = threading.current_thread(), threading.Event(), []

        def move():
            try:
                moved.append(self.move("astra"))
            finally:
                held_off.set()
        second = threading.Thread(target=move)
        lock, launch, command = notify.session_lock, orch.launch, orch.command.side_effect

        def session_lock(session, wait=True):
            if wait and threading.current_thread() is second and locked():
                held_off.set()        # the first move holds the seat: the second waits for it
            return lock(session, wait)

        def building(*args, **kw):    # the first move's command, the second started meanwhile
            if threading.current_thread() is first and not second.ident:
                second.start()
                held_off.wait()
            return command(*args, **kw)

        def launching(*args, **kw):
            if threading.current_thread() is first:
                raise OSError("no such pane")
            return launch(*args, **kw)
        orch.command.side_effect = building
        with patch.object(notify, "session_lock", new=session_lock), \
                patch.object(orch, "launch", side_effect=launching):
            self.assertIn("no such pane", self.move("astra"))
            second.join()
        self.assertEqual((moved, self.record()["orchestrator"]), ([""], "astra"))
        self.assertIn("## Its conversation on opus", self.handover())
        self.assertIn(str(self.handed), self.rulebook().rpartition("\n# ")[2])


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(FailedMove(name) for name in loader.getTestCaseNames(FailedMove)
                              if name in vars(FailedMove))


if __name__ == "__main__":
    unittest.main()
