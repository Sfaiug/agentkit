"""The owner's answer through the harness's own question tool answers the seat's standing
question, as their prompt does.

Offline: the real hook, Claude Code's PostToolUse payloads, fake tmux and a temporary HOME.
"""

import copy
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from fixtures.left import pipe
from fixtures.sandbox import REPO, Sandbox
from test_answer_closes_question import PYTHON   # records how the hook's look ended, unbounded
from agentkit import config, notify, questions, turn_end, watch

SEAT = "acme"
QUESTION = "Which schema should acme use?"
# What Claude Code 2.1.292 hands PostToolUse as the owner answers, cut to the fields ak reads.
ASKED = {"tool_name": "AskUserQuestion", "tool_input": {
    "questions": [{"question": QUESTION, "header": "Schema",
                   "options": [{"label": "Red"}, {"label": "Blue"}]}],
    "answers": {QUESTION: "Red"}}}
# ... and what Codex hands it as the owner answers its Plan-mode question.
CODEX = {"tool_name": "request_user_input", "tool_use_id": "call_1",
         "tool_input": {"questions": [{"id": "schema", "question": QUESTION}]},
         "tool_response": {"answers": {"schema": {"answers": ["Red"]}}}}
# ... and Grok Build 1.0.116 as the owner picks one there.
GROK = {"tool_name": "ask_user_question", "tool_input": {"questions": ASKED["tool_input"]["questions"]},
        "tool_response": {"type": "AskUserQuestion", "UserAnswered": {
            "message": f'User has answered your questions: "{QUESTION}"="Red".', "answers": [
                {"question": QUESTION, "options": ["Red", "Blue"], "descriptions": ["", ""], "picked": ["Red"]}]}}}
PLAN = {"tool_name": "ExitPlanMode", "tool_input": {"plan": "# Plan: write hello.txt\n"}}

# No command falls through to the host's tmux.
FAKE_TMUX = r"""#!/bin/bash
[[ $1 = -L && $2 = agentkit-test ]] || exit 1
shift 2
case $1 in
  list-sessions) printf '%s\t%s\t100\t0\t1\t$0\n' acme "$HOME" ;;
  list-panes) printf 'acme\t0\n' ;;
  display-message) [[ $4 = %7 ]] && printf '/fake/agentkit-test\tacme\n' ;;
  capture-pane) cat "$FAKE_CAPTURE" ;;
  set-option) ;;
  *) exit 1 ;;
esac
"""


