"""A Muse seat's Stop asks whether its login is wrongly parked, as an enforced harness's Stop does.

A Muse seat's hooks carry AGENTKIT_ACCOUNT from its launch (set, and empty for the usual login),
and hooks/seat-state.sh hands a nudged harness's Stop to `turn_end.unpark` when that variable is
set: a refusal made before the turn's prompt goes for that login alone, one made after stays, and
a Stop fired by a launch made for the usual login leaves the named login parked.
"""

import json, sys, time, unittest, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, musetui
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from fixtures.hookdrive import ROOT
from fixtures.unparking import LOGINS, MARK
from test_key_a_muse_prompt_stamps_its_turn import PROMPT, WITH_PROMPT, install_fake
from test_key_muse_hooks import FIXTURES, settings

TESTS = Path(__file__).resolve().parent
# Muse 1.4.25: its Stop hook payload of an answered turn.
STOP = {"hook_event_name": "Stop", "last_assistant_message": "Hello.", "stop_hook_active": False,
        "session_id": "01a2237d-6f3f-7d43-b79c-30db444dc81f",
        "turn_id": "01a2237d-77a0-70d0-8d6b-e33f8438a146", "model": "muse-spark-1.3",
        "model_provider": "meta"}


def write_usage(home):
    now = time.time()
    room = {"provider": "meta", "resets": 0, "meters": [
        {"name": "session", "used": 25, "window_secs": 18000, "resets_at": now + 10800},
        {"name": "weekly_all", "used": 25, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
    home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {"meta": {
        **room, "accounts": {login: room for login in LOGINS}}}})
    return now


def prepare(home, seat_account):
    for login in (".config", ".muse-second"):
        home.write(f"{login}/muse/auth.json", {"providers": {"meta": {"user_email": "acme@example.com"}}})
    akconfig.write(home, ["spark"], providers={"meta": {"mode": "subscription", "accounts": LOGINS, "seat_account": seat_account}})
    return write_usage(home)

def mark(home, login, at):
    done = home.run(sys.executable, "-c", MARK, str(TESTS.parent), str(TESTS), "meta", login, repr(at), "spark")
    assert done.code == 0, done.err

def parked(home):
    done = home.ak("usage", "--json"); assert done.code == 0, done.out + done.err
    logins = json.loads(done.out)["providers"]["meta"]["accounts"]
    return {login: logins[login]["exhausted"] for login in LOGINS}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AStopUnparksOnANudgedHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home(); cls.addClassCleanup(home.close)
        install_fake(home, WITH_PROMPT)
        (home.root / "question.txt").write_text((FIXTURES / "muse-prompt-pane.txt").read_text())
        cls.usual = cls._launch("default")
        for _ in range(2):
            done = home.ak("orch", "stop", "acme"); assert done.code == 0, done.out + done.err
        (home.root / "argv-acme.json").unlink(missing_ok=True)
        cls.hooks = cls._launch("second")
        record = json.loads((home.path / ".agentkit/state/session-acme.json").read_text())
        assert record.get("account") == "second", record

    @classmethod
    def _launch(cls, seat_account):
        prepare(cls.home, seat_account)
        argv = cls.home.root / "argv-acme.json"
        term = Terminal(cls.home, "orch", "acme", "--model", "spark", "--workers", "spark", size=(120, 40))
        deadline = time.monotonic() + 60
        while not argv.exists() or not argv.read_text().endswith("]"):
            if time.monotonic() > deadline:
                raise AssertionError(f"no muse started:\n{term.screen()}")
            time.sleep(0.05)
        return settings(json.loads(argv.read_text()))

    def fire(self, payload, hooks=None):
        for group in (hooks or self.hooks)[payload["hook_event_name"]]:
            for hook in group["hooks"]:
                done = self.home.run("sh", "-c", hook["command"], input=json.dumps(payload))
                self.assertEqual((done.code, done.out, done.err), (0, "", ""))

    def park_both(self):
        now = write_usage(self.home)
        for login in LOGINS: mark(self.home, login, now - 60)
        self.assertEqual(parked(self.home), {"default": True, "second": True})

    def test_its_stop_unparks_that_login_alone(self):
        log = self.home.path / ".local/share/muse/sessions/2026/11/29" / STOP["session_id"] / "session.jsonl"
        for with_log in (False, True):
            with self.subTest(with_log=with_log):
                log.unlink(missing_ok=True)
                if with_log: log.parent.mkdir(parents=True, exist_ok=True); log.write_text("")
                before = time.time(); self.park_both(); self.fire(PROMPT); self.fire(STOP)
                self.assertEqual(parked(self.home), {"default": True, "second": False})
                seat = json.loads((self.home.path / ".agentkit/state/seat-acme.json").read_text())
                self.assertGreater(seat["stall_over"], before)      # what stalled there before is over, too

    def test_a_parking_made_after_the_prompt_stays(self):
        now = write_usage(self.home); mark(self.home, "default", now - 60)
        self.fire(PROMPT)
        turn = json.loads((self.home.path / ".agentkit/state/stop-acme.json").read_text())["turn"]
        mark(self.home, "second", turn + 60)
        self.assertEqual(parked(self.home), {"default": True, "second": True})
        self.fire(STOP)
        self.assertEqual(parked(self.home), {"default": True, "second": True})

    def test_a_stop_from_the_usual_login_launch_stays_parked(self):
        self.park_both(); self.fire(PROMPT); self.fire(STOP, hooks=self.usual)
        self.assertEqual(parked(self.home), {"default": True, "second": True})

    def test_interrupt_and_unset_account_ask_nothing(self):
        self.park_both(); self.fire(PROMPT); self.fire({**STOP, "hook_event_name": "Interrupt"})
        self.assertEqual(parked(self.home), {"default": True, "second": True})
        with Home() as home:
            now = prepare(home, "default")
            home.write(".agentkit/state/session-beta.json", {"orchestrator": "spark", "workers": ["spark"]})
            home.write(".agentkit/state/stop-beta.json", {"session": "beta", "turn": now, "blocks": 0})
            mark(home, "default", now - 60)
            done = home.run("bash", str(ROOT / "hooks/seat-state.sh"), input=json.dumps(STOP),
                            env={"AGENTKIT_SESSION": "beta"})
            self.assertEqual((done.code, done.out, done.err), (0, "", ""))
            self.assertEqual(parked(home), {"default": True, "second": False})

    def test_a_settings_file_stop_after_new_carries_its_muses_login(self):
        with Home() as home:
            musetui.install(home); now = prepare(home, "second")
            Terminal(home, "orch", "acme", "--model", "spark", "--workers", "spark", size=(120, 40))
            musetui.started(home, "acme")
            for login in LOGINS: mark(home, login, now - 60)
            home.write(".agentkit/state/stop-acme.json", {"session": "acme", "turn": now, "blocks": 0})
            musetui.fire(home, "acme", {**STOP, "session_id": str(uuid.uuid4())})
            self.assertEqual(parked(home), {"default": True, "second": False})

    def test_a_failed_fact_write_still_looks_and_unparks(self):
        with Home() as home:
            now = prepare(home, "second"); state = home.path / ".agentkit/state"
            home.write(".agentkit/state/session-beta.json", {"orchestrator": "spark", "workers": ["spark"], "account": "second"})
            home.write(".agentkit/state/stop-beta.json", {"session": "beta", "turn": now, "blocks": 0})
            (state / ".hook-beta.lock").mkdir(); mark(home, "second", now - 60); looked = home.root / "looked"
            home.fake("python3", f'#!/bin/sh\ncase "$1" in */agentkit/looker.py) '
                      f'printf "%s\\n" "$2" >"{looked}"; exit 0;; esac\nexec "{sys.executable}" "$@"\n')
            env = {"AGENTKIT_SESSION": "beta", "AGENTKIT_ACCOUNT": "second", "TMUX": "fake", "TMUX_PANE": "%1"}
            for event in ("StopFailure", "Stop"):
                done = home.run("bash", str(ROOT / "hooks/seat-state.sh"),
                                input=json.dumps({**STOP, "hook_event_name": event, "background_tasks": []}), env=env)
                self.assertEqual((done.code, done.out, done.err), (0, "", ""))
                if event == "StopFailure":
                    self.assertFalse(looked.exists()); self.assertEqual(parked(home), {"default": False, "second": True})
            self.assertEqual(parked(home), {"default": False, "second": False})
            deadline = time.monotonic() + 10
            while not looked.exists() and time.monotonic() < deadline: time.sleep(0.05)
            self.assertEqual(looked.read_text().strip() if looked.exists() else "", "beta")


if __name__ == "__main__":
    unittest.main()
