"""Routine run endings are recorded, not typed; a seat hears only what needs its decision.

A merged run, a run not needed and a change going live are recorded on the run (handed
back with the routine note, reported, its checkout dropped) and typed into no seat, live or
gone, while that seat owes no work: nothing in them is the seat's to decide, and `ak run
status` and the seat's plan have them, a maintainer's merge of a PR of ours among them.  A
seat that owes work (an open plan line) may have ended its turn waiting on that run or its
going live (`stop.recorded_ending`), so it hears them as the end of that wait; a red
target's repair is routine whatever it owes.  A line an earlier pass typed and
never saw sent is sent, never left in the composer to hold later lines back.  A fail, a
blocked and a pass not merged are still typed, at a quiet prompt and never into a running
turn: a turn in flight leaves the line pending for the tick.  Offline, on the hand-back
stage (`test_handback.HandBack`), the composer stage (`test_run_notice_fits_a_composer`)
and the after-merge probe stage (`test_health_after_merge.HealthAfterMerge`).
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from test_handback import SEAT, HandBack
from test_health_after_merge import NOW, PR, SEAT as MERGED_SEAT, HealthAfterMerge
from test_run_notice_fits_a_composer import RunNotice
from agentkit import config, handback, orch, run, stop, transitions, watch
from agentkit import record

OPEN = "- [ ] the parser parses\n"     # a plan line the seat still owes
DECISION = "PR #7 Fix api: the maintainer requested changes"


class RoutineEndings(HandBack):
    def recorded(self, directory):
        state = record.read_state(directory)
        self.assertTrue(state["handed_back"])
        self.assertTrue(state["reported"])
        self.assertEqual(state["handback_note"], handback.ROUTINE_NOTE)
        self.assertNotIn("handback_pending", state)

    def test_a_merged_ending_is_recorded_and_never_typed(self):
        directory = self.ended("run-m", owner=SEAT, merged=True, pr="https://github.com/o/r/pull/7")
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards, self.reopened), ([], [], []))
        self.recorded(directory)
        self.tick()                                         # nothing is left for the tick
        self.assertEqual(self.typed, [])

    def test_a_not_needed_ending_is_recorded_too(self):
        directory = self.ended("run-n", owner=SEAT, state="not_needed", verdict=None)
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.recorded(directory)

    def test_a_gone_seats_merged_ending_wakes_nobody(self):
        directory = self.ended("run-g", owner=SEAT, merged=True, pr="https://github.com/o/r/pull/7")
        self.rows = []
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards, self.reopened), ([], [], []))
        self.recorded(directory)

    def test_what_needs_a_decision_is_typed_at_a_quiet_prompt_and_never_into_a_turn(self):
        failed, unmerged = self.failed("run-f"), self.ended("run-u", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        self.screen = "working"                             # a turn in flight
        for directory in (failed, unmerged):
            run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.typed, [])
        self.assertTrue(record.read_state(failed)["handback_pending"])
        self.screen = "at_prompt"
        self.tick()
        self.assertEqual([text.split()[1] for _, text in self.typed], ["run-f", "run-u"])
        self.assertIn(" FAIL (3 of 3): ", self.typed[0][1])
        self.assertIn(" NOT MERGED (0 of 0): ", self.typed[1][1])
        self.tick()
        self.assertEqual(len(self.typed), 2)                # once

    def test_a_seat_that_owes_work_hears_the_merge_its_turn_waited_on(self):
        config.plan_path(SEAT).write_text(OPEN)
        self.rows = [self.live()]
        directory = self.ended("run-g", owner=SEAT, state="running", verdict=None,
                               finished_at=None)
        self.assertEqual(stop.recorded_ending(SEAT), (True, []))   # its turn ends on the run
        with record.record(directory) as current:
            current.update(state="pass", verdict="PASS", merged=True, finished_at=9990,
                           pr="https://github.com/o/r/pull/7")
        self.screen = "working"                             # never into a turn
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.typed, [])
        self.screen = "at_prompt"
        self.tick()
        self.assertEqual([text.split()[1:4] for _, text in self.typed],
                         [["run-g", "finished", "PASS"]])
        self.assertIn("merged", self.typed[0][1])
        self.tick()
        self.assertEqual(len(self.typed), 1)                # once

    def test_a_repairs_merge_is_recorded_whatever_its_seat_owes(self):
        config.plan_path(SEAT).write_text(OPEN)
        self.rows = [self.live()]
        directory = self.ended("run-r", owner=SEAT, merged=True,
                               pr="https://github.com/o/r/pull/7",
                               repair={"target": "main", "command": "false"})
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards, self.reopened), ([], [], []))
        self.recorded(directory)


class InTheComposer(RunNotice):
    def served_plan(self):
        name = self.seat["name"]
        config.plan_path(name).write_text(
            "- [ ] The api answers · check: `false` · acme · written 2026-10-23 09:00\n")
        self.ended("run-held", owner=name, state="waiting", waiting_on={"line": "acme/app"},
                   plan_line="The api answers · written 2026-10-23 09:00")
        return name

    def test_a_prompt_that_can_take_news_only_checks_other_runs_to_choose_when(self):
        name = self.served_plan()
        _, state = self.result("run-done", merged=True, live_at=NOW)
        config.update_session(name, orchestrator="opus")
        with patch.object(record, "matching_or_snapshot", wraps=record.matching_or_snapshot) as scan:
            self.assertFalse(handback.routine_ending(state))
            self.assertTrue(handback.live_owed(state))
            scan.assert_not_called()
            self.assertTrue(handback.ending_rides(state))
            scan.assert_called_once()
        config.update_session(name, orchestrator="grok")
        self.assertTrue(handback.routine_ending(state))
        self.assertFalse(handback.live_owed(state))
        self.assertFalse(handback.routine_ending(state, []))
        self.assertTrue(handback.live_owed(state, []))

    def test_a_maintainers_merge_rides_or_is_recorded_while_other_runs_serve_the_plan(self):
        name = self.served_plan()
        for model in ("opus", "grok"):
            with self.subTest(model=model):
                config.update_session(name, orchestrator=model)
                directory, state = self.result(f"run-{model}", pr=PR, merged=False,
                                               handed_back=9990, reported=True)
                with patch.object(transitions, "run_for_pr", return_value=(directory, state)):
                    self.assertTrue(watch.say(False, self.logs.append,
                                              "PR #7 Fix api: merged by the maintainer", PR,
                                              name, merged=True))
                self.assertEqual(self.sent, [])
                if model == "opus":
                    self.assertIn("PR #7 Fix api: merged by the maintainer", handback.riding(name))
                    with patch.object(transitions, "run_for_pr", return_value=(directory, state)):
                        self.assertTrue(watch.say(False, self.logs.append,
                                                  "PR #7 Fix api: merged by the maintainer", PR,
                                                  name, merged=True))
                    self.assertEqual(handback.riding(name), "")
                else:
                    self.assertEqual(record.read_state(directory)["handback_note"],
                                     handback.ROUTINE_NOTE)

    def test_a_maintainers_merge_is_recorded_and_never_typed(self):
        for prompt in (True, False):
            with self.subTest(at_prompt=prompt):
                directory, state = self.result(f"run-{prompt}", pr=PR)
                with patch.object(watch, "at_prompt", return_value=prompt), \
                        patch.object(transitions, "run_for_pr", return_value=(directory, state)):
                    self.assertTrue(watch.say(False, self.logs.append,
                                              "PR #7 Fix api: merged by the maintainer", PR,
                                              "fix-api", merged=True))
                self.assertTrue(handback.routine_ending(record.read_state(directory)))
                self.assertEqual((self.keys, self.sent), ([], []))

    def test_a_maintainers_decision_is_never_typed_into_a_running_turn(self):
        directory, state = self.result("run-d", merged=False, pr=PR)
        with patch.object(watch, "at_prompt", return_value=False), \
                patch.object(transitions, "run_for_pr", return_value=(directory, state)):
            self.assertFalse(watch.say(False, self.logs.append, "The maintainer requested changes",
                                       PR, "fix-api"))
        self.assertEqual((self.keys, self.sent), ([], []))      # the tick retries at a quiet prompt
        with patch.object(watch, "at_prompt", return_value=True), \
                patch.object(transitions, "run_for_pr", return_value=(directory, state)):
            self.assertTrue(watch.say(False, self.logs.append, "The maintainer requested changes",
                                      PR, "fix-api"))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("The maintainer requested changes", self.sent[0])

    def enter_lost(self, *args, **kw):
        """A seat that does not take the first pass's Enter: the line stays in its composer."""
        if args[-1] == "Enter":
            self.keys.append("Enter")
            return 0, ""
        return self.tmux(*args, **kw)

    def test_a_decision_left_in_the_composer_is_sent_and_holds_no_later_ending_back(self):
        directory, state = self.result("run-d", merged=False, pr=PR)
        with patch.object(transitions, "run_for_pr", return_value=(directory, state)):
            with patch.object(orch, "tmux_out", side_effect=self.enter_lost):
                self.assertFalse(watch.say(False, self.logs.append, DECISION, PR, "fix-api"))
            self.assertIn(DECISION, self.composer)
            told = [watch.say(False, self.logs.append, DECISION, PR, "fix-api") for _ in range(2)]
        self.assertEqual(told, [False, True])               # its Enter, then seen sent
        self.assertEqual(len(self.sent), 1)                 # nothing typed anew
        self.assertNotIn("decision_typed", record.read_state(directory))
        failed, _ = self.result("run-f", state="fail", verdict="FAIL", merged=False)
        run.announce(record.read_state(failed), failed, self.logs.append, self.cfg)
        self.assertIn("run-f FAIL (0 of 3): ", self.sent[-1])

    def test_a_decision_left_in_the_composer_is_sent_before_the_maintainer_moves_on(self):
        for text, merged in (("PR #7 Fix api: closed by the maintainer without a merge", False),
                             ("PR #7 Fix api: merged by the maintainer", True)):
            with self.subTest(merged=merged):
                directory, _ = self.result(f"run-{merged}", merged=False, pr=PR)
                self.sent.clear()
                with patch.object(transitions, "run_for_pr", side_effect=lambda _url: (
                        directory, record.read_state(directory))):
                    with patch.object(orch, "tmux_out", side_effect=self.enter_lost):
                        self.assertFalse(watch.say(False, self.logs.append, DECISION, PR,
                                                   "fix-api"))
                    told = [watch.say(False, self.logs.append, text, PR, "fix-api",
                                      merged=merged) for _ in range(2)]
                self.assertEqual(told, [False, True])       # the earlier line's Enter first
                self.assertIn(DECISION, self.sent[0])
                # a routine merge is typed into no seat; a close is, after it
                self.assertEqual([text in line for line in self.sent[1:]], [] if merged else [True])
                self.assertEqual(self.composer, "")         # nothing holds a later line back
                self.assertNotIn("decision_typed", record.read_state(directory))

    def test_a_decision_whose_enter_is_read_late_is_typed_once(self):
        directory, state = self.result("run-d", merged=False, pr=PR)
        reads = iter([False, True])                         # its Enter not yet read off the tty
        with patch.object(watch, "pane_unread", side_effect=lambda *_a: next(reads, False)), \
                patch.object(transitions, "run_for_pr", return_value=(directory, state)):
            told = [watch.say(False, self.logs.append, DECISION, PR, "fix-api") for _ in range(2)]
        self.assertEqual((told, len(self.sent)), ([False, True], 1))

    def test_a_decision_line_left_unsent_gets_its_enter_when_the_review_moves_on(self):
        directory, state = self.result("run-d", merged=False, pr=PR)
        real = self.tmux

        def enter_lost(*args, **kw):
            # no Enter reaches the pane while the first decision is typed, the confirmed
            # send's retries included: the line stays in the composer, its receipt on the run
            return (0, "") if args[-1] == "Enter" else real(*args, **kw)

        def view(decision):
            return patch.object(watch, "gh_json", return_value=(
                {"state": "OPEN", "reviewDecision": decision, "title": "Fix api", "number": 7}, ""))

        own = {"reviewed": {}, "own": {}}
        with patch.object(watch, "own_prs", return_value={PR: "fix-api"}), \
                patch.object(orch, "tmux_out", side_effect=enter_lost), view("CHANGES_REQUESTED"):
            watch.outgoing(own, "me", False, self.logs.append)
        self.assertIn("requested changes", self.composer)      # typed, its Enter lost
        self.assertTrue(record.read_state(directory).get("decision_typed"))
        self.assertEqual(self.sent, [])
        with patch.object(watch, "own_prs", return_value={PR: "fix-api"}), view("APPROVED"):
            watch.outgoing(own, "me", False, self.logs.append)      # its Enter, pressed first
            self.assertEqual((self.composer, own["own"][PR]["decision"]), ("", None))
            watch.outgoing(own, "me", False, self.logs.append)      # the next tick reads it sent
        self.assertEqual(len(self.sent), 1)
        self.assertIn("requested changes", self.sent[0])
        self.assertNotIn("decision_typed", record.read_state(directory))
        self.assertEqual(own["own"][PR]["decision"], "APPROVED")

    def test_a_titled_decision_receipt_confirms_without_retyping_across_the_update(self):
        cases = (
            ("OPEN", "CHANGES_REQUESTED", "the maintainer requested changes"),
            ("CLOSED", None, "closed by the maintainer without a merge"),
            ("MERGED", None, "merged by the maintainer"),
        )
        config.plan_path("fix-api").write_text(OPEN)
        for status, decision, reason in cases:
            for how in ("late_enter", "lost_enter"):
                with self.subTest(status=status, how=how):
                    self.sent.clear()
                    self.composer = ""
                    directory, _ = self.result(f"run-{status}-{how}", pr=PR, foreign=True,
                                               merged=False, no_merge=False, reported=True,
                                               handed_back=9991)
                    old = f"PR #7 Fix api: {reason}"
                    with patch.object(transitions, "run_for_pr",
                                      side_effect=lambda _u, d=directory: (d, record.read_state(d))):
                        if how == "late_enter":
                            reads = iter([False, True])
                            with patch.object(watch, "pane_unread",
                                              side_effect=lambda *_a, r=reads: next(r, False)):
                                self.assertFalse(watch.say(False, self.logs.append, old, PR,
                                                           "fix-api", merged=status == "MERGED"))
                            self.assertEqual(len(self.sent), 1)
                        else:
                            with patch.object(orch, "tmux_out", side_effect=self.enter_lost):
                                self.assertFalse(watch.say(False, self.logs.append, old, PR,
                                                           "fix-api", merged=status == "MERGED"))
                            self.assertEqual(self.sent, [])
                        self.assertTrue(record.read_state(directory).get("decision_typed"))
                        state = {"own": {PR: {"session": "fix-api", "decision": None, "done": False}}}
                        view = {"state": status, "number": 7, "reviewDecision": decision}
                        recorded = []
                        real_record = handback.record_decision

                        def counting(*args, **kwargs):
                            recorded.append(kwargs.get("merged", False))
                            return real_record(*args, **kwargs)

                        with patch.object(watch, "pages", return_value=([], "")), \
                                patch.object(watch, "gh_json", return_value=(view, "")), \
                                patch.object(handback, "start_followups") as starts, \
                                patch.object(handback, "record_decision", side_effect=counting):
                            watch.outgoing(state, "me", False, self.logs.append)
                            if how == "lost_enter":
                                self.assertEqual(self.composer, "")
                                watch.outgoing(state, "me", False, self.logs.append)
                        starts.assert_not_called()
                        self.assertEqual(recorded, [False])
                    self.assertEqual([line.split(" -- ")[0] for line in self.sent], [old])
                    saved = record.read_state(directory)
                    self.assertEqual(saved["merge_note"], f"PR #7: {reason}")
                    self.assertNotIn("decision_typed", saved)
                    self.assertEqual(state["own"][PR]["decision"] if status == "OPEN" else state["own"][PR]["done"],
                                     "CHANGES_REQUESTED" if status == "OPEN" else True)

        # A restarted seat does not match the prior titled receipt and gets the new title-less line.
        self.sent.clear()
        self.composer = ""
        directory, _ = self.result("run-restarted", pr=PR, foreign=True, merged=False,
                                   no_merge=False, reported=True, handed_back=9991)
        with patch.object(transitions, "run_for_pr",
                          side_effect=lambda _u, d=directory: (d, record.read_state(d))):
            reads = iter([False, True])
            with patch.object(watch, "pane_unread", side_effect=lambda *_a: next(reads, False)):
                self.assertFalse(watch.say(False, self.logs.append, DECISION, PR, "fix-api"))
            self.seat = {**self.seat, "created": 200}
            with patch.object(orch, "find", return_value=self.seat):
                self.assertTrue(watch.say(False, self.logs.append,
                                          "PR #7: the maintainer requested changes", PR, "fix-api"))
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[-1].startswith("PR #7: the maintainer requested changes -- "))
        self.assertNotIn("Fix api", self.sent[-1])

        # A direct-offer receipt (message_id) waits on None, confirms on True, and re-sends
        # the title-less line on False.
        self.sent.clear()
        self.composer = ""
        directory, st = self.result("run-direct", pr=PR, foreign=True, merged=False,
                                    no_merge=False, reported=True, handed_back=9991)
        mark = {"line": f"{DECISION} -- {PR}. Nothing was posted to Discord; "
                        "this is the maintainer's decision on a PR of ours, for you to act on or not.",
                "seat": self.seat["created"], "message_id": "m-1"}
        handback.mark_delivery(directory, st, decision_typed=mark)
        with patch.object(transitions, "run_for_pr",
                          side_effect=lambda _u, d=directory: (d, record.read_state(d))):
            with patch.object(watch, "offer_arrived", return_value=None):
                self.assertFalse(watch.say(False, self.logs.append,
                                           "PR #7: the maintainer requested changes", PR, "fix-api"))
            self.assertEqual(self.sent, [])
            with patch.object(watch, "offer_arrived", return_value=True):
                self.assertTrue(watch.say(False, self.logs.append,
                                          "PR #7: the maintainer requested changes", PR, "fix-api"))
            self.assertEqual(self.sent, [])
            self.assertNotIn("decision_typed", record.read_state(directory))
            handback.mark_delivery(directory, record.read_state(directory), decision_typed=mark)
            with patch.object(watch, "offer_arrived", return_value=False):
                self.assertTrue(watch.say(False, self.logs.append,
                                          "PR #7: the maintainer requested changes", PR, "fix-api"))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith("PR #7: the maintainer requested changes -- "))

    def test_a_different_decision_after_a_titled_receipt_is_still_sent(self):
        config.plan_path("fix-api").write_text(OPEN)
        # Include a title that mimics the later decision: it must never suppress the new notice.
        titles = ("Fix api", ": closed by the maintainer without a merge")
        for title in titles:
            for status, reason in (("CLOSED", "closed by the maintainer without a merge"),
                                   ("MERGED", "merged by the maintainer")):
                with self.subTest(title=title, status=status):
                    self.sent.clear()
                    self.composer = ""
                    directory, _ = self.result(f"run-diff-{status}-{len(title)}", pr=PR,
                                               foreign=True, merged=False, no_merge=False,
                                               reported=True, handed_back=9991)
                    old = f"PR #7 {title}: the maintainer requested changes"
                    with patch.object(transitions, "run_for_pr",
                                      side_effect=lambda _u, d=directory: (d, record.read_state(d))):
                        reads = iter([False, True])
                        with patch.object(watch, "pane_unread",
                                          side_effect=lambda *_a, r=reads: next(r, False)):
                            self.assertFalse(watch.say(False, self.logs.append, old, PR, "fix-api"))
                        self.assertTrue(watch.say(False, self.logs.append, f"PR #7: {reason}",
                                                  PR, "fix-api", merged=status == "MERGED"))
                    self.assertEqual([line.split(" -- ")[0] for line in self.sent],
                                     [old, f"PR #7: {reason}"])
                    self.assertNotIn("decision_typed", record.read_state(directory))

        # A generic compact receipt from an earlier decision never swallows a later close or
        # merge, even when the old watcher already overwrote merge_note with the shorter title.
        adapters = self.root / "adapters"
        adapters.mkdir()
        (adapters / "short.toml").write_text("[screen]\nfolds_over = 256\n")
        old_long = ("PR #7 Improve parser diagnostics for malformed input in configuration files "
                    "and command line flags: the maintainer requested changes")
        with patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}):
            for status, reason in (("CLOSED", "closed by the maintainer without a merge"),
                                   ("MERGED", "merged by the maintainer")):
                with self.subTest(compact_status=status):
                    self.sent.clear()
                    self.composer = ""
                    directory, _ = self.result(f"run-compact-{status}", pr=PR, foreign=True,
                                               merged=False, no_merge=False, reported=True,
                                               handed_back=9991)
                    with patch.object(transitions, "run_for_pr",
                                      side_effect=lambda _u, d=directory: (d, record.read_state(d))):
                        reads = iter([False, True])
                        with patch.object(watch, "pane_unread",
                                          side_effect=lambda *_a, r=reads: next(r, True)):
                            self.assertFalse(watch.say(False, self.logs.append, old_long, PR, "fix-api"))
                            self.assertFalse(watch.say(False, self.logs.append, f"PR #7 Fix api: {reason}",
                                                       PR, "fix-api", merged=status == "MERGED"))
                        state = {"own": {PR: {"session": "fix-api", "decision": None, "done": False}}}
                        view = {"state": status, "number": 7, "reviewDecision": None}
                        with patch.object(watch, "pages", return_value=([], "")), \
                                patch.object(watch, "gh_json", return_value=(view, "")):
                            watch.outgoing(state, "me", False, self.logs.append)
                            watch.outgoing(state, "me", False, self.logs.append)
                    self.assertTrue(state["own"][PR]["done"])
                    self.assertEqual(len(self.sent), 2)
                    self.assertIn("the maintainer decided on its PR.", self.sent[0])
                    self.assertTrue(self.sent[1].startswith(f"PR #7: {reason} -- "))
                    self.assertNotIn("decision_typed", record.read_state(directory))

    def test_a_fresh_poll_replaces_a_titled_merge_note_before_handback_formats_it(self):
        for number, status, reason in (
                (7, "OPEN", "the maintainer requested changes"),
                (8, "CLOSED", "closed by the maintainer without a merge")):
            with self.subTest(number=number, status=status):
                self.sent.clear()
                self.keys.clear()
                url = PR[:-1] + str(number)
                directory = self.ended(f"run-{number}", owner="fix-api", pr=url, foreign=True,
                                       merged=False, handback_pending=True)
                with patch.object(watch, "at_prompt", return_value=False):
                    self.assertFalse(watch.say(False, self.logs.append,
                                               f"PR #{number} Edited by maintainers: {reason}",
                                               url, "fix-api"))
                    state = {"own": {}}
                    view = {"state": status, "number": number,
                            "reviewDecision": "CHANGES_REQUESTED" if status == "OPEN" else None}
                    with patch.object(watch, "pages", return_value=([], "")), \
                            patch.object(watch, "gh_json", return_value=(view, "")):
                        watch.outgoing(state, "me", False, self.logs.append)
                self.assertFalse(record.read_state(directory).get("decision_typed"))
                if status == "OPEN":
                    watch.offer_endings(self.logs.append)
                    line = self.sent[0]
                else:
                    line = handback.riding("fix-api")
                self.assertIn(f"PR #{number}: {reason}", line)
                self.assertNotIn("Edited by maintainers", line)

    def test_a_pending_receipt_retires_when_review_returns_to_its_last_status(self):
        directory, _ = self.result("run-retire", pr=PR, foreign=True, merged=False,
                                   no_merge=False, reported=True, handed_back=9991)
        state = {"own": {}}

        def tick(decision):
            view = {"state": "OPEN", "number": 7, "reviewDecision": decision}
            with patch.object(watch, "pages", return_value=([], "")), \
                    patch.object(watch, "gh_json", return_value=(view, "")):
                watch.outgoing(state, "me", False, self.logs.append)

        tick("APPROVED")
        reads = iter([False, True])
        with patch.object(watch, "pane_unread", side_effect=lambda *_a: next(reads, False)):
            self.assertFalse(watch.say(False, self.logs.append,
                                       "PR #7 Fix API validation: the maintainer requested changes",
                                       PR, "fix-api"))
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(record.read_state(directory).get("decision_typed"))
        tick("APPROVED")
        self.assertNotIn("decision_typed", record.read_state(directory))
        tick("CHANGES_REQUESTED")
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[1].startswith("PR #7: the maintainer requested changes -- "))
        self.assertEqual(state["own"][PR]["decision"], "CHANGES_REQUESTED")

    def test_a_merged_line_left_in_the_composer_is_sent_and_holds_no_later_ending_back(self):
        directory, state = self.result("run-m", merged=True, pr=PR, no_merge=False)
        line = handback.handback_line(state, directory, self.cfg)
        self.composer = line                                # typed; its Enter never seen land
        handback.mark_delivery(directory, state, handback_pending=True,
                          handback_typed={"line": line, "seat": self.seat["created"]})
        run.announce(record.read_state(directory), directory, self.logs.append, self.cfg)
        self.assertEqual(self.sent, [line])                 # its Enter, nothing typed anew
        failed, _ = self.result("run-f", state="fail", verdict="FAIL", merged=False)
        run.announce(record.read_state(failed), failed, self.logs.append, self.cfg)
        self.assertIn("run-f FAIL (0 of 3): ", self.sent[-1])
        run.announce(record.read_state(directory), directory, self.logs.append, self.cfg)
        state = record.read_state(directory)
        self.assertEqual(state["handback_note"], handback.ROUTINE_NOTE)
        self.assertNotIn("handback_typed", state)
        self.assertEqual(len(self.sent), 2)


