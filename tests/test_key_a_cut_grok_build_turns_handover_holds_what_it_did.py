"""A seat on a Grok Build model moved to another harness's model mid-turn finds, in its handover
file, each tool call its `updates.jsonl` dates in the second its owner last wrote or later, oldest
first, the one its cut turn never completed among them.  Black-box: `AK_BIN`'s popup moves a seat
as test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote.py moves one, its
turn begun by Grok Build's UserPromptSubmit hook, its store as Grok Build 1.0.106 writes one."""

import json, time, unittest
from urllib.parse import quote

from fixtures.akbin import REAL_TMUX
from fixtures.hookdrive import Hooks
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, SEAT
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text
from test_key_a_handover_holds_what_a_cut_turn_was_doing import LISTED, RUN

WRITE = {"file_path": "templates/upload.html", "content": "<form><button>Retry</button></form>\n"}


def call(at, ident, name, given, kind="tool_call"):     # (second, update) of a tool call
    return at, {"sessionUpdate": kind, "toolCallId": ident, "title": name,
                "rawInput": given, "_meta": {"x.ai/tool": {"name": name}}}


def update(at, ident, status):      # (second, update) of a line on how that call goes
    return at, {"sessionUpdate": "tool_call_update", "toolCallId": ident, "status": status}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutGrokBuildTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on

    def test_it_holds_each_call_from_the_second_its_owner_last_wrote(self):
        self.moved("Down", "grok", "│ ❯")
        cwd, grok, now = self.record()["cwd"], self.record()["conversation"], int(time.time())
        lines = [call(now - 1, "call-0", "run_terminal_command", LISTED),
                 update(now - 1, "call-0", "completed"),
                 call(now, "call-1", "run_terminal_command", RUN),  # before its word, in its second
                 update(now, "call-1", "completed"),
                 (now, {"sessionUpdate": "user_message_chunk", "_meta": {"promptIndex": 0},
                        "content": {"type": "text", "text": FIRST}}),
                 call(now + 1, "call-2", "write", WRITE),
                 call(now + 1, "call-2", "write", WRITE, "tool_call_update"),   # it, repeated whole
                 update(now + 1, "call-2", "completed"),
                 call(now + 2, "call-3", "run_terminal_command", LISTED),
                 update(now + 2, "call-3", "in_progress")]      # cut before it completed
        self.home.write(f".grok/sessions/{quote(cwd, safe='')}/{grok}/updates.jsonl", "".join(
            json.dumps({"timestamp": at, "method": "session/update",
                        "params": {"sessionId": grok, "update": one}}) + "\n" for at, one in lines))
        fired = Hooks(self.home, "grokbuild").fire("UserPromptSubmit", {"prompt": FIRST},
                                                   seat=SEAT, pane=self.seat)
        self.assertEqual(fired.code, 0, fired.out + fired.err)
        self.moved("Up", "opus")
        self.assertEqual(self.ends_on(FIRST), f"## Its conversation on grok\n\n**user:** {FIRST}\n\n"
                         + calls_text(("run_terminal_command", RUN), ("write", WRITE),
                                      ("run_terminal_command", LISTED)))


if __name__ == "__main__":
    unittest.main()
