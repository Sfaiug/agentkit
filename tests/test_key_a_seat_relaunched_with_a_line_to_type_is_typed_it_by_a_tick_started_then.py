"""A seat reopened with a line its harness does not take as a first prompt starts a tick then.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): the whole file runs in one box (`rerun_boxed`),
as tests/test_key_an_asking_starts_a_tick_when_none_runs.py does, and starts no tick itself.
"""

import json, os, shlex, signal, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import BOXED, REAL_TMUX, Home, rerun_boxed
from fixtures.akpane import compose
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.hookdrive import ROOT, Hooks, conversation
from test_key_a_limit_menu_is_dismissed import FINE
from test_key_usage_return_resumes_every_harness import opencode_session

MIDTURN_LINE = ("Your process was ended, not by you, in the middle of a turn. "
                "Continue that turn and finish it; do not start over.")


def end_pane(home, seat, now):
    os.kill(int(home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_pid}").out.strip()), signal.SIGKILL)
    deadline = time.monotonic() + 30
    while home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_dead}").out.strip() != "1":
        assert time.monotonic() < deadline, f"pane {seat.pane} never died"; time.sleep(0.05)
    done = home.ak("orch", "ended", seat.name, str(int(now)))
    assert done.code == 0, done.out + done.err


def wait_ticks(home):
    mark, deadline = f"HOME={home.path}".encode(), time.monotonic() + 60
    def running(p):
        try: return mark in (p / "environ").read_bytes().split(b"\0") and b"watch" in (p / "cmdline").read_bytes().split(b"\0")
        except OSError: return False
    while any(running(p) for p in Path("/proc").glob("[0-9]*")):
        assert time.monotonic() < deadline, "a started tick is still running"; time.sleep(0.05)


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ASeatRelaunchedWithALineToTypeIsTypedItByATickStartedThen(unittest.TestCase):
    def setup_seat(self, home, model, harness, sid, screen, composer="❯", extra=()):
        home.env["AK_HOST_READINGS"] = json.dumps(FINE)
        akconfig.write(home, [model])
        fake = fakeadapter.install(home, **{harness: "pass"})[harness]
        now = time.time()
        seat = Seat(home, "acme", model=model, screen=screen, composer=composer,
                    record={"conversation": sid, "launched": int(now) - 600})
        reopened = home.root / "panes/acme.reopened.typed"
        fake.answer("interactive", shlex.join([sys.executable, str(PANE), str(seat.screen_file), str(reopened), *extra]))
        return fake, seat, reopened, now

    def test_a_no_first_prompt_seat_ended_mid_turn_is_typed_its_line_once_by_a_started_tick(self):
        with Home() as home:
            sid, reading = "ses_acme", {"provider": "mimo", "resets": 0, "meters": []}
            screens = home.write("opencode-screens.json", {MIDTURN_LINE: (FIXTURES / "opencode-working-pane.txt").read_text()})
            fake, seat, reopened, now = self.setup_seat(home, "mimo", "opencode", sid, "opencode-prompt-pane.txt",
                                                        "┃  Ask anything…", ("┃  Ask anything…", str(screens)))
            opencode_session(home.path / ".local/share/opencode/opencode.db", sid, seat.cwd)
            fake.answer("usage", json.dumps(reading))
            home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now, "providers": {"mimo": {**reading, "accounts": {"default": reading}}}})
            home.write(".agentkit/state/gc.json", {"started_at": now})
            self.assertEqual(home.run("bash", str(ROOT / "hooks/seat-state.sh"), env={"AGENTKIT_SESSION": "acme"},
                                      input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": "go"})).code, 0)
            end_pane(home, seat, now)
            lines_file, watch_state, log = reopened.with_name(reopened.name + ".lines"), home.path / ".agentkit/state/watch.json", home.path / ".agentkit/tmp/watch.log"
            deadline = time.monotonic() + 60
            while True:
                lines = [json.loads(r) for r in lines_file.read_text().splitlines() if r] if lines_file.exists() else []
                try: tick = json.loads(watch_state.read_text()).get("tick") or {}
                except (OSError, ValueError): tick = {}
                if lines and tick.get("ended_at"): break
                self.assertLess(time.monotonic(), deadline, log.read_text(errors="replace") if log.exists() else "no watch.log"); time.sleep(0.1)
            wait_ticks(home)
            launches, typed = fake.calls("interactive"), reopened.read_bytes()
            self.assertEqual((len(launches), sid in launches[0]["argv"], bool(launches[0]["env"].get("AGENTKIT_FIRST_PROMPT")),
                              lines, compose(typed.decode("utf-8", errors="replace"))[:2],
                              typed.count(MIDTURN_LINE.encode()), typed.count(b"\r") + typed.count(b"\n")),
                             (1, True, False, [MIDTURN_LINE], ("", [MIDTURN_LINE]), 1, 1), (launches, typed))

    def test_a_first_prompt_seat_ended_mid_turn_opens_on_its_line_and_starts_no_tick(self):
        with Home() as home:
            sid = "0b9c6f4e-1d2a-4c3b-8e5f-6a7b8c9d0e1f"
            fake, seat, reopened, now = self.setup_seat(home, "opus", "claude", sid, "claude-prompt-pane.txt")
            home.write(conversation(home, seat), json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
            self.assertEqual(Hooks(home, "claude").fire("UserPromptSubmit", {"prompt": "go"}, seat="acme", finished=True).code, 0)
            lock, watch_state = home.path / ".agentkit/state/watch.tick.lock", home.path / ".agentkit/state/watch.json"
            watch_log, asks = home.path / ".agentkit/tmp/watch.log", home.path / ".agentkit/state/seat-pass"
            self.assertEqual((lock.exists(), watch_state.exists()), (False, False))
            end_pane(home, seat, now)
            launches = fake.calls("interactive")
            self.assertEqual((len(launches), sid in launches[0]["argv"], launches[0]["env"].get("AGENTKIT_FIRST_PROMPT"),
                              list(asks.iterdir()) if asks.exists() else [], lock.exists(),
                              watch_state.exists(), watch_log.exists(), reopened.exists()),
                             (1, True, MIDTURN_LINE, [], False, False, False, False), launches)


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
