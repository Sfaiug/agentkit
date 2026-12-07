"""A relaunched seat opens on the line it goes on with, and nothing is typed into its TUI.

The tick typed a relaunch's line -- go on with the turn, the subscription moved, the handover --
ten seconds after the launch, into a TUI often still loading a long conversation: the Enter was
lost, or the owner's own typing merged with it.  Where the harness takes a first prompt on its
command line (`[launch] first_prompt`) the line now goes in as that.  `test_seat_move_keeps_
conversation`'s stage, with a stand-in adapter directory.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures.sandbox import REPO
from test_seat_move_keeps_conversation import NOW, OWN, SEAT, SeatMove
from agentkit import config, orch, seat_pass, watch

REAL_COMMAND = orch.command          # the stage stands one in; the adapter's own case runs this


class FirstPrompt(SeatMove):
    def setUp(self):
        super().setUp()
        # Claude Code takes a first prompt but no move in place; Codex takes no first prompt
        adapters = Path(tempfile.mkdtemp(dir=self.root))
        (adapters / "claude.toml").write_text(
            (REPO / "adapters/claude.toml").read_text().replace('model = "/model {model}"', ""))
        (adapters / "codex.toml").write_text((REPO / "adapters/codex.toml").read_text())
        self.stack.enter_context(patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}))
        self.adapters, self.lines, self.typed = adapters, [], []
        command = orch.command.side_effect
        orch.command.side_effect = lambda *a, line=None, **kw: (self.lines.append(line)
                                                                 or command(*a, **kw))
        self.stack.enter_context(patch.object(
            watch, "type_into", side_effect=lambda _s, line, _log, stale, **_kw:
            None if stale(SEAT) else self.typed.append(line) or True))
        self.stack.enter_context(patch.object(watch, "INBOX_WARMUP", 0))   # a TUI listening at once

    def mid_turn(self):
        watch.seat_write(SEAT, state="at_prompt")
        config.record_hook_fact(SEAT, {"session": SEAT, "event": "UserPromptSubmit",
                                       "at": NOW - 30, "kind": "", "text": ""})

    def prompted(self):
        """The harness's own prompt hook stamps the first prompt it opened on."""
        config.stop_path(SEAT).write_text(json.dumps({"turn": NOW + 5}))

    def tick(self):
        watch.continue_turns(self.cfg, lambda _line: None)

    def test_the_adapter_is_handed_the_line_and_no_other(self):
        echo = ('#!/bin/sh\nprintf "acme-tui %s\\n" "$(printf %s "$AGENTKIT_FIRST_PROMPT" | '
                'python3 -c "import shlex,sys; print(shlex.quote(sys.stdin.read()))")"\n')
        for name in ("claude.sh", "codex.sh"):
            (self.adapters / name).write_text(echo)
            (self.adapters / name).chmod(0o755)
        with patch.dict(os.environ, {config.FIRST_PROMPT_ENV: "a stranger's line"}):
            said = 'Go on; "quote" $HOME\nand a second row'
            self.assertEqual(REAL_COMMAND(self.cfg, "opus", OWN, line=said)[-1], said)
            self.assertEqual(REAL_COMMAND(self.cfg, "opus", OWN)[-1], "")
            self.assertEqual(REAL_COMMAND(self.cfg, "astra", OWN, line=said)[-1], "")
        # Skew against ~/agentkit in either direction sends no launch prompt and types once.
        live = Path.home() / "agentkit" / "adapters"
        live.mkdir(parents=True)
        for name in ("codex.sh", "claude.sh"):
            (live / name).write_text(echo)
            (live / name).chmod(0o755)
        (live / "codex.toml").write_text("[launch]\nfirst_prompt = true\n")
        (live / "claude.toml").write_text("[launch]\n")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(config.ADAPTER_DIR_ENV, None)
            for model, harness in (("astra", "codex"), ("opus", "claude")):
                self.assertFalse(orch.takes_line(harness))
                self.assertEqual(REAL_COMMAND(self.cfg, model, OWN, line=said)[-1], "")

    def test_a_seat_moved_mid_turn_opens_on_its_line_and_nothing_is_typed(self):
        self.mid_turn()
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.lines, [watch.MIDTURN_LINE])
        self.assertTrue(watch.seat_read(SEAT)["midturn"]["launched"])
        self.assertEqual((seat_pass.take(), watch.start_tick.call_count), (set(), 0))
        self.tick()                                  # its TUI is still loading the conversation
        self.assertEqual(self.typed, [])
        self.assertIsNotNone(watch.seat_read(SEAT).get("midturn"))
        self.prompted()
        self.tick()
        self.assertEqual(self.typed, [])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_a_seat_at_rest_moved_on_its_harness_opens_on_no_line(self):
        self.assertEqual(self.move("fable"), "")
        self.assertEqual(self.lines, [None])
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_a_harness_that_takes_no_first_prompt_has_its_line_typed_as_before(self):
        self.mid_turn()
        self.assertEqual(self.move("astra"), "")
        self.assertNotIn("launched", watch.seat_read(SEAT)["midturn"])
        self.assertEqual((seat_pass.take(), watch.start_tick.call_count), ({SEAT}, 1))
        self.tick()
        self.assertEqual(self.typed, [watch.MOVED_LINE])
        watch.start_tick.reset_mock()
        config.hook_facts_path(SEAT).unlink(missing_ok=True)
        self.assertEqual((self.move("astra", effort="medium"), seat_pass.take(), watch.start_tick.call_count), ("", set(), 0))
        self.mid_turn()
        with patch.object(orch, "resume", side_effect=("resumed", "fresh")):
            orch.reopen(self.cfg, SEAT)
            self.assertEqual((seat_pass.take(), watch.start_tick.call_count), ({SEAT}, 1))
            watch.start_tick.reset_mock()
            orch.reopen(self.cfg, SEAT)
        watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE, NOW, boot="boot-2")
        self.assertEqual((seat_pass.take(), watch.start_tick.call_count), (set(), 0))

    def test_a_running_tick_types_a_relaunch_asked_for_after_rebooted_turns(self):
        orig = watch.local_passes
        for after, do, want in ((False, lambda: self.move("astra"), watch.MOVED_LINE),
                                (True, lambda: orch.reopen(self.cfg, SEAT), watch.MIDTURN_LINE)):
            self.typed.clear(); self.mid_turn(); watch.seat_write(SEAT, midturn=None)
            def passes(state, dry_run, log, after=after, act=do):
                by = {n: (n, s, d) for n, s, d in orig(state, dry_run, log)}
                yield by["rebooted turns"]
                if not after: yield ("relaunch", act, False)
                yield by["seat health"]
                if after: yield ("relaunch", act, False)
            with patch.object(watch, "local_passes", side_effect=passes), patch.object(watch, "health"), \
                    patch.object(watch, "stamp_log"), patch.object(watch, "tick_log"), patch.object(watch, "tick_notice"), \
                    patch.object(watch.versions, "final"), patch.object(config, "load", return_value=self.cfg), \
                    patch.object(watch, "gh_json", return_value=(None, "offline")), patch.object(orch, "resume", return_value="resumed"):
                self.assertEqual(watch.main([]), 0)
            self.assertEqual((self.typed, watch.seat_read(SEAT).get("midturn"), seat_pass.standing()), ([want], None, False))
        config.hook_facts_path(SEAT).unlink(missing_ok=True)
        for accounts in (False, True):
            watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE, NOW, account=accounts, launched=False)
            watch.seat_write(SEAT, midturn={**watch.seat_read(SEAT)["midturn"], "at": [], "line": [], "tries": []})
            with watch._tick_tries(), patch.object(watch, "type_into", return_value=False):
                watch.continue_turns(self.cfg, lambda _: None, accounts=accounts)
                watch.continue_turns(self.cfg, lambda _: None, accounts=accounts, names={SEAT})
            self.assertEqual(watch.seat_read(SEAT)["midturn"]["tries"], 1)
            with watch._tick_tries(), patch.object(watch, "type_into", side_effect=(None, True)):
                watch.continue_turns(self.cfg, lambda _: None, accounts=accounts)
                watch.continue_turns(self.cfg, lambda _: None, accounts=accounts, names={SEAT})
            self.assertIsNone(watch.seat_read(SEAT).get("midturn"))

    def test_a_first_prompt_no_hook_stamps_is_never_typed_again(self):
        self.mid_turn()
        self.move("fable")
        for _ in range(watch.MIDTURN_TRIES - 1):
            self.tick()
        self.assertIsNotNone(watch.seat_read(SEAT).get("midturn"))
        self.tick()
        self.assertIsNone(watch.seat_read(SEAT).get("midturn"))
        self.tick()
        self.assertEqual(self.typed, [])

    def test_a_seat_moved_to_another_subscription_opens_on_the_account_line(self):
        with patch.object(orch, "resume", return_value="resumed") as resume:
            watch._resume_on(self.cfg, SEAT, lambda _line: None, "second", True)
        self.assertEqual(resume.call_args.kwargs["line"], watch.ACCOUNT_LINE)
        self.assertTrue(watch.seat_read(SEAT)["midturn"]["launched"])


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(FirstPrompt(name) for name in loader.getTestCaseNames(FirstPrompt)
                              if name in vars(FirstPrompt))


if __name__ == "__main__":
    unittest.main()
