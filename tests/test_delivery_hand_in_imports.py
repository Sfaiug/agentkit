"""A worker's `ak hand-in`, in its pinned version, writes its record without loading what starts
a turn: it reads the run marker from agentkit/worker.py, which imports what only a command or a
turn needs inside the functions that run one."""

import json
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from agentkit import hand_in

LAUNCH_HELPERS = {f"agentkit.{name}" for name in (
    "gitcall", "piece_activity", "retention", "launch_memory", "waiter", "harness", "machine_turn")}


class HandInImports(unittest.TestCase):
    def submit(self, home, workspace, turn, *args, code=0):
        # -X importtime names every module this process imports, up to its exit.
        done = home.run(sys.executable, "-X", "importtime", REPO / "bin" / "ak", "hand-in",
                        *args, cwd=workspace,
                        env={"AK_HAND_IN": turn, "AGENTKIT_RUN": str(home.root / "fix-api"),
                             "AK_RUN_CODE": str(REPO)})
        self.assertEqual(done.code, code, done.err)
        loaded = {line.rpartition("|")[2].strip() for line in done.err.splitlines()
                  if line.startswith("import time:")}
        return loaded, [json.loads(line) for line in Path(turn).read_text().splitlines()]

    def test_a_build_checks_its_size_without_loading_turns(self):
        with Home() as home:
            rig = Rig(home, files={"api.py": "a = 1\n"})
            (home.root / "turn").mkdir()
            turn = hand_in.start(home.root / "turn", rig.path, role="executor",
                                 checks={"base": rig.git("rev-parse", "HEAD"), "lines": 1})
            api = rig.path / "api.py"
            api.write_text("a = 1\nb = 2\nc = 3\n")
            _, rows = self.submit(home, rig.path, turn, "done", code=2)
            self.assertEqual(rows[0]["min_lines_over"], 1)
            api.write_text("a = 1\nb = 2\n")
            loaded, rows = self.submit(home, rig.path, turn, "done")
            self.assertEqual(rows[1:], [{"kind": "done"}])
            self.assertIn("agentkit.transitions", loaded)
            self.assertEqual(loaded & {"agentkit.turns", "agentkit.orch"}, set())

    def test_a_finding_in_a_pinned_run_is_written_without_loading_machine_turn(self):
        with Home() as home:
            workspace = home.path / "checkout"
            workspace.mkdir()
            (workspace / "api.py").write_text("first line\nwrong answer\n")
            (home.root / "turn").mkdir()
            turn = hand_in.start(home.root / "turn", workspace)
            loaded, rows = self.submit(home, workspace, turn, "finding", "api.py:2", "wrong result",
                                       "breaks callers", "--quote", "wrong answer")
            self.assertIn("agentkit.worker", loaded)
            self.assertEqual(loaded & LAUNCH_HELPERS, set())
            self.assertEqual(rows[1:], [{"kind": "finding", "path": "api.py", "line": 2,
                                         "what": "wrong result", "why": "breaks callers",
                                         "evidence": {"quote": "wrong answer"}}])

    def test_a_pinned_reviewer_finishes_without_loading_launch_helpers(self):
        with Home() as home:
            workspace = home.path / "checkout"
            workspace.mkdir()
            (workspace / "api.py").write_text("first line\nwrong answer\n")
            (home.root / "turn").mkdir()
            turn = hand_in.start(home.root / "turn", workspace)
            finding = "finding", "api.py:2", "wrong result", "breaks callers", "--quote"
            _, rows = self.submit(home, workspace, turn, *finding, "right answer", code=2)
            self.assertEqual(rows[1:], [])
            _, filed = self.submit(home, workspace, turn, *finding, "wrong answer")
            loaded, rows = self.submit(home, workspace, turn, "done")
            self.assertEqual(rows, [*filed, {"kind": "done"}])
            self.assertIn("agentkit.worker", loaded)
            self.assertEqual(loaded & LAUNCH_HELPERS, set())


if __name__ == "__main__":
    unittest.main()
