"""Move acme from Codex to Grok mid-turn through the popup. Its handover includes calls
from the millisecond its owner last wrote, even one recorded before the owner's line."""

import json, time, unittest, uuid

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from fixtures.hookdrive import Hooks
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_running_codex_turn_unparks_its_login import entry, said
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line, rows

SEAT, FIRST = "acme", owner_said.FIRST
EARLIER, RUN = "tools.exec_command({cmd: 'ls'})", "await tools.exec_command({cmd: 'make test'})"
PATCH = 'tools.apply_patch("*** Begin Patch\\n*** Update File: upload.html\\n*** End Patch")'
WAIT, TORN = {"timeout_ms": 30000}, '{"message": "check'
DEEP = '{"x":' + "[" * 10000 + "]" * 10000 + "}"     # valid JSON beyond the parser's depth


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutCodexTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    ends_on = owner_said.AHandoverEndsOnWhatItsOwnerSaid.ends_on

    def test_moved_mid_turn_it_holds_each_call_dated_since_its_owner_wrote(self):
        home = Home()
        self.addCleanup(home.close)
        grok = fakeadapter.install(home, codex="pass", grokbuild="pass")["grokbuild"]
        akconfig.write(home, ["astra", "grok"], workers=["astra"])
        token, thread, at = uuid.uuid4().hex, str(uuid.uuid4()), int(time.time()) - 9.5
        rollout = home.path / f".codex/sessions/rollout-2026-12-12T10-00-00-{thread}.jsonl"
        seat = Seat(home, SEAT, model="astra", screen="codex-prompt-pane.txt", composer="›",
                    record={"codex_launch": token, "conversation": thread, "transcript": str(rollout)})
        grok.answer("interactive", seat.pane_command("grok-prompt-pane.txt", "│ ❯"))
        home.write(f".agentkit/state/codex-launch-{token}.json", {"launch": token, "cwd": str(seat.cwd)})
        lines = (
            entry(at - 60, "session_meta", id=thread, cwd=str(seat.cwd), thread_source="user"),
            entry(at - 30, "response_item", type="custom_tool_call", name="exec", input=EARLIER),
            entry(at, "response_item", type="custom_tool_call", name="exec", input=RUN),
            said(at, FIRST),
            entry(at - 0.001, "response_item", type="function_call", name="wait", arguments="{}"),
            entry(at + 1, "event_msg", type="item_completed", item={"type": "CommandExecution"}),
            entry(at + 1, "response_item", type="custom_tool_call_output", output="ok"),
            entry(at + 2, "response_item", type="function_call", name="wait", arguments=json.dumps(WAIT)),
            entry(at + 3, "response_item", type="function_call", name="spawn_agent", arguments=TORN),
            entry(at + 4, "response_item", type="function_call", name="wait", arguments=DEEP),
            entry(at + 5, "response_item", type="custom_tool_call", name="exec", input=PATCH))
        home.write(rollout, "".join(json.dumps(line) + "\n" for line in lines))
        began = Hooks(home, "codex").fire("UserPromptSubmit", {"prompt": FIRST}, seat=SEAT,
                                          pane=seat, finished=True)
        self.assertEqual(began.code, 0, began.err)
        home.tmux("resize-window", "-t", f"={SEAT}:", "-x", "118", "-y", "40")  # as wide as Grok's
        self.handed = home.path / f".agentkit/state/handover-{SEAT}.md"
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": SEAT, **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == KEYS and "› 6 Astra" in screen)
        term.keys("Down", "Space")      # grok's orchestrator mark, then its restart
        term.wait(lambda screen: "  × Restart" in rows(screen))
        term.keys("Down", "Enter")
        term.wait(lambda _: "│ ❯" in home.tmux("capture-pane", "-p", "-t", f"={SEAT}:").out)
        term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.ends_on(FIRST), f"## Its conversation on astra\n\n**user:** {FIRST}\n\n"
                         + calls_text(("exec", RUN), ("wait", WAIT), ("spawn_agent", TORN),
                                      ("wait", DEEP), ("exec", PATCH)))


if __name__ == "__main__":
    unittest.main()
