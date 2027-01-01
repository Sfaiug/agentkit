"""Another author's pull request runs the whole `tests:` line only behind its reviewer's PASS.

Nothing of `tests:` runs before the review: a PR whose review passes runs the whole line after
the review was asked for, with no test named, and records it as passed; one whose review fails
runs nothing; and one that breaks a test while its reviewer answers PASS ends FAIL with the
first failing line and is not offered for merge.

The reviewer alone judges the PR's head, and the job is
the review on GitHub, on the very commit reviewed.  A PASS is a comment, and so is a FAIL on a
PR the posting account opened; a FAIL on anyone else's requests changes, findings in its body.
A verdict GitHub refused to take is one nobody can read, so that run ends in error, exit 2,
and no seat is asked to merge it.

Owner, 20 and 22 Nov 2026: "Once, after review passes" / "Yes, change it"; 26 Nov:
"Keep as built" (the comment at `roundloop._review`).

Black-box, on the fixtures of tests/test_key_a_seats_own_pull_request_runs_the_quick_set.py:
the program `AK_BIN` names runs five such reviews in one Home,
against the bare origin of gitrig.py, the GitHub of fakegh.py and scripted reviewers from
fakeadapter.py, with the suite and reviewers noting each start on notes.py.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akline import READINGS
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from fixtures.notes import Notes
from test_key_a_reviewers_pass_runs_the_quick_set import OFTEN, review
from test_key_a_round_runs_its_changes_tests import SUITE
from test_key_a_round_runs_the_tests_that_fail_most_at_landing import SAID
from test_key_a_seats_own_pull_request_runs_the_quick_set import TIMES

FOUND = "- bad.txt:1 - it says bad - the task wants it good"


class AnothersPrSuiteAfterReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.home.env["AK_HOST_READINGS"] = READINGS    # room for a chosen test to start, were one named
        cls.addClassCleanup(cls.home.close)
        said = Notes()
        cls.addClassCleanup(said.close)
        cls.rig = Rig(cls.home, "widgets", files={
            "AGENTS.md": "---\nusers: none\nhealth: none\ntests: python3 suite.py\n---\n# widgets\n",
            "suite.py": SUITE.format(said=said.address), "widget.txt": "v1\n",
            "tests/often.sh": OFTEN, "tests/other.sh": "true\n"})
        cls.rig.git("config", "ak.repository", "0123456789ab")
        # Even with a time record in place, another author's PR runs the whole line, no test named.
        cls.home.write(".agentkit/state/test-times-0123456789ab.json", TIMES)
        cls.gh = GitHub(cls.home)
        cls.gh.grant(cls.rig.slug, "WRITE")
        akconfig.write(cls.home, ["opus"])
        # as many findings as send a seat's own PR back to re-scope (`rescope_findings`), another's never
        one = review(said, "bad.txt")
        six = {**one, "hand_in": [*(["finding", f"bad.txt:{n}", *one["hand_in"][0][2:]]
                                    for n in range(1, 7)), ["done"]]}
        fakes = fakeadapter.install(cls.home, claude=[
            review(said),
            six,
            review(said),
            one,
            review(said),
        ])
        cls.done, cls.notes, cls.states, cls.prs = {}, {}, {}, {}
        cls.inbox, cls.sessions = None, {}

        def review_pr(name, files, author="other-dev", refused=False):
            cls.rig.git("checkout", "-q", "main")
            head = cls.rig.branch(name, files)
            url = cls.gh.open_pr(cls.rig, name, title=f"Add {name}", author=author)
            number = int(url.rsplit("/", 1)[1])
            if refused:
                cls.gh.reply(f"api repos/{cls.rig.slug}/pulls/{number}/reviews",
                             err="HTTP 502: bad gateway\n", code=1)
            before = set(taskfile.runs(cls.home))
            cls.done[name] = cls.home.ak("run", "--review-pr", url, cwd=cls.rig.path, timeout=300)
            cls.notes[name] = said.since()
            (run_dir,) = set(taskfile.runs(cls.home)) - before
            cls.states[name] = (run_dir, json.loads((run_dir / "run.json").read_text()))
            cls.prs[name] = (number, url, head)
            if REAL_TMUX and cls.inbox is None:
                cls.sessions[name] = cls.home.tmux("list-sessions")

        # Neither an unposted verdict nor a FAIL should start an inbox.
        review_pr("refused", {"refused.txt": "ok\n"}, refused=True)
        review_pr("failed", {"bad.txt": "bad\n" * 6, "tests/often.sh": f"# failed\n{OFTEN}"})
        cls.inbox = Seat(cls.home, "inbox", cwd=cls.rig.path) if REAL_TMUX else None
        review_pr("passed", {"passed.txt": "ok\n", "tests/often.sh": f"# passed\n{OFTEN}"})
        cls.prompt = Path(fakes["claude"].runs()[-1]["argv"][3]).read_text()
        review_pr("viewers", {"bad.txt": "bad\n"}, author="acme")
        review_pr("broken", {"broken.txt": "2\n", "widget.txt": "v2\n"})

    def assert_posted(self, name, state, *lines):
        """The one review GitHub holds on that PR is on its head, in `state`, its body so."""
        (number, _, head), (run_dir, _) = self.prs[name], self.states[name]
        (posted,) = self.gh.pr(number)["reviews"]
        self.assertEqual((posted["state"], posted["commit"]["oid"]), (state, head))
        body = posted["body"].splitlines()
        self.assertEqual(body[0], f"agentkit review of {head[:12]} by opus (run {run_dir.name})")
        for line in lines:
            self.assertIn(line, body)

    def assert_offered_to_no_seat(self, name):
        state = self.states[name][1]
        self.assertIsNone(state.get("merge_note"))
        self.assertIsNone(state.get("pending_inbox"))
        if name in self.sessions:
            sessions = self.sessions[name]
            self.assertNotEqual(sessions.code, 0, sessions.out)
        elif self.inbox is not None:
            url = self.prs[name][1]
            self.assertEqual([line for line in self.inbox.lines() if url in line], [])

    def test_a_passing_review_runs_the_whole_suite_after_review_and_records_pass(self):
        done, (run_dir, state) = self.done["passed"], self.states["passed"]
        number, url, head = self.prs["passed"]
        notes = self.notes["passed"]
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual({key: state.get(key) for key in ("state", "verdict", "own_pr",
                                                          "review_posted")},
                         {"state": "pass", "verdict": "PASS", "own_pr": False,
                          "review_posted": True})
        self.assertRegex(run_dir.name, rf"^\d{{8}}-\d{{4}}-review-pr-widgets-{number}$")
        self.assertEqual((state["executor"], state["reviewer"], state["review_pr"],
                          state["head_sha"]), (None, "opus", url, head))
        at = self.home.run("git", "-C", state["worktree"], "rev-parse", "HEAD")
        self.assertEqual(at.out.strip(), head)
        said = "] reviewer=opus (no executor: this is a review of somebody else's PR)\n"
        self.assertIn(said, (run_dir / "log.txt").read_text())
        self.assertEqual(notes, ["review", "suite whole"])
        self.assertIs(state["review"]["done_when"], True)
        self.assertIs(state["round_summaries"][0]["done_when"], True)
        self.assertIn("## Round 1 (PASS, done-when passed)", (run_dir / "result.md").read_text())
        dw = (run_dir / "round-1/donewhen.log").read_text()
        self.assertIn("$ python3 suite.py", dw.splitlines())
        self.assertIn("[exit 0]", dw)
        self.assertIn("nothing was run before this review", self.prompt)
        self.assertIn("by design", self.prompt)
        self.assert_posted("passed", "COMMENTED", "VERDICT: PASS")
        if self.inbox is not None:
            line = self.inbox.wait_lines(1)[0]
            self.assertIn(url, line)
            self.assertIn(f"--match-head-commit {head}", line)

    def test_a_failing_review_runs_nothing(self):
        done, (run_dir, state) = self.done["failed"], self.states["failed"]
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual({key: state.get(key) for key in ("state", "verdict", "own_pr",
                                                          "review_posted")},
                         {"state": "fail", "verdict": "FAIL", "own_pr": False,
                          "review_posted": True})
        self.assertEqual((self.notes["failed"], state["rounds"]), (["review"], 1))
        self.assertIsNone(state["review"]["done_when"])
        self.assertIsNone(state["round_summaries"][0]["done_when"])
        self.assertEqual(state["round_summaries"][0]["finding_count"], 6)
        self.assertFalse((run_dir / "round-1/donewhen.log").exists())
        result = (run_dir / "result.md").read_text()
        self.assertIn("## Round 1 (FAIL, done-when not run)", result)
        self.assertIsNone(state.get("error"))
        self.assertNotIn("## Why this run stopped", result)
        self.assertNotIn("rescope_findings", result)
        self.assertEqual((state["executor"], state["head_sha"]), (None, self.prs["failed"][2]))
        self.assert_posted("failed", "CHANGES_REQUESTED", "VERDICT: FAIL", "## Findings", FOUND)
        self.assert_offered_to_no_seat("failed")

    # GitHub refuses a changes-requested review from the PR's own author, which would turn
    # the FAIL into an error.
    def test_a_fail_on_a_pr_the_posting_account_opened_is_a_comment(self):
        done, (_, state) = self.done["viewers"], self.states["viewers"]
        self.assertEqual((done.code, state["state"], state["verdict"], state["own_pr"],
                          state["review_posted"]), (1, "fail", "FAIL", False, True))
        self.assert_posted("viewers", "COMMENTED", "VERDICT: FAIL", FOUND)

    def test_a_review_github_refused_ends_the_run_in_error_saying_why_and_offers_nothing(self):
        done, (run_dir, state) = self.done["refused"], self.states["refused"]
        number, url, _ = self.prs["refused"]
        self.assertEqual(done.code, 2, done.out + done.err)
        self.assertEqual((state["state"], state["verdict"], state["review_posted"]),
                         ("error", "PASS", False))
        error = state["error"]
        self.assertTrue(error.startswith(f"the review was not posted to {url}"), error)
        self.assertIn("HTTP 502", error)
        self.assertEqual(self.gh.pr(number)["reviews"], [])
        lines = (run_dir / "result.md").read_text().splitlines()
        self.assertIn(error, lines[lines.index("## Why this run stopped") + 1:])
        self.assert_offered_to_no_seat("refused")

    def test_a_pass_whose_suite_fails_ends_fail_with_the_first_failing_line_and_is_not_offered(self):
        done, (run_dir, state) = self.done["broken"], self.states["broken"]
        notes = self.notes["broken"]
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual({key: state.get(key) for key in ("state", "verdict", "own_pr",
                                                          "review_posted")},
                         {"state": "fail", "verdict": "FAIL", "own_pr": False,
                          "review_posted": True})
        self.assertEqual(notes[0], "review", notes)
        self.assertTrue(notes[1:] and set(notes[1:]) == {"suite whole"}, notes)
        self.assertIs(state["review"]["done_when"], False)
        self.assertIs(state["round_summaries"][0]["done_when"], False)
        self.assertIn(SAID, state["review"]["overridden"])
        result = (run_dir / "result.md").read_text()
        self.assertIn("## Round 1 (FAIL, done-when failed)", result)
        self.assertIn("## Overridden to FAIL", result)
        self.assertIn(SAID, result)
        dw = (run_dir / "round-1/donewhen.log").read_text()
        self.assertIn("$ python3 suite.py", dw)
        self.assertIn(SAID, dw)
        self.assert_posted("broken", "CHANGES_REQUESTED", "## Overridden to FAIL", "VERDICT: FAIL")
        self.assertIn(SAID, self.gh.pr(self.prs["broken"][0])["reviews"][0]["body"])
        self.assert_offered_to_no_seat("broken")


if __name__ == "__main__":
    unittest.main()
