"""A Codex side chat has no say over its seat: only the seat's own conversation starts or ends
its turn, is told its news, asks or answers, and is judged against its plan.

Codex 0.177.4 fires an ephemeral side chat's hooks with a session of its own and
`"transcript_path": null`, the seat's own thread with its rollout's path; a payload lacking the
field, an older Codex's, is the seat's.  Black-box: the commands a Codex seat registers
as a seat launched before the change has them too, fired in its pane with its launch receipt
in a disposable Home, judged by what they print and leave under ~/.agentkit.
"""

import json
import shlex
import sys
import unittest
import uuid

from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import ROOT, Hooks
from test_codex_question_cards import ALLOWED

THREAD, SIDE = str(uuid.uuid4()), str(uuid.uuid4())
QUESTION = {"title": "Which colour should acme use?", "options": ["Blue", "Green"]}
ASKED = "Which colour should acme use? Options: 1. Blue · 2. Green"
PENDING = ("import sys; sys.path.insert(0, sys.argv[1]); from agentkit import questions; "
           "print(questions.pending('acme'))")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CodexSideChat(unittest.TestCase):
    def setUp(self):
        self.home = home = self.enterContext(Home())
        akconfig.write(home, ["astra"])
        token = uuid.uuid4().hex
        self.rollout = home.path / f".codex/sessions/rollout-2026-12-16T10-00-00-{THREAD}.jsonl"
        self.seat = Seat(home, "acme", model="astra", screen="codex-prompt-pane.txt", composer="›",
                         planned=True, record={"codex_launch": token, "conversation": THREAD,
                                               "transcript": str(self.rollout)})
        self.receipt = home.write(f".agentkit/state/codex-launch-{token}.json",
                                  {"launch": token, "cwd": str(self.seat.cwd)})
        home.write(self.rollout, json.dumps({"type": "session_meta", "payload": {
            "id": THREAD, "cwd": str(self.seat.cwd), "thread_source": "user"}}) + "\n")
        self.hooks = Hooks(home, "codex")

    def fire(self, event, thread, older=False, **payload):
        # the side chat names no rollout, the seat's thread its own, and an older Codex nothing
        named = {} if older else {"transcript_path": None if thread == SIDE else str(self.rollout)}
        fired = self.hooks.fire(event, {"session_id": thread, "cwd": str(self.seat.cwd),
                                        "turn_id": str(uuid.uuid4()), **named, **payload},
                                seat="acme", pane=self.seat, finished=True,
                                env={"AGENTKIT_CODEX_CAPTURE": str(self.receipt)})
        self.assertEqual(fired.code, 0, fired.err)
        return fired

    def state(self):
        return {str(path): path.read_bytes()
                for path in (self.home.path / ".agentkit").rglob("*") if path.is_file()}

    def aside(self, *events):
        """Each event fired from the side chat says nothing and leaves the seat as it was."""
        before = self.state()
        for event, payload in events:
            self.assertEqual(self.fire(event, SIDE, **payload).out, "", event)
        self.assertEqual(self.state(), before)

    def pending(self):
        done = self.home.run(sys.executable, "-c", PENDING, str(ROOT))
        self.assertEqual(done.code, 0, done.err)
        return done.out.strip()

    def test_a_side_chat_moves_nothing_and_the_seat_keeps_its_checks(self):
        self.aside(("SessionStart", {"source": "startup"}))
        # an older Codex's prompt, lacking the field, is the seat's own
        self.fire("UserPromptSubmit", THREAD, older=True, prompt="Carry on with the plan.")
        stop = {"last_assistant_message": "Done for now.", "stop_hook_active": False}
        self.aside(("UserPromptSubmit", {"prompt": "What is 2 + 2?"}),
                   *[("Stop", {"last_assistant_message": "4", "stop_hook_active": n > 0})
                     for n in range(3)],
                   ("Interrupt", {}), ("PermissionRequest", {"tool_name": "Bash"}))
        judged = self.fire("Stop", THREAD, **stop).said
        self.assertEqual([said["decision"] for said in judged], ["block"])
        asked = self.fire("PreToolUse", THREAD, tool_name="request_user_input_async",
                          tool_use_id="call-acme", tool_input={"questions": [QUESTION]})
        self.assertEqual((asked.said, self.pending()), ([ALLOWED], str([ASKED])))
        self.aside(("PreToolUse", {"tool_name": "request_user_input_async", "tool_use_id": "call-side",
                                   "tool_input": {"questions": [dict(QUESTION, title="Tea?")]}}),
                   ("PreToolUse", {"tool_name": "request_user_input", "tool_use_id": "call-plan",
                                   "tool_input": {"questions": [dict(QUESTION, title="Tea?")]}}),
                   ("PostToolUse", {"tool_name": "request_user_input", "tool_use_id": "call-plan"}),
                   ("UserPromptSubmit", {"prompt": "Blue"}),
                   ("Stop", {"last_assistant_message": "Blue it is.", "stop_hook_active": False}))
        self.assertEqual(self.pending(), str([ASKED]))

    def test_a_seat_launched_long_ago_hears_none_whatever_its_config_says_now(self):
        # an older launch ran both Stop scripts itself, and its model has left the config since
        settings = self.hooks.settings
        settings["hooks"]["Stop"] = [{"hooks": [
            {"type": "command", "command": shlex.join(["bash", str(ROOT / "hooks" / script)]),
             "timeout": 600} for script in ("seat-state.sh", "orchestrator-stop.sh")]}]
        self.hooks.file.write_text(json.dumps(settings))
        akconfig.write(self.home, ["opus"])
        self.fire("UserPromptSubmit", THREAD, prompt="Carry on with the plan.")
        self.aside(("UserPromptSubmit", {"prompt": "What is 2 + 2?"}),
                   *[("Stop", {"last_assistant_message": "4", "stop_hook_active": n > 0})
                     for n in range(3)], ("Interrupt", {}))
        judged = self.fire("Stop", THREAD, last_assistant_message="Done.", stop_hook_active=False)
        self.assertEqual([said["decision"] for said in judged.said], ["block"])


if __name__ == "__main__":
    unittest.main()
