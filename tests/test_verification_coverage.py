"""Verification coverage across coalesced commit windows and shadow splits."""

import copy
import json
from pathlib import Path
import sys
from types import MappingProxyType
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit.verification_coverage import _MAX_TESTS, _PIECES, carry, outstanding, partition

A, B, C, D = "0" * 39 + "a", "b" * 39 + "2", "c" * 39 + "3", "d" * 39 + "4"
A64, B64, C64 = "0" * 63 + "a", "b" * 63 + "2", "c" * 63 + "3"
X, Y, Z, W = "0" * 63 + "f", "b" * 64, "c" * 64, "d" * 64


class VerificationCoverage(unittest.TestCase):
    def test_module_imports_nothing_else_of_agentkit(self):
        self.assertEqual({name for name in sys.modules if name.startswith("agentkit")},
                         {"agentkit", "agentkit.verification_coverage"})

        from agentkit import verification_patterns, verification_result
        self.assertEqual(_PIECES, verification_result.PIECES)
        self.assertEqual(_MAX_TESTS, verification_patterns.MAX_TESTS)

    def test_masked_failure_stays_outstanding_after_later_repair(self):
        window = [
            (A, {"left": X, "right": Y}),
            (B, {"left": Z, "right": Y}),
            (C, {"left": X, "right": Y}),
        ]
        # Coalescing checked only the repaired tip C; B's distinct left input remains owed.
        self.assertEqual(outstanding(window, {C: ("left", "right")}), [(B, ("left",))])
        paid = {A: ("left", "right"), C: ("left", "right")}
        self.assertEqual(outstanding(window, paid), [(B, ("left",))])
        self.assertEqual(outstanding(window, {**paid, B: ("left",)}), [])
        # A repair with a brand-new token leaves both earlier distinct revisions owed.
        repaired_new = [(A, {"suite": X}), (B, {"suite": Z}), (C, {"suite": W})]
        self.assertEqual(outstanding(repaired_new, {C: ("suite",)}),
                         [(A, ("suite",)), (B, ("suite",))])

    def test_opaque_obligations_never_share_across_commits_or_with_tokens(self):
        opaque = [(commit, {"action": None}) for commit in (A, B, C)]
        self.assertEqual(outstanding(opaque, {}), [(A, ("action",)), (B, ("action",)), (C, ("action",))])
        self.assertEqual(outstanding(opaque, {C: ("action",)}), [(A, ("action",)), (B, ("action",))])
        self.assertEqual(outstanding(opaque, {A: ("action",), B: ("action",), C: ("action",)}), [])
        # Mixed opaque and tokenized entries for the same action name do not pay each other.
        mixed = [(A, {"check": X}), (B, {"check": None}), (C, {"check": X})]
        self.assertEqual(outstanding(mixed, {C: ("check",)}), [(B, ("check",))])
        self.assertEqual(outstanding(mixed, {B: ("check",)}), [(A, ("check",))])
        # One commit can mix a shared tokenized action with a private opaque one.
        hybrid = [(A, {"lint": X, "full": None}), (B, {"lint": X, "full": None})]
        self.assertEqual(outstanding(hybrid, {B: ("lint", "full")}), [(A, ("full",))])

    def test_later_hits_sha256_commits_and_empty_passes(self):
        window = [(A64, {"z": Y, "a": X}), (B64, {"a": Z, "z": Y}), (C64, {"a": X})]
        self.assertEqual(outstanding(window, {}), [(A64, ("a", "z")), (B64, ("a",))])
        # An empty pass tuple on a commit in the window is valid and pays nothing.
        self.assertEqual(outstanding(window, {A64: (), B64: ()}), [(A64, ("a", "z")), (B64, ("a",))])
        # Later passes pay earlier equivalent identities regardless of branch position.
        self.assertEqual(outstanding(window, {C64: ("a",), B64: ("z",)}), [(B64, ("a",))])
        self.assertEqual(outstanding(window, {C64: ("a",), B64: ("a", "z")}), [])
        # Single-commit window works for both unpaid and complete cases.
        self.assertEqual(outstanding([(A, {"only": X})], {}), [(A, ("only",))])
        self.assertEqual(outstanding([(A, {"only": X})], {A: ("only",)}), [])
        # Any nonempty string is a valid action name, including whitespace-only names.
        for name, token in (("   ", X), ("\t\n", None)):
            ws_window = [(A, {"full": None}), (B, {name: token})]
            self.assertEqual(outstanding(ws_window, {A: ("full",)}), [(B, (name,))])
            self.assertEqual(outstanding(ws_window, {A: ("full",), B: (name,)}), [])

    def test_churn_emits_each_unpaid_identity_once_at_earliest_occurrence(self):
        window = [
            (A, {"beta": Y, "alpha": X}),
            (B, {"alpha": Z, "beta": Y}),
            (C, {"alpha": X, "beta": W}),
            (D, {"alpha": Z, "beta": W}),
        ]
        self.assertEqual(outstanding(window, {}),
                         [(A, ("alpha", "beta")), (B, ("alpha",)), (C, ("beta",))])
        self.assertEqual(outstanding(window, {C: ("alpha",)}),
                         [(A, ("beta",)), (B, ("alpha",)), (C, ("beta",))])
        self.assertEqual(outstanding(window, {D: ("alpha", "beta")}), [(A, ("alpha", "beta"))])

    def test_mismatched_action_names_and_commit_requirements_never_share(self):
        # Identical tokens under different action names never share (same or different commits).
        same_token = [(A, {"left": X, "right": X}), (B, {"right": X})]
        self.assertEqual(outstanding(same_token, {A: ("left",)}), [(A, ("right",))])
        self.assertEqual(outstanding(same_token, {B: ("right",)}), [(A, ("left",))])
        # Passing an action not required on that exact commit is rejected even if required elsewhere.
        varying = [(A, {"left": X, "right": Y}), (B, {"left": X})]
        self.assertIsNone(outstanding(varying, {B: ("right",)}))
        self.assertIsNone(outstanding(varying, {A: ("else",)}))
        self.assertIsNone(outstanding(varying, {C: ("left",)}))

    def test_invalid_windows_return_none(self):
        good = [(A, {"left": X})]
        for bad_window in (
            None,
            [],
            tuple(good),
            {A: {"left": X}},
            "not-a-list",
            (entry for entry in good),
            [A],
            [[A, {"left": X}]],
            [(A,)],
            [(A, {"left": X}, "extra")],
            [(None, {"left": X})],
            [(b"1" * 40, {"left": X})],
            [("1" * 39, {"left": X})],
            [("1" * 41, {"left": X})],
            [("0" * 40, {"left": X})],
            [("0" * 64, {"left": X})],
            [("A" * 40, {"left": X})],
            [("g" * 40, {"left": X})],
            [("\uff11" * 40, {"left": X})],
            [("1" * 39 + "\n", {"left": X})],
            [(A, {"left": X}), (B64, {"left": X})],
            [(A64, {"left": X}), (B, {"left": X})],
            [(A, {"left": X}), (A, {"left": X})],
            [(A, {"left": X}), (A, {"left": Y})],
            [(A, {})],
            [(A, None)],
            [(A, [("left", X)])],
            [(A, {"": X})],
            [(A, {None: X})],
            [(A, {123: X})],
            [(A, {"left": ""})],
            [(A, {"left": "a" * 40})],
            [(A, {"left": "a" * 63})],
            [(A, {"left": "a" * 65})],
            [(A, {"left": "0" * 64})],
            [(A, {"left": "A" * 64})],
            [(A, {"left": "g" * 64})],
            [(A, {"left": "a" * 63 + "\n"})],
            [(A, {"left": 123})],
            [(A, {"left": True})],
            [(A, {"left": b"a" * 64})],
            # Malformed later entry must never yield a partial answer.
            [(A, {"left": X}), (B, {})],
        ):
            with self.subTest(bad_window=repr(bad_window)):
                self.assertIsNone(outstanding(bad_window, {}))

    def test_invalid_passes_return_none(self):
        window = [(A, {"left": X, "right": Y}), (B, {"left": Z})]
        for bad_passes in (
            None,
            [],
            [(A, ("left",))],
            "passes",
            {None: ("left",)},
            {123: ("left",)},
            {A.upper(): ("left",)},
            {C: ("left",)},
            {A: None},
            {A: "left"},
            {A: ["left"]},
            {A: {"left"}},
            {A: ("left", "left")},
            {A: (None,)},
            {A: (123,)},
            {A: (["left"],)},
            {A: ("left", "else")},
            {A: ("left",), C: ("left",)},
            {A: ("left",), B: ("right",)},
        ):
            with self.subTest(bad_passes=repr(bad_passes)):
                self.assertIsNone(outstanding(window, bad_passes))

    def test_purity_mapping_input_and_large_window(self):
        window = [(A, {"b": X, "a": Y}), (B, {"a": Z, "b": Y})]
        passes = {A: ("a",)}
        snap_w, snap_p = copy.deepcopy(window), copy.deepcopy(passes)
        self.assertEqual(outstanding(window, MappingProxyType(passes)),
                         [(A, ("b",)), (B, ("a", "b"))])
        self.assertEqual((window, passes), (snap_w, snap_p))

        # Large window with recurring tokens stays bounded and resolves earliest occurrences.
        commits = [f"{i:040x}" for i in range(1, 2001)]
        tokens = [f"{i:064x}" for i in range(1, 51)]
        big = [(commit, {"a": tokens[i % 50], "b": None}) for i, commit in enumerate(commits)]
        big_passes = {commits[-1]: ("a", "b"), commits[0]: ("b",)}
        got = outstanding(big, big_passes)
        # Token index (1999 % 50 == 49) was paid by the tip; commits[0..1998] remain owed.
        self.assertEqual(len(got), 1999)
        self.assertEqual(got[0], (commits[0], ("a",)))
        self.assertEqual(got[1], (commits[1], ("a", "b")))
        self.assertEqual(got[48], (commits[48], ("a", "b")))
        self.assertEqual(got[49], (commits[49], ("b",)))
        self.assertEqual(got[-1], (commits[-2], ("b",)))