class LiveRecorded(HealthAfterMerge):
    def test_a_change_going_live_is_recorded_and_never_typed(self):
        directory = self.merged(self.declare("exit 0"))
        self.tick()
        self.assertEqual(record.read_state(directory)["live_at"], NOW)
        self.assertEqual(self.lines, [])
        self.tick(now=NOW + 60)
        self.assertEqual(self.lines, [])

    def test_a_seat_that_owes_work_hears_its_change_went_live(self):
        config.plan_path(MERGED_SEAT).write_text(OPEN)
        directory = self.merged(self.declare("test -e deployed"))
        self.tick()
        with patch.object(watch.time, "time", return_value=NOW):
            # its turn ends on the change not yet live
            self.assertEqual(stop.recorded_ending(MERGED_SEAT), (True, []))
        (self.repo / "deployed").touch()
        self.tick(now=NOW + 60)
        self.assertEqual(self.lines, [(MERGED_SEAT, f"run {directory.name} is live: {PR}.")])
        self.tick(now=NOW + 120)
        self.assertEqual(len(self.lines), 1)                # once

    def test_a_repairs_change_going_live_reaches_a_seat_that_owes_work_too(self):
        """Its merge is routine, the runs parked on it retrying by themselves; its going live
        is the wait the hook let the seat's turn end on, and ends it."""
        config.plan_path(MERGED_SEAT).write_text(OPEN)
        directory = self.merged(self.declare("test -e deployed"))
        with record.record(directory) as current:
            current["repair"] = {"target": "main", "command": "false"}
        self.tick()
        with patch.object(watch.time, "time", return_value=NOW):
            self.assertEqual(stop.recorded_ending(MERGED_SEAT), (True, []))
        (self.repo / "deployed").touch()
        self.tick(now=NOW + 60)
        self.assertEqual(self.lines, [(MERGED_SEAT, f"run {directory.name} is live: {PR}.")])

    def test_a_live_line_an_earlier_install_left_unsent_is_sent_never_dropped(self):
        directory = self.merged(self.declare("exit 0"), age=watch.AFTER_MERGE_WINDOW + 60)
        mark = {"line": f"run {directory.name} is live: {PR}.", "seat": 100}
        with record.record(directory) as current:
            current.update(live_at=NOW - 60, live_typed=mark)
        sent = []
        with patch.object(orch, "watching", return_value=True), \
                patch.object(watch, "type_at_prompt", side_effect=lambda seat, line, log, **kw:
                             sent.append((seat["name"], line, kw.get("typed"))) or True):
            self.tick()
            self.assertEqual(sent, [(self.rows[0]["name"], mark["line"], mark)])   # its Enter
            self.assertNotIn("live_typed", record.read_state(directory))
            self.tick(now=NOW + 60)
        self.assertEqual(len(sent), 1)


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stages it builds on run their tests from their own files."""
    suite = unittest.TestSuite()
    for case in (RoutineEndings, InTheComposer, LiveRecorded):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


if __name__ == "__main__":
    unittest.main()
