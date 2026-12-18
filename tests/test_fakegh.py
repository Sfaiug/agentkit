"""The answer key's GitHub opens, checks and merges pull requests on the rig's bare origin, and a
passing run opens its PR, squash-merges the reviewed commit and cleans up.

What ak opened and merged is read off tests/fixtures/fakegh.py's state and the origin, so both
hold only if the fake answers each call as GitHub does and merges what GitHub would.  The run's
executor writes retry.txt and its reviewer passes it, through tests/fixtures/retry's adapters
with no model behind them.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, taskfile
from fixtures.akbin import AK, Home
from fixtures.fakegh import LOGGED_OUT, GitHub
from fixtures.gitrig import Rig

ADAPTERS = Path(__file__).resolve().parent / "fixtures" / "retry"


class PullRequests(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.rig, self.gh = Rig(self.home, "widgets"), GitHub(self.home)
        self.sha = self.rig.branch("fix-api", {"api.py": "x = 2\n"})

    def call(self, *args, code=0, cwd=None):
        done = self.home.run("gh", *args, cwd=cwd or self.rig.path)
        self.assertEqual(done.code, code, done.err)
        return done.out if code == 0 else done.err

    def test_a_pr_is_opened_once_from_a_pushed_branch_and_viewed_by_url_or_branch(self):
        body = self.home.write("body.md", "Fixes the api.\n")
        url = self.call("pr", "create", "--base", "main", "--head", "fix-api", "--title",
                        "Fix api", "--body-file", str(body)).strip()
        self.assertEqual(url, "https://github.com/acme/widgets/pull/1")
        self.assertEqual(self.rig.origin("rev-parse", "refs/pull/1/head"), self.sha)
        self.assertIn(url, self.call("pr", "create", "--head", "fix-api", "--title", "again",
                                     "--body", "", code=1))
        self.assertEqual(json.loads(self.call("pr", "list", "--json", "number,headRefName")),
                         [{"number": 1, "headRefName": "fix-api"}])
        view = json.loads(self.call("pr", "view", "fix-api", "--json",
                                    "number,body,headRefOid,mergeStateStatus,state"))
        self.assertEqual(view, {"number": 1, "body": "Fixes the api.\n", "headRefOid": self.sha,
                                "mergeStateStatus": "CLEAN", "state": "OPEN"})
        self.assertEqual(self.call("pr", "view", url, "--json", "url", "-q", ".url"), url + "\n")
        head = json.loads(self.call("api", "repos/acme/widgets/pulls/1"))["head"]
        self.assertEqual((head["ref"], head["sha"], head["repo"]["full_name"], head["repo"]["clone_url"]),
                         ("fix-api", self.sha, "acme/widgets", str(self.rig.bare)))
        self.assertTrue(head["repo"]["node_id"].startswith("R_"))

    def test_unsupported_pr_api_writes_are_refused_without_changing_state(self):
        self.gh.open_pr(self.rig, "fix-api")
        self.rig.branch("fix-docs", {"docs.txt": "work\n"})
        payload = self.home.write("patch.json", {"title": "changed"})
        pulls = "repos/acme/widgets/pulls"
        calls = [
            (pulls, "-X", "POST", "-f", "title=Docs", "-f", "head=fix-docs", "-f", "base=main"),
            (pulls, "-f", "title=Docs"),
            (pulls + "/1", "-X", "PATCH", "--input", str(payload)),
            (pulls + "/1", "--input", str(payload)),
            (pulls + "/1", "-X", "DELETE"),
            (pulls + "/1", "-X", "POST", "-f", "title=changed"),
            (pulls + "/1", "-X", "PATCH", "-f", "state=closed"),
            (pulls + "/1", "-X", "PATCH", "-f", "title=changed", "-f", "state=closed"),
            (pulls + "/1", "-X", "PATCH"),
            (pulls + "/1/reviews", "-X", "DELETE"),
        ]
        before = json.loads(self.gh.file.read_text())
        for args in calls:
            with self.subTest(args=args):
                self.call("api", *args, code=1)
                self.assertEqual(json.loads(self.gh.file.read_text()), before)

    def test_pr_api_get_does_not_edit_and_patch_updates_title_and_body(self):
        self.gh.open_pr(self.rig, "fix-api")
        pull = "repos/acme/widgets/pulls/1"
        before = json.loads(self.gh.file.read_text())
        self.call("api", pull, "-X", "GET", "-f", "title=ignored", "-f", "body=ignored")
        self.assertEqual(json.loads(self.gh.file.read_text()), before)
        body = self.home.write("body.md", "Updated body.\n")
        patched = json.loads(self.call("api", pull, "--method", "PATCH", "--raw-field",
                                       "title=Updated title", "--field", f"body=@{body}"))
        self.assertEqual((patched["title"], patched["body"]), ("Updated title", "Updated body.\n"))
        self.assertEqual((self.gh.pr(1)["title"], self.gh.pr(1)["body"]),
                         ("Updated title", "Updated body.\n"))

    def test_a_squash_merge_lands_one_commit_at_the_matched_head_and_deletes_the_branch(self):
        url = self.gh.open_pr(self.rig, "fix-api", title="Fix api", author="beta")
        rest = json.loads(self.call("api", "repos/acme/widgets/pulls/1"))
        self.assertEqual((rest["state"], rest["base"]["ref"], rest["head"]["sha"]),
                         ("open", "main", self.sha))
        self.assertEqual(json.loads(self.call("repo", "view", "--json", "viewerPermission")),
                         {"viewerPermission": "ADMIN"})
        self.assertIn("Head branch was modified",
                      self.call("pr", "merge", url, "--squash", "--match-head-commit", "0" * 40,
                                code=1))
        self.call("pr", "merge", url, "--squash", "--delete-branch", "--match-head-commit",
                  self.sha)
        merge = self.gh.pr(1)["merge"]
        self.assertEqual((merge["method"], merge["head"]), ("squash", self.sha))
        self.assertEqual(self.rig.branches(), ["main"])
        self.assertEqual(self.rig.origin("log", "-1", "--format=%s|%an|%P", "main"),
                         f"Fix api (#1)|beta|{self.rig.head('main^')}")
        self.assertEqual(json.loads(self.call("pr", "view", "1", "--json", "state,mergeCommit")),
                         {"state": "MERGED", "mergeCommit": {"oid": self.rig.head()}})
        self.assertIn("is merged", self.call("pr", "merge", url, "--merge", code=1))

    def test_graphql_update_refs_deletes_only_at_the_matching_oid(self):
        self.gh.open_pr(self.rig, "fix-api")
        repo_id = json.loads(self.call("api", "repos/acme/widgets/pulls/1"))["head"]["repo"]["node_id"]
        mutation = ("mutation($repositoryId:ID!,$name:GitRefname!,$beforeOid:GitObjectID!,$afterOid:GitObjectID!){"
                    "updateRefs(input:{repositoryId:$repositoryId,refUpdates:[{name:$name,beforeOid:$beforeOid,"
                    "afterOid:$afterOid}]}){clientMutationId}}")
        ask = lambda q, ref, *extra, code=0: self.call(
            "api", "graphql", "-f", f"query={q}", "-f", f"repositoryId={repo_id}",
            "-f", f"name=refs/heads/{ref}", *extra, "-f", f"afterOid={'0' * 40}", code=code)
        self.assertTrue(json.loads(ask(mutation, "fix-api", "-f", f"beforeOid={'a' * 40}")).get("errors"))
        ask(mutation.replace(",beforeOid:$beforeOid", ""), "fix-api", "-f", f"beforeOid={self.sha}", code=1)
        self.assertEqual(self.rig.head("fix-api"), self.sha)
        self.assertEqual(json.loads(ask(mutation, "fix-api", "-f", f"beforeOid={self.sha}")),
                         {"data": {"updateRefs": {"clientMutationId": None}}})
        self.assertEqual(self.rig.branches(), ["main"])
        self.assertTrue(json.loads(ask(mutation, "fix-api", "-f", f"beforeOid={self.sha}")).get("errors"))
        self.rig.branch("fix-uncond", {"api.py": "x = 3\n"})
        uncond = mutation.replace(",$beforeOid:GitObjectID!", "").replace(",beforeOid:$beforeOid", "")
        self.assertEqual(json.loads(ask(uncond, "fix-uncond")), {"data": {"updateRefs": {"clientMutationId": None}}})
        self.assertEqual(self.rig.branches(), ["main"])

    def test_a_required_check_holds_the_merge_until_it_passes(self):
        url = self.gh.open_pr(self.rig, "fix-api")
        self.gh.require("acme/widgets", "main", "build")
        self.gh.check(self.sha, "build", conclusion="failure")
        rules = json.loads(self.call("api", "--paginate", "repos/acme/widgets/rules/branches/main"))
        self.assertEqual(rules[0]["parameters"]["required_status_checks"], [{"context": "build"}])
        self.assertIn('"build"', self.call("pr", "merge", url, "--merge", code=1))
        self.gh.check(self.sha, "build")
        runs = json.loads(self.call("api", f"repos/acme/widgets/commits/{self.sha}/check-runs"))
        self.assertEqual([run["conclusion"] for run in runs["check_runs"]], ["failure", "success"])
        self.call("pr", "merge", url, "--merge")
        self.assertEqual(self.rig.origin("rev-parse", "main^2"), self.sha)
        self.assertEqual(self.rig.branches(), ["fix-api", "main"])

    def test_reviews_and_comments_keep_their_text_and_search_finds_the_viewer_s_prs(self):
        url = self.gh.open_pr(self.rig, "fix-api", author="beta")
        review = self.home.write("review.md", "Looks right.\n")
        self.call("api", "repos/acme/widgets/pulls/1/reviews", "--method", "POST", "-f",
                  f"commit_id={self.sha}", "-f", "event=COMMENT", "-F", f"body=@{review}")
        self.call("pr", "comment", url, "--body", "thanks")
        pr = self.gh.pr(1)
        self.assertEqual([(r["author"]["login"], r["state"], r["body"], r["commit"]["oid"])
                          for r in pr["reviews"]], [("acme", "COMMENTED", "Looks right.\n",
                                                     self.sha)])
        self.assertEqual([c["body"] for c in pr["comments"]], ["thanks"])
        self.assertEqual(self.call("api", "user", "-q", ".login"), "acme\n")
        found = json.loads(self.call("api", "search/issues?q=is:pr+is:open+author:@me"))
        self.assertEqual(found["items"], [])
        self.gh.edit(1, author={"login": "acme"})
        found = json.loads(self.call("api", "search/issues?q=is:pr+is:open+author:@me"))
        self.assertEqual([item["pull_request"]["html_url"] for item in found["items"]], [url])

    def test_without_push_rights_a_fork_carries_the_branch_and_keeps_it_after_a_merge(self):
        upstream = Rig(self.home, "gadgets", owner="beta")
        upstream.branch("fix-api", {"api.py": "x = 3\n"}, push=False)
        repo = json.loads(self.call("repo", "view", "--json", "nameWithOwner,viewerPermission",
                                    cwd=upstream.path))
        self.assertEqual(repo, {"nameWithOwner": "beta/gadgets", "viewerPermission": "READ"})
        self.call("repo", "fork", "--remote", "--remote-name", "fork", cwd=upstream.path)
        self.home.run("git", "-C", str(upstream.path), "push", "-q", "fork", "fix-api")
        url = self.call("pr", "create", "--repo", "beta/gadgets", "--head", "acme:fix-api",
                        "--title", "Fix api", "--body", "", cwd=upstream.path).strip()
        self.assertEqual(self.gh.pr(1, "beta/gadgets")["head"], "acme/gadgets:fix-api")
        self.call("pr", "merge", url, "--rebase", "--delete-branch")
        self.assertIn("api.py", upstream.files())
        fork = self.home.root / "remotes/acme/gadgets.git"
        self.assertTrue(self.home.run("git", "-C", str(fork), "rev-parse", "fix-api").out)

    def test_a_scripted_reply_comes_first_and_every_call_is_logged(self):
        self.gh.reply("", err=LOGGED_OUT, code=4, times=1)
        self.assertEqual(self.call("api", "user", code=4), LOGGED_OUT)
        self.assertEqual(json.loads(self.call("api", "user")), {"login": "acme"})
        self.assertIn("unexpected", self.call("release", "list", code=1))
        self.assertEqual(self.home.calls("gh"), [["api", "user"], ["api", "user"],
                                                 ["release", "list"]])

class PassingRun(unittest.TestCase):
    def test_the_reviewed_commit_is_squash_merged_and_its_branch_and_worktree_go(self):
        home = Home()
        self.addCleanup(home.close)
        rig, gh = Rig(home, "widgets"), GitHub(home)
        akconfig.write(home, ["opus", "astra"])
        task = taskfile.write(home, rig.path, front={"rounds": 1})
        done = home.ak("run", str(task), "--exec", "opus", "--review", "astra",
                       env={"AGENTKIT_ADAPTER_DIR": str(ADAPTERS), "AK_BIN": AK}, timeout=600)
        self.assertEqual(done.code, 0, done.out + done.err)

        [pr] = gh.prs()
        run = json.loads((taskfile.only_run(home) / "run.json").read_text())
        self.assertEqual((pr["state"], pr["baseRefName"], pr["headRefName"]),
                         ("MERGED", "main", run["branch"]))
        merge = pr["merge"]
        self.assertEqual((merge["method"], merge["match"], merge["head"]),
                         ("squash", run["review"]["head_sha"], merge["match"]))
        self.assertEqual(rig.origin("rev-parse", f"{merge['head']}^{{tree}}"),
                         rig.origin("rev-parse", "main^{tree}"))
        self.assertEqual((rig.head(), rig.origin("show", "main:retry.txt")),
                         (merge["commit"], "hello"))
        self.assertEqual(rig.branches(), ["main"])
        self.assertFalse(Path(run["worktree"]).exists())
        self.assertNotIn(run["branch"], rig.branches(remote=False))


if __name__ == "__main__":
    unittest.main()
