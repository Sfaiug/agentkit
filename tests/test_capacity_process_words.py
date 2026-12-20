"""Looking for a seat only splits commands in the part of the process tree it visits."""

from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch
from agentkit.harness import LAUNCHER


class ProcessWords(Sandbox):
    def test_pane_searches_share_one_reading_and_leave_other_commands_whole(self):
        splits = []

        class Output(str):
            def splitlines(self):
                return [Output(line) for line in super().splitlines()]

            def split(self, sep=None, maxsplit=-1):
                parts = super().split(sep, maxsplit)
                if "word" in parts:
                    splits.append(parts[-1])
                    return parts
                return [Output(part) for part in parts]

        long = "  word\targ\u2003" * 1000
        first, second = f"claude{long}first   ", f"other{long}second"
        out = Output(f"""  10 11 bash
11 10 sh
12 11 claude
bad 1 command
20\t1  python3 idle-compact.py
21 20 claude  --resume\tacme
12  1  {first}
13 12 {second}
14 1
15
21 bad ignored
""")
        expected = {10: (11, ["bash"]), 11: (10, ["sh"]), 12: (1, first.split()),
                    20: (1, ["python3", "idle-compact.py"]), 21: (20, ["claude", "--resume", "acme"]),
                    13: (12, second.split()), 14: (1, [])}
        result = subprocess.CompletedProcess(["ps"], 0, out)
        ps = self.enterContext(patch.object(subprocess, "run", return_value=result))
        self.enterContext(patch.object(orch, "agent_programs", return_value={"claude": {"claude"}}))
        self.enterContext(patch.object(Path, "read_bytes", return_value=b""))
        self.enterContext(orch.one_reading())
        table = orch.processes_of([12, 13])
        self.assertIn(12, table)
        self.assertEqual(list(table.keys()), list(expected))
        self.assertEqual(len(table), len(expected))
        self.assertEqual(splits, [])
        self.assertIsNone(orch.pane_harness(10))
        self.assertEqual(orch.pane_harness(20), "claude")
        self.assertEqual(splits, [])

        record = {"conversation": "acme", "id_source": LAUNCHER}
        with patch.object(config, "session_records", return_value={"fix-api": record}), \
                patch.object(orch, "seat_harness", return_value="claude"), \
                patch.object(orch, "tmux_out", side_effect=[(0, ""), (0, "%3\t20\t0"), (0, "")]) as tmux:
            orch.bind_pane({"name": "fix-api"})
            self.assertEqual(tmux.call_args.args, ("set-option", "-t", "=fix-api:", orch.PANE_OPTION, "%3"))
        self.assertEqual(splits, [])

        self.assertEqual(table.get(12), expected[12])
        self.assertEqual(splits, ["first"])
        self.assertEqual(list(table.values()), list(expected.values()))
        self.assertEqual(list(table.items()), list(expected.items()))
        self.assertEqual(splits, ["first", "second"])
        ps.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