def report(commit, tree, outcome, *unanswered):
    return {"commit": commit, "tree": tree, "outcome": outcome, "unanswered": list(unanswered)}


class Carry(unittest.TestCase):
    def test_repair_after_missed_poll_preserves_first_failure(self):
        def step(previous, observation):
            return json.loads(json.dumps(carry(previous, observation, 3)))

        for a, b, c, tree in ((A, B, C, D), (A64, B64, C64, X)):
            with self.subTest(width=len(a)):
                failure = step(None, report(b, tree, "fail", [a, tree], [b, tree]))
                self.assertEqual(failure, {"unanswered": [[a, tree], [b, tree]],
                                           "failed": [b, tree], "incomplete": False})
                gap = step(failure, None)
                self.assertEqual(gap, dict(failure, incomplete=True))
                self.assertEqual(step(gap, report(c, tree, "pass")), gap)
                paid = step(gap, report(b, tree, "pass"))
                self.assertEqual(paid, dict(gap, unanswered=[[a, tree]]))
                later = step(paid, report(c, tree, "fail", [c, tree]))
                self.assertEqual(later, dict(gap, unanswered=[[a, tree], [c, tree]]))

    def test_repeats_keep_their_place_and_payment_precedes_overflow(self):
        first = carry(None, report(B, D, "unknown", [A, D], [B, D]), 2)
        self.assertEqual(first, {"unanswered": [[A, D], [B, D]], "failed": None, "incomplete": False})
        repeated = report(A, D, "unknown", [B, D], [A, D])
        self.assertEqual(carry(first, repeated, 2), first)
        repaired = dict(report(A, D, "pass", [C, D], [B, D]), extra=True)
        self.assertEqual(carry(first, repaired, 2), dict(first, unanswered=[[B, D], [C, D]]))
        overflow = carry(first, report(C, D, "unknown", [C, D]), 2)
        self.assertEqual(overflow, dict(first, incomplete=True))

    def test_oversized_batch_keeps_failure_outside_limit(self):
        batch = report(C, D, "fail", [A, D], [B, D], [C, D])
        state = carry(None, batch, 1)
        self.assertEqual(state, {"unanswered": [[A, D]], "failed": [C, D], "incomplete": True})
        self.assertEqual(carry(state, report(A, D, "pass"), 1), dict(state, unanswered=[]))
        self.assertIsNone(carry(state, report(C, B, "pass"), 1))

    def test_returned_pairs_are_independent(self):
        batch = report(A, D, "fail", [A, D])
        state = carry(None, batch, 1)
        gap = carry(state, None, 1)
        gap["unanswered"][0].clear()
        gap["failed"].clear()
        self.assertEqual(state, {"unanswered": [[A, D]], "failed": [A, D], "incomplete": False})
        state["unanswered"][0].clear()
        self.assertEqual(state["failed"], [A, D])
        self.assertEqual(batch, report(A, D, "fail", [A, D]))

    def test_invalid_accounts_and_limits(self):
        state = {"unanswered": [[A, D]], "failed": None, "incomplete": False}
        for limit in (None, True, 0, -1, 1.0, "1"):
            self.assertIsNone(carry(None, None, limit))
        for bad in (
            [], {}, {"unanswered": [], "incomplete": False}, dict(state, incomplete=0),
            dict(state, failed=[]), dict(state, failed=[A, C]), dict(state, failed=[A64, X]),
            dict(state, unanswered=None), dict(state, unanswered=[[A, D], [A, D]]),
        ):
            with self.subTest(previous=bad):
                self.assertIsNone(carry(bad, None, 2))
        self.assertIsNone(carry(dict(state, unanswered=[[A, D], [B, D]]), None, 1))

    def test_invalid_batches_including_conflicts_beyond_limit(self):
        state = {"unanswered": [[A, D]], "failed": [B, D], "incomplete": False}
        for bad in (
            [], {}, {"commit": C, "tree": D, "outcome": "pass"},
            report(C, D, []), report(C, D, "skip"), report(C, D, "fail"),
            report(C, D, "unknown", [C, D], [A, D]), report(C, D, "pass", [C, D]),
            report(C, D, "pass", [A, D], [A, D]), report(C, D, "pass", [A, D], [A, B]),
            report(A, C, "pass"), report(C, D, "pass", [A, D], [B, C]),
            report(C64, X, "pass"), report(C, X, "pass"), report(C, D, "pass", [A64, X]),
            report([], D, "pass"), report(C, "0" * 40, "pass"), report(C, D, "pass", [A]),
            report(C, D, "pass", [A, D], [B.upper(), D]),
        ):
            with self.subTest(observation=bad):
                self.assertIsNone(carry(state, bad, 1))


