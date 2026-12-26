"""A Codex seat can close between reading the owner's words and showing their context."""

import json
import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import config, done_check, hand_in, harness, notify, orch, worker
from agentkit.harness import codex


class CodexOwnerSnapshot(Seats):
    def setUp(self):
        super().setUp()
        store = self.root / "private"
        store.mkdir()
        self.link = self.root / "sessions"
        self.link.symlink_to(store)
        self.rollout = store / "rollout.jsonl"
        cwd = str(self.root)
        launch = "a" * 32
        self.record = config.save_session(self.cfg, SEAT, "astra", ["opus"], {
            "cwd": cwd, "conversation": "thread", "codex_launch": launch,
            "id_source": codex.SOURCE, "transcript": str(self.link / self.rollout.name)})
        codex.path_for(self.record).write_text(json.dumps({"launch": launch, "cwd": cwd}))
        rows = [
            ("session_meta", {"id": "thread", "cwd": cwd}),
            ("event_msg", {"type": "item_completed", "item": {"type": "AgentMessage",
                           "content": [{"type": "Text", "text": "Ship the banner?"}]}}),
            ("event_msg", {"type": "item_completed", "item": {"type": "UserMessage",
                           "content": [{"type": "text", "text": "Yes."}]}}),
            ("response_item", {"type": "function_call", "name": "request_user_input",
                               "call_id": "card", "arguments": json.dumps({"questions": [
                                   {"id": "colour", "question": "Which colour?"}]})}),
            ("response_item", {"type": "function_call_output", "call_id": "card",
                               "output": json.dumps({"answers": {"colour": {"answers": ["Blue"]}}})}),
        ]
        self.rollout.write_text("".join(
            json.dumps({"timestamp": at, "type": kind, "payload": payload}) + "\n"
            for at, (kind, payload) in enumerate(rows)))

    def test_closed_seat_keeps_context(self):
        plugin, *seat = notify.conversation_of(SEAT)
        with harness.strictly():
            messages = plugin.user_messages(*seat)
            self.assertEqual(messages, [{"at": 2, "text": "Yes."}])
            self.link.unlink()
            self.rollout.write_text("")     # even a reader keeping the resolved path would lose it
            self.assertEqual(plugin.said(*seat), [{"who": "model", "text": "Ship the banner?"},
                                                  {"who": "user", "text": "Yes."}])
            self.assertEqual(plugin.user_messages(*seat), messages)
            self.assertEqual([row["answer"] for row in plugin.answers(*seat)], ["Blue"])
            other = self.root / "other.jsonl"
            other.touch()
            self.assertEqual(plugin.said(dict(self.record, transcript=str(other)), *seat[1:]), [])
        self.assertIsNone(plugin.said(*seat))
        with harness.strictly():
            self.assertEqual(plugin.user_messages(*seat), [])

    def test_damaged_rollout_cannot_pass_as_silence(self):
        plugin, *seat = notify.conversation_of(SEAT)
        self.rollout.unlink()
        self.rollout.mkdir()
        with harness.one_read():
            self.assertIsNone(plugin.said(*seat))
            for check_lines in (True, False):
                with (self.subTest(check_lines=check_lines),
                      harness.strictly(check_lines=check_lines),
                      self.assertRaises(IsADirectoryError)):
                    done_check.owner_words(SEAT, [(plugin, *seat)])

    def test_broken_approval_holds_the_plan_and_stops_the_check(self):
        def bad_time(line):
            return json.dumps(dict(json.loads(line), timestamp="2026-13-19T20:00:00Z"))

        header, question, approval, card, pick = self.rollout.read_text().splitlines()
        broken = approval.replace('"text": "Yes."', '"text"; "Yes."')
        plugin, *seat = notify.conversation_of(SEAT)
        for damaged in (broken, bad_time(approval), bad_time(pick)):
            with self.subTest(damaged=damaged):
                self.rollout.write_text("\n".join([header, card, damaged, question, ""]))
                self.assertEqual(notify.owner_messages(SEAT), [])
                self.assertEqual(plugin.answers(*seat), [])
                self.assertIs(done_check.owed(SEAT, ["- [x] Ship the banner"]), True)
                with patch.object(worker, "turn", side_effect=AssertionError):
                    self.assertRegex(done_check.check(SEAT, self.record)[1], r"rollout\.jsonl:3:")

    def test_a_skipped_card_needs_no_timestamp(self):
        header, _, _, card, pick = self.rollout.read_text().splitlines()
        skipped = dict(json.loads(pick), timestamp="2026-13-19T20:00:00Z")
        for words in ([], [" "], ["user_note: "]):
            with self.subTest(words=words), patch.object(worker, "turn", side_effect=AssertionError):
                skipped["payload"]["output"] = json.dumps({"answers": {"colour": {"answers": words}}})
                self.rollout.write_text("\n".join([header, card, json.dumps(skipped), ""]))
                self.assertFalse(done_check.owed(SEAT, ["- [x] Ship the banner"]))
                self.assertEqual(done_check.check(SEAT, self.record)[0], 0)

    def test_bad_path_in_an_earlier_conversation_holds_the_plan(self):
        config.update_session(SEAT, left=[{"harness": "codex", "conversation": "earlier",
                                          "transcript": []}])
        self.assertEqual(notify.owner_messages(SEAT), [{"at": 2, "text": "Yes."}])
        self.assertIs(done_check.owed(SEAT, ["- [x] Ship the banner"]), True)

    def test_handover_keeps_a_card_pick_after_an_unreadable_event(self):
        plugin, *seat = notify.conversation_of(SEAT)
        *before, pick = self.rollout.read_text().splitlines()
        deep = "[" * 10000 + "0" + "]" * 10000
        tool = '{"type":"event_msg","payload":{"type":"tool_result","data":' + deep + '}}'
        self.rollout.write_text("\n".join([*before, tool, pick, ""]))
        with harness.strictly(), self.assertRaises(ValueError):
            plugin.answers(*seat)
        given = orch.handover(SEAT, self.record, "astra", plugin, "thread", plugin.said(*seat), False)
        self.assertIn("The owner answered:\nBlue", "".join(given))

    def test_check_shows_the_exchange_and_card_after_close(self):
        read = notify.owner_messages

        def closing(*args, **kwargs):
            messages = read(*args, **kwargs)
            self.link.unlink()
            return messages

        def check(_cfg, _model, _ask, workspace, out, **_kw):
            self.assertEqual((workspace / "owner/1.md").read_text(), "Yes.")
            self.assertIn("Blue", (workspace / "owner/2.md").read_text())
            self.assertEqual((workspace / "conversation.md").read_text(),
                             "**model:** Ship the banner?\n\n**user:** Yes.\n\n")
            out.mkdir()
            if _ask.startswith("# What did the owner"):
                (workspace / "asks.md").write_text("owner/1.md | Yes. | yes\nowner/2.md | Blue | blue\n")
            else:
                (out / "holds.md").write_text("1 | saw it\n2 | saw it\n")
            hand_in.write(out / hand_in.FILE, [{"kind": "turn", "role": "reviewer-scratch"},
                                               {"kind": "done"}])

        with patch.object(notify, "owner_messages", closing), patch.object(worker, "turn", check), \
                patch.object(done_check.staffing, "collect_usage", return_value={}), \
                patch.object(config, "harness_present", return_value=True):
            _, checker, _ = done_check.gaps(self.cfg, SEAT, self.record)
        self.assertIsNotNone(checker)


if __name__ == "__main__":
    unittest.main()
