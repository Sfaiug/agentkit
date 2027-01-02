"""What a bar shows is named on the bar, so a write that would tell the same does not happen:
what the answer key cannot see from outside.  Runs tmux itself, on a server of its own.
"""

import fcntl
import os
import re
import select
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from fixtures.sandbox import Sandbox
from agentkit import config, gitcall, look, menu, orch, record, statusbar, terminal, watch
from agentkit.guard import commands

SEATS = ("acme", "beta", "gamma")


class NamesWhatItTold(Sandbox):
    def setUp(self):
        super().setUp()
        if not shutil.which("tmux"):
            self.skipTest("tmux not installed")
        # a short directory of its own: a socket path has a length limit
        sockets = tempfile.mkdtemp(prefix="ak", dir="/tmp")
        self.addCleanup(shutil.rmtree, sockets, ignore_errors=True)
        self.stack.enter_context(patch.dict(os.environ, {
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TMUX_TMPDIR": sockets,
            orch.SOCKET_ENV: "told"}))
        os.environ.pop("TMUX", None)
        self.addCleanup(subprocess.run, ["tmux", "-L", "told", "kill-server"],
                        env={**os.environ, "TMUX_TMPDIR": sockets}, capture_output=True)
        self.tmux = orch.tmux_out
        self.calls, self.refused = [], None
        self.ids = {}
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.logged))
        self.stack.enter_context(patch.object(orch, "processes", return_value={}))
        for name in SEATS:
            self.start_seat(name)
            watch.seat_write(name, word="idle", reason="", word_since=None)
        self.look()
        self.calls.clear()
        self.marker = config.STATE / "statusbar.lock"
        os.utime(self.marker, (300, 300))

    def start_seat(self, name):
        rc, sid = self.tmux("new-session", "-d", "-s", name, "-P", "-F", "#{session_id}", "sleep 600")
        self.assertEqual(rc, 0)
        self.ids[name] = sid
        self.assertEqual(self.tmux("set-option", "-t", f"={name}:", orch.MARK, "1")[0], 0)

    def end_server(self):
        """End the server so that the next start, on the same socket path, makes a new one.
        `kill-server` returns before the server exits, and a pane's child forked but not yet
        through its exec holds the listening socket even after that: a client that reaches
        either fails with `server exited unexpectedly`."""
        rc, out = self.tmux("display-message", "-p", "#{pid} #{socket_path}")
        self.assertEqual(rc, 0)
        pid, path = out.split(" ", 1)
        server = os.pidfd_open(int(pid))
        try:
            self.assertEqual(self.tmux("kill-server")[0], 0)
            self.assertTrue(select.select([server], [], [], 60)[0], "tmux server still up")
        finally:
            os.close(server)
        Path(path).unlink(missing_ok=True)

    def logged(self, *args, **kw):
        self.calls.append(args)
        for at in range(len(args)):
            if args[at:at + 2] == self.refused:     # what came before it landed, and tmux stopped
                if at > 2:
                    self.tmux(*args[:at - 3])
                return 1, "refused"
        return self.tmux(*args, **kw)

    def look(self, word="idle"):
        for name in SEATS:
            statusbar._write(name, word)

    def option(self, name, option):
        return self.tmux("show-options", "-qv", "-t", f"={name}:", option)[1]

    def written(self):
        return {command[2] for args in self.calls for command in commands(args)
                if command[0] == "set-option"}

    def told(self):
        return next(row[3] for row in statusbar.sessions() if row[1] == "acme")

    def set_home(self, name, path, check=True):
        rc = self.tmux("set-environment", "-t", f"={name}:", "HOME", str(path))[0]
        return self.assertEqual(rc, 0) if check else rc

    def test_only_tasks_change_and_normal_redress_agrees_at_every_width(self):
        rec = statusbar.reconcile_tasks
        skip = (*statusbar.WHYS, statusbar.TOLD, statusbar.SENTENCE)
        untouched = lambda: [l for l in self.tmux("show-options", "-t", "=acme:")[1].splitlines()
                             if l.split()[0] not in skip]
        text = """Choose: 'a', "$HOME", #{session_name} } #[red] %1 %% \\;"""
        answer = dict(word="needs you", question=True, in_turn=True, reason=text)
        statusbar.redress(dict(name="acme"), answer, mine=[])
        before, first = untouched(), self.option("acme", statusbar.SENTENCE)
        tasks = [menu.Task(1, "moving", "fix-api", text * 400)] * 8
        wanted = {"acme": tasks}
        with look.one_look():
            self.assertFalse(rec({"acme": [(0, "waiting")]}, wanted.get))
            after = self.option("acme", statusbar.SENTENCE)
            self.assertNotEqual(after, first)
            self.assertEqual((untouched(), after.split(":", 1)[1]),
                             (before, first.split(":", 1)[1]))
            self.assertEqual([self.option("acme", k) for k in statusbar.WHYS],
                             [said.strip() for said in statusbar.whys(
                                 dict(name="acme", word="needs you", sentence=text, tasks=tasks))])
            self.calls.clear()
            self.assertEqual((rec(wanted, self.fail), [c[0] for c in self.calls]),
                             (True, ["list-sessions"]))
        with patch.object(menu, "own_tasks", return_value=tasks):
            statusbar.redress(dict(name="acme"), answer, mine=[])
        self.assertFalse(self.written())
        with patch.object(terminal, "colour", return_value="abcdef"):
            self.assertFalse(rec(wanted, wanted.get))
            self.assertIn("#abcdef", self.option("acme", statusbar.WHY))
        self.assertEqual((rec({}, lambda _: []), self.option("acme", statusbar.WHY),
                          rec({}, self.fail)), (False, orch.tmux_text(text), True))

    def test_a_look_alone_draws_an_older_bar_in_this_layout(self):
        statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        task = [(0, "moving")]
        drawn = {statusbar.LEFT: dict(statusbar.layout())[statusbar.LEFT],
                 **dict(zip(statusbar.WHYS, map(str.strip, statusbar.whys({"name": "acme", "tasks": task}))))}
        for option in drawn:
            self.tmux("set-option", "-t", "=acme:", option, "  ■□□")
        self.assertFalse(statusbar.reconcile_tasks({"acme": task}, lambda _: task))
        self.assertEqual({option: self.option("acme", option) for option in drawn}, drawn)

    def test_a_failed_read_leaves_its_bar_unconfirmed_and_the_next_one_can_draw(self):
        rec = statusbar.reconcile_tasks
        self.start_seat("scratch")   # a launch mark alone is no bar
        self.assertEqual(self.tmux("new-session", "-d", "-s", "plain", "sleep 600")[0], 0)
        tasks = [menu.Task(2, "moving", "fix-api", "checking health")]
        for name in SEATS:
            statusbar.redress(dict(name=name), dict(word="working"), mine=[])
        read = Mock(side_effect=[OSError, None, tasks])
        wanted = dict.fromkeys((*SEATS, "scratch", "plain"), tasks)
        self.calls.clear()
        with patch.object(orch, "processes", return_value=None), \
                config.notify_path("acme").with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse(rec(wanted, read))
        self.assertEqual((read.call_args_list, [a[0] for a in self.calls],
                          self.option("plain", statusbar.TOLD)),
                         ([call(n) for n in SEATS], ["list-sessions", "source-file"], ""))
        self.assertTrue(statusbar.told_tasks(self.option("gamma", statusbar.TOLD), tasks))
        with patch.object(statusbar.update, "publishes", return_value=False):
            self.assertFalse(rec(wanted, wanted.get))
        self.assertTrue(all(statusbar.told_tasks(self.option(n, statusbar.TOLD), [])
                            for n in ("acme", "beta")))
        with patch.object(orch, "tmux_out", return_value=(1, "")):
            self.assertFalse(rec({}, read))
        for stop in (record.StopRequested, gitcall.Stopped):
            with self.assertRaises(stop):
                rec(wanted, Mock(side_effect=stop))

    def test_a_partial_refresh_keeps_visible_widths_clean_and_can_be_repaired(self):
        rec = statusbar.reconcile_tasks
        config.save_session(self.cfg, "acme", "fable", ["fable"])
        question, seat = "Choose the release target before deployment?", {"name": "acme"}
        watch.seat_write("acme", word="needs you", reason=question, word_since=None)
        statusbar.redress(seat, {"word": "needs you", "reason": question}, mine=[])
        before, first = self.marker.stat().st_mtime_ns, self.option("acme", statusbar.SENTENCE)
        wanted = {"acme": [menu.Task(2, "moving", "fix-api", "checking deployment")]}

        def interrupted(_):
            with patch.object(statusbar, "WHYS", (*statusbar.WHYS[:-1], "invalid-option")):
                self.assertFalse(rec(wanted, wanted.get))
            return []

        interrupted("acme")
        partial = self.option("acme", statusbar.SENTENCE)
        self.assertNotEqual(partial, first)
        self.assertEqual((partial.split(":", 1)[1], self.told()), (first.split(":", 1)[1], ""))
        self.assertGreater(self.marker.stat().st_mtime_ns, before)
        # Even a button press restoring a non-empty TOLD sees no temporary stamp in any width.
        seen, left = [], self.option("acme", statusbar.LEFT).replace("#{client_width}", "100")
        with patch.object(orch, "find", return_value=seat), patch.object(watch, "announce_state"), \
                patch.object(menu, "seat_records", side_effect=lambda _: (
                    seen.append(self.tmux("display-message", "-p", "-t", "=acme:", left)[1]),
                    [])[1]):
            statusbar.press("acme", "pause")
        self.assertTrue(len(seen) == 1 and question in seen[0])
        interrupted("acme")
        self.assertEqual((rec({}, interrupted), self.told()), (False, ""))
        self.assertIn(" 1 ", self.option("acme", statusbar.UNDER))
        self.marker.unlink()
        with patch.object(watch, "seat_read", side_effect=OSError):
            self.assertFalse(rec({}, lambda _: []))
        self.assertTrue(statusbar.told_tasks(self.told(), []))
        interrupted("acme")
        self.assertFalse(rec({}, lambda _: (setattr(self, "refused", (self.ids["beta"], statusbar.TOPS[1])),
                                            statusbar._write("beta", "working"), [])[2]))
        self.assertIn("working", self.option("beta", statusbar.TOP))
        self.assertEqual((statusbar.told_tasks(self.told(), []),
                          self.option("acme", statusbar.WHY)), (True, question))
        # An interrupted long sentence write cannot replace the whole question.
        long_answer = dict(word="needs you", reason="Review this. " * 1500 + "Merge now?")
        self.refused = None
        statusbar.redress(seat, long_answer, mine=[])
        self.refused = ("-a", "-t")
        statusbar.redress(seat, long_answer, mine=[("fix-api", {"state": "running"})])
        self.assertEqual((rec({}, lambda _: []), self.told(), self.option("acme", statusbar.WHY)),
                         (False, "", long_answer["reason"]))

    def test_a_rename_newer_bar_or_changed_home_during_read_cancels_the_write(self):
        rec, task, moved = statusbar.reconcile_tasks, [menu.Task(0, "moving", "fix-api", "ok")], []
        for name in SEATS:
            statusbar.redress(dict(name=name), dict(word="working"), mine=[])
        wanted = dict.fromkeys(SEATS, task)

        def read(name):
            if name == "acme":
                moved.append(self.tmux("rename-session", "-t", "=acme:", "moved")[0])
                self.start_seat(name)
            elif name == "beta":
                statusbar.redress(dict(name=name), dict(word="idle", reason="Ready"), mine=[])
                statusbar.redress(dict(name=name), dict(word="working"), mine=[])
            else:
                moved.append(self.set_home("gamma", str(self.root) + " ", False))
            return task

        self.assertEqual((rec(wanted, read), moved, self.told(),
                          self.option("beta", statusbar.WHY)), (False, [0, 0], "", ""))
        self.assertTrue(all(statusbar.told_tasks(self.option(n, statusbar.TOLD), [])
                            for n in ("moved", "beta", "gamma")))
        # A later task-only refresh restoring identical text invalidates a delayed read too.
        self.assertFalse(rec({"beta": task}, lambda _: (
            rec({"beta": task}, lambda _: task), rec({"beta": []}, lambda _: []), task)[2]))
        self.assertTrue(statusbar.told_tasks(self.option("beta", statusbar.TOLD), []))
        self.set_home("beta", str(self.root) + ":")
        self.assertTrue(rec(wanted, self.fail))
        # A restarted server can reuse the same id, name, and digest; pid still blocks it.
        with patch.object(os, "urandom", lambda n: bytes(n)):
            self.end_server()
            self.start_seat("acme")
            statusbar.redress(dict(name="acme"), dict(word="working"), mine=[])
            original, restarted = self.told(), []
            self.assertFalse(rec({"acme": task}, lambda n: (
                self.end_server(), self.start_seat(n),
                statusbar.redress(dict(name=n), dict(word="working"), mine=[]),
                restarted.append(self.told()), task)[4]))
            self.assertEqual((restarted, self.told()), ([original], original))

    def test_the_last_home_keeps_its_colon_and_trailing_space_and_can_move_during_read(self):
        rec, alias, task = statusbar.reconcile_tasks, self.root / "current: ", [(0, "moving")]
        alias.symlink_to(self.root)
        self.set_home("gamma", alias)
        statusbar.redress(dict(name="gamma"), dict(word="working"), mine=[])
        wanted = {"gamma": task}
        with patch.dict(os.environ, HOME=str(alias).rstrip()):
            self.assertEqual((statusbar.sessions(), rec(wanted, self.fail)), (None, True))
        with patch.dict(os.environ, HOME=str(alias)):
            self.assertEqual((rec(wanted, wanted.get), rec(wanted, self.fail)), (False, True))
        self.assertFalse(rec({}, lambda _: (alias.unlink(), alias.symlink_to(config.STATE), [])[2]))
        self.assertEqual(alias.resolve(), config.STATE.resolve())
        self.assertTrue(statusbar.told_tasks(self.option("gamma", statusbar.TOLD), task))
        # Multiline HOME values neither split a listing nor get folded by source-file quoting.
        for name, suffix, trimmed in (("acme", "\n ", "\n"), ("beta", "\\\n", "")):
            statusbar.redress(dict(name=name), dict(word="idle", reason="Ready"), mine=[])
            local, foreign, moved = self.root / (name + suffix), self.root / (name + trimmed), []
            local.symlink_to(self.root)
            foreign.mkdir()
            self.set_home(name, local)
            self.assertFalse(rec({name: task}, lambda n: (
                moved.append(self.set_home(name, foreign, False)), task)[1] if n == name else None))
            self.assertEqual((moved, self.option(name, statusbar.WHY)), ([0], "Ready"))
            self.set_home(name, local)
            self.assertFalse(rec({name: task}, lambda _: task))
            self.assertTrue(statusbar.told_tasks(self.option(name, statusbar.TOLD), task))
        (self.root / "current").symlink_to(self.root)
        (foreign := self.root / "current\n").mkdir()
        for name in SEATS:
            self.set_home(name, foreign)
        self.assertEqual((statusbar.sessions(), rec(wanted, self.fail)), (None, True))

    def test_tasks_match_the_drawn_ones_by_how_many_are_where_alone(self):
        task = menu.Task(2, "moving", "fix-api", "checking health", 50, 130)
        pair = (2, "moving")
        with patch.object(menu, "seat_tasks", return_value=[task, pair]) as project:
            statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        project.assert_called_once_with("acme", [])
        self.assertGreater(self.marker.stat().st_mtime, 300)
        self.assertIn(" 2 ", self.option("acme", statusbar.WHY))
        told = self.told()
        same = menu.Task(2, "moving", "another", "running tests", 60, 1450)
        for unchanged in [same, pair], [pair, task]:
            self.assertTrue(statusbar.told_tasks(told, unchanged))
        stuck = menu.Task(2, "waiting", "fix-api", "waiting for login")
        stuck.stuck = True
        for changed in [task], [task, (1, "moving")], [task, (2, "waiting")], [task, stuck]:
            self.assertFalse(statusbar.told_tasks(told, changed))
        with patch.object(menu, "own_tasks", return_value=[same, pair]) as project:
            statusbar.redress({"name": "acme"}, {"word": "needs you", "reason": "Pick"}, mine=[])
        project.assert_called_once_with([])
        changed = self.told()
        self.assertNotEqual(told, changed)
        self.assertTrue(statusbar.told_tasks(changed, [task, pair]))

    def test_an_empty_list_needs_a_complete_task_digest_too(self):
        def draw():
            statusbar.redress({"name": "acme"}, {"word": "idle", "reason": "Ready"}, records=[])

        draw()
        told = self.told()
        self.assertTrue(statusbar.told_tasks(told, []))
        corrupt = ("0" if told[0] != "0" else "1") + told[1:]
        for unknown in ("", None, "a" * 16, told[:-1], corrupt, told + "0"):
            self.assertFalse(statusbar.told_tasks(unknown, []))
        os.utime(self.marker, (400, 400))
        draw()
        self.assertEqual(self.marker.stat().st_mtime, 400)
        statusbar._tell("acme", [("=acme:", statusbar.OPTIONS, "menu")])
        self.assertGreater(self.marker.stat().st_mtime, 400)
        self.assertFalse(statusbar.told_tasks(self.told(), []))

    def test_a_display_error_proves_nothing_and_a_stop_propagates(self):
        statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        told = self.told()
        with patch.object(statusbar, "_task_text", side_effect=OSError):
            self.assertFalse(statusbar.told_tasks(told, []))
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(statusbar, "_task_text", side_effect=stop), self.assertRaises(stop):
                statusbar.told_tasks(told, [])

    def test_each_seat_advances_the_stamp_even_in_one_clock_tick(self):
        stamp = self.marker.stat().st_mtime_ns
        with patch("time.time_ns", return_value=stamp), look.one_look():
            for name in SEATS:
                statusbar.redress({"name": name}, {"word": "working"}, records=[])
                stamp += 1
                self.assertEqual(self.marker.stat().st_mtime_ns, stamp)

    def test_the_task_digest_fits_both_the_batch_and_the_tmux_message(self):
        # Near the batch limit the click should still fit. Near tmux's own limit
        # the seat's own options should still travel together.
        self.start_seat("api-ui")
        statusbar.dress("api-ui")
        self.start_seat("new-project")
        for name, count, reason, calls in (("new-project", 16, "building", 2),
                                           ("api-ui", 20, "running tests", 3)):
            tasks = [menu.Task(0, "moving", "fix-api", reason, 1, 70)]
            tasks.extend(menu.Task(0, "waiting", f"fix-{i}", "waiting for a slot", 1, 70)
                         for i in range(count - 1))
            self.calls.clear()
            with patch.object(menu, "seat_tasks", return_value=tasks):
                statusbar.redress({"name": name}, {"word": "working"}, records=[])
            self.assertLessEqual(len(self.calls), calls, name)
            self.assertIn(" 1 ", self.option(name, statusbar.WHY))
            self.assertTrue(statusbar.told_tasks(self.option(name, statusbar.TOLD), tasks))

    def test_a_pass_over_bars_that_stayed_lists_once_and_writes_nothing(self):
        self.assertEqual(self.tmux("new-session", "-d", "-s", "by-hand", "sleep 600")[0], 0)
        with patch.object(statusbar.fcntl, "flock") as lock, look.one_look():
            self.look()
        lock.assert_not_called()
        # one ask of whose tag each stranger holds, and one of what its panes run
        self.assertEqual([args[0] for args in self.calls],
                         ["list-sessions", "source-file", "list-panes"])

    def test_a_recount_writes_only_the_bars_whose_right_end_moved(self):
        watch.seat_write("beta", word="needs you", reason="", word_since=None)
        statusbar.retell({"name": "beta"})
        self.assertEqual(self.written(), {self.ids["acme"], self.ids["gamma"]})
        self.assertEqual(self.marker.stat().st_mtime, 300)
        self.assertIn("1 other needs you", self.option("acme", statusbar.NEED))
        self.calls.clear()
        self.look()      # each own options' digest is true still, and each right end's
        self.assertEqual(self.written(), set())

    def test_a_mark_turned_is_told_once_with_the_same_word(self):
        config.save_session(self.cfg, "acme", "fable", ["fable"])
        config.set_seat_first("acme", True)
        self.look()
        self.assertEqual(self.written(), {self.ids["acme"]})
        self.assertIn("■", self.option("acme", statusbar.OPTIONS))
        self.calls.clear()
        self.look()
        self.assertEqual(self.written(), set())

    def test_a_word_that_moves_mid_pass_is_read_by_the_write_after_it(self):
        with look.one_look():
            statusbar._write("acme", "idle")
            watch.seat_write("beta", word="needs you", reason="", word_since=None)
            statusbar._write("gamma", "working")
        self.assertIn("1 other needs you", self.option("gamma", statusbar.NEED))

    def test_a_cached_listing_cannot_write_a_reused_id_in_another_home(self):
        with look.one_look():
            statusbar._write("acme", "idle")
            old = self.ids["acme"]
            self.end_server()
            self.start_seat("acme")
            self.assertEqual(self.ids["acme"], old)
            self.set_home("acme", config.STATE)
            self.start_seat("beta")
            watch.seat_write("beta", word="needs you", reason="", word_since=None)
            before = self.tmux("show-options", "-t", "=acme:")
            statusbar._write("acme", "working", every=True)
        self.assertEqual(self.tmux("show-options", "-t", "=acme:"), before)

    def unchanged_while_waiting(self, change):
        def waiting(*_args):
            change()
            before.append(self.tmux("show-options", "-t", "=other:"))

        before = []
        with patch.object(fcntl, "flock", waiting):
            statusbar._write("acme", "working")
        self.assertEqual([self.tmux("show-options", "-t", "=other:")], before)

    def test_a_rename_while_waiting_for_the_lock_keeps_the_new_bar(self):
        def rename():
            self.assertEqual(self.tmux("rename-session", "-t", "=acme:", "other")[0], 0)

        self.unchanged_while_waiting(rename)

    def test_a_restart_while_waiting_for_the_lock_keeps_the_foreign_bar(self):
        def restart():
            self.end_server()
            self.start_seat("other")
            self.assertEqual(self.ids["acme"], self.ids["other"])
            self.set_home("other", config.STATE)

        self.unchanged_while_waiting(restart)

    def test_news_never_schedules_a_pulse_for_a_future_or_foreign_bar(self):
        for name in ("beta", "gamma"):
            self.assertEqual(self.tmux("kill-session", "-t", f"={name}")[0], 0)
        with look.one_look():
            statusbar.retell({"name": "acme"}, news=True)
            self.set_home("acme", config.STATE)
            statusbar.retell({"name": "acme"}, news=True)
        with look.one_look():
            self.start_seat("beta")
            self.start_seat("gamma")
            statusbar.retell({"name": "beta"}, news=True)
        self.assertFalse(any(statusbar.NEWS in args for args in self.calls))

    def test_a_name_reused_after_the_last_listing_gets_neither_part_of_the_bar(self):
        write = orch.tmux_options

        def replace(*args, **kw):
            self.assertEqual(self.tmux("kill-session", "-t", "=acme")[0], 0)
            self.start_seat("acme")
            self.set_home("acme", config.STATE)
            before = self.tmux("show-options", "-t", "=acme:")
            write(*args, **kw)
            self.assertEqual(self.tmux("show-options", "-t", "=acme:"), before)

        watch.seat_write("beta", word="needs you", reason="", word_since=None)
        with patch.object(orch, "tmux_options", replace), look.one_look():
            statusbar._write("acme", "working", every=True)
        self.assertIn("1 other needs you", self.option("gamma", statusbar.NEED))

    def test_own_options_refused_part_way_come_right_on_the_next_look_whatever_it_says(self):
        self.refused = (self.ids["acme"], statusbar.TOPS[1])
        self.look("working")
        self.assertIn("working", self.option("acme", statusbar.TOP))
        self.refused = None
        self.look()      # what it told before the refused one, whose digest it had
        self.assertIn("idle", self.option("acme", statusbar.TOP))

    def test_a_redress_refused_after_the_squares_advances_the_stamp_and_leaves_no_digest(self):
        statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        before = self.marker.stat().st_mtime_ns
        self.refused = (self.ids["acme"], statusbar.KEY)
        tasks = [(1, "moving")]
        with patch.object(menu, "seat_tasks", return_value=tasks):
            statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        self.assertIn(statusbar._task_text(tasks), self.option("acme", statusbar.WHY))
        self.assertEqual(self.told(), "")
        self.assertGreater(self.marker.stat().st_mtime_ns, before)

        # The second interrupted redress leaves even the squares as they were.
        for _ in range(2):
            self.assertFalse(statusbar.reconcile_tasks({"acme": tasks}, lambda n: (
                statusbar.redress({"name": n}, {"word": "working"}, records=[]), tasks)[1]))
            self.assertEqual((self.option("acme", statusbar.WHY), self.told()), ("", ""))
        self.refused = None
        statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        self.assertEqual(self.option("acme", statusbar.WHY), "")
        self.assertTrue(statusbar.told_tasks(self.told(), []))

    def test_a_transient_marker_error_still_advances_the_stamp(self):
        for operation, name in (("fstat", "acme"), ("utime", "beta")):
            original = getattr(os, operation)
            before = self.marker.stat().st_mtime_ns
            failed = False

            def once(fd, *args, **kw):
                nonlocal failed
                if not failed and isinstance(fd, int) and os.path.samefile(fd, self.marker):
                    failed = True
                    raise OSError("temporary marker error")
                return original(fd, *args, **kw)

            with self.subTest(operation), patch.object(os, operation, once):
                statusbar.redress({"name": name}, {"word": "working"}, mine=[])
                self.assertTrue(failed)
                self.assertGreater(self.marker.stat().st_mtime_ns, before)

    def test_a_failed_timestamp_cannot_hide_a_stop_during_the_write(self):
        with patch.object(orch, "tmux_options", side_effect=record.StopRequested), \
                patch.object(os, "utime", side_effect=OSError) as touch:
            with self.assertRaises(record.StopRequested):
                statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
            with self.assertRaises(record.StopRequested):
                statusbar.dress("acme")
        self.assertEqual(touch.call_count, 4)

    def test_a_right_end_refused_part_way_comes_right_on_the_next_look_whatever_it_says(self):
        self.refused = (self.ids["acme"], statusbar.FOLD)
        watch.seat_write("beta", word="needs you", reason="", word_since=None)
        statusbar.retell({"name": "beta"})
        self.assertIn("1 other needs you", self.option("acme", statusbar.NEED))
        self.refused = None
        watch.seat_write("beta", word="idle", reason="", word_since=None)
        self.look()
        self.assertEqual(self.option("acme", statusbar.NEED), "")

    def test_hidden_sentence_identifies_each_write_and_precedes_task_text(self):
        def parse(raw):
            match = re.fullmatch(r"\+([0-9a-f]{16}):(\d+):(.*)", raw, re.DOTALL)
            return (match[1], match[3]) if match and int(match[2]) == len(match[3]) else None

        def draw(answer, tasks):
            with patch.object(menu, "own_tasks", return_value=tasks):
                statusbar.redress({"name": "acme"}, answer, mine=[])

        self.assertNotIn(statusbar.SENTENCE, "".join(statusbar.FORMATS) + statusbar._left()
                         + statusbar.bindings())
        answer = {"word": "needs you", "reason": "Choose: a fix #42;"}
        escaped = orch.tmux_text(answer["reason"])
        self.calls.clear()
        draw(answer, [])
        first = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(parse(first)[1], escaped)
        for cut in range(len(first)):
            self.assertIsNone(parse(first[:cut]))
        order = [cmd[3] for args in self.calls for cmd in commands(args)
                 if cmd[:3] == ["set-option", "-t", self.ids["acme"]]]
        self.assertEqual((order[0], order[-1]), (statusbar.TOLD, statusbar.TOLD))
        self.assertLess(order.index(statusbar.SENTENCE), min(order.index(k) for k in statusbar.WHYS))

        self.calls.clear()
        draw(answer, [])
        self.assertEqual(self.written(), set())
        self.assertEqual(self.option("acme", statusbar.SENTENCE), first)

        task = menu.Task(2, "moving", "fix-api", "checking health", 9950, 10000)
        self.refused = (self.ids["acme"], statusbar.KEY)
        draw(answer, [task])
        partial = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(self.told(), "")
        self.assertNotEqual(partial, first)
        self.assertEqual(parse(partial)[1], escaped)
        self.assertIn(" 1 ", self.option("acme", statusbar.WHY))

        draw(answer, [])
        again = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(self.told(), "")
        self.assertNotEqual(again, partial)
        self.assertEqual(parse(again)[1], escaped)

        self.refused = (self.ids["acme"], statusbar.TOPS[1])
        draw({"word": "needs you", "reason": "Other"}, [task])
        self.assertEqual(self.told(), "")
        self.assertEqual(self.option("acme", statusbar.SENTENCE), again)
        self.assertNotIn(" 1 ", self.option("acme", statusbar.WHY))

        self.refused = None
        draw(answer, [])
        self.assertTrue(statusbar.told_tasks(self.told(), []))
        done = self.option("acme", statusbar.SENTENCE)
        self.assertNotIn(done, {first, partial, again})
        self.assertEqual(parse(done)[1], escaped)

        # Empty sentences, including a hidden question, still get a fresh write id.
        draw({"word": "needs you", "question": "Pick?", "reason": "Pick?"}, [])
        hidden = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(parse(hidden)[1], "")
        self.assertEqual(self.option("acme", statusbar.WHY), "")
        draw({"word": "needs you", "question": "Pick?", "reason": "Pick?"}, [task])
        hidden_with_task = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(parse(hidden_with_task)[1], "")
        self.assertNotEqual(hidden_with_task, hidden)
        draw({"word": "needs you", "question": "Pick?", "reason": "Pick?", "in_turn": True}, [])
        self.assertEqual(parse(self.option("acme", statusbar.SENTENCE))[1], "Pick?")

        statusbar.dress("acme")
        self.assertEqual(self.option("acme", statusbar.SENTENCE), "")

    def test_shared_whys_and_seat_digest_match_a_task_only_refresh(self):
        answer = {"word": "needs you", "reason": "Choose a fix #42"}
        with patch.object(menu, "own_tasks", return_value=[]):
            statusbar.redress({"name": "acme"}, answer, mine=[])
        seat_digest = self.told().split(".", 1)[0]
        sentence = self.option("acme", statusbar.SENTENCE)
        _, size, saved = sentence.split(":", 2)
        self.assertEqual(int(size), len(saved))

        fresh = [menu.Task(2, "moving", "fix-api", "checking health", 50, 130), (1, "waiting")]
        versions, drawn, _ = statusbar._whys({"name": "acme", "tasks": fresh}, saved)
        rendered = {key: statusbar._indent(version) for key, version in zip(statusbar.WHYS, versions)}
        refreshed = statusbar._with_tasks(seat_digest, drawn)
        self.assertTrue(statusbar.told_tasks(refreshed, fresh))
        self.assertFalse(statusbar.told_tasks(refreshed, []))

        with patch.object(menu, "own_tasks", return_value=fresh):
            statusbar.redress({"name": "beta"}, answer, mine=[])
        exact = lambda name, key: self.tmux(
            "display-message", "-p", "-t", f"={name}:", f"|#{{{key}}}|")[1][1:-1]
        self.assertEqual(rendered, {key: exact("beta", key) for key in statusbar.WHYS})

        for key, value in (*rendered.items(), (statusbar.TOLD, refreshed)):
            self.assertEqual(self.tmux("set-option", "-t", "=acme:", key, value)[0], 0)
        self.calls.clear()
        with patch.object(menu, "own_tasks", return_value=fresh):
            statusbar.redress({"name": "acme"}, answer, mine=[])
        self.assertEqual(self.written(), set())
        self.assertEqual(self.option("acme", statusbar.SENTENCE), sentence)

        with patch.object(menu, "own_tasks", return_value=fresh):
            statusbar.redress({"name": "acme"}, {"word": "needs you", "reason": "Other"}, mine=[])
        self.assertEqual(self.written(), {self.ids["acme"]})
        self.assertNotEqual(self.option("acme", statusbar.SENTENCE), sentence)

    def test_a_transient_theme_read_error_leaves_no_stale_compact_square_colours(self):
        terminal._keep(terminal.WHITE, "ffffff")
        tasks = [menu.Task(0, "moving", "fix-api", "building"),
                 *(menu.Task(0, "waiting", f"fix-{i}", "waiting for a slot") for i in range(6))]
        kept = str(config.STATE / terminal.KEPT)
        real_stat = os.stat

        def draw():
            with patch.object(menu, "own_tasks", return_value=tasks):
                statusbar.redress({"name": "acme"}, {"word": "idle"}, mine=[])

        hits = []
        with patch("os.stat", side_effect=lambda p, *a, **kw: (
                hits.append(p) if p == kept else None, real_stat(p, *a, **kw))[1]):
            draw()
        total = len(hits)
        self.assertGreater(total, 0)

        for miss in range(1, total + 1):
            statusbar.dress("acme")
            seen = 0

            def failing(path, *args, **kw):
                nonlocal seen
                if path == kept:
                    seen += 1
                    if seen == miss:
                        raise OSError("temporary read error")
                return real_stat(path, *args, **kw)

            with patch("os.stat", failing):
                draw()
            draw()
            for width in (140, 40):
                left = (self.option("acme", statusbar.LEFT)
                        .replace("#{client_width}", str(width))
                        .replace(statusbar._TELLS, "#{==:a,a}"))
                rc, actual = self.tmux("display-message", "-p", "-t", "=acme:", left)
                self.assertEqual(rc, 0)
                self.assertEqual(actual, statusbar._task_text(tasks), (miss, width))


if __name__ == "__main__":
    unittest.main(verbosity=2)
