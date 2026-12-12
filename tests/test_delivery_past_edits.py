"""Landing failures linked by the changed files a finished run recorded."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import gitcall, history, landing_history, round_tests, transitions

NOW = 1_900_000_000
BEFORE = NOW - round_tests.WINDOW
SINCE = BEFORE - round_tests.WINDOW


def blame(run, *tests, at=SINCE, kind="landing", flaky=()):
    with patch.object(history.time, "time", return_value=at):
        history.test_reds((run, None, kind, "tree"), {"suite": tests}, flaky)


class PastEdits(LiveRuns):
    def matches(self, *paths):
        return landing_history.past_edits("acme", set(paths), SINCE, BEFORE)

    def test_recorded_change_against_the_merges_first_parent(self):
        wt = self.run_on("fix-api", SINCE)
        self.edit(wt, "api.py", 1, "fix", commit=True)
        self.edit(self.repo, "other.py", 1, "on main", commit=True)
        self.git(self.repo, "merge", "-q", "--no-ff", "ak/fix-api")
        sha = self.git(self.repo, "rev-parse", "HEAD")
        history.start_run("fix-api", repo=self.repo)
        blame("fix-api", "test_api.py")
        history.update_run("fix-api", merge_sha=sha)
        transitions.history_finish(dict(self.state("fix-api"), state="pass", merged=True, finished_at=NOW))
        recorded = json.loads(history.get("fix-api")["task_files"])
        first_parent = self.git(self.repo, "diff", "--name-only", "HEAD^1", "HEAD")
        self.assertEqual(recorded, first_parent.splitlines())
        with patch.object(gitcall, "git", side_effect=AssertionError("unexpected git read")):
            self.assertEqual(self.matches("api.py"), {"test_api.py": {sha}})
            self.assertEqual(self.matches("other.py", "./api.py"), {})

    def test_only_distinct_merged_landings_in_the_window(self):
        for run, repo in (("fix", "acme"), ("retry", "acme"), ("other", "beta")):
            history.start_run(run, repo=repo, task_files='["api.py", "other.py"]')
            history.update_run(run, merge_sha="abc", finished_at=NOW)
            blame(run, "test_api.py" if repo == "acme" else "other.py")
        blame("fix", "test_api.py", "last.py", at=BEFORE - 1, flaky=["flake.py"])
        blame("fix", "old.py", at=SINCE - 1)
        blame("fix", "recent.py", at=BEFORE)
        blame("fix", "tip.py", kind="tip")
        self.assertEqual(self.matches("api.py", "other.py"),
                         {"test_api.py": {"abc"}, "last.py": {"abc"}})

    def test_missing_history_or_unusable_runs_give_no_hint(self):
        self.assertEqual(self.matches("api.py"), {})
        self.assertFalse(history.path().exists())
        history.start_run("fix", repo="acme", task_files='["api.py"]')
        blame("fix", "test_api.py")
        history.update_run("fix", merge_sha="abc")
        self.assertEqual(self.matches("api.py"), {})
        history.update_run("fix", finished_at=NOW, merge_sha=None)
        self.assertEqual(self.matches("api.py"), {})
        for files in (None, "[]", "bad", '"api.py"', '{"api.py": 1}', '[["api.py"]]'):
            history.update_run("fix", merge_sha="abc", task_files=files)
            self.assertEqual(self.matches("api.py"), {})

    def test_non_paths_do_not_hide_a_matching_path_in_either_order(self):
        history.start_run("fix", repo="acme")
        blame("fix", "test_api.py")
        for files in ('["api.py", ["invalid"]]', '[["invalid"], "api.py"]'):
            history.update_run("fix", finished_at=NOW, merge_sha="abc", task_files=files)
            self.assertEqual(self.matches("api.py"), {"test_api.py": {"abc"}})


if __name__ == "__main__":
    unittest.main()
