"""An owed merge that broke a landing line's target is undone by its repair run when the mend fails."""

import contextlib, io, os, unittest
from pathlib import Path
from unittest.mock import patch

import test_a_merge_without_the_whole_suite_is_proven_behind_it as behind_mod
from test_landing_red_on_the_tip_pauses import NAMING
from agentkit import (behind, config, deliver, gate, handback, land, orch, record, roundloop, run,
                      status, transitions, turns, undo, watch, worker)

SUITE = NAMING
CFG = {"models": {"opus": {"harness": "claude", "provider": "anthropic", "model": "opus"},
                  "codex": {"harness": "codex", "provider": "openai", "model": "codex"}},
       "providers": {"anthropic": {}, "openai": {}},
       "defaults": {"workers": ["opus"], "reviewers": ["codex"]}}


class TheMergeThatBrokeTheTargetIsUndone(behind_mod.ProvenBehind):
    def setUp(self):
        super().setUp()
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {SUITE}\nhealth: none\n---\n")
        (self.repo / "test_sums.sh").write_text("exit 0\n")
        self.commit("suite with passing test_sums")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")

    def launch_undo_repair(self, *, before_red=False, b_files=None, c_files=None, owed_b=True):
        if before_red:
            (self.repo / "test_sums.sh").write_text("exit 1\n")
            self.commit("already red before owed")
            run.git(self.repo, "push", "origin", "main")
            self.base = run.git(self.repo, "rev-parse", "HEAD")
        self.merge("fix-a")
        fix_b = self.merge("fix-b", **(b_files if b_files is not None else {"test_sums.sh": "exit 1\n"}))
        sha_b = self.base
        if not owed_b:
            behind.settle(self.turn, [m for m in behind.owed(self.turn) if m["run"] == "fix-b"])
        self.merge("fix-c", **(c_files or {}))
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(len(self.prepared), 1)
        return self.prepared[0][0], sha_b, fix_b

    def run_repair(self, directory, rounds_fn, *, merge_fn=None, pick_side_effect=None):
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-worktree": False, "--no-merge": False, "--bg": False}
        merges = []

        def fake_merge(lp):
            merges.append(run.git(lp.wt, "rev-parse", "HEAD"))
            if merge_fn:
                return merge_fn(lp)
            deliver.mark_merged(lp.state, lp.wt, merges[-1])
            lp.write()
            return True

        with (patch.dict(os.environ, {"AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
                                      "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_NOTIFY_SINK": "dry-run"}),
              patch.object(run, "collect_usage", return_value={}),
              patch.object(run, "pick_models", side_effect=pick_side_effect, return_value=("opus", "codex")),
              patch.object(run, "rounds", side_effect=rounds_fn),
              patch.object(run, "merge", side_effect=fake_merge),
              patch.object(run.worktrees, "settle_run")):
            return run.loop(CFG, directory, directory / "task.md", opts, lambda _: None), merges

    def test_blames_owed_merge_and_guards_boundaries(self):
        rep, sha_b, _ = self.launch_undo_repair()
        state = record.read_state(rep)
        self.assertEqual(state["undo"], {"commit": sha_b, "run": "fix-b",
                                         "tests": ["test_sums.sh"], "command": SUITE, "piece": "2/2"})
        self.assertIn(sha_b, (rep / "task.md").read_text())
        self.assertIn("fix-b", (rep / "task.md").read_text())
        self.assertFalse(transitions.extra_round({**state, "rounds": 1, "round_summaries": [
            {"round": 1, "verdict": "FAIL", "finding_count": 1}]}))
        for label, kw in (("before_red", {"before_red": True}), ("unowed", {"owed_b": False})):
            with self.subTest(label):
                self.setUp()
                r2, sha2, _ = self.launch_undo_repair(**kw)
                self.assertNotIn("undo", record.read_state(r2))
                if label == "unowed":
                    self.assertIn(sha2, (r2 / "task.md").read_text())

    def test_failed_mend_reverts_unreviewed_reports_and_tells_author_once(self):
        rep, sha_b, fix_b = self.launch_undo_repair()
        mend = []

        def failed_mend(lp):
            self.assertEqual(lp.rounds, 1)
            (lp.wt / "mend.txt").write_text("tried\n")
            run.git(lp.wt, "add", "mend.txt")
            run.git(lp.wt, "commit", "-m", "mend attempt")
            mend.append(run.git(lp.wt, "rev-parse", "HEAD"))
            # Any non-revert tree is still reviewed; only the exact revert skips review.
            self.assertFalse(undo.is_revert_tree(lp.wt, lp.state["base_sha"], sha_b))
            lp.state.update(verdict="FAIL", findings="bad mend",
                            round_summaries=[{"round": 1, "verdict": "FAIL", "done_when": False,
                                              "finding_count": 1, "summary": "mend failed"}])
            lp.save()

        with patch.object(roundloop, "_review", side_effect=AssertionError("revert must not be reviewed")):
            state, merges = self.run_repair(rep, failed_mend)
        self.assertEqual((state["state"], state["merged"], len(merges)), ("pass", True, 1))
        msg = run.git(Path(state["worktree"]), "show", "-s", "--format=%B", merges[0])
        for word in (sha_b, "fix-b", "test_sums.sh"):
            self.assertIn(word, msg)
        pr, res = deliver.pr_body(state), (rep / "result.md").read_text()
        buf = io.StringIO()
        with (contextlib.redirect_stdout(buf), patch.object(status.gate, "host_status_line", return_value="host")):
            status.cmd_status([rep.name])
            status.cmd_status([rep.name, "--plain"])
        for text in (pr, res, buf.getvalue()):
            for word in ("ak took out", "fix-b", "test_sums.sh", "no review"):
                self.assertIn(word, text)
        self.assertIn(mend[0], res)
        self.assertEqual(record.read_state(fix_b)["undone"]["by"], rep.name)
        typed, seat = [], {"name": "seat", "created": 10, "legacy": False}
        with (patch.object(orch, "find", return_value=seat), patch.object(orch, "sessions", return_value=[seat]),
              patch.object(watch, "type_at_prompt", side_effect=lambda _s, line, *_a, **_kw: typed.append(line) or True),
              patch.object(watch, "save_state")):
            for _ in range(2):
                watch.after_merge_checks({}, False, lambda _: None, now=1_000_000)
        self.assertEqual(len(typed), 1)
        for word in ("fix-b", "test_sums.sh", rep.name):
            self.assertIn(word, typed[0])

    def test_triggers_exclusions_and_rollbacks(self):
        # Blocked, QuotaDry (startup + mid-round), LoginExpired all revert; passing mend stays.
        for kind in ("pass", "blocked", "quota_start", "login", "not_needed", "stop", "kill", "mended",
                     "schema", "conflict", "still_red"):
            with self.subTest(kind):
                self.setUp()
                b_files = ({"test_sums.sh": "exit 1\n", "migrations/001.sql": "select 1;\n"} if kind == "schema"
                           else {"test_sums.sh": "exit 1\n", "shared.txt": "b\n"} if kind == "conflict" else None)
                c_files = ({"shared.txt": "c\n"} if kind == "conflict"
                           else {"test_sums.sh": "exit 1\n"} if kind == "still_red" else None)
                rep, sha_b, _ = self.launch_undo_repair(b_files=b_files, c_files=c_files)
                if kind == "mended":
                    (self.repo / "test_sums.sh").write_text("exit 0\n")
                    self.commit("mended upstream")
                    run.git(self.repo, "push", "origin", "main")
                before = []

                def rounds_fn(lp):
                    before.append(run.git(lp.wt, "rev-parse", "HEAD"))
                    if kind == "pass":
                        lp.state.update(verdict="PASS", review={"verdict": "PASS", "done_when": True, "returncode": 0,
                                        "executor": "opus", "reviewer": "codex", **run.commit_identity(lp.wt)})
                    elif kind == "blocked":
                        raise turns.Blocked("nope", "## Blocked\n\nnope")
                    elif kind == "login":
                        raise worker.LoginExpired("claude", "expired")
                    elif kind == "not_needed":
                        raise turns.NotNeeded("already fixed")
                    elif kind == "stop":
                        raise record.StopRequested()
                    elif kind == "kill":
                        raise turns.Killed("sigkill")
                    elif kind in ("mended", "schema", "conflict", "still_red"):
                        lp.state.update(verdict="FAIL")

                pick_err = turns.QuotaDry("dry") if kind == "quota_start" else None
                if kind in ("stop", "kill"):
                    with self.assertRaises(record.StopRequested if kind == "stop" else turns.Killed):
                        self.run_repair(rep, rounds_fn)
                    self.assertFalse(record.read_state(rep)["undo"].get("tried"))
                elif kind == "login":
                    state, merges = self.run_repair(rep, rounds_fn)
                    self.assertEqual((state["state"], len(merges)), ("pass", 1))
                elif kind in ("blocked", "quota_start"):
                    state, merges = self.run_repair(rep, rounds_fn, pick_side_effect=pick_err)
                    self.assertEqual((state["state"], len(merges)), ("pass", 1))
                elif kind == "pass":
                    state, merges = self.run_repair(rep, rounds_fn)
                    self.assertFalse(state["undo"].get("tried"))
                    self.assertEqual(len(merges), 1)
                elif kind in ("not_needed", "mended"):
                    state, merges = self.run_repair(rep, rounds_fn)
                    self.assertEqual((state["state"], len(merges)), ("not_needed", 0))
                else:
                    state, merges = self.run_repair(rep, rounds_fn)
                    self.assertEqual((state["state"], len(merges)), ("fail", 0))
                    self.assertEqual(run.git(Path(state["worktree"]), "rev-parse", "HEAD"), before[0])
                    if kind == "schema":
                        self.assertFalse((rep / "undo-tip.log").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
