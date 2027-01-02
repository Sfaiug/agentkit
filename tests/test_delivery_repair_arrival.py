"""A newly approved flaky-test repair joins the next full check after a green prefix."""

import fcntl
import json
import os
import shutil
import sqlite3
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from agentkit import config, gate, gitcall, history, host, land, look, record, verification_result
from fixtures.akline import READINGS, SUITE, Line, rules
from fixtures.landing import proven
from fixtures.sandbox import Sandbox

TARGET_TEST = ('s=$(git rev-parse --git-common-dir)\n'
               'if [ -n "${AK_ONLY:-}" ]; then : >"$s/alone"; until [ -e "$s/go" ]; do sleep 0.05; done; exit 0; fi\n'
               '[ ! -f branch8 ] || [ -f fixed ]\n')
HUNG_TEST = ('s=$(git rev-parse --git-common-dir)\n'
             'if [ -f branch8 ] && [ ! -e "$s/hung" ]; then : >"$s/hung"; trap \': >"$s/stopped"; exit 1\' TERM; sleep 40; fi\n')
RED = [1, 0] * gate.WHOLE_AGAIN + [1]     # the exits of a piece red each time by a test that passes alone


class RepairArrivalLine(unittest.TestCase):
    def batch(self, extra=None, linked=False, silence=None):
        line = Line({"t/a.sh": "true\n", "t/b.sh": "true\n", "t/c.sh": "true\n", "t/target.sh": TARGET_TEST, **(extra or {})})
        self.addCleanup(line.close)
        repo = line.home.path / "linked"
        if linked:
            line.rig.git("worktree", "add", "--detach", str(repo), "main")
        updates = {**({"repo": str(repo)} if linked else {}), **({"silence_minutes": silence} if silence is not None else {})}
        for n in range(1, 9):
            line.member({"branch8": "8\n"} if n == 8 else {f"m{n}.txt": f"{n}\n"})
            if updates:
                (p := line.members[-1] / "run.json").write_text(json.dumps({**json.loads(p.read_text()), **updates}))
        return line

    def park_repair(self, line, name, files, **overrides):
        head = line.rig.branch(f"ak/{name}", files)
        tree, d = line.rig.git("rev-parse", f"{head}^{{tree}}"), line.home.path / ".agentkit" / "runs" / name
        d.mkdir(parents=True)
        (d / "task.md").write_text(f"# {name}\n\n## Done when\n```bash\ntrue\n```\n")
        (d / "run.json").write_text(json.dumps({
            "run_id": name, "state": "waiting", "rounds": 3, "scope": "none", "run_depth": 2, "merge_method": "squash",
            "repo": str(line.rig.path), "worktree": str(line.rig.path), "branch": f"ak/{name}", "base": "origin/main", "target": "main",
            "base_sha": line.base, "repair": {"target": "main", "command": "target.sh", "flaky": 1000.0}, "waiting_on": {"line": line.line, "joined": 0.5},
            "review": {"verdict": "PASS", "done_when": True, "passed_head_sha": head, "head_sha": head, "tree_sha": tree}, **overrides}))
        return d

    def run_arrival(self, line, on_alone):
        storage, deadline = line.rig.path / ".git", time.monotonic() + 180
        lander = line.home.spawn("run", "--lander", line.line, env={"AK_HOST_READINGS": READINGS})
        while not (storage / "alone").exists():
            self.assertTrue(lander.poll() is None and time.monotonic() < deadline, line.home.log("spawn-1.err").read_text())
            time.sleep(0.05)
        on_alone()
        (storage / "go").touch()
        self.assertEqual(lander.wait(timeout=300), 0, line.home.log("spawn-1.err").read_text())

    def test_a_fixture_line_starts_proven_for_its_own_split_line_and_repository_alone(self):
        line = Line({})
        self.addCleanup(line.close)
        other = Line({"AGENTS.md": rules("true")}, home=line.home, name="widgets")

        def passed(on, command=SUITE, name=None):
            return verification_result.suite_passed(name or on.line, history.suite_repository(str(on.rig.path)), command)

        with patch.object(config, "HOME", line.home.path / ".agentkit"):
            self.assertTrue(passed(line))
            self.assertFalse(passed(line, f"{SUITE} again"))
            self.assertFalse(passed(line, name=other.line))
            self.assertFalse(passed(other, "true") or passed(other))    # no split, so no history
            line.proven(f"{SUITE} again")
            self.assertTrue(passed(line, f"{SUITE} again") and passed(line))
            line.rig.git("config", "ak.repository", "0123456789ab")
            self.assertFalse(passed(line))
            line.proven(SUITE)
            self.assertTrue(passed(line))
            line.rig.git("config", "ak.suiteRepository", "ba9876543210")
            self.assertFalse(passed(line))
            line.proven(SUITE)
            self.assertTrue(passed(line))
            line.rig.git("config", "ak.suiteRepository", "bad")
            line.proven(f"{SUITE} malformed")
            self.assertTrue(passed(line, f"{SUITE} malformed"))
            line.rig.git("config", "ak.suiteRepository", "ba9876543210")
            line.rig.git("config", "--unset", "ak.repository")
            line.proven(f"{SUITE} unset")
            self.assertTrue(passed(line, f"{SUITE} unset"))
            counted = "sh suite.sh # AK_SHARD_COUNT"
            for n, (text, suite, split) in enumerate((
                    (f"---\nhealth: none\n---\ntests: {SUITE}\n", SUITE, False),
                    (f"---\ntests: {SUITE}\n", SUITE, False),
                    (rules(f"true\ntests: {SUITE}"), SUITE, False),
                    (rules(counted), counted, False),
                    (rules(f"  {SUITE} ").replace("tests:", "  tests:"), SUITE, True),
                    (rules(SUITE).replace("\n", "\r\n"), SUITE, True))):
                with self.subTest(text):
                    self.assertEqual(passed(Line({"AGENTS.md": text}, home=line.home, name=f"gear-{n}"), suite), split)

    def test_eligible_repair_joins_next_pass_after_green_prefix(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                line, repairs = self.batch(linked=linked), []
                self.run_arrival(line, lambda: repairs.append(self.park_repair(line, "repair-target", {"fixed": "1\n"})))
                old_log = min(line.members[7].glob("lander-*.log"), key=lambda p: len(p.name))
                old_tree, runs_dir = old_log.stem.removeprefix("lander-"), line.home.path / ".agentkit" / "runs"
                green = (runs_dir / line.line).with_suffix(".green").read_text()
                self.assertEqual((line.whole(), old_tree in json.loads(green)["red_stacks"]), (2, True))
                self.assertTrue(all("land" in line.verdict(n) for n in range(1, 5))
                                and all(not (line.verdict(n).keys() & {"land", "fix"}) for n in range(5, 9))
                                and {p.name for p in runs_dir.iterdir() if p.is_dir()} == {*(f"fix-{n}" for n in range(1, 9)), "repair-target"}
                                and all("hint" not in (p.read_text() if p.exists() else "") for p in ((runs_dir / line.line).with_suffix(s) for s in (".green", ".passes"))))
                second = line.land()
                self.assertEqual((second.code, line.whole(), old_log.exists()), (0, 3, True), second.out + second.err)
                self.assertTrue("land" in json.loads((repairs[0] / "run.json").read_text())["waiting_on"] and line.verdict(8)["land"] != old_tree
                                and all("land" in line.verdict(n) and "fix" not in line.verdict(n)
                                        and "repair-target" in line.verdict(n)["after"] for n in range(5, 9)))

    def test_a_stopped_run_in_the_stack_ends_its_check_before_the_whole_retry(self):
        for n in (8, 3):
            with self.subTest(stopped=n):
                line = self.batch()
                with patch.object(config, "HOME", line.home.path / ".agentkit"):
                    history._write(lambda db: db.executemany("INSERT INTO runs (run_id) VALUES (?)", [(m.name,) for m in line.members]))
                def stop():
                    p = line.members[n - 1] / "run.json"
                    p.write_text(json.dumps({**json.loads(p.read_text()), "state": "stopped"}))
                self.run_arrival(line, stop)
                with closing(sqlite3.connect(line.home.path / ".agentkit" / "history.db")) as db:
                    (outcome, ended, after, through), *_ = db.execute(
                        "SELECT outcome, finished_at, after_check, through_check FROM landing_decisions WHERE decision='check' AND run_id LIKE 'fix-%' ORDER BY rowid").fetchall()
                    exits = [code for code, in db.execute("SELECT exit FROM checks WHERE rowid > ? AND rowid <= ?", (after, through))]
                pieces = max(int(run[1].split("/")[1]) for run in line.runs() if run[0] == "piece")
                # its red piece whole, then its named test alone, and no go after
                self.assertEqual((outcome, ended is not None, sorted(exits)), (None, True, [0] * pieces + [1]))
                self.assertFalse({"fix", "land"} & line.verdict(n).keys())
                self.assertTrue(all("fix" not in line.verdict(i) for i in range(1, 8)))
                if n == 8:
                    self.assertTrue(all("land" in line.verdict(i) for i in range(1, 8)))

    def test_still_failing_combined_stack_stays_rejected(self):
        line = self.batch({"t/combo.sh": "! { [ -f branch8 ] && [ -f fixed ]; }\n"})
        self.run_arrival(line, lambda: self.park_repair(line, "repair-target", {"fixed": "1\n"}))
        self.assertTrue((line.whole(), "fix" in line.verdict(8), line.land().code) == (2, False, 0)
                        and "fix" in line.verdict(8) and all("land" in line.verdict(n) for n in range(5, 8)))

    def test_ineligible_absent_and_interrupted_keep_ordinary_attribution(self):
        for mode in ("absent", "ineligible", "silence"):
            with self.subTest(mode=mode):
                line = self.batch({"t/a.sh": HUNG_TEST} if mode == "silence" else None, silence=0.04 if mode == "silence" else None)
                def on_alone():
                    if mode == "silence":
                        self.park_repair(line, "repair-target", {"fixed": "1\n"})
                    elif mode == "ineligible":
                        for name, f, ov in (("r-other", "u", {"repair": {"target": "main", "command": "other.sh", "flaky": 1000.0}}),
                                            ("r-active", "a", {"pid": os.getpid(), "process_identity": host.process_identity(os.getpid())}),
                                            ("r-fail", "r", {"review": {"verdict": "FAIL", "head_sha": line.base}}),
                                            ("r-norev", "c", {"checks_only": True, "review": {"verdict": "PASS", "head_sha": line.base, "no_review": True, "reviewer": None}}),
                                            ("r-badsha", "s", {"review": {"verdict": "PASS", "head_sha": "missing-review-expression"}}),
                                            ("r-ghost", "g", {"review": {"verdict": "PASS", "head_sha": "f" * 40}})):
                            self.park_repair(line, name, {f: "1\n"}, **ov)
                self.run_arrival(line, on_alone)
                self.assertEqual(line.whole(), 5 if mode == "silence" else 4)
                self.assertTrue((mode != "silence" or (line.rig.path / ".git" / "stopped").exists())
                                and all("land" in line.verdict(n) for n in range(1, 8)) and "fix" in line.verdict(8)
                                and set(line.verdict(8)["after"]) == {f"fix-{n}" for n in range(1, 8)})


class RepairArrivalRules(Sandbox):
    def hint(self, **kw):
        return land._flaky_hint(**{"checks": [SUITE], "suite": SUITE, "marks": [1], "red": {"command": SUITE, "piece": "1/2"},
                                   "parts": [], "exits": [RED, [0]], "flaky": ["t/target.sh::case_1"], "over": (), **kw})

    def test_flaky_hint_and_check_tree_require_exact_split_exit_pattern(self):
        proven(self.root, ".merge-acme.lock", SUITE)
        red = lambda **kw: {"command": SUITE, "piece": "1/2", **kw}
        self.assertEqual((self.hint(), self.hint(flaky=["t/target.sh#blk"]), self.hint(red=red(piece="1/1"), exits=[RED]),
                          self.hint(red=red(piece="2/2"), exits=[[0], RED])), ("t/target.sh",) * 4)
        for label, case in (("over", dict(over=("t/x.sh",))), ("extra", dict(checks=["true", SUITE])), ("unsharded", dict(checks=["sh s.sh"], suite="sh s.sh", red={"command": "sh s.sh", "piece": "1/1"})),
                            ("mark_0", dict(marks=[0])), ("mark_2", dict(marks=[2])), ("mark_sig", dict(marks=[143])), ("mark_bool", dict(marks=[True])),
                            ("short", dict(red=red(short=True))), ("cut", dict(red=red(interrupted=True))), ("confirmed", dict(red=red(tests=["t/target.sh"]))), ("excused", dict(red=red(excused=["t/x.sh"]))),
                            ("parts", dict(parts=[{"command": SUITE, "piece": "1/2", "tests": ["t/target.sh"]}])), ("bad_piece", dict(red=red(piece="0/2"))), ("lead_zero", dict(red=red(piece="01/2"))),
                            ("moved", dict(exits=[])), ("no_alone", dict(exits=[[1, 1], [0]])), ("other_retry", dict(exits=[RED, [1, 0]])), ("silence", dict(exits=[RED, [None, 0]])),
                            ("two_red", dict(exits=[RED, RED])), ("exit_2", dict(exits=[[2, *RED[1:]], [0]])), ("few", dict(exits=[RED])), ("many", dict(exits=[RED, [0], [0]])),
                            ("bool_exits", dict(exits=[[*map(bool, RED)], [False]])), ("no_flake", dict(flaky=[])), ("two_flakes", dict(flaky=["t/target.sh", "t/other.sh"])), ("empty_file", dict(flaky=["::case"]))):
            with self.subTest(label):
                self.assertIsNone(self.hint(**case))

        def check_tree(moved):
            def fake_dw(*_a, marks, pieces, flaky, exits, **_kw):
                marks.append(1)
                pieces[SUITE], _ = {"1/2": 1, "2/2": 0}, (flaky.append("t/target.sh::case_1"), exits.extend([RED, [0]]))
                return False, "FAIL t/target.sh"
            with (patch.object(gitcall, "commit_identity", return_value={"head_sha": "a" * 40, "tree_sha": "b" * 40}), patch.object(land, "_flaked"),
                  patch.object(gate, "gate_turn"), patch.object(gate, "run_done_when", side_effect=fake_dw),
                  patch.object(land, "_absent_sparse", return_value=()), patch.object(land, "_clean_checkout", side_effect=[True, not moved])):
                return land._check_tree(self.root, {"repo": str(self.root), "target": "main", "waiting_on": {"line": ".merge-acme.lock", "joined": 1}}, self.root, "b" * 40, [SUITE], lambda _: None, SUITE)
        self.assertEqual((check_tree(False).get("hint"), check_tree(True).get("hint")), ("t/target.sh", None))

    def test_only_a_run_the_tree_holds_ends_its_check(self):
        proven(self.root, ".merge-acme.lock", SUITE)
        def checks(*_a, before_replay, marks, **_kw):
            before_replay()
            marks.append(1)
            return False, "FAIL t/target.sh"
        for name in ("ahead", "own", "shares"):
            (config.RUNS / name).mkdir()
        own, state = config.RUNS / "own", {"repo": str(self.root), "target": "main", "waiting_on": {"line": ".merge-acme.lock", "joined": 1}}
        def answer(stopped, checks=checks, **landed):
            for name in ("ahead", "own", "shares"):
                (config.RUNS / name / "run.json").write_text(json.dumps({"run_id": name, "state": "stopped" if name == stopped else "waiting", **landed}))
            with (patch.object(gitcall, "commit_identity", return_value={"head_sha": "a" * 40, "tree_sha": "b" * 40}), patch.object(land, "_flaked"),
                  patch.object(gate, "gate_turn"), patch.object(gate, "run_done_when", side_effect=checks),
                  patch.object(land, "_absent_sparse", return_value=()), patch.object(land, "_clean_checkout", return_value=True)):
                return land._check_tree(own, state, self.root, "b" * 40, [SUITE], lambda _: None, SUITE, batch=(["ahead", "own", "shares"], 3))
        self.assertEqual([answer(name) for name in ("ahead", "own")], [None, None])
        self.assertTrue(all("fix" in answer(name) for name in ("shares", None)))
        # one on the target already still stands under the stack: ended, its check would only start again
        self.assertTrue(all("fix" in answer("ahead", **{key: True}) for key in ("merged", "on_target")))
        with self.assertRaises(record.StopRequested):     # the lander's own stop is no answer
            answer("own", checks=record.StopRequested("stopped"))

    def test_waiting_flaky_repair_reads_afresh_revalidates_and_rejects_bad(self):
        turn, repo, loop = config.RUNS / ".merge-acme.lock", self.root / "acme", self.root / "loop"
        repo.mkdir()
        loop.symlink_to(loop.name)
        rep, rev, wait = {"target": "main", "command": "t/target.sh", "flaky": 50.0}, {"verdict": "PASS", "head_sha": "a" * 40}, {"line": turn.name, "joined": 1}
        good = {"run_id": "ok", "state": "waiting", "repo": str(repo), "target": "main", "base": "origin/main", "review": rev, "repair": rep, "waiting_on": wait}
        find = lambda seen=set(), r=repo: land._waiting_flaky_repair(turn, r, "origin/main", "t/target.sh", seen)
        park = lambda name, fields: ((config.RUNS / name).mkdir(), record.save_state(config.RUNS / name, {**good, "run_id": name, **fields}))
        with look.one_look():
            self.assertEqual(record.runs(), [])
            for name, fields in (("wrong_file", {"repair": {**rep, "command": "t/other.sh"}}), ("non_flaky", {"repair": {"target": "main", "command": "t/target.sh"}}), ("revert", {"repair": {**rep, "revert": True}}),
                                 ("wrong_target", {"target": "rel"}), ("wrong_r_target", {"repair": {**rep, "target": "rel"}}), ("wrong_repo", {"repo": str(self.root / "other")}), ("wrong_line", {"waiting_on": {"line": ".merge-other.lock", "joined": 1}}),
                                 ("fix", {"waiting_on": {**wait, "fix": {"line": "x"}}}), ("land", {"waiting_on": {**wait, "land": "t"}}), ("looks", {"waiting_on": {**wait, "looks": True}}), ("merged", {"merged": True}), ("on_target", {"on_target": True}),
                                 ("no_head", {"review": {"verdict": "PASS"}}), ("bad_head", {"review": {"verdict": "PASS", "head_sha": "missing"}}), ("zero_head", {"review": {"verdict": "PASS", "head_sha": "0" * 40}}),
                                 ("no_review", {"review": {**rev, "no_review": True}}), ("checks_only", {"checks_only": True}), ("no_reviewers", {"reviewers": []}), ("zero_rounds", {"policy": {"review_rounds": 0}}), ("hex_zero", {"policy": {"review_rounds": "0x0"}}),
                                 ("null_reviewer", {"review": {**rev, "reviewer": None}}), ("big_flaky", {"repair": {**rep, "flaky": 10**400}}), ("big_joined", {"waiting_on": {**wait, "joined": 10**400}}), ("big_started", {"started_at": 10**400}),
                                 ("nul_repo", {"repo": f"{repo}\x00"}), ("loop_repo", {"repo": str(loop)}), ("big_pid", {"pid": 2**31}), ("bad_repair", {"repair": "x"}), ("bad_review", {"review": ["PASS"]}), ("bad_target", {"target": ["main"]}),
                                 ("bad_flaky", {"repair": {**rep, "flaky": "1"}}), ("bad_pid_id", {"process_identity": "bad"}), ("no_ticks", {"pid": os.getpid(), "process_identity": {"boot": "b"}}), ("no_boot", {"pid": os.getpid(), "process_identity": {"ticks": 1}})):
                park(name, fields)
            self.assertIsNone(find())
            park("repair-ok", {})
            with patch.object(record, "process_active", return_value=False):
                self.assertEqual((find(), find({"repair-ok"})), (config.RUNS / "repair-ok", None))
            for attr, kw in (("process_active", {"side_effect": [False, True]}), ("read_state", {"return_value": {**good, "state": "running"}}), ("read_state", {"return_value": None})):
                with patch.object(record, attr, **kw):
                    self.assertIsNone(find())
            with (config.RUNS / "repair-ok" / record.RECOVERY_LOCK).open("a") as taken:
                fcntl.flock(taken, fcntl.LOCK_EX)
                with patch.object(fcntl, "flock", lambda f, op, orig=fcntl.flock, ino=os.fstat(taken.fileno()).st_ino: (self.assertFalse(os.fstat(f.fileno()).st_ino == ino and not op & fcntl.LOCK_NB), orig(f, op))[1]):
                    self.assertIsNone(find())
            with patch.object(land, "line", lambda t, orig=land.line: (orig(t), shutil.rmtree(config.RUNS / "repair-ok", ignore_errors=True))[0]):
                self.assertIsNone(find())
        (self.root / "gitdirs").mkdir()
        for name in ("p1", "p2"):
            gitcall.git_out(self.root, "init", "--separate-git-dir", str(self.root / "gitdirs" / name), str(self.root / name))
            gitcall.git_out(self.root / name, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", name)
        gitcall.git_out(self.root / "p1", "config", "remote.origin.promisor", "true")
        park("other-sep", {"repo": str(self.root / "p2"), "review": {"verdict": "PASS", "head_sha": gitcall.git_out(self.root / "p2", "rev-parse", "HEAD")[1]}})
        park("missing-obj", {"repo": str(self.root / "p1"), "review": {"verdict": "PASS", "head_sha": "f" * 40}})
        with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace := self.root / "trace.jsonl")}):
            self.assertIsNone(find(r=self.root / "p1"))
        self.assertFalse([e for e in map(json.loads, trace.read_text().splitlines()) if e["event"] == "child_start" and "fetch" in e.get("argv", [])])


if __name__ == "__main__":
    unittest.main()
