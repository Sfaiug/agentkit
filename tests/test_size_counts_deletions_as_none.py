"""A change that only deletes adds no line to its size, however git aligns its lines: each of
git's diffs prints a kept line as deleted and added back somewhere -- its default past its cost
limit on a long file, histogram among repeated lines, minimal among separators -- so
`transitions` counts a line a file both deletes and adds in neither."""

import os
import random
import subprocess
import unittest

from fixtures.sandbox import Sandbox
from agentkit import transitions


class DeletionsAddNothing(Sandbox):
    def git(self, *args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, env=env,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for name, lines in files.items():
            (self.repo / name).write_text("".join(lines))
        self.git("add", "-A")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "Cases")
        return self.git("rev-parse", "HEAD")

    def assertDeletingAddsNothing(self, files, kept):
        self.repo = self.root / "widget"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        base = self.commit(files)
        head = self.commit({name: [line for line in lines if kept(line)] for name, lines in files.items()})
        for algorithm in ("myers", "histogram", "minimal", "patience"):
            with self.subTest(algorithm):
                self.git("config", "diff.algorithm", algorithm)
                self.assertEqual(transitions.diff_lines(self.repo, base, head, added_only=True), 0)
                read, carried = transitions.reviewed_lines(self.repo, base, head)
                self.assertEqual((sum(read.values()), carried), (0, 0))

    def test_scattered_deletions_from_a_long_file_add_no_line(self):
        blocks = [f"def test_case_{i}():\n    row = make_row({i % 7})\n    assert row.ok\n\n" for i in range(3000)]
        kept = random.Random(7)
        self.assertDeletingAddsNothing({"test_cases.py": blocks}, lambda _: kept.random() < 0.3)

    def test_scattered_deletions_from_repeated_lines_add_no_line(self):
        rows = random.Random(7)
        self.assertDeletingAddsNothing({"rows.txt": [rows.choice("ABCDE") + "\n" for _ in range(5000)]},
                                       lambda _: rows.random() < 0.3)

    def test_a_line_deleted_between_repeated_ones_adds_no_line(self):
        self.assertDeletingAddsNothing({"case.py": ["pass\n", "removed()\n", "pass\n", "pass\n"]},
                                       lambda line: line != "removed()\n")

    def test_the_separators_kept_of_deleted_records_add_no_line(self):
        records = [line for n in range(48)
                   for line in (f"id={n}\n", "color=blue\n", "count=2\n", "active=true\n", "---\n")]
        self.assertDeletingAddsNothing({"records.txt": records}, lambda line: line == "---\n")


if __name__ == "__main__":
    unittest.main()
