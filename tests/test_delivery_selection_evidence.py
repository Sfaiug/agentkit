"""Each proposed early test carries its selection reason and input cost for outcome comparison."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures import live_runs
from fixtures.akbin import rerun_on_tmpfs
from agentkit import (config, gitcall, history, land, landing_history, local_objects, record,
                      round_tests, suite_times, verification_coedit, verification_delta,
                      verification_history, verification_patterns, verification_result,
                      verification_service, verification_trial, waiter)

NOW = 1_900_000_000
BEFORE = NOW - round_tests.WINDOW
SINCE = BEFORE - round_tests.WINDOW
LINE = "sh suite.sh --token=secret-value"
SHARDED = ': "$AK_SHARD"; sh suite.sh'
NOTHING = {}, frozenset()    # what `retry_evidence` answers on any doubt


def strict_json(path):
    def reject(token):
        raise ValueError(f"unsupported JSON constant: {token}")
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=reject)


class Selection(live_runs.LiveRuns):
    def setUp(self):
        super().setUp()
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {LINE}\n---\n")
        for name in ("whole_edit.py", "dot_edit.py", "case_edit.py", "recent.py", "part.py",
                     "linked.py", "limit.py"):
            (self.repo / name).write_text("pass\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "seed repo")
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.wt = self.run_on("edit", NOW)
        self.round_dir = config.RUNS / "edit" / "round-1"
        self.enterContext(patch.object(round_tests, "_now", return_value=NOW))
        # A busy host can take longer over a real Git than a round waits.
        self.enterContext(patch.object(verification_coedit, "SECONDS", gitcall.LOCAL_CEILING))

    def landed(self, run, *tests, at=SINCE, paths=("api.py",)):
        history.start_run(run, repo=self.repo, task_files=json.dumps(paths))
        history.update_run(run, merge_sha=run, finished_at=at)
        with patch.object(history.time, "time", return_value=at):
            history.test_reds((run, None, "landing", "tree"), {"suite": tests}, [])

    def keep_times(self, times):
        log = self.root / "measured.log"
        log.write_text("".join(f"PASS  {name} ({sec}s)\n" for name, sec in times.items()))
        suite_times.keep(self.wt, log)

    def head(self):
        return self.git(self.wt, "rev-parse", "HEAD")

    def loop(self, *, head=None, rnd=1, pending_rnd=1, round_dir=None, run_id="edit",
             pending=True, commit=True, target=None):
        state = dict(self.state("edit"), target_sha=target or self.base)
        state.pop("run_id", None) if run_id is None else state.__setitem__("run_id", run_id)
        if pending:
            rp = {} if pending_rnd is None else {"round": pending_rnd}
            if commit:
                rp["reviewed_commit"] = {"head_sha": head or self.head(), "base_sha": self.base}
            state["review_pending"] = rp
        return SimpleNamespace(
            wt=self.wt, scratch=False, upstream="origin/main", base_sha=self.base,
            rnd=rnd, round_dir=self.round_dir if round_dir is None else round_dir, state=state)


class SelectionEvidence(Selection):
    def test_mixed_reasons_costs_and_real_pending_review_identity(self):
        for name in ("api.py", "whole_edit.py", "dot_edit.py", "case_edit.py"):
            self.edit(self.wt, name, 1, "changed", commit=True)
        self.landed("recent-1", "recent.py::c1", "recent.py", "part.py::c1", at=BEFORE)
        self.landed("older-1", "linked.py", at=SINCE)
        self.keep_times({"whole_edit.py": 2.5, "./dot_edit.py": 1.2, "case_edit.py::t1": 0.8,
                         "./case_edit.py": 1.9, "recent.py::c1": 1.0, "recent.py": 3.0,
                         "part.py::c1": 1.0, "linked.py": 4.0})
        repo_id, _ = suite_times.snapshot(self.wt)
        head = self.head()
        with patch.object(land, "red_tests", return_value=()):
            got = round_tests.chosen(self.loop(head=head))
        self.assertEqual(got, (LINE, ["./case_edit.py", "./dot_edit.py", "case_edit.py",
                                      "whole_edit.py", "part.py::c1", "recent.py", "linked.py"]))
        path = self.round_dir / f"selection-{head}.json"
        self.assertNotIn(LINE, path.read_text(encoding="utf-8"))
        self.assertEqual([p.name for p in self.round_dir.iterdir()], [path.name])
        self.assertEqual(strict_json(path), {
            "run_id": "edit", "round": 1, "head_sha": head, "decided_at": float(NOW),
            "repository_id": repo_id, "command_fingerprint": hashlib.sha256(LINE.encode()).hexdigest(),
            "budget_seconds": 300,
            "tests": [
                {"name": "./case_edit.py", "reason": "edited", "estimated_seconds": 1.9},
                {"name": "./dot_edit.py", "reason": "edited", "estimated_seconds": 1.2},
                {"name": "case_edit.py", "reason": "edited", "estimated_seconds": None},
                {"name": "whole_edit.py", "reason": "edited", "estimated_seconds": 2.5},
                {"name": "part.py::c1", "reason": "ranked", "estimated_seconds": 1.0},
                {"name": "recent.py", "reason": "ranked", "estimated_seconds": 3.0},
                {"name": "linked.py", "reason": "ranked", "estimated_seconds": 4.0},
            ],
        })
        self.assertFalse(history.check_passed("edit", "chosen", head))
        sha256_head = "a" * 64
        with patch.object(land, "red_tests", return_value=()):
            round_tests.chosen(self.loop(head=sha256_head))
        self.assertTrue((self.round_dir / f"selection-{sha256_head}.json").is_file())

    def test_rename_is_unknown_including_aliases_and_long_case_names(self):
        self.git(self.wt, "mv", "other.py", "renamed.py")
        (self.wt / "other.py").symlink_to("renamed.py")
        (self.wt / "alias.py").symlink_to("renamed.py")
        self.git(self.wt, "commit", "-qm", "rename test")
        long_old, long_recent = "other.py::" + "a" * 300, "recent.py::" + "b" * 300
        self.landed("r1", long_recent, at=BEFORE)
        times = {"other.py": 1.5, "renamed.py": 2.0, "alias.py": 3.0,
                 long_old: 0.4, long_recent: 2.5}
        with (patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(times))),
              patch.object(land, "red_tests", return_value=())):
            got = round_tests.chosen(self.loop())
        self.assertEqual(got, (LINE, ["renamed.py", long_recent, "alias.py"]))
        self.assertEqual(strict_json(self.round_dir / f"selection-{self.head()}.json")["tests"], [
            {"name": "renamed.py", "reason": "edited", "estimated_seconds": None},
            {"name": long_recent, "reason": "ranked", "estimated_seconds": 2.5},
            {"name": "alias.py", "reason": "fill", "estimated_seconds": 3.0},
        ])

    def test_fill_is_what_the_scheduler_gets_as_fill_never_a_ranked_cases_whole_file(self):
        self.edit(self.wt, "whole_edit.py", 1, "changed", commit=True)
        self.landed("r1", "recent.py", "part.py::c1", at=BEFORE)
        self.keep_times({"whole_edit.py": 7.0, "recent.py": 2.5, "part.py::c1": 0.1,
                         "part.py": 1.1, "linked.py": 1.5})
        with patch.object(land, "red_tests", return_value=()):
            _, got = round_tests.chosen(self.loop())
        self.assertEqual(got.fill, {"linked.py"})
        self.assertEqual(strict_json(self.round_dir / f"selection-{self.head()}.json")["tests"], [
            {"name": "whole_edit.py", "reason": "edited", "estimated_seconds": 7.0},
            {"name": "recent.py", "reason": "ranked", "estimated_seconds": 2.5},
            {"name": "part.py", "reason": "ranked", "estimated_seconds": 1.1},
            {"name": "linked.py", "reason": "fill", "estimated_seconds": 1.5},
        ])

    def test_missing_context_legacy_states_and_pre_selection_capture(self):
        self.edit(self.wt, "whole_edit.py", 1, "changed", commit=True)
        self.keep_times({"whole_edit.py": 1.5})
        bad = (self.loop(pending=False), self.loop(commit=False), self.loop(pending_rnd=None),
               self.loop(head="deadbeef"), self.loop(head="../" + "a" * 37), self.loop(head="A" * 40),
               self.loop(run_id=None), self.loop(rnd=0), self.loop(rnd=True),
               self.loop(rnd=1, pending_rnd=2), self.loop(round_dir=""))
        with patch.object(land, "red_tests", return_value=()):
            for lp in bad:
                self.assertEqual(round_tests.chosen(lp), (LINE, ["whole_edit.py"]))
        self.assertFalse(self.round_dir.exists())
        lp = self.loop()
        with (patch.object(history, "round_audit",
                           side_effect=lambda *_: (lp.state.pop("review_pending", None) and {}, [])),
              patch.object(land, "red_tests", return_value=())):
            self.assertEqual(round_tests.chosen(lp), (LINE, ["whole_edit.py"]))
        self.assertEqual(strict_json(self.round_dir / f"selection-{self.head()}.json")["head_sha"],
                         self.head())

    def test_empty_proposals_preserved_and_no_times_never_invented(self):
        self.edit(self.wt, "whole_edit.py", 1, "changed", commit=True)
        with patch.object(land, "red_tests", return_value=()):
            self.assertIsNone(round_tests.chosen(self.loop()))
        self.assertFalse(self.round_dir.exists())
        self.keep_times({"whole_edit.py": 2.0})
        with patch.object(land, "red_tests", return_value=("whole_edit.py",)):
            self.assertIsNone(round_tests.chosen(self.loop()))
        data = strict_json(self.round_dir / f"selection-{self.head()}.json")
        self.assertEqual((data["tests"], data["budget_seconds"]), ([], 300))

    def test_receipt_fit_requires_every_observation_and_even_empty_omissions(self):
        from agentkit import verification_selection
        from copy import deepcopy

        context = round_tests._review(self.loop())
        path, repo = context[0], "repoid123456"
        edited = [("梅.t", "edited", None), ("梅.t", "ranked", 4)]
        ranked = [("a.t", "ranked", 1), ("a.t", "fill", 2), ("b.t", "ranked", 0)]
        panels = dict(path_matches=[dict(name="通知.t", estimated_seconds=1.5)],
                      argument_matches=["arg.t"], message_matches=["msg.t"],
                      assignment_matches=[], second_matches=None)
        for rows, fields, omissions in ((edited, {}, []), (edited + ranked, panels, [1, 2])):
            path.unlink(missing_ok=True)
            round_tests._publish(context, -sys.float_info.max, repo, SHARDED, rows,
                                 lambda: fields, lambda _: omissions)
            full = path.read_bytes()
            self.assertEqual(strict_json(path)["shadow_omissions"], omissions)
            original = deepcopy((rows, fields))
            with (patch.object(os.path, "lexists") as exists,
                  patch.object(round_tests.tempfile, "NamedTemporaryFile") as write,
                  patch.object(round_tests, "_now") as clock):
                for limit, expected in ((len(full), True), (len(full) - 1, False), (1, False)):
                    with patch.object(verification_selection, "RECEIPT", limit):
                        self.assertIs(round_tests.fits_receipt(context, repo, SHARDED, rows, fields), expected)
                for call in (exists, write, clock):
                    call.assert_not_called()
            self.assertEqual((rows, fields), original)
            self.assertEqual(path.read_bytes(), full)

    def test_receipt_fit_respects_the_writer_dropping_an_unselected_module(self):
        from agentkit import verification_selection

        context = round_tests._review(self.loop())
        path, repo = context[0], "repoid123456"
        rows = [("梅" * 30 + ".t", "edited", 3)]
        fields = dict(coedit_matches=["other.t"], module_matches=["other.t"])

        def publish():
            round_tests._publish(context, -sys.float_info.max, repo, SHARDED, rows,
                                 lambda: fields, lambda _: [])
            return strict_json(path)

        self.assertIn("module_matches", publish())
        # At the compact size the writer drops the unselected reader before trying compact JSON.
        with patch.object(verification_selection, "RECEIPT", path.stat().st_size):
            path.unlink()
            self.assertFalse(round_tests.fits_receipt(context, repo, SHARDED, rows, fields))
            self.assertFalse(path.exists())
            self.assertNotIn("module_matches", publish())

    def test_a_retry_does_not_replace_a_receipt_moved_during_selection(self):
        self.edit(self.wt, "whole_edit.py", 1, "v1", commit=True)
        self.keep_times({"whole_edit.py": 1.5})
        path = self.round_dir / f"selection-{self.head()}.json"

        def move(*_):
            path.rename(path.with_suffix(".first"))
            return []

        with patch.object(land, "red_tests", return_value=()):
            self.assertEqual(round_tests.chosen(self.loop()), (LINE, ["whole_edit.py"]))
            first = path.read_bytes()
            with patch.object(round_tests, "_ranked", move):
                self.assertEqual(round_tests.chosen(self.loop()), (LINE, ["whole_edit.py"]))
            self.assertEqual(path.with_suffix(".first").read_bytes(), first)
            self.assertFalse(path.exists())

    def test_same_head_retry_cleanup_error_and_changed_head(self):
        self.edit(self.wt, "whole_edit.py", 1, "v1", commit=True)
        self.keep_times({"whole_edit.py": 1.5})
        head1 = self.head()
        with (patch.object(land, "red_tests", return_value=()),
              patch.object(round_tests.os, "unlink", side_effect=PermissionError("locked"))):
            self.assertEqual(round_tests.chosen(self.loop(head=head1)), (LINE, ["whole_edit.py"]))
        first = (self.round_dir / f"selection-{head1}.json").read_text(encoding="utf-8")
        self.keep_times({"whole_edit.py": 9.5})
        with (patch.object(round_tests, "_now", return_value=NOW + 60),
              patch.object(round_tests.os.path, "lexists", return_value=False),
              patch.object(land, "red_tests", return_value=())):
            self.assertEqual(round_tests.chosen(self.loop(head=head1)), (LINE, ["whole_edit.py"]))
        self.assertEqual((self.round_dir / f"selection-{head1}.json").read_text(encoding="utf-8"), first)
        self.edit(self.wt, "dot_edit.py", 1, "v2", commit=True)
        head2 = self.head()
        self.keep_times({"whole_edit.py": 9.5, "dot_edit.py": 3.0})
        with patch.object(land, "red_tests", return_value=()):
            self.assertEqual(round_tests.chosen(self.loop(head=head2)),
                             (LINE, ["dot_edit.py", "whole_edit.py"]))
        self.assertEqual((self.round_dir / f"selection-{head1}.json").read_text(encoding="utf-8"), first)
        self.assertEqual(strict_json(self.round_dir / f"selection-{head2}.json")["head_sha"], head2)

    def test_broken_storage_unsupported_numbers_and_no_history_db(self):
        self.edit(self.wt, "whole_edit.py", 1, "changed", commit=True)
        self.keep_times({"whole_edit.py": 1.5})
        self.assertFalse((config.STATE / "history.db").exists())
        blocker, ro_dir = self.root / "not-a-dir", self.root / "ro-dir"
        blocker.write_text("file")
        ro_dir.mkdir()
        os.chmod(ro_dir, 0o500)
        self.addCleanup(os.chmod, ro_dir, 0o700)
        with patch.object(land, "red_tests", return_value=()):
            for target in (blocker, ro_dir):
                self.assertEqual(round_tests.chosen(self.loop(round_dir=target)),
                                 (LINE, ["whole_edit.py"]))
        with (patch.object(land, "red_tests", return_value=()),
              patch.object(round_tests.os, "link", side_effect=PermissionError("denied"))):
            self.assertEqual(round_tests.chosen(self.loop()), (LINE, ["whole_edit.py"]))
        self.assertEqual(list(self.round_dir.iterdir()), [])
        inf_times = json.dumps({"whole_edit.py": float("inf")}, allow_nan=True)
        with (patch.object(round_tests, "_now", return_value=float("nan")),
              patch.object(land, "red_tests", return_value=())):
            self.assertEqual(round_tests.chosen(self.loop()), (LINE, ["whole_edit.py"]))
        self.assertEqual(list(self.round_dir.iterdir()), [])
        receipt = self.round_dir / f"selection-{self.head()}.json"
        for line in (LINE, SHARDED):
            with (patch.object(round_tests.gitcall, "declared_suite", return_value=line),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", inf_times)),
                  patch.object(history, "round_audit", return_value=({}, [])),
                  patch.object(land, "red_tests", return_value=())):
                self.assertEqual(round_tests.chosen(self.loop()), (line, ["whole_edit.py"]))
            self.assertEqual(strict_json(receipt)["tests"], [
                {"name": "whole_edit.py", "reason": "edited", "estimated_seconds": None}])
            receipt.unlink()
        self.assertFalse((config.STATE / "history.db").exists())

    def _commit(self, files, msg):
        for rel, body in files.items():
            path = self.wt / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        self.git(self.wt, "add", ".")
        self.git(self.wt, "commit", "-qm", msg)

    def _lost_import(self, *readers):
        self._commit({"AGENTS.md": f"---\ntests: {SHARDED}\n---\n", "helper.py": "TITLE = 1\nNEXT = 2\n",
                      **dict.fromkeys(readers, "from helper import TITLE\nassert TITLE\n")}, "readers")
        self.base = self.head()
        self._commit({"helper.py": "NEXT = 2\n", "whole_edit.py": "pass\npass\n",
                      "added.py": "pass\n"}, "drop TITLE")
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        self.enterContext(patch.object(land, "red_tests", return_value=()))
        return self.round_dir / f"selection-{self.head()}.json"

    def test_removed_reference_required_after_fill_on_every_selection(self):
        path = self._lost_import("reader.py")
        self.keep_times({"helper.py": 5, "limit.py": round_tests.LONGEST - 1, "part.py": 1, "reader.py": 2})
        ordinary = ["helper.py", "limit.py", "part.py"]

        def check(expected):
            line, got = round_tests.chosen(self.loop())
            self.assertEqual((line, list(got), got.fill), (SHARDED, expected, {"part.py"}))

        with patch.object(os, "link", side_effect=PermissionError):
            check([*ordinary, "reader.py"])
        self.assertFalse(path.exists())
        v = verification_patterns
        with (patch.object(v, "matches", wraps=v.matches) as scan,
              patch.object(v, "removed_references", wraps=v.removed_references) as narrow,
              patch.object(verification_coedit, "matches", return_value=[]) as coedit,
              patch.object(round_tests, "_path_matches", return_value=[]) as paths):
            for attempt in (1, 2):
                check([*ordinary, "reader.py"])
                self.assertEqual((scan.call_count, narrow.call_count), (attempt, attempt))
            self.assertEqual((coedit.call_count, paths.call_count), (1, 1))
        saved = strict_json(path)
        self.assertEqual(saved["removed_reference_matches"], ["reader.py"])
        self.assertEqual([item["name"] for item in saved["tests"]], [*ordinary, "reader.py"])
        self.assertEqual(saved["tests"][-1],
                         dict(name="reader.py", reason="removed_reference", estimated_seconds=2))
        for read in ("matches", "removed_references"):
            with patch.object(v, read, side_effect=OSError):
                check(ordinary)
            with patch.object(v, read, side_effect=record.StopRequested("stop")):
                self.assertRaises(record.StopRequested, round_tests.chosen, self.loop())
        self.assertEqual(strict_json(path), saved)

    def test_removed_reference_cost_is_bounded_by_shortest_positive_exact_edit_and_longest(self):
        path = self._lost_import("reader.py")
        limit = round_tests.LONGEST
        for helper, other, cost, take in ((5, 2, 2, True), (5, 2, 2.001, False), (5, 0, 5, True),
                                          (0, 0, 1, False), (float("inf"), 0, 1, False),
                                          (400, 500, limit, True), (400, 500, limit + 1, False)):
            with self.subTest(helper=helper, other=other, cost=cost):
                self.times = {"helper.py": helper, "whole_edit.py": other, "added.py": 0.1,
                              "limit.py": limit, "reader.py": cost}
                got, saved = self._receipt(self.head())
                ordinary = ["added.py", "helper.py", "whole_edit.py", "limit.py"]
                self.assertEqual(got, ordinary + (["reader.py"] if take else []))
                if helper != float("inf"):
                    self.assertEqual(saved["removed_reference_matches"], ["reader.py"])
                path.unlink()

    def test_removed_reference_requires_one_supported_regular_uncovered_file(self):
        path = self._lost_import("dir/reader.py", "second.py", "bad:name", "bad name", "bad\\name")
        reader = "dir/reader.py"
        ordinary = ["helper.py", "limit.py"]
        self.times = {"helper.py": 5, "limit.py": round_tests.LONGEST, reader: 2, "second.py": 9}
        got, saved = self._receipt(self.head())
        self.assertEqual(got, ordinary)
        self.assertEqual(saved["removed_reference_matches"], [reader, "second.py"])
        del self.times["second.py"]
        self.assertEqual(self._receipt(self.head())[0], [*ordinary, reader])
        self.assertEqual(strict_json(path), saved)
        del self.times[reader]
        for name in ("bad:name", "bad name", "bad\\name", "./" + reader, reader + "::one"):
            self.times[name] = 2
            self.assertEqual(self._receipt(self.head())[0], ordinary)
            del self.times[name]
        self.times[reader] = 2
        folder = self.wt / "dir"
        folder.rename(self.wt / "other")
        folder.symlink_to("other")
        self.assertEqual(self._receipt(self.head())[0], ordinary)
        folder.unlink()
        folder.mkdir()
        file = self.wt / reader
        self.assertEqual(self._receipt(self.head())[0], ordinary)
        file.symlink_to("../other/reader.py")
        self.assertEqual(self._receipt(self.head())[0], ordinary)
        file.unlink()
        file.mkdir()
        self.assertEqual(self._receipt(self.head())[0], ordinary)

    def test_removed_reference_respects_review_target_repair_and_case_coverage(self):
        (self.wt / "c#").mkdir()
        alias = "c#/alias.py"
        (self.wt / alias).symlink_to("../reader.py")
        self._lost_import("reader.py")
        self.keep_times({"helper.py": 5, "limit.py": round_tests.LONGEST, "reader.py": 2})
        ordinary = ["helper.py", "limit.py"]
        for lp in (self.loop(pending=False), self.loop(pending_rnd=2), self.loop(run_id=None)):
            self.assertEqual(round_tests.chosen(lp), (SHARDED, ordinary))
        with patch.object(gitcall, "declared_suite", return_value=LINE):
            self.assertEqual(round_tests.chosen(self.loop()), (LINE, ordinary))
        for case in ("reader.py::case", "reader.py#beta", alias + "::case", alias + "#beta"):
            with patch.object(land, "red_tests", return_value=[case]):
                self.assertEqual(round_tests.chosen(self.loop()), (SHARDED, ordinary))
            lp = self.loop()
            lp.state["waiting_on"] = dict(fixed=True, fix=dict(command=SHARDED, excused=[case]))
            self.assertEqual(round_tests.chosen(lp), (SHARDED, ordinary))
        self.keep_times({"limit.py": round_tests.LONGEST - 2})
        _, got = round_tests.chosen(self.loop())
        self.assertEqual((list(got), got.fill), ([*ordinary, "reader.py"], {"reader.py"}))
        for case in ("reader.py::case", alias + "::case"):
            self.times = {"helper.py": 5, "limit.py": round_tests.LONGEST - 1, "reader.py": 2, case: 1}
            got, _ = self._receipt(self.head())
            self.assertEqual((list(got), got.fill), ([*ordinary, case], {case}))

    def test_removed_reference_matches_freeze_extra_readers_in_reference_order(self):
        source = "from helper import TITLE\n"
        self._commit({**dict.fromkeys(("recent.py", "part.py", "dot.py", "z.py", "a.py", "changed.py"), source),
                      "still.py": "from helper import NEXT\n", "helper.py": "NEXT = 1\n"}, "target")
        target = self.head()
        self._commit({"helper.py": "TITLE = 1\nNEXT = 2\n"}, "round base")
        self.base = self.head()
        self.keep_times({"helper.py": 5, "part.py::one": 1, "recent.py": 2, "limit.py": 297,
                         "./dot.py": 3, "part.py": 4, "z.py": 5, "still.py": 6, "changed.py": 7, "a.py": 8})
        self._commit({"helper.py": "NEXT = 2\n", "changed.py": source + "pass\n"}, "reviewed")
        head = self.head()
        self._commit({"helper.py": "TITLE = 3\nNEXT = 2\n", "changed.py": source}, "later checkout")
        (self.wt / "z.py").write_text("pass\n")
        ranked = ["part.py::one", "recent.py", "limit.py"]
        with (patch.object(land, "red_tests", return_value=()),
              patch.object(round_tests, "_ranked", return_value=ranked),
              patch.object(verification_history, "root", wraps=verification_history.root) as root):
            for _ in range(2):
                self.assertEqual(round_tests.chosen(self.loop(head=head, target=target)),
                                 (LINE, ["helper.py", *ranked]))
            self.assertEqual([call.args for call in root.call_args_list], [(self.wt, self.base), (self.wt, head)])
        data = strict_json(self.round_dir / f"selection-{head}.json")
        self.assertEqual(data["reference_matches"],
                         ["recent.py", "./dot.py", "part.py", "z.py", "still.py", "changed.py", "a.py"])
        self.assertEqual(data["removed_reference_matches"], ["z.py", "a.py"])

    def test_removed_reference_matches_need_both_exact_inputs_before_reading_trees(self):
        self._commit({"helper.py": "TITLE", "reader.py": "helper TITLE", "bad#1": "TITLE"}, "prior")
        self.base = self.head()
        self._commit({"helper.py": "", "bad#1": "", "added.py": "TITLE"}, "change")
        with (patch.object(verification_history, "root") as root,
              patch.object(verification_patterns, "removed_references") as narrow,
              patch.object(verification_coedit, "matches", return_value=[]),
              patch.object(round_tests, "_ranked", return_value=["limit.py"])):
            for idx, times in enumerate(({"helper.py": 1}, {"helper.py": 1, "./reader.py": 2},
                                         {"./helper.py": 1, "added.py": 1, "bad#1": 1, "reader.py": 2},
                                         {"helper.py": 1, "reader.py": 0})):
                self.times = times | {"limit.py": 300}
                # Sharded reviews can also need the trees for the argument trial.
                _, data = self._receipt(str(idx) * 40, line=LINE)
                self.assertNotIn("removed_reference_matches", data)
            root.assert_not_called()
            narrow.assert_not_called()

    def test_removed_reference_observation_fails_locally_and_propagates_stops(self):
        self._commit({"helper.py": "TITLE", "reader.py": "helper TITLE\n'*.py'"}, "prior")
        self.base = self.head()
        self._commit({"helper.py": "NEXT"}, "change")
        self.times = {"helper.py": 1, "reader.py": 301}
        head = self.head()
        path = self.round_dir / f"selection-{head}.json"
        chosen, whole = self._receipt(head)
        self.assertEqual(whole.pop("removed_reference_matches"), ["reader.py"])
        path.unlink()
        for module, method in ((verification_history, "root"), (verification_patterns, "removed_references")):
            for failure in (Mock(return_value=None), Mock(side_effect=RuntimeError), Mock(return_value=[])):
                with patch.object(module, method, failure):
                    self.assertEqual(self._receipt(head), (chosen, whole))
                path.unlink()
            for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
                with patch.object(module, method, side_effect=stop):
                    self.assertRaises(type(stop), self._receipt, head)
                self.assertFalse(path.exists())

    def _call_review(self):
        first = "fixture\nclock.start()\n"
        second = "fixture\nclock::stop()\n"
        self._commit({"fixture.t": "LOST", "clock.lib": "old", "one.t": first, "two.t": second,
                      "both.t": first + second, "lost.t": "fixture LOST", "alert.t": "pass",
                      "reader.t": "read('clock')"}, "readers")
        self.base = self.head()
        self._commit({"fixture.t": "NEXT", "clock.lib": "export const time = 0"}, "review")
        self.times = {"fixture.t": 5, "one.t": round_tests.LONGEST - 1, "two.t": 6,
                      "part.py": 1, "both.t": 5}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["one.t"]))
        return self.head()

    def test_call_reference_keeps_fill_and_retries_with_fresh_evidence_and_the_first_receipt(self):
        head = self._call_review()
        ordinary = ["fixture.t", "one.t", "part.py"]
        v = verification_patterns
        with (patch.object(v, "call_references", wraps=v.call_references) as calls,
              patch.object(verification_coedit, "edits", wraps=verification_coedit.edits) as edits):
            chosen, saved = self._receipt(head)
            self.assertEqual((list(chosen), chosen.fill), ([*ordinary, "both.t"], {"part.py"}))
            self.assertEqual(saved["call_matches"], ["both.t"])
            self.assertEqual(saved["tests"][-1],
                             dict(name="both.t", reason="call_reference", estimated_seconds=5))
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertEqual((edits.call_count, calls.call_count), (2, 2))
            self.times["both.t"] = 5.001
            self.assertEqual(self._receipt(head), (ordinary, saved))
            # The argument reader still needs the edits above the call reader's cap.
            self.assertEqual((edits.call_count, calls.call_count), (3, 2))
        self.times["both.t"] = 5
        with patch.object(v, "call_references", side_effect=RuntimeError):
            self.assertEqual(self._receipt(head), (ordinary, saved))
        for stop in (gitcall.Stopped("stop"), record.StopRequested("stop")):
            with patch.object(v, "call_references", side_effect=stop):
                self.assertRaises(type(stop), self._receipt, head)

    def test_removed_reference_has_priority_and_a_missing_signal_leaves_the_other_usable(self):
        head = self._call_review()
        self.times.update({"lost.t": 5, "reader.t": 1, "alert.t": 10})
        rows = self._solo_history((("alert.t", 2),))
        self.enterContext(patch.object(history, "round_audit", return_value=({}, rows)))
        v = verification_patterns
        with patch.object(v, "call_references", wraps=v.call_references) as calls:
            chosen, saved = self._receipt(head)
            self.assertEqual(chosen, ["fixture.t", "one.t", "part.py", "lost.t"])
            self.assertEqual(saved["tests"][-1]["reason"], "removed_reference")
            self.assertEqual(saved["call_matches"], ["both.t"])
            self.assertEqual(saved["module_matches"], ["reader.t"])
            self.assertEqual(saved["solo_matches"], ["alert.t"])
            self.assertEqual(self._receipt(head), (chosen, saved))
            calls.assert_called_once()
        with patch.object(v, "removed_references", side_effect=RuntimeError):
            self.assertEqual(self._receipt(head), ([*chosen[:-1], "both.t"], saved))
            with patch.object(v, "call_references", side_effect=RuntimeError):
                self.assertEqual(self._receipt(head), ([*chosen[:-1], "reader.t"], saved))
                with patch.object(v, "module_references", side_effect=RuntimeError):
                    self.assertEqual(self._receipt(head), ([*chosen[:-1], "alert.t"], saved))

    def test_call_reference_retry_can_publish_missing_repair_alerts(self):
        head = self._call_review()
        self.times["alert.t"] = 1
        first, saved = self._receipt(head)
        self.assertEqual(first, ["fixture.t", "one.t", "alert.t", "both.t"])
        self.assertEqual(saved["tests"][2]["reason"], "fill")
        chosen, updated = self._receipt(head, waiting_on={"fixed": True})
        self.assertEqual(chosen, first)
        self.assertEqual(updated["tests"][2]["reason"], "repair_batch_alert")
        self.assertEqual(updated["tests"][-1], saved["tests"][-1])
        self.assertEqual(updated["call_matches"], ["both.t"])

    def test_call_reference_retry_keeps_the_reviewed_cost_limit_after_a_revert(self):
        self._call_review()
        self.times["whole_edit.py"] = 2
        self._commit({"whole_edit.py": "changed"}, "shorter edit")
        head = self.head()
        chosen, saved = self._receipt(head)
        self.assertEqual(saved["call_matches"], ["both.t"])
        self.assertEqual(chosen, ["fixture.t", "whole_edit.py", "one.t", "part.py"])
        self._commit({"whole_edit.py": "pass\n"}, "restore shortest edit")
        v = verification_patterns
        with patch.object(v, "call_references", wraps=v.call_references) as calls:
            self.assertEqual(self._receipt(head), (["fixture.t", "one.t", "part.py"], saved))
            calls.assert_not_called()
        self.times["both.t"] = 2
        self.assertEqual(self._receipt(head), (["fixture.t", "one.t", "part.py", "both.t"], saved))

    def test_reviewed_mode_changes_limit_call_selection_but_leave_call_matches_intact(self):
        self._call_review()
        self.times["whole_edit.py"] = 2
        ordinary = ["fixture.t", "one.t", "part.py"]
        for name in ("whole_edit.py", "both.t"):
            with self.subTest(changed=name):
                (self.wt / name).chmod(0o755)
                self._commit({}, "make executable")
                head = self.head()
                chosen, saved = self._receipt(head)
                self.assertIn(name, chosen)
                (self.wt / name).chmod(0o644)
                self._commit({}, "restore mode")
                self.assertEqual(self._receipt(head), (ordinary, saved))
                (self.round_dir / f"selection-{head}.json").unlink()
                chosen, observed = self._receipt(head)
                self.assertEqual(chosen, ordinary)
                self.assertEqual(observed["call_matches"], ["both.t"])

    def test_call_retry_skips_blobs_without_two_unchanged_readers_and_a_module_identifier(self):
        peer = "fixture\nclock.start()\n"
        self._commit({"fixture.t": "old", "clock.lib": "old", "clock-api.lib": "old"}, "sources")
        self._commit({"peer.t": peer, "both.t": peer + "clock.stop()"}, "readers without coedits")
        self.base = self.head()
        self._commit({"fixture.t": "new", "clock.lib": "new", "peer.t": "changed"}, "one reader")
        single = self.head()
        self.git(self.wt, "rm", "-q", "peer.t")
        self._commit({}, "remove peer")
        deleted = self.head()
        self._commit({"clock.lib": "old", "clock-api.lib": "new", "peer.t": peer}, "no module identifier")
        self.times = {"fixture.t": 5, "peer.t": 6, "both.t": 5, "limit.py": round_tests.LONGEST}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        v = verification_patterns
        for head in (single, deleted, self.head()):
            chosen, saved = self._receipt(head)
            self.assertEqual(saved["reference_matches"], ["both.t", "peer.t"])
            self.assertNotIn("call_matches", saved)
            with (patch.object(v, "argument_matcher", return_value=None),
                  patch.object(v, "message_matcher", return_value=None),
                  patch.object(v, "expanded_message_matcher", return_value=None),
                  patch.object(v, "_lookup", wraps=v._lookup) as reads):
                self.assertEqual(self._receipt(head), (chosen, saved))
            for read in reads.call_args_list:
                self.assertTrue({"clock.lib", "clock-api.lib"}.isdisjoint(read.args[3]))

    def test_call_matches_include_chosen_peers_but_only_observe_an_extra_winner_once(self):
        common = "import fixture\nclock.start()\n"
        full = common + "clock::stop()\nfixture LOST\n"
        self._commit({"fixture.t": "LOST", "clock.lib": "old", "small.t": common,
                      "full.t": full, "changed.t": full}, "readers")
        self.base = self.head()
        self._commit({"fixture.t": "NEXT", "clock.lib": "new", "changed.t": "other"}, "review")
        head = self.head()
        self._commit({"changed.t": full}, "later checkout")
        (self.wt / "full.t").write_text("nothing here")
        self.times = {"fixture.t": 2, "./small.t": round_tests.LONGEST, "full.t": 3, "changed.t": 1}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["./small.t"]))
        path = self.round_dir / f"selection-{head}.json"
        v = verification_patterns
        with (patch.object(v, "call_references", wraps=v.call_references) as calls,
              patch.object(v, "removed_references", wraps=v.removed_references) as removed):
            chosen, saved = self._receipt(head)
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertEqual((calls.call_count, removed.call_count), (1, 2))
        self.assertEqual(chosen, ["fixture.t", "./small.t"])
        self.assertEqual([item["name"] for item in saved["tests"]], chosen)
        self.assertEqual(saved["reference_matches"], ["changed.t", "full.t", "./small.t"])
        for field, read in (("call_matches", "call_references"),
                            ("removed_reference_matches", "removed_references")):
            path.unlink()
            without = saved.copy()
            self.assertEqual(without.pop(field), ["full.t"])
            with patch.object(v, read, side_effect=RuntimeError):
                self.assertEqual(self._receipt(head), (chosen, without))
        path.unlink()
        for stop in (gitcall.Stopped("stop"), record.StopRequested("stop")):
            with patch.object(v, "call_references", side_effect=stop):
                self.assertRaises(type(stop), self._receipt, head)
        self.times["full.t"] = 2
        got, saved = self._receipt(head)
        self.assertEqual(got, [*chosen, "full.t"])
        self.assertEqual(saved["removed_reference_matches"], ["full.t"])
        self.assertNotIn("call_matches", saved)

    def test_call_matches_classify_reviewed_edits_by_timed_file_even_after_reverts(self):
        common = "fixture\nclock.start()\n"
        self._commit({"fixture.t": "old", "clock.lib": "old", "timer.lib": "old", "tests/clock.t": "old",
                      "small.t": common + "timer.reset()", "full.t": common + "clock.stop()"}, "base")
        self.base = self.head()
        self._commit({"fixture.t": "new", "clock.lib": "new"}, "one module")
        cover = self.head()
        self._commit({"timer.lib": "new"}, "disjoint calls")
        split = self.head()
        self._commit({"timer.lib": "old", "tests/clock.t": "new"}, "ambiguous clock")
        clash = self.head()
        self._commit({"tests/clock.t": "old"}, "revert second clock")
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))

        def check(head, fixture, clock, expected):
            self.times = {fixture: 2, clock: 3, "small.t": 301, "full.t": 302, "limit.py": 300}
            _, saved = self._receipt(head)
            self.assertEqual(saved["reference_matches"], ["small.t", "full.t"])
            self.assertEqual(saved.get("call_matches", []), expected)
            (self.round_dir / f"selection-{head}.json").unlink()

        check(split, "fixture.t", "tests/clock.t", [])
        for label in ("./{}", "{}::case"):
            check(cover, label.format("fixture.t"), "tests/clock.t", ["full.t"])
            check(clash, "fixture.t", label.format("tests/clock.t"), [])
        self._commit({"fixture.t": "old"}, "revert fixture too")
        check(cover, "fixture.t", "tests/clock.t", ["full.t"])

    def test_call_matches_recognize_timed_modules_and_chosen_readers_by_normalized_path(self):
        common = "fixture\nclock.start()\n"
        self._commit({"tests/fixture.t": "old", "tests/clock.t": "old",
                      "small.t": common, "tests/full.t": common + "clock.stop()"}, "base")
        self.base = self.head()
        self._commit({"tests/fixture.t": "new", "tests/clock.t": "new"}, "review")
        head = self.head()
        self.enterContext(patch.object(round_tests, "_ranked", return_value=[]))
        for alias in ("tests//clock.t", "tests/./clock.t", "tests//full.t", "tests/./full.t::case"):
            with self.subTest(alias=alias):
                self.times = {"tests/fixture.t": 2, "small.t": 301, "tests/full.t": 302, alias: 3}
                chosen, saved = self._receipt(head)
                self.assertIn(alias, chosen)
                self.assertEqual(saved["reference_matches"], ["small.t", "tests/full.t"])
                self.assertNotIn("call_matches", saved)
            (self.round_dir / f"selection-{head}.json").unlink()

    def test_call_references_need_a_unique_cover_of_distinct_qualified_pairs(self):
        first = "fixture\nclock.start()\n"
        second = "fixture\ntimer::start \t()\n"
        both = first + second
        readers = {"one": first * 4, "two": second, "all": both, "tie": both,
                   "partial": "1fixture fixtures _fixture Fixture\nclock.other()",
                   "invalid": "fixture\n1clock.other() clock .other() clock. other() clock.other\n("
                              " clock.go() clock.value clock.1other() fixture.other()",
                   "binary": both + "\0", "changed": both}
        edits = ["fixture.t", "src/clock.lib", "timer.rs"]
        self._commit({**readers, **dict.fromkeys(edits, "old")}, "before")
        before = self.git(self.wt, "write-tree")
        self._commit({"changed": "new", "added": both, **dict.fromkeys(edits, "new")}, "after")
        after = self.git(self.wt, "write-tree")
        v = verification_patterns

        def probe(*paths, changed=edits):
            return v.call_references(self.wt, before, after, changed, {"fixture.t"}, list(paths))

        noise = ["partial", "invalid", "binary", "changed", "added"]
        self.assertEqual(probe("one", "two", "all", *noise), ["all"])
        self.assertEqual(probe("all", "all", *noise), [])
        self.assertEqual(probe("one", "two"), [])
        self.assertEqual(probe("one", "all", "tie"), [])
        self.assertEqual(probe("one", "all", changed=[*edits, "src/timer.py"]), [])
        self.assertEqual(probe("one", "all", changed=[*edits, "fixture.py"]), [])
        for limit in ("MAX_COMBINATIONS", "MAX_CHANGED", "MAX_OUTPUT", "MAX_CHANGE_BYTES"):
            with patch.object(v, limit, 1):
                self.assertIsNone(probe("one", "all"))

    def test_removed_references_pair_whole_names_per_edited_file_and_reader_line(self):
        readers = {
            "test.py": "from helper import TITLE\n", "a.js": "// TITLE\rhelper",
            "split": "helper\nTITLE\n", "still": "helper COST", "self": "helper helper",
            "case": "Helper TITLE\nhelper title", "parts": "helper2 TITLE\nhelper 1TITLE TITLE_more",
            "other": "helper BONUS\nextra TITLE", "short": "helper ID", "digits": "helper COUNT",
            "changed": "helper TITLE", "removed": "helper TITLE", "binary": "helper TITLE\n\0",
            "listed": "helper TITLE",
        }
        source = "tests/helper.py"
        self._commit({**readers, source: "helper TITLE COST COST ID 1COUNT", "extra.rs": "BONUS"}, "readers")
        before = self.git(self.wt, "write-tree")
        (self.wt / "removed").unlink()
        self._commit({source: "COST", "extra.rs": "TITLE", "changed": "helper TITLE again",
                      "added": "helper TITLE"}, "drop names")
        after = self.git(self.wt, "write-tree")
        (self.wt / "test.py").write_text("nothing here")
        self.git(self.wt, "replace", before, after)
        edited = [source, source, "extra.rs", "listed"]
        proposed = [*readers, "test.py", "added", "missing"]
        probe = verification_patterns.removed_references
        with patch.object(verification_patterns, "_LOOKUP_BATCH", 2):
            self.assertEqual(probe(self.wt, before, after, edited, proposed), ["test.py", "a.js"])
        self.assertEqual(probe(self.wt, before, after, edited + ["absent/helper.go"], proposed), [])
        self.assertEqual(probe(self.wt, after, before, [source], proposed), [])

    def test_removed_references_need_regular_text_at_both_trees(self):
        (self.wt / "link").symlink_to("source LOST")
        self._commit({"source": "LOST", "gone": "LOST", "raw": "LOST\0", "data": "LOST",
                      "alias": "LOST", "read": "gone LOST\nraw LOST\ndata LOST\nalias LOST",
                      "dir/test": "source LOST"}, "original")
        before = self.git(self.wt, "write-tree")
        (self.wt / "gone").unlink()
        (self.wt / "alias").unlink()
        (self.wt / "alias").symlink_to("source")
        self._commit({"source": "", "raw": "", "data": "\0", "new": "LOST"}, "edit")
        after = self.git(self.wt, "write-tree")
        self.assertEqual(verification_patterns.removed_references(
            self.wt, before, after, ["source", "gone", "raw", "data", "alias", "new"],
            ["link", "read", "dir", "dir/test"]), ["dir/test"])

    def test_removed_references_decline_bad_requests_unknown_reads_and_excess(self):
        self._commit({"source": "LOST", "first": "source LOST", "second": "source LOST"}, "shared")
        before = self.git(self.wt, "write-tree")
        self._commit({"source": ""}, "drop")
        after = self.git(self.wt, "write-tree")
        v = verification_patterns
        def probe(edited=["source"], readers=["second", "first"], left=before, right=after):
            return v.removed_references(self.wt, left, right, edited, readers)
        for bad in (None, "source", [None], ["./source"], ["../source"], ["a//b"], ["/source"],
                    ["source::case"], ["bad\0"], ["é" * 2049]):
            self.assertIsNone(probe(edited=bad))
            self.assertIsNone(probe(readers=bad))
        for bad in (None, "HEAD", self.head(), before[:12], "0" * 40, "1" * 40, "2" * 64):
            self.assertIsNone(probe(left=bad))
            self.assertIsNone(probe(right=bad))
        self.assertIsNone(probe(edited=["source"] * (v.MAX_CHANGED + 1)))
        self.assertIsNone(probe(readers=["first"] * (v.MAX_OUTPUT + 1)))
        size = len("LOST") + 2 * len("source LOST")
        with patch.object(v, "MAX_CHANGE_BYTES", size), patch.object(v, "_read_blobs", wraps=v._read_blobs) as read:
            self.assertEqual(probe(), ["second", "first"])
            self.assertEqual(sum(len(call.args[1]) for call in read.call_args_list), 3)
        with patch.object(v, "MAX_CHANGE_BYTES", size - 1), patch.object(v, "_read_blobs", side_effect=AssertionError):
            self.assertIsNone(probe())
        with patch.object(v, "MAX_COMBINATIONS", 1):
            self.assertIsNone(probe())
        for method in ("_blob_sizes", "_read_blobs"):
            with patch.object(v, method, return_value=None):
                self.assertIsNone(probe())
        for exc in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(v, "_read_blobs", side_effect=exc):
                self.assertRaises(type(exc), probe)

    def test_impact_counts_frequency_shifts_per_path_in_protected_blobs(self):
        removed = os.fsdecode(b"legacy_\xe9.old")
        tests = {"repeat": "DROP", "move": "moved", "single": "fresh " * 20,
                 "deleted": "answer", "unchanged": "steady", "binary": "\0fresh",
                 "guard": "rare_check('*.old')", "noise": "noise", "length": "ab " + "x" * 108}
        self._commit({**tests, removed: "Rare__Answer moved", "unpriced": "answer",
                      "src": "steady drop drop drop drop"}, "seed identifiers")
        before = self.git(self.wt, "write-tree")
        (self.wt / removed).unlink()
        self._commit({"src": "drop STEADY fresh ab " + "x" * 108, "new": "moved",
                      "data": "noise\0"}, "change counts")
        after = self.git(self.wt, "write-tree")
        for path in (*tests, "src", "new"):
            (self.wt / path).write_text("unrelated")
        times = dict.fromkeys([*tests, removed, "./src", "new", "data"], 1.0)
        paths = gitcall.git_bytes(self.wt, "diff", "--name-only", "--no-renames", "-z", before, after)
        changed = paths.split("\0")[:-1]
        with (patch.object(verification_patterns, "_read_blobs", wraps=verification_patterns._read_blobs) as read,
              patch.object(verification_patterns, "_stems", side_effect=AssertionError)):
            result = verification_patterns.impact(self.wt, before, after, times, changed)
        self.assertEqual(result, {"patterns": ["guard"],
                                  "related": ["repeat", "move", "deleted", "single", "guard"]})
        # "new" and "move" even share the same blob.
        oids = [oid for call in read.call_args_list for oid in call.args[1]]
        self.assertEqual(len(oids), len(set(oids)))
        self.assertEqual(result["patterns"], verification_patterns.matches(self.wt, after, times, changed)["patterns"])

    def test_impact_counts_names_for_rarity_and_unique_vocabulary_for_length(self):
        tests = {"first": "half", "second": "half", "third": "half",
                 "long": "needle a b c", "short": "needle needle", "other": "none"}
        (self.wt / "link").symlink_to("first")
        self._commit(tests, "six priced files")
        before = self.git(self.wt, "write-tree")
        self._commit({"src": "half needle"}, "query")
        after = self.git(self.wt, "write-tree")
        times = dict.fromkeys([*tests, "link", "missing", "src"], 1)
        self.assertEqual(verification_patterns.impact(self.wt, before, after, times, ["src"]),
                         {"patterns": [], "related": ["short", "long"]})
        times["./first"] = times["recent.py"] = times["part.py"] = 1
        self.assertEqual(verification_patterns.impact(self.wt, before, after, times, ["src"])["related"],
                         ["short", "long", "./first", "first", "second", "third"])

    def test_impact_declines_invalid_edits_and_excess_without_swallowing_stops(self):
        self._commit({"test": "alpha beta"}, "test")
        before = self.git(self.wt, "write-tree")
        self._commit({"src": "alpha beta"}, "same content")
        after = self.git(self.wt, "write-tree")
        times = {"test": 1, "recent.py": 1, "limit.py": 1}
        args = self.wt, before, after, times, ["src"]
        self.assertEqual(verification_patterns.impact(*args)["related"], ["test"])
        for bound in ("MAX_CHANGE_BYTES", "MAX_QUERY_TERMS", "MAX_HITS", "MAX_VOCABULARY"):
            with self.subTest(bound=bound), patch.object(verification_patterns, bound, 1):
                self.assertIsNone(verification_patterns.impact(*args))
        for changed in ("src", ["src", "../bad"], ["missing"], [None]):
            self.assertIsNone(verification_patterns.impact(self.wt, before, after, times, changed))
        for exc in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(verification_patterns, "_read_blobs", side_effect=exc):
                self.assertRaises(type(exc), verification_patterns.impact, *args)

    def test_pattern_matches_proposal_ordering_exclusions_and_unrelated_paths(self):
        self._commit({
            "limit.py": '/* don\'t skip */ inventory("dir",/* match. */"example_*.js"); dup("example_*.js")\n',
            "rules/dots.py": 'check(".*")\n', "rules/plus.py": "exec(\"find . -name 'log+*.txt'\")\n",
            "rules/space.py": "exec(`find . -name 'fixture data_*.json'`)\n",
            "rules/spec_check.py": "check('specs/*.rs'); alt(`specs/*.rs`); bad('../specs/*.rs')\n",
            "rules/local_only.py": 'check("example_*.js")\n', "recent.py": 'check("example_*.js")\n',
            "part.py": 'check("example_*.js")\n', "linked.py": 'check("example_*.js")\n',
            "whole_edit.py": 'check("example_*.js")\n',
        }, "seed rules")
        self.base = self.head()
        self.keep_times({"./rules/dots.py": 0.1, "rules/plus.py": 0.15, "limit.py": 0.2,
                         "rules/spec_check.py": 0.2, "rules/space.py": 0.3, "rules/local_only.py": 0.1,
                         "recent.py": 1.0, "part.py": 0.1, "linked.py": 0.1, "whole_edit.py": 0.1})
        self._commit({"notes.txt": "unrelated\n"}, "unrelated change")
        with patch.object(land, "red_tests", return_value=()):
            initial = round_tests.chosen(self.loop())
        self.assertNotIn("pattern_matches", strict_json(self.round_dir / f"selection-{self.head()}.json"))
        self.git(self.wt, "mv", "linked.py", "moved_rule.py")
        self._commit({"specs/core.rs": "fn main() {}\n", "example_widget.js": "ok\n",
                      "rules/.editorconfig": "x\n", "rules/log+current.txt": "x\n",
                      "rules/fixture data_new.json": "{}\n", "whole_edit.py": "edited\n"}, "trigger")
        self.landed("recent-1", "recent.py", at=BEFORE)
        head = self.head()
        with patch.object(land, "red_tests", return_value=("part.py",)):
            got = round_tests.chosen(self.loop(head=head))
        rules = ["./rules/dots.py", "rules/local_only.py", "rules/plus.py", "limit.py",
                 "rules/spec_check.py", "rules/space.py"]
        self.assertCountEqual(initial[1], ["linked.py", "part.py", "whole_edit.py", "recent.py", *rules])
        self.assertEqual(got, (LINE, ["moved_rule.py", "whole_edit.py", "recent.py", *rules]))
        data = strict_json(self.round_dir / f"selection-{head}.json")
        self.assertEqual(data["pattern_matches"], ["./rules/dots.py", "rules/plus.py", "limit.py",
                                                   "rules/spec_check.py", "rules/space.py", "recent.py"])
        self.assertEqual(data["basename_matches"], ["rules/local_only.py"])

    def test_pattern_matches_target_tree_unavailable_discovery_and_stops(self):
        self._commit({"limit.py": 'check("example_*.js", whole_edit)\n'}, "target rule")
        target = self.head()
        self._commit({"recent.py": 'check("example_*.js", whole_edit)\n',
                      "late_rule.py": 'check("example_*.js")\n'}, "post-target edits")
        self.base = self.head()
        self.keep_times({"limit.py": 0.2, "recent.py": 0.1, "late_rule.py": 0.05, "whole_edit.py": 1.5})
        self._commit({"example_widget.js": "ok\n", "whole_edit.py": "changed\n"}, "change")
        (self.wt / "limit.py").write_text("pass\n")
        expected = (LINE, ["whole_edit.py", "late_rule.py", "recent.py", "limit.py"])
        with patch.object(land, "red_tests", return_value=()):
            self.assertEqual(round_tests.chosen(self.loop(target=target)), expected)
        data = strict_json(self.round_dir / f"selection-{self.head()}.json")
        self.assertEqual((data["pattern_matches"], data["reference_matches"]), (["limit.py"], ["limit.py"]))
        for head, override in (("1" * 40, patch.object(verification_patterns, "matches", side_effect=RuntimeError)),
                               ("2" * 40, patch.object(verification_patterns, "MAX_BYTES", 1))):
            with override, patch.object(land, "red_tests", return_value=()):
                self.assertEqual(round_tests.chosen(self.loop(head=head, target=target)), expected)
            data = strict_json(self.round_dir / f"selection-{head}.json")
            self.assertEqual(data["tests"][0]["name"], "whole_edit.py")
            self.assertTrue(data.keys().isdisjoint(("pattern_matches", "reference_matches")))
        for idx, exc in enumerate((record.StopRequested("stop"), gitcall.Stopped("stopped")), 3):
            with (patch.object(local_objects, "reader", side_effect=exc),
                  patch.object(land, "red_tests", return_value=())):
                self.assertRaises(type(exc), round_tests.chosen, self.loop(head=str(idx) * 40, target=target))
        class Counted(dict):
            def items(self):
                for self.seen, item in enumerate(super().items(), 1):
                    yield item
        counted = Counted((f"t{i}.py", 0.1) for i in range(10))
        with patch.object(verification_patterns, "MAX_TESTS", 2):
            self.assertIsNone(verification_patterns.matches(self.wt, "1" * 40, counted, ["a.py"]))
        self.assertLessEqual(counted.seen, 3)

    def test_reference_matches_whole_unshared_names_in_eligible_text(self):
        self._commit({
            "limit.py": "use(ledger_core, seat_rules)\n", "linked.py": "\u00e9ledger_core\u00e9\n",
            "recent.py": "import seat_rules as rules\n", "case_edit.py": "ledger_core\n",
            "part.py": "1ledger_core ledger_core2 my_ledger_core Ledger_Core\n",
            "dot_edit.py": "\0ledger_core\n", "late.py": "shared_name io two.dots dashed-name caf\u00e9\n",
        }, "readers")
        self.base = self.head()
        self.keep_times({"limit.py": 0.3, "./limit.py": 0.1, "linked.py": 0.2, "recent.py": 0.2,
                         "case_edit.py": 0.1, "part.py": 0.1, "dot_edit.py": 0.1, "late.py": 0.1})
        self._commit(dict.fromkeys(("src/ledger_core.rs", "tests/fixtures/seat_rules.py", "a/shared_name.py",
                                    "b/shared_name.sh", "io.py", "two.dots.py", "dashed-name.py",
                                    "caf\u00e9.py"), "new\n"), "untimed files")
        with patch.object(land, "red_tests", return_value=("case_edit.py",)):
            got = round_tests.chosen(self.loop())
            with patch.object(verification_patterns, "matches", return_value=None):
                self.assertEqual(round_tests.chosen(self.loop(head="1" * 40)), got)
        data = strict_json(self.round_dir / f"selection-{self.head()}.json")
        self.assertEqual(data.pop("reference_matches"), ["./limit.py", "linked.py", "recent.py", "limit.py"])
        self.assertEqual(data | {"head_sha": "1" * 40},
                         strict_json(self.round_dir / f"selection-{'1' * 40}.json"))

    def test_reference_matches_count_paths_not_blobs_or_aliases_for_rarity(self):
        same = [f"same_{i:02}.py" for i in range(33)]
        self._commit({**dict.fromkeys(same, "durable_rule\n"), "first.py": "durable_rule first\n",
                      "last.py": "durable_rule rare_rule\n"}, "readers")
        tree = self.git(self.wt, "write-tree")
        # As many changed files as a scan takes, each with a name as long as a file's can be.
        changed = ["durable_rule.py", "rare_rule.py"]
        changed += [f"{i:x}".rjust(252, "n") + ".py" for i in range(verification_patterns.MAX_CHANGED - 2)]
        def references(*names):
            return verification_patterns.matches(self.wt, tree, dict.fromkeys(names, 1), changed)["references"]
        aliases = [f"./{name}" for name in same[:32]]
        self.assertEqual(references(*same[:32], *aliases), aliases + same[:32])
        self.assertEqual(references(*same[:32], *aliases, f"././{same[0]}"),
                         [f"././{same[0]}", *aliases, *same[:31]])
        self.assertEqual(references("first.py", *same[:31]), ["first.py", *same[:31]])
        for names in (("first.py", *same, "last.py"), (*same[:31], "first.py", "last.py")):
            self.assertEqual(references(*names), ["last.py"])

    def test_basename_matches_observe_rare_patterns_across_directories_only(self):
        self._commit({
            "flows/page.rs": 'pages("*.html", "*.html")\n', "flows/part.rs": 'pages("part-*.html")\n',
            "web/local.ts": 'read("*.html", "*.css")\n', "flows/nested.js": 'find("web/*.html", "*.css")\n',
            "flows/case.rs": 'pages("*.HTML", "Page*.html")\n', "flows/short.rs": 'units("*.c")\n',
            "flows/open.rs": 'any("page.*", "*.htm*", "*html.")\n', "flows/held.rs": 'pages("*.html")\n',
            "flows/style.rs": 'sheets("*.css")\n', "flows/other.rs": 'images("*.svg")\n'}, "checks")
        self.base = self.head()
        self.keep_times({"flows/page.rs": 390, "./flows/page.rs": 380, "flows/part.rs": 370, "web/local.ts": 420,
                         "flows/nested.js": 460, "flows/case.rs": 310, "flows/short.rs": 310, "flows/open.rs": 310,
                         "flows/held.rs": 310, "flows/style.rs": 380, "flows/other.rs": 310, "whole_edit.py": 1.5})
        self._commit({"web/page.html": "new\n", "docs/part-a.html": "new\n", "web/unit.c": "new\n",
                      "web/site.css": "new\n", "whole_edit.py": "changed\n"}, "pages")
        (self.wt / "flows/page.rs").write_text("nothing here\n")
        def receipt(head, **bounds):
            with (patch.multiple(verification_patterns, **bounds),
                  patch.object(land, "red_tests", return_value=("flows/held.rs",))):
                self.assertEqual(round_tests.chosen(self.loop(head=head)), (LINE, ["whole_edit.py"]))
            data = strict_json(self.round_dir / f"selection-{head}.json")
            self.assertEqual(data.pop("head_sha"), head)
            return data
        data = receipt("1" * 40, MAX_OUTPUT=64)
        self.assertEqual(data["pattern_matches"], ["web/local.ts", "flows/nested.js"])
        self.assertEqual(data.pop("basename_matches"),
                         ["flows/part.rs", "./flows/page.rs", "flows/style.rs", "flows/page.rs"])
        # Six rare patterns against five changed basenames; the existing signals compare under ten times.
        for head, bounds in (("2" * 40, {"MAX_NAME_PATTERNS": 5}), ("3" * 40, {"MAX_COMBINATIONS": 29})):
            with self.subTest(bounds=bounds):
                self.assertEqual(receipt(head, **bounds), data)

    def test_basename_matches_count_paths_not_blobs_or_aliases_for_rarity(self):
        same = [f"same_{i:02}.py" for i in range(32)]
        self._commit({**dict.fromkeys(same, "'*.html'\n"), "first.py": "'*.html' first\n",
                      "last.py": "'*.html' 'page*.html'\n", "web/local.py": "'*.html'\n"}, "checks")
        tree = self.git(self.wt, "write-tree")
        def matches(*names):
            found = verification_patterns.matches(self.wt, tree, dict.fromkeys(names, 1), ["web/page.html"])
            return found["patterns"], found["basenames"]
        aliases = [f"./{name}" for name in same]
        self.assertEqual(matches(*same, *aliases), ([], aliases + same))
        self.assertEqual(matches(*same, *aliases, f"././{same[0]}"), ([], [f"././{same[0]}", *aliases, *same[:-1]]))
        self.assertEqual(matches(*same[1:], "web/local.py"), (["web/local.py"], same[1:]))
        for names in (("first.py", *same, "last.py"), (*same[1:], "first.py", "last.py")):
            self.assertEqual(matches(*names), ([], ["last.py"]))
        self.assertEqual(matches(*same, "web/local.py"), (["web/local.py"], []))

    def test_affected_finds_all_readers_without_rarity_or_output_cutoffs(self):
        v = verification_patterns
        readers = {f"tests/test_read_{i}.py": "assert get_total(floor) > 0\n"
                   if i < 100 else f"assert get_total(floor) == {i}\n" for i in range(129)}
        self._commit({**readers, "tests/test_ok.py": "pass\n", "floor": "42"}, "many readers")
        tree = self.git(self.wt, "write-tree")
        other = self.git(self.wt, "rev-parse", "HEAD~1^{tree}")
        self.git(self.wt, "replace", tree, other)
        (self.wt / "tests/test_read_0.py").write_text("pass\n")
        names = set(readers) | {"tests/test_ok.py"}
        self.assertEqual(v.matches(self.wt, tree, dict.fromkeys(names, 1), ["floor"])["references"], [])
        with patch.object(v, "_read_blobs", wraps=v._read_blobs) as read:
            self.assertEqual(v.affected(self.wt, tree, names, {"floor"}), set(readers))
        oids = [oid for call in read.call_args_list for oid in call.args[1]]
        self.assertEqual(len(oids), len(set(oids)))
        self.assertEqual(len(oids), 31)
        self.assertEqual(v.affected(self.wt, tree, names, {"tests/test_ok.py"}), {"tests/test_ok.py"})
        self.assertEqual(v.affected(self.wt, tree, names, {"src/floor.py", "lib/floor.py"}), set(readers))
        self.assertEqual(v.affected(self.wt, tree, names, set()), set())
        empty = v._empty_tree(tree).hexdigest()
        self.assertEqual(v.affected(self.wt, tree, set(), {"floor"}), set())
        self.assertEqual(v.affected(self.wt, empty, set(), {"floor"}), set())
        self.assertIsNone(v.affected(self.wt, empty, {"tests/test_ok.py"}, {"floor"}))

    def test_affected_matches_tokens_identifiers_globs_binary_and_saturated_files(self):
        v = verification_patterns
        non_utf8 = os.fsdecode(b"t/legacy_\xe9.sh")
        paths = {
            "t/1.sh": "cat src/tax-rules.tsv", "t/2.sh": 'echo "src/*.tsv"',
            "t/3.sh": "cat note", "t/4.sh": "cat TAX_RULES", "t/5.sh": 'echo "*.tsv"',
            "t/6.sh": "self.tax_rules; obj.io()", "t/7.sh": "import a.b\n",
            "t/8.sh": 'echo ".*"; echo "*.c"; echo "../src/*.tsv"',
            "t/9.sh": "my_floor floor2 1floor a self.gitignore gitignore\n",
            "t/dot1.sh": "cat .gitignore", "t/dot2.sh": "cat src/.eslintrc.json",
            "t/dot3.sh": "cat .ESLINTRC", "t/dot4.js": 'page.locator(".card-header")',
            "t/dot5.sh": "grep -F ...tax-rules.tsv out",
            "t/bin.sh": "plain\0bytes",
            "t/sat.sh": " ".join(f'"p{i}_*.txt"' for i in range(4)),
            "t/fit.sh": '"p0_*.txt" "p0_*.txt" "p1_*.txt" "p2_*.txt"',
            non_utf8: 'echo "*.old"',
        }
        self._commit(paths, "affected shapes")
        tree = self.git(self.wt, "write-tree")
        names = set(paths)
        with patch.object(v, "MAX_PATTERNS_PER_BLOB", 3):
            self.assertEqual(v.affected(self.wt, tree, names, {"src/tax-rules.tsv", "lib/tax_rules.py"}),
                             {"t/1.sh", "t/2.sh", "t/4.sh", "t/5.sh", "t/6.sh", "t/dot5.sh", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"web/card-header.css"}),
                             {"t/dot4.js", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"readme.md"}), {"t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"note"}), {"t/3.sh", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"src/a.b.py", "src/io.py"}),
                             {"t/6.sh", "t/7.sh", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"sub/.env", "sub/unit.c"}),
                             {"t/8.sh", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {".gitignore"}),
                             {"t/8.sh", "t/dot1.sh", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"src/.eslintrc.json"}),
                             {"t/8.sh", "t/dot2.sh", "t/dot3.sh", "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {"floor"}), {"t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, {os.fsdecode(b"src/old_\xe9.old")}),
                             {non_utf8, "t/bin.sh", "t/sat.sh"})
            self.assertEqual(v.affected(self.wt, tree, names, set()), set())

    def test_affected_refuses_invalid_missing_linked_over_budget_and_propagates_stops(self):
        v = verification_patterns
        (self.wt / "t").mkdir()
        (self.wt / "t/link").symlink_to("a")
        self._commit({"t/a": 'echo "*.tsv"\n', "t/b": "yes\n"}, "edge cases")
        tree = self.git(self.wt, "write-tree")
        commit = self.head()
        blob = self.git(self.wt, "rev-parse", "HEAD:t/a")
        for names, changed in (
            ({"t/d"}, {"other"}), ({"t/d"}, {"t/d"}), ({"t/d"}, set()),
            ({"t/link"}, {"other"}), ({"t/link"}, {"t/link"}), ({"t"}, {"other"}),
            ({"t/a", ".."}, {"floor"}), ({"./t/a"}, {"floor"}), ({"t//a"}, {"floor"}),
            ({"t/b"}, {"/bad"}), ({"t/a"}, {"./floor"}), ({"t/a"}, {"a\0b"}),
            ({"t/a"}, {None}), ({"t/a"}, {"a" * 4097}), ({"t/a"}, {"\u00e9" * 2049}),
            ({"t/a"}, {"\ud800"}), ({"t/a"}, "bad"), ("t/a", {"floor"}),
            (["t/b"] * (v.MAX_TESTS + 1), {"floor"}),
            ({"t/b"}, ["floor"] * (v.MAX_CHANGED + 1)),
        ):
            self.assertIsNone(v.affected(self.wt, tree, names, changed), (names, changed))
        for bad_tree in ("HEAD", tree[:12], tree.upper(), "0" * 40, "1" * 40, "1" * 64, commit, blob, None):
            self.assertIsNone(v.affected(self.wt, bad_tree, {"t/a"}, {"x"}), bad_tree)
            self.assertIsNone(v.affected(self.wt, bad_tree, set(), set()), bad_tree)
        self.assertIsNone(v.affected(self.root / "missing", tree, {"t/a"}, {"x"}))
        with patch.object(v, "MAX_BYTES", 1), patch.object(v, "_read_blobs", side_effect=AssertionError):
            self.assertIsNone(v.affected(self.wt, tree, {"t/a"}, {"floor"}))
        with patch.object(v, "MAX_COMBINATIONS", 1):
            self.assertIsNone(v.affected(self.wt, tree, {"t/a"}, {"a.txt", "b.txt"}))
        for method in ("_blob_sizes", "_read_blobs"):
            with patch.object(v, method, return_value=None):
                self.assertIsNone(v.affected(self.wt, tree, {"t/a"}, {"floor"}))
        for target, attr in ((local_objects, "reader"), (v, "_blob_sizes"), (v, "_read_blobs")):
            for stop in (gitcall.Stopped("stop"), record.StopRequested("stop")):
                with patch.object(target, attr, side_effect=stop):
                    self.assertRaises(type(stop), v.affected, self.wt, tree, {"t/a"}, {"floor"})

    def test_coedit_matches_rank_first_parent_history_by_age_size_and_cost(self):
        root = self.git(self.wt, "rev-list", "--max-parents=0", "HEAD")
        self._commit({"src": "1", "older.t": "1", "\nodd": "1"}, "size 3, age 4")
        self.git(self.wt, "checkout", "-qb", "side")
        self._commit({"src": "2", "side.t": "1"}, "seen only through its merge")
        self._commit({"src": "3", "merged.t": "1"}, "seen only through its merge")
        self.git(self.wt, "checkout", "-q", "-")
        self._commit({"apart.t": "1"}, "shares nothing, age 3")
        self.git(self.wt, "merge", "-q", "--no-ff", "-m", "size 3, age 2", "side")
        self.git(self.wt, "mv", "older.t", "newer.t")
        self._commit({"src": "4", "slow.t": "1"}, "a move is two paths: size 4, age 1")
        self.git(self.wt, "commit", "-q", "--allow-empty", "-m", "no paths, age 0")
        times = {"older.t": 1, "side.t": 1, "merged.t": 1, "apart.t": 1, "newer.t": 1.0, "slow.t": 15}

        def coedits(*changed, base=self.head(), **new):
            return verification_coedit.matches(self.wt, base, times | new, set(changed))
        self.assertEqual(coedits("src"), ["merged.t", "side.t", "newer.t", "slow.t"])
        # Either side of a move relates a commit, each shared path counts, and a root changed nothing.
        self.assertEqual(coedits("older.t"), ["newer.t", "slow.t"])
        self.assertEqual(coedits("src", "older.t"), ["newer.t", "merged.t", "side.t", "slow.t"])
        self.assertEqual(coedits("api.py", base=root, **{"other.py": 1}), [])
        # Whole files fill the time together, and one that does not fit leaves room for the next.
        self.assertEqual(coedits("src", **{"merged.t": 20, "side.t": 41, "newer.t": 40, "slow.t": 61}),
                         ["merged.t", "newer.t"])
        for bound, value, found in (("BROAD", 3, ["merged.t", "side.t"]), ("COMMITS", 2, ["newer.t", "slow.t"]),
                                    ("FADE", 0.01, ["newer.t", "merged.t", "side.t", "slow.t"])):
            with self.subTest(bound=bound), patch.object(verification_coedit, bound, value):
                self.assertEqual(coedits("src"), found)
        self.assertEqual(coedits("src", **{"side.t": 10 ** 400}), ["merged.t", "newer.t", "slow.t"])
        with patch.object(verification_patterns, "MAX_OUTPUT", 1):
            self.assertEqual(coedits("src"), ["merged.t"])
        with patch.object(verification_patterns, "MAX_TESTS", len(times) - 1):
            self.assertIsNone(coedits("src"))
        with patch.object(verification_patterns, "MAX_CHANGED", 1):
            self.assertIsNone(coedits("src", "older.t"))
        self.git(self.wt, "tag", "-am", "names a commit", "tagged")
        for base in (self.git(self.wt, "rev-parse", "tagged"), "HEAD", self.head()[:12], None, "1" * 40):
            with self.subTest(base=base):
                self.assertIsNone(coedits("src", base=base))

    def _coedited(self):
        """A change to `src`, whose past commits also changed each file no observation may name."""
        (self.wt / "link.t").symlink_to("api.py")
        self._commit(dict.fromkeys(("src", "cost.t", "dot.t", "red.t", "moved.t", "gone.t", "bad#1.t", "edited.t",
                                    "recent.py", "part.py", "alert.t", "remade.t"), "1\n"), "together")
        self.git(self.wt, "rm", "-q", "gone.t")
        self._commit({}, "remove one")
        self.base = self.head()
        self.git(self.wt, "mv", "moved.t", "renamed.t")
        self.git(self.wt, "rm", "-q", "remade.t")
        self._commit({"src": "2\n", "edited.t": "2\n"}, "change")
        (self.wt / "remade.t").write_text("a run can leave a file the change deletes\n")
        self.landed("landed", "./recent.py", "part.py::c1", at=BEFORE)
        self.times = {**dict.fromkeys(("cost.t", "./dot.t", "red.t", "moved.t", "gone.t", "bad#1.t", "link.t",
                                       "remade.t", "recent.py", "part.py"), 11.0),
                      "edited.t": 1.0, "alert.t": 5.0, "./recent.py": 290.0, "part.py::c1": 1.0}
        return ["edited.t", "renamed.t", "part.py::c1", "./recent.py", "alert.t"]

    def _receipt(self, head, *, waiting_on=None, line=SHARDED):
        lp = self.loop(head=head)
        lp.state["waiting_on"] = waiting_on
        with (patch.object(gitcall, "declared_suite", return_value=line),
              patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
              patch.object(round_tests, "_repair_alerts", return_value=["alert.t"]),
              patch.object(land, "red_tests", return_value=("red.t::case",))):
            got = round_tests.chosen(lp)
        return got[1], strict_json(self.round_dir / f"selection-{head}.json")

    def _check_compact_receipts(self, head, chosen, saved):
        from agentkit import verification_selection

        def size(receipt):
            return len(json.dumps(receipt, ensure_ascii=False, separators=(",", ":")).encode()) + 1

        path = self.round_dir / f"selection-{head}.json"
        without = saved.copy()
        del without["shadow_omissions"]
        full, original = size(saved), size(without)
        for limit, expected in ((full, saved), (full - 1, without), (original, without)):
            path.unlink()
            with patch.object(verification_selection, "RECEIPT", limit):
                self.assertEqual(self._receipt(head), (chosen, expected))
                self.assertEqual(path.stat().st_size, size(expected))
        return original

    def test_argument_reader_follows_fill_and_rechecks_the_review_on_retry(self):
        from agentkit import delivery_latency

        reader = "checks/reader.t"
        peer = "run('fetch', '--as', 'item')\n"
        self._commit({"tool.cfg": peer, "edit.t": peer + "TITLE\n", "use.t": "edit TITLE\n",
                      reader: peer, "tie.t": peer}, "old command")
        self.base = self.head()
        self._commit({"tool.cfg": peer.replace("fetch", "list"),
                      "edit.t": peer + "assert action in ['fetch', 'list']\n"}, "accept both")
        head = self.head()
        cap = min(delivery_latency.TARGETS)
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        self.times = {"./edit.t": 1, "limit.py": round_tests.LONGEST, reader: cap}
        chosen, saved = self._receipt(head)
        self.assertEqual(chosen, ["./edit.t", "limit.py", reader])
        self.assertEqual(saved["tests"][-1]["reason"], "argument_reader")
        self.assertEqual(self._receipt(head), (chosen, saved))
        (self.round_dir / f"selection-{head}.json").unlink()

        self.times = {"edit.t": 1, "limit.py": round_tests.LONGEST - 1, "part.py": 1, "use.t": 1, reader: cap}
        rows = self._solo_history(((reader, 2),))
        self.enterContext(patch.object(history, "round_audit", return_value=({}, rows)))
        ordinary = ["edit.t", "limit.py", "part.py", "use.t"]
        v = verification_patterns
        with patch.object(v, "verified_reader", wraps=v.verified_reader) as verify:
            chosen, saved = self._receipt(head)
            self.assertEqual((chosen, chosen.fill), ([*ordinary, reader], {"part.py"}))
            self.assertEqual(saved["tests"][-1], dict(name=reader, reason="argument_reader", estimated_seconds=cap))
            self.assertEqual(saved["tests"][-2]["reason"], "removed_reference")
            self.assertEqual(saved["argument_matches"], saved["solo_matches"])
            self.assertEqual(saved["argument_matches"], [reader])
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertEqual(verify.call_count, 2)

        path = self.wt / reader
        path.write_text(peer.replace("fetch", "other"))
        self.assertEqual(self._receipt(head), (ordinary, saved))
        path.write_text(peer)
        with patch.dict(self.times, {"tie.t": cap + 1}):
            self.assertEqual(self._receipt(head), (ordinary, saved))
        self.assertEqual(self._receipt(head), (chosen, saved))
        path.parent.rename(self.wt / "elsewhere")
        path.parent.symlink_to("elsewhere")
        self.assertEqual(self._receipt(head), (ordinary, saved))

    def test_argument_matches_measure_one_unchanged_reader_without_displacing_evidence(self):
        from agentkit import delivery_latency, verification_selection

        peer = "run('fetch-all', '--as', `item.id`)\n"
        best = peer + 'tag = "sample_data"\n'
        source = best + "default = 'fetch-all'\n"
        self.git(self.wt, "replace", "--graft", self.base)  # unrelated imported history
        for link, dst in (("link.t", best), ("red.t", "held.t"), ("legacy.t", "best.t")):
            (self.wt / link).symlink_to(dst)
        self._commit({"tool.cfg": source, "edit.t": best, "peer.t": peer * 5, "best.t": best, "held.t": best,
                      "tie.t": best + "# peer", "changed.t": best, "updated.t": best + "'list'"}, "old command")
        self.base = self.head()
        self._commit({"tool.cfg": source.replace("default = 'fetch-all'", "default = 'list'"),
                      "edit.t": best.replace("run(", "run(`list`,\n  "), "changed.t": "other"}, "accept both")
        head = self.head()
        self._commit({"edit.t": best, "changed.t": best, "tool.cfg": source}, "later checkout")
        (self.wt / "best.t").write_text("unrelated")
        cap = min(delivery_latency.TARGETS)
        self.times = {"edit.t": 2, "peer.t": 2, "best.t": cap, "changed.t": 2, "limit.py": round_tests.LONGEST}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        path, v = self.round_dir / f"selection-{head}.json", verification_patterns
        with patch.object(v, "argument_matcher", wraps=v.argument_matcher) as prepare:
            chosen, saved = self._receipt(head)
            self.assertEqual(self._receipt(head), (chosen, saved))
            prepare.assert_called_once()
        self.assertEqual((chosen, chosen.fill), (["limit.py"], set()))
        self.assertEqual((saved.pop("argument_matches"), saved["shadow_omissions"]), (["best.t"], []))
        partial = lambda *args, observe, **_kw: observe("best.t", set(), best.encode())
        for guard in (patch.object(verification_selection, "RECEIPT", path.stat().st_size - 1),
                      patch.object(round_tests.alike_tests, "_file_words", partial),
                      patch.object(v, "MAX_CHANGE_BYTES", 1),
                      patch.object(v, "argument_matcher", side_effect=RuntimeError)):
            path.unlink()
            with guard:
                self.assertEqual(self._receipt(head), (chosen, saved))
        path.unlink()
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(v, "argument_matcher", side_effect=stop("stop")):
                self.assertRaises(stop, self._receipt, head)
        # A covered, held or expensive leader cannot promote its runner-up.
        del self.times["best.t"]
        covered = {"best.t": cap, "limit.py": round_tests.LONGEST - 1}
        for prices in ({"tie.t": 3, "best.t": cap}, {"best.t": cap + 1}, {"held.t": 1}, {"link.t": 1},
                       covered | {"./best.t::case": 1}, covered | {"legacy.t": 1}):
            with patch.dict(self.times, prices):
                self.assertNotIn("argument_matches", self._receipt(head)[1])
                path.unlink()
        # Replacing a reader can invent a winner or hide one side of a tie.
        for old, new, prices in (("updated.t", "best.t", {"updated.t": cap}),
                                 ("best.t", "updated.t", {"best.t": cap, "tie.t": 3})):
            self.git(self.wt, "replace", "HEAD:" + old, "HEAD:" + new)
            with patch.dict(self.times, prices), patch.dict(os.environ):
                os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
                self.assertNotIn("argument_matches", self._receipt(head)[1])
            self.git(self.wt, "replace", "-d", "HEAD:" + old)
            path.unlink()
        self.git(self.wt, "config", "core.useReplaceRefs", "false")
        self.git(self.wt, "replace", "HEAD:best.t", "HEAD:updated.t")
        self.times["best.t"] = cap
        self.assertEqual(self._receipt(head)[1]["argument_matches"], ["best.t"])

    def test_argument_matches_require_one_supported_transition_and_an_ordered_pair(self):
        pair = b"'--as', 'fetch'"
        old = pair + b", 'id'"
        new = old + b"""\nassert f"allowed={accept('fetch', 'list')}" """
        source = (old, old.replace(b"fetch", b"list"))

        def prepare(test=(old, new), **sources):
            edits = {"edit": test, **sources}
            with patch.object(verification_patterns, "_reference_blobs", return_value=(edits, {})):
                return verification_patterns.argument_matcher(self.wt, None, None, list(edits), {"edit"})

        words, pairs = verification_patterns._arguments(b"'export'.'.tar' + 'bin/'.DIRECTORY_SEPARATOR.'list'")
        self.assertEqual((set(words), pairs), ({b"export", b".tar", b"list"}, set()))
        score = prepare(tool=source)
        for reader in (b"""f"status={run('--as', 'fetch', 'id')}" """,
                       b"""run("users' files", '--as', 'fetch', 'id')""",
                       rb'run("C:\\", "--as", "fetch", "id")', b"""check('"', "--as", "fetch", "id")"""):
            self.assertEqual(score(reader), 3)
        for reader in (pair, old + b""" "users' files", 'list'""", old + rb' "C:\\", "list"',
                       old + b""" '"', "list" """, old + b""" f"don't {run('list')}" """,
                       b"'fetch', '--as', 'id'", b"'--as', 'fetch\", 'id'"):
            self.assertEqual(score(reader), 0)
        for bad in (dict(tool=source, other=source), dict(tool=(old, b""), other=(b"", b"'list'")),
                    dict(test=(old, new.replace(b", 'list'", b" + 'list'")), tool=source),
                    dict(test=(old + b" 'list'", new), tool=source),
                    dict(test=(old, new + b"\n'next','fetch'"), tool=(old, b"'list', 'next'")),
                    dict(tool=(pair, pair.replace(b"fetch", b"list")))):
            self.assertIsNone(prepare(**bad))

    def test_message_reader_activates_moved_quoted_templates_and_keeps_observations(self):
        from agentkit import delivery_latency

        phrase = "jobs left today"
        template = f'f"{{count}} {phrase} here"'
        tool = f"def row(count):\n    return {template}\n"
        touched = f"def row(count):\n    if count:\n        return {template}\n    return 'done'\n"
        before, peer = f"assert '{phrase}' in row(9)\n", f'assert "{phrase}" in row(0)\n'
        (self.wt / "latin.t").write_bytes(b"# coding: latin-1\n# r\xe9sum\xe9\n" + peer.encode())
        self._commit({"edit.t": before, "tool.py": tool, "rule.t": peer, "other.t": "test = 1\n",
                      "strong.t": peer + before, "tie.t": before, "unquoted.t": f"# {phrase}\n", "tool_empty.t": "pass\n",
                      "bin.t": peer + "\0", "changed.t": peer, "AGENTS.md": f"---\ntests: {SHARDED}\n---\n"}, "base")
        self.base = self.head()
        self._commit({"edit.t": before + "assert row(0) == 'done'\n", "tool.py": touched,
                      "changed.t": peer + "x = 1\n"}, "moved")
        head, cap = self.head(), min(delivery_latency.TARGETS)
        path, base_t = self.round_dir / f"selection-{head}.json", {"limit.py": round_tests.LONGEST, "edit.t": 0.2}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        fresh = lambda **kw: (path.unlink(missing_ok=True), self._receipt(head, **kw))[1]
        for extra, want, picked in (
                ({"other.t": 4, "rule.t": cap, "changed.t": 1}, ["rule.t"], ["changed.t", "edit.t", "limit.py"]),
                ({"rule.t": 4, "strong.t": 4}, ["strong.t"], ["edit.t", "limit.py"]),
                ({"rule.t": 4, "other.t": 4, "unquoted.t": 1, "bin.t": 1}, ["rule.t"], ["edit.t", "limit.py"]),
                ({"rule.t": 4, "tie.t": 4}, [], ["edit.t", "limit.py"]),
                ({"rule.t": 4, "latin.t": 4}, [], ["edit.t", "limit.py"]),
                ({"other.t": 4, "latin.t": 4}, ["latin.t"], ["edit.t", "limit.py"]),
                ({"rule.t": cap + 0.1, "other.t": 4}, [], ["edit.t", "limit.py"]),
                ({"rule.t": 0, "other.t": 4}, [], ["edit.t", "limit.py", "rule.t"]),
                ({"unquoted.t": 1, "bin.t": 1, "changed.t": 1}, [], ["changed.t", "edit.t", "limit.py"])):
            self.times = base_t | extra
            got, data = fresh()
            self.assertEqual((got, data.get("message_matches", [])), (picked + want, want))
            if want:
                self.assertEqual((got.fill, [i["reason"] for i in data["tests"]]),
                                 (set(), ["edited"] * (len(picked) - 1) + ["ranked", "message_reader"]))
                self.assertEqual(data["tests"][-1], dict(name=want[0], reason="message_reader",
                                                         estimated_seconds=self.times[want[0]]))
        self.times = base_t | {"other.t": 4, "rule.t": 26, "alert.t": 5}
        path.unlink(missing_ok=True)
        with (patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
              patch.object(land, "red_tests", return_value=["rule.t"])):
            chosen = round_tests.chosen(self.loop(head=head))
            self.assertEqual((chosen[1], "message_matches" in strict_json(path)), (["edit.t", "limit.py"], False))
        wait = dict(line="main", fixed=True, fix=dict(command=SHARDED, tests=["edit.t"], excused=["rule.t#1"]))
        got, data = fresh(waiting_on=wait)
        self.assertEqual((got, "message_matches" in data), (["edit.t", "limit.py"], False))
        with patch.object(round_tests, "_ranked", return_value=["rule.t", "limit.py"]):
            got, data = fresh()
            self.assertEqual(("message_matches" in data, "message_reader" in {i["reason"] for i in data["tests"]}), (False, False))
        rule, saved_rule = self.wt / "rule.t", (self.wt / "rule.t").read_bytes()
        for mutate in (lambda p: os.link(self.wt / "edit.t", p), lambda p: p.symlink_to("other.t"), lambda p: None):
            rule.unlink()
            mutate(rule)
            got, data = fresh()
            self.assertEqual((got, "message_matches" in data), (["edit.t", "limit.py"], False))
            rule.unlink(missing_ok=True)
            rule.write_bytes(saved_rule)
        # Changed aliases disqualify only the fallback. The message reader keeps its slot.
        (self.wt / "alias").symlink_to("rule.t")
        self._commit({}, "alias")
        self.times = base_t | {"rule.t": 4, "tool_empty.t": 2, "other.t": 1}
        got, data = self._receipt(self.head())
        self.assertIn("tool_empty.t", data["coedit_matches"])
        self.assertEqual(data["path_matches"][0]["name"], "tool_empty.t")
        self.assertEqual((got, data["tests"][-1]["reason"]), (["edit.t", "limit.py", "rule.t"], "message_reader"))

        def matcher(test_pair, src_pair):
            edits = {"edit.t": test_pair, "tool.py": src_pair}
            with patch.object(verification_patterns, "_reference_blobs", return_value=(edits, {})):
                return verification_patterns.message_matcher(self.wt, None, None, list(edits), {"edit.t"})
        max_ok, too_long = b"a " * 127 + b"ab", b"a " * 128 + b"b"
        t_ok = (b"assert '" + phrase.encode() + b"'", b"assert '" + phrase.encode() + b"'\n")
        for old_s, new_s, want in (
                (b"return fmt('{n} jobs left today')", b"return `Today's report: ${n ? fmt('{n} jobs left today') : 'done'}`", True),
                (b"return `${n} jobs left today`", b"return `Summary: ${n ? `${n} jobs left today` : 'done'}`", True),
                (b'return render("info", {\'title\': \'jobs left today\'}, "blue")', b'   return render("info", {\'title\': \'jobs left today\'}, "blue")', False),
                (b'return format("{n} jobs left today")', b'return `${n ? format("{n} jobs left today") : null}`', True),
                (tool.encode(), (tool + f"def f(c): return {template}\n").encode(), True),
                (b"return `show {n} jobs left today`", b"  return `show {n} jobs left today`", True),
                (b'return "more jobs left today here"', b'  return "more jobs left today here"', False),
                (tool.encode(), touched.replace("here", "now").encode(), False),
                (tool.encode(), (tool + "\n# note\n").encode(), False)):
            score = matcher(t_ok, (old_s, new_s))
            self.assertEqual(bool(score), want, new_s)
            if score:
                self.assertEqual((score(peer.encode()), score(b"# jobs left today\n"), score(peer.encode() + b"\0")), (1, 0, 0))
        self.assertEqual(matcher((b"'" + max_ok + b"'", b"'" + max_ok + b"' "), (b'"{n} ' + max_ok + b'"', b'  "{n} ' + max_ok + b'"'))(b'"' + max_ok + b'"'), 1)
        for bad_test in ((b"'jobs left'", b"'jobs left' "), (b"'" + too_long + b"'", b"'" + too_long + b"' "), (b"x = 1", t_ok[0]), (t_ok[0], b"x = 1")):
            self.assertIsNone(matcher(bad_test, (tool.encode(), touched.encode())))
        for limit in ("MAX_COMBINATIONS", "MAX_BYTES", "MAX_QUERY_TERMS"):
            with patch.object(verification_patterns, limit, 1):
                self.assertIsNone(matcher((t_ok[0] + b"\n'one two three'", t_ok[1] + b"\n'one two three'"), (tool.encode(), touched.encode())))

    def test_message_expansion_uses_the_last_slot_and_counts_each_unchanged_reader_once(self):
        source = 'reason = "awaiting payment update"\nlabel = f"{n} open orders remain"\n'
        expansion = 'return f"awaiting payment update, {info}"\n'
        helper = 'class Order:\n    def price(self): return 1\nassert "open orders remain" in text\n'
        old = 'assert f"invoice {product}: awaiting payment update" in text\n'
        new = 'assert f"receipt {fee}: awaiting payment update, two days" in text\n'
        peer = old.replace("product", "item")
        self._commit({"tool.py": source, "edit.py": helper + old, "other.t": peer * 2,
                      "tie.t": old.replace("product", "extra"), "binary.t": peer + "\0",
                      "use.py": "import edit\nprice = edit.Order.price\n", "tool_empty.t": "pass\n",
                      "AGENTS.md": f"---\ntests: {SHARDED}\n---\n"}, "base")
        self.base = self.head()
        self._commit({"tool.py": source + expansion, "edit.py": helper.replace("1", "2") + old + new}, "expand")
        head, v = self.head(), verification_patterns
        path = self.round_dir / f"selection-{head}.json"
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        self.times = {"limit.py": round_tests.LONGEST, "edit.py": 2, "other.t": 8, "binary.t": 4}
        prior = ["edit.py", "limit.py"]
        with (patch.object(v, "_edit_blobs", wraps=v._edit_blobs) as edits,
              patch.object(round_tests.alike_tests, "_read", wraps=round_tests.alike_tests._read) as scan):
            got, saved = self._receipt(head)
            self.assertEqual((got, saved["message_matches"], edits.call_count, scan.call_count),
                             ([*prior, "other.t"], ["other.t"], 1, 1))
            self.assertEqual(saved["tests"][-1], dict(name="other.t", estimated_seconds=8, reason="message_reader"))
        target = self.wt / "other.t"
        target.write_text(peer)
        self.assertEqual(self._receipt(head), (prior, saved))
        target.write_text(peer * 2)
        self.assertEqual(self._receipt(head), (got, saved))
        for extra, picked, reason in (({"tie.t": 10}, [], "ranked"), ({"./part.py": 3}, [], "ranked"),
                                      ({"use.py": 2}, ["use.py"], "method_reader"),
                                      ({"tool_empty.t": 9}, ["tool_empty.t"], "path_coedit")):
            path.unlink()
            with patch.dict(self.times, extra):
                chosen, data = self._receipt(head)
                self.assertEqual((chosen, data["tests"][-1]["reason"]), ([*prior, *picked], reason))
                self.assertNotIn("message_matches", data)
        # A moved message takes precedence even when no peer checks it.
        self._commit({"tool.py": source.replace("label =", "if n: label =") + expansion}, "move label")
        with patch.object(v, "expanded_message_matcher") as fallback:
            self.assertEqual(self._receipt(self.head())[0], prior)
            fallback.assert_not_called()

    def test_message_expansion_requires_one_shape_and_both_expectations_in_one_edit(self):
        v = verification_patterns
        phrase = b'"awaiting payment update"\n'
        detail = b'f"awaiting payment update, {info}"\n'
        old = b'f"invoice {product}: awaiting payment update"\n'
        new = b'f"receipt {fee}: awaiting payment update, two days"\n'
        source, test = (phrase, phrase + detail), (old, old + new)

        def matcher(src=source, edit=test, **extra):
            return v.expanded_message_matcher(lambda: dict(tool=src, edit=edit, **extra), {"edit", "second"})

        score = matcher()
        self.assertEqual(score(old.replace(b"product", b"thing")), 1)
        for other in (new, old + b"\0", old.replace(b"invoice", b"receipt"), old.replace(b":", b"!"),
                      old.replace(b"product", b"p.name"), old.replace(b"product", b"a} {b"), old.strip(b'f"\n')):
            self.assertEqual(score(other), 0, other)
        for src in ((phrase, detail), (phrase + detail, phrase + detail + b" "),
                    (phrase, phrase + detail.replace(b"awaiting", b"still awaiting")),
                    (phrase, phrase + detail.replace(b"info", b"a}, {b"))):
            self.assertIsNone(matcher(src=src))
        for edit in ((old, new), (old, old + new.replace(b"two days", b"")),
                     (old, old + new.replace(b",", b"!")), (old + new, old + new + b" ")):
            self.assertIsNone(matcher(edit=edit))
        self.assertIsNone(matcher(edit=(old, old + b" "), second=(b" ", new)))
        both = old + old.replace(b"invoice", b"bill")
        self.assertIsNone(matcher(edit=(both, both + new)))
        for limit in ("MAX_COMBINATIONS", "MAX_BYTES", "MAX_QUERY_TERMS"):
            with patch.object(v, limit, 0):
                self.assertIsNone(matcher())

    def test_message_matches_share_scan_verify_peers_and_respect_pressure_aliases_and_errors(self):
        from agentkit import alike_tests, suite_maintenance as sm, verification_selection
        import errno

        args = "run('fetch-all', '--as', 'item.id')\ntag = 'sample_data'\n"
        src = args + "default = 'fetch-all'\n" + 'label = "{n} files still pending"\n'
        peer = 'assert "files still pending" in label\n'
        edit = args + peer + "TITLE\n"
        reader = "checks/peer.t"
        self._commit({"edit.t": edit, "arg.t": args, "extra/other.t": "test = 1\n", reader: peer,
                      "use.t": "edit TITLE\n", "part.py": "1\n", "limit.py": "1\n",
                      "tie.t": peer + "# tie\n", "labels.py": src, "AGENTS.md": f"---\ntests: {SHARDED}\n---\n"}, "old")
        self.base = self.head()
        self._commit({"edit.t": edit.replace("run(", "run('list', ").replace("TITLE", "OTHER"),
                      "labels.py": src.replace("default = 'fetch-all'", "default = 'list'").replace("label =", "if n: label =")}, "cond")
        head, v, path = self.head(), verification_patterns, self.round_dir / f"selection-{self.head()}.json"
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        fresh = lambda **kw: (path.unlink(missing_ok=True), self._receipt(head, **kw))[1]
        self.times = {"limit.py": round_tests.LONGEST, "edit.t": 1, "arg.t": 3, reader: 2}
        ordinary = ["edit.t", "limit.py", "arg.t"]
        with (patch.object(v, "_edit_blobs", wraps=v._edit_blobs) as reads,
              patch.object(v, "message_matcher", wraps=v.message_matcher) as msg,
              patch.object(v, "verified_reader", wraps=v.verified_reader) as verify,
              patch.object(alike_tests, "_read", wraps=alike_tests._read) as scan):
            chosen, saved = self._receipt(head)
            frozen = path.read_bytes()
            self.assertEqual((chosen, chosen.fill, saved["argument_matches"], saved["message_matches"]),
                             ([*ordinary, reader], set(), ["arg.t"], [reader]))
            self.assertEqual([i["reason"] for i in saved["tests"]],
                             ["edited", "ranked", "argument_reader", "message_reader"])
            self.assertEqual((reads.call_count, msg.call_count, verify.call_count, scan.call_count,
                              self._receipt(head), msg.call_count, verify.call_count, path.read_bytes()),
                             (1, 1, 1, 1, (chosen, saved), 2, 2, frozen))
        real_blobs = sm._blobs
        fail_extra = lambda git, empty, tree, names, *a, **kw: None if "extra/other.t" in names else real_blobs(git, empty, tree, names, *a, **kw)
        for bad_key in ("./extra/other.t", "extra/other.t::c1"):
            with patch.dict(self.times, {bad_key: 4}), patch.object(sm, "_blobs", fail_extra):
                got, data = fresh()
                self.assertEqual((got, data.get("argument_matches"), "message_matches" in data), (ordinary, ["arg.t"], False))
        without = {k: val for k, val in saved.items() if k != "message_matches"}
        with patch.object(verification_selection, "RECEIPT", len(json.dumps(saved, sort_keys=True, separators=(",", ":")).encode())):
            self.assertEqual(fresh(), (chosen, without))
        with patch.object(v, "message_matcher") as msg:
            got, data = fresh(line=LINE)
            self.assertEqual((got, "message_matches" in data), (["edit.t", "limit.py"], False))
            with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                  patch.object(land, "red_tests", return_value=())):
                self.assertEqual(round_tests.chosen(self.loop(head=head, pending=False)), (SHARDED, ["edit.t", "limit.py"]))
            msg.assert_not_called()
        base_without = {**without, "tests": without["tests"][:-1]}
        for guard in (patch.object(v, "message_matcher", side_effect=RuntimeError),
                      patch.object(v, "message_matcher", return_value=Mock(side_effect=RuntimeError))):
            with guard:
                self.assertEqual(fresh(), (ordinary, base_without))
        with patch.object(round_tests, "_blob_id", side_effect=RuntimeError):
            got, data = fresh()
            self.assertEqual((got, "argument_matches" in data, "message_matches" in data, data["shadow_omissions"]), (["edit.t", "limit.py"], False, False, []))
        for name in ("verified_reader", "_reference_blobs"):
            original, attempts = getattr(v, name), []
            def transient(*a, _o=original, _n=name, _c=attempts, **kw):
                if _n == "verified_reader" or (set(a[3]) == {"edit.t", "labels.py"} and not a[4]):
                    _c.append(1)
                    if len(_c) == 1:
                        raise OSError("transient")
                return _o(*a, **kw)
            with patch.object(v, name, transient):
                got, data = fresh()
                self.assertEqual((len(attempts), got, "argument_matches" in data, "message_matches" in data), (1, ["edit.t", "limit.py"], False, False))
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(v, "message_matcher", side_effect=stop):
                self.assertRaises(type(stop), fresh)
            self.assertFalse(path.exists())
        # Fill, earlier sharded choices, solo_matches and assignment_matches stay intact against pre-addition set.
        full_times = {"limit.py": round_tests.LONGEST - 1, "edit.t": 1, "part.py": 1, "use.t": 1, reader: 2}
        with (patch.dict(self.times, full_times, clear=True),
              patch.object(history, "round_audit", return_value=({}, self._solo_history(((reader, 2),)))),
              patch.object(v, "_has_assignment_change", return_value=True),
              patch.object(v, "assignment_references", return_value=[reader]),
              patch.object(v, "matches", return_value={"patterns": [reader], "references": ["use.t"]})):
            got, data = fresh()
            self.assertEqual((got, got.fill), (["edit.t", "limit.py", "part.py", "use.t", reader], {"part.py"}))
            self.assertEqual([i["reason"] for i in data["tests"][-2:]], ["removed_reference", "message_reader"])
            self.assertEqual((data["solo_matches"], data["assignment_matches"], data["message_matches"]),
                             ([reader], [reader], [reader]))
        # Retries re-verify bytes, symlinks (file & dir), hardlinks, missing files; dirty first try still observes.
        path.write_bytes(frozen)
        target = self.wt / reader
        target.write_text(peer + "dirty=1\n")
        self.assertEqual((self._receipt(head), path.read_bytes()), ((ordinary, saved), frozen))
        self.assertEqual((fresh()[0], strict_json(path)["message_matches"]), (ordinary, [reader]))
        path.write_bytes(frozen)
        target.unlink()
        dup = target.with_name("copy.t")
        dup.write_text(peer)
        target.symlink_to(dup)
        self.assertEqual(self._receipt(head), (ordinary, saved))
        target.unlink(); dup.unlink()
        self.assertEqual(self._receipt(head), (ordinary, saved))
        target.write_text(peer)
        target.parent.rename(self.wt / "elsewhere"); target.parent.symlink_to("elsewhere")
        self.assertEqual(self._receipt(head), (ordinary, saved))
        target.parent.unlink(); (self.wt / "elsewhere").rename(target.parent)
        (self.wt / "limit.py").unlink(); os.link(target, self.wt / "limit.py")
        self.assertEqual(self._receipt(head), (ordinary, saved))
        (self.wt / "limit.py").unlink(); (self.wt / "limit.py").write_text("1\n")
        dup.write_text(peer); target.unlink(); target.hardlink_to(dup)
        self.assertEqual((self._receipt(head), path.read_bytes()), ((ordinary, saved), frozen))
        dup.unlink()
        self.assertEqual(self._receipt(head), (chosen, saved))
        # Sparse/unwritable receipts still select; cost-0 edit only observes on first try and skips retry scan.
        sparse = b'{"tests":[],"message_matches":["extra/other.t"]}\n'
        path.write_bytes(sparse)
        self.assertEqual((self._receipt(head)[0], path.read_bytes()), (chosen, sparse))
        path.unlink(); self.round_dir.chmod(0o555); self.addCleanup(lambda: self.round_dir.chmod(0o755))
        with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
              patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
              patch.object(land, "red_tests", return_value=())):
            self.assertEqual(round_tests.chosen(self.loop(head=head)), (SHARDED, chosen))
        self.round_dir.chmod(0o755)
        with patch.dict(self.times, {"edit.t": 0}), patch.object(v, "message_matcher", wraps=v.message_matcher) as msg:
            got, data = fresh()
            self.assertEqual((got, data["message_matches"]), (["edit.t", "limit.py"], [reader]))
            self.assertEqual((self._receipt(head), msg.call_count), ((["edit.t", "limit.py"], data), 1))
        # Late non-stop errors drop only message_reader; late stops propagate; concurrent checkout during solo rejects.
        real_stat, real_git, seen = os.stat, gitcall.git, [0]
        def fail_limit(p, *a, **kw):
            if p == str(self.wt / "limit.py") and (seen.__setitem__(0, seen[0] + 1) or seen[0] == 2):
                raise OSError(errno.EIO, "io", p)
            return real_stat(p, *a, **kw)
        def on_head(err):
            return lambda cwd, *a, **kw: (
                (_ for _ in ()).throw(err) if a[:3] == ("show-ref", "--verify", "--hash") and a[-1] == "HEAD"
                else real_git(cwd, *a, **kw))
        with patch.object(v, "argument_matcher", return_value=None):
            for guard in (patch.object(config, "open_regular", side_effect=OSError("io")),
                          patch.object(os, "stat", fail_limit), patch.object(gitcall, "git", on_head(config.Error("git")))):
                with guard:
                    self.assertEqual(fresh()[0], ["edit.t", "limit.py"])
            for stop in (record.StopRequested, gitcall.Stopped):
                for guard in (patch.object(config, "open_regular", side_effect=stop("stop")),
                              patch.object(gitcall, "git", on_head(stop("stop")))):
                    with guard:
                        self.assertRaises(stop, fresh)
        self.git(self.wt, "replace", "HEAD:tie.t", "HEAD:extra/other.t")
        with patch.dict(self.times, {"tie.t": 2}), patch.dict(os.environ):
            os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
            got, data = fresh()
            self.assertEqual((got, "message_matches" in data), (["edit.t", "limit.py"], False))
        self.git(self.wt, "replace", "-d", "HEAD:tie.t")
        # Moved HEAD with intact bytes drops choice on retry; concurrent checkout during solo rejects; revert only observes.
        path.write_bytes(frozen)
        self._commit({"note.txt": "later\n"}, "moved")
        later = self.head()
        self.assertEqual((self._receipt(head), path.read_bytes()), ((["edit.t", "limit.py"], saved), frozen))
        self.git(self.wt, "checkout", "-q", "--detach", head)
        real_solo, real_reintro = round_tests._solo_matches, verification_coedit.reintroduced
        with (patch.object(v, "argument_matcher", return_value=None),
              patch.object(round_tests, "_solo_matches",
                           lambda *a: (self.git(self.wt, "checkout", "-q", "--detach", later), real_solo(*a))[1])):
            self.assertEqual(fresh()[0], ["edit.t", "limit.py"])
        self.git(self.wt, "checkout", "-q", "--detach", head)
        with (patch.object(v, "argument_matcher", return_value=None),
              patch.object(verification_coedit, "reintroduced",
                           lambda *a: (target.write_text("changed since review\n"), real_reintro(*a))[1])):
            got, data = fresh()
            self.assertEqual((got, [r["name"] for r in data["tests"]], data["message_matches"]),
                             (["edit.t", "limit.py"], ["edit.t", "limit.py"], [reader]))
        target.write_text(peer)
        # A moved receipt cannot start a publication during ranking or final validation.
        def move_at_head(cwd, *args, **kw):
            if args[:3] == ("show-ref", "--verify", "--hash") and args[-1] == "HEAD" and path.exists():
                path.rename(path.with_suffix(".old"))
            return real_git(cwd, *args, **kw)

        with (patch.dict(self.times, {"limit.py": round_tests.LONGEST, "edit.t": 1, "use.t": 1, reader: 2}, clear=True),
              patch.object(history, "round_audit", return_value=({}, self._solo_history(((reader, 2),))))):
            for move in (patch.object(round_tests, "_ranked", lambda *a: (path.rename(path.with_suffix(".old")), ["limit.py"])[1]),
                         patch.object(gitcall, "git", move_at_head)):
                path.write_bytes(frozen)
                with (move, patch.object(gitcall, "declared_suite", return_value=SHARDED),
                      patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                      patch.object(land, "red_tests", return_value=()),
                      patch.object(round_tests, "_solo_matches") as late):
                    self.assertEqual(round_tests.chosen(self.loop(head=head))[1], ["edit.t", "limit.py", "use.t", reader])
                    late.assert_not_called()
                    self.assertFalse(path.exists())
            # A fresh selection still validates after solo() and records the pre-addition match.
            with (patch.object(round_tests, "_ranked", return_value=["limit.py"]),
                  patch.object(round_tests, "_solo_matches",
                               lambda *a: (target.write_text("changed since review\n"), real_solo(*a))[1])):
                got, data = self._receipt(head)
                self.assertEqual((got, data["solo_matches"], data["message_matches"]),
                                 (["edit.t", "limit.py", "use.t"], [reader], [reader]))
        target.write_text(peer)
        self._commit({"edit.t": edit, "labels.py": src}, "revert head")
        with patch.object(alike_tests, "_read", wraps=alike_tests._read) as scan:
            got, data = fresh()
            self.assertEqual((got, data["argument_matches"], data["message_matches"], scan.call_count), (["limit.py"], ["arg.t"], [reader], 1))

    def test_assignment_reader_activates_sole_unchanged_pattern_reader_and_keeps_observations(self):
        from agentkit import delivery_latency, verification_selection

        before = "sample = make_record(column=PATH)\n"
        repl = before.replace("column=PATH", "column=ACTIVE or PATH")
        peer = "files='*.t'\nkey='column'\nvalue='PATH'\n"
        other = "files='*.t'\nkey='column'\nvalue='DATE'\n"
        self._commit({"edit.t": before, "rule.t": peer, "other.t": other, "tie.t": peer,
                      "edited.t": peer, "binary.t": peer + "\0", "plain.t": peer.replace("*.t", "else/*.*")}, "base")
        self.base = self.head()
        self._commit({"edit.t": repl, "edited.t": peer + "more=1\n"}, "change")
        head = self.head()
        cap = min(delivery_latency.TARGETS)
        self.times = {"limit.py": round_tests.LONGEST, "edit.t": 0.2, "other.t": 4, "rule.t": cap,
                      "binary.t": 2, "plain.t": 2}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        path, v, ordinary = self.round_dir / f"selection-{head}.json", verification_patterns, ["edit.t", "limit.py"]
        with patch.object(v, "assignment_references", wraps=v.assignment_references) as probe:
            chosen, saved = self._receipt(head)
            frozen = path.read_bytes()
            self.assertEqual((self._receipt(head), probe.call_count, path.read_bytes()), ((chosen, saved), 2, frozen))
        self.assertEqual((chosen, chosen.fill), ([*ordinary, "rule.t"], set()))
        self.assertEqual([item["reason"] for item in saved["tests"]], ["edited", "ranked", "assignment_reader"])
        self.assertEqual(saved["tests"][-1], dict(name="rule.t", reason="assignment_reader", estimated_seconds=cap))
        self.assertEqual((saved.pop("assignment_matches"), saved["shadow_omissions"]), (["rule.t"], []))
        # Non-sharded and non-pending reviews do not run or record assignment_matches or select it.
        path.unlink()
        with patch.object(v, "assignment_references") as probe:
            got, data = self._receipt(head, line=LINE)
            self.assertEqual((got, "assignment_matches" in data), (ordinary, False))
            with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                  patch.object(land, "red_tests", return_value=())):
                self.assertEqual(round_tests.chosen(self.loop(head=head, pending=False)), (SHARDED, ordinary))
            probe.assert_not_called()
        # Size pressure drops only assignment_matches; non-stop errors drop choice+panel; stops propagate.
        path.unlink()
        with patch.object(verification_selection, "RECEIPT", len(frozen) - 1):
            self.assertEqual(self._receipt(head), (chosen, saved))
        base_saved = {**saved, "tests": saved["tests"][:-1]}
        for guard in (patch.object(v, "MAX_CHANGE_BYTES", 1),
                      patch.object(v, "assignment_references", side_effect=RuntimeError)):
            path.unlink()
            with guard:
                self.assertEqual(self._receipt(head), (ordinary, base_saved))
        path.unlink()
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(v, "assignment_references", side_effect=stop("stop")):
                self.assertRaises(stop, self._receipt, head)
            self.assertFalse(path.exists())
        # Eligibility controls: cost, positive time, alias-only pricing, ties, selected/excused cases.
        for prices in ({"rule.t": cap + 0.1}, {"rule.t": 0}, {"tie.t": cap + 5}, {"./tie.t": 1},
                       {"limit.py": round_tests.LONGEST - 1, "rule.t::case": 0.2}):
            with patch.dict(self.times, prices):
                got, data = self._receipt(head)
                self.assertNotIn("assignment_reader", {item["reason"] for item in data["tests"]})
                self.assertEqual(("rule.t" in got and prices != {"rule.t": 0}, "assignment_matches" in data), (False, False))
                path.unlink()
        with patch.dict(self.times, {"./rule.t": 2}):
            del self.times["rule.t"]
            got, data = self._receipt(head)
            self.assertEqual(("rule.t" in got, "assignment_matches" in data), (False, False))
            path.unlink()
        wait = dict(line="main", fixed=True, fix=dict(command=SHARDED, tests=["edit.t"], excused=["rule.t#1"]))
        with patch.dict(self.times, {"alert.t": 5}):
            got, data = self._receipt(head, waiting_on=wait)
            self.assertEqual(("rule.t" in got, "assignment_matches" in data), (False, False))
        path.unlink()
        # Hard-link alias, symlink replacement, and missing file on disk are excluded.
        saved_rule = (self.wt / "rule.t").read_bytes()
        for mutate in (lambda p: os.link(self.wt / "edit.t", p), lambda p: p.symlink_to("other.t"), lambda p: None):
            (self.wt / "rule.t").unlink()
            mutate(self.wt / "rule.t")
            got, data = self._receipt(head)
            self.assertEqual((got, "assignment_matches" in data), (ordinary, False))
            path.unlink()
            (self.wt / "rule.t").unlink(missing_ok=True)
            (self.wt / "rule.t").write_bytes(saved_rule)
        # Reverted edit on a reader still leaves it edited in the reviewed head.
        self._commit({"edited.t": peer}, "revert reader")
        with patch.dict(self.times, {"edited.t": 2}):
            del self.times["rule.t"]
            got, data = self._receipt(head)
            self.assertEqual(("edited.t" in got, "assignment_matches" in data), (False, False))
        # Later revert preserves reviewed ties and keeps assignment_matches on stale HEAD without activating.
        self._commit({"first.t": "check(color=BLUE)\n", "second.t": "check(size=LARGE)\n",
                      "colors.t": "scan('*.t', 'color', 'BLUE')\n",
                      "sizes.t": "scan('*.t', 'size', 'LARGE')\n"}, "reverted base")
        self.base = self.head()
        self._commit({"first.t": "check(color=BLUE) # note\n", "second.t": "check(size=SMALL)\n"}, "one")
        one = self.head()
        self._commit({"first.t": "check(color=RED)\n"}, "two")
        two = self.head()
        self._commit({"second.t": "check(size=LARGE)\n"}, "later revert")
        self.times = {"first.t": 1, "second.t": 1, "colors.t": 3, "sizes.t": 4, "limit.py": 299}
        with patch.object(round_tests, "_ranked", return_value=["second.t", "limit.py"]):
            got_one, r_one = self._receipt(one)
            got_two, r_two = self._receipt(two)
        self.assertEqual((got_one, got_two), (["first.t", "second.t", "limit.py"],) * 2)
        self.assertEqual([r["pattern_matches"] for r in (r_one, r_two)], [["colors.t", "sizes.t"]] * 2)
        self.assertEqual([r.get("assignment_matches", []) for r in (r_one, r_two)], [["sizes.t"], []])

    def test_assignment_reader_guards_retries_aliases_errors_receipts_and_stat_budget(self):
        from agentkit import delivery_latency
        import errno

        before = "sample = make_record(column=PATH)\nTITLE\n"
        repl = before.replace("column=PATH", "column=ACTIVE or PATH").replace("TITLE", "OTHER")
        edit, reader = "dir/edit.t", "checks/rule.t"
        peer = "files='dir/*.t'\nkey='column'\nvalue='PATH'\n"
        extras = {f"p{i:02d}.t": f"files='dir/*.t'\nkey='other'\nvalue='V{i}'\n" for i in range(12)}
        self._commit({edit: before, "use.t": "edit TITLE\n", "part.py": "1\n", "limit.py": "1\n",
                      reader: peer, "other.t": "files='dir/*.t'\nkey='column'\nvalue='DATE'\n", **extras}, "base")
        self.base = self.head()
        self._commit({edit: repl}, "change")
        head, cap = self.head(), min(delivery_latency.TARGETS)
        self.times = {edit: 1, "limit.py": round_tests.LONGEST - 1, "part.py": 1, "use.t": 1,
                      reader: cap, "other.t": 4, **dict.fromkeys(extras, 4)}
        self.enterContext(patch.object(history, "round_audit", return_value=({}, self._solo_history(((reader, 2),)))))
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        ordinary, path = [edit, "limit.py", "part.py", "use.t"], self.round_dir / f"selection-{head}.json"
        # Appends after fill and earlier sharded choices, preserves fill/solo_matches, skips non-winner _regular.
        real_regular, checked = round_tests._regular, []
        with patch.object(round_tests, "_regular",
                          side_effect=lambda wt, n: (checked.append(n), real_regular(wt, n))[1]):
            chosen, saved = self._receipt(head)
        self.assertEqual((chosen, chosen.fill), ([*ordinary, reader], {"part.py"}))
        self.assertEqual([item["reason"] for item in saved["tests"][-2:]], ["removed_reference", "assignment_reader"])
        self.assertEqual((saved["assignment_matches"], saved["solo_matches"]), ([reader], [reader]))
        self.assertTrue(set(extras).isdisjoint(checked))
        # Retries re-verify bytes, symlinks (file & dir), hardlinks, missing files; dirty first try still observes.
        frozen, target = path.read_bytes(), self.wt / reader
        target.write_text(peer + "dirty=1\n")
        self.assertEqual((self._receipt(head), path.read_bytes()), ((ordinary, saved), frozen))
        path.unlink()
        self.assertEqual((self._receipt(head)[0], strict_json(path)["assignment_matches"]), (ordinary, [reader]))
        path.write_bytes(frozen)
        target.unlink()
        dup = target.with_name("copy.t")
        dup.write_text(peer)
        target.symlink_to(dup)
        self.assertEqual(self._receipt(head), (ordinary, saved))
        target.unlink(); dup.unlink()
        self.assertEqual(self._receipt(head), (ordinary, saved))
        target.write_text(peer)
        target.parent.rename(self.wt / "elsewhere"); target.parent.symlink_to("elsewhere")
        self.assertEqual(self._receipt(head), (ordinary, saved))
        target.parent.unlink(); (self.wt / "elsewhere").rename(target.parent)
        (self.wt / "limit.py").unlink(); os.link(target, self.wt / "limit.py")
        self.assertEqual(self._receipt(head), (ordinary, saved))
        (self.wt / "limit.py").unlink(); (self.wt / "limit.py").write_text("1\n")
        self.assertEqual(self._receipt(head), (chosen, saved))
        # Blob git replace cannot hide winner; cost-0 edit only observes; sparse/unwritable receipts still select.
        self.git(self.wt, "replace", "HEAD:other.t", f"HEAD:{reader}")
        with patch.dict(os.environ):
            os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
            self.assertEqual(self._receipt(head), (chosen, saved))
        self.git(self.wt, "replace", "-d", "HEAD:other.t")
        path.unlink()
        with (patch.dict(self.times, {edit: 0}), patch.object(history, "round_audit", return_value=({}, [])),
              patch.object(verification_patterns, "assignment_references",
                           wraps=verification_patterns.assignment_references) as probe):
            got, data = self._receipt(head)
            self.assertEqual((got, data["assignment_matches"]), ([edit, "limit.py", "part.py"], [reader]))
            self.assertEqual((self._receipt(head), probe.call_count), (([edit, "limit.py", "part.py"], data), 1))
        sparse = b'{"tests":[],"assignment_matches":["other.t"]}\n'
        path.write_bytes(sparse)
        self.assertEqual((self._receipt(head)[0], path.read_bytes()), (chosen, sparse))
        path.unlink(); self.round_dir.chmod(0o555); self.addCleanup(lambda: self.round_dir.chmod(0o755))
        with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
              patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
              patch.object(land, "red_tests", return_value=())):
            self.assertEqual(round_tests.chosen(self.loop(head=head)), (SHARDED, chosen))
        self.round_dir.chmod(0o755)
        # Late non-stop errors & unverified return drop only this choice; late stops propagate.
        with patch.object(verification_patterns, "assignment_references", return_value=[reader]):
            self.assertEqual((self._receipt(head)[0], strict_json(path)["assignment_matches"]), (ordinary, [reader]))
        path.unlink()
        real_stat, real_git, seen = os.stat, gitcall.git, [0]
        def fail_limit(p, *a, **kw):
            if p == str(self.wt / "limit.py") and (seen.__setitem__(0, seen[0] + 1) or seen[0] == 2):
                raise OSError(errno.EIO, "io", p)
            return real_stat(p, *a, **kw)
        def on_head(err):
            return lambda cwd, *a, **kw: (
                (_ for _ in ()).throw(err) if a[:3] == ("show-ref", "--verify", "--hash") and a[-1] == "HEAD"
                else real_git(cwd, *a, **kw))
        for guard in (patch.object(config, "open_regular", side_effect=OSError("io")),
                      patch.object(os, "stat", fail_limit), patch.object(gitcall, "git", on_head(config.Error("git")))):
            with guard:
                self.assertEqual(self._receipt(head)[0], ordinary)
            path.unlink(missing_ok=True)
        for stop in (record.StopRequested, gitcall.Stopped):
            for guard in (patch.object(config, "open_regular", side_effect=stop("stop")),
                          patch.object(gitcall, "git", on_head(stop("stop")))):
                with guard:
                    self.assertRaises(stop, self._receipt, head)
        # Moved HEAD with intact reader bytes drops choice on retry; concurrent checkout during solo() also rejects.
        path.write_bytes(frozen)
        self._commit({"note.txt": "later\n"}, "moved")
        self.assertEqual((self._receipt(head), path.read_bytes()), ((ordinary, saved), frozen))
        self.git(self.wt, "checkout", "-q", "--detach", head); path.unlink()
        self.git(self.wt, "rm", "-q", reader); self._commit({}, "deleted reader")
        later = self.head(); self.git(self.wt, "checkout", "-q", "--detach", head)
        real_solo = round_tests._solo_matches
        with patch.object(round_tests, "_solo_matches",
                          lambda *a: (self.git(self.wt, "checkout", "-q", "--detach", later), real_solo(*a))[1]):
            self.assertEqual(self._receipt(head)[0], ordinary)
        # Commit replacements cannot invent a pattern on target, hide a tie on HEAD, or break rename exclusions.
        for mode in ("target", "tie", "rename"):
            self.git(self.wt, "checkout", "-q", "--detach", head)
            pat = "scan('*.t','color','BLUE')\n"
            if mode == "rename":
                readers = {f"r{i:02}.t": "scan('*.t','color','RED')\n" for i in range(64)}
                readers["r00.t"] = readers["r63.t"] = pat
                files = {"paint.t": "set(color=BLUE)\n", "old.t": "scan('*.t','color','GRAY')\n", **readers}
                times = {"paint.t": 1, "limit.py": round_tests.LONGEST, "old.t": 3, **dict.fromkeys(readers, 10)}
                watch = "r00.t"
            else:
                files = {"paint.t": "set(color=BLUE)\n", "one.t": pat if mode == "tie" else pat.replace("*.t", "*.csv"),
                         **({"two.t": pat + "# more\n"} if mode == "tie" else {})}
                times, watch = {"paint.t": 1, "limit.py": round_tests.LONGEST, "one.t": 9, "two.t": 10}, "one.t"
            self._commit(files, f"r-base-{mode}"); self.base = self.head()
            self._commit({"docs": f"{mode}\n"}, f"r-target-{mode}"); tgt = self.head()
            if mode == "target":
                self._commit({"one.t": pat}, "alt-tgt"); alt = self.head()
            self.git(self.wt, "checkout", "-q", "--detach", self.base)
            if mode == "rename":
                self.git(self.wt, "mv", "old.t", "new.t")
            self._commit({"paint.t": "set(color=GREEN)\n"}, f"r-head-{mode}"); rev = self.head()
            if mode != "target":
                self._commit({"new.t": "other\n"} if mode == "rename" else {"two.t": pat + "# edited\n"}, f"alt-{mode}")
                alt = self.git(self.wt, "commit-tree", "HEAD^{tree}", "-p", self.base, "-m", "alt")
                self.git(self.wt, "checkout", "-q", "--detach", rev)
            lp = self.loop(head=rev, target=tgt)
            with (patch.dict(os.environ), patch.object(gitcall, "declared_suite", return_value=SHARDED),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(times))),
                  patch.object(land, "red_tests", return_value=()), patch.object(history, "round_audit", return_value=({}, []))):
                os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
                self.assertNotIn(watch, round_tests.chosen(lp)[1])
                self.git(self.wt, "replace", tgt if mode == "target" else rev, alt)
                self.assertNotIn(watch, round_tests.chosen(lp)[1])
                self.git(self.wt, "replace", "-d", tgt if mode == "target" else rev)

    def test_assignment_references_pair_literal_assignments_and_quoted_names(self):
        v = verification_patterns
        reader = "key='column'\nvalue=\"PATH\"\n"

        def run(before_files, after_files, edited, readers=("rule.t",)):
            self._commit(before_files, "before")
            t0 = self.git(self.wt, "write-tree")
            self._commit(after_files, "after")
            t1 = self.git(self.wt, "write-tree")
            return v.assignment_references(self.wt, t0, t1, list(edited), list(readers))

        # Spaces/tabs, comments, multiple counts (2 -> 1), and non-overlapping matches.
        for old, new in (("column  =\tPATH\n", "column = ACTIVE or PATH\n"),
                         ("# column=PATH\n# column=PATH\n", "# column=PATH\n# column=ACTIVE\n"),
                         ("column=PATH=EXTRA\n", "column=ACTIVE\n")):
            got = run({"edit.t": old, "rule.t": reader}, {"edit.t": new}, ["edit.t"])
            self.assertEqual((got, got.body), (["rule.t"], reader.encode()))
        # Non-matches: self-pair, lookbehind/lookahead boundaries, no fall, cross-file, cross-pair.
        for old, new, body in (
                ("column=column\n", "column=ACTIVE\n", "key='column'\n"),
                ("obj.column=PATH\nx-column=PATH\ncolumn=PATH.sub\n", "obj.column=ACTIVE\n", reader),
                ("column=PATH\n", "column=PATH\n# column=ACTIVE\n", reader),
                ("column=PATH\n", "other=ACTIVE\n", reader),
                ("column=PATH\nother=DATE\n", "column=ACTIVE\nother=TIME\n", "a='column'\nb='DATE'\n"),
                ("column=PATH\n", "column=ACTIVE\n", "key='column'\nvalue=PATH\n")):
            self.assertEqual(run({"edit.t": old, "rule.t": body}, {"edit.t": new}, ["edit.t"]), [])
        self.assertEqual(run({"a.t": "column=PATH\n", "b.t": "x=1\n", "rule.t": reader},
                             {"a.t": "x=1\n", "b.t": "column=ACTIVE\n"}, ["a.t", "b.t"]), [])
        # Invalid inputs and bounds return None; stops escape.
        for bound in ("MAX_CHANGE_BYTES", "MAX_COMBINATIONS"):
            with patch.object(v, bound, 1):
                self.assertIsNone(run({"edit.t": "column=PATH\n", "rule.t": reader},
                                      {"edit.t": "column=ACTIVE\n"}, ["edit.t"]))
        self.assertIsNone(v.assignment_references(self.wt, "bad", "bad", ["edit.t"], ["rule.t"]))
        self.assertIsNone(v.assignment_references(self.wt, "1" * 40, "2" * 40, ["../bad"], ["rule.t"]))
        self.assertEqual(v.assignment_references(self.wt, "1" * 40, "2" * 40, [], ["rule.t"]), [])
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(local_objects, "reader", side_effect=stop):
                self.assertRaises(type(stop), v.assignment_references,
                                  self.wt, "1" * 40, "2" * 40, ["edit.t"], ["rule.t"])

    def test_shadow_keeps_source_words_directories_and_globs_from_the_base_in_the_scoring_pass(self):
        source = "shop-api/src/retail-invoice.data.types"
        strong = "amount discount sales tax price refund credit\n"
        # Protected peers still supply the upper median and the first 60 seconds.
        peers = dict.fromkeys((f"peer{i}.t" for i in range(5)), strong + "invoice\n")
        weak = {"direct.t": "discount from src.invoice import order\n",
                "glob.t": "discount glob('*.py')\n", "stem.t": "discount data\n",
                "dir.t": "discount Path('shop-api').iterdir()\n",
                "other.t": "discount invoiced Invoice src types fixture moved renamed 'shop-apis'\n"}
        self._commit({source: "old\n", "fixture.t": "run\n", "moved.t": "move\n", **peers, **weak}, "base")
        self.base = self.head()
        self.git(self.wt, "mv", "moved.t", "renamed.t")
        self._commit({source: strong, "fixture.t": "new\n"}, "change")
        (self.wt / "direct.t").write_text("unrelated\n")
        (self.wt / "dir.t").write_text("unrelated\n")
        (self.wt / "other.t").write_text("invoice\n")
        self.times = dict.fromkeys(["fixture.t", "moved.t", *peers, *weak], 15)
        head = self.head()
        alike = round_tests.alike_tests
        with (patch.object(alike, "_BATCH", 3), patch.object(alike, "_run", wraps=alike._run) as read):
            chosen, saved = self._receipt(head)
        self.assertEqual([call.kwargs["data"].count(b"\0") for call in read.call_args_list
                          if call.args[1] == "cat-file"], [3, 3, 3, 3])
        self.assertEqual(chosen, ["fixture.t", "renamed.t", *peers,
                                  "glob.t", "stem.t", "dir.t", "direct.t", "other.t"])
        self.assertFalse(chosen.fill)
        self.assertEqual(saved["shadow_omissions"], [11])
        with patch.object(round_tests, "_shadow_matcher", side_effect=record.StopRequested("stop")):
            self.assertEqual(self._receipt(head), (chosen, saved))

    def test_shadow_matches_quoted_directory_below_non_ascii_git_names(self):
        with patch.object(os, "fsencode", lambda part: part.encode("ascii", "surrogateescape")):
            matches = round_tests._shadow_matcher(["café/\udcff/src/invoice.py"])
        self.assertTrue(matches(set(), b"listdir('src')"))

    def test_shadow_scan_is_optional_and_only_for_pending_sharded_reviews(self):
        self._commit({"AGENTS.md": f"---\ntests: {SHARDED}\n---\n", "check.t": "discount invoice\n"}, "base")
        self.base = self.head()
        self._commit({"invoice.py": "discount\n"}, "change")
        self.keep_times({"check.t": 1})
        self.enterContext(patch.object(land, "red_tests", return_value=()))
        lp = self.loop()
        with patch.object(round_tests, "_shadow_matcher", side_effect=gitcall.Stopped("stop")):
            self.assertEqual(round_tests.chosen(self.loop(pending=False)), (SHARDED, ["check.t"]))
            with patch.object(gitcall, "declared_suite", return_value=LINE):
                self.assertEqual(round_tests.chosen(self.loop(head="b" * 40)), (LINE, ["check.t"]))
            self.assertRaises(gitcall.Stopped, round_tests.chosen, lp)
        with patch.object(round_tests, "_shadow_matcher", return_value=Mock(side_effect=record.StopRequested)):
            self.assertRaises(record.StopRequested, round_tests.chosen, lp)
        with patch.object(round_tests, "_shadow_matcher", return_value=Mock(side_effect=RuntimeError)):
            self.assertEqual(round_tests.chosen(lp), (SHARDED, ["check.t"]))
        saved = strict_json(self.round_dir / f"selection-{self.head()}.json")
        self.assertEqual(saved["tests"][0]["reason"], "ranked")
        self.assertNotIn("shadow_omissions", saved)

    def test_shadow_omissions_use_final_positions_and_only_scored_ranked_time(self):
        self._commit(dict.fromkeys(("low.t", "tie.t", "high.t", "zero.t", "alert.t"), "run\n"), "tests")
        self.base = self.head()
        self._commit({"whole_edit.py": "changed\n"}, "edit")
        head = self.head()
        ranked = ["part.py::one", "part.py::two", "limit.py", "low.t", "recent.py", "linked.py",
                  "./dot_edit.py", "tie.t", "case_edit.py", "high.t", "zero.t"]
        # Both cases count toward the median and the exact boundary of 59.4 + 0.3 + 0.3.
        self.times = dict.fromkeys(ranked, 1)
        self.times.update({"whole_edit.py": 90, "part.py::one": 59.4, "part.py::two": 0.3,
                           "limit.py": 0.3, "zero.t": 0, "alert.t": 2})
        scores = dict(zip(ranked, (8, 8, 1, 1, 1, 1, 1, 4, 4, 7, 1)))
        scores.update({"whole_edit.py": 1, "alert.t": 1})
        past = [("old", "./recent.py::case", frozenset(), 2)]
        reds = {"./linked.py#2": {"stop"}}
        self.enterContext(patch.object(history, "round_audit", return_value=(reds, past)))
        self.enterContext(patch.object(round_tests, "_ranked", return_value=ranked))
        self.enterContext(patch.object(round_tests.alike_tests, "scores", return_value=scores))
        chosen, saved = self._receipt(head)
        self.assertEqual((list(chosen), chosen.fill), (["whole_edit.py", *ranked, "alert.t"], {"alert.t"}))
        self.assertEqual(saved["shadow_omissions"], [4])
        path = self.round_dir / f"selection-{head}.json"
        original = path.read_bytes()
        with patch.object(round_tests, "median_high", side_effect=record.StopRequested("stop")):
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertEqual(path.read_bytes(), original)
            path.unlink()
            self.assertRaises(record.StopRequested, self._receipt, head)
        with patch.object(round_tests, "median_high", side_effect=RuntimeError):
            got, without = self._receipt(head)
            self.assertEqual((got, got.fill), (chosen, chosen.fill))
            self.assertEqual(without, {k: v for k, v in saved.items() if k != "shadow_omissions"})
        scores.update(dict.fromkeys(ranked, 4))
        got, refreshed = self._receipt(head, waiting_on={"fixed": True})
        self.assertEqual((got, got.fill), (chosen, set()))
        self.assertEqual(refreshed["tests"][-1]["reason"], "repair_batch_alert")
        self.assertEqual(refreshed["shadow_omissions"], [])

    def test_shadow_keeps_recent_alerts_including_flakes_and_skips_unneeded_reads(self):
        labels = ["first.t", "small.t", "known.t", "stopped.t", "older.t",
                  "tie.t", "closer.t", "other.t", "strong.t"]
        self._commit({"AGENTS.md": f"---\ntests: {SHARDED}\n---\n",
                      **dict.fromkeys(labels, "test\n")}, "before")
        self.base = self.head()
        self._commit({"whole_edit.py": "changed\n"}, "after")
        head = self.head()
        self.times = {"whole_edit.py": 13.0, "first.t": 60.0, "small.t": 0.1, "known.t": 1.0,
                      "stopped.t": 2.0, "older.t": 2.5, "tie.t": 3.0, "closer.t": 4.0,
                      "other.t": 5.0, "strong.t": 6.0}
        scores = dict(zip(labels, range(1, 10)))
        past = [("aged", "./older.t::old", frozenset(["app.py"]), 1)]
        self.enterContext(patch.object(history, "round_audit", return_value=({}, past)))
        self.enterContext(patch.object(round_tests, "_ranked", return_value=labels))
        self.enterContext(patch.object(round_tests.alike_tests, "scores", return_value=scores))
        path = self.round_dir / f"selection-{head}.json"

        # Genuine new home without history.db still records omissions and creates no database.
        chosen, saved = self._receipt(head)
        self.assertEqual(chosen, ["whole_edit.py", *labels])
        self.assertEqual(saved["shadow_omissions"], [2, 3, 4])
        self.assertFalse(history.path().exists())

        def record_alert(run, test, at, *, kind="chosen", flaky=True, repo=None):
            history.start_run(run, repo=self.repo if repo is None else repo)
            with patch.object(history.time, "time", return_value=at):
                history.test_reds((run, None, kind, "tree"),
                                  {} if flaky else {"suite": [test]}, [test] if flaky else [])

        # Out-of-window, other-repo, and current-run alerts protect nothing; bad rows stay harmless.
        record_alert("too-early", "./known.t::one", BEFORE - 1)
        record_alert("too-late", "known.t", NOW + 1)
        record_alert("elsewhere", "stopped.t", NOW - 1, repo=self.root / "other")
        record_alert("edit", "small.t::mine", NOW - 1)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.executemany("INSERT INTO test_reds (run_id, kind, test, flaky, at) VALUES (?, ?, ?, ?, ?)",
                           [("too-early", "chosen", "small.t", 1, "bad"),
                            ("too-early", "chosen", "small.t", 1, None),
                            ("too-early", "chosen", None, 1, NOW - 1),
                            ("too-early", "chosen", b"small.t", 1, NOW - 1)])
        path.unlink()
        self.assertEqual(self._receipt(head)[1]["shadow_omissions"], [2, 3, 4])

        # Boundary, flaky, confirmed, and non-chosen/landing kinds normalize like path_of.
        record_alert("flake-now", "./known.t::check", NOW, kind="base-proof", flaky=True)
        record_alert("tip-start", "stopped.t#4", BEFORE, kind="tip", flaky=False)
        path.unlink()
        with patch.object(history, "recent_test_reds", wraps=history.recent_test_reds) as recent:
            chosen, saved = self._receipt(head)
            self.assertEqual(saved["shadow_omissions"], [2])
            self.assertEqual(self._receipt(head), (chosen, saved))
            recent.assert_called_once()
            # Paths not needing a new estimate do not query recent_test_reds.
            with patch.object(gitcall, "declared_suite", return_value=LINE), \
                    patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))), \
                    patch.object(land, "red_tests", return_value=()):
                round_tests.chosen(self.loop(head="a" * 40))
            with patch.object(gitcall, "declared_suite", return_value=SHARDED), \
                    patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))), \
                    patch.object(land, "red_tests", return_value=()):
                round_tests.chosen(self.loop(pending=False))
            scores.update(dict.fromkeys(labels, 5))
            self.assertEqual(self._receipt("b" * 40)[1]["shadow_omissions"], [])
            recent.assert_called_once()
        scores.update(dict(zip(labels, range(1, 10))))

        # Stale statistics still probe runs by primary key without scanning runs or Bloom filters.
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("ANALYZE")
            with db:
                db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, ?)",
                               ((f"bulk-{i}", "other") for i in range(200)))
            reader = history._connect(readonly=True)
            seen = []
            reader.set_trace_callback(seen.append)
            with patch.object(history, "_connect", return_value=reader):
                self.assertEqual(history.recent_test_reds(history._repo_name(self.repo), BEFORE, NOW, "edit"),
                                 {"./known.t::check", "stopped.t#4"})
            plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + seen[-1])]
            self.assertTrue(any("sqlite_autoindex_runs_1" in step for step in plan), plan)
            self.assertFalse(any("SCAN runs" in step or "BLOOM FILTER" in step for step in plan), plan)

        # Read failures omit shadow_omissions and keep the receipt; stops propagate.
        expected_without = {k: v for k, v in saved.items() if k != "shadow_omissions"}
        for err in (sqlite3.OperationalError("history busy"), OSError("denied")):
            path.unlink()
            with patch.object(history, "_connect", side_effect=err):
                got, without = self._receipt(head)
            self.assertEqual(got, chosen)
            self.assertEqual(without, expected_without)
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            path.unlink(missing_ok=True)
            with patch.object(history, "_connect", side_effect=stop):
                self.assertRaises(type(stop), self._receipt, head)
            self.assertFalse(path.exists())
        # A broken history.db symlink is an unreadable history, never a genuine new home.
        history.path().unlink()
        history.path().symlink_to(self.root / "missing.db")
        self.assertNotIn("shadow_omissions", self._receipt(head)[1])

    def test_shadow_omissions_suppressed_when_round_audit_is_incomplete(self):
        peers = dict.fromkeys(["one.t", "two.t", "three.t"], "amount tax price refund\n")
        self._commit({**peers, "fees.t": "tax\n"}, "tests")
        self.base = self.head()
        self._commit({"billing.py": "amount tax price refund\n"}, "edit")
        self.times = dict.fromkeys([*peers, "fees.t"], 20)
        head = self.head()
        path = self.round_dir / f"selection-{head}.json"

        # Without history.db, the audit is complete and creates no database.
        selected, fresh = self._receipt(head)
        self.assertEqual(selected[-1], "fees.t")
        self.assertEqual(fresh["shadow_omissions"], [3])
        self.assertFalse(history.path().exists())

        self.landed("prior", "./fees.t::case")
        path.unlink()
        got, good = self._receipt(head)
        self.assertEqual(got, selected)
        self.assertEqual(good["shadow_omissions"], [])
        expected_without = {k: v for k, v in good.items() if k != "shadow_omissions"}

        # A transient lock on only the first readonly open suppresses shadow_omissions.
        connect = history._connect
        failed = []

        def busy_once(**opts):
            if opts.get("readonly") and not failed:
                failed.append(True)
                raise sqlite3.OperationalError("database is locked")
            return connect(**opts)

        path.unlink()
        with (patch.object(history, "_connect", side_effect=busy_once),
              patch.object(history, "recent_test_reds", wraps=history.recent_test_reds) as recent):
            actual, receipt = self._receipt(head)
        self.assertEqual(actual, selected)
        self.assertEqual(receipt, expected_without)
        recent.assert_not_called()

        # Stat errors and broken symlinks are incomplete audits; stops still propagate.
        path.unlink()
        with patch.object(history.os, "lstat", side_effect=PermissionError("denied")):
            self.assertEqual(self._receipt(head), (selected, expected_without))
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            path.unlink(missing_ok=True)
            with patch.object(history, "_connect", side_effect=stop):
                self.assertRaises(type(stop), self._receipt, head)
            self.assertFalse(path.exists())
        history.path().unlink()
        history.path().symlink_to(self.root / "missing.db")
        self.assertEqual(self._receipt(head), (selected, expected_without))

    def _ledger_review(self):
        self._commit({"ledger.py": "return 2*q\n", "rates.t": "check(3)\n", "ledger_empty.t": "check(0)\n",
                      "ledger_raw.t": "bad\0", "spare.t": "pass\n"}, "ledger")
        self.base = self.head()
        self._commit({"ledger.py": "return 2*q if q else 3\n", "rates.t": "check(3)\ncheck(2)\n"}, "change")
        self.times = {"rates.t": 0.2, "ledger_empty.t": 9, "spare.t": 7, "limit.py": round_tests.LONGEST - 2,
                      "recent.py": 1, "part.py": 1, "alert.t": 100}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py", "recent.py"]))
        self.enterContext(patch.object(round_tests.alike_tests, "scores", return_value={"limit.py": 2, "recent.py": 1}))
        self.enterContext(patch.object(history, "round_audit", return_value=({}, [])))
        return self.head(), ["rates.t", "limit.py", "recent.py", "part.py"]

    def test_path_coedit_keeps_fill_omissions_and_every_panel_on_replay(self):
        from agentkit import verification_selection

        head, prior = self._ledger_review()
        path, key = self.round_dir / f"selection-{head}.json", "ledger_empty.t"
        with (patch.object(round_tests, "_path_matches", wraps=round_tests._path_matches) as paths,
              patch.object(verification_coedit, "matches", wraps=verification_coedit.matches) as coedits,
              patch.object(round_tests, "fits_receipt", wraps=round_tests.fits_receipt) as fit,
              patch.object(round_tests, "_publish", wraps=round_tests._publish) as publish):
            chosen, saved = self._receipt(head)
            frozen = path.read_bytes()
            self.assertEqual((chosen, chosen.fill, saved["shadow_omissions"]), ([*prior, key], {"part.py"}, [2]))
            self.assertEqual(saved["tests"][-1], dict(name=key, estimated_seconds=9, reason="path_coedit"))
            self.assertEqual(self._receipt(head), (chosen, saved))
            # The actual receipt fits, but the proof must also cover longer timestamps and all ranked rows.
            with patch.object(verification_selection, "RECEIPT", len(frozen)):
                self.assertEqual(self._receipt(head), (prior, saved))
                self.assertEqual(path.read_bytes(), frozen)
                path.unlink()
                self.assertEqual(self._receipt(head), (prior, saved | {"tests": saved["tests"][:-1]}))
            self.assertEqual((paths.call_count, coedits.call_count, fit.call_count, publish.call_count), (4, 4, 4, 2))
            self.assertEqual(self._receipt(head)[0], chosen)
            self.times[key] = 61
            self.assertEqual(self._receipt(head)[0], prior)
            self.assertEqual((paths.call_count, coedits.call_count, publish.call_count), (5, 5, 2))

    def test_path_coedit_needs_one_common_label_before_exclusions_and_reuses_failures(self):
        head, prior = self._ledger_review()
        path, key = self.round_dir / f"selection-{head}.json", "ledger_empty.t"
        wait = {"fix": {"excused": ["./spare.t#2"]}}
        both = [dict(name=name, estimated_seconds=self.times[name]) for name in (key, "spare.t")]
        with patch.object(round_tests, "_path_matches", return_value=both):
            self.assertEqual(self._receipt(head, waiting_on=wait)[0], prior)
        self.assertEqual(self._receipt(head, waiting_on=wait)[0], [*prior, key])
        for excused in (["./ledger_empty.t::case"], key):
            wait["fix"]["excused"] = excused
            self.assertEqual(self._receipt(head, waiting_on=wait)[0], prior)
        for owner, method in ((round_tests, "_path_matches"), (verification_coedit, "matches")):
            path.unlink()
            with patch.object(owner, method, side_effect=OSError) as failed:
                self.assertEqual(self._receipt(head)[0], prior)
                failed.assert_called_once()
            for stop in (gitcall.Stopped, record.StopRequested):
                with patch.object(owner, method, side_effect=stop("stop")):
                    self.assertRaises(stop, self._receipt, head)
        self.times["ledger_raw.t"] = self.times.pop(key)
        self.assertEqual(self._receipt(head)[0], prior)

    def test_path_coedit_rechecks_file_after_delayed_observations_and_rejects_changed_aliases(self):
        head, prior = self._ledger_review()
        key = "ledger_empty.t"
        target = self.wt / key
        with patch.object(history, "recent_test_reds", lambda *_: (target.chmod(0o755), set())[1]):
            got, saved = self._receipt(head)
        self.assertEqual((got, saved["shadow_omissions"]), (prior, [2]))
        target.chmod(0o644)
        self.assertEqual(self._receipt(head), ([*prior, key], saved))
        target.write_text("changed\n")
        self.assertEqual(self._receipt(head), (prior, saved))
        target.write_text("check(0)\n")
        dup = self.wt / "copy"
        dup.hardlink_to(target)
        self.assertEqual(self._receipt(head), (prior, saved))
        dup.unlink()
        (self.wt / "alias").symlink_to(key)
        self._commit({}, "untimed alias")
        self.assertEqual(self._receipt(self.head())[0], prior)
        self.assertEqual(self._receipt(head), (prior, saved))

    def test_path_coedit_checks_origins_and_deletions_against_unreplaced_trees(self):
        good, prior = self._ledger_review()
        key = "ledger_empty.t"
        self.assertEqual(self._receipt(good)[0], [*prior, key])
        for removed in ("ledger.py", "dot_edit.py", key):
            self.git(self.wt, "checkout", "-q", "--detach", good)
            self.git(self.wt, "rm", "-q", removed)
            self._commit({}, "remove")
            head, replacement = self.head(), good
            if removed == "dot_edit.py":
                # Supply the later tree to the earlier head, inventing a deletion but no new origins.
                replacement = self.git(self.wt, "commit-tree", "HEAD^{tree}", "-p", self.base, "-m", "later")
                self.git(self.wt, "checkout", "-q", "--detach", good)
                head = good
            if removed == key:
                (self.wt / key).write_text("check(0)\n")
            self.git(self.wt, "replace", head, replacement)
            with self.subTest(removed=removed), patch.dict(os.environ):
                os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
                got, saved = self._receipt(head)
                self.assertIn(key, saved["coedit_matches"])
                self.assertEqual(saved["path_matches"][0]["name"], key)
                self.assertEqual(got, prior)
            self.git(self.wt, "replace", "-d", head)

    def test_path_coedit_fit_uses_solo_evidence_before_later_readers_on_retry(self):
        old = "run('fetch', '--as', 'item')\n"
        for before, source, edit, reader, reason in (
                (old, old.replace("fetch", "list"), old + "assert action in ['fetch', 'list']\n", old, "argument_reader"),
                ("sample = make_record(column=PATH)\n", "new\n", "sample = make_record(column=ACTIVE or PATH)\n",
                 "files='*.t'\nkey='column'\nvalue='PATH'\n", "assignment_reader")):
            self._commit({"tool.cfg": before, "edit.t": before + "TITLE\n", "use.t": "edit TITLE\n",
                          "arg.t": reader, "tool_error.t": "assert True\n", "spare.t": "pass\n"}, "base")
            self.base = self.head()
            self._commit({"tool.cfg": source, "edit.t": edit}, "edit")
            head = self.head()
            self.times = {"edit.t": 1, "limit.py": 300, "use.t": 1, "arg.t": 3, "tool_error.t": 2, "spare.t": 8}
            with (patch.object(round_tests, "_ranked", return_value=["limit.py"]),
                  patch.object(history, "round_audit", return_value=({}, self._solo_history((("arg.t", 2),)))),
                  patch.object(round_tests, "fits_receipt", wraps=round_tests.fits_receipt) as fit):
                got, saved = self._receipt(head)
                self.assertEqual([item["reason"] for item in saved["tests"][-3:]],
                                 ["removed_reference", reason, "path_coedit"])
                self.assertEqual(self._receipt(head), (got, saved))
                self.assertEqual([call.args[-1]["solo_matches"] for call in fit.call_args_list], [["arg.t"]] * 2)

    def test_method_reader_adds_only_the_cheapest_importer_to_an_empty_last_slot(self):
        from agentkit import verification_selection

        helper = "class Basket:\n    def discount(self):\n        return 2\n"
        use = "import test_total as shop\ncompute = shop.Basket.discount\n"
        key, peer = "test_other.py", "test_another.py"
        self._commit({"test_total.py": helper, key: use, peer: use}, "base")
        self.base = self.head()
        self._commit({"test_total.py": helper.replace("2", "3")}, "edit")
        head, target = self.head(), self.wt / key
        path = self.round_dir / f"selection-{head}.json"
        self.times = costs = {"test_total.py": 6, key: 2, peer: 4, "limit.py": 180, "recent.py": 119,
                              "part.py": 1, "alert.t": 100}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py", "recent.py"]))
        self.enterContext(patch.object(history, "round_audit", return_value=({}, [])))
        prior = ["test_total.py", "limit.py", "recent.py", "part.py"]
        v = verification_patterns
        with patch.object(v, "method_references", return_value=None):
            _, without = self._receipt(head)
        path.unlink()
        chosen, saved = self._receipt(head)
        frozen = path.read_bytes()
        self.assertEqual((chosen, chosen.fill), ([*prior, key], {"part.py"}))
        added = dict(name=key, reason="method_reader", estimated_seconds=2)
        self.assertEqual(saved, without | {"tests": [*without["tests"], added]})
        self.assertEqual(saved["reference_matches"], [key, peer])

        def check(*extra, **kw):
            self.assertEqual(self._receipt(head, **kw), ([*prior, *extra], saved))
            self.assertEqual(path.read_bytes(), frozen)

        check(key)
        # The edited test's time and the median deadline both bound the cost. Names break a tie.
        for source, one, other, extra in ((6, 6, 7, [key]), (6, 6.1, 7, []), (6, 4, 4, [peer]),
                                          (90, 60, 61, [key]), (90, 60.1, 61, [])):
            with self.subTest(source=source, one=one, other=other):
                self.times = costs | {"test_total.py": source, key: one, peer: other}
                check(*extra)
        # With no importer on the panel there is nothing to compare.
        self.times = {name: cost for name, cost in costs.items() if name not in (key, peer)} | {"linked.py": 3}
        with patch.object(v, "method_references") as read:
            check()
            read.assert_not_called()
        self.times = costs
        # An earlier kind of match keeps the slot.
        with (patch.object(round_tests, "_path_matches", return_value=[dict(name=peer, estimated_seconds=4)]),
              patch.object(verification_coedit, "matches", return_value=[peer])):
            check(peer)
            path.unlink()
            self.assertEqual(self._receipt(head)[1]["tests"][-1]["reason"], "path_coedit")
        path.write_bytes(frozen)
        # An excused file leaves the slot to its peer. One failing the final checks does not.
        check(peer, waiting_on={"fix": {"excused": [f"./{key}::case"]}})
        with patch.object(verification_selection, "RECEIPT", len(frozen)):
            check()
        target.write_text("changed\n")
        check()
        target.write_text(use)
        dup = self.wt / "copy"
        dup.hardlink_to(target)
        check()
        dup.unlink()
        with patch.object(v, "_origins_diff", return_value=""):
            check()
        check(line=LINE)
        with patch.object(v, "method_references", side_effect=SyntaxError):
            check()
        for stop in (gitcall.Stopped, record.StopRequested):
            with patch.object(v, "method_references", side_effect=stop("stop")):
                self.assertRaises(stop, self._receipt, head)
        check(key)

    def test_method_references_need_a_changed_method_of_one_file_beside_its_importers(self):
        v = verification_patterns
        old = ("class Basket:\n    def discount(self):\n        return 2\n    def test_sum(self):\n        return 2\n"
               "    @property\n    def rate(self): return 1\n    @rate.setter\n    def rate(self, n): self.n = n\n")
        new = old.replace("return 2", "return 3", 1)
        load, other, name = "import test_total as shop\n", "import test_local as shop\n", "shop.Basket.discount"
        use = f"{load}compute = {name}\n"
        cases = {
            "body": (old, new, use, True),
            "removed": (old, "class Basket: pass\n", use, True),
            "class_gone": (old, "pass\n", use, True),
            "setter": (old, old.replace("self.n = n", "self.n = 0"), use.replace("discount", "rate"), True),
            "unnamed": (old, new, "def run():\n    import test_total\n    test_total.Basket.discount('\\d')\n", True),
            "imported_twice": (old, new, f"def one():\n    import test_total as shop\n{use}", True),
            # What binds the alias after the use, out of its sight or before a sure import changes nothing.
            **{f"sure_{i}": (old, new, reader, True) for i, reader in enumerate((
                f"{use}shop = 1\n", f"{use}from stock import *\n", f"from stock import *\n{use}", f"{other}{use}",
                f"{use}def one():\n    global shop\n    shop = 1\n",
                f"{load}def one(price):\n    if shop := price: pass\n{name}\n",
                f"{use}def one():\n    shop = 1\n    def two():\n        nonlocal shop\n        shop = 2\n",
                f"{load}[shop for shop in ()]\n{name}\n", f"{load}class Shelf: shop = 1\n{name}\n",
                f"{load}class Shelf:\n    def one(self, shop): pass\n    def two(self): {name}\n",
                f"{load}class Shelf:\n    shop = 1\n    def one(self): {name}\n",
                f"{load}class Shelf:\n    shop = {name}\n", f"{load}def one(price={name}):\n    {other}",
                f"{load}class Shelf:\n    shop = 1\n    class Rack: {name}\n",
                f"{load}class Shelf:\n    {other}    [{name} for _ in ()]\n", f"{other}class Shelf:\n    {load}    {name}\n",
                f"{other}def one():\n    {load}    {name}\n", f"{load}for shop in {name}: pass\n",
                f"{load}[{name} for _ in ()]\nshop = 1\n"))},
            # Here the alias is another thing, or can be.
            **{f"unsure_{i}": (old, new, reader, False) for i, reader in enumerate((
                f"{load}def one():\n    {other}    {name}\n", f"{load}def one():\n    from stock import shop\n    {name}\n",
                f"{load}def one(shop): {name}\n", f"{load}class shop: pass\n{name}\n",
                f"{load}def one(): {name}\nshop = 1\n", f"{load}if stock: shop = 1\n{name}\n",
                f"{other}@{name}\ndef one():\n    {load}", f"{other}def one(price: {name}) -> {name}:\n    {load}",
                f"{other}class Shelf({name}):\n    {load}",
                f"{other}class Shelf:\n    {load}    [{name} for _ in ()]\n",
                f"{load}class Shelf:\n    {other}    def one(self, price: {name} = {name}): pass\n",
                f"{load}class Shelf:\n    {other}    @{name}\n    class Rack({name}, price={name}): pass\n",
                f"{other}class Shelf:\n    if stock:\n        {load}    {name}\n",
                f"{other}class Shelf:\n    {load}    del shop\n    {name}\n",
                f"{other}def one():\n    def two(): {name}\n    two()\none()\n{load}",
                f"{load}prices = ({name} for _ in '1')\nshop = 1\nnext(prices)\n", f"{load}import shop.cart\n{name}\n",
                f"{load}class Shelf:\n    {other}    [_ for _ in {name}]\n",
                f"{load}[{name} for shop in () for _ in {name}]\n", f"{load}[shop := 1 for _ in ()]\n{name}\n",
                f"def one():\n    global shop\n    shop = 1\n{load}one()\n{name}\n",
                f"def one():\n    def two():\n        nonlocal shop\n        shop = 1\n    {load}    two()\n    {name}\n",
                f"{other}def one():\n    global shop\n    {load}    return lambda: {name}\n",
                f"{other}def one():\n    {load}    class Shelf:\n        shop = {name}\n",
                f"{load}match {{}}:\n    case {{**shop}}: {name}\n", f"{load}from stock import *\n{name}\n",
                f"from stock import *\ndef one():\n    {load}{name}\n",
                f"class Shelf:\n    {load}    def one(self): {name}\n"))},
            "replaced": (old, new, f"{load}{name} = 1\n", False),
            "layout": (old, old.replace("return 2", "return (2)  # why", 1), use, False),
            "test_case": (old, old.replace("test_sum(self):\n        return 2", "test_sum(self): pass"),
                          use.replace("discount", "test_sum"), False),
            "gained": (old, old + "    def total(self): pass\n", use.replace("discount", "total"), False),
            "other_method": (old, new, use.replace("discount", "rate"), False),
            "other_class": (old, new, use.replace("Basket", "Cart"), False),
            "class_only": (old, new, use.replace(".discount", "") + "discount = 'shop.Basket.discount'\n", False),
            "other_module": (old, new, use.replace("test_total", "test_totals"), False),
            "elsewhere/below": (old, new, use, False),
            "bad_before": ("def\n", new, use, None), "bad_after": (old, "def\n", use, None),
            "bad_reader": (old, new, use + "def\n", None)}

        def source(name):
            return f"{name.partition('/')[0]}/test_total.py"

        self._commit({path: body for name, (body, _, reader, _) in cases.items()
                      for path, body in ((source(name), body), (f"{name}/reader.py", reader))}
                     | {"body/test_sum.py": old,
                        "body/both.py": f"import test_sum as shop\nfrom stock import *\nif shop:\n    {use}",
                        "body/ended.py": f"import test_sum as shop\nshop = 1\n{name}\n"}, "before")
        before = self.git(self.wt, "write-tree")
        self._commit({source(name): body for name, (_, body, _, _) in cases.items()} | {"body/test_sum.py": new}, "after")
        after = self.git(self.wt, "write-tree")

        def find(edited, *readers):
            return v.method_references(self.wt, before, after, edited, list(readers))

        for name, (_, _, _, found) in cases.items():
            with self.subTest(name), warnings.catch_warnings(action="error"):
                args = [source(name)], f"{name}/reader.py"
                if found is None:
                    self.assertRaises(SyntaxError, find, *args)
                else:
                    self.assertEqual(find(*args), (source(name), {f"{name}/reader.py"}) if found else None)
        both = ["body/test_total.py", "body/test_sum.py"]
        self.assertEqual(find(both, "body/reader.py"), ("body/test_total.py", {"body/reader.py"}))
        self.assertIsNone(find(both, "body/both.py"))
        # It can name either file's, so beside a sure reader the source is still ambiguous.
        self.assertIsNone(find(both, "body/both.py", "body/reader.py"))
        self.assertEqual(find(both, "body/ended.py", "body/reader.py"), ("body/test_total.py", {"body/reader.py"}))
        self.assertEqual(find([both[0], "bad_after/test_total.py"], "body/reader.py"), (both[0], {"body/reader.py"}))
        self.assertIsNone(find(["body/test_total.py", "removed/test_total.py"], "body/reader.py", "removed/reader.py"))
        self.assertIsNone(find(["../bad.py"], "body/reader.py"))
        with patch.object(v, "MAX_CHANGE_BYTES", 1):
            self.assertIsNone(find(both, "body/reader.py"))

    def test_coedit_matches_name_only_unselected_files_once_per_receipt(self):
        chosen = self._coedited()
        with (patch.object(verification_coedit, "matches", wraps=verification_coedit.matches) as read,
              patch.object(verification_patterns, "matches", wraps=verification_patterns.matches) as others):
            # Only alerts the receipt lacks write it again, so only they read the history again.
            for waiting_on, reads in ((None, 1), (None, 1), ("alerts", 2), ("alerts", 2)):
                got, data = self._receipt(self.head(), waiting_on=waiting_on)
                self.assertEqual((got, data["coedit_matches"]), (chosen, ["./dot.t", "cost.t"]))
                self.assertEqual((read.call_count, others.call_count), (reads, reads))
        self.assertEqual([p.name for p in self.round_dir.iterdir()], [f"selection-{self.head()}.json"])

    def test_coedit_matches_omit_unavailable_history_and_keep_the_receipt(self):
        chosen = self._coedited()
        _, whole = self._receipt("a" * 40)
        self.assertEqual(whole.pop("coedit_matches"), ["./dot.t", "cost.t"])
        store = Path(self.git(self.wt, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
        parent = self.git(self.wt, "rev-parse", f"{self.base}~2")
        lost = store / parent[:2] / parent[2:]
        junk = f"\0{self.base}\0\0junk\0\nsrc\0cost.t\0".encode()
        for idx, (target, name, value) in enumerate((
                (verification_coedit, "SECONDS", 0), (verification_delta, "LIMIT", 64),
                (verification_delta, "_git", Mock(return_value=junk)),
                (verification_coedit, "matches", Mock(side_effect=RuntimeError)),
                (verification_coedit, "matches", Mock(return_value=[])))):
            with self.subTest(name=name, idx=idx), patch.object(target, name, value):
                self.assertEqual(self._receipt(str(idx) * 40), (chosen, whole | {"head_sha": str(idx) * 40}))
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(verification_delta, "_git", side_effect=stop):
                self.assertRaises(type(stop), self._receipt, "b" * 40)
        self.assertFalse((self.round_dir / f"selection-{'b' * 40}.json").exists())
        # A shallow checkout lacks the parent its history stops at.
        lost.unlink()
        self.assertIsNone(verification_coedit.matches(self.wt, self.base, {"cost.t": 1}, {"src"}))

    def _module_review(self):
        self._commit({"grid-render.js": "draw()", "view.test": "old", "pane.test": "read('grid-render')",
                      "other.test": "load('grid-render.js')", "alert.t": "pass"}, "together")
        self.base = self.head()
        self._commit({"grid-render.js": "import paint\ndraw()", "view.test": "new"}, "review")
        self.times = {"view.test": 3, "pane.test": 3, "limit.py": round_tests.LONGEST}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        return self.head()

    def test_module_reference_keeps_fill_and_refreshes_evidence_once_per_choice(self):
        head = self._module_review()
        self.times.update({"limit.py": round_tests.LONGEST - 1, "alert.t": 1})
        ordinary = ["view.test", "limit.py", "alert.t"]
        v = verification_patterns
        with (patch.object(verification_coedit, "matches", wraps=verification_coedit.matches) as coedits,
              patch.object(v, "module_references", wraps=v.module_references) as modules,
              patch.object(v, "matches", side_effect=RuntimeError)):
            chosen, saved = self._receipt(head)
            self.assertEqual((list(chosen), chosen.fill), ([*ordinary, "pane.test"], {"alert.t"}))
            self.assertEqual(saved["tests"][-1],
                             dict(name="pane.test", reason="module_reference", estimated_seconds=3))
            self.assertEqual(saved["coedit_matches"], ["pane.test"])
            self.assertEqual(saved["module_matches"], ["pane.test"])
            # Even an unaffordable peer can tie the winner on retry.
            self.times["other.test"] = 4
            self.assertEqual(self._receipt(head), (ordinary, saved))
            del self.times["other.test"]
            got, updated = self._receipt(head, waiting_on={"fixed": True})
            self.assertEqual(got, chosen)
            self.assertEqual(updated["tests"][2]["reason"], "repair_batch_alert")
            self.assertEqual(updated["tests"][-1], saved["tests"][-1])
            self.assertEqual((coedits.call_count, modules.call_count), (3, 3))
        for owner, method in ((verification_coedit, "matches"), (v, "module_references")):
            with patch.object(owner, method, side_effect=OSError):
                self.assertEqual(self._receipt(head), (ordinary, updated))
            for stop in (gitcall.Stopped("stop"), record.StopRequested("stop")):
                with patch.object(owner, method, side_effect=stop):
                    self.assertRaises(type(stop), self._receipt, head)

    def test_module_reference_checks_both_edit_caps_before_history_on_retry(self):
        original = self._module_review()
        self._commit({"whole_edit.py": "short"}, "cheaper edit")
        short = self.head()
        self.times["whole_edit.py"] = 2
        ordinary = ["view.test", "whole_edit.py", "limit.py"]
        for head in (original, short):
            got, saved = self._receipt(head)
            self.assertEqual(got, ordinary)
            self.assertEqual(saved["module_matches"], ["pane.test"])
        self._commit({"whole_edit.py": "pass\n"}, "restore cheaper edit")
        with (patch.object(verification_coedit, "matches") as coedits,
              patch.object(verification_patterns, "module_references") as modules):
            self.assertEqual(self._receipt(short), (["view.test", "limit.py"], saved))
            coedits.assert_not_called()
            modules.assert_not_called()
        self.times["pane.test"] = 2
        self.assertEqual(self._receipt(short), (["view.test", "limit.py", "pane.test"], saved))

    def test_module_retry_needs_both_a_unique_source_name_and_a_reachable_reader(self):
        sources = {"a/index.js": "old", "b/index.js": "old", ".config.js": "old"}
        self._commit({**sources, "view.test": "old", "pane.test": "read('index.js')"}, "together")
        self.base = self.head()
        self.times = {"view.test": 3, "pane.test": 2, "limit.py": round_tests.LONGEST}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        for edits in (["a/index.js", "b/index.js"], [".config.js"], ["a/index.js"]):
            if edits == ["a/index.js"]:
                (self.wt / "compat.test").symlink_to("pane.test")
            self._commit({**sources, "view.test": "new", **dict.fromkeys(edits, "import paint")}, "review")
            head = self.head()
            first = self._receipt(head)
            self.assertEqual(first[0], ["view.test", "limit.py"])
            with patch.object(verification_coedit, "_history") as walk:
                self.assertEqual(self._receipt(head), first)
                walk.assert_not_called()

    def test_module_reference_keeps_a_full_receipt_readable(self):
        from agentkit import verification_selection

        head = self._module_review()
        self.times["limit.py"] -= 20
        self.times.update({f"part.py::case{i}": 1 for i in range(20)})
        chosen, saved = self._receipt(head)
        path = self.round_dir / f"selection-{head}.json"
        path.unlink()
        self.assertEqual(saved["tests"][-1]["reason"], "module_reference")
        self.assertEqual(saved["coedit_matches"], ["pane.test"])
        self.assertEqual(saved["module_matches"], ["pane.test"])
        # Leave exactly the room the receipt had before adding the reader.
        limit = len(json.dumps(dict(saved, tests=saved["tests"][:-1]))) + 1
        with patch.object(verification_selection, "RECEIPT", limit):
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertLessEqual(path.stat().st_size, limit)

        path.unlink()
        self.times["part.py::文書の読み込み"] = self.times.pop("part.py::case0")
        chosen, saved = self._receipt(head)
        limit = self._check_compact_receipts(head, chosen, saved)
        path.unlink()
        with patch.object(verification_selection, "RECEIPT", limit - 1):
            self.assertEqual(self._receipt(head)[1]["tests"], saved["tests"])
            self.assertLess(path.stat().st_size, limit)

    def test_unpublishable_roster_skips_receipt_observations(self):
        from agentkit import verification_selection

        head = self._module_review()
        self.keep_times({"view.test": 3, "limit.py": round_tests.LONGEST})
        with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
              patch.object(land, "red_tests", return_value=()),
              patch.object(verification_selection, "RECEIPT", 100),
              patch.object(verification_coedit, "matches") as coedits,
              patch.object(verification_patterns, "matches") as patterns):
            for _ in range(2):
                self.assertEqual(round_tests.chosen(self.loop(head=head)), (SHARDED, ["view.test", "limit.py"]))
            coedits.assert_not_called()
            patterns.assert_not_called()
        self.assertFalse((self.round_dir / f"selection-{head}.json").exists())

    def test_module_reference_ignores_an_unrelated_symlink_loop(self):
        self._module_review()
        (self.wt / "loop").symlink_to("loop")
        self._commit({}, "recursive fixture")
        head = self.head()
        chosen, saved = self._receipt(head)
        self.assertEqual(chosen, ["view.test", "limit.py", "pane.test"])
        self.assertEqual(self._receipt(head), (chosen, saved))

    def test_module_reference_requires_an_uncovered_regular_whole_file(self):
        head = self._module_review()
        self.times["alert.t"] = round_tests.LONGEST
        ordinary = ["view.test", "limit.py"]
        chosen, saved = self._receipt(head)
        self.assertEqual(chosen, [*ordinary, "pane.test"])
        alias = self.wt / "alias#file"
        alias.symlink_to("pane.test")
        with patch.object(verification_coedit, "matches") as coedits:
            for name in ("./pane.test::case", "alias#file#block", "alias#file::case"):
                wait = {"fix": {"excused": [name]}}
                self.assertEqual(self._receipt(head, waiting_on=wait), (ordinary, saved))
            (self.wt / "red.t").symlink_to("pane.test")
            self.assertEqual(self._receipt(head), (ordinary, saved))
            (self.wt / "red.t").unlink()
            self.times["./pane.test::case"] = 1
            self.times["limit.py"] -= 1
            self.assertEqual(self._receipt(head), ([*ordinary, "./pane.test::case"], saved))
            del self.times["./pane.test::case"]
            self.times["./pane.test"] = self.times.pop("pane.test")
            self.assertEqual(self._receipt(head), (ordinary, saved))
            self.times["pane.test"] = self.times.pop("./pane.test")
            (self.wt / "pane.test").unlink()
            (self.wt / "pane.test").symlink_to("view.test")
            self.assertEqual(self._receipt(head), (ordinary, saved))
            coedits.assert_not_called()

    def test_module_matches_reuse_coedits_once_per_receipt_and_read_reviewed_git_objects(self):
        self._commit({"grid-render.js": "draw()\n", "view.test": "old\n", "pane.test": "read('grid-render')\n",
                      "other.test": "grid-render\n", "noise.test": "read('grid-renderer')\n",
                      "edited.test": "read('grid-render')\n", "chmod.test": "read('grid-render')\n",
                      "alert.t": "pass\n"}, "before")
        self.base = self.head()
        os.chmod(self.wt / "chmod.test", 0o755)
        self._commit({"grid-render.js": "    import {draw} from './paint.mjs'\ndraw()\n",
                      "view.test": "new\n", "edited.test": "read('grid-render') # changed\n"}, "reviewed")
        head = self.head()
        # Move the checkout and corrupt disk copies: module_matches must read base and reviewed Git trees.
        os.chmod(self.wt / "chmod.test", 0o644)
        self._commit({"grid-render.js": "draw()\n", "edited.test": "read('grid-render')\n"}, "moved")
        (self.wt / "pane.test").write_text("wiped on disk\n")
        # With no affordable module reader, only the argument scan needs the edits on retry.
        self.times = {"view.test": 0.5, "./pane.test": 3, "other.test": 5, "noise.test": 1,
                      "edited.test": 4, "chmod.test": 6, "alert.t": 1, "limit.py": round_tests.LONGEST - 1}
        path = self.round_dir / f"selection-{head}.json"
        v = verification_patterns
        with (patch.object(round_tests, "_ranked", return_value=["limit.py"]),
              patch.object(verification_coedit, "matches", wraps=verification_coedit.matches) as coedit,
              patch.object(verification_coedit, "edits", wraps=verification_coedit.edits) as edits,
              patch.object(v, "module_references", wraps=v.module_references) as mods):
            for attempt, (waiting_on, reads) in enumerate(((None, 1), (None, 1), ("alerts", 2), ("alerts", 2)), 1):
                chosen, saved = self._receipt(head, waiting_on=waiting_on)
                self.assertEqual(chosen, ["view.test", "limit.py", "alert.t"])
                self.assertTrue({"./pane.test", "other.test", "noise.test", "edited.test", "chmod.test"}
                                <= set(saved["coedit_matches"]))
                self.assertEqual(saved["module_matches"], ["./pane.test"])
                self.assertEqual((coedit.call_count, edits.call_count, mods.call_count), (reads, attempt, reads))
        path.unlink()
        without = saved.copy()
        del without["module_matches"]
        with patch.object(round_tests, "_ranked", return_value=["limit.py"]):
            for fail in (Mock(return_value=None), Mock(return_value=[]), Mock(side_effect=RuntimeError)):
                with patch.object(v, "module_references", fail):
                    self.assertEqual(self._receipt(head, waiting_on="alerts"),
                                     (["view.test", "limit.py", "alert.t"], without))
                path.unlink()
            for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
                with patch.object(v, "module_references", side_effect=stop):
                    self.assertRaises(type(stop), self._receipt, head)
                self.assertFalse(path.exists())
        # A timed edit (even via normalized alias) is excluded, and an oversized receipt drops module_matches.
        self.times["./grid-render.js"] = 1
        with patch.object(round_tests, "_ranked", return_value=["limit.py"]):
            self.assertNotIn("module_matches", self._receipt(head)[1])
        del self.times["./grid-render.js"]
        path.unlink()
        from agentkit import verification_selection
        with (patch.object(round_tests, "_ranked", return_value=["limit.py"]),
              patch.object(verification_selection, "RECEIPT", len(json.dumps(without, sort_keys=True)) + 1)):
            self.assertEqual(self._receipt(head, waiting_on="alerts")[1], without)

    def test_module_references_match_first_import_or_export_and_unambiguous_quoted_names(self):
        v = verification_patterns
        old_src = ("src/grid-render.js", "src/2d.grid-v1.min.js", "src/_util", "src/.hidden.js",
                   "src/-dash.js", "src/caf\u00e9.js", "src/has space.js", "a/dup.js", "b/dup.js", "b/dup.ts",
                   "a/mix.js", "b/mix.js.map", "a/bare", "b/bare.js", "fixtures/issue#42/grid-render.js",
                   "src/timed.js", "src/bin.js")
        files = {**dict.fromkeys(old_src, "old\n"), "src/raw.js": "old\0\n",
                 "t_single.t": "read('grid-render')\n", "t_double.t": 'read("2d.grid-v1.min.js")\n',
                 "t_tick.t": "read(`_util`)\n", "t_stem2.t": "read('2d.grid-v1.min')\n",
                 "t_adj.t": 'load(""or"grid-render")\n', "t_deep.t": "read('2d.grid-v1')\n",
                 "t_miss.t": "read('grid-render\") grid-render 'a/grid-render'\n",
                 "t_badname.t": "read('.hidden') read('-dash') read('caf\u00e9') read('has space')\n",
                 "t_dup_stem.t": "read('dup')\n", "t_dup_ts.t": "read('dup.ts')\n",
                 "t_mix_base.t": "read('mix.js')\n", "t_mix_stem.t": "read('mix')\n",
                 "t_bare.t": "read('bare')\n", "t_bare_js.t": "read('bare.js')\n",
                 "t_both.t": "read('grid-render'); read(`_util`)\n", "t_bin.t": "read('grid-render')\0\n",
                 "t_changed.t": "read('grid-render')\n", "t_timed.t": "read('timed')\n"}
        (self.wt / "t_link.t").symlink_to("t_single.t")
        self._commit(files, "before")
        before = self.git(self.wt, "write-tree")
        self._commit({
            "src/grid-render.js": "  import {a} from './b'\ndraw()\n",
            "src/2d.grid-v1.min.js": "\texport const v = 1\n",
            "src/_util": "import'./side.js'\n", "src/.hidden.js": "import x\n",
            "src/-dash.js": "import x\n", "src/caf\u00e9.js": "import x\n", "src/has space.js": "import x\n",
            "a/dup.js": "import x\n", "b/dup.js": "plain\n", "b/dup.ts": "export * from './x'\n",
            "a/mix.js": "import{x}from'./y'\n", "b/mix.js.map": "plain\n",
            "a/bare": "import*as x from'./y'\n", "b/bare.js": "import\"./y\"\n",
            "fixtures/issue#42/grid-render.js": "export const x = 2\n",
            "src/timed.js": "import x\n", "src/raw.js": "import x\n", "src/bin.js": "import x\0\n",
            "t_changed.t": "read('grid-render') # edit\n", "t_added.t": "read('grid-render')\n",
        }, "after")
        after = self.git(self.wt, "write-tree")
        probe = lambda ed, rd, timed=set(): v.module_references(self.wt, before, after, ed, timed, rd)
        noise = ["t_miss.t", "t_bin.t", "t_changed.t", "t_added.t", "t_link.t"]
        for ed, rd, want in (
                (["src/grid-render.js"], ["t_single.t", *noise], ["t_single.t"]),
                (["src/grid-render.js"], ["t_adj.t", *noise], ["t_adj.t"]),
                (["fixtures/issue#42/grid-render.js"], ["t_single.t"], ["t_single.t"]),
                (["src/grid-render.js", "fixtures/issue#42/grid-render.js"], ["t_single.t"], []),
                (["src/2d.grid-v1.min.js"], ["t_double.t", "t_deep.t"], ["t_double.t"]),
                (["src/2d.grid-v1.min.js"], ["t_double.t", "t_stem2.t"], []),
                (["src/_util"], ["t_tick.t", *noise], ["t_tick.t"]),
                (["src/grid-render.js", "src/_util"], ["t_both.t", *noise], ["t_both.t"]),
                (["src/grid-render.js", "src/_util"], ["t_single.t", "t_tick.t"], []),
                (["src/.hidden.js", "src/-dash.js", "src/caf\u00e9.js", "src/has space.js"], ["t_badname.t"], []),
                (["a/dup.js", "b/dup.js", "b/dup.ts"], ["t_dup_stem.t"], []),
                (["a/dup.js", "b/dup.js", "b/dup.ts"], ["t_dup_ts.t"], ["t_dup_ts.t"]),
                (["a/mix.js", "b/mix.js.map"], ["t_mix_base.t"], []),
                (["a/mix.js", "b/mix.js.map"], ["t_mix_stem.t"], ["t_mix_stem.t"]),
                (["a/bare", "b/bare.js"], ["t_bare.t"], []),
                (["a/bare", "b/bare.js"], ["t_bare_js.t"], ["t_bare_js.t"])):
            self.assertEqual(probe(ed, rd), want, (ed, rd))
        self.assertEqual(probe(["src/timed.js", "src/raw.js", "src/bin.js"], ["t_timed.t", "t_single.t"],
                               {"src/timed.js"}), [])
        # Lexical marker boundaries and pre-existing import/export checks (including Unicode bindings).
        for pre, post, want in (
                ("old", "import $ from 'x'\n", ["t_single.t"]), ("old", "import _ from 'x'\n", ["t_single.t"]),
                ("old", "import \u03c0 from './c.js'\n", ["t_single.t"]),
                ("import \u03c0 from './d.js'\n", "import \u03c0 from './d.js'\nexport const t = 2\n", []),
                ("old", "a\r\n  export\t{x}\r\n", ["t_single.t"]), ("old", "export 'x'\n", ["t_single.t"]),
                ("import x\n", "export const y = 1\n", []), ("export const x = 1\n", "import y\n", []),
                ("old", "import ('x')\n", []), ("old", "exports.a = 1\n", []), ("old", "export{a}\n", []),
                ("old", "import.meta.url\n", []), ("old", "import 1\n", []), ("old", "// import x\n", []),
                ("old", "x import y\n", []), ("old", "IMPORT x\n", [])):
            self._commit({"src/grid-render.js": pre}, "pre")
            t0 = self.git(self.wt, "write-tree")
            self._commit({"src/grid-render.js": post}, "post")
            t1 = self.git(self.wt, "write-tree")
            self.assertEqual(v.module_references(self.wt, t0, t1, ["src/grid-render.js"], set(), ["t_single.t"]),
                             want, (pre, post))

    def test_module_references_decline_bad_inputs_excess_and_unavailable_objects(self):
        self._commit({"src/mod.js": "old", "a.t": "read('mod')", "b.t": "other"}, "pre")
        before = self.git(self.wt, "write-tree")
        self._commit({"src/mod.js": "import x\n"}, "post")
        after = self.git(self.wt, "write-tree")
        v = verification_patterns
        probe = lambda ed=["src/mod.js"], rd=["a.t", "b.t"], timed=set(), left=before, right=after: (
            v.module_references(self.wt, left, right, ed, timed, rd))
        for bad in (None, "src/mod.js", [None], ["./src/mod.js"], ["../src/mod.js"], ["a//b"], ["a\0b"], ["\ud800"]):
            self.assertIsNone(probe(ed=bad))
            self.assertIsNone(probe(rd=bad))
        for bad in (["a::b"], ["a#1"]):
            self.assertIsNone(probe(rd=bad))
        # Mode-only edited files still count toward MAX_CHANGE_BYTES in removed_references.
        self._commit({"unchanged.py": "x" * 20}, "mode")
        t0 = self.git(self.wt, "write-tree")
        os.chmod(self.wt / "unchanged.py", 0o755)
        self._commit({}, "chmod")
        t1 = self.git(self.wt, "write-tree")
        with patch.object(v, "MAX_CHANGE_BYTES", 39):
            self.assertIsNone(v.removed_references(self.wt, t0, t1, ["unchanged.py"], ["a.t"]))
        for bad in (None, "HEAD", self.head(), before[:12], before.upper(), "0" * 40, "a" * 64):
            self.assertEqual((probe(left=bad), probe(right=bad)), (None, None))
        for bad in (None, "src/mod.js", b"src/mod.js", [None], [f"t{i}" for i in range(v.MAX_TESTS + 1)]):
            self.assertIsNone(probe(timed=bad))
        self.assertEqual((probe(ed=["src/mod.js"] * (v.MAX_CHANGED + 1)), probe(rd=["a.t"] * (v.MAX_OUTPUT + 1))),
                         (None, None))
        size = len("old") + len("import x\n") + len("read('mod')") + len("other")
        with patch.object(v, "MAX_CHANGE_BYTES", size):
            self.assertEqual(probe(), ["a.t"])
        with patch.object(v, "MAX_CHANGE_BYTES", size - 1), patch.object(v, "_read_blobs", side_effect=AssertionError):
            self.assertIsNone(probe())
        for method in ("_blob_sizes", "_read_blobs"):
            with patch.object(v, method, return_value=None):
                self.assertIsNone(probe())
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(v, "_read_blobs", side_effect=stop):
                self.assertRaises(type(stop), probe)

    def test_reintroduced_edit_is_observed_only_when_writing_the_proposal(self):
        src, test = "client/page.style", "checks/header.t"
        broad = "a > * {\nb > * {\n"
        self._commit({src: broad}, "old")
        self._commit({src: "a > .ok {\nb > .ok {\n", test: "check\n"}, "fix")
        self.base = self.head()
        self._commit({src: broad}, "reintroduce")
        head = self.head()
        path = self.round_dir / f"selection-{head}.json"
        self.times = {"limit.py": round_tests.LONGEST, test: 2}
        with patch.object(round_tests, "_ranked", return_value=["limit.py"]):
            with patch.object(verification_coedit, "reintroduced", wraps=verification_coedit.reintroduced) as read:
                chosen, data = self._receipt(head)
                self.assertEqual(self._receipt(head), (chosen, data))
                read.assert_called_once()
            self.assertEqual(chosen, ["limit.py"])
            self.assertEqual([item["name"] for item in data["tests"]], chosen)
            self.assertEqual(data.pop("reintroduced_matches"), [test])
            path.unlink()
            with patch.object(verification_coedit, "reintroduced", side_effect=RuntimeError):
                self.assertEqual(self._receipt(head), (chosen, data))
        path.unlink()
        self.times = {test: 2}
        chosen, data = self._receipt(head)
        self.assertEqual(chosen, [test])
        self.assertNotIn("reintroduced_matches", data)

    def test_reintroduced_matches_sole_two_file_fix_and_ignores_checkout_state(self):
        src, t1, t2, t3 = "client/page.style", "checks/one.t", "checks/two.t", "checks/merge.t"
        broad, fixed, probe = "a > * + * {\nb > * + * {\n", "a > .ok {\nb > .ok {\n", verification_coedit.reintroduced
        for body in ({t1: "v1\n"}, {t1: "v2\n"}):
            self._commit({src: broad}, "b")
            self._commit({src: fixed, **body}, "fix")
        for branch, steps in (("side", ({src: broad}, {src: fixed, t2: "s\n"}, {"extra": "3\n"})),
                              ("two", ({src: fixed}, {t3: "m\n"}))):
            if branch == "two":
                self._commit({src: broad}, "before merge")
            self.git(self.wt, "checkout", "-qb", branch)
            for files in steps:
                self._commit(files, branch)
            self.git(self.wt, "checkout", "-q", "-")
            self.git(self.wt, "merge", "-q", "--no-ff", "-m", branch, branch)
        base = self.head()
        self._commit({src: fixed + "c >\t*{\nd >* {\n"}, "reintroduce")
        head = self.head()
        self._commit({src: broad, t1: "late\n"}, "advance")
        (self.wt / t1).unlink()
        (self.wt / "alias.t").symlink_to(t1)
        self.git(self.wt, "replace", base, head)
        with patch.object(verification_patterns, "_read_blobs", wraps=verification_patterns._read_blobs) as read:
            self.assertEqual(probe(self.wt, base, head, {t1: 2.5, t2: 2}), [t1])
        oids = [oid for call in read.call_args_list for oid in call.args[1]]
        self.assertEqual(len(oids), len(set(oids)))
        self.assertEqual(probe(self.wt, base, head, {t1: 2, t3: 3}), [])
        for skip in ({t3}, {f"./{t3}"}, {f"{t3}::case"}, {f"{t3}#1"}, {f"./{t3}::case"}):
            self.assertEqual(probe(self.wt, base, head, {t1: 2, t3: 3}, skip), [t1])
        for alias in ("alias.t", f"checks/../{t1}"):
            self.assertEqual(probe(self.wt, base, head, {t1: 2}, {alias}), [t1])

    def test_reintroduced_checks_line_counts_thresholds_and_direction(self):
        src, test, probe = "core/rules.css", "checks/rules.t", verification_coedit.reintroduced
        for pre, post in (("a > * {\nb > * {\nc > * {\n", "a > * {\nb > * {\n"),
                          ("a > * x\nb > * x\n", "a .ok\nb .ok\n"), ("a * { x\nb * { x\n", "a .ok\nb .ok\n")):
            self._commit({src: pre}, "pre")
            self._commit({src: post, test: pre}, "post")
        split_base = self.head()
        self._commit({src: "a .ok\nb .ok\nc > * {\nd > * {\n"}, "split")
        self.assertEqual(probe(self.wt, split_base, self.head(), {test: 2}), [])
        self._commit({src: "a > * {\nb > * {\n"}, "two")
        self._commit({src: "x\n", test: "both\n"}, "drop")
        base = self.head()
        for body in ("x >* { y >* {\n", "x >* {\n", "a >* @\nb >* @\n", "a >_*_{\nb >_*_{\n", "a * > {\nb * > {\n", "x\n"):
            self._commit({src: body}, "no match")
            self.assertEqual(probe(self.wt, base, self.head(), {test: 2}), [])
        self._commit({src: "x\na > * {\nb > * {\n"}, "rise")
        head = self.head()
        self.assertEqual(probe(self.wt, base, head, {test: 2}), [test])
        self.assertEqual(probe(self.wt, head, base, {test: 2}), [])
        self.assertEqual(probe(self.wt, base, base, {test: 2}), [])
        self._commit({src: "a > * {\nb > * {\n", test: "rise\n"}, "past rise")
        wrong_base = self.head()
        self._commit({src: "x\n"}, "drop")
        self.assertEqual(probe(self.wt, wrong_base, self.head(), {test: 2}), [])

    def test_reintroduced_omits_ineligible_history_sources_and_tests(self):
        src, test, gone, link, moved = "app/style", "tests/ok.t", "tests/gone.t", "tests/link.t", "tests/m.t"
        broad, fixed, probe = "a > * {\nb > * {\n", "a .ok\nb .ok\n", verification_coedit.reintroduced
        bad_names = ("bad:t", "bad t", "bad\\t", "bad#1")
        self._commit({src: broad, gone: "1", link: "1", moved: "1", **dict.fromkeys(bad_names, "1")}, "seed")
        self._commit({src: fixed, test: "ok", "run.sh": "#!/bin/sh\n"}, "three")
        for prep, files in (
            (lambda: (self.wt / "run.sh").chmod(0o755), {}),
            (lambda: self.git(self.wt, "rm", "-q", gone), {}),
            (lambda: None, {gone: "3"}),
            (lambda: self.git(self.wt, "rm", "-q", gone), {}),
            (lambda: None, {link: "2"}),
            (lambda: ((self.wt / link).unlink(), (self.wt / link).symlink_to(src)), {}),
            (lambda: self.git(self.wt, "mv", moved, "tests/m2.t"), {}),
            *((lambda: None, {bad: "2"}) for bad in bad_names),
        ):
            self._commit({src: broad}, "b")
            prep()
            self._commit({src: fixed, **files}, "f")
        self._commit({src: broad + "\0"}, "bin")
        self._commit({src: fixed, test: "bin"}, "bin fix")
        early_base = self.head()
        self._commit({src: broad}, "vp")
        self._commit({src: fixed, test: "vf"}, "valid")
        base = self.head()
        self._commit({"u": "1"}, "push")
        after = self.head()
        self._commit({src: broad}, "re")
        head = self.head()
        times = dict.fromkeys((test, gone, link, "tests/m2.t", *bad_names, f"./{test}", f"{test}::c1"), 2)
        self.assertEqual(probe(self.wt, base, head, times), [test])
        self.assertEqual(probe(self.wt, base, head, {"run.sh": 2}), ["run.sh"])
        self.assertEqual(probe(self.wt, base, head, times | {"run.sh": 2}), [])
        self.assertEqual(probe(self.wt, early_base, head, {test: 2}), [])
        with patch.object(verification_coedit, "COMMITS", 1):
            self.assertEqual(probe(self.wt, base, head, {test: 2}), [test])
            self.assertEqual(probe(self.wt, after, head, {test: 2}), [])
        for bad_times in ({src: 1, test: 2}, {f"./{src}": 1, test: 2}, {f"{src}::c": 1, test: 2},
                          {src: 0, test: 2}, {f"./{test}": 2}, {f"{test}::c": 2},
                          *({test: val} for val in (0, -1, True, float("inf"), float("nan"), 10 ** 400, "2"))):
            self.assertEqual(probe(self.wt, base, head, bad_times), [])
        self._commit({src: broad + "\0"}, "bin head")
        self.assertEqual(probe(self.wt, base, self.head(), {test: 2}), [])
        os.chmod(self.wt / test, 0o755)
        self._commit({src: broad}, "chmod")
        self.assertEqual(probe(self.wt, base, self.head(), {test: 2}), [])

    def test_raw_history_accepts_only_git_modes_paired_with_their_object_ids(self):
        def added(mode, oid="1" * 40):
            row = f":000000 {mode} {'0' * 40} {oid} A\0file\0"
            return verification_coedit._raw_entries(row.encode(), 40)

        for mode in ("100644", "100755", "120000", "160000"):
            with self.subTest(mode=mode):
                self.assertIn("file", added(mode))
                self.assertIsNone(added(mode, "0" * 40))
        for mode in ("000000", "100600", "100648", "0100644", "644"):
            with self.subTest(mode=mode):
                self.assertIsNone(added(mode))

    def test_reintroduced_declines_bad_inputs_excess_and_unavailable_history(self):
        src, test, probe = "lib/a.css", "tests/a.t", verification_coedit.reintroduced
        broad, fixed = "a > * {\nb > * {\n" + "x\n" * 60, "a .ok\nb .ok\n" + "x\n" * 60
        for tag in ("1", "2"):
            self._commit({src: broad}, f"b{tag}")
            self._commit({src: fixed, test: tag}, f"f{tag}")
        base = self.head()
        after = fixed + "c > * {\nd > * {\n"
        self._commit({src: after}, "h")
        head = self.head()
        self.git(self.wt, "tag", "-am", "annotated", "v1", base)
        tag, tree = self.git(self.wt, "rev-parse", "v1"), self.git(self.wt, "rev-parse", f"{base}^{{tree}}")
        for bad in (None, "HEAD", base[:12], base.upper(), "0" * 40, "1" * 40, "a" * 64, tag, tree):
            self.assertIsNone(probe(self.wt, bad, head, {test: 2}))
            self.assertIsNone(probe(self.wt, base, bad, {test: 2}))
        for args in ((self.root / "missing", base, head, {test: 2}), (object(), base, head, {test: 2}),
                     (os.fsencode(self.wt), base, head, {test: 2}), (self.wt, base, head, None),
                     (self.wt, base, head, [test]),
                     *((self.wt, base, head, {test: 2}, ex) for ex in (None, test, 123, [None]))):
            self.assertIsNone(probe(*args))
        for bound in ("MAX_TESTS", "MAX_CHANGED"):
            with patch.object(verification_patterns, bound, 0):
                self.assertIsNone(probe(self.wt, base, head, {test: 2}))
        charged = 2 * (len(broad) + len(fixed)) + len(fixed) + len(after)
        with patch.multiple(verification_patterns, MAX_CHANGE_BYTES=1, MAX_BYTES=charged):
            self.assertEqual(probe(self.wt, base, head, {test: 2}), [test])
        with (patch.object(verification_patterns, "MAX_BYTES", charged - 1),
              patch.object(verification_patterns, "_read_blobs", side_effect=AssertionError)):
            self.assertIsNone(probe(self.wt, base, head, {test: 2}))
        for target, attr, val in ((verification_coedit, "SECONDS", 0), (verification_delta, "LIMIT", 64),
                                  (verification_delta, "_git", Mock(return_value=b"\0junk\0")),
                                  (verification_patterns, "_blob_sizes", Mock(return_value=None)),
                                  (verification_patterns, "_read_blobs", Mock(return_value=None))):
            with self.subTest(attr=attr), patch.object(target, attr, val):
                self.assertIsNone(probe(self.wt, base, head, {test: 2}))
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            for target, attr in ((verification_delta, "_git"), (verification_patterns, "_read_blobs"),
                                 (local_objects, "reader")):
                with patch.object(target, attr, side_effect=stop):
                    self.assertRaises(type(stop), probe, self.wt, base, head, {test: 2})
        store = Path(self.git(self.wt, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
        parent = self.git(self.wt, "rev-parse", f"{base}~2")
        (store / parent[:2] / parent[2:]).unlink()
        self.assertIsNone(probe(self.wt, base, head, {test: 2}))

    def test_integrated_sample_needs_original_rules_and_one_sealed_split_command(self):
        def commit(name, rule=None):
            if rule is not None:
                (self.repo / "AGENTS.md").write_text(f"---\ntests: {rule}\n---\n")
            (self.repo / "file").write_text(name)
            self.git(self.repo, "add", ".")
            self.git(self.repo, "commit", "-qm", name)
            return self.git(self.repo, "rev-parse", "HEAD")
        base, head = commit("target", SHARDED), commit("integrated")
        revised, unsplit = commit("revised", f"{SHARDED}\nnote: revised"), commit("unsplit", LINE)
        def sealed(at, *checks, origin=base):
            own = verification_history.root(self.repo, at)
            shadow = verification_history.root(self.repo, origin), own, checks
            return origin, at, "acme/main", own, landing_history._shadow_payload("acme/main", own, at, shadow)
        args = sealed(head, SHARDED)
        tree, seal = args[3:]
        # The checkout's own uncommitted rule is never what the sample checks.
        (self.repo / "AGENTS.md").write_text("---\ntests: false\n---\n")
        got = verification_service.integrated(self.repo, *args)
        self.assertEqual(got, verification_history.subject(self.repo, head))
        self.assertEqual(got[0], tree)
        for args in (sealed(head, SHARDED, "extra"), sealed(head, "other"), sealed(revised, SHARDED),
                     sealed(unsplit, LINE, origin=unsplit), (head, head, "acme/main", tree, seal),
                     (base, base, "acme/main", tree, seal), (base, "HEAD", "acme/main", tree, seal),
                     (base, head, "acme/main", tree.upper(), seal),
                     (base, head, "acme/main", tree, seal.replace(":", ": ")), (base, head, "", tree, None)):
            with self.subTest(args=args):
                self.assertIsNone(verification_service.integrated(self.repo, *args))
        def located(find):
            return type("Located", (), {"__fspath__": lambda _: find()})()
        self.assertEqual(verification_service.integrated(
            located(lambda: str(self.repo)), base, head, "acme/main", tree, seal), got)
        for repo in (object(), os.fsencode(self.repo), located(lambda: self.repo),
                     located(lambda: os.stat("acme\0")),
                     located(lambda: str((self.root / "moved").resolve(strict=True)))):
            self.assertIsNone(verification_service.integrated(repo, base, head, "acme/main", tree, seal))
        for exc in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(local_objects, "reader", side_effect=exc):
                self.assertRaises(type(exc), verification_service.integrated,
                                  self.repo, base, head, "acme/main", tree, seal)

    def _solo_setup(self):
        self._commit({"AGENTS.md": f"---\ntests: {SHARDED}\n---\n", "app.inc": "run\n",
                      "lint.test": "scan\n", "style.test": "fmt\n", "dir/sub.test": "sub\n",
                      "alert.t": "check\n", "whole_edit.py": "old\n"}, "solo base")
        self.base = self.head()
        self._commit({"app.inc": "changed\n", "whole_edit.py": "new\n"}, "solo change")
        self.times = {"whole_edit.py": 0.2, "lint.test": 30, "style.test": 2, "limit.py": 300}
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        return self.head()

    def _solo_history(self, counts=(("lint.test", 4), ("style.test", 2), ("limit.py", 2))):
        rows, idx = [], 0
        for name, n in counts:
            for _ in range(n):
                rows.append((f"r{idx}", f"{name}::c{idx}", frozenset({f"f{idx}"}), 1))
                idx += 1
        return rows

    def test_solo_matches_adds_dominant_unrelated_file_within_share_budget(self):
        head = self._solo_setup()
        path = self.round_dir / f"selection-{head}.json"
        # Selected case covers part.py while its qualifying runs stay in the denominator; a run
        # shared across two files counts once in the denominator; ignored rows add nothing.
        self.times.update({"part.py": 10, "part.py::c0": 1, "limit.py": 299, "zero.test": 0,
                           "inf.test": float("inf"), "case_only.test::c": 1})
        rows = [
            ("r0", "lint.test::a", frozenset({"a", "b"}), 1),
            ("r0", "lint.test::b", frozenset({"a", "b"}), 1),
            ("r1", "lint.test::a", frozenset({"b", "c"}), 1),
            ("r2", "lint.test::a", frozenset({"c", "a"}), 1),
            ("r3", "lint.test::a", frozenset({"d"}), 1),
            ("r4", "style.test", frozenset({"e"}), 1),
            ("r5", "style.test", frozenset({"f"}), 1),
            ("r6", "part.py::c9", frozenset({"g"}), 1),
            ("r7", "limit.py::c1", frozenset({"h"}), 1),
            ("r7", "part.py::c2", frozenset({"h"}), 1),
            ("bad0", "lint.test", frozenset(), 1),
            ("bad1", "style.test", frozenset({"x"}), 2),
            ("bad2", "style.test", frozenset({"y"}), True),
            ("bad3", "zero.test", frozenset({"z"}), 1),
            ("bad4", "inf.test", frozenset({"z"}), 1),
            ("bad5", "case_only.test::c", frozenset({"z"}), 1),
            ("bad6", "missing.test", frozenset({"z"}), 1),
        ]
        with (patch.object(round_tests, "_ranked", return_value=["part.py::c0", "limit.py"]),
              patch.object(history, "round_audit", return_value=({}, rows)) as audit):
            chosen, data = self._receipt(head)
            self.assertEqual(audit.call_count, 1)
        self.assertEqual(chosen, ["whole_edit.py", "part.py::c0", "limit.py", "lint.test", "style.test"])
        self.assertEqual(data["solo_matches"], ["lint.test"])
        self.assertEqual(data["tests"][-2], dict(name="lint.test", reason="solo_failure", estimated_seconds=30))

        def check(past, want):
            with patch.object(history, "round_audit", return_value=({}, past)):
                got, saved = self._receipt(head)
            self.assertEqual(got, ["whole_edit.py", "limit.py", "part.py::c0", *want])
            self.assertEqual(saved.get("solo_matches", []), want)
            path.unlink()

        # Exact rational bound: 3 / 100 * 60 == 1.8 even where binary float is 1.7999999999999998.
        path.unlink()
        hundred = ([("s0", "lint.test", frozenset({"a"}), 1), ("s1", "lint.test", frozenset({"b"}), 1),
                    ("s2", "lint.test", frozenset({"c"}), 1)]
                   + [(f"l{i}", "limit.py", frozenset({f"p{i}"}), 1) for i in range(97)])
        for cost, want in ((1.8, ["lint.test"]), (1.801, [])):
            self.times["lint.test"] = cost
            check(hundred, want)
        # Minimum of two runs (1 vs 0 fails; 2 vs 0 succeeds) and empty intersection required.
        self.times["lint.test"] = 10
        for past, want in (
                (self._solo_history((("lint.test", 1),)), []),
                (self._solo_history((("lint.test", 2),)), ["lint.test"]),
                (self._solo_history((("lint.test", 3), ("style.test", 2))), []),
                ([("r0", "lint.test", frozenset({"a", "x"}), 1),
                  ("r1", "lint.test", frozenset({"b", "x"}), 1)], [])):
            check(past, want)

    def test_solo_matches_enforces_checkout_protections_with_no_fallback(self):
        head = self._solo_setup()
        path = self.round_dir / f"selection-{head}.json"
        rows = self._solo_history()

        def observed(*, red=(), waiting_on=None, past=rows):
            lp = self.loop(head=head)
            lp.state["waiting_on"] = waiting_on
            with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                  patch.object(history, "round_audit", return_value=({}, past)),
                  patch.object(land, "red_tests", return_value=red)):
                _, chosen = round_tests.chosen(lp)
            data = strict_json(path)
            path.unlink()
            self.assertEqual([item["name"] for item in data["tests"]], chosen)
            matches = data.get("solo_matches", []) + data.get("second_matches", [])
            self.assertEqual([name for name in chosen if name in ("lint.test", "style.test", "dir/sub.test")],
                             matches)
            return matches

        self.assertEqual(observed(), ["lint.test", "style.test"])
        (self.wt / "c#").mkdir()
        (self.wt / "c#/alias.test").symlink_to("../lint.test")
        # Red, excused, alias and malformed waiting_on never fall back to style.test.
        for case in ("lint.test::bad", "lint.test#blk", "./lint.test", "c#/alias.test#blk",
                     "c#/alias.test:::format"):
            self.assertEqual(observed(red=(case,)), [], case)
            self.assertEqual(observed(waiting_on={"fix": {"excused": [case]}}), [], case)
        # A relative path inside a selected case suffix does not suppress another file.
        self.times.update({"part.py::examples/../lint.test": 1, "limit.py": 299})
        self.assertEqual(observed(), ["lint.test", "style.test"])
        del self.times["part.py::examples/../lint.test"]
        self.times["limit.py"] = 300
        for bad_wait in ({"fix": "bad"}, {"fix": {"excused": "lint.test"}}, {"fix": {"excused": [1]}}):
            self.assertEqual(observed(waiting_on=bad_wait), [], bad_wait)
        # Selected normalized or symlink alias blocks lint.test without falling back.
        for alias in ("./lint.test::case", "c#/alias.test"):
            self.times["limit.py"] = 299
            self.times[alias] = 1
            self.assertEqual(observed(), [], alias)
            del self.times[alias]
            self.times["limit.py"] = 300
        # Non-whole-file leaders and changed_files failure leave the panel empty.
        for bad in ("./lint.test", "lint.test#1", "bad name"):
            self.times[bad] = 5
            self.assertEqual(observed(past=self._solo_history(((bad, 4), ("style.test", 2)))), [], bad)
            del self.times[bad]
        with patch.object(round_tests.alike_tests, "changed_files", return_value=None):
            self.assertEqual(observed(), [])
        # Symlink parent directory, missing file, and deleted-then-regenerated file are blocked.
        sub_rows = self._solo_history((("dir/sub.test", 4), ("style.test", 2)))
        self.times["dir/sub.test"] = 5
        self.assertEqual(observed(past=sub_rows), ["dir/sub.test", "style.test"])
        (self.wt / "dir").rename(self.wt / "real_dir")
        (self.wt / "dir").symlink_to("real_dir")
        self.assertEqual(observed(past=sub_rows), [])
        (self.wt / "dir").unlink()
        (self.wt / "real_dir").rename(self.wt / "dir")
        (self.wt / "lint.test").unlink()
        self.assertEqual(observed(), [])
        self.git(self.wt, "rm", "-q", "lint.test")
        self._commit({}, "delete lint")
        (self.wt / "lint.test").write_text("regenerated\n")
        self.assertEqual(observed(), [])
        # A changed symlink whose literal Git path contains :: still blocks its target.
        self._commit({"lint.test": "scan\n"}, "restore lint")
        head = self.head()
        path = self.round_dir / f"selection-{head}.json"
        for link_name in ("compat", "suite::lint"):
            link = self.wt / link_name
            link.symlink_to("lint.test")
            self._commit({}, f"link {link_name}")
            head = self.head()
            path = self.round_dir / f"selection-{head}.json"
            self.assertEqual(observed(), [], link_name)
            self.git(self.wt, "rm", "-q", link_name)
            self._commit({}, f"drop {link_name}")
        # Reviewed deletions or edits stay protected on repair retries even after a later restore.
        self.times.update({"alert.t": 1, "limit.py": 299})
        for prep, first_solo in (
                (lambda: (self.git(self.wt, "rm", "-q", "lint.test"), self._commit({}, "rm lint")), []),
                (lambda: self._commit({"lint.test": "edited\n"}, "edit lint"), ["style.test"])):
            prep()
            reviewed = self.head()
            with patch.object(history, "round_audit", return_value=({}, rows)):
                first = self._receipt(reviewed)[1]
                self._commit({"lint.test": "scan\n"}, "restore")
                retry = self._receipt(reviewed, waiting_on={"fixed": True})[1]
            self.assertEqual(first.get("solo_matches", []), first_solo)
            self.assertNotIn("solo_matches", retry)
            self.assertIn({"name": "alert.t", "reason": "repair_batch_alert", "estimated_seconds": 1.0},
                          retry["tests"])
        with patch.object(verification_coedit, "edits", return_value=None):
            head = self.head()
            path = self.round_dir / f"selection-{head}.json"
            self.assertEqual(observed(), [])

    def test_failure_matches_need_a_sharded_review_and_proof_each_ran(self):
        from agentkit import gate, host, roundloop

        head = self._solo_setup()
        self.keep_times({"limit.py": 300, "lint.test": 30, "style.test": 2})
        lp = self.loop(head=head)
        path = self.round_dir / f"selection-{head}.json"
        with (patch.object(history, "round_audit", return_value=({}, self._solo_history())),
              patch.object(land, "red_tests", return_value=())):
            self.assertEqual(round_tests.chosen(self.loop(pending=False)), (SHARDED, ["limit.py"]))
            with patch.object(gitcall, "declared_suite", return_value=LINE):
                self.assertEqual(round_tests.chosen(lp), (LINE, ["limit.py"]))
            self.assertEqual(strict_json(path)["solo_matches"], ["lint.test"])
            path.unlink()
            with patch.object(os, "link", side_effect=PermissionError):
                named = round_tests.chosen(lp)
            self.assertFalse(path.exists())
            self.assertEqual(named, (SHARDED, ["limit.py", "lint.test", "style.test"]))

        lp.run_dir, lp.artifacts, lp.log = lp.round_dir.parent, set(), None
        lp.done_when_limit, lp.turn_limit = 60, 30
        with (patch.object(host, "cpu_count", return_value=2),
              patch.object(gate, "_piece_fits", return_value=True)):
            for report, passes in (("sed '/lint.test/d'", False), ("sed '/style.test/d'", False), ("cat", True)):
                (self.wt / "suite.sh").write_text(f'{report} "$AK_ONLY" > "$AK_RAN"\n')
                ok, log = roundloop.chosen_tests(lp, named, head)
                self.assertIs(ok, passes, log)

    def test_solo_failure_uses_fresh_evidence_once_and_keeps_the_original_observations(self):
        head = self._solo_setup()
        self.times.update({"limit.py": 299, "alert.t": 1})
        ordinary = ["whole_edit.py", "limit.py", "alert.t"]
        rows = self._solo_history()
        path = self.round_dir / f"selection-{head}.json"
        self.enterContext(patch.object(history, "round_audit", return_value=({}, rows)))
        with patch.object(round_tests, "_solo_matches", side_effect=RuntimeError) as failed:
            got, without = self._receipt(head)
            self.assertEqual(got, ordinary)
            failed.assert_called_once()
        path.unlink()
        with (patch.object(round_tests, "_solo_matches", wraps=round_tests._solo_matches) as solo,
              patch.object(verification_coedit, "edits", wraps=verification_coedit.edits) as edits):
            chosen, saved = self._receipt(head)
            self.assertEqual((list(chosen), chosen.fill), ([*ordinary, "lint.test", "style.test"], {"alert.t"}))
            self.assertIn("lint.test", saved["coedit_matches"])
            self.assertEqual(saved, dict(without, solo_matches=["lint.test"], second_matches=["style.test"],
                                         tests=without["tests"] + [
                                             dict(name="lint.test", reason="solo_failure", estimated_seconds=30),
                                             dict(name="style.test", reason="second_failure", estimated_seconds=2)]))
            rows[:] = self._solo_history((("style.test", 2),))
            self.assertEqual(self._receipt(head), ([*ordinary, "style.test"], saved))
            got, updated = self._receipt(head, waiting_on={"fixed": True})
            self.assertEqual((list(got), got.fill), ([*ordinary, "style.test"], set()))
            self.assertEqual(updated["tests"][2]["reason"], "repair_batch_alert")
            self.assertEqual(updated["tests"][-1], dict(name="style.test", reason="solo_failure", estimated_seconds=2))
            self.assertEqual(updated["solo_matches"], ["style.test"])
            self.assertNotIn("second_matches", updated)
            self.assertEqual((solo.call_count, edits.call_count), (3, 3))
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with patch.object(round_tests, "_solo_matches", side_effect=stop):
                self.assertRaises(type(stop), self._receipt, head)

    def test_solo_failure_keeps_all_panels_within_the_previous_receipt_size(self):
        from agentkit import verification_selection

        head = self._module_review()
        self.times.update({"pane.test": 10, "recent.py": 10, "limit.py": round_tests.LONGEST - 20})
        self.times.update({f"part.py::case{i}": 1 for i in range(20)})
        path = self.round_dir / f"selection-{head}.json"

        for matches in (["pane.test"], ["recent.py"], ["recent.py", "pane.test"]):
            path.unlink(missing_ok=True)
            rows = self._solo_history(zip(matches, (4, 2)))
            with self.subTest(matches=matches), patch.object(history, "round_audit", return_value=({}, rows)):
                chosen, saved = self._receipt(head)
                self.assertEqual(chosen[-len(matches):], matches)
                self.assertEqual(saved["tests"][-len(matches)]["reason"], "solo_failure")
                self.assertEqual(saved["solo_matches"], matches[:1])
                self.assertEqual(saved.get("second_matches", []), matches[1:])
                for panel in ("coedit_matches", "module_matches"):
                    self.assertEqual(saved[panel], ["pane.test"])
                limit = len(json.dumps(dict(saved, tests=saved["tests"][:-1]))) + 1
                path.unlink()
                with patch.object(verification_selection, "RECEIPT", limit):
                    self.assertEqual(self._receipt(head), (chosen, saved))
                    self.assertLessEqual(path.stat().st_size, limit)
                self._check_compact_receipts(head, chosen, saved)
                for panel in ("second_matches", "solo_matches", "module_matches"):
                    if panel in saved:
                        del saved[panel]
                        self._check_compact_receipts(head, chosen, saved)

    def test_solo_matches_respects_retry_and_drops_before_existing_evidence(self):
        from agentkit import verification_selection

        self._commit({"lint.test": "scan\n", "style.test": "fmt\n"}, "solo files")
        head = self._module_review()
        self.times.update({"lint.test": 10, "style.test": 2, "limit.py": round_tests.LONGEST - 1, "alert.t": 1})
        rows = self._solo_history()
        path = self.round_dir / f"selection-{head}.json"
        with (patch.object(history, "round_audit", return_value=({}, rows)),
              patch.object(round_tests, "_solo_matches", wraps=round_tests._solo_matches) as spy):
            chosen, saved = self._receipt(head)
            self.assertEqual(saved["solo_matches"], ["lint.test"])
            self.assertEqual(saved["module_matches"], ["pane.test"])
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertEqual(spy.call_count, 1)
            # Refreshing for a new repair alert re-runs observations and keeps solo_matches.
            got, updated = self._receipt(head, waiting_on={"fixed": True})
            self.assertEqual((got, updated["solo_matches"], spy.call_count), (chosen, ["lint.test"], 2))
            self.assertEqual(updated["tests"][2]["reason"], "repair_batch_alert")
        # Drop solo_matches before crowding out module_matches or any other existing panel.
        without_solo = {k: v for k, v in saved.items() if k != "solo_matches"}
        pretty_limit = len(json.dumps(without_solo, sort_keys=True).encode()) + 1
        path.unlink()
        with (patch.object(history, "round_audit", return_value=({}, rows)),
              patch.object(verification_selection, "RECEIPT", pretty_limit)):
            self.assertEqual(self._receipt(head)[1], without_solo)
        # Non-stop failures omit solo_matches cleanly; stop signals propagate.
        path.unlink()
        with (patch.object(history, "round_audit", return_value=({}, rows)),
              patch.object(round_tests, "_solo_matches", side_effect=RuntimeError)):
            self.assertEqual(self._receipt(head)[1], without_solo)
        path.unlink()
        for stop in (record.StopRequested("stop"), gitcall.Stopped("stop")):
            with (patch.object(history, "round_audit", return_value=({}, rows)),
                  patch.object(round_tests, "_solo_matches", side_effect=stop)):
                self.assertRaises(type(stop), self._receipt, head)
            self.assertFalse(path.exists())

    def test_second_failure_adds_runner_up_within_combined_share_and_protections(self):
        from agentkit import verification_selection

        head = self._solo_setup()
        self.keep_times({"whole_edit.py": 0.2, "lint.test": 20, "style.test": 25,
                         "dir/sub.test": 1, "limit.py": 300})
        rows = self._solo_history((("lint.test", 4), ("style.test", 2), ("limit.py", 2)))
        lp = self.loop(head=head)
        path = self.round_dir / f"selection-{head}.json"
        with (patch.object(history, "round_audit", return_value=({}, rows)),
              patch.object(land, "red_tests", return_value=())):
            with (patch.object(verification_selection, "RECEIPT", 0),
                  patch.object(round_tests, "_path_matches") as report):
                unrecorded = round_tests.chosen(lp)
                self.assertFalse(path.exists())
                report.assert_not_called()
            named = round_tests.chosen(lp)
        saved = strict_json(path)
        self.assertEqual(named, (SHARDED, ["whole_edit.py", "limit.py", "lint.test", "style.test"]))
        self.assertEqual(unrecorded, named)
        self.assertEqual((saved["solo_matches"], saved["second_matches"]), (["lint.test"], ["style.test"]))
        self.assertEqual(saved["tests"][-2:], [
            dict(name="lint.test", reason="solo_failure", estimated_seconds=20),
            dict(name="style.test", reason="second_failure", estimated_seconds=25)])
        path.unlink()

        self.times = {"whole_edit.py": 0.2, "lint.test": 20, "style.test": 25,
                      "dir/sub.test": 1, "limit.py": 300}

        def observed(*, red=(), waiting_on=None, past=rows, leader=("lint.test",)):
            lp = self.loop(head=head)
            lp.state["waiting_on"] = waiting_on
            with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                  patch.object(history, "round_audit", return_value=({}, past)),
                  patch.object(land, "red_tests", return_value=red)):
                _, chosen = round_tests.chosen(lp)
            data = strict_json(path)
            path.unlink()
            self.assertEqual(chosen, ["whole_edit.py", "limit.py", *leader, *data.get("second_matches", [])])
            self.assertEqual(data.get("solo_matches", []), list(leader))
            return data.get("second_matches", [])

        # Exact rational sum: 0.1 + 1.1 == 1.2 == 60 * 6 / 300 even where float sum is 1.2000000000000002.
        three_hundred = (rows[:6] + [(f"l{i}", "limit.py", frozenset({f"p{i}"}), 1) for i in range(294)])
        self.times["lint.test"] = 0.1
        for cost, want in ((1.1, ["style.test"]), (1.101, [])):
            self.times["style.test"] = cost
            self.assertEqual(observed(past=three_hundred), want)
        self.times.update({"lint.test": 20, "style.test": 25})
        # Dominance against a 3rd unselected file (2 >= 2*1 passes; 2 < 2*2 fails), overlapping run,
        # < 2 runs, shared paths, and no fallthrough to an eligible 3rd file.
        self.assertEqual(observed(past=self._solo_history(
            (("lint.test", 4), ("style.test", 2), ("dir/sub.test", 1), ("limit.py", 1)))), ["style.test"])
        for past in (
                self._solo_history((("lint.test", 4), ("style.test", 2), ("dir/sub.test", 2))),
                self._solo_history((("lint.test", 4), ("style.test", 1), ("limit.py", 3))),
                rows[:5] + [("r1", "style.test::c5", frozenset({"f5"}), 1), *rows[6:]],
                rows[:4] + [("r4", "style.test", frozenset({"a", "x"}), 1),
                            ("r5", "style.test", frozenset({"b", "x"}), 1), *rows[6:]],
                rows[:5] + [("r5", "style.test", frozenset({"f5"}), 2), *rows[6:]]):
            self.assertEqual(observed(past=past), [])
        # Even when ranked[1] is ineligible and ranked[2] is eligible, never fall through to ranked[2].
        third_rows = self._solo_history((("lint.test", 8), ("style.test", 4), ("dir/sub.test", 2)))
        self.times["style.test"] = 50
        self.assertEqual(observed(past=third_rows), [])
        self.times["style.test"] = 25
        # Checkout and label protections on the runner-up never suppress the winner or fall through.
        (self.wt / "c#").mkdir()
        (self.wt / "c#/alias.test").symlink_to("../style.test")
        for case in ("style.test::bad", "style.test#blk", "./style.test", "c#/alias.test#blk"):
            self.assertEqual(observed(red=(case,), past=third_rows), [], case)
            self.assertEqual(observed(waiting_on={"fix": {"excused": [case]}}, past=third_rows), [], case)
        for alias in ("./style.test::case", "c#/alias.test"):
            self.times["limit.py"], self.times[alias] = 299, 1
            with patch.object(round_tests, "_ranked", return_value=["limit.py", alias]):
                lp = self.loop(head=head)
                with (patch.object(gitcall, "declared_suite", return_value=SHARDED),
                      patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                      patch.object(history, "round_audit", return_value=({}, third_rows)),
                      patch.object(land, "red_tests", return_value=())):
                    _, chosen = round_tests.chosen(lp)
                data = strict_json(path)
                path.unlink()
                self.assertEqual((chosen[-1], data["solo_matches"]), ("lint.test", ["lint.test"]))
                self.assertNotIn("second_matches", data)
            del self.times[alias]
            self.times["limit.py"] = 300
        # Non-whole-file, symlink, symlink parent, missing, deleted-then-regenerated, reviewed edit/delete.
        self.times["./style.test"] = 1
        self.assertEqual(observed(past=self._solo_history((("lint.test", 4), ("./style.test", 2)))), [])
        del self.times["./style.test"]
        sub_rows = self._solo_history((("lint.test", 4), ("dir/sub.test", 2), ("limit.py", 2)))
        self.assertEqual(observed(past=sub_rows), ["dir/sub.test"])
        (self.wt / "dir").rename(self.wt / "real_dir")
        (self.wt / "dir").symlink_to("real_dir")
        self.assertEqual(observed(past=sub_rows), [])
        (self.wt / "dir").unlink()
        (self.wt / "real_dir").rename(self.wt / "dir")
        (self.wt / "style.test").unlink()
        self.assertEqual(observed(), [])
        (self.wt / "style.test").symlink_to("lint.test")
        self.assertEqual(observed(), [])
        (self.wt / "style.test").unlink()
        self.git(self.wt, "checkout", "--", "style.test")
        self.times.update({"alert.t": 1, "limit.py": 299})
        for prep in (lambda: (self.git(self.wt, "rm", "-q", "style.test"), self._commit({}, "rm style")),
                     lambda: self._commit({"style.test": "edited\n"}, "edit style")):
            prep()
            reviewed = self.head()
            with patch.object(history, "round_audit", return_value=({}, rows)):
                first = self._receipt(reviewed)[1]
                self._commit({"style.test": "fmt\n"}, "restore style")
                retry = self._receipt(reviewed, waiting_on={"fixed": True})[1]
            self.assertEqual((first["solo_matches"], retry["solo_matches"]), (["lint.test"], ["lint.test"]))
            self.assertNotIn("second_matches", first)
            self.assertNotIn("second_matches", retry)

    def test_second_matches_requires_solo_addition_and_never_crowds_or_blocks_retries(self):
        from agentkit import verification_selection

        self._commit({"lint.test": "scan\n", "style.test": "fmt\n"}, "solo files")
        head = self._module_review()
        self.times.update({"lint.test": 20, "style.test": 25, "limit.py": round_tests.LONGEST - 1, "alert.t": 1})
        rows = self._solo_history()
        path = self.round_dir / f"selection-{head}.json"
        # Earlier sharded signal (module_reference) wins: solo_matches stays, second_matches omitted.
        with patch.object(history, "round_audit", return_value=({}, rows)):
            _, saved = self._receipt(head)
        self.assertEqual((saved["module_matches"], saved["solo_matches"]), (["pane.test"], ["lint.test"]))
        self.assertNotIn("second_matches", saved)
        path.unlink()
        # Non-sharded suite adds no solo_failure: solo_matches stays, second_matches omitted.
        with (patch.object(gitcall, "declared_suite", return_value=LINE),
              patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
              patch.object(history, "round_audit", return_value=({}, rows)),
              patch.object(land, "red_tests", return_value=())):
            round_tests.chosen(self.loop(head=head))
        self.assertEqual(strict_json(path)["solo_matches"], ["lint.test"])
        self.assertNotIn("second_matches", strict_json(path))
        path.unlink()
        # A retry repeats the choice. Only a new receipt needs the reporting work.
        self.times["pane.test"] = 400
        calls = []
        orig = round_tests._solo_matches

        def spy(*args):
            got = orig(*args)
            if not got:
                return got
            leader, second = got
            return leader, lambda: (calls.append(1), second())[1]

        with (patch.object(history, "round_audit", return_value=({}, rows)),
              patch.object(round_tests, "_solo_matches", side_effect=spy),
              patch.object(round_tests, "_path_matches", wraps=round_tests._path_matches) as report):
            chosen, saved = self._receipt(head)
            self.assertEqual((chosen[-2:], saved["solo_matches"], saved["second_matches"]),
                             (["lint.test", "style.test"], ["lint.test"], ["style.test"]))
            self.assertEqual((len(calls), report.call_count), (1, 1))
            self.assertEqual(self._receipt(head), (chosen, saved))
            self.assertEqual((len(calls), report.call_count), (2, 1))
            self.times["style.test"] = 25.1
            self.assertEqual(self._receipt(head), (chosen[:-1], saved))
            self.times["style.test"] = 25
            got, updated = self._receipt(head, waiting_on={"fixed": True})
            self.assertEqual((got, updated["second_matches"]), (chosen, ["style.test"]))
            self.assertEqual((len(calls), report.call_count), (4, 2))
        without_second = {k: v for k, v in saved.items() if k != "second_matches"}
        pretty_no_second = len(json.dumps(without_second, sort_keys=True).encode()) + 1
        # When compacting keeps all prior evidence plus second_matches, retain it; only drop it when tight.
        with patch.object(history, "round_audit", return_value=({}, rows)):
            path.unlink()
            with patch.object(verification_selection, "RECEIPT", pretty_no_second):
                self.assertEqual(self._receipt(head), (chosen, saved))
                self.assertLessEqual(path.stat().st_size, pretty_no_second)
            self._check_compact_receipts(head, chosen, saved)
            self._check_compact_receipts(head, chosen, without_second)
        # Non-stop runner-up error preserves the winner and solo_matches; stop signals propagate.
        for exc in (RuntimeError("boom"), record.StopRequested("stop"), gitcall.Stopped("stop")):
            path.unlink(missing_ok=True)
            def broken(*args, err=exc):
                leader, _ = orig(*args)
                return leader, Mock(side_effect=err)
            with (patch.object(history, "round_audit", return_value=({}, rows)),
                  patch.object(round_tests, "_solo_matches", side_effect=broken)):
                if isinstance(exc, RuntimeError):
                    winner_only = dict(without_second, tests=saved["tests"][:-1])
                    self.assertEqual(self._receipt(head), (chosen[:-1], winner_only))
                else:
                    self.assertRaises(type(exc), self._receipt, head)
                    self.assertFalse(path.exists())

    def _record_pair_merge(self, key, head, when, project="repoid123456", *, groups=None,
                           cmd=SHARDED, repo=None, state="pass"):
        groups = groups or [(None, {"lint.test": 19, "style.test": 25})]
        receipt = config.RUNS / key / "round-1" / f"selection-{head}.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(dict(
            run_id=key, round=1, head_sha=head, decided_at=when, repository_id=project,
            command_fingerprint=hashlib.sha256(cmd.encode()).hexdigest(), budget_seconds=300,
            tests=[dict(name=n, estimated_seconds=29, reason="ranked") for _, p in groups for n in (p or ())])))
        os.utime(receipt, (when, when))
        history.start_run(key, repo=self.repo if repo is None else repo, change=key, started_at=when - 5)
        history.record_review(key, "pass", harness="acme", model="model", blocking=0, followup=0,
                              note=0, round=1, verdict="PASS", approved_at=when + 2, reviewed_head_sha=head)
        for split, pair in groups:
            with history.check((key, 1, "chosen", head, split), cmd, when + 1) as ended:
                ended.update(exit=0, selected=pair)
        history.observed_merge(key, when + 6)
        history.update_run(key, final_state=state, merge_sha=head, suite_repository_id=project, finished_at=when + 8)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE checks SET started_at=?, finished_at=? WHERE run_id=?", (when + 3, when + 4, key))
            db.execute("UPDATE runs SET suite_repository_id=? WHERE run_id=?", (project, key))

    def _timed_pair_setup(self, extra=None, *, count=19, spike=False, current=None):
        files = {"AGENTS.md": f"---\ntests: {SHARDED}\n---\n", "app.inc": "run\n", "lint.test": "scan root\n",
                 "style.test": "check format\n", "alert.t": "alert\n", "whole_edit.py": "old\n"}
        self._commit(files | (extra or {}), "seed pair")
        heads = []
        for i in range(count):
            self._commit({"docs": f"rev-{i}\n"}, f"rev {i}")
            heads.append(self.head())
            groups = ([(f"{i:024x}:1/2", {"lint.test": 19}), (f"{i:024x}:2/2", {"style.test": 25})]
                      if i % 2 else [(None, {"lint.test": 19, "style.test": 50 if spike and i == 0 else 25})])
            self._record_pair_merge(f"m-{i}", heads[-1], NOW - 1000 + i * 10, groups=groups)
        self.base = self.head()
        self.times = {"whole_edit.py": 0.2, "lint.test": 20, "style.test": 26,
                      "alert.t": 1, "limit.py": round_tests.LONGEST - 1}
        self._commit({"app.inc": "changed\n", "whole_edit.py": "new\n"} | (current or {}), "current")
        return self.head(), heads

    def test_timed_second_matches_batches_splits_defers_work_and_enforces_cutoffs(self):
        import subprocess
        from agentkit import suite_maintenance, verification_selection

        head, heads = self._timed_pair_setup(count=20, spike=True)
        path = self.round_dir / f"selection-{head}.json"
        ordinary = ["whole_edit.py", "limit.py", "alert.t", "lint.test"]
        self.enterContext(patch.object(history, "round_audit", return_value=({}, self._solo_history())))
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        # Split + single groups, older 20th spike ignored, batched local Git, fresh evidence on retry/unwritable.
        with (patch.object(verification_selection, "timed_second", wraps=verification_selection.timed_second) as spy,
              patch.object(verification_history, "recorded", wraps=verification_history.recorded) as recorded,
              patch.object(suite_maintenance, "_blobs", wraps=suite_maintenance._blobs) as blobs,
              patch.object(round_tests, "_path_matches", wraps=round_tests._path_matches) as report):
            chosen, saved = self._receipt(head)
            self.assertEqual((list(chosen), chosen.fill), ([*ordinary, "style.test"], {"alert.t"}))
            self.assertEqual((saved["solo_matches"], saved["timed_second_matches"], "second_matches" in saved),
                             (["lint.test"], ["style.test"], False))
            self.assertEqual(saved["tests"][-1],
                             dict(name="style.test", reason="timed_second_failure", estimated_seconds=26))
            batched = [c for c in blobs.call_args_list if isinstance(c.args[2], list)]
            self.assertEqual((spy.call_count, recorded.call_count, len(batched), batched[0].args[3]),
                             (1, 1, 1, ["lint.test", "style.test"]))
            self.assertEqual((self._receipt(head), spy.call_count, report.call_count), ((chosen, saved), 2, 1))
            got, refreshed = self._receipt(head, waiting_on={"fixed": True})
            self.assertEqual((got, refreshed["timed_second_matches"], refreshed["tests"][-1], spy.call_count),
                             (chosen, ["style.test"], saved["tests"][-1], 3))
            self.assertEqual(refreshed["tests"][2]["reason"], "repair_batch_alert")
            path.unlink()
            with (patch.object(os, "link", side_effect=PermissionError),
                  patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                  patch.object(land, "red_tests", return_value=("red.t::case",))):
                self.assertEqual((round_tests.chosen(self.loop(head=head))[1], path.exists(), spy.call_count),
                                 (chosen, False, 4))
        # Tight space drops only timed_second_matches; non-stop error costs at most this extra choice.
        without = {k: v for k, v in saved.items() if k != "timed_second_matches"}
        path.unlink(missing_ok=True)
        with patch.object(verification_selection, "RECEIPT",
                          len(json.dumps(saved, sort_keys=True, separators=(",", ":")).encode())):
            self.assertEqual(self._receipt(head), (chosen, without))
        path.unlink(missing_ok=True)
        with patch.object(verification_history, "recorded", side_effect=RuntimeError("boom")):
            self.assertEqual(self._receipt(head), (ordinary, dict(without, tests=saved["tests"][:-1])))
        real_run = subprocess.run
        def slow_diff(args, *a, **kw):
            if args[:3] == ["git", "diff-tree", "--stdin"] and b":(top,literal)style.test" in args:
                raise subprocess.TimeoutExpired(args, kw["timeout"])
            return real_run(args, *a, **kw)
        for guard in (patch.object(verification_selection, "timed_second", side_effect=record.StopRequested("stop")),
                      patch.object(verification_history, "recorded", side_effect=gitcall.Stopped("stop")),
                      patch.object(local_objects, "reader", side_effect=subprocess.TimeoutExpired("git", 1)),
                      patch.object(subprocess, "run", slow_diff)):
            path.unlink(missing_ok=True)
            with guard:
                self.assertRaises((record.StopRequested, gitcall.Stopped), self._receipt, head)
            self.assertFalse(path.exists())

        def offer(*, selected=True):
            path.unlink(missing_ok=True)
            got, data = self._receipt(head)
            matched = data.get("timed_second_matches", [])
            self.assertEqual(got, ordinary + (matched if selected else []))
            return matched

        def drop(*keys):
            with closing(sqlite3.connect(history.path())) as db, db:
                for table in ("runs", "checks", "reviews"):
                    db.execute(f"DELETE FROM {table} WHERE run_id IN ({','.join('?' * len(keys))})", keys)
        drop("m-0")
        # Window cutoffs (BEFORE inclusive, NOW exclusive for merge and finish) and 3k pre-window history.
        for when, want in ((BEFORE - 7, []), (BEFORE - 6, ["style.test"]), (NOW - 6, []), (NOW - 7, [])):
            drop("m-1")
            self._record_pair_merge("m-1", heads[1], when)
            self.assertEqual(offer(), want, when)
        drop("m-1")
        self._record_pair_merge("m-1", heads[1], NOW - 990)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.executemany(
                "INSERT INTO runs (run_id,repo,suite_repository_id,change,final_state,merge_sha,"
                "started_at,merge_observed_at,finished_at) SELECT ?,repo,suite_repository_id,?,'pass',?,?,?,? FROM runs WHERE run_id='m-1'",
                [(f"old{i}", f"old{i}", f"{i + 1:040x}", BEFORE - i * 300 - 240, BEFORE - i * 300 - 40, BEFORE - i * 300 - 30) for i in range(3000)])
        self.assertEqual(offer(), ["style.test"])
        self._record_pair_merge("bad-fail", heads[-1], NOW - 15, state="fail")
        self._record_pair_merge("bad-repo", heads[-1], NOW - 14, repo=self.root / "other")
        with patch.object(verification_selection, "PAIR_RUNS", 19):
            self.assertEqual(offer(), ["style.test"])
            self._record_pair_merge("cap-hit", heads[-1], NOW - 13, groups=[(None, {"lint.test": 0, "style.test": 25})])
            self.assertEqual(offer(), [])
        self._commit({"lint.test": "altered\n", "docs": "altered\n"}, "changed leader")
        altered = self.head()
        self._commit({"lint.test": "scan root\n", "docs": "restored\n"}, "restored leader")
        restored = self.head()
        for label, extra_head, groups, want in (
                ("restored-blob", restored, None, ["style.test"]), ("leader-blob", altered, None, []),
                ("zero-price", restored, [(None, {"lint.test": 19, "style.test": 0})], []),
                ("case-only", restored, [(None, {"lint.test": 19, "style.test::c1": 25})], []),
                ("incomplete-split", restored, [("a" * 24 + ":1/2", {"lint.test": 19, "style.test": 25})], []),
                ("same-head-tree", head, None, []), ("absent-commit", "f" * 40, None, [])):
            drop("m-1", "cap-hit", "probe")
            self._record_pair_merge("probe", extra_head, NOW - 20, groups=groups)
            # HEAD has moved past `head`, so timed_second_matches still observes without activating.
            self.assertEqual(offer(selected=False), want, label)
        self.git(self.wt, "reset", "--hard", "-q", head)
        with patch.object(verification_selection, "timed_second") as spy:
            self.times["style.test"] = 25
            path.unlink(missing_ok=True)
            got, data = self._receipt(head)
            self.assertEqual((got, data["second_matches"], data["tests"][-1]["reason"]),
                             ([*ordinary, "style.test"], ["style.test"], "second_failure"))
            self.assertNotIn("timed_second_matches", data)
            self.times["style.test"] = 26
            path.unlink(missing_ok=True)
            self.assertNotIn("timed_second_matches", self._receipt(head, line=LINE)[1])
            spy.assert_not_called()

    def test_timed_second_failure_guards_overlaps_run_lists_and_retries(self):
        import errno
        from agentkit import delivery_latency, gate, host, roundloop, verification_selection

        peer = "run('fetch', '--as', 'item')\n"
        shell = 'set -eu\nwhile IFS= read -r n; do echo "$n" >> "$AK_RAN"; python3 -B "$n"; done < "$AK_ONLY"\n'
        head, _ = self._timed_pair_setup({
            "suite.sh": shell, "limit.py": "assert True\n", "alert.t": "assert True\n",
            "tool.cfg": peer, "whole_edit.py": peer + "TITLE\n", "arg.test": peer, "use.t": "whole_edit TITLE\n",
            "lint.test": "assert open('app.inc').read().strip()\n",
            "style.test": "assert open('app.inc').read().strip() == 'changed'\n",
        }, current={"whole_edit.py": "assert True\n"})
        path, ordinary, rows = self.round_dir / f"selection-{head}.json", ["whole_edit.py", "limit.py", "alert.t", "lint.test"], self._solo_history()
        cap = min(delivery_latency.TARGETS)
        self.enterContext(patch.object(round_tests, "_ranked", return_value=["limit.py"]))
        self.enterContext(patch.object(history, "round_audit", return_value=({}, rows)))
        # Price backstop (inclusive at smallest delivery target) and non-pending review guards.
        self.times["style.test"] = cap
        got, saved = self._receipt(head)
        self.assertEqual((got, saved["tests"][-1]), ([*ordinary, "style.test"], dict(name="style.test", reason="timed_second_failure", estimated_seconds=cap)))
        with patch.object(verification_selection, "timed_second", wraps=verification_selection.timed_second) as spy:
            self.times["style.test"] = cap + 0.001
            self.assertEqual((self._receipt(head), spy.call_count), ((ordinary, saved), 0))
            path.unlink()
            got, over = self._receipt(head)
            self.assertEqual((got, over["timed_second_matches"], spy.call_count), (ordinary, ["style.test"], 1))
        self.times["style.test"] = 26
        path.unlink()
        with (patch.object(verification_selection, "timed_second") as spy,
              patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
              patch.object(land, "red_tests", return_value=())):
            for lp in (self.loop(head=head, pending=False), self.loop(head=head, pending_rnd=2), self.loop(head=head, run_id=None)):
                self.assertEqual(round_tests.chosen(lp), (SHARDED, ordinary[:-1]))
            spy.assert_not_called()
        # Dirty versions, symlinks, missing blobs, and stop from HEAD check.
        got, saved = self._receipt(head)
        self.assertEqual(got, [*ordinary, "style.test"])
        for file in ("style.test", "lint.test"):
            orig = (self.wt / file).read_text()
            (self.wt / file).write_text("dirty\n")
            self.assertEqual(self._receipt(head), (ordinary, saved))
            (self.wt / file).write_text(orig)
            self.assertEqual(self._receipt(head), ([*ordinary, "style.test"], saved))
        (self.wt / "style.test").unlink()
        (self.wt / "style.test").symlink_to("lint.test")
        self.assertEqual(self._receipt(head), (ordinary, saved))
        (self.wt / "style.test").unlink()
        self.git(self.wt, "checkout", "--", "style.test")
        with patch.object(verification_selection, "timed_second", return_value=["style.test"]):
            self.assertEqual(self._receipt(head), (ordinary, saved))
        real_git = gitcall.git
        stop_head = lambda cwd, *a, **kw: (_ for _ in ()).throw(gitcall.Stopped("stop")) if a[:4] == ("show-ref", "--verify", "--hash", "HEAD") else real_git(cwd, *a, **kw)
        with patch.object(gitcall, "git", side_effect=stop_head):
            self.assertRaises(gitcall.Stopped, self._receipt, head)
        # Ordinary runner-up protections: red, excused, aliases (normalized/symlink/hard-link/EIO/mid-lookup), tie, overlap, shared path, group.
        (self.wt / "c#").mkdir()
        (self.wt / "c#/alias.test").symlink_to("../style.test")
        for case in ("style.test::bad", "c#/alias.test#blk"):
            with (patch.object(suite_times, "snapshot", return_value=("repoid123456", json.dumps(self.times))),
                  patch.object(land, "red_tests", return_value=(case,))):
                self.assertEqual(round_tests.chosen(self.loop(head=head))[1], ordinary)
            self.assertEqual(self._receipt(head, waiting_on={"fix": {"excused": [case]}})[0], ordinary)
        legacy, orig_style = self.wt / "legacy.test", (self.wt / "style.test").read_bytes()
        legacy.hardlink_to(self.wt / "style.test")
        for alias in ("./style.test::case", "c#/alias.test", "legacy.test"):
            with patch.dict(self.times, {"limit.py": round_tests.LONGEST - 2, alias: 1}):
                self.assertEqual(self._receipt(head)[0][-1], "lint.test")
        for case in ("recent.py::test_decode[" + "a" * 300 + "]", "recent.py::fixtures/../style.test"):
            with patch.dict(self.times, {"limit.py": round_tests.LONGEST - 2, case: 1}):
                self.assertEqual(self._receipt(head)[0][-2:], ["lint.test", "style.test"])
        real_stat, seen = os.stat, [0]
        def fail_second(p, *a, **kw):
            if p == str(legacy) and (seen.__setitem__(0, seen[0] + 1) or seen[0] == 2):
                raise OSError(errno.EIO, "io", p)
            return real_stat(p, *a, **kw)
        with patch.dict(self.times, {"legacy.test": 1, "limit.py": round_tests.LONGEST - 2}), patch.object(os, "stat", fail_second):
            self.assertEqual(self._receipt(head)[0][-1], "lint.test")
        legacy.unlink()
        legacy.write_bytes(orig_style)
        (self.wt / "style.test").write_text("stale\n")
        real_timed = verification_selection.timed_second
        def swap_to_link(*a, **kw):
            res = real_timed(*a, **kw)
            (self.wt / "style.test").unlink()
            (self.wt / "style.test").hardlink_to(legacy)
            return res
        with patch.dict(self.times, {"legacy.test": 1, "limit.py": round_tests.LONGEST - 2}), patch.object(verification_selection, "timed_second", swap_to_link):
            self.assertEqual(self._receipt(head)[0][-1], "lint.test")
        (self.wt / "style.test").unlink()
        (self.wt / "style.test").write_bytes(orig_style)
        for p in (legacy, self.wt / "c#/alias.test"):
            p.unlink()
        (self.wt / "c#").rmdir()
        with patch.dict(self.times, {"arg.test": 5}):
            for bad_rows in (
                    self._solo_history((("lint.test", 4), ("style.test", 2), ("arg.test", 2))),
                    rows[:5] + [("r1", "style.test::c5", frozenset({"f5"}), 1), *rows[6:]],
                    rows[:4] + [("r4", "style.test", frozenset({"a", "app.inc"}), 1), ("r5", "style.test", frozenset({"b", "app.inc"}), 1), *rows[6:]],
                    rows[:5] + [("r5", "style.test", frozenset({"f5"}), 2), *rows[6:]]):
                with patch.object(history, "round_audit", return_value=({}, bad_rows)):
                    self.assertEqual(self._receipt(head)[0], ordinary)
        # Real run list executes style.test and fails when omitted from $AK_RAN.
        lp = self.loop(head=head)
        lp.run_dir, lp.artifacts, lp.log, lp.done_when_limit, lp.turn_limit = lp.round_dir.parent, set(), None, 60, 30
        with patch.object(host, "cpu_count", return_value=2), patch.object(gate, "_piece_fits", return_value=True):
            ok, log = roundloop.chosen_tests(lp, (SHARDED, got), head)
            self.assertTrue(ok, log)
            (self.wt / "suite.sh").write_text('sed "/style.test/d" "$AK_ONLY" > "$AK_RAN"\n')
            self.assertFalse(roundloop.chosen_tests(lp, (SHARDED, got), head)[0])
        # Argument reader order/deduplication, case-priced argument_matches retention, HEAD move during verify, renamed :: hard-link, and preemption.
        self._commit({"tool.cfg": peer.replace("fetch", "list"), "whole_edit.py": peer + "assert action in ['fetch', 'list']\n"}, "arg change")
        with patch.dict(self.times, {"arg.test": 1}):
            got, data = self._receipt(self.head())
        self.assertEqual((got, [i["reason"] for i in data["tests"][-3:]]), ([*ordinary, "arg.test", "style.test"], ["solo_failure", "argument_reader", "timed_second_failure"]))
        self.assertEqual((data["argument_matches"], data["timed_second_matches"]), (["arg.test"], ["style.test"]))
        self._commit({"style.test": peer, "tool.cfg": peer, "whole_edit.py": peer + "TITLE\n"}, "style reads old arg")
        for i in range(19):
            self._commit({"docs": f"arg-{i}\n"}, f"arg rev {i}")
            self._record_pair_merge(f"a-{i}", self.head(), NOW - 500 + i * 10)
        self.base = self.head()
        self._commit({"tool.cfg": peer.replace("fetch", "list"), "whole_edit.py": peer + "assert action in ['fetch', 'list']\n"}, "arg dup")
        dup_head = self.head()
        with patch.object(verification_selection, "timed_second", wraps=verification_selection.timed_second) as spy:
            got, data = self._receipt(dup_head)
            self.assertEqual((got, data["tests"][-1]["reason"], data["argument_matches"], data["timed_second_matches"], spy.call_count),
                             ([*ordinary, "style.test"], "argument_reader", ["style.test"], ["style.test"], 1))
            self.assertEqual((self._receipt(dup_head), spy.call_count), ((got, data), 1))
        case_times = {k: v for k, v in self.times.items() if k != "whole_edit.py"} | {"whole_edit.py::case": self.times["whole_edit.py"]}
        (self.round_dir / f"selection-{dup_head}.json").unlink()
        with patch.object(self, "times", case_times):
            got, data = self._receipt(dup_head)
        self.assertEqual((got, data["tests"][-1]["reason"], data["argument_matches"], data["timed_second_matches"]),
                         ([*ordinary, "style.test"], "timed_second_failure", ["style.test"], ["style.test"]))
        (self.round_dir / f"selection-{dup_head}.json").unlink()
        real_verify = verification_patterns.verified_reader
        with (patch.object(self, "times", case_times),
              patch.object(verification_patterns, "verified_reader", lambda *a, **kw: (self.git(self.wt, "checkout", "-q", "--detach", self.base), real_verify(*a, **kw))[1])):
            self.assertEqual(self._receipt(dup_head)[0], ordinary)
        self.git(self.wt, "checkout", "-q", dup_head)
        self._commit({"old.t": (self.wt / "style.test").read_text()}, "seed rename")
        self.base = self.head()
        self.git(self.wt, "rm", "-q", "old.t")
        (self.wt / "Acme::Style.t").hardlink_to(self.wt / "style.test")
        self._commit({"app.inc": "changed2\n", "whole_edit.py": "assert True\n"}, "rename :: hardlink")
        with patch.dict(self.times, {"old.t": 1}):
            self.assertEqual(self._receipt(self.head())[0][-1], "lint.test")
        self.git(self.wt, "reset", "--hard", "-q", dup_head)
        self.base = self.git(self.wt, "rev-parse", "HEAD~1")
        with patch.dict(self.times, {"limit.py": round_tests.LONGEST, "use.t": 0.2}), patch.object(verification_selection, "timed_second") as spy:
            self.assertEqual(self._receipt(dup_head)[0], ["whole_edit.py", "limit.py", "use.t", "style.test"])
            spy.assert_not_called()

    def _trial(self):
        self._commit({"AGENTS.md": f"---\ntests: {SHARDED}\n---\n"}, "target")
        base = self.head()
        self._commit({"whole_edit.py": "changed"}, "integrated")
        head = self.head()
        tree, rule, command = verification_history.subject(self.wt, head)
        shadow = verification_history.root(self.wt, base), tree, (command,)
        seal = landing_history._shadow_payload("line", tree, head, shadow)
        names = ["whole_edit.py", "part.py"]
        result = verification_result.selected(names, names, names[:1], [], [], 1, False)
        self.forecast = json.dumps(dict(v=1, sample=dict(files=result["asked"], known_seconds=2)))
        self.inputs = self.wt, base, head, "line", tree
        self.reply = dict(result, rules=rule, commit=head, tree=tree, command_sha256=json.loads(seal)["commands"],
                          seconds=2, box_cpu_seconds=None, peak_mb=1.5)
        history.start_run("land", repo=self.repo)
        row, _, at, _, _, raw = landing_history._start(
            "line", "land", tree, (["land"], 1), "check", head, shadow=seal, forecast=self.forecast)
        self.db = self.enterContext(closing(sqlite3.connect(history.path(), timeout=0, isolation_level=None)))
        return row, at, seal, hashlib.sha256(raw.encode()).hexdigest(), tuple(names)

    def _replace(self, column, value):
        old, = self.db.execute(f"SELECT {column} FROM landing_decisions").fetchone()
        self.db.execute(f"UPDATE landing_decisions SET {column}=?", (value,))
        return old

    def test_trial_needs_the_open_check_and_exact_forecast(self):
        row, at, seal, digest, names = sample = self._trial()
        probe = Mock()
        missing = self.root / "missing.db"
        with patch.object(history, "path", return_value=missing):
            verification_trial.observe(*self.inputs, sample, probe)
        self.assertFalse(missing.exists())
        for stale in ((row, at + 1, seal, digest, names), (row, at, seal, digest, names[:1]),
                      (row, at, seal, digest, names * 2), (row, at, seal, digest, list(names)),
                      (row, at, seal, digest, ("part.py::case",))):
            verification_trial.observe(*self.inputs, stale, probe)
        self._replace("verification_forecast", self.forecast + " ")
        verification_trial.observe(*self.inputs, sample, probe)
        for raw in ("{", self.forecast.replace('"v": 1', '"v": true'),
                    self.forecast.replace('"v": 1', '"v": 2, "v": 1'),
                    self.forecast.replace('"files"', '"other"'), self.forecast + " " * 65536):
            self._replace("verification_forecast", raw)
            changed = row, at, seal, hashlib.sha256(raw.encode()).hexdigest(), names
            verification_trial.observe(*self.inputs, changed, probe)
        self._replace("verification_forecast", self.forecast)
        for column, value in (("after_check", -1), ("after_check", 1), ("through_check", 1),
                              ("outcome", "pass"), ("finished_at", 1), ("decision", "probe"),
                              ("verification_shadow", None), ("members", "[]")):
            old = self._replace(column, value)
            verification_trial.observe(*self.inputs, sample, probe)
            self._replace(column, old)
        probe.assert_not_called()

    def test_trial_keeps_only_the_selected_answer_once(self):
        sample = self._trial()
        for bad in (None, dict(kind="whole"), dict(rules="wrong"), dict(commit=self.base), dict(tree=""),
                    dict(command_sha256=""), dict(asked=[]), dict(outcome="short"), dict(seconds=True),
                    dict(box_cpu_seconds=-1), dict(peak_mb=float("inf")), dict(labels=["whole_edit.py"]),
                    *(dict(place=place) for place in (None, True, "other", []))):
            reply = None if bad is None else self.reply | bad
            probe = Mock(return_value=reply)
            verification_trial.observe(*self.inputs, sample, probe)
            probe.assert_called_once_with(SHARDED, list(sample[-1]))
        probe = Mock(return_value=dict(self.reply, names=sample[-1], command=SHARDED))
        verification_trial.observe(*self.inputs, sample, probe)
        verification_trial.observe(*self.inputs, sample, probe)
        probe.assert_called_once_with(SHARDED, list(sample[-1]))
        raw, forecast, outcome, end = self.db.execute(
            "SELECT verification_trial, verification_forecast, outcome, finished_at FROM landing_decisions").fetchone()
        self.assertEqual((forecast, outcome, end), (self.forecast, None, None))
        self.assertEqual((json.loads(raw)["v"], json.loads(raw)["result"]), (1, self.reply))
        self.assertFalse(json.loads(raw)["late"])
        self.assertIsNone(verification_result.reference(sample[0]))

    def test_trial_rechecks_identity_after_dispatch_and_yields_to_writers(self):
        sample = self._trial()
        probe = Mock(return_value=self.reply)
        with waiter.writing(history.path()):
            verification_trial.observe(*self.inputs, sample, probe)
        self.db.execute("BEGIN IMMEDIATE")
        verification_trial.observe(*self.inputs, sample, probe)
        self.db.rollback()
        self.db.execute("CREATE TRIGGER full BEFORE UPDATE OF verification_trial ON landing_decisions "
                        "BEGIN SELECT RAISE(ROLLBACK, 'full'); END")
        verification_trial.observe(*self.inputs, sample, probe)
        self.db.execute("DROP TRIGGER full")
        for column, value in (("members", '["other"]'), ("run_id", "other"), ("batch_size", 2),
                              ("after_check", 1), ("verification_shadow", None),
                              ("verification_forecast", self.forecast + " ")):
            previous = []
            def replace(*_):
                previous.append(self._replace(column, value))
                return self.reply
            verification_trial.observe(*self.inputs, sample, replace)
            self.assertEqual(len(previous), 1)
            self.assertEqual(self._replace(column, previous[0]), value)
        columns = {c[1] for c in self.db.execute("PRAGMA table_info(landing_decisions)")}
        self.assertNotIn("verification_trial", columns)

    def test_trial_abstains_on_partial_or_invalid_close(self):
        sample = self._trial()
        def finish(command, names):
            self.db.execute("UPDATE landing_decisions SET finished_at=?, outcome=?, through_check=?", state)
            return self.reply
        at = sample[1]
        for state in ((None, "pass", 0), ("bad", None, 0), (at - 1, "pass", 0), (at, "pass", None),
                      (at, "pass", -1), (at, "pass", 1), (at, "bad", 0)):
            with self.subTest(state=state):
                verification_trial.observe(*self.inputs, sample, finish)
                recorded = self.db.execute("SELECT finished_at, outcome, through_check FROM landing_decisions")
                self.assertEqual(recorded.fetchone(), state)
                self.db.execute("UPDATE landing_decisions SET finished_at=NULL, outcome=NULL, through_check=NULL")
        columns = {c[1] for c in self.db.execute("PRAGMA table_info(landing_decisions)")}
        self.assertNotIn("verification_trial", columns)

    def test_trial_releases_a_stopped_probe_and_keeps_late_unknown_separate(self):
        sample = self._trial()
        for exc in (record.StopRequested("stop"), gitcall.Stopped("stop"), KeyboardInterrupt()):
            self.assertRaises(type(exc), verification_trial.observe, *self.inputs, sample, Mock(side_effect=exc))
        at = sample[1]
        self.db.execute("INSERT INTO landing_decisions SELECT * FROM landing_decisions")
        overlap = Mock()
        def finish(command, names):
            verification_trial.observe(*self.inputs, (sample[0] + 1, *sample[1:]), overlap)
            self.db.execute("INSERT INTO checks(run_id) VALUES ('land')")
            self.db.execute("ALTER TABLE landing_decisions ADD COLUMN maintenance TEXT")
            report = json.dumps({"files": ["file.py"] * 30000})
            self.db.execute("UPDATE landing_decisions SET finished_at=?, outcome='pass', through_check=1, "
                            "maintenance=? WHERE rowid=?", (at + 2, report, sample[0]))
            return self.reply | verification_result.selected(names, [], [], [], names, None, True) | dict(
                place="helper")
        with patch.object(verification_trial, "time") as clock:
            clock.time.side_effect = [at + 1, at + 3]
            verification_trial.observe(*self.inputs, sample, finish)
        overlap.assert_not_called()
        (raw, outcome, end), other = self.db.execute(
            "SELECT verification_trial, outcome, finished_at FROM landing_decisions ORDER BY rowid")
        self.assertEqual(other, (None, None, None))
        self.assertEqual((outcome, end), ("pass", at + 2))
        self.assertEqual(json.loads(raw), dict(v=2, forecast=sample[3], started_at=at + 1, finished_at=at + 3,
                                               late=True, result=dict(self.reply, reported=0, outcome="unknown",
                                                                      labels=[], absent=self.reply["asked"],
                                                                      place="helper")))

    def _retry_setup(self, tests=("./t/limit.sh", "t/limit.sh", "t/ok.sh")):
        from agentkit import verification_selection as vs

        run_dir, head, at = config.RUNS / "edit", self.head(), 1_700_000_000.0
        history.start_run("edit", repo=self.repo)
        receipt = self.round_dir / f"selection-{head}.json"
        receipt.unlink(missing_ok=True)
        round_tests._publish((receipt, "edit", 1, head), at - 10, None, LINE,
                             [(name, "edited", None) for name in tests], dict, None)
        os.utime(receipt, (at, at))
        self.enterContext(patch.object(vs.time, "time", return_value=at + 100))

        def add(split, code, *, narrow=False, t=at + 1, rnd=1, kind="chosen", tree=head, cmd=LINE, selected=None):
            with patch.object(history.time, "time", side_effect=[t + 0.1, t + 0.5]):
                with history.check((run_dir, rnd, kind, tree, split), cmd, t, narrow=narrow) as x:
                    x.update(exit=code, **({"selected": selected} if selected is not None else {}))

        return vs, run_dir, head, receipt, at, add

    def _drop_chosen(self):
        with closing(history._connect()) as db, db:
            db.execute("DELETE FROM checks")

    def test_retry_files_recovers_complete_failed_selection_and_keeps_whole_files_empty(self):
        vs, run_dir, head, receipt, at, add = self._retry_setup()
        expected = {"./t/limit.sh": "t/limit.sh", "t/limit.sh": "t/limit.sh", "t/ok.sh": "t/ok.sh"}
        tok, before = "1" * 24, receipt.read_bytes()

        # Grouped failure with green sibling, then matching failed narrowed replay; unrelated kinds stay out.
        add(f"{tok}:1/2", 1, t=at + 1)
        add(f"{tok}:2/2", 0, t=at + 1, selected={"t/ok.sh": 1.0})
        add(None, 0, t=at + 2, kind="chosen-rest")
        add(None, 1, t=at + 2, kind="chosen-base", tree="b" * 40)
        add(None, 0, t=at + 2, rnd=2, tree="b" * 40)
        self.assertEqual(vs.retry_files(run_dir, head, LINE), expected)
        add(f"{tok}:1/2", 2, narrow=True, t=at + 3)
        self.assertEqual(vs.retry_files(run_dir, head, LINE), expected)
        self.assertEqual((vs.whole_files(run_dir, head, LINE), vs.whole_files(run_dir, head, None)), ({}, {}))

        # Multiple failed groups in reverse order, each with a matching failed narrow.
        self._drop_chosen()
        for split, code, narrow, t in ((f"{tok}:2/2", 1, False, at + 1), (f"{tok}:2/2", 3, True, at + 2),
                                       (f"{tok}:1/2", 1, False, at + 3), (f"{tok}:1/2", 1, True, at + 4)):
            add(split, code, narrow=narrow, t=t)
        self.assertEqual(vs.retry_files(run_dir, head, LINE), expected)

        # Unsplit and single-group helper runs, with and without a matching failed narrow.
        for split in (None, f"{tok}:1/1"):
            self._drop_chosen()
            add(split, 1, t=at + 1)
            self.assertEqual(vs.retry_files(run_dir, head, LINE), expected)
            add(split, 1, narrow=True, t=at + 2)
            self.assertEqual(vs.retry_files(run_dir, head, LINE), expected)

        # A clean passing selection belongs only to whole_files, never retry_files.
        self._drop_chosen()
        add(None, 0, t=at + 1, selected=dict.fromkeys(expected, 1.0))
        self.assertEqual((vs.retry_files(run_dir, head, LINE), vs.whole_files(run_dir, head, LINE),
                          vs.whole_files(run_dir, head, None)), ({}, expected, expected))
        self.assertEqual(receipt.read_bytes(), before)

    def test_retry_evidence_names_exactly_what_clean_groups_recorded(self):
        vs, run_dir, head, _, at, add = self._retry_setup(("./t/limit.sh", "t/limit.sh", "t/ok.sh", "t/slow.sh"))
        files = {"./t/limit.sh": "t/limit.sh", "t/limit.sh": "t/limit.sh", "t/ok.sh": "t/ok.sh",
                 "t/slow.sh": "t/slow.sh"}
        groups = [f"{'1' * 24}:{part}/3" for part in (1, 2, 3)]
        for first, second, names in (
            # A test without a time of its own ran all the same. The other spelling of its path did not.
            ({"t/ok.sh": 1, "./t/limit.sh": None}, None, {"t/ok.sh", "./t/limit.sh"}),
            ({"t/ok.sh": 1}, {"t/limit.sh": 2}, {"t/ok.sh", "t/limit.sh"}),
            (None, None, set()),
        ):
            with self.subTest(first=first, second=second):
                self._drop_chosen()
                add(groups[0], 0, selected=first)
                add(groups[2], 1)
                add(groups[1], 0, selected=second)
                evidence = vs.retry_evidence(run_dir, head, LINE)
                self.assertEqual(evidence, (files, names))
                self.assertIs(type(evidence[1]), frozenset)
                self.assertEqual(vs.retry_files(run_dir, head, LINE), files)
                self.assertEqual((vs.whole_files(run_dir, head, LINE), vs.whole_files(run_dir, head, None)), ({}, {}))

    def test_whole_files_without_command_bridges_missing_times_only_on_one_clean_green_selection(self):
        import zlib

        vs, run_dir, head, receipt, at, add = self._retry_setup()
        expected = {"./t/limit.sh": "t/limit.sh", "t/limit.sh": "t/limit.sh", "t/ok.sh": "t/ok.sh"}
        tok, other, before = "1" * 24, "2" * 24, receipt.read_bytes()
        g1, g2 = f"{tok}:1/2", f"{tok}:2/2"

        def check(*rows, ok=False):
            self._drop_chosen()
            for i, (split, code, kw) in enumerate(rows):
                add(split, code, t=at + 1 + i, **kw)
            self.assertEqual(vs.whole_files(run_dir, head, None), expected if ok else {}, rows)
            self.assertEqual(vs.whole_files(run_dir, head, LINE), {}, rows)
            self.assertEqual(receipt.read_bytes(), before)

        check((None, 0, {}), ok=True)
        check((f"{tok}:1/1", 0, {}), ok=True)
        check((g2, 0, {"selected": {"t/ok.sh": 1}}), (g1, 0, {}), ok=True)
        check((g1, 0, {}), (g2, 0, {}), ok=True)

        for rows in (
            ((g1, 1, {}), (g2, 0, {})),
            ((None, 1, {}),),
            ((g2, 0, {}),),
            ((None, 0, {"narrow": True}),),
            ((None, 0, {"cmd": "echo different"}),),
            ((g2, 0, {}), (g1, 0, {}), (g2, 0, {})),
            ((g1, 0, {}), (f"{other}:2/2", 0, {})),
            ((None, None, {}),),
            ((None, 0, {}), (None, 0, {})),
            ((g1, 0, {}), (g2, 0, {}), (g1, 0, {"rnd": 2})),
            ((g1, 0, {}), (g2, 0, {"selected": dict.fromkeys(expected, 1)})),
            ((g1, 0, {"selected": {"t/limit.sh": 1}}), (g2, 0, {"selected": {"t/ok.sh": 1}})),
            ((g1, 0, {}), (g2, 0, {"selected": {"t/other.sh": 1}})),
            ((f"{tok}:1/3", 0, {"selected": {"t/ok.sh": 1}}),
             (f"{tok}:2/3", 0, {"selected": {"t/ok.sh": 1}}), (f"{tok}:3/3", 0, {})),
            tuple((f"{tok}:{k}/4", 0, {}) for k in range(1, 5)),
        ):
            with self.subTest(rows=rows):
                check(*rows)

        self._drop_chosen()
        add(g1, 0, t=at + 1)
        add(g2, 0, t=at + 2)
        with patch.object(vs, "CHECKS", 1):
            self.assertEqual(vs.whole_files(run_dir, head, None), {})

        # Malformed selected_times, bad chronology, reruns, and bounds remain distinct from NULL.
        with closing(sqlite3.connect(history.path())) as db:
            for col, val in (
                ("selected_times", b"bad"), ("selected_times", ""), ("selected_times", 0),
                ("selected_times", zlib.compress(b"{}")), ("selected_times", zlib.compress(b'{"t/ok.sh":0}')),
                ("command", None), ("rerun", 1), ("requested_at", at - 1),
                ("finished_at", None), ("finished_at", at + 200),
            ):
                with self.subTest(col=col, val=val):
                    self._drop_chosen()
                    add(None, 0, t=at + 1)
                    with db:
                        db.execute(f"UPDATE checks SET {col}=? WHERE kind='chosen'", (val,))
                    self.assertEqual(vs.whole_files(run_dir, head, None), {})

        # A receipt with a case label maps it to None; invalid names reject the whole receipt.
        self._drop_chosen()
        vs, run_dir, head, receipt, at, add = self._retry_setup(("./t/limit.sh", "t/spec.py::one"))
        add(None, 0, t=at + 1)
        self.assertEqual(vs.whole_files(run_dir, head, None), {"./t/limit.sh": "t/limit.sh", "t/spec.py::one": None})
        orig = receipt.read_bytes()
        for bad in ("t/with space.sh", "", 123):
            saved = json.loads(orig)
            saved["tests"][0]["name"] = bad
            receipt.write_text(json.dumps(saved))
            os.utime(receipt, (at, at))
            self.assertEqual(vs.whole_files(run_dir, head, None), {}, bad)

    def test_retry_evidence_rejects_ambiguous_contradictory_or_malformed_history(self):
        from agentkit import gate, worker

        vs, run_dir, head, _, at, add = self._retry_setup()
        tok, other = "1" * 24, "2" * 24
        g1, g2 = f"{tok}:1/2", f"{tok}:2/2"

        def base_match():
            self._drop_chosen()
            add(g1, 1, t=at + 1)
            add(g2, 0, t=at + 1)
            add(g1, 1, narrow=True, t=at + 3)

        cases = (
            ("green", lambda: (add(g1, 0), add(g2, 0))),
            ("early-narrow", lambda: (add(g1, 1, narrow=True, t=at + 1), add(g1, 1, t=at + 2), add(g2, 0, t=at + 2))),
            ("partial", lambda: add(g1, 1)),
            ("second-token", lambda: (add(g1, 1), add(g2, 0), add(f"{other}:1/2", 1), add(f"{other}:2/2", 0))),
            ("unsplit-and-split", lambda: (add(None, 1), add(f"{tok}:1/1", 0))),
            ("repeated-primary", lambda: (add(g1, 1), add(g2, 0), add(g1, 1))),
            ("repeated-narrow", lambda: (base_match(), add(g1, 1, narrow=True, t=at + 4))),
            ("mixed-cmd", lambda: (add(g1, 1), add(g2, 0, cmd="true"))),
            ("mixed-narrow-cmd", lambda: (add(g1, 1, t=at + 1), add(g2, 0, t=at + 1),
                                          add(g1, 1, narrow=True, t=at + 2, cmd="true"))),
            ("second-round", lambda: (add(g1, 1), add(g2, 0), add(g1, 1, rnd=2))),
            ("null-round", lambda: (add(g1, 1), add(g2, 0), add(g1, 1, rnd=None))),
            ("recovered-narrow", lambda: (add(g1, 1, t=at + 1), add(g2, 0, t=at + 1),
                                          add(g1, 0, narrow=True, t=at + 2))),
            ("narrow-green", lambda: (add(g1, 1, t=at + 1), add(g2, 0, t=at + 1), add(g2, 1, narrow=True, t=at + 2))),
            ("unmatched-narrow", lambda: (add(g1, 1, t=at + 1), add(g2, 0, t=at + 1),
                                          add(f"{other}:1/2", 1, narrow=True, t=at + 2))),
            ("too-many-groups", lambda: [add(f"{tok}:{i}/4", int(i == 1)) for i in range(1, 5)]),
            ("outside-proposal", lambda: (add(g1, 1), add(g2, 0, selected={"t/other.sh": 1}))),
            ("dup-group-name", lambda: (add(f"{tok}:1/3", 1), add(f"{tok}:2/3", 0, selected={"t/ok.sh": 1}),
                                        add(f"{tok}:3/3", 0, selected={"t/ok.sh": 1}))),
            ("none-left-failed", lambda: (add(g1, 1), add(g2, 0, selected={"./t/limit.sh": 1, "t/limit.sh": 1,
                                                                           "t/ok.sh": 1}))),
            ("none-left-unmeasured", lambda: (add(f"{tok}:1/3", 1), add(f"{tok}:2/3", 0),
                                              add(f"{tok}:3/3", 0, selected={"./t/limit.sh": 1, "t/limit.sh": 1}))),
            *((f"exit-{c}", lambda c=c: (add(g1, c), add(g2, 0)))
              for c in (None, gate.SUITE_BUSY, worker.TIMEOUT, 125, 126, 127, 137, -9)),
            *((f"narrow-exit-{c}", lambda c=c: (add(g1, 1, t=at + 1), add(g2, 0, t=at + 1),
                                                add(g1, c, narrow=True, t=at + 2)))
              for c in (None, gate.SUITE_BUSY, worker.TIMEOUT, 137)),
        )
        for label, build in cases:
            with self.subTest(case=label):
                self._drop_chosen()
                build()
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)

        base_match()
        self.assertTrue(vs.retry_files(run_dir, head, LINE))
        with closing(sqlite3.connect(history.path())) as db:
            self._drop_chosen()
            add(g1, 0, t=at + 1, selected={"./t/limit.sh": 1, "t/limit.sh": 1})
            add(g2, 0, t=at + 1, selected={"t/ok.sh": 1})
            good_blob, = db.execute("SELECT selected_times FROM checks WHERE split_id=?", (g2,)).fetchone()
            with db:
                db.execute("UPDATE checks SET exit=1 WHERE split_id=?", (g1,))
            self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)
            for col, val, where in (
                ("rerun", 0, "narrow=1"), ("narrow", 2, "narrow=1"), ("rerun", 2, "narrow=1"),
                ("exit", 1.5, "narrow=1"), ("finished_at", None, "narrow=1"),
                ("selected_times", good_blob, "narrow=1"), ("selected_times", b"bad", f"split_id='{g2}'"),
                ("requested_at", at + 1.2, "narrow=1"), ("started_at", at + 2.5, "narrow=1"),
                ("finished_at", at + 2.9, "narrow=1"), ("finished_at", at + 200, "narrow=1"),
                ("finished_at", float("nan"), "narrow=1"), ("split_id", f"{tok}:01/2", f"split_id='{g1}'"),
            ):
                base_match()
                with db:
                    db.execute(f"UPDATE checks SET {col}=? WHERE {where}", (val,))
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING, (col, val))
            self._drop_chosen()
            add(g2, 1, t=at + 1)
            add(g1, 0, t=at + 1)
            order = [r for r, in db.execute("SELECT rowid FROM checks ORDER BY rowid")]
            for flags in ((0, 0), (1, 0), (1, 1)):
                with db:
                    db.executemany("UPDATE checks SET rerun=? WHERE rowid=?", zip(flags, order))
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING, flags)
            self._drop_chosen()
            add(None, 1, t=at + 1)
            with db:
                db.execute("UPDATE checks SET rerun=1 WHERE kind='chosen'")
            self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)

    def test_retry_evidence_validates_receipt_bounds_readonly_and_stops(self):
        vs, run_dir, head, receipt, at, add = self._retry_setup()
        missing = self.root / "missing.db"
        with patch.object(history, "path", return_value=missing):
            self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)
        self.assertFalse(missing.exists())

        tok = "1" * 24
        add(f"{tok}:1/2", 1, t=at + 1)
        add(f"{tok}:2/2", 0, t=at + 1, selected={"t/ok.sh": 1.0})
        add(f"{tok}:1/2", 1, narrow=True, t=at + 3)
        orig = receipt.read_bytes()
        expected = {"./t/limit.sh": "t/limit.sh", "t/limit.sh": "t/limit.sh", "t/ok.sh": "t/ok.sh"}, {"t/ok.sh"}
        self.assertEqual(vs.retry_evidence(run_dir, head, LINE), expected)

        for args in ((run_dir, head, None), (run_dir, head, ""), (run_dir, head, "   "), (run_dir, head, "other"),
                     (run_dir, "../bad", LINE), (run_dir, "0" * 40, LINE), ("", head, LINE), (".", head, LINE), ("..", head, LINE)):
            self.assertEqual(vs.retry_evidence(*args), NOTHING)
        for bound, val, want in (("CHECKS", 2, NOTHING), ("CHECKS", 3, expected), ("RECEIPT", len(orig) - 1, NOTHING)):
            with patch.object(vs, bound, val):
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), want)

        def write_receipt(raw, mtime=at):
            receipt.write_bytes(raw if isinstance(raw, bytes) else raw.encode())
            os.utime(receipt, (mtime, mtime))
            return vs.retry_evidence(run_dir, head, LINE)

        for bad in ("../outside.sh", "./../outside.sh", "/tmp/elsewhere", "t/spec.py::test_fun",
                    "t/spec.py#case", "t/spec.py:1", "t/with space.sh", "t\\win.sh", ".git/HEAD",
                    "./.git/HEAD", "t//ok.sh", "./", ".", "", "./" * 2048 + "a.sh", 123):
            saved = json.loads(orig)
            saved["tests"][0]["name"] = bad
            self.assertEqual(write_receipt(json.dumps(saved)), NOTHING, bad)

        for mutate in (lambda s: s["tests"].append(s["tests"][0]), lambda s: s.__setitem__("tests", []),
                       lambda s: s.__setitem__("tests", ["t/ok.sh"]), lambda s: s.pop("tests"),
                       lambda s: s.__setitem__("run_id", "other"), lambda s: s.__setitem__("round", 2),
                       lambda s: s.__setitem__("head_sha", "a" * 40), lambda s: s.__setitem__("command_fingerprint", "c" * 64),
                       lambda s: s.__setitem__("decided_at", at + 5)):
            saved = json.loads(orig)
            mutate(saved)
            self.assertEqual(write_receipt(json.dumps(saved)), NOTHING)

        self.assertEqual(write_receipt(orig, at + 100), NOTHING)
        self.assertEqual(write_receipt('{"round": 1, "round": 1}'), NOTHING)
        target = self.round_dir / "real.json"
        target.write_bytes(orig)
        os.utime(target, (at, at))
        receipt.unlink()
        receipt.symlink_to(target.name)
        self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)
        for stop in (gitcall.Stopped("stop"), record.StopRequested("stop")):
            with patch.object(vs, "_snapshot", side_effect=stop):
                self.assertRaises(type(stop), vs.retry_evidence, run_dir, head, LINE)

    def test_retry_evidence_allows_one_ordered_repeat_of_a_single_file_failed_group(self):
        from agentkit import gate, worker

        tests = ("t/a.sh", "t/b.sh", "t/c.sh", "./t/c.sh", "t/d.sh")
        vs, run_dir, head, receipt, at, add = self._retry_setup(tests)
        files = {name: name.removeprefix("./") for name in tests}
        clean = frozenset({"t/a.sh", "t/b.sh", "t/c.sh", "./t/c.sh"})
        tok, other, before = "1" * 24, "2" * 24, receipt.read_bytes()
        g1, g2, g3 = (f"{tok}:{part}/3" for part in (1, 2, 3))

        def check_valid():
            self.assertEqual(vs.retry_evidence(run_dir, head, LINE), (files, clean))
            self.assertEqual(vs.retry_files(run_dir, head, LINE), files)
            self.assertEqual((vs.whole_files(run_dir, head, LINE), vs.whole_files(run_dir, head, None)), ({}, {}))
            self.assertFalse(history.check_passed(run_dir, "chosen", head))
            self.assertEqual(receipt.read_bytes(), before)

        def base(repeat_code=1, repeat_t=at + 2, g1_times=None, repeat_first=False, **repeat_kw):
            self._drop_chosen()
            add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": None})
            add(g3, 1, t=at + 1)
            if repeat_first:
                add(g3, repeat_code, t=repeat_t, **repeat_kw)
                add(g1, 0, t=at + 1, selected={"./t/c.sh": 0.5, "t/c.sh": 0.4} if g1_times is None else g1_times)
            else:
                add(g1, 0, t=at + 1, selected={"./t/c.sh": 0.5, "t/c.sh": 0.4} if g1_times is None else g1_times)
                add(g3, repeat_code, t=repeat_t, **repeat_kw)

        for kw in ({}, {"repeat_code": 2}, {"repeat_t": at + 1.5}, {"repeat_first": True}):
            with self.subTest(valid=kw):
                base(**kw)
                check_valid()

        for bound, want in ((3, NOTHING), (4, (files, clean))):
            with patch.object(vs, "CHECKS", bound):
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), want)

        rejected = (
            ("third-full", lambda: (base(), add(g3, 1, t=at + 3))),
            ("repeat-then-narrow", lambda: (base(), add(g3, 1, narrow=True, t=at + 3))),
            ("narrow-then-repeat", lambda: (base(narrow=True), add(g3, 1, t=at + 3))),
            ("two-missing-names", lambda: base(g1_times={"./t/c.sh": 0.5})),
            ("unmeasured-clean", lambda: (self._drop_chosen(),
                                          add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": 0.2,
                                                                         "t/c.sh": 0.3, "./t/c.sh": 0.4}),
                                          add(g1, 0, t=at + 1), add(g3, 1, t=at + 1), add(g3, 1, t=at + 2))),
            ("two-failed-groups", lambda: (self._drop_chosen(),
                                           add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": 0.2, "t/c.sh": 0.3}),
                                           add(g1, 1, t=at + 1), add(g3, 1, t=at + 1), add(g3, 1, t=at + 2))),
            ("two-repeated-groups", lambda: (self._drop_chosen(),
                                             add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": 0.2, "t/c.sh": 0.3}),
                                             add(g1, 1, t=at + 1), add(g3, 1, t=at + 1),
                                             add(g1, 1, t=at + 2), add(g3, 1, t=at + 2))),
            ("none-left", lambda: base(g1_times={"./t/c.sh": 0.5, "t/c.sh": 0.4, "t/d.sh": 0.2})),
            ("outside-proposal", lambda: base(g1_times={"./t/c.sh": 0.5, "t/other.sh": 0.4})),
            ("dup-clean-name", lambda: base(g1_times={"t/a.sh": 0.1, "./t/c.sh": 0.5, "t/c.sh": 0.4})),
            ("repeat-passed", lambda: base(repeat_code=0)),
            ("repeat-clean-group", lambda: (self._drop_chosen(),
                                            add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": 0.2}),
                                            add(g3, 1, t=at + 1),
                                            add(g1, 0, t=at + 1, selected={"./t/c.sh": 0.5, "t/c.sh": 0.4}),
                                            add(g1, 1, t=at + 2))),
            ("partial-groups", lambda: (self._drop_chosen(),
                                        add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": 0.2,
                                                                       "t/c.sh": 0.3, "./t/c.sh": 0.4}),
                                        add(g3, 1, t=at + 1), add(g3, 1, t=at + 2))),
            ("other-token", lambda: (self._drop_chosen(),
                                     add(g2, 0, t=at + 1, selected={"t/a.sh": 0.1, "t/b.sh": 0.2}),
                                     add(g3, 1, t=at + 1),
                                     add(g1, 0, t=at + 1, selected={"./t/c.sh": 0.5, "t/c.sh": 0.4}),
                                     add(f"{other}:3/3", 1, t=at + 2))),
            ("mixed-cmd", lambda: base(cmd="true")),
            ("second-round", lambda: (base(), add(g3, 1, t=at + 3, rnd=2))),
            ("early-repeat", lambda: base(repeat_t=at + 1.4)),
            *((f"repeat-exit-{c}", lambda c=c: base(repeat_code=c))
              for c in (None, gate.SUITE_BUSY, worker.TIMEOUT, 125, 126, 127, 137, -9)),
        )
        for label, build in rejected:
            with self.subTest(rejected=label):
                build()
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)
                self.assertEqual(vs.retry_files(run_dir, head, LINE), {})

        with closing(sqlite3.connect(history.path())) as db:
            base()
            good_blob, = db.execute("SELECT selected_times FROM checks WHERE split_id=?", (g1,)).fetchone()
            for col, val, which in (
                ("selected_times", good_blob, "max"), ("selected_times", good_blob, "min"),
                ("rerun", 0, "max"), ("rerun", 2, "max"), ("narrow", 2, "max"), ("narrow", None, "max"),
                ("exit", 1.5, "max"), ("requested_at", at + 1.4, "max"), ("started_at", at + 1.9, "max"),
                ("finished_at", at + 2.05, "max"), ("finished_at", None, "max"),
                ("finished_at", at + 200, "max"), ("finished_at", float("nan"), "max"),
            ):
                with self.subTest(col=col, val=val, which=which):
                    base()
                    rid, = db.execute(f"SELECT {which}(rowid) FROM checks WHERE split_id=?", (g3,)).fetchone()
                    with db:
                        db.execute(f"UPDATE checks SET {col}=? WHERE rowid=?", (val, rid))
                    self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)

        # Two distinct spellings of one file across two groups still leave one exact failed name.
        vs, run_dir, head, _, at, add = self._retry_setup(("./t/a.sh", "t/a.sh"))
        self._drop_chosen()
        add(f"{tok}:1/2", 0, t=at + 1, selected={"t/a.sh": 0.5})
        add(f"{tok}:2/2", 1, t=at + 1)
        add(f"{tok}:2/2", 1, t=at + 2)
        self.assertEqual(vs.retry_evidence(run_dir, head, LINE),
                         ({"./t/a.sh": "t/a.sh", "t/a.sh": "t/a.sh"}, frozenset({"t/a.sh"})))

        # Single-group and unsplit selections never qualify as a multi-group repeat, even with one test.
        vs, run_dir, head, _, at, add = self._retry_setup(("t/a.sh",))
        for split in (None, f"{tok}:1/1"):
            with self.subTest(single=split):
                self._drop_chosen()
                add(split, 1, t=at + 1)
                add(split, 1, t=at + 2)
                self.assertEqual(vs.retry_evidence(run_dir, head, LINE), NOTHING)


if __name__ == "__main__":
    live_runs.REPO = rerun_on_tmpfs(live_runs.REPO)
    unittest.main()
