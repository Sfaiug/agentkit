"""Files a line's latest passing full checks kept timing as costly, unchanged, tree after tree."""

from contextlib import closing
from itertools import count
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import batch_replay, delivery_latency, history, landing_history, suite_maintenance

REPO, CMD = "abc123ffe456", "python3 tests/landing.py"
SUITE = hashlib.sha256(CMD.encode()).hexdigest()
T1, T2, T3, T4, A, B, C, D = (digit * 40 for digit in "1234abcd")
UNICODE = "tests/café/λ_slow.py"
COLUMN = "ALTER TABLE landing_decisions ADD COLUMN maintenance TEXT"


def head(tree):
    return "f" + tree[1:]


def slow(files, **parts):
    """A stored report timing `files`, {path: (blob, seconds)}, with `parts` replacing the rest."""
    return json.dumps({"repository_id": REPO, "suite": SUITE, "total": 200.0, "pieces": 3,
                       "files": [[path, *timed] for path, timed in files.items()], **parts},
                      ensure_ascii=False)


def named(cursor, row):
    """A caller's row factory, which spend's own reads must not depend on."""
    return dict(zip((column[0] for column in cursor.description), row))


def seen(rowid, tree, seconds):
    return rowid, tree, seconds, 200.0, 3


class SlowEvidence(Sandbox):
    def setUp(self):
        super().setUp()
        self.ledgers, self.at = count(), 0
        self.ledger()

    def ledger(self, ddl=(landing_history.SCHEMA, COLUMN), encoding="UTF-8"):
        """Start a fresh history snapshot, by default one whose checks can hold a report."""
        self.path = self.root / f"ledger{next(self.ledgers)}.db"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f"PRAGMA encoding='{encoding}'")
            for sql in ddl:
                db.execute(sql)

    def add(self, tree, report, **row):
        """A passing full check of `tree` on main, finishing after every earlier one."""
        self.at += 10
        row = {"line": "main", "tree_sha": tree, "head_sha": head(tree), "decision": "check",
               "outcome": "pass", "started_at": self.at - 5, "finished_at": self.at,
               "after_check": 0, "through_check": 3, "maintenance": report, **row}
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(f"INSERT INTO landing_decisions ({', '.join(row)}) "
                              f"VALUES ({', '.join('?' * len(row))})", tuple(row.values())).lastrowid

    def drop(self, rowid):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM landing_decisions WHERE rowid=?", (rowid,))

    def read(self, line="main", repository=REPO, command=CMD, since=0, until=10**6, *, path=None,
             text=str):
        """spend on a read-only connection that lets it read only landing_decisions, and whose own
        factories it must leave as they were."""
        with closing(sqlite3.connect(f"{(path or self.path).as_uri()}?mode=ro", uri=True)) as db:
            db.set_authorizer(lambda action, table, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ
                              and table != "landing_decisions" else sqlite3.SQLITE_OK)
            db.row_factory, db.text_factory = named, text
            found = landing_history.spend(db, line, repository, command, since, until)
            self.assertEqual((db.row_factory, db.text_factory), (named, text))
        return found

    def test_two_real_passing_checks_return_their_own_timings(self):
        history.start_run("fix-api", repo="acme")
        for at, tree, seconds, total in ((100, T1, 40.25, 110.0), (200, T2, 41.5, 120.5)):
            with patch.object(landing_history.time, "time", return_value=at):
                with landing_history.check(self.root / "fix-api", {"waiting_on": {"line": "main"}},
                                           {"tree_sha": tree, "head_sha": head(tree)}, "check",
                                           (["fix-api"], 1), collect=True) as attempt:
                    with closing(sqlite3.connect(history.path())) as db, db:
                        db.executemany("INSERT INTO checks (run_id, kind) VALUES ('fix-api', 'landing')",
                                       [()] * 3)
                    attempt.outcome, attempt.marks = "pass", [0, 0, 0]
                    attempt.maintenance = json.loads(slow({UNICODE: (A, seconds)}, total=total))
        for text in (str, bytes, bytearray, memoryview):
            self.assertEqual(self.read(path=history.path(), text=text),
                             {UNICODE: (A, [(2, T2, 41.5, 120.5, 3), (1, T1, 40.25, 110.0, 3)])})
        # No hold has yet had a chance to create the replay index.
        with closing(history._connect(readonly=True)) as db, patch.object(delivery_latency, "TARGETS", (20,)):
            self.assertIsNotNone(suite_maintenance.offer(db, "main", REPO, CMD, T2, 201, "fix-api"))

    def test_only_an_unbroken_streak_of_the_latest_blob_counts_each_tree_once(self):
        r1 = self.add(T1, slow({"keep.py": (A, 30.0), "gone.py": (B, 40.0), "improved.py": (C, 25.0),
                                "edited.py": (D, 20.0)}))
        # An older check of T2, under another commit, that timed another file.
        self.add(T2, slow({"gone.py": (B, 41.0)}), head_sha="e" + T2[1:])
        r3 = self.add(T2, slow({"keep.py": (A, 31.0), "gone.py": (B, 42.0), "edited.py": (D, 21.0)}))
        r4 = self.add(T3, slow({"keep.py": (A, 32.0), "gone.py": (B, 43.0), "improved.py": (C, 26.0),
                                "edited.py": (D, 22.0)}))
        r5 = self.add(T4, slow({"keep.py": (A, 33.0), "improved.py": (C, 27.0), "edited.py": (B, 23.0)}))
        for row in ({"decision": "hold"}, {"decision": "probe"}, {"decision": "narrow"},
                    {"outcome": "fail"}, {"outcome": None}, {"line": "other"}):
            self.add(T4, "{", **row)
        self.assertEqual(self.read(), {
            "keep.py": (A, [seen(r5, T4, 33.0), seen(r4, T3, 32.0), seen(r3, T2, 31.0), seen(r1, T1, 30.0)]),
            "improved.py": (C, [seen(r5, T4, 27.0), seen(r4, T3, 26.0)])})
        self.ledger()
        self.add(T1, slow({"a.py": (A, 30.0)}), head_sha="e" + T1[1:])
        self.add(T1, slow({"a.py": (A, 31.0)}))
        self.assertEqual(self.read(), {})

    def test_lines_suite_revisions_and_repositories_do_not_mix_in_finish_order(self):
        a = slow({"a.py": (A, 30.0)})
        r3, r4 = self.add(T3, a, finished_at=500), self.add(T4, a, finished_at=500)
        revised = hashlib.sha256(f"{CMD} --fast".encode()).hexdigest()
        # Recorded after the pair, finished before it.
        self.add(T2, a.replace(SUITE, revised), finished_at=400)
        self.add(T1, a, finished_at=300)
        o1, o2 = (self.add(tree, slow({"b.py": (B, 9.0)}), line="42") for tree in (T1, T2))
        self.assertEqual(self.read(), {"a.py": (A, [seen(r4, T4, 30.0), seen(r3, T3, 30.0)])})
        self.assertEqual(self.read("42"), {"b.py": (B, [seen(o2, T2, 9.0), seen(o1, T1, 9.0)])})
        for wrong in ({"command": f"{CMD} --fast"}, {"command": "\udc80"}, {"repository": REPO.upper()},
                      {"repository": None}, {"line": None}, {"line": 42}, {"since": True},
                      {"until": "9"}, {"until": float("inf")}, {"until": 10**400}):
            self.assertEqual(self.read(**wrong), {}, wrong)
        self.add(T1, a.replace(REPO, "fed987654321"), finished_at=600)
        self.assertEqual(self.read(), {})
        self.ledger()
        self.add(T1, a.replace(REPO, "acme")), self.add(T2, a.replace(REPO, "acme"))
        self.assertEqual(self.read(repository="acme"), {})
        for line, command in (("", CMD), (" ", CMD), ("a\0b", CMD), ("main", " "), ("main", "a\0b")):
            self.ledger()
            for tree in (T1, T2):
                self.add(tree, a.replace(SUITE, hashlib.sha256(command.encode()).hexdigest()), line=line)
            self.assertEqual(self.read(line, command=command), {}, (line, command))

    def test_contradicting_git_objects_end_the_scan_keeping_newer_evidence(self):
        h1, h2, h3, wide = head(T1), head(T2), head(T3), "a" * 64
        # The oldest check's tree, commit, extra files and how many checks then count.
        for tree, commit, extra, kept in ((T1, h1, {}, 3), (T1, h2, {}, 2), (h3, h1, {}, 2),
                                          (B, h1, {}, 2), (T1, B, {}, 2), (T1, T2, {}, 2),
                                          (T1, h1, {"x.py": (h3, 1.0)}, 2), (T1, h1, {"x.py": (T2, 1.0)}, 2),
                                          ("1" * 64, "f" * 64, {"a.py": (wide, 32.0)}, 2)):
            with self.subTest(tree=tree, head=commit, extra=extra):
                self.ledger()
                oldest = self.add(tree, slow({"a.py": (A, 32.0), **extra}), head_sha=commit)
                middle = self.add(T2, slow({"a.py": (A, 31.0)}))
                newest = self.add(T3, slow({"a.py": (A, 30.0), "b.py": (B, 5.0)}))
                observed = [seen(newest, T3, 30.0), seen(middle, T2, 31.0), seen(oldest, tree, 32.0)]
                self.assertEqual(self.read(), {"a.py": (A, observed[:kept])})

    def test_without_a_usable_latest_check_nothing_counts(self):
        for ddl in ((), (landing_history.SCHEMA,)):
            self.ledger(ddl)
            self.assertEqual(self.read(), {})
        self.ledger()
        a = slow({"a.py": (A, 30.0)})
        # Text no UTF-8 reading takes in every column read, older than what counts.
        bad = self.add(T3, None)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE landing_decisions SET (tree_sha, head_sha, started_at, after_check, "
                       "through_check, maintenance) = (SELECT x, x, x, x, x, x FROM "
                       "(SELECT CAST(X'ff' AS TEXT) AS x)) WHERE rowid=?", (bad,))
        older, newer = self.add(T1, a), self.add(T2, a)
        pair = {"a.py": (A, [seen(newer, T2, 30.0), seen(older, T1, 30.0)])}
        for row in ({"maintenance": None}, {"maintenance": "{"}, {"maintenance": a.encode()},
                    {"maintenance": a.replace("200.0", "true")}, {"tree_sha": T3.encode()},
                    {"head_sha": None}, {"head_sha": T3}, {"head_sha": head(T3).upper()},
                    {"started_at": 10**7}, {"started_at": None}, {"started_at": -1},
                    {"after_check": -1, "through_check": 2},
                    {"after_check": 1}, {"after_check": 0.5}, {"through_check": None}):
            with self.subTest(row):
                rowid = self.add(T3, a, **row)
                self.assertEqual(self.read(), {})
                self.drop(rowid)
        self.assertEqual(self.read(), pair)

    def test_the_last_limit_checks_in_the_window_with_literal_unicode_in_utf16(self):
        for encoding, text in (("UTF-16le", bytearray), ("UTF-16be", memoryview)):
            with self.subTest(encoding):
                self.ledger(encoding=encoding)
                self.add(T1, slow({UNICODE: (A, 0.5)}))
                rows = [self.add(f"{n:040x}", slow({UNICODE: (A, float(n))}))
                        for n in range(1, batch_replay.LIMIT + 1)]
                observed = [seen(rowid, f"{n:040x}", float(n)) for n, rowid in enumerate(rows, 1)][::-1]
                self.assertEqual(self.read(text=text), {UNICODE: (A, observed)})
                last = self.at
                self.add(T1, "{", finished_at=last + 10)
                self.assertEqual(self.read(until=last + 10), {UNICODE: (A, observed)})
                self.assertEqual(self.read(until=last + 11), {})
                self.assertEqual(self.read(since=last - 10, until=last + 10), {UNICODE: (A, observed[:2])})
                self.assertEqual(self.read(since=last, until=last + 10), {})


if __name__ == "__main__":
    unittest.main()
