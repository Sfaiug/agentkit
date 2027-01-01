"""A seat's own pull request runs the quick set during review.

With a time record and landings red on a test, the review of a seat's own pull request hands the
suite that test during each review.  A
commit that breaks that test turns the review's verdict to FAIL, does not merge on that commit,
and hands the seat's fixer the first failing line with the findings; the fixer's commit passes the
test and merges.  A task run
with `--no-worktree` hands the suite that test during review, on a target
only the local repository has too: the line holds a target red only by a tree origin has.

A review posted to GitHub reads FAIL when chosen tests overturn a PASS. History keeps the
reviewed commit and approval even then.

Owner, 20 Nov 2026: "why does an orch never get a quick set?".

Black-box, on the fixtures of tests/test_key_a_reviewers_pass_runs_the_quick_set.py and
tests/test_key_own_pr_fix_and_land.py: the program `AK_BIN` names runs five jobs in one Home,
against the bare origin of gitrig.py, the GitHub of fakegh.py, the seat of akseat.py and scripted
harnesses from fakeadapter.py, its clock injected (tests/fixtures/clock.py).  A first seat PR lands
to create history.db; then earlier landings red on often.sh and the time record are written, and
four more jobs run: a seat's own PR whose first review fails and second passes; a seat's own PR whose
change breaks often.sh; and two `--no-worktree` task runs, the second on a
branch origin has none of.
"""

import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, clock, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.akline import READINGS
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from fixtures.notes import Notes
from test_key_a_reviewers_pass_runs_the_quick_set import CHOSEN, OFTEN, review
from test_key_a_round_runs_its_changes_tests import SUITE
from test_key_a_round_runs_the_tests_that_fail_most_at_landing import DAY, NOW, SAID

RUNS = ("fix-a", "fix-b", "fix-c")
TIMES = {"./tests/often.sh": 1}
OVERRIDDEN = "## Overridden to FAIL"


def verdicts(text):
    return [line for line in text.splitlines() if line.startswith("VERDICT:")]


