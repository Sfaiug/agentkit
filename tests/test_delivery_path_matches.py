"""Path matches on selection receipts and exact batch alerts on landing repairs."""

import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch

import test_delivery_selection_evidence as evidence
from agentkit import (config, deliver, delivery_latency, history, land, landing_history, record,
                      round_tests, roundloop, suite_times, verification_delta,
                      verification_patterns, verification_repair)


class PathMatches(evidence.Selection):

    def commit_file(self, rel, text="x = 1\n"):
        path = self.wt / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git(self.wt, "add", rel)
        self.git(self.wt, "commit", "-qm", f"write {rel}")

    def receipt(self, head=None):
        return evidence.strict_json(self.round_dir / f"selection-{head or self.head()}.json")

    def choose(self, times, *, red=(), head=None, line=None, audit=None, lp=None):
        raw = json.dumps(times, allow_nan=True)
        with (patch.object(suite_times, "snapshot", return_value=("repoid123456", raw)),
              patch.object(land, "red_tests", return_value=red)):
            if line is None and audit is None:
                return round_tests.chosen(self.loop(head=head))
            with (patch.object(round_tests.gitcall, "declared_suite", return_value=line),
                  patch.object(history, "round_audit", return_value=audit)):
                return round_tests.chosen(lp or self.loop(head=head))

    def test_batch_alerts_only_add_exact_uncovered_files_in_price_order(self):
        self.git(self.wt, "mv", "other.py", "moved.py")
        self.git(self.wt, "rm", "dot_edit.py")
        self.commit_file("whole_edit.py")
        (self.wt / "link").symlink_to("part.py")
        (self.wt / "dir").symlink_to("folder/nested")
        (self.wt / "folder/nested").mkdir(parents=True)
        invalid = ("other.py", "dot_edit.py", "bad name", "bad#1", "bad::case", "bad\\name")
        for name in (*invalid, "folder/good.py", "folder/part.py", "dir/part.py", "zero"):
            (self.wt / name).touch()
        whole, anchor, past = "./recent.py", "dir/../part.py::a", "./linked.py::b"
        lp = self.loop()
        lp.state["waiting_on"] = dict(line="queue", fixed=True, fix=dict(
            command=evidence.SHARDED, tests=["another", anchor], excused=["case_edit.py::x"]))
        times = dict.fromkeys((*invalid, "folder/part.py", "linked.py", "recent.py", "case_edit.py", "link",
                               "dir/part.py", "folder", "absent", "./part.py", "folder/../part.py"), 0.1)
        times.update({whole: 0.1, anchor: 0.2, past: 296.9, "whole_edit.py": 80, "zero": 0,
                      "part.py": 1.1, "limit.py": 1.1, "folder/good.py": 0.6, "api.py": 0.1})
        labels = landing_history._digests(times.keys() - {"api.py"} | {"api.py::case"})
        audit = (dict.fromkeys((whole, anchor, past), {"r"}), [])
        before = ["moved.py", "whole_edit.py", whole, anchor, past]
        extra = ["folder/good.py", "limit.py", "part.py"]

        def check(count):
            line, got = self.choose(times, line=evidence.SHARDED, audit=audit, lp=lp)
            expected = before + extra[:count]
            self.assertEqual((line, got[:len(expected)]), (evidence.SHARDED, expected))
            self.assertEqual(len(got), len(set(got)))
            self.assertEqual([item for item in self.receipt()["tests"]
                              if item["reason"] == "repair_batch_alert"], [
                dict(name=name, reason="repair_batch_alert", estimated_seconds=times[name])
                for name in extra[:count]])
            # The first alert must refresh the earlier receipt for this same head.
            if count:
                (self.round_dir / f"selection-{self.head()}.json").unlink()

        with patch.object(verification_repair, "labels") as read:
            for answer, count in (((), 0), (labels, 3)):
                read.reset_mock()
                read.return_value = answer
                check(count)
                read.assert_called_once_with("queue", "edit", evidence.SHARDED, evidence.NOW)
            with patch.object(verification_patterns, "MAX_OUTPUT", 2):
                check(2)
            with patch.object(delivery_latency, "TARGETS", (300, 1.6)):
                check(1)
            times.update({"folder/good.py": 1e-28, "limit.py": 2.8, "part.py": math.inf})
            check(1)
            with patch.object(verification_patterns, "MAX_TESTS", len(times) - 1):
                check(0)

    def test_repair_needs_a_named_sharded_fix_and_matching_evidence(self):
        lp = self.loop()
        fix = dict(command=evidence.SHARDED, tests=["recent.py::a"])
        lp.state["waiting_on"] = wait = dict(line="queue", fixed=1, fix=fix)

        def choose():
            got = self.choose({"part.py": 1}, line=fix["command"], audit=({}, []), lp=lp)
            self.assertEqual(got, (fix["command"], ["part.py"]))
            self.assertEqual(self.receipt()["tests"][0]["reason"], "ranked")

        with patch.object(verification_repair, "labels") as read:
            choose()
            wait["fixed"], fix["command"] = True, evidence.LINE
            choose()
            fix["command"], fix["tests"] = evidence.SHARDED, "recent.py::a"
            choose()
            read.assert_not_called()
            fix["tests"] = ["recent.py::a"]
            read.return_value = landing_history._digests(["recent.py", "part.py"])
            choose()
            read.side_effect = RuntimeError("unavailable")
            choose()
            for stop in (record.StopRequested, round_tests.gitcall.Stopped):
                read.side_effect = stop("stop")
                with self.assertRaises(stop):
                    choose()

    def test_first_landing_fixer_gets_filtered_batch_observations_and_denies_uncertainty(self):
        self.commit_file("whole_edit.py")
        (self.wt / "link").symlink_to("part.py")
        (self.wt / "folder").mkdir()
        for name in ("bad$name.py", "folder/good.py"):
            (self.wt / name).touch()
        times = {"recent.py": 1.0, "case_edit.py": 0.5, "dot_edit.py": 0.4, "whole_edit.py": 0.2,
                 "link": 0.1, "bad$name.py": 0.2, "folder/good.py": 0.6, "part.py": 2.3, "limit.py": 61}
        self.keep_times(times)
        lp = self.loop()
        fix = dict(command=evidence.SHARDED, tests=["recent.py::a"], excused=["case_edit.py::x"])
        lp.state["waiting_on"] = dict(line="queue", fix=fix)
        labels = landing_history._digests([*times, "recent.py::a"])

        def handoff(lp_now=lp, red=("dot_edit.py",), suite=evidence.SHARDED, turn=Path("queue")):
            seen = []
            with (patch.object(round_tests.gitcall, "declared_suite", return_value=suite),
                  patch.object(land, "red_tests", return_value=red),
                  patch.object(deliver, "turn_path", return_value=turn),
                  patch.object(roundloop, "execute", side_effect=lambda _l, _r, t, _n: (seen.append(t), (_ for _ in ()).throw(StopIteration))),
                  self.assertRaises(StopIteration)):
                roundloop.landing_fixer(lp_now, "Assigned log", "final-fixer")
            return seen[0]

        base = "Assigned log\n\nThe target itself fails case_edit.py::x: not this run's to mend."
        self.assertEqual(handoff(), base)
        self.assertFalse((config.STATE / "history.db").exists())
        with patch.object(verification_repair, "labels", return_value=labels) as read:
            got = handoff()
            read.assert_called_once_with("queue", "edit", evidence.SHARDED, evidence.NOW)
            self.assertTrue(got.startswith(base + "\n\n"))
            self.assertEqual(json.loads(got[got.index("    ["):]), ["folder/good.py", "part.py"])
            self.assertTrue(all(n not in got for n in ("recent.py", "dot_edit.py", "whole_edit.py", "link", "bad$name.py", "limit.py")))
            with patch.object(landing_history, "_TEST_BYTES", 36):
                self.assertEqual(json.loads((s := handoff())[s.index("    ["):]), ["folder/good.py"])
            with patch.object(verification_delta, "LIMIT", 1):
                self.assertEqual(handoff(), base)
            for change in (dict(fixed=True), dict(fixed=0), dict(line="other"),
                           dict(fix={**fix, "command": evidence.LINE}), dict(fix={**fix, "tests": ["other"]})):
                lp.state["waiting_on"] = dict(line="queue", fixed=False, fix=fix) | change
                self.assertEqual(handoff(), base)
            lp.state["waiting_on"] = dict(line="queue", fixed=False, fix=fix)
            self.assertEqual((handoff(suite=evidence.LINE), handoff(turn=Path("other")),
                              handoff(lp_now=evidence.SimpleNamespace(state={}))), (base, base, "Assigned log"))
            read.side_effect = RuntimeError("down")
            self.assertEqual(handoff(), base)
            for stop in (record.StopRequested, round_tests.gitcall.Stopped):
                read.side_effect = stop("stop")
                with self.assertRaises(stop):
                    handoff()
            read.side_effect = None
            self.edit(self.repo, "whole_edit.py", 1, "target", commit=True)
            self.assertEqual(round_tests.gitcall.git_out(self.wt, "rebase", self.git(self.repo, "rev-parse", "HEAD"))[0], 1)
            self.assertEqual(handoff(), base)

    def test_no_selection_real_edit_extensions_missing_files_and_common_dir(self):
        self.commit_file("pkg/sync_128bit.ts", "export const x = 1\n")
        self.assertFalse((config.STATE / "history.db").exists())
        # None of these timed paths exist on disk; common directory "tests" contributes 0.
        times = {
            "tests/sync_128bit.py": 7.5, "tests/sync_worker.sh": 1.25,
            "tests/128bit_extra_notes.py": 0.5, "tests/unrelated_alpha.py": 2.0,
            "tests/unrelated_beta.py": 2.0, "tests/001_sync.py::case": 0.1,
            "./tests/sync_128bit.py": 0.1, "tests/sync_128bit.sh#1": 0.1,
            "tests/bad space_sync.py": 0.1, "tests/.GIT/sync.py": 0.1,
            "tests/bad_price_sync.py": float("inf"),
        }
        got = self.choose(times, line=evidence.SHARDED, audit=({}, []))
        self.assertIsNone(got)
        data = self.receipt()
        self.assertEqual(data["tests"], [])
        self.assertEqual(data["path_matches"], [
            {"name": "tests/sync_128bit.py", "estimated_seconds": 7.5},
            {"name": "tests/sync_worker.sh", "estimated_seconds": 1.25},
        ])
        self.assertFalse((config.STATE / "history.db").exists())
        self.assertFalse(history.check_passed("edit", "chosen", self.head()))
        # With an edited timed test too, chosen() and tests stay identical; path_matches is separate.
        self.edit(self.wt, "whole_edit.py", 1, "changed", commit=True)
        times["whole_edit.py"] = 3.0
        got = self.choose(times, line=evidence.SHARDED, audit=({}, []))
        self.assertEqual(got, (evidence.SHARDED, ["whole_edit.py"]))
        data = self.receipt()
        self.assertEqual(data["tests"], [{"name": "whole_edit.py", "reason": "edited",
                                          "estimated_seconds": 3.0}])
        self.assertEqual(data["path_matches"], [
            {"name": "tests/sync_128bit.py", "estimated_seconds": 7.5},
            {"name": "tests/sync_worker.sh", "estimated_seconds": 1.25},
        ])

    def test_all_exclusions_exact_boundary_and_literal_names(self):
        for name in ("moved_billing.py", "untracked_old.py", "old_edit.py",
                     "tests/recent_billing.sh", "tests/past_billing.sh",
                     "tests/recent_billing.sh::a"):
            path = self.wt / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {name}\n", encoding="utf-8")
        self.git(self.wt, "add", ".")
        self.git(self.wt, "commit", "-qm", "seed billing fixtures")
        self.base = self.git(self.wt, "rev-parse", "HEAD")
        self.commit_file("src/billing.py")
        self.commit_file("src/ignored # billing.py")
        self.git(self.wt, "mv", "moved_billing.py", "renamed_out.py")
        self.git(self.wt, "mv", "untracked_old.py", "new_billing.py")
        self.git(self.wt, "mv", "old_edit.py", "tests/edited_billing.sh::literal")
        self.git(self.wt, "commit", "-qm", "rename billing files")
        self.landed("recent-1", "tests/recent_billing.sh::a", at=evidence.BEFORE, paths=("other.py",))
        self.landed("older-1", "tests/past_billing.sh::b", at=evidence.SINCE, paths=("src/billing.py",))
        times = {
            "moved_billing.py": 1.0, "new_billing.py": 1.0, "old_edit.py": 1.0,
            "tests/recent_billing.sh::a": 1.0, "tests/recent_billing.sh": 300.0,
            "tests/past_billing.sh::b": 1.0, "tests/past_billing.sh": 300.0,
            "tests/held_billing.sh": 2.0, "tests/dot_held_billing.sh": 0.0,
            "tests/hash_held_billing.sh": 4.0, "tests/edited_billing.sh": 5.0,
            "tests/unrelated.py": 10.0,
        }
        red = ("tests/held_billing.sh::case", "./tests/dot_held_billing.sh",
               "tests/hash_held_billing.sh#1")
        expected_chosen = (evidence.LINE, ["renamed_out.py", "tests/edited_billing.sh::literal",
                                           "tests/past_billing.sh::b", "tests/recent_billing.sh::a",
                                           "new_billing.py"])
        self.assertEqual(self.choose(times, red=red), expected_chosen)
        # held/moved/origins/recent/past are all excluded (each would beat or tie edited_billing);
        # edited ::literal did not exclude edited_billing.sh, while dot_held and hash_held tie #2/#3.
        self.assertEqual(self.receipt()["path_matches"], [
            {"name": "tests/edited_billing.sh", "estimated_seconds": 5.0},
        ])
        # Break the tie so dot_held_billing and hash_held_billing outrank edited_billing,
        # proving neither ./x.sh nor x.sh#1 excluded its literal relative path.
        self.commit_file("src/dot_held_billing.py")
        self.commit_file("src/hash.py")
        self.assertEqual(self.choose(times, red=red), expected_chosen)
        self.assertEqual(self.receipt()["path_matches"], [
            {"name": "tests/dot_held_billing.sh", "estimated_seconds": 0.0},
            {"name": "tests/hash_held_billing.sh", "estimated_seconds": 4.0},
        ])

    def test_ties_across_boundary_near_ties_and_short_tokens(self):
        self.commit_file("src/go_db.py")
        # Only <=2-char tokens ("go", "db") overlap -> no matches, ordinary receipt preserved.
        self.assertIsNone(self.choose({"tests/go.py": 1.0, "tests/db.py": 2.0, "tests/other.py": 3.0}))
        self.assertNotIn("path_matches", self.receipt())
        # Exact tie for 1st place -> no path_matches.
        self.commit_file("src/ledger.py")
        tied_top = {"tests/alpha_ledger.py": 1.0, "tests/beta_ledger.py": 9.0, "tests/other.py": 3.0}
        self.assertIsNone(self.choose(tied_top))
        self.assertNotIn("path_matches", self.receipt())
        # Unambiguous 1st, tie across the 2nd/3rd boundary -> keep only 1st.
        self.commit_file("src/ledger_core.py")
        tied_boundary = {
            "tests/ledger_core.py": 8.0, "tests/alpha_ledger.py": 1.0,
            "tests/beta_ledger.py": 9.0, "tests/other.py": 3.0,
        }
        self.assertIsNone(self.choose(tied_boundary))
        self.assertEqual(self.receipt()["path_matches"], [
            {"name": "tests/ledger_core.py", "estimated_seconds": 8.0},
        ])
        # Near-tie within math.isclose default precision is declined; N=1 and bool price are too.
        real_sqrt, calls = math.sqrt, iter((1.0, 1.0 + 1e-10))
        with patch.object(round_tests.math, "sqrt", side_effect=lambda x: real_sqrt(x) * next(calls)):
            self.assertEqual(round_tests._path_matches(tied_top, ["src/ledger.py"], set()), [])
        self.assertEqual(round_tests._path_matches({"tests/solo.py": 1.0}, ["src/solo.py"], set()), [])
        self.assertEqual(round_tests._path_matches(
            {"tests/solo.py": True, "tests/other.py": 2.0}, ["src/solo.py"], set()), [])

    def test_non_ascii_leading_digits_time_and_order_invariance(self):
        self.commit_file("src/Café_Straße.rs", "fn f() {}\n")
        self.commit_file("src/007_sync_128bit.py")
        base_times = [
            ("tests/café_strasse.py", 12.0),
            ("tests/001_sync_128bit_extra.sh", 4.5),
            ("tests/128bit_notes.rb", 1.0),
            ("tests/other.py", 2.0),
        ]
        head1, head2, head3 = "1" * 40, "2" * 40, "3" * 40
        self.choose(dict(base_times), head=head1)
        # Reversed input order and wildly different times produce the same ranked names.
        reordered = [(name, sec * 100.0 + idx) for idx, (name, sec) in enumerate(reversed(base_times))]
        self.choose(dict(reordered), head=head2)
        first = self.receipt(head1)["path_matches"]
        second = self.receipt(head2)["path_matches"]
        self.assertEqual([m["name"] for m in first],
                         ["tests/café_strasse.py", "tests/001_sync_128bit_extra.sh"])
        self.assertEqual([m["name"] for m in second], [m["name"] for m in first])
        self.assertEqual(second[0]["estimated_seconds"], dict(reordered)["tests/café_strasse.py"])
        # Invalid candidate paths/prices never leak or alter N/df.
        bad_candidates = {
            "tests/café_strasse.py": 1.0, "tests/other.py": 2.0,
            "/abs/café_strasse.py": 1.0, "tests//café_strasse.py": 1.0,
            "tests/café_strasse.py/": 1.0, "../café_strasse.py": 1.0,
            "tests\\café_strasse.py": 1.0, "tests/café\x00strasse.py": 1.0,
            "tests/café\u00a0strasse.py": 1.0, "tests/.git/café_strasse.py": 1.0,
            "tests/neg_café_strasse.py": -1.0, "tests/nan_café_strasse.py": float("nan"),
        }
        self.choose(bad_candidates, head=head3, line=evidence.SHARDED, audit=({}, []))
        self.assertEqual(self.receipt(head3)["path_matches"], [
            {"name": "tests/café_strasse.py", "estimated_seconds": 1.0},
        ])

    def test_existing_receipt_never_rewritten_and_optional_failure_preserves_receipt(self):
        self.edit(self.wt, "whole_edit.py", 1, "v1", commit=True)
        self.commit_file("src/invoice.py", "v1\n")
        times = {"whole_edit.py": 1.5, "tests/invoice.py": 6.0, "tests/other.py": 2.0}
        head1, head2 = "a" * 40, "b" * 40
        # Failure in optional scorer preserves ordinary return value and ordinary receipt.
        with patch.object(round_tests, "_path_matches", side_effect=RuntimeError("boom")):
            self.assertEqual(self.choose(times, head=head1), (evidence.LINE, ["whole_edit.py"]))
        first_text = (self.round_dir / f"selection-{head1}.json").read_text(encoding="utf-8")
        first = json.loads(first_text)
        self.assertEqual(first["tests"], [{"name": "whole_edit.py", "reason": "edited",
                                           "estimated_seconds": 1.5}])
        self.assertNotIn("path_matches", first)
        # Re-running on same head_sha with working scorer never rewrites the first receipt.
        with patch.object(round_tests.os.path, "lexists", return_value=False):
            self.assertEqual(self.choose(times, head=head1), (evidence.LINE, ["whole_edit.py"]))
        self.assertEqual((self.round_dir / f"selection-{head1}.json").read_text(encoding="utf-8"),
                         first_text)
        # A new head_sha gets path_matches cleanly; no-match receipt preserves signed -0.0.
        self.assertEqual(self.choose(times, head=head2), (evidence.LINE, ["whole_edit.py"]))
        self.assertEqual(self.receipt(head2)["path_matches"], [
            {"name": "tests/invoice.py", "estimated_seconds": 6.0},
        ])
        head3 = "c" * 40
        self.assertEqual(self.choose({"whole_edit.py": -0.0}, head=head3),
                         (evidence.LINE, ["whole_edit.py"]))
        signed = self.receipt(head3)
        self.assertNotIn("path_matches", signed)
        self.assertEqual(repr(signed["tests"][0]["estimated_seconds"]), "-0.0")


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(
        PathMatches(name) for name in PathMatches.__dict__ if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
