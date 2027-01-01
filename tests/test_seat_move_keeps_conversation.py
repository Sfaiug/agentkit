"""A seat moved to another model of its harness keeps its conversation, typed the move, else resumed.

Offline: a temporary HOME and an invented seat, with tmux, the adapters and orch's clock faked;
no real seat, process or transcript is touched.
"""

from datetime import datetime, timezone
import json
import threading
import time
import unittest
from unittest.mock import patch

from fixtures.clock import Clock
from fixtures.sandbox import REPO, Sandbox
from agentkit import (config, done_check, hand_in, harness, look, menu, notify, orch, questions,
                      turn_end, watch, worker)
from agentkit.harness import claude

SEAT = "acme-fix"
OWN = "0f5d6e2a-6a43-4c3e-9b0e-3a1f6c2d9e10"      # the conversation the seat's launch handed out
NOW = 20000


def capture(name):
    return (REPO / "tests/fixtures" / name).read_text(encoding="utf-8", errors="replace")


def locked():
    """Whether another process would find the seat's lock taken."""
    taken = []

    def other():
        with notify.session_lock(SEAT, wait=False) as held:
            taken.append(held is None)
    thread = threading.Thread(target=other)
    thread.start()
    thread.join()
    return taken[0]


class Stopped(Clock):
    """`time` as orch sees it, its clock stopped at NOW."""

    def time(self):
        return NOW


class Ticking(Clock):
    """`time` as orch sees it, a second later at every reading."""

    def __init__(self, sleep):
        super().__init__(sleep)
        self.now = NOW

    def time(self):
        self.now += 1
        return self.now


