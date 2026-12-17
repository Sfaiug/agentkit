"""An ordinary repository task shares its recorded plan outcome as context across worker roles."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from agentkit import plan, prompts
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from fixtures.hookdrive import conversation

CHECK = "test -f export.txt"
SIBLING_CHECK = "test -f webhook.txt"
OUTCOME = "Customers receive monthly invoice exports."
SIBLING_OUTCOME = "Admins audit webhook retries."
DONE_OUTCOME = "Legacy billing export retired."
CONVO = "Owner secret chat about Q4 pricing."
SIBLING_TASK = "Sibling task body about webhook retries."
TASK_LINE = "Write export.txt with the formatted payload."
HEADING = "## Plan outcome (context)"


class SharedOutcome(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.rig = Rig(self.home, "acme")
        akconfig.write(self.home, ["opus", "astra"], workers=["opus"], reviewers=["astra"])
        self.fakes = fakeadapter.install(
            self.home,
            claude={**fakeadapter.WORK, "write": {"export.txt": "good\n"}},
            codex="pass",
        )
        self.seat = Seat(self.home, "fix-api", alive=False, cwd=self.rig.path,
                         record={"repo": str(self.rig.path), "reviewers": ["astra"]})
        self.home.write(conversation(self.home, self.seat), json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": CONVO}}) + "\n")
        self.home.write(
            f".agentkit/state/plan-{self.seat.name}.md",
            f"- [x] {DONE_OUTCOME} · check: `true` · acme · written 2026-11-01 08:00 · done 0123456789ab\n"
            f"- [ ] {OUTCOME} · check: `{CHECK}` · acme · written 2026-11-05 10:01\n"
            f"- [ ] {SIBLING_OUTCOME} · check: `{SIBLING_CHECK}` · acme · written 2026-11-05 10:02\n",
        )
        taskfile.write(self.home, self.rig.path, "Audit webhooks", goal=SIBLING_TASK,
                       done_when=(SIBLING_CHECK,))

    def ak(self, *args, seat=True):
        return self.home.ak(*args, cwd=self.rig.path, timeout=300,
                            env={"AGENTKIT_SESSION": self.seat.name if seat else None})

    def prompts_of(self, run_dir):
        return {str(path.parent.relative_to(run_dir)): path.read_text()
                for path in sorted(run_dir.glob("round-*/*/prompt.md"))}

    def assert_shared_outcome(self, prompt, stamp):
        self.assertEqual(prompt.count(HEADING), 1)
        self.assertEqual(prompt.count(OUTCOME), 1)
        self.assertIn("Context only", prompt)
        self.assertIn("saved task", prompt)
        self.assertNotIn("· written", prompt)
        self.assertNotIn(stamp, prompt)
        for leak in (DONE_OUTCOME, SIBLING_OUTCOME, SIBLING_CHECK, CONVO, SIBLING_TASK):
            self.assertNotIn(leak, prompt)

    def test_normal_task_shares_only_its_linked_outcome(self):
        task = taskfile.write(self.home, self.rig.path, "Write export", goal=TASK_LINE,
                              done_when=(CHECK,))
        done = self.ak("run", task, "--no-merge")
        self.assertEqual(done.code, 0, done.out + done.err)
        run_dir = taskfile.only_run(self.home)
        state = json.loads((run_dir / "run.json").read_text())
        self.assertEqual(state["plan_line"], f"{OUTCOME} · written 2026-11-05 10:01")
        self.assertNotIn(OUTCOME, (run_dir / "task.md").read_text())
        found = self.prompts_of(run_dir)
        self.assertEqual(sorted(found), ["round-1/executor", "round-1/reviewer"])
        self.assertEqual((self.fakes["claude"].n, self.fakes["codex"].n), (1, 1))
        for where, prompt in found.items():
            with self.subTest(where=where):
                self.assert_shared_outcome(prompt, "2026-11-05 10:01")

    def test_fix_round_shares_linked_outcome_and_saved_task_governs_citations(self):
        self.fakes["claude"].behave(
            {**fakeadapter.WORK, "write": {"export.txt": "bad\n"}, "commit": "draft export"},
            {**fakeadapter.WORK, "write": {"export.txt": "good\n"}, "commit": "fix export"},
        )
        self.fakes["codex"].behave(
            {"final": "Found defect.", "hand_in": [
                ["finding", "export.txt:1", "wrong payload", "fails export check",
                 "--run", "grep -qx good export.txt", "--requirement", TASK_LINE],
                ["done"],
            ]},
            "pass",
        )
        task = taskfile.write(self.home, self.rig.path, "Write export", goal=TASK_LINE,
                              done_when=(CHECK,), front={"rounds": 2})
        done = self.ak("run", task, "--no-merge")
        self.assertEqual(done.code, 0, done.out + done.err)
        run_dir = taskfile.only_run(self.home)
        state = json.loads((run_dir / "run.json").read_text())
        self.assertEqual(state["state"], "pass")
        found = self.prompts_of(run_dir)
        self.assertEqual(sorted(found), ["round-1/executor", "round-1/reviewer",
                                         "round-2/executor", "round-2/reviewer"])
        self.assertEqual((self.fakes["claude"].n, self.fakes["codex"].n), (2, 2))
        self.assertTrue(found["round-2/executor"].startswith("You are the executor, continuing"))
        self.assertIn("## Reviewer findings to fix", found["round-2/executor"])
        for where, prompt in found.items():
            with self.subTest(where=where):
                self.assert_shared_outcome(prompt, "2026-11-05 10:01")
        cited = prompts.cite(SimpleNamespace(run_dir=run_dir), [
            {"kind": "finding", "requirement": TASK_LINE},
            {"kind": "finding", "requirement": OUTCOME},
        ])
        self.assertEqual(cited[0]["cited"], "present")
        self.assertEqual(cited[1]["cited"], "no line of the task holds these exact characters")

    def test_verbatim_outcome_in_task_is_not_duplicated(self):
        task = taskfile.write(self.home, self.rig.path, "Write export",
                              goal=f"{OUTCOME}\n\n{TASK_LINE}", done_when=(CHECK,))
        done = self.ak("run", task, "--no-merge")
        self.assertEqual(done.code, 0, done.out + done.err)
        run_dir = taskfile.only_run(self.home)
        state = json.loads((run_dir / "run.json").read_text())
        self.assertEqual(state["plan_line"], f"{OUTCOME} · written 2026-11-05 10:01")
        found = self.prompts_of(run_dir)
        self.assertEqual(sorted(found), ["round-1/executor", "round-1/reviewer"])
        for where, prompt in found.items():
            with self.subTest(where=where):
                self.assertNotIn(HEADING, prompt)
                self.assertEqual(prompt.count(OUTCOME), 1)
                self.assertNotIn("· written", prompt)

    def test_unlinked_launch_and_pr_reviews_keep_existing_context(self):
        task = taskfile.write(self.home, self.rig.path, "Write export", goal=TASK_LINE,
                              done_when=(CHECK,))
        done = self.ak("run", task, "--no-merge", seat=False)
        self.assertEqual(done.code, 0, done.out + done.err)
        unlinked = taskfile.only_run(self.home)
        self.assertIsNone(json.loads((unlinked / "run.json").read_text()).get("plan_line"))
        for prompt in self.prompts_of(unlinked).values():
            self.assertNotIn(HEADING, prompt)
            self.assertNotIn(OUTCOME, prompt)

        gh = GitHub(self.home)
        self.rig.branch("own-pr", {"own.txt": "own\n"})
        own_url = gh.open_pr(self.rig, "own-pr", title="Own PR", body="Own PR body")
        done = self.ak("run", "--review-pr", own_url, "--no-merge")
        self.assertEqual(done.code, 0, done.out + done.err)
        own_dir = next(path for path in taskfile.runs(self.home) if path != unlinked)
        own_prompt = (own_dir / "round-1/reviewer/prompt.md").read_text()
        self.assertIn("## The plan this PR serves", own_prompt)
        self.assertIn(OUTCOME, own_prompt)
        self.assertIn(SIBLING_OUTCOME, own_prompt)
        self.assertNotIn(HEADING, own_prompt)

        self.rig.branch("ext-pr", {"ext.txt": "ext\n"})
        ext_url = gh.open_pr(self.rig, "ext-pr", title="External PR", body="External PR body",
                             author="bravo")
        done = self.ak("run", "--review-pr", ext_url, "--no-merge")
        self.assertEqual(done.code, 0, done.out + done.err)
        ext_dir = next(path for path in taskfile.runs(self.home) if path not in (unlinked, own_dir))
        ext_prompt = (ext_dir / "round-1/reviewer/prompt.md").read_text()
        self.assertIn("## The PR says\nExternal PR body", ext_prompt)
        self.assertNotIn("## The plan this PR serves", ext_prompt)
        self.assertNotIn(HEADING, ext_prompt)

    def test_linked_outcome_reads_only_receipt_and_skips_non_ordinary_tasks(self):
        self.assertEqual(plan.link_outcome(f"{OUTCOME} · written 2026-11-05 10:01"), OUTCOME)
        self.assertEqual(plan.link_outcome(f" {OUTCOME} · written 2026-11-05 10:01 \n"), OUTCOME)
        self.assertEqual(plan.link_outcome(OUTCOME), OUTCOME)
        for empty in (None, "", "   ", 42, " · written 2026-11-05 10:01", "· written 2026-11-05 10:01"):
            self.assertEqual(plan.link_outcome(empty), "")

        line = f"{OUTCOME} · written 2026-11-05 10:01"
        with patch.object(plan, "open_lines", side_effect=AssertionError("plan file read")), \
                patch.object(plan, "lines", side_effect=AssertionError("plan file read")):
            section = prompts.linked_outcome({"plan_line": line, "scratch": False}, TASK_LINE)
            self.assertIn(HEADING, section)
            self.assertIn(OUTCOME, section)
            self.assertNotIn("2026-11-05", section)
            self.assertEqual(prompts.linked_outcome({"plan_line": line}, OUTCOME), "")
            self.assertNotEqual(prompts.linked_outcome({"plan_line": line}, OUTCOME.lower()), "")
            for skip in (
                {"plan_line": line, "scratch": True},
                {"plan_line": line, "followup": {"check": CHECK}},
                {"plan_line": line, "repair": True},
                {"plan_line": line, "split_suite": True},
                {"plan_line": line, "night": True},
                {"plan_line": line, "review_pr": "https://github.com/acme/acme/pull/1"},
                {"plan_line": None, "scratch": False},
            ):
                with self.subTest(skip=skip):
                    self.assertEqual(prompts.linked_outcome(skip, TASK_LINE), "")


if __name__ == "__main__":
    unittest.main()
