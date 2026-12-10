"""Two models of one maker are one lab, whichever provider runs them: the reviewer is of another
lab than the writer's where one is marked (the owner, 18 Nov 2026).  A model's lab is the maker
its family's manifest names; a model whose id opens with no family word is of its provider's
(tests/test_key_an_unlisted_model_is_of_its_familys_lab.py).

nova, Claude's (`Anthropic`), builds on claude's provider.  Two reviewers have room: dart,
another model of Claude's on codex's provider, listed first, and bolt, GPT's (`OpenAI`), on
nova's provider.  With ids that open with no family word, each provider is a lab and dart
reviews.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, with harnesses from fakeadapter.py whose meters the test sets, on the
bare origin of gitrig.py.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE, launched, record, roles

BY_FAMILY = {"nova": {"harness": "claude", "model": "claude-nova-2"},
             "dart": {"harness": "codex", "model": "claude-dart-2"},
             "bolt": {"harness": "claude", "model": "gpt-bolt-3"}}
BY_PROVIDER = {"nova": {"harness": "claude", "model": "acme-nova-2"},
               "dart": {"harness": "codex", "model": "acme-dart-2"},
               "bolt": {"harness": "claude", "model": "bolt-3"}}


def reviewed(case, models):
    """Run one task nova builds and dart or bolt reviews."""
    case.home = home = Home()
    case.addClassCleanup(home.close)
    home.env.update(OFFLINE)
    rig = Rig(home, "widgets")
    akconfig.write(home, models, workers=["nova"], reviewers=["dart", "bolt"])
    case.fakes = fakeadapter.install(home, claude="work", codex="pass")
    case.fakes["claude"].answer("usage", json.dumps(meters(60, "weekly")))
    case.fakes["codex"].answer("usage", json.dumps(meters(10, "weekly")))
    case.done = home.ak("run", str(taskfile.write(home, rig.path)), "--no-merge", timeout=300)
    case.state = record(taskfile.only_run(home))


class AnotherMakersModelReviews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reviewed(cls, BY_FAMILY)

    def test_the_other_makers_model_on_the_writers_provider_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("nova", "bolt"))
        self.assertEqual(roles(self.fakes["claude"]), ["executor", "reviewer"])
        self.assertEqual(roles(self.fakes["codex"]), [])
        self.assertEqual(self.state["review"]["reviewer"], "bolt")


class WithoutAFamilyTheProviderIsTheLab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reviewed(cls, BY_PROVIDER)

    def test_the_model_on_another_provider_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("nova", "dart"))
        self.assertEqual(roles(self.fakes["claude"]), ["executor"])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer"])
        self.assertEqual(self.state["review"]["reviewer"], "dart")


if __name__ == "__main__":
    unittest.main()
