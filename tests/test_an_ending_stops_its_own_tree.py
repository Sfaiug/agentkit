"""A run's ending stops the tree of the record it wrote, never one a tick resumed it into since: a
run parked to go back to its main marks is the tick's to resume at once (`roundloop.rounds`)."""

from contextlib import nullcontext
from unittest.mock import Mock, patch
import unittest

from fixtures.sandbox import Sandbox
from agentkit import record, run, turns


class Ending(Sandbox):
    def test_a_park_resumed_before_its_cleanup_stops_its_own_scope_alone(self):
        directory = run.config.RUNS / "fix-api"
        directory.mkdir(parents=True)
        record.save_state(directory, {"run_id": "fix-api", "state": "running", "scope": "old.scope"})

        def resumed(*_args):
            record.save_state(directory, {**record.read_state(directory), "state": "queued",
                                          "scope": "new.scope"})

        parks = turns.QuotaDry("workers wait to go back to acme-one", back_round=2)
        with (patch.multiple(run, loop=Mock(side_effect=parks), run_slot=lambda *_: nullcontext(),
                             own_unit=Mock(return_value=None), history_finish=Mock(),
                             redress_seat=Mock(), announce=Mock(), record_result=resumed),
              patch.multiple(run.history, Sampler=Mock(), close_step=Mock(),
                             sample_rss=Mock(return_value=None)),
              patch.object(run.worker, "kill_marked"),
              patch.object(run.orch, "stop_scope") as stop):
            self.assertEqual(run.drive({}, directory, {}, print), 1)
        self.assertEqual([call.args[0] for call in stop.call_args_list], ["old.scope"])
        self.assertEqual(record.read_state(directory)["scope"], "new.scope")


if __name__ == "__main__":
    unittest.main()
