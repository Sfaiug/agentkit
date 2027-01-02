"""A quick test red on `lp.base_sha` too is not held against a change (`roundloop.chosen_tests`).
Offline in-process on Sandbox HOME with real Git, history.db, gate and shell suites."""

from contextlib import closing
import os, shlex, sqlite3, sys, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.hand_in import submitting
from fixtures.notes import Notes
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, history, record, round_tests, roundloop, suite_times, worker

CFG = {"providers": {"a": {}, "b": {}}, "models": {
    "executor": {"harness": "test", "model": "exec", "effort": "medium", "provider": "a"},
    "reviewer": {"harness": "test", "model": "rev", "effort": "medium", "provider": "b"}}}
LOOP = type("Loop", (SimpleNamespace,), {"round_dir": property(lambda s: s.run_dir / f"round-{s.rnd}")})

def runner(addr):
    note = ("import os, socket, subprocess; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).sendto("
            "(subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()+' '+"
            f"' '.join(open(os.environ['AK_ONLY']).read().split())).encode(), {addr!r})")
    return (f"python3 -c {shlex.quote(note)}\ncode=0\nwhile IFS= read -r t; do\n"
            '  [ -f "t/$t" ] || { echo "$t" >>"$AK_NOT_THERE"; echo "$t" >>"$AK_FAILED"; code=1; continue; }\n'
            '  echo "$t" >>"$AK_RAN"; sh "t/$t" || { echo "FAIL  $t broke"; echo "$t" >>"$AK_FAILED"; code=1; }\n'
            'done <"$AK_ONLY"\nexit $code\n')

class TargetRedQuickTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, dict.fromkeys(
            ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"), "") | {"AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.said = Notes()
        self.addCleanup(self.said.close)
        self.repo, self.run_id, self.logs = self.root / "acme", "20260101-0900-fix-a", []
        self.run_dir = config.RUNS / self.run_id
        for d in (self.repo / "t", self.run_dir):
            d.mkdir(parents=True)
        gitcall.git(self.repo, "init", "-q")
        self.base = self.commit({"suite.sh": runner(self.said.address), "t/test_sums": "exit 1\n", "t/test_rows": "exit 0\n"}, "base")
        history.start_run(self.run_id, repo="acme")

    def commit(self, files, msg):
        for name, body in files.items():
            (p := self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
        gitcall.git(self.repo, "add", *files)
        gitcall.git(self.repo, "-c", "user.name=A", "-c", "user.email=a@b", "commit", "--allow-empty", "-qm", msg)
        return gitcall.git(self.repo, "rev-parse", "HEAD")

    def make_lp(self, *, base=None, limit=60):
        base = base or self.base
        state = {"run_id": self.run_id, "title": "fix-a", "state": "running", "repo": str(self.repo), "worktree": str(self.repo),
                 "base_sha": base, "target_sha": base, "round_summaries": [], "executor": "executor", "reviewer": "reviewer", "rounds": 2, **record.process_owner()}
        record.save_state(self.run_dir, state)
        lp = LOOP(cfg=CFG, wt=self.repo, run_dir=self.run_dir, base_sha=base, base="main", upstream="origin/main", scratch=False,
                  body="# fix-a", context="# fix-a", cmds=["true"], once=[], every=[], validation=gitcall.commit_identity(self.repo),
                  done_when_limit=limit, turn_limit=30, rnd=1, rounds=2, executor="executor", reviewer="reviewer", review_sid=None,
                  findings="", state=state, artifacts=set(), save=lambda: record.save_state(self.run_dir, state), write=lambda: None,
                  log=self.logs.append, role=lambda r: r, dir=lambda n: lp.round_dir / n)
        lp.round_dir.mkdir(parents=True, exist_ok=True)
        return lp

    def red_rows(self):
        with closing(sqlite3.connect(history.path())) as db:
            return [r[0] for r in db.execute("SELECT test FROM test_reds WHERE run_id=? AND kind='chosen' AND flaky=0", (self.run_id,))]

    def review_with(self, lp, tests, *, places=1, reviewer=(0, "VERDICT: PASS", None, False)):
        with patch.object(roundloop.turns, "call_retrying", side_effect=submitting(reviewer)), \
                patch.object(round_tests, "chosen", return_value=("bash suite.sh", tests)), \
                patch.object(gate, "places", return_value=places), patch.object(gate, "_piece_fits", return_value=True):
            return roundloop.review(lp, "work", True, "$ true\n[exit 0]")

    def test_all_reds_on_target_keep_pass_and_record_tests_and_commit(self):
        self.base = self.commit({"t/test_sums": "test -f untracked.ok\n"}, "base2")
        self.commit({"t/test_sums": "exit 1\n", "feature.txt": "y\n"}, "fix-a")
        (self.repo / "untracked.ok").write_text("only in wt\n")
        lp = self.make_lp()
        lp.artifacts.add("untracked.ok")
        want = {"commit": self.base, "tests": ["test_sums"], "rest_passed": True}
        self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"]), "PASS")
        self.assertEqual(([s.split()[1:] for s in self.said.since() if s.startswith(self.base)], self.red_rows()),
                         ([["test_sums"]], []))
        self.assertEqual((lp.state["round_summaries"][-1]["target_red"], lp.state["review"]["target_red"]), (want, want))
        self.assertTrue(all("test_sums" in t and self.base in t for t in ("\n".join(self.logs), (lp.round_dir / "donewhen.log").read_text())))

    def test_green_and_mixed_target_reds(self):
        self.base = self.commit({"t/test_sums": "exit 0\n"}, "green-base")
        self.commit({"t/test_sums": "exit 1\n"}, "breaks-sums")
        lp = self.make_lp()
        self.assertEqual((self.review_with(lp, ["test_sums"]), self.red_rows()), ("FAIL", ["test_sums"]))
        self.assertNotIn("target_red", lp.state["round_summaries"][-1])
        self.base = self.commit({"t/test_sums": "exit 1\n", "t/test_rows": "exit 0\n"}, "red-sums-base")
        self.commit({"t/test_rows": "exit 1\n"}, "breaks-rows")
        (log := self.root / "times.log").write_text("PASS  test_sums (10.0s)\nPASS  test_rows (5.0s)\n")
        suite_times.keep(self.repo, log)
        lp = self.make_lp()
        self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"], places=2), "FAIL")
        self.assertEqual(self.red_rows(), ["test_sums", "test_rows"])
        self.assert_mixed_fix(lp)

    def test_reviewer_fails_after_mixed_reds_are_known(self):
        self.commit({"t/test_rows": "exit 1\n"}, "breaks-rows")
        lp, judged, chosen = self.make_lp(), threading.Event(), roundloop.chosen_tests

        def finish(*args, **kw):
            result = chosen(*args, **kw)
            judged.set()
            return result

        def reviewer(*args, **kw):
            self.assertTrue(judged.wait(60))
            return 0, "## Findings\n- t/test_rows:1 - wrong answer - breaks callers\n\nVERDICT: FAIL", None, False

        with patch.object(roundloop, "chosen_tests", side_effect=finish):
            self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"], reviewer=reviewer), "FAIL")
        self.assert_mixed_fix(lp)

    def assert_mixed_fix(self, lp):
        for result in (lp.state["review"], lp.state["round_summaries"][-1]):
            self.assertEqual(result.get("target_red"), {"commit": self.base, "tests": ["test_sums"]})
        seen = []
        with patch.object(roundloop, "execute", side_effect=lambda _l, _r, body, _n: seen.append(body) or "fixed"), \
                patch.object(roundloop, "verify_work", return_value=(True, "$ true\n[exit 0]")), patch.object(roundloop, "review", return_value="PASS"):
            roundloop.rounds(lp)
        self.assertTrue(all(tok in seen[0] for tok in ("test_sums", self.base, "leave them alone", "FAIL  test_rows broke")))

    def test_non_confirming_base_runs_limit_and_stop(self):
        chosen = lambda tests, head, **kw: roundloop.chosen_tests(self.make_lp(**kw), ("bash suite.sh", tests), head)[0]
        self.assertTrue(chosen(["test_rows"], self.commit({"green.txt": "1\n"}, "keep-green")))
        self.assertFalse(any(s.startswith(self.base) for s in self.said.since()))
        added = self.commit({"t/test_new": "exit 1\n"}, "add-red")
        self.assertFalse(chosen(["test_new"], added))
        for label, body in (("skipped", 'echo test_sums >"$AK_FAILED"; exit 1\n'),
                            ("signal", 'echo test_sums >"$AK_RAN"; echo test_sums >"$AK_FAILED"; kill -TERM $$\n')):
            with self.subTest(case=label):
                flag = f"on_head_{label}"
                base = self.commit({"suite.sh": f"if [ -f {flag} ]; then\n{runner(self.said.address)}else\n{body}fi\n"}, f"b-{label}")
                self.assertFalse(chosen(["test_sums"], self.commit({flag: "1\n", "t/test_sums": "exit 1\n"}, f"h-{label}"), base=base))
        real_suite, real_rdw, now, real_time = gate.run_suite, gate.run_done_when, [0.0], roundloop.time
        cut = lambda *a, **k: ((k["seen"].append("test_sums"), k["failures"].append("test_sums")), (1, "", True))[1] if Path(k["cwd"]) != self.repo else real_suite(*a, **k)
        with patch.object(gate, "run_suite", side_effect=cut):
            self.assertFalse(chosen(["test_sums"], added))
        self.said.since()
        clock = type("Clock", (), {"monotonic": staticmethod(lambda: now[0]), "__getattr__": lambda _, n: getattr(real_time, n)})()
        with patch.object(roundloop, "time", clock), patch.object(gate, "run_done_when", side_effect=lambda *a, **k: (real_rdw(*a, **k), now.__setitem__(0, 100.0))[0]):
            self.assertFalse(chosen(["test_sums"], added, limit=60))
        self.assertFalse(any(s.startswith(self.base) for s in self.said.since()))
        note = f"import socket; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).sendto(b'in-base', {self.said.address!r})"
        base = self.commit({"t/test_sums": f"if [ -f on_head ]; then exit 1; fi; python3 -c {shlex.quote(note)}; exec sleep 30\n"}, "slow-base")
        head, lp, seen_base = self.commit({"on_head": "1\n"}, "fast-head"), self.make_lp(base=base), []
        self.said.since()
        def stop_in_base():
            for _ in range(300):
                if "in-base" in self.said.since():
                    seen_base.append(True)
                    return record.save_state(self.run_dir, {**lp.state, "state": "stopped"})
                time.sleep(0.05)
        (t := threading.Thread(target=stop_in_base, daemon=True)).start()
        with patch.object(worker, "ACTIVITY_POLL", 0.05), self.assertRaises(record.StopRequested):
            roundloop.chosen_tests(lp, ("bash suite.sh", ["test_sums"]), head)
        t.join(timeout=5)
        self.assertEqual((seen_base, worker.run_pids(worker.run_marker(self.run_id))), ([True], []))

    def test_exit_zero_and_fail_fast_runners_honor_target_reds(self):
        # Runner exiting 0 while naming test_sums in AK_RAN and AK_FAILED still counts as target red.
        suite = runner(self.said.address).replace("exit $code", "exit 0")
        self.base = self.commit({"suite.sh": suite, "t/test_sums": "exit 1\n", "t/test_rows": "exit 0\n"}, "b-exit0")
        self.commit({"feature.txt": "exit0\n"}, "h-exit0")
        lp = self.make_lp()
        self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"]), "PASS")
        self.assertEqual(lp.state["review"]["target_red"], {"commit": self.base, "tests": ["test_sums"], "rest_passed": True})
        # Fail-fast runner stopping at test_sums runs unreached test_rows without test_sums: PASS when green.
        ff = runner(self.said.address).replace("code=1; }\n", "exit 1; }\n")
        self.base = self.commit({"suite.sh": ff, "t/test_sums": "exit 1\n", "t/test_rows": "exit 0\n"}, "b-ff")
        self.commit({"feature.txt": "ff-pass\n"}, "h-ff-pass")
        lp = self.make_lp()
        self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"]), "PASS")
        self.assertEqual(lp.state["review"]["target_red"], {"commit": self.base, "tests": ["test_sums"], "rest_passed": True})
        # Unreached test_rows cut off: the review lets it pass, but says nothing of it to delivery.
        groups, lp = roundloop._run_chosen_groups, self.make_lp()
        with patch.object(roundloop, "_run_chosen_groups", side_effect=lambda *a, **kw: (
                groups(*a, **kw) if kw["primary"] else (None, "", [], [], a[-1]))):
            self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"]), "PASS")
        self.assertEqual(lp.state["review"]["target_red"], {"commit": self.base, "tests": ["test_sums"]})
        # Fail-fast runner where unreached test_rows is broken by the change fails and excuses test_sums.
        self.commit({"t/test_rows": "exit 1\n"}, "h-ff-fail")
        lp = self.make_lp()
        self.assertEqual(self.review_with(lp, ["test_sums", "test_rows"]), "FAIL")
        self.assertEqual(lp.state["review"]["target_red"], {"commit": self.base, "tests": ["test_sums"]})
        dw = (lp.round_dir / "donewhen.log").read_text()
        self.assertTrue("FAIL  test_rows broke" in dw and "test_sums" in dw)

    def test_malformed_failure_still_checks_representable_failures_on_base(self):
        head = self.commit(
            {"t/test_rows": 'printf "test_rows::bad_\\377\\n" >>"$AK_FAILED"\nexit 1\n'},
            "breaks-rows")
        with patch.object(gate, "places", return_value=1), \
                patch.object(gate, "_piece_fits", return_value=True):
            ok, log = roundloop.chosen_tests(
                self.make_lp(), ("bash suite.sh", ["test_sums", "test_rows"]), head)
        self.assertIs(ok, False)
        self.assertEqual(self.red_rows(), ["test_rows"])
        self.assertIn("target red on ", log)
        # Narrowing a chosen group keeps the enclosing requested file when its failing case is malformed.
        suite = (
            'code=0\nwhile IFS= read -r name; do\n  echo "$name" >>"$AK_RAN"\n  case "$name" in\n'
            '    test_sums) echo "$name" >>"$AK_FAILED"; code=1 ;;\n'
            '    test_rows*) if test -f regression; then printf "test_rows::bad_\\377\\n" '
            '>>"$AK_FAILED"; code=1; fi ;;\n  esac\ndone <"$AK_ONLY"\nexit $code\n')
        self.base = self.commit({"suite.sh": suite}, "known sums failure")
        head = self.commit({"regression": "true"}, "breaks rows")
        with patch.object(gate, "places", return_value=1), \
                patch.object(gate, "_piece_fits", return_value=True):
            ok, _ = roundloop.chosen_tests(
                self.make_lp(), ("bash suite.sh", ["test_sums", "test_rows"]), head)
        self.assertIs(ok, False)


if __name__ == "__main__":
    unittest.main()
