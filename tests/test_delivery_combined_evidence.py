"""The done checker sees where separately delivered tasks may undo one another."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
import unittest
from unittest.mock import patch

import test_owner_words as fixture
from agentkit import behind, config, deliver, done_check, gitcall, hand_in, history, parsed, record, worker
from fixtures.akbin import Home
from fixtures.gitrig import Rig


class CombinedEvidence(unittest.TestCase):
    record = fixture.OwnerWords.record
    append = fixture.OwnerWords.append

    def setUp(self):
        fixture.OwnerWords.setUp(self)
        self.stack.enter_context(patch.object(done_check.staffing, "collect_usage", return_value={}))
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        self.enterContext(patch.object(done_check.asks, "listed", return_value=[]))

    def reports(self, teams, lines=1):
        self.append(fixture.prompt(20, "Send reports."))
        rig = Rig(self.enterContext(Home()), files={"sample": "clean"})
        for name in ("daily", "weekly"):
            directory = config.RUNS / name
            directory.mkdir()
            (directory / "run.json").write_text(json.dumps({
                "run_id": name, "launched_session": "lagoon", "state": "pass", "merged": True,
                "merge_sha": rig.head(), "project": str(rig.path)}))
        done_check.asks.listed.return_value = [f"owner/1.md | Send reports. | item {n}" for n in range(lines)]
        self.enterContext(patch.object(done_check, "checkers", return_value=teams))
        self.enterContext(patch.object(done_check, "LINES", 1))
        return rig

    def answer(self, out, env, words="ran it"):
        given = json.loads(Path(json.loads(env[hand_in.CHECKS_ENV])["asks"]).read_text())
        n, = given["mine"]
        out.mkdir()
        Path(given["holds"]).write_text(f"{n} | {words}\n")
        hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])
        return n

    def test_only_the_two_active_reviews_have_checkouts_of_the_same_commit(self):
        rig = self.reports([["astra"], ["opus"]], lines=2)
        commit = rig.head()[:12] + " init"
        (config.ENV / "widgets.env").write_text("REPORT_SETTING=private-value\n")
        together, turns = threading.Barrier(2, timeout=10), []
        changes, run = [], subprocess.run

        def git(args, **kw):
            if "worktree" not in args:
                return run(args, **kw)
            changes.append("start")
            try:
                return run(args, **kw)
            finally:
                changes.append("end")

        def turn(_cfg, model, ask, _workspace, out, *, env, places, **_kw):
            tree, = places
            together.wait()
            active = set(config.WT.glob("plan-*/main"))
            sample = (tree / "sample").read_text()
            (tree / "sample").write_text(model)
            n = self.answer(out, env)
            if n == 1 and model == "astra":
                rig.commit({"sample": "later"})
            turns.append((n, model, tree, active, ask, env, sample))
            together.wait()

        with patch.object(done_check, "TURNS", 2), patch.object(worker, "turn", turn), \
                patch.object(subprocess, "run", git), \
                patch.object(done_check.plan, "default_branch", wraps=done_check.plan.default_branch) as pin:
            self.assertFalse(done_check.gaps(self.cfg, "lagoon", self.record())[0])
        pin.assert_called_once_with(rig.path)
        self.assertEqual(changes, ["start", "end"] * 8)     # four adds and four removes, never overlapping
        self.assertCountEqual([(n, model) for n, model, *_ in turns],
                              [(n, model) for n in (1, 2) for model in ("astra", "opus")])
        trees = {tree for _, _, tree, *_ in turns}
        self.assertEqual(len(trees), 4)
        for n, _, tree, active, ask, env, sample in turns:
            self.assertEqual(active, {path for line, _, path, *_ in turns if line == n})
            self.assertIn(f"{tree}: {rig.path} at {commit}", ask)
            self.assertEqual([path for path in trees if str(path) in ask], [tree])
            self.assertNotIn("private-value", ask)
            self.assertNotIn("REPORT_SETTING", env)
            self.assertEqual(sample, "clean")
        self.assertEqual(json.loads(config.seat_file("answers", "lagoon").read_text())["code"],
                         {str(rig.path): commit})
        self.assertFalse(list(config.WT.glob("plan-*")))

    def test_a_fallback_and_a_second_opinion_each_start_clean(self):
        self.reports([["astra", "opus"]])
        turns = []

        def turn(_cfg, model, ask, _workspace, out, *, env, places, **_kw):
            tree, = places
            trial = tree / "trial"
            turns.append((model, tree, ask, list(config.WT.glob("plan-*/main")), trial.exists()))
            trial.touch()
            if len(turns) == 1:
                raise config.Error("refused")
            if ask.startswith("# Which of these"):
                self.answer(out, env, "no gap: sent")
            else:
                out.mkdir()
                gap = {"kind": "finding", "path": "asks.md", "line": 1, "what": "no mail",
                       "why": "asked for", "evidence": {"quote": "Send reports."}}
                hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, gap, {"kind": "done"}])

        with patch.object(worker, "turn", turn):
            self.assertFalse(done_check.gaps(self.cfg, "lagoon", self.record())[0])
        self.assertEqual([model for model, *_ in turns], ["astra", "opus", "astra"])
        self.assertEqual(len({tree for _, tree, *_ in turns}), 3)
        for _, tree, ask, active, dirty in turns:
            self.assertIn(str(tree), ask)
            self.assertEqual(active, [tree])
            self.assertFalse(dirty)
        self.assertFalse(list(config.WT.glob("plan-*")))

    def test_a_failed_checkout_is_missing_only_from_its_own_turn(self):
        rig = self.reports([["astra"], ["opus"]])
        turns = []

        def turn(_cfg, _model, ask, _workspace, out, *, places, env, **_kw):
            turns.append((ask, places, list(config.WT.glob("plan-*/main"))))
            self.answer(out, env)

        with patch.object(done_check, "TURNS", 1), patch.object(worker, "turn", turn), \
                patch.object(done_check.plan, "_link_node_modules", side_effect=[OSError("unavailable"), None]):
            self.assertFalse(done_check.gaps(self.cfg, "lagoon", self.record())[0])
        (first, places, active), (second, other, trees) = turns
        self.assertIn(f"{rig.path}: checkout failed", first)
        self.assertEqual((places, active), ([], []))
        tree, = trees
        self.assertEqual(other, [tree])
        self.assertIn(f"{tree}: {rig.path} at ", second)
        self.assertEqual(json.loads(config.seat_file("answers", "lagoon").read_text())["code"], {})
        self.assertFalse(list(config.WT.glob("plan-*")))

    def test_the_checker_releases_other_sessions_records(self):
        self.append(fixture.prompt(20, "Send daily reports."))
        other = config.RUNS / "reports" / "run.json"
        other.parent.mkdir()
        other.write_text(json.dumps({"launched_session": "harbour"}))
        seen, kept = [], []

        def turn(_cfg, _model, ask, workspace, out, **_kw):
            seen.append((workspace / "runs/reports.md").exists())
            if not seen[-1]:
                kept.append(parsed.kept(other, record._state))
            out.mkdir()
            hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])

        with patch.object(parsed, "FRESH", 0), patch.object(worker, "turn", side_effect=turn):
            done_check.gaps(self.cfg, "lagoon", self.record())
            moved = other.with_name("new")
            moved.write_text(json.dumps({"session": "lagoon", "title": "Reports"}))
            moved.replace(other)
            done_check.gaps(self.cfg, "lagoon", self.record())
        self.assertEqual(seen, [False, True])
        self.assertEqual(kept, [None])

    def test_one_turn_sees_only_shared_build_paths_from_distinct_merges(self):
        self.append(fixture.prompt(20, "Send daily reports and archive them."),
                    fixture.prompt(30, "Make them weekly instead."))
        shared = ["reports.py", "a\nb", r"a\nb", "caf\udce9", r"caf\udce9"]
        with closing(history._connect()) as db, db:
            def run(name, number, sha, paths=shared, repo="acme/reports", **fields):
                directory = config.RUNS / name
                directory.mkdir()
                state = {"run_id": name, "launched_session": "lagoon", "state": "pass",
                         "merged": True, "merge_sha": sha, "round_summaries": [{"files": 2}],
                         "pr": f"https://github.com/{repo}/pull/{number}", **fields}
                (directory / "run.json").write_text(json.dumps(state))
                db.execute("INSERT INTO runs (run_id, repo, task_files) "
                           "VALUES (?, 'reports', CAST(? AS TEXT))",
                           (name, json.dumps(paths) if isinstance(paths, list) else paths))

            run("daily", "1/", "a" * 40, [*shared, "one", "one", "two"],
                repo="Acme/Reports", live_at=50)
            run("weekly", 2, None, [*shared, "./one"], merge_commit="b" * 40)
            run("other-owner", 3, "c" * 40, repo="other/reports")
            run("other-repo", 4, "d" * 40, repo="acme/archive")
            run("retry", 5, "e" * 40, state="fail", merged=False)
            run("repeat", 1, None)
            run("same-pr", 1, "f" * 40, ["one"])
            run("same-merge", 6, "A" * 40, ["two"])
            run("unknown", 7, "c" * 40, pr=None)
            run("short", 8, "c" * 12)
            run("zero", 14, "0" * 40)
            run("another-seat", 9, "c" * 40, launched_session="elsewhere")
            run("damaged", 10, "c" * 40, '["reports.py"')
            run("mixed", 11, "d" * 40, ["reports.py", []])
            run("missing", 12, "e" * 40, None)
            run("bad-bytes", 13, "f" * 40, b"\xff")
            run("bad-encoding", 15, "e" * 40, '["reports.py"]'.encode("utf-16-le"))
            run("bad-surrogate", 16, "f" * 40, b'["caf\xed\xb3\xa9"]')

        def turn(_cfg, _model, ask, workspace, out, **_kw):
            rows = (workspace / "overlap.jsonl").read_text().splitlines()
            self.assertEqual(list(map(json.loads, rows)), [
                {"repo": "acme/reports", "path": path, "runs": ["daily", "weekly"]}
                for path in sorted(shared)])
            runs = workspace / "runs"
            self.assertIn("merged: no", (runs / "retry.md").read_text())
            self.assertIn("merge_sha: unknown", (runs / "repeat.md").read_text())
            self.assertTrue((runs / "damaged.md").exists())
            self.assertIn("live_at: 50", (runs / "daily.md").read_text())
            self.assertIn("verified_live_at: unknown", (runs / "daily.md").read_text())
            self.assertIn("live_at: unknown", (runs / "weekly.md").read_text())
            self.assertIn("verified_live_at: unknown", (runs / "weekly.md").read_text())
            prompt = " ".join(ask.split())
            for phrase in ("overlap.jsonl", "partial build-side observations", "before a rebase",
                           "differ from what merged", "Neither overlap nor its absence proves a gap",
                           "combined outcome", "against the latest request", "undid work",
                           "same commit of the same project", "A merge alone cannot prove"):
                self.assertIn(phrase, prompt)
            out.mkdir()
            hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])

        with patch.object(gitcall, "git", side_effect=AssertionError("unexpected Git read")), \
                patch.object(history, "_connect", wraps=history._connect) as connect, \
                patch.object(worker, "turn", side_effect=turn) as check:
            done_check.gaps(self.cfg, "lagoon", self.record())
        check.assert_called_once()
        connect.assert_called_once_with(readonly=True)

    def test_a_suite_that_passes_meanwhile_clears_all_its_merges_or_none(self):
        self.append(fixture.prompt(20, "Send reports."))
        origin, shas = "https://github.com/acme/reports", {"daily": "a" * 40, "weekly": "b" * 40}
        line, read, told = deliver.merge_lock_path(origin, "origin/main"), behind.read_receipt, []
        for name, sha in shas.items():
            directory = config.RUNS / name
            directory.mkdir()
            (directory / "run.json").write_text(json.dumps({
                "run_id": name, "launched_session": "lagoon", "state": "pass", "merged": True,
                "merge_sha": sha, "target": "main", "delivery_origin": origin}))
            behind.owe(line, sha, name)

        def settled_once_read(path):
            rows = read(path)
            behind.settle(line, shas)
            return rows

        def turn(_cfg, _model, _ask, workspace, out, **_kw):
            told.extend("whole_suite: not passed since the merge\n" in
                        (workspace / f"runs/{name}.md").read_text() for name in shas)
            out.mkdir()
            hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])

        with patch.object(behind, "read_receipt", side_effect=settled_once_read), \
                patch.object(worker, "turn", side_effect=turn):
            done_check.gaps(self.cfg, "lagoon", self.record())
        self.assertEqual(told, [True, True])
        self.assertEqual(behind.owed(line), [])

    def test_only_the_verified_merge_has_live_proof(self):
        self.append(fixture.prompt(20, "Send daily reports."))
        with closing(history._connect()) as db, db:
            def add(name, number, sha, *, hist_sha=None, probe_tree=None, probe_end=60,
                    paths=None, in_history=True, **fields):
                directory = config.RUNS / name
                directory.mkdir()
                state = {"run_id": name, "launched_session": "lagoon", "state": "pass",
                         "merged": True, "live_at": 50,
                         "pr": f"https://github.com/acme/reports/pull/{number}", **fields}
                if sha is not None:
                    state["merge_sha"] = sha
                (directory / "run.json").write_text(json.dumps(state))
                if not in_history:
                    return
                db.execute(
                    "INSERT INTO runs (run_id, repo, started_at, finished_at, final_state, "
                    "live_at, merge_sha, task_files) VALUES (?, 'reports', 10, 20, 'pass', ?, ?, ?)",
                    (name, state["live_at"], sha if hist_sha is None else hist_sha,
                     json.dumps(paths) if paths is not None else None))
                if probe_tree is not None:
                    db.execute(
                        "INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                        "VALUES (?, 'health', ?, 0, 25, ?)", (name, probe_tree, probe_end))

            add("matched", 1, "A" * 40, hist_sha="a" * 40, probe_tree="A" * 40, probe_end=60,
                paths=["reports.py"])
            add("legacy-merge", 2, None, merge_commit="b" * 40, live_at=55,
                hist_sha="B" * 40, probe_tree="b" * 40, probe_end=45, paths=["reports.py"])
            add("other-probe", 3, "c" * 40, probe_tree="d" * 40)
            add("other-history", 4, "c" * 40, hist_sha="d" * 40, probe_tree="d" * 40)
            add("bare", 5, "e" * 40)
            add("missing", 6, "f" * 40, in_history=False)
            add("unmerged", 7, "1" * 40, merged=False, probe_tree="1" * 40)
            add("future", 8, "2" * 40, probe_tree="2" * 40, probe_end=150)
            add("elsewhere", 9, "3" * 40, launched_session="elsewhere", probe_tree="3" * 40,
                paths=["reports.py"])

        def inspect(expected, overlap_runs):
            def turn(_cfg, _model, ask, workspace, out, **_kw):
                runs = workspace / "runs"
                self.assertFalse((runs / "elsewhere.md").exists())
                for name, receipt, verified in expected:
                    lines = (runs / f"{name}.md").read_text().splitlines()
                    self.assertIn(f"live_at: {receipt}", lines)
                    self.assertIn(f"verified_live_at: {verified}", lines)
                rows = (workspace / "overlap.jsonl").read_text().splitlines()
                self.assertEqual(list(map(json.loads, rows)), overlap_runs)
                prompt = " ".join(ask.split())
                for phrase in ("reported live receipt", "verified_live_at", "exact `merge_sha`",
                               "A merge alone cannot prove a change is live",
                               "deployment health alone does not establish a requested user journey"):
                    self.assertIn(phrase, prompt)
                out.mkdir()
                hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])
            return turn

        both = [{"repo": "acme/reports", "path": "reports.py", "runs": ["legacy-merge", "matched"]}]
        expected = [("matched", 50, 60.0), ("legacy-merge", 55, 55.0),
                    ("other-probe", 50, "unknown"), ("other-history", 50, "unknown"),
                    ("bare", 50, "unknown"), ("missing", 50, "unknown"),
                    ("unmerged", 50, "unknown"), ("future", 50, "unknown")]
        with patch.object(done_check.time, "time", return_value=100.0), \
                patch.object(gitcall, "git", side_effect=AssertionError("unexpected Git read")), \
                patch.object(history, "run_evidence", wraps=history.run_evidence) as evidence, \
                patch.object(history, "_connect", wraps=history._connect) as connect, \
                patch.object(worker, "turn", side_effect=inspect(expected, both)) as check:
            done_check.gaps(self.cfg, "lagoon", self.record())
        check.assert_called_once()
        connect.assert_called_once_with(readonly=True)
        self.assertEqual(set(evidence.call_args.args[0]),
                         {"matched", "legacy-merge", "other-probe", "other-history",
                          "bare", "missing", "future"})

        unknown = [(name, receipt, "unknown") for name, receipt, _ in expected]
        with self.subTest("missing history"):
            history.path().unlink()
            with patch.object(done_check.time, "time", return_value=100.0), \
                    patch.object(worker, "turn", side_effect=inspect(unknown, [])) as check:
                done_check.gaps(self.cfg, "lagoon", self.record())
            check.assert_called_once()
            self.assertFalse(history.path().exists())

        with self.subTest("older history"):
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, task_files TEXT)")
                db.executemany("INSERT INTO runs VALUES (?, ?)", [
                    ("matched", '["reports.py"]'), ("legacy-merge", '["reports.py"]')])
            with patch.object(done_check.time, "time", return_value=100.0), \
                    patch.object(history, "_connect", wraps=history._connect) as connect, \
                    patch.object(worker, "turn", side_effect=inspect(unknown, both)) as check:
                done_check.gaps(self.cfg, "lagoon", self.record())
            check.assert_called_once()
            connect.assert_called_once_with(readonly=True)

    def test_invalid_utf16_cannot_turn_into_a_different_path(self):
        for encoding in ("UTF-16le", "UTF-16be"):
            path = self.root / encoding
            with self.subTest(encoding=encoding), patch.object(history, "path", return_value=path):
                valid = {"daily": ["summary.py", "\U00020462.py"], "weekly": ["summary.py"]}
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(f"PRAGMA encoding='{encoding}'")
                    db.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, task_files TEXT)")
                    db.executemany("INSERT INTO runs VALUES (?, ?)", [
                        (run, json.dumps(paths, ensure_ascii=False))
                        for run, paths in {**valid, "damaged": ["Ab.py"]}.items()])
                # Damage stored text directly so SQLite cannot repair it on insertion.
                broken = "\ud841b.py".encode(encoding, "surrogatepass")
                path.write_bytes(path.read_bytes().replace("Ab.py".encode(encoding), broken))
                self.assertEqual(dict(history.task_files([*valid, "damaged"])), valid)

    def test_selection_larger_than_sqlite_variable_limit(self):
        names = [f"run-{n}" for n in range(1000)]
        sha = "a" * 40
        with closing(history._connect()) as db, db:
            db.executemany(
                "INSERT INTO runs (run_id, started_at, finished_at, final_state, live_at, "
                "merge_sha, task_files) VALUES (?, 10, 20, 'pass', 30, ?, ?)",
                [(name, sha, '["reports.py"]') for name in (names[0], names[-1])])
            db.executemany(
                "INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                "VALUES (?, 'health', ?, 0, 25, 35)", [(names[0], sha), (names[-1], sha)])
        with closing(history._connect(readonly=True)) as db, \
                patch.object(history, "_connect", return_value=db):
            db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
            self.assertEqual(dict(history.task_files(names)),
                             {names[0]: ["reports.py"], names[-1]: ["reports.py"]})
        with closing(history._connect(readonly=True)) as db, \
                patch.object(history, "_connect", return_value=db):
            db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
            self.assertEqual(history.run_evidence(names, names, now=100), (
                {names[0]: (sha, 35.0), names[-1]: (sha, 35.0)},
                {names[0]: ["reports.py"], names[-1]: ["reports.py"]}))

    def test_damaged_row_keeps_healthy_overlap_and_live_proof(self):
        self.append(fixture.prompt(20, "Keep daily reports and add a weekly digest."))
        database = history.path()
        with closing(sqlite3.connect(database)) as db:
            db.execute("PRAGMA page_size=512")
            db.execute("VACUUM")
        with closing(history._connect()) as db, db:
            for pr, name in enumerate(("0", "a", "b", "z"), 1):
                directory = config.RUNS / name
                directory.mkdir()
                sha = str(pr) * 40
                (directory / "run.json").write_text(json.dumps({
                    "run_id": name, "launched_session": "lagoon", "state": "pass",
                    "merged": True, "merge_sha": sha, "live_at": 50,
                    "pr": f"https://github.com/acme/reports/pull/{pr}"}))
                path = "reports.py" if name in ("a", "b") else name * 1700
                db.execute("INSERT INTO runs (run_id, started_at, finished_at, final_state, "
                           "live_at, task_files, merge_sha) VALUES (?, 10, 20, 'pass', 50, ?, ?)",
                           (name, json.dumps([path]), sha))
                db.execute("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                           "VALUES (?, 'health', ?, 0, 25, 60)", (name, sha))
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        raw = bytearray(database.read_bytes())
        # On a 512-byte page, only an overflow page can hold 480 identical payload bytes.
        damaged = 0
        for offset in range(0, len(raw), 512):
            page = raw[offset:offset + 512]
            if b"0" * 480 in page or b"z" * 480 in page:
                raw[offset:offset + 4] = b"\xff" * 4
                damaged += 1
        self.assertGreaterEqual(damaged, 2)
        database.write_bytes(raw)

        def turn(_cfg, _model, _ask, workspace, out, **_kw):
            rows = (workspace / "overlap.jsonl").read_text().splitlines()
            self.assertEqual(list(map(json.loads, rows)), [
                {"repo": "acme/reports", "path": "reports.py", "runs": ["a", "b"]}])
            for name, expected in (("a", "60.0"), ("b", "60.0"), ("0", "unknown"), ("z", "unknown")):
                lines = (workspace / "runs" / f"{name}.md").read_text().splitlines()
                self.assertIn(f"verified_live_at: {expected}", lines)
            out.mkdir()
            hand_in.write(out / hand_in.FILE, [{"kind": "turn"}, {"kind": "done"}])

        with patch.object(done_check.time, "time", return_value=100.0), \
                patch.object(history, "_connect", wraps=history._connect) as connect, \
                patch.object(worker, "turn", side_effect=turn) as check:
            done_check.gaps(self.cfg, "lagoon", self.record())
        check.assert_called_once()
        connect.assert_called_once_with(readonly=True)

    def test_missing_history_leaves_the_index_empty(self):
        runs = {name: {"merged": True, "merge_sha": name * 40,
                       "pr": f"https://github.com/acme/reports/pull/{name}"}
                for name in ("1", "2")}
        self.assertEqual(done_check.overlaps(runs), "")
        self.assertFalse(history.path().exists())


if __name__ == "__main__":
    unittest.main()