class SeatOwnPrQuickSet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.home.env["AK_HOST_READINGS"] = READINGS    # room to start before a FAIL cancels the group
        cls.addClassCleanup(cls.home.close)
        # The Home's notify sink marks every run a test suite's, which ak never records: these
        # go without it so their reviews leave rows, and with no webhook nothing is posted.
        del cls.home.env["AK_NOTIFY_SINK"]
        clock.standing(cls.home, "AK_ROUND_CLOCK", NOW)
        said = Notes()
        cls.addClassCleanup(said.close)
        cls.rig = Rig(cls.home, "widgets", files={
            "AGENTS.md": "---\nusers: real\nhealth: none\ntests: python3 suite.py\n---\n"
                         "Suite-Passed-Tree\n# widgets\n",
            "suite.py": SUITE.format(said=said.address), "widget.txt": "v1\n",
            "tests/often.sh": OFTEN})
        cls.rig.git("config", "ak.repository", "0123456789ab")
        cls.gh = GitHub(cls.home)
        cls.gh.grant(cls.rig.slug, "WRITE")
        akconfig.write(cls.home, ["opus", "astra"])
        Seat(cls.home, "acme", cwd=cls.rig.path, asleep=True,
             record={"workers": ["opus", "astra"]}, planned=("test -f local.txt", "test -f draft.txt"))
        # claude: fixer for fixed, fixer for broken, executor for each --no-worktree run.
        # codex: reviewer for seed, fixed (FAIL then PASS), broken (PASS then PASS), each
        # --no-worktree run.
        cls.fakes = fakeadapter.install(cls.home, claude=[
            {"write": {"fixed.txt": "good\n"}, "commit": "fixed good",
             "final": "## Summary\ngood", "hand_in": [["done"]]},
            {"write": {"widget.txt": "v1\n"}, "commit": "widget v1",
             "final": "## Summary\nwidget v1", "hand_in": [["done"]]},
            {"write": {"local.txt": "l\n", "tests/often.sh": f"# local\n{OFTEN}"},
             "commit": "local", "final": "## Summary\nlocal", "hand_in": [["done"]]},
            {"write": {"draft.txt": "d\n", "tests/often.sh": f"# draft\n{OFTEN}"},
             "commit": "draft", "final": "## Summary\ndraft", "hand_in": [["done"]]},
        ], codex=[
            review(said),
            review(said, "fixed.txt"), review(said),
            review(said), review(said),
            review(said), review(said),
        ])
        cls.done, cls.notes, cls.states, cls.prs = {}, {}, {}, {}

        def review_pr(name, files):
            cls.rig.git("checkout", "-q", "main")
            cls.rig.git("pull", "-q", "--ff-only")
            head = cls.rig.branch(name, files)
            url = cls.gh.open_pr(cls.rig, name, title=f"Add {name}", author="acme")
            number = int(url.rsplit("/", 1)[1])
            before = set(taskfile.runs(cls.home))
            cls.done[name] = cls.home.ak("run", "--review-pr", url,
                                         env={"AGENTKIT_SESSION": "acme"},
                                         cwd=cls.rig.path, timeout=300)
            cls.notes[name] = said.since()
            (run_dir,) = set(taskfile.runs(cls.home)) - before
            cls.states[name] = (run_dir, json.loads((run_dir / "run.json").read_text()))
            cls.prs[name] = (number, head)

        # First seat PR lands with no time record or reds yet, leaving ak's history.db in place.
        review_pr("seed", {"seed.txt": "0\n"})
        cls.home.write(".agentkit/state/test-times-0123456789ab.json", TIMES)
        with sqlite3.connect(cls.home.path / ".agentkit/history.db") as connection:
            connection.executemany(
                "INSERT INTO runs (run_id, repo, final_state, started_at, finished_at) "
                "VALUES (?, 'widgets', 'pass', ?, ?)",
                [(run, NOW - DAY, NOW - DAY) for run in RUNS])
            connection.executemany(
                "INSERT INTO test_reds (run_id, round, kind, tree, test, flaky, at) "
                "VALUES (?, NULL, 'landing', 'tree', './tests/often.sh', 0, ?)",
                [(run, NOW - DAY) for run in RUNS])

        review_pr("fixed", {"fixed.txt": "bad\n"})
        review_pr("broken", {"broken.txt": "2\n", "widget.txt": "v2\n"})

        def no_worktree(name, front=None):
            task = taskfile.write(cls.home, cls.rig.path, f"Add {name}", front=front,
                                  done_when=(f"test -f {name}.txt",))
            before = set(taskfile.runs(cls.home))
            cls.done[name] = cls.home.ak("run", str(task), "--no-worktree", "--no-merge",
                                         env={"AGENTKIT_SESSION": "acme"},
                                         cwd=cls.rig.path, timeout=300)
            cls.notes[name] = said.since()
            (run_dir,) = set(taskfile.runs(cls.home)) - before
            cls.states[name] = (run_dir, json.loads((run_dir / "run.json").read_text()))

        cls.rig.git("checkout", "-q", "main")
        cls.rig.git("pull", "-q", "--ff-only")
        cls.rig.git("checkout", "-qb", "local")
        no_worktree("local")
        cls.rig.git("branch", "draft")
        no_worktree("draft", {"base": "draft"})

    def verdicts(self, name):
        return [summary["verdict"] for summary in self.states[name][1]["round_summaries"]]

    def test_a_seats_own_pr_hands_the_red_test_to_each_review(self):
        done, (_, state) = self.done["fixed"], self.states["fixed"]
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual({key: state.get(key) for key in ("state", "verdict", "merged", "own_pr")},
                         {"state": "pass", "verdict": "PASS", "merged": True, "own_pr": True})
        self.assertEqual(self.verdicts("fixed"), ["FAIL", "PASS"])
        self.assertCountEqual(self.notes["fixed"], ["review", CHOSEN, "review", CHOSEN, "suite whole"])

    def test_a_seats_own_pr_breaking_the_test_does_not_merge_that_commit_and_tells_its_fixer(self):
        done, (_, state) = self.done["broken"], self.states["broken"]
        number, broken_head = self.prs["broken"]
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual({key: state.get(key) for key in ("state", "verdict", "merged", "own_pr")},
                         {"state": "pass", "verdict": "PASS", "merged": True, "own_pr": True})
        self.assertEqual(self.verdicts("broken"), ["FAIL", "PASS"])
        self.assertCountEqual(self.notes["broken"],
                         ["review", CHOSEN, CHOSEN, "review", CHOSEN, "suite whole"])
        pr = self.gh.pr(number)
        fixed_head = pr["merge"]["head"]
        self.assertNotEqual(fixed_head, broken_head)
        parent = self.home.run("git", "-C", str(self.rig.bare), "rev-parse", f"{fixed_head}^")
        self.assertEqual(parent.out.strip(), broken_head)
        self.assertEqual([posted["commit"]["oid"] for posted in pr["reviews"]],
                         [broken_head, fixed_head])
        fixer = self.fakes["claude"].runs()[1]
        self.assertEqual(fixer["role"], "fixer")
        prompt = Path(fixer["argv"][3]).read_text()
        self.assertIn("## Overridden to FAIL", prompt)
        self.assertIn(SAID, prompt)
        self.assertEqual(self.rig.origin("show", "main:widget.txt"), "v1")

    def no_worktree_notes(self, name, target):
        done, (_, state) = self.done[name], self.states[name]
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual({key: state.get(key) for key in ("state", "verdict", "worktree",
                                                          "branch", "target", "no_merge")},
                         {"state": "pass", "verdict": "PASS", "worktree": str(self.rig.path),
                          "branch": "local", "target": target, "no_merge": True})
        return self.notes[name]

    def test_a_no_worktree_task_run_still_hands_the_suite_its_chosen_test(self):
        self.assertCountEqual(self.no_worktree_notes("local", "origin/main"), ["review", CHOSEN])

    def test_a_no_worktree_task_run_on_a_target_only_the_local_repository_has_still_hands_its_chosen_test(self):
        self.assertCountEqual(self.no_worktree_notes("draft", "draft"), ["review", CHOSEN])

    def posted(self, name):
        return [review["body"] for review in self.gh.pr(self.prs[name][0])["reviews"]]

    def test_a_seats_own_pr_whose_chosen_tests_are_red_after_a_pass_posts_fail(self):
        turned, passed = self.posted("broken")
        self.assertIn(OVERRIDDEN, turned.splitlines())
        self.assertEqual(verdicts(turned), ["VERDICT: FAIL"])
        self.assertEqual(verdicts(passed), ["VERDICT: PASS"])

    def test_a_review_failed_by_its_reviewer_and_one_passed_read_as_given(self):
        failed, passed = self.posted("fixed")
        (seeded,) = self.posted("seed")
        self.assertEqual([verdicts(body) for body in (failed, passed, seeded)],
                         [["VERDICT: FAIL"], ["VERDICT: PASS"], ["VERDICT: PASS"]])
        self.assertIn("## Findings", failed.splitlines())
        for body in (failed, passed, seeded):
            self.assertNotIn(OVERRIDDEN, body.splitlines())

    def test_each_review_keeps_its_commit_and_a_pass_its_approval(self):
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as connection:
            reviews = connection.execute(
                "SELECT run_id, round, verdict, approved_at, reviewed_head_sha FROM reviews "
                "ORDER BY rowid").fetchall()
            chosen = connection.execute(
                "SELECT run_id, round, tree FROM checks WHERE kind='chosen'").fetchall()
        # Seed chooses none. Fixed fails, then passes. Broken's chosen tests turn its first pass.
        self.assertEqual([(verdict, at is not None) for _, _, verdict, at, _ in reviews],
                         [("PASS", True), ("FAIL", False), ("PASS", True), ("FAIL", True),
                          ("PASS", True), ("PASS", True), ("PASS", True)])
        self.assertNotIn(reviews[0][:2], [row[:2] for row in chosen])
        for run, rnd, _, _, head in reviews[2:]:
            self.assertEqual({tree for r, n, tree in chosen if (r, n) == (run, rnd)}, {head})
        self.assertNotIn(None, [head for *_, head in reviews])


if __name__ == "__main__":
    unittest.main()
