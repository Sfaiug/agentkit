"""A seat relaunched again before its line was typed still goes on with its turn.

In-process, on `tests/test_switch_orchestrator.py`'s fake tmux and harnesses, with the clock of
`tests/test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready.py` injected: the seat
holds an earlier relaunch's untyped mark, its pane at an empty prompt, in no turn.
"""

from pathlib import Path
import sys, unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import menu, orch, watch
from test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready import FakeClock
from test_switch_orchestrator import Switch

SEAT = "fix-api"
READ, CUT = (watch.REOPENED_LINE.format("beta", "handover-fix-api.md", 3, 7, ending)
             for ending in (watch.REOPENED_READ, watch.REOPENED_CUT))


class RelaunchedAgain(Switch):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        for target, attr, val in ((watch, "time", self.clock), (orch, "time", self.clock),
                                  (orch, "takes_line", lambda _harness: False)):
            self.stack.enter_context(patch.object(target, attr, val))

    def tmux(self, *args, **kw):
        if args[0] == "respawn-pane":
            self.seat["exited"] = False     # its harness is back
        return super().tmux(*args, **kw)

    def typed(self, relaunch, line=watch.MIDTURN_LINE, launched=False):
        if line:
            watch.relaunched(SEAT, "claude", line, self.clock.time(), launched=launched)
        relaunch()
        for _ in range(2):
            watch.continue_turns(self.cfg, lambda _: None)
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))
        return [args[-1] for args in self.calls if args[0] == "send-keys" and "-l" in args]

    def restart(self):
        self.assertEqual(menu.session_mark(self.cfg, SEAT, self.selected(), "astra", 0, {}), "")

    def reopen(self):
        self.seat["exited"] = True
        self.assertEqual(orch.reopen(self.cfg, SEAT, log=lambda _: None), "resumed")

    def test_restarted_onto_another_model_it_goes_on_with_its_turn(self):
        self.assertEqual(self.typed(self.restart), [watch.MOVED_LINE])

    def test_reopened_after_its_harness_ended_it_goes_on_with_its_turn(self):
        self.assertEqual(self.typed(self.reopen), [watch.MIDTURN_LINE])

    def test_a_restart_keeping_the_conversation_keeps_its_unread_handover(self):
        def restart():
            self.seat["exited"] = True
            self.assertEqual(orch.switch_orchestrator(self.cfg, SEAT, "fable", {}), "")
        self.assertEqual(self.typed(restart, READ), [READ])

    def test_an_unread_handover_between_turns_stays_with_its_conversation(self):
        self.assertEqual(self.typed(self.restart, READ), [])

    def test_a_cut_turn_in_the_handover_moves_with_the_seat(self):
        self.assertEqual(self.typed(self.restart, CUT), [watch.MOVED_LINE])

    def test_with_no_mark_and_no_turn_a_restart_types_nothing(self):
        self.assertEqual(self.typed(self.restart, None), [])

    def test_with_no_mark_and_no_turn_a_reopen_types_nothing(self):
        self.assertEqual(self.typed(self.reopen, None), [])

    # a line its harness took as its first prompt went in, though no prompt hook stamped it
    def test_restarted_after_its_line_went_in_as_its_first_prompt_it_is_given_none(self):
        self.assertEqual(self.typed(self.restart, launched=True), [])

    def test_reopened_after_its_line_went_in_as_its_first_prompt_it_is_given_none(self):
        self.assertEqual(self.typed(self.reopen, launched=True), [])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RelaunchedAgain(n) for n in loader.getTestCaseNames(RelaunchedAgain)
                              if n in vars(RelaunchedAgain))


if __name__ == "__main__":
    unittest.main(verbosity=2)
