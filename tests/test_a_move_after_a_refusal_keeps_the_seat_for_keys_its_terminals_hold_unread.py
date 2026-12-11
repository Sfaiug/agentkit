"""A move after a refusal keeps the seat for keys its terminals hold unread: one pressed just
before its last look froze the pane, on no screen yet.  In-process on
`test_seat_moves_before_empty`'s seat, its terminal a real pty."""

import os, select, sys, tty, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_seat_moves_before_empty as before
from agentkit import orch


class UnreadKeys(unittest.TestCase):
    def moved(self, key):
        """(harnesses started, the seat's login) after a tick whose freeze `key` came just before."""
        case, (master, slave), frozen = before.MovesBeforeEmpty(), os.openpty(), []
        case.setUp()
        for undo in (case.doCleanups, lambda: os.close(master), lambda: os.close(slave)):
            self.addCleanup(undo)
        tty.setraw(slave)
        case.pane, case.seat["pane"] = before.EMPTY, "%7"

        def tmux(*args, **kwargs):
            if args[0] == "display-message" and orch.INPUT_TTY_OPTION in args[-1]:
                return 0, os.ttyname(slave) + "\t"
            if args[:2] == ("set-option", "-p") and orch.FROZEN_OPTION in args and not frozen:
                frozen.append(os.write(master, key))
                self.assertEqual(bool(select.select([slave], [], [], 30 if key else 0)[0]), bool(key))
            return case.tmux(*args, **kwargs)
        with patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(orch, "user_manager", return_value=False):
            case.tick()
        self.assertTrue(frozen, case.logs)
        return len(case.commands), case.account()

    def test_a_key_unread_at_the_last_look_keeps_the_seat(self):
        self.assertEqual(self.moved(b"x"), (0, "default"))

    def test_terminals_holding_nothing_let_it_move(self):
        self.assertEqual(self.moved(b""), (1, "second"))


if __name__ == "__main__":
    unittest.main()
