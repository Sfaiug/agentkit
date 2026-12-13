"""The lines typed to acme's reopened Muse cover every fallback since it left Muse."""

import json, time, unittest
from urllib.parse import quote

from fixtures.hookdrive import conversation
from test_key_a_reopened_conversation_that_takes_no_first_prompt_is_typed_what_was_said import (
    OnClaude, REOPENED_CUT)

CLAUDE = "## Its conversation on beta-one\n\n**user:** Use gate seven.\n\n**beta-one:** Gate seven is open.\n\n"


class ReopenedMain(OnClaude):
    fallbacks = OnClaude.fallbacks | {"grok": "grokbuild"}

    def setUp(self):
        super().setUp()
        with conversation(self.home, self.seat).open("a") as out:
            out.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Gate seven is open."}]}}) + "\n")

    def test_one_fallback(self):
        self.tick(spent="claude")
        self.assertEqual(self.reopened("beta-one", REOPENED_CUT), CLAUDE)

    def test_two_fallbacks(self):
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
        self.before += CLAUDE
        self.assertEqual(self.handed.read_text(), self.before)
        self.tick(spent="grokbuild")
        self.assertEqual(self.reopened("grok", REOPENED_CUT), "## Its conversation before that on claude\n\n"
                         "**user:** Use gate seven.\n\n**claude:** Gate seven is open.\n\n"
                         "## Its conversation on grok\n\n**grok:** Truck unloaded.\n\n")


if __name__ == "__main__":
    unittest.main()
