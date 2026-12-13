"""The builder enters its lab's reviewer draw on equal terms. The owner, 13 Dec 2026,
on the builder's own model beside another of its lab, said "Draw 50/50".
"""

import json
import unittest

from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE, launched

MODELS = {"nova-2": "claude", "nova-1": "claude", "bolt": "codex"}
# Both draws put bolt last.
DRAWS = (("20261213-0902", "nova-2"), ("20261213-0900", "nova-1"))


class ReviewerDraw(unittest.TestCase):
    def test_another_lab_first_then_the_draw_within_the_builders_lab(self):
        for draw, first in DRAWS:
            for reviewers, expected in ((["nova-2", "nova-1"], first), (list(MODELS), "bolt")):
                with self.subTest(draw=draw, reviewers=reviewers), Home() as home:
                    home.env.update(OFFLINE)
                    rig = Rig(home, "widgets")
                    akconfig.write(home, MODELS, workers=["nova-2"], reviewers=reviewers)
                    fakes = fakeadapter.install(home, claude="work", codex="pass")
                    for fake in fakes.values():
                        fake.answer("usage", json.dumps(meters(10, "weekly")))
                    task = taskfile.write(home, rig.path)
                    done = home.ak("run", str(task), "--no-merge",
                                   env={"AK_PICK_DRAW": draw}, timeout=300)
                    self.assertEqual(done.code, 0, done.out + done.err)
                    turns = [turn["argv"][0] for fake in fakes.values() for turn in fake.runs()
                             if turn["role"] == "reviewer"]
                    self.assertEqual(turns, [expected])
                    self.assertEqual(launched(done), ("nova-2", expected))


if __name__ == "__main__":
    unittest.main()
