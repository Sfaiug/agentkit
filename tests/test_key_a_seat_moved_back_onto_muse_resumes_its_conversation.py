"""One watch tick returns three Claude seats to Muse. Only the logged session resumes."""

import json
import os
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class ASeatMovedBackOntoMuseResumesItsConversation(unittest.TestCase):
    def test_return_to_muse(self):
        with Home() as home:
            akconfig.write(home, {"beta-one": "muse", "acme-one": "claude"}, workers=["beta-one"])
            muse = fakeadapter.install(home, muse="pass", claude="pass")["muse"]
            muse.answer("interactive", "", 3, given=["new"])  # Muse cannot take a caller's new id
            now = time.time()
            seats = ("logged", "no-folder", "empty-folder")
            for name in seats:
                cwd = home.path / "code" / name
                seat = Seat(home, name, model="acme-one", cwd=cwd, record={
                    "back_to": "beta-one", "auto_moved_at": now - 3660,
                    "continue_with": {"orchestrator": ["acme-one"]},
                    "left": [{"harness": "muse", "conversation": f"muse-{name}",
                              "cwd": str(cwd), "account": "second"}]})
                tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
                os.utime(tty, (now - 600,) * 2)

            store = home.path / ".local/share/muse/sessions/2026/12/08"
            home.write(store / "muse-logged/session.jsonl", "")
            (store / "muse-empty-folder").mkdir()
            meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400,
                     "used": 20}
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {p: {"provider": p, "resets": 0, "meters": [meter]}
                              for p in ("anthropic", "meta")}})

            tick = home.tick()
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            for name in seats:
                with self.subTest(name=name):
                    record = json.loads((home.path / f".agentkit/state/session-{name}.json").read_text())
                    self.assertEqual(record["orchestrator"], "beta-one")
                    launches = [call["argv"][2:] for call in muse.calls("interactive")
                                if call["env"].get("AGENTKIT_SESSION") == name
                                and call["argv"][-1] != "new"]
                    self.assertEqual(launches, [["muse-logged"]] if name == "logged" else [[]])

            # Before any Muse hook runs, the next launch must find the session in the receipt.
            closed = home.tmux("kill-session", "-t", "=logged")
            self.assertEqual(closed.code, 0, closed.err)
            before = len(muse.calls("interactive"))
            resumed = home.ak("orch", "logged", "--dry-run")
            self.assertEqual(resumed.code, 0, resumed.err)
            self.assertEqual([call["argv"][2:] for call in muse.calls("interactive")[before:]],
                             [["muse-logged"]])


if __name__ == "__main__":
    unittest.main()
