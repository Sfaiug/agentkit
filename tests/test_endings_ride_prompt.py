"""A prompt that starts a seat's turn carries the run notices still waiting for it, once.

Offline: the real prompt hook and run records, in a temporary HOME.
"""

import json
import os
import subprocess
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, handback, job as jobs, orch, record, watch

SEAT = "fix-api"
CONVERSATION = "acme-conversation"
PR = "https://github.com/acme/widget/pull/7"


class EndingsRidePrompt(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        config.ensure_dirs()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {
            "cwd": str(self.root), "conversation": CONVERSATION,
            "id_source": "launcher", "resumable": True})
        rules = config.seat_rulebook(SEAT)
        config.rulebook_path(SEAT).write_text(rules)
        config.update_session(SEAT, rulebook_sha=config.rulebook_digest(rules))

    def waiting(self, name, owner=SEAT, **extra):
        """An ending its seat was busy for: deferred by `hand_back`, typed by nobody yet."""
        return self.ended(name, owner=owner, state="fail", verdict="FAIL",
                          handback_pending=True, **extra)

    def live(self, name, owner=SEAT, **extra):
        return self.ended(name, owner=owner, **{
            "merged": True, "live_at": 9995, "pr": PR,
            "handed_back": 9991, "reported": True, **extra})

    def hook(self, prompt="Add these posts to the queue."):
        result = subprocess.run(
            ["bash", str(REPO / "hooks/seat-state.sh")],
            input=json.dumps({"hook_event_name": "UserPromptSubmit",
                              "session_id": CONVERSATION, "prompt": prompt}),
            text=True, capture_output=True, timeout=30,
            env={"HOME": str(self.root), "PATH": os.environ["PATH"],
                 "AGENTKIT_SESSION": SEAT, "AK_RUN_ROLE": "orchestrator"})
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        if not result.stdout:
            return ""
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_the_owners_prompt_carries_every_waiting_ending_once(self):
        first, second = self.waiting("fix-parser"), self.waiting("fix-schema")
        context = self.hook()
        for run_dir in (first, second):
            self.assertIn(f"run {run_dir.name} FAIL (", context)
            said = record.read_state(run_dir)
            self.assertTrue(handback.already_handed_back(said))
            self.assertNotIn("handback_pending", said)
        self.assertEqual(context.count(" Next: "), 2)
        self.assertEqual(self.hook(), "")

    def test_an_ending_being_typed_or_another_seats_stays_waiting(self):
        typing = self.waiting("fix-parser")
        entered = self.waiting("fix-schema", handback_typed={"line": "run fix-schema"})
        other = self.waiting("fix-billing", owner="acme-web")
        with handback.delivery_lock(typing):
            self.assertEqual(self.hook(), "")
        for run_dir in (typing, entered, other):
            self.assertTrue(record.read_state(run_dir)["handback_pending"])
        self.assertIn("run fix-parser FAIL (", self.hook())

    def test_a_finished_jobs_line_rides_once(self):
        for name, extra in (("done", {}), ("typing", {}), ("other", {"seat": "acme-web"}),
                            ("queued", {"handback_typed": {"message_id": "1"}})):
            (config.JOBS / name).mkdir(parents=True)
            jobs.save_job(config.JOBS / name, {
                "job_id": name, "seat": SEAT, "finished_at": 9980, "opts": {}, "tasks": [],
                "handback_pending": f"job {name}: all 2 tasks finished.", **extra})
        self.waiting("fix-parser")
        (linked := self.root / "linked").symlink_to(self.root)      # its harness's way home
        with handback.delivery_lock(config.JOBS / "typing"), patch.object(self, "root", linked):
            told = self.hook().splitlines()[1:]
        self.assertEqual(told[0], "job done: all 2 tasks finished.")
        self.assertIn("run fix-parser FAIL (", told[1])
        self.assertEqual(self.hook().splitlines()[1:], ["job typing: all 2 tasks finished."])
        self.assertEqual(self.hook(), "")
        self.assertEqual(jobs.read_job(config.JOBS / "done")["card_sent"]["kind"], "handback")
        self.assertTrue(all(jobs.read_job(config.JOBS / name)["handback_pending"]
                            for name in ("queued", "other")))

    def test_a_pile_too_long_for_one_prompt_rides_with_several_each_line_whole(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        question = "Which schema should the parser read? " * 60 + "The old one?"
        config.notify_path(SEAT).write_text(json.dumps(
            {"kind": "needs", "text": question, "time": 9000}))
        for number in range(40):
            (config.JOBS / f"job-{number}").mkdir(parents=True)
            jobs.save_job(config.JOBS / f"job-{number}", {
                "job_id": f"job-{number}", "seat": SEAT, "finished_at": 9000, "opts": {},
                "tasks": [], "handback_pending": f"job job-{number}:" + " its check fails." * 20})
            self.waiting(f"run-{number}")
            self.live(f"live-{number}")
        contexts = [self.hook() for _ in range(4)]
        self.assertTrue(all(question in said and len(said) <= 10000 for said in contexts))
        for line in ("job job-{}: ", "run run-{} FAIL (", "run live-{} is live: "):
            self.assertEqual(["".join(contexts).count(line.format(number))
                              for number in range(40)], [1] * 40)

    def test_rules_ak_cannot_read_take_no_ending_with_them(self):
        self.waiting("fix-parser")
        (config.HOME / "rules.md").mkdir()
        self.assertIn("run fix-parser FAIL (", self.hook())

    def test_waiting_live_notices_ride_once_and_a_tick_with_an_old_snapshot_types_none(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        first = self.live("run-live")
        second = self.live("run-both", handback_pending=True, handed_back=None, reported=False)
        snapshots = [(directory, record.read_state(directory)) for directory in (first, second)]
        context = self.hook()
        self.assertIn("run run-both finished PASS", context)
        for directory, stale in snapshots:
            self.assertIn(f"run {directory.name} is live: {PR}.", context)
            said = record.read_state(directory)
            self.assertEqual(said["live_at"], stale["live_at"])
            self.assertTrue(said["live_notified"])
            with patch.object(watch, "after_merge_live", return_value=True), \
                    patch.object(orch, "find", return_value={"name": SEAT}), \
                    patch.object(watch, "type_at_prompt", return_value=True) as typed:
                watch.after_merge_health(directory, stale, "acme/widget", "a" * 40,
                                         PR, 10000, False, lambda _line: None, {})
            typed.assert_not_called()
        self.assertEqual(self.hook(), "")

    def test_live_notices_being_typed_or_another_seats_stay_waiting(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        typing = self.live("run-typing")
        entered = self.live("run-entered", live_typed={"line": "run run-entered is live"})
        other = self.live("run-other", owner="acme-web")
        self.live("run-told", live_notified=9996)
        self.live("run-unmerged", merged=False)
        self.live("run-unproven", live_at=None)
        with handback.delivery_lock(typing):
            self.assertEqual(self.hook(), "")
        for directory in (typing, entered, other):
            self.assertNotIn("live_notified", record.read_state(directory))
        self.assertIn("run run-typing is live:", self.hook())
        for directory in (entered, other):
            self.assertNotIn("live_notified", record.read_state(directory))

    def test_a_held_merge_waits_through_prompts_then_rides_in_one_line_with_live(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        self.stack.enter_context(patch.object(watch, "start_live_probe"))
        directory = self.live("run-awaits", live_at=None, handed_back=None, reported=False,
                              handback_pending=True, finished_at=9990,
                              repo=str(self.root), health={"command": "false"})
        with record.record(directory) as current:
            current["review"].update(head_sha="a" * 40, tree_sha="b" * 40)
        self.assertEqual(handback.riding(SEAT), "")
        self.assertTrue(record.read_state(directory)["handback_pending"])
        with record.record(directory) as current:
            current["live_at"] = 9995
        _, line = handback.riding(SEAT).splitlines()
        self.assertIn("run run-awaits finished PASS", line)
        self.assertIn("run run-awaits is live:", line)
        self.assertTrue(record.read_state(directory)["live_notified"])
        self.assertEqual(handback.riding(SEAT), "")

    def test_a_live_notice_does_not_ride_when_the_seat_owes_nothing(self):
        directory = self.live("run-live")
        self.assertEqual(self.hook(), "")
        self.assertNotIn("live_notified", record.read_state(directory))

    def test_live_landing_after_a_look_printed_still_rides_the_next_prompt(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        directory = self.live("run-late-live", live_at=None, handed_back=None,
                              reported=False, handback_pending=True)
        snapshot = record.read_state(directory)
        self.assertNotIn(f"run {directory.name} is live:", handback.look_line(directory, snapshot))
        with record.record(directory) as current:
            current["live_at"] = 9996
        handback.printed_at_look(directory, snapshot)
        self.assertNotIn("live_notified", record.read_state(directory))
        self.assertIn(f"run {directory.name} is live:", self.hook())

    def test_a_prompt_during_live_typing_leaves_the_delivery_to_the_tick(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        directory = self.live("run-live")

        def send(_seat, _line, _log, **_kw):
            self.assertEqual(self.hook(), "")
            self.assertNotIn("live_notified", record.read_state(directory))
            return True

        with patch.object(watch, "after_merge_live", return_value=True), \
                patch.object(orch, "find", return_value={"name": SEAT}), \
                patch.object(watch, "type_at_prompt", side_effect=send) as typed:
            watch.after_merge_health(directory, record.read_state(directory), "acme/widget",
                                     "a" * 40, PR, 10000, False, lambda _line: None, {})
        typed.assert_called_once()
        self.assertTrue(record.read_state(directory)["live_notified"])
        self.assertEqual(self.hook(), "")

    def test_a_prompt_that_is_no_words_of_a_turn_leaves_them_waiting(self):
        run_dir = self.waiting("fix-parser")
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        live = self.live("run-live")
        for prompt in ("/rename fix-api", "<task-notification>done</task-notification>"):
            with self.subTest(prompt=prompt):
                self.assertNotIn("fix-parser", self.hook(prompt))
                self.assertTrue(record.read_state(run_dir)["handback_pending"])
                self.assertNotIn("live_notified", record.read_state(live))

    def test_unreadable_finish_and_live_times_sort_as_undated_beside_numeric_notices(self):
        config.plan_path(SEAT).write_text("- [ ] the parser is live\n")
        (config.JOBS / "job-text").mkdir(parents=True)
        jobs.save_job(config.JOBS / "job-text", {
            "job_id": "job-text", "seat": SEAT, "finished_at": "unknown", "opts": {}, "tasks": [],
            "handback_pending": "job job-text: all 2 tasks finished."})
        runs = [
            self.ended(name, owner=SEAT, state="error", verdict=None, handback_pending=True,
                       finished_at=finish)
            for name, finish in (("run-text", "unknown"), ("run-huge", 10**400),
                                 ("run-nan", float("nan")), ("run-early", 9900.0))
        ]
        live_bad = self.live("live-text", live_at="unknown")
        live_dated = self.live("live-late", live_at=9950.0)
        told = handback.riding(SEAT).splitlines()[1:]
        self.assertEqual(len(told), 7)
        for token in ("job job-text:", "run-text", "run-huge", "run-nan",
                      "run-early", "live-text", "live-late"):
            self.assertTrue(any(token in line for line in told), (token, told))
        self.assertIn("run-early", told[-2])
        self.assertIn("live-late", told[-1])
        for directory in runs:
            said = record.read_state(directory)
            self.assertTrue(said.get("reported"))
            self.assertNotIn("handback_pending", said)
        for directory in (live_bad, live_dated):
            self.assertTrue(record.read_state(directory).get("live_notified"))
        self.assertEqual(handback.riding(SEAT), "")


if __name__ == "__main__":
    unittest.main()
