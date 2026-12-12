"""Move acme mid-turn from Antigravity to Claude through AK_BIN's popup."""

import contextlib, json, sqlite3, unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_card_answers_antigravity import PICKED, STEPS, card, nested, number
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text

SECOND = 1_798_000_000
PROMPT = "Check the upload."
CALLS = [("run_command", {"CommandLine": "python3 test_upload.py"}),
         ("read_file", '{"Path":'), ("manage_task", "[" * 100_000 + "]" * 100_000),
         ("edit_file", {"Path": "upload.py", "Target": "send()", "Replacement": "retry()"})]


def steps():
    yield card(PICKED, SECOND - 60, picked=1)  # answered at SECOND + 250,000,000 ns
    events = [("read_file", {"Path": "old.py"}), PROMPT, *CALLS]
    for nanos, event in enumerate(events, 250_000_001):
        at = nested(1, number(1, SECOND) + number(2, nanos))
        if isinstance(event, str):
            yield 14, at, nested(19, nested(2, event.encode()))
            continue
        name, args = event
        text = args if isinstance(args, str) else json.dumps(args)
        call = nested(1, str(nanos).encode()) + nested(2, name.encode()) + nested(3, text.encode())
        yield 15, at, nested(20, nested(7, call))
        yield 132, at + nested(4, call), b""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutAntigravityTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    def test_only_calls_after_the_newer_prompt_even_when_it_rounds_to_the_card_answer(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, antigravity="pass", claude="pass")
        akconfig.write(home, ["gemini", "opus"], workers=["gemini"])
        seat = Seat(home, model="gemini", composer=">", screen="antigravity-1.5-working-pane.txt")
        conversation = seat.record["conversation"]
        path = home.write(f".gemini/antigravity-cli/conversations/{conversation}.db", "")
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute(STEPS)
            db.executemany("INSERT INTO steps VALUES (NULL, ?, 3, ?, ?)", steps())

        term = Terminal(home, "attach", "--overlay",
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": seat.name, **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == KEYS and "› 4 Hydrogen" in screen)
        term.keys("Down", "Space")
        term.wait("  × Restart")
        term.keys("Down", "Enter")
        state = home.path / ".agentkit/state"
        term.wait(lambda screen: key_line(screen) == KEYS and
                  json.loads((state / "session-acme.json").read_text())["orchestrator"] == "opus")
        handed = (state / "handover-acme.md").read_text()
        self.assertEqual(handed.partition("## What your owner said")[0],
                         f"## Its conversation on gemini\n\n**user:** {PROMPT}\n\n{calls_text(*CALLS)}")


if __name__ == "__main__":
    unittest.main()
