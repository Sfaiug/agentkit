"""A suite taking ten minutes of all processors takes no more test files.

Real commits in a throwaway repository. The loop has eight processors and a time record,
the worker only the checks passed to its turn.
"""

import json
import os
from pathlib import Path
import resource
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_lander as lander
import test_prose_only_shrinks as fixture
from agentkit import (alike_tests, config, gitcall, hand_in, host, land, prompts, record, roundloop, run,
                      suite_times, transitions, turns)

CART = "tests/test_cart.py"
LOGIN = "tests/test_login.py"
RECEIPT = "tests/test_receipt.py"
NEW = "tests/test_cart_rounding.py"
CASES = "def test_rounding(): assert cart_total(receipt_lines) == rounded_cents\n"


class ASuiteAtItsCeiling(unittest.TestCase):
    git, commit = (vars(fixture.ProseOnlyShrinks)[name] for name in ("git", "commit"))

    def setUp(self):
        fixture.ProseOnlyShrinks.setUp(self)
        self.root = self.repo / ".git" / "ak"
        self.root.mkdir()
        for patcher in (patch.object(host, "cpu_count", return_value=8),
                        patch.dict(os.environ, {"AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
                                                "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}),
                        *(patch.object(config, name, self.root / name.lower()) for name in (
                            "HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"))):
            self.enterContext(patcher)
        self.base = self.commit({
            CART: "def test_cart(): assert cart_total([]) == 0\n",
            RECEIPT: "def test_receipt(): assert receipt_lines and rounded_cents\n",
            LOGIN: "def test_login(): assert session\n",
            "web/login.spec.js": CASES,
            "tests/helper.py": CASES})
        self.times = {CART: 4800}
        self.enterContext(patch.object(suite_times, "handed", side_effect=lambda _: json.dumps(self.times)))

    def rules(self, base=None, **state):
        """What a round says of the checked-out branch, its run's record holding `state`."""
        return roundloop.rules_check(SimpleNamespace(wt=self.repo, base_sha=base or self.base,
                                                     scratch=False, state=state))

    def check(self, base, files):
        """`rules` of a branch from `base` that writes `files` (None deletes one)."""
        self.git("checkout", "-q", "-B", "fix-api", base)
        self.commit(files)
        return self.rules(base)

    def turn(self, base, **held):
        """A builder's turn on a machine without the times, holding what the loop hands it."""
        state = {"base": "main", "base_sha": base, "executor": "opus", "reviewer": "astra",
                 "rounds": 2, "round_summaries": [], **held}
        lp = roundloop.Loop(config.load(), self.root, state, {}, lambda _: None, self.repo, "", [], "")
        with (patch.object(lp, "save"), patch.object(lp, "step"),
              patch.object(transitions, "history_role_tokens"),
              patch.object(turns, "call_retrying", side_effect=InterruptedError) as turn,
              self.assertRaises(InterruptedError)):
            roundloop.execute(lp, "executor", "Fix acme.", "executor")
        self.times.clear()
        return self.root / hand_in.FILE, [{"kind": "turn", "workspace": str(self.repo), "role": "executor",
                                           "checks": turn.call_args.kwargs["checks"]}]

    def test_batched_test_bodies_still_score_against_the_entire_suite(self):
        self.commit({"shop.py": "cart_total(receipt_lines)\n"})
        names = [CART, "./" + CART + "::part", LOGIN, RECEIPT]
        args = self.repo, self.base, names, {"shop.py"}, set()
        whole = alike_tests.scores(*args)
        self.assertEqual(list(whole), [CART, names[1], RECEIPT])
        self.assertEqual(whole[CART], whole[names[1]])
        run, sizes = alike_tests._run, []

        def read(wt, cmd, *args, data=None, **kw):
            if cmd == "cat-file":
                sizes.append(data.count(b"\0"))
                if len(sizes) == 4:
                    return None
            return run(wt, cmd, *args, data=data, **kw)

        with patch.object(alike_tests, "_BATCH", 2), patch.object(alike_tests, "_run", read):
            self.assertEqual(alike_tests.scores(*args), whole)
            self.assertEqual(sizes, [2, 1])
            self.assertEqual(alike_tests.scores(*args), {})     # the second batch failed

    def test_batched_bodies_need_no_whole_python_buffer(self):
        args = self.repo, self.base, [CART, "missing", LOGIN]
        bodies = {p: (self.repo / p).read_bytes() for p in (CART, LOGIN)}
        expected = {p: set(alike_tests.WORD.findall(body)) for p, body in bodies.items()}
        run = gitcall.run_capped

        def create(name):
            return os.open(self.root / "batch", os.O_CREAT | os.O_TRUNC | os.O_RDWR, 0o600)

        def batch(*args, **kw):
            proc = run(*args, **kw)
            self.assertIsNone(proc.stdout)
            out = kw["stdout"]
            out.read = Mock(wraps=out.read)
            if fail:
                proc.returncode = 1
            return proc

        unlimited = (resource.RLIM_INFINITY,) * 2
        limit = self.enterContext(patch.object(resource, "getrlimit", return_value=unlimited))
        memfd = self.enterContext(patch.object(os, "memfd_create", side_effect=create, create=True))
        with patch.object(gitcall, "run_capped", side_effect=batch) as git:
            fail = False
            self.assertEqual(alike_tests._file_words(*args), expected)
            memfd.assert_called_once()
            out = git.call_args.kwargs["stdout"]
            self.assertTrue(out.closed)
            self.assertEqual(out.read.call_args_list,
                             [call(len(bodies[CART])), call(1), call(len(bodies[LOGIN])), call(1)])
            with self.assertRaises(OSError):
                alike_tests._file_words(*args, observe=Mock(side_effect=OSError))
            self.assertTrue(git.call_args.kwargs["stdout"].closed)
            fail = True
            observe = Mock()
            self.assertIsNone(alike_tests._file_words(*args, observe=observe))
            observe.assert_not_called()
        memfd.side_effect = OSError
        self.assertEqual(alike_tests._file_words(*args), expected)
        limit.return_value = (1, 1)
        memfd.reset_mock()
        self.assertEqual(alike_tests._file_words(*args), expected)
        memfd.assert_not_called()

    def test_truncated_batch_bodies_are_no_answer(self):
        for data in (b"id blob 3", b"id blob 3\nabc", b"id blob 3\nabc!", b"id blob 99999999999999999999\nx\n"):
            with patch.object(alike_tests, "_run", return_value=data):
                self.assertIsNone(alike_tests._file_words(self.repo, self.base, [CART]))

    def test_nearest_limits_existing_and_new_batches_and_keeps_only_possible_matches(self):
        helper = "tests/helper.py"
        existing = [RECEIPT, LOGIN, CART, helper]
        base = self.commit({CART: "def test_cart(): assert cart_total(items)\n"})
        added = {NEW: "cart_total", "lines.py": "test_receipt", "both.py": "test_cart receipt_lines rounded_cents"}
        head = self.commit(added)
        read, kept = alike_tests._file_words, {}

        def batch(wt, rev, paths, **kw):
            found = read(wt, rev, paths, **kw)
            if rev == base:
                kept.update(found)
            return found

        with (patch.object(alike_tests, "_BATCH", 2), patch.object(alike_tests, "_file_words", batch),
              patch.object(alike_tests, "_run", wraps=alike_tests._run) as git):
            closest = list(alike_tests.nearest(self.repo, base, head, existing, list(added)))
        # Without LOGIN in the corpus, test_cart outweighs the two shared words in both.py.
        self.assertEqual(closest, [(NEW, [CART, helper]), ("lines.py", [RECEIPT]),
                                   ("both.py", [helper, RECEIPT])])
        sizes = [call.kwargs["data"].count(b"\0") for call in git.call_args_list if call.args[1] == "cat-file"]
        self.assertEqual(max(sizes), 2)
        self.assertEqual({p: (n, set(words)) for p, (n, words) in kept.items()}, {
            LOGIN: (4, set()), CART: (5, {b"cart_total", b"test_cart"}),
            RECEIPT: (6, {b"receipt_lines", b"rounded_cents", b"test_receipt"}),
            helper: (6, {b"cart_total", b"receipt_lines", b"rounded_cents"})})

    def test_nearest_discards_partial_results_when_either_read_fails(self):
        added = [NEW, "lines.py"]
        head = self.commit({NEW: "cart_total", "lines.py": "receipt_lines"})
        read = alike_tests._file_words

        def batch(wt, base, paths, **kw):
            if base == failed and kw.get("subsequent"):
                return None
            return read(wt, base, paths, **kw)

        with patch.object(alike_tests, "_BATCH", 1), patch.object(alike_tests, "_file_words", batch):
            for failed in (head, self.base):
                closest = alike_tests.nearest(self.repo, self.base, head, [CART, RECEIPT], added)
                self.assertEqual(list(closest), [(NEW, []), ("lines.py", [])])

    def test_a_short_last_batch_also_reads_the_listed_blobs(self):
        self.commit({"shop.py": "cart_total(receipt_lines)\n"})
        names = [CART, LOGIN, "tests/helper.py", RECEIPT, "tests/gone.py"]
        args = self.repo, self.base, names, {"shop.py"}, set()
        expected = alike_tests.scores(*args)
        read, requests = alike_tests._run, []

        def capture(wt, cmd, *args, data=None, **kw):
            if cmd == "cat-file":
                requests.append(data.split(b"\0")[:-1])
            return read(wt, cmd, *args, data=data, **kw)

        with patch.object(alike_tests, "_BATCH", 3), patch.object(alike_tests, "_run", capture):
            self.assertEqual(alike_tests.scores(*args), expected)
        blob = self.git("rev-parse", f"{self.base}:{RECEIPT}").encode()
        self.assertEqual(requests[-1], [blob, f"{self.base}:tests/gone.py".encode()])

    def test_scoring_keeps_only_the_length_and_matches_of_each_file(self):
        self.commit({"shop.py": "cart_total(receipt_lines)\n"})
        read, kept = alike_tests._file_words, {}

        def batch(*args, **kwargs):
            found = read(*args, **kwargs)
            kept.update(found)
            return found

        with patch.object(alike_tests, "_file_words", batch):
            scores = alike_tests.scores(self.repo, self.base, [CART, LOGIN, RECEIPT], {"shop.py"}, set())
        self.assertEqual(list(scores), [CART, RECEIPT])
        self.assertEqual(kept, {CART: (4, (b"cart_total",)), LOGIN: (4, ()),
                                RECEIPT: (6, (b"receipt_lines",))})

    def test_a_batch_reads_the_listed_blobs_and_keeps_paths_for_missing_tests(self):
        from agentkit import alike_tests

        paths = [LOGIN, "tests/not here.py", CART]
        read, requests = alike_tests._run, []
        refuse = False

        def run_git(wt, cmd, *args, data=None, **kw):
            if cmd == "cat-file":
                requests.append(data.split(b"\0")[:-1])
            elif refuse:
                return None
            return read(wt, cmd, *args, data=data, **kw)

        def words():
            return alike_tests._file_words(self.repo, self.base, paths)

        expected = words()
        with patch.object(alike_tests, "_BATCH", len(paths)), patch.object(alike_tests, "_run", run_git):
            self.assertEqual(words(), expected)
            refuse = True
            self.assertEqual(words(), expected)
        by_name = [f"{self.base}:{p}".encode() for p in paths]
        first, last = (run.git(self.repo, "rev-parse", f"{self.base}:{p}").encode() for p in (LOGIN, CART))
        self.assertEqual(requests, [[first, by_name[1], last], by_name])

    def test_only_test_files_on_the_base_count_whole_or_in_parts(self):
        self.times.clear()
        self.assertEqual(self.check(self.base, {NEW: CASES}), "")
        self.times.update({CART: 2100, "./" + CART + "::old": 50, "./web/login.spec.js": 900, LOGIN + "::a": 700,
                           LOGIN + "::b": 1099.9, NEW: 5000, "tests/helper.py": 5000,
                           "test_gone.py": 5000})
        change = {NEW: CASES, "web/login.spec.js": None, "more_test.py": CASES}
        self.assertEqual(self.check(self.base, change), "")
        self.times[LOGIN + "::b"] = 1100
        self.assertTrue(suite_times.at_ceiling(self.repo, self.base))
        self.assertIn("adds 2 and takes out 1", self.rules())
        with patch.object(host, "cpu_count", return_value=9):
            self.assertEqual(self.rules(), "")

    def test_parts_that_add_up_to_the_ceiling_are_at_it(self):
        self.times.clear()    # added one by one, floats come out just below
        self.times.update({f"{CART}::{part}": 472.2 for part in range(8)}, **{CART + "::last": 1022.4})
        self.assertTrue(suite_times.at_ceiling(self.repo, self.base))

    def test_hand_in_away_refuses_until_the_cases_join_an_existing_file(self):
        channel, rows = self.turn(self.base)
        (self.repo / NEW).write_text(CASES)
        with self.assertRaises(config.Error) as refused:
            hand_in.check_workspace(channel, rows)
        said = str(refused.exception)
        for part in ("adds 1 and takes out 0", f"{NEW} into ", CART, RECEIPT):
            self.assertIn(part, said)
        for other in (LOGIN, "web/login.spec.js", "tests/helper.py"):
            self.assertNotIn(other, said)
        with (self.repo / CART).open("a") as cart:
            cart.write(CASES)
        (self.repo / NEW).unlink()
        hand_in.check_workspace(channel, rows)

    def test_a_file_taken_out_makes_room_and_a_move_is_one_of_each(self):
        move = {LOGIN: None, "auth/test_login.py": (self.repo / LOGIN).read_text()}
        self.assertEqual(self.check(self.base, move), "")
        self.assertEqual(self.check(self.base, {LOGIN: None, NEW: CASES}), "")
        self.assertEqual(self.check(self.base, {"tests/util.py": CASES, "cart.py": CASES}), "")
        note = self.check(self.base, {**move, NEW: CASES})
        self.assertIn("adds 2 and takes out 1", note)
        self.assertNotIn(LOGIN, note)
        self.assertTrue(prompts.LOOP_NOTE.match(note))

    def test_only_a_suffix_with_somewhere_to_put_the_cases_is_counted(self):
        other = {"cart_test.go": CASES, "receipt_test.go": CASES}
        self.assertEqual(self.check(self.base, other), "")
        note = self.check(self.base, {**other, NEW: "", "web/cart.test.js": "xyz"})
        self.assertIn("adds 2 and takes out 0", note)
        self.assertIn(f"{NEW} into {CART}", note)
        self.assertIn("web/cart.test.js into web/login.spec.js", note)
        self.assertNotIn("cart_test.go", note)

    def test_a_test_named_as_java_or_swift_do_is_one(self):
        base = self.commit({"CartTest.java": CASES, "CartTests.swift": CASES})
        note = self.check(base, {"SumTest.java": CASES, "SumTests.swift": CASES, "Latest.java": CASES,
                                 "web/LabTests.js": CASES})
        self.assertIn("adds 2 and takes out 0", note)

    def test_a_file_whose_name_holds_a_newline_is_compared_too(self):
        name = "tests/test_two\nlines.py"
        self.assertIn(f"{name!r} into {LOGIN}", self.check(self.base, {name: (self.repo / LOGIN).read_text()}))

    def test_splitting_the_only_file_of_its_kind_still_grows_the_suite(self):
        note = self.check(self.base, {"web/login.spec.js": None, "a.test.js": CASES, "b.test.js": CASES})
        for path in ("a.test.js", "b.test.js"):
            self.assertIn(f"{path} into web/login.spec.js from the base", note)

    def test_a_branch_behind_its_base_is_counted_as_it_would_merge(self):
        shared = {"tests/test_shared.py": CASES}
        base = self.commit({LOGIN: None, **shared})
        self.check(self.base, {LOGIN: None, NEW: CASES})
        note = self.rules(base)
        self.assertIn("adds 1 and takes out 0", note)
        self.assertNotIn("tests/test_shared.py", note)    # not in this checkout to put a case into
        self.check(self.base, shared)
        self.assertEqual(self.rules(base), "")

    def test_an_automatic_revert_restores_a_folded_file_and_adds_no_other(self):
        for release, grows in (({RECEIPT: None}, True), ({RECEIPT: None, "tests/test_till.py": CASES}, False)):
            with self.subTest(release):
                self.times[CART] = 4800
                self.git("checkout", "-q", "-B", "fix-api", self.base)
                broken = self.commit(release)
                self.git("revert", "--no-edit", broken)
                self.assertEqual(bool(self.rules(broken, repair={"target": "main"})), grows)    # no revert
                repair = {"target": "main", "revert": broken}
                self.assertEqual(self.rules(broken, repair=repair), "")
                channel, rows = self.turn(broken, repair=repair)
                hand_in.check_workspace(channel, rows)
                (self.repo / NEW).write_text(CASES)
                with self.assertRaises(config.Error) as refused:
                    hand_in.check_workspace(channel, rows)
                self.assertIn(f"{NEW} into {CART}", str(refused.exception))
                self.assertNotIn(f"{RECEIPT} into", str(refused.exception))
                (self.repo / NEW).unlink()

    def test_a_saved_gate_is_run_again_once_its_log_says_another_answer(self):
        note = self.check(self.base, {NEW: CASES})
        lp = SimpleNamespace(wt=self.repo, base_sha=self.base, scratch=False, state={"step": "reviewer"},
                             run_dir=self.root, round_dir=self.root, every=["true"])
        passed = f"Commit: {self.git('rev-parse', 'HEAD')}\nTree: {self.base}\n\n$ true\n[exit 0]"
        failed, outside = passed.replace("exit 0", "exit 1"), f"{passed}\n\noutside files: {NEW}"
        for seconds, files, log, ok in ((4800, [], passed, None), (4800, [], f"{passed}\n\n{note}", False),
                                        (4800, [CART], f"{outside}\n\n{note}", False),
                                        (4700, [], passed, True), (4700, [], f"{passed}\n\n{note}", None),
                                        (4700, [], failed, False), (4700, [], f"{failed}\n\n{note}", None),
                                        (4700, [CART], outside, False),
                                        (4700, [CART], f"{outside}\n\n{note}", None)):
            self.times[CART], lp.files = seconds, files
            (self.root / "donewhen.log").write_text(log)
            self.assertEqual(roundloop.settled_gate(lp), None if ok is None else (ok, log), (seconds, log))

    def test_a_change_from_outside_ak_is_refused_nothing(self):
        self.check(self.base, {NEW: CASES})
        for state, refused in (({}, True), ({"review_pr": "acme/1", "own_pr": True}, True),
                               ({"review_pr": "acme/1", "own_pr": False}, False)):
            self.assertEqual(bool(self.rules(**state)), refused, state)

    def test_a_change_a_review_passed_is_asked_nothing_more(self):
        self.check(self.base, {NEW: CASES})
        passed = {"verdict": "PASS", "done_when": True, "head_sha": self.base}
        for state in ({"round_summaries": [passed]}, {"review": {"no_review": True, **passed}},
                      {"review_pending": {"passed_head_sha": self.base}},
                      {"review_pr": "acme/1", "own_pr": True, "landing_fix": True}):
            self.assertEqual(self.rules(**state), "", state)
        self.assertNotEqual(self.rules(round_summaries=[{**passed, "verdict": "FAIL"}]), "")

    def test_a_review_that_passed_on_any_run_of_the_change_counts(self):
        self.check(self.base, {NEW: CASES})
        url = "https://github.com/acme/widget/pull/1"
        first = config.RUNS / "first"
        first.mkdir(parents=True)
        # a pull request's review runs no check first
        record.save_state(first, {"run_id": "first", "review_pr": url,
                                  "round_summaries": [{"round": 1, "verdict": "PASS", "done_when": None}]})
        for state, refused in (({"review_pr": url, "own_pr": True}, False), ({"change": "first"}, False),
                               ({"review_pr": url[:-1] + "2", "own_pr": True}, True)):
            self.assertEqual(bool(self.rules(**state)), refused, state)


class AStackAtItsCeiling(lander.LanderFixture, unittest.TestCase):
    def test_the_landing_line_asks_none_of_its_members(self):
        self.enterContext(patch.object(suite_times, "at_ceiling", return_value=True))
        (self.repo / "test_cart.py").write_text(CASES)
        self.commit("a test file the cases could join")
        run.git(self.repo, "push", "-q", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        members = [self.member(name, joined=at, **{f"test_{name}.py": CASES})
                   for at, name in enumerate(("first", "second"), 1)]
        self.advance()
        land.check_line(self.turn)
        for member in members:
            self.assertIn("land", self.wait(member))


if __name__ == "__main__":
    unittest.main()
