"""The note under `ak models`'s tables opens by saying which tasks each role's rows count: builders
with the reviewers you use now, reviewers with the builders, orchestrators with both, at no other
effort, so each table says whose tasks it counts.

Black-box: the program `AK_BIN` names over tests/test_key_models_own_tables.py's history; judged
by its output.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akboards import ENV
from test_key_models_own_tables import TEAMS, WIDE, home_of


class NoteSaysWhoseTasks(unittest.TestCase):
    def test_the_note_opens_with_which_tasks_a_table_counts(self):
        with home_of(TEAMS) as home:
            done = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
        self.assertEqual(done.code, 0, done.err)
        note = done.out.split("\n\n")[-1].splitlines()
        self.assertTrue(note, done.out)
        self.assertEqual(
            note[0].split(" · ")[0],
            "tasks: builders with the reviewers you use now, reviewers with the builders, "
            "orchestrators with both, at no other effort")


if __name__ == "__main__":
    unittest.main()
