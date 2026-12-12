"""A seat follows Claude Code's cross-account copy and reopens it after a restart."""

import json
import shlex
import unittest
import uuid

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import Hooks, conversation


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ClaudeSeatFollowsCopy(unittest.TestCase):
    def test_only_the_interactive_fork_changes_what_reopens(self):
        with Home() as home:
            akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["second"]}})
            adapter = fakeadapter.install(home, claude="pass")["claude"]
            original, copy, other = (str(uuid.uuid4()) for _ in range(3))
            seat = Seat(home, record={"account": "second", "conversation": original})
            folder = conversation(home, seat).parent
            hooks = Hooks(home)

            def report(sid, event="SessionStart", **fields):
                turn = '{"type":"user","message":{"role":"user","content":"hi"}}\n'
                path = home.write(folder / f"{sid}.jsonl", turn)
                return dict(fields, hook_event_name=event, session_id=sid, transcript_path=str(path))

            other_fork = report(other, source="fork")
            script = []
            for payload in (report(original, source="resume"), report(original, "SessionEnd"),
                            report(copy, source="fork"), dict(other_fork, agent_id="helper")):
                data = shlex.quote(json.dumps(payload))
                for command in hooks.commands(payload["hook_event_name"], payload.get("source")):
                    script.append(f"printf '%s' {data} | sh -c {shlex.quote(command)}")
            client = home.write("claude", "\n".join(script) + "\ntmux wait-for -S copied\nread -r line\n")
            started = home.tmux("respawn-pane", "-k", "-t", seat.pane, "sh", "-e", str(client))
            self.assertEqual(started.code, 0, started.err)
            self.assertEqual(home.tmux("wait-for", "copied").code, 0)
            record = home.path / ".agentkit/state/session-acme.json"
            moved = json.loads(record.read_text())
            self.assertEqual(moved["conversation"], copy)
            self.assertTrue(moved["resumable"])
            self.assertEqual([was["conversation"] for was in moved["left"]], [original])
            outside = hooks.fire("SessionStart", other_fork, pane=seat)
            self.assertEqual(outside.code, 0, outside.err)
            self.assertEqual(json.loads(record.read_text()), moved)
            self.assertEqual(home.tmux("kill-session", "-t", "=acme").code, 0)
            restarted = home.ak("orch", "acme")
            self.assertEqual(restarted.code, 0, restarted.err)
            self.assertEqual(adapter.calls("interactive")[-1]["argv"][2:], [copy])


if __name__ == "__main__":
    unittest.main()
