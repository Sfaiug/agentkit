"""Probes and reviewer sandboxes start only after a complete checkout inventory and branch read."""

from contextlib import nullcontext
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fix_run_regression as regression
from agentkit import config, gate, gitcall, handback, prompts, record, roundloop, run

DIAGNOSTIC = "fatal: index file corrupt"
NON_ENGLISH_WARN = "Warnung: Verzeichnis 'drafts/' konnte nicht geoeffnet werden\n"
DESTRUCTIVE = {"reset", "checkout", "clean"}
FAILURES = {
    "tracked": (lambda cmd: "--no-renames" in cmd, (128, "", DIAGNOSTIC)),
    "tracked-partial": (lambda cmd: "--no-renames" in cmd, (0, "", NON_ENGLISH_WARN)),
    "untracked": (lambda cmd: "--others" in cmd, (128, "", DIAGNOSTIC)),
    "branch": (lambda cmd: "symbolic-ref" in cmd, (128, "", DIAGNOSTIC)),
    "partial": (lambda cmd: "--others" in cmd, (0, "", NON_ENGLISH_WARN)),
}


def git_subcommand(cmd):
    index = 1
    while index < len(cmd) and cmd[index].startswith("-"):
        index += 2 if cmd[index] in ("-C", "-c") else 1
    return cmd[index] if index < len(cmd) else ""


