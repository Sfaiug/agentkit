"""A follow-up predates the task; one the change caused is weighed as a finding.

A reviewer hands one in with `--before` for a defect from before the task, or without it
with a `--run` failing on the reviewed commit, where ak re-proves it. Passing on base
makes it a finding; failing there too keeps it a follow-up. The run keeps every round's
follow-ups, for the fix runs a merge starts (tests/test_followup_runs.py).
Offline: a real repository; proofs run in a clone of the reviewed commit.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from agentkit import config, hand_in, prompts, run, transitions, turns


def probe(expression):
    return f"python3 -c 'import api; raise SystemExit(0 if ({expression}) else 7)'"


def followup(site, what, command, before=None):
    row = {"kind": "follow-up", "path": site.split(":")[0], "line": int(site.split(":")[1]),
           "what": what, "why": "breaks callers",
           "evidence": {"run": command, "returncode": 7, "output": ""}}
    if before:
        row["before"] = before
    return row


class HandedIn(unittest.TestCase):
    """What `ak hand-in follow-up` accepts, judged where the reviewer runs it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-never-block-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        (self.workspace / "api.py").write_text('mode = "branch"\n')

    def check(self, *args):
        return hand_in.checked(["follow-up", "api.py:1", "mode is wrong", "breaks callers", *args],
                               self.workspace)

    def test_without_before_a_follow_up_needs_a_command_that_fails_now(self):
        row = self.check("--run", "exit 7")
        self.assertEqual(row["kind"], "follow-up")
        self.assertNotIn("before", row)
        self.assertNotIn("Before the task", hand_in.item_text(row))
        with self.assertRaisesRegex(config.Error, "--run"):
            self.check("--quote", "mode")
        with self.assertRaisesRegex(config.Error, "exited 0"):
            self.check("--run", "true")
        # with --before it is proven on base later, whatever the command does here
        row = self.check("--run", "true", "--before", "base abc123")
        self.assertEqual(row["before"], "base abc123")
        self.assertIn("Before the task: base abc123", hand_in.item_text(row))


