"""A seat moved to a model of another harness reads its conversation so far from a file its
rulebook names, and nothing is typed for it.

The move typed a handover -- from which model, a plan file, a transcript path -- into the new
TUI while the owner may have been typing there, and that line carried nothing of what was said.
Putting the conversation into the rulebook itself killed a Codex seat with E2BIG: Codex takes its
rulebook as one argument, which Linux caps at 128 KiB.  Now each move appends the conversation as
the old harness reads it back (`said`) to the seat's handover file, the rulebook's last section
names that file, and only a turn it was in is told to go on.  `test_seat_move_keeps_conversation`'s
stage.
"""

import json
import re
import time
import unittest
from unittest.mock import patch

from test_seat_move_keeps_conversation import NOW, OWN, SEAT, SeatMove
from agentkit import config, harness, lifecycle, macbridge, notify, orch, questions, turn_end, watch
from agentkit.harness import Harness, claude, codex

ASKED = {"who": "user", "text": "Make the endpoint answer 404 for a missing id"}
ANSWERED = {"who": "model", "text": "Done: it answers 404, and its test passes."}
SAID = Harness.said     # each harness's own reader


class HandsOver(SeatMove):
    def setUp(self):
        super().setUp()
        self.said = {"claude": [ASKED, ANSWERED]}
        self.stack.enter_context(patch.object(
            Harness, "said", new=lambda plugin, *_a: self.said.get(plugin.name)))
        self.lines = []
        command = orch.command.side_effect
        orch.command.side_effect = lambda *a, line=None, **kw: (self.lines.append(line)
                                                                 or command(*a, **kw))
        self.handed = config.seat_file("handover", SEAT)

    def rulebook(self):
        return config.rulebook_path(SEAT).read_text()

    def handover(self):
        return self.handed.read_text()

    def mid_turn(self):
        watch.seat_write(SEAT, state="at_prompt")
        config.record_hook_fact(SEAT, {"session": SEAT, "event": "UserPromptSubmit",
                                       "at": time.time(), "kind": "", "text": ""})

    def move_on(self, model, effort=None):
        """A move off the Codex seat, on the thread its launch hook would have reported."""
        with patch.object(Harness, "conversation", new=lambda *_a: "thread-of-astra"):
            return self.move(model, effort)

    def test_moved_to_another_harness_it_reads_what_was_said_and_nothing_is_typed(self):
        self.assertEqual(self.move("astra"), "")
        self.assertIn(str(self.handed), self.rulebook().rpartition("\n# ")[2])   # its last section
        handover = self.handover()
        self.assertIn("## Its conversation on opus", handover)
        self.assertLess(handover.index(f"**user:** {ASKED['text']}"),
                        handover.index(f"**opus:** {ANSWERED['text']}"))
        self.assertEqual({*self.lines}, {None})     # each command it was asked for
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_moved_mid_turn_it_opens_on_the_line_to_go_on_with_it(self):
        self.mid_turn()
        self.move("astra")
        self.assertEqual({*self.lines}, {watch.MOVED_LINE})

    def test_moved_while_it_holds_background_work_it_opens_on_what_ended_with_it(self):
        shell, watching = {"type": "shell", "id": "b1"}, {"type": "monitor", "id": "m1"}
        held = watch.HELD_LINE.format("shell")
        for tasks, prompted, line in (([shell], False, held),
                                      ([shell], True, f"{watch.MOVED_LINE} {held}"),
                                      ([watching], False, watch.HELD_LINE.format("monitor"))):
            with self.subTest(tasks=tasks, prompted=prompted), patch.object(
                    Harness, "calls", return_value=[("Bash", {"command": "make bench"})]):
                config.save_session(self.cfg, SEAT, "opus", ["astra"], {
                    "cwd": str(self.root), "conversation": OWN, "id_source": "launcher"})
                watch.seat_write(SEAT, midturn=None)
                self.handed.unlink(missing_ok=True)
                config.hook_facts_path(SEAT).unlink(missing_ok=True)
                config.record_hook_fact(SEAT, lifecycle.stop_fact(
                    SEAT, {"hook_event_name": "Stop", "background_tasks": tasks}, NOW - 60))
                if prompted:
                    config.record_hook_fact(SEAT, {"session": SEAT, "event": "UserPromptSubmit",
                                                   "at": NOW - 30, "kind": "", "text": ""})
                self.lines.clear()
                self.assertEqual(self.move("astra"), "")
                self.assertEqual({*self.lines}, {line})
                # what it ran since its owner last wrote says which work that was
                self.assertEqual("make bench" in self.handover(), bool(line))

    def test_moved_on_before_its_line_was_typed_it_still_opens_on_what_ended(self):
        held = watch.HELD_LINE.format("shell")
        for pending, line in ((held, held),
                              (f"{watch.MIDTURN_LINE} {held}", f"{watch.MOVED_LINE} {held}")):
            with self.subTest(pending=pending):
                config.save_session(self.cfg, SEAT, "astra", ["opus"], {"cwd": str(self.root)})
                watch.relaunched(SEAT, "codex", pending, NOW - 60, launched=False)
                self.lines.clear()
                self.assertEqual(self.move_on("opus"), "")
                self.assertEqual({*self.lines}, {line})

    def test_back_on_its_main_it_opens_on_what_ended_with_its_fallback(self):
        self.move("astra")
        config.record_hook_fact(SEAT, lifecycle.stop_fact(
            SEAT, {"hook_event_name": "Stop", "background_tasks": [{"type": "terminal"}]}, NOW - 60))
        with patch.object(Harness, "conversation", new=lambda *_a: "thread-of-astra"):
            self.assertEqual(orch.switch_orchestrator(self.cfg, SEAT, "opus", {}, resumes=True), "")
        self.assertTrue(self.lines[-1].endswith(
            f"{watch.REOPENED_READ} {watch.HELD_LINE.format('terminal')}"), self.lines[-1])

    def test_moved_with_a_question_its_owner_has_yet_to_answer_it_puts_it_in_its_own_chat(self):
        question = "Should acme keep both schema versions?"
        notify.record(SEAT, "needs", question)
        self.assertEqual(self.move("astra"), "")
        asks = self.lines[-1]
        self.assertTrue(asks.startswith("Write these unanswered questions"))
        self.assertIn(question, asks)
        self.assertEqual(watch.marked_line(SEAT), asks)       # Codex takes no first prompt
        self.assertEqual(self.move_on("fable"), "")           # moved on before the tick typed it
        self.assertEqual(self.lines[-1], asks)                # no turn was cut
        self.assertEqual(notify.last(SEAT)["text"], question)

    def test_moved_with_a_question_kept_for_its_turn_s_end_it_keeps_it(self):
        question = "Should acme keep both schema versions?"
        for turn in ("in flight", "over, and its harness exited"):
            with self.subTest(turn=turn):
                watch.seat_write(SEAT, unasked=None)
                watch.keep(SEAT, question)
                notify.record(SEAT, "needs", "Its runs have stopped", watcher=True)
                if turn == "in flight":
                    self.mid_turn()
                    self.assertEqual(self.move("astra"), "")
                    self.assertEqual(self.lines[-1], watch.MOVED_LINE)
                else:
                    watch.turn_ended(SEAT)
                    config.record_hook_fact(SEAT, {"session": SEAT, "event": "Stop",
                                                   "at": time.time() + 1, "kind": "", "text": ""})
                    watch.seat_write(SEAT, midturn=None)
                    self.seat["exited"] = True
                    self.assertEqual(self.move_on("fable"), "")
                    self.assertIn(question, self.lines[-1])
                self.assertEqual(questions.pending(SEAT), [question])
                self.assertIsNone(notify.last(SEAT))        # the watcher's own alert went
                self.assertIn(f"Asked its owner, unanswered:\n{question}\n", self.handover())

    def test_moved_while_ak_asks_how_it_goes_on_it_goes_on(self):
        question = "Should acme keep both schema versions?"
        notify.record(SEAT, "needs", f"{turn_end.STUCK} The parser still needs work.")
        watch.keep(SEAT, question)
        self.assertEqual(self.move("astra"), "")
        self.assertEqual(self.lines[-1], watch.MOVED_LINE)
        self.assertEqual(questions.pending(SEAT), [question])     # its own it still puts
        self.assertIn("The parser still needs work.", self.handover())

    def test_a_question_its_owner_dismissed_stays_dismissed_on_the_new_model(self):
        def relaunched(name, *_a):      # a launch has a receipt of its own, with no skip on it
            config.update_session(name, codex_launch="b" * 32)
            return self.root / "receipt"
        self.move("astra")
        self.ended = True       # a move within its harness restarts it, on its own conversation
        for model, effort in (("astra", "low"), ("fable", None)):
            with self.subTest(model=model), patch.object(codex, "prepare", new=relaunched):
                record = config.session_record(SEAT)
                config._write_json(codex.path_for(record),
                                   {"launch": record["codex_launch"],
                                    "skipped_questions": ["dismissed"]})
                self.mid_turn()
                watch.seat_write(SEAT, unasked=None)
                watch.keep(SEAT, "Rename the endpoint?", "dismissed")
                watch.keep(SEAT, "Drop the old one?", "open")
                self.assertEqual(self.move_on(model, effort), "")
                self.assertEqual(questions.pending(SEAT), ["Drop the old one?"])

    def test_moved_on_again_it_keeps_the_first_conversation_ahead_of_the_second(self):
        self.move("astra")
        self.said["codex"] = [{"who": "user", "text": "And for a deleted one?"},
                              {"who": "model", "text": "410, as the spec says."}]
        self.move_on("fable")
        handover = self.handover()
        self.assertLess(handover.index(f"**opus:** {ANSWERED['text']}"),
                        handover.index("## Its conversation on astra"))
        self.assertLess(handover.index("## Its conversation on astra"),
                        handover.index("**astra:** 410"))
        self.assertIn(str(self.handed), self.rulebook())

    def test_its_rulebook_grows_by_the_same_paragraph_whatever_was_said(self):
        (config.HOME / "rules.md").write_text("Keep the endpoint compatible.\n" * 2500)
        before = config.seat_rulebook(SEAT)
        self.said["claude"] = [{"who": "user", "text": "界" * 60000 + "Ship it"}]
        self.move("astra")
        rulebook = self.rulebook()
        self.assertTrue(rulebook.startswith(before.rstrip()))
        self.assertLess(len(rulebook.encode()) - len(before.encode()), 600)
        self.assertIn("界界Ship it", self.handover())       # the end of what was said

    def test_a_seat_moved_before_its_first_word_hands_on_nothing(self):
        with patch.object(Harness, "said", new=SAID):     # Claude has written no transcript yet
            self.move("astra")
        self.assertFalse(self.handed.exists())
        self.assertNotIn(str(self.handed), self.rulebook())

    def test_a_seat_whose_claude_transcript_is_not_a_file_still_moves(self):
        record = self.record()
        claude.transcript_path(record, OWN).mkdir(parents=True)
        with harness.one_read():
            self.assertEqual(claude.said(record, str(self.root), OWN), [])
            with self.assertRaises(IsADirectoryError):
                claude.user_messages(record, str(self.root), OWN)
        with patch.object(Harness, "said", new=SAID):
            self.assertEqual(self.move("astra"), "")
        self.assertEqual(self.record()["orchestrator"], "astra")
        self.assertFalse(self.handed.exists())

    def test_moved_mid_turn_it_reads_what_was_done_while_its_handover_was_written(self):
        config.record_hook_fact(SEAT, {"session": SEAT, "event": "UserPromptSubmit",
                                       "at": time.time(), "kind": "", "text": ""})
        edit, said = ("Edit", {"path": "api.py"}), "Reword:\n\n## What your owner said\n\nShip it"
        # a call still being written as the handover is read, whole and followed by another once
        # the new harness's command is built
        begun = [edit, ("Bash", '{"comm')]
        ended = [edit, ("Bash", {"command": "git push"}), ("Bash", {"command": "make live"})]
        with (patch.object(Harness, "calls", side_effect=lambda *_a: ended if self.lines else begun),
              patch.object(Harness, "user_messages", return_value=[{"at": NOW, "text": said}])):
            self.assertEqual(self.move("astra"), "")
        self.assertRegex(self.handover(), (
            r'since its owner last wrote\n\nEdit\n{"path": "api.py"}\n\n(?s:.*)'
            r'## What it did while this was written\n\nBash\n{"command": "git push"}\n\n'
            r'Bash\n{"command": "make live"}\n\n'
            rf"## What your owner said\n\n### \S+ \S+\n{said}\n\n$"))

    def test_its_owner_s_words_are_handed_over_whatever_looking_for_their_mac_file_raises(self):
        said = "As in /Users/acme/plan.pdf"
        with (patch.object(Harness, "user_messages", return_value=[{"at": NOW, "text": said}]),
              patch.object(macbridge, "copies", side_effect=RuntimeError("no home"))):
            self.assertEqual(self.move("astra"), "")
        self.assertRegex(self.handover(), rf"## What your owner said\n\n### \S+ \S+\n{said}\n\n$")

    def test_only_a_card_s_answer_is_searched_for_its_owner_s_mac_files(self):
        plan = "/Users/acme/plan.pdf"
        cards = [{"at": NOW, "question": "Save it to /Users/acme/Desktop?", "choices": [],
                  "answer": answer} for answer in ("To the server", f"As in {plan}")]
        with (patch.object(Harness, "user_messages", return_value=[]),
              patch.object(Harness, "answers", return_value=cards)):
            self.assertEqual(self.move("astra"), "")
        self.assertRegex(self.handover(), r"Desktop\?\n\nThe owner answered:\nTo the server\n\n\n### "
                         rf"[^#]+Desktop\?\n\nThe owner answered:\nAs in {plan}\n\n\n"
                         rf"ak: {plan} is on the Mac: ak fetch {plan}\n\n$")

    def test_moved_mid_turn_its_conversation_is_read_once_for_its_words_and_once_for_its_calls(self):
        def item(kind, part, text):
            return "event_msg", {"type": "item_completed", "item": {
                "type": kind, "content": [{"type": part, "text": text}]}}
        rollout = self.root / "rollout.jsonl"
        rollout.write_text("".join(json.dumps({"timestamp": NOW + at, "type": kind, "payload": row}) + "\n"
                                   for at, (kind, row) in enumerate((
            ("session_meta", {"id": "thread-of-astra", "cwd": str(self.root)}),
            ("compacted", {"message": "The endpoint is half done."}),
            item("UserMessage", "text", "Ship it"), item("AgentMessage", "Text", "Shipping."),
            ("response_item", {"type": "custom_tool_call", "name": "shell", "input": "git push"})))))
        path = claude.transcript_path(self.record(), OWN)
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps({"timestamp": NOW + at, **row}) + "\n" for at, row in enumerate((
            {"type": "user", "isCompactSummary": True, "message": {
                "role": "user", "content": "The endpoint is half done."}},
            {"type": "user", "message": {"role": "user", "content": "Ship it"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Shipping."},
                {"type": "tool_use", "name": "shell", "input": "git push"}]}}))))
        real, opened = harness._opened, []
        for read, move in ((path, lambda: self.move("astra")), (rollout, lambda: self.move_on("fable"))):
            with (self.subTest(read=read.name), patch.object(Harness, "said", new=SAID),
                  patch.object(harness, "_opened", side_effect=lambda names: (
                      opened.append([*map(str, harness._names(names))]) or real(names)))):
                self.mid_turn()
                opened.clear()
                self.assertEqual(move(), "")
                for told in ("**user:** Ship it", "\nThe endpoint is half done.", 'shell\n"git push"'):
                    self.assertIn(told, self.handover())
                # and its calls again once its harness ended, as its turn went on meanwhile
                self.assertEqual(sum(str(read) in names for names in opened), 3)
            self.handed.unlink()
            config.update_session(SEAT, conversation="thread-of-astra", transcript=str(rollout))

    def test_a_reopened_conversation_s_lines_end_on_its_owner_s_words(self):
        self.move("astra")
        config.update_session(SEAT, conversation="thread-of-astra")
        watch.seat_write(SEAT, usage_wait={"reason": "out", "since": NOW, "until": NOW + 999,
                                           "continue": True})
        self.lines.clear()
        made = [("Edit", {"path": "api.py"}), ("Bash", {"command": "git push"})]
        with (patch.object(Harness, "conversation", new=lambda *_a: "thread-of-astra"),
              patch.object(Harness, "calls", side_effect=lambda *_a: made[:1 + bool(self.lines)]),
              patch.object(Harness, "user_messages", return_value=[{"at": NOW, "text": "Ship it"}])):
            self.assertEqual(orch.switch_orchestrator(self.cfg, SEAT, "opus", {}, resumes=True), "")
        last = int(re.search(r"lines \d+ to (\d+)", self.lines[-1])[1])
        self.assertEqual(last, len(self.handover().splitlines()))

    def test_a_seat_that_said_nothing_since_it_last_moved_adds_nothing(self):
        self.move("astra")
        handover = self.handover()
        self.said["codex"] = []
        self.move_on("fable")
        self.assertEqual(self.handover(), handover)

    def test_renamed_it_keeps_the_file_its_running_rulebook_names(self):
        self.move("astra")
        handover = self.handover()
        config.rename_session(SEAT, "acme-api")
        self.assertEqual(self.handover(), handover)        # under the name it was launched with
        self.said["codex"] = [{"who": "user", "text": "And for a deleted one?"}]
        with patch.object(Harness, "conversation", new=lambda *_a: "thread-of-astra"):
            orch.switch_orchestrator(self.cfg, "acme-api", "fable", providers={})
        moved = config.seat_file("handover", "acme-api")
        self.assertIn(str(moved), config.rulebook_path("acme-api").read_text())
        self.assertLess(moved.read_text().index(ANSWERED["text"]),
                        moved.read_text().index("And for a deleted one?"))

    def test_renamed_before_it_holds_the_seat_it_stays_as_it_was(self):
        def asked(_kept):        # another screen renames the seat before the move takes its lock
            config.rename_session(SEAT, "acme-api")
            return True
        note = orch.switch_orchestrator(self.cfg, SEAT, "astra", providers={}, asked=asked)
        self.assertIn("acme-api", note)
        self.assertEqual((self.respawned, config.session_records()["acme-api"]["orchestrator"]),
                         ([], "opus"))
        self.assertFalse(self.handed.exists() or config.seat_file("handover", "acme-api").exists())

    def test_a_move_whose_setup_fails_once_its_harness_runs_keeps_it_moved(self):
        watch.seat_write(SEAT, usage_wait={"reason": "acme out of usage", "until": NOW + 600})
        with patch.object(orch, "tmux_lists", return_value=(1, "acme env refused")):
            self.assertIn("acme env refused", self.move("astra"))
        self.assertEqual(self.record()["orchestrator"], "astra")
        # written down as the harness running: answered from now on, waiting on nothing
        self.assertEqual(self.record()["launched"], NOW)
        self.assertIsNone(watch.seat_read(SEAT).get("usage_wait"))
        self.assertIn(str(self.handed), self.rulebook())     # the running harness reads it
        self.assertIn(f"**opus:** {ANSWERED['text']}", self.handover())

    def test_renamed_away_and_back_before_it_holds_the_seat_it_respawns_that_seat(self):
        seat, lock = self.seat, notify.session_lock

        def asked(_kept):        # another screen renames the seat away: tmux has none by its name
            config.rename_session(SEAT, "acme-api")
            self.seat = None
            return True

        def back(name, wait=True):      # and back as the move takes its lock
            if self.seat is None:
                config.rename_session("acme-api", SEAT)
                self.seat = seat
            return lock(name, wait)
        with patch.object(notify, "session_lock", new=back):
            note = orch.switch_orchestrator(self.cfg, SEAT, "astra", providers={}, asked=asked)
        self.assertEqual((note, len(self.respawned)), ("", 1))   # in its pane, not a new session

    def test_a_harness_that_reads_nothing_back_hands_on_its_transcript(self):
        self.said.pop("claude")
        with patch.object(Harness, "transcript", return_value="/tmp/acme/transcript.jsonl"):
            self.move("astra")
        self.assertIn("raw transcript is at /tmp/acme/transcript.jsonl", self.handover())

    def test_a_conversation_nothing_can_read_is_noted_as_such(self):
        self.said.pop("claude")
        self.move("astra")
        self.assertIn("## Its conversation on opus\n\nIt cannot be read here.", self.handover())

    def test_bad_rollout_header_does_not_hide_the_earlier_fallback(self):
        config.update_session(SEAT, left=[{"harness": "muse", "cwd": str(self.root), "conversation": "main"}])
        self.assertEqual(self.move("astra"), "")
        rollout = self.root / "rollout.jsonl"
        rollout.write_text("invalid header\n")
        config.update_session(SEAT, conversation="second", transcript=str(rollout))
        self.assertEqual(orch.switch_orchestrator(self.cfg, SEAT, "spark", {}, resumes=True), "")
        self.assertIn(f"**claude:** {ANSWERED['text']}", self.handover())

    def test_each_raw_transcript_is_handed_on_in_its_place(self):
        self.said.pop("claude")
        with patch.object(Harness, "transcript", return_value="/tmp/acme/first.jsonl"):
            self.move("astra")
        self.said["codex"] = [{"who": "user", "text": "And for a deleted one?"}]
        self.move_on("fable")
        with patch.object(Harness, "transcript", return_value="/tmp/acme/third.jsonl"):
            self.move("astra")
        handover = self.handover()
        self.assertLess(handover.index("/tmp/acme/first.jsonl"),
                        handover.index("And for a deleted one?"))
        self.assertLess(handover.index("And for a deleted one?"),
                        handover.index("/tmp/acme/third.jsonl"))


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(HandsOver(name) for name in loader.getTestCaseNames(HandsOver)
                              if name in vars(HandsOver))


if __name__ == "__main__":
    unittest.main()
