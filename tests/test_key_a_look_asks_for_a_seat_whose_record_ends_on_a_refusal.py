"""A look asks for a seat whose error record ends on a usage refusal, whatever its hooks say.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): a Codex seat with two logins beside a real
`ak watch` held at `gh api user` (after seat health), its last hook fact `UserPromptSubmit`
with no `Stop` after it, its rollout ending in 0.172.0's refusal `task_complete`.  The whole file
runs in one box (`rerun_boxed`), so any detached tick a look starts sweeps only this box's /tmp
and reaches no host browser.
"""

import json, shlex, socket, sys, time, unittest, uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import BOXED, REAL_TMUX, Home, rerun_boxed
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.hookdrive import Hooks
from test_key_a_limit_menu_is_dismissed import FINE, PROXIES
import test_key_a_look_that_reads_a_refusal_asks_for_its_seat as refusal_look
import test_key_a_tick_passes_over_a_seat_asked_for as passes

REFUSAL = "You've hit your usage limit."


def _entry(at, kind, **payload):
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return json.dumps({"timestamp": stamp, "type": kind, "payload": payload}) + "\n"


def _refusal(at):
    return _entry(at, "event_msg", type="task_complete", turn_id="turn-1", last_agent_message=None,
                  started_at=int(at), completed_at=int(at), duration_ms=200,
                  error={"message": REFUSAL, "codex_error_info": "usage_limit_exceeded"})


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ALookAsksForASeatWhoseRecordEndsOnARefusal(unittest.TestCase):
    tick_logs = passes.ATickPassesOverASeatAskedFor.tick_logs
    finish = passes.ATickPassesOverASeatAskedFor.finish
    look = refusal_look.ALookThatReadsARefusalAsksForItsSeat.look

    def codex_held_tick(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["astra"], providers={"openai": {"accounts": ["default", "second"]}})
        fake = fakeadapter.install(home, codex="pass")["codex"]
        token = uuid.uuid4().hex
        thread = f"019a0000-0000-7000-8000-{token[:12]}"
        seat = Seat(home, "acme", model="astra", screen="codex-working-pane.txt",
                    record={"account": "default", "codex_launch": token, "conversation": None, "id_source": None, "resumable": True})
        now, rollout = time.time(), home.path / f"rollout-{thread}.jsonl"
        rollout.write_text(
            _entry(now, "session_meta", session_id=thread, id=thread, cwd=str(seat.cwd), originator="codex_cli_rs", cli_version="0.172.0", thread_source="user")
            + _entry(now, "event_msg", type="task_started", turn_id="turn-1", started_at=int(now)))
        home.write(f".agentkit/state/codex-launch-{token}.json", {"launch": token, "cwd": str(seat.cwd), "expected": None, "remote": uuid.uuid4().hex,
            "event": {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread, "transcript_path": str(rollout), "cwd": str(seat.cwd)}})
        home.write(".codex/session_index.jsonl", json.dumps({"id": thread, "thread_name": "acme"}) + "\n")
        fired = Hooks(home, "codex").fire("UserPromptSubmit", {"prompt": "go"}, seat="acme", pane=seat, finished=True)
        self.assertEqual(fired.code, 0, fired.err)
        reading = {"provider": "openai", "resets": 0, "meters": [{"name": "weekly_all", "used": 10, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
            "providers": {"openai": {**reading, "accounts": {"default": reading, "second": reading}}}})
        fake.answer("usage", json.dumps(reading))
        fake.answer("interactive", shlex.join([sys.executable, str(PANE), str(FIXTURES / "codex-prompt-pane.txt"), f"{seat.typed_file}.reopened"]))
        waiting, release = home.root / "gh.waiting", home.root / "gh.release"
        home.fake("gh", f'#!/bin/sh\nif [ "$1" = "api" ] && [ "$2" = "user" ]; then\n  : > {shlex.quote(str(waiting))}\n'
                  f'  while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.05; done\n  printf \'{{"login": "acme"}}\\n\'\n'
                  'else printf \'{"items": []}\\n\'; fi\n')
        proc = home.spawn("watch", env={"AK_HOST_READINGS": json.dumps(FINE)})
        deadline = time.monotonic() + 60
        while not waiting.exists():
            self.assertIsNone(proc.poll(), f"watch exited {proc.returncode}:\n{self.tick_logs()}")
            self.assertLess(time.monotonic(), deadline, self.tick_logs())
            time.sleep(0.05)
        return seat, rollout, proc, release

    def parked(self, provider="openai"):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.err)
        return {login: bool(entry.get("exhausted")) for login, entry in json.loads(done.out)["providers"][provider]["accounts"].items()}

    def test_a_look_over_a_refused_codex_record_has_the_running_tick_park_the_login(self):
        seat, rollout, proc, release = self.codex_held_tick()
        rollout.write_text(rollout.read_text() + _refusal(time.time()))
        self.look(seat)
        self.assertEqual(self.parked(), {"default": False, "second": False})
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_newer_task_started_after_the_refusal_makes_no_asking(self):
        seat, rollout, proc, release = self.codex_held_tick()
        now = time.time()
        before = rollout.read_text() + _refusal(now)
        rollout.write_text(before + _entry(now, "event_msg", type="task_started", turn_id="turn-2", started_at=int(now)))
        self.look(seat)
        rollout.write_text(before)  # expose the refusal before releasing so any stray asking would park it
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": False, "second": False})

    def test_a_refusal_already_held_as_handled_makes_no_asking(self):
        seat, rollout, proc, release = self.codex_held_tick()
        rollout.write_text(rollout.read_text() + _refusal(time.time()))
        state = self.home.path / ".agentkit/state/seat-acme.json"
        saved = json.loads(state.read_text())
        state.write_text(json.dumps({**saved, "usage_refusal": {"line": REFUSAL, "at": time.time(), "handled": True}}) + "\n")
        self.look(seat)
        state.write_text(json.dumps(saved) + "\n")  # clear handled before releasing so any stray asking would park it
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": False, "second": False})

    def test_a_working_antigravity_seat_makes_no_asking(self):
        seat, proc, release = refusal_look.ALookThatReadsARefusalAsksForItsSeat.held_tick(self)
        seat.show((FIXTURES / "antigravity-stall-pane.txt").read_text().replace("? for shortcuts", "esc to cancel  "))
        self.look(seat)
        seat.show("antigravity-stall-pane.txt")
        self.finish(proc, release)
        self.assertEqual(self.parked("google"), {"default": False, "second": False})


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
