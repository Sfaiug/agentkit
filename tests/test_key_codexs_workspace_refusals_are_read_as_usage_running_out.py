"""Codex's workspace spend-cap and out-of-credits refusals are read as the login's usage running out.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): a Codex seat on two logins built as
tests/test_key_a_look_asks_for_a_seat_whose_record_ends_on_a_refusal.py builds one, its rollout
ending in a 0.172.0 refusal `task_complete` (spend cap or out of credits) or an answered turn
whose answer holds both words.
"""

import json, shlex, socket, sys, time, unittest, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import _FILES, REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.hookdrive import Hooks
from test_key_a_limit_menu_is_dismissed import FINE, PROXIES
from test_key_a_look_asks_for_a_seat_whose_record_ends_on_a_refusal import _entry

SPEND_CAP = (
    "You hit your spend cap set by the owner of your workspace. "
    "Ask an owner to increase your spend cap to continue."
)
OUT_OF_CREDITS = (
    "Your workspace is out of credits. "
    "Ask your workspace owner to refill in order to continue."
)
ANSWER = (
    "Handled both workspace refusals: hitting a spend cap and running out of credits."
)


def _refusal(at, message):
    return _entry(at, "event_msg", type="task_complete", turn_id="turn-1", last_agent_message=None,
                  started_at=int(at), completed_at=int(at), duration_ms=200,
                  error={"message": message, "codex_error_info": "usage_limit_exceeded"})


def _answered(at, text):
    return (
        _entry(at, "response_item", type="message", id="msg_01acme", role="assistant",
               content=[{"type": "output_text", "text": text}])
        + _entry(at, "event_msg", type="task_complete", turn_id="turn-1", last_agent_message=text,
                 started_at=int(at), completed_at=int(at), duration_ms=200)
    )


@unittest.skipUnless(REAL_TMUX and boxable(_FILES), "no tmux, or no bwrap for a tick's own /tmp")
class CodexsWorkspaceRefusalsAreReadAsUsageRunningOut(unittest.TestCase):
    def pass_seat(self, ending, *, screen="codex-working-pane.txt", stopped=False):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["astra"], providers={"openai": {"accounts": ["default", "second"]}})
        fake = fakeadapter.install(home, codex="pass")["codex"]
        token = uuid.uuid4().hex
        thread = f"019a0000-0000-7000-8000-{token[:12]}"
        seat = Seat(home, "acme", model="astra", screen=screen, composer="›",
                    record={"account": "default", "codex_launch": token, "conversation": None,
                            "id_source": None, "resumable": True})
        now, rollout = time.time(), home.path / f"rollout-{thread}.jsonl"
        rollout.write_text(
            _entry(now, "session_meta", session_id=thread, id=thread, cwd=str(seat.cwd),
                   originator="codex_cli_rs", cli_version="0.172.0", thread_source="user")
            + _entry(now, "event_msg", type="task_started", turn_id="turn-1", started_at=int(now)))
        home.write(f".agentkit/state/codex-launch-{token}.json", {
            "launch": token, "cwd": str(seat.cwd), "expected": None, "remote": uuid.uuid4().hex,
            "event": {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread,
                      "transcript_path": str(rollout), "cwd": str(seat.cwd)}})
        home.write(".codex/session_index.jsonl", json.dumps({"id": thread, "thread_name": "acme"}) + "\n")
        hooks = Hooks(home, "codex")
        fired = hooks.fire("UserPromptSubmit", {"prompt": "go"}, seat="acme", pane=seat, finished=True)
        self.assertEqual(fired.code, 0, fired.err)
        rollout.write_text(rollout.read_text() + ending(time.time()))
        if stopped:
            fired = hooks.fire("Stop", {}, seat="acme", pane=seat, finished=True)
            self.assertEqual(fired.code, 0, fired.err)
        reading = {"provider": "openai", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 10, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
            "providers": {"openai": {**reading, "accounts": {"default": reading, "second": reading}}}})
        fake.answer("usage", json.dumps(reading))
        fake.answer("interactive", shlex.join([
            sys.executable, str(PANE), str(FIXTURES / "codex-prompt-pane.txt"),
            f"{seat.typed_file}.reopened", "›"]))
        done = home.ak("watch", boxed=True, env={"AK_HOST_READINGS": json.dumps(FINE)})
        self.assertEqual(done.code, 0, done.out + done.err)
        usage = home.ak("usage", "--json")
        self.assertEqual(usage.code, 0, usage.out + usage.err)
        accounts = json.loads(usage.out)["providers"]["openai"]["accounts"]
        parked = {login: bool(entry.get("exhausted")) for login, entry in accounts.items()}
        account = json.loads((home.path / ".agentkit/state/session-acme.json").read_text()).get("account")
        return parked, account

    def test_spend_cap_refusal_parks_first_login_and_moves_seat_to_second(self):
        self.assertEqual(
            self.pass_seat(lambda at: _refusal(at, SPEND_CAP)),
            ({"default": True, "second": False}, "second"))

    def test_out_of_credits_refusal_parks_first_login_and_moves_seat_to_second(self):
        self.assertEqual(
            self.pass_seat(lambda at: _refusal(at, OUT_OF_CREDITS)),
            ({"default": True, "second": False}, "second"))

    def test_answered_turn_holding_both_words_parks_nothing(self):
        pane = (FIXTURES / "codex-prompt-pane.txt").read_text().replace(
            "› Ask Codex to do anything", f"• {ANSWER}\n\n› Ask Codex to do anything")
        self.assertEqual(
            self.pass_seat(lambda at: _answered(at, ANSWER), screen=pane, stopped=True),
            ({"default": False, "second": False}, "default"))


if __name__ == "__main__":
    unittest.main()
