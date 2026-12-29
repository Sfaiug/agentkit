"""A run an older ak left in the middle of a proof goes back to its branch when it is resumed.

Until 2027 a proof switched the run's own checkout to another commit and kept a receipt of what to
put back. This file goes with `gitcall.restore_probe_checkout`."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import test_fix_run_regression as regression
from agentkit import config, gitcall, record, run

# A draft that was there, and a proof's output whose name reads the same once decoded as text.
PAIRS = {b"notes\r.txt": b"notes\n.txt", b"other\n.txt": b"other\r.txt",
         b"byte\xe9": b"byte\xef\xbf\xbd", b"text\xef\xbf\xbd": b"text\xe9",
         b"caf\xc3\xa9[1]": b"caf\xe9[1]"}


class ProbeResume(unittest.TestCase):
    commit = regression.RegressionFailsBefore.commit
    loop = regression.RegressionFailsBefore.loop
    assert_restored = regression.RegressionFailsBefore.assert_restored

    def setUp(self):
        regression.RegressionFailsBefore.setUp(self)
        (self.wt / "keep.txt").write_text("branch\n")
        (self.wt / "branch-only.txt").write_text("branch\n")
        self.commit("Work")
        self.head = run.git(self.wt, "rev-parse", "HEAD")

    def path(self, name):
        return self.wt / os.fsdecode(name)

    def interrupted(self, *drafts, **receipt):
        """The checkout and its receipt as a proof on base, killed, left them."""
        for draft in drafts:
            self.path(draft).write_bytes(b"draft")
        lp = self.loop()
        lp.state["probe_checkout"] = {"head": self.head, "branch": "ak/fix-api", "label": "proof",
                                      **receipt}
        lp.write()
        run.git(self.wt, "checkout", "-q", "--detach", self.base)
        for name in ("keep.txt", "branch-only.txt", "output"):
            (self.wt / name).write_text("output\n")

    def resume(self):
        self.loop(state=record.read_state(self.directory))

    def assert_back(self, *drafts):
        self.assertNotIn("probe_checkout", record.read_state(self.directory))
        self.assertFalse((self.wt / "output").exists())
        for draft in drafts:
            self.assertEqual(self.path(draft).read_bytes(), b"draft")
            self.path(draft).unlink()
        self.assert_restored(self.head)

    def test_the_proofs_output_goes_and_every_draft_stays(self):
        self.interrupted(*PAIRS, before_hex=[name.hex() for name in PAIRS])
        for name in PAIRS.values():
            self.path(name).write_bytes(b"output")
        self.resume()
        for name in PAIRS.values():
            self.assertFalse(self.path(name).exists(), name)
        self.assert_back(*PAIRS)

    def test_a_restore_that_failed_or_was_killed_is_tried_again(self):
        real = gitcall.git
        for step, end in (("checkout", ""), ("clean", ""), ("checkout", SystemExit)):
            with self.subTest(step=step, end=end):
                self.interrupted(b"draft", before_hex=[b"draft".hex()])

                def refuse(repo, *args, **kwargs):
                    if args[0] != step:
                        return real(repo, *args, **kwargs)
                    if end:
                        raise end
                    return ""

                with patch.object(gitcall, "git", refuse), \
                        self.assertRaises(end or config.Error):
                    self.resume()
                self.assertIn("probe_checkout", record.read_state(self.directory))
                self.resume()
                self.assert_back(b"draft")

    def test_failed_cleanup_stays_on_the_revision_that_can_see_the_output(self):
        (self.wt / ".gitignore").write_text("build/\n")
        self.commit("Ignore build products")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        self.interrupted(before_hex=[])
        build = self.wt / "build"
        build.mkdir()
        result = build / "result"
        result.write_text("from base")

        # Until reset removes the overlay, both revisions ignore the proof's output.
        run.git(self.wt, "restore", "keep.txt")
        run.git(self.wt, "restore", "--source", self.head, "--staged", "--worktree", "--", ".gitignore")
        ask = gitcall.tool_run
        with patch.object(gitcall, "tool_run", lambda cmd, *args, **kwargs:
                          (128, "", "index locked") if "reset" in cmd else ask(cmd, *args, **kwargs)), \
                self.assertRaises(config.Error):
            self.resume()
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.base)
        self.assertIn("probe_checkout", record.read_state(self.directory))

        build.chmod(0o555)
        try:
            with self.assertRaises(config.Error):
                self.resume()
            self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.base)
            self.assertIn("probe_checkout", record.read_state(self.directory))
        finally:
            build.chmod(0o755)
        self.resume()
        self.assertFalse(result.exists())
        self.assert_back()

    def test_a_listing_git_could_not_finish_is_not_read_as_nothing_left_to_clean(self):
        ask = gitcall.tool_run
        for code, error in ((0, "warning: could not open directory 'output/'"), (None, "timed out")):
            with self.subTest(error=error):
                self.interrupted(b"draft", before_hex=[b"draft".hex()])
                (self.wt / "branch-only.txt").unlink()  # Let checkout succeed if attempted.
                with patch.object(gitcall, "tool_run", lambda cmd, *args, **kwargs:
                                  (code, "", error) if "--others" in cmd else ask(cmd, *args, **kwargs)), \
                        self.assertRaisesRegex(config.Error, error):
                    self.resume()
                self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), self.base)
                self.assertIn("probe_checkout", record.read_state(self.directory))
                self.resume()
                self.assert_back(b"draft")

    def test_names_kept_as_text_are_believed_only_where_they_name_one_file(self):
        self.interrupted("café".encode(), before=["café"])
        self.resume()
        self.assert_back("café".encode())
        for draft, named in ((b"hidden\r.txt", "hidden\n.txt"), (b"hidden\xe9.txt", "hidden\ufffd.txt")):
            with self.subTest(named=named):
                self.interrupted(draft, before=[named])
                with self.assertRaisesRegex(config.Error, "ambiguous saved paths"):
                    self.resume()
                self.assertEqual(self.path(draft).read_bytes(), b"draft")
                self.assertEqual((self.wt / "output").read_text(), "output\n")
                self.assertIn("probe_checkout", record.read_state(self.directory))
                run.git(self.wt, "clean", "-qfd")
                run.git(self.wt, "checkout", "-qf", "ak/fix-api")


if __name__ == "__main__":
    unittest.main(verbosity=2)
