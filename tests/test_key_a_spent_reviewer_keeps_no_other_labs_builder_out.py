"""A spent reviewer of another lab keeps no other lab's builder out of an executor's pick.

The owner, 18 Nov 2026: "Reviewer and executor should come from different labs. I want this
to be the case if chosen models allow it."; 22 Nov: "Own lab reviews when spent".
acme-one (subscription) and gamma-one (payg, another lab) build; acme-two (acme-one's lab)
and beta-one (a third lab) review, with no lineup stored so each provider is a lab.  With
beta-one's window spent, gamma-one builds and acme-two reviews rather than acme-one building
on its own lab's review.  With acme-two spent too, no marked reviewer of another lab than
either builder has usage left, and the pick is as on main: an automatic launch parks for a
reviewer and a launch naming acme-two still builds on gamma-one.  Black-box, staged as
tests/test_key_a_build_is_handed_only_to_an_executor_another_lab_reviews.py stages a payg
provider and a spent window.
"""

import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from test_key_a_review_waits_for_another_provider import launch
from test_key_writer_reviews_only_without_room import (HOURS, launched, meter, record, roles,
                                                       staged)

MODELS = {
    "acme-one": {"harness": "claude", "model": "acme-one-1", "provider": "acme"},
    "acme-two": {"harness": "claude", "model": "acme-two-1", "provider": "acme"},
    "beta-one": {"harness": "codex", "model": "beta-one-1", "provider": "beta"},
    "gamma-one": {"harness": "opencode", "model": "gamma-one-1", "provider": "gamma",
                  "mode": "payg"},
}
WORKERS = ["acme-one", "gamma-one"]
REVIEWERS = ["acme-two", "beta-one"]


class SpentReviewerOfAnotherLab(unittest.TestCase):
    """acme-one (sub) and gamma-one (payg) build; acme-two and beta-one review, beta-one spent."""

    @classmethod
    def setUpClass(cls):
        week = time.time() + 86400
        staged(cls, MODELS, REVIEWERS,
               {"claude": [meter(10, week)],
                "codex": [meter(100, time.time() + 3600, HOURS), meter(10, week)],
                "opencode": [meter(10, week)]},
               workers=WORKERS, claude="work", codex="pass", opencode="work")
        launch(cls)

    def test_gamma_one_builds_and_acme_two_reviews(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual(launched(self.done), ("gamma-one", "acme-two"))
        self.assertEqual(roles(self.fakes["opencode"]), ["executor"])
        self.assertEqual(roles(self.fakes["claude"]), ["reviewer"])
        self.assertEqual(roles(self.fakes["codex"]), [])
        self.assertEqual((self.state["executor"], self.state["review"]["reviewer"]),
                         ("gamma-one", "acme-two"))
        self.assertEqual((self.state["state"], self.state["verdict"]), ("pass", "PASS"))


class NoReviewerWithUsageOfAnotherLab(unittest.TestCase):
    """Same marks, with acme-two spent too via its own cap so acme-one still has usage."""

    @classmethod
    def setUpClass(cls):
        over, week = time.time() + 3600, time.time() + 86400
        scoped = {**meter(100, over, HOURS), "name": "weekly_scoped", "scope": "acme-two"}
        home = staged(cls, MODELS, REVIEWERS,
                      {"claude": [meter(10, week), scoped],
                       "codex": [meter(100, over, HOURS), meter(10, week)],
                       "opencode": [meter(10, week)]},
                      workers=WORKERS, claude="work", codex="pass", opencode="work")
        cls.auto = home.ak("run", str(taskfile.write(home, cls.rig.path, "Auto pick")),
                           "--no-merge", timeout=300)
        cls.auto_dir = taskfile.only_run(home)
        cls.auto_state = record(cls.auto_dir)
        cls.auto_roles = {name: roles(fake) for name, fake in cls.fakes.items()}
        cls.named = home.ak("run", str(taskfile.write(home, cls.rig.path, "Named review")),
                            "--no-merge", "--review", "acme-two", timeout=300)
        cls.named_dir, = set(taskfile.runs(home)) - {cls.auto_dir}
        cls.named_state = record(cls.named_dir)

    def test_automatic_launch_parks_for_a_reviewer_as_on_main(self):
        self.assertNotEqual(self.auto.code, 0)
        self.assertEqual(self.auto_state.get("state"), "exhausted")
        self.assertTrue(self.auto_state.get("quota_dry"))
        self.assertEqual(self.auto_roles, {"claude": [], "codex": [], "opencode": []})

    def test_named_spent_reviewer_still_picks_another_labs_builder_as_on_main(self):
        self.assertEqual(self.named.code, 0, self.named.out + self.named.err)
        self.assertEqual(launched(self.named), ("gamma-one", "acme-two"))
        self.assertEqual(roles(self.fakes["opencode"]), ["executor"])
        self.assertEqual(roles(self.fakes["claude"]), ["reviewer"])
        self.assertEqual(roles(self.fakes["codex"]), [])
        self.assertEqual((self.named_state["executor"], self.named_state["review"]["reviewer"]),
                         ("gamma-one", "acme-two"))
        self.assertEqual((self.named_state["state"], self.named_state["verdict"]),
                         ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
