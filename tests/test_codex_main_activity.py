"""A stopped Codex seat trusts verified main-thread activity over a conflicting busy indicator."""
import json
import os
import unittest
from unittest.mock import patch

from test_codex_client_deadline import LocalPeer, frame, unframe
from test_codex_live_questions import COMPOSER, PANES, QUEUED
from test_codex_main_target import FreshStart
from test_codex_seat_states import REPO, tail
from agentkit import config, harness, terminal, watch
from agentkit.harness import codex

SEAT = {"name": "acme", "legacy": False}

NARROW_OVERLAY = "\n".join([
    "\x1b[2m• \x1b[0mChecking the local config",
    "\x1b[2m◦ Working (2s • \x1b[0;1mesc\x1b[0;2m to interrupt)\x1b[0m",
    "\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m",
    "  \x1b[1m?\x1b[0m for shortcuts",
]) + "\n"

WIDE_SPLIT = "\n".join([
    "  \x1b[2m• Main finished the refactor.          \x1b[0m│ \x1b[2m• Checking an unrelated question\x1b[0m",
    "  \x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything           \x1b[0m│ \x1b[2m◦ Working (4s • \x1b[0;1mesc\x1b[0;2m to interrupt)\x1b[0m",
    "    GPT-6-Luna low · /home/acme/app     │ \x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m",
    "    \x1b[1m?\x1b[0m for shortcuts                     │   side · \x1b[1m?\x1b[0m for shortcuts",
]) + "\n"

MAIN_WITH_BAR = "\n".join([
    "  \x1b[2m• Comparing options:\x1b[0m",
    "  Name │ Status",
    "  api  │ ready",
    "\x1b[2m◦ Working (5s • \x1b[0;1mesc\x1b[0;2m to interrupt)\x1b[0m",
    "\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m",
    "  GPT-6-Luna low · /home/acme/app",
]) + "\n"


