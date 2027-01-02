"""Chosen tests after a passing review are dealt longest-first into groups that run side by side.
Offline in-process on Sandbox HOME with real Git, history.db, gate.run_done_when and shell suites."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
import json, os, shlex, sqlite3, sys, tarfile, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from fixtures.clock import Clock
from fixtures.hand_in import submitting
from agentkit import (activity, beside_review, config, delivery_latency, gate, gitcall, helper, history,
                      host, menu, piece_activity, prompts, record, retry_slot, round_tests, roundloop,
                      suite_times, turns, worker)

SHA = "a" * 40
WAIT = 'i=0; while [ ! -f {p} ] && [ "$i" -lt 100 ]; do sleep 0.05; i=$((i+1)); done'


class Groups(Sandbox):
    def setUp(self):
        # The groups' Git and history writes can spend the file's whole limit waiting on a busy disk.
        super().setUp(directory="/dev/shm")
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
        self.said = []
        self.lp = SimpleNamespace(wt=self.repo, run_dir=self.run_dir, round_dir=self.run_dir,
                                  done_when_limit=60, turn_limit=30, rnd=1, state=self.state,
                                  artifacts=set(), log=self.said.append)

    def run_chosen(self, tests, *, cpus=4, fits=True, fake=None):
        fit = patch.object(gate, "_piece_fits", **({"side_effect": fits} if callable(fits) else {"return_value": fits}))
        with patch.object(host, "cpu_count", return_value=cpus), fit, \
                (patch.object(gate, "run_done_when", side_effect=fake) if fake else nullcontext()):
            return roundloop.chosen_tests(self.lp, ("bash suite.sh", tests), self.head)

    def seed_times(self, items):
        for name in items:
            (self.repo / name.partition("::")[0]).touch()
        (log := self.root / "times.log").write_text("".join(f"PASS  {k} ({v}s)\n" for k, v in items.items()))
        suite_times.keep(self.repo, log)

    def time_local_groups(self, seconds):
        clock, boxed = Clock(time.sleep), worker.boxed
        clock.now = 0
        clock.monotonic = lambda: clock.now
        def run(*args, **kw):
            result = boxed(*args, **kw)
            clock.now += seconds
            return result
        self.enterContext(patch.object(gate, "time", clock))
        self.enterContext(patch.object(worker, "boxed", run))


class RoundsTestsSideBySide(Groups):
    def test_only_a_green_group_of_fill_tests_can_go_unreported(self):
        self.seed_times({"a": 1, "b": 1, "a::part": 1})
        lp = SimpleNamespace(wt=self.repo, state=self.state, scratch=False,
                             upstream="origin/main", base_sha=self.head)

        def choose(reds):
            with (patch.object(gitcall, "declared_suite", return_value="bash suite.sh"),
                  patch.object(history, "round_audit", return_value=(reds, []))):
                return round_tests.chosen(lp)[1]

        fill = choose({})
        scored = choose({"a::part": {"r1"}})
        self.assertEqual(fill, ["a", "b"])
        self.assertEqual(scored, fill)
        suite = self.repo / "suite.sh"
        suite.write_text("true\n")
        self.assertIsNone(self.run_chosen(fill)[0])
        self.assertFalse(history.check_passed(self.run_id, "chosen", self.head))
        self.assertIs(self.run_chosen(scored)[0], False)
        self.assertIs(self.run_chosen(scored, cpus=1)[0], False)
        for body in ('echo a >"$AK_RAN"', 'echo a >"$AK_FAILED"', 'exit 1',
                     'if [ ! -e tried ]; then touch tried; exit 1; fi'):
            suite.write_text(body + "\n")
            self.assertIs(self.run_chosen(fill, cpus=1)[0], False, body)
        suite.write_text('cp "$AK_ONLY" "$AK_RAN"\n')
        self.assertTrue(self.run_chosen(fill)[0])

    def test_dealing_longest_first_and_group_cap(self):
        t = {"a": 10.0, "b": 6.0, "c": 5.0, "d": 4.0}
        for tests, times, room, want in (
            (["d", "b", "a", "c"], t, 10, [["a"], ["b"], ["c", "d"]]),
            (["d", "b", "a", "c"], t, 2, [["a", "d"], ["b", "c"]]),
            (["d", "b", "a", "c"], t, 0, [["d", "b", "a", "c"]]),
            (["x", "y", "z"], {"x": 0.1, "y": 0.1, "z": 0.1}, 10, [["x"], ["y"], ["z"]]),
            (["a", "b"], {"a::1": 4.0, "a::2": 6.0, "b": 10.0}, 4, [["a"], ["b"]]),
            (list("abc"), {"a": 0.0, "b::1": 0.0}, 3, [list("abc")]),
            (list("abcd"), {"a": 100.0, "b": 0.1}, 3, [["a"], list("bcd")]),
        ):
            self.assertEqual(roundloop._deal_chosen(tests, times, room), want)

    def test_one_long_time_gives_the_others_one_more_group(self):
        half, most = delivery_latency.TARGETS
        crowded = [most] + [half] * 8
        for times, room, want in (
            (crowded, 18, ["a", "beh", "cfi", "dg"]),
            (crowded, 4, ["a", "beh", "cfi", "dg"]),
            (crowded, 3, ["a", "bdfh", "cegi"]),
            (crowded, 2, ["agi", "bcdefh"]),
            (crowded, 1, ["abcdefghi"]),
            # the others just fill their group, or overfill it by a tenth
            ([most, half, 0], 18, ["a", "bc"]),
            ([most, half, 0.1], 18, ["a", "b", "c"]),
            # the same where the second longest exceeds the target, or equals the longest
            ([most, 2 * half, 0], 18, ["a", "bc"]),
            ([most, 2 * half, 0.1], 18, ["a", "b", "c"]),
            ([most, most, half, 0], 18, ["a", "b", "cd"]),
            # the longest on the target, or just past it
            ([half, half / 2, half / 2, 0], 18, ["ad", "bc"]),
            ([half + 0.1, half / 2, half / 2 + 0.1, 0], 18, ["a", "c", "bd"]),
        ):
            times = dict(zip("abcdefghi", times))
            self.assertEqual(roundloop._deal_chosen(list(times), times, room), list(map(list, want)))

    def test_only_a_clean_first_group_prices_setup(self):
        path, *_ = gate.suite_cost("bash suite.sh", self.repo, self.run_dir)
        gate.write_suite_cost(path, {"chosen_mb": [321], "quiet": [7], "chosen_setup": [99] + [1] * 19})
        self.time_local_groups(10)
        ran = 'cp "$AK_ONLY" "$AK_RAN"\n'
        report = "echo 'PASS  a (3s)'\necho 'PASS  b (5s)'\n"
        suite = self.repo / "suite.sh"
        suite.write_text(ran + report)
        self.assertTrue(self.run_chosen(["a", "b"])[0])
        cost = gate.read_suite_cost(path)
        expected = [1] * 19 + [2]
        self.assertEqual((cost["chosen_mb"][0], cost["quiet"], cost["chosen_setup"]), (321, [7], expected))
        for script, ok in (
                (ran + "echo 'PASS  a (3s)'", True),
                (ran + report * 2, True),
                (ran + report.replace("5s", "7s"), True),
                (ran + report.replace("5s", "8s"), True),
                (ran + report + 'echo a >"$AK_FLAKY"', True),
                (ran + report + 'echo b >"$AK_NOT_THERE"', True),
                (ran + report + 'echo c >>"$AK_RAN"', True),
                ('echo a >"$AK_RAN"\n' + report, False),
                (ran + report + 'echo a >"$AK_FAILED"', False),
                ('[ -e tried ] || { touch tried; exit 1; }\n' + ran + report, True)):
            with self.subTest(script=script):
                suite.write_text(script + "\n")
                self.assertIs(self.run_chosen(["a", "b"])[0], ok)
                self.assertEqual(gate.read_suite_cost(path)["chosen_setup"], expected)

    def test_cheap_setup_spreads_the_selection_and_a_red_still_fails_it(self):
        median, tail = delivery_latency.TARGETS
        times = {"a": tail, **dict.fromkeys("bcdefghi", median)}
        self.seed_times(times)
        cmd = "bash suite.sh"
        path, *_ = gate.suite_cost(cmd, self.repo, self.run_dir)
        gate.write_suite_cost(path, {"chosen_setup": [190] * 5 + [2] * 15})
        (self.repo / "suite.sh").write_text(
            'cp "$AK_ONLY" "$AK_RAN"\n'
            'cp "$AK_ONLY" "sync/$(head -1 "$AK_ONLY")"\n'
            'if grep -qx h "$AK_ONLY"; then echo h >"$AK_FAILED"; exit 1; fi\n')
        gate.checked_green(self.repo, {cmd: (tail, tail)})
        self.assertIs(self.run_chosen(list(times), cpus=14)[0], False)
        self.assertEqual(sorted("".join(p.read_text().splitlines()) for p in self.sync.iterdir()),
                         ["a", "bi", "c", "d", "e", "f", "g", "h"])
        self.assertFalse(history.check_passed(self.run_id, "chosen", self.head, command=cmd))

    def test_zero_times_spread_across_nearly_even_groups(self):
        tests = list("abcdefghijk")
        zeros = dict.fromkeys(tests[3:], 0.0)
        for times in ({"a": 1.2, "b": 1.0, "c": 0.1, **zeros},
                      {"a": 1.2, "b": 1.09, "c": 0.01, **zeros},
                      {"a": 1.2, "b": 1.0, "c::1": 0.1, "d::1": 0.0}):
            self.assertEqual(roundloop._deal_chosen(tests, times, 2),
                             [list("aegik"), list("bcdfhj")])
        times = dict(a=1.0, b=0.5, c=0.4, d=0.3, e=0.1, f=0.0, g=0.0)
        self.assertEqual(roundloop._deal_chosen(list(times), times, 2),
                         [list("aef"), list("bcdg")])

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

    def test_check_passed_requires_every_group_green(self):
        with closing(sqlite3.connect(history.path())) as db:
            insert = ("INSERT INTO checks (run_id, round, kind, command, tree, place, exit, "
                      "requested_at, started_at, finished_at, rerun, narrow, split_id) "
                      "VALUES (?, 1, 'chosen', ?, ?, 'h', ?, 1.0, 1.0, ?, 0, ?, ?)")
            for rows, want in (([("t1:1/2", 0, 2.0, 0)], False),
                               ([("t2:1/2", None, None, 0), ("t2:2/2", 0, 2.0, 0)], False),
                               ([("t3:1/2", 0, 2.0, 1), ("t3:2/2", 0, 2.0, 0)], False),
                               ([("t3:1/2", 0, 2.0, 0)], True),
                               ([("t4:1/2", 1, 2.0, 0), ("t4:2/2", 0, 2.0, 0)], False),
                               ([("t5:1/2", 0, 2.0, 0), ("t5:2/2", 0, 2.0, 0)], True)):
                db.executemany(insert, [(self.run_id, "s", SHA, c, fin, nar, sid) for sid, c, fin, nar in rows])
                db.commit()
                self.assertIs(history.check_passed(self.run_id, "chosen", SHA), want, rows)
                self.assertIs(history.check_passed(self.run_id, "chosen", SHA, command="s"), want, rows)
                self.assertFalse(history.check_passed(self.run_id, "chosen", SHA, command="other"), rows)
            for group in ((("1/2", "s"),), (("", "s"),), (("plain", "s"),), ((":1/2", "s"),),
                          (("t6:0/2", "s"),), (("t6:3/2", "s"),), (("t6:1/999999999", "s"),),
                          ((123, "s"),), (("t7:1/2", "s"), ("t7:2/2", "other"))):
                db.executemany(insert, [(self.run_id, cmd, SHA, 0, 2.0, 0, sid) for sid, cmd in group])
                db.commit()
                self.assertFalse(history.check_passed(self.run_id, "chosen", SHA), group)
                self.assertFalse(history.check_passed(self.run_id, "chosen", SHA, command="s"), group)
                self.assertFalse(history.check_passed(self.run_id, "chosen", SHA, command="other"), group)
            # A later incomplete invocation for the same command overrides an earlier complete one.
            db.executemany(insert, [(self.run_id, "s", SHA, 0, 2.0, 0, sid)
                                    for sid in ("t8:1/2", "t8:2/2")])
            db.commit()
            self.assertTrue(history.check_passed(self.run_id, "chosen", SHA, command="s"))
            self.assertFalse(history.check_passed(self.run_id, "chosen", SHA, command="other"))
            db.execute(insert, (self.run_id, "s", SHA, 0, 2.0, 0, "t9:1/2"))
            db.commit()
            self.assertFalse(history.check_passed(self.run_id, "chosen", SHA, command="s"))
            self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))

    def test_review_reuses_chosen_only_for_complete_green_matching_command(self):
        cfg = {"providers": {"a": {}, "b": {}},
               "models": {"executor": {"harness": "test", "model": "exec", "effort": "medium", "provider": "a"},
                          "reviewer": {"harness": "test", "model": "rev", "effort": "medium", "provider": "b"}}}
        insert = ("INSERT INTO checks (run_id, round, kind, command, tree, place, exit, "
                  "requested_at, started_at, finished_at, rerun, narrow, split_id) "
                  "VALUES (?, 1, 'chosen', ?, ?, 'h', 0, 1.0, 1.0, 2.0, 0, 0, ?)")

        def review_once(rows):
            with closing(sqlite3.connect(history.path())) as db:
                db.executemany(insert, [(self.run_id, cmd, self.head, sid) for cmd, sid in rows])
                db.commit()
            said, ran = [], []
            state = {**self.state, "title": "Fix API", "round_summaries": [], "executor": "executor",
                     "reviewer": "reviewer", "rounds": 2, "base_sha": self.head}
            lp = SimpleNamespace(
                cfg=cfg, wt=self.repo, run_dir=self.run_dir, round_dir=self.run_dir / "round-1",
                base_sha=self.head, base="main", upstream="origin/main", scratch=False,
                body="# Fix API", context="# Fix API", cmds=["true"], once=[], every=[],
                validation=gitcall.commit_identity(self.repo), done_when_limit=60, turn_limit=30,
                rnd=1, rounds=2, executor="executor", reviewer="reviewer", review_sid=None,
                findings="", state=state, artifacts=set(), save=lambda: None, write=lambda: None,
                log=said.append, role=lambda r: r, dir=lambda n: lp.round_dir / n)
            lp.round_dir.mkdir(parents=True, exist_ok=True)
            with patch.object(roundloop.turns, "call_retrying", side_effect=submitting((0, "VERDICT: PASS", None, False))), \
                    patch.object(round_tests, "chosen", return_value=("bash suite.sh", ["a", "b"])), \
                    patch.object(roundloop, "chosen_tests", side_effect=lambda *a: ran.append(a[1][0]) or (True, "")):
                self.assertEqual(roundloop.review(lp, "work", True, "$ true\n[exit 0]"), "PASS")
            return ran, any("not running again" in line for line in said)

        # Different command, untagged group, and split across commands all re-run chosen tests.
        for rows in ([("bash other.sh", None)], [("bash suite.sh", "1/2")],
                     [("bash suite.sh", "g1:1/2"), ("bash other.sh", "g1:2/2")]):
            self.assertEqual(review_once(rows), (["bash suite.sh"], False), rows)
        # Complete passing invocation for the exact command reuses without running again.
        self.assertEqual(review_once([("bash suite.sh", "g2:1/2"), ("bash suite.sh", "g2:2/2")]), ([], True))
        # A later incomplete invocation for the same command forces a re-run again.
        self.assertEqual(review_once([("bash suite.sh", "g3:1/2")]), (["bash suite.sh"], False))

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
                             artifacts=set(), log=lambda _: None)
        def watch(*args, **kwargs):
            res = real(*args, **kwargs)
            if kwargs.get("only") == ["b"]:
                (self.sync / "b_done").touch()
            return res
        with patch.object(host, "cpu_count", return_value=2), patch.object(gate, "_piece_fits", return_value=True), \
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
                patch.object(host, "cpu_count", return_value=2), patch.object(gate, "places", return_value=2), \
                patch.object(gate, "_piece_fits", return_value=True):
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


class ElsewhereToo(Groups):
    def reports(self, ran, *, failed=b"", flaky=b"", absent=b""):
        return "\n".join(ran).encode(), failed, flaky, absent

    def machine(self, places=2):
        def start(_cpus, mem_mb, cwd, *_args, files, one, **_kw):
            self.assertTrue(one)
            tests = files["AK_ONLY"].splitlines()
            if tests == ["full"]:
                return None, "machine full"
            repo = gitcall.repository_id(cwd)
            return SimpleNamespace(alias="acme", repo=repo,
                                   memory_mb=helper.each_mb(mem_mb, helper._least(repo)),
                                   count=places, tests=tests), ""

        self.enterContext(patch.object(helper, "places", return_value=places))
        self.start = self.enterContext(patch.object(helper, "start", side_effect=start))
        self.finish = self.enterContext(patch.object(helper, "finish", return_value={}))
        self.piece = self.enterContext(patch.object(helper, "piece", return_value=["true"]))
        self.enterContext(patch.object(helper, "reports", side_effect=lambda a, _: self.reports(a.tests)))
        self.enterContext(patch.object(helper, "failed", side_effect=AssertionError("unexpected separate read")))

    def test_groups_share_the_record_they_were_dealt_from(self):
        q = shlex.quote(str(self.sync))
        (self.repo / "suite.sh").write_text("\n".join((
            't=$(cat "$AK_ONLY"); [ -n "${AK_TIMES:-}" ] || exit 9',
            f'cp "$AK_TIMES" {q}/local-"$t"',
            f'if [ -e {q}/fail ]; then echo "$t" >"$AK_FAILED"; exit 1; fi',
            'cp "$AK_ONLY" "$AK_RAN"\n')))
        helper_times, snapshots, publish_after = {}, [], []
        real_snapshot = suite_times.snapshot
        v0 = json.dumps({"a": 10.0, "b": 10.0, "c": 10.0}, sort_keys=True)
        v1 = json.dumps({"a": 20.0, "b": 20.0, "c": 20.0}, sort_keys=True)

        def watch_helper(places):
            self.machine(places=places)
            room = self.start.side_effect
            def start(*args, **kw):
                helper_times[kw["files"]["AK_ONLY"].strip()] = kw["files"]["AK_TIMES"]
                return room(*args, **kw)
            self.start.side_effect = start

        def take_snapshot(*args, **kw):
            result = real_snapshot(*args, **kw)
            snapshots.append(result)
            if publish_after:
                path = suite_times._path(result[0])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(publish_after.pop(0))
            return result

        def local_times():
            return {p.name.removeprefix("local-"): p.read_text()
                    for p in sorted(self.sync.glob("local-*"))}

        def clear_observed():
            helper_times.clear()
            snapshots.clear()
            for p in self.sync.glob("local-*"):
                p.unlink()

        with patch.object(suite_times, "snapshot", side_effect=take_snapshot):
            # Empty record and failing local fallback + retry stay on "" even if v0 arrives right after.
            watch_helper(1)
            self.piece.return_value = ["false"]
            (self.sync / "fail").touch()
            publish_after.append(v0)
            self.assertIs(self.run_chosen(["a"], cpus=1)[0], False)
            self.assertEqual((len(snapshots), helper_times, local_times()), (1, {"a": ""}, {"a": ""}))
            (self.sync / "fail").unlink()

            # Next set reads v0 fresh; publishing v1 right after leaves helper, local peer, and fallback on v0.
            clear_observed()
            watch_helper(2)
            self.piece.side_effect = lambda away, *_: ["false"] if away.tests == ["b"] else ["true"]
            publish_after.append(v1)
            self.assertTrue(self.run_chosen(["a", "b", "c"], cpus=3)[0])
            self.assertEqual((len(snapshots), helper_times, local_times()),
                             (1, {"a": v0, "b": v0}, {"b": v0, "c": v0}))

            # The next group set reads freshly and shares v1 across helper and local peer.
            clear_observed()
            watch_helper(1)
            self.assertTrue(self.run_chosen(["a", "b"], cpus=2)[0])
            self.assertEqual((len(snapshots), helper_times, local_times()),
                             (1, {"a": v1}, {"b": v1}))
        self.assertIsNone(getattr(gate._GATE_HELD, "times", None))

    def test_chosen_helper_costs_belong_to_their_group(self):
        self.machine(places=3)
        self.seed_times(dict.fromkeys("abc", 10))
        meet = threading.Barrier(3, timeout=15)
        replies = {"a": {"1/1": (1.25, 74)}, "b": {"1/1": (5.5, 120)}, "c": {}}
        self.finish.side_effect = lambda away: replies[away.tests[0]]

        def piece(away, shard, _script):
            self.assertEqual(shard, "1/1")
            meet.wait()
            return ["echo", f"PASS  {away.tests[0]} (2s)"]

        self.piece.side_effect = piece
        self.assertTrue(self.run_chosen(list("abc"), fake=self.fail)[0])
        self.piece.side_effect = None
        self.assertTrue(self.run_chosen(["b"], fake=self.fail)[0])
        self.assertEqual(self.finish.call_count, 4)
        self.assertTrue(history.check_passed(self.run_id, "chosen", self.head))
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute(
                "SELECT split_id, helper_cpu_seconds, helper_peak_mb, cpu_seconds, peak_mb, "
                "box_cpu_seconds, repository_id, selected_times IS NOT NULL FROM checks "
                "WHERE kind='chosen' ORDER BY rowid").fetchall()
        token = rows[0][0].partition(":")[0]
        self.assertEqual(sorted(rows[:3]), [
            (f"{token}:{i}/3", cpu, peak, None, None, None, None, 1)
            for i, (cpu, peak) in enumerate(((1.25, 74), (5.5, 120), (None, None)), 1)])
        self.assertRegex(rows[3][0], r"^[0-9a-f]{24}:1/1$")
        self.assertEqual(rows[3][1:], (5.5, 120, None, None, None, None, 0))

    def test_a_completed_red_keeps_its_helper_cost_apart_from_the_local_retry(self):
        self.machine()
        (self.repo / "suite.sh").write_text('cp "$AK_ONLY" "$AK_RAN"\n')
        self.finish.return_value = {"1/1": (5.5, 120)}
        for code in (helper.LOST, 1):
            self.piece.return_value = ["sh", "-c", f"exit {code}"]
            self.assertTrue(self.run_chosen(["a"])[0])
            self.assertTrue(history.check_passed(self.run_id, "chosen", self.head))
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT place, exit, helper_cpu_seconds, helper_peak_mb FROM checks "
                              "WHERE kind='chosen' ORDER BY rowid").fetchall()
        here = history.machine_name(), 0, None, None
        self.assertEqual(rows, [("acme", helper.LOST, None, None), here, ("acme", 1, 5.5, 120), here])

    def test_only_the_exact_clean_helper_report_leaves_times_on_its_check(self):
        self.machine()
        self.time_local_groups(10)
        checks, original = [], history.check

        @contextmanager
        def check(checked, command, asked, place=None, **kw):
            with original(checked, command, asked, place, **kw) as ended:
                yield ended
                checks.append((place, ended.get("exit"), ended.get("selected", "absent")))

        self.enterContext(patch.object(history, "check", check))
        tests = ["a", "b::part"]
        clean = "PASS  b::part (5.4s)\nPASS  a (2s)"
        files = ["tax.py", "fee.py"]
        file_cases = ["fee.py::Rates::test_zero[EUR]", "tax.py", "tax.py::test_import", "fee.py"]
        file_report = "PASS  fee.py (2.5s)\nPASS  tax.py (1s)"
        for req, ran, output, expected in (
                (tests, tests[::-1], clean, {"a": 2, "b::part": 5.4}),
                (tests, tests[::-1] + ["a::case"], clean, {"a": 2, "b::part": 5.4}),
                (files, file_cases, file_report, {"tax.py": 1, "fee.py": 2.5}),
                (tests, tests + ["other"], clean, "absent"),
                (tests, tests + ["a"], clean, "absent"),
                (tests, tests + ["b"], clean, "absent"),
                (tests, tests + ["b::other"], clean, "absent"),
                (tests, tests + ["b::part::more"], clean, "absent"),
                (tests, tests, clean + "\nPASS  a (bad)", "absent"),
                (files, files + ["tax.py#block"], file_report, "absent"),
                (files, files + ["x.py::test"], file_report, "absent"),
                (files, files + ["tax.py::"], file_report, "absent"),
                (files, files + ["tax.py::::case"], file_report, "absent"),
                (files, files + ["tax.py::bad\ufffd"], file_report, "absent"),
                (files, file_cases + ["tax.py::test_import"], file_report, "absent"),
                (files, file_cases, file_report + "\nPASS  tax.py::test_import (0.2s)", "absent"),
                (files, file_cases, "PASS  tax.py (1s)", {"tax.py": 1, "fee.py": None})):
            # Inject lists after decoding so duplicate names reach the timing check.
            named = dict(ran=ran, failed=[], absent=[], flaky=[])
            with self.subTest(req=req, ran=ran, output=output), patch.object(
                    helper, "report_names", return_value=named):
                self.piece.side_effect = lambda *_: ["echo", output]
                self.assertTrue(self.run_chosen(req, cpus=1)[0])
                self.assertEqual(checks.pop(), ("acme", 0, expected))

        # A missing requested file fails the helper check even when its cases are reported.
        missing = ["tax.py", "tax.py::test_import", "fee.py::Rates::test_zero[EUR]"]
        (self.repo / "suite.sh").write_text('cp "$AK_ONLY" "$AK_RAN"\nsed "s/.*/PASS  & (3s)/" "$AK_RAN"\n')
        with patch.object(helper, "reports", return_value=self.reports(missing)):
            self.piece.side_effect = lambda *_: ["echo", file_report]
            self.assertTrue(self.run_chosen(files, cpus=1)[0])
        self.assertEqual(checks, [("acme", 1, "absent"), (None, 0, {"tax.py": 3, "fee.py": 3})])
        checks.clear()

        self.piece.side_effect = lambda *_: ["sh", "-c", f"echo '{clean}'; exit 1"]
        self.assertTrue(self.run_chosen(tests, cpus=1)[0])
        self.assertEqual(checks, [("acme", 1, "absent"), (None, 0, {"a": 3, "b::part": 3})])
        path, *_ = gate.suite_cost("bash suite.sh", self.repo, self.run_dir)
        self.assertNotIn("chosen_setup", gate.read_suite_cost(path))

    def test_send_from_review_checkout_while_local_clock_is_paused(self):
        recipe = self.repo / helper.RECIPE
        recipe.parent.mkdir(parents=True)
        recipe.write_text("FROM scratch\n")
        gitcall.git(self.repo, "add", helper.RECIPE)
        gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "-qm", "recipe")
        gitcall.git(self.repo, "update-ref", "refs/remotes/origin/trunk", self.head)
        gitcall.git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        tip = gitcall.git(self.repo, "rev-parse", "HEAD")
        quick = roundloop._QuickTests(self.lp, ("bash suite.sh", ["a"]), tip)
        quick.ready.set()
        sent = []

        def remote(alias, verb, *args, **kw):
            if verb == "run":
                return ["true"]
            if verb == "prepare":
                with tarfile.open(fileobj=kw["stdin"]) as parcel:
                    sent.append((parcel.extractfile("heads").read().split(),
                                 parcel.extractfile("AK_ONLY").read()))
            reply = {"probe": "cpus 4\nroom_mb 8192\nload 0", "known": self.head,
                     "reports": b"a\0\0\0\0", "finish": b""}.get(verb, "")
            return SimpleNamespace(returncode=0, stdout=reply)

        limited = worker.limited
        def launch(argv, limit, **kw):
            self.assertFalse(hasattr(gitcall._RUN_CONTEXT, "check"))
            self.assertEqual((limit, kw["silence"]), (60, 30))
            return limited(argv, limit, **kw)

        with patch.object(helper.machines, "helpers", return_value=["acme"]), \
                patch.object(helper, "_remote", side_effect=remote), patch.object(worker, "limited", launch), \
                patch.object(gate, "places", return_value=1), patch.object(gate, "_piece_fits", return_value=True), \
                patch.object(gate, "run_done_when", side_effect=AssertionError("unexpected local retry")):
            self.assertTrue(quick.run()[0])
        self.assertEqual(sent, [([tip.encode(), self.head.encode()], b"a\n")])
        self.assertTrue(history.check_passed(self.run_id, "chosen", tip))

    def test_initial_requests_use_only_the_helper_places_offered(self):
        self.machine()
        tests = [f"test{i}" for i in range(18)]
        self.seed_times(dict.fromkeys(tests, 10))
        meet = threading.Barrier(3, timeout=15)
        remote, local, room = [], [], self.start.side_effect
        def start(*args, **kw):
            name = kw["files"]["AK_ONLY"].strip()
            remote.append(name)
            if name not in tests[:2]:
                return None, "machine full"
            meet.wait()
            return room(*args, **kw)
        def here(*_args, only, **_kw):
            local.extend(only)
            if only == [tests[2]]:
                meet.wait()
            return True, "here"
        self.start.side_effect = start
        self.assertTrue(self.run_chosen(tests, cpus=len(tests), fake=here)[0])
        self.assertCountEqual(remote, tests[:2])
        self.assertCountEqual(local, tests[2:])

    def test_waiting_groups_ask_one_at_a_time_after_an_initial_refusal(self):
        self.machine(places=1)
        self.seed_times({"a": 10, "b": 10})
        quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        asked, room, wait = [], self.start.side_effect, roundloop.wait
        def start(*args, **kw):
            asked.append(kw["files"]["AK_ONLY"].strip())
            if len(asked) == 1:
                return None, "machine full"
            return room(*args, **kw)
        def poll(watching, **_kw):
            # Finish each pass's requests before the next look for room.
            requests = set(watching) - {quick.promoted}
            self.assertEqual(len(requests), 1)
            return wait(requests, timeout=15)
        self.start.side_effect = start
        with patch.object(gate, "places", return_value=0), patch.object(gate, "GATE_POLL", 0), \
                patch.object(roundloop, "wait", poll):
            self.assertTrue(self.run_chosen(["a", "b"], fake=self.fail)[0])
        self.assertEqual(asked, ["a", "a", "b"])

    def test_clean_helper_completion_promptly_rechecks_room(self):
        self.machine(places=1)
        self.seed_times({"a": 10, "b": 10, "c": 10})
        room, real_wait = self.start.side_effect, roundloop.wait

        # Three small groups, one place offered, no local room during review: both the
        # initial offer (a -> b) and a later clean ask (b -> c) recheck without idling.
        quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now, time=time.time)
        asked = []
        def start(*args, **kw):
            asked.append(kw["files"]["AK_ONLY"].strip())
            return room(*args, **kw)
        def no_idle(watching, **kw):
            if kw.get("return_when") != roundloop.FIRST_COMPLETED:
                return real_wait(watching, **kw)
            requests = set(watching) - {quick.promoted}
            if not requests:
                self.fail(f"idled with only approval to watch after {asked}")
            self.assertEqual(len(requests), 1)
            return real_wait(requests, timeout=15)
        self.start.side_effect = start
        with patch.object(roundloop, "time", clock), patch.object(roundloop, "wait", no_idle), \
                patch.object(gate, "places", return_value=0):
            self.assertTrue(self.run_chosen(["a", "b", "c"], fake=self.fail)[0])
        self.assertEqual((asked, clock.now), (["a", "b", "c"], 0.0))

        # A clean finish rechecks ordinary local room first (chance to ask, not a reservation).
        quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        asked, local, local_places = [], [], 0
        def open_local(watching, **kw):
            nonlocal local_places
            if kw.get("return_when") != roundloop.FIRST_COMPLETED:
                return real_wait(watching, **kw)
            requests = set(watching) - {quick.promoted}
            if not requests:
                self.fail(f"idled with only approval to watch after {asked}")
            done, pending = real_wait(requests, timeout=15)
            local_places = 1
            return done, pending
        with patch.object(roundloop, "time", clock), patch.object(roundloop, "wait", open_local), \
                patch.object(gate, "places", side_effect=lambda *_: local_places):
            self.assertTrue(self.run_chosen(
                ["a", "b", "c"], fake=lambda *_a, only, **_kw: local.extend(only) or (True, "here"))[0])
        self.assertEqual((asked, local), (["a", "c"], ["b"]))

        # Refusal, incomplete report, and helper loss must still wait out GATE_POLL.
        for kind in ("refusal", "incomplete", "loss"):
            with self.subTest(kind=kind):
                quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
                clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now, time=time.time)
                asked, local, idle_at = [], [], []
                def bad_start(*args, **kw):
                    asked.append(kw["files"]["AK_ONLY"].strip())
                    if kind == "refusal" and len(asked) == 1:
                        return None, "machine full"
                    return room(*args, **kw)
                def bad_piece(away, *_):
                    return ["sh", "-c", f"exit {helper.LOST}"] if kind == "loss" and away.tests == ["a"] else ["true"]
                def reports(away, _):
                    ran = [] if kind == "incomplete" and away.tests == ["a"] else away.tests
                    return self.reports(ran)
                def step_wait(watching, **kw):
                    if kw.get("return_when") != roundloop.FIRST_COMPLETED:
                        return real_wait(watching, **kw)
                    requests = set(watching) - {quick.promoted}
                    if requests:
                        self.assertEqual(len(requests), 1)
                        return real_wait(requests, timeout=15)
                    idle_at.append((clock.now, list(asked)))
                    if clock.now < gate.GATE_POLL:
                        clock.now = gate.GATE_POLL - 1 if clock.now == 0.0 else gate.GATE_POLL
                        return set(), set(watching)
                    if kind != "refusal" and asked == ["a", "b"] and not quick.promoted.done():
                        quick.promote()
                        return {quick.promoted}, set()
                    self.fail(f"unexpected idle at {clock.now} after {asked}")
                self.start.side_effect = bad_start
                with patch.object(roundloop, "time", clock), patch.object(roundloop, "wait", step_wait), \
                        patch.object(gate, "places", return_value=0), \
                        patch.object(helper, "piece", side_effect=bad_piece), \
                        patch.object(helper, "reports", side_effect=reports):
                    self.assertTrue(self.run_chosen(
                        ["a", "b"], fake=lambda *_a, only, **_kw: local.extend(only) or (True, "here"))[0])
                want_asked = ["a", "a", "b"] if kind == "refusal" else ["a", "b"]
                want_local = [] if kind == "refusal" else ["a"]
                want_idles = [(0.0, ["a"]), (gate.GATE_POLL - 1, ["a"])]
                if kind != "refusal":
                    want_idles.append((gate.GATE_POLL, ["a", "b"]))
                self.assertEqual((asked, local, idle_at, clock.now),
                                 (want_asked, want_local, want_idles, gate.GATE_POLL))

    def test_a_later_helper_offer_can_start_more_before_completion(self):
        self.machine(places=0)
        self.seed_times(dict.fromkeys("abcd", 10))
        room, real_wait = self.start.side_effect, roundloop.wait
        self.enterContext(patch.object(roundloop, "CHOSEN_STOP_POLL", 0.01))

        def offer(count, *args, **kw):
            away, why = room(*args, **kw)
            away.count = count
            return away, why

        def run_case(tests, start, piece, *, ready=None, on_idle=None, on_done=None,
                     local_places=0, finish=None, fake=None, fits=True, wait_fn=None):
            quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
            clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now, time=time.time)
            prev, ticks = None, 0
            def waiter(watching, **kw):
                nonlocal prev, ticks
                if kw.get("return_when") != roundloop.FIRST_COMPLETED:
                    return real_wait(watching, **kw)
                ticks += 1
                self.assertLessEqual(ticks, 24, f"wait loop exceeded limit at {clock.now}")
                requests = frozenset(watching) - {quick.promoted}
                mode = ready(clock, requests, prev) if (requests and ready) else False
                done, pending = (real_wait(watching, timeout=15 if mode is True else 0,
                                           return_when=roundloop.FIRST_COMPLETED)
                                 if requests else (set(), set(watching)))
                if done:
                    prev = requests - done
                    if on_done:
                        on_done(clock, done)
                    return done, pending
                if not requests or (mode is False and requests == prev):
                    clock.now += gate.GATE_POLL
                    if on_idle:
                        on_idle()
                prev = requests or None
                return set(), set(watching)
            places = local_places if callable(local_places) else lambda *_: local_places
            wait_patch = (lambda w, **k: wait_fn(clock, quick, w, **k)) if wait_fn else waiter
            with patch.object(roundloop, "time", clock), patch.object(gate, "places", side_effect=places), \
                    patch.object(roundloop, "wait", wait_patch), \
                    patch.object(helper, "start", side_effect=lambda *a, **k: start(clock, *a, **k)), \
                    patch.object(helper, "piece", side_effect=piece), \
                    (patch.object(helper, "finish", side_effect=finish) if finish else nullcontext()):
                self.assertTrue(self.run_chosen(tests, fits=fits, fake=self.fail if fake is None else fake)[0])
            return clock.now

        # Empty initially then 3/2/1 starts all three before any finishes; single place and refusal keep GATE_POLL.
        for kind, tests, offers, want, want_now in (
                ("three", ["a", "b", "c"], [3, 2, 1], ["a", "b", "c"], 0.0),
                ("one", ["a", "b"], [1, 1], ["a", "b"], gate.GATE_POLL),
                ("full", ["a", "b", "c"], [3, None, 2, 1], ["a", "b", "b", "c"], gate.GATE_POLL)):
            with self.subTest(kind=kind):
                it, asked, settled = iter(offers), [], threading.Semaphore(0)
                meet, started, refused = threading.Barrier(len(tests), timeout=15), 0, False
                def start_offers(_clock, *args, **kw):
                    nonlocal refused
                    asked.append(kw["files"]["AK_ONLY"].strip())
                    if (count := next(it, 1)) is None:
                        refused = True
                        settled.release()
                        return None, "machine full"
                    return offer(count, *args, **kw)
                def ready_offers(_clock, requests, prev):
                    nonlocal started, refused
                    if started < len(tests) and requests != prev:
                        self.assertTrue(settled.acquire(timeout=15))
                        if refused:
                            refused = False
                            return True
                        started += 1
                    return started == len(tests)
                now = run_case(tests, start_offers,
                               lambda *_a: (settled.release(), meet.wait(), ["true"])[2], ready=ready_offers)
                self.assertEqual((asked, now), (want, want_now))
                if kind == "three":
                    self.assertTrue(history.check_passed(self.run_id, "chosen", self.head))

        # Spare-room wake preserves local precedence for pending, fallback, and unanswered siblings.
        for mode, want_asked, want_local, want_now in (
                ("pending", ["a"], ["b"], 0.0),
                ("fallback", ["a", "b"], ["a"], gate.GATE_POLL),
                ("unanswered", ["a", "b"], ["b"], gate.GATE_POLL)):
            with self.subTest(kind=f"local_{mode}"):
                asked, local, step = [], [], 0
                first, sent, started, ran_here = (threading.Event() for _ in range(4))
                def start_local(_clock, *args, **kw):
                    name = kw["files"]["AK_ONLY"].strip()
                    asked.append(name)
                    if mode == "unanswered" and name == "b":
                        sent.set()
                        self.assertTrue(ran_here.wait(15))
                        return None, "machine full"
                    if mode == "unanswered" and name == "a":
                        first.set()
                        self.assertTrue(sent.wait(15))
                    return offer(1 if mode == "fallback" and name == "a" else 3, *args, **kw)
                def piece_local(away, *_):
                    if mode == "fallback" and away.tests == ["a"]:
                        return ["false"]
                    started.set()
                    self.assertTrue(ran_here.wait(15))
                    return ["true"]
                def ready_local(clock, requests, prev):
                    nonlocal step
                    if mode == "fallback" and step == 0:
                        step = 1
                        return True
                    if mode == "unanswered" and step < 2:
                        if step == 0:
                            self.assertTrue(first.wait(15))
                            clock.now, step = gate.GATE_POLL, 1
                        else:
                            self.assertTrue(started.wait(15))
                            step = 2
                        return None
                    self.assertTrue(started.wait(15))
                    return (prev is not None and requests != prev) or ran_here.is_set()
                now = run_case(["a", "b"], start_local, piece_local, ready=ready_local,
                               local_places=lambda *_: int(started.is_set()),
                               fake=lambda *_a, only, **_k: (local.extend(only), ran_here.set(), (True, "here"))[2])
                self.assertEqual((asked, local, now), (want_asked, want_local, want_now))

        # A cancelled ask that started locally meanwhile drops its late multi-place answer without waking.
        with self.subTest(kind="cancel"):
            in_start, finish_a, dropped, local_a, b_in_start, release = (threading.Event() for _ in range(6))
            asked, local, ran_piece, stage = [], [], [], 0
            def start_cancel(_clock, *args, **kw):
                name = kw["files"]["AK_ONLY"].strip()
                asked.append(name)
                if name == "a":
                    in_start.set()
                    self.assertTrue(finish_a.wait(15))
                    return offer(3, *args, **kw)
                if name == "b":
                    b_in_start.set()
                    self.assertTrue(release.wait(15))
                return None, "machine full"
            def wait_cancel(_clock, quick, watching, **kw):
                nonlocal stage
                if kw.get("return_when") != roundloop.FIRST_COMPLETED:
                    return real_wait(watching, **kw)
                stage += 1
                if stage == 1:
                    self.assertTrue(in_start.wait(15))
                    quick.promote()
                    return {quick.promoted}, set(watching) - {quick.promoted}
                if stage == 2:
                    self.assertTrue(local_a.wait(15) and b_in_start.wait(15))
                    finish_a.set()
                    self.assertTrue(dropped.wait(15))
                    return set(), set(watching)
                if stage == 3:
                    self.assertEqual(asked, ["a", "b"])
                    release.set()
                return real_wait(watching, timeout=15, return_when=roundloop.FIRST_COMPLETED)
            now = run_case(["a", "b", "c"], start_cancel,
                           lambda a, *_: ran_piece.append(a.tests[0]) or ["true"],
                           finish=lambda a: (dropped.set() if a.tests == ["a"] else None) or {},
                           fake=lambda *_a, only, **_k: (
                               local.extend(only), local_a.set() if only == ["a"] else None,
                               self.assertTrue(release.wait(15)) if only == ["a"] else None, (True, "here"))[3],
                           fits=False, wait_fn=wait_cancel)
            self.assertEqual((sorted(local), ran_piece, dropped.is_set(), now), (["a", "b", "c"], [], True, 0.0))

        # Overlapping slow asks: A accepts (3) -> C (1); B then accepts (2) -> D before the next poll.
        with self.subTest(kind="overlap"):
            in_start, release = ({k: threading.Event() for k in "ab"} for _ in range(2))
            in_piece = {k: threading.Event() for k in "abcd"}
            asked, meet, step, quotes = [], threading.Barrier(4, timeout=15), 0, {"a": 3, "b": 2, "c": 1, "d": 1}
            def start_overlap(_clock, *args, **kw):
                name = kw["files"]["AK_ONLY"].strip()
                asked.append(name)
                if name in in_start:
                    in_start[name].set()
                    self.assertTrue(release[name].wait(15))
                return offer(quotes[name], *args, **kw)
            def ready_overlap(clock, requests, prev):
                nonlocal step
                if step == 4:
                    return True
                if step == 0:
                    self.assertTrue(in_start["a"].wait(15))
                    clock.now, step = gate.GATE_POLL, 1
                elif requests != prev:
                    if step == 1:
                        self.assertTrue(in_start["b"].wait(15))
                        release["a"].set()
                    elif step == 2:
                        self.assertTrue(in_piece["c"].wait(15))
                        release["b"].set()
                    self.assertTrue(in_piece["abd"[step - 1]].wait(15))
                    step += 1
                    return step == 4
                return False
            now = run_case(["a", "b", "c", "d"], start_overlap,
                           lambda a, *_: (in_piece[a.tests[0]].set(), meet.wait(), ["true"])[2],
                           ready=ready_overlap)
            self.assertEqual((asked, now), (["a", "b", "c", "d"], gate.GATE_POLL))

        # Stale multi-place quotes returning FULL must not chain-retry within one poll,
        # while ordinary retries still succeed on the next poll.
        with self.subTest(kind="stale_full"):
            asked, poll0_count, poll1_seen, full_done = [], 0, 0, 0
            go, in_piece = ({k: threading.Event() for k in "abc"} for _ in range(2))
            allow = {k: threading.Event() for k in "bc"}
            poll1_quotes, poll1_entered, meet = iter([3, 2, 1]), threading.Semaphore(0), threading.Barrier(3, timeout=15)
            release_poll0 = lambda: [ev.set() for ev in (*go.values(), *allow.values())]    # noqa: E731
            def start_stale(clock, *args, **kw):
                nonlocal poll0_count
                name, at = kw["files"]["AK_ONLY"].strip(), clock.now
                asked.append((at, name))
                if at < gate.GATE_POLL:
                    poll0_count += 1
                    if poll0_count > 3:
                        release_poll0()
                        return None, "machine full"
                    if name in allow:
                        go["a" if name == "b" else "b"].set()
                        self.assertTrue(allow[name].wait(15))
                away, why = offer(2 if at < gate.GATE_POLL else next(poll1_quotes, 1), *args, **kw)
                away.poll0 = at < gate.GATE_POLL
                return away, why
            def piece_stale(away, *_):
                if away.poll0:
                    in_piece[away.tests[0]].set()
                    self.assertTrue(go[away.tests[0]].wait(15))
                    return ["sh", "-c", f"exit {helper.FULL}"]
                poll1_entered.release()
                meet.wait()
                return ["true"]
            def ready_stale(clock, requests, prev):
                nonlocal poll1_seen
                if clock.now >= gate.GATE_POLL:
                    if requests != prev and poll1_seen < 3:
                        self.assertTrue(poll1_entered.acquire(timeout=15))
                        poll1_seen += 1
                    return poll1_seen == 3
                if full_done in (1, 2) and not allow[name := "b" if full_done == 1 else "c"].is_set():
                    allow[name].set()
                    self.assertTrue(in_piece[name].wait(15))
                    return None
                if in_piece["c"].is_set():
                    go["c"].set()
                    return True
                if (prev is not None and requests != prev and len(requests) > 1) or poll0_count > 3:
                    return True
                self.assertTrue(in_piece["abc"[full_done]].wait(15))
                return (release_poll0(), True)[1] if requests == prev else False
            def count_full(clock, done):
                nonlocal full_done
                if clock.now < gate.GATE_POLL:
                    full_done += sum(1 for f in done if f.result() is None)
            now = run_case(["a", "b", "c"], start_stale, piece_stale,
                           ready=ready_stale, on_idle=release_poll0, on_done=count_full)
            self.assertEqual(([n for at, n in asked if at < gate.GATE_POLL],
                              [n for at, n in asked if at >= gate.GATE_POLL], now),
                             (["a", "b", "c"], ["a", "b", "c"], gate.GATE_POLL))

    def test_two_there_one_here_and_only_the_local_retry_decides(self):
        self.machine(places=3)
        self.seed_times({"a": 10, "b": 10, "full": 10})
        meet = threading.Barrier(3, timeout=15)
        local, run = [], gate.run_done_when
        def piece(away, *_):
            meet.wait()
            return ["sh", "-c", f"exit {helper.LOST}" if away.tests == ["b"] else "true"]
        self.piece.side_effect = piece
        def here(*args, **kw):
            local.extend(kw["only"])
            if kw["only"] == ["full"]:
                meet.wait()
            return run(*args, **kw)
        (self.repo / "suite.sh").write_text('cp "$AK_ONLY" "$AK_RAN"\n')
        self.assertTrue(self.run_chosen(["a", "b", "full"], cpus=3, fits=False, fake=here)[0])
        self.assertEqual(local, ["full", "b"])
        self.assertIn("chosen tests 1/3 on acme", self.said)
        self.assertIn("chosen tests 3/3 runs here: machine full", self.said)
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT place, exit, split_id FROM checks WHERE kind='chosen' ORDER BY rowid").fetchall()
        self.assertEqual(len(rows), 4)
        self.assertEqual([(place == "acme", code) for place, code, sid in rows if sid.endswith(":2/3")],
                         [(True, helper.LOST), (False, 0)])
        self.assertTrue(history.check_passed(self.run_id, "chosen", self.head))

    def test_a_remote_timeout_leaves_the_local_run_its_limit(self):
        self.machine()
        clock = SimpleNamespace(now=0, monotonic=lambda: clock.now, time=time.time)
        def timeout(*_args, **_kw):
            clock.now = 60
            return worker.TIMEOUT, "", True
        with patch.object(roundloop, "time", clock), patch.object(worker, "limited", timeout), \
                patch.object(gate, "run_done_when", return_value=(True, "local")) as here:
            self.assertEqual(self.run_chosen(["a"]), (True, "local"))
            self.assertEqual(here.call_args.args[4], 60)

    def test_only_a_clean_complete_report_counts(self):
        self.machine()
        tests = ["a", "b"]

        def retry(code, reports, lost=()):
            def report(away, _, name):
                if name in lost:
                    return None
                return away.tests if name == "ran" else []
            with self.subTest(code=code, reports=reports, lost=lost), \
                    patch.object(helper, "reports", return_value=reports), patch.object(helper, "failed", report), \
                    patch.object(worker, "limited", return_value=(code, "", False)), \
                    patch.object(gate, "run_done_when", return_value=(False, "local")) as here:
                self.assertEqual(self.run_chosen(tests, cpus=1), (False, "local"))
                self.assertFalse(history.check_passed(self.run_id, "chosen", self.head))
                here.assert_called_once()
                self.assertEqual(here.call_args.kwargs["only"], ["a", "b"])

        for code in (1, helper.SHORT, helper.FULL):
            retry(code, self.reports(tests))
        retry(0, self.reports(["a"]))
        for name in ("failed", "flaky", "absent"):
            retry(0, self.reports(tests, **{name: b"b"}))
        for lost in (("ran", "failed", "not-there", "flaky"), ("ran",), ("flaky",)):
            retry(0, None, lost)

    def test_a_group_refused_there_during_the_review_asks_at_each_look_until_it_has_run_there(self):
        self.machine()
        room = self.start.side_effect
        for exits in ("true", "false"):
            quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
            approve = lambda *_: quick.promoted.done() or quick.promoted.set_result(time.monotonic())    # noqa: E731
            refusals = [(None, "machine full")] * 3
            self.start.side_effect = lambda *args, **kw: refusals.pop() if refusals else room(*args, **kw)
            self.start.reset_mock()
            self.piece.side_effect, self.finish.side_effect = lambda *_: [exits], lambda *_: (approve(), {})[1]
            unasked = threading.Timer(60, approve)    # only ends a hang: a busy host took over 10 s
            self.addCleanup(unasked.cancel)
            unasked.start()
            with self.subTest(exits=exits), patch.object(gate, "GATE_POLL", 0.01), \
                    patch.object(gate, "run_done_when", return_value=(True, "here")) as here:
                self.assertTrue(self.run_chosen(["a"], fits=False)[0])
                self.assertEqual((self.start.call_count, here.call_count), (4, exits == "false"))

    def waiting(self, tests, start, here, **how):
        """Groups the review began without a place for, with a look every 0.05 s."""
        quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        approve = lambda *_: quick.promoted.done() or quick.promoted.set_result(time.monotonic())    # noqa: E731
        unasked = threading.Timer(10, approve)
        self.addCleanup(unasked.cancel)
        unasked.start()
        with patch.object(gate, "GATE_POLL", 0.05), patch.object(roundloop, "CHOSEN_STOP_POLL", 0.02), \
                patch.object(helper, "start", side_effect=lambda *a, **kw: start(approve, *a, **kw)):
            self.assertTrue(self.run_chosen(tests, fits=False, fake=here, **how)[0])

    def test_an_approved_group_starts_here_while_it_asks_and_the_late_answer_is_dropped(self):
        self.machine(places=0)
        ended, dropped, useful = threading.Event(), threading.Event(), []
        self.finish.side_effect = lambda *_: dropped.set()
        def start(approve, *_a, **kw):
            useful.append(kw["useful"]("acme"))
            approve()
            ended.wait(15)    # a machine asleep: nothing here waits for it
            useful.append(kw["useful"]("acme"))
            return SimpleNamespace(alias="acme", tests=["true"]), ""
        self.waiting(["a"], start, lambda *_a, **_kw: (True, "here"))
        self.assertFalse(dropped.is_set())
        ended.set()
        self.assertTrue(dropped.wait(15))
        self.assertEqual(useful, [True, False])
        self.piece.assert_not_called()

    def test_a_group_whose_room_there_went_as_it_started_asks_again(self):
        self.machine()
        exits = [helper.FULL, 0]
        self.piece.side_effect = lambda *_: ["sh", "-c", f"exit {exits.pop(0)}"]
        with patch.object(suite_times, "selected") as read:
            self.waiting(["a"], lambda _approve, *a, **kw: self.start(*a, **kw), self.fail)
            read.assert_not_called()
        self.assertEqual((exits, self.start.call_count), ([], 2))

    def test_a_refused_ask_leaves_the_wait_here_on_the_limit(self):
        self.machine(places=0)
        self.seed_times({"a": 10, "b": 10})
        now, limits, asked, ended = [0.0], {}, threading.Semaphore(0), threading.Event()
        def start(*_a, **_kw):
            asked.release()
            return None, "machine full"
        def here(*args, only, **_kw):
            limits[only[0]] = args[4]
            if only == ["a"]:
                now[0] = 50.0
                for _ in range(3):    # the third is sent once the first two are read
                    self.assertTrue(asked.acquire(timeout=15))
                ended.set()
            return True, "here"
        self.enterContext(patch.object(helper, "start", side_effect=start))
        with patch.object(roundloop, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time)), \
                patch.object(gate, "GATE_POLL", 0), patch.object(roundloop, "CHOSEN_STOP_POLL", 0.02):
            self.assertTrue(self.run_chosen(["a", "b"], fits=lambda *_a, **_kw: ended.is_set(), fake=here)[0])
        self.assertEqual(limits, {"a": 60, "b": 10})

    def test_each_ask_knows_what_broke_on_a_machine_before(self):
        tried = []
        def start(approve, *_a, prepared, **_kw):
            tried.append(dict(prepared))
            prepared["acme", "image"] = time.monotonic() + 60, 1
            if len(tried) == 3:
                approve()
            return None, "machine broke"
        self.machine()
        self.waiting(["a"], start, lambda *_a, **_kw: (True, "here"))
        self.assertEqual([len(broke) for broke in tried[:3]], [0, 1, 1])

    def test_stop_during_send_and_review_cancel_during_run(self):
        self.machine()
        quick = roundloop._QuickTests(self.lp, None, self.head)
        self.lp.quick = quick
        limited = worker.limited
        with patch.object(gate, "run_done_when") as here, patch.object(roundloop, "CHOSEN_STOP_POLL", 0.05):
            self.piece.side_effect = lambda *_: ["sleep", "30"]
            with patch.object(worker, "limited", side_effect=lambda *a, **kw:
                              limited(*a, on_spawn=quick.cancel, **kw)), self.assertRaises(record.StopRequested):
                self.run_chosen(["a"])
            self.finish.assert_called_once()
            self.piece.reset_mock()
            self.lp.quick = None
            def stop(*_a, **_kw):
                record.save_state(self.run_dir, {**self.state, "state": "stopped"})
                return SimpleNamespace(alias="acme"), ""
            self.start.side_effect = stop
            with self.assertRaises(record.StopRequested):
                self.run_chosen(["b"])
            self.piece.assert_not_called()
            self.assertEqual(self.finish.call_count, 2)
            here.assert_not_called()

    def _observed(self, body):
        tail = f'; tok=${{slot#admit=}}; {body}'
        return piece_activity.Command(["bash", "-c", "slot=image" + tail], "slot=", tail)

    def _until(self, check, timeout=15):
        deadline = time.monotonic() + timeout
        while not (value := check()):
            self.assertLess(time.monotonic(), deadline, self.said)
            time.sleep(0.01)
        return value

    def _task(self):
        return menu.task_projection(record.read_state(self.run_dir), run_dir=self.run_dir)

    def _lit(self):
        task = self._task()
        return task if "acme" in task.reason else None

    def test_reviewer_backoff_shows_the_helper_and_its_local_retry_but_not_the_queue(self):
        self.machine(1)
        self.state.update(step="reviewer", step_at=time.time(), slot_started_at=time.time(), slot_waiting=False)
        record.save_state(self.run_dir, self.state)
        quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        queued = threading.Event()
        lose, local, release = [self.sync / name for name in ("lose", "local", "release")]
        self.piece.return_value = self._observed(
            f'printf "\\0%s\\n" "$tok"; until test -e {lose}; do sleep .02; done; exit {helper.LOST}')
        (self.repo / "suite.sh").write_text(
            f'touch {local}; until test -e {release}; do sleep .02; done; cat "$AK_ONLY" > "$AK_RAN"\n')

        def waiting():
            task = self._task()
            self.assertEqual((task, task.reason, task.since), ((1, "waiting"), "waiting to retry", since))
            self.assertEqual(activity.current(self.run_dir), [])

        with patch.object(gate, "places", side_effect=lambda *_: queued.set() or 0), \
                beside_review.check("chosen", lambda: self.run_chosen(["a"], cpus=1),
                                    run_id=self.run_id, cancel=quick.cancel) as start:
            join = start()
            since = time.time()
            wait, _, _ = turns.mark_wait(self.run_dir, 300, during=retry_slot.backoff)
            with wait:
                try:
                    self.assertEqual(self._until(self._lit), (1, "moving"))
                    lose.touch()
                    self.assertTrue(queued.wait(15))
                    waiting()
                    quick.promote()
                    self._until(local.exists)
                    here = self._task()
                    self.assertEqual(here, (1, "moving"))
                    self.assertEqual(here.reason, f"running tests on {history.machine_name()}")
                    self.assertIsNotNone(here.since)
                finally:
                    lose.touch()
                    release.touch()
                self.assertTrue(join()[0], self.said)
                waiting()

    def test_frozen_local_chosen_test_leaves_the_reviewer_visible_until_cancelled(self):
        self.machine(1)
        quick = self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        record.save_state(self.run_dir, dict(self.state, step="reviewer", step_at=time.time()))
        started = self.sync / "started"
        (self.repo / "suite.sh").write_text(f"touch {started}; exec sleep 30\n")
        with patch.object(gate, "places", return_value=1), patch.object(roundloop, "CHOSEN_STOP_POLL", 0.02), \
                ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.run_chosen, ["full"], cpus=1)
            try:
                self._until(started.exists)
                with patch.object(host, "frozen_cgroup", side_effect=lambda pid: pid != os.getpid()):
                    self.assertEqual(self._task().reason, "reviewing")
                    turns.mark_wait(self.run_dir, 300)
                    self.assertEqual(self._task(), (1, "waiting"))
                self.assertEqual(self._task(), (1, "moving"))
            finally:
                quick.cancel()
            with self.assertRaises(record.StopRequested):
                job.result()
        self.assertEqual((self._task(), activity.current(self.run_dir)), ((1, "waiting"), []))

    def test_admitted_helper_command_lights_backed_off_reviewer_without_hiding_a_working_one(self):
        self.machine(1)
        real_start = self.start.side_effect
        for backed_off in (True, False):
            with self.subTest(backed_off=backed_off):
                state = {**self.state, "step": "reviewer", "step_at": time.time()}
                if backed_off:
                    state["transient_wait"] = {"pid": state["pid"], "since": time.time(), "until": time.time() + 300}
                record.save_state(self.run_dir, state)
                in_start, go_start = threading.Event(), threading.Event()
                self.start.side_effect = lambda *a, **kw: (in_start.set(), go_start.wait(15), real_start(*a, **kw))[2]
                queued, admit, started, release = [self.sync / f"{backed_off}-{n}" for n in ("q", "a", "s", "r")]
                self.piece.return_value = self._observed(
                    f'echo $$ > {queued}; until test -e {admit}; do sleep .02; done; '
                    f'printf "\\0%s\\n" "$tok"; echo "PASS  a (2s)" >&2; echo $$ > {started}; '
                    f'until test -e {release}; do sleep .02; done')
                want_idle = (1, "waiting") if backed_off else (1, "moving")
                with ThreadPoolExecutor(1) as pool:
                    job = pool.submit(self.run_chosen, ["a"], cpus=1, fake=self.fail)
                    try:
                        self.assertTrue(in_start.wait(15))
                        setup = self._task()
                        self.assertEqual((setup, activity.current(self.run_dir)), (want_idle, []))
                        if not backed_off:
                            self.assertIn("reviewing", setup.reason)
                        go_start.set()
                        self._until(lambda: queued.exists() and not job.done())
                        before = self._task()
                        self.assertEqual((before, activity.current(self.run_dir)), (want_idle, []))
                        if not backed_off:
                            self.assertIn("reviewing", before.reason)
                        admit.touch()
                        self._until(lambda: started.exists() and not job.done())
                        during = self._until(self._lit)
                        self.assertEqual(during, (1, "moving"))
                        self.assertIsNotNone(during.since)
                    finally:
                        go_start.set(); admit.touch(); release.touch()
                    self.assertTrue(job.result()[0], self.said)
                self.assertEqual((self._task(), activity.current(self.run_dir)), (want_idle, []))
        with closing(sqlite3.connect(history.path())) as db:
            recorded = db.execute("SELECT selected_times FROM checks WHERE kind='chosen' AND place='acme'").fetchall()
        self.assertTrue(recorded and all(row[0] is not None for row in recorded), recorded)

    def test_overlapping_helper_groups_keep_siblings_lit_within_four_threads_and_slow_capacity(self):
        self.machine(2)
        self.seed_times({"a": 10, "b": 10})
        state = {**self.state, "step": "reviewer",
                 "transient_wait": {"pid": self.state["pid"], "since": time.time(), "until": time.time() + 300}}
        record.save_state(self.run_dir, state)
        got = {k: self.sync / f"got-{k}" for k in "ab"}
        rel = {k: self.sync / f"rel-{k}" for k in "ab"}
        self.piece.side_effect = lambda away, *_: self._observed(
            f'printf "\\0%s\\n" "$tok"; touch {got[away.tests[0]]}; '
            f'until test -e {rel[away.tests[0]]}; do sleep .02; done')
        real_start, cap = threading.Thread.start, threading.active_count() + 5    # driver + 2 groups + 2 watchdogs
        def bounded_start(thread):
            if threading.active_count() >= cap:
                raise RuntimeError("can't start new thread")
            return real_start(thread)
        with patch.object(threading.Thread, "start", bounded_start), ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.run_chosen, ["a", "b"], cpus=2, fake=self.fail)
            try:
                self._until(lambda: got["a"].exists() and got["b"].exists())
                self._until(lambda: len(activity.current(self.run_dir)) == 2)
                rel["a"].touch()
                self._until(lambda: len(activity.current(self.run_dir)) == 1)
                still = self._task()
                self.assertEqual((still, "acme" in still.reason), ((1, "moving"), True))
            finally:
                rel["a"].touch(); rel["b"].touch()
            self.assertTrue(job.result()[0], self.said)
        self.assertEqual((self._task(), activity.current(self.run_dir)), ((1, "waiting"), []))

        # A scheduler blocked in capacity checks never delays an admitted helper's publication.
        self.machine(1)
        self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        in_cap, go_cap = threading.Event(), threading.Event()
        got_c, rel_c = self.sync / "got-c", self.sync / "rel-c"
        self.piece.side_effect = None
        self.piece.return_value = self._observed(
            f'printf "\\0%s\\n" "$tok"; touch {got_c}; until test -e {rel_c}; do sleep .02; done')
        self.finish.side_effect = lambda *_: self.lp.quick.promote() or {}
        with patch.object(gate, "places", side_effect=lambda *_: (in_cap.set(), go_cap.wait(15), 0)[2]), \
                ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.run_chosen, ["a", "b"], fake=lambda *a, **kw: (True, "local"))
            try:
                self.assertTrue(in_cap.wait(15))
                self._until(got_c.exists)
                self.assertEqual(self._until(self._lit), (1, "moving"))
            finally:
                rel_c.touch(); go_cap.set()
            self.assertTrue(job.result()[0], self.said)
        self.assertEqual(activity.current(self.run_dir), [])

    def test_helper_display_ignores_dropped_late_asks_stale_slots_and_slow_failed_writes(self):
        # A slot change before or during a late ask cannot light the new slot.
        self.machine(places=0)
        state = {**self.state, "step": "reviewer", "slot_started_at": 10.0,
                 "transient_wait": {"pid": self.state["pid"], "since": time.time(), "until": time.time() + 300}}
        record.save_state(self.run_dir, state)
        self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        real_start = self.start.side_effect
        self.start.side_effect = lambda *a, **kw: (
            record.save_state(self.run_dir, {**state, "slot_started_at": 20.0}), real_start(*a, **kw))[1]
        started, release = self.sync / "stale-s", self.sync / "stale-r"
        self.piece.return_value = self._observed(
            f'printf "\\0%s\\n" "$tok"; touch {started}; until test -e {release}; do sleep .02; done')
        with patch.object(gate, "places", return_value=0), patch.object(gate, "GATE_POLL", 0.01), \
                patch.object(roundloop, "CHOSEN_STOP_POLL", 0.02), ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.run_chosen, ["a"], cpus=1, fake=self.fail)
            try:
                self._until(started.exists)
                self.assertEqual((self._task(), activity.current(self.run_dir)), ((1, "waiting"), []))
            finally:
                release.touch()
            self.assertTrue(job.result()[0], self.said)

        # A late answer dropped because the group already started locally never opens a report.
        self.lp.quick = roundloop._QuickTests(self.lp, None, self.head)
        record.save_state(self.run_dir, state)
        ended, dropped = threading.Event(), threading.Event()
        self.finish.side_effect = lambda *_: dropped.set() or {}
        def late_start(*a, **kw):
            self.lp.quick.promote()
            ended.wait(15)
            return real_start(*a, **kw)
        with patch.object(helper, "start", side_effect=late_start), \
                patch.object(activity, "progress") as opened, \
                patch.object(gate, "GATE_POLL", 0.01), patch.object(roundloop, "CHOSEN_STOP_POLL", 0.02):
            self.assertTrue(self.run_chosen(["a"], fits=False, fake=lambda *a, **kw: (True, "here"))[0])
            ended.set()
            self.assertTrue(dropped.wait(15))
            opened.assert_not_called()

        # A slow failed show() never times out an already-finished SSH client or hides stopping a hung one.
        self.machine(1)
        self.lp.quick, self.lp.done_when_limit = None, 0.4
        done_file, pid_file = self.sync / "fast-done", self.sync / "hung-pid"
        self.piece.return_value = self._observed(f'printf "\\0%s\\n" "$tok"; echo "PASS  a (2s)" >&2; touch {done_file}')
        @contextmanager
        def slow_fast(*_a, **_kw):
            def show(**_fields):
                self._until(done_file.exists); time.sleep(0.6); raise OSError("slow failed write")
            yield show
        with patch.object(activity, "progress", slow_fast), patch.object(roundloop, "CHOSEN_STOP_POLL", 0.05):
            self.assertTrue(self.run_chosen(["a"], cpus=1, fake=self.fail)[0], self.said)

        self.piece.return_value = self._observed(f'printf "\\0%s\\n" "$tok"; echo $$ > {pid_file}; exec sleep 30')
        @contextmanager
        def slow_hung(*_a, **_kw):
            def show(**_fields):
                self._until(lambda: pid_file.exists() and pid_file.read_text().strip())
                self._until(lambda: not host.alive(int(pid_file.read_text().strip())))
                raise OSError("slow failed write")
            yield show
        with patch.object(activity, "progress", slow_hung), patch.object(roundloop, "CHOSEN_STOP_POLL", 0.05):
            self.assertEqual(self.run_chosen(["a"], cpus=1, fake=lambda *a, **kw: (True, "local")), (True, "local"))
        self.assertTrue(any("stopped at its limit" in s for s in self.said), self.said)

        # A slow failed snapshot read never spends the remaining budget (with or without a helper).
        read = record.read_state
        for places in (1, 0):
            self.machine(places)
            self.lp.done_when_limit = 2
            self.piece.return_value = self._observed('printf "\\0%s\\n" "$tok"; echo "PASS  a (2s)" >&2')
            clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now, time=time.time)
            def slow_read(*a, **kw):
                if kw.get("nonblocking"):
                    clock.now = 3.0
                    raise OSError("slow failed snapshot")
                return read(*a, **kw)
            with patch.object(record, "read_state", slow_read), patch.object(roundloop, "time", clock):
                self.assertTrue(self.run_chosen(["a"], cpus=1, fake=lambda *a, **kw: (a[4] == 2, f"{a[4]}"))[0])

        # A stop marked during display setup prevents launching the helper command.
        self.machine(1)
        real_progress = activity.progress
        def stop_during_setup(*a, **kw):
            record.save_state(self.run_dir, {**state, "state": "stopped"})
            return real_progress(*a, **kw)
        with patch.object(activity, "progress", stop_during_setup), \
                patch.object(worker, "limited") as launch, self.assertRaises(record.StopRequested):
            self.run_chosen(["a"], cpus=1, fake=self.fail)
        launch.assert_not_called()
        self.assertEqual(activity.current(self.run_dir), [])


if __name__ == "__main__":
    unittest.main()
