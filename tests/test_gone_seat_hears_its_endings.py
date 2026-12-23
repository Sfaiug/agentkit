"""What ends while nobody is in the seat that launched it is that seat's to hear, and nobody else's.

A seat that went on its own is reopened to hear it, one long gone where it waits on it.  One its
owner closed, or whose record ak cannot read, hears it once it is back.  Where nothing is left of
the seat it stays in the lists.
No notice asks the owner in the seat's name: on 18 Dec 2026 nine jobs ended in seats nobody was
in, and each left a question among those its seat had yet to have answered.
Black-box, as tests/test_key_a_waited_ending_reopens_its_seat.py.
"""

import json
import re
import shlex
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import PANE, Seat
from test_key_revive_seat import PROXIES

GONE, CLOSED, TORN, WAITS, NOTHING = "acme", "beta", "gamma", "delta", "epsilon"


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class GoneSeatHearsItsEndings(unittest.TestCase):
    def record(self, kind, name):
        return json.loads((self.home.path / f".agentkit/{kind}s/{kind}-{name}/{kind}.json")
                          .read_text())

    def tick(self):
        done = self.home.ak("watch", boxed=True)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual([path.name for path in
                          (self.home.path / ".agentkit/state").glob("notify-*.json")], [])
        return done.out

    def told(self, name):
        """That the seat was told of its job and its run, each once."""
        lines = self.seats[name].wait_lines(2)
        self.assertEqual(len(lines), 2, lines)
        for word in (f"job job-{name}: 1 task needs you", f"run-{name}"):
            self.assertEqual(sum(word in line for line in lines), 1, lines)

    def test_each_ending_is_its_seats_alone(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        probe = self.enterContext(socket.socket())
        probe.bind(("127.0.0.1", 0))    # a port nobody listens on: the tick reaches no board
        home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"),
                        GIT_ALLOW_PROTOCOL="file")
        akconfig.write(home, ["opus"])
        # a session of the owner's own keeps the tmux server, and the seats a tick opens, up
        kept = home.tmux("-f", "/dev/null", "new-session", "-d", "-s", "notes", "sleep 3600")
        self.assertEqual(kept.code, 0, kept.err)
        fake = fakeadapter.install(home, claude="pass")["claude"]
        self.seats = {}
        for n, name in enumerate((GONE, CLOSED, TORN, WAITS)):
            talk = f"7c2d1e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5{n}"
            seat = self.seats[name] = Seat(home, name, alive=False, record={"conversation": talk})
            # where Claude files a workspace's conversations: one it has opened is resumed
            folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
            home.write(f".claude/projects/{folder}/{talk}.jsonl",
                       '{"type":"user","message":{"role":"user","content":"hello"}}\n')
            fake.answer("interactive", shlex.join([sys.executable, str(PANE), str(seat.screen_file),
                                                   str(seat.typed_file)]), given=(talk,))
        for name in (GONE, CLOSED, TORN, WAITS, NOTHING):
            home.write(f".agentkit/jobs/job-{name}/job.json", {
                "job_id": f"job-{name}", "seat": name, "finished_at": time.time() - 60, "tasks": [],
                "handback_pending": f"job job-{name}: 1 task needs you. Decide the next step."})
            home.write(f".agentkit/runs/run-{name}/run.json", {
                "run_id": f"run-{name}", "title": f"fix {name}", "launched_session": name,
                "state": "fail", "verdict": "FAIL", "finished_at": time.time() - 60})
        self.assertEqual(home.ak("orch", "stop", CLOSED).code, 0)
        home.write(f".agentkit/state/session-{TORN}.json", [])
        home.write(f".agentkit/state/session-{WAITS}.json",
                   {**self.seats[WAITS].record, "exited_since": time.time() - 9999})
        home.write(f".agentkit/state/seat-{WAITS}.json",
                   {"wait": {"kind": "job", "on": f"job-{WAITS}", "at": time.time() - 9999}})

        for _ in range(2):      # the second has nothing new to tell
            self.tick()
        self.told(GONE)
        for name in (CLOSED, TORN):
            self.assertTrue(self.record("job", name)["handback_pending"], name)
            self.assertTrue(self.record("run", name)["handback_pending"], name)
            self.assertNotEqual(home.tmux("has-session", "-t", f"={name}").code, 0, name)
        self.assertNotIn("handback_pending", self.record("job", NOTHING))
        self.assertTrue(self.record("run", NOTHING)["reported"])

        # its owner opens the one again, and the other's record can be read again
        back = home.ak("orch", CLOSED, tty=True)
        self.assertEqual(back.code, 0, back.out + back.err)
        home.write(f".agentkit/state/session-{TORN}.json", self.seats[TORN].record)
        for _ in range(2):
            self.tick()
        for name in (CLOSED, TORN, WAITS):
            self.told(name)


if __name__ == "__main__":
    unittest.main()
