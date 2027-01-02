"""The lander's decisions, their actual checks and later attribution in a sandbox history.db."""

from contextlib import ExitStack, closing, contextmanager, nullcontext
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import Mock, patch

from test_lander import LanderFixture, ONCE, SUITE, gate, land, record, run, worker
from test_landing_red_on_the_tip_pauses import NAMING
from fixtures.landing import proven
from agentkit import batch_replay, behind, menu, status
from agentkit import (config, delivery_latency, gitcall, history, landing_history, machines, owner,
                      suite_times, verification, verification_delta, verification_history, verification_patterns,
                      verification_repair, verification_result, verification_trial, verification_worker)

PIECES = (" FROM checks c LEFT JOIN landing_decisions d "
          "ON c.run_id=d.run_id AND c.tree=d.head_sha AND c.rowid>d.after_check "
          "AND c.rowid<=d.through_check WHERE c.kind='landing' ")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class LandingHistoryFixture(LanderFixture):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=2))
        history.start_run("first", repo=self.repo)
        history.start_run("last", repo=self.repo)
        self.established = set()

    def establish(self, command):
        if not command or not gate.names_shard(command) or command in self.established:
            return
        earlier = self.root / "earlier.db"
        with patch.object(history, "path", return_value=earlier):
            proven(self.repo, self.turn.name, command)
            self.assertTrue(verification_result.suite_passed(
                self.turn.name, history.suite_repository(self.repo), command))

        # Only the lander reads the earlier passes. Observations count every new row by id.
        if not self.established:
            def snapshot():
                return closing(sqlite3.connect(earlier.as_uri() + "?mode=ro", uri=True))

            @contextmanager
            def checking():
                with patch.object(verification_result, "_snapshot", snapshot):
                    yield

            for name in ("_check_members", "_check_tree"):
                self.stack.enter_context(patch.object(land, name, checking()(getattr(land, name))))
        self.established.add(command)

    def advance(self, **files):
        self.establish(gitcall.front_value(files.get("AGENTS.md", ""), "tests"))
        super().advance(**files)

    def member(self, *args, **files):
        self.establish(gitcall.front_value(files.get("AGENTS.md", ""), "tests"))
        return super().member(*args, **files)

    def rows(self, sql):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute(sql).fetchall()

    def unanswered_pair(self, members, pieces=2, command=': "$AK_SHARD"; true'):
        self.establish(command)
        directory = self.member(members[-1], once="", **{"case.txt": members[-1]})
        state = record.read_state(directory)
        scratch, _ = land._scratch(self.repo, state["review"]["head_sha"], self.stack)
        tree = gitcall.commit_identity(scratch)["tree_sha"]
        target = gitcall.commit_identity(self.repo)["tree_sha"]
        batch = members, len(members)
        with patch.object(gate, "derived_heavy_limit", return_value=pieces):
            self.assertEqual(land._check_tests(directory, state, scratch, tree, command, "1/2",
                                               ["t_missing"], lambda *_: None, batch=batch), {})
            result = land._check_tree(directory, state, scratch, tree, (command,), lambda *_: None,
                                      command, batch=batch, target_tree=target)
            self.assertEqual(result.get("land"), tree)

    def assert_no_maintenance(self):
        columns = self.rows("PRAGMA table_info(landing_decisions)")
        if "maintenance" in {col[1] for col in columns}:
            self.assertEqual(self.rows("SELECT rowid FROM landing_decisions "
                                       "WHERE maintenance IS NOT NULL"), [])


