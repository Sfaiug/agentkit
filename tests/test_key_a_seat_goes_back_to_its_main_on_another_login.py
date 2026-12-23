"""A seat on a continue-with model goes back to its main on another login with room for it.
The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
automatically back from the fallback model."  Idle returns on `second`; spent or busy stays.
"""
import json, os, sys, time, unittest, uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatGoesBackToItsMainOnAnotherLogin(unittest.TestCase):
    def test_restarts_idle_seat_on_login_with_room_and_leaves_spent_or_busy(self):
        home = Home(); self.addCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "acme-two": "claude"}, workers=["acme-one"],
                       providers={"anthropic": {"accounts": ["default", "second"]}})
        claude = fakeadapter.install(home, claude="pass")["claude"]
        (home.path / ".claude/projects").mkdir(parents=True); (home.path / ".claude-second").mkdir()
        (home.path / ".claude-second/projects").symlink_to(home.path / ".claude/projects")
        now, cids = time.time(), {}
        for name, screen in (("idle", "claude-prompt-pane.txt"), ("busy", "claude-working-pane.txt")):
            cids[name] = cid = str(uuid.uuid4())
            seat = Seat(home, name, model="acme-two", screen=screen, record={
                "conversation": cid, "account": "default", "home_account": "default",
                "back_to": "acme-one", "auto_moved_at": now - 3660, "continue_with": {"orchestrator": ["acme-two"]}})
            path = conversation(home, seat); path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"type":"user","message":{"role":"user","content":"go"}}\n')
            os.utime(home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip(), (now - 600,) * 2)
        def tick(second_one):
            m = {"window_secs": 604800, "resets_at": now + 3 * 86400}
            acct = lambda one: {"provider": "anthropic", "resets": 0, "meters": [
                {**m, "name": "weekly_all", "used": 50},
                *({**m, "name": "weekly_scoped", "scope": s, "used": u} for s, u in (("One", one), ("Two", 20)))]}
            accts = {"default": acct(100), "second": acct(second_one)}
            home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
                       "providers": {"anthropic": {**accts["default"], "accounts": accts}}})
            assert (done := home.tick()).code == 0, done.out + done.err
        def check(name):
            r = json.loads((home.path / f".agentkit/state/session-{name}.json").read_text())
            return (r["orchestrator"], r.get("account"), r.get("home_account"), r.get("back_to"), r["conversation"]), [
                (c["argv"], c["env"].get("AGENTKIT_ACCOUNT") or "default", c["env"].get("AGENTKIT_FIRST_PROMPT"))
                for c in claude.calls("interactive") if c["env"].get("AGENTKIT_SESSION") == name]
        tick(100)
        for name, cid in cids.items():
            self.assertEqual(check(name), (("acme-two", "default", "default", "acme-one", cid), []))
        tick(20)
        self.assertEqual(check("idle"), (("acme-one", "second", "second", None, cids["idle"]), [(["acme-one", "high", cids["idle"]], "second", "")]))
        self.assertEqual(check("busy"), (("acme-two", "default", "default", "acme-one", cids["busy"]), []))

    def test_a_seat_goes_back_only_to_a_login_read_since_it_moved_on_its_provider_or_another(self):
        home = Home(); self.addCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "acme-two": "claude", "beta-one": "grokbuild"},
                       workers=["acme-one"], providers={"anthropic": {"accounts": ["default", "second"]}})
        fakeadapter.install(home, claude="pass", grokbuild="pass")
        now, seats = time.time(), {"acme-two": {}, "beta-one": {"screen": "grok-prompt-pane.txt", "composer": "│ ❯"}}
        for name, screen in seats.items():
            seat = Seat(home, name, model=name, **screen, record={
                "conversation": str(uuid.uuid4()), "back_to": "acme-one", "auto_moved_at": now - 3660,
                "continue_with": {"orchestrator": [name]}})
            os.utime(home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip(), (now - 600,) * 2)
        def run(**failed):
            week = {"resets": 0, "meters": [{"name": "weekly_all", "window_secs": 604800, "used": 20, "resets_at": now + 86400}]}
            home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now, "providers": {
                "xai": week, "anthropic": {"accounts": {
                    login: {**week, **failed.get(login, {})} for login in ("default", "second")}}}})
            assert (done := home.tick()).code == 0, done.out + done.err
            records = [json.loads((home.path / f".agentkit/state/session-{name}.json").read_text()) for name in seats]
            return [(r["orchestrator"], r.get("account")) for r in records]
        # a cancelled login keeps its last week beside the failure
        cancelled = {"probe_error": "unknown: HTTP 429", "fetched_at": now - 3700, "stale_since": now - 3600}
        self.assertEqual(run(default=cancelled, second=cancelled), [(name, None) for name in seats])
        self.assertEqual(run(default=cancelled), [("acme-one", "second")] * 2)

if __name__ == "__main__":
    unittest.main()
