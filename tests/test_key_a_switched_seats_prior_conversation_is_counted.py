"""A seat's prior conversations in `left` are counted even when it switches before a tick.

When a seat clears or switches harness before a tick has registered its prior conversation in
`seat_sources`, that conversation remains in the seat's `left` list under its own harness, login
and directory (and transcript where kept).  A tick reads every existing source of each `left`
conversation through that conversation's own harness — even when the seat's current harness has
no sources yet or no usage reader — filing its usage under the login it was left on, once per
event, and under the seat's orchestrator and effort only when the harness has not changed.
Missing or malformed `left` entries are ignored without failing the tick.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, each
tick in the box `home.tick()` builds, on seats of tests/fixtures/akseat.py whose conversations
are written as Claude Code, Codex, Muse and agy write them, under invented ids.
"""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
import test_key_an_agy_seats_usage_is_kept as agy
import test_key_muse_seat_usage_by_type as muse
from test_key_seat_tokens_by_type import T0, append, said, step, turn

CLAUDE_OLD = "7a1f3b2c-4d5e-4f6a-8b9c-1d2e3f4a5b01"
CLAUDE_FIR = "7a1f3b2c-4d5e-4f6a-8b9c-1d2e3f4a5b02"
CODEX_THREAD = "019a5f32-8d5c-7e21-9f30-4cab7d2e5f99"
CODEX_REMOTE = "9" * 32
MUSE_SESSION = "01a1f0c2-6a10-7c31-9e41-cedar0000001"
AGY_CLEARED = "6d2e8f1a-6b4c-4f3e-8a9d-1c7b3e5f9a01"
AGY_SWITCHED = "6d2e8f1a-6b4c-4f3e-8a9d-1c7b3e5f9a02"


def claude_path(home, cwd, conversation, account=None):
    root = home.path / (f".claude-{account}" if account and account != "default" else ".claude")
    return root / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd)) / f"{conversation}.jsonl"


def tick(home):
    done = home.tick()
    assert done.code == 0, done.out + done.err


