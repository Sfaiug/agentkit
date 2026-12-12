"""Claude's inherited copy titles leave the seat and its pane alone."""
import json, re, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit.harness import claude

from fixtures.akbin import Home, REAL_TMUX, boxable
from fixtures.akseat import Seat


@unittest.skipUnless(REAL_TMUX and boxable(), "tmux and a boxed tick required")
class CopyTitle(unittest.TestCase):
    def test_a_title_ending_as_claude_codes_copies_do_names_no_seat(self):
        with Home() as home:
            seat = Seat(home, "acme", record={"seen": int(time.time()), "session_title": "former",
                                              "title_conversation": "old"})
            record = home.path / ".agentkit/state/session-acme.json"
            before = record.read_bytes()
            project = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
            for title in ("Ledger (Branch 1)", "Ledger (Branch 02)", "Ledger (Branch) notes", None):
                self.assertFalse(claude.inherited_title(title), title)
            for title in ("acme (Branch)", "Ledger of March (Branch)", "Ledger of March (Branch 4)",
                          "Ledger of March (Branch 12)", "Ledger (Branch x)"):
                home.write(f".claude/projects/{project}/conv-acme.jsonl", json.dumps({
                    "type": "custom-title", "sessionId": "conv-acme", "customTitle": title}) + "\n")
                done = home.tick()
                self.assertEqual(done.code, 0, done.err)
                if title != "Ledger (Branch x)":
                    self.assertEqual((record.read_bytes(), seat.typed()), (before, ""), title)
            self.assertEqual(json.loads(record.read_text()), {"renamed": "ledger-branch-x"})


if __name__ == "__main__":
    unittest.main()
