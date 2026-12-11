"""A move after a refusal keeps the seat for keys its terminals hold unread: one pressed just
before its last look froze the pane, on no screen yet, held by a terminal before the look reads
the screen or after, as its wrapper hands it on meanwhile.  In-process on
`test_seat_moves_before_empty`'s seat, its terminals real ptys."""

import os, select, sys, tty, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_seat_moves_before_empty as before
from agentkit import orch, watch
from test_a_move_held_at_its_last_look_leaves_the_seats_record_as_found import put_back

PANE, HARNESS = range(2)    # the terminals tmux names: the pane's, its harness's under the wrapper
KEPT, MOVED = (0, "default"), (1, "second")


class UnreadKeys(unittest.TestCase):
    def moved(self, frozen=None, read=None, *, restored=False):
        """(harnesses started, the seat's login) after a tick whose last look finds a key unread
        on the terminal `frozen` names from its freeze on, and on the one `read` names from its
        screen read on: on neither where None, its wrapper or harness holding it undrawn.
        `restored`, its field holds the refused prompt its harness put back, else nothing."""
        case, ttys, looks = before.MovesBeforeEmpty(), (os.openpty(), os.openpty()), []
        case.setUp()
        self.addCleanup(case.doCleanups)
        slaves = [slave for _, slave in ttys]
        for master, slave in ttys:
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            tty.setraw(slave)
        case.pane, case.seat["pane"] = before.EMPTY, "%7"
        if restored:
            put_back(case)

        def hold(place):
            for slave in select.select(slaves, [], [], 0)[0]:
                os.read(slave, 1)       # taken off the terminal that held it
            if place is not None:
                os.write(ttys[place][0], b"x")
                self.assertTrue(select.select([slaves[place]], [], [], 30)[0])

        def screen(_seat):
            if case.keys_off:
                hold(read)
            return case.pane

        def tmux(*args, **kwargs):
            if args[0] == "display-message" and orch.INPUT_TTY_OPTION in args[-1]:
                return 0, "\t".join(map(os.ttyname, slaves))
            return case.tmux(*args, **kwargs)
        case.at_look = lambda: looks.append(hold(frozen))
        with patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(watch, "pane_text", side_effect=screen), \
                patch.object(orch, "user_manager", return_value=False):
            case.tick()
        self.assertTrue(looks, case.logs)
        return len(case.commands), case.account()

    def test_a_key_a_terminal_holds_before_or_after_the_screen_read_keeps_the_seat(self):
        for held in ((PANE, PANE),      # never read
                     (None, HARNESS),   # its wrapper's at the freeze, handed on at the screen read
                     (PANE, None)):     # taken at the screen read
            for restored in (False, True):
                with self.subTest(held=held, restored=restored):
                    self.assertEqual(self.moved(*held, restored=restored), KEPT)

    def test_terminals_holding_nothing_let_it_move(self):
        for restored in (False, True):
            with self.subTest(restored=restored):
                self.assertEqual(self.moved(restored=restored), MOVED)


if __name__ == "__main__":
    unittest.main()
