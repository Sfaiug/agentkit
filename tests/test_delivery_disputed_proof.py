"""A concession leaves independent proofs at the same line to ak's replay."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import test_blocking_gate as gate
from agentkit import hand_in, prompts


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
    def test_only_a_unique_proof_can_be_inferred_from_a_site(self):
        site = {"path": "api.py", "line": 2}
        a, b = [{**site, "evidence": {"run": command}} for command in ("check a", "check b")]
        self.assertEqual(prompts.disputed_proofs([a], [site]), {hand_in.site_proof(a)})
        self.assertEqual(prompts.disputed_proofs([a, b], [site]), set())
        dispute = {**site, "finding": {**b, "what": "earlier wording"}}
        self.assertEqual(prompts.disputed_proofs([a, b], [dispute]), {hand_in.site_proof(b)})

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
        self.assertEqual(prompts.disputed_proofs(findings, [dispute]), {hand_in.site_proof(findings[0])})

        # Re-filing mode at the resolved path, or on another replacement line,
        # still only repeats an undisputed proof.
        for path, line in (("settings.py", 2), ("api.py", 3)):
            target = dict(dispute, path=path, lines=[2, 3])
            mode = dict(findings[1], kind="finding", path=path, line=line)
            self.assertEqual(list(hand_in.dispute_answers([target], [mode], findings).values()), [None])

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
            self.assertEqual(prompts.disputed_proofs(findings, disputes),
                             {hand_in.site_proof(findings[1])})

            # Additional evidence for the same selected finding still works.
            more = cli(wt, channel, "dispute", "api.py:2@2", "Also quoted", "--quote", 'flag = "branch"')
            self.assertEqual(more.returncode, 0, more.stderr)
            self.assertEqual(len(hand_in.read(channel).disputes), 2)
            self.assertEqual(prompts.disputed_proofs(findings, hand_in.read(channel).disputes),
                             {hand_in.site_proof(findings[1])})

            # Ordinary PATH:LINE works for unique sites, including paths containing "@".
            for site in ("api.py:2@1", "api.py:1", "src/@scope/api.py:1"):
                res = cli(wt, channel, "dispute", site, "Intentional", "--run", "true")
                self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(prompts.disputed_proofs(findings, hand_in.read(channel).disputes),
                             {hand_in.site_proof(row) for row in findings})

            helped = cli(wt, channel, "dispute", "-h")
            self.assertEqual(helped.returncode, 0, helped.stderr)
            self.assertIn("PATH:LINE@N", helped.stdout)

    def test_a_concession_cannot_transfer_an_earlier_uphold_after_handover(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "api.py").write_text("mode = 0; flag = 0\n")
            reports = [gate.finding("api.py:1", what, "exit 1") for what in ("wrong mode", "wrong flag")]
            earlier = [dict(hand_in.checked(args, root), line=i) for i, args in enumerate(reports, 1)]
            disputes = [dict(row, kind="dispute", finding=row, lines=[1]) for row in earlier]
            listed = root / "earlier.json"
            moved = [dict(row, line=1) for row in earlier]
            for command in ("exit 1", "exit 2"):
                listed.write_text(json.dumps(moved + disputes))
                channel = hand_in.start(root, root, findings=listed)
                mode = [*reports[0][:-1], command]
                self.assertEqual(cli(root, channel, *mode).returncode, 0)
                listed.write_text(json.dumps(moved + disputes[::-1]))
                channel = hand_in.start(root, root, previous=channel, findings=listed)
                self.assertEqual(cli(root, channel, "concede", "api.py:1", "Mode is right").returncode, 0)
                refused = cli(root, channel, "done")
                self.assertEqual(refused.returncode, 2, refused.stderr)
                self.assertIn("api.py:2 - wrong flag", refused.stderr)
                self.assertEqual(cli(root, channel, *reports[1]).returncode, 0)
                self.assertEqual(cli(root, channel, "done").returncode, 0)
                self.assertEqual(len(set(map(hand_in.site_proof, hand_in.read(channel).findings))), 2)

    def test_explicit_concession_beats_overlapping_finding_in_either_order(self):
        dispute = {"path": "api.py", "line": 2, "lines": [2, 3]}
        other = {"path": "api.py", "line": 5, "lines": [5]}
        concede = {"kind": "concede", "path": "api.py", "line": 2, "why": "flag is correct"}
        replaced = {"kind": "finding", "path": "api.py", "line": 3, "evidence": {"run": "check_mode"}}
        same_line = {"kind": "finding", "path": "api.py", "line": 2, "evidence": {"run": "check_flag"}}
        for records in ([concede, replaced], [replaced, concede], [same_line, concede]):
            self.assertEqual([*hand_in.dispute_answers([dispute], records).values()], [concede])
        self.assertEqual([*hand_in.dispute_answers([dispute], [replaced]).values()], [replaced])
        self.assertEqual([*hand_in.dispute_answers([dispute, other], [concede, replaced]).values()], [concede, None])
        # A concession carried over from a site-only header needs a unique target.
        flag, mode = [dict(dispute, finding=row) for row in (same_line, replaced)]
        self.assertEqual(list(hand_in.dispute_answers([flag], [concede]).values()), [concede])
        self.assertEqual(list(hand_in.dispute_answers([dispute, dispute], [concede]).values()), [concede])
        self.assertEqual(list(hand_in.dispute_answers([flag, mode], [concede]).values()), [None, None])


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
        self.assertEqual(self.review(CONCEDE), "PASS")
        self.assertIn("api.py:3 - flag needs fixed mode - fixed", self.prompt())

    def test_a_single_disputed_proof_is_left_to_the_reviewer(self):
        self.disputed()
        self.assertEqual(self.review(CONCEDE), "PASS")
        self.assertIn("api.py:2 - flag is wrong - disputed by the fixer", self.prompt())
        self.assertFalse((self.lp.round_dir / "replay-1.log").exists())

    def fixer(self):
        fixer = self.directory / f"round-{self.lp.rnd + 1}/executor"
        fixer.mkdir(parents=True)
        channel = hand_in.start(fixer, self.wt, role="fixer",
                                findings=self.lp.round_dir / "reviewer" / hand_in.FINDINGS_FILE)
        self.lp.state["dispute_files"] = [channel]
        return channel

    def test_selecting_the_second_finding_keeps_the_first_replayed(self):
        self.assertEqual(self.review(
            gate.finding("api.py:2", "flag is wrong", self.flag_fixed),
            gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed)), "FAIL")
        channel = self.fixer()
        chosen = cli(self.wt, channel, "dispute", "api.py:2@2", "Mode is intentional", "--run", "true")
        self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.assertEqual(self.review(CONCEDE), "FAIL")
        [blocker] = [row for row in self.lp.state["review_records"] if row["kind"] == "finding"]
        self.assertEqual(blocker["evidence"]["run"], self.flag_fixed)
        prompt = self.prompt()
        self.assertIn("api.py:2 - flag is wrong - still fails (exit 7)", prompt)
        self.assertIn("api.py:2 - flag needs fixed mode - disputed by the fixer", prompt)
        self.assertNotIn("flag is wrong - disputed", prompt)
        [conceded] = self.lp.state["disputes"]
        self.assertTrue(conceded.startswith("Conceded: api.py:2 - flag needs fixed mode"), conceded)

    def test_upholding_mode_does_not_replace_the_undisputed_flag_replay(self):
        mode = gate.finding("api.py:1", "wrong mode", self.never)
        self.assertEqual(self.review(mode, gate.finding("api.py:2", "wrong flag", self.never)), "FAIL")
        self.dispute("api.py", 1, "wrong mode", "true")
        self.write('mode = "branch"; flag = "branch"\nextra = 1\n', "Combine the settings")
        self.assertEqual(self.review(mode), "FAIL")
        self.assertEqual([row["what"] for row in prompts.earlier_findings(self.lp)], ["wrong mode", "wrong flag"])

    def test_two_replays_on_one_line_keep_separate_answers_even_with_one_command(self):
        self.assertEqual(self.review(gate.finding("api.py:1", "wrong mode", self.never),
                                     gate.finding("api.py:2", "wrong flag", self.never)), "FAIL")
        self.write('mode = "branch"; flag = "branch"\nextra = 1\n', "Combine the settings")
        self.assertEqual(self.review(), "FAIL")
        channel = self.fixer()
        self.assertEqual(cli(self.wt, channel, "dispute", "api.py:1@1", "Mode is right", "--run", "true").returncode, 0)
        refused = cli(self.wt, channel, "done")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("api.py:1 - wrong flag", refused.stderr)
        self.assertEqual(cli(self.wt, channel, "dispute", "api.py:1@2", "Flag is right", "--run", "true").returncode, 0)
        self.assertEqual(cli(self.wt, channel, "done").returncode, 0)
        self.assertEqual(self.review(["concede", "api.py:1@1", "Mode is right"],
                                     gate.finding("api.py:1", "wrong flag", self.never)), "FAIL")
        [conceded] = self.lp.state["disputes"]
        self.assertIn("wrong mode", conceded)


if __name__ == "__main__":
    unittest.main()
