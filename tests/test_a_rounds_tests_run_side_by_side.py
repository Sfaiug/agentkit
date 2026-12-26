"""Chosen tests after a passing review are dealt longest-first into groups that run side by side.
Offline in-process on Sandbox HOME with real Git, history.db, gate.run_done_when and shell suites."""

from contextlib import closing, contextmanager, nullcontext
import os, shlex, sqlite3, sys, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from fixtures.hand_in import submitting
from agentkit import config, gate, gitcall, history, prompts, record, round_tests, roundloop, suite_times, worker

SHA = "a" * 40
WAIT = 'i=0; while [ ! -f {p} ] && [ "$i" -lt 100 ]; do sleep 0.05; i=$((i+1)); done'


class RoundsTestsSideBySide(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.repo, self.run_id = self.root / "acme", "20260101-0900-acme"
        self.sync, self.run_dir = self.repo / "sync", config.RUNS / self.run_id
        for path in (self.sync, self.run_dir):
            path.mkdir(parents=True)
        gitcall.git(self.repo, "init", "-q")
        gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "--allow-empty", "-qm", "init")
        self.head = gitcall.git(self.repo, "rev-parse", "HEAD")
        self.state = {"run_id": self.run_id, "state": "running", "repo": str(self.repo),
                      "worktree": str(self.repo), "target_sha": self.head, **record.process_owner()}
        record.save_state(self.run_dir, self.state)
        history.start_run(self.run_id, repo="acme")

    def run_chosen(self, tests, *, places=4, fits=True, fake=None):
        lp = SimpleNamespace(wt=self.repo, run_dir=self.run_dir, round_dir=self.run_dir,
                             done_when_limit=60, turn_limit=30, rnd=1, state=self.state,
                             artifacts=set(), log=lambda _: None, base_sha=self.head)
        fit = patch.object(gate, "_piece_fits", **({"side_effect": fits} if callable(fits) else {"return_value": fits}))
        with patch.object(gate, "places", return_value=places), fit, \
                (patch.object(gate, "run_done_when", side_effect=fake) if fake else nullcontext()):
            return roundloop.chosen_tests(lp, ("bash suite.sh", tests), self.head)

    def seed_times(self, items):
        for name in items:
            (self.repo / name.partition("::")[0]).touch()
        (log := self.root / "times.log").write_text("".join(f"PASS  {k} ({v}s)\n" for k, v in items.items()))
        suite_times.keep(self.repo, log)

    def test_dealing_longest_first_and_group_cap(self):
        t = {"a": 10.0, "b": 6.0, "c": 5.0, "d": 4.0}
        for tests, times, room, want in (
            (["d", "b", "a", "c"], t, 10, [["a"], ["b"], ["c", "d"]]),
            (["d", "b", "a", "c"], t, 2, [["a", "d"], ["b", "c"]]),
            (["d", "b", "a", "c"], t, 0, [["d", "b", "a", "c"]]),
            (["x", "y", "z"], {"x": 0.1, "y": 0.1, "z": 0.1}, 10, [["x"], ["y"], ["z"]]),
            (["a", "b"], {"a::1": 4.0, "a::2": 6.0, "b": 10.0}, 4, [["a"], ["b"]]),
        ):
            self.assertEqual(roundloop._deal_chosen(tests, times, lambda r=room: r), want)

    def test_groups_run_side_by_side_and_piece_fits_paces_launches(self):
        self.seed_times({"a": 10.0, "b": 10.0})
        q = shlex.quote(str(self.sync))
        (self.repo / "suite.sh").write_text("\n".join((
            't=$(cat "$AK_ONLY"); [ "$AK_SHARD" = "1/1" ] || exit 9',
            f': >{q}/"$t"; other=$([ "$t" = a ] && echo b || echo a)',
            WAIT.format(p=f'{q}/"$other"'), f'[ -f {q}/"$other" ] && echo "$t" >"$AK_RAN"\n')))
        ok, text = self.run_chosen(["a", "b"])
        self.assertTrue(ok, text)
        self.assertTrue(history.check_passed(self.run_id, "chosen", self.head))
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT exit, split_id FROM checks WHERE run_id=? AND kind='chosen'", (self.run_id,)).fetchall()
        self.assertEqual((len(rows), all(c == 0 and s and s.endswith("/2") for c, s in rows)), (2, True))
        seen = []
        def fake(*_a, **_k):
            seen.append("start")
            time.sleep(0.05)
            seen.append("end")
            return True, "$ bash suite.sh\n[exit 0]"
        self.assertTrue(self.run_chosen(["a", "b"], fits=False, fake=fake)[0])
        self.assertEqual(seen, ["start", "end", "start", "end"])

    def test_red_lets_others_end_preserves_dealt_order_and_combines_none(self):
        self.seed_times({"slow": 10.0, "fast": 5.0})
        q = shlex.quote(str(self.sync))
        (self.repo / "suite.sh").write_text("\n".join((
            't=$(cat "$AK_ONLY"); echo "$t" >"$AK_RAN"',
            f'if [ "$t" = fast ]; then : >{q}/failed; echo "FAIL  fast broke"; echo fast >"$AK_FAILED"; exit 1; fi',
            WAIT.format(p=f"{q}/failed"),
            f': >{q}/slow_done; echo "FAIL  slow broke"; echo slow >"$AK_FAILED"; exit 1\n')))
        ok, text = self.run_chosen(["fast", "slow"])
        self.assertFalse(ok)
        self.assertTrue((self.sync / "slow_done").exists())
        self.assertLess(text.index("FAIL  slow broke"), text.index("FAIL  fast broke"), text)
        self.assertEqual((len(prompts.failing_checks(text)), history.check_passed(self.run_id, "chosen", self.head)), (2, False))
        for outcomes, want in (([None, None], None), ([None, True], True), ([None, False], False)):
            it = iter(outcomes)
            self.assertIs(self.run_chosen(["fast", "slow"], fake=lambda *a, **k: (next(it), "$ s\n[exit 0]"))[0], want)

    def test_a_test_the_change_adds_is_red_though_it_passed_run_alone(self):
        # `b` fails in `a`'s company and passes alone: flaky, and its author's once it is new,
        # on record as flaky the moment its go ends, as a resumed round skips a green check.
        (self.repo / "suite.sh").write_text(
            'cp "$AK_ONLY" "$AK_RAN"; grep -qx a "$AK_ONLY" || exit 0\n'
            'echo b >"$AK_FAILED"; echo "FAIL  b needs a"; exit 1\n')
        for new, passes in (("a", True), ("b", False)):
            (self.repo / new).touch()
            gitcall.git(self.repo, "add", new)
            gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "-qm", new)
            kept, real = [], history.check
            @contextmanager
            def check(*args, **kwargs):
                with real(*args, **kwargs) as ended:
                    yield ended
                with closing(sqlite3.connect(history.path())) as db:
                    kept.append(db.execute("SELECT test, flaky FROM test_reds").fetchall())
            with patch.object(history, "check", check):
                ok, text = self.run_chosen(["a", "b"], places=1)
            self.assertEqual(kept[-1], [("b", 1)] * (len(kept[0]) + 1))
            self.assertEqual((ok, text.count("\nflaky: ")), (passes, 1), text)
            self.assertIs(history.check_passed(self.run_id, "chosen", self.head), passes)
            self.assertIn("FAIL  b needs a", text)      # what its author reads
        self.assertIn(f"b: {gate.NEW_ONES}", prompts.first_failure(text))

    def test_a_test_is_new_by_its_file_or_its_name_however_its_runner_says_it_failed_first(self):
        def commit(**files):
            for name, body in files.items():
                (self.repo / name).write_text(body)
            gitcall.git(self.repo, "add", *files)
            gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "-qm", "x")
            return gitcall.git(self.repo, "rev-parse", "HEAD")
        self.head = commit(old="def test_a(): pass\n")
        commit(old="def test_a(): pass\ndef test_ab(): pass\n", new="")
        for test, passes in (("old", True), ("old::test_a", True), ("old::test_a[test_ab]", True),
                             ("old#2", True), ("old::made_up", True), ("old::test_ab", False),
                             ("old::Case::test_ab[1]", False), ("new", False), ("./new", False),
                             ("new::x", False), ("new#2", False)):
            (self.repo / "suite.sh").write_text(
                f'cp "$AK_ONLY" "$AK_RAN"; echo {shlex.quote(test)} >"$AK_FLAKY"\n')
            ok, text = self.run_chosen(["old", "new"], places=1)
            self.assertEqual((ok, gate.NEW_ONES in text), (passes, not passes), test)
            self.assertEqual(text.count("--- AK_SHARD="), 1, text)     # its runner ran it again

    def test_a_file_that_stopped_at_a_failed_part_runs_again_whole(self):
        # `f` stops at its first failure: `f::late`, always failing, shows on its next go alone.
        (self.repo / "suite.sh").write_text(
            'cp "$AK_ONLY" "$AK_RAN"; grep -qx f "$AK_ONLY" || exit 0\n'
            'part=late; [ -f sync/seen ] || { : >sync/seen; part=early; }\n'
            'echo "f::$part" >"$AK_FAILED"; echo "FAIL  f::$part"; exit 1\n')
        ok, text = self.run_chosen(["a", "f"], places=1)
        self.assertFalse(ok, text)
        self.assertIn("FAIL  f::late", text)

    def test_check_passed_requires_every_group_green(self):
        with closing(sqlite3.connect(history.path())) as db:
            for rows, want in (([("t1:1/2", 0, 2.0, 0)], False),
                               ([("t2:1/2", None, None, 0), ("t2:2/2", 0, 2.0, 0)], False),
                               ([("t3:1/2", 0, 2.0, 1), ("t3:2/2", 0, 2.0, 0)], False),
                               ([("t3:1/2", 0, 2.0, 0)], True),
                               ([("t4:1/2", 1, 2.0, 0), ("t4:2/2", 0, 2.0, 0)], False),
                               ([("t5:1/2", 0, 2.0, 0), ("t5:2/2", 0, 2.0, 0)], True)):
                db.executemany(
                    "INSERT INTO checks (run_id, round, kind, command, tree, place, exit, "
                    "requested_at, started_at, finished_at, rerun, narrow, split_id) "
                    "VALUES (?, 1, 'chosen', 's', ?, 'h', ?, 1.0, 1.0, ?, 0, ?, ?)",
                    [(self.run_id, SHA, c, fin, nar, sid) for sid, c, fin, nar in rows])
                db.commit()
                self.assertIs(history.check_passed(self.run_id, "chosen", SHA), want, rows)

    def test_checkout_artifacts_read_once_around_all_groups(self):
        # a holds a mode-000 dir and edits a tracked file until b's run_done_when has returned
        self.seed_times({"a": 10.0, "b": 10.0})
        q = shlex.quote(str(self.sync))
        (self.repo / "conf").write_text("v1\n")
        (self.repo / "a").write_text(
            f'mkdir -m 000 locked; echo v2 >conf; echo kept >gen.out; : >{q}/a\n'
            + WAIT.format(p=f"{q}/b_done") + "\necho v1 >conf; rmdir locked\n")
        (self.repo / "b").write_text(WAIT.format(p=f"{q}/a") + "\n")
        (self.repo / "suite.sh").write_text('while read -r t; do sh "$t" || exit 1; echo "$t" >>"$AK_RAN"; done <"$AK_ONLY"\n')
        gitcall.git(self.repo, "add", "conf", "a", "b", "suite.sh")
        gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "-qm", "files")
        gitcall.git(self.repo, "config", "user.name", "A")
        gitcall.git(self.repo, "config", "user.email", "a@b")
        head, real = gitcall.git(self.repo, "rev-parse", "HEAD"), gate.run_done_when
        lp = SimpleNamespace(wt=self.repo, run_dir=self.run_dir, round_dir=self.run_dir,
                             done_when_limit=60, turn_limit=30, rnd=1, state=self.state,
                             artifacts=set(), log=lambda _: None, base_sha=self.head)
        def watch(*args, **kwargs):
            res = real(*args, **kwargs)
            if kwargs.get("only") == ["b"]:
                (self.sync / "b_done").touch()
            return res
        with patch.object(gate, "places", return_value=2), patch.object(gate, "_piece_fits", return_value=True), \
                patch.object(gate, "run_done_when", side_effect=watch):
            ok, text = roundloop.chosen_tests(lp, ("bash suite.sh", ["a", "b"]), head)
        self.assertTrue(ok, text)
        self.assertIn("gen.out", lp.artifacts)
        self.assertNotIn("conf", lp.artifacts)
        (self.repo / "conf").write_text("fixed\n")
        gitcall.commit_leftovers(self.repo, lambda _: None, lp.artifacts, {**self.state, "title": "Fix conf"})
        self.assertEqual(gitcall.git(self.repo, "show", "HEAD:conf"), "fixed")

    def test_overridden_fixer_reads_every_red_groups_failure(self):
        self.seed_times({"slow": 10.0, "fast": 5.0})
        (self.repo / "suite.sh").write_text(
            't=$(cat "$AK_ONLY"); echo "$t" >"$AK_RAN"; echo "$t" >"$AK_FAILED"; echo "FAIL  $t broke"; exit 1\n')
        gitcall.git(self.repo, "add", "slow", "fast", "suite.sh")
        gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "-qm", "tests")
        cfg = {"providers": {"a": {}, "b": {}},
               "models": {"executor": {"harness": "test", "model": "exec", "effort": "medium", "provider": "a"},
                          "reviewer": {"harness": "test", "model": "rev", "effort": "medium", "provider": "b"}}}
        state = {**self.state, "title": "Fix API", "round_summaries": [], "executor": "executor",
                 "reviewer": "reviewer", "rounds": 2, "base_sha": self.head}
        class Loop(SimpleNamespace):
            @property
            def round_dir(self):
                return self.run_dir / f"round-{self.rnd}"
        lp = Loop(
            cfg=cfg, wt=self.repo, run_dir=self.run_dir, base_sha=self.head, base="main",
            upstream="origin/main", scratch=False, body="# Fix API", context="# Fix API",
            cmds=["true"], once=[], every=[], validation=gitcall.commit_identity(self.repo),
            done_when_limit=60, turn_limit=30, rnd=1,
            rounds=2, executor="executor", reviewer="reviewer", review_sid=None, findings="",
            state=state, artifacts=set(), save=lambda: None, write=lambda: None,
            log=lambda _: None, role=lambda r: r, dir=lambda n: lp.round_dir / n)
        lp.round_dir.mkdir(parents=True, exist_ok=True)
        with patch.object(roundloop.turns, "call_retrying", side_effect=submitting((0, "VERDICT: PASS", None, False))), \
                patch.object(round_tests, "chosen", return_value=("bash suite.sh", ["fast", "slow"])), \
                patch.object(gate, "places", return_value=2), patch.object(gate, "_piece_fits", return_value=True):
            verdict = roundloop.review(lp, "work", True, "$ true\n[exit 0]")
        self.assertEqual(verdict, "FAIL")
        # summary sections stay concise; the fixer prompt carries every red group's failure in dealt order
        self.assertNotIn("FAIL  fast broke", prompts.overridden_section(lp.state))
        fixer = prompts.overridden_section(lp.state, with_log=True)
        self.assertIn("FAIL  slow broke", fixer)
        self.assertIn("FAIL  fast broke", fixer)
        self.assertLess(fixer.index("FAIL  slow broke"), fixer.index("FAIL  fast broke"))
        seen = []
        with patch.object(roundloop, "execute", side_effect=lambda _l, _r, body, _n: seen.append(body) or "fixed"), \
                patch.object(roundloop, "verify_work", return_value=(True, "$ true\n[exit 0]")), \
                patch.object(roundloop, "review", return_value="PASS"):
            roundloop.rounds(lp)
        self.assertEqual(len(seen), 1)
        self.assertIn("FAIL  slow broke", seen[0])
        self.assertIn("FAIL  fast broke", seen[0])

    def test_stop_reaches_every_group(self):
        self.seed_times({"a": 10.0, "b": 10.0, "c": 10.0})
        (self.repo / "suite.sh").write_text(f't=$(cat "$AK_ONLY"); : >{shlex.quote(str(self.sync))}/"$t"; exec sleep 30\n')
        fits = iter([True, False, False])    # start a and b, keep c pending
        def trigger_stop():
            deadline = time.monotonic() + 15
            while len(list(self.sync.iterdir())) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            record.save_state(self.run_dir, {**self.state, "state": "stopped"})
        stopper = threading.Thread(target=trigger_stop, daemon=True)
        stopper.start()
        with patch.object(roundloop, "CHOSEN_STOP_POLL", 0.05), self.assertRaises(record.StopRequested):
            self.run_chosen(["a", "b", "c"], fits=lambda *_: next(fits, False))
        stopper.join(timeout=5)
        self.assertEqual((sorted(p.name for p in self.sync.iterdir()), worker.run_pids(worker.run_marker(self.run_id))),
                         (["a", "b"], []))
        self.assertFalse(history.check_passed(self.run_id, "chosen", self.head))


if __name__ == "__main__":
    unittest.main()
