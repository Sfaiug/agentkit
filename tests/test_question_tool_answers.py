"""The owner's answer through the harness's own question tool answers the seat's standing
question, as their prompt does.

Offline: the real hook, Claude Code's PostToolUse payloads, fake tmux and a temporary HOME.
"""

from itertools import product
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from fixtures.left import pipe
from fixtures.sandbox import REPO, Sandbox
from test_answer_closes_question import PROMPT, PYTHON   # records how the hook's look ended, unbounded
from agentkit import config, looker, notify, orch, questions, turn_end, watch

SEAT = "acme"
PANE = {"TMUX": "/fake/agentkit-test,1,0", "TMUX_PANE": "%7"}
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
# ... and what Grok Build 1.0.116 hands it: how each question on the card was answered, if it was.
GROK = lambda *answers, asked=(QUESTION,): {"tool_name": "ask_user_question", "tool_input": {"questions": [
    {"question": title, "options": [{"label": "Red"}, {"label": "Blue"}]} for title in asked]},
    "tool_response": {"type": "AskUserQuestion", "UserAnswered": {"answers": [
        {"question": title, "options": ["Red", "Blue"], **given} for title, given in answers]}}}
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
               **PANE,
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
        for payload in (ASKED, CODEX, GROK((QUESTION, {"picked": ["Red"]}))):
            with self.subTest(payload["tool_name"]):
                notify.record(SEAT, "needs", QUESTION)
                self.hook(**payload)
                self.assertIsNone(notify.last(SEAT))

    def test_a_plans_approval_answers_nothing(self):
        notify.record(SEAT, "needs", QUESTION)
        self.hook(**PLAN)
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)

    def test_a_card_answered_in_grok_build_is_asked_no_more(self):
        """Its gate keeps each question for the end of the turn, which would ask it once more.  One left
        unanswered stays, kept or standing already, however like an answered one it reads."""
        # Replay the looker's arguments and stdin without starting the fake tmux for every look.
        def tmux(command, *_args, **_kw):
            if command == "display-message":
                return 0, f"/fake/agentkit-test\t{SEAT}"
            return (0, PROMPT) if command == "capture-pane" else (1, "")

        self.stack.enter_context(patch.dict(os.environ, PANE))
        self.stack.enter_context(patch.object(orch, "tmux_out", tmux))
        (self.bin / "python3").write_text(r"""#!/bin/bash
if [[ $1 = */agentkit/looker.py ]]; then
  printf '%s\0' "${@:2}" >"$HOME/card"
  exec < <(tee -a "$HOME/card")
fi
""" + PYTHON)
        blank = {"picked": [], "typed": " "}
        red, typed = {"picked": ["Red"]}, {"picked": [], "typed": "Green"}
        for asked, answers, left in (
                ([QUESTION], [(QUESTION, red)], []), ([QUESTION], [(QUESTION, typed)], []),
                ([QUESTION], [(QUESTION, blank)], [QUESTION]),
                (["Drop `cache`?", "Drop `*cache*`?"], [("Drop `cache`?", red)], ["Drop `*cache*`?"]),
                (["Use README?", "Use readme?"], [("Use readme?", red)], ["Use README?"]),
                (["Drop cache?", "Drop cache?*"], [("Drop cache?*", red)], ["Drop cache?"]),
                ([QUESTION, QUESTION], [(QUESTION, red)], [QUESTION]), ([QUESTION, QUESTION], [(QUESTION, red)] * 2, [])):
            call = GROK(*answers, asked=asked)
            gate = json.dumps({**call, "hook_event_name": "PreToolUse", "tool_response": None})
            with self.subTest(asked=asked, answers=answers):
                titles = list(dict.fromkeys(asked))
                notify.clear(SEAT)
                turn_end.judge(SEAT, gate)
                self.assertEqual(questions.pending(SEAT), titles)
                self.hook(**call)
                self.assertEqual(questions.pending(SEAT), left)

                seat, owner, event, kind, said, text = (self.root / "card").read_text().split("\0")
                card = json.loads(said) if said else None
                replies = [[title, "Red", "Blue"] for title, given in answers if given != blank]
                self.assertEqual(owner, "true" if replies else "false")
                self.assertEqual(card, {"said": replies, "asked": [[title, "Red", "Blue"] for title in asked]}
                                 if replies else None)

                for standing, choices in product((True, False), (
                        "", " Options: Red, Blue.", "\n- Red\n- Blue", "\n1. Red\n2. Blue", " · Red · Blue")):
                    with self.subTest(standing=standing, choices=choices):
                        notify.clear(SEAT)
                        rows = [title + choices for title in titles]
                        if standing:
                            notify.record(SEAT, "needs", notify.ALSO.join(rows), questions=rows)
                        else:
                            for row in rows:
                                notify.keep_back(SEAT, row)
                        self.assertEqual(questions.pending(SEAT), rows)
                        looker.take(seat, owner, event, said, (kind, text), None, lambda: None)
                        self.assertEqual(questions.pending(SEAT), [title + choices for title in left])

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
