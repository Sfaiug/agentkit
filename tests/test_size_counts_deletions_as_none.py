"""A change that only deletes adds no line to its size, however long the file it deletes from:
git's default diff, past its cost limit, prints scattered deletions as lines deleted and added
back, so `transitions` counts with the histogram diff."""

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

    def commit(self, blocks):
        (self.repo / "test_cases.py").write_text("".join(blocks))
        self.git("add", "-A")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "Cases")
        return self.git("rev-parse", "HEAD")

    def test_scattered_deletions_from_a_long_file_add_no_line(self):
        self.repo = self.root / "widget"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        blocks = [f"def test_case_{i}():\n    row = make_row({i % 7})\n    assert row.ok\n\n" for i in range(3000)]
        base = self.commit(blocks)
        kept = random.Random(7)
        head = self.commit([block for block in blocks if kept.random() < 0.3])
        self.assertEqual(transitions.diff_lines(self.repo, base, head, added_only=True), 0)
        read, carried = transitions.reviewed_lines(self.repo, base, head)
        self.assertEqual((sum(read.values()), carried), (0, 0))


if __name__ == "__main__":
    unittest.main()
