"""A tick returning seats to OpenCode reopens any session its launch can carry."""

import json
import os
from pathlib import Path
import sys
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import AK, REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading
from test_key_usage_return_resumes_every_harness import opencode_session


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class ASeatMovedBackOntoOpenCodeResumesItsConversation(unittest.TestCase):
    def test_return_uses_any_readable_database(self):
        with Home() as home:
            akconfig.write(home, {"beta-one": {"harness": "opencode", "provider": "beta"},
                                  "acme-one": "claude"}, workers=["beta-one"])
            adapter = fakeadapter.install(home, opencode="pass", claude="pass")["opencode"]
            adapter.answer("interactive", "", 3, given=["new"])  # OpenCode assigns its own IDs
            now = time.time()
            data = home.path / "data"
            home.env["XDG_DATA_HOME"] = str(data)
            stores = {"usual": "opencode.db", "second": "opencode-second.db",
                      "absent": None, "broken": "opencode-broken.db"}
            for name, store in stores.items():
                sid, cwd = f"ses_{name}", home.path / "code" / name
                if store:
                    path = data / "opencode" / store
                    opencode_session(path, sid, cwd)
                    if name == "broken":
                        with path.open("r+b") as db:
                            db.write(b"damaged database")
                seat = Seat(home, name, model="acme-one", record={
                    "back_to": "beta-one", "auto_moved_at": now - 3660,
                    "continue_with": {"orchestrator": ["acme-one"]},
                    "left": [{"harness": "opencode", "conversation": sid, "cwd": str(cwd)}]})
                tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
                os.utime(tty, (now - 600,) * 2)
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now, "providers": {
                    p: {"provider": p, "resets": 0, **reading(now, 20)} for p in ("beta", "anthropic")}})

            tick = home.tick()
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            resolved = home.run(sys.executable, "-c",
                                "import json; from agentkit import config; "
                                "from agentkit.harness import opencode; "
                                "print(json.dumps({n: opencode.conversation(r) "
                                "for n, r in config.session_records().items()}))",
                                cwd=Path(AK).resolve().parents[1])
            self.assertEqual(resolved.code, 0, resolved.err)
            conversations = json.loads(resolved.out)
            for name in stores:
                with self.subTest(seat=name):
                    launches = [call["argv"][2:] for call in adapter.calls("interactive")
                                if call["env"].get("AGENTKIT_SESSION") == name]
                    expected = f"ses_{name}" if name in ("usual", "second") else None
                    self.assertEqual([args for args in launches if args[-1:] != ["new"]],
                                     [[expected] if expected else []])
                    self.assertEqual(conversations[name], expected)


if __name__ == "__main__":
    unittest.main()
