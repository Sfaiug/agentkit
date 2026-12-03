"""A landing re-review receives the changed diff even when the prior review wrote no final.md.

When a reviewer closes round one with `ak hand-in done` and leaves no `final.md`, a later
landing fix's re-review by that same reviewer must receive the updated diff rather than the
host-interrupted continuation prompt.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on a
project from gitrig.py, with scripted harnesses from fakeadapter.py.
"""

import json
import sys
import threading
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from test_key_writer_reviews_only_without_room import OFFLINE, meter, record, until_true

DAY = 86400
MODELS = {
    "alpha": {"harness": "claude", "model": "alpha", "provider": "prov-a"},
    "beta": {"harness": "codex", "model": "beta", "provider": "prov-b"},
}


class LandingReReviewReceivesChangedDiff(unittest.TestCase):
    def test_landing_re_review_after_done_without_final_md_gets_the_landing_diff(self):
        home = Home()
        self.addCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: test ! -f bad.txt\n---\n# widgets\n",
        })
        akconfig.write(home, MODELS, workers=["alpha"], reviewers=["beta"])
        work = {**fakeadapter.WORK,
                "write": {"retry.txt": "hello\n", "api.py": "value = 1\n", "bad.txt": "stale\n"},
                "commit": "add api.py"}
        review = {"final": "Handed in.", "hand_in": [["done"]],
                  "events": '{"type": "complete"}\n'}
        fakes = fakeadapter.install(home, claude=work, codex=review)
        now = time.time()
        for harness in ("claude", "codex"):
            fakes[harness].answer("usage", json.dumps({
                "meters": [meter(10, now + DAY)], "error": None}))
        GitHub(home).grant(rig.slug, "WRITE")
        fixing = fakes["claude"].dir / "fixing"
        go = fakes["claude"].dir / "go"
        fix = {"sh": f"touch {fixing}; until [ -f {go} ]; do sleep 0.05; done; git rm -q bad.txt",
               "write": {"api.py": "value = 2\n"},
               "commit": "landing fix", "final": "## Summary\nfixed landing check",
               "hand_in": [["done"]]}
        fakes["claude"].behave(work, fix)
        task = taskfile.write(home, rig.path)
        result = []
        proc = threading.Thread(target=lambda: result.append(home.ak("run", str(task), timeout=180)))
        proc.start()
        try:
            until_true(fixing.exists, bound=60)
            run_dir = taskfile.only_run(home)
            # Close round one's review as a harness that handed in `done` with no final.md does.
            (run_dir / "round-1/reviewer/final.md").unlink()
            go.touch()
            proc.join(timeout=180)
        finally:
            go.touch()
            proc.join(timeout=30)

        self.assertEqual(len(result), 1, "ak run did not finish")
        done = result[0]
        self.assertEqual(done.code, 0, done.out + done.err)
        codex_runs = fakes["codex"].runs()
        self.assertEqual(len(codex_runs), 2, codex_runs)
        self.assertEqual([(r["role"], r["argv"][5:]) for r in codex_runs],
                         [("reviewer", []), ("reviewer", ["sid-codex-1"])])
        prompt = Path(codex_runs[1]["argv"][3]).read_text()
        self.assertIn("+value = 2", prompt)
        self.assertNotIn("Continue this turn and finish it", prompt)
        state = record(run_dir)
        self.assertEqual((state["state"], state["verdict"], state.get("merged")),
                         ("pass", "PASS", True))
        self.assertIsNone(state.get("resume_notice"))


if __name__ == "__main__":
    unittest.main()
