"""A run of a seat marked first has a line check's CPU weight, from its start or from the pass after
its seat is marked, and its seat goes beside the one you are in."""

import subprocess
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, front, gc, host, orch, record, run


class FirstSeatsHaveTheCpuFirst(Sandbox):
    def setUp(self):
        super().setUp()
        self.runs, self.seats = self.root / "runs.slice", self.root / "agentkit.slice"
        self.runs.mkdir()
        (self.runs / "cpu.weight").write_text("40\n")
        self.stack.enter_context(patch.object(orch, "run_slice_cgroup", return_value=self.runs))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(1, "")))
        self.asked = []
        self.stack.enter_context(patch.object(gc, "systemctl", side_effect=self.systemctl))
        for seat in ("acme", "fix-api"):
            config.save_session(self.cfg, seat, "opus", ["opus"])

    def systemctl(self, *args):
        self.asked.append(args[2:])
        value = args[3].partition("=")[2]
        (self.runs / args[2] / "cpu.weight").write_text(f"{ {'idle': 1}.get(value, value)}\n")
        return subprocess.CompletedProcess(args, 0)

    def going(self, name, seat, weight, **extra):
        (self.runs / f"agentkit-run-{name}.scope").mkdir()
        (self.runs / f"agentkit-run-{name}.scope" / "cpu.weight").write_text(f"{weight}\n")
        directory = config.RUNS / name
        directory.mkdir()
        record.save_state(directory, {"run_id": name, "state": "running", "launched_session": seat,
                                      "scope": f"agentkit-run-{name}", **extra})

    def weights(self):
        return {path.name.split("-")[2].split(".")[0]: int((path / "cpu.weight").read_text())
                for path in sorted(self.runs.iterdir()) if path.is_dir()}

    def test_the_mark_moves_the_weight_of_what_is_going(self):
        self.going("mine", "acme", 1)
        self.going("other", "fix-api", 1)
        self.going("delivering", "fix-api", host.CPU_WEIGHT_MAX, waiting_on={"line": "x", "land": "tree"})
        self.going("merged", "fix-api", host.CPU_WEIGHT_MAX, merged=True)
        before = self.weights()
        front.once()
        self.assertEqual((self.weights(), self.asked), (before, []))
        config.set_seat_first("acme", True)
        config.rename_session("acme", "build")
        front.once()
        self.assertEqual(self.weights(), {**before, "mine": host.CPU_WEIGHT_MAX})
        front.once()
        self.assertEqual(len(self.asked), 1)
        config.set_seat_first("build", False)
        front.once()
        self.assertEqual(self.weights(), before)
        self.assertEqual(self.asked, [("agentkit-run-mine.scope", f"CPUWeight={host.CPU_WEIGHT_MAX}"),
                                      ("agentkit-run-mine.scope", "CPUWeight=idle")])

    def test_a_run_has_its_weight_from_its_start(self):
        config.set_seat_first("acme", True)
        for name, seat, weight in ("mine", "acme", host.CPU_WEIGHT_MAX), ("other", "fix-api", "idle"):
            self.going(name, seat, 100)
            unit = f"agentkit-run-{name}.scope"
            with patch.object(run, "own_unit", return_value=unit), \
                    patch.object(run, "run_slot", side_effect=record.StopRequested):
                self.assertEqual(run.drive(self.cfg, config.RUNS / name, {}, lambda _: None), 1)
            self.assertEqual(self.asked.pop(), (unit, f"CPUWeight={weight}"))

    def test_its_own_scope_goes_beside_the_seat_you_are_in(self):
        config.set_seat_first("acme", True)
        rows = "1\t7\tdocs\n0\t7\tacme\n0\t7\tfix-api\n"
        with patch.object(orch, "tmux_out", return_value=(0, rows)), \
                patch.object(front, "scopes", return_value={
                    self.seats / name: name for name in ("docs", "acme", "fix-api")}), \
                patch.object(host, "process_cgroup", return_value=None), \
                patch.object(host, "_cpu_weight", return_value=100), \
                patch.object(front.subprocess, "run") as ran:
            front.once()
        self.assertEqual([call.args[0][4:] for call in ran.call_args_list],
                         [["docs", "CPUWeight=10000"], ["acme", "CPUWeight=10000"]])


if __name__ == "__main__":
    unittest.main()
