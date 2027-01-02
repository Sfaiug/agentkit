"""Staged leftovers never wedge the done-when; every in-checkout test sandbox is swept. Offline."""

import ast
from functools import cache
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, gitcall, hand_in, run, worktrees

# the ways a test names the top of the checkout it runs in
CHECKOUT = {"REPO", "str(REPO)", "config.REPO"}
# a suite that points TMPDIR at the checkout itself puts every temporary file there unnamed
CHECKOUT_TMPDIR = re.compile(r"""(?<!\w)TMPDIR['"]?\s*[:=]\s*(?:"?\$REPO"?|"?/proc/\$\$/cwd"?"""
                             r"""|str\((?:config\.)?REPO\))\s*(?:$|[,})])""", re.M)


def suites():
    return sorted((REPO / "tests").glob("*.py")) + sorted((REPO / "tests").glob("*.sh"))


def python_sources():
    """(file, line offset, source) of every test's Python, the shell suites' heredocs included."""
    for path in suites():
        text = path.read_text()
        if path.suffix == ".py":
            yield path.name, 0, text
            continue
        for match in re.finditer(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n(.*?)\n\s*\1\n", text, re.S):
            try:
                ast.parse(match.group(2))
            except SyntaxError:
                continue
            yield path.name, text.count("\n", 0, match.start(2)), match.group(2)


@cache
def checkout_sandboxes():
    """(site, dir, prefix) of every temporary file or directory a test makes inside the checkout."""
    found = []
    for name, offset, source in python_sources():
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            keywords = {k.arg: k.value for k in node.keywords}
            where = ast.unparse(keywords["dir"]) if "dir" in keywords else ""
            if "REPO" not in where:
                continue
            prefix = keywords.get("prefix")
            found.append((f"{name}:{offset + node.lineno}", where,
                          prefix.value if isinstance(prefix, ast.Constant) else None))
    for path in suites():
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for prefix in re.findall(r'mktemp[^"]*"\$REPO/([^"/]*?)X+"', line):
                found.append((f"{path.name}:{number}", "REPO", prefix))
    return found


class LeftoverStagedAndSandboxes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(checkout_sandboxes.cache_clear)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-leftover-staged-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": str(self.root),
                                      "GIT_CONFIG_GLOBAL": os.devnull,
                                      "GIT_CONFIG_NOSYSTEM": "1",
                                      "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"})
        env.start()
        self.addCleanup(env.stop)
        # config read the HOME it was imported under: the done-when's history goes here
        home = patch.object(config, "HOME", self.root / ".agentkit")
        home.start()
        self.addCleanup(home.stop)
        for key in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(key, None)
        self.logs = []

    def repo(self):
        repo = Path(tempfile.mkdtemp(dir=self.root))
        run.git(repo, "init", "-b", "main")
        run.git(repo, "config", "user.name", "fixture")
        run.git(repo, "config", "user.email", "fixture@localhost")
        (repo / "app.py").write_text("value = 1\n")
        run.git(repo, "add", ".")
        run.git(repo, "commit", "-m", "baseline")
        return repo

    def committed(self, repo):
        return run.git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r",
                       "HEAD", "--").splitlines()

    def done_when(self, repo):
        round_dir = Path(tempfile.mkdtemp(dir=self.root))
        # a run directory without regression.sh: no fix run's check to make
        lp = SimpleNamespace(wt=repo, scratch=False, upstream="", state={"title": "fix api"},
                             every=["true"], base_sha=run.git(repo, "rev-parse", "HEAD"),
                             artifacts=set(), log=self.logs.append,
                             step=lambda *_a, **_kw: None, round_dir=round_dir, rnd=1,
                             done_when_limit=60, turn_limit=60, run_dir=self.root)
        return run.verify_work(lp)

    def test_staged_dependency_link_is_unstaged(self):
        repo = self.repo()
        (repo / "venv").symlink_to(self.root)
        (repo / "app.py").write_text("value = 2\n")
        run.git(repo, "add", "-A")
        ok, text = self.done_when(repo)
        self.assertTrue(ok, text)
        self.assertEqual(self.committed(repo), ["app.py"])
        self.assertEqual(run.git(repo, "status", "--porcelain"), "?? venv")
        self.assertTrue(any("venv" in line and "unstaged" in line for line in self.logs),
                        self.logs)

    def test_staged_dependency_deletion_is_committed(self):
        repo = self.repo()
        (repo / "venv").symlink_to(self.root)
        run.git(repo, "add", "venv")
        run.git(repo, "commit", "-m", "existing environment link")
        run.git(repo, "rm", "--cached", "venv")
        (repo / "app.py").write_text("value = 2\n")
        ok, text = self.done_when(repo)
        self.assertTrue(ok, text)
        self.assertEqual(self.committed(repo), ["app.py", "venv"])
        self.assertEqual(run.git(repo, "status", "--porcelain"), "?? venv")
        self.assertTrue(any(line.startswith("WARN committed") and "venv" in line
                            for line in self.logs), self.logs)

    def test_a_deletion_left_as_intent_to_add_is_cleared(self):
        # The entry would keep the checkout dirty after the commit, and git refuse to rebase it.
        repo = self.repo()
        (repo / "old.json").write_text("{}\n")
        run.git(repo, "add", "old.json")
        run.git(repo, "commit", "-m", "track")
        run.git(repo, "rm", "-q", "--cached", "old.json")
        run.git(repo, "add", "-N", "old.json")
        (repo / "old.json").unlink()
        with gitcall.leftover_commit(repo) as (head, index):
            self.assertEqual(run.git(repo, "ls-files", env=index), "app.py")
        gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(run.git(repo, "rev-parse", "HEAD^{tree}"), run.git(repo, "rev-parse", f"{head}^{{tree}}"))
        self.assertEqual(run.git(repo, "status", "--porcelain"), "")

    def test_other_staged_work_stays_staged(self):
        repo = self.repo()
        (repo / "venv").symlink_to(self.root)
        run.git(repo, "add", "venv")
        run.git(repo, "commit", "-m", "existing environment link")
        run.git(repo, "rm", "--cached", "venv")
        (repo / "app.py").write_text("value = 2\n")
        run.git(repo, "add", "app.py")
        (repo / "app.py").write_text("value = 1\n")
        (repo / "feature.py").write_text("new = True\n")
        ok, text = self.done_when(repo)
        self.assertTrue(ok, text)
        self.assertEqual(self.committed(repo), ["feature.py", "venv"])
        self.assertEqual(run.git(repo, "show", ":app.py"), "value = 2")

    def test_staged_rename_and_other_edits_are_committed(self):
        repo = self.repo()
        (repo / "old.txt").write_text("work\n")
        run.git(repo, "add", "old.txt")
        run.git(repo, "commit", "-m", "File to rename")
        run.git(repo, "mv", "old.txt", "new.txt")
        (repo / "app.py").write_text("value = 2\n")
        gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(run.git(repo, "show", "HEAD:app.py"), "value = 2")
        self.assertEqual(run.git(repo, "ls-tree", "--name-only", "HEAD").splitlines(),
                         ["app.py", "new.txt"])
        self.assertEqual(run.git(repo, "show", "HEAD:new.txt"), "work")
        self.assertEqual(run.git(repo, "status", "--porcelain"), "")

    def test_skip_worktree_never_turns_a_staged_edit_into_a_deletion(self):
        for present in (False, True):
            with self.subTest(present=present):
                repo = self.repo()
                (repo / "app.py").write_text("value = 2\n")
                run.git(repo, "add", "app.py")
                run.git(repo, "update-index", "--skip-worktree", "app.py")
                if not present:
                    (repo / "app.py").unlink()
                with self.assertRaises(config.Error):
                    with gitcall.leftover_commit(repo):
                        pass
                gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
                self.assertEqual(run.git(repo, "show", "HEAD:app.py"), "value = 1")
                self.assertEqual(run.git(repo, "show", ":app.py"), "value = 2")

    def test_link_replaces_directory_holding_a_tracked_dependency(self):
        repo = self.repo()
        dependency = repo / "web/node_modules/a"
        dependency.parent.mkdir(parents=True)
        dependency.touch()
        run.git(repo, "add", "web")
        run.git(repo, "commit", "-m", "track dependency")
        (repo / "web").rename(self.root / "old")
        (repo / "front").mkdir()
        (repo / "web").symlink_to("front")
        (repo / "app.py").write_text("value = 2\n")
        with gitcall.leftover_commit(repo) as (head, _index):
            gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(run.git(repo, "rev-parse", "HEAD^{tree}"), run.git(repo, "rev-parse", f"{head}^{{tree}}"))
        self.assertEqual(run.git(repo, "show", "HEAD:web"), "front")
        self.assertEqual(run.git(repo, "show", "HEAD:app.py"), "value = 2")

    def test_missing_diff_order_file_cannot_hide_a_staged_edit_at_hand_in(self):
        repo = self.repo()
        (repo / "order").write_text("app.py\n")
        run.git(repo, "add", "order")
        run.git(repo, "commit", "-m", "diff order")
        run.git(repo, "config", "diff.orderFile", "order")
        (repo / "app.py").write_text("value = 2\n")
        run.git(repo, "add", "app.py")
        (repo / "order").unlink()
        checks = {"base": run.git(repo, "rev-parse", "HEAD"), "files": ["order"]}
        turn = {"workspace": repo, "role": "executor", "checks": checks}
        with self.assertRaises(config.Error):
            hand_in.check_workspace(self.root / "hand-in.jsonl", [turn])

    def test_prediction_and_sweep_agree_on_an_ignored_dependency_submodule(self):
        repo = self.repo()
        module = "node_modules/vendor"
        commit = run.git(repo, "rev-parse", "HEAD")
        run.git(repo, "update-index", "--add", "--cacheinfo", "160000", commit, module)
        run.git(repo, "commit", "-m", "dependency")
        run.git(repo, "config", "diff.ignoreSubmodules", "all")
        run.git(repo, "update-index", "--force-remove", module)
        (repo / module).parent.mkdir()
        (repo / module).symlink_to("../app.py")
        (repo / "app.py").write_text("value = 2\n")
        with gitcall.leftover_commit(repo) as (head, _index):
            gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(run.git(repo, "show", "HEAD:app.py"), "value = 2", self.logs)
        self.assertEqual(run.git(repo, "rev-parse", "HEAD^{tree}"), run.git(repo, "rev-parse", f"{head}^{{tree}}"))

    def test_staged_junk_is_swept_beside_a_file_named_head(self):
        repo = self.repo()
        (repo / "HEAD").write_text("fixture\n")
        (repo / "venv").symlink_to(self.root)
        run.git(repo, "add", ".")
        run.git(repo, "commit", "-m", "existing environment link")
        run.git(repo, "rm", "--cached", "venv")
        (repo / "delivery.lock").touch()
        run.git(repo, "add", "delivery.lock")
        (repo / "app.py").write_text("value = 2\n")
        with gitcall.leftover_commit(repo) as (head, _index):
            self.assertEqual(run.git(repo, "ls-tree", "--name-only", head).splitlines(),
                             ["HEAD", "app.py"])
        gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(repo), ["app.py", "venv"])
        self.assertEqual(run.git(repo, "diff", "--cached", "--name-only", "HEAD", "--"), "")

    def test_prediction_keeps_the_checkout_index_when_given_another(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                wt = self.repo()
                (wt / "note").write_text("unchanged\n")
                (wt / "venv").symlink_to(self.root)
                run.git(wt, "add", ".")
                run.git(wt, "commit", "-m", "track")
                if linked:
                    repo, wt = wt, Path(tempfile.mkdtemp(dir=self.root)) / "wt"
                    run.git(repo, "worktree", "add", "-b", "ak/save", str(wt), "main")
                (wt / "note").write_text("staged\n")
                run.git(wt, "add", "note")
                run.git(wt, "rm", "-q", "--cached", "venv")
                (wt / "note").write_text("unchanged\n")
                (wt / "todo.md").write_text("new work\n")
                own = Path(wt, run.git(wt, "rev-parse", "--git-path", "index"))
                with tempfile.TemporaryDirectory() as tmp:
                    other = Path(tmp) / "index"
                    with patch.dict(os.environ, {"GIT_INDEX_FILE": str(other)}):
                        run.git(wt, "read-tree", "HEAD")
                        before = own.read_bytes(), other.read_bytes()
                        with gitcall.leftover_commit(wt) as (head, index):
                            self.assertEqual(run.git(wt, "show", ":note", env=index), "staged")
                            entries = gitcall.git_bytes(wt, "ls-files", "--stage", "-z", env=index)
                        self.assertEqual((own.read_bytes(), other.read_bytes()), before)
                        gitcall.commit_leftovers(wt, self.logs.append, set(), {"title": "fix api"})
                self.assertEqual(run.git(wt, "rev-parse", "HEAD^{tree}"), run.git(wt, "rev-parse", f"{head}^{{tree}}"), self.logs)
                self.assertEqual(self.committed(wt), ["todo.md", "venv"])
                self.assertEqual(gitcall.git_bytes(wt, "ls-files", "--stage", "-z"), entries)

    def checkout(self, name, ignore=""):
        repo = self.repo()
        if ignore:
            (repo / ".gitignore").write_text(ignore + "\n")
            run.git(repo, "add", ".gitignore")
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("old\n")
        run.git(repo, "add", "-f", "--", name)
        run.git(repo, "commit", "-m", "track")
        wt = Path(tempfile.mkdtemp(dir=self.root)) / "wt"
        run.git(repo, "worktree", "add", "-b", "ak/save", str(wt), "main")
        (wt / "app.py").write_text("value = 2\n")
        state = {"state": "stopped", "repo": str(repo), "worktree": str(wt),
                 "branch": "ak/save", "title": "fix api", "artifacts": []}
        return repo, wt, state

    def held(self, repo, wt):
        return (run.git(repo, "rev-parse", "ak/save"),
                gitcall.git_bytes(wt, "ls-files", "--stage", "-z"))

    def record(self, state):
        config.RUNS.mkdir(parents=True, exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(dir=config.RUNS))
        (run_dir / "run.json").write_text(json.dumps(state))
        return run_dir

    def drop(self, state, **kw):
        return worktrees.drop_checkout(state, self.logs.append, run_dir=self.record(state), **kw)

    def settle(self, state):
        merged = {**state, "state": "pass", "merged": True}
        with patch("agentkit.browser.close_owned"):
            worktrees.settle_run(merged, self.record(merged), self.logs.append)

    def assert_refused(self, repo, wt, state, settles=False):
        """No way of saving the checkout touches its branch or index, nor does a merged run's
        settlement, which only takes what was never staged (`settles`)."""
        artifacts, before = state["artifacts"], self.held(repo, wt)
        with self.assertRaises(config.Error):
            with gitcall.leftover_commit(wt, artifacts):
                pass
        gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
        self.assertFalse(self.drop(dict(state), keep_branch=True))
        if not settles:
            self.settle(state)
        self.assertEqual(self.held(repo, wt), before)

    def test_ambiguous_artifact_preserves_worker_edit(self):
        cr, lf = "result\r", "result\n"
        invalid, literal = os.fsdecode(b"raw\xff"), os.fsdecode(b"raw\xef\xbf\xbd")

        def contents(repo, tree):
            names = run.git(repo, "ls-tree", "-r", "--name-only", "-z", tree,
                            decode=gitcall.probe_decode)
            return {name: gitcall.git_bytes(repo, "show", f"{tree}:{name}")
                    for name in names.split("\0") if name}

        def receipt(labels):
            return json.loads(json.dumps(sorted(labels)))

        for worker, output, change in (
                (lf, cr, "edit"), (cr, lf, "edit"), (cr + "\n", lf, "remove"),
                (lf, cr, "remove"), (literal, invalid, "edit"), (invalid, literal, "edit"),
                ("app.py", lf, "none"), ("app.py", literal, "none"),
                ("notes", os.fsdecode(b"caf\xc3\xa9"), "older")):
            for action in ("commit", "drop"):
                with self.subTest(worker=worker, output=output, change=change, action=action):
                    repo, wt, state = self.checkout(worker)
                    expected = {"app.py": "value = 2\n"}
                    if change == "remove":
                        (wt / worker).unlink()
                    elif change == "none":
                        run.git(wt, "restore", "app.py")
                        expected["app.py"] = "old\n"
                    else:
                        (wt / worker).write_text("worker\n")
                        expected[worker] = "worker\n"
                    run.git(wt, "add", "--", worker)
                    labels = {"unrelated\n"}
                    if change == "older":
                        labels.add("caf\udcc3\udca9")
                        (wt / output).write_text("generated\n")
                    else:
                        with gate.checkout_artifacts(wt, labels):
                            (wt / output).write_text("generated\n")
                        saved = {lf: "./" + lf, literal: "./raw\ufffd"}.get(output, output)
                        self.assertEqual(labels, {"unrelated\n", saved})
                    run.git(wt, "add", "--", output)
                    artifacts = state["artifacts"] = receipt(labels)
                    with gitcall.leftover_commit(wt, artifacts) as (head, _index):
                        self.assertEqual(contents(repo, head), expected)
                    if action == "commit":
                        gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                        self.assertEqual(run.git(wt, "show", f":{output}"), "generated")
                    else:
                        self.assertTrue(self.drop(state, keep_branch=True), self.logs)
                        self.assertFalse(wt.exists())
                    self.assertEqual(contents(repo, "ak/save"), expected)

        for worker, output, label, change in (
                (lf, cr, lf, "edit"), (cr, lf, lf, "edit"),
                (literal, invalid, "raw\ufffd", "edit"), (invalid, literal, "raw\ufffd", "edit"),
                (cr + "\n", None, lf, "remove"), (lf, None, lf, "edit"),
                (invalid, None, "raw\ufffd", "edit"), (cr, None, lf, "index"),
                ("notes", lf, lf, "gate"), (lf, None, lf, "untracked")):
            with self.subTest(worker=worker, output=output, label=label, change=change):
                repo, wt, state = self.checkout("app.py" if change == "untracked" else worker)
                labels = {label}
                if change == "remove":
                    (wt / worker).unlink()
                else:
                    (wt / worker).write_text("worker\n")
                if change == "untracked":
                    run.git(wt, "restore", "app.py")
                else:
                    run.git(wt, "add", "--", worker)
                if change == "index":
                    (wt / worker).write_text("old\n")
                if change == "gate":
                    with gate.checkout_artifacts(wt, labels):
                        (wt / output).write_text("generated\n")
                    self.assertEqual(labels, {lf, "./" + lf})
                elif output:
                    (wt / output).write_text("generated\n")
                artifacts = state["artifacts"] = receipt(labels)
                before = self.held(repo, wt)
                files = {p.name: p.read_bytes() for p in wt.iterdir()}
                with self.assertRaisesRegex(config.Error, "ambiguous"):
                    with gitcall.leftover_commit(wt, artifacts):
                        pass
                with self.assertRaisesRegex(config.Error, "ambiguous"):
                    gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                self.assertFalse(self.drop(state, keep_branch=True))
                self.assertTrue(state["checkout_kept"])
                self.assertEqual(self.held(repo, wt), before)
                self.assertEqual({p.name: p.read_bytes() for p in wt.iterdir()}, files)

        repo, wt, state = self.checkout(cr)
        (wt / cr).write_text("staged\n")
        run.git(wt, "add", "--", cr)
        (wt / cr).write_text("old\n")
        labels = set()
        with gate.checkout_artifacts(wt, labels):
            (wt / lf).write_text("generated\n")
        state["artifacts"] = receipt(labels)
        before = self.held(repo, wt)
        self.assertFalse(self.drop(state, keep_branch=True))
        self.assertEqual(self.held(repo, wt), before)
        self.assertEqual((wt / cr).read_text(), "old\n")

    def test_directory_replacements(self):
        literal = "docs/guide [1]*"
        raw = os.fsdecode(b"docs/caf\xe9\rguide")
        cases = (("moved", literal, ""), ("linked", literal, ""), ("loop", literal, ""),
                 ("file", literal, ""), ("moved", raw, "*.md"), ("linked", raw, "/manual/"),
                 ("moved", "docs/guide", "/docs/guide/"), ("linked", "docs/guide", "/docs/guide"))
        for case, root, ignore in cases:
            for action in ("commit", "remove", "settle"):
                with self.subTest(case=case, root=root, action=action):
                    name = root if case == "moved" else f"{root}/api/doc"
                    repo, wt, state = self.checkout(name, ignore)
                    guide = wt / root
                    if case == "moved":
                        run.git(wt, "mv", root, "draft")
                        guide.mkdir()
                        run.git(wt, "mv", "draft", f"{root}/README.md")
                        output = f"{root}/report.csv"
                    else:
                        run.git(wt, "mv", root, "manual")
                        output = "manual/report.csv"
                        if case == "file":
                            guide.write_text("manual")
                        else:
                            guide.symlink_to("../manual" if case == "linked" else guide.name)
                        run.git(wt, "add", "-f", "--", root)
                    run.git(wt, "add", "app.py")
                    expected = run.git(wt, "write-tree")
                    run.git(wt, "reset", "-q", "--", "app.py")
                    (wt / output).write_text("generated\n")
                    run.git(wt, "add", "-f", "--", output)
                    artifacts = state["artifacts"] = [output]
                    if action == "commit" and case == "moved" and not ignore:
                        # a removal keeps any checkout holding another repository
                        for vendor in (os.fsdecode(b"node_modules/caf\xe9"), "generated/vendor"):
                            run.git(wt, "clone", "-q", str(repo), vendor)
                            run.git(wt, "add", "-f", "--", vendor)
                        artifacts.append("generated/vendor")
                    with gitcall.leftover_commit(wt, artifacts) as (head, _index):
                        self.assertEqual(run.git(wt, "rev-parse", f"{head}^{{tree}}"), expected)
                    if action == "settle":
                        before = self.held(repo, wt)
                        self.settle(state)
                        self.assertTrue(wt.exists(), self.logs)
                        self.assertEqual(self.held(repo, wt), before)
                        continue
                    if action == "remove":
                        self.assertTrue(self.drop(state, keep_branch=True), self.logs)
                        self.assertFalse(wt.exists())
                    else:
                        gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                        staged = run.git(wt, "diff", "--cached", "--name-only", "-z",
                                         decode=os.fsdecode)
                        self.assertCountEqual(staged.split("\0")[:-1], artifacts)
                    self.assertEqual(run.git(repo, "rev-parse", "ak/save^{tree}"), expected,
                                     self.logs)

    def test_incomplete_replacements_leave_the_branch_and_index_alone(self):
        # a link where the directory was, then a directory where the file was
        linked = ("excluded", "artifact", "staged", "hidden", "conflict", "unstaged", "ignored")
        for case in (*linked, "new", "untracked", "output", "junk", "unmerged", "absent"):
            with self.subTest(case):
                name = "guide/doc" if case in linked else "guide"
                repo, wt, state = self.checkout("notes" if case in ("hidden", "new") else name,
                                                "/guide" if case == "ignored" else "")
                path, guide = wt / name, wt / "guide"
                if case in ("staged", "hidden", "new"):
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("only in the index\n")
                    run.git(wt, "add", name)
                if case in ("unstaged", "ignored", "output"):
                    run.git(wt, "mv", "guide", "manual")
                elif case in ("untracked", "junk", "unmerged", "absent"):
                    run.git(wt, "mv", "guide", "draft")
                else:
                    path.unlink()
                    if case in linked:
                        guide.rmdir()
                if case in linked:
                    guide.symlink_to("manual")
                else:
                    guide.mkdir()
                    (guide / "other").write_text("another file\n")
                if case in ("excluded", "artifact"):
                    state["artifacts"].append("guide" if case == "excluded" else name)
                elif case == "untracked":
                    (wt / "draft").rename(guide / "README.md")
                elif case == "output":
                    (guide / "report.csv").write_text("generated\n")
                    run.git(wt, "add", "guide/report.csv")
                    state["artifacts"].append("guide/report.csv")
                elif case in ("junk", "unmerged", "absent"):
                    dest = "guide/node_modules/README.md" if case == "junk" else "guide/README.md"
                    (wt / dest).parent.mkdir(exist_ok=True)
                    run.git(wt, "mv", "draft", dest)
                    run.git(wt, "add", "guide/other")
                if case in ("conflict", "unmerged"):
                    blob = run.git(wt, "rev-parse", f"HEAD:{name}")
                    unmerged = "guide" if case == "conflict" else "guide/README.md"
                    run.git(wt, "update-index", "--force-remove", "--", name, unmerged)
                    run.git(wt, "update-index", "--index-info",
                            data=f"100644 {blob} 2\t{unmerged}\n")
                elif case == "absent":
                    (guide / "lib").mkdir()
                    commit = run.git(wt, "rev-parse", "HEAD")
                    run.git(wt, "update-index", "--add", "--cacheinfo", f"160000,{commit},guide/lib")
                self.assert_refused(repo, wt, state, case in ("excluded", "artifact", "ignored"))

    def test_a_removal_that_cannot_save_an_unstaged_directory_stages_nothing(self):
        for ignore in ("", "/guide/"):
            with self.subTest(ignore=ignore):
                repo, wt, state = self.checkout("guide", ignore)
                (wt / "guide").unlink()
                if ignore:
                    run.git(wt, "rm", "-q", "guide")
                (wt / "guide").mkdir()
                (wt / "guide/README.md").write_text("new\n")
                before = self.held(repo, wt)
                self.assertFalse(self.drop(dict(state), keep_branch=True))
                self.assertEqual(self.held(repo, wt), before)
                gitcall.commit_leftovers(wt, self.logs.append, (), state)
                self.assertTrue(self.drop(state, keep_branch=True), self.logs)
                self.assertEqual(
                    run.git(repo, "ls-tree", "-r", "--name-only", "ak/save").splitlines(),
                    [".gitignore", "app.py"] if ignore else ["app.py", "guide/README.md"])

    def test_moved_deinitialized_submodule_holds_the_checkout(self):
        for hidden in (False, True):
            repo, wt, state = self.checkout("notes" if hidden else "guide/doc")
            run.git(wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                    str(self.repo()), "guide/lib")
            run.git(wt, "commit", "-m", "track submodule")
            run.git(wt, "mv", "guide", "manual")
            if hidden:
                run.git(wt, "config", "diff.ignoreSubmodules", "all")
            run.git(wt, "add", "app.py")
            with gitcall.leftover_commit(wt) as (head, _):
                self.assertEqual(run.git(wt, "rev-parse", f"{head}^{{tree}}"), run.git(wt, "write-tree"))
            (wt / "guide").symlink_to("manual")
            run.git(wt, "add", "guide")
            run.git(wt, "submodule", "deinit", "-f", "--", "manual/lib")
            self.assertTrue(run.git(wt, "ls-files", "-s", "manual/lib").startswith("160000 "))
            self.assert_refused(repo, wt, state)

    def test_a_submodule_moves_below_its_own_name_and_back(self):
        for old, new in (("guide", "guide/lib"), ("guide/lib", "guide")):
            for case in ("initialized", "deinitialized", "linked"):
                with self.subTest(old=old, case=case):
                    repo, wt, state = self.checkout("notes")
                    run.git(wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                            str(self.repo()), old)
                    run.git(wt, "commit", "-m", "track submodule", "--", ".gitmodules", old)
                    run.git(wt, "mv", old, "draft")
                    shutil.rmtree(wt / "guide", ignore_errors=True)
                    (wt / new).parent.mkdir(exist_ok=True)
                    run.git(wt, "mv", "draft", new)
                    run.git(wt, "add", "app.py")
                    if case == "initialized":
                        self.assertFalse(self.drop(dict(state), keep_branch=True))
                        self.assert_commits_staged_tree(wt)
                        continue
                    if case == "deinitialized":
                        run.git(wt, "submodule", "deinit", "-q", "-f", "--", new)
                    else:
                        (wt / new).rename(wt.parent / "lib")
                        (wt / new).symlink_to(wt.parent / "lib")
                    self.assert_refused(repo, wt, state)

    def test_worker_deletion_survives(self):
        # A deletion staged beside the file still on disk (a dangling link, a name that is not
        # UTF-8, one added back only with intent), or of a done-when artifact even in a
        # dependency tree, stops every cleanup before it writes, whatever repository or index it
        # inherits; `git rm`, a move into a directory of the old name or below a link there (one
        # that cannot be followed too), and a new file added with intent commit and settle as
        # before.
        cases = (("file", "notes.md"), ("link", "latest"), ("bytes", os.fsdecode(b"caf\xe9.md")),
                 ("intent", "notes.md"), ("artifact", "venv/out.csv"), ("removed", "notes.md"),
                 ("moved", "guide"), ("linked", "guide/api/doc"))
        # what each control commits beside app.py and todo.md
        controls = {"removed": [], "moved": ["guide/README.md"],
                    "linked": ["guide", "manual/api/doc"]}
        for case, name in cases:
            with self.subTest(case):
                repo = self.repo()
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                if case == "link":
                    (repo / name).symlink_to("missing")
                else:
                    (repo / name).write_text("old\n")
                run.git(repo, "add", "--", name)
                run.git(repo, "commit", "-m", "track")
                wt = Path(tempfile.mkdtemp(dir=self.root)) / "wt"
                run.git(repo, "worktree", "add", "-b", "ak/save", str(wt), "main")
                (wt / "app.py").write_text("value = 2\n")
                kept = case in ("file", "link", "bytes", "intent")
                if case == "moved":
                    run.git(wt, "mv", name, "draft")
                    (wt / name).mkdir()
                    run.git(wt, "mv", "draft", f"{name}/README.md")
                elif case == "linked":
                    run.git(wt, "mv", "guide", "manual")
                    (wt / "guide").symlink_to("guide")
                    run.git(wt, "add", "guide")
                else:
                    run.git(wt, "rm", "-q", *["--cached"] * kept, "--", name)
                if case == "intent":
                    run.git(wt, "add", "-N", "--", name)
                (wt / "todo.md").write_text("new\n")
                run.git(wt, "add", "-N", "todo.md")
                artifacts = [name] if case == "artifact" else []
                state = {"state": "stopped", "repo": str(repo), "worktree": str(wt),
                         "branch": "ak/save", "title": "fix api", "artifacts": artifacts}
                merged = {**state, "state": "pass", "merged": True}
                if case in controls:
                    with gitcall.leftover_commit(wt, artifacts) as (head, _index):
                        gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                    self.assertEqual(run.git(wt, "rev-parse", "HEAD^{tree}"), run.git(wt, "rev-parse", f"{head}^{{tree}}"))
                    self.assertEqual(
                        run.git(wt, "ls-tree", "-r", "--name-only", "HEAD").splitlines(),
                        sorted(["app.py", "todo.md", *controls[case]]))
                    with patch("agentkit.browser.close_owned"):
                        delivered = {**merged, "delivery_sha": run.git(wt, "rev-parse", "HEAD")}
                        worktrees.settle_run(delivered, self.record(delivered), self.logs.append)
                    self.assertFalse(wt.exists())
                    continue
                before = (run.git(repo, "rev-parse", "ak/save"),
                          gitcall.git_bytes(wt, "ls-files", "--stage", "-z"))
                unrelated = {"GIT_INDEX_FILE": str(wt.parent / "index")}
                run.git(wt, "read-tree", "HEAD", env=unrelated)
                unrelated["GIT_DIR"] = str(repo / ".git")
                with patch.dict(os.environ, unrelated), patch("agentkit.browser.close_owned"):
                    with self.assertRaises(config.Error):
                        with gitcall.leftover_commit(wt, artifacts):
                            pass
                    gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                    self.assertFalse(self.drop(state, keep_branch=True))
                    # a checkout git cannot read, its pointer gone, holds as well
                    run_dir = self.record(merged)
                    (wt / ".git").rename(wt.parent / "pointer")
                    worktrees.settle_run(merged, run_dir, self.logs.append)
                    (wt.parent / "pointer").rename(wt / ".git")
                    worktrees.settle_run(merged, run_dir, self.logs.append)
                self.assertEqual((run.git(repo, "rev-parse", "ak/save"),
                                  gitcall.git_bytes(wt, "ls-files", "--stage", "-z")), before)
                self.assertEqual(os.path.lexists(wt / name), kept)

    def test_settlement_keeps_an_excluded_replacement(self):
        def snapshot():
            self.assertTrue(wt.is_dir(), self.logs)
            files = {p.relative_to(wt): p.readlink() if p.is_symlink() else p.read_bytes()
                     for p in wt.rglob("*") if p.is_symlink() or p.is_file()}
            return (run.git(repo, "rev-parse", "ak/save"),
                    gitcall.git_bytes(wt, "ls-files", "-v", "--stage", "-z"), files)

        cases = (("link", "guide", None), ("link", "manual/doc", None),
                 ("file", "guide", None), ("directory", "guide/README.md", None),
                 ("file", "manual/doc", "overwrite"), ("directory", "README.md", "overwrite"),
                 ("directory", None, "edited"), ("file", None, "edited"), ("file", None, "missing"),
                 ("file", None, "assume-unchanged"), ("file", None, "skip-worktree"),
                 ("link", None, None), ("file", None, None), ("directory", None, None))
        for replacement, excluded, change in cases:
            with self.subTest(replacement=replacement, excluded=excluded, change=change):
                repo = self.repo()
                old = "guide" if replacement == "directory" else "guide/doc"
                (repo / old).parent.mkdir(exist_ok=True)
                (repo / old).write_text("original\n")
                if change == "overwrite":
                    # A tracked destination gives Git an M or T instead of an A.
                    if replacement == "directory":
                        (repo / excluded).symlink_to("old")
                    else:
                        (repo / "manual").mkdir()
                        (repo / excluded).write_text("old output\n")
                elif change == "edited" and replacement == "file":
                    # An exact match for another document cannot account for this one.
                    (repo / "guide/copy").write_text("original\n")
                run.git(repo, "add", ".")
                run.git(repo, "commit", "-m", "track guide")
                wt = Path(tempfile.mkdtemp(dir=self.root)) / "wt"
                run.git(repo, "worktree", "add", "-b", "ak/save", str(wt), "main")
                if change == "overwrite":
                    dest = excluded
                    run.git(wt, "mv", "-f", old, dest)
                    if replacement == "directory":
                        (wt / "guide").mkdir()
                    else:
                        (wt / "guide").rmdir()
                elif replacement == "directory":
                    dest = "guide/README.md"
                    run.git(wt, "mv", "guide", "draft")
                    (wt / "guide").mkdir()
                    run.git(wt, "mv", "draft", dest)
                else:
                    dest = "manual/doc"
                    run.git(wt, "mv", "guide", "manual")
                if replacement == "directory":
                    (wt / "guide/other").write_text("another file\n")
                elif replacement == "link":
                    (wt / "guide").symlink_to("manual")
                else:
                    (wt / "guide").write_text("replacement\n")
                mixed = change and change != "overwrite"
                if mixed:
                    (wt / dest).write_text("only in the index\n")
                artifacts = [excluded] if excluded else []
                if not (excluded or change):
                    (wt / "report.csv").write_text("generated\n")
                    artifacts.append("report.csv")
                (wt / "app.py").write_text("value = 2\n")
                run.git(wt, "add", ".")
                if change in ("assume-unchanged", "skip-worktree"):
                    run.git(wt, "update-index", f"--{change}", dest)
                if change == "missing":
                    (wt / dest).unlink()
                elif mixed:
                    (wt / dest).write_text("on disk\n")
                state = {"state": "pass", "merged": True, "repo": str(repo), "worktree": str(wt),
                         "branch": "ak/save", "title": "fix api", "artifacts": artifacts}
                if excluded or change:
                    before = snapshot()
                    # A later add can fail below a link even when the guard missed the loss.
                    with self.assertRaises(config.Error):
                        gitcall.refuse_undone_deletions(wt, artifacts)
                    with self.assertRaises(config.Error):
                        with gitcall.leftover_commit(wt, artifacts):
                            pass
                    gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                    self.assertEqual(snapshot(), before)
                    self.assertFalse(self.drop(dict(state), keep_branch=True))
                    self.assertEqual(snapshot(), before)
                elif replacement != "link":
                    with gitcall.leftover_commit(wt, artifacts) as (head, _index):
                        gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                    self.assertEqual(run.git(wt, "rev-parse", "HEAD^{tree}"), run.git(wt, "rev-parse", f"{head}^{{tree}}"))
                    moved = [dest, "guide/other"] if replacement == "directory" else ["guide", dest]
                    self.assertEqual(run.git(wt, "ls-tree", "-r", "--name-only", "HEAD").splitlines(),
                                     ["app.py", *moved])
                    self.assertEqual(run.git(wt, "status", "--porcelain"), "A  report.csv")
                with patch("agentkit.browser.close_owned"):
                    worktrees.settle_run(state, self.record(state), self.logs.append)
                if excluded or change:
                    self.assertEqual(snapshot(), before)
                else:
                    self.assertTrue(wt.exists(), self.logs)
                    if replacement != "link":
                        run.git(wt, "rm", "-qf", "report.csv")
                        delivered = {**state, "delivery_sha": run.git(wt, "rev-parse", "HEAD")}
                        with patch("agentkit.browser.close_owned"):
                            worktrees.settle_run(delivered, self.record(delivered), self.logs.append)
                        self.assertFalse(wt.exists(), self.logs)

    def assert_commits_staged_tree(self, repo, artifacts=()):
        staged = run.git(repo, "write-tree")
        with gitcall.leftover_commit(repo, artifacts) as (head, _index):
            self.assertEqual(run.git(repo, "rev-parse", f"{head}^{{tree}}"), staged)
        gitcall.commit_leftovers(repo, self.logs.append, artifacts, {"title": "fix api"})
        self.assertEqual(run.git(repo, "rev-parse", "HEAD^{tree}"), staged, self.logs)

    def test_staged_submodule_changes_survive_diff_settings_and_build_output(self):
        source = self.repo()
        for ignore in (None, "dirty", "all"):
            with self.subTest(ignore=ignore):
                repo = self.repo()
                if ignore:
                    run.git(repo, "config", "diff.ignoreSubmodules", ignore)
                run.git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                        str(source), "lib")
                self.assert_commits_staged_tree(repo)
                artifacts = set()
                with gate.checkout_artifacts(repo, artifacts):
                    (repo / "lib/out.o").touch()
                    (repo / "lib/app.py").write_text("value = 2\n")
                self.assertEqual(artifacts, set())
                run.git(repo / "lib", "commit", "--allow-empty", "-m", "release", env=gitcall.STAMP)
                run.git(repo, "add", "lib")
                self.assert_commits_staged_tree(repo, artifacts)
                (repo / "lib/out.o").unlink()
                run.git(repo / "lib", "restore", "app.py")
                run.git(repo, "rm", "-q", "lib")
                self.assert_commits_staged_tree(repo, artifacts)

    def test_a_hidden_submodule_move_keeps_both_sides(self):
        source = self.repo()
        run.git(source, "commit", "--allow-empty", "-m", "later")
        lib = run.git(source, "rev-parse", "HEAD")
        other = self.repo()
        run.git(other, "commit", "--allow-empty", "-m", "another library")
        # `old ...` is what is at the old name after the move; `from ...` is another old name
        clean = ("moved", "changed", "old directory", "changed, old directory", "old link", "old file",
                 "old submodule", "changed, old submodule", "changed, over another", "from vendor",
                 "from node_modules")
        # a plain `mv` leaves the submodule's core.worktree stale, so git cannot read it there
        cases = (*clean, "plain mv", "deinitialized", "deinitialized, old link", "empty", "missing",
                 "link", "parent link", "second version", "artifact", "from node_modules, old link")
        for case, ignore in ((case, ignore) for case in cases for ignore in (None, "all")):
            with self.subTest(case=case, ignore=ignore):
                repo = self.repo()
                (repo / "guide").mkdir()
                (repo / "guide/doc").write_text("doc\n")
                (repo / ".gitignore").write_text("vendor/\n")
                run.git(repo, "add", ".")
                origin = re.search(r"from (\w+)|$", case)[1] or "guide"
                run.git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", "-f",
                        str(source), f"{origin}/lib")
                if "over another" in case:
                    run.git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                            str(other), "manual/lib")
                run.git(repo, "commit", "-m", "track guide")
                wt = Path(tempfile.mkdtemp(dir=self.root)) / "wt"
                run.git(repo, "worktree", "add", "-b", "ak/save", str(wt), "main")
                run.git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
                if ignore:
                    run.git(wt, "config", "diff.ignoreSubmodules", ignore)
                new, target = wt / "manual/lib", lib
                if case == "plain mv":
                    (wt / "guide").rename(wt / "manual")
                    run.git(wt, "rm", "-rq", "--cached", "guide")
                    run.git(wt, "add", "manual")
                else:
                    if "over another" in case:
                        run.git(wt, "rm", "-qf", "manual/lib")
                        shutil.rmtree(wt / "manual", ignore_errors=True)
                    run.git(wt, "mv", "guide", "manual")
                    if origin != "guide":
                        run.git(wt, "mv", f"{origin}/lib", "manual/lib")
                if "changed" in case or case == "second version":
                    run.git(new, "checkout", "-q", "HEAD~1")
                if "changed" in case:
                    target = run.git(new, "rev-parse", "HEAD")
                    run.git(wt, "update-index", "--cacheinfo", f"160000,{target},manual/lib")
                elif "deinitialized" in case:
                    run.git(wt, "submodule", "deinit", "-q", "-f", "manual/lib")
                elif case in ("empty", "missing", "link"):
                    new.rename(self.root / f"{wt.parent.name}-lib")
                    if case == "empty":
                        new.mkdir()
                    elif case == "link":
                        new.symlink_to(source)
                elif case == "parent link":
                    (wt / "manual").rename(wt / "handbook")
                    (wt / "manual").symlink_to("handbook")
                old = wt / origin / "lib"
                if "old" in case:
                    old.parent.mkdir(exist_ok=True)
                if "old directory" in case:
                    old.mkdir()
                elif "old submodule" in case:
                    run.git(wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                            "--name", "other", str(other), "guide/lib")
                elif "old" in case:
                    if case == "old file":
                        old.write_text("see manual/lib\n")
                    else:
                        old.symlink_to("../manual/lib")
                    run.git(wt, "add", "-f", str(old))
                artifacts = ["manual/lib"] if case == "artifact" else []
                state = {"state": "pass", "merged": True, "repo": str(repo), "worktree": str(wt),
                         "branch": "ak/save", "title": "fix api", "artifacts": artifacts}
                before = (run.git(repo, "rev-parse", "ak/save"),
                          gitcall.git_bytes(wt, "ls-files", "--stage", "-z"))
                if case in clean:
                    self.assert_commits_staged_tree(wt)
                    self.assertEqual(self.committed(wt), [
                        ".gitmodules", *sorted(["guide/doc", f"{origin}/lib", "manual/doc",
                                                "manual/lib"])])
                    self.assertEqual(run.git(wt, "rev-parse", "HEAD:manual/lib"), target)
                    self.assertEqual(run.git(wt, "diff", "--cached", "--ignore-submodules=none",
                                             "--name-only", "HEAD", "--"), "")
                    continue
                with self.assertRaises(config.Error):
                    with gitcall.leftover_commit(wt, artifacts):
                        pass
                gitcall.commit_leftovers(wt, self.logs.append, artifacts, state)
                with patch("agentkit.browser.close_owned"):
                    worktrees.settle_run(state, self.record(state), self.logs.append)
                self.assertTrue(wt.exists(), self.logs)
                self.assertEqual((run.git(repo, "rev-parse", "ak/save"),
                                  gitcall.git_bytes(wt, "ls-files", "--stage", "-z")), before)

    def test_a_submodule_replaces_a_directory_holding_the_same_name(self):
        source = self.repo()
        for case in ("clean", "another commit", "deinitialized", "artifact"):
            with self.subTest(case):
                repo, wt, state = self.checkout("vendor/app.py")
                run.git(wt, "rm", "-rq", "vendor")
                run.git(wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                        str(source), "vendor")
                run.git(wt, "add", "app.py")
                if case == "clean":
                    gitcall.refuse_undone_deletions(wt)     # what settlement asks first
                    self.assert_commits_staged_tree(wt)
                    self.assertEqual(run.git(wt, "status", "--porcelain"), "")
                    continue
                if case == "another commit":
                    run.git(wt / "vendor", "commit", "--allow-empty", "-m", "later",
                            env=gitcall.STAMP)
                elif case == "deinitialized":
                    run.git(wt, "submodule", "deinit", "-q", "-f", "vendor")
                    (wt / "vendor/app.py").write_text("old\n")
                else:
                    state["artifacts"].append("vendor")
                self.assert_refused(repo, wt, state)

    def test_replacements_leave_unrelated_staging_alone(self):
        for junk in (False, True):
            with self.subTest(junk=junk):
                repo = self.repo()
                old = "node_modules/foo" if junk else "guide/doc"
                (repo / old).parent.mkdir()
                (repo / old).write_text("original\n")
                run.git(repo, "add", old)
                run.git(repo, "commit", "-m", "track")
                if junk:
                    (repo / old).unlink()
                    (repo / old).mkdir()
                    (repo / old / "index.js").write_text("dependency\n")
                    (repo / "new.py").write_text("value = 1\n")
                else:
                    run.git(repo, "mv", "guide", "manual")
                    (repo / "guide").write_text("replacement\n")
                    (repo / "app.py").write_text("staged\n")
                (repo / "report.csv").write_text("first\n")
                run.git(repo, "add", ".")
                if junk:
                    (repo / "new.py").write_text("value = 2\n")
                else:
                    (repo / "app.py").write_text("value = 1\n")
                (repo / "report.csv").write_text("second\n")
                artifacts = {"report.csv"}
                with gitcall.leftover_commit(repo, artifacts) as (head, _index):
                    gitcall.commit_leftovers(repo, self.logs.append, artifacts, {"title": "fix api"})
                self.assertEqual(run.git(repo, "rev-parse", "HEAD^{tree}"), run.git(repo, "rev-parse", f"{head}^{{tree}}"))
                if junk:
                    self.assertEqual(run.git(repo, "show", "HEAD:new.py"), "value = 2")
                else:
                    self.assertEqual(run.git(repo, "show", ":app.py"), "staged")
                self.assertEqual(run.git(repo, "show", ":report.csv"), "first")
                self.assertEqual((repo / "report.csv").read_text(), "second\n")
                moved = ["new.py"] if junk else ["guide", "manual/doc"]
                self.assertEqual(run.git(repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines(),
                                 ["app.py", *moved])

    def test_the_callers_pathspec_settings_commit_exactly_the_work(self):
        (self.root / "fold").touch()
        if (self.root / "FOLD").exists():
            self.skipTest("this filesystem cannot hold two paths differing only in case")
        for setting in ({"GIT_LITERAL_PATHSPECS": "1"}, {"GIT_ICASE_PATHSPECS": "1"},
                        {"GIT_GLOB_PATHSPECS": "1", "GIT_NOGLOB_PATHSPECS": "1"}):
            with self.subTest(**setting):
                repo = self.repo()
                (repo / "app.py").write_text("value = 2\n")
                (repo / "APP.py").write_text("done-when output\n")
                with patch.dict(os.environ, setting):
                    gitcall.commit_leftovers(repo, self.logs.append, {"APP.py"},
                                             {"title": "fix api"})
                self.assertEqual(self.committed(repo), ["app.py"])
                self.assertEqual(run.git(repo, "show", "HEAD:app.py"), "value = 2")

    def test_every_checkout_sandbox_is_a_named_top_level_one(self):
        sites = checkout_sandboxes()
        self.assertGreater(len(sites), 100)
        self.assertEqual([site for site in sites if site[1] not in CHECKOUT or not site[2]], [])

    def test_no_suite_points_tmpdir_at_the_checkout(self):
        sites = [f"{path.name}:{path.read_text().count(chr(10), 0, match.start()) + 1}"
                 for path in suites() for match in CHECKOUT_TMPDIR.finditer(path.read_text())]
        self.assertEqual(sites, [])

    def test_every_checkout_sandbox_is_swept_and_never_committed(self):
        repo = self.repo()
        names = sorted({prefix + "k1ll3d" for _, _, prefix in checkout_sandboxes() if prefix})
        for name in names:
            (repo / name).mkdir()
            (repo / name / "tool").write_text("stub\n")
        (repo / "app.py").write_text("value = 2\n")
        gitcall.commit_leftovers(repo, self.logs.append, set(), {"title": "fix api"})
        self.assertEqual(self.committed(repo), ["app.py"])
        gitcall.sweep_sandboxes(repo, self.logs.append)
        self.assertEqual([name for name in names if (repo / name).exists()], [])

    def test_every_checkout_sandbox_is_ignored_by_the_checkouts_gitignore(self):
        repo = self.repo()
        (repo / ".gitignore").write_text((REPO / ".gitignore").read_text())
        paths = sorted({prefix + "k1ll3d/tool" for _, _, prefix in checkout_sandboxes()
                        if prefix})
        ignored = run.git(repo, "check-ignore", "--", *paths, check=False).splitlines()
        self.assertEqual(sorted(set(paths) - set(ignored)), [])


if __name__ == "__main__":
    unittest.main()
