"""A handed-over turn that a resume restarts gets its round's prompt.

Round one fails review.  In round two nova is refused, vale takes the turn over under
`executor-vale` and is cut off before it answers, leaving no session to resume.  The resume
starts that turn fresh as the round's own: it is told the reviewer's findings to fix, never that
done-when commands failed.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
"""

import json
import os
import signal
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_a_replacement_builder_keeps_an_independent_reviewer import FIX
from test_key_a_resumed_self_review_weighs_earlier_writers import DRAW, MODELS, wait_for
from test_key_a_review_waits_for_another_provider import refused
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE


class AHandedOverTurnRestartsOnItsRoundsPrompt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets")
        akconfig.write(home, MODELS, workers=["bolt", "reef", "vale", "nova"],
                       reviewers=["seat", "bolt", "vale"])
        marker = home.root / "adapters" / "interrupt"
        # bolt's and reef's labs are spent: nova builds round one and vale reviews it; nova is
        # refused in round two and vale, taking the turn over, is cut off before it answers.
        cls.fakes = fakeadapter.install(home, claude=["work", refused(3600)], codex="pass",
                                        muse=FIX, opencode=["fail", {"sh": f"touch {marker}; sleep 60"}])
        for harness, used in (("claude", 10), ("opencode", 10), ("codex", 100), ("muse", 100)):
            cls.fakes[harness].answer("usage", json.dumps(meters(used, "weekly")))
        env = {"AK_PICK_DRAW": DRAW}
        task = taskfile.write(home, rig.path, done_when=("test -f .keep",))
        proc = home.spawn("run", str(task), "--no-merge", env=env)
        wait_for(marker, proc, home)
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        run_dir = taskfile.only_run(home)
        (run_dir / "round-2" / "executor-vale" / "session_id").unlink()
        cls.fakes["opencode"].behave(FIX, "pass")
        cls.done = home.ak("run", "resume", run_dir.name, env=env, timeout=300)

    def test_the_restarted_turn_is_told_the_findings(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        builder = next(run for run in self.fakes["opencode"].runs() if run["role"] != "reviewer")
        prompt = Path(builder["argv"][3]).read_text()
        self.assertIn("## Reviewer findings to fix", prompt)
        self.assertIn("retry.txt:1", prompt)
        self.assertIn("fixture defect", prompt)
        self.assertNotIn("done-when commands failed", prompt)


if __name__ == "__main__":
    unittest.main()
