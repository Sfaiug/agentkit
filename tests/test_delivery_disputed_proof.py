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

    def dispute_at_shared_line(self, *sites):
        self.assertEqual(self.review(
            gate.finding("api.py:2", "flag is wrong", self.flag_fixed),
            gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed)), "FAIL")
        for chosen in self.fixer_disputes(*([site, "--run", "true"] for site in sites)):
            self.assertEqual(chosen.returncode, 0, chosen.stderr)

    def fixer_disputes(self, *disputes):
        """What `ak hand-in dispute` answers the next round's fixer on each of `disputes`."""
        fixer = self.directory / f"round-{self.lp.rnd + 1}/executor"
        fixer.mkdir(parents=True)
        channel = hand_in.start(fixer, self.wt, role="fixer",
                                findings=self.lp.round_dir / "reviewer" / hand_in.FINDINGS_FILE)
        self.lp.state.setdefault("dispute_files", []).append(channel)
        return [cli(self.wt, channel, "dispute", site, "Intentional", *evidence) for site, *evidence in disputes]

    def test_evidence_a_review_upheld_a_finding_against_is_refused_the_next_time(self):
        self.write('mode = "branch"\nflag = "branch"\nextra = 1  # true\n', "Comment")
        flag, odd = (gate.finding("api.py:2", what, self.flag_fixed) for what in ("flag is wrong", "flag is odd"))
        uphold, quoted, ran = ["uphold", "api.py:2", "Required"], ["api.py:2", "--quote", "true"], ["api.py:2", "--run", "true"]
        # handed in; carried on by ak; the review's own copy beside it; in other words it is a new one
        for handed, disputes, refused in (([flag], [quoted], [0]), ([uphold], [quoted, ran], [2, 0]),
                                          ([uphold, flag], [quoted, ran], [2, 2]), ([odd], [quoted, ran], [0, 0])):
            self.assertEqual(self.review(*handed), "FAIL")
            for answer, code in zip(self.fixer_disputes(*disputes), refused, strict=True):
                self.assertEqual((answer.returncode, "that very evidence" in answer.stderr), (code, code == 2))

    def test_two_findings_rewritten_together_each_keep_their_own_history(self):
        check = gate.probe('api.mode == api.flag == "fixed"')
        mode, flag = (["finding", f"api.py:{line}", "wrong default", f"breaks {name}", "--run", check]
                      for line, name in enumerate(("mode", "flag"), 1))
        upheld = [["uphold", f"api.py:{line}", "Required"] for line in (1, 2)]
        disputes = [["api.py:1", "--run", "grep -q mode api.py"], ["api.py:2", "--run", "grep -q flag api.py"]]
        self.assertEqual(self.review(mode, flag), "FAIL")
        # the reviewer repeats both, then one: ak carries the other on
        for value, copies, code in (("other", (mode, flag), 0), ("another", (mode,), 2)):
            self.assertEqual([answer.returncode for answer in self.fixer_disputes(
                *disputes, *([site, "--run", f"test {value}"] for site, *_ in disputes))], [code, code, 0, 0])
            self.write(f'mode = "{value}"\nflag = "{value}"\nextra = 1\n', "Change both defaults")
            self.assertEqual(self.review(*upheld, *copies), "FAIL")
            rows = hand_in.Review(self.lp.state["review_records"]).findings
            self.assertEqual(sorted((row["line"], row["first"]["why"]) for row in rows),
                             [(1, "breaks mode"), (2, "breaks flag")])
            self.assertEqual(len({row["finding_id"] for row in rows}), 2)

    def test_a_scratch_finding_repeated_with_no_dispute_keeps_its_history(self):
        self.lp.scratch, self.lp.validation = True, {}
        flag, evidence = gate.finding("api.py:2", "flag is wrong", self.flag_fixed), ["api.py:2", "--run", "true"]
        self.assertEqual(self.review(flag), "FAIL")
        self.assertEqual(self.fixer_disputes(evidence)[0].returncode, 0)
        self.assertEqual(self.review(["uphold", "api.py:2", "Required"]), "FAIL")
        [upheld] = hand_in.Review(self.lp.state["review_records"]).findings
        self.assertEqual(self.review(flag), "FAIL")
        [copy] = hand_in.Review(self.lp.state["review_records"]).findings
        self.assertEqual(copy["first"], upheld["first"])
        self.assertEqual(self.fixer_disputes(evidence)[0].returncode, 2)

    def test_a_dispute_after_a_replay_shows_what_first_proved_the_finding(self):
        gate.run.history.start_run("gate-fixture", repo="acme")
        told = "python3 -S -c 'import api; print(api.mode, api.flag); raise SystemExit(7)'"
        self.assertEqual(self.review(gate.finding("api.py:2", "flag is wrong", told)), "FAIL")
        first = self.head
        self.write('mode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(), "FAIL")
        self.fixer_disputes(["api.py:2", "--run", "true"])
        # the reviewer's copy, for a reason of its own, on another of the lines the fix split its line into
        self.write('mode = "fixed"\nflag = (\n    "other"\n)\nextra = 1\n', "Split the flag")
        copy = ["breaks fixed mode" if word == "breaks callers" else word
                for word in gate.finding("api.py:3", "flag is wrong", told)]
        self.assertEqual(self.review(["uphold", "api.py:2", "Required"], copy), "FAIL")
        self.assertEqual([answer.returncode for answer in self.fixer_disputes(
            ["api.py:3", "--run", "true"], ["api.py:3", "--run", "test -f api.py"])], [2, 0])
        self.assertEqual(self.review(["concede", "api.py:3", CONCEDE[2]]), "PASS")
        # both of its reports were false alarms
        self.assertEqual(gate.run.history._reviews_read()[2]["gate-fixture"], (2, 2))
        self.assertIn(f"As first proven - flag is wrong - breaks callers\n  $ {told}\n  Commit {first}:\n  [exit 7]\n"
                      f"  branch branch\n  \n  Base {self.base}:\n  [exit 7]\n  base base\n  Dispute: Intentional", self.prompt())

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
