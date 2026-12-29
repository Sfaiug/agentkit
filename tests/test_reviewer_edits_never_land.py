"""A reviewer's edits are archived and go with its copy, before any next turn or round."""

from contextlib import ExitStack, chdir, contextmanager
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.hand_in import scripted
from agentkit import config, deliver, gitcall, run, staffing, transitions, turns, worker


ADAPTER = '''import json, os, pathlib, subprocess, sys, time
assert sys.argv[1] == "run", sys.argv
root = pathlib.Path(os.environ["REVIEW_FIXTURE"])
wt, out = pathlib.Path(sys.argv[4]), pathlib.Path(sys.argv[6])
def git(*args):
    return subprocess.check_output(["git", "-C", str(wt), *args], text=True).strip()
if (git("rev-parse", "HEAD") != (root / "head").read_text()
        or (wt / "tracked.txt").read_text() != "executor work\\n"
        or (wt / "keep/existing.txt").read_text() != "suite artifact\\n"
        or sorted(p for p in git("ls-files", "--others", "--exclude-standard").splitlines()
                  if p != "report.txt") != ["keep/existing.txt"]):
    (out / "final.md").write_text("VERDICT: FAIL\\n## Findings\\nThe previous turn's edits remain.")
    sys.exit(0)
plan = json.loads((root / "responses.json").read_text())
row = plan.pop(0)
(root / "responses.json").write_text(json.dumps(plan))
if row.get("signal"):
    (root / row["signal"]).touch()
if row.get("wait"):
    deadline = time.monotonic() + 5
    while not (root / row["wait"]).exists():
        if time.monotonic() >= deadline:
            (out / "final.md").write_text("VERDICT: FAIL\\nTimed out waiting for the fixture suite.")
            sys.exit(0)
        time.sleep(0.01)
for args in row.get("git", []):
    git(*args)
if row.get("conflict"):
    result = subprocess.run(["git", "-C", str(wt), *row["conflict"]],
                            capture_output=True, text=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert git("ls-files", "--unmerged"), result.stdout + result.stderr
for name, content in row.get("files", {}).items():
    path = wt / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes.fromhex(content) if isinstance(content, str) and name.endswith(".bin")
                     else content.encode())
if row.get("stage") or row.get("commit"):
    git("add", "--", *row["files"])
if row.get("commit"):
    git("commit", "-q", "-m", "reviewer commit")
if row.get("empty_commit"):
    git("commit", "-q", "--allow-empty", "-m", "reviewer empty commit")
if row.get("push"):
    pushed = subprocess.run(["git", "-C", str(wt), "push"], capture_output=True, text=True)
    (out / "push.json").write_text(json.dumps({"code": pushed.returncode,
                                              "stderr": pushed.stderr}))
for name, mode in row.get("chmod", {}).items():
    (wt / name).chmod(mode)
(out / "final.md").write_text(row.get("text", "VERDICT: PASS"))
(out / "stderr.log").write_text(row.get("stderr", ""))
(out / "session_id").write_text("fixture-session")
sys.exit(row.get("code", 0))
'''


