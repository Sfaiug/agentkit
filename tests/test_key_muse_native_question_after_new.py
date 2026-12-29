"""A Muse seat needs its owner while its own question card blocks, `/new` or not.

`/new` fires no hook, and the seat goes on in the session it opens once a turn its own Muse
completes there names it; its cards fire none here: Muse still logs each card going up and its
settling, answered or interrupted, as run events of the session the seat owns.  The card on
screen reads `needs you` in its own words; its own settling ends that wait, and only its own: an
older card's does not, nor a request in another session or quoted in a message.  An Esc rests
the seat, its plan unfinished, until its next prompt.  A settled card stays closed, its seat
neither reopened to ask it again after its process dies nor shown it once reopened on that
session.  Black-box: a seat opened by `ak orch` from a person's terminal on a fake muse that
fires its hooks as Muse 1.4.20 does (tests/fixtures/musetui.py), its log in Muse's store,
under the Home; this test fails against `/bin/false`.
"""

import json
import sys
import time
import uuid
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, musetui
from fixtures.akbin import REAL_TMUX, REPO, Home, boxable
from fixtures.akpane import stamp
from fixtures.akseat import PLAN_LINE
from fixtures.akterm import Terminal

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ASKED = "Which shape should acme use?"
DAY = ".local/share/muse/sessions/2026/10/26"


def card(prompt, kind, **fields):
    """A card's event as Muse 1.4.12 logs it, named by its prompt and its tool call."""
    return {"kind": f"user_input_prompt_{kind}", "prompt_id": prompt,
            "tool_call_id": f"{prompt}-call", **fields}


