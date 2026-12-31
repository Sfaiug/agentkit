"""A run parked for its review resumes onto a reviewer of its writer's lab while every marked
reviewer of another lab is spent: with no lineup stored, as here, each provider is a lab.

The owner, 22 Nov 2026: "Own lab reviews when spent".  opus alone builds; opus and astra, on
another provider, review.  After the build both windows are spent, so the run parks for its
review.  opus's window resets first: with astra's still spent, the tick resumes the run and opus
reviews.  Black-box, staged as tests/test_key_writer_reviews_only_without_room.py stages it.  A
shortage ends as a meter does: its window resets.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import fakeadapter, taskfile
from fixtures.akbin import boxable
from fixtures.clock import WallClock
from test_key_writer_reviews_only_without_room import SHORTAGE, meter, record, roles, staged, until_true


def park(case, reviewers):
    """The builder spends its five hours and the reviewer refuses until well after the reset."""
    now = time.time()
    windows = {"five_hour": {"utilization": 1, "resetsAt": int(now + SHORTAGE)},
               "seven_day": {"utilization": .1, "resetsAt": int(now + 86400)}}
    spent = json.dumps({"type": "rate_limit_event",
                        "rate_limit_info": {"unifiedWindows": windows}}) + "\n"
    refused = {"final": "You have hit your usage limit. Try again at {in 3600}.", "exit": 1}
    week = [meter(10, now + 86400)]
    home = staged(case, ["opus", "astra"], reviewers, {"claude": week, "codex": week},
                  claude=[{**fakeadapter.WORK, "events": spent}, "pass"], codex=refused)
    case.ran = home.ak("run", str(taskfile.write(home, case.rig.path)), "--no-merge", timeout=300)
    case.run_dir = taskfile.only_run(home)
    case.parked = record(case.run_dir)
    return home


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class ParkedReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = park(cls, ["opus", "astra"])
        WallClock(home).advance(SHORTAGE + 1)
        cls.ticked = home.tick()
        until_true(lambda: record(cls.run_dir).get("state") not in ("exhausted", "queued",
                                                                    "running"), bound=300)
        cls.state = record(cls.run_dir)

    def test_both_windows_spent_after_the_build_park_it_for_its_review(self):
        self.assertEqual(self.ran.code, 1, self.ran.out + self.ran.err)
        self.assertEqual((self.parked["state"], self.parked["executor"]), ("exhausted", "opus"))

    def test_once_opus_s_window_resets_the_tick_resumes_it_and_opus_reviews(self):
        self.assertEqual(self.ticked.code, 0, self.ticked.out + self.ticked.err)
        self.assertIn(f"resumed {self.run_dir.name}: reviewer opus eligible again",
                      self.ticked.out.splitlines())
        self.assertEqual(roles(self.fakes["claude"]), ["executor", "reviewer"])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer"])
        self.assertEqual(self.state["review"]["reviewer"], "opus")
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
