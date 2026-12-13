"""On acme's return to Muse, a tick types where to read just what was said on Claude."""

import json
import os
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading
from test_key_usage_return_resumes_every_harness import usage_wait

REOPENED_READ = "answer only that you have read them."
REOPENED_CUT = "continue the turn cut off there from where they leave it; do not start over."


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class OnClaude(unittest.TestCase):
    fallbacks = {"beta-one": "claude"}

    def tick(self, spent=None, *also_spent):
        now, providers = time.time(), {}
        if spent:
            usage_wait(self.home, self.seat, spent, now, continuing=True)
        for harness in self.fakes:
            provider = akconfig.PROVIDER[harness]
            providers[provider] = {"provider": provider, "resets": 0,
                                   **reading(now, 100 if harness in (spent, *also_spent) else 20)}
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": providers})
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)

    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        models = {"acme-one": "muse", **self.fallbacks}
        akconfig.write(home, models)
        self.fakes = fakeadapter.install(home, **dict.fromkeys(models.values(), "pass"))
        self.seat = seat = Seat(home, "acme", model="acme-one", screen="muse-prompt-pane.txt",
                                record={"id_source": "muse-hook", "conversation": "muse-acme",
                                        "continue_with": {"orchestrator": list(self.fallbacks)}})
        home.write(".local/share/muse/sessions/2026/12/08/muse-acme/session.jsonl", json.dumps({
            "payload": {"kind": "run", "event": {"kind": "started", "prompt": "The depot is DX-40."}}}) + "\n")
        self.fakes["claude"].answer("interactive", seat.pane_command())
        self.fakes["muse"].answer("interactive", seat.pane_command("muse-prompt-pane.txt"))
        self.tick(spent="muse")
        self.session = home.path / ".agentkit/state/session-acme.json"
        seat.record = json.loads(self.session.read_text())
        self.assertEqual((seat.record["orchestrator"], seat.record["back_to"]), ("beta-one", "acme-one"))
        self.handed = home.path / ".agentkit/state/handover-acme.md"
        self.before = self.handed.read_text()
        self.assertIn("DX-40", self.before)
        seat.show("claude-prompt-pane.txt")
        home.write(conversation(home, seat), json.dumps({
            "type": "user", "message": {"role": "user", "content": "Use gate seven."}}) + "\n")

    def reopened(self, model, ending):
        launch, = self.fakes["muse"].calls("interactive")
        self.assertEqual(launch["argv"][2:], ["muse-acme"])
        self.assertFalse(launch["env"].get("AGENTKIT_FIRST_PROMPT"))
        after = self.handed.read_text()
        self.assertTrue(after.startswith(self.before))
        first, last = len(self.before.splitlines()) + 1, len(after.splitlines())
        line = (f"This conversation was closed while its seat ran on {model}. What happened there is in "
                f"{self.handed}, lines {first} to {last}: read all of those lines now. Then {ending}")
        self.assertEqual(self.seat.lines(), [line])
        typed = self.seat.typed()
        self.tick()
        self.assertEqual(self.seat.typed(), typed)
        return after[len(self.before):]


class ReopenedConversation(OnClaude):
    def typed_once(self, ending):
        block = self.reopened("beta-one", ending)
        self.assertTrue(block.startswith("## Its conversation on beta-one\n"))
        self.assertIn("Use gate seven.", block)

    def test_between_turns(self):
        self.home.write(self.session, {**self.seat.record, "auto_moved_at": time.time() - 3660})
        tty = self.home.tmux("display-message", "-p", "-t", self.seat.pane, "#{pane_tty}").out.strip()
        os.utime(tty, (time.time() - 600,) * 2)
        self.tick()
        self.typed_once(REOPENED_READ)

    def test_cut_turn(self):
        self.tick(spent="claude")
        self.typed_once(REOPENED_CUT)


if __name__ == "__main__":
    unittest.main()
