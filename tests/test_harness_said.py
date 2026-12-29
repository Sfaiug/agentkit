"""Every harness reads a seat's conversation back from its own store as plain turns: what the
user side typed and the model's visible answers, oldest first.  Each fixture is that harness's
own store format with invented content -- a tool call, its result and a thinking block among
the turns -- placed where the harness keeps it under a temporary HOME.  Left, that store is where
a model taking the seat over is told its commands and their output are."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"
sys.path.insert(0, str(REPO))
from agentkit import config, harness, notify
from agentkit.harness import claude

SAID = [{"who": "user", "text": "Rename the acme report to fix-api."},
        {"who": "model", "text": "I'll look at the report first."},
        {"who": "model", "text": "Renamed acme/report.md to acme/fix-api.md."},
        {"who": "user", "text": "Thanks, that is all."},
        {"who": "model", "text": "Done."}]
CWD = "/tmp/acme"
GROK = "6f1d2c3b-4a5e-4f60-8a71-9b8c7d6e5f40"   # the session its updates name


class Said(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-said-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for patcher in (patch.dict(os.environ, {"HOME": tmp.name}),
                        patch.object(config, "HOME", self.home / ".agentkit")):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("XDG_DATA_HOME", "GROK_HOME", "OPENCODE_DB"):
            os.environ.pop(name, None)     # patch.dict puts them back

    def place(self, fixture, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        if fixture.endswith(".sql"):
            with closing(sqlite3.connect(path)) as db:
                db.executescript((FIXTURES / fixture).read_text())
        else:
            shutil.copy(FIXTURES / fixture, path)

    def stores(self):
        token = "0" * 32
        rollout = self.home / ".codex/sessions/2026/10/20/rollout-2026-10-20T10-00-00-thread.jsonl"
        config.STATE.mkdir(parents=True)
        (config.STATE / f"codex-launch-{token}.json").write_text(json.dumps(
            {"launch": token, "event": {"transcript_path": str(rollout)}}))
        return {
            "claude": ("said-claude.jsonl", {"cwd": CWD, "account": "default"}, "c0ffee",
                       claude.transcript_path({"cwd": CWD}, "c0ffee")),
            "codex": ("said-codex.jsonl", {"codex_launch": token}, "thread", rollout),
            "grokbuild": ("said-grokbuild-updates.jsonl", {"cwd": CWD}, GROK,
                          self.home / ".grok/sessions" / quote(CWD, safe="") / GROK
                          / "updates.jsonl"),
            "muse": ("said-muse-session.jsonl", {}, "m1",
                     self.home / ".local/share/muse/sessions/2026/10/20/m1/session.jsonl"),
            "opencode": ("said-opencode.sql", {}, "ses_0fa1c2d3e4ffAcmeFixture01",
                         self.home / ".local/share/opencode/opencode.db"),
            "antigravity": ("said-antigravity.sql", {}, "a1",
                            self.home / ".gemini/antigravity-cli/conversations/a1.db"),
        }

    def test_each_harness_gives_the_turns_and_nothing_else(self):
        stores = self.stores()
        rollout = stores["codex"][-1]
        later = rollout.with_name("rollout-2026-10-20T11-00-00-thread_1.jsonl")
        for name, (fixture, record, conversation, path) in stores.items():
            with self.subTest(name):
                plugin = harness.load(name)
                # Claude Code writes a conversation's transcript at its first word: none yet is []
                self.assertEqual(plugin.said(record, CWD, conversation),
                                 [] if name == "claude" else None, "before its store is")
                self.place(fixture, path)
                self.assertEqual(plugin.said(record, CWD, conversation), SAID)
                if name == "codex":      # it goes on there once the owner edits a message
                    later.write_text(json.dumps({"type": "session_meta",
                                                 "payload": {"id": conversation}}) + "\n")
                plugin.keep({"cwd": CWD}, CWD, conversation)     # a second name, of the same file
                self.assertEqual(
                    plugin.raw(notify.left({"cwd": CWD, **record}, name, conversation)[-1]),
                    {"codex": [str(rollout), str(later)],
                     "opencode": [f"{path} (session {conversation})"]}.get(name, [str(path)]))

    def test_a_damaged_record_is_not_silence(self):
        stores = self.stores()
        for name in ("claude", "codex", "grokbuild", "muse", "opencode"):
            with self.subTest(name):
                fixture, record, conversation, path = stores[name]
                plugin = harness.load(name)
                self.place(fixture, path)
                with harness.strictly():
                    self.assertTrue(plugin.user_messages(record, CWD, conversation))
                if name == "opencode":
                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute("UPDATE session_message SET data = '{' WHERE type = 'user'")
                else:
                    with path.open("a") as out:
                        out.write("{")
                    with harness.strictly():
                        self.assertTrue(plugin.user_messages(record, CWD, conversation))
                    with path.open("a") as out:
                        out.write("\n")
                with harness.strictly(), self.assertRaises(ValueError):
                    plugin.user_messages(record, CWD, conversation)

    def test_a_failed_lookup_is_not_a_missing_transcript(self):
        stores = self.stores()
        for name, folder in (("muse", stores["muse"][-1].parent),
                             ("codex", stores["codex"][-1].parent.with_name("21")),
                             ("grokbuild", self.home / ".grok-second")):
            with self.subTest(name):
                _, record, conversation, _ = stores[name]
                plugin = harness.load(name)
                record["account"] = "second"
                folder.mkdir(parents=True)
                with harness.strictly():
                    self.assertEqual(plugin.user_messages(record, CWD, conversation), [])
                folder.chmod(0)
                try:
                    with harness.strictly(), self.assertRaises(PermissionError):
                        plugin.user_messages(record, CWD, conversation)
                finally:
                    folder.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
