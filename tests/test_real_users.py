"""A scratch workspace with real users gives the hidden-feature rule to its reviewer alone."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.rounds import ScriptedRuns
from agentkit import gitcall, notify, record, run, turns, worker

RULE = f"{worker.GATE}\n{worker.REAL_USERS}"
FAIL = "VERDICT: FAIL\n\n## Findings\n- deliverable:1 - fixture - why it matters\n"
PASS = "VERDICT: PASS\n\n## Findings\n- none\n"


class RealUsers(ScriptedRuns):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(notify, "shaped", return_value=0))
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def execute(self, deliverable):
        if self.front is not None:
            deliverable.with_name("AGENTS.md").write_text(self.front)
        super().execute(deliverable)

    def launch(self, front, first_review=FAIL):
        self.front = front
        self.turns.clear()
        self.reviews(first_review, PASS)
        task = self.root / "task.md"
        task.write_text("---\nrepo: none\n---\n# Users fixture\n\n"
                        "## Done when\n```bash\ntest -f deliverable\n```\n")
        before = set(record.run_dirs())
        code = run.main([str(task), "--exec", self.executor, "--review", self.reviewer])
        directory = (set(record.run_dirs()) - before).pop()
        self.assertEqual(code, 0, (directory / "log.txt").read_text())
        reviews = [call["prompt"] for call in self.calls("reviewer")]
        others = [call["prompt"] for call in self.calls("executor")]
        self.assertEqual(len(reviews), 2, self.turns)
        if first_review == FAIL:
            self.assertTrue(any(p.startswith("You are the executor, continuing") for p in others))
        return reviews, others, directory.name

    def test_front_matter_says_real_none_or_nothing(self):
        cases = {"---\nusers: real\ntests: python3 -m unittest\n---\n# Repo\n": "real",
                 "---\ntests: python3 -m unittest\nusers: none\n---\n# Repo\n": "none",
                 "---\nusers: real # production users\n---\n# Repo\n": "real",
                 "---\nusers: \"real\"\n---\n# Repo\n": "real",
                 "---\nusers: 'real'\n---\n# Repo\n": "real",
                 "---\nusers: \"none\"  # a hobby\n---\n# Repo\n": "none",
                 "---\nusers: # not asked yet\n---\n# Repo\n": None,
                 "---\ntests: python3 -m unittest\n---\n# Repo\n": None,
                 "# Repo\n\nusers: real in the body is not front matter\n": None,
                 None: None}
        for text, want in cases.items():
            with self.subTest(text=text):
                checkout = Path(tempfile.mkdtemp(dir=self.root))
                if text is not None:
                    (checkout / "AGENTS.md").write_text(text)
                self.assertEqual(worker.users_declared(checkout), want)
        # the `tests:` command is a shell line, quotes and `#` included, and stays as written
        (checkout / "AGENTS.md").write_text(
            "---\nusers: 'real'\ntests: bash -c 'make check' # all of it\n---\n")
        self.assertEqual(gitcall.declared(checkout, "tests"), "bash -c 'make check' # all of it")

    def test_a_real_users_reviewer_holds_the_hidden_feature_rule(self):
        for front in ("---\nusers: real\n---\n# Repo\n",
                      "---\nusers: \"real\"  # production users\n---\n# Repo\n"):
            with self.subTest(front=front):
                reviews, others, _ = self.launch(front)
                for prompt in reviews:
                    self.assertEqual(prompt.count(worker.REAL_USERS), 1)
                    self.assertIn(RULE, prompt)
                for prompt in others:
                    self.assertNotIn(worker.REAL_USERS, prompt)

    def test_a_none_or_unasked_repository_s_reviewer_is_not_given_the_rule(self):
        for front in ("---\nusers: none\n---\n# Repo\n", "# Repo\n", None):
            with self.subTest(front=front):
                reviews, others, _ = self.launch(front)
                for prompt in reviews + others:
                    self.assertNotIn(worker.REAL_USERS, prompt)
                for prompt in reviews:
                    self.assertIn(worker.GATE, prompt)

    def test_a_follow_up_review_in_a_new_conversation_still_holds_the_rule(self):
        # Without a session the follow-up starts a new conversation, even after a background signal.
        for stderr in ("", "Background tasks still running\n"):
            with self.subTest(stderr=stderr):
                silent = {"text": "Still looking.", "session": "", "stderr": stderr}
                reviews, _, _ = self.launch("---\nusers: real\n---\n# Repo\n", silent)
                self.assertEqual(self.calls("reviewer")[1]["session"], [])
                self.assertTrue(reviews[1].endswith(f"\n\n{turns.NO_VERDICT_ASK}"), reviews[1][-300:])
                self.assertNotIn("# Users fixture", reviews[1])
                for prompt in reviews:
                    self.assertIn(RULE, prompt)

    def test_executor_and_fixer_prompts_are_the_same_whatever_users_says(self):
        seen = {}
        for users in ("real", "none"):
            _, others, run_id = self.launch(f"---\nusers: {users}\n---\n# Repo\n")
            seen[users] = [prompt.replace(run_id, "<run>") for prompt in others]
        self.assertEqual(len(seen["real"]), 2)
        self.assertEqual(seen["real"], seen["none"])

    def test_the_rulebook_holds_the_planning_line(self):
        rulebook = (REPO / "orchestrator.md").read_text()
        sections = dict(re.findall(r"(?ms)^## (.+?)\n(.*?)(?=^## |\Z)", rulebook))
        for section, words in (
                ("Decide and delegate", '"New feature: it stays hidden until you switch it on"'),
                ("Decide and delegate", "a `features:` command"),
                ("Decide and delegate", '"you_switchable","everyone_since"')):
            with self.subTest(words=words):
                self.assertIn(words, sections[section])


if __name__ == "__main__":
    unittest.main(verbosity=2)
