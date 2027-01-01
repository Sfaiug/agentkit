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
from test_delivery_merge_facts import BRANCH, SHA as DELIVERY, SLUG, URL, answer as _answer, repo as _repo
from test_key_merge_call_only_merges import BRANCH as CLI_BRANCH, queued


def repo(name=SLUG, host="github.com", **fields):
    return _repo(name, host, **{"node_id": f"R_{name.lower()}", **fields})


def answer(head=(), base=(), **fields):
    return _answer({"repo": repo(), **dict(head)}, {"repo": repo(), **dict(base)}, **fields)

JOINED = "fix/\U0001f469\u200d\U0001f4bb"
LOCAL_FORK = {"full_name": "fork/widgets", "clone_url": "/one/fork/widgets.git"}
BODILESS = {key: value for key, value in answer().items() if key != "body"}
DELETED_OK = json.dumps({"data": {"updateRefs": {"clientMutationId": None}}})
EXPECTED_MUTATION = (
    "mutation($repositoryId:ID!,$name:GitRefname!,$beforeOid:GitObjectID!,$afterOid:GitObjectID!){"
    "updateRefs(input:{repositoryId:$repositoryId,"
    "refUpdates:[{name:$name,beforeOid:$beforeOid,afterOid:$afterOid}]}){clientMutationId}}")
