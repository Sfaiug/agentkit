"""Offline: Codex's running thread totals buy each token once, including old history."""

from contextlib import closing, contextmanager
import itertools
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, transitions
from agentkit.harness import codex, muse

TOTALS = ((760051, 4370), (1557752, 7161), (2115892, 8723))
CFG = {"models": {"acme": {"harness": "codex", "model": "acme", "effort": "high",
                            "provider": "openai"}}, "providers": {"openai": {}}}


class CodexTokens(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-codex-tokens-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.addCleanup(patch.stopall)
        patch.object(config, "HOME", self.home).start()
        patch.dict(os.environ, {"HOME": str(self.home),
                                "XDG_DATA_HOME": str(self.home / "data")}).start()

    def turn(self, number, counts, *, thread="acme-thread", run="fix-api", role="reviewer",
             stamp=None):
        out = config.RUNS / run / f"round-{number}" / role
        out.mkdir(parents=True)
        events = out / "events.jsonl"
        events.write_text("\n".join(json.dumps(event) for event in (
            {"type": "thread.started", "thread_id": thread},
            {"type": "turn.completed", "usage": {"input_tokens": counts[0],
                "cached_input_tokens": counts[0] // 2, "output_tokens": counts[1]}})) + "\n")
        # Reporting order is injected; tests never depend on how fast the host writes files.
        at = number if stamp is None else stamp
        os.utime(events, ns=(at, at))
        return out

    def record(self, out, role="reviewer", run="fix-api"):
        transitions.history_role_tokens(run, role, out, cfg=CFG, model="acme")

    def test_three_resumed_turns_add_only_their_own_input_and_output(self):
        history.start_run("fix-api")
        previous, outs, spent = (0, 0), [], []
        # Round 10 must follow round 2, regardless of filename sorting or file times.
        for number, counts in zip((1, 2, 10), TOTALS):
            out = self.turn(number, counts, stamp=20 - number)
            delta = tuple(now - before for now, before in zip(counts, previous))
            self.assertEqual(codex.tokens(out), sum(delta))
            self.record(out)
            self.assertEqual(history.get("fix-api")["reviewer_tokens"], sum(counts))
            previous = counts
            outs.append(out)
            spent.append(sum(delta))
        self.assertEqual([codex.tokens(out) for out in outs], spent)
        self.assertEqual(sum(spent), 2115892 + 8723)

    def test_three_fresh_threads_count_in_full_and_other_runs_are_separate(self):
        self.turn(1, (9000000, 9000), thread="acme-thread-1", run="other-run")
        history.start_run("fix-api")
        for number, counts in enumerate(TOTALS, 1):
            out = self.turn(number, counts, thread=f"acme-thread-{number}")
            self.assertEqual(codex.tokens(out), sum(counts))
            self.record(out)
        self.assertEqual(history.get("fix-api")["reviewer_tokens"],
                         sum(sum(counts) for counts in TOTALS))

    def test_same_round_retries_and_fixer_share_the_threads_previous_total(self):
        history.start_run("fix-api")
        first = self.turn(1, TOTALS[0], role="executor")
        retry = self.turn(1, TOTALS[1], role="executor-retry1", stamp=2)
        self.record(first, "executor")
        self.assertEqual(history.get("fix-api")["executor_tokens"], sum(TOTALS[1]))
        # An unfinished retry reports no new total and must not hide the last known one.
        silent = self.turn(1, (0, 0), role="executor-retry2", stamp=3)
        (silent / "events.jsonl").write_text(json.dumps(
            {"type": "thread.started", "thread_id": "acme-thread"}) + "\n")
        os.utime(silent / "events.jsonl", ns=(3, 3))
        self.assertIsNone(codex.tokens(silent))
        fixer = self.turn(1, TOTALS[2], role="fixer", stamp=4)
        self.record(fixer, "executor")
        self.assertEqual(codex.tokens(retry), sum(TOTALS[1]) - sum(TOTALS[0]))
        self.assertEqual(history.get("fix-api")["executor_tokens"], 2115892 + 8723)

    def test_claudes_per_turn_counts_and_logs_without_thread_ids_stay_unchanged(self):
        history.start_run("fix-api")
        for number, counts in enumerate(TOTALS, 1):
            out = self.turn(number, counts)
            (out / "events.jsonl").write_text(json.dumps(
                {"type": "result", "usage": {"input_tokens": counts[0],
                                                "output_tokens": counts[1]}}))
            transitions.history_role_tokens("fix-api", "executor", out)
            self.assertEqual(codex.tokens(out), sum(counts))
        self.assertEqual(history.get("fix-api")["executor_tokens"],
                         sum(sum(counts) for counts in TOTALS))

    def test_old_rows_are_corrected_once_before_the_board_reads_them(self):
        for number, counts in enumerate(TOTALS, 1):
            self.turn(number, counts)
        # Mixed harnesses in one role: only the proven duplication may be removed.
        claude = self.turn(3, (123, 0), role="reviewer-claude")
        (claude / "events.jsonl").write_text(json.dumps(
            {"type": "result", "usage": {"input_tokens": 123}}) + "\n")
        old = sum(sum(counts) for counts in TOTALS) + 123
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("PRAGMA user_version=1")
            for name in ("fix-api", "logs-gone"):
                db.execute("INSERT INTO runs (run_id, reviewer_tokens, executor_tokens, "
                           "final_state, started_at, finished_at) VALUES (?,?,?,'pass',1,2)",
                           (name, old, 456))
        rows = {row["run_id"]: row for row in history.ended_runs(0, 3)}
        corrected = 2115892 + 8723 + 123
        self.assertEqual(rows["fix-api"]["reviewer_tokens"], corrected)
        self.assertEqual(rows["fix-api"]["executor_tokens"], 456)
        self.assertEqual(rows["logs-gone"]["reviewer_tokens"], old)

        out = self.turn(4, (2200000, 9000))
        with patch.object(codex, "token_counts", side_effect=AssertionError("recounted twice")):
            self.assertEqual(history.get("fix-api")["reviewer_tokens"], corrected)
            history.update_run("fix-api", verdict="PASS")
            rows = {row["run_id"]: row for row in history.ended_runs(0, 3)}
            self.assertEqual(rows["fix-api"]["reviewer_tokens"], corrected)
        self.record(out)
        self.assertEqual(history.get("fix-api")["reviewer_tokens"], 2200000 + 9000 + 123)

    def test_recount_includes_every_landing_fixer_and_its_retries(self):
        names = ("final-fixer", "rerun-fixer", "merge-fixer", "rebase-fixer", "landing-7-fixer")
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            for number, name in enumerate(name for base in names for name in (base, base + "-retry1")):
                run = f"fix-api-{number}"
                self.turn(1, (100, 0), run=run, role="executor", stamp=1)
                self.turn(1, (150, 0), run=run, role=name, stamp=2)
                db.execute("INSERT INTO runs (run_id, executor_tokens) VALUES (?,250)", (run,))
        for number in range(2 * len(names)):
            with self.subTest(run=number):
                self.assertEqual(history.get(f"fix-api-{number}")["executor_tokens"], 150)

    def test_recount_preserves_muse_session_usage_in_a_mixed_codex_role(self):
        for number, counts in enumerate(TOTALS, 1):
            self.turn(number, counts)
        out = self.turn(4, (0, 0), role="reviewer-muse")
        (out / "events.jsonl").write_text("\n".join(json.dumps(event) for event in (
            {"stream": {"kind": "session", "id": "acme-session"},
             "payload": {"kind": "command_accepted"}},
            {"stream": {"kind": "session", "id": "acme-session"},
             "payload": {"kind": "session_run_linked", "run_stream": {"id": "acme-run"}}})) + "\n")
        store = self.home / "data/muse/sessions/2026/10/22/acme-session"
        store.mkdir(parents=True)
        (store / "session.jsonl").write_text(json.dumps({"payload": {"kind": "run", "event": {
            "kind": "goal_usage_attribution", "record": {
                "usage_family": "provider", "owner": {"run_id": "acme-run"},
                "quantity": {"input_tokens": 120, "output_tokens": 3, "reported": True}}}}}) + "\n")
        self.assertEqual(muse.tokens(out), 123)
        self.assertIsNone(history.event_tokens(out / "events.jsonl"))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, reviewer_tokens, final_state) "
                       "VALUES ('fix-api', ?, 'pass')", (sum(map(sum, TOTALS)) + 123,))
        self.assertEqual(history.get("fix-api")["reviewer_tokens"], 2115892 + 8723 + 123)
        self.assertEqual(muse.tokens(out), 123)
        next_turn = self.turn(5, (2200000, 9000))
        self.record(next_turn)
        self.assertEqual(history.get("fix-api")["reviewer_tokens"], 2200000 + 9000 + 123)

    def test_recount_stops_at_recorded_usage_before_an_unrecorded_report(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            for run, recorded, totals in (("first-recorded", 100, (100, 150)),
                                          ("two-recorded", 250, (100, 150, 200))):
                for number, total in enumerate(totals, 1):
                    self.turn(number, (total, 0), run=run)
                db.execute("INSERT INTO runs (run_id, final_state, reviewer_tokens) "
                           "VALUES (?, 'running', ?)", (run, recorded))
        for run, number, recorded, final in (("first-recorded", 2, 100, 150),
                                             ("two-recorded", 3, 150, 200)):
            with self.subTest(run=run):
                self.assertEqual(history.get(run)["reviewer_tokens"], recorded)
                out = config.RUNS / run / f"round-{number}" / "reviewer"
                self.record(out, run=run)
                self.assertEqual(history.get(run)["reviewer_tokens"], final)

    def test_recount_leaves_usage_it_cannot_reconcile_unchanged(self):
        self.turn(1, (100, 0))
        self.turn(2, (150, 0))
        # More recorded spend than the kept logs account for: missing evidence is no refund.
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, reviewer_tokens) VALUES ('fix-api',1000)")
        self.assertEqual(history.get("fix-api")["reviewer_tokens"], 1000)

    def test_recount_retries_a_busy_read_on_each_side_of_a_restore(self):
        self.turn(1, (100, 0))
        self.turn(2, (150, 0))
        with closing(sqlite3.connect(history.path())) as db, closing(sqlite3.connect(":memory:")) as old:
            db.execute(history.SCHEMA)
            db.execute("PRAGMA user_version=1")
            db.execute("INSERT INTO runs (run_id, reviewer_tokens) VALUES ('fix-api', 250), ('other', 3)")
            db.commit()
            db.backup(old)
            db.execute("UPDATE runs SET reviewer_tokens=150 WHERE run_id='fix-api'")
            db.commit()
            writing, connect = history.waiter.writing, sqlite3.connect
            attempts = 0

            @contextmanager
            def handoff(database):
                nonlocal attempts
                attempts += 1
                with writing(database):
                    if attempts in (1, 3):
                        db.execute("BEGIN EXCLUSIVE")
                    try:
                        yield
                    finally:
                        db.rollback()
                if attempts in (2, 5, 6):
                    with writing(database):
                        old.backup(db)

            def no_wait(*args, **kw):
                return connect(*args, **{**kw, "timeout": 0})

            with patch.object(history.waiter, "writing", handoff), patch.object(sqlite3, "connect", no_wait), \
                    history.run_reader() as lookup:
                self.assertEqual(lookup("other")["reviewer_tokens"], 3)
                self.assertEqual(attempts, 4)
                self.assertEqual(lookup("fix-api")["reviewer_tokens"], 150)
                # Restored again after both passes: no unchecked count, and the next lookup repairs it.
                old.backup(db)
                self.assertIsNone(lookup("fix-api"))
                self.assertEqual(attempts, 6)
                self.assertEqual(lookup("fix-api")["reviewer_tokens"], 150)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_range_reads_return_no_unchecked_count_however_often_a_backup_is_restored(self):
        self.turn(1, (100, 0))
        self.turn(2, (150, 0))
        with closing(sqlite3.connect(history.path())) as db, closing(sqlite3.connect(":memory:")) as old, \
                closing(sqlite3.connect(":memory:")) as damaged, closing(sqlite3.connect(":memory:")) as current:
            db.execute(history.SCHEMA)
            db.execute("PRAGMA user_version=1")
            db.execute("INSERT INTO runs (run_id, reviewer_tokens, final_state, finished_at) "
                       "VALUES ('fix-api', 250, 'pass', 2)")
            db.commit()
            for copy in (old, damaged, current):
                db.backup(copy)
            damaged.execute("INSERT INTO runs (run_id, finished_at, verdict) VALUES ('bad', 1, CAST(x'80' AS TEXT))")
            damaged.commit()
            current.execute("UPDATE runs SET reviewer_tokens=150")
            current.execute("PRAGMA user_version=2")
            current.commit()
            writing, sandbox = history.waiter.writing, history.sandbox

            @contextmanager
            def restored(database):
                nonlocal restores
                with writing(database):
                    yield
                    if restores < limit:
                        restores += 1
                        backup.backup(db)

            def once_busy(repo):
                nonlocal busy
                if busy:
                    busy = False
                    raise OSError("busy")
                return sandbox(repo)

            with patch.object(history.waiter, "writing", restored), patch.object(history, "sandbox", once_busy):
                for read, failing in itertools.product(
                        (lambda: history.ended_runs(0, 3), lambda: history.changes_since(0)), (False, True)):
                    for case, (live, backup, limit, counts, expected) in enumerate((
                            (damaged, current, 3, [150], 1), (damaged, damaged, 3, [], 2),
                            (old, old, 0, [150], 0), (old, old, 1, [150], 1), (old, old, 3, [], 2))):
                        with self.subTest(case=case, failing=failing):
                            live.backup(db)
                            restores = 0
                            busy = failing
                            self.assertEqual([row["reviewer_tokens"] for row in read()], counts)
                            self.assertEqual(restores, expected)
                    limit = 0
                    self.assertEqual([row["reviewer_tokens"] for row in read()], [150])

    def test_an_unreadable_row_keeps_no_healthy_one_from_its_recount(self):
        self.turn(1, (100, 0))
        self.turn(2, (150, 0))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, finished_at, verdict) "
                       "VALUES ('fix-api', 2, 'PASS'), ('bad', 1, CAST(x'80' AS TEXT))")
            connect = history._connect

            def interrupted(**kw):
                if next(opens) == failing:
                    raise OSError("history changed during open")
                return connect(**kw)

            for read, failing in itertools.product(
                    (lambda: history.ended_runs(0, 3), lambda: history.changes_since(0)), (None, 1, 2)):
                db.execute("PRAGMA user_version=1")
                db.execute("UPDATE runs SET reviewer_tokens=250 WHERE run_id='fix-api'")
                db.commit()
                opens = itertools.count(1)
                with patch.object(history, "_connect", interrupted):
                    self.assertEqual(read(), [])
                self.assertEqual(db.execute("SELECT reviewer_tokens FROM runs WHERE run_id='fix-api'")
                                 .fetchone(), (150,))
                # Corrected now, the same damage waits for no writer.
                with patch.object(history.waiter, "writing", side_effect=AssertionError("queued")):
                    self.assertEqual(read(), [])

    def test_range_reads_recount_healthy_rows_despite_a_corrupt_overflow_page(self):
        self.turn(1, (100, 0))
        self.turn(2, (150, 0))
        database = history.path()
        with closing(sqlite3.connect(database)) as db, db:
            size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(history.SCHEMA)
            db.execute('ALTER TABLE runs ADD COLUMN "change" TEXT')
            db.execute("INSERT INTO runs (run_id, finished_at, verdict) "
                       "VALUES ('fix-api', 2, 'PASS'), ('bad', 1, ?)", ("z" * (5 * size),))
        # A full overflow page holds the next page number followed by verdict bytes.
        data = bytearray(database.read_bytes())
        page = next(i for i in range(0, len(data), size) if data[i + 4:i + size] == b"z" * (size - 4))
        data[page:page + size] = bytes(size)
        database.write_bytes(data)

        with closing(sqlite3.connect(database)) as db:
            for read in (lambda: history.ended_runs(0, 3), lambda: history.changes_since(0)):
                with db:
                    db.execute("PRAGMA user_version=1")
                    db.execute("UPDATE runs SET reviewer_tokens=250 WHERE run_id='fix-api'")
                self.assertEqual(read(), [])
                self.assertEqual(db.execute("SELECT reviewer_tokens FROM runs WHERE run_id='fix-api'")
                                 .fetchone(), (150,))

    def test_recount_on_read_preserves_an_old_databases_schema(self):
        for number, counts in enumerate(TOTALS, 1):
            self.turn(number, counts)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("CREATE TABLE runs (run_id TEXT, executor_tokens INTEGER, reviewer_tokens INTEGER)")
            db.execute("INSERT INTO runs VALUES ('fix-api', 456, ?)", (sum(map(sum, TOTALS)),))
            schema = db.execute("SELECT sql FROM sqlite_master").fetchall()
        self.assertEqual(history.get("fix-api"),
                         {"run_id": "fix-api", "executor_tokens": 456,
                          "reviewer_tokens": 2115892 + 8723})
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT sql FROM sqlite_master").fetchall(), schema)


if __name__ == "__main__":
    unittest.main()
