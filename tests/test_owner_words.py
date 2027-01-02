"""Each harness reads the owner's own prompts from a seat's record, which the scoreboard and the
done notice time from; every transcript and seat here lives in a temporary HOME."""

from contextlib import ExitStack, closing, contextmanager, nullcontext, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, done_check, harness, notify, orch, versions, watch
from agentkit.harness import claude, codex, grokbuild, opencode


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def prompt(at, text, **fields):
    return {"type": "user", "timestamp": stamp(at),
            "message": {"role": "user", "content": text}, **fields}


def queued_prompt(at, text, *, origin="human", mode="prompt"):
    return {"type": "attachment", "timestamp": stamp(at), "attachment": {
        "type": "queued_command", "prompt": text, "commandMode": mode,
        "origin": {"kind": origin}, "humanTurn": origin == "human"}}


def codex_prompt(at, text, *, thread="thread", **item):
    return {"timestamp": stamp(at), "type": "event_msg", "payload": {
        "type": "item_completed", "thread_id": thread, "turn_id": f"turn-{at}",
        "started_at_ms": at * 1000, "completed_at_ms": at * 1000,
        "item": {"type": "UserMessage", "id": f"user-{at}", "content": [
            {"type": "text", "text": text, "text_elements": []}], **item}}}


def update(at, text, *, sid="thread", kind="user_message_chunk", index=0, **meta):
    return {"timestamp": at, "method": "session/update", "params": {
        "sessionId": sid, "update": {"sessionUpdate": kind,
            "content": {"type": "text", "text": text}, "_meta": {"promptIndex": index, **meta}}}}


