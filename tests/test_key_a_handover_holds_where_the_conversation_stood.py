"""A seat moved to another harness's model finds, in its handover file, the summary its last
compaction left its conversation, dated, between that conversation and its owner's words: the
account of where the work stood that its model worked from, which its conversation as its
harness reads it back leaves out.  Black-box: `AK_BIN`'s popup moves a seat from Claude to Grok
as test_key_a_handover_ends_on_what_its_owner_said.py moves one, its conversation written as
Claude Code writes a compacted one."""

from datetime import datetime, timezone
import json
import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.hookdrive import Hooks, conversation
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, SECOND, THIRD

SUMMARY = ("This session is being continued from a previous conversation that ran out of "
           "context. The summary below covers the earlier portion of the conversation.\n\n"
           "## Pending Tasks\n- Email a receipt after every upload.\n")
LATER = "Summary:\n1. The retry button is on the upload page; receipts go out next.\n"
SAID = "## Its conversation on opus\n\n" + "".join(
    f"**user:** {text}\n\n" for text in (FIRST, SECOND, THIRD))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AHandoverHoldsWhereTheConversationStood(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on

    def compacts(self, summary):
        """A compaction to `summary` written as Claude Code writes one; its moment as the
        handover dates it, the home's zone being UTC."""
        at = datetime.now(timezone.utc)
        written = at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        path = conversation(self.home, self.seat)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as kept:
            kept.write(json.dumps({
                "type": "system", "subtype": "compact_boundary", "timestamp": written,
                "content": "Conversation compacted", "level": "info",
                "compactMetadata": {"trigger": "auto", "preTokens": 167000}}) + "\n")
            kept.write(json.dumps({
                "type": "user", "timestamp": written, "isCompactSummary": True,
                "isVisibleInTranscriptOnly": True,
                "message": {"role": "user", "content": summary}}) + "\n")
        return at.strftime("%Y-%m-%d %H:%M")

    def said_on_claude(self, *summaries):
        """Two prompts, a compaction for each of `summaries`, one prompt more, then the move;
        the handover before its owner's part, and each compaction's moment."""
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        hooks.prompt(SECOND, self.seat)
        stamps = [self.compacts(summary) for summary in summaries]
        hooks.prompt(THIRD, self.seat)
        self.moved("Down", "grok", "│ ❯")
        return self.ends_on(FIRST, SECOND, THIRD), stamps

    def test_compacted_it_holds_the_summary_after_the_conversation_and_before_its_owner(self):
        handed, (at,) = self.said_on_claude(SUMMARY)
        self.assertEqual(handed, f"{SAID}## Where it stood when last compacted\n\n"
                                 f"### {at}\n{SUMMARY}\n\n### Said since\n\n**user:** {THIRD}\n\n")

    def test_never_compacted_it_holds_what_it_held(self):
        self.assertEqual(self.said_on_claude(), (SAID, []))

    def test_compacted_twice_it_holds_the_second_summary_alone(self):
        handed, (_, at) = self.said_on_claude(SUMMARY, LATER)
        self.assertEqual(handed, f"{SAID}## Where it stood when last compacted\n\n"
                                 f"### {at}\n{LATER}\n\n### Said since\n\n**user:** {THIRD}\n\n")

    def test_a_last_summary_holding_no_text_hands_on_no_older_one(self):
        self.assertEqual(self.said_on_claude(SUMMARY, "")[0], SAID)

    def test_compacted_with_no_turn_to_read_it_holds_the_summary(self):
        at = self.compacts(SUMMARY)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.handed.read_text(), "## Its conversation on opus\n\n## Where it "
                         f"stood when last compacted\n\n### {at}\n{SUMMARY}\n\n### Said since\n\n")


if __name__ == "__main__":
    unittest.main()
