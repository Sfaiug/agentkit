"""The owner's answer through the harness's own question tool answers the seat's standing
question, as their prompt does.

Offline: the real hook, Claude Code's PostToolUse payloads, fake tmux and a temporary HOME.
"""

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
from agentkit import config, notify, watch

SEAT = "acme"
QUESTION = "Which schema should acme use?"
# What Claude Code 2.1.292 hands PostToolUse as the owner answers, cut to the fields ak reads.
ASKED = {"tool_name": "AskUserQuestion", "tool_input": {
    "questions": [{"question": QUESTION, "header": "Schema",
                   "options": [{"label": "Red"}, {"label": "Blue"}]}],
    "answers": {QUESTION: "Red"}}}
# ... and what Codex 0.180.0 hands it as the owner answers its Plan-mode question.
CODEX = {"tool_name": "request_user_input", "tool_use_id": "call_1",
         "tool_input": {"questions": [{"id": "schema", "question": QUESTION}]},
         "tool_response": '{"answers":{"schema":{"answers":["Red"]}}}'}
# ... and the batch Muse ran its question tool in, handed to its adapter's own hook.
MUSE = {**json.loads((REPO / "tests/fixtures/muse-hook-payloads.jsonl").read_text().splitlines()[2]),
        "run": ("adapters/muse.sh", "hook")}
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

    def hook(self, wait=True, run=("hooks/seat-state.sh",), **payload):
        self.finished = finished = self.root / "look-finished"
        finished.unlink(missing_ok=True)
        env = {"HOME": str(self.root), "PATH": f"{self.bin}:{os.environ['PATH']}",
               "AGENTKIT_SESSION": SEAT, "AK_RUN_ROLE": "orchestrator",
               "AGENTKIT_TMUX_SOCKET": "agentkit-test", "AK_NOTIFY_SINK": "dry-run",
               "TMUX": "/fake/agentkit-test,1,0", "TMUX_PANE": "%7",
               "FAKE_CAPTURE": str(REPO / "tests/fixtures/claude-prompt-pane.txt"),
               "TEST_PYTHON": sys.executable, "LOOK_FINISHED": str(finished)}
        done = subprocess.run(["bash", str(REPO / run[0]), *run[1:]], text=True,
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
        for payload in (ASKED, CODEX):
            with self.subTest(payload["tool_name"]):
                notify.record(SEAT, "needs", QUESTION)
                self.hook(**payload)
                self.assertIsNone(notify.last(SEAT))

    def test_the_dialog_after_an_answered_one_gets_an_alert_of_its_own(self):
        """A harness draws its next question at once: no tick sees the turn work between."""
        asks, at = {"word": "needs you", "question": True, "reason": QUESTION}, time.time()
        self.stack.enter_context(patch.object(watch, "session_state", side_effect=lambda *_a, **_k: dict(asks)))
        posts = []

        def post(payload, _files, _message, receipt):
            posts.append(payload["content"])
            receipt.update(status="disabled", message_id=str(len(posts)), webhook="sink")
            return 0
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        for name, payload in (("claude", ASKED), ("codex", CODEX), ("muse", MUSE)):
            posts.clear()
            notify._card_write(SEAT, {})
            for later, sent in ((-100, 0), (-39, 1), (-10, 1), (None, 1), (60, 1), (100, 1),
                                (121, 2), (300, 2)):
                if later is None:
                    self.hook(**payload)
                    continue
                notify.transition(SEAT, now=at + later, seat={"name": SEAT})
                self.assertEqual(len(posts), sent, (name, later))

    def test_a_plans_approval_and_another_questions_answer_leave_it_open(self):
        for payload in (PLAN, MUSE):
            notify.record(SEAT, "needs", QUESTION)
            self.hook(**payload)
            self.assertEqual(notify.last(SEAT)["text"], QUESTION)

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
