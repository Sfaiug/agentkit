"""A helper turn whose collection hits a short write leaves its existing hand-in channel intact.

Black-box: `AK_BIN` runs a task with the helper marked for turns and a soft file-size cap on the
host (while the fake remote ssh lifts its soft cap, as a separate machine would).  The first
reviewer hands in a finding and hits its usage limit; its replacement (`codex`, whose turns run on
the helper) starts with that finding already on disk, then leaves a helper hand-in file past the
host's cap.  Collection fails without truncating the existing channel or leaving a staging file
behind, and the retry closes with the carried finding preserved.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, akmachine, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig

FINDING = ["finding", "retry.txt:1", "fixture defect", "the fixture says so",
           "--run", "test ! -f retry.txt"]
SPENT = {"final": "You have hit your usage limit.", "stderr": "You have hit your usage limit.",
         "exit": 1}


class AShortHelperCollectionKeepsTheHandInChannel(unittest.TestCase):
    def test_short_write_during_helper_collection_preserves_existing_finding(self):
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: true\n---\n# widgets\n",
            "tools/helper/Containerfile": "FROM docker.io/library/alpine:3.20\n"})
        akconfig.write(home, ["opus", "spark", "astra"], workers=["opus"],
                       reviewers=["spark", "astra"],
                       settings={"suite_helper": "acme-linux"},
                       extra='[machines.acme-linux]\nwork = ["turns", "tests"]\n')
        machine = akmachine.install(home, cpus=4)
        # A real remote machine does not inherit this host's soft file-size cap.
        ssh = home.bin / "ssh"
        ssh.write_text(ssh.read_text().replace("exec env -i ", "ulimit -Sf unlimited\nexec env -i "))
        for harness, version in (("claude", "1.2.3"), ("codex", "4.5.6")):
            home.fake(harness, f"#!/bin/sh\necho {version}\n")
            place = machine / "home/.agentkit-helper/harness" / harness / version
            place.mkdir(parents=True)
            (place / harness).touch(0o755)
        entered = home.root / "adapters/entered"
        # Append a 17 MiB valid hand-in record on the helper, past the host's 16 MiB cap (which
        # leaves ample room for ak's own ~5.5 MiB helper parcel, git bundles and run state).
        oversized = (
            f'echo "${{container:-here}}" >>"{entered}"; '
            'python3 -c \'import json, os; '
            'open(os.environ["AK_HAND_IN"], "a").write('
            'json.dumps({"kind": "finding", "path": "retry.txt", "line": 1, '
            '"what": "large defect", "why": "x" * (17 * 1024 * 1024), '
            '"evidence": {"quote": "retry"}}) + "\\n" + json.dumps({"kind": "done"}) + "\\n")\''
        )
        fakeadapter.install(
            home, claude="work", muse={**SPENT, "hand_in": [FINDING]},
            codex=[{"sh": oversized, "final": "Handed in."}, "pass"])
        task = taskfile.write(home, rig.path, "Add retry file", front={"rounds": 1})
        # 16384 * 1024 = 16 MiB in bash: above the helper parcel tar, below the 17 MiB channel.
        done = home.run(
            "bash", "-c", 'trap "" XFSZ; ulimit -Sf 16384; exec "$@"', "bash",
            home.program, "run", str(task), "--exec", "opus", "--review", "spark", "--no-merge",
            env={"AK_HOST_READINGS": akmachine.CROWDED}, timeout=300)
        run_dir = taskfile.only_run(home)
        state = json.loads((run_dir / "run.json").read_text())
        self.assertEqual((done.code, state["verdict"], state["reviewer"]),
                         (1, "FAIL", "astra"), done.out + done.err)
        self.assertEqual(entered.read_text().splitlines(), ["docker"])
        first = run_dir / "round-1/reviewer-astra"
        rows = [json.loads(line) for line in (first / "hand-in.jsonl").read_text().splitlines()]
        self.assertEqual([row["kind"] for row in rows], ["turn", "finding"])
        self.assertEqual(rows[1]["what"], "fixture defect")
        self.assertEqual([p.name for p in first.iterdir() if p.name.startswith(".")], [])
        self.assertEqual([row["what"] for row in state["review_records"]
                          if row["kind"] == "finding"], ["fixture defect"])


if __name__ == "__main__":
    unittest.main()
