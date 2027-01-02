"""A concession leaves independent proofs at the same line to ak's replay."""

from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import test_blocking_gate as gate
from agentkit import config, hand_in, roundloop


CONCEDE = ["concede", "api.py:2", "The flag is correct."]


def cli(workspace, channel, *args):
    channel = Path(channel)
    return subprocess.run(
        [sys.executable, str(REPO / "bin/ak"), "hand-in", *args],
        cwd=workspace,
        env={**os.environ, "HOME": str(channel.parent), hand_in.ENV: str(channel),
             "AGENTKIT_RUN": "", "AGENTKIT_RUN_DIR": "", "AGENTKIT_SESSION": "",
             "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_CODE": "",
             "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=30)


class DisputeIdentity(unittest.TestCase):
    def test_a_symlink_changes_the_dispute_path_but_not_the_handed_proof(self):
        findings = [dict(path="api.py", line=2, what=name, evidence={"run": f"check {name}"})
                    for name in ("flag", "mode")]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "settings.py").write_text('mode = "fixed"\nflag = "branch"\n')
            (root / "api.py").symlink_to("settings.py")
            dispute = hand_in.checked(["dispute", "api.py:2@1", "Intentional", "--quote", 'flag = "branch"'],
                                      root, role="fixer", findings=findings)
        self.assertEqual(dispute["path"], "settings.py")
        self.assertEqual(dispute["finding"], findings[0])

    def test_the_first_proof_is_shown_without_what_was_said_of_the_newest(self):
        proof = {"run": "check flag", "returncode": 1, "output": "", "base": {"sha": "b", "returncode": 1, "output": ""}}
        finding = dict(kind="finding", handed="follow-up", path="api.py", line=2, what="flag is wrong", why="breaks",
                       first=proof, evidence={**proof, "base": {**proof["base"], "returncode": 0}})
        newest, first = hand_in.item_text(dict(kind="dispute", why="Intentional", finding=finding,
                                               evidence={"quote": "flag"})).split("As first proven")
        self.assertIn("its proof passes on base", newest)
        self.assertNotIn("its proof passes on base", first)

    def test_select_dispute(self):
        findings = [
            {"kind": "finding", "path": "api.py", "line": 2, "what": "flag is wrong",
             "why": "breaks callers", "evidence": {"run": "check flag", "returncode": 1, "output": ""}},
            {"kind": "finding", "path": "api.py", "line": 2, "what": "mode is wrong",
             "why": "breaks callers", "evidence": {"run": "check mode", "returncode": 1, "output": ""}},
            {"kind": "finding", "path": "api.py", "line": 1, "what": "header is wrong",
             "why": "breaks callers", "evidence": {"run": "check header", "returncode": 1, "output": ""}},
            {"kind": "finding", "path": "src/@scope/api.py", "line": 1, "what": "scoped is wrong",
             "why": "breaks callers", "evidence": {"run": "check scoped", "returncode": 1, "output": ""}},
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            wt = root / "checkout"
            (wt / "src/@scope").mkdir(parents=True)
            (wt / "api.py").write_text('mode = "branch"\nflag = "branch"\n')
            (wt / "src/@scope/api.py").write_text('scoped = "branch"\n')
            listed = root / "findings.json"
            listed.write_text(json.dumps(findings))
            channel = Path(hand_in.start(root, wt, role="fixer", findings=listed))

            # Bare ambiguous site is refused before running evidence and names numbered choices.
            before = channel.read_bytes()
            bare = cli(wt, channel, "dispute", "api.py:2", "Intentional", "--run", "touch bare-ran")
            self.assertEqual(bare.returncode, 2, bare.stderr)
            for text in ("api.py:2@1", "flag is wrong", "api.py:2@2", "mode is wrong"):
                self.assertIn(text, bare.stderr)
            self.assertFalse((wt / "bare-ran").exists())
            self.assertEqual(channel.read_bytes(), before)

            # Invalid choices and unknown sites are refused before running evidence.
            for bad in ("api.py:2@0", "api.py:2@3", "api.py:2@two", "api.py:2@", "api.py:2@01",
                        "api.py:1@2", "api.py:9"):
                with self.subTest(site=bad):
                    res = cli(wt, channel, "dispute", bad, "Intentional", "--run", "touch bad-ran")
                    self.assertEqual(res.returncode, 2, res.stderr)
                    self.assertFalse((wt / "bad-ran").exists())
                    self.assertEqual(channel.read_bytes(), before)

            # Selecting the second finding saves its finding and leaves the first for replay.
            second = cli(wt, channel, "dispute", "api.py:2@2", "Mode is right", "--run", "true")
            self.assertEqual(second.returncode, 0, second.stderr)
            disputes = hand_in.read(channel).disputes
            self.assertEqual([(row["path"], row["line"], row["what"]) for row in disputes],
                             [("api.py", 2, "mode is wrong")])
            self.assertEqual(disputes[0]["finding"], findings[1])

            # Additional evidence for the same selected finding still works.
            more = cli(wt, channel, "dispute", "api.py:2@2", "Also quoted", "--quote", 'flag = "branch"')
            self.assertEqual(more.returncode, 0, more.stderr)
            self.assertEqual(len(hand_in.read(channel).disputes), 2)

            # Ordinary PATH:LINE works for unique sites, including paths containing "@".
            for site in ("api.py:1", "src/@scope/api.py:1"):
                res = cli(wt, channel, "dispute", site, "Intentional", "--run", "true")
                self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual([row["finding"] for row in hand_in.read(channel).disputes],
                             [findings[i] for i in (1, 1, 2, 3)])

            helped = cli(wt, channel, "dispute", "-h")
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertIn("PATH:LINE@N", helped.stdout)


class DisputedProof(unittest.TestCase):
    setUp = gate.BlockingGate.setUp
    commit = gate.BlockingGate.commit
    review = gate.BlockingGate.review
    write = gate.BlockingGate.write
    dispute = gate.BlockingGate.dispute
    disputed = gate.BlockingGate.disputed
    prompt = gate.BlockingGate.prompt

    def test_the_other_proof_still_blocks_once(self):
        self.disputed(gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed))
        self.assertEqual(self.review(CONCEDE), "FAIL")
        [blocker] = [row for row in self.lp.state["review_records"] if row["kind"] == "finding"]
        self.assertEqual(blocker["evidence"]["run"], self.mode_fixed)
        prompt = self.prompt()
        self.assertIn("api.py:2 - flag needs fixed mode - still fails (exit 7)", prompt)
        self.assertIn("api.py:2 - flag is wrong - disputed by the fixer", prompt)
        self.assertNotIn("flag needs fixed mode - disputed", prompt)
        [conceded] = self.lp.state["disputes"]
        self.assertTrue(conceded.startswith("Conceded: api.py:2 - flag is wrong"), conceded)

    def test_the_other_proof_passes_where_the_fix_moved_the_line(self):
        self.disputed(gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed))
        self.write('# settings\nmode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(["concede", "api.py:3", CONCEDE[2]]), "PASS")
        self.assertIn("api.py:3 - flag needs fixed mode - fixed", self.prompt())
        self.assertIn("## Disputes\n- api.py:3 - flag is wrong", self.prompt())

    def test_a_single_disputed_proof_is_left_to_the_reviewer(self):
        self.disputed()
        self.assertEqual(self.review(CONCEDE), "PASS")
        self.assertIn("api.py:2 - flag is wrong - disputed by the fixer", self.prompt())
        self.assertFalse((self.lp.round_dir / "replay-1.log").exists())

    def fixer_disputes(self, *evidence, site="api.py:2"):
        """The next round's fixer disputing `site` with each of `evidence`, as `ak hand-in` answers it."""
        fixer = self.directory / f"round-{self.lp.rnd + 1}/executor"
        fixer.mkdir(parents=True, exist_ok=True)
        channel = hand_in.start(fixer, self.wt, role="fixer",
                                findings=self.lp.round_dir / "reviewer" / hand_in.FINDINGS_FILE)
        self.lp.state["dispute_files"] = [channel]
        return [cli(self.wt, channel, "dispute", site, "Intentional", *each) for each in evidence]

    def test_evidence_a_review_upheld_a_finding_against_counts_no_second_time(self):
        self.disputed()
        uphold = ["uphold", "api.py:2", "Required"]
        judged, other = ["--run", gate.probe("True")], ["--quote", 'flag = "branch"']
        # the review that upheld it hands it in once more: its own record stands, and knows too
        self.assertEqual(self.review(uphold, gate.finding("api.py:2", "flag is wrong", self.flag_fixed)), "FAIL")
        self.assertEqual([each.returncode for each in self.fixer_disputes(judged, other)], [2, 0])
        self.assertEqual(self.review(uphold), "FAIL")
        for refused in self.fixer_disputes(judged, other):
            self.assertIn("upheld this finding against that very evidence", refused.stderr)

    def test_findings_sharing_a_check_each_keep_what_their_own_review_decided(self):
        both = gate.probe('api.flag == api.mode == "fixed"')
        agree = gate.probe("api.flag == api.mode")
        for reworded in "", "still ":
            with self.subTest(reworded=reworded):
                self.setUp()
                self.assertEqual(self.review(gate.finding("api.py:1", "mode is wrong", both),
                                             gate.finding("api.py:2", "flag is wrong", both)), "FAIL")
                self.assertEqual(self.fixer_disputes(["--run", agree])[0].returncode, 0)
                self.write(f'mode = "partial"\nflag = "partial"\n# {agree}\n', "Revise both")
                self.assertEqual(self.review(["uphold", "api.py:2", "Agreeing is not enough"],
                                             gate.finding("api.py:1", f"{reworded}mode is wrong", both),
                                             gate.finding("api.py:2", f"{reworded}flag is wrong", both)), "FAIL")
                # a command's words quoted from a comment are other evidence than its run
                self.assertEqual([each.returncode for each in self.fixer_disputes(
                    ["--run", agree], ["--quote", agree])], [2, 0])
                self.assertEqual(self.fixer_disputes(["--run", agree], site="api.py:1")[0].returncode, 0)

    def test_a_check_shared_in_one_hunk_passes_no_ruling_to_another_finding(self):
        both = gate.probe('api.flag == api.mode == "fixed"')
        agree = ["--run", gate.probe("api.flag == api.mode")]
        mode, flag, reworded = (gate.finding(site, what, both) for site, what in (
            ("api.py:1", "mode is wrong"), ("api.py:2", "flag is wrong"), ("api.py:2", "flag is still wrong")))
        # both old lines now stand at line 1; (found first, handed in again, each one's dispute after)
        for found, again, answers in (
                ([flag], [mode, flag], {1: 0, 2: 2}),           # mode is new
                ([flag], [mode, reworded], {1: 0, 2: 2}),
                ([mode, flag], [mode, reworded], {1: 0, 2: 2}),
                ([mode, flag], [mode], {"1@1": 0, "1@2": 2})):  # flag was left out, and still fails
            with self.subTest(found=found, again=again):
                self.setUp()
                self.assertEqual(self.review(*found), "FAIL")
                self.assertEqual(self.fixer_disputes(agree)[0].returncode, 0)
                self.write('mode = "branch-v2"\nflag = mode\nextra = 1\n', "Derive the flag")
                self.assertEqual(self.review(["uphold", "api.py:1", "Not enough"], *again), "FAIL")
                self.assertEqual({at: self.fixer_disputes(agree, site=f"api.py:{at}")[0].returncode
                                  for at in answers}, answers)

    def test_a_dispute_after_a_replay_shows_what_first_proved_the_finding(self):
        told = "python3 -S -c 'import api; print(api.mode, api.flag); raise SystemExit(7)'"
        self.assertEqual(self.review(gate.finding("api.py:2", "flag is wrong", told)), "FAIL")
        first = self.head
        self.write('mode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(), "FAIL")
        # handed in once more by the reviewer, the finding keeps it too
        self.assertEqual(self.review(gate.finding("api.py:2", "flag is wrong", told)), "FAIL")
        self.fixer_disputes(["--run", "true"])
        self.assertEqual(self.review(CONCEDE), "PASS")
        self.assertIn(f"As first proven - flag is wrong - breaks callers\n  $ {told}\n  Commit {first}:\n  [exit 7]\n"
                      f"  branch branch\n  \n  Base {self.base}:\n  [exit 7]\n  base base", self.prompt())

    def dispute_at_shared_line(self, *sites):
        self.assertEqual(self.review(
            gate.finding("api.py:2", "flag is wrong", self.flag_fixed),
            gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed)), "FAIL")
        fixer = self.directory / "round-2/executor"
        fixer.mkdir(parents=True)
        channel = hand_in.start(fixer, self.wt, role="fixer",
                                findings=self.lp.round_dir / "reviewer" / hand_in.FINDINGS_FILE)
        for site in sites:
            chosen = cli(self.wt, channel, "dispute", site, "Intentional", "--run", "true")
            self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.lp.state.setdefault("dispute_files", []).append(channel)

    def attempts(self):
        """Two earlier attempts at this change, whose names sort against the order they started in, and one that passed."""
        def found(what, line, command, code=1, why="Breaks callers"):
            return {"kind": "finding", "path": "api.py", "line": line, "what": what, "why": why,
                    "requirement": "Fix the flag.", "cited": "present", "handed": "follow-up",
                    "evidence": {"run": command, "returncode": code, "output": "said then"}}
        change = "20270101-0900-write"
        for start, name, verdict, rows in (
                (1, change, "FAIL", [found("flag is wrong", 1, self.flag_fixed, 7), found("flag is wrong", 1, self.flag_fixed, 8),
                                     found("mode is wrong", 1, "true")]),
                (2, "20270101-0900-fix", "FAIL", [found("flag is wrong", 2, self.flag_fixed, 7),
                                                  found("flag is wrong", 3, self.flag_fixed, 7),
                                                  found("mode is wrong", 1, "true", why="Breaks readers"),
                                                  {**found("extra is unread", 3, ""), "evidence": {"quote": "extra"}},
                                                  found("extra is wrong", 3, "exit 127")]),
                (3, "20270101-0900-docs", "PASS", [found("extra is missing", 3, "exit 1")])):
            (config.RUNS / name).mkdir(parents=True)
            (config.RUNS / name / "run.json").write_text(json.dumps(
                {"run_id": name, "change": change, "started_at": start, "verdict": verdict, "review_records": rows}))
        self.lp.state["change"] = change

    def test_what_earlier_attempts_were_sent_back_for_is_tried_again_and_answered(self):
        self.attempts()
        first = json.dumps(self.lp.state)
        for verb, verdict in ("uphold", "FAIL"), ("concede", "PASS"):
            with self.subTest(verdict=verdict):
                self.lp.state = json.loads(first)
                self.assertEqual(self.review([verb, "api.py:2", "The task says so."], ["concede", "api.py:3", "It never read it."]), verdict)
                blocking = [(row["what"], row["line"], row["evidence"]["commit"])
                            for row in self.lp.state["review_records"] if row["kind"] == "finding"]
                self.assertEqual(blocking, [("flag is wrong", 2, self.head)] * (verdict == "FAIL"))
                self.assertNotIn("passes on base", self.lp.findings)    # that attempt's base: none was asked here
                kept = json.dumps(self.lp.state["inherited"]) + (self.lp.round_dir / "earlier.json").read_text()
                self.assertNotIn("said then", kept)     # nor what it read then
                prompt = self.prompt()
                for text in ("- api.py:1 - mode is wrong - Breaks callers\n  proof: true - fixed (the proof passes now)\n",
                             "- api.py:1 - mode is wrong - Breaks readers\n  proof: true - fixed (the proof passes now)\n",
                             f"- api.py:1 - flag is wrong - Breaks callers\n  proof: {self.flag_fixed} - "
                             "fails with exit 7, not the exit 8 it was proven with\n",
                             f"- api.py:2 - flag is wrong - Breaks callers\n  proof: {self.flag_fixed} - still fails (exit 7)\n",
                             f"- api.py:3 - flag is wrong - Breaks callers\n  proof: {self.flag_fixed} - still fails (exit 7)\n",
                             "- api.py:3 - extra is wrong - Breaks callers\n  proof: exit 127 - could not run (exit 127)\n",
                             "## Earlier findings left to you\n- api.py:2 - flag is wrong - an earlier attempt"):
                    self.assertEqual(prompt.count(text), 1, text)
                # the newer attempt has the other one of line 1, failing alike, at line 2
                self.assertEqual(prompt.count("- api.py:1 - flag is wrong"), 1)
                for gone in "extra is missing", "extra is unread":      # the attempt passed; no command proved it
                    self.assertNotIn(gone, prompt)
        conceded = self.lp.state["disputes"][0]
        self.assertTrue(conceded.startswith("Conceded: api.py:2 - flag is wrong"), conceded)
        self.assertTrue(conceded.endswith("Conceded: The task says so."), conceded)
        self.assertNotIn("(present in the task)", conceded)     # that was the earlier attempt's task
        # one answer holds for the whole run, also where the next review judges the whole change again
        self.assertEqual(self.review(), "PASS")
        self.assertNotIn("## What earlier attempts", self.prompt())

    def interrupt_review(self, *answers):
        main = hand_in.main
        with patch.object(hand_in, "main", lambda args: sys.exit() if args == ["done"] else main(args)), \
                self.assertRaises(SystemExit):
            self.review(*answers)
        self.commands = ()
        return partial(roundloop.resume_review, self.lp, verified=(True, "$ true\n[exit 0]"))

    def test_proofs_on_one_line_of_the_same_pr_keep_their_answers_on_resume(self):
        url = "https://github.com/acme/widget/pull/7"
        self.lp.state["pr"] = url
        earlier = config.RUNS / "20270101-0900-review"
        earlier.mkdir()
        rows = [dict(kind="finding", path="api.py", line=2, what="wrong settings", why="breaks callers",
                     evidence=dict(run=command, returncode=7)) for command in (self.flag_fixed, self.mode_fixed)]
        (earlier / "run.json").write_text(json.dumps(
            dict(run_id=earlier.name, review_pr=url + "/", verdict="FAIL", review_records=rows)))
        again = self.interrupt_review(["concede", "api.py:2@1", "Flag dropped"],
                                      ["uphold", "api.py:2@2", "Mode required"])
        prompt = self.prompt()
        for n, command in enumerate((self.flag_fixed, self.mode_fixed), 1):
            self.assertIn(f"api.py:2@{n} - wrong settings - breaks callers\n  proof: {command}", prompt)
        self.assertEqual(again(), "FAIL")
        blocker, = hand_in.Review(self.lp.state["review_records"]).findings
        self.assertEqual(blocker["evidence"]["run"], self.mode_fixed)
        self.assertIn(f"$ {self.flag_fixed}\nCommit {self.head}:\n[exit 7]", self.lp.state["disputes"][0])

    def test_a_first_review_taken_up_again_asks_only_for_what_fails_by_then(self):
        self.attempts()
        again = self.interrupt_review(*(["concede", site, "It is never read."] for site in ("api.py:2", "api.py:3")))
        for run_json in config.RUNS.glob("20270101-0900-*/run.json"):   # whatever those attempts come to since
            run_json.write_text(run_json.read_text().replace("flag is wrong", "flag is odd"))
        self.write('mode = "branch"\nflag = "branch"\nextra = 2\n', "Merge newer main")
        with self.assertRaisesRegex(config.Error, "unanswered disputes:\napi.py:2 .*\napi.py:3 "):     # open on this one
            again()
        self.write('mode = "branch"\nflag = "fixed"\nextra = 1\n', "Fix the flag")
        self.assertEqual(again(), "PASS")
        prompt = (self.directory / "round-1/reviewer-attempt3/prompt.md").read_text()
        self.assertEqual(prompt.count(" - flag is wrong - Breaks callers\n"), 3)

    def test_scratch_replays_only_the_finding_still_upheld(self):
        self.lp.scratch = True
        self.lp.validation = {}
        self.dispute_at_shared_line("api.py:2@1", "api.py:2@2")
        self.assertEqual(self.review(["uphold", "api.py:2@1", "Required"],
                                     ["concede", "api.py:2@2", "Agreed"],
                                     ["concede", "api.py:2@1", "Intentional"],
                                     ["uphold", "api.py:2@2", "Required"]), "FAIL")
        [finding] = hand_in.Review(self.lp.state["review_records"]).findings
        self.assertEqual(finding["evidence"]["commit"], "workspace")
        self.assertEqual(finding["evidence"]["run"], self.mode_fixed)
        proofs = self.prompt().split("## Disputes\n")[1]
        self.assertIn("- api.py:2@1 - flag is wrong", proofs)
        self.assertIn("- api.py:2@2 - flag needs fixed mode", proofs)
        self.assertIn("Conceded: Intentional", self.lp.state["disputes"][0])

    def test_selecting_the_second_finding_keeps_the_first_replayed(self):
        self.dispute_at_shared_line("api.py:2@2")
        self.assertEqual(self.review(CONCEDE), "FAIL")
        [blocker] = [row for row in self.lp.state["review_records"] if row["kind"] == "finding"]
        self.assertEqual(blocker["evidence"]["run"], self.flag_fixed)
        prompt = self.prompt()
        self.assertIn("api.py:2 - flag is wrong - still fails (exit 7)", prompt)
        self.assertIn("api.py:2 - flag needs fixed mode - disputed by the fixer", prompt)
        self.assertNotIn("flag is wrong - disputed", prompt)
        [conceded] = self.lp.state["disputes"]
        self.assertTrue(conceded.startswith("Conceded: api.py:2 - flag needs fixed mode"), conceded)


if __name__ == "__main__":
    unittest.main()
