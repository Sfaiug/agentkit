"""Every working seat draws its tasks bar -- renamed, or without a plan -- and never `N running`.

The menu row and the seat's own status bar both read `menu.seat_progress`: the plan under the
seat's name or any name its rename pointers lead from, the newest written winning, else the
tasks of its unfinished jobs, else nothing at all. Offline: a temporary HOME, fake plans, jobs,
run records and rename pointers, `orch.tmux_out` patched; no tmux seat is ever started.
"""

import json
import os
import pickle
import re
import subprocess
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import activity, config, host, menu, orch, run, statusbar, terminal, transitions, turns, update, watch
from agentkit.guard import commands  # noqa: E402
from agentkit import gate, gitcall, record, status

NOW = 1_800_000_000
DAY = 86400
WAIT = {"reason": "spent", "since": NOW - 10, "until": NOW + 60, "continue": False}


class SeatBar(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.options = {}
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              return_value=("claude", "anthropic")))
        self.stack.enter_context(patch.object(watch, "pane_text", return_value="$ "))
        self.stack.enter_context(patch.object(menu.time, "time", return_value=NOW))

    def tmux(self, *args, **kwargs):
        for command in commands(args):
            if command[0] == "set-option" and "-u" not in command:
                self.options[command[command.index("-t") + 2]] = command[-1]
        return 0, ""

    def seat(self, name, was=None):
        """A seat by that name; `was` is the name it had before `ak orch rename`."""
        config.save_session(self.cfg, was or name, "fable", ["opus"],
                            {"repo": self.repo, "cwd": self.repo})
        if was:
            config.rename_session(was, name)
        seat = {"name": name, "repo": self.repo, "path": self.repo, "created": NOW - 5 * DAY,
                "attached": False, "exited": False, "legacy": False, "resumable": False}
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[seat]))
        return seat

    def going(self, run_id, owner, **changes):
        """A run the seat launched, still going: what keeps a seat working."""
        directory = config.RUNS / run_id
        directory.mkdir(parents=True)
        record.save_state(directory, {"run_id": run_id, "title": f"Task {run_id}", "state": "running",
                                   "verdict": None, "launched_session": owner, "reported": False,
                                   "repo": self.repo, "executor": "opus", "reviewer": "astra",
                                   "rounds": 2, "round_summaries": [], "finished_at": None,
                                   "started_at": NOW - 600, **changes})
        return directory

    def plan(self, name, done, total, at=None):
        path = config.plan_path(name)
        path.write_text("".join(["- [x] done\n"] * done + ["- [ ] todo\n"] * (total - done)))
        if at is not None:
            os.utime(path, (at, at))

    def job(self, job_id, seat, states, finished_at=None):
        directory = config.HOME / "jobs" / job_id
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps(
            {"job_id": job_id, "seat": seat, "started_at": NOW - DAY, "finished_at": finished_at,
             "tasks": [{"name": f"task-{n}.md", "state": state} for n, state in enumerate(states)]}))

    def drawn(self, seat):
        """(word, what the row says after it, the whole row, the status bar's line one as it reads)."""
        info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
        watch.announce_state(seat, cfg=self.cfg)
        row = "\n".join(terminal.plain(line) for line in menu.v5o_seat_blocks([info], 100)[0])
        last = row.partition(terminal.state_text(info["count"]) + " ")[2]
        return info["word"], last, row, re.sub(r"#\[[^\]]*\]", "", self.options[statusbar.TOP])

    def reading(self, seat, **facts):
        """The word announced on those facts, and which run readings deciding it made itself."""
        with ExitStack() as stack:
            spies = {name: stack.enter_context(patch.object(module, name, wraps=getattr(module, name)))
                     for module, name in ((record, "seat_runs"), (watch, "own_runs"),
                                          (transitions, "supersession_index"))}
            word = watch.announce_state(seat, cfg=self.cfg, **facts)["word"]
        return word, {name for name, spy in spies.items() if spy.called}

    def assertTask(self, state, pair, reason, since=None, now=NOW):
        tasks = menu.own_tasks([(config.RUNS / "acme", state)], now)
        task, = pickle.loads(pickle.dumps(tasks))
        stage, moving = task
        self.assertEqual(task, pair)
        self.assertEqual((stage, moving, task.run), (*pair, "acme"))
        age = terminal.format_age(now - since) if since is not None else None
        self.assertEqual((task.reason, task.since, task.age), (reason, since, age))

    def test_only_the_same_review_can_continue_across_admission(self):
        owner = record.process_owner()
        owner["process_identity"]["started_at"] = NOW - 5000
        retry = dict(reason="retry", pid=owner["pid"], since=NOW - 3800, until=NOW - 200)
        state = dict(state="queued", run_id="acme", step="reviewer", step_at=NOW - 4000,
                     slot_started_at=NOW - 4200, slot_waiting=False, transient_wait=retry, **owner)
        self.assertTask(state, (1, "waiting"), "model retry", NOW - 3800, NOW - 300)
        state.update(slot_waiting=True, queued_at=NOW - 200)
        self.assertTask(state, (1, "waiting"), "waiting for a slot", NOW - 200)
        note = "waiting for memory · 4 G free, needs 5 G"
        held = dict(state, slot_wait_kind="memory", slot_wait_reason=note)
        self.assertTask(held, (1, "waiting"), "waiting for memory")
        for changes in (dict(resume_from="error", transient_wait=None), dict(resume_from="queued"),
                        dict(transient_wait=dict(retry, pid=owner["pid"] + 1)),
                        dict(slot_wait_reason="waiting for memory · ")):
            with self.subTest(changes=changes):
                self.assertTask(dict(held, **changes), (1, "waiting"), "waiting for a slot", NOW - 200)
        self.assertEqual(status._activity(config.RUNS / "acme", held), ("waiting", note))
        bar = statusbar.whys({"tasks": menu.own_tasks([("acme", held)])})[0]
        self.assertTrue(re.sub(r"#\[[^\]]*\]", "", bar).endswith("waiting for memory"))
        state.update(state="running", slot_waiting=False, slot_started_at=NOW - 80)
        with patch.object(host, "frozen_cgroup", return_value=None):
            self.assertTask(state, (1, "moving"), "reviewing", NOW - 80)
            for old in (None, dict(retry, pid=owner["pid"] + 1), dict(retry, since=[])):
                self.assertTask(dict(state, transient_wait=old), (1, "moving"), "preparing", NOW - 80)
            state["process_identity"]["started_at"] = NOW - 100
            child = dict(state="running", run_depth=1, slot_started_at=NOW - 105, **owner)
            self.assertTask(child, (0, "moving"), "preparing", NOW - 105)
            self.assertTask(state, (1, "moving"), "preparing", NOW - 80)
            self.assertTask(dict(state, gate_turn=retry), (1, "waiting"), "waiting")
            self.assertTask(dict(state, transient_wait=dict(retry, until=NOW + 20)),
                            (1, "waiting"), "waiting")
            state.update(step_at=NOW - 20)
            self.assertTask(state, (1, "moving"), "reviewing", NOW - 20)

    def test_a_completed_same_step_wait_dates_renewed_work_from_its_end(self):
        owner = record.process_owner()
        owner["process_identity"]["started_at"] = NOW - 900
        state = dict(state="running", run_id="acme", step="reviewer", slot_started_at=NOW - 800,
                     step_at=NOW - 500, **owner)
        wait = dict(pid=owner["pid"], reason="retry", since=NOW - 320, until=NOW - 20)
        with patch.object(host, "frozen_cgroup", return_value=None):
            # Ongoing backoff stays waiting; the second it ends, renewed work dates from its end.
            self.assertTask(dict(state, transient_wait=wait),
                            (1, "waiting"), "waiting to retry", NOW - 320, NOW - 21)
            for at in (NOW - 20, NOW):
                task = dict(state, transient_wait=wait)
                self.assertTask(task, (1, "moving"), "reviewing", NOW - 20, at)
                self.assertEqual(status._activity("acme", task, now=at), ("working", "reviewing <1m"))
            bar = statusbar.whys({"tasks": menu.own_tasks([("acme", dict(state, transient_wait=wait))], NOW)})[0]
            self.assertTrue(re.sub(r"#\[[^\]]*\]", "", bar).endswith("reviewing <1m"))
            disk = dict(state, transient_wait=dict(wait, reason="review space", since=NOW - 30))
            for review in (disk, dict(disk, queued_at=NOW - 200, slot_started_at=NOW - 80)):
                self.assertTask(review, (1, "waiting"), "waiting for disk", now=NOW - 21)
                self.assertEqual(status._activity("acme", review, now=NOW - 21), ("waiting", "waiting for disk"))
                self.assertTask(review, (1, "moving"), "reviewing", NOW - 20)
            reborn = dict(disk, process_identity=dict(owner["process_identity"], started_at=NOW - 25))
            self.assertTask(reborn, (1, "waiting"), "waiting", now=NOW - 21)
            # Also works without a slot receipt, and for other actual same-step sleeps (merge, fixer).
            ungated = {key: value for key, value in state.items() if key != "slot_started_at"}
            self.assertTask(dict(ungated, transient_wait=wait), (1, "moving"), "reviewing", NOW - 20)
            for reason in ("GitHub retry", "remote retry", "required checks", "GitHub mergeability"):
                merge = dict(state, step="merge", transient_wait=dict(wait, reason=reason))
                self.assertTask(merge, (2, "moving"), "merging", NOW - 20)
            fixer = dict(state, step="executor", own_pr=True, own_pr_wait="a" * 40,
                         transient_wait=dict(wait, reason="remote retry"))
            self.assertTask(fixer, (0, "moving"), "fixing", NOW - 20)
            # Stale, contradictory, damaged, other-pid or zero-length marks keep step_at.
            for bad in (
                None, [], "retry",
                dict(wait, since=NOW - 10), dict(wait, since=NOW - 20),
                dict(wait, since=0), dict(wait, since=-10),
                dict(wait, since=NOW - 700, until=NOW - 550),
                dict(wait, since=NOW - 700, until=NOW - 400),
                dict(wait, pid=owner["pid"] + 1), dict(wait, pid=None),
                dict(wait, since=[]), dict(wait, since=None), dict(wait, since=True),
                dict(wait, since=float("nan")), dict(wait, since=10 ** 400),
                dict(wait, until=None), dict(wait, until=True), dict(wait, until=float("nan")),
                dict(wait, reason=""), dict(wait, reason=" "), dict(wait, reason=None),
                dict(wait, reason=[]), dict(wait, reason={}),
                dict(wait, reason="retr\x00"), dict(wait, reason="\x00"), dict(wait, reason="unknown"),
                {k: v for k, v in wait.items() if k != "reason"},
            ):
                with self.subTest(bad=bad):
                    self.assertTask(dict(state, transient_wait=bad), (1, "moving"), "reviewing", NOW - 500)
            # Direct _working_step also ignores an ongoing wait or a boolean pid matching 1.
            self.assertEqual(menu._working_step(dict(state, transient_wait=dict(wait, until=NOW + 1)),
                                                NOW - 900, NOW), ("reviewing", NOW - 500))
            self.assertEqual(menu._working_step(dict(state, pid=1, transient_wait=dict(wait, pid=True)),
                                                NOW - 900, NOW), ("reviewing", NOW - 500))
            # Newer step, earlier attempt (newer birth), admission and preparation stay undisturbed.
            for step_at in (NOW - 100, NOW - 5):
                self.assertTask(dict(state, step_at=step_at, transient_wait=wait),
                                (1, "moving"), "reviewing", step_at)
            reborn = dict(state, process_identity={**owner["process_identity"], "started_at": NOW - 10},
                          transient_wait=wait)
            self.assertTask(reborn, (1, "moving"), "preparing", NOW - 800)
            self.assertTask(dict(reborn, step_at=NOW - 5), (1, "moving"), "reviewing", NOW - 5)
            self.assertTask(dict(state, slot_started_at=NOW - 10, transient_wait=wait),
                            (1, "moving"), "preparing", NOW - 10)
            self.assertTask(dict(state, slot_started_at=NOW - 10, queued_at=NOW - 20, transient_wait=wait),
                            (1, "moving"), "reviewing", NOW - 10)
            self.assertTask(dict(state, step=None, transient_wait=wait), (0, "moving"), "preparing", NOW - 800)
            self.assertTask(dict(ungated, step_at=None, transient_wait=wait), (1, "moving"), "reviewing")

    def assertSlot(self, state, reason, note, since=None):
        self.assertTask(state, (0, "waiting"), reason, since)
        self.assertEqual(status._activity("acme", state), ("waiting", note))

    @contextmanager
    def no_census(self):
        with ExitStack() as stack:
            reads = [stack.enter_context(patch.object(module, name, side_effect=AssertionError(name)))
                     for module, name in ((gate, "slot_counts"), (gate, "_slot_census"), (gate, "slot_order"),
                                          (update, "first_place"), (gitcall, "git"))]
            yield
            for read in reads:
                read.assert_not_called()

    def test_pause_exempt_workers_use_the_saved_position_without_ranking_peers(self):
        self.seat("fix-api")
        config.set_seat_paused("fix-api", True)
        base = dict(state="queued", run_id="acme", launched_session="fix-api", slot_waiting=True)
        exempt = (dict(first=True), dict(waiting_on={"fix": {}}), dict(waiting_on={"land": {}}),
                  dict(slot_started_at=NOW - DAY))
        slot = "waiting for a slot"
        disk = "waiting for disk · 2 G free, needs 5 G"

        def check(state, note, reason=slot, since=None):
            with patch.object(gate, "_read_queue", wraps=gate._read_queue) as read:
                self.assertEqual(gate.slot_note(state), note)
                self.assertSlot(state, reason, note + (" · <1m" if since else ""), since)
                self.assertEqual(read.call_count, 3)  # once each for the note, bar and status

        with self.no_census(), patch.object(gate, "_slot_sessions") as sessions:
            for queue, note in ((["peer"], slot), (["peer", "acme"], gate.slot_line(1)),
                                (["acme"], gate.slot_line(0))):
                gate._save_queue(0, queue, poller=queue[0], turns={})
                for extra in exempt:
                    with self.subTest(queue=queue, extra=extra):
                        state = dict(base, **extra)
                        check(state, note)
                        check(dict(state, slot_wait_kind="paused", slot_wait_reason=gate.slot_line(None)), note)
                        if queue[0] == "acme":
                            held = dict(state, slot_wait_kind="disk", slot_wait_reason=disk,
                                        slot_wait_since=NOW, slot_wait_at=NOW)
                            check(held, disk, "waiting for disk", NOW)
            priority = (False, True, True, "fix-api", "")
            gate._save_queue(0, ["peer", "acme"], turns={priority: (0, ["acme"])})
            check(base, gate.slot_line(1))
            sessions.assert_not_called()

    def test_only_a_retry_at_the_front_shows_its_resource_wait(self):
        seat = self.seat("fix-api")
        config.set_seat_paused("fix-api", True)
        state = dict(state="queued", run_id="acme", launched_session="fix-api", slot_waiting=True,
                     pid=42, transient_wait=dict(reason="retry", pid=42, since=NOW - 3800, until=NOW - 200),
                     queued_at=NOW - 200, slot_wait_kind="cpu",
                     slot_wait_reason="waiting for the runs' CPU · 3 cores waiting, 1 running")
        with self.no_census():
            for queue in (["acme"], ["first", "acme"]):
                gate._save_queue(1, queue, poller="acme")
                self.assertSlot(state, "paused", gate.slot_line(None))
        state["slot_started_at"] = NOW - 4000
        with self.no_census(), patch.object(gate, "_slot_sessions") as sessions:
            self.assertSlot(state, "waiting for a slot", gate.slot_line(1))
            gate._save_queue(1, ["acme"], poller="acme")
            self.assertSlot(state, "waiting for the runs' CPU", state["slot_wait_reason"])
            for bad in (None, [], 4, " ", "waiting for ???", gate.slot_line(0)):
                self.assertTask(dict(state, slot_wait_reason=bad), (0, "waiting"), "waiting for a slot", NOW - 200)
            sessions.assert_not_called()
        with patch.object(gate, "_queue_snapshot", side_effect=RuntimeError):
            self.assertTask(state, (0, "waiting"), "waiting for a slot")
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(gate, "_queue_snapshot", side_effect=stop), self.assertRaises(stop):
                statusbar.redress(seat, {"word": "working"}, mine=[("acme", state)])

    def test_legacy_refusal_survives_a_queue_older_than_the_waiter(self):
        self.seat("fix-api")
        memory = "waiting for memory · 1 G free, needs 3 G"
        steady = "waiting for steady readings · 8 G free, load 0"
        state = dict(state="queued", run_id="acme", slot_waiting=True, slot_wait_kind="memory",
                     slot_wait_reason=memory, queued_at=NOW - 100)
        named = dict(state, launched_session="fix-api")
        sentence = dict(named, slot_wait_reason=steady)
        del sentence["slot_wait_kind"]
        with self.no_census():
            for queue in (None, [], ["peer"]):
                if queue is not None:
                    with patch("time.time", return_value=NOW - 400):
                        gate._save_queue(0, queue)
                for receipt, label, note in ((state, "waiting for memory", memory),
                                             (named, "waiting for memory", memory),
                                             (sentence, "waiting for steady readings", steady)):
                    self.assertSlot(receipt, label, note)
                    self.assertEqual(gate.slot_note(receipt), note)
                for reader, error in (("followed_session", OSError), ("seat_paused_at", AttributeError)):
                    with patch.object(config, reader, side_effect=error):
                        self.assertSlot(named, "waiting for a slot", "waiting for a slot")
                        self.assertEqual(gate.slot_note(named), "waiting for a slot")
                        self.assertEqual(gate.slot_note(dict(named, first=True)), memory)
            config.set_seat_paused("fix-api", True)
            self.assertSlot(named, "paused", gate.slot_line(None))
            self.assertEqual(gate.slot_note(named), gate.slot_line(None))
            with patch.object(config, "followed_session", side_effect=OSError):
                self.assertSlot(named, "waiting for a slot", "waiting for a slot")
                self.assertEqual(gate.slot_note(named), "waiting for a slot")
            config.set_seat_paused("fix-api", False)
            self.assertSlot(sentence, "waiting for a slot", "waiting for a slot")
            self.assertEqual(gate.slot_note(sentence), "waiting for a slot")
            gate._save_queue(0, ["peer"])
            self.assertSlot(state, "waiting for a slot", "waiting for a slot")

    def test_slot_refusal_needs_a_matching_interval_and_cause(self):
        self.seat("fix-api")
        state = dict(state="queued", run_id="acme", launched_session="fix-api", slot_waiting=True,
                     queued_at=NOW - 500, slot_wait_kind="disk", slot_wait_since=NOW - 130,
                     slot_wait_at=NOW - 10, slot_wait_reason="waiting for disk · 2 G free, needs 5 G")
        with patch("time.time", return_value=NOW - 200):
            gate._save_queue(1, ["acme"], poller="acme")
        note = state["slot_wait_reason"]
        with self.no_census():
            for change in ({}, dict(slot_started_at=NOW - DAY, resume_from="error"),
                           dict(slot_started_at=NOW - DAY, pid=42, transient_wait=dict(reason="retry", pid=42))):
                self.assertSlot(dict(state, **change), "waiting for disk", note + " · 2m", NOW - 130)
            older = dict(state, slot_wait_since=NOW - 300)
            self.assertSlot(older, "waiting for disk", note)
            for change in (dict(slot_wait_since=NOW - 5), dict(older, slot_wait_at=NOW - 250),
                           dict(slot_wait_at=NOW + 1), dict(slot_wait_at=None),
                           dict(slot_wait_since=True), dict(slot_started_at=NOW - 80), dict(queued_at=NOW - 80),
                           dict(slot_wait_kind="memory"), dict(slot_wait_reason="waiting for memory · 3 G free")):
                self.assertSlot(dict(state, **change), "waiting for a slot", gate.slot_line(0))
            preflight = {key: value for key, value in state.items() if not key.startswith("slot_wait_")}
            config.set_seat_paused("fix-api", True)
            for bit in (None, 0, True, False):
                key = (bit, True, True, "fix-api", "")
                gate._save_queue(1, ["acme"], turns={key: (0, ["acme"])})
                if bit is False:
                    self.assertSlot(state, "waiting for disk", note + " · 2m", NOW - 130)
                else:
                    self.assertTask(preflight, (0, "waiting"), "paused")
                    self.assertSlot(state, "paused", gate.slot_line(None))
            config.set_seat_paused("fix-api", False)
            gate._save_queue(1, ["first", "acme"])
            self.assertTask(preflight, (0, "waiting"), "waiting for a slot")
            returning = dict(state, slot_started_at=NOW - DAY, resume_from="interrupted")
            self.assertTask(returning, (0, "waiting"), "waiting for a slot")
            returning.update(slot_wait_kind="count", slot_wait_reason=gate.slot_line(2),
                             slot_wait_since=NOW, slot_wait_at=NOW)
            self.assertSlot(returning, "waiting for a slot", gate.slot_line(1) + " · <1m", NOW)

    def test_a_peers_priority_batch_cannot_exempt_a_pre_play_refusal(self):
        self.seat("fix-api")
        state = dict(state="queued", run_id="acme", launched_session="fix-api", slot_waiting=True,
                     queued_at=NOW - 500)
        with patch.dict(os.environ, {"AK_MAX_RUNS": "1"}), patch("time.time", return_value=NOW - 130), \
                patch("agentkit.gc.disk_short", return_value=(2048, 5120)):
            self.assertFalse(gate.claim_slot(state))
        disk = state["slot_wait_reason"]
        config.set_seat_paused("fix-api", True)
        config.set_seat_paused("fix-api", False)
        priority = (False, True, True, "fix-api", "")
        gate._save_queue(0, ["acme", "later"], poller="later", turns={priority: (0, ["acme"])})
        legacy = dict(state)
        legacy.pop("slot_wait_play")
        with self.no_census():
            for receipt in (state, legacy):
                with patch.object(gate, "_slot_sessions", wraps=gate._slot_sessions) as read:
                    self.assertSlot(receipt, "waiting for a slot", gate.slot_line(0))
                    self.assertEqual(gate.slot_note(receipt), gate.slot_line(0))
                    self.assertEqual(read.call_count, 3)
            with patch.object(config, "followed_session", side_effect=OSError):
                self.assertSlot(state, "waiting for disk", disk + " · 2m", NOW - 130)
                self.assertEqual(gate.slot_note(state), disk)
            for stop in (record.StopRequested, gitcall.Stopped):
                for project in (menu.task_projection, gate.slot_note):
                    with patch.object(config, "seat_played", side_effect=stop), self.assertRaises(stop):
                        project(state)

    def test_play_needs_a_fresh_refusal_after_a_peer_restores_first_place(self):
        self.seat("fix-api")
        preflight = dict(state="queued", run_id="acme", launched_session="fix-api",
                         slot_waiting=True, queued_at=NOW - 300)
        disk = "waiting for disk · 2 G free, needs 5 G"
        sentence = dict(preflight, slot_wait_reason=disk)
        legacy = dict(sentence, slot_wait_kind="disk")
        started_only = {k: v for k, v in legacy.items() if k != "queued_at"} | {"started_at": NOW - 300}
        refused = dict(legacy, slot_wait_since=NOW - 300, slot_wait_at=NOW - 60)
        queue_file = config.RUNS / ".slots.queue"

        def unconfirmed(note, *, check_note=True):
            for state in (preflight, sentence, legacy, started_only, refused):
                self.assertSlot(state, "waiting for a slot", note)
                if check_note:
                    self.assertEqual(gate.slot_note(state), note)

        def strip_queue():
            saved = json.loads(queue_file.read_text())
            queue_file.write_text(json.dumps(
                {k: saved[k] for k in ("at", "running", "queue", "since", "took", "last_in", "turns")}))

        with self.no_census():
            with patch("time.time", return_value=NOW - 299):
                gate._save_queue(0, ["acme"], poller="acme")
            for state in (sentence, legacy, started_only):
                self.assertSlot(state, "waiting for disk", disk)
                self.assertEqual(gate.slot_note(state), disk)
            strip_queue()
            for state in (sentence, legacy, started_only):
                self.assertSlot(state, "waiting for disk", disk)
                self.assertEqual(gate.slot_note(state), disk)
            with patch("time.time", return_value=NOW - 400):
                config.set_seat_paused("fix-api", True)
            with patch("time.time", return_value=NOW - 350):
                config.set_seat_paused("fix-api", False)
            for state in (sentence, legacy, started_only):
                self.assertSlot(state, "waiting for disk", disk)
                self.assertEqual(gate.slot_note(state), disk)
            with patch("time.time", return_value=NOW - 100):
                config.set_seat_paused("fix-api", True)
            with patch.object(gate, "_queue_snapshot", side_effect=OSError):
                self.assertSlot(legacy, "paused", gate.slot_line(None))
            gate._save_queue(0, ["later"])
            self.assertTask(preflight, (0, "waiting"), "paused")
            with patch("time.time", return_value=NOW - 50):
                config.set_seat_paused("fix-api", False)
            unconfirmed("waiting for a slot", check_note=False)
            priority = (False, True, True, "fix-api", "")
            for turns in ({}, {priority: (0, ["acme"])}):
                with patch("time.time", return_value=refused["slot_wait_since"]):
                    gate._save_queue(0, ["acme", "later"], turns=turns)
                unconfirmed(gate.slot_line(0))
            with patch.object(config, "followed_session", side_effect=OSError):
                unconfirmed(gate.slot_line(0))
            with patch.object(config, "seat_paused_at", side_effect=AttributeError):
                unconfirmed(gate.slot_line(0))
            # An older queue lacking poller and head_unconfirmed still cannot revive an undated refusal.
            with patch("time.time", return_value=NOW - 10):
                gate._save_queue(0, ["acme", "later"], turns={})
            strip_queue()
            for state in (sentence, legacy, started_only):
                self.assertSlot(state, "waiting for a slot", gate.slot_line(0))
                self.assertEqual(gate.slot_note(state), gate.slot_line(0))
            for exempt in (dict(legacy, first=True), dict(legacy, waiting_on={"land": {}})):
                self.assertSlot(exempt, "waiting for disk", disk)
                self.assertEqual(gate.slot_note(exempt), disk)
            with patch("time.time", return_value=NOW - 10):
                gate._save_queue(0, ["acme", "later"], turns={priority: (0, ["acme"])})
            strip_queue()
            self.assertSlot(legacy, "waiting for disk", disk)
            self.assertEqual(gate.slot_note(legacy), disk)
            setup = dict(legacy, slot_wait_kind="setup", slot_wait_reason="waiting for acme's setup on this machine")
            self.assertSlot(setup, "waiting for setup", setup["slot_wait_reason"])
            self.assertEqual(gate.slot_note(setup), setup["slot_wait_reason"])
            played = dict(preflight, slot_wait_kind="paused", slot_wait_reason=gate.slot_line(None))
            for ahead, queue in ((1, ["later", "acme"]), (0, ["acme", "later"])):
                gate._save_queue(0, queue, turns={})
                unconfirmed(gate.slot_line(ahead))
                with patch.object(gate, "_slot_sessions", side_effect=OSError("seat read failed")) as seat_read:
                    unconfirmed(gate.slot_line(ahead))
                    self.assertSlot(played, "waiting for a slot", gate.slot_line(ahead))
                    self.assertEqual(gate.slot_note(played), gate.slot_line(ahead))
                    self.assertTrue(seat_read.called)
            with patch.object(gate, "_queue_snapshot", side_effect=OSError):
                self.assertSlot(played, "waiting for a slot", "waiting for a slot")
                self.assertEqual(gate.slot_note(played), "waiting for a slot")
            with patch.object(config, "read_regular", side_effect=OSError):
                unconfirmed("waiting for a slot")
            for stop in (record.StopRequested, gitcall.Stopped):
                for obj, attr in ((gate, "_queue_snapshot"), (gate, "_slot_sessions"), (config, "seat_paused_at")):
                    with patch.object(obj, attr, side_effect=stop), self.assertRaises(stop):
                        gate.slot_note(legacy)
        config.set_seat_paused("fix-api", True)
        with patch.object(gate, "_queue_snapshot", side_effect=OSError):
            self.assertEqual(gate.slot_note(legacy), gate.slot_line(None))

    def test_unpausing_a_first_slot_task_clears_paused_without_a_poll(self):
        seat = self.seat("fix-api", was="api-fix")
        config.set_seat_paused("fix-api", True)
        state = dict(state="queued", run_id="acme", launched_session="api-fix", step="reviewer",
                     slot_waiting=True, queued_at=NOW - 200)
        with patch.dict(os.environ, {"AK_MAX_RUNS": "1"}), gate.slot_lock():
            self.assertFalse(gate.claim_slot(state))
        state["queued_at"] = NOW - 200
        self.assertEqual(gate.slot_queue()[2], [])
        self.assertTask(state, (1, "waiting"), "paused")
        config.set_seat_paused("fix-api", False)
        saved = state["slot_wait_reason"]
        notes = (saved, saved + " ", None, [], ["paused"], 4, "broken")
        with self.no_census():
            for note in notes:
                self.assertTask(dict(state, slot_wait_reason=note), (1, "waiting"), "waiting for a slot")
            missing = {key: value for key, value in state.items() if key != "slot_wait_reason"}
            self.assertTask(missing, (1, "waiting"), "waiting for a slot")
            bar = statusbar.whys({"tasks": menu.own_tasks([("acme", state)], NOW)})[0]
            self.assertTrue(re.sub(r"#\[[^\]]*\]", "", bar).endswith("waiting for a slot"))
            self.assertTask(dict(state, slot_started_at=NOW - 500), (1, "waiting"), "waiting for a slot")
            for unchanged in (dict(state, launched_session=None),
                              dict(state, launched_session="no-such-seat"),
                              dict(state, slot_waiting=False)):
                self.assertTask(unchanged, (1, "waiting"), "paused")
            setup = dict(state, slot_wait_kind="setup")
            self.assertTask(setup, (1, "waiting"), "waiting for setup")
            for note in (saved, ["setup"], 4, "   "):
                self.assertEqual(status._activity(config.RUNS / "acme", dict(setup, slot_wait_reason=note), NOW),
                                 ("waiting", "waiting for setup"), note)
            for note in notes:
                self.assertEqual(status._activity(config.RUNS / "acme", dict(state, slot_wait_reason=note), NOW),
                                 ("waiting", "waiting for a slot"), note)
            config.set_seat_paused("fix-api", True)
            self.assertTask(dict(state, slot_wait_kind="memory",
                                 slot_wait_reason="waiting for memory · 4 G free, needs 5 G"),
                            (1, "waiting"), "paused")
        # Unreadable marks keep paused; stops still propagate through redress.
        config.session_path("fix-api").write_text("{")
        self.assertTask(state, (1, "waiting"), "paused")
        with patch.object(gate, "_slot_sessions", side_effect=RuntimeError):
            self.assertTask(state, (1, "waiting"), "paused")
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(gate, "_slot_sessions", side_effect=stop), self.assertRaises(stop):
                statusbar.redress(seat, {"word": "working"}, mine=[("acme", state)])

    def test_paused_age_requires_a_valid_pause_edge_and_one_seat_lookup(self):
        self.seat("fix-api", was="api-fix")
        with patch("time.time", return_value=NOW - 400):
            config.set_seat_paused("fix-api", True)
        state = dict(state="queued", run_id="acme", launched_session="api-fix", slot_waiting=True,
                     started_at=NOW - 300, queued_at=NOW - 120, slot_wait_kind="paused",
                     slot_wait_reason=gate.slot_line(None), slot_wait_since=NOW - 180, slot_wait_at=NOW - 120)
        gate._save_queue(1, ["other"], poller="other")
        with self.no_census(), patch.object(gate, "_slot_sessions", wraps=gate._slot_sessions) as read:
            self.assertSlot(state, "paused", gate.slot_line(None) + " · 3m", NOW - 180)
            self.assertEqual(read.call_count, 2)  # once for own_tasks, once for status._activity
        # A second pause after the saved refusal, a legacy receipt or a start after since drops the age.
        with patch("time.time", return_value=NOW - 150):
            config.set_seat_paused("fix-api", False)
        with patch("time.time", return_value=NOW - 100):
            config.set_seat_paused("fix-api", True)
        with self.no_census():
            self.assertSlot(state, "paused", gate.slot_line(None))
            legacy = {k: v for k, v in state.items() if k not in gate.SLOT_WAIT_CLOCK}
            self.assertSlot(legacy, "paused", gate.slot_line(None))
            after_start = dict(state, started_at=NOW - 50, queued_at=NOW - 20,
                               slot_wait_since=NOW - 80, slot_wait_at=NOW - 20)
            self.assertSlot(after_start, "paused", gate.slot_line(None))
        # Returning workers and priority runs stay exempt from pause lookup.
        with self.no_census(), patch.object(gate, "_slot_sessions") as sessions:
            gate._save_queue(1, ["other", "acme"], poller="other")
            returning = dict(state, slot_started_at=NOW - 500)
            self.assertTask(returning, (0, "waiting"), "waiting for a slot")
            gate._save_queue(1, ["acme"], turns={(False, True, True, "fix-api", ""): (0, ["acme"])})
            self.assertTask(state, (0, "waiting"), "waiting for a slot")
            sessions.assert_not_called()
        # An unavailable pause-date reader keeps paused with unknown age; stops propagate.
        gate._save_queue(1, ["other"], poller="other")
        with self.no_census(), patch.object(config, "seat_paused_at", side_effect=AttributeError("unavailable")):
            self.assertSlot(dict(state, slot_wait_kind="disk", slot_wait_reason="waiting for disk · 2 G free, needs 5 G"),
                            "paused", gate.slot_line(None))
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(config, "seat_paused_at", side_effect=stop), self.assertRaises(stop):
                menu.task_projection(state, now=NOW)

    def test_put_back_first_place_propagates_git_stop_on_task_and_earlier_contender(self):
        self.seat("fix-api")
        put_back = config.TMP / update.PUT_BACK
        put_back.mkdir(exist_ok=True)
        (put_back / "handed").write_text(json.dumps({"seat": "fix-api", "at": NOW - 1000, "told": True}))
        base = dict(state="queued", run_id="fix", launched_session="fix-api",
                    slot_wait_kind="paused", slot_wait_reason=gate.slot_line(None),
                    slot_waiting=True, queued_at=NOW - 500, started_at=NOW - 600, repo=self.repo)
        peer = dict(base, review_pr="https://github.com/acme/widget/pull/1")
        old = config.RUNS / "old"
        old.mkdir()
        with patch.object(update, "_git", return_value=(0, "acme/widget")):
            for case, task, owner, expected in (
                ("own", base, None, gate.slot_line(0)),
                ("peer", peer, "fix-api", gate.slot_line(1)),
            ):
                with self.subTest(case=case):
                    record.save_state(old, dict(
                        state="queued", run_id="old", slot_waiting=True,
                        queued_at=NOW - 800, started_at=NOW - 800,
                        repo=self.repo, launched_session=owner))
                    with patch.object(gitcall, "git", return_value="https://github.com/acme/widget.git"), \
                            patch.object(gate, "_read_queue", wraps=gate._read_queue) as read:
                        self.assertEqual(gate.slot_note(task), expected)
                        read.assert_called_once()
                    with patch.object(gitcall, "git", side_effect=gitcall.Stopped("git timed out")):
                        with self.assertRaises(gitcall.Stopped):
                            update.first_place(task)
                        with self.assertRaises(gitcall.Stopped):
                            gate.slot_note(task)
            # Non-stop config errors on an unreadable earlier contender still skip it.
            record.save_state(old, dict(
                state="queued", run_id="old", slot_waiting=True,
                queued_at=NOW - 800, started_at=NOW - 800,
                repo=self.repo, launched_session="ghost"))
            config.session_path("ghost").write_text("{")
            self.assertTrue(update.first_place(peer))

    def test_installed_repo_timeout_after_play_omits_queue_count(self):
        self.seat("fix-api")
        old = config.RUNS / "old"
        old.mkdir()
        record.save_state(old, dict(run_id="old", state="queued", started_at=NOW - 800,
                                    queued_at=NOW - 800, slot_waiting=True))
        task = dict(run_id="review", state="queued", started_at=NOW - 500, queued_at=NOW - 500,
                    launched_session="fix-api", review_pr="https://github.com/acme/widget/pull/42",
                    slot_waiting=True, slot_wait_kind="paused", slot_wait_reason=gate.slot_line(None))
        head, original = "a" * 40, subprocess.run
        mode = ["ok"]

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] != ["git", "-C", str(update.agentkit_dir())]:
                return original(cmd, *args, **kwargs)
            if mode[0] == cmd[3]:
                raise subprocess.TimeoutExpired(cmd, 60)
            if mode[0] == "mismatch":
                out = "b" * 40 if cmd[3] == "rev-parse" else "https://github.com/acme/other.git"
                return subprocess.CompletedProcess(cmd, 0, out, "")
            out = head if cmd[3] == "rev-parse" else "https://github.com/acme/widget.git"
            return subprocess.CompletedProcess(cmd, 0, out, "")

        cases = (
            ("remote", config.TMP / update.PUT_BACK, {}),
            ("rev-parse", config.STATE / update.LIVE / f"{head}-100", {"install": head}),
        )
        for name, directory, extra in cases:
            with self.subTest(lookup=name):
                directory.mkdir(parents=True, exist_ok=True)
                receipt = directory / "handed"
                receipt.write_text(json.dumps({"seat": "fix-api", "at": NOW - 900, "told": True, **extra}))
                try:
                    with patch.object(subprocess, "run", fake_run):
                        mode[0] = "ok"
                        self.assertEqual(gate.slot_note(task), gate.slot_line(0))
                        mode[0] = "mismatch"
                        self.assertEqual(gate.slot_note(task), gate.slot_line(1))
                        mode[0] = name
                        self.assertEqual(gate.slot_note(task), "waiting for a slot")
                        # Outside display, _git and first_place keep returning (1, "") / False on timeout.
                        self.assertEqual(update._git(name), (1, ""))
                        self.assertFalse(update.first_place(task))
                        # A saved queue position is preserved without querying ~/agentkit.
                        gate._save_queue(1, ["review", "old"])
                        self.assertEqual(status._activity(config.RUNS / "review", task, NOW),
                                         ("waiting", gate.slot_line(0)))
                        (config.RUNS / ".slots.queue").unlink()
                    with self.no_census():
                        self.assertEqual(status._activity(config.RUNS / "review", task, NOW),
                                         ("waiting", "waiting for a slot"))
                        self.assertTask(task, (1, "waiting"), "waiting for a slot")
                finally:
                    receipt.unlink()

    def test_a_suspended_worker_keeps_its_stage_but_cannot_show_a_review_in_progress(self):
        state = dict(state="running", step="reviewer", step_at=NOW - 90, **record.process_owner())
        state["process_identity"]["started_at"] = NOW - 180
        stat = host.proc_stat(state["pid"])
        with patch.object(host, "frozen_cgroup", return_value=None):
            for stopped in ("T", "t"):
                with patch.object(host, "proc_stat", return_value=stat._replace(state=stopped)):
                    self.assertTask(state, (1, "waiting"), "worker suspended")
            self.assertTask(state, (1, "moving"), "reviewing", NOW - 90)

    def test_the_current_workers_reason_wins_over_history(self):
        owner = record.process_owner()
        owner["process_identity"]["started_at"] = NOW - 600
        state = dict(state="running", step="executor", own_pr=True, own_pr_wait="a" * 40,
                     stalls=[{"time": NOW - DAY}], step_at=NOW - 300, **owner)
        mark = dict(pid=owner["pid"], since=NOW - 75, until=NOW + 20)
        with patch.object(host, "frozen_cgroup", return_value=None):
            self.assertTask(state, (0, "moving"), "fixing", NOW - 300)
            self.assertTask(dict(state, gate_turn=mark), (0, "waiting"), "waiting for test capacity", NOW - 75)
            merge = dict(state="running", step="merge", transient_wait=dict(mark, reason="retry"), **owner)
            self.assertTask(merge, (2, "waiting"), "waiting to retry", NOW - 75)
            poll = dict(mark, reason="retry", since=NOW - 1, until=NOW - 1 + turns.SWAP_POLL)
            self.assertTask(dict(state, transient_wait=poll), (0, "waiting"), "waiting to retry")
            state["transient_wait"] = dict(mark, reason="remote retry")
            self.assertTask(state, (0, "waiting"), "remote retry", NOW - 75)
            state["transient_wait"]["reason"] = "required checks"
            self.assertTask(state, (0, "waiting"), "waiting for checks")
            state["transient_wait"]["pid"] += 1
            self.assertTask(state, (0, "moving"), "fixing", NOW - 300)
            self.assertTask(dict(state, frozen_since=NOW - 15), (0, "waiting"), "frozen", NOW - 15)
            self.assertTask(dict(state, launch_pending=True, launch_owner=owner),
                            (0, "waiting"), "waiting to start")

    def test_an_extra_piece_keeps_its_rank_but_dates_its_own_wait(self):
        directory = self.going("acme", "fix-api", step="done-when", **record.process_owner())
        rank = NOW - 525
        self.assertEqual(gate.mark_gate_wait(directory, self.repo, rank), rank)
        state = record.read_state(directory)
        turn = state["gate_turn"]
        self.assertEqual(turn["since"], rank)
        self.assertTask(state, (0, "waiting"), "waiting for test capacity", NOW, NOW + 70)
        self.assertEqual(status._activity(directory, state, NOW + 70),
                         ("waiting", "waiting for a heavy suite turn 1m"))
        for bad in (None, [], True, float("nan"), 10 ** 400, rank - 1, NOW + 1):
            turn["wait_since"] = bad
            self.assertTask(state, (0, "waiting"), "waiting for test capacity")
        gate.mark_gate_wait(directory, None)
        self.assertNotIn("gate_turn", record.read_state(directory))
        gate.mark_gate_wait(directory, self.repo)
        self.assertNotIn("wait_since", record.read_state(directory)["gate_turn"])

    def test_only_the_current_wait_dates_the_task(self):
        self.seat("fix-api")
        state = dict(step="merge", step_at=NOW - DAY, finished_at=NOW - 80, launched_session="fix-api")
        self.assertTask(dict(state, state="running"), (2, "moving"), "merging", NOW - DAY)
        self.assertTask(dict(state, state="exhausted", quota_dry=True),
                        (2, "spent"), "usage exhausted", NOW - 80)
        self.assertTask(dict(state, state="stalled", stalls=[{"time": NOW - DAY}, {"time": NOW - 45}]),
                        (2, "waiting"), "stalled", NOW - 45)
        self.assertTask(dict(state, state="error", error_since=NOW - 4000, error_retry_at=NOW + 220),
                        (2, "waiting"), "waiting to retry", NOW - 80)
        self.assertTask(dict(state, state="waiting", waiting_on={"line": "main", "joined": NOW - DAY},
                             line_since=NOW - 125), (2, "waiting"), "waiting to land", NOW - 125)
        self.assertTask(dict(state, state="queued", slot_wait_kind="paused", queued_at=NOW),
                        (2, "waiting"), "paused")
        for bad in (None, [], True, 0, -1, float("nan"), float("inf"), 10 ** 400, NOW + 1):
            self.assertTask(dict(state, state="running", step_at=bad), (2, "moving"), "merging")

    def test_the_matching_probe_supplies_both_colour_and_age(self):
        identity = dict(pid=42, finished_at=NOW - 400, merge_sha="a" * 40)
        state = dict(state="pass", repo=self.repo, merged=True, health={"command": "true"},
                     deployed="true", deployed_passed=False, deployed_asked=NOW - 5, deployed_at=NOW - 200,
                     **identity)
        old = activity.Work("health", NOW - 360, dict(identity, pid=43))
        for kind, reason in (("health", "checking health"), ("deployed", "checking deployment")):
            probe = activity.Work(kind, NOW - 90, identity)
            with patch.object(activity, "current", side_effect=[[old, probe], [old]]):
                self.assertTask(state, (2, "moving"), reason, NOW - 90)
                self.assertTask(state, (2, "waiting"), "waiting for deployment")
            with patch.object(activity, "current", return_value=[activity.Work(kind, NOW - DAY, identity)]):
                self.assertTask(state, (2, "moving"), reason)
            with patch.object(activity, "current", return_value=[probe]), \
                    patch.object(terminal, "format_age", side_effect=ValueError):
                task = menu.task_projection(state, NOW, "acme")
                self.assertEqual((task, task.since, task.age), ((2, "moving"), NOW - 90, None))
        with patch.object(terminal, "format_age", side_effect=RuntimeError):
            self.assertEqual(menu.run_state_word(dict(state="running", step_at=NOW, step="merge")), "working")
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(terminal, "format_age", side_effect=stop), self.assertRaises(stop):
                menu.task_projection(dict(state="queued", queued_at=NOW), NOW)
        with patch.object(activity, "current", side_effect=OSError):
            self.assertTask(dict(state, deployed=None), (2, "waiting"), "waiting for health", NOW - 400)
            self.assertTask(dict(state, deployed_passed=True),
                            (2, "waiting"), "waiting for health", NOW - 200)
            self.assertTask(dict(state, deployed_passed=True, deployed_at=NOW - DAY),
                            (2, "waiting"), "waiting for health")
        with patch.object(activity, "current", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            menu.own_tasks([("acme", state)], NOW)

    def test_one_reading_supplies_the_word_and_its_task_squares(self):
        seat = self.seat("fix-api")
        directory = self.going("work", "fix-api", step="executor", step_at=NOW - 10)
        supplied = menu.seat_records("fix-api")
        record.save_state(directory, dict(record.read_state(directory), step="reviewer", step_at=NOW))
        with patch.object(menu, "run_records", side_effect=AssertionError), \
                patch.object(menu, "seat_records", side_effect=[supplied, menu.seat_records("fix-api")]) as view, \
                patch.object(menu, "own_tasks", wraps=menu.own_tasks) as tasks:
            for facts in ({}, dict(records=supplied), dict(records=[], mine=supplied)):
                tasks.reset_mock()
                answer = watch.announce_state(seat, cfg=self.cfg, **facts)
                self.assertEqual(answer["word"], "working")
                self.assertEqual(tasks.call_args.args[0][0][1]["step"], "executor")
            view.assert_called_once_with("fix-api")
            watch.announce_state(seat, cfg=self.cfg)
            self.assertEqual(tasks.call_args.args[0][0][1]["step"], "reviewer")

    def test_a_failed_compact_lookup_still_draws_the_tasks(self):
        seat = self.seat("fix-api")
        directory = self.going("work", "fix-api")
        with patch.object(record, "run_dirs", side_effect=OSError):
            watch.announce_state(seat, cfg=self.cfg, mine=[(directory, record.read_state(directory))])
            self.assertIn("■", self.options[statusbar.WHYS[1]])
        for failures in (1, 2):
            self.options.clear()
            with patch.object(record, "run_dirs", side_effect=[OSError] * failures + [[directory]]) as scans:
                watch.announce_state(seat, cfg=self.cfg)
                self.assertEqual(scans.call_count, failures + 1)
                self.assertIn("■", self.options[statusbar.WHYS[1]])

    def test_usage_wait_reuses_the_owned_reading_and_replacement_index(self):
        seat = self.seat("fix-api", was="api-fix")
        self.plan("fix-api", 1, 1)
        watch.seat_write("fix-api", usage_wait=WAIT)
        own = self.going("work", "api-fix")
        self.going("redo", "peer", state="pass", title="Task work", merged=True, finished_at=NOW - 5)
        # the peer's merge replaced a stalled run, so the wait has nothing to continue
        for state, word in (("stalled", "done"), ("running", "out of usage")):
            record.save_state(own, dict(record.read_state(own), state=state))
            records = menu.run_records()
            mine, index = watch.own_runs("fix-api", records), transitions.supersession_index(records)
            for facts, reads in ((dict(records=records, mine=mine, index=index), set()),
                                 (dict(mine=mine, index=index), set()),
                                 (dict(mine=mine), {"seat_runs", "supersession_index"}),
                                 (dict(index=index), {"seat_runs", "own_runs"})):
                self.assertEqual(self.reading(seat, **facts), (word, reads))
            # a second scan's runs decide it, and no scan is no evidence the wait is over
            for facts, failures, after in (({}, 1, word), (dict(mine=mine), 1, word), ({}, 2, "out of usage")):
                with patch.object(menu, "seat_records", side_effect=[OSError] * failures + [records]):
                    self.assertEqual(watch.announce_state(seat, cfg=self.cfg, **facts)["word"], after)

    def test_a_finished_plan_is_not_done_while_its_runs_cannot_be_read(self):
        seat = self.seat("fix-api")
        self.plan("fix-api", 1, 1, at=NOW - 30)
        own = self.going("work", "fix-api")
        for session in (seat, dict(seat, exited=True)):
            for state, word in (("stalled", "needs you"), ("pass", "done")):
                record.save_state(own, dict(record.read_state(own), state=state, merged=True,
                                            reported=True, finished_at=NOW - 60))
                with self.subTest(gone="exited" in session, state=state):
                    self.assertEqual(self.reading(session, number=1)[0], word)
                    with patch.object(menu, "seat_records", side_effect=OSError):
                        self.assertEqual(self.reading(session, number=1)[0], "idle")
                    self.assertEqual(watch.seat_read("fix-api")["word"], "idle")

    def test_a_renamed_seats_plan_under_its_old_name_draws_its_bar(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "api-fix")
        # the orchestrator inside still carries the old name, and goes on writing under it
        self.plan("api-fix", 3, 7)
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertRegex(last, r"^3 of 7 1 task [━╸]+─+$")
        self.assertIn(" 3 of 7", bar)
        self.assertEqual(watch.plan_progress("fix-api"), (3, 7))
        self.assertEqual(menu.seat_progress("fix-api"), (3, 7))

    def test_b_the_newer_of_two_plans_wins(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "fix-api")
        self.plan("fix-api", 1, 4, at=NOW - 3600)         # moved over by the rename, then left
        self.plan("api-fix", 5, 6, at=NOW - 60)           # written since, under the old name
        _, last, row, bar = self.drawn(seat)
        self.assertIn("5 of 6", last)
        self.assertIn("5 of 6", bar)
        self.plan("fix-api", 2, 4, at=NOW)                # now the new name's is the newer
        self.assertEqual(watch.plan_progress("fix-api"), (2, 4))
        _, last, row, bar = self.drawn(seat)
        self.assertIn("2 of 4", last)
        self.assertIn("2 of 4", bar)

    def test_c_without_a_plan_the_unfinished_jobs_draw_the_bar(self):
        seat = self.seat("fix-api", was="api-fix")
        self.going("20260101-0900-going", "fix-api")
        self.job("job-new", "fix-api", ["merged", "passed", "running", "queued"])
        self.job("job-old-name", "api-fix", ["skipped", "failed", "waiting"])   # resolves here
        self.job("job-finished", "fix-api", ["merged"] * 5, finished_at=NOW - DAY)
        # another seat's job is never this one's, even in a directory named after it
        self.job("fix-api", "web-portal", ["merged", "queued"])
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        # merged, passed and skipped are done, of every task of the two unfinished jobs
        self.assertRegex(last, r"^3 of 7 1 task [━╸]+─+$")
        self.assertIn(" 3 of 7", bar)
        self.assertEqual(menu.seat_progress("web-portal"), (1, 2))
        # a plan, once there is one, is what the bar reads
        self.plan("fix-api", 1, 2)
        self.assertIn("1 of 2", self.drawn(seat)[1])

    def test_d_going_runs_never_read_running(self):
        seat = self.seat("fix-api")
        for run_id in ("20260101-0900-one", "20260101-0901-two"):
            self.going(run_id, "fix-api")
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertNotIn("running", last)
        self.assertNotIn("running", row)
        self.assertNotIn("running", bar)
        self.job("job-new", "fix-api", ["merged", "running"])
        word, last, row, bar = self.drawn(seat)
        self.assertRegex(last, r"^1 of 2 2 tasks [━╸]+─+$")
        self.assertNotIn("running", row)
        self.assertNotIn("running", bar)

    def test_e_no_plan_and_no_job_is_a_line_with_nothing_done(self):
        seat = self.seat("fix-api")
        self.going("20260101-0900-going", "fix-api")
        self.job("job-finished", "fix-api", ["merged"], finished_at=NOW - DAY)
        self.job("fix-api", "web-portal", ["queued"])      # its directory's name is no owner
        word, last, row, bar = self.drawn(seat)
        self.assertEqual(word, "working")
        self.assertRegex(last, r"^no plan yet 1 task ─+$")
        self.assertIn(" no plan yet", bar)
        self.assertEqual(menu.seat_progress("fix-api"), (0, 0))
        # any word but idle draws its line where it has a plan, and never its reason
        self.assertRegex(menu.last_column("needs you", 3, 7), r"^[━╸]+─+ 3 of 7$")
        self.assertEqual(menu.last_column("done", 0, 0), "")
        self.assertEqual(menu.last_column("idle", 3, 7), "")

    def test_non_dict_health_on_a_merged_run_still_renders_the_seat(self):
        seat = self.seat("acme")
        merged = self.going("merged", "acme", state="pass", merged=True, finished_at=NOW - 30)
        path = merged / "run.json"
        base = json.loads(path.read_text())
        for bad in ("true", True, 1, ["cmd"], None):
            with self.subTest(health=bad):
                path.write_text(json.dumps({**base, "health": bad}))
                info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
                self.assertEqual(info["tasks"], [])
                self.assertFalse(watch.awaiting_live(record.read_state(merged), now=NOW))
                self.assertNotEqual(self.drawn(seat)[0], "working")
        self.going("queued-task", "acme", state="queued", slot_waiting=True)
        for bad in ("true", True, 1, ["cmd"], None):
            with self.subTest(queued=True, health=bad):
                path.write_text(json.dumps({**base, "health": bad}))
                info = menu.v5o_seat_info(self.cfg, 1, seat, menu.run_records(), {}, {}, NOW)
                self.assertIn((0, "waiting"), info["tasks"])
                self.assertEqual(self.drawn(seat)[0], "working")
                record.save_state(merged, {**record.read_state(merged), "health": bad})


if __name__ == "__main__":
    unittest.main(verbosity=2)
