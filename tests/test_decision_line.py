"""An ending that needs its seat's decision reaches it as one line under 400 characters, its result
holding the rest.  30 Oct 2026: the median FAIL line was 985 characters; Claude folded it into
`[Pasted text #N]`, and a seat spent about 18K tokens before it knew what failed.

Offline: a temporary HOME (`Sandbox`) and its adapters' folds.
"""

from contextlib import nullcontext
import os
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, deliver, gitcall, handback, prompts, record, run, status, stop, transitions, turns, watch

LINE = re.compile(r"run (\S+) ([A-Z ]+) \((\d) of 3\): (.+[.!?]) Next: ([^.]+)\. Result: (\S+)")
FINDING = "- parse.py:12 - " + "The parser drops the last row of every acme table. " * 40   # past 2,000
CLAIM = {"kind": "finding", "path": "parse.py", "line": 12, "why": "rows go missing", "evidence": {"quote": "rows[:-1]"},
         "what": "The parser silently\ndrops the last row of every acme table. " * 40}     # a claim may hold newlines
LONG = "20261030-1200-acme-task-title-long-enough-for-a-whole-slug"
ENDINGS = (     # name, rounds spent, record, word, how its why starts and ends, next step
    ("acme-fail", 3, {"state": "fail", "verdict": "FAIL", "review_records": [CLAIM, {"kind": "done"}]},
     "FAIL", "parse.py:12 - The parser silently drops", "acme table.", "split the task"),
    (LONG, 1, {"state": "blocked", "verdict": "BLOCKED", "error": (
        "The change adds 912 lines. " + "A first review takes 300; split it. " * 50)},
     "BLOCKED", "The change", "split it.", f"split or redesign the task (original branch `ak/{LONG}`)"),
    ("acme-unmerged", 3, {"state": "pass", "merge_failed": True, "merge_note": (
        "the delivery stopped: " + "the push to origin was refused! " * 40)},
     "NOT MERGED", "the delivery", "refused!", f"{handback.RESULT_NAMES}, `ak run merge acme-unmerged`"),
    ("acme-error", 2, {"state": "error", "verdict": "ERROR", "error": "git cannot write here. " * 30},
     "ERROR", "git cannot", "here.", "read the result"),
    ("acme-window", 1, {"state": "exhausted", "quota_dry": True, "error": "every provider is spent"},
     "FAIL", "every provider", "spent.", "wait for the provider"))


