"""Run notices share the typed line's bound; the full result keeps every follow-up.

Offline: a temporary HOME and a fake seat whose composer shows only a prefix of an
oversized line. The real confirmed send must get its Enter and leave no unsent notice.
"""

from concurrent.futures import ThreadPoolExecutor
import os
import unittest
from unittest.mock import patch

from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import config, gitcall, handback, land, orch, record, run, transitions, watch, worktrees


PR = "https://github.com/acme/widget/pull/7"
DONE = {"state": "not_needed", "not_needed": "the fix is on main: " + "the whole reason " * 100}  # still compacted
_REAL_ORCH = {name: getattr(orch, name) for name in ("find", "watching", "sessions")}


class RunNotice(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_RUN_ROLE": "orchestrator",
            "AK_NOTIFY_SINK": "dry-run"}))
        self.seat = {"name": "fix-api", "created": 100, "legacy": False}
        config.save_session(self.cfg, "fix-api", "opus", ["astra"], {
            "cwd": str(self.root), "created": 100, "conversation": "fixture-thread"})
        self.composer, self.sent, self.keys, self.logs = "", [], [], []
        self.visible = watch.longest()
        self.stack.enter_context(patch.object(orch, "find", return_value=self.seat))
        self.stack.enter_context(patch.object(orch, "watching", return_value=True))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(watch, "at_prompt", return_value=True))
        self.stack.enter_context(patch.object(watch, "pane_unread", return_value=False))
        self.stack.enter_context(patch.object(watch, "pane_text", side_effect=lambda *_a, **_kw:
                                             "❯ " + self.composer[:self.visible] + "\n"))
        self.stack.enter_context(patch.object(watch, "seat_model", return_value=("claude", "acme")))
        self.stack.enter_context(patch.object(worktrees, "_drop_told"))
        self.elapsed = 0
        clock = Clock(lambda gap: setattr(self, "elapsed", self.elapsed + gap))
        clock.monotonic = lambda: self.elapsed
        self.stack.enter_context(patch.object(watch, "time", clock))

    def tmux(self, *args, **_kw):
        if args[0] == "list-buffers":
            return 0, ""      # no text ak's editor keeps
        if args[-1] in (orch.PANE_OPTION, "#{pane_id}", "#{pane_id}\t#{pane_pid}"):
            return 1, ""      # no pane named: keys go to the seat's current one
        self.assertEqual(args[0], "send-keys")
        self.keys.append(args[-1])
        if "-l" in args:
            self.composer += args[-1]
        elif args[-1] == "Enter":
            self.sent.append(self.composer)
            self.composer = ""
        return 0, ""

    def result(self, name="fix-api", **extra):
        directory = self.ended(name, owner="fix-api", **{
            "no_merge": True,
            "rounds": 3, "round_summaries": [], "findings": "", "branch": "ak/fix-api",
            "base_sha": "a" * 40, "worktree": str(self.root), **extra})
        state = record.read_state(directory)
        with patch.object(run, "git", return_value="(fixture diff)"), patch.object(gitcall, "git", return_value="(fixture diff)"):
            run.write_result(directory, state, [])
        return directory, state

    def followups(self, count, **extra):
        """A pass not merged whose reason outgrows any composer, with that many review
        follow-ups: only its result holds them whole."""
        items = [f"api.py:{i + 1} - defect {i + 1}: " + "complete evidence " * 25
                 for i in range(count)]
        return self.result(followups=items, merge_note="the delivery stopped: "
                           + "the whole reason " * 100, **extra)

    def test_a_long_ending_gets_enter_and_leaves_nothing_pending(self):
        directory, state = self.followups(2)
        # The original notice is larger than the whole composer, even without its result.
        self.assertGreater(len(state["merge_note"]), self.visible)
        run.announce(state, directory, self.logs.append, self.cfg)
        self.assertEqual(self.keys[-1], "Enter")
        self.assertEqual(self.composer, "")
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(watch.too_long(self.sent[0]))
        self.assertIn("result.md", self.sent[0])
        saved = record.read_state(directory)
        self.assertTrue(saved["handed_back"])
        self.assertNotIn("handback_pending", saved)
        result = (directory / "result.md").read_text()
        self.assertIn(state["merge_note"], result)
        for item in state["followups"]:
            self.assertIn(item, result)

    def test_any_number_of_followups_is_retained(self):
        directory, state = self.followups(1000)
        self.assertIsNone(watch.too_long(handback.handback_line(state, directory, self.cfg)))
        result = (directory / "result.md").read_text()
        for item in state["followups"]:
            self.assertIn(item, result)

    def test_a_merges_plan_lines_refusals_and_fix_runs_are_whole_in_its_result(self):
        """A merge is typed into no seat: its result is what names what it handed on."""
        directory, state = self.result(merged=True, pr=PR,
                                       followups=["api.py:1 - " + "evidence " * 200])
        refusal = "the check cannot run: " + "failure evidence " * 100
        handed = {"followup_plan": [{"outcome": "Fix api.py:1", "refused": refusal}],
                  "followup_runs": [f"fix-api-{i}" for i in range(100)]}
        handback.followups_handed(directory, state, handed)
        result = (directory / "result.md").read_text()
        self.assertIn(refusal, result)
        for name in handed["followup_runs"]:
            self.assertIn("- " + name + "\n", result)

    def test_a_fitting_ending_is_unchanged_including_at_the_bound(self):
        directory, state = self.result(merged=True, pr=PR, followups=["api.py:1 - a defect"])
        expected = (f"run {directory.name} finished PASS merged: {PR}. "
                    f"Result: {directory / 'result.md'}. Decide the next step.")
        self.assertEqual(handback.handback_line(state, directory, self.cfg), expected)
        with patch.object(watch, "longest", return_value=len(expected)):
            self.assertEqual(handback.handback_line(state, directory, self.cfg), expected)
        with patch.object(watch, "longest", return_value=len(expected) - 1):
            line = handback.handback_line(state, directory, self.cfg)
            self.assertIsNone(watch.too_long(line))
            self.assertIn("1 review follow-ups", line)
            self.assertNotEqual(line, expected)

    def test_the_same_byte_bound_as_tell_is_applied(self):
        directory, state = self.result()
        state["merge_note"] = "é" * 250
        with patch.object(watch, "MAX_BYTES", 500):
            line = handback.handback_line(state, directory, self.cfg)
            self.assertIsNone(watch.too_long(line))
            self.assertLessEqual(len(line.encode("utf-8")), watch.MAX_BYTES)
            self.assertNotIn(state["merge_note"], line)

    def test_a_maintainer_decision_uses_the_same_followup_bound(self):
        directory, state = self.followups(2, pr=PR)
        with patch.object(transitions, "run_for_pr", return_value=(directory, state)):
            self.assertTrue(watch.say(False, self.logs.append, "The maintainer requested changes "
                                      + "on every line " * 100, state["pr"], "fix-api"))
        self.assertIsNone(watch.too_long(self.sent[-1]))
        self.assertIn("2 review follow-ups", self.sent[-1])
        self.assertEqual(self.composer, "")

    def test_a_revived_seats_fresh_notice_is_bounded_after_the_addition(self):
        directory, state = self.result(title="The full task " * 100)
        with patch.object(orch, "watching", return_value=False), \
                patch.object(orch, "ensure", return_value="fresh"), \
                patch.object(watch, "is_preexisting", return_value=False):
            run.announce(state, directory, self.logs.append, self.cfg)
        self.assertIsNone(watch.too_long(self.sent[-1]))
        self.assertIn("earlier conversation could not be resumed", self.sent[-1])
        self.assertIn("result.md", self.sent[-1])
        self.assertEqual(self.composer, "")

    def test_a_saved_ending_keeps_its_followups_before_typing(self):
        reason = "the delivery stopped: " + "failure evidence " * 100 + "whole reason"
        items = ["api.py:1 - a defect\ncomplete reviewer evidence"]
        directory, state = self.result(followups=items, handback_pending=True, merge_note=reason)
        result = directory / "result.md"
        result.write_text("# PASS\n\nFixed API.\n")  # a report saved before follow-ups were rendered
        line = handback.handback_line(state, directory, self.cfg)
        saved = result.read_text()
        self.assertIsNone(watch.too_long(line))
        self.assertIn(reason, saved)
        self.assertIn("complete reviewer evidence", saved)
        self.assertIn("Fixed API.", saved)
        self.assertEqual(handback.handback_line(state, directory, self.cfg), line)
        self.assertEqual(result.read_text(), saved)  # a retry retains the evidence without copying it

    def test_a_compact_recovery_retains_its_cause_and_rerun_warning(self):
        reason = "a process stopped during a remote write " * 30 + "interruption cause"
        directory = self.ended("fix-api", owner="fix-api", state="interrupted", verdict=None,
                               interruption_reason=reason, interrupted_at=10000, started_at=9990)
        with patch.object(orch, "watching", return_value=False), \
                patch.object(orch, "ensure", return_value=False), \
                patch.object(watch, "orphan_fresh", return_value=True), \
                patch.object(watch, "is_preexisting", return_value=False):
            handback.notify_recovery(directory, record.read_state(directory))
        self.assertIsNone(watch.too_long(self.sent[-1]))
        self.assertIn("result.md", self.sent[-1])
        saved = (directory / "result.md").read_text()
        self.assertIn(reason, saved)
        self.assertIn("Do not automatically rerun it; check for effects from the interrupted attempt.",
                      saved)
        self.assertEqual(record.read_state(directory)["recovery_notified"], "orchestrator")

    def test_an_after_merge_failure_survives_delivery_and_episode_cleanup(self):
        now = 2000000
        evidence = "deployment missing " * 100 + "deployment evidence"
        directory, state = self.result(
            merged=True, pr=PR, repo=str(self.root), finished_at=now - watch.AFTER_MERGE_WINDOW - 1,
            merge_sha="a" * 40, target="origin/main",
            health={"command": "probe", "output": evidence})
        episodes = {}
        with patch.object(watch, "after_merge_sha", return_value="a" * 40):
            watch.after_merge_checks(episodes, False, self.logs.append, now=now)
            self.assertEqual(len(self.sent), 1)
            self.assertIsNone(watch.too_long(self.sent[0]))
            self.assertIn("result.md", self.sent[0])
            self.assertNotIn("health", record.read_state(directory))
            episode = episodes["after_merge"][watch.after_merge_repo(state["pr"])[3]]
            self.assertIn("notified", episode)
            self.assertNotIn("pending", episode)
            self.assertIn(evidence, (directory / "result.md").read_text())
            watch.after_merge_checks(episodes, False, self.logs.append, now=now + 1)
        self.assertEqual(episodes["after_merge"], {})
        self.assertIn(evidence, (directory / "result.md").read_text())

    def test_retiring_a_check_notice_finishes_its_receipt_before_forgetting_it(self):
        directory, _ = self.result(merged=True, pr=PR, finished_at=80000, merge_sha="a" * 40)
        key = watch.after_merge_repo(PR)[3]
        line = "nightly failed on main after this merge."
        marked = handback.not_live_line(line, directory)
        pending = {"sha": "a" * 40, "line": line, "run": directory.name,
                   "check": "nightly", "source": "checks", "finished": 80000,
                   "session": "gone-seat", "typed": {"line": marked, "seat": 100}}
        episodes = {"after_merge": {key: {"pending": pending}}}
        self.composer = marked

        def lost_enter(*args, **kw):
            return (1, "not sent") if args[-1] == "Enter" else self.tmux(*args, **kw)

        with patch.object(orch, "sessions", return_value=[self.seat]), \
                patch.object(watch, "broke_after_merge") as blame:
            with patch.object(orch, "tmux_out", side_effect=lost_enter):
                watch.after_merge_checks(episodes, False, self.logs.append, now=100000)
            self.assertEqual(episodes["after_merge"][key]["pending"], pending)
            self.assertEqual(self.composer, marked)
            watch.after_merge_checks(episodes, False, self.logs.append, now=100001)
            self.assertIn("pending", episodes["after_merge"][key])
            watch.after_merge_checks(episodes, False, self.logs.append, now=100002)
            self.assertNotIn(key, episodes["after_merge"])
            self.assertTrue(watch.type_at_prompt(self.seat, "The next run finished.",
                                                self.logs.append, cfg=self.cfg))
        self.assertEqual(self.sent, [marked, "The next run finished."])
        self.assertEqual(self.composer, "")
        blame.assert_not_called()

    def test_a_retired_notice_typed_into_a_harness_that_ended_goes_untyped(self):
        self.result(merged=True, pr=PR, finished_at=80000, merge_sha="a" * 40)
        typed = {"line": "nightly failed on main after this merge.", "seat": 100, "pid": 41}
        episodes = {"after_merge": {watch.after_merge_repo(PR)[3]: {"pending": {"typed": typed}}}}
        with patch.object(orch, "sessions", return_value=[self.seat]), \
                patch.object(orch, "tmux_out", side_effect=lambda *args, **kw: (0, "%1\t42")
                             if args[-1].endswith("\t#{pane_pid}") else self.tmux(*args, **kw)):
            watch.after_merge_checks(episodes, False, self.logs.append, now=100000)
        self.assertEqual((episodes["after_merge"], self.keys), ({}, []))

    def test_retiring_a_notice_keeps_its_receipt_across_sibling_seats_and_pane_timeouts(self):
        line = "nightly failed on main after this merge."
        key = watch.after_merge_repo(PR)[3]
        for case in ("same second", "other window", "no extra session lookup"):
            with self.subTest(case=case):
                self.composer, self.sent, self.keys = "", [], []
                seats, marks, miss, listings = [self.seat], [], [], []

                def tmux(*args, **kw):
                    if kw.get("socket") == "":
                        return 1, ""
                    if args[0] == "list-sessions":
                        listings.append(True)
                        return (124, "timed out") if len(listings) == 3 else (
                            0, "fix-api\t/tmp\t100\t0\t1\t$1")
                    if args[0] == "list-panes":
                        return 0, "fix-api\t0"
                    if args[-1] == orch.PANE_OPTION:
                        if miss and miss.pop():
                            return 124, "timed out"
                        return 0, "%2" if "=acme:" in args else "%1"
                    if args[-1] == "#{session_name}":
                        return 0, "acme" if "%2" in args else "fix-api"
                    if args[-1] == "#{pane_id}":
                        return 0, "%2" if case != "no extra session lookup" else "%1"
                    if args[-1] == "#{pane_id}\t#{pane_pid}":
                        return 0, "%2\t42" if "%2" in args else "%1\t41"
                    return self.tmux(*args, **kw)

                original = lambda s, **_kw: s.get("pane") != "%2" and s["name"] == "fix-api"
                pane = lambda s, **_kw: "❯ " + self.composer + "\n" if original(s) else "Working"
                orch_patches = ({**_REAL_ORCH, "tmux_out": tmux}
                                if case == "no extra session lookup"
                                else {"sessions": lambda: list(seats), "tmux_out": tmux})
                with patch.multiple(orch, **orch_patches), \
                        patch.multiple(watch, pane_text=pane, at_prompt=original):
                    with patch.object(watch, "_send_enter", return_value=False):
                        watch.type_at_prompt(self.seat, line, self.logs.append,
                                             cfg=self.cfg, receipt=marks.append)
                    self.keys.clear()
                    listings.clear()
                    episodes = {"after_merge": {key: {"pending": {
                        "source": "checks", "session": "fix-api", "typed": marks[0]}}}}
                    if case == "same second":
                        seats.insert(0, dict(self.seat, name="acme"))
                    elif case == "other window":
                        miss.append(True)
                    for tick in range(3):
                        watch.after_merge_checks(episodes, False, self.logs.append, now=100000 + tick)
                        seats[:] = [self.seat]
                self.assertEqual((episodes["after_merge"], self.sent, self.keys), ({}, [line], ["Enter"]))
                if case == "no extra session lookup":
                    self.assertLessEqual(len(listings), 3)

    def test_a_report_finishing_after_failure_delivery_keeps_the_whole_notice(self):
        directory, state = self.result(merged=True, pr=PR, repo=str(self.root), finished_at=9999,
                                       merge_sha="a" * 40, target="origin/main")
        details = "https://ci.acme.example/build?diagnostic=" + "deployment-error-" * 80
        episodes = {}

        def during_diff(*_args, **_kw):
            # The loop publishes its merged record before waiting on the report's diff.
            watch.after_merge_checks(episodes, False, self.logs.append, now=10000)
            return "(fixture diff)"

        with patch.object(run, "git", side_effect=during_diff), patch.object(gitcall, "git", side_effect=during_diff), \
                patch.object(watch, "after_merge_sha", return_value="a" * 40), \
                patch.object(watch, "after_merge_health",
                             return_value=("failed", "health: probe", details)):
            run.write_result(directory, state, [], cfg=self.cfg)
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(watch.too_long(self.sent[0]))
        self.assertNotIn(details, self.sent[0])
        episode = episodes["after_merge"][watch.after_merge_repo(state["pr"])[3]]
        self.assertIn("notified", episode)
        self.assertNotIn("pending", episode)
        self.assertIn(details, (directory / "result.md").read_text())
        opening = (directory / "result.md").read_text().splitlines()[:3]
        self.assertEqual(opening[0], f"# NOT LIVE (0 of 3) — {state['title']}")
        self.assertIn(details, opening[1])
        self.assertEqual(opening[2], f"Next: {handback.RESULT_NAMES}")

    def test_all_report_rebuilds_keep_saved_notice_details(self):
        directory, state = self.followups(2, **DONE)
        with patch.object(watch, "longest", return_value=1000000):
            full = handback.handback_line(state, directory, self.cfg)
        self.assertTrue(handback.hand_back(state, directory, self.logs.append, self.cfg))
        result = directory / "result.md"
        saved = result.read_text()
        (directory / "task.md").write_text("# Fix API\n\n## Done when\n```bash\ntrue\n```\n")
        # A later report no longer has these fields to reconstruct the delivered notice.
        latest = {**state, "followups": [], "merge_note": None}
        rebuilds = (
            ("full result", lambda: run.write_result(directory, latest, [], cfg=self.cfg)),
            ("stopped full result", lambda: run.record_result(directory, latest, cfg=self.cfg)),
            ("stopped short result", lambda: run.record_result(
                directory, {**latest, "worktree": None}, cfg=self.cfg)),
            ("maintainer result", lambda: handback.record_decision(
                directory, latest, "The maintainer kept the merged change")))
        with patch.object(run, "git", return_value="(fixture diff)"), patch.object(gitcall, "git", return_value="(fixture diff)"):
            for name, rebuild in rebuilds:
                with self.subTest(writer=name):
                    result.write_text(saved)
                    rebuild()
                    self.assertIn(full, result.read_text())
                    for item in state["followups"]:
                        self.assertIn(item, result.read_text())
        gone = {**latest, "worktree": None}
        note = "The maintainer confirmed the live fix"
        handback.record_decision(directory, gone, note)
        run.record_result(directory, gone, cfg=self.cfg)
        self.assertIn(note, result.read_text())
        self.assertIn(full, result.read_text())

    def test_a_superseded_handback_leaves_the_current_report_untouched(self):
        directory, previous = self.result(
            state="fail", verdict="FAIL", merged=False, pid=10001, finished_at=1000,
            rounds=1, round_summaries=[{"round": 1, "verdict": "FAIL", "done_when": True,
                                        "summary": "Final check failed."}],
            final_check={"outcome": "failed", "where": "landing",
                         "line": "previous attempt's check " + "failure evidence " * 100})
        self.assertTrue(run.failed_at_budget(previous))
        current = {**previous, "pid": 10002, "state": "running", "verdict": None,
                   "finished_at": None, "round_summaries": []}
        record.save_state(directory, current)
        result = directory / "result.md"
        original = "# Current attempt\n\nThe resumed attempt has not finished.\n"
        result.write_text(original)
        self.assertFalse(handback.hand_back(previous, directory, self.logs.append, self.cfg))
        self.assertEqual(result.read_text(), original)
        self.assertEqual((self.keys, self.sent), ([], []))

    def test_a_notice_is_not_typed_when_its_omitted_details_cannot_be_saved(self):
        directory, state = self.followups(2, **DONE)
        result = directory / "result.md"
        result.unlink()
        result.mkdir()
        with self.assertRaises(OSError):
            handback.hand_back(state, directory, self.logs.append, self.cfg)
        self.assertEqual((self.keys, self.sent), ([], []))

    def test_interrupted_report_after_resume(self):
        base = {"owner": "fix-api", "state": "interrupted", "verdict": None, "pid": 10001,
                "process_identity": {"boot": "boot", "ticks": 100},
                "interrupted_at": 1000, "finished_at": None, "recovery_pending": True,
                "interruption_reason": "earlier interruption", "no_merge": True}
        full_fields = {"rounds": 3, "round_summaries": [], "findings": "",
                       "base_sha": "a" * 40, "worktree": str(self.root)}
        task = "# Fix API\n\n## Done when\n```bash\ntrue\n```\n"

        def publish_resumed(directory, state):
            resumed = {**state, **full_fields, "branch": f"ak/{directory.name}",
                       "pid": 10002, "state": "pass", "verdict": "PASS", "merged": True, "pr": PR,
                       "finished_at": 2000, "recovery_pending": False}
            resumed.pop("interrupted_at", None)
            resumed.pop("interruption_reason", None)
            record.save_state(directory, resumed)
            handback.write_result(directory, resumed, [], cfg=self.cfg)
            handback.save_result(directory, notices=("Resumed pass notice.",))
            return (directory / "result.md").read_text()

        # Normal interrupted reports (short and full) are still written when the record matches.
        short_ok = self.ended("interrupted-short-ok", **base)
        handback.record_result(short_ok, record.read_state(short_ok), cfg=self.cfg)
        short_text = (short_ok / "result.md").read_text()
        self.assertIn("earlier interruption", short_text)
        self.assertIn("VERDICT: none", short_text)

        full_ok = self.ended("interrupted-full-ok", branch="ak/interrupted-full-ok", **base, **full_fields)
        (full_ok / "task.md").write_text(task)
        with patch.object(gitcall, "git", return_value="(interrupted diff)"):
            handback.record_result(full_ok, record.read_state(full_ok), cfg=self.cfg)
        full_text = (full_ok / "result.md").read_text()
        self.assertIn("earlier interruption", full_text)
        self.assertIn("(interrupted diff)", full_text)

        # Short report race: resumed run saves and publishes before stale record_result runs.
        short_dir = self.ended("interrupted-short-race", **base)
        stale_short = record.read_state(short_dir)
        with self.subTest(race="short"):
            with patch.object(gitcall, "git", return_value="(resumed diff)"):
                expected_short = publish_resumed(short_dir, stale_short)
            self.assertIn("VERDICT: PASS", expected_short)
            self.assertIn("Resumed pass notice.", expected_short)
            handback.record_result(short_dir, stale_short, cfg=self.cfg)
            self.assertEqual((short_dir / "result.md").read_text(), expected_short)

        # Full report race: resumed run saves and publishes on another thread during git diff,
        # proving both that git work stays outside delivery_lock and that the report stays intact.
        full_dir = self.ended("interrupted-full-race", branch="ak/interrupted-full-race", **base, **full_fields)
        (full_dir / "task.md").write_text(task)
        stale_full = record.read_state(full_dir)
        with self.subTest(race="full"):
            raced = False
            expected_full = []

            def during_diff(*_args, **_kw):
                nonlocal raced
                if not raced:
                    raced = True
                    with ThreadPoolExecutor(1) as pool:
                        expected_full.append(pool.submit(publish_resumed, full_dir, stale_full).result(timeout=5))
                    return "(stale diff)"
                return "(resumed diff)"

            with patch.object(gitcall, "git", side_effect=during_diff):
                handback.record_result(full_dir, stale_full, cfg=self.cfg)
            self.assertEqual(len(expected_full), 1)
            self.assertIn("VERDICT: PASS", expected_full[0])
            self.assertIn("Resumed pass notice.", expected_full[0])
            self.assertEqual((full_dir / "result.md").read_text(), expected_full[0])

        # Explicit resumes retain interrupted_at and leave finished_at unset while running or
        # waiting; a reused PID still cannot let the earlier interruption replace the report.
        for label, change in (
            ("reused-pid-waiting", {"state": "waiting", "verdict": "PASS",
                                    "process_identity": {"boot": "boot", "ticks": 200},
                                    "waiting_on": {"line": ".merge-fix-api", "joined": 2000},
                                    "merge_note": "Current landing wait"}),
            ("reused-pid-running", {"state": "running", "verdict": "FAIL",
                                    "findings": "- api.py:7 - Current review finding"}),
            ("reused-pid-reinterrupted", {"process_identity": {"boot": "boot", "ticks": 200},
                                          "interruption_reason": "later interruption"}),
        ):
            for path, stale in (("short", stale_short), ("full", stale_full)):
                with self.subTest(case=label, path=path):
                    target = self.ended(f"interrupted-{label}-{path}",
                                        branch=f"ak/interrupted-{label}-{path}", **base, **full_fields)
                    (target / "task.md").write_text(task)
                    current = {**record.read_state(target), **change}
                    with patch.object(land, "start_line"), patch.object(gitcall, "git", return_value="(current diff)"):
                        record.save_state(target, current)
                        handback.write_result(target, current, [], cfg=self.cfg)
                    handback.save_result(target, notices=("Current attempt notice.",))
                    kept = (target / "result.md").read_text()
                    with patch.object(gitcall, "git", return_value="(stale diff)"):
                        handback.record_result(target, stale, cfg=self.cfg)
                    self.assertEqual((target / "result.md").read_text(), kept)

        # A missing or unreadable record gives a stale interruption no authority to replace a report.
        for kind, break_record in (
            ("missing", lambda d: (d / "run.json").unlink()),
            ("unreadable", lambda d: (d / "run.json").write_text("{corrupt")),
        ):
            for path, stale in (("short", stale_short), ("full", stale_full)):
                with self.subTest(record=kind, path=path):
                    target = self.ended(f"interrupted-{kind}-{path}",
                                        branch=f"ak/interrupted-{kind}-{path}", **base, **full_fields)
                    (target / "task.md").write_text(task)
                    with patch.object(gitcall, "git", return_value="(resumed diff)"):
                        kept = publish_resumed(target, stale)
                    break_record(target)
                    with patch.object(gitcall, "git", return_value="(stale diff)"):
                        handback.record_result(target, stale, cfg=self.cfg)
                    self.assertEqual((target / "result.md").read_text(), kept)


if __name__ == "__main__":
    unittest.main(verbosity=2)
