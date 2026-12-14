"""The done checker sees the runs of the seat now under the name, never a gone seat's it took."""

import json
import shlex
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

CREATED = 1793870000


class DeliveryCurrentSeat(unittest.TestCase):
    def test_runs_launched_before_the_seat_was_made_stay_out(self):
        with Home() as home:
            akconfig.write(home, ["opus"], extra='[done_check]\nmodel = "opus"')
            seat = Seat(home, alive=False, record={"created": CREATED})
            home.write(conversation(home, seat), json.dumps(
                {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
                 "message": {"role": "user", "content": "Ship weekly reports."}}) + "\n")
            home.write(".agentkit/state/session-acme-old.json", {"renamed": seat.name})
            fake = fakeadapter.install(home, claude="pass")["claude"]
            fake.behave({**fakeadapter.PASS, "sh": f"cp -r runs {shlex.quote(str(fake.dir))}"})
            runs = {
                # the gone seat's, launched and started before this one was made
                "20261101-0900-reused": {"started_at": CREATED - 60},
                # the gone seat's, queued before this one was made and started after
                "20261101-0901-late": {"queued_at": CREATED - 1, "started_at": CREATED + 60},
                "20261105-1000-same-second": {"started_at": CREATED},
                "20261105-1001-renamed": {"launched_session": "acme-old", "queued_at": CREATED + 5},
                # written before runs were stamped: nothing proves it another seat's
                "20261001-0900-legacy": {},
            }
            for run, fields in runs.items():
                home.write(f".agentkit/runs/{run}/run.json",
                           {"run_id": run, "title": run, "launched_session": seat.name,
                            "state": "pass", "merged": True, **fields})
            done = home.ak("orch", "check", seat.name)
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertEqual(sorted(path.name for path in (fake.dir / "runs").iterdir()),
                             ["20261001-0900-legacy.md", "20261105-1000-same-second.md",
                              "20261105-1001-renamed.md"])


if __name__ == "__main__":
    unittest.main()
