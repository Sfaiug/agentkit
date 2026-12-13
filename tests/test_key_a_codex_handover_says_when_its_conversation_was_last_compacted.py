"""Move acme from Codex to Claude through ak's popup with a Codex 0.177.4 rollout."""

from datetime import datetime
import json, unittest

from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akseat import Seat
import test_key_a_handover_ends_on_what_its_owner_said as owner
from test_key_a_running_codex_turn_unparks_its_login import entry
import test_key_effort_and_apply_switch_in_place as switch

THREAD, TOKEN = "019a6043-9e6d-7f32-a041-5dbc8e3f6a01", "a" * 32
AT = datetime.fromisoformat("2026-12-13T00:18:41.512Z").timestamp()
FIRST, NEXT = owner.FIRST, "Test it too."
ADDED, TESTED = "The button is there.", "The retry test passes."
SINCE = f"**user:** {NEXT}\n\n**astra:** {TESTED}\n\n"
SAID = f"## Its conversation on astra\n\n**user:** {FIRST}\n\n**astra:** {ADDED}\n\n" + SINCE
STOOD = (SAID + "## Where it stood when last compacted\n\n### 2026-12-13 00:18\n{}\n\n"
         "### Said since\n\n" + SINCE)
ENCRYPTED = ("Codex keeps this summary encrypted: it cannot be read here. "
             "What was said before it is in the conversation above.")


def exchange(at, turn, prompt, answer):
    for kind, part, text in (("UserMessage", "text", prompt), ("AgentMessage", "Text", answer)):
        yield entry(at, "event_msg", type="item_completed", thread_id=THREAD, turn_id=turn,
                    item={"type": kind, "id": f"{turn}-{kind}",
                          "content": [{"type": part, "text": text}]})


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACodexHandoverSaysWhenItsConversationWasLastCompacted(unittest.TestCase):
    Switch = switch.SwitchInPlace
    setUp, terminal, record = Switch.setUp, Switch.terminal, Switch.record
    ends_on = owner.AHandoverEndsOnWhatItsOwnerSaid.ends_on

    def moved(self, *between):
        home = self.home
        akconfig.write(home, ["astra", "opus"], workers=["astra"])
        rollout = home.path / f".codex/sessions/2026/12/13/rollout-2026-12-13T00-15-41-{THREAD}.jsonl"
        seat = Seat(home, "acme", model="astra", screen="codex-prompt-pane.txt", composer="›",
                    record={"codex_launch": TOKEN, "conversation": THREAD, "transcript": str(rollout)})
        home.write(f".agentkit/state/codex-launch-{TOKEN}.json", {"launch": TOKEN, "cwd": str(seat.cwd)})
        lines = (entry(AT - 180, "session_meta", id=THREAD, cwd=str(seat.cwd),
                       thread_source="user", cli_version="0.177.4"),
                 *exchange(AT - 120, "turn-1", FIRST, ADDED), *between,
                 *exchange(AT, "turn-2", NEXT, TESTED))
        home.write(rollout, "".join(json.dumps(line) + "\n" for line in lines))
        term = self.terminal("attach", "--overlay", AGENTKIT_SESSION=seat.name)
        term.wait("esc leave")
        term.keys("c", "Down", "Space")
        term.wait("  × Restart")
        term.keys("Down", "Enter")
        term.wait(lambda screen: "esc back" in screen and self.record(seat.name)["orchestrator"] == "opus")
        self.handed = home.path / ".agentkit/state/handover-acme.md"
        return self.ends_on(FIRST, NEXT)

    def test_encrypted_summary_marks_the_boundary_even_with_turns_in_the_same_millisecond(self):
        history = [{"type": "compaction", "encrypted_content": "opaque"}]
        self.assertEqual(self.moved(entry(AT, "compacted", message="", replacement_history=history)),
                         STOOD.format(ENCRYPTED))

    def test_plain_summary_is_kept_whole(self):
        text = "## Done\n- Added the retry button.\n"
        self.assertEqual(self.moved(entry(AT, "compacted", message=text, replacement_history=[])),
                         STOOD.format(text))

    def test_whitespace_is_still_a_nonempty_message(self):
        self.assertEqual(self.moved(entry(AT, "compacted", message=" \n")), STOOD.format(" \n"))

    def test_malformed_lines_leave_the_last_valid_compaction_in_place(self):
        self.assertEqual(self.moved(entry(AT - 60, "compacted", message="Earlier"),
                                    entry(AT, "compacted", message=None),
                                    {**entry(AT + 60, "compacted"), "payload": []},
                                    {**entry(AT, "compacted"), "timestamp": 10**30},
                                    {**entry(AT, "compacted", message="Undated"), "timestamp": "?"}),
                         STOOD.format(ENCRYPTED))

    def test_never_compacted(self):
        self.assertEqual(self.moved(), SAID)


if __name__ == "__main__":
    unittest.main()
