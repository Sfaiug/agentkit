"""Verification coverage retains unpaid obligations across coalesced commit windows."""

import copy
from pathlib import Path
import sys
from types import MappingProxyType
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit.verification_coverage import outstanding

A, B, C, D = "0" * 39 + "a", "b" * 39 + "2", "c" * 39 + "3", "d" * 39 + "4"
A64, B64, C64 = "0" * 63 + "a", "b" * 63 + "2", "c" * 63 + "3"
X, Y, Z, W = "0" * 63 + "f", "b" * 64, "c" * 64, "d" * 64


class VerificationCoverage(unittest.TestCase):
    def test_module_imports_nothing_else_of_agentkit(self):
        self.assertEqual({name for name in sys.modules if name.startswith("agentkit")},
                         {"agentkit", "agentkit.verification_coverage"})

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


if __name__ == "__main__":
    unittest.main()
