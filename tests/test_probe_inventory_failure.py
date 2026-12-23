"""A reviewer's turn starts only after a complete checkout inventory and branch read."""

from contextlib import nullcontext
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fix_run_regression as regression
from agentkit import config, gitcall, handback, prompts, record, roundloop, run

DIAGNOSTIC = "fatal: index file corrupt"
NON_ENGLISH_WARN = "Warnung: Verzeichnis 'drafts/' konnte nicht geoeffnet werden\n"
DESTRUCTIVE = {"reset", "checkout", "clean"}
FAILURES = {
    "tracked": (lambda cmd: "--no-renames" in cmd, (128, "", DIAGNOSTIC)),
    "tracked-partial": (lambda cmd: "--no-renames" in cmd, (0, "", NON_ENGLISH_WARN)),
    "untracked": (lambda cmd: "--others" in cmd, (128, "", DIAGNOSTIC)),
    "branch": (lambda cmd: "symbolic-ref" in cmd, (128, "", DIAGNOSTIC)),
    "partial": (lambda cmd: "--others" in cmd, (0, "", NON_ENGLISH_WARN)),
}


def git_subcommand(cmd):
    index = 1
    while index < len(cmd) and cmd[index].startswith("-"):
        index += 2 if cmd[index] in ("-C", "-c") else 1
    return cmd[index] if index < len(cmd) else ""


class ProbeInventoryFailure(unittest.TestCase):
    setUp = regression.RegressionFailsBefore.setUp
    commit = regression.RegressionFailsBefore.commit
    loop = regression.RegressionFailsBefore.loop

    def fail_once(self, kind):
        match, result = FAILURES[kind]
        real, failed, seen = gitcall.tool_run, [], []

        def tool_run(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            if not failed and match(cmd):
                failed.append(cmd)
                return result
            return real(cmd, *args, **kwargs)
        return patch.object(gitcall, "tool_run", tool_run), seen

    def prepare_work(self, *, dirty_tracked=False):
        (self.wt / "work.txt").write_text("draft work\n")
        if dirty_tracked:
            (self.wt / "keep.txt").write_text("local edit\n")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop()
        lp.state["review"] = {"verdict": "PASS", "done_when": True, "head_sha": head}
        record.save_state(self.directory, lp.state)
        return lp, head

    def assert_preserved(self, head, branch="ak/fix-api", *, dirty_tracked=False):
        self.assertEqual(run.git(self.wt, "rev-parse", "--verify", "HEAD^{commit}"), head)
        if branch:
            self.assertEqual(run.git(self.wt, "symbolic-ref", "--short", "HEAD"), branch)
        else:
            self.assertEqual(gitcall.git_out(self.wt, "symbolic-ref", "--quiet", "HEAD")[0], 1)
        self.assertEqual((self.wt / "work.txt").read_text(), "draft work\n")
        self.assertEqual((self.wt / "keep.txt").read_text(), "local edit\n" if dirty_tracked else "base\n")

    def test_reviewer_changes_refuses_incomplete_inventory_before_turn_and_retries(self):
        for kind in FAILURES:
            with self.subTest(kind=kind):
                self.setUp()
                _, head = self.prepare_work(dirty_tracked=True)
                out = self.directory / "round-1" / "reviewer"
                out.mkdir(parents=True, exist_ok=True)
                ran = []
                injected, seen = self.fail_once(kind)
                with injected, self.assertRaises(config.Error):
                    with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                        ran.append("turn")
                        (self.wt / "reviewer.txt").write_text("edit\n")
                self.assertEqual(ran, [])
                self.assertFalse(DESTRUCTIVE & set(seen), seen)
                self.assertFalse((out.parent / "reviewer-changes.patch").exists())
                self.assert_preserved(head, dirty_tracked=True)

                with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                    (self.wt / "reviewer.txt").write_text("edit\n")
                self.assertIn("reviewer.txt", (out.parent / "reviewer-changes.patch").read_text())

    def test_detached_checkout_and_path_named_head_succeed_across_entries(self):
        for mode in ("detached", "path-head", "tag-head", "git-trace"):
            with self.subTest(mode=mode):
                self.setUp()
                if mode == "tag-head":
                    run.git(self.wt, "commit", "-qm", "Branch tip", "--allow-empty")
                    run.git(self.wt, "tag", "HEAD", self.base)
                lp, head = self.prepare_work()
                branch = "ak/fix-api"
                if mode == "detached":
                    run.git(self.wt, "checkout", "--quiet", "--detach", head)
                    branch = ""
                elif mode == "path-head":
                    (self.wt / "HEAD").write_text("not a ref\n")
                env_ctx = patch.dict(os.environ, {"GIT_TRACE": "1", "GIT_TRACE2": "1"}) if mode == "git-trace" else nullcontext()

                with env_ctx:
                    self.assertIn("work.txt", gitcall.dirty_paths(self.wt, check=True))
                    self.assertEqual(prompts.proof_on(lp, "true", self.directory / "ok.log", self.base)["returncode"], 0)
                    with patch.object(handback, "start_followups", return_value=None):
                        self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "`false`")
                    out = self.directory / "round-1" / "reviewer"
                    out.mkdir(parents=True, exist_ok=True)
                    with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                        (self.wt / "reviewer.txt").write_text("edit\n")
                self.assertIn("reviewer.txt", (out.parent / "reviewer-changes.patch").read_text())
                if mode == "path-head":
                    self.assertEqual((self.wt / "HEAD").read_text(), "not a ref\n")
                self.assert_preserved(head, branch=branch)

    def test_scratch_and_unchecked_observations_stay_unchanged(self):
        plain = self.root / "scratch"
        plain.mkdir()
        lp = self.loop()
        lp.scratch, lp.wt = True, plain
        self.assertEqual(prompts.proof_on(lp, "true", self.directory / "scratch.log")["returncode"], 0)
        with self.fail_once("untracked")[0]:
            self.assertEqual(gitcall.dirty_paths(self.wt), [])

    def test_ordinary_success_keeps_present_entry_read_count(self):
        real, seen, listings = gitcall.tool_run, [], []

        def record_git(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            if "-z" in cmd:
                listings.append(kwargs.get("decode"))
            else:
                self.assertIsNone(kwargs.get("decode"))
            return real(cmd, *args, **kwargs)

        self.prepare_work()
        out = self.directory / "round-1" / "reviewer"
        out.mkdir(parents=True, exist_ok=True)
        with patch.object(gitcall, "tool_run", record_git):
            with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                entry = list(seen)
        self.assertEqual(entry[:entry.index("write-tree")],
                         ["rev-parse", "symbolic-ref", "diff", "ls-files"])
        self.assertEqual(listings, [gitcall.probe_decode] * 2)

if __name__ == "__main__":
    unittest.main(verbosity=2)
