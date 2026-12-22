"""A job's ending reaches its seat however long its task's reason is.  Offline.

A blocked reason runs past what a composer shows whole (`watch.too_long`): the seat is handed
the line cut at a word, naming the job, the task, BLOCKED and a file holding the whole of it,
whether the job's own loop built the line or the tick reads it back off an older record; and a
line `watch.too_long` refuses is typed into no seat.  The seat is faked as `test_handback` fakes it: no
tmux, its screen what the classifier is told, the confirmed send keeping what it was given.
"""

from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import config, job as jobs, notify, orch, watch
from agentkit.harness import codex

REAL_SHAPED = notify.shaped

SEAT = "seat-acme"
REASON = ("The done-when command reads fixtures/api.json, which the task never names, so no "
          "change can make it pass; " * 20)[:1899] + "."


class JobEndingFitsComposer(Sandbox):
    def setUp(self):
        super().setUp()
        self.screen, self.typed, self.cards, self.logs = "at_prompt", [], [], []
        seat = {"name": SEAT, "path": str(self.root), "created": 1, "attached": False,
                "exited": False, "legacy": False, "resumable": False}
        for target, name, fake in (
                (orch, "sessions", lambda: [dict(seat)]),
                (orch, "listing", lambda *a, **k: [dict(seat)]),
                (orch, "tmux_out", AssertionError("tmux was called")),
                (watch, "_editor_kept", lambda *a: {}),
                (watch, "pinned", lambda session: session),
                (watch, "seat_model", lambda *a: ("claude", "anthropic")),
                (watch, "live_state", lambda *a, **k: {
                    "state": self.screen, "rule": "prompt.composer", "authority": "screen",
                    "evidence": "", "began": 9000, "since": 9000, "hooked": None,
                    "hooked_event": None}),
                (watch, "pane_text", lambda *a, **k: "❯\n"),
                (watch, "type_checked", self.send),
                (watch, "pane_unread", lambda *a: False),
                (watch.time, "sleep", lambda _s: None),
                (notify, "shaped", lambda kind, text, **k: self.cards.append(text) or 0)):
            self.stack.enter_context(patch.object(target, name, side_effect=fake))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        config.save_session(self.cfg, SEAT, "fable", ["astra"],
                            {"cwd": str(self.root), "created": 100,
                             "conversation": "thread-seat", "id_source": orch.LAUNCHER})
        self.job_dir = config.JOBS / "job-acme"
        self.job_dir.mkdir(parents=True)

    def send(self, session, text, log, harness=None, guard=nullcontext,
             veto=lambda _name: False, typed=lambda: None, prepare=None, **_kw):
        """The confirmed send, minus tmux: the real lock is taken and the real veto read."""
        with guard() as held:
            with prepare or nullcontext(typed) as publish:
                if veto(held if held is not None else session["name"]):
                    return False
                self.typed.append(text)
                publish()
        return True

    def assert_fits(self, line, reason):
        """`line` is one a composer shows whole, cut at a word of `reason` and naming the file
        that holds all of it."""
        self.assertIsNone(watch.too_long(line))
        head = "job job-acme: b.md: BLOCKED: "
        self.assertTrue(line.startswith(head), line)
        said, _, rest = line.removeprefix(head).partition("… Result: ")
        self.assertTrue(rest.endswith(". Decide the next step."), line)
        self.assertTrue(reason.startswith(said) and reason[len(said)] == " ", said)
        whole = Path(os.path.expanduser(rest.removesuffix(". Decide the next step.")))
        self.assertIn(reason, whole.read_text())

    def test_an_ordered_job_blocked_with_a_long_reason_hands_its_seat_a_line_that_fits(self):
        self.assertEqual(len(REASON), 1900)
        blocked = {"name": "b.md", "state": "blocked", "after": []}
        blocked["verdict_line"] = jobs.job_verdict_line(blocked, {"error": REASON})
        tasks = [{"name": "a.md", "state": "merged", "after": [], "verdict_line": "a.md: PASS"},
                 blocked, {"name": "c.md", "state": "skipped", "after": []}]
        jobs.run_job_loop({}, self.job_dir, {"job_id": "job-acme", "seat": SEAT,
                                             "opts": {"--in-order": True}, "tasks": tasks})
        self.assertEqual(len(self.typed), 1, self.typed)
        self.assert_fits(self.typed[0], REASON)
        self.assertEqual(jobs.read_job(self.job_dir)["card_sent"]["kind"], "handback")
        self.assertEqual(self.cards, [])

    def test_a_record_holding_a_line_too_long_is_delivered_at_the_next_quiet_prompt(self):
        head = "job job-acme: b.md: BLOCKED: "
        tail = f". Result: {self.job_dir / 'log.txt'}. Decide the next step."
        reason = REASON[:1400 - len(head) - len(tail)]
        line = head + reason + tail
        self.assertEqual(len(line), 1400)
        jobs.save_job(self.job_dir, {"job_id": "job-acme", "seat": SEAT, "tasks": [],
                                     "finished_at": 9990, "handback_pending": line,
                                     "handback_card": "job job-acme: b.md: BLOCKED"})
        self.screen = "working"
        jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(self.typed, [])
        self.assertEqual(jobs.read_job(self.job_dir)["handback_pending"], line)
        self.screen = "at_prompt"
        jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(len(self.typed), 1, self.logs)
        self.assert_fits(self.typed[0], reason)
        self.assertNotIn("handback_pending", jobs.read_job(self.job_dir))
        jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual((len(self.typed), self.cards), (1, []))

    def test_busy_pass(self):
        marked = {"line": "marked", "seat": 1}
        waiting = {"line": "first", "seat": 1}

        def pending(name, seat, **marks):
            directory = config.JOBS / name
            directory.mkdir()
            jobs.save_job(directory, {"seat": seat, "handback_pending": name, **marks})
            return directory

        first = pending("first", SEAT)
        long_line = f"job long: BLOCKED: {REASON}. Result: x"
        deferred = pending("long", "beta", handback_pending=long_line)
        (deferred / "ending.txt").mkdir()
        pending("marked", "beta", handback_typed=marked)
        pending("other", "gamma")
        later = pending("second", "beta")
        offers = []

        seat_line = jobs.seat_line

        def prepare(directory, line):
            if directory == first:
                config.rename_session(SEAT, "beta")
            return seat_line(directory, line)

        def offer(session, line, log, typed, prepare, **_kw):
            offers.append((session["name"], line, typed))
            if line == "first" and not typed:
                with prepare(waiting) as publish:
                    publish()
            return line != "first"

        with patch.object(orch, "sessions", return_value=[{"name": "beta"}, {"name": "gamma"}]), \
                patch.object(watch, "type_at_prompt", side_effect=offer):
            with patch.object(jobs, "seat_line", side_effect=prepare):
                jobs.deliver_job_handbacks(self.logs.append)
            self.assertEqual(offers, [("beta", "first", None), ("beta", "marked", marked),
                                      ("gamma", "other", None)])
            self.assertEqual(jobs.read_job(deferred)["handback_pending"], long_line)
            self.assertEqual(jobs.read_job(later)["handback_pending"], "second")
            offers.clear()
            jobs.deliver_job_handbacks(self.logs.append)
            self.assertEqual(offers, [("beta", "first", waiting), ("beta", "second", None)])
            self.assertEqual(jobs.read_job(first)["handback_typed"], waiting)
            self.assertNotIn("handback_pending", jobs.read_job(later))
            self.assertEqual(self.cards, [])

    def test_direct_offer(self):
        """A result offered to the conversation directly is reconciled against that offer alone:
        its seat renamed, no input receipt and a line pending since that cannot be prepared say
        nothing, only its turn seen strikes it, and a mark or seat unread waits in a sweep that
        goes on."""
        mark = {"harness": "codex", "conversation": "main",
                "message_id": "01a15a00-0000-7000-8000-000000000001",
                "text": "job job-acme: all tasks finished.", "source": "ak", "at": 100}
        config.rename_session("old", SEAT)
        config.save_session(self.cfg, "seat-torn", "fable", ["astra"], {"cwd": str(self.root)})
        config.rename_session("torn", "seat-torn")
        config.session_path("seat-torn").write_text('{"conversation":')
        unread = {}
        for name, seat, change in (("job-a-harness", SEAT, {"harness": "codex" * 60}),
                                   ("job-a-seat", "torn", {})):
            directory = config.JOBS / name
            directory.mkdir()
            unread[directory] = {"seat": seat, "finished_at": 9990, "handback_pending": "done",
                                 "handback_typed": mark | change}
            jobs.save_job(directory, unread[directory])
        (self.job_dir / "ending.txt").mkdir()
        line = f"job job-acme: b.md: BLOCKED: {REASON}. Result: x"
        jobs.save_job(self.job_dir, {"job_id": "job-acme", "seat": "old", "finished_at": 9990,
                                     "handback_pending": line,
                                     "handback_card": "job finished", "handback_typed": mark})
        clock, asked, answers = Clock(None), [], iter((None, True))
        clock.monotonic = lambda: 50.0

        def seen(*args, deadline=None, offered_at=None):
            asked.append((*args, deadline, offered_at))
            return next(answers)

        with patch.object(codex, "read_result_seen", side_effect=seen), \
                patch.object(jobs, "time", clock):
            jobs.deliver_job_handbacks(self.logs.append)
            self.assertEqual(jobs.read_job(self.job_dir)["handback_typed"], mark)
            self.assertEqual(jobs.read_job(self.job_dir)["handback_pending"], line)
            for _ in range(2):
                jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(asked, [(SEAT, "main", mark["text"], mark["message_id"],
                                  50.0 + watch.SENT_WAIT, mark["at"])] * 2)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertFalse(config.seat_file("input", SEAT).exists())
        done = jobs.read_job(self.job_dir)
        self.assertEqual(done["card_sent"], {"kind": "handback", "at": 9990})
        self.assertFalse(set(jobs.LINE_STRUCK) & set(done))
        for directory, job in unread.items():
            self.assertEqual(jobs.read_job(directory), job)

    def test_a_seat_forgotten_during_line_preparation_leaves_a_card(self):
        config.rename_session("old", SEAT)
        jobs.save_job(self.job_dir, {"seat": "old", "handback_pending": "done",
                                     "handback_card": "job finished"})

        def prepare(directory, line):
            orch.drop_aliases(SEAT)
            return line

        with patch.object(jobs, "seat_line", side_effect=prepare):
            jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(self.typed, [])
        self.assertEqual(self.cards, ["job finished"])
        self.assertEqual(jobs.read_job(self.job_dir)["card_sent"]["kind"], "needs")

    def test_an_unreadable_renamed_seat_waits_while_later_jobs_deliver(self):
        config.rename_session("old-acme", SEAT)
        config.session_path(SEAT).write_text('{"conversation":')
        cases = (
            ("existing keyboard mark", {"handback_typed": {"line": "first result", "seat": 100}}),
            ("fresh ordered job", {"opts": {"--in-order": True}, "tasks": [{"state": "merged"}]}),
            ("fresh unordered job", {}),
        )
        later = config.JOBS / "job-next"
        later.mkdir()
        for case, fields in cases:
            with self.subTest(case=case):
                first = {"seat": "old-acme", "finished_at": 9990,
                         "handback_pending": "first result", **fields}
                jobs.save_job(self.job_dir, first)
                jobs.save_job(later, {"seat": "seat-next", "finished_at": 9990,
                                      "handback_pending": "next result"})
                with patch.object(orch, "sessions", return_value=[{"name": "seat-next"}]), \
                        patch.object(watch, "type_at_prompt", return_value=True) as typed:
                    jobs.deliver_job_handbacks(self.logs.append)
                self.assertEqual(jobs.read_job(later)["card_sent"],
                                 {"kind": "handback", "at": 9990})
                self.assertEqual(typed.call_count, 1)
                self.assertEqual(typed.call_args.args[0]["name"], "seat-next")
                self.assertEqual(jobs.read_job(self.job_dir), first)
                self.assertEqual(self.cards, [])
        # A seat torn mid-offer also waits instead of stalling the pass.
        first = {"seat": "seat-mid", "finished_at": 9990, "handback_pending": "first result"}
        jobs.save_job(self.job_dir, first)
        jobs.save_job(later, {"seat": "seat-next", "finished_at": 9990,
                              "handback_pending": "next result"})
        with patch.object(orch, "sessions", return_value=[{"name": "seat-next"}]), \
                patch.object(watch, "slept", side_effect=config.Error("torn seat")), \
                patch.object(watch, "type_at_prompt", return_value=True) as typed:
            jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(jobs.read_job(later)["card_sent"], {"kind": "handback", "at": 9990})
        self.assertEqual(typed.call_count, 1)
        self.assertEqual(typed.call_args.args[0]["name"], "seat-next")
        self.assertEqual(jobs.read_job(self.job_dir), first)
        self.assertEqual(self.cards, [])
        # A stat I/O error on a legacy space-named seat also leaves later handbacks unblocked.
        legacy = "legacy acme"
        config.save_session(self.cfg, legacy, "fable", ["astra"], {"cwd": str(self.root)})
        legacy_path = config.session_path(legacy)
        real_stat = Path.stat

        def stat_io_error(candidate, *args, **kwargs):
            if candidate == legacy_path:
                raise OSError(errno.EIO, "seat record stat failed", str(candidate))
            return real_stat(candidate, *args, **kwargs)

        first = {"seat": legacy, "finished_at": 9990, "handback_pending": "first result",
                 "handback_typed": {"harness": "codex", "conversation": "thread-acme",
                                    "text": "first result", "message_id": "message-acme"}}
        jobs.save_job(self.job_dir, first)
        jobs.save_job(later, {"seat": "seat-next", "finished_at": 9990,
                              "handback_pending": "next result"})
        with patch.object(orch, "sessions", return_value=[{"name": "seat-next"}]), \
                patch.object(watch, "type_at_prompt", return_value=True) as typed, \
                patch.object(Path, "stat", stat_io_error):
            jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(jobs.read_job(later)["card_sent"], {"kind": "handback", "at": 9990})
        self.assertEqual(typed.call_count, 1)
        self.assertEqual(typed.call_args.args[0]["name"], "seat-next")
        self.assertEqual(jobs.read_job(self.job_dir), first)
        self.assertEqual(self.cards, [])

    def test_declined_mark(self):
        """A mark the job refuses, as one moved on since, stops what goes on from it: the line it
        marks gets no Enter, from the tick or the job's own loop, and a retry answering a line of
        one task or of several fails, the record as it was; a mark kept lets each go on."""
        merged = [{"name": "a.md", "state": "merged", "after": [], "verdict_line": "a.md: PASS"}]

        def said():
            done = jobs.read_job(self.job_dir)
            return "handback_pending" not in done, "card_sent" in done

        for refused in (True, False):
            moved = patch.object(jobs.handback, "same_attempt", return_value=False)
            with self.subTest(refused=refused), moved if refused else nullcontext():
                self.typed.clear()
                (self.job_dir / "job.json").unlink(missing_ok=True)
                jobs.run_job_loop({}, self.job_dir, {"job_id": "job-acme", "seat": SEAT,
                                                     "tasks": merged})
                self.assertEqual(said(), (not refused, not refused))
                jobs.save_job(self.job_dir, {"seat": SEAT, "tasks": [], "finished_at": 9990,
                                             "handback_pending": "done"})
                jobs.deliver_job_handbacks(self.logs.append)
                self.assertEqual(said(), (not refused, not refused))
                self.assertEqual(len(self.typed), 0 if refused else 2, self.typed)
                for told in (["a.md"], ["a.md", "b.md"]):
                    tasks = [{"name": name, "state": "blocked", "run_id": name} for name in told]
                    jobs.save_job(self.job_dir, {"seat": SEAT, "tasks": tasks,
                                                 "finished_at": 9990, "handback_pending": "x"})
                    before = jobs.read_job(self.job_dir)
                    if refused:
                        with self.assertRaises(config.Error):
                            jobs.answer_job_line({"run_id": "a.md"})
                        self.assertEqual(jobs.read_job(self.job_dir), before)
                        continue
                    jobs.answer_job_line({"run_id": "a.md"})
                    after = jobs.read_job(self.job_dir)
                    self.assertEqual(after.get("handback_answered"),
                                     ["a.md"] if told[1:] else None)
                    self.assertEqual("card_sent" in after, not told[1:])
        self.assertEqual(self.cards, [])

    def test_owner_notice_attempt(self):
        """A gone seat offers the owner a card only while this attempt is still readable and
        pending under its lock: a job removed, unreadable, superseded or already answered during
        seat lookup gets no notification and stays untouched, via both the tick and launcher."""
        merged = [{"name": "a.md", "state": "merged", "after": [], "verdict_line": "a.md: PASS"}]
        path = jobs.receipt_path(self.job_dir)
        card = "job job-acme: all 1 tasks finished"
        for via in ("tick", "launcher"):
            for case in ("removed", "unreadable", "superseded", "answered", "current", "refused"):
                with self.subTest(via=via, case=case):
                    path.unlink(missing_ok=True)
                    offered, expected, seen = [], None, None

                    def fake_hand_back(*_a, **_kw):
                        nonlocal expected, seen
                        current = jobs.read_job(self.job_dir)
                        seen = current["finished_at"]
                        if case == "removed":
                            path.unlink()
                        elif case == "unreadable":
                            path.write_text("{")
                        elif case == "superseded":
                            expected = {**current, "finished_at": seen + 10}
                            jobs.save_job(self.job_dir, expected)
                        elif case == "answered":
                            expected = {k: v for k, v in current.items()
                                        if k not in jobs.LINE_STRUCK}
                            expected["card_sent"] = {"kind": "resumed", "at": seen}
                            jobs.save_job(self.job_dir, expected)
                        return "gone"

                    def fake_notify(kind, text, **kw):
                        self.assertIn("on_temp_write_error", kw)
                        self.assertEqual("before_publish" in kw, via == "launcher")
                        offered.append((kind, text, {k: kw[k] for k in ("session", "event_id")}))
                        return 1 if case == "refused" else 0

                    with patch.object(jobs, "job_hand_back", side_effect=fake_hand_back), \
                            patch.object(notify, "shaped", side_effect=fake_notify):
                        if via == "tick":
                            jobs.save_job(self.job_dir, {
                                "job_id": "job-acme", "seat": SEAT, "tasks": [],
                                "finished_at": 9990, "handback_pending": f"{card}. Result: x.",
                                "handback_card": card})
                            jobs.deliver_job_handbacks(self.logs.append)
                            rc = 0
                        else:
                            rc = jobs.run_job_loop({}, self.job_dir, {
                                "job_id": "job-acme", "seat": SEAT,
                                "tasks": [dict(t) for t in merged]})

                    if case == "removed":
                        self.assertEqual((offered, rc), ([], 0))
                        self.assertFalse(path.exists())
                    elif case == "unreadable":
                        self.assertEqual((offered, rc), ([], 0))
                        self.assertEqual(path.read_text(), "{")
                    elif case in ("superseded", "answered"):
                        self.assertEqual((offered, rc), ([], 0))
                        self.assertEqual(jobs.read_job(self.job_dir), expected)
                    elif case == "current":
                        self.assertEqual(offered, [("needs", card, {
                            "session": SEAT, "event_id": f"job:job-acme:{seen}"})])
                        saved = jobs.read_job(self.job_dir)
                        self.assertEqual(saved["card_sent"], {"kind": "needs", "at": seen})
                        self.assertFalse(set(jobs.LINE_STRUCK) & set(saved))
                        self.assertEqual(rc, 0)
                    else:
                        self.assertEqual(offered, [("needs", card, {
                            "session": SEAT, "event_id": f"job:job-acme:{seen}"})])
                        saved = jobs.read_job(self.job_dir)
                        self.assertTrue(saved.get("card_pending"))
                        self.assertNotIn("card_sent", saved)
                        self.assertFalse(set(jobs.LINE_STRUCK) & set(saved))
                        self.assertEqual(rc, 1 if via == "launcher" else 0)
        # Tick leaves the line pending across a notifier error so the next pass delivers once,
        # and offers before writing the delivery mark; launcher saves card_pending before logging.
        pending = {"job_id": "job-acme", "seat": SEAT, "tasks": [], "finished_at": 9990,
                   "handback_pending": f"{card}. Result: x.", "handback_card": card}
        jobs.save_job(self.job_dir, pending)
        with patch.object(jobs, "job_hand_back", return_value="gone"), \
                patch.object(notify, "shaped", side_effect=config.Error("torn seat")):
            with self.assertRaises(config.Error):
                jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(jobs.read_job(self.job_dir)["handback_pending"],
                         pending["handback_pending"])
        self.cards.clear()
        with patch.object(jobs, "job_hand_back", return_value="gone"):
            jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(self.cards, [card])
        self.assertEqual(jobs.read_job(self.job_dir)["card_sent"], {"kind": "needs", "at": 9990})
        jobs.save_job(self.job_dir, pending)
        with patch.object(jobs, "job_hand_back", return_value="gone"), \
                patch.object(notify, "shaped", return_value=1):
            with self.assertRaises(BrokenPipeError):
                jobs.deliver_job_handbacks(lambda _msg: (_ for _ in ()).throw(BrokenPipeError()))
        self.assertEqual(jobs.read_job(self.job_dir)["handback_pending"],
                         pending["handback_pending"])
        self.assertNotIn("card_pending", jobs.read_job(self.job_dir))
        self.cards.clear()
        with patch.object(jobs, "job_hand_back", return_value="gone"):
            jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(self.cards, [card])
        self.assertEqual(jobs.read_job(self.job_dir)["card_sent"], {"kind": "needs", "at": 9990})
        jobs.save_job(self.job_dir, pending)
        self.cards.clear()
        with patch.object(jobs, "job_hand_back", return_value="gone"), \
                patch.object(jobs, "save_job", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(self.cards, [card])
        path.unlink(missing_ok=True)
        offered = []

        def refuse_and_break(kind, text, **kw):
            offered.append(kw["event_id"])
            return 1

        def broken_log(_msg):
            if offered:
                raise BrokenPipeError("closed")

        with patch.object(jobs, "job_logger", return_value=broken_log), \
                patch.object(jobs, "job_hand_back", return_value="gone"), \
                patch.object(notify, "shaped", side_effect=refuse_and_break):
            with self.assertRaises(BrokenPipeError):
                jobs.run_job_loop({}, self.job_dir, {
                    "job_id": "job-acme", "seat": SEAT, "tasks": [dict(t) for t in merged]})
        self.assertTrue(jobs.read_job(self.job_dir).get("card_pending"))
        # A job launched with no seat sends no owner notice and records its completion.
        path.unlink(missing_ok=True)
        self.cards.clear()
        rc = jobs.run_job_loop({}, self.job_dir, {
            "job_id": "job-acme", "seat": None, "tasks": [dict(t) for t in merged]})
        saved = jobs.read_job(self.job_dir)
        self.assertEqual((self.cards, rc), ([], 0))
        self.assertEqual(saved["card_sent"], {"kind": "needs", "at": saved["finished_at"]})

    def test_notice_retry(self):
        """An ENOSPC on the first notice temp write leaves the pending job (and its keyboard
        mark) intact for the next tick without a rollback write, for both launcher and tick;
        a returning seat gets the line once, a resume withdraws it, and rename/post-rename/
        repeated/suppressed paths keep their existing behaviour."""
        enospc = OSError(errno.ENOSPC, "No space left on device")
        notice_path = config.notify_path(SEAT)
        tmp_path = notice_path.with_suffix(".tmp")
        merged = [{"name": "a.md", "state": "merged", "after": [], "verdict_line": "a.md: PASS"}]
        failed = [{"name": "a.md", "state": "failed", "run_id": "run-a", "after": [],
                   "verdict_line": "a.md: FAIL"}]
        real_write_text, real_replace = Path.write_text, Path.replace
        real_save_job, real_offer = jobs.save_job, jobs._offer_owner_notice
        env = {"AK_RUN_ROLE": "orchestrator", "AK_RUN_LOG": "", "AGENTKIT_DISCORD_WEBHOOK": "",
               "AGENTKIT_DISCORD_USER_ID": "", "AK_NOTIFY_SINK": "off", "AK_NOTIFY_SINK_LOG": ""}

        def reset():
            self.typed.clear()
            self.logs.clear()
            for p in (jobs.receipt_path(self.job_dir), notice_path, tmp_path,
                      config.card_path(SEAT)):
                p.unlink(missing_ok=True)
            if notify.outbox().exists():
                for p in notify.outbox().iterdir():
                    p.unlink(missing_ok=True)

        def fail_temp_write(target, *args, **kwargs):
            if target == tmp_path:
                raise enospc
            return real_write_text(target, *args, **kwargs)

        def real_notifier(stack, *, role="orchestrator", gone=True):
            stack.enter_context(patch.dict(os.environ, {**env, "AK_RUN_ROLE": role}))
            stack.enter_context(redirect_stderr(io.StringIO()))
            stack.enter_context(patch.object(notify, "shaped", new=REAL_SHAPED))
            stack.enter_context(patch.object(orch, "tmux_out", return_value=(1, "")))
            if gone:
                stack.enter_context(patch.object(orch, "sessions", return_value=[]))
                stack.enter_context(patch.object(orch, "listing", return_value=[]))

        def run_caller(via, tasks, *, fail_write=False, role="orchestrator"):
            card = ("job job-acme: 1 task(s) need you" if tasks is failed
                    else "job job-acme: all 1 tasks finished")
            line = f"{card}. Result: {self.job_dir / 'log.txt'}. Decide the next step."
            mark = {"line": line, "seat": 99}
            in_offer, offer_saves = False, []

            def spy_offer(*a, **kw):
                nonlocal in_offer
                in_offer = True
                try:
                    return real_offer(*a, **kw)
                finally:
                    in_offer = False

            def counting_save(directory, data):
                if in_offer:
                    offer_saves.append(dict(data))
                return real_save_job(directory, data)

            with ExitStack() as stack:
                real_notifier(stack, role=role)
                if fail_write:
                    stack.enter_context(patch.object(Path, "write_text", fail_temp_write))
                stack.enter_context(patch.object(jobs, "_offer_owner_notice", side_effect=spy_offer))
                stack.enter_context(patch.object(jobs, "save_job", side_effect=counting_save))
                if via == "tick":
                    real_save_job(self.job_dir, {
                        "job_id": "job-acme", "seat": SEAT, "tasks": [dict(t) for t in tasks],
                        "finished_at": 9990, "handback_pending": line,
                        "handback_card": card, "handback_typed": dict(mark)})
                    jobs.deliver_job_handbacks(self.logs.append)
                    rc = 0
                else:
                    rc = jobs.run_job_loop({}, self.job_dir, {
                        "job_id": "job-acme", "seat": SEAT, "tasks": [dict(t) for t in tasks],
                        "handback_typed": dict(mark)})
            return rc, offer_saves, line, card, mark

        # 1. ENOSPC on the first temp notice write: no rollback write, pending + keyboard mark
        # preserved; next tick delivers once after recovery, a returning seat gets the line once,
        # and a resume still withdraws it.
        for via in ("launcher", "tick"):
            for recovery in ("notice", "seat", "resume"):
                with self.subTest(via=via, recovery=recovery):
                    reset()
                    tasks = failed if recovery == "resume" else merged
                    rc, offer_saves, line, card, mark = run_caller(via, tasks, fail_write=True)
                    saved = jobs.read_job(self.job_dir)
                    self.assertEqual((rc, offer_saves), (1 if via == "launcher" else 0, []))
                    self.assertEqual((saved["handback_pending"], saved["handback_card"],
                                      saved["handback_typed"]), (line, card, mark))
                    self.assertNotIn("card_pending", saved)
                    self.assertNotIn("card_sent", saved)
                    self.assertFalse(notice_path.exists() or tmp_path.exists())

                    with ExitStack() as stack:
                        real_notifier(stack, gone=recovery != "seat")
                        if recovery == "notice":
                            jobs.deliver_job_handbacks(self.logs.append)
                            jobs.deliver_job_handbacks(self.logs.append)
                            done = jobs.read_job(self.job_dir)
                            self.assertEqual(done["card_sent"],
                                             {"kind": "needs", "at": saved["finished_at"]})
                            self.assertFalse(set(jobs.LINE_STRUCK) & set(done))
                            notice = json.loads(notice_path.read_text())
                            self.assertEqual((notice["text"], notice["source"]),
                                             (card, f"job:job-acme:{saved['finished_at']}"))
                        elif recovery == "seat":
                            jobs.deliver_job_handbacks(self.logs.append)
                            jobs.deliver_job_handbacks(self.logs.append)
                            done = jobs.read_job(self.job_dir)
                            self.assertEqual((self.typed, notice_path.exists()), ([line], False))
                            self.assertEqual(done["card_sent"],
                                             {"kind": "handback", "at": saved["finished_at"]})
                            self.assertFalse(set(jobs.LINE_SAID) & set(done))
                        else:
                            jobs.answer_job_line({"run_id": "run-a"})
                            withdrawn = jobs.read_job(self.job_dir)
                            self.assertEqual(withdrawn["card_sent"],
                                             {"kind": "resumed", "at": saved["finished_at"]})
                            self.assertFalse(set(jobs.LINE_STRUCK) & set(withdrawn))
                            jobs.deliver_job_handbacks(self.logs.append)
                            self.assertEqual((self.typed, notice_path.exists()), ([], False))

        # 2. Launcher clears handback_pending before the notice rename makes it visible, and
        # aborts publication cleanly if the job is superseded before that rename.
        reset()
        seen_before_replace = []

        def check_before_replace(target, dest):
            if target == tmp_path and dest == notice_path:
                seen_before_replace.append("handback_pending" in jobs.read_job(self.job_dir))
            return real_replace(target, dest)

        with patch.object(Path, "replace", check_before_replace):
            rc, _, _, _, _ = run_caller("launcher", merged)
        self.assertEqual((rc, seen_before_replace, notice_path.exists()), (0, [False], True))
        self.assertEqual(jobs.read_job(self.job_dir)["card_sent"]["kind"], "needs")

        reset()
        superseded = {}

        def supersede_during_write(target, *args, **kwargs):
            res = real_write_text(target, *args, **kwargs)
            if target == tmp_path:
                cur = jobs.read_job(self.job_dir)
                superseded.update(cur, finished_at=cur["finished_at"] + 10)
                real_save_job(self.job_dir, superseded)
            return res

        with patch.object(Path, "write_text", supersede_during_write):
            rc, _, _, _, _ = run_caller("launcher", merged)
        self.assertEqual((rc, notice_path.exists(), tmp_path.exists()), (0, False, False))
        self.assertEqual(jobs.read_job(self.job_dir), superseded)

        # 3. Preserve existing behaviour at rename, after rename, and on repeated/suppressed notices.
        def fail_rename(target, dest):
            if target == tmp_path and dest == notice_path:
                raise enospc
            return real_replace(target, dest)

        for via in ("launcher", "tick"):
            for case in ("rename_error", "after_rename", "repeated", "suppressed"):
                with self.subTest(via=via, case=case):
                    reset()
                    with ExitStack() as stack:
                        if case == "rename_error":
                            stack.enter_context(patch.object(Path, "replace", fail_rename))
                        elif case == "after_rename":
                            stack.enter_context(patch.object(notify, "transition", return_value=1))
                        elif case == "repeated":
                            stack.enter_context(patch.object(jobs.time, "time", return_value=9990))
                            notify.record(SEAT, "needs", "job job-acme: all 1 tasks finished",
                                          source="job:job-acme:9990", watcher=False)
                            stack.enter_context(patch.object(notify, "transition", return_value=1))
                        rc, _, _, _, _ = run_caller(
                            via, merged, role="worker" if case == "suppressed" else "orchestrator")
                    saved = jobs.read_job(self.job_dir)
                    self.assertFalse(set(jobs.LINE_STRUCK) & set(saved))
                    if case == "suppressed":
                        self.assertEqual((rc, notice_path.exists()), (0, False))
                        self.assertEqual(saved["card_sent"]["kind"], "needs")
                    else:
                        self.assertEqual(rc, 1 if via == "launcher" else 0)
                        self.assertTrue(saved.get("card_pending"))
                        self.assertEqual(notice_path.exists(), case != "rename_error")

        # 4. Launcher still durably clears handback_pending before desktop send or final mark
        # on repeated, suppressed, and generic lock-refusal paths.
        lock_path = notice_path.with_suffix(".lock")
        for mode in ("repeat", "suppressed", "generic"):
            with self.subTest(launcher_clear=mode):
                reset()
                if lock_path.is_dir():
                    lock_path.rmdir()
                else:
                    lock_path.unlink(missing_ok=True)
                desktop, fail_key = [], "card_pending" if mode == "generic" else "card_sent"

                def fail_final_mark(path, contents, *args, **kwargs):
                    if (path == jobs.receipt_path(self.job_dir).with_suffix(".tmp")
                            and fail_key in json.loads(contents)):
                        raise enospc
                    return real_write_text(path, contents, *args, **kwargs)

                def capture_terminal(*_a, **_kw):
                    desktop.append(bool(jobs.read_job(self.job_dir).get("handback_pending")))
                    return True

                with ExitStack() as stack:
                    if mode == "repeat":
                        stack.enter_context(patch.object(jobs.time, "time", return_value=9990))
                        notify.record(SEAT, "needs", "job job-acme: all 1 tasks finished",
                                      source="job:job-acme:9990", watcher=False)
                    elif mode == "generic":
                        lock_path.mkdir()
                    stack.enter_context(patch.object(notify, "terminal_notice",
                                                     side_effect=capture_terminal))
                    stack.enter_context(patch.object(Path, "write_text", fail_final_mark))
                    with self.assertRaises(OSError) as raised:
                        run_caller("launcher", merged,
                                   role="worker" if mode == "suppressed" else "orchestrator")
                if lock_path.is_dir():
                    lock_path.rmdir()
                self.assertEqual(raised.exception.errno, errno.ENOSPC)
                self.assertFalse(jobs.read_job(self.job_dir).get("handback_pending"))
                self.assertEqual(desktop, [False] if mode == "repeat" else [])

    def test_a_line_too_long_to_type_is_typed_into_no_seat(self):
        line = f"job job-acme: b.md: BLOCKED: {REASON}. Result: x. Decide the next step."
        self.assertEqual(jobs.job_hand_back(SEAT, line, self.logs.append), "busy")
        self.assertEqual(self.typed, [])
        # the same ending cut to fit is typed
        self.assertEqual(jobs.job_hand_back(SEAT, jobs.seat_line(self.job_dir, line),
                                            self.logs.append), "sent")
        self.assertEqual(len(self.typed), 1)


if __name__ == "__main__":
    unittest.main()
