"""A model's own page on `config · your runs` says under its pairs where the points its model
took in its role over them all went: a line for its tasks that went live and one for those that
did not, each its share of the points of both as a bar and a whole percent, the two of one
whole, then what it took in money, left out of both where a plan it drew on has no price, the
lines folding below 60 cells as a pair's row does.  A page of fewer than 20 tasks has no such
part.

Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_a_models_page.py's
histories, with a dead proxy, what the tasks took recorded and priced as
tests/test_key_models_own_tables.py's `used_home` records and prices it; fails against
/bin/false."""

from contextlib import closing
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN
from test_key_your_runs_a_models_page import BACK, MODELS, home_of, settled
from test_key_your_runs_highlight import COLOURED, read, rested
from test_key_your_runs_screen import body_lines

PAIR = "orchestrated by Acme Max high, reviewed by Crux 2 medium"


def spent_home(tasks, currency):
    """A home of `tasks` tasks by the team now, all but the last five live, its plans priced in
    `currency`: Bolt 3 building took 12 points of ChatGPT's Pro ($200, no euro price) on its
    first task and 6 of its $500 plan on its last."""
    home = home_of([("now", tasks, tasks - 5, {})])
    akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"],
                   settings={"money": {"currency": currency}},
                   providers={"openai": {"mode": "subscription",
                                         "accounts": ["default", "second"]}})
    week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
    home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {"openai": {
        "accounts": {account: {"meters": [week]} for account in ("default", "second")}}}})
    rows = {"meter_readings": [
        ("openai", account, "weekly", used, THEN + DAY, 7 * DAY, THEN - ago * HOUR, "probe",
         plan, None)
        for account, plan, rose in (("default", "pro", 12), ("second", "promax", 6))
        for ago, used in ((50, 0), (40, rose))], "turn_usage": []}
    for account, task in (("default", 0), ("second", tasks - 1)):
        turn = home.path / f".agentkit/runs/fix-now-{task}/round-1/executor-{task}"
        turn.mkdir(parents=True)
        (turn / "harness").write_text("codex")
        rows["turn_usage"].append((f"fix-now-{task}", "executor", str(turn), account, "bolt-3",
                                   THEN - 45 * HOUR, 100_000, 0, 0, 0))
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        for table, items in rows.items():
            db.execute(f"CREATE TABLE {table} ({TABLES[table]})")
            db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(items[0]))})", items)
    return home


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsWhereUsageWent(unittest.TestCase):
    def bolt_page(self, home, page, size=(120, 30)):
        """Bolt 3's page as builder on `size`, once its body is `page`."""
        self.addCleanup(home.close)
        term = Terminal(home, size=size, env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        term.wait(lambda screen: "REVIEWER" in screen and "p models" in screen)
        body = body_lines(read(term.screen(colours=True))[0])
        heads = [at for at, line in enumerate(body) if line.startswith(("BUILDER", "REVIEWER"))]
        rested(term, body[heads[0] + 1:heads[1] - 1], body, "Down")
        settled(term, [], page, BACK, "Enter")

    def test_its_tasks_live_and_not_take_shares_of_one_whole_and_their_money(self):
        # 12 of 18 points live, 66.7% of them; $200 * 12 and $500 * 6 / 100 * 12 / 52
        self.bolt_page(spent_home(20, "USD"), [
            "WHO IT WORKED WITH", PAIR,
            "  tasks 20  went live 75%  passed 1st review 55%  reviews 1.7  time 3.7 h"
            "  usage $0.83 · 1.2%",
            "",
            "WHERE ITS USAGE WENT",
            "tasks that went live  ━━━━━━━━━━━━━╸──────  67%  $5.54",
            "tasks that did not    ━━━━━━╸─────────────  33%  $6.92"])

    def test_a_plan_with_no_price_leaves_out_both_amounts_and_on_55_cells_it_folds(self):
        self.bolt_page(spent_home(20, "EUR"), [
            "WHO IT WORKED WITH",
            "orchestrated by Acme Max high, reviewed by Crux 2",
            "  medium",
            "  tasks 20  went live 75%  passed 1st review 55%",
            "  reviews 1.7  time 3.7 h  usage 1.2%",
            "",
            "WHERE ITS USAGE WENT",
            "tasks that went live",
            "  ━━━━━━━━━━━━━╸──────  67%",
            "tasks that did not",
            "  ━━━━━━╸─────────────  33%"], size=(55, 40))

    def test_a_page_of_fewer_than_20_tasks_has_no_such_part(self):
        self.bolt_page(spent_home(19, "USD"), [
            f"WHO IT WORKED WITH{' ' * 40}tasks  went live  passed 1st review  reviews  time  usage",
            f"{PAIR}     19"])


if __name__ == "__main__":
    unittest.main()
