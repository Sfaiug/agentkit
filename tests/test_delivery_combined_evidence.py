"""The done checker sees where separately delivered tasks may undo one another."""

from concurrent.futures import Future
from contextlib import ExitStack, closing
import io
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

import test_owner_words as fixture
from agentkit import (behind, config, deliver, done_check, gitcall, hand_in, history, parsed, record,
                      review_space, turns, worker)
from fixtures.akbin import Home, LOG
from fixtures.gitrig import Rig


class CombinedEvidence(unittest.TestCase):
    record = fixture.OwnerWords.record
    append = fixture.OwnerWords.append

    def setUp(self):
        fixture.OwnerWords.setUp(self)
        # Reaping Git with a timeout can poll too. Keep those sleeps off the review clock.
        self.enterContext(patch.object(subprocess, "time", create=True))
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

    def test_pinned_trees_wait_and_reserve_together_only_while_checking_out(self):
        home = self.enterContext(Home())
        files = {"odd\npath": "x", "nested/twin": "x"}
        rigs = [Rig(home, name, files=files) for name in ("acme", "library")]
        projects = [{"project": str(rig.path)} for rig in rigs]
        held = self.root / "active"
        held.mkdir()
        (held / "copy").write_text("x")
        unit = 65536
        # Each tree has AGENTS.md and two tiny files with the same blob.
        self.enterContext(patch.object(os, "statvfs")).return_value.f_frsize = unit

        def room(blocks):
            os.environ["AK_HOST_READINGS"] = json.dumps(dict(
                disk_used_mb=100, disk_free_mb=100, virtiofs_free_mb=[blocks * unit / 1024**2]))

        def claimed():
            folder = config.STATE / "review-space"
            with config.seat_file_lock(folder.with_suffix(".lock"), wait=False) as free:
                self.assertTrue(free)
                return review_space._claimed(folder, config.WT.stat().st_dev)[1]

        def pause(delay):
            self.assertEqual(delay, review_space.POLL)
            self.assertEqual(claimed(), unit)
            self.assertFalse(list(config.WT.glob("plan-*")))
            self.assertLessEqual(sleep.call_count, 2)
            if sleep.call_count == 2:
                room(7)

        additions, listings = [], []
        run = subprocess.run

        def git(args, **kw):
            if "ls-tree" in args:
                listings.append(args)
            if "worktree" in args and "add" in args:
                additions.append(claimed())
            return run(args, **kw)

        room(6)
        with (ExitStack() as stack, patch.object(subprocess, "run", git),
              patch.object(turns, "waiting", side_effect=AssertionError("marked a run")),
              patch("sys.stderr", new_callable=io.StringIO) as log,
              patch.object(time, "sleep", side_effect=pause) as sleep):
            _, for_turn = done_check.finished_code(projects, stack)
            for rig in rigs:
                rig.commit({path: None for path in files})
                (rig.path / "untracked").write_bytes(b"x" * (10 * unit))
            with review_space.for_copy(held, config.WT, os.scandir, self.fail):
                for _ in range(2):
                    with for_turn() as (message, trees):
                        self.assertEqual(claimed(), unit)
                        self.assertEqual(len(trees), 2, message)
                        for tree in trees.values():
                            self.assertEqual((tree / "odd\npath").read_text(), "x")
                    self.assertFalse(list(config.WT.glob("plan-*")))
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(log.getvalue().count("waiting for disk space"), 1)
        self.assertEqual(len(listings), 2)
        self.assertEqual(additions, [7 * unit] * 4)

    def test_a_partial_clone_fetches_missing_blobs_for_the_pinned_tree_in_one_batch(self):
        home = self.enterContext(Home())
        rig = Rig(home)
        rig.origin("config", "uploadpack.allowFilter", "true")
        repo = home.path / "code/partial"
        rig.git("clone", "-q", "--filter=blob:none", rig.bare.as_uri(), str(repo))
        old = rig.commit({"gone": "earlier"})
        files = {f"dir/{n}": f"body {n}" for n in range(10)}
        rig.commit({"gone": None, **files})
        upload = home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
        rig.git("-C", str(repo), "config", "remote.origin.uploadpack", shlex.quote(str(upload)))

        with ExitStack() as stack:
            _, for_turn = done_check.finished_code([{"project": str(repo)}], stack)
            with for_turn() as (message, trees):
                self.assertIn(str(repo), trees, message)
                tree = trees[str(repo)]
                self.assertEqual({name: (tree / name).read_text() for name in files}, files)
        # Fetch the branch, find the default, fetch the missing blobs.
        self.assertEqual(len(home.calls("upload-pack")), 3)
        listing = rig.git("-C", str(repo), "rev-list", "--objects", "--missing=print", "--no-walk", old)
        self.assertIn("?" + rig.git("rev-parse", f"{old}:gone"), listing)

    def test_a_partial_clone_asks_the_remotes_git_would_for_the_pinned_tree_in_one_batch(self):
        home = self.enterContext(Home())
        rig = Rig(home)
        rig.origin("config", "uploadpack.allowFilter", "true")
        old = rig.commit({"gone": "earlier"})
        files = {f"dir/{n}": f"body {n}" for n in range(10)}
        rig.commit({"gone": None, **files})
        upload = home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
        empty = home.path / "empty.git"
        rig.git("init", "-q", "--bare", str(empty))
        name = "up.stream"

        def only_extension(git):  # as Git before 2.21 wrote it
            git("config", "extensions.partialClone", name)
            git("config", "--unset", f"remote.{name}.promisor")
            git("config", "--unset", f"remote.{name}.partialclonefilter")

        def another_first(git):
            git("config", "extensions.partialClone", name)
            git("remote", "add", "fork", empty.as_uri())
            git("config", "remote.fork.promisor", "true")
            git("config", "remote.fork.uploadpack", shlex.quote(str(upload)))

        cases = (("blob:none", lambda git: None, 3), ("tree:0", lambda git: None, 4),
                 ("blob:none", only_extension, 3), ("blob:none", another_first, 4))
        for n, (kind, change, connections) in enumerate(cases):
            with self.subTest(case=n):
                repo = home.path / f"code/partial-{n}"
                rig.git("clone", "-q", "--no-checkout", "-o", name, f"--filter={kind}",
                        rig.bare.as_uri(), str(repo))

                def git(*args):
                    return rig.git("-C", str(repo), *args)

                git("remote", "add", "origin", rig.bare.as_uri())
                for remote in (name, "origin"):
                    git("config", f"remote.{remote}.uploadpack", shlex.quote(str(upload)))
                change(git)
                before = len(home.calls("upload-pack"))
                with ExitStack() as stack:
                    _, for_turn = done_check.finished_code([{"project": str(repo)}], stack)
                    with for_turn() as (message, trees):
                        self.assertIn(str(repo), trees, message)
                        tree = trees[str(repo)]
                        self.assertEqual({path: (tree / path).read_text() for path in files}, files)
                # Fetch the branch (without trees, Git loads the root in a second connection), find
                # the default, then one batch from each remote asked.
                self.assertEqual(len(home.calls("upload-pack")) - before, connections)
                # The old commit's tree, or its blob where the clone holds trees, stays unfetched.
                lacking = f"{old}:gone" if kind == "blob:none" else f"{old}^{{tree}}"
                listing = git("rev-list", "--objects", "--missing=print", "--no-walk", old)
                self.assertIn("?" + rig.git("rev-parse", lacking), listing)

    def test_a_tree_without_a_size_is_reported_and_never_checked_out(self):
        rig = Rig(self.enterContext(Home()))
        projects = [{"project": str(path)} for path in (rig.path, self.root / "gone")]
        run = subprocess.run

        def git(args, **kw):
            if "ls-tree" in args:
                return subprocess.CompletedProcess(args, 1, stderr="private detail")
            return run(args, **kw)

        with ExitStack() as stack, patch.object(subprocess, "run", git):
            _, for_turn = done_check.finished_code(projects, stack)
            with for_turn() as (message, trees):
                self.assertEqual(trees, {})
                self.assertIn(f"{rig.path}: could not estimate checkout size", message)
                self.assertIn("gone: default branch unavailable", message)
                self.assertNotIn("private detail", message)

    def test_shutdown_stops_a_wait_before_any_model_has_started(self):
        self.reports([["astra", "opus"]])
        os.environ["AK_HOST_READINGS"] = json.dumps(dict(virtiofs_free_mb=[0]))
        waiting, stopped = threading.Event(), threading.Event()
        polls = []

        def pause(delay):
            if delay == review_space.POLL:
                polls.append(delay)
                waiting.set()
                self.assertTrue(stopped.wait(10))
                self.assertEqual(len(polls), 1)

        def interrupt():
            self.assertTrue(waiting.wait(10))
            raise SystemExit

        with (patch.object(time, "sleep", pause), patch.object(Future, "exception", side_effect=interrupt),
              patch.object(worker, "kill_marked", side_effect=lambda marker: stopped.set()),
              patch.object(worker, "turn") as turn, self.assertRaises(SystemExit)):
            done_check.gaps(self.cfg, "lagoon", self.record())
        self.assertEqual(polls, [review_space.POLL])
        turn.assert_not_called()
        self.assertFalse(list(config.WT.glob("plan-*")))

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
