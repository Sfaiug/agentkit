"""A seat moved to another harness's model finds, in its handover file before its owner's words,
where its work stood in ak at the move: its open plan line, what it waits on and the question it
asked its owner that is not answered, which its conversation leaves out.  Black-box: `AK_BIN`'s
popup moves a seat from Claude to Grok as test_key_a_handover_ends_on_what_its_owner_said.py
moves one, the seat's own `ak` commands run in it and its turn ended as Claude ends one."""

import os
import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.gitrig import Rig
from fixtures.hookdrive import Hooks, transcript
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, QUESTION, SEAT

SAID = f"## Its conversation on opus\n\n**user:** {FIRST}\n\n"
STOOD = "## Where its work stood in ak\n\n"
WHAT, DATE = "the design review", "2099-01-01"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AHandoverHoldsWhereTheSeatSWorkStood(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on

    def says(self, *args):
        """`ak ARGS` run in the seat."""
        done = self.home.ak(*args, env={"AGENTKIT_SESSION": SEAT}, cwd=self.seat.cwd)
        self.assertEqual(done.code, 0, done.err)

    def planned(self):
        """The seat filed under a project and given an open line on it there; both."""
        project = Rig(self.home).path
        self.says("orch", "project", str(project))
        self.says("plan", "add", "The upload page has a retry button", "--check",
                  "test -f retry.txt")
        (line,) = (self.home.path / f".agentkit/state/plan-{SEAT}.md").read_text().splitlines()
        return project, line

    def test_it_holds_its_plan_line_its_wait_and_its_question_before_its_owner(self):
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        project, line = self.planned()
        self.says("notify", "needs", QUESTION)
        self.says("wait", "until", DATE, WHAT)
        # its turn ended: the question it kept back for that end is asked
        fired = hooks.fire("Stop", {"background_tasks": [], "stop_hook_active": False,
                                    "transcript_path": transcript(self.home, SEAT, QUESTION)},
                           seat=SEAT, pane=self.seat)
        self.assertEqual(fired.code, 0, fired.err)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), f"{SAID}{STOOD}"
                         f"Its project:\n{project}\n\n"
                         f"Open plan lines:\n{line}\n\nWaiting on:\n{WHAT} until {DATE}\n\n"
                         f"Asked its owner, unanswered:\n{QUESTION}\n\n")

    def test_with_none_of_those_it_holds_no_such_line(self):
        Hooks(self.home).prompt(FIRST, self.seat)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), SAID)

    def test_having_said_nothing_it_holds_its_open_plan_line(self):
        project, line = self.planned()
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.handed.read_text(), "## Its conversation on opus\n\n"
                         f"{STOOD}Its project:\n{project}\n\nOpen plan lines:\n{line}\n\n")

    def test_a_question_in_no_utf_8_is_left_out_and_the_seat_moves(self):
        Hooks(self.home).prompt(FIRST, self.seat)
        # a file name's byte no UTF-8 holds, as an argument carries it
        asked = self.home.ak("notify", "needs", "--session", SEAT,
                             os.fsdecode(b"Which file? retry-\xff.txt"))
        self.assertEqual(asked.code, 0, asked.err)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), SAID)


if __name__ == "__main__":
    unittest.main()
