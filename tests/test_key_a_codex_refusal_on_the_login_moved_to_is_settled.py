"""A Codex refusal on the login a seat was just moved to is settled while the move's mark stands.

Codex's manifest marks no `failed` hook event (0.172.0 emits none on a refused turn), so its
rollout's last `event_msg/task_complete` carrying `error` and `completed_at` proves a fresh
refusal after a prompt stamped since the move (`failed_since`): one seat pass parks the second
login and moves the seat to the third, even when the refusal repeats the first login's exact
words, while a rollout still ending in the first login's `task_complete` (before the mark) or a
second refusal with no prompt stamped since the move parks nothing more.  Black-box: the program
`AK_BIN` names runs from outside through tests/fixtures/akbin.py, on a Codex seat built and passed
over as tests/test_key_a_refusal_on_the_login_moved_to_is_settled_at_its_failed_turn.py builds and
passes over its seat, with three `openai` logins that all have room.
"""

import json, shlex, socket, sys, time, unittest, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.hookdrive import Hooks
from test_key_a_limit_menu_is_dismissed import FINE, PROXIES
from test_key_a_running_codex_turn_unparks_its_login import entry, stamp

LIMIT = "You've hit your usage limit. Upgrade to Pro or try again later."
SECOND_LIMIT = "You've hit your usage limit for gpt-6-astra. Switch to another model now."


def refused(turn, text, at):
    """A refused Codex 0.172.0 turn (`task_started`, then `task_complete` with `error` and `completed_at`)."""
    return (entry(at - 1, "event_msg", type="task_started", turn_id=turn,
                  started_at=int(at) - 1, collaboration_mode_kind="default"),
            entry(at, "event_msg", type="task_complete", turn_id=turn, last_agent_message=None,
                  error={"message": text, "codex_error_info": "usage_limit_exceeded"},
                  started_at=int(at) - 1, completed_at=int(at), duration_ms=1000))


def append(path, *lines):
    with path.open("a", encoding="utf-8") as out:
        out.writelines(json.dumps(line) + "\n" for line in lines)


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ACodexRefusalOnTheLoginMovedToIsSettled(unittest.TestCase):
    def state(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        accounts = json.loads(done.out)["providers"]["openai"]["accounts"]
        parked = {login: bool(item.get("exhausted")) for login, item in accounts.items()}
        account = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text()).get("account")
        return parked, account

    def tick(self):
        done = self.home.ak("watch", boxed=True, env={"AK_HOST_READINGS": json.dumps(FINE)})
        self.assertEqual(done.code, 0, done.out + done.err)

    def fire(self, event, payload, pane=None):
        fired = self.hooks.fire(event, payload, seat="acme", pane=pane, finished=True)
        self.assertEqual(fired.code, 0, fired)

    def prompt(self, _seat=None):
        # Stamp the prompt without a pane look: a look before turn-2 lands sees the first login's
        # handled refusal after the new prompt and starts a detached tick that races `self.tick()`.
        line = self.fake.calls("interactive")[0]["env"].get("AGENTKIT_FIRST_PROMPT") or "go"
        self.fire("UserPromptSubmit", {"prompt": line})

    def moved(self):
        """Codex seat acme on `default`, all three `openai` logins with room; one pass settles
        `default`'s refusal (parking `default`, moving the seat to `second` with its `midturn`
        `account` mark standing)."""
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:     # a port nobody listens on: the tick reaches no board
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["astra"], providers={"openai": {"accounts": ["default", "second", "third"]}})
        self.fake = fakeadapter.install(home, codex="pass")["codex"]
        token, remote = uuid.uuid4().hex, uuid.uuid4().hex
        thread = f"019a6043-9e6d-7f32-a041-{token[:12]}"
        seat = Seat(home, "acme", model="astra", screen="codex-prompt-pane.txt", composer="›",
                    record={"account": "default", "codex_launch": token, "conversation": thread,
                            "id_source": "codex-session-start", "resumable": True})
        now = time.time()
        rollout = (home.path / ".codex/agentkit-seats" / remote
                   / f"sessions/2026/11/30/rollout-2026-11-30T10-00-00-{thread}.jsonl")
        rollout.parent.mkdir(parents=True)
        append(rollout, entry(now - 60, "session_meta", id=thread, session_id=thread,
                              timestamp=stamp(now - 60), cwd=str(seat.cwd), source="cli",
                              originator="codex_cli_rs", cli_version="0.172.0",
                              model_provider="openai", thread_source="user"),
               *refused("turn-1", LIMIT, now - 10))
        home.write(f".agentkit/state/codex-launch-{token}.json", {
            "launch": token, "cwd": str(seat.cwd), "expected": None, "remote": remote,
            "event": {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread,
                      "cwd": str(seat.cwd), "transcript_path": str(rollout)}})
        reading = lambda used: {"provider": "openai", "resets": 0, "meters": [
            {"name": "weekly_all", "used": used, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
        # More room on `second` than on `third` so `default` moves to `second` first.
        readings = {"default": reading(10), "second": reading(10), "third": reading(20)}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
                   "providers": {"openai": {**reading(10), "accounts": readings}}})
        home.write(".agentkit/state/gc.json", {"started_at": now})
        self.fake.answer("usage", json.dumps(readings["second"]))
        self.fake.answer("usage", json.dumps(readings["third"]), account="third")
        # Reopen onto a draft so `switched turns` leaves the move's `midturn` mark standing
        # (Codex takes no first prompt on a move and would otherwise type and clear it in this
        # tick), then clear the draft before the next pass.
        reopened = home.root / "panes" / "reopened.txt"
        reopened.write_text((FIXTURES / "codex-draft-pane.txt").read_text(encoding="utf-8"),
                            encoding="utf-8")
        self.fake.answer("interactive", shlex.join([
            sys.executable, str(PANE), str(reopened), f"{seat.typed_file}.reopened", "›"]))
        self.hooks = Hooks(home, "codex")
        # Stamp the first turn's prompt before the move so `no prompt since` tests `since < prompt`.
        self.fire("UserPromptSubmit", {"prompt": "go"})
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))
        live = json.loads((home.path / ".agentkit/state/seat-acme.json").read_text())
        self.assertTrue((live.get("midturn") or {}).get("account"))
        swap = reopened.with_suffix(".swap")
        swap.write_text((FIXTURES / "codex-prompt-pane.txt").read_text(encoding="utf-8"),
                        encoding="utf-8")
        swap.replace(reopened)
        deadline = time.monotonic() + 30
        while "Ask Codex to do anything" not in seat.capture():
            self.assertLess(time.monotonic(), deadline, "reopened seat never drew its prompt")
            time.sleep(0.05)
        return seat, rollout

    def test_a_refusal_on_the_moved_login_parks_it_and_moves_to_the_third(self):
        for words in (SECOND_LIMIT, LIMIT):
            with self.subTest(same_words=words == LIMIT):
                seat, rollout = self.moved()
                self.prompt(seat)
                append(rollout, *refused("turn-2", words, time.time() + 2))
                self.tick()
                self.assertEqual(self.state(), ({"default": True, "second": True, "third": False}, "third"))

    def test_the_first_logins_task_complete_still_ending_the_rollout_parks_nothing_more(self):
        seat, _ = self.moved()
        self.prompt(seat)
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))

    def test_a_second_refusal_with_no_prompt_since_the_move_parks_nothing_more(self):
        _, rollout = self.moved()
        append(rollout, *refused("turn-2", SECOND_LIMIT, time.time() + 2))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))


if __name__ == "__main__":
    unittest.main()
