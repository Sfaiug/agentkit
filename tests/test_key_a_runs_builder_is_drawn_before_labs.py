"""Opus and astra build. Fable, of opus's lab, reviews whichever builder the run draws."""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from test_key_a_run_draws_its_executor_and_reviewer import DRAWS, MARKED
from test_key_writer_reviews_only_without_room import meter, record, staged


class BuilderDrawnBeforeLabs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        week = meter(10, time.time() + 86400)
        staged(cls, [*MARKED, "fable"], ["fable"],
               {"claude": [{**week, "name": "weekly_all"}, {**week, "name": "weekly_scoped"}],
                "codex": [week]},
               workers=MARKED, claude="work", codex="work")

    def test_each_drawn_builder_builds_with_the_marked_reviewer(self):
        seen = set()
        for draw in DRAWS:
            env = {"AK_PICK_DRAW": draw}
            usage = self.home.ak("usage", "--json", env=env)
            self.assertEqual(usage.code, 0, usage.out + usage.err)
            first = json.loads(usage.out)["pick_order"][0]
            if first in seen:
                continue
            seen.add(first)
            with self.subTest(draw=draw, first=first):
                before = set(taskfile.runs(self.home))
                task = taskfile.write(self.home, self.rig.path, f"Add retry file with {first}")
                done = self.home.ak("run", str(task), "--no-merge", env=env, timeout=300)
                self.assertEqual(done.code, 0, done.out + done.err)
                run_dir, = set(taskfile.runs(self.home)) - before
                state = record(run_dir)
                self.assertEqual((state["executor"], state["review"]["reviewer"]), (first, "fable"))
            if seen == set(MARKED):
                break
        self.assertEqual(seen, set(MARKED))


if __name__ == "__main__":
    unittest.main()
