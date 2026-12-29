"""A task reviewer's `--run` finding may cite one line of the task, checked where ak weighs it.

`ak hand-in finding ... --run COMMAND --requirement 'words'` keeps the words on the finding, one
nonblank line or nothing.  `prompts.weigh_review` marks them present only where those exact
characters stand on one line of the task the loop saved (`run_dir/task.md`, as
`task.parse_task` reads it, whatever its line endings), and unverified otherwise, for the fixer
and any dispute to challenge.  One marked present blocks though its proof fails on base too: what
the task asks for is missing there as well.  Nothing else depends on the mark.
Offline: a real repository; proofs run in a clean checkout of the reviewed commit and of base.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from agentkit import config, hand_in, prompts, run, transitions, turns, worker

TASK = ("---\nrounds: 2\n---\n# Fix the API\n\n## Goal\nKeep the mode as base has it.\n\n"
        "## Done when\n```bash\npython3 -c 'import api'\n```\n")
ASKED = "Keep the mode as base has it."
# fails on the reviewed commit and passes on base: a blocking finding at a changed line
PROOF = "python3 -c 'import api; raise SystemExit(7 if api.mode == \"branch\" else 0)'"


def finding(*cited, proof=PROOF):
    return ["finding", "api.py:1", "mode is wrong", "breaks callers", "--run", proof, *cited]


class Cited(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-claim-", dir=REPO)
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
        self.wt = self.root / "acme"
        self.wt.mkdir()
        run.git(self.wt, "init", "-qb", "main")
        run.git(self.wt, "config", "user.name", "Fixture")
        run.git(self.wt, "config", "user.email", "fixture@example.invalid")
        (self.wt / "api.py").write_text('mode = "base"\n')
        (self.wt / ".gitignore").write_text("__pycache__/\n")
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", "Existing behaviour")
        base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-qb", "ak/fix-api")
        (self.wt / "api.py").write_text('mode = "branch"\n')
        # the reviewer's checkout holds words of its own that the task never said
        (self.wt / "task.md").write_text("# Fix the API\n\nShip the mode as the branch has it.\n")
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", "Change the mode")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        self.directory = self.root / "run"
        (self.directory / "round-1").mkdir(parents=True)
        state = {"run_id": "claim-fixture", "title": "Fix the API", "state": "running",
                 "base": "main", "base_sha": base, "branch": "ak/fix-api", "rounds": 2,
                 "executor": "opus", "reviewer": "astra", "round_summaries": [],
                 "repo": str(self.wt), "worktree": str(self.wt)}
        self.lp = run.Loop(config.load(), self.directory, state, {}, lambda _: None, self.wt,
                           "# Fix the API", ["true"], "context")
        self.lp.rnd = 1

    def task(self, text, ending="\n"):
        (self.directory / "task.md").write_bytes(text.replace("\n", ending).encode())

    def weigh(self, *cited, replayed=()):
        """A real hand-in of the finding, weighed as the loop weighs a review."""
        row = hand_in.checked(finding(*cited), self.wt)
        submitted = prompts.weigh_review(self.lp, hand_in.Review([row, {"kind": "done"}]),
                                         self.head, replayed=replayed)
        return submitted, submitted.records[0]

    def test_a_passage_on_a_line_of_the_task_is_present_whatever_its_line_endings(self):
        for ending in ("\n", "\r\n"):
            self.task(TASK, ending)
            for passage in (ASKED, "the mode as base"):
                with self.subTest(ending=ending, passage=passage):
                    submitted, row = self.weigh("--requirement", passage)
                    self.assertEqual((submitted.verdict, row["kind"]), ("FAIL", "finding"))
                    self.assertEqual((row["requirement"], row["cited"]), (passage, "present"))
                    self.assertIn(f"\nTask requirement (present in the task): {passage}\n",
                                  hand_in.item_text(row))

    def test_what_the_task_asks_for_and_is_missing_blocks_though_base_lacks_it_too(self):
        self.task(TASK)
        for passage, kind in ((ASKED, "finding"), ("Rename the mode.", "follow-up")):
            self.lp.state.pop("review_records", None)
            row = {**hand_in.checked(finding("--requirement", passage, proof="exit 7"), self.wt), "path": ".gitignore"}
            submitted = prompts.weigh_review(self.lp, hand_in.Review([row, {"kind": "done"}]), self.head)
            self.assertEqual(submitted.records[0]["kind"], kind, passage)
            # upheld after a dispute, in a later round and without the citation, it blocks as it did
            self.lp.state["review_records"], again = submitted.records, {**row}
            del again["requirement"]
            submitted = prompts.weigh_review(self.lp, hand_in.Review([again]), self.head, self.head)
            self.assertEqual(submitted.records[0]["kind"], kind, passage)
        # a passage present only in ## Decided keeps its mark, without granting the blocking exception
        self.lp.state.pop("review_records", None)
        self.task(TASK.replace(ASKED, "Change the mode.\n\n## Decided\nNot wanted: add a second retry."))
        excluded = {**hand_in.checked(finding("--requirement", "add a second retry.", proof="exit 7"),
                                      self.wt), "path": ".gitignore"}
        submitted = prompts.weigh_review(self.lp, hand_in.Review([excluded, {"kind": "done"}]), self.head)
        self.assertEqual((submitted.verdict, submitted.records[0]["kind"], submitted.records[0]["cited"]),
                         ("PASS", "follow-up", "present"))
        # an independently proven regression still blocks even with an excluded citation
        regression = {**hand_in.checked(finding("--requirement", "add a second retry."), self.wt),
                      "path": ".gitignore"}
        submitted = prompts.weigh_review(self.lp, hand_in.Review([regression, {"kind": "done"}]), self.head)
        self.assertEqual((submitted.verdict, submitted.records[0]["kind"]), ("FAIL", "finding"))

    def test_words_on_no_line_of_the_task_are_flagged_and_weigh_as_none(self):
        self.task(TASK)
        uncited, plain = self.weigh()
        self.assertNotIn("Task requirement", hand_in.item_text(plain))
        for passage in ("Ship the mode as the branch has it.",   # only in the reviewer's checkout
                        ASKED.lower(), ASKED.replace(" ", "  ", 1), f"{ASKED} "):
            with self.subTest(passage=passage):
                submitted, row = self.weigh("--requirement", passage)
                self.assertEqual(row["cited"], "no line of the task holds these exact characters")
                self.assertIn("\nTask requirement (UNVERIFIED: no line of the task holds these "
                              f"exact characters; challenge it): {passage}\n", hand_in.item_text(row))
                self.assertEqual(submitted.verdict, uncited.verdict)
                self.assertEqual({key: value for key, value in row.items()
                                  if key not in ("requirement", "cited")}, plain)

    def test_an_unavailable_task_leaves_the_passage_unverified(self):
        for text in (None, "---\nnot a key\n---\n" + ASKED + "\n"):
            if text is not None:
                self.task(text)
            with self.subTest(text=text):
                submitted, row = self.weigh("--requirement", ASKED)
                self.assertEqual((submitted.verdict, row["kind"]), ("FAIL", "finding"))
                self.assertEqual(row["cited"], "ak could not read the task")
                self.assertIn("Task requirement (UNVERIFIED: ak could not read the task; "
                              "challenge it): " + ASKED, hand_in.item_text(row))

    def test_only_one_nonblank_line_beside_a_task_reviewers_run_is_accepted(self):
        ran = "touch proof-ran; exit 7"
        refused = [(finding("--requirement", text, proof=ran), "reviewer", "one nonblank line")
                   for text in ("Keep the mode\nas base has it.", "Keep the mode\r\nas base",
                                ASKED + "\n", "  ", "")]
        refused += [(args, role, "--requirement cites the task only") for args, role in (
            (finding("--requirement", ASKED, proof=ran), "reviewer-pr"),
            (finding("--requirement", ASKED, proof=ran), "reviewer-scratch"),
            (["finding", "api.py:1", "what", "why", "--quote", "branch", "--requirement", ASKED],
             "reviewer"),
            (["follow-up", "api.py:1", "what", "why", "--run", ran, "--before", "base abc",
              "--requirement", ASKED], "reviewer"),
            (["dispute", "api.py:1", "why", "--run", "true", "--requirement", ASKED], "fixer"))]
        disputed = [{"kind": "finding", "path": "api.py", "line": 1, "what": "w", "why": "w",
                     "evidence": {"run": ran, "returncode": 7, "output": ""}}]
        for args, role, words in refused:
            with self.subTest(args=args, role=role):
                with self.assertRaisesRegex(config.Error, words):
                    hand_in.checked(args, self.wt, role, findings=disputed)
                self.assertFalse((self.wt / "proof-ran").exists())
        # the citation is no part of the proof's identity: the same proof is handed in once
        row = hand_in.checked(finding("--requirement", ASKED), self.wt)
        self.assertEqual(row["requirement"], ASKED)
        with self.assertRaisesRegex(config.Error, "handed in already"):
            hand_in.checked(finding("--requirement", "the mode"), self.wt, records=[row])
        self.assertIn("--requirement", worker.PREAMBLES["reviewer"])

    def test_the_command_takes_any_line_of_text_as_a_passage_even_helps_spellings(self):
        self.task(TASK + "--help\n-h\n")
        out = self.root / "reviewer"
        out.mkdir()
        channel = hand_in.start(out, self.wt)

        def ak(*args, channel=channel):
            return subprocess.run([sys.executable, str(REPO / "bin/ak"), "hand-in", *args],
                                  cwd=self.wt, env={**os.environ, hand_in.ENV: channel,
                                                    "PYTHONUTF8": "1"},
                                  capture_output=True, timeout=60)

        # help asked anywhere but as the text of a flag its verb quotes with is help, as it
        # always was, and records nothing: as --run's command, after `--requirement` quoted as
        # one, or as the text of a flag the verb refuses
        for verb, *words in (
                ("finding", "breaks callers", "--run", "--help"),
                ("finding", "breaks callers", "--quote", "--requirement", "-h"),
                ("finding", "breaks callers", "--run", PROOF, "--before", "-h"),
                ("follow-up", "breaks callers", "--run", PROOF, "--requirement", "--help"),
                ("dispute", "--quote", "mode", "--before", "-h")):
            done = ak(verb, "api.py:1", "mode is wrong", *words)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"usage: ak hand-in {verb}".encode(), done.stdout)
            self.assertEqual(hand_in.read(channel).records, [])
        # a file's words quoted, a follow-up's lines at base too, are those words
        (self.wt / "flags.md").write_text("--help\n-h\n")
        (self.root / "quoting").mkdir()
        quoting = hand_in.start(self.root / "quoting", self.wt)
        for words in (("finding", "flags.md:1", "--quote", "--help"),
                      ("follow-up", "flags.md:2", "--quote", "-h", "--before", "-h")):
            done = ak(*words[:2], "flag is wrong", "breaks callers", *words[2:], channel=quoting)
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([(row["evidence"]["quote"], row.get("before"))
                          for row in hand_in.read(quoting).records], [("--help", None), ("-h", "-h")])
        for passage in ("--help", "-h"):
            done = ak(*finding("--requirement", passage, proof=f"{PROOF} # {passage}"))
            self.assertEqual(done.returncode, 0, done.stderr)
        # bytes that are not UTF-8 are no text a report can carry: refused, nothing recorded
        before = Path(channel).read_bytes()
        done = ak(*finding("--requirement", b"Keep the mode \x96 base"))
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn(b"UTF-8", done.stderr)
        self.assertEqual(Path(channel).read_bytes(), before)
        self.assertEqual(ak("done").returncode, 0)
        submitted = prompts.weigh_review(self.lp, hand_in.read(channel), self.head)
        self.assertEqual(submitted.verdict, "FAIL")
        self.assertEqual([(row["requirement"], row["cited"]) for row in submitted.findings],
                         [("--help", "present"), ("-h", "present")])

    def test_the_fixer_and_a_dispute_read_the_mark(self):
        self.task(TASK)
        row = hand_in.checked(finding("--requirement", "Ship the mode as the branch has it."),
                              self.wt)
        submitted = prompts.weigh_review(self.lp, hand_in.Review([row, {"kind": "done"}]),
                                         self.head)
        review_dir = self.lp.round_dir / "reviewer"
        prompts.record_findings(self.lp, review_dir, submitted)
        flagged = ("Task requirement (UNVERIFIED: no line of the task holds these exact "
                   "characters; challenge it): Ship the mode as the branch has it.")
        self.assertIn(flagged, self.lp.findings)
        # the fixer disputes the finding handed to it, and the next reviewer reads it flagged
        out = self.root / "fixer"
        out.mkdir()
        channel = hand_in.start(out, self.wt, role="fixer", findings=review_dir / hand_in.FINDINGS_FILE)
        with patch.dict(os.environ, {hand_in.ENV: channel}):
            self.assertEqual(hand_in.main(["dispute", "api.py:1", "base had it so", "--run", "true"]), 0)
        self.lp.state["dispute_files"] = [channel]
        [dispute] = prompts.review_disputes(self.lp, self.head).disputes
        self.assertIn(flagged + "\n", hand_in.item_text(dispute))
        self.assertIn("\nDispute: base had it so", hand_in.item_text(dispute))

    def test_each_replacement_is_marked_by_its_own_citation(self):
        self.task(TASK)
        _, earlier = self.weigh("--requirement", ASKED)
        now = {"run": PROOF, "commit": self.head, "returncode": 7, "output": "", "killed": False}
        replayed = [(earlier, now, True)]
        # ak's own copy of a finding still failing keeps its citation, marked afresh
        submitted = prompts.weigh_review(self.lp, hand_in.Review([{"kind": "done"}]), self.head,
                                         replayed=replayed)
        [copy] = submitted.findings
        self.assertEqual((copy["requirement"], copy["cited"]), (ASKED, "present"))
        # if the task drops that line before a later round, the replay still blocks but is UNVERIFIED
        self.task(TASK.replace(ASKED, "Keep the branch mode."))
        submitted = prompts.weigh_review(self.lp, hand_in.Review([{"kind": "done"}]), self.head,
                                         self.head, replayed=replayed)
        [copy] = submitted.findings
        self.assertEqual(copy["cited"], "no line of the task holds these exact characters")
        self.assertIn("UNVERIFIED", hand_in.item_text(copy))
        self.task(TASK)
        # the reviewer's own hand-in of that proof is the finding, with its citation or none
        for cited, expected in (((), None), (("--requirement", "base has the mode"),
                                             "no line of the task holds these exact characters")):
            with self.subTest(cited=cited):
                submitted, row = self.weigh(*cited, replayed=replayed)
                self.assertEqual(submitted.findings, [row])
                self.assertEqual(row.get("cited"), expected)
                self.assertEqual(row.get("requirement"), cited[1] if cited else None)


if __name__ == "__main__":
    unittest.main()
