"""A Codex resume owes its thread the whole rulebook on its next prompt."""

import json
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch
from agentkit.harness import codex

SEAT = "acme-fix"


class ReopenedRulebook(Sandbox):
    def launch(self, model, conversation):
        orch.write_rulebook(SEAT)
        with patch.object(orch, "start"):
            orch.launch(SEAT, model, self.root, ["true"], conversation)

    def start_thread(self, thread):
        record = config.session_records()[SEAT]
        sessions = codex.seat_conversations(codex.read(record)["remote"]) / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        path = sessions / f"rollout-{thread}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": thread, "cwd": str(self.root), "thread_source": "user"}}) + "\n")
        event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread,
                 "transcript_path": str(path), "cwd": str(self.root)}
        codex.capture(codex.path_for(record), event)
        with patch.dict(os.environ, {"AK_RUN_ROLE": "orchestrator"}), \
                patch.object(orch, "find", return_value={"name": SEAT}), \
                patch.object(orch, "owns_hook", return_value=True):
            codex.follow(SEAT, event, 1)
        self.assertEqual(orch.seat_conversation(config.session_records()[SEAT]), thread)

    def assert_told_on_resume(self, thread):
        self.launch("astra", thread)
        rules = config.seat_rulebook(SEAT)
        due = orch.rulebook_due(SEAT)
        self.assertIsNotNone(due)
        self.assertEqual(due[1:], (thread, rules))
        self.assertIn(rules, orch.rulebook_news(SEAT, thread))
        self.assertIsNone(orch.rulebook_due(SEAT))

    def test_codex_resume_and_new(self):
        config.save_session(self.cfg, SEAT, "astra", ["opus"], {"cwd": str(self.root)})
        self.launch("astra", None)
        self.start_thread("first")
        self.assertIsNone(orch.rulebook_due(SEAT))
        self.assert_told_on_resume("first")
        (config.HOME / "rules.md").write_text("Use the new rule.\n")
        self.assert_told_on_resume("first")
        self.start_thread("second")  # /new inside that launch
        self.assertIsNone(orch.rulebook_due(SEAT))
        self.assert_told_on_resume("first")  # the seat's record names the second thread

    def test_claude_resume_holds_the_changed_rules(self):
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.launch("opus", "first")
        (config.HOME / "rules.md").write_text("Use the new rule.\n")
        self.assertIsNotNone(orch.rulebook_due(SEAT))
        self.launch("opus", "first")
        self.assertIsNone(orch.rulebook_due(SEAT))


if __name__ == "__main__":
    unittest.main()
