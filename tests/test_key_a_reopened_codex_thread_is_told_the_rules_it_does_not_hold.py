"""A resumed Codex thread's first prompt names a file holding its whole rulebook, longer than
Codex hands its model from a hook; once the thread has read it, prompts carry nothing."""

import json
import unittest

from fixtures.akseat import Seat
from fixtures.hookdrive import Hooks, conversation, read_rules
from test_key_a_seat_moved_back_onto_codex_resumes_its_conversation import MovedBackOntoCodex
from test_key_codex_settings_followed import CodexSeat, THREAD, until


class CodexResume(CodexSeat):
    def test_fresh_resumed_and_new_threads(self):
        self.open()
        tui, = self.home.path.rglob("fake-tui.json")
        read = lambda: json.loads(tui.with_name("fake-prompt.json").read_text())
        self.assertEqual((read()["session_id"], read()["output"]), (THREAD, ""))

        self.assertEqual(self.home.tmux("kill-session", "-t", "=acme").code, 0)
        tui.unlink()
        done = self.home.ak("orch", "acme")
        self.assertEqual(done.code, 0, done.err)
        until(tui.exists, "the Codex thread reopened")
        rules = (self.home.path / ".agentkit/state/rulebook-acme.md").read_text()
        change = self.home.path / ".agentkit/state/change-acme.md"
        self.assertIn(str(change), json.loads(read()["output"])["hookSpecificOutput"]["additionalContext"])
        self.assertIn(rules, change.read_text())
        read_rules(self.home, "acme")

        for line in ("Continue.", "/new", "Start here."):
            self.assertEqual(self.home.tmux("send-keys", "-t", "=acme:", line, "Enter").code, 0)
            if line != "/new":
                until(lambda: read()["prompt"] == line, line)
                self.assertEqual(read()["output"], "")
                self.assertEqual(read()["session_id"] == THREAD, line == "Continue.")
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual(record["conversation"], read()["session_id"])


class ReturnedSeat(MovedBackOntoCodex):
    cases = ("resumes",)

    def prompt(self, seat, harness, thread):
        fired = Hooks(self.home, harness).fire("UserPromptSubmit", {"prompt": "Go.", "session_id": thread},
                                               seat=seat)
        self.assertEqual(fired.code, 0, fired.err)
        return [reply["hookSpecificOutput"]["additionalContext"] for reply in fired.said]

    def test_launch_resuming_a_thread_left_by_the_seat(self):
        thread = self.left["resumes"]
        rules = (self.home.path / ".agentkit/state/rulebook-resumes.md").read_text()
        news, = self.prompt("resumes", "codex", thread)
        change = self.home.path / ".agentkit/state/change-resumes.md"
        self.assertIn(str(change), news)
        self.assertIn(rules, change.read_text())
        read_rules(self.home, "resumes")
        self.assertEqual(self.prompt("resumes", "codex", thread), [])

    def test_claude_resume_holds_the_changed_rules(self):
        seat = Seat(self.home, "claude-seat", model="acme-one", alive=False)
        self.home.write(conversation(self.home, seat), '{"type":"user","message":{"content":"Go."}}\n')
        self.addCleanup((self.home.path / ".agentkit/rules.md").unlink, missing_ok=True)
        for rule in ("First rule.", "Updated rule."):
            self.home.write(".agentkit/rules.md", rule)
            done = self.home.ak("orch", seat.name)
            self.assertEqual(done.code, 0, done.err)
            self.assertEqual(self.prompt(seat.name, "claude", seat.record["conversation"]), [])
            self.assertEqual(self.home.tmux("kill-session", "-t", f"={seat.name}").code, 0)


if __name__ == "__main__":
    unittest.main()
