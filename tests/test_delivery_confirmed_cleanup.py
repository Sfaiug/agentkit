"""Post-merge PR edits and branch deletes require `deliver.landed` confirmation."""

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent)]
from agentkit import config, deliver, gitcall, roundloop, watch
from fixtures import akbin, akconfig, fakeadapter, fakegh, gitrig, taskfile
from test_delivery_merge_facts import BRANCH, SHA as DELIVERY, SLUG, URL, answer, repo
from test_key_merge_call_only_merges import BRANCH as CLI_BRANCH, queued

JOINED = "fix/\U0001f469\u200d\U0001f4bb"
LOCAL_FORK = {"full_name": "fork/widgets", "clone_url": "/one/fork/widgets.git"}
BODILESS = {key: value for key, value in answer().items() if key != "body"}
CLI_CASES = {"direct": None, "queued": None, "copy head": ("head",),
             "copy both": ("head", "base"), "other branch": {"head": {"ref": "release/next"}}}


class ReadAfterARealMerge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runs = {}
        for name, over in CLI_CASES.items():
            home = akbin.Home()
            cls.addClassCleanup(home.close)
            rig, gh = gitrig.Rig(home), fakegh.GitHub(home)
            gh.grant(rig.slug, "WRITE")
            copy = home.root / "copy" / f"{rig.slug}.git"
            rig.origin("clone", "-q", "--bare", ".", str(copy))
            rig.branch("release/next", {"keep.txt": "unmerged work\n"})
            if name == "queued":
                queued(gh, rig)
            if over is not None:
                gh.reply(f"api repos/{rig.slug}/pulls/1",
                         over={s: {"repo": {"clone_url": str(copy)}} for s in over} if isinstance(over, tuple) else over)
            akconfig.write(home, ["opus", "astra"])
            fakeadapter.install(home, claude="work", codex="pass")
            home.ak("run", str(taskfile.write(home, rig.path)), timeout=300)
            cls.runs[name] = rig, gh, taskfile.only_run(home)

    def test_real_cli_direct_queued_and_changed_merges(self):
        for name, (rig, gh, run_dir) in self.runs.items():
            with self.subTest(name):
                calls = [argv[:3] if "-X" in argv else argv[:2] for _, argv in gh.asked()]
                after, direct, pr = calls[calls.index(["pr", "merge"]) + 1:], name == "direct", gh.pr(1)
                self.assertEqual(
                    (json.loads((run_dir / "run.json").read_text())["merged"], pr["state"], rig.branches(), after),
                    (True, "OPEN" if name == "queued" else "MERGED",
                     ["main", "release/next"] if direct else [CLI_BRANCH, "main", "release/next"],
                     [["api", f"repos/{rig.slug}/pulls/1"],
                      *([["api", "-X", "PATCH"], ["api", "-X", "DELETE"]] if direct else [])]))
                self.assertTrue("## How to revert" in pr["body"] if direct
                                else pr["body"] == (run_dir / "pr-body.md").read_text())