class QuestionToolAnswers(Sandbox):
    def setUp(self):
        super().setUp()
        # the hook's own HOME and the readers here share these paths
        self.stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        config.ensure_dirs()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, script in (("tmux", FAKE_TMUX), ("python3", PYTHON)):
            (self.bin / name).write_text(script)
            (self.bin / name).chmod(0o755)
        self.left = pipe(self.addCleanup)

    def hook(self, wait=True, **payload):
        self.finished = finished = self.root / "look-finished"
        finished.unlink(missing_ok=True)
        env = {"HOME": str(self.root), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "AGENTKIT_SESSION": SEAT, "AK_RUN_ROLE": "orchestrator",
               "AGENTKIT_TMUX_SOCKET": "agentkit-test", "AK_NOTIFY_SINK": "dry-run",
               "TMUX": "/fake/agentkit-test,1,0", "TMUX_PANE": "%7",
               "FAKE_CAPTURE": str(REPO / "tests/fixtures/claude-prompt-pane.txt"),
               "TEST_PYTHON": sys.executable, "LOOK_FINISHED": str(finished)}
        done = subprocess.run(["bash", str(REPO / "hooks/seat-state.sh")], text=True,
                              input=json.dumps({"hook_event_name": "PostToolUse", **payload}),
                              capture_output=True, env=env, pass_fds=(self.left,))
        self.assertEqual((done.returncode, done.stderr, done.stdout), (0, "", ""))
        if wait:
            self.wait_look()

    def wait_look(self):
        while not (self.finished.exists() and self.finished.read_text()):
            time.sleep(0.01)
        self.assertEqual(self.finished.read_text().strip(), "0")

    def test_the_question_tools_answer_answers_the_standing_question(self):
        for payload in (ASKED, CODEX, GROK):
            with self.subTest(payload["tool_name"]):
                notify.record(SEAT, "needs", QUESTION)
                self.hook(**payload)
                self.assertIsNone(notify.last(SEAT))

    def test_a_plans_approval_answers_nothing(self):
        notify.record(SEAT, "needs", QUESTION)
        self.hook(**PLAN)
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)

    def test_a_card_answered_in_grok_build_is_asked_no_more(self):
        """Its gate keeps the question for the end of the turn, which would ask it once more."""
        for given, left in (({"picked": ["Red"]}, []), ({"picked": [], "typed": "Green"}, []),
                            ({"picked": [], "typed": " "}, [QUESTION])):
            with self.subTest(given):
                watch.keep(SEAT, QUESTION)
                payload = copy.deepcopy(GROK)
                payload["tool_response"]["UserAnswered"]["answers"][0].update(given)
                self.hook(**payload)
                self.assertEqual(questions.pending(SEAT), left)

    def test_a_turn_ending_before_the_look_goes_on_as_answered(self):
        """A delivery holds the notice's lock, which the look waits for and the harness does not."""
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": 1, "blocks": 0})
        (config.STATE / f"plan-{SEAT}.md").write_text(
            "- [ ] the parser parses · check: `false` · acme · written 2026-10-09 12:00\n")
        for ask in (watch.keep, lambda seat, question: notify.record(seat, "needs", question)):
            ask(SEAT, QUESTION)
            with notify.session_lock(SEAT):
                self.hook(wait=False, **GROK)
                self.assertEqual(questions.pending(SEAT), [])
                back = turn_end.judge(SEAT, json.dumps({
                    "hook_event_name": "Stop", "lastAssistantMessage": "Using Red."}), records=[])
            self.assertIn("work open and nothing recorded", back)
            self.wait_look()
            self.assertIsNone(notify.last(SEAT))

    def test_of_two_questions_in_the_same_words_the_choices_tell_which_is_answered(self):
        python, node = (f"Which version? Options: {shown}." for shown in ("3.11, 3.12", "20, 22"))
        for question in (python, node):
            watch.keep(SEAT, question)
        payload = copy.deepcopy(GROK)
        payload["tool_input"]["questions"] = [
            {"question": "Which version?", "options": [{"label": label} for label in labels]}
            for labels in (["3.11", "3.12"], ["20", "22"])]
        payload["tool_response"]["UserAnswered"]["answers"] = [
            {"question": "Which version?", "options": ["20", "22"], "picked": ["22"]}]
        self.hook(**payload)
        self.assertEqual(questions.pending(SEAT), [python])

    def test_an_answer_counts_for_its_own_question_alone(self):
        for card, asked, told in (
                ("Should report.csv go?", "**Should `report.csv` go?**", True),
                ("Should report.csv go?", "*Should report.csv go?*", True),
                ("Should report*.csv go?", "*Should `report*.csv` go?*", True),
                ("Should report*.csv go?", "***Should report*.csv go?***", True),
                ("Should **/*.log go?", "**Should `**/*.log` go?**", True),
                ("Should report.csv go?", "Should report*.csv go?", False),
                ("Should tmp go?", "Should tmp* go?", False),
                ("Should `cache` go?", "Should `*cache*` go?", False),
                ("Should /*.log go?", "Should **/*.log go?", False),
                ("Should `README.md` go?", "Should `readme.md` go?", False)):
            with self.subTest(asked):
                self.assertEqual(notify.replied([[card, "Yes", "No"]], asked, None), told)

    def test_a_sub_agents_question_tool_answers_nothing(self):
        notify.record(SEAT, "needs", QUESTION)
        self.hook(**ASKED, agent_id="agent-1", agent_type="general-purpose")
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)

    def test_a_question_asked_after_the_answer_stays_open(self):
        # the look waits on this lock, and the question goes up after the answer's moment
        with notify.session_lock(SEAT):
            self.hook(wait=False, **ASKED)
            notify.record(SEAT, "needs", QUESTION, time=watch.hook_facts(SEAT)["at"] + 1)
        self.wait_look()
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
