"""Every parked run has a scheduled resume, and status says when.

Entirely offline. The usage providers are fake dicts, the resume is a fake hook on
run.spawn_bg (one resume drives `cmd_resume` with the drive itself stubbed), the
upstream sha is a stubbed transitions.upstream_sha (no fetch ever leaves the box), and no
real adapter, model call or worker process is made anywhere in here. The stop hook
runs against the same throwaway state as the tick.
"""

from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, deliver, gc, gitcall, handback, host, land, menu, orch, roundloop, run, staffing, status, stop, transitions, watch
from agentkit import record

WEEK = 604800
TRANSPORT_DEATH = ("reviewer spark died on API/transport errors 3 times and no eligible "
                   "reviewer is left to review; waiting for review. See out*/stderr.log")
NO_VERDICT = ("reviewer spark gave no verdict twice and no eligible reviewer is left "
              "to review; waiting for review")
# Legacy conflict FAILs remain eligible for parking only with task rounds left.
CONFLICT_NOTE = "the fixer did not finish the rebase of origin/main; it was aborted"
BUDGET_NOTE = "the rebase of origin/main conflicted and the round budget (3) is spent"

TASK = ("# Fix the parser\n\n## Done when\n\n```bash\ntest -f deliverable\n```\n")


def meter(name, used, resets_at, window=WEEK):
    return {"name": name, "used": used, "resets_at": resets_at, "window_secs": window,
            "pace": None}


