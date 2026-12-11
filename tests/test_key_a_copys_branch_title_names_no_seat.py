"""Claude's inherited copy titles leave the seat and its pane alone."""
import json, re, time, unittest

from fixtures.akbin import Home, REAL_TMUX, boxable
from fixtures.akseat import Seat


@unittest.skipUnless(REAL_TMUX and boxable(), "tmux and a boxed tick required")
class CopyTitle(unittest.TestCase):
    def test_only_the_seats_own_titles_are_ignored_on_a_copy(self):
        with Home() as home:
            seat = Seat(home, "acme", record={"seen": int(time.time()), "session_title": "former",
                                              "title_conversation": "old"})
            record = home.path / ".agentkit/state/session-acme.json"
            before = record.read_bytes()
            project = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
            for title in ("acme (Branch)", "former (Branch)", "Ledger (Branch)"):
                home.write(f".claude/projects/{project}/conv-acme.jsonl", json.dumps({
                    "type": "custom-title", "sessionId": "conv-acme", "customTitle": title}) + "\n")
                done = home.tick()
                self.assertEqual(done.code, 0, done.err)
                if title != "Ledger (Branch)":
                    self.assertEqual((record.read_bytes(), seat.typed()), (before, ""), title)
            self.assertEqual(json.loads(record.read_text()), {"renamed": "ledger-branch"})


if __name__ == "__main__":
    unittest.main()
