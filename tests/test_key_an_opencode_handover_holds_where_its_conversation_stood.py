"""A seat moved off an OpenCode model finds, in its handover file, the summary its session's last
completed compaction left, dated when its row was written, and the turns said since, as
test_key_a_grok_build_handover_holds_where_its_conversation_stood.py checks for Grok Build; a
compaction still running or holding no summary hands on none.  Black-box: `AK_BIN`'s popup moves
a seat on its `c` page to Grok, its session as OpenCode 2.4.6 writes one after `/compact`."""

from contextlib import closing
import json, sqlite3, time, unittest

from fixtures.akbin import REAL_TMUX
from test_key_a_handover_holds_where_the_conversation_stood import LATER, SUMMARY
from test_key_an_answered_opencode_turn_unparks_its_login import SCHEMA
import test_key_an_opencode_answer_kept_in_its_parts_table_is_read as kept
from test_key_an_opencode_answer_kept_in_its_parts_table_is_read import FIRST, INLINE, SECOND

AFTER = "Receipts go out after every upload."


def compaction(summary, status="completed"):
    return {"metadata": {"keepID": "msg_0"}, "status": status, "reason": "manual",
            "model": {"providerID": "mimo", "id": "mimo-v2"}, "summary": summary, "cost": 0,
            "tokens": {"input": 0, "output": 0, "reasoning": 0}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnOpencodeHandoverHoldsWhereItsConversationStood(unittest.TestCase):
    Read = kept.AnOpencodeAnswerKeptInItsPartsTableIsRead
    setUp, handed, said = Read.setUp, Read.handed, Read.said

    def moved(self, last, *earlier):
        """A prompt, the compactions `earlier`, its answer, the compaction `last`, then a prompt
        and its answer, each a minute after the one before, then the move; the handover before
        its owner's part, and when `last` was written, as it dates it, the home's zone UTC."""
        path = self.home.path / ".local/share/opencode/opencode.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        start = int(time.time()) - 600
        rows = [("user", {"text": FIRST}), *(("compaction", one) for one in earlier),
                ("assistant", INLINE), ("compaction", last), ("user", {"text": SECOND}),
                ("assistant", AFTER)]
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(f"{SCHEMA}{kept.PARTS};")
            db.execute("INSERT INTO session_v2 VALUES (?, 'prj_acme', NULL, 'acme', '/acme',"
                       " '2.4.6', ?, ?)", (kept.SESSION, start * 1000, start * 1000))
            for seq, (kind, data) in enumerate(rows):
                at = (start + 60 * seq) * 1000
                if kind == "assistant":     # its answer in a row of its own, as 2.4 keeps it
                    db.execute("INSERT INTO session_part VALUES (?, ?, 0, 'text', NULL, ?, ?, ?)",
                               (f"msg_{seq}", kept.SESSION, at, at, json.dumps(kept.text(data))))
                    data = {"content": []}
                db.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (f"msg_{seq}", kept.SESSION, kind, seq, at, at,
                            json.dumps({**data, "time": {"created": at}})))
        return (self.handed(),
                time.strftime("%Y-%m-%d %H:%M", time.gmtime(start + 60 * (2 + len(earlier)))))

    def stood(self, summary, at):
        return (self.said(("user", FIRST), ("mimo", INLINE), ("user", SECOND), ("mimo", AFTER))
                + f"## Where it stood when last compacted\n\n### {at}\n{summary}\n\n"
                f"### Said since\n\n**user:** {SECOND}\n\n**mimo:** {AFTER}\n\n")

    def test_compacted_it_holds_the_summary_and_what_was_said_since(self):
        handed, at = self.moved(compaction(SUMMARY))
        self.assertEqual(handed, self.stood(SUMMARY, at))

    def test_compacted_twice_it_holds_the_later_summary(self):
        handed, at = self.moved(compaction(LATER), compaction(SUMMARY))
        self.assertEqual(handed, self.stood(LATER, at))

    def test_a_compaction_still_running_hands_on_no_summary(self):
        handed, _ = self.moved(compaction(SUMMARY, "running"))
        self.assertEqual(handed, self.said(
            ("user", FIRST), ("mimo", INLINE), ("user", SECOND), ("mimo", AFTER)))

    def test_a_compaction_holding_no_summary_hands_on_none(self):
        handed, _ = self.moved(compaction(""))
        self.assertEqual(handed, self.said(
            ("user", FIRST), ("mimo", INLINE), ("user", SECOND), ("mimo", AFTER)))


if __name__ == "__main__":
    unittest.main()
