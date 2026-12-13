"""Acme returns to Muse after Claude alone (inherited cases) or after Claude and Grok."""

import json, time, unittest
from urllib.parse import quote

from fixtures.hookdrive import conversation
import test_key_a_reopened_conversation_that_takes_no_first_prompt_is_typed_what_was_said as reopened


class ReopenedMain(reopened.ReopenedConversation):
    fallbacks = reopened.ReopenedConversation.fallbacks | {"grok": "grokbuild"}

    def test_two_fallbacks(self):
        with conversation(self.home, self.seat).open("a") as out:
            out.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Gate seven is open."}]}}) + "\n")
        self.fakes["grokbuild"].answer("interactive", self.seat.pane_command())
        self.tick("claude", "muse")
        record = json.loads(self.session.read_text())
        self.assertEqual(record["orchestrator"], "grok")
        self.seat.show("grok-prompt-pane.txt")
        grok = record["conversation"]
        self.home.write(f".grok/sessions/{quote(record['cwd'], safe='')}/{grok}/updates.jsonl", json.dumps({
            "timestamp": time.time(), "method": "session/update", "params": {"sessionId": grok, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Truck unloaded."}}}
        }) + "\n")
        self.before += reopened.CLAUDE + "**beta-one:** Gate seven is open.\n\n"
        self.assertEqual(self.handed.read_text(), self.before)
        self.tick(spent="grokbuild")
        self.typed_once(reopened.REOPENED_CUT, "grok", "## Its conversation before that on claude\n\n"
                        "**user:** Use gate seven.\n\n**claude:** Gate seven is open.\n\n"
                        "## Its conversation on grok\n\n**grok:** Truck unloaded.\n\n")


if __name__ == "__main__":
    unittest.main()
