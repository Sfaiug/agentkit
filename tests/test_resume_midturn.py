"""A dead loop resumes itself where it stopped, continuing the open turn.

Offline: fake run directories, a dead pid that is never signalled, and a fake adapter
recording the session id and prompt of every turn it is asked for. The real adapters
are run once, against fake harness binaries, for the resume spelling each harness
takes. No tmux, no webhook, no model call.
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
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.hand_in import scripted, smoke, stateful
from agentkit import config, handback, notify, orch, roundloop, run, status, watch
from agentkit import harness, host, record, turns

LOST = "No conversation found with session ID: gone"
ADAPTER = """import json, os, sys
from pathlib import Path
record = Path(os.environ["RESUME_FIXTURE"]) / "calls.jsonl"
if len(sys.argv) < 2:
    sys.exit(2)
if sys.argv[1] == "auth":
    print("token file")
    sys.exit(0)
if sys.argv[1] == "usage":
    print(json.dumps({{"meters": [{{"name": "weekly", "used": 0}}]}}))
    sys.exit(0)
if sys.argv[1] != "run":
    sys.exit(2)
prompt = Path(sys.argv[5]).read_text()
out = Path(sys.argv[6])
sid = sys.argv[7] if len(sys.argv) > 7 else ""
out.mkdir(parents=True, exist_ok=True)
with record.open("a") as fh:
    fh.write(json.dumps({{"sid": sid, "prompt": prompt, "out": out.name}}) + "\\n")
if sid and sid == os.environ.get("RESUME_DIE", ""):
    sys.exit(1)
says = json.loads(os.environ.get("RESUME_SAYS", "[]"))
asked = len(record.read_text().splitlines())
if asked <= len(says):
    say = says[asked - 1]
    for name in ("events.jsonl", "final.md", "stderr.log"):
        (out / name).write_text(say.get(name, ""))
    sys.exit(say.get("exit", 1))
