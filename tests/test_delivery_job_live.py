"""An ordered job's line of every task merged waits for those merges to go live.  Offline.

Its seat's plan holding no open line, the job's one line is the seat's only word of its tasks
going live (`job.in_order`), so it stays pending (`job.waits_live`) while a merge it tells of is
`watch.awaiting_live`, and the tick types it once, when none is or the health window is past.
A line needing a decision, or a seat with an open line, is typed at once, whatever still waits.  The seat is faked as
`test_job_ending_fits_composer` fakes it; the health window reads an injected clock.
"""

from contextlib import nullcontext, redirect_stdout
import io
import shutil
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, done_check, job as jobs, notify, orch, plan, status, watch
from agentkit import record as run_record

SEAT = "seat-acme"
MERGED_AT = 9000    # before the job's own ending, at the sandbox's clock of 10000


class DeliveryJobLive(Sandbox):
    def setUp(self):
        super().setUp()
        self.typed, self.cards, self.logs, self.at = [], [], [], MERGED_AT + 60
        seat = {"name": SEAT, "path": str(self.root), "created": 1, "attached": False,
                "exited": False, "legacy": False, "resumable": False}
        live = watch.awaiting_live
        for target, name, fake in (
                (orch, "sessions", lambda: [dict(seat)]),
                (orch, "listing", lambda *a, **k: [dict(seat)]),
                (orch, "tmux_out", AssertionError("tmux was called")),
                (watch, "_editor_kept", lambda *a: {}),
                (watch, "pinned", lambda session: session),
                (watch, "seat_model", lambda *a: ("claude", "anthropic")),
                (watch, "live_state", lambda *a, **k: {
                    "state": "at_prompt", "rule": "prompt.composer", "authority": "screen",
                    "evidence": "", "began": 9000, "since": 9000, "hooked": None,
                    "hooked_event": None}),
                (watch, "pane_text", lambda *a, **k: "❯\n"),
                (watch, "type_checked", self.send),
                (watch, "pane_unread", lambda *a: False),
                (watch.time, "sleep", lambda _s: None),
                (watch, "awaiting_live", lambda state, now=None: live(state, self.at)),
                # a merge awaiting live starts its follower as it is saved: the test says when
                (watch, "start_live_probe", lambda run_dir: None),
                (notify, "shaped", lambda kind, text, **k: self.cards.append(text) or 0)):
            self.stack.enter_context(patch.object(target, name, side_effect=fake))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        config.save_session(self.cfg, SEAT, "fable", ["astra"],
                            {"cwd": str(self.root), "created": 100,
                             "conversation": "thread-seat", "id_source": orch.LAUNCHER})
        self.job_dir = config.JOBS / "job-acme"
        self.job_dir.mkdir(parents=True)

    def send(self, session, text, log, harness=None, guard=nullcontext,
             veto=lambda _name: False, typed=lambda: None, **_kw):
        with guard() as held:
            if veto(held if held is not None else session["name"]):
                return False
        typed()
        self.typed.append(text)
        return True

    def merged(self, name, **extra):
        """A task's run merged at MERGED_AT on a project whose `health:` has yet to pass."""
        (config.RUNS / name).mkdir(exist_ok=True)
        run_record.save_state(config.RUNS / name, {
            "run_id": name, "job_id": "job-acme", "launched_session": SEAT, "state": "pass",
            "merged": True, "repo": str(self.root), "finished_at": MERGED_AT,
            "health": {"command": "curl -fs https://acme.example/health"}, **extra})
        return {"name": f"{name}.md", "state": "merged", "after": [], "run_id": name,
                "verdict_line": f"{name}.md: PASS"}

    def live(self, name):
        with run_record.record(config.RUNS / name) as state:
            state["live_at"] = self.at

    def end(self, *tasks):
        """The job's own loop, every task settled: its ending saved, and its line typed or not."""
        jobs.run_job_loop({}, self.job_dir, {"job_id": "job-acme", "seat": SEAT,
                                             "opts": {"--in-order": True}, "tasks": [*tasks]})
        return jobs.read_job(self.job_dir)

    def tick(self):
        jobs.deliver_job_handbacks(self.logs.append)

    def assert_told_once(self, job):
        """The line the job's ending saved, typed once and struck off."""
        line = job["handback_pending"]
        self.assertEqual(self.typed, [line])
        after = jobs.read_job(self.job_dir)
        self.assertEqual(after["card_sent"], {"kind": "handback", "at": job["finished_at"]})
        self.assertNotIn("handback_pending", after)
        self.tick()
        self.assertEqual((self.typed, self.cards), ([line], []))

    def test_its_line_waits_for_the_last_merge_to_go_live_and_is_typed_once(self):
        # every line ticked: the check of the finished plan its seat owes is no open line
        plan.write(SEAT, ["- [x] the API answers"])
        self.stack.enter_context(patch.object(done_check, "owed", return_value=True))
        job = self.end(self.merged("a"), self.merged("b"))
        self.assertTrue(job["finished_at"])
        self.assertEqual(job["handback_pending"], f"job job-acme: all 2 tasks finished. Result: "
                         f"{self.job_dir / 'log.txt'}. Decide the next step.")
        self.assertEqual(self.typed, [])
        self.tick()
        self.live("a")
        self.tick()
        self.assertEqual(self.typed, [])
        self.assertEqual(jobs.read_job(self.job_dir), job)
        self.live("b")
        self.tick()
        self.assert_told_once(job)

    def test_its_line_says_its_seat_is_closed_only_until_that_is_open_again(self):
        def pending():
            with redirect_stdout(io.StringIO()) as said:
                status.cmd_status(["--pending"])
            return [row.strip() for row in said.getvalue().splitlines() if "hand-back" in row]

        task = self.merged("a")
        self.live("a")
        watch.seat_write(SEAT, closed_by_owner=True)
        with patch.object(orch, "watching", return_value=False):
            job = self.end(task)
            self.tick()
        self.assertEqual(pending(), ["hand-back waiting: session closed by the owner"])
        with patch.object(jobs, "job_hand_back", return_value="busy"):
            self.tick()         # its session stands, still marked closed
            watch.seat_write(SEAT, closed_by_owner=None)
            with patch.object(orch, "watching", return_value=False):
                self.tick()     # busy as a seat that could not be read is: nobody saw it open
        self.assertEqual(pending(), ["hand-back waiting: session closed by the owner"])
        (later := config.JOBS / "job-later").mkdir()
        jobs.save_job(later, {"seat": "later", "finished_at": 9990, "handback_pending": "done"})
        with patch.object(watch, "pane_text", return_value="\u276f half a thought\n"):
            with patch.object(jobs, "save_job", side_effect=OSError("full")), \
                    patch.object(watch, "tell_gone", return_value=None) as next_seat:
                self.tick()     # a reason that cannot be taken off holds up no other seat's line
            self.assertEqual(next_seat.call_args.args[3], "later")
            self.assertEqual(jobs.read_job(self.job_dir)["handback_wait_reason"],
                             watch.OWNER_CLOSED_REASON)
            shutil.rmtree(later)
            # open again, which its receipt has yet to hear
            self.assertEqual(pending(), ["hand-back waiting: until its chat is free"])
            self.tick()     # opened again, and its composer holds its owner's text
        self.assertEqual(pending(), ["hand-back waiting: until its chat is free"])
        self.tick()
        self.assert_told_once(job)

    def test_its_line_says_what_keeps_it_from_an_open_seat(self):
        self.end(self.merged("a"))
        for look, why in (({"state": "at_prompt"}, "a merge it tells of is not live yet"),
                          ({"state": "working"}, "its chat is in a turn"),
                          ({"state": "at_prompt", "hooked": "working", "hooked_event": "UserPromptSubmit"},
                           "its chat is in a turn"),
                          ({"state": "draft"}, "its chat is in a turn"),
                          ({"state": "asking"}, "its chat has a question open"),
                          ({"state": "draft", "hooked": None}, "its chat holds unsent text"),
                          ({"state": "draft", "server": True}, "until its chat is free"),
                          ({"server": None}, "its chat cannot be reached yet"),
                          ({"state": "at_prompt", "server": True, "unasked": {"text": "Ship it?"}},
                           "its chat has a question to ask first"),
                          ({"midturn": {"at": 1}}, "its chat goes on with its cut-off turn first"),
                          ({"midturn": None, "usage_wait": True}, "until its chat is free"),
                          ({"usage_wait": {"signed_out": True}}, "its session is out of usage"),
                          ({"seat_paused": True}, "its session is paused"),
                          ({"gone": True}, "its session is closed")):
            watch.seat_write(SEAT, **look)
            config.set_seat_paused(SEAT, "seat_paused" in look)
            for view in ("", "--pending", "--history --plain", "job-acme --why", "job-acme --json", "--pending --json"):
                with (self.subTest(why, view=view), redirect_stdout(io.StringIO()) as said,
                      patch.object(orch, "watching", return_value="gone" not in look),
                      patch.object(watch, "_main_route", return_value=(None, look.get("server", False)))):
                    status.cmd_status(view.split())
                    line = '"handback_wait_reason": "%s"' if "--json" in view else "\n  hand-back waiting: %s\n"
                    self.assertIn(line % why, said.getvalue())
            self.live("a")

    def test_past_the_health_window_its_line_is_typed(self):
        job = self.end(self.merged("a"), self.merged("b"))
        self.at = MERGED_AT + watch.AFTER_MERGE_WINDOW
        self.tick()
        self.assertEqual(self.typed, [])
        self.at += 1
        self.tick()
        self.assert_told_once(job)

    def test_a_run_resumed_since_the_job_ended_tells_its_own_going_live(self):
        job = self.end(self.merged("a"), self.merged("b"))
        self.live("a")
        self.at = job["finished_at"] + 60
        self.merged("b", finished_at=job["finished_at"] + 1)
        self.tick()
        self.assert_told_once(job)

    def test_a_task_already_on_its_branch_waits_with_the_merge(self):
        job = self.end(self.merged("a"), {"name": "b.md", "state": "passed", "after": [],
                                          "verdict_line": "b.md: PASS, passed"})
        self.tick()
        self.assertEqual(self.typed, [])
        self.live("a")
        self.tick()
        self.assert_told_once(job)

    def test_merges_with_no_live_check_wait_for_nothing(self):
        # a record holding its time as text reads no window either
        self.end(self.merged("a", health={}, finished_at=str(MERGED_AT)),
                 self.merged("b", health={}))
        self.assertEqual(len(self.typed), 1, self.logs)

    def test_a_decision_needed_is_typed_while_another_merge_waits(self):
        blocked = {"name": "b.md", "state": "blocked", "after": [],
                   "verdict_line": "b.md: BLOCKED: needs you (fixtures/api.json is missing)"}
        job = self.end(self.merged("a"), blocked)
        self.assertEqual(len(self.typed), 1, self.logs)
        self.assertTrue(self.typed[0].startswith(f"job job-acme: {blocked['verdict_line']}"))
        self.assertEqual(job["card_sent"]["kind"], "handback")

    def test_a_seat_owing_work_hears_at_once(self):
        plan.write(SEAT, ["- [ ] the API answers"])
        self.end(self.merged("a"), self.merged("b"))
        self.assertEqual(len(self.typed), 1, self.logs)

    def test_a_healthy_seat_with_an_unreadable_plan_hears_at_once(self):
        config.rename_session("old-acme", SEAT)
        config.plan_path(SEAT).write_bytes(b"- [ ] repair the API\n\xff")
        result = self.end(self.merged("a"))
        self.assertEqual(len(self.typed), 1, self.logs)
        self.assertEqual(result["card_sent"]["kind"], "handback")
        self.typed.clear()
        jobs.save_job(self.job_dir, {"seat": "old-acme", "job_id": "job-acme",
                                     "finished_at": 9990, "handback_pending": "job finished",
                                     "opts": {"--in-order": True}, "tasks": [self.merged("b")]})
        self.tick()
        self.assertEqual(self.typed, ["job finished"])
        self.assertEqual(jobs.read_job(self.job_dir)["card_sent"]["kind"], "handback")
        self.assertEqual(self.cards, [])

    def test_a_renamed_seat_follows_its_plan_while_waiting_for_live(self):
        config.rename_session("old-acme", SEAT)
        job = {"job_id": "job-acme", "seat": "old-acme",
               "opts": {"--in-order": True}, "tasks": [self.merged("a")]}
        self.assertTrue(jobs.waits_live(job))
        plan.write(SEAT, ["- [ ] the API answers"])
        self.assertFalse(jobs.waits_live(job))

    def test_an_ordered_job_still_waits_for_live_when_a_torn_seat_repairs_mid_tick(self):
        config.rename_session("old-acme", SEAT)
        path = config.session_path(SEAT)
        replacement = path.with_suffix(".repaired")
        replacement.write_bytes(path.read_bytes())
        path.write_text('{"conversation":')
        first = {"seat": "old-acme", "job_id": "job-acme", "finished_at": 9990,
                 "handback_pending": "job finished", "opts": {"--in-order": True},
                 "tasks": [self.merged("a")]}
        jobs.save_job(self.job_dir, first)
        lookup = config._lookup_session

        def repair_after_failed_lookup(name, *args, **kwargs):
            try:
                return lookup(name, *args, **kwargs)
            except config.Error:
                if name == "old-acme" and replacement.exists():
                    replacement.replace(path)
                raise

        with patch.object(config, "_lookup_session", side_effect=repair_after_failed_lookup):
            self.tick()
        self.assertEqual(jobs.read_job(self.job_dir), first)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.live("a")
        self.tick()
        self.assertEqual(self.typed, ["job finished"])

    def test_an_ordered_job_waits_for_live_when_a_seat_tears_during_plan_lookup(self):
        config.rename_session("old-acme", SEAT)
        path = config.session_path(SEAT)
        recovery = path.with_suffix(".recovered")
        recovery.write_bytes(path.read_bytes())
        lookup = config._lookup_session
        read_plan = plan.lines
        events = []

        def tear_after_lookup(name, *args, **kwargs):
            resolved = lookup(name, *args, **kwargs)
            if name == "old-acme" and not events:
                events.append("seat was readable")
                path.write_text('{"conversation":')
            return resolved

        def repair_after_plan_error(name):
            try:
                return read_plan(name)
            except config.Error as exc:
                if events == ["seat was readable"] and str(path) in str(exc):
                    events.append("plan lookup hit the torn seat")
                    recovery.replace(path)
                raise

        first = {"seat": "old-acme", "job_id": "job-acme", "finished_at": 9990,
                 "handback_pending": "job finished", "opts": {"--in-order": True},
                 "tasks": [self.merged("a")]}
        jobs.save_job(self.job_dir, first)
        with patch.object(config, "_lookup_session", side_effect=tear_after_lookup), \
                patch.object(plan, "lines", side_effect=repair_after_plan_error):
            self.tick()
        self.assertEqual(events, ["seat was readable", "plan lookup hit the torn seat"])
        self.assertEqual(jobs.read_job(self.job_dir), first)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.live("a")
        self.tick()
        self.assertEqual(self.typed, ["job finished"])


if __name__ == "__main__":
    unittest.main()
