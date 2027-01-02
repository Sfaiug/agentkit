"""A builder or fixer disputes checked findings. The next review answers each one."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, hand_in, history, ledger, prompts, run, stop, transitions, turns, worker
from fixtures.hand_in import scripted, stateful

FINDING = ["finding", "api.py:1", "feature disabled", "task requires the feature",
           "--run", "grep -qx 'enabled = False' api.py"]
OTHER = ["finding", "api.py:2", "wrong answer", "breaks callers", "--run", "grep -qx 'answer = 1' api.py"]
WHY = "The feature is already enabled."
PROOF = "python3 -c " + shlex.quote(
    'import os, api; print("proof from " + os.environ.get("PROOF_ORIGIN", "loop")); assert api.enabled')


class DisputeHandIn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-dispute-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": "",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        for module, name, value in (
                (worker, "auth_ok", (True, "fixture")), (worker, "marked_pids", []),
                (worker, "kill_marked", True), (stop, "marker_pids", []),
                (run.orch, "stop_scope", None), (turns, "note_turn_meters", None),
                (transitions, "history_role_tokens", None), (turns, "memory_cap_note", None),
                (run.history, "update_run", None)):
            self.stack.enter_context(patch.object(module, name, return_value=value))
        config.ensure_dirs()
        self.cfg = config.load()
        self.wt = self.root / "acme"
        self.wt.mkdir()
        run.git(self.wt, "init", "-qb", "main")
        run.git(self.wt, "config", "user.name", "Fixture")
        run.git(self.wt, "config", "user.email", "fixture@example.invalid")
        (self.wt / "api.py").write_text("enabled = False\nanswer = 1\nuntouched = True\n")
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", "Existing behaviour")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-qb", "ak/fix-api")
        self.directory = self.root / "run"
        self.directory.mkdir()
        self.plan = self.root / "plan.json"
        self.calls = self.root / "calls.jsonl"
        adapter = self.root / "adapter"
        body = f'''import json, os, pathlib, subprocess, sys
plan = pathlib.Path({str(self.plan)!r})
rows = json.loads(plan.read_text())
row = rows.pop(0)
plan.write_text(json.dumps(rows))
workspace = pathlib.Path(sys.argv[4])
for name, content in row.get("edits", {{}}).items():
    (workspace / name).write_text(content)
results = []
for args, expected in row.get("commands", []) + [(["done"], 0)]:
    result = subprocess.run([sys.executable, {str(REPO / "bin/ak")!r}, "hand-in", *args],
                            env={{**os.environ, "PROOF_ORIGIN": "fixer"}},
                            capture_output=True, text=True)
    results.append({{"args": args, "code": result.returncode, "error": result.stderr}})
out = pathlib.Path(sys.argv[6])
with pathlib.Path({str(self.calls)!r}).open("a") as fh:
    fh.write(json.dumps({{"prompt": pathlib.Path(sys.argv[5]).read_text(), "results": results,
                         "file": os.environ["AK_HAND_IN"]}}) + "\\n")
(out / "final.md").write_text("## Summary\\nHanded in; the summary carries no dispute evidence.")
(out / "session_id").write_text("fixture-session")
'''
        adapter.write_text(f"#!{sys.executable}\n{scripted(body)}")
        adapter.chmod(0o755)
        stateful(adapter, self.root, {m["harness"] for m in self.cfg["models"].values()})
        self.stack.enter_context(patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(self.root)}))
        self.stack.enter_context(patch.object(config, "adapter", return_value=adapter))
        state = {"run_id": self.root.name, "title": "Dispute fixture", "state": "running",
                 "base": "main", "base_sha": self.base, "branch": "ak/fix-api", "rounds": 3,
                 "executor": "opus", "reviewer": "astra", "round_summaries": [],
                 "repo": str(self.wt), "worktree": str(self.wt), "findings": ""}
        self.logs = []
        self.lp = run.Loop(self.cfg, self.directory, state, {}, self.logs.append, self.wt,
                           "# Enable the feature and keep the answer correct", ["true"], "context")

    def rounds(self, evidence, review_commands=None, extra_disputes=(),
               fix_edit="enabled = True\nanswer = 1\nuntouched = True\n"):
        if review_commands is None:
            review_commands = [["concede", "api.py:1", WHY]]
        plans = [
            {"edits": {"api.py": "enabled = True\nanswer = 0\nuntouched = True\n"}},
            {"commands": [(FINDING, 0), (OTHER, 0)]},
            {"edits": {"api.py": fix_edit}, "commands": [
                (["dispute", "api.py:2", WHY, "--run", "false"], 2),
                (["dispute", "api.py:1", WHY, *evidence], 0),
                (["dispute", "api.py:3", WHY, "--run", "touch unhanded-proof"], 2)]
                + [(args, 0) for args in extra_disputes]},
            {"commands": [(args, 0) for args in review_commands]}]
        self.plan.write_text(json.dumps(plans))
        self.lp.rnd = 0
        # An upheld finding needs no further executor turn in this fixture.
        self.lp.state["rounds"] = 2
        run.rounds(self.lp)
        self.assertEqual(run.git(self.wt, "status", "--porcelain"), "")
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls), 4, self.logs)
        for index, call in enumerate(calls):
            expected = [code for _, code in plans[index].get("commands", [])] + [0]
            self.assertEqual([row["code"] for row in call["results"]], expected, call["results"])
        self.assertIn("exit 0", calls[2]["results"][0]["error"])
        refused = calls[2]["results"][2]
        self.assertIn("api.py:1", refused["error"])
        self.assertIn("api.py:2", refused["error"])
        self.assertFalse((self.wt / "unhanded-proof").exists())
        self.assertIn("wrong answer", calls[2]["prompt"])
        self.assertIn("feature disabled", calls[2]["prompt"])
        self.assertIn("feature disabled", calls[3]["prompt"])
        self.assertIn(WHY, calls[3]["prompt"])
        self.assertNotIn("## Disputes", calls[1]["prompt"])
        self.assertEqual((self.wt / "api.py").read_text(), fix_edit)
        run.write_result(self.directory, self.lp.state, ["true"], cfg=self.cfg)
        return calls, (self.directory / "result.md").read_text()

    def test_disputing_one_finding_and_fixing_another_delivers_the_loops_proof_and_concession(self):
        calls, result = self.rounds(["--run", PROOF])
        self.assertEqual([r["finding_count"] for r in self.lp.state["round_summaries"]], [2, 0])
        self.assertEqual(self.lp.state["verdict"], "PASS")
        raw = hand_in.read(calls[2]["file"])
        self.assertIn("proof from fixer", raw.disputes[0]["evidence"]["output"])
        self.assertIn("\n  proof from loop", calls[3]["prompt"])
        self.assertNotIn("\n  proof from fixer", calls[3]["prompt"])
        disputes = result.split("## Disputes\n", 1)[1]
        for text in ("api.py:1", "feature disabled", WHY, "proof from loop", "[exit 0]"):
            self.assertIn(text, disputes)
        self.assertNotIn("wrong answer", disputes)

    def test_a_quote_dispute_is_checked_and_rendered_beside_the_finding(self):
        _, result = self.rounds(["--quote", "enabled = True"])
        self.assertIn("## Disputes", result)
        self.assertIn("Dispute: " + WHY, result)
        self.assertIn("Quote:\n  enabled = True", result)

    def test_upholding_replays_the_disputed_finding(self):
        _, result = self.rounds(["--run", PROOF], [["uphold", "api.py:1", "Required"]])
        self.assertEqual([r["finding_count"] for r in self.lp.state["round_summaries"]], [2, 1])
        self.assertEqual(self.lp.state["verdict"], "FAIL")
        self.assertNotIn("## Disputes", result)

    def test_evidence_a_review_turned_down_is_refused_from_then_on(self):
        def finding(line, what="no feature", proof="grep -q False", site=None):
            return ["finding", site or f"api.py:{line}", what, "task requires it",
                    "--run", f"sed -n {line}p api.py | {proof}"]

        def each(*answer):
            return [([answer[0], f"api.py:{line}", *answer[1:]], 0) for line in (1, 2, 3)]
        disputes, upheld = each("dispute", WHY, "--run", "true"), each("uphold", "Required")
        # ak runs the first two again; the review puts the first in other words, hands the second in where a fix
        # may have moved it too, shows another fault by the same proof, and proves the third anew
        other, moved = "the setting has no name", finding(2, site="flags.py:2")
        commands = [[], [(finding(line), 0) for line in (1, 2, 3)], disputes,
                    [*upheld[:2], (finding(1, "the feature is off"), 0), (finding(2, other, site="flags.py:1"), 0),
                     (moved, 0), (["concede", "api.py:3", WHY], 0), (finding(3, proof="grep -qw False"), 0)],
                    [(args, code) for (args, _), code in zip(disputes, (2, 2, 0))]
                    + [(["dispute", "flags.py:2", WHY, "--run", "true"], 2),
                       (["dispute", "flags.py:1", WHY, "--run", "true"], 0),
                       (["dispute", "api.py:1", WHY, "--quote", "one = True"], 0),
                       (["dispute", "api.py:2", WHY, "--run", "test -s api.py"], 0),
                       (["dispute", "flags.py:2", WHY, "--run", "test -s api.py"], 0)],
                    [*upheld, *((["uphold", f"flags.py:{line}", "Required"], 0) for line in (1, 2))]]
        plans = [{"commands": turn} for turn in commands]
        plans[0]["edits"] = {"api.py": "one = True\ntwo = True\nthree = True\n"}
        plans[2]["edits"] = {"flags.py": "two = True\ntoo = True\n"}
        self.plan.write_text(json.dumps(plans))
        # as an older ak kept it, naming no finding: it refuses nothing
        self.lp.state["turned_down"] = [[finding(1)[-1], None, "true", None]]
        run.rounds(self.lp)
        calls = [json.loads(line)["results"] for line in self.calls.read_text().splitlines()]
        self.assertEqual([[row["code"] for row in call] for call in calls],
                         [[code for _, code in turn] + [0] for turn in commands], calls)
        for refused in calls[4][0], calls[4][1], calls[4][3]:
            self.assertIn("turned that very evidence down", refused["error"])

    def test_a_later_attempts_builder_disputes_what_an_earlier_review_proved(self):
        earlier = config.RUNS / "20270101-0900-earlier"
        earlier.mkdir()
        findings = [
            {"kind": "finding", "path": "api.py", "line": 1, "what": what, "why": "task requires it",
             "evidence": {"run": f"grep -qx '{line}' api.py", "commit": "c0", "returncode": 1, "output": "old proof"}}
            for what, line in (("feature disabled", "enabled = True"), ("wrong answer", "answer = 2"))]
        (earlier / "run.json").write_text(json.dumps(
            dict(run_id=earlier.name, change=earlier.name, verdict="FAIL", reviewed_sha="c0", review_records=findings)))
        self.lp.state.update(rounds=1, change=earlier.name)
        proof = 'grep -q False api.py && echo "proof from ${PROOF_ORIGIN:-loop}"'
        plans = [
            {"edits": {"api.py": "enabled = False\nanswer = 2\nuntouched = True\n"}, "commands": [
                (["dispute", "api.py:2", WHY, "--run", "touch unhanded-proof"], 2),
                (["dispute", "api.py:1@1", WHY, "--run", "false"], 2),
                (["dispute", "api.py:1@1", "Disabled by default", "--quote", "enabled = False"], 0),
                (["dispute", "api.py:1@1", "The task dropped it", "--run", proof], 0)]},
            {"commands": [(["concede", "api.py:1", "The task dropped it."], 0)]}]
        self.plan.write_text(json.dumps(plans))
        run.rounds(self.lp)
        builder, reviewer = map(json.loads, self.calls.read_text().splitlines())
        for call, plan in zip((builder, reviewer), plans):
            self.assertEqual([row["code"] for row in call["results"]], [code for _, code in plan["commands"]] + [0])
        self.assertEqual(len(hand_in.read(builder["file"]).disputes), 2)
        self.assertFalse((self.wt / "unhanded-proof").exists())
        self.assertIn('ak hand-in dispute PATH:LINE "WHY IT IS WRONG"', builder["prompt"])
        self.assertIn("api.py:1@1 - feature disabled", builder["prompt"])
        self.assertIn("api.py:1@2 - wrong answer", builder["prompt"])
        # Asked once for both proofs, with only this commit's output.
        self.assertEqual(reviewer["prompt"].count("- api.py:1 - feature disabled - disputed by the builder"), 1)
        self.assertIn("Dispute: Disabled by default\n  Quote:\n  enabled = False", reviewer["prompt"])
        self.assertIn("Dispute: The task dropped it", reviewer["prompt"])
        self.assertIn("\n  proof from loop", reviewer["prompt"])
        self.assertNotIn("old proof", reviewer["prompt"])
        self.assertEqual(self.lp.state["verdict"], "PASS")

    def test_conceding_a_dispute_survives_a_blocking_finding_on_a_replaced_line(self):
        fix_edit = "enabled = True  # kept\nanswer = 1\nbroken = True\nuntouched = True\n"
        concede = ["concede", "api.py:1", WHY]
        new_finding = ["finding", "api.py:3", "broken flag added", "breaks callers",
                       "--run", "! grep -qx 'broken = True' api.py"]
        for index, commands in enumerate(((concede, new_finding), (new_finding, concede))):
            if index:
                self.setUp()
            with self.subTest(order=[cmd[0] for cmd in commands]):
                with patch.object(run.history, "record_review",
                                  wraps=run.history.record_review) as record_review:
                    calls, result = self.rounds(["--run", PROOF], list(commands), fix_edit=fix_edit)
                finding = hand_in.read(calls[2]["file"]).disputes[0]["finding"]
                self.assertEqual(hand_in.read(calls[3]["file"]).handed_disputes,
                                 [{"kind": "dispute", "path": "api.py", "line": 1,
                                   "what": finding["what"], "finding": finding}])
                self.assertEqual([r["finding_count"] for r in self.lp.state["round_summaries"]], [2, 1])
                self.assertEqual(self.lp.state["verdict"], "FAIL")
                self.assertIn("## Reviewer findings", result)
                self.assertIn("api.py:3 - broken flag added", result)
                disputes = result.split("## Disputes\n", 1)[1]
                for text in ("Conceded: api.py:1 - feature disabled", WHY, "Conceded: " + WHY):
                    self.assertIn(text, disputes)
                records = record_review.call_args.kwargs["records"]
                [dispute_row] = [row for row in records if row["kind"] == "dispute"]
                self.assertEqual((dispute_row["path"], dispute_row["line"], dispute_row["outcome"],
                                  dispute_row["conceded"]), ("api.py", 1, "conceded", WHY))
                self.assertTrue(any(row["kind"] == "finding" and row["line"] == 3
                                    and row["what"] == "broken flag added" for row in records))

    def test_rehanding_a_finding_cannot_bypass_the_loops_proof_weighing(self):
        command = 'if test "$PROOF_ORIGIN" = fixer; then exit 7; fi; echo "no defect in loop proof"'
        finding = [*FINDING[:4], "--run", command]
        _, result = self.rounds(["--run", PROOF], [finding, ["concede", "api.py:1", WHY]])
        self.assertEqual(self.lp.state["verdict"], "PASS")
        self.assertIn("Conceded: " + WHY, result)
        self.assertIn("no defect in loop proof", self.lp.state["notes"][0])

    def test_every_dispute_reaches_the_next_review_and_the_conceded_list(self):
        why = "The quoted assignment also proves it is enabled."
        calls, result = self.rounds(["--run", PROOF], extra_disputes=[
            ["dispute", "api.py:1", why, "--quote", "enabled = True"]])
        self.assertEqual(len(hand_in.read(calls[2]["file"]).disputes), 2)
        for text in (WHY, why, "proof from loop", "Quote:\n  enabled = True"):
            self.assertIn(text, calls[3]["prompt"])
            self.assertIn(text, result)

    def test_two_disputes_of_one_finding_keep_each_proof_and_count_once_in_the_ledger(self):
        finding = hand_in.checked(
            ["finding", "api.py:1", "wrong default", "the fixture requires it", "--run", "false"], self.wt)
        listed = self.directory / "listed.json"
        listed.write_text(json.dumps([finding]))
        turn_dir = self.directory / "two-disputes"
        turn_dir.mkdir()
        turn = hand_in.start(turn_dir, self.wt, role="fixer", findings=listed)
        cmd = "grep -qx 'enabled = False' api.py"
        self.assertEqual(self.cli(turn, "dispute", "api.py:1", "first reason", "--run", cmd).returncode, 0)
        api = self.wt / "api.py"
        api.rename(self.wt / "implementation.py")
        api.symlink_to("implementation.py")
        self.assertEqual(
            self.cli(turn, "dispute", "api.py:1", "second reason", "--quote", "enabled = False").returncode, 0)
        disputes = prompts.dispute_rows(SimpleNamespace(state={"dispute_files": [turn]}))
        now = time.time()
        history._write(lambda db: db.execute(
            "INSERT INTO runs (run_id, repo, kind, final_state, finished_at, changed_lines) "
            "VALUES (?, ?, ?, ?, ?, ?)", ("fix-api", "acme", "task", "pass", now - 1, 1)))
        options = dict(harness="codex", model="crux-2", effort="medium", followup=0, note=0)
        # A different finding with the same site and command counts separately.
        other = dict(finding, why="another reason")
        history.record_review("fix-api", "round-1", blocking=2, round=1, verdict="FAIL",
                              records=[finding, other], **options)
        history.record_review("fix-api", "round-2", blocking=0, round=2, verdict="FAIL",
                              records=[*(dict(row, outcome="conceded", conceded="agreed") for row in disputes),
                                       dict(disputes[0], finding=other, outcome="upheld")], **options)
        saved = [row for row in history.run_findings("fix-api") if row["review_id"] == "round-2"]
        self.assertEqual([(row["proof"], row["outcome"]) for row in saved],
                         [(cmd, "conceded"), ("enabled = False", None), (cmd, "upheld")])
        team, = ledger.counted(until=now)["teams"]
        self.assertEqual({key: team[key] for key in ("issues", "findings", "false_alarms")},
                         {"issues": 2, "findings": 2, "false_alarms": 1})
        # Mixed outcomes for one finding in either row order count as upheld, no false alarm.
        for run_id, pair in (("fix-api-a", ("conceded", "upheld")),
                             ("fix-api-b", ("upheld", "conceded"))):
            history._write(lambda db, rid=run_id: db.execute(
                "INSERT INTO runs (run_id, repo, kind, final_state, finished_at, changed_lines) "
                "VALUES (?, ?, ?, ?, ?, ?)", (rid, "acme", "task", "fail", now - 1, None)))
            history.record_review(
                run_id, "round-2", blocking=1, round=2, verdict="FAIL",
                records=[finding, *(dict(row, outcome=outcome)
                                    for row, outcome in zip(disputes, pair))], **options)
            self.assertEqual([row["outcome"] for row in history.run_findings(run_id)],
                             [None, *(kept if kept == "upheld" else None for kept in pair)])
        counts = history._reviews_read()[2]
        self.assertEqual(counts["fix-api"], (2, 1))
        self.assertEqual(counts["fix-api-a"], (1, 0))
        self.assertEqual(counts["fix-api-b"], (1, 0))

    def cli(self, file, *args):
        return subprocess.run([sys.executable, str(REPO / "bin/ak"), "hand-in", *args],
                              cwd=self.wt, env={**os.environ, hand_in.ENV: str(file)},
                              capture_output=True, text=True, timeout=30)

    def turn(self, role, out=None):
        file = Path(hand_in.start(out or self.directory, self.wt, role=role))
        header = json.loads(file.read_text())
        header["findings"] = [{"kind": "finding", "path": "api.py", "line": 1,
                               "what": "feature disabled", "why": "task requires it",
                               "evidence": {"quote": "enabled = False"}}]
        file.write_text(json.dumps(header) + "\n")
        return file

    def test_a_host_ended_fixer_keeps_its_disputes_and_handed_findings(self):
        self.lp.rnd = 2
        out = self.lp.dir("executor")
        out.mkdir(parents=True)
        file = self.turn("fixer", out)
        dispute = ["dispute", "api.py:1", "The disabled default is correct.", "--quote", "enabled = False"]
        result = self.cli(file, *dispute)
        self.assertEqual(result.returncode, 0, result.stderr)
        (out / "session_id").write_text("fixture-session")
        self.plan.write_text(json.dumps([{"commands": [(dispute, 0)]}]))
        run.execute(self.lp, "fixer", "Continue the fixes.", "executor")
        call = json.loads(self.calls.read_text())
        self.assertEqual([row["code"] for row in call["results"]], [0, 0], call["results"])
        submitted = hand_in.read(call["file"])
        self.assertTrue(submitted.done)
        self.assertEqual(len(submitted.disputes), 2)
        self.assertEqual(submitted.handed_findings, hand_in.read(file).handed_findings)

    def test_review_and_scratch_executor_turns_refuse_disputes_before_running_the_proof(self):
        for role in ("reviewer", "reviewer-pr", "reviewer-scratch", "executor-scratch"):
            with self.subTest(role=role):
                file = self.turn(role)
                before = file.read_bytes()
                result = self.cli(file, "dispute", "api.py:1", WHY, "--run", "touch wrong-role-proof")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("only for fixer", result.stderr)
                self.assertEqual(file.read_bytes(), before)
                self.assertFalse((self.wt / "wrong-role-proof").exists())

    def test_bad_quotes_and_missing_evidence_leave_no_dispute(self):
        for role in ("fixer", "fixer-scratch"):
            file = self.turn(role)
            for evidence, error in ((["--quote", "absent"], "quote"), ([], "evidence"),
                                    (["--run", " "], "evidence"), (["--run", "exit 7"], "exit 0")):
                with self.subTest(role=role, evidence=evidence):
                    before = file.read_bytes()
                    result = self.cli(file, "dispute", "api.py:1", WHY, *evidence)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(error, result.stderr)
                    self.assertEqual(file.read_bytes(), before)

    def test_every_dispute_needs_its_own_answer_even_after_resuming(self):
        file = self.turn("reviewer")
        header = json.loads(file.read_text())
        first, = header["findings"]
        second = {**first, "what": "wrong default"}
        header["disputes"] = [{"kind": "dispute", "path": "api.py", "line": 1,
                               "what": row["what"], "finding": row} for row in (first, second)]
        hand_in.write(file, [header])
        for command in (["finding", "api.py:1", "x", "y", "--run", "false"],
                        ["follow-up", "api.py:1", "x", "y", "--run", "exit 7"]):
            self.assertEqual(self.cli(file, *command).returncode, 0)
        for verb in ("done", "uphold", "concede"):
            refused = self.cli(file, verb, *([] if verb == "done" else ["api.py:1", WHY]))
            self.assertEqual(refused.returncode, 2, refused.stderr)
            for text in ("api.py:1@1 - feature disabled", "api.py:1@2 - wrong default"):
                self.assertIn(text, refused.stderr)
        self.assertEqual(self.cli(file, "uphold", "api.py:1@3", WHY).returncode, 2)
        self.assertEqual(self.cli(file, "concede", "api.py:1@1", WHY).returncode, 0)
        resumed = self.root / "resumed"
        resumed.mkdir()
        file = Path(hand_in.start(resumed, self.wt, previous=file))
        refused = self.cli(file, "done")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("api.py:1@2 - wrong default", refused.stderr)
        self.assertNotIn("api.py:1@1", refused.stderr)
        self.assertEqual(self.cli(file, "uphold", "api.py:1@2", "Required").returncode, 0)
        self.assertEqual(self.cli(file, "done").returncode, 0)
        self.assertEqual([row["finding"] for row in hand_in.read(file).records if "finding" in row],
                         [first, second])

    def test_answers_are_only_for_a_reviewer_handed_that_dispute(self):
        for role in ("executor", "fixer", "reviewer", "reviewer-pr", "reviewer-scratch"):
            file = self.turn(role)
            before = file.read_bytes()
            for verb in ("uphold", "concede"):
                refused = self.cli(file, verb, "api.py:1", WHY)
                self.assertEqual(refused.returncode, 2, refused.stderr)
                self.assertEqual(file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
