"""A Codex seat relaunched on its conversation is typed its line, its launch prompt an empty one.

Codex 0.172.0 drops a launch prompt when resuming a thread whose last turn ended on 429
usage_limit_reached, while a line typed into its composer is sent every time.  So
`adapters/codex.toml` declares no `[launch] first_prompt` and `adapters/codex.sh` ignores
`$AGENTKIT_FIRST_PROMPT`.  It hands over an empty one: at a line without any, Codex 0.179.0 asks
over that composer whether a goal that stands still goes on, and what is typed then lands
nowhere.  Black-box (`AK_BIN`, tests/fixtures/akbin.py), on the fixtures of
tests/test_key_usage_return_resumes_every_harness.py.
"""

import json
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akpane import compose
from fixtures.hookdrive import ROOT
from test_key_usage_return_resumes_every_harness import (
    ACCOUNT_LINE, parked, refill, resume_pane,
)

THREAD = "019a6043-9e6d-7f32-a041-5dbc8e3f6a01"


def positionals(argv):
    """Any positional arguments after `resume <thread-id>`, skipping Codex's option flags."""
    rest, out = iter(argv), []
    for word in rest:
        if word == "--":
            out.extend(rest)
            break
        if word in ("-m", "-c", "--model", "--config"):
            next(rest, None)
        elif not word.startswith("-"):
            out.append(word)
    return out


class ACodexSeatRelaunchedOnItsConversationIsTypedItsLine(unittest.TestCase):
    @unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
    def test_a_codex_seat_waiting_on_its_one_login_is_relaunched_without_prompt_and_typed_once(self):
        with Home() as home:
            akconfig.write(home, ["astra"])
            fakes = fakeadapter.install(home, codex="pass")
            now = time.time()
            seat = parked(home, "codex", now)
            resume_pane(home, seat, "codex", fakes["codex"])

            tick = refill(home, fakes, now)
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            state = json.loads((home.path / f".agentkit/state/seat-{seat.name}.json").read_text())
            self.assertIsNone(state["usage_wait"], tick.out + tick.err)
            self.assertEqual(state["word"], "working")
            self.assertTrue(fakes["codex"].calls("usage"))
            launches = fakes["codex"].calls("interactive")
            self.assertEqual(len(launches), 1, launches)
            launch, = launches
            self.assertIn(seat.record["conversation"], launch["argv"])
            self.assertFalse(launch["env"].get("AGENTKIT_FIRST_PROMPT"))
            self.assertEqual(seat.lines(), [ACCOUNT_LINE])
            self.assertIn("esc to interrupt", seat.capture())
            typed = seat.typed_file.read_bytes()
            self.assertEqual(compose(typed.decode("utf-8", errors="replace"))[:2],
                             ("", [ACCOUNT_LINE]))
            self.assertEqual((typed.count(ACCOUNT_LINE.encode()),
                              typed.count(b"\r") + typed.count(b"\n")), (1, 1), typed)

    def test_interactive_hands_a_resumed_codex_an_empty_prompt_alone(self):
        with Home() as home:
            recorded = home.root / "recorded-argv.json"
            home.fake("codex", "#!/usr/bin/env python3\nimport json, sys\n"
                      f"json.dump(sys.argv[1:], open({str(recorded)!r}, 'w'))\n")
            rules = home.write("rules.md", "Follow the task.\n")
            env = {"AGENTKIT_RULEBOOK": str(rules), "AGENTKIT_FIRST_PROMPT": ACCOUNT_LINE}
            printed = home.run("bash", str(ROOT / "adapters/codex.sh"), "interactive",
                               "acme-model", "high", THREAD, env=env)
            self.assertEqual(printed.code, 0, printed.err)
            ran = home.run(*shlex.split(printed.out), env=env)
            self.assertEqual(ran.code, 0, ran.out + ran.err)
            argv = json.loads(recorded.read_text())
            self.assertEqual(argv[:2], ["resume", THREAD], argv)
            self.assertNotIn(ACCOUNT_LINE, argv)
            self.assertEqual(positionals(argv[2:]), [""], argv)


if __name__ == "__main__":
    unittest.main()
