"""Saving new seats' marks keeps what new seats continue with.

config.toml stages [defaults.continue_with], an empty list included.  A save given only the
marks (orchestrator, workers, reviewers), as a creation or the `c` screen gives them, writes
those and keeps the table as staged; a creation naming the marks the file holds writes
nothing, so a line only a write would drop stays.

Offline: the shipped config in a throwaway HOME.
"""

from pathlib import Path
import sys
import tomllib
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures.sandbox import Sandbox
from agentkit import config

TABLE = {"workers": ["astra"], "reviewers": []}
MARKS = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["fable"]}


class SavedMarks(Sandbox):
    def setUp(self):
        super().setUp()
        self.path = config.HOME / config.CONFIG_NAME
        self.path.write_text((config.REPO / config.DEFAULT_CONFIG_NAME).read_text()
                             + '\n[defaults.continue_with]\nworkers = ["astra"]\nreviewers = []\n')

    def defaults(self):
        return tomllib.loads(self.path.read_text())["defaults"]

    def test_a_save_of_the_marks_keeps_the_table(self):
        config.save(config.load(), MARKS)
        self.assertEqual(self.defaults(), {**MARKS, "continue_with": TABLE})

    def test_a_creation_on_the_marks_held_writes_nothing(self):
        config.save(config.load(), MARKS)
        with self.path.open("a") as file:
            file.write("# by hand\n")
        self.assertEqual(config.remember_defaults(MARKS), "")
        self.assertTrue(self.path.read_text().endswith("# by hand\n"))


if __name__ == "__main__":
    unittest.main()
