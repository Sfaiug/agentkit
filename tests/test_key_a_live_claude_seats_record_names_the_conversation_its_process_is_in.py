"""A tick sees a Claude seat's copy even when the owner sends no further prompt."""

import json, time, unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import BOXED, REAL_TMUX, Home, owner, rerun_boxed
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation


def client(home, name, before, after):
    seat = Seat(home, name, cwd=home.path / "code", record={"account": "second", "conversation": before})
    home.tmux("respawn-pane", "-k", "-t", seat.pane, "sh", str(home.path / "claude"))
    pid = seat.mark("")["pid"]
    live = {"kind": "interactive", "pid": pid, "sessionId": after,
            "procStart": str(owner(pid)["process_identity"]["ticks"])}
    copy = home.write(conversation(home, seat), "{}\n").with_name(f"{after}.jsonl")
    return home.write(f".claude-second/sessions/{pid}.json", live), live, copy


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class LiveClaudeSeat(unittest.TestCase):
    def test_follow_and_reopen(self):
        with Home() as home:
            akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["second"]}})
            adapter = fakeadapter.install(home, claude="pass")["claude"]
            state = home.write(".agentkit/state/gc.json", {"started_at": time.time()}).parent
            home.write("claude", "read -r line\n")
            path, live, copy = client(home, "acme", "A", "B")

            def tick(expected, contents=None):
                if contents is not None:
                    home.write(path, contents)
                done = home.ak("watch")
                self.assertEqual(done.code, 0, done.out + done.err)
                record = json.loads((state / "session-acme.json").read_text())
                self.assertEqual(record["conversation"], expected)
                return record

            tick("A")  # no transcript yet
            home.write(copy, "{}\n")
            path.rename(path.with_suffix(".json.bak"))
            tick("A")
            path.mkdir()
            tick("A")
            path.rmdir()
            for bad in ("{", dict(live, procStart="0"), dict(live, kind="worker"), dict(live, pid=0),
                        dict(live, cwd=float("nan")), json.dumps(live).ljust(65536) + "x"):
                tick("A", bad)
            _, _, other = client(home, "beta", "C", "D")
            home.write(other, "{}\n")
            path.write_bytes(json.dumps(live).encode()[:-1] + b', "cwd": "/tmp/\xed\xa0\x80"}')
            tick("A")
            self.assertEqual(json.loads((state / "session-beta.json").read_text())["conversation"], "D")
            self.assertEqual(tick("B", live)["id_source"], "claude-hook")
            tick("A", dict(live, sessionId="A"))
            self.assertEqual([was["conversation"] for was in tick("B", live)["left"]], ["A"])
            self.assertEqual(home.tmux("kill-session", "-t", "=acme").code, 0)
            restarted = home.ak("orch", "acme")
            self.assertEqual(restarted.code, 0, restarted.err)
            self.assertEqual(adapter.calls("interactive")[-1]["argv"][2:], ["B"])


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
