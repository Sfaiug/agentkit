"""Waiting to land is a run record, followed until the lander ends it. Offline."""

from contextlib import redirect_stdout
import io
import json
import os
import signal
import subprocess
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, call, patch

from fixtures.sandbox import Sandbox, parses
from agentkit import (check_activity, config, deliver, gitcall, history, job as jobs, land, look,
                      menu, record, run, status, terminal, transitions, update, watch)


class LandingLine(Sandbox):
    def setUp(self):
        super().setUp()
        self.lander = self.stack.enter_context(patch.object(land, "start_line", return_value=True))
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AGENTKIT_RUN_DIR": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "AK_RUN_ROLE": "orchestrator", "AGENTKIT_SESSION": ""}))
        self.line = deliver.merge_lock_path("https://github.com/acme/widget.git", "origin/main").name
        self.stack.enter_context(patch.object(record, "process_active", return_value=False))
        self.stack.enter_context(patch.object(status, "alive_line", return_value=""))
        self.stack.enter_context(patch.object(run.time, "time", return_value=200000))

    def member(self, name="fix-api", joined=100, **extra):
        return self.ended(name, **{
            "state": "waiting", "base": "main", "target": "main",
            "started_at": 10, "finished_at": 1,
            "waiting_on": {"line": self.line, "joined": joined}, **extra})

    def test_members_keep_going_without_an_ending_or_a_live_seat(self):
        directory = self.member()
        state = record.read_state(directory)
        for extra in ({}, {"finished_at": None}, {"finished_at": 300000},
                      {"handed_back": 9000}, {"recovery_notified": "discord"},
                      {"recovery_acknowledged_at": 9000}):
            with self.subTest(extra=extra):
                member = {**state, **extra}
                self.assertTrue(transitions.tick_admission(member, now=200000))
                self.assertTrue(transitions.going(member, now=200000))
                self.assertEqual(menu.run_state_word(member), "waiting")
                self.assertFalse(menu.v5o_needs_look(member, now=200000))

    def test_ticks_and_manual_resumes_leave_the_member_record_alone(self):
        directory = self.member()
        before = (directory / "run.json").read_bytes()
        with patch.object(transitions, "upstream_sha", side_effect=AssertionError("no fetch")), \
                patch.object(run, "spawn_bg", side_effect=AssertionError("no worker")), \
                patch.object(config, "load", side_effect=AssertionError("no replay")):
            for dry_run in (True, False):
                self.lander.reset_mock()
                notes = []
                log = notes.append
                watch.resume_waiting(dry_run=dry_run, log=log)
                watch.resume_waiting(dry_run=dry_run, run=directory, log=log)
                self.assertEqual(notes, [f"would start lander for {self.line}"] * 2
                                 if dry_run else [])
                self.assertEqual(self.lander.call_args_list, [] if dry_run else
                                 [call(config.RUNS / self.line, log)] * 2)
            for args in ([directory.name], [directory.name, "--bg"],
                         [directory.name, "--rounds", "3"]):
                with self.assertRaisesRegex(config.Error, "line to land"):
                    run.cmd_resume(args)
        self.assertEqual((directory / "run.json").read_bytes(), before)

    def test_tick_rechecks_membership_after_fetch(self):
        directory = self.ended("fix-api", state="waiting", worktree=str(self.root),
                               waiting_on={"ref": "origin/main", "sha": "0" * 40})
        joined = {"line": self.line, "joined": 100}

        def fetch(*_args):
            record.save_state(directory, {**record.read_state(directory), "waiting_on": joined})
            return "1" * 40

        with patch.object(transitions, "tick_admission", return_value=True), \
                patch.object(transitions, "upstream_sha", side_effect=fetch), \
                patch.object(run, "spawn_bg", side_effect=AssertionError("only the lander")):
            watch.resume_waiting(log=lambda _: self.fail("no tick note"))
        state = record.read_state(directory)
        self.assertEqual(state["waiting_on"], joined)
        self.assertNotIn("waiting_resume_at", state)

    def test_places_count_only_current_members_of_the_same_line_by_join_time(self):
        members = [self.member(f"fix-{25 - n:02}", joined=n) for n in range(1, 24)]
        self.ended("other-repo", state="waiting", waiting_on={
            "line": deliver.merge_lock_path("https://github.com/acme/other.git", "origin/main").name,
            "joined": 0})
        release = self.ended("other-target", state="waiting", target="origin/release", waiting_on={
            "line": deliver.merge_lock_path("https://github.com/acme/widget.git", "origin/release").name,
            "joined": 0})
        self.assertEqual(status.parked_line(record.read_state(release)),
                         "waiting · 1st in line to land on release")
        self.ended("already-landed", merged=True, waiting_on={"line": self.line, "joined": 0})
        self.ended("conflict", state="waiting", waiting_on={"ref": "origin/main", "sha": "0" * 40})
        for position in ("1st", "2nd", "3rd", "11th", "12th", "13th", "21st", "22nd", "23rd"):
            state = record.read_state(members[int(position[:-2]) - 1])
            self.assertEqual(status.parked_line(state), f"waiting · {position} in line to land on main")
        record.save_state(members[1], {**record.read_state(members[1]), "state": "stopped"})
        self.assertEqual(status.parked_line(record.read_state(members[2])),
                         "waiting · 2nd in line to land on main")

    def checked(self, name, joined, after=None, **verdict):
        return self.member(name, waiting_on={"line": self.line, "joined": joined,
                                            "after": after or {}, **(verdict or {"land": "a" * 40})})

    def test_the_wait_counts_only_current_blockers_and_dates_only_a_continuous_wait(self):
        tree = "a" * 40
        self.ended("landed", merged=True, finished_at=199000)
        first = self.checked("first", 1)
        second = self.checked("second", 2, {"first": tree})
        tail = self.checked("tail", 3, {"landed": tree, "first": tree, "second": tree})
        state = record.read_state(tail)

        def expect(reason, since, place):
            task, = menu.own_tasks([(tail, state)], now=200120)
            self.assertEqual((task.reason, task.since), (reason, since))
            self.assertEqual(status.parked_line(state, now=200120),
                             f"{reason}{' 2m' if since else ''} · {place} in line to land on main")

        with patch("time.time", return_value=200060), record.record(first) as current:
            current.update(state="running", step="merge", worktree=str(self.root), finished_at=None)
        with look.one_look():
            self.assertIn("2nd in line", status.parked_line(record.read_state(second)))
            expect("waiting for 2 earlier changes", 200000, "3rd")
        with record.record(first) as current:
            current.update(state="pass", merged=True, finished_at=200090)
        expect("waiting for an earlier change", None, "2nd")
        with record.record(second) as current:
            current.update(state="stopped", finished_at=200110)
        expect("waiting to merge", None, "1st")

    def test_rechecked_identical_trees_wait_in_delivery_order(self):
        tree = "a" * 40
        tail = self.checked("tail", 2, {"head": tree})
        with patch("time.time", return_value=200540):
            head = self.checked("head", 1, {"tail": tree})
        for directory, reason, place in ((head, "waiting to merge", "1st"),
                                         (tail, "waiting for an earlier change", "2nd")):
            state = record.read_state(directory)
            task, = menu.own_tasks([(directory, state)], now=200600)
            self.assertEqual((task.reason, task.since), (reason, None))
            self.assertEqual(status.parked_line(state, now=200600),
                             f"{reason} · {place} in line to land on main")
            with patch.object(status, "_landing_view", return_value=None):
                self.assertEqual(status.parked_line(state, now=200600), reason)
        self.member("unchecked")
        with patch.object(land, "line", wraps=land.line) as lined, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        lined.assert_called_once()
        self.assertIn("waiting for an earlier change · 2nd in line", terminal.plain(out.getvalue()))

    def test_a_seat_draw_reads_only_named_dependencies_and_their_direct_prerequisites(self):
        tree = "a" * 40
        self.checked("root", 1)
        self.checked("other", 2, {"root": tree})
        peer = self.checked("peer", 3, {"root": tree, "other": tree})
        mine = self.checked("mine", 4, {"peer": tree})
        self.member("unrelated")
        state = record.read_state(mine)
        with patch.object(status, "_landing_record", wraps=status._landing_record) as reads, \
                patch.object(record, "runs_now") as runs, patch.object(gitcall, "git") as git:
            task, = menu.own_tasks([(mine, state)])
        self.assertEqual(task.reason, "waiting to merge")
        self.assertCountEqual([c.args[0].name for c in reads.call_args_list], ["peer", "other", "root"])
        runs.assert_not_called()
        git.assert_not_called()
        snapshot = record.runs_now()
        with record.record(peer) as current:
            current["waiting_on"]["after"] = {}
        with look.one_look({"runs": snapshot}):
            self.assertEqual(menu.own_tasks([(mine, state)])[0].reason, task.reason)
            self.assertIn("waiting to merge", status.parked_line(state))
        self.assertEqual(menu.own_tasks([(mine, state)])[0].reason, "waiting for an earlier change")

    def test_red_stacks_and_followers_of_a_delivery_landing_anew_wait_by_name(self):
        self.member("prior")
        self.ended("anew", state="running", step="done-when", line_pass="a" * 40)
        for i, tree in enumerate(("b" * 40, None)):
            red = self.checked(f"red-{i}", 2, {"prior": tree}, fix={"line": "red"})
            green = self.checked(f"green-{i}", 3, {"anew": tree})
            for directory in (red, green):
                state = record.read_state(directory)
                self.assertEqual(menu.task_projection(state).reason, "waiting for an earlier change")
                self.assertIn("waiting for an earlier change", status.parked_line(state))
            state["waiting_on"].update(fix={"line": "required check"})
            self.assertEqual(menu.task_projection(state).reason, "waiting for a fix")

    def test_a_continuing_delivery_can_land_anew_even_after_another_row_read_its_place(self):
        self.member("anew", state="running", step="merge", worktree=str(self.root), line_pass="a" * 40,
                    waiting_on={"line": self.line, "joined": 3, "land": "b" * 40, "behind": True})
        prior = record.read_state(self.checked("prior", 1, {"anew": "a" * 40}))
        other = record.read_state(self.member("other", joined=2))
        with look.one_look():
            self.assertIn("3rd in line", status.parked_line(other))
            self.assertIn("waiting for an earlier change", status.parked_line(prior))
            self.assertEqual(menu.task_projection(prior).reason, "waiting for an earlier change")

    def test_a_green_peer_held_out_of_delivery_does_not_hold_the_next_place(self):
        tree = "a" * 40
        self.ended("anew", state="running", step="merge", line_pass=tree)
        self.checked("prior", 1, {"anew": tree})
        tail = self.checked("tail", 2, {"prior": tree})
        state = record.read_state(tail)
        self.assertEqual(menu.task_projection(state).reason, "waiting to merge")
        self.assertEqual(status.parked_line(state), "waiting to merge · 2nd in line to land on main")
        with record.record(config.RUNS / "anew") as current:
            current.update(state="pass", merged=True, finished_at=200200)
        task = menu.task_projection(state, now=200260)
        self.assertEqual((task.reason, task.since), ("waiting for an earlier change", None))
        self.assertEqual(status.parked_line(state, now=200260), f"{task.reason} · 2nd in line to land on main")

    def test_bad_dependencies_cannot_hide_a_good_one_or_a_stop(self):
        tree = "a" * 40
        head = self.checked("prior", 1)
        self.member("elsewhere", waiting_on={"line": ".merge-other.lock", "joined": 1, "land": tree})
        self.member("broken", waiting_on={"line": self.line, "land": tree})
        after = dict.fromkeys(("prior", "elsewhere", "broken", "../prior", "absent", "tail"), tree)
        state = record.read_state(self.checked("tail", 2, after))
        for project in (menu.task_projection, status.parked_line):
            with patch.object(status, "_landing_record", side_effect=record.StopRequested):
                with self.assertRaises(record.StopRequested):
                    project(state)
        self.assertEqual(menu.task_projection(state).reason, "waiting for an earlier change")
        with look.one_look():
            self.assertIn("1st in line", status.parked_line(record.read_state(head)))
            with record.record(head) as current:
                current.update(state="stopped")
            self.assertIn("waiting for an earlier change · 2nd in line", status.parked_line(state))
        self.assertEqual(menu.task_projection(state).reason, "waiting to merge")
        state["waiting_on"]["after"] = ["prior"]
        self.assertEqual(menu.task_projection(state).reason, "waiting to merge")
        self.assertIn("waiting to merge", status.parked_line(state))

    def test_place_counts_real_records_across_seats_without_opening_links(self):
        def green(name, joined, **wait):
            return self.member(name, owner=name, waiting_on={
                "line": self.line, "joined": joined, "land": name, **wait})

        parser, api, docs = green("parser", 0), green("api", 0), green("docs", 3)
        cli = green("cli", 1, after={"parser": "parser", "api": "api", "docs": "docs"})
        snapshot = [(d, record.read_state(d)) for d in (parser, api, docs, cli)]
        state = dict(snapshot)[cli]
        files = {os.stat(d / "run.json").st_ino: d.name for d, _ in snapshot}
        real_open = os.open

        def watch_open(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            if name := files.get(os.fstat(fd).st_ino):
                reads.append(name)
            return fd

        outside, external = self.root / "outside", self.root / "external.json"
        parser.rename(outside)
        parser.symlink_to(outside, target_is_directory=True)
        (api / "run.json").rename(external)
        (api / "run.json").symlink_to(external)
        docs.chmod(0o111)
        try:
            with parses() as reads, patch.object(os, "open", watch_open):
                note = status.parked_line(state)
            self.assertCountEqual(reads, ["docs", "cli"])
            self.assertIn("waiting for an earlier change · 2nd in line to land on main", note)
            self.assertEqual(menu.task_projection(state).reason, "waiting for an earlier change")
        finally:
            docs.chmod(0o700)

        docs.rename(self.root / "archived")
        with look.one_look({"runs": snapshot}), parses() as reads, patch.object(os, "open", watch_open):
            self.assertIn("2nd in line", status.parked_line(state))
            self.assertIs(record.runs(), snapshot)
            self.assertEqual(reads, [])
        self.assertIn("1st in line", status.parked_line(state))

    def test_links_swapped_in_during_the_read_never_supply_a_place(self):
        folder = self.member("folder", joined=1)
        file = self.member("file", joined=2) / "run.json"
        state = record.read_state(self.member("third", joined=3))
        moved, external = self.root / "moved", self.root / "external"
        original, opened = os.open, []
        outside = {(folder / "run.json").stat().st_ino, file.stat().st_ino}

        def swap(path, flags, *args, **kwargs):
            if path == folder:
                folder.rename(moved)
                folder.symlink_to(moved, target_is_directory=True)
            if path == "run.json" and os.path.samestat(os.fstat(kwargs["dir_fd"]), file.parent.stat()):
                file.rename(external)
                file.symlink_to(external)
            fd = original(path, flags, *args, **kwargs)
            opened.append(os.fstat(fd).st_ino)
            return fd

        with patch.object(os, "open", swap):
            self.assertIn("1st in line", status.parked_line(state))
        self.assertTrue(folder.is_symlink() and file.is_symlink())
        self.assertTrue(outside.isdisjoint(opened))

    def test_bad_siblings_do_not_hide_places_or_change_the_snapshot_mid_draw(self):
        self.member("bad-reds", joined=0, landing_reds="bad")
        self.member("bad-after", waiting_on={"line": self.line, "joined": 0, "land": "a", "after": []})
        self.member("bad-line", waiting_on={"line": ["broken"], "joined": 0})
        (self.member("bad-json") / "run.json").write_text("{")
        head = self.member("head", joined=1)
        second = record.read_state(self.member("second", joined=2))
        third = record.read_state(self.member("third", joined=3))
        with look.one_look():
            self.assertIn("2nd in line", status.parked_line(second))
            (head / "run.json").unlink()
            self.assertIn("3rd in line", status.parked_line(third))
        self.assertIn("2nd in line", status.parked_line(third))

    def test_listing_reuses_history_and_counts_a_delivery_rejoining_on_another_seat(self):
        self.ended("old")
        other = self.member("other", owner="tools", state="error", worktree=str(self.root),
                            waiting_on={"line": self.line, "joined": 2, "land": "a"})
        mine = self.member("mine", owner="docs", joined=1)
        original, real_reap, reads = record._parsed, status._reap, []

        def parsed(text):
            state = original(text)
            reads.append(state["run_id"])
            return state

        def reap(directory, state):
            with look.aside(), record.record(other) as current:
                current.update(state="running", finished_at=None)
            return real_reap(directory, state)

        with patch.object(config, "current_session", return_value="docs"), \
                patch.object(status, "_reap", reap), patch.object(record, "_parsed", parsed), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        self.assertIn("2nd in line", terminal.plain(out.getvalue()))
        self.assertEqual(reads.count("old"), 1)

        state = record.read_state(mine)
        self.member("later", joined=3)
        with record.record(mine) as current:
            current.update(state="pass", merged=True)
        self.assertIn("3rd in line", status.parked_line(state))

    def test_positions_see_a_green_verdict_written_after_the_listing_read(self):
        self.member("first", joined=1)
        mine = self.member("mine", joined=2)
        real_reap = status._reap

        def reap(directory, state):
            if directory == mine:
                # The lander writes from another process, outside this draw's look.
                with look.aside(), record.record(mine) as current:
                    current["waiting_on"]["land"] = "a"
            return real_reap(directory, state)

        for args in ([], [mine.name]):
            with record.record(mine) as current:
                current["waiting_on"].pop("land", None)
            with self.subTest(args=args), patch.object(status, "_reap", reap), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
                self.assertIn("waiting to merge <1m · 1st in line", terminal.plain(out.getvalue()))

    def test_a_line_without_a_readable_place_still_explains_the_wait(self):
        directory = self.member()
        state = record.read_state(directory)
        with patch.object(land, "line", side_effect=OSError):
            self.assertEqual(status.parked_line(state), "in line to land")
        state["waiting_on"]["land"] = "a" * 40
        record.save_state(directory, state)
        self.assertEqual(status.parked_line(state, now=200125),
                         "waiting to merge 2m · 1st in line to land on main")
        with patch.object(land, "line", side_effect=OSError):
            self.assertEqual(status.parked_line(state, now=200125), "waiting to merge 2m")

    def test_status_shows_the_place_and_target_and_the_menu_its_line(self):
        self.member("first", joined=10)
        self.member("second", joined=20)
        directory = self.member("third", joined=30, launched_session="seat")
        config.save_session(self.cfg, "seat", "fable", ["astra"])
        (config.STATE / "plan-seat.md").write_text("- [x] one\n- [ ] two\n- [ ] three\n")
        state = record.read_state(directory)
        sentence = "waiting · 3rd in line to land on main"
        for flags in ([], ["--plain"], ["--why"]):
            with self.subTest(flags=flags), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status([directory.name, *flags]), 0)
            self.assertIn(sentence, out.getvalue())
        session = {"name": "seat", "created": 1}
        answer = watch.session_state("seat", 200000, session=session, cfg=self.cfg,
                                     records=[(directory, state)], live={}, harness=None,
                                     auth_out={}, gh_out={}, token_out={}, previous={})
        self.assertEqual(answer["word"], "working")
        self.assertEqual(answer["reason"], sentence)
        with patch.object(menu, "seat_row_state", return_value=answer):
            info = menu.v5o_seat_info(self.cfg, 1, session, [(directory, state)], {}, {}, 200000)
        # working includes landing: its row keeps its line and counts the task landing, its
        # squares saying it lands (the owner's word of 19 Oct 2026)
        row = terminal.plain(menu.v5o_seat_blocks([info], 120)[0][0])
        self.assertRegex(row, r"● working +1 of 3 +1 task +━+╸?─+$")

    def test_job_follows_members_to_their_ending_including_after_merge(self):
        for after_merge in (False, True):
            for word, marks, expected in (
                    ("pass", {"merged": True}, "merged"),
                    ("pass", {"no_merge": True}, "passed"),
                    ("fail", {"verdict": "FAIL", "review": {}}, "failed"),
                    ("blocked", {"error": "cannot build this task", "review": {}}, "blocked"),
                    ("stopped", {"review": {}}, "stopped"),
                    ("not_needed", {"not_needed": "already fixed"}, "passed")):
                with self.subTest(after_merge=after_merge, ending=word):
                    directory = self.member(f"fix-{after_merge}-{word}-{expected}")
                    state = record.read_state(directory)
                    initial = {**state, "state": "pass", "merge_failed": True} if after_merge else state
                    record.save_state(directory, initial)
                    job_dir = config.JOBS / directory.name
                    job_dir.mkdir(parents=True)
                    task = {"name": "alpha", "state": "running", "run_id": directory.name}
                    job = {"tasks": [task], "opts": {}}

                    def finish(_seconds):
                        self.assertEqual(task["state"], "running")
                        self.assertNotIn("finished_at", task)
                        record.save_state(directory, {**state, "state": word, **marks})

                    def merge(_args):
                        record.save_state(directory, state)
                        return 1

                    with patch.object(jobs.time, "sleep", side_effect=finish) as sleep, \
                            patch.object(watch, "resume_waiting", side_effect=AssertionError("only the lander")), \
                            patch.object(run, "cmd_resume", side_effect=AssertionError("no replay")), \
                            patch.object(run, "cmd_merge", side_effect=merge):
                        jobs.job_ladder(self.cfg, job_dir, job, task, directory, initial, 1,
                                        lambda _: None, threading.Lock())
                    sleep.assert_called_once()
                    self.assertEqual(task["state"], expected)
                    self.assertNotIn("rerun_attempted", task)

    def test_executing_landing_batch_shows_working_and_test_note_until_check_ends(self):
        now = 200000
        first = self.member("first", joined=10, started_at=now - 900, launched_session="seat")
        second = self.member("second", joined=20, started_at=now - 900, launched_session="seat")
        config.save_session(self.cfg, "seat", "fable", ["astra"])
        members = (first, second)
        before_bytes = {d: (d / "run.json").read_bytes() for d in members}
        mine = [(d, record.read_state(d)) for d in members]
        ordinals = {first: "waiting · 1st in line to land on main",
                    second: "waiting · 2nd in line to land on main"}
        expected_note = f"running tests on {history.machine_name()} 2m"
        session = {"name": "seat", "created": 1}

        def draw(args):
            with patch.object(menu, "task_projection", wraps=menu.task_projection) as proj, \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
            return [terminal.plain(line) for line in out.getvalue().splitlines()], proj.call_count

        def seat_reason():
            ans = watch.session_state("seat", now, session=session, cfg=self.cfg, records=mine,
                                      live={}, harness=None, auth_out={}, gh_out={}, token_out={},
                                      previous={})
            return ans["reason"]

        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        with patch("time.time", return_value=now), \
                patch.object(terminal, "content_width", return_value=120):
            for d, s in mine:
                self.assertEqual(status.parked_line(s, d.name), ordinals[d])
                self.assertEqual(status.status_state_word(s), "waiting")
            with check_activity.prepare(mine):
                with patch("time.time", return_value=now - 120):
                    check_activity.on_child.get()(child.pid)
                # The command starts without waiting for the display writer.
                deadline = time.monotonic() + 10
                while not all(check_activity.running(d, s) for d, s in mine) and time.monotonic() < deadline:
                    time.sleep(0.01)
                try:
                    child.send_signal(signal.SIGSTOP)
                    self.assertTrue(os.WIFSTOPPED(os.waitpid(child.pid, os.WUNTRACED)[1]))
                    for d, s in mine:
                        self.assertFalse(check_activity.running(d, s))
                        self.assertEqual(status.status_state_word(s), "waiting")
                        self.assertEqual(status.parked_line(s, d.name), "tests suspended")
                finally:
                    child.send_signal(signal.SIGCONT)
                    os.waitpid(child.pid, os.WCONTINUED)
                rows = [terminal.plain(" ".join(lines)) for lines in status.status_rows(mine, 120)[1]]
                working_label = terminal.state_text("working")
                self.assertTrue(all(working_label in row and row.endswith(" 15m") for row in rows), rows)
                for d, s in mine:
                    self.assertEqual(status.parked_line(s, d.name), expected_note)
                    self.assertEqual(status.parked_line(s), expected_note)
                    self.assertEqual(status.status_state_word(s), "working")
                    self.assertEqual(status.status_state_word(s, owed=True), "needs you")
                self.assertEqual(seat_reason(), expected_note)
                for args, count in (([], 2), (["--why"], 2), ([first.name], 1), (["--plain"], 2)):
                    lines, calls = draw(args)
                    text = "\n".join(lines)
                    self.assertEqual(calls, count, args)
                    self.assertEqual(text.count(expected_note), count, (args, text))
                    for d in (first,) if args == [first.name] else members:
                        row = next(line for line in lines if line.startswith(d.name + " "))
                        self.assertIn("working", row)
                        self.assertNotIn("in line to land", text)
                        if args != ["--plain"]:
                            self.assertTrue(row.endswith(" 15m"), row)
                with patch.object(menu, "task_projection", wraps=menu.task_projection) as proj, \
                        redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status(["--json"]), 0)
                self.assertEqual(proj.call_count, 0)
                self.assertEqual([item["state"] for item in json.loads(out.getvalue())],
                                 ["waiting", "waiting"])
                for d in members:
                    self.assertEqual((d / "run.json").read_bytes(), before_bytes[d])
            rows = [terminal.plain(" ".join(lines)) for lines in status.status_rows(mine, 120)[1]]
            waiting_label = terminal.state_text("waiting")
            self.assertTrue(all(waiting_label in row for row in rows), rows)
            for d, s in mine:
                self.assertEqual(status.parked_line(s, d.name), ordinals[d])
                self.assertEqual(status.status_state_word(s), "waiting")
            self.assertEqual(seat_reason(), ordinals[second])
            for args in ([], ["--why"], ["--plain"]):
                lines, _ = draw(args)
                text = "\n".join(lines)
                for d in members:
                    self.assertIn(ordinals[d], text)
                    self.assertNotIn(expected_note, text)

    def test_specific_landing_waits_replace_ordinal_and_guard_paths_and_errors(self):
        now = 200000
        first = self.member("first", joined=10, started_at=now - 900)
        state = record.read_state(first)
        fixing = {**state, "waiting_on": {**state["waiting_on"], "fix": {"reason": "red"}}}
        record.save_state(first, fixing)
        with patch("time.time", return_value=now), \
                patch.object(terminal, "content_width", return_value=120):
            self.assertEqual(status.parked_line(fixing, first.name), "waiting for a fix <1m")
            for args in ([], ["--why"], ["--plain"]):
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status(args), 0)
                text = terminal.plain(out.getvalue())
                self.assertIn("waiting for a fix", text)
                self.assertNotIn("in line to land", text)
            record.save_state(first, state)
            capacity = menu.Task(2, "waiting", first.name, "waiting for test capacity", now - 120, now)
            with patch.object(menu, "task_projection", return_value=capacity):
                self.assertEqual(status.parked_line(state, first.name), "waiting for test capacity 2m")
                for args in ([], ["--why"], ["--plain"]):
                    with redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(status.cmd_status(args), 0)
                    text = terminal.plain(out.getvalue())
                    self.assertEqual(text.count("waiting for test capacity 2m"), 1, (args, text))
                    self.assertNotIn("in line to land", text)
            outside = self.root / "outside"
            outside.mkdir()
            link = config.RUNS / "escape-link"
            link.symlink_to(outside, target_is_directory=True)
            seen = []

            def record_dir(st, now=None, run_dir=None, **_kw):
                seen.append(run_dir)
                return menu.Task(2, "waiting", "x", "waiting to land", 10, 200000)

            with patch.object(menu, "task_projection", side_effect=record_dir):
                for bad_state, bad_id in ((state, "../outside"), ({**state, "run_id": "../outside"}, None),
                                          ({**state, "run_id": "escape-link"}, "escape-link")):
                    self.assertIn("in line to land on main", status.parked_line(bad_state, bad_id))
            link.unlink()
            self.assertEqual(seen, [None, None, None])
            moved = self.root / "moved"
            first.rename(moved)
            first.symlink_to(moved, target_is_directory=True)
            try:
                seen.clear()
                for args in ([], ["--why"], ["--plain"], [first.name]):
                    with patch.object(menu, "task_projection", side_effect=record_dir), \
                            redirect_stdout(io.StringIO()):
                        self.assertEqual(status.cmd_status(args), 0)
                self.assertEqual(seen, [None, None, None, None])
            finally:
                first.unlink()
                moved.rename(first)
            with patch.object(config, "RUNS", config.RUNS.parent / "runs" / ".." / "runs"):
                seen.clear()
                self.assertIn("in line to land on main", status.parked_line(state, first.name))
                with patch.object(menu, "task_projection", side_effect=record_dir):
                    status.parked_line(state, first.name)
                self.assertEqual(seen, [config.RUNS / first.name])
            with patch.object(menu, "task_projection", side_effect=RuntimeError("down")):
                self.assertEqual(status.status_state_word(state), "waiting")
                self.assertEqual(status.parked_line(state, first.name),
                                 "waiting · 1st in line to land on main")
                self.assertIn(terminal.state_text("waiting"),
                              terminal.plain(status.status_rows([(first, state)], 120)[1][0][0]))
                self.assertTrue(any("waiting · 1st in line to land on main" in terminal.plain(line)
                                    for line in status.status_details(first, state)))
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(status.cmd_status([]), 0)
                self.assertIn("waiting · 1st in line to land on main", terminal.plain(out.getvalue()))
            with patch.object(menu, "task_projection", side_effect=record.StopRequested):
                for call_fn in (
                        lambda: status.parked_line(state, first.name),
                        lambda: status.status_state_word(state),
                        lambda: status.status_rows([(first, state)], 120),
                        lambda: status.status_details(first, state),
                        lambda: status.cmd_status([])):
                    with self.assertRaises(record.StopRequested), redirect_stdout(io.StringIO()):
                        call_fn()

    def test_listing_computes_combined_line_once_across_priorities_errors_refreshes_and_damaged_lines(self):
        config.save_session(self.cfg, "lead", "fable", ["astra"])
        config.set_seat_first("lead", True)
        config.save_session(self.cfg, "peer", "fable", ["astra"])
        self.member("bad-list", waiting_on={"line": ["broken"], "joined": 0})
        self.member("bad-dict", waiting_on={"line": {"broken": 1}, "joined": 0})
        self.member("a-green", owner="peer", waiting_on={"line": self.line, "joined": 40, "land": "tree"})
        self.member("b-repair", joined=30, repair={"command": "pytest"})
        self.member("c-first", joined=20, launched_session="lead")
        self.member("d-plain", joined=10)
        def block(output, name):
            raw = output.splitlines()
            start = next(i for i, line in enumerate(raw) if terminal.plain(line).startswith(name + " "))
            end = next((i for i in range(start + 1, len(raw)) if not raw[i].startswith("  ")), len(raw))
            return terminal.plain("\n".join(raw[start:end]))

        with patch.object(land, "line", wraps=land.line) as lined, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        rendered = out.getvalue()
        lined.assert_called_once()
        self.assertNotIn("activity unavailable", terminal.plain(rendered))
        for name in ("bad-list", "bad-dict"):
            self.assertIn("in line to land", block(rendered, name))
            self.assertNotIn("in line to land on main", block(rendered, name))
        for name, place in (("a-green", "1st"), ("b-repair", "2nd"), ("c-first", "3rd"), ("d-plain", "4th")):
            self.assertIn(f"{place} in line to land on main", block(rendered, name))

        with patch.object(land, "line", side_effect=OSError("down")) as failing, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        failing.assert_called_once()
        self.assertNotIn("in line to land on main", terminal.plain(out.getvalue()))

        for name in ("bad-list", "bad-dict", "a-green", "b-repair", "c-first", "d-plain"):
            with record.record(config.RUNS / name) as current:
                current.update(state="pass", merged=True)
        self.member("r-ready", waiting_on={"line": self.line, "joined": 1, "land": "tree"})
        later = self.member("r-later", waiting_on={"line": self.line, "joined": 2, "land": "next"})
        other = self.member("r-other", waiting_on={"line": self.line, "joined": 3, "land": "third"})
        reap = status._reap

        def refresh(directory, state):
            if directory == other:
                with record.record(later) as current:
                    current["waiting_on"] = {"line": self.line, "joined": 2}
            return reap(directory, state)

        with patch.object(status, "_reap", refresh), patch.object(land, "line", wraps=land.line) as lined, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        rendered = out.getvalue()
        lined.assert_called_once()
        for name, place in (("r-ready", "1st"), ("r-other", "2nd"), ("r-later", "3rd")):
            self.assertIn(f"{place} in line to land on main", block(rendered, name))

    def test_green_only_draw_skips_unchecked_sort_and_git_including_when_member_leaves(self):
        config.session_path("tools").write_text("{}")
        check = config.TMP / update.PUT_BACK
        check.mkdir(exist_ok=True)
        (check / "handed").write_text(json.dumps({"seat": "tools", "at": 1, "told": True}))
        ready = self.member("a-ready", waiting_on={"line": self.line, "joined": 1, "land": "tree"})
        pending = self.member("b-pending", joined=10, owner="tools", repo=str(self.root))
        real_proj = menu.task_projection
        for label, ctx in (
                ("running tests", patch.object(check_activity, "running", return_value=("running tests", 199940))),
                ("waiting for test capacity", patch.object(
                    menu, "task_projection",
                    side_effect=lambda st, now=None, run_dir=None, **_kw: (
                        menu.Task(2, "waiting", pending.name, "waiting for test capacity", 199880, 200000)
                        if st.get("run_id") == pending.name else real_proj(st, now=now, run_dir=run_dir))))):
            with self.subTest(label=label), ctx, patch.object(land, "line", wraps=land.line) as lined, \
                    patch.object(gitcall, "git", return_value="") as git, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status([]), 0)
            text = terminal.plain(out.getvalue())
            self.assertIn(label, text)
            self.assertEqual(text.count("in line to land on main"), 1)
            self.assertIn("1st in line to land on main", text)
            lined.assert_called_once()
            git.assert_not_called()

        stale_ready = record.read_state(ready)
        self.member("c-peer", owner="other", waiting_on={"line": self.line, "joined": 5, "land": "peer"})
        with record.record(ready) as current:
            current.update(state="pass", merged=True)
        with patch.object(gitcall, "git", return_value="") as git:
            self.assertEqual(status.parked_line(stale_ready), "waiting to merge <1m · 3rd in line to land on main")
            git.assert_not_called()

        pending_state = record.read_state(pending)
        self.member("d-earlier", joined=2)
        with patch.object(update, "first_place",
                          side_effect=lambda st: st.get("run_id") == pending.name) as first_place:
            self.assertEqual(status.parked_line(pending_state), "waiting · 2nd in line to land on main")
            self.assertTrue(first_place.called)

    def test_session_draw_freezes_continuing_delivery_membership_across_green_and_full_lookups(self):
        tree = self.root / "delivery"
        tree.mkdir()
        self.member("prior", owner="other", state="running", finished_at=None, worktree=str(tree),
                    waiting_on={"line": self.line, "joined": 1, "land": "old"})
        ready = self.member("ready", owner="docs",
                            waiting_on={"line": self.line, "joined": 2, "land": "next", "after": {"prior": "old"}})
        pending = self.member("pending", owner="api", joined=3)
        runs = record.runs_now()
        ready_state, pending_state = record.read_state(ready), record.read_state(pending)
        with look.one_look({"runs": runs}), patch.object(land, "_continues", wraps=land._continues) as cont:
            self.assertIn("2nd in line", status.parked_line(ready_state))
            tree.rmdir()
            self.assertIn("3rd in line", status.parked_line(pending_state))
            cont.assert_called_once()
        with look.one_look({"runs": runs}), patch.object(land, "_continues", wraps=land._continues) as cont:
            self.assertIn("1st in line", status.parked_line(ready_state))
            tree.mkdir()
            self.assertIn("2nd in line", status.parked_line(pending_state))
            cont.assert_called_once()
        with look.one_look({"runs": runs}):
            self.assertIn("2nd in line", status.parked_line(ready_state))
            self.assertIn("3rd in line", status.parked_line(pending_state))

if __name__ == "__main__":
    unittest.main(verbosity=2)
