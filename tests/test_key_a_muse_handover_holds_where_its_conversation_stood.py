"""A seat moved from Muse to another harness's model finds, in its handover file, the summary its
last installed compaction left its conversation, dated, and only the turns after it.  Black-box:
`AK_BIN`'s popup moves acme from Muse to Claude, its session logged as Muse 1.4.28 logs one."""

import json
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_muse_seat_usage_by_type import SESSION, T0, line
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line

FIRST, SECOND, THIRD = owner_said.FIRST, "Email me a receipt too.", owner_said.THIRD
ADDED, MAILED, KEPT = "The button is there.", "Receipts go out.", "They stay a year."
SUMMARY = "## Primary Request And Intent\n- A retry button on the upload page.\n"
LATER = "## Primary Request And Intent\n- Receipts, emailed after every upload.\n"


def asked(text):
    return {"kind": "started", "prompt": text}


def answered(text):
    return {"kind": "assistant_message_committed", "text": text}


def candidate(text, status="succeeded"):
    return {"kind": "context_compaction_candidate", "status": status,
            "replacement": text and {"kind": "summary_text", "text": text}}


def installed(text):
    return {**candidate(text), "kind": "context_compaction_installed"}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMuseHandoverHoldsWhereItsConversationStood(unittest.TestCase):
    ends_on = owner_said.AHandoverEndsOnWhatItsOwnerSaid.ends_on

    def stood(self, *events):
        """The section acme's handover holds, or "", once moved off the Muse session that logged
        `events`, a minute apart."""
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, muse="pass", claude="pass")
        akconfig.write(home, ["spark", "opus"], workers=["spark"])
        Seat(home, "acme", model="spark", screen="muse-prompt-pane.txt",
             record={"id_source": "muse-hook", "conversation": SESSION})
        home.write(f".local/share/muse/sessions/2026/11/19/{SESSION}/session.jsonl", "".join(
            json.dumps(line(SESSION, n * 60, event)) + "\n" for n, event in enumerate(events)))
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": "acme", **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == KEYS and "› Spark" in screen)
        term.keys("Down", "Space")
        term.wait("Restart acme on Opus 5.5?")
        term.keys("Down", "Enter")
        state = home.path / ".agentkit/state"
        term.wait(lambda screen: key_line(screen) == KEYS and
                  json.loads((state / "session-acme.json").read_text())["orchestrator"] == "opus")
        self.handed = state / "handover-acme.md"
        before = self.ends_on(*(event["prompt"] for event in events if "prompt" in event))
        return "".join(before.partition("## Where it stood when last compacted\n\n")[1:])

    def test_compacted_twice_it_holds_the_second_summary_and_the_turns_after_it(self):
        at = time.strftime("%Y-%m-%d %H:%M", time.gmtime(T0 + 7 * 60))    # the home's zone is UTC
        self.assertEqual(
            self.stood(asked(FIRST), answered(ADDED), candidate(SUMMARY), installed(SUMMARY),
                       asked(SECOND), answered(MAILED), candidate(LATER), installed(LATER),
                       answered("Nothing is left."),    # a second final, never shown
                       asked(THIRD), answered(KEPT)),
            f"## Where it stood when last compacted\n\n### {at}\n{LATER}\n\n"
            f"### Said since\n\n**user:** {THIRD}\n\n**spark:** {KEPT}\n\n")

    def test_a_candidate_that_never_installed_leaves_none(self):
        self.assertEqual(self.stood(asked(FIRST), answered(ADDED), candidate(SUMMARY),
                                    candidate(None, "running"), asked(SECOND)), "")

    def test_never_compacted_it_holds_none(self):
        self.assertEqual(self.stood(asked(FIRST), answered(ADDED)), "")

    def test_a_last_compaction_holding_no_text_hands_on_no_older_one(self):
        self.assertEqual(self.stood(asked(FIRST), installed(SUMMARY), asked(SECOND),
                                    installed(None)), "")


if __name__ == "__main__":
    unittest.main()
