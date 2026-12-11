"""A waiting seat's restart on another provider's model it continues with keeps the seat for a
key its terminal holds unread at the restart's last look, its pane frozen; one holding none
restarts there, told to go on with the turn its usage cut off.  Its last look lists no seat,
as a stalled server would outlast the freeze, and reads ak's own server: one its name leads to
on the owner's own server by the move, sharing its pane id, is kept.  In-process on
`test_seat_account`'s seat, waiting on every login spent, its terminal a real pty."""

import os, select, sys, tty, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_seat_account as seat_account
from agentkit import config, orch, watch
from test_a_move_held_at_its_last_look_leaves_the_seats_record_as_found import EMPTY


class RestartElsewhere(unittest.TestCase):
    def restart(self, key=False, renamed=False):
        """(harnesses started, the model its record runs, the lines they open on) once the
        usage refresh settles the waiting seat, `key` pressed after the tick's look or not, and
        its name leading to a seat on the owner's own server by the move (`renamed`) or not."""
        case = seat_account.SeatAccount()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.seat["pane"], case.pane = "%7", EMPTY
        case.meters(100, 100)
        case.cfg["models"]["beta"] = dict(harness="grokbuild", provider="xai", model="beta",
                                          effort="high")
        case.cfg["providers"]["xai"] = {"mode": "subscription"}
        config.save(case.cfg)
        case.cached(lambda providers: providers.update(xai={"provider": "xai", "meters": []}))
        config.update_session(seat_account.NAME, continue_with={"orchestrator": ["beta"]})
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        lines, frozen, listed = [], [False], []

        def tmux(*args, **kwargs):
            if args[0] == "display-message" and orch.INPUT_TTY_OPTION in args[-1]:
                return 0, os.ttyname(slave)
            if orch.FROZEN_OPTION in args:      # its freeze, else its thaw or respawn
                frozen[0] = args[:2] == ("set-option", "-p")
            return case.tmux(*args, **kwargs)

        def fresh(*_args, line=None, **_kw):
            lines.append(line)
            return ["true"], "beta-thread"

        def plan(*_args, **_kw):
            case.seat["legacy"] = renamed
            return "", None
        with patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(orch, "user_manager", return_value=False), \
                patch.object(orch, "fresh_command", side_effect=fresh), \
                patch.object(orch, "_switch_plan", side_effect=plan), \
                patch.object(orch, "sessions",
                             side_effect=lambda: listed.append(frozen[0]) or [case.seat]):
            case.tick()
            self.assertTrue(watch.seat_read(seat_account.NAME).get("usage_wait"), case.logs)
            if key:
                os.write(master, b"x")
                self.assertTrue(select.select([slave], [], [], 30)[0])
            watch.usage_waits(case.cfg, watch.load_state(), case.logs.append)
        self.assertNotIn(True, listed)
        model = config.session_records()[seat_account.NAME]["orchestrator"]
        return len(case.commands), model, lines

    def test_a_key_its_terminal_holds_unread_keeps_the_seat(self):
        started, model, _ = self.restart(key=True)
        self.assertEqual((started, model), (0, "opus"))

    def test_a_terminal_holding_nothing_restarts_it_told_to_go_on(self):
        self.assertEqual(self.restart(), (1, "beta", [watch.MOVED_LINE]))

    def test_one_its_name_leads_to_on_the_owners_own_server_is_kept(self):
        started, model, _ = self.restart(renamed=True)
        self.assertEqual((started, model), (0, "opus"))


if __name__ == "__main__":
    unittest.main()
