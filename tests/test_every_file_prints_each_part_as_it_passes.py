"""tests/every_file.py prints the line of each part a file times as passed while the rest of its
run goes on, and each once, with its own seconds: a run of many parts is silent only while one
runs.

Offline: the real every_file.py runs a checkout of a stand-in with two parts measured short enough
to share one run; the second waits on a FIFO the test writes to only once it has read the first
one's line.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
import every_file
from agentkit import suite_times

FILE, PARTS = "tests/test_acme.py", ("acme", "widget")
IDS = [f"{FILE}::{part}" for part in PARTS]
# Times acme as passed, then waits to read a byte from the FIFO ACME_GATE names before widget.
STAND_IN = '''import json, os
times = {}
for part in ("acme", "widget"):
    if part == "widget":
        open(os.environ["ACME_GATE"]).read(1)
    times[part] = 1.5
    open(os.environ["PART_TIMES"], "w").write(json.dumps(times))
print("TESTS_RUN=2")
'''
# Only bounds a run that never prints the first line, as every_file.py did before: it then fails.
DEADLINE = 300


class EveryFilePrintsEachPartAsItPasses(unittest.TestCase):
    def test_the_first_parts_line_prints_while_the_second_runs(self):
        sandbox = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-each-part-", dir=REPO)))
        root = sandbox / "acme"
        (root / "tests").mkdir(parents=True)
        (root / FILE).write_text(STAND_IN)
        (sandbox / "only").write_text("".join(f"{test}\n" for test in IDS))
        (sandbox / "times").write_text(json.dumps(dict.fromkeys(IDS, 1)))
        os.mkfifo(sandbox / "gate")
        # Held open for reading and writing, the FIFO keeps what the test writes until the second
        # part reads it, whenever that part opens it: it goes by that, never by timing.
        gate = os.open(sandbox / "gate", os.O_RDWR)
        self.addCleanup(os.close, gate)
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        proc = self.enterContext(subprocess.Popen(
            [sys.executable, REPO / "tests/every_file.py", root],
            env=dict(kept, ACME_GATE=str(sandbox / "gate"), AK_ONLY=str(sandbox / "only"),
                     AK_TIMES=str(sandbox / "times"), AK_CGROUP_FILE=str(sandbox / "no-cgroup"),
                     AK_HOST_READINGS='{"cpu_pressure": 0, "free_mb": 4096}'),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        lines, first = [], threading.Event()

        def read():
            for line in proc.stdout:
                lines.append(line)
                if (found := suite_times.PASSED.match(line)) and found[1] == IDS[0]:
                    first.set()

        reader = threading.Thread(target=read)
        reader.start()
        printed = first.wait(DEADLINE)
        os.write(gate, b"\n")
        reader.join()
        out = "".join(lines)
        self.assertEqual(proc.wait(), 0, out)
        self.assertTrue(printed, f"the first part's line waited for the second part:\n{out}")
        # In one run: in two, the first's line would print as its own run ended.
        self.assertIn(f"{every_file.pass_line(FILE, PARTS, 0)}\n", lines)
        self.assertEqual([found[1] for line in lines if (found := suite_times.PASSED.match(line))],
                         IDS)


if __name__ == "__main__":
    unittest.main()
