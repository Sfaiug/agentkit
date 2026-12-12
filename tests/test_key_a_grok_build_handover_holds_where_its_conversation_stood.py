"""A seat on a Grok Build model moved to another harness's model finds, in its handover file, the
summary its conversation's last compaction left, dated, and the turns said since, as
test_key_a_handover_holds_where_the_conversation_stood.py checks for Claude; a checkpoint whose
file is missing, unreadable, outside its session's folder or without a summary hands on none, nor
an older one.  Black-box: `AK_BIN`'s popup moves a seat, its store as Grok Build 1.0.106 writes
one."""

import json, os, time, unittest
from urllib.parse import quote

from fixtures.akbin import REAL_TMUX
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, SECOND, THIRD
from test_key_a_handover_holds_where_the_conversation_stood import LATER, SUMMARY

DONE = "Both are live."
SAID = "## Its conversation on grok\n\n" + "".join(
    f"**{who}:** {text}\n\n" for who, text in (("user", FIRST), ("user", SECOND),
                                               ("user", THIRD), ("grok", DONE)))


def chunk(who, text, index):
    return "session/update", {"sessionUpdate": f"{who}_message_chunk", "_meta": {
        "promptIndex": index}, "content": {"type": "text", "text": text}}


def checkpoint(ident, file=None):
    return "_x.ai/session/update", {
        "sessionUpdate": "compaction_checkpoint", "checkpoint_id": ident, "schema_version": 1,
        "prompt_index_at_compaction": 1,
        "checkpoint_file": file or f"compaction_checkpoints/{ident}.json"}


def message(text, **more):
    return {"type": "user", "content": [{"type": "text", "text": text}], **more}


def history(*summary):      # the file a checkpoint names
    return json.dumps({"schema_version": 1, "compacted_history": [
        {"type": "system", "content": "You are Grok."},
        message("<user_info>\nShell: /bin/bash\n</user_info>", synthetic_reason="compaction_meta"),
        message(f"<user_query>\n{FIRST}\n</user_query>"),
        *(message(text, synthetic_reason="compaction_meta") for text in summary),
        message("<system-reminder>", synthetic_reason="system_reminder")]}, indent=2)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AGrokBuildHandoverHoldsWhereItsConversationStood(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on

    def said_on_grok(self, last):
        """A prompt, a compaction to SUMMARY, a prompt, the compaction `last`, then a prompt and
        its answer, a minute apart, then the move; the handover before its owner's part, and
        when `last` was, as the handover dates it, the home's zone being UTC."""
        self.moved("Down", "grok", "│ ❯")
        cwd, grok = self.record()["cwd"], self.record()["conversation"]
        sessions, start = f".grok/sessions/{quote(cwd, safe='')}", int(time.time()) - 360
        for where, summary in ((f"{grok}/compaction_checkpoints/one", SUMMARY),
                               (f"{grok}/compaction_checkpoints/two", LATER), ("other", LATER)):
            self.home.write(f"{sessions}/{where}.json", history(summary))
        kept = self.home.path / sessions / grok / "compaction_checkpoints"
        (kept / "bare.json").write_text(history())
        (kept / "padded.json").write_text(history("\n<user_info>\nShell: /bin/bash\n</user_info>"))
        os.mkfifo(kept / "pipe.json")
        self.home.write(f"{sessions}/{grok}/updates.jsonl", "".join(
            json.dumps({"timestamp": start + 60 * at, "method": method,
                        "params": {"sessionId": grok, "update": update}}) + "\n"
            for at, (method, update) in enumerate((
                chunk("user", FIRST, 0), checkpoint("one"), chunk("user", SECOND, 1), last,
                chunk("user", THIRD, 2), chunk("agent", DONE, 2)))))
        self.moved("Up", "opus")
        return (self.ends_on(FIRST, SECOND, THIRD),
                time.strftime("%Y-%m-%d %H:%M", time.gmtime(start + 180)))

    def test_compacted_twice_it_holds_the_second_summary_and_what_was_said_since(self):
        handed, at = self.said_on_grok(checkpoint("two"))
        self.assertEqual(handed, f"{SAID}## Where it stood when last compacted\n\n### {at}\n{LATER}"
                         f"\n\n### Said since\n\n**user:** {THIRD}\n\n**grok:** {DONE}\n\n")

    def test_a_last_checkpoint_whose_file_is_missing_hands_on_no_summary(self):
        self.assertEqual(self.said_on_grok(checkpoint("gone"))[0], SAID)

    def test_a_last_checkpoint_whose_file_is_a_pipe_hands_on_no_summary(self):
        self.assertEqual(self.said_on_grok(checkpoint("pipe"))[0], SAID)

    def test_a_last_checkpoint_holding_its_user_info_alone_hands_on_no_summary(self):
        self.assertEqual(self.said_on_grok(checkpoint("bare"))[0], SAID)

    def test_a_last_checkpoint_holding_its_user_info_behind_blank_text_hands_on_no_summary(self):
        self.assertEqual(self.said_on_grok(checkpoint("padded"))[0], SAID)

    def test_a_last_checkpoint_outside_its_sessions_folder_hands_on_no_summary(self):
        self.assertEqual(self.said_on_grok(checkpoint("two", "../other.json"))[0], SAID)


if __name__ == "__main__":
    unittest.main()
