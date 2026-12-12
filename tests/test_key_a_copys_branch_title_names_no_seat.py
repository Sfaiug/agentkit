"""Claude's copy titles name no seat: the tick types the seat's own name over them."""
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
            project = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
            transcript = home.write(f".claude/projects/{project}/conv-acme.jsonl", "")

            def tick(title):
                # Appended, as Claude Code adds a title: ak reads a transcript that grew from
                # where it stopped, so a longer line written over a shorter one never reaches it.
                with transcript.open("a") as out:
                    out.write(json.dumps({"type": "custom-title", "sessionId": "conv-acme",
                                          "customTitle": title}) + "\n")
                done = home.tick()
                self.assertEqual(done.code, 0, done.err)

            typed = []
            for title in ("acme (Branch)", "Ledger of March (Branch)",
                          "Ledger of March (Branch 4)", "Ledger of March (Branch 12)"):
                tick(title)
                typed.append("/rename acme")
                self.assertEqual(seat.wait_lines(len(typed)), typed, title)
                self.assertNotIn("renamed", json.loads(record.read_text()), title)
                tick("acme")    # the title took
                tick("acme")
                self.assertEqual(seat.lines(), typed, title)
            # Each title that only resembles a copy's, with the name it gives the seat.
            for title, named in (("Ledger (Branch 1)", "ledger-branch-1"),
                                 ("Ledger (Branch 02)", "ledger-branch-02"),
                                 ("Ledger (Branch) notes", "ledger-branch-notes"),
                                 ("Ledger (Branch x)", "ledger-branch-x")):
                tick(title)
                # The seat's first name leads to its newest, however often it is renamed.
                self.assertEqual(json.loads(record.read_text()), {"renamed": named}, title)


if __name__ == "__main__":
    unittest.main()
