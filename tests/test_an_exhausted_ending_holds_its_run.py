"""An exhausted ending holds its run's lock, the one every launch and resume takes, from its park
to its last step: the tick may resume such a run at once (`roundloop.rounds`), and nothing of the
attempt that parked lands on the next.  Asked from a process of its own, as a tick asks it: within
the ending's own thread the lock is reentrant (`record.recovery_lock`)."""

from contextlib import nullcontext
import subprocess
import sys
from unittest.mock import Mock, patch
import unittest

from fixtures.sandbox import Sandbox
from agentkit import record, run, turns

PROBE = "import fcntl, sys; fcntl.flock(open(sys.argv[1], 'a'), fcntl.LOCK_EX | fcntl.LOCK_NB)"


class Ending(Sandbox):
    def test_an_exhausted_ending_holds_its_run_from_its_park_to_its_last_step(self):
        directory = run.config.RUNS / "fix-api"
        directory.mkdir(parents=True)
        record.save_state(directory, {"run_id": "fix-api", "state": "running", "scope": "a.scope"})
        held = []

        def asked(*_args, **_kw):
            probe = subprocess.run([sys.executable, "-c", PROBE, directory / record.RECOVERY_LOCK],
                                   capture_output=True)
            held.append(probe.returncode != 0)

        parks = turns.QuotaDry("workers wait to go back to acme-one", back_round=2)
        with (patch.multiple(run, loop=Mock(side_effect=parks), run_slot=lambda *_: nullcontext(),
                             own_unit=Mock(return_value=None), history_finish=asked,
                             redress_seat=Mock(), record_result=asked, announce=asked),
              patch.multiple(run.history, Sampler=Mock(), close_step=asked,
                             sample_rss=Mock(return_value=None)),
              patch.object(run.worker, "kill_marked", side_effect=asked),
              patch.object(run.orch, "stop_scope", side_effect=asked),
              patch.object(run.worktrees, "settle_run", side_effect=asked)):
            self.assertEqual(run.drive({}, directory, {}, print), 1)
        asked()
        self.assertEqual(held, [True] * 7 + [False])
        self.assertEqual(record.read_state(directory)["back_round"], 2)


if __name__ == "__main__":
    unittest.main()
