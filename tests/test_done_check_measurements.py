"""Each completed `ak orch check` records its checker, elapsed seconds and input digest."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import io
import sqlite3
import unittest
from unittest.mock import patch

import test_owner_words as fixture
from agentkit import config, done_check, hand_in, history, plan, week_meters, worker

ASK = "Email a receipt."
STEP = "- [x] Send receipts"


class DoneCheckMeasurements(unittest.TestCase):
    record = fixture.OwnerWords.record
    append = fixture.OwnerWords.append

    def setUp(self):
        fixture.OwnerWords.setUp(self)
        self.db = sqlite3.connect(history.path())
        self.addCleanup(self.db.close)
        self.setting = config.HOME / config.CONFIG_NAME
        self.stack.enter_context(patch.object(done_check.staffing, "collect_usage", return_value={}))
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))

    def check(self, *, gap=False, meanwhile=None):
        """Return the models that took a turn, advancing only the check's monotonic clock."""
        models = []

        def turn(_cfg, model, _ask, _workspace, out, **_kw):
            models.append(model)
            clock.monotonic.return_value += 2.75
            if meanwhile:
                meanwhile()
            rows = [{"kind": "turn", "role": "reviewer-scratch"}]
            if gap:
                rows.append({"kind": "finding", "path": "owner/1.md", "line": 1,
                             "what": "No receipts", "why": "Asked for", "evidence": {"quote": ASK}})
            out.mkdir()
            hand_in.write(out / hand_in.FILE, [*rows, {"kind": "done"}])

        with patch.object(done_check, "time") as clock, patch.object(worker, "turn", turn), \
                patch.object(done_check.asks, "listed", return_value=[]), \
                patch.object(done_check.asks, "again", return_value=(None, [], [])), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            clock.time.return_value = 100
            clock.monotonic.return_value = 40
            self.assertEqual(done_check.check(*config.followed_session("lagoon"))[0], int(gap))
        return models

    def test_existing_history_keeps_each_result_with_what_that_check_read(self):
        with self.db as db:
            db.execute("CREATE TABLE done_checks (session TEXT, model TEXT, effort TEXT, at REAL, gaps INTEGER)")
            db.execute("INSERT INTO done_checks VALUES ('acme', 'lead', 'low', 1, 3)")

        self.append(fixture.prompt(20, ASK))
        planned = plan.path("lagoon")
        planned.write_text(STEP)
        checked = config.seat_file("checked", "lagoon")
        first = done_check.fingerprint([(20.0, ASK, ASK)], [STEP])
        self.assertEqual(self.check(), ["astra"])
        self.assertEqual(checked.read_text().strip(), first)

        def change():
            config.update_session("lagoon", reviewers=["opus"])
            planned.write_text(STEP + " by email")

        self.assertEqual(self.check(gap=True, meanwhile=change), ["astra"] * 2)     # its gap weighed
        self.assertFalse(checked.exists())
        self.assertEqual(self.check(), ["opus"])
        second = checked.read_text().strip()
        self.assertEqual(second, done_check.fingerprint([(20.0, ASK, ASK)], [STEP + " by email"]))
        self.append(fixture.prompt(30, "Include the order number."))
        self.assertEqual(self.check(), ["opus"])
        third = checked.read_text().strip()
        self.assertEqual(len({first, second, third}), 3)

        rows = self.db.execute("SELECT session, model, effort, at, gaps, checker, checker_harness, "
                               "checker_model, seconds, fingerprint FROM done_checks ORDER BY rowid").fetchall()
        seat = ("lagoon", "opus", self.cfg["models"]["opus"]["effort"], 100)
        astra = ("astra", "codex", self.cfg["models"]["astra"]["model"])
        opus = ("opus", "claude", self.cfg["models"]["opus"]["model"])
        self.assertEqual(rows, [
            ("acme", "lead", "low", 1, 3, None, None, None, None, None),
            (*seat, 0, *astra, 2.75, first),
            (*seat, 1, *astra, 5.5, first),
            (*seat, 0, *opus, 2.75, second),
            (*seat, 0, *opus, 2.75, third)])
        saved = "\n".join(self.db.iterdump())
        self.assertNotIn(ASK, saved)
        self.assertNotIn(STEP, saved)

    def test_a_job_several_models_checked_first_counts_since_they_count_an_ask_once(self):
        one, two = ("opus, fast", "claude"), ("opus, astra", "claude, codex")    # a name's comma
        once = week_meters.ASKS_ONCE
        with self.db as db:
            db.execute("CREATE TABLE done_checks "
                       "(session, model, effort, at, gaps, checker, checker_harness)")
            # left out, a job takes its next checks with it up to the clean one
            db.executemany("INSERT INTO done_checks VALUES (?, 'opus', 'high', ?, ?, ?, ?)", [
                ("fix-api", once - 9, 3, *one), ("fix-web", once - 8, 40, *two),
                ("fix-web", once - 7, 5, *one), ("fix-web", once - 6, 0, *one),
                ("fix-web", once - 5, 7, *one), ("fix-app", once, 20, *two),
                ("fix-app", once + 1, 0, *two), ("fix-app", once + 2, 9, *two)])
        *_, checks = week_meters.seat_usage(self.cfg, 0, once + 2, {}, meters={})
        self.assertEqual(sorted(gaps for *_, gaps in checks), [3, 7, 9])

    def test_only_the_orchestrators_entry_at_the_end_of_the_check_counts(self):
        self.append(fixture.prompt(20, ASK))

        def change():
            # A launch receipt turns a TOML date into text. The other name fails validation.
            self.cfg["models"]["opus"]["model"] = date(2026, 12, 10)
            self.cfg["models"]["retry-widget"] = {}
            self.setting.write_text(config.dump(self.cfg))

        self.check(meanwhile=change)
        row, = self.db.execute("SELECT orchestrator_harness, orchestrator_model FROM done_checks")
        self.assertEqual(row, ("claude", "2026-12-10"))

    def test_a_missing_plan_has_no_fingerprint_but_an_empty_one_does(self):
        self.append(fixture.prompt(20, ASK))
        planned = plan.path("lagoon")
        self.check()
        self.check(gap=True, meanwhile=planned.touch)
        self.check()
        self.check(gap=True, meanwhile=planned.unlink)
        empty = done_check.fingerprint([(20.0, ASK, ASK)], [])
        rows = self.db.execute("SELECT checker, gaps, fingerprint FROM done_checks ORDER BY rowid").fetchall()
        self.assertEqual(rows, [("astra", 0, None), ("astra", 1, None),
                                ("astra", 0, empty), ("astra", 1, empty)])

    def test_no_owner_words_means_no_checker_or_fingerprint(self):
        self.assertEqual(self.check(), [])
        rows = self.db.execute("SELECT gaps, checker, checker_harness, checker_model, seconds, "
                               "fingerprint FROM done_checks").fetchall()
        self.assertEqual(rows, [(0, None, None, None, 0, None)])

    def test_payg_overflow_and_default_model_positions_hold_across_both_labs(self):
        self.cfg["providers"]["muse"] = {"mode": "payg"}
        self.cfg["models"]["spark"] = {"harness": "muse", "provider": "muse",
                                       "model": "spark-1", "effort": "high"}
        config.update_session("lagoon", reviewers=["opus", "astra", "spark"])
        self.assertEqual(done_check.checkers(self.cfg, "lagoon"),
                         [["astra", "spark"], ["opus", "spark"]])

        # a default model and a sibling of the orchestrator's lab: no second look, but a stand-in
        for name, model in ("mist", config.DEFAULT_MODEL), ("nova", "claude-nova-2"):
            self.cfg["models"][name] = {"harness": "claude", "provider": "muse", "model": model, "effort": "high"}
        config.update_session("lagoon", reviewers=["mist", "nova"])
        self.assertEqual(done_check.checkers(self.cfg, "lagoon"), [["mist", "nova"]])
        # marked before models of two labs that its harness runs, it leaves both their look
        self.cfg["models"]["rune"] = {**self.cfg["models"]["nova"], "model": "gpt-5"}
        config.update_session("lagoon", reviewers=["mist", "rune", "nova"])
        self.assertEqual(done_check.checkers(self.cfg, "lagoon"), [["rune", "mist"], ["nova", "mist"]])

        self.append(fixture.prompt(20, ASK))
        for first, second in ((config.DEFAULT_MODEL, "acme-5-5"), ("acme-5-5", config.DEFAULT_MODEL),
                              (config.DEFAULT_MODEL,) * 2):
            self.cfg["providers"].update(alpha={"mode": "subscription"}, beta={"mode": "subscription"})
            self.cfg["models"]["alpha"] = {"harness": "claude", "provider": "alpha",
                                           "model": first, "effort": "high"}
            self.cfg["models"]["beta"] = {"harness": "claude", "provider": "beta",
                                          "model": second, "effort": "high"}
            self.setting.write_text(config.dump(self.cfg))
            config.update_session("lagoon", reviewers=["alpha", "beta"])
            self.check()
        rows = self.db.execute(
            "SELECT checker, checker_harness, checker_model FROM done_checks ORDER BY rowid"
        ).fetchall()
        self.assertEqual(rows, [
            ("alpha, beta", "claude, claude", "default, acme-5-5"),
            ("alpha, beta", "claude, claude", "acme-5-5, default"),
            ("alpha, beta", "claude, claude", "default, default")])


if __name__ == "__main__":
    unittest.main()
