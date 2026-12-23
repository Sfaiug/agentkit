"""A seat waiting out of usage restarts on another provider's model it continues with, and back.

The owner, 8 Dec 2026: "Yes, restart both ways": "When no same-provider ▒ model has usage, a
waiting session restarts on the other provider's ▒ model from a handover file, and restarts
back onto its main once the main has usage."  A seat on acme-one, spent on every login, waiting
with a turn to go on and continuing with beta-one (another provider's, on another harness) whose
login has usage, is restarted by a tick on beta-one: its adapter opens on the line telling it the
seat moved mid-turn, its record runs beta-one keeping acme-one to go back to and when it moved,
its wait is over and its handover file holds the conversation it left.  One continuing with
acme-two of its own provider after beta-one moves there in place; one whose first mark's harness
is not installed, or whose login is signed out, moves on to beta-one, the tick's log saying
nothing of that mark.  One with beta-one's provider spent, one holding only the mark not
installed, a draft in its field or an open question of its own stays and waits, nothing launched.  One whose launch on beta-one
fails stays as it was, with one WARN line, and moves in place to acme-two once that has usage.
One on beta-one, its main acme-one with usage, restarts on acme-one keeping no main.

Black-box: AK_BIN as `ak watch` ticks, each Home staged as
tests/test_key_a_spent_seat_continues_on_its_continue_with_orchestrator.py stages its seats.
"""

import json
import sys
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

MOVED_LINE = ("This seat moved to you in the middle of a turn. Continue that turn from where "
              "the conversation your instructions point you to leaves it; do not start over.")
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [
               {"type": "text", "text": "Back after a little rest"}]}}
MODELS = {"acme-one": "claude", "acme-two": "claude", "beta-one": "grokbuild",
          "gamma-one": "opencode",       # opencode's adapter is never installed: not installed
          "delta-one": "antigravity"}    # its login signed out
