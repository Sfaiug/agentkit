"""A seat moved to another harness's model finds, in `## Where its work stood in ak`, the
project checkout it is filed under and, on each open run's line, that run's worktree and pull
request URL (`pr`, else `review_pr`), as ak holds them at the move.  Black-box: `AK_BIN`'s popup
moves a seat from Claude to Grok as test_key_a_handover_holds_where_the_seat_s_work_stood.py
moves one."""

import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.gitrig import Rig
from fixtures.hookdrive import Hooks
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, SEAT
from test_key_a_handover_holds_where_the_seat_s_work_stood import SAID, STOOD

RUN = "20261209-1000-fix-api"
REVIEW = "20261209-1001-review-api"
ENDED = "20261209-0900-old-api"
PR = "https://github.com/acme/widgets/pull/12"
REVIEW_PR = "https://github.com/acme/widgets/pull/19"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AHandoverHoldsTheSeatSCheckoutsAndPullRequests(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on

    def run_state(self, run_id, state="running", **extra):
        self.home.write(f".agentkit/runs/{run_id}/run.json", {
            "run_id": run_id, "state": state, "launched_session": SEAT, **extra})

    def test_it_holds_its_project_and_each_open_runs_checkout_and_pr(self):
        Hooks(self.home).prompt(FIRST, self.seat)
        project = Rig(self.home).path
        done = self.home.ak("orch", "project", str(project),
                            env={"AGENTKIT_SESSION": SEAT}, cwd=self.seat.cwd)
        self.assertEqual(done.code, 0, done.err)
        wt = str(self.home.path / ".agentkit/wt" / RUN)
        review_wt = str(self.home.path / ".agentkit/wt" / REVIEW)
        self.run_state(RUN, worktree=wt, pr=PR, review_pr="https://github.com/acme/widgets/pull/1")
        self.run_state(REVIEW, worktree=review_wt, pr=None, review_pr=REVIEW_PR)
        self.run_state(ENDED, state="pass", worktree=str(self.home.path / ".agentkit/wt" / ENDED),
                       pr="https://github.com/acme/widgets/pull/9")
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), f"{SAID}{STOOD}"
                         f"Its project:\n{project}\n\n"
                         f"Runs not ended:\n"
                         f"{RUN} · {wt} · {PR}\n"
                         f"{REVIEW} · {review_wt} · {REVIEW_PR}\n\n")

    def test_with_no_project_and_a_run_holding_neither_it_reads_as_on_main(self):
        Hooks(self.home).prompt(FIRST, self.seat)
        self.run_state(RUN)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), f"{SAID}{STOOD}Runs not ended:\n{RUN}\n\n")

    def test_a_checkout_with_a_line_break_stays_on_one_line(self):
        Hooks(self.home).prompt(FIRST, self.seat)
        project = Rig(self.home, "acme\nwidgets").path
        done = self.home.ak("orch", "project", str(project),
                            env={"AGENTKIT_SESSION": SEAT}, cwd=self.seat.cwd)
        self.assertEqual(done.code, 0, done.err)
        wt = str(self.home.path / ".agentkit/wt" / "acme\nwt")
        self.run_state(RUN, worktree=wt, pr=PR)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), f"{SAID}{STOOD}"
                         f"Its project:\n{repr(str(project))}\n\n"
                         f"Runs not ended:\n{RUN} · {repr(wt)} · {PR}\n\n")

    def test_a_gone_project_or_unencodable_run_field_adds_nothing_and_the_seat_moves(self):
        Hooks(self.home).prompt(FIRST, self.seat)
        self.home.write(f".agentkit/state/session-{SEAT}.json",
                        {**self.record(), "repo": str(self.home.path / "gone")})
        self.run_state(RUN, worktree="/tmp/acme-\udcff", pr=PR)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST), SAID)


if __name__ == "__main__":
    unittest.main()
