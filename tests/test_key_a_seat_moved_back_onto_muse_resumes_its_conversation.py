"""One watch tick returns Claude and OpenCode seats to the sessions Muse still logs."""

import json
import os
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class ASeatMovedBackOntoMuseResumesItsConversation(unittest.TestCase):
    def test_return_to_muse(self):
        with Home() as home:
            models = {"beta-one": "muse", "acme-one": "claude", "acme-two": "opencode"}
            akconfig.write(home, models, workers=["beta-one"])
            muse = fakeadapter.install(home, **dict.fromkeys(models.values(), "pass"))["muse"]
            muse.answer("interactive", "", 3, given=["new"])  # Muse cannot take a caller's new id
            now = time.time()
            logged = ("logged", "from-opencode")
            seats = {"logged": "acme-one", "no-folder": "acme-one", "empty-folder": "acme-one",
                     "from-opencode": "acme-two"}
            for name, model in seats.items():
                cwd = home.path / "code" / name
                record = {"back_to": "beta-one", "auto_moved_at": now - 3660,
                          "continue_with": {"orchestrator": [model]},
                          "left": [{"harness": "muse", "conversation": f"muse-{name}",
                                    "cwd": str(cwd), "account": "second"}]}
                if models[model] == "opencode":
                    # Older OpenCode launches kept the source when they claimed their session.
                    record.update(conversation="ses_acme", id_source="muse-hook")
                seat = Seat(home, name, model=model, cwd=cwd, record=record,
                            screen=f"{models[model]}-prompt-pane.txt")
                muse.answer("interactive", seat.pane_command("muse-prompt-pane.txt"),
                            given=[f"muse-{name}"])
                tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
                os.utime(tty, (now - 600,) * 2)

            store = home.path / ".local/share/muse/sessions/2026/12/08"
            for name in logged:
                home.write(store / f"muse-{name}/session.jsonl", "")
            (store / "muse-empty-folder").mkdir()
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {p: {"provider": p, "resets": 0, **reading(now, 20)}
                              for p in map(akconfig.PROVIDER.get, models.values())}})

            tick = home.tick()
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            for name in seats:
                with self.subTest(name=name):
                    record = json.loads((home.path / f".agentkit/state/session-{name}.json").read_text())
                    self.assertEqual(record["orchestrator"], "beta-one")
                    launches = [call["argv"][2:] for call in muse.calls("interactive")
                                if call["env"].get("AGENTKIT_SESSION") == name
                                and call["argv"][-1] != "new"]
                    self.assertEqual(launches, [[f"muse-{name}"]] if name in logged else [[]])

            # Before any Muse hook runs, the next launch must find the session in the receipt.
            for name in logged:
                closed = home.tmux("kill-session", "-t", f"={name}")
                self.assertEqual(closed.code, 0, closed.err)
                before = len(muse.calls("interactive"))
                resumed = home.ak("orch", name, "--dry-run")
                self.assertEqual(resumed.code, 0, resumed.err)
                self.assertEqual([call["argv"][2:] for call in muse.calls("interactive")[before:]],
                                 [[f"muse-{name}"]])


if __name__ == "__main__":
    unittest.main()
