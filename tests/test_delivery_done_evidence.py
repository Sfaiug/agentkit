"""What the done checker sees for a revised request before and after ak confirms it live."""

import json
import shlex
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation


class DeliveryDoneEvidence(unittest.TestCase):
    def test_merged_run_before_and_after_live_confirmation(self):
        with Home() as home:
            akconfig.write(home, ["opus"], extra='[done_check]\nmodel = "opus"')
            seat = Seat(home, alive=False)
            asks = ("Go live with daily upload reports.", "Make the reports weekly instead.")
            home.write(conversation(home, seat), "".join(
                json.dumps({"type": "user", "timestamp": f"2026-11-05T10:0{n}:00Z",
                            "message": {"role": "user", "content": text}}) + "\n"
                for n, text in enumerate(asks)))
            fake = fakeadapter.install(home, claude="pass")["claude"]
            fake.behave({**fakeadapter.PASS,
                         "sh": f'cp "$1" owner/*.md runs/*.md {shlex.quote(str(fake.dir))}'})
            run = "20261105-1010-weekly-reports"
            pr = "https://github.com/acme/widget/pull/7"
            home.write(f".agentkit/runs/{run}/task.md", "Send weekly upload reports.")

            state = {"run_id": run, "title": "Weekly reports", "launched_session": seat.name,
                     "state": "pass", "merged": True, "pr": pr, "deployed_at": 1793874000}

            def check(expected):
                home.write(f".agentkit/runs/{run}/run.json", state)
                done = home.ak("orch", "check", seat.name)
                self.assertEqual(done.code, 0, done.out + done.err)
                lines = (fake.dir / f"{run}.md").read_text().splitlines()
                for line in ("state: pass", "merged: yes", f"live_at: {expected}", f"PR: {pr}",
                             "Send weekly upload reports."):
                    self.assertIn(line, lines)

            check("unknown")
            state["live_at"] = 1793874600
            check(state["live_at"])
            for n, text in enumerate(asks, 1):
                self.assertEqual((fake.dir / f"{n}.md").read_text(), text)
            prompt = " ".join((fake.dir / "prompt.md").read_text().split())
            self.assertIn("A merge alone cannot prove a change is live", prompt)
            self.assertIn("A later revision replaces the earlier ask", prompt)


if __name__ == "__main__":
    unittest.main()
