"""A tick that held the lock and ends with an asking left starts one more tick, never a chain.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): a Claude Code seat as
tests/test_key_a_tick_passes_over_a_seat_asked_for.py makes one, ak started only through `bin/ak`,
the whole file in one box (`rerun_boxed`).
"""

import fcntl, json, re, shlex, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import BOXED, REAL_TMUX, SOCKET, rerun_boxed
from fixtures.akseat import FIXTURES
from test_key_a_later_look_dismisses_the_limit_menu import ENDED
from test_key_a_limit_menu_is_dismissed import CONVERSATION, MENU, REFUSED, STOP, LimitSeat
import test_key_a_tick_passes_over_a_seat_asked_for as passes
import test_key_an_asking_starts_a_tick_when_none_runs as starts

PROMPT = (FIXTURES / "claude-prompt-pane.txt").read_text()
GH = """#!{python}
import json, os, subprocess, sys, time
from pathlib import Path
with open({calls!r}, "a") as out: out.write(json.dumps(sys.argv[1:]) + "\\n")
if {ask!r} and sys.argv[1:3] == ["api", "user"]:
    with open({transcript!r}, "a") as out: out.write({refused!r})
    screen = Path({screen!r}); tmp = screen.with_suffix(".new")
    tmp.write_text({menu!r}); tmp.replace(screen)
    tmux, deadline = ["tmux", "-L", {socket!r}], time.monotonic() + 30
    while {stop!r} not in subprocess.check_output([*tmux, "capture-pane", "-p", "-t", "=acme:"], text=True):
        assert time.monotonic() < deadline; time.sleep(0.05)
    pane, info = subprocess.check_output(
        [*tmux, "display-message", "-p", "-t", "=acme:", "#{{pane_id}} #{{socket_path}},#{{pid}},#{{session_id}}"],
        text=True).strip().split()
    log = Path({log!r})
    before = log.read_text(errors="replace").count("tick already running") if log.exists() else 0
    env = {{**os.environ, "AGENTKIT_SESSION": "acme", "TMUX": info.replace("$", ""), "TMUX_PANE": pane}}
    payload = json.dumps({{"hook_event_name": "PostToolUse", "tool_name": "ExitPlanMode"}})
    for cmd in {commands!r}: subprocess.run(["sh", "-c", cmd], input=payload, text=True, env=env, check=True)
    while not log.exists() or log.read_text(errors="replace").count("tick already running") <= before:
        assert time.monotonic() < deadline; time.sleep(0.05)
    tmp.write_text({prompt!r}); tmp.replace(screen)
print("error connecting to api.github.com", file=sys.stderr); sys.exit(1)
"""


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ATickEndingWithAnAskingStartsAnother(LimitSeat, unittest.TestCase):
    parked = passes.ATickPassesOverASeatAskedFor.parked
    account = passes.ATickPassesOverASeatAskedFor.account

    def setup_seat(self, ask=False):
        seat = starts.AnAskingStartsATickWhenNoneRuns.ready_seat(self)
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        transcript = self.home.write(
            f".claude/projects/{folder}/{CONVERSATION}.jsonl",
            json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        self.fake.answer("interactive", shlex.join(
            [sys.executable, str(seat.program), str(seat.screen_file), f"{seat.typed_file}.reopened"]))
        log = self.home.path / ".agentkit/tmp/watch.log"
        self.home.fake("gh", GH.format(
            python=sys.executable, calls=str(self.home.log("gh")), ask=ask,
            transcript=str(transcript), refused=json.dumps(REFUSED) + "\n",
            screen=str(seat.screen_file), menu=MENU, socket=SOCKET, stop=STOP, log=str(log),
            commands=self.hooks.commands("PostToolUse", "ExitPlanMode"), prompt=PROMPT))
        return seat, log

    def wait_ticks(self):
        mark, deadline = f"HOME={self.home.path}".encode(), time.monotonic() + 60
        def running(proc):
            try: return (mark in (proc / "environ").read_bytes().split(b"\0")
                         and b"watch" in (proc / "cmdline").read_bytes().split(b"\0"))
            except OSError: return False
        while any(running(proc) for proc in Path("/proc").glob("[0-9]*")):
            self.assertLess(time.monotonic(), deadline, "a tick is still running")
            time.sleep(0.05)

    def test_an_asking_left_past_the_last_take_starts_one_more_tick_and_no_third(self):
        _, log = self.setup_seat(ask=True)
        done = self.home.ak("watch")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.wait_ticks()
        said = log.read_text(errors="replace") if log.exists() else ""
        self.assertEqual((self.parked(), self.account()), ({"default": True, "second": False}, "second"), said)
        self.assertEqual(said.count("WARN GitHub is unavailable"), 1, said)
        self.assertEqual(self.home.calls("gh"), [["api", "user"], ["api", "user"]])

    def test_a_tick_ending_with_no_asking_standing_starts_no_further_tick(self):
        _, log = self.setup_seat(ask=False)
        done = self.home.ak("watch")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.wait_ticks()
        self.assertFalse(log.exists(), log.read_text(errors="replace") if log.exists() else "")
        self.assertEqual(self.home.calls("gh"), [["api", "user"]])

    def test_watch_while_the_lock_is_held_with_an_asking_standing_starts_nothing(self):
        seat, log = self.setup_seat(ask=False)
        with self.home.write(".agentkit/state/watch.tick.lock", "4242\n").open("a+") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seat.show(MENU); self.fire("PostToolUse", ENDED, pane=seat)
            deadline = time.monotonic() + 30
            while not log.exists() or "tick already running" not in log.read_text(errors="replace"):
                self.assertLess(time.monotonic(), deadline, "hook tick never hit held lock"); time.sleep(0.05)
            self.wait_ticks(); log.unlink()
            done = self.home.ak("watch"); self.wait_ticks()
        self.assertEqual((done.code, done.err), (0, ""))
        self.assertIn("tick already running (pid 4242,", done.out)
        self.assertFalse(log.exists(), log.read_text(errors="replace") if log.exists() else "")
        self.assertEqual((self.home.calls("gh"), self.parked()), ([], {"default": False, "second": False}))


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
