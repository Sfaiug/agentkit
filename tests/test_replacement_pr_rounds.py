"""A replacement pull request inherits the rounds its failed predecessor spent.

After a seat's own pull request fails its third round the budget says split or redesign, and
a new pull request on a new branch with the same lines got three fresh rounds.  Now a pull
request's first review is refused when more than half the lines it adds that a reviewer reads
and that hold a letter or digit were added by a pull request whose review spent the budget across
its runs within fourteen days and never merged, unless it is a real split, under half that one's
size as the size ceiling counts both (`transitions.replacement_refusal`); a redesign adds lines
of its own and starts fresh, and blank lines and braces any two changes share charge nothing.
Offline: run records in the sandbox HOME and a git repository the test writes.
"""

import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))     # its fixtures, when loaded by path
from fixtures.sandbox import Sandbox
from agentkit import config, gitcall, record, transitions

FAILED = "https://github.com/acme/widget/pull/7"


class ReplacementRounds(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull,
                                                         "GIT_CONFIG_NOSYSTEM": "1"}))
        self.repo = self.root / "widget"
        self.repo.mkdir()
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "api.py").write_text("".join(f"line {n}\n" for n in range(1, 11)))
        self.git("add", "."); self.git("commit", "-qm", "Base")
        self.base = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def head(self, name, lines, moved=(), into="feature.py"):
        """A branch off the base adding `lines` to `into`, and moving the base's api.py lines
        `moved` (indexes) to moved.py; its head."""
        self.git("checkout", "-qb", name, self.base)
        (self.repo / into).write_text("".join(f"{line}\n" for line in lines))
        if moved:
            kept = (self.repo / "api.py").read_text().splitlines(keepends=True)
            (self.repo / "moved.py").write_text("".join(kept[n] for n in moved))
            (self.repo / "api.py").write_text("".join(line for n, line in enumerate(kept) if n not in moved))
        self.git("add", "."); self.git("commit", "-qm", name)
        sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        return sha

    def failed_review(self, run_id, head, finished=None, merged=False, rounds=3, pr=FAILED):
        directory = config.RUNS / run_id
        directory.mkdir(parents=True)
        record.save_state(directory, {
            "run_id": run_id, "state": "pass" if merged else "fail", "review_pr": pr, "pr": pr,
            "own_pr": True, "repo": str(self.repo), "base_sha": self.base, "head_sha": head,
            "merged": merged, "finished_at": time.time() - 86400 if finished is None else finished,
            "round_summaries": [{"round": n, "verdict": "FAIL"} for n in range(1, rounds + 1)]})
        return directory

    def refusal(self, head, number=9):
        counted = (transitions.diff_lines(self.repo, self.base, head, added_only=True)
                   - transitions.carried_lines(self.repo, self.base, head))
        return transitions.replacement_refusal(self.repo, self.base, head, number, counted, 3)

    def test_a_pull_request_mostly_made_of_a_failed_ones_lines_inherits_its_rounds(self):
        theirs = [f"def f{n}(): return {n}" for n in range(40)]
        failed = self.head("failed", theirs)
        self.failed_review("20260101-0900-review-pr-widget-7", failed)
        again = self.head("again", theirs[:30] + [f"def g{n}(): return {n}" for n in range(5)])
        self.assertEqual(self.refusal(again),
                         f"PR #9 re-adds 30 of its 35 lines holding a letter or digit from {FAILED}, whose "
                         "review failed; 3 review rounds were spent on it, and a replacement inherits "
                         "them: split it into parts under 21 lines, or redesign it")
        split = self.head("split", theirs[:15])                      # under half its size: a real split
        self.assertIsNone(self.refusal(split))
        redesign = self.head("redesign", [f"def h{n}(): return {n}" for n in range(60)] + theirs[:10])
        self.assertIsNone(self.refusal(redesign))                     # mostly lines of its own
        # a name Git quotes in the patch is still read
        quoted = self.head("quoted", theirs, into='feature".py')
        self.assertIn("re-adds 40 of its 40 lines", self.refusal(quoted))

    def test_the_refusal_names_the_rounds_spent_on_the_failed_one_its_extra_ones_too(self):
        theirs = [f"def f{n}(): return {n}" for n in range(40)]
        self.failed_review("20260101-0900-review-pr-widget-7", self.head("failed", theirs), rounds=5)
        self.assertIn("5 review rounds were spent on it", self.refusal(self.head("again", theirs)))

    def test_shares_and_sizes_count_the_lines_a_reviewer_reads(self):
        # blank lines count in both sizes, as the size ceiling counts them, and are never shared
        spaced = [part for n in range(40) for part in (f"def f{n}(): return {n}", "")]
        failed = self.head("failed", spaced)
        self.failed_review("20260101-0900-spaced", failed)
        self.assertIn("re-adds 40 of its 40 lines", self.refusal(self.head("again", spaced)))
        self.assertIsNone(self.refusal(self.head("split", spaced[:50:2])))   # 25 of its 80
        self.assertIsNone(self.refusal(self.head("fresh", [part for n in range(40) for part in
                                                          (f"def g{n}(x): return x * {n}", "", "")])))
        # nor are braces: a redesign that changes every line holding a letter or digit is fresh
        braced = [part for n in range(40) for part in (f"function f{n}(x)", "{", f"  return x + {n};", "}", "")]
        self.failed_review("20260101-0850-braced", self.head("failed-js", braced, into="feature.js"),
                           pr="https://github.com/acme/widget/pull/8")
        fresh = [part for n in range(40) for part in (f"function g{n}(x)", "{", f"  return x * {n};", "}", "")]
        self.assertIsNone(self.refusal(self.head("fresh-js", fresh, into="feature.js")))
        # lines moved unchanged count on no side: an unchanged replacement of a change that also
        # moved them inherits its rounds, and moving them charges an unrelated change nothing
        (self.repo / "api.py").write_text("".join(f"def legacy{n}(): return {n}\n" for n in range(60)))
        self.git("commit", "-qam", "Existing code")
        self.base = self.git("rev-parse", "HEAD")
        theirs = [f"def g{n}(): return {n}" for n in range(30)]
        moving = self.head("moving", theirs, moved=range(60))
        self.failed_review("20260101-0800-moving", moving)
        self.assertIn("re-adds 30 of its 30 lines", self.refusal(self.head("again-unmoved", theirs)))
        self.assertIsNone(self.refusal(self.head("unrelated", [f"def h{n}(): return {n}" for n in range(25)],
                                                 moved=range(60))))

    def test_both_sizes_leave_out_what_the_target_marks_generated(self):
        # the target marked the failed one's fixture generated after it branched: counted against
        # their recorded targets, an unchanged replacement is no split of it
        theirs = [f"def f{n}(): return {n}" for n in range(40)]
        self.git("checkout", "-q", self.head("failed", theirs))
        (self.repo / "recorded.txt").write_text("recorded fixture\n" * 300)
        self.git("add", "."); self.git("commit", "-qm", "Record the fixture")
        failed = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        (self.repo / ".gitattributes").write_text("recorded.txt linguist-generated\n")
        self.git("add", "."); self.git("commit", "-qm", "Mark the fixture generated")
        directory = self.failed_review("20260101-0900-marked", failed)
        self.base = self.git("rev-parse", "HEAD")
        record.save_state(directory, {**record.read_state(directory), "target_sha": self.base})
        self.assertIn("re-adds 40 of its 40 lines", self.refusal(failed))

    def test_only_a_recent_unmerged_budget_failure_of_the_repository_charges_it(self):
        theirs = [f"def f{n}(): return {n}" for n in range(40)]
        failed = self.head("failed", theirs)
        again = self.head("again", theirs[:30] + [f"def g{n}(): return {n}" for n in range(5)])
        self.failed_review("20260101-0800-old", failed, finished=time.time() - 20 * 86400,
                           pr="https://github.com/acme/widget/pull/5")
        self.failed_review("20260101-0700-two-rounds", failed, rounds=2)
        self.assertIsNone(self.refusal(again))
        self.failed_review("20260101-0600-elsewhere", failed, pr="https://github.com/acme/other/pull/7")
        other = config.RUNS / "20260101-0600-elsewhere"
        record.save_state(other, {**record.read_state(other), "repo": str(self.root / "other")})
        self.assertIsNone(self.refusal(again))
        # the budget is the pull request's, across its runs: two rounds in one, the last in another
        self.failed_review("20260101-0500-last-round", failed, rounds=1)
        self.assertIsNotNone(self.refusal(again))
        # the run under review counts for nothing against itself
        self.assertIsNone(transitions.replacement_refusal(
            self.repo, self.base, again, 9, 35, 3, exclude=config.RUNS / "20260101-0500-last-round"))
        # a pull request one of whose runs merged is no failure: a task run, which keeps it in `pr`
        merged = self.failed_review("20260101-0900-merged", failed, merged=True, rounds=0)
        record.save_state(merged, {key: value for key, value in record.read_state(merged).items()
                                   if key not in ("review_pr", "own_pr")})
        self.assertIsNone(self.refusal(again))

    def test_stored_commits_are_checked_together_before_comparing(self):
        lines = [f"def f{n}(): return {n}" for n in range(40)]
        again = self.head("again", lines[:30])
        self.failed_review("20260101-0800-unrelated", self.head("other", ["another change"]),
                           pr=FAILED + "1")
        self.failed_review("20260101-0900-failed", self.head("failed", lines))
        with patch.object(gitcall, "git", wraps=gitcall.git) as ask:
            expected = self.refusal(again)
        self.assertIn(FAILED + ",", expected)
        probes = [c.args[1] for c in ask.call_args_list if c.args[1] in ("rev-parse", "cat-file")]
        self.assertEqual(probes, ["cat-file"])
        git = gitcall.git

        def partial(repo, *args, **kw):
            if args[0] == "cat-file":
                return self.base + " commit"
            return git(repo, *args, **kw)

        with patch.object(gitcall, "git", side_effect=partial):
            self.assertEqual(self.refusal(again), expected)

    def test_only_a_possible_majority_needs_attribute_reads(self):
        (self.repo / ".gitattributes").write_text("*.generated linguist-generated\n")
        self.git("add", "."); self.git("commit", "-qm", "Mark generated files")
        self.base = self.git("rev-parse", "HEAD")

        def asked(head, counted):
            """The refusal, and how many diffs and how many attribute reads it took."""
            with patch.object(gitcall, "git", wraps=gitcall.git) as ask:
                refusal = transitions.replacement_refusal(self.repo, self.base, head, 9, counted, 3)
            return refusal, *(sum(command in call.args for call in ask.call_args_list)
                              for command in ("diff", "read-tree"))

        lines = [f"def f{n}(): return {n}" for n in range(4)]
        # half of them and no more: neither the copies of one nor the brace makes a majority
        self.failed_review("20260101-0900-half", self.head("half", lines[:1] * 50 + [lines[1], "}"]),
                           pr=FAILED + "1")
        self.failed_review("20260101-0900-unrelated", self.head("unrelated", ["another change"]),
                           pr=FAILED + "2")
        self.failed_review("20260101-0900-spaced", self.head(
            "spaced", ["  " + line.replace(" ", "   ") for line in lines[:3]]))
        self.assertEqual(asked(self.head("again", [*lines, "}"]), 5), (
            f"PR #9 re-adds 3 of its 4 lines holding a letter or digit from {FAILED}, whose review "
            "failed; 3 review rounds were spent on it, and a replacement inherits them: split it "
            "into parts under 2 lines, or redesign it", 4, 2))
        # a majority only generated or moved lines make is possible until both are left out
        copied = [f"line {n}" for n in range(1, 11)]
        self.failed_review("20260101-0900-generated", self.head("generated", copied, into="api.generated"),
                           pr=FAILED + "3")
        self.failed_review("20260101-0900-moved", self.head("moved", ["its own"], moved=range(10)),
                           pr=FAILED + "4")
        self.assertEqual(asked(self.head("copied", copied), 10), (None, 6, 3))

    def test_a_failed_head_git_no_longer_holds_is_skipped_and_a_stopped_git_stops(self):
        theirs = [f"def f{n}(): return {n}" for n in range(40)]
        again = self.head("again", theirs[:30])
        self.failed_review("20260101-0900-gone", "0" * 40)
        self.assertIsNone(self.refusal(again))
        failed = self.head("failed", theirs)
        record.save_state(config.RUNS / "20260101-0900-gone",
                          {**record.read_state(config.RUNS / "20260101-0900-gone"), "head_sha": failed})
        git = gitcall.git

        def stalled(repo, *args, **kw):
            if f"{self.base}...{failed}" in args:
                raise gitcall.Stopped("git diff timed out")
            return git(repo, *args, **kw)

        with patch.object(gitcall, "git", side_effect=stalled), self.assertRaises(gitcall.Stopped):
            self.refusal(again)

    def many_failed(self):
        """A head re-adding lines of three of 25 failed pull requests, half of them branched before
        the base they record: 20 of its 30 lines are in one late in the list, all in the next two."""
        lines = [f"def f{n}(): return {n}" for n in range(40)]
        old = self.base
        (self.repo / "later.py").write_text("later\n")
        self.git("add", "."); self.git("commit", "-qm", "Later")
        new = self.git("rev-parse", "HEAD")
        shares = {20: lines[:20], 21: lines, 22: [*lines, "tie"]}
        for n in range(25):
            self.base = old if n % 2 else new
            head = self.head(f"failed{n}", shares.get(n, [f"def other{n}(): return {n}", "caf\u00e9"]),
                             moved=range(n % 3), into=f"a file {n}.py")
            self.base = new
            self.failed_review(f"20260101-09{n:02}-review", head, pr=f"{FAILED}{n:02}")
        return self.head("again", lines[:30])

    def compared(self, head):
        """The refusal, the patches it compared and the Git commands it asked."""
        with (patch.object(gitcall, "git", wraps=gitcall.git) as ask,
              patch.object(gitcall, "patch_files", wraps=gitcall.patch_files) as read):
            refusal = transitions.replacement_refusal(self.repo, self.base, head, 9, 30, 3)
        return refusal, [c.args[0] for c in read.call_args_list], [
            c.args[3 if c.args[1] == "-c" else 1] for c in ask.call_args_list]

    def test_many_failed_heads_share_git_calls(self):
        again = self.many_failed()
        refusal, patches, calls = self.compared(again)
        self.assertRegex(refusal, rf"re-adds 30 of its 30 lines .* from {FAILED}2[12], ")
        self.assertEqual((calls.count("diff"), calls.count("diff-tree")), (1, 3))
        self.assertLess(len(calls), 25)
        # a setting only `diff` obeys has each patch asked for alone; this one changes none here
        self.git("config", "diff.algorithm", "myers")
        alone = self.compared(again)
        self.assertEqual(alone[:2], (refusal, patches))
        self.assertEqual((alone[2].count("diff"), alone[2].count("diff-tree")), (26, 0))
        self.git("config", "--unset", "diff.algorithm")
        # a branch holding a merge is asked for alone too: no single line of parents shows its merge base
        self.git("checkout", "-q", "failed0")
        self.git("merge", "-q", "--no-edit", "failed1")
        self.failed_review("20260101-0930-review", self.git("rev-parse", "HEAD"), pr=FAILED + "30")
        merged, _, calls = self.compared(again)
        self.assertEqual((merged, calls.count("diff")), (refusal, 2))

    def test_attributes_only_the_index_holds_hide_no_line_from_a_batch(self):
        (self.repo / ".gitattributes").write_text("*.py -diff\n")
        self.git("add", "."); self.git("commit", "-qm", "Attributes")
        self.base = self.git("rev-parse", "HEAD")
        again = self.many_failed()
        # Git reads the index itself for a changed submodule: that one is asked for alone
        self.git("checkout", "-q", "failed0")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},sub")
        self.git("commit", "-qm", "Submodule")
        self.failed_review("20260101-0930-review", self.git("rev-parse", "HEAD"), pr=FAILED + "30")
        self.git("checkout", "-q", "main")
        (self.repo / ".gitattributes").unlink()     # as a sparse checkout leaves it out
        refusal, patches, calls = self.compared(again)
        self.assertIn("re-adds 30 of its 30 lines", refusal)
        self.assertEqual((calls.count("diff"), calls.count("diff-tree")), (2, 3))
        self.git("config", "diff.algorithm", "myers")
        self.assertEqual(self.compared(again)[:2], (refusal, patches))

    def test_a_batch_git_answers_badly_is_compared_one_by_one(self):
        again = self.many_failed()
        expected = self.compared(again)[:2]
        git = gitcall.git

        def answering(command, change):
            def ask(repo, *args, **kw):
                out = git(repo, *args, **kw)
                return change(out) if command in args else out
            return patch.object(gitcall, "git", side_effect=ask)

        def failing(error):
            def fail(_out):
                raise error("git said no")
            return fail

        for command, change in (
                ("config", lambda out: ""), ("config", failing(config.Error)),
                ("rev-list", lambda out: out[:len(out) // 2]), ("rev-list", lambda out: "unclear"),
                ("rev-list", failing(config.Error)),
                ("diff-tree", lambda out: ""), ("diff-tree", lambda out: out[:out.rindex("\0")]),
                ("diff-tree", lambda out: out + "\0"), ("diff-tree", lambda out: out.replace("+", "+\0", 1)),
                ("diff-tree", failing(config.Error))):
            with self.subTest(command=command), answering(command, change):
                self.assertEqual(self.compared(again)[:2], expected)
        for command in ("config", "rev-list", "diff-tree"):
            with (self.subTest(stopped=command), answering(command, failing(gitcall.Stopped)),
                  self.assertRaises(gitcall.Stopped)):
                self.compared(again)


if __name__ == "__main__":
    unittest.main(verbosity=2)
