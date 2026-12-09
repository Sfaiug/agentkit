"""A seat moved to another harness's model in the middle of a turn finds, in its handover file,
each tool call that turn made since the last message typed into it, as its harness recorded it:
what is done already, which its conversation as its harness reads it back leaves out.  Black-box:
`AK_BIN`'s popup moves a seat from Claude to Grok as
test_key_a_handover_ends_on_what_its_owner_said.py moves one, its conversation written as Claude
Code writes one."""

from datetime import datetime, timedelta, timezone
import itertools
import json
import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.hookdrive import Hooks, conversation
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, SECOND, THIRD, line
from test_key_seat_switches_in_place import SEAT

LISTED = {"command": "ls templates", "description": "List the templates"}
ANSWER = "The upload page is templates/upload.html."
RUN = {"command": "python3 -m unittest tests/test_upload.py", "description": "Run its tests"}
EDIT = {"file_path": "templates/upload.html", "old_string": "</form>",
        "new_string": "<button>Retry</button></form>", "replace_all": False}
SAID = "## Its conversation on opus\n\n" + "".join(
    f"**{who}:** {text}\n\n" for who, text in (("user", FIRST), ("opus", ANSWER), ("user", SECOND)))
IDS = itertools.count()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AHandoverHoldsWhatACutTurnWasDoing(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on

    def model(self, *parts):
        """A line of the model's holding `parts`, then each tool call's result, as Claude Code
        writes them."""
        with conversation(self.home, self.seat).open("a") as kept:
            kept.write(line(type="assistant", message={
                "model": "claude-opus-5-5", "role": "assistant", "content": list(parts)}))
            for part in parts:
                if part["type"] == "tool_use":
                    kept.write(line(type="user", message={"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": part["id"], "content": "ok"}]}))

    def ran(self, *calls):
        for name, given in calls:
            self.model({"type": "tool_use", "id": f"toolu_{next(IDS)}", "name": name,
                        "input": given})

    def said_on_claude(self, *second):
        """A prompt, a command run, an answer, the turn's end, then a second prompt and the calls
        `second`, its turn still in flight."""
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        self.ran(("Bash", LISTED))
        self.model({"type": "text", "text": ANSWER})
        self.ended(hooks)
        hooks.prompt(SECOND, self.seat)
        self.ran(*second)
        return hooks

    def ended(self, hooks):
        fired = hooks.fire("Stop", {"background_tasks": [], "last_assistant_message": ANSWER},
                           seat=SEAT, pane=self.seat, finished=True)
        self.assertEqual(fired.code, 0, fired.out + fired.err)

    def test_moved_mid_turn_it_holds_that_turns_calls_before_its_owner(self):
        self.said_on_claude(("Bash", RUN), ("Edit", EDIT))
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST, SECOND), f"{SAID}## What its cut turn did\n\n"
                         f"Bash\n{json.dumps(RUN)}\n\nEdit\n{json.dumps(EDIT)}\n\n")

    def test_moved_between_turns_it_holds_no_call(self):
        self.ended(self.said_on_claude(("Bash", RUN), ("Edit", EDIT)))
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST, SECOND), SAID)

    def test_moved_mid_turn_before_any_call_it_holds_none(self):
        self.said_on_claude()
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST, SECOND), SAID)

    def test_a_prompt_queued_mid_turn_keeps_the_calls_made_once_it_was_typed(self):
        self.said_on_claude()
        typed = datetime.now(timezone.utc) - timedelta(milliseconds=1)   # as its command began
        self.ran(("Bash", RUN))
        with conversation(self.home, self.seat).open("a") as kept:   # where the model takes it in
            kept.write(json.dumps({"type": "attachment", "timestamp": typed.isoformat(
                timespec="milliseconds").replace("+00:00", "Z"), "attachment": {
                "type": "queued_command", "prompt": THIRD, "commandMode": "prompt",
                "origin": {"kind": "human"}}}) + "\n")
        self.ran(("Edit", EDIT))
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST, SECOND, THIRD), f"{SAID}**user:** {THIRD}\n\n"
                         f"## What its cut turn did\n\nBash\n{json.dumps(RUN)}\n\n"
                         f"Edit\n{json.dumps(EDIT)}\n\n")


if __name__ == "__main__":
    unittest.main()
