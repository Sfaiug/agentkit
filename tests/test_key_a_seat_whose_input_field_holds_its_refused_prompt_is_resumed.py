"""An OpenCode seat whose input field holds its refused prompt gets its Enter when usage is back."""

import json
import sqlite3
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, Seat
from fixtures.hookdrive import conversation
from test_key_opencode_free_limit_waits import FREE, MESSAGES, SESSION
from test_key_usage_return_resumes_every_harness import MODELS, parked, refill, usage_wait

ROWS = (
    "Rename the acme report and check",
    "every monthly total against the",
    "ledger before writing the summary.",
)
PROMPT = " ".join(ROWS)


def opencode_draft_screen(rows):
    base = (FIXTURES / "opencode-stall-pane.txt").read_text(encoding="utf-8")
    body = "\n".join(f"  ┃  {row}" for row in rows)
    return base.replace("  ┃\n  ┃\n  ┃\n  ┃  Build", f"  ┃\n{body}\n  ┃\n  ┃  Build", 1)


def opencode_session(home, now, prompt):
    failed = int((now - 600) * 1000)
    error = {"type": "provider.free-limit", "status": 429, "message": FREE,
             "retryAfterMs": 300_000}
    db = home.path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    try:
        with conn:
            conn.execute(MESSAGES)
            for seq, (kind, data) in enumerate([
                    ("user", {"text": prompt}),
                    ("assistant", {"content": [], "finish": "error", "error": error}),
                    ("idle", {"outcome": "failed", "error": error})]):
                at = failed - 2 + seq
                conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (f"msg_0fa1c2d3e4ffFree{seq}", SESSION, kind, seq, at, at,
                              json.dumps({"time": {"created": at}, **data})))
    finally:
        conn.close()


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class RefusedPromptInFieldIsResumed(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.now = time.time()

    def adapters(self, harnesses):
        akconfig.write(self.home, [MODELS[harness] for harness in harnesses])
        return fakeadapter.install(self.home, **dict.fromkeys(harnesses, "pass"))

    def published(self, seat, word):
        state = json.loads((self.home.path / f".agentkit/state/seat-{seat.name}.json").read_text())
        self.assertEqual(state["word"], word, state)
        bar = self.home.tmux("show-options", "-qv", "-t", f"={seat.name}:", "@ak_top")
        self.assertIn(word, bar.out)
        return state["usage_wait"]

    def opencode_seat(self, rows):
        seat = Seat(self.home, "fix-api-opencode", model=MODELS["opencode"],
                    screen=opencode_draft_screen(rows), record={"conversation": SESSION},
                    composer="┃", asks={"": "opencode-working-pane.txt"})
        opencode_session(self.home, self.now, PROMPT)
        usage_wait(self.home, seat, "opencode", self.now, continuing=True)
        return seat

    def assert_held(self, seat, adapter, before):
        wait = self.published(seat, "needs you")
        self.assertIn("usage is back", wait["reason"])
        self.assertIn("empty the input field", wait["reason"])
        self.assertTrue(wait["field_deferred"])
        self.assertEqual(adapter.calls("interactive"), [])
        self.assertEqual(seat.capture(), before)
        self.assertEqual(seat.typed(), "")

    def test_opencode_seat_with_its_three_row_refused_prompt_gets_one_enter(self):
        fakes = self.adapters(["opencode"])
        seat = self.opencode_seat(ROWS)
        tick = refill(self.home, fakes, self.now)
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual(seat.typed(), "\r")
        self.assertEqual(fakes["opencode"].calls("interactive"), [])
        self.assertIsNone(self.published(seat, "working"))
        self.assertIn("esc interrupt", seat.capture())
        self.assertEqual([line for line in tick.out.splitlines()
                          if seat.name in line and "empty input field" in line], [])
        menu = self.home.ak("--dry-run")
        self.assertEqual(menu.code, 0, menu.err)
        self.assertNotRegex(menu.out, rf"{seat.name}[^\n]*needs you")

    def test_opencode_seat_with_a_word_added_is_held(self):
        fakes = self.adapters(["opencode"])
        seat = self.opencode_seat((*ROWS[:-1], f"{ROWS[-1]} please"))
        before = seat.capture()
        tick = refill(self.home, fakes, self.now)
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assert_held(seat, fakes["opencode"], before)

    def test_harness_without_the_key_holding_its_last_prompt_is_held(self):
        fakes = self.adapters(["claude"])
        seat = parked(self.home, "claude", self.now)
        self.home.write(conversation(self.home, seat),
                        '{"type":"user","message":{"role":"user",'
                        '"content":"Fix the login redirect"}}\n')
        seat.show("claude-draft-pane.txt")
        before = seat.capture()
        tick = refill(self.home, fakes, self.now)
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assert_held(seat, fakes["claude"], before)


if __name__ == "__main__":
    unittest.main()
