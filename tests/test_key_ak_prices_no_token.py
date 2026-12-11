"""ak prices no token at listed prices (the owner, 24 Nov 2026: "No I dont want that we get the
token price, token prices and usage of a meter are completely different").

In a temporary home where a worker turn and a seat turn kept tokens of a model priced on a stored
board (`state/boards.json`) as an earlier build kept it:
- `bin/ak usage --json` and `bin/ak models --json` exit 0;
- neither prints any of `listed_usd`, `week_listed_usd`, `plan_points`, `plan_listed_usd`,
  `plan_checks` or `task_usage`;
- each login in `ak usage --json` still has its `plan`;
- a history database an earlier build wrote, with `listed_usd` columns and values in `turn_usage`
  and `seat_usage`, still opens, every reader works on it, and new turns write no `listed_usd`.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
Fails against /bin/false and on main before token pricing was removed.
"""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from fixtures.gitrig import Rig

NOW = time.time()
HOUR, DAY = 3600, 86400
OWNERS = {"AK_NOTIFY_SINK": None}
GONE = {"listed_usd", "week_listed_usd", "plan_points", "plan_listed_usd",
        "plan_checks", "task_usage"}
CONVERSATION = "00000000-0000-4000-8000-000000000001"
BOARD = {"artificialanalysis.ai": {"asked_at": NOW, "fetched_at": NOW, "error": None, "build": "",
                                   "rows": [{
    "model": "Anvil 1", "effort": "high", "maker": "Acme", "deprecated": False,
    "slug": "anvil-1",
    "values": {"aa.price1mInputTokens": 2, "aa.cacheWritePrice": 2.5, "aa.cacheHitPrice": 0.2,
               "aa.price1mOutputTokens": 10},
    "release": {"slug": "anvil-1", "name": "Anvil 1", "deprecatedTo": None}}]}}
CLAUDE_RESULT = json.dumps({
    "type": "result", "subtype": "success", "is_error": False,
    "session_id": "ses-acme-worker", "result": "Done.",
    "modelUsage": {"anvil-1": {"inputTokens": 500_000, "cacheCreationInputTokens": 100_000,
                               "cacheReadInputTokens": 200_000, "outputTokens": 50_000}},
}) + "\n"


