"""A Codex seat's question, approval, draft and pickers read as they are.

Each case is a pane a live sweep of Codex 0.160.1 seats captured -- the tail ak reads of it,
names invented -- read beside the hook events Codex fired for it, as the hooks a seat's launch
installs for them write them down: hooks/seat-state.sh, and a question going up and a call's
end through `codex-seat.py ask` and `answered`, against a temporary HOME.
"""

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, orch, watch
from agentkit.harness import codex

SEAT = "fix-api"
HOOK = {"PreToolUse": [sys.executable, str(REPO / "tools/codex-seat.py"), "ask"],
        "PostToolUse": [sys.executable, str(REPO / "tools/codex-seat.py"), "answered"]}


def tail(name, *swap):
    """The tail ak reads of that capture, with one piece of its text swapped where given."""
    text = (REPO / f"tests/fixtures/codex-{name}-pane.txt").read_text()
    return watch.pane_tail(text.replace(*swap) if swap else text)


class CodexSeatStates(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "astra", ["astra"], {"cwd": str(self.root)})
        (self.root / ".agentkit").mkdir()
        (self.root / ".agentkit/state").symlink_to(config.STATE)
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
                    "AGENTKIT_SESSION": SEAT, "AK_RUN_ROLE": "orchestrator"}

    def hook(self, event, **payload):
        """That event through the hook Codex runs for it; the seat's fact after it."""
        subprocess.run(HOOK.get(event, ["bash", str(REPO / "hooks/seat-state.sh")]),
                       input=json.dumps({"hook_event_name": event, **payload}),
                       env=self.env, text=True, timeout=20, check=True)
        return watch.hook_facts(SEAT)

    def read(self, name, *swap):
        """(state, who said it, why) of that pane beside the seat's fact."""
        found = watch.classify("codex", tail(name, *swap), watch.hook_facts(SEAT), None, {},
                               10000)
        return found["state"], found["authority"], found["rule"]

    def screen(self, name, *swap):
        return watch.screen_state("codex", tail(name, *swap))[:2]

    def test_a_plan_mode_question_asks_until_it_is_answered(self):
        self.hook("UserPromptSubmit", prompt="Ask me which color.")
        # its dialog's hint says `esc to interrupt`, at any width: at 30 columns each part of
        # the hint on a row of its own
        self.hook("PreToolUse", tool_name="request_user_input", tool_use_id="call_1")
        for case in (("question-up",), ("question-up-narrow",),
                     ("question-up-narrow", "\x1b[2m | \x1b[0;", "\n  \x1b[")):
            state, rule, evidence = watch.screen_state("codex", tail(*case))
            self.assertEqual((state, rule), ("asking", "asking.question"), case)
            # the owner reads how to answer it, not only how to interrupt the turn
            self.assertIn("enter to submit answer", evidence)
            self.assertEqual(self.read(*case), ("asking", "hook", "PreToolUse/request_user_input"))
        # its hint's words in a draft or a thread's title are no dialog
        words = "Please document enter to submit answer"
        for name, said, reading in (("draft", "Fix the login redirect", ("draft", "prompt.draft")),
                                    ("approved", "Run sleep and list animals",
                                     ("working", "working.interrupt")),
                                    ("sub-agent-done", "Run sleep and list animals",
                                     ("at_prompt", "prompt.suggestion"))):
            self.assertEqual(self.screen(name, said, words), reading, name)
        # the call goes through to the dialog: only the question that waits for nobody is ak's
        self.assertIsNone(codex.ask({"hook_event_name": "PreToolUse",
                                     "tool_name": "request_user_input"}))
        self.assertIsNone(watch.hook_state("codex", {"event": "PreToolUse", "at": 1.0,
                                                     "kind": codex.QUESTION_TOOL})[0])
        fact = self.hook("PostToolUse", tool_name="request_user_input", tool_use_id="call_1",
                         tool_response={"answers": {"color": {"answers": ["Red"]}}})
        self.assertEqual(watch.hook_state("codex", fact)[:2],
                         ("working", "PostToolUse/request_user_input"))

    def test_a_plan_mode_dialog_asks_with_several_questions_and_in_a_small_pane(self):
        # as 0.180.0 draws its hint: under several questions, on the last of them, at 24 columns,
        # and in a pane too short for every choice, which cuts the end of it at 20
        self.hook("PreToolUse", tool_name="request_user_input", tool_use_id="call_1")
        for hint in ("tab to add notes | enter to submit answer | ←/→ to navigate questions |"
                     " esc to interrupt",
                     "tab to add notes | enter to submit all\n  ←/→ to navigate questions |"
                     " esc to interrupt",
                     "tab to add notes\n  enter to submit…\n  ←/→ to navigate…\n  esc to interrupt",
                     "option 1/3 | tab to add notes | enter to submit answer | esc to interrupt",
                     "option 1/3\n  tab to add notes\n  enter to…\n  ←/→ to…"):
            pane = f"  Question 1/2 (2 unanswered)\n  Which fruit?\n\n  › 1. Apple\n\n  {hint}\n"
            self.assertEqual(watch.screen_state("codex", pane)[:2], ("asking", "asking.question"), hint)
            found = watch.classify("codex", pane, watch.hook_facts(SEAT), None, {}, 10000)
            self.assertEqual((found["state"], found["authority"]), ("asking", "hook"), hint)

        # and cut off under the selected choice, its hint gone, as ak's own capture gives it at
        # 40x6, 40x5 and 40x4, and at 12x4 and 7x4, where its words wrap out of view
        rows = ["  \x1b[2mQuestion 1/2 (2 unanswered)", "\x1b[0m  \x1b[38;5;75mWhich fruit?",
                "\x1b[39m  \x1b[1;7m› 1. Apple  \x1b[0;7mChoose Apple.\x1b[1m           ", "\x1b[0m "]
        for drawn in (rows, ["  \x1b[38;5;75mWhich fruit?", *rows[2:]],
                      [rows[2].removeprefix("\x1b[39m"), rows[3]],
                      ["  \x1b[1;7m›    \x1b[0;7mCho", "\x1b[0m"], ["  \x1b[1;7m›  ", "\x1b[0m"]):
            said = subprocess.CompletedProcess([], 0, "\n".join([" ", " ", *drawn]) + "\n", "")
            with patch.object(orch.subprocess, "run", return_value=said):
                pane = watch.pane_capture({"name": SEAT, "pane": "%7"})
            found = watch.classify("codex", pane, watch.hook_facts(SEAT), None, {}, 10000)
            self.assertEqual((found["state"], found["authority"]), ("asking", "hook"), drawn)
        # those words typed into a draft are no choice
        self.assertNotEqual(watch.screen_state("codex", "› Pick one\n  › 2. Pear\n")[0], "asking")

    def test_an_approved_call_runs_on_at_once(self):
        self.hook("UserPromptSubmit", prompt="Touch a file outside the workspace.")
        self.hook("PermissionRequest", tool_name="Bash", tool_use_id="exec-1")
        self.hook("PostToolUse", tool_name="Bash", tool_use_id="exec-1")
        self.assertEqual(self.read("approved"), ("working", "hook", "PostToolUse/Bash"))
        # any other call's end says nothing the seat's fact lacks
        running = self.hook("PostToolUse", tool_name="Bash", tool_use_id="exec-2")
        self.assertEqual(self.hook("PostToolUse", tool_name="Bash", tool_use_id="exec-3"), running)
        # ... nor brings back a turn the owner's Esc ended, as a shell left running ends later
        ended = self.hook("Interrupt", turn_id="turn-1")
        self.assertEqual(self.hook("PostToolUse", tool_name="Bash", turn_id="turn-1"), ended)

    def test_a_sub_agents_call_answers_no_question_of_the_seats(self):
        asked = self.hook("PreToolUse", tool_name="request_user_input", tool_use_id="call_1")
        self.assertEqual(self.hook("PostToolUse", tool_name="Bash", agent_id="agent-1"), asked)

    def test_a_sub_agents_own_question_is_never_the_seats(self):
        stop = self.hook("Stop")
        self.assertEqual(self.hook("PreToolUse", tool_name="request_user_input",
                                   agent_id="agent-1"), stop)

    def server_flags(self, main, agent=()):
        """The seat's server answers with those flags, as Codex 0.179 lists them."""
        (self.root / "connection.json").write_text('{"socket": "s"}')
        listed = {"thread/read": {"thread": {"status": {"type": "active", "activeFlags": main}}},
                  "thread/list": {"data": [{"id": "agent-1", "preview": "", "status": {
                      "type": "active", "activeFlags": agent}}]}}
        server = patch.object(codex, "Client").start()
        self.addCleanup(patch.stopall)
        server.return_value.call.side_effect = lambda method, _: listed.get(method, {"data": []})

    def settles(self, tool):
        """Does the end of that call of the seat's own settle what its record asks?"""
        with patch.dict(os.environ, {**self.env, "CODEX_HOME": str(self.root)}):
            return codex.answered({"hook_event_name": "PostToolUse", "tool_name": tool,
                                   "session_id": "main"})

    def test_an_approval_stands_while_any_thread_asks(self):
        self.hook("PermissionRequest", tool_name="Bash", agent_id="agent-1")
        for main, agent, over in (([], ["waitingOnApproval"], False),
                                  (["waitingOnUserInput"], [], False), ([], [], True)):
            self.server_flags(main, agent)
            self.assertEqual(self.settles("Bash"), over)

    def test_a_question_codex_refused_ends_with_the_seats_next_call(self):
        self.hook("PreToolUse", tool_name="request_user_input", tool_use_id="call_1")
        self.server_flags(["waitingOnUserInput"])       # its dialog is open
        self.assertFalse(self.settles("Bash"))
        self.assertTrue(self.settles("request_user_input"))
        self.server_flags([])       # refused: no dialog, and no end of its own
        self.assertTrue(self.settles("Bash"))

    def test_a_sub_agent_leaves_the_seat_at_its_prompt(self):
        self.hook("UserPromptSubmit", prompt="Spawn one sub-agent, then end your turn.")
        stop = self.hook("Stop")
        for event in ("SubagentStart", "SubagentStop"):
            self.assertIsNone(watch.hook_state("codex", {"event": event, "at": 1.0})[0])
        # the sub-agent's own calls go through the seat's hooks after the seat's Stop
        self.assertEqual(self.hook("PostToolUse", tool_name="Bash", agent_id="agent-1",
                                   agent_type="worker"), stop)
        self.assertEqual(self.read("sub-agent-done"), ("at_prompt", "hook", "Stop"))

    def test_a_draft_past_its_prompt_row_is_one_however_its_rows_are_drawn(self):
        self.hook("Stop")
        pane = (REPO / "tests/fixtures/codex-draft-two-lines-pane.txt").read_text()
        warning = (REPO / "tests/fixtures/codex-draft-warning-pane.txt").read_text().splitlines()[-1]
        for drawn in (pane.replace("  line two", "    line two"),
                      pane.replace("  line two", "  Red · Blue"), pane + warning + "\n"):
            found = watch.classify("codex", watch.pane_tail(drawn), {"event": "Stop", "at": 1.0},
                                   None, {}, 2.0)
            self.assertEqual(found["state"], "draft", drawn[-200:])
        # a row of it opening on a prompt mark is its text, never a composer of its own
        for mark in "›❯⟩":
            drawn = pane.replace("  line two", f"  {mark} quoted\n  line two")
            self.assertEqual(watch.screen_state("codex", watch.pane_tail(drawn)),
                             ("draft", "prompt.draft", f"line one of draft {mark} quoted line two"))
        # a placeholder wrapped onto a second row is still no draft: its faint carries on
        empty = (REPO / "tests/fixtures/codex-resumed-warning-pane.txt").read_text().replace(
            "Ask Codex to do anything", "Ask Codex to do\n  anything")
        for drawn in (empty, "\n".join(empty.splitlines()[:-1] + ["  ? for shortcuts"]) + "\n"):
            found = watch.classify("codex", watch.pane_tail(drawn), {"event": "Stop", "at": 1.0},
                                   None, {}, 2.0)
            self.assertEqual(found["state"], "at_prompt", drawn[-200:])

    def test_what_the_owner_has_in_hand_is_a_draft(self):
        self.hook("Stop")
        # a draft past its prompt row, read from that row down, a one-row one over a warning,
        # an open picker
        for name, rule in (("draft-wrapped", "prompt.draft"), ("draft-two-lines", "prompt.draft"),
                           ("draft-warning", "prompt.draft"), ("model-picker", "draft.picker"),
                           ("effort-picker", "draft.picker")):
            self.assertEqual(self.read(name), ("draft", "screen", rule), name)
        # and says all of it the composer shows, never only its last row
        for name, words in (("draft-two-lines", "line one of draft line two"),
                            ("draft-wrapped", "this is a draft I never sent and it is long enough"
                             " to wrap across the narrow composer line of the pane so that it takes"
                             " two rows")):
            self.assertEqual(watch.screen_state("codex", tail(name))[2], words, name)
        self.assertEqual(self.screen("resumed-warning"), ("at_prompt", "prompt.suggestion"))

    def test_a_draft_cropped_above_the_tail_keeps_its_visible_rows(self):
        for name in ("tall-line", "tall-line-and-owner-words"):
            original = (REPO / f"tests/fixtures/codex-{name}-pane.txt").read_text()
            for edit in (None, "    def login(): pass", "  owner · draft"):
                with self.subTest(name=name, edit=edit):
                    rows = tail(name).splitlines()
                    if edit:
                        rows[2] = edit
                    pane = "\n".join(rows)
                    capture = "\n".join(watch._content_rows(original)[:-watch.PANE_LINES] + rows)
                    words = " ".join(watch.strip_sgr(row).strip() for row in rows[:-1])
                    found = watch.classify("codex", pane, None, None, {}, 10000)
                    self.assertEqual((found["state"], found["rule"], found["evidence"]),
                                     ("draft", "draft.rows", words[:160]))
                    # Display and pending delivery read the same rows, including owner edits.
                    with patch.object(watch, "pane_text", return_value=capture), \
                            patch.object(watch, "seat_model", return_value=("codex", "openai")):
                        self.assertEqual(watch.composer_holds(SEAT, {}, words, self.cfg), "line")
                        self.assertEqual(watch.composer_holds(SEAT, {}, words, self.cfg,
                                                              exact=True), "other")
                    # A short tail without a prompt cannot establish a cropped composer.
                    self.assertEqual(watch.screen_state("codex", "\n".join(rows[1:]))[2],
                                     watch.strip_sgr(rows[-2]).strip())

    def test_a_running_turn_s_row_without_its_key_or_cut(self):
        """As 0.180.0 draws it beside a side chat, or in a narrow pane, its bullet blinking."""
        reply = "\x1b[2m• \x1b[0mChecks pass (12s)\n   x   Working (12s)\n   y   Working…\n"
        bar = " " * 40 + "\x1b[2m│\x1b[0m"
        draft = "\x1b[0m\n› What does\n  Worked for 14s mean?\n" + "  more\n" * watch.PANE_LINES
        for bullet in ("• ", "\x1b[2m◦\x1b[0m ", bar + " \x1b[2m◦\x1b[0m "):
            for row in ("Working\x1b[0m \x1b[2m(1h 2m 11s)\x1b[0m" + bar, "Reading it\x1b[0m \x1b[2m(2s)",
                        *("Working\x1b[0m \x1b[2m(" + cut for cut in (
                            "…", "1…", "13s…", "12s …", "11s •…", "7s • esc to interrup…"))):
                pane = reply + bullet + "\x1b[2m" + row + draft
                self.assertEqual(watch.screen_state("codex", pane)[0], "working", pane)
        for row in ("◦ Working (1h 2m 11s)", "• Working (4s •…", "• \x1b[2mWorking…",
                    "\x1b[2m◦\x1b[0m \x1b[2mReconnecting... 4/5\x1b[0m …", "• \x1b[2mReading i…",
                    # with `animations = false`
                    "Working \x1b[2m(2s)\x1b[0m" + bar, "Working \x1b[2m(0s • \x1b[0;1mes…", "Working …"):
            self.assertEqual(watch.screen_state("codex", row + "\n")[0], "working", row)
        renamed = (REPO / "tests/fixtures/codex-title-accepted-pane.txt").read_text()
        for pane, seen in ((reply, None), (reply.replace("\n", bar + "\n"), None),
                           (reply + "\x1b[2m  Worked for\n  14s • 01:55\x1b[0m\n", None),
                           ("• Checks pass (12s)\n  Worked for 14s • 01:55\n", None),
                           (renamed.replace("lagoon", "QA (2)"), "at_prompt")):
            self.assertEqual(watch.screen_state("codex", pane)[0], seen, pane)

    def test_the_hook_review_asks(self):
        self.assertEqual(self.read("hooks-review-0160"), ("asking", "screen", "asking.chooser"))

    def test_daybreak_answer_follows_setting_flips_in_process(self):
        pane = "  Turn on Daybreak for your next request?\n\n› 1. Enable Daybreak\n  2. Not now\n\n  enter select · esc back\n"
        path = config.HOME / config.CONFIG_NAME
        for body, want in (None, False), ("continue_safety_pause = true\n", True), (
                "continue_safety_pause = false\n", False), ('continue_safety_pause = "true"\n', False):
            if body is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(body)
            found = watch.classify("codex", pane, {"event": "UserPromptSubmit", "at": 1.0}, None, {}, 2.0)
            self.assertEqual((found["state"], found["authority"], found["rule"], found["answerable"]),
                             ("asking", "screen", "asking.daybreak", want), body)
        for bad in ("no_such_setting", "save", ["continue_safety_pause"]):
            with self.assertRaises(config.Error):
                watch._rule({"state": "asking", "answer": "Escape", "answer_if": bad},
                            "adapters/acme.toml")


if __name__ == "__main__":
    unittest.main()
