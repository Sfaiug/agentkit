"""A delivery lock hashes a checkout or target by its bytes: one with no UTF-8 spelling keeps
its round's tests, and every lock a UTF-8 spelling had stays. Offline."""

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.live_runs import LiveRuns  # noqa: E402
from agentkit import config, deliver, history, land, record, round_tests, suite_times  # noqa: E402

LINE = "sh suite.sh"
ACCENTED = ".merge-de0f8495f88f7d1d9755b9aea1df1ff226f0884fd7526aee637a686718cdc5d4.lock"
REREAD = """
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from agentkit import deliver, record
lp = SimpleNamespace(wt=sys.argv[2], state=record.read_state(Path(sys.argv[3])))
print(sys.getfilesystemencoding(), deliver.turn_path(lp, "origin/main").name)
"""


class LocalSelection(LiveRuns):
    def test_a_rename_uses_its_own_suite_times_and_target_under_a_siblings_git_environment(self):
        other = self.root / "other"
        self.git(self.root, "clone", "-q", self.repo, other)
        self.git(self.repo, "remote", "add", "origin", "https://example.invalid/acme.git")
        for repo, line in ((self.repo, LINE), (other, "sh other.sh")):
            (repo / "AGENTS.md").write_text(f"---\ntests: {line}\n---\n")
            self.git(repo, "add", ".")
            self.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "commit", "-qm", "declare suite")
            self.git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        base = self.git(self.repo, "rev-parse", "HEAD")
        tree = self.git(self.repo, "rev-parse", "HEAD^{tree}")
        new = " test_\ufffd.py"
        (self.repo / "api.py").rename(self.repo / os.fsdecode(new.encode()))
        (self.repo / "AGENTS.md").unlink()
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "rename")
        lp = SimpleNamespace(wt=self.repo, scratch=False, upstream="origin/main", base_sha=base,
                             state={"repo": str(self.repo), "worktree": str(self.repo)})
        turn = deliver.turn_path(lp, lp.upstream)
        times = suite_times._path(suite_times.snapshot(self.repo)[0])
        suite_times._path(suite_times.snapshot(other)[0]).write_text('{"api.py":1}')
        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other),
                        GIT_INDEX_FILE=str(other / ".git/index")):
            for target in (base, None):
                lp.state["target_sha"] = target
                times.unlink(missing_ok=True)
                self.assertIsNone(round_tests.chosen(lp))
                times.write_text('{"api.py":1}')
                with patch.object(land, "red_tests", return_value=[]) as red:
                    self.assertEqual(round_tests.chosen(lp), (LINE, [new]))
                    red.assert_called_once_with(turn, tree)

    def test_a_siblings_edits_cannot_promote_a_rename_with_a_stale_time(self):
        other = self.root / "other"
        self.git(self.root, "clone", "-q", self.repo, other)
        (other / "billing.py").touch()
        self.git(other, "add", ".")
        self.git(other, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "billing")
        (self.repo / "api.py").rename(self.repo / "renamed.py")
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {LINE}\n---\n")
        (self.repo / "shop.py").write_text("other()")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", "rename and edit shop")
        lp = SimpleNamespace(wt=self.repo, scratch=False, upstream="origin/main", base_sha=self.base,
                             state=dict(repo=str(self.repo), worktree=str(self.repo), target_sha=self.base))
        suite_times._path(suite_times.snapshot(self.repo)[0]).write_text('{"renamed.py":150,"other.py":200}')
        past = [("earlier", "renamed.py", {"billing.py"}, 1)]
        with patch.object(history, "round_audit", return_value=({}, past)):
            self.assertEqual(round_tests.chosen(lp), (LINE, ["other.py"]))
            with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other),
                            GIT_INDEX_FILE=str(other / ".git/index")):
                self.assertEqual(round_tests.chosen(lp), (LINE, ["other.py"]))

    def test_a_version_not_timed_yet_is_chosen_at_its_latest_time_but_handed_none(self):
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {LINE}\n---\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "declare suite")
        suite_times.keep(self.repo, b"PASS  api.py (7.0s)\nPASS  other.py (3.0s)\n")
        base = self.git(self.repo, "rev-parse", "HEAD")
        lp = SimpleNamespace(wt=self.repo, scratch=False, upstream="origin/main", base_sha=base,
                             state=dict(repo=str(self.repo), worktree=str(self.repo), target_sha=base))
        self.git(self.repo, "mv", "other.py", "renamed.py")
        self.edit(self.repo, "api.py", 1, "edited test", commit=True)
        self.assertEqual(round_tests.chosen(lp), (LINE, ["api.py", "renamed.py"]))
        self.assertEqual(suite_times.handed(self.repo), "{}")

    def test_diff_keeps_distinct_byte_names_beside_a_literal_replacement_character(self):
        paths = (b"test_\xff.py", b"test_\xfe.py", b"test_\xef\xbf\xbd.py", b"a\rb", b"a\nb")
        for raw in paths:
            (self.repo / os.fsdecode(raw)).touch()
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "new tests")
        changed = suite_times.origins(self.repo, self.base)
        self.assertEqual({name.encode("utf-8", "surrogateescape") for name in changed}, set(paths))
        lp = SimpleNamespace(wt=self.repo, scratch=False, upstream="origin/main", base_sha=self.base,
                             state=dict(repo=str(self.repo), worktree=str(self.repo), target_sha=self.base))
        log = self.root / "suite.log"
        log.write_bytes(b"".join(b"PASS  " + path + b" (2s)\n" for path in paths[:3]))
        suite_times.keep(self.repo, log)
        with patch.object(round_tests.gitcall, "declared_suite", return_value=LINE):
            self.assertEqual(round_tests.chosen(lp), (LINE, ["test_\ufffd.py"]))
            lp.base_sha = "HEAD"    # the same tests now compete for spare time
            self.assertEqual(round_tests.chosen(lp), (LINE, ["test_\ufffd.py"]))

    def test_exact_lock_names(self):
        for url, upstream, name in (
                ("/srv/acmé", "origin/main", ACCENTED),
                ("/srv/acm\udcc3\udca9", "origin/main", ACCENTED),     # `acmé` in the C locale
                ("/srv/acm\udce9", "origin/main",
                 ".merge-a08448b320057082ec51117494a9f95c494f355df0ad7787d367eeecc480d5af.lock"),
                ("/srv/acm\udcff", "origin/main",
                 ".merge-baef0db5ae1801d1caa263bc9df8da07e6b9e12ffa9e7fd95fc39def0c6ac357.lock"),
                ("https://github.com/acme/widget.git", "origin/main",
                 ".merge-02ca4c312493b90c4e1403539a1b3eb7a4b95d7174f16b8b0951375a2efc528c.lock"),
                ("https://github.com/acme/widget.git", "origin/caf\udce9",
                 ".merge-7f9596b571571c9f67ed81d2e8e6856c509f7d14a8ee290f55d3b41081662d86.lock")):
            with self.subTest(url=ascii(url), upstream=ascii(upstream)):
                self.assertEqual(deliver.merge_lock_path(url, upstream).name, name)

    def test_a_raw_byte_checkout_keeps_its_edited_timed_test_with_or_without_origin(self):
        self.repo = self.repo.rename(self.root / os.fsdecode(b"acm\xe9"))
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {LINE}\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", "declare suite")
        base = self.git(self.repo, "rev-parse", "HEAD")
        wt = self.run_on("edit", 1, base=base)
        self.edit(wt, "other.py", 1, "edited test", commit=True)
        lp = SimpleNamespace(wt=wt, scratch=False, upstream="origin/main", base_sha=base,
                             state=dict(self.state("edit"), target_sha=base))
        times = ("acme", json.dumps({"other.py": 1}))
        for origin in (None, "https://example.invalid/acme.git"):
            if origin:
                self.git(self.repo, "remote", "add", "origin", origin)
            with self.subTest(origin=origin), patch.object(suite_times, "snapshot", return_value=times):
                self.assertEqual(round_tests.chosen(lp), (LINE, ["other.py"]))

    def test_a_saved_accented_name_reads_alike_under_another_filesystem_encoding(self):
        directory = config.RUNS / "accented"
        directory.mkdir()
        record.save_state(directory, {"run_id": "accented", "repo": "/srv/acmé"})
        utf8 = "1" if sys.getfilesystemencoding() == "ascii" else "0"
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": utf8, "PYTHONCOERCECLOCALE": "0"}
        encoding, name = subprocess.run(
            [sys.executable, "-c", REREAD, str(REPO), str(self.repo), str(directory)],
            env=env, capture_output=True, text=True, check=True, timeout=30).stdout.split()
        self.assertNotEqual(encoding, sys.getfilesystemencoding())
        self.assertEqual(name, ACCENTED)


if __name__ == "__main__":
    unittest.main()
