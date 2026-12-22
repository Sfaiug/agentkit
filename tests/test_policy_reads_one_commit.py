"""A project's numbers come from one read of its AGENTS.md on the default branch: one git
started by `config.policy`, which every prompt of every seat asks, and so no fetch moving the
branch between reads to combine two commits' numbers into a pair neither declared."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.gitrig import Rig
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import config, gitcall

FIRST = {"review_rounds": 3, "executor_lines": 100, "orchestrator_lines": 50, "extra_rounds": 1,
         "rescope_findings": 4}
SECOND = {"review_rounds": 3, "executor_lines": 300, "orchestrator_lines": 200, "extra_rounds": 0,
          "rescope_findings": 0}


def front(numbers):
    return {"AGENTS.md": "---\n" + "".join(f"{key}: {value}\n" for key, value in numbers.items())
                         + "---\nA project.\n"}


class OneCommit(unittest.TestCase):
    def test_the_numbers_cost_one_read(self):
        with Home() as home:
            akconfig.write(home, ["opus", "astra"], settings={"review_rounds": 5})
            rig = Rig(home, "widgets", files=front(FIRST))
            rig.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
            rig.commit(front(SECOND), "more lines", push=False)     # not the default branch's
            trusted = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1", "GIT_CONFIG_COUNT": "1",
                       "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": str(rig.path)}
            with patch.object(config, "HOME", home.path / ".agentkit"), \
                    patch.dict(os.environ, {**home.env, **trusted}, clear=True), \
                    patch.object(gitcall, "git", wraps=gitcall.git) as git:
                self.assertEqual(config.policy(rig.path), FIRST)
            self.assertEqual(git.call_count, 1)


if __name__ == "__main__":
    unittest.main()
