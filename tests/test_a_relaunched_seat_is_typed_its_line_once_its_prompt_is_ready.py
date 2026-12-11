"""A relaunched seat is typed its line once its prompt is ready, not after a fixed ten seconds.

In-process, driving `watch.continue_turns` with a fake tmux and `tests/fixtures/clock.py`.
"""

import os, sys, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import config, orch, watch

SEAT = "fix-api"
CODEX_PROMPT = (REPO / "tests/fixtures/codex-prompt-pane.txt").read_text()
WORKING = (REPO / "tests/fixtures/codex-working-pane.txt").read_text()
LOADING = "Resuming thread...\n"


class FakeClock(Clock):
    def __init__(self, start=1_800_000_000.0):
        self.now, self.sleeps = start, []
        super().__init__(self._sleep)

    def _sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    time = monotonic = lambda self: self.now


class RelaunchedPromptReady(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AGENTKIT_SESSION": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.seat = {"name": SEAT, "path": str(self.root), "created": 100,
                     "attached": False, "exited": False, "legacy": False}
        config.save_session(self.cfg, SEAT, "astra", ["opus", "astra"],
                            {"cwd": str(self.root), "created": 100, "account": "second"})
        self.calls, self.composer, self.screens, self.stall, self.clock = [], "", [CODEX_PROMPT], False, FakeClock()
        for target, attr, val in ((watch, "time", self.clock), (watch, "boot_id", lambda: "test-boot"),
                                  (orch, "sessions", lambda: [self.seat]), (orch, "tmux_out", self.tmux)):
            self.stack.enter_context(patch.object(target, attr, val))

    def tmux(self, *args, timeout=None, **_kw):
        self.calls.append((args, timeout))
        if args[0] == "send-keys":
            self.composer = args[-1] if "-l" in args else ""
        elif args[0] == "capture-pane":
            if self.stall:
                self.clock.now += orch.TMUX_CEILING if timeout is None else timeout
                return 124, ""
            screen = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
            return 0, (screen.replace("› Ask Codex to do anything", f"› {self.composer}")
                       if self.composer and screen is CODEX_PROMPT else screen)
        return 0, ""

    def mark_moved(self, at=None):
        watch.relaunched(SEAT, "codex", watch.ACCOUNT_LINE,
                         self.clock.time() if at is None else at, account=True, launched=False)
        return watch.seat_read(SEAT)["midturn"]

    def sent(self):
        return [args[1:] for args, _ in self.calls if args[0] == "send-keys"]

    def test_prompt_ready_from_first_read_types_before_inbox_warmup(self):
        self.mark_moved()
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={SEAT}:", "Enter")])
        self.assertLess(sum(self.clock.sleeps), watch.INBOX_WARMUP, self.clock.sleeps)
        self.assertEqual(self.clock.sleeps, [watch.SENT_POLL, watch.KEY_GAP])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_prompt_must_hold_for_half_a_second_before_typing(self):
        self.screens = [CODEX_PROMPT, LOADING, CODEX_PROMPT, CODEX_PROMPT]
        self.mark_moved()
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={SEAT}:", "Enter")])
        self.assertEqual(self.clock.sleeps, [watch.SENT_POLL] * 3 + [watch.KEY_GAP])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_prompt_held_ready_types_through_a_blank_look(self):
        self.screens = [CODEX_PROMPT, CODEX_PROMPT, "", CODEX_PROMPT]
        self.mark_moved()
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={SEAT}:", "Enter")])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_prompt_read_behind_a_blank_look_is_typed_before_any_other_read(self):
        self.screens = [CODEX_PROMPT, CODEX_PROMPT, "", CODEX_PROMPT, "", CODEX_PROMPT]   # blank again after it
        self.mark_moved()
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [("-t", f"={SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={SEAT}:", "Enter")])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_turn_begun_behind_a_blank_look_is_typed_nothing_and_keeps_mark(self):
        self.screens = [CODEX_PROMPT, CODEX_PROMPT, "", WORKING]
        mark = self.mark_moved()
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [])
        self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)

    def test_draft_read_behind_a_blank_look_is_typed_nothing_and_keeps_mark(self):
        # A harness whose screen reads at its prompt over a draft; its owner sends it before the next read.
        config.save_session(self.cfg, SEAT, "mimo", ["mimo", "astra"],
                            {"cwd": str(self.root), "created": 100, "account": "second"})
        prompt, draft, working = ((REPO / f"tests/fixtures/opencode-{name}-pane.txt").read_text()
                                  for name in ("prompt", "draft-sidebar-hidden", "working"))
        self.screens = [prompt, prompt, "", draft, working]
        mark = self.mark_moved()
        with patch.object(orch, "tmux_out", side_effect=lambda *args, **kw: (
                (0, "24") if args[-1] == "#{cursor_y}" else self.tmux(*args, **kw))):   # in its composer
            watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [])
        self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)

    def test_no_composer_throughout_types_nothing_and_keeps_mark(self):
        self.screens = [LOADING]
        mark = self.mark_moved()
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [])
        self.assertEqual(sum(self.clock.sleeps), watch.INBOX_WARMUP)
        self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)

    def test_prompt_drawn_after_a_loading_look_types_nothing_and_keeps_mark(self):
        mark = self.mark_moved()
        self.clock.now += watch.INBOX_WARMUP - watch.SENT_POLL     # the wait has one read left
        self.screens = [LOADING, LOADING, CODEX_PROMPT]            # that read, the look, every later read
        watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(self.sent(), [])
        self.assertEqual(watch.seat_read(SEAT).get("midturn"), mark)

    def test_stalled_capture_is_bounded_by_remaining_warmup(self):
        self.stall, looks = True, []
        at = self.clock.now
        self.mark_moved(at)
        self.clock.now += watch.INBOX_WARMUP - 1
        with patch.object(watch, "look_at", side_effect=lambda *a, **k: (
                looks.append(self.clock.now) or ("codex", {"state": "asking"}))):
            watch.continue_turns(self.cfg, lambda _line: None, accounts=True)
        self.assertEqual(looks, [at + watch.INBOX_WARMUP + orch.TMUX_CEILING])   # past the look's own capture
        self.assertEqual([t for args, t in self.calls if args[0] == "capture-pane"], [1.0, None])


if __name__ == "__main__":
    unittest.main(verbosity=2)