class LandingObservations(LandingHistoryFixture, unittest.TestCase):
    def assert_alert(self, raw, attempts, *, failed=False, flaky=False):
        test = hashlib.sha256(b"test_api.sh").hexdigest()
        data = json.loads(raw)
        # Sibling pieces may finish in either order.
        self.assertCountEqual(data.pop("attempts"), attempts)
        self.assertEqual(data, {"v": 1, "labels": [test] if failed else [],
                                "flaky": [test] if flaky else []})

    def test_one_hold_then_two_checks_of_the_same_commit_each_with_its_own_retry(self):
        first = self.member("first", **{"a.txt": "a"})
        last = self.member("last", joined=2, **{"b.txt": "b"})
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n",
                        "test_api.sh": 'echo "PASS  test_api.sh (5.0s)"\n'
                                       'seen=$(git rev-parse --git-dir)/seen\n'
                                       'test -f "$seen" || { touch "$seen"; exit 1; }\n'})
        # Identical rebases and clocks, even across a fresh pass.
        self.stack.enter_context(patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}))
        self.stack.enter_context(patch.object(land.time, "time", return_value=100))
        with (patch.dict(os.environ, {"AK_MAX_RUNS": "1"}),
              patch.object(gate, "green_seconds", return_value=600),
              patch.object(gate, "fits_whole", return_value=False),
              patch.object(land, "_idle_mean", return_value=None)):
            land.check_line(self.turn)
            land.check_line(self.turn)
        self.assertEqual(self.rows("SELECT decision, outcome, after_check, through_check "
                                   "FROM landing_decisions"), [("hold", None, None, None)])
        self.assertEqual(self.rows("SELECT * FROM checks"), [])

        waiting = [self.wait(first), self.wait(last)]
        land.check_line(self.turn)
        tree = self.wait(last)["land"]
        self.assertEqual(self.wait(first)["tested"], tree)
        for member, original in zip((first, last), waiting):
            with record.record(member) as state:
                state["waiting_on"] = original
        self.turn.with_suffix(".green").unlink()
        land.check_line(self.turn)
        decisions = self.rows("SELECT decision, outcome, run_id, tree_sha, members, batch_size, "
                              "started_at, finished_at FROM landing_decisions ORDER BY rowid")
        self.assertEqual(decisions, [(kind, outcome, "last", tree, json.dumps(["first", "last"]),
                                      2, 100, 100) for kind, outcome in
                                     [("hold", None), ("check", "pass"), ("check", "pass")]])
        (head,), = self.rows("SELECT DISTINCT head_sha FROM landing_decisions WHERE decision='check'")
        self.assertEqual(run.git(self.repo, "rev-parse", f"{head}^{{tree}}"), tree)
        pieces = self.rows("SELECT d.rowid, c.command, c.exit" + PIECES + "ORDER BY c.rowid")
        for attempt in (2, 3):
            checks = [(command, code) for n, command, code in pieces if n == attempt]
            self.assertCountEqual(checks[:3], [(ONCE, 0), (f"AK_SHARD=1/2 {NAMING}", 0),
                                               (f"AK_SHARD=2/2 {NAMING}", 1)])
            # First just its failed test passes, then the whole piece.
            self.assertEqual(checks[3:], [(f"AK_SHARD=2/2 {NAMING}", 0)] * 2)
        self.assertEqual(self.rows("SELECT run_id, tree, test, flaky FROM test_reds"),
                         [("last", head, "test_api.sh", 1)] * 2)
        (held,), (one,), (two,) = self.rows("SELECT verification_alert FROM landing_decisions ORDER BY rowid")
        self.assertIsNone(held)
        for raw in (one, two):
            self.assert_alert(raw, [1, 1, 3], flaky=True)
        self.assert_no_maintenance()

    def test_only_the_covered_attempts_wait_for_capacity_from_their_first_refusal(self):
        first = self.member("first", **{"a.txt": "a"})
        last = self.member("last", joined=2, **{"b.txt": "b"})
        self.advance()
        members = [(d, record.read_state(d)) for d in (first, last)]
        state = members[0][1]

        def held():
            return {t.run: t.since for t in menu.own_tasks(members) if t.reason == gate.GATE_WAIT}

        with (patch.dict(os.environ, {"AK_MAX_RUNS": "1"}),
              patch.object(land.time, "time", return_value=100) as now,
              patch.object(gate, "green_seconds", return_value=600),
              patch.object(gate, "fits_whole", return_value=False) as fits,
              patch.object(gate, "whole_checks_that_fit", return_value=2) as limit,
              patch.object(land, "_idle_mean", return_value=None)):
            land.check_line(self.turn)
            self.assertEqual(held(), {"first": 100})
            now.return_value = 183
            limit.return_value = 1
            # The next pass has started and is still deciding.
            fits.side_effect = lambda *_: self.assertEqual(held(), {"first": 100})
            land.check_line(self.turn)
            fits.side_effect = None
            with patch.object(behind, "read_receipt", wraps=behind.read_receipt) as read:
                self.assertEqual(held(), {"first": 100, "last": 183})
                read.assert_called_once_with(self.turn.with_suffix(".passes"))
            self.assertIn("waiting for test capacity 1m", status.parked_line(state))
            wait = state["waiting_on"]
            for change in (dict(pid=10), dict(review=dict(state["review"], verdict="FAIL")),
                           dict(review=dict(state["review"], head_sha="another")),
                           dict(waiting_on=dict(wait, joined=2)), dict(waiting_on=dict(wait, fix={})),
                           dict(waiting_on=dict(wait, land="green"))):
                task = menu.task_projection(state | change, run_dir=first)
                self.assertNotEqual(task.reason, gate.GATE_WAIT)
            with patch.object(land.check_activity, "running", return_value=("running tests", 180)):
                self.assertEqual(held(), {})
            limit.return_value = 2
            land.check_line(self.turn)
            self.assertEqual(held(), {"first": 100})
            with patch.object(land.check_activity, "_attempt", side_effect=MemoryError):
                land.check_line(self.turn)
            self.assertEqual(held(), {})
            self.assertEqual(self.checks, [])

    def test_a_refusal_replaces_the_batch_while_the_first_check_queues(self):
        members = [self.member(name, joined=i, **{name + ".txt": name})
                   for i, name in enumerate(("first", "middle", "last"), 1)]
        self.advance()
        complete = land.as_completed

        def held():
            tasks = menu.own_tasks([(d, record.read_state(d)) for d in members])
            return {t.run: t.since for t in tasks if t.reason == gate.GATE_WAIT}

        def split(remaining):
            admitted, refused = Event(), Event()

            def fits():
                yield True
                self.assertTrue(admitted.wait(10))
                yield False

            def waiting(jobs):
                refused.set()
                return complete(jobs)

            def queued(*_args, **_kw):
                before = held()
                admitted.set()
                self.assertEqual(before, remaining)
                self.assertTrue(refused.wait(10))
                self.assertEqual(held(), {"middle": 100})
                raise InterruptedError

            with (patch.object(gate, "whole_checks_that_fit", return_value=3),
                  patch.object(gate, "fits_whole", side_effect=fits()),
                  patch.object(gate, "list_turn", queued), patch.object(land, "as_completed", waiting),
                  self.assertRaises(InterruptedError)):
                land.check_line(self.turn)
            self.assertEqual(held(), {"middle": 100})

        with (patch.dict(os.environ, {"AK_MAX_RUNS": "1"}),
              patch.object(land.time, "time", return_value=100) as now,
              patch.object(gate, "green_seconds", return_value=600),
              patch.object(land, "_idle_mean", return_value=None)):
            split({})
            now.return_value = 183
            with (patch.object(gate, "whole_checks_that_fit", return_value=1),
                  patch.object(gate, "fits_whole", return_value=False)):
                land.check_line(self.turn)
            self.assertEqual(held(), {"first": 183, "middle": 100, "last": 183})
            now.return_value = 248
            split({"middle": 100, "last": 183})

    def test_bad_pass_data_neither_holds_a_task_nor_needs_repair_on_display(self):
        first = self.member("first")
        state = record.read_state(first)
        path = self.turn.with_suffix(".passes")
        with patch.object(land.time, "time", return_value=100), land._pass(self.turn) as held:
            held.window = 100, 200
            land.check_activity.hold(held, [(first, state)])

        def reason():
            return menu.task_projection(state, now=150, run_dir=first).reason

        self.assertEqual(reason(), gate.GATE_WAIT)
        valid = path.read_bytes()
        for raw in (b"{", b'{"suite_hold":[]}', valid + b" " * (1 << 20)):
            path.write_bytes(raw)
            self.assertEqual(reason(), "waiting to land")
            self.assertEqual(path.read_bytes(), raw)
        path.unlink()
        other = self.root / "other"
        other.write_bytes(valid)
        path.symlink_to(other)
        self.assertEqual(reason(), "waiting to land")
        self.assertTrue(path.is_symlink())
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(behind, "read_receipt", side_effect=stop):
                self.assertRaises(stop, reason)

    def failed_stack(self):
        first = self.member("first", **{"broken.txt": "broken"})
        last = self.member("last", joined=2, **{"b.txt": "b"})
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n",
                        "test_api.sh": "test ! -f broken.txt\n"})
        with patch.object(gate, "places", return_value=1):
            land.check_line(self.turn)
        self.assertIn("fix", self.wait(first))
        self.assertIn("land", self.wait(last))
        self.assertEqual(self.rows("SELECT run_id, decision, batch_size, outcome, "
                                   "verification_shadow IS NOT NULL FROM landing_decisions ORDER BY rowid"),
                         [("last", "check", 2, "fail", 1), ("first", "probe", 1, "fail", 0),
                          ("first", "narrow", 1, "fail", 0), ("last", "narrow", 1, "pass", 0),
                          ("last", "check", 1, "pass", 1)])
        self.assertEqual(self.rows("SELECT c.rowid" + PIECES +
                                   "GROUP BY c.rowid HAVING COUNT(d.rowid)!=1"), [])
        self.assertEqual(self.rows("SELECT run_id, test FROM test_reds WHERE kind='landing'"),
                         [("first", "test_api.sh")])

    def test_a_failed_stack_is_not_attribution_to_its_deciding_run(self):
        prices = '{"test_api.sh":0,"base.txt":1,"tip.txt":1}'
        with (patch.object(suite_times, "handed", return_value=prices),
              patch.object(verification_trial, "dispatch") as offer):
            self.failed_stack()
        offer.assert_not_called()  # Multiple commands, then only parts of the stack.
        (failed, raw), *isolation, (passed, comparison) = self.rows(
            "SELECT verification_alert, verification_comparison FROM landing_decisions ORDER BY rowid")
        self.assert_alert(failed, [1, 1, 3], failed=True)
        data = json.loads(raw)
        self.assertEqual(data["labels"], {digest("test_api.sh"): ["related10", "related30", "related60"]})
        self.assertEqual(data["flaky"], {})
        self.assertEqual(isolation, [(None, None)] * 3)
        self.assert_alert(passed, [1, 1, 1])
        self.assertIsNone(comparison)

    def test_an_unwritable_alert_cannot_undo_the_failure_or_stop_isolation(self):
        with closing(sqlite3.connect(history.path())) as db:
            db.execute(landing_history.SCHEMA)
            db.execute("ALTER TABLE landing_decisions ADD COLUMN verification_alert TEXT")
            db.execute("CREATE TRIGGER full BEFORE UPDATE OF verification_alert ON landing_decisions "
                       "WHEN NEW.outcome='fail' BEGIN SELECT RAISE(ROLLBACK, 'full'); END")
        self.failed_stack()
        self.assertEqual(self.rows("SELECT outcome FROM landing_decisions "
                                   "WHERE verification_alert IS NOT NULL"), [("pass",)])

    def test_identical_stacks_share_one_answer_under_the_run_that_checked(self):
        self.member("first")
        self.member("last", joined=2)
        suite = 'printf "%s\\n" "API::café " test_sql >>"$AK_FLAKY"'
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        land.check_line(self.turn)
        self.assertEqual(self.rows("SELECT run_id, members, batch_size FROM landing_decisions"),
                         [("first", json.dumps(["first", "last"]), 2)])
        self.assertEqual(self.rows("SELECT exit FROM checks"), [(0,), (0,)])
        (raw,), = self.rows("SELECT verification_alert FROM landing_decisions")
        flakes = sorted(hashlib.sha256(name.encode()).hexdigest() for name in ("API::café ", "test_sql"))
        self.assertEqual(json.loads(raw), {"v": 1, "labels": [], "flaky": flakes, "attempts": [1, 1]})

    def test_another_stacks_check_does_not_split_a_hold(self):
        self.member("first")
        self.advance()
        held = self.turn.name, "last", "tree", (["first", "last"], 1)
        landing_history.hold(*held)
        land.check_line(self.turn)
        landing_history.hold(*held)
        self.assertEqual(self.rows("SELECT decision FROM landing_decisions ORDER BY rowid"),
                         [("hold",), ("check",)])

    def test_a_stack_with_no_landing_commands_can_pass_without_a_piece(self):
        first = self.member("first", once="")
        self.advance(**{"AGENTS.md": "# acme\n"})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(first))
        self.assertEqual(self.rows("SELECT * FROM checks"), [])
        self.assertEqual(self.rows("SELECT decision, outcome FROM landing_decisions"),
                         [("check", "pass")])

    def test_only_repeated_silent_zeros_leave_a_narrowing_unanswered(self):
        first = self.member("first")
        state = record.read_state(first)
        scratch, _ = land._scratch(self.repo, self.base, self.stack)
        tree = gitcall.commit_identity(scratch)["tree_sha"]

        def narrow(command):
            return land._check_tests(first, state, scratch, tree, ': "$AK_SHARD"; ' + command,
                                     "1/2", ["t_missing"], lambda *_: None)

        self.assertEqual(narrow("true"), {})
        self.assertEqual(narrow("exit 1"), {})
        # The gate records the same failure for both runners, including their retries.
        self.assertEqual(self.rows("SELECT exit FROM checks"), [(1,)] * 4)
        self.assertEqual(narrow("echo changed > base.txt"), {})
        self.assertEqual(narrow('cat "$AK_ONLY" > "$AK_NOT_THERE"'), {"land": tree})
        self.assertEqual(narrow('cat "$AK_ONLY" > "$AK_RAN"'), {"land": tree})
        self.assertEqual(self.rows("SELECT outcome FROM landing_decisions "
                                   "WHERE decision='narrow' ORDER BY rowid"),
                         [("unanswered",), (None,), (None,), ("pass",), ("pass",)])

        for marks, raw in (([], [[0, 0]]), ([None], [[0, 0]]), ([True], [[0, 0]]),
                           ([1, 1], [[0, 0]]), ([1], []), ([1], [[0]]), ([1], [[0], [0]]),
                           ([1], [(0, 0)]), ([1], [[0, None]]), ([1], [[1, 0]]), ([1], [[0, False]])):
            def incomplete(*_args, **kw):
                kw["marks"].extend(marks)
                kw["exits"].extend(raw)
                return False, ""

            with self.subTest(marks=marks, raw=raw), patch.object(gate, "run_done_when", incomplete):
                self.assertEqual(narrow("true"), {})
                self.assertEqual(self.rows("SELECT outcome FROM landing_decisions "
                                           "ORDER BY rowid DESC LIMIT 1"), [(None,)])

    def test_unanswered_pairs_survive_other_lines_and_probes_but_only_within_the_line_window(self):
        self.unanswered_pair(["first"])
        self.unanswered_pair(["first", "last"], pieces=3)
        query = landing_history.unanswered_window
        with closing(sqlite3.connect(history.path())) as db:
            line, end = db.execute("SELECT line, finished_at FROM landing_decisions WHERE rowid=4").fetchone()
            self.assertEqual([verification_result.clean_split(i)[2] for i in (2, 4)], [2, 3])
            self.assertIsNone(query(db, line, end - 1))
            self.assertIsNone(query(db, line + "x", end))
            db.execute("ANALYZE")
            add = "INSERT INTO landing_decisions(line, decision, started_at) VALUES (?,?,?)"
            db.executemany(add, [("other", "hold", end), (line, "probe", end)] * 5000)
            db.execute("PRAGMA query_only=ON")
            db.row_factory, db.text_factory = sqlite3.Row, bytes
            db.set_progress_handler(True.__bool__, 1000)
            try:
                self.assertEqual(query(db, line, end), (1, 2, 3, 4))
            finally:
                db.set_progress_handler(None, 0)
            self.assertTrue(db.in_transaction)
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            db.execute("PRAGMA query_only=OFF")
            future = line, "hold", end + 1
            db.executemany(add, [future] * (batch_replay.LIMIT - 4))
            self.assertEqual(query(db, line, end), (1, 2, 3, 4))
            self.assertIsNone(query(db, line, end + 1))
            db.execute(add, future)
            self.assertIsNone(query(db, line, end))

    def selection(self):
        self.unanswered_pair(["first"])
        self.unanswered_pair(["first", "last"], pieces=3)
        db = self.enterContext(closing(sqlite3.connect(history.path())))
        line, tree, end = db.execute("SELECT line, tree_sha, finished_at FROM landing_decisions "
                                     "WHERE rowid=4").fetchone()
        command, = db.execute("SELECT command FROM checks WHERE rowid=1").fetchone()
        # Ensure the id has letters for the case check.
        repository = "abcdef123456"
        db.execute("UPDATE checks SET repository_id=? WHERE repository_id IS NOT NULL", (repository,))
        db.commit()
        want = tuple(db.execute("SELECT rowid, finished_at-started_at FROM landing_decisions "
                                "WHERE decision='check' ORDER BY rowid DESC"))
        return db, (line, repository, command, tree, end), want

    def test_missing_selection_requires_both_retries_and_both_complete_splits(self):
        db, args, want = self.selection()
        query = landing_history.missing_selection
        self.assertEqual(query(db, *args), want)
        line, repository, command, tree, end = args
        for i, bad in enumerate((line.upper(), repository.upper(), command + " ", tree[:12],
                                 end + batch_replay.WINDOW)):
            self.assertIsNone(query(db, *args[:i], bad, *args[i + 1:]))
        for change in (
                "landing_decisions SET outcome='unknown' WHERE rowid=1",
                "landing_decisions SET batch_size=1 WHERE rowid>2",
                "landing_decisions SET members='[\"last\",\"first\"]' WHERE rowid>2",
                "landing_decisions SET members='[\"first\",\"first\",\"last\"]', batch_size=3 WHERE rowid>2",
                "landing_decisions SET members=json_array('first', printf('%05000d',1), 'last'), "
                "batch_size=3 WHERE rowid>2",
                "landing_decisions SET members='[\"first\",\"\\ud800\",\"last\"]', batch_size=3 WHERE rowid>2",
                "landing_decisions SET after_check=3 WHERE rowid=3",
                "landing_decisions SET through_check=10 WHERE rowid=4",
                "landing_decisions SET verification_shadow=NULL WHERE rowid=2",
                "landing_decisions SET verification_shadow=json_set(verification_shadow,'$.base',"
                "(SELECT head_sha FROM landing_decisions WHERE rowid=1)) WHERE rowid=4",
                "checks SET exit=NULL WHERE rowid=1", "checks SET exit=NULL WHERE rowid=7",
                "checks SET rerun=0 WHERE rowid=6", "checks SET command='other' WHERE rowid=2",
                "checks SET requested_at=(SELECT started_at FROM checks WHERE rowid=5) WHERE rowid=6",
                "checks SET split_id='other' WHERE rowid=1", "checks SET repository_id='' WHERE rowid=2",
                "checks SET split_id=(SELECT split_id FROM checks WHERE rowid=3) WHERE rowid>=7",
                "checks SET command=CAST(x'ff' AS TEXT) WHERE rowid=4",
                "checks SET command=command||char(0)||zeroblob(1000000) WHERE rowid=5",
                "landing_decisions SET verification_shadow=verification_shadow||printf('%70000s','') WHERE rowid=2"):
            with self.subTest(change=change):
                db.execute("UPDATE " + change)
                self.assertIsNone(query(db, *args))
                self.assertTrue(db.in_transaction)
                db.rollback()
        for key in ("kind", "run_id, tree", "run_id COLLATE NOCASE"):
            db.execute("BEGIN")
            db.execute("DROP INDEX checks_run_id")
            db.execute("CREATE INDEX checks_run_id ON checks(" + key + ")")
            self.assertIsNone(query(db, *args))
            db.rollback()

    def test_missing_selection_ignores_interleaved_work_and_restores_the_reader(self):
        db, args, want = self.selection()
        query = landing_history.missing_selection
        db.execute("UPDATE checks SET rowid=rowid*10000")
        db.execute("UPDATE landing_decisions SET after_check=after_check*10000, through_check=through_check*10000")
        db.executemany("INSERT INTO checks(rowid,run_id) VALUES (?,'other')", ((i,) for i in range(1, 5001)))
        db.execute("INSERT INTO checks(rowid,run_id,kind,tree) SELECT 10001,run_id,'rules',tree FROM checks "
                   "WHERE rowid=10000")
        db.execute("INSERT INTO checks(rowid,run_id,kind,tree) VALUES (80001,'last','landing','elsewhere')")
        db.execute("SAVEPOINT excess")
        db.executemany("INSERT INTO checks(rowid,run_id) VALUES (?,'first')",
                       ((i + 11000,) for i in range(verification_result.PIECES)))
        self.assertIsNone(query(db, *args))
        db.execute("ROLLBACK TO excess")
        db.execute("RELEASE excess")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4096)
        db.row_factory, db.text_factory = sqlite3.Row, bytes.lower
        db.set_progress_handler(True.__bool__, 5000)
        self.assertEqual(query(db, *args), want)
        db.set_progress_handler(None, 0)
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(verification_result, "complete", side_effect=stop("stop")), self.assertRaises(stop):
                query(db, *args)
        self.assertIs(db.row_factory, sqlite3.Row)
        self.assertIs(db.text_factory, bytes.lower)
        self.assertEqual(db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH), 4096)
        self.assertTrue(db.in_transaction)
        self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)

    def test_missing_selection_keeps_one_snapshot_even_without_begin(self):
        reader, args, want = self.selection()
        reader.execute("PRAGMA journal_mode=WAL").fetchall()
        window = landing_history.unanswered_window

        def concurrent(*args):
            ids = window(*args)
            with closing(sqlite3.connect(history.path())) as writer:
                writer.execute("UPDATE checks SET exit=NULL WHERE rowid=1")
                writer.commit()
            return ids

        with patch.object(landing_history, "unanswered_window", concurrent):
            self.assertEqual(landing_history.missing_selection(reader, *args), want)
        self.assertFalse(reader.in_transaction)
        self.assertIsNone(landing_history.missing_selection(reader, *args))

    def test_unanswered_window_requires_every_decision_and_clock_in_order(self):
        query = landing_history.unanswered_window
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute(landing_history.SCHEMA)
            db.executemany("INSERT INTO landing_decisions(line, decision, outcome, started_at, finished_at) "
                           "VALUES ('main',?,?,?,?)",
                           [("narrow", "unanswered", 1, 2), ("check", "pass", 2, 3),
                            ("narrow", "unanswered", 3, 4), ("check", "pass", 4, 4)])
            db.commit()
            self.assertIsNone(query(db, "main", 4))
            db.execute(landing_history._WINDOW_INDEX)
            self.assertEqual(query(db, "main", 4), (1, 2, 3, 4))
            for until in (True, "4", 3, float("inf"), float("nan"), 10**400):
                self.assertIsNone(query(db, "main", until))
            limit = db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
            for change in ("outcome=NULL", "outcome='pass'", "decision=NULL", "decision='behind'",
                           "decision='probe'", "started_at=0", "started_at=2", "started_at=1e999",
                           "started_at='?'", "finished_at=NULL", "finished_at=2", "finished_at=5",
                           *(f"{col}=CAST(zeroblob(1048576) AS TEXT)" for col in
                             ("run_id", "tree_sha", "head_sha", "members", "batch_size",
                              "decision", "started_at", "finished_at", "outcome")),
                           "members=zeroblob(1048576)"):
                db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=3")
                self.assertIsNone(query(db, "main", 4), change)
                self.assertEqual(db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH), limit)
                db.rollback()
            db.execute("INSERT INTO landing_decisions(line, started_at) VALUES ('main',4)")
            self.assertIsNone(query(db, "main", 4))
            db.rollback()
            db.execute("UPDATE landing_decisions SET rowid=0 WHERE rowid=1")
            self.assertIsNone(query(db, "main", 4))
            db.rollback()
            db.execute("UPDATE landing_decisions SET rowid=20 WHERE rowid=4")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4096)
            for factory in (str, bytes, bytearray, memoryview, bytes.lower):
                db.text_factory = factory
                self.assertEqual(query(db, "main", 4), (1, 2, 3, 20))
                self.assertIs(db.text_factory, factory)
            db.execute("PRAGMA temp_store=MEMORY")
            for stop in (record.StopRequested, gitcall.Stopped):
                with patch.object(landing_history, "_index_only", side_effect=stop("stop")), self.assertRaises(stop):
                    query(db, "main", 4)
            self.assertEqual(db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH), 4096)
            self.assertIs(db.text_factory, bytes.lower)
            db.set_authorizer(lambda op, *_a: sqlite3.SQLITE_IGNORE if op == sqlite3.SQLITE_PRAGMA else sqlite3.SQLITE_OK)
            self.assertIsNone(query(db, "main", 4))

    def test_unanswered_window_bounds_indexed_line_keys(self):
        query = landing_history.unanswered_window
        rows = [("narrow", "unanswered", 1, 2), ("check", "pass", 2, 3),
                ("narrow", "unanswered", 3, 4), ("check", "pass", 4, 4)]
        indexed = f"SELECT rowid FROM landing_decisions INDEXED BY ak_landing_non_probe WHERE {landing_history._NON_PROBE}"
        wide = "a" * landing_history._TEST_BYTES
        for encoding in ("UTF-8", "UTF-16le", "UTF-16be"):
            with self.subTest(encoding=encoding), closing(sqlite3.connect(":memory:")) as db:
                db.execute(f"PRAGMA encoding='{encoding}'")
                db.execute(landing_history.SCHEMA)
                db.execute(landing_history._WINDOW_INDEX)
                db.executemany("INSERT INTO landing_decisions(line, decision, outcome, started_at, finished_at) "
                               "VALUES (?,?,?,?,?)", [(wide, *row) for row in rows])
                db.commit()
                self.assertEqual(query(db, wide, 4), (1, 2, 3, 4))
                self.assertIsNone(query(db, wide.upper(), 4))
                self.assertIsNone(query(db, wide + "a", 4))
                db.execute("INSERT INTO landing_decisions(line, decision, started_at) VALUES "
                           "(CAST(zeroblob(1048576) AS TEXT), 'hold', 4), (zeroblob(16), 'hold', 4), "
                           "(?, 'hold', 4)", ("x" * (2 * landing_history._TEST_BYTES + 1),))
                self.assertEqual(db.execute(indexed).fetchall(), [(1,), (2,), (3,), (4,)])
                self.assertEqual(query(db, wide, 4), (1, 2, 3, 4))
                db.execute("UPDATE landing_decisions SET line=CAST(zeroblob(1048576) AS TEXT) WHERE rowid=2")
                self.assertEqual(db.execute(indexed).fetchall(), [(1,), (3,), (4,)])
                self.assertIsNone(query(db, wide, 4))
                db.rollback()
                for bad in ("ON landing_decisions(line) WHERE decision IS NOT 'probe' COLLATE BINARY",
                            "ON landing_decisions(line) WHERE decision IS NOT 'probe' COLLATE BINARY "
                            "AND typeof(line)='text'",
                            "ON landing_decisions(line) WHERE decision IS NOT 'probe' COLLATE BINARY "
                            f"AND length(CAST(line AS BLOB))<={2 * landing_history._TEST_BYTES}",
                            f"ON landing_decisions(line COLLATE NOCASE) WHERE {landing_history._NON_PROBE}"):
                    db.execute("DROP INDEX ak_landing_non_probe")
                    db.execute("CREATE INDEX ak_landing_non_probe " + bad)
                    self.assertIsNone(query(db, wide, 4), bad)

    def test_unanswered_window_revalidates_index_after_external_rebuild(self):
        query = landing_history.unanswered_window
        path = self.root / "rebuilt.db"
        rows = [("narrow", "unanswered", 1, 2), ("check", "pass", 2, 3),
                ("narrow", "unanswered", 3, 4), ("check", "pass", 4, 5)]
        with closing(sqlite3.connect(path)) as writer:
            writer.execute(landing_history.SCHEMA)
            writer.execute(landing_history._WINDOW_INDEX)
            writer.executemany("INSERT INTO landing_decisions(line, decision, outcome, started_at, finished_at) "
                               "VALUES ('main',?,?,?,?)", rows)
            writer.commit()
            with (closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as reader,
                  closing(sqlite3.connect(":memory:", uri=True)) as attached):
                attached.execute("ATTACH DATABASE ? AS history", (f"file:{path}?mode=ro",))
                attached.text_factory = bytes.lower
                for conn in (reader, attached):
                    self.assertEqual(query(conn, "main", 5), (1, 2, 3, 4))
                writer.execute("DROP INDEX ak_landing_non_probe")
                writer.execute("CREATE INDEX ak_landing_non_probe ON landing_decisions(line) "
                               "WHERE decision IS NOT 'probe' COLLATE BINARY")
                writer.commit()
                for conn in (reader, attached):
                    conn.execute("BEGIN")
                    self.assertIsNone(query(conn, "main", 5))
                    conn.rollback()
                writer.execute("DROP INDEX ak_landing_non_probe")
                writer.execute(landing_history._WINDOW_INDEX)
                writer.commit()
                for conn in (reader, attached):
                    conn.execute("BEGIN")
                    self.assertEqual(query(conn, "main", 5), (1, 2, 3, 4))

    def test_index_failure_leaves_the_unanswered_decision_committed(self):
        first = self.member("first")
        state = record.read_state(first)
        connect, attempts = history._connect, []

        def deny_index(**kw):
            db = connect(**kw)

            def authorize(action, *_):
                if action == sqlite3.SQLITE_CREATE_INDEX:
                    attempts.append(db.in_transaction)
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
            return db

        with patch.object(history, "_connect", deny_index):
            for outcome in (None, "pass", "unanswered"):
                with landing_history.check(first, state, state["review"], "narrow", None) as attempt:
                    attempt.outcome = outcome
        self.assertEqual(attempts, [False])
        self.assertEqual(self.rows("SELECT outcome FROM landing_decisions ORDER BY rowid"),
                         [(None,), ("pass",), ("unanswered",)])

    def test_neither_an_expired_ceiling_nor_a_kill_is_a_returned_failure(self):
        first = self.member("first")
        self.advance()
        waiting = self.wait(first)
        for limit in (0, 1):
            with record.record(first) as state:
                state.update(ceiling_hours=limit, waiting_on=waiting)
            with patch.object(worker, "boxed", return_value=(worker.TIMEOUT, "", True)):
                land.check_line(self.turn)
            self.assertIn("fix", self.wait(first))
        self.assertEqual(self.rows("SELECT exit FROM checks"), [(None,)])
        self.assertEqual(self.rows("SELECT outcome FROM landing_decisions"), [(None,), (None,)])

    def test_an_interruption_keeps_the_start_and_no_outcome(self):
        self.member("first", **{"old.zz": "x", "café.zz": "hello"})
        self.advance(**{"ref.zz": "print('*.zz')"})
        target_tree = run.git(self.remote, "rev-parse", "main^{tree}")
        member_base = run.git(self.repo, "rev-parse", f"{self.base}^{{tree}}")
        commands = digest(json.dumps([ONCE, SUITE], separators=(",", ":")))

        def interrupt(*_args, **_kw):
            (decision, outcome, finished, tree, raw, forecast), = self.rows(
                "SELECT decision, outcome, finished_at, tree_sha, verification_shadow, verification_forecast "
                "FROM landing_decisions")
            self.assertEqual((decision, outcome, finished), ("check", None, None))
            self.assertEqual(raw, json.dumps(
                {"v": 1, "base": target_tree, "tree": tree, "commands": commands}, separators=(",", ":")))
            self.assertNotEqual(target_tree, member_base)
            self.assertNotIn(ONCE, raw)
            self.assertNotIn(SUITE, raw)
            self.assertNotIn(".zz", forecast)
            data = json.loads(forecast)
            self.assertIsInstance(data.pop("elapsed"), float)
            self.assertEqual(data, {
                "v": 1, "direct": [digest("old.zz")], "unpriced": [digest("café.zz")],
                "patterns": [digest("ref.zz")],
                "related10": [], "related30": [], "related60": [],
                "seconds": {"direct": 2, "patterns": 3, "related10": 0, "related30": 0, "related60": 0},
                "sample": {"files": sorted(map(digest, ("old.zz", "café.zz", "ref.zz"))),
                           "known_seconds": 5}})
            raise RuntimeError("interrupted")

        with (patch.object(suite_times, "handed", return_value='{"old.zz":2,"ref.zz":3}'),
              patch.object(gate, "run_done_when", side_effect=interrupt),
              self.assertRaisesRegex(RuntimeError, "interrupted")):
            land.check_line(self.turn)
        (outcome, raw), = self.rows("SELECT outcome, verification_shadow FROM landing_decisions")
        self.assertIsNone(outcome)
        self.assertEqual(json.loads(raw)["base"], target_tree)

    def test_forecast_reads_only_a_bounded_regular_timing_file(self):
        prefix = b'{"base.txt":1,"":{"base.txt":{"another version":1}}}'.ljust(1024)
        path = suite_times._path(gitcall.repository_ids(self.repo)[1])
        tree = run.git(self.repo, "write-tree")
        with patch.object(verification_delta, "LIMIT", len(prefix)):
            path.write_bytes(prefix)
            self.assertIsNotNone(landing_history._forecast(self.repo, tree, tree))
            path.write_bytes(prefix + b" " * 1024)
            with patch.object(config, "read_regular", wraps=config.read_regular) as read:
                self.assertIsNone(landing_history._forecast(self.repo, tree, tree))
            read.assert_called_once_with(path, len(prefix) + 1)
            path.unlink()
            os.mkfifo(path)
            self.assertIsNone(landing_history._forecast(self.repo, tree, tree))

    def test_only_regular_files_in_the_sealed_tree_can_seed_unpriced_tests(self):
        (self.repo / "catalog.zz").mkdir()
        (self.repo / "link.zz").symlink_to("base.txt")
        self.advance(**{"catalog.zz/README": "directory"})
        base = run.git(self.repo, "write-tree")
        (self.repo / "feature.zz").write_text("new")
        self.commit("add feature")
        tree = run.git(self.repo, "write-tree")
        # A regular file in the checkout cannot rescue a stale price in the tree.
        (self.repo / "missing.zz").write_text("untracked")
        for stale in ("catalog.zz", "link.zz", "missing.zz"):
            prices = json.dumps({stale: 1, "base.txt": 2})
            with self.subTest(stale=stale), patch.object(suite_times, "handed", return_value=prices):
                self.assertIsNone(landing_history._forecast(self.repo, base, tree))

    def test_related_budgets_restart_in_rank_order_and_skip_what_does_not_fit(self):
        self.member("first")
        self.advance()
        free = [f"free{i}" for i in range(65)]
        prices = {"large": 38, "medium": 21, "small": 9.9, "tiny": 0.1, **dict.fromkeys(free, 0)}
        impact = {"patterns": ["small"], "related": list(prices)}
        with (patch.object(suite_times, "handed", return_value=json.dumps(prices)),
              patch.object(verification_patterns, "impact", return_value=impact) as analyze):
            land.check_line(self.turn)
        analyze.assert_called_once()
        (raw,), = self.rows("SELECT verification_forecast FROM landing_decisions")
        data = json.loads(raw)
        chosen = ["large", "small", "tiny", *free][:verification_patterns.MAX_OUTPUT]
        self.assertEqual(data["sample"], {"files": sorted(map(digest, chosen)), "known_seconds": 48})
        for key, names, seconds in (("related10", ["small", "tiny"], 10),
                                    ("related30", ["medium", "tiny"], 21.1),
                                    ("related60", ["large", "medium", "tiny"], 59.1)):
            expected = (names + free)[:64]
            self.assertEqual(data[key], sorted(hashlib.sha256(n.encode()).hexdigest() for n in expected))
            self.assertEqual(data["seconds"][key], seconds)

    def test_sample_keeps_mandatory_files_and_never_rounds_down_an_excess(self):
        prices = {"direct": 2, "near": 17.6, "rule": 10.4, "large": 20, "tiny": 1e-28, "free": 0}
        impact = {"related": ["near", "large", "rule"], "patterns": ["rule", "tiny", "free"]}
        with patch.object(delivery_latency, "TARGETS", (300, 30)):
            delta = {"names": ["direct"], "unpriced": ["new"]}
            names, panel = landing_history._sample(delta, impact, prices)
            self.assertEqual(names, ("direct", "new", "near", "rule", "free"))
            self.assertEqual(panel, {"files": sorted(map(digest, names)), "known_seconds": 30})
            empty = {"related": [], "patterns": []}
            many = list(map(str, range(verification_patterns.MAX_OUTPUT)))
            for direct, unpriced in (([], []), (["direct", "near", "rule", "tiny"], []),
                                     ([], ["bad\u2028name"]), (["direct"], many)):
                with self.subTest(direct=direct, unpriced=unpriced):
                    delta = {"names": direct, "unpriced": unpriced}
                    self.assertIsNone(landing_history._sample(delta, empty, prices))

    def test_last_slot_breaks_alert_ties_by_label_only_for_a_fully_resolved_alert(self):
        delta = {"names": ["direct"], "unpriced": ["new"]}
        impact = {"related": ["near"], "patterns": []}
        prices = {"direct": 1, "near": 1, "a": 3, "b": 3, "bad\u2028name": 4}
        with (patch.object(verification_patterns, "MAX_OUTPUT", 3),
              patch.object(verification_repair, "overlap") as overlap):
            for files, last in ((["b", "a"], "a"), (["a", "bad\u2028name"], "near")):
                overlap.return_value = tuple(map(digest, files))
                names, _ = landing_history._sample(delta, impact, prices, commands=(NAMING,),
                                                   stack=("main", (["first"], 1)))
                self.assertEqual(names, ("direct", "new", last))

    def test_a_sample_that_does_not_fit_leaves_the_original_forecast(self):
        tree = run.git(self.repo, "write-tree")
        impact = {"related": ["base.txt"], "patterns": []}
        with (patch.object(landing_history.time, "monotonic", return_value=1.0),
              patch.object(suite_times, "handed", return_value='{"base.txt":1}'),
              patch.object(verification_patterns, "impact", return_value=impact)):
            data = json.loads(landing_history._forecast(self.repo, tree, tree))
            data.pop("sample")
            bare = json.dumps(data, separators=(",", ":"))
            for limit, expected in ((len(bare), bare), (len(bare) - 1, None)):
                with self.subTest(limit=limit), patch.object(landing_history, "_PAYLOAD_BYTES", limit):
                    self.assertEqual(landing_history._forecast(self.repo, tree, tree, with_names=True),
                                     (expected, None))

    def test_sample_retests_its_newest_overlapping_failure(self):
        prices = {"again.zz": 2, "flaky.zz": 1, "costly.zz": 120, "short.zz": 6.7,
                  "near.zz": 33, "rule.zz": 1}
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n", **dict.fromkeys(prices, "old")})
        base = run.git(self.repo, "write-tree")
        (self.repo / "costly.zz").write_text("changed")
        (self.repo / "new.zz").write_text("new")
        self.commit("change the costly file")
        identity = run.commit_identity(self.repo)
        tree = identity["tree_sha"]
        # "old" shares the answer but not this decision.
        landing_history.hold("main", "last", tree, (["old", "first", "last"], 2))

        def check(group, outcome="pass", red=(), commands=(NAMING,), prices=prices):
            """(names offered, forecast) of a check of `group`, whose last two share its decision."""
            history.start_run(group[-1], repo=self.repo)
            with (patch.object(suite_times, "handed", return_value=json.dumps(prices)),
                  landing_history.check(self.root / group[-1], {"waiting_on": {"line": "main"}}, identity,
                                        "check", (group, 2), shadow=(base, tree, commands),
                                        scratch=self.repo) as attempt):
                (row, at, seal, raw), = self.rows(
                    "SELECT rowid, started_at, verification_shadow, verification_forecast "
                    "FROM landing_decisions ORDER BY rowid DESC LIMIT 1")
                if attempt.sample:
                    self.assertEqual(attempt.sample[:4], (row, at, seal, digest(raw)))
                attempt.outcome, attempt.marks = outcome, [int(outcome == "fail")]
                attempt.evidence = ([{"tests": list(red)}] if red else [], ["flaky.zz"], [[1, 1]])
            return attempt.sample and attempt.sample[4], json.loads(raw)

        def ask(**options):
            """The same for a check of the current stack that leaves no trace."""
            answer = check(["old", "first", "last"], **options)
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute("DELETE FROM landing_decisions WHERE rowid="
                           "(SELECT MAX(rowid) FROM landing_decisions)")
            return answer

        added = ("new.zz",)     # what stands in while no repair can
        self.assertEqual(ask()[0], added)
        check(["other", "first", "moved"], "fail", ["again.zz", "flaky.zz"])
        check(["last", "old", "unrelated"], "fail", ["costly.zz"])
        offered, forecast = ask()
        self.assertEqual(offered, ("again.zz",))
        self.assertEqual(forecast.pop("sample"),
                         {"files": [digest("again.zz")], "known_seconds": 2, "scope": "repair"})
        self.assertEqual((forecast["direct"], forecast["seconds"]["direct"]), ([digest("costly.zz")], 120))

        for options in (dict(commands=(NAMING, SUITE)), dict(commands=(SUITE,)),
                        dict(prices={"flaky.zz": 1, "costly.zz": 120})):
            with self.subTest(**options):
                offered, forecast = ask(**options)
                self.assertIsNone(offered)
                self.assertNotIn("sample", forecast)
                self.assertEqual(forecast["direct"], [digest("costly.zz")])
        self.assertEqual(ask(prices={**prices, "again.zz": 61})[0], added)
        for stop in (record.StopRequested, gitcall.Stopped):
            with (patch.object(verification_repair, "overlap", side_effect=stop("stop")),
                  self.assertRaises(stop)):
                check(["first", "last"])

        # A newer overlap supersedes the older one, whether it can offer anything or not.
        check(["last", "later"], "fail", ["again.zz", "costly.zz"])
        self.assertEqual(ask()[0], added)
        check(["last", "later"], "fail", ["again.zz"])
        self.assertEqual(ask()[0], ("again.zz",))
        check(["first", "later"])
        self.assertEqual(ask()[0], added)

        # Both failures fit individually. The split makes the nominally cheaper one cost more.
        affordable = {**prices, "costly.zz": 22.5}
        impact = {"related": ["near.zz"], "patterns": ["rule.zz"]}
        hint = digest("split")
        ordinary = ("costly.zz", "new.zz", "near.zz", "rule.zz")
        with (patch.object(verification_patterns, "impact", return_value=impact),
              patch.object(landing_history, "_split", return_value=(hint, {"again.zz": 33.3}))):
            check(["first", "red"], "fail", ["again.zz", "short.zz::case", "flaky.zz", "costly.zz"])
            self.assertEqual(check(["old", "other"], prices=affordable)[0], ordinary)
            for commands in ((NAMING, SUITE), (SUITE,)):
                self.assertEqual(ask(commands=commands, prices=affordable)[0], ordinary)
            missing = affordable.copy()
            del missing["again.zz"]
            self.assertEqual(ask(prices=missing)[0], ordinary)
            with patch.object(verification_repair, "overlap", wraps=verification_repair.overlap) as overlap:
                offered, forecast = check(["first", "last"], prices=affordable)
                overlap.assert_called_once()
            self.assertEqual(offered, ("costly.zz", "new.zz", "short.zz", "rule.zz"))
            self.assertEqual(forecast["sample"], {"files": sorted(map(digest, offered)),
                                                  "known_seconds": 30.2, "split_hint": hint})
            self.assertEqual(forecast["related60"], [digest("near.zz")])
            self.assertEqual(ask(prices=affordable)[0], ordinary)

    def test_priced_removal_keeps_only_a_proven_partial_alert(self):
        prices = {"gone.zz": 1, "edit.zz": 1, "shared.zz": 1, "slow.zz": 70, "fast.zz": 2,
                  "a.zz": 9, "b.zz": 9, "flake.zz": 0}
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n", **dict.fromkeys(prices, "x")})
        base = run.git(self.repo, "write-tree")
        state = {"waiting_on": {"line": "main"}}
        landing_history.hold("main", "first", base, (["first"], 1))
        with landing_history.check(self.root / "first", state, run.commit_identity(self.repo), "check",
                                   (["first"], 1), shadow=(base, base, (NAMING,))) as prior:
            prior.outcome, prior.marks = "fail", [1]
            red = ["shared.zz", "slow.zz", "b.zz", "a.zz", "fast.zz::case", "flake.zz"]
            prior.evidence = ([{"tests": red}], ["flake.zz"], [[1, 1]])
        (self.repo / "gone.zz").unlink()
        (self.repo / "edit.zz").write_text("edit")
        (self.repo / "new.zz").write_text("new")
        self.commit("remove an unrelated check")
        identity = run.commit_identity(self.repo)
        tree = identity["tree_sha"]
        (self.repo / "fast.zz").unlink()
        batch = ["first", "last"], 2
        hint = digest("split")
        with (patch.object(suite_times, "handed", return_value=json.dumps(prices)),
              patch.object(landing_history, "_split", return_value=(hint, {"shared.zz": 61, "fast.zz": 3})),
              patch.object(verification_patterns, "impact", side_effect=AssertionError),
              patch.object(verification_patterns, "_contents", side_effect=AssertionError)):
            added = ("new.zz",)
            for line, size, commands, offered in (
                    ("elsewhere", 2, (NAMING,), added), ("main", 1, (NAMING,), added),
                    ("main", 2, (NAMING + " ",), added), ("main", 2, (NAMING, SUITE), None),
                    ("main", 2, (SUITE,), None)):
                with self.subTest(line=line, size=size, commands=commands):
                    self.assertEqual(landing_history._forecast(
                        self.repo, base, tree, commands, stack=(line, (batch[0], size)),
                        with_names=True)[1], offered)
            with patch.object(verification_patterns, "MAX_OUTPUT", 2):
                _, chosen = landing_history._forecast(self.repo, base, tree, (NAMING,),
                                                      stack=("main", batch), with_names=True)
                self.assertEqual(chosen, ("fast.zz", "a.zz"))
            with landing_history.check(self.root / "last", state, identity, "check", batch,
                                       shadow=(base, tree, (NAMING,)), scratch=self.repo) as attempt:
                row, at, seal, raw = self.rows(
                    "SELECT rowid, started_at, verification_shadow, verification_forecast "
                    "FROM landing_decisions ORDER BY rowid DESC LIMIT 1")[0]
                names = ("fast.zz", "a.zz", "b.zz")
                self.assertEqual(attempt.sample, (row, at, seal, digest(raw), names))
                self.assertEqual(json.loads(raw), {
                    "v": 1, "limited": "removed",
                    "sample": {"scope": "partial", "files": sorted(map(digest, names)),
                               "known_seconds": 21, "split_hint": hint}})
                attempt.outcome, attempt.marks = "fail", [1]
                attempt.evidence = ([{"tests": ["fast.zz"]}], [], [[1]])
        columns = self.rows("PRAGMA table_info(landing_decisions)")
        self.assertNotIn("verification_comparison", {c[1] for c in columns})

    def test_priced_removal_requires_every_candidate_even_before_budgeting(self):
        (self.repo / "link.zz").symlink_to("keep.zz")
        (self.repo / "dir.zz").mkdir()
        self.advance(**{"dir.zz/test": "x", "gone.zz": "x", "keep.zz": "kept", "bad\u2028name": "x"})
        base = run.git(self.repo, "write-tree")
        (self.repo / "gone.zz").unlink()
        self.commit("remove a priced file")
        tree = run.git(self.repo, "write-tree")
        (self.repo / "gone.zz").write_text("restored outside the tree")
        prices = {"gone.zz": 70, "keep.zz": 1, "link.zz": 70, "dir.zz": 70, "bad\u2028name": 70, "*.zz": 70}

        def observe(*names, times=prices):
            with (patch.object(suite_times, "handed", return_value=json.dumps(times)),
                  patch.object(verification_repair, "overlap", return_value=tuple(map(digest, names)))):
                return landing_history._forecast(self.repo, base, tree, (NAMING,), with_names=True,
                                                 stack=("main", (["first"], 1)))

        self.assertEqual(observe("keep.zz")[1], ("keep.zz",))
        for bad in ("gone.zz", "link.zz", "dir.zz", "bad\u2028name", "*.zz", "unpriced.zz"):
            with self.subTest(bad=bad):
                self.assertEqual(observe("keep.zz", bad), (None, None))
        for extra in ({"invalid": -1}, {"keep.zz": 61}):
            self.assertEqual(observe("keep.zz", times={**prices, **extra}), (None, None))
        for refusal in (patch.object(verification_patterns, "MAX_BYTES", 3),
                        patch.object(verification_delta, "direct", return_value=None),
                        patch.object(landing_history, "_PAYLOAD_BYTES", 64)):
            with refusal:
                self.assertEqual(observe("keep.zz"), (None, None))
        for stop in (record.StopRequested, gitcall.Stopped):
            with (patch.object(verification_patterns, "_blob_sizes", side_effect=stop("stop")),
                  self.assertRaises(stop)):
                observe("keep.zz")
        blob = run.git(self.repo, "rev-parse", f"{tree}:keep.zz")
        (self.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.assertEqual(observe("keep.zz"), (None, None))

    def test_additions_stand_in_whole_when_no_other_sample_fits(self):
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n",
                        **dict.fromkeys(("gone.zz", "slow.zz", "a.zz", "b.zz"), "x")})
        base = run.git(self.repo, "write-tree")
        (self.repo / "slow.zz").write_text("edit")
        self.advance(**{"add.zz": "one", "extra.zz": "two", "other.uu": "doc"})
        over = run.commit_identity(self.repo)
        (self.repo / "gone.zz").unlink()
        self.commit("remove a priced file")
        removed = run.commit_identity(self.repo)
        (self.repo / "bad\u2028name.zz").write_text("three")
        self.commit("add a file no sample can name")
        unsafe = run.commit_identity(self.repo)
        batch, added = (["first", "last"], 2), ("add.zz", "extra.zz")
        prices = {"gone.zz": 1, "a.zz": 29, "b.zz": 31, "slow.zz": 95}     # typically 30, twice 60
        panel = {"files": sorted(map(digest, added)), "scope": "additions"}

        def observe(identity, *alerts, times=prices, commands=(NAMING,), stack=("main", batch)):
            with (patch.object(suite_times, "handed", return_value=json.dumps(times)),
                  patch.object(verification_repair, "overlap", return_value=tuple(map(digest, alerts)))):
                raw, names = landing_history._forecast(self.repo, base, identity["tree_sha"], commands,
                                                       with_names=True, stack=stack)
            return raw and json.loads(raw), names

        for identity in (over, removed):
            with self.subTest(removed=identity is removed):
                with (patch.object(suite_times, "handed", return_value=json.dumps(prices)),
                      landing_history.check(self.root / "last", {"waiting_on": {"line": "main"}}, identity,
                                            "check", batch, shadow=(base, identity["tree_sha"], (NAMING,)),
                                            scratch=self.repo) as attempt):
                    (row, at, seal, raw), = self.rows(
                        "SELECT rowid, started_at, verification_shadow, verification_forecast "
                        "FROM landing_decisions ORDER BY rowid DESC LIMIT 1")
                    self.assertEqual(attempt.sample, (row, at, seal, digest(raw), added))
                data = json.loads(raw)
                self.assertEqual(data.pop("sample"), panel)
                if identity is removed:
                    self.assertEqual(data, {"v": 1, "limited": "removed"})
                else:
                    self.assertEqual((data["direct"], data["unpriced"], data["seconds"]["direct"]),
                                     ([digest("slow.zz")], panel["files"], 95))
                    self.assertIn("related60", data)

                # A repair that fits wins; one that is too slow, or names an unpriced file, does not.
                self.assertEqual(observe(identity, "a.zz")[1], ("a.zz",))
                for alert in ("slow.zz", "add.zz"):
                    self.assertEqual(observe(identity, alert)[1], added)
                for options in (dict(times={**prices, "b.zz": 31.000001}), dict(times={**prices, "a.zz": -1}),
                                dict(commands=(NAMING, SUITE)), dict(commands=(SUITE,)), dict(stack=None),
                                dict(stack=("main", (["first"], 2)))):
                    with self.subTest(**options):
                        self.assertIsNone(observe(identity, **options)[1])
                for limit, offered in ((2, added), (1, None)):
                    with patch.object(verification_patterns, "MAX_OUTPUT", limit):
                        self.assertEqual(observe(identity)[1], offered)
                with patch.object(verification_patterns, "MAX_BYTES", 5):
                    self.assertEqual(observe(identity), (None, None))
        # The count alone can rule out the required files too.
        with patch.object(verification_patterns, "MAX_OUTPUT", 2):
            self.assertEqual(observe(over, times={**prices, "slow.zz": 40, "b.zz": 1})[1], added)
        self.assertEqual(observe(removed, "gone.zz")[1], added)
        self.assertEqual(observe(removed, "gone.zz", "a.zz")[1], added)
        for alerts in (("gone.zz", "missing.zz"), ("missing.zz", "gone.zz")):
            with self.subTest(alerts=alerts):
                self.assertEqual(observe(removed, *alerts, times={**prices, "missing.zz": 1}), (None, None))
        # All three additions fit at 18 seconds each, but one label spans two lines.
        self.assertEqual(observe(unsafe, times={**prices, "a.zz": 5}), (None, None))
        blob = run.git(self.repo, "rev-parse", f"{removed['tree_sha']}:add.zz")
        (self.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
        for identity in (over, removed):
            self.assertEqual(observe(identity), (None, None))

    def test_case_alerts_project_files_for_repair_and_keep_exact_evidence(self):
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n",
                        "repeat.zz": "w", "also.zz": "z", "flaky.zz": "y", "costly.zz": "x"})
        base = run.git(self.repo, "write-tree")
        (self.repo / "costly.zz").write_text("changed")
        self.commit("change costly")
        identity = run.commit_identity(self.repo)
        tree = identity["tree_sha"]
        state, shadow = {"waiting_on": {"line": "main"}}, (base, tree, (NAMING,))
        names = ["repeat.zz::test_x[p q]", "repeat.zz#other", "also.zz#check", "flaky.zz::late"]
        prices = json.dumps({"repeat.zz": 2, "also.zz": 3, "flaky.zz": 1, "costly.zz": 120})
        landing_history.hold("main", "last", tree, (["one", "last"], 2))

        def failed(which, *, flake=("flaky.zz::late",)):
            with landing_history.check(self.root / "first", state, identity, "check",
                                       (["one", "first"], 2), shadow=shadow) as attempt:
                attempt.outcome, attempt.marks = "fail", [1]
                attempt.evidence = ([{"tests": which}], list(flake), [[1, 1]])
            return self.rows("SELECT rowid, verification_alert FROM landing_decisions "
                             "ORDER BY rowid DESC LIMIT 1")[0]

        def sample():
            with (patch.object(suite_times, "handed", return_value=prices),
                  landing_history.check(self.root / "last", state, identity, "check",
                                        (["other", "one", "last"], 2), shadow=shadow,
                                        scratch=self.repo) as attempt):
                attempt.outcome, attempt.marks, attempt.evidence = "pass", [0], ([], [], [[0]])
                return attempt.sample

        row, raw = failed(names)
        self.assertNotIn(".zz", raw)
        data = json.loads(raw)
        self.assertEqual((data["v"], data["files"]), (2, {
            digest("repeat.zz::test_x[p q]"): digest("repeat.zz"),
            digest("repeat.zz#other"): digest("repeat.zz"),
            digest("also.zz#check"): digest("also.zz"),
            digest("flaky.zz::late"): digest("flaky.zz")}))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE landing_decisions SET through_check=after_check+1 WHERE rowid=?", (row,))
        ref = verification_result.reference(row)
        self.assertNotIn("files", ref)
        self.assertEqual((ref["labels"], ref["flaky"]), (sorted(map(digest, names)), [digest("flaky.zz::late")]))
        self.assertEqual(verification_repair.labels("main", "one", NAMING, landing_history.time.time()),
                         tuple(sorted(map(digest, names[:-1]))))
        offered = sample()
        self.assertEqual(set(offered[4]), {"repeat.zz", "also.zz"})
        (forecast,), = self.rows("SELECT verification_forecast FROM landing_decisions ORDER BY rowid DESC LIMIT 1")
        self.assertEqual(json.loads(forecast)["sample"],
                         {"files": sorted(map(digest, ("repeat.zz", "also.zz"))), "known_seconds": 5, "scope": "repair"})
        self.assertIsNone(sample())

        _, mixed = failed(["repeat.zz", "also.zz#check"], flake=())
        self.assertEqual(json.loads(mixed)["files"], {digest("also.zz#check"): digest("also.zz")})
        self.assertEqual(set(sample()[4]), {"repeat.zz", "also.zz"})

        _, unpriced = failed(names + ["unknown.zz::missing"])
        self.assertEqual(json.loads(unpriced)["v"], 2)
        self.assertIsNone(sample())

        for extra in ("../bad.zz#case", "repeat.zz::bad\ufffdcase", " ::case"):
            _, fallback = failed(names + [extra])
            parsed = json.loads(fallback)
            self.assertEqual((parsed["v"], "files" in parsed, parsed["labels"]),
                             (1, False, sorted(map(digest, names + [extra]))))
            self.assertIsNone(sample())
        bare = len(json.dumps({"v": 1, "labels": sorted(map(digest, names)),
                               "flaky": [digest("flaky.zz::late")], "attempts": [2]}, separators=(",", ":")))
        with patch.object(landing_history, "_PAYLOAD_BYTES", bare):
            _, tight = failed(names)
        self.assertEqual(json.loads(tight)["v"], 1)
        self.assertNotIn("files", json.loads(tight))
        self.assertIsNone(sample())

    def test_whole_check_offers_once_inside_its_turn_and_survives_launch_failure(self):
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n", "test_api.sh": "true"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        first = self.member("first", once=NAMING, **{"test_api.sh": "exit 0"})
        self.advance(**{"other.zz": "new"})
        tip = run.git(self.remote, "rev-parse", "main")
        events = []

        @contextmanager
        def claim(*args, **_kw):
            events.append("turn")
            yield
            events.append("released")

        def launch(*args):
            events.append(self.rows("SELECT rowid, started_at, verification_shadow, verification_forecast, "
                                    "head_sha, tree_sha, finished_at FROM landing_decisions"))
            raise RuntimeError("launch failed")

        def whole(*args, **kw):
            events.append("whole")
            return self.check(*args, **kw)

        with (patch.object(suite_times, "handed", return_value='{"test_api.sh":1}'),
              patch.object(gate, "gate_turn", side_effect=claim),
              patch.object(verification_trial, "dispatch", side_effect=launch) as offer,
              patch.object(gate, "run_done_when", side_effect=whole)):
            land.check_line(self.turn)
        turn, [(row, at, seal, raw, head, tree, end)], checked = events[:3]
        self.assertEqual((turn, end, checked), ("turn", None, "whole"))
        offer.assert_called_once_with(self.repo, "origin/main", tip, head, self.turn.name, tree,
                                      (row, at, seal, digest(raw), ("test_api.sh",)))
        self.assertEqual(self.checks[0][2]["checked"][3], head)
        self.assertEqual(self.wait(first)["land"], tree)

    def spawn_trial(self, argv, *, stdin, **_kw):
        self.assertEqual(os.fstat(stdin.fileno()).st_nlink, 0)
        self.channel = self.enterContext(os.fdopen(os.dup(stdin.fileno()), "rb"))
        self.proc = Mock()
        return self.proc

    def trial_status(self):
        self.channel.seek(0)
        with patch.object(sys, "argv", ["trial"]), patch.object(sys, "stdin") as stdin:
            stdin.buffer = self.channel
            return verification_trial._main()

    def launch_trial(self, *args):
        dirty = {"AK_HEAVY_TURN": "1", "AK_ONLY": "old", "GIT_DIR": "old", worker.RUN_MARKER: "old",
                 owner.MARK: "old", "PYTHONPATH": "old"}

        with patch.object(subprocess, "Popen", side_effect=self.spawn_trial) as launch:
            self.assertIsNone(verification_trial.dispatch(*args))
            launch.assert_not_called()
            self.enterContext(patch.dict(os.environ, AK_MAX_RUNS="1"))
            with patch.object(verification, "STATE_BYTES", 10):
                self.assertIsNone(verification_trial.dispatch(*args))
            launch.assert_not_called()
            with patch.dict(os.environ, dirty):
                verification_trial.dispatch(*args)
            launch.assert_called_once()
            (argv,), options = launch.call_args
            self.assertEqual(argv, [sys.executable, "-s", "-E", "-m", "agentkit.verification_trial"])
            self.assertFalse(dirty.keys() & options["env"].keys())
            self.assertEqual((options["cwd"], options["stdout"], options["stderr"],
                              options["close_fds"], options["start_new_session"]),
                             (config.REPO, subprocess.DEVNULL, subprocess.DEVNULL, True, True))
            launch.side_effect = OSError("fork")
            self.assertIsNone(verification_trial.dispatch(*args))
            for stop in (gitcall.Stopped, record.StopRequested):
                launch.side_effect = stop("stop")
                self.assertRaises(stop, verification_trial.dispatch, *args)

        for status in (None, 0, 1, -9, OSError("poll")):
            with patch.object(subprocess, "Popen") as launch:
                proc = launch.return_value
                proc.poll.side_effect = [status]
                later = verification_trial.dispatch(*args)
                proc.poll.assert_not_called()
                later()
                later()
                proc.poll.assert_called_once_with()
                proc.wait.assert_not_called()
                launch.assert_called_once()

    def open_trial(self):
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n", "café.zz": "old"})
        base = run.commit_identity(self.repo)
        (self.repo / "café.zz").write_text("new")
        self.commit("change test")
        identity = run.commit_identity(self.repo)
        head, tree = identity["head_sha"], identity["tree_sha"]
        shadow = base["tree_sha"], tree, (NAMING,)
        target, line = "origin/release", self.turn.name
        state = {"waiting_on": {"line": line}}
        check = self.enterContext(ExitStack())
        with patch.object(suite_times, "handed", return_value='{"café.zz":1}'):
            attempt = check.enter_context(landing_history.check(
                self.root / "first", state, identity, "check", None, shadow=shadow, scratch=self.repo))
        names = list(attempt.sample[-1])
        result = verification_result.selected(names, names, names, [], [], 1, False)
        reply = dict(result, rules=verification_history.subject(self.repo, head)[1], commit=head, tree=tree,
                     command_sha256=json.loads(attempt.sample[2])["commands"], seconds=1,
                     box_cpu_seconds=None, peak_mb=None)
        args = self.repo, target, base["head_sha"], head, line, tree, attempt.sample
        return args, reply, attempt, check

    def test_detached_trial_rechecks_the_decision_before_spending_a_spare_turn(self):
        args, reply, attempt, check = self.open_trial()
        self.launch_trial(*args)

        env = {"AK_HEAVY_TURN": "1"}

        def selected(repo, commit, upstream, turn, names):
            attempt.outcome, attempt.marks = "pass", [0]
            check.close()
            return reply

        with (patch.object(owner, "mark") as mark, patch.object(gate, "spare_turn") as spare,
              patch.object(verification_worker, "selected", side_effect=selected) as worker_check,
              closing(sqlite3.connect(history.path(), isolation_level=None)) as db):
            with patch.object(verification, "STATE_BYTES", 10):
                self.trial_status()
                self.assertEqual(self.channel.tell(), 11)
            with patch.object(machines, "work", return_value=["turns"]):
                self.trial_status()
            db.execute("UPDATE landing_decisions SET decision='probe'")
            self.assertFalse(self.trial_status())
            db.execute("UPDATE landing_decisions SET decision='check'")
            spare.assert_not_called()
            spare.return_value = nullcontext(None)
            self.assertGreater(self.trial_status(), 1)
            spare.assert_called_once_with(self.repo, None, NAMING)
            worker_check.assert_not_called()
            spare.return_value = nullcontext(env)
            with patch.object(verification_worker, "selected", return_value=None) as declined:
                self.assertFalse(self.trial_status())
                declined.assert_called_once()
            self.assertFalse(self.trial_status())
            self.trial_status()  # Already closed.
            self.assertEqual(spare.call_count, 3)
            mark.assert_called_with("default check")
            worker_check.assert_called_once_with(self.repo, reply["commit"], "origin/release", env, ["café.zz"])
        (outcome, raw), = self.rows("SELECT outcome, verification_trial FROM landing_decisions")
        self.assertEqual(outcome, "pass")
        self.assertTrue(json.loads(raw)["late"])
        self.assertEqual(json.loads(raw)["result"]["outcome"], "fail")

    def test_only_a_declined_spare_turn_offers_one_helper_while_still_open(self):
        args, reply, _, _ = self.open_trial()
        repo, target, base, head, _, _, sample = args
        with (patch.dict(os.environ, AK_MAX_RUNS="1"), patch.object(owner, "mark"),
              patch.object(gate, "spare_turn", return_value=nullcontext(None)) as spare,
              patch.object(verification_worker, "selected") as local,
              patch.object(verification_worker, "selected_away") as remote):
            with patch.object(subprocess, "Popen", side_effect=self.spawn_trial):
                later = verification_trial.dispatch(*args)
                proc = self.proc
            code = self.trial_status()
            with patch.object(subprocess, "Popen") as launch:
                denied = verification_trial.dispatch(*args)
                launch.return_value.poll.return_value = code
                with patch.object(machines, "work", return_value=["turns"]):
                    denied()
                denied()
                launch.assert_called_once()
            proc.poll.return_value = code
            with patch.object(subprocess, "Popen", side_effect=self.spawn_trial) as launch:
                later()
                later()
                launch.assert_called_once()
            proc.poll.assert_called_once_with()
            with patch.object(machines, "work", return_value=["turns"]):
                self.trial_status()
            with closing(sqlite3.connect(history.path(), isolation_level=None)) as db:
                db.execute("UPDATE landing_decisions SET outcome='pass'")
                self.trial_status()
                db.execute("UPDATE landing_decisions SET outcome=NULL")
            remote.assert_not_called()
            remote.side_effect = [reply, dict(reply, place="helper")]
            self.trial_status()
            remote.assert_called_once_with(repo, base, head, target, list(sample[-1]))
            self.trial_status()
            self.trial_status()
            self.assertEqual(remote.call_count, 2)
            spare.assert_called_once_with(repo, None, NAMING)
            local.assert_not_called()
        (outcome, raw), = self.rows("SELECT outcome, verification_trial FROM landing_decisions")
        self.assertIsNone(outcome)
        self.assertEqual(json.loads(raw)["result"], dict(reply, place="helper"))

    def test_sample_requires_the_original_open_check_after_triggers(self):
        base = run.git(self.repo, "write-tree")
        (self.repo / "one.zz").write_text("new")
        self.commit("add one test")
        identity = run.commit_identity(self.repo)
        shadow = base, identity["tree_sha"], (SUITE,)
        state = {"waiting_on": {"line": "release/\U0001f680"}}
        # SQLite can decode this malformed surrogate pair to the same character.
        rewritten = "release/\udc3d\ude80".encode("utf-16le", "surrogatepass")

        def check(offered):
            with (patch.object(suite_times, "handed", return_value='{"one.zz":1}'),
                  landing_history.check(self.root / "first", state, identity, "check", None,
                                        collect=True, shadow=shadow, scratch=self.repo) as attempt):
                if offered:
                    (row, start, seal, raw), = self.rows(
                        "SELECT rowid, started_at, verification_shadow, verification_forecast "
                        "FROM landing_decisions WHERE finished_at IS NULL")
                    self.assertEqual(attempt.sample, (row, start, seal, digest(raw), ("one.zz",)))
                else:
                    self.assertIsNone(attempt.sample)
                attempt.outcome, attempt.marks = "pass", [0]
                attempt.evidence = ([], ["one.zz"], [[0]])
                attempt.maintenance = {"pieces": 2}

        self.enterContext(patch.object(history, "path", return_value=self.root / "utf16.db"))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("PRAGMA encoding='utf-16le'")
            db.execute(landing_history.SCHEMA.replace("decision TEXT", "decision TEXT COLLATE NOCASE")
                       .replace("line TEXT", "line TEXT COLLATE RTRIM"))
            history.start_run("first", repo=self.repo)
            for column in ("verification_shadow", "verification_forecast"):
                db.execute(f"ALTER TABLE landing_decisions ADD COLUMN {column} TEXT COLLATE RTRIM")
            check(True)
            db.execute("CREATE TRIGGER expire AFTER UPDATE OF verification_forecast ON landing_decisions "
                       "BEGIN UPDATE landing_decisions SET verification_forecast=NULL "
                       "WHERE rowid<NEW.rowid; END")
            check(True)
            db.execute("DROP TRIGGER expire")

            def rewrite(event, change):
                db.execute(f"CREATE TRIGGER rewrite AFTER {event} ON landing_decisions "
                           f"BEGIN UPDATE landing_decisions SET {change} WHERE rowid=NEW.rowid; END")
                try:
                    check(False)
                finally:
                    db.execute("DROP TRIGGER rewrite")

            # Existing writes still accept these changes under the columns' collations.
            for event, change in (
                    ("INSERT", "decision=upper(decision)"),
                    ("UPDATE OF verification_shadow", "verification_shadow=verification_shadow||' '")):
                with self.subTest(event=event):
                    rewrite(event, change)
                    self.assertEqual(self.rows(
                        "SELECT verification_shadow IS NOT NULL, verification_forecast IS NOT NULL, "
                        "verification_alert IS NOT NULL, verification_comparison IS NOT NULL, "
                        "maintenance IS NOT NULL FROM landing_decisions ORDER BY rowid DESC LIMIT 1"),
                        [(1, 1, 1, 1, 1)])
            for change in ("verification_forecast=verification_forecast||' '",
                           "verification_shadow=verification_shadow||' '", "run_id='last'",
                           f"line=CAST(X'{rewritten.hex()}' AS TEXT)",
                           "started_at=0", "after_check=after_check+1", "through_check=after_check",
                           "outcome='pass'", "finished_at=started_at"):
                with self.subTest(change=change):
                    rewrite("UPDATE OF verification_forecast", change)
            db.execute("CREATE TRIGGER ignore BEFORE UPDATE OF verification_forecast ON landing_decisions "
                       "BEGIN SELECT RAISE(IGNORE); END")
            check(False)
        self.assertEqual(self.rows("SELECT DISTINCT outcome FROM landing_decisions"), [("pass",)])

    def test_comparison_groups_flaky_cases_by_file_and_keeps_misses(self):
        self.member("first", **{"old.zz": "x", "café.zz": "needle"})
        names = ["old.zz::one", "old.zz::two", "café.zz#part", "other.zz::test", "ref.zz#block"]
        suite = 'printf "%s\\n" ' + " ".join(names) + ' >>"$AK_FLAKY"'
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n", "ref.zz": "needle('*.zz')"})
        prices = '{"old.zz":2,"ref.zz":12,"base.txt":1,"tip.txt":1}'
        with patch.object(suite_times, "handed", return_value=prices):
            land.check_line(self.turn)
        (raw, alert, comparison), = self.rows("SELECT verification_forecast, verification_alert, "
                                             "verification_comparison FROM landing_decisions")
        self.assertEqual(json.loads(alert)["flaky"], sorted(map(digest, names)))
        self.assertEqual(json.loads(comparison), {
            "v": 1, "forecast": digest(raw), "alert": digest(alert), "labels": {},
            "flaky": {digest("old.zz"): ["direct"], digest("café.zz"): ["unpriced"],
                      digest("other.zz"): [], digest("ref.zz"): ["patterns", "related30", "related60"]}})

    def test_comparison_requires_both_original_payloads_and_cannot_undo_the_alert(self):
        identity = run.commit_identity(self.repo)
        tree = identity["tree_sha"]
        state = {"waiting_on": {"line": "main"}}

        def check(names, flake="a#left\tright"):
            with (patch.object(suite_times, "handed", return_value='{"base.txt":1}'),
                  landing_history.check(self.root / "first", state, identity, "check", None,
                                        shadow=(tree, tree, (SUITE,)), scratch=self.repo) as attempt):
                attempt.outcome, attempt.marks = "fail", [1]
                attempt.evidence = ([{"tests": names}], [flake], [[1, 0, 1]])
            return self.rows("SELECT verification_alert, verification_comparison FROM landing_decisions "
                             "ORDER BY rowid DESC LIMIT 1")[0]

        names = ["a::one", "a#two", "b::three [left\tright]"]
        alert, raw = check(names)
        self.assertEqual(json.loads(raw)["labels"], {digest("a"): [], digest("b"): []})
        self.assertEqual(json.loads(raw)["flaky"], {digest("a"): []})
        bad = "a::bad\ufffdname"
        original, comparison = check(names, bad)
        self.assertEqual(json.loads(original)["flaky"], [digest(bad)])
        self.assertIsNone(comparison)
        # 950 digests fit in an alert but even empty group lists take the comparison past 64 KiB.
        for invalid in (["a", "../bad::case"], ["a", bad], ["bad\tfile#case"], list(map(str, range(950)))):
            original, comparison = check(invalid)
            self.assertEqual(json.loads(original)["labels"], sorted(map(digest, invalid)))
            self.assertIsNone(comparison)
        with closing(sqlite3.connect(history.path())) as db:
            for column in ("verification_forecast", "verification_alert"):
                db.execute("CREATE TRIGGER changed AFTER UPDATE OF verification_alert ON landing_decisions "
                           f"BEGIN UPDATE landing_decisions SET {column}={column}||' ' "
                           "WHERE rowid=NEW.rowid; END")
                expected = alert + " " if column == "verification_alert" else alert
                self.assertEqual(check(names), (expected, None))
                db.execute("DROP TRIGGER changed")
            db.execute("CREATE TRIGGER full BEFORE UPDATE OF verification_comparison ON landing_decisions "
                       "BEGIN SELECT RAISE(ROLLBACK, 'full'); END")
            self.assertEqual(check(names), (alert, None))

    def test_a_failed_forecast_leaves_the_whole_check_and_its_evidence_intact(self):
        first = self.member("first")
        self.advance()
        with (patch.object(suite_times, "handed", return_value='{"work.txt":1}'),
              patch.object(verification_patterns, "impact", side_effect=RuntimeError) as analyze):
            land.check_line(self.turn)
        analyze.assert_called_once()
        self.assertIn("land", self.wait(first))
        self.assertEqual([cmds for cmds, *_ in self.checks], [[ONCE, SUITE]])
        self.assertEqual(self.rows("SELECT outcome, verification_shadow IS NOT NULL, "
                                   "verification_alert IS NOT NULL FROM landing_decisions"), [("pass", 1, 1)])
        columns = self.rows("PRAGMA table_info(landing_decisions)")
        self.assertNotIn("verification_forecast", {col[1] for col in columns})

    def test_grouped_stack_with_changed_suite_and_excused_suppression(self):
        changed = "test -f a.txt && test -f b.txt"
        once_a, once_b = "test -f a.txt", "test -f b.txt"
        first = self.member("first", once=once_a,
                            **{"a.txt": "a\n", "AGENTS.md": f"---\ntests: {changed}\n---\n"})
        last = self.member("last", joined=2, once=once_b, **{"b.txt": "b\n"})
        self.advance()
        target_tree = run.git(self.remote, "rev-parse", "main^{tree}")
        member_base = run.git(self.repo, "rev-parse", f"{self.base}^{{tree}}")
        self.assertNotEqual(target_tree, member_base)
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        tree = self.wait(last)["land"]
        self.assertEqual(self.wait(first)["tested"], tree)
        (run_id, members, size, raw), = self.rows(
            "SELECT run_id, members, batch_size, verification_shadow FROM landing_decisions")
        self.assertEqual((run_id, json.loads(members), size), ("last", ["first", "last"], 2))
        digest = hashlib.sha256(
            json.dumps([once_a, changed, once_b, SUITE], separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(raw, json.dumps(
            {"v": 1, "base": target_tree, "tree": tree, "commands": digest}, separators=(",", ":")))
        for text in (once_a, once_b, changed, SUITE):
            self.assertNotIn(text, raw)
        # Excused failures and mismatched candidate trees suppress the extra observation.
        state = record.read_state(first)
        scratch = self.root / "excused"
        run.git(self.root, "clone", str(self.repo), str(scratch))
        run.git(scratch, "checkout", state["branch"])
        own_tree = run.git(scratch, "rev-parse", "HEAD^{tree}")
        land._check_tree(first, state, scratch, own_tree, (SUITE,), lambda _: None, SUITE,
                         over=("test_api.sh",), target_tree=target_tree)
        land._check_tree(first, state, scratch, "a" * 40, (SUITE,), lambda _: None, SUITE,
                         target_tree=target_tree)
        # Lazy generators are never consumed under the history lock: they run without deadlocking.
        missing = "test -f required.txt"
        def planned():
            history.start_run("plan-run", repo="acme")
            yield missing
        verdict = land._check_tree(first, state, scratch, own_tree, planned(),
                                   lambda _: None, None, target_tree=target_tree)
        self.assertIn("fix", verdict)
        self.assertEqual(self.checks[-1][0], [missing])
        # Stopping or failing mid-generator must keep the start row without running commands.
        before_checks = len(self.checks)
        for exc_cls in (record.StopRequested, RuntimeError):
            for opts in ({}, {"target_tree": target_tree}):
                def broken(cls=exc_cls):
                    yield "test -f work.txt"
                    raise cls("stopped mid-checks")
                with self.assertRaises(exc_cls):
                    land._check_tree(first, state, scratch, own_tree, broken(), lambda _: None, None, **opts)
        self.assertEqual(len(self.checks), before_checks)
        self.assertEqual(
            self.rows("SELECT outcome, verification_shadow FROM landing_decisions ORDER BY rowid")[1:],
            [("pass", None), ("pass", None), ("fail", None), *((None, None),) * 4])

    def test_oversized_change_keeps_bounded_direct_sample_without_reading_blobs(self):
        (self.repo / "link.case").symlink_to("existing.case")
        (self.repo / "dir.case").mkdir()
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n", "dir.case/x": "d",
                        "existing.case": "x", "other.case": "x" * 20, "again.case": "y"})
        base = run.git(self.repo, "write-tree")
        (self.repo / "existing.case").write_text("update")
        (self.repo / "new.case").write_text("new")
        self.commit("oversized change")
        identity = run.commit_identity(self.repo)
        tree = identity["tree_sha"]
        prices = {"existing.case": 1, "other.case": 2, "again.case": 3}

        def observe(extra=None, *, stack=None, split=None):
            raw = json.dumps(prices if extra is None else {**prices, **extra})
            with (patch.object(suite_times, "handed", return_value=raw),
                  patch.object(landing_history, "_split", return_value=split)):
                return landing_history._forecast(self.repo, base, tree, (NAMING,),
                                                 with_names=True, stack=stack)

        normal = json.loads(observe()[0])
        self.assertNotIn("limited", normal)
        self.assertNotIn("scope", normal["sample"])

        with (patch.object(verification_patterns, "MAX_CHANGE_BYTES", 1),
              patch.object(verification_patterns, "_contents", side_effect=AssertionError)):
            # Default impact contract stays None; opting in signals only change-bytes and preserves stops.
            self.assertIsNone(verification_patterns.impact(
                self.repo, base, tree, prices, ["existing.case", "new.case"], require_files=True))
            for stop in (record.StopRequested, gitcall.Stopped):
                with (patch.object(verification_patterns, "_blob_sizes", side_effect=stop("stop")),
                      self.assertRaises(stop)):
                    verification_patterns.impact(
                        self.repo, base, tree, prices, ["existing.case", "new.case"],
                        require_files=True, allow_change_limit=True)

            # A valid sealed check binds the direct sample and attributes alerts only to computed groups.
            state = {"waiting_on": {"line": "main"}}
            with (patch.object(suite_times, "handed", return_value=json.dumps(prices)),
                  landing_history.check(self.root / "last", state, identity, "check",
                                        (["first", "last"], 2), shadow=(base, tree, (NAMING,)),
                                        scratch=self.repo) as attempt):
                (row, at, seal, raw), = self.rows(
                    "SELECT rowid, started_at, verification_shadow, verification_forecast "
                    "FROM landing_decisions ORDER BY rowid DESC LIMIT 1")
                self.assertEqual(attempt.sample, (row, at, seal, digest(raw), ("existing.case", "new.case")))
                attempt.outcome, attempt.marks = "fail", [1]
                attempt.evidence = ([{"tests": ["existing.case", "new.case", "other.case"]}], [], [[1]])
            data = json.loads(raw)
            self.assertIsInstance(data.pop("elapsed"), float)
            self.assertEqual(data, {
                "v": 1, "limited": "change-bytes",
                "direct": [digest("existing.case")], "unpriced": [digest("new.case")],
                "seconds": {"direct": 1},
                "sample": {"files": sorted(map(digest, ("existing.case", "new.case"))),
                           "known_seconds": 1, "scope": "direct"}})
            (comparison,), = self.rows("SELECT verification_comparison FROM landing_decisions")
            self.assertEqual(json.loads(comparison)["labels"], {
                digest("existing.case"): ["direct"], digest("new.case"): ["unpriced"],
                digest("other.case"): []})

            # Split cost applies to the direct sample; oversize direct sets never truncate and keep repair.
            hint = "h" * 64
            split_raw, split_names = observe(split=(hint, {"existing.case": 15.0}))
            self.assertEqual(split_names, ("existing.case", "new.case"))
            self.assertEqual(json.loads(split_raw)["sample"], {
                "files": sorted(map(digest, split_names)), "known_seconds": 15,
                "split_hint": hint, "scope": "direct"})
            self.assertEqual(json.loads(split_raw)["seconds"], {"direct": 1})

            for cap_patch in (patch.object(verification_patterns, "MAX_OUTPUT", 1),
                              patch.object(landing_history, "_split", return_value=(hint, {"existing.case": 61.0}))):
                with cap_patch, patch.object(suite_times, "handed", return_value=json.dumps(prices)):
                    capped_raw, capped_names = landing_history._forecast(
                        self.repo, base, tree, (NAMING,), with_names=True)
                self.assertIsNone(capped_names)
                capped = json.loads(capped_raw)
                self.assertEqual((capped["limited"], capped["direct"], capped["unpriced"]),
                                 ("change-bytes", [digest("existing.case")], [digest("new.case")]))
                self.assertNotIn("sample", capped)

            with patch.object(verification_repair, "overlap", return_value=(digest("again.case"),)):
                rep_raw, rep_names = observe(
                    {"existing.case": 120}, stack=("main", (["first", "last"], 2)))
            self.assertEqual(rep_names, ("again.case",))
            self.assertEqual(json.loads(rep_raw)["sample"], {
                "files": [digest("again.case")], "known_seconds": 3, "scope": "repair"})

            # Stale/non-regular timings, blob-size failures on either pass, and other limits stay None.
            for bad in ("missing.case", "link.case", "dir.case"):
                with self.subTest(stale=bad):
                    self.assertEqual(observe({bad: 4}), (None, None))
            with patch.object(verification_patterns, "_blob_sizes", return_value=None):
                self.assertEqual(observe(), (None, None))
            real_sizes = verification_patterns._blob_sizes
            seen = []
            def fail_second(git, oids):
                seen.append(len(oids))
                return None if len(seen) == 2 else real_sizes(git, oids)
            with patch.object(verification_patterns, "_blob_sizes", side_effect=fail_second):
                self.assertEqual(observe(), (None, None))
            self.assertEqual(len(seen), 2)
            with patch.object(verification_patterns, "MAX_BYTES", 15):
                self.assertEqual(observe(), (None, None))
            with patch.object(verification_patterns, "impact", return_value={"limited": "other"}):
                self.assertEqual(observe(), (None, None))

    def test_unwritable_history_cannot_stop_a_check(self):
        member = self.member("first")
        self.advance()
        with patch.object(history, "path", return_value=history.path().parent):
            land.check_line(self.turn)
        self.assertIn("land", self.wait(member))

    def busy(self):
        enter = self.stack.enter_context
        enter(patch.dict(os.environ, AK_MAX_RUNS="1", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z"))
        now = enter(patch.object(land.time, "time", return_value=100))
        enter(patch.object(gate, "green_seconds", return_value=600))
        self.fits = enter(patch.object(gate, "fits_whole", return_value=False))
        enter(patch.object(land, "_idle_mean", return_value=None))
        scratch = enter(patch.object(land, "_scratch", wraps=land._scratch))

        def ask():
            before = scratch.call_count
            land.check_line(self.turn)
            now.return_value += 20
            return scratch.call_count - before
        return ask

    def busy_pair(self):
        first = self.member("first", **{"a.txt": "a"})
        last = self.member("last", joined=2, **{"b.txt": "b"})
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n", "test_api.sh": 'echo "PASS  test_api.sh (5.0s)"\n'})
        ask = self.busy()
        self.assertEqual((ask(), ask()), (2, 0))
        return first, last, ask

    def test_unchanged_hold_rechecks_without_scratch_and_releases_fresh(self):
        (config.ENV / "acme.env").write_text("SECRET_TOKEN=s3cr3t\n")
        first, last, ask = self.busy_pair()
        self.assertEqual((ask(), self.fits.call_count), (0, 3))
        self.assertEqual(self.rows("SELECT decision, started_at, finished_at FROM landing_decisions"), [("hold", 100, 140)])
        self.assertEqual(self.rows("SELECT * FROM checks"), [])
        kept = land.passes(self.turn)
        hint = kept["held_stack"]
        self.assertEqual(set(hint), {"digest", "trees"})
        self.assertEqual({k: v["since"] for k, v in kept.pop("suite_hold")["members"].items()}, {"first": 100, "last": 100})
        self.assertFalse(any(h in self.turn.with_suffix(".passes").read_text() for h in (NAMING, ONCE, "s3cr3t")))
        land._keep_passes(self.turn, kept)
        self.assertEqual(ask(), 0)
        stale = run.git(self.repo, "rev-parse", "main^{tree}")
        malformed = dict(hint, trees=["x" * len(stale), hint["trees"][1]])
        self.assertIsNone(land._held_stack(malformed))
        self.assertIsNone(land._held_stack(dict(hint, digest="x" * 64)))
        for bad in ("bad", {"digest": "x", "trees": []}, malformed, dict(hint, trees=[stale, stale]),
                    dict(hint, trees=[stale, hint["trees"][1]])):
            land._keep_passes(self.turn, dict(land.passes(self.turn), held_stack=bad))
            self.assertEqual(ask(), 2)
        capped = gitcall.run_capped

        def timeout(cmd, *args, **kw):
            if "pack-objects" in cmd:
                raise subprocess.TimeoutExpired(cmd, 1)
            return capped(cmd, *args, **kw)

        self.fits.return_value = True
        with patch.object(gitcall, "run_capped", timeout):
            self.assertGreaterEqual(ask(), 2)
        self.assertTrue(self.rows("SELECT * FROM checks") and "held_stack" not in land.passes(self.turn)
                        and "land" in self.wait(first) and "land" in self.wait(last))

    def test_changed_inputs_and_a_cached_pass_rebuild_the_held_stack(self):
        first, last, ask = self.busy_pair()
        self.advance(**{"tip.txt": "next\n", "new.txt": "held\n"})
        self.assertEqual((ask(), ask()), (2, 0))
        extra = self.member("extra", joined=3, **{"third.txt": "three"})
        self.assertEqual((ask(), ask()), (3, 0))
        task = last / "task.md"
        task.write_text(task.read_text().replace("  # once", " && test -f new.txt  # once"))
        self.assertEqual((ask(), ask()), (3, 0))
        run.git(self.repo, "branch", "-f", "ak/first", "main")
        self.assertEqual((ask(), ask()), (3, 0))
        self.repo.rename(backup := self.root / "repo-backup")
        shutil.copytree(backup, self.repo)
        self.assertEqual((ask(), ask()), (3, 0))
        head = record.read_state(extra)["review"]["head_sha"]
        run.git(self.repo, "branch", "-D", "ak/extra")
        self.assertEqual((ask(), ask()), (3, 0))
        (self.repo / ".git/objects" / head[:2] / head[2:]).unlink()
        self.assertEqual(ask(), 2)
        shutil.rmtree(extra)
        self.base = run.git(self.repo, "rev-parse", "main")
        redecl = self.member("redecl", joined=4, **{"AGENTS.md": f"---\ntests: {SUITE} && true\n---\n"})
        self.assertEqual((ask(), ask(), "held_stack" in land.passes(self.turn)), (3, 3, False))
        shutil.rmtree(redecl)
        self.assertEqual((ask(), ask()), (2, 0))
        trees = land.passes(self.turn)["held_stack"]["trees"]
        land.note(self.turn, trees, first.name, checks=[ONCE, ONCE + " && test -f new.txt", NAMING], tested=trees[-1])
        self.assertEqual((ask(), self.wait(first)["tested"], self.wait(last)["land"], self.checks), (2, trees[-1], trees[-1], []))

    def test_a_held_stack_still_needs_every_replayed_object_and_the_same_merge_inputs(self):
        for case in ("attributes", "settings", "global", "midpass", "linked", "driver", "hook",
                     "parent", "blob", "truncated", "intermediate", "shallow", "loop"):
            with self.subTest(case=case), ExitStack() as stack:
                t = LandingObservations()
                stack.callback(t.doCleanups)
                t.setUp()
                ask = t.busy()
                if case == "loop":
                    d = t.member("first")
                    t.advance()
                    run.git(t.repo, "worktree", "add", str(wt := t.root / "mwt"), "ak/first")
                    with record.record(d) as state:
                        state["worktree"] = str(wt)
                    self.assertEqual((ask(), ask()), (1, 0))
                    wt.rename(t.root / "prev")
                    wt.symlink_to(wt.name)
                    t.fits.return_value = True
                    ask()
                    self.assertIn("land", t.wait(d))
                elif case in ("parent", "blob", "truncated", "intermediate", "shallow"):
                    d = t.member("first", method="merge" if case == "shallow" else "squash", **{"code.py": "a\n" * 4096})
                    run.git(t.repo, "checkout", "ak/first")
                    (t.repo / "code.py").write_text("print(42)\n" * 4096)
                    t.commit("review head")
                    with record.record(d) as s:
                        s["review"].update(run.commit_identity(t.repo), passed_head_sha=run.git(t.repo, "rev-parse", "HEAD"))
                    t.advance()
                    self.assertEqual((ask(), ask()), (1, 0))
                    if case == "shallow":
                        run.git(t.repo, "fetch", "--depth=1", "origin", "main")
                    else:
                        ref = {"parent": "^", "intermediate": "^:code.py"}.get(case, ":code.py")
                        oid = run.git(t.repo, "rev-parse", "ak/first" + ref)
                        obj = t.repo / ".git/objects" / oid[:2] / oid[2:]
                        if case in ("truncated", "intermediate"):
                            obj.chmod(0o600)
                            obj.write_bytes(obj.read_bytes()[:obj.stat().st_size // 2])
                        else:
                            obj.unlink()
                    ask()
                    self.assertIn("fix", t.wait(d))
                else:
                    d = t.member("first", **{"base.txt": "member\n"})
                    t.advance(**({} if case == "hook" else {"base.txt": "target\n"}))
                    attrs = (t.repo / ".git/info/attributes") if case in ("midpass", "driver") else (t.root / "attributes")
                    prefix = "GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=core.attributesFile\nGIT_CONFIG_VALUE_0="
                    path = {"settings": config.ENV / "acme.env", "global": t.root / "global",
                            "linked": t.root / "linked.cfg", "driver": t.root / "m.sh"}.get(case, attrs)
                    if case == "driver":
                        attrs.write_text("base.txt merge=custom\n")
                        path.write_text('git merge-file --union "$@"\n')
                        run.git(t.repo, "config", "merge.custom.driver", f"sh {path} %A %O %B")
                    elif case != "hook":
                        attrs.write_text("base.txt merge=union\n")
                        if case == "settings":
                            path.write_text(prefix + str(attrs) + "\n")
                        elif case in ("global", "linked"):
                            path.write_text(f"[core]\n attributesFile = {attrs}\n")
                            if case == "global":
                                stack.enter_context(patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(path)))
                            else:
                                run.git(t.repo, "config", "includeIf.gitdir:**/worktrees/**.path", str(path))
                        elif case == "attributes":
                            run.git(t.repo, "config", "core.attributesFile", str(path))
                    if case == "midpass":
                        t.fits.side_effect = lambda *_: (attrs.unlink(), False)[1]
                    ask()
                    self.assertIn("suite_hold", land.passes(t.turn))
                    if case == "midpass":
                        self.assertNotIn("held_stack", land.passes(t.turn))
                    elif case == "hook":
                        (hook := t.repo / ".git/hooks/pre-rebase").write_text("#!/bin/sh\nexit 1\n")
                        hook.chmod(0o755)
                    else:
                        path.write_text({"settings": prefix + os.devnull + "\n", "driver": 'git merge-file "$@"\n'}.get(case, ""))
                    ask()
                    self.assertTrue(t.wait(d).get("fix", {}).get("conflict"))


if __name__ == "__main__":
    unittest.main()