class Partition(unittest.TestCase):
    def setUp(self):
        self.scope = dict(commit=A64, tree=B64, rules=C64, command_sha256=X,
                          times_sha256=Y, environment_sha256=Z)
        self.ref = dict(self.scope, total=2, ran=[X, Y, Z])
        self.one = dict(self.scope, kind="piece", share="1/2", ran=[X, Z], outcome="pass",
                        labels=[], absent=[], flaky=[], seconds=1.5, box_cpu_seconds=0)
        self.two = dict(self.one, share="2/2", ran=[Y], seconds=3, box_cpu_seconds=2)

    def test_unordered_work_and_failures_are_independent_of_inputs(self):
        result = dict(kind="split", outcome="pass", reported=3, labels=[],
                      summed_seconds=4.5, box_cpu_seconds=2)
        self.assertEqual(partition(self.ref, [self.two, self.one]), result)
        rows = [dict(self.two, outcome="fail", labels=[Y]), dict(self.one, outcome="fail", labels=[Z])]
        before = copy.deepcopy((self.ref, rows))
        got = partition(self.ref, rows)
        self.assertEqual(got, dict(result, outcome="fail", labels=[Y, Z]))
        got["labels"].clear()
        self.assertEqual((self.ref, rows), before)

    def test_identities_must_be_valid_even_when_every_piece_agrees(self):
        for key in self.scope:
            with self.subTest(key=key):
                self.assertIsNone(partition(self.ref, [self.one, dict(self.two, **{key: W})]))
                for bad in (A, "0" * 64, Y.upper(), [], None):
                    change = {key: bad}
                    self.assertIsNone(partition(dict(self.ref, **change),
                                                [dict(self.one, **change), dict(self.two, **change)]))

    def test_complete_canonical_shares(self):
        for rows in (None, {}, [self.one], [self.one, None], [self.one, self.two, self.two]):
            self.assertIsNone(partition(self.ref, rows))
        for total in (True, 2.0, "2", 1, 3):
            self.assertIsNone(partition(dict(self.ref, total=total), [self.one, self.two]))
        for share in ("1/2", "2/3", "0/2", "02/2", "2/02", "2/2\n", [], 2):
            self.assertIsNone(partition(self.ref, [self.one, dict(self.two, share=share)]))

    def test_exact_inventory_even_when_counts_match(self):
        for ran in ([], [Z, X], [X, X], [Y, Z], [X, W], [X, []], [X], [X, Y, Z]):
            self.assertIsNone(partition(self.ref, [dict(self.one, ran=ran), self.two]))
        for ran in (None, [Y, X, Z], [X, Y, Y], [X, Y, W]):
            self.assertIsNone(partition(dict(self.ref, ran=ran), [self.one, self.two]))
        for bad in ("0" * 64, A, X.upper(), {}):
            self.assertIsNone(partition(dict(self.ref, ran=[bad, Y, Z]),
                                        [dict(self.one, ran=[bad, Z]), self.two]))
        rows = [dict(self.one, ran=[]), dict(self.two, ran=self.ref["ran"])]
        self.assertIsNone(partition(self.ref, rows))
        self.assertIsNone(partition(dict(self.ref, ran=[X, Y, Y]), [dict(self.one, ran=[X, Y]), self.two]))

    def test_only_definite_results_with_local_failures(self):
        for key in self.one.keys() - {"box_cpu_seconds"}:
            row = self.one.copy()
            del row[key]
            self.assertIsNone(partition(self.ref, [row, self.two]), key)
        for change in (dict(kind="whole"), dict(outcome="unknown"), dict(outcome="fail"),
                       dict(labels=[Z]), dict(absent=[X]), dict(flaky=[X])):
            self.assertIsNone(partition(self.ref, [dict(self.one, **change), self.two]))
        for labels in ([Y], [W], [Z, X], [X, X], [[]], X, None):
            row = dict(self.one, labels=labels, outcome="fail")
            self.assertIsNone(partition(self.ref, [row, self.two]))

    def test_unknown_cpu_needs_no_representable_subtotal(self):
        ref = dict(self.ref, total=3)
        rows = [dict(self.one, share=f"{i}/3", ran=[digest], seconds=1, box_cpu_seconds=1e308)
                for i, digest in enumerate(ref["ran"], 1)]
        expected = dict(kind="split", reported=3, labels=[], outcome="pass",
                        summed_seconds=3, box_cpu_seconds=None)
        del rows[-1]["box_cpu_seconds"]
        self.assertEqual(partition(ref, rows), expected)
        rows[-1]["box_cpu_seconds"] = None
        self.assertEqual(partition(ref, rows), expected)

    def test_unknown_cpu_does_not_hide_invalid_measurements(self):
        missing = self.one.copy()
        del missing["box_cpu_seconds"]
        for row in (missing, dict(self.one, box_cpu_seconds=None)):
            self.assertIsNone(partition(self.ref, [row, self.two])["box_cpu_seconds"])
        for key in ("seconds", "box_cpu_seconds"):
            for bad in (True, False, -1, "0", float("inf"), float("nan"), 10 ** 400):
                self.assertIsNone(partition(self.ref, [missing, dict(self.two, **{key: bad})]))
            rows = [dict(piece, **{key: 1e308}) for piece in (self.one, self.two)]
            self.assertIsNone(partition(self.ref, rows))

    def test_inventory_and_piece_limits(self):
        ran = [f"{i:064x}" for i in range(1, _MAX_TESTS + 1)]

        def split(total, ran):
            return [dict(self.one, share=f"{i + 1}/{total}", ran=ran[i::total]) for i in range(total)]

        ref = dict(self.ref, ran=ran, total=_PIECES)
        self.assertEqual(partition(ref, split(_PIECES, ran))["reported"], _MAX_TESTS)
        self.assertIsNone(partition(dict(ref, total=_PIECES + 1), split(_PIECES + 1, ran)))
        rows = split(_PIECES, ran + [W])
        self.assertIsNone(partition(ref, rows))
        self.assertIsNone(partition(dict(ref, ran=ran + [W]), rows))

    def test_failure_budget_is_per_piece(self):
        ran = [f"{i:064x}" for i in range(1, 258)]
        one = dict(self.one, ran=ran, labels=ran[:256], outcome="fail")
        two = dict(self.two, ran=[Y], labels=[Y], outcome="fail")
        ref = dict(self.ref, ran=ran + [Y])
        self.assertEqual(partition(ref, [one, two])["labels"], ran[:256] + [Y])
        self.assertIsNone(partition(ref, [dict(one, labels=ran), two]))


if __name__ == "__main__":
    unittest.main()