class Parked(unittest.TestCase):
    """One patched home, the shipped default config, fake providers, fake resumes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-run-parked-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.lander = self.stack.enter_context(patch.object(land, "start_line", return_value=True))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "TMUX_TMPDIR": str(self.root), "PYTHONDONTWRITEBYTECODE": "1",
            "AK_RUN_ROLE": "orchestrator", "AK_PICK_DRAW": ""}))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        config.ensure_dirs()
        self.cfg = config.load()
        config.save_session(self.cfg, "seat", "fable", ["opus", "astra", "spark"])
        self.now = time.time()
        self.logs = []
        self.log = self.logs.append

    def providers(self, openai_used=10, anthropic_used=100, meta_used=100):
        """Fake usage providers: openai refilled, the rest dry, unless told otherwise."""
        return {
            "anthropic": {"meters": [meter("weekly_all", anthropic_used, self.now + WEEK),
                                     meter("weekly_scoped", anthropic_used, self.now + WEEK)]},
            "openai": {"meters": [meter("weekly", openai_used, self.now + WEEK)]},
            "meta": {"meters": [meter("weekly", meta_used, self.now + WEEK)]},
        }

    def receipt(self, name, state="error", worktree=True, task=True, **extra):
        run_dir = config.RUNS / name
        run_dir.mkdir(parents=True)
        wt = self.root / f"wt-{name}"
        if worktree:
            wt.mkdir(parents=True)
        if task:
            (run_dir / "task.md").write_text(TASK)
        base = {"run_id": name, "title": f"Parked run ({name})", "state": state,
                "verdict": None, "executor": "astra", "reviewer": "spark",
                "rounds": 3, "round_summaries": [],
                "launched_session": "seat" if state in ("error", "fail", "waiting") else None,
                "repo": str(self.root), "worktree": str(wt),
                "branch": "run-x", "base": "main", "base_sha": "0" * 40,
                "error": "executor astra died on API/transport errors 3 times in round 1",
                "started_at": self.now - 600, "finished_at": self.now - 60}
        base.update(extra)
        record.save_state(run_dir, base)
        return run_dir

    def test_parked_error_is_born_scheduled_and_retried_when_due(self):
        run_dir = self.receipt("20260922-1200-err")
        run.mark_state(run_dir, "error", "executor astra died on API/transport errors")
        state = record.read_state(run_dir)
        # the first rung is the loop's own: a minute out, rung zero, waiting for retry
        self.assertEqual(state["error_retries"], 0)
        self.assertAlmostEqual(state["error_retry_at"], state["finished_at"] + 60, delta=5)
        self.assertTrue(transitions.going(state))
        self.assertEqual(menu.run_state_word(state), "waiting")
        calls = []
        with patch.object(run, "spawn_bg", side_effect=lambda d, a, expected=None, park_as=False:
                          calls.append((d, a, expected)) or 0):
            watch.resume_errored(log=self.log, now=self.now + 61)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], ["resume", run_dir.name])
        self.assertIn(f"resumed {run_dir.name}: error retry 1", self.logs)
        state = record.read_state(run_dir)
        # the rung climbed before the child owned the run: the next retry waits 300 s
        self.assertEqual(state["error_retries"], 1)
        self.assertEqual(state["error_retry_at"], self.now + 61 + 300)

    def test_parked_error_retry_climbs_the_ladder_then_holds_hourly(self):
        self.assertEqual([transitions.error_retry_delay(n) for n in (0, 1, 2, 3, 4, 5, 99)],
                         [60, 300, 900, 1800, 3600, 3600, 3600])
        run_dir = self.receipt("20260922-1201-ladder", error_retry_at=self.now + 300,
                               error_retries=1)
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("the ladder has not run out yet")):
            watch.resume_errored(log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        with patch.object(run, "spawn_bg", return_value=0):
            watch.resume_errored(log=self.log, now=self.now + 300)
        state = record.read_state(run_dir)
        self.assertEqual((state["error_retries"], state["error_retry_at"]),
                         (2, self.now + 300 + 900))

    def test_parked_failed_error_resume_stays_error_and_keeps_its_rung(self):
        # the real spawn_bg, which parks a failed launch as interrupted: the tick must
        # put the run back to error, stay silent, and fire again on the ladder's hour.
        from types import SimpleNamespace
        run_dir = self.receipt("20260922-1202-retry", error_retry_at=self.now - 1,
                               error_retries=2)
        launches = []

        def fork(*args, **kwargs):
            launches.append(args)
            if len(launches) == 1:
                raise OSError("fixture cannot fork")
            return SimpleNamespace(pid=99999999)

        with patch.object(run.subprocess, "Popen", side_effect=fork), \
                patch("agentkit.orch.find", return_value=None):
            watch.resume_errored(log=self.log, now=self.now)
            self.assertEqual(len(launches), 1)
            self.assertTrue(any("WARN could not resume" in line for line in self.logs),
                            self.logs)
            state = record.read_state(run_dir)
            self.assertEqual(state["state"], "error")
            self.assertNotIn("recovery_pending", state)
            # the rung this launch consumed stays consumed: the next retry is half
            # an hour out, and the tick stays quiet until then
            self.assertEqual((state["error_retries"], state["error_retry_at"]),
                             (3, self.now + 1800))
            watch.resume_errored(log=self.log, now=self.now)
            self.assertEqual(len(launches), 1)    # throttled inside the rung
            watch.resume_errored(log=self.log, now=self.now + 3600)
            self.assertEqual(len(launches), 2)    # retried once the ladder allows
            state = record.read_state(run_dir)
            self.assertEqual((state["state"], state["resume_from"]), ("queued", "error"))

    def test_parked_unresumable_error_keeps_no_schedule(self):
        # a task that never parsed can never resume: stamping it would only fail on
        # the hour, every hour, saying nothing new. It parks for a person instead.
        run_dir = self.receipt("20260922-1203-taskbug")
        (run_dir / "task.md").write_text("# No done when here\n")
        run.mark_state(run_dir, "error", "task.md: no `## Done when` section")
        state = record.read_state(run_dir)
        self.assertNotIn("error_retry_at", state)
        self.assertNotIn("error_retries", state)
        self.assertFalse(transitions.going(state))
        self.assertEqual(menu.run_state_word(state), "needs you")
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("nobody can run this task")):
            watch.resume_errored(log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        # ... and a worktree that went missing after the stamp loses it, once, loudly
        run_dir = self.receipt("20260922-1204-gone", worktree=False,
                               error_retry_at=self.now - 1, error_retries=0)
        record.save_state(run_dir, {**record.read_state(run_dir),
                                 "worktree": str(self.root / "nowhere")})
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("no resume without a worktree")):
            watch.resume_errored(log=self.log, now=self.now)
        state = record.read_state(run_dir)
        self.assertEqual(state["state"], "error")
        self.assertNotIn("error_retry_at", state)
        self.assertNotIn("error_retries", state)
        self.assertTrue(any("WARN" in line and "parked for a person" in line
                            for line in self.logs), self.logs)

    def test_parked_reviewer_transport_exhausted_resumes_when_reviewer_eligible(self):
        # opus executes, spark died reviewing, astra on openai is healthy and legal
        run_dir = self.receipt("20260922-1205-reviewer", state="exhausted",
                               executor="opus", error=TRANSPORT_DEATH)
        calls = []
        with patch.object(run, "spawn_bg", side_effect=lambda d, a, expected=None, park_as=False:
                          calls.append((d, a, expected)) or 0):
            watch.resume_exhausted(self.cfg, self.providers(), log=self.log, now=self.now)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], ["resume", run_dir.name])
        state = record.read_state(run_dir)
        # the executor never died, so it stays: the resume re-picks the reviewer
        self.assertEqual(state["executor"], "opus")
        self.assertNotIn("executor_history", state)
        self.assertTrue(any(line.startswith(f"resumed {run_dir.name}: reviewer ")
                            and line.endswith("eligible again") for line in self.logs),
                        self.logs)
        # ... but with every reviewer dry the run keeps waiting, silently
        run_dir = self.receipt("20260922-1206-noreviewer", state="exhausted",
                               executor="opus", error=TRANSPORT_DEATH)
        dry = self.providers(openai_used=100, anthropic_used=100, meta_used=100)
        self.logs.clear()
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("no reviewer is eligible")):
            watch.resume_exhausted(self.cfg, dry, log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        self.assertEqual(record.read_state(run_dir)["state"], "exhausted")

    def test_parked_transport_resume_uses_the_runs_worker_list(self):
        run_dir = self.receipt("20260923-0400-bound-reviewer", state="exhausted",
                               executor="opus", error=TRANSPORT_DEATH,
                               workers=["opus", "spark"])
        # The tick's own selection has a healthy reviewer, but this run never
        # selected it. Only a reviewer from the saved list can end the wait.
        with patch.object(run, "spawn_bg", return_value=0) as spawn:
            watch.resume_exhausted(self.cfg, self.providers(), workers=["astra"],
                                   log=self.log, now=self.now)
            spawn.assert_not_called()
            self.assertEqual(self.logs, [])
            self.assertNotIn("exhausted_resume_at", record.read_state(run_dir))
            watch.resume_exhausted(self.cfg, self.providers(meta_used=10), workers=["astra"],
                                   log=self.log, now=self.now)
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args, (run_dir, ["resume", run_dir.name]))
        self.assertEqual(record.read_state(run_dir)["executor"], "opus")
        self.assertIn(f"resumed {run_dir.name}: reviewer spark eligible again", self.logs)

    def test_parked_waiting_retries_after_main_moves(self):
        old, new = "0" * 40, "1" * 40
        run_dir = self.receipt("20260922-1207-wait", state="waiting", verdict="FAIL",
                               error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                               round_summaries=[{"round": 1, "verdict": "PASS",
                                                 "done_when": True}],
                               waiting_on={"ref": "origin/main", "sha": old})
        (run_dir / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        calls = []
        with patch.object(transitions, "upstream_sha", return_value=old), \
                patch.object(run, "spawn_bg",
                             side_effect=AssertionError("main has not moved")):
            watch.resume_waiting(log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        self.assertEqual(record.read_state(run_dir)["state"], "waiting")
        with patch.object(transitions, "upstream_sha", return_value=new), \
                patch.object(run, "spawn_bg", side_effect=lambda d, a, expected=None, park_as=False:
                             calls.append((d, a, expected)) or 0):
            watch.resume_waiting(log=self.log, now=self.now)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], ["resume", run_dir.name])
        self.assertIn(f"resumed {run_dir.name}: origin/main moved ({old[:12]}..{new[:12]})",
                      self.logs)
        # the fake resume changes nothing on disk; later phases must not see it again
        record.save_state(run_dir, {**record.read_state(run_dir), "state": "queued"})
        # the park itself: a conflict FAIL with rounds left waits on its upstream
        failed = self.receipt("20260922-1208-conflict", state="fail", verdict="FAIL",
                              error=None, merge_note=CONFLICT_NOTE,
                              round_summaries=[{"round": 1, "verdict": "PASS",
                                                "done_when": True}])
        (failed / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        self.logs.clear()
        with patch.object(transitions, "upstream_sha", return_value=new), \
                patch.object(run, "spawn_bg",
                             side_effect=AssertionError("parking launches nothing")):
            watch.resume_waiting(log=self.log, now=self.now)
        state = record.read_state(failed)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["waiting_on"], {"ref": "origin/main", "sha": new})
        self.assertIn(f"parked {failed.name} waiting on origin/main at {new[:12]}",
                      self.logs)
        record.save_state(failed, {**state, "state": "queued"})
        # ... while a conflict FAIL at its budget stays a FAIL for its owner
        spent = self.receipt("20260922-1209-spent", state="fail", verdict="FAIL",
                             error=None, merge_note=BUDGET_NOTE,
                             round_summaries=[{"round": n} for n in (1, 2, 3)])
        (spent / "log.txt").write_text(f"not merged: {BUDGET_NOTE}\n")
        with patch.object(transitions, "upstream_sha",
                          side_effect=AssertionError("at budget: never parked")), \
                patch.object(run, "spawn_bg",
                             side_effect=AssertionError("at budget: never resumed")):
            watch.resume_waiting(log=self.log, now=self.now)
        self.assertEqual(record.read_state(spent)["state"], "fail")

    def test_a_review_pending_past_its_rounds_names_its_resume_in_the_opening_alone(self):
        review = dict(executor="astra", reviewer="spark", returncode=0, verdict="PASS", done_when=True,
                      head_sha="1" * 40, tree_sha="2" * 40)
        review["executor_provider"], review["reviewer_provider"] = transitions.review_providers(self.cfg, "astra", "spark")
        run_dir = self.receipt("acme", state="running", verdict="PASS", rounds=1, review=review, findings="", error=None,
                               round_summaries=[dict(round=1, summary="Fixed parser", **review)])
        state = record.read_state(run_dir)
        save = lambda: record.save_state(run_dir, state)
        lp = SimpleNamespace(state=state, run_dir=run_dir, wt=Path(state["worktree"]), cfg=self.cfg, scratch=False,
                             rnd=1, rounds=1, log=self.log, save=save, write=save)
        with patch.object(gitcall, "commit_identity", return_value=dict(head_sha="3" * 40, tree_sha="4" * 40)), \
                patch.object(gitcall, "git", return_value="(fixture diff)"):
            with self.assertRaises(run.Exhausted) as stop:
                roundloop.rounds(lp)
            transitions.park_exhausted(state, stop.exception)
            handback.record_result(run_dir, state)
            opening, _, rest = (run_dir / "result.md").read_text().partition("\n\n")
            self.assertEqual((opening.count("ak run resume acme --rounds 2"), "ak run resume" in rest), (1, False), opening)
            Path(state["worktree"]).rmdir()
            handback.record_result(run_dir, state)
        self.assertNotIn("ak run resume", (run_dir / "result.md").read_text())

    def test_parked_merge_wait_resumes_with_task_rounds_spent(self):
        old, new = "0" * 40, "1" * 40
        identity = {"head_sha": "2" * 40, "tree_sha": "3" * 40}
        for name, reason, verdict in (
                ("conflict", CONFLICT_NOTE, None),
                ("race", "the base moved under 3 merge attempts", "PASS"),
                # a once suite failing on the account after every review passed
                ("final", "the final check still fails after 3 fixer rounds: "
                          "`bash tests/smoke.sh` — FAIL 4 no delete_repo scope", "PASS")):
            with self.subTest(reason=reason):
                run_dir = self.receipt(f"20260923-1400-merge-{name}", state="running",
                                       verdict=verdict, launched_session="seat",
                                       round_summaries=[{"round": n, "verdict": "PASS",
                                                         "done_when": True, **identity}
                                                        for n in (1, 2, 3)])
                lp = SimpleNamespace(state=record.read_state(run_dir), run_dir=run_dir,
                                     log=run.note_in(run_dir / "log.txt"),
                                     write=lambda: record.save_state(run_dir, lp.state))
                roundloop.park_waiting(lp, reason, "origin/main", old)
                # the retry is scheduled, and status says when
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status([run_dir.name]), 0)
                self.assertIn("waiting · retry after the next merge to origin/main",
                              out.getvalue())
                with patch.object(transitions, "upstream_sha", return_value=old), \
                        patch.object(run, "spawn_bg", return_value=0) as spawn:
                    watch.resume_waiting(log=self.log, now=self.now)
                    spawn.assert_not_called()
                with patch.object(transitions, "upstream_sha", return_value=new), \
                        patch.object(run, "spawn_bg", return_value=0) as spawn:
                    watch.resume_waiting(log=self.log, now=self.now)
                    spawn.assert_called_once()
                    self.assertEqual(spawn.call_args.args,
                                     (run_dir, ["resume", run_dir.name]))
                waiting = record.read_state(run_dir)
                self.assertEqual(waiting["state"], "waiting")
                self.assertNotIn("--rounds", transitions.continue_line(waiting, run_dir))
                if name == "conflict":   # with rounds left, its result opens with the resume and repeats it nowhere
                    early = {**waiting, "round_summaries": [{**waiting["round_summaries"][0], "summary": "Fixed parser"}], "findings": ""}
                    handback.write_result(run_dir, early, [])
                    opening, _, rest = (run_dir / "result.md").read_text().partition("\n\n")
                    self.assertEqual((opening.count(f"ak run resume {run_dir.name}"), "ak run resume" in rest), (1, False), opening)
                with patch.object(run, "commit_identity", return_value=identity), \
                        patch.object(run, "drive", return_value=0):
                    self.assertEqual(run.cmd_resume([run_dir.name]), 0)
                after = record.read_state(run_dir)
                self.assertEqual(after["state"], "queued")
                self.assertEqual(after["resume_from"], "waiting")
                self.assertEqual(after["rounds"], 3)
                self.assertEqual(after["round_summaries"], waiting["round_summaries"])
                self.assertTrue(run.review_pass(after, self.cfg))
                self.assertNotIn("waiting_on", after)

    def test_parked_status_shows_the_retry_time(self):
        at = self.now + 3700
        run_dir = self.receipt("20260922-1210-when", error_retry_at=at, error_retries=0)
        want = f"error · retry {time.strftime('%H:%M', time.localtime(at))}"
        admission = ("session seat exists; ending under 24h old; "
                     "not handed back, carded or acknowledged")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        self.assertIn(f"{want} · {admission}", out.getvalue())
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([run_dir.name]), 0)
        self.assertIn(f"{want} · {admission}", out.getvalue())
        self.assertFalse(record.read_state(run_dir).get("recovery_acknowledged_at"))
        with patch.object(run, "spawn_bg", return_value=0) as spawn:
            watch.resume_errored(log=self.log, now=at)
        spawn.assert_called_once()
        want = "error · retry " + time.strftime('%H:%M', time.localtime(at + 300))
        waiter = self.receipt("20260922-1211-main", state="waiting", verdict="FAIL",
                              error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                              waiting_on={"ref": "origin/main", "sha": "0" * 40})
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([waiter.name]), 0)
        self.assertIn("waiting · retry after the next merge to origin/main", out.getvalue())
        self.assertIn(admission, out.getvalue())
        reviewer = self.receipt("20260922-1212-review", state="exhausted",
                                error=TRANSPORT_DEATH)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([reviewer.name]), 0)
        self.assertIn("exhausted · resumes when a reviewer is eligible", out.getvalue())
        # ... and the default listing carries the same dim lines under each row
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        table = out.getvalue()
        self.assertIn(want, table)
        self.assertIn("waiting · retry after the next merge to origin/main", table)
        self.assertIn(admission, table)
        self.assertIn("exhausted · resumes when a reviewer is eligible", table)

    def test_status_offers_resume_only_while_the_recorded_checkout_remains(self):
        for state, fields in (("stalled", dict(error="stalled three times at review; parked: ak run resume stalled")),
                              ("exhausted", dict(error=NO_VERDICT, review_pending={"round": 1}))):
            directory = self.receipt(state, state=state, finished_at=None, **fields)
            checkout = Path(record.read_state(directory)["worktree"])
            command = f"ak run resume {directory.name}"
            for present in (True, False):
                if not present:
                    checkout.rmdir()
                for flags in ([], ["--plain"]):
                    with self.subTest(state=state, present=present, flags=flags), redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(status.cmd_status([directory.name, *flags]), 0)
                        if present:
                            self.assertIn(f"  continue: {command}", out.getvalue().splitlines())
                        else:
                            self.assertNotIn(command, out.getvalue())

    def test_status_dates_only_the_current_login_resume_or_usage_wait(self):
        from agentkit import terminal
        login = dict(state="waiting_login", waiting_for="claude", error="login expired",
                     finished_at=self.now - 200)
        self.receipt("login", **login)
        self.receipt("resume", **login, login_back_at=self.now - 130)
        self.receipt("quota", state="exhausted", quota_dry=True, error="out of usage",
                     finished_at=self.now - 260, review_pending={"parked": True})
        self.receipt("window", state="exhausted", quota_dry=True, error="out of usage",
                     finished_at=self.now - 310, workers=["astra"])
        reset = time.strftime("%H:%M", time.localtime(self.now + WEEK))
        waits = {"login": ("waiting for claude login", "3m"),
                 "resume": ("waiting to resume", "2m"),
                 "quota": ("waiting for a provider window", "4m"),
                 "window": (f"waiting for openai until {reset}", "5m")}
        with patch.object(time, "time", return_value=self.now), \
                patch.object(staffing, "_cached_providers", return_value=self.providers(100)) as cache:
            for args, names, reads in (([], waits, 0), (["--plain"], waits, 1), (["--why"], waits, 1),
                                       (["login"], ["login"], 0), (["resume", "--plain"], ["resume"], 0),
                                       (["window"], ["window"], 1), (["quota", "--plain"], ["quota"], 1)):
                with self.subTest(args=args), redirect_stdout(io.StringIO()) as out, \
                        patch.object(menu, "task_projection", wraps=menu.task_projection) as project:
                    cache.reset_mock()
                    self.assertEqual(status.cmd_status(args), 0)
                    text = terminal.plain(out.getvalue())
                    self.assertEqual(project.call_count, len(names))
                    self.assertEqual(cache.call_count, reads)
                    for name in names:
                        reason, age = waits[name]
                        if not args and name in ("quota", "window"):
                            reason = "usage exhausted"
                        self.assertIn(f"{reason} · {age}", text)
                        self.assertEqual(text.split().count(age), 1)

    def test_status_keeps_the_quota_wait_when_a_meter_is_unreadable(self):
        from agentkit import terminal
        directory = self.receipt("acme", state="exhausted", quota_dry=True, step="executor",
                                 workers=["astra"], error="out of usage", finished_at=self.now - 230)
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"openai": {"meters": 1}}}))
        with patch.object(time, "time", return_value=self.now):
            for args in ([directory.name], ["--why"], ["--plain"], [directory.name, "--plain"]):
                with self.subTest(args=args), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status(args), 0)
                    text = terminal.plain(out.getvalue())
                    self.assertIn("usage exhausted · 3m", text)
                    self.assertEqual(text.split().count("3m"), 1)
                    if "--plain" not in args:
                        self.assertIn(terminal.state_text("out of usage"), text)
            with patch.object(staffing, "waiting", side_effect=record.StopRequested):
                with self.assertRaises(record.StopRequested):
                    status.status_details(directory, record.read_state(directory))

    def test_status_keeps_an_undated_wait_and_propagates_a_stop(self):
        directory = self.receipt("acme", state="waiting_login", error="login expired",
                                 finished_at=self.now - 200, login_back_at=self.now + 60)
        state = record.read_state(directory)
        reason = "  login expired; waiting to resume"
        with patch.object(time, "time", return_value=self.now):
            self.assertIn(reason, status.status_details(directory, state))
            with patch.object(menu, "task_projection", side_effect=RuntimeError("unavailable")):
                self.assertIn(reason, status.status_details(directory, state))
            with patch.object(menu, "task_projection", side_effect=record.StopRequested):
                with self.assertRaises(record.StopRequested):
                    status.status_details(directory, state)

    def test_status_keeps_the_retry_word_and_reason_together_for_one_draw(self):
        from agentkit import terminal
        at = self.now + 300
        self.receipt("acme", error_retry_at=at, error_since=self.now - 7200, error="transport failed")
        self.receipt("widget", state="waiting", waiting_on={"ref": "origin/stable"},
                     finished_at=self.now - 180, error="merge conflict")
        seat = config.session_path("seat")
        saved = seat.read_bytes()
        rows = status.status_rows

        def close_after_rows(*args, **kwargs):
            result = rows(*args, **kwargs)
            seat.unlink()
            return result

        def draw(args):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
            return [terminal.plain(line) for line in out.getvalue().splitlines()]

        with patch.object(time, "time", return_value=self.now), \
                patch.object(terminal, "content_width", return_value=100):
            for args in ([], ["--why"], ["--plain"]):
                with self.subTest(args=args):
                    seat.write_bytes(saved)
                    with patch.object(status, "status_rows", close_after_rows):
                        lines = draw(args)
                    for name, note, age in (
                            ("acme", f"error · retry {time.strftime('%H:%M', time.localtime(at))}", "1m"),
                            ("widget", "waiting · retry after the next merge to origin/stable", "3m")):
                        row = next(line for line in lines if line.startswith(name + " "))
                        self.assertIn("waiting", row.split()[:2] if args == ["--plain"] else row)
                        explanation, = [line for line in lines if note in line]
                        self.assertIn("session seat exists", explanation)
                        self.assertIn(f"waiting {age}", explanation)
                    seat.unlink(missing_ok=True)
                    lines = draw(args)
                    self.assertIn("needs you", next(line for line in lines if line.startswith("acme ")))
                    self.assertIn("done", next(line for line in lines if line.startswith("widget ")))
                    self.assertTrue(any("run acme parked: transport failed" in line for line in lines))
                    self.assertTrue(any("run widget parked: merge conflict" in line for line in lines))

    def test_status_shows_a_pending_handback_alongside_an_admitted_retry(self):
        from agentkit import terminal
        at = self.now + 300
        directory = self.receipt("acme", error_retry_at=at, handback_pending=True)
        retry = f"error · retry {time.strftime('%H:%M', time.localtime(at))}"
        with patch.dict(os.environ, {config.SESSION_ENV: "seat"}), \
                patch.object(time, "time", return_value=self.now), \
                patch.object(terminal, "content_width", return_value=100):
            for admitted in (True, False):
                if not admitted:
                    config.session_path("seat").unlink()
                for args in ([], ["--why"], ["--plain"]):
                    with self.subTest(admitted=admitted, args=args), redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(status.cmd_status(args), 0)
                        lines = [terminal.plain(line) for line in out.getvalue().splitlines()]
                        self.assertIn("needs you", next(line for line in lines if line.startswith("acme ")))
                        self.assertIn("its ending waits for you: ak run status acme", lines)
                        self.assertEqual(sum(retry in line for line in lines), int(admitted))
        self.assertTrue(record.read_state(directory)["handback_pending"])

    def test_status_by_id_shows_the_retry_as_reaped_after_the_look(self):
        directory = self.receipt("acme", error_retry_at=self.now + 300, error="transport failed")
        reap = handback.reap

        def tick_then_reap(run_dir, state, **_kw):
            with record.record(run_dir) as current:
                transitions.drop_error_retry(current)
            return reap(run_dir, state, **_kw)

        with patch.object(handback, "reap", tick_then_reap), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([directory.name]), 0)
        self.assertIn("needs you", out.getvalue())
        self.assertIn("run acme parked: transport failed", out.getvalue())
        self.assertNotIn("recovery_acknowledged_at", record.read_state(directory))

    def test_parked_run_without_schedule_reads_needs_you(self):
        run_dir = self.receipt("20260922-1213-parked", worktree=False,
                               error="task.md: no `## Done when` section")
        (run_dir / "task.md").unlink()
        run.mark_state(run_dir, "error", "task.md: no `## Done when` section")
        state = record.read_state(run_dir)
        self.assertNotIn("error_retry_at", state)
        want = f"run {run_dir.name} parked: task.md: no `## Done when` section"
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([run_dir.name]), 0)
        screen = out.getvalue()
        self.assertIn("needs you", screen)
        self.assertIn(want, screen)
        # ... and so does the seat that launched it: the word is needs you, the
        # reason names the run, because nobody else will take it up
        config.save_session(self.cfg, "seat", "astra", ["astra", "spark"])
        record.save_state(run_dir, {**state, "launched_session": "seat"})
        found = watch.session_state("seat", session={"name": "seat"}, cfg=self.cfg,
                                    records=[(run_dir, record.read_state(run_dir))],
                                    live={})
        self.assertEqual(found["word"], "needs you")
        self.assertEqual(found["reason"], want)

    def test_a_told_error_says_how_it_ended_never_parked(self):
        # a refusal its own `ak run` printed, or an ending handed back, is its seat's already:
        # the row reads `done`, and the line under it says how it ended, never that it waits
        # on anyone (20 Oct 2026)
        run_dir = self.receipt("20261020-1349-refused", worktree=False,
                               error="4 done-when checks: a task has at most 3; split it",
                               handed_back=self.now - 30)
        state = record.read_state(run_dir)
        self.assertEqual(status.status_state_word(state), "done")
        self.assertEqual(status.parked_line(state, run_dir.name),
                         "error: 4 done-when checks: a task has at most 3; split it")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        self.assertIn("error: 4 done-when checks", out.getvalue())
        self.assertNotIn("parked", out.getvalue())

    def test_parked_settled_errors_do_not_override_the_seat(self):
        directory = self.receipt("20260923-0300-old-error", worktree=False,
                                  launched_session="seat")
        original = record.read_state(directory)
        # Each guard stands alone: an acknowledged or handed-back error need not
        # age out before a current turn or a later done can speak for its seat.
        for reason, extra in (
                ("aged", {"finished_at": self.now - gc.GC_AGE - 1}),
                ("acknowledged", {"finished_at": self.now - 2 * 86400,
                                  "recovery_acknowledged_at": self.now - 60}),
                ("handed back", {"handed_back": self.now - 30}),
                ("hand-back pending", {"handback_pending": True}),
                ("superseded", {})):
            records = [(directory, {**original, **extra})]
            if reason == "superseded":
                # A replacement may have been delivered from another seat.
                records.append((config.RUNS / "replacement", {
                    "run_id": "replacement", "title": original["title"],
                    "state": "pass", "merged": True, "finished_at": self.now - 10,
                    "launched_session": "another-seat"}))
            for index in (None, transitions.supersession_index(records)):
                for word, detail, live, notice in (
                        ("working", "", {"hooked": "working",
                                          "hooked_at": self.now - 20}, None),
                        ("done", "Shipped it", {}, None),
                        ("idle", "", {}, None)):
                    config.plan_path("seat").write_text("- [x] Shipped it\n" if word == "done" else "")
                    with self.subTest(reason=reason, indexed=index is not None, word=word), \
                            patch.object(watch.notify, "last", return_value=notice):
                        found = watch.session_state(
                            "seat", self.now, session={"name": "seat"}, cfg=self.cfg,
                            records=records, index=index, live=live, harness="claude",
                            auth_out={}, gh_out={}, token_out={}, previous={})
                        self.assertEqual((found["word"], found["reason"]), (word, detail))

    def test_parked_conflict_upstream_names_a_ref_that_can_move(self):
        # the fixer note ends "... of origin/main; it was aborted": the capture must
        # stop at the `;`, or the run parks on a ref that can never move
        self.assertEqual(transitions.conflict_upstream({"merge_note": CONFLICT_NOTE}), "origin/main")
        self.assertEqual(transitions.conflict_upstream({"merge_note": BUDGET_NOTE}), "origin/main")
        self.assertEqual(transitions.conflict_upstream({"merge_note": None, "base": "main"}),
                         "origin/main")

    def test_parked_upstream_sha_accepts_only_a_full_sha(self):
        sha = "ab" * 20
        url = b"https://example.invalid/repo.git\n"
        configured = b"command line:\0remote.origin.url\nshortcut:repo.git\0"

        def origin_url(wt, command, *args, **_kw):
            return configured if command == "config" else url

        with patch.object(gitcall, "fetch", side_effect=AssertionError("no fetch")):
            with patch.object(gitcall, "git", side_effect=AssertionError("invalid ref")), \
                    patch.object(deliver, "remote_tip", side_effect=AssertionError("invalid ref")):
                for bad in ("", None, "main", "upstream/main", "origin/", "origin/a..b", "origin/main*"):
                    self.assertIsNone(transitions.upstream_sha("/nowhere", bad))
                self.assertIsNone(transitions.upstream_sha("", "origin/main"))
            with patch.object(gitcall, "git", side_effect=config.Error("No such remote 'origin'")), \
                    patch.object(deliver, "remote_tip", side_effect=AssertionError("no origin remote")):
                self.assertIsNone(transitions.upstream_sha("/nowhere", "origin/main"))
            with patch.object(gitcall, "git", side_effect=origin_url) as origin:
                with patch.object(deliver, "remote_tip", return_value=(1, sha, "fatal: no such repo")):
                    self.assertIsNone(transitions.upstream_sha("/nowhere", "origin/main"))
                with patch.object(deliver, "remote_tip", side_effect=gitcall.Stopped("timed out")):
                    with self.assertRaises(gitcall.Stopped):
                        transitions.origin_branch_sha("/nowhere", "origin/main")
                    self.assertIsNone(transitions.upstream_sha("/nowhere", "origin/main"))
                with patch.object(deliver, "remote_tip", return_value=(0, "origin/main;^{commit}", "")):
                    self.assertIsNone(transitions.upstream_sha("/nowhere", "origin/main;"))
                for bad_oid in (None, "", "0" * 40, "0" * 64, "ab" * 19, "AB" * 20):
                    with patch.object(deliver, "remote_tip", return_value=(0, bad_oid, "")):
                        self.assertIsNone(transitions.upstream_sha("/nowhere", "origin/main"))
                with patch.object(deliver, "remote_tip", return_value=(0, sha, "")) as read:
                    origin.reset_mock()
                    self.assertEqual(transitions.upstream_sha("/nowhere", "origin/main"), sha)
                    read.assert_called_once()
                    self.assertEqual(read.call_args.args, ("/nowhere", "origin", "refs/heads/main"))
                    env = read.call_args.kwargs["env"]
                    self.assertEqual(env["GIT_DIR"], "/nowhere/.git")
                    self.assertNotIn("GIT_CONFIG_COUNT", env)
                    self.assertNotIn("GIT_CONFIG_PARAMETERS", env)
                    self.assertTrue(callable(read.call_args.kwargs["before_retry"]))
                    self.assertEqual(origin.call_args_list, [
                        call("/nowhere", "remote", "get-url", "origin", env=env, decode=bytes),
                        call("/nowhere", "config", "--null", "--show-origin", "--list", env=env, decode=bytes),
                    ] * 2)
                with patch.object(deliver, "remote_tip", return_value=(0, "ef" * 32, "")):
                    # a sha256 repository's 64-char oids count as an answer too
                    self.assertEqual(transitions.upstream_sha("/nowhere", "origin/main"), "ef" * 32)
            with patch.object(gitcall, "git", side_effect=[
                    url, configured, config.Error("No such remote 'origin'")]), \
                    patch.object(deliver, "remote_tip", return_value=(0, sha, "")) as read:
                self.assertIsNone(transitions.upstream_sha("/nowhere", "origin/main"))
                read.assert_called_once()
            secret = "tok_secret_value_123"
            onbranch_cfg = (f"command line:\0remote.origin.url\nhttps://{secret}@example.invalid/repo.git\0"
                            f"command line:\0includeif.onbranch:main.path\n/tmp/{secret}.cfg\0").encode()
            with patch.object(gitcall, "git", side_effect=lambda _wt, cmd, *_a, **_kw:
                              onbranch_cfg if cmd == "config" else f"https://{secret}@example.invalid/repo.git\n".encode()):
                with patch.object(gitcall, "git_dir", side_effect=gitcall.Stopped("timed out")):
                    with self.assertRaises(gitcall.Stopped):
                        transitions.origin_branch_sha("/nowhere", "origin/main")
                with patch.object(gitcall, "git_dir", return_value=Path("/nowhere/.git")), \
                        patch.object(gitcall, "common_dir", return_value=Path("/nowhere/.git")), \
                        patch.object(gitcall, "tool_run", return_value=(0, "future\n", "")):
                    with self.assertRaises(config.Error) as err:
                        transitions.origin_branch_sha("/nowhere", "origin/main")
                    self.assertNotIn(secret, str(err.exception))
            for err_kind in (config.Error, gitcall.Stopped):
                with patch.object(gitcall, "git", side_effect=err_kind(f"bad config /tmp/{secret}.cfg")):
                    with self.assertRaises(err_kind) as err:
                        transitions.origin_branch_sha("/nowhere", "origin/main")
                    self.assertNotIn(secret, str(err.exception))
            with patch.object(gitcall, "git", side_effect=origin_url), \
                    patch.object(deliver, "remote_tip", side_effect=gitcall.Stopped(f"denied https://{secret}@example.invalid")):
                with self.assertRaises(gitcall.Stopped) as err:
                    transitions.origin_branch_sha("/nowhere", "origin/main")
                self.assertNotIn(secret, str(err.exception))
            wt_cfg = (f"command line:\0remote.origin.url\nhttps://{secret}@example.invalid/repo.git\0"
                      f"command line:\0extensions.worktreeconfig\ntrue\0").encode()
            with patch.object(gitcall, "git", side_effect=lambda _wt, cmd, *_a, **_kw:
                              wt_cfg if cmd == "config" else f"https://{secret}@example.invalid/repo.git\n".encode()):
                for err_kind in (gitcall.Stopped, config.Error):
                    with patch.object(gitcall, "git_dir", side_effect=err_kind(f"bad {secret}")):
                        with self.assertRaises(err_kind) as err:
                            transitions.origin_branch_sha("/nowhere", "origin/main")
                        self.assertNotIn(secret, str(err.exception))

    def test_parked_dry_run_changes_nothing_on_disk(self):
        due = self.receipt("20260922-1300-due", error_retry_at=self.now - 1,
                           error_retries=1)
        fresh = self.receipt("20260922-1301-fresh")
        record.save_state(fresh, {**record.read_state(fresh), "error_retry_at": None})
        gone = self.receipt("20260922-1302-gone", worktree=False,
                            error_retry_at=self.now - 1, error_retries=0)
        record.save_state(gone, {**record.read_state(gone),
                              "worktree": str(self.root / "nowhere")})
        waiter = self.receipt("20260922-1303-waiter", state="waiting", verdict="FAIL",
                              error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                              waiting_on={"ref": "origin/main", "sha": "0" * 40})
        failed = self.receipt("20260922-1304-failed", state="fail", verdict="FAIL",
                              error=None, merge_note=CONFLICT_NOTE,
                              round_summaries=[{"round": 1, "verdict": "PASS",
                                                "done_when": True}])
        (failed / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        before = {d: (d / "run.json").read_bytes()
                  for d in (due, fresh, gone, waiter, failed)}
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("a dry run launches nothing")), \
                patch.object(transitions, "upstream_sha",
                             side_effect=AssertionError("a dry run fetches nothing")):
            watch.resume_errored(dry_run=True, log=self.log, now=self.now)
            watch.resume_waiting(dry_run=True, log=self.log, now=self.now)
        for d, content in before.items():
            self.assertEqual((d / "run.json").read_bytes(), content, d.name)
        self.assertIn(f"would resume {due.name}: error retry due", self.logs)
        self.assertIn(f"would schedule {fresh.name}: error retry", self.logs)
        self.assertIn(f"would leave {gone.name} parked for a person: "
                      "cannot be resumed where it stopped", self.logs)
        self.assertIn(f"would resume {waiter.name} after the next merge to origin/main",
                      self.logs)
        self.assertIn(f"would park {failed.name} waiting on origin/main", self.logs)

    def test_parked_transport_reresume_waits_out_the_hour(self):
        run_dir = self.receipt("20260922-1305-capped", state="exhausted",
                               executor="opus", error=TRANSPORT_DEATH,
                               exhausted_resume_at=self.now - 700)
        calls = []
        with patch.object(run, "spawn_bg", side_effect=lambda d, a, expected=None, park_as=False:
                          calls.append((d, a, expected)) or 0):
            # past the quota throttle, inside the hour: a dead reviewer costs
            # reviewer turns by the hour, not by the tick
            watch.resume_exhausted(self.cfg, self.providers(), log=self.log, now=self.now)
            self.assertEqual(calls, [])
            watch.resume_exhausted(self.cfg, self.providers(), log=self.log,
                                   now=self.now + 3600)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], ["resume", run_dir.name])

    def test_parked_no_verdict_exhausted_is_not_tick_resumed(self):
        self.assertTrue(transitions.reviewer_transport_dead(TRANSPORT_DEATH))
        self.assertFalse(transitions.reviewer_transport_dead(NO_VERDICT))
        self.assertFalse(transitions.reviewer_transport_dead(None))
        run_dir = self.receipt("20260922-1306-stuck", state="exhausted",
                               executor="opus", error=NO_VERDICT)
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("stuck is not dead")):
            watch.resume_exhausted(self.cfg, self.providers(), log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        self.assertEqual(record.read_state(run_dir)["state"], "exhausted")
        self.assertEqual(status.parked_line(record.read_state(run_dir), run_dir.name), "")

    def test_parked_scheduled_error_is_never_announced(self):
        owned = self.receipt("20260922-1307-quiet", error_retry_at=self.now + 300,
                             error_retries=1, launched_session="seat")
        state = record.read_state(owned)
        self.assertFalse(handback.owes_ending(state))
        with patch.object(handback, "hand_back",
                          side_effect=AssertionError("nothing to hand back")):
            run.announce(state, owned, self.log, self.cfg)
        # ... while an error with no scheduled retry still owes its telling
        bare = self.receipt("20260922-1308-told", worktree=False,
                            launched_session="seat")
        record.save_state(bare, {**record.read_state(bare),
                              "worktree": str(self.root / "nowhere")})
        self.assertTrue(handback.owes_ending(record.read_state(bare)))

    def test_parked_old_conflict_fail_is_never_parked(self):
        old = self.receipt("20260922-1309-old", state="fail", verdict="FAIL",
                           error=None, merge_note=CONFLICT_NOTE,
                           round_summaries=[{"round": 1}],
                           finished_at=self.now - gc.GC_AGE - 1)
        (old / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        with patch.object(transitions, "upstream_sha",
                          side_effect=AssertionError("never parked, never fetched")), \
                patch.object(run, "spawn_bg",
                             side_effect=AssertionError("never parked, never resumed")):
            watch.resume_waiting(log=self.log, now=self.now)
        self.assertEqual(record.read_state(old)["state"], "fail")

    def test_parked_looked_at_conflict_fail_is_not_parked(self):
        self.assert_conflict_left_alone(recovery_acknowledged_at=self.now - 10)

    def test_parked_handed_back_conflict_fail_is_not_parked(self):
        self.assert_conflict_left_alone(handed_back=self.now - 10, handback_pending=True,
                                        handback_wait_reason="mid-turn")

    def test_parked_by_hand_conflict_fail_is_not_parked(self):
        self.assert_conflict_left_alone(launched_session=None)

    def test_parked_day_old_conflict_fail_is_not_parked(self):
        for age in (86400, 86401):
            with self.subTest(age=age):
                self.assert_conflict_left_alone(finished_at=self.now - age)

    def test_parked_carded_or_orphaned_conflict_fail_is_not_parked(self):
        for extra in ({"recovery_notified": "discord"}, {"launched_session": "gone"}):
            with self.subTest(extra=extra):
                self.assert_conflict_left_alone(**extra)

    def assert_conflict_left_alone(self, **extra):
        name = f"20260923-1200-conflict-{len(list(config.RUNS.iterdir()))}"
        directory = self.receipt(name, state="fail", verdict="FAIL", error=None,
                                 merge_note=CONFLICT_NOTE,
                                 round_summaries=[{"round": 1}], **extra)
        (directory / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        before = (directory / "run.json").read_bytes()
        with patch.object(transitions, "upstream_sha",
                          side_effect=AssertionError("history: never fetched")), \
                patch.object(run, "spawn_bg",
                             side_effect=AssertionError("history: never resumed")):
            watch.resume_waiting(dry_run=True, log=self.log, now=self.now)
            watch.resume_waiting(log=self.log, now=self.now)
        self.assertEqual((directory / "run.json").read_bytes(), before)
        self.assertEqual(self.logs, [])

    def test_parked_error_retry_drops_stamps_on_settled_old_and_unowned_endings(self):
        # The gate applies before scheduling an old receipt as well as before
        # spending a retry already stamped by the loop. Only stale retry marks go.
        for n, extra in enumerate((
                {"handed_back": self.now - 30}, {"recovery_notified": "discord"},
                {"recovery_acknowledged_at": self.now - 30},
                {"launched_session": None}, {"launched_session": "gone"},
                {"finished_at": self.now - 86400},
                {"finished_at": self.now - 86401}, {"finished_at": None},
                {"handed_back": self.now - 30, "task": False})):
            for stamped in (False, True):
                with self.subTest(extra=extra, stamped=stamped):
                    directory = self.receipt(f"20260923-1201-error-{n}-{stamped}", **extra)
                    if stamped:
                        record.save_state(directory, {**record.read_state(directory),
                                                   "error_retry_at": self.now - 1,
                                                   "error_retries": 2})
                    before = (directory / "run.json").read_bytes()
                    original = record.read_state(directory)
                    self.assertFalse(transitions.going(original))
                    self.assertEqual(menu.run_state_word(original), "needs you")
                    # never a retry; an ending already its seat's waits on nobody
                    reason = handback.handback_reason(original)
                    self.assertEqual(status.parked_line(original, now=self.now),
                                     f"error: {reason}" if transitions.settled(original)
                                     else f"run {directory.name} parked: {reason}")
                    self.logs.clear()
                    with patch.object(run, "spawn_bg",
                                      side_effect=AssertionError("history stays stopped")):
                        watch.resume_errored(dry_run=True, log=self.log, now=self.now)
                        self.assertEqual((directory / "run.json").read_bytes(), before)
                        watch.resume_errored(log=self.log, now=self.now)
                    for key in ("error_retry_at", "error_retries"):
                        original.pop(key, None)
                    self.assertEqual(record.read_state(directory), original)
                    self.assertEqual(len(self.logs), 2 if stamped else 0)
                    if stamped:
                        self.assertIn("parked for a person", self.logs[-1])
                        if extra.get("task") is False:
                            self.assertIn("cannot be resumed where it stopped", self.logs[-1])
                    self.logs.clear()
                    watch.resume_errored(log=self.log, now=self.now)
                    self.assertEqual(self.logs, [])

    def test_parked_unowned_or_settled_error_is_born_without_a_retry(self):
        for n, extra in enumerate((
                {"launched_session": None}, {"launched_session": "gone"},
                {"handed_back": self.now - 30}, {"recovery_notified": "discord"},
                {"recovery_acknowledged_at": self.now - 30})):
            with self.subTest(extra=extra):
                directory = self.receipt(f"20260923-1210-born-{n}",
                                         error_retry_at=self.now - 1, error_retries=2, **extra)
                run.mark_state(directory, "error", "transport failed")
                state = record.read_state(directory)
                self.assertNotIn("error_retry_at", state)
                self.assertNotIn("error_retries", state)
                self.assertFalse(transitions.going(state))
                self.assertEqual(menu.run_state_word(state), "needs you")
                self.assertEqual(status.parked_line(state),
                                 "error: transport failed" if transitions.settled(state)
                                 else f"run {directory.name} parked: transport failed")

    def test_parked_explicit_acknowledgement_cancels_error_retry(self):
        directory = self.receipt("20260923-1211-ack", error_retry_at=self.now - 1,
                                 error_retries=2)
        transitions.acknowledge(directory)
        state = record.read_state(directory)
        self.assertTrue(state["recovery_acknowledged_at"])
        self.assertNotIn("error_retry_at", state)
        self.assertNotIn("error_retries", state)
        self.assertFalse(transitions.going(state))
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("acknowledged: never resumed")):
            watch.resume_errored(log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([directory.name]), 0)
        self.assertIn(f"error: {state['error']}", out.getvalue())
        self.assertNotIn("retry due", out.getvalue())

    def test_parked_ineligible_waiting_run_is_not_resumed(self):
        for n, extra in enumerate((
                {"handed_back": self.now - 30}, {"recovery_notified": "discord"},
                {"recovery_acknowledged_at": self.now - 30},
                {"launched_session": None}, {"launched_session": "gone"},
                {"finished_at": self.now - 86400}, {"finished_at": self.now - 86401})):
            with self.subTest(extra=extra):
                self.logs.clear()
                directory = self.receipt(f"20260923-1212-wait-{n}", state="waiting",
                                         error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                                         waiting_on={"ref": "origin/main", "sha": "0" * 40},
                                         **extra)
                before = (directory / "run.json").read_bytes()
                with patch.object(transitions, "upstream_sha",
                                  side_effect=AssertionError("history: never fetched")), \
                        patch.object(run, "spawn_bg",
                                     side_effect=AssertionError("history: never resumed")):
                    watch.resume_waiting(dry_run=True, log=self.log, now=self.now, run=directory)
                    watch.resume_waiting(log=self.log, now=self.now, run=directory)
                self.assertEqual((directory / "run.json").read_bytes(), before)
                self.assertEqual(self.logs, [])
                state = record.read_state(directory)
                self.assertFalse(transitions.going(state))
                self.assertEqual(menu.run_state_word(state), "done")
                self.assertFalse(menu.v5o_needs_look(state, now=self.now))
                self.assertEqual(status.parked_line(state, now=self.now),
                                 f"run {directory.name} parked: {CONFLICT_NOTE}")

                # A line member is unfinished work even when this ending's retry
                # would belong to a person: only the lander advances its record.
                state["waiting_on"] = {"line": deliver.merge_lock_path(
                    "https://github.com/acme/widget.git", "origin/main").name,
                    "joined": self.now - 30}
                record.save_state(directory, state)
                self.assertTrue(transitions.going(state, now=self.now))
                self.assertEqual(menu.run_state_word(state), "waiting")
                self.assertIn("in line to land on main", status.parked_line(state, now=self.now))
                before = (directory / "run.json").read_bytes()
                self.lander.reset_mock()
                with patch.object(run, "spawn_bg", side_effect=AssertionError("only the lander")):
                    watch.resume_waiting(dry_run=True, log=self.log, now=self.now, run=directory)
                    self.lander.assert_not_called()
                    watch.resume_waiting(log=self.log, now=self.now, run=directory)
                name = state["waiting_on"]["line"]
                self.assertEqual(self.logs, [f"would start lander for {name}"])
                self.lander.assert_called_once_with(config.RUNS / name, self.log)
                self.assertEqual((directory / "run.json").read_bytes(), before)

    def test_parked_ineligible_merge_wait_does_not_override_the_seat_or_page(self):
        directory = self.receipt("20260923-1215-history", state="waiting",
                                 error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                                 waiting_on={"ref": "origin/main", "sha": "0" * 40})
        original = record.read_state(directory)
        for extra in ({"finished_at": self.now - 25 * 3600},
                      {"handed_back": self.now - 30}, {"recovery_notified": "discord"},
                      {"recovery_acknowledged_at": self.now - 30},
                      {"launched_session": None}, {"launched_session": "gone"}):
            state = {**original, **extra}
            record.save_state(directory, state)
            records = [(directory, state)]
            for index in (None, transitions.supersession_index(records)):
                for word, live, notice in (
                        ("working", {"hooked": "working", "hooked_at": self.now - 20}, None),
                        ("done", {}, None),
                        ("idle", {}, None)):
                    config.plan_path("seat").write_text("- [x] Shipped it\n" if word == "done" else "")
                    with self.subTest(extra=extra, indexed=index is not None, word=word), \
                            patch.object(watch.notify, "last", return_value=notice), \
                            patch.object(watch, "seat_read", return_value=live), \
                            patch.object(watch.notify, "_send_card", return_value=0) as send, \
                            patch.object(orch, "tmux_out", return_value=(0, "")):
                        facts = dict(session={"name": "seat"}, cfg=self.cfg, live=live,
                                     harness="claude", auth_out={}, gh_out={}, token_out={},
                                     previous={})
                        expected = watch.session_state("seat", self.now, records=[], **facts)
                        found = watch.session_state("seat", self.now, records=records,
                                                    index=index, **facts)
                        if "finished_at" in extra and word != "working":
                            # only its age turned it away: nobody told him, so it is his
                            self.assertEqual(found["reason"], f"run {directory.name} "
                                             f"waits to merge: {CONFLICT_NOTE}")
                            self.assertEqual(found["word"], "needs you")
                        else:
                            self.assertEqual(found, expected)
                            self.assertEqual(found["word"], word)
                        self.assertFalse(menu.v5o_needs_look(state, now=self.now))
                        self.assertTrue(all(counts == (0, 0, 0) for counts in
                                            handback.seat_tallies([state], now=self.now).values()))
                        if found["word"] != "needs you":
                            for at in (self.now, self.now + 120):
                                self.assertEqual(watch.notify.transition(
                                    "seat", found, now=at, seat={"name": "seat"}), 0)
                            self.assertFalse(any(call.args[1] == "needs"
                                                 for call in send.call_args_list))
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status([directory.name]), 0)
            self.assertIn(f"run {directory.name} parked: {CONFLICT_NOTE}", out.getvalue())
            self.assertNotIn("needs you", out.getvalue())

    def test_parked_stop_hook_waits_only_for_admitted_retries(self):
        # The real hook reads only this throwaway HOME; both record directories
        # point to the same fixtures the tick reads, never to the owner's state.
        home = self.root / "hook-home"
        ak = home / ".agentkit"
        ak.mkdir(parents=True)
        (ak / "runs").symlink_to(config.RUNS, target_is_directory=True)
        (ak / "state").symlink_to(config.STATE, target_is_directory=True)
        directory = self.receipt("20260923-1216-hook", error_retry_at=self.now + 60)
        original = record.read_state(directory)
        payload = json.dumps({"last_assistant_message": "I will carry on later."})
        # the seat owes work: an open line in its plan, which a stop is judged against
        (config.STATE / "plan-seat.md").write_text("- [ ] the parser parses · check: `false` · acme · written 2026-10-09 12:00\n")
        for word in ("error", "waiting"):
            for extra in ({}, {"finished_at": self.now - 25 * 3600},
                          {"handed_back": self.now - 30}, {"recovery_notified": "discord"},
                          {"recovery_acknowledged_at": self.now - 30},
                          {"launched_session": None}, {"launched_session": "gone"}):
                with self.subTest(word=word, extra=extra):
                    state = {**original, "state": word, **extra}
                    record.save_state(directory, state)
                    # Even a run launched during this turn cannot justify a stop
                    # once its retry was rejected.
                    (config.STATE / "stop-seat.json").write_text(json.dumps(
                        {"session": "seat", "turn": self.now - 1000, "blocks": 0}))
                    env = {**os.environ, "HOME": str(home), "AGENTKIT_SESSION": "seat"}
                    result = subprocess.run(["bash", str(REPO / "hooks/orchestrator-stop.sh")],
                                            input=payload, text=True, capture_output=True,
                                            env=env, cwd=self.root, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    if transitions.going(state, now=self.now):
                        self.assertEqual(result.stdout, "")
                    else:
                        self.assertEqual(json.loads(result.stdout)["decision"], "block")

    def test_parked_waiting_rechecks_admission_after_fetch(self):
        directory = self.receipt("20260923-1213-race", state="waiting",
                                 waiting_on={"ref": "origin/main", "sha": "0" * 40})

        def fetch(*_args):
            record.save_state(directory, {**record.read_state(directory),
                                       "handed_back": self.now})
            return "1" * 40

        with patch.object(transitions, "upstream_sha", side_effect=fetch), \
                patch.object(run, "spawn_bg",
                             side_effect=AssertionError("handed back during fetch")):
            watch.resume_waiting(log=self.log, now=self.now)
        self.assertNotIn("waiting_resume_at", record.read_state(directory))
        self.assertEqual(self.logs, [])

    def test_parked_stale_schedules_do_not_keep_seats_working_or_history_listed(self):
        for word in ("error", "waiting"):
            with self.subTest(word=word):
                directory = self.receipt(f"20260923-1214-stale-{word}", state=word,
                                         finished_at=self.now - 86401,
                                         error_retry_at=self.now - 1, error_retries=2)
                state = record.read_state(directory)
                found = watch.session_state(
                    "seat", self.now, session={"name": "seat"}, cfg=self.cfg,
                    records=[(directory, state)], live={}, auth_out={}, gh_out={},
                    token_out={}, previous={})
                self.assertEqual(found["word"], "needs you")
                self.assertEqual(found["reason"], status.parked_line(state, now=self.now)
                                 if word == "error" else f"run {directory.name} waits to "
                                 f"merge: {handback.handback_reason(state)}")
                self.assertEqual(menu.v5o_needs_look(state, now=self.now), word == "error")
                record.save_state(directory, {**state, "finished_at": self.now - gc.GC_AGE - 1})
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status([]), 0)
                self.assertNotIn(directory.name, out.getvalue())
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status([directory.name]), 0)
                self.assertIn(f"run {directory.name} parked:", out.getvalue())
                self.assertNotIn("retry due", out.getvalue())
                if word == "error":
                    self.assertNotIn("error_retry_at", record.read_state(directory))
                    self.assertNotIn("error_retries", record.read_state(directory))

    def test_parked_recent_conflict_from_renamed_session_still_parks(self):
        directory = self.receipt("20260923-1202-renamed", state="fail", verdict="FAIL",
                                 error=None, merge_note=CONFLICT_NOTE,
                                 round_summaries=[{"round": 1}],
                                 finished_at=self.now - 86399, handback_pending=True)
        (directory / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        config.rename_session("seat", "renamed")
        with patch.object(transitions, "upstream_sha", return_value="1" * 40):
            watch.resume_waiting(log=self.log, now=self.now)
        state = record.read_state(directory)
        self.assertEqual(state["state"], "waiting")
        self.assertNotIn("handback_pending", state)
        self.assertIn("session renamed exists", status.parked_line(state, now=self.now))

    def test_parked_tick_resume_keeps_the_sessions_worker_pair(self):
        config.save_session(self.cfg, "seat", "fable", ["astra", "spark"])
        providers = self.providers(openai_used=50, meta_used=60)
        providers["xai"] = {"meters": [meter("weekly", 0, self.now + WEEK)]}
        # Without the saved session's list, the healthy Grok would win this handover.
        self.assertEqual(staffing.next_executor(self.cfg, providers, {"anthropic"}, "spark",
                                            self.log, workers=["grok", "astra", "spark"])[0],
                         "grok")

        class Picked(Exception):
            pass

        def drive(cfg, directory, opts, log, prior=None):
            # Exercise the real resume's role selection; stop before any worker turn.
            with self.assertRaises(Picked):
                run.loop(cfg, directory, directory / "task.md", opts, log, prior)
            return 0

        for word in ("error", "waiting"):
            with self.subTest(word=word):
                directory = self.receipt(f"20260923-1203-pair-{word}", state=word,
                                         executor="opus",
                                         error_retry_at=self.now - 1,
                                         waiting_on={"ref": "origin/main", "sha": "0" * 40})

                def resume(d, args, expected=None, park_as=False):
                    self.assertEqual(record.read_state(d), expected)
                    return run.cmd_resume(args[1:])

                with patch.object(run, "spawn_bg", side_effect=resume), \
                        patch.object(transitions, "upstream_sha", return_value="1" * 40), \
                        patch.object(run, "drive", side_effect=drive), \
                        patch.object(run, "collect_usage", return_value=providers), patch.object(staffing, "collect_usage", return_value=providers), \
                        patch.object(gc, "disk_pressure", return_value=False), \
                        patch.object(run, "exclude_junk"), \
                        patch.object(gitcall, "common_dir"), \
                        patch.object(gitcall, "no_auto_gc"), \
                        patch.object(run, "join_session_project"), patch.object(handback, "join_session_project"), \
                        patch.object(run, "rounds", side_effect=Picked):
                    if word == "error":
                        watch.resume_errored(log=self.log, now=self.now)
                    else:
                        watch.resume_waiting(log=self.log, now=self.now)
                after = record.read_state(directory)
                self.assertEqual(after["state"], "running")
                self.assertEqual((after["executor"], after["reviewer"]), ("astra", "spark"))
                self.assertEqual(run.run_workers(self.cfg, after), ["astra", "spark"])

    def test_parked_waiting_resume_drops_the_previous_attempts_marks(self):
        # a `waiting` resume is a new attempt like a FAIL's: the delivery note of
        # the attempt it replaces goes before the drive, so a resume that dies
        # before the merge leaves no note describing the previous attempt
        waiter = self.receipt("20260922-1312-again", state="waiting", verdict="FAIL",
                              error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                              merge_failed=True,
                              review_pending={"round": 2, "summary": "old",
                                              "reason": "before the abort dropped it"},
                              round_summaries=[{"round": 1, "verdict": "PASS",
                                                "done_when": True}],
                              waiting_on={"ref": "origin/main", "sha": "0" * 40})
        (waiter / "log.txt").write_text(f"not merged: {CONFLICT_NOTE}\n")
        with patch.object(run, "commit_identity", return_value={}), \
                patch.object(run, "drive", return_value=0):
            self.assertEqual(run.cmd_resume([waiter.name]), 0)
        after = record.read_state(waiter)
        self.assertFalse(after["merge_failed"])
        self.assertIsNone(after["merge_note"])
        self.assertNotIn("review_pending", after)
        self.assertNotIn("waiting_on", after)
        self.assertEqual(after["resume_from"], "waiting")

    def test_parked_stop_ends_a_scheduled_retry(self):
        # the owner's off-switch for the ladder: stopping the seat stops its error
        # run, dropping its stamp, and its waiter, dropping its wait, so the tick
        # that would have resumed them finds nothing to resume
        run_dir = self.receipt("20260923-0200-stop", error_retry_at=self.now + 300,
                               error_retries=1, launched_session="seat")
        waiter = self.receipt("20260923-0201-stopwait", state="waiting", verdict="FAIL",
                              error=CONFLICT_NOTE, merge_note=CONFLICT_NOTE,
                              waiting_on={"ref": "origin/main", "sha": "0" * 40},
                              waiting_resume_at=self.now + 900,
                              launched_session="seat")
        with redirect_stdout(io.StringIO()):
            stop.stop_owned_runs("seat")
        for d in (run_dir, waiter):
            after = record.read_state(d)
            self.assertEqual(after["state"], "stopped")
            for key in ("error_retry_at", "error_retries", "waiting_on",
                        "waiting_resume_at", "resume_after"):
                self.assertNotIn(key, after)
            self.assertFalse(transitions.going(after))
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("stopped runs stay stopped")):
            watch.resume_errored(log=self.log, now=self.now + 3600)
            watch.resume_waiting(log=self.log, now=self.now + 3600)
        self.assertEqual(self.logs, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