class SeatMove(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"],
                            {"cwd": str(self.root), "conversation": OWN,
                             "id_source": "launcher", "resumable": True})
        self.seat = {"name": SEAT, "path": str(self.root), "exited": False, "legacy": False}
        self.respawned, self.refused, self.ended = [], None, False
        self.pane = capture("claude-prompt-pane.txt")

        def adapter(cfg, model, conversation=None, fresh=False, **_kw):
            if fresh and conversation and config.model(cfg, model)["harness"] != "claude":
                return None                      # only Claude Code is told an id to open
            return ["acme-tui", model, *([conversation] if conversation else []),
                    *(["new"] if fresh else [])]

        def tmux(*args, **_kw):
            if args[0] == "show-options":
                return 0, "%7"
            if args[-1] == "#{pane_dead}":               # its harness's pane
                return 0, str(int(self.ended))
            if args[-1] == "#{pane_id}":
                return 0, "%7"
            if args[0] == "display-message":
                return 0, SEAT
            if args[0] == "capture-pane":
                return 0, self.pane
            if args[0] == "respawn-pane":
                return (1, self.refused) if self.refused else (0, "")
            return 1, ""                         # no server to list or write

        for name, fake in (("_switch_plan", lambda *_a, **_kw: ("", None)),
                           ("find", lambda *_a, **_kw: self.seat),
                           ("command", adapter),
                           ("opened", lambda *_a, **_kw: True),
                           ("seat_command", lambda _name, cmd, *_a: self.respawned.append(cmd)
                            or ("true", self.root / "launch")),
                           ("tmux_out", tmux),
                           ("tmux_lists", lambda *_a, **_kw: (0, ""))):
            self.stack.enter_context(patch.object(orch, name, side_effect=fake))
        self.stack.enter_context(patch.object(orch, "time", Stopped(time.sleep)))

    def move(self, model, effort=None):
        return orch.switch_orchestrator(self.cfg, SEAT, model, providers={}, effort=effort)

    def effort(self):
        return config.at_efforts(self.cfg, self.record())["models"]["opus"]["effort"]

    def owed(self):
        return [owed["line"] for owed in watch.seat_read(SEAT).get("owed_lines") or ()]

    def record(self):
        return config.session_records()[SEAT]

    def spoken(self):
        """Its conversation said a word: Claude Code writes no transcript before one."""
        path = claude.transcript_path(self.record(), OWN)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"type": "user", "message": {"role": "user",
                                                                "content": "Fix the api"}}) + "\n")

    def handover(self):
        """The file its rulebook names for what was said before the move."""
        path = config.seat_file("handover", SEAT)
        self.assertIn(str(path), config.rulebook_path(SEAT).read_text())
        return path.read_text()

    def test_a_running_claude_seat_moved_to_another_claude_model_is_typed_the_move(self):
        watch.owe_line(SEAT, None, {"line": "a run of yours ended"})
        judged, lines = [], orch.switch_lines
        with patch.object(orch, "switch_lines",
                          side_effect=lambda *a, **kw: judged.append(locked()) or lines(*a, **kw)):
            self.assertEqual(self.move("fable"), "")
        self.assertEqual(judged, [True])      # where no other move can change the seat meanwhile
        self.assertEqual(self.respawned, [])          # nothing cut: its lines wait for its prompt
        # ahead of the line it was owed, which the model it moved to answers
        self.assertEqual(self.owed(), ["/model claude-fable-5-1", "/effort xhigh",
                                       "a run of yours ended"])
        self.assertEqual((self.record()["orchestrator"], self.record()["conversation"]),
                         ("fable", OWN))
        self.assertEqual(self.move("opus"), "")    # a later move comes after
        self.assertEqual(self.move("fable"), "")
        first = watch.seat_read(SEAT)["owed_lines"][0]
        for _ in range(2):        # retired by the teller that told it, then by one late to
            watch.owe_line(SEAT, first)
        self.assertEqual(self.owed(), ["/effort xhigh", "/model claude-opus-5-5", "/effort xhigh",
                                       "/model claude-fable-5-1", "/effort xhigh",
                                       "a run of yours ended"])
        self.assertEqual(watch.move_behind.call_count, 3)

    def test_a_move_in_place_refused_by_either_write_leaves_the_seat_to_move_again(self):
        for refusing in ((config, "update_session"), (watch, "owe_line")):
            with patch.object(*refusing, side_effect=OSError("disk full")):
                self.assertIn("disk full", self.move("fable"))
                self.assertIn("disk full", self.move("opus", effort="max"))
            self.assertEqual((self.owed(), self.record()["orchestrator"], self.effort()),
                             ([], "opus", "xhigh"))
        watch.move_behind.assert_not_called()
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.owed(), ["/model claude-fable-5-1", "/effort xhigh"])
        watch.move_behind.assert_called_once_with(SEAT)

    def test_a_move_in_place_keeps_the_account_its_record_holds_then(self):
        config.update_session(SEAT, account="second")   # a recovery since the move read it
        with patch.object(orch, "_switch_plan", return_value=("", "default")):
            self.assertEqual(self.move("fable"), "")
        self.assertEqual((self.record()["orchestrator"], self.record()["account"]),
                         ("fable", "second"))

    def test_a_move_off_a_removed_login_keeps_the_login_a_recovery_put_it_on_meanwhile(self):
        self.cfg["providers"]["anthropic"]["accounts"] = ["first", "second"]
        config.update_session(SEAT, account="pro")    # removed: the move plans one listed
        in_place = orch.switch_in_place

        def recovered(*args, **kwargs):               # before the move's lock is taken
            config.update_session(SEAT, account="second")
            return in_place(*args, **kwargs)
        with patch.object(orch, "_switch_plan", return_value=("", "first")), \
                patch.object(orch, "switch_in_place", side_effect=recovered):
            self.assertEqual(self.move("fable"), "")
        self.assertEqual((self.respawned, self.record()["account"]), ([], "second"))

    def test_an_effort_move_in_place_refused_keeps_a_build_effort_saved_meanwhile(self):
        def saved_then_refused(*_a, **_kw):
            config.change_efforts(SEAT, lambda data: {
                **data["efforts"], "opus": {**data["efforts"]["opus"], "exec_effort": "low"}})
            raise OSError("disk full")
        with patch.object(watch, "owe_line", side_effect=saved_then_refused):
            self.assertIn("disk full", self.move("opus", effort="max"))
        self.assertEqual(self.record()["efforts"]["opus"],
                         {"effort": "xhigh", "exec_effort": "low", "review_effort": "xhigh"})

    def test_a_move_that_fails_leaves_the_model_it_refused_on_its_entrys_efforts(self):
        with patch.object(watch, "owe_line", side_effect=OSError("disk full")):
            self.assertIn("disk full", self.move("fable"))
        self.ended, self.refused = True, "tmux refused"       # a restart that fails
        self.assertIn("tmux refused", self.move("fable"))
        self.assertNotIn("fable", self.record()["efforts"])

        update = config.update_session

        def saved_meanwhile(name, change=None, /, **fields):    # a build effort saved once the
            written = update(name, change, **fields)            # move has written its own
            if change and (written or {}).get("orchestrator") == "fable":
                menu.efforts_saved(self.cfg, name, None, [("fable", "exec_effort", "low")])
            return written
        with patch.object(config, "update_session", side_effect=saved_meanwhile):
            self.assertIn("tmux refused", self.move("fable", effort="max"))
        self.assertEqual(self.record()["efforts"]["fable"],
                         {"effort": "xhigh", "exec_effort": "low", "review_effort": "xhigh"})

    def test_a_move_that_fails_keeps_the_effort_a_seat_holding_none_ran_at(self):
        def entry_lowered_then_refused(*_a, **_kw):
            config.save({**self.cfg, "models": {**self.cfg["models"], "opus": {
                **self.cfg["models"]["opus"], "effort": "low"}}})
            raise OSError("disk full")
        for model, effort in (("opus", "max"), ("fable", None)):
            config.save(self.cfg)
            config.change_efforts(SEAT, lambda data: {"astra": data["efforts"]["astra"]})
            with patch.object(watch, "owe_line", side_effect=entry_lowered_then_refused):
                self.assertIn("disk full", self.move(model, effort=effort))
            self.assertEqual(config.at_efforts(config.load(), self.record())["models"]["opus"]
                             ["effort"], "xhigh")

    def test_a_turn_its_usage_cut_off_goes_on_after_a_move_in_place(self):
        watch.seat_write(SEAT, state="at_prompt", usage_wait={
            "reason": "anthropic out of usage until 2026-10-20 19:20", "until": NOW + 3600,
            "since": NOW - 60, "continue": True})
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.owed(), ["/model claude-fable-5-1", "/effort xhigh",
                                       watch.ACCOUNT_LINE])
        self.assertIsNone(watch.seat_read(SEAT).get("usage_wait"))

    def test_moved_to_another_model_while_ak_asks_how_it_goes_on_it_goes_on(self):
        stuck = f"{turn_end.STUCK} The parser still needs work."
        notify.record(SEAT, "needs", stuck)
        self.move("opus", effort="low")
        self.assertEqual(questions.pending(SEAT), [stuck])      # the same model answers nothing
        with patch.object(watch, "owe_line", side_effect=OSError("disk full")):
            self.assertIn("disk full", self.move("fable"))
        self.assertEqual(questions.pending(SEAT), [stuck])
        self.assertEqual(self.move("fable"), "")
        self.assertEqual((questions.pending(SEAT), self.owed()[-1]), ([], watch.CONTINUE_LINE))
        notify.record(SEAT, "needs", stuck)
        self.ended = True       # its harness gone, the move resumes its conversation
        self.assertEqual(self.move("opus"), "")
        self.assertEqual(questions.pending(SEAT), [])
        self.assertEqual(watch.seat_read(SEAT)["midturn"]["line"], watch.MIDTURN_LINE)

    def test_a_move_in_place_that_cannot_end_its_usage_wait_is_not_made(self):
        # a wait left beside the move's lines is a turn account recovery would continue again
        wait = {"reason": "anthropic out of usage", "since": NOW - 60, "continue": True}
        watch.seat_write(SEAT, state="at_prompt", usage_wait=wait)
        put = watch._seat_put

        def refused(name, data, fields):
            if "usage_wait" in fields:
                raise OSError("disk full")
            return put(name, data, fields)
        with patch.object(watch, "_seat_put", side_effect=refused):
            self.assertIn("disk full", self.move("fable"))
        self.assertEqual((self.record()["orchestrator"], self.owed()), ("opus", []))
        self.assertEqual(watch.seat_read(SEAT)["usage_wait"], wait)

    def test_a_claude_seat_whose_harness_ended_moved_to_another_claude_model_resumes_it(self):
        watch.owe_line(SEAT, None, {"line": "/model claude-sonnet-5-5", "switch": True})
        self.ended = True                 # its pane alone: another window of the seat lives on
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.respawned, [["acme-tui", "fable", OWN]])   # resumed, not opened
        self.assertEqual((self.record()["orchestrator"], self.record()["conversation"]),
                         ("fable", OWN))
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))         # no handover typed
        self.assertEqual(self.owed(), [])     # launched on fable: no move's line is left for it

    def test_moved_to_another_harness_it_opens_fresh_with_the_handover(self):
        self.spoken()
        self.assertEqual(self.move("astra"), "")
        [cmd] = self.respawned
        self.assertEqual(cmd[-2:], ["acme-tui", "astra"])     # after its launch receipt's env
        self.assertEqual(self.record()["orchestrator"], "astra")
        self.assertIn("## Its conversation on opus", self.handover())
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))        # nothing typed

    def test_a_seat_whose_model_left_the_list_opens_on_new_seats_main_with_its_past(self):
        self.seat["exited"] = self.ended = True
        self.spoken()
        for main, back in (("fable", None), ("astra", "fable"), ("astra", None)):
            with self.subTest(main=main, back=back), patch.object(orch, "attach"), \
                    patch.object(orch.usage, "collect", return_value={}):
                config.update_session(SEAT, orchestrator="opus", back_to=back)
                self.mid_turn()
                config.save(self.cfg, {**self.cfg["defaults"], "orchestrator": main})
                config.save(config.remove_model(config.load(), "opus"))
                opens, moves = [back or main, OWN], (main, back) == ("astra", None)
                if moves:       # its past goes to another harness as its owner opens it, by no tick
                    opens = opens[:1]
                    self.assertIn("opening it moves it to",
                                  watch.revive(SEAT, "go on", print, prepare=str))
                orch.resume(config.load(), SEAT)
                self.assertEqual(self.respawned[-1][-1 - len(opens):], ["acme-tui", *opens])
                self.assertEqual(self.record()["orchestrator"], opens[0])
                # and is told to go on with the turn it died in
                self.assertEqual(watch.seat_read(SEAT)["midturn"]["line"],
                                 watch.MOVED_LINE if moves else watch.MIDTURN_LINE)
        self.assertIn("**user:** Fix the api", self.handover())

    def test_a_dead_seat_moved_to_another_harness_goes_on_unless_its_owner_closed_it(self):
        self.seat["exited"] = self.ended = True
        for event, kind, closed, line in (
                ("UserPromptSubmit", "", False, watch.MOVED_LINE),
                ("Notification", "permission_prompt", False, watch.MOVED_LINE),
                ("Stop", "", False, watch.HELD_LINE.format("shell")),
                ("UserPromptSubmit", "", True, None), ("Stop", "", True, None)):
            with self.subTest(event=event, closed=closed):
                config.update_session(SEAT, orchestrator="opus", conversation=OWN)
                watch.seat_write(SEAT, state="at_prompt", midturn=None)
                config.record_hook_fact(SEAT, {
                    "session": SEAT, "event": event, "at": time.time(), "kind": kind, "text": "",
                    **({"holds": ["shell"]} if event == "Stop" else {})})
                if closed:
                    orch.mark_owner_closed(SEAT)
                self.assertEqual(self.move("astra"), "")
                self.assertEqual((watch.seat_read(SEAT).get("midturn") or {}).get("line"), line)

    def test_a_conversation_cleared_before_left_kept_logins_is_read_after_a_provider_move(self):
        config.update_session(SEAT, account="work",      # as /clear kept it, with no login
                              left=[{"harness": "claude", "conversation": "cleared"}])
        path = claude.transcript_path(self.record(), "cleared")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"type": "user", "timestamp": "2026-11-05T10:00:00Z",
                                    "message": {"role": "user", "content": "Email a receipt"}})
                        + "\n")
        with patch.object(orch, "_switch_plan", return_value=("", "night")):
            self.assertEqual(self.move("astra"), "")
        self.assertEqual(self.record()["account"], "night")
        self.assertIn("Email a receipt", [message["text"] for seat in notify.conversations_of(SEAT)
                                          for message in notify.owner_messages(SEAT, seat)])

    def test_a_seat_moved_onto_a_conversation_not_named_yet_is_checked_on_the_one_it_left(self):
        # a fresh OpenCode seat names its conversation at its first prompt
        path = claude.transcript_path(self.record(), OWN)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"type": "user", "timestamp": "2026-11-05T10:00:00Z",
                                    "message": {"role": "user", "content": "Email a receipt"}})
                        + "\n")
        self.assertEqual(self.move("mimo"), "")
        read = []

        def turn(_cfg, _model, _ask, workspace, out, **_kw):
            read.append((workspace / "owner/1.md").read_text())
            out.mkdir(parents=True)
            (out / hand_in.FILE).write_text(json.dumps({"kind": "turn", "role": "reviewer-scratch"})
                                            + "\n" + json.dumps({"kind": "done"}) + "\n")
        with patch.object(done_check, "checkers", return_value=[["opus"]]), \
                patch.object(done_check.asks, "listed", return_value=[]), \
                patch.object(worker, "turn", side_effect=turn):
            self.assertEqual(done_check.check(SEAT, self.record())[0], 0)
        self.assertEqual(read, ["Email a receipt"])

    def test_a_conversation_its_harness_cannot_resume_opens_fresh_with_the_handover(self):
        config.update_session(SEAT, id_source=None)     # nothing the launcher handed out
        self.spoken()
        self.ended = True
        self.assertEqual(self.move("fable"), "")
        [cmd] = self.respawned
        self.assertEqual((cmd[:2], cmd[-1]), (["acme-tui", "fable"], "new"))
        self.assertNotEqual(cmd[2], OWN)
        self.assertIn("## Its conversation on opus", self.handover())

    def mid_turn(self):
        watch.seat_write(SEAT, state="at_prompt")     # its last reading, a prompt behind
        config.record_hook_fact(SEAT, {"session": SEAT, "event": "UserPromptSubmit",
                                       "at": time.time(), "kind": "", "text": ""})

    def test_a_running_seat_moved_mid_turn_goes_on_with_its_turn(self):
        self.mid_turn()
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.respawned, [])          # nothing cut: its lines wait for its prompt
        self.assertEqual(self.owed(), ["/model claude-fable-5-1", "/effort xhigh"])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_a_seat_restarted_mid_turn_is_told_to_go_on(self):
        self.mid_turn()
        self.ended = True
        with patch.object(watch, "time", Stopped(time.sleep)):
            self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.respawned, [["acme-tui", "fable", OWN]])
        self.assertEqual(watch.seat_read(SEAT)["midturn"],
                         {"boot": watch.boot_id(), "at": NOW, "back": NOW,
                          "line": watch.MIDTURN_LINE, "launched": True})

    def test_a_seat_its_usage_cut_off_mid_turn_is_told_to_go_on(self):
        # a seat out of usage moved to another model: the turn the refusal ended goes on
        watch.seat_write(SEAT, state="at_prompt", usage_wait={
            "reason": "anthropic out of usage until 2026-10-20 19:20", "until": NOW + 3600,
            "since": NOW - 60, "continue": True})
        self.ended = True
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.respawned, [["acme-tui", "fable", OWN]])
        self.assertEqual(watch.seat_read(SEAT)["midturn"]["line"], watch.MIDTURN_LINE)
        self.assertIsNone(watch.seat_read(SEAT).get("usage_wait"))

    def test_a_seat_with_a_draft_up_moves_and_carries_the_draft_on(self):
        watch.seat_write(SEAT, state="at_prompt")     # its last reading, from before the draft
        self.pane = capture("claude-draft-pane.txt")
        carried = []

        def carry(_seat, harness, pane, to, _cfg):
            # the seat's lock, held from here over the respawn: no tick hands the text back between
            carried.append((harness, pane, to, list(self.respawned), locked()))
            return True
        with patch.object(watch, "carry_draft", side_effect=carry):
            self.assertEqual(self.move("astra"), "")
            self.assertEqual(carried, [("claude", self.pane, "codex", [], True)])   # before it
            self.assertEqual(len(self.respawned), 1)
            self.pane = ""                       # a pane showing nothing has no text to keep
            self.assertEqual(self.move("opus"), "")
            self.pane = capture("claude-draft-while-working-pane.txt")    # typed mid-turn
            self.assertEqual(self.move("astra"), "")
        self.assertEqual(carried[1:], [("claude", self.pane, "codex", self.respawned[:2], True)])
        self.assertEqual(len(self.respawned), 3)
        self.assertFalse(locked())

    def test_text_that_cannot_be_kept_refuses_the_move_and_leaves_it_as_it_was(self):
        self.pane = capture("claude-draft-pane.txt")
        before = self.record()
        with patch.object(watch, "carry_draft", return_value=False):
            note = self.move("astra")
        self.assertIn(SEAT, note)
        self.assertNotIn("\n", note)
        self.assertEqual((self.respawned, self.record()), ([], before))

    def test_a_question_over_its_field_refuses_the_move_and_says_to_answer_it(self):
        self.pane = capture("claude-question-pane.txt")
        self.assertEqual(self.move("astra"), f"{SEAT} stays on opus: answer its question first")
        self.assertEqual(self.respawned, [])

    def test_a_side_chat_open_in_it_keeps_a_seat_s_program_running(self):
        before = self.record()
        with patch.object(harness.Harness, "side_chat_open", return_value=True):
            self.assertEqual(self.move("astra"), f"{SEAT} stays on opus: close its side chat first, then wait a minute")
        self.assertEqual((self.respawned, self.record()), ([], before))
        self.assertEqual(self.move("astra"), "")

    def test_out_of_usage_it_moves_on_past_a_side_chat_and_back_only_without_one(self):
        config.update_session(SEAT, continue_with={"orchestrator": ["astra"]})
        with patch.object(harness.Harness, "side_chat_open", return_value=True) as side, \
                patch.object(orch, "launch") as launch, \
                patch.object(watch.usage, "collect", return_value={}), \
                patch.object(watch.usage, "read_since", return_value=True), \
                patch.object(watch, "between_turns", return_value=True):
            moves = lambda waiting: watch.restart_elsewhere(self.cfg, SEAT, print, waiting)
            self.assertTrue(moves(True))
            self.assertEqual(self.record()["orchestrator"], "astra")
            config.update_session(SEAT, auto_moved_at=1)    # long ago
            self.assertFalse(moves(None))
            side.return_value = False
            self.assertTrue(moves(None))
            self.assertEqual((self.record()["orchestrator"], launch.call_count), ("opus", 2))

    def test_a_side_chat_on_its_pane_keeps_a_codex_seat_running_without_its_server(self):
        config.update_session(SEAT, orchestrator="astra")
        covered, self.pane = capture("codex-covered-pane.txt"), capture("codex-prompt-pane.txt")
        before = self.record()
        for screens in [covered], [self.pane, covered], [None, covered]:    # opened since its first look, or that one failed
            with patch.object(harness.Harness, "side_chat_open", return_value=None), \
                    patch.object(watch, "screen_of", side_effect=screens):
                self.assertEqual(self.move("opus"), f"{SEAT} stays on astra: close its side chat first")
            self.assertEqual((self.respawned, self.record()), ([], before))
        self.assertEqual(self.move("opus"), "")

    def test_a_side_chat_check_reads_models_added_while_confirming(self):
        config.update_session(SEAT, orchestrator="astra")

        def confirm(_kept):
            luna = {**self.cfg["models"]["astra"], "model": "gpt-5.6-luna"}
            config.save({**self.cfg, "models": {**self.cfg["models"], "luna": luna}})
            config.update_session(SEAT, orchestrator="luna")
            self.pane = capture("codex-covered-pane.txt")
            return True

        with look.one_look(), patch.object(harness.Harness, "side_chat_open", return_value=None):
            orch.loaded()   # primes the pass with pre-confirmation config
            note = orch.switch_orchestrator(self.cfg, SEAT, "opus", providers={}, asked=confirm)
        self.assertEqual(note, f"{SEAT} stays on luna: close its side chat first")
        self.assertEqual((self.respawned, self.record()["orchestrator"]), ([], "luna"))

    def test_a_side_chat_on_its_pane_keeps_a_seat_whose_model_left_config(self):
        config.update_session(SEAT, orchestrator="gone-codex")
        self.pane = capture("codex-covered-pane.txt")
        before = self.record()
        with patch.object(watch, "pinned", return_value={**self.seat, "pane": "%7", "pid": 42}), \
                patch.object(orch, "pane_harness", return_value="codex"), \
                patch.object(harness.Harness, "side_chat_open", return_value=None):
            self.assertEqual(self.move("opus"), f"{SEAT} stays on gone-codex: close its side chat first")
        self.assertEqual((self.respawned, self.record()), ([], before))

    def test_a_side_chat_on_its_pane_follows_the_running_harness_when_config_edits_its_model(self):
        config.update_session(SEAT, orchestrator="astra")
        self.pane = capture("codex-covered-pane.txt")
        before = self.record()

        def confirm(_kept):
            edited = {**self.cfg["models"]["astra"], "harness": "opencode", "model": "openai/gpt-6-astra"}
            config.save({**self.cfg, "models": {**self.cfg["models"], "astra": edited}})
            return True

        with patch.object(watch, "pinned", return_value={**self.seat, "pane": "%7", "pid": 42}), \
                patch.object(orch, "pane_harness", return_value="codex"), \
                patch.object(harness.Harness, "side_chat_open", return_value=None):
            note = orch.switch_orchestrator(self.cfg, SEAT, "opus", providers={}, asked=confirm)
        self.assertEqual(note, f"{SEAT} stays on astra: close its side chat first")
        self.assertEqual((self.respawned, self.record()), ([], before))

    def test_a_launch_that_fails_leaves_the_record_as_it_was(self):
        self.refused = "tmux refused; the old pane is still running"
        self.ended = True
        self.assertIn("tmux refused", self.move("fable"))
        self.assertEqual((self.record()["orchestrator"], self.record()["conversation"]),
                         ("opus", OWN))
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_a_question_kept_back_for_its_turns_end_is_asked_on_the_moves_look(self):
        watch.keep(SEAT, "Should acme keep both schema versions?")
        self.refused = "tmux refused; the old pane is still running"   # the look, under its lock
        self.assertIn("tmux refused", self.move("astra"))
        self.assertEqual(notify.last(SEAT)["text"], "Should acme keep both schema versions?")

    def ends_on(self, entry, at):
        """The seat's conversation's last answer: that entry's model, at `at`, as Claude Code
        writes an answer."""
        record = self.record()
        written = claude.transcript_path(record, record["conversation"])
        written.parent.mkdir(parents=True, exist_ok=True)
        with written.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant",
                                 "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                                 "message": {"model": self.cfg["models"][entry]["model"]}}) + "\n")

    def looked(self):
        """Its orchestrator once a look has followed what it last answered."""
        watch.follow_model(self.cfg, SEAT)
        return self.record()["orchestrator"]

    def test_the_old_models_last_answer_does_not_undo_a_move(self):
        self.ends_on("opus", NOW - 60)           # a seat launched before launches were marked
        self.assertEqual(self.looked(), "opus")
        self.ended = True
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.looked(), "fable")
        self.ends_on("fable", NOW + 60)
        self.assertEqual(self.looked(), "fable")

    def test_an_answer_the_old_harness_writes_as_it_goes_does_not_undo_it(self):
        self.ended = True
        start, clock = orch._start_harness, Ticking(time.sleep)
        with patch.object(orch, "time", clock), patch.object(
                orch, "_start_harness",
                side_effect=lambda *args, **kw: self.ends_on("opus", clock.time())
                or start(*args, **kw)):
            self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.looked(), "fable")

    def test_a_look_while_the_new_harness_comes_up_waits_for_it(self):
        self.ends_on("opus", NOW - 60)
        self.ended = True
        seen, start = [], orch._start_harness

        def look():
            with watch.announcing(SEAT):
                seen.append(self.looked())
        meanwhile = threading.Thread(target=look)

        def starting(*args, **kw):
            meanwhile.start()
            meanwhile.join(0.5)                  # held off: it looks once the move is done
            start(*args, **kw)
        with patch.object(orch, "_start_harness", side_effect=starting):
            self.assertEqual(self.move("fable"), "")
        meanwhile.join()
        self.assertEqual((seen, self.record()["orchestrator"]), (["fable"], "fable"))

    def test_only_an_answer_after_a_move_in_place_went_in_is_followed(self):
        self.ends_on("opus", NOW - 60)
        self.assertEqual(self.move("fable"), "")
        self.ends_on("opus", NOW - 30)           # its turn went on while the lines were owed
        self.assertEqual(self.looked(), "fable")
        self.assertIsNone(watch.news_owed(SEAT, [], read=False))   # a move's lines tell it nothing
        with patch.object(watch, "time", Stopped(time.sleep)), \
                patch.object(watch, "type_at_prompt", return_value=True):
            watch.tell_owed(SEAT, lambda _: None)        # both go in at its prompt, at NOW
        self.assertEqual(self.owed(), [])
        self.assertEqual(self.looked(), "fable")
        self.ends_on("opus", NOW + 60)           # its harness refused them
        self.assertEqual(self.looked(), "opus")

    def test_back_to_the_old_model_inside_the_seat_after_a_move_is_followed(self):
        self.ends_on("opus", NOW - 60)
        self.ended = True
        self.assertEqual(self.move("fable"), "")
        self.ends_on("opus", NOW + 60)           # `/model` back to opus before fable answered
        self.assertEqual(self.looked(), "opus")

if __name__ == "__main__":
    unittest.main()
