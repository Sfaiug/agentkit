"""Codex acknowledges ak's names without following ambiguous titles; fake tmux and HOME."""

import json
import os
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, orch, watch
from agentkit.harness import codex


class CodexTitle(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_SESSION": "",
            "CODEX_HOME": str(self.root / ".codex"),
            "AK_NOTIFY_SINK": str(self.root / "notices")}))
        self.seat = {"name": "lagoon", "path": str(self.root), "created": 100,
                     "attached": True, "exited": False, "legacy": False}
        self.pane = (REPO / "tests/fixtures/codex-title-idle-pane.txt").read_text()
        self.named, self.confirm = [], True
        self.home = self.root / ".codex"
        self.home.mkdir()
        self.index = self.home / "session_index.jsonl"
        self.sid = self.index_fixture()[0]["id"]
        self.transcript = self.home / "sessions/rollout-owned.jsonl"
        self.transcript.parent.mkdir()
        self.transcript.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": self.sid, "cwd": str(self.root)}}) + "\n")
        config.save_session(self.cfg, "lagoon", "astra", ["astra"], {
            "cwd": str(self.root), "session_title": "lagoon"})
        self.bind()
        orch.records()  # the health pass reconciles this receipt before reading titles
        self.title("lagoon")
        self.stack.enter_context(patch.object(orch, "sessions", side_effect=lambda: [self.seat]))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(codex, "_with_main", side_effect=self.server))
        for method in ("poll_worker_token", "seat_account", "stop_nudge", "announce_state"):
            self.stack.enter_context(patch.object(watch, method, return_value=False))

    def bind(self):
        path = codex.prepare(self.seat["name"], self.root, None)
        codex.capture(path, {"session_id": self.sid, "transcript_path": str(self.transcript),
                            "cwd": str(self.root), "hook_event_name": "SessionStart",
                            "source": "startup"})

    def index_fixture(self):
        return [json.loads(line) for line in
                (REPO / "tests/fixtures/codex-title-index.jsonl").read_text().splitlines()]

    def title(self, name, sid=None):
        entry = dict(self.index_fixture()[-1], id=sid or self.sid, thread_name=name)
        with self.index.open("a") as handle:
            handle.write(json.dumps(entry) + "\n")

    def snapshot(self, case, step):
        data = json.loads((REPO / "tests/fixtures/codex-title-prompts.json").read_text())
        snapshot = next(item for item in data[case] if item["step"] == step)
        self.index.write_text("".join(json.dumps(dict(entry, id=self.sid)) + "\n"
                                      for entry in snapshot["index"]))

    def thread_name(self):
        return codex._thread_name(self.record(), self.sid)

    def record(self):
        return config.session_records()[self.seat["name"]]

    def tmux(self, *args, **kwargs):
        if args[0] == "rename-session":
            self.seat = dict(self.seat, name=args[-1])
        self.assertNotEqual(args[0], "send-keys")
        return 0, self.pane if args[0] == "capture-pane" else ""

    def server(self, _name, _thread, _deadline, on_known):
        on_known(client := Mock(), None)
        client.call.assert_called_once_with("thread/name/set", {"threadId": self.sid, "name": self.seat["name"]})
        self.named.append(self.seat["name"])
        if self.confirm:
            self.title(self.seat["name"])

    def tick(self):
        state = watch.load_state()
        watch.health(self.cfg, state, False, lambda _: None)
        watch.save_state(state)

    def test_ak_rename_is_set_once_and_requires_the_stored_name(self):
        self.confirm = False
        orch.rename("lagoon", "quay")
        self.assertEqual(self.named, ["quay"])
        self.assertEqual(self.record()["session_title"], "lagoon")
        self.title("quay")
        self.tick()
        self.tick()
        self.assertEqual(self.named, ["quay"])
        self.assertEqual(self.record()["session_title"], "quay")
        self.assertNotIn("title_sync", self.record())

    def test_new_launch_waits_for_its_receipt_and_sets_the_title(self):
        with patch.object(orch, "start"):
            orch.launch("lagoon", "astra", self.root, ["codex"], None)
        self.tick()
        self.assertEqual(self.named, [])
        self.bind()
        self.index.unlink()
        self.tick()
        self.tick()
        self.assertEqual(self.named, ["lagoon"])
        self.assertEqual(self.record()["session_title"], "lagoon")

    def test_first_prompt_and_generated_names_never_name_the_seat(self):
        for case, step in (("race", "first-prompt"), ("plain", "after-prompt"), ("plain", "owner-rename")):
            for already_named in (False, True):
                with self.subTest(case=case, already_named=already_named):
                    self.snapshot(case, step)
                    config.update_session("lagoon", session_title="lagoon" if already_named else None)
                    before = len(self.named)
                    self.tick()
                    self.assertEqual(self.seat["name"], "lagoon")
                    self.assertEqual(self.thread_name(), "lagoon")
                    for _ in range(5):
                        self.tick()
                    self.assertEqual(self.named[before:], ["lagoon"])
                    self.assertNotIn("title_sync", self.record())

    def test_another_threads_rename_changes_nothing(self):
        self.title("foreign-name", sid="00000000-0000-4000-8000-000000000002")
        self.tick()
        self.assertEqual(self.seat["name"], "lagoon")
        self.assertEqual(self.named, [])

    def test_unverified_thread_cannot_be_named_or_name_the_seat(self):
        for kind in ("missing-receipt", "wrong-thread", "ambiguous", "wrong-transcript"):
            with self.subTest(kind=kind):
                self.bind()
                record = self.record()
                path = codex.path_for(record)
                receipt = codex.read(record)
                if kind == "missing-receipt":
                    path.unlink()
                else:
                    if kind == "wrong-thread":
                        receipt["event"]["session_id"] = "another-thread"
                    elif kind == "ambiguous":
                        receipt["ambiguous"] = True
                    else:
                        receipt["event"]["transcript_path"] = str(self.root / "absent.jsonl")
                    path.write_text(json.dumps(receipt))
                config.update_session("lagoon", session_title=None)
                self.title("foreign-name")
                self.assertFalse(watch.sync_title(self.seat))
                self.assertEqual(self.named, [])
                self.assertEqual(self.seat["name"], "lagoon")

    def test_unreadable_index_does_not_confirm_a_cleared_composer(self):
        self.confirm = False
        self.index.unlink()
        self.index.mkdir()
        orch.rename("lagoon", "quay")
        self.assertEqual(self.named, ["quay"])
        self.assertEqual(self.record()["session_title"], "lagoon")

    def test_partial_and_unrelated_index_entries_are_not_receipts(self):
        self.index.write_text(json.dumps(self.index_fixture()[0]) + "\n[]\ninvalid\n" +
                              json.dumps(self.index_fixture()[1]))
        self.assertEqual(self.thread_name(), "lagoon")
        with self.index.open("a") as handle:
            handle.write("\n")
        self.assertEqual(self.thread_name(), "quay")

    def test_actual_launch_home_wins_over_the_watchers_environment(self):
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "unrelated")}):
            self.assertEqual(self.thread_name(), "lagoon")
        other = self.root / ".codex-second"
        other.mkdir()
        self.index = other / "session_index.jsonl"
        with patch.dict(os.environ, {"CODEX_HOME": str(other)}):
            self.bind()
        config.update_session("lagoon", account="second")
        self.title("quay")
        self.tick()
        self.assertEqual(self.seat["name"], "lagoon")
        self.assertEqual(self.record()["session_title"], "lagoon")
        self.assertEqual(self.named, ["lagoon"])


if __name__ == "__main__":
    unittest.main()