class DecisionLine(Sandbox):
    def ending(self, name, spent=3, **extra):
        directory = self.ended(name, owner="fix-api", rounds=3, repo=str(self.root),
                               branch=f"ak/{name}", base_sha="a" * 40, worktree=str(self.root),
                               round_summaries=[{"round": n + 1, "summary": "acme", "done_when": True,
                                                 "verdict": "FAIL"} for n in range(spent)],
                               **{"findings": "", **extra})
        state = record.read_state(directory)
        state["review"].update(head_sha="b" * 40, tree_sha="c" * 40)    # what a repo's PASS holds
        record.save_state(directory, state)
        with patch.object(gitcall, "git", return_value="(fixture diff)"):
            run.write_result(directory, state, [])
        return directory, state

    def test_a_blocked_task_does_not_promise_a_relaunch(self):
        directory, state = self.ending("parser", spent=3, state="blocked", verdict="BLOCKED",
                                       error="Conflicting requirements.")
        expected = "Next: split or redesign the task (original branch `ak/parser`)"
        self.assertEqual((directory / "result.md").read_text().splitlines()[2], expected)
        self.assertIn(expected + ". Result:", handback.handback_line(state, directory, self.cfg))

    def test_a_saved_stop_decides_the_next_step_without_listing_runs(self):
        state = dict(run_id="retry", state="fail", verdict="FAIL", rounds=1,
                     worktree=str(self.root), branch="ak/retry")
        rescope = dict(state, review_records=[CLAIM, {"kind": "done"}],
                       round_summaries=[dict(round=1, rescope="split this task")])
        unallocated = dict(rescope, policy={"review_rounds": 3})
        del unallocated["rounds"]
        partial = dict(rescope, policy={"review_rounds": "unreadable"}, review_records=[])
        spent = dict(state, policy={"review_rounds": 1}, review_records=[{"kind": "done"}],
                     round_summaries=[dict(round=1, rescope=None, done_when=False)],
                     review=dict(overridden="the reviewer said PASS while done-when is failing"))
        with patch.object(record, "run_paths", side_effect=AssertionError):
            for run_state, step in ((rescope, "split the task"), (partial, "split the task"),
                                    (unallocated, "split the task"),
                                    (spent, "split or redesign the task")):
                with self.subTest(policy=run_state.get("policy")):
                    report = handback.decision_line(run_state, config.RUNS / "retry", save=False, report=True)
                    self.assertIn(f"Next: {step}", report)

    def test_a_failed_build_is_never_sent_on_from_a_branch_with_no_review_left(self):
        directory, state = self.ending("late", spent=1, state="fail", verdict="FAIL", recovery_pending=True,
                                       merge_note="done-when or review after the final check did not pass",
                                       landing_reds=1)
        self.assertIn("\nfinal check: failed at landing\n", (directory / "result.md").read_text())

        def told():
            return (handback.handback_line(state, directory, self.cfg),
                    stop.stop_line("late", {**state, "stop_kept": True}))
        line, stopped = told()
        self.assertIn("Next: rewrite the task and relaunch it with `from: ak/late`. Result:", line)
        self.assertEqual(stopped, "stopped late: branch ak/late kept; relaunch with from: ak/late")
        # a pull request's review has no task to rewrite, whoever wrote the pull request
        for own in (True, False):
            review = {**state, "own_pr": own, "review_pr": "https://github.com/acme/widgets/pull/7"}
            self.assertEqual(handback.next_move(review, ""), ("read the result", ""))
        # a resume is named only while there is a checkout to go on in, and a review left
        for place in (directory, directory / "gone"):
            named = "ak run resume late" in status._recovery_line({**state, "worktree": str(place)}, "late")
            self.assertEqual(named, place.is_dir())
        self.ending("again", spent=2, state="fail", verdict="FAIL", change="late")
        self.assertNotIn("ak run resume", status._recovery_line(state, "late"))
        line, stopped = told()
        self.assertIn("Next: split or redesign the task (original branch `ak/late`). Result:", line)
        self.assertEqual(stopped, "stopped late: branch ak/late kept; its reviews are spent: split or redesign the task")
        # only a seat's own pull request has a budget to spend
        for own, step in ((True, "split or redesign the task"), (False, "read the result")):
            self.assertEqual(handback.next_move({**review, "own_pr": own}, "")[0], step)
            self.assertEqual("reviews are spent" in stop.stop_line("late", {**review, "own_pr": own, "stop_kept": True}), own)

    def test_a_rejected_rebase_names_its_resume_only_while_a_review_is_left(self):
        directory, state = self.ending("late", spent=2, state="fail", verdict="FAIL", base="origin/main",
                                       review_records=[CLAIM, {"kind": "done"}],    # cut short in the seat's line
                                       handback_pending=True, policy={"review_rounds": 3},
                                       merge_note="done-when or review after the rebase of origin/main did not pass")
        config.save_session(self.cfg, "fix-api", "opus", ["astra"], {"cwd": str(self.root), "conversation": "thread"})
        state["round_summaries"][-1].update(head_sha="b" * 40)
        record.save_state(directory, state)
        (directory / "log.txt").write_text(f"WARN not merged: {state['merge_note']}\n")
        with patch.object(gitcall, "git", return_value="(fixture diff)"):
            run.write_result(directory, state, [])
        for left in (True, False):
            if not left:
                self.ending("again", spent=1, state="fail", verdict="FAIL", change="late")
                # a seat reopened to hear of it is sent to the result, current before it is told
                with patch.object(handback, "launcher_world", return_value=nullcontext(False)), \
                        patch.object(watch, "revive", side_effect=lambda *_a, **_kw: self.assertNotIn(
                            "ak run resume late", (directory / "result.md").read_text())) as revive:
                    handback.announce(state, directory, lambda _line: None, self.cfg)
                revive.assert_called_once()
            shown = (handback.handback_line(state, directory, self.cfg), (directory / "result.md").read_text(),
                     "\n".join(status.status_details(directory, state, activity=None)),
                     " / ".join(stop.ways_out(state, directory)))
            self.assertEqual(["ak run resume late" in text for text in shown], [left] * 4, shown)
        # a rebase nobody judged needs a review too, unless a PASS of this very commit is left to merge on
        commit = {"head_sha": "d" * 40, "tree_sha": "e" * 40}
        state.update(review=None, merge_note="the fixer did not finish the rebase of origin/main; it was aborted")
        state["round_summaries"][0].update(commit, verdict="PASS")
        state["round_summaries"][1] = {"round": 2, "verdict": "FAIL", "done_when": False}
        for head, offered in (("d" * 40, True), ("f" * 40, False)):
            with patch.object(gitcall, "commit_identity", return_value={**commit, "head_sha": head}):
                self.assertEqual("ak run resume late" in stop.ways_out(state, directory), offered)

    def test_each_ending_is_one_line_cut_at_a_sentence_with_its_next_step(self):
        for name, spent, extra, word, starts, ends, move in ENDINGS:
            directory, state = self.ending(name, spent, **extra)
            line = handback.handback_line(state, directory, self.cfg)
            self.assertLess(len(line), 400, line)
            found = LINE.fullmatch(line).groups()
            self.assertEqual(found[:3], (name, word, str(spent)), line)
            self.assertTrue(found[3].startswith(starts) and found[3].endswith(ends), line)
            self.assertEqual(found[4:], (move, config.tilde(directory / "result.md")))
            opening = (directory / "result.md").read_text().splitlines()[:3]
            self.assertEqual(opening[0], f"# {word} ({spent} of 3) — Finished {name}")
            self.assertEqual(opening[2], f"Next: {move}")
            if extra.get("error") or extra.get("merge_note"):
                self.assertIn((extra.get("error") or extra["merge_note"]).strip(), opening[1])
            else:
                self.assertIn(" ".join(CLAIM["what"].split()), opening[1])
                self.assertIn(CLAIM["why"], opening[1])
            for harness, _ in config.manifests():
                self.assertLessEqual(len(line), watch.screen(harness)["folds_over"] or len(line))
            with patch.object(watch, "longest", return_value=240):  # a harness folding sooner: details go
                short = handback.handback_line(state, directory, self.cfg)
            self.assertLessEqual(len(short), 240, short)
            self.assertTrue(LINE.fullmatch(short), short)

    def test_a_break_after_its_merge_says_what_broke_and_its_result_keeps_the_rest(self):
        directory, _ = self.ending("acme-live", merged=True, pr="https://github.com/acme/widget/pull/7")
        told = watch.after_merge_line("health: probe", "main", "acme/pull/7; " + "deployment gone " * 100)
        line = handback.not_live_line(told, directory)
        self.assertEqual(line, "run acme-live NOT LIVE (3 of 3): health: probe failed on main after this merge. "
                               f"Next: {handback.RESULT_NAMES}. Result: {config.tilde(directory / 'result.md')}")
        self.assertIn(told, (directory / "result.md").read_text())
        self.assertEqual((directory / "result.md").read_text().splitlines()[:3], [
            "# NOT LIVE (3 of 3) — Finished acme-live", f"Why: {told}",
            f"Next: {handback.RESULT_NAMES}"])
        self.assertIn("VERDICT: PASS", (directory / "result.md").read_text().splitlines())
        gone = directory.with_name("acme-gone")     # a run cleaned up since: its result comes back
        self.assertIn(f"Result: {config.tilde(gone / 'result.md')}", handback.not_live_line(told, gone))
        self.assertIn(told, (gone / "result.md").read_text())
        self.assertEqual((gone / "result.md").read_text().splitlines()[0],
                         "# NOT LIVE (0 of 0) — acme-gone")

    def test_the_opening_keeps_full_evidence_and_saved_notices(self):
        other = {**CLAIM, "path": "export.py", "what": "The export loses its heading.",
                 "why": "Readers mistake the first row for a heading."}
        directory, state = self.ending("acme-checks", spent=2, state="blocked", verdict="BLOCKED",
            error="The checks failed identically twice.",
            review_records=[CLAIM, other, {"kind": "done"}],
            done_when_failure={"every": [["check-rows", "rows last"], ["check-export", "export last"]],
                               "once": [["check-live", "live last"]]},
            final_check={"outcome": "failed", "where": "landing", "line": "check-live"})
        log = directory / "round-3/donewhen.log"
        log.parent.mkdir()
        log.write_text("$ preview\n[exit 0]\nExample: $ check-rows\n[exit 9]\nexample diagnostic\n\n"
                       "$ check-rows\n[exit 1]\n" + turns.cut(
                       "rows first\nrows second\n" + "later\n" * turns.OUT_CAP + "rows last\n",
                       directory, "donewhen") + "\n\n"
                       "$ check-ok\n[exit 0]\nok\n\n"
                       "$ check-export\n[exit 1]\nexport first\nexport second\nexport last\n")
        (directory / "final-check.log").write_text("$ preview\n[exit 0]\nExample: $ check-live\n[exit 9]\nexample diagnostic\n\n"
            "$ check-live\n[exit 1]\n--- AK_SHARD=1/1 ---\n[exit 1]\n" + turns.cut(
            "live first\n" + "later\n" * turns.OUT_CAP + "live last\n", directory, "final-check"))
        with patch.object(gitcall, "git", return_value="(fixture diff)"):
            run.write_result(directory, state, [])
        why = (directory / "result.md").read_text().splitlines()[1]
        for text in (state["error"], " ".join(CLAIM["what"].split()), CLAIM["why"], "rows[:-1]", other["what"],
                     other["why"], "`check-rows` — rows first rows second",
                     "`check-export` — export first export second", "`check-live` — --- AK_SHARD=1/1 --- [exit 1] live first"):
            self.assertIn(text, why)
        (directory / "result.md").unlink()
        handback.save_result(directory, notices=("Saved delivery details.",))
        handback.decision_line(state, directory)
        handback.record_result(directory, {**state, "worktree": None}, cfg=self.cfg)
        self.assertIn("\n## Seat notice\n\nSaved delivery details.", (directory / "result.md").read_text())

    def test_review_resume_footer_tracks_decision(self):
        directory, state = self.ending("acme-budget", spent=1, state="fail", verdict="FAIL",
            findings=FINDING, review_records=[CLAIM, {"kind": "done"}])
        state["rounds"] = 1
        result = directory / "result.md"
        command = "ak run resume acme-budget --rounds 3"
        old = f"continue: {command}"
        with patch.object(gitcall, "git", return_value="(fixture diff)"), \
                patch.object(transitions, "lineage_cap", return_value=3):
            run.write_result(directory, state, [])
            line = handback.decision_line(state, directory)   # the long claim cuts the seat message short
        self.assertIn(f"Next: {handback.RESULT_NAMES}, `{command}`.", line)
        self.assertNotIn("\n", line)
        text = result.read_text()
        opening, _, body = text.partition("\n\n")
        self.assertEqual(opening.splitlines()[2:4], [f"Next: {handback.RESULT_NAMES}", old])
        self.assertEqual(text.count("ak run resume"), 1)

        # A finding ending in the command, an old footer and a notice quoting the old result.
        history = body.rstrip() + f"\n{old}\n\n{old}\n"
        result.write_text(opening + "\n\n" + history)
        quote = history.split("(fixture diff)\n")[1]
        handback.save_result(directory, notices=(quote,))
        evidence = result.read_bytes().partition(b"\n\n")[2]
        for cap, step in ((4, handback.RESULT_NAMES), (1, "split the task"),
                          (config.Error("unreadable"), "read the result"), (4, handback.RESULT_NAMES)):
            with patch.object(transitions, "lineage_cap", side_effect=[cap]) as read:
                handback.decision_line(state, directory)
            read.assert_called_once()
            top, _, kept = result.read_bytes().partition(b"\n\n")
            self.assertEqual(kept, evidence)
            lines = top.decode().splitlines()
            self.assertEqual(lines[2], f"Next: {step}")
            self.assertEqual(lines[-1], "Only the advice above is current.")
            self.assertEqual([line for line in lines if "ak run resume" in line],
                             ["continue: ak run resume acme-budget --rounds 4"] if cap == 4 else [])

    def test_compact_budget_handback_keeps_followups_when_the_report_lags_the_record(self):
        directory, state = self.ending("acme-late", state="fail", verdict="FAIL",
            review_records=[CLAIM, {"kind": "done"}])
        result = directory / "result.md"
        followup = "export.py:8 - The exporter strips the header."
        state.update(followups=[followup], policy={"review_rounds": 4})
        for body in (result.read_text().partition("\n\n")[2], ""):
            with self.subTest(previous_report=bool(body)):
                if not body:
                    result.unlink()
                line = handback.handback_line(state, directory)
                self.assertLess(len(line), 400)
                text = result.read_text()
                self.assertIn(body, text)
                self.assertEqual(text.count(followup), 1)
                self.assertEqual(text.count("ak run resume"), 1)
                handback.handback_line(state, directory)
                self.assertEqual(result.read_text(), text)

    def test_quoted_seat_notice_survives_rebuild(self):
        directory, state = self.ending("acme-quote", spent=1, state="fail", verdict="FAIL",
            findings=FINDING, review_records=[CLAIM, {"kind": "done"}])
        (directory / "task.md").write_text("# Fix acme\n\n## Done when\n```bash\ncheck-rows\n```\n")
        result = directory / "result.md"
        example = "```markdown\r\n## Seat notice\r\n\r\nExample only.\r\n```"
        state["round_summaries"][0]["summary"] = example
        state["rounds"] = 1
        with patch.object(gitcall, "git", return_value="(fixture diff)"), \
                patch.object(transitions, "lineage_cap", return_value=3) as cap:
            run.write_result(directory, state, [])
            self.assertIn("continue: ak run resume acme-quote --rounds 3", result.read_text())
            handback.save_result(directory, notices=("Earlier.",))
            handback.save_result(directory, notices=("Later.",))
            cap.return_value = 1
            handback.record_decision(directory, state, "Rechecked the change.")

        text = result.read_text()
        self.assertIn("\nNext: split the task\n", text)
        self.assertEqual(text.count("## Reviewer findings"), 1)
        self.assertIn(FINDING, text)
        self.assertEqual(text.count("Example only."), 1)
        self.assertIn("```markdown\n\\## Seat notice\n\nExample only.\n```", text)
        self.assertNotIn("ak run resume acme-quote", text)
        self.assertEqual(text.partition(handback.NOTICES)[2], "Earlier.\n\n## Seat notice\n\nLater.\n")
        self.assertEqual(record.read_state(directory)["round_summaries"][0]["summary"], example)

    def test_a_failed_pr_landing_opens_with_every_checks_first_diagnostics(self):
        for suffix in ("", "-tests", "-legacy"):
            directory, state = self.ending(f"acme-landing{suffix}", state="waiting", own_pr=True,
                review_pr="https://github.com/acme/widgets/pull/7", landing_reds=3)
            log = directory / f"lander-{'a' * 40}{suffix}.log"
            text = ("$ check-rows\n[exit 1]\nrows first\nrows last\n\n"
                    "$ check-export\n[exit 1]\nexport first\n## Landing failed\nexport last\n")
            log.write_text(text)
            lp = SimpleNamespace(run_dir=directory, state=state, rnd=3, rounds=3, write=lambda: None)
            deliver.fail_pr_landing(lp, {"line": prompts.first_failure(text), "log": str(log)})
            self.assertEqual(state["state"], "fail")
            if suffix == "-legacy":
                state["final_check"].pop("log")
            handback.record_result(directory, state, cfg=self.cfg)
            why = (directory / "result.md").read_text().splitlines()[1]
            for diagnostic in ("`check-rows` — rows first", "`check-export` — export first"):
                self.assertIn(diagnostic, why)

    def test_forged_output_references_cannot_read_host_files(self):
        secret = self.root / "acme-whole-key.log"
        secret.write_text("ACME_PRIVATE_KEY\n")
        os.mkfifo(config.RUNS / "acme-whole-pipe.log")
        for kind in ("symlink_to", "hardlink_to"):
            link = config.RUNS / "acme-whole-alias.log"
            getattr(link, kind)(secret)
            for path in (secret, link, config.RUNS / ".." / secret.name, config.RUNS / "acme-whole-\0.log", config.RUNS / "acme-whole-pipe.log"):
                marker = f"[only part of this output is shown; all of it is in {path}]"
                self.assertEqual(turns.first_lines(marker, config.RUNS), marker)
            link.unlink()

    def test_what_the_line_cannot_hold_is_whole_in_its_result(self):
        cause = "a process stopped during a remote write " * 30 + "and nothing ended it"
        directory, state = self.ending("acme-stop", state="interrupted", verdict=None,
                                       recovery_pending=True, interruption_reason=cause)
        (directory / "result.md").write_text("# FAIL\n")     # written before its cause was
        self.assertIn(handback.UNSAID, handback.handback_line(state, directory, self.cfg))
        self.assertIn(cause, (directory / "result.md").read_text())
        self.assertEqual((directory / "result.md").read_text().splitlines()[:3], [
            "# FAIL (3 of 3) — Finished acme-stop", f"Why: {cause}", "Next: read the result"])
        with patch.object(watch, "longest", return_value=100):     # no room for a reason: refused
            self.assertRaises(config.Error, handback.handback_line, state, directory, self.cfg)
        directory, _ = self.ending("acme-many", state="fail", verdict="FAIL", findings=f"{FINDING}\n", findings_file="/acme/final.md",
                                   final_check={"outcome": "failed", "sha": "a" * 40, "line": "acme-check " * 80})
        self.assertIn("Every one in full: /acme/final.md", (directory / "result.md").read_text())
        self.assertIn("acme-check " * 79, (directory / "result.md").read_text())

    def test_an_ending_nothing_decides_about_has_no_decision_line(self):
        for name, extra in (("acme-merged", {"merged": True, "pr": "https://github.com/a/b/pull/1"}),
                            ("acme-stopped", {"state": "stopped"})):
            directory, state = self.ending(name, **extra)
            self.assertIsNone(handback.decision_line(state, directory))
            word = "PASS, merged" if extra.get("merged") else "FAIL"
            self.assertEqual((directory / "result.md").read_text().splitlines()[:3],
                             [f"# {word} — Finished {name}", "", "VERDICT: PASS"])


if __name__ == "__main__":
    unittest.main()
