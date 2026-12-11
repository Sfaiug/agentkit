"""`ak models --json` reports a model's role at an effort (`task_usage`) as the mean over the task
runs that ended where it did it of the points of a week its `turn_usage` rows took: at listed
prices, times 100 over each row's login's `week_listed_usd` (`ak usage --json`).  A counted turn
with no row, or rows counting a token none of which names the model its entry runs, or a row with
no listed price, leaves its run out of the role, reviews naming two efforts out of the reviewer's,
as does a run running again (resumed).

Black-box through tests/fixtures/akbin.py on tests/fixtures/meters.py's harness, with invented
boards, plans, readings, seat spend and finished runs in its Home.  Fails against /bin/false.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters
from fixtures.akbin import Home
from fixtures.akboards import ENV, EVALUATIONS, aa, boards
from test_key_config_save_keeps import UNKNOWN

NOW = time.time()
DAY = 86400
# each table's columns this test writes, as history.db names them
TABLES = {"runs": "run_id, executor, executor_effort, reviewer, kind, finished_at, counted_turns",
          "reviews": "run_id, review_id, effort",
          "turn_usage": "turn, run_id, role, account, model, began, at, input, cache_write, "
                        "cache_read, output",
          "seat_usage": "event, at, tokens, account, model, input, cache_write, cache_read, output",
          "meter_readings": "provider, account, meter, used, resets_at, window_secs, at, source, "
                            "plan, PRIMARY KEY (provider, account, meter, at)"}
# each release's listed price a million input, cache write, cache read and output tokens
RELEASES = {"anvil-1": ((1, 1.25, .1, 5), .80, 10), "bloom-1": ((2, 2.5, .2, 10), .89, 38),
            "crown-1": ((4, 5, .4, 20), .90, 40)}
PRICED = ("aa.price1mInputTokens", "aa.cacheWritePrice", "aa.cacheHitPrice",
          "aa.price1mOutputTokens")


def board():
    """The stored boards holding `RELEASES` at effort `high` for token pricing."""
    held = boards()
    for found in held.values():
        found["rows"] = [row for row in found["rows"] if row["model"] == "Old 1"]
    for slug, (prices, share, dollars) in RELEASES.items():
        name = slug.removesuffix("-1").title() + " 1"
        held["artificialanalysis.ai"]["rows"].append(aa(slug, name, "high", {
            "aa.intelligenceIndex": 50, "aa.frontierCode20": share, "aa.terminalBench40": share,
            "aa.omniscience": 100 * share, "aa.automationBenchPartialScore": share,
            **dict(zip(PRICED, prices)),
            **{f"aa.intelligenceIndexEvaluations.{one}.costPerTask": dollars
               for one in EVALUATIONS}}))
        held["arena.ai"]["rows"].append({"model": name, "effort": "high",
                                        "values": {"arena.agent": share}})
    return held


class History:
    """The rows a test writes into its Home's history.db, all of them by each `save`."""

    def __init__(self, home):
        self.home = home
        self.rows = {table: [] for table in TABLES}

    def week(self, provider, account, harness, model, tokens, points, plan=None):
        """Two probe readings of the login's shared week `weekly`, `points` apart, a seat of
        `harness` spending `tokens` input tokens of `model` between them."""
        for used, ago in ((10, 3 * DAY), (10 + points, 2 * DAY)):
            self.rows["meter_readings"].append((provider, account, "weekly", used, NOW + 3 * DAY,
                                                7 * DAY, NOW - ago, "probe", plan))
        self.rows["seat_usage"].append((f"{harness}:seat-{len(self.rows['seat_usage'])}",
                                        NOW - 2.5 * DAY, tokens, account, model, tokens, 0, 0, 0))

    def run(self, executor=None, reviewer=None, efforts=(), *, built=(), reviewed=(), ended=True):
        """A task run that ended, or runs again where not `ended`: `executor` (model, effort)
        built it in a counted turn per list of `built`, `reviewer` reviewed it in one per list of
        `reviewed`, a review per effort of `efforts`.  A list holds its turn's rows, (account,
        model, counts); None, no row."""
        run, turns = f"fix-api-{len(self.rows['runs'])}", []
        for role, kept in (("executor", built), ("reviewer", reviewed)):
            for n, rows in enumerate(kept):
                turns.append(str(self.home.path / f".agentkit/runs/{run}/round-{n + 1}/{role}"))
                self.rows["turn_usage"] += [(turns[-1], run, role, account, model, NOW - DAY,
                                             NOW - DAY, *counts) for account, model, counts
                                            in rows or ()]
        self.rows["runs"].append((run, *(executor or (None, None)), reviewer, "task",
                                  NOW - DAY if ended else None, json.dumps(turns)))
        self.rows["reviews"] += [(run, f"review-{n}", one) for n, one in enumerate(efforts)]

    def save(self):
        path = self.home.path / ".agentkit/history.db"
        for suffix in ("", "-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            for table, columns in TABLES.items():
                db.execute(f"CREATE TABLE {table} ({columns})")
                for row in self.rows[table]:
                    db.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)


