"""The reviewer of a replacement builder is picked beside every model that built before it.

Nova builds, bolt fails the review, and nova's next turn is refused. Reef is next in the
builder draw. Dart is first in the reviewer draw but shares nova's lab, so bolt reviews reef.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_a_review_waits_for_another_provider import refused
from test_key_an_unlisted_model_is_of_its_familys_lab import MODELS
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE, launched, record, roles

# Executors draw nova, reef, bolt. Reviewers draw dart, bolt.
DRAW = "20261128-1002"
# what bolt's finding asks (fakeadapter.FAIL): retry.txt gone
FIX = {"sh": "git rm -q retry.txt", "commit": "remove retry.txt",
       "final": "## Summary\nremoved retry.txt", "hand_in": [["done"]]}


class ARefusedBuilderIsReplacedBesideItsWork(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets")
        akconfig.write(home, {**MODELS, "reef": {"harness": "muse", "model": "reef-1"}},
                       workers=["nova", "bolt", "reef"], reviewers=["dart", "bolt"])
        cls.fakes = fakeadapter.install(home, claude=["work", refused(3600)],
                                        codex=["fail", "pass"], muse=FIX, opencode="pass")
        for fake in cls.fakes.values():
            fake.answer("usage", json.dumps(meters(10, "weekly")))
        task = taskfile.write(home, rig.path, done_when=("test -f .keep",))
        cls.done = home.ak("run", str(task), "--no-merge",
                           env={"AK_PICK_DRAW": DRAW}, timeout=300)
        cls.state = record(taskfile.only_run(home))

    def test_reef_takes_the_build_over_and_bolt_reviews_it(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("nova", "bolt"))
        self.assertEqual([(move["from"], move["to"]) for move in self.state["executor_history"]],
                         [("nova", "reef")])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("reef", "bolt"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))
        # nova's fix turn is the one refused, and reef's the one that fixes
        self.assertEqual(roles(self.fakes["claude"]), ["executor", "fixer"])
        self.assertEqual(roles(self.fakes["muse"]), ["fixer"])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer", "reviewer"])
        self.assertEqual(roles(self.fakes["opencode"]), [])


if __name__ == "__main__":
    unittest.main()
