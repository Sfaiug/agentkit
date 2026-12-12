"""A spent seat hands its refused prompt to the next provider once, leaving drafts alone."""

import json
import shlex
import sys
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading
from test_key_a_seat_whose_input_field_holds_its_refused_prompt_is_resumed import opencode_session
from test_key_a_waiting_seat_restarts_on_another_provider_s_continue_with_model import MOVED_LINE
from test_key_opencode_free_limit_waits import SESSION

PROMPT = "Remember for later: the parcel tag is AX-42. Reply with ok."
SCREEN = """  ┃
  ┃  {prompt}
  ┃
     You've used today's free messages. They reset at 1:47 AM · 12/13/2026.
     Upgrade to OpenCode Go → /connect · Switch model → /models
     Build · Acme Free · 481ms
  ┃
  ┃  {draft}
  ┃
  ┃  Build auto · Acme Free OpenCode · high
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
  ~/code/acme:main                                           shift+tab agents  ctrl+p commands
"""


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class SpentSeat(unittest.TestCase):
    def test_only_the_refused_prompt_or_nothing_moves(self):
        for draft in (PROMPT, "", PROMPT + " Say why.", "Send the invoice.", PROMPT[:-4],
                      "tag is AX-42.\n  ┃  Reply with ok."):
            with self.subTest(draft=draft), Home() as home:
                moves = draft in (PROMPT, "")
                akconfig.write(home, {"acme-free": {"harness": "opencode", "provider": "opencode",
                                                    "model": "opencode/acme-free"}, "beta": "claude"})
                beta = fakeadapter.install(home, opencode="pass", claude="pass")["claude"]
                seat = Seat(home, "acme", model="acme-free", composer="┃",
                            screen=SCREEN.format(prompt=PROMPT, draft=draft),
                            record={"conversation": SESSION, "continue_with": {"orchestrator": ["beta"]}})
                screen = FIXTURES / "claude-prompt-pane.txt"
                beta.answer("interactive", shlex.join([
                    sys.executable, str(PANE), str(screen), str(seat.typed_file)]))
                now = time.time()
                opencode_session(home, now, PROMPT)
                reset = now + 10800
                when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(reset))
                wait = {"since": now - 600, "until": reset, "continue": True,
                        "reason": f"opencode out of usage until {when}"}
                home.write(seat.state_file, {"session": "acme", "usage_wait": wait})
                home.write(".agentkit/state/usage.json", {
                    "fetched_at": now, "reset_checked_at": now, "providers": {
                        p: {**reading(now, used), "provider": p, "resets": 0}
                        for p, used in (("opencode", 100), ("anthropic", 10))}})
                before = seat.capture()
                tick = home.tick()
                self.assertEqual(tick.code, 0, tick.out + tick.err)
                state = seat.state_file.parent
                record = json.loads((state / "session-acme.json").read_text())
                self.assertEqual(record["orchestrator"], "beta" if moves else "acme-free", tick.out)
                self.assertEqual(json.loads(seat.state_file.read_text()).get("usage_wait"),
                                 None if moves else wait)
                self.assertEqual([call["env"].get("AGENTKIT_FIRST_PROMPT")
                                  for call in beta.calls("interactive")], [MOVED_LINE] if moves else [])
                self.assertEqual(seat.typed(), "")
                if moves:
                    self.assertIn(f"**user:** {PROMPT}", (state / "handover-acme.md").read_text())
                    self.assertNotIn(PROMPT, seat.capture())
                else:
                    self.assertEqual(seat.capture(), before)


if __name__ == "__main__":
    unittest.main()
