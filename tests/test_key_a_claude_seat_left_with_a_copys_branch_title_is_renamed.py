"""A Claude seat whose conversation keeps a copy's Branch title is typed its name three times."""
import json, re, time, unittest

from fixtures.akbin import Home, REAL_TMUX, boxable
from fixtures.akseat import Seat


@unittest.skipUnless(REAL_TMUX and boxable(), "tmux and a boxed tick required")
class BranchTitleRenamed(unittest.TestCase):
    def test_three_ticks_type_the_seats_name_and_a_fourth_nothing(self):
        with Home() as home:
            seat = Seat(home, "acme", record={"seen": int(time.time())})
            project = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
            home.write(f".claude/projects/{project}/conv-acme.jsonl", json.dumps(
                {"type": "custom-title", "sessionId": "conv-acme",
                 "customTitle": "Ledger of March (Branch)"}) + "\n")
            for tries in (1, 2, 3, 3):
                done = home.tick()
                self.assertEqual(done.code, 0, done.err)
                self.assertEqual(seat.wait_lines(tries), ["/rename acme"] * tries)


if __name__ == "__main__":
    unittest.main()