class ReviewerEdits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-reviewer-edits-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.harness = self.root / "harness"
        self.harness.mkdir()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "REVIEW_FIXTURE": str(self.harness),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        config.ensure_dirs()
        cfg = config.load()
        adapters = self.root / "adapters"
        adapters.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}))
        for harness in {entry["harness"] for entry in cfg["models"].values()}:
            adapter = adapters / f"{harness}.sh"
            adapter.write_text(f"#!{sys.executable}\n{scripted(ADAPTER)}")
            adapter.chmod(0o755)
            (adapters / f"{harness}.toml").write_text(
                '[worker]\nstate = ["$REVIEW_FIXTURE"]\n')
        self.stack.enter_context(patch.object(worker, "auth_ok", return_value=(True, "")))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        self.stack.enter_context(patch.object(run.usage, "account", return_value=(None, True)))
        self.stack.enter_context(patch.object(turns, "transient_wait"))
        self.stack.enter_context(patch.object(turns, "memory_cap_note"))
        self.stack.enter_context(patch.object(turns, "note_turn_meters"))
        self.stack.enter_context(patch.object(transitions, "history_role_tokens"))
        self.wt = self.root / "acme"
        self.wt.mkdir()
        self.git("init", "-q", "-b", "ak/fix-api")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@localhost")
        (self.wt / "tracked.txt").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")
        base = self.git("rev-parse", "HEAD")
        (self.wt / "tracked.txt").write_text("executor work\n")
        self.git("commit", "-qam", "executor work")
        self.head = self.git("rev-parse", "HEAD")
        (self.harness / "head").write_text(self.head)
        (self.wt / "keep").mkdir()
        (self.wt / "keep/existing.txt").write_text("suite artifact\n")
        directory = config.RUNS / "fixture"
        (directory / "round-1").mkdir(parents=True)
        state = {"run_id": "fixture", "title": "fix api", "state": "running", "base": "main", "base_sha": base,
                 "branch": "fix-api", "rounds": 3, "round_summaries": [], "executor": "opus",
                 "reviewer": "astra"}
        self.logs = []
        self.lp = run.Loop(cfg, directory, state, {}, self.logs.append, self.wt,
                           "Review the change.", ["true"], "")
        self.lp.rnd = 1
        self.lp.validation = run.commit_identity(self.wt)
        self.lp.artifacts.add("keep/existing.txt")
        self.archive = self.lp.round_dir / "reviewer-changes.patch"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.wt), *args], text=True).strip()

    def review(self, *responses):
        (self.harness / "responses.json").write_text(json.dumps(responses))
        return run.review(self.lp, "Executor work.", True, "$ true\n[exit 0]\n")

    def input_logs(self):
        return [line for line in self.logs if line.startswith("review inputs: ")]

    def assert_restored(self):
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "ak/fix-api")
        self.assertEqual((self.wt / "tracked.txt").read_text(), "executor work\n")
        self.assertEqual(gitcall.dirty_paths(self.wt), ["keep/existing.txt"])
        self.assertEqual((self.wt / "keep/existing.txt").read_text(), "suite artifact\n")
        gitcall.commit_leftovers(self.wt, self.logs.append, self.lp.artifacts, self.lp.state)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_each_identity_reads_one_commit_and_its_own_tree(self):
        before = dict(head_sha=self.head, tree_sha=self.git("rev-parse", "HEAD^{tree}"))
        after = dict(head_sha=self.git("rev-parse", "HEAD^"), tree_sha=self.git("rev-parse", "HEAD^^{tree}"))
        run_capped = gitcall.run_capped

        def move(*args, **kwargs):
            result = run_capped(*args, **kwargs)
            self.git("update-ref", "HEAD", after["head_sha"])
            return result

        with patch.object(gitcall, "run_capped", side_effect=move) as read:
            self.assertEqual(gitcall.commit_identity(self.wt), before)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(gitcall.commit_identity(self.wt), after)
            self.assertEqual(read.call_count, 2)

    def test_identity_requires_exactly_two_full_object_ids(self):
        head, tree, zero = (digit * 40 + b"\n" for digit in (b"a", b"b", b"0"))
        pair = head + tree
        for raw in (b"", head, pair[:-1], pair + b"\n", pair + head, b" " + pair,
                    pair.replace(b"\n", b"\r\n"), pair.upper(), b"\xff" + pair[1:],
                    zero + tree, head + zero, b"a" * 24 + pair, head[1:] + tree[1:]):
            result = subprocess.CompletedProcess([], 0, raw, b"")
            with self.subTest(raw=raw), patch.object(gitcall, "run_capped", return_value=result):
                with self.assertRaises(config.Error):
                    gitcall.commit_identity(self.wt)

    def test_identity_keeps_the_head_id_and_uses_the_replacement_tree(self):
        parent = self.git("rev-parse", "HEAD^")
        tree = self.git("rev-parse", "HEAD^^{tree}")
        self.git("replace", self.head, parent)
        self.git("tag", "HEAD", parent)
        self.assertEqual(gitcall.commit_identity(self.wt), dict(head_sha=self.head, tree_sha=tree))

    def test_identity_needs_the_commit_and_root_only_even_from_a_subdirectory(self):
        self.git("add", "keep")
        self.git("commit", "-qm", "add subtree")
        head, tree = self.git("rev-parse", "HEAD"), self.git("rev-parse", "HEAD^{tree}")

        for name in ("HEAD:tracked.txt", "HEAD:keep", "HEAD^"):
            self.remove_object(self.git("rev-parse", name))
        with patch.dict(os.environ, GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(gitcall.commit_identity(self.wt / "keep"), dict(head_sha=head, tree_sha=tree))
        self.remove_object(tree)
        with self.assertRaises(config.Error):
            gitcall.commit_identity(self.wt)

    def remove_object(self, oid):
        (self.wt / ".git/objects" / oid[:2] / oid[2:]).unlink()

    def test_merge_identity_needs_neither_the_first_parent_nor_its_tree(self):
        tree = self.git("rev-parse", "HEAD^^{tree}")
        parent_tree = self.git("rev-parse", "HEAD^{tree}")
        side = self.git("commit-tree", tree, "-p", "HEAD^", "-m", "side")
        merge = self.git("commit-tree", tree, "-p", "HEAD", "-p", side, "-m", "merge")
        self.git("update-ref", "HEAD", merge)
        for missing in (parent_tree, self.head):
            with self.subTest(missing=missing):
                self.remove_object(missing)
                self.assertEqual(gitcall.commit_identity(self.wt), dict(head_sha=merge, tree_sha=tree))

    def test_identity_cannot_read_the_commit_from_the_graph_alone(self):
        self.git("commit-graph", "write", "--reachable")
        self.remove_object(self.head)
        with self.assertRaises(config.Error):
            gitcall.commit_identity(self.wt)

    def test_identity_opens_the_root_even_when_replaced(self):
        bad = gitcall.git(self.wt, "hash-object", "-w", "-t", "tree", "--literally", "--stdin", data="bad")
        self.git("replace", "HEAD^{tree}", bad)
        with self.assertRaises(config.Error):
            gitcall.commit_identity(self.wt)

    def test_new_file_never_reaches_next_round(self):
        self.assertEqual(self.review({"files": {"keep/reviewer.txt": "reviewer file\n"},
                                      "text": "VERDICT: FAIL\n## Findings\n"
                                              "- tracked.txt:1 - wrong outcome - correctness"}), "FAIL")
        gitcall.commit_leftovers(self.wt, self.logs.append, self.lp.artifacts, self.lp.state)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head,
                         "the next round committed the reviewer's untracked file")
        self.assert_restored()
        self.assertIn("+reviewer file", self.archive.read_text())
        self.assertNotIn("suite artifact", self.archive.read_text())
        self.assertTrue(any("WARN" in line and "keep/reviewer.txt" in line for line in self.logs))

    def test_tracked_staged_and_committed_edits_are_archived_and_undone(self):
        for mode in ({}, {"stage": True}, {"commit": True}):
            with self.subTest(mode=mode):
                row = {"files": {"tracked.txt": "reviewer edit\n", "new.txt": "reviewer new\n",
                                 "new.bin": "000102ff"}, **mode}
                self.assertEqual(self.review(row), "PASS")
                self.assert_restored()
                saved = self.archive.read_text()
                self.assertIn("+reviewer edit", saved)
                self.assertIn("+reviewer new", saved)
                self.assertIn("GIT binary patch", saved)
                self.assertTrue(any("WARN" in line and "tracked.txt" in line for line in self.logs))

    def test_transport_retry_restores_before_the_next_adapter_call(self):
        self.assertEqual(self.review(
            {"files": {"tracked.txt": "first edit\n"}, "commit": True,
             "code": 1, "text": "", "stderr": "HTTP 503 Service Unavailable"},
            {"files": {"retry.txt": "retry edit\n"}}), "PASS")
        self.assertEqual(len(self.input_logs()), 2)
        self.assert_restored()
        self.assertIn("+first edit", self.archive.read_text())
        self.assertIn("+retry edit", self.archive.read_text())
        self.assertEqual(json.loads((self.harness / "responses.json").read_text()), [])

    def test_no_verdict_ask_restores_both_turns(self):
        self.assertEqual(self.review(
            {"files": {"tracked.txt": "silent edit\n"}, "commit": True,
             "text": "Still reviewing."},
            {"files": {"asked.txt": "extra ask edit\n"}, "stage": True}), "PASS")
        self.assert_restored()
        self.assertIn("+silent edit", self.archive.read_text())
        self.assertIn("+extra ask edit", self.archive.read_text())

    def test_background_signal_does_not_reopen_a_finished_review(self):
        self.assertEqual(self.review(
            {"files": {"tracked.txt": "background edit\n"},
             "stderr": "Background tasks still running"},
            {"files": {"extra.txt": "extra edit\n"}}), "PASS")
        self.assert_restored()
        self.assertIn("+background edit", self.archive.read_text())
        self.assertEqual(len(json.loads((self.harness / "responses.json").read_text())), 1)

    def test_existing_dirty_files_are_restored_even_if_the_reviewer_commits_them(self):
        self.assertEqual(self.review(
            {"files": {"keep/existing.txt": "reviewer artifact edit\n",
                       "keep/new.txt": "reviewer new\n"}, "commit": True}), "PASS")
        self.assert_restored()
        self.assertIn("+reviewer artifact edit", self.archive.read_text())

    def test_fallback_reviewer_starts_on_the_executor_commit(self):
        with patch.object(staffing, "collect_usage", return_value={}), \
                patch.object(staffing, "ready_order", return_value=["spark"]):
            self.assertEqual(self.review(
                {"files": {"tracked.txt": "broken turn edit\n"}, "commit": True,
                 "code": 1, "text": "", "stderr": "codex is not installed"},
                {"files": {"spare.txt": "spare edit\n"}}), "PASS")
        self.assert_restored()
        self.assertIn("+broken turn edit", self.archive.read_text())
        self.assertIn("+spare edit", self.archive.read_text())

    def test_exception_still_restores_the_checkout(self):
        real_call = worker.call

        def stopped(*args, **kwargs):
            real_call(*args, **kwargs)
            raise run.Stopped("fixture stop")

        with patch.object(worker, "call", side_effect=stopped):
            with self.assertRaisesRegex(run.Stopped, "fixture stop"):
                self.review({"files": {"tracked.txt": "stopped edit\n", "stopped.txt": "new\n"},
                             "commit": True})
        self.assert_restored()
        self.assertIn("+stopped edit", self.archive.read_text())

    def test_empty_commit_is_undone_and_named(self):
        self.assertEqual(self.review({"empty_commit": True}), "PASS")
        self.assert_restored()
        self.assertIn(self.head, self.archive.read_text())
        self.assertTrue(any("WARN" in line and "commit" in line for line in self.logs))
        self.assertFalse(any("unreadable" in line for line in self.logs), self.logs)

    def test_read_only_review_needs_no_archive_or_cleanup_warning(self):
        with patch.object(turns, "call_retrying", wraps=turns.call_retrying) as call:
            self.assertEqual(self.review({}), "PASS")
        # the commit a harness loading the checkout's instruction files is given them from
        self.assertEqual(call.call_args.kwargs["rules_at"], self.lp.base_sha)
        self.assert_restored()
        self.assertFalse(self.archive.exists())
        self.assertFalse(any("WARN" in line for line in self.logs), self.logs)

    def test_suite_files_disappearing_during_copy_do_not_abort_review(self):
        build = self.wt / "build"
        build.mkdir()
        (build / "input.o").write_text("existing build input\n")
        with (self.wt / ".git/info/exclude").open("a") as excluded:
            excluded.write("\nbuild/\n")
        real_call = worker.call

        def check_input(cfg, name, body, workspace, out, role, session, **kwargs):
            self.assertEqual((Path(workspace) / "build/input.o").read_text(),
                             "existing build input\n")
            return real_call(cfg, name, body, workspace, out, role, session, **kwargs)

        for directory in (False, True):
            with self.subTest(directory=directory):
                transient = build / "transient"
                if directory:
                    transient.mkdir()
                    (transient / "output.o").touch()
                    real_scandir = os.scandir

                    def vanished(path):
                        if not isinstance(path, int) and Path(path) == transient:
                            (transient / "output.o").unlink()
                            transient.rmdir()
                        return real_scandir(path)

                    deleting = patch.object(os, "scandir", side_effect=vanished)
                else:
                    transient.touch()
                    real_copyfile = deliver.shutil.copyfile

                    def vanished(src, dst, *args, **kwargs):
                        if Path(src) == transient:
                            transient.unlink()
                        return real_copyfile(src, dst, *args, **kwargs)

                    deleting = patch.object(deliver.shutil, "copyfile", side_effect=vanished)
                with deleting, patch.object(worker, "call", side_effect=check_input):
                    self.assertEqual(self.review({}), "PASS")
                self.assertFalse(transient.exists())
                self.assert_restored()
                self.assertFalse(self.archive.exists())
                self.assertFalse(any("WARN" in line for line in self.logs), self.logs)

    def test_no_room_for_the_size_line_keeps_a_complete_review(self):
        def full(message):
            self.logs.append(message)
            if message.startswith("review inputs: "):
                raise OSError(errno.ENOSPC, "no room for the measurement")

        with patch.object(self.lp, "log", full):
            self.assertEqual(self.review({}), "PASS")
        self.assertEqual(len(self.input_logs()), 1)
        self.assert_restored()
        self.assertFalse((self.lp.round_dir / "review-checkout").exists())

    def test_unavailable_allocation_keeps_the_file_and_verdict(self):
        target = self.lp.round_dir / "review-checkout/tracked.txt"
        lstat = Path.lstat
        for missing in (True, False):
            def unavailable(path):
                if path != target:
                    return lstat(path)
                if missing:
                    return SimpleNamespace(st_mode=lstat(path).st_mode)
                raise OSError(errno.ENOSPC, "cannot stat destination")

            with self.subTest(missing=missing), patch.object(Path, "lstat", unavailable):
                self.logs.clear()
                self.assertEqual(self.review({}), "PASS")
                self.assertEqual(self.input_logs(), ["review inputs: allocation unknown"])
                self.assertFalse(any("WARN" in line for line in self.logs), self.logs)

    def test_special_and_unreadable_files_do_not_abort_review(self):
        artifacts = self.wt / "tmp"
        artifacts.mkdir()
        with (self.wt / ".git/info/exclude").open("a") as excluded:
            excluded.write("\ntmp/\n")
        (artifacts / "input.txt").write_text("review input\n")
        os.link(artifacts / "input.txt", artifacts / "second.txt")
        for name, target in (("file.link", "input.txt"), ("dir.link", "."),
                             ("broken.link", "missing")):
            (artifacts / name).symlink_to(target)
        real_call, real_copyfile = worker.call, deliver.shutil.copyfile

        for name in ("server.sock", "events.fifo", "private.txt"):
            with self.subTest(name=name):
                self.logs.clear()
                skipped = artifacts / name
                if name.endswith(".sock"):
                    # A relative bind stays under the UNIX socket pathname limit.
                    with chdir(artifacts), socket.socket(socket.AF_UNIX) as sock:
                        sock.bind(name)
                elif name.endswith(".fifo"):
                    os.mkfifo(skipped)
                else:
                    skipped.write_text("unreadable\n")
                    skipped.chmod(0)

                def copyfile(src, dst, *args, **kwargs):
                    # Inject the denial so the test also works when run as root.
                    if Path(src) == skipped and name == "private.txt":
                        raise PermissionError(f"cannot read {src}")
                    return real_copyfile(src, dst, *args, **kwargs)

                def check_input(cfg, model, body, workspace, out, role, session, **kwargs):
                    files = ("tracked.txt", "keep/existing.txt", "tmp/input.txt", "tmp/second.txt")
                    size = sum((Path(workspace) / f).lstat().st_blocks * 512 for f in files)
                    self.assertEqual(self.input_logs(), [f"review inputs: {size} bytes allocated"])
                    copied = Path(workspace) / "tmp"
                    self.assertFalse((copied / name).exists())
                    self.assertEqual((copied / "input.txt").read_text(), "review input\n")
                    for link, target in (("file.link", "input.txt"), ("dir.link", "."),
                                         ("broken.link", "missing")):
                        self.assertTrue((copied / link).is_symlink())
                        self.assertEqual(os.readlink(copied / link), target)
                    return real_call(cfg, model, body, workspace, out, role, session, **kwargs)

                try:
                    with patch.object(deliver.shutil, "copyfile", side_effect=copyfile), \
                            patch.object(worker, "call", side_effect=check_input):
                        self.assertEqual(self.review({"files": {"probe.txt": "reviewer edit\n"}}),
                                         "PASS")
                    self.assertTrue(any("WARN" in line and str(skipped) in line
                                        for line in self.logs), self.logs)
                    self.assertTrue(skipped.exists())
                    self.assertIn("+reviewer edit", self.archive.read_text())
                    self.assert_restored()
                finally:
                    if name == "private.txt":
                        skipped.chmod(0o600)
                    skipped.unlink()

    def test_read_only_cache_does_not_block_the_next_turn(self):
        cache = self.wt / "cache/mod"
        cache.mkdir(parents=True)
        (cache / "go.mod").write_text("module acme\n")
        cache.chmod(0o555)
        self.addCleanup(cache.chmod, 0o755)
        with (self.wt / ".git/info/exclude").open("a") as excluded:
            excluded.write("\ncache/\n")
        stale = self.lp.round_dir / "review-checkout/cache/mod"
        stale.mkdir(parents=True)
        (stale / "go.mod").write_text("stale copy\n")
        stale.chmod(0)
        real_call = worker.call

        def check_cache(cfg, name, body, workspace, out, role, session, **kwargs):
            self.assertEqual((Path(workspace) / "cache/mod/go.mod").read_text(), "module acme\n")
            return real_call(cfg, name, body, workspace, out, role, session, **kwargs)

        with patch.object(worker, "call", side_effect=check_cache):
            self.assertEqual(self.review({"text": "Still reviewing."}, {}), "PASS")
            self.assertEqual(self.review({"code": 1, "text": "",
                                          "stderr": "HTTP 503 Service Unavailable"}, {}), "PASS")
            self.assertEqual(self.review({}), "PASS")
        self.assertEqual(cache.stat().st_mode & 0o777, 0o555)
        self.assertEqual((cache / "go.mod").read_text(), "module acme\n")
        self.assertFalse((self.lp.round_dir / "review-checkout").exists())
        self.assert_restored()

    def test_read_only_reviewer_directories_are_archived_and_removed(self):
        self.assertEqual(self.review(
            {"files": {"probe/go.mod": "module acme\n"}, "chmod": {"probe": 0o555},
             "text": "Still reviewing."}, {}), "PASS")
        self.assertIn("+module acme", self.archive.read_text())
        self.assertTrue(any("WARN" in line and "probe" in line for line in self.logs), self.logs)
        self.assertEqual(json.loads((self.harness / "responses.json").read_text()), [])
        self.assertFalse((self.lp.round_dir / "review-checkout").exists())
        self.assert_restored()

    @unittest.skipIf(os.geteuid() == 0, "root can read mode-000 files")
    def test_unreadable_reviewer_files_are_skipped_without_losing_the_verdict(self):
        for name in ("secret.txt", "tracked.txt", "keep/existing.txt"):
            with self.subTest(name=name):
                self.logs.clear()
                files = {name: "unreadable edit\n"}
                if name != "secret.txt":
                    files["readable.txt"] = "readable edit\n"
                self.assertEqual(self.review(
                    {"files": files,
                     "chmod": {name: 0}, "text": "Still reviewing."}, {}), "PASS")
                saved = self.archive.read_text()
                if name != "secret.txt":
                    self.assertIn("+readable edit", saved)
                self.assertIn(name, saved)
                self.assertTrue(any("WARN" in line and "skipped" in line and name in line
                                    for line in self.logs), self.logs)
                self.assertEqual(json.loads((self.harness / "responses.json").read_text()), [])
                self.assertFalse((self.lp.round_dir / "review-checkout").exists())
                self.assert_restored()

    @unittest.skipIf(os.geteuid() == 0, "root can read mode-000 files")
    def test_initial_snapshot_skips_unreadable_dirty_files(self):
        real_changes = gitcall.reviewer_changes

        @contextmanager
        def unreadable(wt, out, log, **_kw):
            dirty = Path(wt) / "keep/existing.txt"
            dirty.chmod(0)
            with real_changes(wt, out, log):
                dirty.chmod(0o644)
                yield

        with patch.object(gitcall, "reviewer_changes", side_effect=unreadable):
            self.assertEqual(self.review({}), "PASS")
        self.assertIn("keep/existing.txt", self.archive.read_text())
        self.assertTrue(any("WARN" in line and "skipped" in line and "keep/existing.txt" in line
                            for line in self.logs), self.logs)
        self.assertFalse((self.lp.round_dir / "review-checkout").exists())
        self.assert_restored()

    def test_plain_reviewer_push_cannot_change_shared_refs(self):
        base = self.git("rev-parse", "HEAD~1")
        self.git("branch", "ak/landed", base)
        self.git("update-ref", "refs/remotes/origin/main", base)
        real_call = worker.call
        expected = {}

        def another_run(cfg, name, body, workspace, out, role, session, **kwargs):
            self.assertEqual(run.git(workspace, "rev-parse", "refs/remotes/origin/main"), base)
            self.git("branch", "ak/new-run")
            self.git("update-ref", "refs/remotes/origin/main", self.head)
            expected["refs"] = self.git("for-each-ref", "--format=%(refname) %(objectname)")
            return real_call(cfg, name, body, workspace, out, role, session, **kwargs)

        with patch.object(worker, "call", side_effect=another_run):
            self.assertEqual(self.review({
                "git": [["switch", "-q", "-c", "review-probe"],
                        ["branch", "-D", "ak/landed"]],
                "files": {"probe.txt": "reviewer commit\n"}, "commit": True, "push": True}), "PASS")
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)"),
                         expected["refs"], "the reviewer's push changed shared refs")
        pushed = json.loads((self.lp.dir("reviewer") / "push.json").read_text())
        self.assertNotEqual(pushed["code"], 0, pushed["stderr"])
        self.assert_restored()
        self.assertIn("+reviewer commit", self.archive.read_text())

    def test_branch_switches_and_detached_head_do_not_reach_the_fixer(self):
        for row in (
                {"git": [["switch", "-q", "-c", "probe"]]},
                {"git": [["switch", "-q", "-c", "probe"]],
                 "files": {"probe.txt": "reviewer commit\n"}, "commit": True},
                {"git": [["checkout", "-q", "--detach", "HEAD~1"]]}):
            with self.subTest(row=row):
                try:
                    self.assertEqual(self.review(row), "PASS")
                    self.assert_restored()
                    self.assertIn("# checkout:", self.archive.read_text())
                    (self.wt / "fixer.txt").write_text("fixer work\n")
                    gitcall.commit_leftovers(self.wt, self.logs.append, self.lp.artifacts, self.lp.state)
                    self.assertNotEqual(self.git("rev-parse", "ak/fix-api"), self.head)
                    self.assertEqual(self.git("rev-parse", "ak/fix-api"),
                                     self.git("rev-parse", "HEAD"))
                finally:
                    self.git("symbolic-ref", "HEAD", "refs/heads/ak/fix-api")
                    self.git("reset", "--hard", self.head)
                    if self.git("branch", "--list", "probe"):
                        self.git("branch", "-D", "probe")

    def test_an_alias_moves_no_other_branch(self):
        release = self.git("rev-parse", "HEAD~1")
        self.git("branch", "release", release)
        real_changes = gitcall.reviewer_changes

        @contextmanager
        def watched(wt, out, log):
            with real_changes(wt, out, log):
                yield
            self.assertEqual(run.git(wt, "rev-parse", "refs/heads/release"), release)

        alias = ["symbolic-ref", "refs/heads/ak/fix-api", "refs/heads/release"]
        with patch.object(gitcall, "reviewer_changes", side_effect=watched):
            self.assertEqual(self.review({"git": [alias]}), "PASS")
        self.assert_restored()
        self.assertIn("refs/heads/release", self.archive.read_text())

    def test_conflicted_indexes_are_archived_and_reset_before_the_next_turn(self):
        base = self.git("rev-parse", "HEAD~1")
        self.git("switch", "-qc", "other", base)
        (self.wt / "tracked.txt").write_text("other work\n")
        (self.wt / "binary.bin").write_bytes(b"\x00theirs\xff")
        self.git("add", "tracked.txt", "binary.bin")
        self.git("commit", "-qm", "other work")
        self.git("switch", "-q", "ak/fix-api")
        (self.wt / "binary.bin").write_bytes(b"\x00ours\xff")
        self.git("add", "binary.bin")
        self.git("commit", "-qm", "executor binary")
        self.head = self.git("rev-parse", "HEAD")
        (self.harness / "head").write_text(self.head)
        self.lp.validation = run.commit_identity(self.wt)
        real_call = worker.call

        def unstaged(cfg, name, body, workspace, out, role, session, **kwargs):
            result = real_call(cfg, name, body, workspace, out, role, session, **kwargs)
            self.assertEqual(result[0], 0, turns.tail(Path(out) / "stderr.log"))
            if run.git(workspace, "ls-files", "--unmerged"):
                (Path(workspace) / "staged.txt").write_text("working edit\n")
            return result

        for command, setup in (
                (["merge", "--no-edit", "other"], []),
                (["rebase", "other"], []),
                (["cherry-pick", "other"], []),
                (["stash", "pop", "--quiet"], [
                    ["checkout", "-q", "--detach", base],
                    ["restore", "--source=other", "--staged", "--worktree", "--",
                     "tracked.txt", "binary.bin"],
                    ["stash", "push", "-qm", "probe"],
                    ["checkout", "-q", "ak/fix-api"]])):
            with self.subTest(command=command[0]):
                if self.archive.exists():
                    self.archive.unlink()
                self.logs.clear()
                with patch.object(worker, "call", side_effect=unstaged):
                    self.assertEqual(self.review(
                        {"git": setup, "conflict": command, "files": {"staged.txt": "index edit\n"},
                         "stage": True}), "PASS")
                    self.assertEqual(self.review({}), "PASS")
                saved = self.archive.read_text()
                for content in ("<<<<<<<", "other work", "+index edit", "+working edit"):
                    self.assertIn(content, saved)
                self.assertIn("# unmerged index", saved)
                self.assertIn("GIT binary patch", saved)
                if command[0] != "rebase":
                    for stage in ("2", "3"):
                        section = saved.split(f"# unmerged stage {stage}\n", 1)[1]
                        self.assertIn("GIT binary patch", section.split("# unmerged stage", 1)[0])
                self.assertTrue(any("WARN" in line and "tracked.txt" in line
                                    for line in self.logs), self.logs)
                self.assertEqual(json.loads((self.harness / "responses.json").read_text()), [])
                self.assert_restored()

    def test_unborn_head_is_archived_and_reset_before_the_next_turn(self):
        self.assertEqual(self.review(
            {"git": [["switch", "--orphan", "scratch"]],
             "files": {"orphan.txt": "orphan edit\n"}, "text": "Still reviewing."}, {}), "PASS")
        saved = self.archive.read_text()
        self.assertIn("unborn HEAD", saved)
        self.assertIn("+orphan edit", saved)
        self.assertIn("-executor work", saved)
        self.assertTrue(any("WARN" in line and "unborn HEAD" in line for line in self.logs), self.logs)
        self.assertEqual(json.loads((self.harness / "responses.json").read_text()), [])
        self.assert_restored()

    def test_a_role_fixture_below_a_repository_is_not_a_review_checkout(self):
        def fake(cfg, name, body, workspace, out, role, session, **_kw):
            out.mkdir(parents=True, exist_ok=True)
            (out / "final.md").write_text("VERDICT: PASS")
            return 0, "VERDICT: PASS", None, False

        with patch.object(worker, "call", side_effect=fake):
            for role in ("reviewer", "reviewer-pr"):
                self.assertEqual(turns.call_retrying(
                    self.lp.cfg, "astra", "Review.", self.root, self.lp.dir(role), role,
                    None, self.logs.append)[0], 0)
        self.assertEqual(self.input_logs(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
