"""A reviewer cites an instruction file its checkout omits by its line and quote at the commit."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gitcall, hand_in

RULES = "Run the tests.\r\nNever push.\n"
RULE = "Keep caf\u00e9 names.\nUse tabs.\n"
MASKED = ["AGENTS.md", ".rules"]


class ReviewInstructionEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "AGENTKIT_SESSION": "", "AGENTKIT_RUN": "",
            "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.enterContext(patch.object(config, "HOME", self.root / ".agentkit"))
        self.repo = self.root / "acme"
        (self.repo / ".rules/deep").mkdir(parents=True)
        for name, text in (("AGENTS.md", RULES), (".rules/deep/style.md", RULE),
                           ("api.py", "first line\nwrong answer\n"), ("gone.py", "gone\n")):
            (self.repo / name).write_bytes(text.encode())
        (self.repo / ".rules/link.md").symlink_to("../AGENTS.md")
        (self.repo / "link.md").symlink_to("AGENTS.md")
        (self.root / "outside.md").write_text("outside\n")
        self.git(self.repo, "init", "-q", "-b", "ak/fix-api")
        self.git(self.repo, "config", "user.name", "Fixture")
        self.git(self.repo, "config", "user.email", "fixture@localhost")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-q", "-m", "init")
        self.commit = self.git(self.repo, "rev-parse", "HEAD")
        self.source = self.state()
        out = self.root / "round-1/reviewer"
        out.mkdir(parents=True)
        self.checkout = self.enterContext(gitcall.reviewer_checkout(self.repo, out, [].append))
        (self.checkout / "AGENTS.md").unlink()
        (self.checkout / ".rules/deep/style.md").unlink()
        (self.checkout / ".rules/deep").rmdir()
        (self.checkout / ".rules/link.md").unlink()
        (self.checkout / ".rules").rmdir()
        (self.checkout / "gone.py").unlink()
        self.start()

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def state(self):
        files = {str(path): path.read_bytes() for path in self.repo.rglob("*")
                 if path.is_file() and ".git" not in path.parts}
        return files, self.git(self.repo, "rev-parse", "HEAD"), self.git(self.repo, "status", "--short")

    def start(self, role="reviewer", masked=MASKED):
        checks = {"masked": masked, "commit": self.commit} if masked else None
        self.file = hand_in.start(self.root, self.checkout, role=role, checks=checks)

    def finding(self, site, quote):
        return subprocess.run(
            [sys.executable, str(REPO / "bin/ak"), "hand-in", "finding", site, "wrong rule",
             "misleads workers", "--quote", quote], cwd=self.checkout,
            env={**os.environ, "AK_HAND_IN": self.file}, capture_output=True, text=True, timeout=30)

    def accepted(self, site, quote):
        result = self.finding(site, quote)
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(Path(self.file).read_text().splitlines()[-1])
        self.assertEqual((f"{row['path']}:{row['line']}", row["evidence"]), (site, {"quote": quote}))

    def refused(self, site, quote, why):
        before = Path(self.file).read_bytes()
        result = self.finding(site, quote)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(why, result.stderr)
        self.assertEqual(Path(self.file).read_bytes(), before)

    def test_omitted_files_are_cited_by_their_committed_line_and_quote(self):
        for role in ("reviewer", "reviewer-pr"):
            with self.subTest(role=role):
                self.start(role)
                self.accepted("AGENTS.md:2", RULES)
                self.accepted(".rules/deep/style.md:1", "Keep caf\u00e9 names.")
                self.accepted("api.py:2", "wrong answer")
        self.assertEqual(self.state(), self.source)

    def test_a_moved_head_or_rewritten_file_changes_no_quotable_text(self):
        (self.checkout / "AGENTS.md").write_text("Later rule.\n")
        self.git(self.checkout, "add", "-A")
        self.git(self.checkout, "commit", "-q", "-m", "later")
        self.assertNotEqual(self.git(self.checkout, "rev-parse", "HEAD"), self.commit)
        self.accepted("AGENTS.md:2", "Never push.")
        self.accepted(".rules/deep/style.md:2", "Use tabs.")
        self.refused("AGENTS.md:1", "Later rule.", "quote")
        self.refused("link.md:1", "Later rule.", "inside this checkout")
        self.assertEqual(self.state(), self.source)

    def test_wrong_evidence_and_other_paths_stay_refused(self):
        (self.checkout / "out.md").symlink_to(self.root / "outside.md")
        for site, quote, why in (
                ("AGENTS.md:0", "Never push.", "line from 1 to 2"),
                ("AGENTS.md:3", "Never push.", "line from 1 to 2"),
                ("AGENTS.md:1", "Always push.", "quote"),
                ("AGENTS.md:1", RULES.replace("\r\n", "\n"), "quote"),
                (".rules/deep/style.md:3", "Use tabs.", "line from 1 to 2"),
                (".rules/link.md:1", "AGENTS.md", "regular file"),
                (".rules/deep:1", "style.md", "regular file"),
                (".rules/absent.md:1", "Use tabs.", "regular file"),
                ("agents.md:1", "Never push.", "inside this checkout"),
                ("AGENTS.md.bak:1", "Never push.", "inside this checkout"),
                ("link.md:1", "Never push.", "inside this checkout"),
                ("gone.py:1", "gone", "inside this checkout"),
                (".rules/../gone.py:1", "gone", "inside this checkout"),
                ("out.md:1", "outside", "inside this checkout"),
                ("../../outside.md:1", "outside", "inside this checkout"),
                (f"{self.repo}/AGENTS.md:1", "Never push.", "inside this checkout")):
            with self.subTest(site=site, quote=quote):
                self.refused(site, quote, why)

    def test_a_turn_without_omitted_files_reads_only_its_checkout(self):
        for role, masked in (("reviewer", None), ("reviewer-scratch", MASKED)):
            with self.subTest(role=role):
                self.start(role, masked)
                self.accepted("api.py:2", "wrong answer")
                self.refused("AGENTS.md:2", "Never push.", "inside this checkout")


if __name__ == "__main__":
    unittest.main(verbosity=2)
