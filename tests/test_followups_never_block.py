"""A follow-up predates the task; one the change caused is weighed as a finding.

A reviewer hands one in with `--before` for a defect from before the task, or without it
with a `--run` failing on the reviewed commit, where ak re-proves it. Passing on base
makes it a finding; failing there too keeps it a follow-up. The run keeps every round's
follow-ups, for the fix runs a merge starts (tests/test_followup_runs.py).
Offline: a real repository; proofs run in a clone of the reviewed commit.
"""

from contextlib import ExitStack
from itertools import chain, repeat
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from agentkit import config, hand_in, prompts, run, transitions, turns


def probe(expression):
    return f"python3 -c 'import api; raise SystemExit(0 if ({expression}) else 7)'"


def followup(site, what, command, before=None):
    row = {"kind": "follow-up", "path": site.split(":")[0], "line": int(site.split(":")[1]),
           "what": what, "why": "breaks callers",
           "evidence": {"run": command, "returncode": 7, "output": ""}}
    if before:
        row["before"] = before
    return row


class HandedIn(unittest.TestCase):
    """What `ak hand-in follow-up` accepts, judged where the reviewer runs it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-never-block-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        (self.workspace / "api.py").write_text('mode = "branch"\n')

    def check(self, *args):
        return hand_in.checked(["follow-up", "api.py:1", "mode is wrong", "breaks callers", *args],
                               self.workspace)

    def test_without_before_a_follow_up_needs_a_command_that_fails_now(self):
        row = self.check("--run", "exit 7")
        self.assertEqual(row["kind"], "follow-up")
        self.assertNotIn("before", row)
        self.assertNotIn("Before the task", hand_in.item_text(row))
        with self.assertRaisesRegex(config.Error, "--run"):
            self.check("--quote", "mode")
        with self.assertRaisesRegex(config.Error, "exited 0"):
            self.check("--run", "true")
        # with --before it is proven on base later, whatever the command does here
        row = self.check("--run", "true", "--before", "base abc123")
        self.assertEqual(row["before"], "base abc123")
        self.assertIn("Before the task: base abc123", hand_in.item_text(row))


class Weighed(unittest.TestCase):
    """How the loop weighs a follow-up: on the reviewed commit without `--before`, on base
    with it; defects this change caused block."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-never-block-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": "",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        for module, name in ((run.orch, "stop_scope"), (turns, "note_turn_meters"),
                             (transitions, "history_role_tokens"), (turns, "memory_cap_note"),
                             (run.history, "update_run")):
            self.stack.enter_context(patch.object(module, name, return_value=None))
        config.ensure_dirs()
        self.cfg = config.load()
        self.wt = self.root / "acme"
        self.wt.mkdir()
        run.git(self.wt, "init", "-qb", "main")
        run.git(self.wt, "config", "user.name", "Fixture")
        run.git(self.wt, "config", "user.email", "fixture@example.invalid")
        (self.wt / "api.py").write_text('mode = "base"\n')
        (self.wt / ".gitignore").write_text("__pycache__/\n")
        self.commit("Existing behaviour")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-qb", "ak/fix-api")
        (self.wt / "api.py").write_text('mode = "branch"\n')
        self.commit("Change the mode")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        directory = self.root / "run"
        (directory / "round-1").mkdir(parents=True)
        state = {"run_id": "never-block-fixture", "title": "Never block", "state": "running",
                 "base": "main", "base_sha": self.base, "branch": "ak/fix-api", "rounds": 3,
                 "executor": "opus", "reviewer": "astra", "round_summaries": [],
                 "repo": str(self.wt), "worktree": str(self.wt)}
        self.lp = run.Loop(self.cfg, directory, state, {}, lambda _: None, self.wt,
                           "# Fixture", ["true"], "context")
        self.lp.rnd = 1

    def commit(self, message):
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", message)

    def weigh(self, *rows):
        submitted = prompts.weigh_review(self.lp, hand_in.Review([*rows, {"kind": "done"}]), self.head)
        return submitted, submitted.records[0]

    def test_old_code_runs_its_own_product_a_check_names_and_the_check_it_has_not(self):
        (self.wt / "smoke.py").write_text('import api\nassert api.mode == "base"\n')
        (self.wt / "tool.py").write_text('print("ready")\n')
        self.commit("A check of the mode, and a tool")
        since = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "tool").mkdir()
        (self.wt / "tool/__init__.py").write_text('print("offline")\n')
        self.commit("The fix breaks the tool")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        self.lp.cmds = ["python3 smoke.py api.py", "python3 tool/__init__.py"]
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", "python3 smoke.py || exit 7"))
        self.assertEqual((submitted.verdict, row["evidence"]["base"]["returncode"]), ("FAIL", 0))
        # and the commit the last review judged runs the tool it had then
        row = {**followup("tool.py:1", "tool is off", "python3 -m tool | grep -qx ready || exit 7"), "kind": "finding"}
        review = prompts.weigh_review(self.lp, hand_in.Review([row, {"kind": "done"}]), self.head, since=since)
        self.assertEqual(review.verdict, "FAIL")

    def test_a_follow_up_caused_by_this_change_is_a_finding_and_older_defects_stay_follow_ups(self):
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode != "branch"')))
        self.assertEqual(submitted.verdict, "FAIL")
        self.assertEqual((row["kind"], row["handed"]), ("finding", "follow-up"))
        self.assertEqual(row["evidence"]["commit"], self.head)
        self.assertEqual(row["evidence"]["base"]["returncode"], 0)
        self.assertNotIn("before", row)
        self.assertEqual(submitted.followups, [])
        self.assertEqual(submitted.followup_checks, {})
        self.assertEqual(submitted.preexisting, [])
        # one failing on base too is from before the task, whatever the reviewer said
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode == "fixed"')))
        self.assertEqual(row["kind"], "follow-up")
        self.assertEqual(row["before"], f"base {self.base}: the proof fails there too")
        self.assertEqual(row["evidence"]["commit"], self.head)
        self.assertEqual(submitted.preexisting, [row])
        # one whose command passes on the reviewed commit proves nothing: a note, dropped
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode == "branch"')))
        self.assertEqual(submitted.verdict, "PASS")
        self.assertEqual((row["kind"], row["dropped"]), ("note", "the command did not fail on this commit as it was proven"))
        self.assertEqual(submitted.followups, [])
        # one from before the task is proven on base, as ever
        submitted, row = self.weigh(followup("api.py:1", "mode is wrong", probe('api.mode == "fixed"'),
                                             before=f"base {self.base}"))
        self.assertEqual(row["kind"], "follow-up")
        self.assertEqual(row["evidence"]["commit"], self.base)
        self.assertIn("Before the task", hand_in.item_text(row))
        self.assertEqual(submitted.preexisting, [row])
        # a finding at a line the change edited blocks though base fails alike, also where git reads paths literally
        row = {**followup("api.py:1", "mode is wrong", "grep -q fixed api.py || exit 7"), "kind": "finding"}
        for setting in {}, {"GIT_LITERAL_PATHSPECS": "1"}:
            with self.subTest(setting=setting), patch.dict(os.environ, setting):
                self.assertEqual(self.weigh(row)[0].verdict, "FAIL")

    def test_a_failure_of_another_cause_on_base_shows_no_older_defect(self):
        self.lp.cmds = ["python3 api.py"]       # a check naming the product leaves base its own
        actual, ran = prompts.proof_on, {}

        def proof_on(lp, command, log_path, revision=None, *args, **kw):
            if (command, revision) not in ran:      # asked again it prints the same
                ran[command, revision] = actual(lp, command, log_path, revision, *args, **kw)
            return ran[command, revision]

        for now, then, code, verdict, *own in (
                ("no price", "no price", 8, "FAIL"), ("no price", "", 7, "FAIL"), ("1", "", 7, "FAIL"),
                ("KeyError: no price", "ImportError: no price", 7, "FAIL"),
                # each word counts, wherever it stands and whatever printed it
                ("AssertionError: 0 != 100\\nFAILED (failures=1)", "AssertionError: 2 != 1\\nFAILED (failures=1)", 7, "FAIL"),
                ("  total: 0\\nexpected\\n  total: 9\\nRan all", "  total: 5\\nexpected\\n  total: 9\\nRan all", 7, "FAIL"),
                ("no out/1.csv", "no out/2.csv", 7, "FAIL"), ("waited 5s", "waited 9s", 7, "FAIL"),
                ("no mode", "no mode\\n3 passed", 7, "FAIL"),
                # but where the reviewer's run and ak's own on this commit print different words
                ("no mode in /tmp/b\\n1 failed in 0.3s", "no mode in /tmp/c\\n1 failed in 0.4s", 7, "PASS", "no mode in /tmp/a 1 failed in 0.2s"),
                ("no mode in /tmp/b\\n1 failed in 0.3s", "no rows in /tmp/c\\n1 failed in 0.4s", 7, "FAIL", "no mode in /tmp/a 1 failed in 0.2s"),
                ("no mode in /tmp/b", "no mode in /tmp/c", 7, "FAIL", "no mode"),
                ("no mode", "no  mode\\n", 7, "PASS"), ("", "", 7, "PASS")):
            with self.subTest(now=now, then=then, own=own):
                command = f"if grep -q branch api.py; then printf -- '{now}'; exit 7; fi; printf -- '{then}'; exit {code}"
                row = {**followup(".gitignore:1", "the price is off", command), "kind": "finding"}
                row["evidence"]["output"] = own[0] if own else now.replace("\\n", "\n")
                with patch.object(prompts, "proof_on", proof_on):
                    self.assertEqual(self.weigh(row)[0].verdict, verdict)

    def test_a_time_printed_the_same_by_chance_makes_no_old_fault_new(self):
        said = "AssertionError: {} != 1\nRan 1 test in 0.00{}s"
        # what each run prints, and every later one: the reviewer's own and ak's on the change, then ak's on base
        for name, change, base, verdict, asked in (
                ("base comes to the same time", ["21"], ["22", "21"], "PASS", 4),
                ("base prints two times", ["21"], ["22", "23"], "PASS", 4),
                ("the change does at last", ["21"] * 6 + ["22"], ["23"], "PASS", 12),
                ("another amount, whatever the time", ["01", "01", "02"], ["21", "22"], "FAIL", 12),
                ("the change ends otherwise then", ["01", "01", "8:22"], ["21", "22"], "FAIL", 12),
                ("base ends otherwise then", ["21"], ["22", "fixed"], "FAIL", 4),
                ("other words at once", ["21"], ["no api"], "FAIL", 2)):
            runs = {self.head: chain(change[1:], repeat(change[-1])), self.base: chain(base, repeat(base[-1]))}
            logs = set()

            def proof_on(lp, command, log_path, revision=None, *_, **_kw):
                logs.add(log_path)
                each = next(runs[revision])
                code, _, text = each.partition(":") if ":" in each else ("0" if each == "fixed" else "7", "", each)
                return {"returncode": int(code), "killed": False,
                        "output": said.format(*text) if text.isdecimal() else text}

            row = {**followup(".gitignore:1", "the amount is off", "python3 check.py"), "kind": "finding"}
            row["evidence"]["output"] = said.format(*change[0])
            with self.subTest(name), patch.object(prompts, "proof_on", proof_on):
                self.assertEqual(self.weigh(row)[0].verdict, verdict)
                self.assertEqual(len(logs), asked)      # a log of its own for each run
        # a new non-test file a check names: each old layout only words tell apart is asked again on its own
        since = self.head
        (self.wt / "table.py").write_text("import rows\n")
        self.commit("Add a file named by a check")
        self.head, self.lp.cmds = run.git(self.wt, "rev-parse", "HEAD"), ["python3 table.py"]
        two = "AssertionError: {} != 1\n0.00{}s 0.00{}s"
        for name, kind, own, with_new, verdict, weighed_kind, code, asked in (
                ("crash with the new file", "finding", ["222", "211"], ["ModuleNotFoundError"], "PASS", "follow-up", 7, 5),
                ("pass with the new file", "finding", ["222", "211"], ["fixed"], "PASS", "follow-up", 7, 5),
                ("two times on base's own files", "finding", ["222", "211"], ["511"], "PASS", "follow-up", 7, 6),
                ("old fault only with the new file", "finding", ["511"], ["222", "211"], "PASS", "follow-up", 7, 6),
                ("other fault on base, pass with the new file", "finding", ["511"], ["fixed"], "FAIL", "finding", 0, 13),
                ("follow-up, pass with the new file", "follow-up", ["222", "211"], ["fixed"], "PASS", "follow-up", 7, 5)):
            runs = {(self.head, False): repeat("211"),
                    (self.base, False): chain(own, repeat(own[-1])),
                    (self.base, True): chain(with_new, repeat(with_new[-1]))}
            logs = set()

            def proof_on(lp, command, log_path, revision=None, *_, laid=None, **_kw):
                logs.add(log_path)
                each = next(runs[revision, bool(laid)])
                return {"returncode": 0 if each == "fixed" else 7, "killed": False,
                        "output": two.format(*each) if each.isdecimal() else each}

            row = {**followup(".gitignore:1", "the amount is off", "python3 check.py"), "kind": kind}
            row["evidence"]["output"] = two.format(*"211")
            with self.subTest(name), patch.object(prompts, "proof_on", proof_on):
                submitted, weighed = self.weigh(row)
                self.assertEqual((submitted.verdict, weighed["kind"]), (verdict, weighed_kind))
                self.assertEqual(weighed["evidence"]["base"]["returncode"], code)
                self.assertEqual(len(logs), asked)
        # in a later round, a pass with the new file laid over the reviewed commit still weighs its own run
        for name, site, base_own, since_own, verdict, weighed_kind, asked in (
                ("old fault on reviewed commit", ".gitignore:1", ["211"], ["222", "211"], "PASS", "follow-up", 6),
                ("other fault on reviewed commit", ".gitignore:1", ["211"], ["511"], "FAIL", "finding", 14),
                ("missing new file on reviewed commit", ".gitignore:1", ["211"], ["ModuleNotFoundError"], "FAIL", "finding", 4),
                ("changed line outside fix delta", "api.py:1", ["222", "211"], ["222", "211"], "PASS", "follow-up", 9)):
            runs = {(self.head, False): repeat("211"),
                    (self.base, False): chain(base_own, repeat(base_own[-1])),
                    (self.base, True): repeat("fixed"),
                    (since, False): chain(since_own, repeat(since_own[-1])),
                    (since, True): repeat("fixed")}
            logs = set()

            def proof_on(lp, command, log_path, revision=None, *_, laid=None, **_kw):
                logs.add(log_path)
                each = next(runs[revision, bool(laid)])
                return {"returncode": 0 if each == "fixed" else 7, "killed": False,
                        "output": two.format(*each) if each.isdecimal() else each}

            row = {**followup(site, "the amount is off", "python3 check.py"), "kind": "finding"}
            row["evidence"]["output"] = two.format(*"211")
            with self.subTest(name), patch.object(prompts, "proof_on", proof_on):
                submitted = prompts.weigh_review(self.lp, hand_in.Review([row, {"kind": "done"}]),
                                                 self.head, since=since)
                weighed = submitted.records[0]
                self.assertEqual((submitted.verdict, weighed["kind"]), (verdict, weighed_kind))
                self.assertEqual(weighed["evidence"].get("since"), since if verdict == "FAIL" else None)
                self.assertEqual(len(logs), asked)

    def test_a_mix_of_both_versions_never_speaks_for_the_old_one(self):
        # each version fails: the old one for its mode or by a crash, the change for its rows.  Its api, which a
        # check names or which is named like a test, among the old one's files passes, as no version did
        self.lp.cmds = ["python3 api.py"]
        for api, old, printed in ("api", "", "base mode"), ("api", "import os; os.abort()", ""), ("api_spec", "", "base mode"):
            command = (f"python3 -c 'import {api} as api, rows; print(api.mode, \"mode\"); "
                       "raise SystemExit(0 if api.mode == \"branch\" and rows.shown else 7)'")
            for mode, rows, start in ("base", 1, old), ("branch", 0, ""):
                (self.wt / f"{api}.py").write_text(f'{start}\nmode = "{mode}"\n')
                (self.wt / "rows.py").write_text(f"shown = {rows}\n")
                self.commit(f"Mode {mode}")
                self.lp.state["base_sha"], self.head = self.head, run.git(self.wt, "rev-parse", "HEAD")
            with self.subTest(api=api, old=old):
                submitted, row = self.weigh(followup("rows.py:1", "no row is shown", command))
                self.assertEqual(submitted.verdict, "PASS")
                self.assertNotEqual(row["evidence"]["base"]["returncode"], 0)
                self.assertIn(printed, row["evidence"]["base"]["output"])

    def test_a_number_the_fix_changed_still_tells_an_earlier_finding_from_base(self):
        (self.wt / "rows.py").write_text("shown = 0\n")
        self.commit("Show the rows")
        since, self.head = self.head, run.git(self.wt, "rev-parse", "HEAD")
        self.lp.cmds = ["python3 rows.py"]
        command = "if grep -q branch api.py; then echo 2 rows; exit 7; fi; test -f rows.py || { echo 1 rows; exit 7; }"
        row = {**followup("api.py:1", "rows are missing", command), "kind": "finding"}
        row["evidence"].update(output="3 rows\n", commit=since)
        submitted = prompts.weigh_review(self.lp, hand_in.Review([{"kind": "done"}]), self.head, since=since,
                                         replayed=prompts.replay_findings(self.lp, [row], self.head))
        self.assertEqual(submitted.records[0]["evidence"]["base"]["returncode"], 0)

    def test_a_follow_up_the_change_caused_blocks_in_a_later_round_too(self):
        for rnd in (2, 3):
            with self.subTest(round=rnd):
                since = self.head
                (self.wt / "other.txt").write_text(f"round {rnd}\n")
                self.commit("An unrelated fix")
                self.head = run.git(self.wt, "rev-parse", "HEAD")
                self.lp.rnd = rnd
                self.lp.round_dir.mkdir()
                row = followup("api.py:1", "mode is wrong", probe('api.mode != "branch"'))
                submitted = prompts.weigh_review(
                    self.lp, hand_in.Review([row, {"kind": "done"}]), self.head, since=since)
                self.assertEqual(submitted.verdict, "FAIL")
                self.assertEqual(submitted.followups, [])
                [row] = submitted.records[:-1]
                self.assertEqual((row["kind"], row["handed"]), ("finding", "follow-up"))


if __name__ == "__main__":
    unittest.main()
