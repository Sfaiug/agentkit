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

MIDTURN_LINE = ("Your process was ended, not by you, in the middle of a turn. "
                "Continue that turn and finish it; do not start over.")


def kill_pane(home, seat):
    """End the seat's harness process from outside and wait for tmux to mark its pane dead."""
    pid = int(home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_pid}").out.strip())
    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 30
    while home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_dead}").out.strip() != "1":
        assert time.monotonic() < deadline, f"pane {seat.pane} never died"
        time.sleep(0.05)


def wait_ticks(home):
    """Wait until every detached `ak watch` started under `home` has exited."""
    mark, deadline = f"HOME={home.path}".encode(), time.monotonic() + 60
    def running(proc):
        try:
            return (mark in (proc / "environ").read_bytes().split(b"\0")
                    and b"watch" in (proc / "cmdline").read_bytes().split(b"\0"))
        except OSError:
            return False
    while any(running(proc) for proc in Path("/proc").glob("[0-9]*")):
        assert time.monotonic() < deadline, "a started tick is still running"
        time.sleep(0.05)


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ASeatRelaunchedWithALineToTypeIsTypedItByATickStartedThen(unittest.TestCase):
    def test_a_no_first_prompt_seat_ended_mid_turn_is_typed_its_line_once_by_a_started_tick(self):
        with Home() as home:
            home.env["AK_HOST_READINGS"] = json.dumps(FINE)
            akconfig.write(home, ["mimo"])
            fake = fakeadapter.install(home, opencode="pass")["opencode"]
            now, sid = time.time(), "ses_acme"
            reading = {"provider": "mimo", "resets": 0, "meters": []}
            fake.answer("usage", json.dumps(reading))
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {"mimo": {**reading, "accounts": {"default": reading}}}})
            home.write(".agentkit/state/gc.json", {"started_at": now})
            seat = Seat(home, "acme", model="mimo", screen="opencode-prompt-pane.txt",
                        composer="┃  Ask anything…",
                        record={"conversation": sid, "launched": int(now) - 600})
            reopened = home.root / "panes/acme.reopened.typed"
            screens = home.write("opencode-screens.json", {
                MIDTURN_LINE: (FIXTURES / "opencode-working-pane.txt").read_text()})
            fake.answer("interactive", shlex.join([
                sys.executable, str(PANE), str(seat.screen_file), str(reopened),
                "┃  Ask anything…", str(screens)]))
            fired = home.run("bash", str(ROOT / "hooks/seat-state.sh"),
                             input=json.dumps({"hook_event_name": "UserPromptSubmit",
                                               "session_id": sid, "prompt": "go"}),
                             env={"AGENTKIT_SESSION": "acme"})
            self.assertEqual(fired.code, 0, fired.err)
            kill_pane(home, seat)

            done = home.ak("orch", "ended", "acme", str(int(now)))
            self.assertEqual(done.code, 0, done.out + done.err)

            lines_file = reopened.with_name(reopened.name + ".lines")
            watch_state = home.path / ".agentkit/state/watch.json"
            log, deadline = home.path / ".agentkit/tmp/watch.log", time.monotonic() + 60
            while True:
                lines = ([json.loads(r) for r in lines_file.read_text().splitlines() if r]
                         if lines_file.exists() else [])
                try:
                    tick = json.loads(watch_state.read_text()).get("tick") or {}
                except (OSError, ValueError):
                    tick = {}
                if lines and tick.get("ended_at"):
                    break
                self.assertLess(time.monotonic(), deadline,
                                log.read_text(errors="replace") if log.exists() else "no watch.log")
                time.sleep(0.1)
            wait_ticks(home)

            launches = fake.calls("interactive")
            self.assertEqual(len(launches), 1, launches)
            self.assertIn(sid, launches[0]["argv"])
            self.assertFalse(launches[0]["env"].get("AGENTKIT_FIRST_PROMPT"))
            self.assertEqual(lines, [MIDTURN_LINE])
            typed = reopened.read_bytes()
            self.assertEqual(compose(typed.decode("utf-8", errors="replace"))[:2],
                             ("", [MIDTURN_LINE]))
            self.assertEqual((typed.count(MIDTURN_LINE.encode()),
                              typed.count(b"\r") + typed.count(b"\n")), (1, 1), typed)

    def test_a_first_prompt_seat_ended_mid_turn_opens_on_its_line_and_starts_no_tick(self):
        with Home() as home:
            home.env["AK_HOST_READINGS"] = json.dumps(FINE)
            akconfig.write(home, ["opus"])
            fake = fakeadapter.install(home, claude="pass")["claude"]
            now, sid = time.time(), "0b9c6f4e-1d2a-4c3b-8e5f-6a7b8c9d0e1f"
            seat = Seat(home, "acme", model="opus", screen="claude-prompt-pane.txt",
                        record={"conversation": sid, "launched": int(now) - 600})
            home.write(conversation(home, seat),
                       json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
            reopened = home.root / "panes/acme.reopened.typed"
            fake.answer("interactive", shlex.join([
                sys.executable, str(PANE), str(seat.screen_file), str(reopened)]))
            fired = Hooks(home, "claude").fire("UserPromptSubmit", {"prompt": "go"},
                                               seat="acme", finished=True)
            self.assertEqual(fired.code, 0, fired)
            kill_pane(home, seat)

            lock = home.path / ".agentkit/state/watch.tick.lock"
            watch_state, watch_log = home.path / ".agentkit/state/watch.json", home.path / ".agentkit/tmp/watch.log"
            asks = home.path / ".agentkit/state/seat-pass"
            self.assertEqual((lock.exists(), watch_state.exists()), (False, False))

            done = home.ak("orch", "ended", "acme", str(int(now)))
            self.assertEqual(done.code, 0, done.out + done.err)

            launches = fake.calls("interactive")
            self.assertEqual(len(launches), 1, launches)
            self.assertIn(sid, launches[0]["argv"])
            self.assertEqual(launches[0]["env"].get("AGENTKIT_FIRST_PROMPT"), MIDTURN_LINE)
            self.assertEqual(list(asks.iterdir()) if asks.exists() else [], [])
            self.assertEqual((lock.exists(), watch_state.exists(), watch_log.exists()),
                             (False, False, False))
            self.assertFalse(reopened.exists())


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
