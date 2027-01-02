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
from agentkit import config, hand_in, prompts, roundloop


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
        fixer = self.directory / "round-2/executor"
        fixer.mkdir(parents=True)
        channel = hand_in.start(fixer, self.wt, role="fixer",
                                findings=self.lp.round_dir / "reviewer" / hand_in.FINDINGS_FILE)
        for site in sites:
            chosen = cli(self.wt, channel, "dispute", site, "Intentional", "--run", "true")
            self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.lp.state.setdefault("dispute_files", []).append(channel)

    def test_a_dispute_shows_what_first_proved_a_finding_ak_ran_again(self):
        told = "python3 -S -c 'import api; print(api.mode, api.flag); raise SystemExit(7)'"
        flag, mode = gate.finding("api.py:2", "flag is wrong", told), gate.finding("api.py:1", "mode is wrong", told)
        shown = []
        # a reviewer that stopped without a verdict proved nothing: ak never ran its command on a commit
        prompts.record_findings(self.lp, self.directory / "round-1/stopped", hand_in.Review([
            {"kind": "finding", "path": "api.py", "line": 1, "what": "mode is unweighed", "why": "breaks callers",
             "evidence": {"run": told, "returncode": 7, "output": "edited branch"}}]))
        # ak's own run is the next proof, then the review's, beside another finding by the same command
        for value, handed in ("first", [flag]), ("second", []), ("third", [flag, mode]), ("fourth", []):
            self.write(f'mode = "{value}"\nflag = "branch"\nextra = 1\n', f"Set the mode to {value}")
            self.assertEqual(self.review(*handed), "FAIL")
            shown += [f"\n- {site} - {what} - {why}\n  $ {told}\n  Commit {self.head}:\n  [exit 7]\n  {value} branch\n  \n"
                      f"  Base {self.base}:\n  [exit 7]\n  base base" for _, site, what, why, *_ in handed]
        self.dispute("api.py", 2, "flag is wrong", "true")
        self.assertEqual(self.review(CONCEDE), "FAIL")
        self.assertIn("\n\n## What earlier reviews proved with a disputed finding's command" + "".join(shown), self.prompt())

    def attempts(self):
        """Three earlier attempts at this change, whose names sort against the order they started in: what
        the first was sent back for, the second's review answered, and the third ended before any."""
        def found(what, line, command, code=1, why="Breaks callers", **proof):
            return {"kind": "finding", "path": "api.py", "line": line, "what": what, "why": why,
                    "requirement": "Fix the flag.", "cited": "present", "handed": "follow-up",
                    "evidence": {"run": command, "commit": "c0", "returncode": code, "output": "said then\n",
                                 "base": {"sha": "b0", "returncode": 0, "output": "base then\n", "tests": "c0"}, **proof}}
        change = "20270101-0900-write"
        for start, name, reviewed, rows in (
                (1, change, {"reviewed_sha": "c0", "findings_by": ["codex", "first"]}, [found("mode is gone", 1, "exit 1")]),
                (2, "20270101-0900-fix", {"reviewed_sha": "c1", "findings_by": ["codex", "last"],
                                          "turned_down": [["cat api.py"]]},
                 [found("flag is wrong", 1, self.flag_fixed, 8), found("mode is wrong", 1, "true"),
                  found("flag is wrong", 2, self.flag_fixed, 7),
                  {**found("flag is wrong", 3, self.flag_fixed, 7, since="a0"), "replayed": "still failing"},
                  found("mode is wrong", 1, "true", why="Breaks readers"),
                  {**found("extra is unread", 3, ""), "evidence": {"quote": "extra"}},
                  found("extra is wrong", 3, "exit 127", since="a0")]),
                (3, "20270101-0900-docs", {}, [])):
            (config.RUNS / name).mkdir(parents=True)
            (config.RUNS / name / "run.json").write_text(json.dumps(
                {"run_id": name, "change": change, "started_at": start, "verdict": "FAIL", "review_records": rows, **reviewed}))
        self.lp.state["change"] = change

    def test_a_retry_goes_on_from_the_last_review_of_the_code_it_goes_on_from(self):
        def taken(**newest):
            """(what it inherits, whose review that was, what that turned down), the newest attempt being so."""
            kept = json.loads(saved)
            (last / "run.json").write_text(json.dumps({**kept, **newest}))
            self.lp.state = {"change": kept["change"], "run_id": "now"}
            rows = prompts.inherited_findings(self.lp)
            return {row["what"] for row in rows}, self.lp.state.get("findings_by"), self.lp.state.get("turned_down")
        self.attempts()
        last = config.RUNS / "20270101-0900-fix"
        saved = (last / "run.json").read_text()
        for task in last, self.directory:
            (task / "task.md").write_text(f"# {task.name}\n\n## Goal\nFix the flag.\n\n## Decided\nAccepted: {task.name}")
        wrong = {"flag is wrong", "mode is wrong", "extra is wrong"}
        self.assertEqual(taken(), (wrong, ["codex", "last"], [["cat api.py"]]))
        # adding or dropping `## Decided` leaves what the task asks for the same
        (self.directory / "task.md").write_text("# Retry\n\n## Goal\nFix the flag.\n")
        self.assertEqual(taken(), (wrong, ["codex", "last"], [["cat api.py"]]))
        self.assertEqual(taken(verdict="PASS"), (set(), None, None))        # its review found everything mended
        # this one goes on from the older attempt's branch, not from that one's
        first = config.RUNS / "20270101-0900-write/run.json"
        first.write_text(first.read_text().replace('"c0", "findings_by"', f'"{self.base}", "findings_by"'))
        self.assertEqual(taken(), ({"mode is gone"}, ["codex", "first"], None))
        self.assertEqual(taken(reviewed_sha=self.head)[0], wrong)
        # a task that asks for something else by now hears the same evidence again
        (self.directory / "task.md").write_text("# Write\n\n## Goal\nDrop the flag.\n")
        self.assertEqual(taken(reviewed_sha=self.head)[1:], (["codex", "last"], None))
        # an unreadable or missing task keeps turned-down evidence to itself
        (last / "task.md").write_text("---\nbroken\n---\n# Bad\n")
        self.assertEqual(taken(reviewed_sha=self.head)[1:], (["codex", "last"], None))
        for task in last, self.directory:       # two tasks nobody can read are not the same one
            (task / "task.md").unlink()
        self.assertEqual(taken(reviewed_sha=self.head)[1:], (["codex", "last"], None))
        # a scratch run takes nothing over
        self.lp.scratch = True
        self.assertEqual(taken(reviewed_sha=self.head), (set(), None, None))
        self.assertNotIn("attempts", self.lp.state)
        # a gone attempt folder shows no proof without stopping the run
        self.lp.scratch = False
        self.lp.state["attempts"] = ["20270101-0900-gone"]
        disputes = hand_in.Review([{"kind": "dispute", "finding": {"evidence": {"run": self.flag_fixed}}}])
        self.assertEqual(prompts.earlier_proofs(self.lp, disputes), "")

    def test_stopped_runs_keep_findings_by_mid_review_and_drop_turned_down_after_pass(self):
        change = "20270101-0900-stopped"
        self.lp.state.update(run_id=change)
        self.assertEqual(self.review(gate.finding("api.py:2", "flag is wrong", self.flag_fixed)), "FAIL")
        by = self.lp.state["findings_by"]
        self.dispute("api.py", 2, "flag is wrong", "true")
        self.assertEqual(self.review(["uphold", "api.py:2", "Required"]), "FAIL")
        turned = self.lp.state["turned_down"]
        self.write('mode = "fixed"\nflag = "branch"\nextra = 1\n', "Mend the mode")
        self.interrupt_review()
        earlier = config.RUNS / change
        earlier.mkdir(parents=True)
        for task in earlier, self.directory:
            (task / "task.md").write_text("# Fix\n\n## Goal\nFix the flag.\n")
        # Stopped during the next review: findings, who raised them and turned-down evidence all come over.
        (earlier / "run.json").write_text(json.dumps({**self.lp.state, "state": "stopped", "verdict": "STOPPED"}))
        mid = dict(self.lp.state)
        self.lp.state = {"run_id": "now", "change": change}
        self.assertEqual([row["what"] for row in prompts.inherited_findings(self.lp)], ["flag is wrong"])
        self.assertEqual((self.lp.state.get("findings_by"), self.lp.state.get("turned_down")), (by, turned))
        # Once a review passes, stopping, blocking or pending landing leaves nothing to take over, even on older state.
        self.lp.state = mid
        self.write('mode = "branch"\nflag = "fixed"\nextra = 1\n', "Fix the flag")
        self.assertEqual(self.review(), "PASS")
        self.assertNotIn("findings_by", self.lp.state)
        self.assertNotIn("turned_down", self.lp.state)
        for extra in ({"verdict": "STOPPED", "turned_down": turned},
                      {"verdict": "BLOCKED", "turned_down": turned},
                      {"verdict": None, "review": None, "review_pending": {"earlier": []}, "turned_down": turned}):
            (earlier / "run.json").write_text(json.dumps({**self.lp.state, **extra}))
            self.lp.state = {"run_id": "now", "change": change}
            self.assertEqual((prompts.inherited_findings(self.lp), self.lp.state.get("findings_by"),
                              self.lp.state.get("turned_down")), ([], None, None), extra)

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
                self.assertNotIn("passes on base", self.lp.findings)    # it did for that attempt alone
                prompt = self.prompt()
                asked = (self.lp.round_dir / "earlier.json").read_text() + json.dumps(self.lp.state["disputes"])
                self.assertNotRegex(prompt + self.lp.findings + asked, "(said|base) then")      # nor what it read then
                for text in ("- api.py:1 - mode is wrong - Breaks callers\n  proof: true - fixed (the proof passes now)\n",
                             "- api.py:1 - mode is wrong - Breaks readers\n  proof: true - fixed (the proof passes now)\n",
                             f"- api.py:1 - flag is wrong - Breaks callers\n  proof: {self.flag_fixed} - "
                             "fails with exit 7, not the exit 8 it was proven with\n",
                             f"- api.py:2 - flag is wrong - Breaks callers\n  proof: {self.flag_fixed} - still fails (exit 7)\n",
                             f"- api.py:3 - flag is wrong - Breaks callers\n  proof: {self.flag_fixed} - still fails (exit 7)\n",
                             "- api.py:3 - extra is wrong - Breaks callers\n  proof: exit 127 - could not run (exit 127)\n",
                             "## Earlier findings left to you\n- api.py:2 - flag is wrong - an earlier attempt"):
                    self.assertEqual(prompt.count(text), 1, text)
                for gone in "mode is gone", "extra is unread":      # a later review answered it; no command proved it
                    self.assertNotIn(gone, prompt)
        conceded = self.lp.state["disputes"][0]
        self.assertTrue(conceded.startswith("Conceded: api.py:2 - flag is wrong"), conceded)
        self.assertTrue(conceded.endswith("Conceded: The task says so."), conceded)
        self.assertNotIn("(present in the task)", conceded)     # that was the earlier attempt's task
        # one answer holds for the whole run, also where the next review judges the whole change again
        self.assertEqual(self.review(), "PASS")
        self.assertNotIn("## What earlier attempts", self.prompt())

    def test_who_mends_what_an_earlier_attempt_left_sees_what_base_did(self):
        self.attempts()
        # its builder as that attempt read it, its fixer as ak ran both now
        built = prompts.inherited_section(prompts.inherited_findings(self.lp))
        self.assertIn(f"challenge it): Fix the flag.\n  $ {self.flag_fixed}\n  Commit c0:\n  [exit 7]\n  said then\n  \n"
                      "  Base b0:\n  [exit 0]\n  base then\n", built)
        self.assertEqual(built.count("its proof passes on a0"), 1)      # not of the one ak ran again, maybe with other tests
        # saved by an ak before this one: whose tests base ran is not known, nor in a run of its own what was read
        row = {**json.loads(json.dumps(self.lp.state["inherited"][0])), "handed": "follow-up"}
        self.assertIn("so this change caused it", hand_in.item_text(row))
        del row["evidence"]["base"]["tests"]
        self.assertIn("\nBase b0, as an earlier review ran it, maybe with older tests:\n[exit 0]\n", hand_in.item_text(row))
        self.assertNotIn("so this change caused it", hand_in.item_text(row))
        row["evidence"] = {"run": "true", "returncode": 1}
        self.assertIn("  $ true\n  [exit 1]\n", prompts.inherited_section([row]))
        self.assertEqual(self.review(["uphold", "api.py:2", "The task says so."], ["concede", "api.py:3", "It never read it."]), "FAIL")
        self.assertIn(f"\n  Commit {self.head}:\n  [exit 7]\n  \n  Base {self.base}:\n  [exit 7]\n", self.lp.findings)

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
            dict(run_id=earlier.name, review_pr=url + "/", verdict="FAIL", reviewed_sha="c0", review_records=rows)))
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

    def builder_disputes_flag(self):
        inherited = self.directory / "inherited.json"
        inherited.write_text(json.dumps(prompts.inherited_findings(self.lp)))
        builder = self.directory / "round-1/executor"
        builder.mkdir(parents=True)
        channel = hand_in.start(builder, self.wt, role="executor", findings=inherited)
        result = cli(self.wt, channel, "dispute", "api.py:2", "It is never read.", "--run", "grep -q 'extra = 1' api.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        roundloop.record_disputes(self.lp, builder)

    def test_upholding_a_builders_dispute_requires_the_failure_originally_proven(self):
        self.lp.state["inherited"] = [
            dict(kind="finding", path="api.py", line=2, what="flag is wrong", why="Breaks callers",
                 evidence=dict(run=self.flag_fixed, returncode=8))]
        self.builder_disputes_flag()
        self.assertEqual(self.review(["uphold", "api.py:2", "The flag is required."]), "PASS")
        note, = hand_in.Review(self.lp.state["review_records"]).notes
        self.assertIn("fails with exit 7, not the exit 8 it was proven with", note)

    def test_a_builders_dispute_is_answered_again_once_its_change_moved_on(self):
        self.attempts()
        self.builder_disputes_flag()
        again = self.interrupt_review(*(["concede", site, "It is never read."] for site in ("api.py:2", "api.py:3")))
        self.assertIn("left to you\n- api.py:2 - flag is wrong - disputed by the builder\n"
                      "- api.py:3 - flag is wrong - an earlier", self.prompt())
        self.write('mode = "branch"\nflag = "branch"\nextra = 2\n', "Merge newer main")
        with self.assertRaisesRegex(config.Error, "unanswered disputes:\napi.py:2 .*\napi.py:3 "):
            again()
        # A passing proof still gets an answer where disputed, but an uphold no longer blocks.
        self.write('mode = "branch"\nflag = "fixed"\nextra = 2\n', "Fix the flag")
        self.commands = [["uphold", "api.py:2", "The flag is required."]]
        self.assertEqual(again(), "PASS")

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
