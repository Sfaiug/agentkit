"""Only failures added over the running install hold its move; no live suite or model runs."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures.sandbox import Sandbox, REPO
from agentkit import back, config, contract, update, watch, worker

HEAD, TIP = "a" * 40, "b" * 40
LABELS = ("3 acme", "3", "4")   # 3 acme printed first shares check 3's first token


class LiveRedOnlyOnRegression(Sandbox):
    def setUp(self):
        super().setUp()
        self.head, self.tip, self.now, self.running, self.moves = HEAD, TIP, 10000, set(), []
        self.said = []
        self.stack.enter_context(patch.object(config, "REPO", self.root))
        self.stack.enter_context(patch.object(update, "agentkit_dir", return_value=self.root))
        self.stack.enter_context(patch.object(update.versions, "finish"))
        self.stack.enter_context(patch.object(update.gitcall, "no_auto_gc"))
        self.stack.enter_context(patch.object(update, "may_push", return_value=False))
        self.stack.enter_context(patch.object(update, "_git", side_effect=self.git))
        self.stack.enter_context(patch.object(update, "update_once", side_effect=self.move))
        self.stack.enter_context(patch.object(worker, "marked_pids",
                                 side_effect=lambda mark: [123] if mark in self.running else []))
        self.kill = self.stack.enter_context(patch.object(worker, "kill_marked"))
        self.start = self.stack.enter_context(patch.object(update.orch, "start_in_slice",
                                                         side_effect=self.spawn))
        self.deliver = self.stack.enter_context(patch.object(watch, "after_merge_deliver",
                                                           return_value=True))

    def git(self, *args, **_kw):
        if args == ("rev-parse", "--git-common-dir"):
            return 0, str(self.root)
        if args[0] == "for-each-ref":
            return 0, ""
        if args[0] in ("rev-parse", "show-ref"):
            return 0, self.head if args[-1] == "HEAD" else self.tip
        if args[0] == "merge-base":
            return int(args[-2] not in (HEAD, *self.moves, args[-1])), ""
        if args[0] == "rev-list":
            return 0, self.tip
        return 0, "https://github.com/acme/agentkit.git"

    def move(self, _where, *, pull, **_kw):
        self.moves.append(pull)
        self.head = pull
        return 0, []

    def spawn(self, argv, *_args, **_kw):
        self.running.add(argv[3])

    def check(self, commit, labels=LABELS, *, started=9900, ended=9950, code=1):
        check = config.STATE / update.LIVE / f"{commit}-{started}"
        check.mkdir(parents=True)
        if labels is not None:
            (check / "failed").write_text("".join(f"{label}\n" for label in labels))
        (check / "output").write_text("FAIL  \n" + "".join(f"FAIL  {label}: refused\n" for label in LABELS))
        self.finish(check, ended, code)
        return check

    def finish(self, check, ended, code=1):
        if code is not None:    # None: stopped before it wrote one
            (check / "exit").write_text(f"{code}\n")
            os.utime(check / "exit", (ended, ended))
        self.running.discard(str(check))

    def tick(self):
        update.go_live(self.said.append, self.now)

    def test_shared_failures_move_and_hand_back_each_label_and_first_line(self):
        labels = (*LABELS, "31d", "31e")
        shared = "FAIL  31d/31e MCP registration"
        with (self.check(TIP, labels) / "output").open("a") as out:
            print(shared, file=out)
        self.check(HEAD, (*labels, "6"), started=9800)
        update.live_tick(self.said.append, self.now, fetched=True)
        self.assertEqual(update.live_target(), TIP)
        self.assertEqual(update.owed_live(self.now), (TIP, 9950))
        self.tick()
        self.assertEqual(self.moves, [TIP])
        self.deliver.assert_called_once()
        line = self.deliver.call_args.args[3]
        self.assertIn("standing faults", line)
        for title in [shared, *(f"FAIL  {label}: refused" for label in LABELS)]:
            self.assertEqual(line.count(title), 1)
            self.assertEqual(self.said.count(f"  {title}"), 1)   # in two ticks

    def test_any_regression_or_missing_failure_evidence_holds(self):
        for tip_labels, head_labels, head_code in (
                (LABELS, ("3 acme",), 1), (None, LABELS, 1), ((), LABELS, 1),
                (LABELS, None, 1), (LABELS, LABELS, 0)):
            with self.subTest(tip=tip_labels, baseline=head_labels, code=head_code):
                tip = self.check(TIP, tip_labels)
                head = self.check(HEAD, head_labels, code=head_code, started=9800)
                self.tick()
                self.assertEqual((self.moves, update.live_target(), update.owed_live(self.now)),
                                 ([], "", None))
                self.start.assert_not_called()
                shutil.rmtree(tip)
                shutil.rmtree(head)

    def test_one_head_check_after_red_and_none_while_either_check_runs(self):
        tip = self.check(TIP)
        self.running.add(str(tip))
        self.tick()
        self.start.assert_not_called()
        self.running.clear()
        self.tick()
        self.start.assert_called_once()
        argv = self.start.call_args.args[0]
        self.assertEqual(argv[5], HEAD)
        self.tick()
        self.start.assert_called_once()
        self.finish(config.STATE / update.LIVE / f"{HEAD}-{self.now}", self.now + 1, 0)
        self.now = 9950 + watch.RETRY_BACKOFF[0] - 1
        self.tick()
        self.start.assert_called_once()
        self.now += 1
        self.tick()
        self.assertEqual(self.start.call_args.args[0][5], TIP)

    def test_an_old_head_result_is_checked_again(self):
        self.check(TIP)
        self.check(HEAD, started=9700, ended=9899)
        self.tick()
        self.assertEqual((self.moves, self.start.call_args.args[0][5]), ([], HEAD))

    def test_a_harness_swap_between_checks_cannot_excuse_a_red(self):
        self.check(TIP)
        self.check(HEAD, started=9960, ended=9990)
        (config.STATE / update.SWAPS).write_text(json.dumps([["acme", 9955, 9956]]))
        self.tick()
        self.assertEqual(self.moves, [])

    def installed_tip_with_swap(self):
        self.head, self.tip = TIP, HEAD     # installed, and the last to pass
        def git(*args, **kw):
            if args[0] == "show-ref" and args[-1] == "refs/remotes/origin/main":
                return 0, TIP
            return (int(args[2:] == (TIP, HEAD)), "") if args[0] == "merge-base" else self.git(*args, **kw)
        self.stack.enter_context(patch.object(update, "_git", side_effect=git))
        self.stack.enter_context(patch.object(update, "may_push", return_value=True))
        (config.STATE / update.SWAPS).write_text(json.dumps([["acme", 9955, 9956]]))

    def test_a_harness_swap_during_a_stopped_check_retries_the_install(self):
        self.installed_tip_with_swap()
        self.check(TIP, started=9800, ended=9820)
        self.check(TIP, code=None)
        self.now = 9900 + update.LIVE_CAP
        with patch.object(back, "regression", return_value=False) as undo:
            self.tick()
            self.start.assert_not_called()
            self.now += watch.RETRY_BACKOFF[1]
            self.tick()
            undo.assert_not_called()
            self.assertEqual(self.start.call_args.args[0][5], TIP)

    def test_a_harness_swap_between_checks_undoes_nothing_until_both_are_made_again(self):
        self.installed_tip_with_swap()
        for code, undone in ((1, 0), (0, 1), (None, 1)):
            with self.subTest(baseline=code), patch.object(back, "regression", return_value=False) as undo:
                for commit, started in ((TIP, 9800), (TIP, 9900), (HEAD, 9960)):
                    self.check(commit, started=started, ended=started + 20, code=1 if commit == TIP else code)
                self.now = 9920.5 + watch.RETRY_BACKOFF[1]     # a stop keeps the fraction, a start does not
                for commit in (TIP, HEAD):
                    self.tick()
                    undo.assert_not_called()
                    self.assertEqual(self.start.call_args.args[0][5], commit)
                    again = config.STATE / update.LIVE / f"{commit}-{int(self.now)}"
                    (again / "failed").write_text("3\n")
                    self.now += 60
                    self.finish(again, self.now, 1 if commit == TIP else code)
                self.tick()
                self.assertEqual(undo.call_count, undone)
                shutil.rmtree(config.STATE / update.LIVE)

    def test_standing_fault_delivery_is_retried_after_the_move(self):
        self.check(TIP)
        self.check(HEAD, started=9800)
        self.deliver.return_value = False
        self.tick()
        self.assertEqual(self.moves, [TIP])
        self.deliver.return_value = True
        self.tick()
        self.assertEqual(self.deliver.call_count, 2)
        self.tick()
        self.assertEqual(self.deliver.call_count, 2)

    def release(self, *labels, told=True, moved=False):
        """The faults named by each line offered as a release fails `labels`, as the one before
        does, and in the tick after, when its checks are gone; `moved` there before either."""
        self.now += 1000
        self.tip = f"{self.now:0<40x}"
        for commit, ago in ((self.head, 200), (self.tip, 100)):
            self.check(commit, labels, started=self.now - ago, ended=self.now - 50,
                       code=int(bool(labels)))
        self.deliver.reset_mock()
        self.deliver.return_value = told
        if moved:
            self.move(None, pull=self.tip)
        self.tick()
        self.tick()
        self.assertEqual((self.head, update.live_checks()), (self.tip, []))
        self.lines = [call.args[3] for call in self.deliver.call_args_list]
        return [[label for label in LABELS if f"FAIL  {label}: refused" in line] for line in self.lines]

    def test_a_fault_gone_before_its_line_was_told_is_told_to_nobody(self):
        # Comparing the oldest check last cannot displace a newer clean pass.
        self.check(TIP, started=9700, ended=9750)
        self.check(HEAD, (), started=9800, ended=9850, code=0)
        self.check(HEAD)
        self.tick()
        self.deliver.assert_not_called()
        self.assertEqual(self.release("3", "4", told=False), [["3", "4"]] * 2)
        for moved in (False, True):
            self.assertEqual(self.release("4", told=False), [["4"]] * 2)
            self.assertEqual(self.release(moved=moved), [])
        self.assertEqual(self.release("4"), [["4"]])
        self.assertIn(self.tip[:12], self.lines[0])
        output = Path(self.lines[0].split("Output: ")[1].split(". Fix")[0]).expanduser()
        self.assertIn("FAIL  4: refused", output.read_text())   # its check is gone

    def test_a_standing_fault_is_told_once_while_it_keeps_failing(self):
        for labels, lines in ((("3",), [["3"]]), (("3",), []), (("3", "4"), [["4"]]), (("4",), []),
                              (("3", "4"), [["3"]]), ((), []), (("3",), [["3"]]), (("3",), [])):
            with self.subTest(labels=labels):
                self.assertEqual(self.release(*labels), lines)
        self.said.clear()
        self.assertEqual(self.release("3", "4", told=False), [["4"]] * 2)
        self.assertEqual(self.said.count("  FAIL  3: refused"), 1)
        self.assertEqual(self.release("3", "4"), [["4"]])
        self.now += update.RETRY_AFTER - 2000   # two more releases to the day since that line
        self.assertEqual(self.release("3", "4"), [])
        self.assertEqual(self.release("3", "4"), [["3", "4"]])

    def test_a_line_in_a_composer_is_entered_as_it_is_whatever_passes(self):
        self.deliver.side_effect = lambda *_args, receipt, **_kw: receipt("mark")   # no Enter yet
        self.assertEqual(self.release("3"), [["3"]] * 2)
        self.assertEqual(self.release("4"), [["3"]] * 2)
        self.assertEqual(self.deliver.call_args.kwargs["typed"], "mark")
        self.deliver.side_effect = None
        self.assertEqual(self.release("3", "4"), [["3"], ["4"]])

    def test_shell_and_harness_failures_write_labels_without_reading_output(self):
        failed = self.root / "failed"
        env = {"WORK": str(self.root), "AK_LIVE_FAILED": str(failed) + ".tmp",
               "AK_LIVE_FAILED_FINAL": str(failed),
               "AGENTKIT_ACCEPTANCE_REQUIRED": "1"}
        with patch.dict(os.environ, env), patch.object(contract, "unavailable",
                                                     return_value=("refused", True)):
            contract.check({"models": {}, "providers": {}}, self.root, None, self.root,
                           harness="acme")
        self.assertFalse(failed.exists())
        script = ('. "$1"; no "4/4b ak run: refused"; skip "6: no coverage"; '
                  'skip_spent_checks 5/7 refused; finish')
        proc = subprocess.run(["bash", "-c", script, "fixture", str(REPO / "tests/acceptance.sh")],
                              env=env, capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(failed.read_text().splitlines(), ["3 acme", "3", "4", "4b", "6", "5", "7"])

    def test_passing_gate_keeps_skipped_labels_beside_failed_file(self):
        failed = self.root / "failed"
        env = {"WORK": str(self.root), "AK_LIVE_FAILED": str(failed) + ".tmp",
               "AK_LIVE_FAILED_FINAL": str(failed),
               "AGENTKIT_ACCEPTANCE_REQUIRED": "1"}
        # a reason quoting a path that holds the meter's phrase still writes its label
        script = (': >"$AK_LIVE_FAILED"; . "$1"; ok_call "6h codex: passed"; '
                  'skip_spent_checks "6h claude" spent; skip "6h muse: muse is not on this host"; '
                  'skip "6h grokbuild: not on this host: no login at /provider meter unavailable"; '
                  'finish')
        proc = subprocess.run(["bash", "-c", script, "fixture", str(REPO / "tests/acceptance.sh")],
                              env=env, capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(failed.read_text().splitlines(), [])
        self.assertEqual((self.root / "failed.spent").read_text().splitlines(), ["6h claude"])
        self.assertEqual((self.root / "failed.skipped").read_text().splitlines(),
                         ["6h muse", "6h grokbuild"])


if __name__ == "__main__":
    unittest.main()
