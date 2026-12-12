"""Move acme mid-turn from Antigravity to Claude through AK_BIN's popup."""

import contextlib, json, sqlite3, unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_card_answers_antigravity import STEPS, nested, number
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line
import test_key_a_handover_ends_on_what_its_owner_said as owner
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text

SAID = "## Its conversation on gemini\n\n"
RUN = ("run_command", {"CommandLine": "python3 test_upload.py"})
BROKEN = ("read_file", '{"Path":')
DEEP = ("manage_task", "[" * 100_000 + "]" * 100_000)
EDIT = ("edit_file", {"Path": "upload.py", "Target": "send()", "Replacement": "retry()"})


def created(nanos):
    return nested(1, number(1, 1_798_000_000) + number(2, 125_000_000 + nanos))


def user(at, text):
    return 14, created(at), nested(19, nested(2, text.encode()))


def tool(at, name, args):
    text = args if isinstance(args, str) else json.dumps(args)
    call = nested(1, f"call-{at}".encode()) + nested(2, name.encode()) + nested(3, text.encode())
    return [(15, created(at - 1), nested(20, nested(7, call))),
            (132, created(at) + nested(4, call), b"")]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutAntigravityTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    ends_on = owner.AHandoverEndsOnWhatItsOwnerSaid.ends_on

    def moved(self, *steps):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, antigravity="pass", claude="pass")
        akconfig.write(home, ["gemini", "opus"], workers=["gemini"])
        seat = Seat(home, model="gemini", composer=">", screen="antigravity-1.5-working-pane.txt")
        conversation = seat.record["conversation"]
        path = home.write(f".gemini/antigravity-cli/conversations/{conversation}.db", "")
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute(STEPS)
            db.executemany("INSERT INTO steps VALUES (NULL, ?, 3, ?, ?)", steps)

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
        self.handed = state / "handover-acme.md"

    def test_only_calls_after_the_owner_even_one_nanosecond_later(self):
        self.moved(user(-2000, owner.FIRST), *tool(-1, "run_command", {"CommandLine": "ls"}),
                   user(0, owner.SECOND), *tool(1, *RUN), *tool(1000, *BROKEN), *tool(2000, *DEEP),
                   *tool(3000, *EDIT))
        self.assertEqual(self.ends_on(owner.FIRST, owner.SECOND), f"{SAID}**user:** {owner.FIRST}\n\n"
                         f"**user:** {owner.SECOND}\n\n{calls_text(RUN, BROKEN, DEEP, EDIT)}")

    def test_without_an_owner_word_even_identical_calls_are_kept(self):
        self.moved(*tool(12, *RUN), *tool(14, *RUN))
        self.assertEqual(self.handed.read_text(), SAID + calls_text(RUN, RUN))


if __name__ == "__main__":
    unittest.main()
