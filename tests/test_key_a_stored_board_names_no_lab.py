"""A stored board's lineup names no model's lab (the owner, 24 Nov 2026: "I actually dont want
that we assess our decision on benchmark data at all").  A model's lab comes from the manifests
alone: its family word's manifest maker, else its provider.

nova, Claude's (`Anthropic`), builds on claude's provider.  Two reviewers have room: bolt, on
claude's provider with no family word (`anthropic`), listed first, and dart, GPT's (`OpenAI`) on
codex's provider.  `state/matrix.json`, as an earlier build stored it, names nova under maker
`OpenAI`.  dart still reviews, and claude runs no reviewer turn.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on the
fixtures of tests/test_key_a_lab_is_a_models_maker.py.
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

MODELS = {"nova": {"harness": "claude", "model": "claude-nova-2"},
          "bolt": {"harness": "claude", "model": "bolt-3"},
          "dart": {"harness": "codex", "model": "gpt-dart-2"}}
STORED = {"matrix": {"lineup": [
    {"release": "claude-nova-2", "name": "Nova 2", "board_name": "Claude Nova 2",
     "maker": "OpenAI", "effort": "high", "values": {},
     "yours": [{"harness": "claude", "model": "claude-nova-2"}]}]}}


class AStoredBoardNamesNoLab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        rig = Rig(home, "widgets")
        akconfig.write(home, MODELS, workers=["nova"], reviewers=["bolt", "dart"])
        home.write(".agentkit/state/matrix.json", STORED)
        cls.fakes = fakeadapter.install(home, claude="work", codex="pass")
        cls.fakes["claude"].answer("usage", json.dumps(meters(10, "weekly")))
        cls.fakes["codex"].answer("usage", json.dumps(meters(60, "weekly")))
        cls.done = home.ak("run", str(taskfile.write(home, rig.path)), "--no-merge", timeout=300)
        cls.state = record(taskfile.only_run(home))

    def test_the_manifest_lab_decides_the_reviewer_over_the_stored_board(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("nova", "dart"))
        self.assertEqual(roles(self.fakes["claude"]), ["executor"])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer"])
        self.assertEqual(self.state["review"]["reviewer"], "dart")


if __name__ == "__main__":
    unittest.main()
