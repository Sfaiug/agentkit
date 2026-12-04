"""Saving new seats' marks keeps what new seats continue with.

config.toml stages [defaults.continue_with], an empty list included.  A save given only the
marks (orchestrator, workers, reviewers), as a creation gives them, writes those and keeps the
table as staged; one giving a table of its own, as the `c` screen does, writes that one, and
one giving no table at all is refused with the file left as it was.  A creation naming the
marks the file holds writes nothing, so a line only a write would drop stays.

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

    def test_a_save_giving_its_own_table_writes_that_one(self):
        given = {**MARKS, "continue_with": {"workers": ["fable"]}, "custom": {"on": True}}
        config.save(config.load(), given)
        self.assertEqual(self.defaults(), given)

    def test_a_save_giving_no_table_is_refused(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(config.Error, r"\[defaults\] is not a table"):
            config.save(config.load(), MARKS["workers"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_creation_on_the_marks_held_writes_nothing(self):
        config.save(config.load(), MARKS)
        with self.path.open("a") as file:
            file.write("# by hand\n")
        self.assertEqual(config.remember_defaults(MARKS), "")
        self.assertTrue(self.path.read_text().endswith("# by hand\n"))


if __name__ == "__main__":
    unittest.main()
