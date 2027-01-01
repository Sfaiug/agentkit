"""Grok Build conversation readers follow the seat's named account without GROK_HOME.

A named account may hold its own private sessions/ under ~/.grok-<name>, a symlink to the
usual login's sessions/ (`share`), or no sessions/ yet.  From a process with no GROK_HOME,
an inherited another account's GROK_HOME, or a custom GROK_HOME, every reader finds the
seat's own store; a usual-login seat keeps whatever GROK_HOME its process runs with, or
~/.grok when unset.
"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote

from fixtures.sandbox import Sandbox
from agentkit import config, orch
from agentkit.harness import LAUNCHER, grokbuild

SID = "f67d61d3-affc-4243-a47e-57177b2d8d85"
NEXT = "11111111-2222-4333-8444-555555555555"


def stage_session(root, cwd, sid, *, text="Please keep this instruction.",
                  model="beta-one", title="atoll", err="Quota reached"):
    """Write every file Grok Build's conversation readers consume under `root/sessions`."""
    session = root / "sessions" / quote(str(cwd), safe="") / sid
    session.mkdir(parents=True, exist_ok=True)
    (session / "chat_history.jsonl").write_text("")
    answer = (f'{grokbuild.ANSWERED[0]}"Pick?"="Yes"{grokbuild.ANSWERED[1]}')
    (session / "updates.jsonl").write_text("".join(json.dumps(line) + "\n" for line in (
        {"method": "session/update", "timestamp": "2026-12-01T10:00:00Z",
         "params": {"sessionId": sid, "update": {
             "sessionUpdate": "user_message_chunk",
             "content": {"type": "text", "text": text}}}},
        {"method": "session/update", "timestamp": "2026-12-01T10:00:01Z",
         "params": {"sessionId": sid, "update": {
             "sessionUpdate": "tool_call", "toolCallId": "call-1",
             "_meta": {"x.ai/tool": {"name": "ask_user_question"}},
             "rawInput": {"questions": [{"question": "Pick?",
                                         "options": [{"label": "Yes"}]}]}}}},
        {"method": "session/update", "timestamp": "2026-12-01T10:00:02Z",
         "params": {"sessionId": sid, "update": {
             "sessionUpdate": "tool_call_update", "toolCallId": "call-1",
             "status": "completed",
             "rawOutput": {"UserAnswered": {"message": answer}}}}},
        {"method": "_x.ai/session/update", "timestamp": "2026-12-01T10:00:03Z",
         "params": {"sessionId": sid, "update": {
             "sessionUpdate": "turn_completed", "stop_reason": "error",
             "agent_result": err}}},
    )))
    (session / "events.jsonl").write_text(json.dumps({
        "ts": "2026-12-01T10:00:04Z", "type": "phase_changed",
        "phase": "waiting_for_model"}) + "\n")
    (session / "summary.json").write_text(json.dumps({
        "info": {"id": sid, "cwd": str(cwd)}, "current_model_id": model,
        "title_is_manual": True, "generated_title": title}))
    return session


def read_all(record, cwd, sid):
    return {
        "said": grokbuild.said(record, cwd, sid),
        "transcript": grokbuild.transcript(record, cwd, sid),
        "read_by": grokbuild.read_by(record, cwd, sid),
        "user_messages": list(grokbuild.user_messages(record, cwd, sid)),
        "answers": list(grokbuild.answers(record, cwd, sid)),
        "error": grokbuild.error(record, cwd, sid),
        "error_words": grokbuild.error_words(record, cwd, sid),
        "running": grokbuild.running(record, cwd, sid),
        "last_request": grokbuild.last_request(record, cwd, sid),
        "turn_at": grokbuild.turn_at(record, cwd, sid),
        "session_title": grokbuild.session_title(record),
        "opened": grokbuild.opened(cwd, sid, record.get("account")),
    }


