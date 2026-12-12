"""Claude's inherited copy titles leave the seat and its pane alone."""
import json, re, time, unittest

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
            transcript = home.write(f".claude/projects/{project}/conv-acme.jsonl", "")
            # Each title with the name it gives the seat, none where it ends as a copy's does.
            for title, named in (("acme (Branch)", None), ("Ledger of March (Branch)", None),
                                 ("Ledger of March (Branch 4)", None),
                                 ("Ledger of March (Branch 12)", None),
                                 ("Ledger (Branch 1)", "ledger-branch-1"),
                                 ("Ledger (Branch 02)", "ledger-branch-02"),
                                 ("Ledger (Branch) notes", "ledger-branch-notes"),
                                 ("Ledger (Branch x)", "ledger-branch-x")):
                # Appended, as Claude Code adds a title: ak reads a transcript that grew from
                # where it stopped, so a longer line written over a shorter one never reaches it.
                with transcript.open("a") as out:
                    out.write(json.dumps({"type": "custom-title", "sessionId": "conv-acme",
                                          "customTitle": title}) + "\n")
                done = home.tick()
                self.assertEqual(done.code, 0, done.err)
                if named:
                    # The seat's first name leads to its newest, however often it is renamed.
                    self.assertEqual(json.loads(record.read_text()), {"renamed": named}, title)
                else:
                    self.assertEqual((record.read_bytes(), seat.typed()), (before, ""), title)


if __name__ == "__main__":
    unittest.main()
