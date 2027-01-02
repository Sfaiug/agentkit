"""Text the owner left standing in a seat never keeps ak's line out of it: ak's editor sets the
text aside and puts the line in its place, the line's Enter sends it alone, and the editor gives
the text back into the composer that Enter emptied (19 Oct 2026).  Whatever of that went missing
is the line's mark's pass, read off the editor, which reads the composer itself: the screen draws
what the editor put there late.  Offline: fixtures.editor_seat; the tick is the give-back pass,
then the wait pass.
"""

from contextlib import contextmanager
import unittest
from unittest.mock import patch

from fixtures.editor_seat import PANE, EditorSeat
from fixtures.seats import LINE, NOW, REPO
from agentkit import aside_editor, config, notify, orch, watch

DRAFT = "and add these posts"
DOCS = "The docs finished."
PASTE = "[Pasted Content 1190 chars]"      # what Muse hands its editor, and sends alone after
GROK_PASTE = "[Pasted: 40 lines]"           # what Grok's editor never takes
ANSWER = "  /btw why?\n\n    Yes.\n\n  c to copy · f to fork · esc to close\n"
FIXTURES = REPO / "tests/fixtures"


def kept(state, held=DRAFT, line=LINE):
    """The buffers holding the record ak's editor keeps for that line."""
    return {aside_editor.kept(PANE): aside_editor.pack(state, line.encode(), held.encode())}


