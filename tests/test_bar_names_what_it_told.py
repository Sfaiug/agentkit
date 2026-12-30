"""What a bar shows is named on the bar, so a write that would tell the same does not happen:
what the answer key cannot see from outside.  Runs tmux itself, on a server of its own.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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
        self.assertEqual(self.tmux("new-session", "-d", "-s", name, "sleep 600")[0], 0)
        self.assertEqual(self.tmux("set-option", "-t", f"={name}:", orch.MARK, "1")[0], 0)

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

    def test_tasks_match_the_drawn_squares_and_labels_in_order(self):
        task = menu.Task(2, "moving", "fix-api", "checking health", 50, 130)
        pair = (2, "moving")
        with patch.object(menu, "seat_tasks", return_value=[task, pair]) as project:
            statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        project.assert_called_once_with("acme", [])
        self.assertGreater(self.marker.stat().st_mtime, 300)
        self.assertIn("1 checking health 1m", self.option("acme", statusbar.DETAILS[0]))
        told = self.told()
        same = menu.Task(2, "moving", "another", "checking  health", 60, 145)
        self.assertTrue(statusbar.told_tasks(told, [same, pair]))
        for changed in ([pair, task], [task], [task, (1, "moving")], [task, (2, "waiting")],
                        [menu.Task(2, "moving", "fix-api", "running tests", 50, 130), pair],
                        [menu.Task(2, "moving", "fix-api", "checking health", 50, 175), pair]):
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
        with patch.object(menu, "squares", side_effect=OSError):
            self.assertFalse(statusbar.told_tasks(told, []))
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(menu, "squares", side_effect=stop), self.assertRaises(stop):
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
            self.assertIn(reason, self.option(name, statusbar.DETAILS[0]))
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
        self.assertEqual(self.written(), {"=acme:", "=gamma:"})
        self.assertEqual(self.marker.stat().st_mtime, 300)
        self.assertIn("1 other seat needs you", self.option("acme", statusbar.NEED))
        self.calls.clear()
        self.look()      # each own options' digest is true still, and each right end's
        self.assertEqual(self.written(), set())

    def test_a_mark_turned_is_told_once_with_the_same_word(self):
        config.save_session(self.cfg, "acme", "fable", ["fable"])
        config.set_seat_first("acme", True)
        self.look()
        self.assertEqual(self.written(), {"=acme:"})
        self.assertIn("■", self.option("acme", statusbar.OPTIONS))
        self.calls.clear()
        self.look()
        self.assertEqual(self.written(), set())

    def test_a_word_that_moves_mid_pass_is_read_by_the_write_after_it(self):
        with look.one_look():
            statusbar._write("acme", "idle")
            watch.seat_write("beta", word="needs you", reason="", word_since=None)
            statusbar._write("gamma", "working")
        self.assertIn("1 other seat needs you", self.option("gamma", statusbar.NEED))

    def test_own_options_refused_part_way_come_right_on_the_next_look_whatever_it_says(self):
        self.refused = ("=acme:", statusbar.TOPS[1])
        self.look("working")
        self.assertIn("working", self.option("acme", statusbar.TOP))
        self.refused = None
        self.look()      # what it told before the refused one, whose digest it had
        self.assertIn("idle", self.option("acme", statusbar.TOP))

    def test_a_redress_refused_after_the_squares_advances_the_stamp_and_leaves_no_digest(self):
        statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        before = self.marker.stat().st_mtime_ns
        self.refused = ("=acme:", statusbar.KEY)
        tasks = [(1, "moving")]
        with patch.object(menu, "seat_tasks", return_value=tasks):
            statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        self.assertIn(menu.squares(tasks, tmux=True), self.option("acme", statusbar.WHY))
        self.assertEqual(self.told(), "")
        self.assertGreater(self.marker.stat().st_mtime_ns, before)
        self.refused = None
        statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
        self.assertEqual(self.option("acme", statusbar.WHY), "")
        self.assertTrue(statusbar.told_tasks(self.told(), []))

    def test_a_failed_timestamp_cannot_hide_a_stop_during_the_write(self):
        with patch.object(orch, "tmux_options", side_effect=record.StopRequested), \
                patch.object(os, "utime", side_effect=OSError) as touch:
            with self.assertRaises(record.StopRequested):
                statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
            with self.assertRaises(record.StopRequested):
                statusbar.dress("acme")
        self.assertEqual(touch.call_count, 2)

    def test_a_right_end_refused_part_way_comes_right_on_the_next_look_whatever_it_says(self):
        self.refused = ("=acme:", statusbar.FOLD)
        watch.seat_write("beta", word="needs you", reason="", word_since=None)
        statusbar.retell({"name": "beta"})
        self.assertIn("1 other seat needs you", self.option("acme", statusbar.NEED))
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
                 if cmd[:3] == ["set-option", "-t", "=acme:"]]
        self.assertEqual((order[0], order[-1]), (statusbar.TOLD, statusbar.TOLD))
        self.assertLess(order.index(statusbar.SENTENCE), min(order.index(k) for k in statusbar.WHYS))

        self.calls.clear()
        draw(answer, [])
        self.assertEqual(self.written(), set())
        self.assertEqual(self.option("acme", statusbar.SENTENCE), first)

        task = menu.Task(2, "moving", "fix-api", "checking health", 9950, 10000)
        self.refused = ("=acme:", statusbar.KEY)
        draw(answer, [task])
        partial = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(self.told(), "")
        self.assertNotEqual(partial, first)
        self.assertEqual(parse(partial)[1], escaped)
        self.assertIn("checking health", self.option("acme", statusbar.DETAILS[0]))

        draw(answer, [])
        again = self.option("acme", statusbar.SENTENCE)
        self.assertEqual(self.told(), "")
        self.assertNotEqual(again, partial)
        self.assertEqual(parse(again)[1], escaped)

        self.refused = ("=acme:", statusbar.TOPS[1])
        draw({"word": "needs you", "reason": "Other"}, [task])
        self.assertEqual(self.told(), "")
        self.assertEqual(self.option("acme", statusbar.SENTENCE), again)
        self.assertNotIn("checking health", self.option("acme", statusbar.DETAILS[0]))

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
        versions, drawn, _ = statusbar._whys({"tasks": fresh}, saved)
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
        self.assertEqual(self.written(), {"=acme:"})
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
            for width, most in ((40, 6), (30, 1)):
                left = (self.option("acme", statusbar.LEFT)
                        .replace("#{client_width}", str(width))
                        .replace(statusbar._TELLS, "#{==:a,a}"))
                rc, actual = self.tmux("display-message", "-p", "-t", "=acme:", left)
                self.assertEqual(rc, 0)
                self.assertEqual(actual, menu.squares(tasks, tmux=True, most=most), (miss, width))


if __name__ == "__main__":
    unittest.main(verbosity=2)