class Weighed(unittest.TestCase):
    """How the loop weighs a follow-up: on the reviewed commit without `--before`, on base
    with it; defects this change caused block."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-never-block-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": "",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        for module, name in ((run.orch, "stop_scope"), (turns, "note_turn_meters"),
                             (transitions, "history_role_tokens"), (turns, "memory_cap_note"),
                             (run.history, "update_run")):
            self.stack.enter_context(patch.object(module, name, return_value=None))
        config.ensure_dirs()
        self.cfg = config.load()
        self.wt = self.root / "acme"
        self.wt.mkdir()
        run.git(self.wt, "init", "-qb", "main")
        run.git(self.wt, "config", "user.name", "Fixture")
        run.git(self.wt, "config", "user.email", "fixture@example.invalid")
        (self.wt / "api.py").write_text('mode = "base"\n')
        (self.wt / ".gitignore").write_text("__pycache__/\n")
        self.commit("Existing behaviour")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-qb", "ak/fix-api")
        (self.wt / "api.py").write_text('mode = "branch"\n')
        self.commit("Change the mode")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        directory = self.root / "run"
        (directory / "round-1").mkdir(parents=True)
        state = {"run_id": "never-block-fixture", "title": "Never block", "state": "running",
                 "base": "main", "base_sha": self.base, "branch": "ak/fix-api", "rounds": 3,
                 "executor": "opus", "reviewer": "astra", "round_summaries": [],
                 "repo": str(self.wt), "worktree": str(self.wt)}
        self.lp = run.Loop(self.cfg, directory, state, {}, lambda _: None, self.wt,
                           "# Fixture", ["true"], "context")
        self.lp.rnd = 1

    def commit(self, message):
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", message)

    def weigh(self, *rows):
        submitted = prompts.weigh_review(self.lp, hand_in.Review([*rows, {"kind": "done"}]), self.head)
        return submitted, submitted.records[0]

    def test_a_check_naming_two_modules_does_not_mix_their_versions_on_base(self):
        # Both versions read the second column. Only the old reader with the new numbering
        # could read a one-field row.
        def version(number, index):
            (self.wt / "columns.py").write_text(f"NAME = {number}\n")
            (self.wt / "api.py").write_text(
                f"import columns\ni = {index}\ndef name(row):\n    return row[i]\n")
            self.commit(index)
            return run.git(self.wt, "rev-parse", "HEAD")

        self.lp.state["base_sha"] = version(2, "columns.NAME - 1")
        self.head = version(1, "columns.NAME")
        self.lp.cmds = ["python3 -m py_compile api.py columns.py", "python3 columns.py"]
        row = hand_in.checked(["finding", "api.py:4", "short row crashes", "breaks import",
                               "--run", """python3 -c 'import api; api.name(["Alice"])'"""], self.wt)
        submitted, row = self.weigh(row)
        self.assertEqual((submitted.verdict, row["kind"]), ("PASS", "follow-up"))
        self.assertIn("IndexError", row["evidence"]["base"]["output"])

    def test_a_follow_up_caused_by_this_change_is_a_finding_and_older_defects_stay_follow_ups(self):
        self.lp.cmds = ["python3 api.py"]
        regression = followup("api.py:1", "mode is wrong", probe('api.mode != "branch"'))
        submitted, row = self.weigh(regression)
        self.assertEqual(submitted.verdict, "FAIL")
        self.assertEqual((row["kind"], row["handed"]), ("finding", "follow-up"))
        self.assertEqual(row["evidence"]["commit"], self.head)
        self.assertEqual(row["evidence"]["base"]["returncode"], 0)
        self.assertNotIn("before", row)
        self.assertEqual(submitted.followups, [])
        self.assertEqual(submitted.followup_checks, {})
        self.assertEqual(submitted.preexisting, [])
        submitted, row = self.weigh(dict(regression, before=self.base))
        self.assertEqual((submitted.verdict, row["kind"]), ("PASS", "note"))
        self.assertEqual(row["dropped"], "the command did not fail on base")
        # one failing on base too is from before the task, whatever the reviewer said
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode == "fixed"')))
        self.assertEqual(row["kind"], "follow-up")
        self.assertEqual(row["before"], f"base {self.base}: the proof fails there too")
        self.assertEqual(row["evidence"]["commit"], self.head)
        self.assertEqual(submitted.preexisting, [row])
        # one whose command passes on the reviewed commit proves nothing: a note, dropped
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode == "branch"')))
        self.assertEqual(submitted.verdict, "PASS")
        self.assertEqual((row["kind"], row["dropped"]), ("note", "the command did not fail on this commit as it was proven"))
        self.assertEqual(submitted.followups, [])
        # one from before the task is proven on base, as ever
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode == "fixed"'),
                                             before=f"base {self.base}"))
        self.assertEqual(row["kind"], "follow-up")
        self.assertEqual(row["evidence"]["commit"], self.base)
        self.assertIn("Before the task", hand_in.item_text(row))
        self.assertEqual(submitted.preexisting, [row])

    def test_a_follow_up_the_change_caused_blocks_in_a_later_round_too(self):
        for rnd in (2, 3):
            with self.subTest(round=rnd):
                since = self.head
                (self.wt / "other.txt").write_text(f"round {rnd}\n")
                self.commit("An unrelated fix")
                self.head = run.git(self.wt, "rev-parse", "HEAD")
                self.lp.rnd = rnd
                self.lp.round_dir.mkdir()
                row = followup("api.py:1", "mode is wrong", probe('api.mode != "branch"'))
                submitted = prompts.weigh_review(
                    self.lp, hand_in.Review([row, {"kind": "done"}]), self.head, since=since)
                self.assertEqual(submitted.verdict, "FAIL")
                self.assertEqual(submitted.followups, [])
                [row] = submitted.records[:-1]
                self.assertEqual((row["kind"], row["handed"]), ("finding", "follow-up"))


if __name__ == "__main__":
    unittest.main()