class OwnerWords(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-owner-words-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GROK_HOME": str(self.root / ".grok"),
            "AGENTKIT_SESSION": "lagoon", "AGENTKIT_RUN": "", "AK_PARENT_RUN": "",
            "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for name in ("HOME", "STATE", "RUNS", "WT", "WORK", "TMP", "SECRETS", "ENV", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / ".agentkit" / name.lower()))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=AssertionError("real tmux")))
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[]))
        self.stack.enter_context(patch.object(watch.time, "time", return_value=100))
        self.stack.enter_context(patch.object(watch.time, "sleep"))
        self.stack.enter_context(patch.object(watch, "KEY_GAP", 0))
        # an empty composer, the one screen ak types a new line into
        self.stack.enter_context(patch.object(watch, "pane_text", return_value="❯"))
        self.cfg = config.load()
        config.ensure_dirs()
        self.seat = {"name": "lagoon", "created": 10, "legacy": False}
        config.save_session(self.cfg, "lagoon", "opus", ["astra"], {
            "cwd": str(self.root / "acme"), "conversation": "thread", "id_source": harness.LAUNCHER})
        self.path = claude.transcript_path(self.record(), "thread")
        self.path.parent.mkdir(parents=True)
        self.path.touch()

    def record(self):
        return config.session_records()[config.current_session()]

    def append(self, *items, path=None):
        with (path or self.path).open("a", encoding="utf-8") as fh:
            for item in items:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")

    def codex_seat(self):
        """The seat on Codex's thread, its launch receipt naming the rollout, which is returned."""
        path = self.root / ".codex" / "rollout.jsonl"
        path.parent.mkdir()
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "thread", "cwd": str(self.root / "acme"),
            "cli_version": "0.153.4", "originator": "codex-tui"}}) + "\n")
        token = "a" * 32
        config.update_session("lagoon", orchestrator="astra", codex_launch=token,
                              id_source=codex.SOURCE)
        codex.path_for(self.record()).write_text(json.dumps({"launch": token,
            "cwd": str(self.root / "acme"), "expected": "thread", "event": {
                "hook_event_name": "SessionStart", "source": "startup", "session_id": "thread",
                "cwd": str(self.root / "acme"), "transcript_path": str(path)}}))
        return path

    @contextmanager
    def opening(self, path, refuse=False):
        """Each open of `path` meanwhile, by a reader's `open` or a Path's, listed; refused where
        `refuse`."""
        opened = []

        def watching(real):
            def opener(name, *args, **kwargs):
                if Path(name) == path:
                    opened.append(name)
                    if refuse:
                        raise PermissionError(name)
                return real(name, *args, **kwargs)
            return opener
        with patch.object(harness, "open", watching(getattr(harness, "open", open)), create=True), \
                patch.object(Path, "open", watching(Path.open)):
            yield opened

    def messages(self):
        record = self.record()
        plugin = orch.seat_plugin(record)
        return plugin.user_messages(record, record["cwd"], plugin.conversation(record),
                                    seat=config.current_session())

    def type(self, text, **kwargs):
        """`text` typed into the seat, whose composer shows it -- from the start, `pending` --
        until its Enter takes it."""
        composer = [text if kwargs.get("pending") else ""]

        def keys(*args, **_kw):
            if args[0] == "send-keys":
                composer[0] = args[-1] if "-l" in args else ""
            return 0, ""
        prompt = (REPO / "tests/fixtures/claude-prompt-pane.txt").read_text(encoding="utf-8")
        with patch.object(orch, "tmux_out", side_effect=keys), \
                patch.object(watch, "pane_text", side_effect=lambda *_a, **_kw:
                             prompt.replace("❯\xa0\n", f"❯\xa0{composer[0]}\n")):
            return watch.type_checked(self.seat, text, lambda _: None, "claude", **kwargs)

    def launch(self, model, line=None, conversation=None):
        """The seat relaunched on `model`, opening on `line`: on that conversation, else on one
        its harness names only once it has opened it, as Codex and OpenCode do."""
        cwd = self.root / "acme"
        cwd.mkdir(exist_ok=True)
        config.update_session("lagoon", orchestrator=model)
        with patch.object(orch, "start"):
            orch.launch("lagoon", model, cwd, ["fake-tui"], conversation, line=line)
        return cwd

    def test_a_fresh_codex_launch_s_typed_line_stays_ak_s_once_codex_names_its_thread(self):
        cwd = self.launch("astra")
        config.seat_file("input", "lagoon").write_text(
            json.dumps(harness.load("codex").receipt(self.record(), None, watch.MOVED_LINE)) + "\n")
        rollout = self.root / ".codex" / "rollout.jsonl"
        rollout.parent.mkdir()
        rollout.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "codex-thread", "cwd": str(cwd)}}) + "\n")
        self.append(codex_prompt(101, watch.MOVED_LINE), codex_prompt(102, "Keep the routes."),
                    path=rollout)
        started = {"hook_event_name": "SessionStart", "source": "startup",
                   "session_id": "codex-thread", "cwd": str(cwd), "transcript_path": str(rollout)}
        codex.capture(codex.path_for(self.record()), started)
        self.assertEqual(self.messages(), [{"at": 102, "text": "Keep the routes."}])
        # reopened on that thread: the launch receipt Codex named it in goes with the launch
        self.launch("astra", conversation="codex-thread")
        codex.capture(codex.path_for(self.record()), {**started, "source": "resume"})
        self.assertEqual(self.messages(), [{"at": 102, "text": "Keep the routes."}])

    def test_a_fresh_opencode_launch_s_typed_line_is_ak_s_in_that_session_alone(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "data")}):
            self.launch("mimo")
            config.seat_file("input", "lagoon").write_text(
                json.dumps(harness.load("opencode").receipt(self.record(), None, watch.MOVED_LINE)) + "\n")
            (opencode.path_for(self.record()) / "session").write_text("ses_first")
            opencode.database().parent.mkdir(parents=True)

            def said(session, *rows):
                with closing(sqlite3.connect(opencode.database())) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS session_message (session_id TEXT, "
                               "type TEXT, time_created INTEGER, data TEXT, seq INTEGER)")
                    db.executemany("INSERT INTO session_message VALUES (?, 'user', ?, ?, ?)",
                                   [(session, at * 1000, json.dumps({"text": text}), seq)
                                    for seq, (at, text) in enumerate(rows, 1)])
            said("ses_first", (101, watch.MOVED_LINE), (102, "Keep the routes."))
            self.assertEqual(self.messages(), [{"at": 102, "text": "Keep the routes."}])
            # opened again on a session of its own, where the owner says those words first
            self.launch("mimo")
            (opencode.path_for(self.record()) / "session").write_text("ses_second")
            said("ses_second", (103, watch.MOVED_LINE))
            self.assertEqual(self.messages(), [{"at": 103, "text": watch.MOVED_LINE}])

    def test_a_dry_run_writes_no_receipt_for_the_line_it_would_open_on(self):
        self.append(prompt(20, "Add a retry button."))
        adapter = self.root / "adapters" / "claude.sh"
        adapter.parent.mkdir()
        adapter.write_text("#!/bin/sh\nprintf 'fake-tui\\n'\n")
        adapter.chmod(0o755)
        with patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapter.parent)}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(orch.resume(self.cfg, "lagoon", dry_run=True, hand_over=False,
                                         line=watch.MIDTURN_LINE), 0)
        self.assertFalse(config.seat_file("input", "lagoon").exists())

    def test_claude_keeps_original_words_and_times_in_order(self):
        text = "  Keep this exact: 雪\nsecond line  "
        self.append(prompt(30, text), prompt(20, [
            {"type": "text", "text": "Earlier"}, {"type": "image", "source": {}},
            {"type": "text", "text": "words"}]),
            {"type": "system", "timestamp": stamp(21), "message": {"content": "notice"}},
            {"type": "assistant", "timestamp": stamp(22), "message": {"content": "answer"}},
            prompt(23, [{"type": "tool_result", "content": "tool output"}]),
            prompt(24, "rules", isMeta=True), prompt(25, "summary", isCompactSummary=True),
            prompt(26, "agent", isSidechain=True), prompt(27, "notice", isVisibleInTranscriptOnly=True),
            prompt(28, 42), {"type": "user", "message": {"role": "user", "content": "no time"}})
        with self.path.open("ab") as fh:
            fh.write(b'not json\n[]\n\xff\n{"type":"user"')
        self.assertEqual(self.messages(), [{"at": 20, "text": "Earlier\nwords"},
                                          {"at": 30, "text": text}])

    def test_a_claude_card_needs_only_its_own_result_time(self):
        def result(at, call):
            return prompt(at, [{"type": "tool_result", "tool_use_id": call}],
                          toolUseResult={"questions": [{"question": "Which layout?"}],
                                         "answers": {"Which layout?": "Tabbed"}})

        self.append(result(10, "card"),
                    {"type": "assistant", "timestamp": stamp(20), "message": {"content": [
                        {"type": "tool_use", "id": "card", "name": "AskUserQuestion"}]}},
                    result(30, "other"), result(40, "card"))
        record = self.record()
        with patch.object(harness, "moment", wraps=harness.moment) as read:
            answers = claude.answers(record, record["cwd"], "thread")
        self.assertEqual(answers, [{"at": 40, "question": "Which layout?", "answer": "Tabbed",
                                    "choices": []}])
        read.assert_called_once_with(stamp(40))

    def test_claude_s_transcript_is_read_for_them_past_what_tools_returned(self):
        returned = json.dumps({"type": "tool_result", "content": "ok"}, separators=(",", ":"))
        self.append(prompt(20, "Add a retry button."), prompt(30, f"What does {returned} mean?"),
                    queued_prompt(40, "And a receipt email."))
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(prompt(35, [json.loads(returned)]), separators=(",", ":")) + "\n")
        with patch.object(harness.json, "loads", wraps=json.loads) as line:
            alone = self.messages()
        self.assertEqual([m["at"] for m in alone], [20, 30, 40])
        self.assertNotIn(stamp(35), str(line.call_args_list), "a tool's result was parsed")
        with harness.one_read():
            self.assertEqual(self.messages(), alone)

    def test_claude_s_transcript_is_read_by_ak_s_name_once_claude_deletes_its_own(self):
        record, real = self.record(), open
        self.append(prompt(20, "Add a retry button."))
        claude.keep(record, record["cwd"], "thread")
        self.append({"type": "assistant", "timestamp": stamp(21), "message": {
            "content": [{"type": "text", "text": "Done."}]}}, prompt(30, "And a receipt email."))
        both = [{"at": 20, "text": "Add a retry button."}, {"at": 30, "text": "And a receipt email."}]

        def deleting(name, *args, **kwargs):
            # Claude deletes its own between a reader finding it and opening it
            if Path(name) == self.path:
                self.path.unlink(missing_ok=True)
            return real(name, *args, **kwargs)

        with patch.object(harness, "open", deleting, create=True):
            self.assertEqual(self.messages(), both)
        self.assertEqual([turn["text"] for turn in orch.seat_plugin(record).said(
            record, record["cwd"], "thread")], ["Add a retry button.", "Done.", "And a receipt email."])
        self.assertFalse(claude.opened(record["cwd"], "thread"))
        # one Claude writes anew is read by its own name while there, and the link keeps the old
        self.append(prompt(40, "A new start."))
        claude.keep(record, record["cwd"], "thread")
        self.assertEqual(self.messages(), [{"at": 40, "text": "A new start."}])
        self.path.unlink()
        self.assertEqual(self.messages(), both)

    def test_claude_unmarked_command_frames_notifications_and_interrupts_are_not_prompts(self):
        command = ("<command-name>/compact</command-name>\n"
                   "<command-message>compact</command-message>\n<command-args></command-args>")
        notices = (command,
            "<local-command-stdout>Compacted (ctrl+o to see full summary)</local-command-stdout>",
            "<local-command-stderr>Command failed</local-command-stderr>",
            "<local-command-caveat>Local command output follows</local-command-caveat>",
            "<task-notification><task-id>b1</task-id><status>completed</status></task-notification>",
            "[Request interrupted by user]", "[Request interrupted by user for tool use]")
        self.append(prompt(20, "Build the API."))
        for at, text in enumerate(notices, 30):
            for content in (text, [{"type": "text", "text": text}]):
                self.append(prompt(at, content))
        self.append(prompt(40, "background work finished", origin={"kind": "task-notification"}),
                    prompt(41, "agent's words", origin={"kind": "agent"}),
                    prompt(42, "Please explain [Request interrupted by user]."),
                    prompt(43, "Show <local-command-stdout> in the help."))
        expected = [{"at": 20, "text": "Build the API."},
            {"at": 42, "text": "Please explain [Request interrupted by user]."},
            {"at": 43, "text": "Show <local-command-stdout> in the help."}]
        self.assertEqual(self.messages(), expected)

    def test_claude_queued_owner_prompts_and_ak_receipts_survive_mid_turn(self):
        self.append(prompt(20, "Build the API."), queued_prompt(30, "Keep the old route names."))
        self.assertEqual(self.messages(), [
            {"at": 20, "text": "Build the API."}, {"at": 30, "text": "Keep the old route names."}])
        self.assertTrue(self.type("continue"))
        self.append(queued_prompt(100, "continue"),
                    queued_prompt(101, "Use the old schema."), prompt(102, "continue"),
                    queued_prompt(103, "tool finished", origin="task-notification"),
                    queued_prompt(104, "agent message", origin="agent"),
                    queued_prompt(105, "/compact", mode="command"))
        self.assertEqual(self.messages()[2:], [
            {"at": 101, "text": "Use the old schema."}, {"at": 102, "text": "continue"}])

    def test_ak_s_line_is_its_own_in_each_copy_and_another_like_it_stays(self):
        line = "run fix-api finished PASS merged. Decide the next step."
        self.append(prompt(20, "Build the API."))
        self.assertTrue(self.type(line))
        kept = [prompt(101, line), prompt(102, "Use the old schema.")]
        self.append(*kept)
        # Claude opens a compacted conversation on copies of the last messages before it
        self.append(*kept, prompt(103, line), path=claude.transcript_path(self.record(), "next"))
        config.update_session("lagoon", conversation="next", left=[
            {"harness": "claude", "conversation": "thread", "cwd": self.record()["cwd"]}])
        self.assertEqual(self.messages(), [
            {"at": 102, "text": "Use the old schema."}, {"at": 103, "text": line}])

    def test_codex_uses_submission_events_once_without_user_role_injections(self):
        path = self.codex_seat()
        self.append({"type": "response_item", "timestamp": stamp(20), "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": "rules"}]}},
            codex_prompt(30, "Use the API.\nExact words."),
            {"type": "response_item", "timestamp": stamp(30), "payload": {
                "type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": "Use the API.\nExact words."}]}},
            {"type": "event_msg", "timestamp": stamp(40), "payload": {
                "type": "item_started", "item": {"type": "UserMessage", "id": "user-30",
                    "content": [{"type": "text", "text": "Use the API.\nExact words."}]} }},
            {"type": "event_msg", "timestamp": stamp(45), "payload": {
                "type": "item_completed", "item": {"type": "AgentMessage", "text": "answer"}}},
            {"type": "response_item", "timestamp": stamp(50), "payload": {
                "type": "function_call_output", "output": "tool output"}}, path=path)
        self.assertEqual(self.messages(), [{"at": 30, "text": "Use the API.\nExact words."}])
        self.type("continue")
        self.append(codex_prompt(100, "continue"), codex_prompt(101, "continue"), path=path)
        expected = [{"at": 30, "text": "Use the API.\nExact words."}, {"at": 101, "text": "continue"}]
        self.assertEqual(self.messages(), expected)

    def test_direct_result(self):
        path = self.codex_seat()
        line, message_id = "Run fix-api passed and merged.", "result-1"
        receipt = harness.load("codex").receipt(self.record(), "thread", line)
        receipts = config.seat_file("input", "lagoon")
        self.append(receipt | {"message_id": message_id}, path=receipts)

        def check(*expected):
            seats = notify.conversations_of("lagoon")
            for mode in (nullcontext(), harness.strictly()):
                with mode:
                    words = done_check.owner_words("lagoon", seats)
                    self.assertEqual([(at, text) for at, text, *_ in words], list(expected))
                    messages = [m for seat in seats for m in notify.owner_messages("lagoon", seat)]
                    self.assertEqual(messages, [{"at": at, "text": text} for at, text in expected])

        self.append(codex_prompt(101, line, id=message_id), path=path)
        check((101, line))  # still queued
        self.append(codex_prompt(102, line, client_id=message_id), codex_prompt(103, line), path=path)
        check((101, line), (103, line))

        old = path.with_name("old.jsonl")
        config.update_session("lagoon", left=[{"harness": "codex", "conversation": "old",
                                               "transcript": str(old)}])
        self.append(codex_prompt(100, line, thread="old", client_id="pending"), path=old)
        self.append(codex_prompt(104, line, thread="old", client_id="pending"),
                    codex_prompt(105, line + " ", client_id="pending"),
                    codex_prompt(106, line, client_id="pending", content=[
                        {"type": "text", "text": line}, {"type": "image"}]),
                    codex_prompt(107, line, client_id=message_id), path=path)
        self.append(receipt | {"message_id": "pending"}, path=receipts)
        for at, invalid in enumerate((None, " ", 7), 108):
            self.append(receipt | {"message_id": invalid}, path=receipts)
            self.append(codex_prompt(at, line, client_id=invalid), path=path)
        check((100, line), (101, line), (103, line), (104, line), (105, line + " "),
              (106, line), (107, line), (108, line), (109, line), (110, line))
        # the prompt hook hears a queued result too: its words are offered as no answer, and the
        # owner's identical prompt answers by the conversation
        notify.record("lagoon", "needs", "Which run passed?", time=99)
        self.assertEqual(notify.answer_context("lagoon", line), "")
        self.assertIn("Which run passed?", notify.answer_context("lagoon", "The second one."))
        self.assertTrue(notify.answer_written("lagoon"))

    def test_codex_keeps_words_around_overly_nested_rollout_and_card_json(self):
        path = self.codex_seat()
        deep = "[" * 10000 + "0" + "]" * 10000
        arguments = '{"questions":' + deep + '}'
        self.append(codex_prompt(30, "first"), path=path)
        with path.open("a") as stream:
            stream.write('{"type":"event_msg","payload":' + deep + '}\n')
        self.append({"type": "response_item", "timestamp": stamp(40), "payload": {
            "type": "function_call", "name": "request_user_input_async", "call_id": "call-acme",
            "arguments": arguments}}, codex_prompt(50, "last"), path=path)
        plugin, *seat = notify.conversation_of("lagoon")
        self.assertEqual([turn["text"] for turn in plugin.said(*seat)], ["first", "last"])
        self.assertEqual(self.messages(), [{"at": 30, "text": "first"}, {"at": 50, "text": "last"}])
        self.assertEqual(plugin.calls(*seat), [("request_user_input_async", arguments)])

    def test_a_done_check_asked_again_opens_no_unchanged_codex_rollout(self):
        path, text = self.codex_seat(), ["- [x] shipped"]
        self.assertFalse(done_check.owed("lagoon", text))      # the owner said nothing yet
        with self.opening(path, refuse=True) as opened:
            self.assertFalse(done_check.owed("lagoon", text))
        self.assertEqual(opened, [])
        self.append(codex_prompt(30, "Use the API."), path=path)
        self.assertTrue(done_check.owed("lagoon", text))

    def test_a_done_check_keeps_no_answer_read_from_a_seat_other_than_it_claimed(self):
        path, text = self.codex_seat(), ["- [x] shipped"]
        self.append(codex_prompt(30, "Add a retry button."), path=path)
        old, real = self.record(), notify.conversations_of

        def switching(name, **kwargs):
            if "proof" not in kwargs:
                # proven after its claim, while a switch to Claude publishes its record
                config.update_session(name, orchestrator="opus",
                                      left=notify.left(old, "codex", "thread"))
            return real(name, **kwargs)
        with patch.object(notify, "conversations_of", switching):
            done_check.owed("lagoon", text)
        # the switch failed: the seat is put back as it was
        config.update_session("lagoon", orchestrator=old["orchestrator"], left=old.get("left"))
        self.assertTrue(done_check.owed("lagoon", text))

    def test_a_done_check_parses_a_fresh_claude_transcript_once_for_both_its_readers(self):
        self.append(prompt(20, "Add a retry button."))
        with self.opening(self.path) as opened:
            self.assertTrue(done_check.owed("lagoon", ["- [x] shipped"]))
        self.assertEqual(len(opened), 1)

    def test_grok_durable_chunks_keep_prompts_and_owner_interjections(self):
        config.update_session("lagoon", orchestrator="grok")
        path = grokbuild.session_dir(self.record()["cwd"], "thread") / "updates.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        interjection = update(40, "model framing", index=None, interjection=True)
        interjection["params"]["update"]["content"]["_meta"] = {"displayText": "My exact steering."}
        legacy_shell = update(25, "ls", index=1)
        legacy_shell["params"]["update"]["content"]["_meta"] = {"bashCommand": "ls"}
        shell = update(26, "pwd", index=None, modelId="grok-4.6")
        shell["params"]["update"]["_meta"].pop("promptIndex")
        shell["params"]["update"]["content"]["_meta"] = {"bash_command": "pwd"}
        self.append(update(20, "Keep "), update(20, " "), update(20, "the API."),
            update(21, "answer", kind="agent_message_chunk"),
            update(22, "tool output", kind="tool_call_update"),
            update(23, "notice", hostTurn=True), update(24, "foreign", sid="other"),
            legacy_shell, shell,
            update(30, "Then ship.", index=1), interjection, path=path)
        # chat_history can be compacted or absent without losing the owner's record.
        self.assertEqual(self.messages(), [{"at": 20, "text": "Keep  the API."},
            {"at": 30, "text": "Then ship."}, {"at": 40, "text": "My exact steering."}])
        # and the interjection answers the question standing before it, by that record alone
        notify.record("lagoon", "needs", "Which schema?", time=35)
        notify.answer_typed(log=lambda _: None)
        self.assertIsNone(notify.last("lagoon"))

    def test_harness_without_a_reader_and_unopened_conversations_return_none(self):
        for name in ("opencode", "muse", "acme"):
            self.assertEqual(harness.load(name).user_messages({}, None, None), [])
        self.path.unlink()
        self.assertEqual(self.messages(), [])

    def test_typing_receipts_exclude_only_the_recorded_occurrences(self):
        self.append(prompt(100, "continue"))
        self.assertTrue(self.type("continue"))
        self.append(prompt(100, "continue"), prompt(101, "continue"),
                    prompt(102, "Your subscription ran out. An owner can say this too."))
        self.assertTrue(self.type("Yes, ship.", source="owner"))
        self.append(prompt(103, "Yes, ship."))
        self.assertTrue(self.type("Yes, ship."))
        self.append(prompt(104, "Yes, ship."))
        self.assertEqual([message["text"] for message in self.messages()], [
            "continue", "continue", "Your subscription ran out. An owner can say this too.", "Yes, ship."])
        rows = list(harness.entries(config.seat_file("input", "lagoon")))
        self.assertEqual([row["source"] for row in rows], ["ak", "owner", "ak"])
        self.assertEqual([row["after"] for row in rows], [1, 4, 5])

    def test_a_receipt_takes_one_line_of_two_at_one_time_in_conversations_it_does_not_name(self):
        # the seat on Grok's "thread", which holds no line yet, having left two sessions
        config.update_session("lagoon", orchestrator="grok", left=[
            {"harness": "grokbuild", "conversation": name} for name in ("first", "second")])
        record = self.record()
        line = "Run 20261107-0900-fix-api passed and merged."
        config.seat_file("input", "lagoon").write_text(json.dumps(
            harness.load("grokbuild").receipt(record, "thread", line)) + "\n")
        for name in ("first", "second"):
            path = grokbuild.session_dir(record["cwd"], name) / "updates.jsonl"
            path.parent.mkdir(parents=True)
            self.append(update(101, line, sid=name), path=path)
        self.assertEqual(len(done_check.owner_words("lagoon", notify.conversations_of("lagoon"))), 1)

    def test_enter_retry_records_once_and_failed_or_vetoed_typing_records_nothing(self):
        def enter_fails(*args, **_kw):
            return (1, "fake failure") if args[-1] == "Enter" else (0, "")
        with patch.object(orch, "tmux_out", side_effect=enter_fails):
            self.assertFalse(watch.type_checked(self.seat, "ak notice", lambda _: None, "claude"))
        self.assertTrue(self.type("ak notice", pending=True))
        self.append(prompt(101, "ak notice"))
        self.assertEqual(self.messages(), [])
        self.assertEqual(len(list(harness.entries(config.seat_file("input", "lagoon")))), 1)
        with patch.object(orch, "tmux_out", return_value=(1, "fake failure")):
            self.assertFalse(watch.type_checked(self.seat, "owner later", lambda _: None, "claude"))
        self.assertFalse(self.type("owner later", veto=lambda _: True))
        self.append(prompt(102, "owner later"))
        self.assertEqual(self.messages(), [{"at": 102, "text": "owner later"}])

    def test_all_typing_wrappers_use_the_receipt_and_owner_source(self):
        # an empty composer to type into: `type_at_prompt` reads one before its first key
        # it sits in the composer until its Enter takes it
        empty = (REPO / "tests/fixtures/claude-prompt-pane.txt").read_text(encoding="utf-8")
        screen = [empty]

        def keys(*args, **_kw):
            screen[0] = (empty.replace("\u276f\u00a0\n", f"\u276f {args[-1]}\n")
                         if args[-2] == "-l" else empty)
            return 0, ""

        with patch.object(orch, "tmux_out", side_effect=keys), \
                patch.object(watch, "at_prompt", return_value=True), \
                patch.object(watch, "pane_text", side_effect=lambda *_a: screen[0]):
            self.assertTrue(watch.type_into(self.seat, "ak notice", lambda _: None))
            self.append(prompt(101, "ak notice"))
            self.assertTrue(watch.type_at_prompt(self.seat, "Owner reply", lambda _: None, source="owner"))
            self.append(prompt(102, "Owner reply"))
        self.assertEqual(self.messages(), [{"at": 102, "text": "Owner reply"}])

    def test_launch_first_prompt_keeps_prior_receipt_without_trailing_newline(self):
        cwd = self.root / "acme"
        cwd.mkdir(exist_ok=True)
        path = config.seat_file("input", "lagoon")
        prior = {"at": 1, "text": "Prior notice", "source": "ak", "harness": "claude",
                 "conversation": "thread", "after": 0}
        for end in (b"\n", b""):
            with self.subTest(newline=bool(end)):
                path.write_bytes(json.dumps(prior).encode("utf-8") + end)
                seen = []

                def start(name, cwd, cmd, session, started, still, _unsent):
                    seen.extend(row["text"] for row in harness.entries(path))
                    started()

                with patch.object(versions, "live", return_value=config.REPO), \
                        patch.object(orch, "git_dirs", return_value=None), \
                        patch.object(orch, "_start_harness", side_effect=start):
                    orch.launch("lagoon", "opus", cwd, ["fake-tui", "Startup notice"],
                                "thread", line="Startup notice")
                self.assertEqual(seen, ["Prior notice", "Startup notice"])
        self.append(prompt(101, "Prior notice"), prompt(102, "Startup notice"),
                    prompt(103, "Owner reply"))
        self.assertEqual(self.messages(), [{"at": 103, "text": "Owner reply"}])

    def test_vetoed_first_prompt(self):
        cwd = self.root / "acme"
        cwd.mkdir(exist_ok=True)
        path = config.seat_file("input", "lagoon")
        facts = config.hook_facts_path("lagoon")
        prior = {"at": 1, "text": "Prior notice", "source": "ak", "harness": "claude",
                 "conversation": "thread", "after": 0}
        prior_bytes = json.dumps(prior).encode("utf-8")
        config.update_session("lagoon", rulebook_sha="before-sha")
        facts.write_text('{"state":"idle"}')

        def attempt(line, starter, expected_exc):
            seen = []

            def start(name, cwd, cmd, session, started, still, _unsent):
                seen.extend(row["text"] for row in harness.entries(path))
                starter(started)

            with patch.object(versions, "live", return_value=config.REPO), \
                    patch.object(orch, "git_dirs", return_value=None), \
                    patch.object(orch, "_start_harness", side_effect=start), \
                    self.assertRaisesRegex(type(expected_exc), str(expected_exc)):
                orch.launch("lagoon", "opus", cwd, ["fake-tui", line], "thread", line=line)
            return seen

        def veto(_started):
            raise orch.Kept("vetoed")

        def uncertain(_started):
            raise config.Error("tmux timed out")

        path.write_bytes(prior_bytes)
        seen = attempt("Startup notice", veto, orch.Kept("vetoed"))
        self.assertEqual(seen, ["Prior notice", "Startup notice"])
        self.assertEqual(path.read_bytes(), prior_bytes)
        self.assertEqual(self.record()["rulebook_sha"], "before-sha")
        self.assertEqual(facts.read_text(), '{"state":"idle"}')
        self.append(prompt(101, "Prior notice"), prompt(102, "Startup notice"))
        self.assertEqual(self.messages(), [{"at": 102, "text": "Startup notice"}])

        # A retract I/O error neither masks Kept nor skips launch restoration.
        with patch.object(os, "ftruncate", side_effect=OSError("disk refused")):
            attempt("Retry notice", veto, orch.Kept("vetoed"))
        self.assertEqual(self.record()["rulebook_sha"], "before-sha")
        self.assertEqual(facts.read_text(), '{"state":"idle"}')

        # An uncertain start failure without `started` keeps the receipt conservatively.
        path.write_bytes(prior_bytes)
        seen = attempt("Uncertain notice", uncertain, config.Error("tmux timed out"))
        self.assertEqual(seen, ["Prior notice", "Uncertain notice"])
        self.assertEqual([row["text"] for row in harness.entries(path)],
                         ["Prior notice", "Uncertain notice"])
        self.assertEqual(self.record()["rulebook_sha"], "before-sha")
        self.assertEqual(facts.read_text(), '{"state":"idle"}')

        # Positive control: once `started` has run, a later failure keeps the receipt.
        for exc in (config.Error("setup failed"), orch.Kept("late veto")):
            with self.subTest(late=type(exc).__name__):
                path.write_bytes(prior_bytes)

                def started_then_failed(started, err=exc):
                    started()
                    raise err

                seen = attempt("Started notice", started_then_failed, exc)
                self.assertEqual(seen, ["Prior notice", "Started notice"])
                self.assertEqual([row["text"] for row in harness.entries(path)],
                                 ["Prior notice", "Started notice"])
        self.append(prompt(103, "Started notice"), prompt(104, "Owner reply"))
        self.assertEqual(self.messages(), [
            {"at": 102, "text": "Startup notice"}, {"at": 104, "text": "Owner reply"}])

    def test_failed_pane_preparation(self):
        cwd = self.root / "acme"
        cwd.mkdir(exist_ok=True)
        path = config.seat_file("input", "lagoon")
        prior = json.dumps({"at": 1, "text": "Prior notice", "source": "ak", "harness": "claude",
                            "conversation": "thread", "after": 0}).encode("utf-8") + b"\n"
        path.write_bytes(prior)
        self.append(prompt(101, "Prior notice"))
        asked = []

        def tmux(*args, **_kw):
            asked.append(args[:2])
            # tmux names no pane and refuses the freeze and the respawn; only the thaw is taken
            return (0, "") if args[:2] == ("set-option", "-pu") else (1, "acme refused")

        self.stack.enter_context(patch.object(versions, "live", return_value=config.REPO))
        self.stack.enter_context(patch.object(orch, "git_dirs", return_value=None))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=tmux))

        def attempt(line, error, why, pane="%7", still=None,
                    command=("true", self.root / "launch")):
            with patch.object(orch, "seat_command", side_effect=[command]), \
                    self.assertRaisesRegex(error, why) as caught:
                orch.launch("lagoon", "opus", cwd, ["fake-tui", line], "thread", line=line,
                            session={"name": "lagoon", "legacy": False, "pane": pane},
                            still=still)
            self.assertIs(type(caught.exception), error)

        owner = []
        for at, args in enumerate((
                ("Unresolved notice", config.Error, "named no pane", None),
                ("Scope notice", OSError, "acme scope", "%7", None, OSError("acme scope")),
                ("Frozen notice", config.Error, "changed as", "%7", lambda _pane: True)), 102):
            with self.subTest(line=args[0]):
                attempt(*args)
                self.assertEqual(path.read_bytes(), prior)
                self.append(prompt(at, args[0]))
                owner.append({"at": at, "text": args[0]})
                self.assertEqual(self.messages(), owner)
        self.assertEqual(asked, [("show-options", "-qv"), ("display-message", "-p"),
                                 ("set-option", "-p"), ("set-option", "-pu")])

        # Once the respawn is asked, its failure may have started a harness that took the line.
        attempt("Respawn notice", config.Error, "cannot resume")
        self.assertEqual([row["text"] for row in harness.entries(path)],
                         ["Prior notice", "Respawn notice"])
        self.append(prompt(105, "Respawn notice"))
        self.assertEqual(self.messages(), owner)

    def check_history(self, old, expected):
        # Strict reads (including check_lines=False) and whole history reads still read earlier ones.
        for check_lines in (True, False):
            with self.subTest(strict=check_lines), self.opening(old, refuse=True) as old_opened:
                with harness.strictly(check_lines=check_lines), self.assertRaises(PermissionError):
                    notify.reply_at("lagoon", 100)
                self.assertEqual(len(old_opened), 1)
        with self.opening(old) as old_opened:
            self.assertEqual(self.messages(), expected)
        self.assertEqual(len(old_opened), 1)

    def test_current_typing_receipts_leave_earlier_conversations_unopened(self):
        question, line = "Ship the parser today?", "Continue."
        old = claude.transcript_path(self.record(), "old")
        config.update_session("lagoon", left=[{"harness": "claude", "conversation": "old"}])
        self.append(prompt(90, line))
        self.assertTrue(self.type(line))
        self.append(prompt(101, line))
        self.assertTrue(self.type("Run finished."))
        self.append(prompt(102, "Run finished."))
        self.append(prompt(101, line), prompt(102, "Run finished."), path=old)
        inputs = config.seat_file("input", "lagoon")
        self.append({"harness": "codex", "conversation": "old", "text": line},
                    {"harness": "claude", "conversation": "old", "text": line + " "}, path=inputs)
        with inputs.open("a") as fh:
            fh.write('{"harness":"claude","text":"Continue."')

        def tick():
            with self.opening(old, refuse=True) as earlier, self.opening(inputs) as receipts, \
                    self.opening(self.path) as current:
                notify.answer_typed(log=lambda _: None)
            self.assertEqual((earlier, len(current), len(receipts)), ([], 1, 1))

        notify.record("lagoon", "needs", question, time=100)
        tick()
        self.assertEqual(notify.last("lagoon")["text"], question)
        self.check_history(old, [{"at": 90, "text": line}])

        self.append(prompt(103, line))
        tick()
        self.assertIsNone(notify.last("lagoon"))
        self.assertEqual(notify.owner_messages("lagoon", after=100), [{"at": 103, "text": line}])

        self.append(prompt(104, "Ship it."))
        with self.opening(old) as earlier:
            self.assertEqual(notify.reply_at("lagoon", 100), 104)
        self.assertEqual(len(earlier), 1)

    def test_a_receipt_before_the_question_can_take_a_later_copy(self):
        line = "Continue."
        old = claude.transcript_path(self.record(), "old")
        config.update_session("lagoon", left=[{"harness": "claude", "conversation": "old"}])
        self.append(prompt(101, line), path=old)
        self.append(prompt(101, line))
        self.assertTrue(self.type(line))
        self.append(prompt(102, line))
        inputs = config.seat_file("input", "lagoon")
        current = inputs.read_text()
        self.assertEqual(notify.reply_at("lagoon", 100), 101)
        for name, answer in (({"conversation": "old"}, None),
                             ({"conversation": None, "launch": {"conversation": "old"}}, None),
                             ({"conversation": None, "launch": {}}, 101)):
            with self.subTest(name=name):
                inputs.write_text(current)
                self.append({"harness": "claude", "at": 90, "after": 0, "source": "ak",
                             "text": line, **name}, path=inputs)
                with self.opening(old) as earlier:
                    self.assertEqual(notify.reply_at("lagoon", 100), answer)
                self.assertEqual(len(earlier), 1)

    def test_no_later_message_leaves_earlier_conversations_unopened(self):
        line = "run fix-api finished PASS merged. Decide the next step."
        question, later_q = "Which schema should acme use?", "Ship the parser today?"
        old = self.path
        self.append(prompt(20, "Build the API."))
        self.assertTrue(self.type(line))
        self.append(prompt(101, line))
        current = claude.transcript_path(self.record(), "next")
        self.append(prompt(100, "Keep the routes."), path=current)
        config.update_session("lagoon", conversation="next", left=[
            {"harness": "claude", "conversation": "thread", "cwd": self.record()["cwd"]}])
        with patch.dict(os.environ, {"AGENTKIT_DISCORD_WEBHOOK": "off", "AK_NOTIFY_SINK": "off"}), \
                patch.object(notify, "terminal_notice"):
            # Equal-time prompt: question stays open, earlier conversation unopened, one current read.
            notify.record("lagoon", "needs", question, time=100)
            with self.opening(old, refuse=True) as old_opened, self.opening(current) as cur_opened:
                notify.answer_typed(log=lambda _: None)
            self.assertEqual((old_opened, len(cur_opened)), ([], 1))
            self.assertEqual(notify.last("lagoon")["text"], question)

            self.check_history(old, [{"at": 100, "text": "Keep the routes."}])

            # Native dialog answer with no later typed message still answers, leaving earlier unopened.
            self.append(
                {"type": "assistant", "timestamp": stamp(100), "message": {"content": [
                    {"type": "tool_use", "id": "card-1", "name": "AskUserQuestion"}]}},
                {"type": "user", "timestamp": stamp(100.5),
                 "message": {"content": [{"type": "tool_result", "tool_use_id": "card-1"}]},
                 "toolUseResult": {"questions": [{"question": question, "options": [{"label": "v2"}]}],
                                   "answers": {question: "v2"}}},
                path=current)
            with self.opening(old, refuse=True) as old_opened, self.opening(current) as cur_opened:
                notify.answer_typed(log=lambda _: None)
            self.assertEqual((old_opened, len(cur_opened)), ([], 1))
            self.assertIsNone(notify.last("lagoon"))

            # Copied automatic line after the question reads earlier conversations and is excluded.
            notify.record("lagoon", "needs", later_q, time=100.8)
            self.append(prompt(101, line), path=current)
            with self.opening(old) as old_opened, self.opening(current) as cur_opened:
                notify.answer_typed(log=lambda _: None)
            self.assertEqual((len(old_opened), len(cur_opened)), (1, 1))
            self.assertEqual(notify.last("lagoon")["text"], later_q)

            # Owner repeating that copied automatic line later answers on the tick.
            self.append(prompt(102, line), path=current)
            with self.opening(old) as old_opened, self.opening(current) as cur_opened:
                notify.answer_typed(log=lambda _: None)
            self.assertEqual((len(old_opened), len(cur_opened)), (1, 1))
            self.assertIsNone(notify.last("lagoon"))
            self.assertEqual(self.messages(), [
                {"at": 100, "text": "Keep the routes."}, {"at": 102, "text": line}])

            # A prompt waiting for its message still reads anew (and skips old while none is later).
            notify.record("lagoon", "needs", "Deploy acme now?", time=105)
            clock = iter(range(10))

            def arrives(_delay):
                with open(current, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(prompt(106, "Yes, deploy.")) + "\n")

            with patch.object(notify.time, "monotonic", side_effect=lambda: next(clock)), \
                    patch.object(notify.time, "sleep", side_effect=arrives), \
                    self.opening(old) as old_opened, self.opening(current) as cur_opened:
                self.assertIs(notify.answer_written("lagoon", at=107, wait=5), True)
            self.assertEqual((len(old_opened), len(cur_opened)), (1, 2))
            self.assertIsNone(notify.last("lagoon"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