class CodexMainActivity(LocalPeer, FreshStart):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(watch.time, "monotonic", side_effect=lambda: self.now))
        self.hook("Stop", at=9990.0)

    def hook(self, event, *, at=9990.0, **extra):
        config.hook_facts_path("acme").write_text(json.dumps({
            "session": "acme", "event": event, "at": at, **extra}))

    def serve_thread(self, status="idle", flags=(), **changes):
        sock = self.serve(self.listener)
        reply = {"id": "main", "ephemeral": False, "path": str(self.path),
                 "status": {"type": status, **({"activeFlags": flags} if status == "active" else {})}, **changes}
        self.chunks.append(frame({"id": 2, "result": {"thread": reply}}))
        return sock

    def observe(self, pane, *, now=10000.0):
        live = watch.live_state(SEAT, "codex", pane=pane, cfg=self.cfg, now=now)
        decision = watch.session_state(
            "acme", now=now, session=SEAT, cfg=self.cfg, records=[], live=live,
            harness="codex", auth_out={}, gh_out=None, token_out={}, stalls={}, mine=[])
        return live, decision

    def test_idle_main_overrules_side_spinner_without_authorizing_keys(self):
        approved = tail("approved")
        self.assertEqual(watch.composer_draft("codex", approved), "")
        self.assertEqual(watch.composer_draft("codex", NARROW_OVERLAY), "")
        # classify stays pure: no server call, screen rule still wins there.
        with patch.object(harness.Harness, "main_activity") as activity:
            pure = watch.classify("codex", approved, watch.hook_facts("acme"), None, {}, 10000.0)
        self.assertEqual((pure["state"], pure["authority"], pure["rule"]),
                         ("working", "screen", "working.interrupt"))
        activity.assert_not_called()

        for label, pane in (("approved", approved), ("narrow-overlay", NARROW_OVERLAY),
                            ("wide-split", WIDE_SPLIT)):
            with self.subTest(pane=label):
                sock = self.serve_thread("idle")
                live, decision = self.observe(pane)
                self.assertEqual(sock.fileno(), -1)
                self.assertEqual([unframe(p) for p in self.sent[3:]], [{
                    "id": 2, "method": "thread/read",
                    "params": {"threadId": "main", "includeTurns": False}}])
                self.assertEqual((live["state"], live["authority"], live["rule"]),
                                 ("at_prompt", "hook", "Stop"))
                self.assertEqual(decision["word"], "idle")
                self.assertFalse(watch._free("codex", live))
                # Even when every read returns idle, an ambiguous busy pane cannot authorize keys.
                with patch.object(watch, "pane_text", return_value=pane), \
                        patch.object(harness.load("codex"), "main_activity", return_value="idle"):
                    self.assertFalse(watch.at_prompt(SEAT, cfg=self.cfg, pane=pane))
                    self.assertFalse(watch.takes_line(SEAT, cfg=self.cfg, pane=pane))
                    self.assertFalse(watch.quiet_prompt(SEAT, "acme", cfg=self.cfg))

        # Held Stop (kind="held") also resolves via verified main activity without allowing keys.
        self.hook("Stop", at=9991.0, kind="held")
        sock = self.serve_thread("idle")
        live, decision = self.observe(approved)
        self.assertEqual(sock.fileno(), -1)
        self.assertEqual((live["hooked_event"], live["state"], decision["word"],
                          watch._free("codex", live)),
                         ("Stop/held", "at_prompt", "idle", False))

        # Once the busy indicator clears, typing is allowed again without calling the server.
        clean = tail("sub-agent-done")
        with patch.object(harness.Harness, "main_activity") as activity:
            live, decision = self.observe(clean)
            with patch.object(watch, "pane_text", return_value=clean):
                self.assertTrue(watch._free("codex", live))
                self.assertTrue(watch.quiet_prompt(SEAT, "acme", cfg=self.cfg))
        self.assertEqual(decision["word"], "idle")
        activity.assert_not_called()

    def test_active_main_with_vertical_bar_overrides_stale_stop(self):
        for label, pane in (("main-with-bar", MAIN_WITH_BAR), ("wide-split", WIDE_SPLIT)):
            with self.subTest(pane=label):
                sock = self.serve_thread("active")
                live, decision = self.observe(pane)
                self.assertEqual(sock.fileno(), -1)
                self.assertEqual((live["state"], live["authority"], live["rule"]),
                                 ("working", "screen", "working.interrupt"))
                self.assertEqual(decision["word"], "working")
                self.assertFalse(watch._free("codex", live))

    def test_unreadable_mismatched_and_slow_server_stay_conservative(self):
        pane = tail("approved")
        for bad in ({"id": "side"}, {"ephemeral": True}):
            with self.subTest(bad=bad):
                sock = self.serve_thread("idle", **bad)
                live, decision = self.observe(pane)
                self.assertEqual(sock.fileno(), -1)
                self.assertEqual((live["state"], decision["word"]), ("working", "working"))

        # Bounded deadline: a stalled local server times out within the conflict budget.
        sock = self.serve_thread("idle")
        self.tick = 1
        live, decision = self.observe(pane)
        self.assertEqual(sock.fileno(), -1)
        self.assertTrue(self.exchanges)
        self.assertTrue(all(limit <= watch.MAIN_ACTIVITY_WAIT for _, limit in self.exchanges))
        self.assertEqual((live["state"], decision["word"]), ("working", "working"))

        # The same budget starts before local receipt lookup: a slow receipt read leaves no socket work.
        original_read = codex._with_receipt
        for delay, expect_state, expect_exchanges in ((0.6, "working", False), (0.3, "at_prompt", True)):
            with self.subTest(receipt_delay=delay):
                self.serve_thread("idle")
                delayed = False

                def slow_read(*args, **kwargs):
                    nonlocal delayed
                    if kwargs.get("blocking") is False and not delayed:
                        self.now += delay
                        delayed = True
                    return original_read(*args, **kwargs)

                with patch.object(codex, "_with_receipt", slow_read):
                    live, _ = self.observe(pane)
                self.assertEqual(live["state"], expect_state)
                self.assertEqual(bool(self.exchanges), expect_exchanges)
                if expect_exchanges:
                    self.assertTrue(all(limit <= watch.MAIN_ACTIVITY_WAIT - delay + 1e-9
                                        for _, limit in self.exchanges))

        # Oversized damaged receipt stays conservative without reading or opening a socket.
        saved = self.receipt.read_bytes()
        with self.receipt.open("r+") as out:
            out.truncate(128 << 20)
        self.serve_thread("idle")
        live, decision = self.observe(pane)
        self.assertEqual((live["state"], decision["word"], self.exchanges),
                         ("working", "working", []))
        self.receipt.write_bytes(saved)

        # Unreadable / missing socket
        os.unlink(self.sock)
        live, decision = self.observe(pane)
        self.assertEqual((live["state"], decision["word"]), ("working", "working"))

    def test_unrelated_states_and_harnesses_never_consult_server(self):
        with patch.object(harness.Harness, "main_activity") as activity:
            for name, state, word in (("question-up", "asking", "needs you"),
                                      ("hooks-review-0160", "asking", "needs you"),
                                      ("draft", "draft", "idle"),
                                      ("sub-agent-done", "at_prompt", "idle")):
                live, decision = self.observe(tail(name))
                self.assertEqual((live["state"], decision["word"]), (state, word), name)

            # Genuine working hook and Interrupt never consult server.
            self.hook("UserPromptSubmit", at=9995.0)
            live, decision = self.observe(MAIN_WITH_BAR)
            self.assertEqual((live["state"], decision["word"]), ("working", "working"))
            self.hook("Interrupt", at=9996.0)
            self.serve_thread("idle")
            live, decision = self.observe(tail("approved"))
            self.assertEqual((live["state"], live["rule"], self.exchanges),
                             ("working", "working.interrupt", []))

            # Another harness with Stop + busy pane never enters queue lookup or server reads.
            config.save_session(self.cfg, "other", "opus", ["astra"], {"cwd": str(self.root)})
            config.hook_facts_path("other").write_text(json.dumps({
                "session": "other", "event": "Stop", "at": 9990.0}))
            claude = harness.load("claude")
            with patch.object(claude, "queues_on", wraps=claude.queues_on) as route:
                other = watch.live_state({"name": "other", "legacy": False}, "claude",
                                         pane="esc to interrupt\n", cfg=self.cfg, now=10000.0)
            self.assertEqual((other["state"], route.call_count), ("working", 0))

            # Unprepared launch (no codex_queues) never consults server.
            self.hook("Stop", at=9990.0)
            config.update_session("acme", codex_queues=None)
            live, decision = self.observe(tail("approved"))
            self.assertEqual((live["state"], decision["word"]), ("working", "working"))
            activity.assert_not_called()

    def test_beside_a_side_chat_a_session_says_what_its_main_chat_does(self):
        works = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text().rstrip()
        prompt, asks, draft = (works.split("\n")[0] + "\n" + tail(name) for name in ("prompt", "question-up", "draft"))
        for event, server, pane, word in (
                ("Interrupt", ["idle"], works, "idle"), ("Stop", ["idle"], asks, "idle"),
                ("Stop", ["unknown"], asks, "idle"), ("PermissionRequest", ["unknown"], draft, "needs you"),    # its hooks'
                ("UserPromptSubmit", ["active"], prompt, "working"), ("PermissionRequest", ["active"], asks, "working"),
                ("PermissionRequest", ["active", ["waitingOnApproval"]], prompt, "needs you")):
            for shown in pane, "\n".join(" " * 50 + "│" + row for row in pane.split("\n")):
                self.hook(event)
                self.serve_thread(*server)
                live, decision = self.observe(shown)
                self.assertEqual((decision["word"], watch._free("codex", live)), (word, word == "idle"), (event, server, shown))
        self.hook("Stop")
        self.assertTrue(watch.unsent("acme", "codex", live := self.observe(draft)[0], SEAT))     # text left there is marked
        watch.seat_write("acme", word_from=watch.word_from(live), looked_from=watch.word_from(live))
        self.assertEqual([watch.unseen("acme", "codex", pane) for pane in (draft, draft.replace("redirect", "page"))], [False, True])

    def test_words_typed_in_either_chat_side_by_side_keep_the_session(self):     # rows as 0.180.0 draws them
        asks = "\x1b[2mAsk Codex to do anything\x1b[0m"
        def split(own=asks, side=asks, more="", keys="side"):
            rows = (("  Worked for 3s • 00:42", " why        ×          +  ›"), ("", "─" * 28),
                    ("\x1b[1m›\x1b[0m " + own, "\x1b[1m›\x1b[0m " + side), ("  " + more, "─" * 28),
                    ("  GPT-6-Luna low · /home/acme/app", "  GPT-6-Luna low · why · Agent"),
                    ("", "  Side from main thread · ^/ to switch"))
            faint = lambda chat, text: text if keys == chat else f"\x1b[2m{watch.strip_sgr(text)}\x1b[0m"
            return "\n".join(faint("own", own + " " * (40 - terminal.cells(watch.strip_sgr(own)))) + "\x1b[2m│\x1b[0m"
                             + faint("side", side) for own, side in rows)
        for pane, draft in ((split(""), ""), (split(side="", keys="own"), ""),     # no placeholder without the keys
                            (split("日本語 page"), "日本語page"), (split("fix", more="it"), "fixit"),
                            (split("fix", "", keys="own"), "fix"), (split(side="why", keys="own"), "why"),
                            (split("", "why"), "why"), (split("│"), "│"), (split("", "a │ b"), "a│b")):
            self.assertEqual((watch.composer_draft("codex", pane), watch.field_clear("codex", pane)),
                             (draft, not draft), pane)

    def test_beside_a_side_chat_a_question_it_queued_needs_its_owner(self):     # its hook kept it: no server or pane says so
        works = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text().rstrip()
        self.enterContext(patch.dict(os.environ, AGENTKIT_SESSION="acme"))
        latch = lambda at, *turn: config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": at, "native_turn": turn})
        for event, at, turn, asks in (("", None, None, "t0"), ("UserPromptSubmit", 9990.0, "t1", "t1"),     # a goal's at launch
                                      ("Stop", 9990.0, "t1", "t2"),     # no hook reports a goal's own next turn
                                      ("UserPromptSubmit", 10001.0, "t2", None)):       # but an answer to another card of it
            at and latch(at, "acme", turn)
            if asks:
                watch.seat_write("acme", unasked=None)
                watch.keep_questions("acme", [("Which colour?", "q1")], watch.ask_origin("codex", ["acme", asks]))
            for shown in works, works.split("\n")[0], " " * 50 + "│" + works.split("\n")[0]:     # at work, or quiet
                self.hook(event) if event else config.hook_facts_path("acme").unlink(missing_ok=True)
                watch.seat_write("acme", clipped_questions=None)
                blank = watch.word_from(self.observe("")[0])        # a capture that failed as it asked
                watch.seat_write("acme", word_from=blank, looked_from=blank)
                self.serve_thread("notLoaded")      # nor does its server say
                wakes = watch.unseen("acme", "codex", shown)
                self.serve_thread("active")
                decision = self.observe(shown)[1]
                self.assertEqual((wakes, decision["word"], decision["reason"]), (True, "needs you", "Which colour?"), (event, turn))
        for at, *turn in (9980.0, "acme", "t3"), (9990.0, "other", "t2"), (10001.0, "acme", "t2"):      # the next prompt's,
            latch(at, *turn), at > 10000 and watch.turn_ended("acme")       # or one left open: it is asked on its own
            self.serve_thread("active")
            self.assertEqual(self.observe(works)[1]["word"], "working")

    def test_beside_a_side_chat_a_typed_message_answers_and_a_screen_at_rest_wakes_one_look(self):
        side = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text().rstrip()
        self.enterContext(patch.dict(os.environ, AGENTKIT_SESSION="acme"))
        self.enterContext(patch.object(watch.orch, "launch_pane", return_value="%7"))
        frame = self.enterContext(patch.object(watch, "_pane_frame", return_value=(4, "x")))
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9990.0, "native_turn": ["main", "t1"]})
        self.hook("UserPromptSubmit")
        with patch.object(watch.time, "time", return_value=9995.0):
            watch.keep_questions("acme", [("Which colour?", "q1")], watch.ask_origin("codex", ["main", "t1"]))
        frame.return_value = (40, side)     # asked in a window too short for the queue, taller since
        self.serve_thread("active")
        live, decision = self.observe(side)
        self.assertEqual(decision["word"], "needs you")
        reading = watch.word_from(live, watch._first_asks("acme", watch.seat_read("acme")))
        watch.seat_write("acme", word_from=reading, looked_from=reading)
        self.serve_thread("active")
        self.assertFalse(watch.unseen("acme", "codex", side))
        for said, word in (({"at": 9994.0}, "needs you"), ({"at": 9998.0, "replies": ["q2"]}, "needs you"),
                           ({"at": 9998.0}, "working")):
            with patch.object(watch.notify, "owner_messages", return_value=[said]):
                self.serve_thread("active")
                self.assertEqual(self.observe(side)[1]["word"], word, said)

    def test_a_card_gone_from_the_main_chat_stays_gone_beside_a_side_chat(self):     # skipped, with no receipt of it
        side = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text().rstrip()
        works, one, two, pager = ("\n".join(rows) for rows in (PANES["worked-on"], PANES["open-last"],
                                                               PANES["queued"], ["/ T R A N S C R I P T /"]))
        self.enterContext(patch.dict(os.environ, AGENTKIT_SESSION="acme"))
        self.enterContext(patch.object(watch.orch, "launch_pane", return_value="%7"))
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9990.0, "native_turn": ["main", "t1"]})
        self.hook("UserPromptSubmit")
        ask = lambda qid: watch.keep_questions("acme", [(qid, qid)], watch.ask_origin("codex", ["main", "t1"]))
        for steps in (
                (("q1", 40, one, "q1"), (None, 40, works, None), (None, 40, side, None),
                 ("q2", 40, side, "q2"), (None, 40, one, "q1 Also: q2"), (None, 40, side, "q2"),    # one drawn of two
                 (None, 40, two, "q1 Also: q2"), (None, 40, side, "q1 Also: q2")),      # both drawn: q1 is back
                (("q1", 40, one, "q1"), (None, 40, pager, None), (None, 40, side, "q1")),      # not the chat itself
                (("q1", 4, "\n".join(COMPOSER[:4]), "q1"), (None, 40, works, None), (None, 40, side, None)),
                (("q1", 40, side, "q1"), (None, 40, works, None), (None, 40, side, None))):
            watch.seat_write("acme", unasked=None, ask_origin=None, queued_questions=None, queued_group=None,
                             clipped_questions=None, queue_cards=None)
            for at, (asked, height, shown, reason) in enumerate(steps):
                with patch.object(watch, "_pane_frame", return_value=(height, shown)), \
                        patch.object(watch, "pane_text", return_value=shown):
                    asked and ask(asked)
                    self.serve_thread("active")
                    decision = self.observe(shown)[1]
                self.assertEqual(decision["word"], "needs you" if reason else "working", (steps, at))
                if shown == side and reason:
                    self.assertEqual(decision["reason"], reason, (steps, at))
        # moved to a harness without a queue, the turn's question and its card still on record
        watch.seat_write("acme", queue_cards={"q1": True})
        with patch.object(watch, "_pane_frame", return_value=(40, works)):
            watch.live_state(SEAT, "claude", pane=works, cfg=self.cfg, now=10000.0)
        self.assertIsNone(watch.seat_read("acme").get("queue_cards"))

    def test_a_side_chat_s_tabs_cut_off_as_its_window_narrows_lose_no_card(self):
        side = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text().rstrip()
        cut = side.replace("+  ›", "+", 1)      # Codex has yet to draw them anew
        self.enterContext(patch.dict(os.environ, AGENTKIT_SESSION="acme"))
        self.enterContext(patch.object(watch.orch, "launch_pane", return_value="%7"))
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9990.0, "native_turn": ["main", "t1"]})
        self.hook("UserPromptSubmit")
        watch.keep_questions("acme", [("Which colour?", "q1")], watch.ask_origin("codex", ["main", "t1"]))
        for shown, word in (side, "needs you"), (cut, "working"), (cut, "working"), (side, "needs you"):
            self.enterContext(patch.object(watch, "_pane_frame", return_value=(40, shown)))
            self.serve_thread("active")
            if shown == cut:
                self.chunks[1:] = [frame({"id": 2, "result": {"data": ["side"]}}),
                                   frame({"id": 3, "result": {"thread": {"threadSource": "tui_side_chat"}}})]
            self.assertEqual(self.observe(shown)[1]["word"], word)
            self.assertEqual(self.chunks, [])
            self.assertTrue(all(limit <= watch.MAIN_ACTIVITY_WAIT for _, limit in self.exchanges))

    def test_hook_racing_idle_read_is_not_overruled(self):
        plugin = harness.load("codex")
        seen_deadline = []

        def racing(name, expected, deadline=None):
            seen_deadline.append((name, expected, deadline))
            self.hook("UserPromptSubmit" if len(seen_deadline) == 1 else "Interrupt", at=9990.0 + len(seen_deadline))
            return "idle"

        with patch.object(plugin, "main_activity", side_effect=racing):
            live, decision = self.observe(tail("approved"))
            self.hook("Stop")
            self.observe(" a …  +  ›\n" + tail("approved"))      # there asked again, until its hooks say the same
        self.assertEqual(seen_deadline, [("acme", "main", self.now + watch.MAIN_ACTIVITY_WAIT)] * 3)
        self.assertEqual((live["hooked_event"], decision["word"]), ("UserPromptSubmit", "working"))


if __name__ == "__main__":
    unittest.main()