class CleanupNeedsTheDeliveryMerged(unittest.TestCase):
    def merge(self, read=(0, json.dumps(answer())), *, found=None, upstream="origin/main",
              url=URL, origin=repo()["clone_url"], **state):
        asked, logged = [], []
        lp = SimpleNamespace(state={"delivery_sha": DELIVERY, "branch": BRANCH, "merge_method": "squash", **state},
                             wt=Path("wt"), run_dir=Path("run"), cmds=[], write=lambda: None, log=logged.append)

        def gh(_cwd, *args, **_kw):
            self.assertTrue(found == "read" or lp.state.get("merged"))
            asked.append(args[args.index("-X") + 1] if "-X" in args else "read")
            if "-X" in args:
                self.assertEqual(args[args.index("-X") + 2], f"repos/{SLUG}/pulls/1" if asked[-1] == "PATCH" else
                                 f"repos/{SLUG}/git/refs/heads/{deliver.quote(lp.state['branch'], safe='')}")
            return read if asked[-1] == "read" else (0, "")

        git_side = origin if isinstance(origin, BaseException) else lambda *_a, **_k: origin
        with patch.object(gitcall, "gh", side_effect=gh), patch.object(gitcall, "git", side_effect=git_side), \
                patch.object(watch, "merge_record", return_value={}):
            self.assertTrue(deliver.merged(lp, url, lp.state["merge_method"], upstream) if found is None
                            else deliver.merged_anyway(lp, url, upstream, 1, "HTTP 502",
                                                       None if found == "read" else found))
        self.assertTrue(lp.state["merged"])
        return asked, [line for line in logged if line.startswith("WARN") and url in line]

    def test_confirmed_direct_reviewed_fork_rebase_and_recovered_merges(self):
        both, ghe = ["read", "PATCH", "DELETE"], repo(host="git.acme.test")
        for how, calls in (
                ({}, both),
                ({"read": answer({"repo": ghe}, base={"repo": ghe}),
                  "url": f"https://git.acme.test/{SLUG}/pull/1", "origin": ghe["clone_url"]}, both),
                ({"read": answer(base={"ref": "release"}), "upstream": "origin/release"}, both),
                ({"read": answer({"ref": JOINED}), "branch": JOINED}, both),
                ({"review_pr": URL, "delivery_source": {"ref": BRANCH, "repo": repo()}}, both),
                ({"read": BODILESS, "merge_method": "rebase"}, ["read", "DELETE"]),
                ({"found": BODILESS}, ["DELETE"])):
            self.assertEqual(self.merge((0, json.dumps(how.pop("read", answer()))), **how), (calls, []))
        # Independent eligibility: unusable body skips PATCH while base-owned DELETE still runs.
        for bad in (BODILESS, answer(body="bad\0")):
            calls, warned = self.merge((0, json.dumps(bad)))
            self.assertEqual((calls, len(warned)), (["read", "DELETE"], 1), warned)
        for fork, reported in ((repo("fork/widgets"), repo("fork/widgets")),
                               (LOCAL_FORK, LOCAL_FORK), (LOCAL_FORK, None)):
            pin = {"review_pr": URL, "delivery_source": {"ref": "main", "repo": fork}}
            reply = answer({"ref": "main", "repo": reported})
            self.assertEqual(self.merge((0, json.dumps(reply)), **pin), (["read", "PATCH"], []))
            reply.pop("body")
            calls, warned = self.merge((0, json.dumps(reply)), **pin)
            self.assertEqual((calls, len(warned)), (["read"], 1), warned)
            self.assertEqual(self.merge((0, json.dumps(reply)), merge_method="rebase", **pin), (["read"], []))
            self.assertEqual(self.merge(found=reply, **pin), ([], []))

    def test_unconfirmed_changed_fork_missing_source_and_malformed_replies(self):
        pinned_fork = {"review_pr": URL, "delivery_source": {"ref": "main", "repo": LOCAL_FORK}}
        changed_fork = repo("fork/widgets", clone_url="/two/fork/widgets.git")
        base_pin = {"ref": BRANCH, "repo": repo()}
        bad_receipts = ({"review_pr": URL}, {"review_pr": URL, "delivery_source": {"ref": BRANCH, "repo": SLUG}},
                        {"review_pr": URL, "delivery_source": BRANCH}, {"branch": base_pin},
                        {"branch": "release/next", "delivery_source": base_pin},
                        {"delivery_conflict": True}, {"delivery_origin": None})
        cases = (
            (answer(state="open", merged=False), {}), (answer({"sha": "a" * 40}), {}),
            (answer({"ref": "main", "repo": changed_fork}), pinned_fork),
            (answer({"ref": "main"}), pinned_fork),
            *((answer({"repo": None}), how) for how in ({}, {"review_pr": URL, "delivery_source": base_pin})),
            *((answer(), how) for how in bad_receipts),
            (answer({"ref": 123}), {"branch": "123"}), ((1, "HTTP 502"), {}), ((0, "<html>"), {}),
            (answer({"repo": []}), {"found": "read"}), (None, {"found": answer(state="open")}),
            (None, {"found": answer({"ref": "main", "repo": changed_fork}), **pinned_fork}))
        for read, how in cases:
            expected = [] if "found" in how and how["found"] != "read" else ["read"]
            calls, warned = self.merge(read if isinstance(read, tuple) else (0, json.dumps(read)), **how)
            self.assertEqual((calls, len(warned)), (expected, 1), warned)

    def test_failed_origin_lookup_declines_cleanup_on_both_merge_paths(self):
        for exc in (OSError("git failed to start"), gitcall.Stopped("git remote timed out")):
            for how, expected in (({}, ["read"]), ({"found": answer()}, []), ({"found": "read"}, ["read"])):
                calls, warned = self.merge(origin=exc, **how)
                self.assertEqual((calls, len(warned)), (expected, 1), warned)

    def test_http_502_retry_with_conflicting_fork_and_consistent_control(self):
        opened = lambda src: answer({"repo": src}, state="open", merged=False, mergeable=True, merge_commit_sha=None)
        pull, ref = f"repos/{SLUG}/pulls/1", f"repos/{SLUG}/git/refs/heads/fix%2Fapi"
        for mode in ("direct", "reviewed"):
            for recheck, consistent in ((repo(), True), (repo("other/widgets"), False)):
                with self.subTest(mode=mode, consistent=consistent):
                    actions, logged, errors = [], [], ["HTTP 502"]
                    reads = ([opened(repo())] if mode == "reviewed" else []) + [opened(recheck), answer()]
                    state = {"base": "main", "target": "origin/main", "pr": URL, "branch": BRANCH,
                             "merge_method": "squash", "review": {"head_sha": DELIVERY},
                             **({"review_pr": URL, "own_pr": True, "own_orchestrator": "opus",
                                 "branch": "review/1", "head_sha": DELIVERY} if mode == "reviewed" else {})}
                    lp = SimpleNamespace(state=state, wt=Path("wt"), run_dir=Path("run"), target="origin/main",
                                         cmds=[], write=lambda: None, log=logged.append)
                    fake_git = lambda _c, *a, **_k: (repo()["clone_url"] if a == ("remote", "get-url", "origin")
                                                     else "" if a[:2] == ("rev-parse", "--verify") else DELIVERY)

                    def fake_gh(_cwd, *args, **_kw):
                        if "-X" in args:
                            idx = args.index("-X")
                            actions.append(args[idx + 1:idx + 3])
                            if args[idx + 1] == "PATCH":
                                self.assertIn(f"git revert {answer()['merge_commit_sha']}", args[idx + 4])
                            return 0, ""
                        actions.append(args[:3] if args[:2] == ("pr", "merge") else args[:2])
                        if args[:2] == ("pr", "merge"):
                            return (1, errors.pop(0)) if errors else (0, "")
                        return 0, json.dumps(reads.pop(0))

                    with patch.multiple(deliver, join_line=lambda _lp, _u, fn: fn(), wait_checks=lambda *_a: True,
                                        require_review_pass=lambda *_a: None, merge_body=lambda *_a: [],
                                        remote_tip=lambda *_a: (0, DELIVERY, ""), git_push=lambda *_a: (0, "")), \
                            patch.multiple(gitcall, git=fake_git, fetch=lambda *_a: (0, ""), gh=fake_gh), \
                            patch.object(deliver.time, "sleep"), \
                            patch.object(roundloop, "integrate", return_value=True), \
                            patch.object(watch, "merge_record", return_value={}):
                        self.assertTrue(deliver.merge_own_pr(lp, URL) if mode == "reviewed"
                                        else deliver.push(lp) and deliver.do_merge(lp, URL, "origin/main"))
                    want = ([("api", pull)] if mode == "reviewed" else []) + [
                        ("pr", "merge", URL), ("api", pull), ("pr", "merge", URL), ("api", pull),
                        *([("PATCH", pull), ("DELETE", ref)] if consistent else [])]
                    self.assertEqual((lp.state["merged"], bool(lp.state.get("delivery_conflict")), actions, reads),
                                     (True, not consistent, want, []))
                    self.assertEqual(any("WARN left the description and head branch" in line for line in logged),
                                     not consistent)

    def test_numeric_or_malformed_branch_never_interpolates_a_git_ref(self):
        lp = SimpleNamespace(state={"delivery_sha": DELIVERY}, run_dir=Path("run"), write=lambda: None)
        for read in (answer({"ref": 123}, state="open"), answer({"ref": None}, state="open"),
                     answer({"ref": "a\0"}, state="open"), answer({"repo": repo(clone_url=123)}, state="open"),
                     answer({"repo": repo(clone_url=repo()["clone_url"] + "\0")}, state="open"),
                     {**answer(), "head": DELIVERY}, {**answer(), "base": "main"}, answer({"repo": SLUG}, state="open")):
            with patch.object(gitcall, "gh", return_value=(0, json.dumps(read))), \
                    patch.object(gitcall, "git_out", side_effect=AssertionError("called git")):
                self.assertRaises(config.Error, deliver.pr_head, Path("run"), URL)
                self.assertFalse(deliver.merged_anyway(lp, URL, "origin/main", 1, "HTTP 502"))
        with patch.object(gitcall, "git_out", side_effect=AssertionError("called git")):
            self.assertRaises(config.Error, deliver.push_pr_branch, lp, {"ref": 123, "repo": repo()}, DELIVERY)
        with tempfile.TemporaryDirectory() as root:
            where = Path(root, f"{SLUG}.git")
            gitcall.git(root, "init", "-q", "-b", "main", str(where))
            gitcall.git(where, "commit", "-q", "--allow-empty", "-m", "work", env=gitcall.STAMP)
            tip = gitcall.git(where, "rev-parse", "HEAD")
            for branch in ("123", JOINED):
                gitcall.git(where, "branch", branch)
                read = answer({"ref": branch, "repo": repo(clone_url=str(where))}, state="open", merged=False)
                with patch.object(gitcall, "gh", return_value=(0, json.dumps(read))):
                    self.assertEqual(deliver.pr_head(root, URL)["head"]["sha"], tip)


