"""A look reading a usage refusal on a harness with no failed-turn hook asks for its seat.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): an Antigravity seat beside a real `ak watch` held
at `gh api user` (after seat health).  The look settles nothing; the released tick parks it.
The whole file runs in one box (`rerun_boxed`), so any detached tick a look starts sweeps only
this box's /tmp and reaches no host browser.
"""

import json, shlex, socket, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import BOXED, REAL_TMUX, Home, rerun_boxed
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.hookdrive import ROOT, _env
from test_key_a_limit_menu_is_dismissed import FINE, PROXIES
import test_key_a_tick_passes_over_a_seat_asked_for as passes


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ALookThatReadsARefusalAsksForItsSeat(unittest.TestCase):
    tick_logs = passes.ATickPassesOverASeatAskedFor.tick_logs
    finish = passes.ATickPassesOverASeatAskedFor.finish

    def held_tick(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["gemini"], providers={"google": {"accounts": ["default", "second"]}})
        fake = fakeadapter.install(home, antigravity="pass")["antigravity"]
        seat = Seat(home, "acme", model="gemini", screen="antigravity-prompt-pane.txt",
                    record={"account": "default"})
        now = time.time()
        reading = {"provider": "google", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 10, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
            "providers": {"google": {**reading, "accounts": {"default": reading, "second": reading}}}})
        fake.answer("usage", json.dumps(reading))
        fake.answer("interactive", shlex.join([sys.executable, str(PANE),
            str(FIXTURES / "antigravity-prompt-pane.txt"), f"{seat.typed_file}.reopened"]))
        waiting, release = home.root / "gh.waiting", home.root / "gh.release"
        home.fake("gh", f'#!/bin/sh\nif [ "$1" = "api" ] && [ "$2" = "user" ]; then\n'
                  f'  : > {shlex.quote(str(waiting))}\n'
                  f'  while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.05; done\n'
                  '  printf \'{"login": "acme"}\\n\'\nelse printf \'{"items": []}\\n\'; fi\n')
        proc = home.spawn("watch", env={"AK_HOST_READINGS": json.dumps(FINE)})
        deadline = time.monotonic() + 60
        while not waiting.exists():
            self.assertIsNone(proc.poll(), f"watch exited {proc.returncode}:\n{self.tick_logs()}")
            self.assertLess(time.monotonic(), deadline, self.tick_logs())
            time.sleep(0.05)
        return seat, proc, release

    def look(self, seat):
        done = self.home.run("python3", str(ROOT / "agentkit" / "looker.py"), "acme",
                             env=_env(self.home, "acme", seat, None))
        self.assertEqual(done.code, 0, done.err)

    def parked(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.err)
        return {login: bool(entry.get("exhausted")) for login, entry in
                json.loads(done.out)["providers"]["google"]["accounts"].items()}

    def test_a_look_over_a_refusal_at_the_prompt_has_the_running_tick_park_the_login(self):
        seat, proc, release = self.held_tick()
        seat.show("antigravity-stall-pane.txt")
        self.look(seat)
        self.assertEqual(self.parked(), {"default": False, "second": False})
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_look_over_no_refusal_at_the_prompt_leaves_both_logins_unparked(self):
        seat, proc, release = self.held_tick()
        self.look(seat)
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": False, "second": False})


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