ASK = {"tool_name": "request_user_input", "questions": [
    {"id": "shape", "header": "Shape", "question": ASKED,
     "options": [{"label": "Round (Recommended)"}, {"label": "Square"}]}]}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class MuseNativeQuestionAfterNew(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        screen = self.home.root / "screen.txt"
        screen.write_text((FIXTURES / "muse-prompt-pane.txt").read_text())
        musetui.install(self.home, screen)
        # no audit seat of ak's own, nor a collection due, to outlive a tick's box
        akconfig.write(self.home, ["opus", "spark"])
        self.home.write(".agentkit/state/gc.json", {"started_at": time.time()})
        # the owner's own session keeps ak's tmux server up outside the box: a seat a tick
        # reopened is still there once the tick has ended
        done = self.home.tmux("-f", "/dev/null", "new-session", "-d", "-s", "notes", "sleep 3600")
        self.assertEqual(done.code, 0, done.err)

    def show(self, fixture, *, old="Which colour should the acme banner use?", new=ASKED):
        """Muse draws that screen next: the pane reads the file whole, and the seat is read
        once the frame is up."""
        screen = (FIXTURES / fixture).read_text()
        swap = self.home.root / "screen.swap"
        swap.write_text(screen.replace(old, new))
        swap.replace(self.home.root / "screen.txt")
        self.drawn()

    def esc(self, session, prompt):
        """The owner presses Esc on that card: Muse puts it down as it logs it settled, so a
        look between the two reads either the card up or no card at all, never a screen
        nothing reads."""
        self.show("muse-prompt-pane.txt")
        self.logs(session, card(prompt, "settled", outcome="interrupted"))

    def drawn(self):
        """Once the seat's pane has drawn the screen it was given: its title names the frame,
        whatever keys ak typed into it (tests/fixtures/akpane.py)."""
        frame = stamp((self.home.root / "screen.txt").read_bytes(), 0).rsplit(" ", 1)[0]
        deadline = time.monotonic() + 30
        while self.home.tmux("display-message", "-p", "-t", "=acme:",
                             "#{pane_title}").out.rsplit(" ", 1)[0] != frame:
            self.assertLess(time.monotonic(), deadline, "the screen was never drawn")
            time.sleep(0.05)

    def launch(self, *opening):
        term = Terminal(self.home, "orch", "acme", *opening, size=(120, 40))
        try:
            muse = musetui.started(self.home, "acme")
        except AssertionError:
            raise AssertionError(f"no muse started; the terminal shows:\n{term.screen()}") from None
        self.drawn()
        return muse

    def new(self):
        """The owner types `/new`, which runs no hook, and a prompt: the same Muse moves to
        another session, and that prompt's turn's end names it."""
        session = str(uuid.uuid4())
        self.logs(session, {"kind": "started", "prompt": "Shape the acme logo."},
                  {"kind": "terminal", "terminal": "completed"})
        musetui.stop(self.home, "acme", session)
        return session

    def logs(self, session, *events, at=None):
        log = self.home.path / DAY / session / "session.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.time() if at is None else at
        with log.open("a") as fh:
            for event in events:
                fh.write(json.dumps({
                    "schema_version": 1, "stream": {"kind": "session", "id": session},
                    "record_type": "event", "recorded_at": round(stamp * 1_000_000),
                    "payload": {"kind": "run", "run_id": "acme-run", "event": event}}) + "\n")

    def reads(self, word):
        done = self.home.ak("orch", "why", "acme")
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.out.splitlines()[0], f"acme  {word}", done.out)
        return done.out

    def test_its_own_card_blocks_until_that_card_settles(self):
        muse = self.launch("--model", "spark", "--workers", "spark")
        self.home.write(".agentkit/state/plan-acme.md", PLAN_LINE + "\n")     # work owed
        self.logs(muse["session"], {"kind": "started", "prompt": "Build the acme parser."},
                  {"kind": "terminal", "terminal": "completed"})
        session = self.new()
        self.logs(session, {"kind": "started", "prompt": "Pick the acme logo's shape."})

        self.show("muse-working-pane.txt")
        self.logs(muse["session"], card("old-prompt", "requested", **ASK))
        self.logs(session, {"kind": "assistant_message_committed", "phase": "commentary",
                            "text": json.dumps(card("quoted", "requested", **ASK))})
        self.reads("working")       # another session's card, and one quoted, block nothing

        self.show("muse-question-pane.txt")
        self.logs(session, {"kind": "assistant_message_committed", "phase": "commentary",
                            "text": f"{ASKED}\n\n- Round (Recommended)\n- Square"},
                  card("acme-prompt", "requested", **ASK))
        self.assertIn(f"reason:    {ASKED}", self.reads("needs you"))

        self.logs(session, card("acme-prompt", "settled", outcome="answered",
                                answers=[{"id": "shape", "selected_label": "Round (Recommended)"}]))
        self.show("muse-working-pane.txt")
        self.reads("working")

        self.show("muse-question-pane.txt")
        self.logs(session, card("next-prompt", "requested", **ASK),
                  card("acme-prompt", "settled", outcome="answered", answers=[]))
        self.reads("needs you")     # an older card's settling leaves the newer one up
        self.esc(session, "next-prompt")
        self.assertNotIn(ASKED, self.reads("idle"))
        self.logs(session, {"kind": "started", "prompt": "Make it round."},
                  {"kind": "terminal", "terminal": "completed"})
        self.assertEqual(self.home.tick().code, 0)      # sent back once, which moved nothing
        self.reads("needs you")     # its next prompt ended the rest: its plan is owed again

        self.show("muse-question-pane.txt")
        self.logs(session, card("last-prompt", "requested", **ASK))
        self.reads("needs you")
        self.esc(session, "last-prompt")
        done = self.home.tmux("kill-session", "-t", "=acme")
        self.assertEqual(done.code, 0, done.err)
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)
        seat = json.loads((self.home.path / ".agentkit/state/seat-acme.json").read_text())
        self.assertNotIn("reopened_at", seat, "the tick reopened it to ask its settled card again")
        argv = self.launch()["argv"]
        self.assertEqual(argv[argv.index("resume") + 1], session, argv)
        self.reads("idle")          # its settled card stays closed on the reopened session

    def test_a_late_answer_on_the_first_turn_after_new_leaves_the_next_question_up(self):
        ask, _, batch, _, _, approval = map(
            json.loads, (FIXTURES / "muse-hook-payloads.jsonl").read_text().splitlines())
        one = batch["tool_calls"][0]
        colour = one["tool_input"]["questions"][0]["question"]
        logo, border = "Logo colour?", "Which border colour?"
        def asked(prompt, call, text):
            return {"kind": "user_input_prompt_requested", "prompt_id": prompt, "tool_call_id": call,
                    "tool_name": "request_user_input", "questions": [
                        {"id": prompt, "question": text, "options": [{"label": "Red"}, {"label": "Blue"}]}]}
        def answered(prompt, call):
            return {"kind": "user_input_prompt_settled", "prompt_id": prompt, "tool_call_id": call,
                    "outcome": "answered", "answers": [{"id": prompt, "selected_label": "Red"}]}
        base = time.time()
        def poll_at(*offsets):
            poll = self.home.run(sys.executable, "-c", f"""import json, time
from unittest.mock import patch
from agentkit import notify, orch
posts = []
with patch.object(notify, "terminal_notice"), patch.object(
        notify, "post", side_effect=lambda p, d, msg, r: posts.append(msg) or r.update(status="delivered")):
    for offset in {list(offsets)!r}:
        with patch.object(time, "time", return_value={base!r} + offset):
            assert notify.transition("acme", seat=orch.find("acme")) == 0
print(json.dumps({{"answers": notify.dialog_answers("acme"), "posts": posts}}))
""", cwd=REPO)
            self.assertEqual(poll.code, 0, poll.out + poll.err)
            return json.loads(poll.out)

        old = self.launch("--model", "spark", "--workers", "spark")["session"]
        self.show("muse-question-asked-pane.txt", old=colour, new=logo)
        self.logs(old, {"kind": "started", "prompt": "Build acme."}, asked("logo", "prev", logo), at=base + 1)
        musetui.fire(self.home, "acme", {**ask, "session_id": old})
        self.assertIn(f"reason:    {logo}", self.reads("needs you"))
        # send the first alert before answering in `old`, so `/new`'s first question must replace it
        first = poll_at(1200, 1400)
        self.assertTrue(any("Needs you" in msg and logo in msg for msg in first["posts"]), first["posts"])

        self.logs(old, answered("logo", "prev"), {"kind": "terminal", "terminal": "completed"}, at=base + 1500)
        self.show("muse-prompt-pane.txt")
        musetui.stop(self.home, "acme", old)

        sid = str(uuid.uuid4())     # `/new`: first turn has no Stop yet while its questions wait
        self.show("muse-question-asked-pane.txt", old=colour, new=colour)
        self.logs(sid, {"kind": "started", "prompt": "Ask for two colours."},
                  asked("colour", one["tool_use_id"], colour), at=base + 1510)
        musetui.fire(self.home, "acme", {**ask, "session_id": sid})
        musetui.fire(self.home, "acme", {**batch, "session_id": old})   # delayed answer from `old`
        self.assertIn(f"reason:    {colour}", self.reads("needs you"))
        second = poll_at(1600, 2600, 2800)
        self.assertTrue(any("Needs you" in msg and colour in msg for msg in second["posts"]), second["posts"])

        self.logs(sid, answered("colour", one["tool_use_id"]), asked("border", "two", border), at=base + 2900)
        self.show("muse-question-asked-pane.txt", old=colour, new=border)
        musetui.fire(self.home, "acme", {**ask, "session_id": sid})
        musetui.fire(self.home, "acme", {**batch, "session_id": sid})   # late answer for the first card
        self.assertIn(f"reason:    {border}", self.reads("needs you"))
        third = poll_at(3000, 4000, 4200)
        self.assertEqual([[q[0] for q in replies] for _, replies, _ in third["answers"]],
                         [[logo], [colour]])
        self.assertTrue(any("Needs you" in msg and border in msg for msg in third["posts"]), third["posts"])

        # Esc before any Stop in `sid` keeps `old` as the resumable conversation and `sid` once in `left`
        self.show("muse-prompt-pane.txt")
        self.logs(sid, {"kind": "user_input_prompt_settled", "prompt_id": "border",
                        "tool_call_id": "two", "outcome": "interrupted"}, at=base + 4300)
        musetui.stop(self.home, "acme", sid, "Interrupt")
        done = self.home.tmux("kill-session", "-t", "=acme")
        self.assertEqual(done.code, 0, done.err)
        argv = self.launch()["argv"]
        self.assertEqual(argv[argv.index("resume") + 1], old, argv)
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual([was["conversation"] for was in record["left"]], [sid])
        self.assertIsNone(record.get("muse_card"))

        # Same for an approval after `/new` that ends on Esc before any Stop
        other = str(uuid.uuid4())
        self.show("muse-approval-pane.txt")
        self.logs(other, {"kind": "started", "prompt": "Run a check."})
        musetui.fire(self.home, "acme", {**approval, "session_id": other})
        self.reads("needs you")
        self.show("muse-prompt-pane.txt")
        musetui.stop(self.home, "acme", other, "Interrupt")
        done = self.home.tmux("kill-session", "-t", "=acme")
        self.assertEqual(done.code, 0, done.err)
        argv = self.launch()["argv"]
        self.assertEqual(argv[argv.index("resume") + 1], old, argv)
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual([was["conversation"] for was in record["left"]], [sid, other])


if __name__ == "__main__":
    unittest.main()