class AFailedDeleteWarnsOnlyItsStatus(unittest.TestCase):
    def test_terminal_then_leading_http_status_else_one_constant(self):
        kept, gone, unread, quiet = (0, "a" * 40, ""), (0, "", ""), (1, "", "refused"), "no HTTP status to report"
        cases = (((1, "gh: upstream HTTP 403 private example (HTTP 500)"), kept, "HTTP 500"),
                 ((1, '{"message": "Server Error"}gh: Server Error (HTTP 502)'), unread, "HTTP 502"),
                 ((1, "HTTP 404: Not Found (https://api.github.com/x)"), kept, "HTTP 404"),
                 ((1, "HTTP 599"), kept, "HTTP 599"),
                 *(((1, out), kept, quiet) for out in ("gh: HTTP 500: x", "x (HTTP 500) y", "x (HTTP 600)",
                                                      "HTTP 399:", "HTTP 5000", "x (HTTP \u0665\u0660\u0660)", "")),
                 ((None, "x (HTTP 500)"), kept, quiet), ((1, "x (HTTP 500)"), OSError("git failed"), quiet),
                 (OSError("gh failed to start"), kept, quiet), (gitcall.Stopped("gh timed out"), kept, quiet),
                 ((1, "gh: Reference does not exist (HTTP 422)"), gone, None), ((0, ""), kept, None))
        act = lambda value: {"side_effect": value} if isinstance(value, BaseException) else {"return_value": value}
        for gh, tip, reason in cases:
            with self.subTest(gh=gh, tip=tip):
                logged = []
                with patch.object(gitcall, "gh", **act(gh)), patch.object(deliver, "remote_tip", **act(tip)):
                    deliver.delete_head(SimpleNamespace(run_dir=Path("run"), log=logged.append), URL, answer())
                self.assertEqual(logged, [f"WARN could not delete the head branch of {URL}: {reason}"] if reason else [])


if __name__ == "__main__":
    unittest.main()
