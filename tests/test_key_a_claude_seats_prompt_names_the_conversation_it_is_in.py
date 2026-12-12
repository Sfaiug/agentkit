"""A prompt repairs a missed Claude SessionStart and carries its usual output."""

import json
import shlex
import unittest

from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import Hooks, conversation


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ClaudePrompt(unittest.TestCase):
    def test_only_its_own_prompt_recovers_the_fork(self):
        with Home() as home:
            seat, hooks = Seat(home, record={"conversation": "A"}), Hooks(home)
            record = home.path / ".agentkit/state/session-acme.json"
            original = home.write(conversation(home, seat), '{"type":"system","subtype":"init"}\n')
            prompt = {"hook_event_name": "UserPromptSubmit", "prompt": "hello", "session_id": "A",
                      "transcript_path": str(original)}
            copy = dict(prompt, session_id="B", transcript_path=str(original.with_name("B.jsonl")))
            # A has a pending rulebook pointer. Its prompt repeats it, while B has no news.
            news = hooks.fire("UserPromptSubmit", prompt)
            self.assertTrue(news.said)
            before = json.loads(record.read_text())

            def submit(payload, expected_output=""):
                home.write("event", payload)
                commands = hooks.commands(payload["hook_event_name"], payload.get("source"))
                script = [f'sh -c {shlex.quote(cmd)} < "$HOME/event"' for cmd in commands]
                client = home.write("claude", 'exec > "$HOME/output"\n' + "\n".join(script)
                                    + "\ntmux wait-for -S heard\nread -r line\n")
                started = home.tmux("respawn-pane", "-k", "-t", seat.pane, "sh", "-e", str(client))
                self.assertEqual(started.code, 0, started.err)
                self.assertEqual(home.tmux("wait-for", "heard").code, 0)
                self.assertEqual((home.path / "output").read_text(), expected_output)
                return json.loads(record.read_text())

            self.assertEqual(submit(prompt, news.out), before)
            self.assertEqual(submit(copy), before)  # no transcript yet
            home.write(copy["transcript_path"], original.read_text())
            outside = hooks.fire("UserPromptSubmit", copy, pane=seat)
            self.assertEqual((outside.code, outside.out), (0, ""), outside.err)
            self.assertEqual(json.loads(record.read_text()), before)
            self.assertEqual(submit(dict(copy, agent_id="helper")), before)

            fork = submit(dict(copy, hook_event_name="SessionStart", source="fork"))
            self.assertEqual((fork["conversation"], fork["resumable"]), ("B", True))
            self.assertEqual([was["conversation"] for was in fork["left"]], ["A"])
            home.write(record, before)
            self.assertEqual(submit(copy), fork)


if __name__ == "__main__":
    unittest.main()