(out / "events.jsonl").write_text('{{"type": "result"}}\\n')
(out / "final.md").write_text(os.environ.get("RESUME_FINAL", "## Summary\\ncontinued\\n"))
(out / "session_id").write_text(sid or "fresh-session")
sys.exit(0)
"""


class ResumeMidturn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-resume-midturn-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        adapters = self.root / "adapters"
        adapters.mkdir()
        script = f"#!{sys.executable}\n{scripted(ADAPTER.format())}"
        for harness in ("claude", "codex", "muse"):
            path = adapters / f"{harness}.sh"
            path.write_text(script)
            path.chmod(0o755)
            stateful(path, self.root)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root),
            "AGENTKIT_ADAPTER_DIR": str(adapters),
            "RESUME_FIXTURE": str(self.root),
            "AGENTKIT_DISCORD_WEBHOOK": "off",
            "AK_RUN_ROLE": "",
            "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "TMUX": "",
        }, clear=False))
        self.stack.enter_context(patch.object(run.time, "sleep", lambda _seconds: None))
        self.resumed = []
        self.stack.enter_context(patch.object(
            watch, "launch_resume",
            side_effect=lambda run_id, log=lambda _: None: self.resumed.append(run_id) or True))
        self.cards = []     # what anybody is told: a card, or what a gone seat is reopened to hear
        for module, name, answer in ((notify, "shaped", 0), (watch, "tell_gone", "orchestrator")):
            self.stack.enter_context(patch.object(
                module, name, side_effect=lambda *args, answer=answer, **kwargs:
                self.cards.append((args, kwargs)) or answer))
        self.stack.enter_context(patch.object(orch, "watching", return_value=False))
        self.stack.enter_context(patch.object(watch, "seat_closed_by_owner", return_value=False))
        self.stack.enter_context(patch.object(handback, "record_result", lambda *args, **kwargs: None))
        config.ensure_dirs()
        self.logs = []
        # the host's own clock: reap reads it directly, so the pass and the reap that
        # follows it in the same tick have to be measuring the same minutes
        self.now = time.time()

    def receipt(self, name, **extra):
        directory = config.RUNS / name
        directory.mkdir()
        (directory / "log.txt").touch()
        work = config.WORK / name
        work.mkdir()
        state = {"run_id": name, "title": name, "state": "running", "pid": 2 ** 30,
                 "started_at": self.now - 100, "launched_session": "seat",
                 "executor": "opus", "reviewer": "astra", "rounds": 3,
                 "round_summaries": [], "step": "executor", "worktree": str(work),
                 "scratch": True, "base": None, **extra}
        record.save_state(directory, state)
        return directory

    def calls(self):
        path = self.root / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def tick(self, now=None):
        """One whole tick in its own order: the dead-loop pass, then the reap it ends with.

        The reap is where a dead pid becomes an interruption and a card, so a decision the
        pass made only in its own head would be undone here, in the same tick that made it.
        """
        watch.resume_dead_loops(dry_run=False, log=self.logs.append,
                                now=self.now if now is None else now)
        for directory in record.run_dirs():
            state = record.read_state(directory)
            if state:
                run.reap(directory, state)

    def loop(self, name, cmds=("true",), *, handed=False):
        directory = config.RUNS / name
        state = record.read_state(directory)
        work = Path(state["worktree"])
        lp = run.Loop(config.load(), directory, state, {}, self.logs.append, work,
                      "task body", list(cmds), "context line", handed=handed)
        lp.rnd = 1
        return lp

    def test_tick_resumes_a_dead_running_loop_and_the_session_stays_working(self):
        directory = self.receipt("20260922-1300-dead")
        self.tick()
        state = record.read_state(directory)
        self.assertNotIn("interrupted_at", state, "a record about to run again is not interrupted")
        self.assertNotIn("interruption_reason", state)
        self.assertEqual(self.resumed, [directory.name])
        self.assertEqual(state["state"], "running")
        self.assertFalse(state.get("recovery_pending"))
        self.assertIn("loop process", state["deaths"][0]["reason"])
        self.assertEqual(state["deaths"][0]["resumed_at"], self.now)
        self.assertTrue(any(
            line.startswith(f"resumed {directory.name}: loop died (") and
            "continuing executor of round 1" in line for line in self.logs))
        self.assertEqual(self.cards, [])
        word = watch.session_state(
            "seat", session={"name": "seat"}, records=[(directory, state)], live={},
            harness="claude", auth_out={}, gh_out={}, token_out={}, previous={})
        self.assertEqual(word["word"], "working")

    def test_a_terminal_following_the_run_does_not_keep_the_tick_from_its_dead_loop(self):
        directory = self.receipt("20261001-0300-fix-api")
        # the follower, re-executed into the run's own version as `versions.dispatch` does
        ak = self.root / "versions" / "abc123" / "bin" / "ak"
        ak.parent.mkdir(parents=True)
        ak.write_text("import sys\nsys.stdin.read()\n")
        follower = subprocess.Popen([sys.executable, str(ak), "run", "resume", directory.name],
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        self.addCleanup(follower.wait)
        self.addCleanup(follower.stdin.close)
        while directory.name not in Path(f"/proc/{follower.pid}/cmdline").read_text():
            pass
        watch.resume_dead_loops(dry_run=False, log=self.logs.append, now=self.now)
        self.assertEqual(self.resumed, [directory.name])

    def test_launch_grace_and_an_ordered_resume_are_left_alone(self):
        grace = self.receipt("20260922-1301-grace", state="queued", launch_pending=True,
                             queued_at=self.now, process_identity=None)
        ordered = self.receipt("20260922-1301-ordered", stall_resume_at=self.now)
        watch.resume_dead_loops(dry_run=False, log=self.logs.append, now=self.now)
        self.assertEqual(self.resumed, [])
        self.assertEqual(record.read_state(grace)["state"], "queued")
        self.assertNotIn("deaths", record.read_state(ordered))
        self.assertEqual(self.cards, [])

    def died_again(self, directory, pid):
        """The resume ran and then died: the child had adopted the record, so it reads
        running, the order stamp is gone and the pid on it is the one that has just exited."""
        state = record.read_state(directory)
        state.pop("stall_resume_at", None)
        state.update(state="running", pid=pid)
        record.save_state(directory, state)

    def test_backoff_waits_and_a_third_death_parks_with_one_notice(self):
        directory = self.receipt("20260922-1302-backoff")
        self.tick()
        self.assertEqual(self.resumed, [directory.name])
        self.died_again(directory, 2 ** 30 - 1)
        self.tick(self.now + 60)
        self.assertEqual(self.resumed, [directory.name], "a second death inside 10 min waits")
        waiting = record.read_state(directory)
        self.assertEqual(len(waiting["deaths"]), 2)
        # The whole tick holds the wait, reap included: no interruption, no card, and the
        # seat goes on reading `working` for the ten minutes.
        self.assertEqual(waiting["state"], "running")
        self.assertNotIn("interrupted_at", waiting)
        self.assertFalse(waiting.get("recovery_pending"))
        self.assertEqual(self.cards, [])
        word = watch.session_state(
            "seat", session={"name": "seat"}, records=[(directory, waiting)], live={},
            harness="claude", auth_out={}, gh_out={}, token_out={}, previous={})
        self.assertEqual(word["word"], "working")
        self.assertTrue(any("next try after 10 min" in line for line in self.logs))
        self.tick(self.now + 700)
        self.assertEqual(len(self.resumed), 2, "the next try comes after the backoff")
        self.assertNotIn("resume_after", record.read_state(directory))
        self.died_again(directory, 2 ** 30 - 2)
        before = len(self.cards)
        self.tick(self.now + 760)
        parked = record.read_state(directory)
        self.assertEqual(parked["state"], "interrupted")
        self.assertTrue(parked["deaths"][-1]["parked"])
        self.assertEqual(len(self.resumed), 2, "a parked run is not launched")
        self.assertEqual(len(self.cards), before + 1)
        self.tick(self.now + 800)
        self.assertEqual(len(self.cards), before + 1, "the notice is once")

    def test_a_menu_look_before_the_tick_does_not_spend_the_recovery_card(self):
        directory = self.receipt("20260922-1302-look")
        run.reap(directory, record.read_state(directory))
        self.assertEqual(self.cards, [], "a death the tick answers is nobody's news")
        self.assertFalse(record.read_state(directory).get("recovery_notified"))
        # the reap records the death it noticed, which is how the next tick knows this
        # interruption is a loop to carry on and not one a person was handed
        self.assertEqual(len(record.read_state(directory)["deaths"]), 1)
        self.tick()
        state = record.read_state(directory)
        self.assertEqual(self.resumed, [directory.name])
        self.assertEqual(state["state"], "running")
        self.assertNotIn("interrupted_at", state)
        self.assertEqual(self.cards, [])

    def test_a_background_resume_starts_a_loop_no_earlier_backoff_holds(self):
        # The tick holds a second death for its ten minutes when a seat resumes the run in the
        # background, and the child dies before it adopts the record: the third death in the
        # hour, which parks at once.
        directory = self.receipt("20260922-1302-background", resume_after=self.now + 300, deaths=[
            {"at": self.now - 900, "pid": 2 ** 30 - 1, "resumed_at": self.now - 900},
            {"at": self.now - 300, "pid": 2 ** 30}])
        child = {"boot": watch.boot_id(), "ticks": 1, "started_at": self.now}   # the host stays up
        with patch.object(record, "process_owner",
                          side_effect=lambda pid=None: {"pid": pid, "process_identity": child}), \
                patch.object(run, "run_placement", return_value=("acme", None, {})), \
                patch.object(run.orch, "start_in_slice", return_value=2 ** 30 + 1), \
                patch.object(run, "update_scope_line"), redirect_stdout(io.StringIO()):
            run.spawn_bg(directory, ["resume", directory.name])
        state = record.read_state(directory)
        self.assertEqual(state["pid"], 2 ** 30 + 1)
        self.assertNotIn("resume_after", state)
        self.assertEqual((watch.dead_loop(state, directory, self.now) or [None])[0], "park")

    def test_a_restart_ends_a_loop_once_so_one_no_resume_takes_over_is_parked(self):
        # A restart of the host ended the loop, and no resume the tick orders after it ever takes
        # the record over: each later ending is that loop's again, under this boot, a death like
        # any other, so the third parks the run rather than resuming it without end.
        directory = self.receipt("20261110-2017-restarted", process_identity={
            "boot": "acme-boot-1", "ticks": 1, "started_at": self.now - 100})
        with patch.object(host, "boot_id", return_value="acme-boot-2"):
            for step in range(5):   # each a tick after the last one's ordered resume gave up
                watch.resume_dead_loops(dry_run=False, log=self.logs.append,
                                        now=self.now + step * handback.STALL_RESUME_GRACE * 1.2)
        deaths = record.read_state(directory)["deaths"]
        self.assertEqual([(death.get("restart"), death.get("parked")) for death in deaths],
                         [(True, None), (None, None), (None, None), (None, True)])
        self.assertEqual(len(self.resumed), 3)
        self.assertEqual(len(self.cards), 1)

    def test_a_scope_the_memory_cap_ended_is_not_resumed(self):
        directory = self.receipt("20260922-1313-capped", memory_cap_mb=4096,
                                 scope="agentkit-test-cap-resume")
        # The manager is never asked here, and the scope named above is never started:
        # what this pins is that the pass asks at all, and leaves the `fail` reap
        # concludes to reap rather than carrying a leak on.
        with patch.object(handback, "memory_cap_reason", return_value="killed: memory cap 4 GB"):
            watch.resume_dead_loops(dry_run=False, log=self.logs.append, now=self.now)
        self.assertEqual(self.resumed, [])
        self.assertNotIn("deaths", record.read_state(directory))
        self.assertEqual(self.cards, [])

    def test_stopped_run_and_a_missing_worktree_are_not_resumed(self):
        stopped = self.receipt("20260922-1303-stopped", state="stopped")
        missing = self.receipt("20260922-1303-gone", worktree=str(self.root / "no-such-tree"))
        # nothing to continue into, and an interruption nobody recorded a death on: both
        # stay a person's, exactly as they were before a tick resumed anything
        unstarted = self.receipt("20260922-1303-unstarted", worktree=None)
        older = self.receipt("20260922-1303-older", state="interrupted")
        watch.resume_dead_loops(dry_run=False, log=self.logs.append, now=self.now)
        self.assertEqual(self.resumed, [])
        self.assertEqual(record.read_state(stopped)["state"], "stopped")
        self.assertTrue(any("worktree" in line and "explicit resume" in line for line in self.logs))
        self.assertTrue(record.read_state(missing).get("dead_worktree_warned"))
        self.assertNotIn("deaths", record.read_state(unstarted))
        self.assertEqual(record.read_state(older)["state"], "interrupted")
        self.assertNotIn("deaths", record.read_state(older))
        self.assertEqual(self.cards, [])

    def test_a_worktree_cleanup_takes_before_the_lock_is_not_resumed(self):
        directory = self.receipt("20260922-1304-cleaned")
        work = Path(record.read_state(directory)["worktree"])
        enter = record.record

        def after_cleanup(run_dir):
            if work.exists():
                work.rmdir()
            return enter(run_dir)

        with patch.object(record, "record", after_cleanup):
            self.tick()
        self.tick(now=self.now + 180)
        self.assertEqual(self.resumed, [])
        self.assertNotIn("deaths", record.read_state(directory))
        self.assertTrue(record.read_state(directory).get("dead_worktree_warned"))
        warned = [line for line in self.logs if "explicit resume" in line]
        self.assertEqual(len(warned), 1, self.logs)

    def test_executor_turn_resumes_its_session_into_the_next_attempt(self):
        directory = self.receipt("20260922-1304-executor")
        out = directory / "round-1" / "executor"
        out.mkdir(parents=True)
        (out / "session_id").write_text("sess-executor")
        lp = self.loop(directory.name)
        summary = run.execute(lp, "executor", "original task text", "executor")
        recorded = self.calls()
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["sid"], "sess-executor")
        self.assertIn("Your process was ended by the host at", recorded[0]["prompt"])
        self.assertIn("do not start over.", recorded[0]["prompt"])
        self.assertEqual(recorded[0]["out"], "executor-attempt2")
        self.assertIn("continued", summary)
        self.assertTrue((directory / "round-1" / "executor-attempt2" / "final.md").is_file())
        self.assertFalse(record.read_state(directory)["resume_notice"]["restarted"])

    def test_execute_clears_and_saves_the_last_unwritten_mark_before_the_harness_runs(self):
        directory = self.receipt(
            "20260922-1316-unwritten",
            executor="opus",
            executor_history=[
                {"from": "fable", "to": "astra", "reason": "dry",
                 "model": "fable", "rounds": [1], "why": "ran dry", "unwritten": True},
                {"from": "astra", "to": "opus", "reason": "dry",
                 "model": "astra", "rounds": [1], "why": "ran dry", "unwritten": True},
            ],
        )
        seen = []
        real = turns.call_retrying

        def capture(*args, **kwargs):
            seen.append(record.read_state(directory)["executor_history"])
            return real(*args, **kwargs)

        with patch.object(turns, "call_retrying", side_effect=capture):
            roundloop.execute(self.loop(directory.name), "executor", "original task text", "executor")
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][0].get("unwritten"))
        self.assertNotIn("unwritten", seen[0][-1])
        saved = record.read_state(directory)["executor_history"]
        self.assertTrue(saved[0].get("unwritten"))
        self.assertNotIn("unwritten", saved[-1])

    def test_a_handed_resume_starts_a_fresh_conversation_on_an_open_turn(self):
        for handed in (True, False):
            with self.subTest(handed=handed):
                (self.root / "calls.jsonl").unlink(missing_ok=True)
                directory = self.receipt(f"20260922-1304-handed-{int(handed)}",
                                         exec_session="sess-executor")
                out = directory / "round-1" / "executor"
                out.mkdir(parents=True)
                (out / "session_id").write_text("sess-executor")
                run.execute(self.loop(directory.name, handed=handed),
                            "executor", "original task text", "executor")
                [call] = self.calls()
                if handed:
                    self.assertEqual(call["sid"], "")
                    self.assertIn("original task text", call["prompt"])
                    self.assertNotIn("do not start over.", call["prompt"])
                    self.assertTrue(record.read_state(directory)["resume_notice"]["restarted"])
                    self.assertEqual(record.read_state(directory)["exec_session"], "fresh-session")
                else:
                    self.assertEqual(call["sid"], "sess-executor")
                    self.assertIn("do not start over.", call["prompt"])
                    self.assertFalse(record.read_state(directory)["resume_notice"]["restarted"])

    def test_a_resume_that_exits_with_no_output_starts_a_fresh_conversation(self):
        os.environ["RESUME_DIE"] = "dead-sid"
        directory = self.receipt("20260922-1305-dead-session", exec_session="dead-sid")
        out = directory / "round-1" / "executor"
        out.mkdir(parents=True)
        (out / "session_id").write_text("dead-sid")
        lp = self.loop(directory.name)
        run.execute(lp, "executor", "original task text", "executor")
        recorded = self.calls()
        self.assertEqual([call["sid"] for call in recorded], ["dead-sid", ""])
        self.assertEqual(record.read_state(directory)["exec_session"], "fresh-session")
        self.assertTrue(any(line == "resume of dead-sid failed; fresh conversation"
                            for line in self.logs))
        self.assertTrue(record.read_state(directory)["resume_notice"]["restarted"])
        self.assertIn("original task text", recorded[1]["prompt"])

    def resume_saying(self, name, *says, session="gone", **receipt):
        """The executor's turn on `session`, the harness saying each of `says` in turn; each
        call's conversation and the waits between them."""
        directory = self.receipt(name, exec_session=session, **receipt)
        out = directory / "round-1" / "executor"
        out.mkdir(parents=True)
        if session:
            (out / "session_id").write_text(session)
        (self.root / "calls.jsonl").unlink(missing_ok=True)
        waits = []
        with patch.dict(os.environ, {"RESUME_SAYS": json.dumps(says)}), patch.object(
                turns, "transient_wait", lambda _out, delay: waits.append(delay)):
            run.execute(self.loop(name), "executor", "original task text", "executor")
        return self.calls(), waits

    def test_a_resume_of_a_conversation_held_nowhere_starts_afresh_whatever_it_streamed(self):
        closing = json.dumps({"type": "result", "is_error": True, "num_turns": 0, "result": LOST})
        for n, said in enumerate(({"events.jsonl": '{"type": "result", "num_turns": 0}\n',
                                   "stderr.log": LOST},
                                  {"final.md": LOST},
                                  {"events.jsonl": closing + "\n"})):
            with self.subTest(said=said):
                calls, waits = self.resume_saying(f"20260922-1311-lost-{n}", said)
                self.assertEqual([call["sid"] for call in calls], ["gone", ""])
                self.assertEqual(waits, [])
                self.assertIn("original task text", calls[1]["prompt"])

    def test_those_words_on_a_retry_of_the_resume_still_start_afresh(self):
        calls, waits = self.resume_saying(
            "20260922-1312-lost-retry",
            {"stderr.log": "API Error: 500", "final.md": "API Error: 500"}, {"stderr.log": LOST})
        self.assertEqual([call["sid"] for call in calls], ["gone", "gone", ""])
        self.assertEqual(len(waits), 1)
        self.assertIn("original task text", calls[2]["prompt"])

    def test_a_codex_thread_never_written_is_left_for_a_fresh_conversation(self):
        # `thread.started` comes before the rollout is written: a turn dying in between leaves
        # an id whose resume can never open it
        said = ("Error: thread/resume: thread/resume failed: no rollout found for thread id "
                "01a2988a (code -32600)")
        self.assertTrue(harness.load("codex").lost(said))
        calls, waits = self.resume_saying(
            "20260922-1315-rollout", {"events.jsonl": json.dumps(
                {"type": "thread.started", "thread_id": "01a2988a"}) + "\n"},
            {"stderr.log": said}, session=None, executor="astra")
        self.assertEqual([call["sid"] for call in calls], ["", "01a2988a", ""])
        self.assertEqual(waits, [60])
        self.assertEqual(calls[2]["prompt"], calls[0]["prompt"])

    def test_a_resumed_answer_with_background_tasks_is_over(self):
        background = {"events.jsonl": json.dumps({"type": "system", "tasks": [{"id": "acme"}],
                                                  "subtype": "background_tasks_changed"}) + "\n",
                      "final.md": "## Summary\nstill running\n", "exit": 0}
        calls, waits = self.resume_saying("20260922-1314-answered", background)
        self.assertEqual([call["sid"] for call in calls], ["gone"])
        self.assertEqual(waits, [])

    def test_an_answer_quoting_those_words_keeps_its_conversation(self):
        calls, waits = self.resume_saying(
            "20260922-1313-lost-quoted", {"final.md": LOST, "stderr.log": LOST, "exit": 0})
        self.assertEqual({call["sid"] for call in calls}, {"gone"})
        self.assertEqual(waits, [])

    def test_reviewer_resume_counts_its_verdict_for_the_round(self):
        os.environ["RESUME_FINAL"] = "VERDICT: PASS\n## Findings\n- none\n"
        directory = self.receipt("20260922-1306-reviewer", step="reviewer", rounds=1)
        out = directory / "round-1" / "reviewer"
        out.mkdir(parents=True)
        (out / "session_id").write_text("sess-reviewer")
        (directory / "round-1" / "donewhen.log").write_text("$ true\n[exit 0]\n")
        (directory / "round-1" / "executor").mkdir()
        (directory / "round-1" / "executor" / "final.md").write_text("## Summary\ndone\n")
        smoke(directory / "round-1" / "executor", self.root)
        lp = self.loop(directory.name)
        lp.rnd = 0
        run.rounds(lp)
        recorded = self.calls()
        self.assertTrue(recorded)
        self.assertTrue(all(call["prompt"].startswith("You are the reviewer") for call in recorded))
        self.assertEqual(recorded[0]["sid"], "sess-reviewer")
        self.assertIn("do not start over.", recorded[0]["prompt"])
        self.assertEqual(recorded[0]["out"], "reviewer-attempt2")
        state = record.read_state(directory)
        self.assertEqual(state["round_summaries"][-1]["verdict"], "PASS")
        self.assertEqual(state["verdict"], "PASS")

    def test_a_dead_fixer_session_starts_a_fresh_conversation(self):
        os.environ["RESUME_DIE"] = "sess-fixer"
        directory = self.receipt("20260922-1308-fixer", step="fixer")
        out = directory / "round-1" / "fixer"
        out.mkdir(parents=True)
        (out / "session_id").write_text("sess-fixer")
        lp = self.loop(directory.name)
        run.execute(lp, "fixer", "fix the done-when failure", "fixer")
        recorded = self.calls()
        self.assertEqual([call["sid"] for call in recorded], ["sess-fixer", ""])
        self.assertEqual(recorded[0]["out"], "fixer-attempt2")
        self.assertIn("fix the done-when failure", recorded[1]["prompt"])
        self.assertTrue(any(line == "resume of sess-fixer failed; fresh conversation"
                            for line in self.logs))
        self.assertTrue(record.read_state(directory)["resume_notice"]["restarted"])

    def test_a_dead_reviewer_session_judges_the_round_from_a_fresh_conversation(self):
        os.environ["RESUME_DIE"] = "sess-reviewer"
        os.environ["RESUME_FINAL"] = "VERDICT: PASS\n## Findings\n- none\n"
        directory = self.receipt("20260922-1309-dead-review", step="reviewer", rounds=1)
        out = directory / "round-1" / "reviewer"
        out.mkdir(parents=True)
        (out / "session_id").write_text("sess-reviewer")
        (directory / "round-1" / "donewhen.log").write_text("$ true\n[exit 0]\n")
        (directory / "round-1" / "executor").mkdir()
        (directory / "round-1" / "executor" / "final.md").write_text("## Summary\ndone\n")
        smoke(directory / "round-1" / "executor", self.root)
        lp = self.loop(directory.name)
        lp.rnd = 0
        run.rounds(lp)
        recorded = self.calls()
        self.assertEqual([call["sid"] for call in recorded], ["sess-reviewer", ""])
        self.assertIn("do not start over.", recorded[0]["prompt"])
        self.assertIn("task body", recorded[1]["prompt"])
        self.assertNotIn("do not start over.", recorded[1]["prompt"])
        self.assertTrue(any(line == "resume of sess-reviewer failed; fresh conversation"
                            for line in self.logs))
        state = record.read_state(directory)
        self.assertEqual(state["round_summaries"][-1]["verdict"], "PASS")
        self.assertTrue(state["resume_notice"]["restarted"])

    def test_a_review_that_fell_back_is_continued_in_its_own_directory(self):
        os.environ["RESUME_FINAL"] = "VERDICT: PASS\n## Findings\n- none\n"
        directory = self.receipt("20260922-1310-fallback", step="reviewer", rounds=1)
        rd = directory / "round-1"
        (rd / "executor").mkdir(parents=True)
        (rd / "executor" / "final.md").write_text("## Summary\ndone\n")
        smoke(rd / "executor", self.root)
        (rd / "donewhen.log").write_text("$ true\n[exit 0]\n")
        (rd / "reviewer").mkdir()
        # the first reviewer died without a verdict, so the round fell back to `astra`
        (rd / "reviewer" / "final.md").write_text("no verdict here\n")
        (rd / "reviewer-astra").mkdir()
        (rd / "reviewer-astra" / "session_id").write_text("sess-fallback")
        lp = self.loop(directory.name)
        lp.rnd = 0
        run.rounds(lp)
        recorded = self.calls()
        self.assertEqual(recorded[0]["sid"], "sess-fallback")
        self.assertEqual(recorded[0]["out"], "reviewer-astra-attempt2")
        self.assertIn("do not start over.", recorded[0]["prompt"])
        self.assertEqual(record.read_state(directory)["round_summaries"][-1]["verdict"], "PASS")

    def test_a_finished_fallback_supersedes_an_earlier_unanswered_review(self):
        directory = self.receipt("20260922-1315-finished-fallback", step="reviewer")
        rd = directory / "round-1"
        for name, answered, at in (("reviewer", False, 1), ("reviewer-astra", True, 2)):
            out = rd / name
            out.mkdir(parents=True)
            (out / "session_id").write_text(name)
            if answered:
                (out / "final.md").write_text("VERDICT: PASS")
            os.utime(out, (at, at))
        self.assertEqual(turns.open_review(rd), ("reviewer-astra", None, None))

    def test_a_slot_wait_resumes_with_its_original_queued_at(self):
        waited_since = self.now - 3600
        directory = self.receipt("20260922-1311-slot", state="queued", slot_waiting=True,
                                 queued_at=waited_since, step=None)
        self.tick()
        state = record.read_state(directory)
        self.assertEqual(self.resumed, [directory.name])
        self.assertEqual(state["state"], "queued")
        self.assertEqual(state["queued_at"], waited_since, "it keeps its place in the queue")
        self.assertEqual(self.cards, [])
        clock = time.strftime("%H:%M", time.localtime(self.now))
        self.assertEqual(status.resume_age(state, self.now + 5),
                         f"resumed {clock} · continued the slot wait")

    def test_a_done_when_gate_cut_off_runs_again_without_another_executor_turn(self):
        os.environ["RESUME_FINAL"] = "VERDICT: PASS\n## Findings\n- none\n"
        directory = self.receipt("20260922-1312-donewhen", step="done-when", rounds=1)
        answer = directory / "round-1" / "executor"
        answer.mkdir(parents=True)
        (answer / "final.md").write_text("## Summary\ndone\n")
        smoke(answer, self.root)
        self.assertEqual(roundloop.continuation(self.loop(directory.name)), "done-when")
        self.assertIsNone(roundloop.settled_gate(self.loop(directory.name)),
                          "a gate with no settled record runs again")
        lp = self.loop(directory.name)
        lp.rnd = 0
        gates = []
        # The gate's own commands are a real process tree, which no test here starts: what
        # a cut-off gate has to do is re-enter it rather than spend another executor turn.
        with patch.object(roundloop, "verify_work", side_effect=lambda lp, cmds=None:
                          gates.append(lp.rnd) or (True, "$ true\n[exit 0]\n")):
            run.rounds(lp)
        self.assertEqual(gates, [1])
        self.assertEqual([call["out"] for call in self.calls()], ["reviewer"],
                         "the worker already answered; only the gate and the review are left")
        self.assertTrue(any("continuing done-when" in line for line in self.logs))

    def test_each_adapter_spells_the_resume_its_harness_takes(self):
        binaries = self.root / "bin"
        binaries.mkdir()
        for harness in ("claude", "codex", "muse"):
            fake = binaries / harness
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >>"$ARGS"\nexit 0\n')
            fake.chmod(0o755)
        prompt = self.root / "prompt.md"
        prompt.write_text("continue this turn\n")
        for harness, spelling in (("claude", "-p --resume sess-1"),
                                  ("codex", "exec resume sess-1"),
                                  ("muse", "--session-id sess-1")):
            argv = self.root / f"{harness}.argv"
            subprocess.run(["bash", str(REPO / "adapters" / f"{harness}.sh"), "run", "model",
                            "low", str(self.root), str(prompt),
                            str(self.root / f"{harness}-out"), "sess-1"],
                           env={**os.environ, "PATH": f"{binaries}:{os.environ['PATH']}",
                                "ARGS": str(argv)}, check=False, timeout=120)
            self.assertIn(spelling, " ".join(argv.read_text().split()), harness)

    def test_status_shows_the_resumed_line_and_lists_deaths(self):
        directory = self.receipt("20260922-1307-status", **record.process_owner())
        state = record.read_state(directory)
        state["resume_notice"] = {"at": self.now, "role": "executor", "restarted": False}
        state["deaths"] = [{"at": self.now, "pid": 111,
                            "reason": "loop process 111 gone, noticed 2026-09-22 13:05:00"}]
        record.save_state(directory, state)
        out = io.StringIO()
        with patch.object(time, "time", return_value=self.now + 10), redirect_stdout(out):
            self.assertEqual(status.cmd_status([directory.name]), 0)
        text = out.getvalue()
        self.assertIn("resumed ", text)
        self.assertIn("continued the executor's turn", text)
        self.assertIn("loop process 111 gone", text)
        shown = io.StringIO()
        with patch.object(time, "time", return_value=self.now + 10), redirect_stdout(shown):
            self.assertEqual(run.main(["show", directory.name]), 0)
        self.assertIn("loop process 111 gone", shown.getvalue())
        # a gate is a step the loop continues, not a turn a model is in the middle of
        state["resume_notice"] = {"at": self.now, "role": "done-when", "restarted": False}
        self.assertTrue(status.resume_age(state, self.now + 10).endswith("continued the done-when"))


if __name__ == "__main__":
    unittest.main()