class LinePastOwnersText(EditorSeat):
    def setUp(self):
        super().setUp()
        self.untouched(watch.DRAFT_STILL)
        self.show(DRAFT)
        self.wait_line()

    def tick(self):
        watch.drafts_back(self.cfg)
        super().tick()

    def typed_line(self, text=DOCS):
        return watch.type_at_prompt(self.seat, text, lambda _: None, cfg=self.cfg)

    def undrawn(self):
        """A seat whose screen draws what ak's editor hands its composer only long after."""
        press = self.press

        def late(key, pane=PANE):
            press(key, pane)
            if key == "C-g":
                self.late = 99
        return patch.object(self, "press", side_effect=late)

    def test_text_left_standing_is_set_aside_for_the_line_and_comes_back(self):
        self.deaf = True
        self.tick()
        # an editor that never answers gets no Enter, and leaves no line written as typed
        self.assertEqual((self.keys, self.composer, self.receipts(), self.told()),
                         (["C-g"], DRAFT, [], False))
        self.deaf = False
        self.tick()
        self.assertEqual((self.keys[1:], self.typed, self.sent, self.composer, self.opened),
                         (["C-g", "Enter", "C-g"], [], [LINE], DRAFT, []))
        self.assertEqual((self.buffers, len(self.receipts()), self.told()),
                         (kept(aside_editor.GIVEN), 1, True))
        # text given back, drawn late, is the editor's to read for the next line too
        self.late = 99
        self.assertTrue(self.typed_line())
        self.assertEqual((self.typed, self.sent, self.composer), ([], [LINE, DOCS], DRAFT))

    def test_a_side_question_s_answer_makes_way_for_the_line(self):
        """Closed for a line that goes in alone: none where its seat is paused or asks, or its owner is there."""
        self.show("")
        with patch.object(watch, "pane_text", side_effect=lambda *_: self.read() if self.keys else ANSWER):
            for paused, early, asks, keys in (True, 0, 0, []), (False, 1, 0, []), (False, 0, 1, []), (False, 0, 0, ["Space", "Enter"]):
                config.set_seat_paused(self.seat["name"], paused)
                self.untouched(watch.DRAFT_STILL - early)
                with patch.object(watch, "asking", return_value=bool(asks)):
                    self.assertFalse(asks and watch.type_into(self.seat, LINE, print))
                    self.tick()
                self.assertEqual(self.keys[:2], keys)
        self.assertEqual((self.sent[0], self.told()), (LINE, True))

    def test_only_an_answer_written_whole_is_closed(self):
        """The hints as Claude Code 2.1.358 draws them: under an API error, wrapped, being written."""
        for hints, whole in (("c to copy · esc to close", True),
                             ("tab to browse · c to copy · x to clear history ·\n  esc to close", True),
                             ("↑/↓ to scroll · tab to browse · c to copy · f to\n  fork · "
                              "x to clear history · esc to close", True),
                             ("esc to close", False),
                             ("tab to browse · x to clear history · esc to close", False)):
            with self.subTest(hints):
                self.assertEqual(bool(watch._beside("claude", f"  /btw why?\n\n    Yes.\n\n  {hints}\n")), whole)

    def test_what_came_up_while_the_line_waited_for_the_lock_takes_no_key(self):
        # the composer empty, holding the owner's text, and the answer in its place
        real, drawn = notify.session_lock, {"": self.base, DRAFT: self.pane, ANSWER: ANSWER}
        for before, after, send in ((ANSWER, DRAFT, lambda: watch.type_into(self.seat, LINE, print)),
                                    ("", ANSWER, self.typed_line)):
            @contextmanager
            def waited(*args, **kwargs):
                with real(*args, **kwargs) as held:
                    self.pane = drawn[after]
                    yield held
            with self.subTest(after), patch.object(notify, "session_lock", waited):
                self.untouched(0)
                self.show("")
                self.pane = drawn[before]
                self.assertFalse(send())
                self.assertEqual((self.keys, self.typed), ([], []))

    def test_an_open_answer_keeps_no_seat_from_the_usage_that_is_back(self):
        """It closes as for any line, and the seat goes on: its owner is asked to clear no screen
        but one ak cannot.  What came up while the look waited for the lock leaves it standing."""
        press, seat, real, came = self.press, self.seat["name"], notify.session_lock, []

        @contextmanager
        def waited(*args, **kwargs):
            with real(*args, **kwargs) as held:
                [up() for up in came]
                yield held
        config.record_hook_fact(seat, {"event": "StopFailure", "at": NOW - 300})
        spent = {"since": NOW - 600, "continue": True, "until": NOW - 1, "reason": "spent"}
        watch.seat_write(seat, state="at_prompt", usage_wait=spent)
        self.show(""), setattr(self, "pane", ANSWER)
        with patch.object(self, "press", side_effect=lambda *key: (press(*key), setattr(self, "pane", self.base))), \
                patch.object(watch.usage, "collect", return_value={"anthropic": {"meters": [], "resets": 0}}), \
                patch.object(watch, "_resume_on") as resumed, patch.object(watch, "_announce_health"), \
                patch.object(notify, "session_lock", waited):
            def settled():
                watch.usage_waits(self.cfg, watch.load_state(), lambda _: None)
                return resumed.call_count, self.keys, watch.seat_read(seat).get("usage_wait")
            self.untouched(watch.DRAFT_STILL - 1)
            self.assertEqual(settled(), (0, [], spent))
            self.untouched(watch.DRAFT_STILL)
            for up, over in ((lambda: setattr(self, "unread", True), lambda: setattr(self, "unread", False)),
                             (lambda: config.set_seat_paused(seat, True), lambda: config.set_seat_paused(seat, False)),
                             (lambda: config.record_hook_fact(seat, {"event": "PermissionRequest", "at": NOW}),
                              lambda: config.record_hook_fact(seat, {"event": "StopFailure", "at": NOW}))):
                came[:] = [up]
                self.assertEqual(settled(), (0, [], spent))
                came.clear(), over()
            self.launched = False       # opened without ak's editor
            self.assertIs(settled()[2]["field_deferred"], True)
            self.launched = True
            watch.seat_write(seat, usage_wait=spent)
            self.assertEqual(settled(), (1, ["Space"], None))

    def test_an_open_answer_keeps_no_refusal_from_being_booked(self):
        """No login takes the seat's own model, and one takes a model it continues with."""
        seat, self.cfg["offered"] = self.seat["name"], ["opus", "sonnet"]
        self.cfg["models"]["sonnet"] = {**self.cfg["models"]["opus"], "model": "claude-sonnet-4-6"}
        self.cfg["providers"]["anthropic"] = {"mode": "subscription", "accounts": ["default", "second"]}
        config.save(self.cfg)
        config.update_session(seat, account="default", continue_with={"orchestrator": ["sonnet"]})
        words = "You hit your limit · resets 9pm"
        config.record_hook_fact(seat, {"event": "StopFailure", "at": NOW - 10, "text": words})
        watch.seat_write(seat, state="at_prompt")
        self.show(""), setattr(self, "pane", ANSWER), self.untouched(1)
        full = {"name": "opus", "scope": ["opus"], "used": 100, "resets_at": NOW + 3600}
        with patch.object(watch.usage, "collect", return_value={"anthropic": {"accounts": {
                "default": {"meters": [], "resets": 0}, "second": {"meters": [full], "resets": 0}}}}), \
                patch.object(orch.harness_plugin("claude"), "seat_auth", return_value=(True, "")), \
                patch.object(watch, "_continue_in_place", return_value=False), \
                patch.object(watch, "_turn_failure", return_value=(words, watch.SPENT, "continue")), \
                patch.object(watch.usage, "mark_exhausted", return_value=NOW + 3600) as marked:
            watch.seat_account(self.cfg, self.seat, "claude", "anthropic", self.pane, False, lambda _: None)
        marked.assert_called_once()
        self.assertEqual((self.keys, watch.seat_read(seat)["usage_wait"]["until"]), ([], NOW + 3600))

    def test_an_open_answer_makes_no_card_of_a_parked_run(self):
        """The seat's own chat hears it once its owner is done, whichever pane they select: a card
        says it only where ak cannot close that answer."""
        self.show(""), setattr(self, "pane", ANSWER), self.untouched(1)
        self.selected = "%9"
        with patch.object(orch, "launch_pane", return_value=PANE), patch.object(
                watch, "pane_text", side_effect=lambda seat: ANSWER if seat.get("pane") == PANE else "$ \n"), \
                patch.object(notify, "shaped", return_value=0) as card:
            for self.launched in (True, False):
                told = watch.tell_parked("20260101-0900-api", "review", self.seat["name"], lambda _: None, {})
                self.assertEqual((told, card.called), (not self.launched, not self.launched))

    def test_text_comes_back_at_once_though_the_line_s_enter_was_the_last_key_its_terminal_took(self):
        press = self.press

        def taken(key, pane=PANE):      # a terminal marks the keys it takes, ak's as the owner's
            press(key, pane)
            self.untouched(0)
        with patch.object(self, "press", side_effect=taken):
            self.tick()
        self.assertEqual((self.keys, self.sent, self.composer, self.told()),
                         (["C-g", "Enter", "C-g"], [LINE], DRAFT, True))

    def test_text_comes_back_on_a_later_pass_once_a_slow_screen_draws_the_emptied_composer(self):
        press = self.press

        def taken(key, pane=PANE):
            press(key, pane)
            self.untouched(0)
            if key == "Enter":          # its screen still shows the line it sent
                self.draw(LINE)
                self.late = 99
        with patch.object(self, "press", side_effect=taken):
            self.tick()
            self.assertEqual((self.sent, self.composer, self.told()), ([LINE], "", False))
            self.show("")
            self.tick()
        self.assertEqual((self.composer, self.told()), (DRAFT, True))

    def test_a_line_its_enter_left_unsent_goes_first_and_its_text_comes_back_after(self):
        with patch.object(watch, "_send_enter", return_value=False):
            self.tick()
        self.assertEqual((self.sent, self.composer, self.buffers, self.told()),
                         ([], LINE, kept(aside_editor.ASIDE), False))
        # never set aside as the owner's for another line of ak's
        self.assertFalse(self.typed_line())
        self.assertEqual((self.composer, self.buffers), (LINE, kept(aside_editor.ASIDE)))
        self.tick()                     # the mark's pass: its Enter
        self.assertEqual((self.sent, self.told()), ([LINE], False))
        self.tick()                     # the text back into the composer it emptied
        self.assertEqual((self.sent, self.composer, self.told()), ([LINE], DRAFT, True))

    def test_a_line_its_enter_left_unsent_gets_it_in_its_pane_while_the_owner_selects_another(self):
        marks = []
        with patch.object(watch, "_send_enter", return_value=False):
            self.assertFalse(watch.type_at_prompt(self.seat, LINE, lambda _: None, cfg=self.cfg,
                                                  receipt=marks.append))
        self.assertEqual((self.composer, marks[0]["pane"]), (LINE, PANE))
        self.selected = "%9"            # another pane, another process
        watch.type_at_prompt(self.seat, LINE, lambda _: None, cfg=self.cfg, typed=marks[0])
        self.assertEqual(self.sent, [LINE])

    def test_a_line_the_screen_never_drew_is_told_by_its_editor_never_by_that_screen(self):
        self.buffers.update(kept(aside_editor.GIVEN))   # given back, its screen still empty
        self.show("")
        self.composer, self.late = DRAFT, 99
        with self.undrawn():
            self.tick()
            self.assertEqual((self.keys, self.sent, self.told()), (["C-g"], [], False))
            self.tick()                 # the editor finds the line still there: its Enter
        self.assertEqual((self.keys.count("Enter"), self.sent, self.told()), (1, [LINE], False))
        self.tick()
        self.assertEqual((self.sent, self.composer, self.told()), ([LINE], DRAFT, True))

    def test_text_never_comes_back_into_a_question_the_line_s_turn_put_up(self):
        question = (FIXTURES / "claude-question-pane.txt").read_text()
        enter = watch._send_enter

        def asked(session, log, **kw):
            sent = enter(session, log, **kw)
            self.pane = question
            return sent
        with patch.object(watch, "_send_enter", side_effect=asked):
            self.tick()
            self.tick()
        self.assertEqual((self.keys, self.sent, self.composer, self.told()),
                         (["C-g", "Enter"], [LINE], "", False))
        self.show("")                   # answered, and its turn on
        self.tick()
        self.assertEqual((self.composer, self.told()), (DRAFT, True))

    def test_a_line_the_owner_edited_is_theirs_and_no_other_line_sets_it_aside(self):
        with patch.object(watch, "_send_enter", return_value=False):
            self.tick()
        edited = f"{LINE} and the docs"
        self.show(edited)
        self.assertFalse(self.typed_line())
        self.tick()
        self.assertEqual((self.composer, self.buffers, self.sent, self.told()),
                         (edited, kept(aside_editor.ASIDE), [], False))
        self.press("Enter")             # the owner sends it
        self.tick()
        self.assertEqual((self.sent, self.composer, self.told()), ([edited], DRAFT, True))
        self.assertTrue(self.typed_line())
        self.assertEqual((self.sent, self.composer), ([edited, DOCS], DRAFT))

    def test_text_given_back_waits_for_input_the_line_s_enter_left_unread(self):
        press = self.press

        def typing(key, pane=PANE):
            press(key, pane)
            self.unread = self.unread or key == "Enter"
        with patch.object(self, "press", side_effect=typing):
            self.tick()
        self.assertEqual((self.keys, self.sent, self.composer, self.told()),
                         (["C-g", "Enter"], [LINE], "", False))
        self.unread = False
        self.tick()
        self.assertEqual((self.composer, self.told()), (DRAFT, True))

    def test_text_too_tall_to_read_or_typed_mid_turn_stays(self):
        tall = "\n".join(f"pasted row {n} of a long paste" for n in range(1, 61))
        self.show(tall)
        self.assertIsNone(watch.composer_draft("claude", self.pane))
        self.assertFalse(self.typed_line())
        # a composer scrolled past its rows shows only the end of what it holds
        self.pane = (FIXTURES / "antigravity-tall-line-pane.txt").read_text()
        with patch.object(watch, "seat_model", return_value=("antigravity", "acme")):
            self.assertFalse(self.typed_line())
        self.pane = (FIXTURES / "claude-draft-while-working-pane.txt").read_text()
        self.assertFalse(self.typed_line())
        # a turn that starts as the step reads its screen
        self.show(DRAFT)
        step = watch._editor_read

        def started(*args, **kwargs):
            self.pane = (FIXTURES / "claude-draft-while-working-pane.txt").read_text()
            return step(*args, **kwargs)
        with patch.object(watch, "_editor_read", side_effect=started):
            self.assertFalse(self.typed_line())
        self.assertEqual((self.keys, self.typed), ([], []))

    def test_a_muse_draft_is_set_aside_for_the_line_and_comes_back_into_its_placeholder(self):
        self.on_muse()
        self.show(DRAFT)
        self.tick()
        self.assertEqual((self.keys, self.sent, self.composer, self.told()),
                         (["C-g", "Enter", "C-g"], [LINE], DRAFT, True))

    def test_a_muse_draft_that_may_hold_a_paste_holds_the_line_back(self):
        self.on_muse()
        # its top above the capture itself
        tall = watch.pane_tail((FIXTURES / "muse-tall-line-pane.txt").read_text())

        def held(composer):
            """The composer holding that, or drawn as the tall draft, takes no key."""
            for draw in (lambda: self.show(composer), lambda: setattr(self, "pane", tall)):
                keys = list(self.keys)
                draw()
                self.tick()
                self.assertEqual((self.keys, self.told()), (keys, False))
        held(f"{DRAFT} {PASTE}")        # for a new line
        self.show(DRAFT)                # and a paste taken after its last read, before its key
        with patch.object(watch, "kept_asked_first",
                          side_effect=lambda *_a, **_kw: self.show(f"{DRAFT} {PASTE}")):
            self.tick()
        self.assertEqual((self.keys, self.told()), ([], False))
        self.show(DRAFT)
        with patch.object(watch, "_send_enter", return_value=False):
            self.tick()
        self.assertEqual((self.keys, self.composer), (["C-g"], LINE))
        held(f"{LINE} {PASTE}")         # for the pending line's pass

    def test_a_grok_draft_holding_a_paste_chip_holds_the_line_back(self):
        # Grok's editor never takes such a draft, saying so in its transcript
        self.cfg["models"]["opus"]["harness"] = "grokbuild"
        config.save(self.cfg)
        draft = (FIXTURES / "grok-draft-pane.txt").read_text()
        self.pane = draft.replace("hello draft text", f"and {GROK_PASTE}  ")
        self.tick()
        self.assertEqual((self.keys, self.told()), ([], False))
        # one with none gets the palette's key, which no palette drawn here takes further, a
        # slash command and a rule quoted in its transcript no dropdown
        self.pane = f"    ❯ /model\n  ────────────\n{draft}"
        self.tick()
        self.assertEqual((self.keys, self.told()), (["C-p"], False))

    def test_a_picker_the_owner_opens_over_their_text_as_the_step_reads_it_takes_no_step(self):
        # its highlighted row reads as typed text, and Enter under it picks a row
        step = watch._editor_read
        self.buffers.update(kept(aside_editor.GIVEN))  # text given back: Muse's picker shows none
        for harness, draft, picker in (
                ("codex", "codex-draft-pane.txt", "codex-model-picker-pane.txt"),
                ("antigravity", "antigravity-draft-pane.txt", "antigravity-chooser-pane.txt"),
                ("muse", "muse-draft-pane.txt", "muse-model-picker-pane.txt"),
                ("grokbuild", "grok-draft-pane.txt", "grokbuild-slash-pane.txt")):
            draft = (FIXTURES / draft).read_text()

            def opened(*args, **kwargs):
                self.pane = (FIXTURES / picker).read_text()
                try:
                    return step(*args, **kwargs)
                finally:
                    self.pane = draft
            self.pane = draft
            with self.subTest(harness=harness), patch.object(
                    watch, "seat_model", return_value=(harness, "acme")), patch.object(
                    watch, "_editor_read", side_effect=opened):
                self.assertFalse(self.typed_line())
        self.assertEqual((self.keys, self.typed), ([], []))


if __name__ == "__main__":
    unittest.main()
