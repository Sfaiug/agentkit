"""A worker's `ak hand-in`, in its pinned version, writes its record without loading what starts
a turn: it reads the run marker from agentkit/worker.py, which imports machine_turn only inside
`worker.call`."""

import json
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.akbin import Home
from agentkit import hand_in


class HandInImports(unittest.TestCase):
    def test_a_finding_in_a_pinned_run_is_written_without_loading_machine_turn(self):
        with Home() as home:
            workspace = home.path / "checkout"
            workspace.mkdir()
            (workspace / "api.py").write_text("first line\nwrong answer\n")
            (home.root / "turn").mkdir()
            turn = hand_in.start(home.root / "turn", workspace)
            # -X importtime names every module this process imports, up to its exit.
            done = home.run(sys.executable, "-X", "importtime", REPO / "bin" / "ak", "hand-in",
                            "finding", "api.py:2", "wrong result", "breaks callers",
                            "--quote", "wrong answer", cwd=workspace,
                            env={"AK_HAND_IN": turn, "AGENTKIT_RUN": str(home.root / "fix-api"),
                                 "AK_RUN_CODE": str(REPO)})
            self.assertEqual(done.code, 0, done.err)
            loaded = {line.rpartition("|")[2].strip() for line in done.err.splitlines()
                      if line.startswith("import time:")}
            self.assertIn("agentkit.worker", loaded)
            self.assertNotIn("agentkit.machine_turn", loaded)
            rows = [json.loads(line) for line in Path(turn).read_text().splitlines()]
            self.assertEqual(rows[1:], [{"kind": "finding", "path": "api.py", "line": 2,
                                         "what": "wrong result", "why": "breaks callers",
                                         "evidence": {"quote": "wrong answer"}}])


if __name__ == "__main__":
    unittest.main()
