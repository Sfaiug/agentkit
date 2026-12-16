"""One REST reply must identify the original delivery before either cleanup action."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import deliver

SLUG, BRANCH, SHA = "acme/widgets", "fix/api", "d" * 40
URL = f"https://github.com/{SLUG}/pull/1"


def repo(name=SLUG, host="github.com", **fields):
    return {"full_name": name, "clone_url": f"https://{host}/{name}.git", **fields}


def answer(head=(), base=(), **fields):
    return {"number": 1, "state": "closed", "merged": True, "merge_commit_sha": "c" * 40, "body": "Adds it.",
            "head": {"sha": SHA, "ref": BRANCH, "repo": repo(), **dict(head)},
            "base": {"ref": "main", "repo": repo(), **dict(base)}, **fields}


class MergeFacts(unittest.TestCase):
    def check(self, expected, current, **facts):
        inputs = dict(url=URL, origin=repo()["clone_url"], sha=SHA, target="main",
                      source=BRANCH, revert=True, current=current)
        inputs.update(facts)
        before = deepcopy(inputs)
        self.assertIs(deliver.landed(**inputs), expected, before)
        self.assertEqual(inputs, before)

    def test_direct_and_reviewed_branches(self):
        self.check(True, answer())
        self.check(True, answer(), revert=False)
        self.check(True, answer(), source={"ref": BRANCH, "repo": repo("Acme/Widgets")})
        for ref in ("123", "fix/👩\u200d💻"):
            self.check(True, answer({"ref": ref}, {"ref": "release/next"}), source=ref, target="release/next")

    def test_head_and_merge_use_the_same_object_format(self):
        for size in (40, 64):
            sha = "a" * size
            for other in (40, 64):
                reply = answer({"sha": sha}, merge_commit_sha="b" * other)
                for revert in (True, False):
                    self.check(size == other, reply, sha=sha, revert=revert)

    def test_github_and_enterprise_remotes(self):
        for origin in ("git@github.com:Acme/Widgets.git", "https://github.com/acme/widgets",
                       "https://git@github.com:443/acme/widgets.git"):
            self.check(True, answer(), origin=origin)
        host = "git.acme.test"
        sides = {"repo": repo(host=host)}
        self.check(True, answer(sides, sides), url=f"https://{host}/{SLUG}/pull/1/",
                   origin=f"ssh://git@{host}:22/{SLUG}.git")
        self.check(False, answer(sides, sides), origin=repo(host=host)["clone_url"])
        self.check(False, answer(sides))

    def test_https_port_is_part_of_the_repository_address(self):
        host = "git.acme.test"
        default, mirror = host + ":443", host + ":8443"
        for requested, origin, reported, expected in (
                (host, mirror, host, False), (mirror, host, mirror, False), (mirror, mirror, mirror, True),
                (host, host, mirror, False), (default, host, host, True), (host, default, default, True)):
            sides = {"repo": repo(host=reported)}
            with self.subTest(requested=requested, origin=origin, reported=reported):
                self.check(expected, answer(sides, sides), url=f"https://{requested}/{SLUG}/pull/1",
                           origin=repo(host=origin)["clone_url"], revert=False)

    def test_an_explicit_pr_url_must_agree_even_for_a_local_origin(self):
        origin = f"/srv/original/{SLUG}.git"
        sides = {"repo": repo(clone_url=origin)}
        same = "https://GitHub.com:443/Acme/Widgets/pull/1/"
        for reported in (URL, same, URL[:-1] + "2", URL.replace("github.com", "elsewhere.test"),
                         URL.replace("acme", "other"), None, [], "\ud800"):
            with self.subTest(reported=reported):
                self.check(reported in (URL, same), answer(sides, sides, html_url=reported),
                           origin=origin, revert=False)

    def test_same_slug_does_not_make_two_bare_repositories_one(self):
        origin = f"/srv/original/{SLUG}.git"
        ours = {"repo": repo(clone_url=origin)}
        copy = {"repo": repo(clone_url=f"/srv/copy/{SLUG}.git")}
        self.check(True, answer(ours, ours), origin=origin)
        self.check(False, answer(copy, ours), origin=origin)
        self.check(False, answer(copy, copy), origin=origin)
        self.check(False, answer(ours, ours), origin=origin, source={"ref": BRANCH, **copy})
        self.check(False, answer(), origin=origin)
        self.check(False, answer(ours, ours))

    def test_only_a_pinned_fork_may_share_the_target_name_or_disappear(self):
        for fork in (repo("fork/widgets"), repo("fork/widgets", clone_url="/srv/fork/widgets.git")):
            source = {"ref": "main", "repo": fork}
            for reported in (fork, None):
                reply = answer({"ref": "main", "repo": reported})
                self.check(True, reply, source=source)
                self.check(False, reply, source=source, revert=False)
            self.check(False, answer({"ref": "main"}), source=source)
            self.check(False, answer({"repo": fork}), source=source)
            self.check(False, answer({"ref": "main", "repo": repo("other/widgets")}), source=source)
            missing = answer({"ref": "main"})
            del missing["head"]["repo"]
            self.check(False, missing, source=source)
        for source in (BRANCH, {"ref": BRANCH, "repo": repo()}):
            self.check(False, answer({"repo": None}), source=source)
        self.check(False, answer({"ref": "main"}), source="main")
        self.check(False, answer({"ref": "main"}), source={"ref": "main", "repo": repo()})

    def test_a_reviewed_fork_keeps_its_original_address(self):
        fork = repo("fork/widgets", clone_url="/one/fork/widgets.git")
        source = {"ref": BRANCH, "repo": fork}
        for changed in (repo("fork/widgets"), repo("fork/widgets", clone_url="/two/fork/widgets.git")):
            self.check(False, answer({"repo": changed}), source=source)
        for clone in ("/bad\0root/fork/widgets.git", "/bad\ud800/fork/widgets.git", "/one/other/widgets.git",
                      "/one/other:fork/widgets.git",
                      "https://elsewhere.test/fork/widgets.git", " ", None, []):
            bad = {"repo": repo("fork/widgets", clone_url=clone)}
            self.check(False, answer(bad), source={"ref": BRANCH, **bad})
            self.check(False, answer({"repo": None}), source={"ref": BRANCH, **bad})

    def test_description_needed_only_when_extending_it(self):
        for body in (None, "", "Already here.\n"):
            self.check(True, answer(body=body))
        missing = answer()
        del missing["body"]
        for reply in (missing, answer(body=False), answer(body="bad\0"), answer(body="\ud800")):
            self.check(False, reply)
            self.check(True, reply, revert=False)

    def test_queued_changed_and_incomplete_replies(self):
        for reply in (None, [], "merged", answer(state="open"), answer(merged=False), answer(merged=1),
                      answer(number=2), answer(number=True), answer(number=1.0), answer(number="1"),
                      answer({"sha": "a" * 40}), answer({"ref": "other"}), answer(base={"ref": "release"}),
                      answer({"repo": repo("other/widgets")}), answer(base={"repo": repo("other/widgets")}),
                      answer({"repo": repo(full_name=" ")}), answer(base={"repo": repo(clone_url=" ")}),
                      answer({"repo": repo(clone_url=repo("other/widgets")["clone_url"])})):
            self.check(False, reply)
        for key in ("head", "base", "head.repo", "base.repo", "head.repo.full_name", "base.repo.clone_url"):
            reply = answer()
            parent, path = reply, key.split(".")
            for part in path[:-1]:
                parent = parent[part]
            parent[path[-1]] = []
            self.check(False, reply)
            del parent[path[-1]]
            self.check(False, reply)

    def test_matching_unusable_values_are_still_unusable(self):
        for ref in (123, None, False, [], {}, "", " ", "a b", "a..b", "a\0", "\ud800", "a/.hidden"):
            self.check(False, answer({"ref": ref}), source=ref)
            self.check(False, answer({"ref": ref}), source={"ref": ref, "repo": repo()})
            self.check(False, answer(base={"ref": ref}), target=ref)
        for sha in (None, [], "", "0" * 40, "0" * 64, "a" * 39, "a" * 41, "g" * 40):
            self.check(False, answer({"sha": sha}), sha=sha)
            self.check(False, answer(merge_commit_sha=sha))
        self.check(False, answer(number=0), url=URL[:-1] + "0")

    def test_bad_delivery_facts(self):
        for value in (None, 1, {}, [], " ", "https://[bad", "\ud800"):
            for key in ("url", "origin", "source", "revert"):
                self.check(False, answer(), **{key: value})
        for origin in (repo("other/widgets")["clone_url"], repo(host="elsewhere.test")["clone_url"],
                       "github.com/acme/widgets", "https://github.com:bad/acme/widgets.git"):
            self.check(False, answer(), origin=origin)
        for url in (URL.replace("https", "http"), URL.replace("acme", "other"), URL + "?changed",
                    URL.replace("github.com", "[bad"), URL.replace("github", "git\nhub")):
            self.check(False, answer(), url=url)


if __name__ == "__main__":
    unittest.main()
