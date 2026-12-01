"""An Antigravity refusal on the login a seat was just moved to is settled while the move's mark stands.

Antigravity's plugin keeps no error record (`keeps_errors` is false) and its manifest marks no
`failed` hook event, so its conversation database's last `USER` step (14) and refusal step (17,
status 3) ending it prove a fresh refusal after the move (`refused_at`, `failed_since`): one seat
pass parks the second login and moves the seat to the third, while the first login's refusal still
ending the database, an answered model step last, or a `USER` step dated before the mark with a
refusal step after it parks nothing more.  Black-box: the program `AK_BIN` names runs from outside
through tests/fixtures/akbin.py, on an Antigravity seat on a meterless provider with three logins.
"""

import contextlib, json, shlex, socket, sqlite3, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat
from test_key_a_limit_menu_is_dismissed import FINE, PROXIES
from test_key_a_running_antigravity_turn_unparks_its_login import MODEL, STEPS, USER, step

ERROR, FAILED = 17, 3


def row(kind, at, *, status=FAILED):
    step_type, metadata, payload = step(kind, at)
    return step_type, status, metadata, payload


def append_steps(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        if fresh:
            db.execute(STEPS)
        top = db.execute("SELECT MAX(idx) FROM steps").fetchone()[0]
        start = 0 if top is None else top + 1
        db.executemany(
            "INSERT INTO steps (idx, step_type, status, metadata, step_payload)"
            " VALUES (?, ?, ?, ?, ?)",
            [(start + idx, *item) for idx, item in enumerate(rows)])


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class AnAntigravityRefusalOnTheLoginMovedToIsSettled(unittest.TestCase):
    def state(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        accounts = json.loads(done.out)["providers"]["google"]["accounts"]
        parked = {login: bool(item.get("exhausted")) for login, item in accounts.items()}
        account = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text()).get("account")
        return parked, account

    def tick(self):
        done = self.home.ak("watch", boxed=True, env={"AK_HOST_READINGS": json.dumps(FINE)})
        self.assertEqual(done.code, 0, done.out + done.err)

    def moved(self):
        """Antigravity seat acme on `default`, three meterless `google` logins; one pass settles
        `default`'s refusal (parking `default`, moving the seat to `second` with its `midturn`
        `account` mark standing)."""
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:     # a port nobody listens on: the tick reaches no board
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["gemini"], providers={
            "google": {"mode": "subscription", "accounts": ["default", "second", "third"]}})
        self.fake = fakeadapter.install(home, antigravity="pass")["antigravity"]
        seat = Seat(home, "acme", model="gemini", screen="antigravity-stall-pane.txt", composer=">",
                    record={"account": "default"})
        now = time.time()
        db = home.path / ".gemini/antigravity-cli/conversations" / f"{seat.record['conversation']}.db"
        append_steps(db, row(USER, now - 20), row(ERROR, now - 10))
        reading = {"provider": "google", "meters": [], "none": True,
                   "none_reason": "no meter", "resets": 0}
        readings = {login: reading for login in ("default", "second", "third")}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
                   "providers": {"google": {**reading, "accounts": readings}}})
        home.write(".agentkit/state/gc.json", {"started_at": now})
        self.fake.answer("usage", json.dumps(reading))
        self.fake.answer("interactive", shlex.join([
            sys.executable, str(PANE), str(FIXTURES / "antigravity-stall-pane.txt"),
            f"{seat.typed_file}.reopened", ">"]))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))
        live = json.loads((home.path / ".agentkit/state/seat-acme.json").read_text())
        midturn = live.get("midturn") or {}
        self.assertTrue(midturn.get("account"), live)
        deadline = time.monotonic() + 30
        while "Error ID:" not in seat.capture():
            self.assertLess(time.monotonic(), deadline, "reopened seat never drew its refusal")
            time.sleep(0.05)
        return db, midturn["at"]

    def test_a_refusal_on_the_moved_login_parks_it_and_moves_to_the_third(self):
        db, mark = self.moved()
        append_steps(db, row(USER, mark + 1), row(ERROR, mark + 2))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": True, "third": False}, "third"))

    def test_the_first_logins_refusal_still_ending_the_store_parks_nothing_more(self):
        self.moved()
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))

    def test_an_answered_model_step_last_parks_nothing_more(self):
        db, mark = self.moved()
        append_steps(db, row(USER, mark + 1), row(MODEL, mark + 2))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))

    def test_a_user_step_before_the_mark_with_a_refusal_after_it_parks_nothing_more(self):
        db, mark = self.moved()
        append_steps(db, row(USER, mark - 1), row(ERROR, mark + 2))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))


if __name__ == "__main__":
    unittest.main()