def filed(home):
    """Every usage row by project: (event, tokens, account, model, orchestrator, effort)."""
    found = {}
    with closing(sqlite3.connect((home.path / ".agentkit/history.db").as_uri() + "?mode=ro",
                                 uri=True)) as db:
        for repo, *kept in db.execute(
                "SELECT repo, event, tokens, account, model, orchestrator, effort "
                "FROM seat_usage WHERE tokens != 0 ORDER BY event"):
            found.setdefault(repo, []).append(tuple(kept))
    return found


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASwitchedSeatsPriorConversationIsCounted(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {
            "opus": {}, "astra": {}, "orbit": "muse", "gemini": {},
            "echo": {"harness": "echo", "model": "echo-1", "provider": "p"},
        })

        # acme: Claude (login "second", main + subagent) switched to Codex before any tick.
        acme = Seat(home, "acme", model="astra", alive=False, record={
            "repo": str(home.path / "code/acme"), "account": "default",
            "conversation": "conv-codex-new",
            "left": [{"harness": "claude", "conversation": CLAUDE_OLD,
                      "account": "second", "cwd": str(home.path / "code/acme")}],
        })
        cls.acme_main = claude_path(home, acme.cwd, CLAUDE_OLD, account="second")
        append(cls.acme_main, said("msg-main", T0 + 1, 60, 0, 0, 40, model="argon-2"))
        append(cls.acme_main.with_suffix("") / "subagents/agent-child.jsonl",
               said("msg-child", T0 + 2, 15, 0, 0, 10, model="argon-2"))

        # beta: Codex remote store (main + child rollout) switched to Claude before any tick.
        beta_store = home.path / ".codex/agentkit-seats" / CODEX_REMOTE / "sessions/2026/11/27"
        beta_rollout = beta_store / f"rollout-2026-11-27T09-00-00-{CODEX_THREAD}.jsonl"
        append(beta_rollout, turn(T0 + 1, "gpt-6-astra"), step(T0 + 2, 80, 0, 0))
        append(beta_store / "rollout-2026-11-27T09-00-03-child.jsonl",
               turn(T0 + 3, "gpt-6-astra-mini"), step(T0 + 4, 35, 0, 0))
        Seat(home, "beta", model="opus", alive=False, record={
            "repo": str(home.path / "code/beta"), "conversation": "conv-beta-claude",
            "left": [{"harness": "codex", "conversation": CODEX_THREAD,
                      "account": None, "cwd": str(home.path / "code/beta"),
                      "transcript": str(beta_rollout)}],
        })

        # cedar: Muse switched to Claude before any tick.
        cedar_log = home.path / f".local/share/muse/sessions/2026/11/27/{MUSE_SESSION}/session.jsonl"
        append(cedar_log, muse.completed(MUSE_SESSION, 1, "orbit-2", 120, 30, 20))
        Seat(home, "cedar", model="opus", alive=False, record={
            "repo": str(home.path / "code/cedar"), "conversation": "conv-cedar-claude",
            "left": [{"harness": "muse", "conversation": MUSE_SESSION,
                      "account": None, "cwd": str(home.path / "code/cedar")}],
        })

        # delta: Antigravity /clear on the same harness keeps orchestrator/effort under old login.
        agy_dir = home.path / ".gemini/antigravity-cli/conversations"
        agy.write(agy_dir / f"{AGY_CLEARED}.db", agy.call("resp-delta", 7, 100, 0, 50, 10, 15))
        Seat(home, "delta", model="gemini", alive=False, record={
            "repo": str(home.path / "code/delta"), "account": "default",
            "conversation": None, "id_source": None,
            "efforts": {"gemini": {"effort": "low"}},
            "left": [{"harness": "antigravity", "conversation": AGY_CLEARED,
                      "account": "second", "cwd": str(home.path / "code/delta")}],
        })

        # elm: Antigravity switched to Claude files calls under old login and no orchestrator.
        agy.write(agy_dir / f"{AGY_SWITCHED}.db", agy.call("resp-elm", 7, 40, 20, 10, 20, 25))
        Seat(home, "elm", model="opus", alive=False, record={
            "repo": str(home.path / "code/elm"), "account": "default",
            "conversation": "conv-elm-claude",
            "left": [{"harness": "antigravity", "conversation": AGY_SWITCHED,
                      "account": "second", "cwd": str(home.path / "code/elm")}],
        })

        # fir: Claude switched to a harness with no reader, alongside empty and malformed entries.
        fir = Seat(home, "fir", model="echo", alive=False, record={
            "repo": str(home.path / "code/fir"), "conversation": "conv-fir-echo",
            "left": [
                {"harness": "claude", "conversation": CLAUDE_FIR,
                 "account": None, "cwd": str(home.path / "code/fir")},
                {"harness": "claude", "conversation": "never-written",
                 "cwd": str(home.path / "code/fir")},
                {"harness": "claude", "conversation": "../escape",
                 "cwd": str(home.path / "code/fir")},
                {"harness": 0, "conversation": "bad-harness"},
                "not-a-dict",
            ],
        })
        append(claude_path(home, fir.cwd, CLAUDE_FIR),
               said("msg-fir", T0 + 1, 60, 0, 0, 40, model="argon-2"))

        tick(home)
        cls.first = filed(home)
        append(cls.acme_main, said("msg-late", T0 + 20, 30, 0, 0, 20, model="argon-2"))
        tick(home)
        cls.second = filed(home)

    def test_claude_switch_to_codex_counts_main_subagent_and_later_lines_under_left_login(self):
        self.assertEqual(self.first["acme"], [
            ("claude:msg-child", 25, "second", "argon-2", None, None),
            ("claude:msg-main", 100, "second", "argon-2", None, None),
        ])
        self.assertEqual(self.second["acme"], [
            ("claude:msg-child", 25, "second", "argon-2", None, None),
            ("claude:msg-late", 50, "second", "argon-2", None, None),
            ("claude:msg-main", 100, "second", "argon-2", None, None),
        ])

    def test_codex_remote_store_switch_to_claude_counts_thread_and_child(self):
        self.assertEqual(sorted(tokens for _, tokens, *_ in self.first["beta"]), [35, 80])
        self.assertEqual({(orch, effort) for *_, orch, effort in self.first["beta"]},
                         {(None, None)})

    def test_muse_switch_to_claude_counts_prior_session(self):
        self.assertEqual([(tokens, model, orch, effort)
                          for _, tokens, _, model, orch, effort in self.first["cedar"]],
                         [(150, "orbit-2", None, None)])

    def test_antigravity_clear_keeps_orchestrator_while_switch_drops_it(self):
        self.assertEqual(self.first["delta"], [
            ("antigravity:resp-delta", 150, "second", "argon-2", "gemini", "low"),
        ])
        self.assertEqual(self.first["elm"], [
            ("antigravity:resp-elm", 70, "second", "argon-2", None, None),
        ])

    def test_switch_to_unreadable_harness_and_malformed_left_still_counts_prior_claude(self):
        self.assertEqual(self.first["fir"], [
            ("claude:msg-fir", 100, "default", "argon-2", None, None),
        ])


if __name__ == "__main__":
    unittest.main()
