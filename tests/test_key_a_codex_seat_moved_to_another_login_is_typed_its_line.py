"""A Codex seat moved to another login is typed its line instead of taking a first prompt.

Codex 0.172.0 drops a first prompt when resuming a thread whose last turn ended on 429
usage_limit_reached, while a line sent to it once it is up goes in every time.  With no `[launch]
first_prompt` in `adapters/codex.toml`, `_resume_on` relaunches Codex without a first prompt and
`switched turns` queues `ACCOUNT_LINE` on its server once; Claude Code still takes the line as its
first prompt and has nothing typed.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, one
`home.tick()`, on a Codex seat and a Claude Code seat of tests/fixtures/akseat.py, each on a
provider with two logins both showing room and its last turn ending on a usage refusal.
"""

import json
from pathlib import Path
import re
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import PANE, Seat, codex_command
from test_key_a_limit_menu_is_dismissed import CONVERSATION, REFUSED

ACCOUNT_LINE = ("Your turn was cut off when its usage ran out, and there is usage again. "
                "Continue that turn and finish it; do not start over.")
THREAD = "019a6043-9e6d-7f32-a041-5dbc8e3f6a01"
LAUNCH = "a" * 32
REMOTE = "b" * 32


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ACodexSeatMovedToAnotherLoginIsTypedItsLine(unittest.TestCase):
    def moved(self, harness, *, loading=False):
        """A seat on `harness` whose provider has logins `default` and `second`, both with room,
        its last turn refused for usage; run one tick and return (account, launch, typed lines)."""
        with Home() as home:
            model = "astra" if harness == "codex" else "opus"
            provider = akconfig.PROVIDER[harness]
            akconfig.write(home, [model], providers={provider: {"accounts": ["default", "second"]}})
            fake = fakeadapter.install(home, **{harness: "pass"})[harness]
            now = time.time()
            entry = {"provider": provider, "resets": 0, "meters": [
                {"name": "weekly_all", "used": 10, "window_secs": 604800,
                 "resets_at": now + 3 * 86400}]}
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {provider: {**entry, "accounts": {"default": entry, "second": entry}}},
            })
            fake.answer("usage", json.dumps(entry))
            if harness == "codex":
                seat = Seat(home, "acme", model=model, screen="codex-prompt-pane.txt",
                            composer="›", record={"conversation": THREAD, "codex_launch": LAUNCH,
                                                  "account": "default"})
                rollout = (home.path / ".codex/agentkit-seats" / REMOTE
                           / f"sessions/rollout-{THREAD}.jsonl")
                rollout.parent.mkdir(parents=True)
                rollout.write_text("".join(json.dumps(line) + "\n" for line in (
                    {"type": "session_meta", "payload": {"id": THREAD, "cwd": str(seat.cwd)}},
                    {"type": "event_msg", "payload": {
                        "type": "task_complete",
                        "error": {"message": "You've hit your usage limit."}}},
                )))
                home.write(f".agentkit/state/codex-launch-{LAUNCH}.json", {
                    "launch": LAUNCH, "cwd": str(seat.cwd), "expected": None, "remote": REMOTE,
                    "event": {"hook_event_name": "SessionStart", "source": "startup",
                              "session_id": THREAD, "cwd": str(seat.cwd),
                              "transcript_path": str(rollout)}})
                home.write(".codex/session_index.jsonl",
                           json.dumps({"id": THREAD, "thread_name": "acme"}) + "\n")
            else:
                seat = Seat(home, "acme", model=model, screen="claude-prompt-pane.txt",
                            record={"conversation": CONVERSATION, "account": "default"})
                folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
                home.write(f".claude/projects/{folder}/{CONVERSATION}.jsonl", "".join(
                    json.dumps(line) + "\n" for line in (
                        {"type": "user", "message": {"role": "user", "content": "go"}},
                        REFUSED,
                    )))
                (home.path / ".claude-second").mkdir()
                (home.path / ".claude-second/projects").symlink_to(home.path / ".claude/projects")
            pane = PANE, seat.screen_file, seat.typed_file, seat.composer
            command = (codex_command(home, THREAD, *pane) if harness == "codex"
                       else shlex.join([sys.executable, *map(str, pane)]))
            lines = lambda: [line for line in seat.lines() if line != "/rename acme"]
            up = home.path / "server-may-start"
            if loading:
                command = shlex.join(["sh", "-c", f"echo Resuming thread...; exec {command}"])
                script = (home.bin / "codex").read_text()
                home.fake("codex", script.replace("exec", f'''[ "$1" != app-server ] ||
until [ -e {up} ]; do sleep .05; done
exec''', 1))
            fake.answer("interactive", command)
            done = home.tick()
            self.assertEqual(done.code, 0, done.out + done.err)
            account = json.loads(
                (home.path / ".agentkit/state/session-acme.json").read_text()).get("account")
            launches = fake.calls("interactive")
            self.assertEqual(len(launches), 1, f"expected 1 launch, got {launches}")
            if loading:
                seat_file = home.path / ".agentkit/state/seat-acme.json"
                first, marked = lines(), json.loads(seat_file.read_text()).get("midturn")
                up.touch()
                while not list(home.path.rglob("connection.json")):
                    time.sleep(.05)
                done = home.tick()
                self.assertEqual(done.code, 0, done.out + done.err)
                return account, first, marked, lines(), json.loads(seat_file.read_text()).get("midturn")
            return account, launches[0], lines()

    def test_a_codex_seat_moved_to_another_login_takes_no_first_prompt_and_is_typed_its_line(self):
        account, launch, typed = self.moved("codex")
        self.assertEqual(account, "second")
        self.assertEqual(launch["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertEqual(launch["env"].get("AGENTKIT_FIRST_PROMPT"), "")
        self.assertEqual(typed, [ACCOUNT_LINE])

    def test_a_codex_seat_whose_server_is_still_starting_keeps_its_mark_and_gets_its_line_once_up(self):
        account, first, marked, after, cleared = self.moved("codex", loading=True)
        self.assertEqual((account, first, cleared), ("second", [], None))
        self.assertEqual(after, [ACCOUNT_LINE])
        self.assertEqual(marked["line"], ACCOUNT_LINE)

    def test_a_claude_seat_moved_to_another_login_keeps_its_first_prompt_and_is_typed_nothing(self):
        account, launch, typed = self.moved("claude")
        self.assertEqual(account, "second")
        self.assertEqual(launch["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertEqual(launch["env"].get("AGENTKIT_FIRST_PROMPT"), ACCOUNT_LINE)
        self.assertEqual(typed, [])


if __name__ == "__main__":
    unittest.main()