class ProbeInventoryFailure(unittest.TestCase):
    setUp = regression.RegressionFailsBefore.setUp
    commit = regression.RegressionFailsBefore.commit
    loop = regression.RegressionFailsBefore.loop

    def fail_once(self, kind):
        match, result = FAILURES[kind]
        real, failed, seen = gitcall.tool_run, [], []

        def tool_run(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            if not failed and match(cmd):
                failed.append(cmd)
                return result
            return real(cmd, *args, **kwargs)
        return patch.object(gitcall, "tool_run", tool_run), seen

    def prepare_work(self, *, dirty_tracked=False):
        (self.wt / "work.txt").write_text("draft work\n")
        if dirty_tracked:
            (self.wt / "keep.txt").write_text("local edit\n")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop()
        lp.state["review"] = {"verdict": "PASS", "done_when": True, "head_sha": head}
        record.save_state(self.directory, lp.state)
        return lp, head

    def assert_preserved(self, head, branch="ak/fix-api", *, dirty_tracked=False):
        self.assertEqual(run.git(self.wt, "rev-parse", "--verify", "HEAD^{commit}"), head)
        if branch:
            self.assertEqual(run.git(self.wt, "symbolic-ref", "--short", "HEAD"), branch)
        else:
            self.assertEqual(gitcall.git_out(self.wt, "symbolic-ref", "--quiet", "HEAD")[0], 1)
        self.assertEqual((self.wt / "work.txt").read_text(), "draft work\n")
        self.assertEqual((self.wt / "keep.txt").read_text(), "local edit\n" if dirty_tracked else "base\n")

    def test_proof_on_refuses_incomplete_inventory_and_retries_cleanly(self):
        for kind in FAILURES:
            with self.subTest(kind=kind):
                self.setUp()
                lp, head = self.prepare_work(dirty_tracked=True)
                log = self.directory / f"proof-{kind}.log"
                injected, seen = self.fail_once(kind)
                with injected, self.assertRaises(config.Error):
                    prompts.proof_on(lp, "true", log, self.base)
                self.assertFalse(DESTRUCTIVE & set(seen), seen)
                self.assertFalse(log.exists())
                self.assertNotIn("probe_checkout", record.read_state(self.directory))
                self.assert_preserved(head, dirty_tracked=True)

                proof = prompts.proof_on(lp, "true", log, self.base)
                self.assertEqual(proof["returncode"], 0)
                self.assert_preserved(head)

    def test_target_fails_refuses_incomplete_inventory_and_retries_cleanly(self):
        for kind in FAILURES:
            with self.subTest(kind=kind):
                self.setUp()
                lp, head = self.prepare_work()
                injected, seen = self.fail_once(kind)
                with injected, patch.object(handback, "start_followups") as repair:
                    self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "")
                self.assertFalse(DESTRUCTIVE & set(seen), seen)
                self.assertFalse((self.directory / "target-probe.log").exists())
                self.assertNotIn("probe_checkout", record.read_state(self.directory))
                repair.assert_not_called()
                self.assert_preserved(head)

                with patch.object(handback, "start_followups", return_value=None):
                    self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "`false`")
                self.assert_preserved(head)

    def test_reviewer_changes_refuses_incomplete_inventory_before_turn_and_retries(self):
        for kind in FAILURES:
            with self.subTest(kind=kind):
                self.setUp()
                _, head = self.prepare_work(dirty_tracked=True)
                out = self.directory / "round-1" / "reviewer"
                out.mkdir(parents=True, exist_ok=True)
                ran = []
                injected, seen = self.fail_once(kind)
                with injected, self.assertRaises(config.Error):
                    with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                        ran.append("turn")
                        (self.wt / "reviewer.txt").write_text("edit\n")
                self.assertEqual(ran, [])
                self.assertFalse(DESTRUCTIVE & set(seen), seen)
                self.assertFalse((out.parent / "reviewer-changes.patch").exists())
                self.assert_preserved(head, dirty_tracked=True)

                with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                    (self.wt / "reviewer.txt").write_text("edit\n")
                    run.git(self.wt, "checkout", "--quiet", "--detach", head)
                self.assertFalse((self.wt / "reviewer.txt").exists())
                self.assertEqual(run.git(self.wt, "symbolic-ref", "HEAD"), "refs/heads/ak/fix-api")
                self.assert_preserved(head, dirty_tracked=True)

    def test_unreadable_directory_blocks_probe_until_readable(self):
        lp, head = self.prepare_work()
        locked = self.wt / "locked"
        locked.mkdir()
        (locked / "secret.txt").write_text("private draft\n")
        locked.chmod(0o000)
        self.addCleanup(lambda: locked.exists() and locked.chmod(0o700))
        log = self.directory / "locked.log"
        with self.assertRaises(config.Error):
            prompts.proof_on(lp, "true", log, self.base)
        self.assertFalse(log.exists())
        self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "")
        self.assertFalse((self.directory / "target-probe.log").exists())

        locked.chmod(0o700)
        self.assertEqual(prompts.proof_on(lp, "true", log, self.base)["returncode"], 0)
        self.assertEqual((locked / "secret.txt").read_text(), "private draft\n")
        self.assert_preserved(head)

        (self.wt / ".gitattributes").write_text("keep.txt filter=failclean\n")
        run.git(self.wt, "config", "filter.failclean.clean", "false")
        os.utime(self.wt / "keep.txt", (2, 2))
        with self.assertRaises(config.Error):
            prompts.proof_on(lp, "true", self.directory / "filter.log", self.base)
        os.utime(self.wt / "keep.txt", (3, 3))
        self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "")
        self.assertFalse((self.directory / "filter.log").exists())

    def test_detached_checkout_and_path_named_head_succeed_across_entries(self):
        for mode in ("detached", "path-head", "tag-head", "git-trace"):
            with self.subTest(mode=mode):
                self.setUp()
                if mode == "tag-head":
                    run.git(self.wt, "commit", "-qm", "Branch tip", "--allow-empty")
                    run.git(self.wt, "tag", "HEAD", self.base)
                lp, head = self.prepare_work()
                branch = "ak/fix-api"
                if mode == "detached":
                    run.git(self.wt, "checkout", "--quiet", "--detach", head)
                    branch = ""
                elif mode == "path-head":
                    (self.wt / "HEAD").write_text("not a ref\n")
                env_ctx = patch.dict(os.environ, {"GIT_TRACE": "1", "GIT_TRACE2": "1"}) if mode == "git-trace" else nullcontext()

                with env_ctx:
                    self.assertIn("work.txt", gitcall.dirty_paths(self.wt, check=True))
                    self.assertEqual(prompts.proof_on(lp, "true", self.directory / "ok.log", self.base)["returncode"], 0)
                    with patch.object(handback, "start_followups", return_value=None):
                        self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "`false`")
                    out = self.directory / "round-1" / "reviewer"
                    out.mkdir(parents=True, exist_ok=True)
                    with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                        (self.wt / "reviewer.txt").write_text("edit\n")
                self.assertFalse((self.wt / "reviewer.txt").exists())
                if mode == "path-head":
                    self.assertEqual((self.wt / "HEAD").read_text(), "not a ref\n")
                self.assert_preserved(head, branch=branch)

    def test_scratch_and_unchecked_observations_stay_unchanged(self):
        plain = self.root / "scratch"
        plain.mkdir()
        lp = self.loop()
        lp.scratch, lp.wt = True, plain
        self.assertEqual(prompts.proof_on(lp, "true", self.directory / "scratch.log")["returncode"], 0)
        with self.fail_once("untracked")[0]:
            self.assertEqual(gitcall.dirty_paths(self.wt), [])

    def test_timestamp_only(self):
        for kind in ("proof", "target"):
            for touch in ("entry", "reset"):
                with self.subTest(kind=kind, touch=touch):
                    self.setUp()
                    run.git(self.wt, "config", "diff.autoRefreshIndex", "false")
                    result = self.wt / "result.txt"
                    result.write_bytes(b"original\n")
                    os.utime(result, (1, 1))
                    self.commit("Track the result on the task branch")
                    lp, head = self.prepare_work()
                    cmd = "out=result.txt; echo output >$out"
                    hook = self.wt / ".git/hooks/post-index-change"
                    if touch == "entry":
                        hook.write_text("#!/bin/sh\necho 'Refreshed file metadata'\n")
                        os.utime(result, (2, 2))
                    else:
                        # The hard reset restores keep.txt before the hook touches it.
                        cmd += " && echo edit >keep.txt && touch .git/probing"
                        hook.write_text("#!/bin/sh\nif test -f .git/probing; then\n"
                                        "  rm .git/probing\n  touch -d @3 keep.txt\nfi\n")
                    hook.chmod(0o755)
                    real, cleanup = gitcall.dirty_paths, []

                    def inventory(*args, **kwargs):
                        paths = real(*args, **kwargs)
                        if result.read_bytes() == b"output\n":
                            if touch == "reset":
                                self.assertEqual((self.wt / "keep.txt").stat().st_mtime, 3)
                            cleanup.append(set(paths))
                        return paths

                    with patch.object(gitcall, "dirty_paths", inventory):
                        if kind == "proof":
                            proof = prompts.proof_on(lp, cmd, self.directory / "proof.log", self.base)
                            self.assertEqual(proof["returncode"], 0)
                        else:
                            self.assertEqual(roundloop.target_fails(lp, "main", f"$ {cmd}\n[exit 1]\n"), "")
                    self.assertEqual(cleanup, [{"result.txt", "work.txt"}])
                    self.assert_preserved(head)
                    self.assertEqual(result.read_bytes(), b"original\n")
                    self.assertNotIn("probe_checkout", record.read_state(self.directory))

    def test_interrupted_probe_keeps_repository_refresh_setting(self):
        run.git(self.wt, "config", "diff.autoRefreshIndex", "false")
        lp, head = self.prepare_work(dirty_tracked=True)
        gitcall.save_probe_checkout(lp, head, "ak/fix-api", {"keep.txt", "work.txt"}, "proof")
        run.git(self.wt, "checkout", "--quiet", "--detach", self.base)
        for name, stamp in (("post-index-change", 4), ("post-checkout", 5)):
            hook = self.wt / ".git/hooks" / name
            hook.write_text(f"#!/bin/sh\ntouch -d @{stamp} keep.txt\n")
            hook.chmod(0o755)
        real, listings = gitcall.dirty_paths, []

        def inventory(*args, **kwargs):
            paths = real(*args, **kwargs)
            listings.append(set(paths))
            return paths

        with patch.object(gitcall, "dirty_paths", inventory):
            self.loop(state=record.read_state(self.directory))
        self.assertEqual(listings, [{"work.txt", "keep.txt"}] * 2)
        self.assert_preserved(head)
        self.assertNotIn("probe_checkout", record.read_state(self.directory))

    def test_ordinary_success_keeps_present_entry_read_count(self):
        real, seen, listings = gitcall.tool_run, [], []

        def record_git(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            if "-z" in cmd:
                listings.append(kwargs.get("decode"))
            else:
                self.assertIsNone(kwargs.get("decode"))
            return real(cmd, *args, **kwargs)

        lp, _ = self.prepare_work()
        with patch.object(gitcall, "tool_run", record_git):
            prompts.proof_on(lp, "true", self.directory / "count.log", self.base)
        self.assertEqual(seen[:seen.index("reset")], ["rev-parse", "symbolic-ref", "diff", "ls-files"])
        self.assertEqual(listings, [gitcall.probe_decode] * 8)  # entry, both resets, verification

        seen.clear()
        listings.clear()
        with patch.object(gitcall, "tool_run", record_git), \
                patch.object(handback, "start_followups", return_value=None):
            self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "`false`")
        self.assertEqual(seen[:seen.index("checkout")],
                         ["rev-parse", "rev-parse", "symbolic-ref", "diff", "ls-files", "diff", "diff"])
        self.assertEqual(listings, [gitcall.probe_decode] * 7)  # entry cached read, no reset

        seen.clear()
        listings.clear()
        out = self.directory / "round-1" / "reviewer"
        out.mkdir(parents=True, exist_ok=True)
        with patch.object(gitcall, "tool_run", record_git):
            with gitcall.reviewer_changes(self.wt, out, self.logs.append):
                entry = list(seen)
        self.assertEqual(entry[:entry.index("write-tree")],
                         ["rev-parse", "symbolic-ref", "diff", "ls-files"])
        self.assertEqual(listings, [None, None])

    def test_index_only_draft(self):
        def staged_entries():
            return run.git(self.wt, "ls-files", "--stage", "-z")

        def working_bytes():
            return {p.relative_to(self.wt): p.read_bytes()
                    for p in sorted(self.wt.rglob("*"))
                    if ".git" not in p.parts and p.is_file()}

        def intercept_cached(result):
            real, matched, seen = gitcall.tool_run, [], []

            def tool_run(cmd, *args, **kwargs):
                seen.append(git_subcommand(cmd))
                if result is not None and not matched and "--cached" in cmd:
                    matched.append(cmd)
                    return result
                return real(cmd, *args, **kwargs)
            return patch.object(gitcall, "tool_run", tool_run), seen, matched

        for case in ("staged-new-removed", "staged-edit-restored"):
            with self.subTest(case=case):
                self.setUp()
                lp, head = self.prepare_work()
                if case == "staged-new-removed":
                    draft = self.wt / "draft.txt"
                    draft.write_bytes(b"staged only draft\n")
                    run.git(self.wt, "add", "draft.txt")
                    draft.unlink()
                    staged_path, staged_text = "draft.txt", "staged only draft"
                else:
                    keep = self.wt / "keep.txt"
                    keep.write_bytes(b"staged only edit\n")
                    run.git(self.wt, "add", "keep.txt")
                    keep.write_bytes(b"base\n")
                    staged_path, staged_text = "keep.txt", "staged only edit"
                self.assertEqual(gitcall.git_out(self.wt, "diff", "--quiet", "HEAD", "--")[0], 0)
                before_staged = staged_entries()
                before_working = working_bytes()
                injected, seen, _ = intercept_cached(None)
                with injected, \
                        patch.object(gate, "run_suite", wraps=gate.run_suite) as suite, \
                        patch.object(gitcall, "save_probe_checkout", wraps=gitcall.save_probe_checkout) as save, \
                        patch.object(handback, "start_followups") as repair:
                    self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "")
                self.assertFalse(DESTRUCTIVE & set(seen), seen)
                suite.assert_not_called()
                save.assert_not_called()
                repair.assert_not_called()
                self.assertFalse((self.directory / "target-probe.log").exists())
                self.assertNotIn("probe_checkout", record.read_state(self.directory))
                self.assertEqual(staged_entries(), before_staged)
                self.assertEqual(run.git(self.wt, "show", f":{staged_path}"), staged_text)
                self.assertEqual(working_bytes(), before_working)
                self.assert_preserved(head)

                run.git(self.wt, "reset", "--quiet", "HEAD", "--")
                with patch.object(gate, "run_suite", wraps=gate.run_suite) as suite, \
                        patch.object(handback, "start_followups", return_value=None):
                    self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "`false`")
                suite.assert_called_once()
                self.assertTrue((self.directory / "target-probe.log").exists())
                self.assertNotIn("probe_checkout", record.read_state(self.directory))
                self.assert_preserved(head)

        for kind, result in (("index-error", (128, "", DIAGNOSTIC)),
                             ("index-diagnostic", (0, "", NON_ENGLISH_WARN)),
                             ("index-stopped", (None, "", "timed out"))):
            with self.subTest(kind=kind):
                self.setUp()
                lp, head = self.prepare_work()
                before_staged = staged_entries()
                before_working = working_bytes()
                injected, seen, matched = intercept_cached(result)
                with injected, \
                        patch.object(gate, "run_suite", wraps=gate.run_suite) as suite, \
                        patch.object(gitcall, "save_probe_checkout", wraps=gitcall.save_probe_checkout) as save, \
                        patch.object(handback, "start_followups") as repair:
                    if kind == "index-stopped":
                        with self.assertRaises(gitcall.Stopped):
                            roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n")
                    else:
                        self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "")
                self.assertEqual(len(matched), 1)
                self.assertFalse(DESTRUCTIVE & set(seen), seen)
                suite.assert_not_called()
                save.assert_not_called()
                repair.assert_not_called()
                self.assertFalse((self.directory / "target-probe.log").exists())
                self.assertNotIn("probe_checkout", record.read_state(self.directory))
                self.assertEqual(staged_entries(), before_staged)
                self.assertEqual(working_bytes(), before_working)
                self.assert_preserved(head)

                with patch.object(gate, "run_suite", wraps=gate.run_suite) as suite, \
                        patch.object(handback, "start_followups", return_value=None):
                    self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "`false`")
                suite.assert_called_once()
                self.assert_preserved(head)


if __name__ == "__main__":
    unittest.main(verbosity=2)
