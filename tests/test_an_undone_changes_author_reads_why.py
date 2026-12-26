"""The author of a merged change taken back out with `git revert` reads one line, once.

Offline: temporary HOME (`Sandbox`), real local git repository, real SQLite history, and fake seats.
"""

from pathlib import Path
import shutil, subprocess, unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import deliver, gitcall, history, orch, record, watch

PR_BASE, NOW = "https://github.com/acme/widget/pull/", 2_000_000


class UndoneChangeAuthorReadsWhy(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "widget"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit("init.txt", "base\n", "Initial commit")
        self.rows, self.typed, self.logs = [{"name": "seat-a", "created": 100, "exited": False}], [], []
        self.stack.enter_context(patch.object(orch, "sessions", lambda: list(self.rows)))
        self.stack.enter_context(patch.object(orch, "find", lambda n: next((s for s in self.rows if s["name"] == n), None)))
        self.stack.enter_context(patch.object(watch, "save_state"))
        self.type_fn = lambda seat, line, _log, typed=None, **_kw: self.typed.append((seat["name"], line, typed)) or True
        self.stack.enter_context(patch.object(watch, "type_at_prompt", side_effect=lambda *a, **kw: self.type_fn(*a, **kw)))

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=self.repo, capture_output=True, text=True, check=True, timeout=10).stdout.strip()

    def commit(self, filename, content, message):
        (self.repo / filename).write_text(content)
        self.git("add", filename)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def merged_run(self, run_id, title, sha, seat="seat-a", pr_num=1):
        run_dir = self.ended(
            run_id, owner=seat, title=title, merged=True, repo=str(self.repo), worktree=str(self.repo),
            target="origin/main", base="origin/main", merge_sha=sha, pr=f"{PR_BASE}{pr_num}",
            finished_at=NOW - 90_000)
        history.start_run(run_id, repo=str(self.repo), session=seat)
        history.update_run(run_id, final_state="pass", verdict="PASS", merge_sha=sha)
        return run_dir

    def mark(self, run_id, title, base_sha, sha, log=None):
        st = {"run_id": run_id, "title": title, "repo": str(self.repo), "worktree": str(self.repo),
              "target": "origin/main", "base": "origin/main", "base_sha": base_sha, "delivery_sha": sha}
        deliver.mark_merged(st, self.repo, sha, log=self.logs.append if log is None else log)
        return st

    def revert(self, target_sha, run_id, title, base_sha=None, log=None):
        self.git("revert", "--no-edit", target_sha)
        head = self.git("rev-parse", "HEAD")
        return head, self.mark(run_id, title, base_sha or target_sha, head, log=log)

    def tick(self, now=NOW, dry_run=False):
        watch.after_merge_checks({}, dry_run, self.logs.append, now=now)

    def test_reverted_run_seat_reads_exact_line_once_and_dry_run_is_silent(self):
        sha_b = self.commit("sums.py", "bug\n", "Fix the sums")
        fix_b = self.merged_run("fix-b", "Fix the sums", sha_b, pr_num=7)
        rev, repair = self.revert(sha_b, "mend-sums", "Make main pass `sh suite.sh` again")
        expected = (f"Fix the sums ({sha_b[:12]}, run fix-b) was taken back out of main by "
                    "run mend-sums, Make main pass `sh suite.sh` again. Decide the next step.")
        self.assertTrue(repair["merged"])

        self.tick(dry_run=True)
        self.assertEqual(self.typed, [])
        self.assertIn(f"would tell fix-b's seat: {expected}", self.logs)
        self.assertIsNone(record.read_state(fix_b)["undone"]["notified"])

        self.tick(NOW)
        self.tick(NOW + 60)
        self.assertEqual(self.typed, [("seat-a", expected, None)])
        self.assertEqual(record.read_state(fix_b)["undone"]["notified"], NOW)
        deliver.mark_merged(repair, self.repo, rev, log=self.logs.append)
        self.tick(NOW + 120)
        self.assertEqual(len(self.typed), 1)

    def test_waits_for_prompt_keeps_composer_receipt_and_falls_back_when_closed(self):
        sha_b = self.commit("sums.py", "bug\n", "Fix the sums")
        fix_b = self.merged_run("fix-b", "Fix the sums", sha_b, pr_num=7)
        self.merged_run("other", "Other", self.git("rev-parse", "HEAD~1"), seat="seat-b", pr_num=8)
        self.revert(sha_b, "mend-sums", "Repair main")
        calls = []

        def flaky(seat, line, _log, typed=None, receipt=None, **_kw):
            calls.append((seat["name"], typed))
            if len(calls) == 2:
                receipt({"line": line, "seat": seat["created"]})
            return len(calls) >= 3

        self.type_fn = flaky
        self.tick(NOW)
        self.assertIsNone(record.read_state(fix_b)["undone"]["typed"])
        self.tick(NOW + 10)
        saved = record.read_state(fix_b)["undone"]["typed"]
        self.assertEqual(saved["seat"], 100)
        self.rows.append({"name": "seat-b", "created": 200, "exited": False})
        self.tick(NOW + 20)
        self.assertEqual(calls, [("seat-a", None), ("seat-a", None), ("seat-a", saved)])
        self.assertEqual((record.read_state(fix_b)["undone"]["notified"], record.read_state(fix_b)["undone"]["typed"]),
                         (NOW + 20, None))

        sha_c = self.commit("extra.py", "c\n", "Add extra")
        self.merged_run("fix-c", "Add extra", sha_c, seat="seat-closed", pr_num=9)
        self.revert(sha_c, "mend-c", "Undo extra")
        self.type_fn = lambda seat, line, _log, **_kw: self.typed.append((seat["name"], line)) or True
        self.tick(NOW + 30)
        self.assertEqual(self.typed[-1][0], "seat-b")
        self.assertIn("Add extra", self.typed[-1][1])

    def test_range_scoping_revert_of_revert_and_non_ak_commits(self):
        outside = self.commit("outside.txt", "human\n", "Outside commit")
        sha_a = self.commit("a.txt", "a\n", "Change A")
        dir_a = self.merged_run("run-a", "Change A", sha_a, pr_num=2)
        self.git("revert", "--no-edit", outside)
        rev_a, _ = self.revert(sha_a, "rev-a", "Revert A", base_sha=sha_a)
        dir_rev = self.merged_run("rev-a", "Revert A", rev_a, seat="seat-rev", pr_num=3)
        self.assertEqual(record.read_state(dir_a)["undone"]["by"], "rev-a")

        follow = self.commit("c.txt", "c\n", "Unrelated follow-up")
        self.mark("follow", "Unrelated", rev_a, follow)
        self.revert(rev_a, "restore-a", "Restore A", base_sha=follow)
        self.assertEqual(record.read_state(dir_rev)["undone"]["by"], "restore-a")
        self.rows.append({"name": "seat-rev", "created": 150, "exited": False})
        self.tick(NOW)
        told = {seat: line for seat, line, _ in self.typed}
        self.assertIn("run rev-a", told["seat-a"])
        self.assertIn("run restore-a", told["seat-rev"])

    def test_revert_reapplied_in_same_delivery_tells_nobody_unless_reverted_again(self):
        sha = self.commit("sums.py", "one\n", "Fix the sums")
        fix_b = self.merged_run("fix-b", "Fix the sums", sha, pr_num=10)
        self.git("checkout", "-qb", "mend")
        self.git("revert", "--no-edit", sha)
        self.git("revert", "--no-edit", "HEAD")
        head = self.commit("other.py", "mend\n", "Mend the test")
        self.mark("mend-sums", "Make main pass", sha, head)
        self.tick(NOW)
        self.assertEqual(self.typed, [])
        self.assertIsNone(record.read_state(fix_b).get("undone"))

        # Rebased onto a moved target: commit IDs changed, yet the reapply still cancels the revert.
        self.git("checkout", "-q", "main")
        tip = self.commit("else.py", "x\n", "Another change lands first")
        self.git("checkout", "-q", "mend")
        self.git("rebase", tip)
        rebased_head = self.git("rev-parse", "HEAD")
        self.mark("mend-rebased", "Make main pass", tip, rebased_head)
        self.tick(NOW)
        self.assertEqual(self.typed, [])
        self.assertIsNone(record.read_state(fix_b).get("undone"))

        # Reverting the reapply in the same (rebased) range takes fix-b back out again.
        self.git("revert", "--no-edit", "HEAD~1")
        self.mark("mend-again", "Undo after reapply", tip, self.git("rev-parse", "HEAD"))
        self.tick(NOW)
        self.assertEqual(len(self.typed), 1)
        self.assertIn("run mend-again", self.typed[0][1])

    def test_gone_dir_git_error_history_error_and_long_title_never_fail_merge(self):
        sha_gone = self.commit("gone.txt", "x\n", "Gone change")
        gone_dir = self.merged_run("gone-run", "Gone change", sha_gone, pr_num=4)
        shutil.rmtree(gone_dir)
        self.assertTrue(self.revert(sha_gone, "mend-gone", "Undo gone")[1]["merged"])
        self.assertFalse(gone_dir.exists())

        sha_bad = self.commit("bad.txt", "y\n", "Bad change")
        bad_dir = self.merged_run("bad-run", "Bad change", sha_bad, pr_num=5)
        self.git("revert", "--no-edit", sha_bad)
        rev_bad, git_logs, hist_logs = self.git("rev-parse", "HEAD"), [], []
        with patch.object(gitcall, "git_out", side_effect=gitcall.Stopped("git timed out")):
            self.assertTrue(self.mark("mend-git", "Undo bad", sha_bad, rev_bad, log=git_logs.append)["merged"])
        for suffix in ("-wal", "-shm"):
            Path(f"{history.path()}{suffix}").unlink(missing_ok=True)
        history.path().write_bytes(b"not a sqlite database")
        self.assertTrue(self.mark("mend-hist", "Undo bad", sha_bad, rev_bad, log=hist_logs.append)["merged"])
        self.assertIsNone(record.read_state(bad_dir).get("undone"))
        self.assertTrue(all(any("WARN" in line for line in logs) for logs in (git_logs, hist_logs)))

        long_title = "Very long change title " * (watch.longest() // 20 + 2)
        record.save_state(bad_dir, {**record.read_state(bad_dir), "title": long_title,
                                    "undone": {"by": "mend-long", "title": "Repair", "commit": sha_bad,
                                               "target": "main", "typed": None, "notified": None}})
        self.tick(NOW)
        self.assertEqual(len(self.typed), 1)
        self.assertIsNone(watch.too_long(self.typed[0][1]))
        self.assertIn("Result:", self.typed[0][1])
        self.assertIn(long_title.strip(), (bad_dir / "result.md").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
