"""A retry can disprove a delivery's source, never replace it."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, deliver, gitcall, land, record, roundloop, watch
from test_delivery_merge_facts import BRANCH, SHA, URL, answer, repo

OLD = "a" * 40
FORK = repo("fork/widgets")
MIRROR = repo(clone_url="/mirror/acme/widgets.git")


def opened(source, sha=SHA, *, ref=BRANCH, base=None):
    return answer({"sha": sha, "ref": ref, "repo": source}, {"repo": base or repo()},
                  state="open", merged=False, mergeable=True, merge_commit_sha=None)


class OriginalSource(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(deliver, require_health=lambda lp, tip=None: None,
                                         join_line=lambda lp, upstream, work: work(),
                                         wait_checks=lambda lp, url: True, require_review_pass=lambda lp: None,
                                         merge_body=lambda *args: [], remote_tip=self.remote_tip,
                                         git_push=self.push))
        self.enterContext(patch.multiple(gitcall, git=self.git, fetch=lambda *args: (0, ""), gh=self.gh))
        self.enterContext(patch.object(deliver.time, "sleep"))
        self.enterContext(patch.object(roundloop, "integrate", return_value=True))
        self.enterContext(patch.object(watch, "merge_record", return_value={}))

    def start(self, reviewed=True, head=SHA, origin=repo()["clone_url"], **fields):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = dict(state="running", base="main", pr=URL, rounds=1, round_summaries=[], branch=BRANCH,
                     executor="opus", reviewer="astra", merge_method="squash", review={"head_sha": SHA}, **fields)
        self.events, self.errors, self.origin = [], [], origin
        if reviewed:
            state.update(review_pr=URL, branch="review/1", head_sha=head)
        record.save_state(self.root, state)

    def loop(self):
        return roundloop.Loop({}, self.root, record.read_state(self.root), {}, lambda msg: None, self.root, "", [], "")

    def source(self):
        state = record.read_state(self.root)
        self.assertEqual(state["delivery_sha"], SHA)
        return deliver.delivery_source(state)

    def git(self, cwd, *args, **_kw):
        if args == ("remote", "get-url", "origin"):
            if not self.origin:
                raise gitcall.Stopped("unavailable")
            return self.origin
        if args == ("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{BRANCH}"):
            return ""
        if args == ("config", "branch.autoSetupRebase") or args[:2] == ("config", "--replace-all"):
            return ""
        self.assertEqual(args, ("rev-parse", "HEAD"))
        return SHA

    def remote_tip(self, cwd, source, ref, **_kw):
        self.assertEqual(source, self.head["repo"]["clone_url"])
        self.assertEqual(ref, "refs/heads/" + self.head["ref"])
        return 0, self.head["sha"], ""

    def push(self, lp, *args):
        if lp.state.get("review_pr"):
            self.events.append(("push", self.source()))
            if self.interrupt:
                raise InterruptedError
        return 0, ""

    def gh(self, cwd, *args, **_kw):
        if args[:2] == ("pr", "merge"):
            self.assertEqual(args[-2:], ("--match-head-commit", SHA))
            self.events.append(("merge", self.source()))
            return (1, self.errors.pop(0)) if self.errors else (0, "")
        if args[:4] == ("api", "--hostname", "github.com", "-X"):
            return 0, "{}"
        self.assertEqual(args, ("api", "--hostname", "github.com", "repos/acme/widgets/pulls/1"))
        current = self.reads.pop(0)
        self.head = current["head"]
        return 0, json.dumps(current)

    def interrupt_push(self, original, **fields):
        self.start(head=OLD, **fields)
        self.reads = [opened(original, OLD)]
        self.interrupt = True
        with self.assertRaises(InterruptedError):
            deliver.merge_own_pr(self.loop(), URL)
        self.interrupt = False
        source = {"ref": BRANCH, "repo": original}
        self.assertEqual(self.events.pop(), ("push", source))
        self.assertEqual(self.source(), source)
        return source

    def merged(self, events):
        lp = self.loop()
        self.assertTrue(deliver.merge_own_pr(lp, URL) if lp.state.get("review_pr")
                        else deliver.do_merge(lp, URL, "origin/main"))
        self.assertTrue(record.read_state(self.root)["merged"])
        self.assertEqual(self.events, events)
        self.assertEqual(self.source(), events[-1][1])
        self.assertEqual(self.reads, [])

    def test_interrupted_before_push_and_races_after_merge_request(self):
        local = repo("fork/widgets", clone_url="/one/fork/widgets.git")
        for original, retry, same in (
                (FORK, opened(repo("other/widgets")), False),
                (local, opened(repo("fork/widgets", clone_url="/One/fork/widgets.git")), False),
                (FORK, opened(FORK, ref="Fix/api"), False),
                (FORK, opened(repo("fork/widgets", host="github.com:8443")), False),
                (FORK, opened(repo("fork/widgets", full_name=[])), False),
                (FORK, opened(repo("Fork/Widgets")), True),
                (repo(), opened(repo("other/widgets"), base=repo("other/widgets")), False),
                (repo(), opened(FORK), False),
                (repo(), opened(MIRROR, base=MIRROR), False),
                (repo(), opened(repo(), ref="Fix/api"), False),
                (repo(), opened(repo("Acme/Widgets")), True)):
            for sha in (OLD, SHA):
                with self.subTest(original=original, retry=retry, sha=sha):
                    source = self.interrupt_push(original)
                    current = {**retry, "head": {**retry["head"], "sha": sha}}
                    self.errors = ["HTTP 502"]
                    self.reads = [current, opened(original), answer({"repo": original})]
                    expected = source if same else None
                    pushes = [("push", expected)] if sha == OLD else []
                    self.merged(pushes + [("merge", expected)] * 2)
            for mode in (("reviewed", "direct", "legacy") if original == repo() else ("reviewed",)):
                for error in ("HTTP 502", "Base branch was modified"):
                    self.start(mode == "reviewed", delivery_sha=SHA if mode == "legacy" else None)
                    source = {"ref": BRANCH, "repo": original} if mode == "reviewed" else BRANCH
                    final = answer({"repo": original})
                    if mode != "reviewed":
                        if retry["base"]["repo"] == MIRROR:
                            self.origin = "/original/acme/widgets.git"
                            final["head"]["repo"] = final["base"]["repo"] = repo(clone_url=self.origin)
                        if mode == "direct":
                            self.assertTrue(deliver.push(self.loop()))
                        self.origin = retry["base"]["repo"]["clone_url"]
                    self.errors = [error]
                    self.reads = ([opened(original)] if mode == "reviewed" else []) + [retry, final]
                    self.merged([("merge", source), ("merge", source if same else None)])

    def test_lander_sees_a_different_fork_before_retry(self):
        self.interrupt_push(FORK, delivery_origin=None)
        self.reads = [opened(repo("other/widgets"), OLD), opened(FORK, OLD), answer({"repo": FORK})]
        state = record.read_state(self.root)
        with patch("agentkit.run.gh_json", return_value=({}, "")):
            self.assertEqual(land._pr_moved(self.root, state, {}), "")
        self.assertEqual(state, record.read_state(self.root))
        self.assertIsNone(self.source())
        self.merged([("push", None), ("merge", None)])

    def test_bad_ref_cannot_be_read_as_a_git_branch_or_forgotten(self):
        self.interrupt_push(FORK)
        self.reads = [opened(FORK, ref=123), opened(FORK, OLD, ref="-fix/api"), answer({"repo": FORK})]
        with self.assertRaises(config.Error):
            deliver.merge_own_pr(self.loop(), URL)
        self.assertIsNone(self.source())
        self.merged([("push", None), ("merge", None)])

    def test_legacy_pin_and_unavailable_origin(self):
        for reviewed, sha, origin in ((True, SHA, repo()["clone_url"]), (True, None, None),
                                      (False, SHA, None), (False, SHA, MIRROR["clone_url"])):
            self.start(reviewed, delivery_sha=sha, origin=origin)
            if not reviewed:
                self.assertTrue(deliver.push(self.loop()))
            self.reads = ([opened(FORK), answer({"repo": FORK})] if reviewed
                          else [answer({"repo": MIRROR}, {"repo": MIRROR})])
            self.merged([("merge", None)])


if __name__ == "__main__":
    unittest.main()
