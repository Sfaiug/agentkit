"""A builder a resume hands an interrupted round to starts its own conversation.

When `ak run resume` takes an unfinished round away from the saved builder (here, an unanswered
saved self-review handing round 3 from vale to reef), the replacement builder's turn starts
fresh with no session argument and receives the full prompt -- the handover note naming the
previous builder, `## Reviewer findings to fix`, and the finding of the review before it --
instead of resuming the previous builder's session with the host-interruption continuation.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_a_resumed_self_review_weighs_earlier_writers import stage


class AReplacementBuilderStartsItsOwnConversation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fakes, cls.done, cls.state = stage(cls, answered=False)

    def test_reef_starts_fresh_with_findings_and_handover_note(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        [turn] = self.fakes["muse"].runs()
        self.assertEqual((turn["role"], turn["argv"][5:]), ("fixer", []))
        prompt = Path(turn["argv"][3]).read_text()
        self.assertIn("## Reviewer findings to fix", prompt)
        self.assertIn("retry.txt:1", prompt)
        self.assertIn("fixture defect", prompt)
        self.assertIn("## Another model started this round", prompt)
        self.assertIn("vale began this round", prompt)
        self.assertNotIn("do not start over.", prompt)


if __name__ == "__main__":
    unittest.main()
