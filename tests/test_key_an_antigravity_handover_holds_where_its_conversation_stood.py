"""Move acme from Antigravity to Claude through the popup, with agy 1.5.27's compaction steps."""

import time
import unittest

from fixtures.akbin import REAL_TMUX
import test_key_a_cut_antigravity_turns_handover_holds_what_it_did as agy
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, THIRD
from test_key_card_answers_antigravity import nested, stamp

LATEST = "<summary>\n## Done\n- Uploads can be retried.\n</summary>"
ADDED, KEPT = "The retry button is there. Receipts go out.", "Receipts stay a year."
SINCE = f"**user:** {THIRD}\n\n**gemini:** {KEPT}\n\n"
SAID = agy.SAID + f"**user:** {FIRST}\n\n**gemini:** {ADDED}\n\n" + SINCE


def step(kind, at, payload):
    return kind, nested(1, stamp(at)) + nested(8, stamp(at + 60)), payload


def compacted(at, text):
    return step(23, at, nested(30, nested(5, text.encode())) if text else b"")


def exchange(at, prompt, answer):
    return (step(14, at, nested(19, nested(2, prompt.encode()))),
            step(15, at + 60, nested(20, nested(1, answer.encode()))))


EARLIER = compacted(agy.EPOCH - 180, "<summary>\n## Pending\n- Email receipts.\n</summary>")
BETWEEN = exchange(agy.EPOCH - 120, FIRST, ADDED)
AFTER = exchange(agy.EPOCH + 60, THIRD, KEPT)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnAntigravityHandoverHoldsWhereItsConversationStood(unittest.TestCase):
    Move = agy.ACutAntigravityTurnsHandoverHoldsWhatItDid
    terminal, record, moved, ends_on = Move.terminal, Move.record, Move.moved, Move.ends_on

    def handed_over(self, *steps):
        self.moved(prior=steps)
        return self.ends_on(FIRST, THIRD)

    def test_only_the_last_summary_dated_when_created_and_the_turns_since(self):
        handed = self.handed_over(EARLIER, *BETWEEN, compacted(agy.EPOCH, LATEST), *AFTER)
        at = time.strftime("%Y-%m-%d %H:%M", time.gmtime(agy.EPOCH))
        self.assertEqual(handed, f"{SAID}## Where it stood when last compacted\n\n"
                         f"### {at}\n{LATEST}\n\n### Said since\n\n{SINCE}")

    def test_last_compaction_without_payload_30_never_revives_an_older_summary(self):
        handed = self.handed_over(EARLIER, *BETWEEN, compacted(agy.EPOCH, None), *AFTER)
        self.assertEqual(handed, SAID)

    def test_never_compacted(self):
        self.assertEqual(self.handed_over(*BETWEEN, *AFTER), SAID)


if __name__ == "__main__":
    unittest.main()