CLI_CASES = {"direct": None, "advanced": None, "queued": None, "copy head": ("head",),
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
            if name == "advanced":
                gh.advance_on_merge()
            if name == "queued":
                queued(gh, rig)
            if over is not None:
                gh.reply(f"api --hostname github.com repos/{rig.slug}/pulls/1",
                         over={s: {"repo": {"clone_url": str(copy)}} for s in over} if isinstance(over, tuple) else over)
            akconfig.write(home, ["opus", "astra"])
            fakeadapter.install(home, claude="work", codex="pass")
            home.ak("run", str(taskfile.write(home, rig.path)), timeout=300)
            cls.runs[name] = rig, gh, taskfile.only_run(home)

    def test_real_cli_direct_queued_and_changed_merges(self):
        for name, (rig, gh, run_dir) in self.runs.items():
            with self.subTest(name):
                raw = [argv for _, argv in gh.asked()]
                calls = [argv[:5] if "-X" in argv else argv[:4] if "--hostname" in argv else argv[:2] for argv in raw]
                idx = calls.index(["pr", "merge"]) + 1
                after, direct, advanced, pr = calls[idx:], name == "direct", name == "advanced", gh.pr(1)
                confirmed = direct or advanced
                self.assertEqual(
                    (json.loads((run_dir / "run.json").read_text())["merged"], pr["state"], rig.branches(), after),
                    (True, "OPEN" if name == "queued" else "MERGED",
                     ["main", "release/next"] if direct else [CLI_BRANCH, "main", "release/next"],
                     [["api", "--hostname", "github.com", f"repos/{rig.slug}/pulls/1"],
                      *([["api", "--hostname", "github.com", "-X", "PATCH"],
                         ["api", "--hostname", "github.com", "graphql"]] if confirmed else [])]))
                self.assertTrue("## How to revert" in pr["body"] if confirmed
                                else pr["body"] == (run_dir / "pr-body.md").read_text())
                if confirmed:
                    self.assertEqual(raw[idx + 2], [
                        "api", "--hostname", "github.com", "graphql", "-f", f"query={EXPECTED_MUTATION}",
                        "-f", f"repositoryId={fakegh._repo_id(rig.slug)}", "-f", f"name=refs/heads/{CLI_BRANCH}",
                        "-f", f"beforeOid={pr['merge']['head']}", "-f", f"afterOid={'0' * 40}"])
                    warns = [line.split("] ", 1)[-1] for line in (run_dir / "log.txt").read_text().splitlines()
                             if "WARN could not delete the head branch" in line]
                    self.assertEqual(warns, [f"WARN could not delete the head branch of {pr['url']}: "
                                             "no HTTP status to report"] if advanced else [])
                    if advanced:
                        self.assertEqual(rig.head(CLI_BRANCH), pr["merge"]["advanced"])
                        self.assertNotEqual(pr["merge"]["advanced"], pr["merge"]["head"])


class CleanupNeedsTheDeliveryMerged(unittest.TestCase):
    def merge(self, read=(0, json.dumps(answer())), *, found=None, upstream="origin/main",
              url=URL, origin=repo()["clone_url"], **state):
        asked, logged = [], []
        lp = SimpleNamespace(state={"delivery_sha": DELIVERY, "branch": BRANCH, "merge_method": "squash", **state},
                             wt=Path("wt"), run_dir=Path("run"), cmds=[], write=lambda: None, log=logged.append)

        def gh(_cwd, *args, **kw):
            self.assertTrue(found == "read" or lp.state.get("merged"))
            prefix = deliver.pr_parts(url)[0]
            self.assertEqual(prefix[:2], ("api", "--hostname"))
            if "graphql" in args:
                self.assertTrue(kw.get("once"))
                self.assertEqual(args, (
                    *prefix, "graphql", "-f", f"query={EXPECTED_MUTATION}",
                    "-f", f"repositoryId={repo()['node_id']}", "-f", f"name=refs/heads/{lp.state['branch']}",
                    "-f", f"beforeOid={lp.state['delivery_sha']}", "-f", f"afterOid={'0' * 40}"))
                asked.append("DELETE")
                return 0, DELETED_OK
            self.assertEqual(args[:len(prefix)], prefix)
            rest = args[len(prefix):]
            asked.append(rest[1] if rest[0] == "-X" else "read")
            if rest[0] == "-X":
                self.assertEqual(rest[:3], ("-X", "PATCH", f"repos/{SLUG}/pulls/1"))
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
        pull = f"repos/{SLUG}/pulls/1"
        delete_call = ("graphql", f"repositoryId={repo()['node_id']}", f"name=refs/heads/{BRANCH}",
                       f"beforeOid={DELIVERY}", f"afterOid={'0' * 40}")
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

                    def fake_gh(_cwd, *args, **kw):
                        if "-X" in args:
                            idx = args.index("-X")
                            actions.append(args[idx + 1:idx + 3])
                            if args[idx + 1] == "PATCH":
                                self.assertIn(f"git revert {answer()['merge_commit_sha']}", args[idx + 4])
                            return 0, ""
                        if args[:4] == ("api", "--hostname", "github.com", "graphql"):
                            self.assertTrue(kw.get("once"))
                            self.assertEqual(args[5], f"query={EXPECTED_MUTATION}")
                            actions.append(("graphql", args[7], args[9], args[11], args[13]))
                            return 0, DELETED_OK
                        actions.append(args[:3] if args[:2] == ("pr", "merge") else args[:4] if "--hostname" in args else args[:2])
                        if args[:2] == ("pr", "merge"):
                            return (1, errors.pop(0)) if errors else (0, "")
                        return 0, json.dumps(reads.pop(0))

                    with patch.multiple(deliver, require_health=lambda lp, tip=None: None,
                                        join_line=lambda _lp, _u, fn: fn(), wait_checks=lambda *_a: True,
                                        require_review_pass=lambda *_a: None, merge_body=lambda *_a: [],
                                        remote_tip=lambda *_a, **_kw: (0, DELIVERY, ""), git_push=lambda *_a: (0, "")), \
                            patch.multiple(gitcall, git=fake_git, fetch=lambda *_a: (0, ""), gh=fake_gh), \
                            patch.object(deliver.time, "sleep"), \
                            patch.object(roundloop, "integrate", return_value=True), \
                            patch.object(watch, "merge_record", return_value={}):
                        self.assertTrue(deliver.merge_own_pr(lp, URL) if mode == "reviewed"
                                        else deliver.push(lp) and deliver.do_merge(lp, URL, "origin/main"))
                    read_call = ("api", "--hostname", "github.com", pull)
                    want = ([read_call] if mode == "reviewed" else []) + [
                        ("pr", "merge", URL), read_call, ("pr", "merge", URL), read_call,
                        *([("PATCH", pull), delete_call] if consistent else [])]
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
                    patch.object(gitcall, "tool_run", side_effect=AssertionError("called git")):
                self.assertRaises(config.Error, deliver.pr_head, Path("run"), URL)
                self.assertFalse(deliver.merged_anyway(lp, URL, "origin/main", 1, "HTTP 502"))
        with patch.object(gitcall, "git_out", side_effect=AssertionError("called git")):
            self.assertRaises(config.Error, deliver.push_pr_branch, lp, {"ref": 123, "repo": repo()}, DELIVERY, DELIVERY)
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


    def test_post_merge_confirmation_and_cleanup_pin_the_pr_host(self):
        for host, pinned in (("github.com", "github.com"), ("github.com:443", "github.com"),
                             ("github.com.", "github.com"), ("GitHub.com:443", "github.com"),
                             ("git.acme.test", "git.acme.test"), ("git.acme.test:443", "git.acme.test"),
                             ("git.acme.test.", "git.acme.test."), ("git.acme.test.:443", "git.acme.test.")):
            with self.subTest(host=host):
                pr_url = f"https://{host}/{SLUG}/pull/1"
                self.assertEqual(deliver.pr_parts(pr_url),
                                 (("api", "--hostname", pinned), "acme", "widgets", "1"))
                side = {"repo": repo(host=host, node_id=repo()["node_id"])}
                self.assertEqual(
                    self.merge((0, json.dumps(answer(side, side))), url=pr_url, origin=side["repo"]["clone_url"]),
                    (["read", "PATCH", "DELETE"], []))
        for bad_url in (None, 123, URL + "\0", URL + "\ud800", URL.replace("https", "http"),
                        URL + "?", URL + "#", "https://[bad/acme/widgets/pull/1",
                        "https://git\nhub.com/acme/widgets/pull/1", "https://:pass@github.com/acme/widgets/pull/1",
                        f"https://git.acme.test:/{SLUG}/pull/1", f"https://git.acme.test:0/{SLUG}/pull/1",
                        f"https://git.acme.test:8443/{SLUG}/pull/1", f"https://-bad.test/{SLUG}/pull/1",
                        f"https://git.acme.test../{SLUG}/pull/1"):
            with self.subTest(bad_url=bad_url):
                self.assertIsNone(deliver.pr_parts(bad_url))
        # Non-default port cannot use gh --hostname: merged and say_how_to_revert warn without calling gh.
        mirror_url = f"https://git.acme.test:8443/{SLUG}/pull/1"
        side = {"repo": repo(host="git.acme.test:8443", node_id="R_mirror")}
        logged = []
        lp = SimpleNamespace(state={"delivery_sha": DELIVERY, "branch": BRANCH, "delivery_origin": side["repo"]["clone_url"]},
                             wt=Path("wt"), run_dir=Path("run"), cmds=[], write=lambda: None, log=logged.append)
        with patch.object(gitcall, "gh", side_effect=AssertionError("called gh")), \
                patch.object(watch, "merge_record", return_value={}):
            self.assertTrue(deliver.merged(lp, mirror_url, "squash", "origin/main"))
            deliver.say_how_to_revert(lp, mirror_url, "squash", answer(side, side))
        self.assertEqual(len([line for line in logged if line.startswith("WARN") and mirror_url in line]), 2, logged)


class AFailedDeleteWarnsOnlyItsStatus(unittest.TestCase):
    def test_terminal_then_leading_http_status_else_one_constant(self):
        kept, gone, unread, quiet = (0, "a" * 40, ""), (0, "", ""), (1, "", "refused"), "no HTTP status to report"
        gql_err = json.dumps({"data": {"updateRefs": None}, "errors": [{"message": "Reference cannot be updated"}]})
        gql_partial = json.dumps({"data": {"updateRefs": {"clientMutationId": None}},
                                  "errors": [{"message": "HTTP 500: private example"}]})
        cases = (((1, "gh: upstream HTTP 403 private example (HTTP 500)"), kept, "HTTP 500"),
                 ((1, '{"message": "Server Error"}gh: Server Error (HTTP 502)'), unread, "HTTP 502"),
                 ((1, "HTTP 404: Not Found (https://api.github.com/x)"), kept, "HTTP 404"),
                 ((1, "HTTP 599"), kept, "HTTP 599"),
                 *(((1, out), kept, quiet) for out in ("gh: HTTP 500: x", "x (HTTP 500) y", "x (HTTP 600)",
                                                      "HTTP 399:", "HTTP 5000", "x (HTTP \u0665\u0660\u0660)",
                                                      "", DELETED_OK)),
                 *(((0, out), kept, quiet) for out in (
                     "", "not json", "{}", '{"data":{"updateRefs":null}}', '{"data":{"updateRefs":{}}}',
                     '{"data":{"updateRefs":{"clientMutationId":12}}}',
                     '{"data":{"updateRefs":{"clientMutationId":null}},"errors":null}',
                     '{"data":{"updateRefs":{"clientMutationId":null}},"errors":[]}',
                     gql_err, gql_partial, "HTTP 500: private example")),
                 ((None, "x (HTTP 500)"), kept, quiet), ((1, "x (HTTP 500)"), OSError("git failed"), quiet),
                 (OSError("gh failed to start"), kept, quiet), (gitcall.Stopped("gh timed out"), kept, quiet),
                 ((1, "gh: Reference does not exist (HTTP 422)"), gone, None), ((0, gql_err), gone, None),
                 ((0, DELETED_OK), AssertionError("read remote"), None),
                 ((0, '{"data":{"updateRefs":{"clientMutationId":"ok"}}}'), AssertionError("read remote"), None))
        act = lambda value: {"side_effect": value} if isinstance(value, BaseException) else {"return_value": value}
        for gh, tip, reason in cases:
            with self.subTest(gh=gh, tip=tip):
                logged = []
                with patch.object(gitcall, "gh", **act(gh)), patch.object(deliver, "remote_tip", **act(tip)):
                    deliver.delete_head(SimpleNamespace(run_dir=Path("run"), log=logged.append), URL, answer())
                self.assertEqual(logged, [f"WARN could not delete the head branch of {URL}: {reason}"] if reason else [])

    def test_delete_head_uses_pr_host_and_declines_uncertain_identity_or_unsupported_format(self):
        for host, pinned in (("github.com", "github.com"), ("github.com.", "github.com"),
                             ("git.acme.test:443", "git.acme.test"), ("git.acme.test.", "git.acme.test.")):
            pr_url, side = f"https://{host}/{SLUG}/pull/1", {"repo": repo(host=host, node_id="R_host")}
            calls, logged = [], []
            with patch.object(gitcall, "gh", side_effect=lambda _, *a, **k: (calls.append((a, k)) or (0, DELETED_OK))), \
                    patch.object(deliver, "remote_tip", side_effect=AssertionError("read remote")):
                deliver.delete_head(SimpleNamespace(run_dir=Path("run"), log=logged.append), pr_url, answer(side, side))
            self.assertEqual((logged, calls), ([], [(
                ("api", "--hostname", pinned, "graphql", "-f", f"query={EXPECTED_MUTATION}",
                 "-f", "repositoryId=R_host", "-f", f"name=refs/heads/{BRANCH}",
                 "-f", f"beforeOid={DELIVERY}", "-f", f"afterOid={'0' * 40}"), {"once": True})]))
        no_id = {k: v for k, v in repo().items() if k != "node_id"}
        bad_cases = (
            (URL, answer({"repo": no_id}, {"repo": no_id})),
            (URL, answer({"repo": repo(node_id="R_head")}, {"repo": repo(node_id="R_base")})),
            *((URL, answer({"repo": repo(node_id=bad)}, {"repo": repo(node_id=bad)}))
              for bad in ("", " ", None, 123, "R_acme\n", "R_acme\0", "-R_acme", "bad id")),
            (URL, answer({"repo": repo("fork/widgets", node_id="R_acme")}, {"repo": repo(node_id="R_acme")})),
            (URL, answer({"repo": None})),
            *((URL, answer({"sha": bad})) for bad in ("a" * 64, "0" * 40, "a" * 39, "A" * 40, None)),
            *((URL, answer({"ref": bad})) for bad in ("", "HEAD", "-x", "a..b", "main", 123)),
            *((bad_url, answer()) for bad_url in (
                URL.replace("https", "http"), "https://[bad/acme/widgets/pull/1", f"https://git.acme.test:8443/{SLUG}/pull/1",
                f"https://git.acme.test:0/{SLUG}/pull/1", f"https://-bad.test/{SLUG}/pull/1",
                f"https://git.acme.test../{SLUG}/pull/1")))
        for url, current in bad_cases:
            with self.subTest(url=url, current=current):
                logged = []
                with patch.object(gitcall, "gh", side_effect=AssertionError("called gh")), \
                        patch.object(deliver, "remote_tip", side_effect=AssertionError("read remote")):
                    deliver.delete_head(SimpleNamespace(run_dir=Path("run"), log=logged.append), url, current)
                self.assertEqual(logged, [f"WARN could not delete the head branch of {url}: no HTTP status to report"])
        # Confirmed SHA-256 merge stays merged and keeps its revert note while declining 40-zero updateRefs.
        sha256 = "a" * 64
        calls, warned = CleanupNeedsTheDeliveryMerged().merge(
            (0, json.dumps(answer({"sha": sha256}, merge_commit_sha="b" * 64))), delivery_sha=sha256)
        self.assertEqual((calls, warned), (["read", "PATCH"], [
            f"WARN could not delete the head branch of {URL}: no HTTP status to report"]))

    def test_unicode_whitespace_and_line_separator_branches_keep_their_ls_remote_names(self):
        with akbin.Home() as home:
            rig = gitrig.Rig(home)
            sides = {"repo": repo(node_id="R_acme", clone_url=str(rig.bare))}
            for branch in ("fix/next\u00a0", "fix/next\u2028task", "fix/next\u2028"):
                with self.subTest(branch=branch):
                    sha = rig.branch(branch)
                    open_pr = answer({**sides, "ref": branch, "sha": sha}, sides, state="open", merged=False)
                    with patch.object(gitcall, "gh", return_value=(0, json.dumps(open_pr))):
                        self.assertEqual(deliver.pr_head(rig.path, URL)["head"]["sha"], sha)
                    current = answer({**sides, "ref": branch, "sha": sha}, sides)
                    logged = []
                    with patch.object(gitcall, "gh", return_value=(1, "HTTP 500: server error")):
                        deliver.delete_head(SimpleNamespace(run_dir=rig.path, log=logged.append), URL, current)
                    self.assertEqual((rig.head(branch), logged), (
                        sha, [f"WARN could not delete the head branch of {URL}: HTTP 500"]))
                    rig.origin("update-ref", "-d", f"refs/heads/{branch}")
                    logged.clear()
                    with patch.object(gitcall, "gh", return_value=(1, "HTTP 500: server error")):
                        deliver.delete_head(SimpleNamespace(run_dir=rig.path, log=logged.append), URL, current)
                    self.assertEqual(logged, [])


if __name__ == "__main__":
    unittest.main()
