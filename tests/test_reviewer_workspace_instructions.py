"""A reviewer whose harness loads the checkout's instruction files finds them as the base has them.

Offline: an invented harness declaring two names, run through `turns.call_retrying` in the box,
whose fake adapter records what it finds where it starts and hands in the findings it is given.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gitcall, turns, usage, worker

ADAPTER = f"#!{sys.executable}\nAK = {str(REPO / 'bin/ak')!r}\n" + r'''
import json, os, pathlib, subprocess, sys
state, out = pathlib.Path(os.environ["RULES_FIXTURE"]), pathlib.Path(sys.argv[6])
os.chdir(sys.argv[4])
def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout
found = {}
for here, _, names in os.walk("."):
    for path in (pathlib.Path(here, name) for name in names):
        if ".git" not in path.parts:
            found[str(path)] = f"-> {os.readlink(path)}" if path.is_symlink() else path.read_text()
said = {"files": found, "prompt": pathlib.Path(sys.argv[5]).read_text(),
        "status": git("status", "--short"), "diff": git("diff", "origin/main...HEAD"), "answers": [],
        "sub": git("-C", "sub", "rev-parse", "--show-toplevel").strip() if pathlib.Path("sub/.git").exists() else "",
        "git_env": {k: os.environ[k] for k in (
            "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE",
            "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_CONFIG", "GIT_CONFIG_COUNT") if k in os.environ}}
for site, quote in json.loads((state / "findings.json").read_text()):
    done = subprocess.run([sys.executable, AK, "hand-in", "finding", site, "wrong rule",
                           "misleads workers", "--quote", quote], capture_output=True, text=True)
    said["answers"].append([done.returncode, done.stderr])
(state / "said.json").write_text(json.dumps(said))
(out / "final.md").write_text("Reviewed.")
'''


class ReviewerWorkspaceInstructions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-workspace-rules-", dir=REPO)))
        adapters, self.state = self.root / "adapters", self.root / "state"
        for folder in (adapters, self.state):
            folder.mkdir()
        for name, rules in (("readsrules", ["AGENTS.md", ".rules"]), ("plain", [])):
            (adapters / f"{name}.toml").write_text(
                f"[instructions]\nworkspace = {json.dumps(rules)}\n"
                '[worker]\nstate = ["$RULES_FIXTURE"]\n')
            (adapters / f"{name}.sh").write_text(ADAPTER)
            (adapters / f"{name}.sh").chmod(0o755)
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "RULES_FIXTURE": str(self.state),
            "AGENTKIT_ADAPTER_DIR": str(adapters), "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1", "AGENTKIT_SESSION": "", "AGENTKIT_RUN": "",
            "AGENTKIT_RUN_DIR": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0"}))
        for name in ("HOME", "RUNS", "STATE", "TMP"):
            self.enterContext(patch.object(config, name, self.root / name.lower()))
        self.enterContext(patch.object(worker, "auth_ok", return_value=(True, "")))
        self.enterContext(patch.object(usage, "account", return_value=(None, True)))
        self.enterContext(patch.object(turns, "memory_cap_note"))
        # A broken adapter fails the test at once, never through the waits between retries.
        self.enterContext(patch.object(turns, "transient_wait", side_effect=lambda out, _delay: self.fail(
            (out / "stderr.log").read_text())))
        self.cfg = {"models": {name: {"harness": name, "model": name, "effort": "high",
                                      "provider": "acme"} for name in ("readsrules", "plain")},
                    "providers": {"acme": {}}}
        self.repo = self.root / "acme"
        self.repo.mkdir()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def write(self, **files):
        """Each file of the workspace by its name in `NAMES`: its text, a Path to link to, or None."""
        for name, text in files.items():
            path = self.repo / NAMES[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            path.unlink(missing_ok=True)
            if isinstance(text, Path):
                path.symlink_to(text)
            elif text is not None:
                path.write_text(text)

    def commit(self, **files):
        self.write(**files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "work")
        return self.git("rev-parse", "HEAD")

    def base(self, **files):
        self.git("init", "-q", "-b", "ak/fix-api")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@localhost")
        self.at = self.commit(**files)
        self.git("update-ref", "refs/remotes/origin/main", self.at)

    def review(self, *findings, model="readsrules", role="reviewer", base=None):
        """What the reviewer's turn said it found; its round and the task's checkout stay clean."""
        (self.state / "findings.json").write_text(json.dumps(findings))
        shutil.rmtree(self.root / "run", ignore_errors=True)
        repo = role in ("reviewer", "reviewer-pr")
        before = repo and self.git("status", "--short", "--ignored")
        code, *_ = turns.call_retrying(
            self.cfg, model, "Review the change.", self.repo, self.root / "run/round-1/reviewer",
            role, None, lambda _: None, limit=30, base=base, rules_at=self.at if repo else None)
        self.assertEqual(code, 0)
        self.assertEqual(os.listdir(self.root / "run/round-1"), ["reviewer"])
        self.assertEqual(repo and self.git("status", "--short", "--ignored"), before)
        return json.loads((self.state / "said.json").read_text())

    def rules(self, said):
        return {name: text for name, text in said["files"].items()
                if name.startswith(("AGENTS.md", ".rules"))}

    def test_the_base_rules_are_what_it_loads(self):
        self.base(agents="Base.\n", kept="Kept.\n", gone="Gone.\n", ignore="*.local\n")
        head = self.commit(agents="Branch.\n", gone=None, added="Added.\n", code="wrong\n")
        self.write(ignored="Ignored.\n")
        said = self.review()
        self.assertEqual(self.rules(said), {
            "AGENTS.md": "Base.\n", ".rules/kept.md": "Kept.\n", ".rules/gone.md": "Gone.\n"})
        self.assertIn("This copy has AGENTS.md, .rules as the base commit has them", said["prompt"])
        self.assertIn(f"`git show {head}:<path>`", said["prompt"])
        self.assertEqual((self.repo / "AGENTS.md").read_text(), "Branch.\n")

    def test_the_committed_change_stays_readable(self):
        self.base(agents="Base.\n", kept="Kept.\n")
        self.commit(agents="Branch.\n", code="wrong\n")
        said = self.review(("AGENTS.md:1", "Branch."), ("AGENTS.md:1", "Base."),
                           ("api.py:1", "wrong"))
        self.assertEqual(said["diff"].strip(), self.git("diff", f"{self.at}...HEAD"))
        self.assertEqual([code for code, _ in said["answers"]], [0, 2, 0], said["answers"])
        self.assertIn("quote", said["answers"][1][1])
        self.assertIn("This copy has AGENTS.md as the base", said["prompt"])

    def test_links_and_ignored_files_stay_out(self):
        links = {"agents": Path("docs/guide.md"), "folder": Path("docs")}
        files = {"agents": "Base.\n", "kept": "Kept.\n"}
        for case, base, branch, found in (
                ("branch", files, links,
                 {"AGENTS.md": "Base.\n", ".rules/kept.md": "Kept.\n"}),
                ("base", links, {"guide": "Branch guide.\n"}, {}),
                ("branch's own files", links, {"folder": None, **files}, {}),
                ("inside", {**files, "inside": Path("../docs/guide.md")}, {},
                 {"AGENTS.md": "Base.\n", ".rules/kept.md": "Kept.\n"})):
            with self.subTest(link=case):
                shutil.rmtree(self.repo)
                self.repo.mkdir()
                self.base(guide="Guide.\n", ignore="*.local\n", **base)
                self.commit(**{"guide": "Branch guide.\n", **branch})
                self.write(ignored="Ignored.\n")
                said = self.review()
                self.assertEqual(self.rules(said), found)
                self.assertEqual(said["files"]["docs/guide.md"], "Branch guide.\n")
                self.assertIn(".rules as the base commit has them", said["prompt"])

    def test_a_name_past_a_link_removes_nothing_it_leads_to(self):
        self.base(guide="Guide.\n", kept="Kept.\n")
        self.commit(folder=self.state)
        (self.state / "kept.md").write_text("Outside.\n")
        masked = []
        def prepare(copy):
            masked.extend(gitcall.base_rules(copy, [".rules/kept.md"], self.at))
        with gitcall.reviewer_checkout(self.repo, self.root / "round/reviewer", self.fail,
                                       prepare) as copy:
            self.assertEqual((copy / ".rules/kept.md").read_text(), "Kept.\n")
        self.assertEqual(masked, [".rules"])
        self.assertEqual((self.state / "kept.md").read_text(), "Outside.\n")

    def test_untouched_rules_change_nothing(self):
        self.base(agents="Base.\n", kept="Kept.\n")
        self.commit(code="wrong\n")
        said = self.review()
        self.assertEqual(said, self.review(model="plain"))
        self.assertEqual((said["status"], said["files"]["AGENTS.md"]), ("", "Base.\n"))

    def test_a_run_without_a_repository_hides_them(self):
        self.write(agents="Mine.\n", kept="Kept.\n", code="right\n")
        said = self.review(role="reviewer-scratch")
        self.assertEqual(said["files"], {"AGENTS.md": "", "api.py": "right\n"})
        self.assertIn("ak hides AGENTS.md, .rules in this workspace", said["prompt"])
        self.assertEqual([(self.repo / NAMES[name]).read_text() for name in ("agents", "kept")],
                         ["Mine.\n", "Kept.\n"])

    def test_a_hidden_link_is_said_with_what_it_leads_to(self):
        self.write(agents=Path("docs/guide.md"), folder=Path("docs"), guide="Guide.\n")
        said = self.review(role="reviewer-scratch")
        self.assertNotIn("Guide.\n", said["files"].values())
        docs = self.repo / "docs"
        self.assertIn(f"ak hides AGENTS.md, .rules, {docs}/guide.md, {docs} in", said["prompt"])

    def test_inherited_checkout_vars_still_mask_and_review_this_branch(self):
        self.base(agents="Init.\n", code="init\n")
        other = self.root / "other"
        gitcall.git(self.root, "clone", "-q", str(self.repo), str(other))
        (other / "AGENTS.md").write_text("---\nusers: none\n---\nSibling.\n")
        gitcall.git(other, "commit", "-qam", "other", env=gitcall.STAMP)
        wrong = gitcall.git(other, "rev-parse", "HEAD")
        other_before = (gitcall.git(other, "remote"), gitcall.git(other, "write-tree"),
                        gitcall.git(other, "for-each-ref"), (other / "AGENTS.md").read_text(),
                        (other / ".git/config").read_bytes())
        self.at = self.commit(agents="---\nusers: real\n---\nBase.\n", code="base\n")
        self.git("update-ref", "refs/remotes/origin/main", self.at)
        head = self.commit(agents="---\nusers: real\n---\nBranch.\n", code="change\n")
        sub = self.repo / "sub"
        gitcall.git(self.repo, "init", "-q", str(sub))
        (sub / "item.txt").write_text("nested\n")
        gitcall.git(sub, "add", "item.txt")
        gitcall.git(sub, "commit", "-qm", "nested", env=gitcall.STAMP)
        env = {"GIT_DIR": str(other / ".git"), "GIT_COMMON_DIR": str(other / ".git"),
               "GIT_WORK_TREE": str(other), "GIT_IMPLICIT_WORK_TREE": "1",
               "GIT_INDEX_FILE": str(other / ".git/index"), "GIT_PREFIX": "p/",
               "GIT_CONFIG": str(other / ".git/config"),
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "acme.from",
               "GIT_CONFIG_VALUE_0": "caller"}
        expected_diff = self.git("diff", f"{self.at}...HEAD")
        for role in ("reviewer", "reviewer-pr"):
            with self.subTest(role=role), patch.dict(os.environ, env):
                said = self.review(("AGENTS.md:4", "Branch."), ("AGENTS.md:4", "Sibling."),
                                   role=role, base=self.at)
                self.assertEqual({k: os.environ[k] for k in env}, env)
            self.assertEqual([row[0] for row in said["answers"]], [0, 2], said["answers"])
            self.assertIn(head, said["prompt"])
            self.assertNotIn(wrong, said["prompt"])
            self.assertIn(worker.REAL_USERS, said["prompt"])
            self.assertEqual(said["files"]["AGENTS.md"], "---\nusers: real\n---\nBase.\n")
            self.assertEqual(said["diff"].strip(), expected_diff)
            self.assertEqual(said["git_env"], {"GIT_CONFIG_COUNT": "1"})
            self.assertEqual((Path(said["sub"]).parent.name, Path(said["sub"]).name),
                             ("review-checkout", "sub"))
        self.assertEqual((gitcall.git(other, "remote"), gitcall.git(other, "write-tree"),
                          gitcall.git(other, "for-each-ref"), (other / "AGENTS.md").read_text(),
                          (other / ".git/config").read_bytes()),
                         other_before)
        self.assertEqual((self.repo / "AGENTS.md").read_text(), "---\nusers: real\n---\nBranch.\n")


NAMES = {"agents": "AGENTS.md", "folder": ".rules", "kept": ".rules/kept.md",
         "gone": ".rules/gone.md", "added": ".rules/added.md", "ignored": ".rules/mine.local",
         "inside": ".rules/inside.md", "guide": "docs/guide.md", "code": "api.py",
         "ignore": ".gitignore"}


if __name__ == "__main__":
    unittest.main(verbosity=2)