class RoleCostFromRuns(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.meter = meter = meters.install(self.home)
        akconfig.write(self.home, {name: {"harness": "echo", "model": f"{name}-1"}
                                   for name in ("anvil", "bloom", "crown")},
                       providers={"acme": {"mode": "subscription",
                                           "accounts": ["default", "second"]}})
        self.home.write(".agentkit/state/boards.json", board())
        self.home.write(".agentkit/state/logins.json", {"acme": {
            account: {"email": f"{account}@acme.test", "ends": None, "plan": plan,
                      "checked_at": NOW} for account, plan in (("default", "Max"),
                                                               ("second", "Pro"))}})
        self.history = History(self.home)
        # Max's week rose 20 points for $4, so it holds $20; Pro's 50 for $5, so $10
        for account, tokens, points, plan in (("default", 4e6, 20, "Max"),
                                              ("second", 5e6, 50, "Pro")):
            meter.week("acme", account, used=50)
            self.history.week("acme", account, "echo", "anvil-1", tokens, points, plan)

    def answer(self):
        """(each login's `week_listed_usd`, `ak models --json`), the history saved first."""
        self.history.save()
        usage = self.home.ak("usage", "--json", env=ENV)
        self.assertEqual(usage.code, 0, usage.out + usage.err)
        done = self.home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.out + done.err)
        return ({account: found["week_listed_usd"] for account, found in
                 json.loads(usage.out)["providers"]["acme"]["accounts"].items()},
                json.loads(done.out))

    def points(self, weeks, *turns):
        """The points of a week the rows of `turns` took, each at listed prices on its login's."""
        return sum(100 * sum(count * price for count, price in zip(counts, RELEASES[model][0]))
                   / 1e6 / weeks[account]
                   for rows in turns for account, model, counts in rows)

    def test_each_role_costs_the_mean_of_its_runs_points(self):
        one = [("default", "anvil-1", (1_000_000, 0, 2_000_000, 100_000))]
        two = [("default", "anvil-1", (500_000, 200_000, 0, 0))]
        three = [("second", "anvil-1", (100_000, 0, 0, 20_000)),
                 ("second", "bloom-1", (100_000, 0, 50_000, 0))]
        review = [("second", "bloom-1", (200_000, 0, 0, 30_000))]
        self.history.run(("anvil", "high"), "bloom", ["high"], built=[one], reviewed=[review])
        self.history.run(("anvil", "high"), built=[two, three])
        weeks, answer = self.answer()
        self.assertEqual(weeks, {"default": 20, "second": 10})
        executor = (self.points(weeks, one) + self.points(weeks, two, three)) / 2
        self.assertAlmostEqual(answer["task_usage"]["anvil"]["high"]["executor"], executor)
        self.assertAlmostEqual(answer["task_usage"]["bloom"]["high"]["reviewer"],
                               self.points(weeks, review))

    def test_a_turn_without_rows_or_a_row_without_a_price_adds_nothing(self):
        kept = [("default", "anvil-1", (2_000_000, 0, 0, 0))]
        review = [("second", "bloom-1", (100_000, 0, 0, 0))]
        self.history.run(("anvil", "high"), "bloom", ["high"], built=[kept], reviewed=[review])
        self.history.run(("anvil", "high"), built=[kept, None])
        self.history.run(("anvil", "high"), built=[kept + [("default", "easel-2", (1, 0, 0, 0))]])
        # its reviews name two efforts: no reviewer's
        self.history.run(None, "bloom", ["high", "low"], reviewed=[review + review])
        self.history.run(("anvil", "high"), built=[kept, kept], ended=False)
        weeks, answer = self.answer()
        found = answer["task_usage"]
        self.assertEqual({model: {effort: list(roles) for effort, roles in efforts.items()}
                          for model, efforts in found.items()},
                         {"anvil": {"high": ["executor"]}, "bloom": {"high": ["reviewer"]}})
        self.assertAlmostEqual(found["anvil"]["high"]["executor"], self.points(weeks, kept))
        self.assertAlmostEqual(found["bloom"]["high"]["reviewer"], self.points(weeks, review))

    def test_a_run_a_turn_of_which_ran_another_model_counts_for_nothing_in_that_role(self):
        # its first turn ran Bloom alone, of Anvil's provider, though the run names Anvil
        bloom = [("default", "bloom-1", (2_000_000, 0, 0, 0))]
        anvil = [("default", "anvil-1", (1_000_000, 0, 0, 0))]
        review = [("second", "bloom-1", (100_000, 0, 0, 0))]
        self.history.run(("anvil", "high"), "bloom", ["high"], built=[bloom, anvil],
                         reviewed=[review])
        # each turn names Anvil beside a subagent's Bloom: counted whole, as its owner left a
        # role then handed on to that subagent's model (spend.roles)
        beside = anvil + [("default", "bloom-1", (300_000, 0, 0, 0))]
        self.history.run(("anvil", "high"), built=[beside, beside])
        weeks, answer = self.answer()
        found = answer["task_usage"]
        self.assertAlmostEqual(found["anvil"]["high"]["executor"],
                               self.points(weeks, beside, beside))
        self.assertAlmostEqual(found["bloom"]["high"]["reviewer"], self.points(weeks, review))

    def test_oversized_prices_never_crash_or_emit_infinity(self):
        def invalid_constant(value):
            raise ValueError(value)

        large_int = "0x1" + "0" * 256
        config_path = self.home.path / ".agentkit/config.toml"
        manifest_path = self.meter.dir / "echo.toml"
        base_config, base_manifest = config_path.read_text(), manifest_path.read_text()
        self.history.run(("anvil", "high"), built=[[("default", "anvil-1", (2_000_000, 0, 0, 0))]])
        self.history.save()
        for source in ("provider", "by_login", "manifest"):
            for amount in (large_int, "1e308"):
                with self.subTest(source=source, amount=amount):
                    if source == "manifest":
                        config_path.write_text(base_config)
                        manifest_path.write_text(base_manifest + f"\n[plans]\nMax = {amount}\n")
                    else:
                        manifest_path.write_text(base_manifest)
                        price = amount if source == "provider" else f"{{ default = {amount} }}"
                        header = '[providers."acme"]'
                        config_path.write_text(base_config.replace(header,
                                                                   f"{header}\nprice = {price}"))
                    usage_done = self.home.ak("usage", "--json", env=ENV)
                    self.assertEqual(usage_done.code, 0, usage_done.out + usage_done.err)
                    json.loads(usage_done.out, parse_constant=invalid_constant)
                    done = self.home.ak("models", "--json", env=ENV)
                    self.assertEqual(done.code, 0, done.out + done.err)
                    json.loads(done.out, parse_constant=invalid_constant)
        # positive and negative out-of-range task shares clamp to +-sys.float_info.max
        config_path.write_text(base_config)
        manifest_path.write_text(base_manifest)
        for crown_price, want in ((4, sys.float_info.max), (-4, -sys.float_info.max)):
            with self.subTest(crown_price=crown_price):
                cached = board()
                for row in cached["artificialanalysis.ai"]["rows"]:
                    if row["model"] == "Anvil 1":
                        row["values"]["aa.price1mInputTokens"] = 1e-308
                    elif row["model"] == "Crown 1":
                        row["values"]["aa.price1mInputTokens"] = crown_price
                self.home.write(".agentkit/state/boards.json", cached)
                self.history.rows["runs"].clear()
                self.history.rows["turn_usage"].clear()
                self.history.run(("crown", "high"),
                                 built=[[("default", "crown-1", (2_000_000, 0, 0, 0))]])
                self.history.save()
                done = self.home.ak("models", "--json", env=ENV)
                self.assertEqual(done.code, 0, done.out + done.err)
                parsed = json.loads(done.out, parse_constant=invalid_constant)
                self.assertEqual(parsed["task_usage"]["crown"]["high"]["executor"], want)

    def test_priced_run_without_benchmark_scores_still_measures_task_usage(self):
        akconfig.write(self.home, {**{name: {"harness": "echo", "model": f"{name}-1"}
                                      for name in ("anvil", "bloom", "crown")},
                                   "dune": {"harness": "echo", "model": "dune-1"}},
                       providers={"acme": {"mode": "subscription",
                                           "accounts": ["default", "second"]}})
        held = board()
        held["artificialanalysis.ai"]["rows"].append(aa("dune-1", "Dune 1", "high", {
            "aa.price1mInputTokens": 1, "aa.price1mOutputTokens": 1}))
        self.home.write(".agentkit/state/boards.json", held)
        # default's week holds $20, so 400k input tokens at $1/M ($0.40) is 2 points of a week
        self.history.run(("dune", "high"), built=[[("default", "dune-1", (400_000, 0, 0, 0))]])
        _, answer = self.answer()
        self.assertAlmostEqual(answer["task_usage"]["dune"]["high"]["executor"], 2)

    def test_pricing_cache_accepts_unrelated_toml_dates_and_times(self):
        text = ("at = 12:34:56\nstamp = 2026-10-01T12:34:56Z\n" + UNKNOWN).replace(
            'harness = "claude"', 'harness = "echo"').replace(
            "custom_flag = true", "custom_when = 2026-10-01").replace(
                "accounts = []", "accounts = []\ncustom_at = 12:34:56")
        self.home.write(".agentkit/config.toml", text)
        self.home.write(".agentkit/state/matrix.json", {"matrix": {"lineup": []}})
        done = self.home.ak("usage", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.out + done.err)
        json.loads(done.out)

    def test_legacy_matrix_cache_supplies_token_prices(self):
        (self.home.path / ".agentkit/state/boards.json").unlink()
        self.home.write(".agentkit/state/matrix.json", {**board(), "matrix": {"rows": []}})
        built = [("default", "anvil-1", (1_000_000, 0, 2_000_000, 100_000))]
        self.history.run(("anvil", "high"), built=[built])
        weeks, answer = self.answer()
        self.assertEqual(weeks, {"default": 20, "second": 10})
        self.assertAlmostEqual(answer["task_usage"]["anvil"]["high"]["executor"],
                               self.points(weeks, built))


if __name__ == "__main__":
    unittest.main()
