"""A retry can disprove a delivery's source, never replace it."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, deliver, gitcall, record, roundloop, watch
from test_delivery_merge_facts import BRANCH, SHA, URL, answer, repo

OLD = "a" * 40
FORK = repo("fork/widgets")


def opened(source, sha=SHA, *, ref=BRANCH, base=None):
    return answer({"sha": sha, "ref": ref, "repo": source}, {"repo": base or repo()},
                  state="open", merged=False, mergeable=True, merge_commit_sha=None)


class OriginalSource(unittest.TestCase):
    def setUp(self):
        for module, name, value in (
                (deliver, "join_line", lambda lp, upstream, work: work()),
                (deliver, "wait_checks", lambda lp, url: True),
                (deliver, "require_review_pass", lambda lp: None),
                (deliver, "merge_body", lambda *args: []),
                (deliver, "remote_tip", self.tip),
                (deliver, "git_push", self.push),
                (deliver.time, "sleep", lambda delay: None),
                (gitcall, "git", self.git),
                (gitcall, "fetch", lambda *args: (0, "")),
                (gitcall, "gh", self.gh),
                (roundloop, "integrate", lambda lp, upstream: True),
                (watch, "merge_record", lambda *args: {})):
            self.enterContext(patch.object(module, name, value))

    def start(self, reviewed=True, head=SHA):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = dict(state="running", base="main", pr=URL, rounds=1, round_summaries=[],
                     executor="opus", reviewer="astra", merge_method="squash", review={"head_sha": SHA})
        if reviewed:
            state.update(review_pr=URL, branch="review/1", head_sha=head)
        else:
            state.update(branch=BRANCH, delivery_sha=SHA)
        record.save_state(self.root, state)
        self.origin = repo()["clone_url"]
        self.events, self.reads, self.errors = [], [], []

    def resume(self):
        state = record.read_state(self.root)
        lp = roundloop.Loop({}, self.root, state, {}, lambda msg: None, self.root, "", [], "")
        if state.get("review_pr"):
            return deliver.merge_own_pr(lp, URL)
        return deliver.do_merge(lp, URL, "origin/main")

    def source(self):
        state = record.read_state(self.root)
        self.assertEqual(state["delivery_sha"], SHA)
        return deliver.delivery_source(state)

    def git(self, cwd, *args, **_kw):
        if args == ("remote", "get-url", "origin"):
            if not self.origin:
                raise gitcall.Stopped("unavailable")
            return self.origin
        self.assertEqual(args, ("rev-parse", "HEAD"))
        return SHA

    def tip(self, cwd, source, ref):
        self.assertEqual(ref, "refs/heads/" + self.head["ref"])
        return 0, self.head["sha"], ""

    def push(self, lp, *args):
        self.events.append(("push", self.source()))
        if self.interrupt:
            raise InterruptedError
        return 0, ""

    def gh(self, cwd, *args, **_kw):
        if args[:2] == ("pr", "merge"):
            self.assertEqual(args[-2:], ("--match-head-commit", SHA))
            self.events.append(("merge", self.source()))
            return (1, self.errors.pop(0)) if self.errors else (0, "")
        if args[:2] == ("api", "-X"):
            return 0, ""
        self.assertEqual(args, ("api", "repos/acme/widgets/pulls/1"))
        current = self.reads.pop(0)
        self.head = current["head"]
        return 0, json.dumps(current)

    def interrupt_push(self, original):
        self.start(head=OLD)
        self.reads = [opened(original, OLD)]
        self.interrupt = True
        with self.assertRaises(InterruptedError):
            self.resume()
        self.interrupt = False
        source = {"ref": BRANCH, "repo": original}
        self.assertEqual(self.events, [("push", source)])
        self.assertEqual(self.source(), source)
        self.events.clear()
        return source

    def merged(self, events):
        self.assertTrue(self.resume())
        self.assertTrue(record.read_state(self.root)["merged"])
        self.assertEqual(self.events, events)
        self.assertEqual(self.source(), events[-1][1])
        self.assertEqual(self.reads, [])

    def test_interrupted_before_push_resumes_with_or_without_another_push(self):
        local = repo("fork/widgets", clone_url="/one/fork/widgets.git")
        for original, retry, same in (
                (FORK, opened(repo("other/widgets")), False),
                (local, opened(repo("fork/widgets", clone_url="/One/fork/widgets.git")), False),
                (FORK, opened(FORK, ref="Fix/api"), False),
                (FORK, opened(repo("fork/widgets", host="github.com:8443")), False),
                (FORK, opened(repo("fork/widgets", full_name=[])), False),
                (repo(), opened(repo("other/widgets"), base=repo("other/widgets")), False),
                (repo(), opened(repo("Acme/Widgets")), True),
                (FORK, opened(repo("Fork/Widgets")), True)):
            for sha in (OLD, SHA):
                with self.subTest(original=original, retry=retry, sha=sha):
                    source = self.interrupt_push(original)
                    retry["head"]["sha"] = sha
                    self.errors = ["HTTP 502"]
                    self.reads = [retry, opened(original), answer({"repo": original})]
                    expected = source if same else None
                    pushes = [("push", expected)] if sha == OLD else []
                    self.merged(pushes + [("merge", expected)] * 2)

    def test_race_recheck_before_a_successful_retry(self):
        other = repo("other/widgets")
        for reviewed in (False, True):
            for error, current, same in (
                    ("HTTP 502", opened(other), False),
                    ("HTTP 502", opened(other, base=other), False),
                    ("HTTP 502", opened(repo(), ref="Fix/api"), False),
                    ("HTTP 502", opened(repo("Acme/Widgets")), True),
                    ("Base branch was modified", opened(other), False)):
                with self.subTest(reviewed=reviewed, error=error, current=current):
                    self.start(reviewed)
                    source = BRANCH
                    if reviewed:
                        self.reads.append(opened(repo()))
                        source = {"ref": BRANCH, "repo": repo()}
                    self.errors = [error]
                    self.reads.extend([current, answer()])
                    self.merged([("merge", source), ("merge", source if same else None)])

    def test_bad_ref_cannot_be_read_as_a_git_branch_or_forgotten(self):
        self.interrupt_push(FORK)
        self.reads = [opened(FORK, ref=123), opened(FORK), answer({"repo": FORK})]
        with self.assertRaises(config.Error):
            self.resume()
        self.assertIsNone(self.source())
        self.merged([("merge", None)])

    def test_legacy_pin_and_unavailable_origin(self):
        for legacy in (False, True):
            self.start()
            if legacy:
                with record.record(self.root) as state:
                    state["delivery_sha"] = SHA
            else:
                self.origin = None
            self.reads = [opened(FORK), answer({"repo": FORK})]
            self.merged([("merge", None)])


if __name__ == "__main__":
    unittest.main()