def all_keys(value):
    """Every dict key anywhere in `value`."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(key)
            found |= all_keys(item)
    elif isinstance(value, list):
        for item in value:
            found |= all_keys(item)
    return found


def seat_line(message_id, at, model="anvil-1"):
    """One assistant message line in Claude Code's conversation JSONL shape."""
    stamp = datetime.fromtimestamp(at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({
        "type": "assistant", "timestamp": stamp,
        "message": {"id": message_id, "model": model, "usage": {
            "input_tokens": 400_000, "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 100_000, "output_tokens": 25_000}}}) + "\n"


def write_seat(home, message_id, at):
    """Write a Claude seat record and its conversation transcript without starting tmux."""
    cwd = home.path / "code" / "widgets"
    cwd.mkdir(parents=True, exist_ok=True)
    home.write(".agentkit/state/session-acme-seat.json", {
        "name": "acme-seat", "orchestrator": "anvil", "harness": "claude",
        "model": "anvil-1", "effort": "high", "account": "default",
        "cwd": str(cwd), "repo": str(cwd), "conversation": CONVERSATION})
    folder = home.path / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{CONVERSATION}.jsonl").open("a") as fh:
        fh.write(seat_line(message_id, at))


def setup_home(home):
    """Configure two logins on `acme`, fake adapters with weekly meters, and a stored board."""
    akconfig.write(
        home,
        {"anvil": {"harness": "claude", "model": "anvil-1", "effort": "high", "provider": "acme"},
         "bolt": {"harness": "codex", "model": "bolt-1", "effort": "high", "provider": "brine"}},
        orchestrator="anvil", workers=["anvil"], reviewers=["bolt"],
        providers={"acme": {"mode": "subscription", "accounts": ["default", "second"]},
                   "brine": {"mode": "subscription"}})
    fakes = fakeadapter.install(home, claude={**fakeadapter.WORK, "events": CLAUDE_RESULT},
                                codex="pass")
    week = {"name": "weekly", "used": 50, "resets_at": int(NOW + 3 * DAY), "window_secs": 7 * DAY}
    for fake in fakes.values():
        fake.answer("usage", json.dumps({"meters": [week], "error": None}))
    home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
        "acme": {"accounts": {account: {"meters": [week]} for account in ("default", "second")}},
        "brine": {"meters": [week]}}})
    home.write(".agentkit/state/logins.json", {
        "acme": {
            "default": {"email": "a@acme.test", "ends": None, "plan": "Max", "checked_at": NOW},
            "second": {"email": "b@acme.test", "ends": None, "plan": "Pro", "checked_at": NOW}},
        "brine": {
            "default": {"email": "c@brine.test", "ends": None, "plan": "Plus", "checked_at": NOW}}})
    home.write(".agentkit/state/boards.json", BOARD)


class AkPricesNoToken(unittest.TestCase):
    def check_outputs(self, home):
        """Both JSON commands exit 0, print no removed key, and keep every login's `plan`."""
        usage_done = home.ak("usage", "--json", env=ENV)
        self.assertEqual(usage_done.code, 0, usage_done.out + usage_done.err)
        models_done = home.ak("models", "--json", env=ENV)
        self.assertEqual(models_done.code, 0, models_done.out + models_done.err)
        usage_data = json.loads(usage_done.out)
        models_data = json.loads(models_done.out)
        self.assertEqual(all_keys(usage_data) & GONE, set(), usage_done.out)
        self.assertEqual(all_keys(models_data) & GONE, set(), models_done.out)
        accounts = usage_data["providers"]["acme"]["accounts"]
        self.assertEqual(accounts["default"]["plan"], "Max")
        self.assertEqual(accounts["second"]["plan"], "Pro")
        self.assertEqual(usage_data["providers"]["brine"]["plan"], "Plus")
        return usage_data, models_data

    def test_worker_and_seat_turns_price_no_token_and_keep_plans(self):
        with Home() as home:
            setup_home(home)
            task = taskfile.write(home, Rig(home, "widgets").path)
            ran = home.ak("run", str(task), "--no-merge", env=OWNERS, timeout=300)
            self.assertEqual(ran.code, 0, ran.out + ran.err)
            write_seat(home, "msg_01fresh", NOW - HOUR)
            # `ak run status --history` reads seat conversations into history.db
            shown = home.ak("run", "status", "--history", env=ENV)
            self.assertEqual(shown.code, 0, shown.out + shown.err)
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db:
                turn_cols = {row[1] for row in db.execute("PRAGMA table_info(turn_usage)")}
                seat_cols = {row[1] for row in db.execute("PRAGMA table_info(seat_usage)")}
                self.assertNotIn("listed_usd", turn_cols)
                self.assertNotIn("listed_usd", seat_cols)
                self.assertEqual(db.execute(
                    "SELECT COUNT(*) FROM turn_usage WHERE model = 'anvil-1'").fetchone(), (1,))
                self.assertEqual(db.execute(
                    "SELECT COUNT(*) FROM seat_usage WHERE model = 'anvil-1'").fetchone(), (1,))
            self.check_outputs(home)

    def test_earlier_history_db_with_listed_usd_still_opens_reads_and_writes_no_listed_usd(self):
        with Home() as home:
            setup_home(home)
            rig = Rig(home, "widgets")
            # Seed a real history.db, then add the `listed_usd` columns and values an earlier
            # build wrote, plus weekly meter readings rising across the prior turns.
            first = taskfile.write(home, rig.path)
            ran = home.ak("run", str(first), "--no-merge", env=OWNERS, timeout=300)
            self.assertEqual(ran.code, 0, ran.out + ran.err)
            prior_run = taskfile.only_run(home).name
            then = NOW - 2 * DAY
            write_seat(home, "msg_01prior", then - 30)
            shown = home.ak("run", "status", "--history", env=ENV)
            self.assertEqual(shown.code, 0, shown.out + shown.err)
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute("ALTER TABLE turn_usage ADD COLUMN listed_usd REAL")
                db.execute("ALTER TABLE seat_usage ADD COLUMN listed_usd REAL")
                db.execute("UPDATE turn_usage SET began = ?, at = ?, listed_usd = 1.5",
                           (then - 60, then))
                db.execute("UPDATE seat_usage SET listed_usd = 1.07")
                db.executemany(
                    "INSERT INTO meter_readings (provider, account, meter, used, resets_at, "
                    "window_secs, at, source, plan, scope) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [("acme", "default", "weekly", 10.0, NOW + 3 * DAY, 7 * DAY,
                      then - 120, "probe", "Max", None),
                     ("acme", "default", "weekly", 30.0, NOW + 3 * DAY, 7 * DAY,
                      then + 60, "probe", "Max", None),
                     ("acme", "second", "weekly", 5.0, NOW + 3 * DAY, 7 * DAY,
                      then - 120, "probe", "Pro", None),
                     ("acme", "second", "weekly", 20.0, NOW + 3 * DAY, 7 * DAY,
                      then + 60, "probe", "Pro", None)])
            _, models_data = self.check_outputs(home)
            # Week meters still read the earlier-build DB's readings and token rows
            self.assertEqual(models_data["week_meters"]["acme"]["Max"]["points"], 20.0)
            self.assertEqual(models_data["week_meters"]["acme"]["Max"]["tokens"],
                             {"anvil-1": 525_000})
            self.assertEqual(models_data["week_meters"]["acme"]["Pro"]["points"], 15.0)
            self.assertEqual(models_data["week_meters"]["acme"]["Pro"]["tokens"],
                             {"anvil-1": 850_000})
            # New worker and seat writes succeed on the earlier-build schema and write no listed_usd
            second = taskfile.write(home, rig.path, title="Second fix")
            ran = home.ak("run", str(second), "--no-merge", env=OWNERS, timeout=300)
            self.assertEqual(ran.code, 0, ran.out + ran.err)
            write_seat(home, "msg_02later", NOW - HOUR)
            shown = home.ak("run", "status", "--history", env=ENV)
            self.assertEqual(shown.code, 0, shown.out + shown.err)
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db:
                new_turn = db.execute(
                    "SELECT listed_usd FROM turn_usage WHERE run_id != ?",
                    (prior_run,)).fetchall()
                old_turn = db.execute(
                    "SELECT listed_usd FROM turn_usage WHERE run_id = ?",
                    (prior_run,)).fetchall()
                new_seat = db.execute(
                    "SELECT listed_usd FROM seat_usage WHERE event != 'claude:msg_01prior'"
                ).fetchall()
                old_seat = db.execute(
                    "SELECT listed_usd FROM seat_usage WHERE event = 'claude:msg_01prior'"
                ).fetchall()
            self.assertEqual(new_turn, [(None,)])
            self.assertEqual(old_turn, [(1.5,)])
            self.assertEqual(new_seat, [(None,)])
            self.assertEqual(old_seat, [(1.07,)])


if __name__ == "__main__":
    unittest.main()
