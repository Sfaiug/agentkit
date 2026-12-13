"""A writer gives way only to an independent reviewer ahead of it in the current pick."""

import json
import unittest

from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from test_key_reviewer_other_provider_first import meters
from test_key_writer_reviews_only_without_room import OFFLINE, launched

# One family on two providers gives each model its own meter and login.
# Mark nova-1 first so only its low meter puts it behind the writer.
MODELS = {name: {"harness": harness, "provider": provider, "model": f"claude-{name}",
                 "effort": "high"}
          for name, harness, provider in (("nova-1", "codex", "beta"), ("nova-2", "claude", "acme"))}


class SelfReviewCases:
    """Also run at the start of run.review in test_self_review_last.py's sandbox."""

    def test_only_the_other_reviewer_runs_low(self):
        self.assertEqual(self.first_reviewer(40, 99), "nova-2")

    def test_both_have_room(self):
        self.assertEqual(self.first_reviewer(40, 40), "nova-1")

    def test_both_run_low(self):
        self.assertEqual(self.first_reviewer(99, 99), "nova-1")

    def test_the_writer_is_spent(self):
        self.assertEqual(self.first_reviewer(100, 99), "nova-1")

    def test_the_writers_harness_cannot_run(self):
        self.assertEqual(self.first_reviewer(40, 99, unavailable=True), "nova-1")


class SelfReview(SelfReviewCases, unittest.TestCase):
    def first_reviewer(self, writer_used, other_used, *, unavailable=False):
        with Home() as home:
            home.env.update(OFFLINE)
            akconfig.write(home, MODELS, workers=["nova-2"], reviewers=list(MODELS))
            fakes = fakeadapter.install(home, claude="pass", codex="pass")
            for harness, used in (("claude", writer_used), ("codex", other_used)):
                fakes[harness].answer("usage", json.dumps(meters(used, "weekly")))
            if unavailable:
                # The builder streams a turn before signing out, so only review loses its login.
                answers = fakes["claude"].dir / "claude.answers"
                signed_out = {**json.loads(answers.read_text()), "auth": ["signed out", 1]}
                fakes["claude"].behave({**fakeadapter.PASS, "events": "{}\n",
                                        "write": {str(answers): json.dumps(signed_out)}})
            task = taskfile.write(home, "none", done_when=("true",))
            done = home.ak("run", str(task), "--exec", "nova-2", "--review", "nova-2", timeout=300)
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertEqual(launched(done), ("nova-2", "nova-2"))
            reviewer, = [turn["argv"][0] for fake in fakes.values() for turn in fake.runs()
                         if turn["role"] == "reviewer"]
            return reviewer.removeprefix("claude-")


if __name__ == "__main__":
    unittest.main()