class GrokAccountReaders(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="grok-account-readers-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cwd = str(self.home / "workspace")
        patcher = patch.dict(os.environ, {"HOME": str(self.home)}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("GROK_HOME", None)

    def test_private_named_account_sessions_read_without_grok_home(self):
        account_home = self.home / ".grok-second"
        stage_session(account_home, self.cwd, SID)
        record = {"cwd": self.cwd, "conversation": SID, "account": "second", "id_source": LAUNCHER}

        os.environ["GROK_HOME"] = str(account_home)
        expected = read_all(record, self.cwd, SID)
        for name, value in expected.items():
            self.assertTrue(value, name)

        for label, grok_home in (
            ("unset", None),
            ("other account", str(self.home / ".grok-third")),
            ("custom home", str(self.home / "custom-grok")),
        ):
            with self.subTest(label=label):
                if grok_home is None:
                    os.environ.pop("GROK_HOME", None)
                else:
                    os.environ["GROK_HOME"] = grok_home
                self.assertEqual(read_all(record, self.cwd, SID), expected)

    def test_named_account_symlink_and_unlinked_fallback_match_share(self):
        usual = self.home / ".grok"
        custom = self.home / "custom-grok"
        stage_session(usual, self.cwd, SID, title="lagoon")
        stage_session(custom, self.cwd, SID, title="quay")
        record = {"cwd": self.cwd, "conversation": SID, "account": "second", "id_source": LAUNCHER}

        # Before share creates ~/.grok-second/sessions: falls back to the usual store
        os.environ.pop("GROK_HOME", None)
        self.assertEqual(grokbuild.session_title(record), "lagoon")
        os.environ["GROK_HOME"] = str(self.home / ".grok-third")
        self.assertEqual(grokbuild.session_title(record), "lagoon")
        os.environ["GROK_HOME"] = str(custom)
        self.assertEqual(grokbuild.session_title(record), "quay")

        # Once share links ~/.grok-second/sessions -> ~/.grok/sessions: reads through the link
        (self.home / ".grok-second").mkdir()
        (self.home / ".grok-second/sessions").symlink_to(usual / "sessions")
        os.environ.pop("GROK_HOME", None)
        self.assertEqual(grokbuild.session_title(record), "lagoon")
        self.assertTrue(grokbuild.transcript(record, self.cwd, SID))

    def test_usual_login_keeps_grok_home_and_defaults_to_dot_grok(self):
        usual = self.home / ".grok"
        inherited = self.home / ".grok-second"
        custom = self.home / "custom-grok"
        stage_session(usual, self.cwd, SID, title="lagoon")
        stage_session(inherited, self.cwd, SID, title="atoll")
        stage_session(custom, self.cwd, SID, title="quay")

        for account in (None, config.DEFAULT_ACCOUNT):
            record = {"cwd": self.cwd, "conversation": SID, "account": account,
                      "id_source": LAUNCHER}
            with self.subTest(account=account):
                os.environ.pop("GROK_HOME", None)
                self.assertEqual(grokbuild.session_title(record), "lagoon")
                os.environ["GROK_HOME"] = str(inherited)
                self.assertEqual(grokbuild.session_title(record), "atoll")
                os.environ["GROK_HOME"] = str(custom)
                self.assertEqual(grokbuild.session_title(record), "quay")


class GrokAccountFollow(Sandbox):
    def setUp(self):
        super().setUp()
        self.cwd = str(self.root / "workspace")
        self.account_home = self.root / ".grok-second"
        (self.account_home / "sessions").mkdir(parents=True)
        self.stack.enter_context(patch.dict(os.environ, {"AK_RUN_ROLE": ""}, clear=False))
        os.environ.pop("GROK_HOME", None)
        self.stack.enter_context(patch.object(orch, "find", return_value={"name": "atoll"}))
        self.stack.enter_context(patch.object(orch, "owns_hook", return_value=True))

    def stage_seat(self):
        config.save_session(self.cfg, "atoll", "grok", ["grok"], {
            "cwd": self.cwd, "conversation": SID, "account": "second", "id_source": LAUNCHER})

    def test_follow_claims_private_account_session_with_and_without_transcript_path(self):
        self.stage_seat()
        # With transcript_path from a process without GROK_HOME
        updates = self.account_home / "sessions" / quote(self.cwd, safe="") / NEXT / "updates.jsonl"
        grokbuild.follow("atoll", {
            "hook_event_name": "UserPromptSubmit", "session_id": NEXT,
            "cwd": self.cwd, "transcript_path": str(updates),
        }, os.getpid())
        self.assertEqual(config.session_records()["atoll"]["conversation"], NEXT)

        # First prompt with transcript_path=None from the account's own Grok process
        third = "22222222-3333-4444-8555-666666666666"
        with patch.dict(os.environ, {"GROK_HOME": str(self.account_home)}):
            grokbuild.follow("atoll", {
                "hook_event_name": "UserPromptSubmit", "session_id": third, "cwd": self.cwd,
            }, os.getpid())
        self.assertEqual(config.session_records()["atoll"]["conversation"], third)


if __name__ == "__main__":
    unittest.main()
