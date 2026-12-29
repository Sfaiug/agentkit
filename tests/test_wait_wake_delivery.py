"""The end of a wait is the wait's own until its seat has heard it, however that seat comes back.

A gone seat is reopened for it.  A reopen that fails is tried again the next tick, a seat that dies
again unheard is reopened twice an hour, and meanwhile it reads `needs you`, which sends its one
card.  No second record of the line exists, so a seat that clears or replaces the wait hears
nothing of it.  Offline: test_wait's seats, `orch.ensure` faked.
"""

import os
import shlex
import subprocess
import unittest
from unittest.mock import patch

from test_wait import ENDED, NOW, OTHER, PR, SEAT, THEIRS, Wait
from agentkit import config, harness, notify, orch, watch


class WakeDelivery(Wait):
    def setUp(self):
        super().setUp()
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.ended()
        self.seats[SEAT]["exited"] = True

    def reopens(self, back="resumed", before=lambda: None, dies=False):
        """One tick whose reopen answers `back`, or fails with it: (how often tried, lines typed)."""
        tried = []

        def ensure(_cfg, name, _log, **_kw):
            tried.append(name)
            if isinstance(back, BaseException):
                raise back
            before()
            self.seats[SEAT]["exited"] = dies
            return back

        def find(name, *_a, **_kw):
            return None if self.seats[name]["exited"] else self.seats[name]
        with patch.object(orch, "ensure", side_effect=ensure), \
                patch.object(orch, "find", side_effect=find):
            lines = self.tick()
        return len(tried), lines

    def dies(self, ago):
        """The seat is gone, `ago` seconds after its last reopening."""
        self.seats[SEAT]["exited"] = True
        wait = watch.seat_read(SEAT)["wait"]
        watch.wait_mark(SEAT, wait, reopened=[at - ago for at in wait["reopened"]])

    def word(self):
        return watch.session_state(SEAT, NOW, session=self.seats[SEAT], cfg=self.cfg)

    def test_a_reopen_that_failed_is_tried_every_tick_until_the_seat_hears_once(self):
        for _ in range(3):
            self.assertEqual(self.reopens(config.Error("tmux exited")), (1, []))
            state = self.word()
            self.assertEqual(state["word"], "needs you")
            self.assertIn("to reopen", state["reason"])
        self.assertIsNone(notify.last(SEAT))
        self.assertEqual(self.reopens(), (1, [ENDED]))
        self.assertEqual(self.reopens(), (0, []))
        self.dies(watch.DEAD_WINDOW)
        self.assertEqual(self.reopens(), (0, []))

    def test_a_tick_killed_as_it_reopens_the_seat_leaves_it_to_the_next(self):
        with self.assertRaises(KeyboardInterrupt):
            self.reopens(KeyboardInterrupt())
        self.assertEqual(self.reopens(), (1, [ENDED]))

    def test_a_tick_killed_after_a_launch_starts_still_counts_it(self):
        (config.CODE / "acme" / ".git").rmdir()
        with patch.object(watch.time, "time", return_value=NOW):
            self.assertEqual(self.reopens(dies=True), (1, []))

        def aborted(*_args, **_kw):
            raise KeyboardInterrupt

        # killed before the harness starts: not counted, tried again on the next tick
        with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF), \
                patch.object(orch, "_start_harness", aborted), \
                patch.object(orch, "fresh_command", return_value=(["fixture"], None)), \
                self.assertRaises(KeyboardInterrupt):
            watch.wait_over(self.cfg, self.logs.append)
        self.assertEqual(watch.seat_read(SEAT)["wait"]["reopened"], [NOW])

        def start(name, cwd, cmd, session, started, *args, **kw):
            session["exited"] = False
            started()

        update = config.update_session

        def save(name, *args, **kw):
            result = update(name, *args, **kw)
            if "launched" in kw:
                raise KeyboardInterrupt
            return result

        with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF), \
                patch.object(orch, "_start_harness", start), \
                patch.object(orch, "fresh_command", return_value=(["fixture"], None)), \
                patch.object(config, "update_session", save), \
                self.assertRaises(KeyboardInterrupt):
            watch.wait_over(self.cfg, self.logs.append)
        self.assertFalse(self.seats[SEAT]["exited"])
        self.assertEqual(config.session_record(SEAT)["launched"], NOW + watch.DEAD_BACKOFF)
        # still alive on a fresh start: the next tick tells it so, with FRESH_NOTE already saved
        self.assertTrue(watch.seat_read(SEAT)["wait"]["over"].endswith(watch.FRESH_NOTE))
        # dead unheard instead: counted as the second launch, so backoff and the hourly cap hold
        self.seats[SEAT]["exited"] = True
        for offset in (180, watch.DEAD_BACKOFF):
            with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF + offset):
                self.assertEqual(self.reopens(dies=True), (0, []))

    def test_a_hard_exit_or_write_failure_still_holds_the_hourly_cap(self):
        (config.CODE / "acme" / ".git").rmdir()
        self.seats[SEAT]["pane"] = "%1"
        base_wait = watch.seat_read(SEAT)["wait"]
        for fault in ("exit", "write", "full", "started_killed", "unstarted"):
            with self.subTest(fault=fault):
                self.seats[SEAT]["exited"] = True
                watch.seat_write(SEAT, wait=base_wait)
                ran = self.root / f"ran-{fault}"
                ran.unlink(missing_ok=True)
                with patch.object(watch.time, "time", return_value=NOW):
                    self.assertEqual(self.reopens(dies=True), (1, []))

                def tmux(*args, **kw):
                    if args[0] == "respawn-pane":
                        if fault == "unstarted":
                            os._exit(93)
                        subprocess.run(shlex.split(args[args.index(";") - 1]), check=True)
                        if fault == "started_killed":
                            os._exit(93)
                    return 0, ""

                update, put = config.update_session, watch._seat_put

                def save(name, *args, **kw):
                    result = update(name, *args, **kw)
                    if fault == "exit" and "account" in kw and ran.exists():
                        os._exit(93)
                    return result

                def write(name, data, fields):
                    wait_data = fields.get("wait") or {}
                    if fault == "write" and len(wait_data.get("reopened") or []) == 2:
                        raise OSError(28, "No space left on device")
                    if fault == "full" and wait_data.get("reopening"):
                        raise OSError(28, "No space left on device")
                    return put(name, data, fields)

                child = os.fork()
                if child == 0:
                    try:
                        with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF), \
                                patch.object(watch.time, "sleep"), \
                                patch.object(orch, "tmux_out", tmux), \
                                patch.object(orch, "user_manager", return_value=False), \
                                patch.object(orch, "fresh_command", return_value=(["touch", str(ran)], None)), \
                                patch.object(config, "update_session", save), \
                                patch.object(watch, "_seat_put", write):
                            watch.wait_over(self.cfg, self.logs.append)
                        os._exit(0)
                    finally:
                        os._exit(94)
                code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
                expected_code = 93 if fault in ("exit", "unstarted", "started_killed") else 0
                self.assertEqual(code, expected_code)
                launches = [NOW] + ([NOW + watch.DEAD_BACKOFF] if ran.exists() else [])
                with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF + 180):
                    launches += [NOW + watch.DEAD_BACKOFF + 180] * self.reopens(dies=True)[0]
                if fault in ("full", "unstarted"):
                    self.assertEqual(launches, [NOW, NOW + watch.DEAD_BACKOFF + 180])
                else:
                    self.assertEqual(launches, [NOW, NOW + watch.DEAD_BACKOFF])

    def test_a_rename_before_ensure_records_the_reopening_on_the_new_name(self):
        (config.CODE / "acme" / ".git").rmdir()
        with patch.object(watch.time, "time", return_value=NOW):
            self.assertEqual(self.reopens(dies=True), (1, []))
        new = "acme-web"
        ensure, launches = orch.ensure, []

        def renamed(*args, **kw):
            orch.rename(SEAT, new)
            self.seats[new] = dict(self.seats.pop(SEAT), name=new)
            return ensure(*args, **kw)

        def start(name, cwd, cmd, session, started, *a, **k):
            launches.append((name, watch.time.time()))
            started()
            session["exited"] = True

        with patch.object(orch, "_start_harness", start), \
                patch.object(orch, "fresh_command", return_value=(["fixture"], None)), \
                patch.object(watch.time, "sleep"):
            with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF), \
                    patch.object(orch, "ensure", renamed):
                watch.wait_over(self.cfg, self.logs.append)
            self.assertEqual(config.resolve_session(SEAT), new)
            self.assertEqual(watch.seat_read(new)["wait"]["reopened"],
                             [NOW, NOW + watch.DEAD_BACKOFF])
            with patch.object(watch.time, "time", return_value=NOW + watch.DEAD_BACKOFF + 180):
                watch.wait_over(self.cfg, self.logs.append)
        self.assertEqual(launches, [(new, NOW + watch.DEAD_BACKOFF)])

    def test_where_its_card_fails_too_it_still_hears_once_when_it_is_back(self):
        with patch.object(notify, "post", side_effect=OSError("no route")) as post:
            self.assertEqual(self.reopens(config.Error("tmux exited")), (1, []))
            for minutes in (0, 5):
                with patch.object(notify.time, "time",
                                  return_value=notify.time.time() + minutes * 60):
                    notify.tick_cards(log=lambda _: None)
            post.assert_called()
        self.assertEqual(self.reopens(), (1, [ENDED]))
        self.assertEqual(self.reopens(), (0, []))

    def test_a_seat_back_and_dead_unheard_is_reopened_twice_an_hour(self):
        self.assertEqual(self.reopens(dies=True), (1, []))
        self.assertEqual(self.reopens(), (0, []))
        self.dies(watch.DEAD_BACKOFF)
        self.assertEqual(self.reopens(dies=True), (1, []))
        self.dies(watch.DEAD_BACKOFF)
        self.assertEqual(self.reopens(), (0, []))
        self.assertEqual(self.word()["word"], "needs you")
        self.dies(watch.DEAD_WINDOW)
        self.assertEqual(self.reopens(), (1, [ENDED]))

    def test_a_wait_cleared_or_replaced_takes_its_line_along(self):
        ended = watch.seat_read(SEAT)["wait"]
        self.assertEqual(self.reopens(before=lambda: self.wait(PR)), (1, []))
        self.assertEqual(watch.waiting_on(SEAT)["on"], PR)
        self.seats[SEAT]["exited"] = True
        watch.seat_write(SEAT, wait=ended)
        self.assertEqual(self.reopens(config.Error("tmux exited")), (1, []))
        watch.seat_write(SEAT, wait=None)
        self.assertEqual(self.reopens(), (0, []))

    def test_a_seat_started_fresh_is_told_so_however_late(self):
        for _ in range(2):
            self.assertEqual(self.reopens("fresh", dies=True), (1, []))
            self.dies(watch.DEAD_WINDOW)
        self.assertEqual(self.reopens(), (1, [watch.wake_line(
            f"run {THEIRS} ended PASS, merged{watch.FRESH_NOTE}")]))

    def test_a_line_queued_on_a_conversation_goes_to_another_only_once_the_seat_left_it(self):
        self.reopens(config.Error("tmux exited"))
        ended = watch.seat_read(SEAT)["wait"]
        offered = {"harness": "codex", "conversation": "main", "message_id": "message-1",
                   "text": ENDED, "at": NOW - 10}
        for by, back, conversation, told in (
                ("ak", "resumed", "main", 0), ("ak", "fresh", None, 1),
                ("its owner", "resumed", "main", 0), ("its owner", "fresh", None, 1),
                ("its owner", "fresh, then prompted", "new", 1)):
            with self.subTest(by=by, back=back), \
                    patch.object(harness.Harness, "result_seen", return_value=None):
                self.seats[SEAT]["exited"] = by == "ak"
                config.update_session(SEAT, conversation=conversation)
                watch.seat_write(SEAT, wait={**ended, "typed": offered})
                with patch.object(watch, "type_at_prompt", return_value=False):
                    self.reopens(back)      # its prompt is not drawn yet
                lines = [line for _ in range(3) for line in self.reopens()[1]]
                self.assertEqual(len(lines), told)

    def test_the_seats_own_state_sends_its_one_card(self):
        self.reopens(config.Error("tmux exited"))
        for minutes in (0, 5, 10):
            with patch.object(notify.time, "time", return_value=notify.time.time() + minutes * 60):
                notify.tick_cards(log=lambda _: None)
        self.assertEqual(len(self.posts), 1, self.posts)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(WakeDelivery(n) for n in loader.getTestCaseNames(WakeDelivery)
                              if n in vars(WakeDelivery))


if __name__ == "__main__":
    unittest.main(verbosity=2)
