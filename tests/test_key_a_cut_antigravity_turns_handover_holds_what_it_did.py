import contextlib, json, sqlite3, unittest

from fixtures import akbin, akconfig, akseat, akterm, fakeadapter
import test_key_a_handover_ends_on_what_its_owner_said as owner
import test_key_effort_and_apply_switch_in_place as switch
from test_key_card_answers_antigravity import PICKED, STEPS, card, nested, number
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text

EPOCH, SAID = 1_798_000_000, "## Its conversation on gemini\n\n"
RUN = ("run_command", {"CommandLine": "python3 test_upload.py"})
CALLS = [RUN, ("read_file", '{"Path":'), ("manage_task", "[" * 100_000 + "]" * 100_000),
         ("edit_file", {"Path": "upload.py", "Target": "send()", "Replacement": "retry()"})]


def steps(events):
    for nanos, event in enumerate(events, 250_000_001):  # one ns after card()'s answer
        at = nested(1, number(1, EPOCH) + number(2, nanos))
        if isinstance(event, str):
            yield 14, at, nested(19, nested(3, nested(1, event.encode())))
            continue
        name, args = event
        text = args if isinstance(args, str) else json.dumps(args)
        call = nested(1, str(nanos).encode()) + nested(2, name.encode()) + nested(3, text.encode())
        yield 15, at, nested(20, nested(7, call))
        yield 132, at + nested(4, call), b""


@unittest.skipUnless(akbin.REAL_TMUX, "no tmux installed")
class ACutAntigravityTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    ends_on = owner.AHandoverEndsOnWhatItsOwnerSaid.ends_on
    record = switch.SwitchInPlace.record

    def moved(self, *events, prior=(), sent=()):
        self.home = home = self.enterContext(akbin.Home())
        fakeadapter.install(home, antigravity="pass", claude="pass")
        akconfig.write(home, ["gemini", "opus"], workers=["gemini"])
        seat = akseat.Seat(home, model="gemini", composer=">", screen="antigravity-1.5-working-pane.txt")
        path = home.write(f".gemini/antigravity-cli/conversations/{seat.record['conversation']}.db", "")
        home.write(".gemini/antigravity-cli-acme/history.jsonl", "".join(json.dumps(
            {"conversationId": seat.record["conversation"], "timestamp": (EPOCH + at) * 1000,
             "display": text, **more}) + "\n" for at, (text, more) in enumerate(sent)))
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute(STEPS)
            db.executemany("INSERT INTO steps VALUES (NULL, ?, 3, ?, ?)", [*prior, *steps(events)])

        term = akterm.models_page(self, home, seat.name, env={"NO_COLOR": "1", **switch.OFFLINE})
        term.keys("Down", "Space")
        term.wait("  × Restart")
        term.keys("Down", "Enter")
        term.wait(lambda screen: "esc back" in screen and self.record(seat.name)["orchestrator"] == "opus")
        self.handed = home.path / ".agentkit/state/handover-acme.md"

    def test_calls_one_nanosecond_either_side_of_a_rounded_owner_time(self):
        self.moved(owner.FIRST, ("read_file", {"Path": "old.py"}), owner.SECOND, *CALLS)
        self.assertEqual(self.ends_on(owner.FIRST, owner.SECOND), f"{SAID}**user:** {owner.FIRST}\n\n"
                         f"**user:** {owner.SECOND}\n\n{calls_text(*CALLS)}")

    def test_a_prompt_just_after_a_card_sets_the_cutoff(self):
        self.moved(RUN, owner.SECOND, *CALLS, prior=[card(PICKED, EPOCH - 60, picked=1)])
        self.assertIn(calls_text(*CALLS) + "## What your owner said", self.handed.read_text())

    def test_a_line_sent_while_it_worked_and_never_read_comes_last(self):
        self.moved(owner.FIRST, *CALLS, sent=[
            (owner.FIRST, {}), (owner.SECOND, {}), ("/usage", {"type": "slash_command"}),
            ("Not to this one.", {"conversationId": "another"})])
        self.assertRegex(self.handed.read_text().rpartition(owner.OWNER)[2], (
            rf"^### \S+ \S+\n{owner.FIRST}\n\n### \S+ \S+ · sent while gemini worked, which never "
            rf"read it\n{owner.SECOND}\n\n$"))

    def test_without_an_owner_word_even_identical_calls_are_kept(self):
        self.moved(RUN, RUN)
        self.assertEqual(self.handed.read_text(), SAID + calls_text(RUN, RUN))


if __name__ == "__main__":
    unittest.main()
