"""Move acme from Muse to Claude mid-turn through the popup. Its handover keeps just the
calls Muse committed after the owner's steer, in session and batch order."""

import json
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text
from test_key_muse_seat_usage_by_type import SESSION, line
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutMuseTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    ends_on = owner_said.AHandoverEndsOnWhatItsOwnerSaid.ends_on

    def test_only_calls_since_the_last_owner_message(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, muse="pass", claude="pass")
        akconfig.write(home, ["spark", "opus"], workers=["spark"])
        Seat(home, "acme", model="spark", screen="muse-working-pane.txt",
             record={"id_source": "muse-hook", "conversation": SESSION})
        first, steer = "Find the upload page.", "Run its tests too."
        committed = "assistant_tool_calls_committed"
        raw = ['{"command":NaN}', '{"command":' + "[" * 1200]
        raw += ['{"command":"ls","timeout_ms":' + n + "}"
                for n in ("1e309", "1e-500", "1.0000000000000001")]
        events = [
            {"kind": "started", "prompt": first},
            {"kind": committed, "tool_calls": [
                {"name": "bash", "call_id": "old", "args": '{"command":"ls templates"}'}]},
            {"kind": "inbox_item_drained", "delivery_snapshot": {
                "source": {"source": "user_steer"}, "body": steer}},
            {"kind": committed, "tool_calls": [
                {"name": "read_file", "call_id": "page", "args": '{"path":"templates/upload.html"}'},
                {"name": "bash", "call_id": "broken", "args": "echo missing braces"}]},
            {"kind": "tool_result_batch_committed", "results": [{"call_id": "page"}]},
            {"kind": committed, "tool_calls": [
                {"name": "bash", "call_id": f"raw-{i}", "args": text} for i, text in enumerate(raw)]},
            {"kind": committed, "tool_calls": [
                {"name": "bash", "call_id": "tests",
                 "args": '{"command":"python3 test_upload.py","timeout_ms":1.25e3}'}]}]
        home.write(f".local/share/muse/sessions/2026/11/19/{SESSION}/session.jsonl", "".join(
            json.dumps(line(SESSION, n / 10, event)) + "\n" for n, event in enumerate(events)))

        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": "acme", **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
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
        self.assertEqual(
            self.ends_on(first, steer),
            f"## Its conversation on spark\n\n**user:** {first}\n\n**user:** {steer}\n\n"
            + calls_text(("read_file", {"path": "templates/upload.html"}),
                         ("bash", "echo missing braces"), *(("bash", text) for text in raw),
                         ("bash", {"command": "python3 test_upload.py", "timeout_ms": 1250.0})))


if __name__ == "__main__":
    unittest.main()