QUESTION = "Which page gets the button first?"


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class AWaitingSeatRestartsOnAnotherProvidersContinueWithModel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.room = cls.staged(two=20, seats={
            "restarts": ["beta-one"], "own-first": ["beta-one", "acme-two"],
            "not-installed": ["gamma-one", "beta-one"], "signed-out": ["delta-one", "beta-one"],
            "only-not-installed": ["gamma-one"], "draft": ["beta-one"], "asks": ["beta-one"]})
        cls.room.fakes["antigravity"].answer("auth", "the fake is signed out", 1)
        asked = cls.room.ak("notify", "needs", QUESTION, "--session", "asks")
        assert asked.code == 0, asked.err
        cls.room.seats["draft"].show("claude-draft-pane.txt")
        cls.room.out = cls.tick(cls.room)
        cls.spent = cls.staged(xai=100, seats={"spent": ["beta-one"]})
        cls.tick(cls.spent)
        cls.fails = cls.staged(seats={"fails": ["beta-one", "acme-two"]})
        cls.fails.grok.answer("interactive", "the fake cannot start", 1)
        cls.fails.first = (cls.tick(cls.fails),
                           cls.state(cls.fails, "fails", "conversation", "account"))
        cls.fails.read(two=20)
        cls.fails.out = cls.tick(cls.fails)
        cls.back = cls.staged(xai=100, one=20, seats={"back": ["beta-one"]}, model="beta-one")
        cls.back.out = cls.tick(cls.back)

    @classmethod
    def staged(cls, *, seats, xai=20, one=100, two=100, model="acme-one"):
        """A Home whose `seats` on `model` wait with a turn to go on, each holding its list to
        continue with, its readings `%` used: xai's, and acme-one's and acme-two's caps on the
        usual login (the second spent on both)."""
        home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, MODELS, workers=["acme-one"],
                       providers={"anthropic": {"accounts": ["default", "second"]}})
        home.fakes = fakeadapter.install(home, claude="pass", grokbuild="pass", antigravity="pass")
        home.grok = home.fakes["grokbuild"]
        now, home.seats = time.time(), {}
        on_beta = model == "beta-one"      # on grok's screen, its main acme-one
        grok = {"screen": "grok-prompt-pane.txt", "composer": "│ ❯"} if on_beta else {}
        kept = {"back_to": "acme-one"} if on_beta else {"account": "default",
                                                       "home_account": "default"}
        for name, held in seats.items():
            seat = home.seats[name] = Seat(home, name, model=model, **grok, record={
                "conversation": str(uuid.uuid4()), "continue_with": {"orchestrator": held}, **kept})
            path = conversation(home, seat)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(turn) + "\n" for turn in (
                {"type": "user", "message": {"role": "user", "content": "go"}}, REFUSED)))
            home.write(f".agentkit/state/seat-{name}.json", {"session": name, "usage_wait": {
                "reason": "out of usage", "since": now - 600, "until": now + 3 * 86400,
                "continue": True}})

        def read(one=one, two=two):
            meter = {"window_secs": 604800, "resets_at": now + 3 * 86400}
            def reading(provider, *scoped):
                return {"provider": provider, "resets": 0, "meters": [
                    {**meter, "name": "weekly_all", "used": 50 if scoped else xai},
                    *({**meter, "name": "weekly_scoped", "scope": scope, "used": used}
                      for scope, used in scoped)]}
            accounts = {"default": reading("anthropic", ("One", one), ("Two", two)),
                        "second": reading("anthropic", ("One", 100), ("Two", 100))}
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now, "providers": {
                    "anthropic": {**accounts["default"], "accounts": accounts},
                    "xai": reading("xai")}})
        home.read = read
        read()
        return home

    @classmethod
    def tick(cls, home):
        done = home.tick()
        assert done.code == 0, done.out + done.err
        return done.out + done.err

    @classmethod
    def state(cls, home, name, *keys):
        """(the model its record runs, the one it keeps to go back to, whether it moved by
        itself, whether it waits, and the record's `keys`)"""
        record = json.loads((home.path / f".agentkit/state/session-{name}.json").read_text())
        live = json.loads((home.path / f".agentkit/state/seat-{name}.json").read_text())
        return (record["orchestrator"], record.get("back_to"), "auto_moved_at" in record,
                bool(live.get("usage_wait")), *(record.get(key) for key in keys))

    def launched(self, home, name):
        """The first prompt of each launch of beta-one's harness for that seat."""
        return [call["env"].get("AGENTKIT_FIRST_PROMPT") for call in home.grok.calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]

    def test_it_restarts_on_beta_one_keeping_its_main_and_handing_over_what_it_said(self):
        # A tick outside cron writes to stdout/stderr; watch.log exists only if something
        # appended to it directly, so check both without requiring watch.log to exist.
        path = self.room.path / ".agentkit/tmp/watch.log"
        log = self.room.out + (path.read_text() if path.exists() else "")
        for name in ("restarts", "not-installed", "signed-out"):
            with self.subTest(name):
                self.assertEqual(self.state(self.room, name), ("beta-one", "acme-one", True, False))
                self.assertEqual(self.launched(self.room, name), [MOVED_LINE])
                handed = (self.room.path / f".agentkit/state/handover-{name}.md").read_text()
                self.assertIn("## Its conversation on acme-one\n\n**user:** go\n", handed)
                moved = [line for line in self.room.out.splitlines() if line.endswith(
                    f"moved {name} from acme-one to beta-one, which it continues with")]
                self.assertEqual(len(moved), 1, self.room.out)
                self.assertNotIn(f"orch: {name} stays put", log)     # a mark passed over

    def test_one_of_its_own_provider_it_continues_with_is_moved_to_in_place_first(self):
        self.assertEqual(self.state(self.room, "own-first"), ("acme-two", "acme-one", True, False))
        self.assertEqual(self.room.seats["own-first"].wait_lines(1)[0], "/model acme-two")
        self.assertEqual(self.launched(self.room, "own-first"), [])

    def test_one_with_no_room_on_beta_one_a_draft_or_a_question_open_waits(self):
        for home, name in ((self.spent, "spent"), (self.room, "only-not-installed"),
                           (self.room, "draft"), (self.room, "asks")):
            with self.subTest(name):
                self.assertEqual(self.state(home, name), ("acme-one", None, False, True))
                self.assertEqual(self.launched(home, name), [])
        asked = json.loads((self.room.path / ".agentkit/state/notify-asks.json").read_text())
        self.assertEqual((asked["kind"], asked["text"], asked.get("seen")),
                         ("needs", QUESTION, None))

    def test_a_failed_launch_leaves_it_as_it_was_and_a_later_tick_moves_it_in_place(self):
        out, first = self.fails.first
        record = self.fails.seats["fails"].record
        self.assertEqual(first, ("acme-one", None, False, True, record["conversation"], "default"))
        warned = [line for line in out.splitlines()
                  if "WARN fails moving from acme-one to beta-one: " in line]
        self.assertEqual(len(warned), 1, out)
        self.assertEqual(self.state(self.fails, "fails", "account"),
                         ("acme-two", "acme-one", True, False, "default"))
        self.assertEqual(self.fails.seats["fails"].wait_lines(1)[0], "/model acme-two")

    def test_one_on_beta_one_restarts_on_its_main_keeping_none(self):
        self.assertEqual(self.state(self.back, "back"), ("acme-one", None, False, False))
        self.assertIn("moved back from beta-one to acme-one, its main, which has usage again",
                      self.back.out)


if __name__ == "__main__":
    unittest.main()
